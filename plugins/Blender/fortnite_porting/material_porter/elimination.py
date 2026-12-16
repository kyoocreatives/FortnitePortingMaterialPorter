"""Fortnite's elimination (GameplayCue Athena.Rez.Out: GCN_RezOut) on an imported character.

What the game does (fpfork-private/docs/2026-12-13-elimination-effect.md): the skin glows into the blue grid hologram
(NewDissolveGradient, 0.5 s), its slots swap to CharacterDeRezShader, whose DissolveGradientPercentage follows the
cue's TransitionParam curve (1 -> 0 in 0.99 s) and eats the body from the head down, while NS_Player_Teleport_Out_Athena
(spawned on FX_Chest) throws digitize cubes that the suction pulls to User.PointPosition, and the teleportation drone
(BP_TeleportationDrone) plays NS_Drone_Teleport_Out_Athena from its BeamOrigin.

Here: two sphere empties, "Elim Origin" (FX_Chest, holding "Elim Progress", 0 to 1, which plays all of it: no
keyframes are set, the user times it) and "Elim Target" (the drone's BeamOrigin: User.PointPosition and the drone
system's place). Each part of the character gets mp_elim_t (seconds into the effect, driven by the progress), which its
exact materials read, and an "MP Elimination" Geometry Nodes modifier doing the swap. The derez front is aimed at the
target (DissolveAxis), the systems are the game's, replayed once and shown at the progress's time; the flat square
sprites are hidden and the cubes (Heavy_Cubes, from its compiled shader) get size, spread and pull-to-target controls.
"""
import json
import math
import urllib.parse
import urllib.request

import bpy
from mathutils import Vector

DEREZ = "/Game/Packages/Fortress_SharedMaterials/Base_Material/CharacterDeRezShader.CharacterDeRezShader"
SYSTEM = "/Game/Effects/Fort_Effects/Effects/Characters/Generic/ResIn/NS_Player_Teleport_Out_Athena.NS_Player_Teleport_Out_Athena"
DRONE_SYSTEM = "/FNGameplayCues/Effects/Fort_Effects/Effects/Characters/Generic/ResIn/NS_Drone_Teleport_Out_Athena.NS_Drone_Teleport_Out_Athena"
LIVE = ["NewDissolveGradient"]          # the skin's own game-driven parameter, built as a control (env.GAME_DRIVEN)

PROGRESS = "Elim Progress"              # on the origin empty: 0 intact .. 1 the effect is over
KEY = "mp_elim"                         # on the origin: the armature's name; on the target and pieces: the origin's
KEY_ROLE = "mp_elim_role"               # origin, target, light, effect, drone
TIME = "mp_elim_t"                      # on each part: seconds into the effect (driven), read by its materials
LENGTH = 3.5        # s at progress 1: the glow, then the drone's 3 s (Teleport Bot Lifespan)
GLOW = 0.5          # s: TFX_GlowCharacterMesh (EmissiveWarp 0 -> 1), then the slots swap
DISSOLVE = 0.9872   # s: TransitionParam's last key (its tangents' unit)
# the ResOut timeline plays at the CDO's Dissolve Timeline Playrate (1.0); when it finishes the pawn goes (the material
# alone keeps 3 %, the feet, at 0)
SPAN, END = DISSOLVE, 1.0
# TransitionParam (GCN_RezOut CurveFloat_4): cubic 1 -> 0, tangents per second
TANGENTS = (-3.2453454, -0.30705312)
# CharacterDeRezShader's opacity: visible while SphereMask(z, 0, 180 cm) stays above lerp(0, 1.5, 1 - percentage)
# by about EDGE (measured on its Blender build: d50 keeps 80 %, d25 25 %, d0 3 % of a body)
EDGE, LEADING, DIST = 0.42, 1.5, 180.0
TIMING = "MP Elimination Timing"
SWAP = "MP Elimination"
# flat square sprites (suction squares, square lines, remnants, the drone's squares): the cubes are Heavy_Cubes' meshes
HIDDEN_EMITTERS = {"effect": ("Sprite_Suction", "SquareLines", "Remnants"), "drone": ("Squares",)}
CUBES = "Heavy_Cubes"
CUBE_GROUP = "MP Elimination Cubes"
CUBE_VERSION = 2
SHIFT = "mp_elim_shift"   # on the cubes' points: frames each particle's life is moved by (born at the dissolve front)
RADIAL = "mp_elim_radial"  # on CharacterDeRezShader's group: its mask measured from Elim Origin (a sphere growing from it)
# the cubes' controls, on the origin: (default, min, max, description); density is the emitter's own (Effect Controls)
CONTROLS = {
    "Cube Size": (1.0, 0.05, 5.0, "The cubes' size, times this"),
    "Cube Spread": (0.5, 0.0, 2.0, "How far the cubes drift apart as they age: 1 as the game's, 0 they gather at the chest"),
    "Pull to Target": (0.8, 0.0, 1.0, "How far the cubes travel to Elim Target over their life: 0 none, 1 all the way"),
}
AIM = "mp_elim_aim"     # on the origin: the derez front's axis toward the target (JSON, UE units), for the UE bridge


def transition(u):
    """TransitionParam at u (0..1 of its 0.9872 s): the cue's cubic key pair."""
    m0, m1 = TANGENTS[0] * DISSOLVE, TANGENTS[1] * DISSOLVE
    return (2 * u ** 3 - 3 * u ** 2 + 1) + m0 * (u ** 3 - 2 * u ** 2 + u) + m1 * (u ** 3 - u ** 2)


# ------------------------------------------------------------------ finding the character

