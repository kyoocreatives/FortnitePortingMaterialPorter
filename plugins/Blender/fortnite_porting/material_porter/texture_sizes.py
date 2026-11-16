"""Size By Object: a map's or prefab's textures only as large as the objects using them need (the app works the sizes
out from UE's streaming data: MPTextureSizes on the export, for the materials in MPSizedMaterials).

A scene holds one image per texture, the largest asked for: a texture asked for larger than its image is loaded at the
new size and takes over the smaller image's users; one asked for smaller reuses the larger image."""
import bpy

KEY_TEX = "mp_tex"      # image: the texture's path, as the app was asked for it
KEY_CAP = "mp_cap"      # image: the size cap it was loaded at (0: full size)

_images = {}            # norm(texture path) -> its image, the largest loaded


def norm(path):
    """A texture or material path without its object name, lower case."""
    path = (path or "").lower()
    head, _, last = path.rpartition("/")
    return head + "/" + last.split(".")[0] if head else last.split(".")[0]


def larger(a, b):
    """Whether cap a gives a larger image than cap b (0: full size)."""
    return a != b and (a == 0 or (b != 0 and a > b))


def _alive(img):
    try:
        img.name
        return True
    except ReferenceError:
        return False


def begin(app, data):
    """The export's sizes on the import's client (none when the app didn't size it), and the images loaded before."""
    sizes = (data or {}).get("MPTextureSizes") or {}
    app.sizes = {norm(k): int(v) for k, v in sizes.items()}
    app.sized = {norm(p) for p in (data or {}).get("MPSizedMaterials") or []}
    app.sizing = False
    _images.clear()
    for img in bpy.data.images:
        k = img.get(KEY_TEX)
        if k and (k not in _images or larger(img.get(KEY_CAP, 0), _images[k].get(KEY_CAP, 0))):
            _images[k] = img
    app.loaded = {k: img.get(KEY_CAP, 0) for k, img in _images.items()}


def adopt(app, img, key, cap):
    """Tags a loaded image with its texture; a smaller image of the texture hands its users over and goes."""
    k = norm(key)
    img[KEY_TEX], img[KEY_CAP] = k, cap or 0
    old = _images.get(k)
    if old is not None and old != img and _alive(old):
        if not larger(img[KEY_CAP], old.get(KEY_CAP, 0)):
            return
        name = old.name
        old.user_remap(img)
        bpy.data.images.remove(old)
        img.name = name
    _images[k] = img
    app.loaded[k] = img[KEY_CAP]


def _image_nodes(tree, seen):
    if tree is None or tree.name in seen:
        return
    seen.add(tree.name)
    for n in tree.nodes:
        if n.bl_idname == "ShaderNodeTexImage" and n.image is not None:
            yield n.image
        elif n.bl_idname == "ShaderNodeGroup":
            yield from _image_nodes(n.node_tree, seen)


def fit(app, mat, path):
    """A material built before (another import, or a copy's shared images): images this import wants larger are
    loaded larger."""
    if mat is None or not app.loaded or not any(larger(app.max_texture, c) for c in app.loaded.values()):
        return
    from .env import _load
    app.sizing = norm(path) in app.sized
    for img in {i.name: i for i in _image_nodes(mat.node_tree, set())}.values():
        key, have = img.get("mp_path"), img.get(KEY_CAP)
        if not key or have is None or not larger(app.wanted(key), have):
            continue
        rec = app.texture(key)
        new = _load(rec["File"], int(rec.get("Width") or 0), int(rec.get("Height") or 0))
        if new == img:
            continue
        new.colorspace_settings.name = img.colorspace_settings.name
        new.alpha_mode = img.alpha_mode
        new["mp_path"] = key
        adopt(app, new, key, rec.get("Cap"))
