"""Smart region selection (Shell Fur > Select Faces > Smart Select, Shift Alt L): the mesh cut into the parts one sees (a
collar, a sleeve, a trim), whatever its topology.

Select Linked fails on game meshes: vertices are split along UV seams (it picks a shard), and welded, a body and its
clothes are one piece (it picks everything). Here faces are joined across split vertices, and neighbouring regions are
merged two by two, the most alike first, into a tree. How unlike two regions are:
    colour      distance between their mean base colours (Lab), read from a small copy of the texture
    folds       the angle along their common border, a hollow counting more than a ridge
    slots       another material
times a power of the smaller one's area, so that specks join what surrounds them. A face's region at a size is the
largest one holding it that was made below that cost; the wheel steps through the regions holding the face."""
import heapq

import bpy
import numpy as np

from . import fur_select

COLOUR_PX = 256          # base colour textures are averaged down to this: a knit or a print reads as one colour
AREA_POWER = 0.2         # how much smaller regions merge first
RIDGE = 0.35             # a convex angle's weight, against a concave one's 1
SLOT = 0.6               # another material slot's cost
SIZE = 0.18              # the default size: 16 of 17 hand-selected parts of a skin in one pick
STEP = 1.15              # a wheel step grows the region by at least this much (area)
NUDGE = 1.00001          # a size is kept in a 32-bit property: rounded down, it would miss its own region
RISE = 1.0001            # a region costs at least this much more than its parts: each has a size of its own
_trees = {}              # object name -> (key, Tree)
_small = {}              # image name -> (size, small Lab copy)

# a material's base colour among its textures, best first: by parameter, then by the texture's name
_PARAMS = ("diffuse", "basecolor", "base color", "color_lit_map", "albedo", "color")
_SUFFIXES = ("_d", "_cl", "_bc", "_basecolor", "_diffuse", "_albedo", "_c")
_NOT = ("normal", "mask", "emissive", "shaded", "dfl", "noise", "ramp", "lut", "spec")


def _rank(img):
    param = str(img.get("mp_fur_param") or "").casefold()
    name = str(img.get("mp_path") or img.name).split("/")[-1].split("~")[-1].split(".")[0].split("@")[0].casefold()
    if any(w in param or w in name for w in _NOT):
        return None
    for i, w in enumerate(_PARAMS):
        if w in param:
            return i
    return next((10 + i for i, s in enumerate(_SUFFIXES) if name.endswith(s)), None)


def colour_images(obj):
    """{slot index: its base colour image}, for the slots that have one."""
    best = {}
    for img, slots in fur_select.slot_images(obj):
        r = _rank(img)
        if r is None:
            continue
        for s in slots:
            if s not in best or r < best[s][0]:
                best[s] = (r, img)
    return {s: img for s, (_, img) in best.items()}


def _lab(rgb):
    """sRGB (0..1) to CIE Lab / 100."""
    c = np.clip(rgb, 0.0, 1.0)
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = c @ np.array([[0.4124, 0.2126, 0.0193], [0.3576, 0.7152, 0.1192], [0.1805, 0.0722, 0.9505]], np.float32)
    xyz /= np.array([0.9505, 1.0, 1.089], np.float32)
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16.0 / 116.0)
    return np.stack([1.16 * f[..., 1] - 0.16, 5.0 * (f[..., 0] - f[..., 1]), 2.0 * (f[..., 1] - f[..., 2])], -1)


