"""Fortnite's AnimDynamics nodes from a part's anim blueprint dump (CUE4Parse JSON), in the order the graph runs them,
with the engine's defaults where the cooked asset leaves a value out."""
import json
import re
import os

from ...logger import Log


def _enum(v, default):
    return str(v).split("::")[-1] if v is not None else default


def _vec(d, default=(0.0, 0.0, 0.0)):
    return [float(d.get(k, 0.0)) for k in "XYZ"] if isinstance(d, dict) else [float(x) for x in default]


def _bone(ref):
    name = (ref or {}).get("BoneName")
    return None if name in (None, "None") else name


def _body(d):
    setup = d.get("ConstraintSetup") or {}
    box = _vec(d.get("BoxExtents"), (10.0, 10.0, 10.0))
    if 0.0 in box and any(box):         # no volume: the engine's inertia would be NaN
        Log.warn("[Material Porter] dynamics: %s has a flat box, simulated as a unit cube" % _bone(d.get("BoundBone")))
        box = [1.0, 1.0, 1.0]
    return {"bone": _bone(d.get("BoundBone")), "box": box, "offset": _vec(d.get("LocalJointOffset")),
            "lin_types": [_enum(setup.get("Linear%sLimitType" % a), "Limited") for a in "XYZ"],
            "lin_min": _vec(setup.get("LinearAxesMin")), "lin_max": _vec(setup.get("LinearAxesMax")),
            "angular": _enum(setup.get("AngularConstraintType"), "Angular"),
            "twist": _enum(setup.get("TwistAxis"), "AxisX")[-1], "target_axis": _enum(setup.get("AngularTargetAxis"), "AxisX")[-1],
            "cone": float(setup.get("ConeAngle", 0.0)),
            "ang_min": _vec(setup.get("AngularLimitsMin")), "ang_max": _vec(setup.get("AngularLimitsMax")),
            "target": _vec(setup.get("AngularTarget")),
            "collision": _enum(d.get("CollisionType"), "CoM"), "radius": float(d.get("SphereCollisionRadius", 10.0))}


def _transform(t):
    r = (t or {}).get("Rotation") or {}
    return [[r.get("W", 1.0), r.get("X", 0.0), r.get("Y", 0.0), r.get("Z", 0.0)], _vec((t or {}).get("Translation"))]


def node(p):
    """One AnimDynamics node's settings as plain data."""
    space = p.get("SimSpaceSettings") or {}
    out = {
        "bone": _bone(p.get("BoundBone")), "chain_end": _bone(p.get("ChainEnd")),
        "space": _enum(p.get("SimulationSpace"), "Component"), "relative_bone": _bone(p.get("RelativeSpaceBone")),
        "bodies": [_body(d) for d in p.get("PhysicsBodyDefinitions") or [{"BoundBone": p.get("BoundBone")}]],
        "lin_damping": float(p.get("LinearDampingOverride", 0.0)) if p.get("bOverrideLinearDamping") else None,
        "ang_damping": float(p.get("AngularDampingOverride", 0.0)) if p.get("bOverrideAngularDamping") else None,
        "bias": float(p.get("AngularBiasOverride", 0.0)) if p.get("bOverrideAngularBias") else None,
        "gravity_scale": float(p.get("GravityScale", 1.0)),
        "gravity_override": _vec(p.get("GravityOverride")) if p.get("bUseGravityOverride") else None,
        "gravity_in_sim": bool(p.get("bGravityOverrideInSimSpace", False)),
        "lin_spring": float(p.get("LinearSpringConstant", 0.0)) if p.get("bLinearSpring") else None,
        "ang_spring": float(p.get("AngularSpringConstant", 0.0)) if p.get("bAngularSpring") else None,
        "external_force": _vec(p.get("ExternalForce")),
        "space_alpha": float(space.get("SimSpaceAngularAlpha", 0.0)),
        "max_ang_vel": float(space.get("MaxAngularVelocity", 10000.0)),
        "max_ang_acc": float(space.get("MaxAngularAcceleration", 10000.0)),
        "external_ang_vel": _vec(space.get("ExternalAngularVelocity")),
        "planar": [{"bone": _bone(lim.get("DrivingBone")), "plane": _transform(lim.get("PlaneTransform"))}
                   for lim in p.get("PlanarLimits") or []] if p.get("bUsePlanarLimit", True) else [],
        "spherical": [{"bone": _bone(lim.get("DrivingBone")), "offset": _vec(lim.get("SphereLocalOffset")),
                       "radius": float(lim.get("LimitRadius", 30.0)), "type": _enum(lim.get("LimitType"), "Outer")}
                      for lim in p.get("SphericalLimits") or []] if p.get("bUseSphericalLimits") else [],
        "pre": int(p.get("NumSolverIterationsPreUpdate", 4)), "post": int(p.get("NumSolverIterationsPostUpdate", 1)),
        "alpha": float(p.get("Alpha", 1.0))}
    ignored = [what for what, on in (("wind", p.get("bEnableWind")),
                                     ("retargeting", (p.get("RetargetingSettings") or {}).get("bEnabled")),
                                     ("its alpha input", _enum(p.get("AlphaInputType"), "Float") != "Float")) if on]
    if ignored:
        Log.info("    dynamics: %s ignores %s" % (out["bone"], ", ".join(ignored)))
    return out


