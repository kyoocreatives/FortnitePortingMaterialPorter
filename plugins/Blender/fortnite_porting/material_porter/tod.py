"""A time of day (Fortnite's TODM) as its day sequences key it: read from the export's node, evaluated
the way UE evaluates its curves. Pure Python (no bpy), from fpv4_clouds' tod.py and extract_tod.py.

The node (FortnitePorting's MaterialPorter.TimeOfDay.Node): Actors, the day sequence actor's class
chain (child first) and Sequences, the ones its collection always plays (Bias: a higher one's key
wins), each package as CUE4Parse writes its exports. Out of them (`parse`):

    tracks      "<binding>/<property>" -> channels: a colour [R, G, B(, A)], a float [value]
                (Sun/LightColor, SkyAtmosphere/RayleighScattering, ExponentialHeightFog/...)
    material    "<slot>/<parameter>" -> channels: the sky dome's material tracks (Skydome, SunMoon) and
                the volumetric cloud's (VolumetricCloud)
    collections "<collection path>" -> {"<parameter>": channels}: material parameter collections
    sun         root_roll / root_pitch / root_yaw (SunRoot), sun_angle (the actor's SunAngle)
    components  the actor's components' properties, child over parent ("SkyAtmosphere", "Sun", ...),
                plus the switches and asset swaps the sequences hold over the day
    types       component -> its class ("DirectionalLightComponent"); parents: a construction script
                component -> the one it hangs under; rotations: a component other than SunRoot turned
                over the day -> roll, pitch, yaw channels
    actor       the class default object's own properties, child over parent

A channel is {"keys": [[hour, value, interp, arrive, leave]...], "default"}: interp 0 linear,
1 constant, 2 cubic; tangents per hour.

The sun, as the sequence moves it: SunRoot turns by roll R(t), pitch 0, yaw Y(t); the light under it
pitches by -SunAngle(t). The noon sun stands (90 - R) up; at night the same light is the moon.
"""
import math
import re


def _index(ref):
    """An export's index from an ObjectPath ("/Game/...DS_X.42")."""
    try:
        return int(str(ref["ObjectPath"]).rsplit(".", 1)[1])
    except (KeyError, ValueError, IndexError, TypeError):
        return None


def _channel(ch, per_hour):
    keys = []
    for t, v in zip(ch.get("Times", []), ch.get("Values", [])):
        t = (t["Value"] if isinstance(t, dict) else t) / per_hour
        tan = v.get("Tangent", {}) if isinstance(v, dict) else {}
        keys.append([round(t, 6), v["Value"] if isinstance(v, dict) else v,
                     v.get("InterpMode", 2) if isinstance(v, dict) else 2,
                     tan.get("ArriveTangent", 0.0) * per_hour,
                     tan.get("LeaveTangent", 0.0) * per_hour])
    default = ch.get("DefaultValue") if ch.get("bHasDefaultValue") else None
    return {"keys": keys, "default": default}


def _rgb(section, per_hour, alpha=False):
    names = ("RedCurve", "GreenCurve", "BlueCurve") + (("AlphaCurve",) if alpha else ())
    return [_channel(section.get(k) or {}, per_hour) for k in names]


def _per_hour(movie_scene):
    """Ticks per hour: a day sequence plays its day over its playback range."""
    try:
        upper = movie_scene["PlaybackRange"]["Value"]["UpperBound"]["Value"]["Value"]
        if upper > 0:
            return upper / 24.0
    except (KeyError, TypeError):
        pass
    return 800000.0


