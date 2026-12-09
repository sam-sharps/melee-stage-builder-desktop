#!/usr/bin/env -S uv run python
"""Patch a Melee ISO with the selected repo-local decomp-built main.dol.

This is intentionally narrow scaffolding for runtime validation. It copies a
clean Rev 2 ISO, gives the generated disc a configurable identity, relocates
only the FST metadata when the decomp DOL needs more room, then writes the
supplied DOL at the ISO's DOL offset. Original file payload offsets and the
physical GameCube image size remain unchanged. Configure/build
`melee-decomp` first, for example default vanilla or `--custom-stage-mod`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import tempfile
from pathlib import Path
from typing import BinaryIO, Iterable, Mapping

try:
    from tools import melee_iso
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import melee_iso  # type: ignore


DOL_OFFSET_POINTER = 0x420
FST_OFFSET_POINTER = 0x424
FST_SIZE_POINTER = 0x428
FST_MAX_SIZE_POINTER = 0x42C
DISC_TITLE_OFFSET = 0x20
DISC_TITLE_SIZE = 0x3E0
EXPECTED_GAME_ID = "GALE01"
DEFAULT_OUTPUT_GAME_ID = "GALE01"
NATIVE_BUILDER_GAME_ID = "GALEMS"
DEFAULT_OUTPUT_DISC_TITLE = "Melee Stage Builder"
OUTPUT_GAME_ID_ENV_VAR = "MELEE_STAGE_BUILDER_GAME_ID"
OUTPUT_DISC_TITLE_ENV_VAR = "MELEE_STAGE_BUILDER_DISC_TITLE"
EXPECTED_REVISION = 2
MIN_DOL_HEADER_SIZE = 0x100
MAX_GAMECUBE_IMAGE_SIZE = 0x57058000
OFFSETS_SIDECAR_SUFFIX = ".offsets.json"
DOL_APPLOADER_ADDRESS_CEILING = 0x81200000
APPLOADER_OFFSET = 0x2440
APPLOADER_CODE_OFFSET = 0x2460
APPLOADER_RETAIL_ADDRESS_CEILING = 0x80700000
# Rev 2's production-console gate, including its checker call and fatal branch.
# Dolphin uses the development-console branch, which already permits 0x81200000.
APPLOADER_RETAIL_GATE_OFFSET = APPLOADER_CODE_OFFSET + 0x924
APPLOADER_GATE_SIZE = 60
APPLOADER_RETAIL_GATE_SHA256 = "9dae0fb25f72320aac319bb25e9e92fdd2dd1fa1491547d6176186c860db3abb"
APPLOADER_EXPANDED_GATE_SHA256 = "53fc622dc4dcc91b63fd06e48de4de8807d9e6cae765e0683bfb6c6df0d0ecf4"
GAMECUBE_MEM1_START = 0x80000000
GAMECUBE_MEM1_END = 0x81800000
AGENT_OFFSETS_SCHEMA = "melee.agent.offsets/v1"
META_RUNTIME_LINKER_SYMBOLS = (
    "__MetaTextLoad",
    "__MetaTextTarget",
    "__MetaTextReserveSize",
    "__MetaTextSize",
)

BASE_ISO_ENV_VARS = ("MELEE_STAGE_BUILDER_ISO", "MELEE_BASE_ISO")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def read_u32_be(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def read_file_u32_be(handle: BinaryIO, offset: int) -> int:
    handle.seek(offset)
    data = handle.read(4)
    if len(data) != 4:
        raise RuntimeError(f"Could not read 4 bytes at ISO offset 0x{offset:X}")
    return read_u32_be(data, 0)


def write_file_u32_be(handle: BinaryIO, offset: int, value: int) -> None:
    handle.seek(offset)
    handle.write(struct.pack(">I", value))


def align_up(value: int, alignment: int = 0x20) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def parse_dol_header(dol_data: bytes | bytearray) -> list[dict[str, int | str]]:
    if len(dol_data) < MIN_DOL_HEADER_SIZE:
        raise RuntimeError(f"DOL is too small to contain a valid header: {len(dol_data)} bytes")

    sections: list[dict[str, int | str]] = []
    tables = (
        ("text", 7, 0x00, 0x48, 0x90),
        ("data", 11, 0x1C, 0x64, 0xAC),
    )
    for section_type, section_count, offset_base, address_base, size_base in tables:
        for index in range(section_count):
            size = read_u32_be(dol_data, size_base + index * 4)
            if size == 0:
                continue
            sections.append(
                {
                    "type": section_type,
                    "index": index,
                    "file_offset": read_u32_be(dol_data, offset_base + index * 4),
                    "ram_addr": read_u32_be(dol_data, address_base + index * 4),
                    "size": size,
                }
            )
    return sections


def offsets_symbol_address(offsets: Mapping[str, object], name: str) -> int:
    symbols = offsets.get("symbols")
    if not isinstance(symbols, Mapping):
        raise RuntimeError("Offsets file has no symbols object")
    entry = symbols.get(name)
    if not isinstance(entry, Mapping):
        raise RuntimeError(f"Offsets file is missing required meta-runtime symbol {name}")
    address = entry.get("address")
    if isinstance(address, bool) or not isinstance(address, int):
        raise RuntimeError(f"Offsets symbol {name} has an invalid address")
    if not 0 <= address <= 0xFFFFFFFF:
        raise RuntimeError(f"Offsets symbol {name} is outside the 32-bit address range")
    return address


def meta_runtime_linker_contract(offsets: Mapping[str, object]) -> dict[str, int] | None:
    if offsets.get("runtime_layout") == "source-linked":
        symbols = offsets.get("symbols", {})
        if not isinstance(symbols, Mapping):
            raise RuntimeError("Source-linked offsets have no symbols object")
        if any(name in symbols for name in META_RUNTIME_LINKER_SYMBOLS):
            raise RuntimeError("Source-linked runtime cannot also declare a staging reservation")
        return None
    symbol_addresses = {
        name: offsets_symbol_address(offsets, name)
        for name in META_RUNTIME_LINKER_SYMBOLS
    }
    load_address = symbol_addresses["__MetaTextLoad"]
    final_address = symbol_addresses["__MetaTextTarget"]
    reserve_size = symbol_addresses["__MetaTextReserveSize"]
    linked_size = symbol_addresses["__MetaTextSize"]
    if linked_size <= 0 or reserve_size <= 0 or linked_size > reserve_size:
        raise RuntimeError(
            "Invalid linked meta-runtime size contract: "
            f"size=0x{linked_size:X}, reserve=0x{reserve_size:X}"
        )
    if load_address == final_address:
        raise RuntimeError("Linked meta-runtime load and final addresses must be distinct")
    if load_address % 0x20 != 0 or final_address % 0x20 != 0:
        raise RuntimeError("Linked meta-runtime load and final addresses must be 0x20-aligned")
    if not GAMECUBE_MEM1_START <= load_address < DOL_APPLOADER_ADDRESS_CEILING:
        raise RuntimeError("Linked meta-runtime staging address is outside apploader-safe MEM1")
    if load_address + reserve_size > DOL_APPLOADER_ADDRESS_CEILING:
        raise RuntimeError("Linked meta-runtime staging reserve crosses the apploader ceiling")
    if not GAMECUBE_MEM1_START <= final_address < GAMECUBE_MEM1_END:
        raise RuntimeError("Linked meta-runtime final address is outside GameCube MEM1")
    if final_address + linked_size > GAMECUBE_MEM1_END:
        raise RuntimeError("Linked meta-runtime final range crosses the end of GameCube MEM1")
    if ranges_overlap(
        load_address,
        load_address + reserve_size,
        final_address,
        final_address + linked_size,
    ):
        raise RuntimeError("Linked meta-runtime staging and final ranges overlap")
    return {
        "load_address": load_address,
        "final_address": final_address,
        "reserve_size": reserve_size,
        "linked_size": linked_size,
    }


def stage_meta_runtime_text_for_apploader(
    dol_data: bytearray,
    *,
    contract: Mapping[str, int] | None,
) -> dict[str, object]:
    """Stage the linked meta-runtime image for guest startup relocation."""
    if contract is None:
        if apploader_unsafe_dol_sections(dol_data):
            raise RuntimeError("Source-linked DOL crosses the apploader address ceiling")
        return {
            "schema": "melee.meta_runtime_staging/v1",
            "runtime_layout": "source-linked",
            "required": False,
            "present": False,
            "staged": False,
            "header_rewritten": False,
            "already_staged": False,
            "size": 0,
        }
    final_address = int(contract["final_address"])
    staging_address = int(contract["load_address"])
    reserve_size = int(contract["reserve_size"])
    linked_size = int(contract["linked_size"])
    padded_linked_size = align_up(linked_size)
    all_sections = parse_dol_header(dol_data)
    final_roots = [
        section
        for section in all_sections
        if int(section["ram_addr"]) == final_address
    ]
    staged_roots = [
        section
        for section in all_sections
        if int(section["ram_addr"]) == staging_address
    ]

    if len(final_roots) > 1 or len(staged_roots) > 1:
        raise RuntimeError("DOL contains duplicate meta-runtime image roots")
    if not final_roots and not staged_roots:
        return {
            "schema": "melee.meta_runtime_staging/v1",
            "present": False,
            "staged": False,
            "header_rewritten": False,
            "already_staged": False,
            "final_address": final_address,
            "load_address": staging_address,
            "reserve_size": reserve_size,
            "linked_size": linked_size,
            "size": 0,
        }
    if final_roots and staged_roots:
        raise RuntimeError(
            "Staged meta-runtime image overlaps an existing DOL section at "
            f"0x{staging_address:08X}"
        )

    image_address = final_address if final_roots else staging_address
    image_sections = [
        section
        for section in all_sections
        if image_address
        <= int(section["ram_addr"])
        < image_address + padded_linked_size
    ]
    image_end = max(
        int(section["ram_addr"]) + int(section["size"])
        for section in image_sections
    )
    image_size = image_end - image_address
    if image_size < linked_size or image_size > padded_linked_size:
        raise RuntimeError(
            "DOL meta-runtime image size does not match linked offsets: "
            f"DOL=0x{image_size:X}, offsets=0x{linked_size:X}, "
            f"maximum padding=0x{padded_linked_size:X}"
        )
    if image_size > reserve_size:
        raise RuntimeError("Staged meta-runtime image exceeds its linked reserve")
    if staging_address + image_size > DOL_APPLOADER_ADDRESS_CEILING:
        raise RuntimeError("Staged meta-runtime image would cross the apploader address ceiling")

    staging_end = staging_address + image_size
    for section in all_sections:
        if section in image_sections:
            continue
        start = int(section["ram_addr"])
        end = start + int(section["size"])
        if ranges_overlap(staging_address, staging_end, start, end):
            raise RuntimeError(
                "Staged meta-runtime image overlaps an existing DOL section at "
                f"0x{start:08X}..0x{end:08X}"
            )

    header_rewritten = bool(final_roots)
    if header_rewritten:
        for section in image_sections:
            address_base = 0x48 if section["type"] == "text" else 0x64
            address_offset = address_base + int(section["index"]) * 4
            relocated_address = (
                staging_address
                + int(section["ram_addr"])
                - final_address
            )
            struct.pack_into(">I", dol_data, address_offset, relocated_address)

    return {
        "schema": "melee.meta_runtime_staging/v1",
        "present": True,
        # Preserve the historical meaning used by stage-builder summaries:
        # True means this call changed a final-address header into a staged one.
        "staged": header_rewritten,
        "header_rewritten": header_rewritten,
        "already_staged": bool(staged_roots),
        "final_address": final_address,
        "load_address": staging_address,
        "reserve_size": reserve_size,
        "linked_size": linked_size,
        "size": image_size,
        "section_count": len(image_sections),
    }


def read_agent_offsets(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Could not read agent offsets JSON from {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Agent offsets in {path} must be a JSON object")
    if payload.get("schema") != AGENT_OFFSETS_SCHEMA:
        raise RuntimeError(
            f"Unsupported offsets schema in {path}: {payload.get('schema')}"
        )
    custom_stage_mod = payload.get("custom_stage_mod", False)
    if not isinstance(custom_stage_mod, bool):
        raise RuntimeError("Offsets custom_stage_mod field must be a boolean")
    return payload


def apploader_unsafe_dol_sections(
    dol_data: bytes | bytearray,
    *,
    ceiling: int = DOL_APPLOADER_ADDRESS_CEILING,
) -> list[dict[str, int | str]]:
    # The loader reads initialized sections in 32-byte units and also checks BSS.
    ranges = parse_dol_header(dol_data)
    bss_address, bss_size = struct.unpack_from(">II", dol_data, 0xD8)
    if bss_size:
        ranges.append({"type": "bss", "index": 0, "ram_addr": bss_address, "size": bss_size})
    return [
        section
        for section in ranges
        if int(section["ram_addr"]) >= ceiling
        or int(section["ram_addr"]) + (
            int(section["size"]) if section["type"] == "bss"
            else align_up(int(section["size"]))
        ) > ceiling
    ]


def retail_apploader_report(handle: BinaryIO, dol_header: bytes) -> dict[str, object]:
    handle.seek(APPLOADER_OFFSET)
    header = handle.read(0x20)
    handle.seek(APPLOADER_RETAIL_GATE_OFFSET)
    gate_hash = hashlib.sha256(handle.read(APPLOADER_GATE_SIZE)).hexdigest()
    supported = (
        len(header) == 0x20
        and header[:16] == b"2001/11/14\0\0\0\0\0\0"
        and read_u32_be(header, 0x10) == 0x81200268
        and read_u32_be(header, 0x14) == 0x14F4
        and gate_hash in (APPLOADER_RETAIL_GATE_SHA256, APPLOADER_EXPANDED_GATE_SHA256)
    )
    patched = supported and gate_hash == APPLOADER_EXPANDED_GATE_SHA256
    ceiling = DOL_APPLOADER_ADDRESS_CEILING if patched else APPLOADER_RETAIL_ADDRESS_CEILING
    return {
        "schema": "melee.retail_apploader/v1",
        "required": bool(apploader_unsafe_dol_sections(
            dol_header, ceiling=APPLOADER_RETAIL_ADDRESS_CEILING,
        )),
        "supported": supported,
        "patched": patched,
        "ceiling": ceiling,
        "unsafe_ranges": apploader_unsafe_dol_sections(dol_header, ceiling=ceiling),
    }


def prepare_retail_apploader(
    handle: BinaryIO, dol_header: bytes, *, apply: bool = False,
) -> dict[str, object]:
    report = retail_apploader_report(handle, dol_header)
    if not report["required"]:
        return report
    if not report["supported"]:
        raise RuntimeError("Expanded DOL requires a supported Rev 2 retail apploader signature")
    if apploader_unsafe_dol_sections(dol_header):
        raise RuntimeError("DOL sections or BSS cross the safe apploader ceiling 0x81200000")
    if apply and not report["patched"]:
        # Raise only the production limit and its diagnostic argument. Retain
        # all range checks, including the independent section-read bounds.
        write_file_u32_be(handle, APPLOADER_CODE_OFFSET + 0x930, 0x3C608120)
        write_file_u32_be(handle, APPLOADER_CODE_OFFSET + 0x944, 0x3C808120)
        handle.flush()
        return retail_apploader_report(handle, dol_header)
    return report


def prepare_dol_for_apploader(
    dol_data: bytes,
    *,
    offsets: Mapping[str, object] | None,
) -> tuple[bytes, dict[str, object]]:
    staged_dol = bytearray(dol_data)
    custom_stage_mod = bool(offsets and offsets.get("custom_stage_mod") is True)
    if custom_stage_mod:
        contract = meta_runtime_linker_contract(offsets)
        staging = stage_meta_runtime_text_for_apploader(
            staged_dol,
            contract=contract,
        )
        if contract is not None and not bool(staging["present"]):
            raise RuntimeError(
                "Custom-stage offsets declare a meta runtime, but the DOL contains "
                "neither its final nor staged text section"
            )
        staging["required"] = contract is not None
    else:
        staging = {
            "schema": "melee.meta_runtime_staging/v1",
            "required": False,
            "present": False,
            "staged": False,
            "header_rewritten": False,
            "already_staged": False,
            "size": 0,
        }

    unsafe_sections = apploader_unsafe_dol_sections(staged_dol)
    if unsafe_sections:
        section = unsafe_sections[0]
        start = int(section["ram_addr"])
        end = start + int(section["size"])
        raise RuntimeError(
            f"DOL {section['type']} section {section['index']} loads at "
            f"0x{start:08X}..0x{end:08X}, crossing the apploader ceiling "
            f"0x{DOL_APPLOADER_ADDRESS_CEILING:08X}; a valid custom-stage "
            "meta-runtime staging contract is required"
        )
    staging["apploader_safe"] = True
    staging["apploader_ceiling"] = DOL_APPLOADER_ADDRESS_CEILING
    return bytes(staged_dol), staging


def parse_fst_entry(entry: bytes) -> tuple[int, int, int, int]:
    if len(entry) != 0xC:
        raise RuntimeError(f"Invalid FST entry length: {len(entry)}")
    header = read_u32_be(entry, 0)
    entry_type = header >> 24
    name_offset = header & 0x00FFFFFF
    offset_or_parent = read_u32_be(entry, 4)
    size_or_next = read_u32_be(entry, 8)
    return entry_type, name_offset, offset_or_parent, size_or_next


def dol_span(dol_data: bytes) -> int:
    if len(dol_data) < MIN_DOL_HEADER_SIZE:
        raise RuntimeError(f"DOL is too small to contain a valid header: {len(dol_data)} bytes")

    span = 0
    for offset_base, section_count, size_base in ((0x00, 7, 0x90), (0x1C, 11, 0xAC)):
        for index in range(section_count):
            file_offset = read_u32_be(dol_data, offset_base + index * 4)
            size = read_u32_be(dol_data, size_base + index * 4)
            if size > 0:
                span = max(span, file_offset + size)
    return span


def read_dol(path: Path) -> tuple[bytes, int]:
    dol_data = path.read_bytes()
    span = dol_span(dol_data)
    if span > len(dol_data):
        raise RuntimeError(
            f"DOL section table extends past EOF: span 0x{span:X}, file size 0x{len(dol_data):X}"
        )
    return dol_data, span


def decode_disc_title(raw_title: bytes) -> str:
    return raw_title.split(b"\x00", 1)[0].decode("ascii", errors="replace").rstrip()


def read_disc_header(handle: BinaryIO) -> dict[str, int | str]:
    handle.seek(0)
    header = handle.read(8)
    if len(header) != 8:
        raise RuntimeError("ISO is too small to contain a GameCube disc header")
    handle.seek(DISC_TITLE_OFFSET)
    raw_title = handle.read(DISC_TITLE_SIZE)
    if len(raw_title) != DISC_TITLE_SIZE:
        raise RuntimeError("ISO is too small to contain a GameCube disc title")
    return {
        "game_id": header[:6].decode("ascii", errors="replace"),
        "revision": header[7],
        "title": decode_disc_title(raw_title),
    }


def configure_native_builder_disc() -> None:
    """Pin the launcher's identity for shipped player packs, overriding host settings."""
    os.environ[OUTPUT_GAME_ID_ENV_VAR] = NATIVE_BUILDER_GAME_ID
    os.environ[OUTPUT_DISC_TITLE_ENV_VAR] = DEFAULT_OUTPUT_DISC_TITLE


