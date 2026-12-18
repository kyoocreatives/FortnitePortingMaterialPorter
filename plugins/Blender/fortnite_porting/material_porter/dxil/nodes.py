"""A compiled shader's surface expressions (dxil_surface) as Blender nodes, through the graph translator and the
material's env (world position, UVs, vertex colour, custom data, time: the same nodes exact materials use).

Every expression is one float: a Math node per operation, after the translator's constant folding and reuse."""
import math

from ..ue_graph.core import Val
from .dxil_eval import E

MATH = {"add": 'ADD', "sub": 'SUBTRACT', "mul": 'MULTIPLY', "div": 'DIVIDE', "min": 'MINIMUM', "max": 'MAXIMUM',
        "mad": 'MULTIPLY_ADD', "frac": 'FRACT', "rsqrt": 'INVERSE_SQRT', "sqrt": 'SQRT', "abs": 'ABSOLUTE',
        "floor": 'FLOOR', "ceil": 'CEIL', "round": 'ROUND', "trunc": 'TRUNC', "sin": 'SINE', "cos": 'COSINE',
        "tan": 'TANGENT', "asin": 'ARCSINE', "acos": 'ARCCOSINE', "atan": 'ARCTANGENT', "fmod": 'MODULO',
        "lt": 'LESS_THAN', "gt": 'GREATER_THAN'}


