"""Reshaped pieces and forced surface types, for Melee Unlocked.

Our own game bends a piece while it draws it. Melee Unlocked only knows Melee's
own stage format, so here the bending is done once and the bent art and
collision are written into the stage. The rules are the ones our game uses:
grcustomshaperender.c for the art and grcustommetashape.inc for the collision.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import struct
from types import SimpleNamespace

CHARTS = Path(__file__).resolve().parent / "components" / "artwork-charts.json"
NONE = 0xFFFF
FLOOR, CEILING, RIGHT_WALL, LEFT_WALL = 1, 2, 4, 8
NORMALS = {FLOOR: (0, 1), CEILING: (0, -1), RIGHT_WALL: (1, 0), LEFT_WALL: (-1, 0)}
# The order in which the builder numbers forced surface types.
FORCED = {1: FLOOR, 2: CEILING, 3: LEFT_WALL, 4: RIGHT_WALL}
EMPTY, EDITOR_BASE = 0x80, 0x100
# Scenery that belongs to a base but lies in the host stage's own groups.
LINKED_GROUPS = {"final_destination_base": (1, 2, 3), "dream_land_base": (4, 5, 6, 7)}
MAX_CELLS = 384
# What a mesh's 16-bit numbers and counts can hold.
MOST = 65535
TOO_MUCH_ART = ("This stage has too much art for Melee Unlocked. Use fewer pieces, "
                "or fewer points in the reshaped ones.")
EPS = 1e-6
UNBENT = {"points": [(0, 0, 0, 0), (1, 0, 1, 0), (1, 1, 1, 1), (0, 1, 0, 1)], "triangles": [(0, 1, 2), (0, 2, 3)]}
IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)


def _f32(value):
    return struct.unpack(">f", struct.pack(">f", value))[0]


# ------------------------------------------------------------------ the cage
#
# A cage is points (source x, y, target x, y) and triangles over the piece's
# collision box, with 0 to 1 across it. Each triangle moves by its own affine
# (a, b, c, d, e, f): x' = ax + by + c, y' = dx + ey + f. A cell is one affine
# and the planes (p, q, r) with px + qy + r >= 0 inside it.

def _affine(points, triangle):
    a, b, c = (points[i] for i in triangle)
    sx, sy, ux, uy = b[0] - a[0], b[1] - a[1], c[0] - a[0], c[1] - a[1]
    tx, ty, vx, vy = b[2] - a[2], b[3] - a[3], c[2] - a[2], c[3] - a[3]
    d = sx * uy - sy * ux
    p, q = (tx * uy - vx * sy) / d, (vx * sx - tx * ux) / d
    r, s = (ty * uy - vy * sy) / d, (vy * sx - ty * ux) / d
    return p, q, a[2] - p * a[0] - q * a[1], r, s, a[3] - r * a[0] - s * a[1]


def _edges(points, triangle):
    planes = []
    for k in range(3):
        a, b = points[triangle[k]], points[triangle[(k + 1) % 3]]
        planes.append((a[1] - b[1], b[0] - a[0], a[0] * b[1] - a[1] * b[0]))
    return planes


def _cage_cells(points, triangles):
    """The triangles, then what lies beyond each side, then beyond each corner.
    Outside, a piece moves with the frame of the cage's first three corners."""
    a, b, c = points[:3]
    outer = (b[2] - a[2], c[2] - b[2], a[2], b[3] - a[3], c[3] - b[3], a[3])
    cells = []
    for triangle in triangles:
        f = _affine(points, triangle)
        cells.append((f, _edges(points, triangle)))
        for k in range(3):
            a, b = points[triangle[k]], points[triangle[(k + 1) % 3]]
            if a[0] == b[0] and a[0] in (0, 1):
                side, low, high = a[0], min(a[1], b[1]), max(a[1], b[1])
                cells.append(((outer[0], f[1], f[2] + side * (f[0] - outer[0]),
                               outer[3], f[4], f[5] + side * (f[3] - outer[3])),
                              [(1 if side else -1, 0, -side), (0, 1, -low), (0, -1, high)]))
            elif a[1] == b[1] and a[1] in (0, 1):
                side, low, high = a[1], min(a[0], b[0]), max(a[0], b[0])
                cells.append(((f[0], outer[1], f[2] + side * (f[1] - outer[1]),
                               f[3], outer[4], f[5] + side * (f[4] - outer[4])),
                              [(0, 1 if side else -1, -side), (1, 0, -low), (-1, 0, high)]))
    for x, y, tx, ty in points[:4]:
        cells.append(((outer[0], outer[1], tx - outer[0] * x - outer[1] * y,
                       outer[3], outer[4], ty - outer[3] * x - outer[4] * y),
                      [(1 if x else -1, 0, -x), (0, 1 if y else -1, -y)]))
    return cells


# --------------------------------------------------------------- the art charts
#
# Trim that belongs to an edge should follow that edge instead of being bent
# with whatever lies under it. A chart says, for each place in the art, which
# place in the cage it follows: art at p moves by cage(chart(p)) - chart(p).

@lru_cache(maxsize=1)
def _charts():
    return json.loads(CHARTS.read_text(encoding="utf-8"))


def _local_band(points, triangles):
    """Most charts only change a band near the floor. The rest is then four
    plain regions, so the chart's own triangles cut the art as little as possible."""
    def moved(i):
        return points[i][:2] != points[i][2:]

    if any(moved(i) for i, p in enumerate(points) if p[0] in (0, 1) or p[1] in (0, 1)):
        return None
    changed = {i for t in triangles if any(map(moved, t)) for i in t}
    if not changed:
        return None
    xs, ys = [points[i][0] for i in changed], [points[i][1] for i in changed]
    left, right, bottom, top = min(xs), max(xs), min(ys), max(ys)
    if left >= right or bottom >= top:
        return None
    cells = []
    for triangle in triangles:
        xs, ys = [points[i][0] for i in triangle], [points[i][1] for i in triangle]
        if min(xs) >= left and max(xs) <= right and min(ys) >= bottom and max(ys) <= top:
            cells.append((_affine(points, triangle), _edges(points, triangle)))
        elif not (max(xs) <= left or min(xs) >= right or max(ys) <= bottom or min(ys) >= top):
            return None
    across = [(1, 0, -left), (-1, 0, right)]
    return cells + [(IDENTITY, [(-1, 0, left)]), (IDENTITY, [(1, 0, -right)]),
                    (IDENTITY, across + [(0, -1, bottom)]), (IDENTITY, across + [(0, 1, -top)])]


