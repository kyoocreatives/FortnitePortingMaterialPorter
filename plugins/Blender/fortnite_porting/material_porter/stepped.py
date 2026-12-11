"""A map or prefab sent by the app imports across timer ticks, so Blender stays responsive (redraws, navigation).

Importer.Import gives its exports to import_run.steps(); a map's actors are one step each, every other export one
step. While it runs, a modal guard eats edits (Esc stops placing actors, then the import finishes what it placed),
the server waits, and Material Preview / Rendered views show Solid (each new material would recompile there).
Headless or synchronous callers (the editor, tests) run the same steps in one go.
"""
import ctypes
import time

import bpy

from ..logger import Log

TICK = 0.2              # seconds of import per timer tick at least; then Blender redraws (a map's view costs a redraw each)
WORK_PER_GAP = 3.0      # and at least this many times the last gap between ticks: Blender's cycle between them (redraw,
TICK_MAX = 3.0          # depsgraph, add-on handlers) grows with the scene, 0.7 s at 9500 actors, 300 ticks of it on a map
KEEP_ALIVE = 1.0        # seconds between Windows message peeks inside a long step

_job = {"steps": None, "cancel": False, "text": "", "shading": [], "t": 0.0, "last_end": None, "quiet": []}
OWN = __package__.rsplit(".", 1)[0]     # this plugin's handlers stay


def busy():
    return _job["steps"] is not None


def cancelled():
    return _job["cancel"]


def keep_alive():
    """Tells Windows the app still answers during a long step (no "Not responding", no ghost window)."""
    now = time.perf_counter()
    if bpy.app.background or now - _job["t"] < KEEP_ALIVE:
        return
    _job["t"] = now
    if hasattr(ctypes, "windll"):
        msg = ctypes.create_string_buffer(48)
        ctypes.windll.user32.PeekMessageW(msg, None, 0, 0, 0)       # PM_NOREMOVE


def show(text):
    """The import's state in the status bar."""
    if not busy() or text == _job["text"]:
        return
    _job["text"] = text
    for win in bpy.context.window_manager.windows:
        try:
            with bpy.context.temp_override(window=win):
                win.workspace.status_text_set(text + "    (Esc: stop placing actors)")
        except (AttributeError, RuntimeError, TypeError):
            pass


def _clear_status():
    for win in bpy.context.window_manager.windows:
        try:
            with bpy.context.temp_override(window=win):
                win.workspace.status_text_set(None)
        except (AttributeError, RuntimeError, TypeError):
            pass


def _solid_views():
    """Material Preview / Rendered views to Solid until the import ends (restored by _restore_views)."""
    out = []
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == 'VIEW_3D':
                space = area.spaces.active
                if space.shading.type in ('MATERIAL', 'RENDERED'):
                    out.append((space, space.shading.type))
                    space.shading.type = 'SOLID'
    return out


def _restore_views(views):
    for space, kind in views:
        try:
            space.shading.type = kind
        except ReferenceError:      # its area was closed
            pass


def _quiet_handlers():
    """Other add-ons' depsgraph handlers off until the import ends (restored by _restore_handlers): each tick's
    update ran them all, and some walk every object (InsYDIUM Nexus: 816 s of a 1253 s Cristaline import)."""
    out = []
    for handlers in (bpy.app.handlers.depsgraph_update_pre, bpy.app.handlers.depsgraph_update_post):
        for i, f in reversed(list(enumerate(handlers))):
            if not (getattr(f, "__module__", "") or "").startswith(OWN):
                out.append((handlers, i, f))
                del handlers[i]
    return out


def _restore_handlers(removed):
    for handlers, i, f in reversed(removed):
        if f not in handlers:
            handlers.insert(min(i, len(handlers)), f)


def start(steps):
    """Runs steps (a generator) on timer ticks. False when they can't run that way (headless)."""
    if bpy.app.background or busy() or not bpy.context.window_manager.windows:
        return False
    _job.update(steps=steps, cancel=False, text="", shading=_solid_views(), t=time.perf_counter(), last_end=None,
                quiet=_quiet_handlers())
    win = bpy.context.window_manager.windows[0]
    try:
        with bpy.context.temp_override(window=win, screen=win.screen):
            bpy.ops.fortnite_porting.import_guard('INVOKE_DEFAULT')
    except RuntimeError as e:
        Log.warn("import guard: %s" % e)
    bpy.app.timers.register(_tick, first_interval=0.0)
    return True


def _tick():
    steps = _job["steps"]
    if steps is None:
        return None
    now = time.perf_counter()
    gap = now - _job["last_end"] if _job["last_end"] is not None else 0.0
    end = now + min(TICK_MAX, max(TICK, WORK_PER_GAP * gap))
    try:
        while time.perf_counter() < end:
            next(steps)
    except StopIteration:
        _finish(None)
        return None
    except Exception as e:      # shown like the synchronous import's errors, never raised in a timer
        import traceback
        traceback.print_exc()
        _finish(e)
        return None
    _job["last_end"] = time.perf_counter()
    return 0.0


def _finish(error):
    _restore_views(_job["shading"])
    _restore_handlers(_job["quiet"])
    _job.update(steps=None, shading=[], text="", quiet=[])
    _clear_status()
    win = next(iter(bpy.context.window_manager.windows), None)
    if win is not None:
        with bpy.context.temp_override(window=win, screen=win.screen):
            bpy.ops.ed.undo_push(message="Import")
    if error is not None:
        Log.error("An unhandled error occurred: %s" % error)


def abort(*_args):
    """A file load (or undo) mid-import: the rest of the steps are dropped."""
    steps = _job["steps"]
    if steps is None:
        return
    _job["steps"] = None
    try:
        steps.close()
    except Exception:
        pass
    _restore_views(_job["shading"])
    _restore_handlers(_job["quiet"])
    _job.update(shading=[], text="", quiet=[])
    _clear_status()


class FORTNITE_PORTING_OT_import_guard(bpy.types.Operator):
    """Eats edits while an import runs across timer ticks; views still navigate, Esc stops placing actors"""
    bl_idname = "fortnite_porting.import_guard"
    bl_label = "Importing"
    bl_options = {'INTERNAL'}

    PASS = {'MOUSEMOVE', 'INBETWEEN_MOUSEMOVE', 'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'WHEELINMOUSE',
            'WHEELOUTMOUSE', 'TRACKPADPAN', 'TRACKPADZOOM', 'MOUSEROTATE', 'MOUSESMARTZOOM', 'TIMER', 'TIMER_REPORT',
            'WINDOW_DEACTIVATE', 'NDOF_MOTION', 'NDOF_BUTTON_FIT', 'LEFT_SHIFT', 'RIGHT_SHIFT', 'LEFT_CTRL',
            'RIGHT_CTRL', 'LEFT_ALT', 'RIGHT_ALT'}

    def invoke(self, context, event):
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        if not busy():
            return {'FINISHED'}
        if event.type == 'ESC' and event.value == 'PRESS':
            _job["cancel"] = True
            show("Stopping: finishing what is placed")
            return {'RUNNING_MODAL'}
        if event.type in self.PASS:
            return {'PASS_THROUGH'}
        return {'RUNNING_MODAL'}


@bpy.app.handlers.persistent
def _on_load_pre(*args):
    abort()


def register():
    bpy.utils.register_class(FORTNITE_PORTING_OT_import_guard)
    if _on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load_pre)


def unregister():
    abort()
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
    bpy.utils.unregister_class(FORTNITE_PORTING_OT_import_guard)
