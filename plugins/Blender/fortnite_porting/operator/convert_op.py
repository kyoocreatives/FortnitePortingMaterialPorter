"""Convert FP-imported materials to the fork's exact materials.

A Bridge import's preview (material_porter.bridge_import) keeps its game path and values: it becomes exact as is.
An FP material keeps only its asset name ("OriginalName"). The app bridge finds assets by that
name (find-materials) and material_porter.hook.build_exact builds the exact material, which
takes over the FP material's slots. If two assets share the name, the one whose textures the
FP material shows wins. Style overrides FP applied (colour swaps, building texture data) are
not stored on the FP material, so the exact one uses the asset's own values.
"""
import re
import types

import bpy

from ..material_porter import bridge_import, build, effects, hook
from ..material_porter.app_client import AppClient, AppError
from . import menus

# Names per find-materials request (they go in the URL).
CHUNK = 40
# armature data keys of the rigs the add-on builds (and Tasty's)
RIGGED = ("is_creature_rig", "is_vehicle_rig", "is_lego_rig", "is_tasty", "fpmp_official_rig")


def _asset_name(mat):
    """Asset name: "OriginalName", else the Blender name minus FP's style hash and the .001 suffix."""
    return mat.get("OriginalName") or re.sub(r"(_[0-9a-f]{8})?(\.\d{3})?$", "", mat.name)


def _from_fp(mat):
    """True for FP materials: they carry Hash/OriginalName; older imports only have UE-style names."""
    return "Hash" in mat or "OriginalName" in mat or re.match(r"(M|MI|MM|MAT|MIC)_", mat.name) is not None


def _image_names(mat):
    """Lowercase texture names of the images the material shows."""
    names = set()
    if not mat.node_tree:
        return names
    todo, seen = [mat.node_tree], set()
    while todo:
        tree = todo.pop()
        if tree.name in seen:
            continue
        seen.add(tree.name)
        for n in tree.nodes:
            if n.type == 'TEX_IMAGE' and n.image:
                names.add(re.sub(r"(\.\d{3})?(\.[a-z]{3,4})?$", "", n.image.name, flags=re.I).lower())
            elif n.type == 'GROUP' and n.node_tree and not n.node_tree.name.startswith("FPv4"):
                todo.append(n.node_tree)
    return names


def _pick(app, mat, paths):
    """The candidate sharing the most textures with the FP material (first on a tie)."""
    if len(paths) == 1:
        return paths[0]
    shown = _image_names(mat)
    best, score = paths[0], -1
    for path in paths:
        try:
            textures = (app.get("material", path).get("textures") or {}).values()
        except AppError:
            continue
        s = sum(1 for t in textures if t.split("/")[-1].split(".")[0].lower() in shown)
        if s > score:
            best, score = path, s
    return best


def _effect_root(obj):
    """The replayable effect the object is part of, found from its keys and parents only (no scene walk), or None."""
    if obj is None or obj.get(effects.KEY) is None:
        return None
    from ..material_porter.effect_replay import KEY_PROGRAM, KEY_ROOT
    at = obj.get(KEY_ROOT) if obj.get(effects.KEY) == "Particles" else obj
    while at is not None and at.get(effects.KEY) != "System":
        at = at.parent
    return at if at is not None and at.get(KEY_PROGRAM) else None


def _effect_roots(obj):
    """The replayable effects the object is part of, else the ones it holds (a pickaxe's trail), with no scene walk."""
    from ..material_porter import effect_replay
    root = _effect_root(obj)
    return [root] if root is not None else effect_replay.held(obj)


def _plain_armature(cls, context):
    """The active armature when it has no rig yet and its data can change, else None (with the poll's message)."""
    obj = context.active_object
    if obj is None or obj.type != 'ARMATURE':
        cls.poll_message_set("Select an armature")
        return None
    if not obj.data.is_editable:
        cls.poll_message_set("The armature's data is linked: make it local first")
        return None
    if any(obj.data.get(k) for k in RIGGED):
        cls.poll_message_set("The armature has a rig already")
        return None
    return obj