def _chart_cells(chart):
    points, triangles = chart["points"], chart["triangles"]
    f = _affine(points, triangles[0])
    if all(abs(f[0] * x + f[1] * y + f[2] - tx) < 1e-6 and abs(f[3] * x + f[4] * y + f[5] - ty) < 1e-6
           for x, y, tx, ty in points):
        return [(f, [])]
    return _local_band(points, triangles) or _cage_cells(points, triangles)


def _witness(planes):
    """A point strictly inside every plane, or None."""
    low, high = -1e30, 1e30
    for p in planes:
        if p[1] == 0:
            if p[0] == 0:
                if p[2] < 0:
                    return None
            elif p[0] > 0:
                low = max(low, -p[2] / p[0])
            else:
                high = min(high, -p[2] / p[0])
        elif p[1] > 0:
            for r in planes:
                if r[1] < 0:
                    a, c = r[0] * p[1] - p[0] * r[1], r[2] * p[1] - p[2] * r[1]
                    if abs(a) < 1e-12:
                        if c <= 1e-12:
                            return None
                    elif a > 0:
                        low = max(low, -c / a)
                    else:
                        high = min(high, -c / a)
    if low >= high - 1e-9:
        return None

    def middle(low, high):
        if low <= -1e30:
            return 0 if high >= 1e30 else high - 1
        return low + 1 if high >= 1e30 else (low + high) / 2

    x = middle(low, high)
    low = max([-(p[0] * x + p[2]) / p[1] for p in planes if p[1] > 0], default=-1e30)
    high = min([-(p[0] * x + p[2]) / p[1] for p in planes if p[1] < 0], default=1e30)
    return None if low >= high else (x, middle(low, high))


def _pull(plane, q):
    out = (plane[0] * q[0] + plane[1] * q[3], plane[0] * q[1] + plane[1] * q[4],
           plane[0] * q[2] + plane[1] * q[5] + plane[2])
    # A chart can lay a whole face onto a cage edge. That edge then cuts nothing.
    return tuple(0.0 if abs(v) < 1e-9 else v for v in out)


def _compose(cage, chart):
    """The cells of cage(chart(p)) - chart(p) + p, or None if it is not usable."""
    out = []
    for q, own in chart:
        pulled = [[_pull(plane, q) for plane in planes] for _, planes in cage]
        for index, (f, _) in enumerate(cage):
            planes = pulled[index] + own
            at = _witness(planes)
            if at is None:
                continue
            owner = next((i for i, other in enumerate(pulled)
                          if all(p[0] * at[0] + p[1] * at[1] + p[2] >= -1e-12 for p in other)), -1)
            if owner != index:
                continue
            out.append(((1 + (f[0] - 1) * q[0] + f[1] * q[3], (f[0] - 1) * q[1] + f[1] * q[4],
                         (f[0] - 1) * q[2] + f[1] * q[5] + f[2],
                         f[3] * q[0] + (f[4] - 1) * q[3], 1 + f[3] * q[1] + (f[4] - 1) * q[4],
                         f[3] * q[2] + (f[4] - 1) * q[5] + f[5]), planes))
            if len(out) > MAX_CELLS:
                return None
    # Art must never fold over or be squashed flat.
    if not out or min(f[0] * f[4] - f[1] * f[3] for f, _ in out) <= EPS:
        return None
    return out


def _pinned(chart, lines):
    """Whether the chart leaves every surface of the piece where it is."""
    points, near = chart["points"], 1e-5
    cells = _cage_cells(points, chart["triangles"])
    if not lines:
        return False
    for a, b in lines:
        if not all(-near <= v <= 1 + near for v in (*a, *b)):
            return False
        for f, planes in cells:
            low, high = 0.0, 1.0
            for p in planes:
                d0, d1 = (p[0] * x + p[1] * y + p[2] for x, y in (a, b))
                if d0 < 0 and d1 < 0:
                    break
                if d0 < 0:
                    low = max(low, d0 / (d0 - d1))
                elif d1 < 0:
                    high = min(high, d0 / (d0 - d1))
            else:
                for t in (low, high) if low <= high else ():
                    x, y = a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
                    if abs(f[0] * x + f[1] * y + f[2] - x) > near or abs(f[3] * x + f[4] * y + f[5] - y) > near:
                        return False
    return True


def _inside(planes, polygon):
    """The part of a polygon inside every plane. Points are tuples that start
    with x and y; whatever follows is blended along the cut edges."""
    for p, q, r in planes:
        sides = [p * v[0] + q * v[1] + r for v in polygon]
        if min(sides) >= -EPS:
            continue
        kept = []
        for i, now in enumerate(sides):
            before = sides[i - 1]
            if (now > EPS and before < -EPS) or (now < -EPS and before > EPS):
                t = before / (before - now)
                kept.append(tuple([a + t * (b - a) for a, b in zip(polygon[i - 1], polygon[i])]))
            if now >= -EPS:
                kept.append(polygon[i])
        if len(kept) < 3:
            return []
        polygon = kept
    return polygon


class _Cells:
    """Cells with unit planes and boxes, for quick lookups."""

    def __init__(self, cells):
        self.cells = []
        far = 1e6
        for f, planes in cells:
            unit = []
            for p in planes:
                size = math.hypot(p[0], p[1])
                if size:
                    unit.append((p[0] / size, p[1] / size, p[2] / size))
            area = _inside(unit, [(-far, -far), (far, -far), (far, far), (-far, far)])
            xs, ys = [x for x, _ in area] or [0], [y for _, y in area] or [0]
            self.cells.append((f, unit, (min(xs) - 1e-4, min(ys) - 1e-4, max(xs) + 1e-4, max(ys) + 1e-4)))

    def near(self, points):
        """The cells whose box touches the box around some points."""
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        left, bottom, right, top = min(xs), min(ys), max(xs), max(ys)
        return [i for i, (_, _, box) in enumerate(self.cells)
                if left <= box[2] and right >= box[0] and bottom <= box[3] and top >= box[1]]

    def holding(self, x, y):
        """The cells that hold a point, as bits."""
        bits = 0
        for index, (_, planes, box) in enumerate(self.cells):
            if x < box[0] or x > box[2] or y < box[1] or y > box[3]:
                continue
            for p, q, r in planes:
                if p * x + q * y + r < -EPS:
                    break
            else:
                bits |= 1 << index
        return bits

    def owner(self, x, y):
        bits = self.holding(x, y)
        if bits:
            return (bits & -bits).bit_length() - 1
        return self.deepest(x, y, range(len(self.cells)))

    def deepest(self, x, y, cells):
        """The one of some cells that a point lies furthest inside; the first, if they are as good as equal."""
        return max(cells, key=lambda i: round(min([p * x + q * y + r for p, q, r in self.cells[i][1]], default=0), 9))


