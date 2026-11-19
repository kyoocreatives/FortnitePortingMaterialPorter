"""The anime shader's inverse tonemap LUT, for the scene's own view transform.

MF_ApplyLUT emits VT_InverseLUT(colour) x 3: UE's tonemapper then shows the painted colour (sRGB-encoded colour =
screen). That LUT inverts UE's filmic curve only, so under AgX or Standard it shifts hues and blows out. Every
material samples one shared image instead, baked from the inverse of the scene's view (OCIO) with the game LUT's
layout (33 texels a side, slices stacked, x = R, y = B, z = G), and rebaked when the view changes.
"""
import bpy
import numpy as np

from .images import own

NAME = "MP Display LUT"
GAME_LUT = "VT_InverseLUT"
SIZE = 33
MULTIPLIER = 3.0        # MF_ApplyLUT's "LUT Multiplier" default: the game LUT holds emission / 3
_KEY = "mp_display_view"
_OWNER = object()


def is_game_lut(key):
    return key.split("/")[-1].split(".")[0] == GAME_LUT


def image():
    """The shared LUT image, baked for the current scene's view."""
    img = bpy.data.images.get(NAME)
    if img is None or tuple(img.size) != (SIZE, SIZE * SIZE):
        img = own(bpy.data.images.new(NAME, SIZE, SIZE * SIZE, alpha=True, float_buffer=True))
        img.alpha_mode = 'CHANNEL_PACKED'
        img.colorspace_settings.name = 'Non-Color'
    _bake(img, bpy.context.scene)
    return img


def _signature(scene):
    v, d = scene.view_settings, scene.display_settings
    return "%s|%s|%s|%.4f|%.4f" % (d.display_device, v.view_transform, v.look, v.exposure, v.gamma)


def _bake(img, scene, force=False):
    if scene is None:
        return
    sig = _signature(scene)
    if not force and img.get(_KEY) == sig:
        return
    px = np.ones((SIZE * SIZE, SIZE, 4), np.float32)
    k = np.arange(SIZE, dtype=np.float32) / (SIZE - 1)
    # stack row (top first) = G * 33 + B, column = R
    g, b, r = np.meshgrid(k, k, k, indexing='ij')
    lin = np.stack([r, g, b], -1).reshape(-1, 3)
    px[..., :3] = (_inverse_view(scene, _encode(lin)) / MULTIPLIER).reshape(SIZE * SIZE, SIZE, 3)
    img.pixels.foreach_set(px[::-1].ravel())        # Blender's rows run bottom up
    img.pack()
    img[_KEY] = sig


def _encode(x):
    x = np.clip(x, 0.0, 1.0)
    return np.where(x <= 0.0031308, 12.92 * x, 1.055 * np.power(x, 1 / 2.4) - 0.055).astype(np.float32)


def _inverse_view(scene, shown):
    """Scene-linear colours the scene's view shows as these sRGB-encoded ones (black where the view can't reach)."""
    v, d = scene.view_settings, scene.display_settings
    rgb = np.ascontiguousarray(shown, np.float32)
    if v.gamma != 1.0:
        rgb = np.power(rgb, v.gamma)
    try:
        import PyOpenColorIO as OCIO
        cfg = OCIO.GetCurrentConfig()
        src = cfg.getColorSpace(OCIO.ROLE_SCENE_LINEAR).getName()
        pipe = OCIO.LegacyViewingPipeline()
        pipe.setDisplayViewTransform(OCIO.DisplayViewTransform(src=src, display=d.display_device, view=v.view_transform))
        if v.look not in ("", "None"):
            pipe.setLooksOverrideEnabled(True)
            pipe.setLooksOverride(v.look)
        proc = cfg.getProcessor(pipe.getProcessor(cfg).createGroupTransform(), OCIO.TRANSFORM_DIR_INVERSE)
        flat = rgb.reshape(-1).copy()
        proc.getDefaultCPUProcessor().applyRGB(flat)
        rgb = flat.reshape(-1, 3)
    except Exception as e:      # no OCIO or a view it can't invert: Standard's inverse
        print("[FNPORTING] [Material Porter] display LUT: %s view not inverted (%s)" % (v.view_transform, e))
        rgb = np.where(rgb <= 0.04045, rgb / 12.92, np.power((rgb + 0.055) / 1.055, 2.4))
    return np.maximum(np.nan_to_num(rgb), 0.0) / (2.0 ** v.exposure)


def refresh(*_):
    img = bpy.data.images.get(NAME)
    if img is not None:
        _bake(img, bpy.context.scene)


def _watch():
    bpy.msgbus.clear_by_owner(_OWNER)
    for key in ((bpy.types.ColorManagedViewSettings, "view_transform"), (bpy.types.ColorManagedViewSettings, "look"),
                (bpy.types.ColorManagedViewSettings, "exposure"), (bpy.types.ColorManagedViewSettings, "gamma"),
                (bpy.types.ColorManagedDisplaySettings, "display_device")):
        bpy.msgbus.subscribe_rna(key=key, owner=_OWNER, args=(), notify=refresh)


@bpy.app.handlers.persistent
def _on_load(*_):
    _watch()
    refresh()


@bpy.app.handlers.persistent
def _on_render(*_):
    refresh()


def register():
    bpy.app.handlers.load_post.append(_on_load)
    bpy.app.handlers.render_pre.append(_on_render)
    _watch()


def unregister():
    for handlers, fn in ((bpy.app.handlers.load_post, _on_load), (bpy.app.handlers.render_pre, _on_render)):
        if fn in handlers:
            handlers.remove(fn)
    bpy.msgbus.clear_by_owner(_OWNER)
