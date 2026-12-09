#!/usr/bin/env -S uv run python
"""Decode source stage visuals for editor/import metadata.

The first consumer of this module was Akaneia Hyrule Castle 64.  The decoder is
now deliberately stage-agnostic: a source DObj and its real mesh buffers are
the reusable visual primitive exposed to the component importer.  The old
Hyrule entry points remain as compatibility wrappers for saved projects and
tests.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import struct
from types import SimpleNamespace
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = Path(__file__).resolve().parent
DATA_START = 0x20
SOURCE_VISUAL_INVENTORY_SCHEMA = "melee.stage_builder.source_visual_inventory/v1"
HYRULE64_VISUAL_INVENTORY_SCHEMA = "melee.stage_builder.hyrule64_visual_inventory/v1"


def _load_dat_parser():
    module_path = STAGE_EDITOR / "dat_parser.py"
    spec = importlib.util.spec_from_file_location("dat_parser", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not import {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _round(value: float) -> float:
    return round(float(value), 4)


def _portable_source_path(path: Path) -> str:
    """Use a stable repo-relative path for sources checked into this project."""

    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _u8(raw: bytes, offset: int) -> int:
    return raw[offset]


def _u16(raw: bytes, offset: int) -> int:
    return struct.unpack_from(">H", raw, offset)[0]


def _s16(raw: bytes, offset: int) -> int:
    return struct.unpack_from(">h", raw, offset)[0]


def _position_scalar(
    raw: bytes,
    offset: int,
    *,
    component_format: int,
    fractional_bits: int,
) -> float:
    integer_scale = float(1 << fractional_bits)
    if component_format == 0:  # GX_U8
        return float(raw[offset]) / integer_scale
    if component_format == 1:  # GX_S8
        return float(struct.unpack_from(">b", raw, offset)[0]) / integer_scale
    if component_format == 2:  # GX_U16
        return float(_u16(raw, offset)) / integer_scale
    if component_format == 3:  # GX_S16
        return float(_s16(raw, offset)) / integer_scale
    if component_format == 4:  # GX_F32
        return float(struct.unpack_from(">f", raw, offset)[0])
    raise ValueError(f"Unsupported GX position component format {component_format}")


def _u32(raw: bytes, offset: int) -> int:
    return struct.unpack_from(">I", raw, offset)[0]


def _vtx_attr_entries(dat: Any, vdl_offset: int) -> list[dict[str, int]]:
    entries: list[dict[str, int]] = []
    cursor = vdl_offset
    for _index in range(24):
        entry = {
            "attr": dat.u32(cursor + 0x00),
            "type": dat.u32(cursor + 0x04),
            "components": dat.u32(cursor + 0x08),
            "format": dat.u32(cursor + 0x0C),
            "frac": dat.u8(cursor + 0x10),
            "stride": dat.u16(cursor + 0x12),
            "buffer": dat.u32(cursor + 0x14),
        }
        entries.append(entry)
        cursor += 0x18
        if entry["attr"] == 0xFF:
            break
    return entries


def _indexed_size(entry: dict[str, int]) -> int:
    attr_type = entry["type"]
    if attr_type == 2:
        return 1
    if attr_type == 3:
        return 2
    return 0


def _component_scalar_size(component_type: int) -> int:
    if component_type in (0, 1):  # GX_U8 / GX_S8
        return 1
    if component_type in (2, 3):  # GX_U16 / GX_S16
        return 2
    if component_type == 4:  # GX_F32
        return 4
    raise ValueError(f"Unsupported direct component type {component_type}")


def _direct_size(entry: dict[str, int]) -> int:
    if entry["type"] != 1:
        return 0
    attr = int(entry["attr"])
    components = int(entry["components"])
    component_type = int(entry["format"])
    if 0x00 <= attr <= 0x08:  # position/texture matrix indices
        return 1
    if attr == 0x09:  # GX_VA_POS
        count = 2 if components == 0 else 3
        return count * _component_scalar_size(component_type)
    if attr in (0x0A, 0x19):  # GX_VA_NRM / GX_VA_NBT
        count = 3 if components == 0 else 9
        return count * _component_scalar_size(component_type)
    if attr in (0x0B, 0x0C):  # GX_VA_CLR0 / GX_VA_CLR1
        color_sizes = {
            0: 2,  # GX_RGB565
            1: 3,  # GX_RGB8
            2: 4,  # GX_RGBX8
            3: 2,  # GX_RGBA4
            4: 3,  # GX_RGBA6
            5: 4,  # GX_RGBA8
        }
        try:
            return color_sizes[component_type]
        except KeyError as exc:
            raise ValueError(f"Unsupported direct color type {component_type}") from exc
    if 0x0D <= attr <= 0x14:  # GX_VA_TEX0 .. GX_VA_TEX7
        count = 1 if components == 0 else 2
        return count * _component_scalar_size(component_type)
    raise ValueError(f"Unsupported direct vertex attribute 0x{attr:X}")


def _read_index(raw: bytes, cursor: int, size: int) -> int:
    if size == 1:
        return raw[cursor]
    if size == 2:
        return _u16(raw, cursor)
    raise ValueError(f"Unsupported index size {size}")


def _display_list_primitives(
    raw: bytes,
    *,
    display_list_offset: int,
    display_list_blocks: int,
    entries: list[dict[str, int]],
) -> list[dict[str, Any]]:
    start = DATA_START + display_list_offset
    end = start + display_list_blocks * 0x20
    cursor = start
    primitives: list[dict[str, Any]] = []

    while cursor < end:
        command = raw[cursor]
        cursor += 1
        if command == 0:
            break
        if cursor + 2 > end:
            break
        count = _u16(raw, cursor)
        cursor += 2
        vertices: list[dict[int, int]] = []
        for _vertex_index in range(count):
            vertex: dict[int, int] = {}
            for entry in entries:
                attr = entry["attr"]
                if attr == 0xFF:
                    break
                index_size = _indexed_size(entry)
                if index_size:
                    value = _read_index(raw, cursor, index_size)
                    cursor += index_size
                    vertex[attr] = value
                    continue
                direct_size = _direct_size(entry)
                if direct_size:
                    cursor += direct_size
            if cursor > end:
                return primitives
            vertices.append(vertex)
        primitives.append(
            {
                "command": command,
                "primitive": command & 0xF8,
                "vertices": vertices,
            }
        )

    return primitives


def _display_list_attribute_indices(
    raw: bytes,
    *,
    display_list_offset: int,
    display_list_blocks: int,
    entries: list[dict[str, int]],
) -> dict[int, list[int]]:
    indices: dict[int, list[int]] = {}
    for primitive in _display_list_primitives(
        raw,
        display_list_offset=display_list_offset,
        display_list_blocks=display_list_blocks,
        entries=entries,
    ):
        for vertex in primitive["vertices"]:
            for attr, value in vertex.items():
                indices.setdefault(attr, []).append(value)

    return indices


def _display_list_position_indices(
    raw: bytes,
    *,
    display_list_offset: int,
    display_list_blocks: int,
    entries: list[dict[str, int]],
) -> list[int]:
    return _display_list_attribute_indices(
        raw,
        display_list_offset=display_list_offset,
        display_list_blocks=display_list_blocks,
        entries=entries,
    ).get(0x09, [])


def _position_buffer_points(
    raw: bytes,
    entry: dict[str, int],
    max_index: int,
) -> list[tuple[float, float, float]]:
    stride = int(entry["stride"])
    frac = int(entry["frac"])
    component_format = int(entry["format"])
    component_count = 2 if int(entry["components"]) == 0 else 3
    scalar_size = _component_scalar_size(component_format)
    encoded_size = component_count * scalar_size
    buffer_offset = int(entry["buffer"])
    points: list[tuple[float, float, float]] = []
    for index in range(max_index + 1):
        file_offset = DATA_START + buffer_offset + index * stride
        if file_offset + encoded_size > len(raw):
            break
        decoded = [
            _position_scalar(
                raw,
                file_offset + axis * scalar_size,
                component_format=component_format,
                fractional_bits=frac,
            )
            for axis in range(component_count)
        ]
        if component_count == 2:
            decoded.append(0.0)
        points.append(
            (
                decoded[0],
                decoded[1],
                decoded[2],
            )
        )
    return points


def _transform_point(node: Any, point: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = point
    sx = float(getattr(node, "sx", 1.0) or 1.0)
    sy = float(getattr(node, "sy", 1.0) or 1.0)
    sz = float(getattr(node, "sz", 1.0) or 1.0)
    tx = float(getattr(node, "tx", 0.0) or 0.0)
    ty = float(getattr(node, "ty", 0.0) or 0.0)
    tz = float(getattr(node, "tz", 0.0) or 0.0)
    rz = float(getattr(node, "rz", 0.0) or 0.0)
    scaled_x = x * sx
    scaled_y = y * sy
    if abs(rz) > 1e-7:
        cos_a = math.cos(rz)
        sin_a = math.sin(rz)
        scaled_x, scaled_y = (
            scaled_x * cos_a - scaled_y * sin_a,
            scaled_x * sin_a + scaled_y * cos_a,
        )
    return tx + scaled_x, ty + scaled_y, tz + z * sz


def _matrix_multiply(left: tuple[tuple[float, ...], ...], right: tuple[tuple[float, ...], ...]) -> tuple[tuple[float, ...], ...]:
    return tuple(
        tuple(sum(left[row][index] * right[index][column] for index in range(4)) for column in range(4))
        for row in range(4)
    )


def _local_matrix(node: Any) -> tuple[tuple[float, ...], ...]:
    rx = float(getattr(node, "rx", 0.0) or 0.0)
    ry = float(getattr(node, "ry", 0.0) or 0.0)
    rz = float(getattr(node, "rz", 0.0) or 0.0)
    sx = float(getattr(node, "sx", 1.0) or 1.0)
    sy = float(getattr(node, "sy", 1.0) or 1.0)
    sz = float(getattr(node, "sz", 1.0) or 1.0)
    tx = float(getattr(node, "tx", 0.0) or 0.0)
    ty = float(getattr(node, "ty", 0.0) or 0.0)
    tz = float(getattr(node, "tz", 0.0) or 0.0)
    cx, sxr = math.cos(rx), math.sin(rx)
    cy, syr = math.cos(ry), math.sin(ry)
    cz, szr = math.cos(rz), math.sin(rz)
    scale = ((sx, 0.0, 0.0, 0.0), (0.0, sy, 0.0, 0.0), (0.0, 0.0, sz, 0.0), (0.0, 0.0, 0.0, 1.0))
    rotate_x = ((1.0, 0.0, 0.0, 0.0), (0.0, cx, -sxr, 0.0), (0.0, sxr, cx, 0.0), (0.0, 0.0, 0.0, 1.0))
    rotate_y = ((cy, 0.0, syr, 0.0), (0.0, 1.0, 0.0, 0.0), (-syr, 0.0, cy, 0.0), (0.0, 0.0, 0.0, 1.0))
    rotate_z = ((cz, -szr, 0.0, 0.0), (szr, cz, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0))
    translate = ((1.0, 0.0, 0.0, tx), (0.0, 1.0, 0.0, ty), (0.0, 0.0, 1.0, tz), (0.0, 0.0, 0.0, 1.0))
    return _matrix_multiply(
        translate,
        _matrix_multiply(rotate_z, _matrix_multiply(rotate_y, _matrix_multiply(rotate_x, scale))),
    )


def _transform_point_matrix(
    matrix: tuple[tuple[float, ...], ...],
    point: tuple[float, float, float],
) -> tuple[float, float, float]:
    x, y, z = point
    return tuple(
        matrix[row][0] * x + matrix[row][1] * y + matrix[row][2] * z + matrix[row][3]
        for row in range(3)
    )  # type: ignore[return-value]


def _world_matrices(dat: Any, root_offset: int) -> dict[int, tuple[tuple[float, ...], ...]]:
    nodes = {int(node.offset): node for node in dat.walk_jobj_tree(root_offset, max_depth=64)}
    parents: dict[int, int | None] = {}

    def visit(node_offset: int, parent_offset: int | None) -> None:
        seen: set[int] = set()
        while node_offset and node_offset not in seen and node_offset in nodes:
            seen.add(node_offset)
            parents.setdefault(node_offset, parent_offset)
            child = int(nodes[node_offset].child_ptr)
            if child:
                visit(child, node_offset)
            node_offset = int(nodes[node_offset].next_ptr)

    visit(int(root_offset), None)
    identity = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0))
    matrices: dict[int, tuple[tuple[float, ...], ...]] = {}

    def resolve(node_offset: int) -> tuple[tuple[float, ...], ...]:
        if node_offset in matrices:
            return matrices[node_offset]
        parent = parents.get(node_offset)
        parent_matrix = resolve(parent) if parent is not None else identity
        matrices[node_offset] = _matrix_multiply(parent_matrix, _local_matrix(nodes[node_offset]))
        return matrices[node_offset]

    for node_offset in nodes:
        resolve(node_offset)
    return matrices


def _bounds(points: list[tuple[float, float, float]]) -> dict[str, float]:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    zs = [point[2] for point in points]
    return {
        "left": _round(min(xs)),
        "right": _round(max(xs)),
        "bottom": _round(min(ys)),
        "top": _round(max(ys)),
        "near_z": _round(min(zs)),
        "far_z": _round(max(zs)),
    }


def _texture_info(dat: Any, dobj_offset: int) -> dict[str, Any] | None:
    mobj_offset = dat.u32(dobj_offset + 0x08)
    if not mobj_offset:
        return None
    tobj_offset = dat.u32(mobj_offset + 0x08)
    if not tobj_offset:
        return None
    image_desc_offset = dat.u32(tobj_offset + 0x4C)
    if not image_desc_offset:
        return None
    return {
        "tobj_offset": f"0x{tobj_offset:05X}",
        "image_desc_offset": f"0x{image_desc_offset:05X}",
        "image_data_offset": f"0x{dat.u32(image_desc_offset + 0x00):05X}",
        "width": dat.u16(image_desc_offset + 0x04),
        "height": dat.u16(image_desc_offset + 0x06),
        "format": dat.u32(image_desc_offset + 0x08),
        "tlut_desc_offset": f"0x{dat.u32(tobj_offset + 0x50):05X}",
    }


def _triangles_for_points(points: list[tuple[float, float, float]], *, limit: int = 256) -> list[list[list[float]]]:
    triangles: list[list[list[float]]] = []
    for index in range(0, len(points) - 2, 3):
        if len(triangles) >= limit:
            break
        tri = points[index : index + 3]
        triangles.append([[_round(point[0]), _round(point[1])] for point in tri])
    return triangles


def _primitive_triangle_vertices(vertices: list[Any], primitive: int) -> list[tuple[Any, Any, Any]]:
    if primitive == 0x80:  # GX_QUADS
        triangles = []
        for index in range(0, len(vertices) - 3, 4):
            a, b, c, d = vertices[index : index + 4]
            triangles.extend(((a, b, c), (a, c, d)))
        return triangles
    if primitive == 0x90:  # GX_TRIANGLES
        return [tuple(vertices[index : index + 3]) for index in range(0, len(vertices) - 2, 3)]
    if primitive == 0x98:  # GX_TRIANGLESTRIP
        triangles = []
        for index in range(2, len(vertices)):
            if index % 2:
                triangles.append((vertices[index - 1], vertices[index - 2], vertices[index]))
            else:
                triangles.append((vertices[index - 2], vertices[index - 1], vertices[index]))
        return triangles
    if primitive == 0xA0:  # GX_TRIANGLEFAN
        return [
            (vertices[0], vertices[index - 1], vertices[index])
            for index in range(2, len(vertices))
        ] if vertices else []
    return []


def _indexed_triangles_for_primitives(
    primitives: list[dict[str, Any]],
    points: list[tuple[float, float, float]],
    *,
    limit: int = 2048,
    include_depth: bool = False,
) -> list[dict[str, Any]]:
    triangles: list[dict[str, Any]] = []
    for primitive in primitives:
        vertices = [
            (int(vertex[0x09]), points[int(vertex[0x09])])
            for vertex in primitive["vertices"]
            if 0x09 in vertex and int(vertex[0x09]) < len(points)
        ]
        for tri in _primitive_triangle_vertices(vertices, int(primitive["primitive"])):
            if len(triangles) >= limit:
                return triangles
            triangle = {
                "primitive": int(primitive["primitive"]),
                "position_indices": [int(vertex[0]) for vertex in tri],
                "points": [
                    [_round(vertex[1][0]), _round(vertex[1][1])]
                    for vertex in tri
                ],
            }
            if include_depth:
                triangle["points3d"] = [
                    [
                        _round(vertex[1][0]),
                        _round(vertex[1][1]),
                        _round(vertex[1][2]),
                    ]
                    for vertex in tri
                ]
            triangles.append(triangle)
    return triangles


def _source_transform(node: Any) -> dict[str, float]:
    return {
        "rx": _round(getattr(node, "rx", 0.0) or 0.0),
        "ry": _round(getattr(node, "ry", 0.0) or 0.0),
        "rz": _round(getattr(node, "rz", 0.0) or 0.0),
        "sx": _round(getattr(node, "sx", 1.0) or 1.0),
        "sy": _round(getattr(node, "sy", 1.0) or 1.0),
        "sz": _round(getattr(node, "sz", 1.0) or 1.0),
        "tx": _round(getattr(node, "tx", 0.0) or 0.0),
        "ty": _round(getattr(node, "ty", 0.0) or 0.0),
        "tz": _round(getattr(node, "tz", 0.0) or 0.0),
    }


def _buffer_usage(
    entries: list[dict[str, int]],
    attribute_indices: dict[int, list[int]],
) -> list[dict[str, int]]:
    usage: list[dict[str, int]] = []
    for entry in entries:
        attr = int(entry["attr"])
        if attr == 0xFF:
            break
        buffer_offset = int(entry["buffer"])
        stride = int(entry["stride"])
        indices = attribute_indices.get(attr, [])
        if not buffer_offset or not stride or not indices:
            continue
        usage.append(
            {
                "attribute": attr,
                "buffer_offset": buffer_offset,
                "stride": stride,
                "max_index": max(indices),
                "byte_length": (max(indices) + 1) * stride,
            }
        )
    return usage


def decode_source_stage_visual_inventory(
    dat_path: str | Path,
    *,
    stage_name: str | None = None,
    project: str | None = None,
    source_file: str | None = None,
    stage_id: str | int | None = None,
    include_triangle_depth: bool = False,
    joint_roots: dict[int, int] | None = None,
) -> dict[str, Any]:
    dat_path = Path(dat_path).expanduser().resolve()
    dat_parser = _load_dat_parser()
    dat = dat_parser.DatFile(str(dat_path))
    from source_bind_pose import KONGO_RIVER_JOINTS, prepare_source_visual_bytes
    prepared = prepare_source_visual_bytes(bytes(dat.raw))
    has_baked_scenery = prepared != dat.raw
    if has_baked_scenery:
        dat.raw = prepared
        dat._parse_header()
        dat._parse_sections()
    raw = dat.raw
    mh = dat.get_map_head()
    if mh is None:
        raise ValueError(f"{dat_path} has no map_head")

    visual_groups: list[dict[str, Any]] = []
    descriptors = (list(enumerate(mh.model_descs)) if joint_roots is None else
                   [(index, SimpleNamespace(joint_ptr=offset))
                    for index, offset in joint_roots.items()])
    for desc_index, desc in descriptors:
        if not 0 < desc.joint_ptr <= dat.data_block_size - 0x40:
            if joint_roots is None:
                # Some source map tables contain empty or opaque descriptors;
                # they have never been decoded as portable model geometry.
                continue
            raise ValueError("Visual root is outside its source archive")
        world_matrices = _world_matrices(dat, desc.joint_ptr)
        for node in dat.walk_jobj_tree(desc.joint_ptr, max_depth=64):
            dobj_offset = int(node.dobj_ptr)
            seen: set[int] = set()
            dobj_index = 0
            while dobj_offset and dobj_offset < dat.data_block_size and dobj_offset not in seen:
                seen.add(dobj_offset)
                pobj_offset = dat.u32(dobj_offset + 0x0C)
                seen_pobjs: set[int] = set()
                pobj_index = 0
                while (
                    pobj_offset
                    and pobj_offset < dat.data_block_size
                    and pobj_offset not in seen_pobjs
                ):
                    seen_pobjs.add(pobj_offset)
                    vdl_offset = dat.u32(pobj_offset + 0x08)
                    display_list_offset = dat.u32(pobj_offset + 0x10)
                    display_list_blocks = dat.u16(pobj_offset + 0x0E)
                    pobj_flags = dat.u16(pobj_offset + 0x0C)
                    pobj_type = pobj_flags & 0x3000
                    pobj_union_offset = dat.u32(pobj_offset + 0x14)
                    runtime_static_supported = pobj_type == 0 and pobj_union_offset == 0
                    entries = _vtx_attr_entries(dat, vdl_offset) if runtime_static_supported else []
                    position_entry = next((entry for entry in entries if entry["attr"] == 0x09), None)
                    primitives = (
                        _display_list_primitives(
                            raw,
                            display_list_offset=display_list_offset,
                            display_list_blocks=display_list_blocks,
                            entries=entries,
                        )
                        if runtime_static_supported
                        else []
                    )
                    attribute_indices: dict[int, list[int]] = {}
                    for primitive in primitives:
                        for vertex in primitive["vertices"]:
                            for attr, value in vertex.items():
                                attribute_indices.setdefault(attr, []).append(value)
                    position_indices = attribute_indices.get(0x09, [])
                    if position_entry is not None and position_indices:
                        local_points = _position_buffer_points(raw, position_entry, max(position_indices))
                        transformed_points = [
                            _transform_point_matrix(
                                world_matrices[int(node.offset)],
                                point,
                            )
                            for point in local_points
                        ]
                        world_points = [
                            transformed_points[index]
                            for index in position_indices
                            if index < len(transformed_points)
                        ]
                    else:
                        transformed_points = []
                        world_points = []

                    if world_points:
                        bounds = _bounds(world_points)
                        indexed_triangles = _indexed_triangles_for_primitives(
                            primitives,
                            transformed_points,
                            include_depth=include_triangle_depth,
                        )
                        triangles = (
                            []
                            if indexed_triangles
                            else _triangles_for_points(world_points)
                        )
                    else:
                        bounds = {}
                        triangles = []
                        indexed_triangles = []

                    visual_groups.append(
                        {
                            "descriptor_index": desc_index,
                            "jobj_offset": f"0x{int(node.offset):05X}",
                            "dobj_index": dobj_index,
                            "dobj_offset": f"0x{dobj_offset:05X}",
                            "pobj_index": pobj_index,
                            "pobj_offset": f"0x{pobj_offset:05X}",
                            "vdl_offset": f"0x{vdl_offset:05X}",
                            "display_list_offset": f"0x{display_list_offset:05X}",
                            "display_list_blocks": display_list_blocks,
                            "pobj_flags": pobj_flags,
                            "pobj_type": pobj_type,
                            "pobj_union_offset": (
                                f"0x{pobj_union_offset:05X}" if pobj_union_offset else None
                            ),
                            "runtime_static_supported": runtime_static_supported,
                            **({"static_bind_pose_scenery": True}
                               if has_baked_scenery and int(node.offset) in KONGO_RIVER_JOINTS else {}),
                            "vertex_count": len(position_indices),
                            "unique_position_count": len(set(position_indices)),
                            "position_indices": sorted(set(position_indices)),
                            "position_buffer": (
                                {
                                    "offset": int(position_entry["buffer"]),
                                    "stride": int(position_entry["stride"]),
                                    "fractional_bits": int(position_entry["frac"]),
                                    "components": int(position_entry["components"]),
                                    "format": int(position_entry["format"]),
                                }
                                if position_entry is not None
                                else None
                            ),
                            "buffer_usage": _buffer_usage(entries, attribute_indices),
                            "source_transform": _source_transform(node),
                            "world_transform_matrix": [
                                [_round(value) for value in row]
                                for row in world_matrices[int(node.offset)]
                            ],
                            "bounds": bounds,
                            "texture": _texture_info(dat, dobj_offset),
                            "triangles": triangles,
                            "indexed_triangles": indexed_triangles,
                        }
                    )
                    pobj_offset = dat.u32(pobj_offset + 0x04)
                    pobj_index += 1
                dobj_offset = dat.u32(dobj_offset + 0x04)
                dobj_index += 1

    coll = dat.get_coll_data()
    collision = None
    if coll is not None:
        collision = {
            "vertex_count": coll.vert_count,
            "line_count": coll.line_count,
            "floor_count": coll.floor_count,
            "ceiling_count": coll.ceil_count,
            "right_wall_count": coll.rwall_count,
            "left_wall_count": coll.lwall_count,
            "dynamic_count": coll.dyn_count,
            "joint_count": coll.joint_count,
        }

    animated_descriptors = [
        index
        for index, desc in enumerate(mh.model_descs)
        if desc.anim_joint_ptr or desc.mat_anim_ptr or desc.shape_anim_ptr
    ]
    warnings = [
        "The inventory decodes source DObj meshes for constrained component authoring; runtime callbacks are not imported.",
    ]
    if animated_descriptors:
        warnings.append(
            "Source model descriptors contain animation data; static mesh components preserve their bind-pose visuals only."
        )
    if has_baked_scenery:
        warnings.append("Eight reviewed Kongo river meshes are baked at their source bind pose; native water animation is not imported.")

    resolved_stage_name = stage_name or dat_path.stem
    return {
        "schema": SOURCE_VISUAL_INVENTORY_SCHEMA,
        "source": {
            "stage": resolved_stage_name,
            "project": project or "Imported stage",
            "file": source_file or f"/{dat_path.name}",
            "stage_id": stage_id,
            "path": _portable_source_path(dat_path),
            "size": dat_path.stat().st_size,
            "sha1": hashlib.sha1(dat_path.read_bytes()).hexdigest(),
        },
        **({"prepared_source": {
            "method": "reviewed_scenery_bind_pose/v1",
            "size": len(raw), "sha1": hashlib.sha1(raw).hexdigest(),
            "joint_offsets": [f"0x{offset:X}" for offset in KONGO_RIVER_JOINTS],
        }} if has_baked_scenery else {}),
        "data_block_size": dat.data_block_size,
        "relocation_count": dat.reloc_count,
        "root_count": dat.root_count,
        "model_descriptor_count": mh.model_desc_count,
        "animated_descriptor_indices": animated_descriptors,
        "collision": collision,
        "visual_groups": visual_groups,
        "warnings": warnings,
    }


def decode_hyrule64_visual_inventory(dat_path: str | Path) -> dict[str, Any]:
    payload = decode_source_stage_visual_inventory(
        dat_path,
        stage_name="Hyrule Castle 64",
        project="Akaneia Build",
        source_file="/GrOHy.dat",
        stage_id=72,
    )
    payload["schema"] = HYRULE64_VISUAL_INVENTORY_SCHEMA
    return payload


def write_hyrule64_visual_inventory(dat_path: str | Path, output_path: str | Path) -> Path:
    output_path = Path(output_path).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = decode_hyrule64_visual_inventory(dat_path)
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return output_path


def write_source_stage_visual_inventory(
    dat_path: str | Path,
    output_path: str | Path,
    **source: Any,
) -> Path:
    output_path = Path(output_path).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = decode_source_stage_visual_inventory(dat_path, **source)
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return output_path
