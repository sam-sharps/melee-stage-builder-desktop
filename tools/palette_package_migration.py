"""Prove a GRCS-v5 rebuild only adds dormant editor prototypes.

This compares package bytes, never build-summary names. External visual DAT
contents are outside GRCS and must be verified by the caller's build pipeline.
This module does not read or write memory cards or modify package files.
"""
from __future__ import annotations

import hashlib
import math
import struct
from collections import defaultdict
from dataclasses import dataclass

from tools import meta_stage_compiler as fmt


class PaletteExpansionError(ValueError):
    """The two binaries cannot prove a safe palette-only identity migration."""


def _require(condition, message):
    if not condition:
        raise PaletteExpansionError(message)


def _exact(values):
    # Preserve finite IEEE-754 bits, including signed zero, instead of making
    # approximate geometry comparisons at a saved-data compatibility boundary.
    result = []
    for value in values:
        if isinstance(value, float):
            _require(math.isfinite(value), "package contains a non-finite coordinate")
            value = struct.pack(">f", value)
        result.append(value)
    return tuple(result)


def _stable_hash(text):
    return int.from_bytes(hashlib.sha1(text.encode("utf-8")).digest()[:4], "big")


@dataclass
class _Package:
    stage_hash: int
    metadata: tuple
    spawns: tuple
    respawns: tuple
    components: dict
    rows: dict
    visuals: dict
    motions: dict
    unowned_lines: tuple
    blast: tuple