def _sim_space(space):
    space = space or {}
    return {"world_alpha": float(space.get("WorldAlpha", 0.0)), "velocity_scale_z": float(space.get("VelocityScaleZ", 1.0)),
            "damping_alpha": float(space.get("DampingAlpha", 1.0)),
            "max_linear_velocity": float(space.get("MaxLinearVelocity", 10000.0)),
            "max_angular_velocity": float(space.get("MaxAngularVelocity", 10000.0)),
            "max_linear_acceleration": float(space.get("MaxLinearAcceleration", 10000.0)),
            "max_angular_acceleration": float(space.get("MaxAngularAcceleration", 10000.0)),
            "drag": _vec(space.get("ExternalLinearDragV")), "linear_velocity": _vec(space.get("ExternalLinearVelocity")),
            "angular_velocity": _vec(space.get("ExternalAngularVelocity"))}


def _windy(gravity, offset):
    """A state's gravity with its wind's mean: the game adds a Perlin wind (native GetRandomWindVector) whose noise,
    scaled by WindAmplitude, swings about WindOffset (the swing: _wind)."""
    return [a + b for a, b in zip(gravity, _vec(offset))]


def _wind(frequency, amplitude):
    """A state's wind sway, None when it has no amplitude."""
    amplitude = _vec(amplitude)
    return {"frequency": _vec(frequency), "amplitude": amplitude} if any(amplitude) else None


def states(path):
    """A character dynamics parameters dump as {state: gravity, its joint, the RigidBody node's sim space}; the game
    feeds the current state's values to the RigidBody nodes each frame."""
    if not path or not os.path.isfile(path):
        return None
    try:
        raw = json.load(open(path, encoding="utf-8"))
    except ValueError:
        return None
    p = next((e.get("Properties") or {} for e in raw if e.get("Type") == "FortCharacterDynamicsParameters"), None)
    if not p:
        return None
    gravity, rigid_ = p.get("GravityOverrideParameters") or [], p.get("RigidBodyAnimNodeParameters") or []
    out = {}
    for i, name in enumerate(p.get("StateNames") or []):
        g = gravity[i] if i < len(gravity) else {}
        r = rigid_[i] if i < len(rigid_) else {}
        out[name] = {"gravity": _windy(_vec(g.get("GravityOverride"), (0.0, 0.0, -980.0)), g.get("WindOffset")), "joint": g.get("JointName") or "root",
                     "sim_space": _sim_space(r.get("SimSpaceSettings"))}
        wind = _wind(g.get("WindFrequency"), g.get("WindAmplitude"))
        if wind:
            out[name]["wind"] = wind
    return out


def rigid(p, physics):
    """A RigidBody node's settings and the physics asset it simulates."""
    space = p.get("SimSpaceSettings") or {}
    return {"kind": "rigid_body", "space": _enum(p.get("SimulationSpace"), "ComponentSpace"),
            "base_bone": _bone(p.get("BaseBoneRef")),
            "gravity": _vec(p.get("OverrideWorldGravity")) if p.get("bOverrideWorldGravity") else None,
            "use_default_as_simulated": bool(p.get("bUseDefaultAsSimulated", False)),
            "external_force": _vec(p.get("ExternalForce")),
            "component_acc": {"acc_scale": _vec(p.get("ComponentLinearAccScale")), "vel_scale": _vec(p.get("ComponentLinearVelScale")),
                              "clamp": _vec(p.get("ComponentAppliedLinearAccClamp"), (10000.0, 10000.0, 10000.0))},
            "sim_space": _sim_space(space),
            "alpha": float(p.get("Alpha", 1.0)), "physics": physics}


