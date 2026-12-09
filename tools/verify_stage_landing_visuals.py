#!/usr/bin/env -S uv run python
"""Verify in-match landing screenshots against telemetry and pixel sanity checks."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter, ImageStat


MAX_PLAYER_STATE_FRAME_DELTA = 45
MAX_MATCH_STATE_FRAME_DELTA = 5
VISUAL_SAMPLE_SIZE = (160, 120)
VISUAL_MIN_WIDTH = 320
VISUAL_MIN_HEIGHT = 240
VISUAL_MIN_UNIQUE_COLORS = 96
VISUAL_MIN_LUMA_STDDEV = 6.0
VISUAL_MIN_EDGE_DENSITY = 0.015
VISUAL_MIN_CONTENT_RATIO = 0.035
VISUAL_MIN_TRAINING_HUD_ORANGE_RATIO = 0.004
SUPPORT_MIN_CONTENT_RATIO = 0.08
SUPPORT_MIN_EDGE_DENSITY = 0.01
SUPPORT_DEFAULT_COLOR_TOLERANCE = 46.0
SUPPORT_DEFAULT_MIN_COLOR_RATIO = 0.04


@dataclass(frozen=True)
class LandingVisualTarget:
    name: str
    x: float
    surface_y: float
    expected_floor: int | None
    expected_material: int | None
    expected_custom_traction: float | None
    block_type: str
    screenshot_path: Path
    manifest_line_ids: tuple[int, ...] = ()
    surface_id: str | None = None
    expect_grounded: bool = True
    settle_frames: int | None = None
    x_tolerance: float = 18.0
    teleport_y: float | None = None
    motion_index: int | None = None
    motion_y_span: float = 0.0
    scene_key: str = "training_match"
    screenshot_action_id: str | None = None
    teleport_action_id: str | None = None
    require_training_hud: bool = True
    require_visible_support: bool = False
    support_crop: tuple[int, int, int, int] | None = None
    support_expected_rgb: tuple[tuple[int, int, int], ...] = ()
    support_color_tolerance: float = SUPPORT_DEFAULT_COLOR_TOLERANCE
    support_min_color_ratio: float = SUPPORT_DEFAULT_MIN_COLOR_RATIO


def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    if not path.is_file():
        return events
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def event_frame(event: dict[str, Any]) -> int | None:
    frame = event.get("frame")
    return frame if isinstance(frame, int) and not isinstance(frame, bool) else None


def event_payload(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("payload")
    return payload if isinstance(payload, dict) else {}


def event_action_id(event: dict[str, Any]) -> str | None:
    action_id = event_payload(event).get("action_id")
    return action_id if isinstance(action_id, str) and action_id else None


def event_path_matches(event: dict[str, Any], path: Path) -> bool:
    raw_path = event_payload(event).get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return False
    return Path(raw_path).expanduser().resolve() == path.expanduser().resolve()


def event_for_action(
    events: list[dict[str, Any]],
    *,
    kind: str,
    action_id: str,
    path: Path | None = None,
) -> dict[str, Any] | None:
    for event in events:
        if event.get("kind") != kind:
            continue
        if event_frame(event) is None:
            continue
        raw_action_id = event_action_id(event)
        if raw_action_id is not None and raw_action_id != action_id:
            continue
        if raw_action_id is None and kind not in {"screenshot.saved"}:
            continue
        if path is not None and not event_path_matches(event, path):
            continue
        return event
    return None


def saved_screenshot_event(
    events: list[dict[str, Any]],
    *,
    action_id: str,
    path: Path,
    request_frame: int,
) -> dict[str, Any] | None:
    direct = event_for_action(events, kind="screenshot.saved", action_id=action_id, path=path)
    if direct is not None and (event_frame(direct) or -1) >= request_frame:
        return direct
    resolved = path.expanduser().resolve()
    for event in events:
        if event.get("kind") != "screenshot.saved":
            continue
        frame = event_frame(event)
        if frame is None or frame < request_frame:
            continue
        raw_action_id = event_action_id(event)
        if raw_action_id is not None and raw_action_id != action_id:
            continue
        if event_path_matches(event, resolved):
            return event
    return None


def latest_fighter_teleport_for_target(
    events: list[dict[str, Any]],
    *,
    target: LandingVisualTarget,
    frame: int,
    port: int,
) -> dict[str, Any] | None:
    action_id = target.teleport_action_id or f"teleport_{target.name}"
    candidates: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "fighter.teleported":
            continue
        event_time = event_frame(event)
        if event_time is None or event_time > frame:
            continue
        payload = event_payload(event)
        if payload.get("action_id") != action_id or payload.get("port") != port:
            continue
        candidates.append(event)
    return max(candidates, key=lambda event: int(event["frame"])) if candidates else None


def nearest_match_state_frame(
    events: list[dict[str, Any]],
    *,
    frame: int,
    scene_key: str = "training_match",
) -> int | None:
    best: tuple[int, int] | None = None
    for event in events:
        if event.get("kind") != "match.state":
            continue
        if event_payload(event).get("scene_key") != scene_key:
            continue
        event_time = event_frame(event)
        if event_time is None:
            continue
        delta = abs(event_time - frame)
        if delta > MAX_MATCH_STATE_FRAME_DELTA:
            continue
        if best is None or delta < best[0]:
            best = (delta, event_time)
    return best[1] if best is not None else None


def platform_center_from_event(
    event: dict[str, Any] | None,
) -> tuple[float | None, float | None]:
    if event is None:
        return None, None
    center = event_payload(event).get("center")
    if not isinstance(center, dict):
        return None, None
    x = center.get("x")
    y = center.get("y")
    return (
        float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None,
        float(y) if isinstance(y, (int, float)) and not isinstance(y, bool) else None,
    )


def best_stage_platform_state_for_target(
    events: list[dict[str, Any]],
    *,
    target: LandingVisualTarget,
    frame: int,
) -> dict[str, Any] | None:
    if target.motion_index is None:
        return None
    candidates: list[tuple[int, dict[str, Any]]] = []
    for event in events:
        if event.get("kind") != "stage_platform.state":
            continue
        event_time = event_frame(event)
        if event_time is None:
            continue
        payload = event_payload(event)
        if payload.get("motion_index") != target.motion_index:
            continue
        candidates.append((abs(event_time - frame), event))
    if not candidates:
        return None
    return min(candidates, key=lambda candidate: candidate[0])[1]


def best_player_state_for_target(
    events: list[dict[str, Any]],
    *,
    target: LandingVisualTarget,
    frame: int,
    port: int,
    min_frame: int | None = None,
    expected_x: float | None = None,
    max_frame_delta: int = MAX_PLAYER_STATE_FRAME_DELTA,
) -> dict[str, Any] | None:
    candidates: list[tuple[tuple[int, int, int, float], dict[str, Any]]] = []
    target_x = target.x if expected_x is None else expected_x
    for event in events:
        if event.get("kind") != "player.state":
            continue
        event_time = event_frame(event)
        if event_time is None:
            continue
        if min_frame is not None and event_time < min_frame:
            continue
        delta = abs(event_time - frame)
        if delta > max_frame_delta:
            continue
        payload = event_payload(event)
        if payload.get("port") != port:
            continue
        position = payload.get("position")
        if not isinstance(position, dict):
            continue
        player_x = position.get("x")
        if not isinstance(player_x, (int, float)) or isinstance(player_x, bool):
            continue
        x_delta = abs(float(player_x) - target_x)
        near = 0 if x_delta <= target.x_tolerance else 1
        ground_key = payload.get("ground_or_air_key")
        expected_ground_state = (
            ground_key == "ground" if target.expect_grounded else ground_key != "ground"
        )
        ground_rank = 0 if expected_ground_state else 1
        candidates.append(((ground_rank, delta, near, x_delta), event))
    if not candidates:
        return None
    return min(candidates, key=lambda candidate: candidate[0])[1]


def best_player_and_platform_state_for_target(
    events: list[dict[str, Any]],
    *,
    target: LandingVisualTarget,
    frame: int,
    port: int,
    min_frame: int | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if target.motion_index is None:
        state = best_player_state_for_target(
            events,
            target=target,
            frame=frame,
            port=port,
            min_frame=min_frame,
        )
        return state, None

    candidates: list[
        tuple[tuple[int, int, int, float, int], dict[str, Any], dict[str, Any] | None]
    ] = []
    for event in events:
        if event.get("kind") != "player.state":
            continue
        state_frame = event_frame(event)
        if state_frame is None:
            continue
        if min_frame is not None and state_frame < min_frame:
            continue
        if abs(state_frame - frame) > MAX_PLAYER_STATE_FRAME_DELTA:
            continue
        payload = event_payload(event)
        if payload.get("port") != port:
            continue
        platform = best_stage_platform_state_for_target(
            events,
            target=target,
            frame=state_frame,
        )
        platform_x, _ = platform_center_from_event(platform)
        position = payload.get("position")
        player_x = position.get("x") if isinstance(position, dict) else None
        if (
            isinstance(player_x, (int, float))
            and not isinstance(player_x, bool)
            and platform_x is not None
        ):
            x_delta = abs(float(player_x) - platform_x)
        else:
            x_delta = 99999.0
        near = 0 if x_delta <= target.x_tolerance else 1
        ground_key = payload.get("ground_or_air_key")
        expected_ground_state = (
            ground_key == "ground" if target.expect_grounded else ground_key != "ground"
        )
        ground_rank = 0 if expected_ground_state else 1
        platform_frame = event_frame(platform) if platform is not None else None
        platform_frame_delta = (
            abs(platform_frame - state_frame) if platform_frame is not None else 99999
        )
        candidates.append(
            (
                (
                    ground_rank,
                    near,
                    abs(state_frame - frame),
                    x_delta,
                    platform_frame_delta,
                ),
                event,
                platform,
            )
        )

    if not candidates:
        return None, None
    _, state, platform = min(candidates, key=lambda candidate: candidate[0])
    return state, platform


def image_sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def image_pixels(image: Image.Image) -> list[Any]:
    getter = getattr(image, "get_flattened_data", None)
    if getter is not None:
        return list(getter())
    return list(image.getdata())


def analyze_screenshot_visual(
    path: Path,
    *,
    require_training_hud: bool = True,
) -> dict[str, Any]:
    failures: list[str] = []
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        return {
            "ok": False,
            "failures": [f"screenshot file is missing: {resolved}"],
            "path": str(resolved),
            "exists": False,
        }

    try:
        image = Image.open(resolved).convert("RGB")
    except OSError as exc:
        return {
            "ok": False,
            "failures": [f"screenshot cannot be opened: {exc}"],
            "path": str(resolved),
            "exists": True,
        }

    width, height = image.size
    if width < VISUAL_MIN_WIDTH or height < VISUAL_MIN_HEIGHT:
        failures.append(
            f"screenshot dimensions {width}x{height} are below "
            f"{VISUAL_MIN_WIDTH}x{VISUAL_MIN_HEIGHT}"
        )

    crop_box = (
        int(width * 0.06),
        int(height * 0.14),
        int(width * 0.94),
        int(height * 0.88),
    )
    content_crop = image.crop(crop_box)
    sample = content_crop.resize(VISUAL_SAMPLE_SIZE)
    sample_pixels = image_pixels(sample)
    unique_colors = len(set(sample_pixels))
    luma = sample.convert("L")
    luma_stddev = float(ImageStat.Stat(luma).stddev[0])
    edges = luma.filter(ImageFilter.FIND_EDGES)
    edge_density = sum(1 for px in image_pixels(edges) if px > 24) / (
        sample.width * sample.height
    )
    content_pixels = 0
    for red, green, blue in sample_pixels:
        max_channel = max(red, green, blue)
        min_channel = min(red, green, blue)
        mean_channel = (red + green + blue) / 3.0
        if max_channel > 48 and (max_channel - min_channel > 12 or mean_channel > 70):
            content_pixels += 1
    content_ratio = content_pixels / (sample.width * sample.height)

    hud_crop = image.crop((0, 0, int(width * 0.36), int(height * 0.18)))
    hud_pixels = image_pixels(hud_crop)
    orange_pixels = sum(
        1
        for red, green, blue in hud_pixels
        if red > 185 and 65 < green < 195 and blue < 90
    )
    training_hud_orange_ratio = (
        orange_pixels / (hud_crop.width * hud_crop.height)
        if hud_crop.width and hud_crop.height
        else 0.0
    )

    if unique_colors < VISUAL_MIN_UNIQUE_COLORS:
        failures.append(
            f"sampled unique colors {unique_colors} < {VISUAL_MIN_UNIQUE_COLORS}"
        )
    if luma_stddev < VISUAL_MIN_LUMA_STDDEV:
        failures.append(
            f"luma stddev {luma_stddev:.2f} < {VISUAL_MIN_LUMA_STDDEV:.2f}"
        )
    if edge_density < VISUAL_MIN_EDGE_DENSITY:
        failures.append(
            f"edge density {edge_density:.4f} < {VISUAL_MIN_EDGE_DENSITY:.4f}"
        )
    if content_ratio < VISUAL_MIN_CONTENT_RATIO:
        failures.append(
            f"content ratio {content_ratio:.4f} < {VISUAL_MIN_CONTENT_RATIO:.4f}"
        )
    if (
        require_training_hud
        and training_hud_orange_ratio < VISUAL_MIN_TRAINING_HUD_ORANGE_RATIO
    ):
        failures.append(
            "training HUD orange ratio "
            f"{training_hud_orange_ratio:.4f} < {VISUAL_MIN_TRAINING_HUD_ORANGE_RATIO:.4f}"
        )

    return {
        "ok": not failures,
        "failures": failures,
        "path": str(resolved),
        "exists": True,
        "sha1": image_sha1(resolved),
        "width": width,
        "height": height,
        "sample_unique_colors": unique_colors,
        "luma_stddev": luma_stddev,
        "edge_density": edge_density,
        "content_ratio": content_ratio,
        "training_hud_orange_ratio": training_hud_orange_ratio,
        "require_training_hud": require_training_hud,
    }


def _color_distance(left: tuple[int, int, int], right: tuple[int, int, int]) -> float:
    return math.sqrt(sum((left[index] - right[index]) ** 2 for index in range(3)))


def analyze_visible_support(
    path: Path,
    *,
    crop: tuple[int, int, int, int] | None,
    expected_rgb: tuple[tuple[int, int, int], ...],
    color_tolerance: float = SUPPORT_DEFAULT_COLOR_TOLERANCE,
    min_color_ratio: float = SUPPORT_DEFAULT_MIN_COLOR_RATIO,
    required: bool = False,
) -> dict[str, Any]:
    failures: list[str] = []
    resolved = path.expanduser().resolve()
    if crop is None:
        if required:
            failures.append(
                "visible support check is required but no support_crop was provided"
            )
        return {
            "ok": not failures,
            "required": required,
            "available": False,
            "failures": failures,
            "path": str(resolved),
        }
    if not resolved.is_file():
        return {
            "ok": False,
            "required": required,
            "available": False,
            "failures": [f"screenshot file is missing: {resolved}"],
            "path": str(resolved),
            "crop": list(crop),
        }

    try:
        image = Image.open(resolved).convert("RGB")
    except OSError as exc:
        return {
            "ok": False,
            "required": required,
            "available": False,
            "failures": [f"screenshot cannot be opened: {exc}"],
            "path": str(resolved),
            "crop": list(crop),
        }

    left, top, right, bottom = crop
    width, height = image.size
    left = max(0, min(width, left))
    right = max(0, min(width, right))
    top = max(0, min(height, top))
    bottom = max(0, min(height, bottom))
    if right <= left or bottom <= top:
        failures.append(f"support_crop {list(crop)} is empty after image clipping")
        return {
            "ok": False,
            "required": required,
            "available": True,
            "failures": failures,
            "path": str(resolved),
            "crop": list(crop),
            "clipped_crop": [left, top, right, bottom],
        }

    crop_image = image.crop((left, top, right, bottom))
    sample = crop_image.resize(
        (
            max(1, min(120, crop_image.width)),
            max(1, min(80, crop_image.height)),
        )
    )
    sample_pixels = image_pixels(sample)
    luma = sample.convert("L")
    edges = luma.filter(ImageFilter.FIND_EDGES)
    edge_density = sum(1 for px in image_pixels(edges) if px > 24) / (
        sample.width * sample.height
    )
    content_pixels = 0
    expected_pixels = 0
    for red, green, blue in sample_pixels:
        max_channel = max(red, green, blue)
        min_channel = min(red, green, blue)
        mean_channel = (red + green + blue) / 3.0
        if max_channel > 48 and (max_channel - min_channel > 12 or mean_channel > 70):
            content_pixels += 1
        if expected_rgb and any(
            _color_distance((red, green, blue), color) <= color_tolerance
            for color in expected_rgb
        ):
            expected_pixels += 1

    content_ratio = content_pixels / (sample.width * sample.height)
    expected_color_ratio = (
        expected_pixels / (sample.width * sample.height) if expected_rgb else None
    )
    if content_ratio < SUPPORT_MIN_CONTENT_RATIO:
        failures.append(
            f"support crop content ratio {content_ratio:.4f} < "
            f"{SUPPORT_MIN_CONTENT_RATIO:.4f}"
        )
    if edge_density < SUPPORT_MIN_EDGE_DENSITY:
        failures.append(
            f"support crop edge density {edge_density:.4f} < {SUPPORT_MIN_EDGE_DENSITY:.4f}"
        )
    if expected_rgb and expected_color_ratio is not None:
        if expected_color_ratio < min_color_ratio:
            failures.append(
                f"support crop expected color ratio {expected_color_ratio:.4f} < "
                f"{min_color_ratio:.4f}"
            )

    return {
        "ok": not failures,
        "required": required,
        "available": True,
        "failures": failures,
        "path": str(resolved),
        "crop": list(crop),
        "clipped_crop": [left, top, right, bottom],
        "width": crop_image.width,
        "height": crop_image.height,
        "content_ratio": content_ratio,
        "edge_density": edge_density,
        "expected_rgb": [list(color) for color in expected_rgb],
        "expected_color_ratio": expected_color_ratio,
        "color_tolerance": color_tolerance,
        "min_color_ratio": min_color_ratio,
    }


def apply_duplicate_visual_checks(report: list[dict[str, Any]]) -> None:
    by_hash: dict[str, list[dict[str, Any]]] = {}
    for item in report:
        visual = item.get("visual")
        if not isinstance(visual, dict):
            continue
        sha1 = visual.get("sha1")
        if isinstance(sha1, str) and sha1:
            by_hash.setdefault(sha1, []).append(item)

    for sha1, items in by_hash.items():
        if len(items) < 2:
            continue
        target_names = sorted(str(item.get("target")) for item in items)
        failure = (
            f"duplicate screenshot sha1 {sha1} shared by targets "
            + ", ".join(target_names)
        )
        for item in items:
            visual = item.setdefault("visual", {})
            visual.setdefault("failures", []).append(failure)
            visual["ok"] = False
            item.setdefault("visual_failures", []).append(failure)
            item["visual_ok"] = False


def analyze_run(
    targets: list[LandingVisualTarget],
    events_path: Path,
    *,
    probe_port: int = 1,
) -> list[dict[str, Any]]:
    events = load_events(events_path)
    report: list[dict[str, Any]] = []
    for target in targets:
        request_action_id = target.screenshot_action_id or f"screenshot_{target.name}"
        shot_request_event = event_for_action(
            events,
            kind="screenshot.requested",
            action_id=request_action_id,
            path=target.screenshot_path,
        )
        shot_saved_event = None
        if shot_request_event is not None:
            shot_saved_event = saved_screenshot_event(
                events,
                action_id=request_action_id,
                path=target.screenshot_path,
                request_frame=int(shot_request_event["frame"]),
            )

        state_event = None
        platform_event = None
        teleport_event = None
        match_state_frame = None
        expected_x = target.x
        expected_surface_y = target.surface_y
        expected_floor = target.expected_floor
        if shot_request_event is not None and shot_saved_event is not None:
            shot_frame = int(shot_request_event["frame"])
            teleport_event = latest_fighter_teleport_for_target(
                events,
                target=target,
                frame=shot_frame,
                port=probe_port,
            )
            teleport_frame = event_frame(teleport_event) if teleport_event else None
            match_state_frame = nearest_match_state_frame(
                events,
                frame=shot_frame,
                scene_key=target.scene_key,
            )
            state_event, state_platform_event = best_player_and_platform_state_for_target(
                events,
                target=target,
                frame=shot_frame,
                port=probe_port,
                min_frame=teleport_frame,
            )
            platform_event = state_platform_event or best_stage_platform_state_for_target(
                events, target=target, frame=shot_frame
            )
            center_x, center_y = platform_center_from_event(platform_event)
            if center_x is not None:
                expected_x = center_x
            if center_y is not None:
                expected_surface_y = center_y
            platform_line_id = event_payload(platform_event or {}).get("line_id")
            if isinstance(platform_line_id, int) and not isinstance(platform_line_id, bool):
                expected_floor = platform_line_id

        payload = event_payload(state_event or {})
        position = payload.get("position", {})
        if not isinstance(position, dict):
            position = {}
        floor_index = payload.get("floor_index")
        floor_flags = payload.get("floor_flags")
        floor_material = payload.get("floor_material")
        floor_custom_traction = payload.get("floor_custom_traction")
        ground_key = payload.get("ground_or_air_key")
        x = position.get("x")
        y = position.get("y")
        manifest_line_matches = (
            not target.manifest_line_ids
            or (
                isinstance(floor_index, int)
                and floor_index in target.manifest_line_ids
            )
        )
        x_ok = (
            isinstance(x, (int, float))
            and not isinstance(x, bool)
            and abs(float(x) - expected_x) <= target.x_tolerance
        )
        if target.expect_grounded:
            floor_matches = (
                floor_index == expected_floor
                if expected_floor is not None
                else isinstance(floor_index, int) and floor_index >= 0
            )
            material_matches = (
                target.expected_material is None
                or floor_material == target.expected_material
            )
            traction_matches = (
                target.expected_custom_traction is None
                or (
                    isinstance(floor_custom_traction, (int, float))
                    and not isinstance(floor_custom_traction, bool)
                    and abs(float(floor_custom_traction) - target.expected_custom_traction)
                    <= 0.005
                )
            )
            telemetry_ok = (
                shot_request_event is not None
                and shot_saved_event is not None
                and match_state_frame is not None
                and teleport_event is not None
                and state_event is not None
                and ground_key == "ground"
                and floor_matches
                and material_matches
                and traction_matches
                and manifest_line_matches
                and x_ok
                and y is not None
                and isinstance(y, (int, float))
                and not isinstance(y, bool)
                and y > -80
            )
        else:
            telemetry_ok = (
                shot_request_event is not None
                and shot_saved_event is not None
                and match_state_frame is not None
                and teleport_event is not None
                and state_event is not None
                and ground_key != "ground"
                and x_ok
                and y is not None
                and isinstance(y, (int, float))
                and not isinstance(y, bool)
                and y > -190
            )
        visual = analyze_screenshot_visual(
            target.screenshot_path,
            require_training_hud=target.require_training_hud,
        )
        visible_support = analyze_visible_support(
            target.screenshot_path,
            crop=target.support_crop,
            expected_rgb=target.support_expected_rgb,
            color_tolerance=target.support_color_tolerance,
            min_color_ratio=target.support_min_color_ratio,
            required=target.require_visible_support,
        )
        if target.require_visible_support and not bool(visible_support.get("ok")):
            visual["ok"] = False
            visual.setdefault("failures", []).extend(
                f"visible support: {failure}"
                for failure in visible_support.get("failures", [])
            )
        visual_failures = list(visual.get("failures", []))
        report.append(
            {
                "target": target.name,
                "scene_key": target.scene_key,
                "surface_id": target.surface_id,
                "block_type": target.block_type,
                "probe_x": target.x,
                "probe_surface_y": target.surface_y,
                "x_tolerance": target.x_tolerance,
                "expected_x": expected_x,
                "expected_surface_y": expected_surface_y,
                "motion_index": target.motion_index,
                "platform_frame": event_frame(platform_event) if platform_event else None,
                "expect_grounded": target.expect_grounded,
                "expected_floor": expected_floor,
                "static_expected_floor": target.expected_floor,
                "manifest_line_ids": list(target.manifest_line_ids),
                "manifest_line_matches": manifest_line_matches,
                "screenshot": str(target.screenshot_path),
                "screenshot_action_id": request_action_id,
                "teleport_action_id": (
                    target.teleport_action_id or f"teleport_{target.name}"
                ),
                "probe_port": probe_port,
                "screenshot_frame": event_frame(shot_request_event)
                if shot_request_event
                else None,
                "screenshot_request_frame": event_frame(shot_request_event)
                if shot_request_event
                else None,
                "screenshot_saved_frame": event_frame(shot_saved_event)
                if shot_saved_event
                else None,
                "matched_match_state_frame": match_state_frame,
                "teleport_frame": event_frame(teleport_event) if teleport_event else None,
                "nearest_player_frame": event_frame(state_event) if state_event else None,
                "player_frame_delta": (
                    event_frame(state_event) - event_frame(shot_request_event)
                    if state_event is not None
                    and shot_request_event is not None
                    and event_frame(state_event) is not None
                    and event_frame(shot_request_event) is not None
                    else None
                ),
                "player_x": position.get("x"),
                "player_y": y,
                "ground_or_air": ground_key,
                "floor_index": floor_index,
                "floor_flags": floor_flags,
                "floor_material": floor_material,
                "floor_custom_traction": floor_custom_traction,
                "expected_material": target.expected_material,
                "expected_custom_traction": target.expected_custom_traction,
                "telemetry_ok": telemetry_ok,
                "visual": visual,
                "visible_support": visible_support,
                "visible_support_ok": bool(visible_support.get("ok")),
                "visual_ok": bool(visual.get("ok")),
                "visual_failures": visual_failures,
            }
        )
    apply_duplicate_visual_checks(report)
    return report
