"""Player builds under construction: the planks of a wall, floor, stair or roof fly in one after another.

The game does it in the material (Builder_2, on the meshes' own materials): custom primitive data 0 is the piece's
plank count, 1 the plank being placed, 2 the same from 0 to 1, and World Position Offset moves each plank. Here one
object property, BUILD (0 to 100 %), adds to 1 and 2 (env.primitive_data), so it can be keyframed."""
import math

import bpy

BUILD = "mp_build"
MASTER = "Builder_2"
PHASE, NORMALIZED = 1, 2                # custom primitive data indices
# what an object without the data shows: every plank placed (the instances leave a phase halfway, 16.93 for wood)
FINISHED = {"BuildAnimPhase": 1000.0}


def is_build(master):
    return str(master or "").rsplit("/", 1)[-1].split(".")[0] == MASTER


def prepare(entry):
    entry["builds"] = True
    entry["scalars"] = dict(entry.get("scalars") or {}, **FINISHED)


def plank_count(mesh):
    """The planks are numbered from 1 in UV1's U."""
    layer = mesh.uv_layers.get("UV1")
    if layer is None or not len(mesh.loops):
        return 0
    import numpy as np
    uv = np.empty(len(mesh.loops) * 2, np.float32)
    layer.uv.foreach_get("vector", uv)
    return max(0, math.ceil(float(uv[::2].max()) - 1e-4))


def tag(obj):
    """Give a piece its plank count and a Construction of 100 %. One that carries the game's own data keeps it."""
    if obj is None or obj.type != 'MESH' or "mp_cpd" in obj:
        return
    count = plank_count(obj.data)
    if not count:
        return
    obj["mp_cpd"], obj["mp_cpd_n"] = 1.0, 3.0
    obj["mp_cpd0"], obj["mp_cpd1"], obj["mp_cpd2"] = float(count), 0.0, 0.0
    obj[BUILD] = 100.0
    obj.id_properties_ui(BUILD).update(min=0.0, max=100.0, subtype='PERCENTAGE', precision=1, default=100.0,
                                       description="How much of the piece is built: its planks fly in one after another")


class FPMP_PT_Construction(bpy.types.Panel):
    """The active building piece's construction, from no plank placed to all of them"""
    bl_label = "Construction"
    bl_idname = "FPMP_PT_construction"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"
    bl_order = 4

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and BUILD in context.active_object

    def draw(self, context):
        self.layout.use_property_split = True
        self.layout.prop(context.active_object, '["%s"]' % BUILD, text="Built", slider=True)
        from . import build_preview
        build_preview.draw(self.layout, context.active_object)


def register():
    from . import build_preview
    for cls in build_preview.CLASSES + (FPMP_PT_Construction,):
        bpy.utils.register_class(cls)


def unregister():
    from . import build_preview
    for cls in (FPMP_PT_Construction,) + build_preview.CLASSES:
        bpy.utils.unregister_class(cls)