def rig_of(obj):
    """The armature of the active object (itself, its parent, or what deforms it)."""
    if obj is None:
        return None
    if obj.type == 'ARMATURE':
        return obj
    for m in getattr(obj, "modifiers", ()):
        if m.type == 'ARMATURE' and m.object is not None:
            return m.object
    return obj.parent if obj.parent is not None and obj.parent.type == 'ARMATURE' else None


def parts(rig):
    return [o for o in bpy.data.objects if o.type == 'MESH' and any(m.type == 'ARMATURE' and m.object == rig for m in o.modifiers)]


def origin_of(obj):
    """The elimination's origin empty for any of its objects or its character."""
    if obj is None:
        return None
    if obj.get(KEY_ROLE) == "origin":
        return obj
    name = obj.get(KEY)
    if name and (o := bpy.data.objects.get(str(name))) is not None and o.get(KEY_ROLE) == "origin":
        return o
    rig = rig_of(obj)
    return next((o for o in bpy.data.objects if o.get(KEY_ROLE) == "origin" and rig is not None and o.get(KEY) == rig.name), None)


def _chest(rig):
    """World position of FX_Chest (the system's spawn socket), else the chest bone, else 70 % up the character."""
    bones = {b.name.lower(): b for b in rig.pose.bones}
    for name in ("fx_chest", "spine_05", "spine_04", "spine_03"):
        if name in bones:
            return rig.matrix_world @ bones[name].head
    lo, hi = _bounds(parts(rig) or [rig])
    return Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z + 0.7 * (hi.z - lo.z)))


