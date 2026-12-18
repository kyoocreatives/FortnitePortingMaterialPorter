"""What the fork adds to FP's mesh import (processing/context/mesh_context.py calls these)."""
import json
import time

import bpy

from . import progress
from .bridge_import import on as bridge
from ..logger import Log
from ..processing.enums import EExportType, ERigType


def begin(ctx, selected_armature):
    # a contrail goes on the character selected when it was sent (effects.finish); a character's
    # own effects play once its skeleton is final (effects.settle)
    ctx.mp_selected_armature = selected_armature
    ctx.mp_deferred_effects = [] if ctx.type in [EExportType.OUTFIT, EExportType.FALL_GUYS_OUTFIT] else None


def import_mesh_file(options, path):
    from .meshes import import_exact_colors
    return import_exact_colors(options, path)


def join_quads(me):
    from .quads import join_quads as join
    join(me)


def override_colors(me, colors):
    from .meshes import override_colors as write
    write(me, colors)


def after_meshes(ctx):
    progress.actors_done(ctx)


def after_lights(ctx, data):
    # a level's decals and placed effects; a lamp's housing casts no shadow from its light
    from .decals import import_decals
    from .level_effects import import_effects
    from .shadow_linking import link_housings
    import_decals(ctx, data.get("Decals"))
    import_effects(ctx, data.get("Effects"))
    from .post_volumes import import_posts
    import_posts(ctx, data.get("Posts"))
    from .water_bodies import import_waters
    import_waters(ctx, data.get("Waters"))
    link_housings(ctx)
    # a map's data layers (events the Map page added) each in its collection; hidden actors apart, switched off
    from .hidden import gather, gather_layers
    gather_layers(ctx.collection)
    gather(ctx.collection)


def before_merge(ctx):
    # an outfit's unmerged parts share the whole character's bounds, as in the game (their materials read them)
    if ctx.type in [EExportType.OUTFIT, EExportType.FALL_GUYS_OUTFIT, EExportType.LEGO_OUTFIT, EExportType.LEGO_WILDLIFE] \
            and not ctx.options.get("MergeArmatures"):
        from .build import mark_shared_bounds
        mark_shared_bounds([imported_mesh.get("Mesh") for imported_mesh in ctx.imported_meshes])
    # cloth maps onto each part's own vertices: after the join their order is gone. A Bridge import keeps the mapping
    # too (UE simulates the cloth and splits its section by it)
    ctx.mp_cloth = _cloth_parts(ctx)
    if ctx.type in [EExportType.OUTFIT, EExportType.FALL_GUYS_OUTFIT, EExportType.LEGO_OUTFIT, EExportType.LEGO_WILDLIFE] \
            and ctx.options.get("MergeArmatures"):
        progress.stage("Merging %d parts" % len(ctx.imported_meshes))
        ctx.mp_merge_t0 = time.perf_counter()


def after_merge(ctx, master_mesh):
    # joined mesh's bounds and head, read by its materials (built per part before the merge)
    from .build import mark_bounds
    mark_bounds([master_mesh])
    progress.item("into %s: %s tris" % (master_mesh.name, progress.thousands(len(master_mesh.data.polygons))), ctx.mp_merge_t0)
    # FP's Tasty rig is made next (mesh_context), timed until settle_effects
    if ctx.options.get("RigType") == ERigType.TASTY and ctx.type not in [EExportType.LEGO_OUTFIT, EExportType.LEGO_WILDLIFE]:
        progress.stage("Tasty rig")
        ctx.mp_tasty_t0 = time.perf_counter()


def settle_effects(ctx):
    if getattr(ctx, "mp_tasty_t0", None) is not None:
        progress.item("made", ctx.mp_tasty_t0)
        ctx.mp_tasty_t0 = None
    if ctx.mp_deferred_effects is not None:
        from . import effects
        t0, count = time.perf_counter(), len(ctx.mp_deferred_effects)
        if count:
            progress.stage("Effects")
        effects.settle(ctx)
        if count:
            progress.item("%d played" % count, t0)


def actor(ctx, index):
    progress.actor(ctx, index)


def instances(name, index, total):
    progress.instances(name, index, total)


