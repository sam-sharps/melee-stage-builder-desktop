#!/usr/bin/env -S uv run python
"""Verify custom Random Stage labels align with their native switches."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image


COLUMNS = {
    "left": {"label_x": (62, 238), "switch_x": (238, 308)},
    "right": {"label_x": (332, 510), "switch_x": (510, 580)},
}


def is_custom_label_pixel(red: int, green: int, blue: int) -> bool:
    cyan = (
        green >= 150
        and blue >= 125
        and green >= red + 40
        and blue >= red + 25
    )
    selected_or_original = (
        red >= 160
        and green >= 145
        and 70 <= blue <= 150
        and abs(red - green) <= 60
    )
    selected = (
        red >= 220
        and 150 <= green <= 220
        and 30 <= blue <= 100
        and 40 <= red - green <= 100
    )
    return cyan or selected_or_original or selected


def is_enabled_switch_pixel(red: int, green: int, blue: int) -> bool:
    return green >= 140 and green >= red * 1.6 and green >= blue * 1.5


def weighted_row_centers(
    image: Image.Image,
    x_range: tuple[int, int],
    predicate,
    minimum_pixels_per_row: int,
) -> list[float]:
    active_rows: list[tuple[int, int]] = []
    # Harness screenshots retain 640px width but can include 527 rather than
    # 480 vertical pixels. The last native row must remain inside the scan.
    for y in range(round(image.height * 0.225), round(image.height * 0.9)):
        count = sum(
            predicate(*image.getpixel((x, y)))
            for x in range(x_range[0], x_range[1])
        )
        if count >= minimum_pixels_per_row:
            active_rows.append((y, count))

    groups: list[list[tuple[int, int]]] = []
    for y, count in active_rows:
        # Anti-aliased descenders may leave one blank scanline inside a glyph;
        # the native inter-row gap is substantially larger.
        if not groups or y > groups[-1][-1][0] + 2:
            groups.append([])
        groups[-1].append((y, count))

    return [
        sum(y * count for y, count in group)
        / sum(count for _y, count in group)
        for group in groups
    ]


def verify_column(
    image: Image.Image,
    column_name: str,
    expected_rows: int,
    maximum_center_delta: float,
) -> dict[str, object]:
    column = COLUMNS[column_name]
    label_centers = weighted_row_centers(
        image, column["label_x"], is_custom_label_pixel, 2
    )
    switch_centers = weighted_row_centers(
        image, column["switch_x"], is_enabled_switch_pixel, 5
    )
    failures: list[str] = []

    if len(label_centers) != expected_rows:
        failures.append(
            f"expected {expected_rows} label rows, found {len(label_centers)}"
        )
    if len(switch_centers) != expected_rows:
        failures.append(
            f"expected {expected_rows} enabled switches, found {len(switch_centers)}"
        )

    center_deltas = [
        label - switch
        for label, switch in zip(label_centers, switch_centers, strict=False)
    ]
    for index, delta in enumerate(center_deltas):
        if abs(delta) > maximum_center_delta:
            failures.append(
                f"row {index} label/switch centers differ by {delta:.2f}px"
            )

    return {
        "column": column_name,
        "expected_rows": expected_rows,
        "label_centers": [round(value, 3) for value in label_centers],
        "switch_centers": [round(value, 3) for value in switch_centers],
        "center_deltas": [round(value, 3) for value in center_deltas],
        "failures": failures,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Count Random Stage labels/switches and compare each row's "
            "vertical center. Run against an all-enabled menu capture."
        )
    )
    parser.add_argument("screenshot", type=Path)
    parser.add_argument("--expected-left", type=int, required=True)
    parser.add_argument("--expected-right", type=int, required=True)
    parser.add_argument("--maximum-center-delta", type=float, default=5.0)
    args = parser.parse_args()

    image = Image.open(args.screenshot).convert("RGB")
    failures: list[str] = []
    if image.width != 640 or image.height < 450:
        failures.append(
            "expected a 640px-wide harness capture at least 450px high, "
            f"found {image.size[0]}x{image.size[1]}"
        )

    columns = [
        verify_column(
            image, "left", args.expected_left, args.maximum_center_delta
        ),
        verify_column(
            image, "right", args.expected_right, args.maximum_center_delta
        ),
    ]
    for column in columns:
        failures.extend(
            f"{column['column']}: {failure}" for failure in column["failures"]
        )

    result = {
        "schema": "melee.random_stage_menu_visual/v1",
        "screenshot": str(args.screenshot.resolve()),
        "image_size": list(image.size),
        "checks": ["row_count", "vertical_alignment"],
        "requires_visual_inspection": ["glyph_legibility", "horizontal_clipping"],
        "columns": columns,
        "failures": failures,
        "ok": not failures,
    }
    print(json.dumps(result, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