def verify_native_builder_disc(path: Path) -> None:
    """The native host expects the USA Rev 2 Stage Builder disc in slot zero."""
    with path.open("rb") as handle:
        identity = handle.read(8)
        header = read_disc_header(handle)
    expected = NATIVE_BUILDER_GAME_ID.encode("ascii") + bytes((0, EXPECTED_REVISION))
    if identity != expected or header["title"] != DEFAULT_OUTPUT_DISC_TITLE:
        raise ValueError(
            f"Native Stage Builder requires {NATIVE_BUILDER_GAME_ID}, disc 0, revision "
            f"{EXPECTED_REVISION}, titled {DEFAULT_OUTPUT_DISC_TITLE!r}; produced {header!r}"
        )


def validate_disc_header(header: dict[str, int | str]) -> None:
    if header["game_id"] != EXPECTED_GAME_ID or header["revision"] != EXPECTED_REVISION:
        raise RuntimeError(
            "Expected a clean Melee Rev 2 ISO "
            f"({EXPECTED_GAME_ID}, revision {EXPECTED_REVISION}); got "
            f"{header['game_id']}, revision {header['revision']}"
        )


def validate_output_game_id(game_id: str) -> str:
    try:
        encoded_game_id = game_id.encode("ascii")
    except UnicodeEncodeError as exc:
        raise RuntimeError("Output GameCube game ID must contain only ASCII characters") from exc
    if len(encoded_game_id) != 6 or not encoded_game_id.isalnum():
        raise RuntimeError(
            "Output GameCube game ID must be exactly six ASCII letters or digits: "
            f"{game_id!r}"
        )
    return game_id


