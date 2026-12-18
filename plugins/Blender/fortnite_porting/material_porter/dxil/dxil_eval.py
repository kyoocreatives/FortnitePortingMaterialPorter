"""A cooked master's compiled base pass shaders (dxc -dumpbin text) -> expression graphs of its surface.

No bpy here. The pixel shader is run once, symbolically: what varies per pixel (world position, normal, UVs, vertex
colour, time, the object's transform and custom data) stays an expression, everything else is folded to numbers. The
material's uniform buffer is filled from the instance's parameter values and its Preshader2 program. GPUScene reads go
through a made-up scene (one instance of one primitive, with random and custom data), so the shader's own address and
flag arithmetic runs on real integers; each value it reads that means something per object comes back as a leaf.
Control flow must be loop-free: blocks run in topological order under a guard and phis become selects.

Leaves (all in UE space, centimetres): ("wp", c) world position, ("normal", c), ("tangent", c), ("vcol", c),
("uv", k, c) mesh UV k (UE's v, 0 at the top), ("lpos", c) local position, ("time",), ("cam", c) camera position,
("random",) per instance random, ("cpd", i) custom primitive data float i, ("pic", i) per instance custom data float i,
("xform", r, c) the object's local-to-world (rows, translation in row 3), ("objpos", c), ("objscale", c).
"""
import json, math, os, re, struct

from . import preshader2

HERE = os.path.dirname(os.path.abspath(__file__))
_VIEW44 = None
_VIEW58 = None


class Unsupported(Exception):
    pass


# ------------------------------------------------------------------------------------------------ expressions
class E:
    """One node of the expression graph. Hash-consed: equal expressions are one object. fake: its value in the
    made-up scene (leaves' made-up values folded through), used where integer code reads it."""
    __slots__ = ("op", "a", "fake", "__weakref__")

    def __repr__(self):
        return "E(%s%s)" % (self.op, "".join(", " + (repr(x) if not isinstance(x, E) else x.op) for x in self.a))


class Graph:
    def __init__(self):
        self.table = {}

    def mk(self, op, *a, fake=None):
        key = (op,) + tuple(("E", id(x)) if isinstance(x, E) else (type(x).__name__, x) for x in a)
        e = self.table.get(key)
        if e is None:
            e = E()
            e.op, e.a = op, a
            if fake is None:
                fakes = [x.fake if isinstance(x, E) else x for x in a]
                if op in FOLD and all(f is not None for f in fakes) and all(isinstance(f, (int, float, bool)) for f in fakes):
                    try:
                        fake = FOLD[op](*fakes)
                    except (ValueError, ZeroDivisionError, OverflowError):
                        fake = 0.0
            e.fake = fake
            self.table[key] = e
        return e


def _sat(x):
    return 0.0 if x != x else min(max(x, 0.0), 1.0)


def _rsqrt(x):
    return 1.0 / math.sqrt(x) if x > 0 else float("inf")


def _exp2(x):
    try:
        return 2.0 ** x
    except OverflowError:
        return float("inf")


def _log2(x):
    return math.log2(x) if x > 0 else (float("-inf") if x == 0 else float("nan"))


def _div(a, b):
    if b == 0:
        return float("nan") if a == 0 or a != a else math.copysign(float("inf"), a) * (1 if math.copysign(1, b) > 0 else -1)
    return a / b


def _fmod(a, b):
    return math.fmod(a, b) if b != 0 else float("nan")


def _f(x):
    return float(x)


FOLD = {
    "add": lambda a, b: _f(a) + _f(b), "sub": lambda a, b: _f(a) - _f(b), "mul": lambda a, b: _f(a) * _f(b),
    "div": _div, "mad": lambda a, b, c: _f(a) * _f(b) + _f(c), "neg": lambda a: -_f(a), "abs": lambda a: abs(_f(a)),
    "sat": _sat, "frac": lambda a: _f(a) - math.floor(a) if math.isfinite(a) else float("nan"),
    "floor": lambda a: float(math.floor(a)) if math.isfinite(a) else a, "ceil": lambda a: float(math.ceil(a)) if math.isfinite(a) else a,
    "trunc": lambda a: float(math.trunc(a)) if math.isfinite(a) else a, "round": lambda a: float(round(a)) if math.isfinite(a) else a,
    "sqrt": lambda a: math.sqrt(a) if a >= 0 else float("nan"), "rsqrt": _rsqrt, "exp2": _exp2, "log2": _log2,
    "sin": math.sin, "cos": math.cos, "tan": math.tan, "asin": lambda a: math.asin(max(-1.0, min(1.0, a))),
    "acos": lambda a: math.acos(max(-1.0, min(1.0, a))), "atan": math.atan, "min": lambda a, b: min(_f(a), _f(b)),
    "max": lambda a, b: max(_f(a), _f(b)), "fmod": _fmod,
    "lt": lambda a, b: float(a < b), "le": lambda a, b: float(a <= b), "gt": lambda a, b: float(a > b),
    "ge": lambda a, b: float(a >= b), "eq": lambda a, b: float(a == b), "ne": lambda a, b: float(a != b),
    "sel": lambda c, a, b: a if c else b, "band": lambda a, b: float(bool(a) and bool(b)),
    "bor": lambda a, b: float(bool(a) or bool(b)), "bnot": lambda a: float(not a),
}
COMMUTATIVE = {"add", "mul", "min", "max", "eq", "ne", "band", "bor"}


# ------------------------------------------------------------------------------------------------ IR text
def _split_args(s):
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch in "({[<":
            depth += 1
        if ch in ")}]>":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _tok(a):
    return a.rsplit(" ", 1)[-1]


def _literal(tok):
    tok = tok.strip()
    if tok in ("undef", "zeroinitializer", "poison"):
        return 0
    if tok == "true":
        return True
    if tok == "false":
        return False
    if tok.startswith("0x"):
        h = tok[2:]
        if len(h) == 16:
            return struct.unpack(">d", bytes.fromhex(h))[0]
        return struct.unpack(">f", bytes.fromhex(h[-8:]))[0]
    if re.fullmatch(r"-?\d+", tok):
        return int(tok)
    return float(tok)


def signature(text, which):
    """Element ids of the "Input" or "Output" signature: id -> semantic (TEXCOORD with its index)."""
    groups = []
    nodes = dict(re.findall(r'^(!\d+) = !\{i32 (\d+)\}$', text, re.M))
    for eid, name, idx in re.findall(r'^!\d+ = !\{i32 (\d+), !"(\w+)", i8 \d+, i8 \d+, (!\d+), ', text, re.M):
        if eid == "0":
            groups.append({})
        if groups:
            sub = nodes.get(idx, "")
            groups[-1][int(eid)] = name + sub if name == "TEXCOORD" or (name == "COLOR" and sub not in ("", "0")) else name
    k = 0 if which == "Input" else 1
    return groups[k] if k < len(groups) else {}


