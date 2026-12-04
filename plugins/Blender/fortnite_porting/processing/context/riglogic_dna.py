"""A complete DNA for UE's RigLogic from a 3L head's .rigdna.

Fortnite cooks the DNA with an empty behavior layer and keeps the behavior in RigLogic's runtime dump after it
(riglogic_read). This rebuilds the behavior layer (controls, PSDs, joint groups, blend shape channels, animated maps)
from the dump and writes the DNA again with every other layer as cooked: dna::BinaryStreamReader reads it and UE's
RigLogic drives the face from it. Its frame is the cooked one (Maya's); UE matches the game's bone frames in its legacy
space (UDNAAsset::RestoreLegacyUEMHCCompatibility), translations in cm.

Layout (UE 5.8 RigLogicLib dna/DNA.h): "DNA", generation and version (u16 each), an index of layers (id, version,
offset, size; offsets from the start of the DNA), then the layers. Big-endian, array sizes u32."""
import os
import struct

from . import riglogic_read as rl


class _W:
    def __init__(self):
        self.b = bytearray()

    def u16(self, v):
        self.b += struct.pack(">H", v)

    def u32(self, v):
        self.b += struct.pack(">I", v)

    def vu16(self, items):
        self.u32(len(items))
        self.b += struct.pack(">%dH" % len(items), *items)

    def vf32(self, items):
        self.u32(len(items))
        self.b += struct.pack(">%df" % len(items), *items)

    def table(self, t):
        """A conditional table (RawConditionalTable)."""
        self.vu16(t["inputIndices"])
        self.vu16(t["outputIndices"])
        for k in ("fromValues", "toValues", "slopeValues", "cutValues"):
            self.vf32(t[k])


def _index(data, base):
    """The cooked DNA's version and layers: [(id, version, bytes)] in index order."""
    gen, ver = struct.unpack_from(">HH", data, base + 3)
    n = struct.unpack_from(">I", data, base + 7)[0]
    layers = []
    for k in range(n):
        lid, lver, off, size = struct.unpack_from(">4sIII", data, base + 11 + 16 * k)
        layers.append((lid, lver, bytes(data[base + off:base + off + size])))
    return gen, ver, layers


