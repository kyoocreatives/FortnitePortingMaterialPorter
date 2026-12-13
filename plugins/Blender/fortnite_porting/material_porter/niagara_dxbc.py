"""A compute shader as Direct3D 11 compiles it (DXBC, shader model 5), read and run on the CPU.

A GPU emitter's simulation is a compute shader the cook keeps only compiled. This reads its
bytecode (the SHEX chunk: declarations, then instructions of tokens) and runs it with numpy, every
thread of every group a lane: each instruction runs on all lanes at once under the mask of lanes
its branches let through, so a group barrier holds by itself. Registers keep raw 32-bit words
(uint32), viewed as floats where an instruction works on floats.

Buffers are 1-D uint32 arrays (Niagara's are single-channel: R32 floats or ints), group shared
memory one array per group. Textures (sample_l) are objects with a sample(coordinates, level)
method, given by the caller.
"""
import struct

import numpy as np

from .niagara_vm import Unsupported

F, I, U = np.float32, np.int32, np.uint32


# opcodes (d3d11TokenizedProgramFormat.hpp)
OPS = {
    0: "add", 1: "and", 2: "break", 3: "breakc", 6: "case", 7: "continue", 8: "continuec", 10: "default",
    14: "div", 15: "dp2", 16: "dp3", 17: "dp4", 18: "else", 21: "endif", 22: "endloop", 23: "endswitch",
    24: "eq", 25: "exp", 26: "frc", 27: "ftoi", 28: "ftou", 29: "ge", 30: "iadd", 31: "if", 32: "ieq",
    33: "ige", 34: "ilt", 35: "imad", 36: "imax", 37: "imin", 38: "imul", 39: "ine", 40: "ineg", 41: "ishl",
    42: "ishr", 43: "itof", 45: "ld", 47: "log", 48: "loop", 49: "lt", 50: "mad", 51: "min", 52: "max",
    53: "customdata", 54: "mov", 55: "movc", 56: "mul", 57: "ne", 58: "nop", 59: "not", 60: "or",
    61: "resinfo", 62: "ret", 63: "retc", 64: "round_ne", 65: "round_ni", 66: "round_pi", 67: "round_z",
    68: "rsq", 69: "sample", 72: "sample_l", 73: "sample_d", 74: "sample_b", 75: "sqrt", 76: "switch",
    77: "sincos", 78: "udiv", 79: "ult", 80: "uge", 81: "umul", 82: "umad", 83: "umax", 84: "umin",
    85: "ushr", 86: "utof", 87: "xor", 104: "dcl_temps", 105: "dcl_indexable_temp", 109: "gather4",
    121: "bufinfo", 129: "rcp", 130: "f32tof16", 131: "f16tof32", 132: "uaddc", 133: "usubb", 134: "countbits",
    135: "firstbit_hi", 136: "firstbit_lo", 137: "firstbit_shi", 138: "ubfe", 139: "ibfe", 140: "bfi",
    141: "bfrev", 142: "swapc", 155: "dcl_thread_group", 159: "dcl_tgsm_raw", 160: "dcl_tgsm_structured",
    163: "ld_uav_typed", 164: "store_uav_typed", 165: "ld_raw", 166: "store_raw", 167: "ld_structured",
    168: "store_structured", 169: "atomic_and", 170: "atomic_or", 171: "atomic_xor", 172: "atomic_cmp_store",
    173: "atomic_iadd", 174: "atomic_imax", 175: "atomic_imin", 176: "atomic_umax", 177: "atomic_umin",
    180: "imm_atomic_iadd", 181: "imm_atomic_and", 182: "imm_atomic_or", 183: "imm_atomic_xor",
    184: "imm_atomic_exch", 185: "imm_atomic_cmp_exch", 186: "imm_atomic_imax", 187: "imm_atomic_imin",
    188: "imm_atomic_umax", 189: "imm_atomic_umin", 190: "sync",
}
DECLARATIONS = set(range(88, 108)) | set(range(143, 163)) | {113, 114, 115, 116}

# operand types
TEMP, INPUT, INDEXABLE_TEMP, IMM32, IMM64, SAMPLER, RESOURCE, CB, ICB, NULL = 0, 1, 3, 4, 5, 6, 7, 8, 9, 13
UAV, TGSM, THREAD_ID, GROUP_ID, THREAD_IN_GROUP, THREAD_IN_GROUP_FLAT = 30, 31, 32, 33, 34, 35


class Operand:
    __slots__ = ("type", "comps", "mode", "mask", "swizzle", "index", "neg", "abs", "imm")

    def __repr__(self):
        return "Operand(%d %s %s)" % (self.type, self.index, self.swizzle if self.mode == 1 else self.mask)


class Instruction:
    __slots__ = ("op", "operands", "saturate", "nonzero", "extra")

    def __init__(self, op, operands, saturate, nonzero, extra=None):
        self.op, self.operands, self.saturate, self.nonzero, self.extra = op, operands, saturate, nonzero, extra

    def __repr__(self):
        return "%s %s" % (self.op, self.operands)


