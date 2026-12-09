"""Lossless, scene-resident CSS portraits with bounded per-card decoding.

Source DATs remain the qualified artwork. The disc carries one compact bank;
same-frame hover rendering never needs a file read or a palette quantization.
"""
from __future__ import annotations

from dataclasses import dataclass
import struct

FILENAME = "MnPortraits.dat"
ROOT_SYMBOL = "css_portrait_bank"
MAGIC = 0x43535042  # CSPB
VERSION = 1
WIDTH, HEIGHT = 136, 188
CARD_BUFFER_BYTES = WIDTH * HEIGHT * 4
MAX_BANK_BYTES = 3 * 1024 * 1024


@dataclass(frozen=True)
class Portrait:
    symbol: str
    format: int
    pixels: bytes
    palette: bytes = b""


def read_portraits(raw: bytes, *, indexed: bool) -> list[Portrait]:
    """Read the two existing qualified source layouts, checking every span."""
    if len(raw) < 32:
        raise ValueError("Truncated portrait archive")
    size, data_size, reloc_count, root_count, extern_count = struct.unpack_from(">5I", raw)
    roots_at = 32 + data_size + reloc_count * 4
    strings_at = roots_at + root_count * 8
    if size != len(raw) or extern_count or strings_at > size:
        raise ValueError("Invalid portrait archive header")
    data = raw[32:32 + data_size]

    def span(offset, count):
        if offset < 0 or count < 0 or offset + count > len(data):
            raise ValueError("Portrait pointer outside archive")
        return data[offset:offset + count]

    portraits = []
    seen = set()
    for i in range(root_count):
        offset, string_offset = struct.unpack_from(">II", raw, roots_at + i * 8)
        end = raw.find(b"\0", strings_at + string_offset)
        if end < 0:
            raise ValueError("Unterminated portrait symbol")
        symbol = raw[strings_at + string_offset:end].decode("ascii")
        if not symbol.isidentifier() or symbol in seen:
            raise ValueError("Invalid or duplicate portrait symbol")
        seen.add(symbol)
        palette = b""
        if indexed:
            offset, tlut = struct.unpack(">II", span(offset, 8))
            palette_offset, fmt, _, entries = struct.unpack(">IIIH2x", span(tlut, 16))
            if (fmt, entries) != (2, 256):
                raise ValueError("Expected 256-entry RGB5A3 portrait palette")
            palette = span(palette_offset, 512)
        pixels, width, height, fmt, mipmap, min_lod, max_lod = struct.unpack(
            ">IHHIIff", span(offset, 24))
        if (width, height, fmt, mipmap, min_lod, max_lod) != (
                WIDTH, HEIGHT, 9 if indexed else 6, 0, 0, 0):
            raise ValueError("Unsupported source portrait image")
        pixels = span(pixels, WIDTH * HEIGHT * (1 if indexed else 4))
        if indexed:
            # Index permutations do not change a pixel's RGB5A3 value. Ordering
            # by first use makes recolor index maps shareable without repainting.
            mapping = {}
            ordered = []
            canonical = bytearray()
            for index in pixels:
                word = palette[index * 2:index * 2 + 2]
                if word not in mapping:
                    mapping[word] = len(mapping)
                    ordered.append(word)
                canonical.append(mapping[word])
            pixels = bytes(canonical)
            palette = b"".join(ordered).ljust(512, b"\0")
        portraits.append(Portrait(symbol, fmt, pixels, palette))
    return portraits


def compress_pixels(data: bytes) -> bytes:
    """Literal/backreference stream; commands decode at most 130 bytes.

    0..127: copy command+1 following literal bytes.
    128..255: copy (command&127)+3 bytes from the following big-endian u16
    backward distance. Matches may overlap; the output size is independently
    bounded by the descriptor and the fixed card buffer.
    """
    out = bytearray()
    positions = {}
    cursor = literal = 0

    def literals(end):
        nonlocal literal
        while literal < end:
            count = min(128, end - literal)
            out.append(count - 1)
            out.extend(data[literal:literal + count])
            literal += count

    while cursor + 4 <= len(data):
        key = data[cursor:cursor + 4]
        previous = positions.get(key)
        positions[key] = cursor
        if previous is None or cursor - previous > 65535:
            cursor += 1
            continue
        count = 4
        limit = min(130, len(data) - cursor)
        while count < limit and data[previous + count] == data[cursor + count]:
            count += 1
        literals(cursor)
        out.append(128 | (count - 3))
        out.extend(struct.pack(">H", cursor - previous))
        end = cursor + count
        for position in range(cursor + 1, min(end, len(data) - 3)):
            positions[data[position:position + 4]] = position
        cursor = literal = end
    literals(len(data))
    return bytes(out)