def _has_wheels(obj):
    """Wheel bones by the vehicle rig's names (tire, wheel_disc, rot_road_wheel...)."""
    from ..processing.context import vehicle_rig as v
    return any(v.SPIN.search(n) or (v.WHEELISH.search(n) and not v.NOT_A_WHEEL.search(n)) for n in obj.data.bones.keys())


def _is_creature(obj):
    """A skeleton no other rig fits: not humanoid (the official rig's), a LEGO figure's or a vehicle's."""
    from ..processing.context import lego_rig, official_rig
    return len(obj.data.bones) > 0 and not official_rig.fits(obj) and not lego_rig.fits(obj) and not _has_wheels(obj)


class FPMP_OT_ConvertExact(bpy.types.Operator):
    """Rebuild the FP materials of these objects as the fork's exact materials (the FP app must be running)"""
    bl_idname = "fpmp.convert_exact"
    bl_label = "Convert to Exact Materials"
    bl_options = {'REGISTER', 'UNDO'}

    scope: bpy.props.EnumProperty(
        name="Objects",
        items=[('SELECTED', "Selected", "The selected objects' materials"),
               ('SCENE', "Scene", "Every object's materials in the scene")],
        default='SELECTED')
    rim_light: bpy.props.BoolProperty(
        name="Rim Light", default=False,
        description="Keep the rim light of Fortnite's character materials (as the Blender export setting)")

    @classmethod
    def poll(cls, context):
        if bpy.app.version < (5, 0, 0):
            cls.poll_message_set("Exact materials need Blender 5.0 or newer")
            return False
        return context.mode == 'OBJECT'

    def execute(self, context):
        objects = context.selected_objects if self.scope == 'SELECTED' else context.scene.objects
        # FP material -> its (object, slot index) users
        slots = {}
        for obj in objects:
            for i, slot in enumerate(getattr(obj, "material_slots", [])):
                mat = slot.material
                if mat is None or (build.KEY_PATH in mat and not mat.get(bridge_import.KEY_BRIDGE)) or not _from_fp(mat):
                    continue
                slots.setdefault(mat, []).append((obj, i))
        if not slots:
            self.report({'INFO'}, "No FP materials here (they are exact already, or not FortnitePorting's)")
            return {'CANCELLED'}

        app = AppClient(hook.URL)
        names = sorted({_asset_name(m) for m in slots if not m.get(bridge_import.KEY_BRIDGE)})
        found = {}
        try:
            for k in range(0, len(names), CHUNK):
                found.update(app.get("find-materials", ",".join(names[k:k + CHUNK])))
        except AppError as e:
            self.report({'ERROR'}, "The FP app isn't answering: open FortnitePorting MP and load the game (%s)" % e)
            return {'CANCELLED'}

        # One import session: with many materials the build lays out lazily, as for a world.
        job = types.SimpleNamespace(options={"RimLight": self.rim_light},
                                    type=types.SimpleNamespace(name="WORLD" if len(slots) > 20 else "MESH"))
        converted, missing, failed = 0, [], []
        wm = context.window_manager
        wm.progress_begin(0, len(slots))
        for n, (mat, users) in enumerate(slots.items()):
            wm.progress_update(n)
            name = _asset_name(mat)
            if mat.get(bridge_import.KEY_BRIDGE):
                data = {"Path": mat[build.KEY_PATH], "Name": name, "MPValues": bridge_import.material_values(mat)}
            else:
                paths = found.get(name) or []
                if not paths:
                    missing.append(name)
                    continue
                data = {"Path": _pick(app, mat, paths), "Name": name}
            exact = hook.build_exact(job, data, obj=users[0][0])
            if exact is None:
                failed.append(name)
                continue
            for key in ("Hash", "OriginalName"):
                if key in mat:
                    exact[key] = mat[key]
            exact["MPRimLight"] = self.rim_light
            for obj, i in users:
                obj.material_slots[i].material = exact
            converted += 1
        wm.progress_end()

        msg = "%d material%s converted" % (converted, "" if converted == 1 else "s")
        if missing:
            msg += "; %d not found in the game (%s)" % (len(missing), ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else ""))
        if failed:
            msg += "; %d not built, kept as FP's (see the log: %s)" % (len(failed), ", ".join(failed[:5]) + (" ..." if len(failed) > 5 else ""))
        self.report({'WARNING'} if missing or failed else {'INFO'}, msg)
        return {'FINISHED'}


