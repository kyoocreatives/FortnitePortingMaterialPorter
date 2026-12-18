"""Which material texture each texture register of a compiled shader holds, from the code's resource table."""
import re

END = 0xFFFFFFFF
# resources a texture of each kind takes in the material uniform buffer: the texture and its sampler
# (a sparse volume texture: page table, two physical textures, sampler)
SPAN = {"SparseVolume": 4}


def entries(stream):
    """[(buffer index, resource index, register)] of a UE resource table token stream."""
    stream = list(stream or [])
    start = next((v for v in stream if v), 0)
    return [(v >> 24, (v >> 8) & 0xFFFF, v & 0xFF) for v in stream[start:] if v != END]


# GPUScene buffers by their place in the Scene uniform buffer (the same in every shader; registers differ by stage)
SCENE_RESOURCES = {3: "instance", 4: "payload", 5: "primitive"}


def scene_buffers(binds):
    """{t register: "instance" | "payload" | "primitive"} for the GPUScene buffers a shader reads, or None
    when its resource table doesn't name the Scene buffer."""
    scene = [int(b.split(":")[0]) for b in (binds or {}).get("Buffers") or [] if b.endswith(":Scene")]
    if not scene:
        return None
    return {reg: SCENE_RESOURCES[res] for ub, res, reg in entries(binds.get("Srvs")) if ub == scene[0] and res in SCENE_RESOURCES}


def material_buffer_index(binds, cb_sizes):
    """The material uniform buffer's index: the one its textures name that is no named (global) buffer; a shader
    that reads no material constant has no cbuffer for it to size."""
    named = {int(b.split(":")[0]) for b in (binds or {}).get("Buffers") or [] if ":" in b}
    ubs = {ub for ub, res, reg in entries((binds or {}).get("Textures"))} - named
    if ubs:
        return max(ubs)
    return max(cb_sizes) if cb_sizes else -1


def material_textures(binds, hints, material_cb):
    """{t register: index into hints["textures"]} for the material uniform buffer's textures.
    Its layout has each texture parameter in hints order (by kind: 2D, cube, arrays, volume), then its sampler."""
    first, at = {}, 0
    for i, t in enumerate(hints.get("textures") or []):
        if (t.get("kind") or "2D") == "Virtual":
            continue        # virtual textures sit apart (page tables, physical textures)
        first[at] = i
        at += SPAN.get(t.get("kind"), 2)
    out = {}
    for ub, res, reg in entries((binds or {}).get("Textures")):
        if ub == material_cb and res in first:
            out[reg] = first[res]
    return out


def texture_dims(ll_text):
    """{t register: dim} from a disassembly's resource bindings."""
    return {int(reg): dim for fmt, dim, reg in re.findall(r";\s+texture\s+(\S+)\s+(\S+)\s+T\d+\s+t(\d+)\s+\d+", ll_text)}
