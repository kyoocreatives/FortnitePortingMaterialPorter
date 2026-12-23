"""Shell fur on any faces, by hand (the Shell Fur panel).

Faces selected in Edit Mode are marked with a face attribute (FUR). A Geometry Nodes modifier
copies them Shells times, pushes each copy out along the normal by its share of Length (and down
by Gravity, more at the tip) and gives it the fur twin of its face's material: the same material
cut into strands (MP Fur Strands) and darker at the root. The strands read everything from
modifier attributes, so the modifier inputs are the only controls.

Modifier inputs (the UE bridge reads them by name). n is the layer height, 0 at the root, 1 at the tip;
a cell is one strand's Voronoi cell (scale 1) in the strand coordinate p = surface coordinate * Density.
    Shells            int, 1..64          layers above the surface (the lowest is drawn whole: dark roots in gaps)
    Length            metres, 0..1        how far the last layer sits from the surface
    Gravity           of Length, -1..1    tips pushed down (object -Z) by Gravity * Length * n^2
    Density           1..5000             strands across one metre (object unit): the coordinate is METRIC_UV, the
                                          UV map rescaled per UV island to the island's size on the mesh
    Thickness         of a cell, 0..1     strand radius = Thickness / 2 cells at the root, a fifth of that at the tip
    Length Variation  0..1                a strand with random value r (its cell's red) ends at n = 1 - r * Length Variation
    Root Shadow       0..1                mixed toward black diffuse by Root Shadow * (1 - n)
    Smoothness        0..1                Roughness = 1 - 0.7 s, Sheen Weight = 0.5 s; normal = normalize(N +
                                          (1 - s) (0.35 comb + 0.8 (cell colour - 0.5))): rough fur leans its
                                          normal toward the flow (comb) and a random direction per strand
    Subsurface        0..1                Subsurface Weight; radius 1, 1, 1 (neutral), scale = Length
    Tip Lightness     -1..1               base colour mixed toward white (> 0) or black (< 0) by |Tip Lightness| * n
    Flow Strength     of Length, 0..2     noise flow lean, Length * n^2 * 2 * Flow Strength along the surface
    Flow Scale        0.01..200           the flow noise's scale (object or rest position)
    Clumping          0..1                strands pulled toward their clump's centre by min(Clumping * n, 0.9);
                                          a strand is drawn only inside its own clump, so clumps part at the tips
    Clump Size        strands, 1..100     how many strands across a clump
    Curl              0..1                each clump winds as one lock: offset A (cos(a + w n) - cos a,
                                          sin(a + w n) - sin a), A = 0.3 Curl Clump Size cells,
                                          w = 2 pi (0.75 + 2 Curl), a = 2 pi * the clump's random value (red)
    Softness          0..1                light diffused under the strands, energy and colour kept: Subsurface Weight
                                          max(Subsurface, s), scale Length (1 + 3 s) + 0.01 s m; Root Shadow times
                                          1 - 0.4 s; the normal's lean times 1 - 0.5 s; Sheen Weight + 0.15 s tinted
                                          toward the base colour by s, Sheen Roughness 0.5 + 0.5 s
    Fluffiness        0..1                loose downy strands, whole ones (no see-through edge, it would be noise in UE): each
                                          wanders by 0.5 f n^2 cells and tapers by 0.8 - 0.4 f; its end by a Length
                                          Variation raised toward 0.7; Clumping times 1 - 0.2 f, and strands whose green is
                                          under 0.3 f n show outside their clump; Root Shadow times 1 - 0.4 f; Sheen + 0.4 f
Zones: an object can have several furs, each with its own faces, modifier and inputs (a wool collar and short
sleeves). Zone k (from 0) marks its faces with FUR + suffix and runs MODIFIER + suffix, suffix "" for k = 0 and
".001", ".002".. after; a face is in one zone at most. obj[ZONES_KEY] lists them (JSON, for the UE bridge too); a fur
made before zones has no list and is zone 0. Each zone's modifier furs only its own faces (the faces of the zones
before it are already layers, carrying twin materials, so it never furs those again).
The shader reads the inputs in ATTRS (packed three to a vector attribute, see PACKED) and LAYER, COMB from
point attributes on the layers; the exact graph is strands_group() and _dress().
"""
import json

import bpy

from . import shells as game_shells

FUR = "mp_fur"                      # face attribute marking fur faces (zone 0; zone k: FUR + suffix)
MODIFIER = "Custom Shell Fur"       # zone 0's modifier (zone k: MODIFIER + suffix)
OBJECT_KEY = "mp_custom_fur"        # before zones: MODIFIER, so the bridge finds it (still written: zone 0's modifier)
ZONES_KEY = "mp_custom_fur_zones"   # JSON [{"name", "modifier", "faces"}], one per zone, in modifier order
ACTIVE_KEY = "mp_custom_fur_active"  # the zone the panel edits (index)
GROUP = "MP Custom Fur "            # + object name + suffix: a zone's node group
STRANDS = "MP Fur Strands"          # shader group that cuts a layer into strands
TWIN = "mp_fur_twin_of"             # on a fur twin material: the material it twins
TWIN_REV = 3                        # fur twin revision (2: smoothness, subsurface, tip lightness; 3: softness)
LAYER = "mp_shell_layer_n"          # layer height, 0 at the root, 1 at the tip
COMB = "mp_fur_comb"                # the flow's unit direction along the surface (object space)
# Inputs the shader reads, three to a vector point attribute (EEVEE allows a material few attributes):
# attribute name -> its x, y, z. FLOOR is 1 on the lowest layer, drawn whole so gaps show dark roots.
FLOOR = "floor"
PACKED = {"mp_fur_shape": ("Density", "Thickness", "Length Variation"),
          "mp_fur_clumps": ("Clumping", "Clump Size", "Curl"),
          "mp_fur_look": ("Root Shadow", "Smoothness", "Subsurface"),
          "mp_fur_tone": ("Tip Lightness", "Length", FLOOR),
          "mp_fur_soft": ("Softness", "Fluffiness")}
ATTRS = {name: (attr, axis) for attr, names in PACKED.items() for axis, name in enumerate(names)}
# sidebar labels that fit its width (the socket names stay: existing furs' modifiers use them)
LABELS = {"Length Variation": "Variation"}
STRANDS_REV = 6                    # MP Fur Strands revision (2: clumping, 3: curl and shading, 4: softness, 5: fluffiness, 6: without see-through edges); an older one is rebuilt
ROOT = "mp_fur_root"                # surface point of a layer's vertex (meshes without UVs)
METRIC_UV = "mp_fur_uv_m"           # the strands' UV map: the active one, each island scaled to object units
WORLD = "mp_fur_world"              # on a zone's group: Density is per metre (METRIC_UV); without it, per UV unit

INPUTS = (  # name, kind, default, min, max, description
    ("Shells", 'NodeSocketInt', 16, 1, 64, "How many layers above the surface"),
    ("Length", 'NodeSocketFloat', 0.02, 0.0, 1.0, "How long the fur is (metres)"),
    ("Gravity", 'NodeSocketFloat', 0.0, -1.0, 1.0, "How much the tips droop (of the length)"),
    ("Density", 'NodeSocketFloat', 1500.0, 1.0, 5000.0, "Strands across one metre"),
    ("Thickness", 'NodeSocketFloat', 0.6, 0.0, 1.0, "How thick a strand is at the root (of its cell)"),
    ("Length Variation", 'NodeSocketFloat', 0.3, 0.0, 1.0, "How much shorter some strands are"),
    ("Root Shadow", 'NodeSocketFloat', 0.5, 0.0, 1.0, "How much darker the fur is at the root"),
    ("Smoothness", 'NodeSocketFloat', 0.5, 0.0, 1.0, "How soft and silky the fur reads: glossier, strands blend into the surface"),
    ("Subsurface", 'NodeSocketFloat', 0.3, 0.0, 1.0, "How much light scatters through the fur"),
    ("Tip Lightness", 'NodeSocketFloat', 0.1, -1.0, 1.0, "Lighter (above 0) or darker (below 0) toward the tips"),
    ("Flow Strength", 'NodeSocketFloat', 0.3, 0.0, 2.0, "How much a noise flow leans the fur (of its length), most at the tips"),
    ("Flow Scale", 'NodeSocketFloat', 5.0, 0.01, 200.0, "The flow noise's size: higher, smaller swirls"),
    ("Clumping", 'NodeSocketFloat', 0.3, 0.0, 1.0, "How much strands gather into clumps toward their tips"),
    ("Clump Size", 'NodeSocketFloat', 8.0, 1.0, 100.0, "How many strands across a clump"),
    ("Curl", 'NodeSocketFloat', 0.0, 0.0, 1.0, "How much strands twist and kink along their length (wool, cotton)"),
    ("Softness", 'NodeSocketFloat', 0.0, 0.0, 1.0, "How soft and velvety the fur reads: light diffuses under the strands (soft shadows), lighter roots, smoother strands"),
    ("Fluffiness", 'NodeSocketFloat', 0.0, 0.0, 1.0, "How loose and downy the fur is: strands wander, end at uneven heights and catch more light"),
)