def parse(text):
    """(blocks {label: [(dest, rhs, comment)]}, order, resource dims {(cls, n): dim}, cbuffer sizes {n: bytes})."""
    dims = {}
    for m in re.finditer(r";\s+(texture|sampler|cbuffer|UAV)\s+(\S+)\s+(\S+)\s+([A-Z])(\d+)\s+([a-z])(\d+)", text):
        dims[(m.group(6), int(m.group(7)))] = m.group(3)
    body = re.search(r"define void @\w+\(\) \{(.*?)\n\}", text, re.S)
    if not body:
        raise Unsupported("no shader body")
    blocks, order, cur = {"0": []}, ["0"], "0"
    for raw in body.group(1).split("\n"):
        line = raw.split(", !")[0].rstrip()
        cmt = raw.split(";", 1)[1].strip() if ";" in raw and not raw.strip().startswith(";") else ""
        m = re.match(r"; <label>:(\d+)", raw.strip()) or re.match(r"^(\d+):", raw.strip())
        if m:
            cur = m.group(1)
            blocks[cur] = []
            order.append(cur)
            continue
        s = line.split(";")[0].strip()
        if s:
            m = re.match(r"%(\d+) = (.*)", s)
            blocks[cur].append((m.group(1) if m else None, m.group(2) if m else s, cmt))
    handles = dict(re.findall(r"(%\d+) = call %dx.types.Handle @dx.op.createHandleFromBinding\(i32 217, %dx.types.ResBind \{ i32 (\d+), i32 \d+, i32 \d+, i8 2 \}", text))
    sizes = {int(handles[h]): int(n) for h, n in re.findall(r"annotateHandle\(i32 216, %dx.types.Handle (%\d+), %dx.types.ResourceProperties \{ i32 13, i32 (\d+) \}", text) if h in handles}
    return blocks, order, dims, sizes


def _successors(code):
    for dest, rhs, _ in code:
        if rhs.startswith("br "):
            m = re.match(r"br i1 (\S+), label %(\d+), label %(\d+)", rhs)
            if m:
                return [m.group(2), m.group(3)]
            return [re.match(r"br label %(\d+)", rhs).group(1)]
    return []


def _blocks_of(items):
    for it in items:
        if isinstance(it, tuple):
            yield it[1]
            yield from _blocks_of(it[3])
        else:
            yield it


def topo(blocks, order):
    succ = {b: _successors(blocks[b]) for b in order}
    state, out = {}, []

    def visit(b):
        state[b] = 1
        for s in succ[b]:
            if state.get(s) == 1:
                raise Unsupported("loop in the shader")
            if s not in state:
                visit(s)
        state[b] = 2
        out.append(b)
    visit("0")
    return list(reversed(out))


MAX_ITERATIONS = 64
MASK_CAMERA_DISTANCE = 500.0


def schedule(blocks, order):
    """The blocks in execution order: a block id, or a loop ("loop", header, latch, its own schedule). A loop is
    run again while its back edge's condition, a constant, says so (see Shader.run_loop)."""
    succ = {b: _successors(blocks[b]) for b in order}
    back = set()
    state = {}

    def dfs(b):
        state[b] = 1
        for t in succ[b]:
            if state.get(t) == 1:
                back.add((b, t))
            elif t not in state:
                dfs(t)
        state[b] = 2
    dfs("0")
    return _schedule(succ, "0", back, set(state))


def _schedule(succ, entry, back, nodes):
    loops = {}          # header -> (latch, body)
    for latch, header in back:
        if header not in nodes or latch not in nodes:
            continue
        if header in loops:
            raise Unsupported("loop with two back edges")
        pred = {}
        for b in nodes:
            for t in succ[b]:
                if (b, t) not in back:
                    pred.setdefault(t, []).append(b)
        body, todo = {header, latch}, [latch]
        while todo:
            x = todo.pop()
            if x == header:
                continue
            for p in pred.get(x, []):
                if p not in body:
                    body.add(p)
                    todo.append(p)
        loops[header] = (latch, body)
    # nested loops: the outer one keeps them in its body; only outermost headers are contracted here
    inner = {h for h, (_, body) in loops.items() for h2, (_, b2) in loops.items() if h2 != h and h in b2 and len(b2) > len(body)}
    outer = {h: v for h, v in loops.items() if h not in inner}
    owner = {}
    for h, (_, body) in outer.items():
        for b in body:
            owner[b] = h
    rep = lambda b: owner.get(b, b)
    nsucc = {}
    for b in nodes:
        for t in succ[b]:
            if (b, t) in back and rep(b) == rep(t):
                continue
            if rep(t) != rep(b):
                if t in owner and t != owner[t]:
                    raise Unsupported("jump into a loop")
                nsucc.setdefault(rep(b), []).append(rep(t))
    state, out = {}, []

    def visit(b):
        state[b] = 1
        for t in nsucc.get(b, []):
            if state.get(t) == 1:
                raise Unsupported("loop in the shader")
            if t not in state:
                visit(t)
        state[b] = 2
        out.append(b)
    visit(rep(entry))
    items = []
    for b in reversed(out):
        if b in outer:
            latch, body = outer[b]
            inner_back = {(x, y) for x, y in back if x in body and y in body and (x, y) != (latch, b)}
            sub = {x: [t for t in succ[x] if t in body and (x, t) != (latch, b)] for x in body}
            items.append(("loop", b, latch, _schedule(sub, b, inner_back, body)))
        else:
            items.append(b)
    return items


# ------------------------------------------------------------------------------------------------ the made-up scene
PRIM_ID = 0
INSTANCE_FLAGS = 0x2 | 0x4             # HAS_RANDOM | HAS_CUSTOM_DATA
CUSTOM_COUNT = 16
# DecodeTransform: octahedral Z (0, 0, 1), spin 0 on Y, scale 1 = (49152 - 32768) * 2^(128 - 15 - 127)
COMPRESSED_IDENTITY = (32768 | 32768 << 16, 16384, 49152 | 49152 << 16, 49152 | 128 << 16)
TILE_LOG2, TILE_STRIDE = 16, 1 << 22
PAYLOAD_OFFSET, PAYLOAD_STRIDE = 1 << 20, 4
PRIM_STRIDE = 44


def _bits(f):
    return struct.unpack("<I", struct.pack("<f", float(f)))[0]


def _float(u):
    return struct.unpack("<f", struct.pack("<I", int(u) & 0xFFFFFFFF))[0]