def decompress_pixels(data: bytes, expected: int) -> bytes:
    """Independent host readback of the bounded native stream."""
    out = bytearray()
    cursor = 0
    while cursor < len(data):
        command = data[cursor]
        cursor += 1
        count = (command & 127) + (3 if command & 128 else 1)
        if len(out) + count > expected:
            raise ValueError("Portrait output overflow")
        if command & 128:
            if cursor + 2 > len(data):
                raise ValueError("Truncated portrait match")
            distance = int.from_bytes(data[cursor:cursor + 2], "big")
            cursor += 2
            if not 0 < distance <= len(out):
                raise ValueError("Invalid portrait match distance")
            for _ in range(count):
                out.append(out[-distance])
        else:
            if cursor + count > len(data):
                raise ValueError("Truncated portrait literal")
            out.extend(data[cursor:cursor + count])
            cursor += count
    if len(out) != expected:
        raise ValueError("Truncated portrait output")
    return bytes(out)


def build_bank(portraits: list[Portrait]) -> tuple[bytes, dict]:
    if not portraits:
        raise ValueError("Portrait bank must not be empty")
    data, names = bytearray(), bytearray()
    relocations, roots = [], []
    seen, pixels_cache, palettes_cache = set(), {}, {}

    def append(payload):
        data.extend(bytes(-len(data) % 32))
        offset = len(data)
        data.extend(payload)
        return offset

    def root(symbol, offset):
        if not symbol.isascii() or not symbol.isidentifier() or symbol in seen:
            raise ValueError(f"Invalid or duplicate portrait symbol: {symbol}")
        seen.add(symbol)
        roots.append((offset, len(names)))
        names.extend(symbol.encode("ascii") + b"\0")

    header = append(bytes(16))
    root(ROOT_SYMBOL, header)
    for portrait in sorted(portraits, key=lambda item: item.symbol):
        expected = WIDTH * HEIGHT * (4 if portrait.format == 6 else 1)
        if (portrait.format not in (6, 9) or len(portrait.pixels) != expected
                or len(portrait.palette) != (512 if portrait.format == 9 else 0)):
            raise ValueError(f"Invalid portrait payload: {portrait.symbol}")
        descriptor = append(bytes(24))
        if portrait.pixels not in pixels_cache:
            encoded = compress_pixels(portrait.pixels)
            assert decompress_pixels(encoded, expected) == portrait.pixels
            pixels_cache[portrait.pixels] = (append(encoded), len(encoded))
        pixels, encoded_size = pixels_cache[portrait.pixels]
        palette = 0
        if portrait.palette:
            if portrait.palette not in palettes_cache:
                palettes_cache[portrait.palette] = append(portrait.palette)
            palette = palettes_cache[portrait.palette]
            relocations.append(descriptor + 20)
        struct.pack_into(">IIIHHII", data, descriptor, pixels, encoded_size,
                         expected, WIDTH, HEIGHT, portrait.format, palette)
        relocations.append(descriptor)
        root(portrait.symbol, descriptor)
    data.extend(bytes(-len(data) % 32))
    table = b"".join(struct.pack(">I", offset) for offset in relocations)
    table += b"".join(struct.pack(">II", *entry) for entry in roots) + names
    size = 32 + len(data) + len(table)
    if size > MAX_BANK_BYTES:
        raise ValueError(f"Resident portrait bank exceeds {MAX_BANK_BYTES}-byte budget: {size}")
    struct.pack_into(">4I", data, header, MAGIC, VERSION, size, len(portraits))
    raw = struct.pack(">8I", size, len(data), len(relocations), len(roots), 0, 0, 0, 0) + data + table
    return raw, {'portraits': len(portraits), 'unique_pixel_maps': len(pixels_cache),
        'unique_palettes': len(palettes_cache), 'bank_bytes': size,
        'card_buffer_bytes': CARD_BUFFER_BYTES, 'four_card_buffer_bytes': 4 * CARD_BUFFER_BYTES,
        'resident_payload_bytes': (size + 31) // 32 * 32 + 4 * CARD_BUFFER_BYTES,
        'uncompressed_pixel_bytes': sum(len(p.pixels) for p in portraits),
        'format': 'lossless canonical CI8/RGB5A3 and original RGBA8; bounded literals/backreferences'}