# Shell Fur > Preset: input values. Density is strands per metre (apply_preset times the object's scale). Tuned on a 0.3 m sphere and a 2 m plane.
_PRESET_KEYS = ("Shells", "Length", "Gravity", "Density", "Thickness", "Length Variation", "Root Shadow", "Smoothness",
                "Subsurface", "Tip Lightness", "Flow Strength", "Flow Scale", "Clumping", "Clump Size", "Curl", "Softness",
                "Fluffiness")
PRESETS = {name: dict(zip(_PRESET_KEYS, values)) for name, values in (
    ("Wool", (32, 0.02, 0.0, 800, 1.5, 0.35, 0.35, 0.8, 0.0, 0.1, 2.0, 5000.0, 0.8, 6.0, 0.2, 0.5, 0.25)),
    ("Curl Wool", (32, 0.007, 0.0, 925, 1.0, 1.0, 0.2, 0.0, 0.0, 0.05, 0.05, 8.0, 0.2, 5.0, 0.5, 0.5, 0.2)),
    ("Cotton", (24, 0.03, 0.0, 500, 0.95, 0.6, 0.45, 0.0, 0.5, 0.25, 0.05, 8.0, 0.4, 5.0, 0.35, 0.6, 0.4)),
    ("Short Animal Fur", (24, 0.015, 0.1, 600, 0.6, 0.3, 0.6, 0.6, 0.2, 0.1, 0.6, 3.0, 0.4, 5.0, 0.0, 0.3, 0.15)),
    ("Long Animal Fur", (48, 0.08, 0.3, 300, 0.7, 0.4, 0.7, 0.7, 0.25, 0.2, 0.8, 2.0, 0.75, 8.0, 0.05, 0.3, 0.2)),
    ("Plush", (32, 0.012, 0.0, 800, 0.85, 0.1, 0.35, 0.8, 0.35, 0.1, 0.1, 3.0, 0.15, 6.0, 0.0, 0.8, 0.4)),
    ("Moss / Grass Carpet", (24, 0.03, 0.0, 250, 0.8, 0.7, 0.75, 0.25, 0.3, 0.4, 0.3, 10.0, 0.6, 4.0, 0.2, 0.2, 0.0)),
)}


def _log(message):
    print("[FNPORTING] [Material Porter] " + message)


# ------------------------------------------------------------------ the strands (shader)
STRAND_OUTPUTS = ("Alpha", "Shade", "Normal", "Roughness", "Sheen", "Subsurface", "Scale", "Tip", "Sheen Roughness", "Softness")


