#!/usr/bin/env -S uv run python
"""Verifier geometry helpers for the custom package view of vanilla stage select."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path


# Physical backing banks used by legacy package telemetry. The folder catalog's
# logical page and slot assignments are published separately by the runtime.
CUSTOM_SSS_SLOT_COUNT = 30
CUSTOM_PACKAGE_SLOT_COUNT = 29
CUSTOM_PACKAGE_PAGE_COUNT = 3
CUSTOM_PACKAGE_ENTRY_COUNT = CUSTOM_PACKAGE_SLOT_COUNT * CUSTOM_PACKAGE_PAGE_COUNT

CUSTOM_SSS_TILE_POSITIONS: tuple[tuple[float, float], ...] = (
    # Source-JObj centers used by the decomp and cursor telemetry. Logical slot
    # order is not row-major: the first entries are vertical franchise pairs.
    (155.0, 83.0),
    (155.0, 139.0),
    (221.0, 83.0),
    (221.0, 139.0),
    (287.0, 83.0),
    (287.0, 139.0),
    (353.0, 83.0),
    (353.0, 139.0),
    (419.0, 83.0),
    (419.0, 139.0),
    (485.0, 83.0),
    (485.0, 139.0),
    (274.0, 203.0),
    (274.0, 259.0),
    (340.0, 203.0),
    (340.0, 259.0),
    (406.0, 203.0),
    (406.0, 259.0),
    (472.0, 203.0),
    (472.0, 259.0),
    (538.0, 203.0),
    (538.0, 259.0),
    (89.0, 103.0),
    (551.0, 100.0),
    (342.714, 331.0),
    (394.228, 331.0),
    (449.634, 331.0),
    (501.148, 331.0),
    (552.662, 331.0),
    (100.0, 411.0),
)

# The menu camera and parent JObjs apply a non-uniform transform before those
# centers reach the EFB. Screenshot checks must use the rendered centers while
# cursor writes and telemetry keep using the source-JObj coordinates above.
CUSTOM_SSS_RENDERED_TILE_POSITIONS: tuple[tuple[float, float], ...] = (
    (136.667, 80.0),
    (136.667, 137.0),
    (210.0, 80.0),
    (210.0, 137.0),
    (283.333, 80.0),
    (283.333, 137.0),
    (356.667, 80.0),
    (356.667, 137.0),
    (430.0, 80.0),
    (430.0, 137.0),
    (503.333, 80.0),
    (503.333, 137.0),
    (268.889, 203.0),
    (268.889, 260.0),
    (342.222, 203.0),
    (342.222, 260.0),
    (415.556, 203.0),
    (415.556, 260.0),
    (488.889, 203.0),
    (488.889, 260.0),
    (562.222, 203.0),
    (562.222, 260.0),
    (63.333, 101.0),
    (576.667, 98.0),
    (345.238, 331.0),
    (402.476, 331.0),
    (464.038, 331.0),
    (521.276, 331.0),
    (578.513, 331.0),
    (75.556, 411.0),
)

CUSTOM_SSS_TILE_HALF_SIZES: tuple[tuple[float, float], ...] = (
    *((31.0, 27.0),) * 7,
    (21.0, 27.0),
    *((31.0, 27.0),) * 14,
    (31.0, 29.0),
    (31.0, 29.0),
    *((29.0, 21.0),) * 5,
    (36.0, 27.0),
)

SELECTED_NAME_RECT = (28.0, 428.0, 312.0, 464.0)
CUSTOM_SSS_RUNTIME_FLICK_WORLD_DISTANCE = 6.0
CUSTOM_SSS_RUNTIME_DIRECTION_ORDER = ("right", "down", "left", "up")


@dataclass(frozen=True)
class Rect:
    left: float
    top: float
    right: float
    bottom: float

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top

    @property
    def center(self) -> tuple[float, float]:
        return ((self.left + self.right) * 0.5, (self.top + self.bottom) * 0.5)

    def expand(self, amount: float) -> "Rect":
        return Rect(
            self.left - amount,
            self.top - amount,
            self.right + amount,
            self.bottom + amount,
        )

    def contains_point(self, x: float, y: float) -> bool:
        return self.left <= x <= self.right and self.top <= y <= self.bottom

    def as_int_bounds(self, *, width: int | None = None, height: int | None = None) -> tuple[int, int, int, int]:
        left = int(self.left)
        top = int(self.top)
        right = int(self.right)
        bottom = int(self.bottom)
        if width is not None:
            left = max(0, min(width, left))
            right = max(0, min(width, right))
        if height is not None:
            top = max(0, min(height, top))
            bottom = max(0, min(height, bottom))
        return left, top, right, bottom


def normalize_visible_slots(
    visible_slots: tuple[int, ...] | list[int] | None = None,
    *,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> tuple[int, ...]:
    if visible_slots is None:
        return visible_slots_from_count(visible_count)
    slots = tuple(int(slot) for slot in visible_slots)
    if not slots:
        raise ValueError("at least one visible slot is required")
    if len(set(slots)) != len(slots):
        raise ValueError("visible slots must be unique")
    for slot in slots:
        if slot < 0 or slot >= CUSTOM_PACKAGE_SLOT_COUNT:
            raise ValueError(
                f"visible slot must be in 0..{CUSTOM_PACKAGE_SLOT_COUNT - 1}, got {slot}"
            )
    return slots


def validate_package_slot(
    slot_index: int,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
) -> None:
    if visible_slots is not None:
        slots = normalize_visible_slots(visible_slots)
        if slot_index not in slots:
            raise ValueError(f"package slot index {slot_index} is not visible")
        return
    if visible_count < 1 or visible_count > CUSTOM_PACKAGE_SLOT_COUNT:
        raise ValueError(
            f"visible package slot count must be 1..{CUSTOM_PACKAGE_SLOT_COUNT}, "
            f"got {visible_count}"
        )
    if slot_index < 0 or slot_index >= visible_count:
        raise ValueError(
            f"package slot index must be in 0..{visible_count - 1}, got {slot_index}"
        )


def validate_package_entry(package_entry: int) -> None:
    if package_entry < 0 or package_entry >= CUSTOM_PACKAGE_ENTRY_COUNT:
        raise ValueError(
            "package entry must be in "
            f"0..{CUSTOM_PACKAGE_ENTRY_COUNT - 1}, got {package_entry}"
        )


def package_page_and_slot(package_entry: int) -> tuple[int, int]:
    validate_package_entry(package_entry)
    return divmod(package_entry, CUSTOM_PACKAGE_SLOT_COUNT)


def validate_sss_slot(slot_index: int) -> None:
    if slot_index < 0 or slot_index >= CUSTOM_SSS_SLOT_COUNT:
        raise ValueError(f"custom SSS slot must be in 0..{CUSTOM_SSS_SLOT_COUNT - 1}")


def tile_anchor(slot_index: int) -> tuple[float, float]:
    validate_sss_slot(slot_index)
    return CUSTOM_SSS_TILE_POSITIONS[slot_index]


def rendered_tile_anchor(slot_index: int) -> tuple[float, float]:
    validate_sss_slot(slot_index)
    return CUSTOM_SSS_RENDERED_TILE_POSITIONS[slot_index]


def tile_rect(slot_index: int) -> Rect:
    x, y = rendered_tile_anchor(slot_index)
    half_width, half_height = CUSTOM_SSS_TILE_HALF_SIZES[slot_index]
    return Rect(x - half_width, y - half_height, x + half_width, y + half_height)


def hover_rect(slot_index: int) -> Rect:
    return tile_rect(slot_index).expand(8.0)


def normal_name_rect(slot_index: int) -> Rect:
    x, y = rendered_tile_anchor(slot_index)
    name_y = y - 35.0 if y < 120.0 else y - 8.0
    return Rect(x - 36.0, name_y, x + 36.0, name_y + 17.0)


def thumbnail_name_rect(slot_index: int) -> Rect:
    x, y = rendered_tile_anchor(slot_index)
    name_y = y - 55.0
    return Rect(x - 36.0, name_y, x + 36.0, name_y + 19.0)


def thumbnail_menu_name_rect(slot_index: int) -> Rect:
    x, y = rendered_tile_anchor(slot_index)
    return Rect(x - 36.0, y - 6.0, x + 36.0, y + 20.0)


def thumbnail_content_rect(slot_index: int) -> Rect:
    tile = tile_rect(slot_index)
    left = tile.left + (tile.width - 64.0) * 0.5
    top = tile.top + (tile.height - 56.0) * 0.5
    return Rect(left, top, left + 64.0, top + 56.0)


def compact_name_rect(slot_index: int) -> Rect:
    x, y = rendered_tile_anchor(slot_index)
    return Rect(x - 34.0, y - 16.0, x + 34.0, y + 6.0)


def selected_name_rect() -> Rect:
    return Rect(*SELECTED_NAME_RECT)


def selector_screen_center(slot_index: int) -> tuple[float, float]:
    return rendered_tile_anchor(slot_index)


def selector_world_center(slot_index: int) -> tuple[float, float, float]:
    screen_x, screen_y = tile_anchor(slot_index)
    world_x = (screen_x - 320.0) / 10.0
    world_y = (240.0 - screen_y) / 10.0
    return world_x, world_y, 0.0


def visible_slots_from_count(visible_count: int) -> tuple[int, ...]:
    if visible_count < 1 or visible_count > CUSTOM_PACKAGE_SLOT_COUNT:
        raise ValueError(
            f"visible package slot count must be 1..{CUSTOM_PACKAGE_SLOT_COUNT}, "
            f"got {visible_count}"
        )
    return tuple(range(visible_count))


def custom_sss_neighbor(
    slot_index: int,
    direction: str,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> int | None:
    if direction not in {"up", "down", "left", "right"}:
        raise ValueError(f"Unsupported selector direction {direction!r}")
    visible_slots = normalize_visible_slots(
        visible_slots,
        visible_count=visible_count,
    )
    if slot_index not in visible_slots:
        raise ValueError(f"slot {slot_index} is not visible")

    current_x, current_y = tile_anchor(slot_index)
    best: tuple[float, float, int] | None = None
    for candidate_slot in visible_slots:
        if candidate_slot == slot_index:
            continue
        candidate_x, candidate_y = tile_anchor(candidate_slot)
        if direction == "right":
            if candidate_x <= current_x:
                continue
            primary = candidate_x - current_x
            cross = abs(candidate_y - current_y)
        elif direction == "left":
            if candidate_x >= current_x:
                continue
            primary = current_x - candidate_x
            cross = abs(candidate_y - current_y)
        elif direction == "down":
            if candidate_y <= current_y:
                continue
            primary = candidate_y - current_y
            cross = abs(candidate_x - current_x)
        else:
            if candidate_y >= current_y:
                continue
            primary = current_y - candidate_y
            cross = abs(candidate_x - current_x)

        key = (cross, primary, candidate_slot)
        if best is None or key < best:
            best = key

    return None if best is None else best[2]


def _runtime_flick_delta(direction: str) -> tuple[float, float]:
    if direction == "right":
        return CUSTOM_SSS_RUNTIME_FLICK_WORLD_DISTANCE, 0.0
    if direction == "left":
        return -CUSTOM_SSS_RUNTIME_FLICK_WORLD_DISTANCE, 0.0
    if direction == "up":
        return 0.0, CUSTOM_SSS_RUNTIME_FLICK_WORLD_DISTANCE
    if direction == "down":
        return 0.0, -CUSTOM_SSS_RUNTIME_FLICK_WORLD_DISTANCE
    raise ValueError(f"Unsupported selector direction {direction!r}")


def _runtime_slot_contains_world_point(slot_index: int, x: float, y: float) -> bool:
    center_x, center_y, _center_z = selector_world_center(slot_index)
    half_width = CUSTOM_SSS_TILE_HALF_SIZES[slot_index][0] / 10.0
    half_height = CUSTOM_SSS_TILE_HALF_SIZES[slot_index][1] / 10.0
    return (
        center_x - half_width < x < center_x + half_width
        and center_y - half_height < y < center_y + half_height
    )


def custom_sss_runtime_flick_neighbor(
    slot_index: int,
    direction: str,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> int | None:
    """Return the slot reached by one four-frame scenario stick flick.

    Melee's SSS does not use a nearest-neighbor table. It moves the cursor
    through world space and chooses the tile whose hit rectangle contains the
    cursor. The existing scenarios use a full stick press for four frames,
    which moves the cursor 6.0 world units after Melee's dead-zone adjustment.
    """

    visible_slots = normalize_visible_slots(
        visible_slots,
        visible_count=visible_count,
    )
    if slot_index not in visible_slots:
        raise ValueError(f"slot {slot_index} is not visible")

    center_x, center_y, _center_z = selector_world_center(slot_index)
    delta_x, delta_y = _runtime_flick_delta(direction)
    target_x = center_x + delta_x
    target_y = center_y + delta_y
    for candidate_slot in visible_slots:
        if candidate_slot == slot_index:
            continue
        if _runtime_slot_contains_world_point(candidate_slot, target_x, target_y):
            return candidate_slot
    return None


def runtime_flick_trace(
    start_slot: int,
    directions: tuple[str, ...] | list[str],
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> list[int]:
    """Trace repeated four-frame flicks without recentering the cursor.

    A single-flick neighbor starts from the tile center. Real SSS scripts keep
    the cursor's exact world position between inputs, so sub-tile offsets can
    accumulate across a long traversal and briefly pass through empty space.
    """

    visible_slots = normalize_visible_slots(
        visible_slots,
        visible_count=visible_count,
    )
    if start_slot not in visible_slots:
        raise ValueError(f"start slot {start_slot} is not visible")

    cursor_x, cursor_y, _cursor_z = selector_world_center(start_slot)
    path = [start_slot]
    for direction in directions:
        delta_x, delta_y = _runtime_flick_delta(direction)
        cursor_x += delta_x
        cursor_y += delta_y
        hovered_slot = next(
            (
                slot
                for slot in visible_slots
                if _runtime_slot_contains_world_point(slot, cursor_x, cursor_y)
            ),
            None,
        )
        if hovered_slot is not None and hovered_slot != path[-1]:
            path.append(hovered_slot)
    return path


def slot_runtime_flick_path_between(
    start_slot: int,
    target_slot: int,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> list[int]:
    visible_slots = normalize_visible_slots(
        visible_slots,
        visible_count=visible_count,
    )
    for label, slot in (("start", start_slot), ("target", target_slot)):
        if slot < 0 or slot >= CUSTOM_PACKAGE_SLOT_COUNT:
            raise ValueError(
                f"{label} slot must be in 0..{CUSTOM_PACKAGE_SLOT_COUNT - 1}, got {slot}"
            )
    if start_slot not in visible_slots:
        raise ValueError(f"start slot {start_slot} is not visible")
    if target_slot not in visible_slots:
        raise ValueError(f"target slot {target_slot} is not visible")
    if start_slot == target_slot:
        return [start_slot]

    queue: deque[list[int]] = deque([[start_slot]])
    seen = {start_slot}
    while queue:
        path = queue.popleft()
        current_slot = path[-1]
        for direction in CUSTOM_SSS_RUNTIME_DIRECTION_ORDER:
            next_slot = custom_sss_runtime_flick_neighbor(
                current_slot,
                direction,
                visible_slots=visible_slots,
            )
            if next_slot is None or next_slot in seen:
                continue
            next_path = [*path, next_slot]
            if next_slot == target_slot:
                return next_path
            seen.add(next_slot)
            queue.append(next_path)

    raise ValueError(f"No runtime flick path found from slot {start_slot} to slot {target_slot}")


def runtime_flick_direction_between(
    start_slot: int,
    target_slot: int,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> str:
    for direction in CUSTOM_SSS_RUNTIME_DIRECTION_ORDER:
        if (
            custom_sss_runtime_flick_neighbor(
                start_slot,
                direction,
                visible_slots=visible_slots,
                visible_count=visible_count,
            )
            == target_slot
        ):
            return direction
    raise ValueError(f"No runtime flick direction from slot {start_slot} to {target_slot}")


def slot_path_between(
    start_slot: int,
    target_slot: int,
    *,
    visible_slots: tuple[int, ...] | list[int] | None = None,
    visible_count: int = CUSTOM_PACKAGE_SLOT_COUNT,
) -> list[int]:
    visible_slots = normalize_visible_slots(
        visible_slots,
        visible_count=visible_count,
    )
    for label, slot in (("start", start_slot), ("target", target_slot)):
        if slot < 0 or slot >= CUSTOM_PACKAGE_SLOT_COUNT:
            raise ValueError(
                f"{label} slot must be in 0..{CUSTOM_PACKAGE_SLOT_COUNT - 1}, got {slot}"
            )
    if start_slot not in visible_slots:
        raise ValueError(f"start slot {start_slot} is not visible")
    if target_slot not in visible_slots:
        raise ValueError(f"target slot {target_slot} is not visible")
    if start_slot == target_slot:
        return [start_slot]

    queue: deque[list[int]] = deque([[start_slot]])
    seen = {start_slot}
    while queue:
        path = queue.popleft()
        current_slot = path[-1]
        for direction in ("down", "right", "left", "up"):
            next_slot = custom_sss_neighbor(
                current_slot,
                direction,
                visible_slots=visible_slots,
            )
            if next_slot is None or next_slot in seen:
                continue
            next_path = [*path, next_slot]
            if next_slot == target_slot:
                return next_path
            seen.add(next_slot)
            queue.append(next_path)

    raise ValueError(f"No selector path found from slot {start_slot} to slot {target_slot}")


def parse_c_tile_positions(source_path: Path) -> tuple[tuple[float, float], ...]:
    """Read an old C fallback layout table when present.

    Runtime package SSS rendering is now owned by vanilla SSS JObjs. This helper
    remains for old artifacts and will raise on current decomp sources.
    """

    text = source_path.read_text()
    match = re.search(
        r"grCustomStageSssTextPosBySlot\s*\[[^\]]+\]\s*=\s*\{(?P<body>.*?)\};",
        text,
        flags=re.S,
    )
    if match is None:
        raise ValueError(f"could not find grCustomStageSssTextPosBySlot in {source_path}")
    positions = [
        (float(x), float(y))
        for x, y in re.findall(
            r"\{\s*([0-9]+(?:\.[0-9]+)?)F?\s*,\s*([0-9]+(?:\.[0-9]+)?)F?\s*\}",
            match.group("body"),
        )
    ]
    if len(positions) != CUSTOM_SSS_SLOT_COUNT:
        raise ValueError(
            f"expected {CUSTOM_SSS_SLOT_COUNT} C tile positions, found {len(positions)}"
        )
    return tuple(positions)
