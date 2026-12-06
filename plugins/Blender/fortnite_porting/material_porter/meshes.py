"""Mesh data helpers shared by the imports."""
import bpy
import numpy as np


def _srgb_lossy():
    """Per byte: whether a byte colour attribute (sRGB bytes) gives back another byte than was set as linear."""
    v = np.arange(256) / 255.0
    enc = np.round(np.where(v <= 0.0031308, v * 12.92, 1.055 * v ** (1 / 2.4) - 0.055) * 255) / 255.0
    dec = np.where(enc <= 0.04045, enc / 12.92, ((enc + 0.055) / 1.055) ** 2.4)
    return np.round(dec * 255) != np.arange(256)


SRGB_LOSSY = _srgb_lossy()


def import_exact_colors(options, path):
    """UEFormat's import with COL0 as UE's shaders read it, the byte / 255. UEFormat's byte colour attribute keeps sRGB
    bytes, which miss a third of the values above 75 by one: LEGO's colour index then reads its palette neighbour.
    Such a COL0 becomes a float colour."""
    from ..ueformat.importer.import_context import UEFormatImport
    obj, dto = UEFormatImport(options).import_file_with_dto(path)
    lods = getattr(dto, "lods", None)
    if obj is None or not lods:
        return obj
    colors = next((c for c in lods[min(options.target_lod, len(lods) - 1)].colors if c.name == "COL0"), None)
    mesh = obj if obj.type == 'MESH' else next((c for c in obj.children if c.type == 'MESH'), None)
    if colors is None or mesh is None or not SRGB_LOSSY[np.round(colors.data * 255).astype(np.uint8)].any():
        return obj
    me = mesh.data
    corner_vert = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", corner_vert)
    active = me.color_attributes.active_color_name == "COL0"
    old = me.color_attributes.get("COL0")
    if old is not None:
        me.color_attributes.remove(old)
    a = me.color_attributes.new("COL0", 'FLOAT_COLOR', 'CORNER')
    a.data.foreach_set("color", colors.data[corner_vert].ravel())
    if active:
        me.color_attributes.active_color = a
    return obj


def white_colors(me):
    """Give a mesh with no vertex colours a white COL0. UE reads such meshes as white, Blender's Color Attribute node as black."""
    if me.color_attributes.get("COL0") is not None:
        return
    a = me.color_attributes.new("COL0", 'BYTE_COLOR', 'CORNER')
    a.data.foreach_set("color", [1.0] * (4 * len(me.loops)))


def override_colors(me, colors):
    """A component's OverrideVertexColors (per-vertex RGBA bytes) as COL0: UE draws them instead of the mesh's
    own, and the exact materials and the UE bridge read COL0."""
    if not colors or not len(me.loops):
        return
    rgba = np.array(colors, dtype=np.float32) / 255.0
    corner_vert = np.empty(len(me.loops), dtype=np.int32)
    me.loops.foreach_get("vertex_index", corner_vert)
    old = me.color_attributes.get("COL0")
    base = np.ones((len(me.loops), 4), dtype=np.float32)
    if old is not None and old.domain == 'CORNER':
        old.data.foreach_get("color", base.ravel())
    elif old is not None and old.domain == 'POINT':
        per_vert = np.empty((len(me.vertices), 4), dtype=np.float32)
        old.data.foreach_get("color", per_vert.ravel())
        base = per_vert[corner_vert]
    inside = corner_vert < len(rgba)
    base[inside] = rgba[corner_vert[inside]]
    if old is not None:
        me.color_attributes.remove(old)
    a = me.color_attributes.new("COL0", 'FLOAT_COLOR', 'CORNER')
    a.data.foreach_set("color", base.ravel())
    me.color_attributes.active_color = a