def chunk(container, name):
    """A DXBC container's chunk by four-letter name, or None."""
    count = struct.unpack_from("<I", container, 28)[0]
    for i in range(count):
        at = struct.unpack_from("<I", container, 32 + 4 * i)[0]
        if container[at:at + 4] == name:
            size = struct.unpack_from("<I", container, at + 4)[0]
            return container[at + 8:at + 8 + size]
    return None


class Shader:
    """A compute shader's declarations and instructions, from a DXBC container."""

    def __init__(self, container):
        code = chunk(container, b"SHEX") or chunk(container, b"SHDR")
        if code is None:
            raise Unsupported("no shader code (not a DXBC container)")
        t = np.frombuffer(code, U)
        self.temps, self.group, self.tgsm, self.indexable, self.icb = 0, (1, 1, 1), {}, {}, None
        self.cbs, self.textures, self.samplers = [], {}, []      # declared: constant buffers, t# -> dimension, s#
        self.code = []
        at, end = 2, min(int(t[1]), len(t))
        while at < end:
            token = int(t[at])
            opcode = token & 0x7FF
            length = (token >> 24) & 0x7F
            if opcode == 53:        # custom data: its own length follows
                length = int(t[at + 1])
                if (token >> 11) == 3:      # an immediate constant buffer
                    self.icb = t[at + 2:at + length].copy()
                at += length
                continue
            if length == 0:
                raise Unsupported("bad instruction token at %d" % at)
            body = t[at:at + length]
            if opcode in DECLARATIONS:
                self._declare(opcode, body)
            else:
                name = OPS.get(opcode)
                if name is None:
                    raise Unsupported("opcode %d" % opcode)
                k = 1
                while int(body[k - 1]) & 0x80000000 and k < length:      # extended opcode tokens
                    k += 1
                operands = []
                while k < length:
                    operand, k = self._operand(body, k)
                    operands.append(operand)
                self.code.append(Instruction(name, operands, bool(token & (1 << 13)), bool(token & (1 << 18))))
            at += length
        self._match()

    def _declare(self, opcode, body):
        if opcode == 89:
            self.cbs.append(self._operand(body, 1)[0].index[0])
        elif opcode == 88:
            self.textures[self._operand(body, 1)[0].index[0]] = (int(body[0]) >> 11) & 0x1F
        elif opcode == 90:
            self.samplers.append(self._operand(body, 1)[0].index[0])
        elif opcode == 104:
            self.temps = int(body[1])
        elif opcode == 155:
            self.group = (int(body[1]), int(body[2]), int(body[3]))
        elif opcode in (159, 160):
            operand, k = self._operand(body, 1)
            if opcode == 159:       # raw: bytes
                self.tgsm[operand.index[0]] = (4, int(body[k]) // 4)
            else:                   # structured: stride, count
                self.tgsm[operand.index[0]] = (int(body[k]), int(body[k + 1]))
        elif opcode == 105:
            self.indexable[int(body[1])] = (int(body[2]), int(body[3]))

    def _operand(self, t, k):
        token = int(t[k])
        k += 1
        o = Operand()
        o.comps = (0, 1, 4, 0)[token & 3]
        o.mode = (token >> 2) & 3
        data = (token >> 4) & 0xFF
        o.mask = tuple(bool(data & (1 << c)) for c in range(4)) if o.mode == 0 else None
        o.swizzle = tuple((data >> (2 * c)) & 3 for c in range(4)) if o.mode == 1 else (
            (data & 3,) * 4 if o.mode == 2 else (0, 1, 2, 3))
        if o.comps == 1:
            o.swizzle = (0, 0, 0, 0)
        o.type = (token >> 12) & 0xFF
        dims = (token >> 20) & 3
        reps = [(token >> (22 + 3 * d)) & 7 for d in range(dims)]
        o.neg = o.abs = False
        if token & 0x80000000:
            ext = int(t[k])
            k += 1
            if ext & 0x3F == 1:
                modifier = (ext >> 6) & 0xFF
                o.neg, o.abs = modifier in (1, 3), modifier in (2, 3)
        o.imm = None
        if o.type == IMM32:
            o.imm = np.array(t[k:k + o.comps], U)
            k += o.comps
        elif o.type == IMM64:
            raise Unsupported("64-bit immediates")
        o.index = []
        for rep in reps:
            if rep == 0:
                o.index.append(int(t[k]))
                k += 1
            elif rep in (2, 3):
                base = 0
                if rep == 3:
                    base = int(t[k])
                    k += 1
                relative, k = self._operand(t, k)
                o.index.append((base, relative))
            else:
                raise Unsupported("64-bit operand index")
        return o, k

    def _match(self):
        """Each branch instruction's partners (if, else, endif / loop, endloop / switch, cases, endswitch)."""
        self.match, stack = {}, []
        for i, ins in enumerate(self.code):
            if ins.op in ("if", "loop", "switch"):
                stack.append([i])
            elif ins.op in ("else", "case", "default"):
                stack[-1].append(i)
            elif ins.op in ("endif", "endloop", "endswitch"):
                group = stack.pop() + [i]
                for j in group:
                    self.match[j] = group


class Machine:
    """One dispatch of a shader over `groups` thread groups along x. cb: constant buffers (slot -> uint32 array
    of 4-word registers, shape (n, 4)); srv, uav: slot -> uint32 array (typed and raw buffers) or texture object;
    samplers: slot -> anything the textures take."""

    def __init__(self, shader, groups, cb, srv, uav, samplers=None):
        self.s, self.cb, self.srv, self.uav, self.samplers = shader, cb, srv, uav, samplers or {}
        gx, gy, gz = shader.group
        size = gx * gy * gz
        self.n = n = groups * size
        lane = np.arange(n, dtype=U)
        local = lane % size
        self.gid = lane // size
        tx, ty, tz = local % gx, (local // gx) % gy, local // (gx * gy)
        zero = np.zeros(n, U)
        self.inputs = {
            THREAD_IN_GROUP: (tx, ty, tz, zero),
            THREAD_ID: (self.gid * gx + tx, ty, tz, zero),
            GROUP_ID: (self.gid, zero, zero, zero),
            THREAD_IN_GROUP_FLAT: (local, local, local, local),
        }
        self.r = np.zeros((max(shader.temps, 1), 4, n), U)
        self.x = {i: np.zeros((size_, 4, n), U) for i, (size_, _) in shader.indexable.items()}
        self.g = {i: np.zeros(groups * count * (stride // 4), U) for i, (stride, count) in shader.tgsm.items()}

    # --- operands --------------------------------------------------------------------------------
    def _index(self, index):
        """An operand index: a number, or an array per lane (relative addressing)."""
        if isinstance(index, int):
            return index
        base, relative = index
        return self._read1(relative).astype(np.int64) + base

    def _read1(self, o):
        """The first selected component of an operand, as uint32 per lane (or a scalar)."""
        return self.read(o)[0]

    def read(self, o, mask=(True, True, True, True), kind="f"):
        """An operand's components as a list of 4 (uint32 arrays or 0-d), laid out for a destination mask."""
        t = o.type
        if t == IMM32:
            raw = [o.imm[min(c, len(o.imm) - 1)] for c in range(4)] if len(o.imm) == 4 else [o.imm[0]] * 4
            comps = [np.asarray(v, U) for v in raw]
        elif t == TEMP:
            comps = list(self.r[o.index[0]])
        elif t == CB:
            buffer = self.cb[o.index[0]]
            row = self._index(o.index[1])
            if isinstance(row, int):
                comps = [np.asarray(buffer[row, c] if row < len(buffer) else 0, U) for c in range(4)]
            else:
                row = np.clip(row, 0, len(buffer) - 1)
                comps = [buffer[row, c] for c in range(4)]
        elif t == ICB:
            row = self._index(o.index[0])
            data = self.s.icb.reshape(-1, 4)
            if isinstance(row, int):
                comps = [np.asarray(data[row, c], U) for c in range(4)]
            else:
                row = np.clip(row, 0, len(data) - 1)
                comps = [data[row, c] for c in range(4)]
        elif t == INDEXABLE_TEMP:
            regs = self.x[o.index[0]]
            row = self._index(o.index[1])
            if isinstance(row, int):
                comps = list(regs[row])
            else:
                row = np.clip(row, 0, len(regs) - 1)
                lanes = np.arange(self.n)
                comps = [regs[row, c, lanes] for c in range(4)]
        elif t in self.inputs:
            comps = list(self.inputs[t])
        else:
            raise Unsupported("operand type %d" % t)
        sw = o.swizzle
        out = [comps[sw[c]] for c in range(4)]
        if o.abs or o.neg:
            if kind == "f":
                out = [self._fmod(v, o.abs, o.neg) for v in out]
            elif o.neg:
                out = [(-(v.view(I))).view(U) for v in out]
        return out

    @staticmethod
    def _fmod(v, absolute, negate):
        f = np.asarray(v).view(F)
        if absolute:
            f = np.abs(f)
        if negate:
            f = -f
        return f.view(U)

    def write(self, o, values, active, full, saturate=False):
        """Masked components of a destination register: values (list of 4) where the lane is active."""
        t = o.type
        if t == NULL:
            return
        if t == TEMP:
            regs = self.r[o.index[0]]
        elif t == INDEXABLE_TEMP:
            row = self._index(o.index[1])
            if not isinstance(row, int):
                raise Unsupported("relative write to an indexable register")
            regs = self.x[o.index[0]][row]
        else:
            raise Unsupported("destination type %d" % t)
        # a source read from the destination register is a view of it: copy it before any component is written
        values = [np.array(v) if o.mask[c] and np.may_share_memory(v, regs) else v for c, v in enumerate(values)]
        for c in range(4):
            if not o.mask[c]:
                continue
            v = values[c]
            if saturate:
                v = np.clip(np.nan_to_num(np.asarray(v).view(F)), 0, 1).astype(F).view(U)
            if full:
                regs[c] = v
            else:
                regs[c] = np.where(active, v, regs[c])

    # --- execution -------------------------------------------------------------------------------
    def run(self):
        code, match = self.s.code, self.s.match
        n = self.n
        everyone = np.ones(n, bool)
        mask = everyone.copy()
        done = np.zeros(n, bool)       # lanes that returned
        stack = []      # [kind, parent mask, ...]
        pc = 0
        with np.errstate(all="ignore"):
            while pc < len(code):
                ins = code[pc]
                op = ins.op
                if op == "if":
                    c = self._read1(ins.operands[0]) != 0
                    if not ins.nonzero:
                        c = ~c
                    stack.append(["if", mask, c])
                    mask = mask & c
                    if not mask.any():
                        g = match[pc]
                        pc = g[1] if len(g) == 3 else g[-1]
                        continue
                elif op == "else":
                    _, parent, c = stack[-1]
                    mask = parent & ~c & ~self._dead(stack) & ~done
                    if not mask.any():
                        pc = match[pc][-1]
                        continue
                elif op == "endif":
                    _, parent, _ = stack.pop()
                    mask = parent & ~self._dead(stack) & ~done
                elif op == "loop":
                    stack.append(["loop", mask, pc, np.zeros(n, bool), np.zeros(n, bool)])
                elif op == "endloop":
                    loop = stack[-1]
                    loop[4][:] = False      # continued lanes run again
                    mask = loop[1] & ~loop[3] & ~self._dead(stack[:-1]) & ~done
                    if mask.any():
                        pc = loop[2] + 1
                        continue
                    stack.pop()
                    mask = loop[1] & ~self._dead(stack) & ~done
                elif op in ("break", "breakc", "continue", "continuec"):
                    c = everyone if op in ("break", "continue") else self._test(ins)
                    hit = mask & c
                    if op.startswith("continue"):
                        next(e for e in reversed(stack) if e[0] == "loop")[4] |= hit
                    else:
                        next(e for e in reversed(stack) if e[0] in ("loop", "switch"))[3] |= hit
                    mask = mask & ~hit
                elif op == "switch":
                    selector = self._read1(ins.operands[0])
                    stack.append(["switch", mask, selector, np.zeros(n, bool), np.zeros(n, bool)])
                    mask = np.zeros(n, bool)
                elif op in ("case", "default"):
                    sw = stack[-1]
                    if op == "case":
                        hit = sw[1] & (sw[2] == ins.operands[0].imm[0])
                    else:
                        group = match[pc]
                        hit = sw[1].copy()
                        for j in group[1:-1]:
                            if code[j].op == "case":
                                hit &= sw[2] != code[j].operands[0].imm[0]
                    sw[4] |= hit        # fall through: a lane taken stays taken until a break
                    mask = sw[4] & ~sw[3] & ~self._dead(stack[:-1]) & ~done
                elif op == "endswitch":
                    sw = stack.pop()
                    mask = sw[1] & ~self._dead(stack) & ~done
                elif op in ("ret", "retc"):
                    c = everyone if op == "ret" else self._test(ins)
                    done = done | (mask & c)
                    mask = mask & ~c
                    if op == "ret" and not stack:
                        break
                elif op in ("sync", "nop"):
                    pass
                elif mask.any():
                    self.exec(ins, mask, mask.all())
                pc += 1

    def _test(self, ins):
        c = self._read1(ins.operands[0]) != 0
        return c if ins.nonzero else ~c

    def _dead(self, stack):
        dead = None
        for e in stack:
            if e[0] == "loop":
                d = e[3] | e[4]
            elif e[0] == "switch":
                d = e[3]
            else:
                continue
            dead = d if dead is None else dead | d
        return dead if dead is not None else np.zeros(self.n, bool)

    def exec(self, ins, m, full):
        handler = getattr(self, "op_" + ins.op, None)
        if handler is not None:
            return handler(ins, m, full)
        fn = ALU.get(ins.op)
        if fn is None:
            raise Unsupported(ins.op)
        kind, f = fn
        d = ins.operands[0]
        src = [self.read(o, d.mask, kind) for o in ins.operands[1:]]
        out = [None] * 4
        for c in range(4):
            if d.mask is None or d.mask[c]:
                out[c] = f(*[s[c] for s in src])
        self.write(d, out, m, full, ins.saturate)

    # --- instructions with more than one result, or with memory ---------------------------------
    def op_dp2(self, ins, m, full):
        self._dot(ins, m, full, 2)

    def op_dp3(self, ins, m, full):
        self._dot(ins, m, full, 3)

    def op_dp4(self, ins, m, full):
        self._dot(ins, m, full, 4)

    def _dot(self, ins, m, full, k):
        a, b = self.read(ins.operands[1]), self.read(ins.operands[2])
        total = None
        for c in range(k):
            p = np.asarray(a[c]).view(F) * np.asarray(b[c]).view(F)
            total = p if total is None else total + p
        v = np.asarray(total, F).view(U)
        self.write(ins.operands[0], [v] * 4, m, full, ins.saturate)

    def op_sincos(self, ins, m, full):
        s, c = ins.operands[0], ins.operands[1]
        mask = s.mask if s.type != NULL else c.mask
        x = [np.asarray(v).view(F) for v in self.read(ins.operands[2], mask)]
        sin, cos = [np.sin(v).astype(F).view(U) for v in x], [np.cos(v).astype(F).view(U) for v in x]     # both before either is written
        self.write(s, sin, m, full, ins.saturate)
        self.write(c, cos, m, full, ins.saturate)

    def op_udiv(self, ins, m, full):
        q, r = ins.operands[0], ins.operands[1]
        mask = q.mask if q.type != NULL else r.mask
        a, b = self.read(ins.operands[2], mask, "u"), self.read(ins.operands[3], mask, "u")
        quotient = [np.where(y == 0, U(0xFFFFFFFF), x // np.maximum(y, 1)).astype(U) for x, y in zip(a, b)]
        remainder = [np.where(y == 0, U(0xFFFFFFFF), x % np.maximum(y, 1)).astype(U) for x, y in zip(a, b)]
        self.write(q, quotient, m, full)
        self.write(r, remainder, m, full)

    def op_imul(self, ins, m, full):
        self._mul(ins, m, full, True)

    def op_umul(self, ins, m, full):
        self._mul(ins, m, full, False)

    def _mul(self, ins, m, full, signed):
        hi, lo = ins.operands[0], ins.operands[1]
        mask = lo.mask if lo.type != NULL else hi.mask
        a, b = self.read(ins.operands[2], mask, "i"), self.read(ins.operands[3], mask, "i")
        if signed:
            wide = [np.asarray(x).view(I).astype(np.int64) * np.asarray(y).view(I).astype(np.int64) for x, y in zip(a, b)]
        else:
            wide = [np.asarray(x).astype(np.uint64) * np.asarray(y).astype(np.uint64) for x, y in zip(a, b)]
        if lo.type != NULL:
            self.write(lo, [(w & 0xFFFFFFFF).astype(U) for w in wide], m, full)
        if hi.type != NULL:
            self.write(hi, [((w >> 32) & 0xFFFFFFFF).astype(U) for w in wide], m, full)

    def op_swapc(self, ins, m, full):
        d0, d1, c, a, b = ins.operands
        cond, x, y = self.read(c, d0.mask, "u"), self.read(a, d0.mask, "u"), self.read(b, d0.mask, "u")
        first = [np.where(k != 0, yy, xx) for k, xx, yy in zip(cond, x, y)]
        second = [np.where(k != 0, xx, yy) for k, xx, yy in zip(cond, x, y)]
        self.write(d0, first, m, full)
        self.write(d1, second, m, full)

    def _buffer(self, o):
        if o.type == RESOURCE:
            return self.srv[o.index[0]]
        if o.type == UAV:
            return self.uav[o.index[0]]
        raise Unsupported("buffer operand type %d" % o.type)

    def _load(self, buffer, address):
        address = np.asarray(address).astype(np.int64)
        if np.ndim(address) == 0:
            address = np.full(self.n, address)
        ok = (address >= 0) & (address < len(buffer))
        return np.where(ok, buffer[np.clip(address, 0, max(len(buffer) - 1, 0))] if len(buffer) else U(0), U(0)).astype(U)

    def op_ld(self, ins, m, full):
        d, address, resource = ins.operands
        buffer = self._buffer(resource)
        if not isinstance(buffer, np.ndarray):
            return self._texel(ins, m, full, buffer)
        at = self.read(address, kind="u")[0]
        if buffer.ndim == 2:        # a four-component buffer (Buffer<float4>)
            comps = [self._load(np.ascontiguousarray(buffer[:, c]), at) for c in range(4)]
        else:
            comps = [self._load(buffer, at), U(0), U(0), getattr(buffer, "one", U(0x3F800000))]
        self.write(d, [comps[resource.swizzle[c]] for c in range(4)], m, full)

    op_ld_uav_typed = op_ld

    def op_store_uav_typed(self, ins, m, full):
        resource, address, value = ins.operands
        buffer = self._buffer(resource)
        a = np.asarray(self.read(address, kind="u")[0]).astype(np.int64)
        v = self.read(value, kind="u")[0]
        a, v = np.broadcast_to(a, (self.n,)), np.broadcast_to(v, (self.n,))
        ok = m & (a >= 0) & (a < len(buffer))
        buffer[a[ok]] = v[ok]

    def _texel(self, ins, m, full, texture):
        d, address, resource = ins.operands
        coords = self.read(address, kind="i")
        v = texture.load(coords)
        self.write(d, [v[resource.swizzle[c]] for c in range(4)], m, full)

    def _memory(self, o):
        """(array, words per element, per-lane base word) of raw/structured memory: group shared or a buffer."""
        if o.type == TGSM:
            stride, count = self.s.tgsm[o.index[0]]
            return self.g[o.index[0]], (self.gid.astype(np.int64) * count * (stride // 4))
        return self._buffer(o), 0

    def op_ld_raw(self, ins, m, full):
        d, address, mem = ins.operands
        array, base = self._memory(mem)
        word = np.asarray(self.read(address, kind="u")[0]).astype(np.int64) // 4 + base
        comps = [self._load(array, word + k) for k in range(4)]
        self.write(d, [comps[mem.swizzle[c]] for c in range(4)], m, full)

    def op_ld_structured(self, ins, m, full):
        d, index, offset, mem = ins.operands
        array, base = self._memory(mem)
        stride = self.s.tgsm[mem.index[0]][0] if mem.type == TGSM else getattr(array, "stride", 4)
        word = (np.asarray(self.read(index, kind="u")[0]).astype(np.int64) * (stride // 4)
                + np.asarray(self.read(offset, kind="u")[0]).astype(np.int64) // 4 + base)
        comps = [self._load(array, word + k) for k in range(4)]
        self.write(d, [comps[mem.swizzle[c]] for c in range(4)], m, full)

    def _store_words(self, array, word, value_operand, mask_operand, m):
        values = self.read(value_operand, kind="u")
        word = np.broadcast_to(np.asarray(word), (self.n,))
        k = 0
        for c in range(4):
            if not mask_operand.mask[c]:
                continue
            w = word + k
            v = np.broadcast_to(values[c], (self.n,))
            ok = m & (w >= 0) & (w < len(array))
            array[w[ok]] = v[ok]
            k += 1

    def op_store_raw(self, ins, m, full):
        mem, address, value = ins.operands
        array, base = self._memory(mem)
        word = np.asarray(self.read(address, kind="u")[0]).astype(np.int64) // 4 + base
        self._store_words(array, word, value, mem, m)

    def op_store_structured(self, ins, m, full):
        mem, index, offset, value = ins.operands
        array, base = self._memory(mem)
        stride = self.s.tgsm[mem.index[0]][0] if mem.type == TGSM else getattr(array, "stride", 4)
        word = (np.asarray(self.read(index, kind="u")[0]).astype(np.int64) * (stride // 4)
                + np.asarray(self.read(offset, kind="u")[0]).astype(np.int64) // 4 + base)
        self._store_words(array, word, value, mem, m)

    def _address(self, mem, address):
        """An atomic's word address per lane: a typed buffer's element, or raw/structured memory's byte offset."""
        array, base = self._memory(mem)
        a = self.read(address, kind="u")
        if mem.type == UAV and not getattr(array, "raw", False):
            word = np.asarray(a[0]).astype(np.int64)
        elif mem.type == TGSM and self.s.tgsm[mem.index[0]][0] != 4 or getattr(array, "stride", 0):
            stride = self.s.tgsm[mem.index[0]][0] if mem.type == TGSM else array.stride
            word = np.asarray(a[0]).astype(np.int64) * (stride // 4) + np.asarray(a[1]).astype(np.int64) // 4 + base
        else:
            word = np.asarray(a[0]).astype(np.int64) // 4 + base
        return array, np.broadcast_to(word, (self.n,))

    def _atomic(self, ins, m, full, combine, returns):
        if returns:
            d, mem, address, *values = ins.operands
        else:
            mem, address, *values = ins.operands
        array, word = self._address(mem, address)
        vals = [np.broadcast_to(self.read(v, kind="u")[0], (self.n,)) for v in values]
        old = np.zeros(self.n, U)
        lanes = np.nonzero(m & (word >= 0) & (word < len(array)))[0]
        if combine == "add":
            # lanes adding to one address see the sum of those before them (in lane order)
            w = word[lanes]
            order = np.argsort(w, kind="stable")
            ws, vs = w[order], vals[0][lanes][order].astype(np.uint64)
            starts = np.r_[True, ws[1:] != ws[:-1]]
            csum = np.cumsum(vs)
            group_base = np.maximum.accumulate(np.where(starts, np.arange(len(ws)), 0))
            before = csum - vs - np.where(group_base > 0, csum[group_base - 1], 0)
            ref = array[ws].astype(np.uint64)
            res = np.empty(len(lanes), U)
            res[order] = ((ref + before) & 0xFFFFFFFF).astype(U)
            old[lanes] = res
            totals = np.zeros(len(array), np.uint64)
            np.add.at(totals, ws, vs)
            touched = np.unique(ws)
            array[touched] = ((array[touched].astype(np.uint64) + totals[touched]) & 0xFFFFFFFF).astype(U)
        else:
            for i in lanes:
                a = word[i]
                prev = array[a]
                old[i] = prev
                array[a] = combine(prev, *[v[i] for v in vals])
        if returns:
            self.write(d, [old] * 4, m, full)

    def op_imm_atomic_iadd(self, ins, m, full):
        self._atomic(ins, m, full, "add", True)

    def op_atomic_iadd(self, ins, m, full):
        self._atomic(ins, m, full, "add", False)

    def op_imm_atomic_umax(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: max(a, b), True)

    def op_imm_atomic_umin(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: min(a, b), True)

    def op_atomic_umax(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: max(a, b), False)

    def op_atomic_umin(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: min(a, b), False)

    def op_atomic_imax(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: a if np.int32(a.view(I)) >= np.int32(np.asarray(b, U).view(I)) else b, False)

    def op_imm_atomic_exch(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: b, True)

    def op_imm_atomic_cmp_exch(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, cmp, b: b if a == cmp else a, True)

    def op_atomic_cmp_store(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, cmp, b: b if a == cmp else a, False)

    def op_atomic_or(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: a | b, False)

    def op_atomic_and(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: a & b, False)

    def op_imm_atomic_or(self, ins, m, full):
        self._atomic(ins, m, full, lambda a, b: a | b, True)

    def op_bufinfo(self, ins, m, full):
        d, resource = ins.operands
        n = U(len(self._buffer(resource)))
        self.write(d, [np.asarray(n, U)] * 4, m, full)

    def op_resinfo(self, ins, m, full):
        d, level, resource = ins.operands
        texture = self._buffer(resource)
        size = [np.asarray(v, F).view(U) for v in texture.size()] + [np.asarray(1.0, F).view(U)]
        size = (size + [np.asarray(0, U)] * 4)[:4]
        self.write(d, [size[resource.swizzle[c]] for c in range(4)], m, full)

    def op_sample_l(self, ins, m, full):
        d, coords, resource, sampler, level = ins.operands
        texture = self._buffer(resource)
        uvw = [np.broadcast_to(np.asarray(v).view(F), (self.n,)) for v in self.read(coords)]
        lod = np.asarray(self.read(level)[0]).view(F)
        v = texture.sample(uvw, lod, self.samplers.get(sampler.index[0]))
        out = [np.asarray(c, F).view(U) for c in v]
        self.write(d, [out[resource.swizzle[c]] for c in range(4)], m, full, ins.saturate)

    def op_gather4(self, ins, m, full):
        """The 2x2 texels bilinear filtering would blend, one channel (the sampler's swizzle): (u0, v1), (u1, v1),
        (u1, v0), (u0, v0)."""
        d, coords, resource, sampler = ins.operands
        texture = self._buffer(resource)
        uv = [np.broadcast_to(np.asarray(v).view(F), (self.n,)) for v in self.read(coords)][:2]
        v = texture.gather(uv, sampler.swizzle[0])
        out = [np.asarray(c, F).view(U) for c in v]
        self.write(d, [out[resource.swizzle[c]] for c in range(4)], m, full, ins.saturate)

    def op_sample(self, ins, m, full):
        d, coords, resource, sampler = ins.operands
        texture = self._buffer(resource)
        uvw = [np.broadcast_to(np.asarray(v).view(F), (self.n,)) for v in self.read(coords)]
        v = texture.sample(uvw, np.zeros(self.n, F), self.samplers.get(sampler.index[0]))
        out = [np.asarray(c, F).view(U) for c in v]
        self.write(d, [out[resource.swizzle[c]] for c in range(4)], m, full, ins.saturate)


def _f(fn):
    return lambda *a: np.asarray(fn(*[np.asarray(x).view(F) for x in a]), F).view(U)


def _i(fn):
    return lambda *a: np.asarray(fn(*[np.asarray(x).view(I) for x in a])).astype(I).view(U)


def _u(fn):
    return lambda *a: np.asarray(fn(*[np.asarray(x, U) for x in a])).astype(np.uint64).astype(U)


def _b(fn, cast):
    return lambda *a: np.where(fn(*[cast(x) for x in a]), U(0xFFFFFFFF), U(0))


_fl = lambda x: np.asarray(x).view(F)
_in = lambda x: np.asarray(x).view(I)
_un = lambda x: np.asarray(x, U)


def _ubfe(w, o, x):
    w, o = np.asarray(w, U) & 31, np.asarray(o, U) & 31
    x = np.asarray(x, U).astype(np.uint64)
    return np.where(w == 0, U(0), ((x >> o.astype(np.uint64)) & ((np.uint64(1) << w.astype(np.uint64)) - np.uint64(1))).astype(U))


def _ibfe(w, o, x):
    w, o = np.asarray(w, U) & 31, np.asarray(o, U) & 31
    x = np.asarray(x, U).view(I).astype(np.int64)
    shifted = (x << (32 - (w + o)).astype(np.int64)) & 0xFFFFFFFF
    v = (shifted.astype(np.uint32).view(I).astype(np.int64)) >> (32 - w).astype(np.int64)
    return np.where(w == 0, U(0), np.where(w + o < 32, v.astype(I).view(U), (x >> o.astype(np.int64)).astype(I).view(U)))


def _bfi(w, o, x, y):
    w, o = (np.asarray(w, U) & 31).astype(np.uint64), (np.asarray(o, U) & 31).astype(np.uint64)
    bits = (((np.uint64(1) << w) - np.uint64(1)) << o) & np.uint64(0xFFFFFFFF)
    return (((np.asarray(x, U).astype(np.uint64) << o) & bits) | (np.asarray(y, U).astype(np.uint64) & ~bits & np.uint64(0xFFFFFFFF))).astype(U)


def _f32tof16(x):
    return np.asarray(x).view(F).astype(np.float16).view(np.uint16).astype(U)


def _f16tof32(x):
    return (np.asarray(x, U) & 0xFFFF).astype(np.uint16).view(np.float16).astype(F).view(U)


def _firstbit_hi(x):
    x = np.asarray(x, U)
    v = np.where(x == 0, -1, 31 - np.floor(np.log2(np.maximum(x, 1).astype(np.float64))).astype(np.int64))
    return np.asarray(v, np.int64).astype(I).view(U)


def _firstbit_lo(x):
    x = np.asarray(x, U).astype(np.int64)
    low = x & -x
    v = np.where(x == 0, -1, np.floor(np.log2(np.maximum(low, 1).astype(np.float64))).astype(np.int64))
    return np.asarray(v, np.int64).astype(I).view(U)


def _countbits(x):
    x = np.asarray(x, U).astype(np.uint64)
    c = np.zeros_like(x)
    for k in range(32):
        c += (x >> np.uint64(k)) & np.uint64(1)
    return c.astype(U)


def _bfrev(x):
    x = np.asarray(x, U).astype(np.uint64)
    r = np.zeros_like(x)
    for k in range(32):
        r |= ((x >> np.uint64(k)) & np.uint64(1)) << np.uint64(31 - k)
    return r.astype(U)


def _ftoi(x):
    return np.clip(np.nan_to_num(np.trunc(_fl(x).astype(np.float64))), -2 ** 31, 2 ** 31 - 1).astype(np.int64).astype(I).view(U)


def _ftou(x):
    return np.clip(np.nan_to_num(np.trunc(_fl(x).astype(np.float64))), 0, 2 ** 32 - 1).astype(np.uint64).astype(U)


ALU = {
    "mov": ("u", lambda a: np.asarray(a, U)),
    "movc": ("u", lambda c, a, b: np.where(np.asarray(c, U) != 0, a, b).astype(U)),
    "add": ("f", _f(lambda a, b: a + b)), "mul": ("f", _f(lambda a, b: a * b)), "mad": ("f", _f(lambda a, b, c: a * b + c)),
    "div": ("f", _f(lambda a, b: a / b)), "min": ("f", _f(np.fmin)), "max": ("f", _f(np.fmax)),
    "rsq": ("f", _f(lambda a: 1 / np.sqrt(a))), "sqrt": ("f", _f(np.sqrt)), "rcp": ("f", _f(lambda a: 1 / a)),
    "frc": ("f", _f(lambda a: a - np.floor(a))), "round_ni": ("f", _f(np.floor)), "round_pi": ("f", _f(np.ceil)),
    "round_z": ("f", _f(np.trunc)), "round_ne": ("f", _f(np.rint)), "exp": ("f", _f(np.exp2)), "log": ("f", _f(np.log2)),
    "lt": ("f", _b(lambda a, b: a < b, _fl)), "ge": ("f", _b(lambda a, b: a >= b, _fl)),
    "eq": ("f", _b(lambda a, b: a == b, _fl)), "ne": ("f", _b(lambda a, b: a != b, _fl)),
    "ilt": ("i", _b(lambda a, b: a < b, _in)), "ige": ("i", _b(lambda a, b: a >= b, _in)),
    "ieq": ("i", _b(lambda a, b: a == b, _un)), "ine": ("i", _b(lambda a, b: a != b, _un)),
    "ult": ("u", _b(lambda a, b: a < b, _un)), "uge": ("u", _b(lambda a, b: a >= b, _un)),
    "and": ("u", lambda a, b: np.asarray(a, U) & np.asarray(b, U)), "or": ("u", lambda a, b: np.asarray(a, U) | np.asarray(b, U)),
    "xor": ("u", lambda a, b: np.asarray(a, U) ^ np.asarray(b, U)), "not": ("u", lambda a: ~np.asarray(a, U)),
    "iadd": ("i", _u(lambda a, b: a.astype(np.uint64) + b)), "ineg": ("i", lambda a: (-(np.asarray(a, U).view(I).astype(np.int64))).astype(I).view(U)),
    "imad": ("i", _u(lambda a, b, c: a.astype(np.uint64) * b + c)), "umad": ("u", _u(lambda a, b, c: a.astype(np.uint64) * b + c)),
    "ishl": ("i", _u(lambda a, b: a.astype(np.uint64) << (b & 31).astype(np.uint64))),
    "ishr": ("i", lambda a, b: (np.asarray(a, U).view(I) >> (np.asarray(b, U) & 31).astype(I)).view(U)),
    "ushr": ("u", lambda a, b: np.asarray(a, U) >> (np.asarray(b, U) & 31)),
    "imin": ("i", _i(np.minimum)), "imax": ("i", _i(np.maximum)),
    "umin": ("u", lambda a, b: np.minimum(np.asarray(a, U), np.asarray(b, U))), "umax": ("u", lambda a, b: np.maximum(np.asarray(a, U), np.asarray(b, U))),
    "ftoi": ("f", _ftoi), "ftou": ("f", _ftou),
    "itof": ("i", lambda a: np.asarray(a, U).view(I).astype(F).view(U)), "utof": ("u", lambda a: np.asarray(a, U).astype(F).view(U)),
    "ubfe": ("u", _ubfe), "ibfe": ("u", _ibfe), "bfi": ("u", _bfi),
    "f32tof16": ("f", _f32tof16), "f16tof32": ("u", _f16tof32),
    "firstbit_hi": ("u", _firstbit_hi), "firstbit_lo": ("u", _firstbit_lo), "countbits": ("u", _countbits), "bfrev": ("u", _bfrev),
}