# imports that get their own rig (creature, vehicle, LEGO) rather than Tasty's or the official one
RIGGED_APART = (EExportType.WILDLIFE, EExportType.LEGO_WILDLIFE, EExportType.SIDEKICK, EExportType.SPRITE,
                EExportType.VEHICLE, EExportType.LEGO_OUTFIT)


def _alive(o, kind='ARMATURE'):
    try:        # a part's armature (or mesh) merged into the body's is gone: its removed object raises
        return o is not None and o.type == kind     # (a name lookup in bpy.data.objects cost 160 µs, 4 s on a map)
    except ReferenceError:
        return False


def _tasty(skeleton):
    """FP's character rig in the kit's colours, and a face board when the face is a flipbook; never fails the import."""
    from ..processing.context import tasty_style
    t0 = time.perf_counter()
    progress.stage("Tasty rig style on %s" % skeleton.name)
    try:
        if tasty_style.style(skeleton):
            tasty_style.add_face_board(skeleton)
        progress.item("done", t0)
    except Exception as e:
        Log.error("%s: Tasty restyle (%s: %s)" % (skeleton.name, type(e).__name__, e))
        if bpy.context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')


def _official(ctx):
    """UEFN's own mannequin rig on the humanoid master skeleton, and the face board when the face is a flipbook."""
    from ..processing.context import face_board, official_hands, official_rig
    for skeleton in {m.get("Skeleton") for m in ctx.imported_meshes if _alive(m.get("Skeleton"))}:
        if not official_rig.fits(skeleton):
            continue
        progress.stage("Official rig on %s" % skeleton.name)
        try:
            t0 = time.perf_counter()
            progress.item(official_rig.create(skeleton), t0)
            if ctx.options.get("OfficialRigHandControls"):
                t0 = time.perf_counter()
                progress.item("%d hand controls" % official_hands.build(skeleton), t0)
            t0 = time.perf_counter()
            if ctx.options.get("FaceBoard", True) and face_board.add(skeleton, head="head"):
                progress.item("face board", t0)
        except Exception as e:
            Log.error("%s: official rig (%s: %s)" % (skeleton.name, type(e).__name__, e))
            if bpy.context.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')


def apply_rig(ctx, data):
    """The app's rig and face board buttons. The face board button (Apply "FaceBoard") puts a board on the selected
    armature; the rig button with the official rig chosen in the settings puts the official rig on it, in place of
    Tasty's. False when Tasty's is the one to apply."""
    if (data or {}).get("Apply") == "FaceBoard":
        _apply_face_board((data or {}).get("FaceDNA"))
        return True
    if ctx.options.get("RigType") != ERigType.OFFICIAL:
        return False
    from ..processing.context import face_board, official_hands, official_rig
    from ..processing.utils import get_selected_armature
    from ..server import Server
    skeleton = get_selected_armature()
    if skeleton is None:
        Server.instance.send_message("Select an armature to apply the official rig onto, then try again.")
    elif skeleton.data.get(official_rig.MARK):
        Server.instance.send_message("This armature already has the official rig.")
    elif skeleton.data.get("is_tasty"):
        Server.instance.send_message("This armature has the Tasty rig: the official rig goes on one without a rig.")
    elif not official_rig.fits(skeleton):
        Server.instance.send_message("The official rig fits the humanoid skeleton (pelvis, spine, arms, legs); this armature isn't one.")
    else:
        Log.info(official_rig.create(skeleton))
        if ctx.options.get("OfficialRigHandControls"):
            Log.info("%s: %d hand controls" % (skeleton.name, official_hands.build(skeleton)))
        if ctx.options.get("FaceBoard", True):
            face_board.add(skeleton, head="head")
    return True


