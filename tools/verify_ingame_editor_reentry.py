#!/usr/bin/env -S uv run python
"""Verify that stock pause followed by Y+B preserves the retained editor runtime."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


EVENT_KIND = "stage_editor.state"
SCHEMA = "melee.stage_editor.state/v7"
REENTRY_MATCH = 1
REENTRY_MISMATCH = 2
START_BUTTON = 1 << 12
EDITOR_ENTRY_CHORD = (1 << 11) | (1 << 9)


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


def _parse_fingerprint(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            return None
    return None


def _true(value: Any) -> bool:
    return value is True or value == 1


def verify_events(
    events: list[dict[str, Any]],
    *,
    minimum_reentry_count: int = 1,
    minimum_clone_count: int = 0,
    require_stock_pause: bool = False,
) -> dict[str, Any]:
    rows = [
        event["payload"]
        for event in events
        if event.get("kind") == EVENT_KIND
        and isinstance(event.get("payload"), dict)
    ]
    failures: list[str] = []
    negative_stock_pause_mode = (
        minimum_reentry_count == 0 and require_stock_pause
    )
    mismatches = [
        row for row in rows if row.get("reentry_preserved") == REENTRY_MISMATCH
    ]
    proof_rows: list[tuple[int, dict[str, Any]]] = []
    for index, row in enumerate(rows):
        observed = _parse_fingerprint(row.get("runtime_fingerprint"))
        expected = _parse_fingerprint(row.get("reentry_expected_fingerprint"))
        # The telemetry field names are retained for compatibility; they now
        # describe the explicit Y+B edge accepted from stock pause.
        trigger_before = _parse_fingerprint(
            row.get("last_start_trigger_before_consume")
        )
        trigger_after = _parse_fingerprint(
            row.get("last_start_trigger_after_consume")
        )
        stock_pause_seen = any(
            prior.get("state") == 5
            and prior.get("reentry_count", 0) == row.get("reentry_count", 0) - 1
            and prior.get("stock_start_pass_through_count", 0) > 0
            and _true(prior.get("stock_pause_probe_ready"))
            and prior.get("stock_pause_timer", 0) > 0
            and isinstance(prior.get("stock_pauser"), int)
            and prior.get("stock_pauser", -1) >= 0
            for prior in rows[:index]
        )
        if (
            row.get("schema") == SCHEMA
            and row.get("reentry_count", 0) >= minimum_reentry_count
            and row.get("reentry_preserved") == REENTRY_MATCH
            and _true(row.get("session_retained"))
            and observed is not None
            and observed != 0
            and observed == expected
            and row.get("start_intercept_count", 0)
            >= minimum_reentry_count
            and trigger_before is not None
            and trigger_before & EDITOR_ENTRY_CHORD
            and not trigger_before & START_BUTTON
            and trigger_after == 0
            and stock_pause_seen
        ):
            proof_rows.append((index, row))
    if not rows:
        failures.append("no stage_editor.state telemetry was emitted")
    if mismatches:
        failures.append("the runtime fingerprint changed during gameplay re-entry")
    if minimum_reentry_count > 0 and not proof_rows:
        failures.append(
            "no retained-session row proved equal runtime fingerprints and "
            "a consumed Y+B edge after observed stock pause for "
            f"{minimum_reentry_count} re-entry"
        )

    clone_proof_count = 0
    teardown_proof_count = 0
    stock_pause_proof_count = 0
    if negative_stock_pause_mode:
        unexpected_reentry_rows = [
            row
            for row in rows
            if row.get("reentry_count", 0) > 0
            or row.get("start_intercept_count", 0) > 0
        ]
        if unexpected_reentry_rows:
            failures.append(
                "a non-editable stage accepted the editor chord or entered the editor"
            )
        stock_pause_proof_count = sum(
            1
            for row in rows
            if row.get("stock_start_pass_through_count", 0) > 0
            and _true(row.get("stock_pause_probe_ready"))
            and row.get("stock_pause_timer", 0) > 0
            and isinstance(row.get("stock_pauser"), int)
            and row.get("stock_pauser", -1) >= 0
        )
    if minimum_clone_count > 0 and proof_rows:
        for proof_index, proof in proof_rows:
            playing_candidates = [
                (index, row)
                for index, row in enumerate(rows[:proof_index])
                if row.get("state") == 5
                and _true(row.get("session_retained"))
                and row.get("clone_wrapper_live_count", 0)
                >= minimum_clone_count
            ]
            if not playing_candidates:
                continue
            playing_index, playing = playing_candidates[-1]
            live_count = playing["clone_wrapper_live_count"]
            ownership_held = (
                proof.get("clone_wrapper_live_count") == live_count
                and proof.get("clone_wrapper_create_count")
                == playing.get("clone_wrapper_create_count")
                and proof.get("clone_wrapper_destroy_count")
                == playing.get("clone_wrapper_destroy_count")
                and proof.get("clone_slot_release_count")
                == playing.get("clone_slot_release_count")
            )
            if not ownership_held:
                continue
            clone_proof_count += 1
            reset_rows = [
                row
                for row in rows[proof_index + 1 :]
                if row.get("state") == 0
                and row.get("clone_wrapper_live_count") == 0
                and row.get("reset_released_clone_count") == live_count
                and _true(row.get("clone_teardown_balanced"))
                and row.get("clone_wrapper_destroy_count", 0)
                - playing.get("clone_wrapper_destroy_count", 0)
                == live_count
                and row.get("clone_slot_release_count", 0)
                - playing.get("clone_slot_release_count", 0)
                == live_count
            ]
            if reset_rows:
                teardown_proof_count += 1
            if require_stock_pause:
                baseline_pass_count = proof.get(
                    "stock_start_pass_through_count", 0
                )
                stock_rows = [
                    row
                    for row in rows[proof_index + 1 :]
                    if row.get("stock_start_pass_through_count", 0)
                    > baseline_pass_count
                    and _true(row.get("stock_pause_probe_ready"))
                    and row.get("stock_pause_timer", 0) > 0
                ]
                if stock_rows:
                    stock_pause_proof_count += 1
            break
        if clone_proof_count == 0:
            failures.append(
                "no edit -> play -> stock pause -> Y+B sequence retained clone "
                "wrapper and slot ownership without release or duplication"
            )
        if teardown_proof_count == 0:
            failures.append(
                "no later reset proved one balanced wrapper destroy and slot "
                "release for every retained clone"
            )
    if require_stock_pause and stock_pause_proof_count == 0:
        failures.append(
            "no vanilla/non-meta START was passed through and observed by the "
            "stock pause timer with a valid pausing controller"
        )
    return {
        "ok": not failures,
        "schema": "melee.stage_editor.reentry_verification/v2",
        "state_event_count": len(rows),
        "proof_event_count": len(proof_rows),
        "clone_ownership_proof_count": clone_proof_count,
        "clone_teardown_proof_count": teardown_proof_count,
        "stock_pause_proof_count": stock_pause_proof_count,
        "mismatch_event_count": len(mismatches),
        "maximum_reentry_count": max(
            (
                row.get("reentry_count", 0)
                for row in rows
                if isinstance(row.get("reentry_count"), int)
            ),
            default=0,
        ),
        "failures": failures,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path, help="Dolphin events.jsonl")
    parser.add_argument("--minimum-reentry-count", type=int, default=1)
    parser.add_argument("--minimum-clone-count", type=int, default=0)
    parser.add_argument("--require-stock-pause", action="store_true")
    parser.add_argument("--output", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = verify_events(
            load_events(args.events),
            minimum_reentry_count=args.minimum_reentry_count,
            minimum_clone_count=args.minimum_clone_count,
            require_stock_pause=args.require_stock_pause,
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
