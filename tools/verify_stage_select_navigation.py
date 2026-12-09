#!/usr/bin/env -S uv run python
"""Verify custom stage-select navigation telemetry from a Dolphin harness run."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


DEFAULT_EVENTS = Path(".runtime/control/events.jsonl")
NONFINITE_JSON_TOKEN = re.compile(
    r"(?P<prefix>[:\[,]\s*)-?(?:nan|inf|infinity)(?P<suffix>\s*[,}\]])",
    re.IGNORECASE,
)


def parse_event_line(line: str) -> dict[str, Any] | None:
    try:
        event = json.loads(line)
    except json.JSONDecodeError:
        sanitized = NONFINITE_JSON_TOKEN.sub(r"\g<prefix>null\g<suffix>", line)
        event = json.loads(sanitized)
    return event if isinstance(event, dict) else None


def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = parse_event_line(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        if event is not None:
            events.append(event)
    return events


def parse_slot_path(value: str) -> list[int]:
    slots: list[int] = []
    for raw in value.split(","):
        raw = raw.strip()
        if not raw:
            continue
        slots.append(int(raw, 0))
    if not slots:
        raise argparse.ArgumentTypeError("slot path must contain at least one slot")
    return slots


def parse_visible_slots(value: str) -> tuple[int, ...]:
    slots = parse_slot_path(value)
    if len(set(slots)) != len(slots):
        raise argparse.ArgumentTypeError("visible slots must be unique")
    return tuple(slots)


def _payload(event: dict[str, Any]) -> dict[str, Any] | None:
    payload = event.get("payload")
    return payload if isinstance(payload, dict) else None


def stage_select_events(
    events: list[dict[str, Any]], *, menu_key: str = "training_sss"
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "stage_select.state":
            continue
        payload = _payload(event)
        if payload is None or payload.get("menu_key") != menu_key:
            continue
        rows.append(event)
    return rows


def compressed_slot_path(rows: list[dict[str, Any]]) -> list[int]:
    path: list[int] = []
    for event in rows:
        payload = _payload(event)
        if payload is None or not isinstance(payload.get("slot_index"), int):
            continue
        slot = int(payload["slot_index"])
        if (
            payload.get("custom_stage_hover_sss_slot") != slot
            or payload.get("selection_state") != "stage_hover"
            or payload.get("slot_kind") != "stage"
            or payload.get("ready") is not True
            or payload.get("lockout") != 0
        ):
            continue
        if not path or path[-1] != slot:
            path.append(slot)
    return path


def _contains_subsequence(observed: list[int], expected: list[int]) -> bool:
    if not expected:
        return True
    index = 0
    for slot in observed:
        if slot == expected[index]:
            index += 1
            if index == len(expected):
                return True
    return False


def _matching_hover_rows(
    rows: list[dict[str, Any]],
    slot: int,
    *,
    visible_count: int | None = None,
    normalized_visible_slots: tuple[int, ...] | None = None,
) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for event in rows:
        payload = _payload(event)
        if payload is None:
            continue
        if payload.get("slot_index") != slot:
            continue
        if payload.get("custom_stage_hover_sss_slot") != slot:
            continue
        if payload.get("selection_state") != "stage_hover":
            continue
        if payload.get("slot_kind") != "stage":
            continue
        if payload.get("ready") is not True:
            continue
        if payload.get("lockout") != 0:
            continue
        if payload.get("confirm") != 0:
            continue
        if payload.get("start") != 0:
            continue
        if payload.get("scene_pending_raw") != 0:
            continue
        if payload.get("selection_committed") is True:
            continue
        if visible_count is not None and payload.get("custom_stage_visible_slot_count") != visible_count:
            continue
        if normalized_visible_slots is not None:
            if slot not in normalized_visible_slots:
                continue
            visibility = payload.get("slot_visibility_raw")
            if isinstance(visibility, int) and visibility < 2:
                continue
        matched.append(event)
    return matched


def verify_events(
    events: list[dict[str, Any]],
    *,
    expected_path: list[int],
    exact_path: bool = False,
    visible_count: int | None = None,
    visible_slots: tuple[int, ...] | list[int] | set[int] | None = None,
    selected_slot: int | None = None,
    dat_path: str | None = None,
    expected_stage_select_load_id: int | None = None,
    expected_internal_stage_id: int | None = None,
    expected_stage_key: str | None = None,
    require_stage_identity_latched: bool = False,
    min_match_rows: int | None = None,
    min_player_rows: int | None = None,
    required_player_ports: set[int] | None = None,
    require_normal_hover: bool = False,
    menu_key: str = "training_sss",
    match_scene_key: str | None = None,
) -> dict[str, Any]:
    rows = stage_select_events(events, menu_key=menu_key)
    if not rows:
        raise RuntimeError(f"no stage_select.state rows found for menu_key={menu_key!r}")
    if match_scene_key is None:
        match_scene_key = "vs_match" if menu_key == "vs_sss" else "training_match"

    match_rows: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "match.state":
            continue
        payload = _payload(event)
        if payload is None:
            continue
        if selected_slot is not None and payload.get("custom_stage_sss_slot") != selected_slot:
            continue
        if dat_path is not None and payload.get("custom_stage_dat_path") != dat_path:
            continue
        if payload.get("scene_key") != match_scene_key:
            continue
        if payload.get("scene_pending") not in (None, 0):
            continue
        if require_stage_identity_latched and payload.get("stage_identity_latched") is not True:
            continue
        if (
            expected_stage_select_load_id is not None
            and payload.get("stage_select_load_id") != expected_stage_select_load_id
        ):
            continue
        if (
            expected_internal_stage_id is not None
            and payload.get("internal_stage_id") != expected_internal_stage_id
        ):
            continue
        if expected_stage_key is not None and payload.get("stage_key") != expected_stage_key:
            continue
        match_rows.append(event)

    first_match_frame = match_rows[0].get("frame") if match_rows else None
    proof_rows = rows
    if isinstance(first_match_frame, int):
        proof_rows = [
            event
            for event in rows
            if isinstance(event.get("frame"), int) and event["frame"] < first_match_frame
        ]

    def matching_committed_rows(source_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        matched: list[dict[str, Any]] = []
        if selected_slot is None:
            return matched
        for event in source_rows:
            payload = _payload(event)
            if payload is None:
                continue
            if payload.get("custom_stage_selected_sss_slot") != selected_slot:
                continue
            if payload.get("selection_committed") is not True:
                continue
            if dat_path is not None and payload.get("custom_stage_dat_path") != dat_path:
                continue
            if (
                expected_stage_select_load_id is not None
                and payload.get("stage_select_load_id") != expected_stage_select_load_id
            ):
                continue
            if (
                expected_internal_stage_id is not None
                and payload.get("internal_stage_id") != expected_internal_stage_id
            ):
                continue
            if expected_stage_key is not None and payload.get("stage_key") != expected_stage_key:
                continue
            matched.append(event)
        return matched

    if selected_slot is not None and match_rows and not matching_committed_rows(proof_rows):
        all_committed_rows = matching_committed_rows(rows)
        if all_committed_rows:
            raise RuntimeError(
                "first matched match.state row occurs before committed stage-select row: "
                f"match frame {first_match_frame}, commit frame {all_committed_rows[0].get('frame')}"
            )

    path = compressed_slot_path(proof_rows)
    if exact_path:
        if path != expected_path:
            raise RuntimeError(f"slot path mismatch: observed {path}, expected {expected_path}")
    elif not _contains_subsequence(path, expected_path):
        raise RuntimeError(
            f"slot path {path} does not contain expected sequence {expected_path}"
        )

    normalized_visible_slots: tuple[int, ...] | None = None
    if visible_slots is not None:
        normalized_visible_slots = tuple(sorted({int(slot) for slot in visible_slots}))
        invalid_path_slots = [slot for slot in path if slot not in normalized_visible_slots]
        if invalid_path_slots:
            raise RuntimeError(
                f"slot path contains hidden slot(s): {invalid_path_slots}; "
                f"visible slots are {list(normalized_visible_slots)}"
            )
        if selected_slot is not None and selected_slot not in normalized_visible_slots:
            raise RuntimeError(
                f"selected slot {selected_slot} is not in visible slots "
                f"{list(normalized_visible_slots)}"
            )

    visible_rows = proof_rows
    if visible_count is not None:
        visible_rows = [
            event
            for event in proof_rows
            if (_payload(event) or {}).get("custom_stage_visible_slot_count") == visible_count
        ]
        if not visible_rows:
            raise RuntimeError(f"no stage_select.state row reported visible count {visible_count}")

    hover_proof_frames_by_slot: dict[int, list[int | None]] = {}
    if require_normal_hover:
        for slot in expected_path:
            hover_rows = _matching_hover_rows(
                proof_rows,
                slot,
                visible_count=visible_count,
                normalized_visible_slots=normalized_visible_slots,
            )
            if not hover_rows:
                raise RuntimeError(
                    "no normal hover proof row matched slot "
                    f"{slot}: expected slot_index/custom_stage_hover_sss_slot={slot}, "
                    "selection_state='stage_hover', slot_kind='stage', ready=true, "
                    "lockout=0, confirm=0, start=0, scene_pending_raw=0"
                )
            hover_proof_frames_by_slot[slot] = [
                event.get("frame") if isinstance(event.get("frame"), int) else None
                for event in hover_rows
            ]

    committed_rows: list[dict[str, Any]] = []
    if selected_slot is not None:
        committed_rows = matching_committed_rows(proof_rows)
        if not committed_rows:
            raise RuntimeError(
                f"no committed stage-select row matched selected slot {selected_slot}"
            )

    dat_rows: list[dict[str, Any]] = []
    if dat_path is not None:
        for event in proof_rows:
            payload = _payload(event)
            if payload is not None and payload.get("custom_stage_dat_path") == dat_path:
                dat_rows.append(event)
        if not dat_rows:
            raise RuntimeError(f"no stage-select row reported DAT path {dat_path!r}")

    if selected_slot is not None and not match_rows:
        raise RuntimeError(f"no match.state rows latched selected slot {selected_slot}")
    if min_match_rows is not None and len(match_rows) < min_match_rows:
        raise RuntimeError(
            f"match.state row count {len(match_rows)} is below required {min_match_rows}"
        )
    previous_local_frame: int | None = None
    for event in match_rows:
        payload = _payload(event) or {}
        local_frame = payload.get("match_local_frame")
        if not isinstance(local_frame, int):
            continue
        if previous_local_frame is not None and local_frame < previous_local_frame:
            raise RuntimeError(
                "match_local_frame went backwards: "
                f"{local_frame} after {previous_local_frame}"
            )
        previous_local_frame = local_frame

    player_rows: list[dict[str, Any]] = []
    player_ports: set[int] = set()
    if min_player_rows is not None or required_player_ports:
        if not match_rows:
            raise RuntimeError("cannot verify player.state rows without a matched match.state window")
        first_match_frame = match_rows[0].get("frame")
        last_match_frame = match_rows[-1].get("frame")
        for event in events:
            if event.get("kind") != "player.state":
                continue
            frame = event.get("frame")
            if (
                isinstance(first_match_frame, int)
                and isinstance(frame, int)
                and frame < first_match_frame
            ):
                continue
            if (
                isinstance(last_match_frame, int)
                and isinstance(frame, int)
                and frame > last_match_frame
            ):
                continue
            payload = _payload(event)
            if payload is None:
                continue
            if not payload.get("fighter_data_ptr"):
                continue
            player_rows.append(event)
            port = payload.get("port")
            if isinstance(port, int):
                player_ports.add(port)
        if min_player_rows is not None and len(player_rows) < min_player_rows:
            raise RuntimeError(
                f"player.state row count {len(player_rows)} is below required {min_player_rows}"
            )
        if required_player_ports:
            missing_ports = sorted(required_player_ports - player_ports)
            if missing_ports:
                raise RuntimeError(
                    f"player.state rows missing required port(s): {missing_ports}"
                )

    return {
        "stage_select_rows": len(rows),
        "stage_select_proof_rows": len(proof_rows),
        "slot_path": path,
        "expected_path": expected_path,
        "exact_path": exact_path,
        "normal_hover_required": require_normal_hover,
        "normal_hover_rows": {
            str(slot): len(frames)
            for slot, frames in hover_proof_frames_by_slot.items()
        },
        "normal_hover_frames": {
            str(slot): frames
            for slot, frames in hover_proof_frames_by_slot.items()
        },
        "visible_count": visible_count,
        "visible_slots": list(normalized_visible_slots) if normalized_visible_slots is not None else None,
        "visible_rows": len(visible_rows),
        "selected_slot": selected_slot,
        "committed_rows": len(committed_rows),
        "dat_path": dat_path,
        "dat_rows": len(dat_rows),
        "expected_stage_select_load_id": expected_stage_select_load_id,
        "expected_internal_stage_id": expected_internal_stage_id,
        "expected_stage_key": expected_stage_key,
        "stage_identity_latched_required": require_stage_identity_latched,
        "match_scene_key": match_scene_key,
        "match_rows": len(match_rows),
        "match_first_frame": match_rows[0].get("frame") if match_rows else None,
        "player_rows": len(player_rows),
        "player_ports": sorted(player_ports),
        "min_player_rows": min_player_rows,
        "required_player_ports": sorted(required_player_ports or set()),
        "match_last_frame": match_rows[-1].get("frame") if match_rows else None,
        "match_first_local_frame": (
            (_payload(match_rows[0]) or {}).get("match_local_frame")
            if match_rows
            else None
        ),
        "match_last_local_frame": (
            (_payload(match_rows[-1]) or {}).get("match_local_frame")
            if match_rows
            else None
        ),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, default=DEFAULT_EVENTS)
    parser.add_argument("--expect-path", type=parse_slot_path, required=True)
    parser.add_argument("--exact-path", action="store_true")
    parser.add_argument("--visible-count", type=int)
    parser.add_argument("--visible-slots", type=parse_visible_slots)
    parser.add_argument("--selected-slot", type=int)
    parser.add_argument("--dat-path")
    parser.add_argument("--stage-select-load-id", type=int)
    parser.add_argument("--internal-stage-id", type=int)
    parser.add_argument("--stage-key")
    parser.add_argument("--require-stage-identity-latched", action="store_true")
    parser.add_argument("--require-normal-hover", action="store_true")
    parser.add_argument("--min-match-rows", type=int)
    parser.add_argument("--min-player-rows", type=int)
    parser.add_argument(
        "--require-player-port",
        type=int,
        action="append",
        default=[],
        help="Require at least one player.state row for this port in the matched match window.",
    )
    parser.add_argument("--menu-key", default="training_sss")
    parser.add_argument("--match-scene-key")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    report = verify_events(
        load_events(args.events),
        expected_path=args.expect_path,
        exact_path=args.exact_path,
        visible_count=args.visible_count,
        visible_slots=args.visible_slots,
        selected_slot=args.selected_slot,
        dat_path=args.dat_path,
        expected_stage_select_load_id=args.stage_select_load_id,
        expected_internal_stage_id=args.internal_stage_id,
        expected_stage_key=args.stage_key,
        require_stage_identity_latched=args.require_stage_identity_latched,
        min_match_rows=args.min_match_rows,
        min_player_rows=args.min_player_rows,
        required_player_ports=set(args.require_player_port),
        require_normal_hover=args.require_normal_hover,
        menu_key=args.menu_key,
        match_scene_key=args.match_scene_key,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(
            "stage select navigation ok: "
            f"path={report['slot_path']} "
            f"selected={report['selected_slot']} "
            f"match_rows={report['match_rows']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
