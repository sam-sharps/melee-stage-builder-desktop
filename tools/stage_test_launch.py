"""Prepare a source-owned solo test launch without rebuilding stage content."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import struct

from tools import build_artifact_cache, build_stage_iso
from tools.build_publication import StagedOutputs, publication_path

SCHEMA = "melee.test-stage-launch/v1"
CONFIG_SYMBOL = "grCustomTestLaunchConfig"
CONFIG_SIZE = 20
MAGIC = b"GRTL"
CHARACTERS = (
    "Captain Falcon", "Donkey Kong", "Fox", "Mr. Game & Watch", "Kirby", "Bowser",
    "Link", "Luigi", "Mario", "Marth", "Mewtwo", "Ness", "Peach", "Pikachu",
    "Ice Climbers", "Jigglypuff", "Samus", "Yoshi", "Zelda", "Sheik", "Falco",
    "Young Link", "Dr. Mario", "Roy", "Pichu", "Ganondorf",
)
CAMERAS = {"normal": 0, "whole-stage": 1}


def capabilities() -> dict:
    return {"characters": sorted(({"id": i, "name": name} for i, name in enumerate(CHARACTERS)),
                                  key=lambda entry: entry["name"]),
            "cameras": [{"id": "whole-stage", "name": "Whole stage"}, {"id": "normal", "name": "Normal"}],
            "defaults": {"character": 2, "camera": "whole-stage"},
            "restart_shortcut": "L + R + Start"}


def parse_options(raw: dict | None) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict) or set(raw) - {"character", "camera"}:
        raise ValueError("Test options must contain only character and camera")
    character = raw.get("character", 2)
    camera = raw.get("camera", "whole-stage")
    if type(character) is not int or not 0 <= character < len(CHARACTERS):
        raise ValueError("Choose a playable character for Test Stage")
    if not isinstance(camera, str) or camera not in CAMERAS:
        raise ValueError("Camera must be 'normal' or 'whole-stage'")
    return {"character": character, "camera": camera}


def configuration(stage: dict, options: dict) -> bytes:
    options = parse_options(options)
    try:
        identity = stage["stage"]["id_hash"]
        logical_id = int(identity, 0) if isinstance(identity, str) else int(identity)
        index = stage["index"]
    except (KeyError, ValueError, TypeError) as error:
        raise ValueError("The built stage has no stable Test Stage identity") from error
    if not 0 < logical_id <= 0xFFFFFFFF or type(index) is not int or not 0 <= index < 0xFFFF:
        raise ValueError("Invalid built stage identity or meta-stage index")
    return struct.pack(">4sBBBBIH6x", MAGIC, 1, 1, options["character"], CAMERAS[options["camera"]], logical_id, index)


def config_offset(iso: Path, offsets: dict) -> int:
    try:
        symbol = offsets["symbols"][CONFIG_SYMBOL]
        address, size = int(symbol["address"]), int(symbol["size"])
    except (KeyError, ValueError, TypeError) as error:
        raise RuntimeError("Rebuild Melee source to enable Test Stage") from error
    if size != CONFIG_SIZE:
        raise RuntimeError("Unsupported Test Stage configuration size; rebuild Melee source")
    with iso.open("rb") as source:
        source.seek(0x420)
        dol_start = struct.unpack(">I", source.read(4))[0]
        source.seek(dol_start)
        sections = build_stage_iso.parse_dol_header(source.read(0x100))
        start = build_stage_iso.ram_to_file(sections, address)
        end = build_stage_iso.ram_to_file(sections, address + CONFIG_SIZE - 1)
        if start is None or end != start + CONFIG_SIZE - 1:
            raise RuntimeError("Test Stage configuration is outside initialized executable data")
        source.seek(dol_start + start)
        block = source.read(CONFIG_SIZE)
    if block[:5] != MAGIC + b"\x01" or block[5] != 0:
        raise RuntimeError("Test Stage must be prepared from a normal, supported stage build")
    return dol_start + start


def prepare(*, base_iso: Path, offsets_path: Path, manifest: dict,
            stage: dict, options: dict, output_dir: Path) -> tuple[Path, Path, dict]:
    """One bounded variant, published after its prior process exits.

    The caller must stop the prior editor-owned test before this operation.
    Changing a character/camera copies and configures the already built content;
    no GRCS, graphics, thumbnails, or C compilation occurs here.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    options = parse_options(options)
    iso = publication_path(output_dir / "test-stage.iso")
    offsets_out = publication_path(iso.with_suffix(".iso.offsets.json"))
    manifest_out = publication_path(iso.with_suffix(".iso.manifest.json"))
    package_out = publication_path(iso.with_suffix(".iso.package-summary.json"))
    config = configuration(stage, options)
    base_file = build_stage_iso.file_manifest(base_iso)
    offsets_file = build_stage_iso.file_manifest(offsets_path)
    key = build_artifact_cache.digest({"schema": SCHEMA, "base": base_file["sha1"], "offsets": offsets_file["sha1"],
                                       "configuration": config.hex()})
    try:
        existing = json.loads(manifest_out.read_text())
    except (OSError, ValueError):
        existing = None
    cached_file = None
    if (isinstance(existing, dict) and isinstance(existing.get("test_stage"), dict)
            and existing["test_stage"].get("key") == key and iso.is_file()):
        current_file = build_stage_iso.file_manifest(iso)
        if existing.get("output_iso_file") == current_file:
            cached_file = current_file
    offsets_data = offsets_path.read_bytes()
    patch_offset = config_offset(base_iso, json.loads(offsets_data))

    def verify_sources():
        if (build_stage_iso.file_manifest(base_iso) != base_file
                or build_stage_iso.file_manifest(offsets_path) != offsets_file):
            raise RuntimeError("Stage build changed while preparing Test Stage. Retry the build.")

    with StagedOutputs(output_dir) as outputs:
        image = outputs.root / iso.name
        if cached_file is None:
            shutil.copyfile(base_iso, image)
            with image.open("r+b") as destination:
                destination.seek(patch_offset)
                destination.write(config)
        offsets = outputs.write(offsets_out, offsets_data)
        files = {
            "output_iso": str(iso),
            "output_iso_file": cached_file or {**build_stage_iso.file_manifest(image), "path": str(iso.resolve())},
            "output_offsets": str(offsets_out),
            "output_offsets_file": {**build_stage_iso.file_manifest(offsets), "path": str(offsets_out.resolve())},
            "test_stage": {"schema": SCHEMA, "key": key, "options": options,
                           "character_name": CHARACTERS[options["character"]],
                           "stage_slug": stage.get("stage_slug"), "meta_index": stage["index"],
                           "logical_id": stage["stage"]["id_hash"], "config_offset": patch_offset,
                           "base_iso_file": base_file, "configuration": config.hex()},
        }
        # The cached ISO depends on its bytes and launch config. The receipts
        # also describe the current build and may change independently.
        result = {**manifest, **files}
        remove = []
        if isinstance(manifest.get("visual_archive_build"), dict):
            package = build_stage_iso.finalize_build_summary({**manifest["visual_archive_build"], **files})
            result["visual_archive_build"] = package
            outputs.write(package_out, (json.dumps(package, indent=2) + "\n").encode())
        elif package_out.exists():
            remove.append(package_out)
        outputs.write(manifest_out, (json.dumps(result, indent=2) + "\n").encode())
        outputs.commit(remove=remove, verify=verify_sources, final_replace=(image, iso) if cached_file is None else None)
    return iso, offsets_out, result
