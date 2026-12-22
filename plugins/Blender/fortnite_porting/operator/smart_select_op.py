"""Smart Select (Shift Alt L in Edit Mode, and the Shell Fur panel): the part under the mouse, by colour and folds
(material_porter/smart_select.py). Move to preview, wheel for a larger or smaller part, click to keep it."""
import bmesh
import bpy
import numpy as np

from ..material_porter import fur_select, smart_select

HELP = "Click: add  |  Ctrl Click: take away  |  Wheel: larger or smaller  |  Shift Wheel: zoom  |  Enter, Right Click: done  |  Esc: cancel"


class FPMP_OT_SmartSelect(bpy.types.Operator):
    """Select the part under the mouse, by its colour and folds: wheel for a larger or smaller part, click to add it"""
    bl_idname = "fpmp.smart_select"
    bl_label = "Smart Select"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and obj.mode == 'EDIT' \
            and context.area is not None and context.area.type == 'VIEW_3D'

    def invoke(self, context, event):
        self.obj = obj = context.active_object
        if not len(bmesh.from_edit_mesh(obj.data).faces):
            return {'CANCELLED'}
        context.window.cursor_set('WAIT')
        try:
            if fur_select.bridge_pending(obj)[0]:       # a Bridge import's textures, for the colours
                errors = fur_select.load_bridge(obj)[1]
                if errors:
                    self.report({'WARNING'}, "By folds only: %s" % errors[0])
            self.start = self.kept = fur_select.current(obj)
            self._build(context)
        finally:
            context.window.cursor_set('DEFAULT')
        ts = context.tool_settings
        self.modes = tuple(ts.mesh_select_mode)
        ts.mesh_select_mode = (False, False, True)      # picking wants faces
        self.active = bmesh.from_edit_mesh(obj.data).faces.active
        self.active = self.active.index if self.active is not None else -1
        self.face, self.shown, self.clicked = None, None, False
        self._hover(context, event)
        context.window.cursor_modal_set('CROSSHAIR')
        context.workspace.status_text_set(HELP)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _build(self, context):
        s = context.scene.fpmp_fur_select
        self.weights = (s.smart_colour, s.smart_folds)
        self.tree, self.mesh = smart_select.tree(self.obj, *self.weights)
        self.hidden = np.fromiter((f.hide for f in bmesh.from_edit_mesh(self.obj.data).faces), bool, self.mesh.np)

    # ------------------------------------------------------------------ the face under the mouse
    @staticmethod
    def _view(context, event):
        """The 3D view's main region when the mouse is over it, not over its sidebar, header or another editor."""
        x, y = event.mouse_x, event.mouse_y
        main = None
        for r in context.area.regions:
            if r.width > 1 and r.x <= x < r.x + r.width and r.y <= y < r.y + r.height:
                if r.type != 'WINDOW':
                    return None
                main = r
        return main

    def _pick(self, context, region, event):
        """Blender's own pick: it knows the view, the hidden faces and the deformed cage. It changes the selection,
        which _show writes again."""
        layer = context.view_layer
        bm = bmesh.from_edit_mesh(self.obj.data)
        bm.faces.active = None
        with context.temp_override(region=region):
            bpy.ops.view3d.select('EXEC_DEFAULT', location=(event.mouse_x - region.x, event.mouse_y - region.y))
        self.shown = None
        if layer.objects.active != self.obj:            # another mesh being edited too
            layer.objects.active = self.obj
            return None
        f = bmesh.from_edit_mesh(self.obj.data).faces.active
        return f.index if f is not None else None

    def _hover(self, context, event):
        region = self._view(context, event)
        self.face = self._pick(context, region, event) if region is not None else None
        self._show(context, event)

    # ------------------------------------------------------------------ the selection
    def _part(self, context):
        mask = np.zeros(self.mesh.np, bool)
        if self.face is None:
            return mask
        s = context.scene.fpmp_fur_select
        faces = [self.face]
        if s.smart_mirror:
            other = self.tree.mirrored(self.face)
            if other is not None:
                faces.append(other)
        for f in faces:
            mask[self.tree.faces(self.tree.region(f, s.smart_size))] = True
        return mask & ~self.hidden

    def _show(self, context, event):
        out = fur_select.combine(self.kept, self._part(context), 'SUBTRACT' if event.ctrl else 'ADD')
        if self.shown is None or not np.array_equal(out, self.shown):
            fur_select.write(self.obj, out, self.mesh)
            self.shown = out

    def _finish(self, context, mask):
        if self.obj.mode == 'EDIT':
            fur_select.write(self.obj, mask, self.mesh)
            bm = bmesh.from_edit_mesh(self.obj.data)
            bm.faces.ensure_lookup_table()
            pick = self.active if self.face is None else self.face
            bm.faces.active = bm.faces[pick] if 0 <= pick < len(bm.faces) else None
        self._restore(context)

    def _restore(self, context):
        context.tool_settings.mesh_select_mode = self.modes
        context.window.cursor_modal_restore()
        context.workspace.status_text_set(None)

    def cancel(self, context):
        self._finish(context, self.start)

    def modal(self, context, event):
        if context.active_object != self.obj or self.obj.mode != 'EDIT' or context.area is None:
            self._restore(context)
            return {'CANCELLED'}
        if event.type == 'ESC' and event.value == 'PRESS':
            self.cancel(context)
            return {'CANCELLED'}
        if event.type in {'RET', 'NUMPAD_ENTER', 'RIGHTMOUSE'} and event.value == 'PRESS':
            # nothing clicked: Enter takes the part shown
            take = event.type != 'RIGHTMOUSE' and not self.clicked and self.shown is not None
            self._finish(context, self.shown if take else self.kept)
            return {'FINISHED'}
        s = context.scene.fpmp_fur_select
        if self._view(context, event) is None:          # the sidebar's settings can be edited meanwhile
            if self.face is not None:
                self.face = None
                self._show(context, event)
            return {'PASS_THROUGH'}
        if self.weights != (s.smart_colour, s.smart_folds):
            self._build(context)
        if event.type == 'MOUSEMOVE':
            self._hover(context, event)
        elif event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE'}:
            if event.shift:
                with context.temp_override(region=self._view(context, event)):
                    bpy.ops.view3d.zoom('EXEC_DEFAULT', delta=1 if event.type == 'WHEELUPMOUSE' else -1)
            elif self.face is not None:
                s.smart_size = self.tree.step(self.face, s.smart_size, event.type == 'WHEELUPMOUSE')
                self._show(context, event)
        elif event.type in {'LEFT_CTRL', 'RIGHT_CTRL'}:
            self._show(context, event)
        elif event.type == 'LEFTMOUSE':
            if event.value == 'PRESS' and self.face is not None:
                self._show(context, event)
                self.kept, self.clicked = self.shown, True
        elif event.type in {'MIDDLEMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM'} \
                or event.type.startswith(('NUMPAD_', 'NDOF_', 'TIMER')):
            return {'PASS_THROUGH'}                     # the view: orbit, pan, numpad views
        return {'RUNNING_MODAL'}


_keys = []


def register():
    bpy.utils.register_class(FPMP_OT_SmartSelect)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc is not None:          # none in background
        km = kc.keymaps.new(name="Mesh", space_type='EMPTY')
        _keys.append((km, km.keymap_items.new(FPMP_OT_SmartSelect.bl_idname, 'L', 'PRESS', shift=True, alt=True)))


def unregister():
    for km, kmi in _keys:
        km.keymap_items.remove(kmi)
    _keys.clear()
    bpy.utils.unregister_class(FPMP_OT_SmartSelect)
