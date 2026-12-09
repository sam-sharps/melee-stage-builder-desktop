"""Prepare reviewed imported animation defects without changing creator assets.

Terminal Battlefield's water translates by 1.25/8.333 texture repeats before
resetting every 1199 frames. That resets the visible water phase. Extend just
those two UV loops to whole repeats, retaining texture scale and scroll speed.
"""
from __future__ import annotations

import hashlib
import struct
from pathlib import Path


SCHEMA = "melee.stage_animation_loops/v1"
TERMINAL_SHA1 = "96d210738f77b4bde3b760b78591db8d54f459eb"
TERMINAL_WATER_AOBJS = (1547404, 1547304)
TERMINAL_WATER_TOBJS = (0x179390, 0x1793EC)
# 0.3 * (repeat / scale) is 3 horizontal and 20 vertical texture periods.
# The nearest integer frame duration changes the original speed by 0.014%.
WATER_PERIOD = 2878


def prepare(stage_id: str, data: bytes) -> tuple[bytes, dict]:
    """Apply an asset-specific correction only to its verified source revision."""
    source_hash = hashlib.sha256(data).hexdigest()
    report = {"schema": SCHEMA, "stage_id": stage_id,
              "source_sha256": source_hash, "output_sha256": source_hash,
              "corrected_loop_count": 0, "patches": []}
    if stage_id != "terminal_battlefield":
        return data, report
    if hashlib.sha1(data).hexdigest() != TERMINAL_SHA1:
        raise RuntimeError("Terminal water preparation requires its reviewed source archive")
    size, data_size, reloc_count = struct.unpack_from(">3I", data)
    relocations = struct.unpack_from(f">{reloc_count}I", data, 32 + data_size)
    output = bytearray(data[:32 + data_size])
    for layer, aobj in enumerate(TERMINAL_WATER_AOBJS):
        # The full source fingerprint binds these descriptors to the two water
        # materials, not to geometry, collision, camera or other animation.
        struct.pack_into(">f", output, 32 + aobj + 4, float(WATER_PERIOD))
        for channel, desc in ((2, aobj + 36), (3, aobj + 56)):
            if relocations.count(desc + 16) != 1:
                raise RuntimeError("Water animation stream lacks one relocation entry")
            end = -0.425 if layer == 1 and channel == 2 else 0.175
            # HSD FObj uses little-endian float keys and a variable-length wait.
            # LIN with two keys, first -0.125, 2878 ticks, then end, zero wait.
            stream = b"\x12" + struct.pack("<f", -0.125) + bytes((
                (WATER_PERIOD & 127) | 128, WATER_PERIOD >> 7,
            )) + struct.pack("<f", end) + b"\0"
            offset = len(output) - 32
            output.extend(stream)
            struct.pack_into(">I", output, 32 + desc + 4, len(stream))
            output[32 + desc + 13] = 0  # HSD_A_FRAC_FLOAT
            struct.pack_into(">I", output, 32 + desc + 16, offset)
            report["patches"].append({"aobj": aobj, "fobj": desc,
                "channel": channel, "stream_offset": offset,
                "start": -0.125, "end": end, "period_frames": WATER_PERIOD})
    # Preserve all existing addresses and all relocation/public/external tables.
    new_data_size = len(output) - 32
    output.extend(data[32 + data_size:])
    struct.pack_into(">2I", output, 0, size + new_data_size - data_size, new_data_size)
    result = bytes(output)
    report.update(output_sha256=hashlib.sha256(result).hexdigest(),
                  corrected_loop_count=2)
    return result, report


def prepare_file(stage_id: str, source: Path, destination: Path) -> dict:
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve():
        raise RuntimeError("Prepared animation must not overwrite its source")
    output, report = prepare(stage_id, source.read_bytes())
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(output)
    return report
