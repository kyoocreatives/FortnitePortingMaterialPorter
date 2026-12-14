"""FP's Quads option without changing the shading. Joining triangle pairs moves the custom normals (Blender
keeps them relative to each corner's fan, and the removed diagonal changes the fan) and Blender splits every
quad along corners 0-2, which is the game's diagonal for only some of them. So the normals are put back and
each quad starts at a corner that makes 0-2 its original diagonal."""
from math import radians

import bmesh
import numpy as np

# attribute type -> (foreach property, numpy type, values per corner)
_LAYOUT = {
    "FLOAT": ("value", np.float32, 1), "INT": ("value", np.int32, 1), "INT8": ("value", np.int32, 1),
    "BOOLEAN": ("value", bool, 1), "FLOAT2": ("vector", np.float32, 2), "FLOAT_VECTOR": ("vector", np.float32, 3),
    "FLOAT_COLOR": ("color", np.float32, 4), "BYTE_COLOR": ("color_srgb", np.float32, 4),
    "INT16_2D": ("value", np.int32, 2), "INT32_2D": ("value", np.int32, 2), "QUATERNION": ("value", np.float32, 4),
}


def _edge_keys(a, b, n):
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    return lo.astype(np.int64) * n + hi


def join_quads(me):
    nv, nl = len(me.vertices), len(me.loops)
    if nl == 0:
        return
    lv = np.empty(nl, np.int32)
    me.loops.foreach_get("vertex_index", lv)
    # imported normals are per vertex (normals_split_custom_set_from_vertices)
    normals = None
    if me.has_custom_normals:
        cn = np.empty(nl * 3, np.float32)
        me.corner_normals.foreach_get("vector", cn)
        normals = np.zeros((nv, 3), np.float32)
        normals[lv] = cn.reshape(-1, 3)
    tris = lv.reshape(-1, 3) if nl == len(me.polygons) * 3 else None
    original = None if tris is None else np.unique(np.concatenate(
        [_edge_keys(tris[:, i], tris[:, (i + 1) % 3], nv) for i in range(3)]))

    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.join_triangles(bm, faces=bm.faces[:], cmp_uvs=True,
                             angle_face_threshold=radians(40), angle_shape_threshold=radians(40))
    bm.to_mesh(me)
    bm.free()

    if original is not None:
        _keep_diagonals(me, nv, original)
    if normals is not None:
        me.normals_split_custom_set_from_vertices(normals)
    me.update()


def _keep_diagonals(me, nv, original):
    nl, nf = len(me.loops), len(me.polygons)
    start = np.empty(nf, np.int32)
    size = np.empty(nf, np.int32)
    me.polygons.foreach_get("loop_start", start)
    me.polygons.foreach_get("loop_total", size)
    lv = np.empty(nl, np.int32)
    me.loops.foreach_get("vertex_index", lv)
    corners = start[size == 4][:, None] + np.arange(4)
    v = lv[corners]
    wrong = ~np.isin(_edge_keys(v[:, 0], v[:, 2], nv), original)
    if not wrong.any():
        return
    attrs = [a for a in me.attributes if a.domain == "CORNER" and a.name != "custom_normal" and not a.name.startswith(".corner_")]
    if any(a.data_type not in _LAYOUT for a in attrs):
        return
    # corner i of a turned quad takes what corner i + 1 had
    order = np.arange(nl)
    order[corners[wrong]] = corners[wrong][:, [1, 2, 3, 0]]
    for prop in ("vertex_index", "edge_index"):
        data = np.empty(nl, np.int32)
        me.loops.foreach_get(prop, data)
        me.loops.foreach_set(prop, data[order])
    for a in attrs:
        prop, kind, width = _LAYOUT[a.data_type]
        data = np.empty(nl * width, kind)
        a.data.foreach_get(prop, data)
        a.data.foreach_set(prop, data.reshape(nl, width)[order].ravel())
