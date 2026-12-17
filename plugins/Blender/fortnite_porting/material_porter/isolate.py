"""While a character imports, what is already in the scene sits out of the depsgraph.

A skin import switches modes about 60 times. Each switch out of edit mode rebuilds the depsgraph and evaluates the
whole view layer again: every rig, face board and skinned mesh already there (0.17 s a switch with three skins in, 0.8 s
in a scene of 20k objects). Collections disabled in viewports aren't evaluated, so the scene's top collections are
disabled for the import and enabled again when it ends. Toggling a collection costs nothing; toggling objects one by one
costs O(scene) each, so only a few objects loose in the scene collection get their own flag. A collection the import
puts objects into (a skin imported again) is enabled again at once (release)."""
from contextlib import contextmanager

import bpy

from ..processing.enums import EExportType

# imports that build a character of their own and never touch the armature selected before them
KINDS = {EExportType.OUTFIT, EExportType.FALL_GUYS_OUTFIT, EExportType.LEGO_OUTFIT, EExportType.LEGO_WILDLIFE}
LOOSE_MAX = 200         # loose objects past this stay evaluated (their flags would cost more than they save)
_idle = []              # per running import: {"collections": [...], "objects": [...]}


def _kind(export):
    try:
        return EExportType(export.get("Type"))
    except ValueError:
        return None


def release(collection):
    """The import uses `collection`: it (and the top collection holding it) is enabled again, its objects disabled
    one by one instead (when they are few)."""
    for idle in _idle:
        for c in list(idle["collections"]):
            if c == collection or collection in c.children_recursive:
                held = [o for o in c.all_objects if not o.hide_viewport and o.library is None and o.mode == 'OBJECT']
                c.hide_viewport = False
                idle["collections"].remove(c)
                if len(held) <= LOOSE_MAX:
                    for o in held:
                        o.hide_viewport = True
                    idle["objects"] += held


@contextmanager
def others_idle(exports):
    if not exports or any(_kind(e) not in KINDS for e in exports):
        yield
        return
    scene = bpy.context.scene
    # (a view layer not synced since an object was removed lists None in its place)
    busy = [o for o in bpy.context.view_layer.objects if o is not None and o.mode != 'OBJECT']
    keep = {c for o in busy for c in o.users_collection}
    collections = [c for c in scene.collection.children if not c.hide_viewport and c.library is None
                   and c not in keep and not keep.intersection(c.children_recursive)]
    loose = [o for o in scene.collection.objects if not o.hide_viewport and o.library is None and o.mode == 'OBJECT']
    objects = loose if len(loose) <= LOOSE_MAX else []
    idle = {"collections": collections, "objects": objects}
    for c in collections:
        c.hide_viewport = True
    for o in objects:
        o.hide_viewport = True
    _idle.append(idle)
    try:
        yield
    finally:
        _idle.remove(idle)
        for item in idle["collections"] + idle["objects"]:
            try:
                item.hide_viewport = False
            except ReferenceError:      # removed by the import
                pass