def _sequence(seq, out):
    """One sequence's tracks into `out` (an earlier one's keys give way)."""
    def at(ref):
        i = _index(ref)
        return seq[i] if i is not None and 0 <= i < len(seq) else {}

    movie = next((x for x in seq if x.get("Type") == "MovieScene"), None)
    if movie is None:
        return
    ms = movie.get("Properties", {})
    per_hour = _per_hour(ms)
    names = {p["Guid"]: p["Name"] for p in ms.get("Possessables", []) if "Guid" in p}

    # collections: master tracks
    for ref in ms.get("Tracks", []):
        t = at(ref)
        if t.get("Type") != "MovieSceneMaterialParameterCollectionTrack":
            continue
        tp = t.get("Properties", {})
        mpc = (tp.get("MPC") or {}).get("ObjectPath", "").rsplit(".", 1)[0]
        params = out["collections"].setdefault(mpc, {})
        for s in tp.get("Sections", []):
            sp = at(s).get("Properties", {})
            for c in sp.get("ColorParameterNamesAndCurves", []):
                params[c["ParameterName"]] = _rgb(c, per_hour, alpha=True)
            for c in sp.get("ScalarParameterNamesAndCurves", []):
                params[c["ParameterName"]] = [_channel(c.get("ParameterCurve") or {}, per_hour)]
            for c in sp.get("VectorParameterNamesAndCurves", []):
                params[c["ParameterName"]] = [_channel(c.get(k) or {}, per_hour) for k in ("XCurve", "YCurve", "ZCurve")]

    for b in ms.get("ObjectBindings", []):
        owner = names.get(b.get("ObjectGuid"), "")
        for ref in b.get("Tracks", []):
            t = at(ref)
            tp = t.get("Properties", {})
            kind = t.get("Type", "")
            prop = (tp.get("PropertyBinding") or {}).get("PropertyName")
            info = tp.get("MaterialInfo") or {}
            slot = info.get("MaterialSlotName")
            if not slot and str(info.get("MaterialType", "")).endswith("VolumetricCloudMaterial"):
                slot = "VolumetricCloud"   # the cloud component's material (no slot)
            for s in tp.get("Sections", []):
                sec = at(s)
                sp = sec.get("Properties", {})
                if kind == "MovieSceneBoolTrack" and prop:
                    # a switch held over the day (cave days turn the sun's shadows and the sky light's capture off):
                    # its first key, else its default (omitted when false)
                    bc = sp.get("BoolCurve") or {}
                    vals = bc.get("Values") or [bc.get("DefaultValue", False)]
                    out["components"].setdefault(owner, {})[prop] = bool(vals[0])
                elif kind == "MovieSceneObjectPropertyTrack" and prop:
                    # an asset swap held over the day (LEGO caves key their sky light's cubemap): its first key
                    oc = sp.get("ObjectChannel") or {}
                    vals = [v for v in (oc.get("Values") or []) if isinstance(v, dict)]
                    ref = ((vals[0] if vals else oc.get("DefaultValue")) or {}).get("HardPtr")
                    if isinstance(ref, dict) and ref.get("ObjectPath"):
                        out["components"].setdefault(owner, {})[prop] = ref
                elif kind == "MovieScenePrimitiveMaterialTrack":
                    # a material swap (Asteria, Ch4 UEFN, Del Mar domes): the section's material, constant over the day
                    mc = sp.get("MaterialChannel") or {}
                    vals = [v for v in (mc.get("Values") or []) if isinstance(v, dict)]
                    ref = ((vals[0] if vals else mc.get("DefaultValue")) or {}).get("HardPtr")
                    if isinstance(ref, dict) and ref.get("ObjectPath"):
                        mats = out["components"].setdefault(owner, {}).setdefault("OverrideMaterials", [])
                        idx = int(info.get("MaterialSlotIndex", 0))
                        mats.extend([None] * (idx + 1 - len(mats)))
                        mats[idx] = ref
                elif kind == "MovieScene3DTransformTrack":
                    if owner == "SunRoot":
                        out["sun"]["root_roll"] = _channel(sp.get("Rotation") or {}, per_hour)
                        out["sun"]["root_pitch"] = _channel(sp.get("Rotation[1]") or {}, per_hour)
                        out["sun"]["root_yaw"] = _channel(sp.get("Rotation[2]") or {}, per_hour)
                    else:
                        # another component turned over the day (LEGO Sprout's moon): roll, pitch, yaw
                        out.setdefault("rotations", {})[owner] = [
                            _channel(sp.get(k) or {}, per_hour) for k in ("Rotation", "Rotation[1]", "Rotation[2]")]
                elif prop == "SunAngle" and "FloatCurve" in sp:
                    out["sun"]["sun_angle"] = _channel(sp["FloatCurve"], per_hour)
                elif prop and "RedCurve" in sp:
                    out["tracks"]["%s/%s" % (owner, prop)] = _rgb(sp, per_hour)
                elif prop and "FloatCurve" in sp:
                    out["tracks"]["%s/%s" % (owner, prop)] = [_channel(sp["FloatCurve"], per_hour)]
                elif prop and "Curves" in sp:
                    # a vector (a post process's grading FVector4): one channel per component used
                    used = int(sp.get("ChannelsUsed") or tp.get("NumChannelsUsed") or 4)
                    curves = ["Curves"] + ["Curves[%d]" % i for i in range(1, used)]
                    out["tracks"]["%s/%s" % (owner, prop)] = [_channel(sp.get(k) or {}, per_hour) for k in curves]
                elif slot:
                    for e in sp.get("ScalarParameterInfosAndCurves", []):
                        out["material"]["%s/%s" % (slot, e["ParameterInfo"]["Name"])] = \
                            [_channel(e.get("ParameterCurve") or {}, per_hour)]
                    for e in sp.get("ColorParameterInfosAndCurves", []):
                        out["material"]["%s/%s" % (slot, e["ParameterInfo"]["Name"])] = _rgb(e, per_hour, alpha=True)


