"""LEGO's analytic studs (Juno_CommonPart_Analytic): a common part's box is ray traced against the stud it stands
for. Each Custom node's HLSL is rebuilt branch-free: its ifs become selects, in the snippet's order."""

import math

from .core import Val


class StudsMixin:
    def _not(self, a):
        return self.binop('SUBTRACT', self.const(1.0), a)

    def _ge(self, a, b):
        return self._not(self.math('LESS_THAN', a, b))

    def _eq(self, a, k):
        # integers only (indices floored first)
        return self.math('COMPARE', a, self.const(float(k)), self.const(0.5))

    def _f(self, ins, key):
        return self.mask(self._in(ins, key), [0])

    @staticmethod
    def _cp_description(c):
        """CommonPartsIdToDescription for a known index: (Height, Radius, InnerRadius, QuadrantId)."""
        frac = lambda x: x - math.floor(x)
        if 8 <= c <= 17:
            inner = 0.1575 if c == 8 else (0.1575 if frac(c / 2) != 0 else 0.0) if c > 9 else 0.0
            return 0.18, 0.25, inner, float(int((c - 8) * 0.5)) if c > 9 else 0.0
        if c < 22:
            return (-0.21 if c < 20 else -0.85), 0.1575, (0.075 if frac(c / 2) == 0 else 0.0), 0.0
        return (-0.21 if c == 22 else -0.85 if c == 23 else -2.735), 0.34, 0.22, 0.0

    def custom_cp_description(self, ins, p):
        # CPIndex (EAtomCommonPartType) -> the part's height (return), Radius, InnerRadius, QuadrantId
        out = min(getattr(self, "custom_out", 0), 3)
        c = self.math('FLOOR', self.binop('ADD', self._f(ins, "In"), self.const(0.1)))
        if c.const:
            return self.const(self._cp_description(float(c.s))[out])
        knob = self.binop('MULTIPLY', self._ge(c, self.const(8.0)), self._not(self.math('GREATER_THAN', c, self.const(17.0))))
        small = self.binop('MULTIPLY', self._not(knob), self.math('LESS_THAN', c, self.const(22.0)))
        odd = self.math('GREATER_THAN', self.math('FRACT', self.binop('DIVIDE', c, self.const(2.0))), self.const(0.0))
        past9 = self.math('GREATER_THAN', c, self.const(9.0))

        def piece(a, b, rest):
            return self.select(knob, self.select(small, rest, b), a)
        if out == 0:
            big = self.select(self._eq(c, 22), self.select(self._eq(c, 23), self.const(-2.735), self.const(-0.85)),
                              self.const(-0.21))
            return piece(self.const(0.18), self.select(self.math('LESS_THAN', c, self.const(20.0)),
                                                       self.const(-0.85), self.const(-0.21)), big)
        if out == 1:
            return piece(self.const(0.25), self.const(0.1575), self.const(0.34))
        if out == 2:
            knob_inner = self.select(self._eq(c, 8), self.binop('MULTIPLY', past9, self.binop('MULTIPLY', odd, self.const(0.1575))),
                                     self.const(0.1575))
            return piece(knob_inner, self.binop('MULTIPLY', self._not(odd), self.const(0.075)), self.const(0.22))
        quadrant = self.math('FLOOR', self.binop('MULTIPLY', self.binop('SUBTRACT', c, self.const(8.0)), self.const(0.5)))
        return self.binop('MULTIPLY', self.binop('MULTIPLY', knob, past9), quadrant)

    def custom_quadrant_offset(self, ins, p):
        # QuadrantToOffset: Scale * (+-X +-Y by quadrant 1..4) * saturate(Quadrant)
        q = self.math('FLOOR', self.binop('ADD', self._f(ins, "QuadrantIndex"), self.const(0.5)))
        sign = lambda sel: self.binop('SUBTRACT', self.binop('MULTIPLY', sel, self.const(2.0)), self.const(1.0))
        ys = sign(self.binop('MAXIMUM', self._eq(q, 2), self._eq(q, 3)))
        xs = sign(self.binop('MAXIMUM', self._eq(q, 1), self._eq(q, 2)))
        val = self.vmath('ADD', self.vmath('SCALE', self.as3(self._in(ins, "Y")), ys),
                         self.vmath('SCALE', self.as3(self._in(ins, "X")), xs), out_w=3)
        return self.vmath('SCALE', val, self.binop('MULTIPLY', self._f(ins, "Scale"), self.saturate(q)))

    def custom_stud_ray(self, ins, p):
        # Ray Intersection: a capped tube (outer ring, inner ring, cap, a corner's cut plane); the latest t
        # along the ray wins. Returns the hit point; Normal, Opacity, LogoOpacity
        out = min(getattr(self, "custom_out", 0), 3)
        v3 = lambda k: self.as3(self._in(ins, k))
        dot = lambda a, b: self.vmath('DOT_PRODUCT', a, b)
        mul, add, sub = (lambda a, b: self.binop('MULTIPLY', a, b)), (lambda a, b: self.binop('ADD', a, b)), \
            (lambda a, b: self.binop('SUBTRACT', a, b))
        scale = lambda v, s: self.vmath('SCALE', v, s)
        ro, rd, a = v3("RayOrigin"), v3("RayDirection"), v3("Origin")
        r0, r1 = self._f(ins, "Radius"), self._f(ins, "InnerRadius")
        po = v3("PlaneOffset")
        two = self._not(self.math('COMPARE', self._f(ins, "TwoSided"), self.const(0.0), self.const(0.0)))
        ba, oc = self.vmath('SUBTRACT', v3("Top"), a), self.vmath('SUBTRACT', ro, a)
        baba, bard, baoc = dot(ba, ba), dot(ba, rd), dot(ba, oc)
        k2 = sub(baba, mul(bard, bard))
        k1 = sub(mul(baba, dot(oc, rd)), mul(baoc, bard))
        y_in = lambda t: (lambda y: mul(self.math('GREATER_THAN', y, self.const(0.0)), self.math('LESS_THAN', y, baba)))(
            add(baoc, mul(t, bard)))
        hits = []      # (valid, t, id) in the snippet's order

        def ring(r, gate):
            k0 = sub(sub(mul(baba, dot(oc, oc)), mul(baoc, baoc)), mul(mul(r, r), baba))
            h = sub(mul(k1, k1), mul(k2, k0))
            ok = mul(gate, self._ge(h, self.const(0.0)))
            return ok, mul(self.math('SQRT', self.binop('MAXIMUM', h, self.const(0.0))), ok)
        ok_o, h_out = ring(r0, self.const(1.0))
        neg_k1 = self.binop('MULTIPLY', k1, self.const(-1.0))
        t_plus, t_minus = self.divide(add(neg_k1, h_out), k2), self.divide(sub(neg_k1, h_out), k2)
        hits += [(mul(ok_o, y_in(t_plus)), t_plus, 0.0), (mul(mul(ok_o, two), y_in(t_minus)), t_minus, 0.0)]
        ok_i, h_in = ring(r1, self.math('GREATER_THAN', r1, self.const(0.0)))
        ti_minus, ti_plus = self.divide(sub(neg_k1, h_in), k2), self.divide(add(neg_k1, h_in), k2)
        hits += [(mul(ok_i, y_in(ti_minus)), ti_minus, 1.0), (mul(mul(ok_i, two), y_in(ti_plus)), ti_plus, 1.0)]
        t_cap = self.divide(sub(baba, baoc), bard)
        h_cap = self.math('ABSOLUTE', add(k1, mul(k2, t_cap)))
        cap_ok = mul(mul(self._ge(h_cap, h_in), self._not(self.math('GREATER_THAN', h_cap, h_out))),
                     self.binop('MAXIMUM', two, self.math('GREATER_THAN', bard, self.const(0.0))))
        hits.append((cap_ok, t_cap, 2.0))
        hit, t_min, any_ = self.const(-1.0), self.const(0.0), self.const(0.0)
        for ok, t, ident in hits:
            take = mul(ok, self.binop('MAXIMUM', self._not(any_), self.math('GREATER_THAN', t, t_min)))
            t_min, hit = self.select(take, t_min, t), self.select(take, hit, self.const(ident))
            any_ = self.binop('MAXIMUM', any_, ok)
        # the corner plane: a ring or cap hit past it moves to the plane, or misses
        has_plane = self.math('GREATER_THAN', dot(self.vmath('ABSOLUTE', po), self.const((1.0, 1.0, 1.0), 3)), self.const(0.0))
        p0 = self.vmath('ADD', a, po)
        past = self.math('GREATER_THAN', dot(self.vmath('SUBTRACT', self.vmath('ADD', ro, scale(rd, t_min)), p0), po),
                         self.const(0.0))
        cut = mul(mul(has_plane, self.binop('MAXIMUM', self._eq(hit, 0), self._eq(hit, 2))), past)
        t_pl = self.divide(self.binop('MULTIPLY', dot(self.vmath('SUBTRACT', ro, p0), po), self.const(-1.0)), dot(rd, po))
        pl_ok = mul(mul(self.math('LESS_THAN', t_pl, self.const(0.0)), y_in(t_pl)),
                    self._not(self.math('GREATER_THAN', self.math('ABSOLUTE', add(k1, mul(k2, t_pl))), h_out)))
        hit = self.select(cut, hit, self.select(pl_ok, self.const(-1.0), self.const(3.0)))
        t_min = self.select(mul(cut, pl_ok), t_min, t_pl)
        opacity = mul(self._not(self._eq(hit, -1)), self._not(self.math('COMPARE', baba, self.const(0.0), self.const(0.0))))
        if out == 2:
            return opacity
        if out == 3:
            return mul(mul(opacity, self._eq(hit, 2)), self._f(ins, "ShowLogo"))
        if out == 0:
            return self.select(opacity, v3("WorldPosition"), self.vmath('ADD', ro, scale(rd, t_min)))
        y = add(baoc, mul(t_min, bard))
        yn = self.divide(y, baba)
        axis = scale(ba, self.divide(self.const(1.0), baba))
        on_axis = self.vmath('SUBTRACT', self.vmath('ADD', oc, scale(rd, t_min)), scale(ba, yn))
        ends = lambda n: self.lerp(self.lerp(axis, n, self.smoothstep(self.const(0.0), self.const(0.2), yn)), axis,
                                   self.smoothstep(self.const(0.8), self.const(1.0), yn))
        ring_n = ends(scale(on_axis, self.divide(self.const(1.0), self.select(self._eq(hit, 0), mul(r1, self.const(-1.0)), r0))))
        h_pl = self.math('ABSOLUTE', add(k1, mul(k2, t_min)))
        plane_n = ends(self.lerp(self.vmath('NORMALIZE', po), scale(on_axis, self.divide(self.const(1.0), r0)),
                                 self.smoothstep(self.const(0.9), self.const(1.0), self.divide(h_pl, h_out))))
        n = self.select(self._eq(hit, 3), self.select(self._eq(hit, 2), ring_n, axis), plane_n)
        return self.select(opacity, self.const((0.0, 0.0, 1.0), 3), n)

    def custom_determinant_sign(self, ins, p):
        # In * the sign of the object's local-to-world determinant (-1 when mirrored)
        x, y, z = (self.transform(self.const(axis, 3), "local", "world") for axis in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))
        det = self.vmath('DOT_PRODUCT', self.vmath('CROSS_PRODUCT', x, y), z)
        sign = self.binop('SUBTRACT', self.binop('MULTIPLY', self._ge(det, self.const(0.0)), self.const(2.0)), self.const(1.0))
        return self.binop('MULTIPLY', self._in(ins, "In"), sign)

    def custom_multi_bump_logo(self, ins, p):
        # MultiBumpLogo: steps down the logo's height map along v (up to 8 steps), then its normal there, .yx
        opacity, steps, depth = self._f(ins, "Opacity"), self._f(ins, "Steps"), self._f(ins, "Depth")
        uv, v = self.mask(self._in(ins, "uv"), [0, 1]), self.mask(self._in(ins, "v"), [0, 1])
        bump, normal = self._tex_name(ins, "Bump"), self._tex_name(ins, "Normal")
        uv_out = uv
        for i in range(8):
            h = self.divide(self.binop('MULTIPLY', depth, self.const(float(i))), steps)
            cur = self.binop('ADD', uv, self.vmath('SCALE', v, self.binop('SUBTRACT', h, depth), out_w=2))
            if i == 0:
                uv_out = cur
                continue
            r = self.comps(Val(self.sample_node(bump, cur, "SAMPLERTYPE_Masks").outputs["Color"], 3))[0]
            intersect = self.binop('MULTIPLY', self.binop('MULTIPLY', self.binop('SUBTRACT', r, self.const(0.5)), self.const(2.0)), depth)
            take = self.binop('MULTIPLY', self.math('LESS_THAN', self.const(float(i)), steps), self.math('LESS_THAN', h, intersect))
            uv_out = self.select(take, uv_out, cur)
        n, _ = self.unpack_normal(self.sample_node(normal, uv_out, "SAMPLERTYPE_Normal"))
        x, y, z = self.comps(n)
        flat = self.const((0.0, 0.0, 1.0), 3)
        off = self.binop('MAXIMUM', self.math('COMPARE', steps, self.const(0.0), self.const(0.0)),
                         self.math('COMPARE', opacity, self.const(0.0), self.const(0.0)))
        return self.select(off, self.combine([y, x, z]), flat)
