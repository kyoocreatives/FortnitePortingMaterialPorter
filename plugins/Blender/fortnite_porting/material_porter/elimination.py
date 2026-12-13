"""Fortnite's elimination (GameplayCue Athena.Rez.Out: GCN_RezOut) on an imported character.

What the game does (fpfork-private/docs/2026-12-13-elimination-effect.md): the skin glows into the blue grid hologram
(NewDissolveGradient, 0.5 s), its slots swap to CharacterDeRezShader, whose DissolveGradientPercentage follows the
cue's TransitionParam curve (1 -> 0 in 0.99 s) and eats the body from the head down, while NS_Player_Teleport_Out_Athena
(spawned on FX_Chest) throws digitize cubes that the suction pulls to User.PointPosition (the drone above).

Here: two sphere empties, "Elim Origin" (the spawn point, holding the keyframable "Elim Progress") and "Elim Target"
(User.PointPosition). Each part of the character gets mp_elim_t (seconds into the effect, driven by the progress), which
its exact materials read (an object attribute: one material serves several characters at their own times), and an
"MP Elimination" Geometry Nodes modifier doing the swap. The cubes (a GPU emitter in the game: no script to replay) are
Geometry Nodes instances of the game's sm_elimcube with its material, released where the dissolve front passes and
drawn to the target. The game's CPU emitters (flare, suction sprites, square lines) are replayed when the app can
export the system.
"""
import json
import math
import urllib.parse
import urllib.request

import bpy
from mathutils import Vector

DEREZ = "/Game/Packages/Fortress_SharedMaterials/Base_Material/CharacterDeRezShader.CharacterDeRezShader"
SYSTEM = "/Game/Effects/Fort_Effects/Effects/Characters/Generic/ResIn/NS_Player_Teleport_Out_Athena.NS_Player_Teleport_Out_Athena"
LIVE = ["NewDissolveGradient"]          # the skin's own game-driven parameter, built as a control (env.GAME_DRIVEN)

PROGRESS = "Elim Progress"              # on the origin empty: 0 intact .. 1 the effect is over
KEY = "mp_elim"                         # on the origin: the armature's name; on the target and pieces: the origin's
KEY_ROLE = "mp_elim_role"               # origin, target, cubes, light, effect
TIME = "mp_elim_t"                      # on each part: seconds into the effect (driven), read by its materials
LENGTH = 5.5        # s at progress 1: the dissolve, then the cube cloud fading out
GLOW = 0.5          # s: TFX_GlowCharacterMesh (EmissiveWarp 0 -> 1), then the slots swap
DISSOLVE = 0.9872   # s: TransitionParam's last key (its tangents' unit)
# s the curve is played over: the reference capture's pace (its body is gone 1.5 s after the swap; the asset's
# timeline at rate 1 would take 0.5 s), and the share of it after which the last feet go (the material keeps 3 %)
SPAN, END = 2.0, 0.75
# TransitionParam (GCN_RezOut CurveFloat_4): cubic 1 -> 0, tangents per second
TANGENTS = (-3.2453454, -0.30705312)
LIGHT_COLOR = (0.191202, 0.590619, 0.603827)    # Teleportation Light Color 79CACC (linear)
LIGHT_W = 120.0     # W at the curve's top (the game's 60, unitless and without inverse-square falloff)
# CharacterDeRezShader's opacity: visible while SphereMask(z, 0, 180 cm) stays above lerp(0, 1.5, 1 - percentage)
# by about EDGE (measured on its Blender build: d50 keeps 80 %, d25 25 %, d0 3 % of a body)
EDGE, LEADING, DIST = 0.42, 1.5, 180.0
TIMING = "MP Elimination Timing"
SWAP = "MP Elimination"
CUBES = "MP Elimination Cubes"