def _component_name(name):
    return re.sub(r"_GEN_VARIABLE$", "", name or "")


def parse(node):
    """The day's data out of the export's MPTimeOfDay node."""
    out = {"name": node.get("Name") or "Time of Day", "actor": {}, "components": {}, "types": {}, "parents": {},
           "tracks": {}, "material": {}, "collections": {}, "sun": {}}
    # the classes, parent first: a child's values over its parent's
    for exports in reversed(node.get("Actors") or []):
        for x in exports:
            if not isinstance(x, dict):
                continue
            props = x.get("Properties") or {}
            # struct by struct: a child's package keeps only what differs from its parent's (a post
            # process's Settings: the overrides it changes), the rest is the parent's
            if str(x.get("Name", "")).startswith("Default__"):
                _deep_update(out["actor"], props)
            elif x.get("Type", "").endswith("Component") and x.get("Name"):
                name = _component_name(x["Name"])
                _deep_update(out["components"].setdefault(name, {}), props)
                out["types"][name] = x["Type"]
            elif x.get("Type") == "SCS_Node" and props.get("InternalVariableName") and props.get("ParentComponentOrVariableName"):
                # what a construction script component hangs under (Ch8's SunOnAtmosphere under SunRoot)
                out["parents"][props["InternalVariableName"]] = props["ParentComponentOrVariableName"]
    for seq in sorted(node.get("Sequences") or [], key=lambda s: s.get("Bias", 0)):
        _sequence(seq.get("Exports") or [], out)
    if not node.get("Sequences") and "LightAndFogPhaseSettings" in out["actor"]:
        _legacy(out, node)
    return out


# ------------------------------------------------------------------ before day sequences
PHASE_KEYS = ["LightAndFogPhaseSettings"] + ["LightAndFogPhaseSettings[%d]" % i for i in (1, 2, 3)]
LEGACY_STEP = 0.25          # hours between the samples the phases are turned into


def _deep_update(dst, src):
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict) and "ObjectName" not in v:
            _deep_update(dst[k], v)
        else:
            dst[k] = v


def _rotator_forward(r):
    p, y = math.radians(float(r.get("Pitch", 0.0))), math.radians(float(r.get("Yaw", 0.0)))
    return (math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), math.sin(p))


def _path(ref):
    if not isinstance(ref, dict) or not ref.get("ObjectPath"):
        return None
    on = str(ref.get("ObjectName", ""))
    name = on.split("'")[1] if "'" in on else None
    base = ref["ObjectPath"].rsplit(".", 1)[0]
    return "%s.%s" % (base, name or base.rsplit("/", 1)[-1])


def _minutes(ph, side, length):
    """A phase's TransitionIn/Out in hours: its minutes, else its percentage of the phase's length
    (the editor keeps both in step: minutes = percentage x length x 60)."""
    m = ph.get("Transition%sTimeInMinutes" % side)
    if m is not None:
        return float(m) / 60.0
    return float(ph.get("PercentageTransition%s" % side, 0.0)) * float(length)


