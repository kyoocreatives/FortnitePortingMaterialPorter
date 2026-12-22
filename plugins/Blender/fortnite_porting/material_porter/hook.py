"""FP's materials rebuilt exactly from their UE graphs.

FP's material import calls build_exact() once its parameters are merged. The app's bridge (localhost:24320)
serves the material, its graph, functions, textures and parameter collections; build.py (with ue_graph)
makes the node trees. When that can't be done (no bridge, Blender before 5.0, failed build) it returns None
and FP builds its own preset material.
"""
import hashlib
import json
import os
import re
import traceback
from collections import namedtuple

import bpy

from . import bridge_import, build, construction, dxil, fallback, params
from .app_client import AppClient, AppError
from ..logger import Log
from ..processing.enums import EExportType, ExportCategory

URL = os.environ.get("MATERIAL_PORTER_BRIDGE", "http://localhost:24320")

# state of the current FP import: client (memoises app answers), built materials, shapes new instances can copy
_job = {"key": None, "app": None, "down": False, "built": {}, "shapes": {}, "notes": []}


KEY_OVERLAY = "mp_overlay"    # values the material was built with (JSON), excluding its wrap's
KEY_WRAP = "mp_wrap"          # name of the wrap item over it


def _session(context):
    """State of the current import, reset when a new import (context) starts."""
    if _job["key"] is not context:
        build.begin_session()
        if _job["app"] is not None:
            _job["app"].close()
        _job.update(key=context, app=AppClient(URL), down=False, built={}, shapes={}, notes=[])
    # texture size cap (Max / Map Texture Size settings), sent to the app with each texture request; read each time, as
    # the session can start (material prefetch) before the import's options are set
    options = getattr(context, "options", None) or {}
    setting = "MapTextureSize" if getattr(context, "type", None) in (EExportType.WORLD, EExportType.PREFAB) else "MaxTextureSize"
    try:
        _job["app"].max_texture = int(options.get(setting) or 0)
    except (TypeError, ValueError):
        pass
    return _job


def prefetch_materials(context, paths):
    """Asks the app for the import's materials in the background while meshes import (progress.export_begin)."""
    # 0: off, for timing; a Bridge import asks UE instead (its previews come from FP's material data)
    if os.environ.get("MATERIAL_PORTER_PREFETCH") == "0":
        return
    if bridge_import.on(context):
        n = bridge_import.prefetch_ue(paths)
        if n:
            _log("UE bridge rebuilding %d materials ahead" % n)
    elif bpy.app.version >= (5, 0, 0):
        _session(context)["app"].prefetch("material", paths)


def size_textures(context, data):
    """The export's texture sizes by object (texture_sizes), on this import's client."""
    from . import texture_sizes
    texture_sizes.begin(_session(context)["app"], data)


def fit_textures(context, mat, path):
    """A material built before: its images as large as this import wants them."""
    from . import texture_sizes
    texture_sizes.fit(_session(context)["app"], mat, path)


def texture_cap(context):
    """The texture size cap this import asks the app for (0: full size)."""
    return _session(context)["app"].max_texture


def _log(message):
    Log.info("[Material Porter] " + message)


def _outcome(context, text):
    """Sets the import's line for this material (progress.py); False outside an import."""
    record = getattr(context, "mp_material", None)
    if record is not None:
        record["outcome"] = text
    return record is not None


def _failed(context, name, why):
    """A material left to FP's: an import's material line says why, elsewhere a line of its own."""
    if not _outcome(context, "FP shader, not built: " + why):
        _log("%s: %s - FP's own material" % (name, why))


def _notes(context, notes):
    record = getattr(context, "mp_material", None)
    for note in notes:
        if record is None:
            _log(note)
        else:       # under the material's line, without its name
            prefix = "%s: " % record.get("name")
            record.setdefault("notes", []).append(note[len(prefix):] if note.startswith(prefix) else note)
    notes.clear()


