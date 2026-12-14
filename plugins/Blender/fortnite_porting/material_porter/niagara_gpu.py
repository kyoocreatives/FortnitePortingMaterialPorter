"""A Niagara system's GPU emitters, run from their compiled compute shaders.

The app exports each GPU script's shader (MPGpu: the SM5 bytecode the game ships, with where each of
its parameters goes) and the emitter's particle layout (the system's MPEmitterDataSets). Each tick
does what the engine's GPU dispatch does: lay out the shader's parameter struct (the engine's
FNiagaraShader::FParameters, then each data interface's own parameters at the offset the shader map
gives), copy what the shader reads into its constant buffer, bind the particle buffers, and run it
over the particles alive plus the ones spawned (niagara_dxbc). The shader writes the survivors,
packed, and their count.

A shader that reads what the replay has no stand-in for (the scene's depth or distance fields, the
view, grids, another emitter's particles) can't run: niagara_gpu_standin approximates its emitter.
"""
import struct

import numpy as np

from . import niagara_dxbc as dx
from . import niagara_bones
from . import niagara_view
from .niagara_vm import F, I, Unsupported

U = np.uint32

# FNiagaraShader::FParameters (UE 5.8, as Fortnite 44.00 lays it out): where each engine field is
ENGINE = {
    "ComponentBufferSizeRead": 0, "ComponentBufferSizeWrite": 4, "SimStart": 8,
    "ReadInstanceCountOffset": 80, "WriteInstanceCountOffset": 84,
    "SimulationStageIterationInfo": 112, "ParticleIterationStateInfo": 128, "EmitterTickCounter": 140,
    "EmitterSpawnInfoOffsets": 144, "EmitterSpawnInfoParams": 176, "NumSpawnedInstances": 304,
    "DispatchThreadIdBounds": 320, "DispatchThreadIdToLinear": 336,
    "Global": 384, "System": 448, "Owner": 576, "Emitter": 1600,
}
RESOURCES = {16: "InputFloat", 24: "InputHalf", 32: "InputInt", 40: "StaticInputFloat", 48: "RWOutputFloat",
             56: "RWOutputHalf", 64: "RWOutputInt", 72: "RWInstanceCounts", 88: "FreeIDList", 96: "RWIDToIndexTable"}
SPAWN_INFOS = 8
MAX_INT = 0x7FFFFFFF


def _bits(value):
    return struct.unpack("<I", struct.pack("<f", value))[0]


class _Interface:
    """A data interface as a GPU script sees it: its parameters (written into the struct at `at`) and resources
    (by offset in its struct)."""

    size = 0
    cpu_side = True         # built on the CPU replay's interface of the same name

    def __init__(self, emitter, kind, cpu):
        self.emitter, self.kind, self.cpu = emitter, kind, cpu

    def fill(self, image, at):
        pass

    def resource(self, offset):
        raise Unsupported("%s resource at %d" % (self.kind.replace("NiagaraDataInterface", ""), offset))


class _Curve(_Interface):
    """MinTime, MaxTime, InvTimeRange, CurveLUTNumMinusOne, LUTOffset, then the table (the shader reads it from the
    emitter's static buffer at LUTOffset)."""

    def fill(self, image, at):
        c = self.cpu
        last = float(c.last)
        scale = float(c.scale)
        span = 1.0 / scale if scale else 0.0
        struct.pack_into("<fffII", image, at, float(c.start), float(c.start) + span, scale, int(last), self.offset)

    def resource(self, offset):
        if offset == 24:
            return self.emitter.static
        return super().resource(offset)


class _VectorField(_Interface):
    """TilingAxes, Dimensions, MinBounds, MaxBounds (float3s, 16 bytes apart), the texture and its sampler."""

    def fill(self, image, at):
        c = self.cpu
        size = c.size.astype(F)
        for k, v in enumerate((c.tiles.astype(F), size, c.low, c.low + c.span)):
            struct.pack_into("<3f", image, at + 16 * k, *[float(x) for x in v])

    def resource(self, offset):
        if offset == 64:
            return _Texture3D(self.cpu.cells, self.cpu.tiles)
        if offset == 72:
            return None
        return super().resource(offset)