class FPMP_OT_RemoveWrap(bpy.types.Operator):
    """Take the wrap off the selected objects' materials (the one picked on the asset's page in the
    app, or a weapon's own), with the FP app open"""
    bl_idname = "fpmp.remove_wrap"
    bl_label = "Remove Wrap"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not context.selected_objects:
            cls.poll_message_set("Select the wrapped objects")
            return False
        return context.mode == 'OBJECT'

    def execute(self, context):
        from ..material_porter import wrap
        job = types.SimpleNamespace(options={'RimLight': False}, type=types.SimpleNamespace(name='MESH'))
        materials, objects, _ = wrap.lay(job, wrap.targets(context), None)
        if materials == 0:
            self.report({'INFO'}, "No wrapped materials on the selection")
            return {'CANCELLED'}
        self.report({'INFO'}, "Wrap removed from %d material(s) on %d object(s)" % (materials, objects))
        return {'FINISHED'}


class FPMP_OT_ReplayEffect(bpy.types.Operator):
    """Replay the selected particle effects over the scene's frame range, with their User properties.
    With an armature selected too, the effects are put on it first: they read its bones and sockets,
    and follow its animation (a contrail on a character, a trail on a swinging pickaxe)"""
    bl_idname = "fpmp.replay_effect"
    bl_label = "Replay Effect"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        if not _effect_roots(context.active_object) and not any(_effect_roots(o) for o in context.selected_objects):
            cls.poll_message_set("Select an imported effect (its empty, anything under it, or what holds it)")
            return False
        return True

    def execute(self, context):
        from ..material_porter import effect_replay
        roots = effect_replay.roots(context.selected_objects)
        if not roots:
            self.report({'INFO'}, "Select an imported effect (its empty, or anything under it)")
            return {'CANCELLED'}
        rigs = [o for o in context.selected_objects if o.type == 'ARMATURE']
        rig = context.active_object if context.active_object in rigs else rigs[0] if len(rigs) == 1 else None
        for root in roots:
            if rig is not None and effect_replay.rig_of(root) is not rig:
                effect_replay.attach(root, rig)
            for line in effect_replay.play(root):
                self.report({'INFO'}, line)
        return {'FINISHED'}


class FPMP_OT_CreatureRig(bpy.types.Operator):
    """Give the selected armature a creature rig: IK legs (a foot control and a knee pole each), FK spine,
    tail, head and the rest, read from its skeleton (a wolf's, a chicken's, a raptor's...)"""
    bl_idname = "fpmp.creature_rig"
    bl_label = "Rig Creature"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = _plain_armature(cls, context)
        if obj is not None and not _is_creature(obj):
            cls.poll_message_set("A humanoid, LEGO figure or vehicle skeleton: use its own rig")
            return False
        return obj is not None

    def execute(self, context):
        from ..processing.context.creature_rig import create
        self.report({'INFO'}, create(context.active_object))
        return {'FINISHED'}


