#!/usr/bin/env -S uv run python
"""Patch source Hyrule Castle 64 visual vertices for mapped editor components."""

from __future__ import annotations

import math
import struct
from typing import Any


DATA_START = 0x20
POSITION_BUFFER = 0xBAE0
POSITION_STRIDE = 6
POSITION_FRAC = 6
POSITION_SCALE = 1 << POSITION_FRAC

# The visible Hyrule stage model is a child JObj whose DObjs share one position
# buffer. These fields are stable for the Akaneia GrOHy.dat source asset.
SOURCE_STAGE_SX = 0.8149999976158142
SOURCE_STAGE_SY = 0.800000011920929
SOURCE_STAGE_SZ = 0.800000011920929
SOURCE_STAGE_TX = 25.100000381469727
SOURCE_STAGE_TY = -29.100000381469727
SOURCE_STAGE_TZ = 0.0


HYRULE64_COMPONENT_VISUALS: dict[str, dict[str, Any]] = {
    "akaneia_hyrule64_main_floor": {
        "x": 13.17,
        "y": -1.6,
        "width": 120.98,
        "height": 4.0,
        "rotation": 0.0,
        "indices": [
            8, 9, 14, 15, 21, 22, 23, 24, 28, 30, 41, 42, 43, 44, 45, 46,
            47, 48, 49, 90, 93, 98, 99, 100, 101, 102, 103, 107, 113, 114,
            156, 162, 166, 168, 185, 186, 187, 188, 189, 190, 191,
        ],
    },
    "akaneia_hyrule64_left_slope": {
        "x": -69.63,
        "y": -17.38,
        "width": 46.2,
        "height": 4.0,
        "rotation": 0.0,
        "indices": [
            9, 10, 26, 27, 29, 30, 88, 89, 104, 105, 108, 109, 110, 111,
            124, 125, 126, 127, 128, 129, 130, 131, 132, 133, 134, 135,
            136, 137,
        ],
    },
    "akaneia_hyrule64_lower_platform": {
        "x": 28.2,
        "y": 22.6,
        "width": 18.0,
        "height": 3.0,
        "rotation": 0.0,
        "indices": [50, 51, 52, 53, 54, 55, 56, 57, 74, 83, 84, 85, 208, 209, 210, 211],
    },
    "akaneia_hyrule64_mid_platform": {
        "x": 46.2,
        "y": 47.0,
        "width": 18.0,
        "height": 3.0,
        "rotation": 0.0,
        "indices": [58, 59, 60, 61, 62, 63, 64, 65, 75, 76, 81, 82, 212, 213, 214, 215],
    },
    "akaneia_hyrule64_top_platform": {
        "x": 28.2,
        "y": 71.4,
        "width": 18.0,
        "height": 3.0,
        "rotation": 0.0,
        "indices": [66, 67, 68, 69, 70, 71, 72, 73, 77, 78, 79, 80, 216, 217, 218, 219],
    },
    "akaneia_hyrule64_tent_roof": {
        "x": 121.3,
        "y": 7.2,
        "width": 20.0,
        "height": 32.0,
        "rotation": 0.0,
        "indices": [33, 34, 35, 36],
    },
    "akaneia_hyrule64_right_walkway": {
        "x": 111.81,
        "y": -29.11,
        "width": 76.72,
        "height": 4.0,
        "rotation": 0.0,
        "indices": [
            92, 93, 99, 101, 102, 107, 112, 113, 114, 115, 138, 139, 140,
            141, 142, 143, 144, 145, 146, 147, 148, 149, 150, 151, 152,
            153, 154, 155, 156, 157, 158, 159, 160, 161, 162, 163, 164,
            165, 166, 167, 168, 169, 170, 171, 172, 173, 174, 175, 176,
            177, 178, 179, 180, 181, 182, 183, 184, 185, 186, 187, 188,
        ],
    },
}

HYRULE64_PLATFORM_VISUALS = HYRULE64_COMPONENT_VISUALS

HYRULE64_COMPONENT_DOBJS: dict[str, tuple[int, ...]] = {
    "akaneia_hyrule64_main_floor": (1, 3, 8, 9),
    "akaneia_hyrule64_left_slope": (5,),
    "akaneia_hyrule64_lower_platform": (2, 12, 13),
    "akaneia_hyrule64_mid_platform": (2, 12, 13),
    "akaneia_hyrule64_top_platform": (2, 12, 13),
    "akaneia_hyrule64_tent_roof": (0, 11),
    "akaneia_hyrule64_right_walkway": (6, 7),
}

# The tower lip and source line 13 boundary do not own a separable source DObj.
# DObj 5 contains a much larger castle-support mesh and is retained by the left
# slope component in the complete template. Standalone lip/boundary insertions
# therefore use bounded editor geometry instead of pulling in the whole DObj.


def _position_file_offset(index: int) -> int:
    return DATA_START + POSITION_BUFFER + int(index) * POSITION_STRIDE


def _read_source_local(buf: bytearray, index: int) -> tuple[float, float, float]:
    offset = _position_file_offset(index)
    return (
        struct.unpack_from(">h", buf, offset + 0x00)[0] / POSITION_SCALE,
        struct.unpack_from(">h", buf, offset + 0x02)[0] / POSITION_SCALE,
        struct.unpack_from(">h", buf, offset + 0x04)[0] / POSITION_SCALE,
    )


