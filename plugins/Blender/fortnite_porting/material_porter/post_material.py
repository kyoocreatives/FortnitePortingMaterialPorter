"""Post process materials (MaterialDomain PostProcess): they draw over the whole frame, so an export makes no mesh.
Each becomes a bridge preview tagged mp_domain, kept with a fake user and put on the scene's Post Materials list
when the UE bridge add-on is loaded (it renders them; Blender's renderers can't)."""
import sys

import bpy

from ..logger import Log
from . import bridge_import, hook

KEY_DOMAIN = "mp_domain"
POST_PROCESS = "PostProcess"


def _bridge():
    for name, module in list(sys.modules.items()):
        if name.split(".")[-1] == "ue_bridge" and hasattr(getattr(module, "post_materials", None), "add"):
            return module
    return None


def import_post_materials(ctx, materials):
    """The export's post process materials onto the scene's list. False when it has none (a surface material)."""
    post = [m for m in materials if m.get("MPPostProcess")]
    if not post:
        return False
    bridge = _bridge()
    for data in post:
        mat = hook._bridge_preview(ctx, data, None, None)
        if mat is None:
            continue
        mat[KEY_DOMAIN] = POST_PROCESS
        mat.use_fake_user = True
        if bridge is not None:
            try:
                bridge.post_materials.add(bpy.context.scene, mat)
            except Exception as e:     # never fails an import
                Log.warn(f"{mat.name}: not added to Post Materials ({e})")
                continue
            Log.info(f"{mat.name}: post process material, on the scene's Post Materials (UE bridge)")
        else:
            Log.info(f"{mat.name}: post process material kept in the file; the UE bridge renders it")
    bridge_import.prefetch_ue([m.get("Path") for m in post if m.get("Path")])
    return True
