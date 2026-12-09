#!/usr/bin/env -S uv run python
"""Make the stock player's recipe from the matching unconfigured custom-stage DOL."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import zipfile

try:
    from . import prepare_player_pack as player
except ImportError:
    import prepare_player_pack as player


def generate(iso: Path, dol: Path, offsets: Path, output: Path, *, curated: bool = False) -> None:
    try:
        import bsdiff4
    except ImportError as exc:
        raise RuntimeError(
            "Use uv run --with bsdiff4 python tools/make_stock_recipe.py"
        ) from exc
    if output.is_symlink() or output.resolve() in {
        p.resolve() for p in (iso, dol, offsets)
    }:
        raise ValueError("Keep the recipe output separate from the source inputs")
    profile = player.CURATED_PROFILE if curated else player.PROFILE
    if output.exists():
        player.load_recipe(output, profile=profile)  # preserve unrelated files
    player.verify_retail(iso)
    build_receipt = offsets.parent / "source-build-receipt.json"
    if build_receipt.is_file():
        proof = json.loads(build_receipt.read_text())
        if proof.get("dol") != player.file_digest(dol) or proof.get(
            "offsets"
        ) != player.file_digest(offsets):
            raise ValueError(
                "The linked executable and symbol map do not match their source build receipt"
            )
    raw_offsets = json.loads(offsets.read_text())
    if (
        not raw_offsets.get("custom_stage_mod")
        or raw_offsets.get("runtime_layout") != "source-linked"
    ):
        raise ValueError(
            "Use the symbol export paired with the source-linked custom-stage DOL"
        )
    # The player's stock compiler only needs its linked data and the few
    # runtime symbols it patches. Discard the huge imported-stage remap.
    symbols = {
        name: {key: obj[key] for key in ("address", "size", "type")}
        for name, obj in raw_offsets["symbols"].items()
    }
    export = {
        key: raw_offsets[key]
        for key in ("schema", "version", "custom_stage_mod", "runtime_layout")
    }
    export["symbols"] = symbols
    if curated:
        # Imported stage callbacks relocate against this link's retail-address map.
        # Preserve symbol boundaries as well as addresses for interior references.
        fields = ("vanilla_address", "vanilla_size", "runtime_address", "runtime_size", "symbol")
        export["vanilla_address_map"] = {
            key: {field: item[field] for field in fields if field in item}
            for key, item in raw_offsets["vanilla_address_map"].items()
        }
    data = json.dumps(export, sort_keys=True, separators=(",", ":")).encode()
    original = player.retail_dol(iso)
    linked = dol.read_bytes()
    # Configured DOLs embed catalogs, thumbnails and palette data. Accept the
    # linker's empty, pre-configuration runtime only.
    buffer = symbols["grCustomMetaBundleBuffer"]
    import struct

    file_offsets = struct.unpack_from(">18I", linked)
    addresses = struct.unpack_from(">18I", linked, 0x48)
    sizes = struct.unpack_from(">18I", linked, 0x90)
    address, size = buffer["address"], buffer["size"]
    for off, addr, length in zip(file_offsets, addresses, sizes):
        if addr <= address and address + size <= addr + length:
            if any(linked[off + address - addr : off + address - addr + size]):
                raise ValueError(
                    "Configured catalogs cannot be included in a stock recipe"
                )
            break
    else:
        raise ValueError("The linked catalog reserve is missing")
    patch = bsdiff4.diff(original, linked)
    if player.apply_dol_delta(original, patch) != linked:
        raise ValueError("Retail executable delta round-trip failed")
    manifest = {
        "format": profile,
        "retail_sha256": player.RETAIL_SHA256,
        "runtime_sha256": hashlib.sha256(linked).hexdigest(),
        "patch_sha256": hashlib.sha256(patch).hexdigest(),
        "symbols_sha256": hashlib.sha256(data).hexdigest(),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        archive_path = Path(tmp) / "stock.sbrecipe"
        with zipfile.ZipFile(archive_path, "w") as z:
            for name, content in (
                ("recipe.json", json.dumps(manifest, sort_keys=True).encode()),
                ("symbols.json", data),
                ("runtime.bsdiff", patch),
            ):
                entry = zipfile.ZipInfo(name)
                entry.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(entry, content)
        archive_path.replace(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("iso", "dol", "offsets", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--curated", action="store_true", help="Include the linked imported-stage address map")
    args = parser.parse_args()
    generate(args.iso, args.dol, args.offsets, args.output, curated=args.curated)


if __name__ == "__main__":
    main()