def constraint(p):
    """A Constraint node: the bone pulled toward weighted targets."""
    setups = [{"target": _bone(c.get("TargetBone")), "offset": _enum(c.get("OffsetOption"), "Offset_RefPose"),
               "type": _enum(c.get("TransformType"), "Translation"),
               "axes": [bool((c.get("PerAxis") or {}).get(k, True)) for k in ("bX", "bY", "bZ")]}
              for c in p.get("ConstraintSetup") or []]
    weights = [float(w) for w in p.get("ConstraintWeights") or []]
    return {"kind": "constraint", "bone": _bone(p.get("BoneToModify")), "setups": setups,
            "weights": weights + [0.0] * (len(setups) - len(weights)), **_alpha(p)}


def modify_bone(p):
    """A ModifyBone node: translation, rotation and scale set or added in a chosen space."""
    rot = p.get("Rotation") or {}
    out = {"kind": "modify_bone", "bone": _bone(p.get("BoneToModify")), "translation": _vec(p.get("Translation")),
           "rotation": [float(rot.get("Pitch", 0.0)), float(rot.get("Yaw", 0.0)), float(rot.get("Roll", 0.0))],
           "scale": _vec(p.get("Scale"), (1.0, 1.0, 1.0)), **_alpha(p)}
    for k in ("Translation", "Rotation", "Scale"):
        out[k.lower() + "_mode"] = _enum(p.get(k + "Mode"), "BMM_Ignore").replace("BMM_", "")
        out[k.lower() + "_space"] = _enum(p.get(k + "Space"), "BCS_ComponentSpace").replace("BCS_", "")
    return out


def _alpha(p):
    """A control's alpha: its float, or the animation curve or bool driving it (kept by name: no curve here)."""
    out = {"alpha": float(p.get("Alpha", 1.0))}
    kind = _enum(p.get("AlphaInputType"), "Float")
    if kind.endswith("Curve") and p.get("AlphaCurveName") not in (None, "None"):
        out["alpha_curve"] = p["AlphaCurveName"]
    elif kind.endswith("Bool"):
        out["alpha"] = 1.0 if p.get("bAlphaBoolEnabled", True) else 0.0
    return out


def _target(t):
    """A bone or socket target (FBoneSocketTarget)."""
    t = t or {}
    if t.get("bUseSocket"):
        return {"socket": ((t.get("SocketReference") or {}).get("SocketName") or None)}
    return {"bone": _bone(t.get("BoneReference"))}


def _axis(a, default):
    a = a or {}
    return {"axis": _vec(a.get("Axis"), default), "local": bool(a.get("bInLocalSpace", True))}


def look_at(p):
    """A LookAt node: the bone turned so its look-at axis points at a bone, socket or location."""
    target = _target(p.get("LookAtTarget"))
    return dict(_alpha(p), kind="look_at", bone=_bone(p.get("BoneToModify")), target=target.get("bone"),
                socket=target.get("socket"), location=_vec(p.get("LookAtLocation"), (100.0, 0.0, 0.0)),
                axis=_axis(p.get("LookAt_Axis"), (1.0, 0.0, 0.0)), up_axis=_axis(p.get("LookUp_Axis"), (0.0, 0.0, 1.0)),
                use_up=bool(p.get("bUseLookUpAxis", False)), clamp=float(p.get("LookAtClamp", 0.0)),
                interpolation=_enum(p.get("InterpolationType"), "Linear"), interp_time=float(p.get("InterpolationTime", 0.0)),
                interp_threshold=float(p.get("InterpolationTriggerThreashold", 0.0)))


def copy_bone(p):
    """A CopyBone node: a source bone's transform parts copied onto the bone in a chosen space."""
    return dict(_alpha(p), kind="copy_bone", bone=_bone(p.get("TargetBone")), source=_bone(p.get("SourceBone")),
                translation=bool(p.get("bCopyTranslation", False)), rotation=bool(p.get("bCopyRotation", False)),
                scale=bool(p.get("bCopyScale", False)),
                space=_enum(p.get("ControlSpace"), "BCS_ComponentSpace").replace("BCS_", ""))


