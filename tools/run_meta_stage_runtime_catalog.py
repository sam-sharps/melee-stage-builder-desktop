#!/usr/bin/env -S uv run python
"""Run Dolphin meta-stage runtime probes for every stage in a GRCB build."""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

try:
    from tools import custom_sss_layout, stage_folders, verify_meta_stage_runtime
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import custom_sss_layout
    import stage_folders
    import verify_meta_stage_runtime


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = ROOT / "stage-editor"
if str(STAGE_EDITOR) not in sys.path:
    sys.path.insert(0, str(STAGE_EDITOR))

import stage_patcher  # noqa: E402

DEFAULT_MANIFEST = ROOT / "tests/fixtures/meta_stage/golden_meta_stage_build.json"
DEFAULT_OUTPUT_DIR = ROOT / ".runtime/artifacts/meta-stages"
DEFAULT_REPORT = ROOT / ".runtime/artifacts/meta-stage-runtime-catalog/report.json"
DEFAULT_SCENARIO_DIR = ROOT / ".runtime/artifacts/meta-stage-runtime-catalog/scenarios"
DEFAULT_SCREENSHOT_DIR = ROOT / ".runtime/artifacts/meta-stage-runtime-catalog/screenshots"
DEFAULT_ISO = ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso"
DEFAULT_OFFSETS = ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso.offsets.json"
DEFAULT_DOLPHIN = ROOT / "dolphin-emu/build-agent/Binaries/dolphin-emu-nogui"
DEFAULT_LOAD_STATE = ROOT / ".runtime/artifacts/title_to_training_sss_stage_select_ready_probe.sav"
DEFAULT_BUILD_SUMMARY = DEFAULT_OUTPUT_DIR / "meta_stage_build.summary.json"
DEFAULT_BUNDLE = DEFAULT_OUTPUT_DIR / "meta_stage_bundle.grcb"
PLAYER_CONTACT_HORIZONTAL_CLEARANCE = 8.0
PLAYER_CONTACT_VERTICAL_EPSILON = 0.001
PLAYER_CONTACT_NEAR_FLOOR_DROP = 2.0
PLAYER_CONTACT_FIGHTER_HEIGHT = 20.0
PLAYER_CONTACT_OVERHEAD_MARGIN = 2.0
CUSTOM_SSS_HOVER_DWELL_FRAMES = 180


def slug(value: object, fallback: str = "stage") -> str:
    text = str(value or fallback).strip().lower()
    out = []
    last_sep = False
    for char in text:
        if char.isalnum():
            out.append(char)
            last_sep = False
        elif not last_sep:
            out.append("_")
            last_sep = True
    cleaned = "".join(out).strip("_")
    return cleaned or fallback


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def run_checked(command: list[str], *, cwd: Path = ROOT) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command,
        cwd=cwd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        if completed.stdout:
            sys.stdout.write(completed.stdout)
        if completed.stderr:
            sys.stderr.write(completed.stderr)
        raise subprocess.CalledProcessError(
            completed.returncode,
            command,
            output=completed.stdout,
            stderr=completed.stderr,
        )
    return completed


def build_meta_stage_manifest(
    *,
    manifest: Path,
    output_dir: Path,
    summary: Path,
) -> dict[str, Any]:
    run_checked(
        [
            str(ROOT / "tools/build_meta_stage.py"),
            "--manifest",
            str(manifest),
            "--output-dir",
            str(output_dir),
            "--summary",
            str(summary),
        ]
    )
    return load_json(summary)


def selected_stages(build_summary: dict[str, Any], requested: set[str] | None) -> list[dict[str, Any]]:
    stages = build_summary.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("meta-stage build summary must contain a non-empty stages list")

    selected: list[dict[str, Any]] = []
    for index, raw_stage in enumerate(stages):
        if not isinstance(raw_stage, dict):
            continue
        stage_id = str(raw_stage.get("id") or "")
        stage_index = raw_stage.get("index")
        keys = {stage_id, str(stage_index)}
        if requested is not None and keys.isdisjoint(requested):
            continue
        if not isinstance(stage_index, int) or isinstance(stage_index, bool):
            raise ValueError(f"stage {index} has invalid index {stage_index!r}")
        if not stage_id:
            raise ValueError(f"stage {index} has no id")
        selected.append(raw_stage)

    if requested is not None and not selected:
        raise ValueError("no requested stages matched the build summary")
    return selected


