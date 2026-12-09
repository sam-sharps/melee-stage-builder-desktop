#!/usr/bin/env -S uv run python
"""Render the default icons for one or more installed desktop stage packs."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "stage-editor"), str(ROOT)]


def capture_pack(game: Path, pack: Path, output: Path, cache: Path, force: bool, profile: Path | None) -> None:
    from native_playtest import capture_stage_photo, validate_rendered_photo
    from native_stage_photos import photo_stem

    if profile is None:
        if pack.parent.name == "packs":
            profile = pack.parent.parent
        elif pack.name == "player-pack":
            profile = pack.parent
    templates = json.loads((pack / "catalog.json").read_bytes())["templates"]
    for index, entry in enumerate(templates):
        sha = entry["package_sha1"]
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"Invalid stage digest at catalog index {index}")
        source = pack / "library" / (sha + ".grcs")
        if hashlib.sha1(source.read_bytes()).hexdigest() != sha:
            raise ValueError(f"The stage at catalog index {index} has changed.")
        dest = output / (photo_stem(entry) + ".auto.bmp")
        name = json.loads(source.with_suffix(".json").read_bytes())["name"]
        if not force and dest.is_file():
            validate_rendered_photo(dest)
            continue
        print(f"Rendering {index + 1}/{len(templates)}  {name}", flush=True)
        capture_stage_photo(game, pack, index, dest, cache, profile)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", required=True, type=Path, help="Native player executable")
    parser.add_argument("--pack", action="append", type=Path, required=True, help="Installed pack directory")
    parser.add_argument("--output", type=Path, required=True, help="Default stage bitmap directory")
    parser.add_argument("--cache", type=Path, required=True, help="Reusable graphics cache for the capture jobs")
    parser.add_argument("--profile", type=Path, help="Player profile to use when rendering a pack outside its installed location")
    parser.add_argument("--force", action="store_true", help="Replace previously rendered default icons")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    args.cache.mkdir(parents=True, exist_ok=True)
    for pack in args.pack:
        capture_pack(args.game.resolve(strict=True), pack.resolve(strict=True), args.output.resolve(),
                     args.cache.resolve(), args.force, args.profile)


if __name__ == "__main__":
    main()