def _apply_face_board(dna):
    """A face board on the selected armature: Epic's MetaHuman board on a head with facial bones (driving them through
    the outfit's RigLogic data `dna` when the app sent it), else the flipbook face's board."""
    from ..processing.context import face_board, metahuman_board
    from ..processing.utils import get_selected_armature
    from ..server import Server
    skeleton = get_selected_armature()
    if skeleton is None:
        Server.instance.send_message("Select an armature to put the face board on, then try again.")
    elif metahuman_board.BOARD in skeleton.data.bones or face_board.BOARD in skeleton.data.bones:
        Server.instance.send_message("This armature already has a face board.")
    elif metahuman_board.fits(skeleton):
        Log.info("%s: MetaHuman board, %d drivers" % (skeleton.name, metahuman_board.add(skeleton, dna=dna or skeleton.data.get(metahuman_board.DNA))))
        if not skeleton.fpmp_face_board:
            # built off over a face that already plays keys (a lobby pose): asked for, it drives the face now
            skeleton.fpmp_face_board = True
            Server.instance.send_message("Face board on: the face's own animation is paused (Rig panel > Face Board turns it back).")
    elif face_board.add(skeleton, head="head" if "head" in skeleton.data.bones else None):
        Log.info("%s: face board" % skeleton.name)
    else:
        Server.instance.send_message("This armature's face has nothing a board drives (no facial bones, no flipbook face).")


def _metahuman(ctx):
    """Epic's MetaHuman face board on a MetaHuman-style head (FACIAL bones, expression shape keys)."""
    from ..processing.context import metahuman_board
    for skeleton in {m.get("Skeleton") for m in ctx.imported_meshes if _alive(m.get("Skeleton"))}:
        try:
            if metahuman_board.fits(skeleton):
                # the head part's meta names it; the board may sit on the body's armature (merged parts)
                dna = next((m["Meta"].get("FaceDNA") for m in ctx.imported_meshes
                            if isinstance(m.get("Meta"), dict) and m["Meta"].get("FaceDNA")), None)
                t0 = time.perf_counter()
                progress.stage("MetaHuman face board on %s" % skeleton.name)
                progress.item("%d drivers" % metahuman_board.add(skeleton, dna=dna), t0)
        except Exception as e:
            Log.error("%s: MetaHuman board (%s: %s)" % (skeleton.name, type(e).__name__, e))
            if bpy.context.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')


def _correctives(ctx):
    """Fortnite's deform correctives on a skeleton with deform_* bones, tuned by the character's rig dump (any part's meta)."""
    from ..processing.context import deform_rig, deform_rig_read
    paths = [m["Meta"]["DeformRig"] for m in ctx.imported_meshes if isinstance(m.get("Meta"), dict) and m["Meta"].get("DeformRig")]
    for skeleton in {m.get("Skeleton") for m in ctx.imported_meshes if _alive(m.get("Skeleton"))}:
        if not any(b.name.startswith("deform_") for b in skeleton.data.bones):
            continue
        t0 = time.perf_counter()
        progress.stage("Deform correctives on %s" % skeleton.name)
        try:
            built = deform_rig.build(skeleton, deform_rig_read.library(), deform_rig_read.tuning(paths), getattr(ctx, "scale", 0.01))
            progress.item("%d correctives" % built, t0)
        except Exception as e:
            Log.error("%s: deform correctives (%s: %s)" % (skeleton.name, type(e).__name__, e))
            if bpy.context.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')


def _cloth_parts(ctx):
    """Each part's cloth mapped onto its mesh before the parts are joined: [{"part", "clothes", "anim"}]."""
    from ..processing.context import cloth_read, cloth_render
    out = []
    if any(isinstance(m.get("Meta"), dict) and m["Meta"].get("Cloth") for m in ctx.imported_meshes):
        progress.stage("Cloth")
    for m in ctx.imported_meshes:
        meta, obj, skeleton = m.get("Meta"), m.get("Mesh"), m.get("Skeleton")
        if not isinstance(meta, dict) or not meta.get("Cloth") or not _alive(obj, 'MESH') or not _alive(skeleton):
            continue
        try:
            t0 = time.perf_counter()
            parent_of = {b.name: b.parent.name if b.parent else None for b in skeleton.data.bones}
            found = cloth_read.read(meta["Cloth"], len(obj.data.vertices), parent_of)
            if found is None:
                progress.item("%s: no cloth on this LOD" % obj.name)
                continue
            offsets, total = [], 0
            for c in found["clothes"]:
                offsets.append(total)
                if c:
                    total += len(c["positions"])
                    c["by_state"] = cloth_read.states(meta.get("AnimScript"), c["name"])
            part = len(out) + 1
            slots = cloth_render.attach(obj, found["sections"], offsets, part)
            progress.item("%s: cloth on %d vertices" % (obj.name, len(slots["tri"])), t0)
            if slots["tri"]:        # else the blueprint keeps its fallback for those bones
                out.append({"part": part, "clothes": [c for c in found["clothes"] if c], "anim": meta.get("AnimBlueprint"),
                            "slots": slots, "particles": total})
        except Exception as e:      # an odd cloth file costs the cloth, never the import
            Log.error("[Material Porter] %s: cloth (%s: %s)" % (obj.name, type(e).__name__, e))
    return out


