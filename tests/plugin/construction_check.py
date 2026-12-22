"""Player builds' construction (material_porter/construction.py), headless:
blender -b --factory-startup --python-exit-code 1 -P construction_check.py -- <folder holding the plugin package>"""
import importlib
import os
import sys

import bpy

parent = sys.argv[sys.argv.index("--") + 1]
sys.path.insert(0, parent)
package = next(d for d in os.listdir(parent) if os.path.isfile(os.path.join(parent, d, "__init__.py")))
C = importlib.import_module(package + ".material_porter.construction")
passed = failed = 0


def check(name, ok):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print("[construction_check] %s %s" % ("ok" if ok else "FAIL", name))


check("Builder_2 is a build", C.is_build("/Game/Packages/Fortnite_UniqueMaterials_1/Builder_2.Builder_2"))
check("another master is not", not C.is_build("/Game/X/Builder_20.Builder_20") and not C.is_build(None))
entry = {"scalars": {"BuildAnimPhase": 16.93, "Other": 2.0}}
C.prepare(entry)
check("without data every plank is placed", entry["scalars"] == {"BuildAnimPhase": 1000.0, "Other": 2.0} and entry["builds"])

mesh = bpy.data.meshes.new("wall")
mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (2, 0, 0), (3, 0, 0), (3, 1, 0)], [], [(0, 1, 2), (3, 4, 5)])
wall = bpy.data.objects.new("wall", mesh)
C.tag(wall)
check("a mesh without plank numbers is left alone", "mp_cpd" not in wall)
uv = mesh.uv_layers.new(name="UV1")
for i in range(6):
    uv.uv[i].vector = (0.5 if i < 3 else 26.5, 0.0)
C.tag(wall)
check("planks counted", wall["mp_cpd0"] == 27.0 and wall["mp_cpd_n"] == 3.0)
check("starts built", wall[C.BUILD] == 100.0)
wall[C.BUILD] = 40.0
C.tag(wall)
check("a second import keeps the value", wall[C.BUILD] == 40.0)

# the blue preview (material_porter/build_preview.py), its material's build left to the app
P = importlib.import_module(package + ".material_porter.build_preview")
check("the blue material is a preview", P.is_preview(P.MATERIAL) and not P.is_preview("/Game/X/Builder_2.Builder_2"))
values = P.outline_values({P.OUTLINE: "/Game/T.T", "Diffuse": "/Game/D.D"}, {P.OUTLINE + "_Channel": [0, 1, 0, 0], "Tint": [1, 1, 1, 1]})
check("only the piece's outlines are taken", values == {"Textures": {P.OUTLINE: "/Game/T.T"}, "Vectors": {P.OUTLINE + "_Channel": [0, 1, 0, 0]}})
wood, blue = bpy.data.materials.new("wood"), bpy.data.materials.new("blue")
mesh.materials.append(wood)
bpy.context.scene.collection.objects.link(wall)
wall.location, wall.rotation_euler = (3, 2, 1), (0, 0, 1)
wall[C.BUILD] = 40.0
wall.keyframe_insert('["%s"]' % C.BUILD, frame=1)
P._material = lambda piece, mat: None
check("no material, no preview", P.add(wall) is None and P.of(wall) is None)
P._material = lambda piece, mat: blue
ghost = P.add(wall)
bpy.context.view_layer.update()


def opacity():
    wall.update_tag()
    bpy.context.view_layer.update()
    return round(ghost.evaluated_get(bpy.context.evaluated_depsgraph_get())["mp_cpd6"], 3)


check("one preview per piece", P.add(wall) is ghost and P.of(wall) is ghost)
check("it stands on the piece", (ghost.matrix_world.translation - wall.matrix_world.translation).length < 1e-6 and ghost.data is mesh)
check("the piece keeps its material", wall.material_slots[0].material is wood and ghost.material_slots[0].material is blue)
check("the piece keeps its keys, the preview has none of them", wall.animation_data.action and not ghost.animation_data.action and C.BUILD not in ghost)
check("whole while the piece is built", opacity() == 1.0)
wall.animation_data_clear()
wall[C.BUILD], wall[P.OPACITY] = 40.0, 50.0
check("its opacity follows the slider", opacity() == 0.5)
wall[C.BUILD], wall[P.OPACITY] = 100.0, 100.0
check("gone once built", opacity() == 0.0)
P.remove(wall)
check("removed", P.of(wall) is None and P.OPACITY not in wall)

