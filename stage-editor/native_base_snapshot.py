#!/usr/bin/env -S uv run python
"""Freeze supported native two-joint meshes without discarding source geometry."""

from __future__ import annotations

from pathlib import Path
import struct

import dat_parser
import hyrule64_visuals as visuals


def _inverse(matrix):
    rows = [list(row) + [float(r == c) for c in range(4)]
            for r, row in enumerate(matrix)]
    for column in range(4):
        pivot = max(range(column, 4), key=lambda row: abs(rows[row][column]))
        if abs(rows[pivot][column]) < 1e-12:
            raise ValueError("native bind matrix is singular")
        rows[column], rows[pivot] = rows[pivot], rows[column]
        scale = rows[column][column]
        rows[column] = [value / scale for value in rows[column]]
        for row in range(4):
            if row != column:
                scale = rows[row][column]
                rows[row] = [a - scale * b for a, b in zip(rows[row], rows[column])]
    return tuple(tuple(row[4:]) for row in rows)


def bake_shared_joint_meshes(source_path: Path, pobj_offsets: list[int]):
    """Return a new DAT with two-matrix meshes baked into their owning JObj.

    The accepted input uses position matrix indices 0 and 3, indexed XYZ
    positions, and no normals or texture-matrix indices. That is the complete
    contract of Dream Land's five animated vegetation meshes. Every display
    list primitive, UV, material and texture is preserved. Unsupported skin,
    envelope, lighting or matrix schemes fail explicitly.
    """
    dat = dat_parser.DatFile(str(source_path))
    raw = dat.raw
    data = bytearray(raw[32:32 + dat.data_block_size])
    reloc_count = struct.unpack_from(">I", raw, 8)[0]
    reloc_start = 32 + dat.data_block_size
    relocs = {struct.unpack_from(">I", raw, reloc_start + 4 * index)[0]
              for index in range(reloc_count)}
    tail = raw[reloc_start + 4 * reloc_count:]
    world = {}
    owners = {}
    for descriptor in dat.get_map_head().model_descs:
        world.update(visuals._world_matrices(dat, descriptor.joint_ptr))
        for node in dat.walk_jobj_tree(descriptor.joint_ptr, max_depth=64):
            dobj, seen = node.dobj_ptr, set()
            while dobj and dobj not in seen:
                seen.add(dobj)
                pobj, seen_pobjs = dat.u32(dobj + 12), set()
                while pobj and pobj not in seen_pobjs:
                    seen_pobjs.add(pobj)
                    owners.setdefault(pobj, set()).add(node.offset)
                    pobj = dat.u32(pobj + 4)
                dobj = dat.u32(dobj + 4)

    def append(blob, align=4):
        data.extend(bytes((-len(data)) % align))
        offset = len(data)
        data.extend(blob)
        return offset

    def pointer(at, target):
        struct.pack_into(">I", data, at, target)
        if target:
            relocs.add(at)
        else:
            relocs.discard(at)

    baked = []
    for pobj in pobj_offsets:
        if dat.u16(pobj + 12) & 0x3000:
            raise ValueError("native snapshot cannot bake skin/envelope/shape data")
        joint = dat.u32(pobj + 20)
        owner_set = owners.get(pobj, set())
        if joint not in world or len(owner_set) != 1:
            raise ValueError("native snapshot joint binding is missing or ambiguous")
        owner = next(iter(owner_set))
        delta = visuals._matrix_multiply(_inverse(world[owner]), world[joint])
        vdl = dat.u32(pobj + 8)
        entries = visuals._vtx_attr_entries(dat, vdl)
        position = next((entry for entry in entries if entry["attr"] == 9), None)
        matrix = next((entry for entry in entries if entry["attr"] == 0), None)
        if (position is None or position["type"] not in (2, 3)
                or position["components"] != 1 or matrix is None or matrix["type"] != 1):
            raise ValueError("native snapshot requires indexed XYZ positions and direct matrix indices")
        if any(entry["attr"] in (*range(1, 9), 10, 25) for entry in entries):
            raise ValueError("native snapshot needs normal/texture-matrix baking for this mesh")
        display_offset = dat.u32(pobj + 16)
        display = bytearray(raw[32 + display_offset:
                                32 + display_offset + dat.u16(pobj + 14) * 32])
        remap, positions = {}, []
        cursor, vertex_count, primitive_count = 0, 0, 0
        while cursor < len(display) and display[cursor]:
            if display[cursor] & 0xF8 not in (0x80, 0x90, 0x98, 0xA0, 0xA8, 0xB0, 0xB8):
                raise ValueError("native snapshot display list contains a non-primitive command")
            if cursor + 3 > len(display):
                raise ValueError("native snapshot display list is truncated")
            count = struct.unpack_from(">H", display, cursor + 1)[0]
            primitive_count += 1
            cursor += 3
            for _ in range(count):
                slots = {}
                for entry in entries:
                    if entry["attr"] == 255:
                        break
                    size = visuals._indexed_size(entry) or visuals._direct_size(entry)
                    if not size or cursor + size > len(display):
                        raise ValueError("native snapshot vertex record is invalid")
                    slots[entry["attr"]] = (cursor, size)
                    cursor += size
                matrix_at, _ = slots[0]
                matrix_index = display[matrix_at]
                if matrix_index not in (0, 3):
                    raise ValueError(f"native snapshot uses unsupported matrix index {matrix_index}")
                position_at, size = slots[9]
                old_index = int.from_bytes(display[position_at:position_at + size], "big")
                key = (matrix_index, old_index)
                if key not in remap:
                    scalar_size = visuals._component_scalar_size(position["format"])
                    offset = 32 + position["buffer"] + old_index * position["stride"]
                    point = tuple(visuals._position_scalar(
                        raw, offset + axis * scalar_size,
                        component_format=position["format"], fractional_bits=position["frac"],
                    ) for axis in range(3))
                    if matrix_index == 3:
                        point = visuals._transform_point_matrix(delta, point)
                    remap[key] = len(positions)
                    positions.append(point)
                index = remap[key]
                if index >= 1 << (size * 8):
                    raise ValueError("native snapshot exceeds its position-index width")
                display[position_at:position_at + size] = index.to_bytes(size, "big")
                display[matrix_at] = 0
                vertex_count += 1

        position_offset = append(b"".join(struct.pack(">3f", *point) for point in positions), 32)
        new_vdl = append(raw[32 + vdl:32 + vdl + len(entries) * 24])
        for index, entry in enumerate(entries):
            at = new_vdl + index * 24
            if entry["attr"] == 9:
                struct.pack_into(">I", data, at + 12, 4)  # GX_F32
                data[at + 16] = 0
                struct.pack_into(">H", data, at + 18, 12)
                pointer(at + 20, position_offset)
            else:
                pointer(at + 20, entry["buffer"])
        pointer(pobj + 8, new_vdl)
        pointer(pobj + 16, append(display, 32))
        pointer(pobj + 20, 0)
        baked.append({"pobj": pobj, "owner_jobj": owner, "bound_jobj": joint,
                      "vertex_count": vertex_count, "primitive_count": primitive_count,
                      "position_count": len(positions)})

    data.extend(bytes((-len(data)) % 32))
    result = bytearray(raw[:32]) + data
    result.extend(b"".join(struct.pack(">I", offset) for offset in sorted(relocs)))
    result.extend(tail)
    result.extend(bytes((-len(result)) % 32))
    struct.pack_into(">3I", result, 0, len(result), len(data), len(relocs))
    return bytes(result), {"schema": "melee.native_base_snapshot_bake/v1", "meshes": baked}
