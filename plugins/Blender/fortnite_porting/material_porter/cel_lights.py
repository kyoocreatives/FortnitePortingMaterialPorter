"""Cel lights: lamps that light the anime shader, which reads nothing but the sun's direction.

One node group, "MP Cel Lights", works out every lamp of the scene whose Cel Shading is on (drivers follow the lamps);
the two functions the shader takes its cinematic lamps through add its result (lit). It is rebuilt when a lamp joins or
leaves. A lamp's settings are custom properties of its data."""
import bpy

from . import world
from .ue_graph.core import CEL_FUNCTIONS, Val

GROUP = "MP Cel Lights"
LAMPS = "mp_lamps"              # on the group: the lamps it follows
LIMIT = 16
ON, ONLY, KEPT = "cel_light", "cel_only", "cel_factors"
# property: (default, minimum, slider's end, label, description)
SETTINGS = {
    "cel_force": (2.2, 0.0, 5.0, "Strength", "Brightness of what the lamp lights (1: only its tint)"),
    "cel_tint": (0.6, 0.0, 1.0, "Colour", "How much of the lamp's colour the lit parts take"),
    "cel_radius": (3.0, 0.0, 20.0, "Radius", "How far from the lamp the character is lit"),
    "cel_reach": (2.0, 0.0, 4.0, "Into Shadow", "How far the lamp pushes the shaded side back into the lit one"),
}
TYPES = {'POINT', 'SPOT', 'AREA'}
FACTORS = ("diffuse_factor", "specular_factor", "transmission_factor", "volume_factor")


# ------------------------------------------------------------------ the lamps
def enable(light, on):
    light[ON] = on
    for key, (default, low, high, _label, about) in SETTINGS.items():
        if key not in light:
            light[key] = default
        light.id_properties_ui(key).update(default=default, min=low, soft_max=high, description=about,
                                           subtype='DISTANCE' if key == "cel_radius" else 'NONE')
    if not on:
        cel_only(light, False)
    light.update_tag()


def cel_only(light, on):
    """The lamp lights nothing but the cel characters: its factors go to 0, kept aside."""
    if on and not light.get(ONLY):
        light[KEPT] = [getattr(light, f) for f in FACTORS]
        for f in FACTORS:
            setattr(light, f, 0.0)
    elif not on and KEPT in light:
        for f, v in zip(FACTORS, light[KEPT]):
            setattr(light, f, v)
        del light[KEPT]
    light[ONLY] = on


def lamps(scene):
    if not any(light.get(ON) for light in bpy.data.lights):
        return []
    found = [o for o in scene.objects if o.type == 'LIGHT' and o.data.type in TYPES and o.data.get(ON)]
    return sorted(found, key=lambda o: o.name)[:LIMIT]


# ------------------------------------------------------------------ the group
def group():
    return bpy.data.node_groups.get(GROUP) or _fill(lamps(bpy.context.scene))


def refresh(scene):
    """Rebuild the group if other lamps are cel lights now."""
    tree = bpy.data.node_groups.get(GROUP)
    if tree is None or tree.library is not None:
        return
    now = lamps(scene)
    if list(tree.get(LAMPS, ())) != [o.name for o in now]:
        _fill(now)


def _fill(found):
    tree = world._new_group(GROUP, inputs=(("Position", 'NodeSocketVector'), ("Normal", 'NodeSocketVector')),
                            outputs=(("Lit", 'NodeSocketFloat'), ("Colour", 'NodeSocketVector'), ("Reach", 'NodeSocketFloat')))
    tree[LAMPS] = [o.name for o in found]
    nodes, links = tree.nodes, tree.links
    at = [0.0, 0.0]

    def node(kind, label="", **props):
        n = nodes.new(kind)
        n.label, n.location = label, tuple(at)
        at[0] += 180.0
        for k, v in props.items():
            setattr(n, k, v)
        return n

    def put(value, sock):
        if hasattr(value, "is_output"):
            links.new(value, sock)
        else:
            sock.default_value = value

    def math(op, a, b=0.0, clamp=False):
        n = node("ShaderNodeMath", operation=op, use_clamp=clamp)
        put(a, n.inputs[0]); put(b, n.inputs[1])
        return n.outputs[0]

    def vector(op, a, b, out="Vector"):
        n = node("ShaderNodeVectorMath", operation=op)
        put(a, n.inputs[0]); put(b, n.inputs[1])
        return n.outputs[out]

    def pick(kind, a, b, t):
        n = node("ShaderNodeMix", data_type=kind)
        i = 2 if kind == 'FLOAT' else 4
        put(t, n.inputs[0]); put(a, n.inputs[i]); put(b, n.inputs[i + 1])
        return n.outputs[0 if kind == 'FLOAT' else 1]

    given = node("NodeGroupInput")
    # the lamp's colour with its temperature, at full brightness
    hues = ["c%d*(k%d*u+1-u)" % (k, k) for k in range(3)]
    tints = [("t", 'data["cel_tint"]'), ("u", "data.use_temperature")]
    for k in range(3):
        tints += [("c%d" % k, "data.color[%d]" % k), ("k%d" % k, "data.temperature_color[%d]" % k)]
    total, best, colour, reach = 0.0, 0.0, (1.0, 1.0, 1.0), 0.0
    for i, lamp in enumerate(found):
        at[0], at[1] = 200.0, -400.0 * i
        place = node("ShaderNodeCombineXYZ", lamp.name)
        tint = node("ShaderNodeCombineXYZ", "%s: colour" % lamp.name)
        look = node("ShaderNodeCombineXYZ", "%s: radius, into shadow" % lamp.name)
        for c in range(3):
            world._drive(place.inputs[c], None, lamp, "matrix_world[3][%d]" % c)
            world._drive(tint.inputs[c], None, lamp, 'data["cel_force"]',
                         "v*(1+(%s/max(%s,1e-6)-1)*t)" % (hues[c], ",".join(hues)), tints)
        world._drive(look.inputs[0], None, lamp, 'data["cel_radius"]', "v*100*(1-h)", (("h", "hide_render"),))
        world._drive(look.inputs[1], None, lamp, 'data["cel_reach"]')
        split = node("ShaderNodeSeparateXYZ")
        links.new(look.outputs[0], split.inputs[0])
        # UE's space (cm, Y mirrored), its L not normalised as in Epic's own cinematic lamps: N.L is nearly a step
        to = vector('SUBTRACT', vector('MULTIPLY', place.outputs[0], (100.0, -100.0, 100.0)), given.outputs["Position"])
        facing = math('ADD', vector('DOT_PRODUCT', given.outputs["Normal"], to, "Value"), 0.0, clamp=True)
        radius = split.outputs[0]
        near = node("ShaderNodeMapRange", interpolation_type='SMOOTHSTEP')
        links.new(math('DIVIDE', math('SUBTRACT', radius, vector('LENGTH', to, (0.0, 0.0, 0.0), "Value")),
                       math('MAXIMUM', radius, 1e-3)), near.inputs["Value"])
        on = math('MULTIPLY', facing, near.outputs[0])
        stronger = math('GREATER_THAN', on, best)
        colour = pick('VECTOR', colour, tint.outputs[0], stronger)
        reach = pick('FLOAT', reach, split.outputs[1], stronger)
        best = math('MAXIMUM', best, on)
        total = math('ADD', total, on, clamp=True)
    at[0] += 100.0
    end = node("NodeGroupOutput")
    put(total, end.inputs["Lit"]); put(colour, end.inputs["Colour"])
    put(math('MULTIPLY', total, reach) if found else 0.0, end.inputs["Reach"])
    return tree


