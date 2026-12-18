"""Post process volumes: a level's (Exports[0]["Posts"]: PostProcessVolumes, Blueprints' PostProcessComponents) and a
screen effect's (its lens blueprints' components). Each is an empty carrying the game's settings (mp_pp) and, with the
UE bridge add-on enabled, set up as its post process volume: box (or unbound), priority, blend radius and weight, the
blendables on its Post Materials list. The add-on sends the settings with the panel's on top."""
import json
import sys
import time

import bpy
from mathutils import Matrix

from ..logger import Log

KEY_SETTINGS = "mp_pp"
KEY_POST = "mp_post"            # on a level's volume: its name in the level


def _bridge():
    for name, module in list(sys.modules.items()):
        if name.split(".")[-1] == "ue_bridge" and hasattr(getattr(module, "post_materials", None), "add"):
            return module
    return None


def _overrides(settings):
    return sum(1 for k, on in (settings or {}).items() if k.startswith("bOverride_") and on)


def make(name, collections, post, unbound, blend_radius=0.0):
    """One volume's empty, linked into `collections`; its materials as bridge previews. Returns (object, note)."""
    from . import bridge_import
    ob = bpy.data.objects.new(name, None)
    for coll in collections:
        coll.objects.link(ob)
    ob[KEY_SETTINGS] = json.dumps(post.get("Settings") or {})
    mats = []
    for m in post.get("Materials") or []:
        path = m.get("Path")
        if not path:
            continue
        mat = bridge_import.preview(m.get("Base") or path, {}, path, path.split(".")[-1], {}, "")
        mat["mp_domain"] = "PostProcess"
        mat.use_fake_user = True
        mats.append((mat, float(m.get("Weight", 1.0))))
    what = "%d settings, %d materials" % (_overrides(post.get("Settings")), len(mats))
    bridge = _bridge()
    if bridge is None or not hasattr(ob, "ue_bridge_vol"):
        return ob, "%s: kept as data (%s; the UE bridge add-on renders it)" % (ob.name, what)
    v = ob.ue_bridge_vol
    v.kind = "PPV"
    v.unbound = unbound
    v.priority = float(post.get("Priority", 0.0))
    v.blend_weight = max(0.0, min(1.0, float(post.get("BlendWeight", 1.0))))
    if not unbound:
        v.blend_radius = blend_radius
    for mat, weight in mats:
        entry = bridge.post_materials.add(bpy.context.scene, mat, v.post)
        entry.weight = max(0.0, min(1.0, weight))
    return ob, "%s: a post process volume (%s)" % (ob.name, what)


def import_posts(context, posts):
    """A level's volumes into the import's collection, at the box UE blends them in."""
    if not posts:
        return
    from ..processing.utils import make_euler, make_vector
    start, placed, failed = time.time(), 0, 0
    scale = float(context.scale)
    for entry in posts:
        try:
            unbound = bool(entry.get("Unbound"))
            ob, note = make("Post %s" % entry.get("Name"), [context.collection], entry, unbound,
                            float(entry.get("BlendRadius", 100.0)) * scale)
            frame = (Matrix.Translation(make_vector(entry.get("Location") or {"X": 0.0, "Y": 0.0, "Z": 0.0}, unreal_coords_correction=True) * scale)
                     @ make_euler(entry.get("Rotation") or {"Pitch": 0.0, "Yaw": 0.0, "Roll": 0.0}).to_matrix().to_4x4()
                     @ Matrix.Diagonal(make_vector(entry.get("Scale") or {"X": 1.0, "Y": 1.0, "Z": 1.0}).to_4d()))
            ob.empty_display_type = 'CUBE'
            ob.empty_display_size = 1.0
            if unbound:
                ob.empty_display_type = 'SPHERE'
                ob.matrix_world = Matrix.Translation(frame.translation)
            else:
                c = make_vector(entry.get("Center") or {"X": 0.0, "Y": 0.0, "Z": 0.0}, unreal_coords_correction=True) * scale
                e = make_vector(entry.get("Extent") or {"X": 100.0, "Y": 100.0, "Z": 100.0})
                ob.matrix_world = frame @ Matrix.Translation(c) @ Matrix.Diagonal([abs(x) * scale for x in e] + [1.0])
            ob[KEY_POST] = str(entry.get("Name") or "")
            if entry.get("MPHidden"):
                ob["mp_hidden"] = 1.0
            if entry.get("MPLayer"):
                ob["mp_layer"] = str(entry["MPLayer"])
            Log.info("[Material Porter] " + note)
            placed += 1
        except Exception as e:
            failed += 1
            Log.info("[Material Porter] post process volume %s: not placed (%s: %s)" % (entry.get("Name"), type(e).__name__, e))
    Log.info("[Material Porter] post process volumes: %d placed, %d failed; %.1f s" % (placed, failed, time.time() - start))
