"""The blue tiles the game shows on a building piece being edited: 3 x 3 on a wall, 2 x 2 on a floor or roof, four
corners and the arrows between them on stairs. A removed tile turns grey with a cross.

In the game they are slabs its code places in front of the piece (their spacing and distance here are worked out). Here
one child object holds them all, and a Geometry Nodes modifier has a Removed switch per tile, which can be keyframed.
The colours are M_PBW_EditMode_Blocks' formula in plain nodes: the game's own is unlit and black under a sun in UE."""
import re
import types

import bpy

from . import env, hook

KEY = "mp_edit_grid"            # on the grid object: the piece's kind
FLIPPED = "mp_edit_flipped"     # a wall's grid on its +Y side
GROUP = "MP Edit Grid"
CELL, LEVEL = 5.12, 3.84        # the game's building cell, in metres
OFF_WALL, OVER_FLOOR, OVER_SLOPE = 0.35, 0.30, 0.45
TEXTURES = "/Game/Packages/DS_Fortnite_Mesh/"
BLUE, GREY = (0.012932429, 0.08963752, 0.29), (0.0886,) * 3     # BlueColor, and it desaturated
CORNERS = ((-1, 1), (1, 1), (-1, -1), (1, -1))
# the shape each edited piece already has: its removed tiles (walls: rows from the top left, seen from -Y)
REMOVED = {
    "wall": {"windowc": (4,), "windows": (3, 5), "windowside": (3,), "doorc": (4, 7), "doors": (3, 5, 6),
             "doorside": (3, 6), "archway": (4, 6, 7, 8), "archwaylarge": (3, 4, 6, 7), "archwaylg": (3, 4, 6, 7),
             "archwaylargesupport": (0, 1, 3, 4, 6, 7), "archwaysupportlarge": (0, 1, 3, 4, 6, 7),
             "archwaylgsupport": (0, 1, 3, 4, 6, 7), "brace": (3, 6, 7), "roofwall": (1, 2, 5), "halfwall": (0, 1, 2),
             "halfwalls": (0, 1, 2), "halfwalldoor": (0, 1, 2, 4, 7), "halfwalldoors": (0, 1, 2, 3, 6),
             "halfwallhalf": (0, 1, 2, 4, 5, 7, 8), "quarterwalls": (0, 1, 2, 3, 4, 5),
             "quarterwallhalf": (0, 1, 2, 3, 4, 5, 8), "solid": ()},
    "floor": {"floor": (), "balconys": (0, 1), "balconyo": (0, 1, 3), "balconyi": (1,), "balconyd": (1, 2)},
    "roof": {"roofc": (), "roofs": (0, 1), "roofo": (1,), "roofd": (0, 3), "roofi": (0, 1, 3)},
    "stair": {"stairw": (), "stairf": (1, 3), "stairt": (3,), "stairr": ()},
}
ARROWS = {"stairw": ((2, 0), (3, 1)), "stairf": ((2, 0),), "stairt": ((2, 0), (0, 1)), "stairr": ((2, 0), (0, 1), (1, 3))}


def shape(piece):
    """(kind, edit) of a building piece from its mesh's name, None for one the game doesn't edit."""
    m = re.match(r"PBW_[A-Z]+\d?_([A-Za-z]+)", piece.data.name) if piece.type == 'MESH' else None
    edit = m.group(1).lower() if m else ""
    return next(((kind, edit) for kind, edits in REMOVED.items() if edit in edits), None)


def of(piece):
    return next((o for o in piece.children if KEY in o), None)


