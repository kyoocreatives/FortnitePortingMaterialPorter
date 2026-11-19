"""The Builds category's operators: Place at Cursor, turn and floor, Snap to Grid, the quick swap, and Build Mode (a
modal in the 3D Viewport: the slot under the mouse shown as a ghost on the grid, a click places the picked piece)."""
import bpy
import gpu
from bpy_extras import view3d_utils
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

from . import build_grid, build_place
from .state import STATE, picked, selected, tag_redraw

BUILD = {"turn": 0, "floor": 0}      # the next piece's turn (0-3) and floor
MODE = {"on": False, "stop": False, "slot": None, "edge": False, "flip": False}
KIND = "Build"


def _items_by_path():
    return {i["path"]: i for i in (STATE["tabs"].get(KIND) or {}).get("items") or []}


def _piece(wm):
    """The Builds tab's picked piece (the grid's active tile), else None."""
    return selected(wm) if wm.fp_browse_type == KIND else None


def _undo(message):
    window = bpy.context.window or bpy.context.window_manager.windows[0]
    with bpy.context.temp_override(window=window, screen=window.screen):
        bpy.ops.ed.undo_push(message=message)


class FP_OT_build_place(bpy.types.Operator):
    """Put the picked pieces on the build grid at the 3D cursor (walls on the cell edge nearest it)"""
    bl_idname = "fp.build_place"
    bl_label = "Place at Cursor"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.window_manager.fp_browse_type == KIND and selected(context.window_manager) is not None

    def execute(self, context):
        wm = context.window_manager
        by_path = _items_by_path()
        cursor = context.scene.cursor.location
        k = round(cursor.z / build_grid.FLOOR)
        made = []
        for path in picked(wm):
            item = by_path.get(path)
            if item is None:
                continue
            if build_grid.parse(path) is None:      # the Blueprint, the Pencil: off the grid, at the cursor
                slot_world = Matrix.Translation(cursor)
            else:
                slot_world = build_place.world_of(build_grid.slot_at(cursor, k, BUILD["turn"], build_grid.on_edge(path)))
            made += build_place.put(KIND, item, [slot_world])
        if made:
            build_place._select(context.view_layer, made)
        tag_redraw()
        return {'FINISHED'}


class FP_OT_build_turn(bpy.types.Operator):
    """Turn the next piece 90°"""
    bl_idname = "fp.build_turn"
    bl_label = "Turn Piece"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        BUILD["turn"] = (BUILD["turn"] + 1) % 4
        MODE["flip"] = not MODE.get("flip", False)
        _redraw_views()
        tag_redraw()
        return {'FINISHED'}


class FP_OT_build_floor(bpy.types.Operator):
    """Move the build grid one floor up or down"""
    bl_idname = "fp.build_floor"
    bl_label = "Build Floor"
    bl_options = {'INTERNAL'}
    step: bpy.props.IntProperty(default=1, options={'SKIP_SAVE'})

    def execute(self, context):
        BUILD["floor"] += self.step
        _redraw_views()
        tag_redraw()
        return {'FINISHED'}


class FP_OT_build_snap(bpy.types.Operator):
    """Move the selected pieces onto their nearest grid slot"""
    bl_idname = "fp.build_snap"
    bl_label = "Snap to Grid"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return bool(build_place.roots(context.selected_objects or []))

    def execute(self, context):
        moved = build_place.snap(context.selected_objects)
        self.report({'INFO'}, "%d piece%s snapped" % (moved, "" if moved == 1 else "s"))
        return {'FINISHED'}