def strands_group():
    """MP Fur Strands: Vector (surface coordinate), Normal (the material's) -> Alpha (strand or not),
    Shade (root darkening), Normal (combed), Roughness, Sheen, Subsurface (weight), Scale (subsurface
    scale, metres) and Tip (signed lightness, -1..1).
    One Voronoi cell per strand; strands in a clump (a larger cell) lean toward its centre at the tip."""
    t = bpy.data.node_groups.get(STRANDS)
    if t is not None and t.get("mp_rev", 1) >= STRANDS_REV:
        return t
    if t is None:
        t = bpy.data.node_groups.new(STRANDS, 'ShaderNodeTree')
    else:
        # rebuilt in place, interface kept, so materials using it keep it and their links
        t.nodes.clear()
    t["mp_rev"] = STRANDS_REV
    have = {(it.name, it.in_out) for it in t.interface.items_tree if it.item_type == 'SOCKET'}
    for name, side in (("Vector", 'INPUT'), ("Normal", 'INPUT')) + tuple((nm, 'OUTPUT') for nm in STRAND_OUTPUTS):
        if (name, side) not in have:
            kind = 'NodeSocketVector' if name in ("Vector", "Normal") else 'NodeSocketFloat'
            t.interface.new_socket(name, in_out=side, socket_type=kind)
    N, L = t.nodes, t.links
    gi = N.new("NodeGroupInput"); gi.location = (-1300, 0)
    go = N.new("NodeGroupOutput"); go.location = (900, 0)

    split = {}

    def attr(name, y):
        """An input's value: a packed attribute's component, or LAYER itself."""
        if name == LAYER:
            a = N.new("ShaderNodeAttribute"); a.attribute_type = 'GEOMETRY'; a.attribute_name = name
            a.location = (-1500, y)
            return a.outputs["Fac"]
        packed, axis = ATTRS[name]
        if packed not in split:
            a = N.new("ShaderNodeAttribute"); a.attribute_type = 'GEOMETRY'; a.attribute_name = packed
            a.location = (-1700, -300 * len(split))
            s = N.new("ShaderNodeSeparateXYZ"); s.location = (-1500, -300 * len(split))
            L.new(a.outputs["Vector"], s.inputs[0])
            split[packed] = s
        return split[packed].outputs[axis]

    def math(op, a, b, x, y, clamp=False):
        m = N.new("ShaderNodeMath"); m.operation = op; m.use_clamp = clamp; m.location = (x, y)
        for k, v in enumerate((a, b)):
            if isinstance(v, (int, float)):
                m.inputs[k].default_value = v
            else:
                L.new(v, m.inputs[k])
        return m.outputs[0]

    def vmath(op, a, b, x, y, scale=None):
        m = N.new("ShaderNodeVectorMath"); m.operation = op; m.location = (x, y)
        L.new(a, m.inputs[0])
        if b is not None:
            L.new(b, m.inputs[1])
        if scale is not None:
            L.new(scale, m.inputs["Scale"])
        return m.outputs[0]
    n = attr(LAYER, -200)
    density, thickness = attr("Density", -350), attr("Thickness", -500)
    vary, shadow = attr("Length Variation", -650), attr("Root Shadow", -800)
    clump, clump_size = attr("Clumping", -950), attr("Clump Size", -1100)
    curl, smooth = attr("Curl", -1250), attr("Smoothness", -1400)
    sss, length, tip = attr("Subsurface", -1550), attr("Length", -1700), attr("Tip Lightness", -1850)
    soft, fluff = attr("Softness", -2150), attr("Fluffiness", -2300)
    # coordinate in strand units
    p0 = vmath('SCALE', gi.outputs["Vector"], None, -1150, 200, scale=density)
    # Fluffiness: a strand wanders off its own way toward the tip, by (sin(0.9 y + 1.3 z + 2 sin(0.37 x)),
    # sin(1.1 x - 0.8 z + 2 sin(0.31 y)), 0) * 0.5 Fluffiness n^2 cells
    at = N.new("ShaderNodeSeparateXYZ"); at.location = (-1900, 900)
    L.new(p0, at.inputs[0])
    x, y, z = at.outputs

    def swing(a, fa, b, fb, c, fc, h):
        inner = math('MULTIPLY', math('SINE', math('MULTIPLY', c, fc, -1750, h), 0, -1600, h), 2.0, -1450, h)
        lean = math('ADD', math('MULTIPLY', a, fa, -1750, h + 150), math('MULTIPLY', b, fb, -1750, h + 300), -1600, h + 150)
        return math('SINE', math('ADD', lean, inner, -1300, h), 0, -1150, h)
    way = N.new("ShaderNodeCombineXYZ"); way.location = (-1000, 900)
    L.new(swing(y, 0.9, z, 1.3, x, 0.37, 900), way.inputs[0]); L.new(swing(x, 1.1, z, -0.8, y, 0.31, 1400), way.inputs[1])
    p0 = vmath('ADD', p0, vmath('SCALE', way.outputs[0], None, -850, 900, scale=math(
        'MULTIPLY', math('MULTIPLY', fluff, 0.5, -1000, 1100), math('MULTIPLY', n, n, -1000, 1250), -850, 1100)), -700, 900)
    inv = math('DIVIDE', 1.0, clump_size, -1000, -150)
    # Curl: at height n a strand rooted at s sits at s + A (cos(a + w n) - cos a, sin(a + w n) - sin a),
    # A = 0.3 Curl Clump Size cells, w = 2 pi (0.75 + 2 Curl). A clump winds as one lock: the phase a is
    # 2 pi * the random value (red) of the clump over p, and a strand is drawn only in its own clump.
    lock = N.new("ShaderNodeTexVoronoi"); lock.voronoi_dimensions = '3D'; lock.feature = 'F1'; lock.location = (-1150, 400)
    lock.inputs["Scale"].default_value = 1.0
    L.new(vmath('SCALE', p0, None, -1300, 400, scale=inv), lock.inputs["Vector"])
    lock_rand = N.new("ShaderNodeSeparateColor"); lock_rand.location = (-1000, 300)
    L.new(lock.outputs["Color"], lock_rand.inputs[0])
    a = math('MULTIPLY', lock_rand.outputs[0], 6.2832, -1000, 400)
    turns = math('ADD', math('MULTIPLY', curl, 2.0, -1150, 550), 0.75, -1000, 550)
    an = math('ADD', a, math('MULTIPLY', math('MULTIPLY', turns, 6.2832, -850, 550), n, -700, 550), -550, 500)
    amp = math('MULTIPLY', curl, math('MULTIPLY', clump_size, 0.3, -850, 650), -700, 650)
    dx = math('MULTIPLY', math('SUBTRACT', math('COSINE', an, 0, -400, 500), math('COSINE', a, 0, -400, 400), -250, 500), amp, -100, 500)
    dy = math('MULTIPLY', math('SUBTRACT', math('SINE', an, 0, -400, 650), math('SINE', a, 0, -400, 750), -250, 650), amp, -100, 650)
    off = N.new("ShaderNodeCombineXYZ"); off.location = (50, 550)
    L.new(dx, off.inputs[0]); L.new(dy, off.inputs[1])
    p = vmath('SUBTRACT', p0, off.outputs[0], -1000, 0)
    # the centre of its clump (a cell Clump Size strands across)
    pc = vmath('SCALE', p, None, -850, -100, scale=inv)
    cl = N.new("ShaderNodeTexVoronoi"); cl.voronoi_dimensions = '3D'; cl.feature = 'F1'; cl.location = (-700, -100)
    cl.inputs["Scale"].default_value = 1.0
    L.new(pc, cl.inputs["Vector"])
    centre = vmath('SCALE', cl.outputs["Position"], None, -550, -100, scale=clump_size)
    # Toward the tip a strand rooted at s sits at s + (centre - s) * k, so the root under p is
    # (p - centre * k) / (1 - k). Look it up there; the cross-section shrinks by 1 - k.
    loose = math('MULTIPLY', clump, math('SUBTRACT', 1.0, math('MULTIPLY', fluff, 0.2, -1000, -400), -850, -400), -850, -300)
    k = math('MINIMUM', math('MULTIPLY', loose, n, -700, -300), 0.9, -550, -300)
    pull = vmath('SCALE', centre, None, -400, -100, scale=k)
    q0 = vmath('SUBTRACT', p, pull, -250, 0)
    widen = math('DIVIDE', 1.0, math('SUBTRACT', 1.0, k, -400, -300), -250, -300)
    q = vmath('SCALE', q0, None, -100, 0, scale=widen)
    cell = N.new("ShaderNodeTexVoronoi"); cell.voronoi_dimensions = '3D'; cell.feature = 'F1'
    cell.inputs["Scale"].default_value = 1.0
    cell.location = (50, 0)
    L.new(q, cell.inputs["Vector"])
    # radius: Thickness (of half a cell) at the root, a fifth of that at the tip (up to 0.6 with Fluffiness)
    taper = math('MULTIPLY', n, math('SUBTRACT', 0.8, math('MULTIPLY', fluff, 0.4, -250, -450), -100, -350), 50, -250)
    keep = math('SUBTRACT', 1.0, taper, 200, -250)
    radius = math('MULTIPLY', math('MULTIPLY', thickness, 0.5, 200, -400), keep, 350, -300)
    inside = math('LESS_THAN', cell.outputs["Distance"], radius, 800, -300)
    # only a strand of this clump: between clumps the lookup lands on roots of others, a gap
    home = N.new("ShaderNodeTexVoronoi"); home.voronoi_dimensions = '3D'; home.feature = 'F1'; home.location = (200, 300)
    home.inputs["Scale"].default_value = 1.0
    L.new(vmath('SCALE', cell.outputs["Position"], None, 50, 300, scale=inv), home.inputs["Vector"])
    apart = vmath('DISTANCE', home.outputs["Position"], cl.outputs["Position"], 350, 300).node.outputs["Value"]
    own = math('LESS_THAN', apart, 1e-3, 500, 300)
    moved = vmath('DISTANCE', lock.outputs["Position"], cl.outputs["Position"], 350, 450).node.outputs["Value"]
    own = math('MULTIPLY', own, math('LESS_THAN', moved, 1e-3, 500, 450), 650, 400)
    # strands whose random value is under the variation end early
    rand = N.new("ShaderNodeSeparateColor"); rand.location = (250, 150)
    L.new(cell.outputs["Color"], rand.inputs[0])
    # Fluffiness: some strands stray out of their clump, more toward the tips, and the ends are more uneven
    stray = math('LESS_THAN', rand.outputs[1], math('MULTIPLY', math('MULTIPLY', fluff, 0.3, 250, 600), n, 400, 600), 550, 600)
    inside = math('MULTIPLY', inside, math('MAXIMUM', own, stray, 700, 500), 800, 400)
    uneven = math('MULTIPLY', fluff, math('SUBTRACT', math('MAXIMUM', vary, 0.7, 100, 750), vary, 250, 750), 400, 750)
    reach = math('SUBTRACT', 1.0, math('MULTIPLY', rand.outputs[0], math('ADD', vary, uneven, 550, 750), 400, 200), 550, 200)
    short = math('LESS_THAN', n, reach, 650, 150)
    alpha = math('MAXIMUM', math('MULTIPLY', inside, short, 650, 0), attr(FLOOR, -2000), 850, 0)
    L.new(alpha, go.inputs["Alpha"])
    # Softness and Fluffiness lighten the roots: Root Shadow * (1 - n) * (1 - 0.4 Softness) * (1 - 0.4 Fluffiness)
    airy = math('SUBTRACT', 1.0, math('MULTIPLY', fluff, 0.4, 450, -650), 600, -650)
    shadow = math('MULTIPLY', shadow, airy, 550, -600)
    dark = math('MULTIPLY', math('MULTIPLY', shadow, math('SUBTRACT', 1.0, n, 500, -600), 600, -600),
                math('SUBTRACT', 1.0, math('MULTIPLY', soft, 0.4, 450, -700), 600, -700), 700, -600, clamp=True)
    L.new(dark, go.inputs["Shade"])
    # Normal: the surface's, tilted by 1 - Smoothness toward the comb (the flow's direction along the
    # surface, world space) and a random direction per strand, so rough fur breaks up the light
    # (1 - Smoothness) (1 - 0.5 Softness): soft fur leans its normal less
    rough = math('MULTIPLY', math('SUBTRACT', 1.0, smooth, 600, -750, clamp=True),
                 math('SUBTRACT', 1.0, math('MULTIPLY', soft, 0.5, 450, -800), 600, -800, clamp=True), 700, -750)
    comb = N.new("ShaderNodeAttribute"); comb.attribute_type = 'GEOMETRY'; comb.attribute_name = COMB
    comb.location = (-1300, -2150)
    to_world = N.new("ShaderNodeVectorTransform"); to_world.vector_type = 'VECTOR'
    to_world.convert_from = 'OBJECT'; to_world.convert_to = 'WORLD'; to_world.location = (500, -1400)
    L.new(comb.outputs["Vector"], to_world.inputs[0])
    jitter = vmath('SUBTRACT', cell.outputs["Color"], None, 500, -1550)
    jitter.node.inputs[1].default_value = (0.5, 0.5, 0.5)
    lean = vmath('ADD', vmath('SCALE', to_world.outputs[0], None, 650, -1400, scale=math('MULTIPLY', rough, 0.35, 500, -1700)),
                 vmath('SCALE', jitter, None, 650, -1550, scale=math('MULTIPLY', rough, 0.8, 500, -1850)), 800, -1450)
    L.new(vmath('NORMALIZE', vmath('ADD', gi.outputs["Normal"], lean, 950, -1450), None, 1100, -1450), go.inputs["Normal"])
    L.new(math('SUBTRACT', 1.0, math('MULTIPLY', smooth, 0.7, 550, -900), 700, -900), go.inputs["Roughness"])
    # sheen 0.5 Smoothness + 0.15 Softness + 0.4 Fluffiness, broader (rougher) with Softness
    shine = math('ADD', math('MULTIPLY', soft, 0.15, 400, -1100), math('MULTIPLY', fluff, 0.4, 400, -1150), 550, -1100)
    L.new(math('ADD', math('MULTIPLY', smooth, 0.5, 550, -1050), shine, 700, -1050, clamp=True),
          go.inputs["Sheen"])
    L.new(math('ADD', math('MULTIPLY', soft, 0.5, 550, -2250), 0.5, 700, -2250), go.inputs["Sheen Roughness"])
    L.new(math('MAXIMUM', soft, fluff, 700, -2500), go.inputs["Softness"])      # the sheen's tint
    # Softness diffuses light under the strands (subsurface of the base colour): soft shadows, energy kept
    L.new(math('MAXIMUM', sss, soft, 700, -2350), go.inputs["Subsurface"])
    L.new(math('ADD', math('MULTIPLY', length, math('ADD', math('MULTIPLY', soft, 3.0, 400, -2450), 1.0, 550, -2450), 700, -2450),
               math('MULTIPLY', soft, 0.01, 550, -2550), 850, -2450), go.inputs["Scale"])
    L.new(math('MULTIPLY', tip, n, 700, -1200), go.inputs["Tip"])
    return t


