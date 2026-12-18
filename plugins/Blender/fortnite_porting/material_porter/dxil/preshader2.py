"""Fortnite 44.00 Preshader2 bytecode (UE 5.8's Preshader2.cpp, float type only): decode, evaluate, or emit HLSL.

The program fills the material uniform buffer (in floats) from the parameters the shader map's evaluations write.
Fortnite's opcode order differs from UE 5.8's: the commutative binary ops come first, and the four others carry two
extra "ConstSwap" variants (constant on the left). Order read from the UEFN editor dll's opcode name table.
"""
import math, struct

UNARY = ["Abs", "Cast", "Negate", "Saturate", "Sign",
         "ACos", "ASin", "ATan", "Ceil", "Cos", "Exponential", "Exponential2", "Floor", "Frac", "Fractional",
         "Logarithm", "Logarithm10", "Logarithm2", "Normalize", "Reciprocal", "Round", "Sin", "Sqrt", "Tan", "Truncate"]
BINARY = ["Add", "Max", "Min", "Multiply", "Divide", "Fmod", "Subtract", "ATan2"]
SWAPPED = {"Divide", "Fmod", "Subtract", "ATan2"}

OPS = ["Invalid"]
for _n in UNARY:
    OPS += [_n, _n + "_InPlace", _n + "_Reuse"]
    if _n == "Cast":
        OPS += ["Cast_ReuseDouble", "Cast_ReuseInteger", "Cast_ReuseLWC"]
OPS += ["Length"]
for _n in BINARY:
    OPS += [_n, _n + "_InPlace", _n + "_Reuse", _n + "_Const", _n + "_ConstInPlace", _n + "_ConstReuse", _n + "_ConstReuseScalar"]
    if _n in SWAPPED:
        OPS += [_n + "_ConstSwapReuse", _n + "_ConstSwapReuseScalar"]
OPS += ["Cross", "Dot", "Move", "MoveForFixup", "Constant", "RuntimeVirtualTextureUniform", "TexelSize", "TextureSize",
        "ExternalTextureCoordinateScaleRotation", "ExternalTextureCoordinateOffset", "SparseVolumeTextureUniform"]


def _off(d, p):
    return d[p] | (d[p + 1] << 8)


def _f32(d, p):
    return struct.unpack_from("<f", d, p)[0]


def decode(data):
    """Bytecode -> list of ops, each a dict: kind (unary, binary, length, dot, cross, move, constant), name, res, dim,
    a / b offsets, ainc / binc (0: scalar broadcast), consts (inline constant operand), swap (constant on the left)."""
    ops, p, dim, res = [], 0, 0, 0
    while p < len(data):
        code = data[p]
        if code >= len(OPS):
            raise ValueError("preshader opcode %d at %d" % (code, p))
        op = OPS[code]
        p += 1
        a, src = res, p
        base = op.split("_")[0]
        variant = op[len(base):]
        if op.startswith("Cast_Reuse"):
            ops.append(dict(kind="unary", name="Cast", res=res, a=a, dim=dim))
        elif base in UNARY and op not in ("Length",):
            if variant in ("", "_InPlace"):
                if variant == "":
                    p += 2
                res, a, dim = _off(data, src), _off(data, p), data[p + 2] & 7
                p += 3
            ops.append(dict(kind="unary", name=base, res=res, a=a, dim=dim))
        elif op == "Length":
            res, a, dim = _off(data, p), _off(data, p + 2), data[p + 4] & 7
            p += 5
            ops.append(dict(kind="length", name=op, res=res, a=a, dim=dim))
            dim = 1
        elif base in BINARY:
            if variant in ("", "_InPlace", "_Reuse"):
                if variant == "_Reuse":
                    b, ainc = _off(data, p), 1
                    p += 2
                else:
                    if variant == "":
                        p += 2
                    res, a, b, d = _off(data, src), _off(data, p), _off(data, p + 2), data[p + 4]
                    ainc, dim = (d >> 5) & 1, d & 7
                    p += 5
                ops.append(dict(kind="binary", name=base, res=res, a=a, b=b & 0x7fff, ainc=ainc, binc=(b >> 15) & 1, dim=dim))
            else:
                if variant in ("_ConstReuse", "_ConstSwapReuse"):
                    ainc, binc = 1, 1
                elif variant in ("_ConstReuseScalar", "_ConstSwapReuseScalar"):
                    ainc, binc = 1, 0
                else:
                    if variant == "_Const":
                        p += 2
                    res, a, d = _off(data, src), _off(data, p), data[p + 2]
                    ainc, binc, dim = (d >> 5) & 1, (d >> 4) & 1, d & 7
                    p += 3
                n = dim if binc else 1
                consts = [_f32(data, p + 4 * i) for i in range(n)]
                p += 4 * n
                ops.append(dict(kind="binary", name=base, res=res, a=a, consts=consts, ainc=ainc, binc=binc, dim=dim, swap="Swap" in variant))
        elif op in ("Cross", "Dot"):
            res, a, b, d = _off(data, p), _off(data, p + 2), _off(data, p + 4), data[p + 6]
            p += 7
            ops.append(dict(kind=op.lower(), name=op, res=res, a=a, b=b, ainc=(d >> 5) & 1, binc=(d >> 4) & 1, dim=d & 7))
            dim = 1 if op == "Dot" else 3
        elif op == "Move":
            cd, res = data[p], _off(data, p + 1)
            p += 3
            sizes = [(cd >> 2) & 3, (cd >> 4) & 3, (res >> 15) & 1, 0]
            res &= 0x7fff
            srcs = []
            for i in range((cd & 3) + 1):
                s = _off(data, p)
                p += 2
                srcs += [s + k for k in range(sizes[i] + 1)]
            dim = len(srcs)
            ops.append(dict(kind="move", name=op, res=res, srcs=srcs, dim=dim))
        elif op == "Constant":
            res, dim = _off(data, p), data[p + 2] & 7
            p += 3
            vals = [_f32(data, p + 4 * i) for i in range(dim)]
            p += 4 * dim
            ops.append(dict(kind="constant", name=op, res=res, consts=vals, dim=dim))
        elif op in ("TextureSize", "TexelSize", "RuntimeVirtualTextureUniform"):
            # a texture's size (its texel size, a virtual texture's uniforms) read from the texture at run time:
            # parameter info (name, index, association), texture index (and a vector index): a typical 1024
            res, d = _off(data, p), data[p + 2]
            dim = d & 7
            p += 3 + 2 + 4 + 1 + 4 + (4 if op == "RuntimeVirtualTextureUniform" else 0)
            value = {"TextureSize": 1024.0, "TexelSize": 1.0 / 1024.0}.get(op, 0.0)
            ops.append(dict(kind="constant", name=op, res=res, consts=[value] * dim, dim=dim))
        else:
            raise ValueError("preshader op %s not supported" % op)
    return ops