class Builder:
    def __init__(self, tr, env, textures, notes):
        """textures: {t register: (texture path, kind)} of the material's own textures."""
        self.tr, self.env, self.textures, self.notes = tr, env, textures, notes
        self.memo = {}
        self.samples = {}
        self.leaves = {}

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def c(self, x):
        x = float(x)
        if not math.isfinite(x):
            # a value folded from a buffer read as zeros (0 / 0): Blender would carry the NaN to the pixel, black
            if "a constant folded to NaN or infinity reads as 0" not in self.notes:
                self.notes.append("a constant folded to NaN or infinity reads as 0")
            x = 0.0
        return self.tr.const(x)

    # ------------------------------------------------------------ values
    def val(self, x):
        """The Val (width 1) of an expression or a constant."""
        if not isinstance(x, E):
            return self.c(x)
        # children first, without recursion (graphs run hundreds of nodes deep)
        stack = [x]
        while stack:
            e = stack[-1]
            if id(e) in self.memo:
                stack.pop()
                continue
            todo = [a for a in self._inputs(e) if isinstance(a, E) and id(a) not in self.memo]
            if todo:
                stack.extend(todo)
                continue
            stack.pop()
            self.memo[id(e)] = self._make(e)
        return self.memo[id(x)]

    def _inputs(self, e):
        if e.op in ("leaf", "asuint", "ftoi"):
            return ()
        if e.op == "sample":
            return e.a[2:]
        return e.a

    def _make(self, e):
        tr, op = self.tr, e.op
        if op == "leaf":
            return self.leaf(e.a[0])
        if op in ("asuint", "ftoi"):
            self.note("integer conversions of per-pixel values kept at one value")
            return self.c(e.fake if isinstance(e.fake, (int, float)) else 0.0)
        if op == "comp":
            return self.sample(e.a[0])[e.a[1]]
        if op == "sample":
            return self.c(0.0)          # read through its comp nodes
        a = [self.memo[id(x)] if isinstance(x, E) else self.c(x) for x in e.a]
        if op in MATH:
            return tr.math(MATH[op], *a)
        if op == "neg":
            return tr.math('MULTIPLY', a[0], self.c(-1.0))
        if op == "sat":
            return tr.clamp(a[0], self.c(0.0), self.c(1.0))
        if op == "exp2":
            return tr.math('POWER', self.c(2.0), a[0])
        if op == "log2":
            # Blender's log of 0 is 0, the GPU's -inf: pow(0, k) as exp2(k * log2(0)) would give 1, not 0
            return tr.math('LOGARITHM', tr.math('MAXIMUM', a[0], self.c(1e-30)), self.c(2.0))
        if op == "le":
            return tr.math('SUBTRACT', self.c(1.0), tr.math('GREATER_THAN', a[0], a[1]))
        if op == "ge":
            return tr.math('SUBTRACT', self.c(1.0), tr.math('LESS_THAN', a[0], a[1]))
        if op == "eq":
            return tr.math('COMPARE', a[0], a[1], self.c(0.0))
        if op == "ne":
            return tr.math('SUBTRACT', self.c(1.0), tr.math('COMPARE', a[0], a[1], self.c(0.0)))
        if op in ("band", "bor", "bnot"):
            # on conditions (0 or 1); a bit mask on a per-pixel value is kept at its value in the made-up scene
            consts = [x for x in e.a if not isinstance(x, E)]
            if any(float(k) not in (0.0, 1.0) and int(k) & 0xFFFFFFFF != 0xFFFFFFFF for k in consts):
                self.note("bit operations on per-pixel values kept at one value")
                return self.c(e.fake if isinstance(e.fake, (int, float)) else 0.0)
            if op == "bnot":
                return tr.math('SUBTRACT', self.c(1.0), a[0])
            if any(not isinstance(x, E) and int(x) & 0xFFFFFFFF == 0xFFFFFFFF for x in e.a):
                # x & ~0 is x, x | ~0 is ~0
                other = a[0] if isinstance(e.a[0], E) else a[1]
                return other if op == "band" else self.c(1.0)
            return tr.math('MULTIPLY' if op == "band" else 'MAXIMUM', a[0], a[1])
        if op == "sel":
            return tr.lerp(a[2], a[1], a[0], label="select")
        self.note("operation %s read as 0" % op)
        return self.c(0.0)

    # ------------------------------------------------------------ textures
    def sample(self, s):
        """[r, g, b, a] Vals of a texture read."""
        if id(s) in self.samples:
            return self.samples[id(s)]
        tr = self.tr
        reg, dim = s.a[0], s.a[1]
        coords = [self.memo[id(x)] if isinstance(x, E) else self.c(x) for x in s.a[2:]]
        hit = self.textures.get(reg)
        if hit is None or dim not in ("2d", "2darray"):
            # the pass's own textures (lighting, noise) or kinds not sampled here: as black
            if hit is None:
                self.note("textures of the render pass read as 0")
            else:
                self.note("%s textures read as 0 (%s)" % (dim, hit[0].rsplit("/", 1)[-1]))
            out = [self.c(0.0)] * 3 + [self.c(1.0)]
            self.samples[id(s)] = out
            return out
        path = hit[0]
        n = tr.node("ShaderNodeTexImage", path.rsplit("/", 1)[-1].split(".")[0])
        n.interpolation = 'Linear'
        n.image = self.env.texture(path, "")
        if self.env.texture_address(path)[0] == "Clamp":
            n.extension = 'EXTEND'
        u, v = coords[0], coords[1]
        # UE's V runs down
        vec = tr.combine([u, tr.math('SUBTRACT', self.c(1.0), v)])
        tr.link(vec, n.inputs["Vector"])
        rgb = Val(n.outputs["Color"], 3)
        out = tr.comps(rgb) + [Val(n.outputs["Alpha"], 1)]
        self.samples[id(s)] = out
        return out

    # ------------------------------------------------------------ mesh and world
    def leaf(self, key):
        if key in self.leaves:
            return self.leaves[key]
        v = self._leaf(key)
        self.leaves[key] = v
        return v

    def _vec(self, key, make):
        k = ("vec",) + key
        if k not in self.leaves:
            self.leaves[k] = self.tr.comps(make())
        return self.leaves[k]

    def _ue_dir(self, sock):
        return self.env._ue(Val(sock, 3))

    def _transform(self, axis, to_world):
        """A UE axis (0-2) of one space, in the other: object -> world (LocalToWorld's row) or back (WorldToLocal's)."""
        tr = self.tr
        d = [0.0, 0.0, 0.0]
        d[axis] = -1.0 if axis == 1 else 1.0        # UE Y is Blender -Y
        n = tr.node("ShaderNodeVectorTransform", "UE axis %d %s" % (axis, "to world" if to_world else "to object"),
                    vector_type='VECTOR', convert_from='OBJECT' if to_world else 'WORLD',
                    convert_to='WORLD' if to_world else 'OBJECT')
        n.inputs[0].default_value = d
        return self._ue_dir(n.outputs[0])

    def _screen_steps(self):
        """Two unit vectors in the face's plane (UE space) whose cross product is its true normal: the world
        position's screen derivatives, up to the length of a pixel."""
        tr = self.tr
        n = self._ue_dir(self.env._geo().outputs["True Normal"])
        u = tr.vmath('NORMALIZE', tr.vmath('CROSS_PRODUCT', n, tr.const((0.267, 0.535, 0.802), 3), out_w=3), out_w=3)
        return u, tr.vmath('CROSS_PRODUCT', n, u, out_w=3)

    def _leaf(self, key):
        env, tr, kind = self.env, self.tr, key[0]
        if kind == "wp":
            return self._vec(("wp",), lambda: env.world_position())[key[1]]
        if kind == "cam":
            return self._vec(("cam",), lambda: env.camera_position())[key[1]]
        if kind == "objpos":
            return self._vec(("objpos",), lambda: env.actor_position())[key[1]]
        if kind == "lpos":
            return self._vec(("lpos",), lambda: env.local_position())[key[1]]
        if kind == "normal":
            return self._vec(("normal",), lambda: self._ue_dir(env._geo().outputs["Normal"]))[key[1]]
        if kind == "piccount":
            # the instance's count of custom data floats (instances.py, placement.py), 0 on other objects
            def count():
                with tr.at("Parameters"):
                    n = tr.node("ShaderNodeAttribute", "mp_pic")
                n.attribute_type = 'INSTANCER'
                n.attribute_name = "mp_pic"
                return Val(n.outputs["Fac"], 1)
            return env.once("attr mp_pic", count)
        if kind in ("dpdx", "dpdy"):
            return self._vec(("deriv", kind), lambda: self._screen_steps()[kind == "dpdy"])[key[1]]
        if kind == "tangent":
            def tangent():
                n = tr.node("ShaderNodeTangent", "tangent", direction_type='UV_MAP')
                n.uv_map = "UV0"
                return self._ue_dir(n.outputs[0])
            return self._vec(("tangent",), tangent)[key[1]]
        if kind == "vcol":
            rgb, a = env.vertex_color()
            return a if key[1] == 3 else self._vec(("vcol",), lambda: rgb)[key[1]]
        if kind == "uv":
            return self._vec(("uv", key[1]), lambda: env.uv(key[1]))[key[2]]
        if kind == "time":
            return env.time()
        if kind == "random":
            n = env.once("object info", lambda: tr.node("ShaderNodeObjectInfo", "object info"))
            return Val(n.outputs["Random"], 1)
        if kind == "xform":
            return self._vec(("xform", key[1]), lambda: self._transform(key[1], True))[key[2]]
        if kind == "ixform":
            # WorldToLocal's row r: where world axis r lands in the object, a column of the inverse
            return self._vec(("ixform", key[1]), lambda: self._transform(key[1], False))[key[2]]
        if kind == "objscale":
            if key[1] == 3:
                return tr.math('MAXIMUM', tr.math('MAXIMUM', self.leaf(("objscale", 0)), self.leaf(("objscale", 1))),
                               self.leaf(("objscale", 2)))
            row = tr.combine([self.leaf(("xform", key[1], c)) for c in range(3)])
            return tr.vmath('LENGTH', row)
        if kind in ("lbmin", "lbmax", "pbmin", "pbmax"):
            lo, hi = env.local_bounds() if kind[0] == "l" else env.preskinned_bounds()
            return self._vec((kind,), lambda: hi if kind.endswith("max") else lo)[key[1]]
        if kind == "objbounds":
            # UE's ObjectBounds: the world box's half size, the object's box times its scale on that axis
            half = tr.math('MULTIPLY', tr.math('SUBTRACT', self.leaf(("lbmax", key[1])), self.leaf(("lbmin", key[1]))), self.c(0.5))
            return tr.math('MULTIPLY', half, self.leaf(("objscale", key[1])))
        if kind == "cpd":
            return env.primitive_data(self.c(0.0), key[1], 1)
        if kind == "pic":
            return env.instance_data(self.c(0.0), key[1], 1)
        self.note("shader input %s read as 0" % (key,))
        return self.c(0.0)
