"""Fortnite's elimination (GameplayCue Athena.Rez.Out: GCN_RezOut) on an imported character.

What the game does (fpfork-private/docs/2026-12-13-elimination-effect.md): the skin glows into the blue grid hologram
(NewDissolveGradient, 0.5 s), its slots swap to CharacterDeRezShader, whose DissolveGradientPercentage follows the
cue's TransitionParam curve (1 -> 0 in 0.99 s) and eats the body from the head down, while NS_Player_Teleport_Out_Athena
(spawned on FX_Chest) throws digitize cubes that the suction pulls to User.PointPosition, and the teleportation drone
(BP_TeleportationDrone) plays NS_Drone_Teleport_Out_Athena from its BeamOrigin.

Here: two sphere empties, "Elim Origin" (FX_Chest, holding the keyframable "Elim Progress") and "Elim Target" (the
drone's BeamOrigin: User.PointPosition and the drone system's place). Each part of the character gets mp_elim_t (seconds
into the effect, driven by the progress), which its exact materials read (an object attribute: one material serves
several characters at their own times), and an "MP Elimination" Geometry Nodes modifier doing the swap. Everything else
is the game's: both systems exported by the app, their CPU emitters replayed. Their GPU emitters (Heavy_Cubes, the
digitize cubes, and Remnants) have no script the replay can run yet: they stay hidden.
"""
import json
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
LIGHT_COLOR = (0.191202, 0.590619, 0.603827)    # Teleportation Light Color 79CACC (linear)
LIGHT_W = 120.0     # W at the curve's top (the game's 60, unitless and without inverse-square falloff)
# CharacterDeRezShader's opacity: visible while SphereMask(z, 0, 180 cm) stays above lerp(0, 1.5, 1 - percentage)
# by about EDGE (measured on its Blender build: d50 keeps 80 %, d25 25 %, d0 3 % of a body)
EDGE, LEADING, DIST = 0.42, 1.5, 180.0
TIMING = "MP Elimination Timing"
SWAP = "MP Elimination"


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
    """The game's system on the character at the swap, User.PointPosition at the target. Its GPU emitters (cubes,
    remnants) hidden: no script to replay them yet."""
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
    _stand_in_sockets(root, rig)
    for line in effect_replay.play(root):
        report(line)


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


# ------------------------------------------------------------------ the whole effect

def setup_drone(origin, target, rig, root, start, report):
    """NS_Drone_Teleport_Out_Athena at the target (the drone's BeamOrigin), from the swap. It samples the eliminated
    character's bones (its User.SkeletalMesh): held by the armature like the player's system."""
    from . import effect_replay
    effect_replay.attach(root, rig)
    root.location = rig.matrix_world.inverted() @ target.matrix_world.translation
    root[KEY], root[KEY_ROLE] = origin.name, "drone"
    _stand_in_sockets(root, rig)
    root["Start Frame"] = int(start)
    root["Loop"] = False
    for line in effect_replay.play(root):
        report(line)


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
