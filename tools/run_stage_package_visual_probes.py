#!/usr/bin/env -S uv run python
"""Run visual landing probes for every stage in a custom package ISO."""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import (
    build_decomp_iso,
    build_stage_iso,
    custom_sss_layout,
    dolphin_agent,
    stage_visual_probe,
    verify_custom_sss_visuals,
    verify_moving_platform_runtime,
    verify_stage_runtime_collision,
    verify_stage_select_navigation,
)

DEFAULT_ISO = ROOT / ".runtime/artifacts/canonical_stage_package_5_stage_select.iso"
DEFAULT_LOAD_STATE = ROOT / ".runtime/artifacts/custom_sss_stage_select_stable.sav"
DEFAULT_OUTPUT_DIR = ROOT / ".runtime/artifacts/stage-package-visual-probe/canonical5"
DEFAULT_SCENARIO_DIR = ROOT / ".runtime/scenarios/stage-package-visual-probe"
STAGES_DIR = ROOT / "stage-editor/stages/meta_stage_test_suite"
VISUAL_PROBE = ROOT / "tools/stage_visual_probe.py"
SCHEMA = "melee.stage_package_visual_probes/v1"
BUILT_DAT_LANDMARK_SCHEMA = "melee.stage_package_built_dat_landmarks/v1"
BUILT_DAT_VISUAL_SURFACE_SCHEMA = "melee.stage_package_built_dat_visual_surfaces/v1"
SSS_CAPTURE_TIMEOUT = 90
STRICT_SSS_COLOR_DISTANCE_THRESHOLD = 35.0
STRICT_SSS_HIGH_VISIBLE_COUNT_THRESHOLD = 12
DAT_LANDMARK_TOLERANCE = 0.01
DAT_VISUAL_SURFACE_TOLERANCE = 0.05
SCENARIO_STATUS_FAILURE_CLASSES = {
    "assertion_failed": "scenario_assertion_failed",
    "failed": "scenario_failed",
    "incomplete": "scenario_incomplete",
    "timeout": "scenario_timeout",
    "dolphin_crashed": "dolphin_crashed",
    "dolphin_exited": "dolphin_exited",
}

DEFAULT_CANONICAL_STAGE_ORDER = (
    "13_battlefield_original",
    "04_dream_land_modified_right_platform",
    "12_final_destination_added_dream_land_platform",
    "11_fountain_of_dreams_added_battlefield_platform",
    "08_yoshis_story_added_dream_land_platform",
)


@dataclass(frozen=True)
class PackageStageSpec:
    slot_index: int
    stage_json: Path
    package_index: int | None = None
    dat_path: str | None = None
    built_dat_path: Path | None = None
    built_dat_sha1: str | None = None
    built_dat_size: int | None = None
    stage_name: str | None = None
    menu_name: str | None = None
    menu_icon: str | None = None
    menu_color: tuple[int, ...] | None = None
    menu_style: int | None = None
    slot_id: str | None = None
    slot_label: str | None = None
    custom_dat_name: str | None = None
    physical_stage_id: int | None = None
    load_id: int | None = None
    runtime_stage_id: int | None = None
    runtime_target_name: str | None = None
    stage_key: str | None = None
    iso_dat_path: str | None = None
    iso_dat_sha1: str | None = None
    iso_dat_size: int | None = None
    thumbnail: dict[str, Any] | None = None
    thumbnail_path: Path | None = None
    thumbnail_sha1: str | None = None
    thumbnail_source_sha1: str | None = None
    thumbnail_texture_format: str | None = None
    thumbnail_texture_size: int | None = None
    motion_platforms: tuple[dict[str, Any], ...] = ()
    surface_manifest: dict[str, Any] | None = None
    collision_signature: dict[str, Any] | None = None

    @property
    def slug(self) -> str:
        return self.stage_json.stem


def file_provenance(path: Path) -> dict[str, Any]:
    resolved = path.expanduser().resolve()
    exists = resolved.is_file()
    provenance: dict[str, Any] = {
        "path": str(resolved),
        "exists": exists,
        "size": None,
        "mtime_ns": None,
        "sha1": None,
    }
    if exists:
        stat = resolved.stat()
        provenance.update(
            {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha1": build_decomp_iso.sha1_file(resolved),
            }
        )
    return provenance


def read_text_tail(path: Path, max_bytes: int = 8192) -> str:
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        handle.seek(max(0, size - max_bytes), 0)
        return handle.read().decode("utf-8", errors="replace")


def runtime_last_scenario_result_path() -> Path:
    return ROOT / ".runtime/artifacts/last_scenario_result.json"


def clear_last_scenario_result() -> None:
    runtime_last_scenario_result_path().unlink(missing_ok=True)


def copy_last_scenario_result(destination: Path) -> Path | None:
    source = runtime_last_scenario_result_path()
    if not source.is_file():
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    return destination


