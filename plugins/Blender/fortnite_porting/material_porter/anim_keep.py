"""MP: what an animation import keeps and tells. The previous emote's own tracks go; the user's action and other tracks
are muted, never deleted; every face mesh gets the face keys; the timeline fits the clip; what the import switched off is
written to the log."""
import re

import bpy

from ..logger import Log

EMOTE = "Sections"      # FP's track for an imported animation
KEPT = "Kept: "
CLIP_FPS = 30           # the frame base of everything the import places (strips, face keys, effects, sounds)


def start(arm):
    """The state an import changes, read before it does."""
    from ..processing.context import official_rig, rig_kit
    data = arm.data
    return {"notes": [],
            "tasty_ik": bool(data.get("is_tasty")) and bool(arm.get("use_pole_targets", False) or
                                                            arm.get("use_ik_fingers_r", 0) or arm.get("use_ik_fingers_l", 0)),
            "official": bool(data.get(official_rig.MARK)) and bool(data.get(official_rig.ON, True)),
            "kit": rig_kit.is_kit(arm) and bool(data.get(rig_kit.ON, True)),
            "board": bool(getattr(arm, "fpmp_face_board", False))}


def _stash(idb, ad, keep):
    if ad.action is None:
        return
    action, slot = ad.action, ad.action_slot
    track = ad.nla_tracks.new()
    track.name = (KEPT + action.name)[:63]
    strip = track.strips.new(action.name, int(action.frame_range[0]), action)
    if slot is not None:
        strip.action_slot = slot
    track.mute = True
    ad.action = None
    keep["notes"].append('%s: its action "%s" kept, muted, in track "%s"' % (idb.name, action.name, track.name))


def settle(idb, keep):
    """Before an import onto `idb` (an armature or a mesh's shape keys): the last emote's tracks go, the rest is muted."""
    if idb is None:
        return
    if isinstance(idb, bpy.types.Object) and idb.type == 'ARMATURE':
        from ..processing.context import dynamics_bake
        dynamics_bake._drop(idb)       # the last bake and its action (re-baked after the import)
    ad = idb.animation_data
    if ad is None:
        idb.animation_data_create()
        return
    _stash(idb, ad, keep)
    for track in list(ad.nla_tracks):
        if track.name == EMOTE:
            ad.nla_tracks.remove(track)
        elif not track.mute:
            track.mute = True
            keep["notes"].append('%s: track "%s" muted (unmute it in the NLA editor to play it again)' % (idb.name, track.name))


def face_meshes(arm):
    """Every mesh the armature deforms that has shape keys."""
    return [o for o in bpy.data.objects if o.type == 'MESH' and o.data.shape_keys is not None and
            (o.parent == arm or any(m.type == 'ARMATURE' and m.object == arm for m in o.modifiers))]


def face_to_all(arm, source, keep):
    """The face keys FP put on one mesh, on every other face mesh with keys of the same names (hair, brows, teeth)."""
    if source is None or source.data.shape_keys is None or source.data.shape_keys.animation_data is None:
        return
    track = next((t for t in source.data.shape_keys.animation_data.nla_tracks if t.name == EMOTE), None)
    if track is None or not track.strips:
        return
    for mesh in face_meshes(arm):
        key = mesh.data.shape_keys
        if mesh == source or key == source.data.shape_keys:
            continue
        names = set(key.key_blocks.keys())
        strips = [s for s in track.strips if s.action and any(_block(fc.data_path) in names for fc in _curves(s))]
        if not strips:
            continue
        settle(key, keep)
        new = key.animation_data.nla_tracks.new(prev=None)
        new.name = EMOTE
        for s in strips:
            copy = new.strips.new(s.name, int(s.frame_start), s.action)
            if s.action_slot is not None:
                copy.action_slot = s.action_slot
            copy.repeat = s.repeat


def _curves(strip):
    """The strip's action curves (Blender 5 layered actions)."""
    return [fc for layer in strip.action.layers for s in layer.strips for bag in s.channelbags for fc in bag.fcurves]


_BLOCK = re.compile(r'key_blocks\["(.+?)"\]')


def _block(path):
    m = _BLOCK.match(path)
    return m.group(1) if m else None


def timeline(options, arm, total_frames, keep):
    """The scene range fits the clip (on when Update Timeline Length is, or while the range is Blender's untouched
    1-250 or shorter than the clip), and takes the clip's frame rate with it; otherwise a mismatch is reported."""
    if arm.get("mp_preview"):
        return      # the editor's preview scene keeps its own range
    scene = bpy.context.scene
    ad = arm.animation_data
    track = next((t for t in ad.nla_tracks if t.name == EMOTE), None) if ad else None
    if track is None or not track.strips or total_frames <= 0:
        return
    first = int(min(s.frame_start for s in track.strips))
    end = first + int(total_frames)
    fit = options.get("UpdateTimelineLength") or (scene.frame_start, scene.frame_end) == (1, 250) or scene.frame_end < end
    fps = scene.render.fps / scene.render.fps_base
    if fit:
        scene.frame_start, scene.frame_end = first, end
        if abs(fps - CLIP_FPS) > 1e-3:
            scene.render.fps, scene.render.fps_base = CLIP_FPS, 1.0
            keep["notes"].append("scene frame rate %g -> %d fps, the clip's own (it played %d%% slow, sounds drifted)"
                                 % (fps, CLIP_FPS, round(100 - 100 * fps / CLIP_FPS)))
    elif abs(fps - CLIP_FPS) > 1e-3:
        keep["notes"].append("scene is %g fps, the clip %d fps: it plays at %d%% speed and its sounds drift"
                             % (fps, CLIP_FPS, round(100 * fps / CLIP_FPS)))


def report(arm, keep):
    """What the import changed, as warnings in the log (the app's status and the editor's status bar show them)."""
    if arm.get("mp_preview"):
        return
    from ..processing.context import official_rig, rig_kit
    data = arm.data
    if keep["tasty_ik"]:
        keep["notes"].append("Tasty IK (pole targets, finger IK) switched off so the animation plays")
    if keep["official"] and not data.get(official_rig.ON, True):
        keep["notes"].append("control rig switched off so the animation plays: Rig > Bake to Controls puts it on the controls")
    if keep["kit"] and not data.get(rig_kit.ON, True):
        keep["notes"].append("rig switched off so the animation plays: Rig > Bake to Controls puts it on the controls")
    if keep["board"] and not getattr(arm, "fpmp_face_board", False):
        keep["notes"].append("face board switched off: the animation's face curves play (Rig > Face to pose by hand)")
    for note in keep["notes"]:
        Log.warn("%s: %s" % (arm.name, note))


def body_gender(arm):
    """Female or Male, from the character's part names (F_MED_..., M_LRG_...) or words in them."""
    names = [arm.name] + [o.name for o in face_meshes(arm)] + [o.data.name for o in face_meshes(arm)]
    names = [n.lower() for n in names]
    for n in names:
        if "female" in n or re.match(r"f_(med|sml|lrg|tal|avg|big|mas|petite)", n):
            return "Female"
    for n in names:
        if re.search(r"(^|[^e])male", n) or re.match(r"m_(med|sml|lrg|tal|avg|big|mas|petite)", n):
            return "Male"
    return "Female" if any(n.startswith("f_") for n in names) else "Male"