def transition(u):
    """TransitionParam at u (0..1 of its 0.9872 s): the cue's cubic key pair."""
    m0, m1 = TANGENTS[0] * DISSOLVE, TANGENTS[1] * DISSOLVE
    return (2 * u ** 3 - 3 * u ** 2 + 1) + m0 * (u ** 3 - 2 * u ** 2 + u) + m1 * (u ** 3 - u ** 2)


def _release_u(k):
    """The point of the transition (0..1) where the percentage falls to k (the curve only falls)."""
    lo, hi = 0.0, 1.0
    for _ in range(30):
        mid = (lo + hi) / 2
        if transition(mid) > k:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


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

def _drive(owner, path, origin, expr, index=-1):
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
    v.targets[0].data_path = '["%s"]' % PROGRESS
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


# ------------------------------------------------------------------ cubes

def _sock(n, name, kind=None, out=False):
    socks = n.outputs if out else n.inputs
    for s in socks:
        if s.name == name and getattr(s, "is_available", getattr(s, "enabled", True)) and (kind is None or s.type == kind):
            return s
    raise KeyError("%s.%s" % (n.bl_idname, name))


class _G:
    """Small helper building a geometry node tree."""

    def __init__(self, tree):
        self.t = tree
        self.x = 0

    def node(self, idname, **props):
        n = self.t.nodes.new(idname)
        for k, v in props.items():
            setattr(n, k, v)
        n.location = (self.x, 0)
        self.x += 60
        return n

    def set(self, sock, v):
        if isinstance(v, bpy.types.NodeSocket):
            self.t.links.new(v, sock)
        elif v is not None:
            sock.default_value = v

    def math(self, op, a, b=None, c=None, clamp=False):
        n = self.node("ShaderNodeMath", operation=op, use_clamp=clamp)
        for i, x in enumerate((a, b, c)):
            self.set(n.inputs[i], x)
        return n.outputs[0]

    def vmath(self, op, a, b=None, scale=None):
        n = self.node("ShaderNodeVectorMath", operation=op)
        self.set(n.inputs[0], a)
        if b is not None:
            self.set(n.inputs[1], b)
        if scale is not None:
            self.set(_sock(n, "Scale"), scale)
        return n.outputs["Value"] if op in ('LENGTH', 'DOT_PRODUCT', 'DISTANCE') else n.outputs["Vector"]

    def rand(self, lo, hi, seed, kind='FLOAT', ident=None):
        n = self.node("FunctionNodeRandomValue", data_type=kind)
        self.set(_sock(n, "Min", 'VALUE' if kind == 'FLOAT' else 'VECTOR'), lo)
        self.set(_sock(n, "Max", 'VALUE' if kind == 'FLOAT' else 'VECTOR'), hi)
        self.set(_sock(n, "Seed"), seed)
        if ident is not None:
            self.set(_sock(n, "ID"), ident)
        return _sock(n, "Value", 'VALUE' if kind == 'FLOAT' else 'VECTOR', out=True)

    def smooth(self, a, b, x):
        n = self.node("ShaderNodeMapRange", interpolation_type='SMOOTHSTEP')
        self.set(n.inputs["Value"], x)
        self.set(n.inputs["From Min"], a)
        self.set(n.inputs["From Max"], b)
        return n.outputs["Result"]


