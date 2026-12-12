"""Camera cull for scatter layers without the active camera (scatter.py). A Geometry Nodes Active Camera node ties every
scatter modifier to the camera: each camera move re-evaluated every layer, with Camera Cull on or off (a map's grass:
seconds per move). The layers read input "Cull Camera" instead, an empty (PROXY, in no collection) set only on the
layers that cull. The empty follows the scene camera in steps of STEP x the nearest Cull End, at most every
MIN_INTERVAL s, and exactly while a render runs (a Copy Location constraint, from render_init to render_complete)."""
import time

import bpy

from . import scatter

PROXY = "FP Cull Camera"
INPUT = "Cull Camera"
STEP = 0.05             # of the nearest culling layer's Cull End: how far the camera goes before the layers re-cull
STEP_MIN = 0.25         # metres
MIN_INTERVAL = 0.2      # s between two re-culls while the camera keeps moving
RENDER = "FP Render Follow"

_state = {"step": None, "last": 0.0, "timer": False, "camera": None, "ids": {}, "render": False}


def _ids(group):
    """(Camera Cull, Cull Camera) identifiers of a group, None for a group without them (an older version)."""
    key = group.name_full
    if key not in _state["ids"]:
        found = {}
        for i in group.interface.items_tree:
            if i.item_type == 'SOCKET' and i.in_out == 'INPUT' and i.name in ("Camera Cull", INPUT):
                found[i.name] = i.identifier
        _state["ids"][key] = (found["Camera Cull"], found[INPUT]) if len(found) == 2 else None
    return _state["ids"][key]


def _get(mod, identifier):
    try:
        return getattr(mod.properties.inputs, identifier).value
    except AttributeError:
        return mod.get(identifier)


def _put(mod, identifier, value):
    try:
        target = getattr(mod.properties.inputs, identifier)
    except AttributeError:
        if mod.get(identifier) is not value:
            mod[identifier] = value
        return
    if target.value != value:
        target.value = value


def _scatter_mods(obj):
    for m in obj.modifiers:
        if m.type == 'NODES' and m.node_group is not None and m.node_group.name.startswith(scatter.GROUP):
            ids = _ids(m.node_group)
            if ids is not None:
                yield m, ids


def proxy(create=True):
    ob = bpy.data.objects.get(PROXY)
    if ob is None and create:
        ob = bpy.data.objects.new(PROXY, None)
        ob.hide_viewport = ob.hide_render = True
    return ob


def attach(obj, scene=None):
    """The object's scatter layers read the proxy where Camera Cull is on (and the scene has a camera), else nothing:
    no camera, no tie to it."""
    scene = scene or bpy.context.scene
    has_cam = scene is not None and scene.camera is not None
    changed = False
    for m, (cull, cam) in _scatter_mods(obj):
        want = proxy() if has_cam and _get(m, cull) else None
        if _get(m, cam) is not want:
            _put(m, cam, want)
            changed = True
    if changed:
        _state["step"] = None
        if has_cam:
            _snap(scene)
    return changed


def refresh(scene=None):
    """Every object's layers (attach), after a load or a camera change."""
    _state["ids"].clear()
    _state["step"] = None
    for obj in bpy.data.objects:
        if obj.type == 'MESH' and obj.modifiers:
            attach(obj, scene)


def _step():
    """STEP x the smallest Cull End of the culling layers; None when no layer culls."""
    if _state["step"] is None:
        ends = []
        ob = proxy(create=False)
        if ob is not None:
            for user in bpy.data.objects:
                for m, (cull, cam) in (_scatter_mods(user) if user.modifiers else ()):
                    if _get(m, cam) is ob:
                        try:
                            ends.append(float(scatter._get(m, "Cull End")))
                        except (StopIteration, TypeError, ValueError):
                            pass
        _state["step"] = max(STEP_MIN, STEP * min(ends)) if ends else 0.0
    return _state["step"] or None


def _where(scene, depsgraph=None):
    cam = scene.camera
    if cam is None:
        return None
    if depsgraph is not None:
        cam = cam.evaluated_get(depsgraph)
    return cam.matrix_world.translation.copy()


