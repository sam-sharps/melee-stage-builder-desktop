#!/usr/bin/env -S uv run python
"""Verify pending-Y editor freeze telemetry from the Dolphin harness."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


EVENT_KIND = "stage_editor.freeze"
SCHEMA = "melee.stage_editor.freeze/v1"
PENDING_EVENT_KIND = "stage_editor.pending_freeze"
PENDING_SCHEMA = "melee.stage_editor.pending_freeze/v1"


def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        if isinstance(value, dict):
            events.append(value)
    return events


def _freeze_payloads(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != EVENT_KIND:
            continue
        payload = event.get("payload")
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


def _pending_freeze_payloads(
    events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != PENDING_EVENT_KIND:
            continue
        payload = event.get("payload")
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


def _event_frame(event: dict[str, Any]) -> int | None:
    frame = event.get("frame")
    return frame if isinstance(frame, int) and not isinstance(frame, bool) else None


def _payload(event: dict[str, Any]) -> dict[str, Any] | None:
    payload = event.get("payload")
    return payload if isinstance(payload, dict) else None


def verify_events(
    events: list[dict[str, Any]],
    *,
    min_observed_frames: int = 2,
    require_final_event: bool = True,
    max_request_frames_before_freeze: int = 180,
    max_match_frames_before_freeze: int | None = None,
) -> dict[str, Any]:
    payloads = _freeze_payloads(events)
    pending_payloads = _pending_freeze_payloads(events)
    failures: list[str] = []
    if not payloads:
        failures.append("no stage_editor.freeze telemetry was emitted")
        return {
            "ok": False,
            "schema": "melee.stage_editor.freeze_verification/v1",
            "failures": failures,
            "event_count": 0,
        }

    active = [payload for payload in payloads if payload.get("active") is True]
    completed = [payload for payload in payloads if payload.get("active") is False]
    invalid_schema = [
        payload for payload in payloads if payload.get("schema") != SCHEMA
    ]
    invariant_failures = [
        payload for payload in payloads if payload.get("invariant_holds") is not True
    ]
    proof_rows = [
        payload
        for payload in active
        if payload.get("entry_source") == "stage_select_y"
        and payload.get("proof_ready") is True
        and payload.get("probes_ready_from_start") is True
        and isinstance(payload.get("observed_frames"), int)
        and payload["observed_frames"] >= min_observed_frames
        and payload.get("timer", {}).get("probe_ready") is True
        and payload.get("timer", {}).get("stable") is True
        and payload.get("meta_motion", {}).get("probe_ready") is True
        and payload.get("meta_motion", {}).get("stable") is True
        and payload.get("fighters", {}).get("count", 0) > 0
        and payload.get("fighters", {}).get("stable") is True
    ]
    acquired_pending = [
        payload
        for payload in pending_payloads
        if payload.get("acquired") is True
    ]
    pending_proof = acquired_pending[0] if acquired_pending else None
    pending_latency = (
        pending_proof.get("request_to_pause_frames")
        if pending_proof is not None
        else None
    )
    editor_entries = [
        event
        for event in events
        if event.get("kind") == "stage_select.editor_entry"
        and (_payload(event) or {}).get("last_y_editable") is True
        and isinstance((_payload(event) or {}).get("request_count"), int)
        and (_payload(event) or {})["request_count"] > 0
        and _event_frame(event) is not None
    ]
    editor_entry = editor_entries[0] if editor_entries else None
    editor_entry_frame = _event_frame(editor_entry) if editor_entry else None
    match_events = [
        event
        for event in events
        if event.get("kind") == "match.state"
        and (_payload(event) or {}).get("scene_key") == "vs_match"
        and isinstance((_payload(event) or {}).get("match_local_frame"), int)
        and _event_frame(event) is not None
        and (
            editor_entry_frame is None
            or _event_frame(event) >= editor_entry_frame
        )
    ]
    first_match = match_events[0] if match_events else None
    first_match_frame = _event_frame(first_match) if first_match else None
    freeze_start_frames = [
        payload["start_frame"]
        for payload in active
        if isinstance(payload.get("start_frame"), int)
        and not isinstance(payload.get("start_frame"), bool)
    ]
    freeze_start_frame = min(freeze_start_frames) if freeze_start_frames else None
    freeze_match = next(
        (
            event
            for event in match_events
            if freeze_start_frame is not None
            and _event_frame(event) >= freeze_start_frame
        ),
        None,
    )
    freeze_match_local_frame = (
        (_payload(freeze_match) or {}).get("match_local_frame")
        if freeze_match is not None
        else None
    )
    if invalid_schema:
        failures.append("freeze telemetry used an unsupported schema")
    if any(
        payload.get("schema") != PENDING_SCHEMA
        for payload in pending_payloads
    ):
        failures.append("pending-freeze telemetry used an unsupported schema")
    if not pending_payloads:
        failures.append("no pending-Y freeze telemetry was emitted")
    elif len(acquired_pending) != 1:
        failures.append(
            "pending-Y freeze telemetry did not report exactly one acquired pause"
        )
    if pending_proof is not None:
        if pending_proof.get("proof_ready") is not True:
            failures.append(
                "pending-Y freeze did not observe timer, fighter, and "
                "meta-motion probes before pause acquisition"
            )
        if pending_proof.get("invariant_holds") is not True:
            failures.append(
                "timer, fighter state, or meta-motion advanced before "
                "the editor acquired its pause"
            )
        if (
            not isinstance(pending_latency, int)
            or isinstance(pending_latency, bool)
        ):
            failures.append(
                "pending-Y freeze did not report request-to-pause latency"
            )
        elif pending_latency > max_request_frames_before_freeze:
            failures.append(
                "stage-select Y pause was acquired "
                f"{pending_latency} frames after the request, later than "
                f"the allowed {max_request_frames_before_freeze} frames"
            )
        observed_probe_frames = pending_proof.get(
            "observed_probe_frames"
        )
        if (
            not isinstance(observed_probe_frames, int)
            or isinstance(observed_probe_frames, bool)
            or observed_probe_frames < min_observed_frames
        ):
            failures.append(
                "pending-Y freeze did not observe stable pre-pause state "
                f"for at least {min_observed_frames} frames"
            )
    if invariant_failures:
        failures.append(
            "timer, fighter coordinates, or meta-motion advanced while freeze was active"
        )
    if not active:
        failures.append("freeze telemetry never became active")
    if not proof_rows:
        failures.append(
            "no active freeze row had every probe ready from the first frozen "
            "frame and proved stable timer, fighter coordinates, and meta-motion "
            f"for at least {min_observed_frames} observations"
        )
    if editor_entry is None:
        failures.append("no editable stage-select Y request was observed")
    if first_match is None:
        failures.append("no VS match start followed the editable Y request")
    if freeze_start_frame is None:
        failures.append("freeze telemetry did not report a start frame")
    if freeze_match_local_frame is None:
        failures.append("freeze start could not be correlated with a VS match frame")
    elif (
        max_match_frames_before_freeze is not None
        and freeze_match_local_frame > max_match_frames_before_freeze
    ):
        failures.append(
            "stage-select Y freeze began at match-local frame "
            f"{freeze_match_local_frame}, later than allowed frame "
            f"{max_match_frames_before_freeze}"
        )
    if require_final_event and not completed:
        failures.append("freeze telemetry did not emit an inactive completion row")
    if completed and not any(
        payload.get("proof_ready") is True
        and payload.get("invariant_holds") is True
        for payload in completed
    ):
        failures.append("freeze completion row did not retain the successful proof")

    return {
        "ok": not failures,
        "schema": "melee.stage_editor.freeze_verification/v1",
        "event_count": len(payloads),
        "pending_freeze_event_count": len(pending_payloads),
        "pending_freeze_request_frame": (
            pending_proof.get("request_frame")
            if pending_proof is not None
            else None
        ),
        "pending_freeze_probe_start_frame": (
            pending_proof.get("probe_start_frame")
            if pending_proof is not None
            else None
        ),
        "pending_freeze_observed_probe_frames": (
            pending_proof.get("observed_probe_frames")
            if pending_proof is not None
            else None
        ),
        "pending_freeze_invariant_holds": (
            pending_proof.get("invariant_holds")
            if pending_proof is not None
            else None
        ),
        "request_to_pause_frames": pending_latency,
        "max_request_frames_before_freeze": (
            max_request_frames_before_freeze
        ),
        "active_event_count": len(active),
        "completion_event_count": len(completed),
        "proof_event_count": len(proof_rows),
        "max_observed_frames": max(
            (
                payload.get("observed_frames", 0)
                for payload in active
                if isinstance(payload.get("observed_frames"), int)
            ),
            default=0,
        ),
        "editor_entry_frame": editor_entry_frame,
        "first_match_frame": first_match_frame,
        "freeze_start_frame": freeze_start_frame,
        "freeze_match_local_frame": freeze_match_local_frame,
        "max_match_frames_before_freeze": max_match_frames_before_freeze,
        "failures": failures,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path, help="Dolphin events.jsonl")
    parser.add_argument("--min-observed-frames", type=int, default=2)
    parser.add_argument(
        "--max-request-frames-before-freeze",
        type=int,
        default=180,
    )
    parser.add_argument(
        "--max-match-frames-before-freeze",
        type=int,
        help="Legacy scene-frame threshold; prefer request latency and state invariants.",
    )
    parser.add_argument("--allow-missing-final-event", action="store_true")
    parser.add_argument("--output", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = verify_events(
            load_events(args.events),
            min_observed_frames=args.min_observed_frames,
            require_final_event=not args.allow_missing_final_event,
            max_request_frames_before_freeze=(
                args.max_request_frames_before_freeze
            ),
            max_match_frames_before_freeze=args.max_match_frames_before_freeze,
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