def two_bone_ik(p):
    """A TwoBoneIK node: the end bone reaching its effector, the middle joint bent toward its joint target."""
    effector, joint = _target(p.get("EffectorTarget")), _target(p.get("JointTarget"))
    return dict(_alpha(p), kind="two_bone_ik", bone=_bone(p.get("IKBone")),
                effector_space=_enum(p.get("EffectorLocationSpace"), "BCS_ComponentSpace").replace("BCS_", ""),
                effector=_vec(p.get("EffectorLocation")), effector_bone=effector.get("bone"), effector_socket=effector.get("socket"),
                joint_space=_enum(p.get("JointTargetLocationSpace"), "BCS_ComponentSpace").replace("BCS_", ""),
                joint=_vec(p.get("JointTargetLocation")), joint_bone=joint.get("bone"), joint_socket=joint.get("socket"),
                stretch=bool(p.get("bAllowStretching", False)), stretch_start=float(p.get("StartStretchRatio", 1.0)),
                stretch_max=float(p.get("MaxStretchScale", 1.2)),
                effector_rotation=bool(p.get("bTakeRotationFromEffectorSpace", False)),
                keep_rotation=bool(p.get("bMaintainEffectorRelRot", False)), twist=bool(p.get("bAllowTwist", True)),
                twist_axis=_axis(p.get("TwistAxis"), (1.0, 0.0, 0.0)))


READERS = {"AnimGraphNode_AnimDynamics": lambda p, phys: dict(node(p), kind="anim_dynamics"),
           "AnimGraphNode_RigidBody": lambda p, phys: rigid(p, phys) if phys else None,
           "AnimGraphNode_Constraint": lambda p, phys: constraint(p),
           "AnimGraphNode_ModifyBone": lambda p, phys: modify_bone(p),
           "AnimGraphNode_LookAt": lambda p, phys: look_at(p),
           "AnimGraphNode_CopyBone": lambda p, phys: copy_bone(p),
           "AnimGraphNode_TwoBoneIK": lambda p, phys: two_bone_ik(p),
           "AnimGraphNode_ControlRig": lambda p, program: control_rig(p, program)}


def _reader(name):
    return next((r for prefix, r in READERS.items() if name == prefix or name.startswith(prefix + "_")), None)


SWITCHES = ("AnimGraphNode_BlendListByBool", "AnimGraphNode_BlendListByInt")
ALL = object()      # follow every side of every switch


def _links(name, props, chosen=None):
    """The pose links a node evaluates: a bool or int blend list only its active one. chosen: the switches' values
    (the game's bound variables in a state), else the cooked default (false, index 0); ALL follows every side."""
    node, out = props[name], []
    value = None if chosen is None or chosen is ALL else chosen.get(name)
    for key, v in node.items():
        links = v if isinstance(v, list) else [v]
        if key == "BlendPose" and name.startswith(SWITCHES) and links and chosen is not ALL:
            if name.startswith("AnimGraphNode_BlendListByBool") and len(links) == 2:
                on = node.get("bActiveValue") if value is None else value
                links = [links[0] if on else links[1]]
            elif name.startswith("AnimGraphNode_BlendListByInt"):
                index = node.get("ActiveChildIndex", 0) if value is None else value
                links = [links[min(max(int(index or 0), 0), len(links) - 1)]]
        out += [l for l in links if isinstance(l, dict) and isinstance(l.get("LinkID"), int)]
    return out


def _switch_sources(cdo):
    """Each switch's bound variable, {node: source}: the game copies it into the blueprint's mutable data the switch
    reads (its node's copy records name the copy)."""
    sparse = cdo.get("SerializedSparseClassData") or {}
    lib = (sparse.get("AnimBlueprintExtension_PropertyAccess") or {}).get("Library") or {}
    seg, srcs = lib.get("PathSegments") or [], lib.get("SrcPaths") or []
    copies = [c for batch in lib.get("CopyBatchArray") or [] for c in batch.get("Copies") or []]
    out = {}
    for name, data in sparse.items():
        if not name.startswith(SWITCHES) or not isinstance(data, dict):
            continue
        for record in data.get("CopyRecords") or []:
            i = record.get("CopyIndex", -1)
            if 0 <= i < len(copies) and 0 <= copies[i].get("AccessIndex", -1) < len(srcs):
                p = srcs[copies[i]["AccessIndex"]]
                start = p.get("PathSegmentStartIndex", 0)
                out[name] = ".".join(seg[k].get("Name") for k in range(start, start + p.get("PathSegmentCount", 0)) if k < len(seg))
    return out


