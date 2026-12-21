"""Shell fur zones and the fur face selection tools (custom_fur.py, fur_select.py, operator/fur_op.py).

    python plugin_test.py tests/plugin/fur_zones_check.py [-- <out dir>]
A sphere gets two zones (Wool on top, Short Animal Fur below), checked for exclusive faces, rename, delete and the
operators, then rendered in Eevee (out dir: fur_zones.png, fur_none.png): the top's fur must reach farther out than
the bottom's. A 20k-face textured grid times every selection (each under 0.5 s)."""
import os
import sys
import time

import bpy
import numpy as np

sys.path.insert(0, sys.argv[sys.argv.index("--") + 1])
OUT = sys.argv[sys.argv.index("--") + 2] if len(sys.argv) > sys.argv.index("--") + 2 else None
import fpmp_baseline  # noqa: E402

fpmp_baseline.register()
from fpmp_baseline.material_porter import custom_fur, fur_select  # noqa: E402

FAILS, PASSES = [], [0]


def check(name, got, want=True):
    ok = got == want
    PASSES[0] += ok
    if not ok:
        FAILS.append(name)
    print("[fur_zones_check] %s %s %s" % ("PASS" if ok else "FAIL", name, "" if ok else (got, want)))


def select_faces(obj, mask):
    obj.data.polygons.foreach_set("select", mask)


for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
scene = bpy.context.scene
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.15, segments=48, ring_count=24)
sphere = bpy.context.active_object
bpy.ops.object.shade_smooth()
mat = bpy.data.materials.new("Coat")
mat.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (0.6, 0.35, 0.15, 1)
sphere.data.materials.append(mat)
me = sphere.data
n = len(me.polygons)
cz = np.empty(n * 3, np.float32)
me.polygons.foreach_get("center", cz)
top = cz.reshape(-1, 3)[:, 2] > 0.0
check("no fur: no zones, has_fur false", (custom_fur.zones(sphere), custom_fur.has_fur(sphere)), ([], False))

select_faces(sphere, top)
custom_fur.add_zone(sphere, "Wool")
select_faces(sphere, ~top)
custom_fur.add_zone(sphere, "Short")
zs = custom_fur.zones(sphere)
check("two zones", [z["name"] for z in zs], ["Wool", "Short"])
check("zone 0 keeps the old names", (zs[0]["modifier"], zs[0]["faces"]), (custom_fur.MODIFIER, custom_fur.FUR))
check("zone 1 names", (zs[1]["modifier"], zs[1]["faces"]), (custom_fur.MODIFIER + ".001", custom_fur.FUR + ".001"))
check("both modifiers", all(sphere.modifiers.get(z["modifier"]) is not None for z in zs))
check("old key: the first zone's modifier", sphere[custom_fur.OBJECT_KEY], custom_fur.MODIFIER)
m0, m1 = custom_fur._marks(me, zs[0]), custom_fur._marks(me, zs[1])
check("faces split", (int(m0.sum()), int(m1.sum()), bool((m0 & m1).any())), (int(top.sum()), int((~top).sum()), False))

# moving faces between zones: a band of the top into Short, then back
band = top & (cz.reshape(-1, 3)[:, 2] < 0.05)
select_faces(sphere, band)
custom_fur.assign(sphere, 1)
m0, m1 = custom_fur._marks(me, zs[0]), custom_fur._marks(me, zs[1])
check("assign takes faces from the other zone", (bool((m0 & band).any()), bool(m1[band].all())), (False, True))
custom_fur.unassign(sphere, 1)
check("unassign: the band in no zone", bool((custom_fur._marks(me, zs[1]) & band).any()), False)
custom_fur.assign(sphere, 0)
check("assign back", bool(custom_fur._marks(me, zs[0])[band].all()))

custom_fur.apply_preset(sphere, "Wool", 0)
custom_fur.apply_preset(sphere, "Short Animal Fur", 1)
g0 = sphere.modifiers[zs[0]["modifier"]]
g1 = sphere.modifiers[zs[1]["modifier"]]
length = lambda mod: custom_fur._get_input(mod, mod.node_group.interface.items_tree["Length"].identifier)  # noqa: E731
check("presets per zone", (round(length(g0), 3), round(length(g1), 3)), (0.02, 0.015))