def cubes_group(name, part_objs):
    """The cube cloud: points on the parts (as posed now), each released when the dissolve front reaches its rest
    height, then flung off the surface and drawn towards the target while it tumbles, shrinks and fades."""
    g = bpy.data.node_groups.get(name)
    if g is not None:
        bpy.data.node_groups.remove(g)
    g = bpy.data.node_groups.new(name, "GeometryNodeTree")
    g.is_modifier = True
    iface = g.interface
    iface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    for label, kind, value, tip in (
            ("Time", 'NodeSocketFloat', 0.0, "Seconds into the elimination (driven by Elim Progress)"),
            ("Origin", 'NodeSocketObject', None, "The effect's spawn point (FX_Chest)"),
            ("Target", 'NodeSocketObject', None, "Where the cubes are drawn (the game's User.PointPosition)"),
            ("Cube", 'NodeSocketObject', None, "The cube drawn (the game's sm_elimcube)"),
            ("Density", 'NodeSocketFloat', 330.0, "Cubes per square metre of the character's surface"),
            ("Size", 'NodeSocketFloat', 0.7, "Cube size, x the game's 2.5 cm piece times its random scale"),
            ("Pull", 'NodeSocketFloat', 0.85, "How far towards the target the cloud gets (0..1)"),
            ("Life", 'NodeSocketFloat', 2.8, "Seconds a cube lasts after its release"),
            ("Fall", 'NodeSocketFloat', 0.3, "Share of heavy cubes that drop instead of flying"),
            ("Seed", 'NodeSocketInt', 0, "Random seed")):
        s = iface.new_socket(label, in_out='INPUT', socket_type=kind)
        s.description = tip
        if value is not None:
            s.default_value = value
    iface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    b = _G(g)
    gi = b.node("NodeGroupInput")
    go = b.node("NodeGroupOutput")
    I = lambda n: gi.outputs[n]
    # the parts as posed, in world space (the modifier's object stays at the origin)
    join = b.node("GeometryNodeJoinGeometry")
    for o in part_objs:
        info = b.node("GeometryNodeObjectInfo", transform_space='RELATIVE')
        info.inputs["Object"].default_value = o
        g.links.new(info.outputs["Geometry"], join.inputs[0])
    dist = b.node("GeometryNodeDistributePointsOnFaces", distribute_method='RANDOM')
    g.links.new(join.outputs[0], dist.inputs["Mesh"])
    b.set(dist.inputs["Density"], I("Density"))
    b.set(dist.inputs["Seed"], I("Seed"))
    pts = dist.outputs["Points"]
    # stash the surface normal before anything replaces the geometry's fields
    store_n = b.node("GeometryNodeStoreNamedAttribute", data_type='FLOAT_VECTOR', domain='POINT')
    store_n.inputs["Name"].default_value = "mp_elim_normal"
    g.links.new(pts, store_n.inputs["Geometry"])
    g.links.new(dist.outputs["Normal"], _sock(store_n, "Value", 'VECTOR'))
    pts = store_n.outputs["Geometry"]
    ident = b.node("GeometryNodeInputIndex").outputs[0]
    seed = I("Seed")
    # rest height (cm) -> the percentage the material cuts it at -> the transition point -> release time
    rest = b.node("GeometryNodeInputNamedAttribute", data_type='FLOAT_VECTOR')
    rest.inputs["Name"].default_value = "rest_position"
    rz = b.node("ShaderNodeSeparateXYZ")
    g.links.new(_sock(rest, "Attribute", out=True), rz.inputs[0])
    mask = b.math('SUBTRACT', 1.0, b.math('DIVIDE', b.math('MULTIPLY', rz.outputs["Z"], 100.0), DIST), clamp=True)
    jitter = b.rand(-0.06, 0.06, b.math('ADD', seed, 11), ident=ident)
    k = b.math('SUBTRACT', 1.0, b.math('DIVIDE', b.math('ADD', b.math('ADD', mask, EDGE), jitter), LEADING), clamp=True)
    curve = b.node("ShaderNodeFloatCurve")
    pts_c = curve.mapping.curves[0].points
    samples = [i / 16 for i in range(17)]
    while len(pts_c) < len(samples):
        pts_c.new(0.5, 0.5)
    for p, x in zip(pts_c, samples):
        p.location = (x, _release_u(x))
    curve.mapping.update()
    b.set(curve.inputs["Factor"], 1.0)
    g.links.new(k, curve.inputs["Value"])
    release = b.math('MULTIPLY_ADD', curve.outputs["Value"], SPAN, GLOW)
    age = b.math('SUBTRACT', I("Time"), release)
    # the heavy ones drop and lie on the floor: a shorter life than the flying cloud's
    heavy = b.math('LESS_THAN', b.rand(0.0, 1.0, b.math('ADD', seed, 17), ident=ident), I("Fall"))
    life = b.math('MULTIPLY', b.math('MULTIPLY', I("Life"), b.rand(0.85, 1.15, b.math('ADD', seed, 3), ident=ident)),
                  b.math('MULTIPLY_ADD', heavy, -0.45, 1.0))
    alive = b.node("FunctionNodeBooleanMath", operation='AND')
    g.links.new(b.math('GREATER_THAN', age, 0.0), alive.inputs[0])
    g.links.new(b.math('LESS_THAN', age, life), alive.inputs[1])
    gone = b.node("FunctionNodeBooleanMath", operation='NOT')
    g.links.new(alive.outputs[0], gone.inputs[0])
    delete = b.node("GeometryNodeDeleteGeometry", domain='POINT')
    g.links.new(pts, delete.inputs["Geometry"])
    g.links.new(gone.outputs[0], delete.inputs["Selection"])
    pts = delete.outputs[0]
    # motion: a burst off the surface, the pull towards the target (eased, never all the way), a slow rise, and for
    # the heavy ones gravity down to the character's feet
    pos = b.node("GeometryNodeInputPosition").outputs[0]
    normal = b.node("GeometryNodeInputNamedAttribute", data_type='FLOAT_VECTOR')
    normal.inputs["Name"].default_value = "mp_elim_normal"
    nrm = _sock(normal, "Attribute", out=True)
    tgt = b.node("GeometryNodeObjectInfo", transform_space='RELATIVE')
    b.set(tgt.inputs["Object"], I("Target"))
    org = b.node("GeometryNodeObjectInfo", transform_space='RELATIVE')
    b.set(org.inputs["Object"], I("Origin"))
    burst = b.math('MULTIPLY', b.rand(0.03, 0.12, b.math('ADD', seed, 5), ident=ident),
                   b.math('SUBTRACT', 1.0, b.math('EXPONENT', b.math('DIVIDE', age, -0.12))))
    off_burst = b.vmath('SCALE', nrm, scale=burst)
    pull = b.math('MULTIPLY', b.math('MULTIPLY', I("Pull"), b.rand(0.55, 1.0, b.math('ADD', seed, 7), ident=ident)),
                  b.smooth(0.0, 0.7, b.math('DIVIDE', age, life)))
    to_target = b.vmath('SUBTRACT', tgt.outputs["Location"], pos)
    spread = b.vmath('SCALE', b.rand((-0.25, -0.25, 0.05), (0.25, 0.25, 0.5), b.math('ADD', seed, 13), kind='FLOAT_VECTOR', ident=ident),
                     scale=b.math('DIVIDE', age, life))
    off_pull = b.vmath('ADD', b.vmath('SCALE', to_target, scale=pull), spread)
    floor_z = b.node("ShaderNodeSeparateXYZ")
    b.set(floor_z.inputs[0], org.outputs["Location"])
    pz = b.node("ShaderNodeSeparateXYZ")
    b.set(pz.inputs[0], pos)
    # heavy: no pull, gravity (x0.6: drag) until it lies on the floor below the origin's character
    drop = b.math('MINIMUM', b.math('MULTIPLY', b.math('MULTIPLY', age, age), 2.9),
                  b.math('MAXIMUM', b.math('SUBTRACT', pz.outputs["Z"], floor_z.outputs["Z"]), 0.0))
    fall = b.node("ShaderNodeCombineXYZ")
    b.set(fall.inputs["Z"], b.math('MULTIPLY', drop, -1.0))
    mix = b.node("ShaderNodeMix", data_type='VECTOR')
    b.set(_sock(mix, "Factor", 'VALUE'), heavy)
    b.set(_sock(mix, "A", 'VECTOR'), off_pull)
    b.set(_sock(mix, "B", 'VECTOR'), fall.outputs[0])
    offset = b.vmath('ADD', off_burst, _sock(mix, "Result", 'VECTOR', out=True))
    setp = b.node("GeometryNodeSetPosition")
    g.links.new(pts, setp.inputs["Geometry"])
    b.set(setp.inputs["Offset"], offset)
    pts = setp.outputs[0]
    # turn: a random start, tumbling about a random axis
    start = b.node("FunctionNodeEulerToRotation")
    b.set(start.inputs[0], b.rand((0, 0, 0), (6.283, 6.283, 6.283), b.math('ADD', seed, 19), kind='FLOAT_VECTOR', ident=ident))
    spin = b.node("FunctionNodeAxisAngleToRotation")
    b.set(spin.inputs["Axis"], b.rand((-1, -1, -1), (1, 1, 1), b.math('ADD', seed, 23), kind='FLOAT_VECTOR', ident=ident))
    b.set(spin.inputs["Angle"], b.math('MULTIPLY', age, b.rand(1.5, 5.0, b.math('ADD', seed, 29), ident=ident)))
    rot = b.node("FunctionNodeRotateRotation")
    b.set(rot.inputs["Rotation"], start.outputs[0])
    b.set(rot.inputs["Rotate By"], spin.outputs[0])
    # size: pops in, shrinks over its last 0.35 s
    grow = b.smooth(0.0, 0.08, age)
    shrink = b.math('SUBTRACT', 1.0, b.smooth(b.math('SUBTRACT', life, 0.35), life, age))
    scale = b.math('MULTIPLY', b.math('MULTIPLY', I("Size"), b.rand(0.8, 1.9, b.math('ADD', seed, 31), ident=ident)),
                   b.math('MULTIPLY', grow, shrink))
    cube = b.node("GeometryNodeObjectInfo", transform_space='ORIGINAL')
    cube.inputs["As Instance"].default_value = True
    b.set(cube.inputs["Object"], I("Cube"))
    inst = b.node("GeometryNodeInstanceOnPoints")
    g.links.new(pts, inst.inputs["Points"])
    g.links.new(cube.outputs["Geometry"], inst.inputs["Instance"])
    b.set(inst.inputs["Rotation"], rot.outputs[0])
    b.set(inst.inputs["Scale"], scale)
    geo = inst.outputs[0]
    # the cube material's particle values (env.particle_color): its alpha cuts it away along UV1 as it fades
    fade = b.math('SUBTRACT', 1.0, b.smooth(b.math('SUBTRACT', life, 0.6), life, age))
    for aname, kind, value in (("mp_particle", 'FLOAT', 1.0), ("mp_particle_color", 'FLOAT_COLOR', None)):
        st = b.node("GeometryNodeStoreNamedAttribute", data_type=kind, domain='INSTANCE')
        st.inputs["Name"].default_value = aname
        g.links.new(geo, st.inputs["Geometry"])
        if kind == 'FLOAT':
            _sock(st, "Value", 'VALUE').default_value = value
        else:
            col = b.node("FunctionNodeCombineColor")
            for c in "RGB":
                col.inputs["Red" if c == "R" else "Green" if c == "G" else "Blue"].default_value = 1.0
            b.set(col.inputs["Alpha"], fade)
            g.links.new(col.outputs[0], _sock(st, "Value", 'RGBA'))
        geo = st.outputs[0]
    g.links.new(geo, go.inputs[0])
    try:
        from .layout.frames import arrange
        arrange(g)
    except Exception:
        pass
    return g


