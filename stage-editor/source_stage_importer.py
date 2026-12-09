#!/usr/bin/env -S uv run python
"""Convert known source stage DATs into constrained editor components.

This is intentionally not an arbitrary-DAT authoring surface.  It inventories
real source DObjs, groups connected collision lines into gameplay pieces, and
binds nearby source meshes to those pieces.  Runtime callbacks, items, and
animations remain on the opaque source-stage fallback until they have an
equivalent controlled feature in the meta-stage runtime.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable, Mapping

from component_schema import COMPONENT_SCHEMA
from dat_parser import DatFile
from hyrule64_visuals import decode_source_stage_visual_inventory
from source_mesh_ownership import (
    source_mesh_selector_depth_envelope_error,
    source_mesh_selector_ownership_error,
)


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = Path(__file__).resolve().parent
EXTERNAL_STAGE_ROOT = STAGE_EDITOR / "external-stages"
EXTERNAL_STAGE_CATALOG = EXTERNAL_STAGE_ROOT / "catalog.json"
SOURCE_COMPONENT_MANIFEST_SCHEMA = "melee.stage_builder.source_component_manifest/v1"
SOURCE_STAGE_PROJECT_SCHEMA = "melee.stage_builder.source_stage_project/v1"
SOURCE_STAGE_LANDMARK_SCHEMA = "melee.stage_builder.source_stage_landmarks/v1"
SOURCE_STAGE_IMPORT_QUALITY_SCHEMA = "melee.stage_builder.source_import_quality/v1"
SOURCE_COMPONENT_CURATION_SCHEMA = "melee.stage_builder.source_component_curation/v1"
PORTABLE_PROOF_SCHEMA = "melee.stage_builder.cross_host_dolphin_proof/v1"
SOURCE_VISUAL_ENVIRONMENT_SCHEMA = "melee.stage_builder.source_visual_environment/v1"
SOURCE_LANDABLE_VISUAL_BIND_SCHEMA = (
    "melee.stage_builder.source_landable_visual_bind/v1"
)

_DIRECTION_NAMES = {1: "floor", 2: "ceiling", 4: "rwall", 8: "lwall"}
_DESC0_LANDMARK_SOURCE = "map_head_desc0_child_chain"
_COLLISION_EXTENT_FALLBACK_SOURCE = "collision_extent_estimate"


def _slug(value: object) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")
    return slug or "source_stage"


def _round(value: float) -> float:
    return round(float(value), 4)


def _catalog() -> dict[str, Any]:
    payload = json.loads(EXTERNAL_STAGE_CATALOG.read_bytes())
    if payload.get("schema") != "melee.external_stage_catalog/v1":
        raise ValueError(f"Unsupported external-stage catalog: {payload.get('schema')!r}")
    return payload


def _digest_file(path: Path, algorithm: str) -> str:
    digest = hashlib.new(algorithm)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_cataloged_dat(
    stage_id: str,
    stage_file: Mapping[str, Any],
    dat_path: Path,
) -> None:
    missing = [
        field
        for field in ("expected_size", "expected_sha1", "expected_md5")
        if stage_file.get(field) in (None, "")
    ]
    if missing:
        raise ValueError(
            f"External stage {stage_id!r} DAT is missing required catalog "
            f"fingerprints: {', '.join(missing)}"
        )
    expected_size = stage_file.get("expected_size")
    if dat_path.stat().st_size != int(expected_size):
        raise ValueError(
            f"External stage {stage_id!r} DAT size mismatch: "
            f"expected {int(expected_size)}, got {dat_path.stat().st_size}"
        )
    digest_fields = [("sha1", "expected_sha1"), ("md5", "expected_md5")]
    if stage_file.get("expected_sha256") not in (None, ""):
        digest_fields.append(("sha256", "expected_sha256"))
    for algorithm, field in digest_fields:
        expected = stage_file.get(field)
        actual = _digest_file(dat_path, algorithm)
        if actual.casefold() != str(expected).casefold():
            raise ValueError(
                f"External stage {stage_id!r} DAT {algorithm.upper()} mismatch: "
                f"expected {expected}, got {actual}"
            )


def source_stage_spec(
    stage_id: str,
    *,
    dat_path: str | Path | None = None,
) -> dict[str, Any]:
    catalog = _catalog()
    source_specs = catalog.get("sources", {})
    for raw_stage in catalog.get("stages", []):
        if raw_stage.get("id") != stage_id:
            continue
        stage = deepcopy(raw_stage)
        source = deepcopy(source_specs.get(stage.get("source"), {}))
        stage["source_metadata"] = source
        stage_file = next(
            (entry for entry in stage.get("files", []) if entry.get("role") == "stage"),
            None,
        )
        if not isinstance(stage_file, Mapping):
            raise ValueError(f"External stage {stage_id!r} has no stage DAT")
        catalog_dat_path = (
            EXTERNAL_STAGE_ROOT / str(stage_file["source_path"])
        ).resolve()
        resolved_dat_path = (
            Path(dat_path).expanduser().resolve()
            if dat_path is not None
            else catalog_dat_path
        )
        if not resolved_dat_path.is_file():
            raise ValueError(
                f"External stage DAT does not exist: {resolved_dat_path}"
            )
        _verify_cataloged_dat(stage_id, stage_file, resolved_dat_path)
        stage["stage_file"] = deepcopy(dict(stage_file))
        stage["dat_path"] = resolved_dat_path
        stage["catalog_dat_path"] = catalog_dat_path
        return stage
    raise ValueError(f"Unknown external stage: {stage_id!r}")


def source_stage_ids(
    *,
    include_hyrule: bool = False,
    include_authoring_only: bool = False,
) -> list[str]:
    ids = [
        str(stage["id"])
        for stage in _catalog().get("stages", [])
        if include_authoring_only or stage.get("authoring_only") is not True
    ]
    if not include_hyrule:
        ids = [stage_id for stage_id in ids if stage_id != "akaneia_hyrule_castle_64"]
    return ids


def _line_direction(coll: Any, line_id: int) -> str:
    ranges = (
        (coll.floor_start, coll.floor_count, "floor"),
        (coll.ceil_start, coll.ceil_count, "ceiling"),
        (coll.rwall_start, coll.rwall_count, "rwall"),
        (coll.lwall_start, coll.lwall_count, "lwall"),
    )
    for start, count, name in ranges:
        if start <= line_id < start + count:
            return name
    return _DIRECTION_NAMES.get(coll.lines[line_id].hi_flags & 0xF, "floor")


def _joint_for_line(coll: Any, line_id: int) -> int | None:
    for joint_index, joint in enumerate(coll.joints):
        ranges = (
            (joint.floor_start, joint.floor_count),
            (joint.ceil_start, joint.ceil_count),
            (joint.rwall_start, joint.rwall_count),
            (joint.lwall_start, joint.lwall_count),
            (joint.dyn_start, joint.dyn_count),
        )
        if any(start <= line_id < start + count for start, count in ranges if count > 0):
            return joint_index
    return None


def _connected_collision_groups(coll: Any) -> list[list[int]]:
    neighbors: dict[int, set[int]] = {line_id: set() for line_id in range(coll.line_count)}
    by_vertex: dict[int, list[int]] = {}
    for line_id, line in enumerate(coll.lines):
        by_vertex.setdefault(int(line.v0), []).append(line_id)
        by_vertex.setdefault(int(line.v1), []).append(line_id)
        for linked in (line.prev0, line.next0, line.prev1, line.next1):
            if 0 <= linked < coll.line_count:
                neighbors[line_id].add(int(linked))
    for line_ids in by_vertex.values():
        for line_id in line_ids:
            neighbors[line_id].update(other for other in line_ids if other != line_id)

    remaining = set(neighbors)
    groups: list[list[int]] = []
    while remaining:
        first = min(remaining)
        stack = [first]
        group: set[int] = set()
        while stack:
            current = stack.pop()
            if current in group:
                continue
            group.add(current)
            stack.extend(neighbors[current] - group)
        remaining -= group
        groups.append(sorted(group))
    return groups


def _playable_collision_groups(coll: Any) -> list[list[int]]:
    """Build one authoring component per connected playable floor span.

    A full stage hull is often one connected graph because floors meet walls
    and ceilings.  Treating that graph as one object makes decomposition
    technically correct but useless in an editor.  Floor-only connectivity is
    the useful boundary; adjacent wall/ceiling chains then follow their nearest
    floor so a ledge or tower still moves as a coherent gameplay piece.
    """

    floor_ids = {
        line_id
        for line_id in range(coll.line_count)
        if _line_direction(coll, line_id) == "floor"
    }
    by_vertex: dict[int, set[int]] = {}
    for line_id in floor_ids:
        line = coll.lines[line_id]
        by_vertex.setdefault(int(line.v0), set()).add(line_id)
        by_vertex.setdefault(int(line.v1), set()).add(line_id)

    floor_neighbors = {line_id: set() for line_id in floor_ids}
    for line_ids in by_vertex.values():
        for line_id in line_ids:
            floor_neighbors[line_id].update(line_ids - {line_id})

    remaining = set(floor_ids)
    groups: list[set[int]] = []
    while remaining:
        first = min(remaining)
        stack = [first]
        group: set[int] = set()
        while stack:
            current = stack.pop()
            if current in group:
                continue
            group.add(current)
            stack.extend(floor_neighbors[current] - group)
        remaining -= group
        groups.append(group)

    if not groups:
        return _connected_collision_groups(coll)

    group_vertices = [
        {
            int(vertex_id)
            for line_id in group
            for vertex_id in (coll.lines[line_id].v0, coll.lines[line_id].v1)
        }
        for group in groups
    ]
    other_ids = set(range(coll.line_count)) - floor_ids
    other_components: list[set[int]] = []
    other_by_vertex: dict[int, set[int]] = {}
    for line_id in other_ids:
        line = coll.lines[line_id]
        other_by_vertex.setdefault(int(line.v0), set()).add(line_id)
        other_by_vertex.setdefault(int(line.v1), set()).add(line_id)
    other_neighbors = {line_id: set() for line_id in other_ids}
    for line_ids in other_by_vertex.values():
        for line_id in line_ids:
            other_neighbors[line_id].update(line_ids - {line_id})
    remaining_other = set(other_ids)
    while remaining_other:
        first = min(remaining_other)
        stack = [first]
        component: set[int] = set()
        while stack:
            current = stack.pop()
            if current in component:
                continue
            component.add(current)
            stack.extend(other_neighbors[current] - component)
        remaining_other -= component
        other_components.append(component)

    def component_points(component: set[int]) -> list[tuple[float, float]]:
        return [
            coll.vertices[vertex_id]
            for vertex_id in {
                int(vertex_id)
                for line_id in component
                for vertex_id in (coll.lines[line_id].v0, coll.lines[line_id].v1)
            }
        ]

    for component in other_components:
        component_vertices = {
            int(vertex_id)
            for line_id in component
            for vertex_id in (coll.lines[line_id].v0, coll.lines[line_id].v1)
        }
        touching = [
            index for index, vertices in enumerate(group_vertices) if vertices & component_vertices
        ]
        if touching:
            target = min(touching)
        else:
            points = component_points(component)
            target = min(
                range(len(groups)),
                key=lambda index: min(
                    math.hypot(point[0] - coll.vertices[vertex][0], point[1] - coll.vertices[vertex][1])
                    for point in points
                    for vertex in group_vertices[index]
                ),
            )
        groups[target].update(component)
        group_vertices[target].update(component_vertices)

    return [sorted(group) for group in groups]


def _collision_group(coll: Any, line_ids: Iterable[int]) -> dict[str, Any]:
    line_ids = sorted(set(int(line_id) for line_id in line_ids))
    vertex_ids = sorted(
        {
            int(vertex_id)
            for line_id in line_ids
            for vertex_id in (coll.lines[line_id].v0, coll.lines[line_id].v1)
        }
    )
    points = [coll.vertices[vertex_id] for vertex_id in vertex_ids]
    left = min(point[0] for point in points)
    right = max(point[0] for point in points)
    bottom = min(point[1] for point in points)
    top = max(point[1] for point in points)
    origin_x = (left + right) / 2.0
    origin_y = (bottom + top) / 2.0
    segments: list[dict[str, Any]] = []
    joints: set[int] = set()
    for line_id in line_ids:
        line = coll.lines[line_id]
        p0 = coll.vertices[line.v0]
        p1 = coll.vertices[line.v1]
        joint = _joint_for_line(coll, line_id)
        if joint is not None:
            joints.add(joint)
        segments.append(
            {
                "sourceLineId": line_id,
                "sourceJointId": joint,
                "from": [_round(p0[0] - origin_x), _round(p0[1] - origin_y)],
                "to": [_round(p1[0] - origin_x), _round(p1[1] - origin_y)],
                "direction": _line_direction(coll, line_id),
                "hiFlags": int(line.hi_flags),
                "loFlags": int(line.lo_flags),
                "propertyFlags": (int(line.lo_flags) >> 8) & 0xFF,
                "sourceMaterial": int(line.lo_flags) & 0xFF,
                "inheritMaterial": True,
                "prev0": int(line.prev0),
                "next0": int(line.next0),
                "prev1": int(line.prev1),
                "next1": int(line.next1),
            }
        )
    return {
        "line_ids": line_ids,
        "vertex_ids": vertex_ids,
        "joint_ids": sorted(joints),
        "bounds": {
            "left": _round(left),
            "right": _round(right),
            "bottom": _round(bottom),
            "top": _round(top),
        },
        "origin": {"x": _round(origin_x), "y": _round(origin_y)},
        "width": _round(max(0.5, right - left)),
        "height": _round(max(0.5, top - bottom)),
        "segments": segments,
    }


def _axis_distance(value: float, low: float, high: float) -> float:
    if value < low:
        return low - value
    if value > high:
        return value - high
    return 0.0


def _points_bounds(points: Iterable[tuple[float, float]]) -> dict[str, float]:
    points = list(points)
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return {
        "left": _round(min(xs)),
        "right": _round(max(xs)),
        "bottom": _round(min(ys)),
        "top": _round(max(ys)),
    }


def _point_segment_distance(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length_squared = dx * dx + dy * dy
    if length_squared <= 1e-12:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    amount = max(
        0.0,
        min(
            1.0,
            ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy)
            / length_squared,
        ),
    )
    nearest = (start[0] + amount * dx, start[1] + amount * dy)
    return math.hypot(point[0] - nearest[0], point[1] - nearest[1])


def _triangle_plane_slice(
    points: list[tuple[float, float, float]],
    *,
    plane_z: float,
    tolerance: float = 1e-5,
) -> list[tuple[float, float]]:
    """Return the XY intersection of a triangle with a constant-Z plane."""

    if len(points) != 3:
        return []
    intersections: list[tuple[float, float]] = []

    def add(point: tuple[float, float]) -> None:
        if not any(math.dist(point, existing) <= tolerance for existing in intersections):
            intersections.append(point)

    for start, end in zip(points, (*points[1:], points[0]), strict=True):
        start_delta = start[2] - plane_z
        end_delta = end[2] - plane_z
        start_on_plane = abs(start_delta) <= tolerance
        end_on_plane = abs(end_delta) <= tolerance
        if start_on_plane:
            add((start[0], start[1]))
        if end_on_plane:
            add((end[0], end[1]))
        if start_on_plane or end_on_plane or start_delta * end_delta >= 0.0:
            continue
        amount = (plane_z - start[2]) / (end[2] - start[2])
        add(
            (
                start[0] + amount * (end[0] - start[0]),
                start[1] + amount * (end[1] - start[1]),
            )
        )
    return intersections


def _segment_from_points(
    points: list[tuple[float, float]],
    reference_start: tuple[float, float],
    reference_end: tuple[float, float],
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    if len(points) < 2:
        return None
    dx = reference_end[0] - reference_start[0]
    dy = reference_end[1] - reference_start[1]
    length = math.hypot(dx, dy)
    if length <= 1e-12:
        return None
    axis_x = dx / length
    axis_y = dy / length
    ordered = sorted(
        points,
        key=lambda point: (
            (point[0] - reference_start[0]) * axis_x
            + (point[1] - reference_start[1]) * axis_y
        ),
    )
    return ordered[0], ordered[-1]


def _segment_alignment_error(
    first: tuple[tuple[float, float], tuple[float, float]],
    second: tuple[tuple[float, float], tuple[float, float]],
) -> float:
    return max(
        *(_point_segment_distance(point, *second) for point in first),
        *(_point_segment_distance(point, *first) for point in second),
    )


def _source_collision_edges(
    collision: Mapping[str, Any],
    source_transform: Mapping[str, float],
) -> list[dict[str, Any]]:
    angle = math.radians(float(source_transform["rotation"]))
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    origin_x = float(source_transform["x"])
    origin_y = float(source_transform["y"])

    def transform(raw_point: object) -> tuple[float, float]:
        if not isinstance(raw_point, (list, tuple)) or len(raw_point) < 2:
            raise ValueError("source collision segment has an invalid point")
        local_x = float(raw_point[0])
        local_y = float(raw_point[1])
        return (
            origin_x + local_x * cos_a - local_y * sin_a,
            origin_y + local_x * sin_a + local_y * cos_a,
        )

    edges = []
    for segment in collision.get("segments", []):
        if not isinstance(segment, Mapping) or segment.get("direction") != "floor":
            continue
        edges.append(
            {
                "sourceLineId": int(segment["sourceLineId"]),
                "from": transform(segment["from"]),
                "to": transform(segment["to"]),
            }
        )
    return edges


def _source_landable_visual_bind(
    *,
    collision: Mapping[str, Any],
    visual_groups: list[Mapping[str, Any]],
    source_transform: Mapping[str, float],
) -> dict[str, Any] | None:
    """Bind the source mesh's gameplay-plane slice to explicit collision."""

    edges = _source_collision_edges(collision, source_transform)
    if not edges:
        return None

    source_contact_z = 0.0
    tolerance = max(0.5, float(source_transform["width"]) * 0.0025)
    candidates: list[dict[str, Any]] = []
    for group in visual_groups:
        points_by_line: dict[int, list[tuple[float, float]]] = {}
        triangle_counts: dict[int, int] = {}
        for triangle in group.get("indexed_triangles", []):
            if not isinstance(triangle, Mapping):
                continue
            raw_points = triangle.get("points3d")
            if not isinstance(raw_points, list) or len(raw_points) != 3:
                continue
            try:
                parsed_points = [
                    (float(point[0]), float(point[1]), float(point[2]))
                    for point in raw_points
                    if isinstance(point, (list, tuple)) and len(point) >= 3
                ]
            except (TypeError, ValueError):
                continue
            if len(parsed_points) != 3:
                continue
            slice_points = _triangle_plane_slice(
                parsed_points,
                plane_z=source_contact_z,
            )
            if len(slice_points) < 2:
                continue
            for edge in edges:
                if max(
                    _point_segment_distance(point, edge["from"], edge["to"])
                    for point in slice_points
                ) > tolerance:
                    continue
                line_id = int(edge["sourceLineId"])
                points_by_line.setdefault(line_id, []).extend(slice_points)
                triangle_counts[line_id] = triangle_counts.get(line_id, 0) + 1
                break
        if not points_by_line:
            continue
        matched_lines: list[int] = []
        maximum_error = 0.0
        for edge in edges:
            line_id = int(edge["sourceLineId"])
            mesh_segment = _segment_from_points(
                points_by_line.get(line_id, []),
                edge["from"],
                edge["to"],
            )
            if mesh_segment is None:
                continue
            error = _segment_alignment_error(
                mesh_segment,
                (edge["from"], edge["to"]),
            )
            if error > tolerance:
                continue
            matched_lines.append(line_id)
            maximum_error = max(maximum_error, error)
        if not matched_lines:
            continue
        candidates.append(
            {
                "descriptor": int(group["descriptor_index"]),
                "dobjIndex": int(group["dobj_index"]),
                "pobjOffset": str(group["pobj_offset"]),
                "sourceLineIds": matched_lines,
                "matchedTriangleCount": sum(
                    triangle_counts[line_id] for line_id in matched_lines
                ),
                "maximumXYError": maximum_error,
            }
        )

    if not candidates:
        return None
    return {
        "schema": SOURCE_LANDABLE_VISUAL_BIND_SCHEMA,
        "space": "source_world",
        "policy": "collision_plane_mesh_slice",
        "sourceContactZ": _round(source_contact_z),
        "targetContactZ": 0.0,
        "maximumXYError": _round(
            max(candidate["maximumXYError"] for candidate in candidates)
        ),
        "sourceLineIds": sorted(
            {
                line_id
                for candidate in candidates
                for line_id in candidate["sourceLineIds"]
            }
        ),
        "meshSelectors": [
            {
                key: candidate[key]
                for key in (
                    "descriptor",
                    "dobjIndex",
                    "pobjOffset",
                    "matchedTriangleCount",
                )
            }
            for candidate in candidates
        ],
    }


