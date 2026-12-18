"""A master's compiled base pass (pixel + vertex shader disassembly, the fork's shader hints) -> its surface as
expressions: base colour, metallic, specular, roughness, world normal, emissive, opacity, AO. See dxil_eval."""
import re

from .dxil_eval import E, NEAR_PLANE, Shader, Unsupported, material_buffer


class TInt(int):
    """A vertex fetch index that went through min(K, NumTexCoords - 1): it reads mesh UV K."""
    uv = None


def _vertex_rows(vs_text, mb, collections, notes, material_size=None, scene_buffers=None, custom_count=None, lenient=False):
    """MATERIAL_TEXCOORD rows the vertex shader writes: {(row, col): value} over leaves uv / lpos / vcol."""
    def vin(sem, row, col):
        if sem == "BUFFER":         # (buffer slot, index)
            n, idx = row, col
            if isinstance(idx, TInt) and idx.uv is not None:
                return tuple(sh.leaf(("uv", idx.uv, c), 0.0) for c in range(2)) + (0.0, 0.0, 1)
            return (0.0, 0.0, 0.0, 0.0, 1)
        if sem == "ATTRIBUTE" and False:
            pass
        if sem.startswith("ATTRIBUTE"):
            return sh.leaf(("lpos", col), 0.0) if sem == "ATTRIBUTE" and col < 3 and not seen.get("attr0done") else (1.0 if col == 3 else 0.0)
        return 0
    seen = {}
    sh = Shader(vs_text, vin, mb, collections, stage="vs", notes=notes, material_size=material_size,
                scene_buffers=scene_buffers, custom_count=custom_count, lenient=lenient)
    # the vertex position is ATTRIBUTE0; other attributes (packed tangents when not fetched) are left at 0
    first = min((i for i, n in sh.sig_in.items() if n == "ATTRIBUTE"), default=None)

    def vin2(sem, row, col, _sid=[None]):
        return vin(sem, row, col)
    orig_call = sh.call

    def call(dest, rhs, cmt):
        m = re.match(r"call \S+ @dx\.op\.loadInput\.\w+\(i32 4, i32 (\d+), ", rhs)
        if m and sh.sig_in.get(int(m.group(1))) == "ATTRIBUTE" and int(m.group(1)) != first:
            sh.put(dest, 0.0 if ".f32" in rhs else 0)
            return
        m = re.match(r"call \S+ @dx\.op\.binary\.i32\(i32 (\d+), i32 ([^,]+), i32 ([^)]+)\)", rhs)
        if m and "UMin" in cmt:
            x, y = sh.as_uint(sh.val(m.group(2)), "umin"), sh.as_uint(sh.val(m.group(3)), "umin")
            r = TInt(min(x, y))
            if max(x, y) == 0xFFFFFFFF and min(x, y) < 8:
                r.uv = min(x, y)
            sh.put(dest, r)
            return
        return orig_call(dest, rhs, cmt)
    sh.call = call
    orig_step = sh.step

    def step(dest, rhs, cmt):
        m = re.match(r"(add|mul|shl|or|and)(?: \w+)* i32 ([^,]+), (.+)", rhs)
        if m:
            x, y = sh.val(m.group(2)), sh.val(m.group(3))
            tag = next((v.uv for v in (x, y) if isinstance(v, TInt) and v.uv is not None), None)
            orig_step(dest, rhs, cmt)
            if tag is not None:
                r = TInt(sh.vals["%" + dest])
                r.uv = tag
                sh.vals["%" + dest] = r
            return
        return orig_step(dest, rhs, cmt)
    sh.step = step
    sh.run()
    tc = next((i for i, n in sh.sig_out.items() if n == "MATERIAL_TEXCOORD"), None)
    return {(r, c): v for (sid, r, c), v in sh.outputs.items() if sid == tc}


OUTPUTS = ("base", "metallic", "specular", "roughness", "normal", "emissive", "opacity", "ao", "discard")


