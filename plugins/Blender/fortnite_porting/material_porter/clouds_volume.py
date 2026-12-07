"""A time of day's volumetric clouds (UE's VolumetricCloud: Chapter 5's, Reload's...), baked and
marched through in the sky dome.

UE marches each view ray through a shell of cloud around the planet (LayerBottomAltitude,
LayerHeight; at most TracingMaxDistance inside it), evaluating the cloud material (MD_Volume:
SubsurfaceColor extinction per metre, BaseColor albedo, AmbientOcclusion) at every sample, and
towards the sun for its shadow; its VolumetricAdvancedMaterialOutput gives the phase (two
Henyey-Greenstein lobes) and the multiple scattering octave. The material is far too heavy to run
per sample in a Blender shader (hundreds of nodes, dozens of texture taps). So here:

* the material is translated once into "MP Cloud Sample <name>" (Position and the cloud sample
  attributes in, extinction, albedo and occlusion out), and rendered once into SLICES altitude
  slices of one tile of map (`bake`): the material's worldScale when it has one (Helios' clouds
  repeat every 18.5 km: the tile repeats seamlessly), else EXTENT_KM baked with a margin that is
  cross-faded into the tile's far side (LEGO's clouds don't repeat: the tile then repeats without
  a seam, its clouds the game's around the origin). A coarse pass first finds
  the altitudes that hold cloud: the slices span those alone. One 8-bit image (cached on disk),
  two slices to a texel (extinction and the optical depth above each, square roots over their
  maxima), the pairs in a GRID x GRID atlas; albedo and occlusion are the bake's means. The bake
  is one moment: the clouds hold still;
* its VolumetricAdvancedMaterialOutput's pins become "MP Cloud Phase <name>" (they follow the hour
  through the world groups: the multiple scattering occlusion is the hour's);
* "MP Cloud Layer <name>" marches STEPS samples ("MP Cloud Step <name>") of the image along the
  view ray through the layer: the sun's two lobes and one octave of multiple scattering, shadowed
  by the optical depth above towards the sun, and the sky from above. It gives Transmittance and
  Light: the dome shows sky x Transmittance + Light, faded into the sky with distance.
"""
import hashlib
import json
import math
import os

import bpy
import numpy as np

from .env import MaterialEnv
from .ue_graph import Translator, Val, T, linked
from . import world

ATTRS = ("Altitude", "AltitudeInLayer", "NormAltitudeInLayer", "ShadowSampleDistance")
GRID = 4
SLICES = 2 * GRID * GRID        # two to a texel
RES = 1024
SCOUT_SLICES, SCOUT_RES = 16, 192   # the coarse pass
EXTENT_KM = 32.0                # the tile without a worldScale (the material then doesn't repeat)
STEPS = 32
EARTH_M = 6360e3
HAZE_M = 30e3                   # the clouds fade into the sky with distance (UE's aerial perspective)
MARGIN = 8                      # a tile that doesn't repeat by itself: 1 / MARGIN of it cross-faded
NEVER = 1e9                     # m: a ray that never reaches an altitude
BAKE_VERSION = 5
# VolumetricAdvancedMaterialOutput: pin, its constant's property, UE's default
PHASE_PINS = (("PhaseG", "ConstPhaseG", 0.0), ("PhaseG2", "ConstPhaseG2", 0.0), ("PhaseBlend", "ConstPhaseBlend", 0.0),
              ("MultiScatteringContribution", "ConstMultiScatteringContribution", 0.5),
              ("MultiScatteringOcclusion", "ConstMultiScatteringOcclusion", 0.5),
              ("MultiScatteringEccentricity", "ConstMultiScatteringEccentricity", 0.5))


def _log(text):
    from .hook import _log as log
    log(text)


def wanted(day):
    """The cloud material's path when the time of day draws volumetric clouds, else None (baked
    cloud cards instead, or the component hidden)."""
    actor = day.get("actor") or {}
    comp = (day.get("components") or {}).get("VolumetricCloud")
    if comp is None or actor.get("ShowBakedClouds") or comp.get("bVisible") is False or comp.get("bHiddenInGame"):
        return None
    m = actor.get("VolumetricCloudMaterial") or comp.get("Material") or {}
    path = m.get("AssetPathName") or ""
    if not path and m.get("ObjectPath"):
        on = str(m.get("ObjectName", ""))
        path = m["ObjectPath"].rsplit(".", 1)[0] + "." + (on.split("'")[1] if "'" in on else "")
    if not path or "EmptyCloud" in path:
        return None
    return path


def layer(day):
    """km: the layer's bottom and top altitudes, the most it is traced through."""
    comp = (day.get("components") or {}).get("VolumetricCloud") or {}
    bottom = float(comp.get("LayerBottomAltitude", 5.0))
    return bottom, bottom + float(comp.get("LayerHeight", 10.0)), float(comp.get("TracingMaxDistance", 50.0))


def _comp(day):
    return (day.get("components") or {}).get("VolumetricCloud") or {}


def shadow_km(day):
    """km: how far towards the sun UE traces a sample's shadow."""
    return float(_comp(day).get("ShadowTracingDistance", 15.0))


