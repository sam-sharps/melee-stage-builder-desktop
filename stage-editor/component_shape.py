#!/usr/bin/env -S uv run python
"""Versioned component-local shape contract shared by both editors.

Source points are immutable coordinates in the original collision-bounds cage.
Only target points move; explicit topology makes insertion shape-preserving.
This module never bakes a warp into DAT or package collision geometry.
"""
from __future__ import annotations

from copy import deepcopy
import math
from typing import Any

SHAPE_VERSION = 2
SHAPE_HELPER_FLAG = 0x8000
SHAPE_HELPER_BYTES = 8
SHAPE_EPSILON = 1e-6
SHAPE_MAX_POINTS = 64
SHAPE_MAX_TRIANGLES = 122
_CORNERS = ((0, 0), (1, 0), (1, 1), (0, 1))


def initial_shape() -> dict[str, Any]:
    return {"version": 1, "points": [[x, y, x, y] for x, y in _CORNERS],
            "triangles": [[0, 1, 2], [0, 2, 3]]}


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _near(a, b):
    return abs(a[0] - b[0]) <= SHAPE_EPSILON and abs(a[1] - b[1]) <= SHAPE_EPSILON


def _finite32(x):
    return math.isfinite(x) and abs(x) <= 3.4028234663852886e38


def _intersects(a, b, c, d):
    def on(p, q, r):
        return (abs(_cross(p, q, r)) <= SHAPE_EPSILON
                and min(p[0], q[0]) - SHAPE_EPSILON <= r[0] <= max(p[0], q[0]) + SHAPE_EPSILON
                and min(p[1], q[1]) - SHAPE_EPSILON <= r[1] <= max(p[1], q[1]) + SHAPE_EPSILON)
    return ((_cross(a, b, c) * _cross(a, b, d) < 0 and _cross(c, d, a) * _cross(c, d, b) < 0)
            or on(a, b, c) or on(a, b, d) or on(c, d, a) or on(c, d, b))


def shape_errors(shape: object) -> list[str]:
    if (not isinstance(shape, dict) or type(shape.get("version")) is not int
            or shape["version"] not in (1, SHAPE_VERSION)):
        return ["Invalid shape format"]
    points, triangles = shape.get("points"), shape.get("triangles")
    if not isinstance(points, list) or not isinstance(triangles, list):
        return ["Invalid shape format"]
    if not 4 <= len(points) <= SHAPE_MAX_POINTS or not 2 <= len(triangles) <= SHAPE_MAX_TRIANGLES:
        return ["Shape exceeds its point or triangle limit"]
    helpers = shape.get("helpers", [])
    if (not isinstance(helpers, list)
            or (shape["version"] == 2 and "helpers" not in shape)
            or any(type(i) is not int or not 0 <= i < len(points) for i in helpers)
            or len(set(helpers)) != len(helpers)
            or (shape["version"] == 1 and helpers)):
        return ["Invalid shape helper indices"]
    for p in points:
        if (not isinstance(p, list) or len(p) != 4
                or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not _finite32(x) for x in p)
                or not 0 <= p[0] <= 1 or not 0 <= p[1] <= 1):
            return ["Shape points must be finite and source points inside the original cage"]
    if any(p[:2] != list(c) for p, c in zip(points, _CORNERS)):
        return ["The four original source corners must remain unchanged"]
    ax = [points[1][i] - points[0][i] for i in (2, 3)]
    ay = [points[2][i] - points[1][i] for i in (2, 3)]
    def det(a, b): return a[0] * b[1] - a[1] * b[0]
    if not _finite32(det(ax, ay)) or det(ax, ay) <= SHAPE_EPSILON:
        return ["The shape's outside extension would fold or collapse"]
    if any(_near(a, b) for i, a in enumerate(points) for b in points[i + 1:]):
        return ["Duplicate shape source point"]
    edges: dict[tuple[int, int], list[tuple[int, int]]] = {}
    used: set[int] = set()
    area = 0.0
    for t in triangles:
        if (not isinstance(t, list) or len(t) != 3
                or any(isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(points) for i in t)
                or len(set(t)) != 3):
            return ["Invalid shape triangle index"]
        a = _cross(*(points[i] for i in t))
        target_area = _cross(*(points[i][2:] for i in t))
        if a <= SHAPE_EPSILON or not _finite32(target_area) or target_area <= SHAPE_EPSILON:
            return ["A shape cell would fold or collapse"]
        area += a
        used.update(t)
        for i, a in enumerate(t):
            b = t[(i + 1) % 3]
            edges.setdefault(tuple(sorted((a, b))), []).append((a, b))
    if len(used) != len(points) or abs(area - 2) > 1e-5:
        return ["Shape triangles must cover the original cage"]
    unique = []
    for edge in edges.values():
        if len(edge) > 2 or (len(edge) == 2 and edge[0][0] != edge[1][1]):
            return ["Shape triangles must form one consistent mesh"]
        a, b = edge[0]
        unique.append((a, b))
        if len(edge) == 1 and not any(points[a][axis] == side
                                       and points[b][axis] == side
                                       for axis in (0, 1) for side in (0, 1)):
            return ["Shape has an internal hole"]
        if len(edge) == 1:
            dx, dy = points[b][0] - points[a][0], points[b][1] - points[a][1]
            delta = [points[b][i] - points[a][i] for i in (2, 3)]
            determinant = det(ax, [v / dy for v in delta]) if abs(dx) <= SHAPE_EPSILON else det([v / dx for v in delta], ay)
            if not _finite32(determinant) or determinant <= SHAPE_EPSILON:
                return ["The shape's outside extension would fold or collapse"]
    for i, (a, b) in enumerate(unique):
        for c, d in unique[i + 1:]:
            if {a, b} & {c, d}:
                continue
            if _intersects(points[a], points[b], points[c], points[d]) or _intersects(
                    points[a][2:], points[b][2:], points[c][2:], points[d][2:]):
                return ["Shape edges must not cross"]
    return []


