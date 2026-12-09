#!/usr/bin/env -S uv run python
"""Verify custom stage-select screenshots with pixel-level checks."""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageChops, ImageDraw, ImageStat

try:
    from tools import build_decomp_iso, build_stage_iso, custom_sss_layout
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import build_decomp_iso
    import build_stage_iso
    import custom_sss_layout


DEFAULT_IMAGE = Path(".runtime/artifacts/custom_sss_stage_select_stable.png")
DEFAULT_SUMMARY = Path(".runtime/artifacts/stage_builder_package_6_stage_select.summary.json")
DEFAULT_REPORT = Path(".runtime/artifacts/custom_sss_visual_report.json")
IMAGE_WIDTH = 640
LOGICAL_IMAGE_HEIGHT = 480.0
MIN_IMAGE_HEIGHT = 480
TILE_PRESENT_THRESHOLD = 0.42
HIDDEN_TILE_THRESHOLD = 0.95
LABEL_BRIGHT_THRESHOLD = 0.02
LABEL_SOFT_THRESHOLD = 0.035
LABEL_SOFT_MIN_PIXELS = 24
SELECTOR_RED_MIN_PIXELS = 80
SELECTOR_OUTER_RED_MIN_PIXELS = 45
TILE_BBOX_CENTER_TOLERANCE = 14.0
TILE_BBOX_MIN_WIDTH = 44
TILE_BBOX_MIN_HEIGHT = 30
SELECTOR_BBOX_CENTER_X_TOLERANCE = 30.0
SELECTOR_BBOX_CENTER_Y_TOLERANCE = 10.0
SELECTOR_BBOX_MIN_WIDTH = 50
SELECTOR_BBOX_MIN_HEIGHT = 45
SELECTOR_EDGE_BAND_PIXELS = 8
SELECTOR_EDGE_MIN_PIXELS = 20
SELECTOR_EDGE_MIN_FRACTION = 0.05
SELECTOR_INTERIOR_MAX_RED_FRACTION = 0.18
SELECTED_TILE_RED_FILL_MIN_FRACTION = 0.24
SELECTED_THUMBNAIL_BORDER_IGNORE_PIXELS = 10
SELECTED_THUMBNAIL_CURSOR_IGNORE_RECT = (18, 10, 47, 36)
THUMBNAIL_WIDTH = 64
THUMBNAIL_HEIGHT = 56
THUMBNAIL_MATCH_MAX_MAE = 48.0
THUMBNAIL_MATCH_MAX_RMSE = 72.0
SELECTED_THUMBNAIL_MATCH_MAX_MAE = 52.0
SELECTED_THUMBNAIL_MATCH_MAX_RMSE = 72.0
SELECTED_THUMBNAIL_MIN_COMPARED_PIXELS = 96
SELECTED_THUMBNAIL_MIN_COMPARED_FRACTION = 0.03
THUMBNAIL_DETAILED_EXPECTED_MIN_COLORS = 16
THUMBNAIL_DETAILED_OBSERVED_MIN_COLORS = 10
THUMBNAIL_FLAT_DOMINANT_FRACTION = 0.82
THUMBNAIL_FLAT_MAX_COLORS = 4
CUSTOM_STAGE_SSS_NAME_LENGTH = 24


@dataclass(frozen=True)
class ExpectedSssSlot:
    slot_index: int
    package_entry: int | None = None
    source_kind: str = "custom"
    name: str = ""
    color: tuple[int, int, int, int] | None = None
    style: int | None = None
    thumbnail_path: Path | None = None
    thumbnail_sha1: str | None = None
    thumbnail_present: bool | None = None
    icon: str = ""
    custom_dat_path: str | None = None
    stage_select_load_id: int | None = None
    runtime_stage_id: int | None = None
    physical_stage_id: int | None = None


def _rgb_distance(a: tuple[float, float, float], b: tuple[int, int, int]) -> float:
    return math.sqrt(sum((float(a[index]) - float(b[index])) ** 2 for index in range(3)))


def _is_tile_pixel(rgb: tuple[int, int, int]) -> bool:
    highest = max(rgb)
    lowest = min(rgb)
    return (highest > 55 and highest - lowest > 25) or highest > 105