def validate_output_disc_title(title: str) -> str:
    try:
        encoded_title = title.encode("ascii")
    except UnicodeEncodeError as exc:
        raise RuntimeError("Output GameCube disc title must contain only ASCII characters") from exc
    if not encoded_title:
        raise RuntimeError("Output GameCube disc title must not be empty")
    if len(encoded_title) >= DISC_TITLE_SIZE:
        raise RuntimeError(
            f"Output GameCube disc title must be shorter than {DISC_TITLE_SIZE} ASCII bytes"
        )
    return title


def resolve_output_disc_identity(
    game_id: str | None = None,
    title: str | None = None,
) -> tuple[str, str]:
    resolved_game_id = game_id or os.environ.get(
        OUTPUT_GAME_ID_ENV_VAR, DEFAULT_OUTPUT_GAME_ID
    )
    resolved_title = title or os.environ.get(
        OUTPUT_DISC_TITLE_ENV_VAR, DEFAULT_OUTPUT_DISC_TITLE
    )
    return (
        validate_output_game_id(resolved_game_id),
        validate_output_disc_title(resolved_title),
    )


def write_output_disc_identity(handle: BinaryIO, *, game_id: str, title: str) -> None:
    game_id, title = resolve_output_disc_identity(game_id, title)
    encoded_game_id = game_id.encode("ascii")
    encoded_title = title.encode("ascii")
    handle.seek(0)
    handle.write(encoded_game_id)
    handle.seek(DISC_TITLE_OFFSET)
    handle.write(encoded_title)
    handle.write(b"\x00" * (DISC_TITLE_SIZE - len(encoded_title)))