CUSTOM, CONTROL_RIG = "__CustomProperty_", "AnimGraphNode_ControlRig"
SPACES = {"anim_dynamics": ["Component", "Actor", "World", "RootRelative", "BoneRelative"],
          "rigid_body": ["ComponentSpace", "WorldSpace", "BaseBoneSpace"]}


def _read(values, src):
    """A bound source's value in a state; "!" flips it (an unset variable is the native default, false)."""
    return not values.get(src[1:]) if src.startswith("!") else values.get(src)


ZEROS = {"Alpha": 0.0, "Rotation": {}, "Translation": {}}       # a bound variable the class stores no default for


def _overrides(item, props, name, bound, values, defaults=None):
    """What the game's bound variables set on a node, in the reader's terms; a variable the event graph leaves unset in
    the state reads its default (defaults: the class default object's), zero when none is stored."""
    out, kind = {}, item["kind"]
    if kind == "control_rig":
        rig_vars = {var: _read(values, src) for (node, var), src in bound.items() if node == CONTROL_RIG and _read(values, src) is not None}
        return {"variables": rig_vars} if rig_vars else {}
    float_alpha = _enum(props.get("AlphaInputType"), "Float") == "Float"
    for (node, prop), src in bound.items():
        if node != name:
            continue
        v = _read(values, src)
        if v is None and "." not in src and not src.startswith("!"):
            v = (defaults or {}).get(src, ZEROS.get(prop))
        if prop == "bAlphaBoolEnabled" and not float_alpha:
            out["alpha"] = 1.0 if v else 0.0        # unset: the native variable's default, false
        elif v is None:
            continue
        elif prop == "Alpha" and float_alpha and isinstance(v, (int, float)):
            out["alpha"] = float(v)
        elif prop == "Rotation" and kind == "modify_bone" and isinstance(v, dict):
            out["rotation"] = [float(v.get(k, 0.0)) for k in ("Pitch", "Yaw", "Roll")]
        elif prop == "Translation" and kind == "modify_bone" and isinstance(v, dict):
            out["translation"] = _vec(v)
        elif prop in ("ComponentLinearAccScale", "ComponentLinearVelScale") and kind == "rigid_body":
            scales = out.setdefault("component_acc", dict(item.get("component_acc") or {}))
            scales["acc_scale" if "Acc" in prop else "vel_scale"] = [float(x) for x in v] if isinstance(v, (list, tuple)) else _vec(v)
        elif prop == "SimulationSpace" and kind in SPACES:
            if isinstance(v, str):
                out["space"] = _enum(v, None)
            elif isinstance(v, (int, float)) and 0 <= int(v) < len(SPACES[kind]):
                out["space"] = SPACES[kind][int(v)]
    return out


def _by_state(script, table, cloth=False):
    """The event graph's variables in each movement state (states sharing inputs run once); cloth: the part's mesh
    simulates cloth (its blueprint then takes its cloth paths)."""
    from . import anim_script
    runs, out = {}, {}
    for state in list(dict.fromkeys(anim_script.states() + list(table or {}))):
        given = dict(anim_script.inputs(state), **({"bClothEnabled": True} if cloth else {}))
        key = json.dumps(given, sort_keys=True)
        if key not in runs:
            runs[key] = dict(script.run(given))
        out[state] = runs[key]
    return out


def control_rig(p, program):
    """A Control Rig node running the character's rig: its compiled program (rig_vm), the functions after the shared
    deform one."""
    return {"kind": "control_rig", "program": program, "alpha": float(p.get("Alpha", 1.0)), "variables": {}} if program else None


