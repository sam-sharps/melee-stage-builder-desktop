#!/usr/bin/env -S uv run python
"""Read a Dolphin state without launching it; check native FoD reflection binding."""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import hashlib
import json
from pathlib import Path
import struct


MAX_STATE_SIZE = 512 * 1024 * 1024
FIELDS = {
    "map_id": ("grCustomFountainReflectionMapId", ">i"),
    "bind_count": ("grCustomFountainReflectionBindCount", ">I"),
    "matrix_updates": ("grCustomFountainReflectionMatrixUpdates", ">I"),
}


def decompress_state(data: bytes) -> tuple[bytes, dict]:
    if len(data) < 48 or data[:6] != b"GALE01":
        raise ValueError("Expected a GALE01 Dolphin file state")
    cookie, version_length = struct.unpack_from("<II", data, 24)
    if not 0 < version_length <= 4096:
        raise ValueError("Invalid Dolphin version header")
    offset = 32 + version_length
    version = data[32:offset].decode("utf-8")
    header, compression, skip, size = struct.unpack_from("<HHIQ", data, offset)
    offset += 16 + skip
    if header != 1 or not 0 < size <= MAX_STATE_SIZE or offset > len(data):
        raise ValueError("Unsupported or invalid extended state header")
    metadata = dict(dolphin_version=version, state_version=cookie - 0xBAADBABE,
                    compression=compression, uncompressed_size=size)
    if compression == 0:
        raw = data[offset:]
        if len(raw) != size:
            raise ValueError("Uncompressed state length mismatch")
        return raw, metadata
    if compression != 1:
        raise ValueError("Only uncompressed and LZ4 Dolphin states are supported")
    library = ctypes.util.find_library("lz4")
    if not library:
        for candidate in ("/opt/homebrew/lib/liblz4.dylib", "/usr/local/lib/liblz4.dylib"):
            if Path(candidate).is_file():
                library = candidate
                break
    if not library:
        raise ValueError("The local LZ4 shared library is unavailable")
    lib = ctypes.CDLL(library)
    decode = lib.LZ4_decompress_safe
    decode.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    decode.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(size)
    written = 0
    while written < size:
        if offset + 4 > len(data):
            raise ValueError("Truncated LZ4 chunk header")
        length = struct.unpack_from("<i", data, offset)[0]
        offset += 4
        if length <= 0 or offset + length > len(data):
            raise ValueError("Invalid LZ4 chunk length")
        chunk = data[offset:offset + length]
        offset += length
        got = decode(chunk, ctypes.byref(buffer, written), length, size - written)
        if got <= 0:
            raise ValueError("LZ4 decompression failed")
        written += got
    if written != size or offset != len(data):
        raise ValueError("State payload length mismatch")
    return buffer.raw, metadata


def locate_ram(raw: bytes) -> tuple[int, int]:
    """Find GC MEM1 using the exact MemoryManager::DoState header and markers."""
    matches = []
    offset = 0
    while (offset := raw.find(b"GALE01", offset)) >= 0:
        base = offset
        offset += 1
        if base < 22:
            continue
        ram_size, l1_size, fake, fake_size, exram, exram_size = struct.unpack_from(
            "<IIBIBI", raw, base - 18)
        if (ram_size not in (0x1800000, 0x2000000) or l1_size != 0x40000 or
                fake not in (0, 1) or fake_size != (0x2000000 if fake else 0) or
                exram != 0 or exram_size != 0):
            continue
        markers = [base - 22, base + ram_size + l1_size]
        markers += [markers[-1] + 4 + fake_size]
        markers += [markers[-1] + 4, markers[-1] + 8]
        if all(p + 4 <= len(raw) and raw[p:p + 4] == b"\x42\0\0\0" for p in markers):
            matches.append((base, ram_size))
    if len(matches) != 1:
        raise ValueError(f"Expected one validated GC memory image; found {len(matches)}")
    return matches[0]


def read_fields(raw: bytes, offsets: dict) -> tuple[dict, dict]:
    base, ram_size = locate_ram(raw)
    result = {}
    for name, (symbol, fmt) in FIELDS.items():
        address = offsets["symbols"][symbol]["address"]
        address = int(address, 0) if isinstance(address, str) else address
        displacement = address - 0x80000000
        if not 0 <= displacement <= min(ram_size, 0x1800000) - 4:
            raise ValueError(f"Symbol outside GC RAM: {symbol}")
        result[name] = struct.unpack_from(fmt, raw, base + displacement)[0]
    return result, dict(offset_in_state=base, serialized_size=ram_size,
                        readable_mem1_size=min(ram_size, 0x1800000))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--offsets", type=Path, required=True)
    parser.add_argument("--expect-map", type=int, choices=(3, 5), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--ram-output", type=Path)
    args = parser.parse_args()
    state = args.state.read_bytes()
    offset_bytes = args.offsets.read_bytes()
    raw, metadata = decompress_state(state)
    fields, location = read_fields(raw, json.loads(offset_bytes))
    checks = {
        "expected_reflection_map": fields["map_id"] == args.expect_map,
        "one_successful_binding": fields["bind_count"] == 1,
        "reflection_matrix_updated": fields["matrix_updates"] > 0,
        "source_state_unchanged": hashlib.sha1(args.state.read_bytes()).digest() == hashlib.sha1(state).digest(),
    }
    if args.ram_output:
        start = location["offset_in_state"]
        args.ram_output.write_bytes(raw[start:start + location["readable_mem1_size"]])
    report = dict(schema="melee.fountain_reflection_state/v1", ok=all(checks.values()),
                  state=str(args.state.resolve()), state_sha1=hashlib.sha1(state).hexdigest(),
                  offsets=str(args.offsets.resolve()), offsets_sha1=hashlib.sha1(offset_bytes).hexdigest(),
                  metadata=metadata, memory=location, fields=fields, checks=checks,
                  limitation="This reads game state; rendered reflection pixels require separate image review.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
