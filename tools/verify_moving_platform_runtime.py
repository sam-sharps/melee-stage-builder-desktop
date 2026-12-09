#!/usr/bin/env -S uv run python
"""Verify moving-platform runtime telemetry from a Dolphin harness run."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any


DEFAULT_EVENTS = Path(".runtime/control/events.jsonl")
STAGE_IDENTITY_FILTER_KEYS = (
    "stage_key",
    "internal_stage_id",
    "custom_stage_sss_slot",
    "custom_stage_dat_path",
)
STAGE_CONTEXT_EVENT_KINDS = {"match.state", "stage_runtime.state"}
PLAYER_CONTACT_FRAME_TOLERANCE = 30


def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        if isinstance(event, dict):
            events.append(event)
    return events


def _point(payload: dict[str, Any], key: str) -> tuple[float, float]:
    value = payload.get(key)
    if not isinstance(value, dict):
        raise RuntimeError(f"stage_platform.state missing {key}")
    return float(value["x"]), float(value["y"])


def _optional_int(value: int | None, label: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    if value < 0:
        raise ValueError(f"{label} must be non-negative")
    return value


def _optional_string(value: str | None, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _optional_int_sequence(value: Any, label: str) -> tuple[int, ...] | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label} must be an integer or sequence of integers")
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"{label} must contain non-negative integers")
        return (value,)
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be an integer or sequence of integers")
    result: list[int] = []
    for index, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError(f"{label}[{index}] must be an integer")
        if item < 0:
            raise ValueError(f"{label}[{index}] must be non-negative")
        result.append(item)
    return tuple(result)


def _optional_point(value: Any, label: str) -> tuple[float, float] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object with x/y")
    try:
        x = float(value["x"])
        y = float(value["y"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} must contain numeric x/y") from exc
    if not math.isfinite(x) or not math.isfinite(y):
        raise ValueError(f"{label} must contain finite x/y")
    return x, y


def _optional_point_sequence(value: Any, label: str) -> tuple[tuple[float, float], ...] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{label} must be a sequence of x/y objects")
    points: list[tuple[float, float]] = []
    for index, item in enumerate(value):
        point = _optional_point(item, f"{label}[{index}]")
        if point is None:
            raise ValueError(f"{label}[{index}] must be an x/y object")
        points.append(point)
    return tuple(points)


def _payload_point(payload: dict[str, Any], key: str) -> tuple[float, float] | None:
    value = payload.get(key)
    if not isinstance(value, dict):
        return None
    try:
        x = float(value["x"])
        y = float(value["y"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return x, y


def _points_close(
    observed: tuple[float, float],
    expected: tuple[float, float],
    tolerance: float,
) -> bool:
    return math.hypot(observed[0] - expected[0], observed[1] - expected[1]) <= tolerance


def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _payload_value_matches(payload: dict[str, Any], key: str, expected: Any) -> bool:
    observed = payload.get(key)
    if isinstance(expected, int):
        return _coerce_int(observed) == expected
    return observed == expected


def _active_filters(
    *,
    stage_key: str | None,
    internal_stage_id: int | None,
    custom_stage_sss_slot: int | None,
    custom_stage_dat_path: str | None,
    motion_index: int | None,
) -> dict[str, Any]:
    filters: dict[str, Any] = {}
    if stage_key is not None:
        filters["stage_key"] = stage_key
    if internal_stage_id is not None:
        filters["internal_stage_id"] = internal_stage_id
    if custom_stage_sss_slot is not None:
        filters["custom_stage_sss_slot"] = custom_stage_sss_slot
    if custom_stage_dat_path is not None:
        filters["custom_stage_dat_path"] = custom_stage_dat_path
    if motion_index is not None:
        filters["motion_index"] = motion_index
    return filters


def _format_filters(filters: dict[str, Any]) -> str:
    if not filters:
        return ""
    return " matching " + ", ".join(f"{key}={value!r}" for key, value in filters.items())


def _event_frame(event: dict[str, Any]) -> int | None:
    frame = event.get("frame")
    if isinstance(frame, bool) or not isinstance(frame, int):
        return None
    return frame


def _stage_contexts(events: list[dict[str, Any]]) -> list[tuple[int, int | None, dict[str, Any]]]:
    contexts: list[tuple[int, int | None, dict[str, Any]]] = []
    for index, event in enumerate(events):
        if event.get("kind") not in STAGE_CONTEXT_EVENT_KINDS:
            continue
        payload = event.get("payload")
        if isinstance(payload, dict):
            contexts.append((index, _event_frame(event), payload))
    return contexts


def _context_candidates_for_event(
    contexts: list[tuple[int, int | None, dict[str, Any]]],
    *,
    event: dict[str, Any],
    event_index: int,
) -> list[tuple[int, int | None, dict[str, Any]]]:
    frame = _event_frame(event)
    candidates: list[tuple[int, int | None, dict[str, Any]]] = []
    for context in contexts:
        context_index, context_frame, _payload = context
        if frame is not None and context_frame is not None:
            if context_frame <= frame:
                candidates.append(context)
        elif context_index <= event_index:
            candidates.append(context)
    return sorted(
        candidates,
        key=lambda context: (
            -1 if context[1] is None else context[1],
            context[0],
        ),
        reverse=True,
    )


def _matching_stage_context(
    contexts: list[tuple[int, int | None, dict[str, Any]]],
    *,
    event: dict[str, Any],
    event_index: int,
    filters: dict[str, Any],
) -> dict[str, Any] | None:
    if not filters:
        return {}
    for _context_index, _context_frame, payload in _context_candidates_for_event(
        contexts,
        event=event,
        event_index=event_index,
    ):
        mismatched = [
            key
            for key, expected in filters.items()
            if key in payload and not _payload_value_matches(payload, key, expected)
        ]
        if mismatched:
            return None
        if all(
            key in payload and _payload_value_matches(payload, key, expected)
            for key, expected in filters.items()
        ):
            return payload
    return None


def _event_matches_filters(
    event: dict[str, Any],
    *,
    event_index: int,
    contexts: list[tuple[int, int | None, dict[str, Any]]],
    identity_filters: dict[str, Any],
    motion_index: int | None,
) -> tuple[bool, dict[str, Any] | None]:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return False, None
    if motion_index is not None:
        if not _payload_value_matches(payload, "motion_index", motion_index):
            return False, None

    remaining_identity_filters = dict(identity_filters)
    for key, expected in identity_filters.items():
        if key not in payload:
            continue
        if not _payload_value_matches(payload, key, expected):
            return False, None
        remaining_identity_filters.pop(key)

    context = _matching_stage_context(
        contexts,
        event=event,
        event_index=event_index,
        filters=remaining_identity_filters,
    )
    if remaining_identity_filters and context is None:
        return False, None
    return True, context


def _compact_identity(payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    return {key: payload[key] for key in STAGE_IDENTITY_FILTER_KEYS if key in payload}


def verify_events(
    events: list[dict[str, Any]],
    *,
    min_rows: int = 8,
    min_span: float | None = None,
    max_length_spread: float = 0.5,
    expected_line_ids: tuple[int, ...] | list[int] | int | None = None,
    expected_joint_index: int | None = None,
    expected_length: float | None = None,
    length_tolerance: float = 0.75,
    max_y_spread: float = 0.25,
    min_y_span: float = 0.0,
    min_delta: float = 0.2,
    min_path_points: int = 0,
    path_visit_tolerance: float = 8.0,
    expected_path_points: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = None,
    path_definition_tolerance: float = 0.05,
    expected_authored_start: dict[str, Any] | None = None,
    expected_authored_end: dict[str, Any] | None = None,
    authored_point_tolerance: float = 0.05,
    require_player_contact: bool = True,
    require_bidirectional_axis: str = "x",
    expected_material: int | None = None,
    expected_period: int | None = None,
    expected_phase: int | None = None,
    stage_key: str | None = None,
    internal_stage_id: int | None = None,
    custom_stage_sss_slot: int | None = None,
    custom_stage_dat_path: str | None = None,
    motion_index: int | None = None,
) -> dict[str, Any]:
    if require_bidirectional_axis not in {"x", "y", "either"}:
        raise ValueError("require_bidirectional_axis must be x, y, or either")
    if expected_length is not None:
        if not math.isfinite(expected_length) or expected_length < 0.0:
            raise ValueError("expected_length must be a non-negative finite number")
    if not math.isfinite(length_tolerance) or length_tolerance < 0.0:
        raise ValueError("length_tolerance must be a non-negative finite number")
    if not math.isfinite(path_definition_tolerance) or path_definition_tolerance < 0.0:
        raise ValueError("path_definition_tolerance must be a non-negative finite number")
    if not math.isfinite(authored_point_tolerance) or authored_point_tolerance < 0.0:
        raise ValueError("authored_point_tolerance must be a non-negative finite number")
    expected_line_ids = _optional_int_sequence(expected_line_ids, "expected_line_ids")
    expected_joint_index = _optional_int(expected_joint_index, "expected_joint_index")
    expected_material = _optional_int(expected_material, "expected_material")
    expected_period = _optional_int(expected_period, "expected_period")
    expected_phase = _optional_int(expected_phase, "expected_phase")
    expected_path_points = _optional_point_sequence(expected_path_points, "expected_path_points")
    expected_authored_start_point = _optional_point(expected_authored_start, "expected_authored_start")
    expected_authored_end_point = _optional_point(expected_authored_end, "expected_authored_end")
    stage_key = _optional_string(stage_key, "stage_key")
    internal_stage_id = _optional_int(internal_stage_id, "internal_stage_id")
    custom_stage_sss_slot = _optional_int(custom_stage_sss_slot, "custom_stage_sss_slot")
    custom_stage_dat_path = _optional_string(custom_stage_dat_path, "custom_stage_dat_path")
    motion_index = _optional_int(motion_index, "motion_index")
    identity_filters = {
        key: value
        for key, value in {
            "stage_key": stage_key,
            "internal_stage_id": internal_stage_id,
            "custom_stage_sss_slot": custom_stage_sss_slot,
            "custom_stage_dat_path": custom_stage_dat_path,
        }.items()
        if value is not None
    }
    active_filters = _active_filters(
        stage_key=stage_key,
        internal_stage_id=internal_stage_id,
        custom_stage_sss_slot=custom_stage_sss_slot,
        custom_stage_dat_path=custom_stage_dat_path,
        motion_index=motion_index,
    )
    contexts = _stage_contexts(events)
    unfiltered_platform_rows = [
        (index, event)
        for index, event in enumerate(events)
        if event.get("kind") == "stage_platform.state"
    ]
    platform_rows: list[dict[str, Any]] = []
    matched_contexts: list[dict[str, Any]] = []
    for index, event in unfiltered_platform_rows:
        matched, context = _event_matches_filters(
            event,
            event_index=index,
            contexts=contexts,
            identity_filters=identity_filters,
            motion_index=motion_index,
        )
        if matched:
            platform_rows.append(event)
            if context:
                matched_contexts.append(context)
    if len(platform_rows) < min_rows:
        filter_text = _format_filters(active_filters)
        suffix = (
            f" ({len(unfiltered_platform_rows)} unfiltered)"
            if active_filters
            else ""
        )
        raise RuntimeError(
            f"expected at least {min_rows} stage_platform.state rows{filter_text}, "
            f"got {len(platform_rows)}{suffix}"
        )

    centers: list[tuple[float, float]] = []
    deltas: list[tuple[float, float]] = []
    lengths: list[float] = []
    line_ids: set[int] = set()
    motion_indices: set[int] = set()
    joint_indices: set[int] = set()
    materials: set[int] = set()
    observed_path_points: list[tuple[float, float]] = []
    periods: set[int] = set()
    phases: set[int] = set()
    platform_frames = [
        frame for event in platform_rows if (frame := _event_frame(event)) is not None
    ]
    for event in platform_rows:
        payload = event.get("payload")
        if not isinstance(payload, dict):
            raise RuntimeError("stage_platform.state event has no payload object")
        v0 = _point(payload, "v0")
        v1 = _point(payload, "v1")
        center = _point(payload, "center")
        delta = _point(payload, "delta")
        centers.append(center)
        deltas.append(delta)
        lengths.append(math.hypot(v1[0] - v0[0], v1[1] - v0[1]))
        line_id = _coerce_int(payload.get("line_id"))
        if line_id is None:
            raise RuntimeError("stage_platform.state missing integer line_id")
        line_ids.add(line_id)
        joint_index = _coerce_int(payload.get("joint_index"))
        if joint_index is not None:
            joint_indices.add(joint_index)
        elif expected_joint_index is not None:
            raise RuntimeError("stage_platform.state missing integer joint_index")
        map_lo_flags = _coerce_int(payload.get("map_lo_flags"))
        if map_lo_flags is not None:
            materials.add(map_lo_flags & 0xFF)
        elif expected_material is not None:
            raise RuntimeError("stage_platform.state missing integer map_lo_flags")
        period = _coerce_int(payload.get("period"))
        if period is not None:
            periods.add(period)
        elif expected_period is not None:
            raise RuntimeError("stage_platform.state missing integer period")
        phase = _coerce_int(payload.get("phase"))
        if phase is not None:
            phases.add(phase)
        elif expected_phase is not None:
            raise RuntimeError("stage_platform.state missing integer phase")
        if expected_authored_start_point is not None:
            observed = _payload_point(payload, "authored_start")
            if observed is None:
                raise RuntimeError("stage_platform.state missing authored_start")
            if not _points_close(
                observed,
                expected_authored_start_point,
                authored_point_tolerance,
            ):
                raise RuntimeError(
                    "moving platform authored_start mismatch: "
                    f"({observed[0]:.2f}, {observed[1]:.2f}) != "
                    f"({expected_authored_start_point[0]:.2f}, "
                    f"{expected_authored_start_point[1]:.2f})"
                )
        if expected_authored_end_point is not None:
            observed = _payload_point(payload, "authored_end")
            if observed is None:
                raise RuntimeError("stage_platform.state missing authored_end")
            if not _points_close(
                observed,
                expected_authored_end_point,
                authored_point_tolerance,
            ):
                raise RuntimeError(
                    "moving platform authored_end mismatch: "
                    f"({observed[0]:.2f}, {observed[1]:.2f}) != "
                    f"({expected_authored_end_point[0]:.2f}, "
                    f"{expected_authored_end_point[1]:.2f})"
                )
        row_motion_index = _coerce_int(payload.get("motion_index"))
        if row_motion_index is not None:
            motion_indices.add(row_motion_index)
        raw_path_points = payload.get("path_points")
        if isinstance(raw_path_points, list) and len(raw_path_points) > len(observed_path_points):
            observed_path_points = [
                (float(point["x"]), float(point["y"]))
                for point in raw_path_points
                if isinstance(point, dict) and "x" in point and "y" in point
            ]

    xs = [center[0] for center in centers]
    ys = [center[1] for center in centers]
    x_span = max(xs) - min(xs)
    y_spread = max(ys) - min(ys)
    length_spread = max(lengths) - min(lengths)
    positive_delta_x = any(delta[0] >= min_delta for delta in deltas)
    negative_delta_x = any(delta[0] <= -min_delta for delta in deltas)
    positive_delta_y = any(delta[1] >= min_delta for delta in deltas)
    negative_delta_y = any(delta[1] <= -min_delta for delta in deltas)
    positive_delta = positive_delta_x
    negative_delta = negative_delta_x
    moving_path = min_path_points > 0
    required_x_span = (
        0.0 if moving_path and min_span is None else (40.0 if min_span is None else min_span)
    )

    if x_span < required_x_span:
        raise RuntimeError(
            f"moving platform x span too small: {x_span:.2f} < {required_x_span:.2f}"
        )
    if min_y_span > 0.0 and y_spread < min_y_span:
        raise RuntimeError(f"moving platform y span too small: {y_spread:.2f} < {min_y_span:.2f}")
    if min_y_span <= 0.0 and y_spread > max_y_spread:
        raise RuntimeError(f"moving platform y drift too large: {y_spread:.2f}")
    if length_spread > max_length_spread:
        raise RuntimeError(f"moving platform length changed too much: {length_spread:.2f}")
    if expected_length is not None:
        length_min = min(lengths)
        length_max = max(lengths)
        if (
            abs(length_min - expected_length) > length_tolerance
            or abs(length_max - expected_length) > length_tolerance
        ):
            raise RuntimeError(
                "moving platform length does not match authored surface: "
                f"{length_min:.2f}..{length_max:.2f} vs "
                f"{expected_length:.2f} +/- {length_tolerance:.2f}"
            )
    if expected_material is not None and materials != {expected_material}:
        raise RuntimeError(
            f"moving platform material mismatch: {sorted(materials)} != [{expected_material}]"
        )
    if expected_line_ids is not None and tuple(sorted(line_ids)) != tuple(sorted(expected_line_ids)):
        raise RuntimeError(
            "moving platform line_ids mismatch: "
            f"{sorted(line_ids)} != {list(expected_line_ids)}"
        )
    if expected_joint_index is not None and joint_indices != {expected_joint_index}:
        raise RuntimeError(
            f"moving platform joint_index mismatch: {sorted(joint_indices)} "
            f"!= [{expected_joint_index}]"
        )
    if expected_period is not None and periods != {expected_period}:
        raise RuntimeError(
            f"moving platform period mismatch: {sorted(periods)} != [{expected_period}]"
        )
    if expected_phase is not None and phases != {expected_phase}:
        raise RuntimeError(
            f"moving platform phase mismatch: {sorted(phases)} != [{expected_phase}]"
        )
    if len(line_ids) != 1 and (motion_index is not None or len(motion_indices) <= 1):
        filter_text = _format_filters(active_filters)
        raise RuntimeError(
            "moving platform telemetry changed collision line_id"
            f"{filter_text}: {sorted(line_ids)}"
        )
    if not moving_path:
        if require_bidirectional_axis == "x":
            axis_ok = positive_delta_x and negative_delta_x
        elif require_bidirectional_axis == "y":
            axis_ok = positive_delta_y and negative_delta_y
        else:
            axis_ok = (positive_delta_x and negative_delta_x) or (
                positive_delta_y and negative_delta_y
            )
        if not axis_ok:
            raise RuntimeError(
                "moving platform did not report both positive and negative "
                f"{require_bidirectional_axis} velocity"
            )
    path_points_to_visit = (
        list(expected_path_points)
        if expected_path_points is not None
        else observed_path_points
    )
    if expected_path_points is not None:
        if len(observed_path_points) < len(expected_path_points):
            raise RuntimeError(
                f"expected runtime to report {len(expected_path_points)} authored path "
                f"points, got {len(observed_path_points)}"
            )
        for index, expected_point in enumerate(expected_path_points):
            observed_point = observed_path_points[index]
            if not _points_close(observed_point, expected_point, path_definition_tolerance):
                raise RuntimeError(
                    "moving platform authored path point mismatch at index "
                    f"{index}: ({observed_point[0]:.2f}, {observed_point[1]:.2f}) "
                    f"!= ({expected_point[0]:.2f}, {expected_point[1]:.2f})"
                )
        min_path_points = max(min_path_points, len(expected_path_points))
    if min_path_points > 0:
        if len(path_points_to_visit) < min_path_points:
            raise RuntimeError(
                "expected at least "
                f"{min_path_points} authored path points, got {len(path_points_to_visit)}"
            )
        for point in path_points_to_visit[:min_path_points]:
            nearest = min(math.hypot(center[0] - point[0], center[1] - point[1]) for center in centers)
            if nearest > path_visit_tolerance:
                raise RuntimeError(
                    "moving platform did not visit authored path point "
                    f"({point[0]:.2f}, {point[1]:.2f}); nearest {nearest:.2f}"
                )

    player_contacts: list[dict[str, Any]] = []
    if require_player_contact:
        def player_contact_moved(payload: dict[str, Any]) -> bool:
            pos_delta = payload.get("pos_delta")
            if not isinstance(pos_delta, dict):
                return False
            delta_x = abs(float(pos_delta.get("x", 0.0)))
            delta_y = abs(float(pos_delta.get("y", 0.0)))
            if moving_path or require_bidirectional_axis == "either":
                return delta_x >= min_delta or delta_y >= min_delta
            if require_bidirectional_axis == "y":
                return delta_y >= min_delta
            return delta_x >= min_delta

        for event_index, event in enumerate(events):
            if event.get("kind") != "player.state":
                continue
            player_frame = _event_frame(event)
            if player_frame is not None and platform_frames:
                if (
                    player_frame < min(platform_frames)
                    or player_frame > max(platform_frames) + PLAYER_CONTACT_FRAME_TOLERANCE
                ):
                    continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            if identity_filters:
                matched, _context = _event_matches_filters(
                    event,
                    event_index=event_index,
                    contexts=contexts,
                    identity_filters=identity_filters,
                    motion_index=None,
                )
                if not matched:
                    continue
            if int(payload.get("floor_index", -1)) not in line_ids:
                continue
            if not player_contact_moved(payload):
                continue
            player_contacts.append(payload)
        if not player_contacts:
            raise RuntimeError("no player.state row showed a fighter being carried by the moving floor")

    return {
        "stage_platform_rows": len(platform_rows),
        "line_ids": sorted(line_ids),
        "motion_indices": sorted(motion_indices),
        "joint_indices": sorted(joint_indices),
        "x_span": round(x_span, 4),
        "y_spread": round(y_spread, 4),
        "path_point_count": len(path_points_to_visit),
        "observed_path_point_count": len(observed_path_points),
        "expected_path_point_count": 0 if expected_path_points is None else len(expected_path_points),
        "length_min": round(min(lengths), 4),
        "length_max": round(max(lengths), 4),
        "length_spread": round(length_spread, 4),
        "expected_line_ids": None if expected_line_ids is None else list(expected_line_ids),
        "expected_joint_index": expected_joint_index,
        "expected_length": None if expected_length is None else round(expected_length, 4),
        "length_tolerance": round(length_tolerance, 4),
        "material_values": sorted(materials),
        "expected_material": expected_material,
        "period_values": sorted(periods),
        "expected_period": expected_period,
        "phase_values": sorted(phases),
        "expected_phase": expected_phase,
        "positive_delta": positive_delta,
        "negative_delta": negative_delta,
        "positive_delta_x": positive_delta_x,
        "negative_delta_x": negative_delta_x,
        "positive_delta_y": positive_delta_y,
        "negative_delta_y": negative_delta_y,
        "required_bidirectional_axis": require_bidirectional_axis,
        "player_contact_rows": len(player_contacts),
        "filters": active_filters,
        "matched_stage_context": _compact_identity(
            matched_contexts[-1] if matched_contexts else None
        ),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--no-player-contact", action="store_true")
    parser.add_argument("--min-rows", type=int, default=8)
    parser.add_argument("--min-span", type=float)
    parser.add_argument("--max-length-spread", type=float, default=0.5)
    parser.add_argument("--expected-line-id", action="append", type=int, dest="expected_line_ids")
    parser.add_argument("--expected-joint-index", type=int)
    parser.add_argument("--expected-length", type=float)
    parser.add_argument("--length-tolerance", type=float, default=0.75)
    parser.add_argument("--max-y-spread", type=float, default=0.25)
    parser.add_argument("--min-y-span", type=float, default=0.0)
    parser.add_argument("--min-delta", type=float, default=0.2)
    parser.add_argument("--min-path-points", type=int, default=0)
    parser.add_argument("--path-visit-tolerance", type=float, default=8.0)
    parser.add_argument("--require-bidirectional-axis", choices=["x", "y", "either"], default="x")
    parser.add_argument("--stage-key")
    parser.add_argument("--internal-stage-id", type=int)
    parser.add_argument("--custom-stage-sss-slot", type=int)
    parser.add_argument("--custom-stage-dat-path")
    parser.add_argument("--motion-index", type=int)
    parser.add_argument("--expected-material", type=int)
    parser.add_argument("--expected-period", type=int)
    parser.add_argument("--expected-phase", type=int)
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    report = verify_events(
        load_events(args.events),
        min_rows=args.min_rows,
        min_span=args.min_span,
        max_length_spread=args.max_length_spread,
        expected_line_ids=args.expected_line_ids,
        expected_joint_index=args.expected_joint_index,
        expected_length=args.expected_length,
        length_tolerance=args.length_tolerance,
        max_y_spread=args.max_y_spread,
        min_y_span=args.min_y_span,
        min_delta=args.min_delta,
        min_path_points=args.min_path_points,
        path_visit_tolerance=args.path_visit_tolerance,
        require_player_contact=not args.no_player_contact,
        require_bidirectional_axis=args.require_bidirectional_axis,
        stage_key=args.stage_key,
        internal_stage_id=args.internal_stage_id,
        custom_stage_sss_slot=args.custom_stage_sss_slot,
        custom_stage_dat_path=args.custom_stage_dat_path,
        motion_index=args.motion_index,
        expected_material=args.expected_material,
        expected_period=args.expected_period,
        expected_phase=args.expected_phase,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(
            "moving platform ok: "
            f"rows={report['stage_platform_rows']} "
            f"span={report['x_span']} "
            f"length={report['length_min']}..{report['length_max']} "
            f"player_contacts={report['player_contact_rows']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
