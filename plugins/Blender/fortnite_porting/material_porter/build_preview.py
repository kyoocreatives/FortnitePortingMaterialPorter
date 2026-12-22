"""The see-through blue shape of a player build under construction, whole until the planks have covered it.

The game draws it with a second mesh component (BuildingSMActor.BlueprintMeshComp) in MATERIAL, which pushes it 5 cm
away from the camera, behind the planks already placed. Here a child object shares the piece's mesh. Its material
reads its opacity from custom primitive data 6, as in UE, which a driver works out from the piece's Construction."""
import json
import types

import bpy

from . import bridge_import, build, hook
from .construction import BUILD, is_build

MATERIAL = "/Game/Packages/PBW/Blueprint/PlayerBuiltWall_BluePrintShader.PlayerBuiltWall_BluePrintShader"
MASTER = "PlayerBuiltWall_BluePrintShader"
OUTLINE = "Blueprint_Outline_Texture"       # each piece's material names its own outlines, and their channels
OPACITY = "mp_preview"                      # on the piece, 0 to 100 %
KEY = "mp_build_preview"                    # on the preview object
DATA = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0)    # 5 breaking, 6 opacity, 7 wobble, 8 hit flash
FADE = 5.0                                  # it goes over the last % built (the game's own timing is in its code)


def is_preview(master):
    return str(master or "").rsplit("/", 1)[-1].split(".")[0] == MASTER


def of(piece):
    return next((o for o in piece.children if KEY in o), None)


def outline_values(textures, vectors):
    """The piece's own outlines among its material's values, in FP's MPValues form."""
    return {"Textures": {k: v for k, v in (textures or {}).items() if k == OUTLINE},
            "Vectors": {k: v for k, v in (vectors or {}).items() if k.startswith(OUTLINE)}}


def _material(piece, mat):
    """The blue material with the outlines of the piece's material `mat`, None when the app doesn't answer."""
    preview = bool(mat.get(bridge_import.KEY_BRIDGE))
    job = types.SimpleNamespace(options={bridge_import.OPTION: preview}, type=types.SimpleNamespace(name="MESH"))
    values = {}
    if path := mat.get(build.KEY_PATH):
        entry = hook._session(job)["app"].get("material", path)
        overlay = json.loads(mat.get(hook.KEY_OVERLAY) or mat.get(bridge_import.KEY_PARAMS) or "{}")
        values = outline_values(*(dict(entry.get(k) or {}, **(overlay.get(k) or {})) for k in ("textures", "vectors")))
    return hook.build_exact(job, {"Path": MATERIAL, "Name": MASTER, "BaseMaterialPath": MATERIAL, "MPValues": values})


def add(piece):
    """Give a piece its preview. Returns the preview object, None when its material couldn't be built."""
    if (there := of(piece)) is not None:
        return there
    made = {s.material: _material(piece, s.material) for s in piece.material_slots if s.material is not None}
    if not made or None in made.values():
        return None
    ghost = piece.copy()        # the same mesh, modifiers included
    ghost.name = piece.name + " Blue Preview"
    ghost.animation_data_clear()
    for key in [k for k in ghost.keys() if k == BUILD or k.startswith("mp_cpd")]:
        del ghost[key]
    for c in piece.users_collection:
        c.objects.link(ghost)
    for slot in ghost.material_slots:
        if slot.material is not None:
            blue = made[slot.material]
            slot.link = 'OBJECT'
            slot.material = blue
    ghost.parent, ghost.parent_type = piece, 'OBJECT'
    ghost.matrix_parent_inverse.identity()
    ghost.matrix_basis.identity()
    ghost.constraints.clear()
    ghost.hide_select, ghost.visible_shadow = True, False       # clicks pick the piece
    ghost[KEY] = True
    ghost["mp_cpd"], ghost["mp_cpd_n"] = 1.0, float(len(DATA))
    for i, v in enumerate(DATA):
        ghost["mp_cpd%d" % i] = v
    if OPACITY not in piece:
        piece[OPACITY] = 100.0
        piece.id_properties_ui(OPACITY).update(min=0.0, max=100.0, subtype='PERCENTAGE', precision=1, default=100.0,
                                               description="Opacity of the blue shape the planks fly into")
    _drive(ghost, piece)
    return ghost


def _drive(ghost, piece):
    driver = ghost.driver_add('["mp_cpd6"]').driver
    driver.type = 'SCRIPTED'
    for name, prop in (("built", BUILD), ("shown", OPACITY)):
        v = driver.variables.new()
        v.name = name
        v.targets[0].id = piece
        v.targets[0].data_path = '["%s"]' % prop
    driver.expression = "shown / 100 * min(1, (100 - built) / %g)" % FADE


def remove(piece):
    if (ghost := of(piece)) is not None:
        bpy.data.objects.remove(ghost)
    if OPACITY in piece:
        del piece[OPACITY]


def pieces(context):
    return [o for o in context.selected_objects if BUILD in o]


class FPMP_OT_AddBuildPreview(bpy.types.Operator):
    """Show the game's see-through blue shape behind the selected building pieces while they are built (with the FP app open)"""
    bl_idname = "fpmp.add_build_preview"
    bl_label = "Add Blue Preview"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and bool(pieces(context))

    def execute(self, context):
        todo = [p for p in pieces(context) if of(p) is None]
        try:
            failed = [p.name for p in todo if add(p) is None]
        except hook.AppError as e:
            self.report({'ERROR'}, "The FP app isn't answering: open FortnitePorting MP and load the game (%s)" % e)
            return {'CANCELLED'}
        if failed:
            self.report({'WARNING'}, "No blue preview for %s: its material couldn't be built (see the log)" % ", ".join(failed))
        return {'FINISHED'} if len(failed) < len(todo) else {'CANCELLED'}


class FPMP_OT_RemoveBuildPreview(bpy.types.Operator):
    """Remove the blue preview of the selected building pieces"""
    bl_idname = "fpmp.remove_build_preview"
    bl_label = "Remove Blue Preview"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(of(p) for p in pieces(context))

    def execute(self, context):
        for p in pieces(context):
            remove(p)
        return {'FINISHED'}


def draw(layout, piece):
    if of(piece) is None:
        layout.operator(FPMP_OT_AddBuildPreview.bl_idname, icon='MOD_WIREFRAME')
    else:
        row = layout.row(align=True)
        row.prop(piece, '["%s"]' % OPACITY, text="Blue Preview", slider=True)
        row.operator(FPMP_OT_RemoveBuildPreview.bl_idname, text="", icon='X')


CLASSES = (FPMP_OT_AddBuildPreview, FPMP_OT_RemoveBuildPreview)
