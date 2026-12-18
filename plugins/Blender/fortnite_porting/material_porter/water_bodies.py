"""Water bodies: a level's lakes, oceans and rivers (Exports[0]["Waters"]) as the game's Water plugin has them. Each becomes a
curve along the game's spline, without bevel (Blender's renders draw nothing of it; the game's surface mesh stays the water
there). With the UE bridge add-on enabled the curve is its water body: kind, waves, a river's width and depth, the game's
underwater post material, its surface material's shading values (Shading: absorption, scattering, albedo; the bridge sets them
on UE's water material). UE then draws the water with its shore, waves and underwater look, so the actor's surface mesh is
left out of UE (Build in UE off) and stays in Blender's renders."""
import json
import time

import bpy
from mathutils import Vector

from ..logger import Log

KEY = "mp_water"                 # on a water body's curve: the game's record (kind, materials)
KINDS = {"Lake": "LAKE", "Ocean": "OCEAN", "River": "RIVER"}


def _vec(v, scale):
    return Vector((float(v["X"]), -float(v["Y"]), float(v["Z"]))) * scale


def _curve(name, entry, scale):
    """The game's spline as a Bezier curve (Hermite tangents as handles), closed but for rivers."""
    pts = entry.get("Points") or []
    arrive = entry.get("Arrive") or [{"X": 0, "Y": 0, "Z": 0}] * len(pts)
    leave = entry.get("Leave") or [{"X": 0, "Y": 0, "Z": 0}] * len(pts)
    data = bpy.data.curves.new(name, 'CURVE')
    data.dimensions = '3D'
    data.resolution_u = 6
    sp = data.splines.new('BEZIER')
    sp.bezier_points.add(len(pts) - 1)
    widths = entry.get("Widths") or []
    widest = max(widths) if widths else 0.0
    for i, bp in enumerate(sp.bezier_points):
        co = _vec(pts[i], scale)
        bp.co = co
        bp.handle_left_type = bp.handle_right_type = 'FREE'
        bp.handle_left = co - _vec(arrive[i], scale) / 3.0
        bp.handle_right = co + _vec(leave[i], scale) / 3.0
        bp.radius = widths[i] / widest if widest > 0 and i < len(widths) else 1.0
    sp.use_cyclic_u = entry.get("Kind") != "River"
    return data, widest


def _surfaces(context):
    objects = context.collection.all_objects if context.collection is not None else bpy.context.scene.objects
    out = {}
    for o in objects:
        actor = o.get("mp_actor")
        if actor and o.type == 'MESH':
            out.setdefault(str(actor), []).append(o)
    return out


def _bridge_body(ob, entry, widest, scale):
    """The bridge's water body settings on the curve; the underwater material as a post material (not on the scene's list)."""
    from . import bridge_import
    g = ob.ue_bridge_geo
    if entry.get("Kind") == "River":
        depths = entry.get("Depths") or []
        g.river_width = max(widest * scale, 0.1)
        if depths:
            g.river_depth = sum(depths) / len(depths) * scale
    g.wave_height = float(entry.get("WaveHeight") or 0.0) * scale
    if entry.get("Shading") and hasattr(g, "water_clarity"):
        g.water_clarity = 1.0       # the game's absorption as it is; Clarity scales it
    g.underwater = bool(entry.get("Underwater", True))
    um = entry.get("UnderwaterMaterial") or {}
    if um.get("Path"):
        path = um["Path"]
        mat = bridge_import.preview(um.get("Base") or path, {}, path, path.split(".")[-1], {}, "")
        mat["mp_domain"] = "PostProcess"
        mat.use_fake_user = True
        g.underwater_material = mat
    g.water = KINDS[entry["Kind"]]


def import_waters(context, waters):
    """A level's water bodies into the import's collection."""
    if not waters:
        return
    start, placed, failed, replaced = time.time(), 0, 0, 0
    scale = float(context.scale)
    surfaces = None
    for entry in waters:
        name = str(entry.get("Name") or "")
        try:
            if entry.get("Kind") not in KINDS or len(entry.get("Points") or []) < 2:
                continue
            data, widest = _curve("Water " + name, entry, scale)
            ob = bpy.data.objects.new("Water " + name, data)
            context.collection.objects.link(ob)
            ob[KEY] = json.dumps({k: entry.get(k) for k in ("Kind", "WaterMaterial", "UnderwaterMaterial", "UnderwaterSettings", "Shading")})
            ob["mp_actor"] = name
            if entry.get("MPHidden"):
                ob["mp_hidden"] = 1.0
            if entry.get("MPLayer"):
                ob["mp_layer"] = str(entry["MPLayer"])
            if hasattr(ob, "ue_bridge_geo"):
                _bridge_body(ob, entry, widest, scale)
                if surfaces is None:
                    surfaces = _surfaces(context)
                for s in surfaces.get(name, []):
                    if hasattr(s.ue_bridge_geo, "in_ue"):
                        s.ue_bridge_geo.in_ue = False
                        replaced += 1
            placed += 1
        except Exception as e:
            failed += 1
            Log.info("[Material Porter] water body %s: not placed (%s: %s)" % (name, type(e).__name__, e))
    bridge = "the UE bridge draws them, %d surface meshes left to Blender" % replaced if surfaces is not None \
        else "kept as curves (the UE bridge add-on renders them)"
    Log.info("[Material Porter] water bodies: %d placed (%s), %d failed; %.1f s" % (placed, bridge, failed, time.time() - start))
