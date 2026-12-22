"""The Edit Grid's buttons in the Construction panel (material_porter/edit_grid.py)."""
import bpy

from . import edit_grid, hook


def pieces(context):
    return [o for o in context.selected_objects if edit_grid.shape(o)]


class FPMP_OT_AddEditGrid(bpy.types.Operator):
    """Show the game's blue edit tiles on the selected building pieces, on the side you look from (with the FP app open)"""
    bl_idname = "fpmp.add_edit_grid"
    bl_label = "Add Edit Grid"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and bool(pieces(context))

    def execute(self, context):
        try:
            for p in pieces(context):
                if edit_grid.of(p) is None:
                    edit_grid.add(p, edit_grid.seen_from_behind(context, p))
        except hook.AppError as e:
            self.report({'ERROR'}, "The FP app isn't answering: open FortnitePorting MP and load the game (%s)" % e)
            return {'CANCELLED'}
        return {'FINISHED'}


class _OnGrids:
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and any(edit_grid.of(p) for p in pieces(context))

    def execute(self, context):
        for p in pieces(context):
            if (grid := edit_grid.of(p)) is not None:
                self.change(grid)
        return {'FINISHED'}


class FPMP_OT_RemoveEditGrid(_OnGrids, bpy.types.Operator):
    """Remove the edit grid of the selected building pieces"""
    bl_idname = "fpmp.remove_edit_grid"
    bl_label = "Remove Edit Grid"

    def change(self, grid):
        mesh = grid.data
        bpy.data.objects.remove(grid)
        if not mesh.users:
            bpy.data.meshes.remove(mesh)


class FPMP_OT_FlipEditGrid(_OnGrids, bpy.types.Operator):
    """Move the edit grid to the other side of the wall"""
    bl_idname = "fpmp.flip_edit_grid"
    bl_label = "Flip Edit Grid"

    def change(self, grid):
        edit_grid.flip(grid)


def draw(layout, piece):
    if edit_grid.shape(piece) is None:
        return
    grid = edit_grid.of(piece)
    if grid is None:
        layout.operator(FPMP_OT_AddEditGrid.bl_idname, icon='MESH_GRID')
        return
    row = layout.row(align=True)
    row.label(text="Removed Tiles")
    if grid[edit_grid.KEY] == "wall":
        row.operator(FPMP_OT_FlipEditGrid.bl_idname, text="", icon='ARROW_LEFTRIGHT')
    row.operator(FPMP_OT_RemoveEditGrid.bl_idname, text="", icon='X')
    found = edit_grid.switches(grid)
    cells = layout.grid_flow(row_major=True, columns=3 if len(found) == 9 else 2, even_columns=True, even_rows=True, align=True)
    cells.use_property_split = False
    for owner, prop in found:
        on = edit_grid._get(owner, prop)
        cells.prop(owner, prop, text="", icon='X' if on else 'BLANK1', toggle=True)


CLASSES = (FPMP_OT_AddEditGrid, FPMP_OT_RemoveEditGrid, FPMP_OT_FlipEditGrid)
