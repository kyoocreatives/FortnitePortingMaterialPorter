"""The engine's View uniform buffer for GPU emitters that read it, and a stand-in scene behind it: the replay's camera
(system.camera) looking at a flat ground at the replay's ground height (system.ground), as the scene's depth, normals
and colour textures (what the engine binds from its scene textures; their slots aren't named in the shader map).

Rows are FViewUniformShaderParameters' (UE 5.8 SceneView.h) on 44.00: as 5.8 up to row 131, 3 rows later from the
view-size rows on (ViewSizeAndInvSize reads at 156, OneOverPreExposure at 163.w). Matrices are row-vector (p @ M)."""
import numpy as np

from .niagara_dxbc import U
from .niagara_vm import F

VIEW_OFFSET = 1664          # FNiagaraShader::FParameters.View (a ParameterReferences entry at this offset)
ROWS = 280
SIZE = (512, 288)           # the stand-in view's pixels
NEAR = 10.0                 # cm
EYE = 170.0                 # cm above the ground, at least
SKY = 1.0e6                 # cm: the sky dome
AIM = 500.0                 # cm ahead: what a lifted camera keeps looking at
TILE = 2097152.0            # UE_LWC_RENDER_TILE_SIZE
DEPTH, NORMAL, COLOR = "depth", "normal", "color"


def _translate(t):
    m = np.eye(4)
    m[3, :3] = t
    return m


class View:
    """The view of one tick: the camera (position, forward, up, right in UE's axes, cm) and the ground height."""

    def __init__(self, camera, ground, time=0.0, dt=0.0, fov=90.0):
        origin, forward, up, right = (np.asarray(v, np.float64) for v in camera)
        self.origin, self.forward, self.up, self.right = origin, forward, up, right
        self.ground = 0.0 if ground is None else float(ground)
        if origin[2] < self.ground + EYE:       # a camera on the ground sees no ground: stand at eye height, look at the same point
            target = origin + forward * AIM
            origin = origin + (0.0, 0.0, self.ground + EYE - origin[2])
            forward = (target - origin) / np.linalg.norm(target - origin)
            up = np.cross(forward, right)
            self.origin, self.forward, self.up = origin, forward, up
        w, h = SIZE
        self.sx = 1.0 / np.tan(np.radians(fov) / 2)
        self.sy = self.sx * w / h
        to_view = np.eye(4)
        to_view[:3, 0], to_view[:3, 1], to_view[:3, 2] = right, up, forward       # translated world -> view
        to_clip = np.array([[self.sx, 0, 0, 0], [0, self.sy, 0, 0], [0, 0, 0, 1], [0, 0, NEAR, 0]], np.float64)
        tw_clip = to_view @ to_clip
        rel_clip = _translate(-origin) @ tw_clip       # relative world = world (tile 0)
        screen_clip = np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 0, 1], [0, 0, NEAR, 0]], np.float64)
        pixel_screen = np.array([[2 / w, 0, 0, 0], [0, -2 / h, 0, 0], [0, 0, 1, 0], [-1, 1, 0, 1]], np.float64)
        b = np.zeros((ROWS, 4), np.float64)

        def put(row, m):
            m = np.atleast_2d(np.asarray(m, np.float64))
            b[row:row + len(m), :m.shape[1]] = m

        put(0, tw_clip)
        put(4, rel_clip)
        put(8, np.linalg.inv(rel_clip))
        put(12, to_view)
        put(16, np.linalg.inv(to_view))
        put(20, to_view)
        put(24, np.linalg.inv(to_view))
        put(28, to_clip)
        put(32, to_clip)
        put(36, np.linalg.inv(to_clip))
        put(40, np.linalg.inv(tw_clip))
        put(44, pixel_screen @ screen_clip @ np.linalg.inv(tw_clip))
        put(48, screen_clip @ np.linalg.inv(rel_clip))
        put(52, screen_clip @ np.linalg.inv(tw_clip))
        # large-world values as high + low parts: high 0, low the value (relative world = world, tile 0)
        put(77, forward)
        put(78, up)
        put(79, right)
        put(82, (0.0, 0.0, 1.0 / NEAR, 0.0))       # InvDeviceZToWorldZTransform (reversed-Z, infinite far)
        put(83, (0.5, -0.5, 0.5, 0.5))              # ScreenPositionScaleBias
        put(84, origin)                             # ViewOriginLow
        put(87, origin)                             # WorldViewOriginLow
        put(89, -origin)                            # PreViewTranslationLow
        # last frame's: the same camera
        for row, m in ((90, to_clip), (94, np.linalg.inv(to_clip)), (98, tw_clip), (102, to_view), (106, np.linalg.inv(to_view)),
                       (110, to_view), (114, np.linalg.inv(to_view))):
            put(row, m)
        put(120, origin)                            # PrevWorldCameraOriginLow
        put(122, origin)
        put(124, -origin)
        put(126, origin)                            # RelativeWorldCameraOriginTO
        put(127, origin)
        put(128, -origin)                           # RelativePreViewTranslationTO
        put(129, origin)
        put(130, origin)
        put(131, -origin)
        # from the view-size rows on, 44.00 sits 3 rows after 5.8
        put(156, (w, h, 1.0 / w, 1.0 / h))          # ViewSizeAndInvSize
        put(159, (w, h, 1.0 / w, 1.0 / h))          # BufferSizeAndInvSize
        put(162, (1.0, 1.0, 1.0, 1.0))              # BufferToSceneTextureScale, ResolutionFractionAndInv
        put(163, (0.0, 0.0, 1.0, 1.0))              # PreExposure, OneOverPreExposure
        put(170, (0.0, 0.0, time, time))            # GameTime, RealTime
        put(171, (dt, 0.0, 0.0, 0.0))               # DeltaTime
        self.rows = b.astype(F).view(U)
        self.rows[157] = np.array([0, 0, w, h], U)  # ViewRectMinAndSize

    def depth(self, u, v):
        """Device Z (reversed, NEAR / view depth) of the ground seen through screen UVs; the sky dome (a mesh in the
        game, so never the far plane's infinite depth) where there is no ground."""
        sx, sy = (u - 0.5) * 2 / self.sx, (0.5 - v) * 2 / self.sy
        d = sx[:, None] * self.right + sy[:, None] * self.up + self.forward       # view depth 1 along the ray
        dz = d[:, 2]
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (self.ground - self.origin[2]) / dz
        hit = (dz < 0) & (t > 0) & np.isfinite(t)
        return (NEAR / np.where(hit, np.minimum(t, SKY), SKY)).astype(F)


