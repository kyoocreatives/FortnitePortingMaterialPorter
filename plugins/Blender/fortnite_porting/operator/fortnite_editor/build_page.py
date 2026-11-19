"""The Assets tab's Builds category: the grid shows one material and level (as the game's build menu), the info
column holds them, the picked piece, how it goes on the grid (turn, floor, Build Mode, Place at Cursor) and the
selected pieces' material and level (a quick swap)."""
import bpy

from . import build_grid, build_ops, build_place, cosmetics_page, import_options
from .state import STATE, picked, selected
from .ui import paint
from .ui.rect import Rect

KIND = "Build"


def is_build(wm):
    return wm.fp_browse_type == KIND


def shows(wm, item):
    """The grid's filter: pieces of the picked material and level; the build tools (Blueprint, Pencil) always."""
    found = build_grid.parse(item["path"])
    return found is None or (found[0] == wm.fp_build_material and found[1] == int(wm.fp_build_level))


def header(layout, wm):
    """The material and level in the header while the info column is folded away."""
    row = layout.row(align=True)
    row.prop(wm, "fp_build_material", expand=True)
    row = layout.row(align=True)
    row.prop(wm, "fp_build_level", expand=True)


def is_tool(item):
    """The Blueprint and the Pencil: build tools, not pieces."""
    return build_grid.parse(item["path"]) is None


def card_item(item):
    """The card's facts for a piece: its material, level and where it goes (FP lists no rarity or description)."""
    found = build_grid.parse(item["path"])
    if found is None:
        return dict(item, rarity=None, description="Building tool, placed at the cursor")
    where = "cell edge" if build_grid.on_edge(item["path"]) else "in a cell"
    return dict(item, rarity=None, description="%s · L%d · %s" % (build_grid.label(found[0]), found[1], where))


def filter_key(wm):
    return (wm.fp_build_material, wm.fp_build_level) if is_build(wm) else None


def _segments(ui, r, key, options, current, pick):
    """A segmented choice: [(value, text, tip)], the current one filled."""
    t = ui.t
    paint.rect(r, t.control[:3] + (0.6,), t.r_small)
    inner = r.pad(t.gap)
    w = inner.w / len(options)
    for n, (value, text, tip) in enumerate(options):
        cell = Rect(inner.x + n * w, inner.y, w, inner.h)

        def run(context, value=value):
            pick(context, value)
        if value == current:        # the theme's selection, as list rows: a hovered segment never looks picked
            paint.rect(cell, t.selected, t.r_small - t.gap)
        id = "%s:%s" % (key, value)
        ui.button(id, cell, "", None, run, tip, style="flat")
        paint.text_in(text, cell, t.text1 if value == current or ui.hot(id) else t.text2, t.text, "center")


def _heading(ui, r, text, detail=""):
    t = ui.t
    line = r.cut_top(t.row_pitch).pad(t.gap, 0)
    if detail:
        paint.text_in(detail, line.cut_right(paint.measure(detail, t.caption) + t.gap), t.text3, t.caption, "right")
    paint.text_in(text, line, t.text2, t.text)


def _set_material(context, value):
    context.window_manager.fp_build_material = value


def _set_level(context, value):
    context.window_manager.fp_build_level = str(value)


MATERIAL_OPTIONS = [(folder, label, "%s pieces" % label) for folder, _, label in build_grid.MATERIALS]
LEVEL_OPTIONS = [(n, "L%d" % n, "Level %d (the game's upgrades)" % n) for n in build_grid.LEVELS]


def info(ui, r):
    t, wm = ui.t, bpy.context.window_manager
    item = selected(wm)
    _place_row(ui, r.cut_bottom(t.action), item)
    r.cut_bottom(t.pad)
    _heading(ui, r, "Pieces")
    _segments(ui, r.cut_top(t.row + 2 * t.gap), "build:mat", MATERIAL_OPTIONS, wm.fp_build_material, _set_material)
    r.cut_top(t.gap)
    _segments(ui, r.cut_top(t.row + 2 * t.gap), "build:lvl", LEVEL_OPTIONS, int(wm.fp_build_level), _set_level)
    r.cut_top(t.pad)
    if item is not None:
        cosmetics_page._card(ui, r.cut_top(64 * t.s + 2 * t.pad), card_item(item))
        r.cut_top(t.pad)
    _placement(ui, r, item)
    r.cut_top(t.pad)
    _selection(ui, r)