def _cloth(ctx, simulated=True):
    """The cloth on the final meshes (after any join): per skeleton its meshes' cloth, and the anim blueprints whose
    part simulates it. simulated off (a Bridge import, UE simulates it): the mapping and the mesh's cloth id only, no
    cache or modifier here."""
    from ..processing.context import cloth_render
    by_part = {p["part"]: p for p in getattr(ctx, "mp_cloth", None) or []}
    out, clothed = {}, set()
    for m in ctx.imported_meshes:
        obj, skeleton = m.get("Mesh"), m.get("Skeleton")
        if not by_part or not _alive(obj, 'MESH') or not _alive(skeleton) or any(obj.name == c["mesh"] for e in out.values() for c in e):
            continue
        held = [by_part[p] for p in cloth_render.parts(obj) if p in by_part]
        if not held:
            continue
        slots, offsets = cloth_render.join([(p["part"], p["slots"], p["particles"]) for p in held])
        clothes = [c for p in held for c in p["clothes"]]
        clothed.update(p["anim"] for p in held)
        cloth_render.relink(obj, offsets)
        if simulated:
            cloth_render.cache(obj, len(slots["tri"]))
        out.setdefault(skeleton, []).append({"id": cloth_render.tag(obj), "mesh": obj.name, "clothes": clothes, "slots": slots})
    return out, clothed


def _dynamics(ctx, cloth=None, clothed=(), bridged=False):
    """The parts' dynamic bone nodes (AnimDynamics, RigidBody and the controls after it) and cloth, kept on each
    skeleton that has their bones for the animation bakes. bridged (a Bridge import): kept for UE, which simulates
    them ("bridge" in the data: no bake here when an animation comes in)."""
    from ..processing.context import dynamics_bake, dynamics_read
    metas = {}
    for m in ctx.imported_meshes:
        meta = m.get("Meta")
        if isinstance(meta, dict) and meta.get("AnimBlueprint"):
            metas.setdefault(meta["AnimBlueprint"], meta)
    scale, cloth = getattr(ctx, "scale", 0.01), cloth or {}
    t0 = time.perf_counter()
    if metas or cloth:
        progress.stage("Dynamic bones")
    try:
        found = dynamics_read.nodes(list(metas), [m.get("PhysicsAsset") for m in metas.values()],
                                    [m.get("PhysicsAssets") for m in metas.values()], [m.get("DynamicsParameters") for m in metas.values()],
                                    [m.get("AnimScript") for m in metas.values()], [m.get("DeformRig") for m in metas.values()],
                                    [path in clothed for path in metas]) if metas else []
        for skeleton in {m.get("Skeleton") for m in ctx.imported_meshes if _alive(m.get("Skeleton"))}:
            bones = skeleton.data.bones
            mine = [n for n in found if (any(b["bone"] in bones and b["type"] == "Simulated" for b in n["physics"]["bodies"])
                                         if n["kind"] == "rigid_body" else any(w in bones for w in n["program"]["writes"])
                                         if n["kind"] == "control_rig" else n["bone"] in bones)]
            if mine or cloth.get(skeleton):
                data = {"scale": scale, "nodes": mine, "cloth": cloth.get(skeleton, [])}
                if bridged:
                    data["bridge"] = True
                skeleton.data[dynamics_bake.KEY] = json.dumps(data)
                progress.item("%s: %d dynamic bones, %d cloth meshes" % (skeleton.name, len(mine), len(cloth.get(skeleton, []))), t0)
    except Exception as e:      # an odd dump costs the dynamic bones, never the import
        Log.error("[Material Porter] dynamic bones (%s: %s)" % (type(e).__name__, e))


