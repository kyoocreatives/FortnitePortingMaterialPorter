"""A Niagara system's GPU emitters, approximated (when its shader can't run here: niagara_gpu).

A GPU emitter's particles are simulated by a compute shader that the cook keeps only compiled, so
there is no script to run and no module settings. What the asset does keep is used: how many
particles it spawns (the spawn info, which the system's scripts work out on the CPU), its renderers
and materials, and the curves its modules sample (by name: sprite scale, float curves feeding the
dynamic material parameter, colour). Where the particles go is not kept, so they don't move: a still
crowd around the emitter, as many as would be alive at once, each at its own point of its life (the
curve values there). That gives the effect's look without invented motion.

An emitter made here looks like a scripted one to what plays it (niagara.Emitter's name, layout,
data and tick), as niagara_stateless's do.
"""
import numpy as np

from .niagara_vm import F
from .niagara_stateless import ATTRIBUTES

RANDOMS = 16
LIFETIME = 1.25             # s: particle life, a stand-in (number alive at once = spawned per second x this)
SIZE = (4.0, 9.0)           # cm: sprite width (length along its velocity is half again)
SPREAD = (0.1, 0.22)        # fraction of the fixed bounds' reach: how far from the emitter particles stand
AGES = (0.2, 0.8)           # points of their lives the particles stand at (not newborn, not fading)
RATE = 12.0                 # /s: spawn rate when the system's scripts never ask it to (its trigger is
                            # something the replay doesn't feed, e.g. Eternal Wanderer's hair globs)


def _sample(curve, x):
    """A curve data interface (niagara.Curve) at x, per channel."""
    lut, last = curve.lut, float(curve.last)
    at = np.clip((np.asarray(x, np.float64) - float(curve.start)) * float(curve.scale) * last, 0.0, last)
    lo = np.floor(at).astype(int)
    hi = np.minimum(lo + 1, int(last))
    f = (at - lo)[:, None]
    return lut[lo] * (1 - f) + lut[hi] * f


