"""The Shell Fur panel: fur zones (material_porter/custom_fur.py) and their face selection tools (fur_select.py)."""
import time

import bpy

from ..material_porter import custom_fur, fur_select, smart_select
from . import smart_select_op


def _edit_toggle(context, fn):
    """Run fn() in Object Mode (an edit-mode selection flushed to the mesh, face attributes written) and come back."""
    obj = context.active_object
    was_edit = obj.mode == 'EDIT'
    if was_edit:
        bpy.ops.object.mode_set(mode='OBJECT')
    try:
        return fn(obj)
    finally:
        if was_edit:
            bpy.ops.object.mode_set(mode='EDIT')


def _mesh(context):
    obj = context.active_object
    return obj is not None and obj.type == 'MESH'


def _edit(context):
    return _mesh(context) and context.active_object.mode == 'EDIT'


def _furred(context):
    return _mesh(context) and custom_fur.has_fur(context.active_object)


class _ZoneOp:
    bl_options = {'REGISTER', 'UNDO'}

    def run(self, context, fn):
        try:
            msg = _edit_toggle(context, fn)
        except ValueError as e:
            self.report({'WARNING'}, str(e))
            return {'CANCELLED'}
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class FPMP_OT_AddShellFur(_ZoneOp, bpy.types.Operator):
    """A new fur zone on the selected faces (taken from any other zone), with its own inputs"""
    bl_idname = "fpmp.add_shell_fur"
    bl_label = "New Fur Zone from Selected Faces"

    @classmethod
    def poll(cls, context):
        return _mesh(context)

    def execute(self, context):
        return self.run(context, custom_fur.add_zone)


class FPMP_OT_ShellFurAssign(_ZoneOp, bpy.types.Operator):
    """The selected faces into the active zone (out of the other zones)"""
    bl_idname = "fpmp.shell_fur_assign"
    bl_label = "Assign"

    @classmethod
    def poll(cls, context):
        return _edit(context) and custom_fur.has_fur(context.active_object)

    def execute(self, context):
        return self.run(context, custom_fur.assign)


class FPMP_OT_ShellFurUnassign(_ZoneOp, bpy.types.Operator):
    """The selected faces out of the active zone"""
    bl_idname = "fpmp.shell_fur_unassign"
    bl_label = "Remove"

    @classmethod
    def poll(cls, context):
        return _edit(context) and custom_fur.has_fur(context.active_object)

    def execute(self, context):
        return self.run(context, custom_fur.unassign)


class FPMP_OT_ShellFurZoneRemove(_ZoneOp, bpy.types.Operator):
    """Delete the active zone: its modifier, inputs and face marks"""
    bl_idname = "fpmp.shell_fur_zone_remove"
    bl_label = "Delete Fur Zone"

    @classmethod
    def poll(cls, context):
        return _furred(context)

    def execute(self, context):
        return self.run(context, custom_fur.remove_zone)


class FPMP_OT_ShellFurZoneActive(bpy.types.Operator):
    """Edit this zone"""
    bl_idname = "fpmp.shell_fur_zone_active"
    bl_label = "Fur Zone"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    index: bpy.props.IntProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        context.active_object[custom_fur.ACTIVE_KEY] = self.index
        return {'FINISHED'}


class FPMP_OT_ShellFurZoneVisible(bpy.types.Operator):
    """Show or hide this zone (Blender and UE)"""
    bl_idname = "fpmp.shell_fur_zone_visible"
    bl_label = "Show Fur Zone"
    bl_options = {'REGISTER', 'UNDO', 'INTERNAL'}

    index: bpy.props.IntProperty(options={'SKIP_SAVE'})

    def execute(self, context):
        obj = context.active_object
        zs = custom_fur.zones(obj)
        if not 0 <= self.index < len(zs):
            return {'CANCELLED'}
        z = zs[self.index]
        custom_fur.set_zone_visible(obj, z, not custom_fur.zone_visible(obj, z))
        return {'FINISHED'}


