"""Shell fur Density is world-based (custom_fur.py METRIC_UV): one value, the same strands per area on UV islands of
different texel density, and an older fur (Density per UV unit) converted on Update.

    python plugin_test.py tests/plugin/fur_world_check.py
A plane in two halves, each its own UV island, the right one packed 2.5 times smaller in UV (a beanie next to a
body): strand cells per cm2 (Density^2 * strand-coordinate area / mesh area) must match within 2% over the halves."""
import sys

import bpy
import numpy as np

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
import fpmp_baseline  # noqa: E402

fpmp_baseline.register()
from fpmp_baseline.material_porter import custom_fur  # noqa: E402

FAILS = []


def check(name, ok, info=""):
    if not ok:
        FAILS.append(name)
    print("[fur_world_check] %s %s %s" % ("PASS" if ok else "FAIL", name, info))


for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_grid_add(x_subdivisions=20, y_subdivisions=10, size=1.0)
obj = bpy.context.active_object
me = obj.data
mat = bpy.data.materials.new("Coat")
me.materials.append(mat)
n = len(me.polygons)
cx = np.empty(n * 3, np.float32)
me.polygons.foreach_get("center", cx)
right = cx.reshape(-1, 3)[:, 0] > 0
uv = me.uv_layers.active
co = np.empty(len(me.loops) * 2, np.float32)
uv.uv.foreach_get("vector", co)
co = co.reshape(-1, 2)
loop_right = np.repeat(right, 4)
co[loop_right] = co[loop_right] * 0.4 + 0.55          # its own island, 2.5x denser in UV
uv.uv.foreach_set("vector", co.ravel())
obj.scale = (2.0, 2.0, 2.0)
bpy.context.view_layer.update()
me.polygons.foreach_set("select", np.ones(n, bool))
custom_fur.add_zone(obj, "Coat")
custom_fur.apply_preset(obj, "Wool", 0)
mod = obj.modifiers[custom_fur.MODIFIER]
dens = lambda: custom_fur._get_input(mod, mod.node_group.interface.items_tree["Density"].identifier)  # noqa: E731
check("twins read the metric UV", custom_fur._group_uv(mod) == custom_fur.METRIC_UV, custom_fur._group_uv(mod))
check("active UV kept", me.uv_layers.active.name == uv.name, me.uv_layers.active.name)
check("Density = per metre times scale", abs(dens() - custom_fur.PRESETS["Wool"]["Density"] * 2.0) < 1e-3, dens())


def per_cm2(uv_name, density):
    area, flat, *_ = custom_fur._uv_areas(me, me.uv_layers[uv_name])
    s = obj.matrix_world.to_scale().x
    return [float(density ** 2 * flat[m].sum() / (area[m].sum() * s * s) / 1e4) for m in (~right, right)]


before = per_cm2(uv.name, 1000.0)
after = per_cm2(custom_fur.METRIC_UV, dens())
want = custom_fur.PRESETS["Wool"]["Density"] ** 2 / 1e4
print("[fur_world_check] strands/cm2 left, right: UV %.1f %.1f, metric %.1f %.1f (want %.1f)" % (*before, *after, want))
check("same strands/cm2 on both islands", abs(after[0] / after[1] - 1) < 0.02)
check("strands/cm2 = preset per metre squared", abs(after[0] / want - 1) < 0.02)

# an older fur: Density per UV unit, twins on the plain UV map, no world flag
del mod.node_group[custom_fur.WORLD]
for m in me.materials:
    if m is not None and custom_fur.TWIN in m:
        m["mp_fur_uv"] = uv.name
from fpmp_baseline.processing.utils import set_geo_nodes_param  # noqa: E402
set_geo_nodes_param(mod, "Density", 1000.0)
check("older fur is outdated", custom_fur.outdated(obj))
mean = custom_fur._uv_metres(me, uv.name, np.ones(n, bool))
custom_fur.upgrade_all()
mod = obj.modifiers[custom_fur.MODIFIER]
check("Update: flagged, metric UV", bool(mod.node_group.get(custom_fur.WORLD)) and custom_fur._group_uv(mod) == custom_fur.METRIC_UV)
check("Update: Density per UV unit / mean UV size", abs(dens() - 1000.0 / mean) < 0.5, (dens(), 1000.0 / mean))
check("not outdated after Update", not custom_fur.outdated(obj))

bpy.context.view_layer.update()
ev = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
check("layers built", len(ev.polygons) > n, len(ev.polygons))
print("[fur_world_check] %s" % ("FAILED: " + ", ".join(FAILS) if FAILS else "all passed"))
sys.exit(1 if FAILS else 0)