def _sign(x):
    return float((x > 0) - (x < 0))


UFUN = {
    "Abs": abs, "Cast": lambda x: x, "Negate": lambda x: -x, "Saturate": lambda x: min(max(x, 0.0), 1.0), "Sign": _sign,
    "ACos": lambda x: math.acos(max(-1.0, min(1.0, x))), "ASin": lambda x: math.asin(max(-1.0, min(1.0, x))), "ATan": math.atan,
    "Ceil": math.ceil, "Cos": math.cos, "Exponential": math.exp, "Exponential2": lambda x: 2.0 ** x, "Floor": math.floor,
    "Frac": lambda x: x - math.floor(x), "Fractional": lambda x: x - math.trunc(x),
    "Logarithm": lambda x: math.log(x) if x > 0 else float("-inf"), "Logarithm10": lambda x: math.log10(x) if x > 0 else float("-inf"),
    "Logarithm2": lambda x: math.log2(x) if x > 0 else float("-inf"), "Reciprocal": lambda x: 1.0 / x if x else float("inf"),
    "Round": round, "Sin": math.sin, "Sqrt": lambda x: math.sqrt(x) if x >= 0 else float("nan"), "Tan": math.tan,
    "Truncate": lambda x: float(math.trunc(x)),
}
BFUN = {
    "Add": lambda a, b: a + b, "Max": max, "Min": min, "Multiply": lambda a, b: a * b,
    "Divide": lambda a, b: a / b if b else (float("inf") if a else 0.0), "Fmod": lambda a, b: math.fmod(a, b) if b else 0.0,
    "Subtract": lambda a, b: a - b, "ATan2": math.atan2,
}


def span(ops, size):
    """Floats the buffer plus the program's temporaries need."""
    top = size
    for o in ops:
        top = max(top, o["res"] + max(o["dim"], 3), o.get("a", 0) + 4, o.get("b", 0) + 4, max(o.get("srcs", [0])) + 1)
    return top


def evaluate(ops, buf):
    for o in ops:
        k, r, n = o["kind"], o["res"], o["dim"]
        if k == "unary":
            if o["name"] == "Normalize":
                v = buf[o["a"]:o["a"] + n]
                l = math.sqrt(sum(x * x for x in v)) or 1.0
                buf[r:r + n] = [x / l for x in v]
            else:
                buf[r:r + n] = [UFUN[o["name"]](buf[o["a"] + i]) for i in range(n)]
        elif k == "length":
            buf[r] = math.sqrt(sum(buf[o["a"] + i] ** 2 for i in range(n)))
        elif k == "binary":
            f = BFUN[o["name"]]
            A = [buf[o["a"] + o["ainc"] * i] for i in range(n)]
            B = [o["consts"][o["binc"] * i] for i in range(n)] if "consts" in o else [buf[o["b"] + o["binc"] * i] for i in range(n)]
            buf[r:r + n] = [f(b, a) if o.get("swap") else f(a, b) for a, b in zip(A, B)]
        elif k in ("dot", "cross"):
            A = [buf[o["a"] + o["ainc"] * i] for i in range(n)]
            B = [buf[o["b"] + o["binc"] * i] for i in range(n)]
            if k == "dot":
                buf[r] = sum(x * y for x, y in zip(A, B))
            else:
                buf[r:r + 3] = [A[1] * B[2] - A[2] * B[1], A[2] * B[0] - A[0] * B[2], A[0] * B[1] - A[1] * B[0]]
        elif k == "move":
            buf[r:r + n] = [buf[s] for s in o["srcs"]]
        elif k == "constant":
            buf[r:r + n] = o["consts"]
    return buf