def _placement(ui, r, item):
    t = ui.t
    state = build_ops.BUILD
    edge = item is not None and build_grid.on_edge(item["path"])
    _heading(ui, r, "Grid", "5.12 m cells")
    row = r.cut_top(t.row)
    third = (row.w - 2 * t.gap) / 3

    def turn(context):
        bpy.ops.fp.build_turn()
    ui.button("build:turn", Rect(row.x, row.y, third, row.h), "%d°" % (state["turn"] * 90), "mdi_Refresh", turn,
              "Turn the next piece 90° (R in Build Mode); walls take the edge nearest the mouse" if not edge else
              "Walls face the edge nearest the mouse; R in Build Mode puts them on the other side")
    cell = Rect(row.x + third + t.gap, row.y, third * 2 + t.gap, row.h)
    paint.rect(cell, t.control[:3] + (0.6,), t.r_small)       # one stepper: down, the floor, up
    inner = cell.pad(t.gap)
    down, up = inner.cut_left(inner.h), inner.cut_right(inner.h)

    def floor(step):
        def run(context):
            bpy.ops.fp.build_floor(step=step)
        return run
    ui.button("build:floor-", down, "", "mdi_ChevronDown", floor(-1), "One floor down (Page Down)", style="flat")
    ui.button("build:floor+", up, "", "mdi_ChevronUp", floor(1), "One floor up (Page Up)", style="flat")
    paint.text_in("Floor %d" % state["floor"], cell, t.text1, t.text, "center")
    r.cut_top(t.gap)
    row = r.cut_top(t.row)
    on = build_ops.MODE["on"]

    def mode(context):
        if on:
            build_ops.MODE["stop"] = True
        else:
            bpy.ops.fp.build_mode_start()
    ui.button("build:mode", row, "Stop Build Mode" if on else "Build Mode", "mdi_Hammer" if not on else "mdi_Close",
              mode, "Place pieces in the 3D Viewport on the grid: click places, R turns, Page Up/Down change floor, "
              "Esc ends", selected=on)


def _selection(ui, r):
    t = ui.t
    context = bpy.context
    count, material, level = build_place.summary(getattr(context, "selected_objects", None) or [])
    _heading(ui, r, "Selected Pieces", "%d" % count if count else "none")
    if not count:
        return

    def swap_material(ctx, value):
        bpy.ops.fp.build_swap(material=value)

    def swap_level(ctx, value):
        bpy.ops.fp.build_swap(level=value)
    _segments(ui, r.cut_top(t.row + 2 * t.gap), "build:swapmat", MATERIAL_OPTIONS, material, swap_material)
    r.cut_top(t.gap)
    _segments(ui, r.cut_top(t.row + 2 * t.gap), "build:swaplvl", LEVEL_OPTIONS, level, swap_level)
    r.cut_top(t.gap)

    def snap(ctx):
        bpy.ops.fp.build_snap()
    ui.button("build:snap", r.cut_top(t.row), "Snap to Grid", "mdi_Grid", snap, "Move the selected pieces onto their nearest grid slot")


def _place_row(ui, r, item):
    t = ui.t
    import_options.button(ui, r.cut_right(r.h), "info:import_options", "assets")
    r.cut_right(t.gap)

    def run(context):
        bpy.ops.fp.build_place()
    busy = STATE["busy"]
    count = len(picked(bpy.context.window_manager))
    label = busy or ("Place %d at Cursor" % count if count > 1 else "Place at Cursor")
    ui.button("info:import", r, label, "mdi_Download", run,
              "Put the piece on the grid at the 3D cursor (or double-click the tile)",
              enabled=not busy and item is not None, style="accent")