def after_parts(ctx, rig_type, tasty):
    """Shell fur, outlines, the character's effects (not played yet, parts not merged) and a rig for what Tasty's
    doesn't fit."""
    from . import outlines, shells
    shells.apply(ctx, [m.get("Mesh") for m in ctx.imported_meshes])
    outlines.apply(ctx, [m.get("Mesh") for m in ctx.imported_meshes])
    settle_effects(ctx)
    _correctives(ctx)
    # A Bridge import keeps the data UE simulates from (cloth mapping, dynamic bones) without simulating any here
    bridged = bridge(ctx)
    try:
        cloth = _cloth(ctx, simulated=not bridged)
    except Exception as e:      # the cloth is lost, never the dynamic bones or the import
        Log.error("[Material Porter] cloth (%s: %s)" % (type(e).__name__, e))
        cloth = ({}, set())
    _dynamics(ctx, *cloth, bridged=bridged)

    if rig_type == tasty:
        for skeleton in {m.get("Skeleton") for m in ctx.imported_meshes if _alive(m.get("Skeleton"))}:
            if skeleton.data.get("is_tasty"):
                _tasty(skeleton)

    if rig_type == ERigType.OFFICIAL and ctx.type not in RIGGED_APART:
        _official(ctx)
    if ctx.options.get("FaceBoard", True):     # off: the face bones stay bare, to pose directly; kept on a Bridge import, whose faces UE poses from it
        _metahuman(ctx)

    # a creature, sidekick, sprite, vehicle or LEGO figure armature gets its own rig
    if rig_type not in (tasty, ERigType.OFFICIAL) or ctx.type not in RIGGED_APART:
        return
    from ..processing.context import lego_rig
    skeletons = [m.get("Skeleton") for m in ctx.imported_meshes if _alive(m.get("Skeleton"))]
    if ctx.type == EExportType.LEGO_OUTFIT:
        skeletons = [o for o in skeletons if lego_rig.fits(o)]
    skeleton = skeletons[0] if skeletons else None
    if skeleton is None or [k for k in ("is_creature_rig", "is_vehicle_rig", "is_lego_rig") if skeleton.data.get(k)]:
        return
    if ctx.type == EExportType.VEHICLE:
        from ..processing.context.vehicle_rig import create as create_rig
    elif ctx.type == EExportType.LEGO_OUTFIT:
        create_rig = lego_rig.create
    else:
        from ..processing.context.creature_rig import create as create_rig
    t0 = time.perf_counter()
    progress.stage("%s rig" % {EExportType.VEHICLE: "Vehicle", EExportType.LEGO_OUTFIT: "LEGO"}.get(ctx.type, "Creature"))
    try:
        progress.item(create_rig(skeleton), t0)
    except Exception as e:
        Log.error("%s: no rig (%s: %s)" % (skeleton.name, type(e).__name__, e))
        if bpy.context.object is not None and bpy.context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')


def make_empty(ctx, mesh, name):
    # a particle effect's sprite or ribbon is a plane with its material
    from . import effects
    return effects.make(ctx, mesh, name)


def finish_empty(ctx, mesh, empty_object, imported_children):
    # a particle effect's CPU emitters, replayed over the scene's frames; a time of day (from the
    # owner's private overlay module, absent elsewhere)
    from . import effects
    effects.finish(ctx, mesh, empty_object)
    if mesh.get("MPPostSettings"):     # its grading, bloom and exposure overrides, by UE name, for the UE bridge
        empty_object["mp_post_settings"] = json.dumps(mesh["MPPostSettings"])
    if mesh.get("MPPostMaterials"):     # an actor's post process (inside the storm): onto the scene's list
        from .post_material import import_post_materials
        try:
            import_post_materials(ctx, mesh["MPPostMaterials"])
        except Exception as e:     # never fails an import
            from ..logger import Log
            Log.warn(f"{empty_object.name}: post process materials not added ({e})")
    if mesh.get("MPTimeOfDay"):
        try:
            from . import sky
        except ImportError:
            return
        if bridge(ctx):     # UE draws the sky from the stored day
            sky.store_day(mesh, empty_object)
        else:
            sky.finish(ctx, mesh, empty_object, imported_children)


