"""Wraps one FP import: status log start/end, pruning, unused data cleanup once imports go quiet, rest positions on
skinned meshes."""
import time
from contextlib import contextmanager

import bpy


def _landscape_layers(value, out=None):
    """Every landscape layer name in an import's exports (MPLayerNames)."""
    out = set() if out is None else out
    if isinstance(value, dict):
        names = value.get("MPLayerNames")
        if isinstance(names, dict):
            out.update(str(n) for n in names.values())
        for v in value.values():
            if isinstance(v, (dict, list)):
                _landscape_layers(v, out)
    elif isinstance(value, list):
        for v in value:
            _landscape_layers(v, out)
    return out


DROP_DELAY = 10.0
_DOOMED = []        # FP's materials the exact ones replaced, removed together when the import ends
_RUNNING = [0]      # imports in progress


def remove_later(material):
    """One materials.remove walks every datablock (12 ms each, 10 s on a map cell); batch_remove walks them once."""
    if _RUNNING[0]:
        material.name = ".mp replaced"     # its name is free again, as removing it made it (FP may make it anew)
        _DOOMED.append(material)
    else:
        bpy.data.materials.remove(material)


def _remove_doomed():
    gone = []
    for m in _DOOMED:
        try:
            if m.users == 0:
                gone.append(m)
        except ReferenceError:      # removed meanwhile
            pass
    _DOOMED.clear()
    if gone:
        bpy.data.batch_remove(gone)
_MAPS = [False]     # a map or prefab came since the last drop: its cells leave textures no material uses


def _drop_when_idle():
    """Timer: drops unused appended data once no export waits. Dropping after every import made each of a map's
    cells append FP's shader library again (about 20 s each, even for empty cells)."""
    from ..server import Server
    from .stepped import busy
    if Server.instance is not None and Server.instance.queue or busy():
        return DROP_DELAY
    from .blend_data import drop_unused_blend_data
    dropped = drop_unused_blend_data()
    if dropped:
        print("[material_porter] %d unused datablocks dropped" % dropped)
    if _MAPS[0]:
        _MAPS[0] = False
        from .images import purge_unused
        n, mb = purge_unused()
        if n:
            print("[material_porter] %d unused images freed (%d MB)" % (n, mb))
    return None


def _schedule_drop():
    if bpy.app.timers.is_registered(_drop_when_idle):
        bpy.app.timers.unregister(_drop_when_idle)
    bpy.app.timers.register(_drop_when_idle, first_interval=DROP_DELAY)


def run(exports, meta, context_type, stepped=False):
    """Imports the exports, across timer ticks when stepped and a map is among them (else here, in one go)."""
    from . import stepped as stepper
    from ..processing.enums import EExportType
    it = steps(exports, meta, context_type)
    maps = any(EExportType(e.get("Type")) in (EExportType.WORLD, EExportType.PREFAB) for e in exports or [])
    if stepped and maps and stepper.start(it):
        return
    for _ in it:
        pass


def steps(exports, meta, context_type):
    """Importer.Import's work as a generator: one step per map actor, one per other export (stepped.py)."""
    from ..processing.context import ImportContext
    from ..processing.enums import EExportType, EPrimitiveExportType
    from ..processing.context.named_constraint import templates
    from .isolate import others_idle
    with import_run(exports), others_idle(exports), templates():
        before = set(bpy.data.objects)
        world = False
        for export in exports:
            context = context_type(meta)
            if EExportType(export.get("Type")) in (EExportType.WORLD, EExportType.PREFAB) \
                    and EPrimitiveExportType(export.get("PrimitiveType")) == EPrimitiveExportType.MESH \
                    and isinstance(context, ImportContext):
                from .bridge_import import on as bridge
                world = world or not bridge(context)    # a Bridge import's water is UE's: no depth measured here
                yield from _map_steps(context, export)
            else:
                context.run(export)
                yield
        if world:
            # depth under water surfaces, read by their exact materials: once all of a map's exports are in
            from .placement import after_world
            after_world([o for o in bpy.data.objects if o not in before])
            yield