def read_fst_entries(handle: BinaryIO, fst_offset: int, fst_size: int) -> tuple[int, bytearray]:
    handle.seek(fst_offset)
    root_entry = handle.read(0xC)
    entry_type, _name_offset, _parent, num_entries = parse_fst_entry(root_entry)
    if entry_type != 1:
        raise RuntimeError(f"FST root entry must be a directory, got type {entry_type}")
    entry_table_size = num_entries * 0xC
    if num_entries <= 0:
        raise RuntimeError("FST root entry reported no entries")
    if entry_table_size > fst_size:
        raise RuntimeError(
            f"FST entry table exceeds FST size: 0x{entry_table_size:X} > 0x{fst_size:X}"
        )
    handle.seek(fst_offset)
    entries = bytearray(handle.read(entry_table_size))
    if len(entries) != entry_table_size:
        raise RuntimeError("Could not read the full FST entry table")
    return num_entries, entries


def max_iso_file_end(
    handle: BinaryIO,
    *,
    fst_offset: int,
    fst_size: int,
    iso_size: int,
) -> tuple[int, int, bytearray]:
    num_entries, entries = read_fst_entries(handle, fst_offset, fst_size)
    max_end = fst_offset + fst_size
    for index in range(num_entries):
        entry_offset = index * 0xC
        entry = entries[entry_offset : entry_offset + 0xC]
        entry_type, _name_offset, file_offset, file_size = parse_fst_entry(entry)
        if entry_type not in {0, 1}:
            raise RuntimeError(f"Unsupported FST entry type {entry_type} at index {index}")
        if entry_type == 0:
            file_end = file_offset + file_size
            if file_end > iso_size:
                raise RuntimeError(
                    f"FST file entry {index} extends past ISO EOF: "
                    f"end 0x{file_end:X}, ISO size 0x{iso_size:X}"
                )
            max_end = max(max_end, file_end)
    return max_end, num_entries, entries


def fst_file_ranges(
    entries: bytearray,
    *,
    num_entries: int,
    iso_size: int,
) -> list[tuple[int, int, int]]:
    ranges: list[tuple[int, int, int]] = []
    for index in range(num_entries):
        entry_offset = index * 0xC
        entry = entries[entry_offset : entry_offset + 0xC]
        entry_type, _name_offset, file_offset, file_size = parse_fst_entry(entry)
        if entry_type not in {0, 1}:
            raise RuntimeError(f"Unsupported FST entry type {entry_type} at index {index}")
        if entry_type != 0:
            continue
        file_end = file_offset + file_size
        if file_end > iso_size:
            raise RuntimeError(
                f"FST file entry {index} extends past ISO EOF: "
                f"end 0x{file_end:X}, ISO size 0x{iso_size:X}"
            )
        if file_size > 0:
            ranges.append((file_offset, file_end, index))
    return sorted(ranges)


def ranges_overlap(start_a: int, end_a: int, start_b: int, end_b: int) -> bool:
    return start_a < end_b and start_b < end_a


def plan_iso_layout(iso_path: Path, required_dol_size: int) -> dict[str, int | bool | str]:
    with iso_path.open("rb") as handle:
        file_size = iso_path.stat().st_size
        header = read_disc_header(handle)
        validate_disc_header(header)

        dol_offset = read_file_u32_be(handle, DOL_OFFSET_POINTER)
        fst_offset = read_file_u32_be(handle, FST_OFFSET_POINTER)
        fst_size = read_file_u32_be(handle, FST_SIZE_POINTER)
        fst_max_size = read_file_u32_be(handle, FST_MAX_SIZE_POINTER)
        if fst_offset <= dol_offset:
            raise RuntimeError(
                f"Invalid ISO layout: FST offset 0x{fst_offset:X} is not after DOL offset 0x{dol_offset:X}"
            )
        if fst_offset + fst_size > file_size:
            raise RuntimeError(
                f"FST exceeds ISO size: end 0x{fst_offset + fst_size:X}, ISO size 0x{file_size:X}"
            )

        current_dol_space = fst_offset - dol_offset
        max_end, num_entries, entries = max_iso_file_end(
            handle,
            fst_offset=fst_offset,
            fst_size=fst_size,
            iso_size=file_size,
        )
        file_ranges = fst_file_ranges(
            entries,
            num_entries=num_entries,
            iso_size=file_size,
        )

        required_dol_end = dol_offset + required_dol_size
        new_fst_offset = fst_offset
        if required_dol_end > fst_offset:
            new_fst_offset = align_up(required_dol_end)
        new_fst_end = new_fst_offset + fst_size
        conflicting_file = next(
            (
                (start, end, index)
                for start, end, index in file_ranges
                if ranges_overlap(dol_offset, new_fst_end, start, end)
            ),
            None,
        )

        delta = new_fst_offset - fst_offset
        trailing_slack = file_size - max_end
        can_fit = new_fst_end <= file_size and conflicting_file is None
        first_file_offset = file_ranges[0][0] if file_ranges else file_size
        failure_reason = ""
        if new_fst_end > file_size:
            failure_reason = (
                f"relocated FST ends at 0x{new_fst_end:X}, past ISO EOF 0x{file_size:X}"
            )
        elif conflicting_file is not None:
            start, end, index = conflicting_file
            failure_reason = (
                f"DOL/FST region overlaps FST file entry {index} "
                f"at 0x{start:X}-0x{end:X}"
            )
        return {
            "game_id": str(header["game_id"]),
            "revision": int(header["revision"]),
            "source_disc_title": str(header["title"]),
            "iso_size": file_size,
            "dol_offset": dol_offset,
            "old_fst_offset": fst_offset,
            "new_fst_offset": new_fst_offset,
            "fst_size": fst_size,
            "fst_max_size": fst_max_size,
            "fst_entries": num_entries,
            "old_dol_space": current_dol_space,
            "new_dol_space": new_fst_offset - dol_offset,
            "required_dol_end": required_dol_end,
            "new_fst_end": new_fst_end,
            "first_file_offset": first_file_offset,
            "max_file_end": max_end,
            "trailing_slack": trailing_slack,
            "delta": delta,
            "will_move_fst": delta > 0,
            "fst_relocation_strategy": "fst_only",
            "payload_offsets_preserved": True,
            "iso_growth": 0,
            "will_grow_iso": False,
            "can_fit": can_fit,
            "failure_reason": failure_reason,
        }


