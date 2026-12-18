"""An island master's compiled shader as a Blender material.

A UEFN island's masters are cooked without their editor graph, so there is no graph to translate; their compiled
base pass shaders are there. The app hands them over (shader-code: DXIL containers, the shader map's hints, the
resource tables); dxc disassembles them, dxil_surface evaluates the pixel shader's GBuffer outputs over a made-up
scene (mesh inputs, the instance's parameters, the view's settings left as expressions or values), and nodes.py
turns the result into Math nodes on the usual Principled assembly. Anything it can't follow (loops, lit
translucency, no dxc) leaves the material to the rules-based fallback."""
from . import binds
from .dxil_eval import E, Unsupported

# 1: GBuffer outputs of the base pass pixel shader as nodes
# 2: the object's bounds, emissive capped
# 3: GPUScene buffers found by the resource table (the vertex shader's sit on other registers)
# 4: a stand-in camera projection (screen-space materials read NaN from zeros)
# 5: screen derivatives by the chain rule (flat-shaded normals), no NaN constants
# 6: per-instance custom data falls back to the material's defaults on objects without it
# 7: a masked material's opacity mask from its depth pass
# 8: loops with a constant count unrolled
# 9: packed per-pixel bits read as 0 instead of falling back
# 10: depth-pass opacity mask off until it stops clipping solid materials
# 11: on again: the pixel's depth is its distance to the camera, COLOR1 is PerInstanceParams
# 12: compressed instance transforms, depth-pass SV_Position from the camera, vertex fetch without a material buffer
# 13: the depth pass in translated world: PreViewTranslation and the relative camera origin from the camera
# 14: a depth pass's mask textures found when it reads no material constant
# 15: the opacity mask ignores the game's fade near the camera
REVISION = 15
DEPTH_MASK = True
# brighter than any island glow measured (crystals ~20): what passes is a pass texture read as 0
EMISSIVE_MAX = 100.0


def _paths(code, entry):
    """{t register: (texture path, kind)} of the material's own textures, the instance's over the master's."""
    from .binds import material_buffer_index, material_textures
    from .dxil_eval import parse
    hints = code.get("shader") or {}
    chain = entry.get("textures") or {}
    sizes = parse(code["_ps"])[3]
    regs = material_textures(code.get("pixel_binds"), hints, material_buffer_index(code.get("pixel_binds"), sizes))
    regs.update(code.get("_extra_regs") or {})
    out = {}
    for reg, i in regs.items():
        t = hints["textures"][i]
        path = chain.get(t.get("param")) if t.get("param") else None
        out[reg] = (path or t.get("path") or "", t.get("kind") or "2D")
    return {r: v for r, v in out.items() if v[0]}


def _collections(app, code):
    colls = []
    for c in code.get("collections") or []:
        try:
            values = app.collection(c["path"])
        except Exception:
            values = {"scalars": {}, "vectors": {}}
        colls.append({"path": c["path"],
                      "scalars": [dict(s, value=(values.get("scalars") or {}).get(s["name"], 0.0)) for s in c.get("scalars") or []],
                      "vectors": [dict(v, value=(values.get("vectors") or {}).get(v["name"])) for v in c.get("vectors") or []]})
    return colls


def surface_of(entry, app, notes):
    """The pixel shader's surface for this material (dxil_surface.surface), or None with the reason in notes."""
    import base64
    from . import disasm
    from .dxil_surface import surface
    try:
        code = app.get("shader-code", entry["path"])
    except Exception as e:
        notes.append("no compiled shader: %s" % e)
        return None, None
    if not code.get("pixel"):
        notes.append("no compiled pixel shader")
        return None, None
    if not disasm.dxc():
        notes.append("compiled shader not read: dxc.exe not found (Windows SDK, or set MP_DXC)")
        return None, None
    ps = disasm.disassemble(base64.b64decode(code["pixel"]))
    vs = disasm.disassemble(base64.b64decode(code["vertex"])) if code.get("vertex") else None
    if not ps:
        notes.append("compiled shader not disassembled")
        return None, None
    code = dict(code, _ps=ps)
    try:
        surf = surface(ps, vs, code.get("shader") or {}, entry.get("scalars") or {}, entry.get("vectors") or {},
                       _collections(app, code),
                       scene_buffers=(binds.scene_buffers(code.get("pixel_binds")), binds.scene_buffers(code.get("vertex_binds"))))
    except Unsupported as e:
        notes.append("compiled shader not followed: %s" % e)
        return None, None
    except Exception as e:      # a shader the evaluator doesn't know yet: the fallback builds it
        notes.append("compiled shader not followed (%s: %s)" % (type(e).__name__, e))
        return None, None
    if DEPTH_MASK and not isinstance(surf.get("discard"), E) and code.get("depth"):
        code = _depth_mask(entry, app, code, surf, notes)
    return surf, code


