import bpy
import traceback
from .server import Server
from .logger import Log
from .processing.importer import Importer
from .operator.tasty_op import TASTY_PT_RigSettings
from .operator import drag_drop_op
from .operator import convert_op
from .operator import fixer as material_fixer

from .ueformat import register as ueformat_register, unregister as ueformat_unregister

from .processing.context.material_context import material_hash_cache, material_name_cache
from .processing.context.texture_context import image_cache
from .utils import loaded_versions
from .export_profile import resolve_export_profile

from bpy.app.handlers import persistent


bl_info = {
    "name": "Fortnite Porting",
    "description": "Import Server for Fortnite Porting",
    "author": "Half",
    "blender": (4, 2, 0),
    "version": (4, 3, 10),
    "category": "Import-Export",
}


def display_popup(text="Message", title="Information", icon='INFO'):
    def draw(self, context):
        self.layout.label(text=text)

    bpy.context.window_manager.popup_menu(draw, title=title, icon=icon)


def server_data_handler():
    from .material_porter import stepped     # MP
    if stepped.busy(): return 0.05     # MP: the next export waits for a map importing across ticks
    if data := server.get_data():
        try:
            Importer.Import(data, stepped=True)     # MP
        except Exception as e:
            error_message = str(e)

            Log.error(f"An unhandled error occurred:")
            traceback.print_exc()

            try:     # MP: Blender drops a timer that raises, and every later export would queue unimported
                display_popup(error_message, "An unhandled error occurred", "ERROR")
            except Exception:
                traceback.print_exc()

    return 0.01

@persistent
def scene_load_handler(filepath):
    material_hash_cache.clear()
    material_name_cache.clear()
    image_cache.clear()
    loaded_versions.clear()


def register():
    global server
    from . import errjournal     # MP: tracebacks to the local error journal (opt-in by folder)
    errjournal.install("fortnite_porting")
    profile = resolve_export_profile(bpy.app.version)
    server = Server.create()
    server.start()

    bpy.app.timers.register(server_data_handler, persistent=True)
    bpy.app.handlers.load_post.append(scene_load_handler)

    bpy.utils.register_class(TASTY_PT_RigSettings)
    drag_drop_op.register()
    ueformat_register()

    # MP: exact materials a world import left unarranged are laid out when shown
    from .material_porter import build as material_porter_build
    material_porter_build.ensure_layout_timer()
    # MP: FP imports converted to exact materials (sidebar, Fortnite Porting tab)
    convert_op.register()
    # MP: the FP Material Fixer (unlinked textures, UEFN islands' missing ones)
    material_fixer.register()
    # MP: terrain provider API for add-ons that generate terrain (bpy.app.driver_namespace["fp_terrain_api"])
    from .material_porter import terrain_provider
    terrain_provider.register()
    from .material_porter import stepped     # MP: maps import across timer ticks
    stepped.register()     # MP
    from .material_porter import scatter_camera; scatter_camera.register()     # MP: scatter cull without the active camera


def unregister():
    from .material_porter import terrain_provider
    terrain_provider.unregister()
    from .material_porter import stepped     # MP
    stepped.unregister()     # MP
    from .material_porter import scatter_camera; scatter_camera.unregister()     # MP
    server.shutdown()

    bpy.app.handlers.load_post.remove(scene_load_handler)

    bpy.utils.unregister_class(TASTY_PT_RigSettings)
    drag_drop_op.unregister()
    convert_op.unregister()
    material_fixer.unregister()
    ueformat_unregister()