class FPMP_OT_OfficialRig(bpy.types.Operator):
    """Give the selected humanoid armature Fortnite's official rig (FK / IK limbs, the picker's controls), as the
    import does with the Official rig type"""
    bl_idname = "fpmp.official_rig"
    bl_label = "Official Rig"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        from ..processing.context import official_rig
        obj = _plain_armature(cls, context)
        if obj is not None and not official_rig.fits(obj):
            cls.poll_message_set("Not a humanoid skeleton (pelvis, spine, arms, legs)")
            return False
        return obj is not None

    def execute(self, context):
        from ..processing.context import official_rig
        self.report({'INFO'}, official_rig.create(context.active_object))
        return {'FINISHED'}


class FPMP_OT_VehicleRig(bpy.types.Operator):
    """Give the selected armature a vehicle rig: CR_Main places it, CR_Drive moved forward drives it (the
    wheels spin by the distance), CR_Steer turns the front wheels and the steering wheel"""
    bl_idname = "fpmp.vehicle_rig"
    bl_label = "Rig Vehicle"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = _plain_armature(cls, context)
        if obj is not None and not _has_wheels(obj):
            cls.poll_message_set("No wheel bones in this skeleton")
            return False
        return obj is not None

    def execute(self, context):
        from ..processing.context.vehicle_rig import create
        self.report({'INFO'}, create(context.active_object))
        return {'FINISHED'}


class FPMP_OT_LegoRig(bpy.types.Operator):
    """Give the selected LEGO figure's armature a rig: its root a footprint, a plate at the hips, rings on
    the torso and head, dials on the hips and shoulders (legs swing about their hip's axis only)"""
    bl_idname = "fpmp.lego_rig"
    bl_label = "Rig LEGO Figure"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        from ..processing.context import lego_rig
        obj = _plain_armature(cls, context)
        if obj is not None and not lego_rig.fits(obj):
            cls.poll_message_set("Not a LEGO figure's skeleton")
            return False
        return obj is not None

    def execute(self, context):
        from ..processing.context.lego_rig import create
        self.report({'INFO'}, create(context.active_object))
        return {'FINISHED'}


class FPMP_OT_MaterialAnimation(bpy.types.Operator):
    bl_idname = "fpmp.material_animation"
    bl_label = "Animated Materials"
    bl_description = "Play the materials' own animation (panners, flipbooks, pulses), or hold every material on its current look"
    bl_options = {'REGISTER', 'UNDO'}
    on: bpy.props.BoolProperty(default=True)

    def execute(self, context):
        from ..material_porter import material_time
        material_time.set_animated(self.on, context.scene)
        return {'FINISHED'}


class FPMP_OT_RestoreLandscape(bpy.types.Operator):
    """Give a remeshed landscape back what its materials read: the original's UV maps (refitted from position), paint
    layers and materials (select the original, then the remeshed copy last)"""
    bl_idname = "fpmp.restore_landscape"
    bl_label = "Restore Landscape Data"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        active = context.active_object
        return (active is not None and active.type == 'MESH'
                and any(o is not active and o.type == 'MESH' and o.get("mp_landscape") for o in context.selected_objects))

    def execute(self, context):
        from ..material_porter import landscape_detail
        target = context.active_object
        source = next(o for o in context.selected_objects if o is not target and o.type == 'MESH' and o.get("mp_landscape"))
        done = landscape_detail.restore(target, source)
        self.report({'INFO'}, "%s: %d UV maps and %d paint layers from %s" % (target.name, len(done["uvs"]), len(done["layers"]), source.name))
        return {'FINISHED'}


class FPMP_OT_BakeRVT(bpy.types.Operator):
    """Bake what the selected landscapes (none selected: all) write to the game's runtime virtual texture, which
    grass and rocks on them read for the ground's colour. Run it again after repainting"""
    bl_idname = "fpmp.bake_rvt"
    bl_label = "Bake Landscape Colour"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        from ..material_porter import rvt
        return any(rvt.writes(o) for o in context.scene.objects)

    def execute(self, context):
        from ..material_porter import rvt
        picked = [o for o in context.selected_objects if rvt.writes(o)]
        done = rvt.bake(picked or None)
        self.report({'INFO'}, "Landscape colour: %d object(s) baked, %d x %d px" % (done["objects"], *done.get("size", (0, 0))))
        return {'FINISHED'}