def _twin(mat, use_uv):
    """The fur twin of a material: a copy cut into strands (MP Fur Strands), darker at the root,
    and see-through to shadow rays like the game's shells."""
    name = (mat.name if mat else "Fur") + " (fur)"
    twin = next((m for m in bpy.data.materials if m.get(TWIN) == (mat.name if mat else "") and m.get("mp_fur_uv") == use_uv), None)
    if twin is not None:
        _dress(twin)
        return twin
    if mat is not None:
        twin = mat.copy()
    else:
        twin = bpy.data.materials.new("Fur")
        twin.use_nodes = True
    twin.name = name
    twin[TWIN] = mat.name if mat else ""
    twin["mp_fur_uv"] = use_uv
    t = twin.node_tree
    out = next((n for n in t.nodes if n.bl_idname == "ShaderNodeOutputMaterial" and n.is_active_output), None) \
        or next((n for n in t.nodes if n.bl_idname == "ShaderNodeOutputMaterial"), None)
    if out is None or not out.inputs["Surface"].is_linked:
        return twin
    src = out.inputs["Surface"].links[0].from_socket
    x, y = out.location
    if use_uv:
        coord = t.nodes.new("ShaderNodeUVMap")
        coord.uv_map = use_uv
        coord_out = coord.outputs["UV"]
    else:
        coord = t.nodes.new("ShaderNodeAttribute"); coord.attribute_type = 'GEOMETRY'; coord.attribute_name = ROOT
        coord_out = coord.outputs["Vector"]
    coord.location = (x - 600, y - 300)
    g = t.nodes.new("ShaderNodeGroup"); g.node_tree = strands_group(); g.location = (x - 400, y - 300)
    g.label = "fur strands"
    t.links.new(coord_out, g.inputs["Vector"])
    dark = t.nodes.new("ShaderNodeBsdfDiffuse"); dark.inputs["Color"].default_value = (0, 0, 0, 1)
    dark.location = (x - 400, y - 150)
    shade = t.nodes.new("ShaderNodeMixShader"); shade.label = "root shadow"; shade.location = (x - 200, y)
    t.links.new(g.outputs["Shade"], shade.inputs[0]); t.links.new(src, shade.inputs[1]); t.links.new(dark.outputs[0], shade.inputs[2])
    clear = t.nodes.new("ShaderNodeBsdfTransparent"); clear.location = (x - 200, y - 150)
    cut = t.nodes.new("ShaderNodeMixShader"); cut.label = "strands"; cut.location = (x, y)
    t.links.new(g.outputs["Alpha"], cut.inputs[0]); t.links.new(clear.outputs[0], cut.inputs[1]); t.links.new(shade.outputs[0], cut.inputs[2])
    t.links.new(cut.outputs[0], out.inputs["Surface"])
    out.location = (x + 200, y)
    twin.surface_render_method = 'DITHERED'
    twin.use_backface_culling = False
    game_shells.no_shadow(twin)
    _dress(twin)
    return twin


def _dress(twin):
    """The twin's Principled BSDFs read the strands' Roughness, Sheen, Subsurface, Normal and Tip
    lightness; without one, Tip mixes the whole layer toward white or black.
    Done once per twin (TWIN_REV), so a twin made by an older version is brought up to date."""
    rev = twin.get("mp_fur_rev", 1)
    if rev >= TWIN_REV or twin.node_tree is None:
        return
    t = twin.node_tree
    g = next((n for n in t.nodes if n.bl_idname == "ShaderNodeGroup" and n.node_tree is not None
              and n.node_tree.name.startswith(STRANDS)), None)
    if g is None:
        return
    g.node_tree = strands_group()
    twin["mp_fur_rev"] = TWIN_REV
    if rev < 2:
        _dress_look(t, g)
    _dress_soft(t, g)


def _dress_soft(t, g):
    """Softness on each Principled BSDF: its sheen roughness, and its sheen tinted toward its base colour by Softness
    (its subsurface weight and scale already come from the strands)."""
    N, L = t.nodes, t.links
    out = g.outputs
    for b in [n for n in N if n.bl_idname == "ShaderNodeBsdfPrincipled"]:
        bx, by = b.location
        for link in list(b.inputs["Sheen Roughness"].links):
            L.remove(link)
        L.new(out["Sheen Roughness"], b.inputs["Sheen Roughness"])
        sheen = N.new("ShaderNodeMix"); sheen.data_type = 'RGBA'; sheen.label = "fur sheen tint"; sheen.location = (bx, by + 250)
        s_a, s_b = (next(s for s in sheen.inputs if s.name == nm and s.type == 'RGBA') for nm in ("A", "B"))
        s_a.default_value = b.inputs["Sheen Tint"].default_value
        base = b.inputs["Base Color"]
        if base.is_linked:
            L.new(base.links[0].from_socket, s_b)
        else:
            s_b.default_value = base.default_value
        L.new(out["Softness"], sheen.inputs[0])
        for link in list(b.inputs["Sheen Tint"].links):
            L.remove(link)
        L.new(next(s for s in sheen.outputs if s.type == 'RGBA'), b.inputs["Sheen Tint"])


