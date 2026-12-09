#!/usr/bin/env -S uv run python
"""Reference-free visual regression oracle for Dolphin stage catalog runs.

The catalog runner already proves that a match reaches VS Results. This oracle
adds two checks that catch common graphical regressions without golden-pixel
comparisons:

* gameplay screenshots must contain visible foreground stage structure
* stage visual telemetry must not contain non-finite world transforms
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter, ImageStat

try:
    from tools import harness_events
    from tools import runtime_visual_state
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import harness_events
    import runtime_visual_state


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / ".runtime/artifacts/stage-match-completion-catalog/report.json"
SAMPLE_WIDTH = 160
MIN_WIDTH = 320
MIN_HEIGHT = 240
# Zero means "all requested gameplay screenshots"; keep this as the default so
# a single corrupted late frame cannot hide behind two healthy captures.
DEFAULT_MIN_GAMEPLAY_PASSES = 0
DEFAULT_MIN_SURFACE_SCORE = 0.24
DEFAULT_MIN_CONTENT_RATIO = 0.10
DEFAULT_MIN_EDGE_DENSITY = 0.075
DEFAULT_MAX_DARK_RATIO = 0.89
DEFAULT_MIN_PAIR_DELTA = 0.25
DEFAULT_MIN_SUPPORT_UNIQUE_COLORS = 4
DEFAULT_MIN_SUPPORT_LUMA_STDDEV = 1.0


@dataclass(frozen=True)
class CropSpec:
    name: str
    fractions: tuple[float, float, float, float]

    def box(self, width: int, height: int) -> tuple[int, int, int, int]:
        return fraction_box(width, height, *self.fractions)


GAMEPLAY_CROP_SPECS = (
    CropSpec("stage_wide", (0.05, 0.28, 0.95, 0.78)),
    CropSpec("lower_mid", (0.08, 0.42, 0.92, 0.76)),
    CropSpec("support_band", (0.12, 0.48, 0.88, 0.70)),
)


@dataclass(frozen=True)
class CropMetrics:
    name: str
    box: tuple[int, int, int, int]
    mean_luma: float
    luma_stddev: float
    edge_density: float
    content_ratio: float
    dark_ratio: float
    unique_colors: int

    @property
    def surface_score(self) -> float:
        not_dark_ratio = 1.0 - self.dark_ratio
        return (
            self.content_ratio * 0.70
            + self.edge_density * 1.15
            + not_dark_ratio * 0.18
            + min(self.luma_stddev / 70.0, 1.0) * 0.12
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "box": list(self.box),
            "mean_luma": round(self.mean_luma, 4),
            "luma_stddev": round(self.luma_stddev, 4),
            "edge_density": round(self.edge_density, 6),
            "content_ratio": round(self.content_ratio, 6),
            "dark_ratio": round(self.dark_ratio, 6),
            "unique_colors": self.unique_colors,
            "surface_score": round(self.surface_score, 6),
        }


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def resolve_path(path: str | Path, *, root: Path = ROOT) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate.resolve()


def image_pixels(image: Image.Image) -> list[Any]:
    getter = getattr(image, "get_flattened_data", None)
    if getter is not None:
        return list(getter())
    return list(image.getdata())


def fraction_box(
    width: int,
    height: int,
    left: float,
    top: float,
    right: float,
    bottom: float,
) -> tuple[int, int, int, int]:
    return (
        max(0, min(width, int(width * left))),
        max(0, min(height, int(height * top))),
        max(0, min(width, int(width * right))),
        max(0, min(height, int(height * bottom))),
    )


def _sample_size(crop: Image.Image) -> tuple[int, int]:
    width = SAMPLE_WIDTH
    height = max(1, round(SAMPLE_WIDTH * crop.height / max(1, crop.width)))
    return width, height


def crop_metrics(image: Image.Image, *, name: str, box: tuple[int, int, int, int]) -> CropMetrics:
    crop = image.crop(box)
    sample = crop.resize(_sample_size(crop))
    pixels = image_pixels(sample)
    luma = sample.convert("L")
    stat = ImageStat.Stat(luma)
    edges = luma.filter(ImageFilter.FIND_EDGES)
    edge_density = sum(1 for px in image_pixels(edges) if px > 24) / len(pixels)
    content_pixels = 0
    dark_pixels = 0
    for red, green, blue in pixels:
        max_channel = max(red, green, blue)
        min_channel = min(red, green, blue)
        mean_channel = (red + green + blue) / 3.0
        if max_channel < 28:
            dark_pixels += 1
        if max_channel > 48 and (max_channel - min_channel > 12 or mean_channel > 70):
            content_pixels += 1
    return CropMetrics(
        name=name,
        box=box,
        mean_luma=float(stat.mean[0]),
        luma_stddev=float(stat.stddev[0]),
        edge_density=edge_density,
        content_ratio=content_pixels / len(pixels),
        dark_ratio=dark_pixels / len(pixels),
        unique_colors=len(set(pixels)),
    )


def is_gameplay_screenshot(path: Path) -> bool:
    stem = path.stem.lower()
    return "results" not in stem and "stage_select" not in stem and "hover" not in stem


def analyze_gameplay_screenshot(
    path: Path,
    *,
    min_surface_score: float = DEFAULT_MIN_SURFACE_SCORE,
    min_content_ratio: float = DEFAULT_MIN_CONTENT_RATIO,
    min_edge_density: float = DEFAULT_MIN_EDGE_DENSITY,
    max_dark_ratio: float = DEFAULT_MAX_DARK_RATIO,
    min_support_unique_colors: int = DEFAULT_MIN_SUPPORT_UNIQUE_COLORS,
    min_support_luma_stddev: float = DEFAULT_MIN_SUPPORT_LUMA_STDDEV,
) -> dict[str, Any]:
    failures: list[str] = []
    if not path.is_file():
        return {
            "ok": False,
            "path": str(path),
            "exists": False,
            "failures": [f"screenshot file is missing: {path}"],
        }
    try:
        image = Image.open(path).convert("RGB")
    except OSError as exc:
        return {
            "ok": False,
            "path": str(path),
            "exists": True,
            "failures": [f"screenshot cannot be opened: {exc}"],
        }

    width, height = image.size
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        failures.append(f"screenshot dimensions {width}x{height} are below {MIN_WIDTH}x{MIN_HEIGHT}")

    crops = [
        crop_metrics(image, name=spec.name, box=spec.box(width, height))
        for spec in GAMEPLAY_CROP_SPECS
    ]
    best = max(crops, key=lambda item: item.surface_score)
    stage_wide = crops[0]
    lower_mid = crops[1]
    support_band = crops[2]
    surface_present = (
        best.surface_score >= min_surface_score
        or stage_wide.content_ratio >= min_content_ratio
        or lower_mid.content_ratio >= min_content_ratio
        or (
            support_band.edge_density >= min_edge_density
            and support_band.dark_ratio <= max_dark_ratio
        )
    )
    if not surface_present:
        failures.append(
            "foreground stage surface is not visible enough "
            f"(best_score={best.surface_score:.3f}, "
            f"stage_wide_content={stage_wide.content_ratio:.3f}, "
            f"lower_mid_content={lower_mid.content_ratio:.3f}, "
            f"support_edge={support_band.edge_density:.3f}, "
            f"support_dark={support_band.dark_ratio:.3f})"
        )

    if (
        support_band.unique_colors < min_support_unique_colors
        and support_band.luma_stddev < min_support_luma_stddev
    ):
        failures.append(
            "foreground support band is an implausible flat-color field "
            f"(unique_colors={support_band.unique_colors}, "
            f"luma_stddev={support_band.luma_stddev:.3f})"
        )

    return {
        "ok": not failures,
        "path": str(path),
        "exists": True,
        "width": width,
        "height": height,
        "failures": failures,
        "best_crop": best.name,
        "best_surface_score": round(best.surface_score, 6),
        "thresholds": {
            "min_surface_score": min_surface_score,
            "min_content_ratio": min_content_ratio,
            "min_edge_density": min_edge_density,
            "max_dark_ratio": max_dark_ratio,
            "min_support_unique_colors": min_support_unique_colors,
            "min_support_luma_stddev": min_support_luma_stddev,
        },
        "crops": [item.to_json() for item in crops],
    }


def _image_sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sample_luma(path: Path) -> list[int]:
    with Image.open(path) as image:
        sample = image.convert("L").resize((SAMPLE_WIDTH, 120))
    return [int(value) for value in image_pixels(sample)]


def analyze_screenshot_sequence(
    paths: list[Path],
    *,
    min_distinct_images: int = 2,
    min_pair_delta: float = DEFAULT_MIN_PAIR_DELTA,
    require_all_distinct: bool = True,
    require_foreground_each: bool = True,
) -> dict[str, Any]:
    failures: list[str] = []
    resolved = [path.expanduser().resolve() for path in paths]
    image_reports = (
        [analyze_gameplay_screenshot(path) for path in resolved]
        if require_foreground_each
        else []
    )
    for report in image_reports:
        failures.extend(str(item) for item in report.get("failures", []))

    existing = [path for path in resolved if path.is_file()]
    if len(existing) != len(resolved):
        missing = [str(path) for path in resolved if not path.is_file()]
        failures.append("sequence screenshot(s) are missing: " + ", ".join(missing))

    readable: list[Path] = []
    samples: list[list[int]] = []
    for path in existing:
        try:
            sample = _sample_luma(path)
        except OSError as exc:
            failures.append(f"sequence screenshot cannot be opened: {path}: {exc}")
            continue
        readable.append(path)
        samples.append(sample)
    if len(readable) < 2:
        failures.append("visual sequence needs at least two readable screenshots")

    digests = [_image_sha1(path) for path in readable]
    distinct_count = len(set(digests))
    if distinct_count < min_distinct_images:
        failures.append(
            f"visual sequence has {distinct_count} distinct image(s); "
            f"expected at least {min_distinct_images}"
        )
    if require_all_distinct and distinct_count != len(digests):
        failures.append("visual sequence contains an exact repeated/stale gameplay frame")

    pair_deltas: list[dict[str, Any]] = []
    for index, (left, right) in enumerate(zip(samples, samples[1:])):
        delta = sum(abs(a - b) for a, b in zip(left, right)) / max(1, len(left))
        pair_deltas.append(
            {
                "left": str(readable[index]),
                "right": str(readable[index + 1]),
                "mean_absolute_luma_delta": round(delta, 6),
            }
        )
        if delta < min_pair_delta:
            failures.append(
                f"visual sequence pair {index}->{index + 1} changed by only "
                f"{delta:.3f}; expected at least {min_pair_delta:.3f}"
            )

    unique_failures = list(dict.fromkeys(failures))
    return {
        "ok": not unique_failures,
        "failures": unique_failures,
        "paths": [str(path) for path in resolved],
        "image_count": len(resolved),
        "distinct_image_count": distinct_count,
        "digests": digests,
        "pair_deltas": pair_deltas,
        "thresholds": {
            "min_distinct_images": min_distinct_images,
            "min_pair_delta": min_pair_delta,
            "require_all_distinct": require_all_distinct,
            "require_foreground_each": require_foreground_each,
        },
        "images": image_reports,
    }


def _node_has_null_world_value(node: dict[str, Any]) -> bool:
    for key in ("world_origin", "world_matrix"):
        value = node.get(key)
        if value is None:
            continue
        if _contains_null(value):
            return True
    return False


def _contains_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, list):
        return any(_contains_null(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_null(item) for item in value.values())
    return False


def analyze_visual_telemetry(events_path: Path) -> dict[str, Any]:
    event_log = harness_events.load_event_log(events_path)
    failures = [f"{events_path}: {failure}" for failure in event_log.failures]
    warnings: list[str] = []
    visual_event_count = 0
    visual_map_count = 0
    visible_map_count = 0
    nonfinite_map_count = 0
    nonrendering_nonfinite_map_count = 0
    invalid_node_count = 0

    for row in event_log.rows:
        line_number = row.line_number
        event = row.event
        kind = event.get("kind")
        if kind not in {"meta_stage.visual_state", "external_stage.visual_state"}:
            continue
        visual_event_count += 1
        frame = event.get("frame")
        payload = event.get("payload")
        if not isinstance(payload, dict):
            failures.append(f"{events_path}:{line_number}: visual_state payload is not an object")
            continue
        stage_gobjs = payload.get("stage_gobjs")
        if not isinstance(stage_gobjs, list):
            failures.append(f"{events_path}:{line_number}: visual_state has no stage_gobjs list")
            continue
        for gobj in runtime_visual_state.stage_gobjs(payload):
            visual_map_count += 1
            visible_pobjs = runtime_visual_state.visible_pobj_count(gobj)
            nonfinite_nodes = (
                runtime_visual_state.integer(
                    gobj.get("nonfinite_world_node_count")
                )
                or 0
            )
            fully_nonrendering = runtime_visual_state.is_fully_nonrendering(gobj)
            if visible_pobjs > 0:
                visible_map_count += 1
            if nonfinite_nodes > 0:
                if fully_nonrendering:
                    nonrendering_nonfinite_map_count += 1
                else:
                    nonfinite_map_count += 1
                    failures.append(
                        f"{events_path}:{line_number}: {kind} frame {frame} map {gobj.get('map_id')} "
                        f"reported {nonfinite_nodes} non-finite world node(s)"
                    )
            nodes = gobj.get("nodes")
            if isinstance(nodes, list) and not fully_nonrendering:
                for node in nodes:
                    if isinstance(node, dict) and _node_has_null_world_value(node):
                        invalid_node_count += 1
                        failures.append(
                            f"{events_path}:{line_number}: {kind} frame {frame} map {gobj.get('map_id')} "
                            f"node {node.get('index')} contains null world transform data"
                        )
                        break

    if visual_event_count == 0:
        warnings.append(f"{events_path}: no visual_state telemetry was observed")

    return {
        "ok": not failures,
        "failures": failures,
        "warnings": warnings,
        "events_path": str(events_path),
        "visual_event_count": visual_event_count,
        "visual_map_count": visual_map_count,
        "visible_map_count": visible_map_count,
        "nonfinite_map_count": nonfinite_map_count,
        "nonrendering_nonfinite_map_count": nonrendering_nonfinite_map_count,
        "invalid_node_count": invalid_node_count,
    }


def gameplay_screenshots_for_run(run: dict[str, Any], *, root: Path = ROOT) -> list[Path]:
    paths: list[Path] = []
    for raw_path in run.get("screenshots", []):
        if not isinstance(raw_path, str) or not raw_path:
            continue
        path = resolve_path(raw_path, root=root)
        if is_gameplay_screenshot(path):
            paths.append(path)
    return paths


def analyze_catalog_run(
    run: dict[str, Any],
    *,
    root: Path = ROOT,
    min_gameplay_passes: int = DEFAULT_MIN_GAMEPLAY_PASSES,
) -> dict[str, Any]:
    failures: list[str] = []
    warnings: list[str] = []
    gameplay_paths = gameplay_screenshots_for_run(run, root=root)
    screenshots = [analyze_gameplay_screenshot(path) for path in gameplay_paths]
    passed_screenshots = sum(1 for item in screenshots if item.get("ok") is True)
    required_passes = (
        len(screenshots)
        if min_gameplay_passes <= 0
        else min(min_gameplay_passes, len(screenshots))
    )
    if not screenshots:
        failures.append("run has no gameplay screenshots")
    elif passed_screenshots < required_passes:
        failures.append(
            f"only {passed_screenshots}/{len(screenshots)} gameplay screenshot(s) "
            f"had visible foreground stage structure; expected {required_passes}"
        )
    for item in screenshots:
        if item.get("ok") is not True:
            failures.extend(str(failure) for failure in item.get("failures", []))
    sequence = analyze_screenshot_sequence(
        gameplay_paths,
        min_distinct_images=(
            len(gameplay_paths)
            if min_gameplay_passes <= 0
            else min(min_gameplay_passes, len(gameplay_paths))
        ),
        require_foreground_each=False,
    )
    failures.extend(str(failure) for failure in sequence.get("failures", []))

    telemetry: dict[str, Any]
    raw_events_path = run.get("events_archive_path")
    if run.get("category") == "original":
        telemetry = {
            "ok": True,
            "skipped": True,
            "reason": "original stages do not emit custom visual_state telemetry",
            "failures": [],
            "warnings": [],
        }
    elif isinstance(raw_events_path, str) and raw_events_path:
        telemetry = analyze_visual_telemetry(resolve_path(raw_events_path, root=root))
        failures.extend(str(failure) for failure in telemetry.get("failures", []))
        warnings.extend(str(warning) for warning in telemetry.get("warnings", []))
    else:
        telemetry = {
            "ok": False,
            "failures": ["run has no events_archive_path"],
            "warnings": [],
        }
        failures.append("run has no events_archive_path")

    unique_failures = list(dict.fromkeys(failures))
    unique_warnings = list(dict.fromkeys(warnings))
    return {
        "ok": not unique_failures,
        "name": run.get("name"),
        "slug": run.get("slug"),
        "slot_index": run.get("slot_index"),
        "repetition": run.get("repetition"),
        "failures": unique_failures,
        "warnings": unique_warnings,
        "screenshot_count": len(screenshots),
        "passed_screenshot_count": passed_screenshots,
        "required_screenshot_pass_count": required_passes,
        "screenshots": screenshots,
        "sequence": sequence,
        "telemetry": telemetry,
    }


def verify_catalog(
    report_path: Path,
    *,
    root: Path = ROOT,
    min_gameplay_passes: int = DEFAULT_MIN_GAMEPLAY_PASSES,
) -> dict[str, Any]:
    report = load_json(report_path.expanduser().resolve())
    failures: list[str] = []
    raw_runs = report.get("runs")
    if not isinstance(raw_runs, list):
        raw_runs = []
        failures.append("source catalog has no runs list")
    runs = [run for run in raw_runs if isinstance(run, dict)]
    if len(runs) != len(raw_runs):
        failures.append("source catalog contains a non-object run")

    actual_run_count = len(runs)
    if report.get("ok") is not True:
        failures.append("source catalog is not marked ok")
    if report.get("complete") is not True:
        failures.append("source catalog is not marked complete")
    for field in ("run_count", "planned_run_count"):
        value = report.get(field)
        if isinstance(value, bool) or not isinstance(value, int):
            failures.append(f"source catalog has no valid {field}")
        elif value != actual_run_count:
            failures.append(
                f"source catalog {field} is {value}, but contains {actual_run_count} run(s)"
            )

    run_reports = [
        analyze_catalog_run(run, root=root, min_gameplay_passes=min_gameplay_passes)
        for run in runs
    ]
    failures.extend(
        f"{run.get('slug') or run.get('name')}: {failure}"
        for run in run_reports
        for failure in run.get("failures", [])
    )
    warnings = [
        f"{run.get('slug') or run.get('name')}: {warning}"
        for run in run_reports
        for warning in run.get("warnings", [])
    ]
    return {
        "schema": "melee.stage_visual_oracle/v1",
        "ok": not failures,
        "source_report": str(report_path.expanduser().resolve()),
        "run_count": len(run_reports),
        "failed_run_count": sum(1 for run in run_reports if run.get("ok") is not True),
        "failures": list(dict.fromkeys(failures)),
        "warnings": list(dict.fromkeys(warnings)),
        "runs": run_reports,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Verify Dolphin stage catalog screenshots and visual telemetry "
            "without golden-pixel comparisons."
        )
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--min-gameplay-passes", type=int, default=DEFAULT_MIN_GAMEPLAY_PASSES)
    parser.add_argument("--json", action="store_true", help="Print the full oracle report.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    result = verify_catalog(
        args.report,
        root=args.root.expanduser().resolve(),
        min_gameplay_passes=args.min_gameplay_passes,
    )
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    elif result["ok"]:
        print(f"ok: visual oracle passed {result['run_count']} catalog run(s)")
    else:
        print("failed: visual oracle found catalog regressions", file=sys.stderr)
        for failure in result["failures"]:
            print(f"- {failure}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
