#!/usr/bin/env -S uv run python
"""Check observed editor transformations at named screenshot checkpoints.

Screenshots identify times only. This verifier makes no visual-success claim:
it compares independently specified geometry, history and lifecycle properties
from Dolphin's source-linked telemetry. The images require separate inspection.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

from verify_ingame_editor_freeze import verify_events as verify_freeze
from verify_ingame_editor_reentry import verify_events as verify_reentry


TRANSFORM = (
    "selected_component_id_hash", "selected_x", "selected_y",
    "selected_rotation", "selected_scale_x", "selected_scale_y",
)
SURFACE = (
    "selected_material", "selected_traction_code", "selected_drop_through",
    "selected_left_ledge", "selected_right_ledge", "selected_techable",
)


def load_events(path: Path, run: int = 0) -> list[dict[str, Any]]:
    events = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError(f"{path}:{number}: event must be an object")
        events.append({**event, "_run": run})
    return events


def number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"expected finite numeric telemetry, got {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"nonfinite telemetry: {value!r}")
    return float(value)


def near(actual: Any, expected: Any, tolerance: float) -> bool:
    if isinstance(expected, bool) or isinstance(expected, str) or expected is None:
        return type(actual) is type(expected) and actual == expected
    return abs(number(actual) - number(expected)) <= tolerance


def world_corner(row: dict[str, Any], local: list[float]) -> tuple[float, float]:
    """Apply a conventional 2D affine transform to a known local vertex."""
    x = number(local[0]) * number(row["selected_scale_x"])
    y = number(local[1]) * number(row["selected_scale_y"])
    angle = math.radians(number(row["selected_rotation"]))
    return (
        number(row["selected_x"]) + math.cos(angle) * x - math.sin(angle) * y,
        number(row["selected_y"]) + math.sin(angle) * x + math.cos(angle) * y,
    )


def verify_events(events: list[dict[str, Any]], plan: dict[str, Any]) -> dict[str, Any]:
    failures: list[str] = []
    snapshots: dict[str, dict[str, Any]] = {}
    snapshot_frames: dict[str, int] = {}
    snapshot_runs: dict[str, int] = {}
    runtime_snapshots: dict[str, dict[str, Any]] = {}
    state_rows = [
        e for e in events if e.get("kind") == "stage_editor.state"
        and isinstance(e.get("frame"), int) and isinstance(e.get("payload"), dict)
    ]
    for name, checkpoint in plan.get("snapshots", {}).items():
        path = checkpoint["path"] if isinstance(checkpoint, dict) else checkpoint
        run = checkpoint.get("run", 0) if isinstance(checkpoint, dict) else 0
        marks = [
            e for e in events if e.get("kind") == "screenshot.saved"
            and e.get("_run", 0) == run
            and Path(str(e.get("payload", {}).get("path", ""))).name == Path(path).name
        ]
        if len(marks) != 1:
            failures.append(f"{name}: expected one saved screenshot checkpoint, found {len(marks)}")
            continue
        frame = marks[0].get("frame")
        candidates = [e for e in state_rows if e.get("_run", 0) == run
                      and isinstance(frame, int) and e["frame"] <= frame]
        if not candidates:
            failures.append(f"{name}: no editor telemetry before checkpoint")
            continue
        latest = max(candidates, key=lambda e: e["frame"])
        row = latest["payload"]
        if row.get("schema") != "melee.stage_editor.state/v7" or row.get("prototype_offsets_present") is not True:
            failures.append(f"{name}: source-linked prototype telemetry is unavailable")
        if row.get("model_error") != 0:
            failures.append(f"{name}: editor refused input with model error {row.get('model_error')}")
        snapshots[name] = row
        snapshot_frames[name] = frame
        snapshot_runs[name] = run
        runtime_rows = [e for e in events if e.get("kind") == "meta_stage.runtime"
                        and e.get("_run", 0) == run and isinstance(e.get("frame"), int)
                        and e["frame"] <= frame and isinstance(e.get("payload"), dict)]
        if runtime_rows:
            observed = max(runtime_rows, key=lambda e: e["frame"])["payload"]
            runtime_snapshots[name] = {key: observed.get(key) for key in (
                "active", "stage_info_readable", "applied_blast_zone")}
    if not plan.get("checks"):
        failures.append("no interaction checks requested")
    passed = []
    for index, check in enumerate(plan.get("checks", [])):
        label = check.get("id", f"check_{index}")
        try:
            kind = check["kind"]
            tolerance = number(check.get("tolerance", 0.02))
            if tolerance < 0:
                raise ValueError("tolerance must be nonnegative")
            if kind == "fields":
                row = snapshots[check["at"]]
                if not any(check.get(k) for k in ("equals", "minimum", "maximum")):
                    raise ValueError("field check must assert at least one value")
                for key, expected in check.get("equals", {}).items():
                    if key not in row or not near(row[key], expected, tolerance):
                        raise ValueError(f"{key}: observed {row.get(key)!r}, expected {expected!r}")
                for key, expected in check.get("minimum", {}).items():
                    if number(row[key]) < number(expected):
                        raise ValueError(f"{key}: below required minimum {expected}")
                for key, expected in check.get("maximum", {}).items():
                    if number(row[key]) > number(expected):
                        raise ValueError(f"{key}: above required maximum {expected}")
            else:
                before, after = snapshots[check["before"]], snapshots[check["after"]]
                first, second = check["before"], check["after"]
                if (snapshot_runs[second], snapshot_frames[second]) <= (snapshot_runs[first], snapshot_frames[first]):
                    raise ValueError("after checkpoint does not follow before checkpoint")
                if before.get("active_stage_id_hash") != after.get("active_stage_id_hash"):
                    raise ValueError("checkpoints belong to different stages")
                if snapshot_runs[first] != snapshot_runs[second]:
                    for key in ("active_package_version", "active_package_sha1"):
                        if key not in before or key not in after or before[key] != after[key]:
                            raise ValueError("cold runs do not use the same source package")
                if kind == "runtime_bounds":
                    runtime = runtime_snapshots[second]
                    if runtime.get("active") is not True or runtime.get("stage_info_readable") is not True:
                        raise ValueError("live engine bounds are unavailable")
                    bounds = runtime["applied_blast_zone"]
                    for key in ("left", "right", "top", "bottom"):
                        if not near(bounds[key], before[f"blast_{key}"], tolerance):
                            raise ValueError(f"live engine {key}: {bounds[key]!r}, expected saved {before[f'blast_{key}']!r}")
                elif kind == "same":
                    fields = check.get("fields", list(TRANSFORM + SURFACE))
                    if not fields:
                        raise ValueError("same check requires fields")
                    for key in fields:
                        if key not in after or key not in before or not near(after[key], before[key], tolerance):
                            raise ValueError(f"{key} changed: {before.get(key)!r} -> {after.get(key)!r}")
                elif kind == "toggle":
                    key = check["field"]
                    if before[key] not in (0, 1) or after[key] not in (0, 1) or before[key] == after[key]:
                        raise ValueError(f"{key} did not toggle a binary property")
                elif kind == "delta":
                    key = check["field"]
                    change = number(after[key]) - number(before[key])
                    if "equals" in check and not near(change, check["equals"], tolerance):
                        raise ValueError(f"{key} delta {change}, expected {check['equals']}")
                    if "minimum" in check and change < number(check["minimum"]):
                        raise ValueError(f"{key} delta {change} below {check['minimum']}")
                    if "maximum" in check and change > number(check["maximum"]):
                        raise ValueError(f"{key} delta {change} above {check['maximum']}")
                    if not any(k in check for k in ("equals", "minimum", "maximum")):
                        raise ValueError("delta check requires a bound")
                elif kind == "pinned_corner":
                    if before["selected_component_id_hash"] != after["selected_component_id_hash"]:
                        raise ValueError("pin check changed selected component")
                    a, b = world_corner(before, check["local_corner"]), world_corner(after, check["local_corner"])
                    if math.dist(a, b) > tolerance:
                        raise ValueError(f"opposite geometry corner moved {math.dist(a, b):.5f} units")
                    for row, corner in ((before, a), (after, b)):
                        if math.dist(corner, (number(row["pin_x"]), number(row["pin_y"]))) > tolerance:
                            raise ValueError("declared active pin is not the opposite geometry corner")
                elif kind == "mirror":
                    if before["selected_component_id_hash"] == after["selected_component_id_hash"]:
                        raise ValueError("mirror did not create a distinct component")
                    expected = {
                        "selected_x": 2 * number(check["axis_x"]) - number(before["selected_x"]),
                        "selected_y": before["selected_y"],
                        "selected_rotation": -number(before["selected_rotation"]),
                        "selected_scale_x": -number(before["selected_scale_x"]),
                        "selected_scale_y": before["selected_scale_y"],
                        "selected_left_ledge": before["selected_right_ledge"],
                        "selected_right_ledge": before["selected_left_ledge"],
                    }
                    for key, value in expected.items():
                        if not near(after[key], value, tolerance):
                            raise ValueError(f"mirror {key}: {after[key]!r}, expected {value!r}")
                elif kind == "bounds":
                    a = [number(before[f"blast_{k}"]) for k in ("left", "right", "bottom", "top")]
                    b = [number(after[f"blast_{k}"]) for k in ("left", "right", "bottom", "top")]
                    axis = 0 if check["dimension"] == "width" else 2
                    if check["dimension"] not in ("width", "height"):
                        raise ValueError("bounds dimension must be width or height")
                    change = (b[axis + 1] - b[axis]) - (a[axis + 1] - a[axis])
                    if change < number(check["minimum_delta"]):
                        raise ValueError(f"bounds {check['dimension']} changed only {change}")
                    if check.get("preserve_center", True) and abs(sum(b[axis:axis + 2]) - sum(a[axis:axis + 2])) > tolerance * 2:
                        raise ValueError("symmetric bounds resize moved its center")
                else:
                    raise ValueError(f"unknown check kind {kind!r}")
            passed.append(label)
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            failures.append(f"{label}: {exc}")
    editing_frames = [e for e in state_rows if e["payload"].get("state") == 3]
    if any(e["payload"].get("model_error") != 0 for e in editing_frames):
        failures.append("an editing input was refused during the run")
    if plan.get("require_freeze", True):
        available_runs = {e.get("_run", 0) for e in events}
        freeze_runs = plan.get("freeze_runs", sorted(available_runs))
        if not freeze_runs or any(type(run) is not int or run not in available_runs for run in freeze_runs):
            failures.append("freeze_runs must name at least one available run")
        for run in freeze_runs:
            freeze = verify_freeze([e for e in events if e.get("_run", 0) == run], require_final_event=True)
            failures.extend(f"run {run} freeze: {failure}" for failure in freeze["failures"])
    for run in plan.get("reentry_runs", []):
        reentry = verify_reentry([e for e in events if e.get("_run", 0) == run])
        failures.extend(f"run {run} reentry: {failure}" for failure in reentry["failures"])
    return {
        "schema": "melee.stage_editor.interaction_verification/v1",
        "ok": not failures, "passed_checks": passed,
        "snapshot_frames": snapshot_frames, "snapshot_runs": snapshot_runs, "snapshots": snapshots,
        "runtime_snapshots": runtime_snapshots,
        "failures": failures,
        "visual_proof": "not assessed; inspect saved images separately",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path, nargs="+", help="event logs in chronological run order")
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    events = [event for run, path in enumerate(args.events) for event in load_events(path, run)]
    result = verify_events(events, json.loads(args.plan.read_text()))
    text = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    print(text, end="")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
