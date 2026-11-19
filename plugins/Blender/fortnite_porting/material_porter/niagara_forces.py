"""The module player's (niagara_graph) forces and collision: what each adds to the particles' force, drag and speed
limit before they are solved."""
import numpy as np


def _noise(p, frequency, seed):
    """A smooth, divergence-free-looking field in [-1, 1]^3 (curl noise's look: swirling, not random per frame)."""
    k = 2 * np.pi / max(float(frequency), 1e-3)
    s = seed * 1.618
    x, y, z = p[:, 0] * k, p[:, 1] * k, p[:, 2] * k
    return np.stack([np.sin(y + s) * np.cos(z * 0.7 + s), np.sin(z + 2 * s) * np.cos(x * 0.7 + s), np.sin(x + 3 * s) * np.cos(y * 0.7 + s)], axis=1)


def _gravity(e, i, p, q, **_):
    p["Force"] += i.get("Gravity", (0.0, 0.0, -980.0), q, 3, unknown=0.0) * p["Mass"][:, None]


def _acceleration(e, i, p, q, **_):
    p["Force"] += i.get("Acceleration", 0.0, q, 3, unknown=0.0) * p["Mass"][:, None]


def _drag(e, i, p, q, **_):
    p["Drag"] += i.get("Drag", 1.0, q)[:, 0]


def _curl(e, i, p, q, **_):
    strength = i.get("Noise Strength", 100.0, q)[:, 0]
    frequency = float(i.get("Noise Frequency", 50.0, q)[0, 0])
    seed = float(i.get("Random Seed", 0.0, q)[0, 0])
    field = _noise(p["Position"] + e.age * 10.0, frequency, seed)
    p["Force"] += field * strength[:, None] * p["Mass"][:, None]


def _apply_initial_forces(e, i, p, q, **_):
    p["Velocity"] = p["Velocity"] + p["Force"] / np.maximum(p["Mass"], 1e-6)[:, None] * e.system.dt
    p["Velocity"] = p["Velocity"] / (1.0 + p["Drag"][:, None] * e.system.dt)


def _point_attraction(e, i, p, q, **_):
    name = "AttractorPosition" if i.has("AttractorPosition") else "Attractor Position"
    target = i.get(name, 0.0, q, 3, unknown=np.nan)
    if np.isnan(target).any():
        return      # wired to what isn't worked out here (often the player): no pull rather than one to a made-up point
    away = target + i.get("Attractor Position Offset", 0.0, q, 3, unknown=0.0) - p["Position"]
    distance = np.linalg.norm(away, axis=1)
    radius = np.maximum(i.get("Attraction Radius", 200.0, q)[:, 0], 1e-6)
    falloff = np.clip(1.0 - distance / radius, 0.0, 1.0) ** i.get("Falloff Exponent", 1.0, q)[:, 0]
    strength = (i.get("AttractionStrength", 100.0, q) if i.has("AttractionStrength") else i.get("Attraction Strength", 100.0, q))[:, 0]
    p["Force"] += away / np.maximum(distance, 1e-6)[:, None] * (strength * falloff)[:, None]
    if i.has("Kill Within Radius") and bool(i.get("Kill Within Radius", 0.0, q)[0, 0]):
        # those that reached it: one born inside (the target a game-set point left at its default) plays on
        reach = i.get("Kill Radius", 10.0, q)[:, 0]
        before = np.linalg.norm(away + p["Velocity"] * e.system.dt, axis=1)
        inside = (distance < reach) & (before >= reach) & (p["Age"] > 0)       # not on the update of its birth tick
        p["Age"][inside] = p["Lifetime"][inside]


def _vortex(e, i, p, q, **_):
    axis = i.get("Vortex Axis", (0.0, 0.0, 1.0), q, 3)
    axis = axis / np.maximum(np.linalg.norm(axis, axis=1, keepdims=True), 1e-6)
    out = p["Position"] - i.get("Vortex Origin", 0.0, q, 3, unknown=0.0) - i.get("Vortex Origin Offset", 0.0, q, 3, unknown=0.0)
    out = out - axis * np.sum(out * axis, axis=1, keepdims=True)        # off the axis, across it
    distance = np.linalg.norm(out, axis=1)
    weight = np.ones(q.n)
    if i.switch("Use Influence Falloff", False):
        radius = np.maximum(i.get("Influence Falloff Radius", 100.0, q)[:, 0], 1e-6)
        weight = np.clip(1.0 - distance / radius, 0.0, 1.0) ** i.get("Influence Falloff Exponent", 1.0, q)[:, 0]
    inward = -out / np.maximum(distance, 1e-6)[:, None]
    around = np.cross(axis, -inward)
    p["Force"] += (around * i.get("Vortex Force Amount", 100.0, q) + inward * i.get("Origin Pull Amount", 0.0, q)) * weight[:, None]


def _jitter(e, i, p, q, dt=0.0, **_):
    if dt:
        p["Position"] = p["Position"] + (e.system.rng.random((q.n, 3)) * 2.0 - 1.0) * i.get("Jitter Amount", 1.0, q, 3)


def _collision(e, i, p, q, **_):
    # its Kill On Collision input counts only when the static switch turns it on
    kill = "KillOnCollision" in i.module.switches and bool(i.switch("KillOnCollision")) and bool(i.get("Kill On Collision", 1.0, q)[0, 0])
    e.collide = (i.get("Restitution", 0.25, q)[:, 0], i.get("Friction", 0.0, q)[:, 0], kill)


def _limit(e, i, p, q, **_):
    p["Limit"] = np.minimum(p["Limit"], i.get("Velocity Limit", np.inf, q)[:, 0])


FORCES = {
    "GravityForce": _gravity, "AccelerationForce": _acceleration, "Drag": _drag, "CurlNoiseForce": _curl, "LimitVelocity": _limit,
    "ApplyInitialForces": _apply_initial_forces, "PointAttractionForce": _point_attraction, "VortexForce": _vortex,
    "JitterPosition": _jitter, "Collision": _collision,
}
