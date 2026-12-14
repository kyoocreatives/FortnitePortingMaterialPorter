"""An effect's controls (the side panel's Effect Controls): its density, overall and per emitter, its
simulation speed and its User parameters. A change replays the effect; the UE bridge sends the same
values (fx.effect "controls" and "user")."""
import bpy

from .. import effects

DELAY = 0.4         # s: a slider drag replays once, after it settles
_waiting = set()    # names of the effects to replay
_seen = {}          # effect name: its User values as last drawn


def root_of(obj):
    """The effect an empty belongs to: itself, or an emitter's parent."""
    while obj is not None and obj.get(effects.KEY) != "System":
        obj = obj.parent
    return obj


def emitter_nodes(root):
    return [n for n in root.children if n.get(effects.KEY_EMITTER)]


def spawn_scales(root, names):
    """Each emitter's spawn count scale: the effect's density times the emitter's own."""
    overall = float(getattr(root, "fpmp_fx_density", 1.0))
    own = {n[effects.KEY_EMITTER]: float(getattr(n, "fpmp_fx_density", 1.0)) for n in emitter_nodes(root)}
    return {name: overall * own.get(name, 1.0) for name in names}


def apply(root, system):
    system.time_scale = max(float(getattr(root, "fpmp_fx_speed", 1.0)), 0.01)
    system.spawn_scales = spawn_scales(root, [h["Name"] for h in system.handles])


def user_values(root):
    return tuple((k, tuple(v) if hasattr(v, "__len__") and not isinstance(v, str) else v)
                 for k, v in sorted(root.items()) if k.startswith(("User.", "NPC.")))


def schedule(root):
    _waiting.add(root.name)
    if bpy.app.timers.is_registered(_replay):
        bpy.app.timers.unregister(_replay)
    bpy.app.timers.register(_replay, first_interval=DELAY)


def _replay():
    from .play import play
    from ..hook import _log
    for name in list(_waiting):
        _waiting.discard(name)
        root = bpy.data.objects.get(name)
        if root is None:
            continue
        try:
            for line in play(root):
                _log(line)
        except Exception as e:
            _log("%s: not replayed (%s: %s)" % (name, type(e).__name__, e))
        _seen[name] = user_values(root)
        root.update_tag()       # the UE bridge sends it again
    return None


def user_changed(root):
    """Called as the panel draws: a User value edited since replays the effect (custom properties have no update)."""
    now = user_values(root)
    before = _seen.setdefault(root.name, now)
    if before != now:
        _seen[root.name] = now
        schedule(root)


def _changed(self, context):
    root = root_of(self)
    if root is not None:
        schedule(root)


def register():
    bpy.types.Object.fpmp_fx_density = bpy.props.FloatProperty(
        name="Density", default=1.0, min=0.0, soft_max=4.0, update=_changed,
        description="Particles spawned, times this (on the effect: every emitter; on an emitter: that one)")
    bpy.types.Object.fpmp_fx_speed = bpy.props.FloatProperty(
        name="Speed", default=1.0, min=0.01, soft_max=4.0, update=_changed,
        description="The effect's simulation speed: 2 plays it twice as fast")


def unregister():
    if bpy.app.timers.is_registered(_replay):
        bpy.app.timers.unregister(_replay)
    del bpy.types.Object.fpmp_fx_density
    del bpy.types.Object.fpmp_fx_speed
