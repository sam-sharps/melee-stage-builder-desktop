#!/usr/bin/env -S uv run python
"""Check a game-only framebuffer capture of Common Pieces → Platforms (no OS chrome)."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from PIL import Image


def check_platforms(image: Image.Image) -> None:
    frame = image.convert('RGB').resize((640, 480), Image.Resampling.BOX)
    # Exclude selection borders and captions. The author's twelve common
    # platforms include both the plain solid block and thin textured rails.
    for slot in range(12):
        x = 80 + slot % 6 * 82
        y = 133 + slot // 6 * 77
        tile = frame.crop((x, y, x + 70, y + 46))
        colors = Counter(tile.getpixel((col, row))
                         for row in range(tile.height) for col in range(tile.width))
        background, _ = colors.most_common(1)[0]
        ink = sum(count for rgb, count in colors.items()
                  if max(abs(a - b) for a, b in zip(rgb, background)) > 15)
        if ink < 100:
            raise ValueError(f'Platform tile {slot + 1} is missing its model preview')
        if slot == 4:
            # Check the white body, blue shading, and red smile at readable
            # size. The old cyan collision sketch fails even if zoomed in.
            white = sum(n for (r, g, b), n in colors.items() if min(r, g, b) > 190)
            blue = sum(n for (r, g, b), n in colors.items() if b > 80 and b > r + 25 and b > g + 10)
            red = sum(n for (r, g, b), n in colors.items() if r > g + 40 and r > b + 30)
            if white < 100 or blue < 80 or red < 8:
                raise ValueError('Randall’s face is missing, clipped, or too small in the fifth tile')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('frame', type=Path)
    args = parser.parse_args()
    with Image.open(args.frame) as picture:
        check_platforms(picture)
    print('All twelve platform previews and Randall’s face are visible.')