# the operators: rename through the property, active zone, select, a third zone made and deleted
sphere[custom_fur.ACTIVE_KEY] = 1
sphere.fpmp_fur_zone_name = "Sleeves"
check("rename the active zone", custom_fur.zones(sphere)[1]["name"], "Sleeves")
sphere.select_set(True)
bpy.context.view_layer.objects.active = sphere
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='DESELECT')
bpy.ops.fpmp.shell_fur_zone_select()
bpy.ops.object.mode_set(mode='OBJECT')
check("select the active zone's faces", int(custom_fur._selected(me).sum()), int((~top).sum()))
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='DESELECT')
bpy.ops.object.mode_set(mode='OBJECT')
little = np.zeros(n, bool)
little[:10] = True
select_faces(sphere, little)
bpy.ops.object.mode_set(mode='EDIT')
check("new zone operator", bpy.ops.fpmp.add_shell_fur(), {'FINISHED'})
check("third zone, active", (len(custom_fur.zones(sphere)), custom_fur.active(sphere)), (3, 2))
check("delete zone operator", bpy.ops.fpmp.shell_fur_zone_remove(), {'FINISHED'})
bpy.ops.object.mode_set(mode='OBJECT')
zs = custom_fur.zones(sphere)
check("two zones again, the third's modifier gone", (len(zs), custom_fur.MODIFIER + ".002" in sphere.modifiers), (2, False))
check("its faces back in no zone", bool(custom_fur._marks(me, zs[0])[:10].any() or custom_fur._marks(me, zs[1])[:10].any()), False)
custom_fur.assign(sphere, 0 if top[0] else 1, little)
check("twin slot kept (other zones use it)", sum(1 for m in me.materials if m and custom_fur.TWIN in m), 1)


# ------------------------------------------------------------------ Eevee
def render(path):
    scene.render.engine = 'BLENDER_EEVEE'
    scene.render.resolution_x = scene.render.resolution_y = 320
    scene.render.film_transparent = True
    scene.render.filepath = path
    bpy.ops.render.render(write_still=True)
    img = bpy.data.images.load(path, check_existing=False)
    px = np.empty(img.size[0] * img.size[1] * 4, np.float32)
    img.pixels.foreach_get(px)
    w, h = img.size
    bpy.data.images.remove(img)
    return px.reshape(h, w, 4)


def reach(px):
    """Pixels covered past the bare sphere's silhouette, upper and lower half of the image."""
    a = px[..., 3] > 0.05
    h = a.shape[0] // 2
    return int(a[h:].sum()), int(a[:h].sum())      # image rows are bottom up: [h:] is the top


def one_zone(preset):
    """A copy of the sphere furred whole with one preset (the reference for a zone)."""
    ob = bpy.data.objects.new(preset, sphere.data.copy())
    scene.collection.objects.link(ob)
    for z in custom_fur.zones(sphere):
        a = ob.data.attributes.get(z["faces"])
        if a is not None:
            ob.data.attributes.remove(a)
    for k in [k for k in ob.keys() if k.startswith("mp_")]:
        del ob[k]
    custom_fur.add_zone(ob, preset, np.ones(len(ob.data.polygons), bool))
    custom_fur.apply_preset(ob, preset)
    ob.hide_render = True
    return ob


def halves(a, b):
    """Mean |a - b| (RGBA) over the image's top and bottom, the 40 rows about the zones' border left out."""
    h = a.shape[0] // 2
    d = np.abs(a - b).mean(axis=2)
    return float(d[h + 20:].mean()), float(d[:h - 20].mean())