# --------------------------------------------------------------- the collision

class _Cage:
    """One reshaped piece: its cage and where it stands."""

    def __init__(self, index, component, shape, vertices, lines, visuals):
        self.index = index
        self.points = [tuple(p) for p in shape["points"]]
        self.triangles = [tuple(t) for t in shape["triangles"]]
        self.scale = component[17:19]
        self.moving = component[8] != NONE
        self.at = component[9:11]
        turn = math.radians(component[11])
        self.turn = math.cos(turn), math.sin(turn)
        self.base = bool(component[4] & EDITOR_BASE)
        own = [self._local(vertices[v]) for line in lines if line[6] == index for v in line[:2]]
        size = visuals[component[5]][4:6] if component[5] < len(visuals) else (0, 0)
        self.low, self.size = [0, 0], [0, 0]
        for axis in (0, 1):
            low, high = min([p[axis] for p in own], default=0), max([p[axis] for p in own], default=0)
            if high - low < 1e-4:
                # Scenery has no surfaces and a single floor no height: the cage is as big as the art.
                high = size[axis] / 2 / self.scale[axis]
                low = -high
            if high <= low:
                raise ValueError("This stage has a reshaped piece with no size.")
            self.low[axis], self.size[axis] = low, high - low

    def _local(self, vertex):
        x, y = vertex if self.moving else (vertex[0] - self.at[0], vertex[1] - self.at[1])
        c, s = self.turn
        return (x * c + y * s) / self.scale[0], (-x * s + y * c) / self.scale[1]

    def inside(self, vertex):
        """A package vertex as a place in the cage."""
        x, y = self._local(vertex)
        return (x - self.low[0]) / self.size[0], (y - self.low[1]) / self.size[1]

    def outside(self, x, y):
        """A place in the cage as a package vertex."""
        x, y = ((low + v * size) * scale for low, v, size, scale in zip(self.low, (x, y), self.size, self.scale))
        c, s = self.turn
        x, y = c * x - s * y, s * x + c * y
        return (_f32(x), _f32(y)) if self.moving else (_f32(x + self.at[0]), _f32(y + self.at[1]))

    def split(self, a, b):
        """[(t0, t1, affine)] for a surface from a to b, one for each triangle it crosses."""
        dx, dy = b[0] - a[0], b[1] - a[1]
        cuts = [0.0, 1.0]

        def cut(t):
            if 0 < t < 1 and all(abs(t - old) > EPS for old in cuts):
                cuts.append(t)

        for triangle in self.triangles:
            for k in range(3):
                p, q = self.points[triangle[k]], self.points[triangle[(k + 1) % 3]]
                ex, ey, qx, qy = q[0] - p[0], q[1] - p[1], p[0] - a[0], p[1] - a[1]
                across = dx * ey - dy * ex
                if abs(across) > 1e-9:
                    if -EPS <= (qx * dy - qy * dx) / across <= 1 + EPS:
                        cut((qx * ey - qy * ex) / across)
                elif abs(qx * dy - qy * dx) <= 1e-7:
                    axis = 0 if abs(dx) >= abs(dy) else 1
                    cut((p[axis] - a[axis]) / (b[axis] - a[axis]))
                    cut((q[axis] - a[axis]) / (b[axis] - a[axis]))
        cuts.sort()
        parts = []
        for t0, t1 in zip(cuts, cuts[1:]):
            x, y = a[0] + dx * (t0 + t1) / 2, a[1] + dy * (t0 + t1) / 2

            def depth(triangle):
                edges = _edges(self.points, triangle)
                area = sum(p[2] for p in edges)
                return min((p[0] * x + p[1] * y + p[2]) / area for p in edges)

            triangle = next((t for t in self.triangles if depth(t) >= -EPS), None)
            parts.append((t0, t1, _affine(self.points, triangle or max(self.triangles, key=depth))))
        return parts

    def _turned(self, normal, matrix):
        """A direction after an affine change (a, b, d, e) of the surface it belongs to."""
        a, b, d, e = matrix
        area = a * e - b * d
        return (e * normal[0] - d * normal[1]) / area, (-b * normal[0] + a * normal[1]) / area

    def bend(self, vertices, line):
        """The surface after reshaping: [(from, to, kind)]."""
        a, b = ([min(1.0, max(0.0, v)) for v in self.inside(vertices[i])] for i in line[:2])
        kind, (c, s), (sx, sy) = line[2] & 15, self.turn, self.scale
        nx, ny = NORMALS[kind]
        normal = (nx * c + ny * s) * sx, (-nx * s + ny * c) * sy
        parts = []
        for t0, t1, f in self.split(a, b):
            ends = []
            for t in (t0, t1):
                x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
                to = f[0] * x + f[1] * y + f[2], f[3] * x + f[4] * y + f[5]
                ends.append((to, max(abs(to[0] - x), abs(to[1] - y)) <= 16 * EPS))
            parts.append((ends, f))
        # Sloped undersides of the stock bases stay the kind they were, until moved.
        keep = self.base and kind != FLOOR and all(still for ends, _ in parts for _, still in ends)
        out, wide = [], self.size[0] / self.size[1]
        for ends, f in parts:
            nx, ny = normal if keep else self._turned(normal, (f[0], f[1] * wide, f[3] / wide, f[4]))
            nx, ny = nx / sx, ny / sy
            nx, ny = c * nx - s * ny, s * nx + c * ny
            if abs(ny) >= abs(nx):
                kind = FLOOR if ny >= 0 else CEILING
            else:
                kind = RIGHT_WALL if nx >= 0 else LEFT_WALL
            out.append([self.outside(*ends[0][0]), self.outside(*ends[1][0]), kind])
        # Neighbours must meet in exactly the same point.
        for before, after in zip(out, out[1:]):
            after[0] = before[1]
        return out


def _records(data):
    from tools import verify_meta_stage_runtime as runtime
    header = struct.unpack_from(">4sHHI12H12I", data)
    visuals = [struct.unpack_from(">HHIIfffIHH", data, header[18] + i * 32) for i in range(header[5])]
    forced = {entry["line_id"]: FORCED[entry["kind"]]
              for entries in runtime._collision_kind_records(data, header).values() for entry in entries}
    return runtime._shape_records(data, header), forced, visuals


def _backwards(a, b, kind):
    """Melee expects floors to run right, ceilings left, left walls up and right walls down."""
    if kind in (FLOOR, CEILING):
        return b[0] < a[0] if kind == FLOOR else b[0] > a[0]
    return b[1] < a[1] if kind == LEFT_WALL else b[1] > a[1]


