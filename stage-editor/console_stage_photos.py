"""Embed a desktop stage's selected photo in the console export's existing icon slots."""
from __future__ import annotations

import json
import os
from pathlib import Path
import struct

from native.stage_builder import console_data
from tools import build_stage_iso, prepare_player_pack


def recipe_for_export(*, curated: bool) -> Path:
    if curated:
        disc, desktop = "MELEE_STAGE_BUILDER_CURATED_CONSOLE_RECIPE", "MELEE_STAGE_BUILDER_CURATED_RECIPE"
    else:
        disc, desktop = "MELEE_STAGE_BUILDER_CONSOLE_RECIPE", "MELEE_STAGE_BUILDER_RECIPE"
    return Path(os.environ.get(disc) or os.environ[desktop])


def bake_for_export(pack: Path, profile: Path) -> None:
    """Called only on an unpublished export. Multiplayer pack bytes stay deterministic."""
    from native_stage_photos import rendered_photo_for_pack

    entries = json.loads((pack / "catalog.json").read_bytes())["templates"]
    if not entries:
        return
    receipt_path = pack / "pack.json"
    receipt = json.loads(receipt_path.read_bytes())
    curated = receipt["format"] == prepare_player_pack.CURATED_PROFILE
    recipe = recipe_for_export(curated=curated)
    expected = receipt["recipe_sha256"] if curated else receipt["inputs"]["recipe_sha256"]
    if prepare_player_pack.file_digest(recipe) != expected:
        raise ValueError("The console recipe changed during export. Export the stages again.")
    _, _, symbols = prepare_player_pack.load_recipe(recipe, profile=receipt["format"])
    objects = json.loads(symbols)["symbols"]
    iso = pack / "game.iso"
    dol, sections, _ = console_data.read_dol(iso)

    def table(name, expected_size):
        entry = objects["grCustomStage" + name]
        address = int(entry["address"])
        if int(entry["size"]) == expected_size:
            for start, length, offset in sections:
                if start <= address and address + expected_size <= start + length:
                    return offset + address - start
        raise ValueError(f"The console recipe has an incompatible {name} table.")

    count = build_stage_iso.CUSTOM_PACKAGE_ENTRY_COUNT
    tiles = build_stage_iso.CUSTOM_STAGE_SSS_DISPLAY_ENTRY_COUNT
    size = build_stage_iso.CUSTOM_STAGE_SSS_THUMB_PAYLOAD_SIZE
    indices = table("MetaStageIndexBySssSlot", count * 2)
    ids = table("SssStageIdByPackageEntry", count * 4)
    digests = table("SssPackageSha1ByPackageEntry", count * 20)
    present = table("SssThumbnailPresentBySlot", tiles)
    pixels = table("SssThumbnailCmprBySlot", tiles * size)
    writes = []
    for asset in range(count):
        index = struct.unpack_from(">H", dol, indices + asset * 2)[0]
        if index == build_stage_iso.CUSTOM_STAGE_NO_META_STAGE_INDEX:
            continue
        entry = entries[index]
        stage_id = struct.unpack_from(">I", dol, ids + asset * 4)[0]
        digest = dol[digests + 20 * asset:digests + 20 * (asset + 1)].hex()
        if stage_id != int(entry["stage_id"], 0) or digest != entry["package_sha1"]:
            raise ValueError("Console slot and stage photo identities differ. Export the stages again.")
        page, slot = divmod(asset, build_stage_iso.CUSTOM_PACKAGE_SLOT_COUNT)
        tile = page * build_stage_iso.TOTAL_SSS_SLOTS + slot
        photo = rendered_photo_for_pack(profile, pack, index)
        if dol[present + tile] and not photo.name.endswith(".user.bmp"):
            continue  # This stage has explicit artwork in the source pack.
        writes.append((present + tile, b"\x01"))
        writes.append((pixels + tile * size, build_stage_iso.encode_thumbnail_cmpr(photo)))
    if not writes:
        return

    with iso.open("r+b") as stream:
        stream.seek(0x420)
        base, = struct.unpack(">I", stream.read(4))
        for offset, data in writes:
            stream.seek(base + offset)
            stream.write(data)
    # The native data receipt binds to this exact image, even for a console
    # export. Keep it consistent before the caller publishes the directory.
    offsets = pack.parent / "photo-symbols.json"
    offsets.write_bytes(symbols)
    data = pack / "stage-builder.nmsb"
    report = console_data.extract(iso, offsets, data)
    report.pop("offsets")
    report.pop("iso")
    meta = data.with_suffix(".nmsb.json")
    meta.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    for file in (iso, data, meta):
        receipt["files"][file.name] = prepare_player_pack.file_digest(file)
    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