def _legacy(out, node):
    """A time of day manager from before day sequences (Chapters 1 to 3: TODM_*): four phases -
    morning, day, evening, night - each beginning at an hour, with its sun (colour, brightness), sky
    light colour, height fog and sky dome material. Two phases cross-fade around the hour the second
    begins: over the first one's TransitionOut minutes before it and the second one's TransitionIn
    minutes after (`phase_weights`). The sun turns from its sunrise rotation to its sunset one over the
    day, the moon back across at night. Turned into what the day sequences give: sampled tracks, a sun
    path, and the phases."""
    raw = [{} for _ in PHASE_KEYS]
    for exports in reversed(node.get("Actors") or []):
        for x in exports:
            if isinstance(x, dict) and str(x.get("Name", "")).startswith("Default__"):
                props = x.get("Properties") or {}
                for i, k in enumerate(PHASE_KEYS):
                    if isinstance(props.get(k), dict):
                        _deep_update(raw[i], props[k])
    begins = [raw[i].get("TimePhaseBegins") for i in range(4)]
    lengths = [raw[i].get("PhaseLengthInHours") for i in range(4)]
    for i in range(4):
        if begins[i] is None:
            prev = (i - 1) % 4
            begins[i] = ((begins[prev] or 0.0) + (lengths[prev] or 6.0)) % 24.0
    for i in range(4):
        if lengths[i] is None:
            lengths[i] = (begins[(i + 1) % 4] - begins[i]) % 24.0 or 6.0
    phases = []
    for i, ph in enumerate(raw):
        phases.append({
            "begin": float(begins[i]) % 24.0, "length": float(lengths[i]),
            "in": _minutes(ph, "In", lengths[i]),
            "out": _minutes(ph, "Out", lengths[i]),
            "sky": _path(ph.get("SkyMaterialInstance")), "stars": _path(ph.get("StarMapMaterialInstance")),
            "values": ph,
        })
    out["legacy"] = {"phases": phases}
    ts = [i * LEGACY_STEP for i in range(int(round(24.0 / LEGACY_STEP)) + 1)]
    weights = [phase_weights(out, t) for t in ts]

    def track(get, width):
        vals = [get(p["values"]) for p in phases]
        first = next((v for v in vals if v is not None), None)
        if first is None:
            return None
        vals = [v if v is not None else first for v in vals]
        chans = []
        for k in range(width):
            keys = []
            for t, w in zip(ts, weights):
                keys.append([t, float(sum(wi * (v[k] if width > 1 else v) for wi, v in zip(w, vals))), 0, 0.0, 0.0])
            chans.append({"keys": keys, "default": None})
        return chans

    def dl(ph):
        return ph.get("DirectionalLightValues") or {}

    def fog(ph):
        return ph.get("ExpHeightFogValues") or {}

    def sky_light(ph):
        c = (ph.get("SkyLightValues") or {}).get("SkyLightColor")
        if not c:
            return None
        return tuple(x * float(c.get("A", 1.0)) for x in linear_color(c))

    made = {
        "Sun/LightColor": track(lambda ph: linear_color(dl(ph)["LightColor"]) if dl(ph).get("LightColor") else None, 3),
        "Sun/Intensity": track(lambda ph: dl(ph).get("Brightness"), 1),
        "SkyLight/LightColor": track(sky_light, 3),
    }
    for field, name, width in (("FogDensity", "FogDensity", 1), ("FogHeightFalloff", "FogHeightFalloff", 1),
                               ("FogMaxOpacity", "FogMaxOpacity", 1), ("StartDistance", "StartDistance", 1),
                               ("DirectionalInscatteringStartDistance", "DirectionalInscatteringStartDistance", 1),
                               ("DirectionalInscatteringExponent", "DirectionalInscatteringExponent", 1),
                               ("DirectionalInscatteringColor", "DirectionalInscatteringLuminance", 3),
                               ("FogInscatteringColor", "FogInscatteringLuminance", 3)):
        if width == 1:
            made["ExponentialHeightFog/" + name] = track(lambda ph, f=field: fog(ph).get(f), 1)
        else:
            made["ExponentialHeightFog/" + name] = track(lambda ph, f=field: linear_color(fog(ph)[f]) if f in fog(ph) else None, 3)
    for k, v in made.items():
        if v is not None:
            out["tracks"][k] = v
    # the components under the names the day sequences' actors give them
    comps = out["components"]
    for legacy, name in (("SkyAtmosphereComponent", "SkyAtmosphere"), ("DayNightDirectionalLightComponent", "Sun"),
                         ("ActiveHeightFogComponent", "ExponentialHeightFog"), ("SkyLightComponent", "SkyLight")):
        if legacy in comps and name not in comps:
            comps[name] = comps[legacy]
    comps.setdefault("Sun", {})["Intensity"] = 1.0
    # the sun: its sunrise rotation as the morning begins, its sunset one as the night does; the
    # moon back across the sky over the night
    actor = out["actor"]
    rp = actor.get("SunriseDirectionalLightRotation") or {"Pitch": -23.0, "Yaw": -30.0}
    sp = actor.get("SunsetDirectionalLightRotation") or {"Pitch": -160.0, "Yaw": 28.0}

    def norm(a):
        a = float(a) % 360.0
        return a - 360.0 if a > 180.0 else a
    p0, y0, p1, y1 = norm(rp.get("Pitch", 0)), float(rp.get("Yaw", 0)), norm(sp.get("Pitch", 0)), float(sp.get("Yaw", 0))
    if p1 > p0:
        p1 -= 360.0
    tb, te = phases[0]["begin"], phases[3]["begin"]
    day_len = (te - tb) % 24.0 or 18.0
    path = []
    for t in ts:
        x = (t - tb) % 24.0
        if x <= day_len:
            f = x / day_len
            pitch, yaw = p0 + (p1 - p0) * f, y0 + (y1 - y0) * f
        else:
            f = (x - day_len) / (24.0 - day_len)
            pitch, yaw = p1 + (p0 - p1) * f, y1 + (y0 - y1) * f
        fwd = _rotator_forward({"Pitch": pitch, "Yaw": yaw})
        path.append([t, -fwd[0], -fwd[1], -fwd[2]])
    out["sun"] = {"path": path}