class SceneTexture:
    """A scene texture of the stand-in view: the ground's depth, its normal (GBuffer A: n * 0.5 + 0.5) or the scene's
    colour (a mid grey)."""

    def __init__(self, view, role):
        self.view, self.role = view, role

    def size(self):
        return [float(SIZE[0]), float(SIZE[1])]

    def _at(self, u, v):
        n = len(u)
        if self.role == DEPTH:
            z = self.view.depth(u, v)
            return [z, z, z, np.ones(n, F)]
        if self.role == NORMAL:
            return [np.full(n, 0.5, F), np.full(n, 0.5, F), np.ones(n, F), np.ones(n, F)]
        return [np.full(n, 0.18, F)] * 3 + [np.ones(n, F)]

    def sample(self, uvw, level, sampler):
        return self._at(*[np.clip(np.nan_to_num(np.asarray(uvw[k], F)), 0, 1) for k in (0, 1)])

    def load(self, coords):
        x = np.asarray(coords[0]).view(np.int32).astype(F) + 0.5
        y = np.asarray(coords[1]).view(np.int32).astype(F) + 0.5
        return [np.asarray(c, F).view(U) for c in self._at(x / SIZE[0], y / SIZE[1])]


def roles(shader, view_slot, bound):
    """What each texture slot the shader map leaves unnamed holds, from how the shader uses what it reads: compared
    with the view's InvDeviceZToWorldZTransform (row 82) -> depth; scaled by 2 (unpacked) -> normal; else colour."""
    found = {}
    code = shader.code
    for k, ins in enumerate(code):
        if not ins.op.startswith(("sample", "ld")) or len(ins.operands) < 3:
            continue
        res = ins.operands[2]
        if res.type != 7 or res.index[0] in bound or shader.textures.get(res.index[0]) != 3:      # unnamed 2-D textures
            continue
        dest = ins.operands[0]
        role = None
        for nxt in code[k + 1:k + 14]:
            reads = [o for o in nxt.operands[1:] if o.type == 0 and o.index and o.index[0] == dest.index[0]]
            if not reads:
                continue
            if any(o.type == 8 and o.index[0] == view_slot and o.index[1] == 82 for o in nxt.operands):
                role = DEPTH
            elif any(o.type == 4 and o.imm is not None and 0x40000000 in [int(x) for x in o.imm] for o in nxt.operands):
                role = NORMAL
            if role:
                break
        found.setdefault(res.index[0], role or COLOR)
    return found


