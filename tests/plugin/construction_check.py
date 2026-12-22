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
print("[construction_check] %d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
