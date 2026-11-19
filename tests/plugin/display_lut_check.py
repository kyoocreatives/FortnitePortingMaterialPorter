"""Checks the anime shader's display LUT: x 3 it is what the scene's view shows as the painted colour.

    blender -b --factory-startup --python-exit-code 1 -P tests/plugin/display_lut_check.py -- <plugin parent>

<plugin parent> holds the plugin as package fpmp_baseline (see translator_test.py). Exit code 0 when every check passes."""
import sys

import bpy
import numpy as np

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
import fpmp_baseline  # noqa: E402,F401
from fpmp_baseline.material_porter import display_lut  # noqa: E402

import PyOpenColorIO as OCIO  # noqa: E402

N = display_lut.SIZE
fails = []


def texel(img, r, g, b):
    """The LUT's value for colour (r, g, b) in grid steps: stack row G * 33 + B from the top, column R."""
    px = np.array(img.pixels[:], np.float32).reshape(N * N, N, 4)[::-1]
    return px[g * N + b, r, :3] * display_lut.MULTIPLIER


def shown(view, rgb):
    cfg = OCIO.GetCurrentConfig()
    t = OCIO.DisplayViewTransform(src=cfg.getColorSpace(OCIO.ROLE_SCENE_LINEAR).getName(), display="sRGB", view=view)
    return np.array(cfg.getProcessor(t).getDefaultCPUProcessor().applyRGB([float(x) for x in rgb]))


scene = bpy.context.scene
for view, colours, tol in (("Standard", ((16, 8, 24), (32, 4, 4), (0, 0, 0)), 1e-4),
                           ("AgX", ((16, 16, 16), (20, 16, 12), (32, 32, 32)), 2e-3)):
    scene.view_settings.view_transform = view
    display_lut.refresh()
    img = display_lut.image()
    for c in colours:
        want = display_lut._encode(np.array(c, np.float32) / (N - 1))
        got = shown(view, texel(img, *c))
        if np.abs(got - want).max() > tol:
            fails.append("%s %s: shows %s, painted %s" % (view, c, np.round(got, 4), np.round(want, 4)))
if bpy.data.images.get(display_lut.NAME) is not img:
    fails.append("a view change made a second image")

# registered, a render rebakes for the view it renders through (msgbus doesn't run in the background)
display_lut.register()
scene.view_settings.view_transform = "Standard"
for handler in list(bpy.app.handlers.render_pre):
    handler(scene)
if not np.allclose(texel(img, 16, 8, 24), np.array((16, 8, 24), np.float32) / (N - 1), atol=1e-4):
    fails.append("render_pre didn't rebake for Standard")
display_lut.unregister()

for fail in fails:
    print("[display_lut_check] FAIL", fail)
print("[display_lut_check] %d failed" % len(fails))
sys.exit(1 if fails else 0)
