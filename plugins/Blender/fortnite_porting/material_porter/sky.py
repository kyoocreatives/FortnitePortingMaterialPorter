"""A time of day (Fortnite's TODM) in Blender: its sky dome, baked clouds, sun and atmosphere on one
hour, from a Time of Day export (FortnitePorting's MaterialPorter.TimeOfDay). Ported from
fpv4_clouds (sky.py, hook.py, tools/build_sky.py), which did Chapter 7 Season 4 alone.

What the game has, and what it becomes here:

* The day sequences key the sun's path, its colour, the atmosphere, the dome's material parameters
  and material parameter collections (the clouds' light) per hour: tod.parse reads them. The
  scene's ["mp_tod_hour"] is the hour; everything follows it (keyframe it for a time-lapse).
* The sun (one directional light; the moon at night): a Sun lamp, its rotation and colour driven by
  the hour; ["mp_tod_sun_turn"] turns its whole path about the vertical.
* SkyAtmosphere: UE's model in numpy (sky_model), baked into a sky-view LUT per quarter hour (cached
  on disk per time of day: the first import takes ~30 s). The dome's SkyAtmosphereViewLuminance
  samples it; the World is the same atmosphere (UE's SkyLight captures that sky).
* The sky dome (SM_SkyDome_Ch6, 36 km): its material translated exactly, its keyed parameters
  following the hour; its second slot, the sun and moon disc a WPO throws 50 km out along the
  light, drawn where the view ray crosses it. Under the horizon, where the game always has land
  or sea, the sky shows mirrored (["mp_tod_below"]: 0 mirrored, 1 the shader as is).
* The baked clouds: their exact materials, the collections they read following the hour, lit
  from the lamp. They cast no shadows (UE's are translucent, without translucent shadows).
* Volumetric clouds (Chapter 5, LEGO: a VolumetricCloud the actor shows): clouds_volume bakes the
  cloud material into altitude slices once, and the dome marches through them at the hour's light.
"""
import hashlib
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor

import bpy
import numpy as np

from . import tod
from . import sky_model as sm
from . import world
from .env import MaterialEnv
from .ue_graph import Translator, Val

HOUR = "mp_tod_hour"            # scene: the hour (wraps past 24)
SUN_TURN = "mp_tod_sun_turn"    # scene: degrees the sun's path turns about the vertical
EXPOSURE = "mp_tod_exposure"    # scene: scales the sky and the World (unset: 1, the game's)
FOG = "mp_tod_fog"              # scene: scales the height fog (unset: 1, the game's; 0: none)
BELOW = "mp_tod_below"          # scene: under the horizon, 0 the sky mirrored, 1 the shader as is
KEY = "mp_tod"                  # on what an import made: its time of day's name
KEY_SUN = "mp_tod_sun"          # on its sun lamp
HOUR_TILES = 96                 # LUT tiles: one per quarter hour
TOD_STEP = 0.25                 # the sun path's samples, hours
UE_DOME_RADIUS_CM = 12061.0 * 300.0     # SM_SkyDome_Ch6, scaled 300 on the actor
LUT_VERSION = 1


def _log(text):
    from .hook import _log as log
    log(text)


# ------------------------------------------------------------------ scene properties
def ensure_props(scene, hour=12.0):
    if HOUR not in scene:
        scene[HOUR] = float(hour)
    scene.id_properties_ui(HOUR).update(
        min=-1000.0, max=1000.0, soft_min=0.0, soft_max=24.0, step=25, precision=2,
        description="Time of day in hours: sun, sky and clouds follow it. Keyframe it for a time-lapse: "
                    "past 24 it wraps round to the next day")
    if SUN_TURN not in scene:
        scene[SUN_TURN] = 0.0
    scene.id_properties_ui(SUN_TURN).update(
        min=-3600.0, max=3600.0, soft_min=-180.0, soft_max=180.0, step=100, precision=1,
        description="Degrees the sun's whole path turns about the vertical: where the light comes from at "
                    "any hour (its height is the hour's)")
    if EXPOSURE not in scene:
        scene[EXPOSURE] = 1.0
    scene.id_properties_ui(EXPOSURE).update(
        min=0.0, max=100.0, soft_min=0.0, soft_max=4.0, step=10, precision=3,
        description="Scales the sky and the World's light. 1: the game's, for a sun of its strength")
    if FOG not in scene:
        scene[FOG] = 1.0
    scene.id_properties_ui(FOG).update(
        min=0.0, max=100.0, soft_min=0.0, soft_max=4.0, step=10, precision=2,
        description="Scales the height fog's density. 1: the game's; 0: no fog")
    if BELOW not in scene:
        scene[BELOW] = 0
    scene.id_properties_ui(BELOW).update(
        min=0, max=1, description="Under the horizon (the game always has land or sea there): "
                                  "0 the sky mirrored, 1 the dome's shader as is")


# ------------------------------------------------------------------ the atmosphere LUT
def _cache_dir():
    try:
        base = bpy.utils.user_resource('DATAFILES', path="fortnite_porting_mp", create=True)
    except Exception:
        base = os.path.join(os.path.expanduser("~"), ".fortnite_porting_mp")
    path = os.path.join(base, "time_of_day")
    os.makedirs(path, exist_ok=True)
    return path


DISTANT_ALTITUDE = 6.0      # km: r.SkyAtmosphere.DistantSkyLightLUT.Altitude


def _sphere(n=128):
    i = np.arange(n) + 0.5
    z = 1 - 2 * i / n
    phi = math.pi * (1 + 5 ** 0.5) * i
    r = np.sqrt(1 - z * z)
    return np.stack([r * np.cos(phi), r * np.sin(phi), z], -1)


def bake_lut(day):
    """The sky-view LUT atlas, HOUR_TILES tiles of LUT_W x LUT_H stacked bottom-up (tile i: hour i / 4,
    the sun on the day's own path), as an image; and the distant sky light every hour [(hour, rgb)]
    (UE's DistantSkyLightLut: the atmosphere's mean luminance over the sphere from 6 km, which the
    height fog adds). Both from the disk cache when this day's atmosphere was baked before."""
    params = [tod.atmosphere_params(day, i * 24.0 / HOUR_TILES) for i in range(HOUR_TILES)]
    elevations = [math.asin(max(-1.0, min(1.0, tod.sun_direction(day, i * 24.0 / HOUR_TILES)[2])))
                  for i in range(HOUR_TILES)]
    key = hashlib.sha1(json.dumps([LUT_VERSION, sm.LUT_W, sm.LUT_H, params, elevations], sort_keys=True,
                                  default=str).encode("utf-8")).hexdigest()[:16]
    name = "MP Sky View LUT %s" % key
    path = os.path.join(_cache_dir(), "sky_view_lut_%s.exr" % key)
    distant_path = path[:-4] + "_distant.json"
    if not (os.path.exists(path) and os.path.exists(distant_path)):
        import time
        t0 = time.time()
        per_hour = HOUR_TILES // 24
        dirs = _sphere()

        def tile(i):
            atm = sm.Atmosphere(params[i])
            el = elevations[i]
            sun = np.array([math.cos(el), 0.0, math.sin(el)])
            lum = atm.sky(sm.lut_directions(), sun, 0.2)
            far = atm.sky(dirs, sun, DISTANT_ALTITUDE).mean(0) if i % per_hour == 0 else None
            return lum, far

        with ThreadPoolExecutor(max(2, min(8, (os.cpu_count() or 4)))) as ex:
            done = list(ex.map(tile, range(HOUR_TILES)))
        atlas = np.concatenate([d[0] for d in done], axis=0)
        h, w, _ = atlas.shape
        rgba = np.concatenate([atlas, np.ones((h, w, 1))], -1).astype(np.float32)
        tmp = bpy.data.images.new(name + " (baking)", w, h, alpha=False, float_buffer=True)
        tmp.colorspace_settings.name = 'Non-Color'
        tmp.pixels.foreach_set(rgba.ravel())
        tmp.filepath_raw = path
        tmp.file_format = 'OPEN_EXR'
        tmp.save()
        bpy.data.images.remove(tmp)
        distant = [(i / per_hour, [float(x) for x in d[1]]) for i, d in enumerate(done) if d[1] is not None]
        distant.append((24.0, distant[0][1]))
        with open(distant_path, "w", encoding="utf-8") as f:
            json.dump(distant, f)
        _log("%s: sky atmosphere baked in %.0f s (cached for the next import)" % (day["name"], time.time() - t0))
    with open(distant_path, encoding="utf-8") as f:
        distant = [(h, tuple(c)) for h, c in json.load(f)]
    img = bpy.data.images.get(name)
    if img is None:
        img = bpy.data.images.load(path)
        img.name = name
        img.colorspace_settings.name = 'Non-Color'
        img.pack()
    return img, distant


