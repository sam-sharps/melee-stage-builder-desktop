#!/usr/bin/env -S uv run python
"""
Stage patcher: modifies the original Battlefield DAT in-place.

Instead of building a DAT from scratch (which crashes because the game
expects structures like map_ptcl, yakumono_param, itemdata, etc.), we
patch the original Battlefield DAT — replacing only the collision data
and general points (spawns, blast zones, camera bounds) while keeping
everything else intact.

The collision data region in GrNBa.dat is contiguous:
  vertex array | line array | joint array | MapCollData header
We overwrite these arrays with our custom collision and zero-pad any
remaining space if our arrays are smaller than the originals.

General points (spawns, blast zones, camera bounds) are stored as a
JObj sibling chain under model descriptor 0's root JObj in the map_head.
The chain layout (confirmed on Battlefield and Yoshi's Story) is:
  child[0]: stage center height
  child[1]: camera bounds top-left  (tx=left,  ty=top)
  child[2]: camera bounds bot-right (tx=right, ty=bottom)
  child[3]: blast zone top-left     (tx=left,  ty=top)
  child[4]: blast zone bot-right    (tx=right, ty=bottom)
  child[5+]: spawn / respawn / item positions
"""

import math
import os
import struct
import sys
from pathlib import Path

from component_schema import block_has_gameplay_collision, component_kind
from neutral_stage_prefabs import (
    NEUTRAL_BASE_STAGE_BY_TYPE,
    neutral_base_definition_for_type,
    neutral_base_stage_for_type,
    neutral_base_visual_descriptor,
)
from stage_templates import STAGE_TEMPLATE_SPECS, normalize_stage_id
from texture_extractor import TextureBundle, extract_platform_texture


# ================================================================= constants

DATA_START = 0x20  # DAT header size
DAT_ALIGNMENT = 0x20

# Collision line direction flags
DIR_FLOOR = 0x0001
DIR_CEILING = 0x0002
DIR_RWALL = 0x0004
DIR_LWALL = 0x0008
FLAG_PLATFORM = 0x0100  # drop-through
FLAG_LEDGE = 0x0200     # ledge-grab


# ===================================================== binary read helpers

def _u32(buf, off):
    return struct.unpack_from(">I", buf, off)[0]

def _s32(buf, off):
    return struct.unpack_from(">i", buf, off)[0]

def _s16(buf, off):
    return struct.unpack_from(">h", buf, off)[0]

def _f32(buf, off):
    return struct.unpack_from(">f", buf, off)[0]

def _read_cstring(buf, off):
    end = buf.index(b"\x00", off)
    return buf[off:end].decode("ascii")


def _align_up(value, alignment=DAT_ALIGNMENT):
    return (value + alignment - 1) & ~(alignment - 1)


def _pad_bytearray(buf, alignment=DAT_ALIGNMENT):
    padding = _align_up(len(buf), alignment) - len(buf)
    if padding > 0:
        buf.extend(b"\x00" * padding)
    return padding


def _append_data_block(dat, append_data, extra_relocs=()):
    """Return a DAT with bytes appended to the data block.

    The DAT format stores relocation/root/extern/string tables after the data
    block.  Growing the block therefore requires rebuilding that tail at its
    new location and updating the header; callers can then write pointers into
    either the original or appended block.
    """
    if not append_data:
        return bytearray(dat)

    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    root_count = _u32(dat, 0x0C)
    extern_count = _u32(dat, 0x10)

    reloc_table_start = DATA_START + data_block_size
    root_table_start = reloc_table_start + reloc_count * 4
    extern_table_start = root_table_start + root_count * 8
    string_table_start = extern_table_start + extern_count * 8

    old_data = bytes(dat[DATA_START : DATA_START + data_block_size])
    tail = bytes(dat[root_table_start:])
    relocs = {
        _u32(dat, reloc_table_start + index * 4)
        for index in range(reloc_count)
    }
    relocs.update(int(item) for item in extra_relocs)
    reloc_bytes = b"".join(struct.pack(">I", item) for item in sorted(relocs))

    append_data = bytearray(append_data)
    _pad_bytearray(append_data)

    new_dat = bytearray(dat[:DATA_START])
    new_dat += old_data
    new_dat += append_data
    new_dat += reloc_bytes
    new_dat += tail
    _pad_bytearray(new_dat)

    struct.pack_into(">I", new_dat, 0x00, len(new_dat))
    struct.pack_into(">I", new_dat, 0x04, data_block_size + len(append_data))
    struct.pack_into(">I", new_dat, 0x08, len(relocs))
    return new_dat


# ============================================= collision generation

MATERIAL_MAP = {
    "basic": 0,
    "wood": 4,
    "stone": 0,
    "metal": 6,
    "grass": 3,
    "dirt": 2,
    "rock": 0,
    "ice": 12,
    "rubber": 2,
}

_NATIVE_YOSHI_PLATFORM_MATERIAL = 0x12
_NATIVE_YOSHI_PLATFORM_TYPES = {
    "yoshis_story_left_platform",
    "yoshis_story_right_platform",
    "yoshis_story_top_platform",
}

CUSTOM_TRACTION_MATERIAL_BASE = 20
CUSTOM_TRACTION_LEVELS = (
    0.05,
    0.10,
    0.20,
    0.35,
    0.50,
    0.70,
    0.90,
    1.00,
    1.15,
    1.30,
    1.50,
    1.75,
)
CUSTOM_TRACTION_EPSILON = 1e-6
DEFAULT_TRACTION = 1.0
DEFAULT_MOTION_PERIOD = 240
MAX_MOTION_PATH_POINTS = 4

COLLISION_SIGNATURE_SCHEMA = "melee.collision_signature/v1"
COLLISION_SIGNATURE_ALGORITHM = "fnv1a64-mapcoll-v1-f32be"
_FNV1A64_OFFSET = 0xCBF29CE484222325
_FNV1A64_PRIME = 0x100000001B3


def custom_traction_level_index(traction):
    """Return the supported runtime traction index, or None if unsupported."""
    try:
        value = float(traction)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    for index, level in enumerate(CUSTOM_TRACTION_LEVELS):
        if abs(level - value) <= CUSTOM_TRACTION_EPSILON:
            return index
    return None


def custom_traction_material_id(traction):
    """Return the reserved material byte for a supported traction multiplier."""
    index = custom_traction_level_index(traction)
    if index is None:
        return None
    return CUSTOM_TRACTION_MATERIAL_BASE + index


def _unsupported_traction_error(traction):
    supported = ", ".join(f"{value:g}" for value in CUSTOM_TRACTION_LEVELS)
    return ValueError(
        f"Unsupported block traction {traction!r}; "
        f"supported traction levels are: {supported}"
    )


def material_byte_for_block(block):
    traction = block.get("traction")
    if traction is not None:
        if isinstance(traction, bool) or not isinstance(traction, (int, float)):
            raise _unsupported_traction_error(traction)
        try:
            traction_value = float(traction)
        except (TypeError, ValueError):
            raise _unsupported_traction_error(traction) from None
        if not math.isfinite(traction_value):
            raise _unsupported_traction_error(traction)
        traction_index = custom_traction_level_index(traction_value)
        if traction_index is None:
            raise _unsupported_traction_error(traction)
        if (
            abs(CUSTOM_TRACTION_LEVELS[traction_index] - DEFAULT_TRACTION)
            > CUSTOM_TRACTION_EPSILON
        ):
            return (CUSTOM_TRACTION_MATERIAL_BASE + traction_index) & 0xFF

    material = block.get("material", 0)
    if (
        block.get("type") in _NATIVE_YOSHI_PLATFORM_TYPES
        and material in (None, "native", "wood", 4)
    ):
        return _NATIVE_YOSHI_PLATFORM_MATERIAL
    if isinstance(material, str):
        material = MATERIAL_MAP.get(material, 0)
    return material & 0xFF


def _yoshi_collision_material_byte(block, base_stage_id):
    material = block.get("material", 0)
    if (
        normalize_stage_id(base_stage_id) == "yoshis_story"
        and block.get("type") in SURFACE_ONLY_TYPES
        and block.get("texture") == _YOSHI_STORY_PLATFORM_TEXTURE
        and float(block.get("y", 0.0) or 0.0) <= 10.0
        and material in (None, "wood", 4)
    ):
        return _NATIVE_YOSHI_PLATFORM_MATERIAL
    return material_byte_for_block(block)


def _line_block_metadata(block_index, block, edge=None):
    return {
        "_block_index": block_index,
        "_block_type": block.get("type", "solid"),
        "_block_x": float(block.get("x", 0.0) or 0.0),
        "_block_y": float(block.get("y", 0.0) or 0.0),
        "_block_texture": block.get("texture"),
        "_edge": edge,
    }


def _source_collision_topology_key(block_index, block):
    """Namespace source line IDs by their source asset and assembly transform.

    Source stage line IDs are local to a DAT.  Different prefabs routinely use
    the same small integers, so a bare ``sourceLineId`` cannot identify a line
    after components are composed.  Components from one unchanged source-stage
    assembly intentionally share a key; independently moved copies do not.
    """

    component = block.get("component")
    if not isinstance(component, dict):
        return ("block", block_index)

    explicit_group = block.get("collisionTopologyGroup")
    if explicit_group in (None, ""):
        explicit_group = component.get("collisionTopologyGroup")
    if explicit_group not in (None, ""):
        return ("explicit", str(explicit_group))

    source = component.get("source")
    visual = component.get("visual")
    if not isinstance(source, dict) or not isinstance(visual, dict):
        return ("block", block_index)
    source_id = source.get("file") or source.get("sourceDat") or source.get("stageId")
    source_transform = visual.get("sourceTransform")
    if not source_id or not isinstance(source_transform, dict):
        return ("block", block_index)

    source_width = float(source_transform.get("width", block.get("width", 1.0)) or 1.0)
    source_height = float(source_transform.get("height", block.get("height", 1.0)) or 1.0)
    scale_x = float(block.get("width", source_width) or source_width) / source_width
    scale_y = float(block.get("height", source_height) or source_height) / source_height
    source_x = float(source_transform.get("x", block.get("x", 0.0)) or 0.0)
    source_y = float(source_transform.get("y", block.get("y", 0.0)) or 0.0)
    offset_x = float(block.get("x", source_x) or 0.0) - source_x * scale_x
    offset_y = float(block.get("y", source_y) or 0.0) - source_y * scale_y
    rotation_delta = float(block.get("rotation", 0.0) or 0.0) - float(
        source_transform.get("rotation", 0.0) or 0.0
    )
    return (
        "source",
        str(source_id),
        round(scale_x, 6),
        round(scale_y, 6),
        round(offset_x, 5),
        round(offset_y, 5),
        round(rotation_delta, 5),
    )


def _explicit_collision_segments(block):
    segments = block.get("collisionSegments")
    if not isinstance(segments, list):
        return []
    return [segment for segment in segments if isinstance(segment, dict)]


def _collision_segment_direction(segment):
    raw = segment.get("direction") or segment.get("kind") or "floor"
    if isinstance(raw, int):
        if raw in (DIR_FLOOR, DIR_CEILING, DIR_RWALL, DIR_LWALL):
            return raw
        return DIR_FLOOR
    direction = str(raw).lower()
    return {
        "floor": DIR_FLOOR,
        "ceiling": DIR_CEILING,
        "ceil": DIR_CEILING,
        "rwall": DIR_RWALL,
        "right_wall": DIR_RWALL,
        "rightwall": DIR_RWALL,
        "lwall": DIR_LWALL,
        "left_wall": DIR_LWALL,
        "leftwall": DIR_LWALL,
    }.get(direction, DIR_FLOOR)


def _collision_segment_lo_flags(segment, block):
    raw = segment.get("loFlags", segment.get("lo_flags"))
    if segment.get("inheritMaterial") is True:
        property_flags = segment.get("propertyFlags")
        if property_flags is None and raw is not None:
            property_flags = (int(raw) >> 8) & 0xFF
        property_flags = int(property_flags or 0) & 0xFF
        surface_overrides = block.get("_surfaceOverrides")
        if isinstance(surface_overrides, dict):
            if surface_overrides.get("dropThrough"):
                if block.get("dropThrough", False):
                    property_flags |= 0x01
                else:
                    property_flags &= ~0x01
            if surface_overrides.get("ledgeGrab"):
                if block.get("ledgeGrab", False):
                    property_flags |= 0x02
                else:
                    property_flags &= ~0x02

        traction = block.get("traction")
        material = block.get("material", "native")
        if traction is not None or material != "native":
            material_byte = material_byte_for_block(block)
        else:
            material_byte = int(segment.get("sourceMaterial", 0)) & 0xFF
        return ((property_flags << 8) | material_byte) & 0xFFFF
    if raw is not None:
        return int(raw) & 0xFFFF
    mat_byte = material_byte_for_block({"material": segment.get("material", block.get("material", 0))})
    lo = mat_byte
    if segment.get("dropThrough", block.get("dropThrough", False)):
        lo |= 0x0100
    if segment.get("ledgeGrab", block.get("ledgeGrab", False)):
        lo |= 0x0200
    return lo & 0xFFFF


def _collision_segment_point(segment, key):
    raw = segment.get(key)
    if raw is None and key == "from":
        raw = segment.get("start")
    if raw is None and key == "to":
        raw = segment.get("end")
    if isinstance(raw, dict):
        return float(raw.get("x", 0.0)), float(raw.get("y", 0.0))
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        return float(raw[0]), float(raw[1])
    raise ValueError(f"collision segment is missing {key!r} point")


def _explicit_segment_edge_for_block(block, segment, motion=None):
    x = float(block["x"])
    y = float(block["y"])
    w = float(block["width"])
    h = float(block["height"])
    rotation = float(block.get("rotation", 0) or 0.0)
    reference_width = float(block.get("collisionReferenceWidth") or w or 1.0)
    reference_height = float(block.get("collisionReferenceHeight") or h or 1.0)
    reference_rotation = float(block.get("collisionReferenceRotation", rotation) or 0.0)
    scale_x = w / reference_width if abs(reference_width) > 1e-6 else 1.0
    scale_y = h / reference_height if abs(reference_height) > 1e-6 else 1.0
    angle = math.radians(rotation - reference_rotation)
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)

    def transform(point):
        local_x = float(point[0]) * scale_x
        local_y = float(point[1]) * scale_y
        rotated = (
            local_x * cos_a - local_y * sin_a,
            local_x * sin_a + local_y * cos_a,
        )
        if motion is not None:
            return rotated
        return x + rotated[0], y + rotated[1]

    return (
        transform(_collision_segment_point(segment, "from")),
        transform(_collision_segment_point(segment, "to")),
        "local" if motion is not None else "world",
    )


def _transformed_segment_direction(block, fallback):
    """Rotate the source line's semantic normal with the whole prefab.

    Vanilla collision topology includes short diagonal connectors that are
    still semantically walls. Reclassifying from edge slope turns those into
    floors even at zero rotation, so rotate the declared source normal instead.
    """
    source_normal = {
        DIR_FLOOR: (0.0, 1.0),
        DIR_CEILING: (0.0, -1.0),
        DIR_RWALL: (1.0, 0.0),
        DIR_LWALL: (-1.0, 0.0),
    }.get(fallback)
    if source_normal is None:
        return fallback
    rotation = float(block.get("rotation", 0.0) or 0.0)
    reference_rotation = float(block.get("collisionReferenceRotation", 0.0) or 0.0)
    angle = math.radians(rotation - reference_rotation)
    cos_a = math.cos(angle)
    sin_a = math.sin(angle)
    normal_x = source_normal[0] * cos_a - source_normal[1] * sin_a
    normal_y = source_normal[0] * sin_a + source_normal[1] * cos_a
    if abs(normal_y) >= abs(normal_x):
        return DIR_FLOOR if normal_y >= 0.0 else DIR_CEILING
    return DIR_RWALL if normal_x >= 0.0 else DIR_LWALL


def _fnv1a64_update(value, data):
    for byte in data:
        value ^= byte
        value = (value * _FNV1A64_PRIME) & 0xFFFFFFFFFFFFFFFF
    return value


def _collision_signature_hash(collision):
    """Return the live MapCollData-compatible FNV-1a collision hash."""
    value = _FNV1A64_OFFSET

    def feed_bytes(data):
        nonlocal value
        value = _fnv1a64_update(value, data)

    def feed_u16(number):
        feed_bytes(struct.pack(">H", int(number) & 0xFFFF))

    def feed_s16(number):
        feed_bytes(struct.pack(">h", int(number)))

    def feed_u32(number):
        feed_bytes(struct.pack(">I", int(number) & 0xFFFFFFFF))

    def feed_f32(number):
        # Hash exactly the bytes written into the DAT and read by Dolphin.
        feed_bytes(struct.pack(">f", float(number)))

    feed_bytes(COLLISION_SIGNATURE_SCHEMA.encode("ascii") + b"\0")
    feed_bytes(COLLISION_SIGNATURE_ALGORITHM.encode("ascii") + b"\0")

    vertices = collision["vertices"]
    lines = collision["lines"]
    joints = collision["joints"]
    feed_u32(len(vertices))
    feed_u32(len(lines))
    for key in (
        "floor_start",
        "floor_count",
        "ceil_start",
        "ceil_count",
        "rwall_start",
        "rwall_count",
        "lwall_start",
        "lwall_count",
        "dyn_start",
        "dyn_count",
    ):
        feed_s16(collision[key])
    feed_u32(len(joints))

    for x, y in vertices:
        feed_f32(x)
        feed_f32(y)

    for line in lines:
        feed_u16(line["v0"])
        feed_u16(line["v1"])
        feed_s16(line.get("prev0", -1))
        feed_s16(line.get("next0", -1))
        feed_s16(line.get("prev1", -1))
        feed_s16(line.get("next1", -1))
        feed_u16(line["hi_flags"])
        feed_u16(line.get("lo_flags", 0))

    for joint in joints:
        for key in (
            "floor_start",
            "floor_count",
            "ceil_start",
            "ceil_count",
            "rwall_start",
            "rwall_count",
            "lwall_start",
            "lwall_count",
            "dyn_start",
            "dyn_count",
        ):
            feed_s16(joint[key])
        for key in ("left", "bottom", "right", "top"):
            feed_f32(joint[key])
        feed_s16(joint["vtx_start"])
        feed_s16(joint["vtx_count"])

    return value


def generate_collision_signature(collision):
    """Summarize authored collision in the same shape Dolphin verifies live."""
    return {
        "schema": COLLISION_SIGNATURE_SCHEMA,
        "algorithm": COLLISION_SIGNATURE_ALGORITHM,
        "hash": f"{_collision_signature_hash(collision):016x}",
        "vertex_count": len(collision["vertices"]),
        "line_count": len(collision["lines"]),
        "joint_count": len(collision["joints"]),
        "floor_start": int(collision["floor_start"]),
        "floor_count": int(collision["floor_count"]),
        "ceiling_start": int(collision["ceil_start"]),
        "ceiling_count": int(collision["ceil_count"]),
        "right_wall_start": int(collision["rwall_start"]),
        "right_wall_count": int(collision["rwall_count"]),
        "left_wall_start": int(collision["lwall_start"]),
        "left_wall_count": int(collision["lwall_count"]),
        "dynamic_start": int(collision["dyn_start"]),
        "dynamic_count": int(collision["dyn_count"]),
    }


def block_has_motion(block):
    motion = block.get("motion")
    return isinstance(motion, dict) and bool(motion.get("type", "linear"))


def _motion_point_xy(point, default_x, default_y):
    if not isinstance(point, dict):
        return default_x, default_y
    if "x" in point or "y" in point:
        return (
            float(point.get("x", default_x) or 0.0),
            float(point.get("y", default_y) or 0.0),
        )
    return (
        default_x + float(point.get("dx", 0.0) or 0.0),
        default_y + float(point.get("dy", 0.0) or 0.0),
    )


def normalize_block_motion(block):
    """Return the runtime motion descriptor for a moving block.

    The first supported runtime pattern is deterministic ping-pong linear
    motion.  Authoring may describe it either as dx/dy, end/endX/endY, or a
    two-point path.  Multi-point paths use up to four absolute or relative
    waypoints and loop over the configured period.
    """
    if not block_has_motion(block):
        return None

    motion = block.get("motion") or {}
    start_x = float(block.get("x", 0.0) or 0.0)
    start_y = float(block.get("y", 0.0) or 0.0)
    end_x = start_x + float(motion.get("dx", 0.0) or 0.0)
    end_y = start_y + float(motion.get("dy", 0.0) or 0.0)
    points = motion.get("points")
    motion_type = str(
        motion.get(
            "type",
            "path" if isinstance(points, list) and len(points) >= 3 else "linear",
        )
    ).lower()

    if motion_type == "path":
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError("Path motion requires at least two points")
        if len(points) > MAX_MOTION_PATH_POINTS:
            raise ValueError(
                "Path motion supports at most "
                f"{MAX_MOTION_PATH_POINTS} points"
            )
        path_points = []
        default_x, default_y = start_x, start_y
        for point in points:
            point_x, point_y = _motion_point_xy(point, default_x, default_y)
            path_points.append({"x": point_x, "y": point_y})
            default_x, default_y = point_x, point_y
        start_x = path_points[0]["x"]
        start_y = path_points[0]["y"]
        end_x = path_points[1]["x"]
        end_y = path_points[1]["y"]
    elif isinstance(points, list) and len(points) >= 2:
        start_x, start_y = _motion_point_xy(points[0], start_x, start_y)
        end_x, end_y = _motion_point_xy(points[1], start_x, start_y)
        path_points = []
    elif isinstance(motion.get("end"), dict):
        end_x, end_y = _motion_point_xy(motion["end"], start_x, start_y)
        path_points = []
    else:
        if "endX" in motion or "endY" in motion:
            end_x = float(motion.get("endX", end_x) or 0.0)
            end_y = float(motion.get("endY", end_y) or 0.0)
        if "x2" in motion or "y2" in motion:
            end_x = float(motion.get("x2", end_x) or 0.0)
            end_y = float(motion.get("y2", end_y) or 0.0)
        path_points = []

    try:
        period = int(motion.get("period", DEFAULT_MOTION_PERIOD))
    except (TypeError, ValueError):
        period = DEFAULT_MOTION_PERIOD
    period = max(period, 2)

    try:
        phase = int(motion.get("phase", 0))
    except (TypeError, ValueError):
        phase = 0

    normalized = {
        "type": "linear",
        "start_x": start_x,
        "start_y": start_y,
        "end_x": end_x,
        "end_y": end_y,
        "period": period,
        "phase": phase % period,
    }
    if motion_type == "path":
        normalized["type"] = "path"
        normalized["path_points"] = path_points
    return normalized

# Editor block types that are platforms (drop-through, no walls/ceiling)
PLATFORM_TYPES = {"bf_plat", "fod_plat", "dl_plat", "small_plat",
                  "ys_plat_side", "ys_plat_top", "platform"}
SURFACE_ONLY_TYPES = {
    "rot_platform",
    "rainbow_cruise_solid_platform",
}


_NATIVE_BATTLEFIELD_LAYOUT = "battlefield"
_NATIVE_BATTLEFIELD_SLOT_ORDER = ("left", "right", "top")

# Stage init maps the x280 landmark JObjs through each base stage's model
# transform before copying spawn/respawn points into stage_info.  Custom stage
# authoring coordinates are world-space, so DAT writes need the inverse scale.
_STAGE_INFO_LANDMARK_SCALE_BY_STAGE_ID = {
    "battlefield": 0.8,
    "dream_land": 1.0,
    "final_destination": 1.0,
    "fountain_of_dreams": 0.75,
    "yoshis_story": 0.7,
}


def runtime_stage_info_scale_for_stage(stage_id):
    normalized = normalize_stage_id(stage_id) or "battlefield"
    return _STAGE_INFO_LANDMARK_SCALE_BY_STAGE_ID.get(normalized, 1.0)


def stage_info_landmark_local_xy(stage_id, x, y):
    scale = runtime_stage_info_scale_for_stage(stage_id)
    if abs(scale) < 0.0001:
        return float(x), float(y)
    return float(x) / scale, float(y) / scale


def stage_info_landmark_world_xy(stage_id, x, y):
    scale = runtime_stage_info_scale_for_stage(stage_id)
    return float(x) * scale, float(y) * scale
_NATIVE_BATTLEFIELD_SLOT_COLLISION_INDEX = {
    "left": 2,
    "top": 3,
    "right": 4,
}
_NATIVE_BATTLEFIELD_NATIVE_PLATFORM_TYPES = {
    "battlefield_left_platform",
    "battlefield_right_platform",
    "battlefield_top_platform",
    "dream_land_left_platform",
    "dream_land_right_platform",
    "dream_land_top_platform",
    "fountain_left_platform",
    "fountain_right_platform",
    "yoshis_story_left_platform",
    "yoshis_story_right_platform",
    "yoshis_story_top_platform",
    "bf_plat",
    "dl_plat",
    "ys_plat_side",
    "ys_plat_top",
}
_EXACT_BATTLEFIELD_PLATFORM_SOURCE = {
    "shared": {
        "dat_filename": "GrNBa.dat",
        "buffers": {
            0x0380: {"size": 0x5A80, "align": 0x20},
            0x5E00: {"size": 0x0640, "align": 0x20},
            0x6440: {"size": 0x20A0, "align": 0x20},
        },
        "vtxdesc_defs": {
            0x9588: 0x0048,
            0x95D0: 0x0030,
            0x9600: 0x0060,
            0x9660: 0x0060,
        },
    },
    "battlefield_left_platform": {
        "jobj_off": 0x1A6E8,
        "line_left": -72.0,
        "line_right": -25.0,
        "line_y": 34.0,
        "default_height": 2.0,
    },
    "battlefield_right_platform": {
        "jobj_off": 0x1A728,
        "line_left": 25.0,
        "line_right": 72.0,
        "line_y": 34.0,
        "default_height": 2.0,
    },
    "battlefield_top_platform": {
        "jobj_off": 0x1A768,
        "line_left": -23.5,
        "line_right": 23.5,
        "line_y": 68.0,
        "default_height": 2.0,
    },
}
_NATIVE_DREAM_PLATFORM_SOURCE = {
    "shared": {
        "dat_filename": "GrOp.dat",
        "buffers": {
            0xE900: {"size": 0x0294, "align": 0x20},
            0xEBA0: {"size": 0x00D8, "align": 0x20},
        },
        "vtxdesc_defs": {
            0xFE18: 0x0060,
            0xFE78: 0x0048,
        },
    },
    "dream_land_left_platform": {
        "jobj_off": 0x10AC8,
        "line_left": -61.39289855957031,
        "line_right": -31.725400924682617,
        "line_y": 30.142099380493164,
    },
    "dream_land_right_platform": {
        "jobj_off": 0x10B48,
        "line_left": 31.70359992980957,
        "line_right": 63.074501037597656,
        "line_y": 30.24250030517578,
    },
    "dream_land_top_platform": {
        "jobj_off": 0x10B08,
        "line_left": -19.01810073852539,
        "line_right": 19.017099380493164,
        "line_y": 51.42530059814453,
    },
}
_NATIVE_FOUNTAIN_PLATFORM_SOURCE = {
    "shared": {
        "dat_filename": "GrIz.dat",
        "buffers": {
            0x0D3DC0: {"size": 0x59C0, "align": 0x20},
            0x0D9780: {"size": 0x3B00, "align": 0x20},
            0x0DD280: {"size": 0x7AEC, "align": 0x20},
        },
        "vtxdesc_defs": {
            0x0E4D6C: 0x0060,
        },
    },
    "fountain_left_platform": {
        "jobj_off": 0x0F47A8,
        "dobj_indices": (0, 1, 2),
        "line_left": -66.0,
        "line_right": -28.0,
        "line_y": 0.0,
    },
    "fountain_right_platform": {
        "jobj_off": 0x0F47E8,
        "dobj_indices": (0, 1, 2),
        "line_left": 28.0,
        "line_right": 66.0,
        "line_y": 0.0,
    },
}
_NATIVE_YOSHI_PLATFORM_SOURCE = {
    "shared": {
        "dat_filename": "GrSt.dat",
        "buffers": {
            0x02E0: {"size": 0x3BC0, "align": 0x20},
            # The shared S16 ST table ends at the first ImageDesc (0x6000).
            # Top-platform display lists reference UV indices through 1817;
            # copying only its first 80 entries makes GX sample later archive
            # structures as texture coordinates, producing diagonal wedges.
            0x3EA0: {"size": 0x2160, "align": 0x20},
        },
        "vtxdesc_defs": {
            0xA1E8: 0x0060,
        },
    },
    "yoshis_story_left_platform": {
        "jobj_off": 0x168C8,
        "side_filter": "left",
        "line_left": -85.0,
        "line_right": -40.0,
        "line_y": 33.5,
        "default_height": 2.0,
    },
    "yoshis_story_right_platform": {
        "jobj_off": 0x168C8,
        "side_filter": "right",
        "line_left": 40.0,
        "line_right": 85.0,
        "line_y": 33.5,
        "default_height": 2.0,
    },
    "yoshis_story_top_platform": {
        "jobj_off": 0x16888,
        "line_left": -22.5,
        "line_right": 22.5,
        "line_y": 60.0,
        "default_height": 2.0,
    },
}


def _canonical_native_battlefield_piece(block, slot):
    """Resolve a block to a supported exact-piece source for Battlefield."""
    btype = block.get("type")
    if btype in {
        "battlefield_left_platform",
        "battlefield_right_platform",
        "battlefield_top_platform",
        "dream_land_left_platform",
        "dream_land_right_platform",
        "dream_land_top_platform",
        "fountain_left_platform",
        "fountain_right_platform",
        "yoshis_story_left_platform",
        "yoshis_story_right_platform",
        "yoshis_story_top_platform",
    }:
        return _GENERIC_EXACT_PLATFORM_ALIASES.get(btype, btype)
    if btype == "bf_plat":
        return f"battlefield_{slot}_platform"
    if btype == "dl_plat":
        return f"dream_land_{slot}_platform"
    if btype in {"ys_plat_side", "ys_plat_top"}:
        return "yoshis_story_top_platform"
    return None


def _native_exact_platform_catalog(canonical_type):
    if canonical_type.startswith("battlefield_"):
        return _EXACT_BATTLEFIELD_PLATFORM_SOURCE
    if canonical_type.startswith("dream_land_"):
        return _NATIVE_DREAM_PLATFORM_SOURCE
    if canonical_type.startswith("fountain_"):
        return _NATIVE_FOUNTAIN_PLATFORM_SOURCE
    if canonical_type in {
        "yoshis_story_left_platform",
        "yoshis_story_right_platform",
        "yoshis_story_top_platform",
    }:
        return _NATIVE_YOSHI_PLATFORM_SOURCE
    return None


def _native_exact_platform_source(canonical_type):
    catalog = _native_exact_platform_catalog(canonical_type)
    if catalog is None:
        return None, None
    return catalog["shared"], catalog[canonical_type]


_GENERIC_EXACT_PLATFORM_ALIASES = {
    "bf_plat": "battlefield_left_platform",
    "dl_plat": "dream_land_left_platform",
    "fod_plat": "fountain_left_platform",
    "ys_plat_top": "yoshis_story_top_platform",
    "ys_plat_side": "yoshis_story_left_platform",
}


_NATIVE_YOSHI_STORY_PLATFORM_TYPES = _NATIVE_YOSHI_PLATFORM_TYPES

_YOSHI_STORY_PLATFORM_TEXTURE = "yoshis_platform"


_GENERIC_PLATFORM_TEXTURE_ALIASES = {
    "battlefield_platform": "battlefield_left_platform",
    "dream_land_platform": "dream_land_left_platform",
    "dreamland_platform": "dream_land_left_platform",
    "fountain_platform": "fountain_left_platform",
    "fod_platform": "fountain_left_platform",
    "yoshis_platform": "yoshis_story_top_platform",
}


_GENERIC_TEXTURE_EXACT_TYPES = {
    "angled_platform",
    "platform",
    "rot_platform",
    "small_plat",
}


def _explicit_exact_platform_type(block):
    for key in (
        "exactPlatform",
        "nativePlatform",
        "platformSource",
        "sourcePlatform",
        "visualPlatform",
    ):
        value = block.get(key)
        if isinstance(value, str) and value.strip():
            return _GENERIC_EXACT_PLATFORM_ALIASES.get(value.strip(), value.strip())
    return None


def _is_supported_exact_platform_type(canonical):
    if not isinstance(canonical, str) or not canonical:
        return False
    catalog = _native_exact_platform_catalog(canonical)
    return catalog is not None and canonical in catalog


def _generic_exact_platform_type(block):
    if block.get("exactVisual") is False:
        return None
    canonical = _explicit_exact_platform_type(block)
    if canonical is None:
        canonical = _GENERIC_EXACT_PLATFORM_ALIASES.get(block.get("type"), block.get("type"))
    if _is_supported_exact_platform_type(canonical):
        return canonical

    block_type = block.get("type")
    if block_type in _GENERIC_TEXTURE_EXACT_TYPES:
        texture = block.get("texture")
        canonical = _GENERIC_PLATFORM_TEXTURE_ALIASES.get(texture)
        if canonical is None:
            return None
    else:
        return None

    if not _is_supported_exact_platform_type(canonical):
        return None
    return canonical


def _exact_platform_visual_transform(block, source_raw, source, visual_z=0.0):
    """Map a cloned native platform mesh onto the authored collision surface."""
    source_jobj_off = source["jobj_off"]
    source_tx = _f32(source_raw, DATA_START + source_jobj_off + _JOBJ_TX)
    source_ty = _f32(source_raw, DATA_START + source_jobj_off + _JOBJ_TY)
    source_tz = _f32(source_raw, DATA_START + source_jobj_off + _JOBJ_TZ)

    source_center_x = (source["line_left"] + source["line_right"]) / 2.0
    source_width = max(source["line_right"] - source["line_left"], 1.0)
    target_width = max(float(block.get("width", source_width) or source_width), 1.0)
    sx = target_width / source_width

    source_height = max(float(source.get("default_height", 2.0) or 2.0), 0.01)
    target_height = max(float(block.get("height", source_height) or source_height), 0.01)
    sy = target_height / source_height

    rotation_rad = math.radians(float(block.get("rotation", 0.0) or 0.0))
    cos_a = math.cos(rotation_rad)
    sin_a = math.sin(rotation_rad)

    target_center_x = float(block.get("x", 0.0) or 0.0)
    target_center_y = float(block.get("y", 0.0) or 0.0)
    target_line_local_y = target_height / 2.0
    target_line_x = target_center_x - target_line_local_y * sin_a
    target_line_y = target_center_y + target_line_local_y * cos_a

    source_delta_x = (source_tx - source_center_x) * sx
    source_delta_y = (source_ty - source["line_y"]) * sy

    return {
        "sx": sx,
        "sy": sy,
        "rz": rotation_rad,
        "tx": target_line_x + source_delta_x * cos_a - source_delta_y * sin_a,
        "ty": target_line_y + source_delta_x * sin_a + source_delta_y * cos_a,
        "tz": float(visual_z) + source_tz,
    }


def _write_u32_at(dat, at_off, value):
    struct.pack_into(">I", dat, DATA_START + at_off, value & 0xFFFFFFFF)


def _write_ptr_at(dat, reloc_set, at_off, target_off):
    struct.pack_into(">I", dat, DATA_START + at_off, target_off)
    reloc_set.add(at_off)


def _write_bytes_at(dat, at_off, raw):
    dat[DATA_START + at_off : DATA_START + at_off + len(raw)] = raw


def _copy_source_bytes(source_raw, src_off, size):
    start = DATA_START + src_off
    return source_raw[start : start + size]


def _source_u16(source_raw, data_off):
    return struct.unpack_from(">H", source_raw, DATA_START + data_off)[0]


def _source_u32(source_raw, data_off):
    return _u32(source_raw, DATA_START + data_off)


def _source_direct_attribute_size(attr, components, component_type):
    scalar_sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4}
    if 0x00 <= attr <= 0x08:
        return 1
    if attr == 0x09:
        return (2 if components == 0 else 3) * scalar_sizes[component_type]
    if attr in (0x0A, 0x19):
        return (3 if components == 0 else 9) * scalar_sizes[component_type]
    if attr in (0x0B, 0x0C):
        return {0: 2, 1: 3, 2: 4, 3: 2, 4: 3, 5: 4}[component_type]
    if 0x0D <= attr <= 0x14:
        return (1 if components == 0 else 2) * scalar_sizes[component_type]
    raise ValueError(f"Unsupported direct source vertex attribute 0x{attr:X}")


def _source_display_vertex_layout(source_raw, source_vdl_off):
    source_data_size = _u32(source_raw, 0x04)
    if source_vdl_off < 0 or source_vdl_off >= source_data_size:
        raise ValueError(f"Source VDL offset 0x{source_vdl_off:X} is outside the data block")
    vertex_size = 0
    position_offset = None
    position_size = None
    terminated = False
    for index in range(24):
        entry_off = source_vdl_off + index * 0x18
        if entry_off + 0x18 > source_data_size:
            raise ValueError(f"Source VDL 0x{source_vdl_off:X} is truncated")
        attr = _source_u32(source_raw, entry_off)
        if attr == 0xFF:
            terminated = True
            break
        attr_type = _source_u32(source_raw, entry_off + 0x04)
        components = _source_u32(source_raw, entry_off + 0x08)
        component_type = _source_u32(source_raw, entry_off + 0x0C)
        if attr_type == 0:
            size = 0
        elif attr_type == 1:
            size = _source_direct_attribute_size(attr, components, component_type)
        elif attr_type == 2:
            size = 1
        elif attr_type == 3:
            size = 2
        else:
            raise ValueError(f"Unsupported source vertex attribute type {attr_type}")
        if attr == 0x09:
            if attr_type not in (2, 3):
                raise ValueError("Source mesh partitioning requires indexed positions")
            position_offset = vertex_size
            position_size = size
        vertex_size += size
    if not terminated:
        raise ValueError(f"Source VDL 0x{source_vdl_off:X} is not terminated")
    if position_offset is None or position_size is None:
        raise ValueError("Source display list has no indexed position attribute")
    if vertex_size <= 0:
        raise ValueError("Source display list has an empty vertex layout")
    return vertex_size, position_offset, position_size


def _source_position_index(vertex, position_offset, position_size):
    if position_size == 1:
        return vertex[position_offset]
    if position_size == 2:
        return struct.unpack_from(">H", vertex, position_offset)[0]
    raise ValueError(f"Unsupported source position index size {position_size}")


def _source_primitive_triangles(vertices, primitive):
    if primitive == 0x80:
        triangles = []
        for index in range(0, len(vertices) - 3, 4):
            a, b, c, d = vertices[index : index + 4]
            triangles.extend(((a, b, c), (a, c, d)))
        return triangles
    if primitive == 0x90:
        return [
            tuple(vertices[index : index + 3])
            for index in range(0, len(vertices) - 2, 3)
        ]
    if primitive == 0x98:
        triangles = []
        for index in range(2, len(vertices)):
            if index % 2:
                triangles.append((vertices[index - 1], vertices[index - 2], vertices[index]))
            else:
                triangles.append((vertices[index - 2], vertices[index - 1], vertices[index]))
        return triangles
    if primitive == 0xA0 and vertices:
        return [
            (vertices[0], vertices[index - 1], vertices[index])
            for index in range(2, len(vertices))
        ]
    return None


def _filter_source_display_list(
    source_raw,
    *,
    source_vdl_off,
    source_display_off,
    source_display_blocks,
    owned_position_indices=None,
    owned_position_triangles=None,
):
    """Return a display list containing only geometry owned by one component."""

    source_data_size = _u32(source_raw, 0x04)
    if source_display_blocks <= 0:
        raise ValueError("Source display list has no blocks")
    if (
        source_display_off < 0
        or source_display_off + source_display_blocks * DAT_ALIGNMENT > source_data_size
    ):
        raise ValueError(
            f"Source display list 0x{source_display_off:X} + "
            f"{source_display_blocks} blocks is outside the data block"
        )

    owned_indices = (
        {int(index) for index in owned_position_indices}
        if owned_position_indices is not None
        else None
    )
    owned_triangles = (
        {tuple(int(index) for index in triangle) for triangle in owned_position_triangles}
        if owned_position_triangles is not None
        else None
    )
    if owned_indices is None and owned_triangles is None:
        return bytes(
            _copy_source_bytes(
                source_raw,
                source_display_off,
                source_display_blocks * DAT_ALIGNMENT,
            )
        )

    vertex_size, position_offset, position_size = _source_display_vertex_layout(
        source_raw,
        source_vdl_off,
    )
    start = DATA_START + source_display_off
    end = start + source_display_blocks * DAT_ALIGNMENT
    cursor = start
    output = bytearray()
    emitted_draw_vertices = 0
    while cursor < end:
        command_start = cursor
        command = source_raw[cursor]
        cursor += 1
        if command == 0:
            continue
        fixed_command_sizes = {
            0x08: 6,  # GX_LOAD_CP_REG
            0x20: 5,  # GX_LOAD_INDX_A
            0x28: 5,  # GX_LOAD_INDX_B
            0x30: 5,  # GX_LOAD_INDX_C
            0x38: 5,  # GX_LOAD_INDX_D
            0x48: 1,  # GX_INVL_VC
            0x61: 5,  # GX_LOAD_BP_REG
        }
        if command in fixed_command_sizes:
            command_size = fixed_command_sizes[command]
            if command_start + command_size > end:
                raise ValueError(f"Truncated GX command 0x{command:02X}")
            output += source_raw[command_start : command_start + command_size]
            cursor = command_start + command_size
            continue
        if command == 0x10:  # GX_LOAD_XF_REG
            if cursor + 4 > end:
                raise ValueError("Truncated GX_LOAD_XF_REG header")
            word_count = struct.unpack_from(">H", source_raw, cursor)[0] + 1
            command_size = 5 + word_count * 4
            if command_start + command_size > end:
                raise ValueError("Truncated GX_LOAD_XF_REG payload")
            output += source_raw[command_start : command_start + command_size]
            cursor = command_start + command_size
            continue
        if command == 0x40:
            raise ValueError("GX_CALL_DL is unsupported in partitioned source meshes")
        if not command & 0x80:
            raise ValueError(f"Unsupported GX display-list command 0x{command:02X}")
        if cursor + 2 > end:
            raise ValueError("Truncated source display-list command")
        vertex_count = struct.unpack_from(">H", source_raw, cursor)[0]
        cursor += 2
        byte_count = vertex_count * vertex_size
        if cursor + byte_count > end:
            raise ValueError("Truncated source display-list vertices")
        vertices = [
            bytes(source_raw[cursor + index * vertex_size : cursor + (index + 1) * vertex_size])
            for index in range(vertex_count)
        ]
        cursor += byte_count
        primitive = command & 0xF8
        triangles = _source_primitive_triangles(vertices, primitive)
        if triangles is None:
            position_ids = [
                _source_position_index(vertex, position_offset, position_size)
                for vertex in vertices
            ]
            if owned_triangles is not None or not all(index in owned_indices for index in position_ids):
                raise ValueError(
                    f"Cannot partially partition unsupported GX primitive 0x{primitive:02X}"
                )
            output += bytes([command]) + struct.pack(">H", vertex_count) + b"".join(vertices)
            emitted_draw_vertices += vertex_count
            continue

        selected = []
        for triangle in triangles:
            position_ids = tuple(
                _source_position_index(vertex, position_offset, position_size)
                for vertex in triangle
            )
            if owned_triangles is not None:
                include = position_ids in owned_triangles
            else:
                include = all(index in owned_indices for index in position_ids)
            if include:
                selected.extend(triangle)
        if selected:
            output += bytes([0x90 | (command & 0x07)])
            output += struct.pack(">H", len(selected))
            output += b"".join(selected)
            emitted_draw_vertices += len(selected)

    if emitted_draw_vertices == 0:
        raise ValueError("Source component mesh ownership selected no draw geometry")
    output.append(0)
    _pad_bytearray(output)
    return bytes(output)


def _exact_image_data_size(source_raw, image_desc_off):
    width = _source_u16(source_raw, image_desc_off + 0x04)
    height = _source_u16(source_raw, image_desc_off + 0x06)
    image_format = _source_u32(source_raw, image_desc_off + 0x08)
    # GX stores textures in fixed-size tiled blocks.  Rounding each mip level
    # to that format's block dimensions is required when cloning arbitrary
    # source-stage textures; width * height alone truncates small mip tails.
    block_layout = {
        0: (8, 8, 32),   # I4
        1: (8, 4, 32),   # I8
        2: (8, 4, 32),   # IA4
        3: (4, 4, 32),   # IA8
        4: (4, 4, 32),   # RGB565
        5: (4, 4, 32),   # RGB5A3
        6: (4, 4, 64),   # RGBA8
        8: (8, 8, 32),   # CI4
        9: (8, 4, 32),   # CI8
        10: (4, 4, 32),  # CI14X2
        14: (8, 8, 32),  # CMPR
    }
    try:
        block_width, block_height, block_bytes = block_layout[image_format]
    except KeyError as exc:
        raise ValueError(
            f"Unsupported exact platform image format 0x{image_format:X} at 0x{image_desc_off:X}"
        ) from exc
    mipmapped = _source_u32(source_raw, image_desc_off + 0x0C) != 0
    max_lod = _f32(source_raw, DATA_START + image_desc_off + 0x14)
    level_count = max(1, int(math.floor(max_lod)) + 1) if mipmapped else 1
    size = 0
    level_width = max(1, width)
    level_height = max(1, height)
    for _level in range(level_count):
        blocks_x = (level_width + block_width - 1) // block_width
        blocks_y = (level_height + block_height - 1) // block_height
        size += blocks_x * blocks_y * block_bytes
        level_width = max(1, level_width // 2)
        level_height = max(1, level_height // 2)
    return size


def _clone_exact_platform_chain(
    dat,
    reloc_set,
    source_raw,
    source_tag,
    shared,
    source,
    alloc_m,
    alloc_d,
    clone_cache,
):
    buffer_map = clone_cache.setdefault("buffers", {})
    vdl_map = clone_cache.setdefault("vdls", {})
    image_data_map = clone_cache.setdefault("image_data", {})
    image_desc_map = clone_cache.setdefault("image_desc", {})
    tlut_data_map = clone_cache.setdefault("tlut_data", {})
    tlut_desc_map = clone_cache.setdefault("tlut_desc", {})
    new_dobjs = []

    for source_buffer_off, meta in shared.get("buffers", {}).items():
        buffer_key = (source_tag, source_buffer_off)
        if buffer_key in buffer_map:
            continue
        cloned_off = alloc_d(meta["size"], align=meta.get("align", 4))
        _write_bytes_at(dat, cloned_off, _copy_source_bytes(source_raw, source_buffer_off, meta["size"]))
        buffer_map[buffer_key] = cloned_off

    included_dobj_indices = source.get("dobj_indices")
    if included_dobj_indices is not None:
        included_dobj_indices = {int(index) for index in included_dobj_indices}
    source_dobj_off = _source_u32(source_raw, source["jobj_off"] + 0x10)
    seen_dobjs = set()
    source_dobj_index = 0
    while source_dobj_off and source_dobj_off not in seen_dobjs:
        seen_dobjs.add(source_dobj_off)
        clone_this_dobj = (
            included_dobj_indices is None
            or source_dobj_index in included_dobj_indices
        )

        source_pobj_off = _source_u32(source_raw, source_dobj_off + 0x0C)
        source_mobj_off = _source_u32(source_raw, source_dobj_off + 0x08)
        if not clone_this_dobj:
            source_dobj_off = _source_u32(source_raw, source_dobj_off + 0x04)
            source_dobj_index += 1
            continue

        ndisp = _source_u16(source_raw, source_pobj_off + 0x0E)
        source_dl_off = _source_u32(source_raw, source_pobj_off + 0x10)
        dl_size = ndisp * 0x20
        display_off = alloc_d(dl_size, align=0x20)
        _write_bytes_at(dat, display_off, _copy_source_bytes(source_raw, source_dl_off, dl_size))

        source_vdl_off = _source_u32(source_raw, source_pobj_off + 0x08)
        vdl_key = (source_tag, source_vdl_off)
        if vdl_key not in vdl_map:
            vdl_size = shared["vtxdesc_defs"].get(source_vdl_off)
            if vdl_size is None:
                raise ValueError(
                    f"Unsupported exact platform VDL 0x{source_vdl_off:X} for exact clone"
                )
            vdl_off = alloc_d(vdl_size)
            _write_bytes_at(dat, vdl_off, _copy_source_bytes(source_raw, source_vdl_off, vdl_size))
            terminated = False
            for entry_off in range(0, vdl_size, 0x18):
                attr = _source_u32(source_raw, source_vdl_off + entry_off + 0x00)
                ptr_value = _source_u32(source_raw, source_vdl_off + entry_off + 0x14)
                if ptr_value == 0:
                    _write_u32_at(dat, vdl_off + entry_off + 0x14, 0)
                else:
                    buffer_key = (source_tag, ptr_value)
                    if buffer_key not in buffer_map:
                        raise ValueError(
                            f"Unsupported exact platform VDL pointer 0x{ptr_value:X} "
                            f"at 0x{source_vdl_off + entry_off:X}"
                        )
                    _write_ptr_at(dat, reloc_set, vdl_off + entry_off + 0x14, buffer_map[buffer_key])
                if attr == 0xFF:
                    terminated = True
                    break
            if not terminated:
                raise ValueError(
                    f"Exact platform VDL 0x{source_vdl_off:X} size 0x{vdl_size:X} "
                    "does not include its GX_VA_NULL terminator"
                )
            vdl_map[vdl_key] = vdl_off

        source_tobj_off = _source_u32(source_raw, source_mobj_off + 0x08)
        source_material_off = _source_u32(source_raw, source_mobj_off + 0x0C)
        image_desc_key = None
        tlut_desc_off = 0
        if source_tobj_off:
            source_image_desc_off = _source_u32(source_raw, source_tobj_off + 0x4C)
            image_desc_key = (source_tag, source_image_desc_off)
            if image_desc_key not in image_desc_map:
                source_image_data_off = _source_u32(source_raw, source_image_desc_off + 0x00)
                image_data_key = (source_tag, source_image_data_off)
                if image_data_key not in image_data_map:
                    img_size = _exact_image_data_size(source_raw, source_image_desc_off)
                    image_data_off = alloc_m(img_size, align=0x20)
                    _write_bytes_at(dat, image_data_off, _copy_source_bytes(source_raw, source_image_data_off, img_size))
                    image_data_map[image_data_key] = image_data_off
                image_desc_off = alloc_d(0x18)
                _write_bytes_at(dat, image_desc_off, _copy_source_bytes(source_raw, source_image_desc_off, 0x18))
                _write_ptr_at(dat, reloc_set, image_desc_off + 0x00, image_data_map[image_data_key])
                image_desc_map[image_desc_key] = image_desc_off

            source_tlut_desc_off = _source_u32(source_raw, source_tobj_off + 0x50)
            if source_tlut_desc_off:
                tlut_desc_key = (source_tag, source_tlut_desc_off)
                if tlut_desc_key not in tlut_desc_map:
                    source_tlut_data_off = _source_u32(source_raw, source_tlut_desc_off + 0x00)
                    tlut_data_key = (source_tag, source_tlut_data_off)
                    if tlut_data_key not in tlut_data_map:
                        tlut_size = _source_u16(source_raw, source_tlut_desc_off + 0x0C) * 2
                        tlut_data_off = alloc_m(tlut_size, align=0x20)
                        _write_bytes_at(dat, tlut_data_off, _copy_source_bytes(source_raw, source_tlut_data_off, tlut_size))
                        tlut_data_map[tlut_data_key] = tlut_data_off
                    tlut_desc_clone_off = alloc_d(0x10)
                    _write_bytes_at(dat, tlut_desc_clone_off, _copy_source_bytes(source_raw, source_tlut_desc_off, 0x10))
                    _write_ptr_at(dat, reloc_set, tlut_desc_clone_off + 0x00, tlut_data_map[tlut_data_key])
                    tlut_desc_map[tlut_desc_key] = tlut_desc_clone_off
                tlut_desc_off = tlut_desc_map[tlut_desc_key]

        material_off = alloc_d(0x14)
        _write_bytes_at(dat, material_off, _copy_source_bytes(source_raw, source_material_off, 0x14))

        tobj_off = 0
        if source_tobj_off:
            tobj_off = alloc_m(0x5C)
            _write_bytes_at(dat, tobj_off, _copy_source_bytes(source_raw, source_tobj_off, 0x5C))
            _write_u32_at(dat, tobj_off + 0x04, 0)
            _write_ptr_at(dat, reloc_set, tobj_off + 0x4C, image_desc_map[image_desc_key])
            if tlut_desc_off:
                _write_ptr_at(dat, reloc_set, tobj_off + 0x50, tlut_desc_off)
            else:
                _write_u32_at(dat, tobj_off + 0x50, 0)
            _write_u32_at(dat, tobj_off + 0x54, 0)
            _write_u32_at(dat, tobj_off + 0x58, 0)

        mobj_off = alloc_m(0x18)
        _write_bytes_at(dat, mobj_off, _copy_source_bytes(source_raw, source_mobj_off, 0x18))
        if tobj_off:
            _write_ptr_at(dat, reloc_set, mobj_off + 0x08, tobj_off)
        else:
            _write_u32_at(dat, mobj_off + 0x08, 0)
        _write_ptr_at(dat, reloc_set, mobj_off + 0x0C, material_off)
        _write_u32_at(dat, mobj_off + 0x10, 0)
        _write_u32_at(dat, mobj_off + 0x14, 0)

        pobj_off = alloc_d(0x18)
        _write_bytes_at(dat, pobj_off, _copy_source_bytes(source_raw, source_pobj_off, 0x18))
        _write_u32_at(dat, pobj_off + 0x04, 0)
        _write_ptr_at(dat, reloc_set, pobj_off + 0x08, vdl_map[vdl_key])
        _write_ptr_at(dat, reloc_set, pobj_off + 0x10, display_off)

        dobj_off = alloc_d(0x10)
        _write_bytes_at(dat, dobj_off, _copy_source_bytes(source_raw, source_dobj_off, 0x10))
        _write_u32_at(dat, dobj_off + 0x04, 0)
        _write_ptr_at(dat, reloc_set, dobj_off + 0x08, mobj_off)
        _write_ptr_at(dat, reloc_set, dobj_off + 0x0C, pobj_off)
        new_dobjs.append(dobj_off)

        source_dobj_off = _source_u32(source_raw, source_dobj_off + 0x04)
        source_dobj_index += 1

    for index in range(len(new_dobjs) - 1):
        _write_ptr_at(dat, reloc_set, new_dobjs[index] + 0x04, new_dobjs[index + 1])

    if not new_dobjs:
        raise ValueError(f"No DObjs selected for exact platform clone {source_tag}")
    return new_dobjs[0]


def _infer_native_battlefield_slot(block):
    """Pick the Battlefield slot this block should occupy."""
    slot = block.get("slot")
    if slot in _NATIVE_BATTLEFIELD_SLOT_ORDER:
        return slot

    btype = block.get("type", "")
    for candidate in _NATIVE_BATTLEFIELD_SLOT_ORDER:
        token = f"{candidate}_platform"
        if token in btype:
            return candidate

    x = float(block.get("x", 0.0))
    if x < -10.0:
        return "left"
    if x > 10.0:
        return "right"
    return "top"


def get_native_battlefield_plan(stage_def):
    """Return a slot plan for exact Battlefield builds, or None."""
    if stage_def.get("nativeLayout") != _NATIVE_BATTLEFIELD_LAYOUT:
        return None

    blocks = stage_def.get("blocks", [])
    if not any(block.get("type") == "battlefield_base" for block in blocks):
        raise ValueError(
            "nativeLayout='battlefield' requires a battlefield_base block"
        )

    slot_blocks = {slot: None for slot in _NATIVE_BATTLEFIELD_SLOT_ORDER}
    unsupported = []

    for block in blocks:
        btype = block.get("type")
        if btype == "battlefield_base":
            continue
        if btype not in _NATIVE_BATTLEFIELD_NATIVE_PLATFORM_TYPES:
            unsupported.append(btype)
            continue

        slot = _infer_native_battlefield_slot(block)
        canonical = _canonical_native_battlefield_piece(block, slot)
        if canonical is None:
            unsupported.append(btype)
            continue
        if slot_blocks[slot] is not None:
            raise ValueError(
                f"native Battlefield build only supports one piece in the '{slot}' slot"
            )

        slot_blocks[slot] = {
            "slot": slot,
            "canonical_type": canonical,
            "block": dict(block),
        }

    if unsupported:
        unsupported_list = ", ".join(sorted({str(item) for item in unsupported}))
        raise ValueError(
            "native Battlefield builds currently support Battlefield, Dream Land, "
            f"Fountain, and Yoshi platform pieces only; unsupported: {unsupported_list}"
        )

    return {"slots": slot_blocks}


def _coll_line_to_dict(line):
    return {
        "v0": line.v0,
        "v1": line.v1,
        "prev0": line.prev0,
        "next0": line.next0,
        "prev1": line.prev1,
        "next1": line.next1,
        "hi_flags": line.hi_flags,
        "lo_flags": line.lo_flags,
    }


def load_template_collision(template_path):
    """Load a template's collision arrays without re-synthesizing topology."""
    from dat_parser import DatFile

    coll = DatFile(str(template_path)).get_coll_data()
    if coll is None:
        raise ValueError(f"Template is missing coll_data: {template_path}")
    joints = []
    for joint in coll.joints:
        joints.append(
            {
                "floor_start": joint.floor_start,
                "floor_count": joint.floor_count,
                "ceil_start": joint.ceil_start,
                "ceil_count": joint.ceil_count,
                "rwall_start": joint.rwall_start,
                "rwall_count": joint.rwall_count,
                "lwall_start": joint.lwall_start,
                "lwall_count": joint.lwall_count,
                "dyn_start": joint.dyn_start,
                "dyn_count": joint.dyn_count,
                "left": joint.left,
                "bottom": joint.bottom,
                "right": joint.right,
                "top": joint.top,
                "vtx_start": joint.vtx_start,
                "vtx_count": joint.vtx_count,
            }
        )
    return {
        "vertices": [tuple(vertex) for vertex in coll.vertices],
        "lines": [_coll_line_to_dict(line) for line in coll.lines],
        "joints": joints,
        "floor_start": coll.floor_start,
        "floor_count": coll.floor_count,
        "ceil_start": coll.ceil_start,
        "ceil_count": coll.ceil_count,
        "rwall_start": coll.rwall_start,
        "rwall_count": coll.rwall_count,
        "lwall_start": coll.lwall_start,
        "lwall_count": coll.lwall_count,
        "dyn_start": coll.dyn_start,
        "dyn_count": coll.dyn_count,
    }


def build_native_battlefield_collision(template_path, stage_def):
    """Build exact Battlefield collision with per-slot platform swaps/removals."""
    plan = get_native_battlefield_plan(stage_def)
    if plan is None:
        return None

    from dat_parser import DatFile

    template = DatFile(template_path)
    coll = template.get_coll_data()
    if coll is None:
        raise ValueError("Battlefield template is missing coll_data")

    vertices = [tuple(v) for v in coll.vertices]

    for slot, line_idx in _NATIVE_BATTLEFIELD_SLOT_COLLISION_INDEX.items():
        slot_entry = plan["slots"][slot]
        if not slot_entry:
            continue

        canonical = slot_entry["canonical_type"]
        _, src_piece = _native_exact_platform_source(canonical)
        if src_piece is None:
            continue
        src_width = src_piece["line_right"] - src_piece["line_left"]

        line = coll.lines[line_idx]
        target_v0 = coll.vertices[line.v0]
        target_v1 = coll.vertices[line.v1]
        target_center = (target_v0[0] + target_v1[0]) / 2.0
        target_y = target_v0[1]

        vertices[line.v0] = (target_center - src_width / 2.0, target_y)
        vertices[line.v1] = (target_center + src_width / 2.0, target_y)

    kept_lines = []
    for idx, line in enumerate(coll.lines):
        slot = None
        for candidate, candidate_idx in _NATIVE_BATTLEFIELD_SLOT_COLLISION_INDEX.items():
            if idx == candidate_idx:
                slot = candidate
                break
        if slot is not None and plan["slots"][slot] is None:
            continue
        kept_lines.append(_coll_line_to_dict(line))

    floors = [line for line in kept_lines if (line["hi_flags"] & 0xF) == DIR_FLOOR]
    ceilings = [line for line in kept_lines if (line["hi_flags"] & 0xF) == DIR_CEILING]
    rwalls = [line for line in kept_lines if (line["hi_flags"] & 0xF) == DIR_RWALL]
    lwalls = [line for line in kept_lines if (line["hi_flags"] & 0xF) == DIR_LWALL]
    dynamic = [
        line for line in kept_lines
        if (line["hi_flags"] & 0xF) not in (DIR_FLOOR, DIR_CEILING, DIR_RWALL, DIR_LWALL)
    ]
    sorted_lines = floors + ceilings + rwalls + lwalls + dynamic

    floor_start = 0
    floor_count = len(floors)
    ceil_start = floor_start + floor_count
    ceil_count = len(ceilings)
    rwall_start = ceil_start + ceil_count
    rwall_count = len(rwalls)
    lwall_start = rwall_start + rwall_count
    lwall_count = len(lwalls)
    dyn_start = lwall_start + lwall_count
    dyn_count = len(dynamic)

    template_joint = coll.joints[0]
    joint = {
        "floor_start": floor_start,
        "floor_count": floor_count,
        "ceil_start": ceil_start,
        "ceil_count": ceil_count,
        "rwall_start": rwall_start,
        "rwall_count": rwall_count,
        "lwall_start": lwall_start,
        "lwall_count": lwall_count,
        "dyn_start": dyn_start,
        "dyn_count": dyn_count,
        "left": template_joint.left,
        "bottom": template_joint.bottom,
        "right": template_joint.right,
        "top": template_joint.top,
        "vtx_start": 0,
        "vtx_count": len(vertices),
    }

    return {
        "vertices": vertices,
        "lines": sorted_lines,
        "joints": [joint],
        "floor_start": floor_start,
        "floor_count": floor_count,
        "ceil_start": ceil_start,
        "ceil_count": ceil_count,
        "rwall_start": rwall_start,
        "rwall_count": rwall_count,
        "lwall_start": lwall_start,
        "lwall_count": lwall_count,
        "dyn_start": dyn_start,
        "dyn_count": dyn_count,
    }


def generate_collision(stage_def, *, include_component_ownership=False):
    """Convert a stage definition's blocks into collision arrays.

    Handles both builder format (type="solid"/"platform", material=int)
    and editor format (type="bf_main"/"bf_plat"/etc, material="basic"/"wood"/etc,
    dropThrough=bool, ledgeGrab=bool).

    For solid (main) platforms, generates Battlefield-style collision:
      - Left ledge floor (10 units) with lo=0x0200 (LedgeGrab property)
      - Main floor (center section) with lo=0x0000
      - Right ledge floor (10 units) with lo=0x0200 (LedgeGrab property)
      - Right wall from right ledge endpoint going down/inward
      - Left wall from bottom-left going up to left ledge endpoint
      - Ceiling along the bottom
    All connected via prev/next links in a chain:
      lwall -> left_ledge -> main_floor -> right_ledge -> rwall -> ceiling -> lwall

    For floating (drop-through) platforms:
      - Single floor line with hi=0x0001 (FLOOR), lo=0x0100 (DropThrough property)
      - prev=-1, next=-1 (not connected)

    For rotatable helper surfaces:
      - A single floor line rotated around the block center
      - Supports both drop-through and solid floor behavior via flags
      - Intended for custom ramps, slants, and helper platforms

    Returns:
        dict with keys:
            vertices: list of (x, y) float tuples
            lines: list of dicts with v0, v1, hi_flags, lo_flags, prev/next links
    """
    blocks = stage_def.get("blocks", [])
    base_stage_id = normalize_stage_id(stage_def.get("baseStage"))
    if (
        base_stage_id == "fountain_of_dreams"
        and any(
            block.get("type") == "fountain_base"
            and not _explicit_collision_segments(block)
            for block in blocks
        )
    ):
        return _generate_fountain_collision(stage_def)

    all_verts = []
    all_lines = []
    moving_groups = []
    explicit_vertex_index = {}

    # Ledge floor segment length (units from edge)
    LEDGE_LEN = 10.0
    # Wall inset: how far inward the bottom of the wall is from the edge
    WALL_INSET = 5.0

    for block_index, block in enumerate(blocks):
        if not block_has_gameplay_collision(block):
            continue
        x = block["x"]
        y = block["y"]
        w = block["width"]
        h = block["height"]
        btype = block.get("type", "solid")
        rotation = float(block.get("rotation", 0) or 0.0)
        mat_byte = _yoshi_collision_material_byte(block, base_stage_id)
        motion = normalize_block_motion(block)

        hw = w / 2.0
        hh = h / 2.0

        is_rot_surface = btype in SURFACE_ONLY_TYPES
        is_angled_surface = (
            btype == "angled_platform"
            or is_rot_surface
            or abs(rotation) > 0.01
        )

        explicit_segments = _explicit_collision_segments(block)
        if explicit_segments:
            if motion:
                raise ValueError("Moving explicit collision segments are not supported yet")

            def add_explicit_vertex(point):
                key = (round(float(point[0]), 5), round(float(point[1]), 5))
                if key in explicit_vertex_index:
                    return explicit_vertex_index[key]
                explicit_vertex_index[key] = len(all_verts)
                all_verts.append((float(point[0]), float(point[1])))
                return explicit_vertex_index[key]

            for segment in explicit_segments:
                p0, p1, _space = _explicit_segment_edge_for_block(block, segment)
                direction = _collision_segment_direction(segment)
                if segment.get("transformDirection") is True:
                    direction = _transformed_segment_direction(block, direction)
                line = {
                    "v0": add_explicit_vertex(p0),
                    "v1": add_explicit_vertex(p1),
                    "hi_flags": direction,
                    "lo_flags": _collision_segment_lo_flags(segment, block),
                    "prev0": -1, "next0": -1,
                    "prev1": -1, "next1": -1,
                    "_block_id": None,
                    "_source_line_id": segment.get("sourceLineId", segment.get("source_line_id")),
                    "_source_prev0": segment.get("prev0", segment.get("sourcePrev0")),
                    "_source_next0": segment.get("next0", segment.get("sourceNext0")),
                    "_source_prev1": segment.get("prev1", segment.get("sourcePrev1")),
                    "_source_next1": segment.get("next1", segment.get("sourceNext1")),
                    "_source_topology_key": _source_collision_topology_key(
                        block_index, block
                    ),
                    "_native_floor_slot": segment.get("nativeFloorSlot"),
                    **_line_block_metadata(block_index, block),
                }
                all_lines.append(line)
            continue

        if base_stage_id == "yoshis_story" and btype == "yoshis_story_base":
            if motion:
                raise ValueError("Moving Yoshi's Story base collision is not supported")

            floor_y = y + hh
            bottom_y = y - hh
            vi = len(all_verts)
            all_verts.extend([
                (x - hw, floor_y),
                (x + hw, floor_y),
                (x + hw - WALL_INSET, bottom_y),
                (x - hw + WALL_INSET, bottom_y),
            ])
            block_id = id(block)
            all_lines.append({
                "v0": vi + 0,
                "v1": vi + 1,
                "hi_flags": DIR_FLOOR,
                "lo_flags": mat_byte,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id,
                **_line_block_metadata(block_index, block, "main_floor"),
            })
            all_lines.append({
                "v0": vi + 1,
                "v1": vi + 2,
                "hi_flags": DIR_RWALL,
                "lo_flags": mat_byte,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id,
                **_line_block_metadata(block_index, block, "rwall"),
            })
            all_lines.append({
                "v0": vi + 2,
                "v1": vi + 3,
                "hi_flags": DIR_CEILING,
                "lo_flags": mat_byte,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id,
                **_line_block_metadata(block_index, block, "ceil"),
            })
            all_lines.append({
                "v0": vi + 3,
                "v1": vi + 0,
                "hi_flags": DIR_LWALL,
                "lo_flags": mat_byte,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id,
                **_line_block_metadata(block_index, block, "lwall"),
            })
            continue

        if is_angled_surface:
            angle = math.radians(rotation)
            cos_a = math.cos(angle)
            sin_a = math.sin(angle)

            def rotate_point(local_x, local_y):
                return (
                    x + (local_x * cos_a - local_y * sin_a),
                    y + (local_x * sin_a + local_y * cos_a),
                )

            def rotate_local_point(local_x, local_y):
                return (
                    local_x * cos_a - local_y * sin_a,
                    local_x * sin_a + local_y * cos_a,
                )

            if is_rot_surface:
                tl = rotate_local_point(-hw, 0.0) if motion else rotate_point(-hw, 0.0)
                tr = rotate_local_point(hw, 0.0) if motion else rotate_point(hw, 0.0)
            else:
                tl = rotate_local_point(-hw, hh) if motion else rotate_point(-hw, hh)
                tr = rotate_local_point(hw, hh) if motion else rotate_point(hw, hh)

            lo = mat_byte
            if block.get("dropThrough", False):
                lo = 0x0100 | mat_byte
            if block.get("ledgeGrab", False):
                lo |= 0x0200

            line = {
                "v0": 0,
                "v1": 1,
                "hi_flags": DIR_FLOOR,
                "lo_flags": lo,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": None,
                **_line_block_metadata(block_index, block, "surface"),
            }
            if motion:
                moving_groups.append({
                    "block_index": block_index,
                    "child_index": block_index,
                    "motion": motion,
                    "vertices": [tl, tr],
                    "line": line,
                })
            else:
                vi = len(all_verts)
                all_verts.extend([tl, tr])
                line["v0"] = vi + 0
                line["v1"] = vi + 1
                all_lines.append(line)
            continue

        # Determine if this block is a platform using either format:
        #   - builder format: type == "platform"
        #   - editor format: type in PLATFORM_TYPES, or dropThrough == true
        is_platform = (btype in PLATFORM_TYPES
                       or block.get("dropThrough", False))

        if is_platform:
            # ---- Drop-through platform ----
            # Single floor line on top.
            # hi = 0x0001 (FLOOR direction only, NO platform flag in hi)
            # lo = 0x0100 (DropThrough property in upper byte, Basic material)
            tl = (-hw, hh) if motion else (x - hw, y + hh)
            tr = (hw, hh) if motion else (x + hw, y + hh)

            lo = 0x0100 | mat_byte
            line = {
                "v0": 0,
                "v1": 1,
                "hi_flags": DIR_FLOOR,
                "lo_flags": lo,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": None,
                **_line_block_metadata(block_index, block, "platform"),
            }
            if motion:
                moving_groups.append({
                    "block_index": block_index,
                    "child_index": block_index,
                    "motion": motion,
                    "vertices": [tl, tr],
                    "line": line,
                })
            else:
                vi = len(all_verts)
                all_verts.extend([tl, tr])
                line["v0"] = vi + 0
                line["v1"] = vi + 1
                all_lines.append(line)
        else:
            if motion:
                raise ValueError(
                    "Moving solid blocks are not supported yet; use a platform "
                    "or rotatable surface for runtime-backed motion"
                )
            # ---- Solid main platform (Battlefield-style) ----
            # Vertices layout:
            #   v0: left ledge start  (-W/2, 0)       top-left
            #   v1: left ledge end    (-W/2+LEDGE, 0)
            #   v2: right ledge start (W/2-LEDGE, 0)
            #   v3: right ledge end   (W/2, 0)        top-right
            #   v4: bottom-right      (W/2-INSET, -H)
            #   v5: bottom-left       (-W/2+INSET, -H)

            floor_y = y + hh
            bottom_y = y - hh

            v_ll_start = (x - hw, floor_y)                  # left ledge start
            v_ll_end   = (x - hw + LEDGE_LEN, floor_y)      # left ledge end
            v_rl_start = (x + hw - LEDGE_LEN, floor_y)      # right ledge start
            v_rl_end   = (x + hw, floor_y)                   # right ledge end
            v_br       = (x + hw - WALL_INSET, bottom_y)     # bottom-right
            v_bl       = (x - hw + WALL_INSET, bottom_y)     # bottom-left

            vi = len(all_verts)
            all_verts.extend([v_ll_start, v_ll_end, v_rl_start, v_rl_end, v_br, v_bl])

            block_id = id(block)

            ledge_lo = mat_byte
            if block.get("ledgeGrab", True):
                ledge_lo |= 0x0200

            # Left edge floor: v0 -> v1, optionally with LedgeGrab property
            all_lines.append({
                "v0": vi + 0,  # left ledge start
                "v1": vi + 1,  # left ledge end
                "hi_flags": DIR_FLOOR,
                "lo_flags": ledge_lo,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id, "_edge": "left_ledge",
                **_line_block_metadata(block_index, block, "left_ledge"),
            })
            # Main floor: v1 -> v2, FLOOR, no special property
            all_lines.append({
                "v0": vi + 1,  # left ledge end
                "v1": vi + 2,  # right ledge start
                "hi_flags": DIR_FLOOR,
                "lo_flags": mat_byte,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id, "_edge": "main_floor",
                **_line_block_metadata(block_index, block, "main_floor"),
            })
            # Right edge floor: v2 -> v3, optionally with LedgeGrab property
            all_lines.append({
                "v0": vi + 2,  # right ledge start
                "v1": vi + 3,  # right ledge end
                "hi_flags": DIR_FLOOR,
                "lo_flags": ledge_lo,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id, "_edge": "right_ledge",
                **_line_block_metadata(block_index, block, "right_ledge"),
            })
            # Right wall: v3 -> v4 (top-right down to bottom-right)
            all_lines.append({
                "v0": vi + 3,  # right ledge end
                "v1": vi + 4,  # bottom-right
                "hi_flags": DIR_RWALL,
                "lo_flags": mat_byte,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id, "_edge": "rwall",
                **_line_block_metadata(block_index, block, "rwall"),
            })
            # Ceiling: v4 -> v5 (bottom-right to bottom-left)
            all_lines.append({
                "v0": vi + 4,  # bottom-right
                "v1": vi + 5,  # bottom-left
                "hi_flags": DIR_CEILING,
                "lo_flags": mat_byte,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id, "_edge": "ceil",
                **_line_block_metadata(block_index, block, "ceil"),
            })
            # Left wall: v5 -> v0 (bottom-left up to left ledge start)
            all_lines.append({
                "v0": vi + 5,  # bottom-left
                "v1": vi + 0,  # left ledge start
                "hi_flags": DIR_LWALL,
                "lo_flags": mat_byte,
                "prev0": -1, "next0": -1,
                "prev1": -1, "next1": -1,
                "_block_id": block_id, "_edge": "lwall",
                **_line_block_metadata(block_index, block, "lwall"),
            })

    # Append moving-joint local vertices after static vertices so each moving
    # joint owns a contiguous local vertex range.
    moving_lines = []
    for group in moving_groups:
        vi = len(all_verts)
        all_verts.extend(group["vertices"])
        line = group["line"]
        line["v0"] = vi + 0
        line["v1"] = vi + 1
        moving_lines.append(line)

    # Sort lines by type: floors, ceilings, rwalls, lwalls, dynamic.  Moving
    # platform floor lines stay in the global floor range, but each receives
    # its own collision joint below.
    floors = [l for l in all_lines if (l["hi_flags"] & 0xF) == 1]
    ceilings = [l for l in all_lines if (l["hi_flags"] & 0xF) == 2]
    rwalls = [l for l in all_lines if (l["hi_flags"] & 0xF) == 4]
    lwalls = [l for l in all_lines if (l["hi_flags"] & 0xF) == 8]
    dynamic = [l for l in all_lines if (l["hi_flags"] & 0xF) not in (1, 2, 4, 8)]
    yoshi_stage_floor_start = 0
    if base_stage_id == "yoshis_story":
        floors, yoshi_stage_floor_start = _order_yoshi_floor_lines(all_verts, floors)

    sorted_lines = floors + moving_lines + ceilings + rwalls + lwalls + dynamic

    # Build a mapping from (block_id, edge_name) to sorted index
    edge_index = {}
    for idx, line in enumerate(sorted_lines):
        bid = line.get("_block_id")
        edge = line.get("_edge")
        if bid is not None and edge is not None:
            edge_index[(bid, edge)] = idx

    # Set prev/next links for solid block lines.
    # Chain: lwall -> left_ledge -> main_floor -> right_ledge -> rwall -> ceil -> lwall
    #
    # Melee convention: for each line, prev0 = the line sharing its v0 vertex,
    #                                   next0 = the line sharing its v1 vertex.
    #
    # left_ledge:  prev0=lwall (shares left ledge start), next0=main_floor (shares left ledge end)
    # main_floor:  prev0=left_ledge (shares left ledge end), next0=right_ledge (shares right ledge start)
    # right_ledge: prev0=main_floor (shares right ledge start), next0=rwall (shares right ledge end)
    # rwall:       prev0=right_ledge (shares right ledge end), next0=ceil (shares bottom-right)
    # ceil:        prev0=rwall (shares bottom-right), next0=lwall (shares bottom-left)
    # lwall:       prev0=ceil (shares bottom-left), next0=left_ledge (shares left ledge start)
    for idx, line in enumerate(sorted_lines):
        bid = line.get("_block_id")
        if bid is None:
            continue
        edge = line.get("_edge")
        if edge == "left_ledge":
            line["prev0"] = edge_index.get((bid, "lwall"), -1)
            line["next0"] = edge_index.get((bid, "main_floor"), -1)
        elif edge == "main_floor":
            line["prev0"] = edge_index.get((bid, "left_ledge"), -1)
            line["next0"] = edge_index.get((bid, "right_ledge"), -1)
        elif edge == "right_ledge":
            line["prev0"] = edge_index.get((bid, "main_floor"), -1)
            line["next0"] = edge_index.get((bid, "rwall"), -1)
        elif edge == "rwall":
            line["prev0"] = edge_index.get((bid, "right_ledge"), -1)
            line["next0"] = edge_index.get((bid, "ceil"), -1)
        elif edge == "ceil":
            line["prev0"] = edge_index.get((bid, "rwall"), -1)
            line["next0"] = edge_index.get((bid, "lwall"), -1)
        elif edge == "lwall":
            line["prev0"] = edge_index.get((bid, "ceil"), -1)
            line["next0"] = edge_index.get((bid, "left_ledge"), -1)

    source_line_index = {
        (line.get("_source_topology_key"), int(line.get("_source_line_id"))): index
        for index, line in enumerate(sorted_lines)
        if line.get("_source_line_id") is not None
    }
    for line in sorted_lines:
        source_line_id = line.get("_source_line_id")
        if source_line_id is None:
            continue
        topology_key = line.get("_source_topology_key")
        for field, source_field in (
            ("prev0", "_source_prev0"),
            ("next0", "_source_next0"),
            ("prev1", "_source_prev1"),
            ("next1", "_source_next1"),
        ):
            source_target = line.get(source_field)
            if source_target is None or int(source_target) < 0:
                line[field] = -1
                continue
            target_index = source_line_index.get((topology_key, int(source_target)))
            if target_index is None:
                line[field] = -1
                continue
            current_edge = (all_verts[line["v0"]], all_verts[line["v1"]])
            target = sorted_lines[target_index]
            target_edge = (all_verts[target["v0"]], all_verts[target["v1"]])
            if field == "prev0":
                target_point = current_edge[0]
            else:
                target_point = current_edge[1]
            if min(_point_distance(target_point, target_edge[0]), _point_distance(target_point, target_edge[1])) <= 0.05:
                line[field] = target_index
            else:
                line[field] = -1

    # Preserve exact generator ownership when the runtime compiler requests it.
    # Coincident source lines remain distinct records and cannot be recovered
    # safely with a first geometric match after these tags have been removed.
    component_line_ids = {}
    if include_component_ownership:
        for line_index, line in enumerate(sorted_lines):
            owner = line.get("_block_index")
            if owner is not None:
                component_line_ids.setdefault(owner, []).append(line_index)

    # Clean up internal metadata
    for line in sorted_lines:
        line.pop("_block_id", None)
        line.pop("_edge", None)
        line.pop("_block_index", None)
        line.pop("_block_type", None)
        line.pop("_block_x", None)
        line.pop("_block_y", None)
        line.pop("_block_texture", None)
        line.pop("_yoshi_dummy", None)
        line.pop("_yoshi_special", None)
        line.pop("_source_line_id", None)
        line.pop("_source_prev0", None)
        line.pop("_source_next0", None)
        line.pop("_source_prev1", None)
        line.pop("_source_next1", None)
        line.pop("_source_topology_key", None)
        line.pop("_native_floor_slot", None)

    floor_start = 0
    floor_count = len(floors) + len(moving_lines)
    ceil_start = floor_start + floor_count
    ceil_count = len(ceilings)
    rwall_start = ceil_start + ceil_count
    rwall_count = len(rwalls)
    lwall_start = rwall_start + rwall_count
    lwall_count = len(lwalls)
    dyn_start = lwall_start + lwall_count
    dyn_count = len(dynamic)

    line_index = {id(line): index for index, line in enumerate(sorted_lines)}

    # Build one static joint plus one local-space joint per moving platform.
    static_vertex_count = len(all_verts) - sum(len(group["vertices"]) for group in moving_groups)
    static_vertices = all_verts[:static_vertex_count]
    xs = [v[0] for v in static_vertices] or [0.0]
    ys = [v[1] for v in static_vertices] or [0.0]
    margin = 8.0
    joint = {
        "floor_start": floor_start,
        "floor_count": len(floors),
        "ceil_start": ceil_start,
        "ceil_count": ceil_count,
        "rwall_start": rwall_start,
        "rwall_count": rwall_count,
        "lwall_start": lwall_start,
        "lwall_count": lwall_count,
        "dyn_start": 0,
        "dyn_count": 0,
        "left": min(xs) - margin,
        "bottom": min(ys) - margin,
        "right": max(xs) + margin,
        "top": max(ys) + margin,
        "vtx_start": 0,
        "vtx_count": static_vertex_count,
    }
    joints = [joint]
    moving_platforms = []
    moving_vertex_start = static_vertex_count
    for group in moving_groups:
        vertices = group["vertices"]
        xs = [v[0] for v in vertices]
        ys = [v[1] for v in vertices]
        joint_index = len(joints)
        joints.append({
            "floor_start": line_index[id(group["line"])],
            "floor_count": 1,
            "ceil_start": 0,
            "ceil_count": 0,
            "rwall_start": 0,
            "rwall_count": 0,
            "lwall_start": 0,
            "lwall_count": 0,
            "dyn_start": 0,
            "dyn_count": 0,
            "left": min(xs) - margin,
            "bottom": min(ys) - margin,
            "right": max(xs) + margin,
            "top": max(ys) + margin,
            "vtx_start": moving_vertex_start,
            "vtx_count": len(vertices),
        })
        moving_platforms.append({
            "block_index": group["block_index"],
            "child_index": group["child_index"],
            "joint_index": joint_index,
            "motion": group["motion"],
        })
        moving_vertex_start += len(vertices)

    collision = {
        "vertices": all_verts,
        "lines": sorted_lines,
        "joints": joints,
        "floor_start": floor_start,
        "floor_count": floor_count,
        "ceil_start": ceil_start,
        "ceil_count": ceil_count,
        "rwall_start": rwall_start,
        "rwall_count": rwall_count,
        "lwall_start": lwall_start,
        "lwall_count": lwall_count,
        "dyn_start": dyn_start,
        "dyn_count": dyn_count,
    }
    if include_component_ownership:
        collision["component_line_ids"] = component_line_ids
    if moving_platforms:
        collision["moving_platforms"] = moving_platforms
    if normalize_stage_id(stage_def.get("baseStage")) == "fountain_of_dreams":
        collision = _with_fountain_runtime_joints(collision)
    elif base_stage_id == "yoshis_story":
        collision = _with_yoshi_runtime_joints(
            collision,
            stage_floor_start=yoshi_stage_floor_start,
        )
    return collision


def _surface_edge_for_block(block, motion=None):
    x = float(block["x"])
    y = float(block["y"])
    w = float(block["width"])
    h = float(block["height"])
    btype = block.get("type", "solid")
    rotation = float(block.get("rotation", 0) or 0.0)
    hw = w / 2.0
    hh = h / 2.0

    is_rot_surface = btype in SURFACE_ONLY_TYPES
    is_angled_surface = (
        btype == "angled_platform"
        or is_rot_surface
        or abs(rotation) > 0.01
    )
    if is_angled_surface:
        local_y = 0.0 if is_rot_surface else hh
    else:
        local_y = hh

    if is_angled_surface:
        angle = math.radians(rotation)
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        def rotate(local_x, local_y):
            return (
                local_x * cos_a - local_y * sin_a,
                local_x * sin_a + local_y * cos_a,
            )

        left = rotate(-hw, local_y)
        right = rotate(hw, local_y)
    else:
        left = (-hw, local_y)
        right = (hw, local_y)

    if motion is not None:
        return left, right, "local"
    return (x + left[0], y + left[1]), (x + right[0], y + right[1]), "world"


def _edge_to_manifest(edge):
    return {
        "x0": round(float(edge[0][0]), 5),
        "y0": round(float(edge[0][1]), 5),
        "x1": round(float(edge[1][0]), 5),
        "y1": round(float(edge[1][1]), 5),
    }


def _line_edge(collision, line_id):
    line = collision["lines"][line_id]
    vertices = collision["vertices"]
    return vertices[line["v0"]], vertices[line["v1"]]


def _point_distance(a, b):
    return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1]))


def _edge_error(a, b):
    direct = max(_point_distance(a[0], b[0]), _point_distance(a[1], b[1]))
    reversed_ = max(_point_distance(a[0], b[1]), _point_distance(a[1], b[0]))
    return min(direct, reversed_)


def _edge_union(edges):
    if not edges:
        return None
    if len(edges) == 1:
        return edges[0]
    flat = [point for edge in edges for point in edge]
    min_x = min(point[0] for point in flat)
    max_x = max(point[0] for point in flat)
    avg_y = sum(point[1] for point in flat) / len(flat)
    return (min_x, avg_y), (max_x, avg_y)


def _matching_floor_lines_for_edge(collision, edge, *, tolerance=0.05):
    floor_start = collision["floor_start"]
    floor_end = floor_start + collision["floor_count"]
    matches = []

    for line_id in range(floor_start, floor_end):
        line_edge = _line_edge(collision, line_id)
        if _edge_error(edge, line_edge) <= tolerance:
            return [line_id]

    y0 = edge[0][1]
    y1 = edge[1][1]
    if abs(y0 - y1) > tolerance:
        return matches

    edge_min_x = min(edge[0][0], edge[1][0])
    edge_max_x = max(edge[0][0], edge[1][0])
    for line_id in range(floor_start, floor_end):
        line_edge = _line_edge(collision, line_id)
        if (
            abs(line_edge[0][1] - y0) > tolerance
            or abs(line_edge[1][1] - y0) > tolerance
        ):
            continue
        line_min_x = min(line_edge[0][0], line_edge[1][0])
        line_max_x = max(line_edge[0][0], line_edge[1][0])
        if max(line_min_x, edge_min_x) <= min(line_max_x, edge_max_x) + tolerance:
            matches.append(line_id)
    return matches


def _matching_lines_for_edge(collision, edge, direction, *, tolerance=0.05):
    ranges = {
        DIR_FLOOR: ("floor_start", "floor_count"),
        DIR_CEILING: ("ceil_start", "ceil_count"),
        DIR_RWALL: ("rwall_start", "rwall_count"),
        DIR_LWALL: ("lwall_start", "lwall_count"),
    }
    range_keys = ranges.get(direction)
    if range_keys is None:
        return []
    start = int(collision.get(range_keys[0], 0) or 0)
    count = int(collision.get(range_keys[1], 0) or 0)
    for line_id in range(start, start + count):
        if _edge_error(edge, _line_edge(collision, line_id)) <= tolerance:
            return [line_id]
    if direction == DIR_FLOOR:
        return _matching_floor_lines_for_edge(
            collision,
            edge,
            tolerance=tolerance,
        )
    return []


def collision_line_ids_for_explicit_segments(collision, block):
    """Resolve every authored collision segment to one generated line."""
    line_ids = []
    motion = normalize_block_motion(block)
    for segment_index, segment in enumerate(_explicit_collision_segments(block)):
        direction = _collision_segment_direction(segment)
        if segment.get("transformDirection") is True:
            direction = _transformed_segment_direction(block, direction)
        edge = _explicit_segment_edge_for_block(block, segment, motion)
        matches = _matching_lines_for_edge(
            collision,
            (edge[0], edge[1]),
            direction,
        )
        if len(matches) != 1:
            raise ValueError(
                f"collision segment {segment_index} for "
                f"{block.get('type', 'component')!r} matched "
                f"{len(matches)} generated lines"
            )
        line_ids.append(matches[0])
    return sorted(set(line_ids))


def _surface_visual_kind(block):
    btype = str(block.get("type", ""))
    if btype in SURFACE_ONLY_TYPES or btype == "angled_platform":
        return "surface_line"
    if btype != "rot_platform" and (
        btype.endswith("_platform")
        or btype in PLATFORM_TYPES
        or bool(block.get("dropThrough", False))
    ):
        return "platform"
    return "solid"


def generate_surface_manifest(stage_def, collision=None):
    """Describe the contract between authored visible surfaces and collision.

    This is intentionally an offline build artifact: screenshots can still
    catch ugly rendering, but this manifest catches invisible or shifted
    collision surfaces before Dolphin is launched.
    """
    if collision is None:
        collision = generate_collision(stage_def)

    entries = []
    failures = []
    moving_by_block = {
        int(platform["block_index"]): (motion_index, platform)
        for motion_index, platform in enumerate(collision.get("moving_platforms", []))
    }
    motion_index = 0

    for block_index, block in enumerate(stage_def.get("blocks", [])):
        motion = normalize_block_motion(block)
        current_motion_index = motion_index if motion is not None else None
        if motion is not None:
            motion_index += 1

        if not _has_custom_visual(block):
            continue

        if (
            normalize_stage_id(stage_def.get("baseStage")) == "fountain_of_dreams"
            and block.get("type") == "fountain_base"
            and not _explicit_collision_segments(block)
        ):
            continue

        if not block_has_gameplay_collision(block):
            visual_edge = _surface_edge_for_block(block, motion)
            entries.append(
                {
                    "surface_id": f"block:{block_index}:visual",
                    "block_index": block_index,
                    "block_type": block.get("type", "decorative"),
                    "component_kind": component_kind(block.get("component")),
                    "visual_expected": True,
                    "collision_expected": False,
                    "visual_kind": "decorative",
                    "edge_space": visual_edge[2],
                    "visual_edge": _edge_to_manifest((visual_edge[0], visual_edge[1])),
                    "collision_edge": None,
                    "line_ids": [],
                    "collision_directions": [],
                    "joint_index": 0,
                    "motion_index": current_motion_index,
                    "material": None,
                    "collision_materials": [],
                    "edge_error": None,
                    "ok": True,
                    "failures": [],
                }
            )
            continue

        explicit_segments = _explicit_collision_segments(block)
        native_base_stage = neutral_base_stage_for_type(block.get("type"))
        if explicit_segments and native_base_stage is None:
            for segment_index, segment in enumerate(explicit_segments):
                direction = _collision_segment_direction(segment)
                if segment.get("transformDirection") is True:
                    direction = _transformed_segment_direction(block, direction)
                material = _collision_segment_lo_flags(segment, block) & 0xFF
                visual_edge = _explicit_segment_edge_for_block(block, segment, motion)
                visual_points = (visual_edge[0], visual_edge[1])
                edge_space = visual_edge[2]
                line_ids = _matching_lines_for_edge(
                    collision,
                    visual_points,
                    direction,
                )
                collision_edges = [_line_edge(collision, line_id) for line_id in line_ids]
                collision_edge = _edge_union(collision_edges)
                edge_error = None
                entry_failures = []
                if not line_ids:
                    entry_failures.append("no matching collision line")
                elif collision_edge is None:
                    entry_failures.append("collision line has no edge")
                else:
                    edge_error = _edge_error(visual_points, collision_edge)
                    if edge_error > 0.05:
                        entry_failures.append(
                            f"visual/collision edge mismatch {edge_error:.3f}"
                        )

                line_materials = sorted(
                    {
                        collision["lines"][line_id].get("lo_flags", 0) & 0xFF
                        for line_id in line_ids
                    }
                )
                if line_materials and material not in line_materials:
                    entry_failures.append(
                        f"material {material} not present on collision lines {line_materials}"
                    )

                surface_id = f"block:{block_index}:segment:{segment_index}"
                for failure in entry_failures:
                    failures.append(f"{surface_id}: {failure}")
                entries.append(
                    {
                        "surface_id": surface_id,
                        "block_index": block_index,
                        "block_type": block.get("type", "surface"),
                        "visual_expected": True,
                        "collision_expected": True,
                        "visual_kind": "explicit_collision_segment",
                        "edge_space": edge_space,
                        "visual_edge": _edge_to_manifest(visual_points),
                        "collision_edge": (
                            _edge_to_manifest(collision_edge)
                            if collision_edge is not None
                            else None
                        ),
                        "line_ids": line_ids,
                        "collision_directions": [direction],
                        "joint_index": 0,
                        "motion_index": current_motion_index,
                        "material": material,
                        "collision_materials": line_materials,
                        "edge_error": None if edge_error is None else round(edge_error, 5),
                        "ok": not entry_failures,
                        "failures": entry_failures,
                    }
                )
            continue

        if explicit_segments:
            floor_records = []
            for segment in explicit_segments:
                direction = _collision_segment_direction(segment)
                if segment.get("transformDirection") is True:
                    direction = _transformed_segment_direction(block, direction)
                if direction != DIR_FLOOR:
                    continue
                visual_edge = _explicit_segment_edge_for_block(block, segment, motion)
                visual_points = (visual_edge[0], visual_edge[1])
                line_ids = _matching_floor_lines_for_edge(collision, visual_points)
                floor_records.append(
                    {
                        "segment": segment,
                        "edge": visual_points,
                        "edge_space": visual_edge[2],
                        "line_ids": line_ids,
                        "material": _collision_segment_lo_flags(segment, block) & 0xFF,
                    }
                )

            visual_edges = [record["edge"] for record in floor_records]
            line_ids = list(
                dict.fromkeys(
                    line_id
                    for record in floor_records
                    for line_id in record["line_ids"]
                )
            )
            collision_edges = [_line_edge(collision, line_id) for line_id in line_ids]
            visual_edge = _edge_union(visual_edges)
            collision_edge = _edge_union(collision_edges)
            entry_failures = []
            edge_errors = []
            for record in floor_records:
                if not record["line_ids"]:
                    entry_failures.append("no matching collision floor line")
                    continue
                record_collision_edge = _edge_union(
                    [_line_edge(collision, line_id) for line_id in record["line_ids"]]
                )
                if record_collision_edge is not None:
                    edge_errors.append(_edge_error(record["edge"], record_collision_edge))
            edge_error = max(edge_errors, default=None)
            if edge_error is not None and edge_error > 0.05:
                entry_failures.append(f"visual/collision edge mismatch {edge_error:.3f}")
            if not floor_records:
                entry_failures.append("explicit collision component has no floor surfaces")

            center_x = float(block.get("x", 0.0) or 0.0)
            center_record = next(
                (
                    record
                    for record in floor_records
                    if min(record["edge"][0][0], record["edge"][1][0]) - 0.05
                    <= center_x
                    <= max(record["edge"][0][0], record["edge"][1][0]) + 0.05
                ),
                floor_records[0] if floor_records else None,
            )
            material = center_record["material"] if center_record is not None else None
            line_materials = sorted(
                {
                    collision["lines"][line_id].get("lo_flags", 0) & 0xFF
                    for line_id in line_ids
                }
            )
            if material is not None and line_materials and material not in line_materials:
                entry_failures.append(
                    f"material {material} not present on collision lines {line_materials}"
                )

            surface_id = f"block:{block_index}:top"
            for failure in entry_failures:
                failures.append(f"{surface_id}: {failure}")
            entries.append(
                {
                    "surface_id": surface_id,
                    "block_index": block_index,
                    "block_type": block.get("type", "surface"),
                    "visual_expected": True,
                    "collision_expected": True,
                    "visual_kind": "native_base_prefab",
                    "edge_space": center_record["edge_space"] if center_record else "world",
                    "visual_edge": _edge_to_manifest(visual_edge) if visual_edge else None,
                    "collision_edge": _edge_to_manifest(collision_edge) if collision_edge else None,
                    "line_ids": line_ids,
                    "collision_directions": [DIR_FLOOR],
                    "joint_index": 0,
                    "motion_index": current_motion_index,
                    "material": material,
                    "collision_materials": line_materials,
                    "edge_error": None if edge_error is None else round(edge_error, 5),
                    "ok": not entry_failures,
                    "failures": entry_failures,
                }
            )
            continue

        material = _yoshi_collision_material_byte(block, stage_def.get("baseStage"))
        visual_edge = _surface_edge_for_block(block, motion)
        visual_points = (visual_edge[0], visual_edge[1])
        edge_space = visual_edge[2]
        line_ids = []
        joint_index = 0
        entry_failures = []

        if motion is not None:
            moving = moving_by_block.get(block_index)
            if moving is None:
                entry_failures.append("moving platform has no runtime joint metadata")
            else:
                current_motion_index, platform = moving
                joint_index = int(platform["joint_index"])
                line_id = int(collision["joints"][joint_index]["floor_start"])
                line_ids = [line_id]
        else:
            line_ids = _matching_floor_lines_for_edge(collision, visual_points)

        collision_edges = [_line_edge(collision, line_id) for line_id in line_ids]
        collision_edge = _edge_union(collision_edges)
        edge_error = None
        if not line_ids:
            entry_failures.append("no matching collision floor line")
        elif collision_edge is None:
            entry_failures.append("collision floor line has no edge")
        else:
            edge_error = _edge_error(visual_points, collision_edge)
            if edge_error > 0.05:
                entry_failures.append(
                    f"visual/collision edge mismatch {edge_error:.3f}"
                )

        line_materials = sorted(
            {
                collision["lines"][line_id].get("lo_flags", 0) & 0xFF
                for line_id in line_ids
            }
        )
        if line_materials and material not in line_materials:
            entry_failures.append(
                f"material {material} not present on collision lines {line_materials}"
            )

        surface_id = f"block:{block_index}:top"
        for failure in entry_failures:
            failures.append(f"{surface_id}: {failure}")
        entries.append(
            {
                "surface_id": surface_id,
                "block_index": block_index,
                "block_type": block.get("type", "surface"),
                "visual_expected": True,
                "collision_expected": True,
                "visual_kind": _surface_visual_kind(block),
                "edge_space": edge_space,
                "visual_edge": _edge_to_manifest(visual_points),
                "collision_edge": (
                    _edge_to_manifest(collision_edge)
                    if collision_edge is not None
                    else None
                ),
                "line_ids": line_ids,
                "collision_directions": [DIR_FLOOR],
                "joint_index": joint_index,
                "motion_index": current_motion_index,
                "material": material,
                "collision_materials": line_materials,
                "edge_error": None if edge_error is None else round(edge_error, 5),
                "ok": not entry_failures,
                "failures": entry_failures,
            }
        )

    return {
        "schema": "melee.surface_manifest/v1",
        "ok": not failures,
        "entry_count": len(entries),
        "failures": failures,
        "entries": entries,
    }


def _empty_collision_joint():
    return {
        "floor_start": 0,
        "floor_count": 0,
        "ceil_start": 0,
        "ceil_count": 0,
        "rwall_start": 0,
        "rwall_count": 0,
        "lwall_start": 0,
        "lwall_count": 0,
        "dyn_start": 0,
        "dyn_count": 0,
        "left": 0.0,
        "bottom": 0.0,
        "right": 0.0,
        "top": 0.0,
        "vtx_start": 0,
        "vtx_count": 0,
    }


def _with_fountain_runtime_joints(collision):
    """Keep FoD's ground-object map IDs while putting custom collision on base.

    Fountain's runtime creates the visible base as map_id 3.  If a custom FoD
    DAT only contains joint 0, the base object is bound to the wrong collision
    group and the right side of the stage can become non-solid.  Preserve the
    native 0/1/2 platform slots as empty joints and put all authored collision
    into joint 3.
    """
    base_joint = dict(collision["joints"][0])

    empty_joint = _empty_collision_joint()
    joints = [dict(empty_joint), dict(empty_joint), dict(empty_joint), base_joint]
    joints.extend(dict(joint) for joint in collision["joints"][1:])

    return {
        **collision,
        "vertices": collision["vertices"],
        "lines": collision["lines"],
        "joints": joints,
        **({"moving_platforms": [
            {**platform, "joint_index": platform["joint_index"] + 3}
            for platform in collision["moving_platforms"]
        ]} if collision.get("moving_platforms") else {}),
    }


def _with_yoshi_runtime_joints(collision, *, stage_floor_start=0):
    """Keep Yoshi's special joint 0 and put authored collision in joint 1.

    GrSt's native collision keeps a small special-object floor in joint 0 and
    the normal stage/platform collision in joint 1. Custom Yoshi stages need
    the authored collision bound to that static stage group; otherwise the
    runtime can apply the wrong ground-object transform and visuals no longer
    line up with the landable surfaces.
    """
    stage_joint = dict(collision["joints"][0])
    special_joint = dict(_empty_collision_joint())
    if stage_floor_start:
        stage_joint["floor_start"] = int(stage_floor_start)
        stage_joint["floor_count"] = max(
            0,
            int(stage_joint.get("floor_count", 0)) - int(stage_floor_start),
        )
        if collision.get("lines"):
            special_line = collision["lines"][0]
            special_v0 = collision["vertices"][int(special_line.get("v0", 0))]
            special_v1 = collision["vertices"][int(special_line.get("v1", 0))]
            special_joint.update({
                "floor_start": 0,
                "floor_count": int(stage_floor_start),
                "left": min(special_v0[0], special_v1[0]) - 8.0,
                "bottom": min(special_v0[1], special_v1[1]) - 8.0,
                "right": max(special_v0[0], special_v1[0]) + 8.0,
                "top": max(special_v0[1], special_v1[1]) + 8.0,
                "vtx_start": int(special_line.get("v0", 0)),
                "vtx_count": 2,
            })
    return {
        **collision,
        "vertices": collision["vertices"],
        "lines": collision["lines"],
        "joints": [special_joint, stage_joint,
                   *(dict(joint) for joint in collision["joints"][1:])],
        **({"moving_platforms": [
            {**platform, "joint_index": platform["joint_index"] + 1}
            for platform in collision["moving_platforms"]
        ]} if collision.get("moving_platforms") else {}),
    }


_FOUNTAIN_NATIVE_BASE_VERTICES = (
    # Native GrIz.dat base hull vertices.  Keeping the whole hull, not just
    # the floors, keeps ledge hangs and wall contact tied to the visible base.
    (6, -84.3458023071289, -5.861700057983398),
    (7, -84.4634017944336, 0.8317000269889832),
    (8, 71.4458999633789, 0.8317000269889832),
    (9, 84.4634017944336, 0.8317000269889832),
    (10, 84.3458023071289, -5.861700057983398),
    (11, -69.20950317382812, -42.94089889526367),
    (12, -73.23650360107422, -34.823699951171875),
    (13, 73.23650360107422, -34.823699951171875),
    (14, 69.20950317382812, -42.94089889526367),
    (15, 11.578200340270996, -95.77339935302734),
    (18, -11.578200340270996, -95.77339935302734),
    (19, -13.556699752807617, -82.62319946289062),
    (20, 13.55679988861084, -82.62319946289062),
    (21, -25.210399627685547, -64.89070129394531),
    (22, -40.743900299072266, -60.214500427246094),
    (23, 54.90570068359375, -55.882301330566406),
    (24, 40.743900299072266, -60.214500427246094),
    (25, 25.210500717163086, -64.89070129394531),
    (26, -54.90570068359375, -55.882301330566406),
    (27, -17.282800674438477, -72.3740005493164),
    (28, 17.282800674438477, -72.3740005493164),
    (29, -63.471500396728516, -49.97610092163086),
    (30, 63.471500396728516, -49.97610092163086),
    (31, 75.82980346679688, -26.070999145507812),
    (32, -75.82980346679688, -26.070999145507812),
    (33, -79.31079864501953, -19.55229949951172),
    (34, 79.31079864501953, -19.55229949951172),
    (35, -71.44580078125, 0.8317000269889832),
    (36, 68.34770202636719, 0.003700000001117587),
    (37, -68.34770202636719, 0.003700000001117587),
)


_FOUNTAIN_NATIVE_BASE_LINES = (
    # native_line_index, v0, v1, prev0, next0, prev1, next1, hi_flags, lo_flags
    # Use a continuous custom-stage top floor.  The native FoD base splits the
    # top edge into small ledge/slope segments; in this custom package those
    # outer segments were visually present but not reliably landable.
    (3, 7, 9, 23, 22, -1, -1, 0x0001, 0x020A),
    (8, 22, 26, 9, 29, -1, -1, 0x0002, 0x0000),
    (9, 21, 22, 30, 8, -1, -1, 0x0002, 0x0000),
    (10, 24, 25, 11, 15, -1, -1, 0x0002, 0x0000),
    (11, 23, 24, 16, 10, -1, -1, 0x0002, 0x0000),
    (13, 20, 15, 14, 12, -1, -1, 0x0004, 0x0000),
    (14, 28, 20, 15, 13, -1, -1, 0x0004, 0x0000),
    (15, 25, 28, 10, 14, -1, -1, 0x0004, 0x0000),
    (16, 30, 23, 17, 11, -1, -1, 0x0004, 0x0000),
    (17, 14, 30, 18, 16, -1, -1, 0x0004, 0x0000),
    (18, 13, 14, 19, 17, -1, -1, 0x0004, 0x0000),
    (19, 31, 13, 20, 18, -1, -1, 0x0004, 0x0000),
    (20, 34, 31, 21, 19, -1, -1, 0x0004, 0x0000),
    (21, 10, 34, 22, 20, -1, -1, 0x0004, 0x0000),
    (22, 9, 10, 3, 21, -1, -1, 0x0004, 0x0000),
    (23, 6, 7, 24, 3, -1, -1, 0x0008, 0x0000),
    (24, 33, 6, 25, 23, -1, -1, 0x0008, 0x0000),
    (25, 32, 33, 26, 24, -1, -1, 0x0008, 0x0000),
    (26, 12, 32, 27, 25, -1, -1, 0x0008, 0x0000),
    (27, 11, 12, 28, 26, -1, -1, 0x0008, 0x0000),
    (28, 29, 11, 29, 27, -1, -1, 0x0008, 0x0000),
    (29, 26, 29, 8, 28, -1, -1, 0x0008, 0x0000),
    (30, 27, 21, 31, 9, -1, -1, 0x0008, 0x0000),
    (31, 19, 27, 32, 30, -1, -1, 0x0008, 0x0000),
    (32, 18, 19, 33, 31, -1, -1, 0x0008, 0x0000),
)


def _source_ref(source, index):
    return None if index < 0 else (source, index)


def _combined_collision(vertices, lines):
    floors = [line for line in lines if (line["hi_flags"] & 0xF) == DIR_FLOOR]
    ceilings = [line for line in lines if (line["hi_flags"] & 0xF) == DIR_CEILING]
    rwalls = [line for line in lines if (line["hi_flags"] & 0xF) == DIR_RWALL]
    lwalls = [line for line in lines if (line["hi_flags"] & 0xF) == DIR_LWALL]
    dynamic = [
        line for line in lines
        if (line["hi_flags"] & 0xF)
        not in (DIR_FLOOR, DIR_CEILING, DIR_RWALL, DIR_LWALL)
    ]
    sorted_lines = floors + ceilings + rwalls + lwalls + dynamic
    source_to_index = {
        line["_source"]: index for index, line in enumerate(sorted_lines)
    }

    for line in sorted_lines:
        line["prev0"] = source_to_index.get(line.pop("_prev0_source"), -1)
        line["next0"] = source_to_index.get(line.pop("_next0_source"), -1)
        line["prev1"] = source_to_index.get(line.pop("_prev1_source"), -1)
        line["next1"] = source_to_index.get(line.pop("_next1_source"), -1)
        line.pop("_source", None)

    floor_start = 0
    floor_count = len(floors)
    ceil_start = floor_start + floor_count
    ceil_count = len(ceilings)
    rwall_start = ceil_start + ceil_count
    rwall_count = len(rwalls)
    lwall_start = rwall_start + rwall_count
    lwall_count = len(lwalls)
    dyn_start = lwall_start + lwall_count
    dyn_count = len(dynamic)

    xs = [v[0] for v in vertices]
    ys = [v[1] for v in vertices]
    margin = 8.0
    joint = {
        "floor_start": floor_start,
        "floor_count": floor_count,
        "ceil_start": ceil_start,
        "ceil_count": ceil_count,
        "rwall_start": rwall_start,
        "rwall_count": rwall_count,
        "lwall_start": lwall_start,
        "lwall_count": lwall_count,
        "dyn_start": dyn_start,
        "dyn_count": dyn_count,
        "left": min(xs) - margin,
        "bottom": min(ys) - margin,
        "right": max(xs) + margin,
        "top": max(ys) + margin,
        "vtx_start": 0,
        "vtx_count": len(vertices),
    }
    return {
        "vertices": vertices,
        "lines": sorted_lines,
        "joints": [joint],
        "floor_start": floor_start,
        "floor_count": floor_count,
        "ceil_start": ceil_start,
        "ceil_count": ceil_count,
        "rwall_start": rwall_start,
        "rwall_count": rwall_count,
        "lwall_start": lwall_start,
        "lwall_count": lwall_count,
        "dyn_start": dyn_start,
        "dyn_count": dyn_count,
    }


def _fountain_native_base_lines():
    vertices = []
    vertex_index = {}
    for native_index, x, y in _FOUNTAIN_NATIVE_BASE_VERTICES:
        vertex_index[native_index] = len(vertices)
        vertices.append((x, y))

    lines = []
    for native_index, v0, v1, prev0, next0, prev1, next1, hi_flags, lo_flags in (
        _FOUNTAIN_NATIVE_BASE_LINES
    ):
        lines.append({
            "v0": vertex_index[v0],
            "v1": vertex_index[v1],
            "hi_flags": hi_flags,
            "lo_flags": lo_flags,
            "_source": ("base", native_index),
            "_prev0_source": _source_ref("base", prev0),
            "_next0_source": _source_ref("base", next0),
            "_prev1_source": _source_ref("base", prev1),
            "_next1_source": _source_ref("base", next1),
        })
    return vertices, lines


def _generate_fountain_collision(stage_def):
    extra_blocks = [
        block for block in stage_def.get("blocks", [])
        if block.get("type") != "fountain_base"
    ]
    vertices, lines = _fountain_native_base_lines()
    if extra_blocks:
        extra_collision = generate_collision({"blocks": extra_blocks})
        vertex_offset = len(vertices)
        vertices.extend(extra_collision["vertices"])
        for index, line in enumerate(extra_collision["lines"]):
            lines.append({
                "v0": line["v0"] + vertex_offset,
                "v1": line["v1"] + vertex_offset,
                "hi_flags": line["hi_flags"],
                "lo_flags": line.get("lo_flags", 0),
                "_source": ("extra", index),
                "_prev0_source": _source_ref("extra", line.get("prev0", -1)),
                "_next0_source": _source_ref("extra", line.get("next0", -1)),
                "_prev1_source": _source_ref("extra", line.get("prev1", -1)),
                "_next1_source": _source_ref("extra", line.get("next1", -1)),
            })

    return _with_fountain_runtime_joints(_combined_collision(vertices, lines))


def _yoshi_special_floor_line(vertices):
    vi = len(vertices)
    vertices.extend([(0.0, -5000.0), (1.0, -5000.0)])
    return {
        "v0": vi,
        "v1": vi + 1,
        "hi_flags": DIR_FLOOR,
        "lo_flags": 0x0100,
        "prev0": -1,
        "next0": -1,
        "prev1": -1,
        "next1": -1,
        "_block_id": None,
        "_yoshi_special": True,
    }


def _yoshi_dummy_floor_line(vertices):
    vi = len(vertices)
    vertices.extend([(0.0, -5000.0), (1.0, -5000.0)])
    return {
        "v0": vi,
        "v1": vi + 1,
        "hi_flags": DIR_FLOOR,
        "lo_flags": 0,
        "prev0": -1,
        "next0": -1,
        "prev1": -1,
        "next1": -1,
        "_block_id": None,
        "_yoshi_dummy": True,
    }


def _yoshi_native_floor_slot(line):
    explicit_slot = line.get("_native_floor_slot")
    if explicit_slot is not None:
        return int(explicit_slot)
    block_type = line.get("_block_type")
    if block_type == "yoshis_story_left_platform":
        return 1
    if block_type == "yoshis_story_base" and line.get("_edge") == "main_floor":
        return 3
    if block_type == "yoshis_story_top_platform":
        return 4
    if block_type == "yoshis_story_right_platform":
        return 5
    if block_type in SURFACE_ONLY_TYPES and float(line.get("_block_y", 0.0) or 0.0) <= 10.0:
        block_x = float(line.get("_block_x", 0.0) or 0.0)
        return 2 if block_x < 0.0 else 6
    return None


def _order_yoshi_floor_lines(vertices, floors):
    """Preserve Yoshi's native floor IDs for runtime-bound platforms."""
    slots = {slot: None for slot in range(1, 7)}
    extras = []
    for line in floors:
        slot = _yoshi_native_floor_slot(line)
        if slot is None or slots.get(slot) is not None:
            extras.append(line)
        else:
            slots[slot] = line

    ordered = [_yoshi_special_floor_line(vertices)]
    for slot in range(1, 7):
        ordered.append(slots[slot] or _yoshi_dummy_floor_line(vertices))
    ordered.extend(extras)
    return ordered, 1


# ============================================= general points patching

# Indices into the desc[0] JObj child chain.  Confirmed by binary analysis
# of GrNBa.dat (Battlefield) and GrSt.dat (Yoshi's Story).
_CHAIN_IDX_CAM_TL   = 1   # camera bounds  (tx = left,  ty = top)
_CHAIN_IDX_CAM_BR   = 2   # camera bounds  (tx = right, ty = bottom)
_CHAIN_IDX_BLAST_TL = 3   # blast zone     (tx = left,  ty = top)
_CHAIN_IDX_BLAST_BR = 4   # blast zone     (tx = right, ty = bottom)
_CHAIN_IDX_SPAWNS   = 5   # first spawn point; spawns continue sequentially

# JObj struct field offsets (big-endian, 0x38 bytes total)
_JOBJ_FLAGS = 0x04
_JOBJ_CHILD = 0x08
_JOBJ_NEXT = 0x0C
_JOBJ_DOBJ = 0x10
_JOBJ_TX   = 0x2C
_JOBJ_TY   = 0x30
_JOBJ_TZ   = 0x34
_JOBJ_ROOT_MASK = 0x70000000
_JOBJ_INSTANCE = 1 << 12


def _walk_jobj_chain(dat, root_data_off):
    """Walk the child -> next sibling chain under a JObj root.

    Args:
        dat: bytearray of the full DAT file
        root_data_off: data-block-relative offset of the root JObj

    Returns:
        list of data-block-relative offsets, one per node in the chain
        (starting with the first child, following next pointers)
    """
    data_block_size = _u32(dat, 0x04)
    child_ptr = _u32(dat, DATA_START + root_data_off + 0x08)
    chain = []
    visited = set()
    off = child_ptr
    while off != 0 and off < data_block_size and off not in visited:
        visited.add(off)
        chain.append(off)
        off = _u32(dat, DATA_START + off + _JOBJ_NEXT)
    return chain


def _walk_jobj_preorder(dat, root_data_off, max_nodes=512):
    """Return JObj offsets in the same depth-first order used by stage x280 tags."""
    data_block_size = _u32(dat, 0x04)
    order = []
    visited = set()

    def visit(off):
        while off != 0 and off < data_block_size and off not in visited:
            visited.add(off)
            order.append(off)
            if len(order) >= max_nodes:
                return
            child = _u32(dat, DATA_START + off + 0x08)
            if child:
                visit(child)
                if len(order) >= max_nodes:
                    return
            off = _u32(dat, DATA_START + off + _JOBJ_NEXT)

    visit(root_data_off)
    return order


def _walk_runtime_jobj_preorder(dat, root_data_off, max_nodes=4096):
    """Match Stage_GetCustomMotionJObj's traversal of a loaded JObj forest."""
    data_block_size = _u32(dat, 0x04)
    order = []
    visited = set()

    def visit(off):
        while off != 0 and off < data_block_size and off not in visited:
            visited.add(off)
            order.append(off)
            if len(order) >= max_nodes:
                return
            flags = _u32(dat, DATA_START + off + _JOBJ_FLAGS)
            child = _u32(dat, DATA_START + off + _JOBJ_CHILD)
            if child and not (flags & _JOBJ_INSTANCE):
                visit(child)
                if len(order) >= max_nodes:
                    return
            off = _u32(dat, DATA_START + off + _JOBJ_NEXT)

    visit(root_data_off)
    return order


def _find_map_head(dat, root_table_start, root_count, string_table_start):
    """Return the data-block offset of the map_head root node, or None."""
    for i in range(root_count):
        off = root_table_start + i * 8
        data_off = _u32(dat, off)
        str_off = _u32(dat, off + 4)
        name = _read_cstring(dat, string_table_start + str_off)
        if name == "map_head":
            return data_off
    return None


def _dat_root_entries(dat):
    """Return named root entries with their table and data-block offsets."""
    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    root_count = _u32(dat, 0x0C)
    extern_count = _u32(dat, 0x10)
    reloc_table_start = DATA_START + data_block_size
    root_table_start = reloc_table_start + reloc_count * 4
    extern_table_start = root_table_start + root_count * 8
    string_table_start = extern_table_start + extern_count * 8
    entries = {}
    for index in range(root_count):
        entry_offset = root_table_start + index * 8
        data_offset = _u32(dat, entry_offset)
        string_offset = _u32(dat, entry_offset + 4)
        entries[_read_cstring(dat, string_table_start + string_offset)] = {
            "index": index,
            "entry_offset": entry_offset,
            "data_offset": data_offset,
        }
    return entries


def _static_map_plit_ranges(source):
    """Return the exact storage of a supported static ``LightList**`` graph.

    Structure sizes follow melee/sc/types.h and baselib/{lobj,wobj}.h.  Do not
    infer object sizes from the next relocation target: targets can point into
    an allocation.  Unknown classes, constraints, or active animations retain
    the existing whole-archive import path instead of risking a truncated graph.
    """
    data_size = _u32(source, 0x04)
    reloc_start = DATA_START + data_size
    relocs = {
        _u32(source, reloc_start + index * 4)
        for index in range(_u32(source, 0x08))
    }
    roots = _dat_root_entries(source)
    if "map_plit" not in roots:
        return None
    ranges = []
    pointer_fields = set()
    visited = set()

    def include(offset, size):
        if offset < 0 or offset % 4 or offset + size > data_size:
            raise ValueError("Invalid light graph storage")
        ranges.append((offset, offset + size))

    def pointer(offset):
        include(offset, 4)
        pointer_fields.add(offset)
        value = _source_u32(source, offset)
        if bool(value) != (offset in relocs):
            raise ValueError("Unsupported light pointer relocation")
        return value

    def pointer_array(offset):
        values = []
        for index in range(64):
            value = pointer(offset + index * 4)
            if not value:
                return values
            values.append(value)
        raise ValueError("Unterminated light pointer array")

    def world_object(offset):
        if not offset:
            return
        include(offset, 0x14)
        if pointer(offset) or pointer(offset + 0x10):
            raise ValueError("Custom or constrained light world object")

    def light_descriptor(offset):
        while offset:
            if offset in visited:
                return
            visited.add(offset)
            include(offset, 0x1C)
            if pointer(offset):
                raise ValueError("Custom light class")
            next_offset = pointer(offset + 4)
            flags, attn_flags = struct.unpack_from(
                ">HH", source, DATA_START + offset + 8
            )
            world_object(pointer(offset + 0x10))
            world_object(pointer(offset + 0x14))
            parameters = pointer(offset + 0x18)
            light_type = flags & 3
            if parameters:
                if light_type == 0:
                    raise ValueError("Unexpected ambient light parameters")
                size = {1: 4, 2: 12, 3: 20}[light_type]
                if (light_type == 2 and attn_flags & 1) or (
                    light_type == 3 and attn_flags
                ):
                    size = 24
                include(parameters, size)
            offset = next_offset

    try:
        for entry in pointer_array(roots["map_plit"]["data_offset"]):
            include(entry, 8)
            descriptor = pointer(entry)
            if not descriptor:
                raise ValueError("Empty light descriptor")
            light_descriptor(descriptor)
            animations = pointer(entry + 4)
            if animations:
                for animation in pointer_array(animations):
                    include(animation, 0x10)
                    if any(pointer(animation + index * 4) for index in range(4)):
                        raise ValueError("Active light animation")
        merged = []
        for start, end in sorted(ranges):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
            else:
                merged.append((start, end))
        for start, end in merged:
            if any(
                start <= offset < end and offset not in pointer_fields
                for offset in relocs
            ):
                raise ValueError("Unrecognized pointer inside light storage")
        return merged
    except (ValueError, struct.error):
        return None


def _replace_dat_roots_from_source(dat, source_raw, root_names):
    """Clone source data and point selected host roots at the cloned graph.

    Static source lighting copies only its light graph: copying a complete
    archive here also duplicates megabytes of textures later copied by the
    visual builder.  Unknown environment structures keep the conservative
    whole-source copy, with every relocation rebased as before.
    """
    requested = tuple(dict.fromkeys(str(name) for name in root_names if name))
    if not requested:
        return bytearray(dat)

    host = bytearray(dat)
    source = bytearray(source_raw)
    host_entries = _dat_root_entries(host)
    source_entries = _dat_root_entries(source)
    missing_host = [name for name in requested if name not in host_entries]
    missing_source = [name for name in requested if name not in source_entries]
    if missing_host or missing_source:
        details = []
        if missing_host:
            details.append(f"host roots missing {', '.join(missing_host)}")
        if missing_source:
            details.append(f"source roots missing {', '.join(missing_source)}")
        raise ValueError("Cannot import source environment: " + "; ".join(details))

    host_data_size = _u32(host, 0x04)
    host_reloc_count = _u32(host, 0x08)
    host_root_count = _u32(host, 0x0C)
    host_extern_count = _u32(host, 0x10)
    host_reloc_start = DATA_START + host_data_size
    host_root_start = host_reloc_start + host_reloc_count * 4
    host_extern_start = host_root_start + host_root_count * 8
    host_string_start = host_extern_start + host_extern_count * 8

    source_data_size = _u32(source, 0x04)
    source_reloc_count = _u32(source, 0x08)
    source_reloc_start = DATA_START + source_data_size
    source_ranges = (
        _static_map_plit_ranges(source) if requested == ("map_plit",) else None
    )
    if source_ranges is None:
        source_ranges = [(0, source_data_size)]
    append_data = bytearray()
    cloned_ranges = []
    for start, end in source_ranges:
        cloned_offset = _align_up(host_data_size + len(append_data), 4)
        append_data.extend(b"\x00" * (cloned_offset - host_data_size - len(append_data)))
        cloned_ranges.append((start, end, cloned_offset))
        append_data.extend(source[DATA_START + start : DATA_START + end])

    def cloned_source_offset(source_offset):
        for start, end, cloned_offset in cloned_ranges:
            if start <= source_offset < end:
                return cloned_offset + source_offset - start
        raise ValueError("Source environment pointer escaped the cloned graph")

    new_relocs = {
        _u32(host, host_reloc_start + index * 4)
        for index in range(host_reloc_count)
    }
    for index in range(source_reloc_count):
        source_pointer_offset = _u32(source, source_reloc_start + index * 4)
        if not any(start <= source_pointer_offset < end for start, end in source_ranges):
            continue
        source_target_offset = _source_u32(source, source_pointer_offset)
        cloned_pointer_offset = cloned_source_offset(source_pointer_offset)
        struct.pack_into(
            ">I",
            append_data,
            cloned_pointer_offset - host_data_size,
            cloned_source_offset(source_target_offset),
        )
        new_relocs.add(cloned_pointer_offset)

    _pad_bytearray(append_data)
    root_tail = bytearray(host[host_root_start:])
    for name in requested:
        host_entry_index = host_entries[name]["index"]
        source_data_offset = source_entries[name]["data_offset"]
        struct.pack_into(
            ">I",
            root_tail,
            host_entry_index * 8,
            cloned_source_offset(source_data_offset),
        )

    old_data = bytes(host[DATA_START : DATA_START + host_data_size])
    relocation_bytes = b"".join(
        struct.pack(">I", offset) for offset in sorted(new_relocs)
    )
    result = bytearray(host[:DATA_START])
    result += old_data
    result += append_data
    result += relocation_bytes
    result += root_tail
    _pad_bytearray(result)
    struct.pack_into(">I", result, 0x00, len(result))
    struct.pack_into(">I", result, 0x04, host_data_size + len(append_data))
    struct.pack_into(">I", result, 0x08, len(new_relocs))
    return result


def patch_general_points(dat, stage_def,
                         root_table_start, root_count,
                         string_table_start):
    """Patch camera bounds, blast zones, and spawn positions in-place.

    Modifies *dat* (a bytearray) directly.  Returns the number of nodes
    patched (for diagnostics), or 0 if no general-point data was found
    in either the DAT or the stage definition.
    """
    # ---- bail out early if there is nothing to patch ----
    has_blast = "blast_zone" in stage_def
    has_cam   = "camera_bounds" in stage_def
    has_spawn = "spawns" in stage_def
    has_resp  = "respawns" in stage_def
    if not (has_blast or has_cam or has_spawn or has_resp):
        return 0

    # ---- locate map_head -> desc[0] -> root JObj ----
    mh_off = _find_map_head(dat, root_table_start, root_count,
                            string_table_start)
    if mh_off is None:
        return 0

    mh_base = DATA_START + mh_off
    desc_ptr   = _u32(dat, mh_base + 0x08)   # model descriptor array ptr
    desc_count = _u32(dat, mh_base + 0x0C)
    if desc_count == 0 or desc_ptr == 0:
        return 0

    # desc[0].joint_ptr  (first field of the 0x34-byte descriptor)
    desc0_joint = _u32(dat, DATA_START + desc_ptr + 0x00)
    if desc0_joint == 0:
        return 0

    chain = _walk_jobj_chain(dat, desc0_joint)
    if len(chain) < 5:
        # Need at least: center, cam_tl, cam_br, blast_tl, blast_br
        return 0

    patched = 0
    imported_stage = stage_def.get("importedStage")
    uses_preserved_source_stage = (
        isinstance(imported_stage, dict)
        and bool(imported_stage.get("assetId") or imported_stage.get("id"))
        and imported_stage.get("preserveSourceVisuals") is not False
    )

    # ---- helper: write tx/ty of a JObj at a data-block offset ----
    def _set_txty(data_off, tx, ty):
        nonlocal patched
        file_off = DATA_START + data_off
        struct.pack_into(">f", dat, file_off + _JOBJ_TX, float(tx))
        struct.pack_into(">f", dat, file_off + _JOBJ_TY, float(ty))
        patched += 1

    def _patch_mapped_stage_info_points():
        """Patch landmarks that Melee maps into stage_info.x280 spawn slots."""
        base_stage_id = normalize_stage_id(stage_def.get("baseStage")) or "battlefield"

        def _local_stage_info_point(point):
            return stage_info_landmark_local_xy(base_stage_id, point["x"], point["y"])

        point_by_x280 = {}
        if has_spawn:
            for i, sp in enumerate(stage_def["spawns"][:4]):
                point_by_x280[i] = sp
        if has_resp:
            for i, rp in enumerate(stage_def["respawns"][:4]):
                point_by_x280[4 + i] = rp
        if not point_by_x280:
            return 0

        def _ensure_x280_landmarks():
            """Append missing x280 landmark nodes used by spawn/respawn slots."""
            data_block_size = _u32(dat, 0x04)
            map_head_file = DATA_START + mh_off
            table_ptr = _u32(dat, map_head_file + 0x00)
            table_count = _u32(dat, map_head_file + 0x04)
            if table_ptr == 0 or table_ptr >= data_block_size:
                return 0

            for entry_index in range(table_count):
                entry_data_off = table_ptr + entry_index * 0x0C
                entry = DATA_START + entry_data_off
                root = _u32(dat, entry + 0x00)
                point_list = _u32(dat, entry + 0x04)
                point_count = _u32(dat, entry + 0x08)
                if root == 0:
                    continue
                if root >= data_block_size or (point_count and point_list >= data_block_size):
                    continue
                order = _walk_jobj_preorder(dat, root)
                if not order:
                    continue

                existing = set()
                old_point_bytes = bytearray()
                for point_index in range(point_count):
                    item = DATA_START + point_list + point_index * 4
                    old_point_bytes.extend(dat[item : item + 4])
                    existing.add(struct.unpack_from(">h", dat, item + 0x02)[0])
                missing = [
                    x280_index
                    for x280_index in sorted(point_by_x280)
                    if x280_index not in existing
                ]
                if not missing:
                    return 0

                append_base = _u32(dat, 0x04)
                new_point_list = append_base
                new_point_bytes = bytearray(old_point_bytes)
                for index, x280_index in enumerate(missing):
                    node_index = len(order) + index
                    new_point_bytes.extend(struct.pack(">hh", node_index, x280_index))
                _pad_bytearray(new_point_bytes)

                new_node_base = append_base + len(new_point_bytes)
                new_node_bytes = bytearray()
                new_node_relocs = []
                for index, x280_index in enumerate(missing):
                    node_off = new_node_base + index * 0x40
                    next_off = (
                        new_node_base + (index + 1) * 0x40
                        if index + 1 < len(missing)
                        else 0
                    )
                    node = bytearray(0x40)
                    if next_off:
                        struct.pack_into(">I", node, _JOBJ_NEXT, next_off)
                        new_node_relocs.append(node_off + _JOBJ_NEXT)
                    point = point_by_x280[x280_index]
                    local_x, local_y = _local_stage_info_point(point)
                    struct.pack_into(">f", node, _JOBJ_TX, local_x)
                    struct.pack_into(">f", node, _JOBJ_TY, local_y)
                    struct.pack_into(">f", node, 0x20, 1.0)
                    struct.pack_into(">f", node, 0x24, 1.0)
                    struct.pack_into(">f", node, 0x28, 1.0)
                    new_node_bytes.extend(node)

                last_node = order[-1]
                extra_relocs = {
                    entry_data_off + 0x04,
                    last_node + _JOBJ_NEXT,
                    *new_node_relocs,
                }
                struct.pack_into(">I", dat, entry + 0x04, new_point_list)
                struct.pack_into(">I", dat, entry + 0x08, point_count + len(missing))
                struct.pack_into(">I", dat, DATA_START + last_node + _JOBJ_NEXT, new_node_base)
                dat[:] = _append_data_block(dat, new_point_bytes + new_node_bytes, extra_relocs)
                return len(missing)
            return 0

        _ensure_x280_landmarks()

        data_block_size = _u32(dat, 0x04)
        map_head_file = DATA_START + mh_off
        table_ptr = _u32(dat, map_head_file + 0x00)
        table_count = _u32(dat, map_head_file + 0x04)
        if table_ptr == 0 or table_ptr >= data_block_size:
            return 0

        before = patched
        for entry_index in range(table_count):
            entry = DATA_START + table_ptr + entry_index * 0x0C
            root = _u32(dat, entry + 0x00)
            point_list = _u32(dat, entry + 0x04)
            point_count = _u32(dat, entry + 0x08)
            if root == 0:
                continue
            if root >= data_block_size or (point_count and point_list >= data_block_size):
                continue

            order = _walk_jobj_preorder(dat, root)
            if not order:
                continue
            for point_index in range(point_count):
                item = DATA_START + point_list + point_index * 4
                node_index = struct.unpack_from(">h", dat, item + 0x00)[0]
                x280_index = struct.unpack_from(">h", dat, item + 0x02)[0]
                point = point_by_x280.get(x280_index)
                if point is None or node_index < 0 or node_index >= len(order):
                    continue
                local_x, local_y = _local_stage_info_point(point)
                _set_txty(order[node_index], local_x, local_y)
        return patched - before

    # ---- camera bounds ----
    if has_cam:
        cb = stage_def["camera_bounds"]
        _set_txty(chain[_CHAIN_IDX_CAM_TL], cb["left"],  cb["top"])
        _set_txty(chain[_CHAIN_IDX_CAM_BR], cb["right"], cb["bottom"])

    # ---- blast zones ----
    if has_blast:
        bz = stage_def["blast_zone"]
        _set_txty(chain[_CHAIN_IDX_BLAST_TL], bz["left"],  bz["top"])
        _set_txty(chain[_CHAIN_IDX_BLAST_BR], bz["right"], bz["bottom"])

    # ---- spawn points (initial match-start positions) ----
    # These overwrite chain nodes starting at _CHAIN_IDX_SPAWNS.
    # Up to 4 positions; extra chain nodes are left untouched.
    uses_fod_mapped_stage_info_points = (
        normalize_stage_id(stage_def.get("baseStage")) == "fountain_of_dreams"
    )
    if not uses_preserved_source_stage:
        _patch_mapped_stage_info_points()

    if has_spawn and not uses_fod_mapped_stage_info_points:
        spawns = stage_def["spawns"]
        for i, sp in enumerate(spawns[:4]):
            idx = _CHAIN_IDX_SPAWNS + i
            if idx < len(chain):
                _set_txty(chain[idx], sp["x"], sp["y"])

    # ---- respawn platforms ----
    # Written to the 4 chain nodes immediately after the spawn nodes.
    if has_resp and not uses_fod_mapped_stage_info_points:
        resp_start = _CHAIN_IDX_SPAWNS + max(len(stage_def.get("spawns", [])), 4)
        resps = stage_def["respawns"]
        for i, rp in enumerate(resps[:4]):
            idx = resp_start + i
            if idx < len(chain):
                _set_txty(chain[idx], rp["x"], rp["y"])

    return patched


# ============================================= custom geometry injection

# Range of data in Battlefield DAT used exclusively by model descriptor 6.
# This spans the display list buffers, PObj/DObj/MObj structs, and JObj tree.
# We can safely overwrite this entire range with custom geometry.
_DESC6_DATA_START = 0x00009720  # first display list buffer
_DESC6_DATA_END   = 0x0001A7A8  # end of last JObj (0x1A768 + 0x40)

# External pointers that reference the desc6 root JObj (0x1A3A8):
#   0x1B0   = descriptor 6 JObj field (desc_array + 6*0x34)
#   0x1BED0 = anim_joint model pointer
_DESC6_JOBJ_PTR_OFFSET = 0x000001B0
_DESC6_ANIM_JOBJ_PTR   = 0x0001BED0

# Depth of box geometry (Z axis)
_BOX_DEPTH = 5.0
_MIN_PLATFORM_VISUAL_HEIGHT = 7.0


def _parse_color(color):
    """Parse a color from various formats to (r, g, b, a) tuple."""
    if isinstance(color, (list, tuple)):
        if len(color) >= 4:
            return tuple(color[:4])
        elif len(color) == 3:
            return (color[0], color[1], color[2], 255)
    elif isinstance(color, str) and color.startswith("#"):
        h = color.lstrip("#")
        r = int(h[0:2], 16)
        g = int(h[2:4], 16)
        b = int(h[4:6], 16)
        return (r, g, b, 255)
    return (100, 100, 100, 255)


def inject_custom_geometry(dat, stage_def, texture_bundles=None, blocks_dir=None):
    """Replace descriptor 6's visual model with custom colored box geometry.

    Generates a complete HSD model chain (JObj->DObj->MObj->PObj with GX
    display lists) for each block in the stage definition, writing the data
    into the region previously occupied by Battlefield's visual model.

    Blocks can specify a "texture" key (e.g., "battlefield_platform") to use
    a real Melee texture instead of solid vertex colors.  The texture data
    is written once and shared across all blocks that reference the same
    texture name.

    Args:
        dat: bytearray of the full DAT file
        stage_def: dict with "blocks" array from the stage definition
        texture_bundles: optional dict mapping texture name -> TextureBundle

    Returns:
        int: number of blocks rendered, or 0 if no geometry was injected
    """
    blocks = stage_def.get("blocks", [])
    if not blocks:
        return 0

    # ---- Parse DAT header for relocation table access ----
    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    root_count = _u32(dat, 0x0C)
    extern_count = _u32(dat, 0x10)

    reloc_table_start = DATA_START + data_block_size
    root_table_start = reloc_table_start + reloc_count * 4

    # ---- Read existing relocation table ----
    old_relocs = set()
    for i in range(reloc_count):
        off = reloc_table_start + i * 4
        old_relocs.add(_u32(dat, off))

    # ---- Remove relocs within the overwrite range ----
    new_relocs = set()
    for r in old_relocs:
        if _DESC6_DATA_START <= r < _DESC6_DATA_END:
            continue  # remove old relocs in our overwrite range
        new_relocs.add(r)

    # ---- Zero out the overwrite range ----
    overwrite_start_file = DATA_START + _DESC6_DATA_START
    overwrite_end_file = DATA_START + _DESC6_DATA_END
    dat[overwrite_start_file:overwrite_end_file] = (
        b"\x00" * (_DESC6_DATA_END - _DESC6_DATA_START)
    )

    # ---- Allocator for writing into the overwrite range ----
    write_cursor = _DESC6_DATA_START

    def alloc(size, align=4):
        nonlocal write_cursor
        # Align
        while write_cursor % align != 0:
            write_cursor += 1
        offset = write_cursor
        write_cursor += size
        if write_cursor > _DESC6_DATA_END:
            raise ValueError(
                f"Custom geometry overflow: need 0x{write_cursor:X}, "
                f"limit 0x{_DESC6_DATA_END:X}"
            )
        return offset

    def write_ptr(at_offset, target_offset):
        _write_ptr_at(dat, new_relocs, at_offset, target_offset)

    def write_u32(at_offset, value):
        _write_u32_at(dat, at_offset, value)

    def write_u16(at_offset, value):
        struct.pack_into(">H", dat, DATA_START + at_offset, value & 0xFFFF)

    def write_u8(at_offset, value):
        dat[DATA_START + at_offset] = value & 0xFF

    def write_f32(at_offset, value):
        struct.pack_into(">f", dat, DATA_START + at_offset, float(value))

    def write_bytes_at(at_offset, raw):
        _write_bytes_at(dat, at_offset, raw)

    def source_vdl_entries(source_raw, source_vdl_off, vdl_size):
        entries = []
        for entry_off in range(0, vdl_size, 0x18):
            file_off = DATA_START + source_vdl_off + entry_off
            attr = _u32(source_raw, file_off + 0x00)
            entry = {
                "entry_off": entry_off,
                "attr": attr,
                "type": _u32(source_raw, file_off + 0x04),
                "components": _u32(source_raw, file_off + 0x08),
                "format": _u32(source_raw, file_off + 0x0C),
                "frac": source_raw[file_off + 0x10],
                "stride": _source_u16(source_raw, source_vdl_off + entry_off + 0x12),
                "buffer": _source_u32(source_raw, source_vdl_off + entry_off + 0x14),
            }
            entries.append(entry)
            if attr == 0xFF:
                break
        if not entries or entries[-1]["attr"] != 0xFF:
            raise ValueError(
                f"Exact platform VDL 0x{source_vdl_off:X} size 0x{vdl_size:X} "
                "does not include its GX_VA_NULL terminator"
            )
        return entries

    def clone_side_filtered_position_buffer(source_raw, source_tag, shared, source, source_vdl_off, entries):
        side_filter = source.get("side_filter")
        if side_filter not in {"left", "right"}:
            raise ValueError(f"Unsupported side filter {side_filter!r}")

        pos_entries = [entry for entry in entries if entry["attr"] == 9 and entry["buffer"]]
        if len(pos_entries) != 1:
            raise ValueError(
                f"Exact platform side filter needs one POS buffer at VDL 0x{source_vdl_off:X}"
            )
        pos_entry = pos_entries[0]
        if pos_entry["components"] != 1 or pos_entry["format"] != 3:
            raise ValueError(
                f"Exact platform side filter only supports S16 XYZ positions at VDL "
                f"0x{source_vdl_off:X}"
            )

        source_buffer_off = pos_entry["buffer"]
        buffer_meta = shared.get("buffers", {}).get(source_buffer_off, {})
        buffer_size = buffer_meta.get("size")
        if buffer_size is None:
            later_buffers = sorted(
                entry["buffer"]
                for entry in entries
                if entry["buffer"] and entry["buffer"] > source_buffer_off
            )
            if later_buffers:
                buffer_size = later_buffers[0] - source_buffer_off
        if buffer_size is None:
            raise ValueError(
                f"Exact platform side filter cannot infer POS buffer size at "
                f"0x{source_buffer_off:X}"
            )

        clone_key = (
            source_tag,
            source_vdl_off,
            source_buffer_off,
            side_filter,
        )
        filtered_map = exact_clone_cache.setdefault("side_filtered_position_buffers", {})
        if clone_key in filtered_map:
            return filtered_map[clone_key]

        stride = int(pos_entry["stride"])
        if stride < 6:
            raise ValueError(
                f"Exact platform side filter expected POS stride >= 6, got {stride}"
            )
        frac = int(pos_entry["frac"])
        scale = 1 << frac
        cutoff = int(round(float(source.get("side_filter_x_cutoff", 35.0)) * scale))
        raw = bytearray(_copy_source_bytes(source_raw, source_buffer_off, int(buffer_size)))

        keep_offsets = []
        for cursor in range(0, len(raw) - stride + 1, stride):
            x, _, _ = struct.unpack_from(">hhh", raw, cursor)
            keep = x <= -cutoff if side_filter == "left" else x >= cutoff
            if keep:
                keep_offsets.append(cursor)
        if not keep_offsets:
            raise ValueError(
                f"Exact platform side filter {side_filter!r} found no vertices at "
                f"VDL 0x{source_vdl_off:X}"
            )

        keep_set = set(keep_offsets)
        anchor = struct.unpack_from(">hhh", raw, keep_offsets[0])
        for cursor in range(0, len(raw) - stride + 1, stride):
            if cursor not in keep_set:
                struct.pack_into(">hhh", raw, cursor, *anchor)

        clone_off = alloc(len(raw), align=buffer_meta.get("align", 0x20))
        write_bytes_at(clone_off, raw)
        filtered_map[clone_key] = clone_off
        return clone_off

    def clone_exact_platform_vdl(
        source_raw,
        source_tag,
        shared,
        source,
        source_vdl_off,
        *,
        original_non_position_buffers=False,
    ):
        vdl_size = shared["vtxdesc_defs"].get(source_vdl_off)
        if vdl_size is None:
            raise ValueError(
                f"Unsupported exact platform VDL 0x{source_vdl_off:X} for exact clone"
            )

        vdl_key = (
            source_tag,
            source_vdl_off,
            bool(original_non_position_buffers),
        )
        vdl_map = exact_clone_cache.setdefault("vdls", {})
        if vdl_key in vdl_map:
            return vdl_map[vdl_key]

        entries = source_vdl_entries(source_raw, source_vdl_off, vdl_size)
        vdl_off = alloc(vdl_size)
        write_bytes_at(vdl_off, _copy_source_bytes(source_raw, source_vdl_off, vdl_size))
        buffer_map = exact_clone_cache.setdefault("buffers", {})
        for entry in entries:
            entry_off = entry["entry_off"]
            ptr_value = entry["buffer"]
            if ptr_value == 0:
                write_u32(vdl_off + entry_off + 0x14, 0)
            elif original_non_position_buffers:
                write_ptr(vdl_off + entry_off + 0x14, ptr_value)
            else:
                buffer_key = (source_tag, ptr_value)
                if buffer_key not in buffer_map:
                    raise ValueError(
                        f"Unsupported exact platform VDL pointer 0x{ptr_value:X} "
                        f"at 0x{source_vdl_off + entry_off:X}"
                    )
                write_ptr(vdl_off + entry_off + 0x14, buffer_map[buffer_key])
            if entry["attr"] == 0xFF:
                break
        vdl_map[vdl_key] = vdl_off
        return vdl_off

    # ---- Load exact source meshes that can be cloned into the generic root ----
    exact_source_raws = {}
    exact_clone_cache = {}
    if blocks_dir:
        exact_filenames = set()
        for block in blocks:
            if block_has_motion(block):
                continue
            canonical = _generic_exact_platform_type(block)
            if canonical is None:
                continue
            shared, _ = _native_exact_platform_source(canonical)
            if shared is not None:
                exact_filenames.add(shared["dat_filename"])
        for dat_filename in exact_filenames:
            source_path = os.path.join(blocks_dir, dat_filename)
            if not os.path.isfile(source_path):
                raise ValueError(f"Missing source DAT for exact mesh import: {source_path}")
            with open(source_path, "rb") as handle:
                exact_source_raws[dat_filename] = handle.read()

    # ---- Write shared texture data (once per unique texture) ----
    # Maps texture_name -> dict with offsets of shared resources
    _tex_shared = {}

    if texture_bundles is None:
        texture_bundles = {}

    def _ensure_texture_written(tex_name):
        """Write texture data + ImageDesc + TlutDesc for a texture bundle.

        Only writes once per texture name; subsequent calls return cached
        offsets.  Returns a dict with keys:
            imagedesc_off, tlutdesc_off (or 0), image_format, etc.
        """
        if tex_name in _tex_shared:
            return _tex_shared[tex_name]

        bundle = texture_bundles[tex_name]

        # Write raw image data (0x20-aligned for GX DMA)
        img_data_off = alloc(len(bundle.image_data), align=0x20)
        write_bytes_at(img_data_off, bundle.image_data)

        # Write ImageDesc (0x18 bytes)
        idesc_off = alloc(0x18)
        write_ptr(idesc_off + 0x00, img_data_off)          # image_ptr
        write_u16(idesc_off + 0x04, bundle.image_width)    # width
        write_u16(idesc_off + 0x06, bundle.image_height)   # height
        write_u32(idesc_off + 0x08, bundle.image_format)   # format
        write_u32(idesc_off + 0x0C, bundle.mipmap)         # mipmap
        write_f32(idesc_off + 0x10, bundle.min_lod)        # minLOD
        write_f32(idesc_off + 0x14, bundle.max_lod)        # maxLOD

        # Write TlutDesc if needed
        tlut_off = 0
        if bundle.tlut_data and bundle.image_format in (8, 9, 10):
            # Write raw palette data (0x20-aligned)
            tlut_data_off = alloc(len(bundle.tlut_data), align=0x20)
            write_bytes_at(tlut_data_off, bundle.tlut_data)

            # TlutDesc (0x10 bytes — ptr, u32 fmt, u32 name, u16 n_entries + pad)
            tlut_off = alloc(0x10)
            write_ptr(tlut_off + 0x00, tlut_data_off)           # lut data
            write_u32(tlut_off + 0x04, bundle.tlut_format)      # format
            write_u32(tlut_off + 0x08, bundle.tlut_name)        # tlut_name
            write_u16(tlut_off + 0x0C, bundle.tlut_n_entries)   # n_entries

        info = {
            "imagedesc_off": idesc_off,
            "tlutdesc_off": tlut_off,
            "bundle": bundle,
        }
        _tex_shared[tex_name] = info
        return info

    # ---- Build geometry for each block ----
    def build_box(width, height, depth, color_rgba, tx, ty, rotation_deg=0.0):
        """Build a complete colored box with JObj at (tx, ty).

        Returns the data-block offset of the JObj.
        """
        hw = width / 2.0
        hh = height / 2.0
        hd = depth / 2.0
        angle = math.radians(float(rotation_deg or 0.0))
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        def rotate_position(px, py, pz):
            return (
                px * cos_a - py * sin_a,
                px * sin_a + py * cos_a,
                pz,
            )

        r, g, b, a = color_rgba
        dr = max(0, int(r * 0.6))
        dg = max(0, int(g * 0.6))
        db = max(0, int(b * 0.6))

        # Position buffer: 8 vertices
        positions = [
            (-hw, +hh, -hd),  # 0: top-left-front
            (+hw, +hh, -hd),  # 1: top-right-front
            (+hw, +hh, +hd),  # 2: top-right-back
            (-hw, +hh, +hd),  # 3: top-left-back
            (-hw, -hh, -hd),  # 4: bot-left-front
            (+hw, -hh, -hd),  # 5: bot-right-front
            (+hw, -hh, +hd),  # 6: bot-right-back
            (-hw, -hh, +hd),  # 7: bot-left-back
        ]
        positions = [rotate_position(px, py, pz) for (px, py, pz) in positions]

        pos_buf = alloc(len(positions) * 12)
        for i, (px, py, pz) in enumerate(positions):
            write_f32(pos_buf + i * 12, px)
            write_f32(pos_buf + i * 12 + 4, py)
            write_f32(pos_buf + i * 12 + 8, pz)

        # Display list: 6 faces as GX_QUADS
        faces = [
            ([0, 1, 2, 3], (r, g, b, a)),       # top (+Y) - main color
            ([7, 6, 5, 4], (dr, dg, db, a)),     # bottom (-Y)
            ([4, 5, 1, 0], (dr, dg, db, a)),     # front (-Z)
            ([3, 2, 6, 7], (dr, dg, db, a)),     # back (+Z)
            ([5, 6, 2, 1], (dr, dg, db, a)),     # right (+X)
            ([0, 3, 7, 4], (dr, dg, db, a)),     # left (-X)
        ]

        dl_bytes = bytearray()
        for indices, (cr, cg, cb, ca) in faces:
            dl_bytes.append(0x80)  # GX_QUADS
            dl_bytes += struct.pack(">H", 4)
            for idx in indices:
                dl_bytes.append(idx)          # INDEX8 pos
                dl_bytes += bytes([cr, cg, cb, ca])  # DIRECT RGBA8
        dl_bytes.append(0x00)  # NOP terminator

        # Pad to 0x20 alignment
        while len(dl_bytes) % 0x20 != 0:
            dl_bytes.append(0x00)

        dl_offset = alloc(len(dl_bytes), align=0x20)
        write_bytes_at(dl_offset, dl_bytes)
        n_display = len(dl_bytes) // 0x20

        # VtxDescList: POS(INDEX8,F32), CLR0(DIRECT,RGBA8), NULL
        vdl = alloc(3 * 0x18)

        # POS descriptor
        write_u32(vdl + 0x00, 9)       # GX_VA_POS
        write_u32(vdl + 0x04, 2)       # INDEX8
        write_u32(vdl + 0x08, 1)       # POS_XYZ
        write_u32(vdl + 0x0C, 4)       # F32
        write_u8(vdl + 0x10, 0)        # frac
        write_u8(vdl + 0x11, 0)        # pad
        write_u16(vdl + 0x12, 12)      # stride
        write_ptr(vdl + 0x14, pos_buf)

        # CLR0 descriptor
        clr = vdl + 0x18
        write_u32(clr + 0x00, 11)      # GX_VA_CLR0
        write_u32(clr + 0x04, 1)       # DIRECT
        write_u32(clr + 0x08, 1)       # CLR_RGBA
        write_u32(clr + 0x0C, 2)       # RGBX8 (RGBA8)
        write_u8(clr + 0x10, 0)
        write_u8(clr + 0x11, 0)
        write_u16(clr + 0x12, 4)
        write_u32(clr + 0x14, 0)       # no buffer for DIRECT

        # NULL terminator
        write_u32(vdl + 0x30, 0xFF)    # GX_VA_NULL

        # PObj (0x18 bytes)
        pobj = alloc(0x18)
        write_u32(pobj + 0x00, 0)              # class_name
        write_u32(pobj + 0x04, 0)              # next
        write_ptr(pobj + 0x08, vdl)            # vtx_desc_list
        write_u16(pobj + 0x0C, 0x0000)         # flags
        write_u16(pobj + 0x0E, n_display)      # display_list_blocks
        write_ptr(pobj + 0x10, dl_offset)      # display_list
        write_u32(pobj + 0x14, 0)              # no envelope

        # Material (0x14 bytes)
        mat = alloc(0x14)
        write_bytes_at(mat + 0x00, bytes([r, g, b, 0xFF]))       # ambient
        write_bytes_at(mat + 0x04, bytes([0xFF, 0xFF, 0xFF, 0xFF]))  # diffuse
        write_bytes_at(mat + 0x08, bytes([0xFF, 0xFF, 0xFF, 0xFF]))  # specular
        write_f32(mat + 0x0C, 1.0)   # alpha
        write_f32(mat + 0x10, 0.0)   # shininess

        # PEDesc (0x0C bytes)
        pe = alloc(0x0C)
        write_u8(pe + 0x00, 0x07)    # flags
        write_u8(pe + 0x01, 0)       # ref0
        write_u8(pe + 0x02, 0)       # ref1
        write_u8(pe + 0x03, 0xFF)    # dst_alpha
        write_u8(pe + 0x04, 0)       # blend_mode
        write_u8(pe + 0x05, 1)       # src_factor
        write_u8(pe + 0x06, 5)       # dst_factor
        write_u8(pe + 0x07, 0)       # logic_op
        write_u8(pe + 0x08, 3)       # depth_func GX_LEQUAL
        write_u8(pe + 0x09, 7)       # alpha_comp0 GX_ALWAYS
        write_u8(pe + 0x0A, 0)       # alpha_op
        write_u8(pe + 0x0B, 7)       # alpha_comp1 GX_ALWAYS

        # MObj (0x18 bytes)
        mobj = alloc(0x18)
        write_u32(mobj + 0x00, 0)              # class_name
        write_u32(mobj + 0x04, 0x00000002)     # rendermode = VERTEX
        write_u32(mobj + 0x08, 0)              # tobj = NULL
        write_ptr(mobj + 0x0C, mat)            # material
        write_u32(mobj + 0x10, 0)              # render_desc
        write_ptr(mobj + 0x14, pe)             # PEDesc

        # DObj (0x10 bytes)
        dobj = alloc(0x10)
        write_u32(dobj + 0x00, 0)              # class_name
        write_u32(dobj + 0x04, 0)              # next = NULL
        write_ptr(dobj + 0x08, mobj)           # mobj
        write_ptr(dobj + 0x0C, pobj)           # pobj

        # JObj (0x40 bytes)
        jobj = alloc(0x40)
        write_u32(jobj + 0x00, 0)              # class_name
        write_u32(jobj + 0x04, 0x1004000E)     # flags: CLASSICAL_SCALE | OPA | ROOT_OPA
        write_u32(jobj + 0x08, 0)              # child = NULL
        write_u32(jobj + 0x0C, 0)              # next = NULL (set by caller)
        write_ptr(jobj + 0x10, dobj)           # dobj
        write_f32(jobj + 0x14, 0.0)            # rx
        write_f32(jobj + 0x18, 0.0)            # ry
        write_f32(jobj + 0x1C, 0.0)            # rz
        write_f32(jobj + 0x20, 1.0)            # sx
        write_f32(jobj + 0x24, 1.0)            # sy
        write_f32(jobj + 0x28, 1.0)            # sz
        write_f32(jobj + 0x2C, float(tx))      # tx
        write_f32(jobj + 0x30, float(ty))      # ty
        write_f32(jobj + 0x34, 0.0)            # tz
        write_u32(jobj + 0x38, 0)              # inverse_bind
        write_u32(jobj + 0x3C, 0)              # robj

        return jobj

    def build_textured_box(width, height, depth, color_rgba, tx, ty, tex_name, rotation_deg=0.0):
        """Build a textured box with JObj at (tx, ty).

        Uses a real Melee texture from a TextureBundle. The box geometry
        is the same 6-face quad as build_box(), but the top face uses
        UV-mapped texture coordinates while side/bottom faces use the
        texture tinted darker.

        The vertex format is: POS(INDEX8, F32) + CLR0(DIRECT, RGBA8) +
        TEX0(DIRECT, F32).  This matches how Melee's own platform meshes
        specify texture coordinates alongside vertex colors.

        Args:
            width, height, depth: box dimensions
            color_rgba: tint color (r, g, b, a)
            tx, ty: translation
            tex_name: key into texture_bundles dict

        Returns:
            data-block offset of the JObj
        """
        tex_info = _ensure_texture_written(tex_name)
        bundle = tex_info["bundle"]

        hw = width / 2.0
        hh = height / 2.0
        hd = depth / 2.0
        angle = math.radians(float(rotation_deg or 0.0))
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        def rotate_position(px, py, pz):
            return (
                px * cos_a - py * sin_a,
                px * sin_a + py * cos_a,
                pz,
            )

        r, g, b, a = color_rgba
        dr = max(0, int(r * 0.6))
        dg = max(0, int(g * 0.6))
        db = max(0, int(b * 0.6))

        # Position buffer: 8 vertices of a box
        positions = [
            (-hw, +hh, -hd),  # 0: top-left-front
            (+hw, +hh, -hd),  # 1: top-right-front
            (+hw, +hh, +hd),  # 2: top-right-back
            (-hw, +hh, +hd),  # 3: top-left-back
            (-hw, -hh, -hd),  # 4: bot-left-front
            (+hw, -hh, -hd),  # 5: bot-right-front
            (+hw, -hh, +hd),  # 6: bot-right-back
            (-hw, -hh, +hd),  # 7: bot-left-back
        ]
        positions = [rotate_position(px, py, pz) for (px, py, pz) in positions]

        pos_buf = alloc(len(positions) * 12)
        for i, (px, py, pz) in enumerate(positions):
            write_f32(pos_buf + i * 12, px)
            write_f32(pos_buf + i * 12 + 4, py)
            write_f32(pos_buf + i * 12 + 8, pz)

        # Display list: 6 faces as GX_QUADS
        # Each vertex: 1 byte pos index + 4 bytes RGBA (DIRECT) + 8 bytes UV (DIRECT F32)
        # Vertex size: 1 + 4 + 8 = 13 bytes per vertex

        # UV coordinates per face:
        # Top face: standard UV mapping (the textured face the player sees)
        # Other faces: stretched/simple UV
        faces = [
            # (pos_indices, color, [(u,v), (u,v), (u,v), (u,v)])
            # Top (+Y) — textured with full UV range
            ([0, 1, 2, 3], (r, g, b, a),
             [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
            # Bottom (-Y) — dark, basic UV
            ([7, 6, 5, 4], (dr, dg, db, a),
             [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
            # Front (-Z) — dark
            ([4, 5, 1, 0], (dr, dg, db, a),
             [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]),
            # Back (+Z) — dark
            ([3, 2, 6, 7], (dr, dg, db, a),
             [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
            # Right (+X) — dark
            ([5, 6, 2, 1], (dr, dg, db, a),
             [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]),
            # Left (-X) — dark
            ([0, 3, 7, 4], (dr, dg, db, a),
             [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
        ]

        dl_bytes = bytearray()
        for indices, (cr, cg, cb, ca), uvs in faces:
            dl_bytes.append(0x80)  # GX_QUADS
            dl_bytes += struct.pack(">H", 4)  # 4 vertices
            for vi, idx in enumerate(indices):
                dl_bytes.append(idx)                          # INDEX8 pos
                dl_bytes += bytes([cr, cg, cb, ca])           # DIRECT RGBA8
                u, v = uvs[vi]
                dl_bytes += struct.pack(">ff", u, v)          # DIRECT F32 UV
        dl_bytes.append(0x00)  # NOP terminator

        # Pad to 0x20 alignment
        while len(dl_bytes) % 0x20 != 0:
            dl_bytes.append(0x00)

        dl_offset = alloc(len(dl_bytes), align=0x20)
        write_bytes_at(dl_offset, dl_bytes)
        n_display = len(dl_bytes) // 0x20

        # VtxDescList: POS(INDEX8,F32), CLR0(DIRECT,RGBA8), TEX0(DIRECT,F32), NULL
        vdl = alloc(4 * 0x18)

        # POS descriptor
        write_u32(vdl + 0x00, 9)       # GX_VA_POS
        write_u32(vdl + 0x04, 2)       # INDEX8
        write_u32(vdl + 0x08, 1)       # POS_XYZ
        write_u32(vdl + 0x0C, 4)       # F32
        write_u8(vdl + 0x10, 0)        # frac
        write_u8(vdl + 0x11, 0)        # pad
        write_u16(vdl + 0x12, 12)      # stride
        write_ptr(vdl + 0x14, pos_buf)

        # CLR0 descriptor
        clr = vdl + 0x18
        write_u32(clr + 0x00, 11)      # GX_VA_CLR0
        write_u32(clr + 0x04, 1)       # DIRECT
        write_u32(clr + 0x08, 1)       # CLR_RGBA
        write_u32(clr + 0x0C, 2)       # RGBX8 (RGBA8)
        write_u8(clr + 0x10, 0)
        write_u8(clr + 0x11, 0)
        write_u16(clr + 0x12, 4)
        write_u32(clr + 0x14, 0)       # no buffer for DIRECT

        # TEX0 descriptor
        tex0 = vdl + 0x30
        write_u32(tex0 + 0x00, 13)     # GX_VA_TEX0
        write_u32(tex0 + 0x04, 1)      # DIRECT
        write_u32(tex0 + 0x08, 1)      # TEX_ST (2 components)
        write_u32(tex0 + 0x0C, 4)      # F32
        write_u8(tex0 + 0x10, 0)       # frac
        write_u8(tex0 + 0x11, 0)
        write_u16(tex0 + 0x12, 8)      # stride (2 * F32 = 8)
        write_u32(tex0 + 0x14, 0)      # no buffer for DIRECT

        # NULL terminator
        write_u32(vdl + 0x48, 0xFF)    # GX_VA_NULL

        # PObj (0x18 bytes)
        pobj = alloc(0x18)
        write_u32(pobj + 0x00, 0)              # class_name
        write_u32(pobj + 0x04, 0)              # next
        write_ptr(pobj + 0x08, vdl)            # vtx_desc_list
        write_u16(pobj + 0x0C, 0x0000)         # flags
        write_u16(pobj + 0x0E, n_display)      # display_list_blocks
        write_ptr(pobj + 0x10, dl_offset)      # display_list
        write_u32(pobj + 0x14, 0)              # no envelope

        # Material (0x14 bytes)
        mat = alloc(0x14)
        write_bytes_at(mat + 0x00, bytes(bundle.mat_ambient))   # ambient
        write_bytes_at(mat + 0x04, bytes(bundle.mat_diffuse))   # diffuse
        write_bytes_at(mat + 0x08, bytes(bundle.mat_specular))  # specular
        write_f32(mat + 0x0C, bundle.mat_alpha)                 # alpha
        write_f32(mat + 0x10, bundle.mat_shininess)             # shininess

        # PEDesc (0x0C bytes) — same as colored box (opaque)
        pe = alloc(0x0C)
        write_u8(pe + 0x00, 0x07)    # flags
        write_u8(pe + 0x01, 0)       # ref0
        write_u8(pe + 0x02, 0)       # ref1
        write_u8(pe + 0x03, 0xFF)    # dst_alpha
        write_u8(pe + 0x04, 0)       # blend_mode
        write_u8(pe + 0x05, 1)       # src_factor
        write_u8(pe + 0x06, 5)       # dst_factor
        write_u8(pe + 0x07, 0)       # logic_op
        write_u8(pe + 0x08, 3)       # depth_func GX_LEQUAL
        write_u8(pe + 0x09, 7)       # alpha_comp0 GX_ALWAYS
        write_u8(pe + 0x0A, 0)       # alpha_op
        write_u8(pe + 0x0B, 7)       # alpha_comp1 GX_ALWAYS

        # TObjDesc (0x5C bytes) — one per block so each gets own tobj
        tobj = alloc(0x5C)
        write_u32(tobj + 0x00, 0)              # class_name = NULL
        write_u32(tobj + 0x04, 0)              # next = NULL (single texture)
        write_u32(tobj + 0x08, bundle.tex_map_id)   # GXTexMapID (0 = TEX0)
        write_u32(tobj + 0x0C, bundle.src)           # GXTexGenSrc (4 = GX_TG_TEX0)
        # rotate
        write_f32(tobj + 0x10, bundle.rotate[0])
        write_f32(tobj + 0x14, bundle.rotate[1])
        write_f32(tobj + 0x18, bundle.rotate[2])
        # scale
        write_f32(tobj + 0x1C, bundle.scale[0])
        write_f32(tobj + 0x20, bundle.scale[1])
        write_f32(tobj + 0x24, bundle.scale[2])
        # translate
        write_f32(tobj + 0x28, bundle.translate[0])
        write_f32(tobj + 0x2C, bundle.translate[1])
        write_f32(tobj + 0x30, bundle.translate[2])
        # wrap modes
        write_u32(tobj + 0x34, bundle.wrap_s)
        write_u32(tobj + 0x38, bundle.wrap_t)
        # repeat_s, repeat_t (u8 each, then 2 bytes padding)
        write_u8(tobj + 0x3C, bundle.repeat_s)
        write_u8(tobj + 0x3D, bundle.repeat_t)
        # blend_flags (TEX_COLORMAP_MODULATE | TEX_LIGHTMAP_DIFFUSE | TEX_LIGHTMAP_SPECULAR)
        write_u32(tobj + 0x40, bundle.blend_flags)
        write_f32(tobj + 0x44, bundle.blending)
        write_u32(tobj + 0x48, bundle.mag_filter)
        # imagedesc pointer
        write_ptr(tobj + 0x4C, tex_info["imagedesc_off"])
        # tlutdesc pointer
        if tex_info["tlutdesc_off"]:
            write_ptr(tobj + 0x50, tex_info["tlutdesc_off"])
        else:
            write_u32(tobj + 0x50, 0)
        write_u32(tobj + 0x54, 0)    # lod = NULL
        write_u32(tobj + 0x58, 0)    # tev = NULL

        # MObj (0x18 bytes)
        # rendermode: RENDER_VERTEX | RENDER_TEX0 = 0x12
        mobj = alloc(0x18)
        write_u32(mobj + 0x00, 0)              # class_name
        write_u32(mobj + 0x04, 0x00000012)     # rendermode = VERTEX | TEX0
        write_ptr(mobj + 0x08, tobj)           # tobj
        write_ptr(mobj + 0x0C, mat)            # material
        write_u32(mobj + 0x10, 0)              # render_desc
        write_ptr(mobj + 0x14, pe)             # PEDesc

        # DObj (0x10 bytes)
        dobj = alloc(0x10)
        write_u32(dobj + 0x00, 0)              # class_name
        write_u32(dobj + 0x04, 0)              # next = NULL
        write_ptr(dobj + 0x08, mobj)           # mobj
        write_ptr(dobj + 0x0C, pobj)           # pobj

        # JObj (0x40 bytes)
        jobj = alloc(0x40)
        write_u32(jobj + 0x00, 0)              # class_name
        write_u32(jobj + 0x04, 0x1004000E)     # flags: CLASSICAL_SCALE | OPA | ROOT_OPA
        write_u32(jobj + 0x08, 0)              # child = NULL
        write_u32(jobj + 0x0C, 0)              # next = NULL (set by caller)
        write_ptr(jobj + 0x10, dobj)           # dobj
        write_f32(jobj + 0x14, 0.0)            # rx
        write_f32(jobj + 0x18, 0.0)            # ry
        write_f32(jobj + 0x1C, 0.0)            # rz
        write_f32(jobj + 0x20, 1.0)            # sx
        write_f32(jobj + 0x24, 1.0)            # sy
        write_f32(jobj + 0x28, 1.0)            # sz
        write_f32(jobj + 0x2C, float(tx))      # tx
        write_f32(jobj + 0x30, float(ty))      # ty
        write_f32(jobj + 0x34, 0.0)            # tz
        write_u32(jobj + 0x38, 0)              # inverse_bind
        write_u32(jobj + 0x3C, 0)              # robj

        return jobj

    def build_imported_platform(block, canonical):
        shared, source = _native_exact_platform_source(canonical)
        if shared is None or source is None:
            return None

        source_raw = exact_source_raws.get(shared["dat_filename"])
        if source_raw is None:
            return None

        dobj_off = _clone_exact_platform_chain(
            dat,
            new_relocs,
            source_raw,
            shared["dat_filename"],
            shared,
            source,
            alloc,
            alloc,
            exact_clone_cache,
        )

        transform = _exact_platform_visual_transform(block, source_raw, source)

        jobj = alloc(0x40)
        write_u32(jobj + 0x00, 0)
        write_u32(jobj + 0x04, 0x1004000E)
        write_u32(jobj + 0x08, 0)
        write_u32(jobj + 0x0C, 0)
        write_ptr(jobj + 0x10, dobj_off)
        write_f32(jobj + 0x14, 0.0)
        write_f32(jobj + 0x18, 0.0)
        write_f32(jobj + 0x1C, transform["rz"])
        write_f32(jobj + 0x20, transform["sx"])
        write_f32(jobj + 0x24, transform["sy"])
        write_f32(jobj + 0x28, 1.0)
        write_f32(jobj + 0x2C, transform["tx"])
        write_f32(jobj + 0x30, transform["ty"])
        write_f32(jobj + 0x34, transform["tz"])
        write_u32(jobj + 0x38, 0)
        write_u32(jobj + 0x3C, 0)
        return jobj

    # ---- Generate geometry for each block ----
    block_jobjs = []
    textured_count = 0
    exact_count = 0
    for block in blocks:
        bx = block.get("x", 0)
        by = block.get("y", 0)
        bw = block.get("width", 50)
        bh = block.get("height", 5)
        brot = float(block.get("rotation", 0) or 0.0)
        color = _parse_color(block.get("color", [100, 100, 100]))
        tex_name = block.get("texture", None)

        canonical = None if block_has_motion(block) else _generic_exact_platform_type(block)

        if canonical is not None:
            jobj_off = build_imported_platform(block, canonical)
            if jobj_off is None:
                raise ValueError(f"Unable to import exact platform mesh for {canonical}")
            exact_count += 1
        elif tex_name and tex_name in texture_bundles:
            jobj_off = build_textured_box(
                bw,
                bh,
                _BOX_DEPTH,
                color,
                bx,
                by,
                tex_name,
                rotation_deg=brot,
            )
            textured_count += 1
        else:
            jobj_off = build_box(bw, bh, _BOX_DEPTH, color, bx, by, rotation_deg=brot)
        block_jobjs.append(jobj_off)

    # ---- Link JObjs as siblings under a root ----
    # Link each JObj's "next" pointer to the following one
    for i in range(len(block_jobjs) - 1):
        write_ptr(block_jobjs[i] + 0x0C, block_jobjs[i + 1])

    # ---- Build root JObj ----
    root_jobj = alloc(0x40)
    write_u32(root_jobj + 0x00, 0)              # class_name
    write_u32(root_jobj + 0x04, 0x30000000)     # flags: ROOT_OPA | ROOT_XLU
    write_ptr(root_jobj + 0x08, block_jobjs[0]) # child = first block
    write_u32(root_jobj + 0x0C, 0)              # next = NULL
    write_u32(root_jobj + 0x10, 0)              # dobj = NULL
    write_f32(root_jobj + 0x14, 0.0)            # rx
    write_f32(root_jobj + 0x18, 0.0)            # ry
    write_f32(root_jobj + 0x1C, 0.0)            # rz
    write_f32(root_jobj + 0x20, 1.0)            # sx
    write_f32(root_jobj + 0x24, 1.0)            # sy
    write_f32(root_jobj + 0x28, 1.0)            # sz
    write_f32(root_jobj + 0x2C, 0.0)            # tx
    write_f32(root_jobj + 0x30, 0.0)            # ty
    write_f32(root_jobj + 0x34, 0.0)            # tz
    write_u32(root_jobj + 0x38, 0)              # inverse_bind
    write_u32(root_jobj + 0x3C, 0)              # robj

    # ---- Update descriptor 6's JObj pointer ----
    struct.pack_into(">I", dat, DATA_START + _DESC6_JOBJ_PTR_OFFSET, root_jobj)
    # The reloc at 0x1B0 already exists in new_relocs (it was outside our range)

    # ---- Update anim_joint model pointer ----
    struct.pack_into(">I", dat, DATA_START + _DESC6_ANIM_JOBJ_PTR, root_jobj)
    # The reloc at 0x1BED0 already exists in new_relocs

    # ---- Rewrite the relocation table ----
    sorted_new_relocs = sorted(new_relocs)
    new_reloc_count = len(sorted_new_relocs)

    # Build new relocation table bytes
    new_reloc_bytes = bytearray()
    for r in sorted_new_relocs:
        new_reloc_bytes += struct.pack(">I", r)

    # Build old relocation table bytes for size comparison
    old_reloc_bytes_size = reloc_count * 4

    if len(new_reloc_bytes) > old_reloc_bytes_size:
        raise ValueError(
            f"New relocation table ({new_reloc_count} entries, "
            f"{len(new_reloc_bytes)} bytes) exceeds old "
            f"({reloc_count} entries, {old_reloc_bytes_size} bytes)"
        )

    # Write new relocation table (same location, potentially fewer entries)
    dat[reloc_table_start : reloc_table_start + len(new_reloc_bytes)] = new_reloc_bytes

    # Zero-pad remaining space if new table is smaller
    remaining = old_reloc_bytes_size - len(new_reloc_bytes)
    if remaining > 0:
        pad_start = reloc_table_start + len(new_reloc_bytes)
        dat[pad_start : pad_start + remaining] = b"\x00" * remaining

    # Update reloc count in DAT header
    struct.pack_into(">I", dat, 0x08, new_reloc_count)

    # The root table and string table shift because reloc table changed size.
    # But since we write the new reloc table IN-PLACE (same start offset),
    # and it's only smaller, the root/string tables don't actually move.
    # However, the root table start depends on reloc_count, so if the count
    # changed, the parser would calculate a different root_table_start.
    # To avoid this, we need to keep the reloc table the SAME SIZE.
    # We do this by padding with dummy entries (pointing to offset 0, which
    # is already a valid location).

    # Actually, a better approach: keep the table exactly the same size.
    # Pad with 0x00000000 entries is fine since offset 0 already has data
    # and the game doesn't care about extra reloc entries.
    # BUT offset 0 might not be a pointer. Let's just restore the original
    # count and pad with the original table's tail entries.
    #
    # Simplest correct approach: keep count the same, fill extra slots with
    # a reloc pointing to a known safe pointer offset.
    # Actually, the safest approach: keep the count the same and pad extra
    # entries with duplicates of existing entries (harmless).

    # Revert: keep original reloc count, pad with harmless entries
    struct.pack_into(">I", dat, 0x08, reloc_count)

    # Pad extra slots by repeating the last valid entry
    if new_reloc_count < reloc_count:
        last_entry = sorted_new_relocs[-1] if sorted_new_relocs else 0
        pad_start = reloc_table_start + len(new_reloc_bytes)
        for i in range(reloc_count - new_reloc_count):
            struct.pack_into(">I", dat, pad_start + i * 4, last_entry)

    tex_info_str = ""
    if textured_count > 0:
        tex_info_str = f" ({textured_count} textured)"
    if exact_count > 0:
        tex_info_str += f" ({exact_count} exact)"
    print(f"  Custom geometry: {len(blocks)} blocks{tex_info_str}, "
          f"{write_cursor - _DESC6_DATA_START} bytes used "
          f"(of {_DESC6_DATA_END - _DESC6_DATA_START} available)")
    print(f"  Relocation table: {reloc_count} -> {reloc_count} entries "
          f"({new_reloc_count} active + {reloc_count - new_reloc_count} padding)")
    print(f"  Root JObj at 0x{root_jobj:08X}")

    return len(blocks)


def append_custom_geometry_descriptor(
    dat,
    stage_def,
    texture_bundles=None,
    base_stage_id=None,
    blocks_dir=None,
    disabled_native_visual_relocs=(),
):
    """Append static custom visual geometry to any legal-stage DAT.

    Unlike the older Battlefield-specific descriptor-6 overwrite path, this
    grows the DAT data block, links a generated static JObj sibling into an
    existing visible model tree, and writes generated platform geometry as
    static vertices. Rotation is baked into X/Y vertex coordinates; the
    generated JObjs keep rz = 0 and have no animation pointers.
    """
    blocks = stage_def.get("blocks", [])
    if not blocks:
        return bytearray(dat), 0
    if texture_bundles is None:
        texture_bundles = {}
    base_stage_id = normalize_stage_id(base_stage_id or stage_def.get("baseStage"))
    default_visual_z = _BASE_STAGE_OVERLAY_VISUAL_Z.get(base_stage_id, 0.0)
    editor_wrapped = runtime_editor_component_policy(stage_def) is not None

    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    root_count = _u32(dat, 0x0C)
    extern_count = _u32(dat, 0x10)

    reloc_table_start = DATA_START + data_block_size
    root_table_start = reloc_table_start + reloc_count * 4
    extern_table_start = root_table_start + root_count * 8
    string_table_start = extern_table_start + extern_count * 8

    mh_off = _find_map_head(dat, root_table_start, root_count, string_table_start)
    if mh_off is None:
        return bytearray(dat), 0

    mh_base = DATA_START + mh_off
    old_desc_ptr = _u32(dat, mh_base + 0x08)
    old_desc_count = _u32(dat, mh_base + 0x0C)
    if old_desc_ptr == 0 or old_desc_count == 0:
        return bytearray(dat), 0

    def _tree_has_dobj(root_off):
        stack = [root_off]
        visited = set()
        while stack:
            node_off = stack.pop()
            if node_off == 0 or node_off in visited or node_off >= data_block_size:
                continue
            visited.add(node_off)
            if _u32(dat, DATA_START + node_off + 0x10) != 0:
                return True
            child_off = _u32(dat, DATA_START + node_off + 0x08)
            next_off = _u32(dat, DATA_START + node_off + 0x0C)
            if child_off:
                stack.append(child_off)
            if next_off:
                stack.append(next_off)
        return False

    def _tail_sibling(root_off):
        tail_off = root_off
        visited = set()
        while tail_off and tail_off < data_block_size and tail_off not in visited:
            visited.add(tail_off)
            next_off = _u32(dat, DATA_START + tail_off + 0x0C)
            if not next_off or next_off >= data_block_size:
                break
            tail_off = next_off
        return tail_off

    def _drawn_sibling_tail(root_off):
        child_off = _u32(dat, DATA_START + root_off + 0x08)
        if child_off and child_off < data_block_size:
            return _tail_sibling(child_off)
        return _tail_sibling(root_off)

    foreground_attach_tail = None
    for desc_index in range(old_desc_count - 1, -1, -1):
        desc_off = old_desc_ptr + desc_index * 0x34
        joint_ptr = _u32(dat, DATA_START + desc_off + 0x00)
        if joint_ptr and _tree_has_dobj(joint_ptr):
            foreground_attach_tail = _drawn_sibling_tail(joint_ptr)
            break

    overlay_attach_tail = None
    for require_static in (True, False):
        for desc_index in range(old_desc_count - 1, -1, -1):
            desc_off = old_desc_ptr + desc_index * 0x34
            joint_ptr = _u32(dat, DATA_START + desc_off + 0x00)
            anim_joint_ptr = _u32(dat, DATA_START + desc_off + 0x04)
            mat_anim_ptr = _u32(dat, DATA_START + desc_off + 0x08)
            shape_anim_ptr = _u32(dat, DATA_START + desc_off + 0x0C)
            if (
                joint_ptr
                and (not require_static or (anim_joint_ptr == 0 and mat_anim_ptr == 0 and shape_anim_ptr == 0))
                and _tree_has_dobj(joint_ptr)
            ):
                candidate_tail = _drawn_sibling_tail(joint_ptr)
                overlay_attach_tail = candidate_tail
                break
        if overlay_attach_tail is not None:
            break
    if base_stage_id in _BASE_STAGE_OVERLAY_VISUAL_Z and foreground_attach_tail is not None:
        overlay_attach_tail = foreground_attach_tail
    preferred_desc_index = _BASE_STAGE_OVERLAY_ATTACH_DESC_INDEX.get(base_stage_id)
    if preferred_desc_index is not None and 0 <= preferred_desc_index < old_desc_count:
        desc_off = old_desc_ptr + preferred_desc_index * 0x34
        joint_ptr = _u32(dat, DATA_START + desc_off + 0x00)
        if (
            joint_ptr
            and (
                _tree_has_dobj(joint_ptr)
                or base_stage_id in _BASE_STAGE_DISABLE_NATIVE_DOBJ_VISUALS
            )
        ):
            overlay_attach_tail = _drawn_sibling_tail(joint_ptr)
    disabled_native_visual_relocs = {
        int(item) for item in disabled_native_visual_relocs
    }
    disabled_anim_descriptors = (
        _BASE_STAGE_DISABLE_NATIVE_ANIM_DESCRIPTORS.get(base_stage_id, ())
        if editor_wrapped
        else ()
    )
    for desc_index in disabled_anim_descriptors:
        if 0 <= desc_index < old_desc_count:
            desc_off = old_desc_ptr + desc_index * 0x34
            for field_off in (0x04, 0x08, 0x0C):
                struct.pack_into(">I", dat, DATA_START + desc_off + field_off, 0)
                disabled_native_visual_relocs.add(desc_off + field_off)

    append_as_descriptor = (
        editor_wrapped or base_stage_id in _BASE_STAGE_APPEND_OVERLAY_DESCRIPTOR
    )
    if overlay_attach_tail is None and not append_as_descriptor:
        raise ValueError("Could not find a visible JObj tree for custom overlay geometry")

    root_extern_string_tables = bytes(dat[root_table_start:])

    old_relocs = {
        _u32(dat, reloc_table_start + index * 4)
        for index in range(reloc_count)
    }
    old_relocs.difference_update(disabled_native_visual_relocs)
    new_relocs = set(old_relocs)

    append_data = bytearray()

    def alloc(size, align=4):
        while (data_block_size + len(append_data)) % align != 0:
            append_data.append(0)
        out = data_block_size + len(append_data)
        append_data.extend(b"\x00" * size)
        return out

    def local(at_offset):
        local_off = at_offset - data_block_size
        if local_off < 0 or local_off >= len(append_data):
            raise ValueError(f"append write outside appended data at 0x{at_offset:X}")
        return local_off

    def write_u32(at_offset, value):
        struct.pack_into(">I", append_data, local(at_offset), value & 0xFFFFFFFF)

    def write_u16(at_offset, value):
        struct.pack_into(">H", append_data, local(at_offset), value & 0xFFFF)

    def write_u8(at_offset, value):
        append_data[local(at_offset)] = value & 0xFF

    def write_f32(at_offset, value):
        struct.pack_into(">f", append_data, local(at_offset), float(value))

    def read_appended_u32(at_offset):
        return struct.unpack_from(">I", append_data, local(at_offset))[0]

    def read_appended_f32(at_offset):
        return struct.unpack_from(">f", append_data, local(at_offset))[0]

    def write_bytes_at(at_offset, raw):
        start = local(at_offset)
        append_data[start : start + len(raw)] = raw

    def write_ptr(at_offset, target_offset):
        write_u32(at_offset, target_offset)
        new_relocs.add(at_offset)

    tex_shared = {}
    exact_source_raws = {}
    exact_clone_cache = {}
    native_base_snapshot_cache = {}

    def snapshot_native_base_tree(definition):
        definition_id = str(definition.get("id") or "")
        cached = native_base_snapshot_cache.get(definition_id)
        if cached is not None:
            return cached
        visual = definition.get("visual", {})

        def snapshot_node(
            source_off,
            *,
            include_children=True,
            include_siblings=False,
            excluded_offsets=frozenset(),
        ):
            if not source_off or source_off + 0x40 > data_block_size:
                raise ValueError(
                    f"Native base JObj 0x{source_off:X} is outside the source DAT"
                )
            raw = bytes(dat[DATA_START + source_off : DATA_START + source_off + 0x40])
            child_off = struct.unpack_from(">I", raw, _JOBJ_CHILD)[0]
            next_off = struct.unpack_from(">I", raw, _JOBJ_NEXT)[0]
            if source_off in excluded_offsets:
                return (
                    snapshot_node(
                        next_off,
                        include_children=True,
                        include_siblings=True,
                        excluded_offsets=excluded_offsets,
                    )
                    if include_siblings and next_off
                    else None
                )
            return {
                "source_off": source_off,
                "raw": raw,
                "child": (
                    snapshot_node(
                        child_off,
                        include_children=True,
                        include_siblings=True,
                        excluded_offsets=excluded_offsets,
                    )
                    if include_children and child_off
                    else None
                ),
                "next": (
                    snapshot_node(
                        next_off,
                        include_children=True,
                        include_siblings=True,
                        excluded_offsets=excluded_offsets,
                    )
                    if include_siblings and next_off
                    else None
                ),
            }

        roots = [
            snapshot_node(
                int(spec.get("offset", 0)),
                include_children=bool(spec.get("children", False)),
                include_siblings=bool(spec.get("siblings", False)),
                excluded_offsets=frozenset(
                    int(offset) for offset in spec.get("exclude", ())
                ),
            )
            for spec in _neutral_base_source_root_specs(definition, strategy="clone")
        ]
        roots = [root for root in roots if root is not None]
        native_base_snapshot_cache[definition_id] = roots
        return roots

    def iter_native_base_snapshot_nodes(snapshot):
        yield snapshot
        if snapshot.get("child") is not None:
            yield from iter_native_base_snapshot_nodes(snapshot["child"])
        if snapshot.get("next") is not None:
            yield from iter_native_base_snapshot_nodes(snapshot["next"])

    def clone_native_base_snapshot(snapshot):
        source_off = int(snapshot["source_off"])
        clone_off = alloc(0x40)
        write_bytes_at(clone_off, snapshot["raw"])
        for reloc_off in old_relocs:
            if source_off <= reloc_off < source_off + 0x40:
                new_relocs.add(clone_off + (reloc_off - source_off))

        child = snapshot.get("child")
        if child is not None:
            write_ptr(clone_off + _JOBJ_CHILD, clone_native_base_snapshot(child))
        else:
            write_u32(clone_off + _JOBJ_CHILD, 0)
            new_relocs.discard(clone_off + _JOBJ_CHILD)

        sibling = snapshot.get("next")
        if sibling is not None:
            write_ptr(clone_off + _JOBJ_NEXT, clone_native_base_snapshot(sibling))
        else:
            write_u32(clone_off + _JOBJ_NEXT, 0)
            new_relocs.discard(clone_off + _JOBJ_NEXT)
        return clone_off

    def detach_native_jobj(root_off):
        """Move a source JObj while preserving its native animation slot.

        Animation trees match JObjs by hierarchy position. Splicing an owned
        leaf out of that tree shifts every later scenery track onto the wrong
        object, so leave an empty transform-only leaf at the original position.
        """

        target_file_off = DATA_START + root_off
        if (
            root_off == 0
            or root_off >= data_block_size
            or target_file_off + 0x40 > len(dat)
        ):
            raise ValueError(
                f"Runtime-editor source JObj 0x{root_off:X} is outside the source DAT"
            )
        if _u32(dat, target_file_off + _JOBJ_CHILD):
            raise ValueError("Runtime-editor animation placeholders require leaf roots")
        replacement = alloc(0x40)
        write_bytes_at(replacement, dat[target_file_off : target_file_off + 0x40])
        for field_off in (_JOBJ_CHILD, _JOBJ_DOBJ, 0x38, 0x3C):
            write_u32(replacement + field_off, 0)
        next_off = _u32(dat, target_file_off + _JOBJ_NEXT)
        if next_off:
            new_relocs.add(replacement + _JOBJ_NEXT)

        def read_tree_ptr(field):
            if field >= data_block_size:
                return read_appended_u32(field)
            return _u32(dat, DATA_START + field)

        def write_tree_ptr(field, value):
            if field >= data_block_size:
                write_u32(field, value)
            else:
                struct.pack_into(">I", dat, DATA_START + field, value)
        reference_field = None
        visited = set()
        stack = []
        for desc_index in range(old_desc_count):
            joint_ptr = _u32(
                dat,
                DATA_START + old_desc_ptr + desc_index * 0x34,
            )
            if joint_ptr == root_off:
                raise ValueError(
                    f"Runtime-editor source JObj 0x{root_off:X} is a descriptor root"
                )
            if joint_ptr:
                stack.append(joint_ptr)

        while stack:
            node_off = stack.pop()
            if (
                node_off == 0
                or node_off in visited
                or node_off >= data_block_size + len(append_data)
            ):
                continue
            visited.add(node_off)
            child_off = read_tree_ptr(node_off + _JOBJ_CHILD)
            next_off = read_tree_ptr(node_off + _JOBJ_NEXT)
            if child_off == root_off:
                reference_field = node_off + _JOBJ_CHILD
                break
            if next_off == root_off:
                reference_field = node_off + _JOBJ_NEXT
                break
            if child_off:
                stack.append(child_off)
            if next_off:
                stack.append(next_off)

        if reference_field is None:
            raise ValueError(
                f"Runtime-editor source JObj 0x{root_off:X} is not attached "
                "to a model descriptor"
            )
        write_tree_ptr(reference_field, replacement)
        if replacement:
            new_relocs.add(reference_field)
        else:
            new_relocs.discard(reference_field)
        struct.pack_into(
            ">I",
            dat,
            target_file_off + _JOBJ_NEXT,
            0,
        )
        new_relocs.discard(root_off + _JOBJ_NEXT)
        return root_off

    def reparent_native_base_roots(definition):
        specs = _neutral_base_source_root_specs(
            definition,
            strategy="runtime_reparent",
        )
        roots = []
        for spec in specs:
            if spec.get("siblings"):
                raise ValueError(
                    "Runtime-editor source reparenting requires explicit roots"
                )
            root_off = int(spec.get("offset", 0))
            if root_off in roots:
                continue
            roots.append(detach_native_jobj(root_off))
        for current, following in zip(roots, roots[1:]):
            struct.pack_into(
                ">I",
                dat,
                DATA_START + current + _JOBJ_NEXT,
                following,
            )
            new_relocs.add(current + _JOBJ_NEXT)
        return roots

    def appended_jobj_chain_tail(root_off):
        tail = root_off
        visited = set()
        while tail and tail not in visited:
            visited.add(tail)
            next_off = read_appended_u32(tail + _JOBJ_NEXT)
            if not next_off:
                return tail
            tail = next_off
        return tail

    def write_native_base_prefab_jobj(block, definition):
        if block_has_motion(block):
            raise ValueError("Neutral base prefab motion is not supported yet")
        reparented_roots = (
            reparent_native_base_roots(definition)
            if editor_wrapped
            else []
        )
        roots = (
            []
            if reparented_roots
            else snapshot_native_base_tree(definition)
        )

        # The cloned wrappers reuse the pristine native DObj chains. Detach
        # those chains from their original JObjs so a transformed base is not
        # drawn once at vanilla coordinates and again at authored coordinates.
        source_nodes = {}
        for root in roots:
            for node in iter_native_base_snapshot_nodes(root):
                source_nodes[int(node["source_off"])] = node
        for source_off, node in source_nodes.items():
            source_dobj = struct.unpack_from(">I", node["raw"], _JOBJ_DOBJ)[0]
            if source_dobj:
                struct.pack_into(">I", dat, DATA_START + source_off + _JOBJ_DOBJ, 0)
                new_relocs.discard(source_off + _JOBJ_DOBJ)

        cloned_roots = (
            reparented_roots
            if reparented_roots
            else [clone_native_base_snapshot(root) for root in roots]
        )
        if not reparented_roots:
            for current, following in zip(cloned_roots, cloned_roots[1:]):
                write_ptr(
                    appended_jobj_chain_tail(current) + _JOBJ_NEXT,
                    following,
                )

        source = definition.get("visual", {}).get("sourceTransform", {})
        source_x = float(source.get("x", 0.0) or 0.0)
        source_y = float(source.get("y", 0.0) or 0.0)
        source_width = max(abs(float(source.get("width", 1.0) or 1.0)), 0.001)
        source_height = max(abs(float(source.get("height", 1.0) or 1.0)), 0.001)
        target_x = float(block.get("x", source_x) or 0.0)
        target_y = float(block.get("y", source_y) or 0.0)
        sx = max(abs(float(block.get("width", source_width) or source_width)), 0.001) / source_width
        sy = max(abs(float(block.get("height", source_height) or source_height)), 0.001) / source_height
        rotation = math.radians(
            float(block.get("rotation", 0.0) or 0.0)
            - float(source.get("rotation", 0.0) or 0.0)
        )
        cos_a = math.cos(rotation)
        sin_a = math.sin(rotation)
        scaled_source_x = source_x * sx
        scaled_source_y = source_y * sy

        # Animated attached scenery must keep its native descriptor tree so
        # the matching animation hierarchy and descriptor render order remain
        # intact. Apply the base affine transform at each owned native root
        # instead of cloning the raw, unanimated pose under the overlay.
        native_root_offsets = set()
        for spec in _neutral_base_source_root_specs(
            definition, strategy="native_root"
        ):
            root_off = int(spec.get("offset", 0))
            if root_off in native_root_offsets:
                continue
            native_root_offsets.add(root_off)
            file_off = DATA_START + root_off
            if not root_off or file_off + 0x40 > len(dat):
                raise ValueError(
                    f"Native base scenery JObj 0x{root_off:X} is outside the source DAT"
                )
            root_rx = _f32(dat, file_off + 0x14)
            root_ry = _f32(dat, file_off + 0x18)
            if not math.isclose(root_rx, 0.0, abs_tol=1e-5) or not math.isclose(
                root_ry, 0.0, abs_tol=1e-5
            ):
                raise ValueError(
                    f"Native base scenery JObj 0x{root_off:X} has unsupported X/Y rotation"
                )
            root_tx = _f32(dat, file_off + _JOBJ_TX)
            root_ty = _f32(dat, file_off + _JOBJ_TY)
            relative_x = root_tx - source_x
            relative_y = root_ty - source_y
            transformed_x = target_x + (
                relative_x * sx * cos_a - relative_y * sy * sin_a
            )
            transformed_y = target_y + (
                relative_x * sx * sin_a + relative_y * sy * cos_a
            )
            struct.pack_into(
                ">f", dat, file_off + 0x1C, _f32(dat, file_off + 0x1C) + rotation
            )
            struct.pack_into(
                ">f", dat, file_off + 0x20, _f32(dat, file_off + 0x20) * sx
            )
            struct.pack_into(
                ">f", dat, file_off + 0x24, _f32(dat, file_off + 0x24) * sy
            )
            struct.pack_into(">f", dat, file_off + _JOBJ_TX, transformed_x)
            struct.pack_into(">f", dat, file_off + _JOBJ_TY, transformed_y)
            struct.pack_into(
                ">f",
                dat,
                file_off + _JOBJ_TZ,
                _f32(dat, file_off + _JOBJ_TZ) + block_visual_z(block),
            )

        wrapper = alloc(0x40)
        write_u32(wrapper + 0x04, 0x30000000)
        if cloned_roots:
            write_ptr(wrapper + _JOBJ_CHILD, cloned_roots[0])
        write_f32(wrapper + 0x14, 0.0)
        write_f32(wrapper + 0x18, 0.0)
        write_f32(wrapper + 0x1C, rotation)
        write_f32(wrapper + 0x20, sx)
        write_f32(wrapper + 0x24, sy)
        write_f32(wrapper + 0x28, 1.0)
        write_f32(
            wrapper + _JOBJ_TX,
            target_x - (scaled_source_x * cos_a - scaled_source_y * sin_a),
        )
        write_f32(
            wrapper + _JOBJ_TY,
            target_y - (scaled_source_x * sin_a + scaled_source_y * cos_a),
        )
        write_f32(wrapper + _JOBJ_TZ, block_visual_z(block))
        return wrapper

    def source_vdl_entries(source_raw, source_vdl_off, vdl_size):
        entries = []
        for entry_off in range(0, vdl_size, 0x18):
            file_off = DATA_START + source_vdl_off + entry_off
            attr = _u32(source_raw, file_off + 0x00)
            entry = {
                "entry_off": entry_off,
                "attr": attr,
                "type": _u32(source_raw, file_off + 0x04),
                "components": _u32(source_raw, file_off + 0x08),
                "format": _u32(source_raw, file_off + 0x0C),
                "frac": source_raw[file_off + 0x10],
                "stride": _source_u16(source_raw, source_vdl_off + entry_off + 0x12),
                "buffer": _source_u32(source_raw, source_vdl_off + entry_off + 0x14),
            }
            entries.append(entry)
            if attr == 0xFF:
                break
        return entries

    def clone_side_filtered_position_buffer(source_raw, source_tag, shared, source, source_vdl_off, entries):
        side_filter = source.get("side_filter")
        if side_filter not in {"left", "right"}:
            raise ValueError(f"Unsupported side filter {side_filter!r}")

        pos_entries = [entry for entry in entries if entry["attr"] == 9 and entry["buffer"]]
        if len(pos_entries) != 1:
            raise ValueError(
                f"Exact platform side filter needs one POS buffer at VDL 0x{source_vdl_off:X}"
            )
        pos_entry = pos_entries[0]
        if pos_entry["components"] != 1 or pos_entry["format"] != 3:
            raise ValueError(
                f"Exact platform side filter only supports S16 XYZ positions at VDL "
                f"0x{source_vdl_off:X}"
            )

        source_buffer_off = pos_entry["buffer"]
        buffer_meta = shared.get("buffers", {}).get(source_buffer_off, {})
        buffer_size = buffer_meta.get("size")
        if buffer_size is None:
            later_buffers = sorted(
                entry["buffer"]
                for entry in entries
                if entry["buffer"] and entry["buffer"] > source_buffer_off
            )
            if later_buffers:
                buffer_size = later_buffers[0] - source_buffer_off
        if buffer_size is None:
            raise ValueError(
                f"Exact platform side filter cannot infer POS buffer size at "
                f"0x{source_buffer_off:X}"
            )

        clone_key = (
            source_tag,
            source_vdl_off,
            source_buffer_off,
            side_filter,
        )
        filtered_map = exact_clone_cache.setdefault("side_filtered_position_buffers", {})
        if clone_key in filtered_map:
            return filtered_map[clone_key]

        stride = int(pos_entry["stride"])
        if stride < 6:
            raise ValueError(
                f"Exact platform side filter expected POS stride >= 6, got {stride}"
            )
        frac = int(pos_entry["frac"])
        scale = 1 << frac
        cutoff = int(round(float(source.get("side_filter_x_cutoff", 35.0)) * scale))
        raw = bytearray(_copy_source_bytes(source_raw, source_buffer_off, int(buffer_size)))

        keep_offsets = []
        for cursor in range(0, len(raw) - stride + 1, stride):
            x, _, _ = struct.unpack_from(">hhh", raw, cursor)
            keep = x <= -cutoff if side_filter == "left" else x >= cutoff
            if keep:
                keep_offsets.append(cursor)
        if not keep_offsets:
            raise ValueError(
                f"Exact platform side filter {side_filter!r} found no vertices at "
                f"VDL 0x{source_vdl_off:X}"
            )

        keep_set = set(keep_offsets)
        anchor = struct.unpack_from(">hhh", raw, keep_offsets[0])
        for cursor in range(0, len(raw) - stride + 1, stride):
            if cursor not in keep_set:
                struct.pack_into(">hhh", raw, cursor, *anchor)

        clone_off = alloc(len(raw), align=buffer_meta.get("align", 0x20))
        write_bytes_at(clone_off, raw)
        filtered_map[clone_key] = clone_off
        return clone_off

    def clone_exact_platform_vdl(
        source_raw,
        source_tag,
        shared,
        source,
        source_vdl_off,
        *,
        original_non_position_buffers=False,
    ):
        vdl_size = shared["vtxdesc_defs"].get(source_vdl_off)
        if vdl_size is None:
            raise ValueError(
                f"Unsupported exact platform VDL 0x{source_vdl_off:X} for exact clone"
            )

        vdl_key = (
            source_tag,
            source_vdl_off,
            bool(original_non_position_buffers),
        )
        vdl_map = exact_clone_cache.setdefault("vdls", {})
        if vdl_key in vdl_map:
            return vdl_map[vdl_key]

        entries = source_vdl_entries(source_raw, source_vdl_off, vdl_size)
        vdl_off = alloc(vdl_size)
        write_bytes_at(vdl_off, _copy_source_bytes(source_raw, source_vdl_off, vdl_size))
        buffer_map = exact_clone_cache.setdefault("buffers", {})
        for entry in entries:
            entry_off = entry["entry_off"]
            ptr_value = entry["buffer"]
            if ptr_value == 0:
                write_u32(vdl_off + entry_off + 0x14, 0)
            elif original_non_position_buffers:
                write_ptr(vdl_off + entry_off + 0x14, ptr_value)
            else:
                buffer_key = (source_tag, ptr_value)
                if buffer_key not in buffer_map:
                    raise ValueError(
                        f"Unsupported exact platform VDL pointer 0x{ptr_value:X} "
                        f"at 0x{source_vdl_off + entry_off:X}"
                    )
                write_ptr(vdl_off + entry_off + 0x14, buffer_map[buffer_key])
            if entry["attr"] == 0xFF:
                break
        vdl_map[vdl_key] = vdl_off
        return vdl_off

    def source_vertex_stride(entries):
        stride = 0
        position_offset = None
        for entry in entries:
            attr = entry["attr"]
            if attr == 0xFF:
                break
            item_type = entry["type"]
            if attr == 9:
                position_offset = stride
            if item_type == 1:
                if attr == 11 and entry["format"] == 3:
                    stride += 2
                else:
                    raise ValueError(
                        f"Unsupported direct exact-platform display attribute "
                        f"{attr} format {entry['format']}"
                    )
            elif item_type == 2:
                stride += 1
            elif item_type == 3:
                stride += 2
            else:
                raise ValueError(
                    f"Unsupported exact-platform display attribute type {item_type}"
                )
        if position_offset is None:
            raise ValueError("Exact platform display list has no position attribute")
        return stride, position_offset

    def side_filtered_display_list(source_raw, source_dl_off, dl_size, shared, source, source_vdl_off):
        side_filter = source.get("side_filter")
        if side_filter not in {"left", "right"}:
            return _copy_source_bytes(source_raw, source_dl_off, dl_size)

        vdl_size = shared["vtxdesc_defs"].get(source_vdl_off)
        if vdl_size is None:
            raise ValueError(
                f"Unsupported exact platform VDL 0x{source_vdl_off:X} for side filtering"
            )
        entries = source_vdl_entries(source_raw, source_vdl_off, vdl_size)
        vertex_stride, position_offset = source_vertex_stride(entries)
        pos_entries = [entry for entry in entries if entry["attr"] == 9 and entry["buffer"]]
        if len(pos_entries) != 1:
            raise ValueError(
                f"Exact platform side filter needs one POS buffer at VDL 0x{source_vdl_off:X}"
            )
        pos_entry = pos_entries[0]
        if pos_entry["type"] != 3 or pos_entry["stride"] < 6:
            raise ValueError(
                f"Exact platform side filter only supports indexed S16 XYZ positions at "
                f"VDL 0x{source_vdl_off:X}"
            )
        pos_buffer = pos_entry["buffer"]
        pos_stride = int(pos_entry["stride"])
        pos_scale = 1 << int(pos_entry["frac"])
        cutoff = float(source.get("side_filter_x_cutoff", 35.0))

        def chunk_matches_side(chunk):
            pos_index = struct.unpack_from(">H", chunk, position_offset)[0]
            x_s16 = _s16(source_raw, DATA_START + pos_buffer + pos_index * pos_stride)
            x = x_s16 / pos_scale
            return x <= -cutoff if side_filter == "left" else x >= cutoff

        primitive_groups = {
            0x80: 4,  # quads
            0x90: 3,  # triangles
        }
        strip_commands = {0x98, 0xA0}
        out = bytearray()
        cursor = 0
        source_start = DATA_START + source_dl_off
        source_end = source_start + dl_size
        while source_start + cursor < source_end:
            cmd = source_raw[source_start + cursor]
            if cmd == 0:
                break
            if cmd not in primitive_groups and cmd not in strip_commands:
                raise ValueError(
                    f"Unsupported exact-platform display command 0x{cmd:X} "
                    f"at 0x{source_dl_off + cursor:X}"
                )
            count = _source_u16(source_raw, source_dl_off + cursor + 1)
            data_start = cursor + 3
            data_end = data_start + count * vertex_stride
            if source_start + data_end > source_end:
                raise ValueError(
                    f"Exact-platform display command overruns source display list "
                    f"at 0x{source_dl_off + cursor:X}"
                )
            chunks = [
                source_raw[
                    source_start + data_start + index * vertex_stride:
                    source_start + data_start + (index + 1) * vertex_stride
                ]
                for index in range(count)
            ]
            kept_chunks = []
            group_size = primitive_groups.get(cmd)
            if group_size is None:
                if all(chunk_matches_side(chunk) for chunk in chunks):
                    kept_chunks = chunks
            else:
                if count % group_size != 0:
                    raise ValueError(
                        f"Exact-platform grouped command 0x{cmd:X} has invalid count {count}"
                    )
                for index in range(0, count, group_size):
                    group = chunks[index:index + group_size]
                    if all(chunk_matches_side(chunk) for chunk in group):
                        kept_chunks.extend(group)
            if kept_chunks:
                out.append(cmd)
                out.extend(struct.pack(">H", len(kept_chunks)))
                for chunk in kept_chunks:
                    out.extend(chunk)
            cursor = data_end

        out.append(0)
        while len(out) % 0x20 != 0:
            out.append(0)
        return bytes(out)

    def overlay_exact_platform_type(block):
        # Without a wrapper the game moves the art's own joint, and resets the
        # turn and size that place a native mesh.
        if block_has_motion(block) and not editor_wrapped:
            return None
        return _generic_exact_platform_type(block)

    def overlay_texture_name(block):
        tex_name = block.get("texture")
        if (
            not tex_name
            and base_stage_id == "yoshis_story"
            and block.get("type") in {"ys_plat_side", "ys_plat_top"}
        ):
            return _YOSHI_STORY_PLATFORM_TEXTURE
        return tex_name

    if blocks_dir:
        exact_filenames = set()
        for block in blocks:
            canonical = overlay_exact_platform_type(block)
            if canonical is not None:
                shared, _source = _native_exact_platform_source(canonical)
                if shared is not None:
                    exact_filenames.add(shared["dat_filename"])
        for dat_filename in exact_filenames:
            source_path = os.path.join(blocks_dir, dat_filename)
            if not os.path.isfile(source_path):
                raise ValueError(f"Missing source DAT for exact mesh import: {source_path}")
            with open(source_path, "rb") as handle:
                exact_source_raws[dat_filename] = handle.read()

    def ensure_texture_written(tex_name):
        if tex_name in tex_shared:
            return tex_shared[tex_name]
        bundle = texture_bundles[tex_name]

        img_data_off = alloc(len(bundle.image_data), align=0x20)
        write_bytes_at(img_data_off, bundle.image_data)

        idesc_off = alloc(0x18)
        write_ptr(idesc_off + 0x00, img_data_off)
        write_u16(idesc_off + 0x04, bundle.image_width)
        write_u16(idesc_off + 0x06, bundle.image_height)
        write_u32(idesc_off + 0x08, bundle.image_format)
        write_u32(idesc_off + 0x0C, bundle.mipmap)
        write_f32(idesc_off + 0x10, bundle.min_lod)
        write_f32(idesc_off + 0x14, bundle.max_lod)

        tlut_off = 0
        if bundle.tlut_data and bundle.image_format in (8, 9, 10):
            tlut_data_off = alloc(len(bundle.tlut_data), align=0x20)
            write_bytes_at(tlut_data_off, bundle.tlut_data)
            tlut_off = alloc(0x10)
            write_ptr(tlut_off + 0x00, tlut_data_off)
            write_u32(tlut_off + 0x04, bundle.tlut_format)
            write_u32(tlut_off + 0x08, bundle.tlut_name)
            write_u16(tlut_off + 0x0C, bundle.tlut_n_entries)

        tex_shared[tex_name] = {
            "imagedesc_off": idesc_off,
            "tlutdesc_off": tlut_off,
            "bundle": bundle,
        }
        return tex_shared[tex_name]

    def is_imported_platform_visual(block):
        btype = str(block.get("type", ""))
        return btype != "rot_platform" and (
            btype.endswith("_platform")
            or btype in PLATFORM_TYPES
            or bool(block.get("dropThrough", False))
        )

    def is_surface_line_visual(block):
        btype = str(block.get("type", ""))
        return (
            btype in SURFACE_ONLY_TYPES
            or btype == "angled_platform"
            or abs(float(block.get("rotation", 0) or 0.0)) > 0.01
        )

    def is_exact_generated_component(block):
        visual = (block.get("component") or {}).get("visual") or {}
        return visual.get("kind") in {"generated_box", "generated_geometry"}

    def visual_height_for_block(block):
        if is_exact_generated_component(block):
            return float(block["height"])
        explicit_height = block.get("visualHeight")
        if explicit_height is not None:
            height = max(float(explicit_height), 0.01)
            return min(height, _BASE_STAGE_OVERLAY_BOX_HEIGHT.get(base_stage_id, height))

        height = float(block.get("height", 5))
        if is_surface_line_visual(block):
            height = max(height, _MIN_PLATFORM_VISUAL_HEIGHT)
            return min(height, _BASE_STAGE_OVERLAY_BOX_HEIGHT.get(base_stage_id, height))
        if is_imported_platform_visual(block):
            height = max(height, _MIN_PLATFORM_VISUAL_HEIGHT)
            return min(height, _BASE_STAGE_OVERLAY_BOX_HEIGHT.get(base_stage_id, height))
        return min(height, _BASE_STAGE_OVERLAY_BOX_HEIGHT.get(base_stage_id, height))

    def visual_y_offset_for_block(block, visual_height):
        if is_exact_generated_component(block):
            return 0.0
        height = float(block.get("height", 5))
        if block.get("visualHeight") is not None:
            anchor = str(block.get("visualAnchor", "top")).lower()
            if anchor == "bottom":
                return -(height - visual_height) / 2.0
            if anchor == "center":
                return 0.0
            return (height - visual_height) / 2.0

        if editor_wrapped:
            # The wrapper stands at the piece's middle, and its floor is the top edge.
            return (height - visual_height) / 2.0
        if is_surface_line_visual(block):
            return -visual_height / 2.0
        if is_imported_platform_visual(block):
            return (height - visual_height) / 2.0
        return 0.0

    def box_depth_for_block(block):
        explicit_depth = block.get("visualDepth")
        if explicit_depth is not None:
            try:
                return max(float(explicit_depth), 0.0)
            except (TypeError, ValueError):
                pass
        return _BASE_STAGE_OVERLAY_BOX_DEPTH.get(base_stage_id, _BOX_DEPTH)

    def rotated_positions(
        width,
        height,
        depth,
        rotation_deg,
        local_y_offset=0.0,
    ):
        hw = width / 2.0
        hh = height / 2.0
        hd = depth / 2.0
        angle = math.radians(float(rotation_deg or 0.0))
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        def rotate_position(px, py, pz):
            py += local_y_offset
            return (
                px * cos_a - py * sin_a,
                px * sin_a + py * cos_a,
                pz,
            )

        return [
            rotate_position(-hw, +hh, -hd),
            rotate_position(+hw, +hh, -hd),
            rotate_position(+hw, +hh, +hd),
            rotate_position(-hw, +hh, +hd),
            rotate_position(-hw, -hh, -hd),
            rotate_position(+hw, -hh, -hd),
            rotate_position(+hw, -hh, +hd),
            rotate_position(-hw, -hh, +hd),
        ]

    def write_position_buffer(positions):
        pos_buf = alloc(len(positions) * 12)
        for i, (px, py, pz) in enumerate(positions):
            write_f32(pos_buf + i * 12, px)
            write_f32(pos_buf + i * 12 + 4, py)
            write_f32(pos_buf + i * 12 + 8, pz)
        return pos_buf

    def write_material(color_rgba, bundle=None):
        r, g, b, _a = color_rgba
        mat = alloc(0x14)
        if bundle is None:
            write_bytes_at(mat + 0x00, bytes([r, g, b, 0xFF]))
            write_bytes_at(mat + 0x04, bytes([0xFF, 0xFF, 0xFF, 0xFF]))
            write_bytes_at(mat + 0x08, bytes([0xFF, 0xFF, 0xFF, 0xFF]))
            write_f32(mat + 0x0C, 1.0)
            write_f32(mat + 0x10, 0.0)
        else:
            write_bytes_at(mat + 0x00, bytes(bundle.mat_ambient))
            write_bytes_at(mat + 0x04, bytes(bundle.mat_diffuse))
            write_bytes_at(mat + 0x08, bytes(bundle.mat_specular))
            write_f32(mat + 0x0C, bundle.mat_alpha)
            write_f32(mat + 0x10, bundle.mat_shininess)
        return mat

    def write_pe_desc():
        pe = alloc(0x0C)
        # Color, alpha and destination alpha, depth test and depth write.
        write_u8(pe + 0x00, 0x37)
        write_u8(pe + 0x01, 0)
        write_u8(pe + 0x02, 0)
        write_u8(pe + 0x03, 0xFF)
        write_u8(pe + 0x04, 0)
        write_u8(pe + 0x05, 1)
        write_u8(pe + 0x06, 5)
        write_u8(pe + 0x07, 0)
        # Custom overlay platforms are authored gameplay surfaces; keep base
        # stage decoration from depth-occluding them, as Dream Land bushes do.
        # They still write their depth, or scenery drawn later would cover them.
        write_u8(pe + 0x08, 7)
        write_u8(pe + 0x09, 7)
        write_u8(pe + 0x0A, 0)
        write_u8(pe + 0x0B, 7)
        return pe

    def clone_exact_platform_chain(source_raw, source_tag, shared, source):
        buffer_map = exact_clone_cache.setdefault("buffers", {})
        vdl_map = exact_clone_cache.setdefault("vdls", {})
        image_data_map = exact_clone_cache.setdefault("image_data", {})
        image_desc_map = exact_clone_cache.setdefault("image_desc", {})
        tlut_data_map = exact_clone_cache.setdefault("tlut_data", {})
        tlut_desc_map = exact_clone_cache.setdefault("tlut_desc", {})
        new_dobjs = []

        for source_buffer_off, meta in shared.get("buffers", {}).items():
            buffer_key = (source_tag, source_buffer_off)
            if buffer_key in buffer_map:
                continue
            cloned_off = alloc(meta["size"], align=meta.get("align", 4))
            write_bytes_at(
                cloned_off,
                _copy_source_bytes(source_raw, source_buffer_off, meta["size"]),
            )
            buffer_map[buffer_key] = cloned_off

        included_dobj_indices = source.get("dobj_indices")
        if included_dobj_indices is not None:
            included_dobj_indices = {int(index) for index in included_dobj_indices}
        source_dobj_off = _source_u32(source_raw, source["jobj_off"] + 0x10)
        seen_dobjs = set()
        source_dobj_index = 0
        while source_dobj_off and source_dobj_off not in seen_dobjs:
            seen_dobjs.add(source_dobj_off)
            clone_this_dobj = (
                included_dobj_indices is None
                or source_dobj_index in included_dobj_indices
            )

            source_pobj_off = _source_u32(source_raw, source_dobj_off + 0x0C)
            source_mobj_off = _source_u32(source_raw, source_dobj_off + 0x08)
            if not clone_this_dobj:
                source_dobj_off = _source_u32(source_raw, source_dobj_off + 0x04)
                source_dobj_index += 1
                continue

            source_vdl_off = _source_u32(source_raw, source_pobj_off + 0x08)
            ndisp = _source_u16(source_raw, source_pobj_off + 0x0E)
            source_dl_off = _source_u32(source_raw, source_pobj_off + 0x10)
            dl_size = ndisp * 0x20
            display_raw = side_filtered_display_list(
                source_raw,
                source_dl_off,
                dl_size,
                shared,
                source,
                source_vdl_off,
            )
            display_off = alloc(len(display_raw), align=0x20)
            write_bytes_at(display_off, display_raw)

            vdl_key = (
                source_tag,
                source_vdl_off,
                False,
            )
            if vdl_key not in vdl_map:
                clone_exact_platform_vdl(
                    source_raw,
                    source_tag,
                    shared,
                    source,
                    source_vdl_off,
                )

            source_tobj_off = _source_u32(source_raw, source_mobj_off + 0x08)
            source_material_off = _source_u32(source_raw, source_mobj_off + 0x0C)
            image_desc_key = None
            tlut_desc_off = 0
            if source_tobj_off:
                source_image_desc_off = _source_u32(source_raw, source_tobj_off + 0x4C)
                image_desc_key = (source_tag, source_image_desc_off)
                if image_desc_key not in image_desc_map:
                    source_image_data_off = _source_u32(source_raw, source_image_desc_off + 0x00)
                    image_data_key = (source_tag, source_image_data_off)
                    if image_data_key not in image_data_map:
                        img_size = _exact_image_data_size(source_raw, source_image_desc_off)
                        image_data_off = alloc(img_size, align=0x20)
                        write_bytes_at(
                            image_data_off,
                            _copy_source_bytes(source_raw, source_image_data_off, img_size),
                        )
                        image_data_map[image_data_key] = image_data_off
                    image_desc_off = alloc(0x18)
                    write_bytes_at(
                        image_desc_off,
                        _copy_source_bytes(source_raw, source_image_desc_off, 0x18),
                    )
                    write_ptr(image_desc_off + 0x00, image_data_map[image_data_key])
                    image_desc_map[image_desc_key] = image_desc_off

                source_tlut_desc_off = _source_u32(source_raw, source_tobj_off + 0x50)
                if source_tlut_desc_off:
                    tlut_desc_key = (source_tag, source_tlut_desc_off)
                    if tlut_desc_key not in tlut_desc_map:
                        source_tlut_data_off = _source_u32(source_raw, source_tlut_desc_off + 0x00)
                        tlut_data_key = (source_tag, source_tlut_data_off)
                        if tlut_data_key not in tlut_data_map:
                            tlut_size = _source_u16(source_raw, source_tlut_desc_off + 0x0C) * 2
                            tlut_data_off = alloc(tlut_size, align=0x20)
                            write_bytes_at(
                                tlut_data_off,
                                _copy_source_bytes(source_raw, source_tlut_data_off, tlut_size),
                            )
                            tlut_data_map[tlut_data_key] = tlut_data_off
                        tlut_desc_clone_off = alloc(0x10)
                        write_bytes_at(
                            tlut_desc_clone_off,
                            _copy_source_bytes(source_raw, source_tlut_desc_off, 0x10),
                        )
                        write_ptr(tlut_desc_clone_off + 0x00, tlut_data_map[tlut_data_key])
                        tlut_desc_map[tlut_desc_key] = tlut_desc_clone_off
                    tlut_desc_off = tlut_desc_map[tlut_desc_key]

            material_off = alloc(0x14)
            write_bytes_at(material_off, _copy_source_bytes(source_raw, source_material_off, 0x14))

            tobj_off = 0
            if source_tobj_off:
                tobj_off = alloc(0x5C)
                write_bytes_at(tobj_off, _copy_source_bytes(source_raw, source_tobj_off, 0x5C))
                write_u32(tobj_off + 0x04, 0)
                write_ptr(tobj_off + 0x4C, image_desc_map[image_desc_key])
                if tlut_desc_off:
                    write_ptr(tobj_off + 0x50, tlut_desc_off)
                else:
                    write_u32(tobj_off + 0x50, 0)
                write_u32(tobj_off + 0x54, 0)
                write_u32(tobj_off + 0x58, 0)

            mobj_off = alloc(0x18)
            write_bytes_at(mobj_off, _copy_source_bytes(source_raw, source_mobj_off, 0x18))
            if tobj_off:
                write_ptr(mobj_off + 0x08, tobj_off)
            else:
                write_u32(mobj_off + 0x08, 0)
            write_ptr(mobj_off + 0x0C, material_off)
            write_u32(mobj_off + 0x10, 0)
            # NULL selects the source rendermode's native depth policy.
            source_pe_off = _source_u32(source_raw, source_mobj_off + 0x14)
            if source_pe_off:
                pe_off = alloc(0x0C)
                write_bytes_at(
                    pe_off,
                    _copy_source_bytes(source_raw, source_pe_off, 0x0C),
                )
                write_ptr(mobj_off + 0x14, pe_off)
            else:
                write_u32(mobj_off + 0x14, 0)

            pobj_off = alloc(0x18)
            write_bytes_at(pobj_off, _copy_source_bytes(source_raw, source_pobj_off, 0x18))
            write_u32(pobj_off + 0x04, 0)
            write_ptr(pobj_off + 0x08, vdl_map[vdl_key])
            write_u16(pobj_off + 0x0E, len(display_raw) // 0x20)
            write_ptr(pobj_off + 0x10, display_off)

            dobj_off = alloc(0x10)
            write_bytes_at(dobj_off, _copy_source_bytes(source_raw, source_dobj_off, 0x10))
            write_u32(dobj_off + 0x04, 0)
            write_ptr(dobj_off + 0x08, mobj_off)
            write_ptr(dobj_off + 0x0C, pobj_off)
            new_dobjs.append(dobj_off)

            source_dobj_off = _source_u32(source_raw, source_dobj_off + 0x04)
            source_dobj_index += 1

        for index in range(len(new_dobjs) - 1):
            write_ptr(new_dobjs[index] + 0x04, new_dobjs[index + 1])

        if not new_dobjs:
            raise ValueError(f"No DObjs selected for exact platform clone {source_tag}")
        return new_dobjs[0]

    def clone_same_dat_side_filtered_platform_chain(source_raw, source_tag, shared, source):
        new_dobjs = []
        source_dobj_off = _source_u32(source_raw, source["jobj_off"] + 0x10)
        seen_dobjs = set()
        while source_dobj_off and source_dobj_off not in seen_dobjs:
            seen_dobjs.add(source_dobj_off)

            source_mobj_off = _source_u32(source_raw, source_dobj_off + 0x08)
            source_pobj_off = _source_u32(source_raw, source_dobj_off + 0x0C)
            source_vdl_off = _source_u32(source_raw, source_pobj_off + 0x08)
            ndisp = _source_u16(source_raw, source_pobj_off + 0x0E)
            source_dl_off = _source_u32(source_raw, source_pobj_off + 0x10)
            dl_size = ndisp * 0x20
            display_raw = side_filtered_display_list(
                source_raw,
                source_dl_off,
                dl_size,
                shared,
                source,
                source_vdl_off,
            )
            display_off = alloc(len(display_raw), align=0x20)
            write_bytes_at(display_off, display_raw)

            pobj_off = alloc(0x18)
            write_bytes_at(pobj_off, _copy_source_bytes(source_raw, source_pobj_off, 0x18))
            write_u32(pobj_off + 0x04, 0)
            write_ptr(pobj_off + 0x08, source_vdl_off)
            write_u16(pobj_off + 0x0E, len(display_raw) // 0x20)
            write_ptr(pobj_off + 0x10, display_off)

            dobj_off = alloc(0x10)
            write_bytes_at(dobj_off, _copy_source_bytes(source_raw, source_dobj_off, 0x10))
            write_u32(dobj_off + 0x04, 0)
            write_ptr(dobj_off + 0x08, source_mobj_off)
            write_ptr(dobj_off + 0x0C, pobj_off)
            new_dobjs.append(dobj_off)

            source_dobj_off = _source_u32(source_raw, source_dobj_off + 0x04)

        for index in range(len(new_dobjs) - 1):
            write_ptr(new_dobjs[index] + 0x04, new_dobjs[index + 1])

        if not new_dobjs:
            raise ValueError(f"No DObjs selected for exact platform clone {source_tag}")
        return new_dobjs[0]

    def write_imported_platform_jobj(block, canonical):
        shared, source = _native_exact_platform_source(canonical)
        if shared is None or source is None:
            return None
        source_raw = exact_source_raws.get(shared["dat_filename"])
        if source_raw is None:
            return None

        base_spec = STAGE_TEMPLATE_SPECS.get(base_stage_id)
        selected_dobj_indices = source.get("dobj_indices")
        if (
            base_spec is not None
            and shared["dat_filename"] == base_spec.dat_filename
            and source.get("side_filter") is not None
        ):
            dobj_off = clone_same_dat_side_filtered_platform_chain(
                source_raw,
                shared["dat_filename"],
                shared,
                source,
            )
            transform = _exact_platform_visual_transform(
                block,
                source_raw,
                source,
                visual_z=block_visual_z(block),
            )
            jobj = alloc(0x40)
            write_u32(jobj + 0x04, 0x1004000E)
            write_ptr(jobj + 0x10, dobj_off)
            write_f32(jobj + 0x14, 0.0)
            write_f32(jobj + 0x18, 0.0)
            write_f32(jobj + 0x1C, transform["rz"])
            write_f32(jobj + 0x20, transform["sx"])
            write_f32(jobj + 0x24, transform["sy"])
            write_f32(jobj + 0x28, 1.0)
            write_f32(jobj + 0x2C, transform["tx"])
            write_f32(jobj + 0x30, transform["ty"])
            write_f32(jobj + 0x34, transform["tz"])
            return jobj

        if (
            base_spec is not None
            and shared["dat_filename"] == base_spec.dat_filename
            and selected_dobj_indices is not None
        ):
            selected_dobj_indices = tuple(int(index) for index in selected_dobj_indices)
            selected_index_set = set(selected_dobj_indices)
            if not selected_index_set:
                raise ValueError(
                    f"Same-DAT exact platform wrapper needs at least one DObj index for {canonical}"
                )
            source_dobj_off = _source_u32(source_raw, source["jobj_off"] + 0x10)
            seen_dobjs = set()
            source_dobj_index = 0
            new_dobjs = []
            found_indices = set()
            while source_dobj_off and source_dobj_off not in seen_dobjs:
                seen_dobjs.add(source_dobj_off)
                if source_dobj_index in selected_index_set:
                    source_mobj_off = _source_u32(source_raw, source_dobj_off + 0x08)
                    source_pobj_off = _source_u32(source_raw, source_dobj_off + 0x0C)
                    dobj_off = alloc(0x10)
                    write_bytes_at(dobj_off, _copy_source_bytes(source_raw, source_dobj_off, 0x10))
                    write_u32(dobj_off + 0x04, 0)
                    write_ptr(dobj_off + 0x08, source_mobj_off)
                    write_ptr(dobj_off + 0x0C, source_pobj_off)
                    new_dobjs.append(dobj_off)
                    found_indices.add(source_dobj_index)
                source_dobj_off = _source_u32(source_raw, source_dobj_off + 0x04)
                source_dobj_index += 1

            if found_indices != selected_index_set:
                missing_indices = sorted(selected_index_set - found_indices)
                raise ValueError(
                    f"Exact platform source {canonical} has no DObj indices {missing_indices}"
                )

            for index in range(len(new_dobjs) - 1):
                write_ptr(new_dobjs[index] + 0x04, new_dobjs[index + 1])

            transform = _exact_platform_visual_transform(
                block,
                source_raw,
                source,
                visual_z=block_visual_z(block),
            )
            jobj = alloc(0x40)
            write_u32(jobj + 0x04, 0x1004000E)
            write_ptr(jobj + 0x10, new_dobjs[0])
            write_f32(jobj + 0x14, 0.0)
            write_f32(jobj + 0x18, 0.0)
            write_f32(jobj + 0x1C, transform["rz"])
            write_f32(jobj + 0x20, transform["sx"])
            write_f32(jobj + 0x24, transform["sy"])
            write_f32(jobj + 0x28, 1.0)
            write_f32(jobj + 0x2C, transform["tx"])
            write_f32(jobj + 0x30, transform["ty"])
            write_f32(jobj + 0x34, transform["tz"])
            return jobj

        dobj_off = clone_exact_platform_chain(source_raw, shared["dat_filename"], shared, source)
        transform = _exact_platform_visual_transform(
            block,
            source_raw,
            source,
            visual_z=block_visual_z(block),
        )

        jobj = alloc(0x40)
        write_u32(jobj + 0x04, 0x1004000E)
        write_ptr(jobj + 0x10, dobj_off)
        write_f32(jobj + 0x14, 0.0)
        write_f32(jobj + 0x18, 0.0)
        write_f32(jobj + 0x1C, transform["rz"])
        write_f32(jobj + 0x20, transform["sx"])
        write_f32(jobj + 0x24, transform["sy"])
        write_f32(jobj + 0x28, 1.0)
        write_f32(jobj + 0x2C, transform["tx"])
        write_f32(jobj + 0x30, transform["ty"])
        write_f32(jobj + 0x34, transform["tz"])
        return jobj

    def write_textured_box(block, color, positions=None):
        tex_name = overlay_texture_name(block)
        tex_info = ensure_texture_written(tex_name)
        bundle = tex_info["bundle"]
        if positions is None:
            positions = rotated_positions(
                float(block.get("width", 50)),
                visual_height_for_block(block),
                box_depth_for_block(block),
                float(block.get("rotation", 0) or 0.0),
                local_y_offset=visual_y_offset_for_block(block, visual_height_for_block(block)),
            )
        pos_buf = write_position_buffer(positions)

        r, g, b, a = color
        dr = max(0, int(r * 0.6))
        dg = max(0, int(g * 0.6))
        db = max(0, int(b * 0.6))
        faces = [
            ([0, 1, 2, 3], (r, g, b, a), [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
            ([7, 6, 5, 4], (dr, dg, db, a), [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
            ([4, 5, 1, 0], (dr, dg, db, a), [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]),
            ([3, 2, 6, 7], (dr, dg, db, a), [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
            ([5, 6, 2, 1], (dr, dg, db, a), [(0.0, 1.0), (1.0, 1.0), (1.0, 0.0), (0.0, 0.0)]),
            ([0, 3, 7, 4], (dr, dg, db, a), [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]),
        ]

        dl_bytes = bytearray()
        for indices, (cr, cg, cb, ca), uvs in faces:
            dl_bytes.append(0x80)
            dl_bytes += struct.pack(">H", 4)
            for vi, idx in enumerate(indices):
                dl_bytes.append(idx)
                dl_bytes += bytes([cr, cg, cb, ca])
                dl_bytes += struct.pack(">ff", *uvs[vi])
        dl_bytes.append(0)
        while len(dl_bytes) % 0x20 != 0:
            dl_bytes.append(0)
        dl_offset = alloc(len(dl_bytes), align=0x20)
        write_bytes_at(dl_offset, dl_bytes)

        vdl = alloc(4 * 0x18)
        write_u32(vdl + 0x00, 9)
        write_u32(vdl + 0x04, 2)
        write_u32(vdl + 0x08, 1)
        write_u32(vdl + 0x0C, 4)
        write_u16(vdl + 0x12, 12)
        write_ptr(vdl + 0x14, pos_buf)
        clr = vdl + 0x18
        write_u32(clr + 0x00, 11)
        write_u32(clr + 0x04, 1)
        write_u32(clr + 0x08, 1)
        write_u32(clr + 0x0C, 2)
        write_u16(clr + 0x12, 4)
        tex0 = vdl + 0x30
        write_u32(tex0 + 0x00, 13)
        write_u32(tex0 + 0x04, 1)
        write_u32(tex0 + 0x08, 1)
        write_u32(tex0 + 0x0C, 4)
        write_u16(tex0 + 0x12, 8)
        write_u32(vdl + 0x48, 0xFF)

        pobj = alloc(0x18)
        write_ptr(pobj + 0x08, vdl)
        write_u16(pobj + 0x0C, 0x8000)  # Hide back faces: with no depth compare they would cover the front.
        write_u16(pobj + 0x0E, len(dl_bytes) // 0x20)
        write_ptr(pobj + 0x10, dl_offset)
        mat = write_material(color, bundle=bundle)
        pe = write_pe_desc()

        tobj = alloc(0x5C)
        write_u32(tobj + 0x08, bundle.tex_map_id)
        write_u32(tobj + 0x0C, bundle.src)
        write_f32(tobj + 0x10, bundle.rotate[0])
        write_f32(tobj + 0x14, bundle.rotate[1])
        write_f32(tobj + 0x18, bundle.rotate[2])
        write_f32(tobj + 0x1C, bundle.scale[0])
        write_f32(tobj + 0x20, bundle.scale[1])
        write_f32(tobj + 0x24, bundle.scale[2])
        write_f32(tobj + 0x28, bundle.translate[0])
        write_f32(tobj + 0x2C, bundle.translate[1])
        write_f32(tobj + 0x30, bundle.translate[2])
        write_u32(tobj + 0x34, bundle.wrap_s)
        write_u32(tobj + 0x38, bundle.wrap_t)
        write_u8(tobj + 0x3C, bundle.repeat_s)
        write_u8(tobj + 0x3D, bundle.repeat_t)
        write_u32(tobj + 0x40, bundle.blend_flags)
        write_f32(tobj + 0x44, bundle.blending)
        write_u32(tobj + 0x48, bundle.mag_filter)
        write_ptr(tobj + 0x4C, tex_info["imagedesc_off"])
        if tex_info["tlutdesc_off"]:
            write_ptr(tobj + 0x50, tex_info["tlutdesc_off"])

        mobj = alloc(0x18)
        write_u32(mobj + 0x04, 0x00000012)
        write_ptr(mobj + 0x08, tobj)
        write_ptr(mobj + 0x0C, mat)
        write_ptr(mobj + 0x14, pe)

        dobj = alloc(0x10)
        write_ptr(dobj + 0x08, mobj)
        write_ptr(dobj + 0x0C, pobj)
        return dobj

    def write_colored_box(block, color, positions=None):
        if positions is None:
            positions = rotated_positions(
                float(block.get("width", 50)),
                visual_height_for_block(block),
                box_depth_for_block(block),
                float(block.get("rotation", 0) or 0.0),
                local_y_offset=visual_y_offset_for_block(block, visual_height_for_block(block)),
            )
        pos_buf = write_position_buffer(positions)
        r, g, b, a = color
        dr = max(0, int(r * 0.6))
        dg = max(0, int(g * 0.6))
        db = max(0, int(b * 0.6))

        faces = [
            ([0, 1, 2, 3], (r, g, b, a)),
            ([7, 6, 5, 4], (dr, dg, db, a)),
            ([4, 5, 1, 0], (dr, dg, db, a)),
            ([3, 2, 6, 7], (dr, dg, db, a)),
            ([5, 6, 2, 1], (dr, dg, db, a)),
            ([0, 3, 7, 4], (dr, dg, db, a)),
        ]
        dl_bytes = bytearray()
        for indices, (cr, cg, cb, ca) in faces:
            dl_bytes.append(0x80)
            dl_bytes += struct.pack(">H", 4)
            for idx in indices:
                dl_bytes.append(idx)
                dl_bytes += bytes([cr, cg, cb, ca])
        dl_bytes.append(0)
        while len(dl_bytes) % 0x20 != 0:
            dl_bytes.append(0)
        dl_offset = alloc(len(dl_bytes), align=0x20)
        write_bytes_at(dl_offset, dl_bytes)

        vdl = alloc(3 * 0x18)
        write_u32(vdl + 0x00, 9)
        write_u32(vdl + 0x04, 2)
        write_u32(vdl + 0x08, 1)
        write_u32(vdl + 0x0C, 4)
        write_u16(vdl + 0x12, 12)
        write_ptr(vdl + 0x14, pos_buf)
        clr = vdl + 0x18
        write_u32(clr + 0x00, 11)
        write_u32(clr + 0x04, 1)
        write_u32(clr + 0x08, 1)
        write_u32(clr + 0x0C, 2)
        write_u16(clr + 0x12, 4)
        write_u32(vdl + 0x30, 0xFF)

        pobj = alloc(0x18)
        write_ptr(pobj + 0x08, vdl)
        write_u16(pobj + 0x0C, 0x8000)  # Hide back faces: with no depth compare they would cover the front.
        write_u16(pobj + 0x0E, len(dl_bytes) // 0x20)
        write_ptr(pobj + 0x10, dl_offset)
        mat = write_material(color)
        pe = write_pe_desc()

        mobj = alloc(0x18)
        write_u32(mobj + 0x04, 0x00000002)
        write_ptr(mobj + 0x0C, mat)
        write_ptr(mobj + 0x14, pe)

        dobj = alloc(0x10)
        write_ptr(dobj + 0x08, mobj)
        write_ptr(dobj + 0x0C, pobj)
        return dobj

    def write_editor_component_wrapper(block, visual_jobj):
        """Put a visual in the same authored component frame as its collision."""
        component_x = float(block.get("x", 0.0) or 0.0)
        component_y = float(block.get("y", 0.0) or 0.0)
        component_rotation = math.radians(
            float(block.get("rotation", 0.0) or 0.0)
        )
        external_palette = stage_def.get("_externalRuntimeEditorPalette") and block.get("_runtimeEditorPalette")
        if external_palette:
            wrapper = alloc(0x40)
            write_u32(wrapper + 0x04, 0x70000000)
            for offset in (0x20, 0x24, 0x28):
                write_f32(wrapper + offset, 1.0)
            write_f32(wrapper + 0x1C, component_rotation)
            write_f32(wrapper + _JOBJ_TX, component_x)
            write_f32(wrapper + _JOBJ_TY, component_y)
            return wrapper
        visual_x = read_appended_f32(visual_jobj + _JOBJ_TX)
        visual_y = read_appended_f32(visual_jobj + _JOBJ_TY)
        visual_rotation = read_appended_f32(visual_jobj + 0x1C)
        delta_x = visual_x - component_x
        delta_y = visual_y - component_y
        cos_a = math.cos(component_rotation)
        sin_a = math.sin(component_rotation)

        # Preserve the visual's initial world transform while moving all future
        # editor transforms to a clean component-space parent.
        write_f32(
            visual_jobj + _JOBJ_TX,
            delta_x * cos_a + delta_y * sin_a,
        )
        write_f32(
            visual_jobj + _JOBJ_TY,
            -delta_x * sin_a + delta_y * cos_a,
        )
        write_f32(visual_jobj + 0x1C, visual_rotation - component_rotation)

        wrapper = alloc(0x40)
        write_u32(wrapper + 0x04, 0x30000000)
        write_ptr(wrapper + _JOBJ_CHILD, visual_jobj)
        write_f32(wrapper + 0x14, 0.0)
        write_f32(wrapper + 0x18, 0.0)
        write_f32(wrapper + 0x1C, component_rotation)
        write_f32(wrapper + 0x20, 1.0)
        write_f32(wrapper + 0x24, 1.0)
        write_f32(wrapper + 0x28, 1.0)
        write_f32(wrapper + _JOBJ_TX, component_x)
        write_f32(wrapper + _JOBJ_TY, component_y)
        write_f32(wrapper + _JOBJ_TZ, 0.0)
        return wrapper

    def block_visual_z(block):
        value = block.get("visualZ", stage_def.get("visualZ", default_visual_z))
        try:
            return float(value)
        except (TypeError, ValueError):
            return default_visual_z

    block_jobjs = []
    block_visuals = []
    textured_count = 0
    exact_count = 0
    def visual_color_for_block(block):
        return _parse_color(block.get("color", [100, 100, 100]))

    for block in blocks:
        if editor_wrapped and stage_def.get("_externalRuntimeEditorPalette") and block.get("_runtimeEditorPalette"):
            block_jobjs.append(0)
            block_visuals.append({"jobj": 0, "exact": False})
            continue
        color = visual_color_for_block(block)
        tex_name = overlay_texture_name(block)
        native_base_stage = neutral_base_stage_for_type(block.get("type"))
        if native_base_stage is not None:
            if native_base_stage != base_stage_id:
                raise ValueError(
                    f"{block.get('type')} needs the {native_base_stage} native visual "
                    f"host, not {base_stage_id or 'an unspecified host'}"
                )
            definition = neutral_base_definition_for_type(block.get("type"))
            if definition is None:
                raise ValueError(f"Missing neutral base prefab for {block.get('type')}")
            jobj = write_native_base_prefab_jobj(block, definition)
            exact_count += 1
            block_jobjs.append(jobj)
            block_visuals.append({"jobj": jobj, "exact": True})
            continue
        canonical = overlay_exact_platform_type(block)
        if (
            base_stage_id == "yoshis_story"
            and block.get("type") in _NATIVE_YOSHI_STORY_PLATFORM_TYPES
            and canonical is None
        ):
            raise ValueError(
                "Native Yoshi's Story platform visuals must use exact native "
                f"mesh clones; generated overlays are not supported for "
                f"{block.get('type')}"
            )

        if canonical is not None:
            jobj = write_imported_platform_jobj(block, canonical)
            if jobj is None:
                raise ValueError(f"Unable to import exact platform mesh for {canonical}")
            exact_count += 1
            block_jobjs.append(jobj)
            block_visuals.append({"jobj": jobj, "exact": True})
            continue

        if tex_name and tex_name in texture_bundles:
            dobj = write_textured_box(block, color)
            textured_count += 1
        else:
            dobj = write_colored_box(block, color)

        jobj = alloc(0x40)
        write_u32(jobj + 0x04, 0x1004000E)
        write_ptr(jobj + 0x10, dobj)
        write_f32(jobj + 0x14, 0.0)
        write_f32(jobj + 0x18, 0.0)
        write_f32(jobj + 0x1C, 0.0)
        write_f32(jobj + 0x20, 1.0)
        write_f32(jobj + 0x24, 1.0)
        write_f32(jobj + 0x28, 1.0)
        if block_has_motion(block) and not editor_wrapped:
            translate_x = 0.0
            translate_y = 0.0
        else:
            translate_x = float(block.get("x", 0.0) or 0.0)
            translate_y = float(block.get("y", 0.0) or 0.0)
        write_f32(jobj + 0x2C, translate_x)
        write_f32(jobj + 0x30, translate_y)
        write_f32(jobj + 0x34, block_visual_z(block))
        block_jobjs.append(jobj)
        block_visuals.append({"jobj": jobj, "exact": False})

    if editor_wrapped:
        block_jobjs = [
            write_editor_component_wrapper(block, jobj)
            for block, jobj in zip(blocks, block_jobjs)
        ]

    reuse_host_jobjs = _BASE_STAGE_REUSE_OVERLAY_HOST_JOBJS.get(base_stage_id)
    if reuse_host_jobjs is not None:
        if len(block_jobjs) > len(reuse_host_jobjs):
            raise ValueError(
                f"{base_stage_id} has {len(block_jobjs)} custom visual blocks, "
                f"but only {len(reuse_host_jobjs)} reusable host JObjs"
            )
        used_hosts = set()
        assigned_hosts = []
        generated_hosts = _BASE_STAGE_REUSE_GENERATED_HOST_JOBJS.get(
            base_stage_id, reuse_host_jobjs
        )
        exact_hosts = _BASE_STAGE_REUSE_EXACT_HOST_JOBJS.get(
            base_stage_id, reuse_host_jobjs
        )
        for visual in block_visuals:
            preferred_hosts = exact_hosts if visual["exact"] else generated_hosts
            host_jobj = next(
                (host for host in preferred_hosts if host not in used_hosts), None
            )
            if host_jobj is None:
                host_jobj = next(
                    (host for host in reuse_host_jobjs if host not in used_hosts),
                    None,
                )
            if host_jobj is None:
                raise ValueError(
                    f"{base_stage_id} could not allocate a reusable host JObj "
                    "for custom overlay geometry"
                )
            used_hosts.add(host_jobj)
            assigned_hosts.append(host_jobj)
        for visual, host_jobj in zip(block_visuals, assigned_hosts):
            source_jobj = visual["jobj"]
            host_file_off = DATA_START + host_jobj
            if host_file_off + 0x40 > len(dat):
                raise ValueError(f"Reusable host JObj 0x{host_jobj:X} is outside the DAT")
            struct.pack_into(
                ">I",
                dat,
                host_file_off + 0x04,
                read_appended_u32(source_jobj + 0x04),
            )
            struct.pack_into(
                ">I",
                dat,
                host_file_off + _JOBJ_DOBJ,
                read_appended_u32(source_jobj + _JOBJ_DOBJ),
            )
            new_relocs.add(host_jobj + _JOBJ_DOBJ)
            for field_off in (
                0x14,
                0x18,
                0x1C,
                0x20,
                0x24,
                0x28,
                _JOBJ_TX,
                _JOBJ_TY,
                _JOBJ_TZ,
            ):
                struct.pack_into(
                    ">f",
                    dat,
                    host_file_off + field_off,
                    read_appended_f32(source_jobj + field_off),
                )
        attach_info = f"reused {len(block_jobjs)} native host JObjs"
    else:
        for index in range(len(block_jobjs) - 1):
            write_ptr(block_jobjs[index] + 0x0C, block_jobjs[index + 1])

        root_jobj = alloc(0x40)
        write_u32(root_jobj + 0x04, 0x30000000)
        write_ptr(root_jobj + 0x08, block_jobjs[0])
        write_f32(root_jobj + 0x20, 1.0)
        write_f32(root_jobj + 0x24, 1.0)
        write_f32(root_jobj + 0x28, 1.0)

    if reuse_host_jobjs is None:
        if append_as_descriptor:
            new_desc_ptr = alloc((old_desc_count + 1) * 0x34)
            old_desc_size = old_desc_count * 0x34
            write_bytes_at(
                new_desc_ptr,
                dat[
                    DATA_START + old_desc_ptr :
                    DATA_START + old_desc_ptr + old_desc_size
                ],
            )
            for reloc_off in old_relocs:
                if old_desc_ptr <= reloc_off < old_desc_ptr + old_desc_size:
                    new_relocs.add(new_desc_ptr + (reloc_off - old_desc_ptr))

            custom_desc = new_desc_ptr + old_desc_size
            write_ptr(custom_desc + 0x00, root_jobj)

            struct.pack_into(">I", dat, DATA_START + mh_off + 0x08, new_desc_ptr)
            struct.pack_into(">I", dat, DATA_START + mh_off + 0x0C, old_desc_count + 1)
            new_relocs.add(mh_off + 0x08)
            attach_info = f"appended as model descriptor {old_desc_count}"
        else:
            struct.pack_into(
                ">I",
                dat,
                DATA_START + overlay_attach_tail + _JOBJ_NEXT,
                root_jobj,
            )
            new_relocs.add(overlay_attach_tail + _JOBJ_NEXT)
            attach_info = f"attached after JObj 0x{overlay_attach_tail:08X}"

    _pad_bytearray(append_data)
    old_data = bytes(dat[DATA_START : DATA_START + data_block_size])
    new_data_block_size = data_block_size + len(append_data)
    sorted_relocs = sorted(new_relocs)
    reloc_bytes = b"".join(struct.pack(">I", item) for item in sorted_relocs)

    new_dat = bytearray(dat[:DATA_START])
    new_dat += old_data
    new_dat += append_data
    new_dat += reloc_bytes
    new_dat += root_extern_string_tables
    _pad_bytearray(new_dat)

    struct.pack_into(">I", new_dat, 0x00, len(new_dat))
    struct.pack_into(">I", new_dat, 0x04, new_data_block_size)
    struct.pack_into(">I", new_dat, 0x08, len(sorted_relocs))

    tex_parts = []
    if textured_count:
        tex_parts.append(f"{textured_count} textured")
    if exact_count:
        tex_parts.append(f"{exact_count} exact")
    tex_info = f" ({', '.join(tex_parts)})" if tex_parts else ""
    print(
        f"  Appended custom geometry: {len(blocks)} blocks{tex_info}, "
        f"{len(append_data)} bytes, {attach_info}"
    )
    return new_dat, len(blocks)


# ============================================= visual geometry patching

_BASE_STAGE_PLATFORM_VISUALS = {
    "battlefield": {
        "battlefield_left_platform": 0x1A6E8,
        "battlefield_right_platform": 0x1A728,
        "battlefield_top_platform": 0x1A768,
    },
    "dream_land": {
        "dream_land_left_platform": 0x10AC8,
        "dream_land_right_platform": 0x10B48,
        "dream_land_top_platform": 0x10B08,
    },
    "yoshis_story": {
        "yoshis_story_left_platform": 0x168C8,
        "yoshis_story_right_platform": 0x168C8,
        "yoshis_story_top_platform": 0x16888,
    },
    "fountain_of_dreams": {
        "fountain_left_platform": (0x0F47A8, 0x1088C8),
        "fountain_right_platform": (0x0F47E8, 0x108908),
        "fountain_top_platform": (0x0F4828, 0x108888),
    },
}

_BASE_STAGE_OVERLAY_VISUAL_Z = {
    "dream_land": 0.0,
}

_BASE_STAGE_OVERLAY_BOX_DEPTH = {
    # Yoshi's Story uses a close, angled camera; the generic 5-unit box depth
    # turns helper/platform side faces into huge near-camera slabs.  Keep
    # generated helper and platform overlay geometry nearly flat.
    "yoshis_story": 0.05,
}

_BASE_STAGE_OVERLAY_BOX_HEIGHT = {
    # The same camera makes generic box front faces look much taller than their
    # gameplay collision.  Treat non-exact Yoshi helper visuals as thin surface
    # strips; collision still uses the authored block dimensions.
    "yoshis_story": 0.4,
}

_BASE_STAGE_APPEND_OVERLAY_DESCRIPTOR = {
    "dream_land",
}

_BASE_STAGE_OVERLAY_ATTACH_DESC_INDEX = {
    "final_destination": 6,
    "fountain_of_dreams": 3,
}

_BASE_STAGE_REPLACE_NATIVE_BASE_VISUALS = {
}

# FoD's side-platform JObjs are animated by native ground actors. Static meta
# stages deliberately omit those actors, so even an unchanged authored side
# platform must use an exact static clone rather than the dormant native JObj.
_BASE_STAGE_FORCE_STATIC_PLATFORM_OVERLAYS = {
    "dream_land",
    "fountain_of_dreams",
}

_BASE_STAGE_DISABLE_NATIVE_DOBJ_VISUALS = set()

_BASE_STAGE_DISABLE_NATIVE_ANIM_DESCRIPTORS = {
    # Reparented native leaves retain empty slots in their original hierarchy,
    # allowing scenery animations to keep their original object indexes.
}

_BASE_STAGE_REUSE_OVERLAY_HOST_JOBJS = {
}

_BASE_STAGE_REUSE_GENERATED_HOST_JOBJS = {
}

_BASE_STAGE_REUSE_EXACT_HOST_JOBJS = {
}

RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY = "all_gameplay"
RUNTIME_EDITOR_COMPONENT_POLICY_ISOLATED_GAMEPLAY = "isolated_gameplay"


def prepare_runtime_editor_stage(stage_def):
    """Configure normalized authoring data identically for GRCS and visual DAT.

    Whole-source imports can contain connected collision partitions which are
    deliberately not independently editable. Both policies still use appended
    descriptors and direct-child locators; only editability strictness differs.
    """
    config = dict(stage_def.get("runtimeEditor") or {})
    source_stage_only = any(
        isinstance(block, dict)
        and isinstance(block.get("component"), dict)
        and isinstance(block["component"].get("reusePolicy"), dict)
        and block["component"]["reusePolicy"].get("mode") == "source_stage_only"
        for block in stage_def.get("blocks", [])
    )
    config.update(
        componentPolicy=(RUNTIME_EDITOR_COMPONENT_POLICY_ISOLATED_GAMEPLAY
                         if source_stage_only else RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY),
        palette=config.get("palette", "all"),
    )
    return {**stage_def, "runtimeEditor": config}


def runtime_editor_component_policy(stage_def):
    """Return the requested runtime-editor component policy, if any."""
    config = stage_def.get("runtimeEditor")
    if config is None:
        return None
    if not isinstance(config, dict):
        raise ValueError("runtimeEditor must be an object")
    policy = config.get("componentPolicy")
    if policy not in {
        RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY,
        RUNTIME_EDITOR_COMPONENT_POLICY_ISOLATED_GAMEPLAY,
    }:
        raise ValueError(
            "runtimeEditor.componentPolicy must be one of "
            f"{RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY!r} or "
            f"{RUNTIME_EDITOR_COMPONENT_POLICY_ISOLATED_GAMEPLAY!r}"
        )
    return policy


def _nearly_equal(a, b, epsilon=0.02):
    return abs(float(a or 0.0) - float(b or 0.0)) <= epsilon


def _block_matches_signature(block, signature):
    if block.get("type") != signature.get("type"):
        return False
    if signature.get("slot") and block.get("slot") not in (None, signature.get("slot")):
        return False
    if all(
        _nearly_equal(block.get(key, 0.0), signature.get(key, 0.0))
        for key in ("x", "y", "width", "height", "rotation")
    ):
        return True
    definition = neutral_base_definition_for_type(block.get("type"))
    legacy = definition.get("legacyTransform") if definition else None
    return bool(legacy) and all(
        _nearly_equal(block.get(key, 0.0), legacy.get(key, 0.0))
        for key in ("x", "y", "width", "height")
    ) and _nearly_equal(block.get("rotation", 0.0), 0.0)


def _signature_blocks_for_base(base_stage_id):
    spec = STAGE_TEMPLATE_SPECS.get(base_stage_id)
    if spec is None:
        return []
    return spec.exact_signature.get("blocks", [])


def _matching_signature_index(base_stage_id, block, used_signature_indexes):
    """Return the matching template block index for an unchanged authored block."""
    if block_has_motion(block):
        return None  # The stage's own platform has no wrapper to move it by.
    for index, signature in enumerate(_signature_blocks_for_base(base_stage_id)):
        if index in used_signature_indexes:
            continue
        if _block_matches_signature(block, signature):
            return index
    return None


def _native_visual_key_for_signature_block(base_stage_id, signature):
    block_type = signature.get("type")
    visual_map = _BASE_STAGE_PLATFORM_VISUALS.get(base_stage_id, {})
    if block_type in visual_map:
        visual_key = visual_map[block_type]
        if isinstance(visual_key, tuple):
            return tuple(int(item) for item in visual_key)
        return (int(visual_key),)
    return None


def _native_visual_keys_for_base(base_stage_id):
    visual_keys = set()
    for visual_key in _BASE_STAGE_PLATFORM_VISUALS.get(base_stage_id, {}).values():
        if isinstance(visual_key, tuple):
            visual_keys.add(tuple(int(item) for item in visual_key))
        else:
            visual_keys.add((int(visual_key),))
    return visual_keys


def _neutral_base_source_root_specs(definition, *, strategy=None):
    """Return native JObj roots owned by a neutral base transform group."""
    visual = definition.get("visual", {}) if definition else {}
    source_groups = visual.get("sourceGroups")
    if not isinstance(source_groups, list):
        if strategy not in (None, "clone"):
            return []
        return list(visual.get("sourceRoots", []))

    specs = []
    for group in source_groups:
        if not isinstance(group, dict) or group.get("transformWithBase") is False:
            continue
        if strategy == "runtime_reparent":
            group_strategy = str(
                group.get("runtimeEditorTransformStrategy") or "clone"
            )
            expected_strategy = "reparent"
        else:
            group_strategy = str(group.get("transformStrategy") or "clone")
            expected_strategy = strategy
        if expected_strategy is not None and group_strategy != expected_strategy:
            continue
        roots = group.get("roots", [])
        if not isinstance(roots, list):
            raise ValueError("Neutral base visual group roots must be a list")
        specs.extend(root for root in roots if isinstance(root, dict))
    return specs


def _hide_static_jobj(dat, jobj_off, *, disable_dobj=False):
    file_off = DATA_START + jobj_off
    if file_off + 0x40 > len(dat):
        return set()
    struct.pack_into(">f", dat, file_off + 0x20, 0.01)
    struct.pack_into(">f", dat, file_off + 0x24, 0.01)
    struct.pack_into(">f", dat, file_off + 0x28, 0.01)
    struct.pack_into(">f", dat, file_off + _JOBJ_TX, 0.0)
    struct.pack_into(">f", dat, file_off + _JOBJ_TY, -5000.0)
    struct.pack_into(">f", dat, file_off + _JOBJ_TZ, 0.0)
    if not disable_dobj:
        return set()
    struct.pack_into(">I", dat, file_off + _JOBJ_DOBJ, 0)
    return {jobj_off + _JOBJ_DOBJ}


def _neutral_base_visual_node_offsets(dat, base_stage_id, *, strategy=None):
    """Return the exact native JObjs owned by one neutral base prefab."""
    if len(dat) < DATA_START:
        return []
    block_type = next(
        (
            candidate
            for candidate, stage_id in NEUTRAL_BASE_STAGE_BY_TYPE.items()
            if stage_id == base_stage_id
        ),
        None,
    )
    definition = neutral_base_definition_for_type(block_type)
    specs = _neutral_base_source_root_specs(definition, strategy=strategy)
    data_block_size = _u32(dat, 0x04)
    collected = []
    seen = set()

    def collect(
        node_off,
        *,
        include_children=True,
        include_siblings=False,
        excluded_offsets=frozenset(),
    ):
        while node_off and node_off not in seen and node_off < data_block_size:
            seen.add(node_off)
            file_off = DATA_START + node_off
            child_off = _u32(dat, file_off + _JOBJ_CHILD)
            next_off = _u32(dat, file_off + _JOBJ_NEXT)
            if node_off not in excluded_offsets:
                collected.append(node_off)
            if node_off not in excluded_offsets and include_children and child_off:
                collect(
                    child_off,
                    include_children=True,
                    include_siblings=True,
                    excluded_offsets=excluded_offsets,
                )
            if not include_siblings:
                break
            node_off = next_off

    for spec in specs:
        collect(
            int(spec.get("offset", 0)),
            include_children=bool(spec.get("children", False)),
            include_siblings=bool(spec.get("siblings", False)),
            excluded_offsets=frozenset(
                int(offset) for offset in spec.get("exclude", ())
            ),
        )
    return collected


def _disable_neutral_base_dobjs(dat, base_stage_id):
    """Detach native base meshes without disturbing platform transforms."""
    disabled_relocs = set()
    for jobj_off in _neutral_base_visual_node_offsets(dat, base_stage_id):
        file_off = DATA_START + jobj_off
        if file_off + 0x40 > len(dat):
            continue
        if _u32(dat, file_off + _JOBJ_DOBJ):
            struct.pack_into(">I", dat, file_off + _JOBJ_DOBJ, 0)
            disabled_relocs.add(jobj_off + _JOBJ_DOBJ)
    return disabled_relocs


def _has_custom_visual(block):
    if block.get("collisionOnly", False):
        return False
    if block.get("renderInGame", True) is False:
        return False
    if block.get("visual", True) is False:
        return False
    return True


def iter_static_overlay_block_entries(stage_def, base_stage_id):
    """Return authored block indexes in appended-overlay child order."""
    base_stage_id = normalize_stage_id(base_stage_id) or "battlefield"
    authored_blocks = list(stage_def.get("blocks", []))
    editor_component_policy = runtime_editor_component_policy(stage_def)
    wrap_all_gameplay = (
        editor_component_policy == RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY
    )
    signature_blocks = _signature_blocks_for_base(base_stage_id)
    used_signature_indexes = set()
    signature_match_by_block_index = {}

    for block_index, block in enumerate(authored_blocks):
        if not _has_custom_visual(block):
            continue
        signature_index = _matching_signature_index(
            base_stage_id, block, used_signature_indexes
        )
        if signature_index is not None:
            signature_match_by_block_index[block_index] = signature_index
            used_signature_indexes.add(signature_index)

    signature_indexes_by_visual_key = {}
    for signature_index, signature in enumerate(signature_blocks):
        visual_key = _native_visual_key_for_signature_block(base_stage_id, signature)
        if visual_key is None:
            continue
        signature_indexes_by_visual_key.setdefault(visual_key, set()).add(signature_index)

    hidden_visual_keys = set()
    for visual_key in _native_visual_keys_for_base(base_stage_id):
        signature_indexes = signature_indexes_by_visual_key.get(visual_key)
        if not signature_indexes or not signature_indexes.issubset(used_signature_indexes):
            hidden_visual_keys.add(visual_key)

    entries = []
    for block_index, block in enumerate(authored_blocks):
        if not _has_custom_visual(block):
            continue
        signature_index = signature_match_by_block_index.get(block_index)
        if signature_index is not None:
            if (
                wrap_all_gameplay
                and component_kind(block) == "gameplay"
                and block_has_gameplay_collision(block)
            ):
                entries.append((block_index, block))
                continue
            signature = signature_blocks[signature_index]
            visual_key = _native_visual_key_for_signature_block(
                base_stage_id, signature
            )
            if (
                visual_key is not None
                and base_stage_id in _BASE_STAGE_FORCE_STATIC_PLATFORM_OVERLAYS
            ):
                entries.append((block_index, block))
                continue
            if base_stage_id in _BASE_STAGE_REPLACE_NATIVE_BASE_VISUALS:
                entries.append((block_index, block))
                continue
            if visual_key is None or visual_key not in hidden_visual_keys:
                continue
        entries.append((block_index, block))
    return entries


def static_overlay_child_index_by_block_index(stage_def, base_stage_id):
    return {
        block_index: child_index
        for child_index, (block_index, _block) in enumerate(
            iter_static_overlay_block_entries(stage_def, base_stage_id)
        )
    }


_BASE_STAGE_ATTACHED_OVERLAY_FIRST_CHILD_INDEX = {
    # Battlefield overlays are attached after descriptor 6's native child tree.
    # Stage_GetCustomMotionJObj counts that native preorder plus the overlay
    # root before reaching the generated overlay block children.
    "battlefield": 16,
}

_BASE_STAGE_OVERLAY_RUNTIME_MAP_ID = {
    # These are model-descriptor indexes in the canonical host archives. Dream
    # Land appends the editor overlay after its eight native descriptors.
    "battlefield": 6,
    "final_destination": 6,
    "fountain_of_dreams": 3,
    "dream_land": 8,
    "yoshis_story": 0,
}

_BASE_STAGE_EDITOR_OVERLAY_RUNTIME_MAP_ID = {
    # Runtime-editor overlays are isolated in a descriptor appended after every
    # native model descriptor. These values are the pristine DAT descriptor
    # counts and therefore the map IDs assigned to the appended descriptors.
    "battlefield": 7,
    "final_destination": 10,
    "fountain_of_dreams": 5,
    "dream_land": 8,
    "yoshis_story": 4,
}

RUNTIME_EDITOR_DIRECT_CHILD_FLAG = 0x8000


def static_overlay_runtime_child_index_by_block_index(stage_def, base_stage_id):
    """Return runtime JObj child indexes for authored overlay blocks."""
    base_stage_id = normalize_stage_id(base_stage_id) or "battlefield"
    child_indices = static_overlay_child_index_by_block_index(stage_def, base_stage_id)
    if runtime_editor_component_policy(stage_def) is not None:
        return {
            block_index: RUNTIME_EDITOR_DIRECT_CHILD_FLAG | child_index
            for block_index, child_index in child_indices.items()
        }
    first_child_index = _BASE_STAGE_ATTACHED_OVERLAY_FIRST_CHILD_INDEX.get(base_stage_id)
    if first_child_index is None:
        return child_indices
    return {
        block_index: first_child_index + child_index
        for block_index, child_index in child_indices.items()
    }


def static_overlay_runtime_locator_by_block_index(stage_def, base_stage_id):
    """Return deterministic live-JObj locators for emitted overlay wrappers."""
    base_stage_id = normalize_stage_id(base_stage_id) or "battlefield"
    if runtime_editor_component_policy(stage_def) is not None:
        map_id = _BASE_STAGE_EDITOR_OVERLAY_RUNTIME_MAP_ID.get(base_stage_id)
        if map_id is None:
            return {}
        generated = []
        imported = []
        imported_stage = stage_def.get("importedStage") or {}
        legacy_hyrule = (
            isinstance(imported_stage, dict)
            and (imported_stage.get("assetId") or imported_stage.get("id")) == "akaneia_hyrule64"
        )
        for block_index, block in iter_static_overlay_block_entries(stage_def, base_stage_id):
            component = block.get("component") or {}
            source = component.get("source") or {}
            if legacy_hyrule and not block.get("_runtimeEditorPalette") and (
                source.get("file") == "/GrOHy.dat"
                or source.get("stageId") == "akaneia_hyrule_castle_64"
            ):
                # append_imported_source_visuals owns Hyrule's shared chain.
                # It emits no per-piece wrappers, including for the four
                # collision-isolated platforms. Never point them at unrelated
                # palette children. The web builder can still bake edits into
                # that shared mesh; authored portable additions remain editable.
                continue
            visual = component.get("visual") or {}
            target = imported if visual.get("kind") == "source_mesh_reference" and visual.get("sourceDObjs") else generated
            target.append(block_index)
        # The generated and exact source-mesh writers each append one isolated
        # descriptor. Locators must reflect those two actual emitted chains.
        return {
            block_index: {"map_id": descriptor, "child_index": RUNTIME_EDITOR_DIRECT_CHILD_FLAG | index}
            for descriptor, indices in ((map_id, generated), (map_id + bool(generated), imported))
            for index, block_index in enumerate(indices)
        }
    else:
        map_id = _BASE_STAGE_OVERLAY_RUNTIME_MAP_ID.get(base_stage_id)
    if map_id is None:
        return {}
    return {
        block_index: {
            "map_id": map_id,
            "child_index": child_index,
        }
        for block_index, child_index in (
            static_overlay_runtime_child_index_by_block_index(
                stage_def, base_stage_id
            ).items()
        )
    }


def prepare_static_base_visuals(dat, stage_def, base_stage_id):
    """Hide editable native platform visuals and return blocks needing overlay.

    The selected base DAT supplies the background, lighting, and non-platform
    identity. Editable gameplay platforms are authored as static overlay
    geometry so resized/rotated/deleted pieces do not keep vanilla animation or
    stale transforms.
    """
    base_stage_id = normalize_stage_id(base_stage_id) or "battlefield"
    authored_blocks = list(stage_def.get("blocks", []))
    editor_component_policy = runtime_editor_component_policy(stage_def)
    wrap_all_gameplay = (
        editor_component_policy == RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY
    )
    signature_blocks = _signature_blocks_for_base(base_stage_id)
    used_signature_indexes = set()

    for block in authored_blocks:
        if not _has_custom_visual(block):
            continue
        signature_index = _matching_signature_index(
            base_stage_id, block, used_signature_indexes
        )
        if signature_index is not None:
            used_signature_indexes.add(signature_index)

    signature_indexes_by_visual_key = {}
    for signature_index, signature in enumerate(signature_blocks):
        visual_key = _native_visual_key_for_signature_block(base_stage_id, signature)
        if visual_key is None:
            continue
        signature_indexes_by_visual_key.setdefault(visual_key, set()).add(signature_index)

    hidden_visual_keys = set()
    for visual_key in _native_visual_keys_for_base(base_stage_id):
        signature_indexes = signature_indexes_by_visual_key.get(visual_key)
        if (
            wrap_all_gameplay
            or base_stage_id in _BASE_STAGE_FORCE_STATIC_PLATFORM_OVERLAYS
            or base_stage_id in _BASE_STAGE_REPLACE_NATIVE_BASE_VISUALS
            or not signature_indexes
            or not signature_indexes.issubset(used_signature_indexes)
        ):
            hidden_visual_keys.add(visual_key)

    disabled_native_visual_relocs = set()
    native_base_type = next(
        (
            candidate
            for candidate, stage_id in NEUTRAL_BASE_STAGE_BY_TYPE.items()
            if stage_id == base_stage_id
        ),
        None,
    )
    if native_base_type and not any(
        block.get("type") == native_base_type for block in authored_blocks
    ):
        disabled_native_visual_relocs.update(
            _disable_neutral_base_dobjs(dat, base_stage_id)
        )
    disable_dobj = base_stage_id in _BASE_STAGE_DISABLE_NATIVE_DOBJ_VISUALS
    for visual_key in hidden_visual_keys:
        for jobj_off in visual_key:
            disabled_native_visual_relocs.update(
                _hide_static_jobj(dat, jobj_off, disable_dobj=disable_dobj)
            )

    overlay_blocks = [
        block
        for _block_index, block in iter_static_overlay_block_entries(
            stage_def, base_stage_id
        )
    ]
    return overlay_blocks, disabled_native_visual_relocs


_HYRULE64_MAIN_VISUAL_SOURCE = {
    "shared": {
        "dat_filename": "GrOHy.dat",
        "buffers": {
            # Shared TEX0 and POS buffers used by the main Akaneia Hyrule 64
            # DObj chain. The source visual patcher edits the POS buffer before
            # this clone is appended into the stable host DAT.
            0xB8E0: {"size": 0x0200, "align": 0x20},
            0xBAE0: {"size": 0x0940, "align": 0x20},
        },
        "vtxdesc_defs": {
            0x6FB68: 0x60,
            0x6FA50: 0x60,
            0x6F938: 0x60,
            0x6F820: 0x60,
            0x6F708: 0x60,
            0x6F5F0: 0x60,
            0x6F4D8: 0x60,
            0x6F3C0: 0x60,
            0x6F2A8: 0x60,
            0x6F190: 0x60,
            0x6F078: 0x60,
            0x6EF0C: 0x60,
            0x6EDF4: 0x60,
            0x6ECDC: 0x60,
        },
    },
    "source": {"jobj_off": 0x6EB04},
}


def _hide_battlefield_foreground_for_imported_stage(dat):
    for jobj_off in (
        _VISUAL_MAIN_BODY_JOBJ,
        _VISUAL_MAIN_BODY2_JOBJ,
        _VISUAL_COLUMN_JOBJ,
        _VISUAL_PLAT_LEFT_JOBJ,
        _VISUAL_PLAT_RIGHT_JOBJ,
        _VISUAL_PLAT_TOP_JOBJ,
        _VISUAL_CRYSTAL_JOBJ,
        _VISUAL_DECOR1_JOBJ,
        _VISUAL_DECOR2_JOBJ,
    ):
        _hide_static_jobj(dat, jobj_off)


def _detach_battlefield_environment_visuals(dat):
    """Remove the carrier's sky meshes when a source supplies its own scene.

    Keep the native JObj/animation trees: Battlefield callbacks still visit
    those descriptors. A source scene explicitly replaces the carrier scenery,
    including its sky shells, rather than depending on accidental occlusion.
    Null DObj pointers must also leave the relocation table, or HSD rebases
    the null into a live pointer at archive load.
    """
    dat = bytearray(dat)
    data_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    root_count = _u32(dat, 0x0C)
    extern_count = _u32(dat, 0x10)
    reloc_start = DATA_START + data_size
    root_start = reloc_start + reloc_count * 4
    string_start = root_start + (root_count + extern_count) * 8
    map_head = _find_map_head(dat, root_start, root_count, string_start)
    if map_head is None:
        raise ValueError("Carrier archive has no map_head for environment replacement")
    descriptors = _u32(dat, DATA_START + map_head + 0x08)
    descriptor_count = _u32(dat, DATA_START + map_head + 0x0C)
    if descriptor_count < 7:
        raise ValueError("Battlefield carrier is missing its native model descriptors")
    removed = set()
    for descriptor in range(1, 6):
        root = _u32(dat, DATA_START + descriptors + descriptor * 0x34)
        for joint in _walk_jobj_preorder(dat, root):
            pointer = joint + _JOBJ_DOBJ
            if _u32(dat, DATA_START + pointer):
                struct.pack_into(">I", dat, DATA_START + pointer, 0)
                removed.add(pointer)
    if not removed:
        return dat
    relocations = {
        _u32(dat, reloc_start + index * 4) for index in range(reloc_count)
    } - removed
    result = bytearray(dat[:reloc_start])
    result += b"".join(struct.pack(">I", value) for value in sorted(relocations))
    result += dat[root_start:]
    _pad_bytearray(result)
    struct.pack_into(">I", result, 0x00, len(result))
    struct.pack_into(">I", result, 0x08, len(relocations))
    return result


def append_hyrule64_source_visuals(dat, stage_def, source_dat_path, base_stage_id=None):
    """Append Akaneia Hyrule 64 source model visuals into a stable host DAT."""
    if normalize_stage_id(base_stage_id or stage_def.get("baseStage")) == "battlefield":
        _hide_battlefield_foreground_for_imported_stage(dat)

    from hyrule64_visual_patcher import (
        patch_hyrule64_platform_visuals,
        runtime_source_dobj_indices,
    )

    with open(source_dat_path, "rb") as handle:
        source_raw = bytearray(handle.read())
    source_raw = bytearray(patch_hyrule64_platform_visuals(source_raw, stage_def))
    runtime_dobj_indices = runtime_source_dobj_indices(stage_def)

    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    root_count = _u32(dat, 0x0C)
    extern_count = _u32(dat, 0x10)

    reloc_table_start = DATA_START + data_block_size
    root_table_start = reloc_table_start + reloc_count * 4
    extern_table_start = root_table_start + root_count * 8
    string_table_start = extern_table_start + extern_count * 8
    mh_off = _find_map_head(dat, root_table_start, root_count, string_table_start)
    if mh_off is None:
        raise ValueError("Could not find map_head for Hyrule source visual append")

    mh_base = DATA_START + mh_off
    desc_ptr = _u32(dat, mh_base + 0x08)
    desc_count = _u32(dat, mh_base + 0x0C)
    if desc_ptr == 0 or desc_count == 0:
        raise ValueError("map_head has no model descriptors for Hyrule source visual append")

    def tree_has_dobj(root_off):
        stack = [root_off]
        visited = set()
        while stack:
            node_off = stack.pop()
            if node_off == 0 or node_off in visited or node_off >= data_block_size:
                continue
            visited.add(node_off)
            if _u32(dat, DATA_START + node_off + 0x10):
                return True
            child_off = _u32(dat, DATA_START + node_off + 0x08)
            next_off = _u32(dat, DATA_START + node_off + 0x0C)
            if child_off:
                stack.append(child_off)
            if next_off:
                stack.append(next_off)
        return False

    def tail_sibling(root_off):
        tail_off = root_off
        visited = set()
        while tail_off and tail_off < data_block_size and tail_off not in visited:
            visited.add(tail_off)
            next_off = _u32(dat, DATA_START + tail_off + 0x0C)
            if not next_off or next_off >= data_block_size:
                break
            tail_off = next_off
        return tail_off

    attach_tail = None
    for desc_index in range(desc_count - 1, -1, -1):
        joint_ptr = _u32(dat, DATA_START + desc_ptr + desc_index * 0x34)
        if joint_ptr and tree_has_dobj(joint_ptr):
            child_off = _u32(dat, DATA_START + joint_ptr + 0x08)
            attach_tail = tail_sibling(child_off or joint_ptr)
            break
    if attach_tail is None:
        raise ValueError("Could not find visible host JObj for Hyrule source visual append")

    old_relocs = {
        _u32(dat, reloc_table_start + index * 4)
        for index in range(reloc_count)
    }
    new_relocs = set(old_relocs)
    root_extern_string_tables = bytes(dat[root_table_start:])
    append_data = bytearray()

    def alloc(size, align=4):
        while (data_block_size + len(append_data)) % align != 0:
            append_data.append(0)
        out = data_block_size + len(append_data)
        append_data.extend(b"\x00" * size)
        return out

    def local(at_offset):
        out = at_offset - data_block_size
        if out < 0 or out >= len(append_data):
            raise ValueError(f"append write outside appended Hyrule data at 0x{at_offset:X}")
        return out

    def write_u32(at_offset, value):
        struct.pack_into(">I", append_data, local(at_offset), value & 0xFFFFFFFF)

    def write_f32(at_offset, value):
        struct.pack_into(">f", append_data, local(at_offset), float(value))

    def write_bytes_at(at_offset, raw):
        start = local(at_offset)
        append_data[start : start + len(raw)] = raw

    def write_ptr(at_offset, target_offset):
        write_u32(at_offset, target_offset)
        new_relocs.add(at_offset)

    def clone_hyrule_dobj_chain(source_info, included_dobj_indices):
        source_tag = source_info["shared"]["dat_filename"]
        shared = source_info["shared"]
        source = source_info["source"]
        buffer_map = {}
        vdl_map = {}
        image_data_map = {}
        image_desc_map = {}
        tlut_data_map = {}
        tlut_desc_map = {}
        new_dobjs = []

        for source_buffer_off, meta in shared.get("buffers", {}).items():
            cloned_off = alloc(meta["size"], align=meta.get("align", 4))
            write_bytes_at(
                cloned_off,
                _copy_source_bytes(source_raw, source_buffer_off, meta["size"]),
            )
            buffer_map[(source_tag, source_buffer_off)] = cloned_off

        source_dobj_off = _source_u32(source_raw, source["jobj_off"] + 0x10)
        seen_dobjs = set()
        source_dobj_index = 0
        while source_dobj_off and source_dobj_off not in seen_dobjs:
            seen_dobjs.add(source_dobj_off)
            clone_this_dobj = source_dobj_index in included_dobj_indices
            source_pobj_off = _source_u32(source_raw, source_dobj_off + 0x0C)
            source_mobj_off = _source_u32(source_raw, source_dobj_off + 0x08)

            if not clone_this_dobj:
                source_dobj_off = _source_u32(source_raw, source_dobj_off + 0x04)
                source_dobj_index += 1
                continue

            ndisp = _source_u16(source_raw, source_pobj_off + 0x0E)
            source_dl_off = _source_u32(source_raw, source_pobj_off + 0x10)
            dl_size = ndisp * 0x20
            display_off = alloc(dl_size, align=0x20)
            write_bytes_at(display_off, _copy_source_bytes(source_raw, source_dl_off, dl_size))

            source_vdl_off = _source_u32(source_raw, source_pobj_off + 0x08)
            vdl_key = (source_tag, source_vdl_off)
            if vdl_key not in vdl_map:
                vdl_size = shared["vtxdesc_defs"].get(source_vdl_off)
                if vdl_size is None:
                    raise ValueError(f"Unsupported Hyrule VDL 0x{source_vdl_off:X}")
                vdl_off = alloc(vdl_size)
                write_bytes_at(vdl_off, _copy_source_bytes(source_raw, source_vdl_off, vdl_size))
                for entry_off in range(0, vdl_size, 0x18):
                    attr = _source_u32(source_raw, source_vdl_off + entry_off + 0x00)
                    ptr_value = _source_u32(source_raw, source_vdl_off + entry_off + 0x14)
                    if ptr_value == 0:
                        write_u32(vdl_off + entry_off + 0x14, 0)
                    else:
                        buffer_key = (source_tag, ptr_value)
                        if buffer_key not in buffer_map:
                            raise ValueError(
                                f"Unsupported Hyrule VDL pointer 0x{ptr_value:X} "
                                f"at 0x{source_vdl_off + entry_off:X}"
                            )
                        write_ptr(vdl_off + entry_off + 0x14, buffer_map[buffer_key])
                    if attr == 0xFF:
                        break
                vdl_map[vdl_key] = vdl_off

            source_tobj_off = _source_u32(source_raw, source_mobj_off + 0x08)
            source_material_off = _source_u32(source_raw, source_mobj_off + 0x0C)
            image_desc_key = None
            tlut_desc_off = 0
            if source_tobj_off:
                source_image_desc_off = _source_u32(source_raw, source_tobj_off + 0x4C)
                image_desc_key = (source_tag, source_image_desc_off)
                if image_desc_key not in image_desc_map:
                    source_image_data_off = _source_u32(source_raw, source_image_desc_off + 0x00)
                    image_data_key = (source_tag, source_image_data_off)
                    if image_data_key not in image_data_map:
                        image_data_off = alloc(
                            _exact_image_data_size(source_raw, source_image_desc_off),
                            align=0x20,
                        )
                        write_bytes_at(
                            image_data_off,
                            _copy_source_bytes(
                                source_raw,
                                source_image_data_off,
                                _exact_image_data_size(source_raw, source_image_desc_off),
                            ),
                        )
                        image_data_map[image_data_key] = image_data_off
                    image_desc_off = alloc(0x18)
                    write_bytes_at(
                        image_desc_off,
                        _copy_source_bytes(source_raw, source_image_desc_off, 0x18),
                    )
                    write_ptr(image_desc_off + 0x00, image_data_map[image_data_key])
                    image_desc_map[image_desc_key] = image_desc_off

                source_tlut_desc_off = _source_u32(source_raw, source_tobj_off + 0x50)
                if source_tlut_desc_off:
                    tlut_desc_key = (source_tag, source_tlut_desc_off)
                    if tlut_desc_key not in tlut_desc_map:
                        source_tlut_data_off = _source_u32(source_raw, source_tlut_desc_off + 0x00)
                        tlut_data_key = (source_tag, source_tlut_data_off)
                        if tlut_data_key not in tlut_data_map:
                            tlut_size = _source_u16(source_raw, source_tlut_desc_off + 0x0C) * 2
                            tlut_data_off = alloc(tlut_size, align=0x20)
                            write_bytes_at(
                                tlut_data_off,
                                _copy_source_bytes(source_raw, source_tlut_data_off, tlut_size),
                            )
                            tlut_data_map[tlut_data_key] = tlut_data_off
                        tlut_desc_clone_off = alloc(0x10)
                        write_bytes_at(
                            tlut_desc_clone_off,
                            _copy_source_bytes(source_raw, source_tlut_desc_off, 0x10),
                        )
                        write_ptr(tlut_desc_clone_off + 0x00, tlut_data_map[tlut_data_key])
                        tlut_desc_map[tlut_desc_key] = tlut_desc_clone_off
                    tlut_desc_off = tlut_desc_map[tlut_desc_key]

            material_off = alloc(0x14)
            write_bytes_at(material_off, _copy_source_bytes(source_raw, source_material_off, 0x14))

            tobj_off = 0
            if source_tobj_off:
                tobj_off = alloc(0x5C)
                write_bytes_at(tobj_off, _copy_source_bytes(source_raw, source_tobj_off, 0x5C))
                write_u32(tobj_off + 0x04, 0)
                write_ptr(tobj_off + 0x4C, image_desc_map[image_desc_key])
                if tlut_desc_off:
                    write_ptr(tobj_off + 0x50, tlut_desc_off)
                else:
                    write_u32(tobj_off + 0x50, 0)
                write_u32(tobj_off + 0x54, 0)
                write_u32(tobj_off + 0x58, 0)

            mobj_off = alloc(0x18)
            write_bytes_at(mobj_off, _copy_source_bytes(source_raw, source_mobj_off, 0x18))
            if tobj_off:
                write_ptr(mobj_off + 0x08, tobj_off)
            else:
                write_u32(mobj_off + 0x08, 0)
            write_ptr(mobj_off + 0x0C, material_off)
            write_u32(mobj_off + 0x10, 0)
            write_u32(mobj_off + 0x14, 0)

            pobj_off = alloc(0x18)
            write_bytes_at(pobj_off, _copy_source_bytes(source_raw, source_pobj_off, 0x18))
            write_u32(pobj_off + 0x04, 0)
            write_ptr(pobj_off + 0x08, vdl_map[vdl_key])
            write_ptr(pobj_off + 0x10, display_off)

            dobj_off = alloc(0x10)
            write_bytes_at(dobj_off, _copy_source_bytes(source_raw, source_dobj_off, 0x10))
            write_u32(dobj_off + 0x04, 0)
            write_ptr(dobj_off + 0x08, mobj_off)
            write_ptr(dobj_off + 0x0C, pobj_off)
            new_dobjs.append(dobj_off)

            source_dobj_off = _source_u32(source_raw, source_dobj_off + 0x04)
            source_dobj_index += 1

        for index in range(len(new_dobjs) - 1):
            write_ptr(new_dobjs[index] + 0x04, new_dobjs[index + 1])
        if not new_dobjs:
            raise ValueError("No Hyrule source DObjs selected for runtime visual append")
        return new_dobjs[0]

    source_info = _HYRULE64_MAIN_VISUAL_SOURCE
    dobj_off = clone_hyrule_dobj_chain(source_info, runtime_dobj_indices)

    source_jobj_off = source_info["source"]["jobj_off"]
    jobj_off = alloc(0x40)
    write_bytes_at(jobj_off, _copy_source_bytes(source_raw, source_jobj_off, 0x40))
    write_u32(jobj_off + 0x08, 0)
    write_u32(jobj_off + 0x0C, 0)
    write_ptr(jobj_off + 0x10, dobj_off)
    write_u32(jobj_off + 0x38, 0)
    write_u32(jobj_off + 0x3C, 0)

    struct.pack_into(">I", dat, DATA_START + attach_tail + _JOBJ_NEXT, jobj_off)
    new_relocs.add(attach_tail + _JOBJ_NEXT)

    _pad_bytearray(append_data)
    old_data = bytes(dat[DATA_START : DATA_START + data_block_size])
    sorted_relocs = sorted(new_relocs)
    reloc_bytes = b"".join(struct.pack(">I", item) for item in sorted_relocs)

    new_dat = bytearray(dat[:DATA_START])
    new_dat += old_data
    new_dat += append_data
    new_dat += reloc_bytes
    new_dat += root_extern_string_tables
    _pad_bytearray(new_dat)

    struct.pack_into(">I", new_dat, 0x00, len(new_dat))
    struct.pack_into(">I", new_dat, 0x04, data_block_size + len(append_data))
    struct.pack_into(">I", new_dat, 0x08, len(sorted_relocs))
    print(f"  Appended Hyrule 64 source visuals: {len(runtime_dobj_indices)} DObjs, {len(append_data)} bytes")
    return new_dat, len(runtime_dobj_indices)


def _source_component_visual_entries(stage_def, default_source_dat_path=None):
    entries = []
    repo_root = Path(__file__).resolve().parents[1]
    default_source = Path(default_source_dat_path).resolve() if default_source_dat_path else None
    imported = stage_def.get("importedStage")
    imported_asset_id = (
        str(imported.get("assetId") or imported.get("id") or "")
        if isinstance(imported, dict)
        else ""
    )
    for block_index, block in enumerate(stage_def.get("blocks", [])):
        if not isinstance(block, dict) or block.get("renderInGame") is False:
            continue
        component = block.get("component")
        if not isinstance(component, dict):
            continue
        visual = component.get("visual")
        source = component.get("source")
        if not isinstance(visual, dict) or visual.get("kind") != "source_mesh_reference":
            continue
        source_file = str(source.get("file") or "") if isinstance(source, dict) else ""
        source_stage_id = str(source.get("stageId") or "") if isinstance(source, dict) else ""
        if (
            imported_asset_id == "akaneia_hyrule64"
            and not block.get("_runtimeEditorPalette")
            and (source_file == "/GrOHy.dat" or source_stage_id == "akaneia_hyrule_castle_64")
        ):
            # The whole-stage Hyrule path owns and transforms its shared source
            # DObj chain. Appending the portable clones as well would duplicate
            # those meshes; cross-stage Hyrule pieces still use this function.
            continue
        source_dobjs = visual.get("sourceDObjs")
        if not isinstance(source_dobjs, list) or not source_dobjs:
            raise ValueError(
                f"Source component {component.get('definitionId')!r} has no portable sourceDObjs"
            )
        source_path = None
        if isinstance(source, dict) and isinstance(source.get("sourceDat"), str):
            from stage_actor_assets import ensure_derived_actor_source
            ensure_derived_actor_source(source)
            source_path = Path(source["sourceDat"]).expanduser()
            if not source_path.is_absolute():
                source_path = repo_root / source_path
            source_path = source_path.resolve()
        if source_path is None:
            source_path = default_source
        if source_path is None or not source_path.is_file():
            raise ValueError(
                f"Source component {component.get('definitionId')!r} has no readable source DAT"
            )
        for selector_index, source_dobj in enumerate(source_dobjs):
            if not isinstance(source_dobj, dict):
                raise ValueError(
                    f"Source component {component.get('definitionId')!r} has an invalid "
                    f"sourceDObjs[{selector_index}] selector"
                )
            entries.append(
                {
                    "block_index": block_index,
                    "block": block,
                    "component": component,
                    "visual": visual,
                    "source_path": source_path,
                    "source_dobj": source_dobj,
                }
            )
    return entries


def _source_visual_bytes(path, source_dobjs=()):
    """A source archive, with the chosen meshes that hang between two joints frozen in place."""
    from native_base_snapshot import bake_shared_joint_meshes
    from source_bind_pose import prepare_source_visual_bytes
    raw = prepare_source_visual_bytes(path.read_bytes())
    pobjs = {int(str(source_dobj["pobjOffset"]), 0) for source_dobj in source_dobjs}
    shared = sorted(pobj for pobj in pobjs
                    if _source_u32(raw, pobj + 0x14) and not _source_u16(raw, pobj + 0x0C) & 0x3000)
    return bytearray(bake_shared_joint_meshes(path, shared)[0] if shared else raw)


def _source_joint(path, offset):
    """One joint record. Baked archives only append, so its bytes are the file's own."""
    with path.open("rb") as source:
        source.seek(DATA_START + offset)
        joint = source.read(0x40)
    if len(joint) != 0x40:
        raise ValueError(f"Source joint 0x{offset:X} is outside {path.name}")
    return joint


def append_source_stage_component_visuals(
    dat,
    stage_def,
    source_dat_path=None,
    base_stage_id=None,
    binding_report=None,
    runtime_locators=None,
):
    """Append real source PObjs under runtime-owned component wrappers.

    ``runtime_locators``, when supplied, receives one exact locator per
    component wrapper. The descriptor/map ID plus runtime preorder index is the
    same addressing contract used by Stage_GetCustomMotionJObj.
    """

    entries = _source_component_visual_entries(stage_def, source_dat_path)
    if not entries:
        return bytearray(dat), 0
    base_stage_id = normalize_stage_id(base_stage_id or stage_def.get("baseStage"))

    imported = stage_def.get("importedStage")
    replace_host_visuals = isinstance(imported, dict) and imported.get("replaceHostVisuals") is not False
    if replace_host_visuals and normalize_stage_id(base_stage_id or stage_def.get("baseStage")) == "battlefield":
        _hide_battlefield_foreground_for_imported_stage(dat)

    visual_entries = [entry for entry in entries if not (
        stage_def.get("_externalRuntimeEditorPalette") and entry["block"].get("_runtimeEditorPalette")
    )]
    selected = {}
    for entry in visual_entries:
        selected.setdefault(entry["source_path"], []).append(entry["source_dobj"])
    source_raws = {path: _source_visual_bytes(path, source_dobjs) for path, source_dobjs in selected.items()}
    imported = stage_def.get("importedStage")
    source_environment_roots = (
        imported.get("sourceEnvironmentRoots", [])
        if isinstance(imported, dict)
        else []
    )
    if source_environment_roots:
        main_source_path = (
            Path(source_dat_path).resolve()
            if source_dat_path is not None
            else entries[0]["source_path"]
        )
        source_raw = source_raws.get(main_source_path)
        if source_raw is None:
            source_raw = _source_visual_bytes(main_source_path)
            source_raws[main_source_path] = source_raw
        dat = _replace_dat_roots_from_source(
            dat,
            source_raw,
            source_environment_roots,
        )
    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    root_count = _u32(dat, 0x0C)
    extern_count = _u32(dat, 0x10)
    reloc_table_start = DATA_START + data_block_size
    root_table_start = reloc_table_start + reloc_count * 4
    extern_table_start = root_table_start + root_count * 8
    string_table_start = extern_table_start + extern_count * 8
    mh_off = _find_map_head(dat, root_table_start, root_count, string_table_start)
    if mh_off is None:
        raise ValueError("Could not find map_head for source component visual append")
    mh_base = DATA_START + mh_off
    desc_ptr = _u32(dat, mh_base + 0x08)
    desc_count = _u32(dat, mh_base + 0x0C)
    if desc_ptr == 0 or desc_count == 0:
        raise ValueError("Host map_head has no model descriptors")

    def tree_has_dobj(root_off):
        stack = [root_off]
        visited = set()
        while stack:
            node_off = stack.pop()
            if node_off == 0 or node_off in visited or node_off >= data_block_size:
                continue
            visited.add(node_off)
            if _u32(dat, DATA_START + node_off + _JOBJ_DOBJ):
                return True
            stack.extend(
                value
                for value in (
                    _u32(dat, DATA_START + node_off + _JOBJ_CHILD),
                    _u32(dat, DATA_START + node_off + _JOBJ_NEXT),
                )
                if value
            )
        return False

    def tail_sibling(root_off):
        tail_off = root_off
        visited = set()
        while tail_off and tail_off < data_block_size and tail_off not in visited:
            visited.add(tail_off)
            next_off = _u32(dat, DATA_START + tail_off + _JOBJ_NEXT)
            if not next_off or next_off >= data_block_size:
                break
            tail_off = next_off
        return tail_off

    attach_tail = None
    attach_descriptor_index = None
    attach_descriptor_contract = "scanned_existing_descriptor"
    for desc_index in range(desc_count - 1, -1, -1):
        joint_ptr = _u32(dat, DATA_START + desc_ptr + desc_index * 0x34)
        if joint_ptr and tree_has_dobj(joint_ptr):
            attach_tail = tail_sibling(joint_ptr)
            attach_descriptor_index = desc_index
            break
    preferred_desc_index = neutral_base_visual_descriptor(base_stage_id)
    if preferred_desc_index is not None and 0 <= preferred_desc_index < desc_count:
        joint_ptr = _u32(
            dat,
            DATA_START + desc_ptr + preferred_desc_index * 0x34,
        )
        if joint_ptr and tree_has_dobj(joint_ptr):
            attach_tail = tail_sibling(joint_ptr)
            attach_descriptor_index = preferred_desc_index
            attach_descriptor_contract = "neutral_base_visual_descriptor"
    # Stage-specific code does not necessarily instantiate descriptors appended
    # after the source stage's original map-head array. Add portable visuals as
    # top-level siblings in an existing rendered descriptor instead. Root
    # siblings share no parent transform, so their placement remains portable.
    editor_wrapped = runtime_editor_component_policy(stage_def) is not None
    append_as_descriptor = editor_wrapped or attach_tail is None

    old_relocs = {
        _u32(dat, reloc_table_start + index * 4)
        for index in range(reloc_count)
    }
    new_relocs = set(old_relocs)
    root_extern_string_tables = bytes(dat[root_table_start:])
    append_data = bytearray()

    def alloc(size, align=4):
        while (data_block_size + len(append_data)) % align != 0:
            append_data.append(0)
        out = data_block_size + len(append_data)
        append_data.extend(b"\x00" * size)
        return out

    def local(at_offset):
        out = at_offset - data_block_size
        if out < 0 or out >= len(append_data):
            raise ValueError(f"append write outside source component data at 0x{at_offset:X}")
        return out

    def write_u32(at_offset, value):
        struct.pack_into(">I", append_data, local(at_offset), value & 0xFFFFFFFF)

    def write_u16(at_offset, value):
        struct.pack_into(">H", append_data, local(at_offset), value & 0xFFFF)

    def write_f32(at_offset, value):
        struct.pack_into(">f", append_data, local(at_offset), float(value))

    def write_bytes_at(at_offset, raw):
        start = local(at_offset)
        append_data[start : start + len(raw)] = raw

    def write_ptr(at_offset, target_offset):
        write_u32(at_offset, target_offset)
        new_relocs.add(at_offset)

    def parse_offset(value):
        if isinstance(value, int):
            return value
        return int(str(value), 0)

    buffer_sizes = {}
    for entry in visual_entries:
        source_tag = str(entry["source_path"])
        for usage in entry["source_dobj"].get("bufferUsage", []):
            source_offset = int(usage["buffer_offset"])
            key = (source_tag, source_offset)
            buffer_sizes[key] = max(buffer_sizes.get(key, 0), int(usage["byte_length"]))
    buffer_map = {}
    immutable_vertex_payloads = {}
    immutable_display_payloads = {}
    for (source_tag, source_offset), size in sorted(buffer_sizes.items()):
        source_raw = source_raws[Path(source_tag)]
        payload = bytes(_copy_source_bytes(source_raw, source_offset, size))
        cloned = immutable_vertex_payloads.get(payload)
        if cloned is None:
            cloned = alloc(size, align=0x20)
            write_bytes_at(cloned, payload)
            immutable_vertex_payloads[payload] = cloned
        buffer_map[(source_tag, source_offset)] = cloned

    image_data_map = {}
    immutable_image_payloads = {}
    immutable_tlut_payloads = {}
    image_desc_map = {}
    tlut_data_map = {}
    tlut_desc_map = {}
    lod_map = {}
    tev_map = {}
    pe_map = {}

    def clone_image_desc(source_raw, source_tag, source_image_desc_off):
        key = (source_tag, source_image_desc_off)
        if key in image_desc_map:
            return image_desc_map[key]
        source_image_data_off = _source_u32(source_raw, source_image_desc_off + 0x00)
        data_key = (source_tag, source_image_data_off)
        if data_key not in image_data_map:
            image_size = _exact_image_data_size(source_raw, source_image_desc_off)
            payload = bytes(_copy_source_bytes(source_raw, source_image_data_off, image_size))
            # Catalog components keep independent render state, but immutable
            # GPU image bytes may be shared even across different source DATs.
            image_data_off = immutable_image_payloads.get(payload)
            if image_data_off is None:
                image_data_off = alloc(image_size, align=0x20)
                write_bytes_at(image_data_off, payload)
                immutable_image_payloads[payload] = image_data_off
            image_data_map[data_key] = image_data_off
        image_desc_off = alloc(0x18)
        write_bytes_at(
            image_desc_off,
            _copy_source_bytes(source_raw, source_image_desc_off, 0x18),
        )
        write_ptr(image_desc_off + 0x00, image_data_map[data_key])
        image_desc_map[key] = image_desc_off
        return image_desc_off

    def clone_tlut_desc(source_raw, source_tag, source_tlut_desc_off):
        if not source_tlut_desc_off:
            return 0
        key = (source_tag, source_tlut_desc_off)
        if key in tlut_desc_map:
            return tlut_desc_map[key]
        source_tlut_data_off = _source_u32(source_raw, source_tlut_desc_off + 0x00)
        data_key = (source_tag, source_tlut_data_off)
        if data_key not in tlut_data_map:
            tlut_size = _source_u16(source_raw, source_tlut_desc_off + 0x0C) * 2
            payload = bytes(_copy_source_bytes(source_raw, source_tlut_data_off, tlut_size))
            tlut_data_off = immutable_tlut_payloads.get(payload)
            if tlut_data_off is None:
                tlut_data_off = alloc(tlut_size, align=0x20)
                write_bytes_at(tlut_data_off, payload)
                immutable_tlut_payloads[payload] = tlut_data_off
            tlut_data_map[data_key] = tlut_data_off
        tlut_desc_off = alloc(0x10)
        write_bytes_at(
            tlut_desc_off,
            _copy_source_bytes(source_raw, source_tlut_desc_off, 0x10),
        )
        write_ptr(tlut_desc_off + 0x00, tlut_data_map[data_key])
        tlut_desc_map[key] = tlut_desc_off
        return tlut_desc_off

    def clone_fixed_desc(source_raw, source_tag, source_off, size, cache):
        if not source_off:
            return 0
        key = (source_tag, source_off)
        if key not in cache:
            clone_off = alloc(size)
            write_bytes_at(clone_off, _copy_source_bytes(source_raw, source_off, size))
            cache[key] = clone_off
        return cache[key]

    def clone_tobj_chain(source_raw, source_tag, source_tobj_off):
        source_offsets = []
        seen = set()
        while source_tobj_off and source_tobj_off not in seen:
            seen.add(source_tobj_off)
            source_offsets.append(source_tobj_off)
            source_tobj_off = _source_u32(source_raw, source_tobj_off + 0x04)
        clones = []
        for current in source_offsets:
            clone = alloc(0x5C)
            write_bytes_at(clone, _copy_source_bytes(source_raw, current, 0x5C))
            write_u32(clone + 0x00, 0)
            write_u32(clone + 0x04, 0)
            image_desc = _source_u32(source_raw, current + 0x4C)
            tlut_desc = _source_u32(source_raw, current + 0x50)
            lod_desc = _source_u32(source_raw, current + 0x54)
            tev_desc = _source_u32(source_raw, current + 0x58)
            if image_desc:
                write_ptr(clone + 0x4C, clone_image_desc(source_raw, source_tag, image_desc))
            else:
                write_u32(clone + 0x4C, 0)
            if tlut_desc:
                write_ptr(clone + 0x50, clone_tlut_desc(source_raw, source_tag, tlut_desc))
            else:
                write_u32(clone + 0x50, 0)
            if lod_desc:
                write_ptr(
                    clone + 0x54,
                    clone_fixed_desc(source_raw, source_tag, lod_desc, 0x14, lod_map),
                )
            else:
                write_u32(clone + 0x54, 0)
            if tev_desc:
                write_ptr(
                    clone + 0x58,
                    clone_fixed_desc(source_raw, source_tag, tev_desc, 0x20, tev_map),
                )
            else:
                write_u32(clone + 0x58, 0)
            clones.append(clone)
        for index in range(len(clones) - 1):
            write_ptr(clones[index] + 0x04, clones[index + 1])
        return clones[0] if clones else 0

    def clone_mobj(source_raw, source_tag, source_mobj_off):
        if not source_mobj_off:
            return 0
        source_tobj_off = _source_u32(source_raw, source_mobj_off + 0x08)
        source_material_off = _source_u32(source_raw, source_mobj_off + 0x0C)
        source_pe_off = _source_u32(source_raw, source_mobj_off + 0x14)
        material_off = 0
        if source_material_off:
            material_off = alloc(0x14)
            write_bytes_at(
                material_off,
                _copy_source_bytes(source_raw, source_material_off, 0x14),
            )
        mobj_off = alloc(0x18)
        write_bytes_at(mobj_off, _copy_source_bytes(source_raw, source_mobj_off, 0x18))
        write_u32(mobj_off + 0x00, 0)
        if source_tobj_off:
            write_ptr(mobj_off + 0x08, clone_tobj_chain(source_raw, source_tag, source_tobj_off))
        else:
            write_u32(mobj_off + 0x08, 0)
        if material_off:
            write_ptr(mobj_off + 0x0C, material_off)
        else:
            write_u32(mobj_off + 0x0C, 0)
        write_u32(mobj_off + 0x10, 0)
        if source_pe_off:
            write_ptr(
                mobj_off + 0x14,
                clone_fixed_desc(source_raw, source_tag, source_pe_off, 0x0C, pe_map),
            )
        else:
            write_u32(mobj_off + 0x14, 0)
        return mobj_off

    def clone_vdl(source_raw, source_tag, source_vdl_off):
        entries_meta = []
        for index in range(24):
            entry_off = source_vdl_off + index * 0x18
            attr = _source_u32(source_raw, entry_off)
            entries_meta.append((entry_off, attr, _source_u32(source_raw, entry_off + 0x14)))
            if attr == 0xFF:
                break
        if not entries_meta or entries_meta[-1][1] != 0xFF:
            raise ValueError(f"Source VDL 0x{source_vdl_off:X} is not terminated")
        vdl_size = len(entries_meta) * 0x18
        vdl_off = alloc(vdl_size)
        write_bytes_at(vdl_off, _copy_source_bytes(source_raw, source_vdl_off, vdl_size))
        for index, (_entry_off, _attr, source_buffer_off) in enumerate(entries_meta):
            pointer_off = vdl_off + index * 0x18 + 0x14
            if not source_buffer_off:
                write_u32(pointer_off, 0)
                continue
            key = (source_tag, source_buffer_off)
            if key not in buffer_map:
                raise ValueError(
                    f"Source component VDL 0x{source_vdl_off:X} references un-inventoried buffer 0x{source_buffer_off:X}"
                )
            write_ptr(pointer_off, buffer_map[key])
        return vdl_off

    def clone_source_pobj(entry):
        source_path = entry["source_path"]
        source_tag = str(source_path)
        source_raw = source_raws[source_path]
        source_dobj = entry["source_dobj"]
        source_dobj_off = parse_offset(source_dobj["dobjOffset"])
        source_pobj_off = parse_offset(source_dobj["pobjOffset"])
        flags = _source_u16(source_raw, source_pobj_off + 0x0C)
        union_off = _source_u32(source_raw, source_pobj_off + 0x14)
        if flags & 0x3000 or union_off:
            raise ValueError(
                f"Source component PObj 0x{source_pobj_off:X} uses unsupported skin/envelope/shape data"
            )
        source_vdl_off = _source_u32(source_raw, source_pobj_off + 0x08)
        source_display_off = _source_u32(source_raw, source_pobj_off + 0x10)
        source_display_blocks = _source_u16(source_raw, source_pobj_off + 0x0E)
        display_data = _filter_source_display_list(
            source_raw,
            source_vdl_off=source_vdl_off,
            source_display_off=source_display_off,
            source_display_blocks=source_display_blocks,
            owned_position_indices=source_dobj.get("ownedPositionIndices"),
            owned_position_triangles=source_dobj.get("ownedPositionTriangles"),
        )
        if display_data.rstrip(b"\x00") == b"":
            raise ValueError("Source component mesh ownership selected no geometry")
        display_blocks = len(display_data) // DAT_ALIGNMENT
        display_off = immutable_display_payloads.get(display_data)
        if display_off is None:
            display_off = alloc(len(display_data), align=DAT_ALIGNMENT)
            write_bytes_at(display_off, display_data)
            immutable_display_payloads[display_data] = display_off
        pobj_off = alloc(0x18)
        write_bytes_at(pobj_off, _copy_source_bytes(source_raw, source_pobj_off, 0x18))
        write_u32(pobj_off + 0x00, 0)
        write_u32(pobj_off + 0x04, 0)
        write_ptr(pobj_off + 0x08, clone_vdl(source_raw, source_tag, source_vdl_off))
        write_u16(pobj_off + 0x0E, display_blocks)
        write_ptr(pobj_off + 0x10, display_off)
        write_u32(pobj_off + 0x14, 0)

        dobj_off = alloc(0x10)
        write_bytes_at(dobj_off, _copy_source_bytes(source_raw, source_dobj_off, 0x10))
        write_u32(dobj_off + 0x00, 0)
        write_u32(dobj_off + 0x04, 0)
        source_mobj_off = _source_u32(source_raw, source_dobj_off + 0x08)
        if source_mobj_off:
            write_ptr(dobj_off + 0x08, clone_mobj(source_raw, source_tag, source_mobj_off))
        else:
            write_u32(dobj_off + 0x08, 0)
        write_ptr(dobj_off + 0x0C, pobj_off)
        return dobj_off

    parent_cache = {}

    def source_parent_map(source_path):
        if source_path in parent_cache:
            return parent_cache[source_path]
        source_raw = source_raws[source_path]
        source_data_size = _u32(source_raw, 0x04)
        source_reloc_count = _u32(source_raw, 0x08)
        source_root_count = _u32(source_raw, 0x0C)
        source_extern_count = _u32(source_raw, 0x10)
        source_root_start = DATA_START + source_data_size + source_reloc_count * 4
        source_extern_start = source_root_start + source_root_count * 8
        source_strings = source_extern_start + source_extern_count * 8
        source_mh = _find_map_head(
            source_raw,
            source_root_start,
            source_root_count,
            source_strings,
        )
        if source_mh is None:
            raise ValueError(f"Source DAT has no map_head: {source_path}")
        source_desc_ptr = _source_u32(source_raw, source_mh + 0x08)
        source_desc_count = _source_u32(source_raw, source_mh + 0x0C)
        parents = {}
        roots = []

        def visit(node_off, parent_off):
            seen = set()
            while node_off and node_off not in seen and node_off < source_data_size:
                seen.add(node_off)
                parents.setdefault(node_off, parent_off)
                child = _source_u32(source_raw, node_off + _JOBJ_CHILD)
                if child:
                    visit(child, node_off)
                node_off = _source_u32(source_raw, node_off + _JOBJ_NEXT)

        for desc_index in range(source_desc_count):
            root = _source_u32(source_raw, source_desc_ptr + desc_index * 0x34)
            if root:
                roots.append(root)
                visit(root, None)
        # Portable stage actors can own an item model rather than a map model.
        # The curated selector names its exact root; never guess an ancestor
        # from a mesh pointer or pull in the source item's callbacks.
        for entry in visual_entries:
            if entry["source_path"] != source_path:
                continue
            item_root = entry["source_dobj"].get("jointRoot")
            if item_root is None:
                continue
            item_root = parse_offset(item_root)
            if not 0 < item_root < source_data_size - 0x40:
                raise ValueError("Portable actor root is outside its source archive")
            if item_root not in roots:
                roots.append(item_root)
                visit(item_root, None)
        parent_cache[source_path] = (parents, roots)
        return parents, roots

    def clone_source_jobj_path(entry, dobj_off, previous, child_tails, dobj_tails):
        source_path = entry["source_path"]
        source_raw = source_raws[source_path]
        source_jobj_off = parse_offset(entry["source_dobj"]["jobjOffset"])
        parents, _roots = source_parent_map(source_path)
        if source_jobj_off not in parents:
            raise ValueError(f"Source JObj 0x{source_jobj_off:X} is not in map_head")
        path = []
        cursor = source_jobj_off
        while cursor is not None:
            path.append(cursor)
            cursor = parents.get(cursor)
        path.reverse()
        common = 0
        clones = []
        if previous is not None and previous[0] == source_path:
            previous_path, previous_clones = previous[1:]
            for before, after in zip(previous_path, path):
                if before != after:
                    break
                common += 1
            # Rendering visits a node's DObjs before its children. Attaching a
            # later selector to an earlier ancestor would move it ahead of its
            # preceding child, so start another path in that case.
            if common == len(path) and len(path) < len(previous_path):
                common = 0
            clones = previous_clones[:common]
        for source_node in path[common:]:
            clone = alloc(0x40)
            write_bytes_at(clone, _copy_source_bytes(source_raw, source_node, 0x40))
            write_u32(clone + 0x00, 0)
            write_u32(clone + _JOBJ_CHILD, 0)
            write_u32(clone + _JOBJ_NEXT, 0)
            write_u32(clone + _JOBJ_DOBJ, 0)
            write_u32(clone + 0x38, 0)
            write_u32(clone + 0x3C, 0)
            if clones:
                parent = clones[-1]
                tail = child_tails.get(parent)
                write_ptr((tail + _JOBJ_NEXT) if tail else (parent + _JOBJ_CHILD), clone)
                child_tails[parent] = clone
                write_u32(parent + _JOBJ_FLAGS,
                          _source_u32(source_raw, path[len(clones) - 1] + _JOBJ_FLAGS)
                          | _JOBJ_ROOT_MASK)
            clones.append(clone)
        # Each source pose remains untouched and sourceTransform is subtracted
        # once by the component-local frame. Only consecutive paths may share
        # ancestry; component instances and their mutable render state do not.
        leaf = clones[-1]
        dobj_tail = dobj_tails.get(leaf)
        write_ptr((dobj_tail + 0x04) if dobj_tail else (leaf + _JOBJ_DOBJ), dobj_off)
        dobj_tails[leaf] = dobj_off
        return clones[0], (source_path, path, clones), common != 0

    def reset_wrapper(wrapper):
        write_u32(wrapper + 0x00, 0)
        write_u32(
            wrapper + _JOBJ_FLAGS,
            _u32(append_data, local(wrapper + _JOBJ_FLAGS)) | _JOBJ_ROOT_MASK,
        )
        write_u32(wrapper + _JOBJ_CHILD, 0)
        write_u32(wrapper + _JOBJ_NEXT, 0)
        write_u32(wrapper + _JOBJ_DOBJ, 0)
        write_u32(wrapper + 0x38, 0)
        write_u32(wrapper + 0x3C, 0)
        for offset in (0x14, 0x18, 0x1C):
            write_f32(wrapper + offset, 0.0)
        for offset in (0x20, 0x24, 0x28):
            write_f32(wrapper + offset, 1.0)
        for offset in (0x2C, 0x30, 0x34):
            write_f32(wrapper + offset, 0.0)

    entries_by_block = {}
    for entry in entries:
        entries_by_block.setdefault(entry["block_index"], []).append(entry)

    wrapper_roots = []
    wrapper_locator_inputs = []
    for block_index, component_entries in entries_by_block.items():
        entry = component_entries[0]
        source_visual = entry["visual"].get("sourceTransform", {})
        block = entry["block"]
        source_x = float(source_visual.get("x", block.get("x", 0.0)) or 0.0)
        source_y = float(source_visual.get("y", block.get("y", 0.0)) or 0.0)
        source_width = float(source_visual.get("width", block.get("width", 1.0)) or 1.0)
        source_height = float(source_visual.get("height", block.get("height", 1.0)) or 1.0)
        source_rotation = float(source_visual.get("rotation", 0.0) or 0.0)
        target_x = float(block.get("x", source_x) or 0.0)
        target_y = float(block.get("y", source_y) or 0.0)
        target_width = float(block.get("width", source_width) or source_width)
        target_height = float(block.get("height", source_height) or source_height)
        target_rotation = float(block.get("rotation", source_rotation) or 0.0)
        source_landable_bind = entry["visual"].get("sourceLandableBind")
        source_contact_z = 0.0
        target_contact_z = float(
            block.get("visualZ", stage_def.get("visualZ", 0.0)) or 0.0
        )
        if isinstance(source_landable_bind, dict):
            try:
                source_contact_z = float(source_landable_bind["sourceContactZ"])
                target_contact_z += float(
                    source_landable_bind.get("targetContactZ", 0.0)
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    "Source component has an invalid sourceLandableBind"
                ) from exc
        template_source = parse_offset(entry["source_dobj"]["jobjOffset"])
        template = _source_joint(entry["source_path"], template_source)
        outer = alloc(0x40)
        write_bytes_at(outer, template)
        reset_wrapper(outer)
        write_f32(outer + 0x1C, math.radians(target_rotation - source_rotation))
        write_f32(outer + 0x20, target_width / source_width if abs(source_width) > 1e-6 else 1.0)
        write_f32(outer + 0x24, target_height / source_height if abs(source_height) > 1e-6 else 1.0)
        write_f32(outer + _JOBJ_TX, target_x)
        write_f32(outer + 0x30, target_y)
        write_f32(outer + _JOBJ_TZ, target_contact_z - source_contact_z)

        if stage_def.get("_externalRuntimeEditorPalette") and block.get("_runtimeEditorPalette"):
            wrapper_roots.append(outer)
            wrapper_locator_inputs.append({
                "block_index": block_index,
                "component_id": str(entry["component"].get("instanceId") or entry["component"].get("definitionId")),
                "selector_count": len(component_entries),
                "jobj_offset": outer,
            })
            continue

        # One local visual root owns the whole component. Lazy loading and
        # instance clones attach this root without dropping later mesh paths.
        inner = alloc(0x40)
        write_bytes_at(inner, template)
        reset_wrapper(inner)
        write_f32(inner + _JOBJ_TX, -source_x)
        write_f32(inner + 0x30, -source_y)
        write_ptr(outer + _JOBJ_CHILD, inner)

        # Reuse only the matching prefix of adjacent source paths, preserving
        # selector draw order, complete bind poses, and component ownership.
        path_roots = []
        previous_path = None
        child_tails = {}
        dobj_tails = {}
        for selector_entry in component_entries:
            dobj_off = clone_source_pobj(selector_entry)
            path_root, previous_path, reused = clone_source_jobj_path(
                selector_entry, dobj_off, previous_path, child_tails, dobj_tails,
            )
            if not reused:
                path_roots.append(path_root)
        for index in range(len(path_roots) - 1):
            write_ptr(path_roots[index] + _JOBJ_NEXT, path_roots[index + 1])
        write_ptr(inner + _JOBJ_CHILD, path_roots[0])
        wrapper_roots.append(outer)
        wrapper_locator_inputs.append(
            {
                "block_index": block_index,
                "component_id": str(
                    entry["component"].get("instanceId")
                    or entry["component"].get("definitionId")
                    or block.get("id")
                    or f"block-{entry['block_index']}"
                ),
                "selector_count": len(component_entries),
                "jobj_offset": outer,
            }
        )

    for index in range(len(wrapper_roots) - 1):
        write_ptr(wrapper_roots[index] + _JOBJ_NEXT, wrapper_roots[index + 1])
    if append_as_descriptor:
        descriptor_root = alloc(0x40)
        write_bytes_at(
            descriptor_root,
            _source_joint(entries[0]["source_path"], parse_offset(entries[0]["source_dobj"]["jobjOffset"])),
        )
        reset_wrapper(descriptor_root)
        write_ptr(descriptor_root + _JOBJ_CHILD, wrapper_roots[0])
        new_desc_ptr = alloc((desc_count + 1) * 0x34)
        old_desc_size = desc_count * 0x34
        write_bytes_at(
            new_desc_ptr,
            dat[DATA_START + desc_ptr : DATA_START + desc_ptr + old_desc_size],
        )
        for reloc_off in old_relocs:
            if desc_ptr <= reloc_off < desc_ptr + old_desc_size:
                new_relocs.add(new_desc_ptr + (reloc_off - desc_ptr))
        custom_desc = new_desc_ptr + old_desc_size
        write_ptr(custom_desc + 0x00, descriptor_root)
        struct.pack_into(">I", dat, DATA_START + mh_off + 0x08, new_desc_ptr)
        struct.pack_into(">I", dat, DATA_START + mh_off + 0x0C, desc_count + 1)
        new_relocs.add(mh_off + 0x08)
        attach_info = f"model descriptor {desc_count}"
    else:
        struct.pack_into(
            ">I",
            dat,
            DATA_START + attach_tail + _JOBJ_NEXT,
            wrapper_roots[0],
        )
        new_relocs.add(attach_tail + _JOBJ_NEXT)
        attach_info = f"JObj 0x{attach_tail:08X}"

    _pad_bytearray(append_data)
    old_data = bytes(dat[DATA_START : DATA_START + data_block_size])
    sorted_relocs = sorted(new_relocs)
    reloc_bytes = b"".join(struct.pack(">I", item) for item in sorted_relocs)
    new_dat = bytearray(dat[:DATA_START])
    new_dat += old_data
    new_dat += append_data
    new_dat += reloc_bytes
    new_dat += root_extern_string_tables
    _pad_bytearray(new_dat)
    struct.pack_into(">I", new_dat, 0x00, len(new_dat))
    struct.pack_into(">I", new_dat, 0x04, data_block_size + len(append_data))
    struct.pack_into(">I", new_dat, 0x08, len(sorted_relocs))

    if binding_report is not None or runtime_locators is not None:
        final_descriptor_index = (
            desc_count if append_as_descriptor else attach_descriptor_index
        )
        if final_descriptor_index is None:
            raise ValueError("Source component wrapper has no model descriptor")
        final_desc_ptr = _u32(new_dat, DATA_START + mh_off + 0x08)
        final_joint_ptr = _u32(
            new_dat,
            DATA_START + final_desc_ptr + final_descriptor_index * 0x34,
        )
        runtime_order = _walk_runtime_jobj_preorder(
            new_dat, final_joint_ptr, max_nodes=_u32(new_dat, 0x04) // 0x40
        )
        root_siblings = []
        root_cursor = final_joint_ptr
        while (
            root_cursor
            and root_cursor < _u32(new_dat, 0x04)
            and root_cursor not in root_siblings
        ):
            root_siblings.append(root_cursor)
            root_cursor = _u32(
                new_dat,
                DATA_START + root_cursor + _JOBJ_NEXT,
            )
        for locator_input in wrapper_locator_inputs:
            wrapper_offset = locator_input["jobj_offset"]
            try:
                runtime_preorder_index = runtime_order.index(wrapper_offset)
                root_sibling_index = (
                    wrapper_roots.index(wrapper_offset)
                    if append_as_descriptor else root_siblings.index(wrapper_offset)
                )
            except ValueError as exc:
                raise ValueError(
                    "Source component wrapper is not reachable from its "
                    "runtime model descriptor"
                ) from exc
            locator = {
                **locator_input,
                "model_descriptor_index": final_descriptor_index,
                "runtime_map_id": final_descriptor_index,
                "runtime_preorder_index": runtime_preorder_index,
                "root_sibling_index": root_sibling_index,
                "runtime_owned_descriptor": (
                    not append_as_descriptor
                    and attach_descriptor_contract
                    == "neutral_base_visual_descriptor"
                ),
                "host_descriptor_contract": attach_descriptor_contract,
                "attachment": (
                    "existing_model_descriptor_root_sibling"
                    if not append_as_descriptor
                    else "appended_model_descriptor_root"
                ),
            }
            if runtime_locators is not None:
                runtime_locators.append(locator)
            if binding_report is not None:
                block_index = locator_input["block_index"]
                binding_report.append(
                    {
                        "block_index": block_index,
                        "map_id": final_descriptor_index,
                        "child_index": (
                            RUNTIME_EDITOR_DIRECT_CHILD_FLAG | root_sibling_index
                            if editor_wrapped else runtime_preorder_index
                        ),
                        "wrapper_offset": wrapper_offset,
                        "source_pobj_count": len(entries_by_block[block_index]),
                    }
                )
    print(
        f"  Appended source component visuals: {len(entries)} PObjs in "
        f"{len(wrapper_roots)} component wrapper(s) from "
        f"{len(source_raws)} DAT(s), {len(append_data)} bytes at {attach_info}"
    )
    return new_dat, len(entries)


def append_imported_source_visuals(
    dat,
    stage_def,
    source_dat_path,
    base_stage_id=None,
    binding_report=None,
    runtime_locators=None,
):
    """Dispatch legacy Hyrule clusters and generic source-DObj components."""

    imported = stage_def.get("importedStage")
    asset_id = str(imported.get("assetId") or imported.get("id") or "") if isinstance(imported, dict) else ""
    total = 0
    result = bytearray(dat)
    environment = stage_def.get("environment") or {}
    source_environment = environment.get("sourceVisualEnvironment") or {}
    replace_host = source_environment.get(
        "replaceHostVisuals", (imported or {}).get("replaceHostVisuals", True)
    )
    if (
        # A terrain-only import can intentionally keep its host's backdrop.
        # Full imported scenes declare their source environment; an explicit
        # replacement request also remains supported for authored imports.
        (source_environment or
         (isinstance(imported, dict) and imported.get("replaceHostVisuals") is True))
        and replace_host is not False
        and normalize_stage_id(base_stage_id or stage_def.get("baseStage")) == "battlefield"
    ):
        result = _detach_battlefield_environment_visuals(result)
    if asset_id == "akaneia_hyrule64":
        result, count = append_hyrule64_source_visuals(
            result,
            stage_def,
            source_dat_path,
            base_stage_id=base_stage_id,
        )
        total += count
    result, count = append_source_stage_component_visuals(
        result,
        stage_def,
        source_dat_path,
        base_stage_id=base_stage_id,
        binding_report=binding_report,
        runtime_locators=runtime_locators,
    )
    return result, total + count

# JObj data offsets for Battlefield's visual model tree (model descriptor 6).
# These are data-block-relative offsets of each JObj struct.
_VISUAL_MAIN_BODY_JOBJ   = 0x1A3E8   # main stage body (pos 0,-20,0)
_VISUAL_MAIN_BODY2_JOBJ  = 0x1A668   # secondary main stage piece (same pos)
_VISUAL_COLUMN_JOBJ      = 0x1A6A8   # center column/pillar
_VISUAL_PLAT_LEFT_JOBJ   = 0x1A6E8   # left floating platform
_VISUAL_PLAT_RIGHT_JOBJ  = 0x1A728   # right floating platform
_VISUAL_PLAT_TOP_JOBJ    = 0x1A768   # top floating platform

_VISUAL_CRYSTAL_JOBJ     = 0x1A628   # crystal/bottom piece (child of main body)
_VISUAL_DECOR1_JOBJ      = 0x1A428   # decoration child 1 (scale 0.8)
_VISUAL_DECOR2_JOBJ      = 0x1A4A8   # decoration child 2 (scale 0.8)

_VISUAL_PLAT_JOBJS = [
    _VISUAL_PLAT_LEFT_JOBJ,    # slot 0: left platform
    _VISUAL_PLAT_RIGHT_JOBJ,   # slot 1: right platform
    _VISUAL_PLAT_TOP_JOBJ,     # slot 2: top platform
    _VISUAL_COLUMN_JOBJ,       # slot 3: repurposed center column
    _VISUAL_CRYSTAL_JOBJ,      # slot 4: repurposed crystal piece
    _VISUAL_DECOR1_JOBJ,       # slot 5: repurposed decoration 1
]

# Original Battlefield dimensions for scale calculations
_ORIG_MAIN_WIDTH = 171.0   # main platform total width (x=-85.5 to x=85.5)
_ORIG_PLAT_WIDTH = 47.0    # floating platform width (each is 47 units)
_ORIG_MAIN_Y_OFFSET = -20.0  # main body JObj ty offset from floor surface

# JObj struct field offsets within the struct (0x40 bytes total)
_JOBJ_SX = 0x20
_JOBJ_SY = 0x24
_JOBJ_SZ = 0x28

_NATIVE_BATTLEFIELD_VISUAL_SLOT_TARGETS = {
    "left": {
        "jobj_off": _VISUAL_PLAT_LEFT_JOBJ,
        "default_dobj_off": 0x18F18,
        "default_tx": -48.500003814697266,
        "default_ty": 34.0,
        "default_tz": 0.0,
        "mobj_region": (0x8514, 0x8A0C),
        "dobj_region": (0x18E60, 0x19580),
    },
    "right": {
        "jobj_off": _VISUAL_PLAT_RIGHT_JOBJ,
        "default_dobj_off": 0x19638,
        "default_tx": 48.5,
        "default_ty": 34.0,
        "default_tz": 0.0,
        "mobj_region": (0x8A0C, 0x8E94),
        "dobj_region": (0x19580, 0x19CA0),
    },
    "top": {
        "jobj_off": _VISUAL_PLAT_TOP_JOBJ,
        "default_dobj_off": 0x19D58,
        "default_tx": 0.0,
        "default_ty": 68.0,
        "default_tz": 0.0,
        "mobj_region": (0x8E94, 0x9354),
        "dobj_region": (0x19CA0, 0x1A3A8),
    },
}


def _write_jobj_leaf_transform(dat, jobj_off, *, dobj_off, tx, ty, tz):
    """Write the key fields for one of Battlefield's platform leaf JObjs."""
    file_off = DATA_START + jobj_off
    struct.pack_into(">I", dat, file_off + 0x10, dobj_off)
    struct.pack_into(">f", dat, file_off + _JOBJ_SX, 1.0)
    struct.pack_into(">f", dat, file_off + _JOBJ_SY, 1.0)
    struct.pack_into(">f", dat, file_off + _JOBJ_SZ, 1.0)
    struct.pack_into(">f", dat, file_off + _JOBJ_TX, float(tx))
    struct.pack_into(">f", dat, file_off + _JOBJ_TY, float(ty))
    struct.pack_into(">f", dat, file_off + _JOBJ_TZ, float(tz))


def _native_battlefield_slot_surface(slot):
    """Return the intended Battlefield platform surface center for a slot."""
    target = _NATIVE_BATTLEFIELD_VISUAL_SLOT_TARGETS[slot]
    return (float(target["default_tx"]), float(target["default_ty"]))


def _aligned_native_piece_transform(slot, source, source_raw):
    """Align a source piece's collision surface onto Battlefield's slot surface."""
    source_jobj_off = source["jobj_off"]
    source_tx = _f32(source_raw, DATA_START + source_jobj_off + _JOBJ_TX)
    source_ty = _f32(source_raw, DATA_START + source_jobj_off + _JOBJ_TY)

    source_center_x = (source["line_left"] + source["line_right"]) / 2.0
    target_center_x, target_y = _native_battlefield_slot_surface(slot)
    target_tz = float(_NATIVE_BATTLEFIELD_VISUAL_SLOT_TARGETS[slot]["default_tz"])

    return {
        "tx": target_center_x + (source_tx - source_center_x),
        "ty": target_y + (source_ty - source["line_y"]),
        "tz": target_tz,
    }


def _restore_native_battlefield_slot(dat, slot):
    target = _NATIVE_BATTLEFIELD_VISUAL_SLOT_TARGETS[slot]
    _write_jobj_leaf_transform(
        dat,
        target["jobj_off"],
        dobj_off=target["default_dobj_off"],
        tx=target["default_tx"],
        ty=target["default_ty"],
        tz=target["default_tz"],
    )


def _hide_native_battlefield_slot(dat, slot):
    target = _NATIVE_BATTLEFIELD_VISUAL_SLOT_TARGETS[slot]
    _write_jobj_leaf_transform(
        dat,
        target["jobj_off"],
        dobj_off=target["default_dobj_off"],
        tx=0.0,
        ty=-5000.0,
        tz=0.0,
    )


def _rewrite_relocation_table(dat, new_relocs):
    """Rewrite the DAT relocation table while keeping its original size."""
    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    reloc_table_start = DATA_START + data_block_size

    sorted_relocs = sorted(set(new_relocs))
    if len(sorted_relocs) > reloc_count:
        raise ValueError(
            f"New relocation table ({len(sorted_relocs)} entries) exceeds "
            f"the original capacity ({reloc_count})"
        )

    for index, reloc_off in enumerate(sorted_relocs):
        struct.pack_into(">I", dat, reloc_table_start + index * 4, reloc_off)

    pad_value = sorted_relocs[-1] if sorted_relocs else 0
    for index in range(len(sorted_relocs), reloc_count):
        struct.pack_into(">I", dat, reloc_table_start + index * 4, pad_value)

    struct.pack_into(">I", dat, 0x08, reloc_count)


def patch_native_battlefield_visuals(dat, stage_def, blocks_dir):
    """Patch Battlefield to use exact source platforms instead of box geometry."""
    plan = get_native_battlefield_plan(stage_def)
    if plan is None:
        return 0

    needed_sources = {}
    for slot_entry in plan["slots"].values():
        if slot_entry is None:
            continue
        canonical = slot_entry["canonical_type"]
        if canonical.startswith("battlefield_"):
            continue
        shared, _ = _native_exact_platform_source(canonical)
        if shared is None:
            raise ValueError(f"Unsupported exact source piece: {canonical}")
        needed_sources[shared["dat_filename"]] = shared

    source_raws = {}
    if needed_sources:
        if not blocks_dir:
            raise ValueError("Exact platform swaps require blocks_dir")
        for dat_filename in needed_sources:
            source_path = os.path.join(blocks_dir, dat_filename)
            if not os.path.isfile(source_path):
                raise ValueError(f"Missing source DAT for exact platform swap: {source_path}")
            with open(source_path, "rb") as f:
                source_raws[dat_filename] = f.read()

    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    reloc_table_start = DATA_START + data_block_size
    new_relocs = {
        _u32(dat, reloc_table_start + index * 4)
        for index in range(reloc_count)
    }

    patched_slots = 0

    def remove_region_relocs(start_off, end_off):
        for reloc_off in list(new_relocs):
            if start_off <= reloc_off < end_off:
                new_relocs.remove(reloc_off)

    def zero_region(start_off, end_off):
        dat[DATA_START + start_off : DATA_START + end_off] = b"\x00" * (end_off - start_off)

    def write_u32(at_off, value):
        struct.pack_into(">I", dat, DATA_START + at_off, value & 0xFFFFFFFF)

    def write_ptr(at_off, target_off):
        struct.pack_into(">I", dat, DATA_START + at_off, target_off)
        new_relocs.add(at_off)

    def write_bytes(dst_off, raw):
        dat[DATA_START + dst_off : DATA_START + dst_off + len(raw)] = raw

    def alloc_region(region):
        start_off, end_off = region
        cursor = start_off

        def alloc(size, align=4):
            nonlocal cursor
            while cursor % align != 0:
                cursor += 1
            out = cursor
            cursor += size
            if cursor > end_off:
                raise ValueError(
                    f"Exact platform data overflow in region 0x{start_off:X}-0x{end_off:X}"
                )
            return out

        return alloc

    def copy_source_bytes(source_raw, src_off, size, dst_off):
        start = DATA_START + src_off
        write_bytes(dst_off, source_raw[start : start + size])

    def source_u16(source_raw, data_off):
        return struct.unpack_from(">H", source_raw, DATA_START + data_off)[0]

    def source_u32(source_raw, data_off):
        return _u32(source_raw, DATA_START + data_off)

    def image_data_size(source_raw, image_desc_off):
        width = source_u16(source_raw, image_desc_off + 0x04)
        height = source_u16(source_raw, image_desc_off + 0x06)
        image_format = source_u32(source_raw, image_desc_off + 0x08)
        if image_format == 8:  # CI4
            return (width * height) // 2
        if image_format == 9:  # CI8
            return width * height
        if image_format == 14:  # CMPR
            return (width * height) // 2
        raise ValueError(
            f"Unsupported exact platform image format 0x{image_format:X} at 0x{image_desc_off:X}"
        )

    def clone_platform_chain(source_raw, shared, source, alloc_m, alloc_d):
        buffer_map = {}
        for source_buffer_off, meta in shared.get("buffers", {}).items():
            cloned_off = alloc_d(meta["size"], align=meta.get("align", 4))
            copy_source_bytes(source_raw, source_buffer_off, meta["size"], cloned_off)
            buffer_map[source_buffer_off] = cloned_off

        vdl_map = {}
        image_data_map = {}
        image_desc_map = {}
        tlut_data_map = {}
        tlut_desc_map = {}
        new_dobjs = []

        source_dobj_off = source_u32(source_raw, source["jobj_off"] + 0x10)
        seen_dobjs = set()
        while source_dobj_off and source_dobj_off not in seen_dobjs:
            seen_dobjs.add(source_dobj_off)

            source_pobj_off = source_u32(source_raw, source_dobj_off + 0x0C)
            source_mobj_off = source_u32(source_raw, source_dobj_off + 0x08)

            ndisp = source_u16(source_raw, source_pobj_off + 0x0E)
            source_dl_off = source_u32(source_raw, source_pobj_off + 0x10)
            dl_size = ndisp * 0x20
            display_off = alloc_d(dl_size, align=0x20)
            copy_source_bytes(source_raw, source_dl_off, dl_size, display_off)

            source_vdl_off = source_u32(source_raw, source_pobj_off + 0x08)
            if source_vdl_off not in vdl_map:
                vdl_size = shared["vtxdesc_defs"].get(source_vdl_off)
                if vdl_size is None:
                    raise ValueError(
                        f"Unsupported exact platform VDL 0x{source_vdl_off:X} for exact clone"
                    )
                vdl_off = alloc_d(vdl_size)
                copy_source_bytes(source_raw, source_vdl_off, vdl_size, vdl_off)
                for entry_off in range(0, vdl_size, 0x18):
                    attr = source_u32(source_raw, source_vdl_off + entry_off + 0x00)
                    ptr_value = source_u32(source_raw, source_vdl_off + entry_off + 0x14)
                    if ptr_value == 0:
                        write_u32(vdl_off + entry_off + 0x14, 0)
                    elif ptr_value in buffer_map:
                        write_ptr(vdl_off + entry_off + 0x14, buffer_map[ptr_value])
                    else:
                        raise ValueError(
                            f"Unsupported exact platform VDL pointer 0x{ptr_value:X} at 0x{source_vdl_off + entry_off:X}"
                        )
                    if attr == 0xFF:
                        break
                vdl_map[source_vdl_off] = vdl_off

            source_tobj_off = source_u32(source_raw, source_mobj_off + 0x08)
            source_material_off = source_u32(source_raw, source_mobj_off + 0x0C)

            source_image_desc_off = source_u32(source_raw, source_tobj_off + 0x4C)
            if source_image_desc_off not in image_desc_map:
                source_image_data_off = source_u32(source_raw, source_image_desc_off + 0x00)
                if source_image_data_off not in image_data_map:
                    img_size = image_data_size(source_raw, source_image_desc_off)
                    image_data_off = alloc_m(img_size, align=0x20)
                    copy_source_bytes(source_raw, source_image_data_off, img_size, image_data_off)
                    image_data_map[source_image_data_off] = image_data_off
                image_desc_off = alloc_d(0x18)
                copy_source_bytes(source_raw, source_image_desc_off, 0x18, image_desc_off)
                write_ptr(image_desc_off + 0x00, image_data_map[source_image_data_off])
                image_desc_map[source_image_desc_off] = image_desc_off

            source_tlut_desc_off = source_u32(source_raw, source_tobj_off + 0x50)
            tlut_desc_off = 0
            if source_tlut_desc_off:
                if source_tlut_desc_off not in tlut_desc_map:
                    source_tlut_data_off = source_u32(source_raw, source_tlut_desc_off + 0x00)
                    tlut_size = source_u16(source_raw, source_tlut_desc_off + 0x0C) * 2
                    if source_tlut_data_off not in tlut_data_map:
                        tlut_data_off = alloc_m(tlut_size, align=0x20)
                        copy_source_bytes(source_raw, source_tlut_data_off, tlut_size, tlut_data_off)
                        tlut_data_map[source_tlut_data_off] = tlut_data_off
                    tlut_desc_clone_off = alloc_d(0x10)
                    copy_source_bytes(source_raw, source_tlut_desc_off, 0x10, tlut_desc_clone_off)
                    write_ptr(tlut_desc_clone_off + 0x00, tlut_data_map[source_tlut_data_off])
                    tlut_desc_map[source_tlut_desc_off] = tlut_desc_clone_off
                tlut_desc_off = tlut_desc_map[source_tlut_desc_off]

            material_off = alloc_d(0x14)
            copy_source_bytes(source_raw, source_material_off, 0x14, material_off)

            tobj_off = alloc_m(0x5C)
            copy_source_bytes(source_raw, source_tobj_off, 0x5C, tobj_off)
            write_u32(tobj_off + 0x04, 0)
            write_ptr(tobj_off + 0x4C, image_desc_map[source_image_desc_off])
            if tlut_desc_off:
                write_ptr(tobj_off + 0x50, tlut_desc_off)
            else:
                write_u32(tobj_off + 0x50, 0)
            write_u32(tobj_off + 0x54, 0)
            write_u32(tobj_off + 0x58, 0)

            mobj_off = alloc_m(0x18)
            copy_source_bytes(source_raw, source_mobj_off, 0x18, mobj_off)
            write_ptr(mobj_off + 0x08, tobj_off)
            write_ptr(mobj_off + 0x0C, material_off)
            write_u32(mobj_off + 0x10, 0)
            write_u32(mobj_off + 0x14, 0)

            pobj_off = alloc_d(0x18)
            copy_source_bytes(source_raw, source_pobj_off, 0x18, pobj_off)
            write_u32(pobj_off + 0x04, 0)
            write_ptr(pobj_off + 0x08, vdl_map[source_vdl_off])
            write_ptr(pobj_off + 0x10, display_off)

            dobj_off = alloc_d(0x10)
            copy_source_bytes(source_raw, source_dobj_off, 0x10, dobj_off)
            write_u32(dobj_off + 0x04, 0)
            write_ptr(dobj_off + 0x08, mobj_off)
            write_ptr(dobj_off + 0x0C, pobj_off)
            new_dobjs.append(dobj_off)

            source_dobj_off = source_u32(source_raw, source_dobj_off + 0x04)

        for index in range(len(new_dobjs) - 1):
            write_ptr(new_dobjs[index] + 0x04, new_dobjs[index + 1])

        return new_dobjs[0]

    for slot in _NATIVE_BATTLEFIELD_SLOT_ORDER:
        slot_entry = plan["slots"][slot]
        if slot_entry is None:
            _hide_native_battlefield_slot(dat, slot)
            continue

        canonical = slot_entry["canonical_type"]
        if canonical.startswith("battlefield_"):
            _restore_native_battlefield_slot(dat, slot)
            continue

        target = _NATIVE_BATTLEFIELD_VISUAL_SLOT_TARGETS[slot]
        shared, source = _native_exact_platform_source(canonical)
        if shared is None or source is None:
            raise ValueError(f"Unsupported exact source piece: {canonical}")
        source_raw = source_raws[shared["dat_filename"]]

        remove_region_relocs(*target["mobj_region"])
        remove_region_relocs(*target["dobj_region"])
        zero_region(*target["mobj_region"])
        zero_region(*target["dobj_region"])

        alloc_m = alloc_region(target["mobj_region"])
        alloc_d = alloc_region(target["dobj_region"])
        dobj_off = clone_platform_chain(source_raw, shared, source, alloc_m, alloc_d)

        aligned_transform = _aligned_native_piece_transform(slot, source, source_raw)
        _write_jobj_leaf_transform(
            dat,
            target["jobj_off"],
            dobj_off=dobj_off,
            tx=aligned_transform["tx"],
            ty=aligned_transform["ty"],
            tz=aligned_transform["tz"],
        )

        patched_slots += 1

    if source_raws:
        _rewrite_relocation_table(dat, new_relocs)

    return patched_slots


def _is_platform_block(block):
    """Check if a block is a drop-through platform (handles both formats)."""
    btype = block.get("type", "solid")
    return (btype in PLATFORM_TYPES
            or btype == "platform"
            or block.get("dropThrough", False))


def patch_visual_geometry(dat, stage_def):
    """Reposition visual model JObjs to match custom collision geometry.

    Modifies *dat* (a bytearray) directly by writing new translation and
    scale values into the JObj structs of Battlefield's visual model tree.

    Supports up to 6 floating platform visual slots by repurposing additional
    JObjs from the Battlefield model tree:
      - Slots 0-2: original left/right/top platform JObjs
      - Slot 3: center column JObj (repurposed)
      - Slot 4: crystal/bottom piece JObj (repurposed)
      - Slot 5: decoration child 1 JObj (repurposed)

    Args:
        dat: bytearray of the full DAT file
        stage_def: dict with "blocks" array from the stage definition

    Returns:
        int: number of JObjs patched
    """
    blocks = stage_def.get("blocks", [])
    if not blocks:
        return 0

    # Separate blocks into main (biggest non-platform) and floating platforms
    solid_blocks = [b for b in blocks if not _is_platform_block(b)]
    platform_blocks = [b for b in blocks if _is_platform_block(b)]

    # Find the main block: the largest solid block by area
    main_block = None
    if solid_blocks:
        main_block = max(solid_blocks,
                         key=lambda b: b.get("width", 0) * b.get("height", 0))

    patched = 0

    def _write_jobj_full(data_off, tx, ty, tz, sx, sy, sz):
        """Write full transform (tx, ty, tz, sx, sy, sz) to a JObj."""
        nonlocal patched
        file_off = DATA_START + data_off
        struct.pack_into(">f", dat, file_off + _JOBJ_SX, float(sx))
        struct.pack_into(">f", dat, file_off + _JOBJ_SY, float(sy))
        struct.pack_into(">f", dat, file_off + _JOBJ_SZ, float(sz))
        struct.pack_into(">f", dat, file_off + _JOBJ_TX, float(tx))
        struct.pack_into(">f", dat, file_off + _JOBJ_TY, float(ty))
        struct.pack_into(">f", dat, file_off + _JOBJ_TZ, float(tz))
        patched += 1

    def _write_jobj_transform(data_off, tx, ty, sx):
        """Write tx, ty, and sx to a JObj (convenience wrapper)."""
        _write_jobj_full(data_off, tx, ty, 0.0, sx, 1.0, 1.0)

    # Set of JObj offsets used for platforms (so we know which are repurposed)
    _REPURPOSED_JOBJS = {_VISUAL_COLUMN_JOBJ, _VISUAL_CRYSTAL_JOBJ,
                         _VISUAL_DECOR1_JOBJ}

    # ---- Patch main platform ----
    # When the column is repurposed for a platform, we skip its main-platform
    # patching (it will be handled in the platform loop instead).
    num_plats = len(platform_blocks)
    column_used_as_platform = (num_plats > 3)

    if main_block:
        bx = main_block["x"]
        bw = main_block["width"]
        bh = main_block["height"]
        by = main_block["y"]
        floor_y = by + bh / 2.0  # top surface of the block

        main_tx = bx
        main_ty = floor_y + _ORIG_MAIN_Y_OFFSET  # offset -20 for the model
        main_sx = bw / _ORIG_MAIN_WIDTH

        # Main body JObj
        _write_jobj_transform(_VISUAL_MAIN_BODY_JOBJ, main_tx, main_ty, main_sx)
        # Secondary main body JObj (same position)
        _write_jobj_transform(_VISUAL_MAIN_BODY2_JOBJ, main_tx, main_ty, main_sx)

        # Center column: only patch if NOT repurposed as a platform slot
        if not column_used_as_platform:
            _write_jobj_transform(_VISUAL_COLUMN_JOBJ, bx, floor_y, main_sx)

    # ---- Patch floating platforms (up to 6) ----
    for i, plat_jobj in enumerate(_VISUAL_PLAT_JOBJS):
        if i < num_plats:
            pb = platform_blocks[i]
            px = pb["x"]
            pw = pb["width"]
            ph = pb["height"]
            py = pb["y"]
            plat_floor_y = py + ph / 2.0  # top surface

            plat_tx = px
            plat_ty = plat_floor_y
            plat_sx = pw / _ORIG_PLAT_WIDTH

            if plat_jobj in _REPURPOSED_JOBJS:
                # Repurposed JObjs need tz=0 to bring to foreground, and
                # explicit sy/sz since their originals may differ
                _write_jobj_full(plat_jobj, plat_tx, plat_ty, 0.0,
                                 plat_sx, 1.0, 1.0)
            else:
                _write_jobj_transform(plat_jobj, plat_tx, plat_ty, plat_sx)
        else:
            # Unused platform: move far off-screen
            _write_jobj_full(plat_jobj, 0.0, -5000.0, 0.0, 1.0, 1.0, 1.0)

    # ---- Hide unused decoration JObjs that weren't repurposed ----
    # Move remaining decoration children off-screen so they don't overlap
    _ALL_DECOR_JOBJS = [_VISUAL_DECOR2_JOBJ]  # decor2 is never used as platform
    for deco_off in _ALL_DECOR_JOBJS:
        _write_jobj_full(deco_off, 0.0, -5000.0, 0.0, 0.01, 0.01, 0.01)

    # ---- Warn about extra platforms beyond 6 ----
    if num_plats > len(_VISUAL_PLAT_JOBJS):
        extra = num_plats - len(_VISUAL_PLAT_JOBJS)
        print(f"WARNING: {extra} platform(s) have collision but no visual model "
              f"(only {len(_VISUAL_PLAT_JOBJS)} visual platform slots available)")

    return patched


# ============================================= DAT patching

def patch_battlefield(template_path, collision, stage_def=None,
                      texture_bundles=None, blocks_dir=None,
                      base_stage_id=None, patch_visuals=True,
                      allow_template_resize=False):
    """Patch the Battlefield DAT template with custom collision data.

    Args:
        template_path: path to GrNBa.dat (the original Battlefield DAT)
        collision: dict from generate_collision() with vertices, lines, joints
        stage_def: optional stage definition dict; when provided, also patches
                   camera bounds, blast zones, spawns, and respawns

    Returns:
        bytes of the patched DAT file (same size as the original)
    """
    with open(template_path, "rb") as f:
        dat = bytearray(f.read())

    original_size = len(dat)
    allow_resize = False

    # -------------------------------------------------------- parse header
    file_size = _u32(dat, 0x00)
    data_block_size = _u32(dat, 0x04)
    reloc_count = _u32(dat, 0x08)
    root_count = _u32(dat, 0x0C)
    extern_count = _u32(dat, 0x10)

    reloc_table_start = DATA_START + data_block_size
    root_table_start = reloc_table_start + reloc_count * 4
    extern_table_start = root_table_start + root_count * 8
    string_table_start = extern_table_start + extern_count * 8

    # ------------------------------------------------- find coll_data root
    coll_data_offset = None
    for i in range(root_count):
        off = root_table_start + i * 8
        data_off = _u32(dat, off)
        str_off = _u32(dat, off + 4)
        name = _read_cstring(dat, string_table_start + str_off)
        if name == "coll_data":
            coll_data_offset = data_off
            break

    if coll_data_offset is None:
        raise ValueError("coll_data root node not found in template DAT")

    # ----------------------------------------- read original MapCollData
    base = DATA_START + coll_data_offset

    orig_vert_ptr = _u32(dat, base + 0x00)
    orig_vert_count = _s32(dat, base + 0x04)
    orig_line_ptr = _u32(dat, base + 0x08)
    orig_line_count = _s32(dat, base + 0x0C)
    orig_joint_ptr = _u32(dat, base + 0x24)
    orig_joint_count = _s32(dat, base + 0x28)

    orig_vert_size = orig_vert_count * 8
    orig_line_size = orig_line_count * 0x10
    orig_joint_size = orig_joint_count * 0x28

    # ----------------------------------------- validate new data fits
    new_verts = collision["vertices"]
    new_lines = collision["lines"]
    new_joints = collision["joints"]

    new_vert_size = len(new_verts) * 8
    new_line_size = len(new_lines) * 0x10
    new_joint_size = len(new_joints) * 0x28

    if (
        new_vert_size > orig_vert_size
        or new_line_size > orig_line_size
        or new_joint_size > orig_joint_size
    ):
        append_data = bytearray()

        def append_alloc(size, align=4):
            nonlocal data_block_size
            while (data_block_size + len(append_data)) % align != 0:
                append_data.append(0)
            out = data_block_size + len(append_data)
            append_data.extend(b"\x00" * size)
            return out

        orig_vert_ptr = append_alloc(new_vert_size, 4)
        orig_line_ptr = append_alloc(new_line_size, 4)
        orig_joint_ptr = append_alloc(new_joint_size, 4)
        orig_vert_size = new_vert_size
        orig_line_size = new_line_size
        orig_joint_size = new_joint_size
        orig_vert_count = len(new_verts)
        orig_line_count = len(new_lines)
        orig_joint_count = len(new_joints)

        dat = _append_data_block(
            dat,
            append_data,
            extra_relocs=(
                coll_data_offset + 0x00,
                coll_data_offset + 0x08,
                coll_data_offset + 0x24,
            ),
        )
        allow_resize = True
        data_block_size = _u32(dat, 0x04)
        reloc_count = _u32(dat, 0x08)
        reloc_table_start = DATA_START + data_block_size
        root_table_start = reloc_table_start + reloc_count * 4
        extern_table_start = root_table_start + root_count * 8
        string_table_start = extern_table_start + extern_count * 8
        base = DATA_START + coll_data_offset
        struct.pack_into(">I", dat, base + 0x00, orig_vert_ptr)
        struct.pack_into(">I", dat, base + 0x08, orig_line_ptr)
        struct.pack_into(">I", dat, base + 0x24, orig_joint_ptr)

    if new_vert_size > orig_vert_size:
        raise ValueError(
            f"New vertex array ({len(new_verts)} verts, {new_vert_size} bytes) "
            f"exceeds original ({orig_vert_count} verts, {orig_vert_size} bytes)"
        )
    if new_line_size > orig_line_size:
        raise ValueError(
            f"New line array ({len(new_lines)} lines, {new_line_size} bytes) "
            f"exceeds original ({orig_line_count} lines, {orig_line_size} bytes)"
        )
    if new_joint_size > orig_joint_size:
        raise ValueError(
            f"New joint array ({len(new_joints)} joints, {new_joint_size} bytes) "
            f"exceeds original ({orig_joint_count} joints, {orig_joint_size} bytes)"
        )

    # ----------------------------------------- write new vertices
    vert_file_off = DATA_START + orig_vert_ptr
    for i, (x, y) in enumerate(new_verts):
        off = vert_file_off + i * 8
        struct.pack_into(">f", dat, off, x)
        struct.pack_into(">f", dat, off + 4, y)

    # Zero-pad remaining vertex space
    remaining_vert_bytes = orig_vert_size - new_vert_size
    if remaining_vert_bytes > 0:
        start = vert_file_off + new_vert_size
        dat[start : start + remaining_vert_bytes] = b"\x00" * remaining_vert_bytes

    # ----------------------------------------- write new lines
    line_file_off = DATA_START + orig_line_ptr
    for i, line in enumerate(new_lines):
        off = line_file_off + i * 0x10
        struct.pack_into(">H", dat, off + 0x00, line["v0"])
        struct.pack_into(">H", dat, off + 0x02, line["v1"])
        struct.pack_into(">h", dat, off + 0x04, line.get("prev0", -1))
        struct.pack_into(">h", dat, off + 0x06, line.get("next0", -1))
        struct.pack_into(">h", dat, off + 0x08, line.get("prev1", -1))
        struct.pack_into(">h", dat, off + 0x0A, line.get("next1", -1))
        struct.pack_into(">H", dat, off + 0x0C, line["hi_flags"])
        struct.pack_into(">H", dat, off + 0x0E, line.get("lo_flags", 0))

    # Zero-pad remaining line space
    remaining_line_bytes = orig_line_size - new_line_size
    if remaining_line_bytes > 0:
        start = line_file_off + new_line_size
        dat[start : start + remaining_line_bytes] = b"\x00" * remaining_line_bytes

    # ----------------------------------------- write new joints
    joint_file_off = DATA_START + orig_joint_ptr
    for i, j in enumerate(new_joints):
        off = joint_file_off + i * 0x28
        struct.pack_into(">h", dat, off + 0x00, j["floor_start"])
        struct.pack_into(">h", dat, off + 0x02, j["floor_count"])
        struct.pack_into(">h", dat, off + 0x04, j["ceil_start"])
        struct.pack_into(">h", dat, off + 0x06, j["ceil_count"])
        struct.pack_into(">h", dat, off + 0x08, j["rwall_start"])
        struct.pack_into(">h", dat, off + 0x0A, j["rwall_count"])
        struct.pack_into(">h", dat, off + 0x0C, j["lwall_start"])
        struct.pack_into(">h", dat, off + 0x0E, j["lwall_count"])
        struct.pack_into(">h", dat, off + 0x10, j["dyn_start"])
        struct.pack_into(">h", dat, off + 0x12, j["dyn_count"])
        struct.pack_into(">f", dat, off + 0x14, j["left"])
        struct.pack_into(">f", dat, off + 0x18, j["bottom"])
        struct.pack_into(">f", dat, off + 0x1C, j["right"])
        struct.pack_into(">f", dat, off + 0x20, j["top"])
        struct.pack_into(">h", dat, off + 0x24, j["vtx_start"])
        struct.pack_into(">h", dat, off + 0x26, j["vtx_count"])

    # Zero-pad remaining joint space
    remaining_joint_bytes = orig_joint_size - new_joint_size
    if remaining_joint_bytes > 0:
        start = joint_file_off + new_joint_size
        dat[start : start + remaining_joint_bytes] = b"\x00" * remaining_joint_bytes

    # ----------------------------------------- update MapCollData header
    # Vertex pointer stays the same (orig_vert_ptr)
    struct.pack_into(">i", dat, base + 0x04, len(new_verts))

    # Line pointer stays the same (orig_line_ptr)
    struct.pack_into(">i", dat, base + 0x0C, len(new_lines))

    # Type ranges
    struct.pack_into(">h", dat, base + 0x10, collision["floor_start"])
    struct.pack_into(">h", dat, base + 0x12, collision["floor_count"])
    struct.pack_into(">h", dat, base + 0x14, collision["ceil_start"])
    struct.pack_into(">h", dat, base + 0x16, collision["ceil_count"])
    struct.pack_into(">h", dat, base + 0x18, collision["rwall_start"])
    struct.pack_into(">h", dat, base + 0x1A, collision["rwall_count"])
    struct.pack_into(">h", dat, base + 0x1C, collision["lwall_start"])
    struct.pack_into(">h", dat, base + 0x1E, collision["lwall_count"])
    struct.pack_into(">h", dat, base + 0x20, collision["dyn_start"])
    struct.pack_into(">h", dat, base + 0x22, collision["dyn_count"])

    # Joint pointer stays the same (orig_joint_ptr)
    struct.pack_into(">i", dat, base + 0x28, len(new_joints))

    # ----------------------------------------- patch general points
    if stage_def is not None:
        before_general_points_size = len(dat)
        gp_count = patch_general_points(
            dat, stage_def,
            root_table_start, root_count, string_table_start,
        )
        if len(dat) != before_general_points_size:
            allow_resize = True

    # ----------------------------------------- patch visual geometry
    if stage_def is not None and patch_visuals:
        selected_base_stage = normalize_stage_id(base_stage_id or stage_def.get("baseStage"))
        if selected_base_stage:
            overlay_blocks, disabled_native_visual_relocs = prepare_static_base_visuals(
                dat, stage_def, selected_base_stage
            )
            if overlay_blocks:
                dat, vis_count = append_custom_geometry_descriptor(
                    dat,
                    {**stage_def, "blocks": overlay_blocks},
                    texture_bundles=texture_bundles,
                    base_stage_id=selected_base_stage,
                    blocks_dir=blocks_dir,
                    disabled_native_visual_relocs=disabled_native_visual_relocs,
                )
                allow_resize = True
            else:
                if disabled_native_visual_relocs:
                    data_block_size = _u32(dat, 0x04)
                    reloc_count = _u32(dat, 0x08)
                    reloc_table_start = DATA_START + data_block_size
                    current_relocs = {
                        _u32(dat, reloc_table_start + index * 4)
                        for index in range(reloc_count)
                    }
                    current_relocs.difference_update(disabled_native_visual_relocs)
                    _rewrite_relocation_table(dat, current_relocs)
                vis_count = 0
        else:
            native_plan = get_native_battlefield_plan(stage_def)
            has_custom_visual = any(
                "color" in b or "texture" in b
                for b in stage_def.get("blocks", [])
            )
            if native_plan is not None:
                vis_count = patch_native_battlefield_visuals(dat, stage_def, blocks_dir)
            elif has_custom_visual:
                vis_count = inject_custom_geometry(dat, stage_def,
                                                  texture_bundles=texture_bundles,
                                                  blocks_dir=blocks_dir)
            else:
                vis_count = patch_visual_geometry(dat, stage_def)

    # ----------------------------------------- verify size unchanged
    if allow_template_resize and len(dat) != original_size:
        allow_resize = True

    if not allow_resize:
        assert len(dat) == original_size, (
            f"Patched DAT size ({len(dat)}) != original ({original_size})"
        )

    return bytes(dat)


# ============================================================= entry point

if __name__ == "__main__":
    import json

    script_dir = os.path.dirname(os.path.abspath(__file__))
    template_path = os.path.join(script_dir, "blocks", "raw", "GrNBa.dat")

    # Load test stage definition
    if len(sys.argv) > 1:
        json_path = sys.argv[1]
    else:
        json_path = os.path.join(script_dir, "test_stage.json")

    output_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
        script_dir, "output", "patched_stage.dat"
    )

    if not os.path.isfile(template_path):
        print(f"ERROR: Template not found: {template_path}")
        sys.exit(1)

    if not os.path.isfile(json_path):
        print(f"ERROR: JSON not found: {json_path}")
        sys.exit(1)

    with open(json_path) as f:
        stage_def = json.load(f)

    print(f"Template: {template_path}")
    print(f"Stage: {json_path}")

    # Generate collision from stage definition
    collision = generate_collision(stage_def)
    print(f"\nGenerated collision:")
    print(f"  Vertices: {len(collision['vertices'])}")
    print(f"  Lines: {len(collision['lines'])}")
    print(f"    Floors: {collision['floor_count']} (start {collision['floor_start']})")
    print(f"    Ceilings: {collision['ceil_count']} (start {collision['ceil_start']})")
    print(f"    R-walls: {collision['rwall_count']} (start {collision['rwall_start']})")
    print(f"    L-walls: {collision['lwall_count']} (start {collision['lwall_start']})")
    print(f"  Joints: {len(collision['joints'])}")

    # Patch the template (collision + general points)
    patched = patch_battlefield(
        template_path,
        collision,
        stage_def=stage_def,
        blocks_dir=os.path.join(script_dir, "blocks", "raw"),
    )

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(patched)

    print(f"\nPatched: {output_path} ({len(patched)} bytes)")

    # Verify with the parser
    sys.path.insert(0, script_dir)
    from dat_parser import DatFile

    orig = DatFile(template_path)
    patched_dat = DatFile(output_path)

    print(f"\n--- Verification ---")
    print(f"Original size:  {len(orig.raw)} bytes")
    print(f"Patched size:   {len(patched_dat.raw)} bytes")
    print(f"Size match:     {'YES' if len(orig.raw) == len(patched_dat.raw) else 'NO'}")

    print(f"\nOriginal roots:  {orig.root_count}")
    print(f"Patched roots:   {patched_dat.root_count}")
    orig_names = sorted([name for _, name in orig.roots])
    patched_names = sorted([name for _, name in patched_dat.roots])
    print(f"Root names match: {'YES' if orig_names == patched_names else 'NO'}")

    orig_coll = orig.get_coll_data()
    patched_coll = patched_dat.get_coll_data()

    if patched_coll:
        print(f"\nPatched collision:")
        print(f"  Vertices: {patched_coll.vert_count}")
        for i, (x, y) in enumerate(patched_coll.vertices):
            print(f"    v[{i:2d}]: ({x:8.2f}, {y:8.2f})")
        print(f"  Lines: {patched_coll.line_count}")
        dir_names = {1: "floor", 2: "ceiling", 4: "rwall", 8: "lwall"}
        for i, line in enumerate(patched_coll.lines):
            v0 = patched_coll.vertices[line.v0]
            v1 = patched_coll.vertices[line.v1]
            direction = line.hi_flags & 0xF
            dname = dir_names.get(direction, f"0x{direction:X}")
            flags_parts = []
            if line.is_platform:
                flags_parts.append("platform")
            if line.is_ledge:
                flags_parts.append("ledge")
            flags_str = (" [" + ", ".join(flags_parts) + "]") if flags_parts else ""
            print(
                f"    L[{i:2d}]: v{line.v0}({v0[0]:.1f},{v0[1]:.1f}) -> "
                f"v{line.v1}({v1[0]:.1f},{v1[1]:.1f})  "
                f"{dname} mat={line.material}{flags_str}"
            )
        print(f"  Joints: {patched_coll.joint_count}")
        for i, joint in enumerate(patched_coll.joints):
            print(
                f"    J[{i}]: floor({joint.floor_start},{joint.floor_count}) "
                f"ceil({joint.ceil_start},{joint.ceil_count}) "
                f"rwall({joint.rwall_start},{joint.rwall_count}) "
                f"lwall({joint.lwall_start},{joint.lwall_count})"
            )
            print(
                f"      bounds=({joint.left:.1f}, {joint.bottom:.1f}, "
                f"{joint.right:.1f}, {joint.top:.1f})  "
                f"vtx=({joint.vtx_start}, {joint.vtx_count})"
            )

        # Verify collision differs from original
        coll_differs = (
            patched_coll.vert_count != orig_coll.vert_count
            or patched_coll.line_count != orig_coll.line_count
            or patched_coll.vertices != orig_coll.vertices
        )
        print(f"\n  Collision differs from original: {'YES' if coll_differs else 'NO'}")
    else:
        print("\nERROR: Failed to parse collision from patched DAT")

    # Verify other structures are intact
    patched_mh = patched_dat.get_map_head()
    patched_gp = patched_dat.get_ground_param()
    print(f"\nOther structures intact:")
    print(f"  map_head:      {'YES' if patched_mh else 'NO'}")
    if patched_mh:
        print(f"    Model descs: {patched_mh.model_desc_count}")
        print(f"    Gen points:  {patched_mh.general_points_count}")
    print(f"  grGroundParam: {'YES' if patched_gp else 'NO'}")
    if patched_gp:
        print(f"    Camera FOV:  {patched_gp.cam_fov:.1f}")

    # Verify general points (camera, blast zones, spawns)
    gp_ok = True
    if "blast_zone" in stage_def or "camera_bounds" in stage_def or "spawns" in stage_def:
        print(f"\n--- General Points Verification ---")

        # Walk the desc[0] JObj chain in both original and patched
        def _read_chain(df):
            base = df.root_map["map_head"]
            desc_ptr = df.ptr(base + 0x08)
            root_jobj = df.ptr(desc_ptr + 0x00)
            chain = []
            off = df.u32(root_jobj + 0x08)  # child ptr
            visited = set()
            while off != 0 and off < df.data_block_size and off not in visited:
                visited.add(off)
                chain.append((off, df.f32(off + 0x2C), df.f32(off + 0x30)))
                off = df.u32(off + 0x0C)
            return chain

        orig_chain = _read_chain(orig)
        patch_chain = _read_chain(patched_dat)

        labels = {
            0: "stage center", 1: "cam TL", 2: "cam BR",
            3: "blast TL", 4: "blast BR",
        }
        for i in range(min(len(patch_chain), 21)):
            _, otx, oty = orig_chain[i] if i < len(orig_chain) else (0, 0, 0)
            _, ptx, pty = patch_chain[i]
            changed = (otx != ptx or oty != pty)
            label = labels.get(i, f"spawn/misc")
            marker = " ** CHANGED" if changed else ""
            print(f"  chain[{i:2d}] ({label:12s}): "
                  f"tx={ptx:8.2f} ty={pty:8.2f}{marker}")

        # Verify specific values match the JSON
        if "camera_bounds" in stage_def:
            cb = stage_def["camera_bounds"]
            _, ctx, cty = patch_chain[1]
            _, crx, cry = patch_chain[2]
            cam_ok = (abs(ctx - cb["left"]) < 0.01
                      and abs(cty - cb["top"]) < 0.01
                      and abs(crx - cb["right"]) < 0.01
                      and abs(cry - cb["bottom"]) < 0.01)
            print(f"\n  Camera bounds match JSON: {'YES' if cam_ok else 'NO'}")
            if not cam_ok:
                gp_ok = False

        if "blast_zone" in stage_def:
            bz = stage_def["blast_zone"]
            _, btx, bty = patch_chain[3]
            _, brx, bry = patch_chain[4]
            bz_ok = (abs(btx - bz["left"]) < 0.01
                     and abs(bty - bz["top"]) < 0.01
                     and abs(brx - bz["right"]) < 0.01
                     and abs(bry - bz["bottom"]) < 0.01)
            print(f"  Blast zones match JSON:   {'YES' if bz_ok else 'NO'}")
            if not bz_ok:
                gp_ok = False

        if "spawns" in stage_def:
            spawns = stage_def["spawns"]
            spawn_ok = True
            for si, sp in enumerate(spawns[:4]):
                idx = 5 + si
                if idx < len(patch_chain):
                    _, stx, sty = patch_chain[idx]
                    if abs(stx - sp["x"]) > 0.01 or abs(sty - sp["y"]) > 0.01:
                        spawn_ok = False
            print(f"  Spawn points match JSON:  {'YES' if spawn_ok else 'NO'}")
            if not spawn_ok:
                gp_ok = False

        if "respawns" in stage_def:
            resps = stage_def["respawns"]
            resp_start = 5 + max(len(stage_def.get("spawns", [])), 4)
            resp_ok = True
            for ri, rp in enumerate(resps[:4]):
                idx = resp_start + ri
                if idx < len(patch_chain):
                    _, rtx, rty = patch_chain[idx]
                    if abs(rtx - rp["x"]) > 0.01 or abs(rty - rp["y"]) > 0.01:
                        resp_ok = False
            print(f"  Respawn points match JSON: {'YES' if resp_ok else 'NO'}")
            if not resp_ok:
                gp_ok = False

    print(f"\nAll checks passed." if (
        len(orig.raw) == len(patched_dat.raw)
        and orig_names == patched_names
        and patched_coll is not None
        and coll_differs
        and patched_mh is not None
        and patched_gp is not None
        and gp_ok
    ) else "\nSome checks FAILED!")


def build_runtime_editor_palette_assets(stage_def, output_dir):
    """Build visual-only editor prototype archives for on-demand engine loading."""
    from runtime_palette_assets import build_runtime_editor_palette_assets as build_assets
    return build_assets(stage_def, output_dir)
