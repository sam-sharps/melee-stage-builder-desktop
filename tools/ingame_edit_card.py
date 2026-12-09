#!/usr/bin/env -S uv run python
"""Inspect or extract Melee Stage Builder derivatives from GameCube cards."""

from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import math
import re
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STAGE_EDITOR = Path(__file__).resolve().parents[1] / "stage-editor"
if str(STAGE_EDITOR) not in sys.path:
    sys.path.insert(0, str(STAGE_EDITOR))

from component_shape import (SHAPE_MAX_POINTS, SHAPE_MAX_TRIANGLES,
                             SHAPE_HELPER_BYTES, SHAPE_HELPER_FLAG,
                             normalize_shape, shape_helper_mask, shape_helpers_from_mask)


BLOCK_SIZE = 0x2000
SYSTEM_BLOCK_COUNT = 5
BAT_MAP_OFFSET = 0x0A
BAT_FREE_ENTRY = 0x0000
BAT_CHAIN_END = 0xFFFF
BAT_MAP_ENTRY_COUNT = (BLOCK_SIZE - BAT_MAP_OFFSET) // 2
DIRECTORY_ENTRY_SIZE = 0x40
DIRECTORY_ENTRY_COUNT = 0x7F
EDITOR_FILENAME = b"MeleeStageBuilder"
EDITOR_MAGIC = b"MSBE"
EDITOR_VERSION = 13
COMPATIBLE_EDITOR_VERSION_V12 = 12
COMPATIBLE_EDITOR_VERSION_V11 = 11
COMPATIBLE_EDITOR_VERSION_V10 = 10
COMPATIBLE_EDITOR_VERSION_V9 = 9
COMPATIBLE_EDITOR_VERSION_V8 = 8
COMPATIBLE_EDITOR_VERSION_V7 = 7
COMPATIBLE_EDITOR_VERSION_V6 = 6
COMPATIBLE_EDITOR_VERSION_V5 = 5
COMPATIBLE_EDITOR_VERSION_V4 = 4
COMPATIBLE_EDITOR_VERSION_V3 = 3
COMPATIBLE_EDITOR_VERSION = 2
LEGACY_EDITOR_VERSION = 1
EDITOR_HEADER_SIZE = 64
EDITOR_RECORD_SIZE = 80
EDITOR_MAX_RECORDS = 384
EDITOR_MAX_FAVORITES = 128
EDITOR_MAX_CATALOG = 32
EDITOR_MAX_CATALOG_ORDER = 128
EDITOR_CATALOG_ENTRY_SIZE = 32
EDITOR_MAX_MUSIC = 128
EDITOR_MAX_MUSIC_TRACKS = 16
EDITOR_MUSIC_ENTRY_SIZE = 72
EDITOR_MAX_RANDOM_DISABLED = 128
EDITOR_MAX_NAMES = 128
EDITOR_NAME_LENGTH = 32
EDITOR_NAME_ENTRY_SIZE = 36
EDITOR_MOTION_ENTRY_SIZE = 44
PROPERTY_MOTION = 0x00020000
PROPERTY_SHAPE = 0x00040000
PROPERTY_COLLISION_KINDS = 0x00080000
COLLISION_KIND_MAX_ENTRIES = 64
EDITOR_IDENTITY_VERSION = 1

