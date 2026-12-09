#!/usr/bin/env -S uv run python
"""Shared ownership checks for portable source-stage meshes."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping


@dataclass(frozen=True)
class _Bounds:
    left: float
    right: float
    bottom: float
    top: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.top - self.bottom

    @property
    def span(self) -> float:
        return max(self.width, self.height)

    @property
    def center_x(self) -> float:
        return (self.left + self.right) / 2.0

    @property
    def center_y(self) -> float:
        return (self.bottom + self.top) / 2.0

    def corners(self) -> list[tuple[float, float]]:
        return [
            (self.left, self.bottom),
            (self.left, self.top),
            (self.right, self.bottom),
            (self.right, self.top),
        ]


@dataclass(frozen=True)
class _SourceTransform:
    x: float
    y: float
    width: float
    height: float
    rotation: float


@dataclass(frozen=True)
class _SelectorGeometry:
    bounds: _Bounds
    local_bounds: _Bounds
    local_points: tuple[tuple[float, float], ...]
    exact_points: bool


@dataclass(frozen=True)
class _Segment:
    start: tuple[float, float]
    end: tuple[float, float]


def _finite_float(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError
    result = float(value)
    if not math.isfinite(result):
        raise ValueError
    return result


def _bounds_from_mapping(raw_bounds: Any) -> _Bounds:
    if not isinstance(raw_bounds, Mapping):
        raise TypeError
    bounds = _Bounds(
        left=_finite_float(raw_bounds["left"]),
        right=_finite_float(raw_bounds["right"]),
        bottom=_finite_float(raw_bounds["bottom"]),
        top=_finite_float(raw_bounds["top"]),
    )
    if bounds.right < bounds.left or bounds.top < bounds.bottom:
        raise ValueError("inverted")
    return bounds


def _source_transform(raw_transform: Mapping[str, Any]) -> _SourceTransform:
    if not isinstance(raw_transform, Mapping):
        raise ValueError
    transform = _SourceTransform(
        x=_finite_float(raw_transform.get("x", 0.0)),
        y=_finite_float(raw_transform.get("y", 0.0)),
        width=_finite_float(raw_transform["width"]),
        height=_finite_float(raw_transform["height"]),
        rotation=_finite_float(raw_transform.get("rotation", 0.0)),
    )
    if transform.width <= 0.0 or transform.height <= 0.0:
        raise ValueError
    return transform


def _triangle_index_rows(raw_rows: Any) -> list[tuple[int, ...]]:
    if not isinstance(raw_rows, list):
        return []
    rows: list[tuple[int, ...]] = []
    for raw_row in raw_rows:
        if not isinstance(raw_row, list) or len(raw_row) < 3:
            continue
        row: list[int] = []
        for raw_index in raw_row:
            if isinstance(raw_index, bool):
                continue
            try:
                row.append(int(raw_index))
            except (TypeError, ValueError):
                continue
        if len(row) >= 3:
            rows.append(tuple(row))
    return rows


def _owned_triangle_evidence_error(selector: Mapping[str, Any]) -> str | None:
    ownership = selector.get("ownership")
    if not isinstance(ownership, Mapping):
        return None

    raw_triangles = selector.get("ownedPositionTriangles")
    triangles = _triangle_index_rows(raw_triangles)
    if raw_triangles is not None and not triangles:
        return "has invalid owned triangle ownership evidence"

    try:
        owned_triangle_count = int(ownership.get("ownedTriangleCount", len(triangles)))
        owned_position_count = int(
            ownership.get(
                "ownedPositionIndexCount",
                len(selector.get("ownedPositionIndices", []) or []),
            )
        )
    except (TypeError, ValueError):
        return "has invalid owned triangle ownership counts"

    if owned_triangle_count <= 0:
        return "claims no owned rendered triangles"
    if owned_position_count < 3:
        return "claims fewer than three owned rendered vertices"
    if triangles and owned_triangle_count != len(triangles):
        return (
            f"claims {owned_triangle_count} owned rendered triangles but "
            f"lists {len(triangles)}"
        )
    return None


def _raw_point(raw_point: Any) -> tuple[float, float] | None:
    if not isinstance(raw_point, (list, tuple)) or len(raw_point) < 2:
        return None
    try:
        return (_finite_float(raw_point[0]), _finite_float(raw_point[1]))
    except (TypeError, ValueError):
        return None


def _point_rows(raw_rows: Any) -> list[tuple[float, float]]:
    if not isinstance(raw_rows, list):
        return []
    points: list[tuple[float, float]] = []
    for raw_point in raw_rows:
        point = _raw_point(raw_point)
        if point is not None:
            points.append(point)
    return points


def _selector_world_points(
    selector: Mapping[str, Any],
    bounds: _Bounds,
) -> tuple[tuple[tuple[float, float], ...], bool]:
    points = _point_rows(selector.get("selectionPoints"))
    if points:
        return tuple(points), True

    raw_triangles = selector.get("selectionTriangles")
    if not isinstance(raw_triangles, list):
        raw_triangles = selector.get("triangles")
    if isinstance(raw_triangles, list):
        triangle_points: list[tuple[float, float]] = []
        for raw_triangle in raw_triangles:
            raw_points = (
                raw_triangle.get("points")
                if isinstance(raw_triangle, Mapping)
                else raw_triangle
            )
            triangle_points.extend(_point_rows(raw_points))
        if triangle_points:
            return tuple(triangle_points), True

    return tuple(bounds.corners()), False


def _to_local(
    point: tuple[float, float],
    transform: _SourceTransform,
) -> tuple[float, float]:
    radians = math.radians(-transform.rotation)
    cos_r = math.cos(radians)
    sin_r = math.sin(radians)
    dx = point[0] - transform.x
    dy = point[1] - transform.y
    return (dx * cos_r - dy * sin_r, dx * sin_r + dy * cos_r)


def _bounds_for_points(points: list[tuple[float, float]]) -> _Bounds:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return _Bounds(min(xs), max(xs), min(ys), max(ys))


def _selector_geometry(
    selector: Mapping[str, Any],
    bounds: _Bounds,
    transform: _SourceTransform,
) -> _SelectorGeometry:
    world_points, exact_points = _selector_world_points(selector, bounds)
    local_points = tuple(_to_local(point, transform) for point in world_points)
    return _SelectorGeometry(
        bounds=bounds,
        local_bounds=_bounds_for_points(list(local_points)),
        local_points=local_points,
        exact_points=exact_points,
    )


def _interval_overlap(
    left_a: float,
    right_a: float,
    left_b: float,
    right_b: float,
) -> float:
    return max(0.0, min(right_a, right_b) - max(left_a, left_b))


def _interval_distance(
    left_a: float,
    right_a: float,
    left_b: float,
    right_b: float,
) -> float:
    if right_a < left_b:
        return left_b - right_a
    if right_b < left_a:
        return left_a - right_b
    return 0.0


def _single_selector_support_error(
    geometry: _SelectorGeometry,
    transform: _SourceTransform,
) -> str | None:
    if not geometry.exact_points:
        return None

    component_span = max(transform.width, transform.height, 1.0)
    surface_left = -transform.width / 2.0
    surface_right = transform.width / 2.0
    horizontal_tolerance = max(1.0, min(8.0, component_span * 0.12))
    minimum_overlap = max(0.25, min(2.0, transform.width * 0.04))
    horizontal_overlap = _interval_overlap(
        geometry.local_bounds.left,
        geometry.local_bounds.right,
        surface_left - horizontal_tolerance,
        surface_right + horizontal_tolerance,
    )
    horizontal_distance = _interval_distance(
        geometry.local_bounds.left,
        geometry.local_bounds.right,
        surface_left,
        surface_right,
    )
    if horizontal_overlap < minimum_overlap and horizontal_distance > horizontal_tolerance:
        return (
            "has no meaningful horizontal support for the claimed "
            "collision surface"
        )

    return None


def source_mesh_selector_depth_envelope_error(
    selector: Mapping[str, Any],
    depth_envelope: Mapping[str, Any],
) -> str | None:
    """Reject a selector outside an explicitly cataloged source-depth envelope."""

    raw_bounds = selector.get("bounds")
    if not isinstance(raw_bounds, Mapping):
        return "has no source depth bounds for its portable depth envelope"
    try:
        near_z = _finite_float(raw_bounds["near_z"])
        far_z = _finite_float(raw_bounds["far_z"])
        envelope_near_z = _finite_float(depth_envelope["near_z"])
        envelope_far_z = _finite_float(depth_envelope["far_z"])
    except (KeyError, TypeError, ValueError):
        return "has invalid portable source depth envelope evidence"
    if far_z < near_z or envelope_far_z < envelope_near_z:
        return "has inverted portable source depth envelope evidence"
    if far_z < envelope_near_z or near_z > envelope_far_z:
        return (
            f"has source depth [{near_z:.2f}, {far_z:.2f}] outside the "
            "portable source depth envelope "
            f"[{envelope_near_z:.2f}, {envelope_far_z:.2f}]"
        )
    return None


def _segment_from_mapping(raw_segment: Mapping[str, Any]) -> _Segment | None:
    start = _raw_point(raw_segment.get("from"))
    end = _raw_point(raw_segment.get("to"))
    if start is None or end is None:
        return None
    if math.hypot(end[0] - start[0], end[1] - start[1]) <= 1e-6:
        return None
    return _Segment(start=start, end=end)


def _source_segments(
    transform: _SourceTransform,
    raw_transform: Mapping[str, Any],
) -> list[_Segment]:
    raw_segments = raw_transform.get("collisionSegments")
    segments: list[_Segment] = []
    if isinstance(raw_segments, list):
        for raw_segment in raw_segments:
            if not isinstance(raw_segment, Mapping):
                continue
            direction = str(raw_segment.get("direction", "floor"))
            if direction not in {"floor", "drop_through", "solid_floor", "platform"}:
                continue
            segment = _segment_from_mapping(raw_segment)
            if segment is not None:
                segments.append(segment)
    if segments:
        return segments
    return [
        _Segment(
            start=(-transform.width / 2.0, 0.0),
            end=(transform.width / 2.0, 0.0),
        )
    ]


def _point_segment_distance(
    point: tuple[float, float],
    segment: _Segment,
) -> tuple[float, float]:
    ax, ay = segment.start
    bx, by = segment.end
    px, py = point
    dx = bx - ax
    dy = by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-9:
        return math.hypot(px - ax, py - ay), 0.0
    projected = ((px - ax) * dx + (py - ay) * dy) / length_sq
    clamped = max(0.0, min(1.0, projected))
    nearest_x = ax + clamped * dx
    nearest_y = ay + clamped * dy
    return math.hypot(px - nearest_x, py - nearest_y), projected


def _geometry_supports_endpoint(
    geometry: _SelectorGeometry,
    point: tuple[float, float],
    tolerance: float,
) -> bool:
    if geometry.exact_points:
        return any(
            math.hypot(candidate[0] - point[0], candidate[1] - point[1])
            <= tolerance
            for candidate in geometry.local_points
        )
    return (
        geometry.local_bounds.left - tolerance
        <= point[0]
        <= geometry.local_bounds.right + tolerance
        and geometry.local_bounds.bottom - tolerance
        <= point[1]
        <= geometry.local_bounds.top + tolerance
    )


def _segment_top_support_fraction(
    geometries: list[_SelectorGeometry],
    segment: _Segment,
    tolerance: float,
) -> float:
    exact_t_values: list[float] = []
    for geometry in geometries:
        if not geometry.exact_points:
            continue
        for point in geometry.local_points:
            distance, projected = _point_segment_distance(point, segment)
            if distance <= tolerance and -0.05 <= projected <= 1.05:
                exact_t_values.append(max(0.0, min(1.0, projected)))
    if exact_t_values:
        return max(exact_t_values) - min(exact_t_values)

    supported_t_values: list[float] = []
    sample_count = 9
    ax, ay = segment.start
    bx, by = segment.end
    for index in range(sample_count):
        t_value = index / (sample_count - 1)
        sample = (ax + (bx - ax) * t_value, ay + (by - ay) * t_value)
        for geometry in geometries:
            if _geometry_supports_endpoint(geometry, sample, tolerance):
                supported_t_values.append(t_value)
                break
    return len(set(supported_t_values)) / sample_count


def source_mesh_selector_ownership_error(
    selector: Mapping[str, Any],
    source_transform: Mapping[str, Any],
) -> str | None:
    """Reject source geometry that is not plausibly owned by its component."""

    raw_bounds = selector.get("selectionBounds")
    if not isinstance(raw_bounds, Mapping):
        return "has no exact selectionBounds ownership evidence"
    try:
        bounds = _bounds_from_mapping(raw_bounds)
    except TypeError:
        return "has no exact selectionBounds ownership evidence"
    except ValueError as exc:
        if str(exc) == "inverted":
            return "has inverted selectionBounds ownership evidence"
        return "has invalid selectionBounds ownership evidence"
    try:
        transform = _source_transform(source_transform)
    except (KeyError, TypeError, ValueError):
        return "has invalid selectionBounds ownership evidence"

    triangle_error = _owned_triangle_evidence_error(selector)
    if triangle_error:
        return triangle_error

    component_span = max(transform.width, transform.height, 1.0)
    selection_span = bounds.span
    maximum_selection_span = max(32.0, component_span * 2.0)
    if selection_span > maximum_selection_span:
        return (
            f"selects a {selection_span:.2f}-unit mesh outside the "
            f"{maximum_selection_span:.2f}-unit component ownership limit"
        )

    component_center_x = transform.x
    component_center_y = transform.y
    selection_center_x = bounds.center_x
    selection_center_y = bounds.center_y
    maximum_center_distance = max(16.0, component_span * 0.9)
    center_distance = (
        (selection_center_x - component_center_x) ** 2
        + (selection_center_y - component_center_y) ** 2
    ) ** 0.5
    if center_distance > maximum_center_distance:
        return (
            f"selects geometry centered {center_distance:.2f} units from its "
            f"component, beyond the {maximum_center_distance:.2f}-unit "
            "ownership limit"
        )

    geometry = _selector_geometry(selector, bounds, transform)
    support_error = _single_selector_support_error(geometry, transform)
    if support_error:
        return support_error
    return None


def source_mesh_selector_group_ownership_error(
    selectors: list[Mapping[str, Any]],
    source_transform: Mapping[str, Any],
) -> str | None:
    """Validate aggregate selector support for a collision surface.

    The per-selector check protects generated manifests where the caller only
    has one DObj at a time.  When a caller has the full selector set, this
    helper also checks that exact selected triangles support the authored top
    face and endpoints.  If no explicit collision segments are present, the
    transform's width describes the claimed top surface.
    """

    if not selectors:
        return "has no source selectors"
    try:
        transform = _source_transform(source_transform)
    except (KeyError, TypeError, ValueError):
        return "has invalid selectionBounds ownership evidence"

    geometries: list[_SelectorGeometry] = []
    for index, selector in enumerate(selectors):
        selector_error = source_mesh_selector_ownership_error(selector, source_transform)
        if selector_error:
            return f"sourceDObjs[{index}] {selector_error}"
        try:
            bounds = _bounds_from_mapping(selector["selectionBounds"])
        except (KeyError, TypeError, ValueError):
            return f"sourceDObjs[{index}] has invalid selectionBounds ownership evidence"
        geometries.append(_selector_geometry(selector, bounds, transform))

    component_span = max(transform.width, transform.height, 1.0)
    endpoint_tolerance = max(1.5, min(8.0, component_span * 0.08))
    top_tolerance = max(1.5, min(6.0, component_span * 0.06))
    required_top_fraction = 0.34

    for segment_index, segment in enumerate(_source_segments(transform, source_transform)):
        if not any(
            _geometry_supports_endpoint(geometry, segment.start, endpoint_tolerance)
            for geometry in geometries
        ):
            return (
                f"collision segment {segment_index} has no rendered support "
                "near its first endpoint"
            )
        if not any(
            _geometry_supports_endpoint(geometry, segment.end, endpoint_tolerance)
            for geometry in geometries
        ):
            return (
                f"collision segment {segment_index} has no rendered support "
                "near its second endpoint"
            )
        top_fraction = _segment_top_support_fraction(
            geometries,
            segment,
            top_tolerance,
        )
        if top_fraction < required_top_fraction:
            return (
                f"collision segment {segment_index} has only "
                f"{top_fraction:.0%} rendered top-face support"
            )
    return None
