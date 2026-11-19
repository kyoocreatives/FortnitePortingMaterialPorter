"""Grass masks in images, for terrains painted in weightmaps: each texel of the weightmaps' size a point on the mesh, so a
mask follows the painted layers at their resolution however coarse the mesh (a one-quad plane has four vertices).

obj["mp_grass_maps"] maps a grass output to its mask image (grass_masks.write fills R, G, B with the mask), shared by
the meshes sharing the weightmaps; obj["mp_grass_paint"] to the user's paint over it, read through the same UV map:
red adds grass, green removes it, black leaves the material's mask (scatter's Paint Image)."""
import bpy
import numpy as np

from . import weightmaps

KEY = "mp_grass_maps"
PAINT = "mp_grass_paint"
CHUNK = 1 << 22         # candidate texels rasterised at once
PART = 1 << 20          # texels evaluated at once


class Texels:
    """The texels of a w x h image that a mesh covers through UV map `uv_name`: `pixel` (flat index, row 0 at the
    bottom as Blender stores it), each texel's triangle `corners` (vertex indices) and barycentric `bary`."""

    def __init__(self, mesh, uv_name, w, h):
        mesh.calc_loop_triangles()
        tris = mesh.loop_triangles
        m = len(tris)
        loops = np.empty(m * 3, np.int32)
        tris.foreach_get("loops", loops)
        verts = np.empty(m * 3, np.int32)
        tris.foreach_get("vertices", verts)
        uv = np.empty(len(mesh.loops) * 2, np.float64)
        mesh.uv_layers[uv_name].data.foreach_get("uv", uv)
        # texel centres at whole numbers
        p = uv.reshape(-1, 2)[loops].reshape(m, 3, 2) * (w, h) - 0.5
        lo = np.maximum(np.ceil(p.min(axis=1)), 0).astype(np.int64)
        hi = np.minimum(np.floor(p.max(axis=1)), (w - 1, h - 1)).astype(np.int64)
        span = np.maximum(hi - lo + 1, 0)
        count = span[:, 0] * span[:, 1]
        out = ([], [], [])
        start = 0
        while start < m:
            end = start + max(1, int(np.searchsorted(np.cumsum(count[start:]), CHUNK)))
            self._raster(p[start:end], lo[start:end], span[start:end], count[start:end], start, out)
            start = end
        if not out[0]:
            out = ([np.empty(0, np.int64)], [np.empty((0, 2), np.int64)], [np.empty((0, 3))])
        tri, xy, bary = (np.concatenate(a) for a in out)
        pixel, first = np.unique(xy[:, 1] * w + xy[:, 0], return_index=True)     # a texel on an edge: its first triangle
        self.w, self.h = w, h
        self.pixel, self.bary = pixel.astype(np.int32), bary[first].astype(np.float32)
        self.corners = verts.reshape(m, 3)[tri[first]]
        self.n = len(self.pixel)

    @property
    def uv(self):
        """Each texel's centre in UV map space (v up)."""
        return np.stack([(self.pixel % self.w + 0.5) / self.w, (self.pixel // self.w + 0.5) / self.h], axis=1)

    def parts(self):
        """The texels in runs of PART (views, evaluated one after another)."""
        for start in range(0, self.n, PART):
            part = object.__new__(Texels)
            part.w, part.h = self.w, self.h
            part.pixel, part.bary = self.pixel[start:start + PART], self.bary[start:start + PART]
            part.corners, part.n = self.corners[start:start + PART], len(self.pixel[start:start + PART])
            yield part

    @staticmethod
    def _raster(p, lo, span, count, offset, out):
        total = int(count.sum())
        if not total:
            return
        tri = np.repeat(np.arange(len(p)), count)
        k = np.arange(total) - np.repeat(np.cumsum(count) - count, count)
        sx = span[tri, 0]
        xy = lo[tri] + np.stack([k % np.maximum(sx, 1), k // np.maximum(sx, 1)], axis=1)
        a, b, c = p[tri, 0], p[tri, 1], p[tri, 2]
        v0, v1, v2 = b - a, c - a, xy - a
        d = v0[:, 0] * v1[:, 1] - v1[:, 0] * v0[:, 1]
        ok = np.abs(d) > 1e-12
        d = np.where(ok, d, 1.0)
        l1 = (v2[:, 0] * v1[:, 1] - v1[:, 0] * v2[:, 1]) / d
        l2 = (v0[:, 0] * v2[:, 1] - v2[:, 0] * v0[:, 1]) / d
        l0 = 1.0 - l1 - l2
        eps = -1e-6
        inside = ok & (l0 >= eps) & (l1 >= eps) & (l2 >= eps)
        out[0].append(tri[inside] + offset)
        out[1].append(xy[inside])
        out[2].append(np.stack([l0, l1, l2], axis=1)[inside])

    def at(self, per_vertex):
        """A per-vertex array (n_vertices, ...) at the texels."""
        v = np.asarray(per_vertex)
        b = self.bary.reshape((-1, 3) + (1,) * (v.ndim - 1))
        return (v[self.corners] * b).sum(axis=1)


def texels(obj):
    """Texels over obj's weightmaps' size, None for a terrain not painted in images."""
    maps = weightmaps.images(obj)
    if not maps or weightmaps.UV not in obj.data.uv_layers or not obj.data.polygons:
        return None
    w, h = next(iter(maps.values())).size
    return Texels(obj.data, weightmaps.UV, w, h)


def images(obj, key=KEY):
    """{grass output: image} of obj (key: KEY the masks, PAINT the user's paint)."""
    return {name: bpy.data.images.get(image) for name, image in dict(obj.get(key) or {}).items()
            if bpy.data.images.get(image) is not None}


def _image(obj, name, key, label):
    """obj's image `name` under `key`, made black (alpha 1) at the weightmaps' size and shared by the meshes sharing
    them; None without weightmaps."""
    found = images(obj, key).get(name)
    if found is not None:
        return found
    maps = weightmaps.images(obj)
    if not maps:
        return None
    w, h = next(iter(maps.values())).size
    group = obj.get(weightmaps.SET) or obj.name
    members = [o for o in bpy.data.objects if o.type == 'MESH' and o.get(weightmaps.SET) == group] or [obj]
    image = next((i for i in (images(o, key).get(name) for o in members) if i is not None), None)
    if image is None:
        image = bpy.data.images.new("%s %s %s" % (group, label, name), w, h, alpha=False, float_buffer=False)
        image.colorspace_settings.name = 'Non-Color'
        black = np.zeros((w * h, 4), np.float32)
        black[:, 3] = 1.0
        weightmaps._store(image, black)
    for o in members:
        o[key] = dict(dict(o.get(key) or {}), **{name: image.name})
    return image


def mask_image(obj, name):
    return _image(obj, name, KEY, "Grass")


def paint_image(obj, name):
    return _image(obj, name, PAINT, "Grass Paint")


def store(obj, found, values):
    """Mask values at the texels obj covers (found: Texels) into each output's image; other meshes' texels kept."""
    for name, v in values.items():
        image = mask_image(obj, name)
        px = weightmaps._pixels(image)
        px[found.pixel, :3] = np.clip(v, 0.0, 1.0)[:, None]
        weightmaps._store(image, px)


def fill_paint(obj, name, rgb=(0.0, 0.0, 0.0)):
    """The user's paint over this mask everywhere (black: none, the material's mask alone)."""
    image = images(obj, PAINT).get(name)
    if image is None:
        return
    px = weightmaps._pixels(image)
    px[:, :3] = rgb
    weightmaps._store(image, px)
