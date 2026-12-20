"""A material sent on its own (the app's Material export) goes onto the selected meshes: built into the active one's
active slot, the same material then in each other selected mesh's active slot. What the material reads off a mesh is
made on them when missing: a landscape material's layers, in weightmap images the meshes share (weightmaps: three
layers to an image, unpainted, every one of them in the material, ready to paint), other geometry attributes it
samples, and its UV maps (copies of the last, as UE clamps)."""
import bpy

from ..logger import Log

# attributes every mesh has, or that Blender works out
BUILT_IN = {"position", "normal", "uv", "uvmap", "color", "col", "uv0", ""}


def onto_selected(ctx, materials):
    """Import the materials onto the selected meshes; False (nothing done) when no mesh is selected."""
    meshes = [o for o in bpy.context.selected_objects if o.type == 'MESH']
    if not meshes:
        return False
    active = bpy.context.active_object if bpy.context.active_object in meshes else meshes[0]
    for material in materials:
        if not active.material_slots:
            active.data.materials.append(None)
        slot = active.material_slots[active.active_material_index]
        # a new material in the slot: the import builds into it, the mesh's former one stays as it was
        slot.material = bpy.data.materials.new(material.get("Name") or "Material")
        ctx.import_material(slot, material, {})
        built = slot.material
        made = set()
        if layers := _layers(built):
            # a landscape material: its layers in weightmaps on the meshes (marked as landscapes), then built again
            # for them as a landscape import does
            from .weightmaps import ensure
            ensure(meshes, sorted(layers))
            made.add("weightmaps (%d layers)" % len(layers))
            for o in meshes:
                made |= make_attributes(o, built)
            first = built
            slot.material = bpy.data.materials.new(material.get("Name") or "Material")
            ctx.import_material(slot, material, {})
            built = slot.material
            if first is not built and not first.users:
                bpy.data.materials.remove(first)
        for o in meshes:
            if o is not active:
                if not o.material_slots:
                    o.data.materials.append(built)
                else:
                    o.material_slots[o.active_material_index].material = built
        for o in meshes:
            made |= make_attributes(o, built)
        Log.info("%s onto %s%s" % (built.name, ", ".join(o.name for o in meshes),
                                   ": made " + ", ".join(sorted(made)) if made else ""))
    return True


def keep_data_only(ctx, materials):
    """Data method, nothing selected: build the materials with a fake user, so they stay in the file (Blender drops
    a material no object uses on save)."""
    before = set(bpy.data.materials)
    for material in materials:
        Log.info(f"Importing Material: {material.get('Name')}")
        ctx.import_material(None, material, {}, True)
    for built in set(bpy.data.materials) - before:
        if not built.users and built.node_tree is not None and built.node_tree.nodes:
            built.use_fake_user = True
            Log.info(f"{built.name}: kept with a fake user (Blender selection empty)")


def _layers(material):
    """A landscape material's layers: the names of its landscape layer nodes ("layer <name>", reading a colour
    attribute or a weightmap). A Bridge preview has no nodes: its game graph's layer names then."""
    if material is not None and material.get("mp_bridge") and material.get("mp_path"):
        return set(graph_layers(str(material["mp_path"])))
    return {n.label[len("layer "):] for tree in _trees(material) for n in tree.nodes
            if n.bl_idname in ("ShaderNodeVertexColor", "ShaderNodeTexImage") and n.label.startswith("layer ")}


LANDSCAPE_LAYER_TYPES = ("MaterialExpressionLandscapeLayerSample", "MaterialExpressionLandscapeLayerWeight",
                         "MaterialExpressionLandscapeLayerSwitch", "MaterialExpressionLandscapeLayerBlend")
_GRAPH_LAYERS = {}      # game path: frozenset of layer names (the app's graphs don't change in a session)


