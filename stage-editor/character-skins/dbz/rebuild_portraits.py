#!/usr/bin/env -S uv run python
"""Pack the credited DBZ portrait PNGs into bounded, per-pack GX CI8 archives."""
from pathlib import Path
import hashlib
import json
import struct
import sys

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from tools.build_character_portraits import build_indexed_archive



def encode(image):
    """Quantize once, then encode the palette and indices in native GX order."""
    image = image.convert('RGBA')
    assert image.size == (136, 188)
    indexed = image.quantize(colors=256, method=Image.Quantize.FASTOCTREE,
                             dither=Image.Dither.NONE)
    palette = indexed.getpalette('RGBA')
    palette += [0] * (1024 - len(palette))
    words = []
    for r, g, b, a in zip(*(iter(palette),) * 4):
        if a == 255:
            words.append(0x8000 | (round(r * 31 / 255) << 10) |
                         (round(g * 31 / 255) << 5) | round(b * 31 / 255))
        else:
            words.append((round(a * 7 / 255) << 12) |
                         (round(r / 17) << 8) | (round(g / 17) << 4) | round(b / 17))
    pixels = indexed.load()
    tiled = bytes(pixels[x + xx, y + yy]
                  for y in range(0, 188, 4) for x in range(0, 136, 8)
                  for yy in range(4) for xx in range(8))
    return tiled, struct.pack('>256H', *words)


def decode(indices, palette):
    """Preview the actual emitted palette, including alpha precision."""
    colors = []
    for (v,) in struct.iter_unpack('>H', palette):
        if v & 0x8000:
            colors.append(tuple(((v >> shift & 31) << 3) | ((v >> shift & 31) >> 2)
                                for shift in (10, 5, 0)) + (255,))
        else:
            a = v >> 12 & 7
            colors.append(tuple((v >> shift & 15) * 17 for shift in (8, 4, 0)) +
                          ((a << 5) | (a << 2) | (a >> 1),))
    result = Image.new('RGBA', (136, 188))
    pixels = result.load()
    i = 0
    for y in range(0, 188, 4):
        for x in range(0, 136, 8):
            for yy in range(4):
                for xx in range(8):
                    pixels[x + xx, y + yy] = colors[indices[i]]
                    i += 1
    return result


def main():
    manifest_path = HERE / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    records = []
    (HERE / 'portraits/previews').mkdir(exist_ok=True)
    for archive in manifest['portrait_archives']:
        entries = [x for x in manifest['assets'] if x['portrait']['filename'] == archive['filename']]
        images = []
        for asset in entries:
            source = HERE / 'portraits/generated' / (asset['id'] + '.png')
            with Image.open(source) as im:
                indices, palette = encode(im)
            symbol = asset['portrait']['symbol']
            images.append((symbol, 136, 188, indices, palette))
            preview = HERE / 'portraits/previews' / (asset['id'] + '.png')
            decode(indices, palette).save(preview)
            sha = lambda raw: hashlib.sha256(raw).hexdigest()
            records.append({'asset_id': asset['id'], 'symbol': symbol,
                            'source_path': str(source.relative_to(ROOT)),
                            'source_sha256': sha(source.read_bytes()),
                            'preview_path': str(preview.relative_to(ROOT)),
                            'index_sha256': sha(indices), 'palette_sha256': sha(palette)})
        raw = build_indexed_archive(images)
        (HERE / archive['filename']).write_bytes(raw)
        archive['sha256'] = hashlib.sha256(raw).hexdigest()
        for asset in entries:
            asset['portrait'].update(archive)
    manifest['portrait_format'] = 'ci8_rgb5a3_pair_v1'
    manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
    (HERE / 'portrait-source-manifest.json').write_text(json.dumps({
        'preparation': 'Renders of unchanged source models; quantized to 256-color CI8/RGB5A3 for bounded CSS memory. Previews decode emitted bytes.',
        'records': records,
    }, indent=2) + '\n')
    print(f'Packaged {len(records)} portraits into {len(manifest["portrait_archives"])} archives')


if __name__ == '__main__':
    main()
