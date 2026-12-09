#!/usr/bin/env -S uv run python
"""Verify meta-stage package motion against Dolphin collision telemetry."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any


REPORT_SCHEMA = "melee.meta_stage_platform_motion_report/v1"
EVENT_KIND = "meta_stage.platform"
PLAYER_CONTACT_FRAME_TOLERANCE = 45


def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with path.open() as handle:
        for line_no, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                event = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSONL event") from exc
            if isinstance(event, dict):
                events.append(event)
    return events


def _payload(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        raise RuntimeError(f"{EVENT_KIND} event has no payload object")
    return payload


def _number(value: Any, label: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise RuntimeError(f"{label} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise RuntimeError(f"{label} must be finite")
    return result


def _point(value: Any, label: str) -> dict[str, float]:
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} must be an object")
    return {
        "x": _number(value.get("x"), f"{label}.x"),
        "y": _number(value.get("y"), f"{label}.y"),
    }


def _bounds(value: Any, label: str) -> dict[str, float]:
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} must be an object")
    return {
        edge: _number(value.get(edge), f"{label}.{edge}")
        for edge in ("left", "right", "bottom", "top")
    }


def _int_value(value: Any, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise RuntimeError(f"{label} must be an integer")
    return value


def _wrapper_locator(value: Any, label: str) -> dict[str, int]:
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} must be an object")
    return {
        "map_id": _int_value(value.get("map_id"), f"{label}.map_id"),
        "child_index": _int_value(
            value.get("child_index"),
            f"{label}.child_index",
        ),
    }


def _event_frame(event: dict[str, Any]) -> int | None:
    frame = event.get("frame")
    if isinstance(frame, int) and not isinstance(frame, bool):
        return frame
    return None


def _player_position(payload: dict[str, Any]) -> dict[str, float] | None:
    position = payload.get("position")
    if not isinstance(position, dict):
        return None
    try:
        return {
            "x": _number(position.get("x"), "player position.x"),
            "y": _number(position.get("y"), "player position.y"),
        }
    except RuntimeError:
        return None


def _player_delta(payload: dict[str, Any]) -> dict[str, float] | None:
    delta = payload.get("pos_delta")
    if not isinstance(delta, dict):
        return None
    try:
        return {
            "x": _number(delta.get("x"), "player pos_delta.x"),
            "y": _number(delta.get("y"), "player pos_delta.y"),
        }
    except RuntimeError:
        return None


def _close_point(
    observed: dict[str, float],
    expected: dict[str, float],
    *,
    tolerance: float,
) -> bool:
    return (
        abs(observed["x"] - expected["x"]) <= tolerance
        and abs(observed["y"] - expected["y"]) <= tolerance
    )


def verify_events(
    events: list[dict[str, Any]],
    *,
    selected_stage_index: int | None = None,
    motion_index: int | None = None,
    component_id: str | None = None,
    min_rows: int = 2,
    required_x_span: float = 1.0,
    min_y_span: float = 0.0,
    max_y_span: float | None = None,
    min_applied_count: int = 1,
    expected_authored_start: dict[str, float] | None = None,
    expected_authored_end: dict[str, float] | None = None,
    authored_tolerance: float = 0.01,
    require_visual_alignment: bool = False,
    visual_alignment_tolerance: float = 0.25,
    expected_wrapper_map_id: int | None = None,
    expected_wrapper_child_index: int | None = None,
    require_visual_world_bounds: bool = False,
    visual_bounds_tolerance: float = 0.5,
    expected_visual_pobj_count: int | None = None,
    require_player_contact: bool = False,
    player_port: int = 1,
    expected_player_character_kind: int | None = None,
    min_player_contact_rows: int = 1,
    min_player_contact_span_frames: int = 0,
    required_player_x_span: float = 0.0,
    player_contact_frame_tolerance: int = PLAYER_CONTACT_FRAME_TOLERANCE,
    player_min_delta: float = 0.05,
) -> dict[str, Any]:
    if visual_alignment_tolerance < 0:
        raise ValueError("visual_alignment_tolerance must be non-negative")
    if visual_bounds_tolerance < 0:
        raise ValueError("visual_bounds_tolerance must be non-negative")
    if expected_visual_pobj_count is not None and expected_visual_pobj_count < 0:
        raise ValueError("expected_visual_pobj_count must be non-negative")
    if (expected_wrapper_map_id is None) != (
        expected_wrapper_child_index is None
    ):
        raise ValueError(
            "expected wrapper map id and child index must be provided together"
        )
    expected_wrapper_locator = (
        {
            "map_id": expected_wrapper_map_id,
            "child_index": expected_wrapper_child_index,
        }
        if expected_wrapper_map_id is not None
        and expected_wrapper_child_index is not None
        else None
    )

    rows: list[dict[str, Any]] = []
    platform_frames: list[int] = []
    for event in events:
        if event.get("kind") != EVENT_KIND:
            continue
        payload = _payload(event)
        if selected_stage_index is not None and payload.get("selected_stage_index") != selected_stage_index:
            continue
        if motion_index is not None and payload.get("motion_index") != motion_index:
            continue
        if component_id is not None and payload.get("component_id") != component_id:
            continue
        rows.append(payload)
        frame = _event_frame(event)
        if frame is not None:
            platform_frames.append(frame)

    failures: list[str] = []
    if len(rows) < min_rows:
        failures.append(f"expected at least {min_rows} {EVENT_KIND} rows, got {len(rows)}")

    centers: list[dict[str, float]] = []
    deltas: list[dict[str, float]] = []
    applied_counts: set[int] = set()
    periods: set[int] = set()
    phases: set[int] = set()
    line_ids: set[int] = set()
    component_ids: set[str] = set()
    authored_starts: list[dict[str, float]] = []
    authored_ends: list[dict[str, float]] = []
    visual_alignment_rows = 0
    visual_missing_rows = 0
    visual_startup_missing_rows = 0
    visual_misaligned_rows = 0
    visual_max_error_x = 0.0
    visual_max_error_y = 0.0
    wrapper_locator_rows = 0
    wrapper_locator_mismatch_rows = 0
    visual_world_bounds_rows = 0
    visual_pobj_count_rows = 0

    for index, row in enumerate(rows):
        try:
            center = _point(row.get("center"), f"row {index} center")
            centers.append(center)
            deltas.append(_point(row.get("delta"), f"row {index} delta"))
            authored_start = _point(row.get("authored_start"), f"row {index} authored_start")
            authored_end = _point(row.get("authored_end"), f"row {index} authored_end")
            authored_starts.append(authored_start)
            authored_ends.append(authored_end)
            applied_count = _int_value(
                row.get("motion_applied_count"),
                f"row {index} motion_applied_count",
            )
            applied_counts.add(applied_count)
            periods.add(_int_value(row.get("period"), f"row {index} period"))
            phases.add(_int_value(row.get("phase"), f"row {index} phase"))
            primary_line = _int_value(row.get("line_id"), f"row {index} line_id")
            runtime_lines = row.get("line_ids", [primary_line])
            if not isinstance(runtime_lines, list) or not runtime_lines:
                raise RuntimeError(f"row {index} line_ids must be a nonempty list")
            runtime_lines = [_int_value(value, f"row {index} line_ids")
                             for value in runtime_lines]
            if (primary_line not in runtime_lines or len(set(runtime_lines)) != len(runtime_lines)
                    or any(value < 0 or value >= 11520 for value in runtime_lines)):
                raise RuntimeError(f"row {index} line_ids are invalid or omit line_id")
            line_ids.update(runtime_lines)
            raw_component_id = row.get("component_id")
            if isinstance(raw_component_id, str):
                component_ids.add(raw_component_id)

            if expected_wrapper_locator is not None:
                wrapper_locator = _wrapper_locator(
                    row.get("visual_wrapper_locator"),
                    f"row {index} visual_wrapper_locator",
                )
                if wrapper_locator == expected_wrapper_locator:
                    wrapper_locator_rows += 1
                else:
                    wrapper_locator_mismatch_rows += 1
                    failures.append(
                        f"row {index} wrapper locator {wrapper_locator} did not "
                        f"match {expected_wrapper_locator}"
                    )

            if require_visual_alignment:
                visual_transform = row.get("visual_transform")
                if not isinstance(visual_transform, dict):
                    visual_missing_rows += 1
                    if applied_count >= min_applied_count:
                        failures.append(f"row {index} has no runtime visual transform")
                    else:
                        visual_startup_missing_rows += 1
                else:
                    if (
                        visual_transform.get("signal")
                        != "registered_jobj_world_bounds"
                    ):
                        failures.append(
                            f"row {index} visual transform was not sampled from "
                            "the post-update JObj world matrix"
                        )
                    if visual_transform.get("coordinate_space") != "stage_world":
                        failures.append(
                            f"row {index} visual transform was not in stage world space"
                        )
                    if (
                        visual_transform.get("binding_source")
                        != "grcs_component_wrapper_locator"
                    ):
                        failures.append(
                            f"row {index} visual transform was not bound from "
                            "the GRCS component wrapper locator"
                        )
                    if expected_wrapper_locator is not None:
                        runtime_wrapper_locator = _wrapper_locator(
                            visual_transform.get("wrapper_locator"),
                            f"row {index} visual_transform.wrapper_locator",
                        )
                        if runtime_wrapper_locator != expected_wrapper_locator:
                            failures.append(
                                f"row {index} runtime wrapper locator "
                                f"{runtime_wrapper_locator} did not match "
                                f"{expected_wrapper_locator}"
                            )
                    visual_position = _point(
                        visual_transform.get("position"),
                        f"row {index} visual_transform.position",
                    )
                    error_x = abs(visual_position["x"] - center["x"])
                    error_y = abs(visual_position["y"] - center["y"])
                    visual_alignment_rows += 1
                    visual_max_error_x = max(visual_max_error_x, error_x)
                    visual_max_error_y = max(visual_max_error_y, error_y)
                    if (
                        error_x > visual_alignment_tolerance
                        or error_y > visual_alignment_tolerance
                    ):
                        visual_misaligned_rows += 1
                        failures.append(
                            f"row {index} visual/collision mismatch: "
                            f"x error {error_x:.4f}, y error {error_y:.4f}, "
                            f"tolerance {visual_alignment_tolerance:.4f}"
                        )
                    if require_visual_world_bounds:
                        world_bounds = _bounds(
                            visual_transform.get("world_bounds"),
                            f"row {index} visual_transform.world_bounds",
                        )
                        visual_world_bounds_rows += 1
                        if (
                            visual_transform.get("world_bounds_source")
                            != "descendant_pobj_geometry"
                        ):
                            failures.append(
                                f"row {index} world bounds were not decoded from "
                                "descendant PObj geometry"
                            )
                        world_bounds_geometry = visual_transform.get(
                            "world_bounds_geometry"
                        )
                        if not isinstance(world_bounds_geometry, dict):
                            raise RuntimeError(
                                f"row {index} visual_transform.world_bounds_geometry "
                                "must be an object"
                            )
                        geometry_vertex_count = _int_value(
                            world_bounds_geometry.get("vertex_count"),
                            f"row {index} world_bounds_geometry.vertex_count",
                        )
                        geometry_pobj_count = _int_value(
                            world_bounds_geometry.get("pobj_count"),
                            f"row {index} world_bounds_geometry.pobj_count",
                        )
                        geometry_decode_failures = _int_value(
                            world_bounds_geometry.get("decode_failures"),
                            f"row {index} world_bounds_geometry.decode_failures",
                        )
                        if geometry_vertex_count <= 0:
                            failures.append(
                                f"row {index} decoded no descendant PObj vertices"
                            )
                        if geometry_decode_failures != 0:
                            failures.append(
                                f"row {index} descendant PObj geometry had "
                                f"{geometry_decode_failures} decode failures"
                            )
                        if world_bounds_geometry.get("truncated") is not False:
                            failures.append(
                                f"row {index} descendant PObj geometry was truncated"
                            )
                        if (
                            expected_visual_pobj_count is not None
                            and geometry_pobj_count != expected_visual_pobj_count
                        ):
                            failures.append(
                                f"row {index} decoded geometry PObj count "
                                f"{geometry_pobj_count} != expected "
                                f"{expected_visual_pobj_count}"
                            )
                        bounds_center_x = (
                            world_bounds["left"] + world_bounds["right"]
                        ) * 0.5
                        center_error_x = abs(bounds_center_x - center["x"])
                        if center_error_x > visual_bounds_tolerance:
                            failures.append(
                                f"row {index} rendered center/collision mismatch: "
                                f"{center_error_x:.4f} > "
                                f"{visual_bounds_tolerance:.4f}"
                            )
                        if (
                            center["x"] < world_bounds["left"] - visual_bounds_tolerance
                            or center["x"] > world_bounds["right"] + visual_bounds_tolerance
                        ):
                            failures.append(
                                f"row {index} collision center x {center['x']:.4f} "
                                "was outside rendered world bounds"
                            )
                        top_error = abs(world_bounds["top"] - center["y"])
                        if top_error > visual_bounds_tolerance:
                            failures.append(
                                f"row {index} rendered top/collision mismatch: "
                                f"{top_error:.4f} > {visual_bounds_tolerance:.4f}"
                            )
                    if expected_visual_pobj_count is not None:
                        rendered_subtree = visual_transform.get("rendered_subtree")
                        if not isinstance(rendered_subtree, dict):
                            raise RuntimeError(
                                f"row {index} visual_transform.rendered_subtree "
                                "must be an object"
                            )
                        pobj_count = _int_value(
                            rendered_subtree.get("pobj_count"),
                            f"row {index} rendered_subtree.pobj_count",
                        )
                        visible_pobj_count = _int_value(
                            rendered_subtree.get("visible_pobj_count"),
                            f"row {index} rendered_subtree.visible_pobj_count",
                        )
                        visual_pobj_count_rows += 1
                        if pobj_count != expected_visual_pobj_count:
                            failures.append(
                                f"row {index} rendered PObj count {pobj_count} != "
                                f"expected {expected_visual_pobj_count}"
                            )
                        if visible_pobj_count != expected_visual_pobj_count:
                            failures.append(
                                f"row {index} visible PObj count {visible_pobj_count} != "
                                f"expected {expected_visual_pobj_count}"
                            )
        except RuntimeError as exc:
            failures.append(str(exc))

    if centers:
        x_values = [point["x"] for point in centers]
        y_values = [point["y"] for point in centers]
        x_span = max(x_values) - min(x_values)
        y_span = max(y_values) - min(y_values)
        if x_span < required_x_span:
            failures.append(f"motion x span too small: {x_span:.4f} < {required_x_span:.4f}")
        if y_span < min_y_span:
            failures.append(f"motion y span too small: {y_span:.4f} < {min_y_span:.4f}")
        if max_y_span is not None and y_span > max_y_span:
            failures.append(f"motion y span too large: {y_span:.4f} > {max_y_span:.4f}")
    else:
        x_span = 0.0
        y_span = 0.0

    if applied_counts and max(applied_counts) < min_applied_count:
        failures.append(
            f"motion_applied_count too small: max {max(applied_counts)} < {min_applied_count}"
        )
    if expected_authored_start is not None:
        if not authored_starts or not all(
            _close_point(point, expected_authored_start, tolerance=authored_tolerance)
            for point in authored_starts
        ):
            failures.append("authored_start did not match expected point")
    if expected_authored_end is not None:
        if not authored_ends or not all(
            _close_point(point, expected_authored_end, tolerance=authored_tolerance)
            for point in authored_ends
        ):
            failures.append("authored_end did not match expected point")

    nonzero_delta_rows = sum(
        1 for delta in deltas if abs(delta["x"]) > 0.0001 or abs(delta["y"]) > 0.0001
    )
    if rows and nonzero_delta_rows == 0:
        failures.append("no rows reported collision movement delta")

    player_contacts: list[dict[str, Any]] = []
    player_x_span = 0.0
    player_contact_span_frames = 0
    player_moved_rows = 0
    observed_player_character_kind = None
    if require_player_contact:
        min_platform_frame = min(platform_frames) if platform_frames else None
        max_platform_frame = max(platform_frames) if platform_frames else None
        for event in events:
            if event.get("kind") != "character_select.state":
                continue
            frame = _event_frame(event)
            if (
                frame is None
                or min_platform_frame is None
                or frame > min_platform_frame
            ):
                continue
            payload = event.get("payload")
            ports = payload.get("ports") if isinstance(payload, dict) else None
            if not isinstance(ports, list):
                continue
            for raw_port in ports:
                if (
                    isinstance(raw_port, dict)
                    and raw_port.get("port") == player_port
                    and isinstance(raw_port.get("character_kind"), int)
                    and not isinstance(raw_port.get("character_kind"), bool)
                ):
                    observed_player_character_kind = int(
                        raw_port["character_kind"]
                    )
        if (
            expected_player_character_kind is not None
            and observed_player_character_kind != expected_player_character_kind
        ):
            failures.append(
                "player character kind "
                f"{observed_player_character_kind!r} != required "
                f"{expected_player_character_kind}"
            )
        for event in events:
            if event.get("kind") != "player.state":
                continue
            frame = _event_frame(event)
            if frame is None:
                continue
            if min_platform_frame is not None and frame < min_platform_frame - player_contact_frame_tolerance:
                continue
            if max_platform_frame is not None and frame > max_platform_frame + player_contact_frame_tolerance:
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict) or payload.get("port") != player_port:
                continue
            if payload.get("ground_or_air_key") != "ground":
                continue
            if payload.get("floor_index") not in line_ids:
                continue
            position = _player_position(payload)
            if position is None:
                continue
            delta = _player_delta(payload)
            moved = (
                delta is not None
                and (abs(delta["x"]) >= player_min_delta or abs(delta["y"]) >= player_min_delta)
            )
            if moved:
                player_moved_rows += 1
            player_contacts.append(
                {
                    "frame": frame,
                    "x": position["x"],
                    "y": position["y"],
                    "moved": moved,
                    "floor_index": payload.get("floor_index"),
                }
            )

        if len(player_contacts) < min_player_contact_rows:
            failures.append(
                f"player contact rows {len(player_contacts)} < required "
                f"{min_player_contact_rows}"
            )
        if player_contacts:
            player_frames = [int(contact["frame"]) for contact in player_contacts]
            player_contact_span_frames = max(player_frames) - min(player_frames)
            player_x_values = [float(contact["x"]) for contact in player_contacts]
            player_x_span = max(player_x_values) - min(player_x_values)
            if player_contact_span_frames < min_player_contact_span_frames:
                failures.append(
                    "player contact span too small: "
                    f"{player_contact_span_frames} < {min_player_contact_span_frames}"
                )
            if player_x_span < required_player_x_span:
                failures.append(
                    f"player x span too small: {player_x_span:.4f} < "
                    f"{required_player_x_span:.4f}"
                )
            if player_moved_rows == 0:
                failures.append("no player contact row reported carried movement delta")

    return {
        "schema": REPORT_SCHEMA,
        "ok": not failures,
        "failures": failures,
        "rows": len(rows),
        "x_span": x_span,
        "y_span": y_span,
        "nonzero_delta_rows": nonzero_delta_rows,
        "applied_counts": sorted(applied_counts),
        "periods": sorted(periods),
        "phases": sorted(phases),
        "line_ids": sorted(line_ids),
        "component_ids": sorted(component_ids),
        "visual_alignment_required": require_visual_alignment,
        "visual_alignment_tolerance": visual_alignment_tolerance,
        "visual_alignment_rows": visual_alignment_rows,
        "visual_missing_rows": visual_missing_rows,
        "visual_startup_missing_rows": visual_startup_missing_rows,
        "visual_misaligned_rows": visual_misaligned_rows,
        "visual_max_error_x": visual_max_error_x,
        "visual_max_error_y": visual_max_error_y,
        "expected_wrapper_locator": expected_wrapper_locator,
        "wrapper_locator_rows": wrapper_locator_rows,
        "wrapper_locator_mismatch_rows": wrapper_locator_mismatch_rows,
        "visual_world_bounds_required": require_visual_world_bounds,
        "visual_bounds_tolerance": visual_bounds_tolerance,
        "visual_world_bounds_rows": visual_world_bounds_rows,
        "expected_visual_pobj_count": expected_visual_pobj_count,
        "visual_pobj_count_rows": visual_pobj_count_rows,
        "player_contact_rows": len(player_contacts),
        "player_contact_span_frames": player_contact_span_frames,
        "player_x_span": player_x_span,
        "player_moved_rows": player_moved_rows,
        "expected_player_character_kind": expected_player_character_kind,
        "observed_player_character_kind": observed_player_character_kind,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--selected-stage-index", type=int)
    parser.add_argument("--motion-index", type=int)
    parser.add_argument("--component-id")
    parser.add_argument("--min-rows", type=int, default=2)
    parser.add_argument("--required-x-span", type=float, default=1.0)
    parser.add_argument("--min-y-span", type=float, default=0.0)
    parser.add_argument("--max-y-span", type=float)
    parser.add_argument("--require-player-contact", action="store_true")
    parser.add_argument("--player-port", type=int, default=1)
    parser.add_argument("--min-player-contact-rows", type=int, default=1)
    parser.add_argument("--min-player-contact-span-frames", type=int, default=0)
    parser.add_argument("--required-player-x-span", type=float, default=0.0)
    parser.add_argument("--require-visual-alignment", action="store_true")
    parser.add_argument("--visual-alignment-tolerance", type=float, default=0.25)
    parser.add_argument("--expected-wrapper-map-id", type=int)
    parser.add_argument("--expected-wrapper-child-index", type=int)
    parser.add_argument("--require-visual-world-bounds", action="store_true")
    parser.add_argument("--visual-bounds-tolerance", type=float, default=0.5)
    parser.add_argument("--expected-visual-pobj-count", type=int)
    parser.add_argument(
        "--player-contact-frame-tolerance",
        type=int,
        default=PLAYER_CONTACT_FRAME_TOLERANCE,
    )
    parser.add_argument("--player-min-delta", type=float, default=0.05)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    report = verify_events(
        load_events(args.events),
        selected_stage_index=args.selected_stage_index,
        motion_index=args.motion_index,
        component_id=args.component_id,
        min_rows=args.min_rows,
        required_x_span=args.required_x_span,
        min_y_span=args.min_y_span,
        max_y_span=args.max_y_span,
        require_visual_alignment=args.require_visual_alignment,
        visual_alignment_tolerance=args.visual_alignment_tolerance,
        expected_wrapper_map_id=args.expected_wrapper_map_id,
        expected_wrapper_child_index=args.expected_wrapper_child_index,
        require_visual_world_bounds=args.require_visual_world_bounds,
        visual_bounds_tolerance=args.visual_bounds_tolerance,
        expected_visual_pobj_count=args.expected_visual_pobj_count,
        require_player_contact=args.require_player_contact,
        player_port=args.player_port,
        min_player_contact_rows=args.min_player_contact_rows,
        min_player_contact_span_frames=args.min_player_contact_span_frames,
        required_player_x_span=args.required_player_x_span,
        player_contact_frame_tolerance=args.player_contact_frame_tolerance,
        player_min_delta=args.player_min_delta,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