def mirrored(tiles):
    return tuple(t // 3 * 3 + 2 - t % 3 for t in tiles)


# ------------------------------------------------------------ the tiles
def tiles(kind, edit):
    """[(centre, half size, first tile, second tile, slot)]: an arrow has the two tiles it joins."""
    if kind == "wall":
        return [(((t % 3 - 1) * CELL / 3, -OFF_WALL, (2.5 - t // 3) * LEVEL / 3), (0.8537, 0.064, 0.6144), t, t, 0)
                for t in range(9)]
    z = OVER_FLOOR if kind == "floor" else OVER_SLOPE
    step, half = (CELL / 3, 0.855) if kind == "stair" else (CELL / 4, 1.2288)
    at = [(x * step, y * step - CELL / 2, z) for x, y in CORNERS]
    out = [(at[t], (half, half, 0.064), t, t, 0) for t in range(4)]
    for a, b in ARROWS.get(edit, ()):
        out.append((tuple((p + q) / 2 for p, q in zip(at[a], at[b])), (0.5376, 0.855, 0.064), a, b, 2))
    return out


def _box(centre, half, kind, along):
    """A slab's corners and faces with their UVs: the whole picture on its large sides. `along`: an arrow's way."""
    signs = [(x, y, z) for z in (-1, 1) for y in (-1, 1) for x in (-1, 1)]
    faces = ((0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (3, 2, 6, 7), (2, 0, 4, 6), (1, 3, 7, 5))
    verts, uvs = [], []
    for s in signs:
        x, y, z = (a * h for a, h in zip(s, half))
        if along is not None:       # drawn pointing to +X
            x, y = along[0] * x - along[1] * y, along[1] * x + along[0] * y
        verts.append((centre[0] + x, centre[1] + y, centre[2] + z))
    for n, face in enumerate(faces):
        for v in face:
            x, y, z = ((c + 1) / 2 for c in signs[v])
            if along is not None:
                uvs.append((y, (1 - x) * 0.5916) if n < 2 else (y if n > 3 else x, 0.5916 + z * 0.1335))
            elif kind == "wall":
                uvs.append((x, y) if n < 2 else (x if n < 4 else y, z))
            else:
                uvs.append((x, y) if n < 2 else (x if n < 4 else y, z if kind == "floor" else 0.9 + z * 0.0999))
    return verts, faces, uvs


def _mesh(kind, edit, name):
    verts, faces, uvs, first, second, slots = [], [], [], [], [], []
    for centre, half, a, b, slot in tiles(kind, edit):
        along = tuple((q - p) // 2 for p, q in zip(CORNERS[a], CORNERS[b])) if a != b else None
        v, f, u = _box(centre, half, kind, along)
        faces += [tuple(i + len(verts) for i in face) for face in f]
        verts += v
        uvs += u
        first += [a] * len(f)
        second += [b] * len(f)
        slots += [slot] * len(f)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.uv_layers.new(name="UV0").uv.foreach_set("vector", [c for uv in uvs for c in uv])
    for key, values in (("mp_tile", first), ("mp_tile_b", second)):
        mesh.attributes.new(key, 'INT', 'FACE').data.foreach_set("value", values)
    mesh.polygons.foreach_set("material_index", slots)
    mesh.update()
    return mesh


# ------------------------------------------------------------ their materials
def _material(name, texture, colour, app, arrow=False):
    mat = bpy.data.materials.get(name)
    if mat is not None and mat.get(KEY):
        return mat
    rec = app.texture(TEXTURES + "%s.%s" % (texture, texture))
    image = env._load(rec["File"], int(rec.get("Width") or 0), int(rec.get("Height") or 0))
    image.colorspace_settings.name = env.COLORSPACE_SRGB
    mat = bpy.data.materials.new(name)
    mat[KEY] = 1
    mat.use_nodes = True
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    nodes.clear()

    def math(op, a, b):
        n = nodes.new("ShaderNodeMath")
        n.operation = op
        for socket, value in zip(n.inputs, (a, b)):
            if isinstance(value, bpy.types.NodeSocket):
                links.new(value, socket)
            else:
                socket.default_value = value
        return n.outputs[0]

    tex, split = nodes.new("ShaderNodeTexImage"), nodes.new("ShaderNodeSeparateColor")
    tex.image = image
    links.new(tex.outputs["Color"], split.inputs[0])
    k = split.outputs[0]
    if arrow:
        k = math('ADD', k, math('MULTIPLY', split.outputs[1], 0.5))
    k = math('MULTIPLY', k, k)
    if arrow:
        k = math('MULTIPLY', math('MINIMUM', k, 1.0), 0.5)
    mix = nodes.new("ShaderNodeMix")
    mix.data_type = 'RGBA'
    links.new(k, mix.inputs["Factor"])
    a, b = (s for s in mix.inputs if s.type == 'RGBA')
    a.default_value, b.default_value = (*colour, 1.0), (0.5, 0.5, 0.5, 1.0)
    glow, out = nodes.new("ShaderNodeEmission"), nodes.new("ShaderNodeOutputMaterial")
    links.new(next(s for s in mix.outputs if s.type == 'RGBA'), glow.inputs["Color"])
    glow.inputs["Strength"].default_value = 2.0
    links.new(glow.outputs[0], out.inputs["Surface"])
    for i, n in enumerate(nodes):
        n.location = (i * 220, 0)
    mat.diffuse_color = (*(min(1.0, 2 * c) for c in colour), 1.0)
    return mat


def _materials():
    job = types.SimpleNamespace(options={}, type=types.SimpleNamespace(name="MESH"))
    app = hook._session(job)["app"]
    return (_material("MP Edit Tile", "BlueprintTest1", BLUE, app), _material("MP Edit Removed", "BlueprintTestX", GREY, app),
            _material("MP Edit Arrow", "GroundArrowHighlight", BLUE, app, arrow=True))


# ------------------------------------------------------------ the Removed switches
def _group(count):
    """Removed tiles take the second material; an arrow goes with either of its tiles."""
    name = "%s %d" % (GROUP, count)
    if (g := bpy.data.node_groups.get(name)) is not None:
        return g
    g = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    g.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    g.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    for i in range(count):
        g.interface.new_socket("Tile %d Removed" % (i + 1), in_out='INPUT', socket_type='NodeSocketBool')
    new, link = g.nodes.new, g.links.new
    source, out = new("NodeGroupInput"), new("NodeGroupOutput")

    def removed(attribute):
        index = new("GeometryNodeInputNamedAttribute")
        index.data_type = 'INT'
        index.inputs["Name"].default_value = attribute
        pick = new("GeometryNodeIndexSwitch")
        pick.data_type = 'BOOLEAN'
        while len(pick.index_switch_items) < count:
            pick.index_switch_items.new()
        link(index.outputs[0], pick.inputs["Index"])
        for i in range(count):
            link(source.outputs[i + 1], pick.inputs[i + 1])
        return pick.outputs[0]

    def both(op, a, b):
        n = new("FunctionNodeBooleanMath")
        n.operation = op
        link(a, n.inputs[0])
        link(b, n.inputs[1])
        return n.outputs[0]

    gone = both('OR', removed("mp_tile"), removed("mp_tile_b"))
    slot, arrow = new("GeometryNodeInputMaterialIndex"), new("FunctionNodeCompare")
    arrow.data_type, arrow.operation = 'INT', 'EQUAL'
    a, b = (s for s in arrow.inputs if s.type == 'INT' and s.enabled)
    link(slot.outputs[0], a)
    b.default_value = 2
    drop, paint = new("GeometryNodeDeleteGeometry"), new("GeometryNodeSetMaterialIndex")
    drop.domain = 'FACE'
    link(source.outputs[0], drop.inputs["Geometry"])
    link(both('AND', gone, arrow.outputs[0]), drop.inputs["Selection"])
    link(drop.outputs[0], paint.inputs["Geometry"])
    link(gone, paint.inputs["Selection"])
    paint.inputs["Material Index"].default_value = 1
    link(paint.outputs[0], out.inputs[0])
    for i, n in enumerate(g.nodes):
        n.location = (i * 200, 0)
    return g


def switches(grid):
    """[(owner, property)] of the grid's Removed switches, for a layout or a value."""
    mod = grid.modifiers.get(GROUP)
    if mod is None or mod.node_group is None:
        return []
    ids = [s.identifier for s in mod.node_group.interface.items_tree
           if s.item_type == 'SOCKET' and s.in_out == 'INPUT' and s.socket_type == 'NodeSocketBool']
    try:
        return [(getattr(mod.properties.inputs, i), "value") for i in ids]
    except AttributeError:      # before Blender 5.2
        return [(mod, '["%s"]' % i) for i in ids]


def _get(owner, prop):
    return owner.value if prop == "value" else owner[prop[2:-2]]


def _set(owner, prop, value):
    if prop == "value":
        owner.value = value
    else:
        owner[prop[2:-2]] = value


def set_removed(grid, removed):
    for i, (owner, prop) in enumerate(switches(grid)):
        _set(owner, prop, i in removed)
    grid.update_tag()


def removed(grid):
    return tuple(i for i, s in enumerate(switches(grid)) if _get(*s))


def add(piece, flipped=False):
    """Give a piece its grid, on the shape it already has. Returns the grid object."""
    if (there := of(piece)) is not None:
        return there
    kind, edit = shape(piece)
    materials = _materials()        # first: an app that doesn't answer leaves nothing behind
    name = piece.name + " Edit Grid"
    grid = bpy.data.objects.new(name, _mesh(kind, edit, name))
    for mat in materials:
        grid.data.materials.append(mat)
    for c in piece.users_collection:
        c.objects.link(grid)
    grid.parent = piece
    grid.hide_select, grid.visible_shadow = True, False
    grid[KEY] = kind
    mod = grid.modifiers.new(GROUP, 'NODES')
    mod.node_group = _group(9 if kind == "wall" else 4)
    set_removed(grid, REMOVED[kind][edit])
    if flipped:
        flip(grid)
    return grid


def flip(grid):
    """A wall's grid to its other side, the same tiles removed."""
    if grid.get(KEY) != "wall":
        return
    grid[FLIPPED] = not grid.get(FLIPPED)
    grid.rotation_euler.z = 3.14159265 if grid[FLIPPED] else 0.0
    set_removed(grid, mirrored(removed(grid)))


def seen_from_behind(context, piece):
    """True when the view (else the camera) looks at a wall's +Y side."""
    view = getattr(context, "region_data", None)
    eye = view.view_matrix.inverted().translation if view is not None else \
        context.scene.camera.matrix_world.translation if context.scene.camera else None
    return eye is not None and (piece.matrix_world.inverted() @ eye).y > 0
