#!/usr/bin/env -S uv run python
"""Bind Namek artwork to Stadium's native screen and terrain lifecycles.

The creator inserted nine scenery joints before the original twelve screen
joints. Stadium's callbacks address those twelve by ordinal, so the original
screen tree must come first, with the original material-animation subtree
following the scenery. Normal-floor artwork belongs to transient map 5, not
the persistent scenery in map 2. Compose translations when moving these trees.
Geometry and collision stay unchanged. A uniform transparent image is compacted
to fit GX's 10-bit dimensions, and an existing palette is copied to a GX-aligned
address. Both repairs preserve every sampled color and existing UV coordinate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path

SOURCE_SHA256 = "ab7b511f9985166b322d3060bef52a382df06be2dad02b0523d33c218b629607"

# Data-section-relative sites, expected words, replacement words. The source is
# hash-bound; these offsets must never be guessed for another archive revision.
PATCHES = (
    (0x1F25F4, 0x0033227C, 0x00333C58),  # Map 1 starts at the retail screen root.
    (0x333C24, 0x00333C58, 0),           # Detach screens from scenery siblings.
    (0x333F24, 0, 0x0033227C),           # Append scenery after all retail joints.
    (0x333C88, 0x435C0000, 0),           # Screen world Y: -220 + 220 = 0.
    (0x333C8C, 0xC4098000, 0xC3CD0000),  # Screen world Z: 140 - 550 = -410.
    (0x3322B0, 0x430C0000, 0x44098000),  # Scenery local Z: 140 - (-410) = 550.
    (0x333BE4, 0x00334EF0, 0x003350B8),  # Persistent shell skips normal decals.
    (0x334F3C, 0x003350B8, 0),           # End the two normal-artwork siblings.
    (0x33B0D0, 0, 0x00334EF0),           # Append after map 5's native joints.
    (0x334F20, 0x43480000, 0),           # Decal Y: -200 + 200 = 0.
    (0x334F24, 0x43340000, 0),           # Decal Z: -180 + 180 = 0.
    (0x334F60, 0x43480000, 0),           # Floor/platform fill Y.
    (0x334F64, 0x43340000, 0),           # Floor/platform fill Z.
    (0x1F2DB0, 0x10050088, 0x70050088),  # Traverse every added material pass.
)

RELOCATION_MOVES = ((0x333C24, 0x333F24), (0x334F3C, 0x33B0D0))
NORMAL_ARTWORK_JOINTS = (0x334EF0, 0x334F30)
IMAGE_DESCRIPTOR = 0x334CC0
PALETTE_DESCRIPTOR = 0x334188


def _transparent_cmpr_tile(payload: bytes, width: int, height: int) -> bytes:
    """Compact only a uniform transparent CMPR image, without resampling it."""
    size = ((width + 7) // 8) * ((height + 7) // 8) * 32
    if width <= 0 or height <= 0 or len(payload) != size:
        raise ValueError("Transparent CMPR image has invalid dimensions/storage")
    block = payload[:8]
    color0, color1, selectors = struct.unpack(">HHI", block)
    if color0 > color1 or selectors != 0xFFFFFFFF or payload != block * (size // 8):
        raise ValueError("Namek oversized image is not uniformly transparent")
    # Preserve its endpoints too: even the RGB beneath zero alpha stays exact.
    return block * 4


def prepare(source: bytes) -> tuple[bytes, dict]:
    """Return the bounded derived archive and its complete byte-change receipt."""
    if hashlib.sha256(source).hexdigest() != SOURCE_SHA256:
        raise ValueError("Namek source differs from the reviewed creator release")
    size, data_size, count = struct.unpack_from(">3I", source)
    output = bytearray(source[:0x20 + data_size])
    table = 0x20 + data_size
    relocations = list(struct.unpack_from(f">{count}I", source, table))
    changes = []

    def patch(site: int, before: int, after: int) -> None:
        at = 0x20 + site
        if struct.unpack_from(">I", source, at)[0] != before:
            raise ValueError(f"Namek patch precondition changed at {site:#x}")
        struct.pack_into(">I", output, at, after)
        changes.append({"file_offset": at, "before": f"{before:08x}",
                        "after": f"{after:08x}"})

    for site, before, after in (*PATCHES, (0x3338B4, 0x3338BC, data_size)):
        patch(site, before, after)
    for old_site, new_site in RELOCATION_MOVES:
        if relocations.count(old_site) != 1 or new_site in relocations:
            raise ValueError("Namek hierarchy relocation contract changed")
        relocations[relocations.index(old_site)] = new_site

    # HSD binds material animations by parallel child/sibling traversal. The
    # screen root plus eleven screen children need empty entries before the
    # unchanged source subtree for scenery joint 12. Preserve its two texture
    # animations and all original subtree bytes rather than dropping channels.
    material_prefix = bytearray(12 * 12)
    appended_relocations = []
    for index in range(12):
        node = data_size + index * 12
        if index == 0:
            site, target = node, node + 12  # New root's first child.
        else:
            site = node + 4               # Screen child's next sibling.
            target = node + 12 if index < 11 else 0x3338BC
        struct.pack_into(">I", material_prefix, site - data_size, target)
        appended_relocations.append(site)
    output.extend(material_prefix)
    relocations.extend(appended_relocations)

    def append_payload(payload: bytes) -> int:
        output.extend(bytes(-(len(output) - 0x20) % 32))
        offset = len(output) - 0x20
        output.extend(payload)
        output.extend(bytes(-len(payload) % 32))
        return offset

    image = struct.unpack_from(">IHHIIff", source, 0x20 + IMAGE_DESCRIPTOR)
    if image != (0xA5D40, 1500, 957, 14, 0, 0.0, 0.0):
        raise ValueError("Namek oversized image descriptor changed")
    image_bytes = ((image[1] + 7) // 8) * ((image[2] + 7) // 8) * 32
    image_source = source[0x20 + image[0]:0x20 + image[0] + image_bytes]
    tile = _transparent_cmpr_tile(image_source, image[1], image[2])
    image_target = append_payload(tile)
    patch(IMAGE_DESCRIPTOR, image[0], image_target)
    patch(IMAGE_DESCRIPTOR + 4, (1500 << 16) | 957, (8 << 16) | 8)

    palette = struct.unpack_from(">IIIH", source, 0x20 + PALETTE_DESCRIPTOR)
    if palette != (0x3341A8, 1, 0, 20):
        raise ValueError("Namek unaligned palette descriptor changed")
    palette_source = source[0x20 + palette[0]:0x20 + palette[0] + palette[3] * 2]
    palette_target = append_payload(palette_source)
    patch(PALETTE_DESCRIPTOR, palette[0], palette_target)
    # Repoint the original relocated fields; neither pointer is a new site.
    if any(relocations.count(site) != 1 for site in (IMAGE_DESCRIPTOR, PALETTE_DESCRIPTOR)):
        raise ValueError("Namek texture relocation contract changed")

    new_data_size = len(output) - 0x20
    output.extend(struct.pack(f">{len(relocations)}I", *relocations))
    output.extend(source[table + count * 4:])  # Roots, externs and strings exact.
    struct.pack_into(">3I", output, 0,
                     size + new_data_size - data_size + len(appended_relocations) * 4,
                     new_data_size, len(relocations))
    result = bytes(output)
    return result, {
        "schema": "melee.namek_native_lifecycle_repair/v3",
        "source_sha256": SOURCE_SHA256,
        "runtime_sha256": hashlib.sha256(result).hexdigest(),
        "bytes": len(result), "patches": changes,
        "header_changes": [
            {"file_offset": at, "before": struct.unpack_from(">I", source, at)[0],
             "after": struct.unpack_from(">I", result, at)[0]}
            for at in (0, 4, 8)
        ],
        "scope": "Screen/material hierarchy, normal-terrain ownership and lossless GX texture storage repair; geometry, sampled colors, UVs, collision and animation channels unchanged.",
        "native_screen_joint_ordinals": list(range(12)),
        "scenery_joint_ordinals": list(range(12, 21)),
        "normal_artwork_joints": list(NORMAL_ARTWORK_JOINTS),
        "normal_artwork_owner_map": 5,
        "persistent_shell_joint": 0x333BD8,
        "relocation_moves": [{"before": a, "after": b}
                             for a, b in RELOCATION_MOVES],
        "appended_material_tree": {
            "offset": data_size, "bytes": len(material_prefix), "nodes": 12,
            "sha256": hashlib.sha256(material_prefix).hexdigest(),
            "relocation_sites": appended_relocations,
            "original_subtree": 0x3338BC,
        },
        "texture_repairs": {
            "uniform_transparent_image": {
                "descriptor": IMAGE_DESCRIPTOR, "source_offset": image[0],
                "source_dimensions": list(image[1:3]), "source_bytes": image_bytes,
                "source_sha256": hashlib.sha256(image_source).hexdigest(),
                "offset": image_target, "dimensions": [8, 8], "bytes": len(tile),
                "sha256": hashlib.sha256(tile).hexdigest(),
                "reason": "GX dimensions are 10-bit; every source CMPR block has the same endpoints and transparent selectors, so an 8x8 tile preserves all samples exactly.",
            },
            "aligned_palette": {
                "descriptor": PALETTE_DESCRIPTOR, "source_offset": palette[0],
                "offset": palette_target, "entries": palette[3],
                "bytes": len(palette_source), "padded_bytes": 64,
                "sha256": hashlib.sha256(palette_source).hexdigest(),
                "reason": "GX drops the low five address bits; copy the 20 RGB565 colors exactly and pad the 32-byte-aligned load.",
            },
        },
        "unchanged_tail_sha256": hashlib.sha256(source[table + count * 4:]).hexdigest(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    result, receipt = prepare(args.source.read_bytes())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(result)
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
