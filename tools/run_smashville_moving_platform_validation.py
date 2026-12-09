#!/usr/bin/env -S uv run python
"""Validate Beyond Melee Smashville's moving platform from Dolphin telemetry.

This is intentionally stricter than the generic match catalog. It only passes
when telemetry proves the MxDt-backed Smashville stage identity, source-platform
motion, Fox contact/carry, and visual/collision alignment.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    from tools import dolphin_agent
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import dolphin_agent  # type: ignore


ROOT = Path(__file__).resolve().parents[1]
REPORT_SCHEMA = "melee.smashville_moving_platform_validation/v1"
DEFAULT_STAGE_SELECTOR = "beyond_melee_smashville"
DEFAULT_STAGE_NAME = "Smashville"
DEFAULT_SOURCE_STAGE_FILENAME = "/GrSv.dat"
DEFAULT_DESCRIPTOR_SOURCE_FILENAME = "/MxDtBM.dat"
DEFAULT_EXTERNAL_STAGE_ID = "beyond_melee_smashville"
DEFAULT_EXTERNAL_KIND = 10
DEFAULT_SOURCE_INTERNAL_STAGE_ID = 72
DEFAULT_LOAD_ID = 28
DEFAULT_MAP_GOBJ_COUNT = 3
DEFAULT_MAP_CALLBACK_COUNT = 4
DEFAULT_MOVING_COLLISION_COUNT = 0
FOX_CHARACTER_KIND = 2


@dataclass(frozen=True)
class SmashvilleTarget:
    selector: str = DEFAULT_STAGE_SELECTOR
    name: str = DEFAULT_STAGE_NAME
    external_stage_id: str = DEFAULT_EXTERNAL_STAGE_ID
    external_kind: int = DEFAULT_EXTERNAL_KIND
    source_internal_stage_id: int = DEFAULT_SOURCE_INTERNAL_STAGE_ID
    source_stage_filename: str = DEFAULT_SOURCE_STAGE_FILENAME
    descriptor_source_filename: str = DEFAULT_DESCRIPTOR_SOURCE_FILENAME
    map_gobj_count: int = DEFAULT_MAP_GOBJ_COUNT
    map_callback_count: int = DEFAULT_MAP_CALLBACK_COUNT
    moving_collision_count: int = DEFAULT_MOVING_COLLISION_COUNT
    slot_index: int | None = None
    load_id: int | None = DEFAULT_LOAD_ID
    host_stage_id: int | None = None
    custom_dat_path: str | None = DEFAULT_SOURCE_STAGE_FILENAME
    slug: str | None = None


@dataclass(frozen=True)
class ValidationOptions:
    min_platform_rows: int = 8
    required_x_span: float = 60.0
    max_y_span: float = 8.0
    min_delta: float = 0.05
    visual_alignment_tolerance: float = 2.0
    visual_surface_y_tolerance: float = 3.0
    min_visual_alignment_rows: int = 4
    min_player_contact_rows: int = 3
    min_player_contact_span_frames: int = 30
    required_player_x_span: float = 8.0
    player_contact_frame_tolerance: int = 90
    player_min_delta: float = 0.02
    motion_index: int | None = None
    expected_line_id: int | None = None
    require_teleport_action: str | None = "drop_fox_to_smashville_platform"


def slug(value: object, fallback: str = "stage") -> str:
    text = str(value or fallback).strip().lower()
    out: list[str] = []
    separator = False
    for char in text:
        if char.isalnum():
            out.append(char)
            separator = False
        elif not separator:
            out.append("_")
            separator = True
    return "".join(out).strip("_") or fallback


def normalize_iso_path(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return "/" + value.lstrip("/")


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text().splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no}: invalid JSONL event") from exc
        if not isinstance(event, dict):
            raise ValueError(f"{path}:{line_no}: JSONL event must be an object")
        events.append(event)
    return events


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def _visual_archive_build(manifest: dict[str, Any]) -> dict[str, Any]:
    raw = manifest.get("visual_archive_build", manifest)
    if not isinstance(raw, dict):
        raise ValueError("package summary has no visual_archive_build object")
    return raw


def _stage_matches(raw: dict[str, Any], selector: str) -> bool:
    candidates = {
        str(raw.get("slot_index", "")),
        str(raw.get("stage_name", "")),
        str(raw.get("stage_slug", "")),
        str(raw.get("external_stage_id", "")),
        slug(raw.get("stage_name")),
        slug(raw.get("stage_slug")),
        slug(raw.get("external_stage_id")),
    }
    wanted = {selector, slug(selector)}
    return bool(candidates & wanted)


def target_from_manifest(manifest: dict[str, Any], selector: str) -> SmashvilleTarget:
    build = _visual_archive_build(manifest)
    raw_stages = build.get("stages")
    if not isinstance(raw_stages, list):
        raise ValueError("package summary visual_archive_build.stages must be a list")
    matches = [stage for stage in raw_stages if isinstance(stage, dict) and _stage_matches(stage, selector)]
    if not matches:
        raise ValueError(f"package summary contains no stage matching {selector!r}")
    if len(matches) > 1:
        raise ValueError(f"package summary contains multiple stages matching {selector!r}")
    stage = matches[0]
    runtime_descriptor = stage.get("runtime_descriptor")
    if not isinstance(runtime_descriptor, dict):
        raise ValueError(
            f"stage {selector!r} does not have an MxDt runtime_descriptor"
        )
    external_stage_id = str(stage.get("external_stage_id") or "")
    if external_stage_id != DEFAULT_EXTERNAL_STAGE_ID:
        raise ValueError(
            f"stage {selector!r} is {external_stage_id!r}, not "
            f"{DEFAULT_EXTERNAL_STAGE_ID!r}"
        )

    return SmashvilleTarget(
        selector=selector,
        name=str(stage.get("stage_name") or DEFAULT_STAGE_NAME),
        external_stage_id=external_stage_id,
        external_kind=int(stage.get("external_kind", DEFAULT_EXTERNAL_KIND)),
        source_internal_stage_id=int(
            runtime_descriptor.get(
                "source_internal_stage_id", DEFAULT_SOURCE_INTERNAL_STAGE_ID
            )
        ),
        source_stage_filename=normalize_iso_path(
            runtime_descriptor.get("source_stage_filename")
        )
        or DEFAULT_SOURCE_STAGE_FILENAME,
        descriptor_source_filename=normalize_iso_path(
            runtime_descriptor.get("descriptor_source_filename")
        )
        or DEFAULT_DESCRIPTOR_SOURCE_FILENAME,
        map_gobj_count=int(
            runtime_descriptor.get("map_gobj_count", DEFAULT_MAP_GOBJ_COUNT)
        ),
        map_callback_count=int(
            runtime_descriptor.get("map_callback_count", DEFAULT_MAP_CALLBACK_COUNT)
        ),
        moving_collision_count=int(
            runtime_descriptor.get(
                "moving_collision_point_count", DEFAULT_MOVING_COLLISION_COUNT
            )
        ),
        slot_index=int(stage["slot_index"]),
        load_id=int(stage.get("load_id", DEFAULT_LOAD_ID)),
        host_stage_id=int(
            stage.get("runtime_stage_id", stage.get("physical_stage_id"))
        ),
        custom_dat_path=normalize_iso_path(stage.get("custom_dat_path")),
        slug=str(stage.get("stage_slug") or ""),
    )


def target_from_args(args: argparse.Namespace) -> SmashvilleTarget:
    manifest_path = args.package_summary
    if manifest_path is not None:
        return target_from_manifest(load_json(manifest_path), args.stage)
    return SmashvilleTarget(
        selector=args.stage,
        name=args.stage_name,
        external_stage_id=args.external_stage_id,
        external_kind=args.external_kind,
        source_internal_stage_id=args.source_internal_stage_id,
        source_stage_filename=normalize_iso_path(args.source_stage_filename)
        or DEFAULT_SOURCE_STAGE_FILENAME,
        descriptor_source_filename=normalize_iso_path(args.descriptor_source_filename)
        or DEFAULT_DESCRIPTOR_SOURCE_FILENAME,
        map_gobj_count=args.map_gobj_count,
        map_callback_count=args.map_callback_count,
        moving_collision_count=args.moving_collision_count,
        slot_index=args.stage_slot,
        load_id=args.load_id,
        host_stage_id=args.host_stage_id,
        custom_dat_path=normalize_iso_path(args.custom_dat_path),
    )


def _event_frame(event: dict[str, Any]) -> int | None:
    frame = event.get("frame")
    if isinstance(frame, int) and not isinstance(frame, bool):
        return frame
    return None


def _payload(event: dict[str, Any]) -> dict[str, Any] | None:
    payload = event.get("payload")
    return payload if isinstance(payload, dict) else None


def _number(value: Any, label: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{label} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite")
    return result


def _point(value: Any, label: str) -> dict[str, float]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return {
        "x": _number(value.get("x"), f"{label}.x"),
        "y": _number(value.get("y"), f"{label}.y"),
    }


def _bounds(value: Any, label: str) -> dict[str, float]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return {
        key: _number(value.get(key), f"{label}.{key}")
        for key in ("left", "right", "bottom", "top")
    }


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _pointer_present(value: Any) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"0x[0-9A-Fa-f]{8}", value))


def _identity_mismatches(
    payload: dict[str, Any],
    target: SmashvilleTarget,
) -> list[str]:
    checks: list[tuple[str, Any | None]] = [
        ("custom_stage_sss_slot", target.slot_index),
        ("internal_stage_id", target.host_stage_id),
        ("stage_select_load_id", target.load_id),
        ("custom_stage_dat_path", target.custom_dat_path),
    ]
    failures: list[str] = []
    for key, expected in checks:
        if expected is None:
            continue
        if key not in payload or payload.get(key) is None:
            failures.append(f"{key} is missing")
            continue
        if payload.get(key) != expected:
            failures.append(f"{key} {payload.get(key)!r} != {expected!r}")
    if payload.get("stage_identity_latched") is not True:
        failures.append("stage identity is missing or not latched")
    return failures


def _platform_event_matches_target(
    events: list[dict[str, Any]],
    index: int,
    payload: dict[str, Any],
    target: SmashvilleTarget,
    options: ValidationOptions,
) -> bool:
    if options.motion_index is not None:
        if payload.get("motion_index") != options.motion_index:
            return False
    if options.expected_line_id is not None:
        if payload.get("line_id") != options.expected_line_id:
            return False
    return not _identity_mismatches(payload, target)


def external_runtime_proof(
    events: list[dict[str, Any]],
    target: SmashvilleTarget,
) -> tuple[dict[str, Any] | None, list[str]]:
    payloads = [
        payload
        for event in events
        if event.get("kind") == "external_stage.runtime"
        if (payload := _payload(event)) is not None
    ]
    if not payloads:
        return None, ["external-stage runtime telemetry was not observed"]
    candidates = [
        payload
        for payload in payloads
        if payload.get("kind") == target.external_kind
    ]
    if not candidates:
        observed = sorted(
            {
                payload.get("kind")
                for payload in payloads
                if isinstance(payload.get("kind"), int)
            }
        )
        return None, [
            f"external-stage runtime kind {target.external_kind} was not "
            f"observed; got {observed}"
        ]
    proof = max(
        candidates,
        key=lambda payload: (
            int(payload.get("load_status") or 0),
            int(payload.get("ground_create_count") or 0),
        ),
    )
    failures: list[str] = []
    checks = (
        (proof.get("offsets_present") is True, "runtime offsets are unavailable"),
        (proof.get("ranges_valid") is True, "runtime telemetry ranges are invalid"),
        (proof.get("failure_reason") == 0, "runtime reported a load failure"),
        (
            isinstance(proof.get("load_status"), int)
            and int(proof["load_status"]) >= 5,
            "runtime never reached ground-requested status",
        ),
        (
            target.host_stage_id is None
            or proof.get("host_stage_id") == target.host_stage_id,
            "runtime host stage ID does not match the package",
        ),
        (_pointer_present(proof.get("archive")), "runtime stage archive is absent"),
        (_pointer_present(proof.get("host_data")), "runtime host data is absent"),
        (_pointer_present(proof.get("map_head")), "runtime map_head is absent"),
        (
            proof.get("configured_map_count") == target.map_gobj_count
            and proof.get("ground_map_count") == target.map_gobj_count,
            "MxDt source ground map count does not match",
        ),
        (
            isinstance(proof.get("ground_create_count"), int)
            and int(proof["ground_create_count"]) >= target.map_gobj_count,
            "runtime did not create every expected ground map",
        ),
    )
    failures.extend(message for ok, message in checks if not ok)

    mex = proof.get("mex")
    if not isinstance(mex, dict):
        failures.append("MxDt runtime telemetry is absent")
        return proof, failures
    mex_checks = (
        (mex.get("offsets_present") is True, "MxDt offsets are unavailable"),
        (mex.get("ranges_valid") is True, "MxDt telemetry ranges are invalid"),
        (mex.get("active") is True, "MxDt adapter was not active"),
        (
            mex.get("internal_id") == target.source_internal_stage_id,
            "MxDt source internal stage ID does not match",
        ),
        (
            mex.get("companion_path") == target.descriptor_source_filename,
            "MxDt companion path does not match",
        ),
        (
            mex.get("source_stage_filename") == target.source_stage_filename,
            "MxDt source stage filename does not match",
        ),
        (
            _pointer_present(mex.get("companion_archive")),
            "MxDt companion archive is absent",
        ),
        (_pointer_present(mex.get("mex_data")), "MxDt mexData is absent"),
        (_pointer_present(mex.get("descriptor")), "MxDt descriptor is absent"),
        (
            mex.get("map_callback_mode") in {1, 2},
            "MxDt map callback mode is unsupported",
        ),
        (
            _pointer_present(mex.get("map_callbacks")),
            "MxDt source callback table is absent",
        ),
        (
            _pointer_present(mex.get("resolved_map_callbacks")),
            "MxDt resolved callback table is absent",
        ),
        (
            mex.get("map_callback_count") == target.map_callback_count,
            "MxDt map callback count does not match",
        ),
        (
            mex.get("moving_collision_count") == target.moving_collision_count,
            "MxDt moving-collision count does not match",
        ),
        (
            mex.get("unmapped_callback") is None,
            "MxDt runtime contains an unmapped callback",
        ),
    )
    failures.extend(message for ok, message in mex_checks if not ok)
    if mex.get("map_callback_mode") == 2 and (
        mex.get("direct_callback_count") != mex.get("remapped_callback_count")
    ):
        failures.append("MxDt direct callback table was not fully remapped")
    return proof, failures


def fox_css_report(events: list[dict[str, Any]]) -> dict[str, Any]:
    matches: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "character_select.state":
            continue
        payload = _payload(event)
        ports = payload.get("ports") if payload is not None else None
        if not isinstance(ports, list):
            continue
        for port in ports:
            if not isinstance(port, dict):
                continue
            if port.get("port") != 1:
                continue
            if port.get("character_kind") == FOX_CHARACTER_KIND or port.get(
                "character_kind_key"
            ) == "fox":
                matches.append(
                    {
                        "frame": _event_frame(event),
                        "character_kind": port.get("character_kind"),
                        "character_kind_key": port.get("character_kind_key"),
                    }
                )
    return {
        "ok": bool(matches),
        "matches": matches[:5],
        "failures": [] if matches else ["CSS telemetry never showed port 1 as Fox"],
    }


def teleport_report(events: list[dict[str, Any]], action_id: str | None) -> dict[str, Any]:
    if action_id is None:
        return {"ok": True, "required_action_id": None, "matches": []}
    matches = [
        {"frame": _event_frame(event), "payload": _payload(event)}
        for event in events
        if event.get("kind") == "fighter.teleported"
        and isinstance(_payload(event), dict)
        and _payload(event).get("action_id") == action_id
    ]
    return {
        "ok": bool(matches),
        "required_action_id": action_id,
        "matches": matches[:3],
        "failures": [] if matches else [f"fighter.teleported {action_id!r} was not observed"],
    }


def _visual_alignment_report(
    rows: list[dict[str, Any]], options: ValidationOptions
) -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    alignment_rows = 0
    world_bounds_rows = 0
    external_motion_rows = 0
    missing_rows = 0
    max_center_x_error = 0.0
    max_surface_y_error = 0.0
    max_delta_x_error = 0.0
    max_delta_y_error = 0.0
    bad_rows: list[str] = []

    for index, event in enumerate(rows):
        payload = _payload(event)
        if payload is None:
            failures.append(f"platform row {index} has no payload")
            continue
        try:
            center = _point(payload.get("center"), f"platform row {index} center")
            v0 = _point(payload.get("v0"), f"platform row {index} v0")
            v1 = _point(payload.get("v1"), f"platform row {index} v1")
            visual = payload.get("visual_transform")
            if not isinstance(visual, dict):
                missing_rows += 1
                bad_rows.append(f"row {index} has no visual_transform")
                continue
            if visual.get("coordinate_space") != "stage_world":
                bad_rows.append(f"row {index} visual_transform is not in stage_world")
                continue
            signal = visual.get("signal")
            if signal == "registered_jobj_world_bounds":
                bounds = _bounds(visual.get("world_bounds"), f"row {index} world_bounds")
                world_bounds_rows += 1
                if visual.get("world_bounds_source") != "descendant_pobj_geometry":
                    bad_rows.append(
                        f"row {index} world bounds were not decoded from rendered PObj geometry"
                    )
                geometry = visual.get("world_bounds_geometry")
                if not isinstance(geometry, dict):
                    bad_rows.append(f"row {index} world_bounds_geometry is absent")
                else:
                    if int(geometry.get("vertex_count") or 0) <= 0:
                        bad_rows.append(f"row {index} decoded no rendered vertices")
                    if int(geometry.get("decode_failures") or 0) != 0:
                        bad_rows.append(f"row {index} had rendered geometry decode failures")
                    if geometry.get("truncated") is not False:
                        bad_rows.append(f"row {index} rendered geometry was truncated")
                subtree = visual.get("rendered_subtree")
                if not isinstance(subtree, dict):
                    bad_rows.append(f"row {index} rendered_subtree is absent")
                else:
                    if int(subtree.get("visible_pobj_count") or 0) <= 0:
                        bad_rows.append(f"row {index} rendered no visible PObj geometry")
                    if subtree.get("truncated") is not False:
                        bad_rows.append(f"row {index} rendered subtree was truncated")

                line_left = min(v0["x"], v1["x"])
                line_right = max(v0["x"], v1["x"])
                center_x_error = max(
                    bounds["left"] - center["x"],
                    center["x"] - bounds["right"],
                    0.0,
                )
                endpoint_error = max(
                    bounds["left"] - line_left,
                    line_right - bounds["right"],
                    0.0,
                )
                surface_y_error = abs(center["y"] - bounds["top"])
                max_center_x_error = max(max_center_x_error, center_x_error, endpoint_error)
                max_surface_y_error = max(max_surface_y_error, surface_y_error)
                if center_x_error > options.visual_alignment_tolerance:
                    bad_rows.append(
                        f"row {index} collision center x is outside visual bounds by "
                        f"{center_x_error:.3f}"
                    )
                if endpoint_error > options.visual_alignment_tolerance:
                    bad_rows.append(
                        f"row {index} collision endpoints exceed visual bounds by "
                        f"{endpoint_error:.3f}"
                    )
                if surface_y_error > options.visual_surface_y_tolerance:
                    bad_rows.append(
                        f"row {index} collision y/top visual error {surface_y_error:.3f} "
                        f"> {options.visual_surface_y_tolerance:.3f}"
                    )
                alignment_rows += 1
                continue

            if signal == "external_mxdt_jobj_motion":
                if visual.get("binding_source") != "beyond_melee_smashville_surface_01_jobj_node_7":
                    bad_rows.append(f"row {index} external visual binding source is not Smashville surface 01")
                if visual.get("source_stage_filename") != "/GrSv.dat":
                    bad_rows.append(f"row {index} external visual source DAT is not Smashville /GrSv.dat")
                if _int_or_none(visual.get("source_internal_stage_id")) != DEFAULT_SOURCE_INTERNAL_STAGE_ID:
                    bad_rows.append(f"row {index} external visual source internal id is not Smashville")
                if _int_or_none(visual.get("map_id")) != 2:
                    bad_rows.append(f"row {index} external visual map_id is not Smashville moving platform object")
                if _int_or_none(visual.get("line_id")) != _int_or_none(payload.get("line_id")):
                    bad_rows.append(f"row {index} external visual line_id does not match collision line")
                if visual.get("effective_hidden") is not False:
                    bad_rows.append(f"row {index} external visual JObj is hidden")
                subtree = visual.get("rendered_subtree")
                if not isinstance(subtree, dict):
                    bad_rows.append(f"row {index} rendered_subtree is absent")
                else:
                    if int(subtree.get("visible_node_count") or 0) <= 0:
                        bad_rows.append(f"row {index} external visual has no visible node")
                    if int(subtree.get("visible_dobj_count") or 0) <= 0:
                        bad_rows.append(f"row {index} external visual has no visible DObj")
                    if subtree.get("truncated") is not False:
                        bad_rows.append(f"row {index} external visual subtree was truncated")

                position = _point(visual.get("position"), f"row {index} external visual position")
                visual_delta = _point(visual.get("delta"), f"row {index} external visual delta")
                collision_delta = _point(payload.get("delta"), f"row {index} collision delta")
                center_x_error = abs(position["x"] - center["x"])
                surface_y_error = abs(position["y"] - center["y"])
                delta_x_error = abs(visual_delta["x"] - collision_delta["x"])
                delta_y_error = abs(visual_delta["y"] - collision_delta["y"])
                max_center_x_error = max(max_center_x_error, center_x_error)
                max_surface_y_error = max(max_surface_y_error, surface_y_error)
                max_delta_x_error = max(max_delta_x_error, delta_x_error)
                max_delta_y_error = max(max_delta_y_error, delta_y_error)
                if center_x_error > options.visual_alignment_tolerance:
                    bad_rows.append(
                        f"row {index} external visual x/collision center error "
                        f"{center_x_error:.3f} > {options.visual_alignment_tolerance:.3f}"
                    )
                if surface_y_error > options.visual_surface_y_tolerance:
                    bad_rows.append(
                        f"row {index} external visual y/collision surface error "
                        f"{surface_y_error:.3f} > {options.visual_surface_y_tolerance:.3f}"
                    )
                if delta_x_error > options.visual_alignment_tolerance:
                    bad_rows.append(
                        f"row {index} external visual/collision delta x error "
                        f"{delta_x_error:.3f} > {options.visual_alignment_tolerance:.3f}"
                    )
                if delta_y_error > options.visual_surface_y_tolerance:
                    bad_rows.append(
                        f"row {index} external visual/collision delta y error "
                        f"{delta_y_error:.3f} > {options.visual_surface_y_tolerance:.3f}"
                    )
                external_motion_rows += 1
                alignment_rows += 1
                continue

            bad_rows.append(
                f"row {index} visual_transform signal {signal!r} is not supported"
            )
        except (TypeError, ValueError) as exc:
            bad_rows.append(str(exc))

    if alignment_rows < options.min_visual_alignment_rows:
        failures.append(
            f"visual alignment rows {alignment_rows} < required "
            f"{options.min_visual_alignment_rows}"
        )
    failures.extend(bad_rows)
    return (
        {
            "ok": not failures,
            "rows": alignment_rows,
            "world_bounds_rows": world_bounds_rows,
            "external_motion_rows": external_motion_rows,
            "missing_rows": missing_rows,
            "max_center_x_error": round(max_center_x_error, 4),
            "max_surface_y_error": round(max_surface_y_error, 4),
            "max_delta_x_error": round(max_delta_x_error, 4),
            "max_delta_y_error": round(max_delta_y_error, 4),
        },
        failures,
    )


def platform_motion_report(
    events: list[dict[str, Any]],
    target: SmashvilleTarget,
    options: ValidationOptions,
) -> tuple[dict[str, Any], list[str]]:
    rows = [
        event
        for index, event in enumerate(events)
        if event.get("kind") == "stage_platform.state"
        and (payload := _payload(event)) is not None
        and _platform_event_matches_target(events, index, payload, target, options)
    ]
    failures: list[str] = []
    if len(rows) < options.min_platform_rows:
        failures.append(
            f"stage_platform.state rows {len(rows)} < required "
            f"{options.min_platform_rows}"
        )

    centers: list[dict[str, float]] = []
    deltas: list[dict[str, float]] = []
    line_ids: set[int] = set()
    frames: list[int] = []
    for index, event in enumerate(rows):
        payload = _payload(event)
        if payload is None:
            continue
        try:
            centers.append(_point(payload.get("center"), f"platform row {index} center"))
            deltas.append(_point(payload.get("delta"), f"platform row {index} delta"))
            line_id = _int_or_none(payload.get("line_id"))
            if line_id is None:
                failures.append(f"platform row {index} missing integer line_id")
            else:
                line_ids.add(line_id)
            frame = _event_frame(event)
            if frame is not None:
                frames.append(frame)
        except (TypeError, ValueError) as exc:
            failures.append(str(exc))

    x_span = 0.0
    y_span = 0.0
    positive_delta_x = False
    negative_delta_x = False
    if centers:
        xs = [point["x"] for point in centers]
        ys = [point["y"] for point in centers]
        x_span = max(xs) - min(xs)
        y_span = max(ys) - min(ys)
        if x_span < options.required_x_span:
            failures.append(
                f"platform x span {x_span:.3f} < required {options.required_x_span:.3f}"
            )
        if y_span > options.max_y_span:
            failures.append(
                f"platform y span {y_span:.3f} > allowed {options.max_y_span:.3f}"
            )
    if deltas:
        positive_delta_x = any(delta["x"] >= options.min_delta for delta in deltas)
        negative_delta_x = any(delta["x"] <= -options.min_delta for delta in deltas)
        if not (positive_delta_x and negative_delta_x):
            failures.append("platform did not report both positive and negative x velocity")
    if len(line_ids) != 1:
        failures.append(f"platform telemetry must identify exactly one moving line; got {sorted(line_ids)}")

    visual, visual_failures = _visual_alignment_report(rows, options)
    failures.extend(visual_failures)
    return (
        {
            "ok": not failures,
            "rows": len(rows),
            "line_ids": sorted(line_ids),
            "x_span": round(x_span, 4),
            "y_span": round(y_span, 4),
            "positive_delta_x": positive_delta_x,
            "negative_delta_x": negative_delta_x,
            "frame_min": min(frames) if frames else None,
            "frame_max": max(frames) if frames else None,
            "visual_alignment": visual,
        },
        failures,
    )


def player_contact_report(
    events: list[dict[str, Any]],
    line_ids: set[int],
    platform_frame_min: int | None,
    platform_frame_max: int | None,
    options: ValidationOptions,
) -> tuple[dict[str, Any], list[str]]:
    contacts: list[dict[str, Any]] = []
    moved_rows = 0
    for event in events:
        if event.get("kind") != "player.state":
            continue
        frame = _event_frame(event)
        if frame is None:
            continue
        if platform_frame_min is not None and frame < platform_frame_min - options.player_contact_frame_tolerance:
            continue
        if platform_frame_max is not None and frame > platform_frame_max + options.player_contact_frame_tolerance:
            continue
        payload = _payload(event)
        if payload is None or payload.get("port") != 1:
            continue
        if payload.get("ground_or_air_key") != "ground":
            continue
        if payload.get("floor_index") not in line_ids:
            continue
        position = payload.get("position")
        delta = payload.get("pos_delta")
        if not isinstance(position, dict) or not isinstance(delta, dict):
            continue
        try:
            x = _number(position.get("x"), "player position.x")
            y = _number(position.get("y"), "player position.y")
            dx = _number(delta.get("x"), "player pos_delta.x")
            dy = _number(delta.get("y"), "player pos_delta.y")
        except ValueError:
            continue
        moved = abs(dx) >= options.player_min_delta or abs(dy) >= options.player_min_delta
        if moved:
            moved_rows += 1
        contacts.append({"frame": frame, "x": x, "y": y, "dx": dx, "dy": dy, "moved": moved})

    failures: list[str] = []
    if len(contacts) < options.min_player_contact_rows:
        failures.append(
            f"player contact rows {len(contacts)} < required "
            f"{options.min_player_contact_rows}"
        )
    contact_span = 0
    player_x_span = 0.0
    if contacts:
        frames = [int(contact["frame"]) for contact in contacts]
        xs = [float(contact["x"]) for contact in contacts]
        contact_span = max(frames) - min(frames)
        player_x_span = max(xs) - min(xs)
        if contact_span < options.min_player_contact_span_frames:
            failures.append(
                f"player contact span {contact_span} < required "
                f"{options.min_player_contact_span_frames}"
            )
        if player_x_span < options.required_player_x_span:
            failures.append(
                f"player x span {player_x_span:.3f} < required "
                f"{options.required_player_x_span:.3f}"
            )
    if moved_rows == 0:
        failures.append("no player contact row showed carried movement")
    return (
        {
            "ok": not failures,
            "rows": len(contacts),
            "moved_rows": moved_rows,
            "contact_span_frames": contact_span,
            "player_x_span": round(player_x_span, 4),
            "sample_contacts": contacts[:5],
        },
        failures,
    )


def evaluate_events(
    events: list[dict[str, Any]],
    target: SmashvilleTarget,
    options: ValidationOptions | None = None,
) -> dict[str, Any]:
    if options is None:
        options = ValidationOptions()
    failures: list[str] = []

    runtime_proof, runtime_failures = external_runtime_proof(events, target)
    failures.extend(runtime_failures)

    css = fox_css_report(events)
    if not css["ok"]:
        failures.extend(css.get("failures", []))

    teleport = teleport_report(events, options.require_teleport_action)
    if not teleport["ok"]:
        failures.extend(teleport.get("failures", []))

    motion, motion_failures = platform_motion_report(events, target, options)
    failures.extend(motion_failures)
    line_ids = {
        line_id
        for line_id in motion.get("line_ids", [])
        if isinstance(line_id, int) and not isinstance(line_id, bool)
    }
    contact, contact_failures = player_contact_report(
        events,
        line_ids,
        motion.get("frame_min") if isinstance(motion.get("frame_min"), int) else None,
        motion.get("frame_max") if isinstance(motion.get("frame_max"), int) else None,
        options,
    )
    failures.extend(contact_failures)

    return {
        "schema": REPORT_SCHEMA,
        "ok": not failures,
        "failures": failures,
        "target": asdict(target),
        "options": asdict(options),
        "external_runtime": {
            "ok": runtime_proof is not None and not runtime_failures,
            "proof": runtime_proof,
            "failures": runtime_failures,
        },
        "fox_css": css,
        "teleport": teleport,
        "platform_motion": motion,
        "player_contact": contact,
    }


def build_scenario(
    target: SmashvilleTarget,
    *,
    output_dir: Path,
    timeout_seconds: int,
    motion_index: int | None,
    expected_line_id: int | None,
    teleport_y_offset: float,
) -> dict[str, Any]:
    if target.slot_index is None:
        raise ValueError("live run requires package summary or --stage-slot")
    prefix = f"{target.slot_index:02d}-{slug(target.name)}"
    platform_where: dict[str, Any] = {"custom_stage_sss_slot": target.slot_index}
    if motion_index is not None:
        platform_where["motion_index"] = motion_index
    if expected_line_id is not None:
        platform_where["line_id"] = expected_line_id
    return {
        "timeout_seconds": timeout_seconds,
        "description": (
            "Generated by tools/run_smashville_moving_platform_validation.py. "
            "Loads Beyond Melee Smashville, teleports P1 Fox onto the source "
            "moving platform, then leaves the match running for telemetry proof."
        ),
        "assertions": [],
        "actions": [
            {
                "id": f"open_vs_sss_{prefix}",
                "type": "guest_write",
                "at": {
                    "kind": "menu.ready",
                    "where": {"menu_key": "vs_css"},
                    "after_frames": 120,
                },
                "writes": [
                    {"symbol": "mnCharSel_804D6CF6", "value": 1, "size": 1}
                ],
            },
            {
                "id": f"select_{prefix}_slot_{target.slot_index}",
                "type": "guest_write",
                "at": {
                    "kind": "stage_select.state",
                    "where": {"menu_key": "vs_sss", "ready": True, "lockout": 0},
                    "after_frames": 90,
                },
                "writes": [
                    {
                        "symbol": "grCustomStageHarnessForceSssSlot",
                        "value": target.slot_index,
                        "size": 1,
                    }
                ],
            },
            {
                "id": "drop_fox_to_smashville_platform",
                "type": "fighter_teleport",
                "at": {
                    "kind": "stage_platform.state",
                    "where": platform_where,
                    "after_frames": 15,
                },
                "port": 1,
                "x": 0,
                "y": 70,
                "platform_line_id": 0 if expected_line_id is None else expected_line_id,
                "platform_x_offset": 0,
                "platform_y_offset": teleport_y_offset,
                "set_air": True,
                "clear_velocity": True,
            },
            {
                "id": "capture_smashville_moving_platform_contact",
                "type": "screenshot",
                "at": {
                    "kind": "fighter.teleported",
                    "where": {"action_id": "drop_fox_to_smashville_platform"},
                    "after_frames": 240,
                },
                "path": str(output_dir / "smashville-moving-platform-contact.png"),
            },
            {
                "id": "stop_after_smashville_platform_carry_window",
                "type": "stop",
                "at": {
                    "kind": "fighter.teleported",
                    "where": {"action_id": "drop_fox_to_smashville_platform"},
                    "after_frames": 2400,
                },
            },
            {
                "id": "stop_smashville_moving_platform_timeout",
                "type": "stop",
                "at": {"frame": 7600},
            },
        ],
    }


def run_dolphin_validation(
    args: argparse.Namespace,
    target: SmashvilleTarget,
    options: ValidationOptions,
) -> dict[str, Any]:
    iso = dolphin_agent.resolve_iso(ROOT, str(args.iso) if args.iso else None)
    dolphin = dolphin_agent.resolve_dolphin(
        ROOT, str(args.dolphin) if args.dolphin else None
    )
    offsets = dolphin_agent.resolve_offsets(
        iso, str(args.offsets) if args.offsets else None
    )
    scenario = build_scenario(
        target,
        output_dir=args.output_dir,
        timeout_seconds=args.timeout_seconds,
        motion_index=options.motion_index,
        expected_line_id=options.expected_line_id,
        teleport_y_offset=args.teleport_y_offset,
    )
    scenario_path = args.output_dir / "smashville_moving_platform_validation.scenario.json"
    write_json(scenario_path, scenario)

    namespace = argparse.Namespace(
        scenario=str(scenario_path),
        iso=str(iso),
        dolphin=str(dolphin),
        offsets=str(offsets) if offsets is not None else None,
        package_summary=str(args.package_summary) if args.package_summary else None,
        load_state=None,
        platform=args.platform,
        timeout=float(args.timeout_seconds),
        config=[],
    )
    captured_stdout = io.StringIO()
    with contextlib.redirect_stdout(captured_stdout):
        return_code = dolphin_agent.run_scenario(namespace)

    result_path = ROOT / ".runtime/artifacts/last_scenario_result.json"
    result = load_json(result_path) if result_path.is_file() else {}
    events_path = Path(str(result.get("events_archive_path") or ""))
    if not events_path.is_file():
        return {
            "schema": REPORT_SCHEMA,
            "ok": False,
            "failures": ["Dolphin scenario did not produce an events archive"],
            "scenario_path": str(scenario_path),
            "scenario_return_code": return_code,
            "scenario_result": result,
            "scenario_stdout": captured_stdout.getvalue()[-4000:],
        }
    report = evaluate_events(load_events(events_path), target, options)
    report["scenario_path"] = str(scenario_path)
    report["scenario_return_code"] = return_code
    report["scenario_result_path"] = str(result_path)
    report["events_archive_path"] = str(events_path)
    report["screenshot_path"] = str(
        args.output_dir / "smashville-moving-platform-contact.png"
    )
    if return_code != 0:
        report["ok"] = False
        report["failures"].append(f"dolphin_agent run-scenario returned {return_code}")
    if result.get("status") != "ok":
        report["ok"] = False
        report["failures"].append(f"scenario status is {result.get('status')!r}")
    return report


def positive_int(value: str) -> int:
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return result


def non_negative_int(value: str) -> int:
    result = int(value)
    if result < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return result


def positive_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result) or result <= 0.0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return result


def non_negative_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        raise argparse.ArgumentTypeError("must be a non-negative finite number")
    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, help="Built ISO to launch in live mode.")
    parser.add_argument(
        "--events",
        type=Path,
        help="Validate an existing Dolphin events.jsonl archive instead of launching.",
    )
    parser.add_argument(
        "--stage",
        default=DEFAULT_STAGE_SELECTOR,
        help="Stage selector ID, name, slug, or SSS slot in the package summary.",
    )
    parser.add_argument(
        "--package-summary",
        "--manifest",
        dest="package_summary",
        type=Path,
        help="Package summary/manifest for resolving the Smashville slot and identity.",
    )
    parser.add_argument("--dolphin", type=Path)
    parser.add_argument("--offsets", type=Path)
    parser.add_argument("--platform", choices=["headless", "macos"], default="headless")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / ".runtime/artifacts/smashville-moving-platform-validation",
    )
    parser.add_argument("--timeout-seconds", type=positive_int, default=120)
    parser.add_argument("--stage-name", default=DEFAULT_STAGE_NAME)
    parser.add_argument("--external-stage-id", default=DEFAULT_EXTERNAL_STAGE_ID)
    parser.add_argument("--external-kind", type=positive_int, default=DEFAULT_EXTERNAL_KIND)
    parser.add_argument(
        "--source-internal-stage-id",
        type=positive_int,
        default=DEFAULT_SOURCE_INTERNAL_STAGE_ID,
    )
    parser.add_argument(
        "--source-stage-filename",
        default=DEFAULT_SOURCE_STAGE_FILENAME,
    )
    parser.add_argument(
        "--descriptor-source-filename",
        default=DEFAULT_DESCRIPTOR_SOURCE_FILENAME,
    )
    parser.add_argument("--map-gobj-count", type=positive_int, default=DEFAULT_MAP_GOBJ_COUNT)
    parser.add_argument(
        "--map-callback-count",
        type=positive_int,
        default=DEFAULT_MAP_CALLBACK_COUNT,
    )
    parser.add_argument(
        "--moving-collision-count",
        type=non_negative_int,
        default=DEFAULT_MOVING_COLLISION_COUNT,
    )
    parser.add_argument("--stage-slot", type=non_negative_int)
    parser.add_argument("--load-id", type=non_negative_int, default=DEFAULT_LOAD_ID)
    parser.add_argument("--host-stage-id", type=positive_int)
    parser.add_argument("--custom-dat-path", default=DEFAULT_SOURCE_STAGE_FILENAME)
    parser.add_argument("--motion-index", type=non_negative_int)
    parser.add_argument("--expected-line-id", type=non_negative_int)
    parser.add_argument("--min-platform-rows", type=positive_int, default=8)
    parser.add_argument("--required-x-span", type=positive_float, default=60.0)
    parser.add_argument("--max-y-span", type=non_negative_float, default=8.0)
    parser.add_argument("--min-delta", type=non_negative_float, default=0.05)
    parser.add_argument(
        "--visual-alignment-tolerance",
        type=non_negative_float,
        default=2.0,
    )
    parser.add_argument(
        "--visual-surface-y-tolerance",
        type=non_negative_float,
        default=3.0,
    )
    parser.add_argument("--min-visual-alignment-rows", type=positive_int, default=4)
    parser.add_argument("--min-player-contact-rows", type=positive_int, default=3)
    parser.add_argument("--min-player-contact-span-frames", type=non_negative_int, default=30)
    parser.add_argument("--required-player-x-span", type=non_negative_float, default=8.0)
    parser.add_argument("--player-contact-frame-tolerance", type=non_negative_int, default=90)
    parser.add_argument("--player-min-delta", type=non_negative_float, default=0.02)
    parser.add_argument("--teleport-y-offset", type=float, default=22.0)
    parser.add_argument(
        "--no-require-teleport",
        action="store_true",
        help="Do not require the generated fighter.teleported action in archived events.",
    )
    parser.add_argument("--json", action="store_true", help="Print only the JSON report.")
    return parser.parse_args(argv)


def validation_options_from_args(args: argparse.Namespace) -> ValidationOptions:
    return ValidationOptions(
        min_platform_rows=args.min_platform_rows,
        required_x_span=args.required_x_span,
        max_y_span=args.max_y_span,
        min_delta=args.min_delta,
        visual_alignment_tolerance=args.visual_alignment_tolerance,
        visual_surface_y_tolerance=args.visual_surface_y_tolerance,
        min_visual_alignment_rows=args.min_visual_alignment_rows,
        min_player_contact_rows=args.min_player_contact_rows,
        min_player_contact_span_frames=args.min_player_contact_span_frames,
        required_player_x_span=args.required_player_x_span,
        player_contact_frame_tolerance=args.player_contact_frame_tolerance,
        player_min_delta=args.player_min_delta,
        motion_index=args.motion_index,
        expected_line_id=args.expected_line_id,
        require_teleport_action=(
            None if args.no_require_teleport else "drop_fox_to_smashville_platform"
        ),
    )


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.events is None and args.iso is None:
        raise SystemExit("either --events or --iso is required")
    args.output_dir = args.output_dir.expanduser().resolve()
    if args.package_summary is None and args.iso is not None:
        iso = dolphin_agent.resolve_iso(ROOT, str(args.iso))
        args.package_summary = dolphin_agent.auto_discover_package_summary_path(iso)
    if args.package_summary is not None:
        args.package_summary = args.package_summary.expanduser().resolve()
    target = target_from_args(args)
    options = validation_options_from_args(args)

    if args.events is not None:
        report = evaluate_events(load_events(args.events.expanduser().resolve()), target, options)
    else:
        report = run_dolphin_validation(args, target, options)

    report_path = args.output_dir / "report.json"
    write_json(report_path, report)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        status = "ok" if report["ok"] else "failed"
        print(f"Smashville moving-platform validation {status}: {report_path}")
        if not report["ok"]:
            for failure in report["failures"]:
                print(f"- {failure}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