def bottom_occlusion(day):
    """How much of the sky's light the cloud's bottom loses (UE's SkyLightCloudBottomOcclusion)."""
    return min(1.0, max(0.0, float(_comp(day).get("SkyLightCloudBottomOcclusion", 0.5))))


def from_eye(day):
    """UE traces at most TracingMaxDistance from the eye (else: inside the layer)."""
    return "DistanceFromPointOfView" in str(_comp(day).get("TracingMaxDistanceMode", ""))


def tile_km(entry):
    """km: the baked tile's side, and whether the material repeats over it by itself: its
    worldScale (cm) when it has one, else EXTENT_KM."""
    ws = (entry.get("scalars") or {}).get("worldScale")
    try:
        km = float(ws) / 1e5
    except (TypeError, ValueError):
        return EXTENT_KM, False
    return (km, True) if 4.0 <= km <= 64.0 else (EXTENT_KM, False)


def _seamless(a, m):
    """(n + m, n + m, ...) -> (n, n, ...): the margin past the far edges cross-faded into the near
    ones, so the tile repeats without a seam."""
    n = a.shape[0] - m
    w = ((np.arange(m) + 0.5) / m).astype(np.float32)
    x = a[:, :n].copy()
    x[:, :m] = a[:, n:] * (1.0 - w)[None, :, None] + a[:, :m] * w[None, :, None]
    y = x[:n].copy()
    y[:m] = x[n:] * (1.0 - w)[:, None, None] + x[:m] * w[:, None, None]
    return y


# ------------------------------------------------------------------ the material
class CloudEnv(MaterialEnv):
    """The cloud material at one sample: its world position and cloud attributes are the group's inputs."""

    def __init__(self, app, entry, objects=()):
        super().__init__(app, entry, objects)
        self.reusable = False

    def _gin(self, name, w):
        fn = self.tr.function
        if fn is not None:
            return fn.env_input("CLOUD: " + name, 'NodeSocketVector' if w == 3 else 'NodeSocketFloat', None,
                                "the cloud sample's " + name)
        gi = self.once("cloud inputs", lambda: self.tr.node("NodeGroupInput", "cloud sample"))
        return Val(gi.outputs[name], w)

    def group_input(self, key):
        if key.startswith("CLOUD: "):
            name = key[len("CLOUD: "):]
            return self._gin(name, 3 if name == "Position" else 1)
        return super().group_input(key)

    def world_position(self, camera_relative=False):
        p = self._gin("Position", 3)
        return self.tr.vmath('SUBTRACT', p, self.camera_position(), out_w=3) if camera_relative else p

    def cloud_sample(self, out):
        return self._gin(ATTRS[out] if 0 <= out < len(ATTRS) else ATTRS[0], 1)


def _const3(v):
    s = v.s if isinstance(v.s, tuple) else (v.s,) * 3
    return tuple(float(x) for x in s[:3]) + (1.0,)


def build_sample(app, entry, name):
    """The cloud material as a node group, its parameters' values [(identifier, value)] and notes."""
    g = bpy.data.node_groups.new("MP Cloud Sample " + name, "ShaderNodeTree")
    g.interface.new_socket("Position", in_out='INPUT', socket_type='NodeSocketVector')
    for a in ATTRS:
        g.interface.new_socket(a, in_out='INPUT', socket_type='NodeSocketFloat')
    for n in ("Extinction", "Albedo", "Occlusion"):
        g.interface.new_socket(n, in_out='OUTPUT', socket_type='NodeSocketColor')
    env = CloudEnv(app, entry)
    env.root = g
    tr = Translator(g, env)
    env.h[0] = tr
    vals = tr.material_attributes(app.local(entry["graph"]), ("BaseColor", "SubsurfaceColor", "AmbientOcclusion"))
    go = g.nodes.new("NodeGroupOutput")
    for attr, out, dflt in (("SubsurfaceColor", "Extinction", (0.0, 0.0, 0.0, 1.0)),
                            ("BaseColor", "Albedo", (1.0, 1.0, 1.0, 1.0)),
                            ("AmbientOcclusion", "Occlusion", (1.0, 1.0, 1.0, 1.0))):
        v = vals.get(attr)
        if v is None or v.const:
            go.inputs[out].default_value = dflt if v is None else _const3(v)
        else:
            tr.link(tr.as3(v), go.inputs[out])
    values = env.finish_parameters()
    notes = sorted(set(env.notes + tr.warnings + [w for ft in tr.functions.values() for w in ft.tr.warnings]))
    return g, values, notes


