"""The Builds category's grid and scene work (operator/fortnite_editor/build_grid.py, build_place.py): slots round-trip
for every turn, walls take the nearest cell edge, piece paths swap material and level, and on built scenes a piece
already in the scene is copied (its mesh shared) onto slots, snapped, and swapped in place. Headless.

    python plugin_test.py tests/plugin/editor_build_check.py --name build
"""
import math
import sys
from types import SimpleNamespace

import bpy
from mathutils import Matrix, Vector

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
import fpmp_baseline  # noqa: E402,F401
from fpmp_baseline.operator.fortnite_editor import build_grid as g, build_place as bp  # noqa: E402

FAILS, PASSES = [], [0]
WALL = "/Game/Building/ActorBlueprints/Player/Wood/L1/PBWA_W1_Solid.PBWA_W1_Solid_C"
FLOOR = "/Game/Building/ActorBlueprints/Player/Wood/L1/PBWA_W1_Floor.PBWA_W1_Floor_C"


def check(name, ok, detail=""):
    if ok:
        PASSES[0] += 1
    else:
        FAILS.append(name)
        print("[editor_build_check] FAIL %s %s" % (name, detail))


def close(a, b, eps=1e-4):
    return all(abs(x - y) < eps for x, y in zip(a, b))


def grid_case():
    for turn in range(4):
        for slot in ((0, 0, 0, turn), (-3, 5, 2, turn), (7, -1, -1, turn)):
            loc, yaw = g.place(*slot)
            check("round trip %s" % (slot,), g.slot_of(loc, yaw) == slot, g.slot_of(loc, yaw))
    # the measured pivot: the cell behind it (-Y), so turn 0 of cell (0, 0) has its pivot mid +Y edge
    loc, yaw = g.place(0, 0, 0, 0)
    check("turn 0 pivot", close(loc, (2.56, 5.12, 0)) and yaw == 0, loc)
    loc, _ = g.place(0, 0, 1, 1)
    check("turn 1 pivot on -X", close(loc, (0, 2.56, 3.84)), loc)
    # a wall takes the nearest edge, facing into the cell the point is in
    check("edge +Y", g.slot_at((2.56, 4.9, 0), 0, 0, True) == (0, 0, 0, 0))
    check("edge -X", g.slot_at((0.2, 2.56, 0), 0, 0, True) == (0, 0, 0, 1))
    check("edge -Y", g.slot_at((2.56, 0.3, 0), 0, 0, True) == (0, 0, 0, 2))
    check("edge +X", g.slot_at((5.0, 2.0, 0), 0, 0, True) == (0, 0, 0, 3))
    flipped = g.slot_at((5.0, 2.0, 0), 0, 0, True, flip=True)
    check("flip: same edge from the next cell", flipped == (1, 0, 0, 1) and close(g.place(*flipped)[0], g.place(0, 0, 0, 3)[0]),
          flipped)
    check("cell piece keeps its turn", g.slot_at((-1.0, 7.0, 0), 2, 3, False) == (-1, 1, 2, 3))


def path_case():
    check("parse", g.parse(WALL) == ("Wood", 1, "Solid"))
    check("parse tool", g.parse("/Game/Weapons/FORT_BuildingTools/Meshes/Pencil.Pencil") is None)
    brick = g.swapped(WALL, "Stone", 3)
    check("swap", brick == "/Game/Building/ActorBlueprints/Player/Stone/L3/PBWA_S3_Solid.PBWA_S3_Solid_C", brick)
    check("swap level only", g.swapped(FLOOR, level=2).endswith("Wood/L2/PBWA_W2_Floor.PBWA_W2_Floor_C"))
    check("edge pieces", g.on_edge(WALL) and not g.on_edge(FLOOR)
          and g.on_edge(WALL.replace("Solid", "HalfWallS")) and not g.on_edge(WALL.replace("Solid", "StairW")))


def piece(path):
    mesh = bpy.data.meshes.new(path.rsplit(".", 1)[-1])
    mesh.from_pydata([(-2.56, 0, 0), (2.56, 0, 0), (0, 0, 3.84)], [], [(0, 1, 2)])
    obj = bpy.data.objects.new(mesh.name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj[bp.PROP] = path
    return obj


def scene_case():
    wall = piece(WALL)
    made = bp.put("Build", {"path": WALL, "name": "Wood L1 Wall"}, [bp.world_of((1, 2, 0, 3)), bp.world_of((0, 0, 1, 0))])
    check("copies now", len(made) == 2 and not bp.PENDING, made)
    check("mesh shared", all(m.data == wall.data for m in made))
    check("copy placed", close(made[0].matrix_world.translation, g.place(1, 2, 0, 3)[0]))
    made[1].matrix_world = Matrix.Translation(Vector((2.4, 5.3, 4.0))) @ Matrix.Rotation(math.radians(8), 4, 'Z')
    moved = bp.snap([made[1]])
    check("snap", moved == 1 and close(made[1].matrix_world.translation, g.place(0, 0, 1, 0)[0]),
          made[1].matrix_world.translation)
    check("summary", bp.summary([wall] + made) == (3, "Wood", 1), bp.summary([wall] + made))
    # a swap to a piece in the scene: copies of it in place, the old ones removed
    brick_path = g.swapped(WALL, "Stone")
    brick = piece(brick_path)
    for o in bpy.context.view_layer.objects:
        o.select_set(o in made)
    where = [m.matrix_world.copy() for m in made]
    ctx = SimpleNamespace(selected_objects=list(made), view_layer=bpy.context.view_layer)
    now, waiting, missing = bp.swap(ctx, "Build", {brick_path: {"path": brick_path, "name": "Brick L1 Wall"}}, "Stone")
    check("swap counts", (now, waiting, missing) == (2, 0, 0), (now, waiting, missing))
    bricks = [o for o in bpy.data.objects if o.get(bp.PROP) == brick_path and o != brick]
    check("swapped in place", len(bricks) == 2 and all(any(close(b.matrix_world.translation, w.translation) for w in where)
                                                         for b in bricks))
    check("old removed", sum(1 for o in bpy.data.objects if o.get(bp.PROP) == WALL) == 1)
    # not listed: nothing changes
    ctx = SimpleNamespace(selected_objects=bricks, view_layer=bpy.context.view_layer)
    check("unlisted swap", bp.swap(ctx, "Build", {}, level=3) == (0, 0, 2))


def roots_case():
    # a first import also brings the plugin's rig widgets: the piece is the root named for it
    widget = bpy.data.objects.new("CTRL_Box", bpy.data.meshes.new("CTRL_Box"))
    bpy.context.scene.collection.objects.link(widget)
    col = bpy.data.collections.new("PBWA_W1_Floor_C")
    bpy.context.scene.collection.children.link(col)
    floor = bpy.data.objects.new("Default__PBWA_W1_Floor_C", bpy.data.meshes.new("PBW_W1_Floor"))
    col.objects.link(floor)
    main, others = bp.piece_roots([widget, floor], FLOOR)
    check("piece root", main == floor and others == [], (main, others))


for case in (grid_case, path_case, scene_case, roots_case):
    try:
        case()
    except Exception:
        import traceback
        traceback.print_exc()
        FAILS.append(case.__name__ + " raised")

print("[editor_build_check] %d passed, %d failed%s" % (PASSES[0], len(FAILS), (": " + ", ".join(FAILS)) if FAILS else ""))
if FAILS:
    sys.exit(1)
