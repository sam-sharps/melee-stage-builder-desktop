#!/usr/bin/env -S uv run python
"""Run generated ledge-grab probes for compiled meta-stage packages."""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import meta_stage_compiler  # noqa: E402
from tools import run_meta_stage_runtime_catalog as runtime_catalog  # noqa: E402
from tools import run_meta_stage_surface_semantics_catalog as surface_catalog  # noqa: E402


DEFAULT_REPORT = ROOT / ".runtime/artifacts/meta-stage-ledge-catalog/report.json"
DEFAULT_SCENARIO_DIR = ROOT / ".runtime/artifacts/meta-stage-ledge-catalog/scenarios"
DEFAULT_SCREENSHOT_DIR = ROOT / ".runtime/artifacts/meta-stage-ledge-catalog/screenshots"
FLAG_LEDGE_GRAB_LINE = surface_catalog.FLAG_LEDGE_GRAB_LINE
DIR_FLOOR = 0x0001
ACTION_CLIFF_WAIT = 253


def parse_grcs_vertices(package_path: Path) -> list[tuple[float, float]]:
    package = package_path.read_bytes()
    if len(package) < meta_stage_compiler.HEADER_SIZE:
        raise ValueError(f"{package_path} is too small to contain a GRCS header")
    unpacked = struct.unpack_from(meta_stage_compiler.HEADER_FORMAT, package, 0)
    magic = unpacked[0]
    version = unpacked[1]
    header_size = unpacked[2]
    total_size = unpacked[3]
    vertex_count = unpacked[6]
    vertices_offset = unpacked[19]
    if magic != meta_stage_compiler.GRCS_MAGIC:
        raise ValueError(f"{package_path} is not a GRCS package")
    if version != meta_stage_compiler.GRCS_VERSION:
        raise ValueError(f"{package_path} GRCS version {version} is unsupported")
    if header_size != meta_stage_compiler.HEADER_SIZE:
        raise ValueError(f"{package_path} header size {header_size} is unsupported")
    if total_size != len(package):
        raise ValueError(f"{package_path} total_size {total_size} != file size {len(package)}")
    vertex_table_end = vertices_offset + vertex_count * meta_stage_compiler.VERTEX_SIZE
    if vertex_table_end > len(package):
        raise ValueError(f"{package_path} vertex table extends past end of package")

    vertices: list[tuple[float, float]] = []
    for vertex_index in range(vertex_count):
        offset = vertices_offset + vertex_index * meta_stage_compiler.VERTEX_SIZE
        vertices.append(struct.unpack_from(meta_stage_compiler.VERTEX_FORMAT, package, offset))
    return vertices


def _line_endpoints(
    line: dict[str, int],
    vertices: list[tuple[float, float]],
) -> tuple[tuple[float, float], tuple[float, float]]:
    try:
        return vertices[int(line["v0"])], vertices[int(line["v1"])]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ValueError(f"line {line.get('index')} references missing vertex") from exc


def runtime_stage_scale(stage: dict[str, Any]) -> float:
    stage_payload = stage.get("stage")
    if not isinstance(stage_payload, dict):
        return 1.0
    base_template = stage_payload.get("base_template")
    if not isinstance(base_template, str) or not base_template:
        return 1.0
    return float(surface_catalog.stage_patcher.runtime_stage_info_scale_for_stage(base_template))


def ledge_probe_for_stage(stage: dict[str, Any], *, build_summary_path: Path) -> dict[str, Any]:
    package_path = surface_catalog.package_path_for_stage(stage, build_summary_path=build_summary_path)
    authored_vertices = parse_grcs_vertices(package_path)
    runtime_scale = runtime_stage_scale(stage)
    vertices = [(x * runtime_scale, y * runtime_scale) for x, y in authored_vertices]
    lines = surface_catalog.parse_grcs_lines(package_path)
    if not vertices:
        raise ValueError(f"stage {stage.get('id')!r} has no package vertices")

    stage_center_x = (min(x for x, _y in vertices) + max(x for x, _y in vertices)) / 2.0
    candidates: list[dict[str, Any]] = []
    for line in lines:
        if not line.get("ledge_grab"):
            continue
        if int(line.get("hi_flags", 0)) != DIR_FLOOR:
            continue
        p0, p1 = _line_endpoints(line, vertices)
        length = ((p1[0] - p0[0]) ** 2 + (p1[1] - p0[1]) ** 2) ** 0.5
        if length < 1.0:
            continue
        outer = max((p0, p1), key=lambda point: abs(point[0] - stage_center_x))
        side = "left" if outer[0] < stage_center_x else "right"
        outside_sign = -1.0 if side == "left" else 1.0
        candidates.append(
            {
                "line_id": line["index"],
                "component_index": line["component_index"],
                "side": side,
                "ledge_x": outer[0],
                "ledge_y": outer[1],
                "teleport_x": outer[0] + outside_sign * 5.5,
                "teleport_y": outer[1] - 10.0,
                "inward_sx": 1.0 if side == "left" else 0.0,
                "inward_sy": 0.5,
                "length": length,
                "distance_from_center": abs(outer[0] - stage_center_x),
                "runtime_scale": runtime_scale,
                "edge": {
                    "x0": p0[0],
                    "y0": p0[1],
                    "x1": p1[0],
                    "y1": p1[1],
                },
            }
        )
    if not candidates:
        raise ValueError(f"stage {stage.get('id')!r} has no static ledge-grab floor line")
    return max(
        candidates,
        key=lambda probe: (
            probe["distance_from_center"],
            1 if probe["side"] == "left" else 0,
            probe["length"],
        ),
    )


