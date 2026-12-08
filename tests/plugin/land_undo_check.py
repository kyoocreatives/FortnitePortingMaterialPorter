"""Painted landscape maps across Ctrl+Z (operator/fortnite_editor/land_store.py): after an undo the tab reads the maps
again from their packed files, but not one painted since its last pack (Blender's texture paint), which that would
take back; such paint is what painted_outside lists, so the tab packs it as an undo step before its next stroke.

    blender -b --factory-startup --python-exit-code 1 -P tests/plugin/land_undo_check.py -- <plugin parent>
"""
import sys

import bpy
import numpy as np

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
import fpmp_baseline  # noqa: E402,F401
from fpmp_baseline.operator.fortnite_editor import land_store  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print("[land_undo_check] %s %s %s" % ("PASS" if ok else "FAIL", name, detail))
    if not ok:
        FAILS.append(name)


def fill(img, v):
    img.pixels.foreach_set(np.full(len(img.pixels), v, np.float32))
    img.update()


def mean(img):
    a = np.empty(len(img.pixels), np.float32)
    img.pixels.foreach_get(a)
    return float(a.mean())


bpy.ops.mesh.primitive_plane_add()
ob = bpy.context.object
img = bpy.data.images.new("WM", 8, 8, alpha=True)
fill(img, 0.1)
img.pack()
ob["mp_weightmaps"] = {"Weightmap0": img.name}
ob_name = ob.name

check("nothing painted", land_store.painted_outside([ob]) == [])
fill(img, 0.6)          # texture paint: dirty, packed file older
check("texture paint listed", land_store.painted_outside([ob]) == [img])
land_store.reload_images([ob])          # what the tab does after an undo
check("texture paint kept after an undo", abs(mean(img) - 0.6) < 0.01, "%.3f" % mean(img))
img.pack()              # a tab stroke (or reread_painted) packs it
fill(img, 0.6)
img.pack()
bpy.ops.ed.undo_push(message="stroke 1")
fill(img, 0.9)          # the next tab stroke, packed at its end
img.pack()
bpy.ops.ed.undo_push(message="stroke 2")
bpy.ops.ed.undo()
ob, img = bpy.data.objects[ob_name], bpy.data.images["WM"]     # undo gives new datablocks
land_store.reload_images([ob])
check("a tab stroke still undoes", abs(mean(img) - 0.6) < 0.01, "%.3f" % mean(img))

print("[land_undo_check] %s" % ("FAIL %s" % FAILS if FAILS else "OK"))
sys.exit(1 if FAILS else 0)
