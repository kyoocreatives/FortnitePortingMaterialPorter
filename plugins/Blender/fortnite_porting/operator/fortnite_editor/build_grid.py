"""Fortnite's build grid, pure maths (no bpy): 512 uu cells, 384 uu floors, pieces turned in 90° steps.

Every player piece (PBWA_*) has its pivot on the middle of a cell edge, the cell behind it (-Y, Blender units) and its
floor at z 0: a wall stands on that edge, a floor, stair or roof fills that cell. So one slot, (cell i, j, floor k,
turn 0-3), places any piece. Turn 0 puts the pivot on the cell's +Y edge, 1 on -X, 2 on -Y, 3 on +X."""
import math
import re

CELL = 5.12     # m: 512 uu at the importer's 0.01 scale
FLOOR = 3.84

MATERIALS = (("Wood", "W", "Wood"), ("Stone", "S", "Brick"), ("Metal", "M", "Metal"))      # folder, letter, label
LEVELS = (1, 2, 3)
PATH = re.compile(r"/Player/(Wood|Stone|Metal)/L([123])/PBWA_([WSM])([123])_(\w+)\.PBWA_\3\4_\5_C$")
# pieces that stand on a cell edge (measured: their depth is a wall's); the others fill the cell
EDGE = re.compile(r"^(Solid|Archway\w*|Door\w*|Window\w*|HalfWall\w*|QuarterWall\w*|Brace|RoofWall)$")


def parse(path):
    """(material folder, level, piece) of a player piece's path, else None (the Blueprint, the Pencil)."""
    m = PATH.search(path or "")
    return (m.group(1), int(m.group(2)), m.group(5)) if m else None


def path_of(material, level, piece):
    letter = next(l for folder, l, _ in MATERIALS if folder == material)
    name = "PBWA_%s%d_%s" % (letter, level, piece)
    return "/Game/Building/ActorBlueprints/Player/%s/L%d/%s.%s_C" % (material, level, name, name)


def swapped(path, material=None, level=None):
    """The same piece in another material or level (None: unchanged); None when `path` isn't a player piece."""
    found = parse(path)
    if found is None:
        return None
    return path_of(material or found[0], level or found[1], found[2])


def label(material):
    return next(l for folder, _, l in MATERIALS if folder == material)


def on_edge(path):
    found = parse(path)
    return found is not None and bool(EDGE.match(found[2]))


def _edge_offset(turn):
    """The pivot from the cell's centre for a turn."""
    a = turn * math.pi / 2
    return -CELL / 2 * math.sin(a), CELL / 2 * math.cos(a)


def place(i, j, k, turn):
    """(location, yaw) of a piece in slot (i, j, k, turn)."""
    dx, dy = _edge_offset(turn % 4)
    return ((i + 0.5) * CELL + dx, (j + 0.5) * CELL + dy, k * FLOOR), (turn % 4) * math.pi / 2


def slot_of(location, yaw):
    """The slot nearest a piece's location and yaw (radians): (i, j, k, turn)."""
    turn = round(yaw / (math.pi / 2)) % 4
    dx, dy = _edge_offset(turn)
    x, y = location[0] - dx, location[1] - dy
    return math.floor(x / CELL), math.floor(y / CELL), round(location[2] / FLOOR), turn


def slot_at(point, k, turn, edge, flip=False):
    """The slot a point on floor k picks: an edge piece takes the cell edge nearest the point (`flip`: the same
    edge from the next cell, facing the other way); a cell piece takes the cell under it, turned `turn`."""
    fx, fy = point[0] / CELL, point[1] / CELL
    i, j = math.floor(fx), math.floor(fy)
    if not edge:
        return i, j, k, turn % 4
    u, v = fx - i - 0.5, fy - j - 0.5
    if abs(u) > abs(v):
        turn = 3 if u > 0 else 1
    else:
        turn = 0 if v > 0 else 2
    if flip:
        di, dj = {0: (0, 1), 1: (-1, 0), 2: (0, -1), 3: (1, 0)}[turn]
        i, j, turn = i + di, j + dj, (turn + 2) % 4
    return i, j, k, turn
