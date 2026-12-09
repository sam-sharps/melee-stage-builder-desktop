"""Bake reviewed source scenery envelopes without importing native callbacks.

The original archive and its offsets stay authoritative. New rigid buffers are
appended in memory; only the eight reviewed Kongo river PObjs are redirected.
Both inventory and component extraction consume exactly this prepared archive.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import math
import struct

KONGO_SOURCE_SHA1 = "35ca23a827ec23571402e459f5cf3c040d0d8295"
KONGO_RIVER_JOINTS = (0x6DC58, 0x6E2D8)


def _inverse_affine(matrix):
    a, b, c = (row[:3] for row in matrix[:3])
    cof = ((b[1]*c[2]-b[2]*c[1], a[2]*c[1]-a[1]*c[2], a[1]*b[2]-a[2]*b[1]),
           (b[2]*c[0]-b[0]*c[2], a[0]*c[2]-a[2]*c[0], a[2]*b[0]-a[0]*b[2]),
           (b[0]*c[1]-b[1]*c[0], a[1]*c[0]-a[0]*c[1], a[0]*b[1]-a[1]*b[0]))
    determinant = sum(a[index] * cof[index][0] for index in range(3))
    if abs(determinant) < 1e-12:
        raise ValueError("Scenery bind pose has a singular matrix")
    rows = [tuple(value / determinant for value in row) for row in cof]
    return tuple(row + (-sum(row[index] * matrix[index][3] for index in range(3)),)
                 for row in rows) + ((0., 0., 0., 1.),)


def _dat_from_bytes(raw):
    from dat_parser import DatFile
    dat = DatFile.__new__(DatFile)
    dat.raw = raw
    dat.filepath = "<prepared source scenery>"
    dat._parse_header()
    dat._parse_sections()
    return dat


@lru_cache(maxsize=2)
def prepare_source_visual_bytes(raw: bytes) -> bytes:
    if hashlib.sha1(raw).hexdigest() != KONGO_SOURCE_SHA1:
        return raw
    return _bake_kongo_river(raw)


def _bake_kongo_river(raw: bytes) -> bytes:
    from hyrule64_visuals import (_direct_size, _matrix_multiply, _position_buffer_points,
                                 _transform_point_matrix, _vtx_attr_entries,
                                 _world_matrices)
    dat = _dat_from_bytes(raw)
    root = dat.get_map_head().model_descs[1].joint_ptr
    worlds = _world_matrices(dat, root)
    data = bytearray(raw[32:32 + dat.data_block_size])
    relocations = {dat.u32(dat.data_block_size + index * 4)
                   for index in range(dat.reloc_count)}

    def alloc(payload, alignment=4):
        data.extend(b'\0' * (-len(data) % alignment))
        offset = len(data)
        data.extend(payload)
        return offset

    def pointer(offset, value):
        struct.pack_into('>I', data, offset, value)
        if value:
            relocations.add(offset)
        else:
            relocations.discard(offset)

    def envelope_matrices(pobj):
        matrices = []
        array = dat.u32(pobj + 0x14)
        for index in range(11):
            envelope = dat.u32(array + index * 4)
            if not envelope:
                return matrices
            if index == 10:
                raise ValueError('Scenery envelope exceeds ten GX matrices')
            weights = []
            for bone_index in range(32):
                joint = dat.u32(envelope + bone_index * 8)
                if not joint:
                    break
                weight = dat.f32(envelope + bone_index * 8 + 4)
                if joint not in worlds or not math.isfinite(weight) or weight < 0:
                    raise ValueError('Invalid scenery envelope joint or weight')
                weights.append((joint, weight))
            else:
                raise ValueError('Unterminated scenery envelope')
            if not weights or abs(sum(weight for _, weight in weights) - 1.) > 1e-5:
                raise ValueError('Scenery envelope weights must sum to one')
            # Match HSD PObjSetupEnvelopeMtx for a skeleton-root model: a rigid
            # influence stores joint-local positions, blended influences use
            # inverse bind matrices before their weighted world transforms.
            if weights[0][1] >= 1. - 1.1920929e-7:
                matrix = worlds[weights[0][0]]
            else:
                matrix = [[0.] * 4 for _ in range(4)]
                for joint, weight in weights:
                    bind_offset = dat.u32(joint + 0x38)
                    if not bind_offset:
                        raise ValueError('Blended scenery bone has no inverse bind matrix')
                    bind = tuple(tuple(dat.f32(bind_offset + row*16 + column*4)
                                       for column in range(4)) for row in range(3)) + ((0., 0., 0., 1.),)
                    world = _matrix_multiply(worlds[joint], bind)
                    for row in range(4):
                        for column in range(4):
                            matrix[row][column] += world[row][column] * weight
            matrices.append(matrix)
        raise ValueError('Unterminated scenery matrix array')

    baked_count = 0
    for joint in KONGO_RIVER_JOINTS:
        if dat.u32(joint + 4) & 6 != 6:
            raise ValueError('Reviewed river model is no longer an envelope skeleton root')
        inverse = _inverse_affine(worlds[joint])
        dobj = dat.u32(joint + 0x10)
        if dat.u32(dobj + 4):
            raise ValueError('Reviewed river model has an unexpected DObj sibling')
        pobj = dat.u32(dobj + 0x0C)
        while pobj:
            flags = dat.u16(pobj + 0x0C)
            if flags & 0x3000 != 0x2000:
                raise ValueError('Reviewed river PObj is not an envelope')
            entries = _vtx_attr_entries(dat, dat.u32(pobj + 8))
            if ([entry['attr'] for entry in entries] not in ([0, 9, 13, 255], [0, 9, 11, 13, 255])
                    or entries[0]['type'] != 1 or entries[1]['type'] != 3
                    or entries[-2]['type'] != 3
                    or (len(entries) == 5 and entries[2]['type'] != 1)):
                raise ValueError('Reviewed river vertex format changed')
            color_size = _direct_size(entries[2]) if len(entries) == 5 else 0
            vertex_size = 5 + color_size
            matrices = [_matrix_multiply(inverse, matrix) for matrix in envelope_matrices(pobj)]
            cursor = 32 + dat.u32(pobj + 0x10)
            end = cursor + dat.u16(pobj + 0x0E) * 32
            display = bytearray()
            positions, indices = [], {}
            while cursor < end and raw[cursor]:
                command, count = struct.unpack_from('>BH', raw, cursor)
                cursor += 3
                if command & 0xF8 not in (0x80, 0x90, 0x98, 0xA0) or cursor + count*vertex_size > end:
                    raise ValueError('Unsupported scenery display-list command')
                display += struct.pack('>BH', command, count)
                for _ in range(count):
                    matrix_index, position_index = struct.unpack_from('>BH', raw, cursor)
                    tail = raw[cursor + 3:cursor + vertex_size]
                    cursor += vertex_size
                    if matrix_index % 3 or matrix_index // 3 >= len(matrices):
                        raise ValueError('Invalid scenery GX matrix index')
                    key = (matrix_index, position_index)
                    if key not in indices:
                        point = _position_buffer_points(raw, entries[1], position_index)[position_index]
                        transformed = _transform_point_matrix(matrices[matrix_index // 3], point)
                        if not all(math.isfinite(value) for value in transformed):
                            raise ValueError('Non-finite scenery bind-pose position')
                        indices[key] = len(positions)
                        positions.append(transformed)
                    display += struct.pack('>H', indices[key]) + tail
            display.extend(b'\0' * (-len(display) % 32))
            position_offset = alloc(b''.join(struct.pack('>3f', *point) for point in positions), 32)
            display_offset = alloc(display, 32)
            old_vdl = dat.u32(pobj + 8)
            vdl = bytearray(raw[32 + old_vdl + 24:32 + old_vdl + len(entries)*24])
            struct.pack_into('>II', vdl, 8, 1, 4)  # XYZ float positions
            struct.pack_into('>B', vdl, 0x10, 0)
            struct.pack_into('>H', vdl, 0x12, 12)
            struct.pack_into('>I', vdl, 0x14, position_offset)
            vdl_offset = alloc(vdl)
            for entry_index in range(len(entries) - 1):
                value = struct.unpack_from('>I', vdl, entry_index*24 + 20)[0]
                pointer(vdl_offset + entry_index*24 + 20, value)
            pointer(pobj + 8, vdl_offset)
            pointer(pobj + 0x10, display_offset)
            pointer(pobj + 0x14, 0)
            struct.pack_into('>HH', data, pobj + 0x0C, flags & ~0x3000, len(display)//32)
            baked_count += 1
            pobj = dat.u32(pobj + 4)
        struct.pack_into('>I', data, joint + 4, dat.u32(joint + 4) & ~6)
    if baked_count != 8:
        raise ValueError('Reviewed Kongo river must contain exactly eight meshes')
    data.extend(b'\0' * (-len(data) % 32))
    result = bytearray(raw[:32]) + data
    result += b''.join(struct.pack('>I', offset) for offset in sorted(relocations))
    result += raw[dat.root_table_start:]
    struct.pack_into('>III', result, 0, len(result), len(data), len(relocations))
    return bytes(result)