# --- the global distance field (CollisionQuery's QueryMeshDistanceFieldGPU): the ground plane, one clipmap ----------
GDF_EXTENT = 25000.0        # cm, half the clipmap's side, around the camera (the game's outer clipmaps reach as far)
GDF_PAGES = 16              # pages per clipmap side
GDF_DIM = 128               # voxels per clipmap side
PAGE = 8                    # GLOBAL_DISTANCE_FIELD_PAGE_RESOLUTION_IN_ATLAS (7 voxels + filter margin)
ATLAS = (128 * PAGE, GDF_PAGES ** 3 // 128 * PAGE, PAGE)        # the engine's 128 pages a row; 32 rows hold 4096 pages


def gdf_fill(image, at, view):
    """FGlobalDistanceFieldParameters2 at `at` (after its 4 textures): the clipmap's centre and UV transform (6 each),
    the mip transforms, then the scalars."""
    import struct
    struct.pack_into("<4f", image, at + 32, 0.0, 0.0, 0.0, GDF_EXTENT)                 # translated centre (camera), extent
    struct.pack_into("<4f", image, at + 128, 0.5, 0.5, 0.5, 1.0 / (2 * GDF_EXTENT))    # translated world -> UV: add, mul
    struct.pack_into("<i", image, at + 424, GDF_PAGES)
    struct.pack_into("<3f", image, at + 432, *[1.0 / s for s in ATLAS])
    struct.pack_into("<3f", image, at + 448, *[2.0 / s for s in ATLAS])                # coverage pages are 4 texels
    struct.pack_into("<3f", image, at + 460, GDF_DIM, 1.0 / GDF_DIM, 1000.0)           # dimension, texel size, AO cone distance
    struct.pack_into("<I", image, at + 472, 1)


class GDFPageTable:
    """Every page valid; a page's index is its place in the clipmap (x + 16 y + 256 z)."""

    def load(self, coords):
        x, y, z = [np.asarray(coords[k]).view(np.int32).astype(np.int64) for k in range(3)]
        index = (np.clip(x, 0, GDF_PAGES - 1) + GDF_PAGES * np.clip(y, 0, GDF_PAGES - 1) + GDF_PAGES ** 2 * np.clip(z, 0, GDF_PAGES - 1))
        index = index.astype(U)
        return [index, index, index, index]

    def size(self):
        return [float(GDF_PAGES)] * 3


class GDFAtlas:
    """The page atlas: the distance to the ground plane, encoded as the engine does, of the point each texel maps to."""

    def __init__(self, view):
        self.view = view

    def size(self):
        return [float(s) for s in ATLAS]

    def sample(self, uvw, level, sampler):
        coord = np.stack([np.nan_to_num(np.asarray(uvw[k], np.float64)) * ATLAS[k] for k in range(3)])
        page = np.floor(coord / PAGE)
        within = (coord - page * PAGE - 0.5) / (PAGE - 1)
        index = page[0] + 128 * page[1]
        cell = np.stack([index % GDF_PAGES, (index // GDF_PAGES) % GDF_PAGES, index // GDF_PAGES ** 2])
        z = ((cell[2] + within[2]) / GDF_PAGES - 0.5) * 2 * GDF_EXTENT + self.view.origin[2]       # translated -> world
        reach = 8 * GDF_EXTENT / GDF_DIM        # the clipmap's influence range
        value = np.clip((z - self.view.ground) / (2 * reach) + 0.5, 0.0, 1.0).astype(F)
        return [value, value, value, np.ones_like(value)]


# --- the landscape (Landscape DI): flat at the ground, through its cached height texture -------------------------------
def landscape_fill(image, at, view):
    """The Landscape DI's struct at `at`: virtual textures off, the cached height on (the ground height everywhere).
    44.00 offsets: CachedHeightTextureEnabled 560, WorldToUv 592, UvToWorld 656, UvScaleBias 720, WorldGridSize 736,
    Dimension 744."""
    import struct
    struct.pack_into("<I", image, at + 560, 1)
    for row in range(4):
        struct.pack_into("<4f", image, at + 592 + 16 * row, *[1.0 if row == c else 0.0 for c in range(4)])
        struct.pack_into("<4f", image, at + 656 + 16 * row, *[1.0 if row == c else 0.0 for c in range(4)])
    struct.pack_into("<4f", image, at + 720, 0.0, 0.0, 0.5, 0.5)       # every point samples the one texel's centre
    struct.pack_into("<2f", image, at + 736, 100.0, 100.0)
    struct.pack_into("<2i", image, at + 744, 64, 64)       # inside a grid: the normal sees four neighbours


class Flat:
    """A 2-D texture of one value everywhere."""

    def __init__(self, value):
        self.value = value

    def size(self):
        return [1.0, 1.0]

    def sample(self, uvw, level, sampler):
        n = len(np.atleast_1d(uvw[0]))
        return [np.full(n, self.value, F)] * 3 + [np.ones(n, F)]

    def load(self, coords):
        n = len(np.atleast_1d(coords[0]))
        return [np.full(n, self.value, F).view(U)] * 3 + [np.zeros(n, U)]

    def gather(self, uv, channel):
        n = len(np.atleast_1d(uv[0]))
        return [np.full(n, self.value if channel < 3 else 1.0, F)] * 4
