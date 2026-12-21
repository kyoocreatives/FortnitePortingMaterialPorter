"""Showing and hiding shell fur zones (custom_fur.zone_visible / set_zone_visible, the panel's eye button).

    python plugin_test.py tests/plugin/fur_visible_check.py
Two zones on a sphere. Without the UE bridge, hiding turns the zone's modifier off. While the bridge renders (it keeps
fur modifiers off in Blender and lists them in ue_bridge_light_off), hiding takes the zone off that list too, so UE
drops it, and showing puts it back without turning Blender's copy on."""
import sys

import bpy
import numpy as np

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
import fpmp_baseline  # noqa: E402

fpmp_baseline.register()
from fpmp_baseline.material_porter import custom_fur  # noqa: E402

FAILS = []


def check(name, got, want=True):
    ok = got == want
    if not ok:
        FAILS.append(name)
    print("[fur_visible_check] %s %s %s" % ("PASS" if ok else "FAIL", name, "" if ok else (got, want)))


for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.15)
ob = bpy.context.active_object
me = ob.data
cz = np.empty(len(me.polygons) * 3, np.float32)
me.polygons.foreach_get("center", cz)
top = cz.reshape(-1, 3)[:, 2] > 0
me.polygons.foreach_set("select", top)
custom_fur.add_zone(ob, "Top")
me.polygons.foreach_set("select", ~top)
custom_fur.add_zone(ob, "Bottom")
zs = custom_fur.zones(ob)
check("two zones", len(zs), 2)
m0 = ob.modifiers[zs[0]["modifier"]]

# Blender drawing the fur (no bridge)
check("shown at first", custom_fur.zone_visible(ob, zs[0]))
custom_fur.set_zone_visible(ob, zs[0], False)
check("hidden: modifier off", (m0.show_viewport, m0.show_render), (False, False))
check("hidden: reported hidden", custom_fur.zone_visible(ob, zs[0]), False)
check("other zone untouched", ob.modifiers[zs[1]["modifier"]].show_viewport)
custom_fur.set_zone_visible(ob, zs[0], True)
check("shown again: modifier on", (m0.show_viewport, m0.show_render), (True, True))

# the UE bridge rendering: it turned the fur off in Blender and listed it
class _Fake(bpy.types.RenderEngine):
    bl_idname = "UE_BRIDGE"
    bl_label = "Unreal (test)"


bpy.utils.register_class(_Fake)
bpy.context.scene.render.engine = "UE_BRIDGE"
for z in zs:
    ob.modifiers[z["modifier"]].show_viewport = False
ob[custom_fur.BRIDGE_OFF] = [z["modifier"] for z in zs]
check("bridge: shown in UE", custom_fur.zone_visible(ob, zs[0]))
custom_fur.set_zone_visible(ob, zs[0], False)
check("bridge hide: off the bridge's list", zs[0]["modifier"] in ob[custom_fur.BRIDGE_OFF], False)
check("bridge hide: other zone still listed", zs[1]["modifier"] in ob[custom_fur.BRIDGE_OFF])
check("bridge hide: reported hidden", custom_fur.zone_visible(ob, zs[0]), False)
custom_fur.set_zone_visible(ob, zs[0], True)
check("bridge show: back on the list", zs[0]["modifier"] in ob[custom_fur.BRIDGE_OFF])
check("bridge show: Blender's copy stays off", m0.show_viewport, False)
check("bridge show: reported shown", custom_fur.zone_visible(ob, zs[0]))

# the panel's operator
bpy.context.view_layer.objects.active = ob
bpy.ops.fpmp.shell_fur_zone_visible(index=1)
check("operator toggles zone 2", custom_fur.zone_visible(ob, zs[1]), False)

print("[fur_visible_check] %s" % ("FAILED: " + ", ".join(FAILS) if FAILS else "ALL PASS"))
sys.exit(1 if FAILS else 0)