def _game_cube():
    """The game's sm_elimcube with its exact material, from an imported NS_Player_Teleport_Out_Athena, else a 2.5 cm
    cube with the material's values (M_Elimination_DigitizeCubes: Color 0.32 0.98 1, metallic 0.75, roughness 0.25)."""
    found = next((o for o in bpy.data.objects if o.type == 'MESH' and o.name.split(".")[0] == "sm_elimcube"), None)
    if found is not None:
        return found
    cube = bpy.data.objects.get("Elim Cube")
    if cube is not None:
        return cube
    import bmesh
    me = bpy.data.meshes.new("Elim Cube")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=0.025)
    bm.to_mesh(me)
    bm.free()
    mat = bpy.data.materials.get("Elim Cube (stand-in)") or bpy.data.materials.new("Elim Cube (stand-in)")
    mat.use_nodes = True
    p = mat.node_tree.nodes.get("Principled BSDF")
    if p is not None:
        p.inputs["Base Color"].default_value = (0.316651, 0.978124, 1.0, 1.0)
        p.inputs["Metallic"].default_value = 0.75
        p.inputs["Roughness"].default_value = 0.25
    me.materials.append(mat)
    cube = bpy.data.objects.new("Elim Cube", me)
    return cube


# ------------------------------------------------------------------ the game's system (CPU emitters)