def _depth_mask(entry, app, code, surf, notes):
    """A masked material clips in its depth pass (the base pass draws only where depth matched): its clip, with the
    depth pass's texture registers moved to the base pass's (or past them, for textures only the mask reads)."""
    import base64
    from . import disasm
    from .dxil_eval import parse
    from .dxil_surface import opacity_mask
    depth = code["depth"]
    ps = disasm.disassemble(base64.b64decode(depth["pixel"]))
    if not ps or "dx.op.discard" not in ps:
        return code
    vs = disasm.disassemble(base64.b64decode(depth["vertex"])) if depth.get("vertex") else None
    hints = code.get("shader") or {}
    try:
        clip, more = opacity_mask(ps, vs, hints, entry.get("scalars") or {}, entry.get("vectors") or {}, _collections(app, code),
                                  scene_buffers=(binds.scene_buffers(depth.get("pixel_binds")), binds.scene_buffers(depth.get("vertex_binds"))))
    except Exception as e:
        notes.append("opacity mask not followed (%s: %s)" % (type(e).__name__, e))
        return code
    base_sizes, depth_sizes = parse(code["_ps"])[3], parse(ps)[3]
    base = binds.material_textures(code.get("pixel_binds"), hints, binds.material_buffer_index(code.get("pixel_binds"), base_sizes))
    own = binds.material_textures(depth.get("pixel_binds"), hints, binds.material_buffer_index(depth.get("pixel_binds"), depth_sizes))
    at = {i: r for r, i in base.items()}
    extra, moved = {}, {}
    for r, i in own.items():
        if i in at:
            moved[r] = at[i]
        else:
            moved[r] = 1000 + r
            extra[1000 + r] = i
    surf["discard"] = _move_samples(surf["graph"], clip, moved)
    surf["notes"] = sorted(set(surf["notes"]) | set(more) | {"opacity mask read from the depth pass"})
    return dict(code, _extra_regs=extra)


def _move_samples(g, e, moved):
    """e rebuilt in graph g, its texture reads on the registers `moved` gives."""
    memo = {}

    def go(x):
        if not isinstance(x, E):
            return x
        if id(x) in memo:
            return memo[id(x)]
        args = [go(a) for a in x.a]
        if x.op == "sample":
            args[0] = moved.get(x.a[0], 2000 + x.a[0])      # a register of no material texture: read as 0
        r = g.mk(x.op, *args, fake=x.fake)
        memo[id(x)] = r
        return r
    return go(e)