def normalize_shape(shape: object) -> dict[str, Any] | None:
    if shape is None:
        return None
    errors = shape_errors(shape)
    if errors:
        raise ValueError(errors[0])
    helpers = sorted(shape.get("helpers", []))
    result = {"version": SHAPE_VERSION if helpers else 1,
              "points": deepcopy(shape["points"]), "triangles": deepcopy(shape["triangles"])}
    if helpers:
        result["helpers"] = helpers
    return result


def shape_helper_mask(shape: dict[str, Any]) -> bytes:
    """Encode validated helper roles; zero masks keep the legacy wire format."""
    mask = bytearray(SHAPE_HELPER_BYTES)
    for index in shape.get("helpers", []):
        mask[index >> 3] |= 1 << (index & 7)
    return bytes(mask)


def shape_helpers_from_mask(mask: bytes, point_count: int) -> list[int]:
    """Decode a marked wire extension, rejecting empty and inactive roles."""
    if len(mask) != SHAPE_HELPER_BYTES or not any(mask):
        raise ValueError("Invalid shape helper mask")
    helpers = [i for i in range(SHAPE_MAX_POINTS) if mask[i >> 3] & (1 << (i & 7))]
    if any(i >= point_count for i in helpers):
        raise ValueError("Shape helper mask references an inactive point")
    return helpers


def _weights(p, a, b, c):
    area = _cross(a, b, c)
    return [_cross(p, b, c) / area, _cross(a, p, c) / area, _cross(a, b, p) / area]


def _interpolate(points, weights):
    return [sum(p[axis] * w for p, w in zip(points, weights)) for axis in (0, 1)]


def map_shape(shape, point):
    if shape is None:
        return list(point)
    clamped = [max(0, min(1, x)) for x in point]
    def affine(p):
        return _interpolate([shape["points"][i][2:] for i in (0, 1, 2)], _weights(p, *_CORNERS[:3]))
    for t in shape["triangles"]:
        weights = _weights(clamped, *(shape["points"][i] for i in t))
        if min(weights) >= -SHAPE_EPSILON:
            mapped = _interpolate([shape["points"][i][2:] for i in t], weights)
            a, b = affine(point), affine(clamped)
            return [mapped[i] + a[i] - b[i] for i in (0, 1)]
    raise ValueError("Shape has a gap")


def insert_shape_point(original, target):
    shape = deepcopy(original or initial_shape())
    if len(shape["points"]) >= SHAPE_MAX_POINTS:
        raise ValueError(f"Shapes hold up to {SHAPE_MAX_POINTS} points")
    source = None
    for t in shape["triangles"]:
        weights = _weights(target, *(shape["points"][i][2:] for i in t))
        if min(weights) >= -SHAPE_EPSILON:
            source = [max(0, min(1, x)) for x in _interpolate([shape["points"][i] for i in t], weights)]
            break
    if source is None:
        raise ValueError("Add a point inside the shape cage")
    source_cell, edge = -1, None
    for cell, t in enumerate(shape["triangles"]):
        if min(_weights(source, *(shape["points"][i] for i in t))) < -SHAPE_EPSILON:
            continue
        source_cell = cell
        for j in range(3):
            a, b = shape["points"][t[(j + 1) % 3]], shape["points"][t[(j + 2) % 3]]
            if abs(_cross(a, b, source)) > SHAPE_EPSILON:
                continue
            axis = 0 if abs(b[0] - a[0]) >= abs(b[1] - a[1]) else 1
            f = max(0, min(1, (source[axis] - a[axis]) / (b[axis] - a[axis])))
            source = [a[i] + f * (b[i] - a[i]) for i in (0, 1)]
            edge = (t[(j + 1) % 3], t[(j + 2) % 3])
            break
        break
    if any(_near(source, p) for p in shape["points"]):
        raise ValueError("There is already a point here")
    index = len(shape["points"])
    shape["points"].append(source + map_shape(shape, source))
    append = []
    triangles = []
    for cell, t in enumerate(shape["triangles"]):
        if edge is not None:
            j = next((j for j in range(3) if (t[j], t[(j + 1) % 3]) in (edge, edge[::-1])), None)
            if j is None:
                triangles.append(t)
                continue
            a, b, c = t[j], t[(j + 1) % 3], t[(j + 2) % 3]
            triangles.append([a, index, c])
            append.append([index, b, c])
        elif cell == source_cell:
            triangles.append([t[0], t[1], index])
            append.extend([[t[1], t[2], index], [t[2], t[0], index]])
        else:
            triangles.append(t)
    shape["triangles"] = triangles + append
    return normalize_shape(shape), index


def move_shape_point(original, index, target):
    shape = deepcopy(original or initial_shape())
    if not isinstance(index, int) or not 0 <= index < len(shape["points"]):
        raise ValueError("Unknown shape point")
    shape["points"][index] = shape["points"][index][:2] + list(target)
    return normalize_shape(shape)
