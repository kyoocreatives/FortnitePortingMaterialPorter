"""Substrate BSDFs as Material Attributes, by UE's legacy conversion (Substrate.ush SubstrateConvertToDBuffer,
SubstrateLegacyConversion.ush read backwards). A Substrate value is an Attrs, so Selects, switches, function
outputs and the root carry it as they carry Material Attributes."""

from .core import ATTRIBUTE_WIDTH, Attrs, MapAttrs, SHADING_MODELS, T, Val, inner_path, linked

# what a Substrate root's FrontMaterial gives; the root's own pins give the rest (WPO, opacity mask, AO...)
FRONT_ATTRIBUTES = {"BaseColor", "Metallic", "Specular", "Roughness", "Anisotropy", "EmissiveColor", "Opacity",
                    "Normal", "Tangent", "SubsurfaceColor", "ClearCoat", "ClearCoatRoughness", "ShadingModel"}


def front_material(pins):
    """The root's FrontMaterial as an input ref, or None. The dump writes it as a bare Expression."""
    ref = pins.get("FrontMaterial")
    name = inner_path(str(((ref or {}).get("Expression") or {}).get("ObjectName", ""))).split(":")[-1]
    if not name:
        return None
    return dict(ref, ExpressionName=name, OutputIndex=ref.get("OutputIndex") or 0)


class SubstrateMixin:
    def evaluate_substrate(self, g, x, t, out, scope, p, P):
        if t == "SubstrateSlabBSDF":
            return Val(Attrs(None, self.slab(g, p, scope)), 0)
        if t == "SubstrateEyeBSDF":
            return Val(Attrs(None, self.eye(g, p, scope)), 0)
        if t == "SubstrateMetalnessToDiffuseAlbedoF0":
            base, spec, metal = self.metalness(g, p, scope)
            if out == 0:
                return self.binop('MULTIPLY', base, self.math('SUBTRACT', self.const(1.0), metal), label="diffuse albedo")
            return self.lerp(self.const(0.08 * spec.s, 3) if spec.const else
                             self.as3(self.math('MULTIPLY', spec, self.const(0.08))), base, metal, label="F0")
        if t == "SubstrateSelect":
            return self.substrate_select(g, p, scope)
        if t == "SubstrateConvertMaterialAttributes":
            base = self.attrs(g, p.get("MaterialAttributes"), scope)
            sm = str(p.get("ShadingModelOverride", "MSM_DefaultLit")).split("::")[-1]
            if sm not in SHADING_MODELS:
                return Val(base, 0)     # MSM_FromMaterialExpression: the attributes' own
            return Val(Attrs(base, {"ShadingModel": lambda: self.const(float(SHADING_MODELS.index(sm)))}), 0)
        return None

    def _pins(self, g, p, scope, pins):
        """{attribute: thunk} for the linked BSDF pins in `pins` ({pin: attribute})."""
        def read(ref, a):
            v = self.input(g, ref, scope, None)
            return self.mask(v, [0]) if ATTRIBUTE_WIDTH.get(a) == 1 and v.w > 1 else v
        return {a: self.deferred(lambda ref=p[pin], a=a: read(ref, a))
                for pin, a in pins.items() if linked(p.get(pin))}

    def metalness(self, g, p, scope):
        """A MetalnessToDiffuseAlbedoF0's inputs: BaseColor (3), Specular, saturate(Metallic); UE's defaults unlinked."""
        base = self.as3(self.input(g, p.get("BaseColor"), scope, self.const(0.18, 3)))
        spec = self.mask(self.input(g, p.get("Specular"), scope, self.const(0.5)), [0])
        metal = self.saturate(self.mask(self.input(g, p.get("Metallic"), scope, self.const(0.0)), [0]))
        return base, spec, metal

    def slab(self, g, p, scope):
        thunks = self._pins(g, p, scope, {"Roughness": "Roughness", "EmissiveColor": "EmissiveColor",
                                          "Normal": "Normal", "Tangent": "Tangent", "Anisotropy": "Anisotropy",
                                          # a skin profile's amount: legacy Subsurface Profile sets MFPScale = Opacity
                                          "SSSMFPScale": "Opacity"})
        da, f0 = p.get("DiffuseAlbedo"), p.get("F0")
        helper = g.by.get(g.key(da)) if linked(da) and linked(f0) and g.key(da) == g.key(f0) else None
        if helper is not None and T(helper) == "SubstrateMetalnessToDiffuseAlbedoF0" \
                and (da.get("OutputIndex") or 0) == 0 and f0.get("OutputIndex") == 1:
            # both from one MetalnessToDiffuseAlbedoF0: its own inputs, exactly (the F0 route below loses dark metals)
            hp, parts = helper.get("Properties") or {}, []

            def part(i):
                if not parts:
                    parts.extend(self.metalness(g, hp, scope))
                return parts[i]
            thunks["BaseColor"] = self.deferred(lambda: part(0))
            thunks["Specular"] = self.deferred(lambda: part(1))
            thunks["Metallic"] = self.deferred(lambda: part(2))
            return thunks
        memo = {}

        def legacy(name):
            # SubstrateConvertToDBuffer: Metallic = F0RGBToMetallic(F0), Specular = F0RGBToDielectricSpecular(F0),
            # BaseColor = lerp(DiffuseAlbedo, F0, Metallic)
            if not memo:
                d = self.as3(self.input(g, da, scope, self.const(0.18, 3)))
                f = self.as3(self.input(g, f0, scope, self.const(0.04, 3)))
                r, gr, b = self.comps(f)
                top = self.math('MAXIMUM', self.math('MAXIMUM', r, gr), b, label="max3(F0)")
                metal = self.math('MULTIPLY', self.math('SUBTRACT', top, self.const(0.08)), self.const(1 / 0.32),
                                  clamp=True, label="F0 to metallic")
                memo.update(Metallic=metal, BaseColor=self.lerp(d, f, metal, label="base color"),
                            Specular=self.math('DIVIDE', top, self.const(0.08), clamp=True, label="F0 to specular"))
            return memo[name]
        for name in ("BaseColor", "Specular", "Metallic"):
            thunks[name] = self.deferred(lambda name=name: legacy(name))
        return thunks

    def eye(self, g, p, scope):
        # the legacy Eye model's attributes (SubstrateLegacyConversion.ush: IrisMask = ClearCoat,
        # IrisDistance = ClearCoatRoughness, the cornea's normal = Normal)
        thunks = self._pins(g, p, scope, {"DiffuseColor": "BaseColor", "Roughness": "Roughness",
                                          "CorneaNormal": "Normal", "EmissiveColor": "EmissiveColor",
                                          "IrisMask": "ClearCoat", "IrisDistance": "ClearCoatRoughness"})
        thunks.setdefault("BaseColor", lambda: self.const(0.0, 3))
        thunks["ShadingModel"] = lambda: self.const(float(SHADING_MODELS.index("MSM_Eye")))
        return thunks

    def substrate_select(self, g, p, scope):
        """B where SelectValue > 0.5 (UE's Threshold), else A."""
        a, b = self.attrs(g, p.get("A"), scope), self.attrs(g, p.get("B"), scope)
        sel = self.mask(self.input(g, p.get("SelectValue"), scope, self.const(0.0)), [0])
        if sel.const:
            return Val(b if sel.s > 0.5 else a, 0)
        cond = []

        def pick(x, y):
            if not cond:
                cond.append(self.math('GREATER_THAN', sel, self.const(0.5), label="substrate select"))
            return self.select(cond[0], x, y, label="substrate select")
        return Val(MapAttrs(self, pick, [a, b]), 0)