def catalog_logical_entries(manifest: dict[str, Any], card: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Resolve visible logical identities from immutable routes and a validated card.

    Saved order can place a copy anywhere; its source asset number is never its
    screen position. Unknown saved IDs remain ignored, as in the native model.
    """
    build = manifest.get("visual_archive_build", manifest)
    originals = manifest.get("dol_patch", build.get("dol_patch", {})).get("original_tournament_stages", [])
    folder_layout = any("folder_id" in row for row in [*originals, *build.get("stages", [])])
    assets = {row["slot_index"]: {"id": row["stage_id"], "asset": row["slot_index"], "protected": True,
              **({"folder_id": "originals"} if folder_layout else {})}
              for row in originals}
    # Imported originals can also have hidden editable duplication sources.
    # Their visible route stays native and has no package identity of its own.
    protected_source_slots = {
        row["duplication_source_slot"] for row in build.get("stages", [])
        if row.get("hidden_template") and row.get("protected_template")
        and isinstance(row.get("duplication_source_slot"), int)
        and not isinstance(row["duplication_source_slot"], bool)
    }
    identities = {}
    for row in build.get("stages", []):
        # Skin assets are routes for an existing tile, never logical entries or
        # editable copy sources, even if a saved order still mentions their ID.
        if row.get("hidden_skin"):
            continue
        identity = row.get("catalog_identity", {})
        if not identity.get("stage_id") and row.get("external_stage_id"):
            from tools.build_stage_iso import stage_catalog_order_id
            identity = {"stage_id": stage_catalog_order_id(row)}
        if not identity.get("stage_id"):
            raise ValueError("Installed stage lacks a stable catalog identity")
        if "package_sha1" in identity:
            identities[row["slot_index"]] = identity
        if not row.get("hidden_template"):
            assets[row["slot_index"]] = {
                "id": identity["stage_id"], "asset": row["slot_index"],
                "protected": row["slot_index"] in protected_source_slots,
                **({"folder_id": row["folder_id"]} if folder_layout else {}),
            }
    card = card or {}
    deleted = {int(row["stage_id_hash"], 16) for row in card.get("catalog", []) if row["kind"] == "deleted"}
    # Native defaults group protected originals, editable authored/copy stages,
    # then imports without editable duplication sources.
    entries = [row for _, row in sorted(assets.items()) if row["protected"]]
    entries.extend(row for _, row in sorted(assets.items())
                   if not row["protected"] and row["asset"] in identities and row["id"] not in deleted)
    for row in card.get("catalog", []):
        if row["kind"] != "copy":
            continue
        for asset, identity in sorted(identities.items()):
            base = row["base"]
            if (identity["stage_id"] == int(row["package_stage_id_hash"], 16)
                    and identity["package_version"] == base["package_version"]
                    and identity["package_sha1"] == base["package_sha1"]):
                entries.append({"id": int(row["stage_id_hash"], 16), "asset": asset, "protected": False,
                                **({"folder_id": "custom"} if folder_layout else {})})
                break
    entries.extend(row for _, row in sorted(assets.items())
                   if not row["protected"] and row["asset"] not in identities)
    by_id = {row["id"]: row for row in entries}
    if len(by_id) != len(entries):
        raise ValueError("Duplicate logical catalog identity")
    ordered = []
    for key in card.get("catalog_order", []):
        row = by_id.pop(int(key, 16), None)
        if row is not None:
            ordered.append(row)
    ordered.extend(row for row in entries if row["id"] in by_id)
    if folder_layout:
        for page in stage_folders.pages(ordered):
            for slot, index in enumerate(page["logical_indices"]):
                ordered[index].update(page=page["page_index"], slot=slot,
                                      folder_index=page["folder_index"])
    return ordered


def catalog_neutral_copy_insertion(manifest: dict[str, Any], entries: list[dict[str, int]],
                                   source_id: int) -> int:
    """Predict the model's insertion using immutable asset types, not results."""
    build = manifest.get("visual_archive_build", manifest)
    editable = {row["slot_index"] for row in build.get("stages", [])
                if row.get("catalog_identity", {}).get("package_sha1")}
    ids = [row["id"] for row in entries]
    if source_id not in ids:
        raise ValueError("Neutral duplication source is absent from the logical catalog")
    if not entries[ids.index(source_id)]["protected"]:
        raise ValueError("Neutral duplication source must be a protected original")
    groups = [0 if row["protected"] else (1 if row["asset"] in editable else 2)
              for row in entries]
    if groups != sorted(groups):
        return ids.index(source_id) + 1
    return sum(group < 2 for group in groups)


def installed_sss_slot_map(
    package_manifest: dict[str, Any],
    build_summary: dict[str, Any],
) -> tuple[dict[int, int], int]:
    visual_build = package_manifest.get("visual_archive_build")
    if not isinstance(visual_build, dict):
        raise ValueError("package manifest has no visual_archive_build object")
    visible_count = visual_build.get("selectable_stage_count")
    if (
        not isinstance(visible_count, int)
        or isinstance(visible_count, bool)
        or visible_count <= 0
        or visible_count > custom_sss_layout.CUSTOM_PACKAGE_ENTRY_COUNT
    ):
        raise ValueError(
            "package manifest visual_archive_build.selectable_stage_count must be "
            f"1..{custom_sss_layout.CUSTOM_PACKAGE_ENTRY_COUNT}"
        )
    # Additional imported stages may occupy page two while every editable
    # stage under test is still on page one. Metadata counts the current page.
    visible_count = min(visible_count, custom_sss_layout.CUSTOM_PACKAGE_SLOT_COUNT)
    installed_stages = visual_build.get("stages")
    if not isinstance(installed_stages, list):
        raise ValueError("package manifest visual_archive_build.stages must be a list")

    summary_stages = build_summary.get("stages")
    if not isinstance(summary_stages, list):
        raise ValueError("meta-stage build summary stages must be a list")
    summary_by_index = {
        int(stage["index"]): stage
        for stage in summary_stages
        if isinstance(stage, dict)
        and isinstance(stage.get("index"), int)
        and not isinstance(stage.get("index"), bool)
    }

    result: dict[int, int] = {}
    occupied_slots: set[int] = set()
    for entry_index, entry in enumerate(installed_stages):
        if not isinstance(entry, dict) or entry.get("package_index") is None:
            continue
        package_index = entry.get("package_index")
        slot_index = entry.get("slot_index")
        if not isinstance(package_index, int) or isinstance(package_index, bool):
            raise ValueError(
                f"package manifest stage {entry_index} package_index must be an integer"
            )
        if package_index not in summary_by_index:
            raise ValueError(
                f"package manifest stage {entry_index} references unknown package_index "
                f"{package_index}"
            )
        if not isinstance(slot_index, int) or isinstance(slot_index, bool):
            raise ValueError(
                f"package manifest stage {entry_index} slot_index must be an integer"
            )
        if entry.get("hidden_template") is True:
            if not 0 <= slot_index < custom_sss_layout.CUSTOM_PACKAGE_ENTRY_COUNT:
                raise ValueError(f"hidden template asset must be in package entries 0..{custom_sss_layout.CUSTOM_PACKAGE_ENTRY_COUNT - 1}")
            source = entry.get("duplication_source_slot")
            if source is None:
                if entry.get("legacy_copy_source_only") is not True:
                    raise ValueError("hidden template has no duplication source")
            else:
                # This is an immutable asset slot, not the copy source's
                # logical position in the compact catalog grid. Sparse pack
                # assignments can exceed the number of visible tiles.
                if (not isinstance(source, int) or isinstance(source, bool)
                        or not 0 <= source < custom_sss_layout.CUSTOM_PACKAGE_ENTRY_COUNT):
                    raise ValueError(f"hidden template duplication source must be an asset slot in 0..{custom_sss_layout.CUSTOM_PACKAGE_ENTRY_COUNT - 1}")
                if entry.get("legacy_copy_source_only"):
                    raise ValueError("legacy template cannot expose a duplication source")
        elif "folder_id" in entry:
            if not 0 <= slot_index < custom_sss_layout.CUSTOM_PACKAGE_ENTRY_COUNT:
                raise ValueError("Folder stage has an invalid backing asset slot")
        elif slot_index >= custom_sss_layout.CUSTOM_PACKAGE_SLOT_COUNT:
            raise ValueError(
                "runtime catalog navigation currently requires editable stages "
                "on SSS page one; imported stages may occupy either page"
            )
        else:
            custom_sss_layout.validate_package_slot(slot_index, custom_sss_layout.CUSTOM_PACKAGE_SLOT_COUNT)
        if package_index in result:
            raise ValueError(f"duplicate installed package_index {package_index}")
        if slot_index in occupied_slots:
            raise ValueError(f"duplicate installed slot_index {slot_index}")

        summary_stage = summary_by_index[package_index]
        summary_payload = summary_stage.get("stage")
        summary_name = (
            summary_payload.get("name") if isinstance(summary_payload, dict) else None
        )
        installed_name = entry.get("stage_name")
        if (
            isinstance(summary_name, str)
            and summary_name.strip()
            and isinstance(installed_name, str)
            and installed_name.strip()
            and summary_name.strip().casefold() != installed_name.strip().casefold()
        ):
            raise ValueError(
                f"installed package_index {package_index} stage name {installed_name!r} "
                f"does not match build summary name {summary_name!r}"
            )
        result[package_index] = slot_index
        occupied_slots.add(slot_index)

    return result, visible_count


def installed_template_routes(package_manifest: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Keep physical asset identity separate from the visible duplication tile."""
    stages = package_manifest["visual_archive_build"]["stages"]
    routes = {
        entry["package_index"]: dict(entry)
        for entry in stages
        if entry.get("hidden_template") is True and entry.get("package_index") is not None
    }
    skins = {entry["slot_index"]: entry for entry in stages if entry.get("hidden_skin")}
    if not skins:
        return routes
    logical = {entry["asset"]: entry["id"] for entry in catalog_logical_entries(package_manifest)}
    for route in routes.values():
        source = route.get("duplication_source_slot")
        if source not in skins:
            continue
        parent = skins[source].get("skin_parent_entry")
        if parent not in logical:
            raise ValueError("Skin duplication requires an installed visible parent")
        siblings = sorted(slot for slot, skin in skins.items() if skin.get("skin_parent_entry") == parent)
        expected = {"duplication_parent_slot": parent,
                    "duplication_skin_index": siblings.index(source) + 1,
                    "source_logical_id": logical[parent]}
        for key, value in expected.items():
            if key in route and route[key] != value:
                raise ValueError(f"Skin duplication has incorrect {key}")
            route[key] = value
    return routes


def skip_legacy_templates(stages: list[dict[str, Any]], routes: dict[int, dict[str, Any]],
                          *, explicit: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    skipped = [stage for stage in stages
               if routes.get(int(stage["index"]), {}).get("legacy_copy_source_only") is True]
    if skipped and explicit:
        raise ValueError("legacy-only templates cannot be duplicated through the public stage menu")
    return [stage for stage in stages if stage not in skipped], skipped


def stage_count(stage: dict[str, Any], key: str) -> int:
    counts = stage.get("counts")
    if not isinstance(counts, dict):
        raise ValueError(f"stage {stage.get('id')!r} has no counts object")
    value = counts.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"stage {stage.get('id')!r} counts.{key} is not an integer")
    return value


def stage_summary_path(stage: dict[str, Any]) -> Path:
    summary_file = stage.get("summary_file")
    if isinstance(summary_file, dict):
        path = summary_file.get("path")
    else:
        path = summary_file
    if not isinstance(path, str) or not path:
        raise ValueError(
            f"stage {stage.get('id')!r} has no summary_file path; "
            "rebuild the meta-stage manifest before requiring player contact"
        )
    return Path(path).expanduser().resolve()


def load_stage_summary(stage: dict[str, Any]) -> dict[str, Any]:
    path = stage_summary_path(stage)
    if not path.is_file():
        raise FileNotFoundError(f"stage summary does not exist: {path}")
    summary = load_json(path)
    summary["_summary_path"] = str(path)
    return summary


def runtime_stage_scale(stage: dict[str, Any]) -> float:
    stage_payload = stage.get("stage")
    if not isinstance(stage_payload, dict):
        return 1.0
    base_template = stage_payload.get("base_template")
    if not isinstance(base_template, str) or not base_template:
        return 1.0
    return float(stage_patcher.runtime_stage_info_scale_for_stage(base_template))


def finite_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def line_drop_through_map(summary: dict[str, Any]) -> dict[int, bool]:
    line_flags: dict[int, bool] = {}
    components = summary.get("components")
    if not isinstance(components, list):
        return line_flags
    for component in components:
        if not isinstance(component, dict):
            continue
        flags = component.get("flags")
        drop_through = bool(flags.get("drop_through")) if isinstance(flags, dict) else False
        line_ids = component.get("collision_line_ids")
        if not isinstance(line_ids, list):
            continue
        for line_id in line_ids:
            if isinstance(line_id, int) and not isinstance(line_id, bool) and line_id >= 0:
                line_flags[line_id] = drop_through
    return line_flags


def line_techable_map(summary: dict[str, Any]) -> dict[int, bool]:
    line_flags: dict[int, bool] = {}
    components = summary.get("components")
    if not isinstance(components, list):
        return line_flags
    for component in components:
        if not isinstance(component, dict):
            continue
        flags = component.get("flags")
        techable = flags.get("techable", True) if isinstance(flags, dict) else True
        line_ids = component.get("collision_line_ids")
        if not isinstance(line_ids, list):
            continue
        for line_id in line_ids:
            if isinstance(line_id, int) and not isinstance(line_id, bool) and line_id >= 0:
                line_flags[line_id] = bool(techable)
    return line_flags


def motion_map(summary: dict[str, Any]) -> dict[int, dict[str, Any]]:
    motions = summary.get("motions")
    if not isinstance(motions, list):
        return {}
    mapped: dict[int, dict[str, Any]] = {}
    for motion in motions:
        if not isinstance(motion, dict):
            continue
        index = motion.get("index")
        if isinstance(index, int) and not isinstance(index, bool) and index >= 0:
            mapped[index] = motion
    return mapped


def motion_point(motion: dict[str, Any], key: str) -> tuple[float, float] | None:
    raw = motion.get(key)
    if not isinstance(raw, dict):
        return None
    x = finite_number(raw.get("x"))
    y = finite_number(raw.get("y"))
    if x is None or y is None:
        return None
    return x, y


def edge_probe_from_manifest_entry(
    entry: dict[str, Any],
    *,
    drop_through_by_line: dict[int, bool],
    techable_by_line: dict[int, bool],
    motions_by_index: dict[int, dict[str, Any]],
) -> dict[str, Any] | None:
    if entry.get("ok") is not True or entry.get("collision_expected") is not True:
        return None
    # Explicit imported segments include walls and ceilings, even when their
    # slope spans enough X to resemble a floor. Only the collision kind tells
    # us whether a falling fighter can land on it or be intercepted by it.
    directions = entry.get("collision_directions")
    if (not isinstance(directions, list) or not directions
            or any(type(direction) is not int or direction != 1 for direction in directions)):
        return None
    edge_space = entry.get("edge_space")
    motion_index = entry.get("motion_index")
    line_ids = entry.get("line_ids")
    if not isinstance(line_ids, list) or not line_ids:
        return None
    parsed_line_ids: list[int] = []
    for line_id in line_ids:
        if isinstance(line_id, bool) or not isinstance(line_id, int) or line_id < 0:
            return None
        parsed_line_ids.append(line_id)

    edge = entry.get("collision_edge")
    if not isinstance(edge, dict):
        return None
    x0 = finite_number(edge.get("x0"))
    x1 = finite_number(edge.get("x1"))
    y0 = finite_number(edge.get("y0"))
    y1 = finite_number(edge.get("y1"))
    if x0 is None or x1 is None or y0 is None or y1 is None:
        return None
    candidate = edge_space == "world" and motion_index is None
    swept_min_y = None
    if not candidate:
        if edge_space != "local" or not isinstance(motion_index, int):
            return None
        motion = motions_by_index.get(motion_index)
        if motion is None:
            return None
        start = motion_point(motion, "start")
        end = motion_point(motion, "end")
        if start is None or end is None:
            return None
        route = [start, end]
        if motion.get("type") == "path":
            raw_points = motion.get("path_points")
            if not isinstance(raw_points, list) or len(raw_points) < 2:
                return None
            route = [motion_point({"point": point}, "point") for point in raw_points]
            if any(point is None for point in route):
                return None
        x_values = [x + point[0] for point in route for x in (x0, x1)]
        y_values = [y + point[1] for point in route for y in (y0, y1)]
        swept_min_y = min(y_values)
        x0 = min(x_values)
        x1 = max(x_values)
        y0 = max(y_values)
        y1 = y0
    horizontal_span = abs(x1 - x0)
    if horizontal_span < 8.0:
        return None
    length = math.hypot(x1 - x0, y1 - y0)
    if length < 8.0:
        return None
    return {
        "surface_id": entry.get("surface_id"),
        "line_ids": list(entry.get("runtime_line_ids", parsed_line_ids)),
        **({"package_line_ids": parsed_line_ids} if "runtime_line_ids" in entry else {}),
        "x0": x0,
        "x1": x1,
        "y0": y0,
        "y1": y1,
        "candidate": candidate,
        "swept_min_y": swept_min_y,
        "drop_through": any(drop_through_by_line.get(line_id, False) for line_id in parsed_line_ids),
        "techable": all(techable_by_line.get(line_id, True) for line_id in parsed_line_ids),
        "length": length,
    }


def edge_y_at_x(probe: dict[str, Any], x: float) -> float:
    x0 = float(probe["x0"])
    x1 = float(probe["x1"])
    y0 = float(probe["y0"])
    y1 = float(probe["y1"])
    if abs(x1 - x0) < 0.0001:
        return max(y0, y1)
    t = (x - x0) / (x1 - x0)
    return y0 + (y1 - y0) * t


def probe_candidate_xs(probe: dict[str, Any]) -> list[float]:
    left = min(float(probe["x0"]), float(probe["x1"]))
    right = max(float(probe["x0"]), float(probe["x1"]))
    span = right - left
    if span < PLAYER_CONTACT_HORIZONTAL_CLEARANCE * 2:
        return []
    edge_margin = min(18.0, max(PLAYER_CONTACT_HORIZONTAL_CLEARANCE, span * 0.25))
    left += edge_margin
    right -= edge_margin
    return [
        left + (right - left) * fraction
        for fraction in (0.5, 0.35, 0.65, 0.2, 0.8, 0.1, 0.9, 0.0, 1.0)
    ]


def probe_spans_x(probe: dict[str, Any], x: float) -> bool:
    left = min(float(probe["x0"]), float(probe["x1"]))
    right = max(float(probe["x0"]), float(probe["x1"]))
    return left - 0.001 <= x <= right + 0.001


def probe_overlaps_x_window(probe: dict[str, Any], x: float, *, clearance: float) -> bool:
    left = min(float(probe["x0"]), float(probe["x1"]))
    right = max(float(probe["x0"]), float(probe["x1"]))
    return left <= x + clearance and right >= x - clearance


def stick_pulse_entries(
    directions: list[str],
    *,
    hold_frames: int = 14,
    release_gap_frames: int = 18,
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    frame = 0
    stick_values = {
        "up": (0.5, 1.0),
        "down": (0.5, 0.0),
        "left": (0.0, 0.5),
        "right": (1.0, 0.5),
    }
    for direction in directions:
        if direction not in stick_values:
            raise ValueError(f"unsupported selector direction {direction!r}")
        sx, sy = stick_values[direction]
        entries.append({"frame": frame, "sx": sx, "sy": sy})
        entries.append({"frame": frame + hold_frames, "sx": 0.5, "sy": 0.5})
        frame += hold_frames + release_gap_frames
    return entries


def directions_between_custom_sss_slots(
    start_slot: int,
    target_slot: int,
    *,
    visible_count: int,
) -> list[str]:
    path = custom_sss_layout.slot_path_between(
        start_slot,
        target_slot,
        visible_count=visible_count,
    )
    directions: list[str] = []
    for current_slot, next_slot in zip(path, path[1:]):
        for direction in ("down", "right", "left", "up"):
            if (
                custom_sss_layout.custom_sss_neighbor(
                    current_slot,
                    direction,
                    visible_count=visible_count,
                )
                == next_slot
            ):
                directions.append(direction)
                break
        else:  # pragma: no cover - guarded by slot_path_between
            raise RuntimeError(f"no direction from slot {current_slot} to {next_slot}")
    return directions


def custom_sss_select_entries(target_slot: int, *, visible_count: int) -> list[dict[str, Any]]:
    custom_sss_layout.validate_package_slot(target_slot, visible_count)
    target_x, target_y, _target_z = custom_sss_layout.selector_world_center(target_slot)
    entries: list[dict[str, Any]] = []
    frame = 0

    def move_axis(delta: float, *, axis: str) -> None:
        nonlocal frame
        active_frames = max(0, int(round(abs(delta) / 1.5)))
        if active_frames == 0:
            return
        value = 1.0 if delta > 0 else 0.0
        if axis == "x":
            entries.append({"frame": frame, "sx": value, "sy": 0.5})
            entries.append({"frame": frame + active_frames, "sx": 0.5, "sy": 0.5})
        else:
            entries.append({"frame": frame, "sx": 0.5, "sy": value})
            entries.append({"frame": frame + active_frames, "sx": 0.5, "sy": 0.5})
        frame += active_frames + 8

    # Native SSS starts at world (0, -13). Drive the actual Melee cursor to
    # the selected native tile; do not infer selection from a transient hover.
    move_axis(target_y - (-13.0), axis="y")
    move_axis(target_x, axis="x")
    confirm_frame = max((int(entry["frame"]) for entry in entries), default=0)
    confirm_frame += CUSTOM_SSS_HOVER_DWELL_FRAMES
    entries.extend(
        [
            {"frame": confirm_frame, "buttons": ["A"]},
            {"frame": confirm_frame + 5, "buttons": []},
        ]
    )
    return entries


def cold_boot_training_css_actions() -> list[dict[str, Any]]:
    return [
        {
            "id": "meta_stage_title_to_training_css",
            "type": "script",
            "pad": 1,
            "at": {"frame": 0},
            "entries": [
                {"frame": 300, "buttons": ["START"]},
                {"frame": 304, "buttons": []},
                {"frame": 400, "buttons": ["START"]},
                {"frame": 404, "buttons": []},
                {"frame": 1005, "buttons": ["A"]},
                {"frame": 1009, "buttons": []},
                {"frame": 1350, "sx": 0.5, "sy": 1.0},
                {"frame": 1362, "sx": 0.5, "sy": 0.5},
                {"frame": 1450, "buttons": ["A"]},
                {"frame": 1454, "buttons": []},
            ],
        },
        {
            "id": "meta_stage_css_prepare_start",
            "type": "script",
            "pad": 1,
            "at": {
                "kind": "character_select.state",
                "where": {
                    "menu_key": "training_css",
                    "ready": True,
                },
                "after_frames": 12,
            },
            "entries": [
                {"frame": 0, "sx": 0.0, "sy": 1.0},
                {"frame": 40, "sx": 0.5, "sy": 0.5},
                {"frame": 50, "sx": 1.0, "sy": 0.5},
                {"frame": 57, "sx": 0.5, "sy": 0.5},
                {"frame": 58, "sx": 0.5, "sy": 0.0},
                {"frame": 61, "sx": 0.5, "sy": 0.5},
                {"frame": 65, "buttons": ["A"]},
                {"frame": 69, "buttons": []},
            ],
        },
        {
            "id": "start_training_css_to_populated_custom_sss",
            "type": "script",
            "pad": 1,
            "at": {
                "kind": "character_select.state",
                "where": {
                    "menu_key": "training_css",
                    "ready": True,
                    "start_actionable": True,
                },
                "after_frames": 8,
            },
            "entries": [
                {"frame": 0, "buttons": ["START"]},
                {"frame": 5, "buttons": []},
            ],
        },
    ]


def cold_boot_vs_css_actions() -> list[dict[str, Any]]:
    # The shipped VS screen uses retail's empty player defaults. Select the
    # catalog's two test fighters explicitly through connected controllers.
    # mnCharSel_CursorThink clamps the hand at (-35, 25), moves 1.24 units per
    # full cardinal-stick frame, and holds the token at (hand.x+2.7, hand.y-2).
    # These offsets put P1 in Fox's icon and P2 in Falco's icon; START is still
    # gated on the native ready state, never a forced CSS transition.
    actions = []
    for pad, fighter, right_frames in ((1, "fox", 9), (2, "falco", 4)):
        actions.append({
            "id": f"select_vs_css_p{pad}_{fighter}",
            "type": "script",
            "pad": pad,
            "at": {
                "kind": "menu.ready",
                "where": {"menu_key": "vs_css"},
                "after_frames": 60,
            },
            "entries": [
                {"frame": 0, "sx": 0.0, "sy": 1.0, "buttons": []},
                {"frame": 90, "sx": 0.5, "sy": 0.5},
                {"frame": 98, "sx": 1.0, "sy": 0.5},
                {"frame": 98 + right_frames, "sx": 0.5, "sy": 0.5},
                {"frame": 120, "sx": 0.5, "sy": 0.0},
                {"frame": 131, "sx": 0.5, "sy": 0.5},
                {"frame": 140, "buttons": ["A"]},
                {"frame": 148, "buttons": []},
            ],
        })
    return [
        *actions,
        {
            "id": "start_ready_vs_css_to_custom_sss",
            "type": "script",
            "pad": 1,
            "at": {
                "kind": "character_select.state",
                "where": {
                    "menu_key": "vs_css", "ready": True,
                    "start_actionable": True,
                },
                "after_frames": 16,
            },
            "entries": [
                {"frame": 0, "buttons": ["START"]},
                {"frame": 8, "buttons": []},
            ],
        }
    ]


def catalog_grid_dimensions(count: int) -> tuple[int, int]:
    """One folder per screen, with larger tiles for small collections."""
    if isinstance(count, bool) or not 0 <= count <= stage_folders.LOGICAL_CAPACITY:
        raise ValueError("folder count must be in 0..128")
    columns, rows = 6, 4
    if 0 < count <= 12:
        if count <= 4:
            columns = count
        elif count <= 6 or count == 9:
            columns = 3
        else:
            columns = 4
        rows = (count + columns - 1) // columns
    while columns * rows < count:
        if columns <= rows * 3 // 2:
            columns += 1
        else:
            rows += 1
    return columns, rows


def catalog_grid_world_center(slot: int, *, folder_count: int = 24) -> tuple[float, float]:
    """Source-owned folder grid; asset bank indices remain separate."""
    if isinstance(slot, bool) or not 0 <= slot < stage_folders.SLOTS_PER_PAGE:
        raise ValueError("catalog grid slot must be in 0..127")
    count = max(folder_count, slot + 1)
    columns, rows = catalog_grid_dimensions(count)
    row, column = divmod(slot, columns)
    dx, dy = min(488.0 / columns, 122.0), min(236.0 / rows, 92.0)
    row_length = count - row * columns if count <= 12 and row == rows - 1 else columns
    x = 320.0 + (column + .5 - row_length / 2) * dx
    y = 214.0 + (row + .5 - rows / 2) * dy
    return -21.6 + (x - 80.0) * 8.64 / 96.0, 17.0 - (y - 66.85) * 6.3 / 64.17


def catalog_grid_position(
    logical_index: int, *, catalog_entries: list[dict[str, Any]] | None = None,
    live_catalog: dict[str, Any] | None = None,
) -> tuple[int, int]:
    """Resolve display coordinates separately from immutable catalog identity."""
    if isinstance(logical_index, bool) or not isinstance(logical_index, int) or not 0 <= logical_index < 128:
        raise ValueError("logical stage index must be in 0..127")
    if catalog_entries is not None and live_catalog is not None:
        raise ValueError("Use manifest entries or a live catalog, not both")
    if catalog_entries is not None:
        if logical_index >= len(catalog_entries):
            raise ValueError("logical stage index is absent from the catalog")
        row = catalog_entries[logical_index]
        if "page" in row or "slot" in row:
            page, slot = row.get("page"), row.get("slot")
        elif "folder_id" in row:
            raise ValueError("Folder entry is missing display coordinates")
        else:
            page, slot = divmod(logical_index, stage_folders.SLOTS_PER_PAGE)
    elif live_catalog is not None:
        if logical_index >= live_catalog.get("count", 0):
            raise ValueError("logical stage index is absent from the live catalog")
        if "pages" in live_catalog and "slots" in live_catalog:
            try:
                page, slot = live_catalog["pages"][logical_index], live_catalog["slots"][logical_index]
            except (IndexError, TypeError) as exc:
                raise ValueError("Live catalog display mapping is truncated") from exc
        elif live_catalog.get("folder_mapping"):
            raise ValueError("Live folder catalog is missing display coordinates")
        else:
            page, slot = divmod(logical_index, stage_folders.SLOTS_PER_PAGE)
    else:
        page, slot = divmod(logical_index, stage_folders.SLOTS_PER_PAGE)
    if (isinstance(page, bool) or not isinstance(page, int) or not 0 <= page < 135
            or isinstance(slot, bool) or not isinstance(slot, int) or not 0 <= slot < stage_folders.SLOTS_PER_PAGE):
        raise ValueError("Invalid catalog display page or slot")
    return page, slot


def catalog_grid_selection_entries(
    logical_index: int, *, catalog_entries: list[dict[str, Any]] | None = None,
    live_catalog: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Real stick/shoulder inputs from cold SSS page zero, without cursor writes."""
    page, slot = catalog_grid_position(logical_index, catalog_entries=catalog_entries,
                                       live_catalog=live_catalog)
    entries = []
    tick = 0
    # L/R crosses whole source folders, including an empty Custom folder.
    if catalog_entries is not None and "folder_index" in catalog_entries[logical_index]:
        folders = [row["folder_index"] for row in catalog_entries]
    elif live_catalog is not None and live_catalog.get("folder_mapping"):
        folders = live_catalog["folders"][:live_catalog["count"]]
    else:
        folders = None
    if folders is not None:
        folder = folders[logical_index]
        folder_hops = sorted(set(folders) | {1}).index(folder)
        folder_count = folders.count(folder)
    else:
        folder_hops = page
        folder_count = len(catalog_entries) if catalog_entries is not None else (
            live_catalog["count"] if live_catalog is not None else max(24, slot + 1))
    x, y = catalog_grid_world_center(slot, folder_count=folder_count)
    for _ in range(folder_hops):
        entries.extend([{"frame": tick, "buttons": ["R"]},
                        {"frame": tick + 8, "buttons": []}])
        tick += 30
    entries.extend([
        {"frame": tick, "sx": 0.0, "sy": 0.5},
        {"frame": tick + 60, "sx": 0.5, "sy": 0.5},
        {"frame": tick + 66, "sx": 0.5, "sy": 1.0},
        {"frame": tick + 126, "sx": 0.5, "sy": 0.5},
    ])
    tick += 132
    for axis, frames, value in (("sx", round((x + 27) / 1.5), 1.0),
                                ("sy", round((19 - y) / 1.5), 0.0)):
        if frames:
            entries.append({"frame": tick, "sx": .5, "sy": .5, axis: value})
            entries.append({"frame": tick + frames, "sx": .5, "sy": .5})
            tick += frames + 6
    return entries


def after_controller_navigation(
    navigation: dict[str, Any], *, settle_frames: int,
) -> dict[str, Any]:
    """Wait past the queued start and final input, not an intermediate hover."""
    # input.script.loaded acknowledges queuing before its future base_frame.
    # Include the navigation trigger's delay as well as its input duration.
    delay = int(navigation["at"].get("after_frames", 0))
    duration = max(entry["frame"] for entry in navigation["entries"])
    return {
        "kind": "input.script.loaded",
        "where": {"action_id": navigation["id"]},
        "after_frames": delay + duration + settle_frames,
    }


def populated_custom_sss_selection_actions(
    *,
    bundle: Path,
    stage_index: int,
    stage_id: str,
    visible_count: int,
    sss_slot_index: int | None = None,
    populate_sss: bool = True,
    menu_mode: str = "training",
    catalog_grid: bool = False,
    logical_index: int | None = None,
    catalog_entries: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    selection_slot = stage_index if sss_slot_index is None else sss_slot_index
    if catalog_grid:
        if menu_mode != "vs" or populate_sss:
            raise ValueError("catalog grid requires installed VS stage selection")
        logical_index = selection_slot if logical_index is None else logical_index
        _, selection_slot = catalog_grid_position(logical_index, catalog_entries=catalog_entries)
        if (isinstance(visible_count, bool) or not isinstance(visible_count, int)
                or not 1 <= visible_count <= stage_folders.LOGICAL_CAPACITY):
            raise ValueError("visible catalog folder count must be in 1..128")
        if selection_slot >= visible_count:
            raise ValueError("catalog selection slot is outside the visible folder")
    else:
        custom_sss_layout.validate_package_slot(selection_slot, visible_count)
    if menu_mode == "vs" and not populate_sss:
        # Exercise the shipped pack's ordinary controller path, including its
        # own bundle loader. Clamping both axes makes navigation independent of
        # a retained cursor position or the amount of time spent loading CSS.
        if catalog_grid:
            entries = catalog_grid_selection_entries(logical_index, catalog_entries=catalog_entries)
        else:
            x, y, _ = custom_sss_layout.selector_world_center(selection_slot)
            entries = [
                {"frame": 0, "sx": 0.0, "sy": 0.5},
                {"frame": 60, "sx": 0.5, "sy": 0.5},
                {"frame": 66, "sx": 0.5, "sy": 1.0},
                {"frame": 126, "sx": 0.5, "sy": 0.5},
            ]
            tick = 132
            for axis, frames, value in (("sx", round((x + 27) / 1.5), 1.0),
                                        ("sy", round((19 - y) / 1.5), 0.0)):
                if frames:
                    entries.append({"frame": tick, "sx": 0.5, "sy": 0.5, axis: value})
                    entries.append({"frame": tick + frames, "sx": 0.5, "sy": 0.5})
                    tick += frames + 6
        navigation = {
            "id": f"select_meta_stage_custom_sss_slot_{selection_slot}", "type": "script", "pad": 1,
            "at": {"kind": "stage_select.state", "where": {"menu_key": "vs_sss", "ready": True, "lockout": 0}, "after_frames": 120},
            "entries": entries,
        }
        return [
            *cold_boot_vs_css_actions(),
            navigation,
            {
                "id": f"confirm_meta_stage_custom_sss_slot_{selection_slot}", "type": "script", "pad": 1,
                "at": after_controller_navigation(navigation, settle_frames=90),
                "entries": [{"frame": 0, "buttons": ["A"]}, {"frame": 8, "buttons": []}],
            },
        ]
    css_menu_key = "vs_css" if menu_mode == "vs" else "training_css"
    sss_menu_key = "vs_sss" if menu_mode == "vs" else "training_sss"
    boot_actions = (
        cold_boot_vs_css_actions()
        if menu_mode == "vs"
        else cold_boot_training_css_actions()
    )
    bundle_action: dict[str, Any] = {
        "id": (
            f"load_meta_stage_bundle_and_populate_sss_{slug(stage_id)}"
            if populate_sss
            else f"load_meta_stage_bundle_for_installed_sss_{slug(stage_id)}"
        ),
        "type": "meta_stage_bundle",
        "bundle": str(bundle),
        "stage_index": stage_index,
        "populate_sss": populate_sss,
        "at": {
            "kind": "character_select.state",
            "where": {
                "menu_key": css_menu_key,
                "ready": True,
            },
            "after_frames": 1,
        },
    }
    if populate_sss:
        bundle_action["sss_start_slot"] = 0
    actions: list[dict[str, Any]] = [bundle_action, *boot_actions]

    if menu_mode == "vs":
        actions.extend(
            [
                {
                    "id": f"select_meta_stage_custom_sss_slot_{selection_slot}",
                    "type": "guest_write",
                    "at": {
                        "kind": "stage_select.state",
                        "where": {
                            "menu_key": sss_menu_key,
                            "ready": True,
                            "slot_index": 30,
                            "lockout": 0,
                        },
                    },
                    "writes": [
                        {
                            "symbol": "grCustomStageSssCursorSnapRequest",
                            "size": 1,
                            "value": selection_slot + 1,
                        }
                    ],
                },
                {
                    "id": f"confirm_meta_stage_custom_sss_slot_{selection_slot}",
                    "type": "script",
                    "pad": 1,
                    "at": {
                        "kind": "stage_select.state",
                        "where": {
                            "menu_key": sss_menu_key,
                            "ready": True,
                            "slot_index": selection_slot,
                            "slot_kind": "stage",
                            "selection_state": "stage_hover",
                            "custom_stage_hover_sss_slot": selection_slot,
                            "cursor_snap_applied": 1,
                        },
                        "after_frames": 90,
                    },
                    "entries": [
                        {"frame": 0, "buttons": ["A"]},
                        {"frame": 5, "buttons": []},
                    ],
                },
            ]
        )
    else:
        actions.append(
            {
                "id": f"force_start_meta_stage_custom_sss_slot_{selection_slot}",
                "type": "guest_write",
                "at": {
                    "kind": "stage_select.state",
                    "where": {
                        "menu_key": sss_menu_key,
                        "ready": True,
                        "slot_index": 0,
                        "lockout": 0,
                    },
                    "after_frames": 60,
                },
                "writes": [
                    {
                        "symbol": "grCustomStageHarnessForceSssSlot",
                        "size": 1,
                        "value": selection_slot,
                    }
                ],
            }
        )
    actions.append(lbcard_interlock_normalize_action(menu_key=sss_menu_key))
    return actions


def loaded_fixture_selection_actions(
    *, bundle: Path, stage_index: int, stage_id: str
) -> list[dict[str, Any]]:
    return [
        {
            "id": f"load_meta_stage_bundle_{slug(stage_id)}",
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
            "entries": [
                {"frame": 0, "buttons": ["START"]},
                {"frame": 4, "buttons": []},
            ],
        },
        lbcard_interlock_normalize_action(),
    ]


def lbcard_interlock_normalize_action(*, menu_key: str = "training_sss") -> dict[str, Any]:
    return {
        "id": "normalize_lbcard_interlock_before_match_transition",
        "type": "guest_write",
        "at": {
            "kind": "stage_select.state",
            "where": {
                "menu_key": menu_key,
                "confirm": 2,
                "start": 0,
            },
        },
        "writes": [
            {"symbol": "lb_80433318", "offset": 0, "size": 4, "value": 1},
            {"symbol": "lb_80433318", "offset": 4, "size": 4, "value": 0},
            {"symbol": "lb_80433318", "offset": 8, "size": 4, "value": 0},
        ],
    }


def probe_with_landing_x(
    probe: dict[str, Any],
    *,
    all_probes: list[dict[str, Any]],
    near_floor: bool = False,
    near_floor_drop: float = PLAYER_CONTACT_NEAR_FLOOR_DROP,
) -> dict[str, Any] | None:
    probe_line_ids = set(probe["line_ids"])
    for x in probe_candidate_xs(probe):
        surface_y = edge_y_at_x(probe, x)
        occluded = False
        for other in all_probes:
            if other is probe:
                continue
            if probe_line_ids.intersection(other["line_ids"]):
                continue
            if not probe_overlaps_x_window(
                other,
                x,
                clearance=PLAYER_CONTACT_HORIZONTAL_CLEARANCE,
            ):
                continue
            overhead_y = edge_y_at_x(other, x)
            if near_floor:
                left, right = sorted((float(other["x0"]), float(other["x1"])))
                window_ys = [edge_y_at_x(other, max(left, x - PLAYER_CONTACT_HORIZONTAL_CLEARANCE)),
                             edge_y_at_x(other, min(right, x + PLAYER_CONTACT_HORIZONTAL_CLEARANCE))]
                overhead_y = max(window_ys)
            if overhead_y <= surface_y + PLAYER_CONTACT_VERTICAL_EPSILON:
                continue
            if near_floor:
                lowest = other.get("swept_min_y")
                if lowest is None:
                    lowest = min(window_ys)
                required = (near_floor_drop + PLAYER_CONTACT_FIGHTER_HEIGHT
                            + PLAYER_CONTACT_OVERHEAD_MARGIN)
                if lowest - surface_y >= required:
                    continue
            occluded = True
            break
        if not occluded:
            selected = dict(probe)
            selected["x"] = x
            selected["surface_y"] = surface_y
            selected["teleport_y"] = surface_y + (near_floor_drop if near_floor else 85.0)
            selected["landing_mode"] = "near_floor" if near_floor else "open_drop"
            return selected
    return None


def shape_contact_entries(
    entries: list[dict[str, Any]], summary: dict[str, Any], layout: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Replace undeformed manifest edges with exact GSHP collision segments.

    The SHA-checked package predictor supplies both split coordinates and native
    arena IDs. Keep source IDs for surface properties and direct runtime IDs for
    contact assertions; applying the ordinary remap twice would target disabled
    original collision. Moving routes still operate on local geometry offsets.
    """
    shaped = (layout or {}).get("shape_segments_by_package_line", {})
    if not shaped:
        return entries
    components = {item["index"]: item for item in summary.get("components", [])}
    result: list[dict[str, Any]] = []
    seen: set[int] = set()
    for entry in entries:
        line_ids = entry.get("line_ids", [])
        shaped_ids = [line_id for line_id in line_ids if line_id in shaped]
        if not shaped_ids:
            result.append(entry)
            continue
        if len(shaped_ids) != len(line_ids):
            raise ValueError("surface manifest mixes shaped and unshaped component lines")
        component = components.get(entry.get("block_index"), {})
        transform = component.get("transform", {})
        moving = entry.get("edge_space") == "local"
        offset_x = float(transform.get("x", 0)) if moving else 0.0
        offset_y = float(transform.get("y", 0)) if moving else 0.0
        for package_line in shaped_ids:
            for segment in shaped[package_line]:
                runtime_id = segment["line_id"]
                if runtime_id in seen:
                    continue
                seen.add(runtime_id)
                # A deformed wall or underside is not a landing surface. Its
                # declared normal is transformed by the same Jacobian as C.
                if segment["kind"] != 1:
                    continue
                result.append({
                    **entry,
                    "surface_id": f"{entry.get('surface_id')}:shape:{runtime_id}",
                    "line_ids": [package_line],
                    "runtime_line_ids": [runtime_id],
                    "collision_directions": [1],
                    "collision_edge": {
                        "x0": segment["x0"] - offset_x,
                        "y0": segment["y0"] - offset_y,
                        "x1": segment["x1"] - offset_x,
                        "y1": segment["y1"] - offset_y,
                    },
                })
    return result


def player_contact_probe_for_stage(stage: dict[str, Any]) -> dict[str, Any]:
    summary = load_stage_summary(stage)
    surface_manifest = summary.get("surface_manifest")
    entries = surface_manifest.get("entries") if isinstance(surface_manifest, dict) else None
    if not isinstance(entries, list):
        raise ValueError(f"stage {stage.get('id')!r} summary has no surface manifest entries")

    hidden_components = {component.get("index") for component in summary.get("components", [])
                         if isinstance(component, dict) and (component.get("flags") or {}).get("editor_palette")}
    stage_wind = any(isinstance(component, dict)
        and component.get("prototype_id") == "dream_land_whispy"
        and component.get("index") not in hidden_components
        for component in summary.get("components", []))
    layout = verify_meta_stage_runtime.runtime_collision_layout(summary)
    entries = shape_contact_entries(entries, summary, layout)
    drop_through_by_line = line_drop_through_map(summary)
    techable_by_line = line_techable_map(summary)
    motions_by_index = motion_map(summary)
    scale = runtime_stage_scale(stage)
    probes = [
        {
            **probe,
            "x0": float(probe["x0"]) * scale,
            "x1": float(probe["x1"]) * scale,
            "y0": float(probe["y0"]) * scale,
            "y1": float(probe["y1"]) * scale,
            "length": float(probe["length"]) * abs(scale),
            "swept_min_y": (float(probe["swept_min_y"]) * scale
                            if probe["swept_min_y"] is not None else None),
            "runtime_scale": scale,
        }
        for entry in entries
        if isinstance(entry, dict) and entry.get("block_index") not in hidden_components
        for probe in [
            edge_probe_from_manifest_entry(
                entry,
                drop_through_by_line=drop_through_by_line,
                techable_by_line=techable_by_line,
                motions_by_index=motions_by_index,
            )
        ]
        if probe is not None
    ]
    candidate_probes = [probe for probe in probes if bool(probe.get("candidate"))]
    if not candidate_probes:
        raise ValueError(
            f"stage {stage.get('id')!r} has no static world-space gameplay surface "
            "suitable for a player-contact probe"
        )
    # A long fall beside the platforms can drift beyond an edge under Whispy.
    # Start above a broad interior floor with ordinary wind still running; the
    # same full-height/swept-overhead checks keep this a real landing test.
    landing_probes = [
        selected
        for probe in candidate_probes
        for selected in [probe_with_landing_x(probe, all_probes=probes,
            near_floor=stage_wind, near_floor_drop=8.0 if stage_wind else PLAYER_CONTACT_NEAR_FLOOR_DROP)]
        if selected is not None
    ]
    if not landing_probes:
        # A mover may cover the whole base horizontally while leaving a safe
        # corridor underneath. Drop just above that floor, but only if every
        # point of every overhead route clears the fighter throughout the test.
        landing_probes = [
            selected for probe in candidate_probes
            for selected in [probe_with_landing_x(probe, all_probes=probes, near_floor=True)]
            if selected is not None
        ]
    if not landing_probes:
        raise ValueError(
            f"stage {stage.get('id')!r} has no unoccluded static world-space "
            "surface point suitable for a player-contact probe"
        )
    selected = max(
        landing_probes,
        key=lambda probe: (
            float(probe["length"]) if stage_wind else 0.0,
            not bool(probe["techable"]),
            not bool(probe["drop_through"]),
            float(probe["length"]),
            float(probe["surface_y"]),
        ),
    )

    if layout is not None and "package_line_ids" not in selected:
        selected["package_line_ids"] = list(selected["line_ids"])
        selected["line_ids"] = [layout["package_to_runtime"][line_id] for line_id in selected["line_ids"]]
    return selected


def scenario_screenshot_paths(scenario: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for action in scenario.get("actions", []):
        if isinstance(action, dict) and action.get("type") == "screenshot":
            path = action.get("path")
            if isinstance(path, str):
                paths.append(path)
    return paths


def template_duplication_actions(*, source_slot: int, asset_slot: int, stage_index: int,
                                 stage_id: str, visible_count: int,
                                 screenshot_dir: Path, catalog_grid: bool = False,
                                 logical_index: int | None = None,
                                 skin_index: int = 0,
                                 catalog_entries: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Duplicate with native input; never write catalog, card or match state."""
    if catalog_grid and logical_index is not None:
        _, source_slot = catalog_grid_position(logical_index, catalog_entries=catalog_entries)
    actions = populated_custom_sss_selection_actions(
        bundle=Path("unused"), stage_index=stage_index, stage_id=stage_id,
        visible_count=visible_count, sss_slot_index=source_slot,
        populate_sss=False, menu_mode="vs", catalog_grid=catalog_grid,
        logical_index=logical_index, catalog_entries=catalog_entries)[:-1]
    prefix = f"{stage_index:02d}-{slug(stage_id)}"

    def after(shot: str, delay: int) -> dict[str, Any]:
        return {"kind": "screenshot.saved", "where": {"path": str(screenshot_dir / f"{prefix}-{shot}.png")},
                "after_frames": delay}

    def shot(name: str, trigger: dict[str, Any]) -> None:
        actions.append({"id": f"template_{name}_{stage_index}", "type": "screenshot", "at": trigger,
                        "path": str(screenshot_dir / f"{prefix}-{name}.png")})

    def press(name: str, button: str, trigger: dict[str, Any]) -> None:
        actions.append({"id": f"template_{name}_{stage_index}", "type": "script", "pad": 1,
                        "at": trigger, "entries": [
                            {"frame": 0, "buttons": [button], "sx": 0.5, "sy": 0.5},
                            {"frame": 8, "buttons": []}]})

    # Battlefield is already hovered on SSS entry. Waiting on that hover can
    # open options while the scheduled clamp/navigation script is still moving.
    navigation_frames = max(entry["frame"] for entry in actions[-1]["entries"])
    ready = {"kind": "input.script.loaded", "where": {
        "action_id": f"select_meta_stage_custom_sss_slot_{source_slot}"},
        "after_frames": max(420, navigation_frames + 120)}
    if skin_index:
        actions.append({"id": f"template_skin_{stage_index}", "type": "script", "pad": 1,
                        "at": ready, "entries": [entry for ordinal in range(skin_index) for entry in (
                            {"frame": ordinal * 24, "buttons": ["D_RIGHT"], "sx": .5, "sy": .5},
                            {"frame": ordinal * 24 + 8, "buttons": []})]})
        # Script-loaded acknowledges queuing, before its delayed inputs run.
        # Keep the navigation anchor and include the skin's scheduled delay.
        ready = {**ready, "after_frames": ready["after_frames"] + skin_index * 24 + 120}
    shot("original", ready)
    press("open", "Y", after("original", 120))
    shot("options", after("original", 360))
    press("duplicate", "A", after("options", 120))
    shot("duplicated", after("options", 1200))
    press("close", "B", after("duplicated", 120))
    shot("sss", after("duplicated", 360))
    # A fresh opening must select Edit for a copy. Merely drawing a custom
    # thumbnail after duplication does not demonstrate that it is editable.
    press("reopen", "Y", after("sss", 120))
    shot("copy-options", after("sss", 360))
    press("close-copy", "B", after("copy-options", 120))
    press("play-copy", "A", after("copy-options", 360))
    return actions


def scenario_for_stage(
    stage: dict[str, Any],
    *,
    bundle: Path,
    build_summary: Path,
    screenshot_dir: Path,
    timeout_seconds: int,
    require_player_contact: bool = False,
    visible_count: int | None = None,
    metadata_visible_count: int | None = None,
    sss_slot_index: int | None = None,
    populate_sss: bool = True,
    use_loaded_sss_fixture: bool = False,
    menu_mode: str = "training",
    template_route: dict[str, Any] | None = None,
    catalog_grid: bool = False,
    logical_index: int | None = None,
    catalog_entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if menu_mode not in {"training", "vs"}:
        raise ValueError(f"unsupported menu mode: {menu_mode}")
    if use_loaded_sss_fixture and menu_mode != "training":
        raise ValueError("loaded SSS fixture mode only supports the training menu path")
    sss_menu_key = "vs_sss" if menu_mode == "vs" else "training_sss"
    match_scene_key = "vs_match" if menu_mode == "vs" else "training_match"
    stage_id = str(stage["id"])
    stage_index = int(stage["index"])
    selection_slot = stage_index if sss_slot_index is None else sss_slot_index
    if catalog_grid and logical_index is not None:
        _, selection_slot = catalog_grid_position(logical_index, catalog_entries=catalog_entries)
    if template_route is not None and (menu_mode != "vs" or populate_sss or use_loaded_sss_fixture):
        raise ValueError("hidden templates require cold-boot VS installed-package selection")
    component_count = stage_count(stage, "components")
    visual_count = stage_count(stage, "visuals")
    vertex_count = stage_count(stage, "vertices")
    line_count = stage_count(stage, "lines")
    motion_count = stage_count(stage, "motions")
    binding_sample_count = max(1, component_count)
    screenshot_path = screenshot_dir / f"{stage_index:02d}-{slug(stage_id)}.png"

    layout = verify_meta_stage_runtime.runtime_collision_layout(
        load_stage_summary(stage) if stage.get("summary_file") else None
    )
    assertion: dict[str, Any] = {
        "id": f"meta_stage_runtime_{slug(stage_id)}",
        "type": "meta_stage_runtime",
        "build_summary": str(build_summary),
        "stage_id": stage_id,
        "stage_index": stage_index,
        "min_rows": 1,
        "require_active": True,
        "require_package_header_valid": True,
        "require_collision_installed": True,
        "expected_collision_vertex_count": layout["collision_vertex_count"] if layout else vertex_count,
        "expected_collision_line_count": layout["collision_line_count"] if layout else line_count,
        "expected_collision_joint_count": layout["collision_joint_count"] if layout else 1,
        "require_binding_sample": True,
        "require_metadata_application": True,
        "min_binding_sample_count": binding_sample_count,
        "min_visual_sample_count": visual_count,
    }
    if motion_count > 0 and binding_sample_count >= 2:
        assertion["require_motion_binding"] = True

    assertions = [assertion]
    if not use_loaded_sss_fixture and template_route is None:
        if visible_count is None:
            raise ValueError("visible_count is required for populated custom SSS selection")
        assertions.insert(
            0,
            {
                "id": f"meta_stage_sss_selection_{slug(stage_id)}",
                "type": "meta_stage_sss_selection",
                "menu_key": sss_menu_key,
                "selected_slot": selection_slot,
                "expected_meta_stage_index": stage_index,
                "visible_count": (
                    metadata_visible_count
                    if metadata_visible_count is not None
                    else visible_count
                ),
                "require_metadata": True,
                "require_selected_state": True,
            },
        )
    contact_probe: dict[str, Any] | None = None
    teleport_action_id = f"meta_stage_contact_teleport_{slug(stage_id)}"
    contact_teleport_frame = 700 if use_loaded_sss_fixture else 2200
    contact_observation_frames = 260
    if require_player_contact:
        contact_probe = player_contact_probe_for_stage(stage)
        assertions.append(
            {
                "id": f"meta_stage_player_contact_{slug(stage_id)}",
                "type": "player_state_window",
                "scene_key": match_scene_key,
                "port": 1,
                "min_rows": 2,
                "min_consecutive_rows": 2,
                "max_frame_gap": 30,
                # Only post-teleport rows can prove the authored surface. An
                # earlier window can falsely pass on the fighter's spawn floor.
                **({"start_after_match_frames": 601, "require_stage_identity_latched": True}
                   if template_route is not None else {"start_frame": contact_teleport_frame + 1}),
                "frame_window": contact_observation_frames - 1,
                "x": round(float(contact_probe["x"]), 4),
                "x_tolerance": round(
                    max(12.0, min(35.0, float(contact_probe["length"]) * 0.2)),
                    4,
                ),
                "ground_or_air_key": "ground",
                "floor_index_any": contact_probe["line_ids"],
                "max_abs_position": 2000.0,
            }
        )

    if template_route is not None:
        actions = template_duplication_actions(
            source_slot=template_route.get("duplication_parent_slot", template_route["duplication_source_slot"]), asset_slot=selection_slot,
            stage_index=stage_index, stage_id=stage_id, visible_count=visible_count,
            screenshot_dir=screenshot_dir, catalog_grid=catalog_grid,
            logical_index=logical_index, skin_index=template_route.get("duplication_skin_index", 0),
            catalog_entries=catalog_entries)
    elif use_loaded_sss_fixture:
        actions = loaded_fixture_selection_actions(
            bundle=bundle,
            stage_index=stage_index,
            stage_id=stage_id,
        )
    else:
        if visible_count is None:
            raise ValueError("visible_count is required for populated custom SSS selection")
        actions = populated_custom_sss_selection_actions(
            bundle=bundle,
            stage_index=stage_index,
            stage_id=stage_id,
            visible_count=visible_count,
            sss_slot_index=selection_slot,
            populate_sss=populate_sss,
            menu_mode=menu_mode, catalog_grid=catalog_grid,
            logical_index=logical_index, catalog_entries=catalog_entries,
        )
        screenshot_trigger = (
            after_controller_navigation(actions[-2], settle_frames=30)
            if menu_mode == "vs" and not populate_sss
            else {
                "kind": "stage_select.state",
                "where": {
                    "menu_key": sss_menu_key,
                    "ready": True,
                    "slot_index": selection_slot,
                    "slot_kind": "stage",
                    "selection_state": "stage_hover",
                    "custom_stage_hover_sss_slot": selection_slot,
                    **({"cursor_snap_applied": 1} if populate_sss else {}),
                },
                "after_frames": 30,
                "occurrence": 1,
            }
        )
        actions.append(
            {
                "id": f"meta_stage_sss_screenshot_{slug(stage_id)}",
                "type": "screenshot",
                "at": screenshot_trigger,
                "path": str(
                    screenshot_dir / f"{stage_index:02d}-{slug(stage_id)}-sss.png"
                ),
            }
        )
    if contact_probe is not None:
        actions.append(
            {
                "id": teleport_action_id,
                "type": "fighter_teleport",
                "at": ({"kind": "match.state", "where": {
                    "scene_key": match_scene_key, "stage_identity_latched": True}, "after_frames": 600}
                    if template_route is not None else {"frame": contact_teleport_frame}),
                "port": 1,
                "x": round(float(contact_probe["x"]), 4),
                "y": round(float(contact_probe["teleport_y"]), 4),
                "clear_velocity": True,
                "set_air": True,
            }
        )
        actions.append(
            {
                "id": f"meta_stage_contact_screenshot_{slug(stage_id)}",
                "type": "screenshot",
                "at": {
                    "kind": "fighter.teleported",
                    "where": {"action_id": teleport_action_id},
                    "after_frames": 150,
                },
                "path": str(screenshot_dir / f"{stage_index:02d}-{slug(stage_id)}-contact.png"),
            }
        )
    actions.extend(
        [
            {
                "id": f"meta_stage_runtime_screenshot_{slug(stage_id)}",
                "type": "screenshot",
                "at": {
                    "kind": "meta_stage.runtime",
                    "where": {
                        "active": True,
                        "selected_stage_index": stage_index,
                        "package_header_valid": True,
                    },
                    "after_frames": 240,
                },
                "path": str(screenshot_path),
            },
            {
                "id": f"meta_stage_runtime_stop_{slug(stage_id)}",
                "type": "stop",
                "at": {
                    "kind": (
                        "fighter.teleported"
                        if contact_probe is not None
                        else "meta_stage.runtime"
                    ),
                    "where": (
                        {"action_id": teleport_action_id}
                        if contact_probe is not None
                        else {
                            "active": True,
                            "selected_stage_index": stage_index,
                            "package_header_valid": True,
                        }
                    ),
                    "after_frames": (
                        contact_observation_frames if contact_probe is not None else 300
                    ),
                },
            },
            {
                "id": f"meta_stage_runtime_timeout_stop_{slug(stage_id)}",
                "type": "stop",
                "at": {
                    "frame": (
                        (1100 if contact_probe is not None else 900)
                        if use_loaded_sss_fixture
                        else (9000 if template_route is not None else (5000 if contact_probe is not None else 4200))
                    )
                },
            },
        ]
    )

    return {
        "timeout_seconds": timeout_seconds,
        "description": (
            "Generated by tools/run_meta_stage_runtime_catalog.py. "
            f"Stages GRCB index {stage_index} ({stage_id}), enters {menu_mode.upper()} via "
            + (
                "the stable SSS fixture, "
                if use_loaded_sss_fixture
                else (
                    "a cold-boot populated custom SSS slot, "
                    if populate_sss
                    else ("a real Y / Duplicate action on the retail original, " if template_route is not None
                          else "the installed package's real custom SSS slot, ")
                )
            )
            + "and verifies active meta-stage runtime telemetry."
            + (
                " Also teleports P1 above a compiled world-space surface and "
                "requires grounded player-state contact."
                if contact_probe is not None
                else ""
            )
        ),
        "assertions": assertions,
        "actions": actions,
    }


def run_stage_scenario(
    *,
    scenario_path: Path,
    iso: Path,
    offsets: Path,
    dolphin: Path,
    load_state: Path | None,
    timeout_seconds: int,
) -> dict[str, Any]:
    command = [
        str(ROOT / "tools/dolphin_agent.py"),
        "run-scenario",
        "--scenario",
        str(scenario_path),
        "--iso",
        str(iso),
        "--offsets",
        str(offsets),
        "--dolphin",
        str(dolphin),
        "--platform",
        "headless",
        "--timeout",
        str(timeout_seconds),
    ]
    if load_state is not None:
        command.extend(["--load-state", str(load_state)])
    completed = run_checked(command)
    payload = json.loads(completed.stdout)
    if not isinstance(payload, dict):
        raise ValueError(f"run-scenario for {scenario_path} did not return a JSON object")
    return payload


def run_catalog(args: argparse.Namespace) -> dict[str, Any]:
    output_dir = args.output_dir.expanduser().resolve()
    summary_path = args.build_summary.expanduser().resolve()
    scenario_dir = args.scenario_dir.expanduser().resolve()
    screenshot_dir = args.screenshot_dir.expanduser().resolve()
    report_path = args.report.expanduser().resolve()
    for path in (output_dir, scenario_dir, screenshot_dir, report_path.parent):
        path.mkdir(parents=True, exist_ok=True)

    build_summary = (
        load_json(summary_path)
        if args.skip_build and summary_path.is_file()
        else build_meta_stage_manifest(
            manifest=args.manifest.expanduser().resolve(),
            output_dir=output_dir,
            summary=summary_path,
        )
    )
    bundle = args.bundle.expanduser().resolve()
    selected = selected_stages(
        build_summary,
        set(args.stage) if args.stage else None,
    )
    package_manifest_path = (
        args.package_manifest.expanduser().resolve()
        if args.package_manifest is not None
        else None
    )
    installed_slots: dict[int, int] | None = None
    template_routes: dict[int, dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []
    if package_manifest_path is not None:
        package_manifest = load_json(package_manifest_path)
        installed_slots, visible_count = installed_sss_slot_map(
            package_manifest,
            build_summary,
        )
        template_routes = installed_template_routes(package_manifest)
        selected, skipped = skip_legacy_templates(selected, template_routes, explicit=bool(args.stage))
        missing_indexes = sorted(
            int(stage["index"])
            for stage in selected
            if int(stage["index"]) not in installed_slots
        )
        if missing_indexes:
            raise ValueError(
                "package manifest has no installed SSS slot for selected meta-stage "
                f"indexes: {missing_indexes}"
            )
    else:
        all_stages = build_summary.get("stages")
        stage_count = len(all_stages) if isinstance(all_stages, list) else len(selected)
        visible_count = min(stage_count, custom_sss_layout.CUSTOM_PACKAGE_SLOT_COUNT)
    use_loaded_sss_fixture = bool(args.use_loaded_sss_fixture)
    menu_mode = str(args.menu_mode)
    if use_loaded_sss_fixture and menu_mode != "training":
        raise ValueError("--use-loaded-sss-fixture only supports --menu-mode training")

    offset_symbols = load_json(args.offsets.expanduser().resolve()).get("symbols", {})
    catalog_grid = installed_slots is not None and "grCustomStageSssLogicalSlotsPerPage" in offset_symbols
    logical_entries = []
    if catalog_grid:
        seed_path = getattr(args, "editor_card_seed", None)
        if seed_path is not None:
            from tools.ingame_edit_card import inspect_path
            seed_card = inspect_path(seed_path.expanduser().resolve())
        else:
            seed_card = None
        logical_entries = catalog_logical_entries(package_manifest, seed_card)
        visible_count = min(stage_folders.SLOTS_PER_PAGE, len(logical_entries))

    stage_results: list[dict[str, Any]] = []
    for stage in selected:
        stage_id = str(stage["id"])
        stage_index = int(stage["index"])
        sss_slot_index = (
            installed_slots[stage_index] if installed_slots is not None else stage_index
        )
        logical_index = None
        if catalog_grid:
            route = template_routes.get(stage_index, {})
            source_asset = route.get("duplication_parent_slot", route.get("duplication_source_slot", sss_slot_index))
            # Select the installed source itself, not an existing derivative.
            candidates = [i for i, row in enumerate(logical_entries) if row["asset"] == source_asset]
            if len(candidates) != 1:
                raise ValueError(f"Catalog probe needs one visible source for asset {source_asset}, got {candidates}")
            logical_index = candidates[0]
            target_page, _ = catalog_grid_position(logical_index, catalog_entries=logical_entries)
            visible_count = sum(catalog_grid_position(i, catalog_entries=logical_entries)[0] == target_page
                                for i in range(len(logical_entries)))
        scenario = scenario_for_stage(
            stage,
            bundle=bundle,
            build_summary=summary_path,
            screenshot_dir=screenshot_dir,
            timeout_seconds=args.timeout_seconds,
            require_player_contact=args.require_player_contact,
            visible_count=visible_count,
            # Metadata enumerates the logical stage tiles on the current page;
            # Random is a separate menu action and is not in that collection.
            metadata_visible_count=visible_count,
            sss_slot_index=sss_slot_index,
            populate_sss=installed_slots is None,
            use_loaded_sss_fixture=use_loaded_sss_fixture,
            menu_mode=menu_mode,
            template_route=template_routes.get(stage_index),
            catalog_grid=catalog_grid, logical_index=logical_index,
            catalog_entries=logical_entries if catalog_grid else None,
        )
        scenario_path = scenario_dir / f"{stage_index:02d}-{slug(stage_id)}.json"
        scenario_path.write_text(json.dumps(scenario, indent=2, sort_keys=True) + "\n")
        result = run_stage_scenario(
            scenario_path=scenario_path,
            iso=args.iso.expanduser().resolve(),
            offsets=args.offsets.expanduser().resolve(),
            dolphin=args.dolphin.expanduser().resolve(),
            load_state=(
                args.load_state.expanduser().resolve()
                if use_loaded_sss_fixture
                else None
            ),
            timeout_seconds=args.timeout_seconds,
        )
        ok = result.get("status") == "ok" and all(
            assertion.get("ok") is True
            for assertion in result.get("assertions", [])
            if isinstance(assertion, dict)
        )
        selection_proof = None
        expected_copy_index = (catalog_neutral_copy_insertion(package_manifest, logical_entries,
            template_routes[stage_index]["source_logical_id"])
            if catalog_grid and stage_index in template_routes else None)
        if stage_index in template_routes:
            try:
                from tools.verify_neutral_stage_runtime import duplication_original_from_manifest, verify_result
            except ModuleNotFoundError:
                from verify_neutral_stage_runtime import duplication_original_from_manifest, verify_result
            route = template_routes[stage_index]
            selection_proof = verify_result(
                result, scenario, duplication_original_from_manifest(package_manifest, route),
                template=route, expected_copy_index=expected_copy_index)
            ok = ok and selection_proof["passed"]
        stage_results.append(
            {
                "stage_id": stage_id,
                "stage_index": stage_index,
                "sss_slot_index": sss_slot_index,
                "duplication_source_slot": template_routes.get(stage_index, {}).get("duplication_source_slot"),
                "selection_proof": selection_proof,
                "expected_copy_index": expected_copy_index,
                "ok": ok,
                "status": result.get("status"),
                "scenario": str(scenario_path),
                "result_path": result.get("result_path"),
                "events_archive_path": result.get("events_archive_path"),
                "screenshots": scenario_screenshot_paths(scenario),
                "dolphin_process": {
                    "returncode": result.get("dolphin_process", {}).get("returncode"),
                    "force_killed": result.get("dolphin_process", {}).get("force_killed"),
                    "termination_grace_timed_out": result.get("dolphin_process", {}).get(
                        "termination_grace_timed_out"
                    ),
                },
            }
        )

    report = {
        "schema": "melee.meta_stage_runtime_catalog_report/v1",
        "ok": all(stage["ok"] for stage in stage_results),
        "stage_count": len(stage_results),
        "skipped_legacy_templates": [{"stage_id": s["id"], "stage_index": s["index"],
                                      "reason": "Existing-copy compatibility asset; no public Duplicate action"}
                                     for s in skipped],
        "build_summary": str(summary_path),
        "package_manifest": (
            str(package_manifest_path) if package_manifest_path is not None else None
        ),
        "bundle": str(bundle),
        "iso": str(args.iso.expanduser().resolve()),
        "offsets": str(args.offsets.expanduser().resolve()),
        "load_state": (
            str(args.load_state.expanduser().resolve())
            if use_loaded_sss_fixture
            else None
        ),
        "selection_mode": (
            "loaded_sss_fixture"
            if use_loaded_sss_fixture
            else (
                "installed_package_sss"
                if installed_slots is not None
                else "populated_custom_sss"
            )
        ),
        "menu_mode": menu_mode,
        "require_player_contact": bool(args.require_player_contact),
        "stages": stage_results,
    }
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--build-summary", type=Path, default=DEFAULT_BUILD_SUMMARY)
    parser.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    parser.add_argument(
        "--package-manifest",
        type=Path,
        help=(
            "Select each meta stage from the real SSS slot recorded by a web/UI "
            "ISO package manifest. This preserves the installed names, icons, "
            "thumbnails, routes, and original-stage slots instead of repopulating "
            "a synthetic test catalog."
        ),
    )
    parser.add_argument("--editor-card-seed", type=Path,
                        help="Validated card used by the isolated runtime; resolves its saved stage order for controller navigation.")
    parser.add_argument("--scenario-dir", type=Path, default=DEFAULT_SCENARIO_DIR)
    parser.add_argument("--screenshot-dir", type=Path, default=DEFAULT_SCREENSHOT_DIR)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--iso", type=Path, default=DEFAULT_ISO)
    parser.add_argument("--offsets", type=Path, default=DEFAULT_OFFSETS)
    parser.add_argument("--dolphin", type=Path, default=DEFAULT_DOLPHIN)
    parser.add_argument("--load-state", type=Path, default=DEFAULT_LOAD_STATE)
    parser.add_argument("--timeout-seconds", type=int, default=45)
    parser.add_argument(
        "--use-loaded-sss-fixture",
        action="store_true",
        help=(
            "Use the legacy no-hover Training SSS savestate shortcut. By default "
            "the catalog cold-boots, populates the custom SSS before it is "
            "constructed, selects the target custom slot, and starts from there."
        ),
    )
    parser.add_argument(
        "--menu-mode",
        choices=("training", "vs"),
        default="training",
        help=(
            "Menu path used by populated custom SSS scenarios. Use 'vs' for "
            "editor-built ISOs with Boot to VS CSS enabled."
        ),
    )
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="Use the existing build summary and bundle instead of rebuilding the manifest.",
    )
    parser.add_argument(
        "--stage",
        action="append",
        default=[],
        help="Only run stages matching this stage id or index. May be repeated.",
    )
    parser.add_argument(
        "--require-player-contact",
        action="store_true",
        help=(
            "For each generated scenario, teleport P1 above a compiled static "
            "world-space surface and require grounded player.state contact on "
            "that surface's collision line IDs."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = run_catalog(args)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