def surface(ps_text, vs_text, hints, scalars, vectors, collections=(), shading_model=None, scene_buffers=(None, None)):
    """The surface (see _surface). A shader reading per-instance custom data reads it on an instance that has it and
    the material's defaults elsewhere: both, picked by the instance's count of floats (leaf piccount)."""
    args = (ps_text, vs_text, hints, scalars, vectors, collections, shading_model, scene_buffers)
    try:
        res = _surface(*args)
    except Unsupported as e:
        if "integer use" not in str(e):
            raise
        args = args + (None, False, True)     # custom_count, depth, lenient
        res = _surface(*args)
    if not _reads(res, "pic"):
        return res
    plain = _surface(*args[:8], custom_count=0, lenient=len(args) > 8)
    g = res["graph"]
    has = g.mk("gt", g.mk("leaf", ("piccount",), fake=16.0), 0.5)

    def pick(a, b):
        if isinstance(a, list):
            return [pick(x, y) for x, y in zip(a, b)]
        if not isinstance(a, E) and not isinstance(b, E) and a == b:
            return a
        return g.mk("sel", has, a, b)
    for k in OUTPUTS:
        if k in res and k in plain:
            res[k] = pick(res[k], plain[k])
    res["notes"] = sorted(set(res["notes"]) | set(plain["notes"]))
    return res


def opacity_mask(ps_text, vs_text, hints, scalars, vectors, collections=(), scene_buffers=(None, None)):
    """A masked material's clip condition (E or bool) from its depth pass, where the base pass doesn't clip."""
    args = (ps_text, vs_text, hints, scalars, vectors, collections, None, scene_buffers)
    res = _surface(*args, depth=True)
    if not _reads(res, "pic"):
        return res["discard"], res["notes"]
    plain = _surface(*args, custom_count=0, depth=True)
    g = res["graph"]
    has = g.mk("gt", g.mk("leaf", ("piccount",), fake=16.0), 0.5)
    return g.mk("sel", has, res["discard"], plain["discard"]), res["notes"]


def _reads(res, kind):
    seen, todo = set(), [v for k in OUTPUTS for v in (res.get(k) if isinstance(res.get(k), list) else [res.get(k)])]
    while todo:
        e = todo.pop()
        if not isinstance(e, E) or id(e) in seen:
            continue
        seen.add(id(e))
        if e.op == "leaf" and e.a[0][0] == kind:
            return True
        todo.extend(e.a)
    return False