def _is_label_pixel(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return max(rgb) > 150 and r + g + b > 360


def _is_soft_label_pixel(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return (
        max(rgb) > 95
        and r + g + b > 220
        and abs(int(r) - int(g)) < 75
        and abs(int(g) - int(b)) < 75
    )


def _is_selector_red(rgb: tuple[int, int, int]) -> bool:
    r, g, b = rgb
    return r > 100 and g < 105 and b < 105 and r > g * 1.35 and r > b * 1.35


def _is_selected_thumbnail_overlay_pixel(rgb: tuple[int, int, int]) -> bool:
    # The geometric masks cover the hand cursor and selection pulse. Only mask
    # residual red selector pixels here; bright stage artwork must remain part
    # of the comparison.
    return _is_selector_red(rgb)


def _image_y_scale(image: Image.Image) -> float:
    return image.height / LOGICAL_IMAGE_HEIGHT


def _logical_rect_bounds(
    image: Image.Image,
    rect: custom_sss_layout.Rect,
) -> tuple[int, int, int, int]:
    scale_y = _image_y_scale(image)
    scaled = custom_sss_layout.Rect(
        rect.left,
        rect.top * scale_y,
        rect.right,
        rect.bottom * scale_y,
    )
    return scaled.as_int_bounds(width=image.width, height=image.height)


def _logical_point(image: Image.Image, x: float, y: float) -> tuple[float, float]:
    return x, y * _image_y_scale(image)


def _rect_pixels(image: Image.Image, rect: custom_sss_layout.Rect):
    left, top, right, bottom = _logical_rect_bounds(image, rect)
    for y in range(top, bottom):
        for x in range(left, right):
            yield x, y, image.getpixel((x, y))


def _pixel_rect_pixels(image: Image.Image, rect: custom_sss_layout.Rect):
    left, top, right, bottom = rect.as_int_bounds(width=image.width, height=image.height)
    for y in range(top, bottom):
        for x in range(left, right):
            yield x, y, image.getpixel((x, y))


def _fraction(
    image: Image.Image,
    rect: custom_sss_layout.Rect,
    predicate: Callable[[tuple[int, int, int]], bool],
) -> float:
    total = 0
    matched = 0
    for _, _, rgb in _rect_pixels(image, rect):
        total += 1
        if predicate(rgb):
            matched += 1
    return 0.0 if total == 0 else matched / total


def _pixel_count(
    image: Image.Image,
    rect: custom_sss_layout.Rect,
    predicate: Callable[[tuple[int, int, int]], bool],
) -> int:
    return sum(1 for _, _, rgb in _rect_pixels(image, rect) if predicate(rgb))


def _mean_rgb(image: Image.Image, rect: custom_sss_layout.Rect) -> tuple[float, float, float]:
    total = 0
    sums = [0, 0, 0]
    for _, _, rgb in _rect_pixels(image, rect):
        total += 1
        for index in range(3):
            sums[index] += int(rgb[index])
    if total == 0:
        return 0.0, 0.0, 0.0
    return tuple(value / total for value in sums)


def _label_report(image: Image.Image, rect: custom_sss_layout.Rect) -> dict[str, Any]:
    total = 0
    bright = 0
    soft = 0
    for _, _, rgb in _rect_pixels(image, rect):
        total += 1
        if _is_label_pixel(rgb):
            bright += 1
        if _is_soft_label_pixel(rgb):
            soft += 1
    bright_fraction = 0.0 if total == 0 else bright / total
    soft_fraction = 0.0 if total == 0 else soft / total
    return {
        "bright_pixels": bright,
        "bright_fraction": bright_fraction,
        "soft_pixels": soft,
        "soft_fraction": soft_fraction,
        "total_pixels": total,
        "rect": list(_logical_rect_bounds(image, rect)),
        "ok": bright_fraction >= LABEL_BRIGHT_THRESHOLD
        or (
            soft >= LABEL_SOFT_MIN_PIXELS
            and soft_fraction >= LABEL_SOFT_THRESHOLD
        ),
    }


def _mask_bbox(
    image: Image.Image,
    rect: custom_sss_layout.Rect,
    predicate: Callable[[tuple[int, int, int]], bool],
) -> tuple[int, int, int, int] | None:
    points: list[tuple[int, int]] = []
    for x, y, rgb in _rect_pixels(image, rect):
        if predicate(rgb):
            points.append((x, y))
    if not points:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def _bbox_center(bbox: tuple[int, int, int, int]) -> tuple[float, float]:
    return (bbox[0] + bbox[2]) * 0.5, (bbox[1] + bbox[3]) * 0.5


def _bbox_size(bbox: tuple[int, int, int, int]) -> tuple[int, int]:
    return bbox[2] - bbox[0] + 1, bbox[3] - bbox[1] + 1


def _bbox_intersection_fraction(
    a: tuple[int, int, int, int] | None,
    b: tuple[int, int, int, int] | None,
) -> float:
    if a is None or b is None:
        return 0.0
    left = max(a[0], b[0])
    top = max(a[1], b[1])
    right = min(a[2], b[2])
    bottom = min(a[3], b[3])
    if left > right or top > bottom:
        return 0.0
    intersection = (right - left + 1) * (bottom - top + 1)
    width_a, height_a = _bbox_size(a)
    width_b, height_b = _bbox_size(b)
    smaller_area = min(width_a * height_a, width_b * height_b)
    if smaller_area <= 0:
        return 0.0
    return intersection / smaller_area


def _rects_intersect(
    a: custom_sss_layout.Rect,
    b: custom_sss_layout.Rect,
) -> bool:
    return not (
        a.right <= b.left
        or a.left >= b.right
        or a.bottom <= b.top
        or a.top >= b.bottom
    )


def _thumbnail_content_rect(slot_index: int) -> custom_sss_layout.Rect:
    return custom_sss_layout.thumbnail_content_rect(slot_index)


def _thumbnail_label_background_rect(slot_index: int, image_height: int) -> custom_sss_layout.Rect:
    return custom_sss_layout.thumbnail_name_rect(slot_index)


def _thumbnail_label_text_rect(slot_index: int, image_height: int) -> custom_sss_layout.Rect:
    return custom_sss_layout.thumbnail_name_rect(slot_index)


def _thumbnail_label_text_rects(
    slot_index: int,
    image_height: int,
) -> list[custom_sss_layout.Rect]:
    # SIS text drawn on thumbnail-backed tiles is visually anchored inside the
    # tile even though the backing text object lives above it.  Accept the
    # legacy backing rect and the observed in-tile text regions so the verifier
    # checks the text players see, not the invisible object origin.
    candidates = [
        custom_sss_layout.thumbnail_name_rect(slot_index),
        custom_sss_layout.normal_name_rect(slot_index),
        custom_sss_layout.thumbnail_menu_name_rect(slot_index),
        custom_sss_layout.compact_name_rect(slot_index),
    ]
    seen: set[tuple[float, float, float, float]] = set()
    unique: list[custom_sss_layout.Rect] = []
    for rect in candidates:
        key = (rect.left, rect.top, rect.right, rect.bottom)
        if key in seen:
            continue
        seen.add(key)
        unique.append(rect)
    return unique


def _best_label_report(
    image: Image.Image,
    rects: list[custom_sss_layout.Rect],
) -> dict[str, Any]:
    reports = [_label_report(image, rect) for rect in rects]
    if not reports:
        return _label_report(image, custom_sss_layout.Rect(0.0, 0.0, 0.0, 0.0))
    best = max(
        reports,
        key=lambda report: (
            bool(report["ok"]),
            report["bright_pixels"],
            report["soft_pixels"],
        ),
    )
    best["candidate_rects"] = [report["rect"] for report in reports]
    return best


def _thumbnail_label_ignored_rects(
    slot_index: int,
    *,
    image_height: int,
) -> list[tuple[int, int, int, int]]:
    content = _thumbnail_content_rect(slot_index)
    ignored: list[tuple[int, int, int, int]] = []
    label_rects = [custom_sss_layout.selected_name_rect()]
    for label_slot in range(custom_sss_layout.CUSTOM_SSS_SLOT_COUNT):
        label_rects.extend(
            (
                _thumbnail_label_background_rect(label_slot, image_height),
                custom_sss_layout.normal_name_rect(label_slot),
            )
        )
    for rect in label_rects:
        label_rect = _relative_intersection(content, rect)
        if label_rect is not None and label_rect not in ignored:
            ignored.append(label_rect)
    return ignored


def _pil_resampling_filter() -> int:
    return getattr(getattr(Image, "Resampling", Image), "LANCZOS")


def _load_resized_thumbnail(path: Path) -> Image.Image:
    with Image.open(path) as source:
        return source.convert("RGB").resize(
            (THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT),
            _pil_resampling_filter(),
        )


def _decode_rgb565(value: int) -> tuple[int, int, int]:
    red5 = (value >> 11) & 0x1F
    green6 = (value >> 5) & 0x3F
    blue5 = value & 0x1F
    return (
        (red5 << 3) | (red5 >> 2),
        (green6 << 2) | (green6 >> 4),
        (blue5 << 3) | (blue5 >> 2),
    )


def _decode_cmpr_tiled(payload: bytes) -> Image.Image:
    expected_size = THUMBNAIL_WIDTH * THUMBNAIL_HEIGHT // 2
    if len(payload) != expected_size:
        raise ValueError(f"CMPR payload is {len(payload)} bytes; expected {expected_size}")

    image = Image.new("RGB", (THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT))
    pixels = image.load()
    offset = 0
    for tile_y in range(0, THUMBNAIL_HEIGHT, 8):
        for tile_x in range(0, THUMBNAIL_WIDTH, 8):
            for subblock_y, subblock_x in ((0, 0), (0, 4), (4, 0), (4, 4)):
                color0 = (payload[offset] << 8) | payload[offset + 1]
                color1 = (payload[offset + 2] << 8) | payload[offset + 3]
                decoded0 = _decode_rgb565(color0)
                decoded1 = _decode_rgb565(color1)
                if color0 > color1:
                    palette = (
                        decoded0,
                        decoded1,
                        tuple(
                            (decoded1[channel] * 3 + decoded0[channel] * 5) >> 3
                            for channel in range(3)
                        ),
                        tuple(
                            (decoded0[channel] * 3 + decoded1[channel] * 5) >> 3
                            for channel in range(3)
                        ),
                    )
                else:
                    midpoint = tuple(
                        (decoded0[channel] + decoded1[channel]) // 2
                        for channel in range(3)
                    )
                    palette = (decoded0, decoded1, midpoint, midpoint)
                for row in range(4):
                    packed = payload[offset + 4 + row]
                    for column in range(4):
                        palette_index = (packed >> (6 - column * 2)) & 0x03
                        pixels[
                            tile_x + subblock_x + column,
                            tile_y + subblock_y + row,
                        ] = palette[palette_index]
                offset += 8
    return image


def _load_runtime_thumbnail_image(path: Path) -> tuple[Image.Image, str]:
    payload = build_stage_iso.encode_thumbnail_cmpr(
        path,
        width=THUMBNAIL_WIDTH,
        height=THUMBNAIL_HEIGHT,
    )
    return _decode_cmpr_tiled(payload), build_decomp_iso.sha1_bytes(payload)


def _crop_thumbnail_content(image: Image.Image, slot_index: int) -> Image.Image:
    rect = _thumbnail_content_rect(slot_index)
    crop = image.crop(_logical_rect_bounds(image, rect))
    if crop.size != (THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT):
        crop = crop.resize((THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT), _pil_resampling_filter())
    return crop.convert("RGB")


def _thumbnail_registration_candidates(
    image: Image.Image,
    slot_index: int,
) -> list[tuple[int, int, int, int]]:
    left, top, right, bottom = _logical_rect_bounds(
        image,
        _thumbnail_content_rect(slot_index),
    )
    base_width = right - left
    base_height = bottom - top
    widths = sorted({max(1, base_width + delta) for delta in (-4, 0, 4, 8)})
    heights = sorted({max(1, base_height + delta) for delta in (-2, 0, 2)})
    return [
        (x, y, x + width, y + height)
        for x in range(left - 16, left + 5, 2)
        for y in range(top - 4, top + 5, 2)
        for width in widths
        for height in heights
        if x >= 0 and y >= 0 and x + width <= image.width and y + height <= image.height
    ]


def _registered_thumbnail_content(
    image: Image.Image,
    slot_index: int,
    expected: Image.Image,
    *,
    selected: bool,
) -> tuple[Image.Image, dict[str, Any]]:
    nominal_bounds = _logical_rect_bounds(image, _thumbnail_content_rect(slot_index))
    if selected:
        candidates = [nominal_bounds]
    else:
        candidates = _thumbnail_registration_candidates(image, slot_index)

    best_crop: Image.Image | None = None
    best_bounds = nominal_bounds
    best_score: tuple[float, float] | None = None
    for bounds in candidates:
        crop = image.crop(bounds).resize(
            (THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT),
            _pil_resampling_filter(),
        ).convert("RGB")
        statistics = ImageStat.Stat(ImageChops.difference(crop, expected))
        mae = sum(statistics.mean) / 3.0
        rmse = math.sqrt(sum(value * value for value in statistics.rms) / 3.0)
        score = (mae, rmse)
        if best_score is None or score < best_score:
            best_crop = crop
            best_bounds = bounds
            best_score = score

    assert best_crop is not None
    return best_crop, {
        "nominal_bounds": list(nominal_bounds),
        "resolved_bounds": list(best_bounds),
        "offset": [
            best_bounds[0] - nominal_bounds[0],
            best_bounds[1] - nominal_bounds[1],
        ],
        "size_delta": [
            (best_bounds[2] - best_bounds[0]) - (nominal_bounds[2] - nominal_bounds[0]),
            (best_bounds[3] - best_bounds[1]) - (nominal_bounds[3] - nominal_bounds[1]),
        ],
        "candidate_count": len(candidates),
    }


def _relative_intersection(
    outer: custom_sss_layout.Rect,
    inner: custom_sss_layout.Rect,
) -> tuple[int, int, int, int] | None:
    left = max(outer.left, inner.left)
    top = max(outer.top, inner.top)
    right = min(outer.right, inner.right)
    bottom = min(outer.bottom, inner.bottom)
    if left >= right or top >= bottom:
        return None
    return (
        int(left - outer.left),
        int(top - outer.top),
        int(right - outer.left),
        int(bottom - outer.top),
    )


def _thumbnail_ignored_rects(
    slot_index: int,
    *,
    selected: bool,
    image_height: int,
) -> list[tuple[int, int, int, int]]:
    ignored: list[tuple[int, int, int, int]] = _thumbnail_label_ignored_rects(
        slot_index,
        image_height=image_height,
    )
    if selected:
        band = SELECTED_THUMBNAIL_BORDER_IGNORE_PIXELS
        selector_bands = (
            (0, 0, THUMBNAIL_WIDTH, band),
            (0, THUMBNAIL_HEIGHT - band, THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT),
            (0, 0, band, THUMBNAIL_HEIGHT),
            (THUMBNAIL_WIDTH - band, 0, THUMBNAIL_WIDTH, THUMBNAIL_HEIGHT),
            SELECTED_THUMBNAIL_CURSOR_IGNORE_RECT,
        )
        ignored.extend(selector_bands)
    return ignored


def _point_in_rects(x: int, y: int, rects: list[tuple[int, int, int, int]]) -> bool:
    for left, top, right, bottom in rects:
        if left <= x < right and top <= y < bottom:
            return True
    return False


def _image_difference(
    observed: Image.Image,
    expected: Image.Image,
    *,
    ignored_rects: list[tuple[int, int, int, int]] | None = None,
    ignored_observed_pixel: Callable[[tuple[int, int, int]], bool] | None = None,
) -> dict[str, float]:
    if observed.size != expected.size:
        return {"mae": float("inf"), "rmse": float("inf"), "compared_pixels": 0}

    absolute_error = 0.0
    squared_error = 0.0
    channels = 0
    compared_pixels = 0
    ignored_rects = ignored_rects or []
    observed_pixels = observed.load()
    expected_pixels = expected.load()
    width, height = observed.size
    for y in range(height):
        for x in range(width):
            if _point_in_rects(x, y, ignored_rects):
                continue
            observed_rgb = observed_pixels[x, y]
            if ignored_observed_pixel is not None and ignored_observed_pixel(observed_rgb):
                continue
            expected_rgb = expected_pixels[x, y]
            compared_pixels += 1
            for index in range(3):
                delta = float(observed_rgb[index]) - float(expected_rgb[index])
                absolute_error += abs(delta)
                squared_error += delta * delta
                channels += 1
    if channels == 0:
        return {"mae": float("inf"), "rmse": float("inf"), "compared_pixels": 0}
    return {
        "mae": absolute_error / channels,
        "rmse": math.sqrt(squared_error / channels),
        "compared_pixels": compared_pixels,
    }


def _image_pixels(image: Image.Image) -> list[tuple[int, int, int]]:
    get_flattened_data = getattr(image, "get_flattened_data", None)
    if callable(get_flattened_data):
        return list(get_flattened_data())
    return list(image.getdata())


def _image_detail(image: Image.Image) -> dict[str, float | int]:
    pixels = _image_pixels(image)
    if not pixels:
        return {
            "coarse_color_count": 0,
            "dominant_color_fraction": 1.0,
            "stddev": 0.0,
            "edge_fraction": 0.0,
        }

    coarse_counts: dict[tuple[int, int, int], int] = {}
    gray_values: list[float] = []
    for r, g, b in pixels:
        coarse = (r // 32, g // 32, b // 32)
        coarse_counts[coarse] = coarse_counts.get(coarse, 0) + 1
        gray_values.append((float(r) + float(g) + float(b)) / 3.0)

    mean = sum(gray_values) / len(gray_values)
    variance = sum((value - mean) ** 2 for value in gray_values) / len(gray_values)

    edge_total = 0
    edge_count = 0
    width, height = image.size
    pixels_2d = image.load()
    for y in range(height):
        for x in range(width):
            current = pixels_2d[x, y]
            if x + 1 < width:
                edge_total += 1
                right = pixels_2d[x + 1, y]
                if sum(abs(int(current[index]) - int(right[index])) for index in range(3)) / 3.0 > 20.0:
                    edge_count += 1
            if y + 1 < height:
                edge_total += 1
                down = pixels_2d[x, y + 1]
                if sum(abs(int(current[index]) - int(down[index])) for index in range(3)) / 3.0 > 20.0:
                    edge_count += 1

    return {
        "coarse_color_count": len(coarse_counts),
        "dominant_color_fraction": max(coarse_counts.values()) / len(pixels),
        "stddev": math.sqrt(variance),
        "edge_fraction": 0.0 if edge_total == 0 else edge_count / edge_total,
    }


def _thumbnail_placeholder_like(
    observed_detail: dict[str, float | int],
    expected_detail: dict[str, float | int],
) -> bool:
    observed_colors = int(observed_detail["coarse_color_count"])
    expected_colors = int(expected_detail["coarse_color_count"])
    dominant = float(observed_detail["dominant_color_fraction"])

    if observed_colors <= THUMBNAIL_FLAT_MAX_COLORS and dominant >= THUMBNAIL_FLAT_DOMINANT_FRACTION:
        return True
    if (
        expected_colors >= THUMBNAIL_DETAILED_EXPECTED_MIN_COLORS
        and observed_colors < THUMBNAIL_DETAILED_OBSERVED_MIN_COLORS
    ):
        return True
    return False


def _thumbnail_match_report(
    image: Image.Image,
    slot_index: int,
    thumbnail_path: Path,
    *,
    thumbnail_sha1: str | None = None,
    selected: bool = False,
    require_exact_content: bool = False,
) -> dict[str, Any]:
    resolved = thumbnail_path.expanduser().resolve()
    report: dict[str, Any] = {
        "expected_path": str(resolved),
        "expected_sha1": thumbnail_sha1,
        "expected_file": file_provenance(resolved),
        "ok": False,
        "failures": [],
        "encoded_sha1": None,
        "mae": None,
        "rmse": None,
        "observed_detail": None,
        "expected_detail": None,
        "placeholder_like": None,
        "exact_match_ok": None,
        "require_exact_content": require_exact_content,
        "ignored_rects": [],
        "selected_overlay_ignored": selected,
        "registration": None,
        "content_rect": _thumbnail_content_rect(slot_index).as_int_bounds(
            width=image.width,
            height=image.height,
        ),
    }
    failures: list[str] = report["failures"]
    if not resolved.is_file():
        failures.append(f"expected thumbnail file does not exist: {resolved}")
        return report

    try:
        expected, encoded_sha1 = _load_runtime_thumbnail_image(resolved)
    except Exception as exc:  # noqa: BLE001 - report the image path context.
        failures.append(f"expected thumbnail image could not be encoded: {exc}")
        return report

    report["encoded_sha1"] = encoded_sha1
    if thumbnail_sha1 is not None and encoded_sha1 != thumbnail_sha1:
        failures.append(
            "thumbnail encoded payload SHA-1 differs from package summary "
            f"({encoded_sha1} != {thumbnail_sha1})"
        )

    observed, registration = _registered_thumbnail_content(
        image,
        slot_index,
        expected,
        selected=selected,
    )
    ignored_rects = _thumbnail_ignored_rects(
        slot_index,
        selected=selected,
        image_height=image.height,
    )
    difference = _image_difference(
        observed,
        expected,
        ignored_rects=ignored_rects,
        ignored_observed_pixel=_is_selected_thumbnail_overlay_pixel if selected else None,
    )
    nominal_observed = _crop_thumbnail_content(image, slot_index)
    observed_detail = _image_detail(nominal_observed)
    registered_observed_detail = _image_detail(observed)
    expected_detail = _image_detail(expected)
    placeholder_like = _thumbnail_placeholder_like(observed_detail, expected_detail)

    report.update(
        {
            "mae": round(difference["mae"], 2),
            "rmse": round(difference["rmse"], 2),
            "compared_pixels": int(difference["compared_pixels"]),
            "observed_detail": observed_detail,
            "registered_observed_detail": registered_observed_detail,
            "expected_detail": expected_detail,
            "placeholder_like": placeholder_like,
            "ignored_rects": ignored_rects,
            "selected_overlay_ignored": selected and bool(ignored_rects),
            "registration": registration,
        }
    )

    max_mae = SELECTED_THUMBNAIL_MATCH_MAX_MAE if selected else THUMBNAIL_MATCH_MAX_MAE
    max_rmse = SELECTED_THUMBNAIL_MATCH_MAX_RMSE if selected else THUMBNAIL_MATCH_MAX_RMSE
    report["max_mae"] = max_mae
    report["max_rmse"] = max_rmse
    if difference["mae"] > max_mae or difference["rmse"] > max_rmse:
        report["exact_match_ok"] = False
        report.setdefault("exact_match_failures", []).append(
            "thumbnail content differs from expected image "
            f"(mae {difference['mae']:.1f}, rmse {difference['rmse']:.1f})"
        )
        if require_exact_content:
            failures.extend(report["exact_match_failures"])
    else:
        report["exact_match_ok"] = True
    if selected and difference["compared_pixels"] < SELECTED_THUMBNAIL_MIN_COMPARED_PIXELS:
        failures.append(
            "selected thumbnail overlay leaves too little artwork to compare "
            f"({int(difference['compared_pixels'])} pixels)"
        )
    selected_min_fraction_pixels = int(
        THUMBNAIL_WIDTH * THUMBNAIL_HEIGHT * SELECTED_THUMBNAIL_MIN_COMPARED_FRACTION
    )
    if selected and difference["compared_pixels"] < selected_min_fraction_pixels:
        failures.append(
            "selected thumbnail overlay leaves too little artwork fraction to compare "
            f"({int(difference['compared_pixels'])} pixels, minimum {selected_min_fraction_pixels})"
        )
    if placeholder_like:
        failures.append("thumbnail crop looks like a flat or letter-only placeholder")

    report["ok"] = not failures
    return report


def _tile_bbox_ok(
    image: Image.Image,
    slot_index: int,
    bbox: tuple[int, int, int, int] | None,
) -> bool:
    if bbox is None:
        return False
    width, height = _bbox_size(bbox)
    expected_rect = custom_sss_layout.tile_rect(slot_index)
    min_width = min(TILE_BBOX_MIN_WIDTH, max(1, int(expected_rect.width) - 2))
    min_height = min(TILE_BBOX_MIN_HEIGHT, max(1, int(expected_rect.height) - 2))
    if width < min_width or height < min_height:
        return False
    expected_x, expected_y = _logical_point(image, *expected_rect.center)
    observed_x, observed_y = _bbox_center(bbox)
    return (
        abs(observed_x - expected_x) <= TILE_BBOX_CENTER_TOLERANCE
        and abs(observed_y - expected_y) <= TILE_BBOX_CENTER_TOLERANCE
    )


def _selector_bbox_ok(
    image: Image.Image,
    slot_index: int,
    bbox: tuple[int, int, int, int] | None,
) -> bool:
    if bbox is None:
        return False
    width, height = _bbox_size(bbox)
    if width < SELECTOR_BBOX_MIN_WIDTH or height < SELECTOR_BBOX_MIN_HEIGHT:
        return False
    expected_x, expected_y = _logical_point(
        image,
        *custom_sss_layout.selector_screen_center(slot_index),
    )
    observed_x, observed_y = _bbox_center(bbox)
    return (
        abs(observed_x - expected_x) <= SELECTOR_BBOX_CENTER_X_TOLERANCE
        and abs(observed_y - expected_y) <= SELECTOR_BBOX_CENTER_Y_TOLERANCE
    )


def _red_counts(
    image: Image.Image,
    slot_index: int,
) -> tuple[int, int, tuple[int, int, int, int] | None]:
    selector_rect = custom_sss_layout.hover_rect(slot_index).expand(4.0)
    tile_rect = custom_sss_layout.tile_rect(slot_index)
    tile_left, tile_top, tile_right, tile_bottom = _logical_rect_bounds(image, tile_rect)
    points: set[tuple[int, int]] = set()
    for x, y, rgb in _rect_pixels(image, selector_rect):
        if _is_selector_red(rgb):
            points.add((x, y))
    if not points:
        return 0, 0, None

    # The selected tile's pulse can break an otherwise continuous outline by a
    # pixel or two. Group nearby red pixels, then evaluate only one coherent
    # component. This prevents red HUD or stage-art pixels in another thumbnail
    # from being assembled into a fake selector-sized bounding box.
    components: list[list[tuple[int, int]]] = []
    while points:
        seed = points.pop()
        pending = [seed]
        component = [seed]
        while pending:
            x, y = pending.pop()
            for dx in range(-2, 3):
                for dy in range(-2, 3):
                    if dx == 0 and dy == 0:
                        continue
                    neighbor = (x + dx, y + dy)
                    if neighbor not in points:
                        continue
                    points.remove(neighbor)
                    pending.append(neighbor)
                    component.append(neighbor)
        components.append(component)

    candidates: list[
        tuple[int, int, tuple[int, int, int, int], list[tuple[int, int]]]
    ] = []
    for component in components:
        xs = [point[0] for point in component]
        ys = [point[1] for point in component]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        width, height = _bbox_size(bbox)
        outer = sum(
            1
            for x, y in component
            if not (tile_left <= x <= tile_right and tile_top <= y <= tile_bottom)
        )
        if (
            len(component) < SELECTOR_RED_MIN_PIXELS
            or outer < SELECTOR_OUTER_RED_MIN_PIXELS
            or (width < 45 and height < 40)
            or not _selector_bbox_ok(image, slot_index, bbox)
        ):
            continue
        candidates.append((len(component), outer, bbox, component))

    if not candidates:
        return 0, 0, None
    total, outer, bbox, _ = max(candidates, key=lambda candidate: candidate[0])
    return total, outer, bbox


def _selector_edge_report(
    image: Image.Image,
    slot_index: int,
    red_bbox: tuple[int, int, int, int] | None,
) -> dict[str, Any]:
    if red_bbox is None:
        left, top, right, bottom = _logical_rect_bounds(
            image,
            custom_sss_layout.hover_rect(slot_index),
        )
    else:
        left, top, right, bottom = red_bbox
    band = SELECTOR_EDGE_BAND_PIXELS
    horizontal_inset = band * 2
    bands = {
        "top": custom_sss_layout.Rect(
            left + horizontal_inset,
            top,
            right - horizontal_inset,
            min(bottom, top + band),
        ),
        "bottom": custom_sss_layout.Rect(
            left + horizontal_inset,
            max(top, bottom - band),
            right - horizontal_inset,
            bottom,
        ),
        "left": custom_sss_layout.Rect(left, top, min(right, left + band), bottom),
        "right": custom_sss_layout.Rect(max(left, right - band), top, right, bottom),
    }
    report: dict[str, Any] = {}
    ok = True
    for name, rect in bands.items():
        total = 0
        red = 0
        for _, _, rgb in _pixel_rect_pixels(image, rect):
            total += 1
            if _is_selector_red(rgb):
                red += 1
        fraction = 0.0 if total == 0 else red / total
        edge_ok = red >= SELECTOR_EDGE_MIN_PIXELS and fraction >= SELECTOR_EDGE_MIN_FRACTION
        ok = ok and edge_ok
        report[name] = {
            "red_pixels": red,
            "total_pixels": total,
            "fraction": fraction,
            "ok": edge_ok,
        }
    vertical_sides_ok = bool(report["left"]["ok"] and report["right"]["ok"])
    horizontal_edge_ok = bool(report["top"]["ok"] or report["bottom"]["ok"])
    return {
        "ok": vertical_sides_ok and horizontal_edge_ok,
        "edges": report,
        "vertical_sides_ok": vertical_sides_ok,
        "horizontal_edge_ok": horizontal_edge_ok,
    }


def _selector_interior_report(image: Image.Image, slot_index: int) -> dict[str, Any]:
    left, top, right, bottom = _logical_rect_bounds(
        image,
        custom_sss_layout.hover_rect(slot_index),
    )
    band = SELECTOR_EDGE_BAND_PIXELS + 3
    rect = custom_sss_layout.Rect(left + band, top + band, right - band, bottom - band)
    total = 0
    red = 0
    for _, _, rgb in _pixel_rect_pixels(image, rect):
        total += 1
        if _is_selector_red(rgb):
            red += 1
    fraction = 0.0 if total == 0 else red / total
    return {
        "red_pixels": red,
        "total_pixels": total,
        "fraction": fraction,
        "max_fraction": SELECTOR_INTERIOR_MAX_RED_FRACTION,
        "ok": fraction <= SELECTOR_INTERIOR_MAX_RED_FRACTION,
    }


def _selector_like_report(
    image: Image.Image,
    slot_index: int,
    *,
    allow_filled: bool = False,
) -> dict[str, Any]:
    total_red, outer_red, red_bbox = _red_counts(image, slot_index)
    edge_report = _selector_edge_report(image, slot_index, red_bbox)
    interior_report = _selector_interior_report(image, slot_index)
    bbox_ok = _selector_bbox_ok(image, slot_index, red_bbox)
    tile_rect = custom_sss_layout.tile_rect(slot_index)
    tile_red_fraction = _fraction(image, tile_rect, _is_selector_red)
    tile_red_bbox = _mask_bbox(image, tile_rect, _is_selector_red)
    filled_ok = (
        allow_filled
        and tile_red_fraction >= SELECTED_TILE_RED_FILL_MIN_FRACTION
        and _tile_bbox_ok(image, slot_index, tile_red_bbox)
    )
    outline_ok = (
        total_red >= SELECTOR_RED_MIN_PIXELS
        and outer_red >= SELECTOR_OUTER_RED_MIN_PIXELS
        and bbox_ok
        and bool(edge_report["ok"])
        and (allow_filled or bool(interior_report["ok"]))
    )
    ok = outline_ok or filled_ok
    return {
        "slot_index": slot_index,
        "ok": ok,
        "outline_ok": outline_ok,
        "filled_ok": filled_ok,
        "red_pixels": total_red,
        "outer_red_pixels": outer_red,
        "red_bbox": red_bbox,
        "red_bbox_ok": bbox_ok,
        "edge_ok": bool(edge_report["ok"]),
        "edges": edge_report["edges"],
        "vertical_sides_ok": bool(edge_report["vertical_sides_ok"]),
        "horizontal_edge_ok": bool(edge_report["horizontal_edge_ok"]),
        "interior_ok": bool(interior_report["ok"]),
        "allow_filled": allow_filled,
        "tile_red_fraction": tile_red_fraction,
        "tile_red_min_fraction": SELECTED_TILE_RED_FILL_MIN_FRACTION,
        "tile_red_bbox": tile_red_bbox,
        "interior": interior_report,
    }


def _selected_name_readout_report(
    image: Image.Image,
    expected_slot: ExpectedSssSlot | None,
    *,
    required: bool = False,
) -> dict[str, Any]:
    rect = custom_sss_layout.selected_name_rect()
    metrics = _label_report(image, rect)
    name = "" if expected_slot is None else expected_slot.name
    checked = required or bool(name.strip())
    return {
        "ok": not checked or bool(metrics["ok"]),
        "checked": checked,
        "name": name,
        "rect": metrics["rect"],
        "bright_fraction": metrics["bright_fraction"],
        "soft_fraction": metrics["soft_fraction"],
        "bright_pixels": metrics["bright_pixels"],
        "soft_pixels": metrics["soft_pixels"],
    }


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


def load_json_or_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_number}: invalid JSON: {exc}") from exc
        if isinstance(value, dict):
            rows.append(value)
    return rows


def _thumbnail_from_stage_summary(
    stage: dict[str, Any],
    *,
    summary_root: Path | None = None,
) -> tuple[Path | None, str | None]:
    raw_thumbnail = stage.get("thumbnail")
    raw_path: str | None = None
    thumbnail_sha1: str | None = None

    if isinstance(raw_thumbnail, str) and raw_thumbnail:
        raw_path = raw_thumbnail
    elif isinstance(raw_thumbnail, dict):
        source_file = raw_thumbnail.get("source_file")
        if isinstance(source_file, dict) and isinstance(source_file.get("path"), str):
            raw_path = source_file["path"]
        elif isinstance(raw_thumbnail.get("path"), str):
            raw_path = raw_thumbnail["path"]

        texture = raw_thumbnail.get("texture")
        if isinstance(texture, dict) and isinstance(texture.get("sha1"), str):
            thumbnail_sha1 = texture["sha1"]

    if raw_path is None:
        for key in ("thumbnail_path", "thumbnailPath"):
            value = stage.get(key)
            if isinstance(value, str) and value:
                raw_path = value
                break

    if raw_path is None:
        return None, thumbnail_sha1

    path = Path(raw_path).expanduser()
    if not path.is_absolute() and summary_root is not None:
        path = summary_root / path
    return path, thumbnail_sha1


def _int_field(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _string_field(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _runtime_fixed_ascii(value: str, field_length: int) -> str:
    return (
        build_stage_iso.encode_fixed_ascii(value, field_length, "")
        .split(b"\x00", 1)[0]
        .decode("ascii")
    )


def _runtime_menu_name(name: str) -> str:
    return _runtime_fixed_ascii(name, CUSTOM_STAGE_SSS_NAME_LENGTH)


def _runtime_menu_icon(icon: str) -> str:
    return _runtime_fixed_ascii(icon, build_stage_iso.CUSTOM_STAGE_SSS_ICON_LENGTH)


def _valid_expected_slot_index(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _expected_slot_validation_failures(expected_slots: list[ExpectedSssSlot]) -> list[str]:
    failures: list[str] = []
    seen_slots: set[int] = set()
    duplicate_slots: set[int] = set()
    for index, slot in enumerate(expected_slots):
        slot_index = slot.slot_index
        if not _valid_expected_slot_index(slot_index):
            failures.append(f"expected slot {index} has invalid slot_index {slot_index!r}")
            continue
        try:
            custom_sss_layout.validate_sss_slot(slot_index)
        except ValueError as exc:
            failures.append(f"expected slot {index}: {exc}")
            continue
        if slot_index in seen_slots:
            duplicate_slots.add(slot_index)
        seen_slots.add(slot_index)
    if duplicate_slots:
        failures.append(
            f"duplicate ExpectedSssSlot.slot_index values: {sorted(duplicate_slots)}"
        )
    return failures


def expected_slots_from_summary(
    summary: dict[str, Any],
    *,
    summary_root: Path | None = None,
    page_index: int = 0,
) -> list[ExpectedSssSlot]:
    if page_index < 0 or page_index >= build_stage_iso.CUSTOM_PACKAGE_PAGE_COUNT:
        raise ValueError(
            "page_index must be in "
            f"0..{build_stage_iso.CUSTOM_PACKAGE_PAGE_COUNT - 1}, got {page_index}"
        )
    stages = summary.get("stages")
    if not isinstance(stages, list):
        raise ValueError("package summary has no stages list")
    expected: list[ExpectedSssSlot] = []
    for index, stage in enumerate(stages):
        if not isinstance(stage, dict):
            raise ValueError(f"package summary stage {index} is not an object")
        slot_index = stage.get("slot_index")
        if not _valid_expected_slot_index(slot_index):
            slot_index = stage.get("index")
        if not _valid_expected_slot_index(slot_index):
            raise ValueError(f"package summary stage {index} has no integer slot_index")
        custom_sss_layout.validate_package_entry(slot_index)
        stage_page, visible_slot_index = custom_sss_layout.package_page_and_slot(slot_index)
        if stage_page != page_index:
            continue
        if any(existing.slot_index == visible_slot_index for existing in expected):
            raise ValueError(f"package summary has duplicate slot_index {slot_index}")
        raw_color = stage.get("menu_color")
        color = None
        if (
            isinstance(raw_color, list)
            and len(raw_color) == 4
            and all(isinstance(value, int) for value in raw_color)
        ):
            color = tuple(raw_color)
        nested_stage = stage.get("stage")
        name = stage.get("menu_name")
        if not isinstance(name, str):
            name = stage.get("name")
        if not isinstance(name, str) and isinstance(nested_stage, dict):
            name = nested_stage.get("name")
        style = stage.get("menu_style")
        thumbnail_path, thumbnail_sha1 = _thumbnail_from_stage_summary(
            stage,
            summary_root=summary_root,
        )
        iso_dat = stage.get("iso_dat")
        custom_dat_path = _string_field(stage.get("custom_dat_path"))
        if custom_dat_path is None and isinstance(iso_dat, dict):
            custom_dat_path = _string_field(iso_dat.get("path"))
        stage_select_load_id = _int_field(stage.get("stage_select_load_id"))
        if stage_select_load_id is None:
            stage_select_load_id = _int_field(stage.get("load_id"))
        expected.append(
            ExpectedSssSlot(
                slot_index=visible_slot_index,
                package_entry=slot_index,
                source_kind="custom",
                name=name if isinstance(name, str) else "",
                color=color,
                style=style if isinstance(style, int) else None,
                thumbnail_path=thumbnail_path,
                thumbnail_sha1=thumbnail_sha1,
                thumbnail_present=thumbnail_path is not None or thumbnail_sha1 is not None,
                icon=stage.get("menu_icon") if isinstance(stage.get("menu_icon"), str) else "",
                custom_dat_path=custom_dat_path,
                stage_select_load_id=stage_select_load_id,
                runtime_stage_id=_int_field(stage.get("runtime_stage_id")),
                physical_stage_id=_int_field(stage.get("physical_stage_id")),
            )
        )

    dol_patch = summary.get("dol_patch")
    original_stages = (
        dol_patch.get("original_tournament_stages")
        if isinstance(dol_patch, dict)
        else None
    )
    if original_stages is not None and not isinstance(original_stages, list):
        raise ValueError("package summary original_tournament_stages is not a list")
    for index, stage in enumerate(original_stages or []):
        if not isinstance(stage, dict):
            raise ValueError(f"package summary original stage {index} is not an object")
        slot_index = stage.get("slot_index")
        if not _valid_expected_slot_index(slot_index):
            raise ValueError(
                f"package summary original stage {index} has no integer slot_index"
            )
        custom_sss_layout.validate_package_entry(slot_index)
        stage_page, visible_slot_index = custom_sss_layout.package_page_and_slot(slot_index)
        if stage_page != page_index:
            continue
        if any(existing.slot_index == visible_slot_index for existing in expected):
            raise ValueError(f"package summary has duplicate slot_index {slot_index}")
        expected.append(
            ExpectedSssSlot(
                slot_index=visible_slot_index,
                package_entry=slot_index,
                source_kind="original",
                name=stage.get("name") if isinstance(stage.get("name"), str) else "",
                thumbnail_sha1=_string_field(stage.get("thumbnail_sha1")),
                thumbnail_present=(
                    stage.get("thumbnail_present")
                    if isinstance(stage.get("thumbnail_present"), bool)
                    else None
                ),
                stage_select_load_id=_int_field(stage.get("load_id")),
                runtime_stage_id=_int_field(stage.get("physical_stage_id")),
                physical_stage_id=_int_field(stage.get("physical_stage_id")),
            )
        )
    return sorted(expected, key=lambda slot: slot.slot_index)


def expected_slots_from_visible_count(visible_count: int) -> list[ExpectedSssSlot]:
    return [
        ExpectedSssSlot(slot_index=slot_index)
        for slot_index in custom_sss_layout.visible_slots_from_count(visible_count)
    ]


def _event_order(event: dict[str, Any]) -> tuple[int, int]:
    frame = event.get("frame")
    seq = event.get("seq")
    return (
        int(frame) if isinstance(frame, int) and not isinstance(frame, bool) else 0,
        int(seq) if isinstance(seq, int) and not isinstance(seq, bool) else 0,
    )


def _menu_metadata_report(
    expected_slots: list[ExpectedSssSlot],
    *,
    require_menu_metadata: bool,
    require_icon_style: bool,
    require_unique_menu_metadata: bool = False,
) -> dict[str, Any]:
    slot_reports: list[dict[str, Any]] = []
    failures: list[str] = []
    menu_names_by_key: dict[str, list[int]] = {}
    menu_icons_by_key: dict[str, list[int]] = {}
    for slot in expected_slots:
        name_ok = bool(slot.name.strip())
        color_ok = slot.color is not None and len(slot.color) == 4
        style_ok = isinstance(slot.style, int)
        icon_ok = bool(slot.icon.strip())
        thumbnail_ok = (
            slot.thumbnail_present is True
            and slot.thumbnail_sha1 is not None
            if slot.source_kind == "original"
            else slot.thumbnail_path is not None and slot.thumbnail_sha1 is not None
        )
        slot_report = {
            "slot_index": slot.slot_index,
            "package_entry": slot.package_entry,
            "source_kind": slot.source_kind,
            "name": slot.name,
            "icon": slot.icon,
            "style": slot.style,
            "color": list(slot.color) if slot.color is not None else None,
            "thumbnail_path": None if slot.thumbnail_path is None else str(slot.thumbnail_path),
            "thumbnail_sha1": slot.thumbnail_sha1,
            "name_ok": name_ok,
            "color_ok": color_ok,
            "style_ok": style_ok,
            "icon_ok": icon_ok,
            "thumbnail_ok": thumbnail_ok,
        }
        slot_reports.append(slot_report)
        if require_menu_metadata:
            if not name_ok:
                failures.append(f"slot {slot.slot_index} has no menu_name metadata")
            if slot.source_kind != "original" and not color_ok:
                failures.append(f"slot {slot.slot_index} has no menu_color metadata")
            if not thumbnail_ok:
                failures.append(f"slot {slot.slot_index} has no thumbnail metadata")
        if require_icon_style and slot.source_kind != "original":
            if not icon_ok:
                failures.append(f"slot {slot.slot_index} has no menu_icon metadata")
            if not style_ok:
                failures.append(f"slot {slot.slot_index} has no menu_style metadata")
        normalized_name = slot.name.strip().casefold()
        if normalized_name:
            menu_names_by_key.setdefault(normalized_name, []).append(slot.slot_index)
        normalized_icon = slot.icon.strip().casefold()
        if normalized_icon:
            menu_icons_by_key.setdefault(normalized_icon, []).append(slot.slot_index)
    duplicate_menu_names = {
        key: slots for key, slots in menu_names_by_key.items() if len(slots) > 1
    }
    duplicate_menu_icons = {
        key: slots for key, slots in menu_icons_by_key.items() if len(slots) > 1
    }
    if require_unique_menu_metadata:
        for normalized, slots in sorted(duplicate_menu_names.items()):
            failures.append(
                f"duplicate menu_name metadata {normalized!r} after normalization on slots {slots}"
            )
        for normalized, slots in sorted(duplicate_menu_icons.items()):
            failures.append(
                f"duplicate menu_icon metadata {normalized!r} after normalization on slots {slots}"
            )
    return {
        "ok": not failures,
        "failures": failures,
        "required": require_menu_metadata,
        "icon_style_required": require_icon_style,
        "unique_required": require_unique_menu_metadata,
        "duplicate_menu_names": duplicate_menu_names,
        "duplicate_menu_icons": duplicate_menu_icons,
        "slots": slot_reports,
    }


def _stage_select_payload_matches(
    payload: dict[str, Any],
    *,
    visible_count: int,
    selected_slot: int | None,
    require_cursor_alignment: bool,
    menu_key: str = "training_sss",
    allow_locked_capture: bool = False,
) -> tuple[bool, list[str]]:
    failures: list[str] = []
    if payload.get("menu_key") != menu_key:
        failures.append(f"menu_key is not {menu_key}")
    locked_capture = (
        allow_locked_capture
        and payload.get("ready") is False
        and payload.get("selection_state") == "locked"
    )
    if payload.get("ready") is not True and not locked_capture:
        failures.append("stage select is not ready")
    if payload.get("custom_stage_visibility_override_enabled") is not True:
        failures.append("custom visibility override is not enabled")
    if payload.get("custom_stage_visible_slot_count") != visible_count:
        failures.append(
            "custom visible slot count "
            f"{payload.get('custom_stage_visible_slot_count')} != {visible_count}"
        )
    if selected_slot is not None and payload.get("slot_index") != selected_slot:
        failures.append(f"slot_index {payload.get('slot_index')} != {selected_slot}")
    if require_cursor_alignment and selected_slot is not None:
        if payload.get("custom_stage_hover_sss_slot") != selected_slot:
            failures.append(
                "custom_stage_hover_sss_slot "
                f"{payload.get('custom_stage_hover_sss_slot')} != {selected_slot}"
            )
    return not failures, failures


def verify_telemetry(
    events: list[dict[str, Any]],
    *,
    visible_count: int,
    selected_slot: int | None = None,
    screenshot_path: Path | None = None,
    require_cursor_alignment: bool = False,
    menu_key: str = "training_sss",
) -> dict[str, Any]:
    menu_label = "Training SSS" if menu_key == "training_sss" else menu_key
    stage_rows: list[dict[str, Any]] = []
    matching_ready_rows: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "stage_select.state":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        stage_rows.append(event)
        row_ok, _ = _stage_select_payload_matches(
            payload,
            visible_count=visible_count,
            selected_slot=selected_slot,
            require_cursor_alignment=require_cursor_alignment,
            menu_key=menu_key,
        )
        if row_ok:
            matching_ready_rows.append(event)

    saved_rows: list[dict[str, Any]] = []
    matching_saved_rows: list[dict[str, Any]] = []
    screenshot_state_rows: list[dict[str, Any]] = []
    screenshot_state_failures: list[str] = []
    if screenshot_path is not None:
        expected_path = str(screenshot_path.expanduser().resolve())
        for event in events:
            if event.get("kind") != "screenshot.saved":
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            raw_path = payload.get("path")
            if isinstance(raw_path, str) and str(Path(raw_path).resolve()) == expected_path:
                saved_rows.append(event)
        requested_rows: list[dict[str, Any]] = []
        for event in events:
            if event.get("kind") != "screenshot.requested":
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            raw_path = payload.get("path")
            if isinstance(raw_path, str) and str(Path(raw_path).resolve()) == expected_path:
                requested_rows.append(event)
        for event in saved_rows:
            saved_order = _event_order(event)
            request_candidates = [
                row for row in requested_rows if _event_order(row) <= saved_order
            ]
            state_bound = _event_order(request_candidates[-1]) if request_candidates else saved_order
            preceding_rows = [
                row for row in stage_rows if _event_order(row) <= state_bound
            ]
            if not preceding_rows:
                screenshot_state_failures.append(
                    f"no custom {menu_label} telemetry row exists before screenshot capture"
                )
                continue
            state_row = preceding_rows[-1]
            screenshot_state_rows.append(state_row)
            payload = state_row.get("payload")
            if not isinstance(payload, dict):
                screenshot_state_failures.append(
                    f"latest custom {menu_label} telemetry row before screenshot.saved has no payload"
                )
                continue
            state_ok, state_failures = _stage_select_payload_matches(
                payload,
                visible_count=visible_count,
                selected_slot=selected_slot,
                require_cursor_alignment=require_cursor_alignment,
                menu_key=menu_key,
                allow_locked_capture=True,
            )
            if state_ok:
                matching_saved_rows.append(event)
            else:
                screenshot_state_failures.extend(
                    f"latest screenshot state: {failure}" for failure in state_failures
                )

    ok = bool(matching_ready_rows) and (
        screenshot_path is None or bool(matching_saved_rows)
    )
    failures: list[str] = []
    if not matching_ready_rows:
        failures.append(f"no ready custom {menu_label} telemetry row matched expected state")
        if stage_rows:
            payload = stage_rows[-1].get("payload")
            if isinstance(payload, dict):
                _, state_failures = _stage_select_payload_matches(
                    payload,
                    visible_count=visible_count,
                    selected_slot=selected_slot,
                    require_cursor_alignment=require_cursor_alignment,
                    menu_key=menu_key,
                )
                failures.extend(
                    f"latest custom {menu_label} state: {failure}"
                    for failure in state_failures
                )
    if screenshot_path is not None:
        if not saved_rows:
            failures.append("no screenshot.saved telemetry row matched screenshot path")
        elif not matching_saved_rows:
            failures.append(
                f"latest custom {menu_label} state at screenshot.saved was not expected"
            )
            failures.extend(screenshot_state_failures)

    return {
        "ok": ok,
        "failures": failures,
        "ready_rows": len(matching_ready_rows),
        "stage_select_rows": len(stage_rows),
        "screenshot_saved_rows": len(matching_saved_rows),
        "screenshot_saved_rows_total": len(saved_rows),
        "matched_ready_frame": (
            None if not matching_ready_rows else int(matching_ready_rows[-1].get("frame", 0))
        ),
        "matched_screenshot_saved_frame": (
            None if not matching_saved_rows else int(matching_saved_rows[-1].get("frame", 0))
        ),
        "matched_screenshot_state_frame": (
            None if not screenshot_state_rows else int(screenshot_state_rows[-1].get("frame", 0))
        ),
        "visible_count": visible_count,
        "selected_slot": selected_slot,
        "require_cursor_alignment": require_cursor_alignment,
        "menu_key": menu_key,
    }


def _metadata_payload_matches(
    payload: dict[str, Any],
    *,
    expected_slots: list[ExpectedSssSlot],
    visible_count: int,
    require_thumbnail_hash: bool = False,
    menu_key: str = "training_sss",
) -> tuple[bool, list[str], dict[str, Any]]:
    failures: list[str] = []
    expected_slot_failures = _expected_slot_validation_failures(expected_slots)
    if expected_slot_failures:
        failures.extend(expected_slot_failures)
    if payload.get("schema") != "melee.stage_select.custom_metadata/v1":
        failures.append(
            "metadata schema "
            f"{payload.get('schema')!r} != 'melee.stage_select.custom_metadata/v1'"
        )
    if payload.get("menu_key") != menu_key:
        failures.append(f"metadata menu_key is not {menu_key}")
    if payload.get("ready") is not True:
        failures.append("metadata ready is not true")
    if payload.get("custom_stage_visibility_override_enabled") is not True:
        failures.append("metadata custom visibility override is not enabled")
    if payload.get("visible_slot_count") != visible_count:
        failures.append(
            f"metadata visible slot count {payload.get('visible_slot_count')} != {visible_count}"
        )

    expected_by_slot = {
        slot.slot_index: slot
        for slot in expected_slots
        if _valid_expected_slot_index(slot.slot_index)
    }
    raw_slots = payload.get("slots")
    if not isinstance(raw_slots, list):
        failures.append("metadata slots is not a list")
        return False, failures, {"expected_slots": sorted(expected_by_slot), "runtime_slots": []}

    runtime_by_slot: dict[int, dict[str, Any]] = {}
    duplicate_slots: list[int] = []
    for raw_slot in raw_slots:
        if not isinstance(raw_slot, dict):
            failures.append("metadata slots contains a non-object entry")
            continue
        slot_index = raw_slot.get("slot_index")
        if not isinstance(slot_index, int) or isinstance(slot_index, bool):
            failures.append(f"metadata slot has invalid slot_index {slot_index!r}")
            continue
        if slot_index in runtime_by_slot:
            duplicate_slots.append(slot_index)
        runtime_by_slot[slot_index] = raw_slot
    if duplicate_slots:
        failures.append(f"metadata duplicate runtime slots: {sorted(duplicate_slots)}")

    expected_slot_set = set(expected_by_slot)
    runtime_slot_set = set(runtime_by_slot)
    missing = sorted(expected_slot_set - runtime_slot_set)
    unexpected = sorted(runtime_slot_set - expected_slot_set)
    if missing:
        failures.append(f"metadata missing expected visible slots: {missing}")
    if unexpected:
        failures.append(f"metadata has unexpected visible slots: {unexpected}")

    slot_reports: list[dict[str, Any]] = []
    for slot_index in sorted(expected_slot_set & runtime_slot_set):
        expected = expected_by_slot[slot_index]
        runtime = runtime_by_slot[slot_index]
        slot_failures: list[str] = []

        def compare_optional(field: str, expected_value: Any, runtime_key: str | None = None) -> None:
            key = runtime_key or field
            if expected_value is None or expected_value == "":
                return
            if field == "menu_name" and isinstance(expected_value, str):
                expected_value = _runtime_menu_name(expected_value)
            if field == "menu_icon" and isinstance(expected_value, str):
                expected_value = _runtime_menu_icon(expected_value)
            if runtime.get(key) != expected_value:
                slot_failures.append(f"{field} {runtime.get(key)!r} != {expected_value!r}")

        compare_optional("menu_name", expected.name)
        if "package_entry" in runtime or (
            expected.package_entry is not None
            and expected.package_entry >= custom_sss_layout.CUSTOM_PACKAGE_SLOT_COUNT
        ):
            compare_optional("package_entry", expected.package_entry)
        compare_optional("menu_icon", expected.icon)
        compare_optional(
            "menu_color",
            list(expected.color) if expected.color is not None else None,
        )
        compare_optional("menu_style", expected.style)
        compare_optional("custom_stage_dat_path", expected.custom_dat_path)
        compare_optional("stage_select_load_id", expected.stage_select_load_id)
        compare_optional("runtime_stage_id", expected.runtime_stage_id)
        compare_optional("physical_stage_id", expected.physical_stage_id)
        expected_thumbnail_present = expected.thumbnail_present
        if expected_thumbnail_present is None:
            expected_thumbnail_present = (
                expected.thumbnail_path is not None or expected.thumbnail_sha1 is not None
            )
        if runtime.get("thumbnail_present") is not expected_thumbnail_present:
            slot_failures.append(
                "thumbnail_present "
                f"{runtime.get('thumbnail_present')!r} != {expected_thumbnail_present!r}"
            )
        if expected.thumbnail_sha1 is not None:
            runtime_sha1 = runtime.get("thumbnail_sha1")
            if runtime_sha1 != expected.thumbnail_sha1:
                slot_failures.append(
                    f"thumbnail_sha1 {runtime_sha1!r} != {expected.thumbnail_sha1!r}"
                )
        elif require_thumbnail_hash and expected_thumbnail_present:
            runtime_sha1 = runtime.get("thumbnail_sha1")
            if not isinstance(runtime_sha1, str) or not runtime_sha1:
                slot_failures.append("thumbnail_sha1 is missing")

        if slot_failures:
            failures.extend(
                f"metadata slot {slot_index}: {failure}" for failure in slot_failures
            )
        slot_reports.append(
            {
                "slot_index": slot_index,
                "ok": not slot_failures,
                "failures": slot_failures,
                "expected": {
                    "package_entry": expected.package_entry,
                    "source_kind": expected.source_kind,
                    "menu_name": expected.name,
                    "menu_icon": expected.icon,
                    "menu_color": list(expected.color) if expected.color is not None else None,
                    "menu_style": expected.style,
                    "custom_stage_dat_path": expected.custom_dat_path,
                    "stage_select_load_id": expected.stage_select_load_id,
                    "runtime_stage_id": expected.runtime_stage_id,
                    "physical_stage_id": expected.physical_stage_id,
                    "thumbnail_present": expected_thumbnail_present,
                    "thumbnail_sha1": expected.thumbnail_sha1,
                },
                "runtime": runtime,
            }
        )

    detail = {
        "expected_slots": sorted(expected_slot_set),
        "runtime_slots": sorted(runtime_slot_set),
        "missing_slots": missing,
        "unexpected_slots": unexpected,
        "slots": slot_reports,
        "metadata_signature": payload.get("metadata_signature"),
    }
    return not failures, failures, detail


def verify_metadata_telemetry(
    events: list[dict[str, Any]],
    expected_slots: list[ExpectedSssSlot],
    *,
    visible_count: int | None = None,
    screenshot_path: Path | None = None,
    require_thumbnail_hash: bool = False,
    required: bool = True,
    menu_key: str = "training_sss",
) -> dict[str, Any]:
    visible_count = len(expected_slots) if visible_count is None else visible_count
    expected_slot_failures = _expected_slot_validation_failures(expected_slots)
    metadata_rows: list[dict[str, Any]] = [
        event
        for event in events
        if event.get("kind") == "stage_select.custom_metadata"
        and isinstance(event.get("payload"), dict)
    ]
    if expected_slot_failures:
        return {
            "ok": False,
            "failures": expected_slot_failures,
            "metadata_rows": len(metadata_rows),
            "matching_rows": 0,
            "screenshot_saved_rows": 0,
            "screenshot_saved_rows_total": 0,
            "matched_ready_frame": None,
            "matched_screenshot_saved_frame": None,
            "matched_screenshot_metadata_frame": None,
            "visible_count": visible_count,
            "expected_visible_slots": [slot.slot_index for slot in expected_slots],
            "latest_detail": None,
            "require_thumbnail_hash": require_thumbnail_hash,
            "required": required,
        }
    matching_ready_rows: list[dict[str, Any]] = []
    latest_failures: list[str] = []
    latest_detail: dict[str, Any] | None = None
    for event in metadata_rows:
        payload = event["payload"]
        row_ok, row_failures, row_detail = _metadata_payload_matches(
            payload,
            expected_slots=expected_slots,
            visible_count=visible_count,
            require_thumbnail_hash=require_thumbnail_hash,
            menu_key=menu_key,
        )
        latest_failures = row_failures
        latest_detail = row_detail
        if row_ok:
            matching_ready_rows.append(event)

    saved_rows: list[dict[str, Any]] = []
    matching_saved_rows: list[dict[str, Any]] = []
    screenshot_metadata_rows: list[dict[str, Any]] = []
    screenshot_metadata_failures: list[str] = []
    if screenshot_path is not None:
        expected_path = str(screenshot_path.expanduser().resolve())
        requested_rows: list[dict[str, Any]] = []
        for event in events:
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            raw_path = payload.get("path")
            if not isinstance(raw_path, str) or str(Path(raw_path).resolve()) != expected_path:
                continue
            if event.get("kind") == "screenshot.requested":
                requested_rows.append(event)
            elif event.get("kind") == "screenshot.saved":
                saved_rows.append(event)

        for event in saved_rows:
            saved_order = _event_order(event)
            request_candidates = [
                row for row in requested_rows if _event_order(row) <= saved_order
            ]
            state_bound = _event_order(request_candidates[-1]) if request_candidates else saved_order
            preceding_rows = [
                row for row in metadata_rows if _event_order(row) <= state_bound
            ]
            if not preceding_rows:
                screenshot_metadata_failures.append(
                    "no custom SSS metadata telemetry row exists before screenshot capture"
                )
                continue
            metadata_row = preceding_rows[-1]
            screenshot_metadata_rows.append(metadata_row)
            payload = metadata_row.get("payload")
            if not isinstance(payload, dict):
                screenshot_metadata_failures.append(
                    "latest custom SSS metadata row before screenshot.saved has no payload"
                )
                continue
            row_ok, row_failures, _ = _metadata_payload_matches(
                payload,
                expected_slots=expected_slots,
                visible_count=visible_count,
                require_thumbnail_hash=require_thumbnail_hash,
                menu_key=menu_key,
            )
            if row_ok:
                matching_saved_rows.append(event)
            else:
                screenshot_metadata_failures.extend(
                    f"latest screenshot metadata: {failure}" for failure in row_failures
                )

    ok = bool(matching_ready_rows) and (screenshot_path is None or bool(matching_saved_rows))
    if not metadata_rows and not required:
        ok = True
    failures: list[str] = []
    if not metadata_rows:
        if required:
            failures.append("no stage_select.custom_metadata telemetry rows found")
    elif not matching_ready_rows:
        failures.append("no custom SSS metadata telemetry row matched expected package metadata")
        failures.extend(f"latest custom SSS metadata: {failure}" for failure in latest_failures)
    if screenshot_path is not None:
        if not saved_rows:
            failures.append("no screenshot.saved telemetry row matched screenshot path")
        elif not matching_saved_rows:
            failures.append("latest custom SSS metadata at screenshot.saved was not expected")
            failures.extend(screenshot_metadata_failures)

    return {
        "ok": ok,
        "failures": failures,
        "metadata_rows": len(metadata_rows),
        "matching_rows": len(matching_ready_rows),
        "screenshot_saved_rows": len(matching_saved_rows),
        "screenshot_saved_rows_total": len(saved_rows),
        "matched_ready_frame": (
            None if not matching_ready_rows else int(matching_ready_rows[-1].get("frame", 0))
        ),
        "matched_screenshot_saved_frame": (
            None if not matching_saved_rows else int(matching_saved_rows[-1].get("frame", 0))
        ),
        "matched_screenshot_metadata_frame": (
            None if not screenshot_metadata_rows else int(screenshot_metadata_rows[-1].get("frame", 0))
        ),
        "visible_count": visible_count,
        "expected_visible_slots": [slot.slot_index for slot in expected_slots],
        "latest_detail": latest_detail,
        "require_thumbnail_hash": require_thumbnail_hash,
        "required": required,
    }


def verify_screenshot(
    screenshot_path: Path,
    expected_slots: list[ExpectedSssSlot],
    *,
    selected_slot: int | None = None,
    require_selector_alignment: bool = True,
    check_hidden_slots: bool = True,
    color_distance_threshold: float | None = None,
    require_menu_metadata: bool = False,
    require_icon_style: bool = False,
    require_unique_menu_metadata: bool = False,
    require_selected_name: bool = False,
    require_thumbnail_exact: bool = False,
) -> dict[str, Any]:
    image = Image.open(screenshot_path).convert("RGB")
    failures: list[str] = []
    if image.width != IMAGE_WIDTH or image.height < MIN_IMAGE_HEIGHT:
        failures.append(
            f"unsupported screenshot size {image.width}x{image.height}; expected width "
            f"{IMAGE_WIDTH} and height >= {MIN_IMAGE_HEIGHT}"
        )

    expected_slot_failures = _expected_slot_validation_failures(expected_slots)
    failures.extend(expected_slot_failures)
    expected_by_slot = {
        slot.slot_index: slot
        for slot in expected_slots
        if _valid_expected_slot_index(slot.slot_index)
    }
    metadata_report = _menu_metadata_report(
        expected_slots,
        require_menu_metadata=require_menu_metadata,
        require_icon_style=require_icon_style,
        require_unique_menu_metadata=require_unique_menu_metadata,
    )
    if not metadata_report["ok"]:
        failures.extend(metadata_report["failures"])
    if expected_slot_failures:
        return {
            "schema": "melee.custom_sss_visual_report/v1",
            "ok": False,
            "failures": failures,
            "screenshot": file_provenance(screenshot_path),
            "image_size": [image.width, image.height],
            "expected_visible_slots": sorted(expected_by_slot),
            "observed_visible_slots": [],
            "unexpected_visible_slots": [],
            "failed_slots": [],
            "compact": len(expected_slots) > 12,
            "menu_metadata": metadata_report,
            "slots": [],
            "selector": None,
            "selected_name": None,
        }
    compact = len(expected_slots) > 12
    slot_reports: list[dict[str, Any]] = []
    observed_visible_slots: list[int] = []
    failed_slots: list[int] = []

    for expected in expected_slots:
        tile = custom_sss_layout.tile_rect(expected.slot_index)
        thumbnail_expected = (
            expected.thumbnail_present is True or expected.thumbnail_path is not None
        )
        if thumbnail_expected:
            label_rects = _thumbnail_label_text_rects(expected.slot_index, image.height)
        elif compact:
            label_rects = [custom_sss_layout.compact_name_rect(expected.slot_index)]
        else:
            label_rects = [custom_sss_layout.normal_name_rect(expected.slot_index)]
        tile_fraction = _fraction(image, tile, _is_tile_pixel)
        label_metrics = _best_label_report(image, label_rects)
        label_fraction = label_metrics["bright_fraction"]
        mean_rgb = _mean_rgb(image, tile)
        tile_bbox = _mask_bbox(image, tile, _is_tile_pixel)
        tile_bbox_ok = _tile_bbox_ok(image, expected.slot_index, tile_bbox)
        color_distance = None
        if expected.color is not None:
            color_distance = _rgb_distance(mean_rgb, expected.color[:3])
        thumbnail_report = None
        thumbnail_ok = True
        if expected.thumbnail_path is not None:
            thumbnail_report = _thumbnail_match_report(
                image,
                expected.slot_index,
                expected.thumbnail_path,
                thumbnail_sha1=expected.thumbnail_sha1,
                selected=selected_slot == expected.slot_index,
                require_exact_content=require_thumbnail_exact,
            )
            thumbnail_ok = bool(thumbnail_report["ok"])
        thumbnail_backed_present = (
            thumbnail_expected
            and (
                (
                    thumbnail_report is not None
                    and not thumbnail_report["placeholder_like"]
                    and (
                        thumbnail_report["exact_match_ok"] is True
                        or (tile_fraction >= 0.30 and tile_bbox_ok)
                    )
                )
                or (
                    thumbnail_report is None
                    and tile_fraction >= 0.30
                    and tile_bbox_ok
                )
            )
        )
        present = (tile_fraction >= TILE_PRESENT_THRESHOLD and tile_bbox_ok) or thumbnail_backed_present
        selected = selected_slot == expected.slot_index
        label_ok = (
            selected
            or require_selected_name
            or not expected.name
            or bool(label_metrics["ok"])
        )
        color_ok = (
            color_distance_threshold is None
            or expected.color is None
            or expected.thumbnail_path is not None
            or (color_distance is not None and color_distance <= color_distance_threshold)
        )

        ok = present and label_ok and color_ok and thumbnail_ok
        if present:
            observed_visible_slots.append(expected.slot_index)
        if not ok:
            failed_slots.append(expected.slot_index)
            if not present:
                failures.append(
                    f"slot {expected.slot_index} tile is missing, too faint, or misaligned"
                )
            if not label_ok:
                failures.append(f"slot {expected.slot_index} label region is missing bright text")
            if not color_ok:
                failures.append(
                    f"slot {expected.slot_index} color distance {color_distance:.1f} "
                    f"exceeds {color_distance_threshold:.1f}"
                )
            if not thumbnail_ok and thumbnail_report is not None:
                for failure in thumbnail_report["failures"]:
                    failures.append(f"slot {expected.slot_index} {failure}")
        slot_reports.append(
            {
                "slot_index": expected.slot_index,
                "name": expected.name,
                "present": present,
                "label_ok": label_ok,
                "color_ok": color_ok,
                "thumbnail_ok": thumbnail_ok,
                "tile_pixel_fraction": tile_fraction,
                "label_bright_fraction": label_fraction,
                "label_soft_fraction": label_metrics["soft_fraction"],
                "label_bright_pixels": label_metrics["bright_pixels"],
                "label_soft_pixels": label_metrics["soft_pixels"],
                "label_rect": label_metrics["rect"],
                "label_candidate_rects": label_metrics.get("candidate_rects"),
                "tile_bbox_ok": tile_bbox_ok,
                "mean_rgb": [round(value, 2) for value in mean_rgb],
                "expected_color": list(expected.color) if expected.color is not None else None,
                "color_distance": None if color_distance is None else round(color_distance, 2),
                "tile_bbox": tile_bbox,
                "thumbnail": thumbnail_report,
            }
        )

    unexpected_visible_slots: list[int] = []
    if check_hidden_slots:
        selected_name_rect = custom_sss_layout.selected_name_rect()
        for slot_index in range(custom_sss_layout.CUSTOM_SSS_SLOT_COUNT):
            if slot_index in expected_by_slot:
                continue
            tile_rect = custom_sss_layout.tile_rect(slot_index)
            if _rects_intersect(tile_rect, selected_name_rect):
                continue
            tile_fraction = _fraction(
                image,
                tile_rect,
                _is_tile_pixel,
            )
            tile_bbox = _mask_bbox(image, tile_rect, _is_tile_pixel)
            if (
                tile_fraction >= HIDDEN_TILE_THRESHOLD
                and _tile_bbox_ok(image, slot_index, tile_bbox)
            ):
                unexpected_visible_slots.append(slot_index)
        if unexpected_visible_slots:
            failures.append(f"unexpected visible hidden slots: {unexpected_visible_slots}")

    selector_report = None
    selected_name_report = None
    if selected_slot is not None:
        if selected_slot not in expected_by_slot:
            failures.append(f"selected slot {selected_slot} is not in expected visible slots")
        if require_selector_alignment:
            selector_report = _selector_like_report(
                image,
                selected_slot,
                allow_filled=True,
            )
            if not selector_report["ok"]:
                failures.append(
                    f"selector red outline is missing or misaligned for slot {selected_slot}"
                )
            duplicate_selector_slots: list[int] = []
            duplicate_selector_reports: list[dict[str, Any]] = []
            for slot_index in range(custom_sss_layout.CUSTOM_SSS_SLOT_COUNT):
                if slot_index == selected_slot:
                    continue
                duplicate_report = _selector_like_report(image, slot_index)
                duplicate_edges = duplicate_report.get("edges", {})
                duplicate_has_all_edges = all(
                    bool(duplicate_edges.get(edge, {}).get("ok"))
                    for edge in ("top", "bottom", "left", "right")
                )
                if (
                    duplicate_report["ok"]
                    and duplicate_has_all_edges
                    and _bbox_intersection_fraction(
                        duplicate_report.get("red_bbox"),
                        selector_report.get("red_bbox"),
                    )
                    < 0.05
                ):
                    duplicate_selector_slots.append(slot_index)
                    duplicate_selector_reports.append(duplicate_report)
            selector_report["duplicate_selector_slots"] = duplicate_selector_slots
            selector_report["duplicate_selectors"] = duplicate_selector_reports
            if duplicate_selector_slots:
                failures.append(f"duplicate selector outline visible on slots: {duplicate_selector_slots}")
        else:
            selector_report = {
                "slot_index": selected_slot,
                "ok": True,
                "checked": False,
                "reason": "selector alignment check disabled",
            }
        selected_name_report = _selected_name_readout_report(
            image,
            expected_by_slot.get(selected_slot),
            required=require_selected_name,
        )
        if require_selected_name and not selected_name_report["ok"]:
            failures.append(
                f"selected stage name readout is missing bright text for slot {selected_slot}"
            )

    return {
        "schema": "melee.custom_sss_visual_report/v1",
        "ok": not failures,
        "failures": failures,
        "screenshot": file_provenance(screenshot_path),
        "image_size": [image.width, image.height],
        "expected_visible_slots": sorted(expected_by_slot),
        "observed_visible_slots": sorted(observed_visible_slots),
        "unexpected_visible_slots": unexpected_visible_slots,
        "failed_slots": failed_slots,
        "compact": compact,
        "menu_metadata": metadata_report,
        "slots": slot_reports,
        "selector": selector_report,
        "selected_name": selected_name_report,
    }


def write_debug_overlay(
    screenshot_path: Path,
    report: dict[str, Any],
    output_path: Path,
) -> None:
    image = Image.open(screenshot_path).convert("RGB")
    draw = ImageDraw.Draw(image)
    for slot in report.get("slots", []):
        slot_index = slot.get("slot_index")
        if not isinstance(slot_index, int):
            continue
        rect = custom_sss_layout.tile_rect(slot_index)
        color = (0, 220, 80) if slot.get("present") else (255, 80, 80)
        draw.rectangle(_logical_rect_bounds(image, rect), outline=color)
    selector = report.get("selector")
    if isinstance(selector, dict) and isinstance(selector.get("slot_index"), int):
        rect = custom_sss_layout.hover_rect(selector["slot_index"])
        draw.rectangle(_logical_rect_bounds(image, rect), outline=(255, 0, 0))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify a custom stage-select screenshot against package metadata."
    )
    parser.add_argument("--screenshot", type=Path, default=DEFAULT_IMAGE)
    parser.add_argument("--package-summary", type=Path, default=DEFAULT_SUMMARY)
    parser.add_argument("--visible-count", type=int, default=None)
    parser.add_argument("--page-index", type=int, default=0)
    parser.add_argument(
        "--menu-key",
        choices=("training_sss", "vs_sss"),
        default="training_sss",
        help="Stage Select menu context expected in telemetry.",
    )
    parser.add_argument("--selected-slot", type=int, default=None)
    parser.add_argument("--events", type=Path, default=None)
    parser.add_argument("--require-telemetry", action="store_true")
    parser.add_argument("--require-metadata-telemetry", action="store_true")
    parser.add_argument(
        "--allow-hidden-slots",
        action="store_true",
        help="Do not fail when non-package slots appear to contain visible tiles.",
    )
    parser.add_argument(
        "--color-distance-threshold",
        type=float,
        default=None,
        help="Optional strict mean tile color distance limit.",
    )
    parser.add_argument(
        "--require-unique-menu-metadata",
        action="store_true",
        help="Fail when non-empty menu names or icons duplicate after strip+casefold normalization.",
    )
    parser.add_argument(
        "--require-selected-name",
        action="store_true",
        help="Require the selected-name readout and do not require per-tile text labels.",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--debug-overlay", type=Path, default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.package_summary is not None and args.package_summary.is_file():
        summary = json.loads(args.package_summary.read_text())
        expected_slots = expected_slots_from_summary(
            summary,
            summary_root=args.package_summary.parent,
            page_index=args.page_index,
        )
    elif args.visible_count is not None:
        expected_slots = expected_slots_from_visible_count(args.visible_count)
    else:
        raise SystemExit("either --package-summary or --visible-count is required")

    visible_count = args.visible_count if args.visible_count is not None else len(expected_slots)
    report = verify_screenshot(
        args.screenshot,
        expected_slots,
        selected_slot=args.selected_slot,
        check_hidden_slots=not args.allow_hidden_slots,
        color_distance_threshold=args.color_distance_threshold,
        require_unique_menu_metadata=args.require_unique_menu_metadata,
        require_selected_name=args.require_selected_name,
    )

    if args.events is not None:
        events = load_json_or_jsonl(args.events)
        telemetry = verify_telemetry(
            events,
            visible_count=visible_count,
            selected_slot=args.selected_slot,
            screenshot_path=args.screenshot,
            menu_key=args.menu_key,
        )
        report["telemetry"] = telemetry
        if args.require_telemetry and not telemetry["ok"]:
            report["ok"] = False
            report.setdefault("failures", []).extend(
                f"telemetry: {failure}" for failure in telemetry["failures"]
            )
        metadata_telemetry = verify_metadata_telemetry(
            events,
            expected_slots,
            visible_count=visible_count,
            screenshot_path=args.screenshot,
            required=args.require_metadata_telemetry,
            menu_key=args.menu_key,
        )
        report["metadata_telemetry"] = metadata_telemetry
        if args.require_metadata_telemetry and not metadata_telemetry["ok"]:
            report["ok"] = False
            report.setdefault("failures", []).extend(
                f"metadata telemetry: {failure}"
                for failure in metadata_telemetry["failures"]
            )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    if args.debug_overlay is not None:
        write_debug_overlay(args.screenshot, report, args.debug_overlay)

    print(json.dumps({"ok": report["ok"], "report": str(args.output)}, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