class Emitter:
    """A GPU emitter of a system; its particles are worked out from what the asset keeps."""

    def __init__(self, system, index, handle, export, version):
        from . import niagara
        self.system, self.index, self.name, self.id = system, index, handle["Name"], handle["Id"]
        self.export, self.version = export, version
        self.local = bool(version.get("bLocalSpace", False))
        self.layout = niagara.Layout([{"Name": n, "TypeDef": {"ClassStructOrEnum": {"ObjectName": "Class'%s'" % t}}} for n, t in ATTRIBUTES])
        self.data = self.layout.buffer()
        self.state, self.age, self.spawned, self.born = niagara.ACTIVE, 0.0, 0, 0
        self.block = bytearray(niagara.EMITTER_SIZE)
        self.events, self.handlers = {}, []
        self.infos = [n for n, v in system.layout.vars.items() if v[0] == "NiagaraSpawnInfo" and n.startswith(self.name + ".")]
        bounds = version.get("FixedBounds") or {}
        lo, hi = bounds.get("Min") or {}, bounds.get("Max") or {}
        reach = min(abs(float(lo.get(k, -100.0))) for k in "XYZ") if lo else 100.0
        self.reach = max(min(reach, min(float(hi.get(k, 100.0)) for k in "XYZ") if hi else reach), 10.0)
        # the curves its modules sample, keyed by what they are named after
        self.curves = {}
        for key, cooked in system.cooked.items():
            if key[0] != handle["Id"]:
                continue
            for d in (cooked.get("CookedScriptRuntimeCompiledData") or {}).get("ResolvedDataInterfaces") or []:
                curve = system.interface(d.get("ResolvedDataInterface"))
                if getattr(curve, "lut", None) is not None:
                    self.curves[str(d.get("Name", "")).split(self.name + ".", 1)[-1]] = curve
        self.birth = np.zeros(0)
        self.random = np.zeros((0, RANDOMS))
        self.asked = False          # whether the system's scripts ever spawned it
        self.guessed = False        # whether the spawn rate is the stand-in RATE
        self.left = 0.0

    def fill(self):
        pass

    @property
    def pending(self):
        return self.system.asked == 0

    def _curve(self, name, life, width):
        for key, curve in self.curves.items():
            if key.startswith(name):
                v = _sample(curve, life)
                return v[:, :width] if v.shape[1] >= width else np.repeat(v[:, :1], width, axis=1)
        return None

    def tick(self, dt):
        from . import niagara
        system = self.system
        state = system.read(self.name + ".ExecutionState")
        self.state = int(state[0]) if state is not None else niagara.ACTIVE
        born = 0
        if self.state == niagara.ACTIVE and system.asked == niagara.ACTIVE:
            for name in self.infos:
                i0 = system.layout.vars[name][2]
                count = int(system.data.ints[i0, 0])
                if count > 0:
                    self.asked = True
                    born += count
            if not self.asked:
                n = dt * RATE * self.system.spawn_scale(self.name) + self.left
                born = int(n)
                self.left = n - born
                self.guessed = self.guessed or born > 0
        self.age += dt
        self.born = born
        if born:
            self.birth = np.concatenate([self.birth, np.full(born, self.age)])
            self.spawned += born
        # as many as would be alive: those born within one lifetime
        self.birth = self.birth[self.age - self.birth < LIFETIME]
        n = len(self.birth)
        if n > len(self.random):
            self.random = np.concatenate([self.random, system.rng.random((n - len(self.random), RANDOMS))])
        self._state(n)

    def _state(self, n):
        if not n:
            self.data.count = 0
            return
        r = self.random[:n]         # per-particle values, kept so a particle stands still between frames
        life = AGES[0] + (AGES[1] - AGES[0]) * r[:, 0]
        # a point on the upper half of a shell around the emitter (most effects rise: smoke, sparks,
        # hair from a neck socket), facing away from it (what a velocity-aligned sprite lines up with)
        z = r[:, 1]
        angle = r[:, 2] * 2 * np.pi
        ring = np.sqrt(np.maximum(0.0, 1.0 - z * z))
        direction = np.stack([np.cos(angle) * ring, np.sin(angle) * ring, z], axis=1)
        distance = (SPREAD[0] + (SPREAD[1] - SPREAD[0]) * r[:, 3]) * self.reach
        position = direction * distance[:, None]
        velocity = direction * 10.0
        width = SIZE[0] + (SIZE[1] - SIZE[0]) * r[:, 7]
        size = np.stack([width, width * 1.5], axis=1)
        scale = self._curve("ScaleSpriteSize", life, 1)
        if scale is not None:
            size = size * scale
        color = np.ones((n, 4))
        rgb = self._curve("VectorFromCurve", life, 3)
        if rgb is not None:
            color[:, :3] = rgb
        dynamic = np.ones((n, 4))
        for i, name in enumerate(("FloatFromCurve.", "FloatFromCurve001", "FloatFromCurve002", "FloatFromCurve003")):
            v = self._curve(name, life, 1)
            if v is not None:
                dynamic[:, i] = v[:, 0]
        data = self.data
        data.reserve(n)
        data.count = n
        put = self._put
        put("Position", position)
        put("Velocity", velocity)
        put("Color", color)
        put("SpriteSize", size)
        put("SpriteRotation", np.zeros((n, 1)))
        put("Scale", np.ones((n, 3)))
        put("MeshOrientation", np.tile(np.array([0.0, 0.0, 0.0, 1.0]), (n, 1)))
        put("DynamicMaterialParameter", dynamic)
        for i in (1, 2, 3):
            put("DynamicMaterialParameter%d" % i, np.ones((n, 4)))
        put("SubImageIndex", np.zeros((n, 1)))
        put("NormalizedAge", life[:, None])
        put("MaterialRandom", r[:, 8:9])
        put("RibbonWidth", np.full((n, 1), 10.0))

    def _put(self, name, values):
        _, f0, _, nf, _ = self.layout.vars[name]
        self.data.floats[f0:f0 + nf, :len(values)] = np.asarray(values, F).T

    def attribute(self, name):
        v = self.layout.vars.get(name)
        if v is None:
            return None
        _, f0, i0, nf, ni = v
        rows = self.data.floats[f0:f0 + nf] if nf else self.data.ints[i0:i0 + ni]
        return rows[:, :self.data.count]