def _surface(ps_text, vs_text, hints, scalars, vectors, collections=(), shading_model=None, scene_buffers=(None, None),
             custom_count=None, depth=False, lenient=False):
    """scene_buffers: (pixel, vertex) GPUScene registers from the resource tables (binds.scene_buffers).
    {"base": [3], "metallic", "specular", "roughness", "normal": [3] (world, UE), "emissive": [3], "opacity",
    "ao", "unlit": bool, "forward": bool, "discard", "samples": [(slot, dim)], "notes": [...], "graph"}."""
    notes = []
    mb = material_buffer(hints, scalars, vectors)
    rows = None
    from .dxil_eval import parse
    ps_sizes = parse(ps_text)[3]
    if vs_text:
        try:
            rows = _vertex_rows(vs_text, mb, collections, notes, ps_sizes.get(max(ps_sizes)) if ps_sizes else -1,
                                scene_buffers[1], custom_count, lenient)
        except Unsupported as e:
            notes.append("vertex shader: %s (texcoords read as mesh UVs)" % e)

    def pin(sem, row, col):
        sh = ps
        if sem == "SV_Position" and depth:
            # the depth pass: SVPositionToTranslatedWorld is the identity, so xyz is the position from the camera
            # (a fade near the camera measures it) and w its distance, the view depth
            d = [sh.op("sub", sh.leaf(("wp", c), 0.0), sh.leaf(("cam", c), 0.0)) for c in range(3)]
            if col < 3:
                return d[col]
            return sh.op("max", sh.op("sqrt", sh.op("add", sh.op("add", sh.op("mul", d[0], d[0]), sh.op("mul", d[1], d[1])),
                                                    sh.op("mul", d[2], d[2]))), NEAR_PLANE)
        if sem in ("TEXCOORD9", "SV_Position"):
            return sh.leaf(("wp", col), 0.0) if col < 3 else 1.0
        if sem == "TEXCOORD10_centroid":
            return sh.leaf(("tangent", col), 1.0 if col == 0 else 0.0) if col < 3 else 0.0
        if sem == "TEXCOORD11_centroid":
            return sh.leaf(("normal", col), 1.0 if col == 2 else 0.0) if col < 3 else 1.0
        if sem == "COLOR":
            return sh.leaf(("vcol", col), 1.0)
        if sem == "COLOR1":
            # the local vertex factory's PerInstanceParams: no fade-out, visible, no LOD transition dither
            return (1.0, 1.0, 0.0, 0.0)[col]
        if sem == "MATERIAL_TEXCOORD":
            if rows is not None and (row, col) in rows:
                return _port(sh, rows[(row, col)])
            return sh.leaf(("uv", row * 2 + col // 2, col % 2), 0.0)
        if sem == "INSTANCE_ID":
            return 0
        if sem == "SV_IsFrontFace":
            return 1
        if depth and sem in ("TEXCOORD6", "TEXCOORD7"):
            # the depth pass's PixelPosition and PixelPositionExcludingWPO (translated world: from the camera)
            return sh.op("sub", sh.leaf(("wp", col), 0.0), sh.leaf(("cam", col), 0.0)) if col < 3 else 1.0
        if sem == "TEXCOORD7":
            return 1.0 if col == 3 else 0.0
        if sem == "VELOCITY_PREV_POS":
            return sh.leaf(("wp", col), 0.0) if col < 3 else 1.0
        if sem == "SV_PrimitiveID":
            return 0
        raise Unsupported("pixel shader input " + sem)
    ps = Shader(ps_text, pin, mb, collections, stage="ps", notes=notes, scene_buffers=scene_buffers[0],
                custom_count=custom_count, lenient=lenient)
    ps.camera_relative = depth
    ps.run()
    targets = sorted({sid for sid, n in ps.sig_out.items() if n == "SV_Target"})
    out = {(sid, c): v for (sid, r, c), v in ps.outputs.items()}

    def o(t, c, default=0.0):
        if t >= len(targets):
            return default
        return out.get((targets[t], c), default)
    forward = len(targets) < 4
    res = {"forward": forward, "notes": sorted(set(notes)), "samples": sorted(set(ps.samples)), "graph": ps.g,
           "discard": ps.discard}
    if forward:
        res.update(emissive=[o(0, c) for c in range(3)], opacity=o(0, 3, 1.0), unlit=True)
        return res
    res.update(emissive=[o(0, c) for c in range(3)],
               normal=[ps.op("sub", ps.op("mul", o(1, c, 0.5), 2.0), 1.0) for c in range(3)],
               metallic=o(2, 0), specular=o(2, 1, 0.5), roughness=o(2, 2, 0.5),
               base=[o(3, c) for c in range(3)], ao=o(3, 3, 1.0),
               unlit=(shading_model or "").endswith("MSM_Unlit"))
    return res


def _port(sh, v):
    """A vertex-stage value into the pixel graph (both graphs share leaf names: rebuild it there)."""
    if not isinstance(v, E):
        return v
    memo = {}

    def go(x):
        if not isinstance(x, E):
            return x
        if id(x) in memo:
            return memo[id(x)]
        if x.op == "leaf":
            r = sh.leaf(x.a[0], x.fake)
        else:
            args = [go(a) if isinstance(a, E) else a for a in x.a]
            r = sh.g.mk(x.op, *args, fake=x.fake) if x.op not in FOLDABLE else sh.op(x.op, *args)
        memo[id(x)] = r
        return r
    return go(v)


from .dxil_eval import FOLD as FOLDABLE  # noqa: E402
