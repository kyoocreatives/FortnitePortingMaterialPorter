"""The 3D View sidebar's Time of Day panel (registered by the plugin's convert_op when this private
module is packed in)."""
import bpy


class FPMP_PT_TimeOfDay(bpy.types.Panel):
    """A time of day's controls (once one is imported): its sun, sky and clouds follow the hour."""
    bl_label = "Time of Day"
    bl_idname = "FPMP_PT_time_of_day"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"

    @classmethod
    def poll(cls, context):
        return context.scene is not None and "mp_tod_hour" in context.scene

    def draw(self, context):
        col = self.layout.column(align=True)
        col.prop(context.scene, '["mp_tod_hour"]', text="Hour")
        col.prop(context.scene, '["mp_tod_sun_turn"]', text="Sun Turn")
        col.prop(context.scene, '["mp_tod_exposure"]', text="Sky Exposure")
        if "mp_tod_fog" in context.scene:
            col.prop(context.scene, '["mp_tod_fog"]', text="Fog")


def register():
    bpy.utils.register_class(FPMP_PT_TimeOfDay)
    from ..operator.fortnite_editor import quick_search, tool_tabs
    quick_search.MORE_ICONS["TimeOfDay"] = 'LIGHT_SUN'
    row = (FPMP_PT_TimeOfDay.bl_idname, {tool_tabs.REST})
    if row not in tool_tabs.PANELS:
        tool_tabs.PANELS.append(row)


def unregister():
    bpy.utils.unregister_class(FPMP_PT_TimeOfDay)