def build_phase(app, entry, name):
    """'MP Cloud Phase <name>': the material's VolumetricAdvancedMaterialOutput pins (phase lobes,
    multiple scattering), following the hour."""
    g = bpy.data.node_groups.new("MP Cloud Phase " + name, "ShaderNodeTree")
    for pin, _, _ in PHASE_PINS:
        g.interface.new_socket(pin, in_out='OUTPUT', socket_type='NodeSocketFloat')
    env = MaterialEnv(app, entry)
    env.root = g
    tr = Translator(g, env)
    env.h[0] = tr
    graph = tr.graph(app.local(entry["graph"]))
    vamo = next((y for y in graph.o if T(y) == "VolumetricAdvancedMaterialOutput"), None)
    props = (vamo or {}).get("Properties") or {}
    go = g.nodes.new("NodeGroupOutput")
    for pin, const, dflt in PHASE_PINS:
        ref = props.get(pin)
        v = tr.input(graph, ref, {}, None) if ref is not None and linked(ref) else None
        if v is None or v.const:
            go.inputs[pin].default_value = float(props.get(const, dflt)) if v is None else float(_const3(v)[0])
        else:
            tr.link(tr.comps(v)[0] if v.w > 1 else v, go.inputs[pin])
    values = env.finish_parameters()
    notes = sorted(set(env.notes + tr.warnings))
    return g, values, notes


def _set_values(node, values):
    for ident, value in values:
        sock = next((x for x in node.inputs if x.identifier == ident), None)
        if sock is not None:
            try:
                sock.default_value = value
            except Exception:
                pass


# ------------------------------------------------------------------ the bake
def _render_slices(sample, values, day, extent_km, altitudes_km, res, corner_km=None):
    """[(res, res, 4)] float per altitude: extinction, albedo, occlusion there, over extent_km
    square (its lower corner at corner_km, Blender x and y; else centred on the origin)."""
    import tempfile
    bottom, top, _ = layer(day)
    scene = bpy.data.scenes.new("MP Cloud Bake")
    scene.render.engine = 'BLENDER_EEVEE'
    scene.render.resolution_x = scene.render.resolution_y = res
    scene.render.resolution_percentage = 100
    scene.render.filter_size = 0.0
    scene.view_settings.view_transform = 'Standard'
    scene.view_settings.look = 'None'
    scene.render.image_settings.file_format = 'OPEN_EXR'
    scene.render.image_settings.color_depth = '32'
    scene.render.image_settings.color_mode = 'RGBA'
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 1
    scene.world = bpy.data.worlds.new("MP Cloud Bake")
    mesh = bpy.data.meshes.new("MP Cloud Bake")
    mesh.from_pydata([(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)], [], [(0, 1, 2, 3)])
    plane = bpy.data.objects.new("MP Cloud Bake", mesh)
    scene.collection.objects.link(plane)
    mat = bpy.data.materials.new("MP Cloud Bake")
    nt = mat.node_tree
    nt.nodes.clear()
    N, L = nt.nodes, nt.links
    tc = N.new("ShaderNodeTexCoord")
    sep = N.new("ShaderNodeSeparateXYZ"); L.new(tc.outputs["Object"], sep.inputs[0])
    half_cm = extent_km * 1e5 / 2.0
    cx, cy = (0.0, 0.0) if corner_km is None else (corner_km * 1e5 + half_cm,) * 2
    px = N.new("ShaderNodeMath"); px.operation = 'MULTIPLY_ADD'
    px.inputs[1].default_value = half_cm; px.inputs[2].default_value = cx
    L.new(sep.outputs[0], px.inputs[0])
    py = N.new("ShaderNodeMath"); py.operation = 'MULTIPLY_ADD'
    py.inputs[1].default_value = -half_cm; py.inputs[2].default_value = -cy   # UE's Y
    L.new(sep.outputs[1], py.inputs[0])
    pos = N.new("ShaderNodeCombineXYZ")
    L.new(px.outputs[0], pos.inputs[0]); L.new(py.outputs[0], pos.inputs[1])
    g = N.new("ShaderNodeGroup"); g.node_tree = sample
    _set_values(g, values)
    L.new(pos.outputs[0], g.inputs["Position"])
    parts = []
    for out in ("Extinction", "Albedo", "Occlusion"):
        sc = N.new("ShaderNodeSeparateColor"); L.new(g.outputs[out], sc.inputs[0])
        parts.append(sc.outputs[1])
    comb = N.new("ShaderNodeCombineColor")
    for k, part in enumerate(parts):
        L.new(part, comb.inputs[k])
    em = N.new("ShaderNodeEmission"); out = N.new("ShaderNodeOutputMaterial")
    L.new(comb.outputs[0], em.inputs["Color"]); L.new(em.outputs[0], out.inputs["Surface"])
    mesh.materials.append(mat)
    cam = bpy.data.objects.new("MP Cloud Bake Camera", bpy.data.cameras.new("MP Cloud Bake Camera"))
    scene.collection.objects.link(cam)
    cam.data.type = 'ORTHO'
    cam.data.ortho_scale = 2.0
    cam.location = (0, 0, 2)
    scene.camera = cam
    slices = []
    path = os.path.join(tempfile.gettempdir(), "mp_cloud_bake_%d.exr" % os.getpid())
    try:
        for alt_km in altitudes_km:
            pos.inputs[2].default_value = alt_km * 1e5
            g.inputs["Altitude"].default_value = alt_km * 1e5
            g.inputs["AltitudeInLayer"].default_value = (alt_km - bottom) * 1e5
            g.inputs["NormAltitudeInLayer"].default_value = (alt_km - bottom) / max(top - bottom, 1e-3)
            g.inputs["ShadowSampleDistance"].default_value = 0.0
            scene.render.filepath = path
            bpy.ops.render.render(write_still=True, scene=scene.name)
            img = bpy.data.images.load(path)
            slices.append(np.array(img.pixels[:], dtype=np.float32).reshape(res, res, 4))
            bpy.data.images.remove(img)
    finally:
        cam_data = cam.data
        for ob in (plane, cam):
            bpy.data.objects.remove(ob)
        bpy.data.cameras.remove(cam_data)
        bpy.data.meshes.remove(mesh)
        bpy.data.materials.remove(mat)
        w = scene.world
        bpy.data.scenes.remove(scene)
        if w is not None and w.users == 0:
            bpy.data.worlds.remove(w)
        try:
            os.remove(path)
        except OSError:
            pass
    return slices


