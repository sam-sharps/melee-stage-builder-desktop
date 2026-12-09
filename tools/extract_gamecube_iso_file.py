#!/usr/bin/env -S uv run python
"""List or extract files from a GameCube ISO by FST path."""

from __future__ import annotations

import argparse
import json
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable


FST_OFFSET_POINTER = 0x424
FST_SIZE_POINTER = 0x428


@dataclass(frozen=True)
class FstEntry:
    index: int
    path: str
    is_dir: bool
    file_offset: int
    size: int
    next_index: int


def read_u32_be(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def read_file_u32_be(handle: BinaryIO, offset: int) -> int:
    handle.seek(offset)
    data = handle.read(4)
    if len(data) != 4:
        raise RuntimeError(f"Could not read 4 bytes at ISO offset 0x{offset:X}")
    return read_u32_be(data, 0)


def parse_entry(raw: bytes) -> tuple[int, int, int, int]:
    if len(raw) != 0xC:
        raise RuntimeError(f"Invalid FST entry length: {len(raw)}")
    header = read_u32_be(raw, 0)
    entry_type = header >> 24
    name_offset = header & 0x00FFFFFF
    offset_or_parent = read_u32_be(raw, 4)
    size_or_next = read_u32_be(raw, 8)
    if entry_type not in (0, 1):
        raise RuntimeError(f"Unsupported FST entry type {entry_type}")
    return entry_type, name_offset, offset_or_parent, size_or_next


def read_c_string(data: bytes, offset: int) -> str:
    try:
        end = data.index(b"\x00", offset)
    except ValueError as exc:
        raise RuntimeError(f"Unterminated FST string at 0x{offset:X}") from exc
    return data[offset:end].decode("shift_jis", errors="replace")


def read_fst(handle: BinaryIO) -> list[FstEntry]:
    fst_offset = read_file_u32_be(handle, FST_OFFSET_POINTER)
    fst_size = read_file_u32_be(handle, FST_SIZE_POINTER)
    handle.seek(fst_offset)
    fst = handle.read(fst_size)
    if len(fst) != fst_size:
        raise RuntimeError("Could not read complete FST")

    root_type, _root_name, _root_parent, entry_count = parse_entry(fst[:0xC])
    if root_type != 1:
        raise RuntimeError(f"FST root must be a directory, got type {root_type}")
    if entry_count <= 0:
        raise RuntimeError("FST root entry count is empty")

    entry_table_size = entry_count * 0xC
    if entry_table_size > len(fst):
        raise RuntimeError(
            f"FST entry table exceeds FST size: 0x{entry_table_size:X} > 0x{len(fst):X}"
        )
    entry_table = fst[:entry_table_size]
    string_table = fst[entry_table_size:]

    entries: list[tuple[int, int, int, int]] = []
    for index in range(entry_count):
        raw = entry_table[index * 0xC : (index + 1) * 0xC]
        entries.append(parse_entry(raw))

    discovered: list[FstEntry] = []

    def walk_dir(index: int, prefix: str) -> int:
        entry_type, _name_offset, _parent_index, next_index = entries[index]
        if entry_type != 1:
            raise RuntimeError(f"Entry {index} is not a directory")
        child = index + 1
        while child < next_index:
            child_type, name_offset, file_offset_or_parent, size_or_next = entries[child]
            name = read_c_string(string_table, name_offset)
            path = f"{prefix}/{name}" if prefix else name
            if child_type == 1:
                discovered.append(
                    FstEntry(
                        index=child,
                        path=path,
                        is_dir=True,
                        file_offset=0,
                        size=0,
                        next_index=size_or_next,
                    )
                )
                child = walk_dir(child, path)
            else:
                discovered.append(
                    FstEntry(
                        index=child,
                        path=path,
                        is_dir=False,
                        file_offset=file_offset_or_parent,
                        size=size_or_next,
                        next_index=child + 1,
                    )
                )
                child += 1
        return next_index

    walk_dir(0, "")
    return discovered


def normalize_path(path: str) -> str:
    return path.strip().replace("\\", "/").lstrip("/")


def matching_entries(entries: Iterable[FstEntry], requested: str) -> list[FstEntry]:
    normalized = normalize_path(requested)
    return [entry for entry in entries if entry.path == normalized]


def extract_file(handle: BinaryIO, entry: FstEntry, output: Path) -> dict[str, object]:
    if entry.is_dir:
        raise RuntimeError(f"{entry.path} is a directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    handle.seek(entry.file_offset)
    data = handle.read(entry.size)
    if len(data) != entry.size:
        raise RuntimeError(f"Could not read complete file {entry.path}")
    output.write_bytes(data)
    return {
        "path": entry.path,
        "index": entry.index,
        "file_offset": entry.file_offset,
        "size": entry.size,
        "output": str(output),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, required=True, help="GameCube ISO path.")
    parser.add_argument("--path", help="FST path to extract, such as /GrOHy.dat.")
    parser.add_argument("--output", type=Path, help="Output file for --path.")
    parser.add_argument("--list", action="store_true", help="List matching files instead of extracting.")
    parser.add_argument("--contains", help="Case-insensitive path substring for --list.")
    args = parser.parse_args(argv)

    with args.iso.open("rb") as handle:
        entries = read_fst(handle)
        if args.list:
            query = args.contains.lower() if args.contains else None
            payload = [
                {
                    "index": entry.index,
                    "path": entry.path,
                    "kind": "dir" if entry.is_dir else "file",
                    "file_offset": entry.file_offset if not entry.is_dir else None,
                    "size": entry.size if not entry.is_dir else None,
                }
                for entry in entries
                if query is None or query in entry.path.lower()
            ]
            print(json.dumps({"entries": payload}, indent=2))
            return 0

        if not args.path or not args.output:
            parser.error("--path and --output are required unless --list is used")
        matches = matching_entries(entries, args.path)
        if not matches:
            raise RuntimeError(f"FST path not found: {args.path}")
        if len(matches) > 1:
            raise RuntimeError(f"FST path is ambiguous: {args.path}")
        result = extract_file(handle, matches[0], args.output)
        print(json.dumps(result, indent=2))
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
