"""Shell fur (UE's ShellMesh plugin), as Blender draws it.

The game draws a furry part's mesh as Count layers: layer 0 is the mesh itself with its slot's
base-layer material, layers 1 to Count - 1 are copies of it with its slot's shell material. The
ShellMesh deformer gives each copy's vertices a layer (normalized, layer / (Count - 1), 1 at the
tip) and an offset (along the normal, the asset's depth times that). The shell material's own
World Position Offset moves them: by a share of that offset rising from root to tip, a lean along
its flow map (combed fur), all scaled by its length map (fur ends where the map does). Its fur
pattern, thickness and colour read the layer. The base layer's shrinks in under the fur.

Here a Geometry Nodes modifier makes the copies from the deformed mesh (after its armature, so the
fur follows the pose) on the faces whose material has a shell material, tagging each point with
what the shell material reads (SHELL_LAYER, SHELL_LAYER_N, SHELL_COUNT, SHELL_OFFSET,
SHELL_VECTOR). The materials' World Position Offset is Blender's displacement (built with
"moves"). Each part draws its own asset's count and depth; the Shells input caps how many layers
are drawn (fewer: lighter, coarser fur) and Length scales the depth.
"""
import bpy

from .bridge_import import mark_fur
from .ue_graph import SHELL_COUNT, SHELL_LAYER, SHELL_LAYER_N, SHELL_OFFSET, SHELL_VECTOR

KEY = "mp_shells"           # on the context: [{"base", "shell", "depth", "count"}] for apply
MODIFIER = "Shell Fur"


def _log(message):
    print("[FNPORTING] [Material Porter] " + message)


def _styled(context, data):
    """The material a style puts in this one's place (VariantMaterials swap the fur's materials
    too, e.g. Pastel Punisher Dylan's FurShells for FurShells_Razor), else this one."""
    for swap in getattr(context, "override_materials", None) or []:
        if swap.get("MaterialNameToSwap") == data.get("Name") and swap.get("Material"):
            return dict(swap["Material"], Slot=data.get("Slot", 0))
    return data


def prepare(context, mesh_object, shells, meta):
    """A part's shells at import (ExportContext.ShellFur): its slots take their base-layer materials,
    its shell materials are built, and what apply needs is kept on the context."""
    if not shells or mesh_object is None:
        return
    slots = mesh_object.material_slots
    # each slot's own material (the game's name), before a base-layer material replaces it
    own = {i: (s.material.get("OriginalName") or s.material.name.removeprefix("MP ")).split(".")[0]
           for i, s in enumerate(slots) if s.material is not None}
    for data in shells.get("BaseMaterials") or []:
        data = _styled(context, data)
        slot = data.get("Slot", 0)
        if slot < len(slots) and slots[slot].material is not None:
            data["MPMoves"] = True      # World Position Offset: shrinks in under the fur
            context.import_material(slots[slot], data, meta)
    pairs = context.__dict__.setdefault(KEY, [])
    for data in shells.get("Materials") or []:
        data = _styled(context, data)
        slot = data.get("Slot", 0)
        if slot >= len(slots) or slots[slot].material is None:
            continue
        # a slot whose "shell material" is its own (Crash's eyes and nose on his furry head
        # mesh): a plain material the game draws no fur with
        if data.get("Name") in (own.get(slot), slots[slot].material.get("OriginalName")):
            continue
        base = slots[slot].material
        # FP builds a material into a slot, so give it a slot of its own while it does
        placeholder = bpy.data.materials.new("MP shell placeholder")
        mesh_object.data.materials.append(placeholder)
        index = len(mesh_object.data.materials) - 1
        data["MPMoves"] = True          # World Position Offset places the layers
        data["MPShell"] = True          # it scatters light throughout, as fur (build.assemble)
        context.import_material(mesh_object.material_slots[index], data, meta)
        shell = mesh_object.material_slots[index].material
        mesh_object.data.materials.pop(index=index)
        if placeholder != shell and placeholder.users == 0:
            bpy.data.materials.remove(placeholder)
        if shell is None or shell == base:
            continue
        # a material that doesn't move its layers (FP's own, or no offset translated) is pushed out here
        moves = any(out.inputs["Displacement"].is_linked for out in shell.node_tree.nodes
                    if out.bl_idname == "ShaderNodeOutputMaterial") and shell.displacement_method != 'BUMP'
        if not shells.get("CastShadows"):
            no_shadow(shell)
        pairs.append({"base": base, "shell": shell, "depth": float(shells.get("Depth", 1.0)) * context.scale,
                      "count": int(shells.get("Count", 16)), "moves": moves, "tuck": 0.02 * context.scale,
                      "part": mesh_object})