def relocate_iso_fst(
    iso_path: Path,
    required_dol_size: int,
) -> dict[str, int | bool | str]:
    with iso_path.open("r+b") as handle:
        layout = plan_iso_layout(iso_path, required_dol_size)
        if not layout["can_fit"]:
            raise RuntimeError(
                "ISO does not have a safe fixed-size gap for the decomp DOL and FST: "
                f"{layout['failure_reason']}"
            )

        result = dict(layout)
        if not layout["will_move_fst"]:
            return result

        old_fst_offset = int(layout["old_fst_offset"])
        new_fst_offset = int(layout["new_fst_offset"])
        fst_size = int(layout["fst_size"])
        handle.seek(old_fst_offset)
        fst_data = handle.read(fst_size)
        if len(fst_data) != fst_size:
            raise RuntimeError("Could not read the complete FST before relocating it")
        handle.seek(new_fst_offset)
        handle.write(fst_data)
        write_file_u32_be(handle, FST_OFFSET_POINTER, new_fst_offset)
        return result


def shift_iso_fst_region(
    iso_path: Path,
    required_dol_size: int,
    *,
    allow_iso_growth: bool = False,
) -> dict[str, int | bool | str]:
    """Backward-compatible name for the fixed-size FST-only relocation."""
    if allow_iso_growth:
        raise RuntimeError(
            "Growing GameCube images is no longer supported; the FST must fit in-place"
        )
    return relocate_iso_fst(iso_path, required_dol_size)