def _digest(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def _texture_path(texture):
    return (texture or {}).get("Path")


def _overlay(texture_data, override_parameters, values=None):
    """Values FP puts over the material's own: building texture data (by layer), style parameter overrides,
    and `values` from the fork's map reader (dynamic instances, building texture data, weapon wraps; these set static switches too)."""
    textures, scalars, vectors, switches = {}, {}, {}, {}
    if values:
        textures.update(values.get("Textures") or {})
        scalars.update(values.get("Scalars") or {})
        vectors.update(values.get("Vectors") or {})
        switches.update(values.get("Switches") or {})
    for data in texture_data or []:
        index = data.get("Index") or 0
        ts = "_Texture_%d" % (index + 1) if index > 0 else ""
        ss = "_%d" % (index + 1) if index > 0 else ""
        for key, name in (("Diffuse", "Diffuse" + ts), ("Normal", "Normals" + ts), ("Specular", "SpecularMasks" + ss)):
            if path := _texture_path(data.get(key)):
                textures[name] = path
    for parameters in override_parameters or []:
        for t in parameters.get("Textures") or []:
            if path := _texture_path(t.get("Texture")):
                textures[t.get("Name")] = path
        for s in parameters.get("Scalars") or []:
            scalars[s.get("Name")] = float(s.get("Value") or 0.0)
        for v in parameters.get("Vectors") or []:
            c = v.get("Value") or {}
            vectors[v.get("Name")] = [c.get("R", 0.0), c.get("G", 0.0), c.get("B", 0.0), c.get("A", 1.0)]
    return {k: v for k, v in (("textures", textures), ("scalars", scalars), ("vectors", vectors),
                              ("switches", switches)) if v}


def _built(path, variant):
    # fallbacks (island materials without a graph) from an older fallback builder are rebuilt
    return next((m for m in bpy.data.materials if m.get(build.KEY_PATH) == path
                 and m.get(build.KEY_VARIANT, "") == variant and build.KEY_REPLACES not in m
                 and "mp_rvt_source" not in m
                 and m.get(build.KEY_REV, 1) >= build.BUILD_REVISION
                 and m.get("mp_fallback", fallback.REVISION) >= fallback.REVISION
                 and m.get("mp_dxil", dxil.REVISION) >= dxil.REVISION), None)


def _material(job, entry, obj):
    """Build once per (path, variant) and import. An instance of an already built shape is a copy with its own values and images."""
    app, built, shapes, notes = job["app"], job["built"], job["shapes"], job["notes"]
    variant = entry.get("variant", "")
    key = (entry["path"], variant)
    if key in built:
        return built[key]
    mat = _built(*key)
    if mat is not None:
        from .texture_sizes import fit
        fit(app, mat, entry["path"])
    else:
        shape = build.shape_key(entry)
        src = shapes.get(shape) or build.find_shape(shape)
        if src is not None:
            try:
                made = build.build_like(src, dict(entry, target={}, variant=variant), app)
                if made is not None:
                    mat = made[0]
                    shapes[shape] = src
                    from .texture_sizes import fit
                    fit(app, mat, entry["path"])      # the source's images it shares
            except Exception as e:
                notes.append("%s: copy of %s failed (%s), built instead" % (entry["name"], src.name, e))
    if mat is None:
        mat, n = build.build_one(dict(entry, target={}, variant=variant), app, [obj] if obj else [])
        if mat.get(build.KEY_SHAPE):
            shapes.setdefault(mat[build.KEY_SHAPE], mat)
        notes += ["%s: %s" % (entry["name"], x) for x in n]
    built[key] = mat
    return mat


Subsurface = namedtuple("Subsurface", "skin base scale colour")

# imports whose materials may scatter over their whole surface (Base Subsurface): characters and items, not
# levels or props (hundreds of materials would all compile Eevee's subsurface pass); Rocket Racing cars come as Vehicle
COSMETIC_CATEGORIES = (ExportCategory.COSMETIC, ExportCategory.LEGO, ExportCategory.FALL_GUYS, ExportCategory.FESTIVAL)


def is_cosmetic(export_type):
    if not isinstance(export_type, int):
        # the convert, unwrap and fixer operators pass a namespace with the type's name
        export_type = EExportType.__members__.get(getattr(export_type, "name", ""), EExportType.NONE)
    if export_type == EExportType.LEGO_PROP:
        return False
    return export_type == EExportType.VEHICLE or (int(export_type) & 0xFF00) in COSMETIC_CATEGORIES


def cosmetic_material(context, material_data):
    """Whether this import's material gets Base Subsurface: a cosmetic's, not a shell fur layer's."""
    return is_cosmetic(getattr(context, "type", EExportType.NONE)) and not material_data.get("MPMoves")


def subsurface(context, material_data):
    """The import's subsurface values: Skin Subsurface (x the game's skin amount), Base Subsurface (over the whole
    surface, cosmetics only), Scatter Distance (x the game's) and Profile Colour. Shell fur layers and their base
    (material_porter.shells) use Fur Subsurface Intensity/Scale and neither base nor profile colour."""
    options = getattr(context, "options", None) or {}

    def value(key, default, most):
        v = options.get(key)
        return default if v is None else min(max(0.0, float(v)), most)
    if material_data.get("MPMoves"):
        return Subsurface(value("FurSubsurfaceIntensity", 1.0, 1.0), 0.0, value("FurSubsurfaceScale", 1.0, 20.0), 1.0)
    cosmetic = is_cosmetic(getattr(context, "type", EExportType.NONE))
    return Subsurface(value("SubsurfaceIntensity", 1.0, 1.0), value("BaseSubsurface", 0.0, 1.0) if cosmetic else 0.0,
                      value("SubsurfaceScale", 1.0, 10.0), value("ProfileColour", 0.5, 1.0))


def exact_available(context):
    """Whether this import builds exact materials (Blender 5, and the app's bridge hasn't failed it)."""
    return bpy.app.version >= (5, 0, 0) and not _session(context)["down"]


def _sampler_limit():
    """Max image nodes Eevee can draw a material through, or None for no limit.

    OpenGL has 32 texture units, two used by Eevee, so 30; past that the material renders magenta ("too many samplers").
    Vulkan and Metal have no such cap."""
    try:
        import gpu
        backend = gpu.platform.backend_type_get()
    except Exception:
        backend = 'NONE'
    if backend == 'NONE':
        backend = getattr(bpy.context.preferences.system, "gpu_backend", 'OPENGL')
    return 30 if backend == 'OPENGL' else None


def _samplers(mat):
    """Count the samplers Eevee binds for a material: the images reaching its output, through groups, one per image
    and filtering (Blender shares a sampler between image nodes reading one image the same way)."""
    seen, bound = set(), set()

    def walk(tree, outs):
        back = {}
        for l in tree.links:
            back.setdefault(l.to_node.name, []).append(l.from_node)
        todo, done = list(outs), set()
        while todo:
            n = todo.pop()
            if n.name in done:
                continue
            done.add(n.name)
            if n.bl_idname == "ShaderNodeTexImage" and n.image is not None:
                bound.add((n.image.name, n.interpolation, n.extension))
            elif n.bl_idname == "ShaderNodeGroup" and n.node_tree is not None and n.node_tree.name not in seen:
                seen.add(n.node_tree.name)
                walk(n.node_tree, [x for x in n.node_tree.nodes if x.bl_idname == "NodeGroupOutput"])
            todo.extend(back.get(n.name, []))
    walk(mat.node_tree, [n for n in mat.node_tree.nodes if n.bl_idname == "ShaderNodeOutputMaterial"])
    return len(bound)


# mesh attributes one Eevee material can read (colour layers, UV maps, tangents): 15 failed to compile, 14 drew
ATTRIBUTE_LIMIT = 14


def _mesh_attributes(mat):
    """The mesh attributes a material's trees read: colour layers, geometry attributes, UV maps and their tangents."""
    seen, found = set(), set()
    todo = [mat.node_tree] if mat and mat.node_tree else []
    while todo:
        tree = todo.pop()
        if tree is None or tree.name in seen:
            continue
        seen.add(tree.name)
        for n in tree.nodes:
            kind = n.bl_idname
            if kind == "ShaderNodeGroup":
                todo.append(n.node_tree)
            elif kind == "ShaderNodeVertexColor":
                found.add(("colour", n.layer_name))
            elif kind == "ShaderNodeAttribute" and n.attribute_type == 'GEOMETRY':
                found.add(("attribute", n.attribute_name))
            elif kind == "ShaderNodeUVMap":
                found.add(("uv", n.uv_map))
            elif kind == "ShaderNodeNormalMap" and n.space == 'TANGENT':
                found.add(("tangent", n.uv_map))
            elif kind == "ShaderNodeTangent" and n.direction_type == 'UV_MAP':
                found.add(("tangent", n.uv_map))
    return len(found)


_OVER_LIMITS = set()     # (material, map-wide layers) whose shared build went past Eevee's limits


def _over_key(base, layers):
    return base[0], tuple(layers)


def built_layers(obj):
    from .landscape_layers import built
    return built(obj)


def _lightest_layer(obj, layers):
    """The painted layer of a landscape proxy with the least total weight."""
    from .landscape_layers import weight
    return min(layers, key=lambda n: weight(obj, n))


def _drop_layers(job, entry, base, obj, limit, samplers, attributes):
    """The fewest least-painted layers left out for the material to fit Eevee's limits (at least one layer kept), as
    dropping them one by one would end, found in a few builds: leaving a layer out never adds samplers or attributes,
    so a guess from the overshoot, then a binary search. Returns the material built for them."""
    from .landscape_layers import weight
    layers = list(entry["landscape_layers"])
    order = sorted(layers, key=lambda n: weight(obj, n))       # lightest first; stable as min() picked
    n, built = len(layers), {}

    def build_without(k):
        if k not in built:
            gone = set(order[:k])
            _set_layers(entry, base, obj, [l for l in layers if l not in gone])
            m = _material(job, entry, obj)
            fit = not (limit and _samplers(m) > limit) and _mesh_attributes(m) <= ATTRIBUTE_LIMIT
            built[k] = (m, fit)
        return built[k][1]

    over = max((samplers - limit) / max(samplers / n, 1) if limit and samplers > limit else 0,
               (attributes - ATTRIBUTE_LIMIT) / max(attributes / n, 1) if attributes > ATTRIBUTE_LIMIT else 0)
    guess = min(max(int(-(-over // 1)), 1), n - 1)
    lo, hi = (1, guess) if build_without(guess) else (guess + 1, n - 1)
    while lo < hi:      # the fewest that fit in [lo, hi] (n - 1 when none does)
        mid = (lo + hi) // 2
        if build_without(mid):
            hi = mid
        else:
            lo = mid + 1
    build_without(lo)
    _set_layers(entry, base, obj, [l for l in layers if l not in set(order[:lo])])
    return built[lo][0]


def _set_layers(entry, base, obj, layers):
    """Build for these layers of a landscape proxy, read from the channels the mesh keeps them in."""
    from . import landscape_layers
    from .weightmaps import images
    packed, maps = landscape_layers.table(obj), images(obj)
    entry["landscape_world"] = bool(obj.get(landscape_layers.ALL))
    entry["landscape_layers"] = layers
    entry["landscape_dropped"] = sorted(set(landscape_layers.layers(obj)) - set(layers)) if entry["landscape_world"] else []
    entry["landscape_channels"] = {l: list(packed[l]) for l in layers if l in packed and packed[l][0] not in maps}
    entry["landscape_images"] = {l: [maps[packed[l][0]].name, packed[l][1]] for l in layers
                                 if l in packed and packed[l][0] in maps}
    # map-wide textures the meshes paint themselves (biome maps): parameter -> image
    entry["biome_maps"] = {k: v for k, v in dict(obj.get("mp_biome_maps") or {}).items() if bpy.data.images.get(v)}
    # their rectangles, as the material built before worked them out (ue_graph.maptex.finish)
    known = json.loads((obj.active_material or {}).get("mp_map_textures") or "{}") if obj.active_material else {}
    entry["biome_rects"] = {k: known[k]["rects"] for k in entry["biome_maps"] if k in known}
    # a colour map following the painted masks (biome_colours): mixed in the shader
    from . import biome_colours
    entry["biome_follow"] = biome_colours.config(obj, known)
    entry["name"] = "%s (%s)" % (base[1], "+".join(layers) if layers else "no layers")
    entry["variant"] = _digest("%s layers %s%s %s %s" % (base[0], landscape_layers.key(obj, layers),
                                                      " world" if entry["landscape_world"] else "",
                                                      sorted(entry["biome_maps"].items()),
                                                      json.dumps(entry["biome_follow"], sort_keys=True)))


def _values_over(context, material_data, texture_data, override_parameters, own_textures):
    """The values this slot sets over the material's own: FP's overlay, a rebuild's (wrap.py), the wrap's (except
    textures in `own_textures` or set already) and Rim Light's. Returns (all of them, those under the wrap as JSON)."""
    overlay = _overlay(texture_data, override_parameters, material_data.get("MPValues"))
    # rebuilding a material (wrap.py): reapply the values it was built with
    for kind, values in (material_data.get("MPOverlay") or {}).items():
        overlay[kind] = dict(values, **(overlay.get(kind) or {}))
    base = json.dumps(overlay, sort_keys=True) if overlay else ""
    # wrap values go over those, except textures the material (or its style) sets itself
    # (weapon diffuse, normals, masks, customization mask)
    if wrap := material_data.get("MPWrap"):
        own = set(own_textures) | set(overlay.get("textures") or {})
        for kind, values in _overlay(None, None, wrap).items():
            if kind == "textures":
                values = {k: v for k, v in values.items() if k not in own}
            overlay[kind] = dict(overlay.get(kind) or {}, **values)
    # Rim Light off (default): zero the rim light of character materials (MF_RimV3 baseBrightness)
    if not (getattr(context, "options", None) or {}).get("RimLight"):
        overlay.setdefault("scalars", {})["baseBrightness"] = 0.0
    return overlay, base


def _bridge_preview(context, material_data, texture_data, override_parameters):
    """A Bridge import's preview, from FP's material data alone (UE rebuilds the material): its master is FP's
    BaseMaterialPath, the same as the app's chain gives."""
    path = material_data.get("Path")
    if not path:
        return None
    overlay, _ = _values_over(context, material_data, texture_data, override_parameters,
                              (t.get("Name") for t in material_data.get("Textures") or []))
    vectors = {v.get("Name"): v.get("Value") for v in material_data.get("Vectors") or []}
    _outcome(context, "bridge preview")
    return bridge_import.preview(material_data.get("BaseMaterialPath"), vectors, path, material_data.get("Name") or "material",
                                 overlay, _digest("%s bridge" % json.dumps(overlay, sort_keys=True)))


def build_exact(context, material_data, texture_data=None, override_parameters=None, obj=None):
    """The exact Blender material for FP's material data, or None (FP's presets then). A Bridge import's: a preview."""
    if bridge_import.on(context):
        if construction.is_build(material_data.get("BaseMaterialPath")):
            construction.tag(obj)       # UE Bridge sends it on
        return _bridge_preview(context, material_data, texture_data, override_parameters)
    if bpy.app.version < (5, 0, 0):
        return None
    job = _session(context)
    if job["down"]:
        _outcome(context, "FP shader, the app isn't answering")
        return None
    build.mark_bounds([obj] if obj else [])     # UE's Object Position is per object even for a shared material
    path = material_data.get("Path")
    if not path:
        return None
    from .texture_sizes import norm
    job["app"].sizing = norm(path) in job["app"].sized
    try:
        entry = dict(job["app"].get("material", path))
    except AppError as e:
        if "isn't answering" in str(e):
            job["down"] = True
            _log("the FP app's bridge isn't answering at %s: FP's own materials this import" % URL)
            _outcome(context, "FP shader, the app isn't answering")
        else:
            _failed(context, material_data.get("Name"), str(e))
        return None
    overlay, base = _values_over(context, material_data, texture_data, override_parameters, entry.get("textures") or {})
    wrap = material_data.get("MPWrap")
    if not (getattr(context, "options", None) or {}).get("RimLight"):
        # fixed, not a control: Rim V3 folds away, and Post FX with it when nothing else is on
        entry["fixed"] = {"baseBrightness": 0.0}
    if overlay:
        for kind, values in overlay.items():
            entry[kind] = dict(entry.get(kind) or {}, **values)
        entry["variant"] = _digest(json.dumps(overlay, sort_keys=True))
    # Rebuild On (rebase.py): another game material's shader with the material's own values
    if rebased := material_data.get("MPRebase"):
        from . import rebase
        rebase.onto(entry, job["app"].get("material", rebased))
    # game-driven parameters kept as controls (elimination.py: NewDissolveGradient)
    if live := material_data.get("MPLive"):
        entry["live"] = sorted(live)
        entry["variant"] = _digest("%s live %s" % (entry.get("variant", ""), " ".join(entry["live"])))
    # textures capped smaller (Max / Map Texture Size): a material of its own, never shared with full-size ones
    if cap := texture_cap(context):
        entry["variant"] = _digest("%s cap%d" % (entry.get("variant", ""), cap))
        entry["cap"] = cap      # and a shape of its own: build_like shares the images it doesn't swap
    # flipbook sprite: UV0 is the sub-image the particle shows (env.uv)
    if sprite := material_data.get("MPSprite"):
        entry["sprite"] = [float(x) for x in sprite]
        entry["variant"] = _digest("%s %s" % (entry.get("variant", ""), entry["sprite"]))
    # ribbon: particle values are mesh attributes (env._particle_attr)
    if material_data.get("MPRibbon"):
        entry["ribbon"] = True
        entry["variant"] = _digest("%s ribbon" % entry.get("variant", ""))
    # particle effect piece: World Position Offset also moves its vertices (build.build_one)
    if obj is not None and obj.get("mp_effect") in ("Sprite", "Ribbon", "Mesh", "Decal"):
        entry["particle"] = True
        entry["variant"] = _digest("%s particle" % entry.get("variant", ""))
    # shell fur layer or its base (material_porter.shells): World Position Offset puts it where the game draws it
    if material_data.get("MPMoves"):
        entry["moves"] = True
        entry["variant"] = _digest("%s moves" % entry.get("variant", ""))
    # a face that swaps its pieces by the face's curves (Peely's eyes and brows) or by eye and brow indices (WartyBrine's):
    # World Position Offset folds the unused ones away (build hides them)
    elif any(re.search(r"_pose$|^flipbook_face_[lr]_(eye|brow)_index$", str(x.get("Name", "")).lower())
             for x in material_data.get("Scalars") or []):
        entry["folds"] = True
        entry["variant"] = _digest("%s folds" % entry.get("variant", ""))
    # a player build's planks fly in (material_porter.construction)
    if construction.is_build(entry.get("master")):
        construction.prepare(entry)
        construction.tag(obj)
        entry["variant"] = _digest("%s builds" % entry.get("variant", ""))
    # the blue shape behind them: World Position Offset pushes it away from the camera
    from . import build_preview
    if build_preview.is_preview(entry.get("master")):
        entry["moves"] = True
        entry["variant"] = _digest("%s moves" % entry.get("variant", ""))
    # import's subsurface values (fur its own); a cosmetic's materials get the controls even where the game doesn't scatter
    sss = subsurface(context, material_data)
    entry["cosmetic"] = cosmetic_material(context, material_data)
    # shell fur layer (material_porter.shells): scatters fully
    if material_data.get("MPShell"):
        entry["shell"] = True
        entry["variant"] = _digest("%s shell" % entry.get("variant", ""))
    if tuple(sss) != (1.0, 0.0, 1.0, 0.5) or entry["cosmetic"]:
        entry["variant"] = _digest("%s sss %g %g %g %g %s" % ((entry.get("variant", ""),) + tuple(sss) + (entry["cosmetic"],)))
    # Landscape proxy (marked by placement.after_import; FP exports painted layers as colour attributes):
    # one material per set of layers, as UE compiles each component, so other layers' textures fold away
    # (the Ch4 jungle landscape samples 43 textures over all layers, past Eevee's 32, and rendered magenta)
    landscape_base = (entry.get("variant", ""), entry["name"])
    if obj is not None and obj.type == 'MESH' and obj.get("mp_landscape"):
        # all of a map's layers (one material for its proxies), the painted ones (a map past Eevee's limits with all
        # of them), or all on a mesh a material was put on (to paint)
        from .landscape_layers import MAP, built, painted
        layers = built(obj)
        if obj.get(MAP) and _over_key(landscape_base, layers) in _OVER_LIMITS:
            layers = painted(obj)
        _set_layers(entry, landscape_base, obj, layers)
    # lay out each tree when a node editor first shows it (two fifths of build time, cosmetic)
    build.LAZY_LAYOUT = True
    try:
        mat = _material(job, entry, obj)
        # Eevee limits image samplers per material on OpenGL, and mesh attributes read on every backend (past either:
        # magenta). A proxy still over a limit drops its least painted layer, repeatedly.
        limit = _sampler_limit() if entry.get("landscape_layers") else None
        while entry.get("landscape_layers") and len(entry["landscape_layers"]) > 1:
            samplers, attributes = _samplers(mat), _mesh_attributes(mat)
            if not (limit and samplers > limit) and attributes <= ATTRIBUTE_LIMIT:
                break
            from .landscape_layers import MAP, painted
            shared = obj.get(MAP) and _over_key(landscape_base, entry["landscape_layers"]) not in _OVER_LIMITS \
                and entry["landscape_layers"] == built_layers(obj)
            if shared:      # the map-wide build doesn't fit: this material builds per proxy's painted layers from now on
                _OVER_LIMITS.add(_over_key(landscape_base, entry["landscape_layers"]))
                layers = painted(obj) or entry["landscape_layers"][:1]
                _set_layers(entry, landscape_base, obj, layers)
                mat = _material(job, entry, obj)
                continue
            _log("%s: %s - its least painted layers left out" % (entry["name"], (
                "%d image samplers over Eevee's %d on OpenGL" % (samplers, limit)) if limit and samplers > limit else
                "%d mesh attributes over Eevee's %d" % (attributes, ATTRIBUTE_LIMIT)))
            mat = _drop_layers(job, entry, landscape_base, obj, limit, samplers, attributes)
            break
    except Exception as e:
        at = traceback.extract_tb(e.__traceback__)[-1]
        _failed(context, material_data.get("Name"), "%s: %s, at %s:%d" % (
            type(e).__name__, e, os.path.basename(at.filename), at.lineno))
        return None
    finally:
        build.LAZY_LAYOUT = False
    _notes(context, job["notes"])
    if build.KEY_SUBSURFACE in mat:
        # the root group node is the only one in its tree with those inputs
        values = {build.SKIN_SUBSURFACE_INPUT: sss.skin, build.SUBSURFACE_INTENSITY: sss.skin,
                  build.BASE_SUBSURFACE: sss.base, build.PROFILE_COLOUR: sss.colour,
                  build.SCATTER_DISTANCE: mat[build.KEY_SUBSURFACE] * sss.scale}
        for n in mat.node_tree.nodes:
            if n.bl_idname == "ShaderNodeGroup" and build.SCATTER_DISTANCE in n.inputs:
                for name, v in values.items():
                    if name in n.inputs:
                        n.inputs[name].default_value = v
    # what an Unreal renderer reads to rebuild it there (bridge_import)
    mat[bridge_import.KEY_MASTER] = str(entry.get("master") or "")
    mat[bridge_import.KEY_PARAMS] = bridge_import.params_json(overlay)
    if material_data.get("MPOutline"):
        params.add_feature(mat, "Outline")
    if rebased:
        mat["mp_rebase"] = rebased
        params.add_feature(mat, "Rebuilt On " + rebased.rsplit("/", 1)[-1].split(".")[0])
    if params.KEY_GAME not in mat:      # a new build: what Reset to game goes back to
        params.snapshot(mat)
        params.carry_overrides(mat)
    params.apply_overrides(mat)         # last: over the import's own subsurface values
    # LEGO face: rig placement of the character accents per mouth pose (face_anim.py)
    if rig := material_data.get("MPFaceRig"):
        mat["mp_face_rig"] = rig
    # remember the values under the wrap and the wrap's name, to change or remove it later
    for key, value in ((KEY_OVERLAY, base), (KEY_WRAP, str(wrap.get("Label") or "wrap") if wrap else "")):
        if value:
            mat[key] = value
        elif key in mat:
            del mat[key]
    return mat