def _span(sample, values, day, extent):
    """km: the altitudes holding cloud (a coarse pass over the layer, a slice of margin), or None."""
    bottom, top, _ = layer(day)
    step = (top - bottom) / SCOUT_SLICES
    alts = [bottom + step * (k + 0.5) for k in range(SCOUT_SLICES)]
    peaks = [float(sl[..., 0].max()) for sl in _render_slices(sample, values, day, extent, alts, SCOUT_RES)]
    full = [k for k, v in enumerate(peaks) if v > 0.0]
    if not full:
        return None
    return max(bottom, bottom + step * (full[0] - 1)), min(top, bottom + step * (full[-1] + 2))


def bake(app, entry, day, name):
    """The density image (cached on disk per material, parameters and layer; its tile, span and
    encoding on it), the phase group and notes; no image when the material gives no cloud."""
    from .sky import _cache_dir
    phase, phase_values, notes = build_phase(app, entry, name)
    bottom, top, _ = layer(day)
    extent, repeats = tile_km(entry)
    key = hashlib.sha1(json.dumps([BAKE_VERSION, SLICES, RES, extent, bottom, top, entry.get("path"),
                                   entry.get("scalars"), entry.get("vectors"), entry.get("textures"),
                                   entry.get("switches")], sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
    img_name = "MP Cloud Density %s" % key
    path = os.path.join(_cache_dir(), "cloud_density_%s.png" % key)
    meta_path = path[:-4] + ".json"
    if not os.path.exists(meta_path):
        import time
        t0 = time.time()
        sample, values, n = build_sample(app, entry, name)
        notes += n
        try:
            span = _span(sample, values, day, extent)
            if span is not None:
                lo, hi = span
                alts = [lo + (hi - lo) * (k + 0.5) / SLICES for k in range(SLICES)]
                if repeats:
                    slices = _render_slices(sample, values, day, extent, alts, RES)
                else:
                    m = RES // MARGIN
                    slices = [_seamless(sl, m) for sl in
                              _render_slices(sample, values, day, extent * (RES + m) / RES, alts, RES + m, -extent / 2.0)]
        finally:
            bpy.data.node_groups.remove(sample)
        meta = {"none": True}
        if span is not None:
            dh = (hi - lo) * 1000.0 / SLICES
            sigma = np.maximum(np.stack([sl[..., 0] for sl in slices]), 0.0)
            above = np.cumsum(sigma[::-1], axis=0)[::-1] * dh - 0.5 * sigma * dh
            sigma_max, above_max = float(sigma.max()), float(above.max())
            if sigma_max > 0.0:
                # albedo and occlusion where there is cloud
                where = sigma > sigma_max * 1e-3
                albedo = float(np.stack([sl[..., 1] for sl in slices])[where].mean())
                ao = float(np.stack([sl[..., 2] for sl in slices])[where].mean())
                es, ea = np.sqrt(sigma / sigma_max), np.sqrt(above / above_max)
                # texel pair q: slices 2q (R, G) and 2q + 1 (B, A); pair q at column q % GRID, row q // GRID
                tiles = [np.stack([es[2 * q], ea[2 * q], es[2 * q + 1], ea[2 * q + 1]], -1) for q in range(SLICES // 2)]
                atlas = np.concatenate([np.concatenate(tiles[r * GRID:(r + 1) * GRID], axis=1) for r in range(GRID)],
                                       axis=0).astype(np.float32)
                tmp = bpy.data.images.new(img_name + " (baking)", RES * GRID, RES * GRID, alpha=True)
                tmp.colorspace_settings.name = 'Non-Color'
                tmp.alpha_mode = 'CHANNEL_PACKED'
                tmp.pixels.foreach_set(atlas.ravel())
                tmp.filepath_raw = path
                tmp.file_format = 'PNG'
                tmp.save()
                bpy.data.images.remove(tmp)
                meta = {"sigma_max": sigma_max, "above_max": above_max, "extent_km": extent, "lo_km": lo,
                        "hi_km": hi, "albedo": albedo, "ao": ao}
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f)
        _log("%s: volumetric clouds baked in %.0f s (cached for the next import)" % (name, time.time() - t0))
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    if meta.get("none") or not os.path.exists(path):
        _log("%s: its volumetric clouds' material gives no cloud" % name)
        return None, phase, phase_values, notes
    img = bpy.data.images.get(img_name)
    if img is None:
        img = bpy.data.images.load(path)
        img.name = img_name
        img.colorspace_settings.name = 'Non-Color'
        img.alpha_mode = 'CHANNEL_PACKED'
        img.pack()
    for k, v in meta.items():
        img["mp_" + k] = v
    return img, phase, phase_values, notes


# ------------------------------------------------------------------ the march
class _N:
    """Node helpers for a group built by hand."""

    def __init__(self, tree):
        self.t, self.N, self.L = tree, tree.nodes, tree.links
        self.i = 0

    def node(self, kind, label="", **props):
        n = self.N.new(kind)
        n.location = (-1200 + 160 * (self.i // 14), -70 * (self.i % 14))
        self.i += 1
        if label:
            n.label = label
        for k, v in props.items():
            setattr(n, k, v)
        return n

    def feed(self, sock, v):
        if hasattr(v, "node"):
            self.L.new(v, sock)
        elif v is not None:
            sock.default_value = v

    def m(self, op, a, b=None, c=None, label=""):
        n = self.node("ShaderNodeMath", label, operation=op)
        for i, v in enumerate((a, b, c)):
            self.feed(n.inputs[i], v)
        return n.outputs[0]

    def v(self, op, a, b=None, label="", scale=None):
        n = self.node("ShaderNodeVectorMath", label, operation=op)
        for i, x in enumerate((a, b)):
            self.feed(n.inputs[i], x)
        if scale is not None:
            self.feed(n.inputs["Scale"], scale)
        return n.outputs["Value" if op in ("DOT_PRODUCT", "LENGTH", "DISTANCE") else "Vector"]

    def split(self, v):
        n = self.node("ShaderNodeSeparateXYZ")
        self.feed(n.inputs[0], v)
        return n.outputs

    def xyz(self, x, y, z=0.0):
        n = self.node("ShaderNodeCombineXYZ")
        for i, c in enumerate((x, y, z)):
            self.feed(n.inputs[i], c)
        return n.outputs[0]

    def clamp(self, a, lo, hi):
        return self.m('MINIMUM', self.m('MAXIMUM', a, lo), hi)


def _group(name, inputs, outputs):
    t = bpy.data.node_groups.get(name)
    if t is None:
        t = bpy.data.node_groups.new(name, "ShaderNodeTree")
    t.nodes.clear()
    t.interface.clear()
    for n, kind in outputs:
        t.interface.new_socket(n, in_out='OUTPUT', socket_type=kind)
    for n, kind in inputs:
        t.interface.new_socket(n, in_out='INPUT', socket_type=kind)
    gi = t.nodes.new("NodeGroupInput"); gi.location = (-1500, 0)
    go = t.nodes.new("NodeGroupOutput"); go.location = (1500, 0)
    return t, gi, go


def step_group(name, img, day):
    """'MP Cloud Step <name>': one sample of the march, T and Light carried."""
    bottom, top, _ = layer(day)
    b_m, t_m = bottom * 1000.0, top * 1000.0
    lo_m, hi_m = float(img["mp_lo_km"]) * 1000.0, float(img["mp_hi_km"]) * 1000.0
    extent = float(img.get("mp_extent_km", EXTENT_KM)) * 1000.0
    sigma_max, above_max = float(img["mp_sigma_max"]), float(img["mp_above_max"])
    albedo, ao = float(img["mp_albedo"]), float(img["mp_ao"])
    shadow_m = shadow_km(day) * 1000.0
    occ = bottom_occlusion(day)
    t, gi, go = _group("MP Cloud Step " + name, (
        ("Camera", 'NodeSocketVector'), ("Direction", 'NodeSocketVector'), ("Curve", 'NodeSocketFloat'),
        ("t", 'NodeSocketFloat'), ("dt", 'NodeSocketFloat'), ("T", 'NodeSocketFloat'), ("Light", 'NodeSocketColor'),
        ("Sun", 'NodeSocketColor'), ("Sun Octave", 'NodeSocketColor'), ("Octave Occlusion", 'NodeSocketFloat'),
        ("Sky", 'NodeSocketColor'), ("Sun XY", 'NodeSocketVector'), ("Sun Slant", 'NodeSocketFloat')),
        (("T", 'NodeSocketFloat'), ("Light", 'NodeSocketColor')))
    b = _N(t)
    I = gi.outputs
    tt = I["t"]
    p = b.v('ADD', I["Camera"], b.v('SCALE', I["Direction"], scale=tt), label="sample")
    ps = b.split(p)
    # altitude over the round planet
    h = b.m('MULTIPLY_ADD', b.m('MULTIPLY', tt, tt), I["Curve"], ps[2], label="altitude")
    s = b.m('DIVIDE', b.m('SUBTRACT', h, b_m), t_m - b_m, label="height in layer")
    inside = b.m('MULTIPLY', b.m('GREATER_THAN', h, lo_m), b.m('LESS_THAN', h, hi_m), label="in the cloud")
    f = b.clamp(b.m('SUBTRACT', b.m('MULTIPLY', b.m('DIVIDE', b.m('SUBTRACT', h, lo_m), hi_m - lo_m), float(SLICES)), 0.5),
                0.0, SLICES - 1.0)
    i0 = b.m('FLOOR', f)
    i1 = b.m('MINIMUM', b.m('ADD', i0, 1.0), SLICES - 1.0)
    w = b.m('SUBTRACT', f, i0)
    lo, hi = 0.5 / RES, 1.0 - 0.5 / RES
    # slice k: texel pair q = k // 2 (column q % GRID, row q // GRID), R G if k is even, B A if odd
    cells = []
    for k in (i0, i1):
        q = b.m('FLOOR', b.m('DIVIDE', k, 2.0))
        odd = b.m('SUBTRACT', k, b.m('MULTIPLY', q, 2.0))
        cells.append((b.m('FLOORED_MODULO', q, float(GRID)), b.m('FLOOR', b.m('DIVIDE', q, float(GRID))), odd))

    def tap(x, y):
        """(extinction, optical depth above), square roots, at Blender (x, y) metres between the two slices."""
        uin = b.clamp(b.m('FRACT', b.m('ADD', b.m('DIVIDE', x, extent), 0.5)), lo, hi)
        vin = b.clamp(b.m('FRACT', b.m('ADD', b.m('DIVIDE', y, extent), 0.5)), lo, hi)
        got = []
        for col, row, odd in cells:
            uu = b.m('DIVIDE', b.m('ADD', col, uin), float(GRID))
            vv = b.m('DIVIDE', b.m('ADD', row, vin), float(GRID))
            # Cubic: EEVEE reads the full-size image (Linear takes mipmaps by the screen derivatives,
            # which the jittered samples make huge: the whole atlas blurred into a veil)
            tex = b.node("ShaderNodeTexImage", interpolation='Cubic', extension='EXTEND')
            tex.image = img
            b.L.new(b.xyz(uu, vv), tex.inputs[0])
            c = b.node("ShaderNodeSeparateColor"); b.L.new(tex.outputs["Color"], c.inputs[0])
            got.append((b.m('ADD', c.outputs[0], b.m('MULTIPLY', b.m('SUBTRACT', c.outputs[2], c.outputs[0]), odd)),
                        b.m('ADD', c.outputs[1], b.m('MULTIPLY', b.m('SUBTRACT', tex.outputs["Alpha"], c.outputs[1]), odd))))
        return [b.m('ADD', got[0][n], b.m('MULTIPLY', b.m('SUBTRACT', got[1][n], got[0][n]), w)) for n in (0, 1)]

    here = tap(ps[0], ps[1])
    sigma = b.m('MULTIPLY', b.m('MULTIPLY', b.m('MULTIPLY', here[0], here[0]), sigma_max), inside, label="extinction /m")
    # the sun's shadow, traced at most ShadowTracingDistance: the mean extinction above the sample,
    # read halfway along that way, times its length
    up = b.m('MAXIMUM', b.m('SUBTRACT', hi_m, h), 1.0)
    way = b.m('MINIMUM', b.m('MULTIPLY', up, I["Sun Slant"]), shadow_m, label="shadow traced")
    shift = b.split(b.v('SCALE', I["Sun XY"], scale=b.m('MULTIPLY', way, 0.5)))
    there = tap(b.m('ADD', ps[0], shift[0]), b.m('ADD', ps[1], shift[1]))
    above = b.m('MULTIPLY', b.m('MULTIPLY', there[1], there[1]), above_max)
    tau = b.m('MULTIPLY', b.m('DIVIDE', above, up), way, label="optical depth to the sun")
    sun = b.v('SCALE', I["Sun"], scale=b.m('EXPONENT', b.m('MULTIPLY', tau, -1.0)))
    octave = b.v('SCALE', I["Sun Octave"], scale=b.m('EXPONENT', b.m('MULTIPLY', b.m('MULTIPLY', tau, I["Octave Occlusion"]), -1.0)))
    # the sky from above, darker under the cloud (UE's SkyLightCloudBottomOcclusion) and by its occlusion
    sky_w = b.m('MULTIPLY', b.m('ADD', 1.0 - occ, b.m('MULTIPLY', b.clamp(s, 0.0, 1.0), occ)), ao)
    sky = b.v('SCALE', I["Sky"], scale=sky_w)
    light = b.v('ADD', b.v('ADD', sun, octave), sky, label="light at the sample")
    # energy-conserving step (Hillaire): albedo x light x (1 - e^-sigma dt), seen through T
    e = b.m('EXPONENT', b.m('MULTIPLY', b.m('MULTIPLY', sigma, I["dt"]), -1.0))
    gain = b.m('MULTIPLY', I["T"], b.m('MULTIPLY', b.m('SUBTRACT', 1.0, e), albedo))
    b.L.new(b.v('ADD', I["Light"], b.v('SCALE', light, scale=gain)), go.inputs["Light"])
    b.L.new(b.m('MULTIPLY', I["T"], e), go.inputs["T"])
    return t


def _hg(b, g, cos):
    """Henyey-Greenstein: (1 - g^2) / (4 pi (1 + g^2 - 2 g cos)^1.5)."""
    g2 = b.m('MULTIPLY', g, g)
    den = b.m('POWER', b.m('MAXIMUM', b.m('SUBTRACT', b.m('ADD', 1.0, g2), b.m('MULTIPLY', b.m('MULTIPLY', g, 2.0), cos)), 1e-4), 1.5)
    return b.m('DIVIDE', b.m('SUBTRACT', 1.0, g2), b.m('MULTIPLY', den, 4.0 * math.pi))


def _phase(b, g, g2, blend, cos):
    return b.m('ADD', b.m('MULTIPLY', _hg(b, g, cos), b.m('SUBTRACT', 1.0, blend)), b.m('MULTIPLY', _hg(b, g2, cos), blend))


def layer_group(name, img, phase, phase_values, day):
    """'MP Cloud Layer <name>': Direction (Blender world, away from the eye) and Camera (metres) in;
    the clouds' Transmittance and Light out."""
    bottom, top, max_km = layer(day)
    b_m, t_m = bottom * 1000.0, top * 1000.0
    step = step_group(name, img, day)
    t, gi, go = _group("MP Cloud Layer " + name, (("Direction", 'NodeSocketVector'), ("Camera", 'NodeSocketVector')),
                       (("Transmittance", 'NodeSocketFloat'), ("Light", 'NodeSocketColor')))
    b = _N(t)
    d = b.v('NORMALIZE', gi.outputs["Direction"])
    cam = gi.outputs["Camera"]
    dz = b.split(d)[2]
    cz = b.split(cam)[2]
    curve = b.m('DIVIDE', b.m('SUBTRACT', 1.0, b.m('MULTIPLY', dz, dz)), 2.0 * EARTH_M, label="planet curve")

    def hit(alt, label):
        """Where the ray first reaches an altitude over the round planet (k t^2 + dz t = alt - cz):
        above the eye always; below it only looking down enough, else NEVER."""
        dh = b.m('SUBTRACT', alt, cz)
        disc = b.m('MULTIPLY_ADD', b.m('MULTIPLY', curve, 4.0), dh, b.m('MULTIPLY', dz, dz))
        root = b.m('SQRT', b.m('MAXIMUM', disc, 0.0))
        up = b.m('DIVIDE', b.m('MULTIPLY', dh, 2.0), b.m('MAXIMUM', b.m('ADD', dz, root), 1e-6))
        down = b.m('DIVIDE', b.m('MULTIPLY', dh, 2.0), b.m('MINIMUM', b.m('SUBTRACT', dz, root), -1e-6))
        reaches = b.m('MULTIPLY', b.m('GREATER_THAN', disc, 0.0), b.m('LESS_THAN', dz, 0.0))
        down = b.m('ADD', b.m('MULTIPLY', down, reaches), b.m('MULTIPLY', b.m('SUBTRACT', 1.0, reaches), NEVER))
        above = b.m('GREATER_THAN', dh, 0.0)
        return b.m('MAXIMUM', b.m('ADD', b.m('MULTIPLY', up, above),
                                  b.m('MULTIPLY', down, b.m('SUBTRACT', 1.0, above))), 0.0, label=label)

    t_bottom, t_top = hit(b_m, "to the bottom"), hit(t_m, "to the top")
    # the eye under the layer: bottom to top; in it: from the eye to whichever comes first; over
    # it: top to bottom
    under = b.m('LESS_THAN', cz, b_m)
    over = b.m('GREATER_THAN', cz, t_m)
    within = b.m('SUBTRACT', b.m('SUBTRACT', 1.0, under), over)
    t0 = b.m('ADD', b.m('MULTIPLY', t_bottom, under), b.m('MULTIPLY', t_top, over), label="enters")
    t1 = b.m('ADD', b.m('ADD', b.m('MULTIPLY', t_top, under), b.m('MULTIPLY', t_bottom, over)),
             b.m('MULTIPLY', b.m('MINIMUM', t_bottom, t_top), within), label="leaves")
    if from_eye(day):
        # traced up to TracingMaxDistance from the eye
        t0 = b.m('MINIMUM', t0, max_km * 1000.0)
        span = b.m('MAXIMUM', b.m('SUBTRACT', b.m('MINIMUM', t1, max_km * 1000.0), t0), 0.0, label="traced")
    else:
        span = b.m('MAXIMUM', b.m('MINIMUM', b.m('SUBTRACT', t1, t0), max_km * 1000.0), 0.0, label="traced")
    # the ground hides what is past it
    t_ground = hit(0.0, "to the ground")
    seen = b.m('LESS_THAN', t0, t_ground)
    # the samples closer together near the eye (UE spends its samples there too): sample i at
    # span ((i + jitter) / STEPS)^2, its step span (2 (i + jitter) + 1) / STEPS^2
    unit = b.m('DIVIDE', span, float(STEPS * STEPS))
    # the sun (UE space in the world group: Y mirrored here), its phase over the view
    sun = b.node("ShaderNodeGroup", "sun"); sun.node_tree = world.sun_group()
    sun_b = b.v('MULTIPLY', sun.outputs["Direction"], (1.0, -1.0, 1.0))
    ss = b.split(sun_b)
    sun_xy = b.xyz(ss[0], ss[1])
    slant = b.m('DIVIDE', 1.0, b.m('MAXIMUM', ss[2], 0.02))
    cos = b.v('DOT_PRODUCT', d, sun_b)
    ph = b.node("ShaderNodeGroup", "phase"); ph.node_tree = phase
    _set_values(ph, phase_values)
    P = ph.outputs
    p0 = _phase(b, P["PhaseG"], P["PhaseG2"], P["PhaseBlend"], cos)
    ecc = P["MultiScatteringEccentricity"]
    p1 = _phase(b, b.m('MULTIPLY', P["PhaseG"], ecc), b.m('MULTIPLY', P["PhaseG2"], ecc), P["PhaseBlend"], cos)
    sun_light = b.v('SCALE', sun.outputs["Color"], scale=p0)
    octave = b.v('SCALE', sun.outputs["Color"], scale=b.m('MULTIPLY', p1, P["MultiScatteringContribution"]))
    sky = b.node("ShaderNodeGroup", "sky above"); sky.node_tree = world.sky_group()
    sky.inputs["Direction"].default_value = (0.0, 0.0, 1.0)
    # each sample's place along its step jittered per pixel and per render sample (the noise reads
    # the view ray, which the render's sub-pixel jitter moves): the steps' bands average away
    noise = b.node("ShaderNodeTexWhiteNoise", "jitter", noise_dimensions='3D')
    b.L.new(d, noise.inputs["Vector"])
    jitter = noise.outputs["Value"]
    Tv, Lv = 1.0, (0.0, 0.0, 0.0, 1.0)
    for i in range(STEPS):
        s = b.node("ShaderNodeGroup", "step %d" % (i + 1)); s.node_tree = step
        b.feed(s.inputs["Camera"], cam); b.feed(s.inputs["Direction"], d); b.feed(s.inputs["Curve"], curve)
        x = b.m('ADD', jitter, float(i))
        b.feed(s.inputs["t"], b.m('MULTIPLY_ADD', unit, b.m('MULTIPLY', x, x), t0))
        b.feed(s.inputs["dt"], b.m('MULTIPLY', unit, b.m('MULTIPLY_ADD', x, 2.0, 1.0)))
        b.feed(s.inputs["T"], Tv); b.feed(s.inputs["Light"], Lv)
        b.feed(s.inputs["Sun"], sun_light); b.feed(s.inputs["Sun Octave"], octave)
        b.feed(s.inputs["Octave Occlusion"], P["MultiScatteringOcclusion"])
        b.feed(s.inputs["Sky"], sky.outputs[0])
        b.feed(s.inputs["Sun XY"], sun_xy); b.feed(s.inputs["Sun Slant"], slant)
        Tv, Lv = s.outputs["T"], s.outputs["Light"]
    # into the sky with distance; none under the horizon (the ground is there)
    fade = b.m('MULTIPLY', b.m('EXPONENT', b.m('DIVIDE', t0, -HAZE_M)), seen, label="seen")
    b.L.new(b.m('SUBTRACT', 1.0, b.m('MULTIPLY', fade, b.m('SUBTRACT', 1.0, Tv))), go.inputs["Transmittance"])
    b.L.new(b.v('SCALE', Lv, scale=fade), go.inputs["Light"])
    return t


def make(app, day, entry_of):
    """The time of day's cloud layer group, or None (no volumetric clouds, or none from its material)."""
    path = wanted(day)
    if path is None:
        return None
    entry = entry_of(path)
    if entry is None:
        return None
    name = day["name"]
    img, phase, phase_values, notes = bake(app, entry, day, name)
    for n in notes:
        _log("%s clouds: %s" % (name, n))
    if img is None:
        return None
    return layer_group(name, img, phase, phase_values, day)


def view_nodes(b_tree):
    """In a material's tree: (Direction away from the eye, the camera's position), Blender world."""
    N, L = b_tree.nodes, b_tree.links
    geo = N.new("ShaderNodeNewGeometry")
    camd = N.new("ShaderNodeCameraData")
    away = N.new("ShaderNodeVectorMath"); away.operation = 'SCALE'; away.inputs["Scale"].default_value = -1.0
    L.new(geo.outputs["Incoming"], away.inputs[0])
    back = N.new("ShaderNodeVectorMath"); back.operation = 'SCALE'
    L.new(geo.outputs["Incoming"], back.inputs[0]); L.new(camd.outputs["View Distance"], back.inputs["Scale"])
    eye = N.new("ShaderNodeVectorMath"); eye.operation = 'ADD'
    L.new(geo.outputs["Position"], eye.inputs[0]); L.new(back.outputs[0], eye.inputs[1])
    return away.outputs[0], eye.outputs[0]