HFUN = {"Abs": "abs", "Cast": "", "Negate": "-", "Saturate": "saturate", "Sign": "sign", "ACos": "acos", "ASin": "asin",
        "ATan": "atan", "Ceil": "ceil", "Cos": "cos", "Exponential": "exp", "Exponential2": "exp2", "Floor": "floor",
        "Frac": "frac", "Fractional": "DXFRACTIONAL", "Logarithm": "log", "Logarithm10": "log10", "Logarithm2": "log2",
        "Reciprocal": "DXRCP", "Round": "round", "Sin": "sin", "Sqrt": "sqrt", "Tan": "tan", "Truncate": "trunc"}
HBIN = {"Add": "(%s + %s)", "Max": "max(%s, %s)", "Min": "min(%s, %s)", "Multiply": "(%s * %s)", "Divide": "(%s / %s)",
        "Fmod": "fmod(%s, %s)", "Subtract": "(%s - %s)", "ATan2": "atan2(%s, %s)"}


def _lit(f):
    if math.isinf(f):
        return "-1e38f" if f < 0 else "1e38f"
    if math.isnan(f):
        return "0.0f"
    return repr(float(f)) + "f"


def emit_hlsl(ops, buf="MB"):
    """HLSL statements doing the same on a float array named buf (in program order)."""
    out = []
    for o in ops:
        k, r, n = o["kind"], o["res"], o["dim"]
        a = lambda i: "%s[%d]" % (buf, o["a"] + o["ainc"] * i if "ainc" in o else o["a"] + i)
        if k == "unary":
            if o["name"] == "Normalize":
                tmp = ["%s[%d]" % (buf, o["a"] + i) for i in range(n)]
                out.append("{ float l_ = rsqrt(max(%s, 1e-30f));" % " + ".join("%s * %s" % (t, t) for t in tmp))
                out += ["%s[%d] = %s * l_;" % (buf, r + i, tmp[i]) for i in range(n)]
                out.append("}")
                continue
            fn = HFUN[o["name"]]
            # the game runs these on the CPU: an exact 1/x, not rcp's approximation
            vals = ["(%s - trunc(%s))" % (a(i), a(i)) if fn == "DXFRACTIONAL" else "(1.0f / %s)" % a(i) if fn == "DXRCP"
                    else "%s(%s)" % (fn, a(i)) for i in range(n)]
        elif k == "length":
            vals = ["length(float%d(%s))" % (n, ", ".join("%s[%d]" % (buf, o["a"] + i) for i in range(n))) if n > 1 else "abs(%s[%d])" % (buf, o["a"])]
        elif k == "binary":
            if "consts" in o:
                B = [_lit(o["consts"][o["binc"] * i]) for i in range(n)]
            else:
                B = ["%s[%d]" % (buf, o["b"] + o["binc"] * i) for i in range(n)]
            vals = [HBIN[o["name"]] % ((B[i], a(i)) if o.get("swap") else (a(i), B[i])) for i in range(n)]
        elif k in ("dot", "cross"):
            A = "float%d(%s)" % (n, ", ".join(a(i) for i in range(n)))
            B = "float%d(%s)" % (n, ", ".join("%s[%d]" % (buf, o["b"] + o["binc"] * i) for i in range(n)))
            if k == "dot":
                vals = ["dot(%s, %s)" % (A, B)]
            else:
                out.append("{ float3 c_ = cross(%s, %s);" % (A, B))
                out += ["%s[%d] = c_[%d];" % (buf, r + i, i) for i in range(3)]
                out.append("}")
                continue
        elif k == "move":
            vals = ["%s[%d]" % (buf, s) for s in o["srcs"]]
        else:
            vals = [_lit(c) for c in o["consts"]]
        # every value is read before any is written: in-place vector ops stay correct
        if len(vals) == 1:
            out.append("%s[%d] = %s;" % (buf, r, vals[0]))
        else:
            out.append("{ float t_[%d] = { %s };" % (len(vals), ", ".join(vals)))
            out += ["%s[%d] = t_[%d];" % (buf, r + i, i) for i in range(len(vals))]
            out.append("}")
    return out