def _dress_look(t, g):
    """Revision 2: Roughness, Sheen, Subsurface, Normal and Tip from the strands."""
    N, L = t.nodes, t.links
    out = g.outputs
    gx, gy = g.location
    tip_on = N.new("ShaderNodeMath"); tip_on.operation = 'GREATER_THAN'; tip_on.location = (gx, gy - 300)
    L.new(out["Tip"], tip_on.inputs[0]); tip_on.inputs[1].default_value = 0.0
    tip_amt = N.new("ShaderNodeMath"); tip_amt.operation = 'ABSOLUTE'; tip_amt.location = (gx, gy - 450)
    L.new(out["Tip"], tip_amt.inputs[0])
    bsdfs = [n for n in N if n.bl_idname == "ShaderNodeBsdfPrincipled"]
    for k, b in enumerate(bsdfs):
        bx, by = b.location
        for name in ("Roughness", "Sheen", "Subsurface"):
            sock = b.inputs[{"Sheen": "Sheen Weight", "Subsurface": "Subsurface Weight"}.get(name, name)]
            for link in list(sock.links):
                L.remove(link)
            L.new(out[name], sock)
        for link in list(b.inputs["Subsurface Scale"].links):
            L.remove(link)
        L.new(out["Scale"], b.inputs["Subsurface Scale"])
        for link in list(b.inputs["Subsurface Radius"].links):
            L.remove(link)
        b.inputs["Subsurface Radius"].default_value = (1.0, 1.0, 1.0)
        # combed normals over whatever normal the material had (one strands group reads one normal)
        if k == 0:
            if b.inputs["Normal"].is_linked:
                L.new(b.inputs["Normal"].links[0].from_socket, g.inputs["Normal"])
            else:
                geom = N.new("ShaderNodeNewGeometry"); geom.location = (gx - 200, gy - 450)
                L.new(geom.outputs["Normal"], g.inputs["Normal"])
        L.new(out["Normal"], b.inputs["Normal"])
        # tip lightness on the base colour
        mix = N.new("ShaderNodeMix"); mix.data_type = 'RGBA'; mix.label = "fur tip"; mix.location = (bx - 250, by - 150)
        a_in, b_in = (next(s for s in mix.inputs if s.name == nm and s.type == 'RGBA') for nm in ("A", "B"))
        base = b.inputs["Base Color"]
        if base.is_linked:
            L.new(base.links[0].from_socket, a_in)
        else:
            a_in.default_value = base.default_value
        L.new(tip_on.outputs[0], b_in); L.new(tip_amt.outputs[0], mix.inputs[0])
        L.new(next(s for s in mix.outputs if s.type == 'RGBA'), base)
    if bsdfs:
        return
    cut = next((n for n in N if n.bl_idname == "ShaderNodeMixShader" and n.label == "strands"), None)
    if cut is None or not cut.inputs[2].is_linked:
        return
    tone = N.new("ShaderNodeBsdfDiffuse"); tone.location = (gx + 200, gy - 450)
    L.new(tip_on.outputs[0], tone.inputs["Color"])
    mix = N.new("ShaderNodeMixShader"); mix.label = "fur tip"; mix.location = (gx + 400, gy - 300)
    L.new(tip_amt.outputs[0], mix.inputs[0]); L.new(cut.inputs[2].links[0].from_socket, mix.inputs[1])
    L.new(tone.outputs[0], mix.inputs[2]); L.new(mix.outputs[0], cut.inputs[2])