if OUT:
    os.makedirs(OUT, exist_ok=True)
    cam = bpy.data.objects.new("Cam", bpy.data.cameras.new("Cam"))
    scene.collection.objects.link(cam)
    cam.location = (0.0, -0.75, 0.0)
    cam.rotation_euler = (1.5708, 0.0, 0.0)
    scene.camera = cam
    sun = bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", 'SUN'))
    sun.data.energy = 3.0
    sun.rotation_euler = (0.9, 0.0, 0.6)
    scene.collection.objects.link(sun)
    refs = [one_zone("Wool"), one_zone("Short Animal Fur")]
    furred = render(os.path.join(OUT, "fur_zones.png"))
    sphere.hide_render = True
    shots = {}
    for ob in refs:
        ob.hide_render = False
        shots[ob.name] = render(os.path.join(OUT, "fur_all_%s.png" % ob.name.split()[0].lower()))
        ob.hide_render = True
    sphere.hide_render = False
    for z in zs:
        sphere.modifiers[z["modifier"]].show_render = False
    bare = render(os.path.join(OUT, "fur_none.png"))
    for z in zs:
        sphere.modifiers[z["modifier"]].show_render = True
    wt, wb = halves(furred, shots["Wool"])
    st, sb = halves(furred, shots["Short Animal Fur"])
    nt_, nb = halves(furred, bare)
    print("[fur_zones_check] mean |zones - Wool|: top %.4f bottom %.4f" % (wt, wb))
    print("[fur_zones_check] mean |zones - Short|: top %.4f bottom %.4f" % (st, sb))
    print("[fur_zones_check] mean |zones - bare|: top %.4f bottom %.4f" % (nt_, nb))
    check("top is the Wool zone (nearer Wool than Short)", wt < 0.5 * st)
    check("bottom is the Short zone (nearer Short than Wool)", sb < 0.5 * wb)
    check("both zones draw fur (differ from bare)", nt_ > 0.01 and nb > 0.01)


# ------------------------------------------------------------------ selection tools on a 20k-face grid
for o in list(bpy.data.objects):
    bpy.data.objects.remove(o)
bpy.ops.mesh.primitive_grid_add(x_subdivisions=142, y_subdivisions=142, size=2.0)
grid = bpy.context.active_object
gm = grid.data
print("[fur_zones_check] grid faces", len(gm.polygons))
img = bpy.data.images.new("T_Mask", 2048, 2048, alpha=True)
img.colorspace_settings.name = "Non-Color"
w = 2048
yy, xx = np.mgrid[0:w, 0:w]
px = np.zeros((w, w, 4), np.float32)
px[..., 0] = (xx < w // 2)                       # R: left half
px[..., 1] = ((xx - w / 2) ** 2 + (yy - w / 2) ** 2 < (w / 4) ** 2)   # G: a disc in the middle
px[..., 3] = 1
img.pixels.foreach_set(px.ravel())
img.update()
gmat = bpy.data.materials.new("Skin")
nt = gmat.node_tree
tex = nt.nodes.new("ShaderNodeTexImage")
tex.image = img
# kept inside a group, as fork materials keep their textures
grp = bpy.data.node_groups.new("Textures", 'ShaderNodeTree')
inner = grp.nodes.new("ShaderNodeTexImage")
inner.image = bpy.data.images.new("T_Inner", 8, 8)
gnode = nt.nodes.new("ShaderNodeGroup")
gnode.node_tree = grp
nt.links.new(tex.outputs["Color"], nt.nodes["Principled BSDF"].inputs["Base Color"])
gm.materials.append(gmat)
other = bpy.data.materials.new("Other")
gm.materials.append(other)
gc = np.empty(len(gm.polygons) * 3, np.float32)
gm.polygons.foreach_get("center", gc)
gc = gc.reshape(-1, 3)
mi = (gc[:, 1] > 0.8).astype(np.int32)                # a strip in slot 1
gm.polygons.foreach_set("material_index", mi)
# bones: a vertex group "head" over x > 0.5, "hat" (its child bone) over x > 0.8
vg_head, vg_hat = grid.vertex_groups.new(name="head"), grid.vertex_groups.new(name="hat")
vco = np.empty(len(gm.vertices) * 3, np.float32)
gm.vertices.foreach_get("co", vco)
vco = vco.reshape(-1, 3)
vg_head.add([int(i) for i in np.nonzero((vco[:, 0] > 0.5) & (vco[:, 0] <= 0.8))[0]], 1.0, 'REPLACE')
vg_hat.add([int(i) for i in np.nonzero(vco[:, 0] > 0.8)[0]], 1.0, 'REPLACE')
arm = bpy.data.objects.new("Arm", bpy.data.armatures.new("Arm"))
scene.collection.objects.link(arm)
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode='EDIT')
head = arm.data.edit_bones.new("head")
head.tail = (0, 0, 1)
hat = arm.data.edit_bones.new("hat")
hat.head, hat.tail, hat.parent = (0, 0, 1), (0, 0, 2), head
bpy.ops.object.mode_set(mode='OBJECT')
grid.modifiers.new("Armature", 'ARMATURE').object = arm
bpy.context.view_layer.objects.active = grid
grid.select_set(True)
check("images found through groups", sorted(i.name for i, _ in fur_select.slot_images(grid)), ["T_Inner", "T_Mask"])