class Shader:
    """One run of a pixel (or vertex) shader. inputs(sem, row, col) gives a value for an input element."""

    def __init__(self, text, inputs, material_floats, collections=(), stage="ps", notes=None, material_size=None,
                 scene_buffers=None, custom_count=None, lenient=False):
        self.g = Graph()
        self.text = text
        self.inputs = inputs
        self.mb = material_floats
        self.collections = list(collections)
        self.stage = stage
        # GPUScene buffers by register; the pixel shader's usual ones when the resource table didn't say
        self.scene_buffers = scene_buffers or {0: "instance", 1: "primitive"}
        # the instance's custom data floats (a plain mesh has none: the material's defaults)
        self.custom_count = CUSTOM_COUNT if custom_count is None else custom_count
        # instance transforms packed as rotation/scale bits + translation: every Fortnite vertex shader decodes them
        self.compressed = True
        # per-pixel bits (a GBuffer channel packing two halves of a float) read as 0 instead of giving up
        self.lenient = lenient
        self.notes = notes if notes is not None else []
        self.blocks, self.order, self.dims, self.cb_sizes = parse(text)
        self.sig_in, self.sig_out = signature(text, "Input"), signature(text, "Output")
        # the material's buffer: the pixel shader's last; in the vertex shader the one of the same size (the vertex
        # factory's own buffer reads as zeros there)
        if material_size is None:
            self.material_cb = max(self.cb_sizes) if self.cb_sizes else 2
        else:
            fits = [n for n, b in self.cb_sizes.items() if n >= 2 and b == material_size]
            self.material_cb = max(fits) if fits else -1
        self.outputs = {}       # (signature id, row, col) -> value
        self.discard = False
        self.samples = []       # textures read: (slot, dim)
        self.handles = {}
        self.vals = {}
        self.types = {}

    # values ----------------------------------------------------------------------------------------
    def leaf(self, key, fake=0.0):
        if key[0] == "cam" and getattr(self, "camera_relative", False):
            # the opacity mask sees the camera 5 m above each pixel (and up to 1 m aside, so screen dithers still
            # vary): the game's fade near the camera (foliage gone within 1-2 m) does not cut close-ups in Blender
            wp = self.g.mk("leaf", ("wp", key[1]), fake=0.0)
            if key[1] == 2:
                return self.g.mk("add", wp, MASK_CAMERA_DISTANCE)
            return self.g.mk("sub", wp, self.g.mk("mul", self.g.mk("frac", self.g.mk("mul", wp, 0.01)), 100.0))
        return self.g.mk("leaf", key, fake=fake)

    def derivative(self, x, axis):
        """d x / d screen axis by the chain rule. The world position moves along two vectors in the face's plane per
        pixel (leaves dpdx / dpdy, 1 cm long: the true normal is their cross product); every other input holds still.
        A flat-shaded material's normalize(cross(ddx(p), ddy(p))) then gives the face's normal."""
        memo = self.__dict__.setdefault("_deriv", {})
        def d(e):
            if not isinstance(e, E):
                return 0.0
            k = (id(e), axis)
            if k in memo:
                return memo[k][1]
            r = rule(e)
            memo[k] = (e, r)        # keeps e alive: ids stay unique
            return r
        def rule(e):
            op, a = e.op, e.a
            if op == "leaf":
                return self.leaf((axis, a[0][1]), 0.0) if a[0][0] == "wp" else 0.0
            if op in ("add", "sub"):
                return self.op(op, d(a[0]), d(a[1]))
            if op == "neg":
                return self.op("neg", d(a[0]))
            if op == "mul":
                return self.op("add", self.op("mul", d(a[0]), a[1]), self.op("mul", a[0], d(a[1])))
            if op == "mad":
                return self.op("add", self.op("add", self.op("mul", d(a[0]), a[1]), self.op("mul", a[0], d(a[1]))), d(a[2]))
            if op == "div":
                return self.op("div", self.op("sub", self.op("mul", d(a[0]), a[1]), self.op("mul", a[0], d(a[1]))),
                               self.op("mul", a[1], a[1]))
            if op == "rsqrt":       # -x^-1.5 / 2
                return self.op("mul", d(a[0]), self.op("mul", -0.5, self.op("mul", e, self.op("div", 1.0, a[0]))))
            if op == "sqrt":
                return self.op("div", d(a[0]), self.op("mul", 2.0, e))
            if op == "sin":
                return self.op("mul", d(a[0]), self.op("cos", a[0]))
            if op == "cos":
                return self.op("neg", self.op("mul", d(a[0]), self.op("sin", a[0])))
            if op in ("frac", "sat"):
                return d(a[0])
            if op == "abs":
                return self.op("mul", d(a[0]), self.op("sel", self.op("lt", a[0], 0.0), -1.0, 1.0))
            if op in ("min", "max"):
                return self.op("sel", self.op("lt" if op == "min" else "gt", a[0], a[1]), d(a[0]), d(a[1]))
            if op == "sel":
                return self.op("sel", a[0], d(a[1]), d(a[2]))
            return 0.0          # steps, comparisons, texture reads: flat per pixel
        return d(x)

    def op(self, name, *a):
        if all(not isinstance(x, E) for x in a):
            try:
                return FOLD[name](*a)
            except (ValueError, ZeroDivisionError, OverflowError):
                return float("nan")
        return self.simplify(name, a)

    def simplify(self, name, a):
        g = self.g
        if name in COMMUTATIVE and not isinstance(a[0], E):
            a = (a[1], a[0])
        if name == "add":
            if a[1] == 0 and not isinstance(a[1], E):
                return a[0]
        elif name == "sub":
            if a[1] == 0 and not isinstance(a[1], E):
                return a[0]
            if a[0] is a[1]:
                return 0.0
        elif name == "mul":
            if not isinstance(a[1], E):
                if a[1] == 1:
                    return a[0]
                if a[1] == 0:
                    return 0.0
                if a[1] == -1:
                    return self.op("neg", a[0])
        elif name == "div":
            if not isinstance(a[1], E) and a[1] == 1:
                return a[0]
        elif name == "mad":
            x, y, z = a
            if not isinstance(x, E) and not isinstance(y, E):
                return self.op("add", x * y, z)
            for p, q in ((x, y), (y, x)):
                if not isinstance(p, E):
                    if p == 0:
                        return z
                    if p == 1:
                        return self.op("add", q, z)
            if not isinstance(z, E) and z == 0:
                return self.op("mul", x, y)
        elif name == "sel":
            c, x, y = a
            if not isinstance(c, E):
                return x if c else y
            if x is y or (not isinstance(x, E) and not isinstance(y, E) and x == y):
                return x
        elif name in ("min", "max") and a[0] is a[1]:
            return a[0]
        elif name == "band":
            for p, q in ((a[0], a[1]), (a[1], a[0])):
                if not isinstance(p, E):
                    return q if p else 0.0
        elif name == "bor":
            for p, q in ((a[0], a[1]), (a[1], a[0])):
                if not isinstance(p, E):
                    return 1.0 if p else q
        elif name == "neg" and isinstance(a[0], E) and a[0].op == "neg":
            return a[0].a[0]
        return g.mk(name, *a)

    def val(self, tok):
        tok = tok.strip()
        if tok.startswith("%"):
            if tok not in self.vals:
                raise Unsupported("value %s used before it is set" % tok)
            return self.vals[tok]
        return _literal(tok)

    def concrete(self, v, why):
        """An integer context: a symbolic value goes in by its made-up value."""
        if isinstance(v, E):
            if v.fake is None:
                if not self.lenient:
                    raise Unsupported("integer use of a per-pixel value (%s)" % why)
                self.notes.append("bits of a per-pixel value read as 0 (%s)" % why)
                return 0
            return v.fake
        return v

    def as_uint(self, v, why):
        v = self.concrete(v, why)
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, float):
            return int(v) & 0xFFFFFFFF
        return v & 0xFFFFFFFF

    # resources -------------------------------------------------------------------------------------
    def cbuffer(self, n, reg, as_int):
        if n == 0:
            vals = [view_value(self, reg * 16 + 4 * c, as_int) for c in range(4)]
        elif n == 1 and n != self.material_cb:
            # Scene: GPUScene's instance tiling (reg 2), the rest unused by materials (a depth pass has no Scene
            # buffer: its material's is cb1)
            vals = [TILE_LOG2, (1 << TILE_LOG2) - 1, TILE_STRIDE, 0] if reg == 2 else [0, 0, 0, 0]
            if not as_int:
                vals = [_float(v) for v in vals]
        elif n == self.material_cb:
            vals = [self.mb[4 * reg + c] if 4 * reg + c < len(self.mb) else 0.0 for c in range(4)]
            if as_int:
                vals = [_bits(v) if not isinstance(v, E) else v for v in vals]
        elif self.stage != "ps":
            vals = [0, 0, 0, 0] if as_int else [0.0] * 4
        else:
            vals = self.collection(n, reg)
            if as_int:
                vals = [_bits(v) for v in vals]
        return vals

    def collection(self, n, reg):
        """Parameter collection buffers sit between Scene and the material's buffer, in the order the hints list them,
        matched by size (an unused collection has no buffer)."""
        if not hasattr(self, "_coll_of"):
            self._coll_of, k = {}, 0
            for b in range(2, self.material_cb):
                while k < len(self.collections) and ((len(self.collections[k]["scalars"]) + 3) // 4 + len(self.collections[k]["vectors"])) * 16 != self.cb_sizes.get(b):
                    k += 1
                if k < len(self.collections):
                    self._coll_of[b] = k
                    k += 1
        k = self._coll_of.get(n)
        if k is None:
            self.notes.append("constant buffer cb%d read as zeros" % n)
            return [0.0] * 4
        coll = self.collections[k]
        nsr = (len(coll["scalars"]) + 3) // 4
        out = []
        for c in range(4):
            if reg < nsr:
                i = reg * 4 + c
                out.append(float(coll["scalars"][i].get("value", 0.0)) if i < len(coll["scalars"]) else 0.0)
            else:
                i = reg - nsr
                v = coll["vectors"][i].get("value") if i < len(coll["vectors"]) else None
                out.append(float(v[c]) if v and c < len(v) else 0.0)
        return out

    def raw(self, n, index, as_int):
        """GPUScene: instance data, primitive data, or the instance payload (custom data), by register."""
        out = []
        role = self.scene_buffers.get(n, "payload")
        if role == "instance":
            elem, inst = index >> TILE_LOG2, index & ((1 << TILE_LOG2) - 1)
            for c in range(4):
                out.append(self._instance(elem % (TILE_STRIDE >> TILE_LOG2), c) if inst == 0 else 0.0)
        elif role == "primitive":
            elem = index - PRIM_ID * PRIM_STRIDE
            for c in range(4):
                out.append(self._primitive(elem, c))
        else:
            rel = index - PAYLOAD_OFFSET
            for c in range(4):
                out.append(self.leaf(("pic", rel * 4 + c), 0.0) if 0 <= rel < (CUSTOM_COUNT + 3) // 4 else 0.0)
        if as_int:
            out = [_bits(v) if isinstance(v, float) else (self.g.mk("asuint", v, fake=_bits(v.fake or 0.0)) if isinstance(v, E) else v) for v in out]
        return out

    def _instance(self, elem, c):
        if elem == 0:
            if c == 0:
                return _float(PRIM_ID | (INSTANCE_FLAGS << 20))
            if c == 1:
                return _float(0 | (self.custom_count << 24))
            if c == 2:
                return 0.0
            return self.leaf(("random",), 0.5)
        if self.compressed and elem in (1, 2):
            if elem == 1:         # RotationScale bits of an identity rotation and scale; its translation in elem 2
                return _float(COMPRESSED_IDENTITY[c])
            return self.leaf(("objpos", c), 0.0) if c < 3 else 0.0
        if 1 <= elem <= 3:        # LocalToRelativeWorld rows (uncompressed transforms)
            return self.leaf(("xform", elem - 1, c), 1.0 if elem - 1 == c else 0.0)
        return 0.0

    def _primitive(self, elem, c):
        if elem == 0:
            return _float([0, 0, 1, 0][c])
        if elem == 1:
            return 0.0                          # PositionHigh: one tile at the origin
        if 2 <= elem <= 4:                      # LocalToRelativeWorld, its translation in .w
            if c == 3:
                return self.leaf(("objpos", elem - 2), 0.0)
            return self.leaf(("xform", elem - 2, c), 1.0 if elem - 2 == c else 0.0)
        if 5 <= elem <= 7:                      # RelativeWorldToLocal: .w = -(its row . the object's position)
            if c == 3:
                r = elem - 5
                terms = [self.op("mul", self.leaf(("ixform", r, j), 1.0 if r == j else 0.0), self.leaf(("objpos", j), 0.0))
                         for j in range(3)]
                return self.op("neg", self.op("add", self.op("add", terms[0], terms[1]), terms[2]))
            return self.leaf(("ixform", elem - 5, c), 1.0 if elem - 5 == c else 0.0)
        if 8 <= elem <= 13:                     # previous frame: the same
            return self._primitive(elem - 6, c)
        if elem in (18, 20):                    # object / actor world position (high), radius
            return self.leaf(("objpos", c), 0.0) if c < 3 else 100.0
        if elem in (19, 21):
            return 0.0
        if elem == 23:                          # NonUniformScale, max
            return self.leaf(("objscale", c), 1.0) if c < 3 else self.leaf(("objscale", 3), 1.0)
        if elem == 17:                          # InvNonUniformScale, ObjectBounds.x
            return self.op("div", 1.0, self.leaf(("objscale", c), 1.0)) if c < 3 else self.leaf(("objbounds", 0), 50.0)
        if 24 <= elem <= 27:                    # PreSkinnedLocalBounds, LocalObjectBounds: min, max
            if c == 3:                          # ObjectBounds.y, .z (the world box's half size)
                return self.leaf(("objbounds", elem - 25), 50.0) if elem >= 26 else 0.0
            return self.leaf((("pbmin", "pbmax", "lbmin", "lbmax")[elem - 24], c), -50.0 if elem % 2 == 0 else 50.0)
        if elem == 28:                          # InstanceLocalBounds centre: the mesh's box
            if c == 3:
                return _float(PAYLOAD_OFFSET)
            return self.op("mul", self.op("add", self.leaf(("lbmin", c), -50.0), self.leaf(("lbmax", c), 50.0)), 0.5)
        if elem == 29:                          # and extent
            if c == 3:
                return _float(PAYLOAD_STRIDE)
            return self.op("mul", self.op("sub", self.leaf(("lbmax", c), 50.0), self.leaf(("lbmin", c), -50.0)), 0.5)
        if 35 <= elem < 44:
            return self.leaf(("cpd", (elem - 35) * 4 + c), 0.0)
        return 0.0

    # run -------------------------------------------------------------------------------------------
    def run(self):
        self.guard, self.edges = {"0": True}, {}
        self.loop_in = {}       # loop header -> its latch and the values its phis take from it, after a first pass
        self.run_items(schedule(self.blocks, self.order))
        return self

    def run_items(self, items):
        for it in items:
            if isinstance(it, tuple):
                self.run_loop(*it[1:])
            else:
                self.run_block(it)

    def run_loop(self, header, latch, items):
        """The body again while the back edge is taken: its condition must be a constant (a counter)."""
        entry = self.guard.get(header, False)
        if entry is False or (not isinstance(entry, E) and not entry):
            return
        body = set(_blocks_of(items))
        for k in range(MAX_ITERATIONS):
            for b in body:
                if b != header:
                    self.guard.pop(b, None)
            for key in [e for e in self.edges if e[0] in body]:
                del self.edges[key]
            self.guard[header] = entry
            self.run_items(items)
            term = next(rhs for dest, rhs, cmt in self.blocks[latch] if rhs.startswith("br "))
            m = re.match(r"br i1 (\S+), label %(\d+), label %(\d+)", term)
            if m:
                c = self.val(m.group(1))
                if isinstance(c, E):
                    raise Unsupported("loop running a per-pixel number of times")
                taken = (m.group(2) == header) == bool(c)
            else:
                taken = True
            if not taken:
                self.loop_in.pop(header, None)
                return
            # the header's phis, for the next pass: what they take from the latch now
            vals = {}
            for dest, rhs, cmt in self.blocks[header]:
                if rhs.startswith("phi "):
                    for v, pred in re.findall(r"\[ ([^,]+), %(\d+) \]", rhs):
                        if pred == latch:
                            vals[dest] = self.val(v)
            self.loop_in[header] = vals
        raise Unsupported("loop running over %d times" % MAX_ITERATIONS)

    def run_block(self, b):
        guard, edges = self.guard, self.edges
        if True:
            gb = guard.get(b, False)
            if gb is False or (not isinstance(gb, E) and not gb):
                return
            self.block = b
            self.gb = gb
            for dest, rhs, cmt in self.blocks[b]:
                if rhs.startswith("br "):
                    m = re.match(r"br i1 (\S+), label %(\d+), label %(\d+)", rhs)
                    if m:
                        c = self.val(m.group(1))
                        t, f = m.group(2), m.group(3)
                        edges[(b, t)] = self.op("band", gb, c)
                        edges[(b, f)] = self.op("band", gb, self.op("bnot", c))
                        for s in (t, f):
                            guard[s] = self.op("bor", guard.get(s, False), edges[(b, s)]) if (b, s) in edges else guard.get(s, False)
                    else:
                        s = re.match(r"br label %(\d+)", rhs).group(1)
                        edges[(b, s)] = gb
                        guard[s] = self.op("bor", guard.get(s, False), gb)
                    continue
                if rhs.startswith("ret"):
                    continue
                if rhs.startswith("phi "):
                    again = self.loop_in.get(b)
                    if again is not None and dest in again:      # a loop header's later pass
                        self.vals["%" + dest] = again[dest]
                        continue
                    m = re.match(r"phi (\S+) (.*)", rhs)
                    inc = []
                    for v, pred in re.findall(r"\[ ([^,]+), %(\d+) \]", m.group(2)):
                        eg = edges.get((pred, b), False)
                        if eg is False or (not isinstance(eg, E) and not eg):
                            continue
                        inc.append((eg, self.val(v)))
                    if not inc:
                        res = 0.0
                    else:
                        res = inc[-1][1]
                        for eg, v in reversed(inc[:-1]):
                            res = self.op("sel", eg, v, res)
                    self.vals["%" + dest] = res
                    continue
                self.step(dest, rhs, cmt)

    def put(self, dest, v):
        if dest is not None:
            self.vals["%" + dest] = v

    def step(self, dest, rhs, cmt):
        op = rhs.split(" ", 1)[0]
        if op == "call":
            return self.call(dest, rhs, cmt)
        if op == "extractvalue":
            m = re.match(r"extractvalue \S+(?: \{[^}]*\})? (%\d+), (\d+)", rhs)
            src, idx = self.val(m.group(1)), int(m.group(2))
            return self.put(dest, src[idx] if idx < len(src) else 1)
        m = re.match(r"(fmul|fadd|fsub|fdiv|frem|add|sub|mul|udiv|sdiv|urem|srem|and|or|xor|shl|lshr|ashr)(?: (?:fast|nuw|nsw|exact|reassoc|nnan|ninf|nsz|arcp|contract|afn))* (\S+) ([^,]+), (.+)", rhs)
        if m:
            o, ty, x, y = m.groups()
            x, y = self.val(x), self.val(y)
            if o.startswith("f"):
                name = {"fmul": "mul", "fadd": "add", "fsub": "sub", "fdiv": "div", "frem": "fmod"}[o]
                return self.put(dest, self.op(name, x, y))
            if ty == "i1":
                if isinstance(x, E) or isinstance(y, E):
                    name = {"and": "band", "or": "bor", "xor": "ne"}[o]
                    return self.put(dest, self.op(name, x, y))
                return self.put(dest, {"and": x and y, "or": x or y, "xor": x != y}[o])
            if (isinstance(x, E) or isinstance(y, E)) and o in ("add", "sub", "mul"):
                if (isinstance(x, E) and x.op == "itof_src") or True:
                    pass
            xi, yi = self.as_uint(x, o), self.as_uint(y, o)
            bits = 64 if ty == "i64" else 32
            mask = (1 << bits) - 1
            if o == "add":
                r = (xi + yi) & mask
            elif o == "sub":
                r = (xi - yi) & mask
            elif o == "mul":
                r = (xi * yi) & mask
            elif o == "udiv":
                r = xi // yi if yi else 0
            elif o == "urem":
                r = xi % yi if yi else 0
            elif o == "sdiv":
                sx, sy = _signed(xi), _signed(yi)
                r = int(sx / sy) & mask if sy else 0
            elif o == "srem":
                sx, sy = _signed(xi), _signed(yi)
                r = int(math.fmod(sx, sy)) & mask if sy else 0
            elif o == "and":
                r = xi & yi
            elif o == "or":
                r = xi | yi
            elif o == "xor":
                r = xi ^ yi
            elif o == "shl":
                r = (xi << (yi & 31)) & mask
            elif o == "lshr":
                r = xi >> (yi & 31)
            else:
                r = (_signed(xi) >> (yi & 31)) & mask
            return self.put(dest, r)
        m = re.match(r"fneg(?: \w+)* (\S+) (\S+)", rhs)
        if m:
            return self.put(dest, self.op("neg", self.val(m.group(2))))
        m = re.match(r"fcmp(?: (?:fast|reassoc|nnan|ninf|nsz|arcp|contract|afn))* (\w+) (\S+) ([^,]+), (.+)", rhs)
        if m:
            pred, _, x, y = m.groups()
            x, y = self.val(x), self.val(y)
            if pred == "true":
                return self.put(dest, True)
            if pred == "false":
                return self.put(dest, False)
            if pred in ("ord", "uno"):
                return self.put(dest, pred == "ord")
            name = {"oeq": "eq", "ueq": "eq", "one": "ne", "une": "ne", "ogt": "gt", "ugt": "gt", "oge": "ge", "uge": "ge",
                    "olt": "lt", "ult": "lt", "ole": "le", "ule": "le"}[pred]
            r = self.op(name, x, y)
            return self.put(dest, bool(r) if not isinstance(r, E) else r)
        m = re.match(r"icmp (\w+) (\S+) ([^,]+), (.+)", rhs)
        if m:
            pred, _, x, y = m.groups()
            x, y = self.val(x), self.val(y)
            if isinstance(x, E) or isinstance(y, E):
                if isinstance(x, E) and x.op == "ftoi" or isinstance(y, E) and y.op == "ftoi":
                    xs = x.a[0] if isinstance(x, E) and x.op == "ftoi" else x
                    ys = y.a[0] if isinstance(y, E) and y.op == "ftoi" else y
                    name = {"eq": "eq", "ne": "ne", "ugt": "gt", "sgt": "gt", "uge": "ge", "sge": "ge",
                            "ult": "lt", "slt": "lt", "ule": "le", "sle": "le"}[pred]
                    return self.put(dest, self.op(name, self.op("trunc", xs), ys if not isinstance(ys, int) else float(ys)))
            xi, yi = self.as_uint(x, "icmp"), self.as_uint(y, "icmp")
            if pred[0] == "s":
                xi, yi = _signed(xi), _signed(yi)
            r = {"eq": xi == yi, "ne": xi != yi, "ugt": xi > yi, "uge": xi >= yi, "ult": xi < yi, "ule": xi <= yi,
                 "sgt": xi > yi, "sge": xi >= yi, "slt": xi < yi, "sle": xi <= yi}[pred]
            return self.put(dest, r)
        m = re.match(r"select i1 (\S+), (\S+) ([^,]+), \S+ (.+)", rhs)
        if m:
            c, ty, x, y = m.groups()
            return self.put(dest, self.op("sel", self.val(c), self.val(x), self.val(y)))
        m = re.match(r"(zext|sext|trunc|uitofp|sitofp|fptoui|fptosi|bitcast|fpext|fptrunc) (\S+) (\S+) to (\S+)", rhs)
        if m:
            o, fty, x, tty = m.groups()
            x = self.val(x)
            if o in ("fpext", "fptrunc"):
                return self.put(dest, x)
            if o in ("uitofp", "sitofp"):
                if isinstance(x, E):
                    if x.op == "ftoi":
                        return self.put(dest, self.op("trunc", x.a[0]))
                    if fty == "i1":
                        return self.put(dest, x)
                    return self.put(dest, float(self.concrete(x, o)))
                xi = int(x) if not isinstance(x, bool) else int(x)
                return self.put(dest, float(_signed(xi) if o == "sitofp" else xi & 0xFFFFFFFF))
            if o in ("fptoui", "fptosi"):
                if isinstance(x, E):
                    return self.put(dest, self.g.mk("ftoi", x, fake=int(x.fake) & 0xFFFFFFFF if isinstance(x.fake, (int, float)) and math.isfinite(x.fake) else 0))
                return self.put(dest, (int(x) if math.isfinite(x) else 0) & 0xFFFFFFFF)
            if o == "zext":
                if isinstance(x, E):
                    return self.put(dest, x)       # an i1 condition as 0/1
                return self.put(dest, int(x))
            if o == "sext":
                if isinstance(x, E):
                    raise Unsupported("sign-extended per-pixel condition")
                return self.put(dest, 0xFFFFFFFF if x is True else (int(x) & 0xFFFFFFFF if fty != "i1" else 0))
            if o == "trunc":
                if tty == "i1":
                    return self.put(dest, bool(self.as_uint(x, "trunc") & 1))
                return self.put(dest, self.as_uint(x, "trunc") & ((1 << int(tty[1:])) - 1))
            if o == "bitcast":
                if tty == "float":
                    if isinstance(x, E) and x.op == "asuint":
                        return self.put(dest, x.a[0])
                    return self.put(dest, _float(self.as_uint(x, "bitcast")))
                if isinstance(x, E):
                    return self.put(dest, self.g.mk("asuint", x, fake=_bits(x.fake) if isinstance(x.fake, float) else x.fake))
                return self.put(dest, _bits(x))
        raise Unsupported("instruction " + rhs[:60])

    def call(self, dest, rhs, cmt):
        m = re.match(r"call (\S+(?: \{[^}]*\})?) @dx\.op\.(\w+)\.?(\w*)\((.*)\)$", rhs)
        if not m:
            raise Unsupported("call " + rhs[:60])
        rtype, name, suffix, args = m.groups()
        a = [_tok(x) for x in _split_args(args)]
        opname = cmt.split("(")[0].strip() if cmt else name
        if name == "createHandleFromBinding":
            rb = re.search(r"ResBind (\{[^}]*\}|zeroinitializer)", args).group(1)
            lo, cls = (0, 0) if rb == "zeroinitializer" else (int(re.findall(r"i\d+ (\d+)", rb)[0]), int(re.findall(r"i\d+ (\d+)", rb)[3]))
            self.handles["%" + dest] = ({0: "t", 1: "u", 2: "b", 3: "s"}[cls], lo)
            return
        if name == "annotateHandle":
            self.handles["%" + dest] = self.handles[a[1]]
            return
        if name == "loadInput":
            sem = self.sig_in.get(int(_literal(a[1])), "?")
            row, col = self.as_uint(self.val(a[2]), "input row"), int(_literal(a[3]))
            v = self.inputs(sem, row, col)
            if suffix == "i32":
                v = self.as_uint(v, sem) if not isinstance(v, E) else self.g.mk("asuint", v, fake=0)
            return self.put(dest, v)
        if name == "storeOutput":
            sid, row, col = int(_literal(a[1])), self.as_uint(self.val(a[2]), "output row"), int(_literal(a[3]))
            v = self.val(a[4])
            key = (sid, row, col)
            old = self.outputs.get(key, 0.0)
            self.outputs[key] = v if self.gb is True else self.op("sel", self.gb, v, old)
            return
        if name == "discard":
            c = self.val(a[1])
            self.discard = self.op("bor", self.discard, self.op("band", self.gb, c))
            return
        if name == "cbufferLoadLegacy":
            cls, n = self.handles[a[1]]
            reg = self.val(a[2])
            if isinstance(reg, E):
                raise Unsupported("constant buffer read at a per-pixel index")
            return self.put(dest, self.cbuffer(n, int(reg), suffix == "i32"))
        if name == "rawBufferLoad":
            cls, n = self.handles[a[1]]
            idx = self.as_uint(self.val(a[2]), "buffer index")
            return self.put(dest, self.raw(n, idx, ".i32" in rhs))
        if name == "bufferLoad":
            cls, n = self.handles[a[1]]
            idx = self.val(a[2])
            return self.put(dest, self.buffer(n, idx))
        if name in ("sample", "sampleBias", "sampleLevel", "sampleGrad", "sampleCmp", "textureGather", "textureLoad"):
            return self.put(dest, self.sample(name, a, rhs))
        if name in ("unary", "unaryBits"):
            x = self.val(a[1])
            if suffix.startswith("f") or name == "unary" and not suffix.startswith("i"):
                fn = {"Saturate": "sat", "FAbs": "abs", "Sin": "sin", "Cos": "cos", "Tan": "tan", "Acos": "acos", "Asin": "asin",
                      "Atan": "atan", "Exp": "exp2", "Log": "log2", "Sqrt": "sqrt", "Rsqrt": "rsqrt", "Frc": "frac",
                      "Round_ne": "round", "Round_ni": "floor", "Round_pi": "ceil", "Round_z": "trunc"}.get(opname)
                if fn:
                    return self.put(dest, self.op(fn, x))
                if opname in ("DerivCoarseX", "DerivCoarseY", "DerivFineX", "DerivFineY"):
                    return self.put(dest, self.derivative(x, "dpdx" if opname.endswith("X") else "dpdy"))
                if opname in ("IsNaN", "IsInf"):
                    return self.put(dest, False)
                if opname == "IsFinite":
                    return self.put(dest, True)
                if opname == "Hcos":
                    return self.put(dest, self.op("mul", 0.5, self.op("add", self.op("exp2", self.op("mul", x, 1.4426950408889634)), self.op("exp2", self.op("mul", x, -1.4426950408889634)))))
            raise Unsupported("unary " + opname)
        if name == "binary":
            x, y = self.val(a[1]), self.val(a[2])
            if opname in ("FMax", "FMin"):
                return self.put(dest, self.op("max" if opname == "FMax" else "min", x, y))
            xi, yi = self.as_uint(x, opname), self.as_uint(y, opname)
            if opname == "UMax":
                return self.put(dest, max(xi, yi))
            if opname == "UMin":
                return self.put(dest, min(xi, yi))
            if opname == "IMax":
                return self.put(dest, max(_signed(xi), _signed(yi)) & 0xFFFFFFFF)
            if opname == "IMin":
                return self.put(dest, min(_signed(xi), _signed(yi)) & 0xFFFFFFFF)
            raise Unsupported("binary " + opname)
        if name == "tertiary":
            x, y, z = self.val(a[1]), self.val(a[2]), self.val(a[3])
            if suffix.startswith("f") or opname == "FMad":
                return self.put(dest, self.op("mad", x, y, z))
            xi, yi, zi = (self.as_uint(v, opname) for v in (x, y, z))
            return self.put(dest, (xi * yi + zi) & 0xFFFFFFFF)
        if name in ("dot2", "dot3", "dot4"):
            n = int(name[-1])
            xs, ys = [self.val(v) for v in a[1:1 + n]], [self.val(v) for v in a[1 + n:1 + 2 * n]]
            r = self.op("mul", xs[0], ys[0])
            for p, q in zip(xs[1:], ys[1:]):
                r = self.op("mad", p, q, r)
            return self.put(dest, r)
        if name == "legacyF16ToF32":
            u = self.as_uint(self.val(a[1]), "f16")
            return self.put(dest, struct.unpack("<e", struct.pack("<H", u & 0xFFFF))[0])
        if name == "legacyF32ToF16":
            x = self.concrete(self.val(a[1]), "f32tof16")
            return self.put(dest, struct.unpack("<H", struct.pack("<e", x))[0])
        raise Unsupported("dx.op." + name)

    def buffer(self, n, idx):
        """Typed buffers (vertex shader fetches): handled by the vertex stage."""
        return self.inputs("BUFFER", n, idx)

    def sample(self, name, a, rhs):
        tcls, tn = self.handles[a[1]]
        dim = self.dims.get(("t", tn), "2d")
        nc = {"1d": 1, "2d": 2, "2darray": 3, "3d": 3, "cube": 3, "cubearray": 4}.get(dim, 2)
        if name == "textureLoad":
            coords = [self.val(x) for x in a[3:3 + nc]]
            size = 1.0
            coords = [self.op("div", self.op("add", float(c) if not isinstance(c, E) else c, 0.5), 256.0) for c in coords]
            self.notes.append("texel loads sampled at a guessed size")
        elif name == "textureGather":
            coords = [self.val(x) for x in a[3:3 + nc]]
        else:
            coords = [self.val(x) for x in a[3:3 + nc]]
        if self.stage != "ps":
            return (0.0, 0.0, 0.0, 1.0, 1)
        s = self.g.mk("sample", tn, dim, *coords)
        self.samples.append((tn, dim))
        comps = tuple(self.g.mk("comp", s, i) for i in range(4))
        if name == "textureGather":
            comps = tuple(comps[0] for _ in range(4))
        return comps + (1,)


def _signed(x):
    x &= 0xFFFFFFFF
    return x - (1 << 32) if x & 0x80000000 else x


# ------------------------------------------------------------------------------------------------ View
SIZE = {"float": 1, "int": 1, "uint": 1, "float2": 2, "float3": 3, "float4": 4, "int2": 2, "int3": 3, "int4": 4,
        "uint2": 2, "uint3": 3, "uint4": 4, "row_major float4x4": 16}
EXTRA44 = {363 * 16 + 8: "MaterialMaxEmissiveValue"}


def _views():
    global _VIEW44, _VIEW58
    if _VIEW44 is None:
        _VIEW44 = sorted(json.load(open(os.path.join(HERE, "view_fortnite_44.json"))))
        _VIEW58 = {r[2][5:]: r[1] for r in json.load(open(os.path.join(HERE, "view_ue58.json")))}
    return _VIEW44, _VIEW58


IDENTITY = ("SVPositionToTranslatedWorld",)
# debug view overrides at their neutral values: x * w + xyz (normal, diffuse, specular), x * y + x (roughness, AO)
OVERRIDES = {"DiffuseOverrideParameter": (0.0, 0.0, 0.0, 1.0), "SpecularOverrideParameter": (0.0, 0.0, 0.0, 1.0),
             "NormalOverrideParameter": (0.0, 0.0, 0.0, 1.0), "RoughnessOverrideParameter": (0.0, 1.0),
             "AmbientOcclusionOverrideParameter": (0.0, 1.0)}
ZERO_OK = ("PreViewTranslation", "PrevPreViewTranslation", "ViewTilePosition", "RelativePreViewTranslation",
           "RelativeWorldCameraOriginTO", "RelativeWorldViewOriginTO", "RelativePrevPreViewTranslation")


def _mat_mul(a, b):
    return [[sum(a[r][i] * b[i][c] for i in range(4)) for c in range(4)] for r in range(4)]


def _stand_in_camera():
    """UE's row-vector matrices for a camera with the fixed axes above (forward +X, right +Y, up +Z): 90 degree
    field of view, 16:9, reversed-Z infinite projection, near plane 10 cm. A screen-space material then reads a
    real projection instead of zeros (0 / 0 left NaN in its output)."""
    to_view = [[0.0, 0.0, 1.0, 0.0], [1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
    from_view = [list(r) for r in zip(*to_view)]
    proj = [[1.0, 0.0, 0.0, 0.0], [0.0, 1920.0 / 1080.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0], [0.0, 0.0, NEAR_PLANE, 0.0]]
    # its inverse: x / p00, y / p11, w from z
    unproj = [[1.0, 0.0, 0.0, 0.0], [0.0, 1080.0 / 1920.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0 / NEAR_PLANE], [0.0, 0.0, 1.0, 0.0]]
    clip = _mat_mul(to_view, proj)
    return {"TranslatedWorldToView": to_view, "ViewToTranslatedWorld": from_view, "ViewToClip": proj,
            "ViewToClipNoAA": proj, "ClipToView": unproj, "TranslatedWorldToClip": clip, "RelativeWorldToClip": clip,
            "WorldToClip": clip, "PrevTranslatedWorldToClip": clip, "PrevViewToClip": proj, "PrevClipToView": unproj,
            "ClipToTranslatedWorld": _mat_mul(unproj, from_view), "ClipToRelativeWorld": _mat_mul(unproj, from_view),
            "PrevTranslatedWorldToView": to_view, "PrevViewToTranslatedWorld": from_view}


NEAR_PLANE = 10.0
CAMERA = _stand_in_camera()


def view_value(sh, off, as_int):
    v44, v58 = _views()
    if off in EXTRA44:
        name, rel = EXTRA44[off], 0
    else:
        best = max((r for r in v44 if r[0] <= off), key=lambda r: r[0], default=None)
        if best is None:
            return 0
        name, rel = best[1], off - best[0]
    ty = v58.get(name)
    if ty is None or rel // 4 >= SIZE.get(ty, 1):
        return 0
    k = rel // 4
    v = _view_member(sh, name, k)
    if as_int:
        if ty.startswith(("int", "uint")):
            return int(v) if not isinstance(v, E) else sh.as_uint(v, name)
        return _bits(v) if not isinstance(v, E) else sh.g.mk("asuint", v, fake=0)
    return v


def _view_member(sh, name, k):
    if name in ("PreExposure", "OneOverPreExposure"):
        return 1.0
    if name == "MaterialMaxEmissiveValue":
        return 65504.0
    if name in OVERRIDES:
        v = OVERRIDES[name]
        return v[k] if k < len(v) else 0.0
    if name in IDENTITY:
        return 1.0 if k // 4 == k % 4 else 0.0
    if getattr(sh, "camera_relative", False):
        # the depth pass works in translated world (from the camera), as UE does: PreViewTranslation = -camera
        if name in ("PreViewTranslationLow", "PrevPreViewTranslationLow", "RelativePreViewTranslationTO",
                    "RelativePrevPreViewTranslationTO"):
            return sh.op("neg", sh.leaf(("cam", k), 0.0)) if k < 3 else 0.0
        if name in ("TranslatedWorldCameraOrigin", "TranslatedWorldViewOrigin", "PrevTranslatedWorldCameraOrigin"):
            return 0.0
        if name in ("RelativeWorldCameraOriginTO", "RelativeWorldViewOriginTO", "PrevRelativeWorldCameraOriginTO",
                    "PrevRelativeWorldViewOriginTO"):
            return sh.leaf(("cam", k), 0.0) if k < 3 else 0.0
    if name in CAMERA:
        sh.notes.append("camera read as a fixed stand-in")
        return CAMERA[name][k // 4][k % 4]
    if name == "NearPlane":
        return NEAR_PLANE
    if any(name.startswith(z) for z in ZERO_OK):
        return 0.0
    if name in ("WorldCameraOrigin", "TranslatedWorldCameraOrigin", "WorldViewOrigin", "TranslatedWorldViewOrigin",
                "RelativeWorldCameraOrigin", "RelativeWorldViewOrigin"):
        return sh.leaf(("cam", k), 0.0) if k < 3 else 0.0
    if name in ("GameTime", "RealTime", "Time"):
        return sh.leaf(("time",), 0.0)
    if name in ("ViewSizeAndInvSize", "BufferSizeAndInvSize"):
        return [1920.0, 1080.0, 1 / 1920.0, 1 / 1080.0][k]
    if name == "ViewRectMin":
        return 0.0
    if name in ("ViewForward", "ViewUp", "ViewRight"):
        sh.notes.append("camera axes read as fixed")
        return {"ViewForward": (1.0, 0.0, 0.0), "ViewRight": (0.0, 1.0, 0.0), "ViewUp": (0.0, 0.0, 1.0)}[name][k] if k < 3 else 0.0
    if name in ("FrameNumber", "StateFrameIndex", "StateFrameIndexMod8", "TemporalAAParams"):
        return 0
    sh.notes.append("View.%s read as 0" % name)
    return 0.0


# ------------------------------------------------------------------------------------------------ material buffer
def material_buffer(hints, scalars, vectors):
    """The material's uniform buffer, in floats: its parameters (the instance's values over the master's defaults)
    at the evaluations' offsets, then the Preshader2 program."""
    size = int(hints.get("buffer_floats") or 0)
    ops = preshader2.decode(bytes.fromhex(hints.get("preshader2") or ""))
    span = preshader2.span(ops, size) if size else 4
    buf = [0.0] * (span + 8)
    for e, default in zip(hints.get("evaluations") or [], hints.get("param_defaults") or []):
        name, off, count = e.get("param"), int(e["offset"]), int(e["count"])
        if not name or name == "SelectionColor" or count < 1:
            continue
        if len(default) > 1:
            value = vectors.get(name, default)
        else:
            value = [scalars[name]] if name in scalars else default
        value = list(value) + [0.0] * 4
        for k in range(count):
            buf[off + k] = float(value[k])
    preshader2.evaluate(ops, buf)
    return buf