def phase_weights(d, t):
    """How much of each of a legacy day's four phases shows at hour t. Phase i cross-fades into phase
    i+1 over [begin(i+1) - out(i), begin(i+1) + in(i+1)] (smoothstep), out = the first phase's
    TransitionOut, in = the second's TransitionIn; outside those windows one phase shows alone. The
    game's own blend is native code (AFortTimeOfDayManager): this reads the phase fields as named."""
    phases = d["legacy"]["phases"]
    n = len(phases)
    t = t % 24.0
    w = [0.0] * n
    for i in range(n):
        prev, cur = phases[(i - 1) % n], phases[i]
        b = cur["begin"]
        # a phase's two transitions share its length
        out_h = prev["out"] if "out" in prev else _minutes(prev.get("values") or {}, "Out", prev["length"])  # older imports
        out_h = min(float(out_h), 0.5 * prev["length"])
        in_h = min(float(cur["in"]), 0.5 * cur["length"])
        span = out_h + in_h
        x = (t - (b - out_h)) % 24.0
        if span > 0.0 and x < span:
            s = x / span
            f = s * s * (3 - 2 * s)
            w = [0.0] * n
            w[(i - 1) % n] = 1.0 - f
            w[i] = f
            return w
    # no cross-fade at t: the phase t is in
    cur = None
    for i, p in enumerate(phases):
        if (t - p["begin"]) % 24.0 < p["length"]:
            cur = i
            break
    if cur is None:
        cur = min(range(n), key=lambda i: (t - phases[i]["begin"]) % 24.0)
    w[cur] = 1.0
    return w


