"""What a UE material reads from the world, for a material on a mesh in Blender.

The translator (ue_graph) asks its env for everything outside the graph. This one answers for a FortnitePorting import:

* UE space: FP mirrors Y and scales by 0.01, so a Blender world vector is (x, -y, z) in UE, and positions are times 100 (cm).
* A material's graph is one node group (its "root"). Each parameter is an input of it (a float, or a colour and its alpha)
  holding the instance's value on the material's group node, like a UE material instance. Inputs sit in panels named
  after the function they are read through ("Material" for the master's own), alphabetical within; unused ones are dropped.
  Inside a function group a parameter is a socket of that group ("P: Name"), so groups stay shareable between instances.
* Static switches, component masks and texture parameters come from the instance chain (merged by the app, child first).
* Graphs and textures come from the app as the build reaches them.
* Mesh inputs use FP's names: UV maps "UV0", "UV1"..., vertex colour "COL0".
"""
import re

import bpy

from . import construction, display_lut, landscape_layers, world
from .images import own
from .ue_graph.core import section_name
from .ue_graph import BOUNDS_MAX, BOUNDS_MIN, PART_BOUNDS_MAX, PART_BOUNDS_MIN, CUSTOMIZED_UV, PIXEL_NORMAL, VERTEX_NORMAL, VERTEX_POSITION, WATER_DEPTH_DEFAULT, Val

# A vector parameter that names a colour gets a colour socket (a picker); any other (offset, direction, channel, size)
# gets a vector socket, because a colour socket clamps negatives to 0
# (a sprite variant's sphere offset (0, -9.7, -23.5) was read as (0, 0, 0)).
COLOURISH = re.compile(r"colou?r|tint|albedo|emissive|diffuse|glow|light|fog|sky|fresnelcol", re.IGNORECASE)


def vector_socket(name, *values):
    """'NodeSocketColor' or 'NodeSocketVector' for a vector parameter (a colour socket needs no negative known values)."""
    negative = any(float(x) < 0.0 for v in values if v is not None for x in tuple(v)[:3])
    return 'NodeSocketColor' if COLOURISH.search(name or "") and not negative else 'NodeSocketVector'


def fit_socket(sock, value):
    """A vector parameter's value (r, g, b, a) in the form the socket takes (a vector socket: x, y, z)."""
    value = tuple(value)
    n = len(sock.default_value)
    return value[:n] + (1.0,) * (n - len(value))

COLORSPACE_SRGB = "sRGB"
COLORSPACE_DATA = "Non-Color"
# a water surface's depth baked by a map import (water.bake_water): x is metres down to the ground
# under each vertex, y is 1 where baked
WATER_ATTRIBUTE = "mp_water"

# images loaded this session, by file: a map's hundreds of materials share textures,
# and images.load(check_existing=True) walks every image each time
_LOADED = {}


def _load(path, w, h):
    """The image for this file: the one loaded before if still there, else load it.
    An older, smaller copy already in the .blend is reloaded (reading its size decodes it, so a fresh load isn't asked)."""
    img = _LOADED.get(path)
    if img is not None:
        try:
            img.name
            return img
        except ReferenceError:      # removed since loading
            pass
    known = len(bpy.data.images)
    img = own(bpy.data.images.load(path, check_existing=True))
    if len(bpy.data.images) == known and w and h and tuple(img.size) != (w, h):
        img.reload()
    _LOADED[path] = img
    return img


class Params(dict):
    """A material's parameters by name, matched as UE matches FNames, without case (Nemia's instance sets "diffuse"
    for its master's "Diffuse"). A later spelling of a name replaces the earlier one."""

    def __init__(self, values=()):
        super().__init__()
        self._names = {}
        for k, v in dict(values).items():
            self[k] = v

    def _name(self, k):
        return self._names.get(k.lower(), k) if isinstance(k, str) else k

    def __setitem__(self, k, v):
        if isinstance(k, str):
            old = self._names.get(k.lower())
            if old is not None and old != k:
                super().__delitem__(old)
            self._names[k.lower()] = k
        super().__setitem__(k, v)

    def __getitem__(self, k):
        return super().__getitem__(self._name(k))

    def __contains__(self, k):
        return super().__contains__(self._name(k))

    def get(self, k, default=None):
        return super().get(self._name(k), default)


PARAM_KINDS = ("scalars", "vectors", "textures", "switches", "masks")


def match_names(entry):
    """The entry's parameter tables as Params (in place; once is enough)."""
    for kind in PARAM_KINDS:
        if not isinstance(entry.get(kind), Params):
            entry[kind] = Params(entry.get(kind) or {})
    return entry


