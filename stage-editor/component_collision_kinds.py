"""Persistent source-edge identities for instance-local collision kinds."""
from __future__ import annotations

import math
from typing import Any

COLLISION_KIND_CODES = {"floor": 1, "ceiling": 2, "left_wall": 3, "right_wall": 4}
MAX_COLLISION_KINDS = 64
SOURCE_EDGE_TOLERANCE = 1e-5


def _source_pair(value: object) -> list[list[float]]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError("collisionKinds source must contain two 2D endpoints")
    points = []
    for point in value:
        if (not isinstance(point, list) or len(point) != 2
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in point)):
            raise ValueError("collisionKinds source endpoints must be finite numbers")
        points.append(list(point))
    if points[0] == points[1]:
        raise ValueError("collisionKinds source edge must have nonzero length")
    return sorted(points)


def normalize_collision_kinds(value: object) -> list[dict[str, Any]]:
    """Normalize only identity ordering; never move or round source endpoints."""
    if not isinstance(value, list) or len(value) > MAX_COLLISION_KINDS:
        raise ValueError("collisionKinds must be an array with at most 64 entries")
    result, seen = [], set()
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {"source", "kind"}:
            raise ValueError("collisionKinds entries require source and kind")
        kind = entry["kind"]
        if not isinstance(kind, str) or kind not in COLLISION_KIND_CODES:
            raise ValueError("collisionKinds kind must be floor, ceiling, left_wall or right_wall")
        source = _source_pair(entry["source"])
        key = tuple(tuple(point) for point in source)
        if key in seen:
            raise ValueError("collisionKinds has a duplicate source edge")
        seen.add(key)
        result.append({"source": source, "kind": kind})
    return sorted(result, key=lambda entry: entry["source"])


def resolve_collision_kinds(value: object, source_edges: list[dict[str, Any]]) -> list[dict[str, int]]:
    """Bind immutable local endpoints to one current package edge, or refuse.

    A small float32 round-trip tolerance permits transform edits. Matching is
    unordered and must be unique; nearby/coincident edges never use a guess.
    """
    entries = normalize_collision_kinds(value)
    edges = [(edge["line_id"], _source_pair(edge["source"])) for edge in source_edges]
    result, used = [], set()
    for entry in entries:
        a, b = entry["source"]
        matches = []
        for line_id, (c, d) in edges:
            def near(p, q):
                return all(abs(x - y) <= SOURCE_EDGE_TOLERANCE for x, y in zip(p, q))
            if (near(a, c) and near(b, d)) or (near(a, d) and near(b, c)):
                matches.append(line_id)
        if len(matches) != 1:
            reason = "ambiguous" if matches else "missing"
            raise ValueError(f"collisionKinds source edge is {reason} in this piece; its source geometry changed")
        line_id = matches[0]
        if type(line_id) is not int or not 0 <= line_id < 65535 or line_id in used:
            raise ValueError("collisionKinds resolves duplicate or invalid package lines")
        used.add(line_id)
        result.append({"line_id": line_id, "kind": COLLISION_KIND_CODES[entry["kind"]]})
    return sorted(result, key=lambda entry: entry["line_id"])