class FPMP_OT_ShellFurZoneSelect(bpy.types.Operator):
    """Select (or deselect) the active zone's faces"""
    bl_idname = "fpmp.shell_fur_zone_select"
    bl_label = "Select Fur Zone"
    bl_options = {'REGISTER', 'UNDO'}

    deselect: bpy.props.BoolProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _edit(context) and custom_fur.has_fur(context.active_object)

    def execute(self, context):
        obj = context.active_object
        m = fur_select.Mesh(obj)
        zs = custom_fur.zones(obj)
        marks = custom_fur._marks(obj.data, zs[custom_fur.active(obj, zs)])
        fur_select.write(obj, fur_select.combine(fur_select.current(obj), marks, 'SUBTRACT' if self.deselect else 'ADD'), m)
        return {'FINISHED'}


class FPMP_OT_RemoveShellFur(bpy.types.Operator):
    """The active mesh's custom shell fur removed, every zone"""
    bl_idname = "fpmp.remove_shell_fur"
    bl_label = "Remove All Shell Fur"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _mesh(context) and context.active_object.mode == 'OBJECT'

    def execute(self, context):
        self.report({'INFO'}, custom_fur.remove_fur(context.active_object))
        return {'FINISHED'}


def _fur_presets(self, context):
    return [(name, name, "") for name in custom_fur.PRESETS]


class FPMP_OT_ShellFurPreset(bpy.types.Operator):
    """Set all the active zone's shell fur inputs for a kind of fur"""
    bl_idname = "fpmp.shell_fur_preset"
    bl_label = "Shell Fur Preset"
    bl_options = {'REGISTER', 'UNDO'}

    preset: bpy.props.EnumProperty(items=_fur_presets)

    @classmethod
    def poll(cls, context):
        return _furred(context)

    def execute(self, context):
        self.report({'INFO'}, custom_fur.apply_preset(context.active_object, self.preset))
        return {'FINISHED'}


class FPMP_OT_UpdateShellFur(bpy.types.Operator):
    """Rebuild shell fur made by an older version, so it gets the newer inputs (values kept)"""
    bl_idname = "fpmp.update_shell_fur"
    bl_label = "Update Shell Fur"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        done = custom_fur.upgrade_all()
        self.report({'INFO'}, "Updated %d furs" % len(done))
        return {'FINISHED'}


class FPMP_MT_ShellFurPresets(bpy.types.Menu):
    bl_label = "Preset"
    bl_idname = "FPMP_MT_shell_fur_presets"

    def draw(self, context):
        for name in custom_fur.PRESETS:
            self.layout.operator(FPMP_OT_ShellFurPreset.bl_idname, text=name).preset = name


# ------------------------------------------------------------------ selection tools
_items = {}      # enum items kept alive (Blender reads the strings after the callback returns)
_images_cache = {}   # tuple of slot material names -> [(image, slots)]


def _object_images(obj):
    key = tuple(s.material.name_full if s.material else "" for s in obj.material_slots)
    hit = _images_cache.get(obj.name_full)
    if hit is None or hit[0] != key:
        hit = (key, fur_select.slot_images(obj))
        _images_cache[obj.name_full] = hit
    return hit[1]


def _label(img):
    """A game texture fetched for a Bridge preview: its short name and parameter (the file's name is its whole path)."""
    param = img.get("mp_fur_param")
    if not param:
        return img.name
    return "%s  (%s)" % (str(img.get("mp_path") or img.name).split("/")[-1].split(".")[0], param)


def _image_items(self, context):
    obj = context.active_object
    imgs = _object_images(obj) if obj is not None and obj.type == 'MESH' else []
    items = [(img.name, _label(img), "%d x %d" % tuple(img.size), 'IMAGE_DATA', i) for i, (img, _) in enumerate(imgs)] \
        or [("", "(none)", "", 'NONE', 0)]
    _items["image"] = items
    return items