class FPMP_OT_RoadFromCurve(bpy.types.Operator):
    """Run the selected road segment mesh along the active curve, the way Fortnite's road splines repeat one segment
    (select the segment, then the curve last)"""
    bl_idname = "fpmp.road_from_curve"
    bl_label = "Road from Curve"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        active = context.active_object
        return active is not None and active.type == 'CURVE' and any(o.type == 'MESH' for o in context.selected_objects)

    def execute(self, context):
        from ..material_porter import road
        curve = context.active_object
        segment = next(o for o in context.selected_objects if o.type == 'MESH')
        built = road.road_from_curve(segment, curve)
        for o in context.selected_objects:
            o.select_set(False)
        built.select_set(True)
        context.view_layer.objects.active = built
        self.report({'INFO'}, "%s runs along %s; edit the curve to reshape it" % (segment.name, curve.name))
        return {'FINISHED'}


class FPMP_PT_Exact(bpy.types.Panel):
    """FP imports rebuilt as exact materials, and the scene's material switches"""
    bl_label = "Materials"
    bl_idname = "FPMP_PT_exact"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"
    bl_order = 10

    def draw_header_preset(self, context):
        # the first panel of the tab: which plugin is loaded, for bug reports
        from ..material_porter.version_label import version_label
        self.layout.label(text=version_label())

    def draw(self, context):
        layout = self.layout
        # the label column of use_property_split (0.4), so the checkbox below lines up
        split = layout.split(factor=0.4)
        split.label(text="Exact Materials")
        row = split.row(align=True)
        row.operator(FPMP_OT_ConvertExact.bl_idname, text="Selected").scope = 'SELECTED'
        row.operator(FPMP_OT_ConvertExact.bl_idname, text="Scene").scope = 'SCENE'
        row.menu(menus.FPMP_MT_ExactSpecials.bl_idname, text="", icon='DOWNARROW_HLT')
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop(context.scene, "fpmp_animated_materials")


class FPMP_OT_EffectToCamera(bpy.types.Operator):
    """Play the active effect on the scene camera, as the game plays a screen (camera lens) effect; again to detach"""
    bl_idname = "fpmp.effect_to_camera"
    bl_label = "Attach to Camera"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _effect_root(context.active_object) is not None and context.scene.camera is not None

    def execute(self, context):
        from ..material_porter import screen_effect
        root = _effect_root(context.active_object)
        if root is not None:   # an effect of its own, not one a mesh holds (a pickaxe's trail stays on it)
            if screen_effect.on_camera(root):
                screen_effect.detach(root)
            else:
                screen_effect.attach(root, context.scene.camera)
        return {'FINISHED'}


class FPMP_PT_Effect(bpy.types.Panel):
    """The active effect's replay: again over the frame range or on a character, and its timing"""
    bl_label = "Effect"
    bl_idname = "FPMP_PT_effect"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"
    bl_order = 2

    @classmethod
    def poll(cls, context):
        return bool(_effect_roots(context.active_object))

    def draw(self, context):
        col = self.layout.column(align=True)
        col.operator(FPMP_OT_ReplayEffect.bl_idname, icon='PLAY')
        roots = _effect_roots(context.active_object)
        from ..material_porter import screen_effect
        on = any(screen_effect.on_camera(r) for r in roots)
        col.operator(FPMP_OT_EffectToCamera.bl_idname, icon='OUTLINER_OB_CAMERA', depress=on,
                     text="On Camera" if on else "Attach to Camera")
        for root in roots:
            col.prop(root, "fpmp_effect_offset", text="Offset" if len(roots) == 1 else root.name)


