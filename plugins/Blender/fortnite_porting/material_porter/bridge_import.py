"""Bridge import: for scenes the UE render bridge draws, where UE rebuilds the exact
materials and runs the effects, cloth and sky. Each slot gets a flat preview material carrying what the bridge needs to find
the game's material; Blender-only work (graph translation, textures, effect replay, cloth, sky) is
skipped. Off (the default): the full import, as Cycles, Eevee, baking and imports without UE need."""
import json
import os
import sys

import bpy

OPTION = "BridgeImport"
KEY_BRIDGE = "mp_bridge"    # 1 on a preview made by a Bridge import (no Blender graph)
KEY_MASTER = "mp_master"    # the instance chain's root material (game path)
KEY_PARAMS = "mp_params"    # values this slot sets over the instance's own (JSON: scalars, vectors, textures, switches)
KEY_FUR = "mp_fur"          # 1 on a shell fur node group and shell material; UE draws fur its own way
KEY_FUR_MODIFIER = "mp_fur_modifier"    # on a mesh with shells: its shell modifier's name (the shells are not objects)

# vector parameters read as the preview's colour, by name; first match wins
_COLOUR_WORDS = ("basecolor", "base color", "base_color", "diffuse", "albedo", "colour", "color", "tint")
_NOT_COLOUR = ("emissive", "emission", "rim", "fresnel", "spec", "fog", "outline", "glow", "light")
GREY = (0.5, 0.5, 0.5, 1.0)


def on(context):
    return bool((getattr(context, "options", None) or {}).get(OPTION))


def prefetch_ue(paths):
    """Lets a running UE bridge start rebuilding the import's materials now (its add-on's prefetch.send)."""
    for name, module in list(sys.modules.items()):
        if name.split(".")[-1] == "ue_bridge" and hasattr(getattr(module, "prefetch", None), "send"):
            try:
                return module.prefetch.send(paths)
            except Exception:   # never fails an import
                return 0
    return 0


# what a Bridge import takes from FP's shader library (fortnite_porting_materials.blend): the geometry groups hiding the
# sections the game doesn't draw (UE gets the mesh without them). FP's shaders come only if a slot falls back to them.
_LIBRARY = {"node_groups": ("FPv4 Vertex Crunch", "FPv4 Full Vertex Crunch"), "materials": ("M_VertexCrunch",)}


def load_library():
    """FP's library for a Bridge import: its data file (rig and face board shapes), of its shaders file only _LIBRARY."""
    from ..utils import ensure_blend_data_for_file
    from . import blend_data
    ensure_blend_data_for_file("fortnite_porting_data.blend")
    want = {kind: [n for n in names if getattr(bpy.data, kind).get(n) is None] for kind, names in _LIBRARY.items()}
    if not any(want.values()):
        return
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "fortnite_porting_materials.blend")
    with bpy.data.libraries.load(path) as (src, dst):
        for kind, names in want.items():
            setattr(dst, kind, [n for n in names if n in getattr(src, kind)])
    blend_data.appended(dst)


def params_json(overlay):
    return json.dumps(overlay, sort_keys=True) if overlay else ""


def _colour(vectors):
    best = None
    for name, value in (vectors or {}).items():
        low = str(name).casefold()
        if any(w in low for w in _NOT_COLOUR):
            continue
        if isinstance(value, dict):
            value = [value.get(k, 0.0) for k in ("R", "G", "B")]
        rank = next((i for i, w in enumerate(_COLOUR_WORDS) if w in low), None)
        if rank is not None and (best is None or rank < best[0]) and isinstance(value, (list, tuple)) and len(value) >= 3:
            best = (rank, value)
    if best is None:
        return GREY
    r, g, b = (min(max(float(c), 0.0), 1.0) for c in best[1][:3])
    return r, g, b, 1.0


_previews = {}      # (path, variant) -> preview: walking every material per slot was quadratic on a map
_indexed = {"file": None, "count": 0}   # the file and material count the index was last checked against


def _index():
    _previews.clear()
    for m in bpy.data.materials:
        if m.get(KEY_BRIDGE) and m.get("mp_path"):
            _previews.setdefault((m["mp_path"], m.get("mp_variant", "")), m)
    _indexed.update(file=bpy.data.filepath, count=len(bpy.data.materials))


def _existing(path, variant):
    # another file, or materials removed: index again
    if _indexed["file"] != bpy.data.filepath or len(bpy.data.materials) < _indexed["count"]:
        _index()
    mat = _previews.get((path, variant))
    try:
        if mat is None or (mat.get(KEY_BRIDGE) and mat.get("mp_path") == path):
            return mat
    except ReferenceError:      # removed since
        pass
    _index()
    return _previews.get((path, variant))


def preview(master, vectors, path, name, overlay, variant):
    """The slot's preview: Principled BSDF in the instance's colour parameter (`vectors`, FP's; else grey), with the
    bridge's keys. One per (path, variant), as exact materials are."""
    mat = _existing(path, variant)
    if mat is not None:
        return mat
    from .build import PREFIX
    colour = _colour(dict(vectors or {}, **(overlay.get("vectors") or {})))
    mat = bpy.data.materials.new(PREFIX + name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    bsdf = next((n for n in nodes if n.bl_idname == "ShaderNodeBsdfPrincipled"), None)
    if bsdf is not None:
        bsdf.inputs["Base Color"].default_value = colour
    mat.diffuse_color = colour
    mat["mp_path"] = path
    if variant:
        mat["mp_variant"] = variant
    mat[KEY_BRIDGE] = 1
    mat[KEY_MASTER] = str(master or "")
    if overlay:
        mat[KEY_PARAMS] = params_json(overlay)
    _previews[(path, variant)] = mat
    _indexed["count"] = len(bpy.data.materials)
    return mat


def material_values(mat):
    """A preview's parameters in FP material data's MPValues form, to build the exact material from (convert_op).
    baseBrightness is left to the rebuild's Rim Light setting."""
    overlay = json.loads(mat.get(KEY_PARAMS) or "{}")
    scalars = {k: v for k, v in (overlay.get("scalars") or {}).items() if k != "baseBrightness"}
    return {"Textures": overlay.get("textures") or {}, "Scalars": scalars,
            "Vectors": overlay.get("vectors") or {}, "Switches": overlay.get("switches") or {}}


def mark_fur(obj, mod, shell_materials):
    """Tag shell fur so the bridge can drop it: it lives in a modifier on the mesh, not in objects of its own."""
    obj[KEY_FUR_MODIFIER] = mod.name
    if mod.node_group is not None:
        mod.node_group[KEY_FUR] = 1
    for mat in shell_materials:
        mat[KEY_FUR] = 1
