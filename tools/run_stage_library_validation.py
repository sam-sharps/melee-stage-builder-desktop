#!/usr/bin/env -S uv run python
"""Build and validate a package ISO from the saved stage library."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import build_stage_iso, run_stage_package_visual_probes


DEFAULT_STAGES_DIR = ROOT / "stage-editor/stages"
DEFAULT_OUTPUT_ISO = ROOT / ".runtime/artifacts/stage_builder_all_stages.iso"
DEFAULT_DAT_OUTPUT_DIR = ROOT / ".runtime/artifacts/stage_builder_all_stages"
DEFAULT_SUMMARY_OUTPUT = ROOT / ".runtime/artifacts/stage_builder_all_stages.summary.json"
DEFAULT_PROBE_OUTPUT_DIR = ROOT / ".runtime/artifacts/stage-package-visual-probe/all-stages"
DEFAULT_SCENARIO_DIR = ROOT / ".runtime/scenarios/stage-package-visual-probe/all-stages"
DEFAULT_VALIDATION_REPORT = ROOT / ".runtime/artifacts/stage_builder_all_stages.validation.json"
SCHEMA = "melee.stage_library_validation/v1"


def probe_policy_report(
    *,
    enabled: bool,
    fresh_sss_capture: bool,
    fresh_sss_capture_all_slots: bool,
    strict_custom_sss: bool,
    require_spawn_report: bool,
    platform: str,
    dolphin: Path | None,
) -> dict[str, Any]:
    """Describe whether this report contains emulator-backed probe evidence."""

    return {
        "enabled": enabled,
        "validation_kind": "emulator_probe" if enabled else "build_only_no_probe",
        "requires_emulator_proof": enabled,
        "fresh_sss_capture": bool(fresh_sss_capture) if enabled else False,
        "fresh_sss_capture_all_slots": (
            bool(fresh_sss_capture_all_slots) if enabled else False
        ),
        "strict_custom_sss": bool(strict_custom_sss) if enabled else False,
        "require_spawn_report": bool(require_spawn_report) if enabled else False,
        "platform": platform if enabled else None,
        "dolphin": str(dolphin) if enabled and dolphin is not None else None,
    }


def discover_stage_jsons(stages_dir: Path) -> list[Path]:
    stages = sorted(path.resolve() for path in stages_dir.expanduser().glob("*.json"))
    if not stages:
        raise RuntimeError(f"no stage JSON files found in {stages_dir}")
    return stages


def _summary_stage_json_path(raw_path: Any, *, summary_path: Path) -> Path:
    if not isinstance(raw_path, str) or not raw_path:
        raise RuntimeError("stage package summary contains a stage without stage_json")
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = summary_path.parent / path
    return path.resolve()


def validate_summary_matches_stage_jsons(
    summary: dict[str, Any],
    *,
    stage_jsons: list[Path],
    summary_path: Path,
) -> None:
    """Reject stale package summaries before they become validation evidence."""
    expected = [
        path.expanduser().resolve()
        for path in build_stage_iso.order_stage_jsons_for_package(stage_jsons)
    ]
    raw_stages = summary.get("stages")
    if not isinstance(raw_stages, list):
        raise RuntimeError("stage package summary has no stages list")
    observed = [
        _summary_stage_json_path(stage.get("stage_json"), summary_path=summary_path)
        for stage in raw_stages
        if isinstance(stage, dict)
    ]
    if observed != expected:
        raise RuntimeError(
            "stage package summary does not match requested stage JSONs: "
            f"expected {[str(path) for path in expected]}, "
            f"found {[str(path) for path in observed]}"
        )

    for index, (stage, expected_path) in enumerate(zip(raw_stages, expected, strict=True)):
        if not isinstance(stage, dict):
            raise RuntimeError(f"stage package summary stage {index} is not an object")
        stage_json_file = stage.get("stage_json_file")
        if not isinstance(stage_json_file, dict):
            continue
        current = build_stage_iso.file_manifest(expected_path)
        expected_sha1 = stage_json_file.get("sha1")
        expected_size = stage_json_file.get("size")
        if expected_sha1 is not None and current.get("sha1") != expected_sha1:
            raise RuntimeError(
                f"stage package summary is stale for {expected_path}: "
                f"stage JSON sha1 {current.get('sha1')} != summary {expected_sha1}"
            )
        if expected_size is not None and current.get("size") != expected_size:
            raise RuntimeError(
                f"stage package summary is stale for {expected_path}: "
                f"stage JSON size {current.get('size')} != summary {expected_size}"
            )


def validate_stage_json_authoring(stage_jsons: list[Path]) -> None:
    """Run the stage-builder authoring validator before build or summary reuse."""

    _dat_parser, stage_builder, _stage_templates = build_stage_iso.import_stage_modules()
    for stage_json in stage_jsons:
        try:
            stage_data = json.loads(stage_json.read_text())
            stage_builder.normalize_stage_def(stage_data)
        except Exception as exc:
            raise RuntimeError(f"invalid stage authoring in {stage_json}: {exc}") from exc


def load_or_build_package(
    *,
    stage_jsons: list[Path],
    output_iso: Path,
    dat_output_dir: Path,
    summary_output: Path,
    base_iso: Path | None,
    dol_path: Path,
    offsets_path: Path,
    raw_dir: Path,
    refresh_raw: bool,
    skip_build: bool,
    apply_ucf: bool,
    unlock_all_characters: bool,
) -> dict[str, Any]:
    validate_stage_json_authoring(stage_jsons)

    if skip_build:
        if not summary_output.is_file():
            raise RuntimeError(f"summary does not exist for --skip-build: {summary_output}")
        summary = json.loads(summary_output.read_text())
        build_stage_iso.validate_stage_package_summary(summary, iso_path=output_iso)
        validate_summary_matches_stage_jsons(
            summary,
            stage_jsons=stage_jsons,
            summary_path=summary_output,
        )
        return summary

    summary = build_stage_iso.build_stage_package_iso(
        stage_json_paths=stage_jsons,
        dat_output_dir=dat_output_dir,
        output_iso=output_iso,
        base_iso=base_iso,
        dol_path=dol_path,
        offsets_path=offsets_path,
        raw_dir=raw_dir,
        refresh_raw=refresh_raw,
        apply_ucf=apply_ucf,
        unlock_all_characters=unlock_all_characters,
    )
    build_stage_iso.validate_stage_package_summary(summary, iso_path=output_iso)
    validate_summary_matches_stage_jsons(
        summary,
        stage_jsons=stage_jsons,
        summary_path=summary_output,
    )
    summary_output.parent.mkdir(parents=True, exist_ok=True)
    summary_output.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return summary


def validate_stage_library(
    *,
    stage_jsons: list[Path],
    output_iso: Path,
    dat_output_dir: Path,
    summary_output: Path,
    base_iso: Path | None = None,
    dol_path: Path = build_stage_iso.DEFAULT_DOL,
    offsets_path: Path = build_stage_iso.default_offsets_path(),
    raw_dir: Path = build_stage_iso.DEFAULT_RAW_DIR,
    refresh_raw: bool = False,
    skip_build: bool = False,
    no_probe: bool = False,
    probe_output_dir: Path = DEFAULT_PROBE_OUTPUT_DIR,
    scenario_dir: Path = DEFAULT_SCENARIO_DIR,
    timeout_per_stage: int = 180,
    fail_fast: bool = False,
    record_video: bool = False,
    video_dir: Path | None = None,
    video_mode: str = "ffmpeg",
    video_format: str = "avi",
    fresh_sss_capture: bool = True,
    fresh_sss_capture_all_slots: bool = False,
    fresh_sss_timeout: int = run_stage_package_visual_probes.SSS_CAPTURE_TIMEOUT,
    strict_custom_sss: bool = True,
    require_spawn_report: bool = True,
    platform: str = "headless",
    dolphin: Path | None = None,
    parity_platform: str | None = None,
    parity_dolphin: Path | None = None,
    parity_slots: tuple[int, ...] | list[int] | None = None,
    parity_probe_output_dir: Path | None = None,
    parity_scenario_dir: Path | None = None,
    apply_ucf: bool = True,
    unlock_all_characters: bool = True,
) -> dict[str, Any]:
    if no_probe and parity_platform is not None:
        raise RuntimeError("--parity-platform requires probes; remove --no-probe")
    if fresh_sss_capture_all_slots:
        fresh_sss_capture = True

    summary = load_or_build_package(
        stage_jsons=stage_jsons,
        output_iso=output_iso,
        dat_output_dir=dat_output_dir,
        summary_output=summary_output,
        base_iso=base_iso,
        dol_path=dol_path,
        offsets_path=offsets_path,
        raw_dir=raw_dir,
        refresh_raw=refresh_raw,
        skip_build=skip_build,
        apply_ucf=apply_ucf,
        unlock_all_characters=unlock_all_characters,
    )

    probe_summary: dict[str, Any] | None = None
    parity_probe_summary: dict[str, Any] | None = None
    if not no_probe:
        specs = run_stage_package_visual_probes.package_summary_stage_specs(summary_output)
        probe_summary = run_stage_package_visual_probes.run_package_probes(
            specs=specs,
            iso=Path(str(summary["output_iso"])).expanduser().resolve(),
            load_state=None,
            output_dir=probe_output_dir,
            scenario_dir=scenario_dir,
            timeout_per_stage=timeout_per_stage,
            fail_fast=fail_fast,
            verify_navigation=True,
            visible_count=int(summary["stage_count"]),
            record_video=record_video,
            video_dir=video_dir,
            video_mode=video_mode,
            video_format=video_format,
            package_summary=summary_output,
            fresh_sss_capture=fresh_sss_capture,
            fresh_sss_capture_all_slots=fresh_sss_capture_all_slots,
            fresh_sss_timeout=fresh_sss_timeout,
            strict_custom_sss=strict_custom_sss,
            require_spawn_report=require_spawn_report,
            platform=platform,
            dolphin=dolphin,
        )
        if parity_platform is not None:
            selected_slots = (
                tuple(int(slot) for slot in parity_slots)
                if parity_slots is not None
                else tuple(spec.slot_index for spec in specs)
            )
            parity_specs = [spec for spec in specs if spec.slot_index in selected_slots]
            found_slots = {spec.slot_index for spec in parity_specs}
            missing_slots = [slot for slot in selected_slots if slot not in found_slots]
            if missing_slots:
                raise RuntimeError(f"parity slots are not in the package: {missing_slots}")
            parity_probe_summary = run_stage_package_visual_probes.run_package_probes(
                specs=parity_specs,
                iso=Path(str(summary["output_iso"])).expanduser().resolve(),
                load_state=None,
                output_dir=(
                    parity_probe_output_dir
                    if parity_probe_output_dir is not None
                    else probe_output_dir.with_name(
                        f"{probe_output_dir.name}-{parity_platform}-parity"
                    )
                ),
                scenario_dir=(
                    parity_scenario_dir
                    if parity_scenario_dir is not None
                    else scenario_dir.with_name(f"{scenario_dir.name}-{parity_platform}-parity")
                ),
                timeout_per_stage=timeout_per_stage,
                fail_fast=fail_fast,
                verify_navigation=True,
                visible_count=int(summary["stage_count"]),
                record_video=record_video,
                video_dir=video_dir,
                video_mode=video_mode,
                video_format=video_format,
                package_summary=summary_output,
                fresh_sss_capture=fresh_sss_capture,
                fresh_sss_capture_all_slots=fresh_sss_capture_all_slots,
                fresh_sss_timeout=fresh_sss_timeout,
                strict_custom_sss=strict_custom_sss,
                require_spawn_report=require_spawn_report,
                platform=parity_platform,
                dolphin=parity_dolphin if parity_dolphin is not None else dolphin,
            )

    emulator_proof = bool(probe_summary and probe_summary.get("ok")) and (
        parity_probe_summary is None or bool(parity_probe_summary.get("ok"))
    )
    return {
        "schema": SCHEMA,
        "ok": (
            bool(summary.get("stage_count"))
            and (probe_summary is None or bool(probe_summary["ok"]))
            and (parity_probe_summary is None or bool(parity_probe_summary["ok"]))
        ),
        "stage_jsons": [str(path) for path in stage_jsons],
        "stage_count": int(summary["stage_count"]),
        "capacity": int(summary["capacity"]),
        "output_iso": str(summary["output_iso"]),
        "summary": str(summary_output),
        "runtime_options": summary.get("runtime_options"),
        "validation_kind": "build_only_no_probe" if no_probe else "emulator_probe",
        "emulator_proof": emulator_proof,
        "build_ran": not skip_build,
        "probe_policy": probe_policy_report(
            enabled=not no_probe,
            fresh_sss_capture=fresh_sss_capture,
            fresh_sss_capture_all_slots=fresh_sss_capture_all_slots,
            strict_custom_sss=strict_custom_sss,
            require_spawn_report=require_spawn_report,
            platform=platform,
            dolphin=dolphin,
        ),
        "probe_report": probe_summary["contact_sheet"] if probe_summary else None,
        "probe_summary": probe_summary,
        "parity_probe_policy": (
            probe_policy_report(
                enabled=True,
                fresh_sss_capture=fresh_sss_capture,
                fresh_sss_capture_all_slots=fresh_sss_capture_all_slots,
                strict_custom_sss=strict_custom_sss,
                require_spawn_report=require_spawn_report,
                platform=parity_platform,
                dolphin=parity_dolphin if parity_dolphin is not None else dolphin,
            )
            | {"slots": list(parity_slots) if parity_slots is not None else None}
            if parity_platform is not None
            else None
        ),
        "parity_probe_report": (
            parity_probe_summary["contact_sheet"] if parity_probe_summary else None
        ),
        "parity_probe_summary": parity_probe_summary,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stages-dir", type=Path, default=DEFAULT_STAGES_DIR)
    parser.add_argument(
        "--stage",
        action="append",
        type=Path,
        help="Explicit stage JSON to include. Defaults to every JSON in --stages-dir.",
    )
    parser.add_argument("--output-iso", type=Path, default=DEFAULT_OUTPUT_ISO)
    parser.add_argument("--dat-output-dir", type=Path, default=DEFAULT_DAT_OUTPUT_DIR)
    parser.add_argument("--summary-output", type=Path, default=DEFAULT_SUMMARY_OUTPUT)
    parser.add_argument("--validation-report", type=Path, default=DEFAULT_VALIDATION_REPORT)
    parser.add_argument("--base-iso", type=Path)
    parser.add_argument("--dol", type=Path, default=build_stage_iso.DEFAULT_DOL)
    parser.add_argument("--offsets", type=Path, default=build_stage_iso.default_offsets_path())
    parser.add_argument("--raw-dir", type=Path, default=build_stage_iso.DEFAULT_RAW_DIR)
    parser.add_argument("--refresh-raw", action="store_true")
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--no-probe", action="store_true")
    parser.add_argument("--probe-output-dir", type=Path, default=DEFAULT_PROBE_OUTPUT_DIR)
    parser.add_argument("--scenario-dir", type=Path, default=DEFAULT_SCENARIO_DIR)
    parser.add_argument("--timeout-per-stage", type=int, default=180)
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--record-video", action="store_true")
    parser.add_argument("--video-dir", type=Path)
    parser.add_argument("--video-mode", choices=["ffmpeg", "images"], default="ffmpeg")
    parser.add_argument("--video-format", default="avi")
    parser.add_argument(
        "--fresh-sss-capture",
        dest="fresh_sss_capture",
        action="store_true",
        default=True,
        help=(
            "During probing, capture and verify a fresh custom stage-select "
            "screenshot for the just-built ISO before per-stage probes."
        ),
    )
    parser.add_argument(
        "--no-fresh-sss-capture",
        dest="fresh_sss_capture",
        action="store_false",
        help="Skip the default fresh custom stage-select screenshot verification.",
    )
    parser.add_argument(
        "--fresh-sss-capture-all-slots",
        action="store_true",
        help=(
            "During probing, capture and verify the custom stage-select selector "
            "on every visible package slot. Implies --fresh-sss-capture."
        ),
    )
    parser.add_argument(
        "--fresh-sss-timeout",
        type=int,
        default=run_stage_package_visual_probes.SSS_CAPTURE_TIMEOUT,
    )
    parser.add_argument(
        "--strict-custom-sss",
        dest="strict_custom_sss",
        action="store_true",
        default=True,
        help="Use strict custom stage-select screenshot and telemetry verification.",
    )
    parser.add_argument(
        "--no-strict-custom-sss",
        dest="strict_custom_sss",
        action="store_false",
        help="Use the looser custom stage-select visual verifier.",
    )
    parser.add_argument(
        "--require-spawn-report",
        dest="require_spawn_report",
        action="store_true",
        default=True,
        help="Require per-stage spawn telemetry reports during probes.",
    )
    parser.add_argument(
        "--no-require-spawn-report",
        dest="require_spawn_report",
        action="store_false",
        help="Do not require per-stage spawn telemetry reports.",
    )
    parser.add_argument(
        "--platform",
        choices=["headless", "macos"],
        default="headless",
        help="Dolphin platform passed through to generated harness scenarios.",
    )
    parser.add_argument(
        "--dolphin",
        type=Path,
        help=(
            "Optional Dolphin binary passed through to generated harness scenarios. "
            "Use the repo-local instrumented binary for telemetry-backed validation."
        ),
    )
    parser.add_argument(
        "--parity-platform",
        choices=["headless", "macos"],
        help=(
            "Optional second harness pass for selected slots, used to compare "
            "headless validation against the macOS/windowing runtime path."
        ),
    )
    parser.add_argument(
        "--parity-dolphin",
        type=Path,
        help="Optional Dolphin binary override for the parity pass.",
    )
    parser.add_argument(
        "--parity-slot",
        action="append",
        type=int,
        help="Package slot to include in the parity pass. Repeat for multiple slots.",
    )
    parser.add_argument(
        "--parity-probe-output-dir",
        type=Path,
        help="Output directory for the optional parity probe pass.",
    )
    parser.add_argument(
        "--parity-scenario-dir",
        type=Path,
        help="Scenario directory for the optional parity probe pass.",
    )
    parser.add_argument("--no-ucf", action="store_true")
    parser.add_argument("--no-unlock-all-characters", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stage_jsons = (
        [path.expanduser().resolve() for path in args.stage]
        if args.stage
        else discover_stage_jsons(args.stages_dir)
    )
    report = validate_stage_library(
        stage_jsons=stage_jsons,
        output_iso=args.output_iso.expanduser().resolve(),
        dat_output_dir=args.dat_output_dir.expanduser().resolve(),
        summary_output=args.summary_output.expanduser().resolve(),
        base_iso=args.base_iso.expanduser().resolve() if args.base_iso else None,
        dol_path=args.dol.expanduser().resolve(),
        offsets_path=args.offsets.expanduser().resolve(),
        raw_dir=args.raw_dir.expanduser().resolve(),
        refresh_raw=args.refresh_raw,
        skip_build=args.skip_build,
        no_probe=args.no_probe,
        probe_output_dir=args.probe_output_dir.expanduser().resolve(),
        scenario_dir=args.scenario_dir.expanduser().resolve(),
        timeout_per_stage=args.timeout_per_stage,
        fail_fast=args.fail_fast,
        record_video=args.record_video,
        video_dir=args.video_dir.expanduser().resolve() if args.video_dir else None,
        video_mode=args.video_mode,
        video_format=args.video_format,
        fresh_sss_capture=args.fresh_sss_capture,
        fresh_sss_capture_all_slots=args.fresh_sss_capture_all_slots,
        fresh_sss_timeout=args.fresh_sss_timeout,
        strict_custom_sss=args.strict_custom_sss,
        require_spawn_report=args.require_spawn_report,
        platform=args.platform,
        dolphin=args.dolphin.expanduser().resolve() if args.dolphin else None,
        parity_platform=args.parity_platform,
        parity_dolphin=args.parity_dolphin.expanduser().resolve()
        if args.parity_dolphin
        else None,
        parity_slots=tuple(args.parity_slot) if args.parity_slot else None,
        parity_probe_output_dir=args.parity_probe_output_dir.expanduser().resolve()
        if args.parity_probe_output_dir
        else None,
        parity_scenario_dir=args.parity_scenario_dir.expanduser().resolve()
        if args.parity_scenario_dir
        else None,
        apply_ucf=not args.no_ucf,
        unlock_all_characters=not args.no_unlock_all_characters,
    )
    args.validation_report.parent.mkdir(parents=True, exist_ok=True)
    args.validation_report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        status = "OK" if report["ok"] else "FAILED"
        print(f"{status}: {report['stage_count']} saved stage(s) in package")
        print(f"ISO: {report['output_iso']}")
        print(f"Summary: {report['summary']}")
        print(f"Validation: {args.validation_report}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