class _ActorComponent(_Interface):
    """Valid, Matrix, Rotation, Scale, Velocity: the component the effect is on (the owner)."""

    cpu_side = False

    def fill(self, image, at):
        owner = self.emitter.system.owner
        struct.pack_into("<I", image, at, 1)
        image[at + 16:at + 80] = owner[0:64]          # local to world
        image[at + 80:at + 96] = owner[384:400]       # rotation
        image[at + 96:at + 108] = owner[480:492]      # scale
        image[at + 112:at + 124] = owner[416:428]     # velocity


class _Array(_Interface):
    """ArrayBufferParams (length, length - 1), then the values to read and a copy to write."""

    def __init__(self, emitter, kind, cpu):
        super().__init__(emitter, kind, cpu)
        rows = np.ascontiguousarray(cpu.rows)
        self.values = rows.astype(I if cpu.ints else F).view(U).ravel().copy() if rows.size else np.zeros(1, U)
        self.length = len(rows)

    def fill(self, image, at):
        struct.pack_into("<ii", image, at, self.length, max(self.length - 1, 0))

    def resource(self, offset):
        if offset in (8, 16):
            return self.values
        return super().resource(offset)


class _SpriteInfo(_Interface):
    """bIsValid, SourceMode, Alignment, FacingMode, bSubImageBlend, SubImageSize."""

    def fill(self, image, at):
        p = self.cpu.props
        size = p.get("SubImageSize") or {"X": 1.0, "Y": 1.0}
        enum = lambda name: _enum_index(p.get(name))
        struct.pack_into("<IiiiI", image, at, 1 if p else 0, enum("SourceMode"), enum("Alignment"), enum("FacingMode"),
                         1 if p.get("bSubImageBlend") else 0)
        struct.pack_into("<ff", image, at + 24, float(size["X"]), float(size["Y"]))


class _MeshInfo(_Interface):
    """bSubImageBlend, SubImageSize, NumMeshes, then the meshes' data (bounds)."""

    def fill(self, image, at):
        p = self.cpu.props
        size = p.get("SubImageSize") or {"X": 1.0, "Y": 1.0}
        struct.pack_into("<I", image, at, 1 if p.get("bSubImageBlend") else 0)
        struct.pack_into("<ffI", image, at + 8, float(size["X"]), float(size["Y"]), len(p.get("Meshes") or []))

    def resource(self, offset):
        if offset == 24:
            boxes = np.array(self.cpu.props.get("MPBounds") or [[0.0] * 6], F).reshape(-1, 6)
            return boxes.view(U).ravel().copy()
        return super().resource(offset)


class _CollisionQuery(_Interface):
    """The global distance field (its parameter struct) of the stand-in scene: the ground plane (niagara_view)."""

    def fill(self, image, at):
        niagara_view.gdf_fill(image, at, self.emitter.view)

    def resource(self, offset):
        if offset == 0:
            return niagara_view.GDFAtlas(self.emitter.view)
        if offset == 16:
            return niagara_view.GDFPageTable()
        return super().resource(offset)


class _Landscape(_Interface):
    """A flat landscape at the stand-in scene's ground (niagara_view)."""

    cpu_side = False

    def fill(self, image, at):
        niagara_view.landscape_fill(image, at, self.emitter.view)

    def resource(self, offset):
        if offset == 552:
            return niagara_view.Flat(self.emitter.view.ground)
        if offset in (192, 376, 384, 752):     # samplers
            return None
        return niagara_view.Flat(0.0)          # virtual textures (off)


class _SkeletalMesh(_Interface):
    """Bones and sockets from the replay's poses (niagara_bones)."""

    def fill(self, image, at):
        niagara_bones.fill(image, at, self.cpu)

    def resource(self, offset):
        found = niagara_bones.resource(self.cpu, offset)
        return found if found is not None else super().resource(offset)