def _slot_items(self, context):
    obj = context.active_object
    slots = obj.material_slots if obj is not None else ()
    items = [(str(i), "%d %s" % (i, s.material.name if s.material else "(empty)"), "", 'MATERIAL', i)
             for i, s in enumerate(slots) if not (s.material and custom_fur.TWIN in s.material)] \
        or [("0", "(none)", "", 'NONE', 0)]
    _items["slot"] = items
    return items


_live = {}       # object -> (selection before the live edits, selection written last)


def _select(context, settings, live=False):
    """Apply the settings' selection to the active object's edit mesh; returns (faces selected, seconds)."""
    t0 = time.perf_counter()
    obj = context.active_object
    s = settings
    m = fur_select.Mesh(obj, set(fur_select.bone_groups(obj, s.group, s.children)) if s.source == 'BONE' else None)
    if s.source == 'TEXTURE':
        mask = fur_select.by_texture(obj, s.image, s.channel, min(s.low, s.high), max(s.low, s.high), m)
    elif s.source == 'COLOUR':
        mask = fur_select.by_colour(obj, s.image, s.colour, s.tolerance, m)
    elif s.source == 'SLOT':
        mask = fur_select.by_slot(obj, int(s.slot or 0), m)
    else:
        mask = fur_select.by_bone(obj, s.group, s.children, s.threshold, m)
    cur = fur_select.current(obj)
    base = cur
    if live:
        hit = _live.get(obj.name_full)
        if hit is not None and len(hit[1]) == len(cur) and (hit[1] == cur).all():
            base = hit[0]      # still the selection the live edit wrote: combine with the one before it
    out = fur_select.combine(base, mask, s.mode)
    fur_select.write(obj, out, m)
    if live:
        _live[obj.name_full] = (base, out)
    else:
        _live.pop(obj.name_full, None)
    return int(out.sum()), time.perf_counter() - t0


def _on_new(self, context):
    """Another mode or kind of selection: a new live edit, over the selection as it is now."""
    if context.active_object is not None:
        _live.pop(context.active_object.name_full, None)
    _on_change(self, context)


def _on_change(self, context):
    if self.live and _edit(context):
        try:
            _select(context, self, live=True)
        except RuntimeError as e:
            print("[FNPORTING] fur select: %s" % e)


class FurSelectSettings(bpy.types.PropertyGroup):
    mode: bpy.props.EnumProperty(name="Mode", items=(
        ('SET', "Set", "Replace the selection", 'SELECT_SET', 0),
        ('ADD', "Add", "Add to the selection", 'SELECT_EXTEND', 1),
        ('SUBTRACT', "Subtract", "Take from the selection", 'SELECT_SUBTRACT', 2)), update=_on_new)
    source: bpy.props.EnumProperty(name="By", items=(
        ('TEXTURE', "Texture", "Faces where a texture channel is in a range (masks, FX, specular masks)"),
        ('COLOUR', "Colour", "Faces whose texture colour is near a colour"),
        ('SLOT', "Slot", "Faces of a material slot"),
        ('BONE', "Bone", "Faces weighted to a bone (vertex group), its child bones too")), update=_on_new)
    image: bpy.props.EnumProperty(name="Image", items=_image_items, update=_on_change,
                                  description="An image texture of the mesh's materials")
    channel: bpy.props.EnumProperty(name="Channel", items=(
        ('R', "R", ""), ('G', "G", ""), ('B', "B", ""), ('A', "A", ""), ('L', "L", "Luminance")), update=_on_change)
    low: bpy.props.FloatProperty(name="Min", default=0.5, min=0.0, max=1.0, update=_on_change)
    high: bpy.props.FloatProperty(name="Max", default=1.0, min=0.0, max=1.0, update=_on_change)
    colour: bpy.props.FloatVectorProperty(name="Colour", subtype='COLOR', size=3, min=0.0, max=1.0,
                                          default=(1.0, 1.0, 1.0), update=_on_change)
    tolerance: bpy.props.FloatProperty(name="Tolerance", default=0.15, min=0.0, max=1.0, update=_on_change)
    slot: bpy.props.EnumProperty(name="Slot", items=_slot_items, update=_on_change)
    group: bpy.props.StringProperty(name="Bone", description="Vertex group (a bone's weights)", update=_on_change)
    children: bpy.props.BoolProperty(name="Children", default=True, update=_on_change,
                                     description="The bone's child bones too (the head: hat, hair)")
    threshold: bpy.props.FloatProperty(name="Weight", default=0.5, min=0.0, max=1.0, update=_on_change,
                                       description="Least mean weight of a face's vertices")
    smart_size: bpy.props.FloatProperty(name="Size", default=smart_select.SIZE, min=0.0001, max=5.0, soft_max=1.0,
                                        precision=3, description="Larger or smaller parts (the wheel, while picking)")
    smart_colour: bpy.props.FloatProperty(name="Colour", default=1.0, min=0.0, max=5.0, soft_max=3.0,
                                          description="How much a change of colour separates parts")
    smart_folds: bpy.props.FloatProperty(name="Folds", default=1.0, min=0.0, max=5.0, soft_max=3.0,
                                         description="How much a fold in the surface separates parts")
    smart_mirror: bpy.props.BoolProperty(name="Mirror X", default=False,
                                         description="The part on the other side too (both cuffs)")
    live: bpy.props.BoolProperty(name="Live", default=True, description="Update the selection while editing these")


