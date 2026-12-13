"""The SkeletalMesh data interface as a GPU script reads its bones and sockets: the poses the replay was told
(niagara.interfaces.Skeleton), laid out as the engine's sampling-bone buffers (UE 5.8 NiagaraDataInterfaceSkeletalMesh).

The buffers hold the filtered bones first, then the filtered sockets (from FilteredSocketBoneOffset); three float4s
each: position, rotation (quaternion xyzw), scale (w: parent index). Without filtered bones one bone stands at the
character's origin (the CPU replay's answer for a bone it doesn't know)."""
import struct

import numpy as np

from .niagara_dxbc import U
from .niagara_vm import F
from .niagara.interfaces import quaternion

# offsets in the interface's struct (44.00 = UE 5.8)
CURR_BONES, PREV_BONES, FILTERED = 48, 56, 184
NUM_BONES, NUM_FILTERED, NUM_UNFILTERED, RANDOM_MAX, EXCLUDE = 164, 168, 172, 176, 180
NUM_SOCKETS, SOCKET_OFFSET = 192, 196
TRANSFORM, PREV_TRANSFORM, ROTATION, PREV_ROTATION, INV_DT = 240, 304, 368, 384, 400


def entries(skeleton):
    """The names' indices in buffer order: the bones (or None, the origin) then the sockets; and the sockets' offset."""
    bones = list(range(len(skeleton.bones))) or [None]
    return bones + [len(skeleton.bones) + s for s in range(len(skeleton.sockets))], len(bones)


def bone_buffer(skeleton, pose):
    """One pose's sampling-bone buffer: float4 rows (as uint32, one column per component)."""
    order, _ = entries(skeleton)
    rows = np.zeros((3 * len(order), 4), F)
    for k, index in enumerate(order):
        held = skeleton.held(pose, index) if index is not None else None
        position, rotation = held if held else ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0))
        rows[3 * k, :3] = position
        rows[3 * k + 1] = rotation
        rows[3 * k + 2, :3] = 1.0
        rows[3 * k + 2, 3] = np.int32(-1).view(np.float32)     # no parent
    return rows.view(U)


def _rotation(m):
    rows = m[:3, :3]
    return quaternion(rows / np.maximum(np.linalg.norm(rows, axis=1, keepdims=True), 1e-9))


def fill(image, at, skeleton):
    system = skeleton.system
    order, sockets_at = entries(skeleton)
    struct.pack_into("<iiiii", image, at + NUM_BONES, sockets_at, len(skeleton.bones), 0, sockets_at - 1, -1)
    struct.pack_into("<ii", image, at + NUM_SOCKETS, len(skeleton.sockets), sockets_at)
    struct.pack_into("<16f", image, at + TRANSFORM, *np.asarray(system.component, np.float64).ravel())
    struct.pack_into("<16f", image, at + PREV_TRANSFORM, *np.asarray(system.component_before, np.float64).ravel())
    struct.pack_into("<4f", image, at + ROTATION, *_rotation(system.component))
    struct.pack_into("<4f", image, at + PREV_ROTATION, *_rotation(system.component_before))
    struct.pack_into("<f", image, at + INV_DT, 1.0 / max(system.dt, 1e-6))


def resource(skeleton, offset):
    system = skeleton.system
    if offset == CURR_BONES:
        return bone_buffer(skeleton, system.pose)
    if offset == PREV_BONES:
        return bone_buffer(skeleton, system.pose_before)
    if offset == FILTERED:
        return np.arange(max(len(skeleton.bones), 1), dtype=U)
    return None