# ------------------------------------------------------------------ the layers (geometry nodes)
def _fur_group(obj, pairs, use_uv, zone):
    """The modifier group: the zone's fur faces copied Shells times and pushed out, each copy given its
    material's twin and the attributes the strands read. The mesh itself is kept."""
    name = GROUP + obj.name + _suffix(zone)
    old = bpy.data.node_groups.get(name)
    if old is not None and old.users == 0:
        bpy.data.node_groups.remove(old)
    elif old is not None:
        old.name = name + " (old)"     # another object's copy may still use it; this one's is replaced
    t = bpy.data.node_groups.new(name, 'GeometryNodeTree')
    t[WORLD] = 1
    t.interface.new_socket("Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    for nm, kind, default, lo, hi, desc in INPUTS:
        s = t.interface.new_socket(nm, in_out='INPUT', socket_type=kind)
        s.default_value, s.min_value, s.max_value, s.description = default, lo, hi, desc
    t.interface.new_socket("Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    N, L = t.nodes, t.links
    x = [-1600]

    def node(kind, y=0, **props):
        n = N.new(kind)
        n.location = (x[0], y)
        x[0] += 190
        for key, v in props.items():
            setattr(n, key, v)
        return n

    def store(geometry, name, value, kind='FLOAT', domain='POINT'):
        n = node("GeometryNodeStoreNamedAttribute", data_type=kind, domain=domain)
        n.inputs["Name"].default_value = name
        L.new(geometry, n.inputs["Geometry"]); L.new(value, n.inputs["Value"])
        return n.outputs[0]
    gi = node("NodeGroupInput")
    fur = node("GeometryNodeInputNamedAttribute", -250, data_type='BOOLEAN')
    fur.inputs["Name"].default_value = zone["faces"]
    sep = node("GeometryNodeSeparateGeometry", domain='FACE')
    L.new(gi.outputs["Geometry"], sep.inputs["Geometry"]); L.new(fur.outputs["Attribute"], sep.inputs["Selection"])
    # an earlier zone's join left mp_fur_layer (0) on every point; Realize would keep it over the copies' own
    clear = node("GeometryNodeRemoveAttribute")
    clear.inputs["Name"].default_value = "mp_fur_layer"
    L.new(sep.outputs["Selection"], clear.inputs["Geometry"])
    geo = clear.outputs[0]
    if not use_uv:
        pos = node("GeometryNodeInputPosition", -250)
        geo = store(geo, ROOT, pos.outputs[0], 'FLOAT_VECTOR')
    # normal before the copies move
    nrm = node("GeometryNodeInputNormal", -250)
    geo = store(geo, "mp_fur_normal", nrm.outputs[0], 'FLOAT_VECTOR')
    inst = node("GeometryNodeGeometryToInstance")
    L.new(geo, inst.inputs[0])
    dup = node("GeometryNodeDuplicateElements", domain='INSTANCE')
    L.new(inst.outputs[0], dup.inputs["Geometry"]); L.new(gi.outputs["Shells"], dup.inputs["Amount"])
    one = node("ShaderNodeMath", -250, operation='ADD'); one.inputs[1].default_value = 1.0
    L.new(dup.outputs["Duplicate Index"], one.inputs[0])
    geo = store(dup.outputs["Geometry"], "mp_fur_layer", one.outputs[0], 'FLOAT', 'INSTANCE')
    real = node("GeometryNodeRealizeInstances")
    L.new(geo, real.inputs[0])
    layer = node("GeometryNodeInputNamedAttribute", -250, data_type='FLOAT')
    layer.inputs["Name"].default_value = "mp_fur_layer"
    n = node("ShaderNodeMath", -250, operation='DIVIDE')
    L.new(layer.outputs["Attribute"], n.inputs[0]); L.new(gi.outputs["Shells"], n.inputs[1])
    # offset: normal * Length * n, down by Gravity * Length * n^2
    normal = node("GeometryNodeInputNamedAttribute", -400, data_type='FLOAT_VECTOR')
    normal.inputs["Name"].default_value = "mp_fur_normal"
    reach = node("ShaderNodeMath", -400, operation='MULTIPLY')
    L.new(n.outputs[0], reach.inputs[0]); L.new(gi.outputs["Length"], reach.inputs[1])
    up = node("ShaderNodeVectorMath", -400, operation='SCALE')
    L.new(normal.outputs["Attribute"], up.inputs[0]); L.new(reach.outputs[0], up.inputs["Scale"])
    sq = node("ShaderNodeMath", -550, operation='MULTIPLY')
    L.new(reach.outputs[0], sq.inputs[0]); L.new(n.outputs[0], sq.inputs[1])
    droop = node("ShaderNodeMath", -550, operation='MULTIPLY')
    L.new(sq.outputs[0], droop.inputs[0]); L.new(gi.outputs["Gravity"], droop.inputs[1])
    down = node("ShaderNodeCombineXYZ", -550)
    neg = node("ShaderNodeMath", -700, operation='MULTIPLY'); neg.inputs[1].default_value = -1.0
    L.new(droop.outputs[0], neg.inputs[0]); L.new(neg.outputs[0], down.inputs["Z"])
    offset = node("ShaderNodeVectorMath", -400, operation='ADD')
    L.new(up.outputs[0], offset.inputs[0]); L.new(down.outputs[0], offset.inputs[1])
    # Flow: a noise field's direction along the surface, leaning the fur most at the tips.
    # Sampled at the rest position when the mesh has one, so the pattern stays put when posed.
    pos = node("GeometryNodeInputPosition", -850)
    rest = node("GeometryNodeInputNamedAttribute", -1000, data_type='FLOAT_VECTOR')
    rest.inputs["Name"].default_value = "rest_position"
    where = node("GeometryNodeSwitch", -850, input_type='VECTOR')
    L.new(rest.outputs["Exists"], where.inputs["Switch"])
    L.new(pos.outputs[0], where.inputs["False"]); L.new(rest.outputs["Attribute"], where.inputs["True"])
    noise = node("ShaderNodeTexNoise", -850, noise_dimensions='3D')
    L.new(where.outputs[0], noise.inputs["Vector"]); L.new(gi.outputs["Flow Scale"], noise.inputs["Scale"])
    noise.inputs["Detail"].default_value = 1.0
    centred = node("ShaderNodeVectorMath", -850, operation='SUBTRACT')
    L.new(noise.outputs["Color"], centred.inputs[0]); centred.inputs[1].default_value = (0.5, 0.5, 0.5)
    along = node("ShaderNodeVectorMath", -1000, operation='DOT_PRODUCT')
    L.new(centred.outputs[0], along.inputs[0]); L.new(normal.outputs["Attribute"], along.inputs[1])
    off_normal = node("ShaderNodeVectorMath", -1000, operation='SCALE')
    L.new(normal.outputs["Attribute"], off_normal.inputs[0]); L.new(along.outputs["Value"], off_normal.inputs["Scale"])
    flat = node("ShaderNodeVectorMath", -850, operation='SUBTRACT')
    L.new(centred.outputs[0], flat.inputs[0]); L.new(off_normal.outputs[0], flat.inputs[1])
    # Length * n * n, so the lean grows toward the tip; times 2 because the noise is centred at +-0.5
    bend = node("ShaderNodeMath", -1000, operation='MULTIPLY')
    L.new(sq.outputs[0], bend.inputs[0]); L.new(gi.outputs["Flow Strength"], bend.inputs[1])
    twice = node("ShaderNodeMath", -1150, operation='MULTIPLY'); twice.inputs[1].default_value = 2.0
    L.new(bend.outputs[0], twice.inputs[0])
    lean = node("ShaderNodeVectorMath", -850, operation='SCALE')
    L.new(flat.outputs[0], lean.inputs[0]); L.new(twice.outputs[0], lean.inputs["Scale"])
    total = node("ShaderNodeVectorMath", -400, operation='ADD')
    L.new(offset.outputs[0], total.inputs[0]); L.new(lean.outputs[0], total.inputs[1])
    offset = total
    setpos = node("GeometryNodeSetPosition")
    L.new(real.outputs[0], setpos.inputs["Geometry"]); L.new(offset.outputs[0], setpos.inputs["Offset"])
    geo = store(setpos.outputs[0], LAYER, n.outputs[0])
    lowest = node("ShaderNodeMath", -250, operation='LESS_THAN'); lowest.inputs[1].default_value = 1.5
    L.new(layer.outputs["Attribute"], lowest.inputs[0])
    unit = node("ShaderNodeVectorMath", -850, operation='NORMALIZE')
    L.new(flat.outputs[0], unit.inputs[0])
    geo = store(geo, COMB, unit.outputs[0], 'FLOAT_VECTOR')
    for packed, names in PACKED.items():
        xyz = node("ShaderNodeCombineXYZ", -250)
        for axis, nm in enumerate(names):
            L.new(lowest.outputs[0] if nm == FLOOR else gi.outputs[nm], xyz.inputs[axis])
        geo = store(geo, packed, xyz.outputs[0], 'FLOAT_VECTOR')
    for base, twin in pairs:
        sel = node("GeometryNodeMaterialSelection", -250)
        sel.inputs["Material"].default_value = base
        setm = node("GeometryNodeSetMaterial")
        L.new(geo, setm.inputs["Geometry"]); L.new(sel.outputs[0], setm.inputs["Selection"])
        setm.inputs["Material"].default_value = twin
        geo = setm.outputs[0]
    join = node("GeometryNodeJoinGeometry")
    L.new(gi.outputs["Geometry"], join.inputs[0]); L.new(geo, join.inputs[0])
    go = node("NodeGroupOutput")
    L.new(join.outputs[0], go.inputs[0])
    return t



# ------------------------------------------------------------------ zones
def _suffix(zone):
    """A zone's name suffix: "" for the first, ".001".. after (its modifier's name past MODIFIER)."""
    return zone["modifier"][len(MODIFIER):]


def has_fur(obj):
    """Cheap: one key lookup, one modifier lookup."""
    return obj is not None and obj.type == 'MESH' and (bool(obj.get(ZONES_KEY)) or MODIFIER in obj.modifiers)


def zones(obj):
    """The object's fur zones [{"name", "modifier", "faces"}] ([] without fur). A fur made before zones is one."""
    raw = obj.get(ZONES_KEY)
    if raw:
        try:
            listed = json.loads(raw)
        except (TypeError, ValueError):
            listed = []
        return [z for z in listed if isinstance(z, dict) and z.get("modifier") and z.get("faces")]
    if obj.type == 'MESH' and MODIFIER in obj.modifiers:
        return [{"name": "Fur", "modifier": MODIFIER, "faces": FUR}]
    return []


BRIDGE_OFF = "ue_bridge_light_off"  # UE bridge: modifiers it turned off only to spare Blender (still drawn in UE)


def zone_visible(obj, zone):
    """Shown in Blender, or (while the UE bridge renders) turned off by the bridge only to spare Blender."""
    mod = obj.modifiers.get(zone["modifier"])
    return mod is not None and (mod.show_viewport or mod.name in obj.get(BRIDGE_OFF, ()))


def set_zone_visible(obj, zone, show):
    """Shows or hides one zone everywhere: Blender's viewport and render, and the UE bridge."""
    mod = obj.modifiers.get(zone["modifier"])
    if mod is None:
        return
    off = list(obj.get(BRIDGE_OFF, ()))
    bridge = bpy.context.scene.render.engine == "UE_BRIDGE"
    if show and bridge:
        if mod.name not in off:     # UE draws it; Blender keeps it off, as the bridge does
            obj[BRIDGE_OFF] = off + [mod.name]
    else:
        if mod.name in off:
            off.remove(mod.name)
            obj[BRIDGE_OFF] = off
        mod.show_viewport = show
    mod.show_render = show          # also the update the bridge listens for


def active(obj, zs=None):
    zs = zones(obj) if zs is None else zs
    return max(0, min(int(obj.get(ACTIVE_KEY, 0)), len(zs) - 1))


def _save(obj, zs):
    from .bridge_import import KEY_FUR_MODIFIER
    if zs:
        obj[ZONES_KEY] = json.dumps(zs)
        obj[OBJECT_KEY] = zs[0]["modifier"]
        obj[KEY_FUR_MODIFIER] = zs[0]["modifier"]
        obj[ACTIVE_KEY] = active(obj, zs)
        return
    for key in (ZONES_KEY, OBJECT_KEY, ACTIVE_KEY):
        if key in obj:
            del obj[key]
    if str(obj.get(KEY_FUR_MODIFIER, "")).startswith(MODIFIER):
        del obj[KEY_FUR_MODIFIER]


def _new_zone(obj, zs, name=None):
    used = {z["modifier"] for z in zs}
    i = 0
    while True:
        suffix = "" if i == 0 else ".%03d" % i
        if MODIFIER + suffix not in used and MODIFIER + suffix not in obj.modifiers \
                and FUR + suffix not in obj.data.attributes:
            break
        i += 1
    names = {z["name"] for z in zs}
    name = name or ("Fur" if not zs else "Fur %d" % (len(zs) + 1))
    base, n = name, 2
    while name in names:
        name, n = "%s %d" % (base, n), n + 1
    return {"name": name, "modifier": MODIFIER + suffix, "faces": FUR + suffix}


def _marks(me, zone):
    """A zone's face marks (bool per face). In Edit Mode, the edit mesh's."""
    import numpy as np
    if me.is_editmode:
        import bmesh
        bm = bmesh.from_edit_mesh(me)
        layer = bm.faces.layers.bool.get(zone["faces"])
        if layer is None:
            return np.zeros(len(bm.faces), bool)
        return np.fromiter((f[layer] for f in bm.faces), bool, len(bm.faces))
    out = np.zeros(len(me.polygons), bool)
    a = me.attributes.get(zone["faces"])
    if a is not None and a.domain == 'FACE' and a.data_type == 'BOOLEAN':
        a.data.foreach_get("value", out)
    return out


def _write_marks(me, zone, marks):
    a = me.attributes.get(zone["faces"])
    if a is None or a.domain != 'FACE' or a.data_type != 'BOOLEAN':
        if a is not None:
            me.attributes.remove(a)
        a = me.attributes.new(zone["faces"], 'BOOLEAN', 'FACE')
    a.data.foreach_set("value", marks)


def _selected(me):
    import numpy as np
    sel = np.zeros(len(me.polygons), bool)
    me.polygons.foreach_get("select", sel)
    return sel


def add_zone(obj, name=None, faces=None):
    """A new zone of the selected faces (or `faces`, a bool per face), taken from any other zone. Returns a message."""
    zs = zones(obj)
    sel = _selected(obj.data) if faces is None else faces
    if not sel.any():
        raise ValueError("No faces selected: select faces in Edit Mode first")
    zs.append(_new_zone(obj, zs, name))
    _save(obj, zs)
    return assign(obj, len(zs) - 1, sel)


def assign(obj, index=None, faces=None):
    """The selected faces (or `faces`) into zone `index` (default the active one; the first zone is made when there
    is none), out of every other zone. Returns a message."""
    me = obj.data
    sel = _selected(me) if faces is None else faces
    if not sel.any():
        raise ValueError("No faces selected: select faces in Edit Mode first")
    zs = zones(obj)
    if not zs:
        zs = [_new_zone(obj, zs)]
    index = active(obj, zs) if index is None else index
    obj[ACTIVE_KEY] = index
    _save(obj, zs)
    built = {}
    for k, z in enumerate(zs):
        m = _marks(me, z)
        if k == index:
            m |= sel
        elif (m & sel).any():
            m &= ~sel
        else:
            continue
        _write_marks(me, z, m)
        built[k] = m
    upgrade_all()
    for k, m in built.items():
        _build(obj, zs[k], m)
    msg = "%s: %s fur on %d faces (%d in all)" % (obj.name, zs[index]["name"], int(sel.sum()), int(built[index].sum()))
    _log(msg)
    return msg


def unassign(obj, index=None, faces=None):
    """The selected faces (or `faces`) out of zone `index` (the active one). Returns a message."""
    me = obj.data
    zs = zones(obj)
    if not zs:
        raise ValueError("%s has no shell fur" % obj.name)
    index = active(obj, zs) if index is None else index
    sel = _selected(me) if faces is None else faces
    m = _marks(me, zs[index])
    m &= ~sel
    _write_marks(me, zs[index], m)
    _save(obj, zs)
    upgrade_all()
    _build(obj, zs[index], m)
    return "%s: %s fur on %d faces" % (obj.name, zs[index]["name"], int(m.sum()))


def add_fur(obj):
    """Fur on the object's selected faces, into its active zone (the first zone is made when there is none)."""
    return assign(obj)


def rename_zone(obj, index, name):
    zs = zones(obj)
    if 0 <= index < len(zs) and name and name != zs[index]["name"]:
        zs[index]["name"] = name
        _save(obj, zs)


def zone_modifier(obj, index=None):
    zs = zones(obj)
    if not zs:
        return None
    return obj.modifiers.get(zs[active(obj, zs) if index is None else index]["modifier"])


def _build(obj, zone, marked):
    """(Re)build a zone's modifier for its marked faces, keeping the values of inputs it already had."""
    me = obj.data
    src = next((u.name for u in (me.uv_layers.active,) + tuple(me.uv_layers) if u is not None and u.name != METRIC_UV), "")
    mod = obj.modifiers.get(zone["modifier"])
    old_uv = _group_uv(mod)
    use_uv = _metric_uv(me, src) if src else ""
    # each material used by a fur face, with its twin
    import numpy as np
    mi = np.zeros(len(me.polygons), np.int32)
    me.polygons.foreach_get("material_index", mi)
    slots = set(np.unique(mi[marked]).tolist())
    pairs = []
    for i in sorted(slots):
        base = obj.material_slots[i].material if i < len(obj.material_slots) else None
        if base is None:
            continue
        twin = _twin(base, use_uv)
        if twin.name not in [m.name for m in me.materials if m]:
            me.materials.append(twin)     # in a slot so it can be edited; no face of the mesh uses it
        pairs.append((base, twin))
    keep = {}
    if mod is not None and mod.node_group is not None:
        keep = {it.name: _get_input(mod, it.identifier) for it in mod.node_group.interface.items_tree
                if it.item_type == 'SOCKET' and it.in_out == 'INPUT' and it.name != "Geometry"}
        if "Curl" not in keep and keep.get("Density") is not None:
            # before Curl, strand cells were a fifth of 1 / Density (the Voronoi's default scale 5)
            keep["Density"] = min(5000.0, keep["Density"] * 5.0)
        if not mod.node_group.get(WORLD) and old_uv and keep.get("Density") is not None:
            # per UV unit before: per metre now, from the zone's size in its old UVs (same look on average)
            keep["Density"] = min(5000.0, max(1.0, keep["Density"] / _uv_metres(me, old_uv, marked)))
        # values stay by socket identifier, so an input new to this fur would take an old one's value
        for nm, _kind, default, *_ in INPUTS:
            keep.setdefault(nm, default)
        mod.node_group = None       # its old group goes unless another object uses it
    elif mod is None:
        mod = obj.modifiers.new(zone["modifier"], 'NODES')
        _after_zones(obj, mod)
    mod.node_group = _fur_group(obj, pairs, use_uv, zone)
    from .bridge_import import mark_fur
    mark_fur(obj, mod, [twin for _, twin in pairs])
    _save(obj, zones(obj))         # mark_fur names this modifier; the first zone's is the one kept
    from ..processing.utils import set_geo_nodes_param
    for name, value in keep.items():
        if value is not None:
            try:
                set_geo_nodes_param(mod, name, value)
            except Exception as e:
                _log("custom fur: kept value of %s not restored (%s)" % (name, e))
    # each layer is see-through, so Cycles counts it as a transparent bounce
    scene = bpy.context.scene
    if hasattr(scene, "cycles"):
        scene.cycles.transparent_max_bounces = max(scene.cycles.transparent_max_bounces, 4 * 64)


def _after_zones(obj, mod):
    """A new zone's modifier moved just after the other zones' (an outline or other modifier stays after them)."""
    mods = list(obj.modifiers)
    last = max((i for i, m in enumerate(mods) if m is not mod and m.name.startswith(MODIFIER)), default=-1)
    if 0 <= last < len(mods) - 2:
        try:
            obj.modifiers.move(len(mods) - 1, last + 1)
        except (AttributeError, RuntimeError):
            pass


def _zone_outdated(obj, zone):
    mod = obj.modifiers.get(zone["modifier"])
    if mod is None or mod.node_group is None:
        return False
    have = {it.name for it in mod.node_group.interface.items_tree if it.item_type == 'SOCKET' and it.in_out == 'INPUT'}
    return any(nm not in have for nm, *_ in INPUTS) or (not mod.node_group.get(WORLD) and len(obj.data.uv_layers) > 0)


def outdated(obj):
    """True when one of the object's fur modifiers misses inputs this version has (made by an older one)."""
    return any(_zone_outdated(obj, z) for z in zones(obj))


def upgrade_all():
    """Rebuild every older fur in the file (its values kept, new inputs at their defaults). All of them,
    because furs of one material share its twin, which the rebuild brings up to date too."""
    done = []
    for obj in bpy.data.objects:
        if not has_fur(obj):
            continue
        for z in zones(obj):
            if _zone_outdated(obj, z) and obj.data.attributes.get(z["faces"]) is not None:
                _build(obj, z, _marks(obj.data, z))
                done.append(obj.name)
    if done:
        _log("custom fur: updated " + ", ".join(done))
    return done


def apply_preset(obj, name, index=None):
    """Write a preset's input values on the object's fur (its active zone)."""
    zs = zones(obj)
    index = active(obj, zs) if index is None else index
    mod = obj.modifiers.get(zs[index]["modifier"]) if zs else None
    if mod is None:
        raise ValueError("%s has no shell fur" % obj.name)
    if outdated(obj):
        upgrade_all()
    strands_group()      # an older file's shader, brought up to date
    from ..processing.utils import set_geo_nodes_param
    values = dict(PRESETS[name])
    values["Density"] = min(5000.0, max(1.0, values["Density"] * _metres_per_unit(obj, zs[index])))
    for key, value in values.items():
        set_geo_nodes_param(mod, key, value)
    obj.update_tag()
    return "%s: %s fur" % (zs[index]["name"], name)


def _metres_per_unit(obj, zone):
    """Metres across one unit of the strands' coordinate (METRIC_UV or the root position): the object's scale."""
    return sum(abs(v) for v in obj.matrix_world.to_scale()) / 3.0


def _group_uv(mod):
    """The UV map a zone's twins read ("" for none or no modifier)."""
    for n in (mod.node_group.nodes if mod is not None and mod.node_group is not None else ()):
        if n.bl_idname == "GeometryNodeSetMaterial":
            m = n.inputs["Material"].default_value
            if m is not None and TWIN in m:
                return str(m.get("mp_fur_uv", ""))
    return ""


def _uv_areas(me, uv):
    """Per polygon: area on the mesh (object units) and in the UV map `uv`."""
    import numpy as np
    npoly, nl = len(me.polygons), len(me.loops)
    area = np.empty(npoly, np.float64)
    me.polygons.foreach_get("area", area)
    co = np.empty(nl * 2, np.float32)
    uv.uv.foreach_get("vector", co)
    co = co.reshape(-1, 2).astype(np.float64)
    start = np.empty(npoly, np.int32)
    me.polygons.foreach_get("loop_start", start)
    total = np.empty(npoly, np.int32)
    me.polygons.foreach_get("loop_total", total)
    poly = np.repeat(np.arange(npoly), total)
    nxt = np.arange(nl) + 1
    last = start + total - 1
    nxt[last] = start
    cross = co[:, 0] * co[nxt, 1] - co[nxt, 0] * co[:, 1]
    flat = np.zeros(npoly)
    np.add.at(flat, poly, cross)
    return area, np.abs(flat) / 2.0, poly, nxt, co


def _uv_metres(me, uv_name, marked):
    """Object units across one UV unit on the marked faces, on average (1 without that UV map)."""
    uv = me.uv_layers.get(uv_name)
    if uv is None:
        return 1.0
    area, flat, *_ = _uv_areas(me, uv)
    w, f = area[marked].sum(), flat[marked].sum()
    return float((w / f) ** 0.5) if w > 0 and f > 0 else 1.0


def _metric_uv(me, src):
    """METRIC_UV written from UV map `src`: each UV island scaled by its object-unit size per UV unit, so strands
    keep one size over islands of different texel density (the pattern already breaks at UV seams). Returns its name."""
    import numpy as np
    uv = me.uv_layers[src]
    area, flat, poly, nxt, co = _uv_areas(me, uv)
    nl = len(me.loops)
    vi = np.empty(nl, np.int32)
    me.loops.foreach_get("vertex_index", vi)
    # faces meet in UV where an edge's two corners have the same UVs on both sides
    q = np.round(co * 1e5).astype(np.int64)
    a, b = vi, vi[nxt]
    swap = a > b
    qa = np.where(swap[:, None], q[nxt], q)
    qb = np.where(swap[:, None], q, q[nxt])
    key = np.column_stack((np.minimum(a, b), np.maximum(a, b), qa, qb))
    _, inv, counts = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    order = np.argsort(inv, kind="stable")
    first = np.searchsorted(inv[order], inv[order])
    pair = (counts[inv[order]] >= 2) & (np.arange(nl) != first)
    f0, f1 = poly[order[first[pair]]], poly[order[pair]]
    label = np.arange(len(me.polygons))
    while True:
        m = np.minimum(label[f0], label[f1])
        new = label.copy()
        np.minimum.at(new, f0, m)
        np.minimum.at(new, f1, m)
        new = new[new]
        if np.array_equal(new, label):
            break
        label = new
    w = np.bincount(label, area, len(label))
    f = np.bincount(label, flat, len(label))
    mean = (area.sum() / flat.sum()) ** 0.5 if flat.sum() > 0 else 1.0
    scale = np.where((w > 0) & (f > 1e-12), np.sqrt(w / np.maximum(f, 1e-30)), mean)
    out = me.uv_layers.get(METRIC_UV)
    if out is None:
        active = me.uv_layers.active_index
        out = me.uv_layers.new(name=METRIC_UV, do_init=False)
        me.uv_layers.active_index = active
    out.uv.foreach_set("vector", (co * scale[label[poly]][:, None]).astype(np.float32).ravel())
    return out.name


def _get_input(mod, identifier):
    try:
        return getattr(mod.properties.inputs, identifier).value
    except AttributeError:
        try:
            return mod[identifier]
        except (KeyError, TypeError):
            return None


def _drop_zone(obj, zone):
    mod = obj.modifiers.get(zone["modifier"])
    if mod is not None:
        group = mod.node_group
        obj.modifiers.remove(mod)
        if group is not None and group.users == 0:
            bpy.data.node_groups.remove(group)
    attr = obj.data.attributes.get(zone["faces"])
    if attr is not None:
        obj.data.attributes.remove(attr)


def _drop_twins(obj, keep):
    me = obj.data
    for i in reversed(range(len(me.materials))):
        m = me.materials[i]
        if m is not None and TWIN in m and m not in keep:
            me.materials.pop(index=i)


def remove_zone(obj, index=None):
    """Remove a zone (the active one): its modifier, group, face marks, and twin slots no other zone uses."""
    zs = zones(obj)
    if not zs:
        raise ValueError("%s has no shell fur" % obj.name)
    index = active(obj, zs) if index is None else index
    zone = zs.pop(index)
    _drop_zone(obj, zone)
    keep = set()
    for z in zs:
        mod = obj.modifiers.get(z["modifier"])
        for n in (mod.node_group.nodes if mod is not None and mod.node_group is not None else ()):
            if n.bl_idname == "GeometryNodeSetMaterial" and n.inputs["Material"].default_value is not None:
                keep.add(n.inputs["Material"].default_value)
    _drop_twins(obj, keep)
    obj[ACTIVE_KEY] = max(0, index - 1)
    _save(obj, zs)
    return "%s: %s fur removed" % (obj.name, zone["name"])


def remove_fur(obj):
    """Remove every zone: modifiers, groups, face marks and twin slots."""
    for z in zones(obj):
        _drop_zone(obj, z)
    _save(obj, [])
    _drop_twins(obj, set())
    return "%s: shell fur removed" % obj.name


def draw_inputs(layout, obj, index=None):
    """Draw a zone's modifier inputs (the active zone's)."""
    mod = zone_modifier(obj, index)
    if mod is None or mod.node_group is None:
        return
    col = layout.column(align=True)
    col.use_property_split = True
    col.use_property_decorate = False
    holder = getattr(getattr(mod, "properties", None), "inputs", None)
    for it in mod.node_group.interface.items_tree:
        if it.item_type != 'SOCKET' or it.in_out != 'INPUT' or it.name == "Geometry":
            continue
        text = LABELS.get(it.name, it.name)
        if holder is not None and hasattr(holder, it.identifier):
            col.prop(getattr(holder, it.identifier), "value", text=text)
        else:
            col.prop(mod, '["%s"]' % it.identifier, text=text)