def sha1_bytes(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def sha1_file(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def output_offsets_sidecar_path(output_iso: Path) -> Path:
    return output_iso.with_name(output_iso.name + OFFSETS_SIDECAR_SUFFIX)


def validate_expected_sha1(label: str, actual: str, expected: str | None) -> None:
    if expected is None:
        return
    normalized = expected.strip().lower()
    if actual != normalized:
        raise RuntimeError(f"{label} SHA-1 mismatch: expected {normalized}, got {actual}")


def embedded_dol_sha1(iso_path: Path, dol_size: int) -> str:
    with iso_path.open("rb") as handle:
        dol_offset = read_file_u32_be(handle, DOL_OFFSET_POINTER)
        handle.seek(dol_offset)
        embedded = handle.read(dol_size)
        if len(embedded) != dol_size:
            raise RuntimeError("Could not read the embedded DOL back from the output ISO")
        return sha1_bytes(embedded)


def embedded_dol_span(handle: BinaryIO, dol_offset: int) -> int:
    handle.seek(dol_offset)
    header = handle.read(MIN_DOL_HEADER_SIZE)
    if len(header) != MIN_DOL_HEADER_SIZE:
        raise RuntimeError("Could not read the embedded DOL header")
    span = 0
    for offset_base, section_count, size_base in ((0x00, 7, 0x90), (0x1C, 11, 0xAC)):
        for index in range(section_count):
            file_offset = read_u32_be(header, offset_base + index * 4)
            size = read_u32_be(header, size_base + index * 4)
            if size > 0:
                span = max(span, file_offset + size)
    return span


def compatibility_check(check_id: str, ok: bool, detail: str) -> dict[str, object]:
    return {"id": check_id, "ok": ok, "detail": detail}


def nintendont_compatibility_report(
    iso_path: Path,
    *,
    expected_image_size: int | None = None,
) -> dict[str, object]:
    iso_path = iso_path.expanduser().resolve()
    image_size = iso_path.stat().st_size
    with iso_path.open("rb") as handle:
        header = read_disc_header(handle)
        dol_offset = read_file_u32_be(handle, DOL_OFFSET_POINTER)
        fst_offset = read_file_u32_be(handle, FST_OFFSET_POINTER)
        fst_size = read_file_u32_be(handle, FST_SIZE_POINTER)
        fst_max_size = read_file_u32_be(handle, FST_MAX_SIZE_POINTER)
        if fst_offset + fst_size > image_size:
            raise RuntimeError(
                f"FST exceeds ISO size: end 0x{fst_offset + fst_size:X}, "
                f"ISO size 0x{image_size:X}"
            )
        dol_size = embedded_dol_span(handle, dol_offset)
        handle.seek(dol_offset)
        dol_header = handle.read(MIN_DOL_HEADER_SIZE)
        if len(dol_header) != MIN_DOL_HEADER_SIZE:
            raise RuntimeError("Could not read the embedded DOL header")
        unsafe_dol_sections = apploader_unsafe_dol_sections(dol_header)
        retail_apploader = retail_apploader_report(handle, dol_header)
        max_file_end, num_entries, entries = max_iso_file_end(
            handle,
            fst_offset=fst_offset,
            fst_size=fst_size,
            iso_size=image_size,
        )
        file_ranges = fst_file_ranges(
            entries,
            num_entries=num_entries,
            iso_size=image_size,
        )

    game_id = str(header["game_id"])
    dol_end = dol_offset + dol_size
    fst_end = fst_offset + fst_size
    fst_payload_overlaps = [
        index
        for file_offset, file_end, index in file_ranges
        if ranges_overlap(fst_offset, fst_end, file_offset, file_end)
    ]
    checks = [
        compatibility_check(
            "nintendont_melee_title_hook",
            game_id[:3] == "GAL",
            (
                f"title prefix {game_id[:3]!r} selects Nintendont's Melee patches"
                if game_id[:3] == "GAL"
                else f"title prefix {game_id[:3]!r} skips Nintendont's Melee patches"
            ),
        ),
        compatibility_check(
            "canonical_image_limit",
            image_size <= MAX_GAMECUBE_IMAGE_SIZE,
            f"image size 0x{image_size:X}; maximum 0x{MAX_GAMECUBE_IMAGE_SIZE:X}",
        ),
        compatibility_check(
            "dol_before_fst",
            dol_end <= fst_offset,
            f"DOL ends at 0x{dol_end:X}; FST starts at 0x{fst_offset:X}",
        ),
        compatibility_check(
            "dol_apploader_safe",
            not unsafe_dol_sections,
            (
                f"all DOL sections end below 0x{DOL_APPLOADER_ADDRESS_CEILING:08X}"
                if not unsafe_dol_sections
                else (
                    f"{unsafe_dol_sections[0]['type']} section "
                    f"{unsafe_dol_sections[0]['index']} crosses "
                    f"0x{DOL_APPLOADER_ADDRESS_CEILING:08X}"
                )
            ),
        ),
        compatibility_check(
            "dol_retail_apploader_safe",
            not retail_apploader["unsafe_ranges"],
            (
                f"production-console loader ceiling 0x{retail_apploader['ceiling']:08X}; "
                f"{len(retail_apploader['unsafe_ranges'])} DOL/BSS range(s) exceed it"
            ),
        ),
        compatibility_check(
            "fst_in_image",
            fst_end <= image_size,
            f"FST ends at 0x{fst_end:X}; image ends at 0x{image_size:X}",
        ),
        compatibility_check(
            "fst_clear_of_payloads",
            not fst_payload_overlaps,
            (
                "FST does not overlap file payloads"
                if not fst_payload_overlaps
                else f"FST overlaps file entries {fst_payload_overlaps}"
            ),
        ),
        compatibility_check(
            "files_in_image",
            max_file_end <= image_size,
            f"last FST payload ends at 0x{max_file_end:X}",
        ),
    ]
    if expected_image_size is not None:
        checks.append(
            compatibility_check(
                "source_image_size_preserved",
                image_size == expected_image_size,
                f"output 0x{image_size:X}; source 0x{expected_image_size:X}",
            )
        )
    failed_checks = [check for check in checks if not bool(check["ok"])]
    return {
        "schema": "melee.stage_builder.nintendont_compatibility/v1",
        "iso": str(iso_path),
        "game_id": game_id,
        "disc_title": str(header["title"]),
        "image_size": image_size,
        "expected_image_size": expected_image_size,
        "dol_offset": dol_offset,
        "dol_size": dol_size,
        "dol_end": dol_end,
        "fst_offset": fst_offset,
        "fst_size": fst_size,
        "fst_max_size": fst_max_size,
        "fst_end": fst_end,
        "fst_entries": num_entries,
        "file_count": len(file_ranges),
        "max_file_end": max_file_end,
        "retail_apploader": retail_apploader,
        "checks": checks,
        "failed_checks": failed_checks,
        "compatible": not failed_checks,
    }


def require_nintendont_compatibility(report: dict[str, object]) -> None:
    if bool(report.get("compatible")):
        return
    failed_checks = report.get("failed_checks")
    details = "; ".join(
        str(check.get("detail"))
        for check in failed_checks
        if isinstance(check, dict)
    )
    raise RuntimeError(f"Nintendont compatibility preflight failed: {details}")


def read_fst_catalog(handle: BinaryIO) -> dict[str, object]:
    fst_offset = read_file_u32_be(handle, FST_OFFSET_POINTER)
    fst_size = read_file_u32_be(handle, FST_SIZE_POINTER)
    num_entries, entries = read_fst_entries(handle, fst_offset, fst_size)
    entry_table_size = num_entries * 0xC
    handle.seek(fst_offset + entry_table_size)
    string_table = handle.read(fst_size - entry_table_size)
    if len(string_table) != fst_size - entry_table_size:
        raise RuntimeError("Could not read the complete FST string table")

    names: list[str] = []
    for index in range(num_entries):
        entry = entries[index * 0xC : (index + 1) * 0xC]
        _entry_type, name_offset, _offset_or_parent, _size_or_next = parse_fst_entry(entry)
        if index == 0:
            names.append("")
            continue
        if name_offset >= len(string_table):
            raise RuntimeError(f"FST entry {index} has an invalid name offset")
        end = string_table.find(b"\x00", name_offset)
        if end < 0:
            raise RuntimeError(f"FST entry {index} has an unterminated name")
        names.append(string_table[name_offset:end].decode("ascii", errors="replace"))
    return {
        "fst_offset": fst_offset,
        "fst_size": fst_size,
        "num_entries": num_entries,
        "entries": entries,
        "names": names,
    }


def sha1_file_range(handle: BinaryIO, offset: int, size: int) -> str:
    digest = hashlib.sha1()
    handle.seek(offset)
    remaining = size
    while remaining > 0:
        chunk = handle.read(min(remaining, 1024 * 1024))
        if not chunk:
            raise RuntimeError(
                f"Could not read ISO payload at 0x{offset:X} with size 0x{size:X}"
            )
        digest.update(chunk)
        remaining -= len(chunk)
    return digest.hexdigest()


def retail_payload_integrity_report(
    base_iso: Path,
    output_iso: Path,
    *,
    allowed_pruned_filenames: Iterable[str] = (),
) -> dict[str, object]:
    base_iso = base_iso.expanduser().resolve()
    output_iso = output_iso.expanduser().resolve()
    allowed_pruned = {str(name) for name in allowed_pruned_filenames}
    with base_iso.open("rb") as base_handle, output_iso.open("rb") as output_handle:
        base_catalog = read_fst_catalog(base_handle)
        output_catalog = read_fst_catalog(output_handle)
        base_entries = base_catalog["entries"]
        output_entries = output_catalog["entries"]
        base_names = base_catalog["names"]
        output_names = output_catalog["names"]
        base_count = int(base_catalog["num_entries"])
        output_count = int(output_catalog["num_entries"])
        metadata_mismatches: list[dict[str, object]] = []
        content_mismatches: list[dict[str, object]] = []
        relocations: list[dict[str, object]] = []
        pruned_files: list[dict[str, object]] = []
        unchanged_file_offsets = 0

        if output_count < base_count:
            metadata_mismatches.append(
                {
                    "index": 0,
                    "detail": f"output FST has {output_count} entries; base has {base_count}",
                }
            )
        comparable_count = min(base_count, output_count)
        for index in range(1, comparable_count):
            base_entry = parse_fst_entry(base_entries[index * 0xC : (index + 1) * 0xC])
            output_entry = parse_fst_entry(
                output_entries[index * 0xC : (index + 1) * 0xC]
            )
            base_type, _base_name_offset, base_offset, base_size = base_entry
            output_type, _output_name_offset, output_offset, output_size = output_entry
            base_name = str(base_names[index])
            output_name = str(output_names[index])
            if (
                base_type == 0
                and output_type == 0
                and base_name == output_name
                and base_name in allowed_pruned
                and output_offset == 0
                and output_size == 0
            ):
                pruned_files.append(
                    {
                        "index": index,
                        "name": base_name,
                        "base_offset": base_offset,
                        "base_size": base_size,
                        "reclaimed_bytes": base_size,
                    }
                )
                continue
            if (
                base_type != output_type
                or base_name != output_name
                or (base_type == 0 and base_size != output_size)
                or (
                    base_type == 1
                    and (base_offset, base_size) != (output_offset, output_size)
                )
            ):
                metadata_mismatches.append(
                    {
                        "index": index,
                        "base_name": base_name,
                        "output_name": output_name,
                        "base_entry": base_entry,
                        "output_entry": output_entry,
                    }
                )
                continue
            if base_type != 0:
                continue
            if base_offset == output_offset:
                unchanged_file_offsets += 1
                continue
            base_sha1 = sha1_file_range(base_handle, base_offset, base_size)
            output_sha1 = sha1_file_range(output_handle, output_offset, output_size)
            relocation = {
                "index": index,
                "name": base_name,
                "base_offset": base_offset,
                "output_offset": output_offset,
                "size": base_size,
                "base_sha1": base_sha1,
                "output_sha1": output_sha1,
                "content_matches": base_sha1 == output_sha1,
            }
            relocations.append(relocation)
            if base_sha1 != output_sha1:
                content_mismatches.append(relocation)

    compatible = not metadata_mismatches and not content_mismatches
    return {
        "schema": "melee.stage_builder.retail_payload_integrity/v1",
        "base_iso": str(base_iso),
        "output_iso": str(output_iso),
        "base_fst_entries": base_count,
        "output_fst_entries": output_count,
        "unchanged_file_offsets": unchanged_file_offsets,
        "relocations": relocations,
        "pruned_files": pruned_files,
        "allowed_pruned_filenames": sorted(allowed_pruned),
        "metadata_mismatches": metadata_mismatches,
        "content_mismatches": content_mismatches,
        "compatible": compatible,
    }


def require_retail_payload_integrity(report: dict[str, object]) -> None:
    if bool(report.get("compatible")):
        return
    raise RuntimeError(
        "Retail ISO payload integrity check failed: "
        f"{len(report.get('metadata_mismatches', []))} metadata mismatch(es), "
        f"{len(report.get('content_mismatches', []))} content mismatch(es)"
    )


def build_iso_patch_summary(
    *,
    base_iso: Path,
    dol_path: Path,
    output_iso: Path,
    dry_run: bool,
    offsets_path: Path | None = None,
    expect_base_sha1: str | None = None,
    expect_dol_sha1: str | None = None,
    output_game_id: str | None = None,
    output_disc_title: str | None = None,
    require_console_compatibility: bool = True,
    allow_iso_growth: bool = False,
) -> dict[str, object]:
    base_iso = base_iso.expanduser().resolve()
    dol_path = dol_path.expanduser().resolve()
    output_iso = output_iso.expanduser().resolve()
    if not base_iso.is_file():
        raise RuntimeError(f"Base ISO does not exist: {base_iso}")
    if not dol_path.is_file():
        raise RuntimeError(f"DOL does not exist: {dol_path}")
    if offsets_path is not None:
        offsets_path = offsets_path.expanduser().resolve()
        if not offsets_path.is_file():
            raise RuntimeError(f"Offsets file does not exist: {offsets_path}")
    if not dry_run:
        if output_iso == base_iso:
            raise RuntimeError(
                "Refusing to modify the base ISO in place. Use a separate output path."
            )
        if output_iso == dol_path:
            raise RuntimeError("Refusing to overwrite the input DOL. Use a separate output path.")

    if allow_iso_growth:
        raise RuntimeError(
            "Growing GameCube images is no longer supported; use fixed-size FST relocation"
        )
    output_game_id, output_disc_title = resolve_output_disc_identity(
        output_game_id,
        output_disc_title,
    )

    source_dol_data, dol_file_span = read_dol(dol_path)
    offsets = read_agent_offsets(offsets_path) if offsets_path is not None else None
    dol_data, meta_runtime_staging = prepare_dol_for_apploader(
        source_dol_data,
        offsets=offsets,
    )
    with base_iso.open("rb") as handle:
        retail_apploader = prepare_retail_apploader(handle, dol_data)
    required_dol_size = max(len(dol_data), dol_file_span)
    layout = plan_iso_layout(base_iso, required_dol_size)
    if not layout["can_fit"]:
        raise RuntimeError(
            "ISO does not have a safe fixed-size gap for the decomp DOL and FST: "
            f"{layout['failure_reason']}"
        )

    dol_sha1 = sha1_bytes(source_dol_data)
    packaged_dol_sha1 = sha1_bytes(dol_data)
    validate_expected_sha1("DOL", dol_sha1, expect_dol_sha1)
    base_iso_sha1 = None
    if expect_base_sha1 is not None:
        base_iso_sha1 = sha1_file(base_iso)
        validate_expected_sha1("Base ISO", base_iso_sha1, expect_base_sha1)
    embedded_sha1 = None
    output_disc_header = None
    compatibility_report = None
    output_offsets_path = output_offsets_sidecar_path(output_iso) if offsets_path is not None else None

    if not dry_run:
        output_iso.parent.mkdir(parents=True, exist_ok=True)
        temp_handle = tempfile.NamedTemporaryFile(
            prefix=f".{output_iso.name}.", suffix=".tmp", dir=output_iso.parent, delete=False
        )
        temp_output = Path(temp_handle.name)
        temp_handle.close()
        try:
            shutil.copy2(base_iso, temp_output)
            layout = relocate_iso_fst(temp_output, required_dol_size)

            with temp_output.open("r+b") as handle:
                retail_apploader = prepare_retail_apploader(handle, dol_data, apply=True)
                write_output_disc_identity(
                    handle,
                    game_id=output_game_id,
                    title=output_disc_title,
                )
                dol_offset = read_file_u32_be(handle, DOL_OFFSET_POINTER)
                fst_offset = read_file_u32_be(handle, FST_OFFSET_POINTER)
                handle.seek(dol_offset)
                handle.write(dol_data)

                pad_start = dol_offset + len(dol_data)
                if pad_start < fst_offset:
                    handle.seek(pad_start)
                    remaining = fst_offset - pad_start
                    zero_chunk = b"\x00" * min(remaining, 0x10000)
                    while remaining > 0:
                        to_write = min(remaining, len(zero_chunk))
                        handle.write(zero_chunk[:to_write])
                        remaining -= to_write

                output_disc_header = read_disc_header(handle)

            embedded_sha1 = embedded_dol_sha1(temp_output, len(dol_data))
            if embedded_sha1 != packaged_dol_sha1:
                raise RuntimeError(
                    "Embedded DOL SHA-1 mismatch: "
                    f"expected {packaged_dol_sha1}, got {embedded_sha1}"
                )
            compatibility_report = nintendont_compatibility_report(
                temp_output,
                expected_image_size=base_iso.stat().st_size,
            )
            if require_console_compatibility:
                require_nintendont_compatibility(compatibility_report)
            temp_output.replace(output_iso)
            if offsets_path is not None and output_offsets_path is not None:
                shutil.copy2(offsets_path, output_offsets_path)
        except Exception:
            temp_output.unlink(missing_ok=True)
            raise

    summary = {
        "base_iso": str(base_iso),
        "output_iso": str(output_iso),
        "dol": str(dol_path),
        "dol_size": len(dol_data),
        "dol_file_span": dol_file_span,
        "dol_required_space": required_dol_size,
        "dol_sha1": dol_sha1,
        "packaged_dol_sha1": packaged_dol_sha1,
        "meta_runtime_staging": meta_runtime_staging,
        "retail_apploader": retail_apploader,
        "dry_run": dry_run,
        "source_game_id": str(layout["game_id"]),
        "source_disc_title": str(layout["source_disc_title"]),
        "output_game_id": output_game_id,
        "output_disc_title": output_disc_title,
        "require_console_compatibility": require_console_compatibility,
        "layout": layout,
    }
    if output_disc_header is not None:
        summary["output_disc_header"] = output_disc_header
    if embedded_sha1 is not None:
        summary["embedded_dol_sha1"] = embedded_sha1
    if compatibility_report is not None:
        summary["nintendont_compatibility"] = compatibility_report
    if offsets_path is not None:
        summary["offsets"] = str(offsets_path)
        summary["output_offsets"] = str(output_offsets_path)
    if base_iso_sha1 is not None:
        summary["base_iso_sha1"] = base_iso_sha1
    return summary


def parse_args() -> argparse.Namespace:
    root = repo_root()
    parser = argparse.ArgumentParser(
        description="Copy a clean Melee ISO and replace its main.dol with a decomp build."
    )
    parser.add_argument(
        "--base-iso",
        type=Path,
        help="Clean Rev 2 ISO. Defaults to the repo/sibling/runtime candidates.",
    )
    parser.add_argument(
        "--dol",
        type=Path,
        default=root / "melee-decomp/build/GALE01/main.dol",
        help="DOL to insert. Defaults to ./melee-decomp/build/GALE01/main.dol.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=root / ".runtime/artifacts/decomp_main_dol.iso",
        help="Output ISO path. Defaults to ./.runtime/artifacts/decomp_main_dol.iso.",
    )
    parser.add_argument(
        "--offsets",
        type=Path,
        default=None,
        help=(
            "Decomp-generated agent offsets JSON to copy beside the output ISO. "
            "Defaults to agent-offsets.json beside the selected DOL; a missing "
            "sidecar is allowed only for the default DOL."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON summary only.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs and report the planned ISO layout without writing an output ISO.",
    )
    parser.add_argument(
        "--expect-base-sha1",
        help="Fail unless the selected base ISO has this SHA-1. Hashes the full ISO only when set.",
    )
    parser.add_argument(
        "--expect-dol-sha1",
        help="Fail unless the selected decomp DOL has this SHA-1.",
    )
    parser.add_argument(
        "--output-game-id",
        help=(
            "Six-character GameCube disc ID. Defaults to GALE01 (or "
            f"${OUTPUT_GAME_ID_ENV_VAR}). IDs beginning with GAL retain "
            "Nintendont's Melee-specific patches."
        ),
    )
    parser.add_argument(
        "--output-title",
        help=(
            "Internal disc title shown by loaders. Defaults to "
            f"{DEFAULT_OUTPUT_DISC_TITLE!r} (or ${OUTPUT_DISC_TITLE_ENV_VAR})."
        ),
    )
    parser.add_argument(
        "--allow-console-incompatible-id",
        action="store_true",
        help=(
            "Allow an output ID that does not select Nintendont's Melee hooks. "
            "The compatibility report will still record the failure."
        ),
    )
    return parser.parse_args()


def resolve_base_iso(base_iso_arg: Path | None) -> Path:
    if base_iso_arg is not None:
        base_iso = base_iso_arg.expanduser().resolve()
        if not base_iso.is_file():
            raise SystemExit(f"Explicit base ISO does not exist: {base_iso}")
        return base_iso

    for env_var in BASE_ISO_ENV_VARS:
        value = os.environ.get(env_var)
        if value:
            base_iso = Path(value).expanduser().resolve()
            if not base_iso.is_file():
                raise SystemExit(f"{env_var} points to missing base ISO: {base_iso}")
            return base_iso

    try:
        return melee_iso.discover_melee_rev2_iso(
            repo_root() / "iso",
            selection_hint="--base-iso or MELEE_STAGE_BUILDER_ISO",
        )
    except melee_iso.IsoDiscoveryError as error:
        raise SystemExit(str(error)) from error


def resolve_offsets_path(dol_path: Path, offsets_arg: Path | None) -> Path | None:
    """Select offsets that belong to the selected DOL.

    The canonical build keeps its optional offsets in the canonical build
    directory. Any other DOL must carry an adjacent agent-offsets.json or have
    one named explicitly so it cannot be paired with stale canonical offsets.
    """
    if offsets_arg is not None:
        offsets_path = offsets_arg.expanduser().resolve()
        if not offsets_path.is_file():
            raise SystemExit(f"Explicit offsets file does not exist: {offsets_path}")
        return offsets_path

    default_dol_path = (
        repo_root() / "melee-decomp/build/GALE01/main.dol"
    ).resolve()
    adjacent_offsets_path = (dol_path.parent / "agent-offsets.json").resolve()
    if adjacent_offsets_path.is_file():
        return adjacent_offsets_path
    if dol_path == default_dol_path:
        return None

    raise SystemExit(
        "Selected a non-default DOL without matching agent offsets: "
        f"{dol_path}. Expected {adjacent_offsets_path}; "
        "build the offsets beside this DOL or pass --offsets explicitly."
    )


def main() -> int:
    args = parse_args()
    base_iso = resolve_base_iso(args.base_iso)

    dol_path = args.dol.expanduser().resolve()
    if not dol_path.is_file():
        raise SystemExit(f"DOL does not exist: {dol_path}")
    offsets_path = resolve_offsets_path(dol_path, args.offsets)

    output_iso = args.output.expanduser().resolve()
    if output_iso == base_iso and not args.dry_run:
        raise SystemExit("Refusing to modify the base ISO in place. Use a separate --output path.")

    try:
        summary = build_iso_patch_summary(
            base_iso=base_iso,
            dol_path=dol_path,
            output_iso=output_iso,
            dry_run=args.dry_run,
            offsets_path=offsets_path,
            expect_base_sha1=args.expect_base_sha1,
            expect_dol_sha1=args.expect_dol_sha1,
            output_game_id=args.output_game_id,
            output_disc_title=args.output_title,
            require_console_compatibility=not args.allow_console_incompatible_id,
        )
    except RuntimeError as error:
        raise SystemExit(str(error)) from error

    layout = summary["layout"]
    dol_sha1 = str(summary["dol_sha1"])
    packaged_dol_sha1 = str(summary["packaged_dol_sha1"])
    embedded_sha1 = summary.get("embedded_dol_sha1")

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        if args.dry_run:
            print("Dry run OK; no ISO was written.")
            print(f"Planned output: {output_iso}")
        else:
            print(f"Wrote {output_iso}")
        print(f"Source DOL SHA-1: {dol_sha1}")
        if packaged_dol_sha1 != dol_sha1:
            print(f"Apploader-staged DOL SHA-1: {packaged_dol_sha1}")
        print(
            f"DOL size: 0x{int(summary['dol_size']):X}; "
            f"file span: 0x{int(summary['dol_file_span']):X}; "
            f"required space: 0x{int(summary['dol_required_space']):X}"
        )
        staging = summary["meta_runtime_staging"]
        if isinstance(staging, dict) and staging.get("required"):
            if staging.get("header_rewritten"):
                action = "header rewrite planned" if args.dry_run else "header rewritten"
            else:
                action = "already staged"
            print(
                "Meta-runtime staging: "
                f"{action}; 0x{int(staging['final_address']):08X} -> "
                f"0x{int(staging['load_address']):08X}; "
                f"size 0x{int(staging['size']):X}"
            )
        print(
            f"Disc identity: {summary['output_game_id']} / "
            f"{summary['output_disc_title']}"
        )
        if isinstance(layout, dict) and layout["delta"]:
            print(
                "FST-only relocation: "
                f"0x{layout['delta']:X}: 0x{layout['old_fst_offset']:X} -> "
                f"0x{layout['new_fst_offset']:X}"
            )
        else:
            print("Existing DOL region is large enough; FST does not need to move.")
        if embedded_sha1 is not None:
            print(f"Embedded DOL SHA-1 verified: {embedded_sha1}")
        compatibility = summary.get("nintendont_compatibility")
        if isinstance(compatibility, dict):
            status = "PASS" if compatibility.get("compatible") else "FAIL"
            print(f"Nintendont compatibility: {status}")
        if summary.get("output_offsets"):
            print(f"Offsets sidecar: {summary['output_offsets']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