def no_shadow(mat):
    """The material casts no shadow (the game's shells don't: bCastShadows): shadow rays (and
    Eevee's shadow maps) see through it, other rays see it as before."""
    if mat.get("mp_no_shadow"):
        return
    tree = mat.node_tree
    for out in [n for n in tree.nodes if n.bl_idname == "ShaderNodeOutputMaterial"]:
        sock = out.inputs["Surface"]
        if not sock.is_linked:
            continue
        src = sock.links[0].from_socket
        path = tree.nodes.new("ShaderNodeLightPath")
        clear = tree.nodes.new("ShaderNodeBsdfTransparent")
        mix = tree.nodes.new("ShaderNodeMixShader")
        mix.label, clear.label = "no shadow (the game's shells cast none)", "shadow rays pass"
        x, y = out.location
        path.location, clear.location, mix.location = (x - 200, y + 300), (x - 200, y - 220), (x, y + 60)
        out.location = (x + 200, y)
        tree.links.new(path.outputs["Is Shadow Ray"], mix.inputs[0])
        tree.links.new(src, mix.inputs[1])
        tree.links.new(clear.outputs[0], mix.inputs[2])
        tree.links.new(mix.outputs[0], sock)
    if hasattr(mat, "use_transparent_shadow"):
        mat.use_transparent_shadow = True      # the only way Eevee reads shadow-ray transparency
    mat["mp_no_shadow"] = 1


def apply(context, objects):
    """Add the shell modifier to each of these meshes whose materials have shells (an outfit's
    joined mesh, else each part)."""
    pairs = context.__dict__.get(KEY) or []
    if not pairs:
        return
    for o in objects:
        try:
            if o is None or o.type != 'MESH':
                continue
        except ReferenceError:      # a part joined into the body is gone
            continue
        mine = _pairs_of(o, pairs, objects)
        if not mine:
            continue
        count = max(p["count"] for p in mine)
        mod = o.modifiers.new(MODIFIER, 'NODES')
        mod.node_group = shell_group(o.name, mine)
        from ..processing.utils import set_geo_nodes_param
        set_geo_nodes_param(mod, "Shells", count, getattr(context, "version_profile", None))
        # put the shell materials in the mesh's slots (no face uses them) so they can be picked
        # and edited like the others (Set Material reuses the slot)
        for p in mine:
            if p["shell"] not in o.data.materials[:]:
                o.data.materials.append(p["shell"])
        mark_fur(o, mod, [p["shell"] for p in mine])
        _log("%s: shell fur, %s" % (o.name, ", ".join("%d shells of %g over %s" % (p["count"], p["depth"], p["base"].name) for p in mine)))
        # Cycles counts each shell a ray crosses (in and out, camera and shadow rays, through
        # overlapping parts such as a wrist under a furry cuff) as a transparent bounce. Past the
        # limit (8 by default) the fur, and what it shadows, goes black
        scene = bpy.context.scene
        need = min(16 * count, 1024)
        if scene is not None and hasattr(scene, "cycles") and scene.cycles.transparent_max_bounces < need:
            scene.cycles.transparent_max_bounces = need
            _log("Cycles' transparent bounces raised to %d (shell fur)" % need)


def _alive(o):
    try:
        return o is not None and bool(o.name)
    except ReferenceError:      # joined into another part
        return False


def _pairs_of(o, pairs, objects):
    """The shells drawn on this mesh: per base material, the ones of its own part. Parts can share a
    base material (MatchHockey's body and tail), each with its own count and depth: another part's
    shells over that material stay on that part. A part joined into this mesh is gone, so its
    shells (by base material) come along."""
    mats = {m for m in o.data.materials if m is not None}
    others = [x for x in objects if _alive(x) and x != o]
    out = []
    for base in dict.fromkeys(p["base"] for p in pairs if p["base"] in mats):
        here = [p for p in pairs if p["base"] == base]
        own = [p for p in here if _alive(p.get("part")) and p["part"] == o]
        if not own:
            own = [p for p in here if not any(_alive(p.get("part")) and p["part"] == x for x in others)] or here[:1]
        out.extend(own)
    return out