# the materials the game builds with (material_porter/build_material.py), built by the app
M = importlib.import_module(package + ".material_porter.build_material")
wood_dir, brick_dir = "/Game/Packages/PBW/Wood/Materials/", "/Game/Packages/PBW/Brick/Materials/"


def swapped(path, mesh_name):
    found = M.building(path, mesh_name)
    return found and found[0].rsplit(".", 1)[-1]


check("a wall's", M.building(wood_dir + "Wood_lvl1_Static.Wood_lvl1_Static", "PBW_W1_Solid_LOD0") == (wood_dir + "Wood_lvl1_Wall.Wood_lvl1_Wall", {}))
check("a floor's, a roof's, a stair's", {swapped(brick_dir + "Brick_lvl2_Static_INST.X", "PBW_B2_" + n) for n in ("Floor", "RoofC", "StairW", "BalconyO")} == {"Brick_lv2_Floor_INST"})
check("a gable is a wall", {swapped(brick_dir + "Brick_lvl2_Static_INST.X", "PBW_B2_" + n) for n in ("RoofWall", "Roofwall")} == {"Brick_lvl2_Wall"})
check("a door leaf keeps its own, switched on", M.building(wood_dir + "Wood_lvl1_Door_Static.Wood_lvl1_Door_Static", "PBW_W1_Door")[1]["Builder Material"])
check("one that builds already is left alone", M.building(wood_dir + "Wood_lvl1_Wall.Wood_lvl1_Wall", "PBW_W1_Solid") is None and M.building(None, "x") is None)
mesh.name = "PBW_W1_WindowC_LOD0"
wood["mp_path"] = wood_dir + "Wood_lvl1_Static.Wood_lvl1_Static"
flying = bpy.data.materials.new("flying")
flying["mp_path"] = wood_dir + "Wood_lvl1_Wall.Wood_lvl1_Wall"
M.hook.build_exact = lambda job, data, **kw: flying if data["Path"] == flying["mp_path"] else None
check("a finished piece is told", M.finished(wall))
check("swapped on this piece alone", M.swap(wall) and wall.material_slots[0].material is flying and mesh.materials[0] is wood)
check("then it can build", not M.finished(wall))

# the edit grid (material_porter/edit_grid.py), its pictures left to the app
G = importlib.import_module(package + ".material_porter.edit_grid")
slots = [bpy.data.materials.new(n) for n in ("tile", "removed", "arrow")]
G._materials = lambda: slots


def faces(grid):
    """{material slot: slabs} as evaluated."""
    bpy.context.view_layer.update()
    out = {}
    for p in grid.evaluated_get(bpy.context.evaluated_depsgraph_get()).data.polygons:
        out[p.material_index] = out.get(p.material_index, 0) + 1
    return {k: v / 6 for k, v in out.items()}


grid = G.add(wall)
check("a window's grid opens on its hole", G.removed(grid) == (4,) and faces(grid) == {0: 8, 1: 1})
check("one grid per piece", G.add(wall) is grid)
G.set_removed(grid, (0, 4))
G.flip(grid)
check("flipped, the same tiles stay removed", G.removed(grid) == (2, 4) and faces(grid) == {0: 7, 1: 2})
owner, prop = G.switches(grid)[0]
G._set(owner, prop, True)
check("a tile's switch", G.removed(grid) == (0, 2, 4))
stair = bpy.data.objects.new("stair", bpy.data.meshes.new("PBW_W1_StairR_LOD0"))
bpy.context.scene.collection.objects.link(stair)
grid = G.add(stair)
check("stairs: corners and the arrows between them", faces(grid) == {0: 4, 2: 3})
G.set_removed(grid, (3,))
check("an arrow goes with its corner", faces(grid) == {0: 3, 1: 1, 2: 2})
check("a pillar has none", G.shape(bpy.data.objects.new("p", bpy.data.meshes.new("PBW_W1_Pillar"))) is None)
print("[construction_check] %d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