PROPERTY_NAMES = {
    0x00000001: "position",
    0x00000002: "rotation",
    0x00000004: "scale",
    0x00000008: "hidden",
    0x00000010: "drop_through",
    0x00000020: "left_ledge",
    0x00000040: "right_ledge",
    0x00000080: "techable",
    0x00000100: "material",
    0x00000200: "traction",
    0x00000400: "layer",
    0x00000800: "deleted",
    0x00001000: "blast_bounds",
    0x00002000: "owner",
    0x00004000: "is_base",
    0x00008000: "spawn",
    0x00010000: "respawn",
    PROPERTY_MOTION: "motion",
    PROPERTY_SHAPE: "shape",
    PROPERTY_COLLISION_KINDS: "collision_kinds",
}
PROPERTY_ALL_MASK = sum(PROPERTY_NAMES)
BOOLEAN_PROPERTIES = {
    0x00000008: "hidden",
    0x00000010: "drop_through",
    0x00000020: "left_ledge",
    0x00000040: "right_ledge",
    0x00000080: "techable",
    0x00000800: "deleted",
    0x00004000: "is_base",
    0x00008000: "spawn",
    0x00010000: "respawn",
}
BOOLEAN_PROPERTY_MASK = sum(BOOLEAN_PROPERTIES)
TRACTION_LEVELS = (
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


class CardFormatError(ValueError):
    """The input is not a safe, supported editor-card container."""


class LegacyCardFormatError(CardFormatError):
    """The card contains the intentionally unsupported v1 editor format."""


@dataclass(frozen=True)
class ExtractedEditorFile:
    data: bytes
    container: str
    metadata: dict[str, Any]


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from(">H", data, offset)[0]


def _s16(data: bytes, offset: int) -> int:
    return struct.unpack_from(">h", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _memory_card_checksums(data: bytes) -> tuple[int, int]:
    if len(data) % 2:
        raise CardFormatError("memory-card checksum area has odd length")
    checksum = 0
    inverse = 0
    for (word,) in struct.iter_unpack(">H", data):
        checksum = (checksum + word) & 0xFFFF
        inverse = (inverse + (word ^ 0xFFFF)) & 0xFFFF
    if checksum == 0xFFFF:
        checksum = 0
    if inverse == 0xFFFF:
        inverse = 0
    return checksum, inverse


def _valid_directory(block: bytes) -> bool:
    if len(block) != BLOCK_SIZE:
        return False
    expected = _memory_card_checksums(block[:0x1FC0])
    return expected == (_u16(block, 0x1FFC), _u16(block, 0x1FFE))


def _valid_bat(block: bytes) -> bool:
    if len(block) != BLOCK_SIZE:
        return False
    expected = _memory_card_checksums(block[4:])
    return expected == (_u16(block, 0), _u16(block, 2))


def _fs_copy_report(
    *,
    kind: str,
    index: int,
    block: bytes,
    valid: bool,
    counter_offset: int,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "kind": kind,
        "block": index,
        "valid": valid,
        "update_counter": _s16(block, counter_offset),
    }
    if kind == "directory":
        report["checksum"] = f"0x{_u16(block, 0x1FFC):04x}"
        report["inverse_checksum"] = f"0x{_u16(block, 0x1FFE):04x}"
    else:
        report["checksum"] = f"0x{_u16(block, 0):04x}"
        report["inverse_checksum"] = f"0x{_u16(block, 2):04x}"
        report["last_allocated_block"] = _u16(block, 0x08)
    return report


def _newest_signed_counter(
    candidates: list[tuple[int, bytes]],
    counter_offset: int,
) -> tuple[int, bytes]:
    if not candidates:
        raise CardFormatError("memory card has no checksum-valid filesystem copy")
    return max(candidates, key=lambda item: _s16(item[1], counter_offset))


def _bat_entry_offset(block: int) -> int:
    return BAT_MAP_OFFSET + 2 * (block - SYSTEM_BLOCK_COUNT)


def _bat_next_block(bat: bytes, block: int) -> int:
    return _u16(bat, _bat_entry_offset(block))


def _directory_entry_is_live(entry: bytes) -> bool:
    return entry[:4] != b"\xff\xff\xff\xff"


def _validate_raw_card_filesystem(
    *,
    directory: bytes,
    bat: bytes,
    card_blocks: int,
) -> dict[str, Any]:
    data_block_count = card_blocks - SYSTEM_BLOCK_COUNT
    if data_block_count <= 0 or data_block_count > BAT_MAP_ENTRY_COUNT:
        raise CardFormatError("raw memory card has an unsupported data-block count")

    owner_by_block: dict[int, int] = {}
    entry_chains: dict[int, list[int]] = {}
    live_entry_count = 0

    for entry_index in range(DIRECTORY_ENTRY_COUNT):
        start = entry_index * DIRECTORY_ENTRY_SIZE
        entry = directory[start : start + DIRECTORY_ENTRY_SIZE]
        if not _directory_entry_is_live(entry):
            continue

        live_entry_count += 1
        first_block = _u16(entry, 0x36)
        entry_block_count = _u16(entry, 0x38)
        if entry_block_count == 0:
            raise CardFormatError(
                f"directory entry {entry_index} has a zero block count"
            )
        if first_block < SYSTEM_BLOCK_COUNT or first_block >= card_blocks:
            raise CardFormatError(
                f"directory entry {entry_index} references invalid first block "
                f"{first_block}"
            )

        current = first_block
        entry_seen: set[int] = set()
        chain: list[int] = []
        for chain_index in range(entry_block_count):
            if current in entry_seen:
                raise CardFormatError(
                    f"directory entry {entry_index} BAT chain contains a loop"
                )
            if current < SYSTEM_BLOCK_COUNT or current >= card_blocks:
                raise CardFormatError(
                    f"directory entry {entry_index} BAT chain references "
                    f"invalid block {current}"
                )
            if current in owner_by_block:
                raise CardFormatError(
                    f"directory entry {entry_index} BAT chain overlaps "
                    f"directory entry {owner_by_block[current]} at block {current}"
                )

            entry_seen.add(current)
            owner_by_block[current] = entry_index
            chain.append(current)
            next_block = _bat_next_block(bat, current)

            if chain_index + 1 == entry_block_count:
                if next_block != BAT_CHAIN_END:
                    raise CardFormatError(
                        f"directory entry {entry_index} BAT chain does not "
                        "terminate at its directory block count"
                    )
            else:
                if next_block == BAT_CHAIN_END:
                    raise CardFormatError(
                        f"directory entry {entry_index} BAT chain ends before "
                        "its directory block count"
                    )
                if next_block == BAT_FREE_ENTRY:
                    raise CardFormatError(
                        f"directory entry {entry_index} BAT chain reaches a "
                        "free block before its directory block count"
                    )
                current = next_block

        entry_chains[entry_index] = chain

    allocated_blocks: set[int] = set()
    for block in range(SYSTEM_BLOCK_COUNT, card_blocks):
        next_block = _bat_next_block(bat, block)
        if next_block == BAT_FREE_ENTRY:
            continue
        if next_block != BAT_CHAIN_END and (
            next_block < SYSTEM_BLOCK_COUNT or next_block >= card_blocks
        ):
            raise CardFormatError(
                f"BAT allocated block {block} references invalid next block "
                f"{next_block}"
            )
        allocated_blocks.add(block)

    for bat_index in range(data_block_count, BAT_MAP_ENTRY_COUNT):
        offset = BAT_MAP_OFFSET + 2 * bat_index
        if _u16(bat, offset) != BAT_FREE_ENTRY:
            raise CardFormatError("BAT contains allocation data outside card size")

    expected_free_blocks = data_block_count - len(allocated_blocks)
    free_blocks = _u16(bat, 0x06)
    if free_blocks != expected_free_blocks:
        raise CardFormatError(
            "BAT free block count mismatch: "
            f"header says {free_blocks}, filesystem has {expected_free_blocks}"
        )

    orphaned_blocks = allocated_blocks - set(owner_by_block)
    if orphaned_blocks:
        preview = ", ".join(str(block) for block in sorted(orphaned_blocks)[:8])
        raise CardFormatError(
            "BAT allocates blocks not owned by live directory entries: "
            f"{preview}"
        )

    return {
        "live_entry_count": live_entry_count,
        "allocated_block_count": len(allocated_blocks),
        "free_block_count": expected_free_blocks,
        "reachable_block_count": len(owner_by_block),
        "entry_chains": {
            str(entry_index): chain
            for entry_index, chain in sorted(entry_chains.items())
        },
    }


def _decode_filename(raw: bytes) -> str:
    end = len(raw)
    for marker in (b"\0", b"\xff"):
        index = raw.find(marker)
        if index >= 0:
            end = min(end, index)
    return raw[:end].decode("ascii", errors="replace")


def _identity_metadata(
    *,
    game_code: str,
    maker_code: str,
    filename: str,
) -> dict[str, str]:
    return {
        "game_code": game_code,
        "maker_code": maker_code,
        "filename": filename,
        "qualified_name": f"{game_code}/{maker_code}/{filename}",
    }


def extract_from_gci(data: bytes) -> ExtractedEditorFile:
    if len(data) < DIRECTORY_ENTRY_SIZE + BLOCK_SIZE:
        raise CardFormatError("GCI is shorter than its directory entry and one block")
    entry = data[:DIRECTORY_ENTRY_SIZE]
    filename = _decode_filename(entry[0x08:0x28])
    if filename != EDITOR_FILENAME.decode("ascii"):
        raise CardFormatError(
            f"GCI contains {filename!r}, expected {EDITOR_FILENAME.decode()!r}"
        )
    block_count = _u16(entry, 0x38)
    expected_size = DIRECTORY_ENTRY_SIZE + block_count * BLOCK_SIZE
    if block_count == 0 or len(data) != expected_size:
        raise CardFormatError(
            f"GCI block count says {block_count}, expected {expected_size} bytes "
            f"but found {len(data)}"
        )
    game_code = entry[:4].decode("ascii", errors="replace")
    maker_code = entry[4:6].decode("ascii", errors="replace")
    return ExtractedEditorFile(
        data=data[DIRECTORY_ENTRY_SIZE:],
        container="gci",
        metadata={
            "game_code": game_code,
            "maker_code": maker_code,
            "filename": filename,
            "identity": _identity_metadata(
                game_code=game_code,
                maker_code=maker_code,
                filename=filename,
            ),
            "block_count": block_count,
        },
    )


def extract_from_raw_card(data: bytes) -> ExtractedEditorFile:
    if len(data) % BLOCK_SIZE or len(data) < 6 * BLOCK_SIZE:
        raise CardFormatError(
            "raw memory card size must be a whole number of 0x2000-byte blocks"
        )
    block_count = len(data) // BLOCK_SIZE
    directories = [
        (index, data[index * BLOCK_SIZE : (index + 1) * BLOCK_SIZE])
        for index in (1, 2)
    ]
    bats = [
        (index, data[index * BLOCK_SIZE : (index + 1) * BLOCK_SIZE])
        for index in (3, 4)
    ]
    directory_reports = [
        _fs_copy_report(
            kind="directory",
            index=index,
            block=block,
            valid=_valid_directory(block),
            counter_offset=0x1FFA,
        )
        for index, block in directories
    ]
    bat_reports = [
        _fs_copy_report(
            kind="bat",
            index=index,
            block=block,
            valid=_valid_bat(block),
            counter_offset=0x04,
        )
        for index, block in bats
    ]
    directory_index, directory = _newest_signed_counter(
        [item for item in directories if _valid_directory(item[1])],
        0x1FFA,
    )
    bat_index, bat = _newest_signed_counter(
        [item for item in bats if _valid_bat(item[1])],
        0x04,
    )
    filesystem_validation = _validate_raw_card_filesystem(
        directory=directory,
        bat=bat,
        card_blocks=block_count,
    )

    matching_entries: list[tuple[int, bytes]] = []
    for entry_index in range(DIRECTORY_ENTRY_COUNT):
        start = entry_index * DIRECTORY_ENTRY_SIZE
        entry = directory[start : start + DIRECTORY_ENTRY_SIZE]
        if entry[:4] == b"\xff\xff\xff\xff":
            continue
        if _decode_filename(entry[0x08:0x28]) == EDITOR_FILENAME.decode("ascii"):
            matching_entries.append((entry_index, entry))
    if not matching_entries:
        raise CardFormatError(
            f"raw card has no {EDITOR_FILENAME.decode()!r} directory entry"
        )
    if len(matching_entries) > 1:
        raise CardFormatError(
            f"raw card ambiguously contains {len(matching_entries)} editor files"
        )

    entry_index, entry = matching_entries[0]
    first_block = _u16(entry, 0x36)
    file_block_count = _u16(entry, 0x38)
    if (
        file_block_count == 0
        or first_block < SYSTEM_BLOCK_COUNT
        or first_block >= block_count
    ):
        raise CardFormatError("editor file has an invalid first block or block count")

    chunks: list[bytes] = []
    visited: set[int] = set()
    block_chain: list[int] = []
    current = first_block
    for chain_index in range(file_block_count):
        if current in visited:
            raise CardFormatError("editor file BAT chain contains a loop")
        if current < SYSTEM_BLOCK_COUNT or current >= block_count:
            raise CardFormatError(
                f"editor file BAT chain references invalid block {current}"
            )
        visited.add(current)
        block_chain.append(current)
        chunks.append(data[current * BLOCK_SIZE : (current + 1) * BLOCK_SIZE])
        next_block = _u16(bat, 0x0A + 2 * (current - SYSTEM_BLOCK_COUNT))
        if chain_index + 1 == file_block_count:
            if next_block != 0xFFFF:
                raise CardFormatError(
                    "editor file BAT chain does not end at its directory block count"
                )
        else:
            if next_block == 0xFFFF:
                raise CardFormatError(
                    "editor file BAT chain ends before its directory block count"
                )
            current = next_block

    game_code = entry[:4].decode("ascii", errors="replace")
    maker_code = entry[4:6].decode("ascii", errors="replace")
    filename = _decode_filename(entry[0x08:0x28])
    selected_directory = next(
        item for item in directory_reports if item["block"] == directory_index
    )
    selected_bat = next(item for item in bat_reports if item["block"] == bat_index)
    return ExtractedEditorFile(
        data=b"".join(chunks),
        container="raw_card",
        metadata={
            "card_blocks": block_count,
            "identity": _identity_metadata(
                game_code=game_code,
                maker_code=maker_code,
                filename=filename,
            ),
            "directory_copies": [
                {**item, "selected": item["block"] == directory_index}
                for item in directory_reports
            ],
            "bat_copies": [
                {**item, "selected": item["block"] == bat_index}
                for item in bat_reports
            ],
            "active_pair": {
                "directory_copy": directory_index,
                "bat_copy": bat_index,
                "directory_update_counter": selected_directory["update_counter"],
                "bat_update_counter": selected_bat["update_counter"],
                "update_counters_match": (
                    selected_directory["update_counter"]
                    == selected_bat["update_counter"]
                ),
                "chain_resolves": True,
                "filesystem_valid": True,
                "live_entry_count": filesystem_validation["live_entry_count"],
                "allocated_block_count": filesystem_validation[
                    "allocated_block_count"
                ],
                "free_block_count": filesystem_validation["free_block_count"],
                "reachable_block_count": filesystem_validation[
                    "reachable_block_count"
                ],
            },
            "directory_copy": directory_index,
            "bat_copy": bat_index,
            "directory_entry": entry_index,
            "game_code": game_code,
            "maker_code": maker_code,
            "filename": filename,
            "first_block": first_block,
            "block_count": file_block_count,
            "block_chain": block_chain,
            "block_chain_sorted": sorted(visited),
        },
    )


def extract_editor_file(data: bytes) -> ExtractedEditorFile:
    if data.startswith(EDITOR_MAGIC):
        return ExtractedEditorFile(
            data=data,
            container="editor_file",
            metadata={"byte_size": len(data)},
        )
    if (
        len(data) >= DIRECTORY_ENTRY_SIZE + BLOCK_SIZE
        and _decode_filename(data[0x08:0x28])
        == EDITOR_FILENAME.decode("ascii")
    ):
        return extract_from_gci(data)
    return extract_from_raw_card(data)


def _generation_is_newer(lhs: int, rhs: int) -> bool:
    difference = (lhs - rhs) & 0xFFFFFFFF
    return difference != 0 and difference < 0x80000000


def _property_list(mask: int) -> list[str]:
    return [
        name
        for bit, name in PROPERTY_NAMES.items()
        if mask & bit
    ]


def _validate_record(
    *,
    version: int = EDITOR_VERSION,
    stage_id: int,
    component_id: int,
    prototype_stage_id: int,
    prototype_component_id: int,
    property_mask: int,
    property_values: int,
    x: float,
    y: float,
    rotation: float,
    scale_x: float,
    scale_y: float,
    material: int,
    traction_code: int,
    layer: int,
    duplicate_ordinal: int,
    reserved: int,
    base_package_version: int,
    identity_version: int,
    package_sha1: bytes,
) -> None:
    if stage_id == 0:
        raise CardFormatError("editor record has zero stage id")
    if version == COMPATIBLE_EDITOR_VERSION and (
        property_mask & ~0xFFF or reserved != 0 or scale_x < 0
    ):
        raise CardFormatError("v2 editor record uses v3 fields")
    if version == COMPATIBLE_EDITOR_VERSION_V3 and property_mask & ~0x7FFF:
        raise CardFormatError("v3 editor record uses v4 fields")
    if version < 10 and property_mask & PROPERTY_MOTION:
        raise CardFormatError("legacy editor record uses v10 motion fields")
    if version < 12 and property_mask & PROPERTY_COLLISION_KINDS:
        raise CardFormatError("legacy editor record uses v12 collision-kind fields")
    if version < 11 and property_mask & PROPERTY_SHAPE:
        raise CardFormatError("legacy editor record uses v11 shape fields")
    if base_package_version == 0 or identity_version != EDITOR_IDENTITY_VERSION:
        raise CardFormatError("editor record has an invalid base identity")
    if package_sha1 == bytes(20):
        raise CardFormatError("editor record has an empty base package SHA-1")
    if property_mask in (0x00008000, 0x00010000):
        if (
            component_id != 0 or prototype_stage_id != 0
            or prototype_component_id != 0 or property_values != 0
            or rotation != 0 or scale_x != 0 or scale_y != 0
            or material != 0 or traction_code != 0 or layer != 0
            or not 0 <= duplicate_ordinal < 4 or reserved != 0
            or not all(math.isfinite(v) and -10000 <= v <= 10000 for v in (x, y))
        ):
            raise CardFormatError("editor record has invalid spawn point")
        return
    if property_mask == 0x00001000:
        if (
            component_id != 0 or prototype_stage_id != 0
            or prototype_component_id != 0 or property_values != 0
            or scale_y != 0 or material != 0 or traction_code != 0
            or layer != 0 or duplicate_ordinal != 0 or reserved != 0
            or not all(math.isfinite(v) for v in (x, y, rotation, scale_x))
            or x < -10000 or y > 10000 or scale_x < -10000 or rotation > 10000
            or y - x < 1 or rotation - scale_x < 1
        ):
            raise CardFormatError("editor record has invalid blast bounds")
        return
    if component_id == 0 or property_mask & 0x00019000:
        raise CardFormatError("editor record has invalid component id or bounds mask")
    if (not property_mask & 0x00002000 and reserved != 0) or reserved == component_id:
        raise CardFormatError("editor record has invalid owner")
    if property_mask & ~PROPERTY_ALL_MASK:
        raise CardFormatError("editor record uses unknown property bits")
    if property_values & ~BOOLEAN_PROPERTY_MASK:
        raise CardFormatError("editor record stores non-boolean property values")
    if property_values & ~property_mask:
        raise CardFormatError("editor record values are outside its property mask")

    has_prototype_stage = prototype_stage_id != 0
    has_prototype_component = prototype_component_id != 0
    if has_prototype_stage != has_prototype_component:
        raise CardFormatError("editor record has incomplete clone prototype metadata")
    if not has_prototype_stage and duplicate_ordinal != 0:
        raise CardFormatError("editor record has clone ordinal without a prototype")

    if property_mask & 0x00000001:
        if not math.isfinite(x) or not math.isfinite(y):
            raise CardFormatError("editor record has nonfinite position")
    elif x != 0.0 or y != 0.0:
        raise CardFormatError("editor record has position values outside its mask")

    if property_mask & 0x00000002:
        if not math.isfinite(rotation):
            raise CardFormatError("editor record has nonfinite rotation")
    elif rotation != 0.0:
        raise CardFormatError("editor record has rotation value outside its mask")

    if property_mask & 0x00000004:
        if (
            not math.isfinite(scale_x)
            or not math.isfinite(scale_y)
            or scale_x == 0.0
            or scale_y <= 0.0
        ):
            raise CardFormatError("editor record has nonfinite or degenerate scale")
    elif scale_x != 0.0 or scale_y != 0.0:
        raise CardFormatError("editor record has scale values outside its mask")

    if (property_mask & 0x00000100) == 0 and material != 0:
        raise CardFormatError("editor record has material value outside its mask")
    if (property_mask & 0x00000200) == 0 and traction_code != 0:
        raise CardFormatError("editor record has traction value outside its mask")
    if (property_mask & 0x00000400) == 0 and layer != 0:
        raise CardFormatError("editor record has layer value outside its mask")


def _parse_record(data: bytes, version: int = EDITOR_VERSION) -> dict[str, Any]:
    (
        stage_id,
        component_id,
        prototype_stage_id,
        prototype_component_id,
        property_mask,
        property_values,
        x,
        y,
        rotation,
        scale_x,
        scale_y,
        material,
        traction_code,
        layer,
        duplicate_ordinal,
        reserved,
        base_package_version,
        identity_version,
        package_sha1,
    ) = struct.unpack(">IIIIIIfffffHHhHIHH20s", data)
    _validate_record(
        version=version,
        stage_id=stage_id,
        component_id=component_id,
        prototype_stage_id=prototype_stage_id,
        prototype_component_id=prototype_component_id,
        property_mask=property_mask,
        property_values=property_values,
        x=x,
        y=y,
        rotation=rotation,
        scale_x=scale_x,
        scale_y=scale_y,
        material=material,
        traction_code=traction_code,
        layer=layer,
        duplicate_ordinal=duplicate_ordinal,
        reserved=reserved,
        base_package_version=base_package_version,
        identity_version=identity_version,
        package_sha1=package_sha1,
    )
    boolean_values = {
        name: bool(property_values & bit)
        for bit, name in BOOLEAN_PROPERTIES.items()
        if property_mask & bit
    }
    return {
        "kind": {0x1000: "blast_bounds", 0x8000: "spawn", 0x10000: "respawn"}.get(
            property_mask, "component"
        ),
        "spawn_index": duplicate_ordinal if property_mask in (0x8000, 0x10000) else None,
        "spawn_point": {"x": x, "y": y} if property_mask in (0x8000, 0x10000) else None,
        "blast_bounds": (
            {"left": x, "right": y, "top": rotation, "bottom": scale_x}
            if property_mask == 0x1000 else None
        ),
        "owner_component_id_hash": f"{reserved:08x}" if reserved else None,
        "stage_id_hash": f"{stage_id:08x}",
        "component_id_hash": f"{component_id:08x}",
        "prototype_stage_id_hash": (
            f"{prototype_stage_id:08x}" if prototype_stage_id else None
        ),
        "prototype_component_id_hash": (
            f"{prototype_component_id:08x}" if prototype_component_id else None
        ),
        "duplicate_ordinal": duplicate_ordinal,
        "property_mask": f"0x{property_mask:08x}",
        "property_values": f"0x{property_values:08x}",
        "properties": _property_list(property_mask),
        "boolean_values": boolean_values,
        "transform": {
            "x": x,
            "y": y,
            "rotation": rotation,
            "scale_x": scale_x,
            "scale_y": scale_y,
        },
        "material": material,
        "traction_code": traction_code,
        "layer": layer,
        "base": {
            "package_version": base_package_version,
            "identity_version": identity_version,
            "package_sha1": package_sha1.hex(),
        },
    }


def _encoded_motion(record_index: int, motion: dict[str, Any]) -> bytes:
    """Encode the sparse v10 route, using offsets from the authored origin."""
    try:
        kind = {"static": 0, "linear": 1, "path": 2}[motion["type"]]
        points = motion.get("points", [])
        period = motion.get("period", 0)
        phase = motion.get("phase", 0)
        if (type(record_index) is not int or not 0 <= record_index < EDITOR_MAX_RECORDS
                or not isinstance(points, list) or len(points) > 4
                or type(period) is not int or type(phase) is not int):
            raise ValueError("invalid motion dimensions")
        if kind == 0:
            if points or period or phase:
                raise ValueError("static motion must be empty")
        elif (not 2 <= period <= 65535 or not 0 <= phase < period
              or (kind == 1 and len(points) != 2)
              or (kind == 2 and not 2 <= len(points) <= 4)):
            raise ValueError("invalid motion cycle or points")
        coordinates = [float(point[key]) for point in points for key in ("dx", "dy")]
        if not all(math.isfinite(value) and -20000 <= value <= 20000 for value in coordinates):
            raise ValueError("motion offsets must be finite and within 20000 units")
        return struct.pack(">HHBBHHH8f", record_index, 0, kind, len(points), period, phase, 0,
                           *coordinates, *([0.0] * (8 - len(coordinates))))
    except (KeyError, TypeError, ValueError, OverflowError, struct.error) as exc:
        raise CardFormatError(f"malformed motion override: {exc}") from exc


def _parse_motion(data: bytes) -> tuple[int, dict[str, Any]]:
    index, reserved, kind, count, period, phase, padding, *coords = struct.unpack(
        ">HHBBHHH8f", data)
    if reserved or padding or kind not in (0, 1, 2) or count > 4 or any(coords[count * 2:]):
        raise CardFormatError("motion entry has invalid type, count, or reserved bytes")
    motion = {"type": ("static", "linear", "path")[kind], "period": period,
              "phase": phase, "points": [{"dx": coords[i * 2], "dy": coords[i * 2 + 1]}
                                           for i in range(count)]}
    _encoded_motion(index, motion)
    return index, motion


def _encoded_shape(record_index: int, shape: dict[str, Any] | None) -> bytes:
    """Encode a sparse shape; zero counts explicitly reset package shape."""
    try:
        if type(record_index) is not int or not 0 <= record_index < EDITOR_MAX_RECORDS:
            raise ValueError("invalid record index")
        shape = normalize_shape(shape)
        if shape is None:
            return struct.pack(">4H", record_index, 0, 0, 0)
        points = b"".join(struct.pack(">4f", *point) for point in shape["points"])
        # Validate the exact float32 values the native decoder will receive.
        shape["points"] = [list(point) for point in struct.iter_unpack(">4f", points)]
        normalize_shape(shape)
        triangles = b"".join(struct.pack(">4B", *tri, 0) for tri in shape["triangles"])
        helpers = shape_helper_mask(shape) if shape.get("helpers") else b""
        count = len(shape["points"]) | (SHAPE_HELPER_FLAG if helpers else 0)
        return struct.pack(">4H", record_index, 0, count,
                           len(shape["triangles"])) + points + triangles + helpers
    except (KeyError, TypeError, ValueError, OverflowError, struct.error) as exc:
        raise CardFormatError(f"malformed shape override: {exc}") from exc


def _parse_shape(data: bytes, version: int = EDITOR_VERSION) -> tuple[int, dict[str, Any] | None, int]:
    if len(data) < 8:
        raise CardFormatError("truncated shape entry")
    index, reserved, points, triangles = struct.unpack_from(">4H", data)
    marked = bool(points & SHAPE_HELPER_FLAG)
    points &= ~SHAPE_HELPER_FLAG
    geometry_end = 8 + points * 16 + triangles * 4
    size = geometry_end + (SHAPE_HELPER_BYTES if marked else 0)
    if (reserved or (marked and (version < 13 or points == 0))
            or points > SHAPE_MAX_POINTS or triangles > SHAPE_MAX_TRIANGLES
            or size > len(data)):
        raise CardFormatError("shape entry has invalid dimensions or reserved bytes")
    if points == triangles == 0:
        return index, None, size
    shape = {"version": 1,
             "points": [list(point) for point in struct.iter_unpack(">4f", data[8:8 + points * 16])],
             "triangles": []}
    for a, b, c, padding in struct.iter_unpack(">4B", data[8 + points * 16:geometry_end]):
        if padding:
            raise CardFormatError("shape triangle has nonzero reserved byte")
        shape["triangles"].append([a, b, c])
    try:
        if marked:
            shape["version"] = 2
            shape["helpers"] = shape_helpers_from_mask(data[geometry_end:size], points)
        return index, normalize_shape(shape), size
    except (TypeError, ValueError) as exc:
        raise CardFormatError(f"malformed shape override: {exc}") from exc


def _encoded_collision_kinds(record_index: int, entries: list[dict[str, int]]) -> bytes:
    """Sparse original-package line IDs; absence is Auto, an empty group resets."""
    if not isinstance(entries, list) or len(entries) > COLLISION_KIND_MAX_ENTRIES:
        raise CardFormatError("collision kinds must contain at most 64 entries")
    output = bytearray(struct.pack(">HH", record_index, len(entries)))
    previous = -1
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"line_id", "kind"}:
            raise CardFormatError("collision-kind entry requires line_id and kind")
        line, kind = entry["line_id"], entry["kind"]
        if (type(line) is not int or not previous < line < 65535 or
                type(kind) is not int or not 1 <= kind <= 4):
            raise CardFormatError("collision kinds require sorted unique source lines and kinds 1..4")
        output += struct.pack(">HBB", line, kind, 0)
        previous = line
    return bytes(output)


def _parse_collision_kinds(data: bytes) -> tuple[int, list[dict[str, int]], int]:
    if len(data) < 4:
        raise CardFormatError("truncated collision-kind group")
    index, count = struct.unpack_from(">HH", data)
    size = 4 + count * 4
    if count > COLLISION_KIND_MAX_ENTRIES or size > len(data):
        raise CardFormatError("invalid collision-kind count or truncated entries")
    entries = []
    for offset in range(4, size, 4):
        line, kind, reserved = struct.unpack_from(">HBB", data, offset)
        if reserved:
            raise CardFormatError("collision-kind reserved byte must be zero")
        entries.append({"line_id": line, "kind": kind})
    _encoded_collision_kinds(index, entries)
    return index, entries, size


def parse_bank(bank: bytes, bank_index: int) -> dict[str, Any]:
    if len(bank) < EDITOR_HEADER_SIZE:
        raise CardFormatError(f"bank {bank_index} is shorter than its header")
    if bank[:4] != EDITOR_MAGIC:
        raise CardFormatError(f"bank {bank_index} has no MSBE magic")
    version = _u16(bank, 4)
    if version == LEGACY_EDITOR_VERSION:
        raise LegacyCardFormatError(
            "v1 editor bank found; v1 lacks base package identity and is not "
            "loaded or migrated automatically. Back up the card, then erase "
            "the old editor bank in-game to initialize v11."
        )
    if version not in (COMPATIBLE_EDITOR_VERSION, COMPATIBLE_EDITOR_VERSION_V3,
                       COMPATIBLE_EDITOR_VERSION_V4, COMPATIBLE_EDITOR_VERSION_V5,
                       COMPATIBLE_EDITOR_VERSION_V6, COMPATIBLE_EDITOR_VERSION_V7,
                       COMPATIBLE_EDITOR_VERSION_V8, COMPATIBLE_EDITOR_VERSION_V9,
                       COMPATIBLE_EDITOR_VERSION_V10, COMPATIBLE_EDITOR_VERSION_V11,
                       COMPATIBLE_EDITOR_VERSION_V12,
                       EDITOR_VERSION):
        raise CardFormatError(
            f"bank {bank_index} uses unsupported editor version {version}"
        )
    header_size = _u16(bank, 6)
    generation = _u32(bank, 8)
    bank_size = _u32(bank, 12)
    payload_size = _u32(bank, 16)
    record_count = _u16(bank, 20)
    stage_count = _u16(bank, 22)
    record_size = _u16(bank, 24)
    flags = _u16(bank, 26)
    payload_crc = _u32(bank, 28)
    header_crc = _u32(bank, 32)
    favorite_count = _u16(bank, 36) if version >= COMPATIBLE_EDITOR_VERSION_V5 else 0
    catalog_count = _u16(bank, 38) if version >= COMPATIBLE_EDITOR_VERSION_V6 else 0
    order_count = _u16(bank, 40) if version >= COMPATIBLE_EDITOR_VERSION_V6 else 0
    next_catalog_id = _u32(bank, 44) if version >= COMPATIBLE_EDITOR_VERSION_V6 else 0
    music_count = _u16(bank, 48) if version >= COMPATIBLE_EDITOR_VERSION_V7 else 0
    random_disabled_count = _u16(bank, 50) if version >= COMPATIBLE_EDITOR_VERSION_V8 else 0
    name_count = _u16(bank, 52) if version >= COMPATIBLE_EDITOR_VERSION_V9 else 0
    motion_count = _u16(bank, 54) if version >= 10 else 0
    collision_count = _u16(bank, 42) if version >= 12 else 0
    if collision_count > record_count:
        raise CardFormatError(f"bank {bank_index} has invalid collision-kind count")
    shape_count = _u16(bank, 58) if version >= 11 else 0
    shape_bytes = _u32(bank, 60) if version >= 11 else 0
    if shape_count > record_count or shape_bytes > len(bank) - EDITOR_HEADER_SIZE:
        raise CardFormatError(f"bank {bank_index} has invalid shape dimensions")
    if version >= 10 and (_u16(bank, 56) != EDITOR_MOTION_ENTRY_SIZE or motion_count > record_count):
        raise CardFormatError(f"bank {bank_index} has invalid motion dimensions")
    if header_size != EDITOR_HEADER_SIZE or bank_size != len(bank):
        raise CardFormatError(f"bank {bank_index} header size fields are inconsistent")
    if record_size != EDITOR_RECORD_SIZE or record_count > EDITOR_MAX_RECORDS:
        raise CardFormatError(f"bank {bank_index} has invalid record dimensions")
    if favorite_count > EDITOR_MAX_FAVORITES:
        raise CardFormatError(f"bank {bank_index} has too many favorites")
    if version == COMPATIBLE_EDITOR_VERSION_V5 and any(bank[38:EDITOR_HEADER_SIZE]):
        raise CardFormatError(f"bank {bank_index} has nonzero reserved header bytes")
    reserved_start = 64 if version >= 11 else (58 if version >= 10 else (54 if version >= COMPATIBLE_EDITOR_VERSION_V9 else (52 if version == COMPATIBLE_EDITOR_VERSION_V8 else (50 if version == COMPATIBLE_EDITOR_VERSION_V7 else 48))))
    if version >= COMPATIBLE_EDITOR_VERSION_V6 and ((version < 12 and any(bank[42:44])) or any(bank[reserved_start:EDITOR_HEADER_SIZE])):
        raise CardFormatError(f"bank {bank_index} has nonzero reserved header bytes")
    if catalog_count > EDITOR_MAX_CATALOG or order_count > EDITOR_MAX_CATALOG_ORDER:
        raise CardFormatError(f"bank {bank_index} exceeds catalog capacity")
    if music_count > EDITOR_MAX_MUSIC:
        raise CardFormatError(f"bank {bank_index} exceeds music capacity")
    if random_disabled_count > EDITOR_MAX_RANDOM_DISABLED:
        raise CardFormatError(f"bank {bank_index} exceeds random-stage capacity")
    if name_count > EDITOR_MAX_NAMES:
        raise CardFormatError(f"bank {bank_index} exceeds name capacity")
    fixed_size = (record_count * EDITOR_RECORD_SIZE + favorite_count * 4
                  + catalog_count * EDITOR_CATALOG_ENTRY_SIZE + order_count * 4
                  + music_count * EDITOR_MUSIC_ENTRY_SIZE
                  + random_disabled_count * 4 + name_count * EDITOR_NAME_ENTRY_SIZE
                  + motion_count * EDITOR_MOTION_ENTRY_SIZE + shape_bytes)
    collision_bytes = payload_size - fixed_size
    if (flags != 0 or collision_bytes < collision_count * 4 or
            (version < 12 and collision_bytes != 0) or
            (not collision_count and collision_bytes != 0)):
        raise CardFormatError(f"bank {bank_index} has invalid flags or payload size")
    if header_size + payload_size > len(bank):
        raise CardFormatError(f"bank {bank_index} payload extends past EOF")
    header = bytearray(bank[:header_size])
    header[32:36] = bytes(4)
    if zlib.crc32(header) & 0xFFFFFFFF != header_crc:
        raise CardFormatError(f"bank {bank_index} header CRC does not match")
    payload = bank[header_size : header_size + payload_size]
    if zlib.crc32(payload) & 0xFFFFFFFF != payload_crc:
        raise CardFormatError(f"bank {bank_index} payload CRC does not match")

    records = [
        _parse_record(
            payload[
                index * EDITOR_RECORD_SIZE : (index + 1) * EDITOR_RECORD_SIZE
            ], version
        )
        for index in range(record_count)
    ]
    favorite_keys = [
        _u32(payload, record_count * EDITOR_RECORD_SIZE + index * 4)
        for index in range(favorite_count)
    ]
    if any(key == 0 or (index and favorite_keys[index - 1] >= key)
           for index, key in enumerate(favorite_keys)):
        raise CardFormatError(f"bank {bank_index} favorites must be nonzero, unique, sorted hashes")
    identities: dict[str, tuple[int, int, str]] = {}
    seen_components: set[tuple[str, str, str | int]] = set()
    stage_counts: dict[str, int] = {}
    for record in records:
        stage_id = record["stage_id_hash"]
        stage_counts[stage_id] = stage_counts.get(stage_id, 0) + 1
        if stage_counts[stage_id] > 128 or len(stage_counts) > 32:
            raise CardFormatError(f"bank {bank_index} exceeds stage capacity")
        identity = (
            record["base"]["package_version"],
            record["base"]["identity_version"],
            record["base"]["package_sha1"],
        )
        if stage_id in identities and identities[stage_id] != identity:
            raise CardFormatError(
                f"bank {bank_index} mixes base identities for stage {stage_id}"
            )
        identities[stage_id] = identity
        key = (
            stage_id, record["kind"],
            record["spawn_index"] if record["kind"] in ("spawn", "respawn")
            else record["component_id_hash"],
        )
        if key in seen_components:
            raise CardFormatError(
                f"bank {bank_index} duplicates component {key[1]} in stage {key[0]}"
            )
        seen_components.add(key)
    if len(identities) != stage_count:
        raise CardFormatError(
            f"bank {bank_index} stage count does not match its records"
        )
    catalog_offset = record_count * EDITOR_RECORD_SIZE + favorite_count * 4
    order_offset = catalog_offset + catalog_count * EDITOR_CATALOG_ENTRY_SIZE
    order = [_u32(payload, order_offset + index * 4) for index in range(order_count)]
    if 0 in order or len(set(order)) != len(order):
        raise CardFormatError(f"bank {bank_index} catalog order has zero or duplicate IDs")
    catalog = []
    catalog_ids = set()
    for index in range(catalog_count):
        offset = catalog_offset + index * EDITOR_CATALOG_ENTRY_SIZE
        stage_id, package_id, package_version, identity_version, sha1 = struct.unpack_from(
            ">IIHH20s", payload, offset)
        hidden = stage_id == package_id
        if not stage_id or not package_id or stage_id in catalog_ids:
            raise CardFormatError(f"bank {bank_index} has invalid catalog stage identities")
        catalog_ids.add(stage_id)
        if hidden:
            if package_version or identity_version or any(sha1) or stage_id in order:
                raise CardFormatError(f"bank {bank_index} has invalid catalog tombstone")
        elif (not package_version or identity_version != EDITOR_IDENTITY_VERSION
              or not any(sha1) or stage_id not in order):
            raise CardFormatError(f"bank {bank_index} has invalid catalog package binding")
        stage_key = f"{stage_id:08x}"
        if stage_key in identities and (hidden or identities[stage_key] != (
                package_version, identity_version, sha1.hex())):
            raise CardFormatError(f"bank {bank_index} catalog conflicts with saved stage identity")
        catalog.append({
            "stage_id_hash": stage_key,
            "package_stage_id_hash": f"{package_id:08x}",
            "kind": "deleted" if hidden else "copy",
            "base": {"package_version": package_version,
                     "identity_version": identity_version, "package_sha1": sha1.hex()},
        })
    music = []
    previous_music_stage = 0
    deleted_stages = {entry["stage_id_hash"] for entry in catalog if entry["kind"] == "deleted"}
    music_offset = order_offset + order_count * 4
    for index in range(music_count):
        offset = music_offset + index * EDITOR_MUSIC_ENTRY_SIZE
        stage_id, mode, count, reserved = struct.unpack_from(">IBBH", payload, offset)
        keys = list(struct.unpack_from(">16I", payload, offset + 8))
        if stage_id <= previous_music_stage or f"{stage_id:08x}" in deleted_stages:
            raise CardFormatError(f"bank {bank_index} has invalid music stage identities")
        if (reserved or mode not in (1, 2) or count > EDITOR_MAX_MUSIC_TRACKS
                or (mode == 1 and count != 0) or (mode == 2 and count == 0)
                or any(keys[count:]) or 0 in keys[:count]
                or len(set(keys[:count])) != count):
            raise CardFormatError(f"bank {bank_index} has malformed music preferences")
        previous_music_stage = stage_id
        music.append({"stage_id_hash": f"{stage_id:08x}",
                      "mode": "random" if mode == 1 else "playlist",
                      "track_keys": [f"{key:08x}" for key in keys[:count]]})
    random_offset = music_offset + music_count * EDITOR_MUSIC_ENTRY_SIZE
    random_disabled = [_u32(payload, random_offset + index * 4)
                       for index in range(random_disabled_count)]
    if any(stage_id == 0 or (index and random_disabled[index - 1] >= stage_id)
           or f"{stage_id:08x}" in deleted_stages
           for index, stage_id in enumerate(random_disabled)):
        raise CardFormatError(f"bank {bank_index} has invalid random-stage identities")
    names = []
    previous_name_stage = 0
    name_offset = random_offset + random_disabled_count * 4
    for index in range(name_count):
        stage_id, raw_name = struct.unpack_from(">I32s", payload,
            name_offset + index * EDITOR_NAME_ENTRY_SIZE)
        if stage_id <= previous_name_stage or f"{stage_id:08x}" in deleted_stages:
            raise CardFormatError(f"bank {bank_index} has invalid name stage identities")
        name_bytes, separator, tail = raw_name.partition(b"\0")
        if not separator or any(tail):
            raise CardFormatError(f"bank {bank_index} has noncanonical name padding")
        try:
            name = name_bytes.decode("ascii")
        except UnicodeDecodeError as exc:
            raise CardFormatError("stage names must use SIS-safe ASCII") from exc
        _validate_stage_name(name)
        names.append({"stage_id_hash": f"{stage_id:08x}", "name": name})
        previous_name_stage = stage_id
    motion_offset = name_offset + name_count * EDITOR_NAME_ENTRY_SIZE
    expected_motion_indices = [index for index, record in enumerate(records)
                               if int(record["property_mask"], 16) & PROPERTY_MOTION]
    if len(expected_motion_indices) != motion_count:
        raise CardFormatError(f"bank {bank_index} motion table does not match record masks")
    for ordinal, expected_index in enumerate(expected_motion_indices):
        offset = motion_offset + ordinal * EDITOR_MOTION_ENTRY_SIZE
        record_index, motion = _parse_motion(payload[offset:offset + EDITOR_MOTION_ENTRY_SIZE])
        if record_index != expected_index:
            raise CardFormatError(f"bank {bank_index} motion table must follow record order")
        records[record_index]["motion"] = motion
    shape_offset = motion_offset + motion_count * EDITOR_MOTION_ENTRY_SIZE
    shape_end = shape_offset + shape_bytes
    expected_shape_indices = [index for index, record in enumerate(records)
                              if int(record["property_mask"], 16) & PROPERTY_SHAPE]
    if len(expected_shape_indices) != shape_count:
        raise CardFormatError(f"bank {bank_index} shape table does not match record masks")
    for expected_index in expected_shape_indices:
        record_index, shape, consumed = _parse_shape(payload[shape_offset:shape_end], version)
        if record_index != expected_index:
            raise CardFormatError(f"bank {bank_index} shape table must follow record order")
        records[record_index]["shape"] = shape
        shape_offset += consumed
    if shape_offset != shape_end:
        raise CardFormatError(f"bank {bank_index} shape table has trailing bytes")
    collision_offset = shape_end
    expected_collision_indices = [index for index, record in enumerate(records)
        if int(record["property_mask"], 16) & PROPERTY_COLLISION_KINDS]
    if len(expected_collision_indices) != collision_count:
        raise CardFormatError(f"bank {bank_index} collision table does not match record masks")
    for expected_index in expected_collision_indices:
        index, entries, consumed = _parse_collision_kinds(payload[collision_offset:])
        if index != expected_index:
            raise CardFormatError(f"bank {bank_index} collision table must follow record order")
        records[index]["collision_kinds"] = entries
        collision_offset += consumed
    if collision_offset != len(payload):
        raise CardFormatError(f"bank {bank_index} collision table has trailing bytes")
    return {
        "bank_index": bank_index,
        "version": version,
        "generation": generation,
        "bank_size": bank_size,
        "record_count": record_count,
        "stage_count": stage_count,
        "records": records,
        "favorite_count": favorite_count,
        "favorite_keys": [f"{key:08x}" for key in favorite_keys],
        "catalog_count": catalog_count,
        "catalog": catalog,
        "catalog_order": [f"{stage_id:08x}" for stage_id in order],
        "next_catalog_id": next_catalog_id,
        "music_count": music_count,
        "music": music,
        "name_count": name_count,
        "motion_count": motion_count,
        "collision_count": collision_count,
        "collision_bytes": collision_bytes,
        "shape_count": shape_count,
        "shape_bytes": shape_bytes,
        "names": names,
        "random_disabled_count": random_disabled_count,
        "random_disabled": [f"{stage_id:08x}" for stage_id in random_disabled],
    }


def parse_editor_file(data: bytes) -> dict[str, Any]:
    if len(data) < 2 * EDITOR_HEADER_SIZE or len(data) % 2:
        raise CardFormatError("editor file cannot be divided into two banks")
    bank_size = len(data) // 2
    banks: list[dict[str, Any]] = []
    legacy_errors: list[str] = []
    errors: list[str] = []
    for bank_index in range(2):
        bank = data[bank_index * bank_size : (bank_index + 1) * bank_size]
        try:
            banks.append(parse_bank(bank, bank_index))
        except LegacyCardFormatError as exc:
            legacy_errors.append(str(exc))
        except CardFormatError as exc:
            errors.append(str(exc))
    if not banks:
        if legacy_errors:
            raise LegacyCardFormatError(legacy_errors[0])
        raise CardFormatError("neither editor bank is valid: " + "; ".join(errors))
    active = banks[0]
    for candidate in banks[1:]:
        if _generation_is_newer(candidate["generation"], active["generation"]):
            active = candidate

    stages: dict[str, dict[str, Any]] = {}
    for record in active["records"]:
        stage_id = record["stage_id_hash"]
        stage = stages.setdefault(
            stage_id,
            {
                "stage_id_hash": stage_id,
                "base": record["base"],
                "records": [],
            },
        )
        stage["records"].append(record)
    for entry in active["catalog"]:
        if entry["kind"] != "copy":
            continue
        stage = stages.setdefault(entry["stage_id_hash"], {
            "stage_id_hash": entry["stage_id_hash"], "base": entry["base"], "records": [],
        })
        stage["package_stage_id_hash"] = entry["package_stage_id_hash"]
    return {
        "schema": "melee.stage_builder.card_extract/v1",
        "active_bank": active["bank_index"],
        "generation": active["generation"],
        "valid_banks": [bank["bank_index"] for bank in banks],
        "bank_errors": errors,
        "stage_count": len(stages),
        "record_count": len(active["records"]),
        "favorite_count": active["favorite_count"],
        "favorite_keys": active["favorite_keys"],
        "catalog_count": active["catalog_count"],
        "catalog": active["catalog"],
        "catalog_order": active["catalog_order"],
        "next_catalog_id": active["next_catalog_id"],
        "music_count": active["music_count"],
        "music": active["music"],
        "name_count": active["name_count"],
        "motion_count": active["motion_count"],
        "collision_count": active["collision_count"],
        "collision_bytes": active["collision_bytes"],
        "shape_count": active["shape_count"],
        "shape_bytes": active["shape_bytes"],
        "names": active["names"],
        "random_disabled_count": active["random_disabled_count"],
        "random_disabled": active["random_disabled"],
        "stages": list(stages.values()),
        "artifact_capability": {
            "kind": "versioned_derivative_edits",
            "preserves_all_record_fields": True,
            "full_stage_json_reconstruction": False,
            "authoring_stage_json_reconstruction": {
                "available_with": ["--build-summary", "--rehydrate-dir"],
                "schema": "melee.stage_builder.card_authoring_artifact/v1",
            },
            "note": (
                "Load the exact base package identified by stage hash, package "
                "version, identity version, and package SHA-1, then replay these "
                "component deltas. With --rehydrate-dir the extractor writes a "
                "merged authoring-stage JSON when the exact base stage source is "
                "present locally."
            ),
        },
    }


def _validate_stage_name(name: str) -> None:
    if (not isinstance(name, str) or not 1 <= len(name) < EDITOR_NAME_LENGTH
            or name != name.strip(" ")
            or any(not ("a" <= c <= "z" or "A" <= c <= "Z" or "0" <= c <= "9"
                       or c in " -") for c in name)):
        raise CardFormatError("stage name must be 1-31 letters, digits, spaces or hyphens without edge spaces")


def _encoded_bank(
    *,
    bank_size: int,
    generation: int,
    records: list[bytes],
    favorite_keys: list[int] | None = None,
    catalog: list[dict[str, Any]] | None = None,
    catalog_order: list[int | str] | None = None,
    next_catalog_id: int = 0,
    music: list[dict[str, Any]] | None = None,
    random_disabled: list[int | str] | None = None,
    names: list[dict[str, Any]] | None = None,
    motions: dict[int, dict[str, Any]] | None = None,
    shapes: dict[int, dict[str, Any] | None] | None = None,
    collision_kinds: dict[int, list[dict[str, int]]] | None = None,
) -> bytes:
    if bank_size < EDITOR_HEADER_SIZE:
        raise CardFormatError("editor bank is shorter than its header")
    if len(records) > EDITOR_MAX_RECORDS:
        raise CardFormatError("editor bank contains too many records")
    if any(len(record) != EDITOR_RECORD_SIZE for record in records):
        raise CardFormatError("editor bank contains a malformed record")

    favorite_keys = list(favorite_keys or [])
    if len(favorite_keys) > EDITOR_MAX_FAVORITES:
        raise CardFormatError("editor bank contains too many favorites")
    if any(type(key) is not int or not 0 < key <= 0xFFFFFFFF for key in favorite_keys):
        raise CardFormatError("favorite keys must be nonzero 32-bit hashes")
    if len(set(favorite_keys)) != len(favorite_keys):
        raise CardFormatError("favorite keys must be unique")
    favorite_keys.sort()
    payload = b"".join(records) + b"".join(struct.pack(">I", key) for key in favorite_keys)
    catalog = list(catalog or [])
    catalog_order = list(catalog_order or [])
    if len(catalog) > EDITOR_MAX_CATALOG or len(catalog_order) > EDITOR_MAX_CATALOG_ORDER:
        raise CardFormatError("editor bank exceeds catalog capacity")
    for entry in catalog:
        try:
            base = entry["base"]
            payload += struct.pack(">IIHH20s", int(_normalized_hash(entry["stage_id_hash"]), 16),
                int(_normalized_hash(entry["package_stage_id_hash"]), 16),
                base["package_version"], base["identity_version"], bytes.fromhex(base["package_sha1"]))
        except (KeyError, TypeError, ValueError, struct.error) as exc:
            raise CardFormatError("malformed catalog entry") from exc
        if len(bytes.fromhex(base["package_sha1"])) != 20:
            raise CardFormatError("catalog package SHA-1 must contain 20 bytes")
    try:
        payload += b"".join(struct.pack(">I", int(_normalized_hash(stage_id), 16))
                            for stage_id in catalog_order)
    except (TypeError, ValueError, struct.error) as exc:
        raise CardFormatError("malformed catalog order") from exc
    if type(next_catalog_id) is not int or not 0 <= next_catalog_id <= 0xFFFFFFFF:
        raise CardFormatError("invalid next catalog identity")
    music = list(music or [])
    if len(music) > EDITOR_MAX_MUSIC:
        raise CardFormatError("editor bank exceeds music capacity")
    music_entries = []
    for entry in music:
        try:
            stage_id = _music_hash(entry["stage_id_hash"])
            mode = {"random": 1, "playlist": 2}[entry["mode"]]
            keys = [_music_hash(key) for key in entry.get("track_keys", [])]
        except (KeyError, TypeError, ValueError) as exc:
            raise CardFormatError("malformed music preferences") from exc
        if (len(keys) > EDITOR_MAX_MUSIC_TRACKS or len(set(keys)) != len(keys)
                or (mode == 1 and keys) or (mode == 2 and not keys)):
            raise CardFormatError("malformed music track selection")
        music_entries.append((stage_id, mode, keys))
    music_entries.sort(key=lambda entry: entry[0])
    for stage_id, mode, keys in music_entries:
        payload += struct.pack(">IBBH16I", stage_id, mode, len(keys), 0,
                               *keys, *([0] * (EDITOR_MAX_MUSIC_TRACKS - len(keys))))
    random_disabled = list(random_disabled or [])
    if len(random_disabled) > EDITOR_MAX_RANDOM_DISABLED:
        raise CardFormatError("editor bank exceeds random-stage capacity")
    try:
        disabled_ids = [_music_hash(stage_id) for stage_id in random_disabled]
    except CardFormatError as exc:
        raise CardFormatError("random-stage identities must be nonzero 32-bit hashes") from exc
    if len(set(disabled_ids)) != len(disabled_ids):
        raise CardFormatError("random-stage identities must be unique")
    payload += b"".join(struct.pack(">I", stage_id) for stage_id in sorted(disabled_ids))
    names = list(names or [])
    if len(names) > EDITOR_MAX_NAMES:
        raise CardFormatError("editor bank exceeds name capacity")
    name_entries = []
    for entry in names:
        try:
            stage_id = _music_hash(entry["stage_id_hash"])
            name = entry["name"]
        except (KeyError, TypeError, ValueError) as exc:
            raise CardFormatError("malformed stage name") from exc
        _validate_stage_name(name)
        name_entries.append((stage_id, name))
    for stage_id, name in sorted(name_entries):
        payload += struct.pack(">I32s", stage_id, name.encode("ascii"))
    motions = motions or {}
    if any(type(index) is not int or not 0 <= index < len(records) for index in motions):
        raise CardFormatError("motion references an invalid record index")
    for index, motion in sorted(motions.items()):
        payload += _encoded_motion(index, motion)
    shapes = shapes or {}
    if any(type(index) is not int or not 0 <= index < len(records) for index in shapes):
        raise CardFormatError("shape references an invalid record index")
    shape_data = b"".join(_encoded_shape(index, shape) for index, shape in sorted(shapes.items()))
    has_helpers = any(shape is not None and shape.get("helpers") for shape in shapes.values())
    payload += shape_data
    collision_kinds = collision_kinds or {}
    if any(type(index) is not int or not 0 <= index < len(records) for index in collision_kinds):
        raise CardFormatError("collision kinds reference an invalid record index")
    payload += b"".join(_encoded_collision_kinds(index, entries)
                        for index, entries in sorted(collision_kinds.items()))
    if EDITOR_HEADER_SIZE + len(payload) > bank_size:
        raise CardFormatError("editor records and preferences do not fit in the existing bank")
    for record in records:
        _parse_record(record)
    stage_ids = {_u32(record, 0) for record in records}
    if 0 in stage_ids:
        raise CardFormatError("editor bank contains a zero stage identity")

    bank = bytearray(bank_size)
    struct.pack_into(
        ">4sHHIIIHHHHII",
        bank,
        0,
        EDITOR_MAGIC,
        EDITOR_VERSION if has_helpers else (COMPATIBLE_EDITOR_VERSION_V12
                                           if collision_kinds else COMPATIBLE_EDITOR_VERSION_V11),
        EDITOR_HEADER_SIZE,
        generation & 0xFFFFFFFF,
        bank_size,
        len(payload),
        len(records),
        len(stage_ids),
        EDITOR_RECORD_SIZE,
        0,
        zlib.crc32(payload) & 0xFFFFFFFF,
        0,
    )
    bank[EDITOR_HEADER_SIZE : EDITOR_HEADER_SIZE + len(payload)] = payload
    struct.pack_into(">H", bank, 36, len(favorite_keys))
    struct.pack_into(">HH", bank, 38, len(catalog), len(catalog_order))
    struct.pack_into(">H", bank, 42, len(collision_kinds))
    struct.pack_into(">I", bank, 44, next_catalog_id)
    struct.pack_into(">H", bank, 48, len(music))
    struct.pack_into(">H", bank, 50, len(random_disabled))
    struct.pack_into(">H", bank, 52, len(names))
    struct.pack_into(">HH", bank, 54, len(motions), EDITOR_MOTION_ENTRY_SIZE)
    struct.pack_into(">HI", bank, 58, len(shapes), len(shape_data))
    struct.pack_into(">I", bank, 32, zlib.crc32(bank[:EDITOR_HEADER_SIZE]) & 0xFFFFFFFF)
    encoded = bytes(bank)
    parse_bank(encoded, 0)
    return encoded


def _replace_editor_file(
    container_data: bytes,
    extracted: ExtractedEditorFile,
    editor_data: bytes,
) -> bytes:
    if len(editor_data) != len(extracted.data):
        raise CardFormatError("rewritten editor file changed its allocated size")
    if extracted.container == "editor_file":
        return editor_data
    if extracted.container == "gci":
        return container_data[:DIRECTORY_ENTRY_SIZE] + editor_data
    if extracted.container == "raw_card":
        chain = extracted.metadata.get("block_chain")
        if not isinstance(chain, list) or len(chain) * BLOCK_SIZE != len(editor_data):
            raise CardFormatError("raw card editor block chain is inconsistent")
        rewritten = bytearray(container_data)
        for index, raw_block in enumerate(chain):
            if not isinstance(raw_block, int):
                raise CardFormatError("raw card editor block chain is malformed")
            start = raw_block * BLOCK_SIZE
            rewritten[start : start + BLOCK_SIZE] = editor_data[
                index * BLOCK_SIZE : (index + 1) * BLOCK_SIZE
            ]
        return bytes(rewritten)
    raise CardFormatError(f"unsupported editor container: {extracted.container}")


def rebase_palette_packages(
    container_data: bytes, bindings: list[dict[str, Any]],
) -> tuple[bytes, dict[str, Any]]:
    """Rebind exact saved bases after a separately verified palette expansion.

    Callers must obtain bindings from the binary palette compatibility verifier.
    This changes no authored values, clone identities, or user preferences and
    retains the previous active bank as the recovery copy.
    """
    checked = {}
    for binding in bindings:
        try:
            stage_id = _normalized_hash(binding["stage_id_hash"])
            old_sha, new_sha = binding["old_sha1"], binding["new_sha1"]
            if (not stage_id or int(stage_id, 16) == 0
                    or any(not isinstance(s, str) or not re.fullmatch(r"[0-9a-f]{40}", s)
                           or s == "0" * 40 for s in (old_sha, new_sha))
                    or binding["identity_version"] != EDITOR_IDENTITY_VERSION
                    or not 0 < binding["package_version"] <= 65535):
                raise ValueError("invalid package binding")
            key = (stage_id, binding["package_version"], old_sha)
            if key in checked and checked[key] != new_sha:
                raise ValueError("conflicting package bindings")
            checked[key] = new_sha
        except (KeyError, TypeError, ValueError) as exc:
            raise CardFormatError(f"invalid palette migration: {exc}") from exc
    extracted = extract_editor_file(container_data)
    bank_size = len(extracted.data) // 2
    before = parse_editor_file(extracted.data)
    active = before["active_bank"]
    old_bank = extracted.data[active * bank_size:(active + 1) * bank_size]
    parsed = parse_bank(old_bank, active)
    catalog = deepcopy(parsed["catalog"])
    copies = {entry["stage_id_hash"]: entry["package_stage_id_hash"]
              for entry in catalog if entry["kind"] == "copy"}
    changed_stages = set()

    def replacement(stage_id, base):
        return checked.get((copies.get(stage_id, stage_id), base["package_version"],
                            base["package_sha1"]))

    records = []
    for index, record in enumerate(parsed["records"]):
        raw = bytearray(old_bank[EDITOR_HEADER_SIZE + index * EDITOR_RECORD_SIZE:
                                EDITOR_HEADER_SIZE + (index + 1) * EDITOR_RECORD_SIZE])
        new_sha = replacement(record["stage_id_hash"], record["base"])
        if new_sha and new_sha != record["base"]["package_sha1"]:
            if record.get("collision_kinds"):
                # Palette compatibility compares component-local geometry;
                # appending prototypes can still renumber global source lines.
                # Never silently retarget these IDs to another package's edges.
                raise CardFormatError(
                    "Cannot migrate saved per-segment collision kinds: the new package may renumber source lines. "
                    "Keep using the old matching stage pack, or reset those segments to Auto in-game before rebuilding. "
                    "The original card is unchanged."
                )
            raw[60:80] = bytes.fromhex(new_sha)
            changed_stages.add(record["stage_id_hash"])
        records.append(bytes(raw))
    for entry in catalog:
        if entry["kind"] != "copy":
            continue
        new_sha = replacement(entry["stage_id_hash"], entry["base"])
        if new_sha and new_sha != entry["base"]["package_sha1"]:
            entry["base"]["package_sha1"] = new_sha
            changed_stages.add(entry["stage_id_hash"])
    result = {"changed": bool(changed_stages), "stage_ids": sorted(changed_stages),
              "generation_before": before["generation"], "generation_after": before["generation"]}
    if not changed_stages:
        return container_data, result
    generation = (before["generation"] + 1) & 0xFFFFFFFF
    new_bank = _encoded_bank(bank_size=bank_size, generation=generation, records=records,
        favorite_keys=[int(key, 16) for key in parsed["favorite_keys"]],
        catalog=catalog, catalog_order=parsed["catalog_order"],
        next_catalog_id=parsed["next_catalog_id"], music=parsed["music"],
        random_disabled=parsed["random_disabled"], names=parsed["names"],
        motions={index: record["motion"] for index, record in enumerate(parsed["records"])
                 if "motion" in record},
        shapes={index: record["shape"] for index, record in enumerate(parsed["records"])
                if "shape" in record},
        collision_kinds={index: record["collision_kinds"] for index, record in enumerate(parsed["records"])
                         if "collision_kinds" in record})
    editor = bytearray(extracted.data)
    target = 1 - active
    editor[target * bank_size:(target + 1) * bank_size] = new_bank
    result["generation_after"] = generation
    return _replace_editor_file(container_data, extracted, bytes(editor)), result


def delete_stage_overrides(
    container_data: bytes,
    stage_id_hash: int | str,
) -> tuple[bytes, dict[str, Any]]:
    """Delete one stage derivative while preserving every other card record."""

    normalized_hash = _normalized_hash(stage_id_hash)
    if normalized_hash is None or int(normalized_hash, 16) == 0:
        raise CardFormatError("stage identity must be a nonzero 32-bit hash")
    stage_id = int(normalized_hash, 16)
    extracted = extract_editor_file(container_data)
    before = parse_editor_file(extracted.data)
    bank_size = len(extracted.data) // 2
    active_bank = int(before["active_bank"])
    active_offset = active_bank * bank_size
    active_data = extracted.data[active_offset : active_offset + bank_size]
    record_count = _u16(active_data, 20)
    records = [
        active_data[
            EDITOR_HEADER_SIZE + index * EDITOR_RECORD_SIZE :
            EDITOR_HEADER_SIZE + (index + 1) * EDITOR_RECORD_SIZE
        ]
        for index in range(record_count)
    ]
    remaining = [record for record in records if _u32(record, 0) != stage_id]
    parsed_active = parse_bank(active_data, active_bank)
    remaining_motions = {
        new_index: record["motion"]
        for new_index, record in enumerate(
            record for record in parsed_active["records"]
            if record["stage_id_hash"] != normalized_hash)
        if "motion" in record
    }
    remaining_shapes = {
        new_index: record["shape"]
        for new_index, record in enumerate(
            record for record in parsed_active["records"]
            if record["stage_id_hash"] != normalized_hash)
        if "shape" in record
    }
    removed_count = len(records) - len(remaining)
    if removed_count == 0:
        return container_data, {
            "changed": False,
            "stage_id_hash": normalized_hash,
            "removed_record_count": 0,
            "generation_before": before["generation"],
            "generation_after": before["generation"],
            "stage_count_before": before["stage_count"],
            "stage_count_after": before["stage_count"],
            "record_count_before": before["record_count"],
            "record_count_after": before["record_count"],
            "container": extracted.container,
        }

    next_generation = (int(before["generation"]) + 1) & 0xFFFFFFFF
    inactive_bank = 1 - active_bank
    rewritten_editor = bytearray(extracted.data)
    rewritten_editor[
        inactive_bank * bank_size : (inactive_bank + 1) * bank_size
    ] = _encoded_bank(
        bank_size=bank_size,
        generation=next_generation,
        records=remaining,
        favorite_keys=[int(key, 16) for key in before["favorite_keys"]],
        catalog=before["catalog"], catalog_order=before["catalog_order"],
        next_catalog_id=before["next_catalog_id"],
        music=before["music"],
        random_disabled=before["random_disabled"],
        names=before["names"],
        motions=remaining_motions,
        shapes=remaining_shapes,
        collision_kinds={index: record["collision_kinds"] for index, record in enumerate(
            record for record in parsed_active["records"] if record["stage_id_hash"] != normalized_hash)
            if "collision_kinds" in record},
    )
    rewritten_container = _replace_editor_file(
        container_data,
        extracted,
        bytes(rewritten_editor),
    )
    after_extracted = extract_editor_file(rewritten_container)
    after = parse_editor_file(after_extracted.data)
    if any(stage["stage_id_hash"] == normalized_hash and stage["records"] for stage in after["stages"]):
        raise CardFormatError("rewritten editor file still contains the deleted stage")
    return rewritten_container, {
        "changed": True,
        "stage_id_hash": normalized_hash,
        "removed_record_count": removed_count,
        "generation_before": before["generation"],
        "generation_after": after["generation"],
        "stage_count_before": before["stage_count"],
        "stage_count_after": after["stage_count"],
        "record_count_before": before["record_count"],
        "record_count_after": after["record_count"],
        "container": extracted.container,
    }


def _music_hash(value: Any) -> int:
    if type(value) is int:
        if 0 < value <= 0xFFFFFFFF:
            return value
    elif isinstance(value, str):
        normalized = value.lower().removeprefix("0x")
        if re.fullmatch(r"[0-9a-f]{8}", normalized) and int(normalized, 16) != 0:
            return int(normalized, 16)
    raise CardFormatError("music identities must be nonzero 32-bit hashes")


def _normalized_hash(value: Any) -> str | None:
    if isinstance(value, int):
        return f"{value & 0xFFFFFFFF:08x}"
    if not isinstance(value, str):
        return None
    normalized = value.lower().removeprefix("0x")
    if len(normalized) != 8:
        return None
    try:
        int(normalized, 16)
    except ValueError:
        return None
    return normalized


def _hex_to_u32(value: str) -> int:
    return int(value.lower().removeprefix("0x"), 16)


def _stable_u32(value: object) -> int:
    digest = hashlib.sha1(str(value).encode("utf-8")).digest()
    return struct.unpack(">I", digest[:4])[0]


def _slug(value: object, fallback: str = "stage") -> str:
    raw = str(value or fallback).strip().lower()
    slug = re.sub(r"[^a-z0-9_]+", "_", raw).strip("_")
    return slug or fallback


def _normalized_sha1(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.lower()
    if re.fullmatch(r"[0-9a-f]{40}", normalized) is None:
        return None
    return normalized


def _nested_int(data: dict[str, Any], *paths: tuple[str, ...]) -> int | None:
    for path in paths:
        current: Any = data
        for key in path:
            if not isinstance(current, dict):
                current = None
                break
            current = current.get(key)
        if isinstance(current, bool):
            continue
        if isinstance(current, int):
            return current
        if isinstance(current, str):
            try:
                return int(current, 0)
            except ValueError:
                continue
    return None


def _summary_stage_identity(
    stage: dict[str, Any],
) -> tuple[str | None, int | None, int | None, str | None, list[str]]:
    stage_metadata = stage.get("stage")
    stage_hash = stage.get("stage_id_hash")
    if isinstance(stage_metadata, dict):
        stage_hash = stage_metadata.get("id_hash", stage_hash)
    package = stage.get("package") if isinstance(stage.get("package"), dict) else {}
    package_file = (
        stage.get("package_file") if isinstance(stage.get("package_file"), dict) else {}
    )
    package_sha1 = (
        stage.get("package_sha1")
        or package.get("sha1")
        or package_file.get("sha1")
    )
    package_version = _nested_int(
        stage,
        ("package_version",),
        ("base_identity", "package_version"),
        ("runtime_identity", "package_version"),
        ("stage_identity", "package_version"),
        ("package", "version"),
        ("package", "package_version"),
    )
    identity_version = _nested_int(
        stage,
        ("identity_version",),
        ("base_identity", "identity_version"),
        ("runtime_identity", "identity_version"),
        ("stage_identity", "identity_version"),
        ("package", "identity_version"),
    )
    normalized_stage_hash = _normalized_hash(stage_hash)
    normalized_package_sha1 = _normalized_sha1(package_sha1)
    missing = []
    if normalized_stage_hash is None:
        missing.append("stage_id_hash")
    if package_version is None:
        missing.append("package_version")
    if identity_version is None:
        missing.append("identity_version")
    if normalized_package_sha1 is None:
        missing.append("package_sha1")
    return (
        normalized_stage_hash,
        package_version,
        identity_version,
        normalized_package_sha1,
        missing,
    )


def _component_id_for_block(block: dict[str, Any], index: int) -> str:
    component = block.get("component")
    if isinstance(component, dict):
        component_id = component.get("id")
        if isinstance(component_id, str) and component_id.strip():
            return component_id.strip()
    return f"{index:02d}_{_slug(block.get('type'), 'component')}"


def _component_id_for_instance(instance: dict[str, Any], index: int) -> str:
    raw = instance.get("id") or instance.get("instanceId")
    if raw:
        return str(raw)
    definition_id = (
        instance.get("definitionId")
        or instance.get("componentId")
        or instance.get("component")
        or instance.get("type")
        or ""
    )
    return f"{definition_id}:{index}"


def _target_entries(stage_data: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    components = stage_data.get("components")
    if isinstance(components, list) and components:
        entries = [
            {
                "style": "component",
                "index": index,
                "item": item,
                "component_id": _component_id_for_instance(item, index),
            }
            for index, item in enumerate(components)
            if isinstance(item, dict)
        ]
        return "components", entries
    blocks = stage_data.get("blocks")
    if not isinstance(blocks, list):
        blocks = []
        stage_data["blocks"] = blocks
    entries = [
        {
            "style": "block",
            "index": index,
            "item": item,
            "component_id": _component_id_for_block(item, index),
        }
        for index, item in enumerate(blocks)
        if isinstance(item, dict)
    ]
    return "blocks", entries


def _entry_by_hash(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for entry in entries:
        component_hash = f"{_stable_u32(entry['component_id']):08x}"
        if component_hash in indexed:
            raise CardFormatError(
                f"base stage has duplicate component hash {component_hash}"
            )
        indexed[component_hash] = entry
    return indexed


def _delete_indexed_entry(
    *,
    container: list[Any],
    indexed: dict[str, dict[str, Any]],
    component_hash: str,
) -> None:
    target = indexed[component_hash]
    removed_index = None
    for index, item in enumerate(container):
        if item is target["item"]:
            removed_index = index
            break
    if removed_index is None:
        raise CardFormatError(
            f"cannot rehydrate component {component_hash}: target object is "
            "absent from the recovered stage container"
        )

    del container[removed_index]
    indexed.pop(component_hash, None)
    for entry in indexed.values():
        entry_index = entry.get("index")
        if isinstance(entry_index, int) and entry_index > removed_index:
            entry["index"] = entry_index - 1


def _record_bool(record: dict[str, Any], bit: int) -> bool | None:
    if (_hex_to_u32(record["property_mask"]) & bit) == 0:
        return None
    return (_hex_to_u32(record["property_values"]) & bit) != 0


def _component_transform_container(item: dict[str, Any]) -> dict[str, Any]:
    transform = item.get("transform")
    if isinstance(transform, dict):
        return transform
    transform = {}
    for key in ("x", "y", "width", "height", "rotation"):
        if key in item:
            transform[key] = item[key]
    item["transform"] = transform
    return transform


def _component_surface_container(item: dict[str, Any]) -> dict[str, Any]:
    surface = item.get("surface")
    if isinstance(surface, dict):
        return surface
    surface = {}
    item["surface"] = surface
    return surface


def _set_number(container: dict[str, Any], key: str, value: float) -> None:
    container[key] = round(value, 6)


def _scaled_dimension(value: Any, scale: float) -> float | None:
    try:
        base = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(base):
        return None
    return round(base * scale, 6)


def _traction_from_code(code: int) -> float | None:
    if code <= 0:
        return None
    index = code - 1
    if index < 0 or index >= len(TRACTION_LEVELS):
        return None
    return TRACTION_LEVELS[index]


def motion_to_authoring(motion: dict[str, Any], x: float, y: float) -> dict[str, Any] | None:
    """Convert independent saved offsets to authoring's absolute waypoints.

    Authoring dx/dy path points are successive deltas, whereas card points are
    all relative to the component origin. Absolute points avoid that ambiguity.
    """
    _encoded_motion(0, motion)
    if motion["type"] == "static":
        return None
    return {"type": motion["type"], "period": motion["period"], "phase": motion["phase"],
            "points": [{"x": round(x + point["dx"], 6), "y": round(y + point["dy"], 6)}
                       for point in motion["points"]]}


def collision_kinds_to_authoring(
    record: dict[str, Any], source_package: bytes | None,
) -> list[dict[str, Any]] | None:
    """Resolve the card's package-local edge IDs before changing any authoring data."""
    if not _hex_to_u32(record["property_mask"]) & PROPERTY_COLLISION_KINDS:
        if record.get("collision_kinds"):
            raise CardFormatError("Saved surface types have no collision-kind property flag")
        return None
    entries = record.get("collision_kinds")
    _encoded_collision_kinds(0, entries)
    if not entries:
        return []
    if source_package is None:
        raise CardFormatError("The original build package is required to import saved surface types safely")
    from tools.ingame_collision_import import authoring_kinds_from_package
    component_hash = record.get("prototype_component_id_hash") or record["component_id_hash"]
    try:
        return authoring_kinds_from_package(source_package, _hex_to_u32(component_hash), entries)
    except (ValueError, TypeError, struct.error) as error:
        raise CardFormatError(str(error)) from error


def _apply_record_to_item(
    item: dict[str, Any],
    record: dict[str, Any],
    *,
    style: str,
    collision_kinds: list[dict[str, Any]] | None = None,
) -> None:
    mask = _hex_to_u32(record["property_mask"])
    if collision_kinds is not None:
        item["collisionKinds"] = deepcopy(collision_kinds)
    transform = record["transform"]
    destination = _component_transform_container(item) if style == "component" else item
    old_x, old_y = float(destination.get("x", 0)), float(destination.get("y", 0))
    if mask & 0x00000001:
        _set_number(destination, "x", float(transform["x"]))
        _set_number(destination, "y", float(transform["y"]))
    if mask & 0x00000002:
        _set_number(destination, "rotation", float(transform["rotation"]))
    if mask & 0x00000004:
        for key, scale_key in (("width", "scale_x"), ("height", "scale_y")):
            scaled = _scaled_dimension(
                destination.get(key, item.get(key)),
                abs(transform[scale_key]),
            )
            if scaled is None:
                destination[scale_key] = transform[scale_key]
            else:
                _set_number(destination, key, scaled)
        destination["mirrorX"] = transform["scale_x"] < 0
    if mask & 0x00002000:
        item["owner_component_id_hash"] = record["owner_component_id_hash"]
    if mask & 0x00004000:
        item["isBase"] = bool(_record_bool(record, 0x00004000))
    if mask & PROPERTY_SHAPE:
        if record["shape"] is None:
            item.pop("shape", None)
        else:
            item["shape"] = deepcopy(record["shape"])
    if mask & PROPERTY_MOTION:
        item["motion"] = motion_to_authoring(record["motion"],
            float(destination.get("x", old_x)), float(destination.get("y", old_y)))
    elif mask & 0x00000001 and isinstance(item.get("motion"), dict):
        # Existing routes follow a changed origin; shape transforms do not
        # rotate or scale motion in the runtime.
        motion = item["motion"]
        dx, dy = float(destination["x"]) - old_x, float(destination["y"]) - old_y
        points = list(motion.get("points", [])) + [motion.get("end")]
        for point in points:
            if isinstance(point, dict):
                for key, delta in (("x", dx), ("y", dy)):
                    if key in point:
                        point[key] += delta
        for key, delta in (("endX", dx), ("endY", dy), ("x2", dx), ("y2", dy)):
            if key in motion:
                motion[key] += delta

    surface = _component_surface_container(item) if style == "component" else item
    drop = _record_bool(record, 0x00000010)
    if drop is not None:
        surface["dropThrough"] = drop
    techable = _record_bool(record, 0x00000080)
    if techable is not None:
        surface["techable"] = techable
    left_ledge = _record_bool(record, 0x00000020)
    right_ledge = _record_bool(record, 0x00000040)
    existing_left = bool(surface.get("leftLedgeGrab", surface.get("ledgeGrab", False)))
    existing_right = bool(surface.get("rightLedgeGrab", surface.get("ledgeGrab", False)))
    if left_ledge is not None:
        existing_left = left_ledge
        surface["leftLedgeGrab"] = left_ledge
    if right_ledge is not None:
        existing_right = right_ledge
        surface["rightLedgeGrab"] = right_ledge
    if left_ledge is not None or right_ledge is not None:
        if existing_left == existing_right:
            surface["ledgeGrab"] = existing_left

    if mask & 0x00000100:
        surface["material"] = int(record["material"])
    if mask & 0x00000200:
        surface["tractionCode"] = int(record["traction_code"])
        traction = _traction_from_code(int(record["traction_code"]))
        if traction is None:
            surface.pop("traction", None)
        else:
            surface["traction"] = traction
    if mask & 0x00000400:
        item["layer"] = int(record["layer"])
    hidden = _record_bool(record, 0x00000008)
    if hidden is not None:
        item["hidden"] = hidden
    item.setdefault("cardExtraction", {})
    item["cardExtraction"].update(
        {
            "schema": "melee.stage_builder.card_component_recovery/v1",
            "component_id_hash": record["component_id_hash"],
            "prototype_stage_id_hash": record["prototype_stage_id_hash"],
            "prototype_component_id_hash": record["prototype_component_id_hash"],
            "duplicate_ordinal": record["duplicate_ordinal"],
            "property_mask": record["property_mask"],
            "property_values": record["property_values"],
            "transform": deepcopy(record["transform"]),
            "owner_component_id_hash": record.get("owner_component_id_hash"),
        }
    )


def rehydrate_stage_json(
    *,
    base_stage: dict[str, Any],
    derivative: dict[str, Any],
    source_stage_json: Path,
    generation: int,
    source_package: bytes | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    kind_fields = {id(record): collision_kinds_to_authoring(record, source_package)
                   for record in derivative["records"]}
    recovered = deepcopy(base_stage)
    container_name, entries = _target_entries(recovered)
    indexed = _entry_by_hash(entries)
    base_prototypes = {
        component_hash: {
            **entry,
            "item": deepcopy(entry["item"]),
        }
        for component_hash, entry in indexed.items()
    }
    container = recovered[container_name]
    applied: list[dict[str, Any]] = []
    removed = 0
    clones = 0

    for record in derivative["records"]:
        if record.get("kind") in ("spawn", "respawn"):
            primary, alias = (("spawns", "spawnPoints") if record["kind"] == "spawn"
                              else ("respawns", "respawnPoints"))
            field = primary if recovered.get(primary) else alias
            points = recovered.get(field)
            index = record["spawn_index"]
            if not isinstance(points, list) or index >= len(points):
                raise CardFormatError(f"cannot recover {record['kind']} index {index}: absent from exact base stage")
            point = points[index]
            if isinstance(point, dict):
                point.update(record["spawn_point"])
            elif isinstance(point, (list, tuple)) and len(point) >= 2:
                points[index] = [record["spawn_point"]["x"], record["spawn_point"]["y"], *point[2:]]
            else:
                raise CardFormatError(f"cannot recover malformed {record['kind']} point {index}")
            applied.append({"action": record["kind"], "index": index})
            continue
        if record.get("kind") == "blast_bounds":
            recovered["blast_zone"] = deepcopy(record["blast_bounds"])
            applied.append({"component_id_hash": "00000000", "action": "blast_bounds"})
            continue
        is_clone = record["prototype_component_id_hash"] is not None
        deleted = _record_bool(record, 0x00000800) is True
        if is_clone:
            prototype_hash = record["prototype_component_id_hash"]
            prototype = base_prototypes.get(prototype_hash)
            if prototype is None:
                raise CardFormatError(
                    "cannot rehydrate clone "
                    f"{record['component_id_hash']}: prototype "
                    f"{prototype_hash} is absent from the exact base stage"
                )
            if deleted:
                continue
            item = deepcopy(prototype["item"])
            clone_id = (
                f"card_clone_{record['component_id_hash']}_"
                f"{record['duplicate_ordinal']}"
            )
            if prototype["style"] == "component":
                item["id"] = clone_id
                item.pop("instanceId", None)
            else:
                component = item.get("component")
                if not isinstance(component, dict):
                    component = {}
                component["schema"] = "melee.stage_builder.component/v1"
                component["id"] = clone_id
                component.setdefault(
                    "name",
                    f"{item.get('name') or item.get('type') or 'Component'} clone",
                )
                visual_enabled = (
                    not bool(item.get("collisionOnly", False))
                    and item.get("visual", True) is not False
                )
                collision_enabled = (
                    not bool(item.get("visualOnly", False))
                    and item.get("collision", True) is not False
                )
                component.setdefault(
                    "kind",
                    (
                        "gameplay"
                        if visual_enabled and collision_enabled
                        else "decorative"
                        if visual_enabled
                        else "collision"
                    ),
                )
                if not any(
                    component.get(key)
                    for key in ("definitionId", "prototypeId")
                ):
                    component["prototypeId"] = prototype["component_id"]
                if component["kind"] in ("gameplay", "decorative"):
                    component.setdefault(
                        "visual",
                        {
                            "role": str(item.get("type") or "component"),
                            "asset": str(
                                item.get("texture")
                                or item.get("type")
                                or "generated/box"
                            ),
                        },
                    )
                if component["kind"] in ("gameplay", "collision"):
                    component.setdefault(
                        "collision",
                        {
                            "enabled": True,
                            "shape": "authored_block",
                        },
                    )
                if component["kind"] == "gameplay":
                    component.setdefault("locked", True)
                    component.setdefault("lockedVisualCollision", True)
                item["component"] = component
            _apply_record_to_item(item, record, style=prototype["style"],
                                  collision_kinds=kind_fields[id(record)])
            container.append(item)
            indexed[record["component_id_hash"]] = {
                "style": prototype["style"],
                "index": len(container) - 1,
                "item": item,
                "component_id": clone_id,
            }
            clones += 1
            applied.append(
                {
                    "component_id_hash": record["component_id_hash"],
                    "action": "clone",
                    "prototype_component_id_hash": prototype_hash,
                }
            )
            continue

        target = indexed.get(record["component_id_hash"])
        if target is None:
            raise CardFormatError(
                "cannot rehydrate component "
                f"{record['component_id_hash']}: absent from exact base stage"
            )
        if deleted:
            _delete_indexed_entry(
                container=container,
                indexed=indexed,
                component_hash=record["component_id_hash"],
            )
            removed += 1
            applied.append(
                {
                    "component_id_hash": record["component_id_hash"],
                    "action": "delete",
                }
            )
            continue
        _apply_record_to_item(target["item"], record, style=target["style"],
                              collision_kinds=kind_fields[id(record)])
        applied.append(
            {
                "component_id_hash": record["component_id_hash"],
                "action": "update",
            }
        )

    recovered["cardExtraction"] = {
        "schema": "melee.stage_builder.card_rehydration/v1",
        "generation": generation,
        "source_stage_json": str(source_stage_json),
        "base": derivative["base"],
        "stage_id_hash": derivative["stage_id_hash"],
        "record_count": len(derivative["records"]),
        "applied_records": applied,
        "removed_components": removed,
        "cloned_components": clones,
        "authoring_container": container_name,
        "rebuild_warnings": (
            ["Signed X mirroring is preserved in mirrorX and cardExtraction.transform; "
             "the desktop stage compiler does not yet apply mirrorX."]
            if any(record.get("kind") != "blast_bounds"
                   and "scale" in record["properties"]
                   and record["transform"]["scale_x"] < 0
                   for record in derivative["records"]) else []
        ),
    }
    recovered["id"] = (
        f"{_slug(recovered.get('id') or recovered.get('name'), 'stage')}"
        f"_card_extract_{generation}"
        + (f"_copy_{derivative['stage_id_hash']}" if "package_stage_id_hash" in derivative else "")
    )
    if "package_stage_id_hash" in derivative:
        recovered["cardExtraction"]["package_stage_id_hash"] = derivative["package_stage_id_hash"]
    recovered["name"] = f"{recovered.get('name') or recovered['id']} Card Extract"
    return recovered, recovered["cardExtraction"]


def write_rehydrated_stage_json(
    *,
    derivative: dict[str, Any],
    resolution: dict[str, Any],
    generation: int,
    output_dir: Path,
) -> dict[str, Any]:
    build_stage = resolution.get("build_stage")
    if not isinstance(build_stage, dict):
        raise CardFormatError("cannot rehydrate without an exact build stage")
    raw_stage_json = build_stage.get("resolved_stage_json")
    if not isinstance(raw_stage_json, str) or not raw_stage_json:
        raise CardFormatError("cannot rehydrate without resolved stage_json")
    stage_json = Path(raw_stage_json)
    if not stage_json.is_file():
        raise CardFormatError(f"base stage JSON is not present: {stage_json}")
    base_stage = json.loads(stage_json.read_text())
    if not isinstance(base_stage, dict):
        raise CardFormatError("base stage JSON root must be an object")
    source_package = None
    if any(record.get("collision_kinds") for record in derivative["records"]):
        from tools.ingame_collision_import import load_source_package
        try:
            source_package = load_source_package(
                base=derivative["base"],
                stage_hash=derivative.get("package_stage_id_hash", derivative["stage_id_hash"]),
                build_stage=build_stage,
                build_summary_path=Path(build_stage["build_summary_path"]),
            )
        except (KeyError, ValueError) as error:
            raise CardFormatError(str(error)) from error
    recovered, metadata = rehydrate_stage_json(
        base_stage=base_stage,
        derivative=derivative,
        source_stage_json=stage_json,
        generation=generation,
        source_package=source_package,
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    source_slug = build_stage.get("stage_slug") or build_stage.get("id")
    copy_suffix = f"_copy_{derivative['stage_id_hash']}" if "package_stage_id_hash" in derivative else ""
    output_path = (
        output_dir
        / f"{_slug(source_slug, derivative['stage_id_hash'])}"
        f"_card_extract_gen_{generation}{copy_suffix}.json"
    )
    output_path.write_text(json.dumps(recovered, indent=2, sort_keys=True) + "\n")
    return {
        "schema": "melee.stage_builder.card_authoring_artifact/v1",
        "path": str(output_path.resolve()),
        "stage_json": str(stage_json.resolve()),
        "stage_id": recovered.get("id"),
        "stage_name": recovered.get("name"),
        "record_count": metadata["record_count"],
        "removed_components": metadata["removed_components"],
        "cloned_components": metadata["cloned_components"],
        "authoring_container": metadata["authoring_container"],
        "rebuild_warnings": metadata["rebuild_warnings"],
    }


def resolve_build_summary(
    report: dict[str, Any],
    build_summary: dict[str, Any],
    *,
    build_summary_path: Path,
    rehydrate_dir: Path | None = None,
) -> dict[str, Any]:
    summary_stages = build_summary.get("stages")
    if not isinstance(summary_stages, list):
        raise CardFormatError("build summary has no stages array")
    indexed: dict[tuple[str, int, int, str], list[dict[str, Any]]] = {}
    partial_index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    skipped_candidates: list[dict[str, Any]] = []
    for candidate in summary_stages:
        if not isinstance(candidate, dict):
            continue
        stage_hash, package_version, identity_version, package_sha1, missing = (
            _summary_stage_identity(candidate)
        )
        if stage_hash is not None and package_sha1 is not None:
            partial_index.setdefault((stage_hash, package_sha1), []).append(candidate)
        if missing:
            skipped_candidates.append(
                {
                    "id": candidate.get("id"),
                    "stage_slug": candidate.get("stage_slug"),
                    "missing_identity_fields": missing,
                }
            )
            continue
        indexed.setdefault(
            (stage_hash, package_version, identity_version, package_sha1),
            [],
        ).append(candidate)

    resolutions: list[dict[str, Any]] = []
    for derivative in report["stages"]:
        base = derivative["base"]
        package_stage_id = derivative.get("package_stage_id_hash", derivative["stage_id_hash"])
        key = (
            package_stage_id,
            base["package_version"],
            base["identity_version"],
            base["package_sha1"],
        )
        candidates = indexed.get(key, [])
        if len(candidates) == 1:
            candidate = candidates[0]
            stage_metadata = candidate.get("stage")
            declared_stage_json = candidate.get("stage_json")
            resolved_stage_json: Path | None = None
            if isinstance(declared_stage_json, str) and declared_stage_json:
                resolved_stage_json = Path(declared_stage_json).expanduser()
                if not resolved_stage_json.is_absolute():
                    resolved_stage_json = (
                        build_summary_path.parent / resolved_stage_json
                    )
                resolved_stage_json = resolved_stage_json.resolve()
            base_source_present = bool(
                resolved_stage_json is not None
                and resolved_stage_json.is_file()
            )
            resolution = {
                "status": "resolved_exact_package",
                "base_identity": {
                    "stage_id_hash": package_stage_id,
                    "package_version": base["package_version"],
                    "identity_version": base["identity_version"],
                    "package_sha1": base["package_sha1"],
                },
                "build_stage": {
                    "build_summary_path": str(build_summary_path.resolve()),
                    "id": candidate.get("id"),
                    "index": candidate.get("index"),
                    "stage_slug": candidate.get("stage_slug"),
                    "name": (
                        stage_metadata.get("name")
                        if isinstance(stage_metadata, dict)
                        else None
                    ),
                    "stage_json": declared_stage_json,
                    "resolved_stage_json": (
                        str(resolved_stage_json)
                        if resolved_stage_json is not None
                        else None
                    ),
                    "package_file": candidate.get("package_file"),
                    "package_sha1": candidate.get(
                        "package_sha1", base["package_sha1"]
                    ),
                },
                "rehydration": {
                    "base_source_declared": bool(declared_stage_json),
                    "base_source_present": base_source_present,
                    "deltas_can_be_replayed": base_source_present,
                    "merged_stage_json_emitted": False,
                },
            }
            if rehydrate_dir is not None and base_source_present:
                artifact = write_rehydrated_stage_json(
                    derivative=derivative,
                    resolution=resolution,
                    generation=report["generation"],
                    output_dir=rehydrate_dir,
                )
                resolution["rehydration"].update(
                    {
                        "merged_stage_json_emitted": True,
                        "authoring_artifact": artifact,
                    }
                )
        elif len(candidates) > 1:
            resolution = {
                "status": "ambiguous",
                "base_identity": {
                    "stage_id_hash": package_stage_id,
                    **base,
                },
                "candidate_count": len(candidates),
            }
        else:
            partial_candidates = partial_index.get(
                (package_stage_id, base["package_sha1"]),
                [],
            )
            if partial_candidates:
                resolution = {
                    "status": "identity_mismatch",
                    "base_identity": {
                        "stage_id_hash": package_stage_id,
                        **base,
                    },
                    "candidate_count": len(partial_candidates),
                    "reason": (
                        "stage hash and package SHA-1 matched, but package "
                        "version and identity version did not both match"
                    ),
                    "candidate_identity_requirements": [
                        {
                            "id": item.get("id"),
                            "stage_slug": item.get("stage_slug"),
                            "identity": {
                                "stage_id_hash": _summary_stage_identity(item)[0],
                                "package_version": _summary_stage_identity(item)[1],
                                "identity_version": _summary_stage_identity(item)[2],
                                "package_sha1": _summary_stage_identity(item)[3],
                            },
                            "missing_identity_fields": _summary_stage_identity(item)[4],
                        }
                        for item in partial_candidates
                    ],
                    "rehydration": {
                        "base_source_declared": False,
                        "base_source_present": False,
                        "deltas_can_be_replayed": False,
                        "merged_stage_json_emitted": False,
                    },
                }
            else:
                resolution = {
                    "status": "not_found",
                    "base_identity": {
                        "stage_id_hash": package_stage_id,
                        **base,
                    },
                    "reason": (
                        "no build-summary stage matched stage hash, package "
                        "version, identity version, and package SHA-1"
                    ),
                    "rehydration": {
                        "base_source_declared": False,
                        "base_source_present": False,
                        "deltas_can_be_replayed": False,
                        "merged_stage_json_emitted": False,
                    },
                }
        if "package_stage_id_hash" in derivative:
            resolution["logical_stage_id_hash"] = derivative["stage_id_hash"]
        resolutions.append(resolution)
    return {
        "schema": "melee.stage_builder.card_build_resolution/v1",
        "build_summary": str(build_summary_path.resolve()),
        "build_schema": build_summary.get("schema"),
        "build_id": build_summary.get("build_id"),
        "resolved_stage_count": sum(
            item["status"] == "resolved_exact_package"
            for item in resolutions
        ),
        "rehydrated_stage_count": sum(
            bool(item.get("rehydration", {}).get("merged_stage_json_emitted"))
            for item in resolutions
        ),
        "stage_count": len(resolutions),
        "skipped_build_candidates": skipped_candidates,
        "stages": resolutions,
    }


def inspect_path(
    path: Path,
    *,
    build_summary_path: Path | None = None,
    rehydrate_dir: Path | None = None,
) -> dict[str, Any]:
    extracted = extract_editor_file(path.read_bytes())
    report = parse_editor_file(extracted.data)
    report["source"] = str(path.resolve())
    report["container"] = extracted.container
    report["container_metadata"] = extracted.metadata
    if build_summary_path is not None:
        build_summary = json.loads(build_summary_path.read_text())
        if not isinstance(build_summary, dict):
            raise CardFormatError("build summary root must be an object")
        report["build_resolution"] = resolve_build_summary(
            report,
            build_summary,
            build_summary_path=build_summary_path,
            rehydrate_dir=rehydrate_dir,
        )
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Raw card, exported GCI, or editor file")
    parser.add_argument(
        "--extract",
        type=Path,
        help="Write the extracted dual-bank editor file to this path",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the JSON report to this path instead of stdout",
    )
    parser.add_argument(
        "--build-summary",
        type=Path,
        help=(
            "Resolve each derivative's exact stage hash, package version, "
            "identity version, and package SHA-1 against a meta-stage build "
            "summary"
        ),
    )
    parser.add_argument(
        "--rehydrate-dir",
        type=Path,
        help=(
            "With --build-summary, write authoring-stage JSON artifacts by "
            "replaying valid derivatives onto their exact resolved base stage"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        extracted = extract_editor_file(args.input.read_bytes())
        report = parse_editor_file(extracted.data)
        if args.rehydrate_dir is not None and args.build_summary is None:
            raise CardFormatError("--rehydrate-dir requires --build-summary")
        if args.build_summary is not None:
            build_summary = json.loads(args.build_summary.read_text())
            if not isinstance(build_summary, dict):
                raise CardFormatError("build summary root must be an object")
            report["build_resolution"] = resolve_build_summary(
                report,
                build_summary,
                build_summary_path=args.build_summary,
                rehydrate_dir=args.rehydrate_dir,
            )
            if (
                args.rehydrate_dir is not None
                and report["build_resolution"]["rehydrated_stage_count"]
                != report["stage_count"]
            ):
                failures = [
                    f"{stage['base_identity']['stage_id_hash']}:{stage['status']}"
                    for stage in report["build_resolution"]["stages"]
                    if not stage.get("rehydration", {}).get(
                        "merged_stage_json_emitted"
                    )
                ]
                raise CardFormatError(
                    "rehydration requested but not all derivatives produced "
                    "authoring JSON: "
                    + ", ".join(failures)
                )
    except (OSError, json.JSONDecodeError, CardFormatError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    report["source"] = str(args.input.resolve())
    report["container"] = extracted.container
    report["container_metadata"] = extracted.metadata
    if args.extract is not None:
        args.extract.parent.mkdir(parents=True, exist_ok=True)
        args.extract.write_bytes(extracted.data)
        report["extracted_to"] = str(args.extract.resolve())
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
