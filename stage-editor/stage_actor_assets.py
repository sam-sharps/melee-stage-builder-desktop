"""Reproducible, private source derivations for curated stage characters."""
from __future__ import annotations

import hashlib
from pathlib import Path
import struct
import os
import tempfile

ROOT = Path(__file__).resolve().parents[1]
WHISPY_SOURCE_METHOD = "curated_whispy_standalone_crown"
WHISPY_RETAIL_SHA1 = "99ce0c92cef70c56c0e6d059ebd9ac8a42897da0"
WHISPY_CANOPY_JOINT = 0x2428
WHISPY_CANOPY_SCALE_X = 0.48
WHISPY_CANOPY_CENTER_X = -17.0


def prepare_whispy_source(source_path: Path | None = None,
                          output_dir: Path | None = None) -> Path:
    """Compress the complete forest crown over Whispy's central trunk.

    The native stage uses five continuous leaf panels. Selecting just the
    central panel leaves a visibly cut strip. This separate archive retains all
    five panels and changes only their shared JObj pose, leaving terrain and
    original Dream Land byte-for-byte unchanged.
    """
    source_path = source_path or ROOT / ".runtime/stage-builder/raw/GrOp.dat"
    original = source_path.read_bytes()
    if hashlib.sha1(original).hexdigest() != WHISPY_RETAIL_SHA1:
        raise ValueError("Whispy source archive changed; re-review canopy ownership")
    output = bytearray(original)
    joint = 32 + WHISPY_CANOPY_JOINT
    if struct.unpack_from(">9f", original, joint + 0x14) != (
            0, 0, 0, 1, 1, 1, 0, 0, 0):
        raise ValueError("Whispy canopy bind pose changed")
    struct.pack_into(">f", output, joint + 0x20, WHISPY_CANOPY_SCALE_X)
    struct.pack_into(">f", output, joint + 0x2C, WHISPY_CANOPY_CENTER_X)
    digest = hashlib.sha1(output).hexdigest()
    folder = output_dir or ROOT / ".runtime/stage-builder/stage-actor-sources"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"GrOp-whispy-{digest}.dat"
    if not path.exists() or path.read_bytes() != output:
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".dat.tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(output)
        try:
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return path


def ensure_derived_actor_source(source: dict) -> None:
    """Rebuild a missing cache on normal validation or direct DAT compilation."""
    if source.get("method") != WHISPY_SOURCE_METHOD:
        return
    source_path = Path(source["sourceDat"])
    if not source_path.is_absolute():
        source_path = ROOT / source_path
    if source_path.is_file() and hashlib.sha1(source_path.read_bytes()).hexdigest() == source.get("sha1"):
        return
    if not (ROOT / ".runtime/stage-builder/raw/GrOp.dat").is_file():
        # The normal availability check will report the missing source. An
        # unprepared private archive must not break the whole public catalog.
        return
    generated = prepare_whispy_source()
    if generated.resolve() != source_path.resolve() or hashlib.sha1(generated.read_bytes()).hexdigest() != source.get("sha1"):
        raise ValueError("Whispy manifest does not match its reproducible source derivation")