def spline_bend(me, sp, scale=0.01):
    """Copy of a mesh bent like USplineMeshComponent::CalcSliceTransform.

    The forward-axis position is the Hermite parameter; the other two coordinates follow the frame there
    (up x direction, rolled, scaled, offset). Works in UE component space (cm, Y mirrored back);
    `scale` is metres per cm."""
    import numpy as np
    out = me.copy()
    n = len(out.vertices)
    if n == 0:
        return out
    co = np.empty(n * 3, dtype=np.float32)
    out.vertices.foreach_get("co", co)
    flip = np.array([1.0, -1.0, 1.0]) / scale
    ue = co.reshape(n, 3).astype(np.float64) * flip
    ax = int(sp.get("axis", 0))
    lo, hi = float(sp.get("min", 0.0)), float(sp.get("max", 0.0))
    if lo == hi:
        lo, hi = float(ue[:, ax].min()), float(ue[:, ax].max())
    t = (ue[:, ax] - lo) / max(hi - lo, 1e-6)
    p0, t0, p1, t1 = (np.array(sp[k], dtype=np.float64) for k in ("p0", "t0", "p1", "t1"))
    tt, ttt = t * t, t * t * t
    pos = ((2 * ttt - 3 * tt + 1)[:, None] * p0 + (ttt - 2 * tt + t)[:, None] * t0
           + (-2 * ttt + 3 * tt)[:, None] * p1 + (ttt - tt)[:, None] * t1)
    c3 = 6 * p0 + 3 * t0 + 3 * t1 - 6 * p1
    d3 = -6 * p0 - 4 * t0 - 2 * t1 + 6 * p1
    fwd = tt[:, None] * c3 + t[:, None] * d3 + t0

    def unit(v):
        return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
    fwd = unit(fwd)
    up = np.array(sp.get("up", (0, 0, 1)), dtype=np.float64)
    bx = unit(np.cross(np.broadcast_to(up, fwd.shape), fwd))
    by = unit(np.cross(fwd, bx))
    h = t * t * (3 - 2 * t) if sp.get("smooth") else t
    o0, o1 = np.array(sp.get("o0", (0, 0)), dtype=np.float64), np.array(sp.get("o1", (0, 0)), dtype=np.float64)
    off = o0 + (o1 - o0) * h[:, None]
    pos = pos + off[:, :1] * bx + off[:, 1:] * by
    roll = float(sp.get("r0", 0.0)) + (float(sp.get("r1", 0.0)) - float(sp.get("r0", 0.0))) * h
    ca, sa = np.cos(roll)[:, None], np.sin(roll)[:, None]
    xv = ca * bx - sa * by
    yv = ca * by + sa * bx
    s0, s1 = np.array(sp.get("s0", (1, 1)), dtype=np.float64), np.array(sp.get("s1", (1, 1)), dtype=np.float64)
    sc = s0 + (s1 - s0) * h[:, None]
    # slice axes depend on the forward axis
    if ax == 0:
        a, b, ua, ub = ue[:, 1] * sc[:, 0], ue[:, 2] * sc[:, 1], xv, yv
    elif ax == 1:
        a, b, ua, ub = ue[:, 0] * sc[:, 1], ue[:, 2] * sc[:, 0], yv, xv
    else:
        a, b, ua, ub = ue[:, 0] * sc[:, 0], ue[:, 1] * sc[:, 1], xv, yv
    new = pos + a[:, None] * ua + b[:, None] * ub
    out.vertices.foreach_set("co", (new / flip).astype(np.float32).ravel())
    # custom normals follow the frame (inverse scale on the side axes)
    try:
        nl = len(out.loops)
        cn = np.empty(nl * 3, dtype=np.float32)
        me.corner_normals.foreach_get("vector", cn)
        cn = cn.reshape(nl, 3).astype(np.float64) * np.array([1.0, -1.0, 1.0])
        vi = np.empty(nl, dtype=np.int32)
        out.loops.foreach_get("vertex_index", vi)
        sx, sy = np.maximum(np.abs(sc[vi]), 1e-6).T
        if ax == 0:
            nn = cn[:, :1] * fwd[vi] + (cn[:, 1] / sx)[:, None] * xv[vi] + (cn[:, 2] / sy)[:, None] * yv[vi]
        elif ax == 1:
            nn = cn[:, 1:2] * fwd[vi] + (cn[:, 0] / sy)[:, None] * yv[vi] + (cn[:, 2] / sx)[:, None] * xv[vi]
        else:
            nn = cn[:, 2:3] * fwd[vi] + (cn[:, 0] / sx)[:, None] * xv[vi] + (cn[:, 1] / sy)[:, None] * yv[vi]
        nn = unit(nn) * np.array([1.0, -1.0, 1.0])
        out.normals_split_custom_set([tuple(v) for v in nn])
    except Exception:
        pass        # fall back to smooth shading
    out.update()
    return out