def shell_group(name, pairs):
    """The modifier's node group. Per base material, its faces are copied Shells times as instances
    (cheap to join), each copy's layer stored, then realized; the points are tagged with their layer
    and offset (along the normal) and given the shell material, and pushed out here only where the
    material doesn't move them itself. The mesh itself is kept."""
    t = bpy.data.node_groups.new("MP Shell Fur " + name, 'GeometryNodeTree')
    t.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    shells = t.interface.new_socket("Shells", in_out='INPUT', socket_type='NodeSocketInt')
    shells.default_value, shells.min_value, shells.max_value = 16, 0, 64
    shells.description = "At most this many layers, the mesh itself one (each part draws its asset's count, the game's nearest level of detail)"
    length = t.interface.new_socket("Length", in_out='INPUT', socket_type='NodeSocketFloat')
    length.default_value, length.min_value = 1.0, 0.0
    length.description = "The shells' depth, of the asset's"
    t.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    N, L = t.nodes, t.links
    gi = N.new("NodeGroupInput"); gi.location = (-1400, 0)
    go = N.new("NodeGroupOutput"); go.location = (1100, 0)
    join = N.new("GeometryNodeJoinGeometry"); join.location = (900, 0)
    L.new(gi.outputs["Geometry"], join.inputs[0])
    for k, p in enumerate(pairs):
        y = -400 * (k + 1)

        def node(kind, x, dy=0, **props):
            n = N.new(kind)
            n.location = (x, y + dy)
            for key, v in props.items():
                setattr(n, key, v)
            return n

        def store(geometry, x, name, value, kind='FLOAT', domain='POINT'):
            n = node("GeometryNodeStoreNamedAttribute", x, data_type=kind, domain=domain)
            n.inputs["Name"].default_value = name
            L.new(geometry, n.inputs["Geometry"]); L.new(value, n.inputs["Value"])
            return n.outputs[0]
        sel = node("GeometryNodeMaterialSelection", -1200)
        sel.inputs["Material"].default_value = p["base"]
        sep = node("GeometryNodeSeparateGeometry", -1000, domain='FACE')
        L.new(gi.outputs["Geometry"], sep.inputs["Geometry"]); L.new(sel.outputs[0], sep.inputs["Selection"])
        inst = node("GeometryNodeGeometryToInstance", -820)
        L.new(sep.outputs["Selection"], inst.inputs[0])
        # this part's count (the asset's), at most Shells
        count = node("ShaderNodeMath", -1000, -200, operation='MINIMUM', label="Count")
        count.inputs[1].default_value = float(p["count"])
        L.new(gi.outputs["Shells"], count.inputs[0])
        # layers 1 to count - 1 (layer 0 is the mesh itself, the base layer)
        copies = node("ShaderNodeMath", -820, -200, operation='SUBTRACT')
        copies.inputs[1].default_value = 1.0
        L.new(count.outputs[0], copies.inputs[0])
        dup = node("GeometryNodeDuplicateElements", -640, domain='INSTANCE')
        L.new(inst.outputs[0], dup.inputs["Geometry"]); L.new(copies.outputs[0], dup.inputs["Amount"])
        index = node("ShaderNodeMath", -640, -200, operation='ADD')
        index.inputs[1].default_value = 1.0
        L.new(dup.outputs["Duplicate Index"], index.inputs[0])
        # the copy's layer, stored on its instance; realized onto each point
        geo = store(dup.outputs["Geometry"], -460, SHELL_LAYER, index.outputs[0], domain='INSTANCE')
        real = node("GeometryNodeRealizeInstances", -280)
        L.new(geo, real.inputs[0])
        layer = node("GeometryNodeInputNamedAttribute", -280, -200, data_type='FLOAT')
        layer.inputs["Name"].default_value = SHELL_LAYER
        last = node("ShaderNodeMath", -280, -360, operation='SUBTRACT')
        last.inputs[1].default_value = 1.0
        L.new(count.outputs[0], last.inputs[0])
        span = node("ShaderNodeMath", -100, -360, operation='MAXIMUM')
        span.inputs[1].default_value = 1.0
        L.new(last.outputs[0], span.inputs[0])
        frac = node("ShaderNodeMath", 80, -200, operation='DIVIDE')
        L.new(layer.outputs["Attribute"], frac.inputs[0]); L.new(span.outputs[0], frac.inputs[1])
        # full depth along the normal, and this layer's share of it
        depth = node("ShaderNodeMath", -100, -520, operation='MULTIPLY')
        depth.inputs[1].default_value = p["depth"]
        L.new(gi.outputs["Length"], depth.inputs[0])
        normal = node("GeometryNodeInputNormal", -100, -660)
        whole = node("ShaderNodeVectorMath", 80, -560, operation='SCALE')
        L.new(normal.outputs[0], whole.inputs[0]); L.new(depth.outputs[0], whole.inputs["Scale"])
        offset = node("ShaderNodeVectorMath", 260, -400, operation='SCALE')
        L.new(whole.outputs[0], offset.inputs[0]); L.new(frac.outputs[0], offset.inputs["Scale"])
        geo = store(real.outputs[0], 80, SHELL_LAYER_N, frac.outputs[0])
        geo = store(geo, 260, SHELL_COUNT, count.outputs[0])
        geo = store(geo, 440, SHELL_VECTOR, whole.outputs[0], kind='FLOAT_VECTOR')
        geo = store(geo, 620, SHELL_OFFSET, offset.outputs[0], kind='FLOAT_VECTOR')
        if not p.get("moves"):
            shift = offset.outputs[0]
        else:
            # a hair inside the mesh: a layer its material doesn't move (no fur there, e.g. Crash's
            # eyes) lies just behind the mesh; at exactly the same depth Eevee drew the layer over
            # the mesh (black where it's see-through)
            tuck = node("ShaderNodeVectorMath", 620, -560, operation='SCALE')
            tuck.inputs["Scale"].default_value = -p.get("tuck", 0.0002)
            L.new(normal.outputs[0], tuck.inputs[0])
            shift = tuck.outputs[0]
        move = node("GeometryNodeSetPosition", 700, -200)
        L.new(geo, move.inputs["Geometry"]); L.new(shift, move.inputs["Offset"])
        geo = move.outputs[0]
        mat = node("GeometryNodeSetMaterial", 780)
        mat.inputs["Material"].default_value = p["shell"]
        L.new(geo, mat.inputs["Geometry"])
        L.new(mat.outputs[0], join.inputs[0])
    L.new(join.outputs[0], go.inputs[0])
    return t
