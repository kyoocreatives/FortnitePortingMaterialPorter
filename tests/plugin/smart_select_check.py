"""Smart Select's parts (material_porter/smart_select.py).

    python plugin_test.py tests/plugin/smart_select_check.py
A tube in one piece, its edges split along a seam: a thicker cuff on an arm (folds alone find it), then a smooth tube
whose cuff is only painted (colour finds it). The wheel's sizes must climb and come back down."""
import sys

import bpy
import numpy as np

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
from fpmp_baseline.material_porter import smart_select  # noqa: E402

bad = []


def check(name, got, want=True):
    print("[smart_select_check] %s %s %s" % ("PASS" if got == want else "FAIL", name, "" if got == want else (got, want)))
    if got != want:
        bad.append(name)


N, RINGS = 24, 30


def tube(name, thick):
    """A tube along X, rings 10 to 19 the cuff; split vertices along the seam at angle 0."""
    co, uv, faces = [], [], []
    for r in range(RINGS + 1):
        rad = 0.1 + (thick if 10 <= r <= 20 else 0.0)
        x = 0.02 * r + (0.019 if thick and r == 9 else -0.019 if thick and r == 21 else 0.0)
        for i in range(N + 1):
            a = 2 * np.pi * i / N
            co.append((x, rad * np.cos(a), rad * np.sin(a)))
            uv.append((r / RINGS, i / N))
    for r in range(RINGS):
        for i in range(N):
            a = r * (N + 1) + i
            faces.append((a, a + 1, a + N + 2, a + N + 1))
    me = bpy.data.meshes.new(name)
    me.from_pydata(co, [], faces)
    layer = me.uv_layers.new()
    for loop in me.loops:
        layer.uv[loop.index].vector = uv[loop.vertex_index]
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


cuff = np.repeat([10 <= r < 20 for r in range(RINGS)], N)


def share(tree, face, size=smart_select.SIZE):
    got = np.zeros(len(cuff), bool)
    got[tree.faces(tree.region(face, size))] = True
    return (got & cuff).sum() / (got | cuff).sum()


mid = 15 * N + 3
folds, _ = smart_select.tree(tube("folds", 0.03))
rims = np.repeat([9 <= r <= 20 for r in range(RINGS)], N)      # the cuff and the walls joining it to the arm
part = np.sort(folds.faces(folds.region(mid, smart_select.SIZE)))
check("a thicker cuff and its rims, by folds", part.tolist(), np.flatnonzero(rims).tolist())

ob = tube("painted", 0.0)
img = bpy.data.images.new("T_Test_D", 90, 32)
px = np.ones((32, 90, 4), np.float32)
px[:, :, :3] = (0.8, 0.5, 0.4)
px[:, 30:60, :3] = (0.9, 0.9, 0.85)
img.pixels.foreach_set(px.ravel())
mat = bpy.data.materials.new("painted")
mat.use_nodes = True
mat.node_tree.nodes.new("ShaderNodeTexImage").image = img
ob.data.materials.append(mat)
painted, _ = smart_select.tree(ob)
check("the base colour image", smart_select.colour_images(ob), {0: img})
best = max(share(painted, mid, h * smart_select.NUDGE) for h in set(painted.height))
check("a painted cuff, by colour", best > 0.99)
check("cached", smart_select.tree(ob)[0] is painted)

size, up = 0.0, []
for _ in range(60):
    size = float(np.float32(painted.step(mid, size, True)))      # as the property keeps it
    up.append(len(painted.faces(painted.region(mid, size))))
check("wheel up reaches the whole tube", up[-1], len(cuff))
down = []
for _ in range(60):
    size = float(np.float32(painted.step(mid, size, False)))
    down.append(len(painted.faces(painted.region(mid, size))))
check("wheel down reaches one face", down[-1], 1)
check("steps only climb, then only fall", up == sorted(up) and down == sorted(down, reverse=True))
check("mirror: none across X", painted.mirrored(mid), None)
print("[smart_select_check] %d failed" % len(bad))
sys.exit(1 if bad else 0)
