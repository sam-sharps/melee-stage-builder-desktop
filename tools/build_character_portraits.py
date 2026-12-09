#!/usr/bin/env -S uv run python
"""Package existing CSP artwork as named HSD image descriptors for the CSS."""
from __future__ import annotations

import argparse
from pathlib import Path
import struct

from PIL import Image


def encode_rgba8(image: Image.Image) -> bytes:
    """GX RGBA8: 4x4 tiles, each storing the AR plane before the GB plane."""
    image = image.convert("RGBA")
    width, height = image.size
    if not 1 <= width <= 1024 or not 1 <= height <= 1024:
        raise ValueError("Portrait dimensions must be between 1 and 1024 pixels")
    pixels = image.load()
    output = bytearray()
    for top in range(0, height, 4):
        for left in range(0, width, 4):
            tile = [pixels[x, y] if x < width and y < height else (0, 0, 0, 0)
                    for y in range(top, top + 4) for x in range(left, left + 4)]
            output.extend(value for r, g, b, a in tile for value in (a, r))
            output.extend(value for r, g, b, a in tile for value in (g, b))
    return bytes(output)


def build_archive(portraits: list[tuple[str, Image.Image]]) -> bytes:
    """Create a relocatable DAT; every root directly names an HSD_ImageDesc."""
    if not portraits:
        raise ValueError("At least one portrait is required")
    data, names = bytearray(), bytearray()
    relocations, roots, seen = [], [], set()
    for name, image in portraits:
        if not name.isascii() or not name.isidentifier() or name in seen:
            raise ValueError(f"Invalid or duplicate portrait symbol: {name!r}")
        seen.add(name)
        descriptor = len(data)
        data.extend(bytes(32))
        pixels = len(data)
        data.extend(encode_rgba8(image))
        width, height = image.size
        struct.pack_into(">IHHIIff", data, descriptor, pixels, width, height,
                         6, 0, 0.0, 0.0)
        relocations.append(descriptor)
        roots.append((descriptor, len(names)))
        names.extend(name.encode("ascii") + b"\0")
    relocation_table = b"".join(struct.pack(">I", offset) for offset in relocations)
    root_table = b"".join(struct.pack(">II", *root) for root in roots)
    body = data + relocation_table + root_table + names
    header = struct.pack(">8I", len(body) + 32, len(data), len(relocations),
                         len(roots), 0, 0, 0, 0)
    return header + body


def build_indexed_archive(
    portraits: list[tuple[str, int, int, bytes, bytes]],
) -> bytes:
    """Preserve GX CI8/RGB5A3 bytes; roots name {ImageDesc*, TlutDesc*} pairs.

    Pixel bytes already use GX 8x4 tile order. Each palette contains 256
    big-endian RGB5A3 words. Nothing is quantized, decoded or repainted.
    """
    if not portraits:
        raise ValueError("At least one portrait is required")
    data, names = bytearray(), bytearray()
    relocations, roots, seen = [], [], set()

    def append(payload: bytes) -> int:
        data.extend(bytes(-len(data) % 32))
        offset = len(data)
        data.extend(payload)
        return offset

    for name, width, height, pixels, palette in portraits:
        if not name.isascii() or not name.isidentifier() or name in seen:
            raise ValueError(f"Invalid or duplicate portrait symbol: {name!r}")
        if not 1 <= width <= 1024 or not 1 <= height <= 1024:
            raise ValueError("Portrait dimensions must be between 1 and 1024 pixels")
        expected = ((width + 7) // 8) * ((height + 3) // 4) * 32
        if len(pixels) != expected or len(palette) != 512:
            raise ValueError("CI8 portraits require exact tiled pixels and 256 RGB5A3 entries")
        seen.add(name)
        pair = append(bytes(8))
        image = append(bytes(24))
        tlut = append(bytes(16))
        pixel_offset = append(pixels)
        palette_offset = append(palette)
        struct.pack_into(">II", data, pair, image, tlut)
        struct.pack_into(">IHHIIff", data, image, pixel_offset, width, height,
                         9, 0, 0.0, 0.0)
        struct.pack_into(">IIIH2x", data, tlut, palette_offset, 2, 0, 256)
        relocations.extend((pair, pair + 4, image, tlut))
        roots.append((pair, len(names)))
        names.extend(name.encode("ascii") + b"\0")
    relocation_table = b"".join(struct.pack(">I", offset) for offset in relocations)
    root_table = b"".join(struct.pack(">II", *root) for root in roots)
    body = data + relocation_table + root_table + names
    header = struct.pack(">8I", len(body) + 32, len(data), len(relocations),
                         len(roots), 0, 0, 0, 0)
    return header + body


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", action="append", required=True,
                        help="HSD root symbol=source PNG path; repeat per portrait")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    portraits = []
    for value in args.image:
        name, separator, filename = value.partition("=")
        if not separator:
            parser.error("--image requires SYMBOL=PATH")
        with Image.open(filename) as image:
            portraits.append((name, image.convert("RGBA")))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(build_archive(portraits))


if __name__ == "__main__":
    main()
