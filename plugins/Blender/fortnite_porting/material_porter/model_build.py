"""UEFormat's model import with the mesh built from its arrays by foreach_set: from_pydata turns them into tuples,
the corner list and material indices were Python loops (about 30 s of a 9500-actor map import). Same mesh data."""
from __future__ import annotations

from typing import cast

import bpy
import numpy as np
from bpy.types import ByteColorAttribute, Mesh, Object
from mathutils import Vector

from ..ueformat.importer.archive.reader import FArchiveReader
from ..ueformat.importer.create.skeleton import create_skeleton
from ..ueformat.importer.create.space import to_blender_space
from ..ueformat.importer.dto.model import ModelDto
from ..ueformat.importer.import_context import UEFormatImport, parse_body, parse_header
from ..ueformat.options import UEModelOptions


def _fill_mesh(mesh: Mesh, vertices, indices, flat: bool) -> np.ndarray:
    """What from_pydata does for triangles, straight from the arrays (it rebuilds them as tuples); returns each
    corner's vertex index."""
    verts = np.asarray(vertices, dtype=np.float32).reshape(-1, 3)
    corners = np.asarray(indices, dtype=np.int32).reshape(-1)
    faces = len(corners) // 3
    mesh.vertices.add(len(verts))
    mesh.loops.add(len(corners))
    mesh.polygons.add(faces)
    mesh.vertices.foreach_set("co", verts.ravel())
    mesh.polygons.foreach_set("loop_start", np.arange(0, len(corners), 3, dtype=np.int32))
    mesh.polygons.foreach_set("vertices", corners)
    if faces:   # (from_pydata marks every face flat; smooth meshes then cleared it, keeping the attribute)
        sharp = mesh.attributes.new("sharp_face", "BOOLEAN", "FACE")
        sharp.data.foreach_set("value", np.full(faces, flat, dtype=bool))
    if faces:
        mesh.update(calc_edges=True)
    return corners


def create_model(dto: ModelDto, options: UEModelOptions, name: str) -> Object | None:
    return_object = None
    target_lod = min(options.target_lod, len(dto.lods) - 1) if dto.lods else 0
    created_lods: list[Object] = []

    for index, lod in enumerate(dto.lods):
        if index != target_lod:
            continue

        lod_name = f"{name}_{lod.name}"
        mesh_data = bpy.data.meshes.new(lod_name)
        # smooth when the file has normals (no sharp_face), flat otherwise, as from_pydata + use_smooth gave
        vertices = _fill_mesh(mesh_data, lod.vertices, lod.indices, flat=len(lod.normals) == 0)

        mesh_object = bpy.data.objects.new(lod_name, mesh_data)
        return_object = mesh_object
        if options.link:
            bpy.context.collection.objects.link(mesh_object)

        if len(lod.normals) > 0:
            mesh_data.normals_split_custom_set_from_vertices(lod.normals)
            if bpy.app.version < (4, 1, 0):
                mesh_data.use_auto_smooth = True

        if lod.weights and dto.skeleton and dto.skeleton.bones:
            for weight in lod.weights:
                bone_name = dto.skeleton.bones[weight.bone_index].name
                vertex_group = mesh_object.vertex_groups.get(bone_name)
                if not vertex_group:
                    vertex_group = mesh_object.vertex_groups.new(name=bone_name)
                vertex_group.add([weight.vertex_index], weight.weight, "ADD")

        if options.import_morph_targets and lod.morphs:
            if not mesh_object.data.shape_keys:
                mesh_object.shape_key_add(name="Basis", from_mix=False)
            for morph in lod.morphs:
                key = mesh_object.shape_key_add(from_mix=False)
                key.name = morph.name
                key.interpolation = "KEY_LINEAR"
                for delta in morph.deltas:
                    key.data[delta.vertex_index].co += Vector(delta.position)
                key.value = 0

        def squish(array):
            return array.reshape(array.size)

        for color_info in lod.colors:
            remapped = color_info.data[vertices]
            vertex_color = cast(
                ByteColorAttribute,
                mesh_data.color_attributes.new(domain="CORNER", type="BYTE_COLOR", name=color_info.name),
            )
            vertex_color.data.foreach_set("color", squish(remapped))

        for i, uvs in enumerate(lod.uvs):
            remapped = uvs[vertices]
            uv_layer = mesh_data.uv_layers.new(name="UV" + str(i))
            uv_layer.data.foreach_set("uv", squish(remapped))

        if lod.materials:
            material_index = np.zeros(len(mesh_data.polygons), dtype=np.int32)
            for i, material in enumerate(lod.materials):
                mat = bpy.data.materials.get(material.material_name)
                if mat is None:
                    mat = bpy.data.materials.new(name=material.material_name)
                mesh_data.materials.append(mat)
                start_face_index = material.first_index // 3
                material_index[start_face_index:start_face_index + material.num_faces] = i
            mesh_data.polygons.foreach_set("material_index", material_index)

        created_lods.append(mesh_object)

    skeleton_object = create_skeleton(dto, options, name, created_lods)
    if skeleton_object is not None:
        return_object = skeleton_object

    if options.import_collision and dto.collisions:
        for index, collision in enumerate(dto.collisions):
            collision_name = index if collision.name == "None" else collision.name
            collision_object_name = f"UCX_{name}_{collision_name}"
            collision_mesh_data = bpy.data.meshes.new(collision_object_name)
            _fill_mesh(collision_mesh_data, collision.vertices, collision.indices, flat=True)
            collision_mesh_object = bpy.data.objects.new(collision_object_name, collision_mesh_data)
            collision_mesh_object.display_type = "WIRE"
            if created_lods:
                collision_mesh_object.parent = created_lods[0]
            if options.link:
                bpy.context.collection.objects.link(collision_mesh_object)

    return return_object


def import_file_with_dto(options: UEModelOptions, path):
    """UEFormatImport(options).import_file_with_dto(path), models built by create_model above."""
    with open(path, "rb") as f, FArchiveReader(f.read()) as ar:
        header, body = parse_header(ar)
        dto = parse_body(header, body)
    if not isinstance(dto, ModelDto):
        return UEFormatImport(options).import_file_with_dto(path)
    to_blender_space(dto, header.file_version, options.scale_factor)
    return create_model(dto, options, header.object_name), dto