# ------------------------------------------------------------------ the shader
def lit(tr, name, graph, inputs, output, value):
    """What one of CEL_FUNCTIONS returns, with the lamps' light: the shading the cel bands are cut from, or the last colour."""
    shading = name == CEL_FUNCTIONS[0]
    if shading and (output.get("Properties") or {}).get("OutputName") != "CINE_ShadingCurve":
        return value

    def lamp_node():
        n = tr.node("ShaderNodeGroup", "cel lights")
        n.node_tree = group()
        tr.link(tr.env.world_position(), n.inputs["Position"])
        tr.link(tr.pixel_normal(), n.inputs["Normal"])
        return n
    if shading:
        return tr.binop('ADD', value, Val(lamp_node().outputs["Reach"], 1))
    curve = next((inputs[key].get(tr) for key, x in graph.inputs.items()
                  if key in inputs and (x.get("Properties") or {}).get("InputName") == "ShadingCurve"), None)
    if curve is None:
        return value
    n = lamp_node()
    amount = tr.math('MULTIPLY', Val(n.outputs["Lit"], 1), tr.saturate(tr.comps(curve)[0]))
    return tr.binop('MULTIPLY', value, tr.lerp(tr.const((1.0, 1.0, 1.0)), Val(n.outputs["Colour"], 3), amount))


# ------------------------------------------------------------------ the panel
class FPMP_OT_CelLight(bpy.types.Operator):
    """This lamp also lights the cel shaded characters, which other lights don't reach"""
    bl_idname = "fpmp.cel_light"
    bl_label = "Cel Light"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        enable(context.light, not context.light.get(ON))
        return {'FINISHED'}


class FPMP_OT_CelOnly(bpy.types.Operator):
    """The lamp lights the cel shaded characters and nothing else"""
    bl_idname = "fpmp.cel_only"
    bl_label = "Cel Characters Only"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        cel_only(context.light, not context.light.get(ONLY))
        return {'FINISHED'}


def _checkbox(layout, op, on, text=""):
    layout.operator(op.bl_idname, text=text, icon='CHECKBOX_HLT' if on else 'CHECKBOX_DEHLT', emboss=False)


class FPMP_PT_CelLight(bpy.types.Panel):
    bl_label = "Cel Shading"
    bl_idname = "FPMP_PT_cel_light"
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "data"

    @classmethod
    def poll(cls, context):
        light = context.light
        return (light is not None and light.type in TYPES and context.engine in {'BLENDER_EEVEE', 'CYCLES'}
                and (ON in light or GROUP in bpy.data.node_groups))

    def draw_header(self, context):
        _checkbox(self.layout, FPMP_OT_CelLight, context.light.get(ON))

    def draw(self, context):
        light, layout = context.light, self.layout
        layout.use_property_split = True
        if ON not in light:
            layout.label(text="Lights the anime characters")
            return
        layout.active = bool(light[ON])
        col = layout.column(align=True)
        for key, (_default, _low, _high, label, _about) in SETTINGS.items():
            if key in light:
                col.prop(light, '["%s"]' % key, text=label)
        row = layout.row(heading="Lights")
        row.alignment = 'LEFT'
        _checkbox(row, FPMP_OT_CelOnly, light.get(ONLY), "Cel Characters Only")


CLASSES = (FPMP_OT_CelLight, FPMP_OT_CelOnly, FPMP_PT_CelLight)


@bpy.app.handlers.persistent
def _on_update(scene, _depsgraph=None):
    refresh(scene)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.app.handlers.depsgraph_update_post.append(_on_update)


def unregister():
    if _on_update in bpy.app.handlers.depsgraph_update_post:
        bpy.app.handlers.depsgraph_update_post.remove(_on_update)
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