def _bounds(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    return Vector(tuple(min(p[i] for p in pts) for i in range(3))), Vector(tuple(max(p[i] for p in pts) for i in range(3)))


# ------------------------------------------------------------------ drivers

def _drive(owner, path, origin, expr, index=-1, prop=PROGRESS):
    fc = owner.driver_add(path, index) if index >= 0 else owner.driver_add(path)
    d = fc.driver
    d.type = 'SCRIPTED'
    while d.variables:
        d.variables.remove(d.variables[0])
    v = d.variables.new()
    v.name = "p"
    v.type = 'SINGLE_PROP'
    v.targets[0].id_type = 'OBJECT'
    v.targets[0].id = origin
    v.targets[0].data_path = '["%s"]' % prop
    d.expression = expr
    return fc


def _time_expr():
    return "p*%g" % LENGTH


# ------------------------------------------------------------------ materials

def _math(tree, op, a, b=None, clamp=False, at=(0, 0), c=None):
    n = tree.nodes.new("ShaderNodeMath")
    n.operation = op
    n.use_clamp = clamp
    n.location = at
    for i, x in enumerate((a, b, c)):
        if x is None:
            continue
        if isinstance(x, (int, float)):
            n.inputs[i].default_value = x
        else:
            tree.links.new(x, n.inputs[i])
    return n.outputs[0]


def timing_group():
    """Shader group: Time (s) -> Glow (NewDissolveGradient), Dissolve (DissolveGradientPercentage), as the cue's
    timelines give them."""
    g = bpy.data.node_groups.get(TIMING)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(TIMING, "ShaderNodeTree")
    g.interface.new_socket("Time", in_out='INPUT', socket_type='NodeSocketFloat')
    g.interface.new_socket("Glow", in_out='OUTPUT', socket_type='NodeSocketFloat')
    g.interface.new_socket("Dissolve", in_out='OUTPUT', socket_type='NodeSocketFloat')
    gi, go = g.nodes.new("NodeGroupInput"), g.nodes.new("NodeGroupOutput")
    gi.location, go.location = (-900, 0), (700, 0)
    t = gi.outputs["Time"]
    glow = _math(g, 'DIVIDE', t, GLOW, clamp=True, at=(-600, 200))
    u = _math(g, 'DIVIDE', _math(g, 'SUBTRACT', t, GLOW, at=(-700, -100)), SPAN, clamp=True, at=(-500, -100))
    u2 = _math(g, 'MULTIPLY', u, u, at=(-300, -100))
    u3 = _math(g, 'MULTIPLY', u2, u, at=(-300, -250))
    m0, m1 = TANGENTS[0] * DISSOLVE, TANGENTS[1] * DISSOLVE
    # (2u3 - 3u2 + 1) + m0 (u3 - 2u2 + u) + m1 (u3 - u2)
    h00 = _math(g, 'MULTIPLY_ADD', u3, 2.0, at=(50, 0), c=_math(g, 'MULTIPLY_ADD', u2, -3.0, at=(-150, 50), c=1.0))
    h10 = _math(g, 'ADD', _math(g, 'SUBTRACT', u3, _math(g, 'MULTIPLY', u2, 2.0, at=(-150, -250)), at=(0, -200)), u, at=(150, -200))
    h11 = _math(g, 'SUBTRACT', u3, u2, at=(150, -350))
    dis = _math(g, 'ADD', h00, _math(g, 'ADD', _math(g, 'MULTIPLY', h10, m0, at=(300, -200)),
                                    _math(g, 'MULTIPLY', h11, m1, at=(300, -350)), at=(450, -250)), clamp=True, at=(550, -50))
    g.links.new(glow, go.inputs["Glow"])
    g.links.new(dis, go.inputs["Dissolve"])
    return g


def _root(mat):
    return next((n for n in mat.node_tree.nodes if n.bl_idname == "ShaderNodeGroup" and n.node_tree is not None
                 and n.node_tree.name.startswith("MP ")), None) if mat and mat.use_nodes else None


def _wire(mat, inputs):
    """Feed the root group's inputs {name: timing output} from the object's mp_elim_t. Returns what it fed."""
    root = _root(mat)
    if root is None:
        return []
    fed = []
    tree = mat.node_tree
    timing = next((n for n in tree.nodes if n.bl_idname == "ShaderNodeGroup" and n.node_tree and n.node_tree.name == TIMING), None)
    for name, out in inputs.items():
        sock = next((s for s in root.inputs if s.name == name), None)
        if sock is None:
            continue
        if timing is None:
            attr = tree.nodes.new("ShaderNodeAttribute")
            attr.attribute_type = 'OBJECT'
            attr.attribute_name = TIME
            attr.label = "elimination time (s)"
            attr.location = root.location + Vector((-600, 300))
            timing = tree.nodes.new("ShaderNodeGroup")
            timing.node_tree = timing_group()
            timing.location = root.location + Vector((-350, 300))
            tree.links.new(attr.outputs["Fac"], timing.inputs["Time"])
        tree.links.new(timing.outputs[out], sock)
        fed.append(name)
    return fed


def _job(mat):
    from . import rebase
    return rebase._job(mat)


def live_materials(objs, report):
    """Rebuild the parts' exact materials with NewDissolveGradient live, put them in their slots, feed it."""
    from . import build, hook, params, rebase
    done = {}
    for o in objs:
        for slot in o.material_slots:
            mat = slot.material
            if mat is None or not mat.get(build.KEY_PATH) or mat.get(KEY) == "derez":
                continue
            if mat.name in done:
                new = done[mat.name]
            elif mat.get("mp_live"):
                new = mat
            else:
                data = {"Path": mat[build.KEY_PATH], "Name": mat.get("OriginalName") or mat.name, "MPLive": LIVE}
                if (on := rebase.current(mat)) is not None:
                    data["MPRebase"] = on
                if overlay := mat.get(hook.KEY_OVERLAY):
                    data["MPOverlay"] = json.loads(overlay)
                new = hook.build_exact(_job(mat), data, obj=o)
                if new is None:
                    report("%s: not rebuilt (is the FP app running?), it keeps its look until the swap" % mat.name)
                    new = mat
                else:
                    for key in ("Hash", "OriginalName", "MPRimLight", "MPSubsurface", params.KEY_OVERRIDES, rebase.KEY):
                        if key in mat and key not in new:
                            new[key] = mat[key]
                    params.apply_overrides(new)
                    new["mp_live"] = 1
                done[mat.name] = new
            if new is not mat:
                slot.material = new
            _wire(new, {"NewDissolveGradient": "Glow"})


def derez_material(obj, report):
    """CharacterDeRezShader, exact, its percentage fed by the object's mp_elim_t (one for every character)."""
    from . import build, hook
    mat = next((m for m in bpy.data.materials if m.get(build.KEY_PATH) == DEREZ and m.get(KEY) == "derez"), None)
    if mat is None:
        mat = hook.build_exact(_job(obj.material_slots[0].material) if obj.material_slots and obj.material_slots[0].material
                               else _plain_job(), {"Path": DEREZ, "Name": "CharacterDeRezShader"}, obj=obj)
        if mat is None:
            report("CharacterDeRezShader not built (is the FP app running?): a stand-in dissolves instead")
            return _stand_in_derez()
        mat[KEY] = "derez"
    _wire(mat, {"DissolveGradientPercentage": "Dissolve"})
    return mat


def _plain_job():
    import types
    return types.SimpleNamespace(options={"RimLight": False}, type=types.SimpleNamespace(name="MESH"))


def _stand_in_derez():
    """Without the app: the hologram blue, cut top-down by the same front (not the game's material)."""
    mat = bpy.data.materials.get("MP Elimination Stand-in") or bpy.data.materials.new("MP Elimination Stand-in")
    mat[KEY] = "derez"
    mat.use_nodes = True
    mat.surface_render_method = 'DITHERED'
    t = mat.node_tree
    t.nodes.clear()
    out = t.nodes.new("ShaderNodeOutputMaterial")
    bsdf = t.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (0.058, 0.311, 0.4, 1)
    bsdf.inputs["Emission Color"].default_value = (0.0, 0.64, 1.0, 1)
    bsdf.inputs["Emission Strength"].default_value = 1.5
    mix = t.nodes.new("ShaderNodeMixShader")
    t.links.new(t.nodes.new("ShaderNodeBsdfTransparent").outputs[0], mix.inputs[1])
    t.links.new(bsdf.outputs[0], mix.inputs[2])
    t.links.new(mix.outputs[0], out.inputs["Surface"])
    attr = t.nodes.new("ShaderNodeAttribute")
    attr.attribute_type, attr.attribute_name = 'OBJECT', TIME
    timing = t.nodes.new("ShaderNodeGroup")
    timing.node_tree = timing_group()
    t.links.new(attr.outputs["Fac"], timing.inputs["Time"])
    rest = t.nodes.new("ShaderNodeAttribute")
    rest.attribute_name = "rest_position"
    sep = t.nodes.new("ShaderNodeSeparateXYZ")
    t.links.new(rest.outputs["Vector"], sep.inputs[0])
    mask = _math(t, 'SUBTRACT', 1.0, _math(t, 'DIVIDE', _math(t, 'MULTIPLY', sep.outputs["Z"], 100.0), DIST), clamp=True)
    thr = _math(t, 'MULTIPLY', _math(t, 'SUBTRACT', 1.0, timing.outputs["Dissolve"]), LEADING)
    t.links.new(_math(t, 'GREATER_THAN', _math(t, 'SUBTRACT', mask, thr), -EDGE), mix.inputs[0])
    return mat


def swap_group():
    """Geometry Nodes: from Swap At (s) on, every face gets the dissolve material (the game's MIDs on every slot)."""
    g = bpy.data.node_groups.get(SWAP)
    if g is not None:
        return g
    g = bpy.data.node_groups.new(SWAP, "GeometryNodeTree")
    g.is_modifier = True
    g.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    g.interface.new_socket("Time", in_out='INPUT', socket_type='NodeSocketFloat').description = "Seconds into the elimination (driven)"
    g.interface.new_socket("Material", in_out='INPUT', socket_type='NodeSocketMaterial')
    g.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    gi, go = g.nodes.new("NodeGroupInput"), g.nodes.new("NodeGroupOutput")
    gi.location, go.location = (-400, 0), (300, 0)
    sm = g.nodes.new("GeometryNodeSetMaterial")
    cmp = g.nodes.new("FunctionNodeCompare")
    cmp.data_type, cmp.operation = 'FLOAT', 'GREATER_EQUAL'
    cmp.inputs["B"].default_value = GLOW
    g.links.new(gi.outputs["Time"], cmp.inputs["A"])
    g.links.new(gi.outputs["Geometry"], sm.inputs["Geometry"])
    g.links.new(cmp.outputs["Result"], sm.inputs["Selection"])
    g.links.new(gi.outputs["Material"], sm.inputs["Material"])
    # the material keeps the feet (3 %) at 0: they go once the front is through (a see-through material, not a
    # deletion: the cube cloud is spawned on this geometry)
    gone = g.nodes.new("FunctionNodeCompare")
    gone.data_type, gone.operation = 'FLOAT', 'GREATER_EQUAL'
    gone.inputs["B"].default_value = GLOW + END * SPAN
    g.links.new(gi.outputs["Time"], gone.inputs["A"])
    hide = g.nodes.new("GeometryNodeSetMaterial")
    hide.inputs["Material"].default_value = _hidden_material()
    g.links.new(sm.outputs["Geometry"], hide.inputs["Geometry"])
    g.links.new(gone.outputs["Result"], hide.inputs["Selection"])
    g.links.new(hide.outputs["Geometry"], go.inputs["Geometry"])
    return g


HIDDEN = "MP Elimination Gone"


def _hidden_material():
    mat = bpy.data.materials.get(HIDDEN)
    if mat is None:
        mat = bpy.data.materials.new(HIDDEN)
        mat[KEY] = "gone"
        mat.use_nodes = True
        mat.surface_render_method = 'DITHERED'
        t = mat.node_tree
        t.nodes.clear()
        out = t.nodes.new("ShaderNodeOutputMaterial")
        t.links.new(t.nodes.new("ShaderNodeBsdfTransparent").outputs[0], out.inputs["Surface"])
    return mat


def _input_id(tree, name):
    return next(i.identifier for i in tree.interface.items_tree if i.item_type == 'SOCKET' and i.in_out == 'INPUT' and i.name == name)


def _mod_input(mod, name):
    """A Geometry Nodes modifier's input by its socket name (Blender 5: modifier.properties.inputs)."""
    return getattr(mod.properties.inputs, _input_id(mod.node_group, name))


def _mod_set(mod, name, value):
    _mod_input(mod, name).value = value


def _mod_drive(mod, name, origin):
    _drive(_mod_input(mod, name), "value", origin, _time_expr())


# ------------------------------------------------------------------ the game's system (CPU emitters)

def import_system(report, settings=None, path=SYSTEM):
    """A game system exported by the FP app (effect-payload: by path, no Effects listing) and imported here; its root
    empty, or None. settings: import option overrides ("Name:Value;...")."""
    from . import hook
    query = {"path": path}
    if settings:
        query["settings"] = settings
    url = "%s/effect-payload?%s" % (hook.URL, urllib.parse.urlencode(query))
    try:
        with urllib.request.urlopen(url, timeout=300) as r:
            result = json.loads(r.read())
    except Exception as e:      # the app closed, or older than the route
        report("%s not imported (%s): is the FP app running?" % (path.rsplit(".", 1)[-1], e))
        return None
    if not result.get("Exports"):
        report("The app exported nothing for %s" % path.rsplit(".", 1)[-1])
        return None
    from ..processing.importer import Importer
    before = set(bpy.data.objects)
    Importer.Import(json.dumps(result))
    new = [o for o in bpy.data.objects if o not in before]
    return next((o for o in new if o.get("mp_effect") == "System"), None)


def _ue_point(p, scale):
    """A Blender world point as UE world units (cm), Y mirrored."""
    return [p.x / scale, -p.y / scale, p.z / scale]


def setup_system(origin, rig, root, start, report):
    """The game's system on the character at the swap, User.PointPosition at the target. Its GPU emitters (Heavy_Cubes:
    the body breaking into cubes, Remnants) run their compiled shaders, the skeletal mesh read from the armature."""
    from . import effect_replay
    target = _target(origin)
    effect_replay.attach(root, rig)
    root.location = rig.matrix_world.inverted() @ origin.matrix_world.translation
    root[KEY], root[KEY_ROLE] = origin.name, "effect"
    scale = float(root.get("mp_effect_scale", 0.01))
    if target is not None:
        root["User.PointPosition"] = _ue_point(target.matrix_world.translation, scale)
    _stand_in_sockets(root, rig)
    _play(root, report)


# the FX sockets the cue's systems read, for skeletons without them (older bodies): the bone each stands on
FX_SOCKETS = {"fx_chest": ("spine_05", "spine_04", "spine_03"), "fx_head": ("head",), "root_effect": ("root",)}


def _stand_in_sockets(root, rig):
    """Missing FX sockets put on their nearest bones, so the flare, suction and drone beam start on the body rather
    than at the armature's origin."""
    import base64, zlib
    from .effect_replay import stand
    bones = {b.name.lower(): b.name for b in rig.data.bones}
    text = bpy.data.texts.get(str(root.get(stand.KEY_PROGRAM) or ""))
    if text is None:
        return
    data = json.loads(zlib.decompress(base64.b64decode(text.as_string().replace("\n", ""))).decode("utf-8"))
    sockets = data.get("Sockets") or {}
    added = False
    for name, on in FX_SOCKETS.items():
        bone = next((bones[n] for n in on if n in bones), None)
        if name in bones or name in sockets or bone is None:
            continue
        sockets[name] = {"Bone": bone, "Location": {"X": 0, "Y": 0, "Z": 0},
                         "Rotation": {"Pitch": 0, "Yaw": 0, "Roll": 0}, "Scale": {"X": 1, "Y": 1, "Z": 1}}
        added = True
    if not added:
        return
    data["Sockets"] = sockets
    packed = base64.b64encode(zlib.compress(json.dumps(data).encode("utf-8"))).decode("ascii")
    text.clear()
    text.write("\n".join(packed[i:i + 4000] for i in range(0, len(packed), 4000)))


def cube_group():
    """Geometry Nodes on the cubes' points (before they are drawn): their spread around the chest eased in with
    age, pulled to the target over their life, their size scaled."""
    g = bpy.data.node_groups.get(CUBE_GROUP)
    if g is not None and g.get("mp_version") == CUBE_VERSION:
        return g
    if g is None:
        g = bpy.data.node_groups.new(CUBE_GROUP, "GeometryNodeTree")
    g.nodes.clear()
    g.interface.clear()
    g["mp_version"] = CUBE_VERSION
    g.is_modifier = True
    face = g.interface
    face.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    face.new_socket("Origin", in_out='INPUT', socket_type='NodeSocketObject')
    face.new_socket("Target", in_out='INPUT', socket_type='NodeSocketObject')
    for name, (default, lo, hi, text) in CONTROLS.items():
        sock = face.new_socket(name, in_out='INPUT', socket_type='NodeSocketFloat')
        sock.default_value, sock.min_value, sock.max_value, sock.description = default, lo, hi, text
    face.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    n, links = g.nodes, g.links
    gi, go = n.new("NodeGroupInput"), n.new("NodeGroupOutput")

    def vmath(op, a, b=None):
        node = n.new("ShaderNodeVectorMath")
        node.operation = op
        links.new(a, node.inputs[0])
        if b is not None:
            links.new(b, node.inputs[1 if op != 'SCALE' else 3])
        return node.outputs[0]

    def fmath(op, a, b):
        node = n.new("ShaderNodeMath")
        node.operation = op
        for sock, v in zip(node.inputs, (a, b)):
            if hasattr(v, "is_linked"):
                links.new(v, sock)
            else:
                sock.default_value = v
        return node.outputs[0]

    def where(name):
        info = n.new("GeometryNodeObjectInfo")
        info.transform_space = 'RELATIVE'
        links.new(gi.outputs[name], info.inputs["Object"])
        return info.outputs["Location"]

    def attr(name, kind):
        a = n.new("GeometryNodeInputNamedAttribute")
        a.data_type = kind
        a.inputs["Name"].default_value = name
        return a.outputs[0]

    # each cube born when the dissolve front reaches it (mp_elim_shift, frames: after_play), its whole life moved
    shifted = n.new("GeometryNodeStoreNamedAttribute")
    shifted.data_type, shifted.domain = 'INT', 'POINT'
    shifted.inputs["Name"].default_value = "mp_frame"
    links.new(gi.outputs["Geometry"], shifted.inputs["Geometry"])
    add = n.new("FunctionNodeIntegerMath")
    add.operation = 'ADD'
    links.new(attr("mp_frame", 'INT'), add.inputs[0])
    links.new(attr(SHIFT, 'INT'), add.inputs[1])
    links.new(add.outputs[0], shifted.inputs["Value"])
    pos = n.new("GeometryNodeInputPosition").outputs[0]
    chest, target = where("Origin"), where("Target")
    age = fmath('MINIMUM', fmath('MAXIMUM', attr("mp_age", 'FLOAT'), 0.0), 1.0)
    ease = fmath('SUBTRACT', 1.0, fmath('POWER', fmath('SUBTRACT', 1.0, age), 2.0))      # quick, then settling
    spread = fmath('ADD', 1.0, fmath('MULTIPLY', fmath('SUBTRACT', gi.outputs["Cube Spread"], 1.0), ease))
    out = vmath('ADD', chest, vmath('SCALE', vmath('SUBTRACT', pos, chest), spread))
    mix = n.new("ShaderNodeMix")
    mix.data_type = 'VECTOR'
    links.new(fmath('MULTIPLY', gi.outputs["Pull to Target"], ease), mix.inputs[0])
    links.new(out, mix.inputs[4])
    links.new(target, mix.inputs[5])
    setp = n.new("GeometryNodeSetPosition")
    links.new(shifted.outputs[0], setp.inputs["Geometry"])
    links.new(mix.outputs[1], setp.inputs["Position"])
    last = setp.outputs[0]
    for name in ("mp_scale", "mp_size"):
        store = n.new("GeometryNodeStoreNamedAttribute")
        store.data_type, store.domain = 'FLOAT_VECTOR', 'POINT'
        store.inputs["Name"].default_value = name
        links.new(last, store.inputs["Geometry"])
        links.new(vmath('SCALE', attr(name, 'FLOAT_VECTOR'), gi.outputs["Cube Size"]), store.inputs["Value"])
        last = store.outputs[0]
    links.new(last, go.inputs["Geometry"])
    return g


def _cube_controls(obj, origin):
    """The cube group before the cubes are drawn, its inputs driven by the origin's controls."""
    mod = obj.modifiers.get(CUBE_GROUP) or obj.modifiers.new(CUBE_GROUP, 'NODES')
    mod.node_group = cube_group()
    obj.modifiers.move(obj.modifiers.find(CUBE_GROUP), 0)
    _mod_set(mod, "Origin", origin)
    _mod_set(mod, "Target", _target(origin))
    for name in CONTROLS:
        _drive(_mod_input(mod, name), "value", origin, "p", prop=name)


def _body(origin):
    """(Elim Origin in the body's reference-pose space, UE cm; the farthest vertex from it, cm; the part whose space
    that is), or None. CharacterDeRezShader reads PreSkinnedPosition: (x, -y, z) x 100 of the mesh's own coordinates."""
    import numpy as np
    rig = bpy.data.objects.get(str(origin.get(KEY) or ""))
    objs = parts(rig) if rig is not None else []
    if not objs:
        return None
    first = objs[0]
    o = first.matrix_world.inverted() @ origin.matrix_world.translation
    centre = np.array((o.x, -o.y, o.z)) * 100.0
    far = 1.0
    for ob in objs:
        co = np.empty(len(ob.data.vertices) * 3, np.float32)
        ob.data.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3) * np.array((100.0, -100.0, 100.0))
        if len(co):
            far = max(far, float(np.sqrt(((co - centre) ** 2).sum(1)).max()))
    return centre, far, first