def load_json_dict(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _nested_dict(data: dict[str, Any] | None, *keys: str) -> dict[str, Any] | None:
    current: Any = data
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current if isinstance(current, dict) else None


def _nested_value(data: dict[str, Any] | None, *keys: str) -> Any:
    current: Any = data
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def launch_profile_package_summary_guard_report(
    *,
    dolphin_process: dict[str, Any] | None,
    expected_guard: dict[str, Any] | None,
    label: str,
    required: bool,
) -> dict[str, Any]:
    failures: list[str] = []
    actual_guard = _nested_dict(dolphin_process, "launch_profile", "package_summary_guard")
    if expected_guard is None:
        return {
            "schema": "melee.package_summary_launch_guard_report/v1",
            "ok": True,
            "required": False,
            "label": label,
            "failures": [],
            "expected": None,
            "actual": actual_guard,
        }
    if not required:
        return {
            "schema": "melee.package_summary_launch_guard_report/v1",
            "ok": True,
            "required": False,
            "label": label,
            "failures": [],
            "expected": expected_guard,
            "actual": actual_guard,
        }
    if actual_guard is None:
        failures.append(f"{label} launch profile has no package_summary_guard")
    else:
        for field_path in (
            ("path",),
            ("summary_file", "sha1"),
            ("selected_iso", "path"),
            ("selected_iso", "sha1"),
            ("selected_offsets", "path"),
            ("selected_offsets", "sha1"),
        ):
            expected = _nested_value(expected_guard, *field_path)
            actual = _nested_value(actual_guard, *field_path)
            if expected != actual:
                failures.append(
                    f"{label} package_summary_guard {'.'.join(field_path)} "
                    f"{actual!r} != expected {expected!r}"
                )
        if actual_guard.get("ok") is not True:
            failures.append(f"{label} package_summary_guard.ok is not true")

    return {
        "schema": "melee.package_summary_launch_guard_report/v1",
        "ok": not failures,
        "required": True,
        "label": label,
        "failures": failures,
        "expected": expected_guard,
        "actual": actual_guard,
    }


def attach_sss_guard_reports(
    report: dict[str, Any] | None,
    *,
    expected_guard: dict[str, Any] | None,
    required: bool,
) -> list[str]:
    if report is None:
        return []
    failures: list[str] = []

    def attach_one(child: dict[str, Any], label: str) -> None:
        guard_report = launch_profile_package_summary_guard_report(
            dolphin_process=(
                child.get("dolphin_process") if isinstance(child.get("dolphin_process"), dict) else None
            ),
            expected_guard=expected_guard,
            label=label,
            required=required,
        )
        child["package_summary_guard_report"] = guard_report
        failures.extend(guard_report["failures"])

    if report.get("schema") == "melee.stage_package_sss_visual_matrix/v1":
        reports = report.get("reports")
        if isinstance(reports, list):
            for index, child in enumerate(reports):
                if isinstance(child, dict):
                    attach_one(child, f"sss slot {child.get('selected_slot', index)}")
    else:
        attach_one(report, f"sss slot {report.get('selected_slot')}")
    return failures


def strict_sss_visual_policy_report(
    *,
    strict_custom_sss: bool,
    visible_count: int,
    sss_visual_report: dict[str, Any] | None,
) -> dict[str, Any]:
    required = strict_custom_sss
    failures: list[str] = []
    if required and sss_visual_report is None:
        failures.append(
            "strict custom SSS visual report is required; "
            "provide --fresh-sss-capture, --fresh-sss-capture-all-slots, or "
            "--sss-screenshot"
        )
    elif required and not bool(sss_visual_report.get("ok")):
        report_failures = sss_visual_report.get("failures")
        if isinstance(report_failures, list) and report_failures:
            detail = "; ".join(str(failure) for failure in report_failures[:3])
        else:
            detail = "SSS visual verification failed"
        failures.append(
            f"strict custom SSS visual report failed: {detail}"
        )
    return {
        "schema": "melee.stage_package_strict_sss_visual_policy/v1",
        "ok": not failures,
        "required": required,
        "strict_custom_sss": strict_custom_sss,
        "visible_count": visible_count,
        "threshold": STRICT_SSS_HIGH_VISIBLE_COUNT_THRESHOLD,
        "report_present": sss_visual_report is not None,
        "report_ok": (
            bool(sss_visual_report.get("ok"))
            if isinstance(sss_visual_report, dict)
            else None
        ),
        "failures": failures,
    }


def event_summary(events_path: Path) -> dict[str, Any]:
    if not events_path.is_file():
        return {
            "events_path": str(events_path),
            "events_present": False,
            "event_counts_by_kind": {},
            "match_rows": 0,
            "screenshot_saved_count": 0,
            "last_scene_key": None,
            "last_stage_select_state": None,
            "last_match_state": None,
        }
    counts: dict[str, int] = {}
    last_scene_key = None
    last_stage_select_state = None
    last_match_state = None
    match_rows = 0
    screenshot_saved_count = 0
    for event in verify_stage_select_navigation.load_events(events_path):
        kind = str(event.get("kind"))
        counts[kind] = counts.get(kind, 0) + 1
        payload = event.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if kind == "scene.changed":
            last_scene_key = payload.get("scene_key")
        elif kind == "stage_select.state":
            last_stage_select_state = {
                "frame": event.get("frame"),
                "slot_index": payload.get("slot_index"),
                "menu_key": payload.get("menu_key"),
                "ready": payload.get("ready"),
                "custom_stage_dat_path": payload.get("custom_stage_dat_path"),
            }
        elif kind == "match.state":
            match_rows += 1
            last_match_state = {
                "frame": event.get("frame"),
                "scene_key": payload.get("scene_key"),
                "custom_stage_sss_slot": payload.get("custom_stage_sss_slot"),
                "custom_stage_dat_path": payload.get("custom_stage_dat_path"),
                "stage_select_load_id": payload.get("stage_select_load_id"),
                "internal_stage_id": payload.get("internal_stage_id"),
                "stage_key": payload.get("stage_key"),
            }
        elif kind == "screenshot.saved":
            screenshot_saved_count += 1
    return {
        "events_path": str(events_path),
        "events_present": True,
        "event_counts_by_kind": counts,
        "match_rows": match_rows,
        "screenshot_saved_count": screenshot_saved_count,
        "last_scene_key": last_scene_key,
        "last_stage_select_state": last_stage_select_state,
        "last_match_state": last_match_state,
    }


def classify_stage_failure(
    *,
    returncode: int | None,
    runner_status: str | None,
    scenario_runner_required: bool = False,
    events: dict[str, Any],
    navigation_error: str | None,
    visual_pixel_report: dict[str, Any],
) -> str | None:
    if runner_status is not None and runner_status != "ok":
        return SCENARIO_STATUS_FAILURE_CLASSES.get(
            runner_status,
            f"scenario_{runner_status}",
        )
    if scenario_runner_required and runner_status != "ok":
        return "missing_scenario_result"
    if returncode == 0 and runner_status in {None, "ok"} and navigation_error is None:
        if bool(visual_pixel_report.get("ok")):
            return None
    if not events.get("events_present"):
        return "no_telemetry"
    if events.get("match_rows") == 0:
        return "no_match_after_commit"
    if navigation_error:
        return "wrong_stage_or_navigation"
    if visual_pixel_report.get("failure_count"):
        return "blank_or_stale_visual"
    if returncode not in (0, None):
        return "probe_runner_failed"
    return "unknown_failure"


def offsets_sidecar_for_iso(iso: Path) -> Path:
    return build_decomp_iso.output_offsets_sidecar_path(iso.expanduser().resolve())


def selected_offsets_for_probe(iso: Path, offsets: Path | None) -> Path | None:
    if offsets is not None:
        return dolphin_agent.resolve_offsets(iso.expanduser().resolve(), str(offsets))
    return dolphin_agent.resolve_offsets(iso.expanduser().resolve())


def package_summary_output_iso(summary_path: Path | None) -> str | None:
    if summary_path is None or not summary_path.is_file():
        return None
    data = json.loads(summary_path.read_text())
    output_iso = data.get("output_iso")
    return output_iso if isinstance(output_iso, str) and output_iso else None


def default_canonical_stage_specs() -> list[PackageStageSpec]:
    return [
        PackageStageSpec(
            slot_index=index,
            stage_json=STAGES_DIR / f"{slug}.json",
            dat_path=f"/GrCp{index:02d}.dat",
        )
        for index, slug in enumerate(DEFAULT_CANONICAL_STAGE_ORDER)
    ]


def _string_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _menu_color_or_none(value: Any) -> tuple[int, ...] | None:
    if not isinstance(value, list) or len(value) != 4:
        return None
    if not all(isinstance(channel, int) and not isinstance(channel, bool) for channel in value):
        return None
    return tuple(value)


def _resolved_thumbnail_path(raw_path: str | None, *, summary_root: Path) -> Path | None:
    if raw_path is None:
        return None
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = summary_root / path
    return path


def _thumbnail_metadata(
    stage: dict[str, Any],
    *,
    summary_root: Path,
) -> dict[str, Any]:
    raw_thumbnail = stage.get("thumbnail")
    thumbnail = raw_thumbnail if isinstance(raw_thumbnail, dict) else None
    raw_path: str | None = None
    source_sha1: str | None = None
    texture_sha1: str | None = None
    texture_format: str | None = None
    texture_size: int | None = None

    if isinstance(raw_thumbnail, str) and raw_thumbnail:
        raw_path = raw_thumbnail
    elif isinstance(raw_thumbnail, dict):
        source_file = raw_thumbnail.get("source_file")
        if isinstance(source_file, dict):
            raw_path = _string_or_none(source_file.get("path"))
            source_sha1 = _string_or_none(source_file.get("sha1"))
        if raw_path is None:
            raw_path = _string_or_none(raw_thumbnail.get("path"))
        texture = raw_thumbnail.get("texture")
        if isinstance(texture, dict):
            texture_sha1 = _string_or_none(texture.get("sha1"))
            texture_format = _string_or_none(texture.get("format"))
            texture_size = _int_or_none(texture.get("size"))

    if raw_path is None:
        for key in ("thumbnail_path", "thumbnailPath"):
            raw_path = _string_or_none(stage.get(key))
            if raw_path is not None:
                break

    return {
        "thumbnail": thumbnail,
        "thumbnail_path": _resolved_thumbnail_path(raw_path, summary_root=summary_root),
        "thumbnail_sha1": texture_sha1,
        "thumbnail_source_sha1": source_sha1,
        "thumbnail_texture_format": texture_format,
        "thumbnail_texture_size": texture_size,
    }


def package_summary_stage_specs(summary_path: Path) -> list[PackageStageSpec]:
    data = json.loads(summary_path.read_text())
    build_stage_iso.validate_stage_package_summary(data)
    stages = data.get("stages")
    if not isinstance(stages, list):
        raise ValueError(f"package summary has no stages list: {summary_path}")

    specs: list[PackageStageSpec] = []
    for index, stage in enumerate(stages):
        if not isinstance(stage, dict):
            raise ValueError(f"package summary stage {index} is not an object")
        slot_index = stage.get("slot_index")
        stage_json = stage.get("stage_json")
        if not isinstance(slot_index, int):
            raise ValueError(f"package summary stage {index} has no integer slot_index")
        if not isinstance(stage_json, str) or not stage_json:
            raise ValueError(f"package summary stage {index} has no stage_json")
        path = Path(stage_json).expanduser()
        if not path.is_absolute():
            path = ROOT / path
        dat_path = stage.get("custom_dat_path")
        if dat_path is not None and not isinstance(dat_path, str):
            raise ValueError(f"package summary stage {index} has non-string custom_dat_path")
        built_dat_path: Path | None = None
        built_dat_sha1 = None
        built_dat_size = None
        dat_file = stage.get("dat_file")
        raw_built_dat_path = None
        if isinstance(dat_file, dict):
            raw_built_dat_path = dat_file.get("path")
            raw_built_dat_sha1 = dat_file.get("sha1")
            raw_built_dat_size = dat_file.get("size")
            if isinstance(raw_built_dat_sha1, str) and raw_built_dat_sha1:
                built_dat_sha1 = raw_built_dat_sha1
            if isinstance(raw_built_dat_size, int):
                built_dat_size = raw_built_dat_size
        if not isinstance(raw_built_dat_path, str) or not raw_built_dat_path:
            raw_built_dat_path = stage.get("dat_path")
        if isinstance(raw_built_dat_path, str) and raw_built_dat_path:
            built_dat_path = Path(raw_built_dat_path).expanduser()
            if not built_dat_path.is_absolute():
                built_dat_path = summary_path.parent / built_dat_path
        stage_name = stage.get("stage_name")
        if stage_name is not None and not isinstance(stage_name, str):
            stage_name = None
        physical_stage_id = stage.get("physical_stage_id")
        if physical_stage_id is not None and not isinstance(physical_stage_id, int):
            physical_stage_id = None
        load_id = stage.get("load_id")
        if load_id is not None and not isinstance(load_id, int):
            load_id = None
        runtime_stage_id = stage.get("runtime_stage_id")
        if runtime_stage_id is not None and not isinstance(runtime_stage_id, int):
            runtime_stage_id = None
        iso_dat_sha1 = None
        iso_dat_size = None
        iso_dat_path = None
        iso_dat = stage.get("iso_dat")
        if isinstance(iso_dat, dict):
            raw_path = iso_dat.get("path")
            raw_sha1 = iso_dat.get("sha1")
            raw_size = iso_dat.get("size")
            if isinstance(raw_path, str) and raw_path:
                iso_dat_path = raw_path
            if isinstance(raw_sha1, str) and raw_sha1:
                iso_dat_sha1 = raw_sha1
            if isinstance(raw_size, int):
                iso_dat_size = raw_size
        stage_key = dolphin_agent.package_stage_key(stage)
        thumbnail = _thumbnail_metadata(stage, summary_root=summary_path.parent)
        raw_motion_platforms = stage.get("motion_platforms")
        if raw_motion_platforms is None:
            raw_motion_platforms = []
        if not isinstance(raw_motion_platforms, list):
            raise ValueError(f"package summary stage {index} has non-list motion_platforms")
        raw_surface_manifest = stage.get("surface_manifest")
        surface_manifest = (
            raw_surface_manifest if isinstance(raw_surface_manifest, dict) else None
        )
        raw_collision_signature = stage.get("collision_signature")
        collision_signature = (
            raw_collision_signature if isinstance(raw_collision_signature, dict) else None
        )
        specs.append(
            PackageStageSpec(
                slot_index=slot_index,
                stage_json=path,
                package_index=_int_or_none(stage.get("package_index")),
                dat_path=dat_path,
                built_dat_path=built_dat_path,
                built_dat_sha1=built_dat_sha1,
                built_dat_size=built_dat_size,
                stage_name=stage_name,
                menu_name=_string_or_none(stage.get("menu_name")),
                menu_icon=_string_or_none(stage.get("menu_icon")),
                menu_color=_menu_color_or_none(stage.get("menu_color")),
                menu_style=_int_or_none(stage.get("menu_style")),
                slot_id=_string_or_none(stage.get("slot_id")),
                slot_label=_string_or_none(stage.get("slot_label")),
                custom_dat_name=_string_or_none(stage.get("custom_dat_name")),
                physical_stage_id=physical_stage_id,
                load_id=load_id,
                runtime_stage_id=runtime_stage_id,
                runtime_target_name=_string_or_none(stage.get("runtime_target_name")),
                stage_key=stage_key,
                iso_dat_path=iso_dat_path,
                iso_dat_sha1=iso_dat_sha1,
                iso_dat_size=iso_dat_size,
                thumbnail=thumbnail["thumbnail"],
                thumbnail_path=thumbnail["thumbnail_path"],
                thumbnail_sha1=thumbnail["thumbnail_sha1"],
                thumbnail_source_sha1=thumbnail["thumbnail_source_sha1"],
                thumbnail_texture_format=thumbnail["thumbnail_texture_format"],
                thumbnail_texture_size=thumbnail["thumbnail_texture_size"],
                motion_platforms=tuple(
                    platform
                    for platform in raw_motion_platforms
                    if isinstance(platform, dict)
                ),
                surface_manifest=surface_manifest,
                collision_signature=collision_signature,
            )
        )
    return specs


def parse_stage_spec(raw: str) -> PackageStageSpec:
    if "=" not in raw:
        raise argparse.ArgumentTypeError("stage spec must be SLOT=PATH")
    raw_slot, raw_path = raw.split("=", 1)
    try:
        slot_index = int(raw_slot, 10)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid stage slot: {raw_slot!r}") from exc
    if slot_index < 0 or slot_index >= 29:
        raise argparse.ArgumentTypeError("stage slot must be in 0..28")
    stage_json = Path(raw_path).expanduser()
    if not stage_json.is_absolute():
        stage_json = ROOT / stage_json
    return PackageStageSpec(slot_index=slot_index, stage_json=stage_json)


def validate_stage_specs(specs: list[PackageStageSpec]) -> None:
    if not specs:
        raise ValueError("at least one stage spec is required")
    seen_slots: set[int] = set()
    for spec in specs:
        if spec.slot_index in seen_slots:
            raise ValueError(f"duplicate package slot {spec.slot_index}")
        seen_slots.add(spec.slot_index)
        if not spec.stage_json.is_file():
            raise FileNotFoundError(f"stage JSON does not exist: {spec.stage_json}")


def stage_output_dir(output_dir: Path, spec: PackageStageSpec) -> Path:
    return output_dir / f"{spec.slot_index:02d}-{spec.slug}"


def stage_scenario_path(scenario_dir: Path, spec: PackageStageSpec) -> Path:
    return scenario_dir / f"{spec.slot_index:02d}-{spec.slug}_visual_probe.json"


def build_probe_command(
    *,
    python: str,
    spec: PackageStageSpec,
    iso: Path,
    load_state: Path | None,
    output_dir: Path,
    scenario_dir: Path,
    timeout: int,
    visible_count: int,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    initial_slot: int = 0,
    record_video: bool = False,
    video_dir: Path | None = None,
    video_mode: str = "ffmpeg",
    video_format: str = "avi",
    skip_load_state_preflight: bool = False,
    platform: str = "headless",
    dolphin: Path | None = None,
    offsets: Path | None = None,
    package_summary: Path | None = None,
) -> list[str]:
    slot_output_dir = stage_output_dir(output_dir, spec)
    command = [
        python,
        str(VISUAL_PROBE),
        "--stage-json",
        str(spec.stage_json),
        "--iso",
        str(iso),
        "--package-slot-index",
        str(spec.slot_index),
        "--package-visible-count",
        str(visible_count),
        "--package-initial-slot",
        str(initial_slot),
        "--output-dir",
        str(slot_output_dir),
        "--scenario-out",
        str(stage_scenario_path(scenario_dir, spec)),
        "--timeout",
        str(timeout),
        "--platform",
        platform,
    ]
    if dolphin is not None:
        command.extend(["--dolphin", str(dolphin)])
    if offsets is not None:
        command.extend(["--offsets", str(offsets)])
    if package_summary is not None:
        command.extend(["--package-summary", str(package_summary)])
    if visible_slots is not None:
        for slot in custom_sss_layout.normalize_visible_slots(visible_slots):
            command.extend(["--package-visible-slot", str(slot)])
    if record_video:
        if video_dir is None:
            video_path = slot_output_dir / (
                "visual_probe" if video_mode == "images" else f"visual_probe.{video_format}"
            )
        else:
            suffix = "" if video_mode == "images" else f".{video_format}"
            video_path = video_dir / f"{spec.slot_index:02d}-{spec.slug}{suffix}"
        command.extend(
            [
                "--record-video",
                "--video-path",
                str(video_path),
                "--video-mode",
                video_mode,
                "--video-format",
                video_format,
            ]
        )
    if load_state is not None:
        command.extend(["--load-state", str(load_state)])
        if skip_load_state_preflight:
            command.append("--skip-load-state-preflight")
    if spec.dat_path is not None:
        command.extend(["--expected-dat-path", spec.dat_path])
    if spec.load_id is not None:
        command.extend(["--expected-stage-select-load-id", str(spec.load_id)])
    expected_internal_stage_id = spec.runtime_stage_id or spec.physical_stage_id
    if expected_internal_stage_id is not None:
        command.extend(["--expected-internal-stage-id", str(expected_internal_stage_id)])
    if spec.stage_key is not None:
        command.extend(["--expected-stage-key", spec.stage_key])
    return command


def load_stage_report(report_path: Path) -> list[dict[str, Any]]:
    if not report_path.is_file():
        return []
    data = json.loads(report_path.read_text())
    if not isinstance(data, list):
        raise ValueError(f"stage report must be a list: {report_path}")
    return data


def iso_file_manifest(iso: Path, dat_path: str) -> dict[str, Any]:
    filename = dat_path.lstrip("/")
    offset, size = build_stage_iso.find_file_in_iso(iso, filename)
    digest = hashlib.sha1()
    with iso.open("rb") as handle:
        handle.seek(offset)
        remaining = size
        while remaining > 0:
            chunk = handle.read(min(1024 * 1024, remaining))
            if not chunk:
                raise RuntimeError(f"could not read complete {dat_path} from {iso}")
            digest.update(chunk)
            remaining -= len(chunk)
    return {
        "path": dat_path,
        "offset": offset,
        "size": size,
        "sha1": digest.hexdigest(),
    }


def verify_iso_dat_files(iso: Path, specs: list[PackageStageSpec]) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    failures: list[str] = []
    for spec in specs:
        if spec.dat_path is None:
            continue
        entry: dict[str, Any] = {
            "slot_index": spec.slot_index,
            "custom_stage_sss_slot": spec.slot_index,
            "stage_slug": spec.slug,
            "dat_path": spec.dat_path,
            "expected_path": spec.dat_path,
            "expected_iso_dat_path": spec.iso_dat_path,
            "expected_sha1": spec.iso_dat_sha1,
            "expected_size": spec.iso_dat_size,
            "actual": None,
            "ok": False,
        }
        path_ok = spec.iso_dat_path in (None, spec.dat_path)
        entry["path_ok"] = path_ok
        if not path_ok:
            failures.append(
                f"slot {spec.slot_index} iso_dat.path {spec.iso_dat_path!r} "
                f"!= expected {spec.dat_path!r}"
            )
        if spec.iso_dat_sha1 is None or spec.iso_dat_size is None:
            failures.append(
                f"slot {spec.slot_index} {spec.dat_path} missing iso_dat sha1/size evidence"
            )
            entry["error"] = "missing iso_dat sha1/size evidence"
            entries.append(entry)
            continue
        try:
            actual = iso_file_manifest(iso, spec.dat_path)
            entry["actual"] = actual
            size_ok = spec.iso_dat_size is None or actual["size"] == spec.iso_dat_size
            sha1_ok = spec.iso_dat_sha1 is None or actual["sha1"] == spec.iso_dat_sha1
            entry["ok"] = path_ok and size_ok and sha1_ok
            if not size_ok:
                failures.append(
                    f"slot {spec.slot_index} {spec.dat_path} size "
                    f"{actual['size']} != expected {spec.iso_dat_size}"
                )
            if not sha1_ok:
                failures.append(
                    f"slot {spec.slot_index} {spec.dat_path} sha1 "
                    f"{actual['sha1']} != expected {spec.iso_dat_sha1}"
                )
        except Exception as exc:  # noqa: BLE001 - preserve verifier details in report.
            entry["error"] = str(exc)
            failures.append(f"slot {spec.slot_index} {spec.dat_path}: {exc}")
        entries.append(entry)
    return {
        "ok": not failures,
        "checked_count": len(entries),
        "entries": entries,
        "failures": failures,
    }


def _authored_stage_landmarks(stage_json: Path) -> dict[str, Any]:
    _dat_parser, stage_builder, stage_templates = build_stage_iso.import_stage_modules()
    stage_data = json.loads(stage_json.read_text())
    stage_def = stage_builder.normalize_stage_def(stage_data)
    base_stage = stage_templates.normalize_stage_id(stage_def.get("baseStage"))
    return {
        "base_stage": base_stage,
        "spawns": list(stage_def.get("spawns", [])),
        "respawns": list(stage_def.get("respawns", [])),
        "camera_bounds": stage_def.get("camera_bounds"),
        "blast_zone": stage_def.get("blast_zone"),
    }


def _uses_preserved_source_landmarks(stage_data: dict[str, Any]) -> bool:
    imported_stage = stage_data.get("importedStage")
    if not isinstance(imported_stage, dict):
        return False
    if imported_stage.get("preserveSourceVisuals") is False:
        return False
    return bool(imported_stage.get("assetId") or imported_stage.get("id"))


def _point_xy(point: Any) -> dict[str, float] | None:
    if not isinstance(point, dict):
        return None
    try:
        return {"x": float(point["x"]), "y": float(point["y"])}
    except (KeyError, TypeError, ValueError):
        return None


def _desc0_child_chain_landmarks(dat: Any) -> tuple[list[dict[str, Any]], list[str]]:
    failures: list[str] = []
    map_head = dat.get_map_head()
    if map_head is None:
        return [], ["DAT has no map_head root"]
    if not getattr(map_head, "model_descs", None):
        return [], ["map_head has no model descriptors"]
    root = map_head.model_descs[0].joint_ptr
    if not isinstance(root, int) or root <= 0:
        return [], ["map_head desc[0] has no joint root"]
    if root >= dat.data_block_size:
        return [], [f"map_head desc[0] joint root 0x{root:x} is out of data block"]

    chain: list[dict[str, Any]] = []
    visited: set[int] = set()
    offset = dat.u32(root + 0x08)
    while offset != 0 and offset < dat.data_block_size and offset not in visited:
        visited.add(offset)
        chain.append(
            {
                "data_offset": offset,
                "x": float(dat.f32(offset + 0x2C)),
                "y": float(dat.f32(offset + 0x30)),
            }
        )
        offset = dat.u32(offset + 0x0C)
    if not chain:
        failures.append("map_head desc[0] root has no child landmark chain")
    return chain, failures


def _map_head_x280_landmarks(dat: Any) -> tuple[dict[int, dict[str, Any]], list[str]]:
    failures: list[str] = []
    map_head = dat.root_map.get("map_head")
    if map_head is None:
        return {}, ["DAT has no map_head root"]
    table_ptr = dat.u32(map_head + 0x00)
    table_count = dat.u32(map_head + 0x04)
    if table_ptr == 0 or table_ptr >= dat.data_block_size:
        return {}, [f"map_head x280 table pointer 0x{table_ptr:x} is invalid"]

    landmarks: dict[int, dict[str, Any]] = {}
    for entry_index in range(table_count):
        entry = table_ptr + entry_index * 0x0C
        if entry + 0x0C > dat.data_block_size:
            failures.append(f"x280 table entry {entry_index} is out of data block")
            continue
        root = dat.u32(entry + 0x00)
        point_list = dat.u32(entry + 0x04)
        point_count = dat.u32(entry + 0x08)
        if root == 0:
            continue
        if root >= dat.data_block_size or (point_count and point_list >= dat.data_block_size):
            failures.append(
                f"x280 table entry {entry_index} has invalid root/list pointers"
            )
            continue
        order = dat.walk_jobj_tree(root, max_depth=32)
        for point_index in range(point_count):
            item = point_list + point_index * 4
            if item + 4 > dat.data_block_size:
                failures.append(
                    f"x280 table entry {entry_index} point {point_index} is out of data block"
                )
                continue
            node_index = dat.s16(item + 0x00)
            x280_index = dat.s16(item + 0x02)
            if node_index < 0 or node_index >= len(order):
                failures.append(
                    f"x280 index {x280_index} references missing node index {node_index}"
                )
                continue
            node = order[node_index]
            if x280_index in landmarks:
                failures.append(f"duplicate x280 landmark index {x280_index}")
                continue
            landmarks[x280_index] = {
                "data_offset": int(node.offset),
                "x": float(node.tx),
                "y": float(node.ty),
                "entry_index": entry_index,
                "point_index": point_index,
                "node_index": node_index,
                "x280_index": x280_index,
            }
    return landmarks, failures


def _landmark_entry(
    *,
    kind: str,
    index: int,
    source_index: int,
    expected: dict[str, float] | None,
    observed: dict[str, Any] | None,
    tolerance: float,
) -> dict[str, Any]:
    if expected is None:
        return {
            "kind": kind,
            "index": index,
            "source_index": source_index,
            "expected": None,
            "observed": observed,
            "delta": None,
            "ok": False,
            "failure": f"{kind} {index} has no authored x/y coordinates",
        }
    if observed is None:
        return {
            "kind": kind,
            "index": index,
            "source_index": source_index,
            "expected": expected,
            "observed": None,
            "delta": None,
            "ok": False,
            "failure": f"{kind} {index} missing DAT landmark at source index {source_index}",
        }
    delta = {
        "x": round(float(observed["x"]) - expected["x"], 6),
        "y": round(float(observed["y"]) - expected["y"], 6),
    }
    ok = abs(delta["x"]) <= tolerance and abs(delta["y"]) <= tolerance
    failure = None
    if not ok:
        failure = (
            f"{kind} {index} DAT landmark ({observed['x']:.4f}, {observed['y']:.4f}) "
            f"!= authored ({expected['x']:.4f}, {expected['y']:.4f})"
        )
    return {
        "kind": kind,
        "index": index,
        "source_index": source_index,
        "expected": expected,
        "observed": observed,
        "delta": delta,
        "ok": ok,
        "failure": failure,
    }


def _expected_count_failures(points: list[Any], kind: str) -> list[str]:
    failures: list[str] = []
    if len(points) < 4:
        failures.append(f"stage JSON has only {len(points)} authored {kind} points; expected 4")
    elif len(points) > 4:
        failures.append(
            f"stage JSON has {len(points)} authored {kind} points; only first 4 are supported"
        )
    return failures


def build_stage_dat_landmark_report(
    *,
    spec: PackageStageSpec,
    required: bool,
    dry_run: bool = False,
    tolerance: float = DAT_LANDMARK_TOLERANCE,
) -> dict[str, Any]:
    built_dat = file_provenance(spec.built_dat_path) if spec.built_dat_path else None
    base_report: dict[str, Any] = {
        "schema": BUILT_DAT_LANDMARK_SCHEMA,
        "ok": True,
        "required": required,
        "dry_run": dry_run,
        "slot_index": spec.slot_index,
        "stage_slug": spec.slug,
        "stage_json": str(spec.stage_json),
        "built_dat": built_dat,
        "expected_built_dat_sha1": spec.built_dat_sha1,
        "expected_built_dat_size": spec.built_dat_size,
        "parser": None,
        "tolerance": tolerance,
        "checked_count": 0,
        "landmarks": [],
        "failures": [],
    }
    if spec.built_dat_path is None:
        if required:
            base_report["ok"] = False
            base_report["failures"] = ["package summary does not include a built DAT path"]
        else:
            base_report["required"] = False
        return base_report
    if dry_run:
        base_report["required"] = required
        return base_report
    failures: list[str] = []
    if not spec.built_dat_path.is_file():
        failures.append(f"built DAT does not exist: {spec.built_dat_path}")
        base_report["ok"] = False
        base_report["failures"] = failures
        return base_report
    if spec.built_dat_sha1 is not None and built_dat is not None:
        if built_dat.get("sha1") != spec.built_dat_sha1:
            failures.append(
                f"built DAT sha1 {built_dat.get('sha1')!r} != expected {spec.built_dat_sha1!r}"
            )
    if spec.built_dat_size is not None and built_dat is not None:
        if built_dat.get("size") != spec.built_dat_size:
            failures.append(
                f"built DAT size {built_dat.get('size')!r} != expected {spec.built_dat_size!r}"
            )

    dat_parser, _stage_builder, _stage_templates = build_stage_iso.import_stage_modules()
    stage_patcher = stage_visual_probe.load_stage_module("stage_patcher")
    stage_data = json.loads(spec.stage_json.read_text())
    base_stage_id = stage_patcher.normalize_stage_id(stage_data.get("baseStage")) or "battlefield"
    runtime_stage_info_scale = float(
        stage_patcher.runtime_stage_info_scale_for_stage(base_stage_id)
    )
    use_preserved_source_landmarks = _uses_preserved_source_landmarks(stage_data)
    base_report["base_stage_id"] = base_stage_id
    base_report["runtime_stage_info_scale"] = runtime_stage_info_scale
    base_report["preserved_source_landmarks"] = use_preserved_source_landmarks
    authored = _authored_stage_landmarks(spec.stage_json)
    spawns = authored["spawns"]
    respawns = authored["respawns"]
    failures.extend(_expected_count_failures(spawns, "spawn"))
    failures.extend(_expected_count_failures(respawns, "respawn"))

    try:
        dat = dat_parser.DatFile(str(spec.built_dat_path))
        landmarks: list[dict[str, Any]] = []

        def bounds_points(raw_bounds: Any) -> list[dict[str, float] | None]:
            if not isinstance(raw_bounds, dict):
                return []
            try:
                return [
                    {"x": float(raw_bounds["left"]), "y": float(raw_bounds["top"])},
                    {"x": float(raw_bounds["right"]), "y": float(raw_bounds["bottom"])},
                ]
            except (KeyError, TypeError, ValueError):
                return [None, None]

        bounds_targets = (
            ("camera_bounds", authored.get("camera_bounds"), (1, 2)),
            ("blast_zone", authored.get("blast_zone"), (3, 4)),
        )
        if use_preserved_source_landmarks:
            base_report["parser"] = "map_head_desc0_child_chain"
            base_report["chain_parser"] = "map_head_desc0_child_chain"
            chain_landmarks, chain_failures = _desc0_child_chain_landmarks(dat)
            failures.extend(chain_failures)
            for kind, raw_bounds, source_indices in bounds_targets:
                for idx, expected in enumerate(bounds_points(raw_bounds)):
                    source_index = source_indices[idx]
                    observed_point = (
                        chain_landmarks[source_index]
                        if source_index < len(chain_landmarks)
                        else None
                    )
                    entry = _landmark_entry(
                        kind=kind,
                        index=idx,
                        source_index=source_index,
                        expected=expected,
                        observed=observed_point,
                        tolerance=tolerance,
                    )
                    landmarks.append(entry)
                    if not entry["ok"]:
                        failures.append(str(entry["failure"]))
            chain_targets = (
                ("spawn", spawns, 5),
                ("respawn", respawns, 9),
            )
            for kind, points, start_index in chain_targets:
                for idx in range(min(len(points), 4)):
                    source_index = start_index + idx
                    observed_point = (
                        chain_landmarks[source_index]
                        if source_index < len(chain_landmarks)
                        else None
                    )
                    entry = _landmark_entry(
                        kind=kind,
                        index=idx,
                        source_index=source_index,
                        expected=_point_xy(points[idx]),
                        observed=observed_point,
                        tolerance=tolerance,
                    )
                    landmarks.append(entry)
                    if not entry["ok"]:
                        failures.append(str(entry["failure"]))
        else:
            base_report["parser"] = "map_head_x280"
            observed_by_index, parser_failures = _map_head_x280_landmarks(dat)
            failures.extend(parser_failures)

            def world_observed(observed_point: dict[str, Any] | None) -> dict[str, Any] | None:
                if observed_point is None:
                    return None
                world_x, world_y = stage_patcher.stage_info_landmark_world_xy(
                    base_stage_id,
                    observed_point["x"],
                    observed_point["y"],
                )
                normalized = dict(observed_point)
                normalized["local_x"] = observed_point["x"]
                normalized["local_y"] = observed_point["y"]
                normalized["x"] = world_x
                normalized["y"] = world_y
                return normalized

            def observed(kind: str, idx: int) -> tuple[int, dict[str, Any] | None]:
                x280_index = idx if kind == "spawn" else 4 + idx
                return x280_index, world_observed(observed_by_index.get(x280_index))

            for kind, points in (("spawn", spawns), ("respawn", respawns)):
                for idx in range(min(len(points), 4)):
                    source_index, observed_point = observed(kind, idx)
                    entry = _landmark_entry(
                        kind=kind,
                        index=idx,
                        source_index=source_index,
                        expected=_point_xy(points[idx]),
                        observed=observed_point,
                        tolerance=tolerance,
                    )
                    landmarks.append(entry)
                    if not entry["ok"]:
                        failures.append(str(entry["failure"]))

            if any(isinstance(raw_bounds, dict) for _kind, raw_bounds, _indices in bounds_targets):
                base_report["chain_parser"] = "map_head_desc0_child_chain"
                chain_landmarks, chain_failures = _desc0_child_chain_landmarks(dat)
                failures.extend(chain_failures)
                for kind, raw_bounds, source_indices in bounds_targets:
                    for idx, expected in enumerate(bounds_points(raw_bounds)):
                        source_index = source_indices[idx]
                        observed_point = (
                            chain_landmarks[source_index]
                            if source_index < len(chain_landmarks)
                            else None
                        )
                        entry = _landmark_entry(
                            kind=kind,
                            index=idx,
                            source_index=source_index,
                            expected=expected,
                            observed=observed_point,
                            tolerance=tolerance,
                        )
                        landmarks.append(entry)
                        if not entry["ok"]:
                            failures.append(str(entry["failure"]))
        base_report["landmarks"] = landmarks
        base_report["checked_count"] = len(landmarks)
    except Exception as exc:  # noqa: BLE001 - preserve parser failure in JSON.
        failures.append(str(exc))

    base_report["ok"] = not failures
    base_report["failures"] = failures
    return base_report


def _surface_edge_from_value(value: Any) -> dict[str, float] | None:
    if not isinstance(value, dict):
        return None
    edge: dict[str, float] = {}
    for key in ("x0", "y0", "x1", "y1"):
        raw = value.get(key)
        if not isinstance(raw, (int, float)) or not math.isfinite(float(raw)):
            return None
        edge[key] = float(raw)
    return edge


def _dat_line_edge(coll: Any, line_id: int) -> dict[str, float] | None:
    if line_id < 0 or line_id >= len(coll.lines):
        return None
    line = coll.lines[line_id]
    if line.v0 >= len(coll.vertices) or line.v1 >= len(coll.vertices):
        return None
    v0 = coll.vertices[line.v0]
    v1 = coll.vertices[line.v1]
    return {
        "x0": float(v0[0]),
        "y0": float(v0[1]),
        "x1": float(v1[0]),
        "y1": float(v1[1]),
    }


def _union_edges(edges: list[dict[str, float]]) -> dict[str, float] | None:
    if not edges:
        return None
    if len(edges) == 1:
        return dict(edges[0])
    points: list[tuple[float, float]] = []
    for edge in edges:
        points.append((edge["x0"], edge["y0"]))
        points.append((edge["x1"], edge["y1"]))
    left_x, left_y = min(points, key=lambda point: (point[0], point[1]))
    right_x, right_y = max(points, key=lambda point: (point[0], point[1]))
    return {
        "x0": float(left_x),
        "y0": float(left_y),
        "x1": float(right_x),
        "y1": float(right_y),
    }


def _edge_delta(
    expected: dict[str, float],
    observed: dict[str, float],
) -> dict[str, float]:
    return {
        key: round(float(observed[key]) - float(expected[key]), 6)
        for key in ("x0", "y0", "x1", "y1")
    }


def _edge_delta_ok(delta: dict[str, float], tolerance: float) -> bool:
    return all(abs(value) <= tolerance for value in delta.values())


def _surface_entry_visual_report(
    *,
    entry: dict[str, Any],
    coll: Any,
    tolerance: float,
) -> dict[str, Any]:
    failures: list[str] = []
    surface_id = entry.get("surface_id")
    if not isinstance(surface_id, str) or not surface_id:
        failures.append("surface entry has no surface_id")
        surface_id = None
    visual_kind = entry.get("visual_kind")
    if visual_kind not in {
        "solid",
        "platform",
        "surface_line",
        "explicit_collision_segment",
        "native_base_prefab",
    }:
        failures.append(f"unsupported visual_kind {visual_kind!r}")
    expected_edge = _surface_edge_from_value(entry.get("collision_edge"))
    if expected_edge is None:
        failures.append("surface entry has no valid collision_edge")
    visual_edge = _surface_edge_from_value(entry.get("visual_edge"))
    if visual_edge is None:
        failures.append("surface entry has no valid visual_edge")
    line_ids = _line_ids_from_value(entry.get("line_ids"))
    if not line_ids:
        failures.append("surface entry has no collision line_ids")
    if len(set(line_ids)) != len(line_ids):
        failures.append(f"surface entry has duplicate line_ids {list(line_ids)}")
    raw_expected_directions = entry.get("collision_directions")
    if raw_expected_directions is None:
        expected_directions = [1]
    elif isinstance(raw_expected_directions, list) and all(
        isinstance(value, int) and not isinstance(value, bool)
        for value in raw_expected_directions
    ):
        expected_directions = sorted(set(raw_expected_directions))
    else:
        expected_directions = []
        failures.append("surface entry has invalid collision_directions")

    observed_edges: list[dict[str, float]] = []
    actual_materials: list[int] = []
    actual_directions: list[int] = []
    for line_id in line_ids:
        if line_id < 0 or line_id >= len(coll.lines):
            failures.append(f"line_id {line_id} is outside built DAT line range")
            continue
        line = coll.lines[line_id]
        actual_directions.append(int(line.direction))
        actual_materials.append(int(line.lo_flags) & 0xFF)
        edge = _dat_line_edge(coll, line_id)
        if edge is None:
            failures.append(f"line_id {line_id} has invalid vertex references")
        else:
            observed_edges.append(edge)

    if sorted(set(actual_directions)) != expected_directions:
        failures.append(
            f"built DAT directions {sorted(set(actual_directions))} "
            f"!= expected {expected_directions}"
        )

    observed_edge = _union_edges(observed_edges)
    edge_delta = None
    if expected_edge is not None and observed_edge is not None:
        edge_delta = _edge_delta(expected_edge, observed_edge)
        if not _edge_delta_ok(edge_delta, tolerance):
            failures.append(f"built DAT edge delta {edge_delta} exceeds tolerance {tolerance}")
    elif expected_edge is not None:
        failures.append("surface entry has no observable built DAT collision edge")

    material = entry.get("material")
    collision_materials = entry.get("collision_materials")
    expected_materials: list[int] = []
    if isinstance(material, int):
        expected_materials.append(material)
    if isinstance(collision_materials, list):
        expected_materials.extend(
            value for value in collision_materials if isinstance(value, int)
        )
    expected_materials = sorted(set(expected_materials))
    if not expected_materials:
        failures.append("surface entry has no expected collision material")
    elif sorted(set(actual_materials)) != expected_materials:
        failures.append(
            f"built DAT materials {sorted(set(actual_materials))} "
            f"!= expected {expected_materials}"
        )

    edge_error = entry.get("edge_error")
    if not isinstance(edge_error, (int, float)) or not math.isfinite(float(edge_error)):
        failures.append("surface entry has no finite edge_error")
    elif float(edge_error) > tolerance:
        failures.append(f"surface manifest edge_error {float(edge_error):.4f} exceeds {tolerance:.4f}")
    if entry.get("visual_expected") is not True:
        failures.append("surface entry is not marked visual_expected")
    if entry.get("collision_expected") is not True:
        failures.append("surface entry is not marked collision_expected")
    if entry.get("ok") is not True:
        failures.append("surface manifest entry is not ok")
    raw_failures = entry.get("failures")
    if isinstance(raw_failures, list) and raw_failures:
        failures.extend(str(failure) for failure in raw_failures)

    return {
        "surface_id": surface_id,
        "block_index": entry.get("block_index"),
        "block_type": entry.get("block_type"),
        "visual_kind": visual_kind,
        "visual_edge": visual_edge,
        "expected_collision_edge": expected_edge,
        "observed_collision_edge": observed_edge,
        "edge_delta": edge_delta,
        "line_ids": list(line_ids),
        "expected_collision_directions": expected_directions,
        "line_directions": actual_directions,
        "joint_index": entry.get("joint_index"),
        "motion_index": entry.get("motion_index"),
        "expected_materials": expected_materials,
        "observed_materials": sorted(set(actual_materials)),
        "manifest_edge_error": float(edge_error) if isinstance(edge_error, (int, float)) else None,
        "ok": not failures,
        "failures": failures,
    }


def build_stage_dat_visual_surface_report(
    *,
    spec: PackageStageSpec,
    required: bool,
    dry_run: bool = False,
    tolerance: float = DAT_VISUAL_SURFACE_TOLERANCE,
) -> dict[str, Any]:
    built_dat = file_provenance(spec.built_dat_path) if spec.built_dat_path else None
    has_manifest = isinstance(spec.surface_manifest, dict)
    base_report: dict[str, Any] = {
        "schema": BUILT_DAT_VISUAL_SURFACE_SCHEMA,
        "ok": True,
        "required": required and has_manifest,
        "dry_run": dry_run,
        "slot_index": spec.slot_index,
        "stage_slug": spec.slug,
        "stage_json": str(spec.stage_json),
        "built_dat": built_dat,
        "expected_built_dat_sha1": spec.built_dat_sha1,
        "expected_built_dat_size": spec.built_dat_size,
        "tolerance": tolerance,
        "manifest_present": has_manifest,
        "manifest_schema": spec.surface_manifest.get("schema") if has_manifest else None,
        "manifest_ok": bool(spec.surface_manifest.get("ok")) if has_manifest else None,
        "collision_signature": None,
        "expected_collision_signature": spec.collision_signature,
        "expected_surface_count": 0,
        "checked_count": 0,
        "surfaces": [],
        "failures": [],
    }
    if not has_manifest:
        base_report["required"] = False
        return base_report
    if spec.built_dat_path is None:
        if base_report["required"]:
            base_report["ok"] = False
            base_report["failures"] = ["package summary does not include a built DAT path"]
        return base_report
    if dry_run:
        return base_report

    failures: list[str] = []
    if not spec.built_dat_path.is_file():
        failures.append(f"built DAT does not exist: {spec.built_dat_path}")
    if spec.built_dat_sha1 is not None and built_dat is not None:
        if built_dat.get("sha1") != spec.built_dat_sha1:
            failures.append(
                f"built DAT sha1 {built_dat.get('sha1')!r} != expected {spec.built_dat_sha1!r}"
            )
    if spec.built_dat_size is not None and built_dat is not None:
        if built_dat.get("size") != spec.built_dat_size:
            failures.append(
                f"built DAT size {built_dat.get('size')!r} != expected {spec.built_dat_size!r}"
            )

    manifest = spec.surface_manifest or {}
    if manifest.get("schema") not in (None, "melee.surface_manifest/v1"):
        failures.append(f"unsupported surface manifest schema {manifest.get('schema')!r}")
    if manifest.get("ok") is not True:
        failures.append("surface manifest is not ok")
    raw_failures = manifest.get("failures")
    if isinstance(raw_failures, list) and raw_failures:
        failures.extend(str(failure) for failure in raw_failures)
    raw_entries = manifest.get("entries")
    if not isinstance(raw_entries, list):
        failures.append("surface manifest entries must be a list")
        raw_entries = []
    object_entries = [entry for entry in raw_entries if isinstance(entry, dict)]
    if len(object_entries) != len(raw_entries):
        failures.append(f"surface manifest has {len(raw_entries) - len(object_entries)} non-object entries")

    if spec.built_dat_path.is_file():
        try:
            dat_parser, _stage_builder, _stage_templates = build_stage_iso.import_stage_modules()
            stage_patcher = stage_visual_probe.load_stage_module("stage_patcher")
            dat = dat_parser.DatFile(str(spec.built_dat_path))
            coll = dat.get_coll_data()
            if coll is None:
                failures.append("built DAT has no coll_data root")
                surfaces: list[dict[str, Any]] = []
            else:
                collision_input = build_stage_iso.dat_collision_to_signature_input(coll)
                signature = stage_patcher.generate_collision_signature(collision_input)
                base_report["collision_signature"] = signature
                expected_signature = spec.collision_signature
                if isinstance(expected_signature, dict):
                    expected_hash = expected_signature.get("hash")
                    if expected_hash and signature.get("hash") != expected_hash:
                        failures.append(
                            f"built DAT collision hash {signature.get('hash')!r} "
                            f"!= expected {expected_hash!r}"
                        )
                surfaces = [
                    _surface_entry_visual_report(
                        entry=entry,
                        coll=coll,
                        tolerance=tolerance,
                    )
                    for entry in object_entries
                ]
                for surface in surfaces:
                    failures.extend(
                        f"surface {surface.get('surface_id') or '<missing>'}: {failure}"
                        for failure in surface["failures"]
                    )
        except Exception as exc:  # noqa: BLE001 - preserve parser detail in package report.
            surfaces = []
            failures.append(f"built DAT visual surface parser failed: {exc}")
    else:
        surfaces = []

    if base_report["required"] and not object_entries:
        failures.append("surface manifest has no visual surface entries")
    base_report["expected_surface_count"] = len(object_entries)
    base_report["checked_count"] = sum(1 for surface in surfaces if surface["ok"])
    base_report["surfaces"] = surfaces
    base_report["failures"] = failures
    base_report["ok"] = not failures
    return base_report


def _motion_float(motion: dict[str, Any], key: str, default: float = 0.0) -> float:
    value = motion.get(key, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _motion_int(motion: dict[str, Any], key: str, default: int = 0) -> int:
    value = motion.get(key, default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def events_for_motion_index(
    events: list[dict[str, Any]],
    motion_index: int,
) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "stage_platform.state":
            filtered.append(event)
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        try:
            event_motion_index = int(payload.get("motion_index", -1))
        except (TypeError, ValueError):
            continue
        if event_motion_index == motion_index:
            filtered.append(event)
    return filtered


def authored_motion_spans(motion: dict[str, Any]) -> tuple[float, float]:
    path_points = motion.get("path_points")
    if isinstance(path_points, list) and path_points:
        xs: list[float] = []
        ys: list[float] = []
        for point in path_points:
            if not isinstance(point, dict):
                continue
            xs.append(_motion_float(point, "x"))
            ys.append(_motion_float(point, "y"))
        if xs and ys:
            return max(xs) - min(xs), max(ys) - min(ys)
    return (
        abs(_motion_float(motion, "end_x") - _motion_float(motion, "start_x")),
        abs(_motion_float(motion, "end_y") - _motion_float(motion, "start_y")),
    )


def authored_motion_cycle_distance(
    motion: dict[str, Any],
    *,
    motion_type: str,
    x_span: float,
    y_span: float,
) -> float:
    path_points = motion.get("path_points")
    if motion_type == "path" and isinstance(path_points, list) and len(path_points) >= 2:
        points: list[tuple[float, float]] = []
        for point in path_points:
            if not isinstance(point, dict):
                continue
            points.append((_motion_float(point, "x"), _motion_float(point, "y")))
        if len(points) >= 2:
            distance = 0.0
            for start, end in zip(points, points[1:]):
                distance += math.hypot(end[0] - start[0], end[1] - start[1])
            distance += math.hypot(points[0][0] - points[-1][0], points[0][1] - points[-1][1])
            return distance
    return 2.0 * math.hypot(x_span, y_span)


def _surface_edge_length(edge: Any) -> float | None:
    if not isinstance(edge, dict):
        return None
    try:
        x0 = float(edge["x0"])
        y0 = float(edge["y0"])
        x1 = float(edge["x1"])
        y1 = float(edge["y1"])
    except (KeyError, TypeError, ValueError):
        return None
    return math.hypot(x1 - x0, y1 - y0)


def _surface_manifest_entries_for_motion(
    manifest: dict[str, Any] | None,
    motion_index: int,
) -> tuple[dict[str, Any], ...]:
    if not isinstance(manifest, dict):
        return ()
    entries: list[dict[str, Any]] = []
    for entry in manifest.get("entries", []):
        if not isinstance(entry, dict):
            continue
        if entry.get("motion_index") == motion_index:
            entries.append(entry)
    return tuple(entries)


def _motion_path_points(motion: dict[str, Any]) -> list[dict[str, float]]:
    points = motion.get("path_points")
    if not isinstance(points, list):
        return []
    result: list[dict[str, float]] = []
    for point in points:
        if not isinstance(point, dict):
            continue
        result.append({"x": _motion_float(point, "x"), "y": _motion_float(point, "y")})
    return result


def motion_verifier_kwargs(
    platform: dict[str, Any],
    surface_entry: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    motion = platform.get("motion")
    if not isinstance(motion, dict):
        motion = {}
    motion_type = str(motion.get("type") or "linear")
    x_span, y_span = authored_motion_spans(motion)
    path_points = motion.get("path_points")
    path_point_count = len(path_points) if isinstance(path_points, list) else 0

    kwargs: dict[str, Any] = {}
    if x_span > 0.0:
        kwargs["min_span"] = max(0.2, x_span * 0.75)
    elif motion_type == "path":
        kwargs["min_span"] = 0.0
    if y_span > 0.0:
        kwargs["min_y_span"] = max(0.2, y_span * 0.75)
    if motion_type == "path":
        kwargs["min_path_points"] = path_point_count
        kwargs["path_visit_tolerance"] = 8.0
    if motion_type != "path":
        if x_span > 0.0 and y_span <= 0.0:
            kwargs["require_bidirectional_axis"] = "x"
        elif y_span > 0.0 and x_span <= 0.0:
            kwargs["min_span"] = 0.0
            kwargs["require_bidirectional_axis"] = "y"
        else:
            kwargs["require_bidirectional_axis"] = "either"
    period = _motion_float(motion, "period", 0.0)
    cycle_distance = authored_motion_cycle_distance(
        motion,
        motion_type=motion_type,
        x_span=x_span,
        y_span=y_span,
    )
    if period > 0.0 and cycle_distance > 0.0:
        # Player telemetry reports per-frame position deltas, not the 15-frame
        # sampled platform delta. Slow authored platforms can carry a fighter
        # by less than the historical fixed 0.2 threshold while still proving
        # real carried contact on the moving floor.
        expected_speed = cycle_distance / period
        kwargs["min_delta"] = max(0.05, min(0.2, expected_speed * 0.4))
    expected_length = (
        _surface_edge_length(surface_entry.get("collision_edge"))
        if isinstance(surface_entry, dict)
        else None
    )
    if expected_length is not None:
        kwargs["expected_length"] = expected_length
        kwargs["length_tolerance"] = 0.75
    expected_material = (
        surface_entry.get("material") if isinstance(surface_entry, dict) else None
    )
    if isinstance(expected_material, int) and not isinstance(expected_material, bool):
        kwargs["expected_material"] = expected_material
    if isinstance(surface_entry, dict):
        expected_line_ids = _line_ids_from_value(surface_entry.get("line_ids"))
        if expected_line_ids:
            kwargs["expected_line_ids"] = list(expected_line_ids)
        expected_joint_index = surface_entry.get("joint_index")
        if isinstance(expected_joint_index, int) and not isinstance(expected_joint_index, bool):
            kwargs["expected_joint_index"] = expected_joint_index
        kwargs["expected_authored_start"] = {
            "x": _motion_float(motion, "start_x"),
            "y": _motion_float(motion, "start_y"),
        }
        kwargs["expected_authored_end"] = {
            "x": _motion_float(motion, "end_x"),
            "y": _motion_float(motion, "end_y"),
        }
        if "period" in motion:
            kwargs["expected_period"] = _motion_int(motion, "period")
        if "phase" in motion:
            kwargs["expected_phase"] = _motion_int(motion, "phase")
        authored_path_points = _motion_path_points(motion)
        if authored_path_points:
            kwargs["expected_path_points"] = authored_path_points

    expectation = {
        "motion_type": motion_type,
        "expected_path_point_count": path_point_count,
        "expected_x_span": round(x_span, 4),
        "expected_y_span": round(y_span, 4),
        "expected_length": (
            None if expected_length is None else round(expected_length, 4)
        ),
        "expected_material": kwargs.get("expected_material"),
        "expected_line_ids": kwargs.get("expected_line_ids"),
        "expected_joint_index": kwargs.get("expected_joint_index"),
        "expected_period": kwargs.get("expected_period"),
        "expected_phase": kwargs.get("expected_phase"),
        "expected_authored_start": kwargs.get("expected_authored_start"),
        "expected_authored_end": kwargs.get("expected_authored_end"),
        "expected_authored_path_points": kwargs.get("expected_path_points", []),
        "surface_id": (
            surface_entry.get("surface_id")
            if isinstance(surface_entry, dict)
            and isinstance(surface_entry.get("surface_id"), str)
            else None
        ),
        "min_span": kwargs.get("min_span"),
        "min_y_span": kwargs.get("min_y_span", 0.0),
        "min_path_points": kwargs.get("min_path_points", 0),
        "path_visit_tolerance": kwargs.get("path_visit_tolerance", 8.0),
        "require_bidirectional_axis": kwargs.get("require_bidirectional_axis", "x"),
        "min_player_delta": kwargs.get("min_delta", 0.2),
    }
    return kwargs, expectation


def stage_motion_platforms_from_json(stage_json: Path) -> tuple[dict[str, Any], ...]:
    stage_data = json.loads(stage_json.read_text())
    return tuple(build_stage_iso.stage_motion_platforms(stage_data))


def motion_platforms_for_spec(spec: PackageStageSpec) -> tuple[dict[str, Any], ...]:
    if spec.motion_platforms:
        return spec.motion_platforms
    return stage_motion_platforms_from_json(spec.stage_json)


def verify_stage_motion_runtime(
    *,
    events_path: Path,
    spec: PackageStageSpec,
    dry_run: bool = False,
) -> dict[str, Any]:
    try:
        motion_platforms = motion_platforms_for_spec(spec)
    except Exception as exc:  # noqa: BLE001 - preserve metadata errors in report.
        return {
            "ok": False,
            "required": True,
            "checked_count": 0,
            "failures": [f"motion metadata error: {exc}"],
            "platforms": [],
        }
    if not motion_platforms:
        return {
            "ok": True,
            "required": False,
            "checked_count": 0,
            "failures": [],
            "platforms": [],
        }
    if dry_run:
        return {
            "ok": True,
            "required": True,
            "checked_count": 0,
            "failures": [],
            "platforms": [],
            "dry_run": True,
        }
    if not events_path.is_file():
        return {
            "ok": False,
            "required": True,
            "checked_count": 0,
            "failures": [f"events file was not written: {events_path}"],
            "platforms": [],
        }

    events = verify_moving_platform_runtime.load_events(events_path)
    platforms: list[dict[str, Any]] = []
    failures: list[str] = []
    for motion_index, platform in enumerate(motion_platforms):
        surface_entries = _surface_manifest_entries_for_motion(spec.surface_manifest, motion_index)
        surface_entry = surface_entries[0] if len(surface_entries) == 1 else None
        kwargs, expectation = motion_verifier_kwargs(platform, surface_entry)
        platform_report: dict[str, Any] = {
            "ok": False,
            "motion_index": motion_index,
            "block_index": platform.get("block_index"),
            "child_index": platform.get("child_index"),
            "joint_index": platform.get("joint_index"),
            **expectation,
            "verify_report": None,
            "error": None,
        }
        if isinstance(spec.surface_manifest, dict) and len(surface_entries) != 1:
            platform_report["error"] = (
                f"expected exactly one surface_manifest entry for motion_index "
                f"{motion_index}, got {len(surface_entries)}"
            )
            failures.append(f"motion platform {motion_index}: {platform_report['error']}")
            platforms.append(platform_report)
            continue
        try:
            verify_report = verify_moving_platform_runtime.verify_events(
                events_for_motion_index(events, motion_index),
                stage_key=spec.stage_key,
                internal_stage_id=spec.runtime_stage_id or spec.physical_stage_id,
                custom_stage_sss_slot=spec.slot_index,
                custom_stage_dat_path=spec.dat_path,
                motion_index=motion_index,
                **kwargs,
            )
            platform_report["ok"] = True
            platform_report["verify_report"] = verify_report
        except Exception as exc:  # noqa: BLE001 - preserve verifier details in package report.
            platform_report["error"] = str(exc)
            failures.append(f"motion platform {motion_index}: {exc}")
        platforms.append(platform_report)

    return {
        "ok": not failures,
        "required": True,
        "checked_count": len(platforms),
        "failures": failures,
        "platforms": platforms,
    }


def _surface_manifest_entries(
    manifest: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    if not isinstance(manifest, dict):
        return {}
    entries: dict[str, dict[str, Any]] = {}
    for entry in manifest.get("entries", []):
        if not isinstance(entry, dict):
            continue
        surface_id = entry.get("surface_id")
        if isinstance(surface_id, str) and surface_id:
            entries[surface_id] = entry
    return entries


def _line_ids_from_value(value: Any) -> tuple[int, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(line_id for line_id in value if isinstance(line_id, int))


def summarize_surface_identity(
    report: list[dict[str, Any]],
    manifest: dict[str, Any] | None,
) -> dict[str, Any]:
    entries = _surface_manifest_entries(manifest)
    if not entries:
        return {
            "ok": True,
            "required": False,
            "checked_count": 0,
            "expected_count": 0,
            "failures": [],
        }

    failures: list[str] = []
    observed: set[str] = set()
    for item in report:
        target = str(item.get("target"))
        block_type = str(item.get("block_type", ""))
        surface_id = item.get("surface_id")
        if not isinstance(surface_id, str) or not surface_id:
            if not block_type.startswith("native_"):
                failures.append(
                    f"target {target} missing manifest-backed expected surface identity"
                )
            continue
        entry = entries.get(surface_id)
        if entry is None:
            failures.append(f"target {target} reported unknown surface_id {surface_id}")
            continue
        observed.add(surface_id)
        expected_line_ids = _line_ids_from_value(entry.get("line_ids"))
        reported_line_ids = _line_ids_from_value(item.get("manifest_line_ids"))
        if expected_line_ids != reported_line_ids:
            failures.append(
                f"target {target} surface {surface_id} reported line_ids "
                f"{list(reported_line_ids)} expected {list(expected_line_ids)}"
            )
        if item.get("manifest_line_matches") is False:
            failures.append(
                f"target {target} did not land on a manifest line for {surface_id}"
            )

    for surface_id in sorted(set(entries) - observed):
        failures.append(f"manifest surface {surface_id} was not probed")

    return {
        "ok": not failures,
        "required": True,
        "checked_count": len(observed),
        "expected_count": len(entries),
        "failures": failures,
    }


def summarize_visual_pixel_report(report: list[dict[str, Any]]) -> dict[str, Any]:
    failures: list[str] = []
    failed_targets: list[str] = []
    checked_count = 0
    for item in report:
        target = str(item.get("target"))
        visual = item.get("visual")
        if not isinstance(visual, dict):
            failures.append(f"target {target} missing visual pixel report")
            failed_targets.append(target)
            continue
        checked_count += 1
        if not bool(item.get("visual_ok")):
            item_failures = item.get("visual_failures")
            if not isinstance(item_failures, list):
                item_failures = visual.get("failures")
            details = (
                "; ".join(str(failure) for failure in item_failures)
                if isinstance(item_failures, list) and item_failures
                else "visual_ok is false"
            )
            failures.append(f"target {target}: {details}")
            failed_targets.append(target)

    return {
        "ok": not failures and checked_count == len(report) and bool(report),
        "required": True,
        "checked_count": checked_count,
        "failure_count": len(failed_targets),
        "failed_targets": failed_targets,
        "failures": failures,
    }


def summarize_custom_traction_report(
    report: list[dict[str, Any]],
    *,
    tolerance: float = 0.005,
) -> dict[str, Any]:
    failures: list[str] = []
    targets: list[dict[str, Any]] = []
    for item in report:
        expected = item.get("expected_custom_traction")
        if expected is None:
            continue
        target = str(item.get("target"))
        observed = item.get("floor_custom_traction")
        material = item.get("floor_material")
        expected_material = item.get("expected_material")
        target_report = {
            "target": target,
            "expected_custom_traction": expected,
            "floor_custom_traction": observed,
            "expected_material": expected_material,
            "floor_material": material,
            "telemetry_ok": bool(item.get("telemetry_ok")),
            "ok": False,
        }
        if not isinstance(observed, (int, float)) or isinstance(observed, bool):
            failures.append(
                f"target {target}: floor_custom_traction {observed!r} is not numeric"
            )
        elif not isinstance(expected, (int, float)) or isinstance(expected, bool):
            failures.append(
                f"target {target}: expected_custom_traction {expected!r} is not numeric"
            )
        elif abs(float(observed) - float(expected)) > tolerance:
            failures.append(
                f"target {target}: floor_custom_traction {observed!r} != "
                f"expected {expected!r}"
            )
        elif material != expected_material:
            failures.append(
                f"target {target}: floor_material {material!r} != expected "
                f"{expected_material!r}"
            )
        elif not bool(item.get("telemetry_ok")):
            failures.append(f"target {target}: traction target telemetry_ok is false")
        else:
            target_report["ok"] = True
        targets.append(target_report)

    return {
        "schema": "melee.stage_package_custom_traction_report/v1",
        "ok": not failures,
        "required": bool(targets),
        "checked_count": len(targets),
        "tolerance": tolerance,
        "targets": targets,
        "failures": failures,
    }


def _event_payloads(events_path: Path, kind: str) -> list[dict[str, Any]]:
    if not events_path.is_file():
        return []
    payloads: list[dict[str, Any]] = []
    for event in verify_stage_select_navigation.load_events(events_path):
        if event.get("kind") != kind:
            continue
        payload = event.get("payload")
        if isinstance(payload, dict):
            payloads.append({"frame": event.get("frame"), **payload})
    return payloads


def _signature_identity(signature: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(signature, dict):
        return {}
    keys = (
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
    return {key: signature.get(key) for key in keys if key in signature}


def stage_select_metadata(spec: PackageStageSpec) -> dict[str, Any]:
    return {
        "package_index": spec.package_index,
        "slot_index": spec.slot_index,
        "slot_id": spec.slot_id,
        "slot_label": spec.slot_label,
        "custom_stage_sss_slot": spec.slot_index,
        "custom_dat_name": spec.custom_dat_name,
        "custom_dat_path": spec.dat_path,
        "menu_name": spec.menu_name,
        "menu_icon": spec.menu_icon,
        "menu_color": list(spec.menu_color) if spec.menu_color is not None else None,
        "menu_style": spec.menu_style,
        "stage_select_load_id": spec.load_id,
        "runtime_stage_id": spec.runtime_stage_id,
        "physical_stage_id": spec.physical_stage_id,
        "runtime_target_name": spec.runtime_target_name,
        "stage_key": spec.stage_key,
        "thumbnail": spec.thumbnail,
        "thumbnail_path": str(spec.thumbnail_path) if spec.thumbnail_path is not None else None,
        "thumbnail_sha1": spec.thumbnail_sha1,
        "thumbnail_source_sha1": spec.thumbnail_source_sha1,
        "thumbnail_texture": {
            "format": spec.thumbnail_texture_format,
            "size": spec.thumbnail_texture_size,
            "sha1": spec.thumbnail_sha1,
        }
        if (
            spec.thumbnail_texture_format is not None
            or spec.thumbnail_texture_size is not None
            or spec.thumbnail_sha1 is not None
        )
        else None,
    }


def verify_stage_runtime_collision_signature(
    *,
    events_path: Path,
    spec: PackageStageSpec,
    required: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    expected = verify_stage_runtime_collision.signature_identity(spec.collision_signature)
    if not expected:
        return {
            "ok": not required,
            "required": required,
            "checked_count": 0,
            "failures": [
                f"package stage slot {spec.slot_index} has no collision_signature"
            ]
            if required
            else [],
        }
    if dry_run:
        return {
            "ok": True,
            "required": True,
            "checked_count": 0,
            "failures": [],
            "expected": expected,
            "dry_run": True,
        }
    if not events_path.is_file():
        return {
            "ok": False,
            "required": True,
            "checked_count": 0,
            "failures": [f"events file was not written: {events_path}"],
            "expected": expected,
            "observed": None,
        }

    expected_internal_stage_id = spec.runtime_stage_id or spec.physical_stage_id
    report = verify_stage_runtime_collision.verify_events(
        verify_stage_runtime_collision.load_events(events_path),
        expected_signature=expected,
        scene_key="training_match",
        custom_stage_sss_slot=spec.slot_index,
        custom_stage_dat_path=spec.dat_path,
        stage_select_load_id=spec.load_id,
        internal_stage_id=expected_internal_stage_id,
        stage_key=spec.stage_key,
        require_stage_identity_latched=True,
        min_rows=2,
        require_signature_stable=True,
    )
    return {
        **report,
        "required": True,
        "checked_count": report.get("matching_rows", 0),
        "slot_index": spec.slot_index,
        "dat_path": spec.dat_path,
    }


def package_slot_provenance(spec: PackageStageSpec) -> dict[str, Any]:
    return {
        "package_index": spec.package_index,
        "custom_stage_sss_slot": spec.slot_index,
        "slot_id": spec.slot_id,
        "slot_label": spec.slot_label,
        "stage_slug": spec.slug,
        "stage_name": spec.stage_name,
        "stage_json": str(spec.stage_json),
        "menu_name": spec.menu_name,
        "menu_icon": spec.menu_icon,
        "menu_color": list(spec.menu_color) if spec.menu_color is not None else None,
        "menu_style": spec.menu_style,
        "custom_dat_name": spec.custom_dat_name,
        "expected_dat_path": spec.dat_path,
        "built_dat_path": str(spec.built_dat_path) if spec.built_dat_path else None,
        "built_dat_sha1": spec.built_dat_sha1,
        "built_dat_size": spec.built_dat_size,
        "expected_iso_dat_path": spec.iso_dat_path,
        "expected_dat_sha1": spec.iso_dat_sha1,
        "expected_dat_size": spec.iso_dat_size,
        "expected_stage_select_load_id": spec.load_id,
        "expected_internal_stage_id": spec.runtime_stage_id or spec.physical_stage_id,
        "expected_runtime_stage_id": spec.runtime_stage_id,
        "expected_physical_stage_id": spec.physical_stage_id,
        "expected_runtime_target_name": spec.runtime_target_name,
        "expected_stage_key": spec.stage_key,
        "thumbnail": spec.thumbnail,
        "thumbnail_path": str(spec.thumbnail_path) if spec.thumbnail_path else None,
        "thumbnail_sha1": spec.thumbnail_sha1,
        "thumbnail_source_sha1": spec.thumbnail_source_sha1,
        "thumbnail_texture_format": spec.thumbnail_texture_format,
        "thumbnail_texture_size": spec.thumbnail_texture_size,
        "stage_select_metadata": stage_select_metadata(spec),
    }


def spawn_report_assertion_raw(spec: PackageStageSpec) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "id": f"spawn_slot_{spec.slot_index}",
        "type": "spawn_positions",
        "scene_key": "training_match",
        "custom_stage_sss_slot": spec.slot_index,
        "stage_json": str(spec.stage_json),
        "require_stage_identity_latched": True,
        "frame_window": 600,
        "tolerance": 12.0,
        # Package probes enter Training Mode, which only materializes P1 and
        # one CPU. VS-mode coverage can assert all four authored starts later.
        "ports": [1, 2],
    }
    if spec.dat_path is not None:
        raw["custom_stage_dat_path"] = spec.dat_path
    if spec.load_id is not None:
        raw["stage_select_load_id"] = spec.load_id
    expected_internal_stage_id = spec.runtime_stage_id or spec.physical_stage_id
    if expected_internal_stage_id is not None:
        raw["internal_stage_id"] = expected_internal_stage_id
    if spec.stage_key is not None:
        raw["stage_key"] = spec.stage_key
    return raw


def build_stage_spawn_report(
    *,
    events_path: Path,
    spec: PackageStageSpec,
    dry_run: bool = False,
    required: bool = False,
) -> dict[str, Any]:
    if dry_run:
        return {
            "schema": "melee.stage_package_spawn_report/v1",
            "ok": True,
            "required": required,
            "dry_run": True,
            "slot_index": spec.slot_index,
            "stage_slug": spec.slug,
            "events": str(events_path),
            "source_expected_ports": [1, 2, 3, 4],
            "runtime_required_ports": [1, 2],
            "runtime_observed_ports": [],
            "runtime_unverified_ports": [3, 4],
            "runtime_coverage": "partial_active_ports",
            "failures": [],
        }
    if not events_path.is_file():
        return {
            "schema": "melee.stage_package_spawn_report/v1",
            "ok": False,
            "required": required,
            "dry_run": False,
            "slot_index": spec.slot_index,
            "stage_slug": spec.slug,
            "events": str(events_path),
            "source_expected_ports": [1, 2, 3, 4],
            "runtime_required_ports": [1, 2],
            "runtime_observed_ports": [],
            "runtime_unverified_ports": [3, 4],
            "runtime_coverage": "partial_active_ports",
            "failures": [f"events file does not exist: {events_path}"],
        }
    raw = spawn_report_assertion_raw(spec)
    assertion = dolphin_agent.ScenarioAssertion(
        raw=raw,
        id=str(raw["id"]),
        kind="spawn_positions",
    )
    try:
        dolphin_agent.validate_assertion(assertion)
        report = dolphin_agent.spawn_positions_assertion_report(
            assertion,
            events_path=events_path,
            root=ROOT,
        )
    except Exception as exc:  # noqa: BLE001 - preserve verifier failure as JSON.
        report = {
            "schema": "melee.spawn_positions_report/v1",
            "ok": False,
            "failures": [str(exc)],
        }
    source_expected_ports = [1, 2, 3, 4]
    runtime_required_ports = list(raw.get("ports", []))
    runtime_observed_ports = [
        int(item["port"])
        for item in report.get("ports", [])
        if item.get("observed") is not None and item.get("port") is not None
    ]
    runtime_unverified_ports = [
        port for port in source_expected_ports if port not in runtime_required_ports
    ]
    return {
        "schema": "melee.stage_package_spawn_report/v1",
        "ok": bool(report.get("ok")),
        "required": required,
        "dry_run": False,
        "slot_index": spec.slot_index,
        "stage_slug": spec.slug,
        "events": str(events_path),
        "assertion": raw,
        "source_expected_ports": source_expected_ports,
        "runtime_required_ports": runtime_required_ports,
        "runtime_observed_ports": runtime_observed_ports,
        "runtime_unverified_ports": runtime_unverified_ports,
        "runtime_coverage": (
            "partial_active_ports" if runtime_unverified_ports else "all_authored_ports"
        ),
        "report": report,
        "failures": list(report.get("failures", [])),
    }


def summarize_stage_result(
    *,
    spec: PackageStageSpec,
    command: list[str],
    returncode: int | None,
    output_dir: Path,
    scenario_dir: Path,
    events_path: Path,
    navigation_report: dict[str, Any] | None = None,
    navigation_error: str | None = None,
    video_path: Path | None = None,
    video_ok: bool | None = None,
    video_report: dict[str, Any] | None = None,
    motion_runtime_report: dict[str, Any] | None = None,
    stage_runtime_report: dict[str, Any] | None = None,
    built_dat_landmark_report: dict[str, Any] | None = None,
    built_dat_visual_surface_report: dict[str, Any] | None = None,
    spawn_report: dict[str, Any] | None = None,
    scenario_runner_result_path: Path | None = None,
) -> dict[str, Any]:
    report_path = stage_output_dir(output_dir, spec) / "report.json"
    contact_sheet = stage_output_dir(output_dir, spec) / "contact_sheet.png"
    report = load_stage_report(report_path)
    surface_identity_report = summarize_surface_identity(report, spec.surface_manifest)
    visual_pixel_report = summarize_visual_pixel_report(report)
    custom_traction_report = summarize_custom_traction_report(report)
    scenario_runner_result = load_json_dict(scenario_runner_result_path)
    runner_status = (
        str(scenario_runner_result.get("status"))
        if isinstance(scenario_runner_result, dict)
        and scenario_runner_result.get("status") is not None
        else None
    )
    scenario_runner_required = scenario_runner_result_path is not None
    events = event_summary(events_path)
    failure_class = classify_stage_failure(
        returncode=returncode,
        runner_status=runner_status,
        scenario_runner_required=scenario_runner_required,
        events=events,
        navigation_error=navigation_error,
        visual_pixel_report=visual_pixel_report,
    )
    failed_targets = [
        str(item.get("target"))
        for item in report
        if not bool(item.get("telemetry_ok"))
    ]
    ok = (
        returncode == 0
        and (not scenario_runner_required or runner_status == "ok")
        and bool(report)
        and not failed_targets
        and navigation_error is None
        and video_ok is not False
        and bool(surface_identity_report.get("ok"))
        and bool(visual_pixel_report.get("ok"))
        and bool(custom_traction_report.get("ok"))
        and (motion_runtime_report is None or bool(motion_runtime_report.get("ok")))
        and (stage_runtime_report is None or bool(stage_runtime_report.get("ok")))
        and (
            built_dat_landmark_report is None
            or bool(built_dat_landmark_report.get("ok"))
            or not bool(built_dat_landmark_report.get("required"))
        )
        and (
            built_dat_visual_surface_report is None
            or bool(built_dat_visual_surface_report.get("ok"))
            or not bool(built_dat_visual_surface_report.get("required"))
        )
        and (
            spawn_report is None
            or bool(spawn_report.get("ok"))
            or not bool(spawn_report.get("required"))
        )
    )
    return {
        "slot_index": spec.slot_index,
        "package_index": spec.package_index,
        "stage_slug": spec.slug,
        "stage_json": str(spec.stage_json),
        "stage_json_provenance": file_provenance(spec.stage_json),
        "package_slot_provenance": package_slot_provenance(spec),
        "stage_select_metadata": stage_select_metadata(spec),
        "output_dir": str(stage_output_dir(output_dir, spec)),
        "scenario": str(stage_scenario_path(scenario_dir, spec)),
        "report": str(report_path),
        "contact_sheet": str(contact_sheet),
        "events": str(events_path),
        "event_summary": events,
        "video": str(video_path) if video_path is not None else None,
        "video_ok": video_ok,
        "video_report": video_report,
        "motion_runtime_report": motion_runtime_report,
        "stage_runtime_report": stage_runtime_report,
        "built_dat_landmark_report": built_dat_landmark_report,
        "built_dat_visual_surface_report": built_dat_visual_surface_report,
        "spawn_report": spawn_report,
        "surface_identity": surface_identity_report,
        "visual_pixel_report": visual_pixel_report,
        "custom_traction_report": custom_traction_report,
        "dat_path": spec.dat_path,
        "stage_name": spec.stage_name,
        "menu_name": spec.menu_name,
        "menu_icon": spec.menu_icon,
        "menu_color": list(spec.menu_color) if spec.menu_color is not None else None,
        "menu_style": spec.menu_style,
        "slot_id": spec.slot_id,
        "slot_label": spec.slot_label,
        "custom_dat_name": spec.custom_dat_name,
        "thumbnail_path": str(spec.thumbnail_path) if spec.thumbnail_path else None,
        "thumbnail_sha1": spec.thumbnail_sha1,
        "returncode": returncode,
        "runner_status": runner_status,
        "failure_class": failure_class,
        "scenario_runner_result": (
            str(scenario_runner_result_path) if scenario_runner_result_path is not None else None
        ),
        "scenario_runner_result_provenance": (
            file_provenance(scenario_runner_result_path)
            if scenario_runner_result_path is not None
            else None
        ),
        "dolphin_process": (
            scenario_runner_result.get("dolphin_process")
            if isinstance(scenario_runner_result, dict)
            else None
        ),
        "pending_actions": (
            scenario_runner_result.get("pending_actions")
            if isinstance(scenario_runner_result, dict)
            else None
        ),
        "failed_assertions": (
            scenario_runner_result.get("failed_assertions")
            if isinstance(scenario_runner_result, dict)
            else None
        ),
        "ok": ok,
        "target_count": len(report),
        "telemetry_failure_count": len(failed_targets),
        "failed_targets": failed_targets,
        "visual_pixel_failure_count": int(visual_pixel_report["failure_count"]),
        "visual_pixel_failed_targets": list(visual_pixel_report["failed_targets"]),
        "navigation_report": navigation_report,
        "navigation_error": navigation_error,
        "command": command,
    }


def package_visible_count(specs: list[PackageStageSpec]) -> int:
    return len(package_visible_slots(specs))


def package_visible_slots(specs: list[PackageStageSpec]) -> tuple[int, ...]:
    return custom_sss_layout.normalize_visible_slots(
        sorted({spec.slot_index for spec in specs})
    )


def package_initial_slot(specs: list[PackageStageSpec]) -> int:
    first_slot = min(spec.slot_index for spec in specs)
    for spec in sorted(specs, key=lambda candidate: candidate.slot_index):
        if spec.physical_stage_id == 36:
            return spec.slot_index
    return first_slot


def verify_slot_navigation(
    *,
    events_path: Path,
    spec: PackageStageSpec,
    visible_count: int,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    initial_slot: int = 0,
) -> dict[str, Any]:
    expected_path = stage_visual_probe.slot_path_between_package_slots(
        initial_slot,
        spec.slot_index,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )
    return verify_stage_select_navigation.verify_events(
        verify_stage_select_navigation.load_events(events_path),
        expected_path=expected_path,
        exact_path=True,
        visible_count=visible_count,
        visible_slots=visible_slots,
        selected_slot=spec.slot_index,
        dat_path=spec.dat_path,
        expected_stage_select_load_id=spec.load_id,
        expected_internal_stage_id=spec.runtime_stage_id or spec.physical_stage_id,
        expected_stage_key=spec.stage_key,
        require_stage_identity_latched=True,
        require_normal_hover=True,
        min_match_rows=60,
        min_player_rows=1,
        required_player_ports={1},
    )


def expected_video_path_for_command(command: list[str]) -> Path | None:
    if "--record-video" not in command:
        return None
    try:
        raw_path = command[command.index("--video-path") + 1]
    except (ValueError, IndexError):
        return None
    return Path(raw_path)


def video_artifact_ok(path: Path) -> bool:
    if path.is_dir():
        return any(child.is_file() for child in path.iterdir())
    return path.is_file() and path.stat().st_size > 0


def video_capture_report(events_path: Path, video_path: Path) -> dict[str, Any]:
    resolved_path = str(video_path.resolve())
    started = False
    stopped = False
    stop_was_active = False
    for event in verify_stage_select_navigation.load_events(events_path):
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        if event.get("kind") == "video.started" and payload.get("path") == resolved_path:
            started = True
        elif event.get("kind") == "video.stopped":
            stopped = True
            stop_was_active = payload.get("was_active") is True
    artifact_ok = video_artifact_ok(video_path)
    return {
        "path": resolved_path,
        "artifact_ok": artifact_ok,
        "started": started,
        "stopped": stopped,
        "stop_was_active": stop_was_active,
        "ok": artifact_ok and started and stopped and stop_was_active,
    }


def build_sss_capture_scenario(
    *,
    scenario_path: Path,
    screenshot_path: Path,
    visible_count: int,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    initial_slot: int,
    selected_slot: int,
    loaded_fixture: bool,
) -> None:
    slot_path = stage_visual_probe.slot_path_between_package_slots(
        initial_slot,
        selected_slot,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )
    directions = stage_visual_probe.directions_between_package_slots(
        initial_slot,
        selected_slot,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )
    where = {
        "menu_key": "training_sss",
        "ready": True,
        "minor_scene_leave_latch_raw": 0,
        "slot_index": selected_slot,
        "custom_stage_hover_sss_slot": selected_slot,
        "selection_state": "stage_hover",
        "slot_kind": "stage",
        "lockout": 0,
        "custom_stage_visibility_override_enabled": True,
        "custom_stage_visible_slot_count": visible_count,
    }
    actions: list[dict[str, Any]] = (
        [] if loaded_fixture else stage_visual_probe.cold_boot_training_sss_actions()
    )
    if directions:
        actions.append(
            {
                "id": f"custom_package_sss_route_to_slot_{selected_slot}",
                "type": "script",
                "pad": 1,
                "at": {
                    "kind": "stage_select.state",
                    "where": {
                        "menu_key": "training_sss",
                        "ready": True,
                        "slot_index": initial_slot,
                        "custom_stage_hover_sss_slot": initial_slot,
                        "selection_state": "stage_hover",
                        "slot_kind": "stage",
                        "lockout": 0,
                        "confirm": 0,
                        "start": 0,
                        "scene_pending_raw": 0,
                        "custom_stage_visibility_override_enabled": True,
                        "custom_stage_visible_slot_count": visible_count,
                    },
                    "after_frames": 80,
                },
                "entries": stage_visual_probe.stick_pulse_entries(directions),
            }
        )
    actions.extend(
        [
            {
                "id": "custom_package_sss_screenshot",
                "type": "screenshot",
                "at": {
                    "kind": "stage_select.state",
                    "where": where,
                    "after_frames": 4,
                },
                "path": str(screenshot_path),
            },
            {
                "id": "custom_package_sss_stop",
                "type": "stop",
                "at": {
                    "kind": "screenshot.saved",
                    "where": {
                        "path": str(screenshot_path.expanduser().resolve()),
                    },
                    "after_frames": 12,
                },
            },
            {
                "id": "custom_package_sss_timeout_stop",
                "type": "stop",
                "at": {"frame": 4200},
            },
        ]
    )
    scenario = {
        "timeout_seconds": SSS_CAPTURE_TIMEOUT,
        "description": (
            "Generated package SSS screenshot capture for visual verification. "
            f"Routes custom slot path {slot_path} before capture."
        ),
        "actions": actions,
    }
    scenario_path.parent.mkdir(parents=True, exist_ok=True)
    scenario_path.write_text(json.dumps(scenario, indent=2) + "\n")


def build_sss_capture_command(
    *,
    python: str,
    iso: Path,
    scenario_path: Path,
    load_state: Path | None,
    timeout: int = SSS_CAPTURE_TIMEOUT,
    platform: str = "headless",
    dolphin: Path | None = None,
    offsets: Path | None = None,
    package_summary: Path | None = None,
) -> list[str]:
    command = [
        python,
        str(ROOT / "tools/dolphin_agent.py"),
        "run-scenario",
        "--scenario",
        str(scenario_path),
        "--iso",
        str(iso),
        "--platform",
        platform,
        "--timeout",
        str(timeout),
    ]
    if dolphin is not None:
        command.extend(["--dolphin", str(dolphin)])
    if offsets is not None:
        command.extend(["--offsets", str(offsets)])
    if package_summary is not None:
        command.extend(["--package-summary", str(package_summary)])
    if load_state is not None:
        command.extend(["--load-state", str(load_state)])
    return command


UNIQUE_MENU_METADATA_FLAG_CANDIDATES = (
    "require_unique_menu_metadata",
    "require_unique_stage_select_metadata",
    "require_unique_metadata",
    "require_unique_menu_labels",
)


def _optional_unique_menu_metadata_flag(function: Any) -> str | None:
    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return None
    for name in UNIQUE_MENU_METADATA_FLAG_CANDIDATES:
        if name in parameters:
            return name
    for name in parameters:
        lowered = name.lower()
        if "unique" in lowered and ("menu" in lowered or "metadata" in lowered):
            return name
    return None


def unique_menu_metadata_kwargs(
    function: Any,
    *,
    strict_custom_sss: bool,
    package_summary: Path | None,
    visible_count: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    supported_flag = _optional_unique_menu_metadata_flag(function)
    eligible = (
        strict_custom_sss
        and package_summary is not None
    )
    requested = eligible and supported_flag is not None
    return (
        {supported_flag: True} if requested and supported_flag is not None else {},
        {
            "supported": supported_flag is not None,
            "flag": supported_flag,
            "eligible": eligible,
            "requested": requested,
            "threshold": STRICT_SSS_HIGH_VISIBLE_COUNT_THRESHOLD,
        },
    )


def verify_package_sss_visuals(
    *,
    screenshot: Path,
    output_dir: Path,
    visible_count: int,
    selected_slot: int,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    package_summary: Path | None = None,
    events_path: Path | None = None,
    require_telemetry: bool = False,
    strict_custom_sss: bool = False,
) -> dict[str, Any]:
    if package_summary is not None:
        expected_slots = verify_custom_sss_visuals.expected_slots_from_summary(
            json.loads(package_summary.read_text()),
            summary_root=package_summary.parent,
        )
    else:
        if visible_slots is not None:
            expected_slots = [
                verify_custom_sss_visuals.ExpectedSssSlot(slot_index=slot)
                for slot in custom_sss_layout.normalize_visible_slots(visible_slots)
            ]
        else:
            expected_slots = verify_custom_sss_visuals.expected_slots_from_visible_count(
                visible_count
            )
    unique_kwargs, unique_policy = unique_menu_metadata_kwargs(
        verify_custom_sss_visuals.verify_screenshot,
        strict_custom_sss=strict_custom_sss,
        package_summary=package_summary,
        visible_count=visible_count,
    )
    report = verify_custom_sss_visuals.verify_screenshot(
        screenshot,
        expected_slots,
        selected_slot=selected_slot,
        check_hidden_slots=False,
        color_distance_threshold=(
            STRICT_SSS_COLOR_DISTANCE_THRESHOLD if strict_custom_sss else None
        ),
        require_menu_metadata=strict_custom_sss and package_summary is not None,
        require_icon_style=strict_custom_sss and package_summary is not None,
        require_selected_name=strict_custom_sss,
        require_thumbnail_exact=strict_custom_sss,
        **unique_kwargs,
    )
    report["unique_menu_metadata"] = unique_policy
    if events_path is not None:
        events = verify_custom_sss_visuals.load_json_or_jsonl(events_path)
        telemetry = verify_custom_sss_visuals.verify_telemetry(
            events,
            visible_count=visible_count,
            selected_slot=selected_slot,
            screenshot_path=screenshot,
            require_cursor_alignment=strict_custom_sss,
        )
        report["telemetry"] = telemetry
        if require_telemetry and not telemetry["ok"]:
            report["ok"] = False
            report.setdefault("failures", []).extend(
                f"telemetry: {failure}" for failure in telemetry["failures"]
            )
        metadata_telemetry = verify_custom_sss_visuals.verify_metadata_telemetry(
            events,
            expected_slots,
            visible_count=visible_count,
            screenshot_path=screenshot,
            required=strict_custom_sss and package_summary is not None,
        )
        report["metadata_telemetry"] = metadata_telemetry
        if strict_custom_sss and package_summary is not None and not metadata_telemetry["ok"]:
            report["ok"] = False
            report.setdefault("failures", []).extend(
                f"metadata telemetry: {failure}"
                for failure in metadata_telemetry["failures"]
            )
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "custom_sss_visual_report.json"
    overlay_path = output_dir / "custom_sss_visual_overlay.png"
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    verify_custom_sss_visuals.write_debug_overlay(screenshot, report, overlay_path)
    return {
        "ok": bool(report["ok"]),
        "report": str(report_path),
        "debug_overlay": str(overlay_path),
        "screenshot": str(screenshot),
        "screenshot_provenance": verify_custom_sss_visuals.file_provenance(screenshot),
        "events": str(events_path) if events_path is not None else None,
        "events_provenance": (
            verify_custom_sss_visuals.file_provenance(events_path)
            if events_path is not None
            else None
        ),
        "selected_slot": selected_slot,
        "visible_count": visible_count,
        "visible_slots": (
            list(custom_sss_layout.normalize_visible_slots(visible_slots))
            if visible_slots is not None
            else None
        ),
        "unique_menu_metadata": unique_policy,
        "failures": report.get("failures", []),
    }


def capture_package_sss_visuals(
    *,
    iso: Path,
    load_state: Path | None,
    output_dir: Path,
    scenario_dir: Path,
    visible_count: int,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    initial_slot: int,
    selected_slot: int,
    package_summary: Path | None,
    dry_run: bool,
    timeout: int = SSS_CAPTURE_TIMEOUT,
    platform: str = "headless",
    dolphin: Path | None = None,
    offsets: Path | None = None,
    strict_custom_sss: bool = False,
) -> dict[str, Any]:
    slot_path = stage_visual_probe.slot_path_between_package_slots(
        initial_slot,
        selected_slot,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )
    directions = stage_visual_probe.directions_between_package_slots(
        initial_slot,
        selected_slot,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    scenario_dir.mkdir(parents=True, exist_ok=True)
    screenshot = output_dir / "custom_sss_stage_select.png"
    scenario_path = scenario_dir / "custom_sss_capture.json"
    events_path = output_dir / "custom_sss_stage_select.events.jsonl"
    screenshot.unlink(missing_ok=True)
    events_path.unlink(missing_ok=True)
    build_sss_capture_scenario(
        scenario_path=scenario_path,
        screenshot_path=screenshot,
        visible_count=visible_count,
        visible_slots=visible_slots,
        initial_slot=initial_slot,
        selected_slot=selected_slot,
        loaded_fixture=load_state is not None,
    )
    command = build_sss_capture_command(
        python=sys.executable,
        iso=iso,
        scenario_path=scenario_path,
        load_state=load_state,
        timeout=timeout,
        platform=platform,
        dolphin=dolphin,
        offsets=offsets,
        package_summary=package_summary,
    )
    returncode: int | None = None
    scenario_runner_result_path: Path | None = None
    if dry_run:
        return {
            "ok": True,
            "report": None,
            "debug_overlay": None,
            "screenshot": str(screenshot),
            "screenshot_provenance": verify_custom_sss_visuals.file_provenance(screenshot),
            "events": str(events_path),
            "events_provenance": verify_custom_sss_visuals.file_provenance(events_path),
            "initial_slot": initial_slot,
            "selected_slot": selected_slot,
            "slot_path": slot_path,
            "directions": directions,
            "visible_count": visible_count,
            "visible_slots": (
                list(custom_sss_layout.normalize_visible_slots(visible_slots))
                if visible_slots is not None
                else None
            ),
            "failures": [],
            "capture_command": command,
            "capture_returncode": returncode,
            "scenario_runner_result": None,
            "scenario_runner_result_provenance": None,
            "capture_scenario": str(scenario_path),
            "load_state": str(load_state) if load_state is not None else None,
            "fresh_capture": True,
            "dry_run": True,
            "platform": platform,
            "dolphin": str(dolphin) if dolphin is not None else None,
            "strict_custom_sss": strict_custom_sss,
        }
    if not dry_run:
        stage_visual_probe.clear_stale_runtime_lock()
        runtime_events = ROOT / ".runtime/control/events.jsonl"
        runtime_events.unlink(missing_ok=True)
        clear_last_scenario_result()
        proc = subprocess.run(command, cwd=ROOT)
        returncode = proc.returncode
        scenario_runner_result_path = copy_last_scenario_result(
            output_dir / "custom_sss_scenario_runner_result.json"
        )
        if runtime_events.is_file():
            events_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(runtime_events, events_path)

    try:
        visual_report = verify_package_sss_visuals(
            screenshot=screenshot,
            output_dir=output_dir,
            visible_count=visible_count,
            visible_slots=visible_slots,
            selected_slot=selected_slot,
            package_summary=package_summary,
            events_path=events_path if events_path.is_file() else None,
            require_telemetry=not dry_run,
            strict_custom_sss=strict_custom_sss,
        )
    except Exception as exc:  # noqa: BLE001 - keep capture failures in package JSON.
        visual_report = {
            "ok": False,
            "report": None,
            "debug_overlay": None,
            "screenshot": str(screenshot),
            "screenshot_provenance": verify_custom_sss_visuals.file_provenance(screenshot),
            "events": str(events_path),
            "events_provenance": verify_custom_sss_visuals.file_provenance(events_path),
            "initial_slot": initial_slot,
            "selected_slot": selected_slot,
            "slot_path": slot_path,
            "directions": directions,
            "visible_count": visible_count,
            "visible_slots": (
                list(custom_sss_layout.normalize_visible_slots(visible_slots))
                if visible_slots is not None
                else None
            ),
            "failures": [str(exc)],
        }
    visual_report.update(
        {
            "capture_command": command,
            "capture_returncode": returncode,
            "scenario_runner_result": (
                str(scenario_runner_result_path)
                if scenario_runner_result_path is not None
                else None
            ),
            "scenario_runner_result_provenance": (
                file_provenance(scenario_runner_result_path)
                if scenario_runner_result_path is not None
                else None
            ),
            "capture_scenario": str(scenario_path),
            "load_state": str(load_state) if load_state is not None else None,
            "initial_slot": initial_slot,
            "slot_path": slot_path,
            "directions": directions,
            "fresh_capture": True,
            "platform": platform,
            "dolphin": str(dolphin) if dolphin is not None else None,
            "strict_custom_sss": strict_custom_sss,
        }
    )
    scenario_runner_result = load_json_dict(scenario_runner_result_path)
    if isinstance(scenario_runner_result, dict):
        visual_report["dolphin_process"] = scenario_runner_result.get("dolphin_process")
        visual_report["pending_actions"] = scenario_runner_result.get("pending_actions")
        visual_report["failed_assertions"] = scenario_runner_result.get("failed_assertions")
    if not dry_run and returncode != 0:
        visual_report["ok"] = False
        visual_report.setdefault("failures", []).append(
            f"SSS capture scenario exited with code {returncode}"
        )
    return visual_report


def capture_package_sss_visual_matrix(
    *,
    iso: Path,
    load_state: Path | None,
    output_dir: Path,
    scenario_dir: Path,
    visible_count: int,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    initial_slot: int,
    selected_slots: tuple[int, ...] | list[int],
    package_summary: Path | None,
    dry_run: bool,
    timeout: int = SSS_CAPTURE_TIMEOUT,
    platform: str = "headless",
    dolphin: Path | None = None,
    offsets: Path | None = None,
    strict_custom_sss: bool = False,
) -> dict[str, Any]:
    normalized_slots = tuple(int(slot) for slot in selected_slots)
    if not normalized_slots:
        raise ValueError("at least one SSS capture slot is required")
    for slot in normalized_slots:
        stage_visual_probe.validate_package_slot(
            slot,
            visible_count,
            visible_slots=visible_slots,
        )

    slot_reports: list[dict[str, Any]] = []
    failures: list[str] = []
    for slot in normalized_slots:
        slot_report = capture_package_sss_visuals(
            iso=iso,
            load_state=load_state,
            output_dir=output_dir / f"custom_sss_slot_{slot:02d}",
            scenario_dir=scenario_dir / f"custom_sss_slot_{slot:02d}",
            visible_count=visible_count,
            visible_slots=visible_slots,
            initial_slot=initial_slot,
            selected_slot=slot,
            package_summary=package_summary,
            dry_run=dry_run,
            timeout=timeout,
            platform=platform,
            dolphin=dolphin,
            offsets=offsets,
            strict_custom_sss=strict_custom_sss,
        )
        slot_reports.append(slot_report)
        if not slot_report.get("ok"):
            slot_failures = slot_report.get("failures")
            if isinstance(slot_failures, list) and slot_failures:
                failures.extend(f"slot {slot}: {failure}" for failure in slot_failures)
            else:
                failures.append(f"slot {slot}: SSS visual verification failed")

    return {
        "schema": "melee.stage_package_sss_visual_matrix/v1",
        "ok": not failures,
        "failures": failures,
        "selected_slots": list(normalized_slots),
        "capture_count": len(slot_reports),
        "reports": slot_reports,
        "initial_slot": initial_slot,
        "visible_count": visible_count,
        "visible_slots": (
            list(custom_sss_layout.normalize_visible_slots(visible_slots))
            if visible_slots is not None
            else None
        ),
        "load_state": str(load_state) if load_state is not None else None,
        "fresh_capture": True,
        "dry_run": dry_run,
        "platform": platform,
        "dolphin": str(dolphin) if dolphin is not None else None,
        "strict_custom_sss": strict_custom_sss,
    }


def make_package_contact_sheet(results: list[dict[str, Any]], output_path: Path) -> None:
    tile_w = 760
    label_h = 54
    tiles: list[Image.Image] = []
    for result in results:
        contact_sheet = Path(str(result["contact_sheet"]))
        if contact_sheet.is_file():
            image = Image.open(contact_sheet).convert("RGB")
        else:
            image = Image.new("RGB", (720, 360), (48, 0, 0))
        image.thumbnail((tile_w, 520))
        tile = Image.new("RGB", (tile_w, label_h + image.height), (18, 18, 18))
        draw = ImageDraw.Draw(tile)
        status = "OK" if result["ok"] else "CHECK"
        label = (
            f"{status} slot {result['slot_index']} {result['stage_slug']}  "
            f"targets {result['target_count']} "
            f"telemetry {result['telemetry_failure_count']} "
            f"pixels {result.get('visual_pixel_failure_count', 0)}"
        )
        draw.text((10, 16), label, fill=(245, 245, 245))
        tile.paste(image, ((tile_w - image.width) // 2, label_h))
        tiles.append(tile)

    if not tiles:
        return

    cols = min(2, len(tiles))
    rows = [tiles[index : index + cols] for index in range(0, len(tiles), cols)]
    row_heights = [max(tile.height for tile in row) for row in rows]
    sheet = Image.new("RGB", (cols * tile_w, sum(row_heights)), (0, 0, 0))
    y = 0
    for row, row_h in zip(rows, row_heights, strict=True):
        for col, tile in enumerate(row):
            sheet.paste(tile, (col * tile_w, y))
        y += row_h
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path)


def validation_scope_for_run(*, platform: str, dolphin: Path | None) -> dict[str, Any]:
    """Describe exactly what emulator path this report proves."""
    return {
        "runner": "run-scenario",
        "automated": True,
        "platform": platform,
        "dolphin": str(dolphin) if dolphin is not None else None,
        "runtime_profile": (
            "headless_harness" if platform == "headless" else "macos_scenario_harness"
        ),
        "uses_visible_windowing": platform == "macos",
        "manual_launch": False,
        "user_visible_dolphin_confirmed": False,
    }


def run_package_probes(
    *,
    specs: list[PackageStageSpec],
    iso: Path,
    load_state: Path | None,
    output_dir: Path,
    scenario_dir: Path,
    timeout_per_stage: int,
    fail_fast: bool,
    require_load_state: bool = False,
    dry_run: bool = False,
    verify_navigation: bool = True,
    visible_count: int | None = None,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    record_video: bool = False,
    include_spawn_report: bool = False,
    require_spawn_report: bool = False,
    video_dir: Path | None = None,
    video_mode: str = "ffmpeg",
    video_format: str = "avi",
    initial_slot: int | None = None,
    initial_slot_spec: PackageStageSpec | None = None,
    package_summary: Path | None = None,
    sss_screenshot: Path | None = None,
    fresh_sss_capture: bool = False,
    fresh_sss_capture_all_slots: bool = False,
    sss_capture_slot: int | None = None,
    fresh_sss_timeout: int = SSS_CAPTURE_TIMEOUT,
    platform: str = "headless",
    dolphin: Path | None = None,
    offsets: Path | None = None,
    strict_custom_sss: bool = False,
) -> dict[str, Any]:
    validate_stage_specs(specs)
    if visible_slots is None:
        visible_slots = (
            custom_sss_layout.normalize_visible_slots(visible_count=visible_count)
            if visible_count is not None
            else package_visible_slots(specs)
        )
    else:
        visible_slots = custom_sss_layout.normalize_visible_slots(visible_slots)
    visible_count = visible_count if visible_count is not None else len(visible_slots)
    if visible_count != len(visible_slots):
        raise ValueError("visible_count must match the number of visible slots")
    for spec in specs:
        stage_visual_probe.validate_package_slot(
            spec.slot_index,
            visible_count,
            visible_slots=visible_slots,
        )
    initial_slot = package_initial_slot(specs) if initial_slot is None else initial_slot
    stage_visual_probe.validate_package_slot(
        initial_slot,
        visible_count,
        visible_slots=visible_slots,
    )
    if sss_capture_slot is None:
        sss_capture_slot = specs[0].slot_index if len(specs) == 1 else initial_slot
    stage_visual_probe.validate_package_slot(
        sss_capture_slot,
        visible_count,
        visible_slots=visible_slots,
    )
    if initial_slot_spec is None:
        initial_slot_spec = next(
            (spec for spec in specs if spec.slot_index == initial_slot),
            None,
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    scenario_dir.mkdir(parents=True, exist_ok=True)
    resolved_iso = iso.expanduser().resolve()
    selected_offsets = selected_offsets_for_probe(resolved_iso, offsets)
    command_offsets = selected_offsets if selected_offsets is not None else offsets
    package_summary_guard: dict[str, Any] | None = None
    package_summary_error: str | None = None
    if package_summary is not None:
        try:
            package_summary_guard = dolphin_agent.validate_launch_package_summary(
                package_summary,
                iso=resolved_iso,
                offsets=selected_offsets,
            )
        except Exception as exc:  # noqa: BLE001 - preserve exact guard failure in report.
            package_summary_error = str(exc)
            if not dry_run:
                raise RuntimeError(package_summary_error) from exc

    requested_load_state = load_state
    load_state_preflight: dict[str, Any] | None = None
    if load_state is not None and not dry_run:
        min_visible_slots = visible_count
        ok, message = stage_visual_probe.validate_load_state_for_training_sss(
            iso_path=iso,
            load_state_path=load_state,
            visible_count=visible_count,
            selected_slot=initial_slot,
            expected_dat_path=initial_slot_spec.dat_path if initial_slot_spec else None,
            expected_stage_select_load_id=initial_slot_spec.load_id if initial_slot_spec else None,
            expected_internal_stage_id=(
                (initial_slot_spec.runtime_stage_id or initial_slot_spec.physical_stage_id)
                if initial_slot_spec
                else None
            ),
            expected_stage_key=initial_slot_spec.stage_key if initial_slot_spec else None,
            platform=platform,
            dolphin=dolphin,
            offsets_path=command_offsets,
            package_summary_path=package_summary,
        )
        load_state_preflight = {
            "path": str(load_state),
            "ok": ok,
            "message": message,
            "required_visible_slots": min_visible_slots,
            "required_exact_visible_count": visible_count,
            "required_selected_slot": initial_slot,
            "required_dat_path": initial_slot_spec.dat_path if initial_slot_spec else None,
            "required_stage_select_load_id": initial_slot_spec.load_id if initial_slot_spec else None,
            "required_internal_stage_id": (
                (initial_slot_spec.runtime_stage_id or initial_slot_spec.physical_stage_id)
                if initial_slot_spec
                else None
            ),
            "required_stage_key": initial_slot_spec.stage_key if initial_slot_spec else None,
        }
        if not ok:
            if require_load_state:
                raise RuntimeError(message)
            print(f"warning: {message}; falling back to cold boot.", file=sys.stderr)
            load_state = None

    sss_visual_report: dict[str, Any] | None = None
    sss_capture_slots = tuple(visible_slots) if fresh_sss_capture_all_slots else (sss_capture_slot,)
    if fresh_sss_capture_all_slots:
        sss_visual_report = capture_package_sss_visual_matrix(
            iso=iso,
            load_state=load_state,
            output_dir=output_dir,
            scenario_dir=scenario_dir,
            visible_count=visible_count,
            visible_slots=visible_slots,
            initial_slot=initial_slot,
            selected_slots=sss_capture_slots,
            package_summary=package_summary,
            dry_run=dry_run,
            timeout=fresh_sss_timeout,
            platform=platform,
            dolphin=dolphin,
            offsets=command_offsets,
            strict_custom_sss=strict_custom_sss,
        )
    elif fresh_sss_capture:
        sss_visual_report = capture_package_sss_visuals(
            iso=iso,
            load_state=load_state,
            output_dir=output_dir,
            scenario_dir=scenario_dir,
            visible_count=visible_count,
            visible_slots=visible_slots,
            initial_slot=initial_slot,
            selected_slot=sss_capture_slot,
            package_summary=package_summary,
            dry_run=dry_run,
            timeout=fresh_sss_timeout,
            platform=platform,
            dolphin=dolphin,
            offsets=command_offsets,
            strict_custom_sss=strict_custom_sss,
        )
    elif sss_screenshot is not None:
        try:
            sss_visual_report = verify_package_sss_visuals(
                screenshot=sss_screenshot,
                output_dir=output_dir,
                visible_count=visible_count,
                visible_slots=visible_slots,
                selected_slot=sss_capture_slot,
                package_summary=package_summary,
                strict_custom_sss=strict_custom_sss,
            )
            sss_visual_report["initial_slot"] = initial_slot
            sss_visual_report["slot_path"] = stage_visual_probe.slot_path_between_package_slots(
                initial_slot,
                sss_capture_slot,
                visible_slots=visible_slots,
                visible_count=visible_count,
            )
            sss_visual_report["directions"] = stage_visual_probe.directions_between_package_slots(
                initial_slot,
                sss_capture_slot,
                visible_slots=visible_slots,
                visible_count=visible_count,
            )
        except Exception as exc:  # noqa: BLE001 - report visual verifier failures.
            sss_visual_report = {
                "ok": False,
                "report": None,
                "debug_overlay": None,
                "screenshot": str(sss_screenshot),
                "screenshot_provenance": verify_custom_sss_visuals.file_provenance(
                    sss_screenshot
                ),
                "initial_slot": initial_slot,
                "selected_slot": sss_capture_slot,
                "slot_path": stage_visual_probe.slot_path_between_package_slots(
                    initial_slot,
                    sss_capture_slot,
                    visible_slots=visible_slots,
                    visible_count=visible_count,
                ),
                "directions": stage_visual_probe.directions_between_package_slots(
                    initial_slot,
                    sss_capture_slot,
                    visible_slots=visible_slots,
                    visible_count=visible_count,
                ),
                "visible_count": visible_count,
                "visible_slots": list(visible_slots),
                "failures": [str(exc)],
            }

    iso_dat_report: dict[str, Any] | None = None
    if not dry_run and package_summary is not None:
        iso_dat_report = verify_iso_dat_files(iso, specs)

    results: list[dict[str, Any]] = []
    for spec in specs:
        command = build_probe_command(
            python=sys.executable,
            spec=spec,
            iso=iso,
            load_state=load_state,
            output_dir=output_dir,
            scenario_dir=scenario_dir,
            timeout=timeout_per_stage,
            visible_count=visible_count,
            visible_slots=visible_slots,
            initial_slot=initial_slot,
            record_video=record_video,
            video_dir=video_dir,
            video_mode=video_mode,
            video_format=video_format,
            skip_load_state_preflight=load_state_preflight is not None
            and bool(load_state_preflight["ok"]),
            platform=platform,
            dolphin=dolphin,
            offsets=command_offsets,
            package_summary=package_summary,
        )
        print(f"==> package slot {spec.slot_index}: {spec.slug}")
        print("$ " + " ".join(command))
        per_stage_events = stage_output_dir(output_dir, spec) / "events.jsonl"
        if not dry_run:
            per_stage_events.unlink(missing_ok=True)
        built_dat_landmark_report = build_stage_dat_landmark_report(
            spec=spec,
            required=package_summary is not None,
            dry_run=dry_run,
        )
        built_dat_visual_surface_report = build_stage_dat_visual_surface_report(
            spec=spec,
            required=package_summary is not None,
            dry_run=dry_run,
        )
        skip_visual_probe = (
            not dry_run
            and (
                (
                    bool(built_dat_landmark_report.get("required"))
                    and not bool(built_dat_landmark_report.get("ok"))
                )
                or (
                    bool(built_dat_visual_surface_report.get("required"))
                    and not bool(built_dat_visual_surface_report.get("ok"))
                )
            )
        )
        returncode: int | None = None
        scenario_runner_result_path: Path | None = None
        if skip_visual_probe:
            print(
                "warning: skipping visual probe because built DAT preflight failed "
                f"for slot {spec.slot_index}",
                file=sys.stderr,
            )
        elif not dry_run:
            clear_last_scenario_result()
            proc = subprocess.run(command, cwd=ROOT)
            returncode = proc.returncode
            scenario_runner_result_path = copy_last_scenario_result(
                stage_output_dir(output_dir, spec) / "scenario_runner_result.json"
            )
        navigation_report: dict[str, Any] | None = None
        navigation_error: str | None = None
        video_path = expected_video_path_for_command(command)
        video_ok: bool | None = None
        video_report: dict[str, Any] | None = None
        if not dry_run and not skip_visual_probe:
            runtime_events = ROOT / ".runtime/control/events.jsonl"
            if runtime_events.is_file():
                per_stage_events.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(runtime_events, per_stage_events)
                if verify_navigation:
                    try:
                        navigation_report = verify_slot_navigation(
                            events_path=per_stage_events,
                            spec=spec,
                            visible_count=visible_count,
                            visible_slots=visible_slots,
                            initial_slot=initial_slot,
                        )
                    except Exception as exc:  # noqa: BLE001 - report all verifier failures.
                        navigation_error = str(exc)
            elif verify_navigation:
                navigation_error = f"events file was not written: {runtime_events}"
            if video_path is not None and per_stage_events.is_file():
                video_report = video_capture_report(per_stage_events, video_path)
                video_ok = bool(video_report["ok"])
            elif video_path is not None:
                video_report = {
                    "path": str(video_path.resolve()),
                    "artifact_ok": video_artifact_ok(video_path),
                    "started": False,
                    "stopped": False,
                    "stop_was_active": False,
                    "ok": False,
                }
                video_ok = False
        motion_runtime_report = (
            None
            if skip_visual_probe
            else verify_stage_motion_runtime(
                events_path=per_stage_events,
                spec=spec,
                dry_run=dry_run,
            )
        )
        stage_runtime_report = (
            None
            if skip_visual_probe
            else verify_stage_runtime_collision_signature(
                events_path=per_stage_events,
                spec=spec,
                required=package_summary is not None,
                dry_run=dry_run,
            )
        )
        spawn_report = (
            build_stage_spawn_report(
                events_path=per_stage_events,
                spec=spec,
                dry_run=dry_run,
                required=require_spawn_report,
            )
            if include_spawn_report or require_spawn_report
            else None
        )
        result = summarize_stage_result(
            spec=spec,
            command=command,
            returncode=returncode,
            output_dir=output_dir,
            scenario_dir=scenario_dir,
            events_path=per_stage_events,
            navigation_report=navigation_report,
            navigation_error=navigation_error,
            video_path=video_path,
            video_ok=video_ok,
            video_report=video_report,
            motion_runtime_report=motion_runtime_report,
            stage_runtime_report=stage_runtime_report,
            built_dat_landmark_report=built_dat_landmark_report,
            built_dat_visual_surface_report=built_dat_visual_surface_report,
            spawn_report=spawn_report,
            scenario_runner_result_path=scenario_runner_result_path,
        )
        guard_required = not dry_run and package_summary_guard is not None and not skip_visual_probe
        guard_report = launch_profile_package_summary_guard_report(
            dolphin_process=(
                result.get("dolphin_process")
                if isinstance(result.get("dolphin_process"), dict)
                else None
            ),
            expected_guard=package_summary_guard,
            label=f"slot {spec.slot_index} {spec.slug}",
            required=guard_required,
        )
        result["package_summary_guard_report"] = guard_report
        if not guard_report["ok"]:
            result["ok"] = False
            if result.get("failure_class") is None:
                result["failure_class"] = "missing_or_stale_launch_guard"
        results.append(result)
        if fail_fast and not result["ok"]:
            break

    summary_path = output_dir / "package_report.json"
    contact_sheet_path = output_dir / "package_contact_sheet.png"
    summary_output_iso = package_summary_output_iso(package_summary)
    package_summary_output_iso_matches_probe_iso = (
        None
        if summary_output_iso is None
        else Path(summary_output_iso).expanduser().resolve() == resolved_iso
    )
    if package_summary is not None and package_summary_error is None:
        try:
            build_stage_iso.validate_stage_package_summary(
                json.loads(package_summary.read_text()),
                iso_path=resolved_iso,
            )
        except Exception as exc:  # noqa: BLE001 - report invalid summaries in JSON.
            package_summary_error = str(exc)
    visual_pixel_failures: list[str] = []
    visual_pixel_checked_count = 0
    for result in results:
        visual_report = result.get("visual_pixel_report")
        if not isinstance(visual_report, dict):
            visual_pixel_failures.append(
                f"slot {result.get('slot_index')} {result.get('stage_slug')} missing visual report"
            )
            continue
        visual_pixel_checked_count += int(visual_report.get("checked_count") or 0)
        for failure in visual_report.get("failures", []) or []:
            visual_pixel_failures.append(
                f"slot {result.get('slot_index')} {result.get('stage_slug')}: {failure}"
            )
    package_summary_launch_guard_failures: list[str] = []
    for result in results:
        guard_report = result.get("package_summary_guard_report")
        if isinstance(guard_report, dict):
            for failure in guard_report.get("failures", []) or []:
                package_summary_launch_guard_failures.append(
                    f"slot {result.get('slot_index')} {result.get('stage_slug')}: {failure}"
                )
    package_summary_launch_guard_failures.extend(
        attach_sss_guard_reports(
            sss_visual_report,
            expected_guard=package_summary_guard,
            required=not dry_run and package_summary_guard is not None and (
                fresh_sss_capture or fresh_sss_capture_all_slots
            ),
        )
    )
    sss_visual_policy = strict_sss_visual_policy_report(
        strict_custom_sss=strict_custom_sss,
        visible_count=visible_count,
        sss_visual_report=sss_visual_report,
    )
    summary = {
        "schema": SCHEMA,
        "ok": (
            bool(results)
            and all(bool(result["ok"]) for result in results)
            and package_summary_output_iso_matches_probe_iso is not False
            and package_summary_error is None
            and not package_summary_launch_guard_failures
            and (sss_visual_report is None or bool(sss_visual_report["ok"]))
            and bool(sss_visual_policy["ok"])
            and (iso_dat_report is None or bool(iso_dat_report["ok"]))
        ),
        "iso": str(iso),
        "iso_provenance": file_provenance(iso),
        "offsets_sidecar": str(offsets_sidecar_for_iso(iso)),
        "offsets_sidecar_provenance": file_provenance(offsets_sidecar_for_iso(iso)),
        "offsets": str(command_offsets) if command_offsets is not None else None,
        "offsets_provenance": (
            file_provenance(command_offsets) if command_offsets is not None else None
        ),
        "explicit_offsets": str(offsets) if offsets is not None else None,
        "explicit_offsets_provenance": (
            file_provenance(offsets) if offsets is not None else None
        ),
        "package_summary": str(package_summary) if package_summary is not None else None,
        "package_summary_provenance": (
            file_provenance(package_summary) if package_summary is not None else None
        ),
        "package_summary_guard": package_summary_guard,
        "package_summary_guard_error": package_summary_error,
        "package_summary_launch_guard_failures": package_summary_launch_guard_failures,
        "package_summary_output_iso": summary_output_iso,
        "package_summary_output_iso_matches_probe_iso": (
            package_summary_output_iso_matches_probe_iso
        ),
        "package_summary_error": package_summary_error,
        "iso_dat_report": iso_dat_report,
        "load_state": str(load_state) if load_state is not None else None,
        "requested_load_state": (
            str(requested_load_state) if requested_load_state is not None else None
        ),
        "load_state_preflight": load_state_preflight,
        "stage_count": len(results),
        "expected_stage_count": len(specs),
        "visible_count": visible_count,
        "visible_slots": list(visible_slots),
        "initial_slot": initial_slot,
        "sss_capture_slot": sss_capture_slot,
        "sss_capture_slots": list(sss_capture_slots),
        "fresh_sss_capture_all_slots": fresh_sss_capture_all_slots,
        "sss_capture_slot_path": stage_visual_probe.slot_path_between_package_slots(
            initial_slot,
            sss_capture_slot,
            visible_slots=visible_slots,
            visible_count=visible_count,
        ),
        "navigation_checked": verify_navigation,
        "sss_visual_report": sss_visual_report,
        "sss_visual_policy": sss_visual_policy,
        "sss_visual_required": bool(sss_visual_policy["required"]),
        "sss_visual_failures": list(sss_visual_policy["failures"]),
        "strict_custom_sss": strict_custom_sss,
        "video_recorded": record_video,
        "built_dat_landmarks_checked": package_summary is not None,
        "built_dat_visual_surfaces_checked": package_summary is not None,
        "spawn_reported": include_spawn_report or require_spawn_report,
        "spawn_report_required": require_spawn_report,
        "visual_pixel_required": True,
        "visual_pixel_checked_count": visual_pixel_checked_count,
        "visual_pixel_failure_count": len(visual_pixel_failures),
        "visual_pixel_failures": visual_pixel_failures,
        "video_mode": video_mode if record_video else None,
        "video_format": video_format if record_video else None,
        "platform": platform,
        "dolphin": str(dolphin) if dolphin is not None else None,
        "validation_scope": validation_scope_for_run(platform=platform, dolphin=dolphin),
        "results": results,
        "contact_sheet": str(contact_sheet_path),
    }
    summary_path.write_text(json.dumps(summary, indent=2) + "\n")
    if not dry_run:
        make_package_contact_sheet(results, contact_sheet_path)
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, default=DEFAULT_ISO)
    parser.add_argument(
        "--load-state",
        type=Path,
        default=None,
        help=(
            "Optional Training SSS savestate. Omit for a slower but DOL-safe "
            "cold boot through the menus."
        ),
    )
    parser.add_argument(
        "--use-default-load-state",
        action="store_true",
        help=f"Shortcut for --load-state {DEFAULT_LOAD_STATE}",
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--scenario-dir", type=Path, default=DEFAULT_SCENARIO_DIR)
    parser.add_argument(
        "--stage",
        action="append",
        type=parse_stage_spec,
        help="Stage to probe as SLOT=PATH. Defaults to the current six-stage demo package.",
    )
    parser.add_argument(
        "--package-summary",
        type=Path,
        help=(
            "Build the probe list from a build_stage_iso package summary. "
            "This also verifies each slot's expected /GrCpNN.dat path."
        ),
    )
    parser.add_argument(
        "--slot",
        action="append",
        type=int,
        help=(
            "Only probe this package slot. May be repeated. With --package-summary, "
            "the visible count still comes from the full package summary."
        ),
    )
    parser.add_argument("--timeout-per-stage", type=int, default=180)
    parser.add_argument(
        "--platform",
        choices=["headless", "macos"],
        default="headless",
        help="Dolphin platform passed through to generated harness scenarios.",
    )
    parser.add_argument(
        "--dolphin",
        type=Path,
        help="Optional Dolphin binary passed through to generated harness scenarios.",
    )
    parser.add_argument(
        "--offsets",
        type=Path,
        help="Optional explicit offsets sidecar passed through to generated harness scenarios.",
    )
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument(
        "--require-load-state",
        action="store_true",
        help="Fail instead of falling back to cold boot when --load-state is stale.",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--no-navigation-check",
        action="store_true",
        help="Skip per-slot stage-select route and DAT-path telemetry verification.",
    )
    parser.add_argument(
        "--sss-screenshot",
        type=Path,
        help=(
            "Optional custom SSS screenshot to verify before per-stage probes. "
            "Use the matching package summary when available."
        ),
    )
    parser.add_argument(
        "--fresh-sss-capture",
        action="store_true",
        help=(
            "Before per-stage probes, run a fresh harness scenario against this "
            "exact ISO to capture and verify the custom SSS screenshot."
        ),
    )
    parser.add_argument(
        "--fresh-sss-capture-all-slots",
        action="store_true",
        help=(
            "Before per-stage probes, capture and verify the custom SSS selector "
            "on every visible package slot. Implies --fresh-sss-capture."
        ),
    )
    parser.add_argument(
        "--sss-capture-slot",
        type=int,
        help=(
            "Visible custom SSS slot to verify in --fresh-sss-capture or "
            "--sss-screenshot mode. Defaults to the package initial slot."
        ),
    )
    parser.add_argument(
        "--fresh-sss-timeout",
        type=int,
        default=SSS_CAPTURE_TIMEOUT,
        help="Timeout in seconds for --fresh-sss-capture.",
    )
    parser.add_argument(
        "--strict-custom-sss",
        action="store_true",
        help=(
            "Use stricter custom SSS screenshot and telemetry verification "
            "for hidden slots, menu metadata, color, and hover alignment."
        ),
    )
    parser.add_argument(
        "--record-video",
        action="store_true",
        help="Record a video artifact for each probed slot.",
    )
    parser.add_argument(
        "--spawn-report",
        action="store_true",
        help=(
            "Attach an informational spawn-position report for each probed slot. "
            "This does not change the package pass/fail result."
        ),
    )
    parser.add_argument(
        "--require-spawn-report",
        action="store_true",
        help=(
            "Attach spawn-position reports and fail the package if any expected "
            "spawn is missing or outside tolerance."
        ),
    )
    parser.add_argument(
        "--video-dir",
        type=Path,
        help="Directory for per-slot videos. Defaults to each slot output directory.",
    )
    parser.add_argument(
        "--video-mode",
        choices=["ffmpeg", "images"],
        default="ffmpeg",
        help="Harness video capture mode.",
    )
    parser.add_argument(
        "--video-format",
        default="avi",
        help="Video container/format token passed to the harness.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.use_default_load_state:
        args.load_state = DEFAULT_LOAD_STATE
    if args.package_summary is not None and args.stage:
        print("--package-summary cannot be combined with --stage", file=sys.stderr)
        return 2
    if args.fresh_sss_capture and args.sss_screenshot is not None:
        print("--fresh-sss-capture cannot be combined with --sss-screenshot", file=sys.stderr)
        return 2
    if args.fresh_sss_capture_all_slots and args.sss_screenshot is not None:
        print(
            "--fresh-sss-capture-all-slots cannot be combined with --sss-screenshot",
            file=sys.stderr,
        )
        return 2
    if args.fresh_sss_capture_all_slots and args.sss_capture_slot is not None:
        print(
            "--fresh-sss-capture-all-slots cannot be combined with --sss-capture-slot",
            file=sys.stderr,
        )
        return 2
    if args.fresh_sss_capture_all_slots:
        args.fresh_sss_capture = True
    if args.sss_capture_slot is not None and not (
        args.fresh_sss_capture or args.sss_screenshot is not None
    ):
        print("--sss-capture-slot requires --fresh-sss-capture or --sss-screenshot", file=sys.stderr)
        return 2
    if args.package_summary is not None:
        package_summary = args.package_summary.expanduser().resolve()
        try:
            specs = package_summary_stage_specs(package_summary)
            build_stage_iso.validate_stage_package_summary(
                json.loads(package_summary.read_text()),
                iso_path=args.iso.expanduser().resolve(),
            )
        except Exception as exc:  # noqa: BLE001 - present validator errors without a traceback.
            print(str(exc), file=sys.stderr)
            return 2
        all_summary_specs = list(specs)
        visible_slots = package_visible_slots(all_summary_specs)
        visible_count = len(visible_slots)
        initial_slot = package_initial_slot(all_summary_specs)
        initial_slot_spec = next(
            (spec for spec in all_summary_specs if spec.slot_index == initial_slot),
            None,
        )
    else:
        package_summary = None
        specs = list(args.stage) if args.stage else default_canonical_stage_specs()
        all_summary_specs = list(specs)
        visible_slots = package_visible_slots(all_summary_specs)
        visible_count = len(visible_slots)
        initial_slot = package_initial_slot(all_summary_specs)
        initial_slot_spec = None
    if args.slot:
        requested_slots = set(args.slot)
        specs = [spec for spec in specs if spec.slot_index in requested_slots]
        found_slots = {spec.slot_index for spec in specs}
        missing_slots = sorted(requested_slots - found_slots)
        if missing_slots:
            print(f"requested slot(s) not present in probe specs: {missing_slots}", file=sys.stderr)
            return 2
    summary = run_package_probes(
        specs=specs,
        iso=args.iso.expanduser().resolve(),
        load_state=args.load_state.expanduser().resolve() if args.load_state else None,
        output_dir=args.output_dir.expanduser().resolve(),
        scenario_dir=args.scenario_dir.expanduser().resolve(),
        timeout_per_stage=args.timeout_per_stage,
        fail_fast=args.fail_fast,
        require_load_state=args.require_load_state,
        dry_run=args.dry_run,
        verify_navigation=not args.no_navigation_check,
        visible_count=visible_count,
        visible_slots=visible_slots,
        record_video=args.record_video,
        include_spawn_report=args.spawn_report,
        require_spawn_report=args.require_spawn_report,
        video_dir=args.video_dir.expanduser().resolve() if args.video_dir else None,
        video_mode=args.video_mode,
        video_format=args.video_format,
        initial_slot=initial_slot,
        initial_slot_spec=initial_slot_spec,
        package_summary=package_summary,
        sss_screenshot=(
            args.sss_screenshot.expanduser().resolve()
            if args.sss_screenshot is not None
            else None
        ),
        fresh_sss_capture=args.fresh_sss_capture,
        fresh_sss_capture_all_slots=args.fresh_sss_capture_all_slots,
        sss_capture_slot=args.sss_capture_slot,
        fresh_sss_timeout=args.fresh_sss_timeout,
        platform=args.platform,
        dolphin=args.dolphin.expanduser().resolve() if args.dolphin else None,
        offsets=args.offsets.expanduser().resolve() if args.offsets else None,
        strict_custom_sss=args.strict_custom_sss,
    )
    print(json.dumps({"ok": summary["ok"], "report": str(args.output_dir / "package_report.json")}))
    return 0 if summary["ok"] or args.dry_run else 1


if __name__ == "__main__":
    raise SystemExit(main())
