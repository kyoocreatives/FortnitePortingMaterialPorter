"""Face selection for shell fur zones (Shell Fur > Select): by a texture's channel, by colour, by material slot or by
bone weights, each replacing, adding to or taking from the Edit Mode selection.

Reads go through the mesh (obj.update_from_editmode, then foreach_get into numpy); only the selection is written to
the edit mesh. A face samples a texture at its UV centre and at its corners pulled a quarter toward the centre (so
texture padding past an island's edge is not read) and counts as in when most samples are. Image pixels are read once
per image (numpy, at most MAX_SIZE across) and kept until the image changes."""
import bmesh
import bpy
import numpy as np

MAX_SIZE = 1024          # pixel arrays kept at most this wide (every n-th pixel of a larger image)
INSET = 0.25             # corner samples pulled this far toward the face's UV centre
_pixels = {}             # image name -> (key, float32 array h x w x 4)


# ------------------------------------------------------------------ the material's images
def _images(tree, seen, out):
    """Every image in a node tree, its groups' and its closures' (Evaluate Closure zones are nodes of the tree)."""
    if tree is None or tree.name_full in seen:
        return
    seen.add(tree.name_full)
    for n in tree.nodes:
        img = getattr(n, "image", None)
        if isinstance(img, bpy.types.Image) and img not in out:
            out.append(img)
        sub = getattr(n, "node_tree", None)
        if sub is not None:
            _images(sub, seen, out)


def slot_images(obj):
    """[(image, {slot indices whose material uses it})], in slot order. A Bridge import's preview has no images: its
    game textures once load_bridge fetched them."""
    found = {}
    order = []
    for i, slot in enumerate(obj.material_slots):
        mat = slot.material
        if mat is None or mat.node_tree is None:
            continue
        imgs = []
        if mat.get("mp_bridge"):
            imgs = [img for _, img in _bridge_hit(mat) or () if _alive(img)]
        _images(mat.node_tree, set(), imgs)
        for img in imgs:
            if img.name not in found:
                found[img.name] = (img, set())
                order.append(img.name)
            found[img.name][1].add(i)
    return [found[n] for n in order]


# ------------------------------------------------------------------ a Bridge preview's game textures
_bridge = {}     # (material, mp_path, mp_params) -> [(parameter, image)] or an error string


def _bridge_key(mat):
    return mat.name_full, str(mat.get("mp_path") or ""), str(mat.get("mp_params") or "")


def _bridge_hit(mat):
    hit = _bridge.get(_bridge_key(mat))
    return hit if isinstance(hit, list) else None


def _alive(img):
    try:
        return img.name is not None
    except ReferenceError:
        return False


def bridge_pending(obj):
    """(previews not loaded yet, errors of those that failed) of the object's Bridge preview slots."""
    todo, errors = 0, []
    for slot in obj.material_slots:
        mat = slot.material
        if mat is None or not mat.get("mp_bridge"):
            continue
        hit = _bridge.get(_bridge_key(mat))
        if isinstance(hit, str):
            if hit not in errors:
                errors.append(hit)
        elif hit is None or not all(_alive(img) for _, img in hit):
            todo += 1
    return todo, errors


def _texture_path(v):
    if isinstance(v, dict):
        v = v.get("ObjectPath") or v.get("Path") or v.get("path") or ""
    return str(v or "")


def load_bridge(obj, app=None):
    """Fetches the game textures of the object's Bridge previews from the app (its material's texture parameters, the
    slot's own over them) as images, at most MAX_SIZE; kept per material. Returns (images loaded, [errors])."""
    import json
    from .app_client import AppClient, AppError
    from .env import _load
    from .hook import URL
    app = app or AppClient(URL)
    app.max_texture = MAX_SIZE
    count, errors = 0, []
    for slot in obj.material_slots:
        mat = slot.material
        if mat is None or not mat.get("mp_bridge") or not mat.get("mp_path"):
            continue
        key = _bridge_key(mat)
        hit = _bridge.get(key)
        if isinstance(hit, list) and all(_alive(img) for _, img in hit):
            continue
        try:
            textures = dict((app.get("material", mat["mp_path"]).get("textures") or {}))
            textures.update((json.loads(mat.get("mp_params") or "{}").get("textures") or {}))
            out = []
            for param, value in textures.items():
                path = _texture_path(value)
                if not path:
                    continue
                try:
                    rec = app.texture(path)
                except AppError as e:
                    if "isn't answering" in str(e):
                        raise
                    print("[FNPORTING] fur select: %s" % e)     # one texture the app can't give: the others still
                    continue
                if int(rec.get("Depth") or 1) > 1:      # volume textures have no UV to sample
                    continue
                img = _load(rec["File"], int(rec.get("Width") or 0), int(rec.get("Height") or 0))
                try:
                    img.colorspace_settings.name = "sRGB" if rec.get("Srgb") and not rec.get("Hdr") else "Non-Color"
                except TypeError:
                    pass
                img["mp_path"] = path
                img["mp_fur_param"] = param
                out.append((param, img))
            if not out:
                raise ValueError("%s: the app gave no textures" % mat.name)
            _bridge[key] = out
            count += len(out)
        except (AppError, OSError, KeyError, ValueError) as e:
            down = "isn't answering" in str(e)
            msg = "The app isn't answering at %s: start it, then load again" % app.url if down else str(e)
            _bridge[key] = msg
            errors.append(msg)
            if down:        # the other previews would wait on it too
                break
    return count, errors