def lut_group(day, img):
    """'MP Sky View <name>': the atmosphere's luminance along Direction, the sun along Sun Direction
    (any Z-up frame, the same for both), the two tiles of the hour blended."""
    name = "MP Sky View " + day["name"]
    t = bpy.data.node_groups.get(name)
    if t is not None and t.get("mp_lut") == img.name:
        return t
    if t is None:
        t = bpy.data.node_groups.new(name, "ShaderNodeTree")
    t.nodes.clear()
    t.interface.clear()
    t["mp_lut"] = img.name
    t.interface.new_socket("Luminance", in_out='OUTPUT', socket_type='NodeSocketColor')
    t.interface.new_socket("Direction", in_out='INPUT', socket_type='NodeSocketVector')
    t.interface.new_socket("Sun Direction", in_out='INPUT', socket_type='NodeSocketVector')
    t.interface.new_socket("Hour", in_out='INPUT', socket_type='NodeSocketFloat')
    N, L = t.nodes, t.links
    gi = N.new("NodeGroupInput"); gi.location = (-1600, 0)
    go = N.new("NodeGroupOutput"); go.location = (900, 0)
    rows = img.size[1]
    W, H = sm.LUT_W, sm.LUT_H
    pos = [0]

    def n(kind, **kw):
        node = N.new(kind)
        node.location = (-1300 + 120 * (pos[0] // 12), -60 * (pos[0] % 12))
        pos[0] += 1
        for k, v in kw.items():
            setattr(node, k, v)
        return node

    def m(op, a, b=None):
        node = n("ShaderNodeMath", operation=op)
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if hasattr(v, "node"):
                L.new(v, node.inputs[i])
            else:
                node.inputs[i].default_value = v
        return node.outputs[0]

    def vm(op, a, b=None):
        node = n("ShaderNodeVectorMath", operation=op)
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if hasattr(v, "node"):
                L.new(v, node.inputs[i])
            else:
                node.inputs[i].default_value = v
        return node.outputs["Value" if op in ("DOT_PRODUCT", "LENGTH") else "Vector"]

    d = vm('NORMALIZE', gi.outputs["Direction"])
    s = vm('NORMALIZE', gi.outputs["Sun Direction"])
    dsep = n("ShaderNodeSeparateXYZ"); L.new(d, dsep.inputs[0])
    ssep = n("ShaderNodeSeparateXYZ"); L.new(s, ssep.inputs[0])
    # v: elevation packed towards the horizon
    el = m('ARCSINE', m('MINIMUM', m('MAXIMUM', dsep.outputs[2], -1.0), 1.0))
    v = m('ADD', 0.5, m('MULTIPLY', m('MULTIPLY', 0.5, m('SIGN', el)), m('SQRT', m('DIVIDE', m('ABSOLUTE', el), math.pi / 2))))
    # u: azimuth from the sun's, folded to 0..pi
    dh = n("ShaderNodeCombineXYZ"); L.new(dsep.outputs[0], dh.inputs[0]); L.new(dsep.outputs[1], dh.inputs[1])
    sh = n("ShaderNodeCombineXYZ"); L.new(ssep.outputs[0], sh.inputs[0]); L.new(ssep.outputs[1], sh.inputs[1])
    cosphi = vm('DOT_PRODUCT', vm('NORMALIZE', dh.outputs[0]), vm('NORMALIZE', sh.outputs[0]))
    u = m('DIVIDE', m('ARCCOSINE', m('MINIMUM', m('MAXIMUM', cosphi, -1.0), 1.0)), math.pi)
    u = m('MINIMUM', m('MAXIMUM', u, 0.5 / W), 1.0 - 0.5 / W)
    vrow = m('MINIMUM', m('MAXIMUM', m('MULTIPLY', v, float(H)), 0.5), H - 0.5)
    f = m('MULTIPLY', m('FLOORED_MODULO', gi.outputs["Hour"], 24.0), HOUR_TILES / 24.0)
    k0 = m('FLOOR', f)
    k1 = m('FLOORED_MODULO', m('ADD', k0, 1.0), float(HOUR_TILES))
    a = m('SUBTRACT', f, k0)
    samples = []
    for k in (k0, k1):
        vv = m('DIVIDE', m('ADD', m('MULTIPLY', k, float(H)), vrow), float(rows))
        uv = n("ShaderNodeCombineXYZ"); L.new(u, uv.inputs[0]); L.new(vv, uv.inputs[1])
        tex = n("ShaderNodeTexImage", interpolation='Linear', extension='EXTEND')
        tex.image = img
        L.new(uv.outputs[0], tex.inputs[0])
        samples.append(tex.outputs["Color"])
    mix = n("ShaderNodeMix", data_type='RGBA')
    L.new(a, mix.inputs[0]); L.new(samples[0], mix.inputs[6]); L.new(samples[1], mix.inputs[7])
    L.new(mix.outputs[2], go.inputs[0])
    return t


# ------------------------------------------------------------------ the sun
def make_sun(day, collection, scene):
    """The day's Sun lamp: its rotation and colour driven by the hour, the path turned by
    ["mp_tod_sun_turn"]; the game's strength."""
    name = day["name"] + " Sun"
    light = bpy.data.lights.new(name, 'SUN')
    light.energy = tod.sun_intensity(day)
    light.angle = math.radians(0.53)
    sun = bpy.data.objects.new(name, light)
    collection.objects.link(sun)
    sun[KEY] = day["name"]
    sun[KEY_SUN] = True
    sun.rotation_mode = 'XYZ'
    samples, prev = [], None
    for i in range(int(round(24.0 / TOD_STEP)) + 1):
        t = i * TOD_STEP
        x, y, z = tod.sun_direction(day, t)
        tilt = math.acos(max(-1.0, min(1.0, z)))
        az = math.atan2(x, -y)
        if prev is not None:
            while az - prev > math.pi:
                az -= 2 * math.pi
            while az - prev < -math.pi:
                az += 2 * math.pi
        prev = az
        samples.append((t, tilt, az))
    for axis in range(3):
        fc = sun.driver_add("rotation_euler", axis)
        _scene_driver(fc, scene, HOUR, "hour")
        pts = [(0.0, 0.0), (24.0, 0.0)] if axis == 1 else [(t, tilt if axis == 0 else az) for t, tilt, az in samples]
        fc.keyframe_points.add(len(pts))
        for kp, co in zip(fc.keyframe_points, pts):
            kp.co = co
            kp.interpolation = 'BEZIER'
            kp.handle_left_type = kp.handle_right_type = 'AUTO_CLAMPED'
        fc.modifiers.new('CYCLES')
        fc.update()
    fc = sun.driver_add("delta_rotation_euler", 2)
    _scene_driver(fc, scene, SUN_TURN, "degrees")
    fc.keyframe_points.add(2)
    fc.keyframe_points[0].co = (0.0, 0.0)
    fc.keyframe_points[1].co = (360.0, 2.0 * math.pi)
    for kp in fc.keyframe_points:
        kp.interpolation = 'LINEAR'
    fc.extrapolation = 'LINEAR'
    fc.update()
    inten = day["tracks"].get("Sun/Intensity")
    if inten and tod.keyed(inten[0]):
        fc = light.driver_add("energy")
        _scene_driver(fc, scene, HOUR, "hour")
        pts = tod.samples(inten[0], per_segment=8)
        fc.keyframe_points.add(len(pts))
        for kp, (u, v) in zip(fc.keyframe_points, pts):
            kp.co = (u * 24.0, v)
            kp.interpolation = 'LINEAR'
        fc.modifiers.new('CYCLES')
        fc.update()
    elif inten:
        light.energy = tod.evaluate(inten[0], 12.0)
    chans = day["tracks"].get("Sun/LightColor")
    if chans:
        for axis, ch in enumerate(chans[:3]):
            fc = light.driver_add("color", axis)
            _scene_driver(fc, scene, HOUR, "hour")
            pts = tod.samples(ch, per_segment=16)
            fc.keyframe_points.add(len(pts))
            for kp, (u, v) in zip(fc.keyframe_points, pts):
                kp.co = (u * 24.0, min(1.0, max(0.0, v)))   # the light's FColor: the sequencer clamps its key to 0-1
                kp.interpolation = 'LINEAR'
            fc.modifiers.new('CYCLES')
            fc.update()
    else:
        light.color = [min(1.0, max(0.0, c)) for c in tod.sun_color(day, 12.0)[:3]]
    return sun


def _scene_driver(fc, scene, prop, name):
    """A driver curve over the scene's custom property (Blender 5 starts one with keys (0, 0) and
    (1, 1): cleared). The variable points at the scene: a context property gets no depsgraph
    relation and never updates."""
    for m in list(fc.modifiers):
        fc.modifiers.remove(m)
    drv = fc.driver
    drv.type = 'AVERAGE'
    for v in list(drv.variables):
        drv.variables.remove(v)
    var = drv.variables.new()
    var.name = name
    var.type = 'SINGLE_PROP'
    var.targets[0].id_type = 'SCENE'
    var.targets[0].id = scene
    var.targets[0].data_path = '["%s"]' % prop
    fc.keyframe_points.clear()


# ------------------------------------------------------------------ what the materials read
class TodEnv(MaterialEnv):
    """A sky dome slot of a time of day: the parameters its day sequence keys for the slot follow the
    scene's hour (the sun, the sky and collections come through the file's world groups, as for
    any exact material)."""

    def __init__(self, app, entry, objects, day, slot=None):
        super().__init__(app, entry, objects)
        self.day, self.slot = day, slot
        self.reusable = False

    def _attr(self, name):
        def make():
            with self.tr.at("Time of Day"):
                a = self.tr.node("ShaderNodeAttribute", name)
            a.attribute_type = 'VIEW_LAYER'
            a.attribute_name = name
            return Val(a.outputs["Fac"], 1)
        return self.once("attr " + name, make)

    def hour(self):
        return self._attr('["%s"]' % HOUR)

    def _day(self):
        return self.once("tod day", lambda: self.tr.binop('DIVIDE', self.tr.math(
            'FLOORED_MODULO', self.hour(), self.tr.const(24.0)), self.tr.const(24.0), label="day fraction"))

    def curve(self, ch, label):
        if not tod.keyed(ch):
            return self.tr.const(float(tod.evaluate(ch, 12.0)))
        with self.tr.at("Time of Day"):
            n = self.tr.node("ShaderNodeFloatCurve", label)
        mp = n.mapping
        mp.use_clip = False
        cv = mp.curves[0]
        pts = tod.samples(ch)
        cv.points[0].location = pts[0]
        cv.points[1].location = pts[-1]
        for px, py in pts[1:-1]:
            cv.points.new(px, py)
        for pt in cv.points:
            pt.handle_type = 'VECTOR'
        mp.update()
        n.inputs["Factor"].default_value = 1.0
        self.tr.link(self._day(), n.inputs["Value"])
        return Val(n.outputs["Value"], 1)

    def _follow(self, sock, ch, value, label):
        """A keyed channel: the day's curve. Its socket (the instance's value) scales it, so the
        value as it comes leaves the game's day and a tweak moves the whole day; a channel of value 0
        is shifted instead."""
        tr = self.tr
        curve = self.curve(ch, label)
        if abs(value) > 1e-6:
            return tr.binop('MULTIPLY', curve, tr.binop('MULTIPLY', sock, tr.const(1.0 / value)), label=label)
        return tr.binop('ADD', curve, sock, label=label)

    def _keyed_param(self, name):
        return self.day["material"].get("%s/%s" % (self.slot, name)) if self.slot else None

    def scalar(self, name, default):
        v = super().scalar(name, default)
        chans = self._keyed_param(name)
        if chans is None or self.tr.function is not None:
            # (in a function group: the root follows the day, then feeds the group)
            return v
        value = float(self.entry.get("scalars", {}).get(name, default))
        return self.once("tod P: " + name, lambda: self._follow(v, chans[0], value, name))

    def vector(self, name, rgba):
        v, alpha = super().vector(name, rgba)
        chans = self._keyed_param(name)
        if chans is None or self.tr.function is not None:
            return v, alpha
        value = tuple(self.entry.get("vectors", {}).get(name, rgba)) + (1.0,) * 4

        def make():
            socks = self.tr.comps(v)
            return self.tr.combine([self._follow(socks[i], c, float(value[i]), "%s %s" % (name, "RGB"[i]))
                                    for i, c in enumerate(chans[:3])])
        return self.once("tod V: " + name, make), alpha


class DomeEnv(TodEnv):
    """The sky dome's two slots. UE draws the dome around the camera, at 36 km: here what the view
    sees along the ray, and under the horizon the sky mirrored (["mp_tod_below"] 0); the sun and
    moon disc where the view ray crosses it."""

    def _below(self):
        """1 under the horizon, in Mirror mode: there CameraVectorWS (pixel to eye) points up."""
        def make():
            z = self.tr.comps(super(DomeEnv, self).camera_vector())[2]
            under = self.tr.math('GREATER_THAN', z, self.tr.const(0.0))
            mirror = self.tr.math('LESS_THAN', self._attr('["%s"]' % BELOW), self.tr.const(0.5))
            return self.tr.binop('MULTIPLY', under, mirror, label="mirrored under the horizon")
        return self.once("tod below", make)

    def camera_vector(self):
        def make():
            x, y, z = self.tr.comps(super(DomeEnv, self).camera_vector())
            flip = self.tr.binop('SUBTRACT', self.tr.const(1.0), self.tr.binop('MULTIPLY', self._below(), self.tr.const(2.0)))
            return self.tr.combine([x, y, self.tr.binop('MULTIPLY', z, flip)])
        return self.once("tod camvec", make)

    def view_dir(self):
        return self.once("tod view", lambda: self.tr.vmath('SCALE', self.camera_vector(), self.tr.const(-1.0), out_w=3))

    def world_position(self, camera_relative=False):
        p = self.once("tod wpos", lambda: self.tr.vmath('SCALE', self.view_dir(), self.tr.const(UE_DOME_RADIUS_CM), out_w=3))
        return p if camera_relative else self.tr.vmath('ADD', p, self.camera_position(), out_w=3)

    def actor_position(self, camera_relative=False):
        p = self.tr.const((0.0, 0.0, 0.0), 3)
        return self.tr.vmath('SUBTRACT', p, self.camera_position(), out_w=3) if camera_relative else p

    def vertex_color(self):
        def make():
            rgb, alpha = super(DomeEnv, self).vertex_color()
            tr = self.tr
            r, g, b = tr.comps(rgb)
            # SM_SkyDome_Ch6 paints R and G 1 from the horizon down, 0 from 15 deg up: a reflection
            # takes the value of the point it mirrors
            z = tr.math('ABSOLUTE', tr.comps(super(DomeEnv, self).camera_vector())[2])
            up = tr.math('MAXIMUM', tr.binop('SUBTRACT', tr.const(1.0), tr.binop('DIVIDE', z, tr.const(0.2588))), tr.const(0.0))
            m = self._below()
            r = tr.binop('ADD', r, tr.binop('MULTIPLY', tr.binop('SUBTRACT', up, r), m))
            g = tr.binop('ADD', g, tr.binop('MULTIPLY', tr.binop('SUBTRACT', up, g), m))
            return tr.combine([r, g, b]), alpha
        return self.once("tod col0", make)

    def uv(self, index):
        if self.slot == "SunMoon":
            return self.once("tod disc uv", self.disc_uv)
        return super().uv(index)

    def disc_uv(self):
        """Where the view ray crosses M_SundAndMoon_SDF's disc, as its UV. UE: A = sun + (0, 0, Horizon
        Offset); the disc's centre is A * 5e6 cm, its axes T1 = normalize(cross(Z, A)), T2 = cross(T1,
        A), its vertices 1.4 * Size * (y T1 + x T2) off the centre for local (x, y) within 100 cm, its
        UV (x, y) / 200 + 0.5."""
        tr = self.tr
        a = tr.vmath('ADD', tr.vmath('NORMALIZE', self.light_direction(), out_w=3),
                     tr.combine([tr.const(0.0), tr.const(0.0), self.scalar("Horizon Offset", 0.0)]), out_w=3)
        t1 = tr.vmath('NORMALIZE', tr.vmath('CROSS_PRODUCT', tr.const((0.0, 0.0, 1.0), 3), a, out_w=3), out_w=3)
        t2 = tr.vmath('CROSS_PRODUCT', t1, a, out_w=3)
        centre = tr.vmath('SCALE', a, tr.const(5.0e6), out_w=3)
        an = tr.vmath('NORMALIZE', a, out_w=3)
        v = self.view_dir()
        dist = tr.binop('DIVIDE', tr.vmath('DOT_PRODUCT', centre, an),
                        tr.math('MAXIMUM', tr.vmath('DOT_PRODUCT', v, an), tr.const(1e-4)))
        q = tr.vmath('SUBTRACT', tr.vmath('SCALE', v, dist, out_w=3), centre, out_w=3)
        k = tr.binop('MULTIPLY', self.scalar("Size", 3500.0), tr.const(1.4))
        lx = tr.binop('DIVIDE', tr.vmath('DOT_PRODUCT', q, t2), tr.binop('MULTIPLY', k, tr.vmath('DOT_PRODUCT', t2, t2)))
        ly = tr.binop('DIVIDE', tr.vmath('DOT_PRODUCT', q, t1), k)
        self._disc_local = (lx, ly, tr.vmath('DOT_PRODUCT', v, an))
        return tr.combine([tr.binop('ADD', tr.binop('DIVIDE', lx, tr.const(200.0)), tr.const(0.5)),
                           tr.binop('ADD', tr.binop('DIVIDE', ly, tr.const(200.0)), tr.const(0.5))])

    def disc_mask(self):
        """1 inside the 12-gon (inradius 96.6 cm), on the sun's side only."""
        tr = self.tr
        if not hasattr(self, "_disc_local"):
            self.uv(0)
        lx, ly, facing = self._disc_local
        r = tr.math('SQRT', tr.binop('ADD', tr.binop('MULTIPLY', lx, lx), tr.binop('MULTIPLY', ly, ly)))
        inside = tr.binop('SUBTRACT', tr.const(1.0), tr.math('GREATER_THAN', r, tr.const(96.6)))
        return tr.binop('MULTIPLY', inside, tr.math('GREATER_THAN', facing, tr.const(0.0)))

    def special_function(self, name, inputs):
        tr = self.tr
        if name == "MF_Storm_DarkeningCircle":
            # the storm's shadow on the sky: no storm here
            return {0: inputs[0] if inputs and inputs[0] is not None else tr.const(0.0)}
        return super().special_function(name, inputs)


# ------------------------------------------------------------------ the dome
def build_dome(app, sky_entry, sun_entry, day, dome, clouds=None):
    """The dome's material: its sky (slot 0) and, added where the view ray crosses it, its sun and
    moon disc (slot 1, whose faces go: the disc is drawn here); seen through the volumetric clouds'
    layer (`clouds`, clouds_volume's group) when the day has them."""
    from . import build
    mat = bpy.data.materials.new("MP %s Sky" % day["name"])
    nt = mat.node_tree
    nt.nodes.clear()
    root = bpy.data.node_groups.new(mat.name, "ShaderNodeTree")
    root.interface.new_socket("Emission", in_out='OUTPUT', socket_type='NodeSocketColor')
    # the slot the day sequence keys the sky under: "Skydome" on SM_SkyDome_Ch6, the mesh's own slot
    # name on others (Chapter 5's round dome: "WorldGridMaterial")
    slots = {k.split("/", 1)[0] for k in day["material"]}
    sky_slot = "Skydome" if "Skydome" in slots else next((x for x in sorted(slots) if x != "SunMoon"), "Skydome")
    env = DomeEnv(app, sky_entry or sun_entry, [dome], day, slot=sky_slot)
    env.root = root
    tr = Translator(root, env)
    env.h[0] = tr
    tr.section = ["Sky"]
    if sky_entry is not None:
        sky = tr.material_output(app.local(sky_entry["graph"]), "EmissiveColor")
    else:
        # no sky material (Festival S15's dome shows only its sun and moon): UE's atmosphere is the sky
        with tr.at("Sky"):
            sky = env.view_luminance(env.view_dir())
    total = sky
    if sun_entry is not None and sun_entry.get("graph"):
        env2 = DomeEnv(app, sun_entry, [dome], day, slot="SunMoon")
        env2.root = root
        env2.caller = "Sun and Moon"
        tr2 = Translator(root, env2)
        env2.h[0] = tr2
        tr2.functions = tr.functions
        tr2.graphs = tr.graphs
        tr2.section = ["Sun and Moon"]
        disc = tr2.material_group(app.local(sun_entry["graph"]), "EmissiveColor", "Sun and Moon",
                                  finish=lambda sub, v: sub.vmath('SCALE', v, env2.disc_mask(), out_w=3))
        with tr2.at("Output"):
            total = tr2.vmath('ADD', sky, disc, out_w=3, label="sky + sun and moon")
        for k, v in env2._params.items():
            env._params["Sun and Moon " + k] = v
        env.notes += [n for n in env2.notes if n not in env.notes]
    if clouds is not None:
        from . import clouds_volume
        away, eye = clouds_volume.view_nodes(root)
        cg = root.nodes.new("ShaderNodeGroup")
        cg.node_tree = clouds
        cg.label = "volumetric clouds"
        root.links.new(away, cg.inputs["Direction"])
        root.links.new(eye, cg.inputs["Camera"])
        with tr.at("Output"):
            total = tr.vmath('ADD', tr.vmath('SCALE', total, Val(cg.outputs["Transmittance"], 1), out_w=3),
                             Val(cg.outputs["Light"], 3), out_w=3, label="seen through the clouds")
    go = next((n for n in root.nodes if n.bl_idname == "NodeGroupOutput"), None) or root.nodes.new("NodeGroupOutput")
    tr.link(total, go.inputs[0])
    values = env.finish_parameters()
    for t in [ft.tree for ft in tr.functions.values()] + [root]:
        try:
            from . import layout
            layout.arrange(t)
        except Exception:
            pass
    g = nt.nodes.new("ShaderNodeGroup")
    g.node_tree = root
    g.location = (-400, 0)
    g.width = env.node_width()
    for ident, value in values:
        sock = next((s for s in g.inputs if s.identifier == ident), None)
        if sock is not None:
            try:
                sock.default_value = value
            except Exception:
                pass
    em = nt.nodes.new("ShaderNodeEmission"); em.location = (0, 0)
    out = nt.nodes.new("ShaderNodeOutputMaterial"); out.location = (200, 0)
    nt.links.new(g.outputs[0], em.inputs[0])
    nt.links.new(em.outputs[0], out.inputs["Surface"])
    mat.use_backface_culling = False
    mat[KEY] = day["name"]
    warnings = sorted(set(tr.warnings + [w for ft in tr.functions.values() for w in ft.tr.warnings]))
    return mat, env.notes + warnings


# ------------------------------------------------------------------ the world groups
def has_atmosphere(day):
    return "SkyAtmosphere" in day["components"]


def fill_sky_flat(day):
    """The file's sky group for a day without UE's atmosphere (Chapters 1-2): its sky light's colour
    over the day (the phases' SkyLightColor), times ["mp_tod_exposure"]."""
    t = world.sky_group()
    t.nodes.clear()
    N, L = t.nodes, t.links
    N.new("NodeGroupInput").location = (-700, 0)
    go = N.new("NodeGroupOutput"); go.location = (500, 0)
    chans = day["tracks"].get("SkyLight/LightColor")
    b = _B(t)
    hour = b.attr('["%s"]' % HOUR, "hour")
    frac = b.math('DIVIDE', b.math('FLOORED_MODULO', hour, 24.0), 24.0, label="day fraction")
    if chans:
        col = b.rgb([b.curve(tod.samples(c), frac, "sky light %s" % "RGB"[i]) for i, c in enumerate(chans[:3])], "sky light")
    else:
        col = b.rgb(list(world.FLAT_SKY), "sky light")
    ex = b.attr('["%s"]' % EXPOSURE, "sky exposure")
    sc = b.vmath('SCALE', col, scale=ex)
    L.new(sc, go.inputs[0])
    return t


def distant_flat(day):
    """The distant sky light (the fog's ambient part) of a day without an atmosphere: its sky light."""
    chans = day["tracks"].get("SkyLight/LightColor")
    hours = [i * 1.0 for i in range(25)]
    if not chans:
        return [(h, tuple(world.FLAT_SKY)) for h in hours]
    return [(h, tuple(tod.evaluate(c, h % 24.0) for c in chans[:3])) for h in hours]


def fill_sky(lut):
    """The file's sky group (world.SKY): the baked atmosphere along Direction under the sun, at the
    scene's hour, times ["mp_tod_exposure"]."""
    t = world.sky_group()
    t.nodes.clear()
    N, L = t.nodes, t.links
    gi = N.new("NodeGroupInput"); gi.location = (-700, 0)
    go = N.new("NodeGroupOutput"); go.location = (500, 0)
    sun = N.new("ShaderNodeGroup"); sun.node_tree = world.sun_group(); sun.location = (-500, -150)
    hour = N.new("ShaderNodeAttribute"); hour.attribute_type = 'VIEW_LAYER'; hour.attribute_name = '["%s"]' % HOUR
    hour.location = (-500, -300)
    g = N.new("ShaderNodeGroup"); g.node_tree = lut; g.location = (-250, 0)
    L.new(gi.outputs["Direction"], g.inputs["Direction"])
    L.new(sun.outputs["Direction"], g.inputs["Sun Direction"])
    L.new(hour.outputs["Fac"], g.inputs["Hour"])
    ex = N.new("ShaderNodeAttribute"); ex.attribute_type = 'VIEW_LAYER'; ex.attribute_name = '["%s"]' % EXPOSURE
    ex.location = (-250, -250)
    sc = N.new("ShaderNodeVectorMath"); sc.operation = 'SCALE'; sc.location = (100, 0)
    L.new(g.outputs[0], sc.inputs[0]); L.new(ex.outputs["Fac"], sc.inputs["Scale"])
    L.new(sc.outputs[0], go.inputs[0])
    return t


class _B:
    """Node helpers for a group built by hand."""

    def __init__(self, tree):
        self.t, self.N, self.L = tree, tree.nodes, tree.links

    def node(self, kind, label="", **props):
        n = self.N.new(kind)
        n.label = label
        for k, v in props.items():
            setattr(n, k, v)
        return n

    def feed(self, sock, v):
        if hasattr(v, "node"):
            self.L.new(v, sock)
        else:
            sock.default_value = v

    def math(self, op, a, b=None, c=None, label="", clamp=False):
        n = self.node("ShaderNodeMath", label or op.lower(), operation=op, use_clamp=clamp)
        for i, v in enumerate((a, b, c)):
            if v is not None:
                self.feed(n.inputs[i], v)
        return n.outputs[0]

    def vmath(self, op, a, b=None, label="", scale=None):
        n = self.node("ShaderNodeVectorMath", label or op.lower(), operation=op)
        self.feed(n.inputs[0], a)
        if b is not None:
            self.feed(n.inputs[1], b)
        if scale is not None:
            self.feed(n.inputs["Scale"], scale)
        return n.outputs["Value"] if op in ('DOT_PRODUCT', 'LENGTH', 'DISTANCE') else n.outputs["Vector"]

    def attr(self, name, label):
        return self.node("ShaderNodeAttribute", label, attribute_type='VIEW_LAYER', attribute_name=name).outputs["Fac"]

    def split(self, v, label=""):
        n = self.node("ShaderNodeSeparateXYZ", label)
        self.feed(n.inputs[0], v)
        return n.outputs

    def rgb(self, parts, label=""):
        n = self.node("ShaderNodeCombineColor", label)
        for i, p in enumerate(parts):
            self.feed(n.inputs[i], p)
        return n.outputs["Color"]

    def curve(self, pts, x, label):
        n = self.node("ShaderNodeFloatCurve", label)
        mp = n.mapping
        mp.use_clip = False
        cv = mp.curves[0]
        cv.points[0].location = pts[0]
        cv.points[1].location = pts[-1]
        for px, py in pts[1:-1]:
            cv.points.new(px, py)
        for pt in cv.points:
            pt.handle_type = 'VECTOR'
        mp.update()
        n.inputs["Factor"].default_value = 1.0
        self.feed(n.inputs["Value"], x)
        return n.outputs["Value"]


DIRECTIONAL_START = 10000.0          # UE's class default, cm


def fog_group(day, distant):
    """The file's height fog (world.FOG): UE's GetExponentialHeightFog (HeightFogCommon.ush), node for
    node, from fpv4_clouds' build_fog:

        RayOriginTerms = Density * 2^-(Falloff * (z_exclusion - FogHeight))   per layer
        LineIntegral   = RayOriginTerms * (1 - 2^-(Falloff * dz)) / (Falloff * dz) * length
        Factor         = max(saturate(2^-LineIntegral), 1 - FogMaxOpacity)
        Inscattering   = FogInscatteringLuminance + DistantSkyLight * SkyAtmosphereAmbientContributionColorScale
        Directional    = DirectionalInscatteringLuminance * saturate(view . sun)^Exponent
                         * (1 - 2^-(Shared * max(length - 10000, 0)))
        Fog Color      = Inscattering * (1 - Factor) + Directional        (colour x Factor + Fog Color)

    in UE cm, density and falloff / 1000 as UE scales the artist's values, the ray starting
    StartDistance out; what the day keys follows the hour. ["mp_tod_fog"] scales the density (unset:
    1; 0: no fog)."""
    t = bpy.data.node_groups.get(world.FOG)
    if t is None:
        t = bpy.data.node_groups.new(world.FOG, "ShaderNodeTree")
    t.nodes.clear()
    # (its sockets kept: the materials it fogs stay linked when another time of day refills it)
    IF = t.interface
    have = {(it.name, it.in_out) for it in IF.items_tree if it.item_type == 'SOCKET'}
    for name, io, kind, desc in (
            ("Factor", 'OUTPUT', 'NodeSocketFloat', ""), ("Fog Color", 'OUTPUT', 'NodeSocketColor', ""),
            ("Receiver Distance", 'INPUT', 'NodeSocketFloat',
             "UE cm from the camera to what is fogged; 0: the shaded point's own distance (the sky dome: 36 km)"),
            ("Mirror Below", 'INPUT', 'NodeSocketFloat', "1 folds rays that go under the horizon back up (the sky dome's mirrored half)")):
        if (name, io) not in have:
            IF.new_socket(name, in_out=io, socket_type=kind).description = desc
    b = _B(t)
    gi = b.node("NodeGroupInput")
    go = b.node("NodeGroupOutput")
    comp = day["components"].get("ExponentialHeightFog", {})

    # the ray
    geo = b.node("ShaderNodeNewGeometry", "geometry")
    cam = b.node("ShaderNodeCameraData", "camera")
    inc = b.split(geo.outputs["Incoming"], "to camera")
    view = b.vmath('SCALE', geo.outputs["Incoming"], scale=-1.0, label="view direction")
    vx = b.split(view, "view")
    under = b.math('LESS_THAN', vx[2], 0.0, label="under the horizon")
    fold = b.math('MULTIPLY', b.math('MULTIPLY', under, gi.outputs["Mirror Below"], label="mirrored"), -2.0)
    vz = b.math('MULTIPLY', vx[2], b.math('ADD', fold, 1.0, label="1 - 2 mirrored"), label="view z")
    d = b.node("ShaderNodeCombineXYZ", "view (mirrored)")
    b.feed(d.inputs[0], vx[0]); b.feed(d.inputs[1], vx[1]); b.feed(d.inputs[2], vz)
    d = d.outputs[0]
    dist_m = cam.outputs["View Distance"]
    cam_z = b.math('MULTIPLY_ADD', inc[2], dist_m, b.split(geo.outputs["Position"], "position")[2], label="camera z (m)")
    fog_z = float((comp.get("RelativeLocation") or {}).get("Z", 0.0))
    cam_z = b.math('SUBTRACT', b.math('MULTIPLY', cam_z, 100.0), fog_z, label="camera above the fog (cm)")
    real = b.math('MULTIPLY', dist_m, 100.0, label="distance (cm)")
    given = gi.outputs["Receiver Distance"]
    use_given = b.math('GREATER_THAN', given, 0.0, label="distance given")
    length = b.math('ADD', real, b.math('MULTIPLY', use_given, b.math('SUBTRACT', given, real)), label="CameraToReceiverLength")
    ray_z = b.math('MULTIPLY', vz, length, label="CameraToReceiver.z")
    start = float(comp.get("StartDistance", 0.0))
    t_ex = b.math('MINIMUM', b.math('DIVIDE', start, b.math('MAXIMUM', length, 1e-3)), 1.0, label="ExcludeIntersectionTime")
    ex_z = b.math('MULTIPLY_ADD', t_ex, ray_z, cam_z, label="ExclusionIntersectionZ")
    rest = b.math('SUBTRACT', 1.0, t_ex, label="1 - t")
    ray_len = b.math('MULTIPLY', rest, length, label="RayLength")
    ray_dz = b.math('MULTIPLY', rest, ray_z, label="RayDirectionZ")

    # the day's values
    hour = b.attr('["%s"]' % HOUR, "hour")
    frac = b.math('DIVIDE', b.math('FLOORED_MODULO', hour, 24.0), 24.0, label="day fraction")

    def value(name, default):
        chans = day["tracks"].get("ExponentialHeightFog/" + name)
        if chans is None:
            v = comp.get(name, default)
            if isinstance(v, dict):
                return b.rgb(list(tod.linear_color(v)), name)
            return float(v)
        outs = [b.curve(tod.samples(c), frac, "%s %s" % (name, "RGB"[i]) if len(chans) > 1 else name)
                if tod.keyed(c) else float(tod.evaluate(c, 12.0)) for i, c in enumerate(chans[:3])]
        return outs[0] if len(outs) == 1 else b.rgb(outs, name)

    falloff = value("FogHeightFalloff", 0.2)
    inscatter = value("FogInscatteringLuminance", {"R": 0.447, "G": 0.638, "B": 1.0})
    dir_lum = value("DirectionalInscatteringLuminance", {"R": 0.25, "G": 0.25, "B": 0.125})
    dir_exp = value("DirectionalInscatteringExponent", 4.0)
    ambient_scale = value("SkyAtmosphereAmbientContributionColorScale", {"R": 1.0, "G": 1.0, "B": 1.0})
    sky = b.rgb([b.curve([(h / 24.0, c[i]) for h, c in distant], frac, "DistantSkyLight %s" % "RGB"[i])
                 for i in range(3)], "DistantSkyLight")

    # the integral
    dens_mul = b.attr('["%s"]' % FOG, "fog (scene)")
    dens_mul = b.math('ADD', dens_mul, b.math('COMPARE', dens_mul, 0.0, 1e-6), label="fog (unset 1)")
    second = comp.get("SecondFogData") or {}
    density1 = value("FogDensity", 0.02)
    layers = [(density1, falloff, "layer 1"),
              (float(second.get("FogDensity", 0.0)), float(second.get("FogHeightFalloff", 0.2)), "layer 2")]
    shared = None
    for density, fall, lab in layers:
        if not hasattr(density, "node") and float(density) <= 0.0:
            continue
        f = b.math('DIVIDE', fall, 1000.0, label="%s falloff / 1000" % lab)
        power = b.math('MAXIMUM', b.math('MULTIPLY', f, ex_z), -127.0, label="%s exponent" % lab)
        origin = b.math('MULTIPLY', b.math('MULTIPLY', dens_mul, b.math('DIVIDE', density, 1000.0), label="%s density / 1000" % lab),
                        b.math('POWER', 2.0, b.math('MULTIPLY', power, -1.0)), label="%s RayOriginTerms" % lab)
        F = b.math('MAXIMUM', b.math('MULTIPLY', f, ray_dz), -127.0, label="%s Falloff" % lab)
        F = b.math('ADD', F, b.math('MULTIPLY', b.math('LESS_THAN', b.math('ABSOLUTE', F), 1e-4), 1e-4), label="%s Falloff (not 0)" % lab)
        li = b.math('DIVIDE', b.math('SUBTRACT', 1.0, b.math('POWER', 2.0, b.math('MULTIPLY', F, -1.0))), F, label="%s LineIntegral" % lab)
        term = b.math('MULTIPLY', origin, li, label="%s shared" % lab)
        shared = term if shared is None else b.math('ADD', shared, term, label="ExponentialHeightLineIntegralShared")
    if shared is None:
        shared = 0.0
    integral = b.math('MULTIPLY', shared, ray_len, label="ExponentialHeightLineIntegral")
    max_op = value("FogMaxOpacity", 1.0)
    factor = b.math('MAXIMUM', b.math('POWER', 2.0, b.math('MULTIPLY', integral, -1.0), clamp=True), b.math('SUBTRACT', 1.0, max_op),
                    label="ExpFogFactor")

    # the light
    exposure = b.attr('["%s"]' % EXPOSURE, "sky exposure")
    ambient = b.node("ShaderNodeMix", "sky ambient", data_type='RGBA', blend_type='MULTIPLY')
    ambient.inputs[0].default_value = 1.0
    b.feed(ambient.inputs[6], sky); b.feed(ambient.inputs[7], ambient_scale)
    colour = b.node("ShaderNodeMix", "InscatteringColor", data_type='RGBA', blend_type='ADD')
    colour.inputs[0].default_value = 1.0
    b.feed(colour.inputs[6], inscatter); b.feed(colour.inputs[7], ambient.outputs[2])
    colour = b.vmath('SCALE', colour.outputs[2], scale=exposure, label="x sky exposure")
    sun = b.node("ShaderNodeGroup", "World Sun"); sun.node_tree = world.sun_group()
    sun_b = b.vmath('MULTIPLY', sun.outputs["Direction"], (1.0, -1.0, 1.0), label="sun (Blender space)")
    lobe = b.math('POWER', b.math('MAXIMUM', b.vmath('DOT_PRODUCT', d, sun_b), 0.0, label="view . sun"), dir_exp, label="lobe")
    dir_int = b.math('MULTIPLY', shared, b.math('MAXIMUM', b.math('SUBTRACT', ray_len, DIRECTIONAL_START), 0.0),
                     label="directional integral")
    dir_amount = b.math('MULTIPLY', lobe, b.math('SUBTRACT', 1.0, b.math('POWER', 2.0, b.math('MULTIPLY', dir_int, -1.0), clamp=True)),
                        label="directional amount")
    directional = b.vmath('SCALE', b.vmath('SCALE', dir_lum, scale=dir_amount), scale=exposure, label="DirectionalInscattering")
    fog_rgb = b.vmath('ADD', b.vmath('SCALE', colour, scale=b.math('SUBTRACT', 1.0, factor, label="1 - factor")),
                      directional, label="FogColor")
    b.L.new(factor, go.inputs["Factor"])
    b.L.new(fog_rgb, go.inputs["Fog Color"])
    try:
        from . import layout
        layout.arrange(t)
    except Exception:
        pass
    return t


# ------------------------------------------------------------------ the world
def make_world(day):
    """The World: the sky along each direction (UE's SkyLight captures that sky for ambient light and
    reflections)."""
    w = bpy.data.worlds.new("MP %s Sky" % day["name"])
    w[KEY] = day["name"]
    nt = w.node_tree
    nt.nodes.clear()
    N, L = nt.nodes, nt.links
    geo = N.new("ShaderNodeNewGeometry"); geo.location = (-700, 0)
    away = N.new("ShaderNodeVectorMath"); away.operation = 'MULTIPLY'; away.location = (-500, 0)
    L.new(geo.outputs["Incoming"], away.inputs[0])
    away.inputs[1].default_value = (-1.0, 1.0, -1.0)     # away from the eye, in UE space (Y mirrored)
    # seen by the camera, under the horizon the sky mirrored (the game always has land or sea there;
    # as light, the atmosphere's ground)
    sep = N.new("ShaderNodeSeparateXYZ"); sep.location = (-700, 400)
    L.new(away.outputs[0], sep.inputs[0])
    absz = N.new("ShaderNodeMath"); absz.operation = 'ABSOLUTE'; absz.location = (-550, 400)
    L.new(sep.outputs[2], absz.inputs[0])
    mirrored = N.new("ShaderNodeCombineXYZ"); mirrored.location = (-400, 400)
    L.new(sep.outputs[0], mirrored.inputs[0]); L.new(sep.outputs[1], mirrored.inputs[1]); L.new(absz.outputs[0], mirrored.inputs[2])
    rays = N.new("ShaderNodeLightPath"); rays.location = (-700, 650)
    pick = N.new("ShaderNodeMix"); pick.data_type = 'VECTOR'; pick.location = (-300, 300)
    L.new(rays.outputs["Is Camera Ray"], pick.inputs["Factor"])
    L.new(away.outputs[0], pick.inputs[4]); L.new(mirrored.outputs[0], pick.inputs[5])
    g = N.new("ShaderNodeGroup"); g.node_tree = world.sky_group(); g.location = (-100, 0)
    L.new(pick.outputs[1], g.inputs["Direction"])
    bg = N.new("ShaderNodeBackground"); bg.location = (0, 0)
    out = N.new("ShaderNodeOutputWorld"); out.location = (200, 0)
    # the sun's disc, seen by the camera only (as light the lamp is the sun): the light over the
    # disc's solid angle (0.5357 degrees across), within it
    sun = N.new("ShaderNodeGroup"); sun.node_tree = world.sun_group(); sun.location = (-500, -250)
    dot = N.new("ShaderNodeVectorMath"); dot.operation = 'DOT_PRODUCT'; dot.location = (-300, -250)
    L.new(away.outputs[0], dot.inputs[0]); L.new(sun.outputs["Direction"], dot.inputs[1])
    half = math.radians(0.5357 / 2.0)
    inside = N.new("ShaderNodeMath"); inside.operation = 'GREATER_THAN'; inside.location = (-150, -250)
    L.new(dot.outputs["Value"], inside.inputs[0]); inside.inputs[1].default_value = math.cos(half)
    path = N.new("ShaderNodeLightPath"); path.location = (-300, -450)
    cam = N.new("ShaderNodeMath"); cam.operation = 'MULTIPLY'; cam.location = (0, -300)
    L.new(inside.outputs[0], cam.inputs[0]); L.new(path.outputs["Is Camera Ray"], cam.inputs[1])
    disc = N.new("ShaderNodeVectorMath"); disc.operation = 'SCALE'; disc.location = (100, -250)
    L.new(sun.outputs["Color"], disc.inputs[0])
    per = N.new("ShaderNodeMath"); per.operation = 'MULTIPLY'; per.location = (100, -400)
    L.new(cam.outputs[0], per.inputs[0]); per.inputs[1].default_value = 1.0 / (2.0 * math.pi * (1.0 - math.cos(half)))
    L.new(per.outputs[0], disc.inputs["Scale"])
    add = N.new("ShaderNodeVectorMath"); add.operation = 'ADD'; add.location = (-100, 0)
    L.new(g.outputs[0], add.inputs[0]); L.new(disc.outputs[0], add.inputs[1])
    L.new(add.outputs[0], bg.inputs["Color"])
    L.new(bg.outputs[0], out.inputs["Surface"])
    return w


# ------------------------------------------------------------------ the import
def build_legacy_dome(app, day, dome, entry):
    """A legacy day's dome (Chapters 1-3): each phase's sky material (built as any exact material),
    shown by the phase's weight at the hour - the phases cross-fading over their transitions (tod.phase_weights)."""
    from . import build
    phases = day["legacy"]["phases"]
    by_path = {}
    for i, p in enumerate(phases):
        if p["sky"]:
            by_path.setdefault(p["sky"], []).append(i)
    notes = []
    mat = bpy.data.materials.new("MP %s Sky" % day["name"])
    mat[KEY] = day["name"]
    nt = mat.node_tree
    nt.nodes.clear()
    b = _B(nt)
    out = b.node("ShaderNodeOutputMaterial", "output")
    hour = b.attr('["%s"]' % HOUR, "hour")
    frac = b.math('DIVIDE', b.math('FLOORED_MODULO', hour, 24.0), 24.0, label="day fraction")
    ts = [i * 0.125 for i in range(193)]
    weights = [tod.phase_weights(day, t) for t in ts]
    total = None
    for path, idx in by_path.items():
        e = entry(path)
        if e is None:
            continue
        built, n = build.build_one(e, app, [dome])
        notes += n
        src = next((x for x in built.node_tree.nodes if x.bl_idname == "ShaderNodeGroup" and x.node_tree), None)
        if src is None:
            continue
        g = nt.nodes.new("ShaderNodeGroup")
        g.node_tree = src.node_tree
        g.label = path.rsplit(".", 1)[-1]
        g.width = src.width
        for si, so in zip(g.inputs, src.inputs):
            if hasattr(so, "default_value"):
                try:
                    si.default_value = so.default_value
                except Exception:
                    pass
        shader = next((o for o in g.outputs if o.type == 'SHADER'), None)
        if shader is None:
            continue
        pts = [(t / 24.0, sum(w[i] for i in idx)) for t, w in zip(ts, weights)]
        w = b.curve(pts, frac, "%s weight" % g.label)
        black = b.node("ShaderNodeEmission", "none")
        black.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
        mix = b.node("ShaderNodeMixShader", "x weight")
        b.L.new(w, mix.inputs[0]); b.L.new(black.outputs[0], mix.inputs[1]); b.L.new(shader, mix.inputs[2])
        if total is None:
            total = mix.outputs[0]
        else:
            add = b.node("ShaderNodeAddShader", "+")
            b.L.new(total, add.inputs[0]); b.L.new(mix.outputs[0], add.inputs[1])
            total = add.outputs[0]
        bpy.data.materials.remove(built)
    if total is not None:
        b.L.new(total, out.inputs["Surface"])
    mat.use_backface_culling = False
    try:
        from . import layout
        layout.arrange(nt)
    except Exception:
        pass
    return mat, notes


def _material_paths(mesh):
    """Material slot -> game path, from the export's mesh (its override materials over its own)."""
    paths = {}
    for m in mesh.get("Materials") or []:
        paths[m.get("Slot", len(paths))] = m.get("Path")
    for m in mesh.get("OverrideMaterials") or []:
        paths[m.get("Slot", 0)] = m.get("Path")
    return paths


def store_day(mesh, root):
    """The day and the scene's hour only: what the UE bridge renders a Bridge import's sky from."""
    node = mesh.get("MPTimeOfDay")
    if not node:
        return None
    day = tod.parse(node)
    ensure_props(bpy.context.scene)
    root[KEY] = day["name"]
    world.set_day(day)
    return day


def finish(context, mesh, root, children):
    """Once a time of day's meshes are imported (`children`: each one's export and object): its sun,
    atmosphere, fog, sky and clouds on one hour - and every exact material in the file with them
    (they read the sun, the sky and collections through the world groups)."""
    from .hook import _session
    from . import build
    day = store_day(mesh, root)
    if day is None:
        return
    scene = bpy.context.scene
    app = _session(context)["app"]
    collection = root.users_collection[0] if root.users_collection else scene.collection
    sun = make_sun(day, collection, scene)
    world.sun_group(sun)
    if has_atmosphere(day):
        img, distant = bake_lut(day)
        fill_sky(lut_group(day, img))
    else:
        distant = distant_flat(day)
        fill_sky_flat(day)
    world.refresh_collections()
    fog_group(day, distant)
    entries = {}

    def entry(path):
        if not path:
            return None
        if path not in entries:
            try:
                entries[path] = dict(app.get("material", path))
            except Exception as e:
                _log("%s: %s" % (path.split("/")[-1], e))
                entries[path] = None
        return entries[path]

    notes = []
    built = {}
    clouds = 0
    cloud_layer = None
    try:
        from . import clouds_volume
        cloud_layer = clouds_volume.make(app, day, entry)
    except Exception as ex:
        _log("%s: volumetric clouds: %s" % (day["name"], ex))
    for data, obj in children:
        if obj is None or obj.type != 'MESH':
            continue
        paths = _material_paths(data)
        if max(abs(float((data.get("Scale") or {}).get(k, 1.0))) for k in "XYZ") < 0.01:
            # a legacy manager's sun, moon and star meshes, which it places and scales at run time
            obj.hide_render = obj.hide_viewport = True
            continue
        if day.get("legacy") and "SkyDome" in (data.get("Path") or ""):
            mat, n = build_legacy_dome(app, day, obj, entry)
            notes += n
            obj.data.materials.clear()
            obj.data.materials.append(mat)
            for prop in ("visible_shadow", "visible_diffuse", "visible_volume_scatter"):
                if hasattr(obj, prop):
                    setattr(obj, prop, False)
            obj[KEY] = day["name"]
            continue
        if "SkyDome" in (data.get("Path") or ""):
            # the day's own dome materials (a collection's swap tracks) over the exported mesh's
            for i, ref in enumerate(((day.get("components") or {}).get("SkyDome") or {}).get("OverrideMaterials") or []):
                if tod._path(ref):
                    paths[i] = tod._path(ref)
            sky_entry, sun_entry = entry(paths.get(0)), entry(paths.get(1))
            if sky_entry is not None and sun_entry is None and _is_disc(sky_entry):
                # the dome's only material is its sun and moon disc: the sky is the atmosphere
                sky_entry, sun_entry = None, sky_entry
            if sky_entry is None and sun_entry is None:
                continue
            mat, n = build_dome(app, sky_entry, sun_entry, day, obj, clouds=cloud_layer)
            notes += n
            _close_dome(obj)
            world.apply_fog(mat, receiver=UE_DOME_RADIUS_CM, mirror=1.0)
            _drop_slot_faces(obj, 1)
            obj.data.materials.clear()
            obj.data.materials.append(mat)
            for prop in ("visible_shadow", "visible_diffuse", "visible_volume_scatter"):
                if hasattr(obj, prop):
                    setattr(obj, prop, False)
            obj[KEY] = day["name"]
            continue
        # a cloud: its exact materials (they follow the day through the world groups), no shadow
        for i, slot in enumerate(obj.material_slots):
            path = paths.get(i)
            e = entry(path)
            if e is None:
                continue
            if path not in built:
                try:
                    built[path] = build.build_one(e, app, [obj])
                    notes += built[path][1]
                except Exception as ex:
                    _log("%s: %s" % (path.split("/")[-1], ex))
                    built[path] = (None, [])
            if built[path][0] is not None:
                slot.link = 'OBJECT'
                slot.material = built[path][0]
        if hasattr(obj, "visible_shadow"):
            obj.visible_shadow = False
        obj[KEY] = day["name"]
        clouds += 1
    # the file's other exact materials (a map imported before) in the fog too
    fogged = sum(1 for m in bpy.data.materials if world.apply_fog(m))
    scene.world = make_world(day)
    _reach(scene)
    scene.update_tag()
    for n in sorted(set(notes)):
        if "function groups shared" not in n:
            _log("%s: %s" % (day["name"], n))
    _log("%s: sun, sky, %d clouds%s, height fog and World on the scene's Time of Day (hour %.2f; set it in the "
         "Time of Day panel)%s" % (day["name"], clouds, " and volumetric clouds" if cloud_layer is not None else "", scene[HOUR],
                                    "; %d earlier materials follow it too" % fogged if fogged else ""))


def _is_disc(entry):
    """A sun and moon disc material (M_SundAndMoon_SDF, M_SundAndCresMoon, M_SundAndMoon_S15_Inst...)."""
    names = " ".join(str(entry.get(k) or "") for k in ("name", "master", "path")).lower()
    return "sundandmoon" in names or "sundandcresmoon" in names or "sunandmoon" in names


def _close_dome(obj):
    """A half dome (open under the horizon: in game the land is there) closed by its mirror image:
    a camera over the clouds looking down still sees the dome (its clouds, the sky under the
    horizon) and not the World through the hole."""
    import bmesh
    zs = [v.co.z for v in obj.data.vertices]
    if not zs:
        return
    lo, hi = min(zs), max(zs)
    if hi <= 0.0 or lo < -0.02 * hi:
        return
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    dup = bmesh.ops.duplicate(bm, geom=list(bm.verts) + list(bm.edges) + list(bm.faces))
    verts = [g for g in dup["geom"] if isinstance(g, bmesh.types.BMVert)]
    for v in verts:
        v.co.z = 2.0 * lo - v.co.z
    bmesh.ops.reverse_faces(bm, faces=[g for g in dup["geom"] if isinstance(g, bmesh.types.BMFace)])
    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=1e-4 * hi)
    bm.to_mesh(obj.data)
    bm.free()


def _drop_slot_faces(obj, index):
    import bmesh
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.material_index == index], context='FACES')
    bm.to_mesh(obj.data)
    bm.free()


def _reach(scene, far=60000.0):
    """The camera and the viewports see the dome (36 km) and the clouds."""
    if scene.camera is not None and scene.camera.type == 'CAMERA':
        scene.camera.data.clip_end = max(scene.camera.data.clip_end, far)
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == 'VIEW_3D':
                for space in area.spaces:
                    if space.type == 'VIEW_3D':
                        space.clip_end = max(space.clip_end, far)