def _frame_signs(dna_axes, runtime_axes):
    """Per-attribute signs taking the runtime's rows back to the DNA's frame. RigLogic converted them at load (dna
    types/CoordinateSystemConverter); for axes that only flip (S = diag(s)), t_i *= s_i and an Euler angle about i
    takes the product of the two other signs; scale keeps its sign."""
    if [a // 2 for a in dna_axes] != [a // 2 for a in runtime_axes]:
        raise rl.RigLogicError("runtime frame %s is not a flip of the DNA's %s" % (runtime_axes, dna_axes))
    s = [1 if a == b else -1 for a, b in zip(dna_axes, runtime_axes)]
    return s + [s[1] * s[2], s[0] * s[2], s[0] * s[1]] + [1, 1, 1]


def _joint_groups(dump, lods, signs):
    """The DNA's joint groups from the runtime's padded blocks: (lods, inputs, outputs, values row-major, joints)."""
    js, meta, cfg = dump["joints"], dump["metadata"], dump["configuration"]
    per_joint = cfg["translationType"] + (4 if cfg["rotationType"] == "Quaternions" else 3) + cfg["scaleType"]
    heights = rl._block_heights(js["groups"], js["lodRegions"], meta["lodCount"])
    if not heights:
        raise rl.RigLogicError("no block height fits the joint groups")
    groups = []
    for g in js["groups"]:
        regions = js["lodRegions"][g["lodsOffset"]:g["lodsOffset"] + lods]
        rows = regions[0]["rows"][0] if g["rowCount"] else 0
        if not rows:
            groups.append(([0] * lods, [], [], [], []))
            continue
        m = rl._group_matrix(js["values"], g, heights[0])
        cols = g["colCount"]
        ins = js["inputIndices"][g["inputIndicesOffset"]:g["inputIndicesOffset"] + cols]
        outs = []
        for o in js["outputIndices"][g["outputIndicesOffset"]:g["outputIndicesOffset"] + rows]:
            joint, attr = rl._joint_attr(o, per_joint)
            if attr is None:
                raise rl.RigLogicError("a quaternion w row")
            outs.append(joint * 9 + attr)
        values = [v * signs[o % 9] for row, o in zip(m[:rows], outs) for v in row]
        groups.append(([r["rows"][0] for r in regions], ins, outs, values, sorted({o // 9 for o in outs})))
    return groups


def behavior(data):
    """The behavior layer (RawBehavior, file version 2.2+) rebuilt from the dump after the cooked DNA."""
    base = rl._find_dna(data)
    dna = rl._read_dna(data, base)
    dump = rl._read_dump(data, dna["end"])
    meta = dump["metadata"]
    for k in ("mlControlCount", "rbfControlCount", "twistCount", "swingCount"):
        if meta[k]:
            raise rl.RigLogicError("%s: not written" % k)
    lods, raw = meta["lodCount"], meta["rawControlCount"]
    w = _W()
    # controls: GUI-to-raw table, then each corrective as rows (output) x columns (inputs), its weight on the first
    psd = dump["psd"]
    w.u16(meta["psdControlCount"])
    w.table(dump["controls"]["guiToRaw"])
    rows, cols, vals = [], [], []
    for i, p in enumerate(psd["psds"] if psd else []):
        inputs = psd["inputs"][p["offset"]:p["offset"] + p["size"]]
        rows += [psd["min"] + i] * len(inputs)
        cols += inputs
        vals += [p["weight"]] + [1.0] * (len(inputs) - 1)
    w.vu16(rows)
    w.vu16(cols)
    w.vf32(vals)
    # joints: 9 attributes a joint (tx ty tz rx ry rz sx sy sz), one column per raw control and corrective
    w.u16(len(dna["joints"]) * 9)
    w.u16(raw + meta["psdControlCount"])
    groups = _joint_groups(dump, lods, _frame_signs(dna["axes"], meta["coordinateSystem"]))
    w.u32(len(groups))
    for g_lods, ins, outs, values, joints in groups:
        w.vu16(g_lods)
        w.vu16(ins)
        w.vu16(outs)
        w.vf32(values)
        w.vu16(joints)
    shapes = dump["blendShapes"] or {"lods": [0] * lods, "inputIndices": [], "outputIndices": []}
    w.vu16(shapes["lods"])
    w.vu16(shapes["inputIndices"])
    w.vu16(shapes["outputIndices"])
    maps = dump["animatedMaps"]
    w.vu16(maps["lods"] if maps else [0] * lods)
    w.table(maps["table"] if maps else {k: [] for k in ("inputIndices", "outputIndices", "fromValues", "toValues",
                                                         "slopeValues", "cutValues")})
    return bytes(w.b)


def full(data):
    """The cooked DNA with its behavior layer filled in, as a .dna file's bytes."""
    base = rl._find_dna(data)
    gen, ver, layers = _index(data, base)
    if gen != 2 or ver < 2:
        raise rl.RigLogicError("DNA version %d.%d" % (gen, ver))
    bhvr = behavior(data)
    layers = [(lid, lver, bhvr if lid == b"bhvr" else body) for lid, lver, body in layers]
    if not any(lid == b"bhvr" for lid, _, _ in layers):
        layers.append((b"bhvr", 0x10001, bhvr))
    out = bytearray(b"DNA" + struct.pack(">HHI", gen, ver, len(layers)))
    off = len(out) + 16 * len(layers)
    for lid, lver, body in layers:
        out += struct.pack(">4sIII", lid, lver, off, len(body))
        off += len(body)
    for _, _, body in layers:
        out += body
    return bytes(out)


def write_beside(rigdna):
    """Writes <name>.dna beside the .rigdna (kept while newer than it) and returns its path."""
    path = os.path.splitext(rigdna)[0] + ".dna"
    if not os.path.exists(path) or os.path.getmtime(path) < os.path.getmtime(rigdna):
        with open(rigdna, "rb") as f:
            data = f.read()
        try:
            out = full(data)
        except (struct.error, IndexError, KeyError, ValueError) as e:
            raise rl.RigLogicError("%s: %s" % (type(e).__name__, e)) from e
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(out)
        os.replace(tmp, path)
    return path
