"""The small skeletal controls in Fortnite's anim blueprints, after a RigidBody node or alone as an outfit's pose
correctives: Constraint (a bone pulled toward weighted targets with their reference-pose offsets), ModifyBone
(translation and rotation set or added in a chosen space), LookAt (a bone's axis turned toward a bone) and CopyBone
(component space), as the engine evaluates them. Same interface as the other replayed nodes; scale is not carried."""
import math

from mathutils import Quaternion, Vector

from ...logger import Log
from .dynamics_solver import compose, relative
from .rigid_bodies import rotator

ZERO_WEIGHT = 0.00001
IDENTITY = (Quaternion(), Vector((0.0, 0.0, 0.0)))


def _scaled(t, w):
    return Quaternion([x * w for x in t[0]]), t[1] * w


def _blend(parts):
    """Weighted transforms as the engine blends them: weights scaled down only when they sum past 1, shortest-way
    rotations accumulated, then normalised."""
    total = sum(w for _, w in parts)
    if total <= ZERO_WEIGHT:
        return None
    k = 1.0 / total if total > 1.0 else 1.0
    q, p = _scaled(parts[0][0], parts[0][1] * k)
    for t, w in parts[1:]:
        r = t[0] if t[0].dot(q) >= 0.0 else -t[0]
        q = Quaternion([a + b * w * k for a, b in zip(q, r)])
        p = p + t[1] * (w * k)
    return q.normalized(), p


class BoneControl:
    def __init__(self, node, parent_of, rest):
        self.node, self.parent_of = node, parent_of
        self.data = []
        if node["kind"] == "constraint" and node["bone"] in rest:
            source = rest[node["bone"]]
            for setup, weight in zip(node["setups"], node["weights"]):
                if setup["target"] not in rest:
                    continue
                target = rest[setup["target"]] if setup["offset"] != "None" else IDENTITY
                kind = setup["type"]
                if kind not in ("Parent", "Translation", "Rotation"):
                    Log.info("    dynamics: %s's %s constraint is not replayed" % (node["bone"], kind))
                    continue
                if setup["offset"] == "None":
                    offset = IDENTITY       # the engine takes the target as it is
                elif kind == "Parent":
                    offset = relative(source, target)
                elif kind == "Translation":
                    offset = (Quaternion(), source[1] - target[1])
                else:
                    offset = (target[0].conjugated() @ source[0], Vector())
                self.data.append((setup, weight, offset))
        if node["kind"] == "modify_bone" and node["scale_mode"] != "Ignore":
            Log.info("    dynamics: %s's scale change is not replayed" % node["bone"])
        if node["kind"] == "look_at" and (node.get("socket") or node["interp_time"] > 0.0):
            Log.info("    dynamics: %s's look-at socket or easing is not replayed" % node["bone"])
        if node["kind"] == "copy_bone" and (node["scale"] or node["space"] not in ("ComponentSpace", "WorldSpace")):
            Log.info("    dynamics: %s's copy is replayed in component space, without scale" % node["bone"])

    def bones(self):
        extra = [s["target"] for s in self.node.get("setups", [])] + [self.node.get("target"), self.node.get("source")]
        parent = self.parent_of.get(self.node["bone"])
        return [self.node["bone"]] + [b for b in extra if b] + ([parent] if parent else [])

    def outputs(self):
        return [self.node["bone"]]

    def evaluate(self, dt, cs, root):
        bone = self.node["bone"]
        if bone not in cs:
            return {}
        kind = self.node["kind"]
        if kind == "constraint":
            return self._constraint(cs, bone)
        if kind == "look_at":
            return {bone: self._look_at(cs, bone)}
        if kind == "copy_bone":
            return self._copy(cs, bone)
        return {bone: self._modify(cs, bone)}

    def _look_at(self, cs, bone):
        """The engine's SolveAim: the shortest turn taking the look-at axis onto the target, clamped, kept off the
        look-up axis when it has one."""
        n, (q, p) = self.node, cs[bone]
        target = cs.get(n.get("target"))
        point = target[1] + target[0] @ Vector(n["location"]) if target else Vector(n["location"])
        axis = lambda a: (q @ Vector(a["axis"]) if a["local"] else Vector(a["axis"])).normalized()  # noqa: E731
        aim, to = axis(n["axis"]), (point - p)
        if aim.length < 1e-8 or to.length < 1e-8:
            return q, p
        to.normalize()
        clamp = math.radians(min(n["clamp"], 180.0))
        if n["clamp"] > ZERO_WEIGHT:
            angle = math.acos(max(-1.0, min(1.0, aim.dot(to))))
            if angle > clamp:
                to = (aim + (to - aim) * (clamp / angle)).normalized()
        if n["use_up"]:
            up = axis(n["up_axis"])
            to = (to - up * to.dot(up)).normalized()
        return aim.rotation_difference(to) @ q, p

    def _copy(self, cs, bone):
        n = self.node
        if n["source"] not in cs:
            return {}
        q, p = cs[bone]
        sq, sp = cs[n["source"]]
        return {bone: (sq if n["rotation"] else q, sp.copy() if n["translation"] else p)}

    def _constraint(self, cs, bone):
        parents, moves, turns = [], [], []
        for setup, weight, offset in self.data:
            if weight <= ZERO_WEIGHT or setup["target"] not in cs:
                continue
            target = cs[setup["target"]]
            kind = setup["type"]
            if kind == "Parent":
                parents.append((compose(offset, target), weight))
            elif kind == "Translation":
                moved = target[1] + offset[1]
                moves.append((Vector([moved[i] if setup["axes"][i] else 0.0 for i in range(3)]), weight))
            else:
                turns.append(((target[0] @ offset[0], Vector()), weight))
        if not (parents or moves or turns):
            return {}
        if parents:
            return {bone: _blend(parents)}
        q, p = cs[bone]
        if moves:
            total = sum(w for _, w in moves)
            k = 1.0 / total if total > 1.0 else 1.0
            p = sum((v * (w * k) for v, w in moves), Vector())
        if turns:
            q = _blend(turns)[0]
        return {bone: (q, p)}

    def _space(self, cs, bone, space):
        if space == "ParentBoneSpace":
            parent = self.parent_of.get(bone)
            return cs.get(parent) if parent else None
        if space == "BoneSpace":
            return cs[bone]
        return None         # component and world space (the component sits at the origin)

    def _modify(self, cs, bone):
        n, t = self.node, cs[bone]
        if n["rotation_mode"] != "Ignore":
            frame = self._space(cs, bone, n["rotation_space"])
            local = relative(t, frame) if frame else t
            turn = rotator(*n["rotation"])
            local = (turn @ local[0] if n["rotation_mode"] == "Additive" else turn, local[1])
            t = compose(local, frame) if frame else local
        if n["translation_mode"] != "Ignore":
            frame = self._space(cs, bone, n["translation_space"])
            local = relative(t, frame) if frame else t
            move = Vector(n["translation"])
            local = (local[0], local[1] + move if n["translation_mode"] == "Additive" else move)
            t = compose(local, frame) if frame else local
        return t