def scenario_for_stage(
    stage: dict[str, Any],
    *,
    bundle: Path,
    build_summary: Path,
    screenshot_dir: Path,
    timeout_seconds: int,
    probe: dict[str, Any] | None = None,
    visible_count: int | None = None,
    use_loaded_sss_fixture: bool = False,
    menu_mode: str = "training",
) -> dict[str, Any]:
    if menu_mode not in {"training", "vs"}:
        raise ValueError(f"unsupported menu mode: {menu_mode}")
    if use_loaded_sss_fixture and menu_mode != "training":
        raise ValueError("loaded SSS fixture mode only supports the training menu path")
    stage_id = str(stage["id"])
    stage_index = int(stage["index"])
    if probe is None:
        probe = ledge_probe_for_stage(stage, build_summary_path=build_summary)
    component_count = runtime_catalog.stage_count(stage, "components")
    visual_count = runtime_catalog.stage_count(stage, "visuals")
    vertex_count = runtime_catalog.stage_count(stage, "vertices")
    line_count = runtime_catalog.stage_count(stage, "lines")
    motion_count = runtime_catalog.stage_count(stage, "motions")
    action_id = f"meta_stage_ledge_teleport_{runtime_catalog.slug(stage_id)}"
    cold_hold_frame = 2180
    cold_teleport_frame = 2200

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
            "id": f"meta_stage_ledge_wait_{runtime_catalog.slug(stage_id)}",
            "type": "player_state_window",
            "scene_key": "vs_match" if menu_mode == "vs" else "training_match",
            "require_match_identity_stable": True,
            "port": 1,
            "min_rows": 2,
            "min_consecutive_rows": 2,
            "min_matched_span_frames": 30,
            "max_frame_gap": 75,
            "frame_window": 620,
            "start_after_match_frames": 105,
            "action_state": ACTION_CLIFF_WAIT,
            "ground_or_air_key": "air",
            "x": round(float(probe["ledge_x"]), 4),
            "x_tolerance": 30.0,
            "y": round(float(probe["ledge_y"]) - 14.0, 4),
            "y_tolerance": 45.0,
            "max_abs_position": 2000.0,
        },
    ]
    if use_loaded_sss_fixture:
        assertions[1]["start_after_match_frames"] = 105
    else:
        assertions[1].pop("start_after_match_frames", None)
        assertions[1]["start_frame"] = cold_teleport_frame + 1
    if motion_count > 0:
        assertions[0]["require_motion_binding"] = True

    screenshot_dir.mkdir(parents=True, exist_ok=True)
    screenshot_path = screenshot_dir / f"{stage_index:02d}-{runtime_catalog.slug(stage_id)}-ledge.png"
    if use_loaded_sss_fixture:
        actions = runtime_catalog.loaded_fixture_selection_actions(
            bundle=bundle,
            stage_index=stage_index,
            stage_id=stage_id,
        )
    else:
        if visible_count is None:
            raise ValueError("visible_count is required for populated custom SSS selection")
        actions = runtime_catalog.populated_custom_sss_selection_actions(
            bundle=bundle,
            stage_index=stage_index,
            stage_id=stage_id,
            visible_count=visible_count,
            menu_mode=menu_mode,
        )
    actions.extend(
        [
            {
            "id": f"hold_inward_for_ledge_{runtime_catalog.slug(stage_id)}",
            "type": "script",
            "pad": 1,
            "at": (
                {
                    "kind": "meta_stage.runtime",
                    "where": {
                        "active": True,
                        "selected_stage_index": stage_index,
                        "package_header_valid": True,
                    },
                    "after_frames": 35,
                }
                if use_loaded_sss_fixture
                else {"frame": cold_hold_frame}
            ),
            "entries": [
                {"frame": 0, "sx": probe["inward_sx"], "sy": probe["inward_sy"]},
                {"frame": 140, "sx": probe["inward_sx"], "sy": probe["inward_sy"]},
                {"frame": 155, "sx": 0.5, "sy": 0.5},
            ],
            },
            {
            "id": action_id,
            "type": "fighter_teleport",
            "at": (
                {
                    "kind": "meta_stage.runtime",
                    "where": {
                        "active": True,
                        "selected_stage_index": stage_index,
                        "package_header_valid": True,
                    },
                    "after_frames": 45,
                }
                if use_loaded_sss_fixture
                else {"frame": cold_teleport_frame}
            ),
            "port": 1,
            "x": round(float(probe["teleport_x"]), 4),
            "y": round(float(probe["teleport_y"]), 4),
            "clear_velocity": True,
            "set_air": True,
            },
            {
            "id": f"meta_stage_ledge_screenshot_{runtime_catalog.slug(stage_id)}",
            "type": "screenshot",
            "at": {"kind": "fighter.teleported", "where": {"action_id": action_id}, "after_frames": 140},
            "path": str(screenshot_path),
            },
            {
            "id": f"meta_stage_ledge_stop_{runtime_catalog.slug(stage_id)}",
            "type": "stop",
            "at": {"kind": "fighter.teleported", "where": {"action_id": action_id}, "after_frames": 390},
            },
            {
            "id": f"meta_stage_ledge_timeout_stop_{runtime_catalog.slug(stage_id)}",
            "type": "stop",
            "at": {"frame": 1200 if use_loaded_sss_fixture else 5000},
            },
        ]
    )
    return {
        "timeout_seconds": timeout_seconds,
        "description": (
            "Generated by tools/run_meta_stage_ledge_catalog.py. "
            + (
                "Load the Training SSS fixture, "
                if use_loaded_sss_fixture
                else f"Cold-boot through {menu_mode.upper()} CSS and the populated custom SSS, "
            )
            + "stage the GRCB meta-stage bundle, "
            f"teleport P1 outside {stage_id} ledge line {probe['line_id']} "
            f"on the {probe['side']} side, hold inward, and require sustained "
            "CliffWait player.state telemetry."
        ),
        "assertions": assertions,
        "actions": actions,
    }


