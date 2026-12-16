"""Fortnite's elimination effect on a character (material_porter/elimination.py): add, update, remove, and its panel."""
import bpy

from ..material_porter import elimination


class FPMP_OT_AddElimination(bpy.types.Operator):
    """The game's elimination on the active character: the skin glows into the hologram, swaps to the game's dissolve
    material, is eaten from the side facing "Elim Target" and breaks into the game's cubes, which fly to it.
    "Elim Progress" (0 to 1) plays all of it: keyframe it to time it"""
    bl_idname = "fpmp.add_elimination"
    bl_label = "Add Elimination Effect"
    bl_options = {'REGISTER', 'UNDO'}

    game_particles: bpy.props.BoolProperty(
        name="Game Particles", default=True,
        description="Also replay the game's own flare, suction sprites and square lines (exported by the FP app)")

    @classmethod
    def poll(cls, context):
        rig = elimination.rig_of(context.active_object)
        if rig is None or not elimination.parts(rig):
            cls.poll_message_set("Select an imported character (its armature or one of its meshes)")
            return False
        return context.mode == 'OBJECT'

    def execute(self, context):
        rig = elimination.rig_of(context.active_object)
        notes = []
        try:
            origin = elimination.add(context, rig, game_particles=self.game_particles, report=notes.append)
        except ValueError as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        for line in notes:
            self.report({'WARNING'}, line)
        bpy.ops.object.select_all(action='DESELECT')
        origin.select_set(True)
        context.view_layer.objects.active = origin
        self.report({'INFO'}, "Elimination added: Elim Progress on %s plays it (keyframe it to time it)" % origin.name)
        return {'FINISHED'}


class FPMP_OT_UpdateElimination(bpy.types.Operator):
    """Replay the game particles and aim the dissolve after moving Elim Origin or Elim Target"""
    bl_idname = "fpmp.update_elimination"
    bl_label = "Update Particles"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return elimination.origin_of(context.active_object) is not None

    def execute(self, context):
        elimination.update(context, elimination.origin_of(context.active_object), report=lambda m: self.report({'INFO'}, m))
        return {'FINISHED'}


class FPMP_OT_RemoveElimination(bpy.types.Operator):
    """Take the elimination off its character (its empties and particles; the parts keep their look)"""
    bl_idname = "fpmp.remove_elimination"
    bl_label = "Remove Elimination"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return elimination.origin_of(context.active_object) is not None

    def execute(self, context):
        elimination.remove(elimination.origin_of(context.active_object))
        return {'FINISHED'}


class FPMP_PT_Elimination(bpy.types.Panel):
    """The character's elimination: its progress and empties"""
    bl_label = "Elimination"
    bl_idname = "FPMP_PT_elimination"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"
    bl_order = 3
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return elimination.origin_of(obj) is not None or (elimination.rig_of(obj) is not None and obj.type in ('ARMATURE', 'MESH'))

    def draw(self, context):
        col = self.layout.column(align=True)
        origin = elimination.origin_of(context.active_object)
        if origin is None:
            col.operator(FPMP_OT_AddElimination.bl_idname, icon='GHOST_ENABLED')
            return
        col.prop(origin, '["%s"]' % elimination.PROGRESS, text="Progress")
        col.separator()
        for name in elimination.CONTROLS:
            if name in origin:
                col.prop(origin, '["%s"]' % name, text=name)
        cubes = elimination.cube_emitter(origin)
        if cubes is not None:
            col.prop(cubes, "fpmp_fx_density", text="Cube Density")
        target = elimination._target(origin)
        row = col.row(align=True)
        row.label(text="Origin: %s" % origin.name)
        if target is not None:
            row.label(text="Target: %s" % target.name)
        col.separator()
        col.operator(FPMP_OT_UpdateElimination.bl_idname, icon='FILE_REFRESH')
        col.operator(FPMP_OT_RemoveElimination.bl_idname, icon='X')


classes = (FPMP_OT_AddElimination, FPMP_OT_UpdateElimination, FPMP_OT_RemoveElimination, FPMP_PT_Elimination)


def register():
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