def _part(raw, physics=None, by_node=None, table=None, script=None, rig=None, cloth=False):
    cls = next((e for e in raw if e.get("Type") == "AnimBlueprintGeneratedClass"), None)
    cdo = next((e for e in raw if str(e.get("Name", "")).startswith("Default__")), None)
    if cls is None or cdo is None:
        return []
    # a pose link's LinkID indexes the class's anim node properties in field order
    names = [c.get("Name") for c in cls.get("ChildProperties") or [] if str(c.get("Name", "")).startswith("AnimGraphNode_")]
    props = cdo.get("Properties") or {}

    def walk(chosen=None):
        order, seen = [], set()

        def visit(name):            # inputs first: the order the graph evaluates
            if name in seen or not isinstance(props.get(name), dict):
                return
            seen.add(name)
            for link in _links(name, props, chosen):
                if 0 <= link["LinkID"] < len(names):
                    visit(names[link["LinkID"]])
            order.append(name)
        for root in [n for n in names if n.startswith("AnimGraphNode_Root")]:
            visit(root)
        return order, seen

    bound, sources = _bound(cdo), _switch_sources(cdo)
    scripted = _scripted(cdo)
    values =_by_state(script, table, cloth) if script is not None and (bound or sources) else {}
    native = sorted({src for (_, prop), src in bound.items() if prop == "Alpha" and "." not in src and not src.startswith("!")
                     and src not in props and not any(src in v for v in values.values())})
    if native:      # set by the part's C++ anim instance (Wasabi's muscle flex): not in the cooked data
        Log.info("    dynamics: alphas the game computes natively, left at 0: %s" % ", ".join(native))
    live = None
    if sources and values:      # the switches read the game's variables: every side runs in some state
        order, seen = walk(ALL)
        live = {state: walk({n: v.get(src, False) for n, src in sources.items()})[1] for state, v in values.items()}
        off = set(seen) - set().union(*live.values())
    else:
        order, seen = walk()
        off = _switched_off(props, names, seen)
    unreached = [n for n in names if _reader(n) and n not in seen and n in props and n not in off]
    if unreached:           # state machine states aren't linked from the root
        Log.info("    dynamics: %d nodes outside the main graph run last" % len(unreached))
    skipped = [n for n in order if not _reader(n) and "ComponentPose" in props[n]]
    if skipped:
        Log.info("    dynamics: not replayed: %s" % ", ".join(n.replace("AnimGraphNode_", "") for n in skipped))
    found = []
    for n in order + unreached:
        if n in off:
            continue
        reader = _reader(n)
        if reader is None:
            continue
        item = reader(props[n], rig if n.startswith(CONTROL_RIG) else (by_node or {}).get(n) or physics)
        if item and item["kind"] == "modify_bone" and n in scripted and not _values_bound(item, n, bound):
            Log.info("    dynamics: %s takes values the blueprint computes: not replayed" % n.replace("AnimGraphNode_", ""))
            continue
        if item and table and (item["kind"] == "rigid_body" or (n, "GravityOverride") in bound):
            item["states"] = table
        own = _gravity_table(item, n, bound, values) if item else None
        if own:
            item["states"] = own
        if item and values:
            per = {state: _overrides(item, props[n], n, bound, v, props) for state, v in values.items()}
            if live is not None and n in seen:      # off in the states whose switches skip it
                per = {state: dict(o, alpha=0.0) if n not in live[state] else o for state, o in per.items()}
            if any(per.values()):
                item["by_state"] = per
        found.append(item)
    return [n for n in found if n and (n["kind"] in ("rigid_body", "control_rig") or n["bone"])]


def _scripted(cdo):
    """Nodes whose pins the blueprint's script fills each frame (a bound EvaluateGraphExposedInputs function): their
    cooked values are placeholders. HammerVice's body copies the head's jaw bones this way (GetBoneTransform)."""
    sparse = cdo.get("SerializedSparseClassData") or {}
    return {n for n, v in sparse.items() if isinstance(v, dict) and v.get("BoundFunction") not in (None, "None", "")}


def _values_bound(item, name, bound):
    """Every value a ModifyBone uses comes through Property Access, which the reader follows."""
    used = [k for k in ("Translation", "Rotation", "Scale") if item[k.lower() + "_mode"] != "Ignore"]
    return all((name, k) in bound for k in used)


def _gravity_table(item, name, bound, values):
    """A node's gravity from the blueprint's own per-state table (its graph's state function picks the row), as
    states() gives the character's: {state: gravity in its joint's frame, the joint, the node's sim space}."""
    src = next((bound[(name, p)] for p in ("OverrideWorldGravity", "GravityOverride") if (name, p) in bound), None)
    found = next((_read(v, src) for v in values.values()), None) if src else None
    rows = found.get("by_state") if isinstance(found, dict) else None
    if not isinstance(rows, dict):
        return None
    field = lambda row, prefix: next((v for k, v in row.items() if k.startswith(prefix)), None)  # noqa: E731
    out = {}
    for key, row in rows.items():
        if not isinstance(row, dict):
            continue
        entry = {"gravity": _windy(_vec(field(row, "GravityOverride_"), (0.0, 0.0, -980.0)), field(row, "WindOffset_")),
                 "joint": field(row, "JointName_") or "root", "sim_space": item.get("sim_space")}
        wind = _wind(field(row, "WindFrequency_"), field(row, "WindAmplitude_"))
        out[re.sub(r"_\d+_[0-9A-Fa-f]+$", "", key)] = dict(entry, wind=wind) if wind else entry
    return out


