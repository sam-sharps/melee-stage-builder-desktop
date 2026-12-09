#!/usr/bin/env -S uv run python
"""Render deterministic Stage Editor geometry previews for the custom SSS."""

from __future__ import annotations

import math
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Mapping
from functools import lru_cache

from PIL import Image, ImageColor, ImageDraw

STAGE_EDITOR = Path(__file__).resolve().parents[1] / "stage-editor"
if str(STAGE_EDITOR) not in sys.path:
    sys.path.insert(0, str(STAGE_EDITOR))

from component_schema import block_has_gameplay_collision  # noqa: E402


STAGE_ICON_WIDTH = 320
STAGE_ICON_HEIGHT = 240
STAGE_ICON_RENDER_VERSION = 6

BACKGROUND = (26, 26, 46, 255)
MINOR_GRID = (255, 255, 255, 13)
AXIS_GRID = (255, 255, 255, 51)
ORIGIN = (255, 255, 255, 102)
FLOOR_COLLISION = (99, 230, 190, 242)
DROP_COLLISION = (255, 210, 92, 242)
WALL_COLLISION = (255, 142, 142, 242)
CEILING_COLLISION = (170, 190, 255, 242)


def _number(value: object, fallback: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return number if math.isfinite(number) else fallback


def _block_color(block: Mapping[str, object]) -> tuple[int, int, int, int]:
    value = block.get("color") or "#8a9f79"
    try:
        red, green, blue = ImageColor.getrgb(str(value))[:3]
    except ValueError:
        red, green, blue = (138, 159, 121)
    return red, green, blue, 220


def _lighten(color: tuple[int, int, int, int], amount: int) -> tuple[int, int, int, int]:
    return tuple(min(255, channel + amount) for channel in color[:3]) + (color[3],)


def _visual_rect(block: Mapping[str, object]) -> tuple[float, float, float, float]:
    x = _number(block.get("x"))
    y = _number(block.get("y"))
    width = max(1.0, abs(_number(block.get("width"), 20.0)))
    collision_height = max(1.0, abs(_number(block.get("height"), 3.0)))
    height = max(1.0, abs(_number(block.get("visualHeight"), collision_height)))
    anchor = str(block.get("visualAnchor") or "center").lower()
    if "visualHeight" in block:
        if anchor == "top":
            y += (collision_height - height) / 2.0
        elif anchor == "bottom":
            y -= (collision_height - height) / 2.0
    return x, y, width, height


def _rotated_rect_points(block: Mapping[str, object]) -> list[tuple[float, float]]:
    x, y, width, height = _visual_rect(block)
    angle = math.radians(_number(block.get("rotation")))
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    return [
        (x + px * cos_a - py * sin_a, y + px * sin_a + py * cos_a)
        for px, py in (
            (-width / 2.0, -height / 2.0),
            (width / 2.0, -height / 2.0),
            (width / 2.0, height / 2.0),
            (-width / 2.0, height / 2.0),
        )
    ]


def _plain_collision_segments(
    block: Mapping[str, object],
) -> list[tuple[tuple[float, float], tuple[float, float], Mapping[str, object]]]:
    segments = block.get("collisionSegments")
    if not isinstance(segments, list) or not segments:
        return []

    x = _number(block.get("x"))
    y = _number(block.get("y"))
    width = _number(block.get("width"), 1.0)
    height = _number(block.get("height"), 1.0)
    reference_width = _number(block.get("collisionReferenceWidth"), width) or 1.0
    reference_height = _number(block.get("collisionReferenceHeight"), height) or 1.0
    rotation = _number(block.get("rotation"))
    reference_rotation = _number(block.get("collisionReferenceRotation"))
    angle = math.radians(rotation - reference_rotation)
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    scale_x = width / reference_width
    scale_y = height / reference_height

    def transform(raw_point: object) -> tuple[float, float]:
        if not isinstance(raw_point, (list, tuple)) or len(raw_point) < 2:
            return x, y
        point_x = _number(raw_point[0]) * scale_x
        point_y = _number(raw_point[1]) * scale_y
        return (
            x + point_x * cos_a - point_y * sin_a,
            y + point_x * sin_a + point_y * cos_a,
        )

    result = []
    for segment in segments:
        if not isinstance(segment, Mapping):
            continue
        result.append((transform(segment.get("from")), transform(segment.get("to")), segment))
    return result


def _shape_warp(block: Mapping[str, object]):
    """Map complete line segments through the shared, pre-affine shape cage."""
    raw_shape = block.get("shape")
    if raw_shape is None:
        return lambda a, b: [(a, b)]
    stage_editor = str(Path(__file__).resolve().parents[1] / "stage-editor")
    if stage_editor not in sys.path:
        sys.path.insert(0, stage_editor)
    from component_shape import map_shape, normalize_shape

    shape = normalize_shape(raw_shape)
    x, y = _number(block.get("x")), _number(block.get("y"))
    angle = math.radians(_number(block.get("rotation")))
    c, s = math.cos(angle), math.sin(angle)

    def local(p):
        dx, dy = p[0] - x, p[1] - y
        return dx * c + dy * s, -dx * s + dy * c

    points = [local(p) for a, b, _ in _plain_collision_segments(block) for p in (a, b)]
    width = abs(_number(block.get("width"), 20)) or 1
    height = abs(_number(block.get("height"), 3)) or 1
    left, right = (min(p[0] for p in points), max(p[0] for p in points)) if points else (-width / 2, width / 2)
    bottom, top = (min(p[1] for p in points), max(p[1] for p in points)) if points else (-height / 2, height / 2)
    # Same origin-centred collapsed-axis fallback as both editors/runtime.
    if right - left < 1e-4:
        left, right = -width / 2, width / 2
    if top - bottom < 1e-4:
        bottom, top = -height / 2, height / 2

    def normalized(p):
        px, py = local(p)
        return ((px - left) / (right - left), (py - bottom) / (top - bottom))

    def world(p):
        px, py = map_shape(shape, p)
        px, py = left + px * (right - left), bottom + py * (top - bottom)
        return x + px * c - py * s, y + px * s + py * c

    def warp(a, b):
        a, b = normalized(a), normalized(b)
        dx, dy = b[0] - a[0], b[1] - a[1]
        cuts = [0., 1.]
        edges = [(shape["points"][t[i]][:2], shape["points"][t[(i + 1) % 3]][:2])
                 for t in shape["triangles"] for i in range(3)]
        # Outside artwork uses A(p)+F(clamp(p))-A(clamp(p)). Each boundary
        # control projects an outward ray separating its affine exterior strips.
        for p in shape["points"]:
            if p[0] in (0, 1):
                outside = min(-1., a[0] - 1, b[0] - 1) if p[0] == 0 else max(2., a[0] + 1, b[0] + 1)
                edges.append((p[:2], (outside, p[1])))
            if p[1] in (0, 1):
                outside = min(-1., a[1] - 1, b[1] - 1) if p[1] == 0 else max(2., a[1] + 1, b[1] + 1)
                edges.append((p[:2], (p[0], outside)))
        for p, q in edges:
            ex, ey = q[0] - p[0], q[1] - p[1]
            determinant = dx * ey - dy * ex
            if abs(determinant) < 1e-12:
                continue
            px, py = p[0] - a[0], p[1] - a[1]
            fraction = (px * ey - py * ex) / determinant
            edge_fraction = (px * dy - py * dx) / determinant
            if 1e-6 < fraction < 1 - 1e-6 and -1e-6 <= edge_fraction <= 1 + 1e-6:
                cuts.append(fraction)
        unique = []
        for fraction in sorted(cuts):
            if not unique or fraction - unique[-1] > 1e-6:
                unique.append(fraction)
        warped = [world((a[0] + dx * f, a[1] + dy * f)) for f in unique]
        return list(zip(warped, warped[1:]))

    return warp


def _collision_segments(block: Mapping[str, object]):
    warp = _shape_warp(block)
    return [(p, q, segment) for a, b, segment in _plain_collision_segments(block)
            for p, q in warp(a, b)]


def _visual_outline(block: Mapping[str, object]):
    corners = _rotated_rect_points(block)
    warp = _shape_warp(block)
    return [p for i, a in enumerate(corners)
            for p, _ in warp(a, corners[(i + 1) % len(corners)])]


def _is_actor(block: Mapping[str, object]) -> bool:
    component = block.get("component")
    return isinstance(component, Mapping) and component.get("kind") == "actor"


@lru_cache(maxsize=32)
def _actor_mesh(visual_json: str, width: float, height: float,
                inventory_path: str, inventory_mtime: int) -> dict:
    # Share the browser's exact ownership selector, including the tornado's
    # separate item root. Never substitute collision or an actor bounding box.
    from web_api import mesh_geometry

    visual = json.loads(visual_json)
    inventory = json.loads(Path(inventory_path).read_text())
    return mesh_geometry("actor_icon", {"visual": visual,
                         "block": {"width": width, "height": height}}, inventory)


def _actor_triangles(block: Mapping[str, object]) -> list[list[tuple[float, float]]]:
    if not _is_actor(block):
        return []
    from web_api import _inventory_name

    visual = block["component"].get("visual", {})
    name = _inventory_name(visual)
    if name is None:
        return []
    inventory = STAGE_EDITOR / "components/assets" / name
    if not inventory.is_file():
        return []
    geometry = _actor_mesh(json.dumps(visual, sort_keys=True),
                           _number(block.get("width"), 1),
                           _number(block.get("height"), 1),
                           str(inventory), inventory.stat().st_mtime_ns)
    if geometry.get("source") != "mesh":
        return []
    angle = math.radians(_number(block.get("rotation")))
    c, s = math.cos(angle), math.sin(angle)
    x, y = _number(block.get("x")), _number(block.get("y"))
    return [[(x + tri[i] * c - tri[i + 1] * s,
              y + tri[i] * s + tri[i + 1] * c) for i in (0, 2, 4)]
            for tri in geometry.get("triangles", []) if len(tri) >= 6]


def _render_layer(block: Mapping[str, object]) -> int:
    if not _is_actor(block):
        return 1
    return 0 if block["component"].get("visual", {}).get("renderLayer") == "background" else 2


def _collision_color(segment: Mapping[str, object]) -> tuple[int, int, int, int]:
    direction = str(segment.get("direction") or "floor").lower()
    flags = int(_number(segment.get("loFlags", segment.get("lo_flags", 0))))
    if direction == "ceiling":
        return CEILING_COLLISION
    if "wall" in direction:
        return WALL_COLLISION
    if bool(segment.get("dropThrough")) or flags & 0x0100:
        return DROP_COLLISION
    return FLOOR_COLLISION


def _stage_view(blocks: list[Mapping[str, object]]) -> tuple[float, float, float, float]:
    points: list[tuple[float, float]] = []
    for block in blocks:
        if not _preview_block(block):
            continue
        if _is_actor(block):
            points.extend(point for triangle in _actor_triangles(block) for point in triangle)
            continue
        segments = _collision_segments(block)
        if segments:
            for start, end, _segment in segments:
                points.extend((start, end))
        else:
            points.extend(_visual_outline(block))

    if points:
        min_x = min(point[0] for point in points)
        max_x = max(point[0] for point in points)
        min_y = min(point[1] for point in points)
        max_y = max(point[1] for point in points)
    else:
        min_x, max_x, min_y, max_y = -100.0, 100.0, -55.0, 85.0

    width = max(1.0, max_x - min_x)
    height = max(1.0, max_y - min_y)
    min_x -= max(14.0, width * 0.10)
    max_x += max(14.0, width * 0.10)
    min_y -= max(10.0, height * 0.14)
    max_y += max(10.0, height * 0.14)

    view_width = max_x - min_x
    view_height = max_y - min_y
    target_ratio = STAGE_ICON_WIDTH / STAGE_ICON_HEIGHT
    if view_width / view_height < target_ratio:
        expansion = (view_height * target_ratio - view_width) / 2.0
        min_x -= expansion
        max_x += expansion
    else:
        expansion = (view_width / target_ratio - view_height) / 2.0
        min_y -= expansion
        max_y += expansion
    return min_x, max_x, min_y, max_y


def _preview_block(block: Mapping[str, object]) -> bool:
    # These are playable-layout diagrams. A scenery bounding box is not its
    # mesh outline and must neither look like a floor nor shrink the terrain.
    return (
        not block.get("hidden")
        and block.get("_runtimeEditorPalette") is not True
        and (block_has_gameplay_collision(block) or _is_actor(block))
    )


def render_stage_icon(
    stage_data: Mapping[str, object],
    output_path: Path,
    *,
    force: bool = False,
) -> Path:
    """Render a 4:3 editor-like stage preview to ``output_path``."""
    if output_path.is_file() and not force:
        return output_path

    raw_blocks = stage_data.get("blocks")
    blocks = (
        [
            block
            for block in raw_blocks
            if isinstance(block, Mapping)
            and _preview_block(block)
        ]
        if isinstance(raw_blocks, list)
        else []
    )
    min_x, max_x, min_y, max_y = _stage_view(blocks)
    image = Image.new("RGBA", (STAGE_ICON_WIDTH, STAGE_ICON_HEIGHT), BACKGROUND)
    draw = ImageDraw.Draw(image, "RGBA")
    margin = 10
    scale = min(
        (STAGE_ICON_WIDTH - margin * 2) / max(1.0, max_x - min_x),
        (STAGE_ICON_HEIGHT - margin * 2) / max(1.0, max_y - min_y),
    )
    content_width = (max_x - min_x) * scale
    content_height = (max_y - min_y) * scale
    offset_x = (STAGE_ICON_WIDTH - content_width) / 2.0
    offset_y = (STAGE_ICON_HEIGHT - content_height) / 2.0

    def screen(point: tuple[float, float]) -> tuple[float, float]:
        return (
            offset_x + (point[0] - min_x) * scale,
            offset_y + (max_y - point[1]) * scale,
        )

    grid_step = 10.0
    while grid_step * scale < 8.0:
        grid_step *= 2.0
    first_grid_x = math.ceil(min_x / grid_step) * grid_step
    first_grid_y = math.ceil(min_y / grid_step) * grid_step
    grid_x = first_grid_x
    while grid_x <= max_x:
        color = AXIS_GRID if abs(grid_x) < 1e-6 else MINOR_GRID
        start = screen((grid_x, min_y))
        end = screen((grid_x, max_y))
        draw.line((start, end), fill=color, width=1)
        grid_x += grid_step
    grid_y = first_grid_y
    while grid_y <= max_y:
        color = AXIS_GRID if abs(grid_y) < 1e-6 else MINOR_GRID
        start = screen((min_x, grid_y))
        end = screen((max_x, grid_y))
        draw.line((start, end), fill=color, width=1)
        grid_y += grid_step
    if min_x <= 0 <= max_x and min_y <= 0 <= max_y:
        origin = screen((0.0, 0.0))
        radius = 2.5
        draw.ellipse(
            (origin[0] - radius, origin[1] - radius, origin[0] + radius, origin[1] + radius),
            fill=ORIGIN,
        )

    for block in sorted(blocks, key=_render_layer):
        color = _block_color(block)
        if _is_actor(block):
            for triangle in _actor_triangles(block):
                draw.polygon([screen(point) for point in triangle], fill=color)
            continue
        segments = _collision_segments(block)
        if segments:
            for start, end, segment in segments:
                start_screen = screen(start)
                end_screen = screen(end)
                draw.line(
                    (start_screen, end_screen),
                    fill=_lighten(color, 38),
                    width=6,
                    joint="curve",
                )
                draw.line(
                    (start_screen, end_screen),
                    fill=_collision_color(segment),
                    width=2,
                    joint="curve",
                )
            continue

        world_points = _visual_outline(block)
        points = [screen(point) for point in world_points]
        draw.polygon(points, fill=color)
        draw.line(points + [points[0]], fill=_lighten(color, 42), width=1, joint="curve")
        corners = _rotated_rect_points(block)
        top_color = DROP_COLLISION if bool(block.get("dropThrough")) else FLOOR_COLLISION
        for a, b in _shape_warp(block)(corners[3], corners[2]):
            draw.line((screen(a), screen(b)), fill=top_color, width=2)
            if bool(block.get("dropThrough")):
                draw.line((screen(a), screen(b)), fill=(255, 255, 255, 82), width=1)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w+b",
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            image.convert("RGB").save(temporary_file, format="PNG", optimize=True)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, output_path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return output_path