def cages(package, data):
    """The reshaped pieces, by component."""
    shapes, _, visuals = _records(data)
    return {index: _Cage(index, package["components"][index], shape, package["vertices"], package["lines"], visuals)
            for index, shape in shapes.items() if any(p[:2] != p[2:] for p in shape["points"])}


def bend_collision(package, data, bent):
    """Replace the package's surfaces with the reshaped and forced ones."""
    _, forced, _ = _records(data)
    package["inner_ends"] = {}
    if not bent and not forced:
        return
    vertices, lines = package["vertices"], package["lines"]
    pieces, first, last, welds = [], {}, {}, {}
    for index, line in enumerate(lines):
        a, b = vertices[line[0]], vertices[line[1]]
        if line[2] & EMPTY or a == b:
            continue
        cage = bent.get(line[6])
        parts = cage.bend(vertices, line) if cage else [[a, b, line[2] & 15]]
        if cage:
            # Surfaces that shared a corner still share it.
            parts[0][0] = welds.setdefault(line[0], parts[0][0])
            parts[-1][1] = welds.setdefault(line[1], parts[-1][1])
            parts = [part for part in parts if part[0] != part[1]]
        for n, (a, b, kind) in enumerate(parts):
            ends = [n == 0, n == len(parts) - 1]
            first.setdefault(index, len(pieces))
            last[index] = len(pieces)
            pieces.append({"a": a, "b": b, "kind": forced.get(index, kind), "line": line, "ends": ends,
                           "links": [None if ends[0] else len(pieces) - 1, None if ends[1] else len(pieces) + 1],
                           "forced": index in forced})

    def neighbour(at, side):
        # Past surfaces that are not there, as the game does.
        for _ in lines:
            if not 0 <= at < len(lines):
                break
            found = (last, first)[side].get(at)
            if found is not None:
                return found
            at = lines[at][4 + side]
        return -1

    for piece in pieces:
        for side in (0, 1):
            if piece["links"][side] is None:
                piece["links"][side] = neighbour(piece["line"][4 + side], side)
    for piece in pieces:
        if piece["forced"] and _backwards(piece["a"], piece["b"], piece["kind"]):
            piece["a"], piece["b"] = piece["b"], piece["a"]
            piece["links"].reverse()
            piece["ends"].reverse()
    out = []
    for index, piece in enumerate(pieces):
        links = list(piece["links"])
        for side, (mine, theirs) in enumerate((("a", "b"), ("b", "a"))):
            other = pieces[links[side]] if links[side] >= 0 else None
            if other and (piece["forced"] or other["forced"]) and piece[mine] != other[theirs]:
                links[side] = -1
        line, start = piece["line"], len(vertices)
        vertices += [piece["a"], piece["b"]]
        out.append((start, start + 1, line[2] & ~15 | piece["kind"], line[3], *links, *line[6:]))
        package["inner_ends"][index] = [not end for end in piece["ends"]]
    package["lines"] = out


# --------------------------------------------------------------------- the art

HIDDEN_BELOW = -4000
TURN_Y, MOVE_X = 2, 5
# What a joint says about how its own art is drawn: light, shine, and the passes it is in.
DRAWING = 0x1C0180
BILLBOARD, SKELETON, SPLINE, PARTICLES, INSTANCE = 0xE00, 0x3000, 0x4000, 0x20, 0x1000
POSITION, NORMAL, NORMAL_SET = 9, 10, 25
COLORS = (11, 12)
QUADS, TRIANGLES, STRIP, FAN = 0x80, 0x90, 0x98, 0xA0
SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4}
CODES = {0: "B", 1: "b", 2: "H", 3: "h", 4: "f"}
COLOR_SIZES = {0: 2, 1: 3, 2: 4, 3: 2, 4: 3, 5: 4}


def _multiply(a, b):
    return [[a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] + (a[i][3] if j == 3 else 0)
             for j in range(4)] for i in range(3)]


def _inverse(m):
    cross = [[m[(i + 1) % 3][(j + 1) % 3] * m[(i + 2) % 3][(j + 2) % 3]
              - m[(i + 1) % 3][(j + 2) % 3] * m[(i + 2) % 3][(j + 1) % 3] for j in range(3)] for i in range(3)]
    size = sum(m[0][j] * cross[0][j] for j in range(3))
    if abs(size) < 1e-18:
        return None
    out = [[cross[j][i] / size for j in range(3)] for i in range(3)]
    return [row + [-sum(row[k] * m[k][3] for k in range(3))] for row in out]


def _joint_matrix(turn, scale, move, above):
    """A joint's own matrix. Melee undoes the scale of the joint above it."""
    (sx, sy, sz), (cx, cy, cz) = map(math.sin, turn), map(math.cos, turn)
    m = [[cy * cz, sx * sy * cz - cx * sz, cx * sy * cz + sx * sz],
         [cy * sz, sx * sy * sz + cx * cz, cx * sy * sz - sx * cz], [-sy, sx * cy, cx * cy]]
    return [[m[i][j] * scale[j] * (above[j] / above[i] if above else 1) for j in range(3)] + [move[i]]
            for i in range(3)]


class _Archive:
    """The data of a stage archive, with room for more at its end."""

    def __init__(self, data):
        size, count, self.publics, self.externs = struct.unpack_from(">4I", data, 4)
        self.head = data[20:32]
        self.data = bytearray(data[32:32 + size])
        self.pointers = set(struct.unpack_from(f">{count}I", data, 32 + size))
        self.tail = data[32 + size + 4 * count:]

    def u32(self, at):
        return struct.unpack_from(">I", self.data, at)[0]

    def u16(self, at):
        return struct.unpack_from(">H", self.data, at)[0]

    def add(self, part, align=4):
        self.data += bytes(-len(self.data) % align)
        at = len(self.data)
        self.data += part
        return at

    def point(self, at, to):
        struct.pack_into(">I", self.data, at, to)
        self.pointers.add(at)

    def clear(self, at):
        struct.pack_into(">I", self.data, at, 0)
        self.pointers.discard(at)

    def copy(self, at, size):
        new = self.add(self.data[at:at + size])
        self.pointers |= {new + i for i in range(0, size, 4) if at + i in self.pointers}
        return new

    def animated(self, joint, animation, kind):
        """The joints from this one on whose animation has that kind of track."""
        found = set()
        while joint and animation:
            track = self.u32(animation + 8) and self.u32(self.u32(animation + 8) + 8)
            while track:
                if self.data[track + 12] == kind:
                    found.add(joint)
                track = self.u32(track)
            found |= self.animated(self.u32(joint + 8), self.u32(animation), kind)
            joint, animation = self.u32(joint + 12), self.u32(animation + 4)
        return found

    def pack(self):
        self.data += bytes(-len(self.data) % 4)
        pointers = sorted(self.pointers)
        size = 32 + len(self.data) + 4 * len(pointers) + len(self.tail)
        return (struct.pack(">5I", size, len(self.data), len(pointers), self.publics, self.externs) + self.head
                + bytes(self.data) + struct.pack(f">{len(pointers)}I", *pointers) + self.tail)