def import_system(report, settings=None):
    """NS_Player_Teleport_Out_Athena exported by the FP app (effect-payload: by path, no Effects listing) and imported
    here; its root empty, or None. settings: import option overrides ("Name:Value;...")."""
    from . import hook
    query = {"path": SYSTEM}
    if settings:
        query["settings"] = settings
    url = "%s/effect-payload?%s" % (hook.URL, urllib.parse.urlencode(query))
    try:
        with urllib.request.urlopen(url, timeout=300) as r:
            result = json.loads(r.read())
    except Exception as e:      # the app closed, or older than the route
        report("Game particles not imported (%s): the cubes only" % e)
        return None
    if not result.get("Exports"):
        report("The app exported nothing for the elimination's particles: the cubes only")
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
    """The game's system on the character at the swap: its GPU emitters (cubes, remnants) hidden, the cubes being our
    own; the suction drawn to the target."""
    from . import effect_replay
    target = _target(origin)
    effect_replay.attach(root, rig)
    root.location = rig.matrix_world.inverted() @ origin.matrix_world.translation
    root[KEY], root[KEY_ROLE] = origin.name, "effect"
    root["Start Frame"] = int(start)
    root["Loop"] = False
    scale = float(root.get("mp_effect_scale", 0.01))
    if target is not None:
        root["User.PointPosition"] = _ue_point(target.matrix_world.translation, scale)
    for emitter in root.children:
        if emitter.get("mp_effect") == "Emitter (GPU)":
            for o in [emitter] + list(emitter.children_recursive):
                o.hide_render = o.hide_viewport = True
    _chest_socket(root, rig)
    for line in effect_replay.play(root):
        report(line)