def _write_source_local(buf: bytearray, index: int, point: tuple[float, float, float]) -> None:
    offset = _position_file_offset(index)
    for axis, value in enumerate(point):
        encoded = int(round(float(value) * POSITION_SCALE))
        encoded = max(-32768, min(32767, encoded))
        struct.pack_into(">h", buf, offset + axis * 2, encoded)


def _source_local_to_world(point: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = point
    return (
        SOURCE_STAGE_TX + x * SOURCE_STAGE_SX,
        SOURCE_STAGE_TY + y * SOURCE_STAGE_SY,
        SOURCE_STAGE_TZ + z * SOURCE_STAGE_SZ,
    )


def _world_to_source_local(point: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = point
    return (
        (x - SOURCE_STAGE_TX) / SOURCE_STAGE_SX,
        (y - SOURCE_STAGE_TY) / SOURCE_STAGE_SY,
        (z - SOURCE_STAGE_TZ) / SOURCE_STAGE_SZ,
    )


def _component_definition_id(block: dict[str, Any]) -> str:
    component = block.get("component")
    if isinstance(component, dict):
        return str(component.get("definitionId") or component.get("componentId") or component.get("id") or "")
    return str(block.get("type") or "")


def _mapped_component_blocks(stage_def: dict[str, Any]) -> dict[str, dict[str, Any]]:
    mapped: dict[str, dict[str, Any]] = {}
    for block in stage_def.get("blocks", []):
        if not isinstance(block, dict):
            continue
        definition_id = _component_definition_id(block)
        if definition_id not in HYRULE64_COMPONENT_VISUALS or definition_id in mapped:
            continue
        if block.get("visualOnly") is True or block.get("collision") is False:
            continue
        mapped[definition_id] = block
    return mapped


def runtime_source_dobj_indices(stage_def: dict[str, Any]) -> set[int]:
    """Return source DObj indices required by runtime-rendered components."""

    indices: set[int] = set()
    for block in stage_def.get("blocks", []):
        if not isinstance(block, dict):
            continue
        if block.get("visualOnly") is True or block.get("renderInGame") is False:
            continue
        definition_id = _component_definition_id(block)
        indices.update(HYRULE64_COMPONENT_DOBJS.get(definition_id, ()))
    return indices


def _transform_world_point(
    point: tuple[float, float, float],
    *,
    source: dict[str, Any],
    target: dict[str, Any],
) -> tuple[float, float, float]:
    source_x = float(source["x"])
    source_y = float(source["y"])
    source_width = float(source["width"])
    source_height = float(source["height"])
    source_rotation = float(source.get("rotation", 0.0) or 0.0)

    target_x = float(target.get("x", source_x))
    target_y = float(target.get("y", source_y))
    target_width = float(target.get("width", source_width) or source_width)
    target_height = float(target.get("height", source_height) or source_height)
    target_rotation = float(target.get("rotation", source_rotation) or 0.0)

    local_x = point[0] - source_x
    local_y = point[1] - source_y
    scale_x = target_width / source_width if abs(source_width) > 1e-6 else 1.0
    scale_y = target_height / source_height if abs(source_height) > 1e-6 else 1.0
    angle = math.radians(target_rotation - source_rotation)
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    scaled_x = local_x * scale_x
    scaled_y = local_y * scale_y
    return (
        target_x + scaled_x * cos_a - scaled_y * sin_a,
        target_y + scaled_x * sin_a + scaled_y * cos_a,
        point[2],
    )


def _hidden_target(source: dict[str, Any]) -> dict[str, Any]:
    return {
        "x": source["x"],
        "y": -420.0,
        "width": source["width"],
        "height": source["height"],
        "rotation": source.get("rotation", 0.0),
    }


def patch_hyrule64_platform_visuals(dat_bytes: bytes | bytearray, stage_def: dict[str, Any]) -> bytes:
    """Return DAT bytes with mapped Hyrule source meshes following components.

    This intentionally handles only Akaneia Hyrule 64 source vertex clusters
    that are separable in the shared position buffer. Runtime source DObj
    filtering happens in the append step so editor-only decorative meshes do
    not render as stray overlap in-game.
    """

    buf = bytearray(dat_bytes)
    mapped_blocks = _mapped_component_blocks(stage_def)
    required_size = _position_file_offset(max(index for meta in HYRULE64_COMPONENT_VISUALS.values() for index in meta["indices"])) + POSITION_STRIDE
    if len(buf) < required_size:
        raise ValueError("Hyrule source DAT is too small for known platform visual buffer")

    for definition_id, source in HYRULE64_COMPONENT_VISUALS.items():
        target = mapped_blocks.get(definition_id) or _hidden_target(source)
        for index in source["indices"]:
            source_local = _read_source_local(buf, index)
            source_world = _source_local_to_world(source_local)
            target_world = _transform_world_point(source_world, source=source, target=target)
            _write_source_local(buf, index, _world_to_source_local(target_world))

    return bytes(buf)