# ------------------------------------------------------------------ evaluation
def evaluate(ch, t):
    """FMovieSceneFloatChannel at hour t: constant extrapolation, per-key
    linear / constant / cubic, cubic as a Bezier with the tangents at 1/3."""
    keys = ch["keys"]
    if not keys:
        return ch["default"] if ch["default"] is not None else 0.0
    if t <= keys[0][0]:
        return keys[0][1]
    if t >= keys[-1][0]:
        return keys[-1][1]
    for k0, k1 in zip(keys, keys[1:]):
        if k0[0] <= t <= k1[0]:
            t0, v0, mode, _, leave = k0
            t1, v1, _, arrive, _ = k1
            dt = t1 - t0
            if dt <= 0.0 or mode == 1:
                return v0
            s = (t - t0) / dt
            if mode == 0:
                return v0 + (v1 - v0) * s
            p1 = v0 + leave * dt / 3.0
            p2 = v1 - arrive * dt / 3.0
            u = 1.0 - s
            return u * u * u * v0 + 3 * u * u * s * p1 + 3 * u * s * s * p2 + s * s * s * v1
    return keys[-1][1]


def keyed(ch):
    """Whether a channel changes over the day (one key or none: a constant)."""
    vals = [k[1] for k in ch["keys"]]
    return len(vals) > 1 and max(vals) - min(vals) > 1e-9


def samples(ch, per_segment=4):
    """(day fraction, value) points for a Float Curve: every key, plus `per_segment` evaluated
    points inside each segment, plus both ends of the day."""
    keys = ch["keys"]
    ts = {0.0, 24.0}
    for k0, k1 in zip(keys, keys[1:]):
        for i in range(per_segment + 1):
            ts.add(round(k0[0] + (k1[0] - k0[0]) * i / per_segment, 6))
    ts.update(round(k[0], 6) for k in keys)
    return [(t / 24.0, evaluate(ch, t)) for t in sorted(ts) if 0.0 <= t <= 24.0]


def track(d, name, t, default=None):
    chans = d["tracks"].get(name)
    if chans is None:
        return default
    return tuple(evaluate(c, t) for c in chans)


def component(d, name, prop, default=None):
    return d["components"].get(name, {}).get(prop, default)


def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def linear_color(v, default=(1.0, 1.0, 1.0)):
    """FLinearColor as is; an FColor (0-255, sRGB) converted to linear."""
    if not isinstance(v, dict):
        return default
    if isinstance(v.get("R"), int) and max(v.get("R", 0), v.get("G", 0), v.get("B", 0)) > 1:
        return tuple(srgb_to_linear(v[k] / 255.0) for k in "RGB")
    return tuple(float(v.get(k, 0.0)) for k in "RGB")


# UE 5 SkyAtmosphereComponent class defaults, for what neither the sequence nor the actor sets
UE_ATMOSPHERE = {
    "BottomRadius": 6360.0, "AtmosphereHeight": 60.0, "MultiScatteringFactor": 1.0,
    "RayleighScatteringScale": 0.0331, "RayleighScattering": {"R": 0.175287, "G": 0.409607, "B": 1.0},
    "RayleighExponentialDistribution": 8.0,
    "MieScatteringScale": 0.003996, "MieScattering": {"R": 1.0, "G": 1.0, "B": 1.0},
    "MieAbsorptionScale": 0.000444, "MieAbsorption": {"R": 1.0, "G": 1.0, "B": 1.0},
    "MieAnisotropy": 0.8, "MieExponentialDistribution": 1.2,
    "OtherAbsorptionScale": 0.001881, "OtherAbsorption": {"R": 0.345561, "G": 1.0, "B": 0.045189},
    "OtherTentDistribution": {"TipAltitude": 25.0, "TipValue": 1.0, "Width": 15.0},
    "SkyLuminanceFactor": {"R": 1.0, "G": 1.0, "B": 1.0},
    "SkyAndAerialPerspectiveLuminanceFactor": {"R": 1.0, "G": 1.0, "B": 1.0},
}