def _small_lab(img):
    arr = fur_select.pixels(img)
    if arr is None:
        return None
    hit = _small.get(img.name)
    if hit is not None and hit[0] is arr:
        return hit[1]
    h, w = arr.shape[:2]
    step = max(1, max(h, w) // COLOUR_PX)
    rgb = arr[:h // step * step, :w // step * step, :3]
    rgb = rgb.reshape(h // step, step, w // step, step, 3).mean(axis=(1, 3))
    lab = _lab(rgb).astype(np.float32)
    _small[img.name] = (arr, lab)
    return lab


def _face_colours(obj, m):
    """Mean Lab colour per face; faces without a texture all share one grey."""
    out = np.zeros((m.np, 3), np.float32)
    s = m.samples()
    if s is None:
        return out
    centre, corners = s
    for slot, img in colour_images(obj).items():
        lab = _small_lab(img)
        if lab is None:
            continue
        on = m.material_index == slot
        if on.any():
            faces = (fur_select._lookup(lab, centre) + m.per_face(fur_select._lookup(lab, corners))) * 0.5
            out[on] = faces[on]
    return out


class Shape:
    """Vertex positions and polygon normals, centres and areas, as Mesh reads the rest."""

    def __init__(self, obj):
        me = obj.data
        tmp = None
        if obj.mode == 'EDIT':
            obj.update_from_editmode()
            me = tmp = obj.data.copy()
        try:
            def read(items, name, n):
                a = np.empty(len(items) * n, np.float32)
                items.foreach_get(name, a)
                return a.reshape(-1, n) if n > 1 else a
            self.co = read(me.vertices, "co", 3)
            self.normal = read(me.polygons, "normal", 3)
            self.centre = read(me.polygons, "center", 3)
            self.area = read(me.polygons, "area", 1)
        finally:
            if tmp is not None:
                bpy.data.meshes.remove(tmp)


def _borders(m, sh):
    """Pairs of faces sharing an edge, across split vertices: (face a, face b, length, fold)."""
    size = float(np.ptp(sh.co, axis=0).max()) or 1.0
    grid = np.round(sh.co / (size * 1e-5)).astype(np.int64)
    weld = np.unique(grid, axis=0, return_inverse=True)[1].ravel()
    nl = len(m.vi)
    nxt = np.arange(nl) + 1
    last = m.start + m.total - 1
    nxt[last] = m.start
    a, b = weld[m.vi], weld[m.vi[nxt]]
    key = np.minimum(a, b).astype(np.int64) * (int(weld.max()) + 1) + np.maximum(a, b)
    order = np.argsort(key, kind='stable')
    same = (key[order][1:] == key[order][:-1]) & (a != b)[order][1:]
    l0, l1 = order[:-1][same], order[1:][same]
    f0, f1 = m.loop_poly[l0], m.loop_poly[l1]
    keep = f0 != f1
    l0, f0, f1 = l0[keep], f0[keep], f1[keep]
    length = np.linalg.norm(sh.co[m.vi[l0]] - sh.co[m.vi[nxt[l0]]], axis=1)
    cos = np.clip(np.einsum("ij,ij->i", sh.normal[f0], sh.normal[f1]), -1.0, 1.0)
    angle = np.arccos(cos) / np.pi
    hollow = np.einsum("ij,ij->i", sh.centre[f1] - sh.centre[f0], sh.normal[f0]) > 0.0
    return f0, f1, length, angle * np.where(hollow, 1.0, RIDGE)


class Tree:
    """The merges: `parent` of each region (faces first, then merges in order; -1 at the top) and its `cost`."""

    def __init__(self, obj, colour=1.0, folds=1.0, m=None):
        m = m or fur_select.Mesh(obj)
        sh = Shape(obj)
        n = self.n = m.np
        self.centre = sh.centre
        f0, f1, length, fold = _borders(m, sh)
        slot = (m.material_index[f0] != m.material_index[f1]) * SLOT
        edge = fold * folds + slot
        total = float(sh.area.sum()) or 1.0
        area = (np.maximum(sh.area / total, 1e-9)).tolist()
        lab = [tuple(c) for c in (_face_colours(obj, m) * colour).tolist()]
        near = [dict() for _ in range(n)]        # region -> {neighbour: (border length, length x edge cost)}
        for a, b, w, e in zip(f0.tolist(), f1.tolist(), np.maximum(length, 1e-9).tolist(), edge.tolist()):
            old = near[a].get(b)
            v = (w, w * e) if old is None else (old[0] + w, old[1] + w * e)
            near[a][b] = near[b][a] = v

        def cost(a, b, v):
            p, q = lab[a], lab[b]
            d = ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2) ** 0.5
            return (d + v[1] / v[0] + 1e-4) * min(area[a], area[b]) ** AREA_POWER

        heap = [(cost(a, b, v), a, b) for a in range(n) for b, v in near[a].items() if a < b]
        heapq.heapify(heap)
        parent, height = [-1] * n, [0.0] * n
        while heap:
            c, a, b = heapq.heappop(heap)
            if parent[a] >= 0 or parent[b] >= 0:
                continue                         # one of them has been merged since
            new = len(parent)
            parent[a] = parent[b] = new
            parent.append(-1)
            height.append(max(c, RISE * max(height[a], height[b])))
            s = area[a] + area[b]
            t = area[a] / s
            lab.append(tuple(x * t + y * (1.0 - t) for x, y in zip(lab[a], lab[b])))
            area.append(s)
            if len(near[a]) < len(near[b]):
                a, b = b, a
            mine, other = near[a], near[b]
            for k, v in other.items():
                old = mine.get(k)
                mine[k] = v if old is None else (old[0] + v[0], old[1] + v[1])
            mine.pop(a, None)
            mine.pop(b, None)
            near[a] = near[b] = None
            near.append(mine)
            for k, v in mine.items():
                nk = near[k]
                nk.pop(a, None)
                nk.pop(b, None)
                nk[new] = v
                heapq.heappush(heap, (cost(new, k, v), k, new))
        self.parent, self.height, self.area = parent, height, area
        # each region's faces as a run of one array: children come before their parent
        count = [1] * n + [0] * (len(parent) - n)
        for i, p in enumerate(parent):
            if p >= 0:
                count[p] += count[i]
        self.count = count
        first, fill = [0] * len(parent), 0
        used = [0] * len(parent)
        for i in range(len(parent) - 1, -1, -1):
            p = parent[i]
            if p < 0:
                first[i], fill = fill, fill + count[i]
            else:
                first[i] = first[p] + used[p]
                used[p] += count[i]
        self.first = first
        self.order = np.empty(n, np.int32)
        self.order[np.array(first[:n], np.int32)] = np.arange(n, dtype=np.int32)

    def region(self, face, size):
        """The largest region holding the face made at a cost of at most `size`."""
        r = face
        while self.parent[r] >= 0 and self.height[self.parent[r]] <= size:
            r = self.parent[r]
        return r

    def faces(self, region):
        return self.order[self.first[region]:self.first[region] + self.count[region]]

    def step(self, face, size, grow):
        """The size at which the face's region is the next one, larger (grow) or smaller, by a visible amount."""
        r = self.region(face, size)
        if grow:
            want = self.area[r] * STEP
            while self.parent[r] >= 0:
                r = self.parent[r]
                size = max(size, self.height[r])
                if self.area[r] >= want:
                    break
            return size * NUDGE
        want = self.area[r] / STEP
        chain = [face]
        while chain[-1] != r:
            chain.append(self.parent[chain[-1]])
        smaller = [i for i in chain if self.area[i] <= want]
        return self.height[smaller[-1]] * NUDGE if smaller else 0.0

    def mirrored(self, face):
        """The face across the object's X = 0 plane, or None when nothing sits there."""
        c = self.centre[face] * (-1.0, 1.0, 1.0)
        d = np.einsum("ij,ij->i", self.centre - c, self.centre - c)
        i = int(d.argmin())
        reach = 0.02 * float(np.ptp(self.centre, axis=0).max())
        return i if d[i] <= reach * reach else None


def tree(obj, colour=1.0, folds=1.0):
    """The object's Tree, kept until its mesh, materials, textures or the weights change."""
    m = fur_select.Mesh(obj)
    sh = Shape(obj)
    images = tuple(sorted((s, img.name) for s, img in colour_images(obj).items()))
    key = (m.np, m.nv, hash(sh.co.tobytes()), hash(m.vi.tobytes()), hash(m.material_index.tobytes()),
           hash(m.uv.tobytes()) if m.uv is not None else 0, images, round(colour, 3), round(folds, 3))
    hit = _trees.get(obj.name_full)
    if hit is None or hit[0] != key:
        hit = (key, Tree(obj, colour, folds, m))
        _trees[obj.name_full] = hit
    return hit[1], m
