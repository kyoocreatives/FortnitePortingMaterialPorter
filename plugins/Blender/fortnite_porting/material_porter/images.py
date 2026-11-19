"""Textures imports load (marked as the plugin's), and freeing the ones nothing uses any more: a map's cells leave
hundreds behind (packed, they stay in the .blend). Images the plugin didn't make are never touched."""
import bpy

OWNED = "mp_owned"
OLDER_MARKS = ("mp_path", "mp_tex")     # set on textures before OWNED existed


def own(img):
    """Marks an image the plugin loaded or made for a material."""
    if img is not None and not img.get(OWNED):
        img[OWNED] = True
    return img


def owned(img):
    # not by file path: Map Images and the user's own loads come from the same export folder
    return bool(img.get(OWNED)) or any(img.get(k) for k in OLDER_MARKS)


def _shown():
    """Images open in an image editor (not users Blender counts)."""
    out = set()
    for wm in bpy.data.window_managers:
        for win in wm.windows:
            for area in win.screen.areas:
                for space in area.spaces:
                    if space.type == 'IMAGE_EDITOR' and space.image is not None:
                        out.add(space.image)
    return out


def unused():
    """The plugin's images that no datablock uses: [(image, bytes it holds)]."""
    candidates = {img for img in bpy.data.images
                  if img.library is None and not img.use_fake_user and not img.name.startswith(".") and owned(img)}
    if not candidates:
        return []
    candidates -= _shown()
    users = bpy.data.user_map(subset=candidates)
    return [(img, _held(img)) for img in candidates if not users.get(img)]


def _held(img):
    b = img.packed_file.size if img.packed_file else 0
    if img.has_data:
        w, h = img.size
        b += w * h * (16 if img.is_float else 4)
    return b


def purge_unused():
    """Removes the plugin's unused images. Returns (count, MB freed)."""
    gone = unused()
    if gone:
        bpy.data.batch_remove([img for img, _ in gone])
    return len(gone), round(sum(b for _, b in gone) / 2**20)
