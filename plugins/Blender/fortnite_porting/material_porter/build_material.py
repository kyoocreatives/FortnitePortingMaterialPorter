"""A finished building piece's materials, and the ones the game swaps in while it builds.

The meshes come with "Static" materials, whose master has the building animation switched off: Construction can't move
them. Each PBW actor (AnimatingMaterialMappings) names the one to use while building, one for walls and one for floors,
roofs and stairs, in the same folder. Most door leaves have none: theirs, with the master's animation switched on."""
import json
import re
import types

import bpy

from . import bridge_import, build, hook

MASTER = "/Game/Packages/Fortnite_UniqueMaterials_1/Builder_2.Builder_2"
_LEVEL = r"(?P<set>Brick|Metal)_lvl(?P<n>[123])_Static_INST"
_WOOD = {"wood_lvl1_static": "Wood_lvl1_", "wood_level2_static": "Wood_Level2_", "wood_lvl3_static": "wood_lvl3_"}
_DOOR = re.compile(r"(wood_lvl[123]_door_static|b3_door)$", re.I)
DOOR_SWITCHES = {"Builder Material": True, "3dAnimationBuild": False, "debug build motion": False}
_FLAT = re.compile(r"_(Floor|Balcony|Stair|Roof(?!wall))", re.I)    # by mesh name: the pieces with "Floor" materials


def job_like(mat):
    """An import job to build a material as `mat` was: exact, or a Bridge import's preview."""
    preview = bool(mat.get(bridge_import.KEY_BRIDGE))
    return types.SimpleNamespace(options={bridge_import.OPTION: preview}, type=types.SimpleNamespace(name="MESH"))


def overlay(mat):
    """The values `mat` was built with over the game material's own."""
    return json.loads(mat.get(hook.KEY_OVERLAY) or mat.get(bridge_import.KEY_PARAMS) or "{}")


def building(path, mesh_name):
    """(path, switches) of the material that builds in place of the finished one at `path`; None when it isn't one."""
    folder, _, name = str(path or "").rpartition("/")
    name = name.split(".")[0]
    if _DOOR.match(name):
        return path, DOOR_SWITCHES
    flat = bool(_FLAT.search(mesh_name))
    if stem := _WOOD.get(name.lower()):
        new = stem + ("Floor" if flat else "Wall")
    elif m := re.fullmatch(_LEVEL, name, re.I):
        new = "%s_lv%s_Floor_INST" % m.group("set", "n") if flat else "%s_lvl%s_Wall" % m.group("set", "n")
    else:
        return None
    return "%s/%s.%s" % (folder, new, new), {}


def _wanted(piece, mat):
    if mat is None or (overlay(mat).get("switches") or {}).get("Builder Material"):
        return None
    return building(mat.get(build.KEY_PATH), piece.data.name)


def finished(piece):
    """True when the piece wears a material that can't build."""
    return any(_wanted(piece, s.material) for s in piece.material_slots)


def swap(piece):
    """Put the building materials on this piece alone (its mesh may be shared). False when one couldn't be built."""
    made = {}
    for slot in piece.material_slots:
        if (mat := slot.material) is None or mat in made or not (want := _wanted(piece, mat)):
            continue
        path, switches = want
        values = {k.capitalize(): v for k, v in overlay(mat).items()}
        values["Switches"] = dict(values.get("Switches") or {}, **switches)
        name = path.rsplit(".", 1)[-1] + (" Building" if switches else "")
        new = hook.build_exact(job_like(mat), {"Path": path, "Name": name, "BaseMaterialPath": MASTER,
                                               "MPValues": values}, obj=piece)
        if new is None:
            return False
        if mat.get(bridge_import.KEY_BRIDGE):       # previews are flat: keep the piece's colour
            new.diffuse_color = mat.diffuse_color
        made[mat] = new
    for slot in piece.material_slots:
        if new := made.get(slot.material):
            slot.link = 'OBJECT'
            slot.material = new
    return True


class FPMP_OT_EnableConstruction(bpy.types.Operator):
    """Give the selected building pieces the materials the game uses while they are built, so Built moves their planks (with the FP app open)"""
    bl_idname = "fpmp.enable_construction"
    bl_label = "Enable Construction"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(o.type == 'MESH' and finished(o) for o in context.selected_objects)

    def execute(self, context):
        todo = [o for o in context.selected_objects if o.type == 'MESH' and finished(o)]
        try:
            failed = [o.name for o in todo if not swap(o)]
        except hook.AppError as e:
            self.report({'ERROR'}, "The FP app isn't answering: open FortnitePorting MP and load the game (%s)" % e)
            return {'CANCELLED'}
        if failed:
            self.report({'WARNING'}, "%s: the building material couldn't be built (see the log)" % ", ".join(failed))
        return {'FINISHED'} if len(failed) < len(todo) else {'CANCELLED'}


CLASSES = (FPMP_OT_EnableConstruction,)