def _front_time(m):
    """Seconds after the swap the derez front takes to reach a point whose mask is m (0 at the origin, 1 the
    farthest vertex): the point goes once lerp(0, LEADING, 1 - percentage) passes it by EDGE."""
    for k in range(201):
        u = k / 200.0
        if LEADING * (1.0 - min(max(transition(u), 0.0), 1.0)) - m >= EDGE:
            return u * SPAN
    return SPAN


def _birth_at_front(obj, origin, fps):
    """Each cube's life moved so it is born when the front (growing from Elim Origin) reaches where it starts."""
    import numpy as np
    body = _body(origin)
    me = obj.data
    # a particle is known by its MaterialRandom (constant over its life; GPU particles keep no ID here)
    if body is None or "mp_frame" not in me.attributes or "mp_random" not in me.attributes or not len(me.vertices):
        return
    centre, far, first = body
    n = len(me.vertices)
    frame = np.empty(n, np.int32)
    me.attributes["mp_frame"].data.foreach_get("value", frame)
    pid = np.empty(n, np.float32)
    me.attributes["mp_random"].data.foreach_get("value", pid)
    co = np.empty(n * 3, np.float32)
    me.vertices.foreach_get("co", co)
    world = np.c_[co.reshape(-1, 3), np.ones(n)] @ np.array(obj.matrix_world).T
    local = world @ np.array(first.matrix_world.inverted()).T
    pos = local[:, :3] * np.array((100.0, -100.0, 100.0))
    shift = np.zeros(n, np.int32)
    order = np.lexsort((frame, pid))
    ids, starts = np.unique(pid[order], return_index=True)
    bounds = list(starts) + [n]
    for k in range(len(ids)):
        rows = order[bounds[k]:bounds[k + 1]]
        born = rows[0]                      # its first frame
        m = min(float(np.sqrt(((pos[born] - centre) ** 2).sum())) / far, 1.0)
        shift[rows] = int(round(_front_time(m) * fps)) - int(frame[born])
    attr = me.attributes.get(SHIFT) or me.attributes.new(SHIFT, 'INT', 'POINT')
    attr.data.foreach_set("value", shift)
    me.update()