def _chest_socket(root, rig):
    """A skeleton without FX_Chest (older bodies): the system's spawn socket put on the chest bone, so the flare and
    suction start at the chest rather than at the feet."""
    import base64, zlib
    from .effect_replay import stand
    bones = {b.name.lower(): b.name for b in rig.data.bones}
    text = bpy.data.texts.get(str(root.get(stand.KEY_PROGRAM) or ""))
    if "fx_chest" in bones or text is None:
        return
    data = json.loads(zlib.decompress(base64.b64decode(text.as_string().replace("\n", ""))).decode("utf-8"))
    sockets = data.setdefault("Sockets", {}) or {}
    bone = next((bones[n] for n in ("spine_05", "spine_04", "spine_03") if n in bones), None)
    if bone is None or "fx_chest" in sockets:
        return
    sockets["fx_chest"] = {"Bone": bone, "Location": {"X": 0, "Y": 0, "Z": 0},
                           "Rotation": {"Pitch": 0, "Yaw": 0, "Roll": 0}, "Scale": {"X": 1, "Y": 1, "Z": 1}}
    data["Sockets"] = sockets
    packed = base64.b64encode(zlib.compress(json.dumps(data).encode("utf-8"))).decode("ascii")
    text.clear()
    text.write("\n".join(packed[i:i + 4000] for i in range(0, len(packed), 4000)))