def run_ledge_catalog(args: argparse.Namespace) -> dict[str, Any]:
    build_summary = runtime_catalog.load_json(args.build_summary)
    stages = runtime_catalog.selected_stages(
        build_summary,
        set(args.stage) if args.stage else None,
    )
    all_stages = build_summary.get("stages")
    visible_count = min(
        len(all_stages) if isinstance(all_stages, list) else len(stages),
        runtime_catalog.custom_sss_layout.CUSTOM_PACKAGE_SLOT_COUNT,
    )
    use_loaded_sss_fixture = bool(getattr(args, "use_loaded_sss_fixture", False))
    menu_mode = str(getattr(args, "menu_mode", "training"))
    if use_loaded_sss_fixture and menu_mode != "training":
        raise ValueError("--use-loaded-sss-fixture only supports --menu-mode training")
    results: list[dict[str, Any]] = []
    args.scenario_dir.mkdir(parents=True, exist_ok=True)
    args.screenshot_dir.mkdir(parents=True, exist_ok=True)
    for stage in stages:
        try:
            probe = ledge_probe_for_stage(stage, build_summary_path=args.build_summary)
            scenario = scenario_for_stage(
                stage,
                bundle=args.bundle,
                build_summary=args.build_summary,
                screenshot_dir=args.screenshot_dir,
                timeout_seconds=args.timeout_seconds,
                probe=probe,
                visible_count=visible_count,
                use_loaded_sss_fixture=use_loaded_sss_fixture,
                menu_mode=menu_mode,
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
            load_state=args.load_state if use_loaded_sss_fixture else None,
            timeout_seconds=args.timeout_seconds,
        )
        results.append(
            {
                "stage_id": stage["id"],
                "stage_index": stage["index"],
                "scenario": str(scenario_path),
                "ledge_probe": probe,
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
        "schema": "melee.meta_stage_ledge_catalog_report/v1",
        "build_summary": str(args.build_summary),
        "bundle": str(args.bundle),
        "iso": str(args.iso),
        "offsets": str(args.offsets),
        "load_state": str(args.load_state) if use_loaded_sss_fixture else None,
        "selection_mode": (
            "loaded_sss_fixture" if use_loaded_sss_fixture else "populated_custom_sss"
        ),
        "menu_mode": menu_mode,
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
    parser.add_argument(
        "--use-loaded-sss-fixture",
        action="store_true",
        help="Use the legacy no-hover Training SSS savestate instead of cold boot.",
    )
    parser.add_argument(
        "--menu-mode",
        choices=("training", "vs"),
        default="training",
        help="Menu path used by cold-boot populated custom SSS scenarios.",
    )
    parser.add_argument("--stage", action="append", default=[], help="Only run stages matching this stage id or index. May be repeated.")
    return parser.parse_args()


def main() -> int:
    report = run_ledge_catalog(parse_args())
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