def _snap(scene, depsgraph=None):
    ob, at = proxy(create=False), _where(scene, depsgraph)
    if ob is not None and at is not None and (ob.location - at).length > 1e-4:
        ob.location = at
    _state["last"] = time.perf_counter()


def follow(scene, depsgraph=None):
    """Move the proxy to the camera once it went a step away, at most every MIN_INTERVAL s (a timer catches up)."""
    if _state["render"]:
        return
    step = _step()
    ob = proxy(create=False)
    if step is None or ob is None:
        return
    cam = scene.camera
    if cam is None:
        refresh(scene)
        return
    if cam.name != _state["camera"]:
        _state["camera"] = cam.name
        _snap(scene, depsgraph)
        return
    at = _where(scene, depsgraph)
    if (ob.location - at).length < step:
        return
    wait = MIN_INTERVAL - (time.perf_counter() - _state["last"])
    if wait <= 0:
        _snap(scene, depsgraph)
    elif not _state["timer"]:
        _state["timer"] = True
        bpy.app.timers.register(_catch_up, first_interval=wait)


def _catch_up():
    _state["timer"] = False
    scene = bpy.context.scene
    if scene is not None:
        follow(scene)
    return None


@bpy.app.handlers.persistent
def _on_depsgraph(scene, depsgraph):
    if _state["render"]:
        return
    ob = proxy(create=False)
    moved_proxy = False
    touched = []
    for u in depsgraph.updates:
        i = u.id
        if not isinstance(i, bpy.types.Object):
            continue
        if ob is not None and i.original == ob:
            moved_proxy = True
        elif i.type == 'MESH' and i.modifiers:
            touched.append(i.original)
    if not moved_proxy:      # a layer's Camera Cull switched in the modifier panel
        for obj in touched:
            if any(True for _ in _scatter_mods(obj)):
                attach(obj, scene)
    if ob is not None:
        follow(scene, depsgraph)


@bpy.app.handlers.persistent
def _on_frame(scene, depsgraph=None):
    follow(scene, depsgraph)


@bpy.app.handlers.persistent
def _on_render_init(scene, _=None):
    ob = proxy(create=False)
    if ob is None or scene.camera is None:
        return
    _state["render"] = True
    con = ob.constraints.get(RENDER) or ob.constraints.new('COPY_LOCATION')
    con.name = RENDER
    con.target = scene.camera


@bpy.app.handlers.persistent
def _on_render_done(scene, _=None):
    ob = proxy(create=False)
    if ob is not None:
        con = ob.constraints.get(RENDER)
        if con is not None:
            ob.constraints.remove(con)
    _state["render"] = False
    if scene is not None and ob is not None:
        _snap(scene)


@bpy.app.handlers.persistent
def _on_load(_=None):
    """A file's layers built by an older group (Active Camera) move to the current one, then read the proxy."""
    _state.update(step=None, camera=None, render=False, last=0.0)
    if any(g.get(scatter.VERSION_KEY) not in (None, scatter.VERSION) for g in bpy.data.node_groups
           if g.library is None and g.name.startswith(scatter.GROUP)):
        scatter.group()
    refresh()
    scene, ob = bpy.context.scene, proxy(create=False)
    if scene is not None and scene.camera is not None and ob is not None:
        cam = scene.camera       # (no world matrices yet while loading)
        if cam.parent is None and not cam.constraints:
            ob.location = cam.location
        bpy.app.timers.register(_after_load, first_interval=0.5)


def _after_load():
    """Exactly on the camera once the file is evaluated (a parent, constraints)."""
    scene = bpy.context.scene
    if scene is not None:
        _state["camera"] = None
        follow(scene, bpy.context.evaluated_depsgraph_get())
    return None


HANDLERS = (("depsgraph_update_post", _on_depsgraph), ("frame_change_post", _on_frame),
            ("render_init", _on_render_init), ("render_complete", _on_render_done),
            ("render_cancel", _on_render_done), ("load_post", _on_load))


def register():
    for name, fn in HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if fn not in handlers:
            handlers.append(fn)


def unregister():
    for name, fn in HANDLERS:
        handlers = getattr(bpy.app.handlers, name)
        if fn in handlers:
            handlers.remove(fn)
