"""Build pieces in the scene: placed on the build grid, snapped to it, swapped to another material or level.

A placed piece's root carries its game path (PROP). A piece already in the scene is copied (its mesh and materials
shared, as the game instances them), so only the first of each piece goes through FP; that first one lands through
importing.AFTER, then takes every place asked for it meanwhile."""
import bpy
from mathutils import Matrix

from . import build_grid, importing, logbook, replace
from .state import STATE, tag_redraw

PROP = "_fp_build"      # a placed piece's root: its game path ("_": hidden from the Custom Properties panel)
PENDING = []            # {"label", "path", "worlds": [Matrix], "remove": [(name, session_uid)]}: waiting for imports


def world_of(slot):
    location, yaw = build_grid.place(*slot)
    return Matrix.Translation(location) @ Matrix.Rotation(yaw, 4, 'Z')


def root_of(obj):
    """The placed piece `obj` belongs to, or None."""
    while obj is not None:
        if obj.get(PROP):
            return obj
        obj = obj.parent
    return None


def roots(objects):
    return list(dict.fromkeys(r for r in map(root_of, objects) if r is not None))


def template(path):
    """A placed piece of this path still in the scene, to copy from."""
    scene = bpy.context.scene
    return next((o for o in bpy.data.objects if o.get(PROP) == path and o.library is None
                 and scene.objects.get(o.name) is o), None)


def duplicate(root, world):
    """A copy of the piece (its objects, their data shared) at `world`."""
    made = {}
    for o in [root] + list(root.children_recursive):
        c = o.copy()
        made[o] = c
        for col in o.users_collection:
            col.objects.link(c)
    for o, c in made.items():
        if o.parent in made:
            c.parent = made[o.parent]
    new = made[root]
    new.matrix_world = world
    return new


def _remove(root):
    replace.remove_objects(replace.asset_objects(root)[0])


def _alive(name, uid):
    o = bpy.data.objects.get(name)
    return o if o is not None and o.session_uid == uid else None


def _select(view_layer, objects):
    for o in view_layer.objects:
        if o.select_get():
            o.select_set(False)
    for o in objects:
        if o.name in view_layer.objects:
            o.select_set(True)
            view_layer.objects.active = o


def put(kind, item, worlds, remove=()):
    """The piece at each of `worlds`; `remove`: roots it replaces (removed once it's in). Returns the new roots now,
    or [] while FP exports it (it lands with importing.AFTER)."""
    path = item["path"]
    source = template(path)
    if source is not None:
        made = [duplicate(source, w) for w in worlds]
        for r in remove:
            _remove(r)
        return made
    label = item.get("name") or path.rsplit(".", 1)[-1]
    job = next((j for j in PENDING if j["path"] == path), None)
    if job is None:
        job = {"label": label, "path": path, "worlds": [], "remove": []}
        PENDING.append(job)
        importing.start_all([(kind, item, {})])
    job["worlds"] += list(worlds)
    job["remove"] += [(r.name, r.session_uid) for r in remove]
    tag_redraw()
    return []


def piece_roots(new, path):
    """(main root, other roots) of the piece an import brought: the roots named for it or in its collection (a first
    import also brings the plugin's rig widgets, CTRL_*, which aren't the piece)."""
    name = path.rsplit(".", 1)[-1]
    name = name[:-2] if name.endswith("_C") else name
    new_set = set(new)
    mine = [o for o in new if (o.parent is None or o.parent not in new_set)
            and (name in o.name or any(name in c.name for c in o.users_collection))]
    if not mine:
        return replace.new_roots(new, False)
    main = max(mine, key=lambda o: (len(o.children_recursive), o.type == 'MESH'))
    return main, [o for o in mine if o is not main]


def landed(label, new, message):
    """importing.AFTER: the first of a piece is in: it takes the first place asked, copies take the others."""
    job = next((j for j in PENDING if j["label"] == label), None)
    if job is None:
        return
    PENDING.remove(job)
    main, others = piece_roots(new, job["path"])
    if main is None:
        logbook.write("Build: %s brought nothing to place" % label, "warning")
        return
    bpy.context.view_layer.update()
    first = job["worlds"][0]
    start = main.matrix_world.copy()
    main[PROP] = job["path"]
    main.matrix_world = first
    for o in others:        # extra roots keep their place relative to the main one
        o.matrix_world = first @ start.inverted_safe() @ o.matrix_world
    made = [main] + [duplicate(main, w) for w in job["worlds"][1:]]
    for name, uid in job["remove"]:
        old = _alive(name, uid)
        if old is not None:
            _remove(old)
    _select(bpy.context.view_layer, made)
    tag_redraw()


def swap(context, kind, items_by_path, material=None, level=None):
    """The selected pieces as the same pieces in another material or level, where they are.
    Returns (swapped now, waiting for an export, not listed)."""
    now, waiting, missing = [], 0, 0
    groups = {}
    for root in roots(context.selected_objects):
        path = build_grid.swapped(root[PROP], material, level)
        if path is None or path == root[PROP]:
            continue
        groups.setdefault(path, []).append(root)
    for path, olds in groups.items():
        item = items_by_path.get(path)
        if item is None:
            missing += len(olds)
            continue
        made = put(kind, item, [o.matrix_world.copy() for o in olds], olds)
        now += made
        waiting += 0 if made else len(olds)
    if now:
        _select(context.view_layer, now)
    return len(now), waiting, missing


def snap(objects):
    """Each placed piece onto its nearest grid slot. Returns how many moved."""
    moved = 0
    for root in roots(objects):
        location, rotation, _scale = root.matrix_world.decompose()
        slot = build_grid.slot_of(location, rotation.to_euler().z)
        world = world_of(slot)
        if (world.translation - location).length > 1e-4 or abs(rotation.to_euler().z - world.to_euler().z) > 1e-4:
            root.matrix_world = world
            moved += 1
    return moved


def summary(objects):
    """(count, material or None when mixed, level or None) of the placed pieces among `objects`."""
    found = [build_grid.parse(r[PROP]) for r in roots(objects)]
    found = [f for f in found if f is not None]
    mats = {f[0] for f in found}
    levels = {f[1] for f in found}
    return len(found), (mats.pop() if len(mats) == 1 else None), (levels.pop() if len(levels) == 1 else None)


def register():
    if landed not in importing.AFTER:
        importing.AFTER.append(landed)


def unregister():
    if landed in importing.AFTER:
        importing.AFTER.remove(landed)
    PENDING.clear()