class FPMP_PT_EffectControls(bpy.types.Panel):
    """The active effect's density, speed and User parameters: a change replays it (and the UE bridge sends it)"""
    bl_label = "Controls"
    bl_idname = "FPMP_PT_effect_controls"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"
    bl_parent_id = "FPMP_PT_effect"

    @classmethod
    def poll(cls, context):
        return len(_effect_roots(context.active_object)) == 1

    def draw(self, context):
        from ..material_porter.effect_replay import controls
        root = _effect_roots(context.active_object)[0]
        controls.user_changed(root)
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        col = layout.column(align=True)
        col.prop(root, "fpmp_fx_density")
        col.prop(root, "fpmp_fx_speed")
        nodes = controls.emitter_nodes(root)
        if nodes:
            col = layout.column(heading="Emitters", align=True)
            for node in nodes:
                col.prop(node, "fpmp_fx_density", text=node[effects.KEY_EMITTER])
        names = [k for k, _ in controls.user_values(root)]
        if names:
            col = layout.column(heading="Parameters", align=True)
            for name in names:
                col.prop(root, '["%s"]' % name, text=name.split(".", 1)[1])


class FPMP_OT_AddShellFur(bpy.types.Operator):
    """Shell fur on the selected faces of the active mesh (select them in Edit Mode)"""
    bl_idname = "fpmp.add_shell_fur"
    bl_label = "Add Shell Fur to Selected Faces"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return context.active_object is not None and context.active_object.type == 'MESH'

    def execute(self, context):
        from ..material_porter import custom_fur
        obj = context.active_object
        was_edit = obj.mode == 'EDIT'
        if was_edit:
            bpy.ops.object.mode_set(mode='OBJECT')      # flushes the edit-mode selection to the mesh
        try:
            msg = custom_fur.add_fur(obj)
        except ValueError as e:
            self.report({'WARNING'}, str(e))
            return {'CANCELLED'}
        finally:
            if was_edit:
                bpy.ops.object.mode_set(mode='EDIT')
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class FPMP_OT_RemoveShellFur(bpy.types.Operator):
    """The active mesh's custom shell fur removed"""
    bl_idname = "fpmp.remove_shell_fur"
    bl_label = "Remove Shell Fur"
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and obj.mode == 'OBJECT'

    def execute(self, context):
        from ..material_porter import custom_fur
        self.report({'INFO'}, custom_fur.remove_fur(context.active_object))
        return {'FINISHED'}


def _fur_presets(self, context):
    from ..material_porter import custom_fur
    return [(name, name, "") for name in custom_fur.PRESETS]


class FPMP_OT_ShellFurPreset(bpy.types.Operator):
    """Set all the shell fur inputs for a kind of fur"""
    bl_idname = "fpmp.shell_fur_preset"
    bl_label = "Shell Fur Preset"
    bl_options = {'REGISTER', 'UNDO'}

    preset: bpy.props.EnumProperty(items=_fur_presets)

    @classmethod
    def poll(cls, context):
        from ..material_porter import custom_fur
        obj = context.active_object
        return obj is not None and custom_fur.MODIFIER in obj.modifiers

    def execute(self, context):
        from ..material_porter import custom_fur
        self.report({'INFO'}, custom_fur.apply_preset(context.active_object, self.preset))
        return {'FINISHED'}


class FPMP_OT_UpdateShellFur(bpy.types.Operator):
    """Rebuild shell fur made by an older version, so it gets the newer inputs (values kept)"""
    bl_idname = "fpmp.update_shell_fur"
    bl_label = "Update Shell Fur"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        from ..material_porter import custom_fur
        done = custom_fur.upgrade_all()
        self.report({'INFO'}, "Updated %d furs" % len(done))
        return {'FINISHED'}


class FPMP_MT_ShellFurPresets(bpy.types.Menu):
    bl_label = "Preset"
    bl_idname = "FPMP_MT_shell_fur_presets"

    def draw(self, context):
        from ..material_porter import custom_fur
        for name in custom_fur.PRESETS:
            self.layout.operator(FPMP_OT_ShellFurPreset.bl_idname, text=name).preset = name