class FPMP_OT_FurSelect(bpy.types.Operator):
    """Select faces by the settings above (Set, Add or Subtract)"""
    bl_idname = "fpmp.fur_select"
    bl_label = "Select"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _edit(context)

    def execute(self, context):
        _images_cache.pop(context.active_object.name_full, None)
        n, t = _select(context, context.scene.fpmp_fur_select)
        self.report({'INFO'}, "%d faces (%.0f ms)" % (n, t * 1000))
        return {'FINISHED'}


class FPMP_OT_FurLoadTextures(bpy.types.Operator):
    """Fetch the game textures of this mesh's Bridge previews from the app, to select by"""
    bl_idname = "fpmp.fur_load_textures"
    bl_label = "Load Game Textures"

    @classmethod
    def poll(cls, context):
        return _edit(context)

    def execute(self, context):
        obj = context.active_object
        t0 = time.perf_counter()
        n, errors = fur_select.load_bridge(obj)
        _images_cache.pop(obj.name_full, None)
        if errors and not n:
            self.report({'WARNING'}, errors[0])
            return {'CANCELLED'}
        self.report({'INFO'}, "%d textures (%.1f s)" % (n, time.perf_counter() - t0))
        return {'FINISHED'}


class FPMP_OT_FurPickColour(bpy.types.Operator):
    """Take the colour from the active face's texture samples"""
    bl_idname = "fpmp.fur_pick_colour"
    bl_label = "From Active Face"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _edit(context)

    def execute(self, context):
        import bmesh
        obj = context.active_object
        s = context.scene.fpmp_fur_select
        f = bmesh.from_edit_mesh(obj.data).faces.active
        c = fur_select.face_colour(obj, s.image, f.index) if f is not None else None
        if c is None:
            self.report({'WARNING'}, "No active face on the image")
            return {'CANCELLED'}
        s.colour = c
        return {'FINISHED'}