# ------------------------------------------------------------------ the whole effect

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
              "is over (%.1f s: glow %.1f s, dissolve %.1f s, then the cubes fade)" % (LENGTH, GLOW, SPAN))
    target = _target(origin)
    if target is None:
        target = bpy.data.objects.new("Elim Target", None)
        target.empty_display_type = 'SPHERE'
        target.empty_display_size = 0.2
        # as in the reference: a body-width aside and a little above the chest
        target.location = origin.location + Vector((-0.9, 0.0, 0.45))
        target[KEY], target[KEY_ROLE] = origin.name, "target"
        _link(col, target)
    # progress: game timing from the frame on
    origin.animation_data_clear()
    origin.keyframe_insert('["%s"]' % PROGRESS, frame=frame)
    origin[PROGRESS] = 1.0
    end = frame + round(LENGTH * fps)
    origin.keyframe_insert('["%s"]' % PROGRESS, frame=end)
    origin[PROGRESS] = 0.0
    for fc in _fcurves(origin):
        for kp in fc.keyframe_points:
            kp.interpolation = 'LINEAR'
    if scene.frame_end < end:
        scene.frame_end = end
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
    # the cubes
    cubes = next((o for o in bpy.data.objects if o.get(KEY_ROLE) == "cubes" and o.get(KEY) == origin.name), None)
    if cubes is None:
        cubes = bpy.data.objects.new("Elim Cubes", bpy.data.meshes.new("Elim Cubes"))
        cubes[KEY], cubes[KEY_ROLE] = origin.name, "cubes"
        _link(col, cubes)
    cube = _game_cube()
    if cube.name not in col.objects and not cube.users_collection:
        _link(col, cube)
    cube.hide_render = cube.hide_viewport = True        # drawn only as the instances
    tree = cubes_group("%s %s" % (CUBES, rig.name), objs)
    mod = cubes.modifiers.get(CUBES) or cubes.modifiers.new(CUBES, 'NODES')
    mod.node_group = tree
    _mod_set(mod, "Origin", origin)
    _mod_set(mod, "Target", target)
    _mod_set(mod, "Cube", cube)
    _mod_drive(mod, "Time", origin)
    # the teleportation light (colour 79CACC, LightIntensity curve over the dissolve)
    light = next((o for o in bpy.data.objects if o.get(KEY_ROLE) == "light" and o.get(KEY) == origin.name), None)
    if light is None:
        data = bpy.data.lights.new("Elim Light", 'POINT')
        data.color = LIGHT_COLOR
        data.shadow_soft_size = 0.2
        data.use_shadow = False
        light = bpy.data.objects.new("Elim Light", data)
        light[KEY], light[KEY_ROLE] = origin.name, "light"
        light.parent = origin
        # Teleportation Light Offset: Z +100 cm over the pawn's root; the origin stands at the chest
        light.location = (0.0, 0.0, 1.0 - (origin.location.z - rig.matrix_world.translation.z))
        _link(col, light)
    # rises to 0.957 by 0.3 s into the dissolve, holds to 0.65 s, back to 0 at 1 s (CurveFloat_7, linearised)
    x = "(p*%g-%g)" % (LENGTH, GLOW)
    _drive(light.data, "energy", origin, "%g*max(0,min(min(%s/0.3,1),(1-%s)/0.35))" % (LIGHT_W * 0.957, x, x))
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
    """After moving the target or the origin: the game particles replayed with them (the cubes follow by themselves)."""
    root = next((o for o in bpy.data.objects if o.get(KEY_ROLE) == "effect" and o.get(KEY) == origin.name), None)
    rig = bpy.data.objects.get(str(origin.get(KEY)))
    if root is None or rig is None:
        return
    setup_system(origin, rig, root, int(root.get("Start Frame", context.scene.frame_current)), report)


def remove(origin):
    """Undo it: parts back to their own look (drivers, modifier, time gone; the live materials stay, at 0)."""
    for o in list(bpy.data.objects):
        if o.get(KEY) != origin.name or o == origin:
            continue
        if o.get(KEY_ROLE) in ("target", "cubes", "light", "effect"):
            for c in [o] + (list(o.children_recursive) if o.get(KEY_ROLE) == "effect" else []):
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