def _radial_group(group):
    """CharacterDeRezShader's mask, 1 - |dot(P, DissolveAxis)| / dist, measured from a point instead: the dot
    becomes dist - |P| (P = PreSkinned + PivotPostionOffset, the pivot at -origin), so the body goes from Elim Origin
    out. Blender only: UE's material keeps the axis (aimed at the target)."""
    if group is None or group.get(RADIAL):
        return
    dot = next((nd for nd in group.nodes if nd.bl_idname == "ShaderNodeVectorMath" and nd.operation == 'DOT_PRODUCT'
                and any(l.from_socket.name == "DissolveAxis" for i in nd.inputs for l in i.links)), None)
    gi = next((nd for nd in group.nodes if nd.bl_idname == "NodeGroupInput"), None)
    if dot is None or gi is None or "dist" not in gi.outputs:
        return
    source = next((l.from_socket for l in dot.inputs[0].links), None)
    users = [l.to_socket for l in dot.outputs["Value"].links]
    if source is None or not users:
        return
    length = group.nodes.new("ShaderNodeVectorMath")
    length.operation = 'LENGTH'
    length.label = "distance from Elim Origin"
    length.location = dot.location + Vector((0, -160))
    group.links.new(source, length.inputs[0])
    sub = group.nodes.new("ShaderNodeMath")
    sub.operation = 'SUBTRACT'
    sub.label = "dist - distance (elimination: from the origin out)"
    sub.location = dot.location + Vector((180, -160))
    group.links.new(gi.outputs["dist"], sub.inputs[0])
    group.links.new(length.outputs["Value"], sub.inputs[1])
    for to in users:
        group.links.new(sub.outputs[0], to)
    group[RADIAL] = 1