class FPMP_PT_ShellFur(bpy.types.Panel):
    bl_label = "Shell Fur"
    bl_idname = "FPMP_PT_shell_fur"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Fortnite Porting"
    bl_order = 3

    @classmethod
    def poll(cls, context):
        from ..material_porter import custom_fur
        obj = context.active_object
        return obj is not None and obj.type == 'MESH' and (obj.mode == 'EDIT' or custom_fur.MODIFIER in obj.modifiers)

    def draw(self, context):
        from ..material_porter import custom_fur
        obj = context.active_object
        layout = self.layout
        if obj.mode == 'EDIT':
            layout.operator(FPMP_OT_AddShellFur.bl_idname, icon='ADD')
        if custom_fur.MODIFIER in obj.modifiers:
            if custom_fur.outdated(obj):
                layout.operator(FPMP_OT_UpdateShellFur.bl_idname, icon='FILE_REFRESH')
            layout.menu(FPMP_MT_ShellFurPresets.bl_idname, icon='PRESET')
            custom_fur.draw_inputs(layout, obj)
            if obj.mode == 'OBJECT':        # Remove needs Object Mode: hidden, not greyed
                layout.operator(FPMP_OT_RemoveShellFur.bl_idname, icon='X')


def _get_animated(scene):
    from ..material_porter import material_time
    return material_time.is_animated(scene)


def _set_animated(scene, on):
    from ..material_porter import material_time
    material_time.set_animated(on, scene)


classes = (FPMP_OT_ConvertExact, FPMP_OT_RemoveWrap, FPMP_OT_ReplayEffect, FPMP_OT_EffectToCamera, FPMP_OT_MaterialAnimation, FPMP_OT_BakeRVT, FPMP_OT_RoadFromCurve, FPMP_OT_RestoreLandscape, FPMP_PT_Effect, FPMP_PT_EffectControls, FPMP_PT_Exact, FPMP_OT_CreatureRig, FPMP_OT_OfficialRig, FPMP_OT_VehicleRig, FPMP_OT_LegoRig,
           FPMP_OT_AddShellFur, FPMP_OT_RemoveShellFur, FPMP_OT_ShellFurPreset, FPMP_OT_UpdateShellFur,
           FPMP_MT_ShellFurPresets, FPMP_PT_ShellFur)


def _owner_panels():
    """The Fortnite editor (Blender 5.2 and up: the only version it has run on), then the owner overlay's panels."""
    found = []
    if bpy.app.version >= (5, 2, 0):
        from . import fortnite_editor
        found.append(fortnite_editor)
    try:
        from ..material_porter import tod_panel
        found.append(tod_panel)
    except ImportError:
        pass
    return found


def register():
    from ..processing.context import vehicle_rig
    from . import rig_ui
    from . import landscape_paint
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.Scene.fpmp_animated_materials = bpy.props.BoolProperty(
        name="Animated Materials", description=FPMP_OT_MaterialAnimation.bl_description,
        get=_get_animated, set=_set_animated, options=set())
    menus.register()
    from . import elim_op
    elim_op.register()              # the elimination effect on a character
    landscape_paint.register()
    rig_ui.register()
    vehicle_rig.register()          # registers the armature's fpmp_ground property
    for m in _owner_panels():
        m.register()
    from ..material_porter import display_lut, effects
    effects.register()              # soft fade follows the render engine
    display_lut.register()          # anime colours follow the view transform


def unregister():
    from ..processing.context import vehicle_rig
    from ..material_porter import display_lut, effects
    display_lut.unregister()
    effects.unregister()
    for m in _owner_panels():
        m.unregister()
    vehicle_rig.unregister()
    from . import rig_ui
    rig_ui.unregister()
    from . import landscape_paint
    landscape_paint.unregister()
    menus.unregister()
    from . import elim_op
    elim_op.unregister()
    del bpy.types.Scene.fpmp_animated_materials
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
