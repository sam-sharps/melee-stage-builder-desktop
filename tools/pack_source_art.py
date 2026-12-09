"""Recreate catalog thumbnails from their verified original photographs or artwork."""
from pathlib import Path

from PIL import Image


def prepare_webp(src: Path, dst: Path, quality: int) -> None:
    """Encode the original pixels with the catalog's WebP quality setting."""
    with Image.open(src) as image:
        image.save(dst, format="WEBP", quality=quality)