class _ParticleRead(_Interface):
    """Another GPU emitter's particles: its count (an extra slot of this dispatch's instance counts), its float and
    int buffers and strides, then each function's attribute start in its layout (AttributeIndices, int4s from 80).
    A source that isn't a GPU emitter reads as nothing, as in the engine."""

    INTS = ("Get Int", "Get Bool", "Get ID")

    def _source(self):
        name = self.cpu.source if self.cpu.source and str(self.cpu.source) != "None" else self.emitter.name
        found = next((e for e in self.emitter.system.emitters if e.name == name), None)
        return found if isinstance(found, Emitter) else None

    def fill(self, image, at):
        source = self._source()
        functions = self.info.get("GeneratedFunctions") or []
        indices = [-1] * (max(1, (len(functions) + 3) // 4) * 4)
        if source is None:
            struct.pack_into("<IiiIIIIi", image, at, 0, 0, 0, 0xFFFFFFFF, 0, 0, 0, -1)
        else:
            self.emitter.extra_counts.append(source.data.count)
            offset = 1 + len(self.emitter.extra_counts)
            struct.pack_into("<IiiIIIIi", image, at, 1 if source.local else 0, 0, 0, offset,
                             source.data.floats.shape[1], source.data.ints.shape[1], 0, -1)
            for k, fn in enumerate(functions):
                name = next((str(sp.get("Item2")) for sp in fn.get("Specifiers") or [] if sp.get("Item1") == "Attribute"), None)
                found = source.layout.vars.get(name) if name else None
                if found:
                    ints = str(fn.get("DefinitionName", "")).startswith(self.INTS)
                    indices[k] = found[2] if ints else found[1]
        struct.pack_into("<%di" % len(indices), image, at + 80, *indices)

    def resource(self, offset):
        source = self._source()
        if offset == 48 and source is not None and source.data.floats.size:
            return source.data.floats.view(U).ravel()
        if offset == 56 and source is not None and source.data.ints.size:
            return source.data.ints.view(U).ravel()
        return np.zeros(1, U)


class _PlatformSet(_Interface):
    def fill(self, image, at):
        struct.pack_into("<i", image, at, 1 if self.cpu.active else 0)


GPU_INTERFACES = {kind: _Curve for kind in ("NiagaraDataInterfaceCurve", "NiagaraDataInterfaceVector2DCurve", "NiagaraDataInterfaceVectorCurve",
                                            "NiagaraDataInterfaceVector4Curve", "NiagaraDataInterfaceColorCurve")}
GPU_INTERFACES.update({
    "NiagaraDataInterfaceVectorField": _VectorField,
    "NiagaraDataInterfaceActorComponent": _ActorComponent,
    "NiagaraDataInterfaceSpriteRendererInfo": _SpriteInfo,
    "NiagaraDataInterfaceMeshRendererInfo": _MeshInfo,
    "NiagaraDataInterfacePlatformSet": _PlatformSet,
    "NiagaraDataInterfaceCollisionQuery": _CollisionQuery,
    "NiagaraDataInterfaceLandscape": _Landscape,
    "NiagaraDataInterfaceSkeletalMesh": _SkeletalMesh,
    "NiagaraDataInterfaceParticleRead": _ParticleRead,
})
for _kind in ("Float", "Float2", "Float3", "Float4", "Color", "Quat", "Int32", "Bool", "UInt8", "Position"):
    GPU_INTERFACES["NiagaraDataInterfaceArray" + _kind] = _Array


def _enum_index(value):
    """An enum property's value as its index where it names one (ENiagaraSpriteAlignment::Unaligned -> 0)."""
    if isinstance(value, int):
        return value
    names = {"Unaligned": 0, "VelocityAligned": 1, "CustomAlignment": 2, "FaceCamera": 0, "FaceCameraPlane": 1,
             "CustomFacingVector": 2, "FaceCameraPosition": 3, "FaceCameraDistanceBlend": 4, "Automatic": 0, "Default": 0}
    return names.get(str(value or "").split("::")[-1], 0)


class _Texture3D:
    """A vector field as a 3-D texture: bilinear between the eight texels around a point (in 0-1 of the box),
    repeating on the axes it tiles on (the engine picks a wrap or clamp sampler per axis)."""

    def __init__(self, cells, tiles):
        self.cells, self.tiles = cells, tiles
        self.dims = np.array(cells.shape[2::-1], np.int64)     # x, y, z

    def size(self):
        return [float(v) for v in self.dims]

    def sample(self, uvw, level, sampler):
        p = np.stack([np.nan_to_num(np.asarray(uvw[k], F)) for k in range(3)], axis=1) * self.dims.astype(F) - F(0.5)
        first = np.floor(p)
        # hardware filtering weighs texels in 8-bit fixed point (D3D's subtexel precision)
        t = (np.floor((p - first) * 256) / 256).astype(F)
        corners = []
        for index in (first.astype(np.int64), first.astype(np.int64) + 1):
            index = np.where(self.tiles, index % self.dims, index)
            corners.append(np.clip(index, 0, self.dims - 1))
        value = np.zeros((len(p), 3), F)
        for dz in (0, 1):
            for dy in (0, 1):
                for dx in (0, 1):
                    weight = (t[:, 0] if dx else 1 - t[:, 0]) * (t[:, 1] if dy else 1 - t[:, 1]) * (t[:, 2] if dz else 1 - t[:, 2])
                    value += self.cells[corners[dz][:, 2], corners[dy][:, 1], corners[dx][:, 0]] * weight[:, None]
        return [value[:, 0], value[:, 1], value[:, 2], np.zeros(len(p), F)]

    def load(self, coords):
        x, y, z = [np.clip(np.asarray(coords[k]).view(I).astype(np.int64), 0, self.dims[k] - 1) for k in range(3)]
        v = self.cells[z, y, x]
        return [v[..., 0].astype(F).view(U), v[..., 1].astype(F).view(U), v[..., 2].astype(F).view(U), np.zeros_like(x, U)]


class _Layout:
    """A GPU emitter's particle layout, as the cook lays it out (DataSetCompiledData's VariableLayouts): name ->
    (type, first float row, first int row, floats, ints); half rows follow the float rows."""

    def __init__(self, compiled):
        from . import niagara
        base = niagara.Layout(compiled["Variables"])
        self.floats = int(compiled.get("TotalFloatComponents") or 0)
        self.ints = int(compiled.get("TotalInt32Components") or 0)
        self.halves = int(compiled.get("TotalHalfComponents") or 0)
        self.vars = {}
        for v, at in zip(compiled["Variables"], compiled.get("VariableLayouts") or []):
            info = at.get("LayoutInfo") or {}
            nf, ni, nh = int(info.get("NumFloatComponents", 0)), int(info.get("NumInt32Components", 0)), int(info.get("NumHalfComponents", 0))
            kind = (base.vars.get(v["Name"]) or (None,))[0]
            if nh:
                self.vars[v["Name"]] = (kind, self.floats + int(at["HalfComponentStart"]), 0, nh, 0)
            else:
                self.vars[v["Name"]] = (kind, int(at["FloatComponentStart"]), int(at["Int32ComponentStart"]), nf, ni)

    def buffer(self, capacity=0):
        from . import niagara_vm as vm
        b = vm.Buffer(self.floats + self.halves, self.ints, capacity)
        b.half_base = self.floats
        return b


class Emitter:
    """A GPU emitter of a system, run from its compute shader."""

    def __init__(self, system, index, handle, export, version):
        self.system, self.index, self.name, self.id = system, index, handle["Name"], handle["Id"]
        self.export, self.version = export, version
        self.local = bool(version.get("bLocalSpace", False))
        script = system.export(version.get("GPUComputeScript"))
        gpu = (script or {}).get("props", {}).get("MPGpu")
        if not gpu or not gpu.get("shaders"):
            raise Unsupported("isn't with the export (an older app)")
        sets = system.props.get("MPEmitterDataSets") or []
        if index >= len(sets) or not sets[index]:
            raise Unsupported("isn't with the export (an older app)")
        self.layout = _Layout(sets[index])
        if self.layout.halves:
            raise Unsupported("keeps half-precision attributes, not run here")
        program = gpu["shaders"][0]
        self.shader = dx.Shader(__import__("base64").b64decode(program["dxbc"]))
        self.bindings = program.get("parameters") or {}
        # uniform buffers: the view's is stood in for (niagara_view), any other stops the emitter
        refs = self.bindings.get("ParameterReferences") or []
        if self.bindings.get("GraphUniformBuffers") or any(r.get("ByteOffset") != niagara_view.VIEW_OFFSET for r in refs):
            raise Unsupported("reads the scene's buffers, not run here")
        self.view_slot = refs[0]["BufferIndex"] if refs else None
        base = 1 if self.view_slot is None else self.view_slot + 1
        self.externals = [base, base + 1]       # the external store's halves (this tick, last tick) follow the view
        bound = {r["BaseIndex"] for r in self.bindings.get("ResourceParameters") or [] if "SAMPLER" not in str(r.get("BaseType")) and "UAV" not in str(r.get("BaseType"))}
        self.scene = niagara_view.roles(self.shader, self.view_slot, bound) if refs else {}
        self.stages = len(gpu["shaders"])
        # its parameters from outside (user parameters, the emitter's spawn rate...): this tick's, then last tick's
        from . import niagara
        cooked = system.cooked.get((self.id, "ParticleGPUComputeScript", script["props"].get("UsageId") or niagara.NO_ID)) or {}
        self.store = niagara.Store(cooked.get("CookedExecutionParameterStore") or {}, 2)
        self._interfaces(script, cooked, program)
        self.data = self.layout.buffer()
        self.state, self.age, self.spawned, self.born = niagara.ACTIVE, 0.0, 0, 0
        self.seed = int(version.get("RandomSeed", 0))
        self.instance_seed = int(system.rng.integers(0, 2 ** 31 - 1))
        self.block = bytearray(niagara.EMITTER_SIZE)
        self.previous = None
        self.events, self.handlers = {}, []
        self.infos = [n for n, v in system.layout.vars.items() if v[0] == "NiagaraSpawnInfo" and n.startswith(self.name + ".")]
        self.most = int(version.get("MaxGPUParticlesSpawnPerFrame", 0) or 0)
        self.ids = "ID" in self.layout.vars and any(r["ByteOffset"] == 88 for r in self.bindings.get("ResourceParameters") or [])
        self.ticks = 0

    def _interfaces(self, script, cooked, program):
        """Each data interface the shader reads, at the offset its parameters start in the shader's struct."""
        meta = ((script["props"].get("CachedScriptVM") or {}).get("ShaderScriptParametersMetadata") or {}).get("DataInterfaceParamInfo") or []
        resolved = (cooked.get("CookedScriptRuntimeCompiledData") or {}).get("ResolvedDataInterfaces") or []
        offsets = program.get("interfaces") or []
        if len(offsets) != len(meta):
            raise Unsupported("data interface offsets don't match the script's interfaces")
        self.interfaces = []     # (start, end, interface or None)
        ends = list(offsets[1:]) + [1 << 30]
        static = []
        for i, (info, at, end) in enumerate(zip(meta, offsets, ends)):
            kind = str(info.get("DIClassName") or "")
            ref = resolved[i].get("ResolvedDataInterface") if i < len(resolved) else None
            handler = GPU_INTERFACES.get(kind)
            interface = None
            if handler is not None:
                try:
                    cpu = self.system.interface(ref) if handler.cpu_side else True
                except Unsupported:
                    cpu = None
                if cpu is not None:
                    interface = handler(self, kind, cpu)
                    interface.info = info
                    if isinstance(interface, _Curve):
                        interface.offset = sum(len(s) for s in static)
                        static.append(np.ascontiguousarray(cpu.lut, F).ravel())
            self.interfaces.append((int(at), int(end), interface, kind))
        self.static = np.concatenate(static).view(U) if static else np.zeros(1, U)
        # what the shader reads of each: an interface it reads that has no stand-in here stops the emitter
        read = [p["ByteOffset"] for p in self.bindings.get("Parameters") or []] + [r["ByteOffset"] for r in self.bindings.get("ResourceParameters") or []]
        for at, end, interface, kind in self.interfaces:
            if interface is None and any(at <= o < end for o in read):
                raise Unsupported("reads a %s, not run here" % kind.replace("NiagaraDataInterface", ""))

    @property
    def pending(self):
        return False

    def fill(self):
        from . import niagara
        struct.pack_into("<iiffii", self.block, 0, self.data.count, self.spawned, self.system.spawn_scale(self.name), self.age, self.seed, self.instance_seed)

    # --- a tick ----------------------------------------------------------------------------------
    def _spawns(self):
        """This tick's spawn infos from the system's data set: (count, interp start dt, interval dt, group)."""
        from . import niagara
        system, found = self.system, []
        if self.state != niagara.ACTIVE or system.asked != niagara.ACTIVE:
            return found
        for name in self.infos:
            _, f0, i0, _, _ = system.layout.vars[name]
            count = int(system.data.ints[i0, 0])
            if count > 0:
                found.append((count, float(system.data.floats[f0, 0]), float(system.data.floats[f0 + 1, 0]), int(system.data.ints[i0 + 1, 0])))
        if self.most > 0:
            # the engine drops the info that would go past the per-frame limit, and every one after it
            total, kept = 0, []
            for info in found:
                total += info[0]
                if total > self.most:
                    break
                kept.append(info)
            found = kept
        return found[:SPAWN_INFOS]

    def _image(self, spawns, existing, read_stride, write_stride, dt):
        """The shader's parameter struct, as bytes."""
        system = self.system
        ends = [p["ByteOffset"] + p["ByteSize"] for p in self.bindings.get("Parameters") or []]
        ends += [r["ByteOffset"] + 8 for r in self.bindings.get("ResourceParameters") or []]
        ends += [at + 512 for at, _, _, _ in self.interfaces]      # an interface fills its whole struct
        image = bytearray(max(ends + [2048]))
        spawned = sum(s[0] for s in spawns)
        struct.pack_into("<III", image, 0, read_stride, write_stride, 1 if self.ticks == 0 else 0)
        struct.pack_into("<II", image, ENGINE["ReadInstanceCountOffset"], 0, 1)
        # particle stage: count from the instance counts (INDEX_NONE), one iteration of one loop; no iteration state
        struct.pack_into("<4I", image, ENGINE["SimulationStageIterationInfo"], 0xFFFFFFFF, 0, 1 << 16, 1 << 16)
        struct.pack_into("<3I", image, ENGINE["ParticleIterationStateInfo"], 0xFFFFFFFF, 0, 0)
        struct.pack_into("<I", image, ENGINE["EmitterTickCounter"], (system.ticks * 7919 + self.index) & 0xFFFFFFFF)
        offsets, params, total = [], [], 0
        for count, start, interval, group in spawns:
            params.append((interval, start, group, total))
            total += count
            offsets.append(total)
        while len(params) < SPAWN_INFOS:
            params.append((0.0, 0.0, 0, total))
            offsets.append(MAX_INT)
        struct.pack_into("<%di" % SPAWN_INFOS, image, ENGINE["EmitterSpawnInfoOffsets"], *offsets[:SPAWN_INFOS])
        for k, (interval, start, group, first) in enumerate(params[:SPAWN_INFOS]):
            struct.pack_into("<ffii", image, ENGINE["EmitterSpawnInfoParams"] + 16 * k, interval, start, group, first)
        struct.pack_into("<I", image, ENGINE["NumSpawnedInstances"], spawned)
        threads = existing + spawned
        struct.pack_into("<3I", image, ENGINE["DispatchThreadIdBounds"], threads, 1, 1)
        struct.pack_into("<3I", image, ENGINE["DispatchThreadIdToLinear"], 1, threads, threads)
        # the engine's own blocks, this tick's then last tick's (the same layouts as the CPU scripts' blocks)
        before = system.previous or (bytes(system.globals), bytes(system.block), bytes(system.owner))
        for at, now, prev, size in ((ENGINE["Global"], system.globals, before[0], 24),
                                    (ENGINE["System"], system.block, before[1], 40),
                                    (ENGINE["Owner"], system.owner, before[2], 512),
                                    (ENGINE["Emitter"], self.block, self.previous or bytes(self.block), 24)):
            half = {384: 32, 448: 64, 576: 512, 1600: 32}[at]
            image[at:at + size] = bytes(now[:size]).ljust(size, b"\0")
            image[at + half:at + half + size] = bytes(prev[:size]).ljust(size, b"\0")
        alive = sum(e.data.count for e in system.emitters)
        for at in (ENGINE["System"], ENGINE["System"] + 64):
            struct.pack_into("<iifi", image, at + 40, 0, 1, 1.0, alive)
        for at, end, interface, kind in self.interfaces:
            if interface is not None:
                interface.fill(image, at)
        return image

    def _constants(self, image):
        """Constant buffer 0: each parameter the shader reads, from the struct to where the shader expects it."""
        params = self.bindings.get("Parameters") or []
        size = max([p["BaseIndex"] + p["ByteSize"] for p in params] + [16])
        cb = bytearray((size + 15) // 16 * 16 + 16)
        for p in params:
            if p.get("BufferIndex", 0) == 0:
                cb[p["BaseIndex"]:p["BaseIndex"] + p["ByteSize"]] = image[p["ByteOffset"]:p["ByteOffset"] + p["ByteSize"]]
        return np.frombuffer(bytes(cb), U).reshape(-1, 4)

    def _resources(self, engine):
        """srv, uav, sampler slots for the shader, by what lives at each resource's offset in the struct."""
        srv, uav, samplers = {}, {}, {}
        for r in self.bindings.get("ResourceParameters") or []:
            offset, slot, kind = r["ByteOffset"], r["BaseIndex"], str(r.get("BaseType"))
            if offset in RESOURCES:
                value = engine.get(RESOURCES[offset])
                if value is None:
                    raise Unsupported("engine resource %s" % RESOURCES[offset])
            else:
                owner = next(((at, i) for at, end, i, k in self.interfaces if at <= offset < end), None)
                if owner is None or owner[1] is None:
                    raise Unsupported("a resource at %d" % offset)
                value = owner[1].resource(offset - owner[0])
            if "SAMPLER" in kind or value is None:
                samplers[slot] = value
            elif "UAV" in kind:
                uav[slot] = value
            else:
                srv[slot] = value
        return srv, uav, samplers

    def tick(self, dt):
        from . import niagara
        system = self.system
        state = system.read(self.name + ".ExecutionState")
        self.state = int(state[0]) if state is not None else niagara.ACTIVE
        if self.state in (niagara.INACTIVE_CLEAR, niagara.DISABLED):
            self.data.count = 0
        spawns = self._spawns()
        self.view = niagara_view.View(system.camera, system.ground, system.age, dt)      # this tick's stand-in view and scene
        spawned = sum(s[0] for s in spawns)
        existing = self.data.count
        self.born = 0
        if existing + spawned == 0:
            self._advance(dt)
            return
        system.bind(self.store)
        read_stride = max(self.data.floats.shape[1], 1)
        out = self.layout.buffer(existing + spawned + 1)
        write_stride = out.floats.shape[1]
        counts = np.array([existing, 0], U)
        engine = {
            "InputFloat": self.data.floats[:self.layout.floats].view(U).ravel() if self.data.floats.size else np.zeros(1, U),
            "InputInt": self.data.ints.view(U).ravel() if self.data.ints.size else np.zeros(1, U),
            "StaticInputFloat": self.static,
            "RWOutputFloat": out.floats.view(U).reshape(-1),
            "RWOutputInt": out.ints.view(U).reshape(-1),
            "RWInstanceCounts": counts,
            "InputHalf": np.zeros(1, U), "RWOutputHalf": np.zeros(1, U),
        }
        if self.ids:
            engine["FreeIDList"], engine["RWIDToIndexTable"] = self._free_ids(spawned)
        self.extra_counts = []      # other emitters' counts the interfaces read (ParticleRead), from slot 2
        image = self._image(spawns, existing, read_stride, write_stride, dt)
        counts = engine["RWInstanceCounts"] = np.array([existing, 0] + self.extra_counts, U)
        size = len(self.store.data) // 2
        external = lambda part: np.frombuffer(bytes(part).ljust((len(part) + 15) // 16 * 16 + 16, b"\0"), U).reshape(-1, 4)
        cb = {0: self._constants(image), self.externals[0]: external(self.store.data[:size]), self.externals[1]: external(self.store.data[size:])}
        srv, uav, samplers = self._resources(engine)
        if self.view_slot is not None:
            cb[self.view_slot] = self.view.rows.reshape(-1, 4)
            for slot, role in self.scene.items():
                srv[slot] = niagara_view.SceneTexture(self.view, role)
        groups = (existing + spawned + self.shader.group[0] - 1) // self.shader.group[0]
        dx.Machine(self.shader, groups, cb, srv, uav, samplers).run()
        alive = int(min(counts[1], write_stride))
        out.count = alive
        self.data = out
        self.spawned += spawned
        self.born = max(alive - existing, 0)
        self.store.keep()
        self._advance(dt)

    def _advance(self, dt):
        self.previous = bytes(self.block)
        self.age += dt
        self.ticks += 1

    def _free_ids(self, spawned):
        """IDs free for this tick's new particles (those no live particle holds), and the ID to index table."""
        _, _, i0, _, _ = self.layout.vars["ID"]
        used = set(self.data.ints[i0, :self.data.count].tolist()) if self.data.count else set()
        free, k = [], 0
        while len(free) < spawned:
            if k not in used:
                free.append(k)
            k += 1
        top = max([k] + [u + 1 for u in used])
        return np.array(free or [0], I).view(U), np.zeros(top + spawned + 1, U)

    def attribute(self, name):
        """A particle attribute's rows (components x particles), or None."""
        v = self.layout.vars.get(name)
        if v is None:
            return None
        _, f0, i0, nf, ni = v
        rows = self.data.floats[f0:f0 + nf] if nf else self.data.ints[i0:i0 + ni]
        return rows[:, :self.data.count]