def tile_placed(ctx, mesh):
    """A landscape piece already in the scene (placement.after_import marks them): exported again, it isn't added twice."""
    if mesh.get("MPLayerNames") is None:
        return False
    if (placed := getattr(ctx, "mp_tiles", None)) is None:
        placed = ctx.mp_tiles = {o["mp_tile"] for o in bpy.context.scene.objects if "mp_tile" in o}
    return mesh.get("Path") in placed


def shared_mesh(name):
    """A world's earlier copy of a mesh, to share: UEFormat names its data <name>_LOD<n>, n the LOD it read (a mesh
    without the target LOD reads another one, which a LOD0-only lookup never found again)."""
    for lod in range(8):
        if (me := bpy.data.meshes.get("%s_LOD%d" % (name, lod))) is not None:
            return me
    return None


def after_model(ctx, mesh, imported_object, imported_mesh):
    # a spline mesh's bend, custom data, white vertex colours
    from .placement import after_import
    after_import(mesh, imported_object, imported_mesh, ctx.scale, int(ctx.options.get("LandscapeDetail") or 1))


def instance_points(ctx, mesh, imported_object, parent, can_spawn_at_3d_cursor):
    """An instanced mesh component's record: its object becomes the source of a points object (returned) placing it."""
    if not mesh.get("MPInstances") or imported_object is None:
        return imported_object
    from .instances import place
    return place(ctx, mesh, imported_object, parent, can_spawn_at_3d_cursor and ctx.options.get("ImportAt3DCursor"))


def final_materials(mesh, override_materials):
    """Each slot's material as the import ends. A style's swap replaces the default, so only that one
    is built (an exact material takes a second or two). A style swaps by the name the slot shows
    (TextureData's override material on slot 0)."""
    td_override = next((td.get("OverrideMaterial") for td in mesh.get("TextureData") if td.get("OverrideMaterial")), None)
    final = {}
    for material in mesh.get("Materials") + mesh.get("OverrideMaterials"):
        final[material.get("Slot")] = material
    for variant_override_material in override_materials:
        for index, material in list(final.items()):
            shown = td_override if td_override and material.get("Slot") == 0 else material
            if shown.get("Name") == variant_override_material.get("MaterialNameToSwap"):
                final[index] = variant_override_material.get("Material")
    return final


def prepare_shells(ctx, mesh, imported_mesh, meta):
    # shell fur: the base layer's materials, then the shells
    if mesh.get("MPShells") and imported_mesh is not None:
        from . import shells
        shells.prepare(ctx, imported_mesh, mesh.get("MPShells"), meta)
    # an overlay material (the anime skins' outlines): built beside the part's own
    if (overlay := (mesh.get("Meta") or {}).get("Overlay")) and imported_mesh is not None:
        from . import outlines
        outlines.prepare(ctx, imported_mesh, overlay, meta)


def reparent_duplicate_bones(master_skeleton):
    """Move what hangs from a joined skeleton's duplicate bone (a head effect on "root.001") to the
    bone it duplicates before that one is deleted, keeping its rest pose. This goes tail space to
    tail space because the join's evaluated matrices aren't current yet and reoriented bones
    differ in length and turn."""
    import re
    from mathutils import Matrix
    bones = master_skeleton.data.bones
    for child in master_skeleton.children:
        if child.parent_type != 'BONE' or not re.search(r"\.\d\d\d$", child.parent_bone):
            continue
        base_name = re.sub(r"\.\d\d\d$", "", child.parent_bone)
        if base_name not in bones or child.parent_bone not in bones:
            continue
        old, new = bones[child.parent_bone], bones[base_name]
        old_space = old.matrix_local @ Matrix.Translation((0.0, old.length, 0.0))
        new_space = new.matrix_local @ Matrix.Translation((0.0, new.length, 0.0))
        child.matrix_basis = new_space.inverted() @ old_space @ child.matrix_parent_inverse @ child.matrix_basis
        child.matrix_parent_inverse = Matrix.Identity(4)
        child.parent_bone = base_name