def _visual_group_score(visual: Mapping[str, Any], collision: Mapping[str, Any]) -> float:
    visual_bounds = visual.get("bounds")
    bounds = collision["bounds"]
    if not isinstance(visual_bounds, Mapping) or not visual_bounds:
        return math.inf
    center_x = (float(visual_bounds["left"]) + float(visual_bounds["right"])) / 2.0
    center_y = (float(visual_bounds["bottom"]) + float(visual_bounds["top"])) / 2.0
    dx = _axis_distance(center_x, float(bounds["left"]), float(bounds["right"]))
    dy = _axis_distance(center_y, float(bounds["bottom"]), float(bounds["top"]))
    z_distance = min(
        abs(float(visual_bounds.get("near_z", 0.0))),
        abs(float(visual_bounds.get("far_z", 0.0))),
    )
    return math.hypot(dx, dy) + min(z_distance, 1000.0) * 0.02


def _bounds_score(bounds: Mapping[str, Any], collision: Mapping[str, Any]) -> float:
    collision_bounds = collision["bounds"]
    center_x = (float(bounds["left"]) + float(bounds["right"])) / 2.0
    center_y = (float(bounds["bottom"]) + float(bounds["top"])) / 2.0
    dx = _axis_distance(
        center_x,
        float(collision_bounds["left"]),
        float(collision_bounds["right"]),
    )
    dy = _axis_distance(
        center_y,
        float(collision_bounds["bottom"]),
        float(collision_bounds["top"]),
    )
    return math.hypot(dx, dy)


def _ownership_threshold(bounds: Mapping[str, Any], collision: Mapping[str, Any]) -> float:
    span = max(
        float(bounds["right"]) - float(bounds["left"]),
        float(bounds["top"]) - float(bounds["bottom"]),
    )
    collision_span = max(float(collision["width"]), float(collision["height"]))
    return max(18.0, min(80.0, span * 0.3 + collision_span * 0.25))


def _indexed_triangle_points(triangle: Mapping[str, Any]) -> list[tuple[float, float]]:
    points = triangle.get("points")
    if not isinstance(points, list) or len(points) < 3:
        return []
    result: list[tuple[float, float]] = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            return []
        try:
            result.append((float(point[0]), float(point[1])))
        except (TypeError, ValueError):
            return []
    return result


def _indexed_triangle_position_indices(triangle: Mapping[str, Any]) -> list[int]:
    raw_indices = triangle.get("position_indices")
    if not isinstance(raw_indices, list):
        raw_indices = triangle.get("positionIndices")
    if not isinstance(raw_indices, list):
        return []
    indices: list[int] = []
    for index in raw_indices:
        if isinstance(index, bool):
            continue
        try:
            indices.append(int(index))
        except (TypeError, ValueError):
            continue
    return indices


def _owned_triangle_position_indices(triangle: Mapping[str, Any]) -> list[int]:
    indices = _indexed_triangle_position_indices(triangle)
    return indices if len(indices) >= 3 else []


