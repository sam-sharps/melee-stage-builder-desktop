#!/usr/bin/env -S uv run python
"""Generate and run visual landing probes for custom stage surfaces.

The probe enters Training on a custom stage ISO, teleports P1 above each
authored visible surface, captures screenshots, and writes a telemetry report
plus a contact sheet.  It is meant to catch "the fighter is standing on an
invisible or hidden platform" regressions before relying on manual play.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

try:
    from tools import custom_sss_layout
    from tools import verify_stage_landing_visuals
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import custom_sss_layout
    import verify_stage_landing_visuals


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = ROOT / "stage-editor"
DEFAULT_TEMPLATE = (
    ROOT / "tools/scenarios/stage_builder_tournament_fountain_natural_slot_video_probe.json"
)
DEFAULT_ISO = ROOT / ".runtime/artifacts/stage_builder_package_6_stage_select.iso"
DEFAULT_CUSTOM_SSS_LOAD_STATE = ROOT / ".runtime/artifacts/custom_sss_stage_select_stable.sav"
DEFAULT_DROP_HEIGHT = 18.0
MOVING_PLATFORM_DROP_HEIGHT = 1.0
MOVING_PLATFORM_SETTLE_FRAMES = 36
RUNTIME_LOCK = ROOT / ".runtime/run.lock"
LOAD_STATE_PREFLIGHT_TIMEOUT = 30
MAX_PLAYER_STATE_FRAME_DELTA = verify_stage_landing_visuals.MAX_PLAYER_STATE_FRAME_DELTA
MAX_MATCH_STATE_FRAME_DELTA = verify_stage_landing_visuals.MAX_MATCH_STATE_FRAME_DELTA
VISUAL_SAMPLE_SIZE = verify_stage_landing_visuals.VISUAL_SAMPLE_SIZE
VISUAL_MIN_WIDTH = verify_stage_landing_visuals.VISUAL_MIN_WIDTH
VISUAL_MIN_HEIGHT = verify_stage_landing_visuals.VISUAL_MIN_HEIGHT
VISUAL_MIN_UNIQUE_COLORS = verify_stage_landing_visuals.VISUAL_MIN_UNIQUE_COLORS
VISUAL_MIN_LUMA_STDDEV = verify_stage_landing_visuals.VISUAL_MIN_LUMA_STDDEV
VISUAL_MIN_EDGE_DENSITY = verify_stage_landing_visuals.VISUAL_MIN_EDGE_DENSITY
VISUAL_MIN_CONTENT_RATIO = verify_stage_landing_visuals.VISUAL_MIN_CONTENT_RATIO
VISUAL_MIN_TRAINING_HUD_ORANGE_RATIO = (
    verify_stage_landing_visuals.VISUAL_MIN_TRAINING_HUD_ORANGE_RATIO
)
CUSTOM_PACKAGE_SLOT_COUNT = custom_sss_layout.CUSTOM_PACKAGE_SLOT_COUNT
CUSTOM_SSS_TILE_POSITIONS = custom_sss_layout.CUSTOM_SSS_TILE_POSITIONS[
    :CUSTOM_PACKAGE_SLOT_COUNT
]
ProbeTarget = verify_stage_landing_visuals.LandingVisualTarget


def load_stage_module(name: str):
    module_path = STAGE_EDITOR / f"{name}.py"
    if str(STAGE_EDITOR) not in sys.path:
        sys.path.insert(0, str(STAGE_EDITOR))
    spec = importlib.util.spec_from_file_location(name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not import {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def slug(value: str) -> str:
    clean = "".join(ch if ch.isalnum() else "_" for ch in value.lower())
    return "_".join(part for part in clean.split("_") if part)


def block_has_custom_visual(block: dict[str, Any]) -> bool:
    return not block.get("collisionOnly", False) and block.get("visual", True) is not False


def default_settle_frames_for_block(block: dict[str, Any], block_motion: dict[str, Any] | None) -> int | None:
    if block_motion is not None:
        # Moving platforms can carry or drop the fighter before a long static
        # settle window completes. Capture shortly after the near-surface drop.
        return MOVING_PLATFORM_SETTLE_FRAMES
    if block.get("dropThrough", False) and float(block.get("width", 0.0)) <= 36.0:
        # Narrow drop-through platforms are easy to walk or get pushed off of
        # after landing, especially on Dream Land. Capture after landing, not
        # after a long idle drift window.
        return 44
    return None


def motion_vertical_span(block_motion: dict[str, Any] | None) -> float:
    if block_motion is None:
        return 0.0
    if block_motion.get("type") == "path":
        points = block_motion.get("path_points")
        if isinstance(points, list):
            y_values = [
                float(point["y"])
                for point in points
                if isinstance(point, dict) and "y" in point
            ]
            if y_values:
                return max(y_values) - min(y_values)
    return abs(
        float(block_motion.get("end_y", 0.0) or 0.0)
        - float(block_motion.get("start_y", 0.0) or 0.0)
    )


def surface_point_for_block(stage_patcher: Any, block: dict[str, Any]) -> tuple[float, float]:
    x = float(block["x"])
    y = float(block["y"])
    w = float(block["width"])
    h = float(block["height"])
    rotation = float(block.get("rotation", 0) or 0)
    btype = block.get("type", "solid")

    is_rot_surface = btype in stage_patcher.SURFACE_ONLY_TYPES
    is_angled_surface = btype == "angled_platform" or is_rot_surface or abs(rotation) > 0.01
    if is_angled_surface:
        return x, y if is_rot_surface else y + h / 2.0

    return x, y + h / 2.0


def floor_y_at_x(vertices: list[tuple[float, float]], line: dict[str, Any], x: float) -> float:
    x0, y0 = vertices[line["v0"]]
    x1, y1 = vertices[line["v1"]]
    if abs(x1 - x0) < 0.001:
        return (y0 + y1) / 2.0
    t = (x - x0) / (x1 - x0)
    return y0 + t * (y1 - y0)


def expected_floor_for_point(collision: dict[str, Any], x: float, y: float) -> int:
    return expected_floor_for_point_in_lines(collision, x, y, None)


def expected_floor_for_point_in_lines(
    collision: dict[str, Any],
    x: float,
    y: float,
    candidate_lines: tuple[int, ...] | list[int] | None,
) -> int:
    best: tuple[float, int] | None = None
    vertices = collision["vertices"]
    floor_start = int(collision["floor_start"])
    floor_end = floor_start + int(collision["floor_count"])
    if candidate_lines:
        line_indices = [
            int(index)
            for index in candidate_lines
            if floor_start <= int(index) < floor_end
        ]
    else:
        line_indices = list(range(floor_start, floor_end))
    for index in line_indices:
        line = collision["lines"][index]
        x0, _ = vertices[line["v0"]]
        x1, _ = vertices[line["v1"]]
        if x < min(x0, x1) - 0.25 or x > max(x0, x1) + 0.25:
            continue
        distance = abs(floor_y_at_x(vertices, line, x) - y)
        if best is None or distance < best[0]:
            best = (distance, index)
    if best is None:
        raise ValueError(f"No floor line found under probe point ({x:.2f}, {y:.2f})")
    return best[1]


def expected_custom_traction_for_material(stage_patcher: Any, material: int) -> float | None:
    base = int(stage_patcher.CUSTOM_TRACTION_MATERIAL_BASE)
    levels = tuple(float(value) for value in stage_patcher.CUSTOM_TRACTION_LEVELS)
    index = material - base
    if 0 <= index < len(levels):
        return levels[index]
    return None


def floor_line_has_x(vertices: list[tuple[float, float]], line: dict[str, Any], x: float) -> bool:
    x0, _ = vertices[line["v0"]]
    x1, _ = vertices[line["v1"]]
    return min(x0, x1) - 0.25 <= x <= max(x0, x1) + 0.25


def floor_above_target(
    collision: dict[str, Any],
    *,
    target_floor: int,
    x: float,
    surface_y: float,
    drop_height: float,
) -> bool:
    vertices = collision["vertices"]
    start = collision["floor_start"]
    end = start + collision["floor_count"]
    for index in range(start, end):
        if index == target_floor:
            continue
        line = collision["lines"][index]
        if not floor_line_has_x(vertices, line, x):
            continue
        other_y = floor_y_at_x(vertices, line, x)
        if surface_y + 1.0 < other_y <= surface_y + drop_height + 3.0:
            return True
    return False


def clear_surface_point_for_floor(
    collision: dict[str, Any], *, floor_index: int, preferred_x: float
) -> tuple[float, float]:
    vertices = collision["vertices"]
    line = collision["lines"][floor_index]
    x0, _ = vertices[line["v0"]]
    x1, _ = vertices[line["v1"]]
    lo = min(x0, x1)
    hi = max(x0, x1)
    if hi - lo < 0.001:
        return preferred_x, floor_y_at_x(vertices, line, preferred_x)

    candidates = [max(lo + 0.5, min(hi - 0.5, preferred_x))]
    for fraction in (0.18, 0.32, 0.5, 0.68, 0.82):
        candidates.append(lo + (hi - lo) * fraction)

    best: tuple[float, float, float] | None = None
    for x in candidates:
        y = floor_y_at_x(vertices, line, x)
        if floor_above_target(
            collision,
            target_floor=floor_index,
            x=x,
            surface_y=y,
            drop_height=DEFAULT_DROP_HEIGHT,
        ):
            continue
        distance = abs(x - preferred_x)
        if best is None or distance < best[0]:
            best = (distance, x, y)

    if best is None:
        return preferred_x, floor_y_at_x(vertices, line, preferred_x)
    return best[1], best[2]


def surface_manifest_entry_by_block(
    manifest: dict[str, Any],
) -> dict[int, dict[str, Any]]:
    entries: dict[int, dict[str, Any]] = {}
    for entry in manifest.get("entries", []):
        if not isinstance(entry, dict):
            continue
        block_index = entry.get("block_index")
        if isinstance(block_index, int):
            existing = entries.get(block_index)
            if existing is None:
                entries[block_index] = {
                    **entry,
                    "line_ids": list(manifest_line_ids(entry)),
                }
                continue

            line_ids = list(manifest_line_ids(existing))
            for line_id in manifest_line_ids(entry):
                if line_id not in line_ids:
                    line_ids.append(line_id)
            existing["line_ids"] = line_ids
    return entries


def manifest_line_ids(entry: dict[str, Any] | None) -> tuple[int, ...]:
    if entry is None:
        return ()
    raw_line_ids = entry.get("line_ids")
    if not isinstance(raw_line_ids, list):
        return ()
    line_ids = []
    for line_id in raw_line_ids:
        if isinstance(line_id, int):
            line_ids.append(line_id)
    return tuple(line_ids)


def build_targets(stage_json: Path, output_dir: Path) -> list[ProbeTarget]:
    stage_builder = load_stage_module("stage_builder")
    stage_patcher = load_stage_module("stage_patcher")
    stage = stage_builder.normalize_stage_def(json.loads(stage_json.read_text()))
    collision = stage_patcher.generate_collision(stage)
    surface_manifest = stage_patcher.generate_surface_manifest(stage, collision)
    if not surface_manifest.get("ok"):
        failures = surface_manifest.get("failures") or ["unknown manifest failure"]
        raise ValueError(
            f"Surface manifest failed for {stage_json}: "
            + "; ".join(str(failure) for failure in failures)
        )
    manifest_entries = surface_manifest_entry_by_block(surface_manifest)
    targets: list[ProbeTarget] = []

    if stage_patcher.normalize_stage_id(stage.get("baseStage")) == "fountain_of_dreams":
        base_points = [
            ("00_base_center_gap", 0.0, 0.004, True),
            ("01_base_left_inside", -60.0, 0.004, True),
            ("02_base_right_inside", 60.0, 0.004, True),
        ]
        for name, x, y, expect_grounded in base_points:
            targets.append(
                ProbeTarget(
                    name=name,
                    x=x,
                    surface_y=y,
                    expected_floor=None,
                    expected_material=None,
                    expected_custom_traction=None,
                    block_type=(
                        "native_fountain_base"
                        if expect_grounded
                        else "native_fountain_void"
                    ),
                    screenshot_path=output_dir / f"{name}.png",
                    expect_grounded=expect_grounded,
                    settle_frames=88 if expect_grounded else 24,
                )
            )

    surface_index = len(targets)
    motion_index = 0
    for block_index, block in enumerate(stage.get("blocks", [])):
        block_motion = stage_patcher.normalize_block_motion(block)
        target_motion_index = motion_index if block_motion is not None else None
        if block_motion is not None:
            motion_index += 1
        if block.get("type") == "fountain_base":
            continue
        if not block_has_custom_visual(block):
            continue
        manifest_entry = manifest_entries.get(block_index)
        line_ids = manifest_line_ids(manifest_entry)
        surface_id = (
            str(manifest_entry["surface_id"])
            if manifest_entry is not None and "surface_id" in manifest_entry
            else None
        )
        x, y = surface_point_for_block(stage_patcher, block)
        if target_motion_index is not None and line_ids:
            expected_floor = line_ids[0]
        else:
            expected_floor = expected_floor_for_point_in_lines(collision, x, y, line_ids)
            x, y = clear_surface_point_for_floor(
                collision, floor_index=expected_floor, preferred_x=x
            )
        probe = block.get("probe") if isinstance(block.get("probe"), dict) else {}
        if "x" in probe:
            x = float(probe["x"])
        if "surfaceY" in probe:
            y = float(probe["surfaceY"])
        if "x" in probe or "surfaceY" in probe:
            expected_floor = (
                line_ids[0]
                if target_motion_index is not None and line_ids
                else expected_floor_for_point_in_lines(collision, x, y, line_ids)
            )
        expected_material = (
            int(manifest_entry["material"])
            if manifest_entry is not None and isinstance(manifest_entry.get("material"), int)
            else int(stage_patcher.material_byte_for_block(block))
        )
        expected_custom_traction = expected_custom_traction_for_material(
            stage_patcher, expected_material
        )
        x_tolerance = (
            float(probe["xTolerance"])
            if "xTolerance" in probe
            else max(18.0, float(block.get("width", 0.0)) / 2.0 + 6.0)
            if target_motion_index is not None
            else 18.0
        )
        name = f"{surface_index:02d}_{slug(block.get('type', 'surface'))}"
        explicit_settle_frames = int(probe["settleFrames"]) if "settleFrames" in probe else None
        targets.append(
            ProbeTarget(
                name=name,
                x=x,
                surface_y=y,
                expected_floor=expected_floor,
                expected_material=expected_material,
                expected_custom_traction=expected_custom_traction,
                block_type=block.get("type", "surface"),
                screenshot_path=output_dir / f"{name}.png",
                manifest_line_ids=line_ids,
                surface_id=surface_id,
                settle_frames=(
                    explicit_settle_frames
                    if explicit_settle_frames is not None
                    else default_settle_frames_for_block(block, block_motion)
                ),
                x_tolerance=x_tolerance,
                teleport_y=(
                    float(probe["teleportY"]) if "teleportY" in probe else None
                ),
                motion_index=target_motion_index,
                motion_y_span=motion_vertical_span(block_motion),
            )
        )
        surface_index += 1

    if stage_patcher.normalize_stage_id(stage.get("baseStage")) == "fountain_of_dreams":
        for name, x, y in [
            (f"{surface_index:02d}_base_left_outside_air", -82.0, 0.832),
            (f"{surface_index + 1:02d}_base_right_outside_air", 82.0, 0.832),
        ]:
            targets.append(
                ProbeTarget(
                    name=name,
                    x=x,
                    surface_y=y,
                    expected_floor=None,
                    expected_material=None,
                    expected_custom_traction=None,
                    block_type="native_fountain_void",
                    screenshot_path=output_dir / f"{name}.png",
                    expect_grounded=False,
                    settle_frames=8,
                    x_tolerance=28.0,
                )
            )
        surface_index += 2

    if not targets:
        raise ValueError(f"No visual probe targets found in {stage_json}")
    return order_probe_targets(targets)


def order_probe_targets(targets: list[ProbeTarget]) -> list[ProbeTarget]:
    """Prefer authored floating surfaces before FD-style base floors.

    Repeatedly teleporting the probe fighter from a Final Destination base
    floor to a drop-through custom platform can leave the fighter in a stale
    airborne state in the harness. Probing the custom surfaces first still
    verifies every authored surface while avoiding that harness artifact.
    """
    return sorted(
        targets,
        key=lambda target: (
            1 if target.block_type == "final_destination_base" else 0,
            target.name,
        ),
    )


def load_navigation_actions(template_path: Path) -> list[dict[str, Any]]:
    template = json.loads(template_path.read_text())
    actions: list[dict[str, Any]] = []
    for action in template["actions"]:
        actions.append(action)
        if action["id"] == "stage_builder_tournament_natural_fountain_submit":
            return actions
    raise ValueError(f"Template {template_path} does not contain fountain submit action")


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
            raise ValueError(f"Unsupported selector direction {direction!r}")
        sx, sy = stick_values[direction]
        entries.append({"frame": frame, "sx": sx, "sy": sy})
        entries.append({"frame": frame + hold_frames, "sx": 0.5, "sy": 0.5})
        frame += hold_frames + release_gap_frames
    return entries


def directions_between_package_slots(
    start_slot: int,
    slot_index: int,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> list[str]:
    path = slot_path_between_package_slots(
        start_slot,
        slot_index,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )
    directions: list[str] = []
    for current_slot, next_slot in zip(path, path[1:]):
        for direction in ("down", "right", "left", "up"):
            if (
                custom_sss_neighbor(
                    current_slot,
                    direction,
                    visible_slots=visible_slots,
                    visible_count=visible_count,
                )
                == next_slot
            ):
                directions.append(direction)
                break
        else:  # pragma: no cover - guarded by slot_path_from_package_slot_zero
            raise RuntimeError(f"No direction from slot {current_slot} to {next_slot}")
    return directions


def directions_from_package_slot_zero(
    slot_index: int,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> list[str]:
    return directions_between_package_slots(
        0,
        slot_index,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )


def validate_package_slot(
    slot_index: int,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
) -> None:
    custom_sss_layout.validate_package_slot(
        slot_index,
        visible_count,
        visible_slots=visible_slots,
    )


def custom_sss_neighbor(
    slot_index: int,
    direction: str,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> int | None:
    return custom_sss_layout.custom_sss_neighbor(
        slot_index,
        direction,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )


def slot_path_from_package_slot_zero(
    slot_index: int,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> list[int]:
    return slot_path_between_package_slots(
        0,
        slot_index,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )


def slot_path_between_package_slots(
    start_slot: int,
    slot_index: int,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> list[int]:
    return custom_sss_layout.slot_path_between(
        start_slot,
        slot_index,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )


def cold_boot_training_sss_actions() -> list[dict[str, Any]]:
    return [
        {
            "id": "title_to_training_css",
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
            "id": "css_prepare_start",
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
            "id": "css_start",
            "type": "script",
            "pad": 1,
            "at": {
                "kind": "character_select.state",
                "where": {
                    "menu_key": "training_css",
                    "start_actionable": True,
                },
                "after_frames": 8,
            },
            "entries": [
                {"frame": 0, "buttons": ["START"]},
                {"frame": 2, "buttons": []},
            ],
        },
    ]


def build_package_navigation_actions(
    slot_index: int,
    *,
    loaded_fixture: bool,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    initial_slot: int = 0,
) -> list[dict[str, Any]]:
    directions = directions_between_package_slots(
        initial_slot,
        slot_index,
        visible_slots=visible_slots,
        visible_count=visible_count,
    )
    occurrence = 1
    actions: list[dict[str, Any]] = [] if loaded_fixture else cold_boot_training_sss_actions()
    if directions:
        actions.append(
            {
                "id": f"package_cursor_to_slot_{slot_index}",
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
                    "occurrence": occurrence,
                },
                "entries": stick_pulse_entries(directions),
            }
        )

    submit_trigger: dict[str, Any] = {
        "kind": "stage_select.state",
        "where": {
            "menu_key": "training_sss",
            "ready": True,
            "slot_index": slot_index,
            "custom_stage_hover_sss_slot": slot_index,
            "selection_state": "stage_hover",
            "slot_kind": "stage",
            "lockout": 0,
        },
        "after_frames": 30,
    }
    if not directions:
        submit_trigger["occurrence"] = occurrence

    actions.append(
        {
            "id": f"package_submit_slot_{slot_index}",
            "type": "script",
            "pad": 1,
            "at": submit_trigger,
            "entries": [
                {"frame": 0, "buttons": ["START"]},
                {"frame": 6, "buttons": []},
            ],
        }
    )
    return actions


def build_scenario(
    *,
    targets: list[ProbeTarget],
    navigation_actions: list[dict[str, Any]],
    scenario_path: Path,
    drop_height: float,
    first_after_frames: int,
    interval_frames: int,
    settle_frames: int,
    probe_port: int = 1,
    custom_stage_sss_slot: int | None = None,
    expected_dat_path: str | None = None,
    expected_stage_select_load_id: int | None = None,
    expected_internal_stage_id: int | None = None,
    expected_stage_key: str | None = None,
    package_initial_slot: int = 0,
    package_visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
    package_visible_slots: tuple[int, ...] | list[int] | None = None,
    package_summary_path: Path | None = None,
    video_path: Path | None = None,
    video_mode: str = "ffmpeg",
    video_format: str = "avi",
) -> None:
    actions = list(navigation_actions)
    base_frame = first_after_frames

    def match_where() -> dict[str, Any]:
        where: dict[str, Any] = {
            "scene_key": "training_match",
            "stage_identity_latched": True,
        }
        if custom_stage_sss_slot is not None:
            where["custom_stage_sss_slot"] = custom_stage_sss_slot
        if expected_dat_path is not None:
            where["custom_stage_dat_path"] = expected_dat_path
        if expected_stage_select_load_id is not None:
            where["stage_select_load_id"] = expected_stage_select_load_id
        if expected_internal_stage_id is not None:
            where["internal_stage_id"] = expected_internal_stage_id
        if expected_stage_key is not None:
            where["stage_key"] = expected_stage_key
        return where

    if video_path is not None:
        actions.append(
            {
                "id": "visual_probe_video_start",
                "type": "video_start",
                "at": {
                    "kind": "match.state",
                    "where": match_where(),
                },
                "path": str(video_path),
                "format": video_format,
                "mode": video_mode,
            }
        )

    for target in targets:
        # Moving platforms can travel far enough during a normal fall arc that
        # the probe misses the surface it resolved against. Drop near the live
        # platform snapshot and let collision settle from there.
        moving_platform_drop_height = MOVING_PLATFORM_DROP_HEIGHT
        teleport_y = (
            target.teleport_y
            if target.teleport_y is not None
            else target.surface_y + min(drop_height, moving_platform_drop_height)
            if target.motion_index is not None
            else target.surface_y + drop_height
        )
        if target.block_type == "native_fountain_base":
            teleport_y = target.surface_y + 12.0
        elif target.block_type == "native_fountain_void":
            teleport_y = target.surface_y + 12.0
        target_settle_frames = (
            target.settle_frames if target.settle_frames is not None else settle_frames
        )
        opponent_port = 1 if probe_port != 1 else 2
        away_x = -180.0 if target.x >= 0.0 else 180.0
        actions.append(
            {
                "id": f"isolate_opponent_{target.name}",
                "type": "fighter_teleport",
                "at": {
                    "kind": "match.state",
                    "where": match_where(),
                    "after_frames": max(0, base_frame - 10),
                },
                "port": opponent_port,
                "x": away_x,
                "y": 110.0,
                "set_air": True,
                "clear_velocity": True,
            }
        )
        actions.append(
            {
                "id": f"teleport_{target.name}",
                "type": "fighter_teleport",
                "at": {
                    "kind": "match.state",
                    "where": match_where(),
                    "after_frames": base_frame,
                },
                "port": probe_port,
                "x": target.x,
                "y": teleport_y,
                "set_air": True,
                # Preserve the fall state's velocity seed. Clearing it after a
                # prior grounded landing can leave the fighter suspended.
                "clear_velocity": False,
                **(
                    {
                        "platform_motion_index": target.motion_index,
                        "platform_x_offset": 0.0,
                        "platform_y_offset": teleport_y - target.surface_y,
                    }
                    if target.motion_index is not None
                    else {}
                ),
            }
        )
        actions.append(
            {
                "id": f"screenshot_{target.name}",
                "type": "screenshot",
                "at": {
                    "kind": "match.state",
                    "where": match_where(),
                    "after_frames": base_frame + target_settle_frames,
                },
                "path": str(target.screenshot_path),
            }
        )
        base_frame += max(interval_frames, target_settle_frames + 30)

    stop_frame = base_frame + 60
    if video_path is not None:
        actions.append(
            {
                "id": "visual_probe_video_stop",
                "type": "video_stop",
                "at": {
                    "kind": "match.state",
                    "where": match_where(),
                    "after_frames": max(0, stop_frame - 30),
                },
            }
        )
    actions.append(
        {
            "id": "visual_probe_stop",
            "type": "stop",
            "at": {
                "kind": "match.state",
                "where": match_where(),
                "after_frames": stop_frame,
            },
        }
    )

    survival_min_match_rows = max(600, stop_frame)

    scenario = {
        "description": (
            "Generated visual landing probe for authored stage surfaces"
            + (" with video capture." if video_path is not None else ".")
        ),
        "actions": actions,
        "assertions": [
            {
                "id": "visual_probe_stage_landing",
                "type": "stage_landing_visual",
                "probe_port": probe_port,
                "targets": [
                    {
                        "name": target.name,
                        "x": target.x,
                        "surface_y": target.surface_y,
                        "expected_floor": target.expected_floor,
                        "expected_material": target.expected_material,
                        "expected_custom_traction": target.expected_custom_traction,
                        "block_type": target.block_type,
                        "screenshot": str(target.screenshot_path),
                        "manifest_line_ids": list(target.manifest_line_ids),
                        "surface_id": target.surface_id,
                        "expect_grounded": target.expect_grounded,
                        "settle_frames": target.settle_frames,
                        "x_tolerance": target.x_tolerance,
                        "teleport_y": target.teleport_y,
                        "motion_index": target.motion_index,
                        "motion_y_span": target.motion_y_span,
                    }
                    for target in targets
                ],
            }
        ],
    }
    if custom_stage_sss_slot is not None:
        identity_fields: dict[str, Any] = {
            "custom_stage_sss_slot": custom_stage_sss_slot,
        }
        if expected_dat_path is not None:
            identity_fields["custom_stage_dat_path"] = expected_dat_path
        if expected_stage_select_load_id is not None:
            identity_fields["stage_select_load_id"] = expected_stage_select_load_id
        if expected_internal_stage_id is not None:
            identity_fields["internal_stage_id"] = expected_internal_stage_id
        if expected_stage_key is not None:
            identity_fields["stage_key"] = expected_stage_key

        assertion: dict[str, Any] = {
            "id": "visual_probe_stage_select_navigation",
            "type": "stage_select_navigation",
            "menu_key": "training_sss",
            "expected_path": slot_path_between_package_slots(
                package_initial_slot,
                custom_stage_sss_slot,
                visible_slots=package_visible_slots,
                visible_count=package_visible_count,
            ),
            "exact_path": True,
            "visible_count": package_visible_count,
            "selected_slot": custom_stage_sss_slot,
            "require_normal_hover": True,
            "require_stage_identity_latched": True,
            "min_match_rows": survival_min_match_rows,
            "min_player_rows": 1,
            "required_player_ports": [probe_port],
        }
        if package_visible_slots is not None:
            assertion["visible_slots"] = list(package_visible_slots)
        if expected_dat_path is not None:
            assertion["custom_stage_dat_path"] = expected_dat_path
        if expected_stage_select_load_id is not None:
            assertion["stage_select_load_id"] = expected_stage_select_load_id
        if expected_internal_stage_id is not None:
            assertion["internal_stage_id"] = expected_internal_stage_id
        if expected_stage_key is not None:
            assertion["stage_key"] = expected_stage_key
        scenario["assertions"].insert(0, assertion)

        survival_assertion: dict[str, Any] = {
            "id": "visual_probe_match_survival",
            "type": "match_survival",
            "scene_key": "training_match",
            "require_stage_identity_latched": True,
            "min_match_rows": survival_min_match_rows,
            "min_player_rows": 1,
            "required_player_ports": [probe_port],
            "max_abs_position": 10000.0,
            **identity_fields,
        }
        if package_summary_path is not None:
            survival_assertion["package_summary"] = str(package_summary_path)
        scenario["assertions"].insert(1, survival_assertion)

        if package_summary_path is not None:
            scenario["assertions"].insert(
                2,
                {
                    "id": "visual_probe_stage_runtime_collision",
                    "type": "stage_runtime_collision",
                    "package_summary": str(package_summary_path),
                    "scene_key": "training_match",
                    "require_stage_identity_latched": True,
                    "require_signature_stable": True,
                    "min_rows": 2,
                    "min_floor_count": 1,
                    **identity_fields,
                },
            )
    scenario_path.parent.mkdir(parents=True, exist_ok=True)
    scenario_path.write_text(json.dumps(scenario, indent=2) + "\n")


def saved_screenshot_paths(events_path: Path) -> set[str]:
    paths: set[str] = set()
    if not events_path.is_file():
        return paths
    for line in events_path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("kind") != "screenshot.saved":
            continue
        path = event.get("payload", {}).get("path")
        if path:
            paths.add(str(Path(path).resolve()))
    return paths


def terminate_process_group(proc: subprocess.Popen[bytes]) -> None:
    os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


def terminate_matching_dolphin_nogui(iso_path: Path) -> None:
    try:
        listing = subprocess.check_output(["pgrep", "-fl", "dolphin-emu-nogui"], text=True)
    except subprocess.CalledProcessError:
        return

    iso_tokens = {str(iso_path), str(iso_path.resolve())}
    pids = []
    for line in listing.splitlines():
        pid_text, _sep, command = line.partition(" ")
        if not any(token in command for token in iso_tokens):
            continue
        try:
            pids.append(int(pid_text))
        except ValueError:
            continue

    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    time.sleep(1.0)
    for pid in pids:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def clear_stale_runtime_lock() -> None:
    if not RUNTIME_LOCK.exists():
        return
    try:
        listing = subprocess.check_output(
            ["pgrep", "-fl", "dolphin_agent.py|dolphin-emu-nogui"],
            text=True,
        )
    except subprocess.CalledProcessError:
        RUNTIME_LOCK.unlink(missing_ok=True)
        return
    if not listing.strip():
        RUNTIME_LOCK.unlink(missing_ok=True)


def build_load_state_preflight_scenario(scenario_path: Path) -> None:
    scenario = {
        "description": (
            "Validate that a loaded custom-stage package savestate is already on "
            "the ready Training stage-select screen."
        ),
        "actions": [
            {
                "id": "load_state_preflight_stop",
                "type": "stop",
                "at": {"frame": 360},
            },
        ],
    }
    scenario_path.parent.mkdir(parents=True, exist_ok=True)
    scenario_path.write_text(json.dumps(scenario, indent=2) + "\n")


def ready_training_sss_payload(
    events_path: Path,
    *,
    min_visible_slots: int | None = None,
    visible_count: int | None = None,
    selected_slot: int | None = None,
    expected_dat_path: str | None = None,
    expected_stage_select_load_id: int | None = None,
    expected_internal_stage_id: int | None = None,
    expected_stage_key: str | None = None,
) -> dict[str, Any] | None:
    if not events_path.is_file():
        return None
    for line in events_path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("kind") != "stage_select.state":
            continue
        payload = event.get("payload", {})
        if payload.get("menu_key") != "training_sss" or payload.get("ready") is not True:
            continue
        if min_visible_slots is not None or visible_count is not None:
            observed_visible_count = payload.get("custom_stage_visible_slot_count")
            if not payload.get("custom_stage_visibility_override_enabled"):
                continue
            if not isinstance(observed_visible_count, int):
                continue
            if min_visible_slots is not None and observed_visible_count < min_visible_slots:
                continue
            if visible_count is not None and observed_visible_count != visible_count:
                continue
        if selected_slot is not None and payload.get("slot_index") != selected_slot:
            continue
        if expected_dat_path is not None and payload.get("custom_stage_dat_path") != expected_dat_path:
            continue
        if (
            expected_stage_select_load_id is not None
            and payload.get("stage_select_load_id") != expected_stage_select_load_id
        ):
            continue
        if (
            expected_internal_stage_id is not None
            and payload.get("internal_stage_id") != expected_internal_stage_id
        ):
            continue
        if expected_stage_key is not None and payload.get("stage_key") != expected_stage_key:
            continue
        return payload
    return None


def validate_load_state_for_training_sss(
    *,
    iso_path: Path,
    load_state_path: Path,
    offsets_path: Path | None = None,
    package_summary_path: Path | None = None,
    min_visible_slots: int | None = None,
    visible_count: int | None = None,
    selected_slot: int | None = None,
    expected_dat_path: str | None = None,
    expected_stage_select_load_id: int | None = None,
    expected_internal_stage_id: int | None = None,
    expected_stage_key: str | None = None,
    platform: str = "headless",
    dolphin: Path | None = None,
    timeout: int = LOAD_STATE_PREFLIGHT_TIMEOUT,
) -> tuple[bool, str]:
    if not load_state_path.is_file():
        return False, f"load-state does not exist: {load_state_path}"

    clear_stale_runtime_lock()
    scenario_path = ROOT / f".runtime/scenarios/load_state_preflight_{os.getpid()}.json"
    events_path = ROOT / ".runtime/control/events.jsonl"
    events_path.unlink(missing_ok=True)
    build_load_state_preflight_scenario(scenario_path)
    command = [
        sys.executable,
        str(ROOT / "tools/dolphin_agent.py"),
        "run-scenario",
        "--scenario",
        str(scenario_path),
        "--iso",
        str(iso_path),
        "--load-state",
        str(load_state_path),
        "--platform",
        platform,
        "--timeout",
        str(timeout),
    ]
    if dolphin is not None:
        command.extend(["--dolphin", str(dolphin)])
    if offsets_path is not None:
        command.extend(["--offsets", str(offsets_path)])
    if package_summary_path is not None:
        command.extend(["--package-summary", str(package_summary_path)])
    proc = subprocess.Popen(command, cwd=ROOT, start_new_session=True)
    try:
        return_code = proc.wait(timeout=timeout + 10)
    except subprocess.TimeoutExpired:
        terminate_process_group(proc)
        terminate_matching_dolphin_nogui(iso_path)
        clear_stale_runtime_lock()
        return False, f"load-state preflight timed out after {timeout}s"

    payload = ready_training_sss_payload(
        events_path,
        min_visible_slots=min_visible_slots,
        visible_count=visible_count,
        selected_slot=selected_slot,
        expected_dat_path=expected_dat_path,
        expected_stage_select_load_id=expected_stage_select_load_id,
        expected_internal_stage_id=expected_internal_stage_id,
        expected_stage_key=expected_stage_key,
    )
    if payload is not None:
        return True, "load-state resumed into ready Training SSS"
    if return_code != 0 and not events_path.is_file():
        clear_stale_runtime_lock()
        return False, f"load-state preflight exited with code {return_code}"
    if payload is None:
        requirements = []
        if min_visible_slots is not None:
            requirements.append(f"at least {min_visible_slots} visible custom slots")
        if visible_count is not None:
            requirements.append(f"exactly {visible_count} visible custom slots")
        if selected_slot is not None:
            requirements.append(f"selected slot {selected_slot}")
        if expected_dat_path is not None:
            requirements.append(f"DAT path {expected_dat_path}")
        if expected_stage_select_load_id is not None:
            requirements.append(f"load ID {expected_stage_select_load_id}")
        if expected_internal_stage_id is not None:
            requirements.append(f"internal stage ID {expected_internal_stage_id}")
        if expected_stage_key is not None:
            requirements.append(f"stage key {expected_stage_key}")
        requirement = " ready Training SSS"
        if requirements:
            requirement += " with " + " and ".join(requirements)
        return False, f"load-state did not resume into{requirement}"
    return False, "load-state preflight ended without a readable stage-select state"


def run_scenario(
    scenario_path: Path,
    iso_path: Path,
    load_state_path: Path | None,
    offsets_path: Path | None,
    timeout: int,
    events_path: Path,
    targets: list[ProbeTarget],
    *,
    platform: str = "headless",
    dolphin: Path | None = None,
    package_summary_path: Path | None = None,
) -> tuple[bool, str]:
    clear_stale_runtime_lock()
    command = [
        sys.executable,
        str(ROOT / "tools/dolphin_agent.py"),
        "run-scenario",
        "--scenario",
        str(scenario_path),
        "--iso",
        str(iso_path),
        "--platform",
        platform,
        "--timeout",
        str(timeout),
    ]
    if dolphin is not None:
        command.extend(["--dolphin", str(dolphin)])
    if offsets_path is not None:
        command.extend(["--offsets", str(offsets_path)])
    if package_summary_path is not None:
        command.extend(["--package-summary", str(package_summary_path)])
    if load_state_path is not None:
        command.extend(["--load-state", str(load_state_path)])
    expected_paths = {str(target.screenshot_path.resolve()) for target in targets}
    proc = subprocess.Popen(command, cwd=ROOT, start_new_session=True)
    deadline = time.monotonic() + timeout
    while True:
        return_code = proc.poll()
        if return_code is not None:
            if return_code != 0:
                return False, f"exited with code {return_code}"
            return True, "completed"

        if expected_paths and expected_paths <= saved_screenshot_paths(events_path):
            time.sleep(1.0)
            try:
                return_code = proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                terminate_process_group(proc)
                terminate_matching_dolphin_nogui(iso_path)
                clear_stale_runtime_lock()
                return False, "evidence saved; runner did not exit cleanly"
            if return_code != 0:
                clear_stale_runtime_lock()
                return False, f"evidence saved; runner exited with code {return_code}"
            return True, "completed"

        if time.monotonic() > deadline:
            terminate_process_group(proc)
            terminate_matching_dolphin_nogui(iso_path)
            clear_stale_runtime_lock()
            return False, f"timed out after {timeout}s"
        time.sleep(1.0)


def clear_probe_outputs(targets: list[ProbeTarget], output_dir: Path) -> None:
    for old_png in output_dir.glob("*.png"):
        old_png.unlink()
    for target in targets:
        target.screenshot_path.unlink(missing_ok=True)
    for name in ("report.json", "contact_sheet.png"):
        (output_dir / name).unlink(missing_ok=True)


load_events = verify_stage_landing_visuals.load_events
best_player_state_for_target = verify_stage_landing_visuals.best_player_state_for_target
latest_fighter_teleport_for_target = (
    verify_stage_landing_visuals.latest_fighter_teleport_for_target
)
nearest_match_state_frame = verify_stage_landing_visuals.nearest_match_state_frame
event_for_action = verify_stage_landing_visuals.event_for_action
best_stage_platform_state_for_target = (
    verify_stage_landing_visuals.best_stage_platform_state_for_target
)
platform_center_from_event = verify_stage_landing_visuals.platform_center_from_event
best_player_and_platform_state_for_target = (
    verify_stage_landing_visuals.best_player_and_platform_state_for_target
)
image_sha1 = verify_stage_landing_visuals.image_sha1
image_pixels = verify_stage_landing_visuals.image_pixels
analyze_screenshot_visual = verify_stage_landing_visuals.analyze_screenshot_visual
apply_duplicate_visual_checks = verify_stage_landing_visuals.apply_duplicate_visual_checks
analyze_run = verify_stage_landing_visuals.analyze_run


def make_contact_sheet(report: list[dict[str, Any]], output_path: Path) -> None:
    cols = 2
    tile_w = 360
    label_h = 86
    images = []
    for item in report:
        image_path = Path(item["screenshot"])
        if image_path.is_file():
            img = Image.open(image_path).convert("RGB")
        else:
            img = Image.new("RGB", (640, 528), (32, 0, 0))
        img.thumbnail((tile_w, 270))
        tile_h = label_h + img.height
        tile = Image.new("RGB", (tile_w, tile_h), (18, 18, 18))
        draw = ImageDraw.Draw(tile)
        status = "OK" if item["telemetry_ok"] and item.get("visual_ok") else "CHECK"
        expected = (
            f"floor {item['expected_floor']}"
            if item["expect_grounded"] and item["expected_floor"] is not None
            else "any floor"
            if item["expect_grounded"]
            else "airborne"
        )
        label = (
            f"{status} {item['target']} ({item['block_type']})\n"
            f"floor {item['floor_index']} expected {expected} "
            f"mat {item['floor_material']}/{item['expected_material']} "
            f"tr {item['floor_custom_traction']}/{item['expected_custom_traction']}\n"
            f"player ({item['player_x']}, {item['player_y']}) "
            f"visual {'ok' if item.get('visual_ok') else 'check'}"
        )
        draw.multiline_text((8, 6), label, fill=(245, 245, 245), spacing=4)
        tile.paste(img, (0, label_h))
        images.append(tile)

    rows = math.ceil(len(images) / cols)
    row_h = max(img.height for img in images)
    sheet = Image.new("RGB", (cols * tile_w, rows * row_h), (0, 0, 0))
    for index, tile in enumerate(images):
        x = (index % cols) * tile_w
        y = (index // cols) * row_h
        sheet.paste(tile, (x, y))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path)


def parse_visible_slots_args(args: argparse.Namespace) -> tuple[int, ...] | None:
    slots: list[int] = []
    for raw in args.package_visible_slots or []:
        for part in str(raw).split(","):
            part = part.strip()
            if part:
                slots.append(int(part, 0))
    for slot in args.package_visible_slot or []:
        slots.append(int(slot))
    if not slots:
        return None
    return custom_sss_layout.normalize_visible_slots(slots)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage-json",
        type=Path,
        default=(
            ROOT
            / "stage-editor/stages/meta_stage_test_suite/11_fountain_of_dreams_added_battlefield_platform.json"
        ),
        help="Stage definition to probe.",
    )
    parser.add_argument(
        "--iso",
        type=Path,
        default=DEFAULT_ISO,
        help="Custom Melee ISO to run.",
    )
    parser.add_argument(
        "--offsets",
        type=Path,
        default=None,
        help="Optional explicit offsets sidecar passed through to the Dolphin harness.",
    )
    parser.add_argument(
        "--package-summary",
        type=Path,
        default=None,
        help=(
            "Optional package summary guard passed through to the Dolphin harness "
            "before any probe run boots."
        ),
    )
    parser.add_argument(
        "--template",
        type=Path,
        default=DEFAULT_TEMPLATE,
        help="Scenario template used to navigate to the stage when --package-slot-index is omitted.",
    )
    parser.add_argument(
        "--package-slot-index",
        type=int,
        help=(
            "Use the current custom package SSS grid and select this visible slot "
            "from the package initial slot with normal stick input."
        ),
    )
    parser.add_argument(
        "--package-initial-slot",
        type=int,
        default=0,
        help="Visible custom SSS slot that is selected when the package screen opens.",
    )
    parser.add_argument(
        "--package-visible-count",
        type=int,
        default=CUSTOM_PACKAGE_SLOT_COUNT,
        help="Number of visible custom SSS slots when using --package-slot-index.",
    )
    parser.add_argument(
        "--package-visible-slot",
        type=int,
        action="append",
        default=[],
        help=(
            "Actual visible custom SSS slot. Repeat for sparse package layouts. "
            "When omitted, --package-visible-count implies dense slots 0..N-1."
        ),
    )
    parser.add_argument(
        "--package-visible-slots",
        action="append",
        default=[],
        help="Comma-separated actual visible custom SSS slots, e.g. 0,5,12.",
    )
    parser.add_argument(
        "--expected-dat-path",
        help="Require match.state telemetry to report this custom DAT path.",
    )
    parser.add_argument(
        "--expected-stage-select-load-id",
        type=int,
        help="Require match.state telemetry to report this stage-select load ID.",
    )
    parser.add_argument(
        "--expected-internal-stage-id",
        type=int,
        help="Require match.state telemetry to report this internal runtime stage ID.",
    )
    parser.add_argument(
        "--expected-stage-key",
        help="Require match.state telemetry to report this stage key.",
    )
    parser.add_argument(
        "--load-state",
        type=Path,
        default=None,
        help=(
            "Optional Training SSS savestate to resume from. This is the preferred "
            "path for --package-slot-index probes."
        ),
    )
    parser.add_argument(
        "--use-default-custom-sss-load-state",
        action="store_true",
        help=f"Shortcut for --load-state {DEFAULT_CUSTOM_SSS_LOAD_STATE}",
    )
    parser.add_argument(
        "--require-load-state",
        action="store_true",
        help="Fail instead of falling back to cold boot when a package load-state is stale.",
    )
    parser.add_argument(
        "--skip-load-state-preflight",
        action="store_true",
        help="Trust --load-state without checking that it resumes on ready custom Training SSS.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / ".runtime/artifacts/stage-visual-probe/fountain_added_battlefield",
    )
    parser.add_argument(
        "--scenario-out",
        type=Path,
        default=ROOT / ".runtime/scenarios/generated_fountain_added_battlefield_visual_probe.json",
    )
    parser.add_argument("--no-run", action="store_true", help="Only generate scenario.")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument(
        "--platform",
        choices=["headless", "macos"],
        default="headless",
        help="Dolphin platform passed through to tools/dolphin_agent.py.",
    )
    parser.add_argument(
        "--dolphin",
        type=Path,
        help="Optional Dolphin binary passed through to tools/dolphin_agent.py.",
    )
    parser.add_argument(
        "--drop-height",
        type=float,
        default=DEFAULT_DROP_HEIGHT,
        help="Vertical distance above each target surface for fighter teleports.",
    )
    parser.add_argument(
        "--probe-port",
        type=int,
        default=1,
        choices=[1, 2, 3, 4],
        help="Controller port whose fighter should be teleported for landing probes.",
    )
    parser.add_argument(
        "--record-video",
        action="store_true",
        help="Record the generated probe span from match entry through all landing checks.",
    )
    parser.add_argument(
        "--video-path",
        type=Path,
        help="Output path for --record-video. Defaults to output-dir/visual_probe.avi.",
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
    if args.use_default_custom_sss_load_state:
        args.load_state = DEFAULT_CUSTOM_SSS_LOAD_STATE
    try:
        package_visible_slots = parse_visible_slots_args(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    package_visible_count = args.package_visible_count
    if package_visible_slots is not None:
        if (
            args.package_visible_count != CUSTOM_PACKAGE_SLOT_COUNT
            and args.package_visible_count != len(package_visible_slots)
        ):
            print(
                "--package-visible-count must match explicit visible slot count",
                file=sys.stderr,
            )
            return 1
        package_visible_count = len(package_visible_slots)
    if args.package_slot_index is not None and args.load_state is None:
        print(
            "warning: --package-slot-index without --load-state starts from a cold boot; "
            "loaded SSS fixture mode is faster and less timing-sensitive.",
            file=sys.stderr,
        )
    if args.package_slot_index is not None:
        try:
            validate_package_slot(
                args.package_slot_index,
                package_visible_count,
                visible_slots=package_visible_slots,
            )
            validate_package_slot(
                args.package_initial_slot,
                package_visible_count,
                visible_slots=package_visible_slots,
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    args.output_dir.mkdir(parents=True, exist_ok=True)
    targets = build_targets(args.stage_json, args.output_dir)
    clear_probe_outputs(targets, args.output_dir)
    if (
        not args.no_run
        and args.package_slot_index is not None
        and args.load_state is not None
        and not args.skip_load_state_preflight
    ):
        valid_load_state, load_state_message = validate_load_state_for_training_sss(
            iso_path=args.iso,
            load_state_path=args.load_state,
            offsets_path=args.offsets,
            package_summary_path=args.package_summary,
            visible_count=package_visible_count,
            selected_slot=args.package_initial_slot,
            platform=args.platform,
            dolphin=args.dolphin,
        )
        if not valid_load_state:
            if args.require_load_state:
                print(load_state_message, file=sys.stderr)
                return 1
            print(
                f"warning: {load_state_message}; falling back to cold boot.",
                file=sys.stderr,
            )
            args.load_state = None
    if args.package_slot_index is None:
        navigation_actions = load_navigation_actions(args.template)
    else:
        navigation_actions = build_package_navigation_actions(
            args.package_slot_index,
            loaded_fixture=args.load_state is not None,
            visible_count=package_visible_count,
            visible_slots=package_visible_slots,
            initial_slot=args.package_initial_slot,
        )
    video_path = args.video_path
    if args.record_video and video_path is None:
        video_path = args.output_dir / (
            "visual_probe" if args.video_mode == "images" else f"visual_probe.{args.video_format}"
        )
    build_scenario(
        targets=targets,
        navigation_actions=navigation_actions,
        scenario_path=args.scenario_out,
        drop_height=args.drop_height,
        # Some Training-mode fighters remain on the angel platform well after
        # match.state first appears. Start probes after that startup has settled.
        first_after_frames=600,
        interval_frames=150,
        settle_frames=88,
        probe_port=args.probe_port,
        custom_stage_sss_slot=args.package_slot_index,
        expected_dat_path=args.expected_dat_path,
        expected_stage_select_load_id=args.expected_stage_select_load_id,
        expected_internal_stage_id=args.expected_internal_stage_id,
        expected_stage_key=args.expected_stage_key,
        package_initial_slot=args.package_initial_slot,
        package_visible_count=package_visible_count,
        package_visible_slots=package_visible_slots,
        package_summary_path=args.package_summary,
        video_path=video_path if args.record_video else None,
        video_mode=args.video_mode,
        video_format=args.video_format,
    )
    if args.no_run:
        print(args.scenario_out)
        for target in targets:
            expected = (
                f"floor={target.expected_floor}"
                if target.expect_grounded and target.expected_floor is not None
                else "any floor"
                if target.expect_grounded
                else "airborne"
            )
            material = (
                f" material={target.expected_material}"
                if target.expected_material is not None
                else ""
            )
            traction = (
                f" traction={target.expected_custom_traction:g}"
                if target.expected_custom_traction is not None
                else ""
            )
            print(
                f"{target.name}: x={target.x:.2f} y={target.surface_y:.2f} "
                f"{expected}{material}{traction}"
            )
        return 0

    events_path = ROOT / ".runtime/control/events.jsonl"
    events_path.unlink(missing_ok=True)
    scenario_ok, scenario_message = run_scenario(
        args.scenario_out,
        args.iso,
        args.load_state,
        args.offsets,
        args.timeout,
        events_path,
        targets,
        platform=args.platform,
        dolphin=args.dolphin,
        package_summary_path=args.package_summary,
    )
    if not events_path.is_file():
        print(f"Scenario failed before telemetry was written: {scenario_message}", file=sys.stderr)
        return 1

    report = analyze_run(targets, events_path, probe_port=args.probe_port)
    report_path = args.output_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    sheet_path = args.output_dir / "contact_sheet.png"
    make_contact_sheet(report, sheet_path)

    failed = [item for item in report if not item["telemetry_ok"] or not item["visual_ok"]]
    print(f"scenario={args.scenario_out}")
    print(f"report={report_path}")
    print(f"contact_sheet={sheet_path}")
    if args.record_video and video_path is not None:
        print(f"video={video_path}")
    if failed:
        print(f"Scenario runner status: {scenario_message}")
        print("Telemetry/visual failures:")
        for item in failed:
            visual_failures = item.get("visual_failures") or []
            visual_suffix = (
                " visual=" + "; ".join(str(failure) for failure in visual_failures)
                if visual_failures
                else ""
            )
            print(
                f"  {item['target']}: floor={item['floor_index']} "
                f"expected={item['expected_floor']} y={item['player_y']}"
                f"{visual_suffix}"
            )
        return 1
    if not scenario_ok:
        print(f"Scenario runner status: {scenario_message}", file=sys.stderr)
        return 1
    print("Telemetry and visual pixel checks passed. Inspect contact sheet for fine detail.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