class MaterialEnv:
    nest_functions = True
    asset_paths = True          # textures and collections by object path
    replace_groups = False      # other materials' groups stay
    function_prefix = ""
    texture_closures = True     # image nodes at the root, functions' groups sample them through closures
    whole_functions = True      # a function's group has all its outputs: materials share one group

    def __init__(self, app, entry, objects=()):
        self.app, self.entry = app, match_names(entry)
        self.objects = [o for o in objects if o is not None]
        self.h = [None]
        self._once = {}
        self._images = {}
        self._defaults = {}
        self.notes = []
        # probing a projection (ue_graph map textures): the world at a fixed point, parameters as plain values
        self.probe = None
        self.root = None        # the material's node group: parameters become its inputs
        self.caller = None      # the function a parameter is reached through (its panel)
        self._params = {}       # key -> (interface item, Val, value, panel name)
        self._claimed = {}      # (image, channel) -> the channel mask guessed onto it
        self._panels = {}
        self._textures = {}         # texture spec -> (interface item, its Group Input socket, (key, image, own sampler, address))
        # What another instance of the same shape needs to reuse this build (build.build_like): which parameters
        # each texture came from, each parameter's graph default, normal maps. False when the trees hold more
        # than parameter values (guessed mask, object bounds, texture array slices, baked value).
        self.reusable = True
        self.tex_params = {}        # texture key -> {parameter names that resolved to it}
        self.tex_default = {}       # texture parameter -> its graph default key
        self.tex_normal = set()     # keys sampled as normal maps
        self.graph_defaults = {}    # "P: name" / "V: name" -> the graph's default

    # ------------------------------------------------------------ plumbing
    @property
    def tr(self):
        return self.h[0]

    def current(self):
        return self.h[0]

    def set_current(self, tr):
        self.h[0] = tr

    def once(self, key, make):
        k = (self.tr.tree.as_pointer(), key)
        if k not in self._once:
            self._once[k] = make()
        return self._once[k]

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def _ue(self, v, scale=1.0):
        """A Blender vector in UE space (Y mirrored), times `scale`."""
        return self.tr.vmath('MULTIPLY', v, self.tr.const((scale, -scale, scale), 3), out_w=3)

    def _geo(self):
        return self.once("geo", lambda: self.tr.node("ShaderNodeNewGeometry", "geometry"))

    # ------------------------------------------------------------ view and world
    def _incoming(self):
        """Direction from the shaded point towards the camera (Blender axes).

        A particle's material also runs at the vertices (World Position Offset), where the Geometry node's Incoming
        is zero; there it is the camera's view vector, turned into the world and back on itself."""
        if not self.entry.get("particle"):
            return Val(self._geo().outputs["Incoming"], 3)

        def make():
            cam = self.tr.node("ShaderNodeCameraData", "camera data")
            to_world = self.tr.node("ShaderNodeVectorTransform", "view to world", vector_type='VECTOR', convert_from='CAMERA', convert_to='WORLD')
            self.tr.L.new(cam.outputs["View Vector"], to_world.inputs["Vector"])
            away = self.tr.vmath('NORMALIZE', Val(to_world.outputs[0], 3), out_w=3)
            seen = self.tr.vmath('SCALE', away, self.tr.const(-1.0), out_w=3)
            # Cycles evaluates displacement once per mesh without a camera: use the camera direction
            # the plugin keeps in the scene's ["mp_fx_cam_fwd"]
            fwd = self._scene_vector("mp_fx_cam_fwd", "the camera's direction (Cycles)")
            back = self.tr.vmath('SCALE', self.tr.vmath('NORMALIZE', fwd, out_w=3), self.tr.const(-1.0), out_w=3)
            return self._when_cycles(seen, back)
        return self.once("incoming", make)

    def _cycles(self):
        """1 while the scene renders with Cycles (the plugin's ["mp_fx_cycles"]), else 0."""
        return self.once("cycles flag", lambda: Val(self.tr.node(
            "ShaderNodeAttribute", "rendering with Cycles", attribute_type='VIEW_LAYER',
            attribute_name='["mp_fx_cycles"]').outputs["Fac"], 1))

    def _scene_vector(self, name, label):
        return self.once("scene " + name, lambda: Val(self.tr.node(
            "ShaderNodeAttribute", label, attribute_type='VIEW_LAYER', attribute_name='["%s"]' % name).outputs["Vector"], 3))

    def _when_cycles(self, eevee, cycles):
        """eevee, or cycles while the scene renders with Cycles."""
        return self.tr.vmath('ADD', eevee, self.tr.vmath('SCALE', self.tr.vmath('SUBTRACT', cycles, eevee, out_w=3),
                                                          self._cycles(), out_w=3), out_w=3)

    def camera_vector(self):
        return self.once("camvec", lambda: self._ue(self._incoming()))

    def world_position(self, camera_relative=False):
        if self.probe is not None:
            return self.tr.const(self.probe, 3)
        if self.customized_uvs and self.tr.function is not None:
            p = self.tr.function.env_input(VERTEX_POSITION, 'NodeSocketVector', None, "UE's world position (cm)")
        elif self.tr.vertex_stage:
            p = self.once("rest wpos", lambda: self._ue(self._rest("PS_LOCAL_POSITION", 'POINT'), 100.0))
        else:
            p = self.once("wpos", lambda: self._ue(Val(self._geo().outputs["Position"], 3), 100.0))
        return self.tr.vmath('SUBTRACT', p, self.camera_position(), out_w=3) if camera_relative else p

    # UVs the material's vertex shader sets (Translator.customized_uvs)
    customized_uvs = frozenset()

    def _rest(self, name, kind):
        """A mesh attribute of the importer's, object to world: World Position Offset moves Blender's own position and
        normal, in the pixels too, where UE's vertex shader starts from the mesh's."""
        n = self.tr.node("ShaderNodeAttribute", name, attribute_type='GEOMETRY', attribute_name=name)
        return self.tr.blender_transform(Val(n.outputs["Vector"], 3), 'OBJECT', 'WORLD', kind == 'POINT')

    def rest_normal(self):
        return self.once("rest normal", lambda: self.tr.vmath(
            'NORMALIZE', self._ue(self._rest("PS_LOCAL_NORMAL", 'NORMAL')), out_w=3))

    def camera_position(self):
        def make():
            # the camera is where the view ray leaves: P + Incoming * view distance
            cam = self.tr.node("ShaderNodeCameraData", "camera data")
            geo = self._geo()
            ray = self.tr.vmath('SCALE', self._incoming(), Val(cam.outputs["View Distance"], 1), out_w=3)
            at = self.tr.vmath('ADD', Val(geo.outputs["Position"], 3), ray, out_w=3)
            if self.entry.get("particle"):
                # under Cycles, the camera position the plugin keeps in the scene's ["mp_fx_cam_pos"]
                at = self._when_cycles(at, self._scene_vector("mp_fx_cam_pos", "the camera's position (Cycles)"))
            return self._ue(at, 100.0)
        return self.once("campos", make)

    def actor_position(self, camera_relative=False):
        def make():
            n = self.tr.node("ShaderNodeObjectInfo", "object info")
            return self._ue(Val(n.outputs["Location"], 3), 100.0)
        p = self.once("actor", make)
        return self.tr.vmath('SUBTRACT', p, self.camera_position(), out_w=3) if camera_relative else p

    # a material that writes the RVT reads its own output instead (ue_graph.translator.material_attributes)
    writes_rvt = False
    foliage = False     # build.settings' "foliage": only foliage reads the bake (statics.virtual_texture_blends)

    def _rvt(self, position):
        from .rvt import lookup_group
        n = self.tr.node("ShaderNodeGroup", "Runtime Virtual Texture")
        n.node_tree = lookup_group()
        self.tr.link(self.tr.as3(position), n.inputs["Position"])
        return n

    def runtime_virtual_texture(self, out, position):
        """A RuntimeVirtualTextureSample's output out at position (UE cm; None: the pixel's): Base Color from the
        file's baked RVT (rvt.py); None for the outputs it doesn't bake (the translator's stand-ins)."""
        if out != 0 or self.writes_rvt or self.probe is not None:
            return None
        return Val(self._rvt(position or self.world_position()).outputs["Base Color"], 3)

    def virtual_texture_available(self):
        return not self.writes_rvt and self.probe is None

    def virtual_texture_valid(self):
        """1 where the file's RVT is baked under the pixel: a VirtualTextureFeatureSwitch takes its PC branch there."""
        if not self.virtual_texture_available():
            return None
        def make():
            from .ground import ATTR_OFF, attribute
            # Ground Blend Off (per instance) keeps the no-RVT side
            on = self.tr.math('SUBTRACT', self.tr.const(1.0), attribute(self.tr, ATTR_OFF))
            return self.tr.math('MULTIPLY', Val(self._rvt(self.world_position()).outputs["Valid"], 1), on)
        return self.once("rvt valid", make)

    def light_direction(self):
        """Towards the sun: the file's sun group (driven by the scene's sun lamp or a time of day)."""
        return world.sun(self.tr)

    def light_color(self):
        """The sun's colour times strength (UE's DirectionalLightColor), from the sun group."""
        return world.sun(self.tr, "Color")

    def view_luminance(self, direction):
        """The sky along a direction: the file's sky group (a time of day's atmosphere, else a flat colour)."""
        return world.sky(self.tr, direction)

    def sky_light(self, direction, roughness):
        """UE's sky light along a direction (the same sky)."""
        return world.sky(self.tr, direction)

    def aerial_perspective(self, position):
        """UE's SkyAtmosphereAerialPerspective at a point (UE cm): the light the air between camera and point
        scatters in, and how much of the point shows through.

        UE reads a froxel volume; here it is the sky along the way, scattered by the air crossed
        (exponential atmosphere, 8 km scale height: path = H (1 - exp(-d z / H)) / z km):
        in-scattering 1 - exp(-path / 10), transmittance exp(-path / 30)."""
        tr = self.tr
        d = tr.vmath('SUBTRACT', tr.as3(position), self.camera_position(), out_w=3)
        km = tr.binop('DIVIDE', tr.vmath('LENGTH', d, out_w=1), tr.const(1e5))
        dirn = tr.vmath('NORMALIZE', d, out_w=3)
        z = tr.math('MAXIMUM', tr.comps(dirn)[2], tr.const(1e-3))
        path = tr.binop('DIVIDE', tr.binop('MULTIPLY', tr.const(8.0), tr.binop('SUBTRACT', tr.const(1.0), tr.math(
            'EXPONENT', tr.binop('DIVIDE', tr.binop('MULTIPLY', tr.binop('MULTIPLY', km, z), tr.const(-1.0)), tr.const(8.0))))), z)
        path = tr.math('MINIMUM', path, km)
        inscatter = tr.binop('SUBTRACT', tr.const(1.0), tr.math('EXPONENT', tr.binop('DIVIDE', path, tr.const(-10.0))))
        through = tr.math('EXPONENT', tr.binop('DIVIDE', path, tr.const(-30.0)))
        return tr.vmath('SCALE', world.sky(tr, dirn), inscatter, out_w=3), through

    # the game's clock is never near zero, so effects timed from a moment (hit flash, spawn fade:
    # GameTime + the hit time, against Time) are over, as at rest
    TIME_OFFSET = 100.0

    def time(self):
        def make():
            with self.tr.at("Parameters"):
                n = self.tr.node("ShaderNodeValue", "Time (s)")
            fc = n.outputs[0].driver_add("default_value")
            d = fc.driver
            d.type = 'SCRIPTED'
            d.expression = "frame / %g + %g" % (bpy.context.scene.render.fps / bpy.context.scene.render.fps_base, self.TIME_OFFSET)
            from .material_time import follow
            follow(fc)
            return Val(n.outputs[0], 1)
        return self.once("time", make)

    def cloud_sample(self, out):
        return self.tr.const(0.0)

    # ------------------------------------------------------------ mesh
    def uv(self, index):
        if self.entry.get("landscape_world") and index <= 2:
            # a landscape's UVs are its own coordinates (UV0 XY, UV1 XZ, UV2 YZ, in quads): on a mesh a landscape
            # material was put on, the world in 1 m quads, as its LandscapeLayerCoords (Hera V2's colour map reads UV0)
            def quads():
                wp = self.tr.comps(self.world_position(False))
                a, b = ((0, 1), (0, 2), (1, 2))[index]
                return self.tr.combine([self.tr.binop('DIVIDE', wp[a], self.tr.const(100.0)),
                                        self.tr.binop('DIVIDE', wp[b], self.tr.const(100.0))])
            return quads() if self.probe is not None else self.once("landscape uv%d" % index, quads)

        def make():
            n = self.tr.node("ShaderNodeUVMap", "UV%d" % index)
            n.uv_map = "UV%d" % index
            u, v = self.tr.comps(Val(n.outputs[0], 3))[:2]
            # UE's V runs down
            v = self.tr.binop('SUBTRACT', self.tr.const(1.0), v)
            sprite = self.entry.get("sprite") if index == 0 else None
            if sprite and sprite[0] * sprite[1] > 1:
                u, v = self._sub_image(u, v, float(sprite[0]), float(sprite[1]))
            return self.tr.combine([u, v])
        return self.once("uv%d" % index, make)

    def _sub_image(self, u, v, across, down):
        """A sprite's UV0 over a flipbook: the sub-image its particle shows (mp_subimage on the object or,
        failing that, the instance), as UE's sprites carry it."""
        tr = self.tr
        index = tr.math('FLOOR', self._particle_attr("mp_subimage")[2])
        column = tr.math('FLOORED_MODULO', index, tr.const(across))
        row = tr.math('FLOORED_MODULO', tr.math('FLOOR', tr.math('DIVIDE', index, tr.const(across))), tr.const(down))
        return (tr.math('DIVIDE', tr.math('ADD', u, column), tr.const(across)),
                tr.math('DIVIDE', tr.math('ADD', v, row), tr.const(down)))

    def landscape_layer(self, name):
        """Whether a layer is painted on the landscape component this material is built for
        (entry["landscape_layers"]; otherwise a LandscapeLayerSwitch compiles its LayerNotUsed side, as UE does per
        component). Unknown counts as painted; on a mesh a material was put on, every layer but those left out."""
        if self.entry.get("landscape_world"):
            return name not in (self.entry.get("landscape_dropped") or ())
        layers = self.entry.get("landscape_layers")
        return True if layers is None else name in layers

    def landscape_weight(self, name):
        """A landscape layer's weight: the exported landscape's colour layer of that name (a grey weight: its red
        channel); 0 on another mesh or where a component doesn't paint the layer.
        None for a layer the component is known not to paint: it is left out of the blend with its textures,
        as UE compiles each component (the Ch4 jungle landscape's 43 samplers are past Eevee's 32). On a mesh a
        material was put on every layer is read, but those left out (Eevee's limits): one it has no weightmap
        channel for yet still gets a node, so the panel adds it (a feature bringing in a layer)."""
        layers = self.entry.get("landscape_layers")
        if self.entry.get("landscape_world"):
            if name in (self.entry.get("landscape_dropped") or ()):
                return None
        elif layers is not None and name not in layers:
            return None

        return self.once("shown layer " + name, lambda: self.tr.binop(
            'MULTIPLY', self._layer_weight(name), self.shown(landscape_layers.hide_key(name))))

    def shown(self, key):
        """1 - the mesh's custom property `key` (0 without it), as an object attribute: hiding a layer or a biome mask
        (the Landscape tab's eye) zeroes it in the material, the paint left as it is."""
        def make():
            n = self.tr.node("ShaderNodeAttribute", "hidden " + key, attribute_type='OBJECT', attribute_name=key)
            return self.tr.binop('SUBTRACT', self.tr.const(1.0), Val(n.outputs["Fac"], 1))
        return self.once("hidden " + key, make)

    def _layer_weight(self, name):
        # its weightmap's channel (weightmaps), its channel of a packed attribute (landscape_layers: Attribute1's
        # red...), else its own attribute's red
        attribute, channel = (self.entry.get("landscape_channels") or {}).get(name, (name, 0))
        if (image := (self.entry.get("landscape_images") or {}).get(name)) is not None:
            def from_image():
                uv = self.once("weights uv", lambda: self.tr.node("ShaderNodeUVMap", "weightmap UVs", uv_map="mp_weights"))
                n = self.tr.node("ShaderNodeTexImage", "layer " + name, interpolation='Linear', extension='EXTEND')
                n.image = bpy.data.images.get(image[0])
                self.tr.link(Val(uv.outputs["UV"], 3), n.inputs["Vector"])
                return self.tr.comps(Val(n.outputs["Color"], 3))[image[1]]
            return self.once("layer " + name, from_image)

        def make():
            n = self.tr.node("ShaderNodeVertexColor", "layer " + name)
            n.layer_name = attribute
            return self.tr.comps(Val(n.outputs["Color"], 3))[channel]
        return self.once("layer " + name, make)

    def landscape_uv(self, index):
        """A landscape's texture coordinates (UV0: landscape-wide quads, as exported); None on a mesh a landscape
        material was put on, whose own UVs aren't quads (the world in 1 m quads then)."""
        return None if self.entry.get("landscape_world") else self.uv(index)

    def vertex_color(self):
        def make():
            n = self.tr.node("ShaderNodeVertexColor", "COL0")
            n.layer_name = "COL0"
            return Val(n.outputs["Color"], 3), Val(n.outputs["Alpha"], 1)
        return self.once("col0", make)

    def water_depth(self):
        """Water depth under a water surface's pixel, UE cm. At run time it is the water info texture's water height
        minus ground height; here it is the depth a map import bakes onto the surface mesh (mp_water attribute),
        elsewhere the translator's default."""
        tr = self.tr

        def make():
            n = tr.node("ShaderNodeAttribute", "water depth (baked)")
            n.attribute_type = 'GEOMETRY'
            n.attribute_name = WATER_ATTRIBUTE
            metres, known = tr.comps(Val(n.outputs["Vector"], 3))[:2]
            return tr.lerp(tr.const(WATER_DEPTH_DEFAULT), tr.binop('MULTIPLY', metres, tr.const(100.0)), known,
                           label="water depth (cm)")
        return self.once("water depth", make)

    def local_bounds(self):
        """The object's bounding box in UE cm, read from the object (mp_bounds_min / max, set by the import on each
        object its material lands on) so shared function groups hold no object's numbers
        (baked in, every object would need its own copy of every group above). Unmarked: +-1 m."""
        return self.once("local bounds", lambda: self._ue_bounds(*self._object_bounds()))

    def preskinned_bounds(self):
        """UE's PreSkinnedLocalBounds: the mesh's own bounds, for a character part that part's, not the joined
        character's (Merge Armatures); Gummi Team Leader's head divides its height by its own to blend pink into purple.
        Read from a point attribute the import writes on each part (PART_BOUNDS_*), which joining keeps;
        a mesh without it uses the object's bounds."""
        tr = self.tr

        def make():
            olo, ohi = self._object_bounds()
            lo = Val(tr.node("ShaderNodeAttribute", "part bounds min", attribute_type='GEOMETRY', attribute_name=PART_BOUNDS_MIN).outputs["Vector"], 3)
            hi = Val(tr.node("ShaderNodeAttribute", "part bounds max", attribute_type='GEOMETRY', attribute_name=PART_BOUNDS_MAX).outputs["Vector"], 3)
            unmarked = tr.binop('LESS_THAN', tr.vmath('DISTANCE', lo, hi), tr.const(1e-9))
            return self._ue_bounds(tr.lerp(lo, olo, unmarked), tr.lerp(hi, ohi, unmarked))
        return self.once("preskinned bounds", make)

    def _object_bounds(self):
        """The object's marked box (local, Blender metres); unmarked: UE's default +-1 m."""
        tr = self.tr

        def make():
            lo = Val(tr.node("ShaderNodeAttribute", "bounds min", attribute_type='OBJECT', attribute_name=BOUNDS_MIN).outputs["Vector"], 3)
            hi = Val(tr.node("ShaderNodeAttribute", "bounds max", attribute_type='OBJECT', attribute_name=BOUNDS_MAX).outputs["Vector"], 3)
            unmarked = tr.binop('LESS_THAN', tr.vmath('DISTANCE', lo, hi), tr.const(1e-9))
            return (tr.lerp(lo, tr.const((-1.0, -1.0, -1.0), 3), unmarked),
                    tr.lerp(hi, tr.const((1.0, 1.0, 1.0), 3), unmarked))
        return self.once("object bounds", make)

    def _ue_bounds(self, lo, hi):
        """A Blender box (local metres) in UE space, cm (Y mirrored: Blender's top Y is UE's bottom)."""
        tr = self.tr
        lx, ly, lz = tr.comps(lo)
        hx, hy, hz = tr.comps(hi)
        k = tr.const(100.0)
        mn = tr.combine([tr.binop('MULTIPLY', lx, k), tr.binop('MULTIPLY', hy, tr.const(-100.0)), tr.binop('MULTIPLY', lz, k)])
        mx = tr.combine([tr.binop('MULTIPLY', hx, k), tr.binop('MULTIPLY', ly, tr.const(-100.0)), tr.binop('MULTIPLY', hz, k)])
        return mn, mx

    # ------------------------------------------------------------ parameters
    def _at_root(self):
        return self.root is not None and self.tr.tree == self.root and self.tr.function is None

    def _root_input(self, key, label, socket_type, value, width, description):
        """A parameter as an input of the material's group (created once)."""
        if key in self._params:
            return self._params[key][1]
        item = self.root.interface.new_socket(label, description=description, in_out='INPUT', socket_type=socket_type)
        item.default_value = value
        if socket_type == 'NodeSocketFloat':
            item.min_value, item.max_value = -1e9, 1e9
        gi = self.once("parameters", lambda: self.tr.node("NodeGroupInput", "parameters"))
        v = Val(next(s for s in gi.outputs if s.identifier == item.identifier), width)
        self._params[key] = (item, v, value, self.caller or "Material")
        return v

    def root_texture(self, spec, tname, sampler, img, own, address):
        """A texture the material's group samples, as a Closure input of the group (Translator.texture_closure).
        The image node goes in the material's own tree outside the group (build._texture_zones), the input in the
        group's Textures panel. Named for the texture parameter, else the texture."""
        if not self._at_root():
            return None
        if spec in self._textures:
            return self._textures[spec][1]
        taken = {it.name for it in self.root.interface.items_tree if it.item_type == 'SOCKET' and it.in_out == 'INPUT'}
        base = getattr(tname, "param", None) or str(tname).rsplit("/", 1)[-1].split(".")[0] or "Texture"
        name, i = base, 2
        while name in taken:
            name = "%s %d" % (base, i)
            i += 1
        item = self.root.interface.new_socket(name, description="UE texture " + base, in_out='INPUT',
                                              socket_type='NodeSocketClosure')
        gi = self.once("parameters", lambda: self.tr.node("NodeGroupInput", "parameters"))
        sock = next(s for s in gi.outputs if s.identifier == item.identifier)
        self._textures[spec] = (item, sock, (tname, img, own, address))
        return sock

    def finish_parameters(self):
        """Drop unused inputs; textures first in their panel; parameters in panels by function ("Material" first),
        alphabetical within, or one alphabetical list when there is one function and no texture
        (Blender keeps loose inputs above panels). Returns [(identifier, value)] for the group node's sockets."""
        if self.root is None:
            return []
        iface = self.root.interface
        # a tree two envs translated into (a sky dome and its sun) has a group input node each
        linked = {s.identifier for n in self.root.nodes if n.bl_idname == "NodeGroupInput" for s in n.outputs if s.is_linked}
        for key, (item, _v, _value, _panel) in list(self._params.items()):
            if item.identifier not in linked:
                iface.remove(item)
                del self._params[key]
        for spec, (item, _sock, _tex) in list(self._textures.items()):
            if item.identifier not in linked:
                iface.remove(item)
                del self._textures[spec]
        by_panel = {}
        for item, _v, _value, panel in self._params.values():
            by_panel.setdefault(panel, []).append(item)
        order = sorted(by_panel, key=lambda n: (n != "Material", n.lower()))
        if len(order) == 1 and not self._textures:
            for i, item in enumerate(sorted(by_panel[order[0]], key=lambda it: it.name.lower())):
                iface.move(item, i)
        else:
            for name in order:
                # a lone parameter panel opens: its inputs were loose before the textures came
                panel = iface.new_panel(name, default_closed=len(order) > 1)
                self._panels[name] = panel
                for i, item in enumerate(sorted(by_panel[name], key=lambda it: it.name.lower())):
                    iface.move_to_parent(item, panel, i)
        if self._textures:
            panel = iface.new_panel("Textures", default_closed=False)
            for i, (item, _sock, _tex) in enumerate(sorted(self._textures.values(), key=lambda t: t[0].name.lower())):
                iface.move_to_parent(item, panel, i)
            iface.move(panel, 0)
        return [(item.identifier, value) for item, _v, value, _panel in self._params.values()]

    def node_width(self):
        """Wide enough for the longest input name and its value."""
        names = [item.name for item, _v, _value, _panel in self._params.values()] + list(self._panels)
        longest = max((len(n) for n in names), default=10)
        return max(240, min(700, int(7.4 * longest + 110)))

    # Parameters the game drives while playing (hit flash, elimination dissolve) that nothing in Blender plays:
    # built in at the instance's value, so what they would switch on folds away (merge_duplicates: product with 0, mix at 0)
    # An import can ask for some of them as controls (entry "live": the elimination effect drives NewDissolveGradient)
    GAME_DRIVEN = {"HitGlow", "HitGlowOuter", "NewDissolveGradient"}

    def _folded(self, name):
        return name in self.GAME_DRIVEN and name not in (self.entry.get("live") or ())

    def function_key(self):
        """What a function's group is built per, beyond its static switches: the parameters the import fixes
        (folded into every function that reads them), and the game-driven ones it keeps live."""
        return tuple(sorted((self.entry.get("fixed") or {}).items())) + tuple(("live", n) for n in sorted(self.entry.get("live") or ()))

    def scalar(self, name, default):
        if not name:
            # an unnamed parameter ("None" in UE): nothing can set it, so its default stands
            return self.tr.const(float(default or 0.0))
        if self._folded(name):
            return self.tr.const(float(self.entry.get("scalars", {}).get(name, default or 0.0)))
        fixed = self.entry.get("fixed") or {}
        if name in fixed:
            # one the import settles (Rim Light off: baseBrightness 0): a value, not a control
            return self.tr.const(float(fixed[name]))
        v = float(self.entry.get("scalars", {}).get(name, default))
        if self.probe is not None:
            return self.tr.const(v)
        self.graph_defaults.setdefault("P: " + name, float(default or 0.0))
        self._defaults["P: " + name] = v
        fn = self.tr.function
        if fn is not None:
            return fn.env_input("P: " + name, 'NodeSocketFloat', v, "UE scalar parameter " + name)
        if self._at_root():
            return self._root_input("P: " + name, name, 'NodeSocketFloat', v, 1, "UE scalar parameter")

        def make():
            self.reusable = False       # the value is baked into the tree
            with self.tr.at("Parameters"):
                n = self.tr.node("ShaderNodeValue", name)
            n.outputs[0].default_value = v
            return Val(n.outputs[0], 1)
        return self.once("P: " + name, make)

    # vector parameters the game sets while it runs (a blueprint, each frame): no instance
    # holds the value they get. Cyclo's storm core is centred on HeadSocketLocation, the head
    # socket's world position (left at its default: the world origin, the feet)
    RUNTIME_VECTORS = {"HeadSocketLocation"}

    def vector(self, name, rgba):
        if name in self.RUNTIME_VECTORS and name not in self.entry.get("vectors", {}):
            self.note("%s is set by the game at run time: the armature's head stands in" % name)
            return self.tr.head_socket(), self.tr.const(1.0)
        if self._folded(name):
            rgba = tuple(self.entry.get("vectors", {}).get(name, rgba))
        if not name or self._folded(name):
            rgba = tuple(rgba) + (1.0,) * (4 - len(rgba))
            return self.tr.const(tuple(float(x) for x in rgba[:3]), 3), self.tr.const(float(rgba[3]))
        if self.probe is not None:
            rgba = tuple(self.entry.get("vectors", {}).get(name, rgba)) + (1.0,) * (4 - len(rgba))
            return self.tr.const(tuple(float(x) for x in rgba[:3]), 3), self.tr.const(float(rgba[3]))
        self.graph_defaults.setdefault("V: " + name, tuple(float(x) for x in rgba) + (1.0,) * (4 - len(rgba)))
        graph_default = rgba
        rgba = tuple(self.entry.get("vectors", {}).get(name, rgba)) + (1.0,) * (4 - len(rgba))
        self._defaults["V: " + name] = rgba
        alpha = self.tr.const(float(rgba[3]))
        socket = vector_socket(name, graph_default, rgba)
        value = rgba if socket == 'NodeSocketColor' else tuple(rgba[:3])
        fn = self.tr.function
        if fn is not None:
            return fn.env_input("V: " + name, socket, value, "UE vector parameter " + name), alpha
        if self._at_root():
            return (self._root_input("V: " + name, name, socket, value, 3, "UE vector parameter"),
                    self._root_input("A: " + name, name + " (A)", 'NodeSocketFloat', float(rgba[3]), 1,
                                     "UE vector parameter, its alpha"))

        def make():
            self.reusable = False       # the value is baked into the tree
            with self.tr.at("Parameters"):
                n = self.tr.node("ShaderNodeRGB", name)
            n.outputs[0].default_value = rgba
            return Val(n.outputs[0], 3)
        return self.once("V: " + name, make), alpha

    def primitive_data(self, v, index, w):
        """UE's Custom Primitive Data: floats a placed component carries (e.g. a tree's season tint), read from the
        object's mp_cpd<index> properties (a map import sets them, with mp_cpd = 1), or the instance's attributes of
        the same names where geometry nodes instance it (a building ISM's instances, see instances.py).

        An object without them keeps the material's own value `v`, and so does an index past the array the component
        carries (mp_cpd_n floats; UE starts a primitive's data from the parameters' defaults). An object imported
        before mp_cpd_n existed reads 0 there and keeps covering them all."""
        tr = self.tr

        def attr(name):
            def make():
                with tr.at("Parameters"):
                    n = tr.node("ShaderNodeAttribute", name)
                n.attribute_type = 'INSTANCER'     # the instance's attribute, else the object's own property
                n.attribute_name = name
                return Val(n.outputs["Fac"], 1)
            return self.once("attr " + name, make)
        flag = attr("mp_cpd")
        # indices this read touches that the object's array covers
        count = attr("mp_cpd_n")
        last = index if w == 1 else index + 2
        covered = tr.math('MAXIMUM', tr.math('GREATER_THAN', count, tr.const(float(last) + 0.5)),
                          tr.math('LESS_THAN', count, tr.const(0.5)))
        flag = tr.math('MULTIPLY', flag, covered)
        if w == 1:
            data = attr("mp_cpd%d" % index)
            if self.entry.get("builds") and index in (construction.PHASE, construction.NORMALIZED):
                built = tr.math('MULTIPLY', attr(construction.BUILD), tr.const(0.01))
                if index == construction.PHASE:
                    built = tr.math('MULTIPLY', built, attr("mp_cpd0"))
                data = tr.math('ADD', data, built)
            return tr.math('ADD', v, tr.math('MULTIPLY', tr.math('SUBTRACT', data, v), flag))
        data = tr.combine([attr("mp_cpd%d" % (index + i)) for i in range(3)])
        return tr.vmath('ADD', v, tr.vmath('SCALE', tr.vmath('SUBTRACT', data, v, out_w=3), flag, out_w=3), out_w=3)

    def _particle_attr(self, name):
        """A particle's value (four floats) as (rgb, alpha, scalar) sockets: the instance attribute where geometry
        nodes instance the object (a replayed effect's particles), else the object's own property.
        For a ribbon the values run along it as a mesh attribute."""
        tr = self.tr

        def make():
            with tr.at("Parameters"):
                n = tr.node("ShaderNodeAttribute", name)
            n.attribute_type = 'GEOMETRY' if self.entry.get("ribbon") else 'INSTANCER'
            n.attribute_name = name
            return Val(n.outputs["Color"], 3), Val(n.outputs["Alpha"], 1), Val(n.outputs["Fac"], 1)
        return self.once("attr4 " + name, make)

    def particle_color(self):
        """UE's Particle Color: what a particle system gives each particle. An effect's objects carry it as
        mp_particle_color (four floats), used where mp_particle is 1; anything else is white and opaque,
        like a mesh outside a particle system."""
        tr = self.tr
        rgb, alpha, _ = self._particle_attr("mp_particle_color")
        flag = self._particle_attr("mp_particle")[2]
        white = tr.const((1.0, 1.0, 1.0), 3)
        one = tr.const(1.0)
        return (tr.vmath('ADD', white, tr.vmath('SCALE', tr.vmath('SUBTRACT', rgb, white, out_w=3), flag, out_w=3), out_w=3),
                tr.math('ADD', one, tr.math('MULTIPLY', tr.math('SUBTRACT', alpha, one), flag)))

    def particle_time(self):
        """UE's Particle Relative Time: a particle's age over its lifetime (mp_age; 0 where there is none)."""
        return self._particle_attr("mp_age")[2]

    def particle_speed(self):
        """UE's Particle Speed: how fast a particle moves (mp_velocity's length; 0 where there is none)."""
        return self.tr.vmath('LENGTH', self._particle_attr("mp_velocity")[0], out_w=1)

    def depth_behind(self):
        """For UE's DepthFade and SceneDepth: how far the surface behind this pixel is along the view ray (UE cm)
        and whether there is one. Uses Blender's Raycast node from the shading point away from the camera
        (in EEVEE against the screen depth; a blended surface leaves that to what is behind).
        None for an opaque or masked material, which is that surface itself."""
        asset, over = self.entry.get("asset") or {}, self.entry.get("overrides") or {}
        blend = str(over.get("BlendMode", asset.get("BlendMode", "")) or "")
        if not blend or "Opaque" in blend or "Masked" in blend:
            return None
        tr = self.tr

        def make():
            with tr.at("Parameters"):
                away = tr.node("ShaderNodeVectorMath", "away from the camera", operation='SCALE')
                away.inputs["Scale"].default_value = -1.0
                tr.L.new(self._geo().outputs["Incoming"], away.inputs[0])
                ray = tr.node("ShaderNodeRaycast", "the surface behind")
                tr.L.new(self._geo().outputs["Position"], ray.inputs["Position"])
                tr.L.new(away.outputs[0], ray.inputs["Direction"])
                ray.inputs["Length"].default_value = 100.0
                hit = Val(ray.outputs["Is Hit"], 1)
                if self.entry.get("particle"):
                    # Cycles' Raycast also hits other particles (EEVEE's reads the screen depth, which blended
                    # surfaces leave to what is behind), so there is no surface behind; the plugin keeps the
                    # scene's ["mp_fx_cycles"] at 1 while rendering with Cycles
                    hit = tr.math('MULTIPLY', hit, tr.math('SUBTRACT', tr.const(1.0), self._cycles()))
            return (tr.math('MULTIPLY', Val(ray.outputs["Hit Distance"], 1), tr.const(100.0)), hit)
        return self.once("raycast behind", make)

    def decal_fade(self):
        """UE's Decal Lifetime Opacity on an effect's decal: its particle's DecalFade (mp_decal_fade;
        1 for the still piece). None for anything else."""
        if not self.entry.get("particle"):
            return None
        return self._particle_attr("mp_decal_fade")[2]

    def particle_random(self):
        """UE's Particle Random: a particle's random number, constant for its life (mp_random; an instance's
        index changes as particles die). None for anything else."""
        if not self.entry.get("particle"):
            return None
        return self._particle_attr("mp_random")[2]

    def particle_rotation(self):
        """UE's Particle Sprite Rotation: a sprite's turn in radians and degrees (mp_spin, which runs the Blender
        way round; 0 where there is none)."""
        tr = self.tr
        turn = tr.math('MULTIPLY', self._particle_attr("mp_spin")[2], tr.const(-1.0))
        return tr.combine([turn, tr.math('MULTIPLY', turn, tr.const(57.29577951308232))])

    def particle_direction(self):
        """UE's Particle Direction: the way a particle moves, in UE axes (mp_velocity is in Blender axes;
        0 where there is none)."""
        tr = self.tr
        ue = tr.vmath('MULTIPLY', self._particle_attr("mp_velocity")[0], tr.const((1.0, -1.0, 1.0), 3), out_w=3)
        return tr.vmath('NORMALIZE', ue, out_w=3)

    def particle_size(self):
        """UE's Particle Size: a sprite's width and height (mp_size; 1 m where there is none)."""
        tr = self.tr
        x, y = tr.comps(self._particle_attr("mp_size")[0])[:2]
        has = tr.math('GREATER_THAN', tr.math('ADD', x, y), tr.const(0.0))
        usual = tr.const(100.0)
        return tr.combine([tr.math('ADD', usual, tr.math('MULTIPLY', tr.math('SUBTRACT', v, usual), has)) for v in (x, y)])

    def particle_radius(self, object_radius):
        """UE's Particle Radius: a sprite's is half its larger side (mp_size), at least 0.001 as UE clamps it;
        a particle without a size (a mesh's) and anything else take the object's. None off an effect."""
        if not self.entry.get("particle"):
            return None
        tr = self.tr
        x, y = tr.comps(self._particle_attr("mp_size")[0])[:2]
        sprite = tr.math('MAXIMUM', tr.math('MULTIPLY', tr.math('MAXIMUM', x, y), tr.const(0.5)), tr.const(0.001))
        has = tr.math('GREATER_THAN', tr.math('ADD', x, y), tr.const(0.0))
        other = object_radius()
        return tr.math('ADD', other, tr.math('MULTIPLY', tr.math('SUBTRACT', sprite, other), has))

    def dynamic_parameter(self, index, default=None):
        """UE's Dynamic Parameter <index>: four floats a particle system sets per particle, from mp_dynamic<index>
        where mp_dynamic (four flags, one per parameter) says the effect sets it; the expression's default elsewhere."""
        if default is None:
            return None
        tr = self.tr
        rgb, alpha, _ = self._particle_attr("mp_dynamic%d" % index)
        flags = self._particle_attr("mp_dynamic")
        flag = tr.comps(flags[0])[index] if index < 3 else flags[1]
        d3 = tr.mask(default, [0, 1, 2])
        da = default.a if default.a is not None else tr.const(1.0)
        out = tr.vmath('ADD', d3, tr.vmath('SCALE', tr.vmath('SUBTRACT', rgb, d3, out_w=3), flag, out_w=3), out_w=3)
        return Val(out.s, 4, tr.math('ADD', da, tr.math('MULTIPLY', tr.math('SUBTRACT', alpha, da), flag)))

    def instance_data(self, v, index, w):
        """UE's PerInstanceCustomData: an instanced mesh's own floats, from the instance's mp_pic<index> attributes
        (a map's instanced mesh as points, see instances.py), else the object's properties of the same names.
        The material's default `v` is used where the instance has fewer than index + w of them
        (mp_pic holds the count, 0 on other objects), as UE reads past NumCustomDataFloats."""
        tr = self.tr

        def attr(name):
            def make():
                with tr.at("Parameters"):
                    n = tr.node("ShaderNodeAttribute", name)
                n.attribute_type = 'INSTANCER'     # the instance's attribute, else the object's own property
                n.attribute_name = name
                return Val(n.outputs["Fac"], 1)
            return self.once("attr " + name, make)
        has = tr.math('GREATER_THAN', attr("mp_pic"), tr.const(float(index + w - 1) + 0.5))
        if w == 1:
            data = attr("mp_pic%d" % index)
            return tr.math('ADD', v, tr.math('MULTIPLY', tr.math('SUBTRACT', data, v), has))
        data = tr.combine([attr("mp_pic%d" % (index + i)) for i in range(w)])
        return tr.vmath('ADD', v, tr.vmath('SCALE', tr.vmath('SUBTRACT', data, v, out_w=w), has, out_w=w), out_w=w)

    def view_size(self):
        """The render size, kept current by world.view_group's drivers."""
        return self.once("view size", lambda: world.view(self.tr, "View Size"))

    def view_property(self, name):
        """The camera's field of view, kept current by world.view_group; None: the translator's own."""
        if name == "TanHalfFieldOfView":
            return self.once("tan half fov", lambda: world.view(self.tr, "Tan Half FOV"))
        if name == "FieldOfView":
            def make():
                tx, ty = self.tr.comps(self.view_property("TanHalfFieldOfView"))[:2]
                return self.tr.combine([self.tr.binop('MULTIPLY', self.tr.math('ARCTANGENT', tx), self.tr.const(2.0)),
                                        self.tr.binop('MULTIPLY', self.tr.math('ARCTANGENT', ty), self.tr.const(2.0))])
            return self.once("fov", make)
        if name in ("ViewSize", "BufferSize"):
            return self.view_size()
        return None

    def normal_mode(self):
        """(whether the Normal is lit, whether it is in tangent space). UE compiles an unlit material's Normal out
        (its PixelNormalWS is the vertex normal)."""
        asset, over = self.entry.get("asset") or {}, self.entry.get("overrides") or {}
        shading = str(over.get("ShadingModel", asset.get("ShadingModel")) or "").split("::")[-1]
        return shading != "MSM_Unlit", bool(asset.get("bTangentSpaceNormal", True))

    def group_input(self, key):
        """A function group's parameter socket, fed from where the group is called."""
        if key == PIXEL_NORMAL:
            return self.tr.pixel_normal()
        if key == VERTEX_POSITION:
            return self.world_position()
        if key == VERTEX_NORMAL:
            return self.tr.vertex_normal()
        if key.startswith(CUSTOMIZED_UV):
            return self.tr.texture_coordinate(int(key[len(CUSTOMIZED_UV):]))
        if key.startswith("P: "):
            return self.scalar(key[3:], self._defaults.get(key, 0.0))
        if key.startswith("V: "):
            return self.vector(key[3:], self._defaults.get(key, (0.0, 0.0, 0.0, 1.0)))[0]
        return self.tr.const(0.0)

    def static_switch(self, name, default):
        return bool(self.entry.get("switches", {}).get(name, default))

    def static_mask(self, name, default):
        """The instance chain's mask, or None if it states none."""
        m = self.entry.get("masks", {}).get(name)
        return tuple(m) if m else None

    def guess_mask(self, name, default, v):
        """Guess a channel mask the instance doesn't state (UE 5 keeps the choice in editor-only data, missing from
        the game files). If the default channel is empty in the one texture behind it and another channel isn't,
        the artist picked that one (Dark Shield's cube mask: R empty, G painted)."""
        name = name or "(unnamed)"
        on = [i for i, b in enumerate(default[:3]) if b]
        sock = getattr(v, "s", None) if v is not None and not v.const else None
        # UV-offset masks shift an effect rather than place it: never guess
        if len(on) != 1 or not hasattr(sock, "node") or "offset" in name.lower():
            return None
        images = self._images_upstream(sock)
        if len(images) != 1:
            return None
        # from here the choice depends on the texture's pixels, so another instance may differ
        self.reusable = False
        means = self._channel_means(images[0])
        if means is None or means[on[0]] > 0.003:
            return None
        best = max(range(3), key=lambda i: means[i])
        if means[best] < 0.02:
            return None
        # one painted channel places one effect: the first mask reaching it takes it
        # (another one left on its empty default channel was likely unused)
        claim = (images[0].name, best)
        if self._claimed.setdefault(claim, name) != name:
            return None
        self.note("channel mask %s: the instance's choice isn't in cooked data; %s is empty in %s, %s used" % (
            name.strip(), "RGB"[on[0]], images[0].name, "RGB"[best]))
        return tuple(i == best for i in range(4))

    @staticmethod
    def _images_upstream(sock, limit=400):
        """The images a socket's value comes from, within its tree."""
        seen, found, todo = set(), [], [sock.node]
        while todo and len(seen) < limit:
            n = todo.pop()
            if n.name in seen:
                continue
            seen.add(n.name)
            if n.bl_idname == "ShaderNodeTexImage" and n.image is not None:
                if n.image not in found:
                    found.append(n.image)
                continue
            img = bpy.data.images.get(n.get("mp_image", "")) if n.bl_idname == "NodeEvaluateClosure" else None
            if img is not None:
                # a texture read through its closure (Translator.sample_node)
                if img not in found:
                    found.append(img)
                continue
            for i in n.inputs:
                for l in i.links:
                    todo.append(l.from_node)
        return found

    _means = {}

    @classmethod
    def _channel_means(cls, img):
        """R, G, B coverage of an image (a sparse sample), cached."""
        if img.name not in cls._means:
            try:
                import numpy as np
                px = np.empty(len(img.pixels), dtype=np.float32)
                img.pixels.foreach_get(px)
                cls._means[img.name] = tuple(float(x) for x in px.reshape(-1, 4)[::7, :3].mean(axis=0))
            except Exception:
                cls._means[img.name] = None
        return cls._means[img.name]

    def texture_parameter(self, name, default):
        key = self.entry.get("textures", {}).get(name, default)
        self.tex_params.setdefault(key, set()).add(name)
        self.tex_default.setdefault(name, default)
        return key

    def _in_night_tint(self):
        """Whether what's being built is inside the anime shader's MF_TODColorAdjustment (group or inlined)."""
        return section_name("MF_TODColorAdjustment") in (self.tr.section or ())

    def collection(self, name, path=None):
        """A material parameter collection's value for `name`, through the file's group for that collection
        (a time of day makes it follow its hour where its day sequence keys the value)."""
        if not path:
            self.note("collection parameter %s without its collection: 0" % name)
            return self.tr.const(0.0)
        c = self.app.collection(path)
        for kind in ("scalars", "vectors"):
            if name in c.get(kind, {}):
                default = float(c[kind][name]) if kind == "scalars" else tuple(c[kind][name])
                default = world.NO_PLAYER.get(name, default)
                # Without a time of day in the file a collection only holds its defaults (the sun's direction
                # aside: it follows the scene's lamp). They are folded in as values so what reads them folds
                # away too (a character's TODColor Adjustment, Scalar Time of Day).
                if name not in world.LIVE and not world.has_day():
                    # the anime skins' night tint stays live: the sky add-on's hour and lamp drive it
                    if name in world.NIGHT_READS and self._in_night_tint():
                        return world.night(self.tr, name)
                    return self.tr.const(default)
                return world.collection(self.tr, path, name, default)
        self.note("collection %s has no %s: 0" % (path.split("/")[-1], name))
        return self.tr.const(0.0)

    # ------------------------------------------------------------ assets
    def function(self, name, objpath=None):
        return self.app.graph(objpath or name)

    def special_function(self, name, inputs):
        return None

    def _record(self, key):
        if not key:     # a texture parameter left unset: nothing to ask the app for
            return None
        try:
            return self.app.texture(key)
        except Exception as e:
            self.note("texture %s: %s" % (key.split("/")[-1], e))
            return None

    def _image(self, key, rec, data=None):
        if key in self._images:
            return self._images[key]
        img = None
        if rec is not None:
            img = _load(rec["File"], int(rec.get("Width") or 0), int(rec.get("Height") or 0))
            short = key.rsplit("/", 1)[-1].split(".")[0]
            if not img.name.startswith(short):
                img.name = short
            srgb = rec.get("Srgb") and not rec.get("Hdr")
            if data is not None:
                srgb = srgb and data != "normal"
            space = COLORSPACE_SRGB if srgb else COLORSPACE_DATA
            try:
                # setting it, even to its current value, makes Blender refresh the image
                if img.colorspace_settings.name != space:
                    img.colorspace_settings.name = space
            except TypeError:
                pass
            # UE reads alpha as its own channel; Blender's default (straight alpha, premultiplied inside)
            # loses a texel's colour where alpha is 0 (the LEGO colour LUT, alpha = metallic, 0 for nearly
            # all colours, read black)
            if img.alpha_mode != 'CHANNEL_PACKED':
                img.alpha_mode = 'CHANNEL_PACKED'
            if "Cap" in rec:        # one image per texture in the scene, the largest (texture_sizes)
                from .texture_sizes import adopt
                img["mp_path"] = key
                adopt(self.app, img, key, rec["Cap"])
        if img is None:
            img = own(bpy.data.images.get("MP missing") or bpy.data.images.new("MP missing", 4, 4))
        self._images[key] = img
        return img

    def texture(self, key, sampler):
        normal = "Normal" in str(sampler)
        if normal:
            self.tex_normal.add(key)
        slices = self._slices(key)
        if slices:
            return slices[0]
        return self._image(key, self._record(key), "normal" if normal else None)

    # a skinned mesh's importer turns on Object.add_rest_position_attribute: the "rest_position" attribute holds
    # its vertices before the armature (and shape keys) moved them
    REST_POSITION = "rest_position"

    def local_position(self):
        """UE's LocalPosition and PreSkinnedPosition. On a skinned mesh both are the vertex in the reference pose
        (the GPU skin vertex factory's unskinned position; LEGO face print masks, saturate(position + 0.5),
        stay on the head while the figure sits or leans), read from the "rest_position" attribute the importer keeps.
        Elsewhere (static mesh, object imported without it) it is the object-space position."""
        tr = self.tr

        def make():
            tc = tr.shared("texcoord", lambda: tr.node("ShaderNodeTexCoord", "texture coordinate"))
            local = tr.from_blender(Val(tc.outputs["Object"], 3), point=True)
            n = tr.node("ShaderNodeAttribute", "rest position")
            n.attribute_type = 'GEOMETRY'
            n.attribute_name = self.REST_POSITION
            raw = Val(n.outputs["Vector"], 3)
            has = tr.binop('GREATER_THAN', tr.vmath('LENGTH', raw), tr.const(1e-9), label="has rest position")
            return tr.lerp(local, tr.from_blender(raw, point=True), has, label="local position (reference pose)")
        return self.once("local position", make)

    def preskinned_position(self):
        return self.local_position()

    def texture_address(self, key):
        """UE's texture addressing per axis (app record: AddressX, AddressY)."""
        rec = self._record(key)
        if not rec:
            return ("Wrap", "Wrap")
        return (rec.get("AddressX") or "Wrap", rec.get("AddressY") or "Wrap")

    def texture_nearest(self, key):
        """Whether UE samples the texture unfiltered (app record: Filter TF_Nearest)."""
        rec = self._record(key)
        return bool(rec and rec.get("Nearest"))

    def cube(self, key):
        self.reusable = False
        self.note("cube texture %s read as a flat image" % key.split("/")[-1])
        return self._image(key, self._record(key))

    def volume(self, key):
        self.reusable = False
        if display_lut.is_game_lut(key):
            return display_lut.image(), display_lut.SIZE, display_lut.SIZE
        rec = self._record(key)
        img = self._image(key, rec)
        if rec is None:
            return img, 1, 1
        return img, int(rec.get("Width", 1)), int(rec.get("Depth", 1))

    def texture_slices(self, key, sampler):
        slices = self._slices(key)
        if slices:
            self.reusable = False       # every slice is baked in; build_like swaps one image per node
        return slices

    def _slices(self, key):
        """A texture array: the app exports a stack of slices (slice 0 on top); each becomes its own image. Slice 0
        takes the texture's name: sampled as a plain texture (and found by name, as biome maps do) an array is it."""
        rec = self._record(key)
        if rec is None or rec.get("Kind") != "array" or int(rec.get("Depth", 1)) < 2:
            return None
        if ("slices", key) in self._images:
            return self._images[("slices", key)]
        short = key.split("/")[-1].split(".")[0]
        stack = self._image(key, rec)
        stack.name = short + " (stack)"
        w, h = stack.size
        depth = int(rec["Depth"])
        sh = h // depth
        px = list(stack.pixels[:])
        out = []
        for i in range(depth):
            name = short if i == 0 else "%s [%d]" % (short, i)
            img = bpy.data.images.get(name)
            if img is None or tuple(img.size) != (w, sh):
                img = own(bpy.data.images.new(name, w, sh, alpha=True, float_buffer=stack.is_float))
            img.alpha_mode = 'CHANNEL_PACKED'     # alpha is data, as in UE (see _image)
            # before the pixels: a colour space change regenerates a generated image's buffer (blank)
            img.colorspace_settings.name = stack.colorspace_settings.name
            # Blender's pixel rows run bottom up, so slice 0 (the top) is the last rows
            top = h - (i + 1) * sh
            img.pixels[:] = px[top * w * 4:(top + sh) * w * 4]
            img.pack()
            out.append(img)
        self._images[("slices", key)] = out
        return out