def aim(origin):
    """CharacterDeRezShader's front. Blender: a sphere growing from Elim Origin (_radial_group), pivot at -origin,
    dist the farthest vertex. UE (the bridge sends `mp_elim_aim`): the game's 1D mask, SphereMask(dot(PreSkinned +
    pivot, DissolveAxis), 0, dist), its axis toward the target and spanning the body, the side facing it first."""
    import numpy as np
    rig = bpy.data.objects.get(str(origin.get(KEY) or ""))
    target = _target(origin)
    objs = parts(rig) if rig is not None else []
    body = _body(origin)
    if target is None or not objs or body is None:
        return
    centre, far, first = body
    lo, hi = _bounds(objs)
    d = target.matrix_world.translation - (lo + hi) / 2
    if d.length < 1e-6:
        d = Vector((0.0, 0.0, 1.0))
    local = (first.matrix_world.inverted().to_3x3() @ d).normalized()
    axis = np.array((local.x, -local.y, local.z))
    proj = []
    for o in objs:
        co = np.empty(len(o.data.vertices) * 3, np.float32)
        o.data.vertices.foreach_get("co", co)
        proj.append(co.reshape(-1, 3) * np.array((100.0, -100.0, 100.0)) @ axis)
    proj = np.concatenate(proj)
    low, high = float(proj.min()), float(proj.max())
    origin[AIM] = json.dumps({"axis": [float(v) for v in axis] + [0.0], "pivot": [float(v) for v in -low * axis] + [0.0],
                              "dist": max(high - low, 1.0)})
    values = {"DissolveAxis": [0.0, 0.0, 1.0, 0.0], "PivotPostionOffset": [float(v) for v in -centre] + [0.0], "dist": far}
    for mat in [m for m in bpy.data.materials if m.get(KEY) == "derez"]:
        root = _root(mat)
        if root is None:
            continue
        _radial_group(root.node_tree)
        for sock in root.inputs:
            if sock.name in values:
                v = values[sock.name]
                sock.default_value = v[:len(sock.default_value)] if isinstance(v, list) else v