class _Mesh:
    """One mesh, read into plain vertices: a place in the cage, then every value."""

    def __init__(self, archive, at, poses, cage):
        self.archive, self.at = archive, at
        self.attributes = []
        read = archive.u32
        entry = read(at + 8)
        while read(entry) != 255:
            name, how, count, kind = struct.unpack_from(">4I", archive.data, entry)
            self.attributes.append((name, how, count, kind, archive.data[entry + 16],
                                    archive.u16(entry + 18), read(entry + 20)))
            entry += 24
        # Where each attribute's values lie in a vertex, after x and y.
        self.slices, start = [], 2
        for name, _, count, *_ in self.attributes:
            size = (1 if name < POSITION else 3 if name in (POSITION, NORMAL) else 9 if name == NORMAL_SET
                    else 4 if name in COLORS else count + 1)
            self.slices.append((start, start + size))
            start += size
        self.vertices, self.tags, self.runs = [], [], []
        self._read_runs(poses, cage)

    def _value(self, attribute, at):
        name, _, count, kind, shift, _, _ = attribute
        data = self.archive.data
        if name < POSITION:
            return (data[at],)
        if name in COLORS:
            if kind in (1, 2):
                return (*data[at:at + 3], 255)
            if kind == 5:
                return tuple(data[at:at + 4])
            if kind == 4:
                value = int.from_bytes(data[at:at + 3], "big")
                return tuple((value >> k & 63) * 255 / 63 for k in (18, 12, 6, 0))
            value = int.from_bytes(data[at:at + 2], "big")
            if kind == 3:
                return tuple((value >> k & 15) * 17 for k in (12, 8, 4, 0))
            return (value >> 11) * 255 / 31, (value >> 5 & 63) * 255 / 63, (value & 31) * 255 / 31, 255
        amount = {POSITION: count + 2, NORMAL: 3, NORMAL_SET: 9}.get(name, count + 1)
        if name in (NORMAL, NORMAL_SET):
            shift = {1: 6, 3: 14}.get(kind, shift)
        values = struct.unpack_from(f">{amount}{CODES[kind]}", data, at)
        if kind != 4:
            values = tuple([v / (1 << shift) for v in values])
        return values + (0.0,) if name == POSITION and amount == 2 else values

    def _direct_size(self, attribute):
        name, _, count, kind, *_ = attribute
        if name < POSITION:
            return 1
        if name in COLORS:
            return COLOR_SIZES[kind]
        return SIZES[kind] * {POSITION: count + 2, NORMAL: 3, NORMAL_SET: 9}.get(name, count + 1)

    def _read_runs(self, poses, cage):
        data = self.archive.data
        at = self.archive.u32(self.at + 16)
        end = at + self.archive.u16(self.at + 14) * 32
        layout = [(1 if how == 2 else 2 if how == 3 else self._direct_size(a), how, a[5], a[6], a)
                  for a in self.attributes for how in (a[1],)]
        stride = sum(item[0] for item in layout)
        position = next(i for i, a in enumerate(self.attributes) if a[0] == POSITION)
        seen, values = {}, [{} for _ in layout]
        (left, bottom), (wide, high) = cage.low, cage.size
        while at < end:
            code = data[at]
            if not code:
                at += 1
                continue
            count = self.archive.u16(at + 1)
            at += 3
            run = []
            for _ in range(count):
                raw = bytes(data[at:at + stride])
                found = seen.get(raw)
                if found is None:
                    vertex, offset, spot = [], at, None
                    for number, (size, how, step, base, attribute) in enumerate(layout):
                        key = raw[offset - at:offset - at + size]
                        value = values[number].get(key)
                        if value is None:
                            place = offset if how == 1 else base + step * int.from_bytes(key, "big")
                            value = values[number][key] = self._value(attribute, place)
                        if number == position:
                            spot = value
                        vertex += value
                        offset += size
                    tag = raw[0] // 3 if self.attributes[0][0] == 0 else 0
                    pose = poses[tag]
                    x, y = (pose[i][0] * spot[0] + pose[i][1] * spot[1] + pose[i][2] * spot[2] + pose[i][3]
                            for i in (0, 1))
                    found = seen[raw] = len(self.vertices)
                    self.vertices.append(((x - left) / wide, (y - bottom) / high, *vertex))
                    self.tags.append(tag)
                run.append(found)
                at += stride
            self.runs.append((code & 0xF8, run))


def _triangles(code, count):
    if code == STRIP:
        return [(i, i + 1, i + 2) if i % 2 == 0 else (i + 1, i, i + 2) for i in range(count - 2)]
    if code == FAN:
        return [(0, i, i + 1) for i in range(1, count - 1)]
    if code == QUADS:
        return [t for i in range(0, count - 3, 4) for t in ((i, i + 1, i + 2), (i, i + 2, i + 3))]
    return [(i, i + 1, i + 2) for i in range(0, count - 2, 3)]


def _edge_on(a, b, c):
    """Whether a triangle is seen exactly from its side."""
    ux, uy, vx, vy = b[0] - a[0], b[1] - a[1], c[0] - a[0], c[1] - a[1]
    longest = max(abs(ux), abs(uy), abs(vx), abs(vy), abs(vx - ux), abs(vy - uy))
    return abs(ux * vy - uy * vx) <= EPS * longest


def _flat(a, b, c):
    ux, uy, uz, vx, vy, vz = (q[i] - a[i] for q in (b, c) for i in range(3))
    x, y, z = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
    size = max(ux * ux + uy * uy + uz * uz, vx * vx + vy * vy + vz * vz)
    return x * x + y * y + z * z <= 1e-14 * size * size