def _parse(data: bytes) -> _Package:
    _require(isinstance(data, bytes) and len(data) >= fmt.HEADER_SIZE, "truncated GRCS header")
    header = struct.unpack_from(fmt.HEADER_FORMAT, data)
    _require(header[:3] == (fmt.GRCS_MAGIC, 5, fmt.HEADER_SIZE), "only GRCS version 5 is supported")
    _require(header[3] == len(data), "GRCS total size differs from binary length")
    counts, offsets = header[4:13], header[16:28]
    _require(header[13:16] == (0, 0, 0), "unsupported GRCS header flags or reserved fields")
    _require(offsets[0] == fmt.HEADER_SIZE and offsets[-1] == len(data), "invalid GRCS section extent")
    _require(all(a <= b for a, b in zip(offsets, offsets[1:]))
             and all(offset % 4 == 0 for offset in offsets), "invalid GRCS section layout")
    formats = [fmt.METADATA_FORMAT, fmt.COMPONENT_FORMAT, fmt.VISUAL_FORMAT,
               fmt.VERTEX_FORMAT, fmt.LINE_FORMAT, fmt.MOTION_FORMAT,
               fmt.MOTION_POINT_FORMAT, fmt.SPAWN_FORMAT, fmt.SPAWN_FORMAT,
               fmt.STRING_RECORD_FORMAT]
    sections = []
    for index, (record_format, count) in enumerate(zip(formats, (1, *counts), strict=True)):
        size = struct.calcsize(record_format)
        end = offsets[index] + size * count
        _require(end <= offsets[index + 1] and offsets[index + 1] - end <= 3,
                 f"invalid GRCS section {index} size")
        _require(not any(data[end:offsets[index + 1]]), "nonzero GRCS section padding")
        rows = [struct.unpack_from(record_format, data, offsets[index] + row * size)
                for row in range(count)]
        for row in rows:
            _exact(row)
        sections.append(rows)
    metadata, components, visuals, vertices, lines, motions, points, spawns, respawns, strings = sections
    string_data = data[offsets[10]:offsets[11]]
    string_values = {}
    cursor = 0
    for offset, length in strings:
        _require(offset == cursor and offset + length < len(string_data), "invalid GRCS string record")
        raw = string_data[offset:offset + length]
        _require(b"\0" not in raw and string_data[offset + length] == 0, "invalid GRCS string terminator")
        try:
            string_values[offset] = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PaletteExpansionError("invalid UTF-8 package string") from exc
        cursor = offset + length + 1
    _require(len(string_data) - cursor <= 3 and not any(string_data[cursor:]), "unrecognized GRCS string data")
    used_strings = set()

    def string(offset):
        _require(offset in string_values, "reference outside declared string records")
        used_strings.add(offset)
        return string_values[offset]

    meta = metadata[0]
    stage_id, stage_name, base_stage = (string(offset) for offset in meta[:3])
    _require(meta[3] == 0 and meta[12] == _stable_hash(stage_id), "invalid stage identity or metadata flags")
    names, hash_names, prototype_hashes = [], {}, {}
    for row in components:
        name, prototype = string(row[1]), string(row[16])
        _require(name and row[0] == _stable_hash(name), "invalid component identity")
        _require(row[15] == _stable_hash(prototype), "invalid prototype identity")
        _require(row[0] not in hash_names, "duplicate or ambiguous component identity")
        _require(prototype_hashes.get(row[15], prototype) == prototype, "ambiguous prototype hash")
        hash_names[row[0]], prototype_hashes[row[15]] = name, prototype
        names.append(name)
        _require(row[3] in fmt.COMPONENT_KIND_IDS.values()
                 and row[4] & ~(0x3FF | fmt.FLAG_EDITOR_HAZARD) == 0,
                 "unknown component kind or flags")
    line_keys, used_lines = {}, set()
    component_line_indices = defaultdict(list)
    for line_index, row in enumerate(lines):
        _require(row[6] == fmt.NO_INDEX or row[6] < len(components), "collision owner out of bounds")
        component_line_indices[row[6]].append(line_index)
    for index, row in enumerate(components):
        first, count = row[6:8]
        _require((first == fmt.NO_INDEX) == (count == 0), "invalid component collision range")
        owned = component_line_indices[index]
        # Collision is grouped by direction, so an owner's rows need not be
        # contiguous. Its count and first index must agree with row ownership.
        _require(len(owned) == count and (not owned or owned[0] == first),
                 "mismatched collision ownership")
        for ordinal, line_index in enumerate(owned):
            used_lines.add(line_index)
            line_keys[line_index] = (names[index], ordinal)
    unowned = []
    for index, row in enumerate(lines):
        _require(row[7] == 0, "unknown collision-line reserved flags")
        if index not in used_lines:
            _require(row[6] == fmt.NO_INDEX, "unclaimed component collision line")
            line_keys[index] = ("", len(unowned))
            unowned.append(index)
    incidence = defaultdict(list)
    for index, row in enumerate(lines):
        for endpoint in range(2):
            vertex = row[endpoint]
            _require(vertex < len(vertices), "collision vertex reference out of bounds")
            incidence[vertex].append((line_keys[index], endpoint))
    _require(len(incidence) == len(vertices), "unreferenced collision vertices cannot be migrated")
    vertex_keys = {index: (_exact(vertex), tuple(sorted(incidence[index])))
                   for index, vertex in enumerate(vertices)}

    def neighbor(index):
        _require(index == -1 or index in line_keys, "collision adjacency reference out of bounds")
        return None if index == -1 else line_keys[index]

    canonical_lines = {
        index: (vertex_keys[row[0]], vertex_keys[row[1]], row[2], row[3],
                neighbor(row[4]), neighbor(row[5]), line_keys[index][0])
        for index, row in enumerate(lines)
    }
    canonical, row_map, visual_map, motion_map = {}, {}, {}, {}
    used_visuals, used_motions, used_points = set(), set(), set()
    for index, row in enumerate(components):
        name = names[index]
        visual_key = None
        if row[5] != fmt.NO_INDEX:
            vi = row[5]
            _require(vi < len(visuals) and vi not in used_visuals, "invalid or shared visual index")
            visual = visuals[vi]
            _require(visual[0] == index and visual[1] in fmt.VISUAL_KIND_IDS.values()
                     and visual[8:] == (0, 0), "invalid visual ownership or reserved fields")
            used_visuals.add(vi)
            visual_key = (visual[1], string(visual[2]), string(visual[3]), *_exact(visual[4:]))
            visual_map[name] = visual
        _require(bool(row[4] & fmt.FLAG_VISUAL_ENABLED) == (visual_key is not None), "visual flag disagrees with reference")
        _require(bool(row[4] & fmt.FLAG_COLLISION_ENABLED) == bool(row[7]), "collision flag disagrees with reference")
        motion_key = None
        if row[8] != fmt.NO_INDEX:
            mi = row[8]
            _require(mi < len(motions) and mi not in used_motions, "invalid or shared motion index")
            motion = motions[mi]
            _require(motion[0] == index and motion[1] in (1, 2) and motion[2] >= 2
                     and motion[3] < motion[2] and motion[10] == 0, "invalid motion contract")
            first, count = motion[8:10]
            _require((motion[1] == 1 and first == count == 0)
                     or (motion[1] == 2 and 2 <= count <= 4 and first + count <= len(points)),
                     "invalid motion point range")
            point_indices = set(range(first, first + count))
            _require(not used_points.intersection(point_indices), "shared motion point ranges")
            used_points.update(point_indices)
            used_motions.add(mi)
            motion_key = (*_exact(motion[1:8]), tuple(_exact(point) for point in points[first:first + count]))
            motion_map[name] = motion
        fields = list(_exact(row))
        for field in (1, 2, 12, 16):
            fields[field] = string(row[field])
        # Table row numbers are relocations; all other component fields,
        # including visual wrapper locators, remain exact compatibility data.
        for field in (5, 6, 7, 8):
            fields[field] = None
        component_lines = tuple(canonical_lines[line_index] for line_index in component_line_indices[index])
        canonical[name] = (tuple(fields), visual_key, component_lines, motion_key)
        row_map[name] = row
    _require(len(used_visuals) == len(visuals) and len(used_motions) == len(motions)
             and len(used_points) == len(points), "unclaimed visual or motion records")
    _require(used_strings == set(string_values), "unclaimed package strings")
    return _Package(
        stage_hash=meta[12], metadata=(stage_id, stage_name, base_stage, *_exact(meta[3:])),
        spawns=tuple(_exact(row) for row in spawns), respawns=tuple(_exact(row) for row in respawns),
        components=canonical, rows=row_map, visuals=visual_map, motions=motion_map,
        unowned_lines=tuple(canonical_lines[index] for index in unowned), blast=meta[8:12],
    )


