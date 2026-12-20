"""What the map reader adds to a placed mesh (the MaterialPorterMesh fields),
applied once FP has made its object."""
import bpy
from mathutils import Matrix

from .meshes import spline_bend, white_colors


def after_import(mesh, obj, mesh_obj, scale, landscape_detail=1):
    """Apply a spline mesh's bend (UE's slice transform, on a copy of the mesh), white vertex
    colours where the mesh has none (what UE reads there), a landscape's detail (every Nth grid line), and the
    component's custom primitive data / an instance's custom data as the object properties the exact materials read
    (mp_cpd<i>, mp_pic<i>)."""
    if obj is not None and (bone := mesh.get("MPParentBone")):
        follow_bone(obj, bone)
    target = mesh_obj if mesh_obj is not None else obj
    if (fx := mesh.get("MPEffect") or {}).get("Kind") == "Mesh":
        from . import effects
        effects.tag_mesh(target, fx)
    for key, tag in (("MPHidden", "mp_hidden"), ("MPLayer", "mp_layer")):
        if value := mesh.get(key):
            for o in (obj, mesh_obj):
                if o is not None:
                    o[tag] = 1.0 if value is True else str(value)
    if target is None or target.type != 'MESH':
        return
    if sp := mesh.get("MPSpline"):
        target.data = spline_bend(target.data, sp, scale)
    if bpy.app.version >= (5, 0, 0):
        white_colors(target.data)
    if (names := mesh.get("MPLayerNames")) is not None:
        # a landscape's weight layers, by the LayerName its materials sample. An unpainted
        # landscape is marked too, with an empty table: its materials are built per set of
        # painted layers (hook.build_exact)
        for attribute in target.data.color_attributes:
            if attribute.name in names:
                attribute.name = names[attribute.name]
        # three to an attribute (Eevee reads 14 mesh attributes a material at most)
        from .landscape_layers import order, pack
        present = [n for n in names.values() if n in target.data.color_attributes]
        pack(target, present, order(bpy.context.scene, present))
        target["mp_landscape"] = 1.0
        target["mp_tile"] = mesh.get("Path")
        if grass := mesh.get("MPGrass"):
            # its material's grass outputs and their types: the editor's Scatter mode and grass_masks read them
            import json
            target["mp_grass"] = json.dumps(grass)
        if landscape_detail > 1:
            from .landscape_detail import reduce
            old = target.data
            target.data = reduce(old, landscape_detail)
            if target.data is not old and not old.users:
                bpy.data.meshes.remove(old)
    # the actor this mesh came from (a lamp's housing and its light share one; see shadow_linking)
    if actor := mesh.get("MPActor"):
        target["mp_actor"] = str(actor)
    if cpd := mesh.get("MPPrimitiveData"):
        target["mp_cpd"] = 1.0
        # the count: an index past it reads the material parameter's default, as in UE
        target["mp_cpd_n"] = float(len(cpd))
        for j, x in enumerate(cpd):
            target["mp_cpd%d" % j] = float(x)
    # a component that casts no shadow in the game (a lamp's housing around its light)
    if mesh.get("MPCastShadow") is False:
        target.visible_shadow = False
    # seen only through its shadow (a tree's shadow proxy; the tree casts none itself)
    if mesh.get("MPShadowOnly"):
        target.visible_camera = target.visible_diffuse = target.visible_glossy = False
        target.visible_transmission = target.visible_volume_scatter = False
        target.visible_shadow = True
        target["mp_shadow_only"] = 1.0
    if pic := mesh.get("MPInstanceData"):
        target["mp_pic"] = float(len(pic))
        for j, x in enumerate(pic):
            target["mp_pic%d" % j] = float(x)


_UVS = {}       # material name -> (session id, UV maps its trees read)


def uvs_read(material):
    """The UV map names an exact material's trees read, including nested groups. Walked once per
    (name, id), so a material rebuilt under the same name is walked again."""
    name = material.name
    hit = _UVS.get(name)
    if hit is not None and hit[0] == material.session_uid:
        return hit[1]
    names = set()
    if name.startswith("MP ") and material.node_tree is not None:
        seen, todo = set(), [material.node_tree]
        while todo:
            tree = todo.pop()
            if tree is None or tree.name in seen:
                continue
            seen.add(tree.name)
            for node in tree.nodes:
                kind = node.type
                if kind == 'GROUP':
                    todo.append(node.node_tree)
                elif kind in ('UVMAP', 'NORMAL_MAP', 'TANGENT') and node.uv_map:
                    names.add(node.uv_map)
    _UVS[name] = (material.session_uid, names)
    return names


def ensure_uvs(mesh, material):
    """UE binds a texture coordinate the mesh lacks to its last UV channel (the vertex factory fills
    the remaining streams with it). So each UV map the material reads that the mesh lacks becomes a
    copy of the mesh's last one (Blender samples one texel from a missing map). A mesh with no UV map
    gets none, and mesh data is shared by its instances, so one that has the map is left alone."""
    return copy_last_uv(mesh, uvs_read(material))


def copy_last_uv(mesh, names):
    """The UV maps in `names` the mesh lacks, made as copies of its last one (UE's clamp); returns them."""
    layers = mesh.uv_layers
    count = len(layers)
    missing = [n for n in sorted(names) if n and n not in layers]
    if not count or not missing or not len(mesh.loops):
        return []
    import numpy
    buf = numpy.empty(len(mesh.loops) * 2, dtype=numpy.float32)
    layers[count - 1].data.foreach_get("uv", buf)
    made = []
    for name in missing:
        try:
            layer = layers.new(name=name, do_init=False)
        except RuntimeError:        # Blender's limit of eight UV maps
            layer = None
        if layer is None:
            return made
        layer.data.foreach_set("uv", buf)
        made.append(name)
    return made


def ensure_slot_uvs(slot, material):
    """ensure_uvs for a mesh object's material slot (not a material read alone)."""
    obj = slot.id_data
    if material is not None and getattr(obj, "type", None) == 'MESH':
        ensure_uvs(obj.data, material)


def follow_bone(obj, bone):
    """A weapon's mod follows its attach bone: the object FP parented to the weapon's armature
    (placed in armature space) is parented to the bone instead, staying where it is."""
    armature = obj.parent
    if armature is None or armature.type != 'ARMATURE':
        return
    rest = armature.data.bones.get(bone)
    if rest is None:
        return
    # a bone's children hang from its tail
    bone_space = rest.matrix_local @ Matrix.Translation((0.0, rest.length, 0.0))
    local = obj.matrix_basis.copy()
    obj.parent_type = 'BONE'
    obj.parent_bone = rest.name
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.matrix_basis = bone_space.inverted() @ local


def after_world(objects):
    """Measure the depth under each water surface of a world import (water.bake_water), read by their materials."""
    if bpy.app.version < (5, 0, 0):
        return
    try:
        from .water import bake_water
        note = bake_water(objects)
        if note:
            print("[Material Porter] " + note)
    except Exception as e:
        print("[Material Porter] water depth not measured (%s: %s)" % (type(e).__name__, e))
