#!/usr/bin/env -S uv run python
"""Verify meta-stage catalog screenshots and optionally build a contact sheet."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

try:
    from tools.verify_stage_landing_visuals import analyze_screenshot_visual
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    from verify_stage_landing_visuals import analyze_screenshot_visual


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / ".runtime/artifacts/meta-stage-player-contact-catalog/report-v7-all.json"
DEFAULT_CONTACT_SHEET = (
    ROOT / ".runtime/artifacts/meta-stage-player-contact-catalog/contact-sheet-v7-all.png"
)
THUMBNAIL_SIZE = (240, 180)
LABEL_HEIGHT = 36
TILE_PADDING = 10
DEFAULT_COLUMNS = 3


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def resolve_catalog_path(path: str, *, root: Path = ROOT) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate.resolve()


def catalog_stages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    stages = payload.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("meta-stage visual catalog report must contain a non-empty stages list")
    return [stage for stage in stages if isinstance(stage, dict)]


def screenshot_entries(payload: dict[str, Any], *, root: Path = ROOT) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    menu_mode = str(payload.get("menu_mode") or "training")
    for ordinal, stage in enumerate(catalog_stages(payload)):
        stage_id = str(stage.get("stage_id") or stage.get("id") or f"stage_{ordinal}")
        stage_index = stage.get("stage_index")
        stage_failures: list[str] = []
        if stage.get("ok") is not True or stage.get("status") != "ok":
            stage_failures.append(f"catalog stage {stage_id!r} did not finish ok")

        screenshots = stage.get("screenshots")
        if not isinstance(screenshots, list) or not screenshots:
            entries.append(
                {
                    "stage_id": stage_id,
                    "stage_index": stage_index,
                    "screenshot_index": None,
                    "screenshot_kind": "missing",
                    "path": None,
                    "visual": {
                        "ok": False,
                        "failures": [f"catalog stage {stage_id!r} has no screenshots"],
                    },
                    "ok": False,
                    "failures": stage_failures
                    + [f"catalog stage {stage_id!r} has no screenshots"],
                }
            )
            continue

        for screenshot_index, raw_path in enumerate(screenshots):
            if not isinstance(raw_path, str) or not raw_path:
                visual = {"ok": False, "failures": ["screenshot path must be a non-empty string"]}
                resolved: Path | None = None
            else:
                resolved = resolve_catalog_path(raw_path, root=root)
            kind = "contact" if resolved is not None and resolved.stem.endswith("-contact") else "overview"
            if resolved is not None:
                visual = analyze_screenshot_visual(
                    resolved,
                    require_training_hud=kind == "contact" and menu_mode == "training",
                )
            failures = stage_failures + list(visual.get("failures", []))
            entries.append(
                {
                    "stage_id": stage_id,
                    "stage_index": stage_index,
                    "screenshot_index": screenshot_index,
                    "screenshot_kind": kind,
                    "path": str(resolved) if resolved is not None else None,
                    "visual": visual,
                    "ok": not failures,
                    "failures": failures,
                }
            )
    return entries


def apply_duplicate_checks(entries: list[dict[str, Any]]) -> None:
    by_hash: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        visual = entry.get("visual")
        if not isinstance(visual, dict) or visual.get("ok") is not True:
            continue
        sha1 = visual.get("sha1")
        if isinstance(sha1, str) and sha1:
            by_hash.setdefault(sha1, []).append(entry)

    for sha1, matches in by_hash.items():
        if len(matches) < 2:
            continue
        labels = sorted(
            f"{entry.get('stage_id')}:{entry.get('screenshot_kind')}:{entry.get('path')}"
            for entry in matches
        )
        failure = "duplicate screenshot sha1 " + sha1 + " shared by " + ", ".join(labels)
        for entry in matches:
            entry.setdefault("failures", []).append(failure)
            entry["ok"] = False
            visual = entry.setdefault("visual", {})
            if isinstance(visual, dict):
                visual.setdefault("failures", []).append(failure)
                visual["ok"] = False


def verify_catalog(
    report_path: Path,
    *,
    root: Path = ROOT,
    output_contact_sheet: Path | None = None,
    columns: int = DEFAULT_COLUMNS,
) -> dict[str, Any]:
    resolved_report = report_path.expanduser().resolve()
    payload = load_json(resolved_report)
    failures: list[str] = []
    if payload.get("ok") is not True:
        failures.append("catalog report ok flag is not true")
    stages = catalog_stages(payload)
    declared_stage_count = payload.get("stage_count")
    if isinstance(declared_stage_count, int) and not isinstance(declared_stage_count, bool):
        if declared_stage_count != len(stages):
            failures.append(
                f"catalog stage_count {declared_stage_count} does not match {len(stages)} stages"
            )

    entries = screenshot_entries(payload, root=root)
    apply_duplicate_checks(entries)
    failures.extend(
        failure
        for entry in entries
        if entry.get("ok") is not True
        for failure in entry.get("failures", [])
        if isinstance(failure, str)
    )

    contact_sheet_path: str | None = None
    if output_contact_sheet is not None:
        contact_sheet_path = str(
            write_contact_sheet(entries, output_contact_sheet, columns=columns)
        )

    unique_failures = list(dict.fromkeys(failures))
    ok = not unique_failures
    return {
        "schema": "melee.meta_stage_visual_catalog_report/v1",
        "ok": ok,
        "failures": unique_failures,
        "source_report": str(resolved_report),
        "stage_count": len(stages),
        "screenshot_count": len(entries),
        "contact_sheet": contact_sheet_path,
        "screenshots": entries,
    }


def _thumbnail_resample() -> int:
    return getattr(getattr(Image, "Resampling", Image), "LANCZOS")


def _entry_label(entry: dict[str, Any]) -> str:
    stage_id = str(entry.get("stage_id") or "stage")
    kind = str(entry.get("screenshot_kind") or "screenshot")
    status = "ok" if entry.get("ok") is True else "FAIL"
    return f"{stage_id} / {kind} / {status}"


def write_contact_sheet(
    entries: list[dict[str, Any]],
    output_path: Path,
    *,
    columns: int = DEFAULT_COLUMNS,
) -> Path:
    if columns <= 0:
        raise ValueError("columns must be positive")
    output = output_path.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    rows = max(1, (len(entries) + columns - 1) // columns)
    tile_width = THUMBNAIL_SIZE[0] + TILE_PADDING * 2
    tile_height = THUMBNAIL_SIZE[1] + LABEL_HEIGHT + TILE_PADDING * 2
    sheet = Image.new("RGB", (columns * tile_width, rows * tile_height), (24, 24, 28))
    draw = ImageDraw.Draw(sheet)

    for index, entry in enumerate(entries):
        col = index % columns
        row = index // columns
        x = col * tile_width + TILE_PADDING
        y = row * tile_height + TILE_PADDING
        path = entry.get("path")
        image: Image.Image
        if isinstance(path, str) and Path(path).is_file():
            image = Image.open(path).convert("RGB")
            image.thumbnail(THUMBNAIL_SIZE, _thumbnail_resample())
        else:
            image = Image.new("RGB", THUMBNAIL_SIZE, (64, 20, 20))
        frame = Image.new("RGB", THUMBNAIL_SIZE, (12, 12, 14))
        paste_x = (THUMBNAIL_SIZE[0] - image.width) // 2
        paste_y = (THUMBNAIL_SIZE[1] - image.height) // 2
        frame.paste(image, (paste_x, paste_y))
        sheet.paste(frame, (x, y))
        label = _entry_label(entry)
        draw.text((x, y + THUMBNAIL_SIZE[1] + 8), label[:42], fill=(235, 235, 235))
        if entry.get("ok") is not True:
            draw.rectangle(
                (x, y, x + THUMBNAIL_SIZE[0] - 1, y + THUMBNAIL_SIZE[1] - 1),
                outline=(230, 72, 72),
                width=3,
            )

    sheet.save(output)
    return output


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify screenshots referenced by a meta-stage runtime catalog report.",
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument(
        "--output-contact-sheet",
        type=Path,
        default=None,
        help="Write a PNG contact sheet for the verified catalog screenshots.",
    )
    parser.add_argument("--columns", type=int, default=DEFAULT_COLUMNS)
    parser.add_argument("--json", action="store_true", help="Print the full JSON report.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    contact_sheet = args.output_contact_sheet
    result = verify_catalog(
        args.report,
        output_contact_sheet=contact_sheet,
        columns=args.columns,
    )
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    elif result["ok"]:
        print(
            "ok: verified "
            f"{result['screenshot_count']} screenshots across {result['stage_count']} stages"
        )
        if result.get("contact_sheet"):
            print(f"contact_sheet: {result['contact_sheet']}")
    else:
        print("failed: meta-stage visual catalog has invalid screenshots", file=sys.stderr)
        for failure in result["failures"]:
            print(f"- {failure}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