def validate_palette_expansion(old: bytes, new: bytes) -> dict:
    """Return exact identity bindings, or raise for any unproved package change.

    Existing components may move between table rows, but their names, prototypes,
    geometry, materials, visual records, wrapper locators, motion and adjacency
    must match exactly. New records must belong only to dormant prototypes.
    """
    before, after = _parse(old), _parse(new)
    _require(before.metadata == after.metadata, "stage metadata or bounds changed")
    _require(before.spawns == after.spawns and before.respawns == after.respawns,
             "spawn or respawn points changed")
    _require(before.unowned_lines == after.unowned_lines, "unowned stage collision changed")
    for name, component in before.components.items():
        _require(name in after.components, f"existing component removed: {name}")
        _require(component == after.components[name], f"existing component contract changed: {name}")
    added = sorted(after.components.keys() - before.components.keys())
    required_flags = (fmt.FLAG_VISUAL_ENABLED | fmt.FLAG_EDITOR_WRAPPER | fmt.FLAG_EDITOR_PALETTE)
    for name in added:
        row = after.rows[name]
        prototype = after.components[name][0][16]
        actor = row[3] == fmt.COMPONENT_KIND_IDS["actor"]
        valid_kind = (actor and bool(row[4] & fmt.FLAG_EDITOR_HAZARD)
                      and not row[4] & fmt.FLAG_COLLISION_ENABLED and row[7] == 0) or (
                          row[3] == fmt.COMPONENT_KIND_IDS["gameplay"]
                          and bool(row[4] & fmt.FLAG_COLLISION_ENABLED)
                          and not row[4] & fmt.FLAG_EDITOR_HAZARD)
        _require(name == f"__editor_palette__{prototype}" and valid_kind
                 and row[4] & required_flags == required_flags
                 and not row[4] & fmt.FLAG_DECORATIVE
                 and row[19] != fmt.NO_INDEX and row[20] != fmt.NO_INDEX,
                 f"added component is not a dormant palette prototype: {name}")
        for line in after.components[name][2]:
            _require(all(neighbor is None or neighbor[0] == name for neighbor in line[4:6]),
                     f"new palette collision connects outside its prototype: {name}")
        visual = after.visuals[name]
        radius = math.hypot(visual[4], visual[5]) / 2
        positions = [(row[9], row[10])]
        motion = after.motions.get(name)
        if motion:
            positions.extend([(motion[4], motion[5]), (motion[6], motion[7])])
            positions.extend(struct.unpack(">ff", b"".join(point))
                             for point in after.components[name][3][-1])
        left, right, top, bottom = after.blast
        # Every route point must stay outside the same side of the blast zone;
        # checking individual endpoints alone could accept a crossing route.
        _require(any((all(x + radius < left for x, y in positions),
                      all(x - radius > right for x, y in positions),
                      all(y + radius < bottom for x, y in positions),
                      all(y - radius > top for x, y in positions))),
                 f"new palette prototype is not isolated offstage: {name}")
    return {
        "stage_id_hash": f"{before.stage_hash:08x}",
        "old_sha1": hashlib.sha1(old).hexdigest(), "new_sha1": hashlib.sha1(new).hexdigest(),
        "package_version": 5, "identity_version": 1,
        "proof": {"schema": "melee.palette_package_expansion/v1",
                  "preserved_components": len(before.components), "added_palette_components": added},
    }
