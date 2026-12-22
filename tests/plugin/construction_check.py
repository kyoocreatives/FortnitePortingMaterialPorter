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
print("[construction_check] %d passed, %d failed" % (passed, failed))
sys.exit(1 if failed else 0)