def build(entry, app, objects, env_cls, settings, keys):
    """(material, notes) from the compiled shader, or None (notes say why) for the fallback to build."""
    import bpy
    from .. import layout
    from ..build import LAZY_LAYOUT, KEY_LAYOUT, TRANSLUCENT, MODULATE, assemble, ensure_layout_timer
    from ..ue_graph import Translator, merge_duplicates
    from .dxil_eval import E
    from .nodes import Builder
    prefix, key_path, key_rev, revision, key_variant = keys
    why = []
    surf, code = surface_of(entry, app, why)
    if surf is None:
        return None, why
    s = dict(settings(entry))
    lit_translucent = s["blend"] in TRANSLUCENT and s["shading"] != "MSM_Unlit"
    if surf["forward"] and lit_translucent:
        # a lit translucent shader lights itself: its colour isn't an output
        return None, why + ["lit translucency: the compiled shader's colour is its lighting"]

    mat = bpy.data.materials.new(prefix + entry["name"])
    nt = mat.node_tree
    nt.nodes.clear()
    env = env_cls(app, entry, objects)
    env.foliage = s["foliage"]
    tr = Translator(nt, env)
    env.h[0] = tr
    # the view's settings it reads as zero (frame counters, debug masks) in one line
    zeroed = sorted(n.split(" ")[0][5:] for n in surf["notes"] if n.startswith("View.") and n.endswith(" read as 0"))
    notes = [n for n in surf["notes"] if not (n.startswith("View.") and n.endswith(" read as 0"))]
    if zeroed:
        notes.append("view settings read as 0: " + ", ".join(zeroed))
    b = Builder(tr, env, _paths(code, entry), notes)
    v = b.val

    def vec(xs):
        return tr.combine([v(x) for x in xs])
    zero = tr.const((0.0, 0.0, 0.0), 3)
    a = {"BaseColor": zero, "Metallic": tr.const(0.0), "Specular": tr.const(0.5), "Roughness": tr.const(0.5),
         "EmissiveColor": vec(surf["emissive"]), "Normal": tr.const((0.0, 0.0, 1.0), 3), "Opacity": tr.const(1.0),
         "OpacityMask": tr.const(1.0), "SubsurfaceColor": tr.const((1.0, 1.0, 1.0), 3),
         "ClearCoat": tr.const(0.0), "ClearCoatRoughness": tr.const(0.0)}
    if not surf["forward"]:
        a.update(BaseColor=vec(surf["base"]), Metallic=v(surf["metallic"]), Specular=v(surf["specular"]),
                 Roughness=v(surf["roughness"]))
        n = surf["normal"]
        if not all(isinstance(x, E) and x.op == "leaf" and x.a[0] == ("normal", i) for i, x in enumerate(n)):
            a["Normal"] = vec(n)
            s["tangent_normal"] = False         # the GBuffer's normal is in the world (UE space)
        # the GBuffer has no opacity: a subsurface model's scattering amount isn't read
        a["Opacity"] = tr.const(0.0) if s["shading"] in ("MSM_Subsurface", "MSM_TwoSidedFoliage",
                                                            "MSM_SubsurfaceProfile", "MSM_PreintegratedSkin") else tr.const(1.0)
    else:
        a["Opacity"] = v(surf["opacity"])
        if s["shading"] != "MSM_Unlit" and s["blend"] not in MODULATE and s["blend"] != "BLEND_Additive":
            s["shading"] = "MSM_Unlit"      # an unlit forward shader: its output is the colour
    if surf.get("discard") is not None:
        # the shader's clip(): the mask is where it keeps the pixel
        a["OpacityMask"] = tr.math('SUBTRACT', tr.const(1.0), v(surf["discard"]))
        if s["blend"] == "BLEND_Opaque":
            s["blend"] = "BLEND_Masked"
        s["clip"] = 0.5
    em = a["EmissiveColor"]
    if not em.const:
        # at least 0 (UE's default); at most EMISSIVE_MAX: a value divided by a pass's texture read as 0 here
        # (scene depth under water) runs to UE's 65504 cap
        em = tr.vmath('MAXIMUM', tr.as3(em), zero, out_w=3)
        a["EmissiveColor"] = tr.vmath('MINIMUM', em, tr.const((EMISSIVE_MAX,) * 3, 3), out_w=3)
    assemble(tr, mat, a, s)
    merge_duplicates(nt, {})
    if LAZY_LAYOUT:
        nt[KEY_LAYOUT] = 1
        ensure_layout_timer()
    else:
        try:
            layout.arrange(nt)
        except Exception as e:     # cosmetic: never lose a build to layout
            notes.append("layout: %s" % e)
    mat.use_backface_culling = not s["two_sided"]
    mat[key_path] = entry["path"]
    mat[key_rev] = revision
    mat["mp_dxil"] = REVISION
    if entry.get("variant"):
        mat[key_variant] = entry["variant"]
    notes = ["built from its compiled shader: its master has no editor graph (an island's own material), %d node(s)"
             % len(nt.nodes)] + notes + list(env.notes)
    return mat, notes