def atmosphere_params(d, t):
    """The atmosphere at hour t: the sequences' keys over the actor's own component values over
    UE's defaults; and the sun's colour times its intensity."""
    def c(prop):
        return component(d, "SkyAtmosphere", prop, UE_ATMOSPHERE.get(prop))

    def colour(prop):
        k = track(d, "SkyAtmosphere/" + prop, t)
        return list(k[:3]) if k is not None else list(linear_color(c(prop)))

    def scalar(prop):
        k = track(d, "SkyAtmosphere/" + prop, t)
        return float(k[0]) if k is not None else float(c(prop))

    tent = dict(UE_ATMOSPHERE["OtherTentDistribution"])
    tent.update(c("OtherTentDistribution") or {})
    lum = [a * b for a, b in zip(linear_color(c("SkyLuminanceFactor")), colour("SkyAndAerialPerspectiveLuminanceFactor"))]
    return {
        "ground_radius": float(c("BottomRadius")),
        "height": float(c("AtmosphereHeight")),
        "rayleigh": [x * scalar("RayleighScatteringScale") for x in colour("RayleighScattering")],
        "rayleigh_height": scalar("RayleighExponentialDistribution"),
        "mie_scattering": [x * scalar("MieScatteringScale") for x in colour("MieScattering")],
        "mie_absorption": [x * scalar("MieAbsorptionScale") for x in colour("MieAbsorption")],
        "mie_height": scalar("MieExponentialDistribution"),
        "mie_g": scalar("MieAnisotropy"),
        "ozone": [x * scalar("OtherAbsorptionScale") for x in colour("OtherAbsorption")],
        "ozone_tent": (float(tent["TipAltitude"]), float(tent["TipValue"]), float(tent["Width"])),
        "ms_factor": float(c("MultiScatteringFactor")),
        "ground_albedo": linear_color(c("GroundAlbedo"), (0.4, 0.4, 0.4)),
        "luminance_factor": lum,
        "sun": [sun_intensity(d, t) * x for x in sun_color(d, t)],
    }


def sun_intensity(d, t=None):
    """The sun's intensity: the day's keyed one at hour t where it keys it, else the actor's."""
    k = track(d, "Sun/Intensity", t) if t is not None else None
    return float(k[0]) if k is not None else float(component(d, "Sun", "Intensity", 10.0))


def sun_color(d, t):
    k = track(d, "Sun/LightColor", t)
    return tuple(k[:3]) if k is not None else linear_color(component(d, "Sun", "LightColor"))


def sun_direction_ue(d, t):
    """Direction to the sun in UE world space (left-handed, Z up)."""
    sun = d["sun"]
    if "path" in sun:
        path = sun["path"]
        t = t % 24.0
        for a, b in zip(path, path[1:]):
            if a[0] <= t <= b[0]:
                f = (t - a[0]) / max(b[0] - a[0], 1e-9)
                v = [a[k] + (b[k] - a[k]) * f for k in (1, 2, 3)]
                n = math.sqrt(sum(x * x for x in v)) or 1.0
                return tuple(x / n for x in v)
        return tuple(path[-1][1:4])
    if "sun_angle" not in sun:
        # no path: the actor's own light direction
        ld = d["actor"].get("LightDirection") or {"X": 0.32, "Y": -0.47, "Z": 0.82}
        v = (float(ld["X"]), float(ld["Y"]), float(ld["Z"]))
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return tuple(x / n for x in v)
    roll = math.radians(evaluate(sun["root_roll"], t)) if "root_roll" in sun else 0.0
    yaw = math.radians(evaluate(sun["root_yaw"], t)) if "root_yaw" in sun else 0.0
    a = math.radians(evaluate(sun["sun_angle"], t))
    cr, sr, cy, sy = math.cos(roll), math.sin(roll), math.cos(yaw), math.sin(yaw)
    # FRotationMatrix rows for (pitch 0, yaw, roll); the light's forward in SunRoot space is
    # (cos(-a), 0, sin(-a)); world = x * X + z * Z
    fx, fz = math.cos(a), -math.sin(a)
    X = (cy, sy, 0.0)
    Z = (-sr * sy, sr * cy, cr)
    fwd = tuple(fx * X[i] + fz * Z[i] for i in range(3))
    return tuple(-v for v in fwd)


def sun_direction(d, t):
    """Direction to the sun in Blender space: FP mirrors UE's Y."""
    x, y, z = sun_direction_ue(d, t)
    return (x, -y, z)