def _bound(cdo):
    """Node properties the game sets each frame through Property Access, as {(node, property): source}; Fortnite binds
    the dynamics nodes' gravity to the variable its movement state parameters fill."""
    lib = ((cdo.get("SerializedSparseClassData") or {}).get("AnimBlueprintExtension_PropertyAccess") or {}).get("Library") or {}
    seg = lib.get("PathSegments") or []

    def path(p):
        start = p.get("PathSegmentStartIndex", 0)
        return [seg[i].get("Name") for i in range(start, start + p.get("PathSegmentCount", 0)) if i < len(seg)]
    copies = [c for batch in lib.get("CopyBatchArray") or [] for c in batch.get("Copies") or []]
    negated = set()         # destinations of copies their node flips ("!" + source)
    for data in (cdo.get("SerializedSparseClassData") or {}).values():
        for record in (data.get("CopyRecords") or []) if isinstance(data, dict) else []:
            i = record.get("CopyIndex", -1)
            if _enum(record.get("PostCopyOperation"), "None") == "LogicalNegateBool" and 0 <= i < len(copies):
                negated.update(range(copies[i].get("DestAccessStartIndex", 0), copies[i].get("DestAccessEndIndex", 0)))
    out = {}
    for k, (src, dest) in enumerate(zip(lib.get("SrcPaths") or [], lib.get("DestPaths") or [])):
        d, s = path(dest), ("!" if k in negated else "") + ".".join(path(src))
        if len(d) == 2:
            out[tuple(d)] = s
        elif len(d) == 1 and str(d[0]).startswith(CUSTOM):       # a Control Rig node's exposed rig variable
            out[(CONTROL_RIG, d[0][len(CUSTOM):].rsplit("_", 1)[0])] = s
    return out


def _switched_off(props, names, seen):
    """Nodes reachable only through the inactive side of a switch (the active graph is `seen`)."""
    stack = []
    for name, node in props.items():
        if name in seen and name.startswith(("AnimGraphNode_BlendListByBool", "AnimGraphNode_BlendListByInt")):
            active = {l["LinkID"] for l in _links(name, props)}
            stack += [l["LinkID"] for l in node.get("BlendPose") or [] if isinstance(l, dict) and l.get("LinkID") not in active]
    off = set()
    while stack:
        index = stack.pop()
        if not 0 <= index < len(names) or names[index] in off or names[index] in seen or names[index] not in props:
            continue
        off.add(names[index])
        stack += [l["LinkID"] for l in _links(names[index], props)]
    return off

def nodes(paths, physics=None, by_node=None, params=None, scripts=None, rigs=None, clothed=None):
    """Every part's replayed nodes, parts in import order (the body's first: the others copy its pose); physics names
    each part's physics asset dump, by_node each RigidBody node's, params its dynamics parameters dump, scripts its anim
    blueprint with bytecode, rigs its Control Rig dump, clothed whether its mesh simulates cloth."""
    from . import anim_script, rig_vm
    from .physics_read import asset
    out = []
    for i, path in enumerate(paths):
        if not path or not os.path.isfile(path):
            continue
        try:
            raw = json.load(open(path, encoding="utf-8"))
        except ValueError as e:
            Log.warn("[Material Porter] dynamics: %s unreadable (%s)" % (path, e))
            continue
        nodes_assets = {k: asset(v) for k, v in ((by_node[i] if by_node and i < len(by_node) else None) or {}).items()}
        script = anim_script.load(scripts[i]) if scripts and i < len(scripts) and scripts[i] else None
        out += [dict(n, part=i) for n in _part(raw, asset(physics[i]) if physics and i < len(physics) else None, nodes_assets,
                                                states(params[i]) if params and i < len(params) else None, script,
                                                rig_vm.load(rigs[i]) if rigs and i < len(rigs) and rigs[i] else None,
                                                bool(clothed and i < len(clothed) and clothed[i]))]
    return out