bpy.ops.object.mode_set(mode='EDIT')
s = scene.fpmp_fur_select
s.live = False
times = {}


def run(name, **values):
    for k, v in values.items():
        setattr(s, k, v)
    t0 = time.perf_counter()
    bpy.ops.fpmp.fur_select()
    times[name] = time.perf_counter() - t0
    return int(fur_select.current(grid).sum())


nf = len(gm.polygons)
x = gc[:, 0]
in_strip = gc[:, 1] > 0.8
want_left = int(((x < 0) & ~in_strip).sum())
got = run("texture R (first read, 2048 px)", source='TEXTURE', image="T_Mask", channel='R', low=0.5, high=1.0, mode='SET')
check("texture R: the left half, slot 0 only (within a column)", abs(got - want_left) <= 142, True)
got = run("texture R (cached)")
disc = run("texture G, subtract", channel='G', mode='SUBTRACT')
check("subtract the disc", got - disc > 1000)
run("colour", source='COLOUR', colour=(1.0, 0.0, 0.0), tolerance=0.2, mode='SET')
check("colour red = R only outside the disc", fur_select.current(grid).sum() == disc)
got = run("slot", source='SLOT', slot='1', mode='SET')
check("slot 1", got, int(in_strip.sum()))
got = run("bone head (+ child hat)", source='BONE', group="head", children=True, threshold=0.5)
check("bone and its child: x > 0.5", abs(got - int((x > 0.5).sum())) <= 142)
got_only = run("bone head only", children=False)
check("without children: less", got_only < got)
for name, op in (("grow", lambda: bpy.ops.fpmp.fur_select_grow(action='GROW')),
                 ("shrink", lambda: bpy.ops.fpmp.fur_select_grow(action='SHRINK')),
                 ("smooth", lambda: bpy.ops.fpmp.fur_select_grow(action='SMOOTH')),
                 ("uv island", lambda: bpy.ops.fpmp.fur_select_linked(by='UV')),
                 ("connected", lambda: bpy.ops.fpmp.fur_select_linked(by='PART'))):
    t0 = time.perf_counter()
    op()
    times[name] = time.perf_counter() - t0
check("connected: the whole grid", int(fur_select.current(grid).sum()), nf)
# live: Add mode keeps the selection made before the live edits
bpy.ops.mesh.select_all(action='DESELECT')
s.source, s.mode, s.live = 'SLOT', 'SET', True
s.slot = '1'
s.mode = 'ADD'
t0 = time.perf_counter()
s.source = 'TEXTURE'
s.image, s.channel, s.low, s.high = "T_Mask", 'R', 0.5, 1.0
times["live update"] = (time.perf_counter() - t0) / 4
check("live Add: slot 1 kept under the texture edits", int(fur_select.current(grid).sum()) >= int(in_strip.sum()) + want_left - 142)
s.live = False
bpy.ops.object.mode_set(mode='OBJECT')
for k, v in times.items():
    print("[fur_zones_check] time %-32s %6.1f ms" % (k, v * 1000))
check("every selection under 0.5 s", max(times.values()) < 0.5)

print("[fur_zones_check] %d passed, %d failed" % (PASSES[0], len(FAILS)))
if FAILS:
    sys.exit(1)