class FPMP_OT_FurSelectLinked(bpy.types.Operator):
    """Grow the selection to whole UV islands or connected parts"""
    bl_idname = "fpmp.fur_select_linked"
    bl_label = "Select Linked"
    bl_options = {'REGISTER', 'UNDO'}

    by: bpy.props.EnumProperty(items=(('UV', "UV Island", ""), ('PART', "Connected", "")), options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _edit(context)

    def execute(self, context):
        bpy.ops.mesh.select_linked(delimit={'UV'} if self.by == 'UV' else set())
        return {'FINISHED'}


class FPMP_OT_FurSelectGrow(bpy.types.Operator):
    """Grow or shrink the selection by a ring of faces; Smooth closes small holes and drops ragged edges"""
    bl_idname = "fpmp.fur_select_grow"
    bl_label = "Grow Selection"
    bl_options = {'REGISTER', 'UNDO'}

    action: bpy.props.EnumProperty(items=(('GROW', "Grow", ""), ('SHRINK', "Shrink", ""), ('SMOOTH', "Smooth", "")),
                                   options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return _edit(context)

    def execute(self, context):
        more = lambda: bpy.ops.mesh.select_more(use_face_step=False)    # noqa: E731
        less = lambda: bpy.ops.mesh.select_less(use_face_step=False)    # noqa: E731
        steps = {'GROW': (more,), 'SHRINK': (less,), 'SMOOTH': (more, less, less, more)}[self.action]
        for step in steps:
            step()
        return {'FINISHED'}


# ------------------------------------------------------------------ panels
def _zone_name_get(self):
    zs = custom_fur.zones(self)
    return zs[custom_fur.active(self, zs)]["name"] if zs else ""


def _zone_name_set(self, value):
    custom_fur.rename_zone(self, custom_fur.active(self), value)


class FPMP_PT_ShellFur(bpy.types.Panel):
    bl_label = "Shell Fur"
    bl_idname = "FPMP_PT_shell_fur"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"
    bl_order = 3

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and (obj.mode == 'EDIT' or custom_fur.has_fur(obj))

    def draw(self, context):
        obj = context.active_object
        layout = self.layout
        edit = obj.mode == 'EDIT'
        zs = custom_fur.zones(obj)
        if not zs:
            layout.operator(FPMP_OT_AddShellFur.bl_idname, text="Add Shell Fur to Selected Faces", icon='ADD')
            return
        if custom_fur.outdated(obj):
            layout.operator(FPMP_OT_UpdateShellFur.bl_idname, icon='FILE_REFRESH')
        a = custom_fur.active(obj, zs)
        row = layout.row()
        col = row.box().column(align=True)
        for i, z in enumerate(zs):
            r = col.row(align=True)
            r.operator(FPMP_OT_ShellFurZoneActive.bl_idname, text=z["name"], icon='STRANDS',
                       emboss=i == a, depress=i == a).index = i
            shown = custom_fur.zone_visible(obj, z)
            r.operator(FPMP_OT_ShellFurZoneVisible.bl_idname, text="", emboss=False,
                       icon='HIDE_OFF' if shown else 'HIDE_ON').index = i
        side = row.column(align=True)
        if edit:        # a zone is made from an edit-mode selection: hidden, not greyed, in Object Mode
            side.operator(FPMP_OT_AddShellFur.bl_idname, text="", icon='ADD')
        side.operator(FPMP_OT_ShellFurZoneRemove.bl_idname, text="", icon='REMOVE')
        layout.prop(obj, "fpmp_fur_zone_name", text="")
        if edit:
            r = layout.row(align=True)
            r.operator(FPMP_OT_ShellFurAssign.bl_idname)
            r.operator(FPMP_OT_ShellFurUnassign.bl_idname)
            r = layout.row(align=True)
            r.operator(FPMP_OT_ShellFurZoneSelect.bl_idname, text="Select")
            r.operator(FPMP_OT_ShellFurZoneSelect.bl_idname, text="Deselect").deselect = True
        layout.menu(FPMP_MT_ShellFurPresets.bl_idname, icon='PRESET')
        custom_fur.draw_inputs(layout, obj, a)
        if not edit:        # Remove needs Object Mode: hidden, not greyed
            layout.operator(FPMP_OT_RemoveShellFur.bl_idname, icon='X')


class FPMP_PT_ShellFurSelect(bpy.types.Panel):
    bl_label = "Select Faces"
    bl_idname = "FPMP_PT_shell_fur_select"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"
    bl_parent_id = "FPMP_PT_shell_fur"

    @classmethod
    def poll(cls, context):
        return _edit(context)

    def draw(self, context):
        obj = context.active_object
        s = context.scene.fpmp_fur_select
        layout = self.layout
        layout.row(align=True).prop(s, "mode", expand=True, icon_only=True)
        col = layout.column(align=True)
        col.operator("fpmp.smart_select", icon='EYEDROPPER')
        r = col.row(align=True)
        r.prop(s, "smart_size")
        r.prop(s, "smart_mirror", text="", icon='MOD_MIRROR')
        r = col.row(align=True)
        r.prop(s, "smart_colour")
        r.prop(s, "smart_folds")
        layout.row(align=True).prop(s, "source", expand=True)
        col = layout.column(align=True)
        if s.source in ('TEXTURE', 'COLOUR'):
            todo, errors = fur_select.bridge_pending(obj)
            if todo or errors:      # a Bridge import's previews: their game textures come from the app
                col.operator(FPMP_OT_FurLoadTextures.bl_idname, icon='IMPORT')
                for e in errors[:2]:
                    col.label(text=e, icon='ERROR')
            if not _object_images(obj):
                if not (todo or errors):
                    col.label(text="No image textures", icon='INFO')
                return
            col.prop(s, "image", text="")
            if s.source == 'TEXTURE':
                col.row(align=True).prop(s, "channel", expand=True)
                r = col.row(align=True)
                r.prop(s, "low")
                r.prop(s, "high")
            else:
                r = col.row(align=True)
                r.prop(s, "colour", text="")
                r.operator(FPMP_OT_FurPickColour.bl_idname, text="", icon='EYEDROPPER')
                col.prop(s, "tolerance", slider=True)
        elif s.source == 'SLOT':
            col.prop(s, "slot", text="")
        else:
            col.prop_search(s, "group", obj, "vertex_groups", text="")
            r = col.row(align=True)
            r.prop(s, "children", toggle=True)
            r.prop(s, "threshold", slider=True)
        r = layout.row(align=True)
        r.operator(FPMP_OT_FurSelect.bl_idname, icon='RESTRICT_SELECT_OFF')
        r.prop(s, "live", toggle=True, icon='PLAY' if s.live else 'PAUSE', text="")
        r = layout.row(align=True)
        r.operator(FPMP_OT_FurSelectLinked.bl_idname, text="UV Island").by = 'UV'
        r.operator(FPMP_OT_FurSelectLinked.bl_idname, text="Connected").by = 'PART'
        r = layout.row(align=True)
        for action, text in (('GROW', "Grow"), ('SHRINK', "Shrink"), ('SMOOTH', "Smooth")):
            r.operator(FPMP_OT_FurSelectGrow.bl_idname, text=text).action = action
        layout.label(text="%d faces selected" % obj.data.total_face_sel)


classes = (FPMP_OT_AddShellFur, FPMP_OT_ShellFurAssign, FPMP_OT_ShellFurUnassign, FPMP_OT_ShellFurZoneRemove,
           FPMP_OT_ShellFurZoneActive, FPMP_OT_ShellFurZoneVisible, FPMP_OT_ShellFurZoneSelect, FPMP_OT_RemoveShellFur, FPMP_OT_ShellFurPreset,
           FPMP_OT_UpdateShellFur, FPMP_MT_ShellFurPresets, FurSelectSettings, FPMP_OT_FurSelect,
           FPMP_OT_FurLoadTextures, FPMP_OT_FurPickColour, FPMP_OT_FurSelectLinked, FPMP_OT_FurSelectGrow,
           FPMP_PT_ShellFur, FPMP_PT_ShellFurSelect)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    smart_select_op.register()
    bpy.types.Scene.fpmp_fur_select = bpy.props.PointerProperty(type=FurSelectSettings)
    bpy.types.Object.fpmp_fur_zone_name = bpy.props.StringProperty(
        name="Zone Name", description="The active fur zone's name", get=_zone_name_get, set=_zone_name_set)


def unregister():
    smart_select_op.unregister()
    del bpy.types.Object.fpmp_fur_zone_name
    del bpy.types.Scene.fpmp_fur_select
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
