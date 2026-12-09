#!/usr/bin/env -S uv run python
"""Run generated drop-through probes for compiled meta-stage packages."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import run_meta_stage_runtime_catalog as runtime_catalog  # noqa: E402

DEFAULT_REPORT = ROOT / ".runtime/artifacts/meta-stage-drop-through-catalog/report.json"
DEFAULT_SCENARIO_DIR = ROOT / ".runtime/artifacts/meta-stage-drop-through-catalog/scenarios"
DEFAULT_SCREENSHOT_DIR = ROOT / ".runtime/artifacts/meta-stage-drop-through-catalog/screenshots"


def _line_ids(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, int) and not isinstance(item, bool)]


def _drop_through_probe_from_entry(
    entry: dict[str, Any],
    *,
    drop_through_by_line: dict[int, bool],
) -> dict[str, Any] | None:
    if entry.get("ok") is not True or entry.get("collision_expected") is not True:
        return None
    if entry.get("edge_space") != "world" or entry.get("motion_index") is not None:
        return None
    line_ids = _line_ids(entry.get("line_ids"))
    if not line_ids or not any(drop_through_by_line.get(line_id, False) for line_id in line_ids):
        return None
    edge = entry.get("collision_edge")
    if not isinstance(edge, dict):
        return None
    try:
        x0 = float(edge["x0"])
        x1 = float(edge["x1"])
        y0 = float(edge["y0"])
        y1 = float(edge["y1"])
    except (KeyError, TypeError, ValueError):
        return None
    length = abs(x1 - x0)
    if length < 8.0:
        return None
    x = (x0 + x1) / 2.0
    y = runtime_catalog.edge_y_at_x({"x0": x0, "x1": x1, "y0": y0, "y1": y1}, x)
    return {
        "surface_id": entry.get("surface_id"),
        "line_ids": line_ids,
        "x": x,
        "surface_y": y,
        "length": length,
        "edge": {"x0": x0, "x1": x1, "y0": y0, "y1": y1},
    }


def _lower_landing_probe(
    probe: dict[str, Any],
    all_entries: list[dict[str, Any]],
    *,
    drop_through_by_line: dict[int, bool],
) -> dict[str, Any] | None:
    x = float(probe["x"])
    surface_y = float(probe["surface_y"])
    candidates: list[dict[str, Any]] = []
    for entry in all_entries:
        if entry.get("ok") is not True or entry.get("collision_expected") is not True:
            continue
        if entry.get("edge_space") != "world" or entry.get("motion_index") is not None:
            continue
        line_ids = _line_ids(entry.get("line_ids"))
        if not line_ids:
            continue
        edge = entry.get("collision_edge")
        if not isinstance(edge, dict):
            continue
        try:
            candidate = {
                "x0": float(edge["x0"]),
                "x1": float(edge["x1"]),
                "y0": float(edge["y0"]),
                "y1": float(edge["y1"]),
            }
        except (KeyError, TypeError, ValueError):
            continue
        if x < min(candidate["x0"], candidate["x1"]) or x > max(candidate["x0"], candidate["x1"]):
            continue
        y = runtime_catalog.edge_y_at_x(candidate, x)
        if y >= surface_y - 2.0:
            continue
        candidates.append(
            {
                "surface_id": entry.get("surface_id"),
                "line_ids": line_ids,
                "drop_through": any(
                    drop_through_by_line.get(line_id, False) for line_id in line_ids
                ),
                "x": x,
                "surface_y": y,
                "edge": candidate,
            }
        )
    if not candidates:
        return None
    return max(candidates, key=lambda item: float(item["surface_y"]))


def drop_through_probe_for_stage(stage: dict[str, Any]) -> dict[str, Any]:
    summary = runtime_catalog.load_stage_summary(stage)
    surface_manifest = summary.get("surface_manifest")
    entries = surface_manifest.get("entries") if isinstance(surface_manifest, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"stage {stage.get('id')!r} summary has no surface manifest entries")
    typed_entries = [entry for entry in entries if isinstance(entry, dict)]
    drop_through_by_line = runtime_catalog.line_drop_through_map(summary)
    probes = [
        probe
        for entry in typed_entries
        if (
            probe := _drop_through_probe_from_entry(
                entry,
                drop_through_by_line=drop_through_by_line,
            )
        )
        is not None
    ]
    if not probes:
        raise ValueError(f"stage {stage.get('id')!r} has no static drop-through surface")
    selected = max(probes, key=lambda probe: (float(probe["surface_y"]), float(probe["length"])))
    selected["landing_probe"] = _lower_landing_probe(
        selected,
        typed_entries,
        drop_through_by_line=drop_through_by_line,
    )
    return selected


def scenario_for_stage(
    stage: dict[str, Any],
    *,
    bundle: Path,
    build_summary: Path,
    screenshot_dir: Path,
    timeout_seconds: int,
) -> dict[str, Any]:
    stage_id = str(stage["id"])
    stage_index = int(stage["index"])
    probe = drop_through_probe_for_stage(stage)
    x = round(float(probe["x"]), 4)
    surface_y = round(float(probe["surface_y"]), 4)
    length = float(probe["length"])
    x_tolerance = round(max(8.0, min(24.0, length * 0.3)), 4)
    airborne_y = round(surface_y - 0.75, 4)
    component_count = runtime_catalog.stage_count(stage, "components")
    visual_count = runtime_catalog.stage_count(stage, "visuals")
    vertex_count = runtime_catalog.stage_count(stage, "vertices")
    line_count = runtime_catalog.stage_count(stage, "lines")
    motion_count = runtime_catalog.stage_count(stage, "motions")
    action_id = f"meta_stage_drop_teleport_{runtime_catalog.slug(stage_id)}"

    assertions: list[dict[str, Any]] = [
        {
            "id": f"meta_stage_runtime_{runtime_catalog.slug(stage_id)}",
            "type": "meta_stage_runtime",
            "build_summary": str(build_summary),
            "stage_id": stage_id,
            "stage_index": stage_index,
            "min_rows": 1,
            "require_active": True,
            "require_package_header_valid": True,
            "require_collision_installed": True,
            "expected_collision_vertex_count": vertex_count,
            "expected_collision_line_count": line_count,
            "expected_collision_joint_count": 1,
            "require_binding_sample": True,
            "require_metadata_application": True,
            "min_binding_sample_count": max(1, component_count),
            "min_visual_sample_count": visual_count,
        },
        {
            "id": f"meta_stage_drop_contact_{runtime_catalog.slug(stage_id)}",
            "type": "player_state_window",
            "scene_key": "training_match",
            "require_match_identity_stable": True,
            "port": 1,
            "min_rows": 1,
            "frame_window": 190,
            "start_after_match_frames": 105,
            "ground_or_air_key": "ground",
            "floor_index_any": probe["line_ids"],
            "x": x,
            "x_tolerance": x_tolerance,
            "max_abs_position": 2000.0,
        },
        {
            "id": f"meta_stage_drop_airborne_{runtime_catalog.slug(stage_id)}",
            "type": "player_state_window",
            "scene_key": "training_match",
            "require_match_identity_stable": True,
            "port": 1,
            "min_rows": 1,
            "frame_window": 70,
            "start_after_match_frames": 250,
            "ground_or_air_key": "air",
            "x": x,
            "x_tolerance": x_tolerance,
            "y": airborne_y,
            "y_tolerance": 12.0,
            "max_abs_position": 2000.0,
        },
    ]
    if motion_count > 0:
        assertions[0]["require_motion_binding"] = True
    landing_probe = probe.get("landing_probe")
    if isinstance(landing_probe, dict):
        assertions.append(
            {
                "id": f"meta_stage_drop_landed_{runtime_catalog.slug(stage_id)}",
                "type": "player_state_window",
                "scene_key": "training_match",
                "require_match_identity_stable": True,
                "port": 1,
                "min_rows": 1,
                "frame_window": 220,
                "start_after_match_frames": 270,
                "ground_or_air_key": "ground",
                "floor_index_any": landing_probe["line_ids"],
                "x": x,
                "x_tolerance": x_tolerance,
                "y": round(float(landing_probe["surface_y"]), 4),
                "y_tolerance": 3.0,
                "max_abs_position": 2000.0,
            }
        )

    screenshot_dir.mkdir(parents=True, exist_ok=True)
    screenshot_path = screenshot_dir / f"{stage_index:02d}-{runtime_catalog.slug(stage_id)}-drop-through.png"
    actions: list[dict[str, Any]] = [
        {
            "id": f"load_meta_stage_bundle_{runtime_catalog.slug(stage_id)}",
            "type": "meta_stage_bundle",
            "bundle": str(bundle),
            "stage_index": stage_index,
            "at": {"kind": "savestate.loaded", "after_frames": 1},
        },
        {
            "id": "start_from_loaded_training_sss_no_hover",
            "type": "script",
            "pad": 1,
            "at": {
                "kind": "stage_select.state",
                "where": {
                    "menu_key": "training_sss",
                    "ready": True,
                    "slot_index": 30,
                    "slot_kind": "none",
                    "selection_state": "no_hover",
                },
                "after_frames": 8,
            },
            "entries": [{"frame": 0, "buttons": ["START"]}, {"frame": 4, "buttons": []}],
        },
        {
            "id": "normalize_lbcard_interlock_before_training_match_transition",
            "type": "guest_write",
            "at": {"kind": "stage_select.state", "where": {"menu_key": "training_sss", "confirm": 2, "start": 0}},
            "writes": [
                {"symbol": "lb_80433318", "offset": 0, "size": 4, "value": 1},
                {"symbol": "lb_80433318", "offset": 4, "size": 4, "value": 0},
                {"symbol": "lb_80433318", "offset": 8, "size": 4, "value": 0},
            ],
        },
        {
            "id": action_id,
            "type": "fighter_teleport",
            "at": {
                "kind": "meta_stage.runtime",
                "where": {
                    "active": True,
                    "selected_stage_index": stage_index,
                    "package_header_valid": True,
                },
                "after_frames": 45,
            },
            "port": 1,
            "x": x,
            "y": round(surface_y + 85.0, 4),
            "clear_velocity": True,
            "set_air": True,
        },
        {
            "id": f"drop_through_input_{runtime_catalog.slug(stage_id)}",
            "type": "script",
            "pad": 1,
            "at": {"kind": "fighter.teleported", "where": {"action_id": action_id}, "after_frames": 165},
            "entries": [
                {"frame": 0, "sx": 0.5, "sy": 0.0},
                {"frame": 24, "sx": 0.5, "sy": 0.0},
                {"frame": 30, "sx": 0.5, "sy": 0.5},
            ],
        },
        {
            "id": f"meta_stage_drop_screenshot_{runtime_catalog.slug(stage_id)}",
            "type": "screenshot",
            "at": {"kind": "fighter.teleported", "where": {"action_id": action_id}, "after_frames": 170},
            "path": str(screenshot_path),
        },
        {
            "id": f"meta_stage_drop_stop_{runtime_catalog.slug(stage_id)}",
            "type": "stop",
            "at": {"kind": "fighter.teleported", "where": {"action_id": action_id}, "after_frames": 430},
        },
        {
            "id": f"meta_stage_drop_timeout_stop_{runtime_catalog.slug(stage_id)}",
            "type": "stop",
            "at": {"frame": 1200},
        },
    ]
    return {
        "timeout_seconds": timeout_seconds,
        "description": (
            "Generated by tools/run_meta_stage_drop_through_catalog.py. "
            "Load ./.runtime/artifacts/title_to_training_sss_stage_select_ready_probe.sav "
            "through --load-state, stage the golden GRCB meta-stage bundle, "
            f"teleport P1 above {stage_id} drop-through surface {probe['surface_id']}, "
            "press down, and require grounded-before/airborne-after player.state telemetry."
        ),
        "assertions": assertions,
        "actions": actions,
    }


def run_drop_through_catalog(args: argparse.Namespace) -> dict[str, Any]:
    build_summary = runtime_catalog.load_json(args.build_summary)
    stages = runtime_catalog.selected_stages(
        build_summary,
        set(args.stage) if args.stage else None,
    )
    results: list[dict[str, Any]] = []
    args.scenario_dir.mkdir(parents=True, exist_ok=True)
    args.screenshot_dir.mkdir(parents=True, exist_ok=True)
    for stage in stages:
        try:
            scenario = scenario_for_stage(
                stage,
                bundle=args.bundle,
                build_summary=args.build_summary,
                screenshot_dir=args.screenshot_dir,
                timeout_seconds=args.timeout_seconds,
            )
        except ValueError as exc:
            if args.stage:
                raise
            results.append({"stage_id": stage.get("id"), "stage_index": stage.get("index"), "skipped": True, "reason": str(exc)})
            continue
        scenario_path = args.scenario_dir / f"{int(stage['index']):02d}-{runtime_catalog.slug(stage['id'])}.json"
        scenario_path.write_text(json.dumps(scenario, indent=2, sort_keys=True) + "\n")
        payload = runtime_catalog.run_stage_scenario(
            scenario_path=scenario_path,
            iso=args.iso,
            offsets=args.offsets,
            dolphin=args.dolphin,
            load_state=args.load_state,
            timeout_seconds=args.timeout_seconds,
        )
        results.append(
            {
                "stage_id": stage["id"],
                "stage_index": stage["index"],
                "scenario": str(scenario_path),
                "ok": payload.get("status") == "ok",
                "status": payload.get("status"),
                "result_path": payload.get("result_path"),
                "events_archive_path": payload.get("events_archive_path"),
                "screenshots": runtime_catalog.scenario_screenshot_paths(scenario),
                "dolphin_process": {
                    key: payload.get("dolphin_process", {}).get(key)
                    for key in ("returncode", "force_killed", "termination_grace_timed_out")
                },
            }
        )
    report = {
        "schema": "melee.meta_stage_drop_through_catalog_report/v1",
        "build_summary": str(args.build_summary),
        "bundle": str(args.bundle),
        "iso": str(args.iso),
        "offsets": str(args.offsets),
        "load_state": str(args.load_state),
        "stage_count": len(results),
        "ok": all(item.get("ok") or item.get("skipped") for item in results),
        "stages": results,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-summary", type=Path, default=ROOT / ".runtime/artifacts/meta-stages/meta_stage_build.summary.json")
    parser.add_argument("--bundle", type=Path, default=ROOT / ".runtime/artifacts/meta-stages/meta_stage_bundle.grcb")
    parser.add_argument("--scenario-dir", type=Path, default=DEFAULT_SCENARIO_DIR)
    parser.add_argument("--screenshot-dir", type=Path, default=DEFAULT_SCREENSHOT_DIR)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--iso", type=Path, default=ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso")
    parser.add_argument("--offsets", type=Path, default=ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso.offsets.json")
    parser.add_argument("--dolphin", type=Path, default=ROOT / "dolphin-emu/build-agent/Binaries/dolphin-emu-nogui")
    parser.add_argument("--load-state", type=Path, default=ROOT / ".runtime/artifacts/title_to_training_sss_stage_select_ready_probe.sav")
    parser.add_argument("--timeout-seconds", type=int, default=90)
    parser.add_argument("--stage", action="append", default=[], help="Only run stages matching this stage id or index. May be repeated.")
    return parser.parse_args()


def main() -> int:
    report = run_drop_through_catalog(parse_args())
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
