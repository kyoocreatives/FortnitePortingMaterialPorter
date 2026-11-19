"""Data appended from FP's .blend files: duplicate images merged, what an import didn't use removed."""
import os

import bpy

# datablocks this session appended from FP's data files
appended_ids: list = []


def appended(data_to):
    # the data file's groups carry an old addon_version (4.0.0): unstamped, the next export found them outdated and
    # appended the library again (1 s per export, 76 times in a map cell)
    from ..utils import version_string
    for g in data_to.node_groups:
        if g is not None:
            g["addon_version"] = version_string()
    for ids in (data_to.node_groups, data_to.materials, data_to.images, data_to.objects, data_to.fonts):
        appended_ids.extend(i for i in ids if i is not None)


_listed = {}        # .blend path -> (mtime, {collection: [names]}), its datablock names


def _names(path):
    mtime = os.path.getmtime(path)
    got = _listed.get(path)
    if got is None or got[0] != mtime:
        with bpy.data.libraries.load(path) as (data_from, _):
            got = _listed[path] = (mtime, {k: list(getattr(data_from, k)) for k in
                                           ("node_groups", "materials", "images", "objects", "fonts")})
    return got[1]


def library_present(path, is_current_version_group):
    """utils._blend_library_data_present without opening the file each time (0.2 s per export of a map)."""
    if not os.path.exists(path):
        return True
    names = _names(path)
    for name in names["node_groups"]:
        if name.startswith("."):
            continue
        group = bpy.data.node_groups.get(name)
        if group is None or not is_current_version_group(group):
            return False
    for kind in ("materials", "objects"):
        if any(not n.startswith(".") and getattr(bpy.data, kind).get(n) is None for n in names[kind]):
            return False
    return all(getattr(bpy.data, kind).get(n) is not None for kind in ("images", "fonts") for n in names[kind])


def merge_duplicate_images():
    """Merge copies of the same file (same colour space and alpha) that appended node groups bring (image.001...). Returns the count removed."""
    kept, gone = {}, 0
    for img in sorted(bpy.data.images, key=lambda i: (len(i.name), i.name)):
        if img.source != 'FILE' or not img.filepath or img.library is not None or img.packed_file is not None:
            continue
        key = (os.path.normcase(os.path.abspath(bpy.path.abspath(img.filepath))), img.colorspace_settings.name, img.alpha_mode)
        first = kept.setdefault(key, img)
        if first is img:
            continue
        img.user_remap(first)
        bpy.data.images.remove(img)
        gone += 1
    if gone:
        print("[material_porter] %d duplicate images merged" % gone)
    return gone


def drop_unused_blend_data():
    """Remove appended datablocks nothing uses (shader library groups, packed textures, bone shapes)."""
    from ..utils import loaded_versions
    removed = 0
    while True:
        alive = []
        for i in appended_ids:
            try:
                i.users
            except ReferenceError:
                continue
            alive.append(i)
        appended_ids[:] = alive
        unused = [i for i in alive if i.users == 0 and not i.use_fake_user]
        if not unused:
            break
        bpy.data.batch_remove(unused)
        removed += len(unused)
    if removed:
        loaded_versions.clear()
    return removed