def graph_layers(path, app=None):
    """The landscape layer names a game material's graph and its functions read (the FP app's graph dumps), for a
    Bridge preview, which UE builds: every layer of the master, whichever its switches use. Empty when the app
    can't answer."""
    if path in _GRAPH_LAYERS:
        return _GRAPH_LAYERS[path]
    import json
    if app is None:
        from .app_client import AppClient
        from .hook import URL
        app = AppClient(URL)
    names, seen = set(), set()
    try:
        entry = app.get("material", path)
        todo = [app.local(entry["graph"])] if entry.get("graph") else []
        while todo:
            file = todo.pop()
            if file in seen:
                continue
            seen.add(file)
            with open(file, encoding="utf-8") as f:
                exports = json.load(f)
            for x in exports:
                t, p = x.get("Type"), x.get("Properties") or {}
                if t in LANDSCAPE_LAYER_TYPES:
                    names.add(p.get("ParameterName"))
                    names |= {layer.get("LayerName") for layer in p.get("Layers") or []}
                elif t == "MaterialExpressionMaterialFunctionCall":
                    objpath = (p.get("MaterialFunction") or {}).get("ObjectPath", "")
                    if objpath and not objpath.startswith("/Engine/"):     # the engine's functions read no layers
                        try:
                            todo.append(app.graph(objpath))
                        except Exception as e:      # a function the app can't dump: its layers are missed
                            Log.info("layers of %s: %s" % (objpath, e))
    except Exception as e:
        Log.info("landscape layers of %s: %s" % (path, e))
        return frozenset()
    found = _GRAPH_LAYERS[path] = frozenset(n for n in names if n and n != "None" and not n.startswith("__"))
    return found


def _trees(material):
    """A material's node tree and every group tree under it."""
    seen, todo = {}, [material.node_tree] if material and material.node_tree else []
    while todo:
        tree = todo.pop()
        if tree is None or tree.name in seen:
            continue
        seen[tree.name] = tree
        todo += [n.node_tree for n in tree.nodes if n.bl_idname == "ShaderNodeGroup"]
    return list(seen.values())


def _reads(material):
    """What a material's trees read off a mesh: (colour layer names, geometry attribute names, UV map names)."""
    colors, attributes, uvs = set(), set(), set()
    seen, todo = set(), [material.node_tree] if material and material.node_tree else []
    while todo:
        tree = todo.pop()
        if tree is None or tree.name in seen:
            continue
        seen.add(tree.name)
        for n in tree.nodes:
            kind = n.bl_idname
            if kind == "ShaderNodeGroup":
                todo.append(n.node_tree)
            elif kind == "ShaderNodeVertexColor" and n.layer_name and not n.label.startswith("layer "):
                colors.add(n.layer_name)
            elif kind == "ShaderNodeAttribute" and n.attribute_type == 'GEOMETRY' and n.attribute_name:
                attributes.add(n.attribute_name)
            elif kind in ("ShaderNodeUVMap", "ShaderNodeNormalMap", "ShaderNodeTangent") and getattr(n, "uv_map", ""):
                uvs.add(n.uv_map)
    return colors, attributes - colors, uvs


def make_attributes(obj, material):
    """The attributes `material` reads that `obj`'s mesh lacks, made; returns their names."""
    mesh = obj.data
    colors, attributes, uvs = _reads(material)
    made = set()
    for name in sorted(colors) + sorted(attributes):
        # the plugin's own attributes are made by its imports (mp_tangent: baked below), not left empty
        if name.lower() in BUILT_IN or name in mesh.attributes or name.startswith("mp_"):
            continue
        mesh.color_attributes.new(name, 'FLOAT_COLOR', 'POINT')
        made.add(name)
    # UE reads a UV channel the mesh lacks from its last one
    from .placement import copy_last_uv
    uvs -= {"mp_weights"}
    made.update(copy_last_uv(mesh, uvs))
    for name in sorted(uvs):
        if name and name not in mesh.uv_layers:     # a mesh with no UV map at all
            mesh.uv_layers.new(name=name)
            made.add(name)
    if "mp_tangent" in attributes and "mp_tangent" not in mesh.attributes:
        from .effects import bake_tangents
        bake_tangents(mesh)
        if "mp_tangent" in mesh.attributes:
            made.add("mp_tangent")
    return made
