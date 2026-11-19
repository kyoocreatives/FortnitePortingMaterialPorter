"""Checks Free Unused Images: only the plugin's images that nothing uses go; the user's, used, faked, hidden and
shown ones stay.

    blender -b --factory-startup --python-exit-code 1 -P tests/plugin/image_purge_check.py -- <plugin parent>

<plugin parent> holds the plugin as package fpmp_baseline (see translator_test.py). Exit code 0 when every check passes."""
import sys

import bpy

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
import fpmp_baseline  # noqa: E402,F401
from fpmp_baseline.material_porter import images  # noqa: E402

FAILS, PASSES = [], [0]


def check(name, ok):
    if ok:
        PASSES[0] += 1
    else:
        FAILS.append(name)
        print("[image_purge_check] FAIL %s" % name)


def image(name, owned=False, mark=images.OWNED):
    img = bpy.data.images.new(name, 8, 8)
    img.pixels[:] = [0.5] * (8 * 8 * 4)
    img.pack()
    if owned:
        img[mark] = True if mark == images.OWNED else "/Game/T_" + name
    return img


bpy.ops.wm.read_factory_settings(use_empty=True)
unused = image("owned unused", True)
older = image("older mark", True, "mp_path")
used = image("owned used", True)
users = image("owned in group", True)
faked = image("owned faked", True)
faked.use_fake_user = True
hidden = image(".owned hidden", True)       # the editor's UI textures
mine = image("user's unused")

mat = bpy.data.materials.new("M")
mat.use_nodes = True
mat.node_tree.nodes.new("ShaderNodeTexImage").image = used
group = bpy.data.node_groups.new("G", "ShaderNodeTree")
group.nodes.new("ShaderNodeTexImage").image = users
group.use_fake_user = True

n, mb = images.purge_unused()
names = {i.name for i in bpy.data.images}
check("two removed", n == 2)
check("owned unused gone", "owned unused" not in names)
check("older mark gone", "older mark" not in names)
for kept in ("owned used", "owned in group", "owned faked", ".owned hidden", "user's unused"):
    check(kept + " kept", kept in names)
check("second run removes nothing", images.purge_unused()[0] == 0)

print("[image_purge_check] %d passed, %d failed" % (PASSES[0], len(FAILS)))
sys.exit(1 if FAILS else 0)