def pixels(img):
    """The image's pixels as float32 h x w x 4 (rows bottom up), at most MAX_SIZE across; None when it has none."""
    key = (tuple(img.size), img.filepath_raw, img.is_dirty, img.source)
    hit = _pixels.get(img.name)
    if hit is not None and hit[0] == key:
        return hit[1]
    w, h = img.size
    if w == 0 or h == 0:
        return None
    ch = img.channels
    flat = np.empty(w * h * ch, np.float32)
    img.pixels.foreach_get(flat)
    arr = flat.reshape(h, w, ch)
    step = max(1, (max(w, h) + MAX_SIZE - 1) // MAX_SIZE)
    if step > 1:
        arr = arr[::step, ::step]
    if ch < 4:
        full = np.ones(arr.shape[:2] + (4,), np.float32)
        full[..., :ch] = arr
        if ch == 1:
            full[..., 1] = full[..., 2] = arr[..., 0]
        arr = full
    arr = np.ascontiguousarray(arr)
    _pixels[img.name] = (key, arr)
    return arr


# ------------------------------------------------------------------ mesh reads
class Mesh:
    """The mesh's arrays the selections read. In Edit Mode, read from a copy of the mesh made after
    update_from_editmode (an edit mesh's attributes, UVs included, have no data of their own)."""

    def __init__(self, obj, groups=None):
        me = obj.data
        tmp = None
        if obj.mode == 'EDIT':
            obj.update_from_editmode()
            me = tmp = obj.data.copy()
        try:
            self.np, self.nv, self.ne, nl = len(me.polygons), len(me.vertices), len(me.edges), len(me.loops)
            self.start = np.empty(self.np, np.int32)
            me.polygons.foreach_get("loop_start", self.start)
            self.total = np.empty(self.np, np.int32)
            me.polygons.foreach_get("loop_total", self.total)
            self.loop_poly = np.repeat(np.arange(self.np, dtype=np.int32), self.total)
            self.material_index = np.empty(self.np, np.int32)
            me.polygons.foreach_get("material_index", self.material_index)
            self.vi = np.empty(nl, np.int32)
            me.loops.foreach_get("vertex_index", self.vi)
            self.ei = np.empty(nl, np.int32)
            me.loops.foreach_get("edge_index", self.ei)
            self.uv = None
            if me.uv_layers.active is not None and nl:
                self.uv = np.empty(nl * 2, np.float32)
                me.uv_layers.active.uv.foreach_get("vector", self.uv)
                self.uv = self.uv.reshape(-1, 2)
            self.weights = None
            if groups:
                self.weights = np.zeros(self.nv, np.float32)
                w = self.weights
                for v in me.vertices:
                    for g in v.groups:
                        if g.group in groups:
                            w[v.index] += g.weight
        finally:
            if tmp is not None:
                bpy.data.meshes.remove(tmp)

    def per_face(self, loop_values):
        """Mean of a per-loop value over each face."""
        return np.add.reduceat(loop_values, self.start, axis=0) / self.total.reshape((-1,) + (1,) * (loop_values.ndim - 1))

    def samples(self):
        """UV samples per face: (centre per face, inset corners per loop); None without a UV map."""
        if self.uv is None or not self.np:
            return None
        centre = self.per_face(self.uv)
        corners = self.uv + (centre[self.loop_poly] - self.uv) * INSET
        return centre, corners


def _lookup(arr, uv):
    h, w = arr.shape[:2]
    x = (np.floor(np.mod(uv[:, 0], 1.0) * w).astype(np.int32)) % w
    y = (np.floor(np.mod(uv[:, 1], 1.0) * h).astype(np.int32)) % h
    return arr[y, x]


def _vote(m, inside_centre, inside_corners):
    """In when most of a face's samples (its centre and corners) are."""
    votes = np.add.reduceat(inside_corners.astype(np.int32), m.start) + inside_centre
    return votes * 2 > m.total + 1


def _channel(px, channel):
    if channel == 'L':
        return px[:, 0] * 0.2126 + px[:, 1] * 0.7152 + px[:, 2] * 0.0722
    return px[:, "RGBA".index(channel)]


def by_texture(obj, image_name, channel, low, high, m=None):
    """Faces whose texture channel lies in [low, high], on faces whose material uses the image."""
    m = m or Mesh(obj)
    found = next(((img, slots) for img, slots in slot_images(obj) if img.name == image_name), None)
    s = m.samples()
    if found is None or s is None:
        return np.zeros(m.np, bool)
    arr = pixels(found[0])
    if arr is None:
        return np.zeros(m.np, bool)
    centre, corners = s
    vc, vk = _channel(_lookup(arr, centre), channel), _channel(_lookup(arr, corners), channel)
    out = _vote(m, (vc >= low) & (vc <= high), (vk >= low) & (vk <= high))
    return out & np.isin(m.material_index, list(found[1]))


def _encode(img, rgb):
    """A linear colour in the image's stored encoding (an sRGB image's bytes are sRGB)."""
    rgb = np.asarray(rgb, np.float32)
    if img.colorspace_settings.name.lower().startswith("srgb") and not img.is_float:
        rgb = np.where(rgb <= 0.0031308, rgb * 12.92, 1.055 * np.power(np.maximum(rgb, 0), 1 / 2.4) - 0.055)
    return rgb


def _decode(img, rgb):
    rgb = np.asarray(rgb, np.float32)
    if img.colorspace_settings.name.lower().startswith("srgb") and not img.is_float:
        rgb = np.where(rgb <= 0.04045, rgb / 12.92, np.power((rgb + 0.055) / 1.055, 2.4))
    return rgb


def by_colour(obj, image_name, colour, tolerance, m=None):
    """Faces whose texture colour is within `tolerance` of `colour` (linear; compared as the image stores it, 0..1
    over the RGB distance / sqrt 3)."""
    m = m or Mesh(obj)
    found = next(((img, slots) for img, slots in slot_images(obj) if img.name == image_name), None)
    s = m.samples()
    if found is None or s is None:
        return np.zeros(m.np, bool)
    arr = pixels(found[0])
    if arr is None:
        return np.zeros(m.np, bool)
    want = _encode(found[0], colour[:3])
    centre, corners = s
    lim = (tolerance * np.sqrt(3.0)) ** 2

    def near(px):
        d = px[:, :3] - want
        return np.einsum("ij,ij->i", d, d) <= lim
    out = _vote(m, near(_lookup(arr, centre)), near(_lookup(arr, corners)))
    return out & np.isin(m.material_index, list(found[1]))


def face_colour(obj, image_name, face):
    """The mean colour (linear) of the image over a face's samples, or None."""
    m = Mesh(obj)
    found = next((img for img, _ in slot_images(obj) if img.name == image_name), None)
    s = m.samples()
    if found is None or s is None or not 0 <= face < m.np:
        return None
    arr = pixels(found)
    if arr is None:
        return None
    centre, corners = s
    a, n = m.start[face], m.total[face]
    px = np.concatenate([_lookup(arr, centre[face:face + 1]), _lookup(arr, corners[a:a + n])])
    return tuple(float(v) for v in _decode(found, px[:, :3].mean(axis=0)))


def by_slot(obj, slot, m=None):
    m = m or Mesh(obj)
    return m.material_index == slot


def bone_groups(obj, name, children):
    """Vertex group indices: `name`, and with `children` the groups of its bone's descendants (the armature's)."""
    names = {name}
    if children:
        arm = next((md.object for md in obj.modifiers if md.type == 'ARMATURE' and md.object is not None), None) \
            or (obj.parent if obj.parent is not None and obj.parent.type == 'ARMATURE' else None)
        bone = arm.data.bones.get(name) if arm is not None else None
        if bone is not None:
            names |= {b.name for b in bone.children_recursive}
    return [g.index for g in obj.vertex_groups if g.name in names]


def by_bone(obj, name, children, threshold, m=None):
    """Faces whose vertices' summed weight to the group (and its bone's children) averages threshold or more."""
    idx = set(bone_groups(obj, name, children))
    if not idx:
        return np.zeros((m or Mesh(obj)).np, bool)
    if m is None or m.weights is None:
        m = Mesh(obj, idx)
    return m.per_face(m.weights[m.vi]) >= threshold


# ------------------------------------------------------------------ the edit-mode selection
def current(obj):
    bm = bmesh.from_edit_mesh(obj.data)
    return np.fromiter((f.select for f in bm.faces), bool, len(bm.faces))


def write(obj, mask, m=None):
    """Make the edit mesh's face selection `mask`; vertices and edges of selected faces selected, the rest not."""
    m = m or Mesh(obj)
    me = obj.data
    on = mask[m.loop_poly]
    vsel = np.zeros(m.nv, bool)
    vsel[m.vi[on]] = True
    esel = np.zeros(m.ne, bool)
    esel[m.ei[on]] = True
    bm = bmesh.from_edit_mesh(me)
    if len(bm.faces) != m.np or len(bm.verts) != len(vsel) or len(bm.edges) != len(esel):
        raise RuntimeError("the edit mesh changed under the selection")
    for el, s in zip(bm.verts, vsel.tolist()):
        el.select = s
    for el, s in zip(bm.edges, esel.tolist()):
        el.select = s
    for el, s in zip(bm.faces, mask.tolist()):
        el.select = s
    bmesh.update_edit_mesh(me, loop_triangles=False, destructive=False)


def combine(base, mask, mode):
    if mode == 'ADD':
        return base | mask
    if mode == 'SUBTRACT':
        return base & ~mask
    return mask