# ------------------------------------------------------------------ the whole effect

def setup_drone(origin, target, rig, root, start, report):
    """NS_Drone_Teleport_Out_Athena at the target (the drone's BeamOrigin), from the swap. It samples the eliminated
    character's bones (its User.SkeletalMesh): held by the armature like the player's system."""
    from . import effect_replay
    effect_replay.attach(root, rig)
    root.location = rig.matrix_world.inverted() @ target.matrix_world.translation
    root[KEY], root[KEY_ROLE] = origin.name, "drone"
    _stand_in_sockets(root, rig)
    _play(root, report)


def _play(root, report):
    """Replay a system over the effect's length from the scene's first frame; Elim Progress then picks its frame."""
    from . import effect_replay, effects
    scene = bpy.context.scene
    fps = scene.render.fps / scene.render.fps_base
    for node in root.children:
        if node.get(effects.KEY_EMITTER) in HIDDEN_EMITTERS.get(root.get(KEY_ROLE), ()):
            node["fpmp_fx_density"] = 0.0      # the property's value without its update (no second replay)
    root["Start Frame"] = scene.frame_start
    root["Loop"] = False
    end = scene.frame_end
    scene.frame_end = max(end, scene.frame_start + int(math.ceil((LENGTH - GLOW) * fps)) + 1)
    try:
        for line in effect_replay.play(root):
            report(line)
    finally:
        scene.frame_end = end


def after_play(root):
    """effect_replay's hook, after every play of one of its systems (Effect Controls replay them too): each piece's
    frame follows Elim Progress, the square sprites stay hidden, the cubes get their controls."""
    from . import effects
    from .effect_replay import stand
    origin = bpy.data.objects.get(str(root.get(KEY) or ""))
    role = root.get(KEY_ROLE)
    if origin is None or origin.get(KEY_ROLE) != "origin" or role not in ("effect", "drone"):
        return
    scene = bpy.context.scene
    fps = scene.render.fps / scene.render.fps_base
    pieces = {}
    for node in root.children:
        for piece in node.children:
            pieces[piece.name] = node.get(effects.KEY_EMITTER)
    for obj in list(bpy.data.objects):
        mod = obj.modifiers.get("Particles") if obj.get(stand.KEY_ROOT) == root else None
        if mod is None or mod.node_group is None:
            continue
        emitter = next((e for name, e in pieces.items() if obj.name.startswith(name + " particles")), None)
        if emitter in HIDDEN_EMITTERS.get(role, ()):
            obj.hide_render = obj.hide_viewport = True
            continue
        _mod_set(mod, "Loop", False)
        # the replay frame = seconds since the swap at the progress, whatever the scene frame
        _drive(_mod_input(mod, "Start Frame"), "value", origin, "frame-(p*%g-%g)*%g" % (LENGTH, GLOW, fps))
        if emitter == CUBES:
            _birth_at_front(obj, origin, fps)
            _cube_controls(obj, origin)


def cube_emitter(origin):
    """The Heavy_Cubes emitter's empty (its Density is the cubes' spawn count, the game's own)."""
    from . import effects
    return next((n for o in bpy.data.objects if o.get(KEY_ROLE) == "effect" and o.get(KEY) == origin.name
                 for n in o.children if n.get(effects.KEY_EMITTER) == CUBES), None)


def _target(origin):
    return next((o for o in bpy.data.objects if o.get(KEY_ROLE) == "target" and o.get(KEY) == origin.name), None)


def _collection(context, name):
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
        context.scene.collection.children.link(col)
    return col


def _link(col, obj):
    if obj.name not in col.objects:
        col.objects.link(obj)