class FP_OT_build_swap(bpy.types.Operator):
    """The selected pieces in another material or level, where they are"""
    bl_idname = "fp.build_swap"
    bl_label = "Swap Pieces"
    bl_options = {'REGISTER', 'UNDO'}
    material: bpy.props.StringProperty(options={'SKIP_SAVE'})
    level: bpy.props.IntProperty(options={'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return bool(build_place.roots(context.selected_objects or []))

    def execute(self, context):
        now, waiting, missing = build_place.swap(context, KIND, _items_by_path(), self.material or None, self.level or None)
        notes = ["%d swapped" % now] + (["%d after export" % waiting] if waiting else []) + \
                (["%d not listed (open the Builds tab)" % missing] if missing else [])
        self.report({'WARNING'} if missing else {'INFO'}, ", ".join(notes))
        tag_redraw()
        return {'FINISHED'}


# ------------------------------------------------------------------ Build Mode

def _view3d(context):
    """(window, area, region) of a 3D Viewport: the one under the editor's window first."""
    windows = [context.window] + [w for w in context.window_manager.windows if w != context.window]
    for window in filter(None, windows):
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                region = next((r for r in area.regions if r.type == 'WINDOW'), None)
                if region is not None:
                    return window, area, region
    return None


def _redraw_views():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()


class FP_OT_build_mode_start(bpy.types.Operator):
    """Build in the 3D Viewport: the picked piece follows the mouse on the grid"""
    bl_idname = "fp.build_mode_start"
    bl_label = "Build Mode"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        found = _view3d(context)
        if found is None:
            self.report({'WARNING'}, "Build Mode needs a 3D Viewport")
            return {'CANCELLED'}
        window, area, region = found
        with context.temp_override(window=window, area=area, region=region):
            bpy.ops.fp.build_mode('INVOKE_DEFAULT')
        return {'FINISHED'}


class FP_OT_build_mode(bpy.types.Operator):
    """Click places the picked piece on the grid; R turns it, Page Up/Down change floor, Esc or right-click ends"""
    bl_idname = "fp.build_mode"
    bl_label = "Build Mode"
    bl_options = {'INTERNAL'}

    def invoke(self, context, event):
        if context.area is None or context.area.type != 'VIEW_3D' or MODE["on"]:
            return {'CANCELLED'}
        self.area, self.region = context.area, context.region
        MODE.update(on=True, stop=False, slot=None, flip=False)
        MODE["handle"] = bpy.types.SpaceView3D.draw_handler_add(_draw_ghost, (), 'WINDOW', 'POST_VIEW')
        context.window_manager.modal_handler_add(self)
        self._hover(context, event)
        tag_redraw()
        return {'RUNNING_MODAL'}

    def _inside(self, event):
        r = self.region
        return r.x <= event.mouse_x < r.x + r.width and r.y <= event.mouse_y < r.y + r.height

    def _hover(self, context, event):
        wm = context.window_manager
        item = _piece(wm)
        MODE["edge"] = item is not None and build_grid.on_edge(item["path"])
        MODE["slot"] = None
        rv3d = self.area.spaces.active.region_3d
        co = (event.mouse_x - self.region.x, event.mouse_y - self.region.y)
        origin = view3d_utils.region_2d_to_origin_3d(self.region, rv3d, co)
        ray = view3d_utils.region_2d_to_vector_3d(self.region, rv3d, co)
        z = BUILD["floor"] * build_grid.FLOOR
        if abs(ray.z) > 1e-6:
            t = (z - origin.z) / ray.z
            if t > 0:
                p = origin + ray * t
                MODE["slot"] = build_grid.slot_at(p, BUILD["floor"], BUILD["turn"], MODE["edge"], MODE["flip"])
        name = item.get("name") if item else "pick a piece in the Builds tab"
        self.area.header_text_set("Build: %s  ·  floor %d  ·  click place  ·  R turn  ·  Page Up/Down floor  ·  "
                                  "Esc done" % (name, BUILD["floor"]))
        self.area.tag_redraw()

    def _end(self, context):
        MODE.update(on=False, stop=False, slot=None)
        handle = MODE.pop("handle", None)
        if handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
        self.area.header_text_set(None)
        self.area.tag_redraw()
        tag_redraw()
        return {'FINISHED'}

    def modal(self, context, event):
        if MODE["stop"] or event.type == 'ESC' or (event.type == 'RIGHTMOUSE' and event.value == 'PRESS' and self._inside(event)):
            return self._end(context)
        if not self._inside(event):
            return {'PASS_THROUGH'}
        if event.type == 'MOUSEMOVE':
            self._hover(context, event)
            return {'PASS_THROUGH'}
        if event.value != 'PRESS':
            return {'PASS_THROUGH'}
        if event.type == 'LEFTMOUSE':
            self._place(context)
            return {'RUNNING_MODAL'}
        if event.type == 'R':
            BUILD["turn"] = (BUILD["turn"] + 1) % 4
            MODE["flip"] = not MODE["flip"]
        elif event.type in ('PAGE_UP', 'PAGE_DOWN') or (event.ctrl and event.type in ('WHEELUPMOUSE', 'WHEELDOWNMOUSE')):
            BUILD["floor"] += 1 if event.type in ('PAGE_UP', 'WHEELUPMOUSE') else -1
        else:
            return {'PASS_THROUGH'}
        self._hover(context, event)
        tag_redraw()
        return {'RUNNING_MODAL'}

    def _place(self, context):
        item = _piece(context.window_manager)
        if item is None or MODE["slot"] is None:
            return
        made = place_slot(item, MODE["slot"])
        if made:
            _undo("Place %s" % item.get("name"))


def place_slot(item, slot):
    """The piece in a grid slot (the modal's click); the new roots now, [] while FP exports it."""
    made = build_place.put(KIND, item, [build_place.world_of(slot)])
    if made:
        build_place._select(bpy.context.view_layer, made)
    tag_redraw()
    return made


# ------------------------------------------------------------------ the ghost

def ghost_lines(slot, edge):
    """(outline segments, fill triangles) of a slot: an edge piece's wall, else the cell's box with its pivot edge."""
    i, j, k, turn = slot
    (px, py, pz), _yaw = build_grid.place(i, j, k, turn)
    pivot = Vector((px, py, pz))
    h = build_grid.CELL / 2
    along = Vector((1, 0, 0)) if turn % 2 == 0 else Vector((0, 1, 0))
    up = Vector((0, 0, build_grid.FLOOR))
    a, b = pivot - along * h, pivot + along * h
    if edge:
        quad = [a, b, b + up, a + up]
        lines = [quad[0], quad[1], quad[1], quad[2], quad[2], quad[3], quad[3], quad[0]]
        return lines, [quad[0], quad[1], quad[2], quad[0], quad[2], quad[3]]
    x0, y0 = i * build_grid.CELL, j * build_grid.CELL
    c = [Vector((x0, y0, pz)), Vector((x0 + 2 * h, y0, pz)), Vector((x0 + 2 * h, y0 + 2 * h, pz)), Vector((x0, y0 + 2 * h, pz))]
    lines = []
    for n in range(4):
        lines += [c[n], c[(n + 1) % 4], c[n] + up, c[(n + 1) % 4] + up, c[n], c[n] + up]
    lines += [a + up * 0.5, b + up * 0.5]      # the pivot edge, half way up: where the piece faces
    return lines, [c[0], c[1], c[2], c[0], c[2], c[3]]


def grid_lines(slot, reach=4):
    i, j, k, _turn = slot
    z = k * build_grid.FLOOR
    out = []
    for n in range(-reach, reach + 2):
        x = (i + n) * build_grid.CELL
        y = (j + n) * build_grid.CELL
        out += [Vector((x, (j - reach) * build_grid.CELL, z)), Vector((x, (j + reach + 1) * build_grid.CELL, z)),
                Vector(((i - reach) * build_grid.CELL, y, z)), Vector(((i + reach + 1) * build_grid.CELL, y, z))]
    return out


def _draw_ghost():
    slot = MODE.get("slot")
    if slot is None:
        return
    region = bpy.context.region
    line = gpu.shader.from_builtin('POLYLINE_UNIFORM_COLOR')
    fill = gpu.shader.from_builtin('UNIFORM_COLOR')
    gpu.state.blend_set('ALPHA')
    gpu.state.depth_test_set('LESS_EQUAL')
    outline, tris = ghost_lines(slot, MODE["edge"])
    line.uniform_float("viewportSize", (region.width, region.height))
    line.uniform_float("lineWidth", 1.0)
    line.uniform_float("color", (1, 1, 1, 0.18))
    batch_for_shader(line, 'LINES', {"pos": grid_lines(slot)}).draw(line)
    fill.uniform_float("color", (0.25, 0.65, 1.0, 0.22))
    batch_for_shader(fill, 'TRIS', {"pos": tris}).draw(fill)
    line.uniform_float("lineWidth", 2.0)
    line.uniform_float("color", (0.35, 0.75, 1.0, 0.95))
    batch_for_shader(line, 'LINES', {"pos": outline}).draw(line)
    gpu.state.depth_test_set('NONE')
    gpu.state.blend_set('NONE')


classes = (FP_OT_build_place, FP_OT_build_turn, FP_OT_build_floor, FP_OT_build_snap, FP_OT_build_swap,
           FP_OT_build_mode_start, FP_OT_build_mode)


def _changed(self, context):
    self.fp_browse_scroll = 0.0
    tag_redraw()


def register():
    wm = bpy.types.WindowManager
    wm.fp_build_material = bpy.props.EnumProperty(
        name="Material", items=[(f, l, "%s pieces" % l) for f, _, l in build_grid.MATERIALS], update=_changed)
    wm.fp_build_level = bpy.props.EnumProperty(
        name="Level", items=[(str(n), "L%d" % n, "Level %d (the game's upgrades)" % n) for n in build_grid.LEVELS],
        update=_changed)
    for c in classes:
        bpy.utils.register_class(c)
    build_place.register()


def unregister():
    if MODE["on"]:
        MODE["stop"] = True
    handle = MODE.pop("handle", None)
    if handle is not None:
        bpy.types.SpaceView3D.draw_handler_remove(handle, 'WINDOW')
    build_place.unregister()
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
    del bpy.types.WindowManager.fp_build_material, bpy.types.WindowManager.fp_build_level