def _map_steps(ctx, data):
    """MeshImportContext.import_mesh_data for a map, its actors one step each. FP's run() does the rest as usual:
    its import_mesh_data is swapped for one that only keeps the export."""
    from . import mesh_hooks as mp, stepped
    held = []
    ctx.import_mesh_data = held.append
    ctx.run(data)
    del ctx.import_mesh_data
    from ..processing.enums import ERigType
    from ..processing.utils import create_or_get_collection, get_selected_armature
    rig_type = ERigType(ctx.options.get("RigType"))
    if rig_type == ERigType.TASTY:
        ctx.options["MergeArmatures"] = True
        ctx.options["ReorientBones"] = True
    if rig_type == ERigType.OFFICIAL:
        ctx.options["MergeArmatures"] = True
    ctx.override_materials = data.get("OverrideMaterials")
    ctx.override_parameters = data.get("OverrideParameters")
    ctx.override_morph_targets = data.get("OverrideMorphTargets")
    mp.begin(ctx, get_selected_armature())
    ctx.collection = create_or_get_collection(ctx.name) if ctx.options.get("ImportIntoCollection") else bpy.context.scene.collection
    meshes = data.get("Meshes")
    ctx.meshes = meshes
    ctx.mesh_indices = {id(mesh): index for index, mesh in enumerate(meshes)}
    yield
    for index, mesh in enumerate(meshes):
        if stepped.cancelled():
            from ..logger import Log
            Log.warn("Stopped after %d of %d actors" % (index, len(meshes)))
            break
        ctx.import_model(mesh, can_spawn_at_3d_cursor=True)
        stepped.show("Importing %s: actor %d/%d" % (ctx.name, index + 1, len(meshes)))
        yield
    stepped.show("Importing %s: lights, decals, effects" % ctx.name)
    mp.after_meshes(ctx)
    ctx.import_light_data(data.get("Lights"))
    mp.after_lights(ctx, data)
    yield
    mp.before_merge(ctx)
    mp.after_parts(ctx, rig_type, ERigType.TASTY)
    stepped.show("Importing %s: pruning and bundling materials" % ctx.name)
    yield


@contextmanager
def import_run(exports):
    from . import progress, status
    from .build import pruning

    from . import landscape_layers
    names = ", ".join(str(e.get("Name")) for e in exports or [])
    landscape_layers.INCOMING = _landscape_layers(exports)
    from ..processing.enums import EExportType
    if any(e.get("Type") in (EExportType.WORLD, EExportType.PREFAB) for e in exports or []):
        _MAPS[0] = True
    status.post("Importing %s" % names, state="begin")
    t0 = time.perf_counter()
    objects0 = {o.name for o in bpy.data.objects}
    failed = None
    _RUNNING[0] += 1
    from .ue_graph.core import remember_versions
    remember_versions(True)
    try:
        with pruning() as pruned:
            yield
            _remove_doomed()
            t1 = time.perf_counter()
            progress.stage("Pruning node groups")
        _schedule_drop()
        prune, bundle = pruned.seconds
        progress.item("%d nodes pruned (%s), attributes bundled (%s)" % (
            pruned.gone, progress.seconds(prune), progress.seconds(bundle)), t1)
    except Exception as e:
        failed = e
        raise
    finally:
        _RUNNING[0] -= 1
        if not _RUNNING[0]:
            _remove_doomed()
            remember_versions(False)
        landscape_layers.INCOMING = set()
        # UE's PreSkinnedPosition (LEGO face prints must not follow the skinning)
        for o in bpy.data.objects:
            if o.name not in objects0 and o.type == 'MESH' and any(m.type == 'ARMATURE' for m in o.modifiers):
                o.add_rest_position_attribute = True
        # imported meshes only (bone-shape widgets have no material)
        meshes = [o for o in bpy.data.objects if o.name not in objects0 and o.type == 'MESH' and len(o.material_slots) > 0]
        used = {s.material.name: s.material for o in meshes for s in o.material_slots if s.material is not None}
        exact = sum(1 for m in used.values() if m.name.startswith("MP "))
        status.post("%s %s: %d meshes, %d materials (%d exact) in %.1f s" % (
            "Import failed" if failed else "Imported", names, len(meshes), len(used), exact,
            time.perf_counter() - t0) + (" - %s: %s" % (type(failed).__name__, failed) if failed else ""), state="end")
