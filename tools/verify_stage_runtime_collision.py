#!/usr/bin/env -S uv run python
"""Verify live stage collision topology emitted by the Dolphin harness."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


SIGNATURE_KEYS = (
    "schema",
    "algorithm",
    "hash",
    "vertex_count",
    "line_count",
    "joint_count",
    "floor_start",
    "floor_count",
    "ceiling_start",
    "ceiling_count",
    "right_wall_start",
    "right_wall_count",
    "left_wall_start",
    "left_wall_count",
    "dynamic_start",
    "dynamic_count",
)

COUNT_FIELDS = (
    "floor_count",
    "ceiling_count",
    "right_wall_count",
    "left_wall_count",
    "dynamic_count",
)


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


def signature_identity(signature: Any) -> dict[str, Any]:
    if not isinstance(signature, dict):
        return {}
    return {key: signature.get(key) for key in SIGNATURE_KEYS if key in signature}


def payload_matches_filters(payload: dict[str, Any], filters: dict[str, Any]) -> bool:
    for key, expected in filters.items():
        if expected is None:
            continue
        if payload.get(key) != expected:
            return False
    return True


def compact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "frame": payload.get("frame"),
        "match_local_frame": payload.get("match_local_frame"),
        "custom_stage_sss_slot": payload.get("custom_stage_sss_slot"),
        "custom_stage_dat_path": payload.get("custom_stage_dat_path"),
        "stage_select_load_id": payload.get("stage_select_load_id"),
        "internal_stage_id": payload.get("internal_stage_id"),
        "stage_key": payload.get("stage_key"),
        "stage_identity_latched": payload.get("stage_identity_latched"),
        "collision_signature": signature_identity(payload.get("collision_signature")),
    }


def verify_events(
    events: list[dict[str, Any]],
    *,
    expected_signature: dict[str, Any],
    scene_key: str | None = None,
    custom_stage_sss_slot: int | None = None,
    custom_stage_dat_path: str | None = None,
    stage_select_load_id: int | None = None,
    internal_stage_id: int | None = None,
    stage_key: str | None = None,
    require_stage_identity_latched: bool = False,
    min_rows: int = 1,
    require_signature_stable: bool = False,
    min_floor_count: int | None = None,
    min_ceiling_count: int | None = None,
    min_left_wall_count: int | None = None,
    min_right_wall_count: int | None = None,
    min_dynamic_count: int | None = None,
) -> dict[str, Any]:
    expected = signature_identity(expected_signature)
    filters: dict[str, Any] = {
        "scene_key": scene_key,
        "custom_stage_sss_slot": custom_stage_sss_slot,
        "custom_stage_dat_path": custom_stage_dat_path,
        "stage_select_load_id": stage_select_load_id,
        "internal_stage_id": internal_stage_id,
        "stage_key": stage_key,
    }
    if require_stage_identity_latched:
        filters["stage_identity_latched"] = True

    candidates: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "stage_runtime.state":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        row = {"frame": event.get("frame"), **payload}
        if payload_matches_filters(row, filters):
            candidates.append(row)

    failures: list[str] = []
    if len(candidates) < min_rows:
        failures.append(
            f"matching stage_runtime.state rows {len(candidates)} < required {min_rows}"
        )

    observed_payload = candidates[0] if candidates else None
    observed_signature = (
        signature_identity(observed_payload.get("collision_signature"))
        if observed_payload is not None
        else {}
    )

    if not expected:
        failures.append("expected collision signature is empty")
    elif observed_payload is not None:
        for key, expected_value in expected.items():
            actual_value = observed_signature.get(key)
            if actual_value != expected_value:
                failures.append(
                    f"collision_signature.{key} {actual_value!r} != expected {expected_value!r}"
                )

    minimums = {
        "floor_count": min_floor_count,
        "ceiling_count": min_ceiling_count,
        "left_wall_count": min_left_wall_count,
        "right_wall_count": min_right_wall_count,
        "dynamic_count": min_dynamic_count,
    }
    for key, minimum in minimums.items():
        if minimum is None:
            continue
        value = observed_signature.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
            failures.append(f"collision_signature.{key} {value!r} < required {minimum}")

    unstable_rows: list[dict[str, Any]] = []
    if require_signature_stable and observed_signature:
        for row in candidates[1:]:
            row_signature = signature_identity(row.get("collision_signature"))
            if row_signature != observed_signature:
                unstable_rows.append(compact_payload(row))
        if unstable_rows:
            failures.append(
                f"{len(unstable_rows)} stage_runtime.state row(s) changed collision_signature"
            )

    return {
        "schema": "melee.stage_runtime_collision_report/v1",
        "ok": not failures,
        "filters": {key: value for key, value in filters.items() if value is not None},
        "expected": expected,
        "observed": compact_payload(observed_payload) if observed_payload is not None else None,
        "matching_rows": len(candidates),
        "min_rows": min_rows,
        "require_signature_stable": require_signature_stable,
        "unstable_rows": unstable_rows[:10],
        "failures": failures,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--expected-signature", type=Path, required=True)
    parser.add_argument("--custom-stage-sss-slot", type=int)
    parser.add_argument("--custom-stage-dat-path")
    parser.add_argument("--stage-select-load-id", type=int)
    parser.add_argument("--internal-stage-id", type=int)
    parser.add_argument("--stage-key")
    parser.add_argument("--require-stage-identity-latched", action="store_true")
    args = parser.parse_args()

    signature = json.loads(args.expected_signature.read_text())
    report = verify_events(
        load_events(args.events),
        expected_signature=signature,
        custom_stage_sss_slot=args.custom_stage_sss_slot,
        custom_stage_dat_path=args.custom_stage_dat_path,
        stage_select_load_id=args.stage_select_load_id,
        internal_stage_id=args.internal_stage_id,
        stage_key=args.stage_key,
        require_stage_identity_latched=args.require_stage_identity_latched,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