def add(context, rig, frame=None, game_particles=True, report=print, settings=None):
    """The elimination on the armature's character, starting at `frame` (default: the current one). Returns the origin."""
    scene = context.scene
    frame = scene.frame_current if frame is None else frame
    fps = scene.render.fps / scene.render.fps_base
    objs = parts(rig)
    if not objs:
        raise ValueError("%s deforms no mesh" % rig.name)
    col = _collection(context, "Elimination %s" % rig.name)
    origin = origin_of(rig)
    if origin is None:
        origin = bpy.data.objects.new("Elim Origin", None)
        origin.empty_display_type = 'SPHERE'
        origin.empty_display_size = 0.12
        origin.location = _chest(rig)
        origin[KEY], origin[KEY_ROLE] = rig.name, "origin"
        # the timing, for whatever else plays it (the UE bridge sets the game materials' parameters from it)
        origin["mp_elim_timing"] = json.dumps({"length": LENGTH, "glow": GLOW, "span": SPAN, "end": END,
                                               "curve": DISSOLVE, "tangents": TANGENTS})
        _link(col, origin)
    if PROGRESS not in origin:
        origin[PROGRESS] = 0.0
    ui = origin.id_properties_ui(PROGRESS)
    ui.update(min=0.0, max=1.0, soft_min=0.0, soft_max=1.0, description="0: the character as it is; 1: the elimination "
              "is over (%.1f s: glow %.1f s, dissolve %.2f s, then the drone's effect)" % (LENGTH, GLOW, SPAN))
    target = _target(origin)
    if target is None:
        target = bpy.data.objects.new("Elim Target", None)
        target.empty_display_type = 'SPHERE'
        target.empty_display_size = 0.2
        # the drone's BeamOrigin (where the game spawns the drone isn't in its data): a body-width aside, above the chest
        target.location = origin.location + Vector((-0.9, 0.0, 0.45))
        target[KEY], target[KEY_ROLE] = origin.name, "target"
        _link(col, target)
    # Elim Progress drives everything; no keyframes (the user times it)
    for name, (default, lo, hi, text) in CONTROLS.items():
        if name not in origin:
            origin[name] = default
        origin.id_properties_ui(name).update(min=lo, max=hi, soft_min=lo, soft_max=hi, description=text)
    # the parts: time, swap, materials
    derez = derez_material(objs[0], report)
    swap = swap_group()
    for o in objs:
        o[TIME] = 0.0
        _drive(o, '["%s"]' % TIME, origin, _time_expr())
        mod = o.modifiers.get(SWAP) or o.modifiers.new(SWAP, 'NODES')
        mod.node_group = swap
        _mod_set(mod, "Material", derez)
        _mod_drive(mod, "Time", origin)
        o[KEY] = origin.name
    live_materials(objs, report)
    # the game's system: CPU emitters replayed from the swap; its cube mesh and material
    root = next((o for o in bpy.data.objects if o.get(KEY_ROLE) == "effect" and o.get(KEY) == origin.name), None)
    if root is None and game_particles:
        root = import_system(report, settings)
        if root is not None:
            for o in [root] + list(root.children_recursive):
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                _link(col, o)
    if root is not None:
        setup_system(origin, rig, root, frame + round(GLOW * fps), report)
    # the drone's system at the target (all CPU emitters)
    drone = next((o for o in bpy.data.objects if o.get(KEY_ROLE) == "drone" and o.get(KEY) == origin.name), None)
    if drone is None and game_particles:
        drone = import_system(report, settings, DRONE_SYSTEM)
        if drone is not None:
            for o in [drone] + list(drone.children_recursive):
                for c in list(o.users_collection):
                    c.objects.unlink(o)
                _link(col, o)
    if drone is not None:
        setup_drone(origin, target, rig, drone, frame + round(GLOW * fps), report)
    aim(origin)
    # no light of its own (the user's lighting stays in charge); an older setup's is dropped
    for o in [o for o in bpy.data.objects if o.get(KEY_ROLE) == "light" and o.get(KEY) == origin.name]:
        bpy.data.objects.remove(o, do_unlink=True)
    return origin


def _fcurves(obj):
    ad = obj.animation_data
    if ad is None or ad.action is None:
        return []
    act = ad.action
    if hasattr(act, "fcurves") and not hasattr(act, "layers"):
        return list(act.fcurves)
    out = []
    for layer in act.layers:
        for strip in layer.strips:
            for bag in strip.channelbags:
                out += list(bag.fcurves)
    return out


def update(context, origin, report=print):
    """After moving the target or the origin: the game's systems replayed with them."""
    rig = bpy.data.objects.get(str(origin.get(KEY)))
    for role in ("effect", "drone"):
        root = next((o for o in bpy.data.objects if o.get(KEY_ROLE) == role and o.get(KEY) == origin.name), None)
        if root is None or rig is None:
            continue
        start = int(root.get("Start Frame", context.scene.frame_current))
        if role == "effect":
            setup_system(origin, rig, root, start, report)
        elif (target := _target(origin)) is not None:
            setup_drone(origin, target, rig, root, start, report)
    aim(origin)


def remove(origin):
    """Undo it: parts back to their own look (drivers, modifier, time gone; the live materials stay, at 0)."""
    for o in list(bpy.data.objects):
        if o.get(KEY) != origin.name or o == origin:
            continue
        if o.get(KEY_ROLE) in ("target", "cubes", "light", "effect", "drone"):
            for c in [o] + (list(o.children_recursive) if o.get(KEY_ROLE) in ("effect", "drone") else []):
                bpy.data.objects.remove(c, do_unlink=True)
            continue
        if o.animation_data:
            for path in ('["%s"]' % TIME, 'modifiers["%s"]' % SWAP):
                for d in list(o.animation_data.drivers):
                    if d.data_path.startswith(path):
                        o.animation_data.drivers.remove(d)
        if SWAP in o.modifiers:
            o.modifiers.remove(o.modifiers[SWAP])
        for k in (TIME, KEY):
            if k in o:
                del o[k]
    bpy.data.objects.remove(origin, do_unlink=True)


def _hook():
    """after_play on effect_replay's hook list, once (a reload replaces the old one)."""
    from .effect_replay.play import AFTER
    AFTER[:] = [f for f in AFTER if getattr(f, "__qualname__", "") != "after_play"] + [after_play]


_hook()
