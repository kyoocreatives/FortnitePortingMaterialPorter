"""Checks a Bridge import's effects as the UE render bridge reads them: a placed effect (a level's or a blueprint prop's)
keeps its system, user parameters, scale and its mesh renderers' pieces (hidden, tagged by emitter/renderer/index); an
effect exported on its own (Effects page, contrail) carries its system path.

    blender -b --factory-startup --python-exit-code 1 -P tests/plugin/bridge_effects_check.py -- <plugin parent>

<plugin parent> holds the plugin as package fpmp_baseline (see translator_test.py). Exit code 0 when every check passes."""
import sys

import bpy

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
import fpmp_baseline  # noqa: E402,F401
from fpmp_baseline.material_porter import effects, level_effects  # noqa: E402

FAILS, PASSES = [], [0]
SYSTEM = "/Game/FX/NS_Test.NS_Test"


def check(name, got, want):
    if got == want:
        PASSES[0] += 1
    else:
        FAILS.append(name)
        print("[bridge_effects_check] FAIL %s: got %r, want %r" % (name, got, want))


class Context:
    """The import context's part these paths use: options, scale, collection and import_model (an empty node with its
    children; a mesh child as a 1-face mesh tagged like FP's after_model does)."""

    def __init__(self):
        self.options = {"BridgeImport": True}
        self.scale = 0.01
        self.collection = bpy.data.collections.new("bridge_fx")
        bpy.context.scene.collection.children.link(self.collection)

    def import_model(self, mesh, parent=None):
        if mesh.get("IsEmpty"):
            obj = effects.make(self, mesh, mesh["Name"])
        else:
            data = bpy.data.meshes.new(mesh["Name"])
            data.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
            obj = bpy.data.objects.new(mesh["Name"], data)
            effects.tag_mesh(obj, mesh["MPEffect"])
        obj.parent = parent
        self.collection.objects.link(obj)
        for child in mesh.get("Children") or ():
            self.import_model(child, parent=obj)
        return obj


def placed():
    ctx = Context()
    piece = {"Name": "SM_Ring", "Path": "x", "MPEffect": {"Kind": "Mesh", "Renderer": "NiagaraMeshRendererProperties_1", "Index": 2}}
    node = {"Name": "Rings", "IsEmpty": True, "MPEffect": {"Kind": "Emitter", "Sim": "CPU"}, "Children": [piece]}
    entry = {"Name": "NS_Test_GEN_VARIABLE", "System": SYSTEM, "Parameters": {"Speed": 2.0, "User.Tint": [1.0, 0.5, 0.0, 1.0]},
             "Location": {"X": 100.0, "Y": 0.0, "Z": 0.0}, "Rotation": {"Pitch": 0.0, "Yaw": 0.0, "Roll": 0.0},
             "Scale": {"X": 1.0, "Y": 1.0, "Z": 1.0}, "MPPieces": [node]}
    level_effects.import_effects(ctx, [entry, dict(entry, MPPieces=None)])
    places = sorted((o for o in ctx.collection.objects if o.get("mp_level_system")), key=lambda o: o.name)
    check("placements", len(places), 2)
    first = places[0]
    check("system", first["mp_level_system"], SYSTEM)
    check("scale", first["mp_effect_scale"], 0.01)
    check("user float", first.get("User.Speed"), 2.0)
    check("user colour", list(first.get("User.Tint") or []), [1.0, 0.5, 0.0, 1.0])
    meshes = [c for c in first.children_recursive if c.get(effects.KEY) == "Mesh"]
    check("mesh pieces", len(meshes), 1)
    if meshes:
        m = meshes[0]
        check("piece emitter", m.parent.get(effects.KEY_EMITTER), "Rings")
        check("piece renderer", m.get(effects.KEY_RENDERER), "NiagaraMeshRendererProperties_1")
        check("piece index", m.get("mp_mesh_index"), 2)
        check("piece hidden", (m.hide_render, m.hide_viewport), (True, True))
    check("no pieces without MPPieces", [c for c in places[1].children_recursive if c.get(effects.KEY) == "Mesh"], [])


def own_effect():
    """An Effects-page export's root: Bridge marks it with its system for UE and hides its still pieces."""
    ctx = Context()
    root = bpy.data.objects.new("NS_Test", None)
    ctx.collection.objects.link(root)
    node = bpy.data.objects.new("Emitter", None)
    node.parent = root
    ctx.collection.objects.link(node)
    data = bpy.data.meshes.new("piece")
    piece = bpy.data.objects.new("piece", data)
    piece.parent = node
    ctx.collection.objects.link(piece)
    bpy.context.scene.frame_set(112)
    effects.finish(ctx, {"MPEffect": {"Kind": "System", "System": SYSTEM, "Exports": [{}], "User": {"User.bIsFrontEnd": True}}}, root)
    check("own: system", root.get("mp_level_system"), SYSTEM)
    check("own: user", root.get("User.bIsFrontEnd"), True)
    check("own: piece hidden", piece.hide_render, True)
    check("own: start at the current frame", root.get("Start Frame"), 112)
    check("own: loops", root.get("Loop"), True)
    # an emote's: its own start, played at its notifies (no loop)
    emote = bpy.data.objects.new("NS_Emote", None)
    ctx.collection.objects.link(emote)
    effects.finish(ctx, {"MPEffect": {"Kind": "System", "System": SYSTEM, "Exports": [{}], "Start": 40, "Repeats": [0, 30], "Lengths": [20, 20]}}, emote)
    check("emote: start", emote.get("Start Frame"), 40)
    check("emote: no loop", emote.get("Loop"), False)
    # a character's (settled later): left to UE's defaults
    ctx.mp_deferred_effects = []
    worn = bpy.data.objects.new("NS_Worn", None)
    ctx.collection.objects.link(worn)
    effects.finish(ctx, {"MPEffect": {"Kind": "System", "System": SYSTEM, "Exports": [{}]}}, worn)
    check("worn: no start", "Start Frame" in worn, False)


placed()
own_effect()
print("[bridge_effects_check] %d passed, %d failed" % (PASSES[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