class _Bender:
    """Writes bent copies of a mesh's vertices and triangles.

    Places are where the game will put the mesh's joints, if not at its poses."""

    def __init__(self, mesh, poses, cage, places=None):
        self.mesh, self.poses, self.cage, self.places = mesh, poses, cage, places or poses
        self.views = [_inverse(pose) for pose in poses]
        self.inverses = [_inverse(place) for place in self.places]
        self.out, self.done, self.matrices, self.runs = [], {}, {}, []
        self.position = next(s for a, s in zip(mesh.attributes, mesh.slices) if a[0] == POSITION)[0]
        self.normals = [i for a, s in zip(mesh.attributes, mesh.slices) if a[0] in (NORMAL, NORMAL_SET)
                        for i in range(*s, 3)]

    def matrix(self, cells, cell, tag):
        key = cells, cell, tag
        if key not in self.matrices:
            f = cells.cells[cell][0]
            (left, bottom), (wide, high) = self.cage.low, self.cage.size
            b, d = f[1] * wide / high, f[3] * high / wide
            bend = [[f[0], b, 0, left + wide * f[2] - f[0] * left - b * bottom],
                    [d, f[4], 0, bottom + high * f[5] - d * left - f[4] * bottom], [0, 0, 1, 0]]
            whole = _multiply(self.inverses[tag], _multiply(bend, self.poses[tag]))
            self.matrices[key] = whole, _inverse(whole), self.views[tag], self.inverses[tag]
        return self.matrices[key]

    def bend(self, vertex, cells, cell, tag=0):
        """A vertex moved with one cell, as its number in the new mesh."""
        m, back, view, new_view = self.matrix(cells, cell, tag)
        out = list(vertex[2:])
        i = self.position
        x, y, z = vertex[i:i + 3]
        out[i - 2:i + 1] = [row[0] * x + row[1] * y + row[2] * z + row[3] for row in m]
        for i in self.normals:
            x, y, z = vertex[i:i + 3]
            new = [back[0][j] * x + back[1][j] * y + back[2][j] * z for j in range(3)]
            # The new direction, as long as the old one was on screen.
            was, now = (math.sqrt(sum((v[0][j] * n[0] + v[1][j] * n[1] + v[2][j] * n[2]) ** 2
                                      for j in range(3))) for v, n in ((view, (x, y, z)), (new_view, new)))
            out[i - 2:i + 1] = [v * was / now for v in new] if now else (x, y, z)
        self.out.append(out)
        return len(self.out) - 1

    def corner(self, index, cells, cell):
        key = index, cells, cell
        if key not in self.done:
            self.done[key] = self.bend(self.mesh.vertices[index], cells, cell, self.mesh.tags[index])
        return self.done[key]

    def add(self, code, run):
        if code in (QUADS, TRIANGLES) and self.runs and self.runs[-1][0] == code and len(self.runs[-1][1]) + len(run) <= MOST:
            self.runs[-1][1].extend(run)
        else:
            self.runs.append((code, list(run)))

    def loose(self, cells):
        """Move the corners only, for small figures and lines."""
        for code, run in self.mesh.runs:
            self.add(code, [self.corner(i, cells, cells.owner(*self.mesh.vertices[i][:2])) for i in run])

    def solid(self, cells_for):
        """Cut every triangle along the cells it crosses and move each part."""
        vertices, holding, order = self.mesh.vertices, {}, {}
        for code, run in self.mesh.runs:
            cells = cells_for([vertices[i] for i in run])
            if code not in (QUADS, TRIANGLES, STRIP, FAN):
                self.add(code, [self.corner(i, cells, cells.owner(*vertices[i][:2])) for i in run])
                continue
            for i in run:
                if (cells, i) not in holding:
                    holding[cells, i] = cells.holding(*vertices[i][:2])
            homes, corners = [], [[run[i] for i in t] for t in _triangles(code, len(run))]
            for triangle in corners:
                key = cells, *triangle
                if key not in order:
                    a, b, c = triangle
                    shared = holding[cells, a] & holding[cells, b] & holding[cells, c]
                    home = (shared & -shared).bit_length() - 1
                    if home >= 0 and _edge_on(*(vertices[i] for i in triangle)):
                        middle = cells.owner(*(sum(vertices[i][k] for i in triangle) / 3 for k in (0, 1)))
                        home = middle if shared >> middle & 1 else -1
                    order[key] = home
                homes.append(order[key])
            if homes and homes[0] >= 0 and homes.count(homes[0]) == len(homes):
                self.add(code, [self.corner(i, cells, homes[0]) for i in run])
                continue
            for triangle, home in zip(corners, homes):
                if home >= 0:
                    self.add(TRIANGLES, [self.corner(i, cells, home) for i in triangle])
                else:
                    self.cut(triangle, cells)

    def cut(self, triangle, cells):
        points = [self.mesh.vertices[i] for i in triangle]
        number = dict(zip(points, triangle))
        side_on = _edge_on(*points)
        spot = self.position
        parts = {cell: _inside(cells.cells[cell][1], points) for cell in cells.near(points)}
        parts = {cell: part for cell, part in parts.items() if part}
        for cell, part in parts.items():
            # One along an edge is in the cells on both sides, or by rounding in only one of them.
            if side_on and cells.deepest(*(sum(p[k] for p in part) / len(part) for k in (0, 1)), parts) != cell:
                continue
            places = [p[spot:spot + 3] for p in part]
            if all(_flat(places[0], places[i], places[i + 1]) for i in range(1, len(part) - 1)):
                continue
            new = [self.corner(number[p], cells, cell) if p in number else self.bend(p, cells, cell) for p in part]
            self.add({3: TRIANGLES, 4: QUADS}.get(len(new), FAN), new)

    # ---- writing

    @staticmethod
    def _encode(attribute, values, scale, stretch):
        """(count, type, shift, stride, bytes for each value), as small as it can be."""
        name, _, count, kind, shift, *_ = attribute
        if name in COLORS:
            whole = [[min(255, max(0, round(v))) for v in value] for value in values]
            if kind in (1, 2):
                return count, 1, 0, 3, [bytes(v[:3]) for v in whole]
            if kind == 3 and all(v % 17 == 0 for value in whole for v in value):
                return count, 3, 0, 2, [bytes((v[0] // 17 << 4 | v[1] // 17, v[2] // 17 << 4 | v[3] // 17))
                                        for v in whole]
            return 1, 5, 0, 4, [bytes(v) for v in whole]
        amount = len(values[0])
        top = max(max(map(abs, value)) for value in values)
        if name in (NORMAL, NORMAL_SET):
            # Art squashed along one axis needs finer steps to keep its shading,
            # and the two extra directions of a bump map are very short.
            grain = 256 << (6 if name == NORMAL_SET else min(6, math.ceil(math.log2(stretch))))
            if top < 1.99:
                pack, step = struct.Struct(f">{amount}h").pack, 16384 // grain
                return count, 3, 14, 2 * amount, [pack(*[round(v * grain) * step for v in value]) for value in values]
        else:
            bits = 15
            while bits >= 0 and top * (1 << bits) > 32766:
                bits -= 1
            if name == POSITION:
                count, need = 1, max(0, math.ceil(math.log2(128 * scale)))
                bits, grain = min(bits, need) if bits >= need else -1, 1 << need + 3
            else:
                need, grain = max(10, shift if kind != 4 else 10), 4096
                bits = min(bits, need) if bits >= need else -1
            if bits >= 0:
                pack, size = struct.Struct(f">{amount}h").pack, 1 << bits
                return count, 3, bits, 2 * amount, [pack(*[round(v * size) for v in value]) for value in values]
        pack = struct.Struct(f">{amount}f").pack
        return count, 4, 0, 4 * amount, [pack(*[round(v * grain) / grain for v in value]) for value in values]

    def write(self):
        archive, at = self.mesh.archive, self.mesh.at
        sizes = [math.sqrt(sum(pose[i][j] ** 2 for i in range(3))) for pose in self.places for j in range(3)]
        scale, stretch = max(1, *self.cage.scale) * max(sizes), max(sizes) / min(sizes)
        table, places, columns = bytearray(), [], []
        for attribute, (start, end) in zip(self.mesh.attributes, self.mesh.slices):
            name = attribute[0]
            values = [vertex[start - 2:end - 2] for vertex in self.out]
            if name < POSITION:
                table += struct.pack(">4IBBHI", name, 1, attribute[2], attribute[3], 0, 0, 0, 0)
                columns.append([bytes((round(value[0]),)) for value in values])  # cutting blends them too
                continue
            count, kind, shift, stride, packed = self._encode(attribute, values, scale, stretch)
            numbers = {}
            column = [numbers.setdefault(value, len(numbers)) for value in packed]
            if len(numbers) > MOST:
                raise ValueError(TOO_MUCH_ART)
            wide = 2 if len(numbers) > 255 else 1
            columns.append([number.to_bytes(wide, "big") for number in column])
            places.append((len(table) + 20, archive.add(b"".join(numbers))))
            table += struct.pack(">4IBBHI", name, wide + 1, count, kind, shift, 0, stride, 0)
        table += struct.pack(">I20x", 255)
        joined = [b"".join(parts) for parts in zip(*columns)]
        display = bytearray()
        for code, run in self.runs:
            display += struct.pack(">BH", code, len(run)) + b"".join([joined[i] for i in run])
        display += bytes(-len(display) % 32)
        if len(display) // 32 > MOST:
            raise ValueError(TOO_MUCH_ART)
        new = archive.add(table)
        for offset, place in places:
            archive.point(new + offset, place)
        archive.point(at + 8, new)
        archive.point(at + 16, archive.add(display, 32))
        struct.pack_into(">H", archive.data, at + 14, len(display) // 32)


def _fnv(data):
    value = 2166136261
    for byte in data:
        value = (value ^ byte) * 16777619 & 0xFFFFFFFF
    return value


class _Painter:
    """Bends all the art that belongs to one reshaped piece."""

    def __init__(self, archive, package, cage, name, whole=False):
        self.archive, self.cage, self.name, self.whole = archive, cage, name, whole
        self.poses, self.special_mesh = {}, None
        self.centered, self.spinning = set(), set()
        lines, vertices = package["lines"], package["vertices"]
        own = [line for line in lines if line[6] == cage.index and not line[2] & EMPTY]
        lines = [tuple(cage.inside(vertices[v]) for v in line[:2]) for line in own]
        plain = _cage_cells(cage.points, cage.triangles)
        charts, key = _charts(), hashlib.sha1(name.encode()).hexdigest()[:8]

        def follow(number):
            chart = charts["charts"][number] if number is not None else None
            if chart is None or not _pinned(chart, lines):
                return None
            cells = _compose(plain, _chart_cells(chart))
            return cells and _Cells(cells)

        self.cells = follow(charts["pieces"].get(key)) or _Cells(plain)
        self.special = charts["meshes"].get(key)
        self.special_cells = follow(self.special["chart"]) if self.special else None
        (x, y), (c, s), (sx, sy) = cage.at, cage.turn, cage.scale
        self.home = _inverse([[c * sx, -s * sy, 0, x], [s * sx, c * sy, 0, y], [0, 0, 1, 0]])

    def tree(self, joint, matrix, scale, alone=False, above=None, onto=None):
        """A joint with everything under it and, unless it is alone, beside it.

        Onto is the joint that takes over all the art, and its pose."""
        read = self.archive.u32
        while joint and joint not in self.poses:
            flags = read(joint + 4)
            turn, size, move = (struct.unpack_from(">3f", self.archive.data, joint + at) for at in (20, 32, 44))
            if move[1] < HIDDEN_BELOW:
                # Parked out of sight until the stage's own code shows it in its place.
                size, move = (1, 1, 1), (0, 0, 0)
            size = tuple(v or 1 for v in size)
            if flags & BILLBOARD:
                move = self.carry(joint, matrix, move)
            pose = _multiply(matrix, _joint_matrix(turn, size, move, scale))
            self.poses[joint] = pose
            goal = onto
            if joint in self.centered:
                # Its animation keeps it in the stage's middle, so its art has to stand beside it.
                goal = joint, _multiply(matrix, _joint_matrix(turn, size, (0, *move[1:]), scale))
            elif above and joint in self.spinning and self.uneven():
                # Bent art cannot go round: its high side would come up through the floor.
                goal = above, matrix
            if flags & 8:
                below = scale
            else:
                below = tuple(a * b for a, b in zip(size, scale)) if scale else size
            # Art that always faces the camera moves as a whole, with what hangs on it.
            if not flags & BILLBOARD:
                if read(joint + 16) and not flags & (SPLINE | PARTICLES):
                    self.meshes(joint, pose, goal)
                if read(joint + 8) and not flags & INSTANCE:
                    self.tree(read(joint + 8), pose, below, above=joint, onto=goal)
            if alone:
                return
            joint = read(joint + 12)

    def uneven(self):
        """Whether some parts of the piece have moved further than others."""
        moves = []
        for x in range(17):
            for y in range(1, 8):
                x1, y1 = x / 16, y / 8
                f = self.cells.cells[self.cells.owner(x1, y1)][0]
                moves.append(((f[0] * x1 + f[1] * y1 + f[2] - x1) * self.cage.size[0] * self.cage.scale[0],
                              (f[3] * x1 + f[4] * y1 + f[5] - y1) * self.cage.size[1] * self.cage.scale[1]))
        return any(max(m[i] for m in moves) - min(m[i] for m in moves) > 0.5 for i in (0, 1))

    def carry(self, joint, matrix, move):
        whole = _multiply(self.home, matrix)
        x, y = (sum(whole[i][k] * move[k] for k in range(3)) + whole[i][3] for i in (0, 1))
        (left, bottom), (wide, high) = self.cage.low, self.cage.size
        x, y = (x - left) / wide, (y - bottom) / high
        f = self.cells.cells[self.cells.owner(x, y)][0]
        back = _inverse(whole)
        if back is None:
            return move
        by = wide * (f[0] * x + f[1] * y + f[2] - x), high * (f[3] * x + f[4] * y + f[5] - y)
        move = tuple(move[i] + back[i][0] * by[0] + back[i][1] * by[1] for i in range(3))
        struct.pack_into(">3f", self.archive.data, joint + 44, *move)
        return move

    def meshes(self, joint, pose, onto):
        archive, read, groups = self.archive, self.archive.u32, []
        group = read(joint + 16)
        while group:
            meshes, mesh = [], read(group + 12)
            while mesh:
                meshes.append(mesh)
                mesh = read(mesh + 4)
            groups.append((group, meshes))
            group = read(group + 4)
        if any(archive.u16(mesh + 12) & SKELETON for _, meshes in groups for mesh in meshes):
            # A figure with a skeleton has to stay as it is on the disc.
            return
        link = joint + 16
        if onto and onto[0] != joint:
            archive.clear(link)
            flags = read(onto[0] + 4) | read(joint + 4) & DRAWING
            struct.pack_into(">I", archive.data, onto[0] + 4, flags)
            link = onto[0] + 16
            while read(link):
                link = read(link) + 4
        for group, meshes in groups:
            group = archive.copy(group, 16)
            archive.point(link, group)
            link, below = group + 4, group + 12
            for mesh in meshes:
                new = archive.copy(mesh, 24)
                archive.point(below, new)
                below = new + 4
                self.mesh(mesh, new, pose, onto)

    def mesh(self, old, new, pose, onto):
        other = self.archive.u32(new + 20)
        poses = [_multiply(self.home, pose)]
        places = [_multiply(self.home, onto[1])] if onto else None
        if other:
            if other not in self.poses:
                return
            poses.append(_multiply(self.home, self.poses[other]))
        if any(_inverse(pose) is None for pose in poses):
            return
        bender = _Bender(_Mesh(self.archive, new, poses, self.cage), poses, self.cage, places)
        if other or self.whole:
            bender.loose(self.cells)
        elif old == self.special_mesh and self.fits(poses[0]):
            bender.solid(self.special_or_plain)
        else:
            bender.solid(lambda _: self.cells)
        bender.write()

    # ---- the one mesh whose trim follows a chart of its own

    def find_special(self, wrapper):
        """The mesh the special chart was made for, if this is exactly that mesh."""
        if not self.special_cells:
            return None
        archive, read, special = self.archive, self.archive.u32, self.special
        for path in special["paths"]:
            joint = wrapper
            for steps in path:
                joint = joint and read(joint + 8)
                for _ in range(steps):
                    joint = joint and read(joint + 12)
            at = joint and read(joint + 16)
            for _ in range(special["group"]):
                at = at and read(at + 4)
            at = at and read(at + 12)
            for _ in range(special["mesh"]):
                at = at and read(at + 4)
            if not at or archive.u16(at + 12) != special["flags"] or archive.u16(at + 14) != special["blocks"]:
                continue
            table, display = read(at + 8), read(at + 16)
            found = [[*struct.unpack_from(">4I", archive.data, table + i * 24), archive.data[table + i * 24 + 16],
                      archive.u16(table + i * 24 + 18)] for i in range(3)]
            if found != special["attributes"] or read(table + 72) != 255:
                continue
            places = read(table + 20) + special["first"] * found[0][5]
            if (_fnv(archive.data[display:display + special["blocks"] * 32]) == special["display_hash"]
                    and _fnv(archive.data[places:places + special["count"] * found[0][5]]) == special["position_hash"]):
                return at
        return None

    def fits(self, pose):
        return all(abs((pose[i][j] - (self.cage.low[i] if j == 3 else 0)) / self.cage.size[i]
                       - self.special["pose"][i][j]) <= EPS for i in (0, 1) for j in range(4))

    def special_or_plain(self, corners):
        for left, bottom, right, top in self.special["regions"]:
            if all(left <= v[0] <= right and bottom <= v[1] <= top for v in corners):
                return self.special_cells
        return self.cells


def bend_art(data, package, compiled, bent):
    """The stage archive with the art of every reshaped piece bent."""
    components = package["components"]
    names = [c["prototype_id"] for c in compiled.summary["components"]]
    # Parts of Final Destination are animated to stay in the stage's middle.
    moved = [i for i, c in enumerate(components) if names[i] == "final_destination_base" and c[9] and i not in bent]
    if not bent and not moved:
        return data
    archive = _Archive(data)
    read = archive.u32
    groups = read(_public(data, "map_head") + 8)

    def wrapper(component):
        joint = read(read(groups + component[19] * 52) + 8)
        for _ in range(component[20] & 0x7FFF):
            joint = read(joint + 12)
        return joint

    def linked(painter, name):
        for group in LINKED_GROUPS.get(name, ()):
            root, animation = read(groups + group * 52), read(groups + group * 52 + 4)
            animation = animation and read(animation)
            if name == "final_destination_base":
                painter.centered = archive.animated(root, animation, MOVE_X) & {root}
                painter.spinning = archive.animated(root, animation, TURN_Y)
            if painter.centered or not painter.whole:
                painter.tree(root, [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]], None, alone=True)

    for index in moved:
        cage = _Cage(index, components[index], UNBENT, package["vertices"], package["lines"], ())
        linked(_Painter(archive, package, cage, names[index], whole=True), names[index])
    for index, cage in bent.items():
        component = components[index]
        painter = _Painter(archive, package, cage, names[index])
        if component[19] != NONE:
            root = read(groups + component[19] * 52)
            top = wrapper(component)
            painter.special_mesh = painter.find_special(top)
            turn, size, move = (struct.unpack_from(">3f", archive.data, root + at) for at in (20, 32, 44))
            painter.tree(top, _joint_matrix(turn, size, move, None), size, alone=True)
        linked(painter, names[index])
    return archive.pack()


def _public(data, wanted):
    size, relocations, publics, externs = struct.unpack_from(">4I", data, 4)
    table = 0x20 + size + 4 * relocations
    strings = table + 8 * (publics + externs)
    for index in range(publics):
        offset, name = struct.unpack_from(">II", data, table + 8 * index)
        if data[strings + name:data.index(b"\0", strings + name)] == wanted.encode():
            return offset
    raise ValueError("The stage has no " + wanted + ".")