def _source_mesh_ownership_partitions(
    visual: Mapping[str, Any],
    collision_groups: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Split a source PObj into per-component ownership slices when possible.

    `positionIndices` stays the complete decoded source index set.  Partitioned
    refs add `ownedPositionIndices` and ownership counts so downstream readers
    can tell which slice belongs to a gameplay component.
    """

    indexed_triangles = visual.get("indexed_triangles")
    if not isinstance(indexed_triangles, list) or not indexed_triangles:
        return []

    by_target: dict[int, list[list[int]]] = {}
    unassigned: list[list[int]] = []
    for triangle in indexed_triangles:
        if not isinstance(triangle, Mapping):
            continue
        points = _indexed_triangle_points(triangle)
        if len(points) < 3:
            continue
        bounds = _points_bounds(points)
        scores = [
            (_bounds_score(bounds, collision), index)
            for index, collision in enumerate(collision_groups)
        ]
        if not scores:
            continue
        score, target = min(scores)
        indices = _owned_triangle_position_indices(triangle)
        if not indices:
            continue
        if score > _ownership_threshold(bounds, collision_groups[target]):
            unassigned.append(indices)
            continue
        by_target.setdefault(target, []).append(indices)

    assigned_count = sum(len(triangles) for triangles in by_target.values())
    if not by_target or (len(by_target) == 1 and not unassigned):
        return []

    partitions: list[dict[str, Any]] = []
    full_indices = _source_position_indices(visual)
    for target in sorted(by_target):
        triangle_indices = by_target[target]
        owned_indices = sorted(
            {
                int(index)
                for triangle in triangle_indices
                for index in triangle
            }
        )
        partition = deepcopy(dict(visual))
        partition["owned_position_indices"] = owned_indices
        partition["owned_position_triangles"] = deepcopy(triangle_indices)
        partition["ownership"] = {
            "mode": "indexed_triangle_nearest_collision_group",
            "targetCollisionGroup": int(target),
            "ownedTriangleCount": len(triangle_indices),
            "ownedPositionIndexCount": len(owned_indices),
            "sourcePositionIndexCount": len(full_indices),
        }
        partitions.append({"target": target, "visual": partition})
    if unassigned:
        owned_indices = sorted(
            {
                int(index)
                for triangle in unassigned
                for index in triangle
            }
        )
        partition = deepcopy(dict(visual))
        partition["owned_position_indices"] = owned_indices
        partition["owned_position_triangles"] = deepcopy(unassigned)
        partition["ownership"] = {
            "mode": "indexed_triangle_unassigned_scenery",
            "targetCollisionGroup": None,
            "ownedTriangleCount": len(unassigned),
            "ownedPositionIndexCount": len(owned_indices),
            "sourcePositionIndexCount": len(full_indices),
            "assignedTriangleCount": assigned_count,
        }
        partitions.append({"target": None, "visual": partition})
    return partitions


def _source_position_indices(group: Mapping[str, Any]) -> list[int]:
    raw_indices = group.get("position_indices")
    if not isinstance(raw_indices, list):
        raw_indices = group.get("positionIndices")
    if not isinstance(raw_indices, list):
        return []
    indices: list[int] = []
    for index in raw_indices:
        if isinstance(index, bool):
            continue
        try:
            indices.append(int(index))
        except (TypeError, ValueError):
            continue
    return indices


def _source_selection_bounds(group: Mapping[str, Any]) -> dict[str, float] | None:
    """Return bounds for the exact triangles emitted by a source selector."""

    indexed_triangles = group.get("indexed_triangles")
    if not isinstance(indexed_triangles, list):
        indexed_triangles = []
    owned_triangles = group.get("owned_position_triangles")
    owned_keys = (
        {
            tuple(int(index) for index in triangle)
            for triangle in owned_triangles
            if isinstance(triangle, list) and len(triangle) >= 3
        }
        if isinstance(owned_triangles, list)
        else None
    )
    points: list[tuple[float, float]] = []
    for triangle in indexed_triangles:
        if not isinstance(triangle, Mapping):
            continue
        position_key = tuple(_indexed_triangle_position_indices(triangle))
        if owned_keys is not None and position_key not in owned_keys:
            continue
        points.extend(_indexed_triangle_points(triangle))
    if points:
        return _points_bounds(points)

    bounds = group.get("bounds")
    if not isinstance(bounds, Mapping):
        return None
    try:
        return {
            key: _round(float(bounds[key]))
            for key in ("left", "right", "bottom", "top")
        }
    except (KeyError, TypeError, ValueError):
        return None


def _source_dobj_reference(group: Mapping[str, Any]) -> dict[str, Any]:
    reference = {
        "descriptor": int(group["descriptor_index"]),
        "jobjOffset": str(group["jobj_offset"]),
        "dobjIndex": int(group["dobj_index"]),
        "dobjOffset": str(group["dobj_offset"]),
        "pobjIndex": int(group.get("pobj_index", 0)),
        "pobjOffset": str(group["pobj_offset"]),
        "vdlOffset": str(group["vdl_offset"]),
        "displayListOffset": str(group["display_list_offset"]),
        "displayListBlocks": int(group["display_list_blocks"]),
        "pobjFlags": int(group.get("pobj_flags", 0)),
        "sourceTransform": deepcopy(group.get("source_transform", {})),
        "positionBuffer": deepcopy(group.get("position_buffer")),
        "positionIndices": deepcopy(group.get("position_indices", [])),
        "bufferUsage": deepcopy(group.get("buffer_usage", [])),
        "bounds": deepcopy(group.get("bounds", {})),
        "texture": deepcopy(group.get("texture")),
    }
    selection_bounds = _source_selection_bounds(group)
    if selection_bounds is not None:
        reference["selectionBounds"] = selection_bounds
    owned_indices = group.get("owned_position_indices")
    if isinstance(owned_indices, list):
        reference["ownedPositionIndices"] = [int(index) for index in owned_indices]
    owned_triangles = group.get("owned_position_triangles")
    if isinstance(owned_triangles, list):
        reference["ownedPositionTriangles"] = deepcopy(owned_triangles)
    ownership = group.get("ownership")
    if isinstance(ownership, Mapping):
        reference["ownership"] = deepcopy(dict(ownership))
    return reference


def _source_selector_key(selector: Mapping[str, Any]) -> tuple[int, int, int, int]:
    def offset(field: str, fallback: str) -> int:
        raw_value = selector.get(field)
        if raw_value is None:
            raw_value = selector.get(fallback)
        if isinstance(raw_value, bool):
            raise ValueError(f"source selector {field} must be an offset")
        try:
            return int(str(raw_value), 0)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"source selector {field} must be an offset") from exc

    try:
        descriptor = int(selector.get("descriptor", selector.get("descriptor_index")))
        dobj_index = int(selector.get("dobjIndex", selector.get("dobj_index")))
    except (TypeError, ValueError) as exc:
        raise ValueError("source selector must declare descriptor and dobjIndex") from exc
    return (
        descriptor,
        dobj_index,
        offset("pobjOffset", "pobj_offset"),
        offset("vdlOffset", "vdl_offset"),
    )


def _curated_owned_visual(
    visual: Mapping[str, Any],
    *,
    curation_key: str,
    collision_group_index: int,
) -> dict[str, Any]:
    curated = deepcopy(dict(visual))
    triangles = [
        _owned_triangle_position_indices(triangle)
        for triangle in curated.get("indexed_triangles", [])
        if isinstance(triangle, Mapping)
    ]
    triangles = [triangle for triangle in triangles if triangle]
    if not triangles:
        raise ValueError(
            f"Curated component {curation_key!r} selected a source mesh with no triangles"
        )
    owned_indices = sorted(
        {
            int(position_index)
            for triangle in triangles
            for position_index in triangle
        }
    )
    curated["owned_position_indices"] = owned_indices
    curated["owned_position_triangles"] = triangles
    curated["ownership"] = {
        "mode": "curated_exact_source_selector",
        "curationKey": curation_key,
        "targetCollisionGroup": collision_group_index,
        "ownedTriangleCount": len(triangles),
        "ownedPositionIndexCount": len(owned_indices),
        "sourcePositionIndexCount": len(_source_position_indices(curated)),
    }
    return curated


def _curation_offset(raw_value: object, *, field: str) -> int:
    if isinstance(raw_value, bool):
        raise ValueError(f"{field} must be a source DAT offset")
    try:
        return int(str(raw_value), 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a source DAT offset") from exc


def _curated_transform(
    raw_curation: Mapping[str, Any],
    *,
    field: str,
    curation_key: str,
) -> dict[str, float]:
    raw_transform = raw_curation.get(field)
    if not isinstance(raw_transform, Mapping):
        raise ValueError(f"Curated component {curation_key!r} has no {field}")
    try:
        transform = {
            key: _round(float(raw_transform[key]))
            for key in ("x", "y", "width", "height", "rotation")
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"Curated component {curation_key!r} has an invalid {field}"
        ) from exc
    if transform["width"] <= 0 or transform["height"] <= 0:
        raise ValueError(
            f"Curated component {curation_key!r} {field} must have positive size"
        )
    return transform


def _decode_curated_trax_keyframes(
    dat: DatFile,
    *,
    curation_key: str,
    fobj_offset: int,
) -> tuple[dict[str, Any], list[dict[str, float]]]:
    next_fobj = dat.u32(fobj_offset)
    length = dat.u32(fobj_offset + 0x04)
    start_frame = dat.f32(fobj_offset + 0x08)
    channel_type = dat.u8(fobj_offset + 0x0C)
    value_fraction = dat.u8(fobj_offset + 0x0D)
    slope_fraction = dat.u8(fobj_offset + 0x0E)
    data_offset = dat.u32(fobj_offset + 0x10)
    if next_fobj or channel_type != 5:
        raise ValueError(
            f"Curated component {curation_key!r} source motion must be one "
            "HSD_A_J_TRAX FObj"
        )
    if value_fraction & 0xE0 != 0x60:
        raise ValueError(
            f"Curated component {curation_key!r} source TRAX values must use S8 packing"
        )

    start = dat.data_block_start + data_offset
    packed = dat.raw[start : start + length]
    if len(packed) != length or not packed:
        raise ValueError(
            f"Curated component {curation_key!r} source TRAX data is truncated"
        )

    position = 0
    header = packed[position]
    position += 1
    operation = header & 0x0F
    value_count = ((header >> 4) & 0x07) + 1
    if header & 0x80:
        shift = 3
        while True:
            if position >= len(packed):
                raise ValueError(
                    f"Curated component {curation_key!r} has truncated FObj pack info"
                )
            extension = packed[position]
            position += 1
            value_count += (extension & 0x7F) << shift
            shift += 7
            if not extension & 0x80:
                break
    if operation != 3:
        raise ValueError(
            f"Curated component {curation_key!r} source TRAX must use SPL0 keys"
        )

    denominator = 1 << (value_fraction & 0x1F)
    frame = float(start_frame)
    keyframes: list[dict[str, float]] = []
    for _ in range(value_count):
        if position >= len(packed):
            raise ValueError(
                f"Curated component {curation_key!r} has truncated TRAX values"
            )
        raw_value = packed[position]
        position += 1
        signed_value = raw_value - 0x100 if raw_value & 0x80 else raw_value
        value = signed_value / denominator

        wait = 0
        shift = 0
        while True:
            if position >= len(packed):
                raise ValueError(
                    f"Curated component {curation_key!r} has truncated TRAX timing"
                )
            timing = packed[position]
            position += 1
            wait |= (timing & 0x7F) << shift
            shift += 7
            if not timing & 0x80:
                break
        keyframes.append({"frame": _round(frame), "x": _round(value)})
        frame += wait
    if position != len(packed):
        raise ValueError(
            f"Curated component {curation_key!r} source TRAX has trailing data"
        )

    return (
        {
            "fobjOffset": f"0x{fobj_offset:05X}",
            "fobjDataOffset": f"0x{data_offset:05X}",
            "packedDataLength": length,
            "startFrame": _round(start_frame),
            "channel": "HSD_A_J_TRAX",
            "channelType": channel_type,
            "interpolation": "HSD_A_OP_SPL0",
            "valueFraction": f"0x{value_fraction:02X}",
            "slopeFraction": f"0x{slope_fraction:02X}",
        },
        keyframes,
    )


def _curated_source_motion(
    dat: DatFile,
    raw_curation: Mapping[str, Any],
    *,
    curation_key: str,
    selector_keys: list[tuple[int, int, int, int]],
    source_transform: Mapping[str, float],
    transform: Mapping[str, float],
    motion: Mapping[str, Any],
) -> dict[str, Any]:
    raw_source_motion = raw_curation.get("sourceMotion")
    if not isinstance(raw_source_motion, Mapping):
        raise ValueError(f"Curated component {curation_key!r} has no sourceMotion")
    try:
        descriptor_index = int(raw_source_motion["descriptor"])
        animation_index = int(raw_source_motion["animationIndex"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"Curated component {curation_key!r} has invalid source motion indices"
        ) from exc
    if animation_index < 0:
        raise ValueError(
            f"Curated component {curation_key!r} has invalid source motion indices"
        )
    if {selector[0] for selector in selector_keys} != {descriptor_index}:
        raise ValueError(
            f"Curated component {curation_key!r} source motion descriptor does not "
            "own all selected visuals"
        )
    if (
        raw_source_motion.get("channel") != "HSD_A_J_TRAX"
        or raw_source_motion.get("valueSemantics")
        != "absolute_local_translation"
        or raw_source_motion.get("authoringApproximation")
        != "linear_ping_pong_preserve_endpoints_and_loop_period"
    ):
        raise ValueError(
            f"Curated component {curation_key!r} has unsupported source motion semantics"
        )

    map_head = dat.get_map_head()
    if map_head is None or not 0 <= descriptor_index < len(map_head.model_descs):
        raise ValueError(
            f"Curated component {curation_key!r} source motion descriptor is missing"
        )
    descriptor = map_head.model_descs[descriptor_index]
    animated_jobj_offset = _curation_offset(
        raw_source_motion.get("animatedJobjOffset"),
        field="sourceMotion.animatedJobjOffset",
    )
    if descriptor.joint_ptr != animated_jobj_offset:
        raise ValueError(
            f"Curated component {curation_key!r} animated JObj selector drifted"
        )
    bind_x = _round(dat.f32(animated_jobj_offset + 0x2C))
    bind_y = _round(dat.f32(animated_jobj_offset + 0x30))
    if (
        not math.isclose(bind_x, source_transform["x"], abs_tol=0.0001)
        or not math.isclose(bind_y, source_transform["y"], abs_tol=0.0001)
    ):
        raise ValueError(
            f"Curated component {curation_key!r} sourceTransform does not match "
            "the animated JObj bind pose"
        )

    animation_array = int(descriptor.anim_joint_ptr)
    if not animation_array:
        raise ValueError(
            f"Curated component {curation_key!r} descriptor has no source animation"
        )
    anim_joint_offset = dat.u32(animation_array + animation_index * 4)
    expected_anim_joint = _curation_offset(
        raw_source_motion.get("animJointOffset"),
        field="sourceMotion.animJointOffset",
    )
    if anim_joint_offset != expected_anim_joint:
        raise ValueError(
            f"Curated component {curation_key!r} AnimJoint selector drifted"
        )
    aobj_offset = dat.u32(anim_joint_offset + 0x08)
    expected_aobj = _curation_offset(
        raw_source_motion.get("aobjOffset"),
        field="sourceMotion.aobjOffset",
    )
    if aobj_offset != expected_aobj:
        raise ValueError(f"Curated component {curation_key!r} AObj selector drifted")

    aobj_flags = dat.u32(aobj_offset)
    end_frame = dat.f32(aobj_offset + 0x04)
    fobj_offset = dat.u32(aobj_offset + 0x08)
    expected_fobj = _curation_offset(
        raw_source_motion.get("fobjOffset"),
        field="sourceMotion.fobjOffset",
    )
    if fobj_offset != expected_fobj:
        raise ValueError(
            f"Curated component {curation_key!r} FObj selector drifted"
        )
    if not aobj_flags & (1 << 29):
        raise ValueError(
            f"Curated component {curation_key!r} source motion is not the expected "
            "looping FObj"
        )
    fobj, keyframes = _decode_curated_trax_keyframes(
        dat,
        curation_key=curation_key,
        fobj_offset=fobj_offset,
    )
    expected_data = _curation_offset(
        raw_source_motion.get("fobjDataOffset"),
        field="sourceMotion.fobjDataOffset",
    )
    if int(fobj["fobjDataOffset"], 0) != expected_data:
        raise ValueError(
            f"Curated component {curation_key!r} FObj data selector drifted"
        )

    distinct_values: list[float] = []
    for keyframe in keyframes:
        value = float(keyframe["x"])
        if not distinct_values or not math.isclose(
            value, distinct_values[-1], abs_tol=0.0001
        ):
            distinct_values.append(value)
    if (
        len(distinct_values) != 3
        or not math.isclose(distinct_values[0], distinct_values[2], abs_tol=0.0001)
        or not math.isclose(end_frame, keyframes[-1]["frame"], abs_tol=0.0001)
    ):
        raise ValueError(
            f"Curated component {curation_key!r} source TRAX is not a two-endpoint loop"
        )
    start_x, end_x = distinct_values[:2]
    if (
        not math.isclose(transform["x"], start_x, abs_tol=0.0001)
        or not math.isclose(transform["x"] + motion["dx"], end_x, abs_tol=0.0001)
        or not math.isclose(motion["dy"], 0.0, abs_tol=0.0001)
        or motion["period"] != int(end_frame)
        or motion["phase"] != 0
    ):
        raise ValueError(
            f"Curated component {curation_key!r} authoring motion must preserve "
            "the source TRAX endpoints and loop period"
        )

    holds = [
        _round(next_key["frame"] - key["frame"])
        for key, next_key in zip(keyframes, keyframes[1:])
        if math.isclose(key["x"], next_key["x"], abs_tol=0.0001)
    ]
    travel = [
        _round(next_key["frame"] - key["frame"])
        for key, next_key in zip(keyframes, keyframes[1:])
        if not math.isclose(key["x"], next_key["x"], abs_tol=0.0001)
    ]
    return {
        "descriptor": descriptor_index,
        "animationIndex": animation_index,
        "animatedJobjOffset": f"0x{animated_jobj_offset:05X}",
        "animJointOffset": f"0x{anim_joint_offset:05X}",
        "aobjOffset": f"0x{aobj_offset:05X}",
        "aobjFlags": f"0x{aobj_flags:08X}",
        "loop": True,
        "endFrame": _round(end_frame),
        "valueSemantics": "absolute_local_translation",
        "bindPose": {"x": bind_x, "y": bind_y},
        **fobj,
        "keyframes": keyframes,
        "endpointHoldFrames": holds,
        "sourceTravelFramesPerLeg": travel,
        "authoringApproximation": {
            "type": "linear_ping_pong",
            "startX": _round(start_x),
            "endX": _round(end_x),
            "period": int(motion["period"]),
            "authoredTravelFramesPerLeg": _round(motion["period"] / 2),
            "preserves": [
                "absolute source TRAX endpoints",
                "source loop period",
            ],
            "omits": [
                f"{int(holds[0])}-frame hold at each endpoint"
                if holds and len(set(holds)) == 1
                else "source endpoint holds"
            ],
        },
    }


def _curated_component_bindings(
    stage: Mapping[str, Any],
    collision_groups: list[Mapping[str, Any]],
    inventory: Mapping[str, Any],
    dat: DatFile,
) -> dict[int, dict[str, Any]]:
    authoring = stage.get("authoring")
    if not isinstance(authoring, Mapping):
        return {}
    raw_curations = authoring.get("curated_components", [])
    if not isinstance(raw_curations, list):
        raise ValueError(
            f"Source stage {stage['id']!r} authoring.curated_components must be a list"
        )

    visual_by_selector: dict[tuple[int, int, int, int], Mapping[str, Any]] = {}
    for visual in inventory.get("visual_groups", []):
        if not isinstance(visual, Mapping):
            continue
        key = _source_selector_key(visual)
        if key in visual_by_selector:
            raise ValueError(
                f"Source stage {stage['id']!r} repeats source visual selector {key}"
            )
        visual_by_selector[key] = visual

    bindings: dict[int, dict[str, Any]] = {}
    claimed_visuals: set[tuple[int, int, int, int]] = set()
    curation_keys: set[str] = set()
    for raw_curation in raw_curations:
        if not isinstance(raw_curation, Mapping):
            raise ValueError(
                f"Source stage {stage['id']!r} has a non-object component curation"
            )
        if raw_curation.get("schema") != SOURCE_COMPONENT_CURATION_SCHEMA:
            raise ValueError(
                f"Source stage {stage['id']!r} has an unsupported component curation schema"
            )
        curation_key = str(raw_curation.get("key") or "").strip()
        name = str(raw_curation.get("name") or "").strip()
        if not curation_key or curation_key in curation_keys or not name:
            raise ValueError(
                f"Source stage {stage['id']!r} has an invalid or duplicate component curation"
            )
        curation_keys.add(curation_key)

        raw_collision = raw_curation.get("collision")
        if not isinstance(raw_collision, Mapping):
            raise ValueError(f"Curated component {curation_key!r} has no collision selector")
        try:
            source_lines = sorted(
                {int(line_id) for line_id in raw_collision["sourceLineIds"]}
            )
            source_joints = sorted(
                {int(joint_id) for joint_id in raw_collision["sourceJointIds"]}
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                f"Curated component {curation_key!r} has invalid collision selectors"
            ) from exc
        if not source_lines:
            raise ValueError(f"Curated component {curation_key!r} selects no collision lines")
        matching_groups = [
            index
            for index, collision in enumerate(collision_groups)
            if list(collision["line_ids"]) == source_lines
        ]
        if len(matching_groups) != 1:
            raise ValueError(
                f"Curated component {curation_key!r} must select exactly one detected "
                f"collision group; got lines {source_lines}"
            )
        collision_group_index = matching_groups[0]
        if collision_group_index in bindings:
            raise ValueError(
                f"Curated component {curation_key!r} reuses collision group "
                f"{collision_group_index}"
            )
        if list(collision_groups[collision_group_index]["joint_ids"]) != source_joints:
            raise ValueError(
                f"Curated component {curation_key!r} expected collision joints "
                f"{source_joints}, got {collision_groups[collision_group_index]['joint_ids']}"
            )
        collision_mode = str(raw_collision.get("mode") or "")
        collision_segments = collision_groups[collision_group_index]["segments"]
        if collision_mode == "horizontal_platform":
            if (
                len(collision_segments) != 1
                or collision_segments[0]["direction"] != "floor"
                or abs(
                    float(collision_segments[0]["from"][1])
                    - float(collision_segments[0]["to"][1])
                )
                > 0.0001
            ):
                raise ValueError(
                    f"Curated component {curation_key!r} must select one horizontal floor line"
                )
        elif collision_mode != "explicit_segments":
            raise ValueError(
                f"Curated component {curation_key!r} has unsupported collision mode "
                f"{collision_mode!r}"
            )

        raw_visual = raw_curation.get("visual")
        raw_selectors = (
            raw_visual.get("sourceSelectors")
            if isinstance(raw_visual, Mapping)
            else None
        )
        if not isinstance(raw_selectors, list) or not raw_selectors:
            raise ValueError(f"Curated component {curation_key!r} selects no source visuals")
        curated_visuals: list[dict[str, Any]] = []
        selector_keys: list[tuple[int, int, int, int]] = []
        for raw_selector in raw_selectors:
            if not isinstance(raw_selector, Mapping):
                raise ValueError(
                    f"Curated component {curation_key!r} has a non-object source selector"
                )
            selector_key = _source_selector_key(raw_selector)
            if selector_key in claimed_visuals or selector_key in selector_keys:
                raise ValueError(
                    f"Curated component {curation_key!r} repeats source selector "
                    f"{selector_key}"
                )
            try:
                visual = visual_by_selector[selector_key]
            except KeyError as exc:
                raise ValueError(
                    f"Curated component {curation_key!r} source selector "
                    f"{selector_key} was not decoded"
                ) from exc
            if visual.get("authoring_static_supported") is False:
                raise ValueError(
                    f"Curated component {curation_key!r} selected unsupported source "
                    f"visual {selector_key}: {visual.get('authoring_rejection_reason')}"
                )
            curated_visuals.append(
                _curated_owned_visual(
                    visual,
                    curation_key=curation_key,
                    collision_group_index=collision_group_index,
                )
            )
            selector_keys.append(selector_key)
        claimed_visuals.update(selector_keys)

        source_transform = _curated_transform(
            raw_curation,
            field="sourceTransform",
            curation_key=curation_key,
        )
        transform = _curated_transform(
            raw_curation,
            field="transform",
            curation_key=curation_key,
        )
        if not math.isclose(
            source_transform["width"],
            float(collision_groups[collision_group_index]["width"]),
            abs_tol=0.0001,
        ):
            raise ValueError(
                f"Curated component {curation_key!r} sourceTransform width does not "
                "match its source collision"
            )
        raw_motion = raw_curation.get("motion")
        if raw_curation.get("sourceCallbacksImported") is not False:
            raise ValueError(
                f"Curated component {curation_key!r} must explicitly reject source callbacks"
            )
        motion: dict[str, Any] | None = None
        source_motion: dict[str, Any] | None = None
        if raw_motion is None:
            for field in ("x", "y", "width", "height", "rotation"):
                if not math.isclose(
                    transform[field],
                    source_transform[field],
                    abs_tol=0.0001,
                ):
                    raise ValueError(
                        f"Curated static component {curation_key!r} transform must "
                        "match its source bind pose"
                    )
        else:
            if (
                collision_mode != "horizontal_platform"
                or not isinstance(raw_motion, Mapping)
                or raw_motion.get("type") != "linear"
            ):
                raise ValueError(
                    f"Curated moving component {curation_key!r} must use a "
                    "horizontal platform with controlled linear motion"
                )
            for field in ("y", "width", "height", "rotation"):
                if not math.isclose(
                    transform[field],
                    source_transform[field],
                    abs_tol=0.0001,
                ):
                    raise ValueError(
                        f"Curated component {curation_key!r} baseline transform may only "
                        "move from the source bind pose on the animated X axis"
                    )
            try:
                motion = {
                    "type": "linear",
                    "dx": _round(float(raw_motion["dx"])),
                    "dy": _round(float(raw_motion["dy"])),
                    "period": int(raw_motion["period"]),
                    "phase": int(raw_motion.get("phase", 0)),
                }
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"Curated component {curation_key!r} has invalid linear motion"
                ) from exc
            if (
                (motion["dx"] == 0 and motion["dy"] == 0)
                or motion["period"] < 2
                or not 0 <= motion["phase"] < motion["period"]
            ):
                raise ValueError(
                    f"Curated component {curation_key!r} has invalid linear motion bounds"
                )
            source_motion = _curated_source_motion(
                dat,
                raw_curation,
                curation_key=curation_key,
                selector_keys=selector_keys,
                source_transform=source_transform,
                transform=transform,
                motion=motion,
            )

        portable = raw_curation.get("portable")
        if not isinstance(portable, Mapping):
            raise ValueError(
                f"Curated component {curation_key!r} has no portable component metadata"
            )
        portable_metadata = {
            field: str(portable.get(field) or "").strip()
            for field in ("id", "name", "assetRef")
        }
        if not all(portable_metadata.values()):
            raise ValueError(
                f"Curated component {curation_key!r} has incomplete portable metadata"
            )

        bindings[collision_group_index] = {
            "schema": SOURCE_COMPONENT_CURATION_SCHEMA,
            "key": curation_key,
            "name": name,
            "collision_group_index": collision_group_index,
            "source_collision_lines": source_lines,
            "source_collision_joints": source_joints,
            "collision_mode": collision_mode,
            "source_visual_selector_keys": selector_keys,
            "visual_groups": curated_visuals,
            "source_transform": source_transform,
            "transform": transform,
            "motion": motion,
            "source_motion": source_motion,
            "motion_policy": str(raw_curation.get("motionPolicy") or ""),
            "source_callbacks_imported": False,
            "portable": portable_metadata,
        }
    return bindings


def _decorate_inventory_authoring_support(
    inventory: dict[str, Any],
    coll: Any,
    *,
    authoring_policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    policy = authoring_policy or {}
    raw_allowlist = policy.get("component_descriptor_allowlist")
    descriptor_allowlist = (
        {int(descriptor) for descriptor in raw_allowlist}
        if isinstance(raw_allowlist, list)
        else set()
    )
    policy_reason = str(policy.get("reason") or "").strip()
    xs = [float(vertex[0]) for vertex in coll.vertices]
    ys = [float(vertex[1]) for vertex in coll.vertices]
    collision_span = max(max(xs) - min(xs), max(ys) - min(ys), 1.0)
    maximum_component_span = max(2048.0, collision_span * 16.0)

    descriptor_bounds: dict[int, dict[str, float]] = {}
    for visual in inventory.get("visual_groups", []):
        bounds = visual.get("bounds")
        if not isinstance(bounds, Mapping) or not bounds:
            continue
        descriptor = int(visual["descriptor_index"])
        combined = descriptor_bounds.setdefault(
            descriptor,
            {
                "left": float(bounds["left"]),
                "right": float(bounds["right"]),
                "bottom": float(bounds["bottom"]),
                "top": float(bounds["top"]),
            },
        )
        combined["left"] = min(combined["left"], float(bounds["left"]))
        combined["right"] = max(combined["right"], float(bounds["right"]))
        combined["bottom"] = min(combined["bottom"], float(bounds["bottom"]))
        combined["top"] = max(combined["top"], float(bounds["top"]))
    outlier_descriptors = {
        descriptor: max(
            bounds["right"] - bounds["left"],
            bounds["top"] - bounds["bottom"],
        )
        for descriptor, bounds in descriptor_bounds.items()
        if max(
            bounds["right"] - bounds["left"],
            bounds["top"] - bounds["bottom"],
        )
        > maximum_component_span
    }

    for visual in inventory.get("visual_groups", []):
        reason = ""
        category = ""
        if visual.get("runtime_static_supported") is False:
            reason = "source mesh uses skin, envelope, shape, or another non-static PObj mode"
            category = "runtime_non_static"
        elif descriptor_allowlist and int(visual["descriptor_index"]) not in descriptor_allowlist:
            descriptor = int(visual["descriptor_index"])
            reason = (
                f"descriptor {descriptor} is controlled by source runtime visibility or animation"
                + (f": {policy_reason}" if policy_reason else "")
            )
            category = "runtime_visibility_managed"
        elif int(visual["descriptor_index"]) in outlier_descriptors:
            descriptor = int(visual["descriptor_index"])
            reason = (
                f"descriptor {descriptor} bind-pose span {outlier_descriptors[descriptor]:.4f} "
                f"exceeds the stage authoring limit {maximum_component_span:.4f}"
            )
            category = "animated_environment_outlier"
        else:
            bounds = visual.get("bounds")
            if isinstance(bounds, Mapping) and bounds:
                visual_span = max(
                    float(bounds["right"]) - float(bounds["left"]),
                    float(bounds["top"]) - float(bounds["bottom"]),
                )
                if visual_span > maximum_component_span:
                    reason = (
                        f"decoded bind-pose span {visual_span:.4f} exceeds the stage authoring "
                        f"limit {maximum_component_span:.4f}"
                    )
                    category = "animated_environment_outlier"
        visual["authoring_static_supported"] = not reason
        if reason:
            visual["authoring_rejection_reason"] = reason
            visual["authoring_rejection_category"] = category

    inventory["authoring_filter"] = {
        "schema": "melee.stage_builder.source_visual_authoring_filter/v1",
        "collisionSpan": _round(collision_span),
        "maximumComponentSpan": _round(maximum_component_span),
        "outlierDescriptorIndices": sorted(outlier_descriptors),
        "componentDescriptorAllowlist": sorted(descriptor_allowlist),
    }
    return inventory


def _source_import_quality(
    *,
    source_visual_group_count: int,
    supported_visual_group_count: int,
    runtime_unsupported_visual_group_count: int,
    fallback_environment_visual_group_count: int,
    collision_group_count: int,
    merged_collision_group_count: int,
    runtime_roots: list[str],
    support_files: list[str],
    source_has_animation: bool,
) -> dict[str, Any]:
    unsupported_visual_group_count = max(
        0,
        source_visual_group_count - supported_visual_group_count,
    )
    visual_coverage = (
        supported_visual_group_count / source_visual_group_count
        if source_visual_group_count
        else 0.0
    )
    collision_coverage = (
        max(0, collision_group_count - merged_collision_group_count) / collision_group_count
        if collision_group_count
        else 0.0
    )
    if unsupported_visual_group_count == 0 and merged_collision_group_count == 0:
        tier = "static_complete"
        label = "Static coverage complete"
    elif (
        runtime_unsupported_visual_group_count
        <= max(1, math.ceil(source_visual_group_count * 0.1))
        and merged_collision_group_count <= 1
    ):
        tier = "static_partial"
        label = "Static coverage partial"
    else:
        tier = "experimental"
        label = "Experimental decomposition"

    reasons: list[str] = []
    if unsupported_visual_group_count:
        reasons.append(
            f"{unsupported_visual_group_count} of {source_visual_group_count} source visual groups "
            "require the opaque fallback"
        )
    if fallback_environment_visual_group_count:
        reasons.append(
            f"{fallback_environment_visual_group_count} animation or environment bind-pose groups "
            "are excluded from component authoring"
        )
    if merged_collision_group_count:
        reasons.append(
            f"{merged_collision_group_count} of {collision_group_count} collision groups were "
            "merged into nearby editable components"
        )
    if source_has_animation:
        reasons.append("source animation is represented by bind-pose meshes only")
    if runtime_roots:
        reasons.append("source runtime callbacks are not imported")
    if support_files:
        reasons.append(f"{len(support_files)} support DATs remain opaque")

    source_runtime_parity = not reasons
    return {
        "schema": SOURCE_STAGE_IMPORT_QUALITY_SCHEMA,
        "tier": tier,
        "label": label,
        "editableVisualCoverage": _round(visual_coverage),
        "collisionGroupCoverage": _round(collision_coverage),
        "sourceRuntimeParity": source_runtime_parity,
        "opaqueFallbackRecommended": not source_runtime_parity,
        "reasons": reasons,
    }


def _source_metadata(stage: Mapping[str, Any], dat_path: Path) -> dict[str, Any]:
    source = stage.get("source_metadata", {})
    catalog_dat_path = Path(stage.get("catalog_dat_path", dat_path))
    try:
        source_dat = catalog_dat_path.relative_to(ROOT).as_posix()
    except ValueError:
        source_dat = str(stage["stage_file"]["source_path"])
    return {
        "project": str(source.get("display_name") or stage.get("source") or "Imported stage"),
        "projectRevision": source.get("project_revision"),
        "stage": str(stage["name"]),
        "stageId": str(stage["id"]),
        "file": f"/{stage['stage_file']['iso_path']}",
        "sourceDat": source_dat,
        "size": dat_path.stat().st_size,
        "sha1": _digest_file(dat_path, "sha1"),
        "md5": _digest_file(dat_path, "md5"),
        "opaqueFallbackId": str(stage["id"]),
    }


def _desc0_child_chain_landmarks(dat: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Read source landmark JObjs using the parser convention from visual probes."""

    failures: list[str] = []
    map_head = dat.get_map_head()
    if map_head is None:
        return [], ["DAT has no map_head root"]
    if not getattr(map_head, "model_descs", None):
        return [], ["map_head has no model descriptors"]
    root = map_head.model_descs[0].joint_ptr
    if not isinstance(root, int) or root <= 0:
        return [], ["map_head desc[0] has no joint root"]
    if root >= dat.data_block_size:
        return [], [f"map_head desc[0] joint root 0x{root:x} is out of data block"]

    chain: list[dict[str, Any]] = []
    visited: set[int] = set()
    offset = dat.u32(root + 0x08)
    while offset != 0 and offset < dat.data_block_size and offset not in visited:
        visited.add(offset)
        chain.append(
            {
                "index": len(chain),
                "dataOffset": f"0x{offset:05X}",
                "x": _round(dat.f32(offset + 0x2C)),
                "y": _round(dat.f32(offset + 0x30)),
            }
        )
        offset = dat.u32(offset + 0x0C)
    if not chain:
        failures.append("map_head desc[0] root has no child landmark chain")
    return chain, failures


def _finite_point(point: Mapping[str, Any]) -> bool:
    try:
        return math.isfinite(float(point["x"])) and math.isfinite(float(point["y"]))
    except (KeyError, TypeError, ValueError):
        return False


def _point_from_chain(chain: list[dict[str, Any]], index: int) -> dict[str, float] | None:
    if index < 0 or index >= len(chain):
        return None
    point = chain[index]
    if not _finite_point(point):
        return None
    return {"x": float(point["x"]), "y": float(point["y"])}


def _rect_from_chain(
    chain: list[dict[str, Any]],
    *,
    top_left_index: int,
    bottom_right_index: int,
) -> dict[str, float] | None:
    top_left = _point_from_chain(chain, top_left_index)
    bottom_right = _point_from_chain(chain, bottom_right_index)
    if top_left is None or bottom_right is None:
        return None
    rect = {
        "left": _round(top_left["x"]),
        "right": _round(bottom_right["x"]),
        "top": _round(top_left["y"]),
        "bottom": _round(bottom_right["y"]),
    }
    if rect["left"] >= rect["right"] or rect["bottom"] >= rect["top"]:
        return None
    return rect


def _points_from_chain(
    chain: list[dict[str, Any]],
    *,
    start_index: int,
    count: int,
) -> list[dict[str, float]] | None:
    points: list[dict[str, float]] = []
    for index in range(start_index, start_index + count):
        point = _point_from_chain(chain, index)
        if point is None:
            return None
        points.append({"x": _round(point["x"]), "y": _round(point["y"])})
    return points


def _field_provenance(
    *,
    source: str,
    description: str,
    source_indices: Iterable[int] | None = None,
    data_offsets: Iterable[str] | None = None,
    fallback_reason: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "source": source,
        "description": description,
    }
    if source_indices is not None:
        payload["sourceIndices"] = [int(index) for index in source_indices]
    if data_offsets is not None:
        payload["dataOffsets"] = [str(offset) for offset in data_offsets]
    if fallback_reason:
        payload["fallbackReason"] = fallback_reason
    return payload


def _collision_extent_landmarks(
    collision_groups: list[Mapping[str, Any]],
    *,
    fallback_reason: str,
) -> dict[str, Any]:
    left = min(float(group["bounds"]["left"]) for group in collision_groups)
    right = max(float(group["bounds"]["right"]) for group in collision_groups)
    bottom = min(float(group["bounds"]["bottom"]) for group in collision_groups)
    top = max(float(group["bounds"]["top"]) for group in collision_groups)
    margin_x = max(80.0, (right - left) * 0.55)
    margin_top = max(80.0, (top - bottom) * 0.65)
    margin_bottom = max(70.0, (top - bottom) * 0.5)
    values = {
        "spawnPoints": [
            {"x": _round(left * 0.55), "y": _round(top + 12.0)},
            {"x": _round(left * 0.18), "y": _round(top + 12.0)},
            {"x": _round(right * 0.18), "y": _round(top + 12.0)},
            {"x": _round(right * 0.55), "y": _round(top + 12.0)},
        ],
        "respawnPoints": [
            {"x": _round(left * 0.5), "y": _round(top + 45.0)},
            {"x": _round(left * 0.16), "y": _round(top + 45.0)},
            {"x": _round(right * 0.16), "y": _round(top + 45.0)},
            {"x": _round(right * 0.5), "y": _round(top + 45.0)},
        ],
        "blastZone": {
            "left": _round(left - margin_x),
            "right": _round(right + margin_x),
            "top": _round(top + margin_top),
            "bottom": _round(bottom - margin_bottom),
        },
        "cameraBounds": {
            "left": _round(left - margin_x * 0.55),
            "right": _round(right + margin_x * 0.55),
            "top": _round(top + margin_top * 0.5),
            "bottom": _round(bottom - margin_bottom * 0.35),
        },
    }
    fields = {
        field: _field_provenance(
            source=_COLLISION_EXTENT_FALLBACK_SOURCE,
            description=(
                "Estimated from the imported collision extents because the source DAT "
                "did not expose a complete authored landmark set for this field."
            ),
            fallback_reason=fallback_reason,
        )
        for field in values
    }
    return {
        "values": values,
        "fields": fields,
        "fallbacks": [
            {
                "field": field,
                "source": _COLLISION_EXTENT_FALLBACK_SOURCE,
                "reason": fallback_reason,
            }
            for field in values
        ],
        "warnings": [
            "Source-authored stage landmarks were incomplete; generated missing spawn, respawn, camera, and blast metadata from collision extents."
        ],
    }


def _source_stage_landmarks(
    dat: Any,
    collision_groups: list[Mapping[str, Any]],
) -> dict[str, Any]:
    chain, parser_failures = _desc0_child_chain_landmarks(dat)
    fallback_reason = (
        "; ".join(parser_failures)
        if parser_failures
        else "required desc[0] landmark indices were missing or invalid"
    )
    fallback = _collision_extent_landmarks(
        collision_groups,
        fallback_reason=fallback_reason,
    )
    values = deepcopy(fallback["values"])
    fields = deepcopy(fallback["fields"])
    fallbacks = deepcopy(fallback["fallbacks"])
    warnings = list(parser_failures)

    def use_source(field: str, value: Any, source_indices: tuple[int, ...]) -> None:
        values[field] = value
        fields[field] = _field_provenance(
            source=_DESC0_LANDMARK_SOURCE,
            description=(
                "Read from source-authored desc[0] JObj landmark translations; "
                "the index convention matches the stage package visual-probe parser."
            ),
            source_indices=source_indices,
            data_offsets=(
                chain[index]["dataOffset"]
                for index in source_indices
                if 0 <= index < len(chain)
            ),
        )
        fallbacks[:] = [
            fallback_entry
            for fallback_entry in fallbacks
            if fallback_entry["field"] != field
        ]

    camera = _rect_from_chain(chain, top_left_index=1, bottom_right_index=2)
    if camera is not None:
        use_source("cameraBounds", camera, (1, 2))
    else:
        warnings.append("Fell back to estimated camera bounds.")

    blast = _rect_from_chain(chain, top_left_index=3, bottom_right_index=4)
    if blast is not None:
        use_source("blastZone", blast, (3, 4))
    else:
        warnings.append("Fell back to estimated blast zone.")

    spawns = _points_from_chain(chain, start_index=5, count=4)
    if spawns is not None:
        use_source("spawnPoints", spawns, (5, 6, 7, 8))
    else:
        warnings.append("Fell back to estimated spawn points.")

    respawns = _points_from_chain(chain, start_index=9, count=4)
    if respawns is not None:
        use_source("respawnPoints", respawns, (9, 10, 11, 12))
    else:
        warnings.append("Fell back to estimated respawn points.")

    return {
        "schema": SOURCE_STAGE_LANDMARK_SCHEMA,
        "parser": _DESC0_LANDMARK_SOURCE,
        "rawChain": chain,
        "values": values,
        "fields": fields,
        "fallbacks": fallbacks,
        "warnings": warnings,
    }


def _component_definition(
    stage: Mapping[str, Any],
    source: Mapping[str, Any],
    collision: Mapping[str, Any] | None,
    visual_groups: list[Mapping[str, Any]],
    index: int,
    *,
    curation: Mapping[str, Any] | None = None,
    scenery_depth_offset: float = -8,
) -> dict[str, Any]:
    stage_id = str(stage["id"])
    gameplay = collision is not None
    kind = "gameplay" if gameplay else "decorative"
    role = "playable source surface" if gameplay else "source scenery"
    if gameplay:
        origin = collision["origin"]
        width = float(collision["width"])
        collision_height = float(collision["height"])
        segments = deepcopy(collision["segments"])
        drop_through = any(segment["propertyFlags"] & 0x01 for segment in segments)
        ledge_grab = any(segment["propertyFlags"] & 0x02 for segment in segments)
        visual_height = max(3.0, min(collision_height, 12.0))
        height = max(collision_height, visual_height)
        block = {
            "type": "rot_platform",
            "x": origin["x"],
            "y": origin["y"],
            "width": width,
            "height": height,
            "rotation": 0.0,
            "dropThrough": drop_through,
            "ledgeGrab": ledge_grab,
            "techable": True,
            "material": "native",
            "color": "#8a918d",
            "visualHeight": visual_height,
            "visualAnchor": "center",
            "collisionSegments": segments,
            "collisionReferenceWidth": width,
            "collisionReferenceHeight": height,
            "collisionReferenceRotation": 0.0,
        }
        collision_payload: dict[str, Any] | None = {
            "shape": "explicit_segments",
            "sourceLines": deepcopy(collision["line_ids"]),
            "sourceJoints": deepcopy(collision["joint_ids"]),
            "segmentCount": len(segments),
            "dropThrough": drop_through,
            "ledgeGrab": ledge_grab,
            "techable": True,
            "material": "native",
        }
        base_joints = (stage.get("authoring") or {}).get("base_collision_joint_ids", [])
        if base_joints and set(collision["joint_ids"]) == set(base_joints):
            collision_payload["role"] = "complete playable base"
        name = f"{stage['name']} Surface {index + 1:02d}"
        component_id = f"{stage_id}_surface_{index + 1:02d}"
        if curation is not None:
            name = str(curation["name"])
            for key, value in curation["transform"].items():
                block[key] = deepcopy(value)
            block["visualHeight"] = block["height"]
            block["collisionReferenceWidth"] = curation["source_transform"]["width"]
            block["collisionReferenceHeight"] = curation["source_transform"]["height"]
            if curation["collision_mode"] == "horizontal_platform":
                for field in (
                    "collisionSegments",
                    "collisionReferenceWidth",
                    "collisionReferenceHeight",
                    "collisionReferenceRotation",
                ):
                    block.pop(field, None)
            if curation["motion"] is not None:
                block["motion"] = deepcopy(curation["motion"])
            collision_payload["shape"] = curation["collision_mode"]
    else:
        all_bounds = [group.get("bounds") for group in visual_groups if group.get("bounds")]
        left = min(float(bounds["left"]) for bounds in all_bounds)
        right = max(float(bounds["right"]) for bounds in all_bounds)
        bottom = min(float(bounds["bottom"]) for bounds in all_bounds)
        top = max(float(bounds["top"]) for bounds in all_bounds)
        block = {
            "type": f"{stage_id}_scenery_{index + 1:02d}",
            "x": _round((left + right) / 2.0),
            "y": _round((bottom + top) / 2.0),
            "width": _round(max(0.5, right - left)),
            "height": _round(max(0.5, top - bottom)),
            "rotation": 0.0,
            "collision": False,
            "visualOnly": True,
            "dropThrough": False,
            "ledgeGrab": False,
            "techable": True,
            "material": "native",
            "color": "#65706b",
            "visualZ": scenery_depth_offset,
        }
        collision_payload = None
        name = f"{stage['name']} Scenery {index + 1:02d}"
        component_id = f"{stage_id}_scenery_{index + 1:02d}"
        block["type"] = component_id

    visual = {
        "assetRef": f"{stage_id}/{kind}/{index + 1:02d}",
        "modelAsset": f"{stage_id}_visuals",
        "kind": "source_mesh_reference",
        "role": role,
        "sourceDObjs": [_source_dobj_reference(group) for group in visual_groups],
        "sourceTransform": {
            key: block[key] for key in ("x", "y", "width", "height", "rotation")
        },
    }
    if curation is not None:
        visual["sourceTransform"] = deepcopy(curation["source_transform"])
        source_landable_bind = _source_landable_visual_bind(
            collision=collision,
            visual_groups=visual_groups,
            source_transform=curation["source_transform"],
        )
        if source_landable_bind is not None:
            visual["sourceLandableBind"] = source_landable_bind
    definition = {
        "schema": COMPONENT_SCHEMA,
        "id": component_id,
        "name": name,
        "kind": kind,
        "source": deepcopy(source),
        "block": block,
        "visual": visual,
        "collision": collision_payload,
        "surfaceEditable": gameplay,
    }
    availability = (stage.get("authoring") or {}).get("catalog_availability")
    if isinstance(availability, Mapping):
        # Availability only controls new menu choices. Keep exact definitions
        # and selectors so existing saved projects can still load and build.
        definition["catalogAvailability"] = deepcopy(dict(availability))
    if curation is not None:
        definition["sourceCuration"] = {
            "schema": curation["schema"],
            "key": curation["key"],
            "sourceCollisionLines": deepcopy(curation["source_collision_lines"]),
            "sourceCollisionJoints": deepcopy(curation["source_collision_joints"]),
            "collisionMode": curation["collision_mode"],
            "sourceVisualSelectors": [
                {
                    "descriptor": selector[0],
                    "dobjIndex": selector[1],
                    "pobjOffset": f"0x{selector[2]:05X}",
                    "vdlOffset": f"0x{selector[3]:05X}",
                }
                for selector in curation["source_visual_selector_keys"]
            ],
            "sourceBindTransform": deepcopy(curation["source_transform"]),
            "sourceLandableBind": deepcopy(visual.get("sourceLandableBind")),
            "sourceMotion": deepcopy(curation["source_motion"]),
            "motionPolicy": curation["motion_policy"],
            "sourceCallbacksImported": curation["source_callbacks_imported"],
            "portable": deepcopy(curation["portable"]),
        }
    return definition


def _scenery_depth_offset(policy: Mapping[str, Any]) -> float:
    """Keep qualified imports stable unless a source explicitly preserves depth."""
    value = policy.get("scenery_depth_offset", -8)
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("scenery_depth_offset must be a finite number")
    return value


def _background_descriptor_indices(policy: Mapping[str, Any], inventory: Mapping[str, Any]) -> set[int]:
    """Explicit scene ownership prevents distant art from following terrain edits."""
    raw = policy.get("background_descriptor_indices", [])
    if (not isinstance(raw, list) or any(type(value) is not int or value < 0 for value in raw)
            or len(set(raw)) != len(raw)):
        raise ValueError("background_descriptor_indices must contain unique nonnegative integers")
    indices = set(raw)
    groups = inventory["visual_groups"]
    available = {int(group["descriptor_index"]) for group in groups}
    if indices - available:
        raise ValueError("Background descriptor has no source visual geometry")
    if any(group.get("authoring_static_supported") is False
           for group in groups if int(group["descriptor_index"]) in indices):
        raise ValueError("Background descriptor cannot be preserved as static source geometry")
    return indices


def _scenery_visual_keys(policy: Mapping[str, Any], inventory: Mapping[str, Any]) -> set[tuple[int, int, int, int]]:
    """Curated scenery can share a descriptor with playable meshes."""
    raw = policy.get("scenery_visual_selectors", [])
    if not isinstance(raw, list) or any(not isinstance(row, Mapping) for row in raw):
        raise ValueError("scenery_visual_selectors must be a list of source selectors")
    keys = [_source_selector_key(row) for row in raw]
    if len(set(keys)) != len(keys):
        raise ValueError("Scenery selectors must be unique")
    available = {_source_selector_key(group): group for group in inventory["visual_groups"]}
    for key in keys:
        if key not in available:
            raise ValueError("Scenery selector has no source visual geometry")
        if available[key].get("authoring_static_supported") is False:
            raise ValueError("Scenery selector cannot be preserved as static source geometry")
    return set(keys)


def build_source_stage_manifest(
    stage_id: str,
    *,
    dat_path: str | Path | None = None,
) -> dict[str, Any]:
    stage = source_stage_spec(stage_id, dat_path=dat_path)
    dat_path = Path(stage["dat_path"])
    if (stage.get("authoring") or {}).get("conversion") == "terminal_static_scene":
        from terminal_stage_conversion import build_artifacts
        return build_artifacts(stage, dat_path)["manifest"]
    dat = DatFile(str(dat_path))
    coll = dat.get_coll_data()
    if coll is None or coll.line_count <= 0:
        raise ValueError(f"Source stage {stage_id!r} has no collision data")
    inventory = decode_source_stage_visual_inventory(
        dat_path,
        stage_name=str(stage["name"]),
        project=str(stage["source_metadata"].get("display_name") or "Akaneia Build"),
        source_file=f"/{stage['stage_file']['iso_path']}",
        stage_id=stage_id,
        include_triangle_depth=True,
    )
    authoring_policy = stage.get("authoring", {})
    if not isinstance(authoring_policy, Mapping):
        raise ValueError(f"Source stage {stage_id!r} has an invalid authoring policy")
    inventory = _decorate_inventory_authoring_support(
        inventory,
        coll,
        authoring_policy=authoring_policy,
    )
    background_descriptors = _background_descriptor_indices(authoring_policy, inventory)
    scenery_keys = _scenery_visual_keys(authoring_policy, inventory)
    scenery_depth_offset = _scenery_depth_offset(authoring_policy)
    detected_groups = _playable_collision_groups(coll)
    collision_groups = [_collision_group(coll, line_ids) for line_ids in detected_groups]
    curated_components = _curated_component_bindings(
        stage,
        collision_groups,
        inventory,
        dat,
    )
    assigned_visuals: dict[int, list[dict[str, Any]]] = {
        index: [] for index in range(len(collision_groups))
    }
    for collision_group_index, curation in curated_components.items():
        assigned_visuals[collision_group_index].extend(curation["visual_groups"])
    curated_visual_keys = {
        selector
        for curation in curated_components.values()
        for selector in curation["source_visual_selector_keys"]
    }
    if scenery_keys & curated_visual_keys:
        raise ValueError("Source geometry cannot belong to both scenery and gameplay")
    if any(key[0] in background_descriptors for key in scenery_keys):
        raise ValueError("Source geometry cannot belong to both scenery and background")
    heuristic_collision_indices = [
        index
        for index in range(len(collision_groups))
        if index not in curated_components
    ]
    heuristic_collision_groups = [
        collision_groups[index] for index in heuristic_collision_indices
    ]
    decorative_by_descriptor: dict[int, list[dict[str, Any]]] = {}
    background_by_descriptor: dict[int, list[dict[str, Any]]] = {}
    unsupported_visuals = [
        visual
        for visual in inventory["visual_groups"]
        if visual.get("authoring_static_supported") is False
    ]
    runtime_unsupported_visuals = [
        visual
        for visual in unsupported_visuals
        if visual.get("authoring_rejection_category") == "runtime_non_static"
    ]
    runtime_visibility_managed_visuals = [
        visual
        for visual in unsupported_visuals
        if visual.get("authoring_rejection_category") == "runtime_visibility_managed"
    ]
    fallback_environment_visuals = [
        visual
        for visual in unsupported_visuals
        if visual.get("authoring_rejection_category")
        in {"animated_environment_outlier", "runtime_visibility_managed"}
    ]
    supported_visuals = [
        visual
        for visual in inventory["visual_groups"]
        if visual.get("authoring_static_supported") is not False
    ]
    for visual in supported_visuals:
        if int(visual["descriptor_index"]) in background_descriptors:
            if _source_selector_key(visual) in curated_visual_keys:
                raise ValueError("Source geometry cannot belong to both background and gameplay")
            background_by_descriptor.setdefault(int(visual["descriptor_index"]), []).append(visual)
            continue
        if _source_selector_key(visual) in curated_visual_keys:
            continue
        if not visual.get("bounds"):
            continue
        if visual.get("static_bind_pose_scenery") or _source_selector_key(visual) in scenery_keys:
            # Reviewed envelope water is scenery, never a nearby landable
            # platform. Keep the existing descriptor's scenery component ID.
            decorative_by_descriptor.setdefault(int(visual["descriptor_index"]), []).append(visual)
            continue
        partitions = _source_mesh_ownership_partitions(
            visual,
            heuristic_collision_groups,
        )
        if partitions:
            for partition in partitions:
                target = partition["target"]
                if target is None:
                    decorative_by_descriptor.setdefault(
                        int(visual["descriptor_index"]),
                        [],
                    ).append(partition["visual"])
                else:
                    assigned_visuals[
                        heuristic_collision_indices[int(target)]
                    ].append(partition["visual"])
            continue
        if not heuristic_collision_groups:
            decorative_by_descriptor.setdefault(
                int(visual["descriptor_index"]),
                [],
            ).append(visual)
            continue
        scores = [
            (_visual_group_score(visual, collision), index)
            for index, collision in zip(
                heuristic_collision_indices,
                heuristic_collision_groups,
                strict=True,
            )
        ]
        score, target = min(scores)
        bounds = visual["bounds"]
        visual_span = max(
            float(bounds["right"]) - float(bounds["left"]),
            float(bounds["top"]) - float(bounds["bottom"]),
        )
        collision_span = max(collision_groups[target]["width"], collision_groups[target]["height"])
        threshold = max(18.0, min(80.0, visual_span * 0.3 + collision_span * 0.25))
        if score <= threshold:
            assigned_visuals[target].append(visual)
        else:
            decorative_by_descriptor.setdefault(int(visual["descriptor_index"]), []).append(visual)

    empty_groups = [index for index, groups in assigned_visuals.items() if not groups]
    populated_groups = [index for index, groups in assigned_visuals.items() if groups]
    collision_group_merges: list[dict[str, Any]] = []
    if not populated_groups:
        raise ValueError(f"Source stage {stage_id!r} has no visual group near collision")
    for empty_index in empty_groups:
        source_group = collision_groups[empty_index]
        target = min(
            populated_groups,
            key=lambda index: math.hypot(
                collision_groups[index]["origin"]["x"] - source_group["origin"]["x"],
                collision_groups[index]["origin"]["y"] - source_group["origin"]["y"],
            ),
        )
        collision_group_merges.append(
            {
                "source_group_index": empty_index,
                "target_group_index": target,
                "source_line_ids": list(source_group["line_ids"]),
                "reason": "no supported static visual mesh was assigned",
            }
        )
        collision_groups[target] = _collision_group(
            coll,
            collision_groups[target]["line_ids"] + source_group["line_ids"],
        )

    landmarks = _source_stage_landmarks(dat, collision_groups)
    source = _source_metadata(stage, dat_path)
    gameplay_definitions: list[dict[str, Any]] = []
    for source_index in populated_groups:
        gameplay_definitions.append(
            _component_definition(
                stage,
                source,
                collision_groups[source_index],
                assigned_visuals[source_index],
                len(gameplay_definitions),
                curation=curated_components.get(source_index),
            )
        )
    decorative_definitions = [
        _component_definition(
            stage,
            source,
            None,
            visuals,
            index,
            scenery_depth_offset=scenery_depth_offset,
        )
        for index, (_descriptor, visuals) in enumerate(sorted(decorative_by_descriptor.items()))
        if visuals
    ]
    for index, (_descriptor, visuals) in enumerate(sorted(background_by_descriptor.items())):
        definition = _component_definition(stage, source, None, visuals, index)
        definition["id"] = f"{stage_id}_background_{index + 1:02d}"
        definition["name"] = f"{stage['name']} Background {index + 1:02d}"
        definition["block"].update(type=definition["id"], visualZ=0)
        definition["visual"].update(
            assetRef=f"{stage_id}/background/{index + 1:02d}",
            role="source background", renderLayer="background",
        )
        decorative_definitions.append(definition)

    runtime_roots = [
        str(root.get("name")) for root in stage.get("runtime_function_roots", [])
    ]
    raw_external_callback_sources = stage.get(
        "external_runtime_callback_sources",
        stage.get("source_metadata", {}).get("external_runtime_callback_sources", []),
    )
    if not isinstance(raw_external_callback_sources, list) or any(
        not isinstance(source_name, str) or not source_name.strip()
        for source_name in raw_external_callback_sources
    ):
        raise ValueError(
            f"Source stage {stage_id!r} has invalid external runtime callback sources"
        )
    external_callback_sources = [
        source_name.strip() for source_name in raw_external_callback_sources
    ]
    runtime_dependencies = runtime_roots + external_callback_sources
    support_files = [
        str(entry.get("iso_path"))
        for entry in stage.get("files", [])
        if entry.get("role") == "support"
    ]
    warnings = list(inventory.get("warnings", []))
    warnings.append(
        "The unchanged opaque source stage remains available and is the parity fallback for source callbacks, hazards, and items."
    )
    if runtime_roots:
        warnings.append(
            "Runtime function roots are intentionally not imported into editable components: "
            + ", ".join(runtime_roots)
        )
    if external_callback_sources:
        warnings.append(
            "External runtime callback sources are intentionally not imported into "
            "editable components: "
            + ", ".join(external_callback_sources)
        )
    if support_files:
        warnings.append(
            f"The source stage uses {len(support_files)} support DATs that remain opaque runtime assets."
        )
    if runtime_unsupported_visuals:
        warnings.append(
            f"{len(runtime_unsupported_visuals)} skinned, envelope, or shape-animated mesh groups remain on the opaque fallback; editable components use the remaining static source meshes."
        )
    if fallback_environment_visuals:
        warnings.append(
            f"{len(fallback_environment_visuals)} callback-controlled or out-of-envelope "
            "bind-pose mesh groups remain on the opaque fallback."
        )
    moving_curations = [
        curation
        for curation in curated_components.values()
        if curation["motion"] is not None
    ]
    static_curations = [
        curation
        for curation in curated_components.values()
        if curation["motion"] is None
    ]
    if moving_curations:
        component_label = (
            "component uses" if len(moving_curations) == 1 else "components use"
        )
        warnings.append(
            f"{len(moving_curations)} dynamic gameplay {component_label} controlled "
            "authoring motion; executable source callbacks were not imported. "
            "The linear ping-pong preserves the decoded source endpoints and loop "
            "period but omits its endpoint holds."
        )
    if static_curations:
        component_label = (
            "component uses" if len(static_curations) == 1 else "components use"
        )
        warnings.append(
            f"{len(static_curations)} static gameplay {component_label} exact "
            "source collision groups and visual selectors; executable source "
            "callbacks were not imported."
        )
    if collision_group_merges:
        warnings.append(
            f"{len(collision_group_merges)} collision groups had no supported static visual "
            "and were explicitly merged into the nearest gameplay component; "
            "see collision_group_merges before editing those components."
        )
    if coll.line_count > 100 or len(inventory["visual_groups"]) > 100:
        warnings.append(
            "This is a high-complexity decomposition; inspect component boundaries before treating it as gameplay-parity evidence."
        )
    warnings.extend(str(warning) for warning in landmarks.get("warnings", []) if warning)

    source_has_animation = any(
        "animation" in str(warning).lower()
        for warning in inventory.get("warnings", [])
    )
    import_quality = _source_import_quality(
        source_visual_group_count=len(inventory["visual_groups"]),
        supported_visual_group_count=len(supported_visuals),
        runtime_unsupported_visual_group_count=len(runtime_unsupported_visuals),
        fallback_environment_visual_group_count=len(fallback_environment_visuals),
        collision_group_count=len(detected_groups),
        merged_collision_group_count=len(collision_group_merges),
        runtime_roots=runtime_dependencies,
        support_files=support_files,
        source_has_animation=source_has_animation,
    )

    definitions = gameplay_definitions + decorative_definitions
    source_refs = [
        source_dobj
        for definition in definitions
        for source_dobj in definition["visual"]["sourceDObjs"]
    ]
    partitioned_source_refs = [
        source_dobj
        for source_dobj in source_refs
        if isinstance(source_dobj.get("ownedPositionIndices"), list)
    ]
    partitioned_source_keys = {
        (
            int(source_dobj["descriptor"]),
            int(source_dobj["dobjIndex"]),
            str(source_dobj["dobjOffset"]),
            str(source_dobj["pobjOffset"]),
        )
        for source_dobj in partitioned_source_refs
    }
    return {
        "schema": SOURCE_COMPONENT_MANIFEST_SCHEMA,
        "stage_id": stage_id,
        "source": source,
        "dat": {
            "path": dat_path.relative_to(ROOT).as_posix(),
            "available": True,
            "size": dat_path.stat().st_size,
            "sha1": source["sha1"],
            "md5": source["md5"],
        },
        "visual_inventory": f"stage-editor/components/assets/{stage_id}_visuals.json",
        "opaque_fallback_id": stage_id,
        "authoring_policy": deepcopy(dict(authoring_policy)),
        "import_quality": import_quality,
        "capabilities": {
            "locked_visual_collision": True,
            "static_source_meshes": bool(supported_visuals),
            "complete_static_source_mesh_coverage": not unsupported_visuals,
            "collision_editing": True,
            "cross_stage_reuse": False,
            "source_animations": False,
            "source_runtime_callbacks": False,
            "opaque_fallback": True,
        },
        "counts": {
            "collision_lines": coll.line_count,
            "collision_groups_detected": len(detected_groups),
            "gameplay_components": len(gameplay_definitions),
            "decorative_components": len(decorative_definitions),
            "source_visual_groups": len(inventory["visual_groups"]),
            "supported_source_visual_groups": len(supported_visuals),
            "unsupported_source_visual_groups": len(unsupported_visuals),
            "runtime_unsupported_source_visual_groups": len(runtime_unsupported_visuals),
            "runtime_visibility_managed_visual_groups": len(
                runtime_visibility_managed_visuals
            ),
            "fallback_environment_visual_groups": len(fallback_environment_visuals),
            "source_mesh_ownership_partitions": len(source_refs),
            "partitioned_source_visual_groups": len(partitioned_source_keys),
            **(
                {"curated_gameplay_components": len(curated_components)}
                if curated_components
                else {}
            ),
            "merged_collision_groups": len(collision_group_merges),
        },
        "collision_group_merges": collision_group_merges,
        **(
            {
                "curated_components": [
                    deepcopy(definition["sourceCuration"])
                    for definition in gameplay_definitions
                    if isinstance(definition.get("sourceCuration"), Mapping)
                ]
            }
            if curated_components
            else {}
        ),
        "landmarks": landmarks,
        "warnings": warnings,
        "definitions": definitions,
        "gameplay_components": [definition["id"] for definition in gameplay_definitions],
        "decorative_components": [definition["id"] for definition in decorative_definitions],
    }


def _project_landmarks_from_manifest(
    manifest: Mapping[str, Any],
    gameplay_blocks: list[Mapping[str, Any]],
) -> dict[str, Any]:
    landmarks = manifest.get("landmarks")
    if isinstance(landmarks, Mapping):
        values = landmarks.get("values")
        fields = landmarks.get("fields")
        if isinstance(values, Mapping) and isinstance(fields, Mapping):
            required = ("spawnPoints", "respawnPoints", "blastZone", "cameraBounds")
            if all(field in values and field in fields for field in required):
                return {
                    "values": {field: deepcopy(values[field]) for field in required},
                    "provenance": {
                        "schema": landmarks.get("schema", SOURCE_STAGE_LANDMARK_SCHEMA),
                        "parser": landmarks.get("parser"),
                        "fields": {field: deepcopy(fields[field]) for field in required},
                        "fallbacks": deepcopy(landmarks.get("fallbacks", [])),
                        "warnings": deepcopy(landmarks.get("warnings", [])),
                    },
                }

    fallback = _collision_extent_landmarks(
        [
            {
                "bounds": {
                    "left": float(block["x"]) - float(block["width"]) / 2.0,
                    "right": float(block["x"]) + float(block["width"]) / 2.0,
                    "bottom": float(block["y"]) - float(block["height"]) / 2.0,
                    "top": float(block["y"]) + float(block["height"]) / 2.0,
                }
            }
            for block in gameplay_blocks
        ],
        fallback_reason="manifest has no complete source landmark provenance",
    )
    return {
        "values": fallback["values"],
        "provenance": {
            "schema": SOURCE_STAGE_LANDMARK_SCHEMA,
            "parser": _COLLISION_EXTENT_FALLBACK_SOURCE,
            "fields": fallback["fields"],
            "fallbacks": fallback["fallbacks"],
            "warnings": fallback["warnings"],
        },
    }


def portable_source_component_manifest(
    manifest: Mapping[str, Any],
) -> dict[str, Any] | None:
    authoring_policy = manifest.get("authoring_policy")
    if not isinstance(authoring_policy, Mapping):
        authoring_policy = {}
    runtime_proofs = authoring_policy.get("cross_host_dolphin_proofs", {})
    if not isinstance(runtime_proofs, Mapping):
        raise ValueError(
            "authoring.cross_host_dolphin_proofs must be an object keyed by "
            "portable component id"
        )
    depth_envelopes = authoring_policy.get(
        "portable_component_depth_envelopes",
        {},
    )
    if not isinstance(depth_envelopes, Mapping):
        raise ValueError(
            "authoring.portable_component_depth_envelopes must be an object "
            "keyed by source component id"
        )

    def proof_state(
        policy: str,
        component_id: str | None = None,
    ) -> dict[str, Any]:
        pending = {
            "schema": PORTABLE_PROOF_SCHEMA,
            "state": "needs_playtest",
            "required": True,
            "label": "Needs Dolphin playtest",
            "policy": policy,
            "reason": (
                "Static compile and source-selector checks are not release proof; "
                "a cross-host Dolphin visual/contact proof must be attached before "
                "claiming this component is verified."
            ),
            "artifacts": [],
        }
        if component_id is None or component_id not in runtime_proofs:
            return pending
        raw_proof = runtime_proofs[component_id]
        if not isinstance(raw_proof, Mapping):
            raise ValueError(
                f"Cross-host Dolphin proof for {component_id!r} must be an object"
            )
        if raw_proof.get("state") != "verified":
            raise ValueError(
                f"Cross-host Dolphin proof for {component_id!r} must have "
                "state 'verified'"
            )
        artifacts = raw_proof.get("artifacts")
        if not isinstance(artifacts, list) or not artifacts:
            raise ValueError(
                f"Cross-host Dolphin proof for {component_id!r} must retain "
                "at least one artifact"
            )
        return {
            **pending,
            **deepcopy(dict(raw_proof)),
            "schema": PORTABLE_PROOF_SCHEMA,
            "state": "verified",
            "required": False,
            "label": "Dolphin verified",
            "policy": policy,
            "artifacts": deepcopy(artifacts),
        }

    curated: list[dict[str, Any]] = []
    for raw_definition in manifest.get("definitions", []):
        if not isinstance(raw_definition, Mapping):
            continue
        source_curation = raw_definition.get("sourceCuration")
        portable = (
            source_curation.get("portable")
            if isinstance(source_curation, Mapping)
            else None
        )
        if not isinstance(portable, Mapping):
            continue
        definition = deepcopy(dict(raw_definition))
        definition["id"] = str(portable["id"])
        definition["name"] = str(portable["name"])
        definition["reusable"] = True
        definition["crossHostDolphinProof"] = proof_state(
            "curated_exact_source_selectors",
            str(definition["id"]),
        )
        definition.pop("reusePolicy", None)
        definition["visual"]["assetRef"] = str(portable["assetRef"])
        curated.append(definition)
    if curated:
        source = manifest["source"]
        counts = deepcopy(dict(manifest.get("counts", {})))
        counts["gameplay_components"] = len(curated)
        counts["decorative_components"] = 0
        counts["portable_components"] = len(curated)
        counts["curated_gameplay_components"] = len(curated)
        return {
            **deepcopy(dict(manifest)),
            "name": f"{source['stage']} portable components",
            "capabilities": {
                **deepcopy(dict(manifest.get("capabilities", {}))),
                "cross_stage_reuse": True,
            },
            "counts": counts,
            "definitions": curated,
            "gameplay_components": [
                definition["id"] for definition in curated
            ],
            "decorative_components": [],
            "selection": {
                "policy": "curated_exact_source_selectors",
                "crossHostDolphinProof": proof_state(
                    "curated_exact_source_selectors"
                ),
                "excluded": (
                    "Uncurated source-stage floors, scenery, animated props, "
                    "hazards, and executable callbacks remain source-stage-only "
                    "or opaque."
                ),
            },
        }

    if (
        authoring_policy.get("portable_gameplay_components") is not True
    ):
        return None

    selected: list[dict[str, Any]] = []
    component_rejections: list[dict[str, Any]] = []
    selector_rejections: list[dict[str, Any]] = []
    accepted_selector_count = 0
    for raw_definition in manifest.get("definitions", []):
        if (
            not isinstance(raw_definition, Mapping)
            or raw_definition.get("kind") != "gameplay"
        ):
            continue
        definition_id = str(raw_definition.get("id") or "")
        visual = raw_definition.get("visual")
        if not isinstance(visual, Mapping):
            component_rejections.append(
                {
                    "component": definition_id,
                    "reason": "has no source visual payload",
                }
            )
            continue
        source_transform = visual.get("sourceTransform")
        source_dobjs = visual.get("sourceDObjs")
        if not isinstance(source_transform, Mapping) or not isinstance(
            source_dobjs, list
        ):
            component_rejections.append(
                {
                    "component": definition_id,
                    "reason": "has no exact source selector ownership evidence",
                }
            )
            continue

        accepted_selectors: list[dict[str, Any]] = []
        rejected_for_definition: list[dict[str, Any]] = []
        for selector_index, raw_selector in enumerate(source_dobjs):
            if not isinstance(raw_selector, Mapping):
                rejection = {
                    "component": definition_id,
                    "selectorIndex": selector_index,
                    "descriptor": None,
                    "dobjIndex": None,
                    "pobjOffset": None,
                    "reason": "is not an object selector",
                }
            else:
                depth_envelope = depth_envelopes.get(definition_id)
                if depth_envelope is not None and not isinstance(
                    depth_envelope,
                    Mapping,
                ):
                    raise ValueError(
                        "Portable source depth envelope for "
                        f"{definition_id!r} must be an object"
                    )
                ownership_error = (
                    source_mesh_selector_depth_envelope_error(
                        raw_selector,
                        depth_envelope,
                    )
                    if isinstance(depth_envelope, Mapping)
                    else None
                )
                if ownership_error is None:
                    ownership_error = source_mesh_selector_ownership_error(
                        raw_selector,
                        source_transform,
                    )
                if ownership_error is None:
                    accepted_selectors.append(deepcopy(dict(raw_selector)))
                    continue
                rejection = {
                    "component": definition_id,
                    "selectorIndex": selector_index,
                    "descriptor": raw_selector.get("descriptor"),
                    "dobjIndex": raw_selector.get("dobjIndex"),
                    "pobjOffset": raw_selector.get("pobjOffset"),
                    "reason": ownership_error,
                }
            rejected_for_definition.append(rejection)
            selector_rejections.append(rejection)

        if not accepted_selectors:
            component_rejections.append(
                {
                    "component": definition_id,
                    "reason": "has no bounded source mesh selectors",
                }
            )
            continue

        definition = deepcopy(dict(raw_definition))
        definition["id"] = f"{definition_id}_portable"
        definition["name"] = f"{raw_definition['name']} (Portable)"
        definition["reusable"] = True
        definition["crossHostDolphinProof"] = proof_state(
            "bounded_source_mesh_ownership",
            str(definition["id"]),
        )
        definition["portableSourceDefinitionId"] = definition_id
        definition["reusePolicy"] = {
            "mode": "verified_source_mesh",
            "assetId": str(manifest["stage_id"]),
            "reason": (
                "The portable definition includes only source selectors with "
                "bounded ownership evidence for this locked visual/collision "
                "component."
            ),
        }
        definition["visual"]["assetRef"] = (
            f"{str(visual.get('assetRef') or definition_id)}/portable"
        )
        definition["visual"]["sourceDObjs"] = accepted_selectors
        if rejected_for_definition:
            definition["visual"]["rejectedSourceDObjs"] = (
                rejected_for_definition
            )
        accepted_selector_count += len(accepted_selectors)
        selected.append(definition)

    if not selected:
        return None

    source = manifest["source"]
    counts = deepcopy(dict(manifest.get("counts", {})))
    counts["gameplay_components"] = len(selected)
    counts["decorative_components"] = 0
    counts["portable_components"] = len(selected)
    counts["portable_source_mesh_selectors"] = accepted_selector_count
    counts["rejected_portable_source_mesh_selectors"] = len(
        selector_rejections
    )
    warnings = deepcopy(list(manifest.get("warnings", [])))
    if selector_rejections:
        warnings.append(
            f"{len(selector_rejections)} source mesh selectors were excluded "
            "from portable components because their ownership bounds were not "
            "isolated."
        )
    portable_ids = [definition["id"] for definition in selected]
    return {
        **deepcopy(dict(manifest)),
        "name": f"{source['stage']} portable components",
        "capabilities": {
            **deepcopy(dict(manifest.get("capabilities", {}))),
            "cross_stage_reuse": True,
        },
        "counts": counts,
        "definitions": selected,
        "portable_components": portable_ids,
        "gameplay_components": portable_ids,
        "decorative_components": [],
        "warnings": warnings,
        "selection": {
            "policy": "bounded_source_mesh_ownership",
            "crossHostDolphinProof": proof_state(
                "bounded_source_mesh_ownership"
            ),
            "sourceStageId": str(manifest["stage_id"]),
            "sourceDefinitions": [
                str(definition["portableSourceDefinitionId"])
                for definition in selected
            ],
        },
        "portability_rejections": {
            "components": component_rejections,
            "selectors": selector_rejections,
        },
    }


def build_portable_source_component_manifest(stage_id: str) -> dict[str, Any] | None:
    return portable_source_component_manifest(build_source_stage_manifest(stage_id))


def source_stage_project(manifest: Mapping[str, Any]) -> dict[str, Any]:
    definitions = manifest.get("definitions", [])
    components = [
        {
            "id": f"{definition['id']}:source",
            "definitionId": definition["id"],
            "transform": {
                key: definition["block"][key]
                for key in ("x", "y", "width", "height", "rotation")
            },
            **(
                {
                    "surface": {
                        "material": definition["block"].get("material", "native"),
                        "techable": definition["block"].get("techable", True),
                        "dropThrough": definition["block"].get("dropThrough", False),
                        "ledgeGrab": definition["block"].get("ledgeGrab", False),
                    }
                }
                if definition["kind"] == "gameplay"
                else {}
            ),
            **(
                {"motion": deepcopy(definition["block"]["motion"])}
                if isinstance(definition["block"].get("motion"), Mapping)
                else {}
            ),
        }
        for definition in definitions
    ]
    gameplay_blocks = [
        definition["block"] for definition in definitions if definition["kind"] == "gameplay"
    ]
    landmarks = _project_landmarks_from_manifest(manifest, gameplay_blocks)
    landmark_values = landmarks["values"]
    landmark_provenance = landmarks["provenance"]
    source = manifest["source"]
    source_visual_environment = {
        "schema": SOURCE_VISUAL_ENVIRONMENT_SCHEMA,
        "sourceStageId": manifest["stage_id"],
        "sourceDat": manifest["dat"]["path"],
        "roots": ["map_plit"],
        "preserveSourceVisuals": True,
        "replaceHostVisuals": True,
    }
    return {
        "schema": SOURCE_STAGE_PROJECT_SCHEMA,
        "name": source["stage"],
        "baseStage": "battlefield",
        "environment": {
            "schema": "melee.stage_builder.environment/v1",
            "sourceStage": "battlefield",
            "background": "native",
            "lighting": "native",
            "audio": "native",
            "sourceVisualEnvironment": deepcopy(source_visual_environment),
        },
        "sourceManifest": {
            "manifest": f"stage-editor/components/manifests/{manifest['stage_id']}_manifest.json",
            "source": deepcopy(source),
            "importQuality": deepcopy(manifest["import_quality"]),
            "warnings": deepcopy(manifest.get("warnings", [])),
            "landmarks": deepcopy(landmark_provenance),
        },
        "importedStage": {
            "assetId": manifest["stage_id"],
            "sourceDat": manifest["dat"]["path"],
            "visualInventory": manifest["visual_inventory"],
            "preserveSourceVisuals": True,
            "sourceEnvironmentRoots": ["map_plit"],
            "sourceVisualEnvironment": deepcopy(source_visual_environment),
            "opaqueFallbackId": manifest["opaque_fallback_id"],
            "importQuality": deepcopy(manifest["import_quality"]),
            "capabilities": deepcopy(manifest["capabilities"]),
        },
        "components": components,
        "blocks": [],
        "landmarkProvenance": deepcopy(landmark_provenance),
        "spawnPoints": deepcopy(landmark_values["spawnPoints"]),
        "respawnPoints": deepcopy(landmark_values["respawnPoints"]),
        "blastZone": deepcopy(landmark_values["blastZone"]),
        "cameraBounds": deepcopy(landmark_values["cameraBounds"]),
    }


def build_source_stage_artifacts(
    stage_id: str,
    *,
    dat_path: str | Path | None = None,
) -> dict[str, Any]:
    stage = source_stage_spec(stage_id, dat_path=dat_path)
    if (stage.get("authoring") or {}).get("conversion") == "terminal_static_scene":
        from terminal_stage_conversion import build_artifacts
        return build_artifacts(stage, stage["dat_path"])
    manifest = build_source_stage_manifest(stage_id, dat_path=dat_path)
    inventory = decode_source_stage_visual_inventory(
        stage["dat_path"],
        stage_name=str(stage["name"]),
        project=str(stage["source_metadata"].get("display_name") or "Akaneia Build"),
        source_file=f"/{stage['stage_file']['iso_path']}",
        stage_id=stage_id,
    )
    dat = DatFile(str(stage["dat_path"]))
    coll = dat.get_coll_data()
    if coll is None:
        raise ValueError(f"Source stage {stage_id!r} has no collision data")
    # Checked visual inventories remain source audits (with any reviewed
    # bind-pose preparation explicitly recorded). Authoring policy is
    # applied while building the manifest, where it controls decomposition.
    # Keeping this artifact contract stable avoids unrelated catalog stages
    # changing when their manifest-only allowlists evolve.
    inventory = _decorate_inventory_authoring_support(inventory, coll)
    return {
        "manifest": manifest,
        "inventory": inventory,
        "project": source_stage_project(manifest),
        "portable_manifest": portable_source_component_manifest(manifest),
    }
