#!/usr/bin/env -S uv run python
"""Build a stage-editor JSON file into a custom-loader Melee ISO.

The builder owns the active end-to-end path:

1. cache the vanilla stage/menu DAT files used by the stage assembler
2. build a custom stage DAT from editor JSON
3. patch a decomp-built main.dol from agent-offsets.json
4. install the generated DAT as an appended ISO file
5. write an offsets sidecar beside the output ISO for Dolphin introspection
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import unicodedata
from functools import lru_cache, wraps
from pathlib import Path
from typing import BinaryIO, Iterable, Mapping

try:
    from . import build_decomp_iso, external_stage_catalog, music_catalog, generate_ingame_music_catalog, build_artifact_cache, build_publication, stage_skin_catalog, stage_folders, character_skin_catalog, stage_gx_storage, stage_animation_loops
except ImportError:  # pragma: no cover - script execution path
    import build_decomp_iso  # type: ignore
    import external_stage_catalog  # type: ignore
    import music_catalog  # type: ignore
    import generate_ingame_music_catalog  # type: ignore
    import build_artifact_cache  # type: ignore
    import build_publication  # type: ignore
    import stage_skin_catalog  # type: ignore
    import stage_folders  # type: ignore
    import character_skin_catalog  # type: ignore
    import stage_gx_storage  # type: ignore
    import stage_animation_loops  # type: ignore


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = ROOT / "stage-editor"
DECOMP_ROOT = ROOT / "melee-decomp"
CANONICAL_STAGE_DIR = STAGE_EDITOR / "stages/meta_stage_test_suite"
DEFAULT_STAGE_JSON = CANONICAL_STAGE_DIR / "13_battlefield_original.json"
DEFAULT_DAT_OUTPUT = ROOT / ".runtime/artifacts/battlefield_original.dat"
DEFAULT_ISO_OUTPUT = ROOT / ".runtime/artifacts/battlefield_original.iso"
DEFAULT_RAW_DIR = ROOT / ".runtime/stage-builder/raw"
DEFAULT_DOL = DECOMP_ROOT / "build/GALE01/main.dol"
DEFAULT_OFFSETS = DECOMP_ROOT / "build/GALE01/agent-offsets.json"
SSS_SOURCE = DECOMP_ROOT / "src/melee/mn/mnstagesel.c"

TOTAL_SSS_SLOTS = 30
CUSTOM_PACKAGE_SLOT_COUNT = TOTAL_SSS_SLOTS - 1
CUSTOM_PACKAGE_PAGE_COUNT = 3
CUSTOM_PACKAGE_ENTRY_COUNT = CUSTOM_PACKAGE_SLOT_COUNT * CUSTOM_PACKAGE_PAGE_COUNT
CUSTOM_STAGE_SSS_DISPLAY_ENTRY_COUNT = TOTAL_SSS_SLOTS * CUSTOM_PACKAGE_PAGE_COUNT
CUSTOM_STAGE_LOAD_ID_BASE = 31
CUSTOM_LOADER_OVERRIDE_COUNT = CUSTOM_STAGE_LOAD_ID_BASE + TOTAL_SSS_SLOTS - 1
CUSTOM_STAGE_PATH_LENGTH = 32
CUSTOM_STAGE_SSS_NAME_LENGTH = 24
CUSTOM_STAGE_SSS_ICON_LENGTH = 10
CUSTOM_STAGE_SSS_ICON_COLOR_LENGTH = 4
CUSTOM_STAGE_SSS_THUMB_WIDTH = 64
CUSTOM_STAGE_SSS_THUMB_HEIGHT = 56
CUSTOM_STAGE_SSS_THUMB_FORMAT = "gx_cmpr_tiled_8x8"
CUSTOM_STAGE_SSS_THUMB_PAYLOAD_SIZE = (
    CUSTOM_STAGE_SSS_THUMB_WIDTH
    * CUSTOM_STAGE_SSS_THUMB_HEIGHT
    // 2
)
CUSTOM_STAGE_NO_META_STAGE_INDEX = 0xFFFF
CUSTOM_HOST_INTERNAL_STAGE_ID = 71
CUSTOM_STAGE_MAX_MOTION_PLATFORMS = 4
CUSTOM_STAGE_MAX_MOTION_PATH_POINTS = 4
CUSTOM_STAGE_MAX_MUSIC_TRACKS = music_catalog.MAX_PLAYLIST_TRACKS
CUSTOM_STAGE_MAX_RANDOM_MUSIC_TRACKS = music_catalog.MAX_RANDOMIZED_TRACKS
CUSTOM_STAGE_FILENAME_TEMPLATE = "GrCs{:02d}.dat"
CUSTOM_STAGE_PACKAGE_FILENAME_TEMPLATE = "GrCp{:02d}.dat"
ISO_FILE_ALIGNMENT = 0x20
SINGLE_STAGE_BUILD_SCHEMA = "melee.stage_build/v1"
TOURNAMENT_STAGE_BUILD_SCHEMA = "melee.stage_tournament_build/v1"
PACKAGE_STAGE_BUILD_SCHEMA = "melee.stage_package_build/v1"
BUILD_PROVENANCE_SCHEMA = "melee.stage_build_provenance/v1"
DOL_APPLOADER_ADDRESS_CEILING = build_decomp_iso.DOL_APPLOADER_ADDRESS_CEILING
REQUIRED_RAW_FILES = (
    "GrNBa.dat",
    "GrNLa.dat",
    "GrSt.dat",
    "GrIz.dat",
    "GrOp.dat",
    "GrRc.dat",
    "GrPs.dat",
    "GrPs.usd",
    "GrGr.dat",
    "GrSh.dat",
    "MnSlMap.usd",
)

BATTLE_INTERNAL_STAGE_ID = 36
LAST_INTERNAL_STAGE_ID = 37
STORY_INTERNAL_STAGE_ID = 10
IZUMI_INTERNAL_STAGE_ID = 12
PSTADIUM_INTERNAL_STAGE_ID = 16
OLDPUPUPU_INTERNAL_STAGE_ID = 28
GREENS_INTERNAL_STAGE_ID = 13
SHRINE_INTERNAL_STAGE_ID = 7

TARGET_NAME_TO_INTERNAL_STAGE_ID = {
    "GrNBa.dat": BATTLE_INTERNAL_STAGE_ID,
    "GrNLa.dat": LAST_INTERNAL_STAGE_ID,
    "GrSt.dat": STORY_INTERNAL_STAGE_ID,
    "GrIz.dat": IZUMI_INTERNAL_STAGE_ID,
    "GrPs.dat": PSTADIUM_INTERNAL_STAGE_ID,
    "GrOp.dat": OLDPUPUPU_INTERNAL_STAGE_ID,
    "GrGr.dat": GREENS_INTERNAL_STAGE_ID,
    "GrSh.dat": SHRINE_INTERNAL_STAGE_ID,
}

RUNTIME_SUPPORTED_TARGET_NAME_TO_INTERNAL_STAGE_ID = {
    "GrNBa.dat": BATTLE_INTERNAL_STAGE_ID,
    "GrNLa.dat": LAST_INTERNAL_STAGE_ID,
    "GrSt.dat": STORY_INTERNAL_STAGE_ID,
    "GrIz.dat": IZUMI_INTERNAL_STAGE_ID,
    "GrOp.dat": OLDPUPUPU_INTERNAL_STAGE_ID,
}

NATURAL_LOAD_ID_BY_TARGET_NAME = {
    "GrIz.dat": 2,
    "GrPs.dat": 3,
    "GrSt.dat": 8,
    "GrSh.dat": 14,
    "GrGr.dat": 17,
    "GrOp.dat": 28,
    "GrNBa.dat": 31,
    "GrNLa.dat": 32,
}

REQUIRED_OFFSET_SYMBOLS = (
    "grCustomStageHarnessForceSssSlot",
    "grCustomStageSssCursorSnapRequest",
    "grCustomStageSssTemplateByPackageEntry",
    "grCustomStageSssDuplicateAssetByPackageEntry",
    "grCustomStageSkinParentByPackageEntry",
    "grCustomStageSkinThemeByPackageEntry",
    "grCustomStageSkinRandomKeyByPackageEntry",
    "grCustomStageSssSkinIndexByAsset",
    "grCustomStageSssStageIdByPackageEntry",
    "grCustomStageSssPackageVersionByPackageEntry",
    "grCustomStageSssPackageSha1ByPackageEntry",
    "grCustomStageHarnessRandomStageMask",
    "grCustomStageHarnessRandomStageMaskHigh",
    "grCustomStageAutoStartSingleSlot",
    "grCustomStageBaseOverrideBySlot",
    "grCustomStagePhysicalOverrideByLoadId",
    "grCustomStageDatPathByLoadId",
    "grCustomStageBaseOverrideBySssSlot",
    "grCustomStagePhysicalOverrideBySssSlot",
    "grCustomStageDatPathBySssSlot",
    "grCustomStageExternalKindBySssSlot",
    "grExternalStageAddressRemapCount",
    "grExternalStageAddressDeltaCount",
    "grExternalStageVanillaAddressByIndex",
    "grExternalStageAddressDeltaIndexByIndex",
    "grExternalStageAddressDeltaByIndex",
    "grCustomStagePreviewFlags",
    "grCustomStageApplyUcf",
    "grCustomStageUnlockAllCharacters",
    "grCustomStageUnlockAllTrophies",
    "grCustomStageBootToVsCss",
    "grCustomStageDisableRumble",
    "grCustomStageTournamentStockCount",
    "grCustomStageTournamentTimerMinutes",
    "grCustomStageMusicCountBySssSlot",
    "grCustomStageMusicIdBySssSlot",
    "grCustomStageMusicWeightBySssSlot",
    "grCustomStageRandomMusicCount",
    "grCustomStageRandomMusicIds",
    "grCustomMusicTrackAvailable",
    "grCustomStageMusicLastSssSlot",
    "grCustomStageMusicLastId",
    "grCustomStageMusicLastPlaylistIndex",
    "grCustomStageMotionCountBySssSlot",
    "grCustomStageMotionChildBySssSlot",
    "grCustomStageMotionJointBySssSlot",
    "grCustomStageMotionPeriodBySssSlot",
    "grCustomStageMotionPhaseBySssSlot",
    "grCustomStageMotionStartXBySssSlot",
    "grCustomStageMotionStartYBySssSlot",
    "grCustomStageMotionEndXBySssSlot",
    "grCustomStageMotionEndYBySssSlot",
    "grCustomStageMotionPointCountBySssSlot",
    "grCustomStageMotionPointXBySssSlot",
    "grCustomStageMotionPointYBySssSlot",
    "grCustomStageSssIconColorBySlot",
    "grCustomStageSssIconStyleBySlot",
    "grCustomStageSssIconBySlot",
    "grCustomStageSssNameBySlot",
    "grCustomStageSssThumbnailPresentBySlot",
    "grCustomStageSssThumbnailCmprBySlot",
    "grCustomStageSssVisibleBySlot",
    "grCustomStageSssRouteKindBySlot",
    "grCustomStageLoadIdByPackageEntry",
    "grCustomStageRandomEnabledByPackageEntry",
    "grCustomStageRandomReadyByPackageEntry",
    "grCustomStageSssPageCount",
    "grCustomStageSssCurrentPage",
    "grCustomStageRandomMenuPage",
    "grOp_803E6688",
    "Stage_OldPupupuCustomMotionInit",
    "Stage_OldPupupuCustomMotionProc",
    "mnStageSel_803F06D0",
)

OLDPUPUPU_APPEND_OVERLAY_MAP_ID = 8
EXTERNAL_STAGE_ADDRESS_REMAP_MAX = 512
EXTERNAL_STAGE_ADDRESS_DELTA_MAX = 128
EXTERNAL_STAGE_MXDT_ADAPTER_SCHEMA = "melee.external_stage_mxdt_adapter/v1"
EXTERNAL_STAGE_MXDT_ADAPTER_SYMBOLS: Mapping[str, str] | None = {
    "descriptor_source_filename_by_sss_slot":
        "grCustomStageMexCompanionPathBySssSlot",
    "source_internal_stage_id_by_sss_slot":
        "grCustomStageMexInternalIdBySssSlot",
    "source_stage_filename_by_sss_slot":
        "grCustomStageMexSourceStageFilenameBySssSlot",
}
EXTERNAL_STAGE_SPECIAL_RUNTIME_ADDRESSES = {
    0x8038CFF4,
    0x803D706C,
    0x803D7078,
    0x803D707C,
    0x803D708C,
    0x803D7094,
}
EXTERNAL_STAGE_HOST_RUNTIME_ADDRESSES = {
    0x801C28CC,
    0x801C5878,
}
STAGE_CALLBACKS_ENTRY_SIZE = 5 * 4
STAGE_CALLBACK_INIT_OFFSET = 0
STAGE_CALLBACK_PROC_OFFSET = 2 * 4

TOURNAMENT_STAGE_SLOT_ORDER = (
    "battlefield",
    "final_destination",
    "yoshis_story",
    "fountain_of_dreams",
    "dream_land",
)
ORIGINAL_TOURNAMENT_SSS_ENTRIES = (
    {
        "name": "Battlefield",
        "slot_index": 0,
        "preview_id": 0x18,
        "load_id": 0x1F,
        "physical_stage_id": BATTLE_INTERNAL_STAGE_ID,
    },
    {
        "name": "Dream Land",
        "slot_index": 2,
        "preview_id": 0x1A,
        "load_id": 0x1C,
        "physical_stage_id": OLDPUPUPU_INTERNAL_STAGE_ID,
    },
    {
        "name": "Yoshi's Story",
        "slot_index": 4,
        "preview_id": 0x08,
        "load_id": 0x08,
        "physical_stage_id": STORY_INTERNAL_STAGE_ID,
    },
    {
        "name": "Fountain of Dreams",
        "slot_index": 6,
        "preview_id": 0x0A,
        "load_id": 0x02,
        "physical_stage_id": IZUMI_INTERNAL_STAGE_ID,
    },
    {
        "name": "Final Destination",
        "slot_index": 8,
        "preview_id": 0x19,
        "load_id": 0x20,
        "physical_stage_id": LAST_INTERNAL_STAGE_ID,
    },
    {
        "name": "Pokemon Stadium",
        "slot_index": 10,
        "preview_id": 0x0E,
        "load_id": 0x03,
        "physical_stage_id": PSTADIUM_INTERNAL_STAGE_ID,
    },
)
NEUTRAL_TEMPLATE_IDS = (
    "battlefield", "dream_land", "yoshis_story", "fountain_of_dreams",
    "final_destination", "pokemon_stadium",
)
# Native imported stages keep their own route; only Duplicate loads this
# separately compiled editor source. Append new IDs so old hidden slots stay put.
EXTERNAL_TEMPLATE_SOURCES = {
    "akaneia_hyrule_castle_64": "meta_stage_test_suite/18_hyrule_castle_64_original.json",
    "akaneia_metal_cavern": "imported_akaneia/akaneia_metal_cavern.json",
    "terminal_gerudo_valley": "imported_terminal/terminal_gerudo_valley.json",
    "terminal_vaporwave": "imported_terminal/terminal_vaporwave.json",
    "terminal_battlefield": "imported_terminal/terminal_battlefield.json",
}
PROTECTED_TEMPLATE_IDS = (*NEUTRAL_TEMPLATE_IDS, *EXTERNAL_TEMPLATE_SOURCES)
ORIGINAL_SKIN_DAT_NAMES = dict(zip(NEUTRAL_TEMPLATE_IDS, (
    # The English original Stadium uses the localized archive, including its
    # scoreboard text. Qualify skins against the same parent the player sees.
    "GrNBa.dat", "GrOp.dat", "GrSt.dat", "GrIz.dat", "GrNLa.dat", "GrPs.usd",
)))


def selected_stages_with_skins(stage_ids: Iterable[str], *, include_originals: bool) -> list[dict]:
    """Install approved skins with their parent, without adding stage-select tiles."""
    selected = external_stage_catalog.selected_external_stages(stage_ids)
    catalog = external_stage_catalog.external_stage_catalog()
    mappings = stage_skin_catalog.validate_skin_mappings(
        catalog["stages"], original_ids=NEUTRAL_TEMPLATE_IDS)
    parents = {str(stage["id"]) for stage in selected if not stage.get("skin_of")}
    if include_originals:
        parents.update(NEUTRAL_TEMPLATE_IDS)
    for stage in selected:
        if stage.get("skin_of") and stage["skin_of"] not in parents:
            raise RuntimeError(f"Skin {stage['id']} requires its parent stage: {stage['skin_of']}")
    selected_ids = {str(stage["id"]) for stage in selected}
    selected.extend(dict(stage) for stage in catalog["stages"]
                    if stage["id"] in mappings and stage.get("skin_of") in parents
                    and stage["id"] not in selected_ids)
    # Keep visible stage allocation stable when a skin is added or removed.
    return sorted(selected, key=lambda stage: bool(stage.get("skin_of")))


def assignment_is_hidden(assignment: Mapping[str, object]) -> bool:
    return bool(assignment.get("hidden_template") or assignment.get("hidden_skin"))


def skin_parent_entries(assignments: Iterable[Mapping[str, object]], original_entries=()) -> dict[int, int]:
    """Validate the concrete skin routes before publishing the native mapping."""
    assignments = list(assignments)
    originals = {str(entry["slot_index"]): entry for entry in original_entries}
    by_id = {str(entry["external_stage_id"]): entry for entry in assignments
             if entry.get("external_stage_id") and not entry.get("hidden_skin")}
    parents = {}
    for child in assignments:
        parent_id = child.get("skin_of")
        if not parent_id:
            if child.get("hidden_skin"):
                raise RuntimeError("Hidden skin requires a parent stage")
            continue
        if (not child.get("hidden_skin") or child.get("package_index") is not None
                or child.get("hidden_template") or child.get("route_kind") != "external"):
            raise RuntimeError("Stage skins must use hidden, noneditable package entries")
        if parent_id in NEUTRAL_TEMPLATE_IDS:
            parent = originals.get(str(protected_template_slot(str(parent_id))["slot_index"]))
        else:
            parent = by_id.get(str(parent_id))
        if (parent is None or parent.get("package_index") is not None
                or parent.get("skin_of") or assignment_is_hidden(parent)):
            raise RuntimeError(f"Skin requires a visible, noneditable parent stage: {parent_id}")
        child_slot, parent_slot = int(child["slot_index"]), int(parent["slot_index"])
        if child_slot == parent_slot:
            raise RuntimeError("Skin cannot replace its parent package entry")
        parents[child_slot] = parent_slot
    return parents


def protected_template_slot(template_id: str, assignments=()) -> dict:
    """Return the playable original tile; imported positions depend on the pack."""
    if template_id in EXTERNAL_TEMPLATE_SOURCES:
        matches = [entry for entry in assignments
                   if entry.get("route_kind") == "external"
                   and entry.get("external_stage_id") == template_id]
        if len(matches) != 1:
            raise RuntimeError(f"Protected imported template requires its original stage: {template_id}")
        return dict(matches[0])
    if template_id not in NEUTRAL_TEMPLATE_IDS:
        raise RuntimeError(f"Unsupported protected stage template: {template_id}")
    original = ORIGINAL_TOURNAMENT_SSS_ENTRIES[NEUTRAL_TEMPLATE_IDS.index(template_id)]
    index = int(original["slot_index"])
    return {
        "slot_id": f"custom_{index:02d}",
        "slot_label": str(original["name"]),
        "slot_index": index,
        "package_entry_index": index,
        "page_index": 0,
        "visible_slot_index": index,
        "display_index": index,
        "load_id": int(original["load_id"]),
        "preview_mode": "training_dynamic_stage_package",
    }


def hidden_template_slot(template_id: str) -> dict:
    """Keep unchanged GRCS duplication assets out of the playable originals.

    Stadium's old static package remains installed only to resolve saved copies;
    it is never offered as a new duplication source.
    """
    if template_id not in PROTECTED_TEMPLATE_IDS:
        raise RuntimeError(f"Unsupported protected stage template: {template_id}")
    index = CUSTOM_PACKAGE_ENTRY_COUNT - 1 - PROTECTED_TEMPLATE_IDS.index(template_id)
    return next(slot for slot in dynamic_stage_slots() if slot["slot_index"] == index)


def stage_catalog_identity(stage: Mapping[str, object]) -> dict:
    """Validate the immutable GRCS identity used to bind a saved stage copy."""
    try:
        stage_id = int(str(stage["stage_id"]), 0)
        version = int(stage["package_version"])
        identity_version = int(stage.get("identity_version", 1))
        digest = bytes.fromhex(str(stage["package_sha1"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("Stage catalog requires a complete GRCS identity") from exc
    if not 0 < stage_id <= 0xFFFFFFFF or not 0 < version <= 0xFFFF or identity_version != 1 or len(digest) != 20:
        raise RuntimeError("Invalid stage catalog GRCS identity")
    template = str(stage.get("protected_template") or "")
    if template:
        hidden_template_slot(template)
    return {"stage_id": stage_id, "package_version": version,
            "package_sha1": digest.hex(), "protected_template": template}


def stage_catalog_order_id(assignment: Mapping[str, object]) -> int:
    if "stage_id" in assignment:
        return int(stage_catalog_identity(assignment)["stage_id"])
    external_id = assignment.get("external_stage_id")
    if external_id:
        digest = hashlib.sha1(("external-stage:" + str(external_id)).encode()).digest()
        return 0xF0000000 | (int.from_bytes(digest[:4], "big") & 0x0FFFFFFF)
    return 0xF0000000 | int(assignment["slot_index"])
def stage_skin_random_keys(catalog_ids: Mapping[int, int], skin_parents: Mapping[int, int]) -> dict[int, int]:
    """Stable, disjoint appearance preferences inside the random-exclusion bank.

    Concrete assets retain their immutable catalog identity across slot changes.
    The domain prefix separates stage eligibility from appearance eligibility;
    reject a collision rather than silently sharing a user's preference.
    """
    keys: dict[int, int] = {}
    occupied = set(catalog_ids.values())
    for asset in sorted(set(skin_parents) | set(skin_parents.values())):
        identity = catalog_ids[asset]
        digest = hashlib.sha1(f"stage-skin-random:{identity:08x}".encode()).digest()
        key = 0xD0000000 | (int.from_bytes(digest[:4], "big") & 0x0FFFFFFF)
        if key in occupied:
            raise RuntimeError(f"Stage skin random preference identity collision for asset {asset}")
        occupied.add(key)
        keys[asset] = key
    return keys


ORIGINAL_TOURNAMENT_SSS_TEXTURES = {
    # Image descriptor, palette descriptor, native width and height. Battlefield,
    # Final Destination and Dream Land use the unlocked special-stage table;
    # the regular-table lookalikes are Corneria, Poke Floats and Green Greens.
    # Dream Land's smaller source image is resized to the shared 64x56 tile.
    "Battlefield": (0x976C0, 0x275A0, 64, 56),
    "Dream Land": (0x976F0, 0x290E0, 48, 48),
    "Yoshi's Story": (0x968DC, 0x173A0, 64, 56),
    "Fountain of Dreams": (0x968F4, 0x193E0, 64, 56),
    "Final Destination": (0x976D8, 0x285C0, 64, 56),
    "Pokemon Stadium": (0x96924, 0x1D460, 64, 56),
}
MIXED_PACKAGE_CUSTOM_SLOT_ORDER = (
    1,
    3,
    5,
    7,
    9,
    11,
    12,
    14,
    16,
    18,
    20,
    13,
    15,
    17,
    19,
    21,
    24,
    25,
    26,
    27,
    28,
    22,
    23,
)
STAGE_SELECT_SLOT_LABELS = {
    0: "Peach's Castle",
    1: "Kongo Jungle",
    2: "Great Bay",
    3: "Hyrule Temple",
    4: "Brinstar",
    5: "Corneria",
    6: "Yoshi's Story",
    7: "Onett",
    8: "Fountain of Dreams",
    9: "Green Greens",
    10: "Rainbow Cruise",
    11: "Venom",
    12: "Jungle Japes",
    13: "Mute City",
    14: "Pokemon Stadium",
    15: "Poke Floats",
    16: "Mushroom Kingdom",
    17: "Brinstar Depths",
    18: "Icicle Mountain",
    19: "Flat Zone",
    20: "Big Blue",
    21: "Fourside",
    22: "Yoshi's Island",
    23: "Kongo Jungle 64",
    24: "Battlefield",
    25: "Final Destination",
    26: "Dream Land",
    27: "Yoshi's Island 64",
    28: "Pokemon Stadium Alt",
}


def import_stage_modules() -> tuple[object, object, object]:
    sys.path.insert(0, str(STAGE_EDITOR))
    import dat_parser  # type: ignore
    import stage_builder  # type: ignore
    import stage_templates  # type: ignore

    return dat_parser, stage_builder, stage_templates


def read_u32_be(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def write_u32_be(data: bytearray, offset: int, value: int) -> None:
    struct.pack_into(">I", data, offset, value)


def write_file_u32_be(handle: BinaryIO, offset: int, value: int) -> None:
    handle.seek(offset)
    handle.write(struct.pack(">I", value))


def align_up(value: int, alignment: int = ISO_FILE_ALIGNMENT) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def read_c_string(handle: BinaryIO, start_offset: int) -> str:
    handle.seek(start_offset)
    data = bytearray()
    while True:
        byte = handle.read(1)
        if not byte or byte == b"\x00":
            break
        data += byte
    return data.decode("ascii", errors="replace")


def read_string(handle: BinaryIO, string_table_offset: int, name_offset: int) -> str:
    return read_c_string(handle, string_table_offset + name_offset)


parse_dol_header = build_decomp_iso.parse_dol_header
meta_runtime_linker_contract = build_decomp_iso.meta_runtime_linker_contract
stage_meta_runtime_text_for_apploader = (
    build_decomp_iso.stage_meta_runtime_text_for_apploader
)


def ram_to_file(sections: list[dict[str, int | str]], ram_addr: int) -> int | None:
    for section in sections:
        section_ram_addr = int(section["ram_addr"])
        section_size = int(section["size"])
        if section_ram_addr <= ram_addr < section_ram_addr + section_size:
            return int(section["file_offset"]) + (ram_addr - section_ram_addr)
    return None


def require_ram_to_file(
    sections: list[dict[str, int | str]], ram_addr: int, label: str
) -> int:
    file_offset = ram_to_file(sections, ram_addr)
    if file_offset is None:
        raise RuntimeError(f"Could not map {label} at RAM address 0x{ram_addr:08X}")
    return file_offset


def load_offsets(path: Path) -> dict:
    payload = json.loads(path.read_text())
    if payload.get("schema") != "melee.agent.offsets/v1":
        raise RuntimeError(f"Unsupported offsets schema in {path}: {payload.get('schema')}")
    missing = [name for name in REQUIRED_OFFSET_SYMBOLS if name not in payload.get("symbols", {})]
    if missing:
        raise RuntimeError(
            f"Offsets file {path} is missing required custom-stage symbol(s): "
            + ", ".join(missing)
        )
    meta_runtime_linker_contract(payload)
    return payload


def symbol_address(offsets: dict, name: str) -> int:
    return int(offsets["symbols"][name]["address"])


def external_stage_address_remap_entries(
    offsets: Mapping[str, object], assignments: Iterable[Mapping[str, object]]
) -> list[dict[str, int | str]]:
    assignments = list(assignments)
    if not any(item.get("external_stage_id") for item in assignments):
        return []
    catalog = external_stage_catalog.external_stage_catalog()
    required_addresses: set[int] = set()
    for assignment in assignments:
        external_stage_id = assignment.get("external_stage_id")
        if not external_stage_id:
            continue
        stage = catalog["by_id"][str(external_stage_id)]
        required_addresses.update(
            external_stage_catalog.external_stage_vanilla_addresses(stage)
        )
    if required_addresses:
        required_addresses.update(EXTERNAL_STAGE_HOST_RUNTIME_ADDRESSES)
    required_addresses.difference_update(EXTERNAL_STAGE_SPECIAL_RUNTIME_ADDRESSES)

    raw_address_map = offsets.get("vanilla_address_map")
    if required_addresses and not isinstance(raw_address_map, Mapping):
        raise RuntimeError(
            "Offsets file has no vanilla_address_map required by imported stages"
        )
    raw_address_map = raw_address_map if isinstance(raw_address_map, Mapping) else {}

    def resolve_address(
        vanilla_address: int, *, allow_one_past: bool = False
    ) -> dict[str, int | str] | None:
        exact = raw_address_map.get(f"0x{vanilla_address:08x}")
        if isinstance(exact, Mapping) and "runtime_address" in exact:
            return {
                "runtime_address": int(exact["runtime_address"]),
                "symbol": str(exact.get("symbol") or ""),
            }

        containing: list[tuple[int, int, Mapping[str, object]]] = []
        endpoints: list[tuple[int, int, Mapping[str, object]]] = []
        for raw_entry in raw_address_map.values():
            if not isinstance(raw_entry, Mapping) or "runtime_address" not in raw_entry:
                continue
            try:
                base = int(raw_entry["vanilla_address"])
                size = int(raw_entry.get("vanilla_size", 0))
                runtime_size = int(raw_entry.get("runtime_size", 0))
            except (KeyError, TypeError, ValueError):
                continue
            delta = vanilla_address - base
            if size > 0 and 0 <= delta < size and (runtime_size <= 0 or delta < runtime_size):
                containing.append((size, delta, raw_entry))
            elif allow_one_past and size > 0 and delta == size:
                endpoints.append((size, runtime_size, raw_entry))
        if containing:
            _, delta, raw_entry = min(containing, key=lambda item: item[0])
        elif endpoints:
            # Imported C loops can materialize an array's one-past-end pointer
            # separately from its base. Both must move together. Only infer a
            # boundary for split address instructions, with an unchanged known
            # extent and one unambiguous destination; exact/interior symbols
            # above retain their existing meaning.
            if any(size != runtime_size for size, runtime_size, _ in endpoints):
                raise RuntimeError(
                    f"Imported-stage one-past address 0x{vanilla_address:08X} "
                    "requires matching known vanilla/runtime symbol sizes"
                )
            if any(
                not (
                    0x80000000 <= int(entry["runtime_address"]) < 0x81800000
                    and int(entry["runtime_address"]) + size <= 0x81800000
                )
                for size, _, entry in endpoints
            ):
                raise RuntimeError(
                    f"Imported-stage one-past address 0x{vanilla_address:08X} "
                    "requires a runtime symbol wholly within MEM1"
                )
            destinations = {
                int(entry["runtime_address"]) + size
                for size, _, entry in endpoints
            }
            if len(destinations) != 1:
                raise RuntimeError(
                    f"Ambiguous imported-stage one-past address "
                    f"0x{vanilla_address:08X}"
                )
            delta, _, raw_entry = min(endpoints, key=lambda item: item[0])
        else:
            return None
        symbol = str(raw_entry.get("symbol") or "")
        return {
            "runtime_address": int(raw_entry["runtime_address"]) + delta,
            "symbol": f"{symbol}+0x{delta:x}" if symbol and delta else symbol,
        }

    all_split_addresses: set[int] = set()
    for assignment in assignments:
        external_stage_id = assignment.get("external_stage_id")
        if not external_stage_id:
            continue
        stage = catalog["by_id"][str(external_stage_id)]
        split_addresses = set(
            external_stage_catalog.external_stage_split_address_candidates(stage)
        )
        all_split_addresses.update(split_addresses)
        for address in external_stage_catalog.external_stage_embedded_address_candidates(
            stage
        ):
            exact = raw_address_map.get(f"0x{address:08x}")
            if (
                address in split_addresses
                and resolve_address(address, allow_one_past=True) is not None
            ) or (
                address not in split_addresses
                and isinstance(exact, Mapping)
                and "runtime_address" in exact
            ):
                required_addresses.add(address)
    required_addresses.difference_update(EXTERNAL_STAGE_SPECIAL_RUNTIME_ADDRESSES)
    entries: list[dict[str, int | str]] = []
    missing: list[int] = []
    for vanilla_address in sorted(required_addresses):
        resolved = resolve_address(
            vanilla_address, allow_one_past=vanilla_address in all_split_addresses
        )
        if resolved is None:
            missing.append(vanilla_address)
            continue
        entries.append(
            {
                "vanilla_address": vanilla_address,
                "runtime_address": int(resolved["runtime_address"]),
                "symbol": str(resolved.get("symbol") or ""),
            }
        )
    if missing:
        raise RuntimeError(
            "Could not translate imported-stage vanilla address(es): "
            + ", ".join(f"0x{address:08X}" for address in missing)
        )
    if len(entries) > EXTERNAL_STAGE_ADDRESS_REMAP_MAX:
        raise RuntimeError(
            f"Imported stages require {len(entries)} vanilla address translations; "
            f"runtime capacity is {EXTERNAL_STAGE_ADDRESS_REMAP_MAX}"
        )
    return entries


@lru_cache(maxsize=1)
def stage_select_load_ids_by_slot_index() -> dict[int, int]:
    if not SSS_SOURCE.is_file():
        raise FileNotFoundError(f"Stage-select source table not found at {SSS_SOURCE}")

    source = SSS_SOURCE.read_text()
    table_match = re.search(
        r"mnStageSel_803F06D0\[30\]\s*=\s*\{(?P<body>.*?)\n\};",
        source,
        re.DOTALL,
    )
    if table_match is None:
        raise RuntimeError(f"Could not find mnStageSel_803F06D0 initializer in {SSS_SOURCE}")

    load_ids: dict[int, int] = {}
    for slot_index, entry in enumerate(re.finditer(r"\{([^{}]+)\}", table_match.group("body"))):
        fields = [field.strip() for field in entry.group(1).split(",")]
        if len(fields) < 6:
            raise RuntimeError(f"Malformed SSS entry {slot_index} in {SSS_SOURCE}")
        load_ids[slot_index] = int(fields[5], 0)

    if len(load_ids) != TOTAL_SSS_SLOTS:
        raise RuntimeError(
            f"Expected {TOTAL_SSS_SLOTS} stage-select entries in {SSS_SOURCE}, found {len(load_ids)}"
        )
    return load_ids


def custom_stage_filename(load_id: int) -> str:
    return CUSTOM_STAGE_FILENAME_TEMPLATE.format(load_id)


def custom_stage_iso_path(load_id: int) -> str:
    return f"/{custom_stage_filename(load_id)}"


def package_custom_stage_filename(slot_index: int) -> str:
    return CUSTOM_STAGE_PACKAGE_FILENAME_TEMPLATE.format(slot_index)


def apply_package_custom_stage_path(assignment: dict) -> None:
    """Use the visible SSS slot, not the load ID, as package DAT identity.

    Package stages use synthetic load IDs, while the runtime resolves their
    physical host by selected SSS slot.  Keep the appended ISO file path
    slot-scoped so reordering stages never changes the archive name for a tile.
    """
    filename = package_custom_stage_filename(int(assignment["slot_index"]))
    assignment["custom_dat_name"] = filename
    assignment["custom_dat_path"] = f"/{filename}"


def runtime_stage_id_for_target(target_name: str) -> int:
    try:
        return RUNTIME_SUPPORTED_TARGET_NAME_TO_INTERNAL_STAGE_ID[target_name]
    except KeyError as exc:
        supported = ", ".join(sorted(RUNTIME_SUPPORTED_TARGET_NAME_TO_INTERNAL_STAGE_ID))
        raise ValueError(
            f"Unsupported runtime target DAT {target_name!r}; "
            f"supported runtime targets: {supported}"
        ) from exc


def stage_motion_platforms(stage_data: dict) -> list[dict]:
    _dat_parser, stage_builder, stage_templates = import_stage_modules()
    import stage_patcher  # type: ignore

    normalized = stage_builder.normalize_stage_def(stage_data)
    runtime_template = stage_templates.template_spec_for_stage_def(normalized)
    base_stage_id = runtime_template.stage_id
    overlay_child_indices = (
        stage_patcher.static_overlay_runtime_child_index_by_block_index(
            normalized, base_stage_id
        )
    )
    motion_platforms: list[dict] = []
    for block_index, block in enumerate(normalized.get("blocks", [])):
        motion = stage_patcher.normalize_block_motion(block)
        if motion is None:
            continue
        if len(motion_platforms) >= CUSTOM_STAGE_MAX_MOTION_PLATFORMS:
            raise RuntimeError(
                f"Stage {normalized.get('name', 'Custom Stage')} has more than "
                f"{CUSTOM_STAGE_MAX_MOTION_PLATFORMS} moving platforms"
            )
        btype = block.get("type", "solid")
        is_surface = (
            btype in stage_patcher.SURFACE_ONLY_TYPES
            or btype == "angled_platform"
            or abs(float(block.get("rotation", 0) or 0.0)) > 0.01
        )
        is_platform = btype in stage_patcher.PLATFORM_TYPES or bool(block.get("dropThrough", False))
        if not (is_surface or is_platform):
            raise RuntimeError(
                "Runtime moving collision currently supports platform/surface "
                f"blocks only, not {btype!r}"
            )
        try:
            child_index = overlay_child_indices[block_index]
        except KeyError as exc:
            raise RuntimeError(
                "Runtime moving platform visual block is not present in the "
                f"{base_stage_id!r} overlay descriptor: block {block_index}"
            ) from exc
        motion_platforms.append(
            {
                "block_index": block_index,
                "child_index": child_index,
                "joint_index": 1 + len(motion_platforms),
                "motion": motion,
            }
        )
    return motion_platforms


def stage_surface_manifest(stage_data: dict) -> dict:
    _dat_parser, stage_builder, _stage_templates = import_stage_modules()
    import stage_patcher  # type: ignore

    normalized, collision = stage_builder.build_stage_collision(stage_data)
    manifest = stage_patcher.generate_surface_manifest(normalized, collision)
    if not manifest.get("ok"):
        failures = manifest.get("failures") or []
        detail = "; ".join(str(failure) for failure in failures[:5])
        raise RuntimeError(
            f"Surface manifest validation failed for "
            f"{normalized.get('name', 'Custom Stage')}: {detail}"
        )
    return manifest


def stage_collision_signature(stage_data: dict) -> dict:
    _dat_parser, stage_builder, _stage_templates = import_stage_modules()
    import stage_patcher  # type: ignore

    _normalized, collision = stage_builder.build_stage_collision(stage_data)
    return stage_patcher.generate_collision_signature(collision)


def stage_collision_contract(stage_data: dict) -> tuple[dict, dict]:
    _dat_parser, stage_builder, _stage_templates = import_stage_modules()
    import stage_patcher  # type: ignore

    normalized, collision = stage_builder.build_stage_collision(stage_data)
    manifest = stage_patcher.generate_surface_manifest(normalized, collision)
    if not manifest.get("ok"):
        failures = manifest.get("failures") or []
        detail = "; ".join(str(failure) for failure in failures[:5])
        raise RuntimeError(
            f"Surface manifest validation failed for "
            f"{normalized.get('name', 'Custom Stage')}: {detail}"
        )
    return manifest, stage_patcher.generate_collision_signature(collision)


def tournament_stage_slots() -> list[dict]:
    _dat_parser, _stage_builder, stage_templates = import_stage_modules()
    slots: list[dict] = []
    for stage_id in TOURNAMENT_STAGE_SLOT_ORDER:
        host = dict(stage_templates.SINGLE_STAGE_PREVIEW_HOST[stage_id])
        host["stage_id"] = stage_id
        slots.append(host)
    return slots


def dynamic_stage_slots(*, include_original_tournament_stages: bool = False) -> list[dict]:
    """Return SSS slots available for dynamic custom-stage packages.

    Each page reuses Melee's 29 native stage tiles; slot 29 remains Random.
    Package entries are stable across pages, while ``visible_slot_index`` is
    the native tile used to display that entry. Package builds may still use a
    natural vanilla-safe load ID so the rest of match startup follows a known
    path.
    """
    slots: list[dict] = []
    first_page_slots = (
        MIXED_PACKAGE_CUSTOM_SLOT_ORDER
        if include_original_tournament_stages
        else range(CUSTOM_PACKAGE_SLOT_COUNT)
    )
    for page_index in range(CUSTOM_PACKAGE_PAGE_COUNT):
        visible_slots = (
            first_page_slots
            if page_index == 0
            else range(CUSTOM_PACKAGE_SLOT_COUNT)
        )
        for visible_slot_index in visible_slots:
            package_entry_index = (
                page_index * CUSTOM_PACKAGE_SLOT_COUNT + visible_slot_index
            )
            load_id = CUSTOM_STAGE_LOAD_ID_BASE + visible_slot_index
            slots.append(
                {
                    "slot_id": f"custom_{package_entry_index:02d}",
                    "slot_label": (
                        f"Page {page_index + 1}: "
                        + STAGE_SELECT_SLOT_LABELS.get(
                            visible_slot_index,
                            f"Custom Slot {visible_slot_index + 1}",
                        )
                    ),
                    "slot_index": package_entry_index,
                    "package_entry_index": package_entry_index,
                    "page_index": page_index,
                    "visible_slot_index": visible_slot_index,
                    "display_index": (
                        page_index * TOTAL_SSS_SLOTS + visible_slot_index
                    ),
                    "load_id": load_id,
                    "preview_mode": "training_dynamic_stage_package",
                }
            )
    return slots


def make_stage_assignment(stage_data: dict, dat_path: Path, slot: Mapping[str, object],
                          *, meta_runtime: bool = False) -> dict:
    _dat_parser, stage_builder, stage_templates = import_stage_modules()
    normalized = stage_builder.normalize_stage_def(stage_data)
    slot_index = int(slot["slot_index"])
    page_index = int(slot.get("page_index", slot_index // CUSTOM_PACKAGE_SLOT_COUNT))
    visible_slot_index = int(
        slot.get("visible_slot_index", slot_index % CUSTOM_PACKAGE_SLOT_COUNT)
    )
    display_index = int(
        slot.get("display_index", page_index * TOTAL_SSS_SLOTS + visible_slot_index)
    )
    raw_load_id = slot.get("load_id")
    load_id = (
        int(raw_load_id)
        if raw_load_id is not None
        else stage_select_load_ids_by_slot_index().get(visible_slot_index)
    )
    if load_id is None:
        raise RuntimeError(f"No stage-select load ID found for slot {slot_index}")
    if slot_index < 0 or slot_index >= CUSTOM_PACKAGE_ENTRY_COUNT:
        raise RuntimeError(
            f"Custom stage slot_index must be 0..{CUSTOM_PACKAGE_ENTRY_COUNT - 1}; "
            f"got {slot_index}"
        )
    if page_index < 0 or page_index >= CUSTOM_PACKAGE_PAGE_COUNT:
        raise RuntimeError(f"Custom stage page_index is invalid: {page_index}")
    if visible_slot_index < 0 or visible_slot_index >= CUSTOM_PACKAGE_SLOT_COUNT:
        raise RuntimeError(
            f"Custom stage visible_slot_index must be 0..{CUSTOM_PACKAGE_SLOT_COUNT - 1}; "
            f"got {visible_slot_index}"
        )
    if load_id < 0 or load_id >= CUSTOM_LOADER_OVERRIDE_COUNT:
        raise RuntimeError(
            f"Stage-select load ID for slot {slot_index} must be "
            f"0..{CUSTOM_LOADER_OVERRIDE_COUNT - 1}; got {load_id}"
        )

    runtime_template = stage_templates.template_spec_for_stage_def(normalized)
    physical_target_name = str(slot.get("target_name") or runtime_template.dat_filename)
    physical_stage_id = runtime_stage_id_for_target(physical_target_name)
    runtime_target_name = runtime_template.dat_filename
    runtime_stage_id = runtime_stage_id_for_target(runtime_target_name)
    # GRCS owns motion on meta stages. Do not also install the legacy four-slot
    # callback table: it has different limits and can animate the same piece twice.
    motion_platforms = [] if meta_runtime else stage_motion_platforms(normalized)
    return {
        "stage_name": normalized.get("name", "Custom Stage"),
        **stage_folders.metadata("custom"),
        "slot_id": slot["slot_id"],
        "slot_label": slot["slot_label"],
        "slot_index": slot_index,
        "package_entry_index": slot_index,
        "page_index": page_index,
        "visible_slot_index": visible_slot_index,
        "display_index": display_index,
        "target_name": physical_target_name,
        "load_id": load_id,
        "runtime_stage_id": runtime_stage_id,
        "physical_stage_id": physical_stage_id,
        "dat_path": dat_path,
        "dat_size": dat_path.stat().st_size,
        "custom_dat_name": custom_stage_filename(load_id),
        "custom_dat_path": custom_stage_iso_path(load_id),
        "preview_mode": slot.get("preview_mode", "training_single_slot_match"),
        "runtime_target_name": runtime_target_name,
        "motion_platforms": motion_platforms,
        "route_kind": "custom",
    }


def make_external_stage_assignment(stage: Mapping[str, object], slot: Mapping[str, object]) -> dict:
    compatibility = stage.get("compatibility")
    native_runtime_contract = stage.get("native_runtime_contract")
    if (
        not isinstance(compatibility, Mapping)
        or compatibility.get("status") != "playable"
        or not isinstance(compatibility.get("installation"), Mapping)
        or compatibility["installation"].get("selectable") is not True
    ):
        raise RuntimeError(
            f"External stage {stage.get('id')} has not passed the playable "
            "compatibility contract"
        )
    if not isinstance(native_runtime_contract, Mapping):
        raise RuntimeError(
            f"External stage {stage.get('id')} has no validated native runtime "
            "contract"
        )
    main_file = stage["main_file"]
    if not isinstance(main_file, Mapping):
        raise RuntimeError(f"External stage {stage.get('id')} has no main stage file")
    slot_index = int(slot["slot_index"])
    page_index = int(slot.get("page_index", slot_index // CUSTOM_PACKAGE_SLOT_COUNT))
    visible_slot_index = int(
        slot.get("visible_slot_index", slot_index % CUSTOM_PACKAGE_SLOT_COUNT)
    )
    display_index = int(
        slot.get("display_index", page_index * TOTAL_SSS_SLOTS + visible_slot_index)
    )
    load_id = int(stage["load_id"])
    runtime_stage_id = int(stage["runtime_host_internal_stage_id"])
    source_path = Path(main_file["source_path"])
    iso_name = str(main_file["iso_path"])
    package_name = package_custom_stage_filename(slot_index)
    if not source_path.is_file():
        raise RuntimeError(f"External stage archive does not exist: {source_path}")
    runtime_descriptor = stage.get("runtime_descriptor")
    if runtime_descriptor is not None and not isinstance(
        runtime_descriptor, Mapping
    ):
        raise RuntimeError(
            f"External stage {stage.get('id')} has an invalid runtime descriptor"
        )
    return {
        "stage_name": str(stage["name"]),
        **stage_folders.for_source(str(stage["source"])),
        "stage_slug": f"external/{stage['id']}",
        "external_stage_id": str(stage["id"]),
        "external_source": str(stage["source"]),
        "external_kind": int(stage["runtime_kind"]),
        "external_compatibility_status": str(compatibility["status"]),
        "external_runtime_contract": dict(native_runtime_contract),
        "runtime_descriptor": (
            dict(runtime_descriptor)
            if isinstance(runtime_descriptor, Mapping)
            else None
        ),
        "route_kind": "external",
        "slot_id": str(slot["slot_id"]),
        "slot_label": str(slot["slot_label"]),
        "slot_index": slot_index,
        "package_entry_index": slot_index,
        "page_index": page_index,
        "visible_slot_index": visible_slot_index,
        "display_index": display_index,
        "target_name": iso_name,
        "load_id": load_id,
        "runtime_stage_id": runtime_stage_id,
        "physical_stage_id": runtime_stage_id,
        "dat_path": source_path,
        "dat_size": source_path.stat().st_size,
        "custom_dat_name": package_name,
        "custom_dat_path": f"/{package_name}",
        "preview_mode": "native_external_stage",
        "runtime_target_name": iso_name,
        "motion_platforms": [],
        "menu_icon": str(stage["menu_icon"]),
        "menu_name": str(stage["name"]),
    }


def stage_music_playlist(stage_json: Path) -> list[dict[str, object]]:
    stage_data = json.loads(stage_json.read_text())
    if not isinstance(stage_data, dict):
        raise RuntimeError(f"Stage JSON must contain an object: {stage_json}")
    return music_catalog.runtime_playlist(stage_data.get("music"))


def external_stage_music_playlist(
    stage_id: str,
    overrides: Mapping[str, object],
) -> list[dict[str, object]]:
    raw_playlist = overrides.get(stage_id)
    if raw_playlist is None:
        raw_playlist = music_catalog.default_external_playlist(stage_id)
    return music_catalog.runtime_playlist(raw_playlist)


def external_stage_install_entries(
    stage: Mapping[str, object], assignment: Mapping[str, object]
) -> list[dict]:
    entries: list[dict] = []
    for file_index, raw_file in enumerate(stage["files"]):
        if not isinstance(raw_file, Mapping):
            raise RuntimeError(f"External stage {stage.get('id')} has an invalid file")
        if raw_file["role"] == "stage":
            continue
        source_path = Path(raw_file["source_path"])
        iso_name = str(raw_file["iso_path"])
        entries.append(
            {
                "support_file": True,
                "external_stage_id": str(stage["id"]),
                "external_stage_ids": [str(stage["id"])],
                "external_file_role": str(raw_file["role"]),
                "external_file_index": file_index,
                "load_id": int(assignment["load_id"]),
                "slot_index": int(assignment["slot_index"]),
                "page_index": int(assignment.get("page_index", 0)),
                "visible_slot_index": int(
                    assignment.get("visible_slot_index", assignment["slot_index"])
                ),
                "dat_path": source_path,
                "custom_dat_name": iso_name,
                "custom_dat_path": f"/{iso_name}",
            }
        )
    return entries


def merge_external_stage_install_entries(
    existing_entries: list[dict],
    new_entries: Iterable[dict],
) -> None:
    by_iso_name = {
        str(entry["custom_dat_name"]): entry
        for entry in existing_entries
        if entry.get("support_file")
    }
    for new_entry in new_entries:
        iso_name = str(new_entry["custom_dat_name"])
        existing = by_iso_name.get(iso_name)
        if existing is None:
            existing_entries.append(new_entry)
            by_iso_name[iso_name] = new_entry
            continue
        if (
            Path(existing["dat_path"]).resolve()
            != Path(new_entry["dat_path"]).resolve()
            or str(existing.get("external_file_role"))
            != str(new_entry.get("external_file_role"))
        ):
            raise RuntimeError(
                f"External stages assign different payloads to shared ISO file "
                f"{iso_name}"
            )
        stage_ids = {
            str(stage_id)
            for stage_id in (
                list(existing.get("external_stage_ids") or [])
                + list(new_entry.get("external_stage_ids") or [])
            )
        }
        existing["external_stage_ids"] = sorted(stage_ids)


def merge_runtime_editor_palette_install_entries(
    existing_entries: list[dict], assets: Iterable[dict], assignment: dict,
) -> None:
    """Install one immutable archive per prototype, rejecting hash collisions."""
    by_name = {str(entry["custom_dat_name"]): entry for entry in existing_entries}
    for asset in assets:
        prototype_id = asset.get("prototype_id")
        prototype_hash = str(asset.get("prototype_hash", ""))
        filename = str(asset.get("filename", ""))
        if (not isinstance(prototype_id, str) or not prototype_id
                or re.fullmatch(r"[0-9A-F]{8}", prototype_hash) is None
                or filename != f"Ep{prototype_hash}.dat"):
            raise RuntimeError("Invalid runtime editor palette archive identity")
        path = Path(asset["path"]).resolve()
        payload = path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if len(payload) != asset.get("size_bytes") or digest != asset.get("sha256"):
            raise RuntimeError(f"Runtime editor palette archive changed: {filename}")
        existing = by_name.get(filename)
        if existing is not None:
            if (existing.get("runtime_editor_prototype_id") != prototype_id
                    or existing.get("runtime_editor_asset_sha256") != digest):
                raise RuntimeError(f"Conflicting runtime editor prototypes use {filename}")
            continue
        entry = {
            "support_file": True,
            "load_id": int(assignment["load_id"]),
            "slot_index": int(assignment["slot_index"]),
            "dat_path": path,
            "custom_dat_name": filename,
            "custom_dat_path": f"/{filename}",
            "runtime_editor_prototype_id": prototype_id,
            "runtime_editor_prototype_hash": prototype_hash,
            "runtime_editor_asset_sha256": digest,
        }
        existing_entries.append(entry)
        by_name[filename] = entry


def music_support_file_assignments(
    assignments: Iterable[Mapping[str, object]],
    existing_entries: Iterable[Mapping[str, object]],
    *,
    include_randomized_pool: bool = False,
) -> list[dict]:
    assignments = list(assignments)
    tracks_by_id = music_catalog.music_catalog()["by_id"]
    existing_names = {
        str(entry["custom_dat_name"])
        for entry in existing_entries
        if entry.get("custom_dat_name")
    }
    entries: list[dict] = []
    track_assignments: list[tuple[Mapping[str, object], Mapping[str, object]]] = []
    for assignment in assignments:
        track_assignments.extend(
            (tracks_by_id[str(playlist_entry["track"])], assignment)
            for playlist_entry in assignment.get("music_playlist", [])
        )
    if include_randomized_pool:
        if not assignments:
            raise RuntimeError(
                "Randomized stage music requires at least one stage assignment"
            )
        track_assignments.extend(
            (tracks_by_id[str(pool_entry["track"])], assignments[0])
            for pool_entry in music_catalog.randomized_runtime_pool()
        )

    for track, assignment in track_assignments:
        if "source_path" not in track:
            continue
        iso_name = str(track["iso_path"])
        if iso_name in existing_names:
            continue
        existing_names.add(iso_name)
        entries.append(
            {
                "support_file": True,
                "external_stage_id": str(
                    track.get("external_stage_id", "akaneia_music")
                ),
                "external_file_role": "music",
                "external_file_index": -1,
                "load_id": int(assignment["load_id"]),
                "slot_index": int(assignment["slot_index"]),
                "page_index": int(assignment.get("page_index", 0)),
                "visible_slot_index": int(
                    assignment.get("visible_slot_index", assignment["slot_index"])
                ),
                "dat_path": Path(track["source_path"]),
                "custom_dat_name": iso_name,
                "custom_dat_path": f"/{iso_name}",
            }
        )
    return entries


def package_load_id_for_stage_data(stage_data: dict) -> int:
    _dat_parser, stage_builder, stage_templates = import_stage_modules()
    normalized = stage_builder.normalize_stage_def(stage_data)
    runtime_template = stage_templates.template_spec_for_stage_def(normalized)
    preferred = NATURAL_LOAD_ID_BY_TARGET_NAME.get(runtime_template.dat_filename)
    if preferred is not None:
        return preferred
    return CUSTOM_STAGE_LOAD_ID_BASE


def make_single_stage_assignment(stage_data: dict, dat_path: Path) -> dict:
    _dat_parser, stage_builder, stage_templates = import_stage_modules()
    normalized = stage_builder.normalize_stage_def(stage_data)
    preview_host = stage_templates.single_stage_preview_host(normalized)
    return make_stage_assignment(normalized, dat_path, preview_host)


def package_stage_uses_battlefield_host(stage_json: Path) -> bool:
    _dat_parser, stage_builder, stage_templates = import_stage_modules()
    normalized = stage_builder.normalize_stage_def(json.loads(stage_json.read_text()))
    runtime_template = stage_templates.template_spec_for_stage_def(normalized)
    return runtime_stage_id_for_target(runtime_template.dat_filename) == BATTLE_INTERNAL_STAGE_ID


def stage_slug_for_stage_json(stage_json: Path) -> str:
    stage_json = stage_json.expanduser().resolve()
    stages_dir = (STAGE_EDITOR / "stages").resolve()
    try:
        return stage_json.relative_to(stages_dir).with_suffix("").as_posix()
    except ValueError:
        return stage_json.stem


def order_stage_jsons_for_package(stage_jsons: list[Path]) -> list[Path]:
    if not stage_jsons or package_stage_uses_battlefield_host(stage_jsons[0]):
        return stage_jsons
    for index, stage_json in enumerate(stage_jsons[1:], start=1):
        if package_stage_uses_battlefield_host(stage_json):
            return [stage_json, *stage_jsons[:index], *stage_jsons[index + 1 :]]
    return stage_jsons


def patch_u8(dol_data: bytearray, sections: list[dict[str, int | str]], addr: int, value: int, label: str) -> None:
    dol_data[require_ram_to_file(sections, addr, label)] = value & 0xFF


def patch_u16(
    dol_data: bytearray,
    sections: list[dict[str, int | str]],
    addr: int,
    value: int,
    label: str,
) -> None:
    struct.pack_into(
        ">H",
        dol_data,
        require_ram_to_file(sections, addr, label),
        value & 0xFFFF,
    )


def patch_u32(
    dol_data: bytearray,
    sections: list[dict[str, int | str]],
    addr: int,
    value: int,
    label: str,
) -> None:
    struct.pack_into(
        ">I",
        dol_data,
        require_ram_to_file(sections, addr, label),
        value & 0xFFFFFFFF,
    )


def patch_f32(
    dol_data: bytearray,
    sections: list[dict[str, int | str]],
    addr: int,
    value: float,
    label: str,
) -> None:
    struct.pack_into(
        ">f",
        dol_data,
        require_ram_to_file(sections, addr, label),
        float(value),
    )


def patch_bytes(
    dol_data: bytearray,
    sections: list[dict[str, int | str]],
    addr: int,
    payload: bytes,
    label: str,
) -> None:
    file_offset = require_ram_to_file(sections, addr, label)
    dol_data[file_offset : file_offset + len(payload)] = payload


def patch_guest_write(
    dol_data: bytearray,
    sections: list[dict[str, int | str]],
    write: Mapping[str, object],
    *,
    label: str,
) -> None:
    addr = int(write["address"])
    value = int(write["value"])
    size = int(write["size"])
    if size == 1:
        patch_u8(dol_data, sections, addr, value, label)
    elif size == 2:
        patch_u16(dol_data, sections, addr, value, label)
    elif size == 4:
        patch_u32(dol_data, sections, addr, value, label)
    else:
        raise RuntimeError(f"{label} has unsupported write size {size}")


def patch_dol_runtime_options(
    dol_path: Path,
    offsets_path: Path,
    output_path: Path,
    *,
    apply_ucf: bool = False,
    unlock_all_characters: bool = False,
    unlock_all_trophies: bool = True,
    boot_to_vs_css: bool = False,
    disable_items: bool = False,
    disable_rumble: bool = False,
    tournament_stocks: int = 4,
    tournament_timer_minutes: int = 8,
) -> dict:
    if tournament_stocks < 1 or tournament_stocks > 99:
        raise RuntimeError("Tournament stock count must be 1..99")
    if tournament_timer_minutes < 1 or tournament_timer_minutes > 99:
        raise RuntimeError("Tournament timer minutes must be 1..99")

    offsets = load_offsets(offsets_path)
    meta_runtime_contract = meta_runtime_linker_contract(offsets)
    dol_data = bytearray(dol_path.read_bytes())
    sections = parse_dol_header(dol_data)
    apply_ucf_addr = symbol_address(offsets, "grCustomStageApplyUcf")
    unlock_all_addr = symbol_address(offsets, "grCustomStageUnlockAllCharacters")
    unlock_trophies_addr = symbol_address(offsets, "grCustomStageUnlockAllTrophies")
    boot_to_vs_css_addr = symbol_address(offsets, "grCustomStageBootToVsCss")
    disable_items_addr = symbol_address(offsets, "grCustomStageDisableItems")
    disable_rumble_addr = symbol_address(offsets, "grCustomStageDisableRumble")
    tournament_stocks_addr = symbol_address(offsets, "grCustomStageTournamentStockCount")
    tournament_timer_addr = symbol_address(offsets, "grCustomStageTournamentTimerMinutes")
    patch_u8(
        dol_data,
        sections,
        apply_ucf_addr,
        0x01 if apply_ucf else 0x00,
        "UCF runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        unlock_all_addr,
        0x01 if unlock_all_characters else 0x00,
        "unlock all characters runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        unlock_trophies_addr,
        0x01 if unlock_all_trophies else 0x00,
        "unlock all trophies runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        boot_to_vs_css_addr,
        0x01 if boot_to_vs_css else 0x00,
        "boot to VS CSS runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        disable_items_addr,
        0x01 if disable_items else 0x00,
        "disable items runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        disable_rumble_addr,
        0x01 if disable_rumble else 0x00,
        "disable rumble runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        tournament_stocks_addr,
        tournament_stocks,
        "tournament stock-count runtime setting",
    )
    patch_u8(
        dol_data,
        sections,
        tournament_timer_addr,
        tournament_timer_minutes,
        "tournament timer-minutes runtime setting",
    )
    meta_runtime_staging = stage_meta_runtime_text_for_apploader(
        dol_data,
        contract=meta_runtime_contract,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(dol_data)
    return {
        "patched_dol": str(output_path),
        "patched_dol_sha1": build_decomp_iso.sha1_bytes(dol_data),
        "meta_runtime_staging": meta_runtime_staging,
        "runtime_options": {
            "ucf": bool(apply_ucf),
            "unlock_all_characters": bool(unlock_all_characters),
            "unlock_all_trophies": bool(unlock_all_trophies),
            "boot_to_vs_css": bool(boot_to_vs_css),
            "disable_items": bool(disable_items),
            "disable_rumble": bool(disable_rumble),
            "tournament_stocks": tournament_stocks,
            "tournament_timer_minutes": tournament_timer_minutes,
        },
    }


def encode_fixed_ascii(value: str, field_length: int, label: str) -> bytes:
    encoded = unicodedata.normalize("NFKD", value).encode("ascii", errors="ignore")[: field_length - 1]
    if not encoded:
        encoded = label.encode("ascii", errors="ignore")[: field_length - 1]
    return encoded + (b"\x00" * (field_length - len(encoded)))


def compact_stage_menu_label(stage_name: str, slug: str) -> tuple[str, str]:
    words = re.findall(r"[A-Za-z0-9]+", stage_name or slug)
    if not words:
        return ("CUSTOM", "Custom Stage")
    icon = " ".join(word[:4].upper() for word in words[:2]).strip()
    name = " ".join(words).strip()
    return (
        icon[: CUSTOM_STAGE_SSS_ICON_LENGTH - 1] or "CUSTOM",
        name[: CUSTOM_STAGE_SSS_NAME_LENGTH - 1] or "Custom Stage",
    )


def _unique_menu_text(
    value: str,
    *,
    suffix: int,
    field_length: int,
    fallback: str,
    separator: str,
) -> str:
    max_chars = field_length - 1
    suffix_text = f"{suffix:02d}"
    value = (value or fallback).strip() or fallback
    if len(suffix_text) >= max_chars:
        return suffix_text[-max_chars:]
    separator_text = separator if separator and max_chars > len(suffix_text) + 1 else ""
    base_max = max_chars - len(suffix_text) - len(separator_text)
    base = value[:base_max].rstrip() or fallback[:base_max].rstrip() or "C"
    return f"{base}{separator_text}{suffix_text}"[:max_chars]


def unique_package_menu_label(
    icon: str,
    name: str,
    *,
    package_index: int,
    used_icons: set[str],
    used_names: set[str],
    hidden: bool = False,
) -> tuple[str, str]:
    """Keep visible tile labels unique and hidden asset names natural.

    Repeated authored stages are valid, especially for stress packages.  The
    in-game SSS still needs distinct labels so humans and strict visual probes
    can tell slots apart.
    """
    candidate_icon = (icon or "CUSTOM").strip() or "CUSTOM"
    candidate_name = (name or "Custom Stage").strip() or "Custom Stage"
    # Backing templates supply copy names; skins supply presentation names.
    # Neither is a separate tile or should reserve a visible label.
    if hidden:
        return candidate_icon, candidate_name
    suffix = package_index
    while (
        candidate_icon.strip().casefold() in used_icons
        or candidate_name.strip().casefold() in used_names
    ):
        candidate_icon = _unique_menu_text(
            icon,
            suffix=suffix,
            field_length=CUSTOM_STAGE_SSS_ICON_LENGTH,
            fallback="CUSTOM",
            separator="",
        )
        candidate_name = _unique_menu_text(
            name,
            suffix=suffix,
            field_length=CUSTOM_STAGE_SSS_NAME_LENGTH,
            fallback="Custom Stage",
            separator=" ",
        )
        suffix += 1
    used_icons.add(candidate_icon.strip().casefold())
    used_names.add(candidate_name.strip().casefold())
    return candidate_icon, candidate_name


def stage_menu_color(stage_name: str, slug: str, package_index: int | None = None) -> tuple[int, int, int, int]:
    source = slug or stage_name or "custom"
    seed = sum((index + 1) * ord(char) for index, char in enumerate(source))
    if package_index is not None:
        seed += package_index * 97
    palette = (
        (55, 132, 88, 238),
        (67, 104, 194, 238),
        (154, 86, 188, 238),
        (205, 112, 45, 238),
        (44, 154, 174, 238),
        (188, 157, 54, 238),
        (198, 82, 92, 238),
    )
    return palette[seed % len(palette)]


def stage_menu_style(stage_name: str, slug: str, package_index: int | None = None) -> int:
    source = slug or stage_name or "custom"
    seed = sum((index + 1) * ord(char) for index, char in enumerate(source))
    if package_index is not None:
        seed += package_index
    return seed % 6


def stage_icon_key_for_json(stage_json: Path) -> str:
    try:
        relative = stage_json.resolve().relative_to(
            (STAGE_EDITOR / "stages").resolve()
        ).with_suffix("")
    except ValueError:
        return re.sub(r"[^a-zA-Z0-9_-]+", "_", stage_json.stem).strip("_") or "stage"
    return "__".join(
        re.sub(r"[^a-zA-Z0-9_-]+", "_", part).strip("_") or "stage"
        for part in relative.parts
    )


def generated_stage_icon_path(stage_json: Path) -> Path | None:
    try:
        stage_json.resolve().relative_to((STAGE_EDITOR / "stages").resolve())
    except ValueError:
        return None
    try:
        from .stage_icon_renderer import STAGE_ICON_RENDER_VERSION
    except ImportError:  # pragma: no cover - script execution path
        from stage_icon_renderer import STAGE_ICON_RENDER_VERSION  # type: ignore
    return (
        STAGE_EDITOR
        / "generated-stage-icons"
        / f"{stage_icon_key_for_json(stage_json)}.v{STAGE_ICON_RENDER_VERSION}.png"
    )


def ensure_generated_stage_icon(
    stage_json: Path,
    stage_data: Mapping[str, object],
) -> Path | None:
    output = generated_stage_icon_path(stage_json)
    if output is None:
        return None
    if str(STAGE_EDITOR) not in sys.path:
        sys.path.insert(0, str(STAGE_EDITOR))
    from stage_components import normalize_stage_components  # type: ignore

    try:
        from .stage_icon_renderer import render_stage_icon
    except ImportError:  # pragma: no cover - script execution path
        from stage_icon_renderer import render_stage_icon  # type: ignore

    try:
        normalized = normalize_stage_components(dict(stage_data))
    except ValueError:
        normalized = dict(stage_data)
    return render_stage_icon(normalized, output, force=True)


def resolve_stage_thumbnail_path(stage_json: Path, stage_data: Mapping[str, object]) -> Path | None:
    icon_key = stage_icon_key_for_json(stage_json)
    uploaded = (STAGE_EDITOR / "stage-icons" / f"{icon_key}.png").resolve()
    if uploaded.is_file():
        return uploaded

    generated = generated_stage_icon_path(stage_json)
    if generated is not None:
        rendered = ensure_generated_stage_icon(stage_json, stage_data)
        return rendered.resolve() if rendered is not None and rendered.is_file() else None

    # External CLI stage definitions do not participate in the Stage Builder's
    # upload convention, so retain their explicit thumbnail-path API.
    raw_thumbnail = stage_data.get("thumbnailPath") or stage_data.get("thumbnail")
    if isinstance(raw_thumbnail, str) and raw_thumbnail:
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw_thumbnail):
            raw_path = Path(raw_thumbnail)
            candidates = (
                STAGE_EDITOR / raw_thumbnail.lstrip("/")
                if raw_thumbnail.startswith("/thumbnails/")
                else raw_path if raw_path.is_absolute() else stage_json.parent / raw_path,
                STAGE_EDITOR / raw_path,
            )
            for candidate in candidates:
                resolved = candidate.expanduser().resolve()
                if resolved.is_file():
                    return resolved
    return None


def resolve_stage_bundled_thumbnail_path(
    stage_json: Path, stage_data: Mapping[str, object]
) -> Path | None:
    """Only intentional artwork is immutable; geometry previews are drawn in game."""
    icon_key = stage_icon_key_for_json(stage_json)
    uploaded = (STAGE_EDITOR / "stage-icons" / f"{icon_key}.png").resolve()
    if uploaded.is_file():
        return uploaded
    # Managed stages may refer to the web gallery's generated thumbnail URL.
    # Keep that browser preview, but do not freeze it into the disc image.
    generated = generated_stage_icon_path(stage_json)
    raw = stage_data.get("thumbnailPath") or stage_data.get("thumbnail")
    if generated is not None and (not isinstance(raw, str) or
            not raw or raw.startswith("/thumbnails/")):
        return None
    explicit = dict(stage_data)
    # The external resolver branch accepts explicitly supplied local artwork.
    raw_thumbnail = explicit.get("thumbnailPath") or explicit.get("thumbnail")
    if isinstance(raw_thumbnail, str) and raw_thumbnail and not re.match(
            r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw_thumbnail):
        raw_path = Path(raw_thumbnail)
        candidates = (raw_path if raw_path.is_absolute() else stage_json.parent / raw_path,
                      STAGE_EDITOR / raw_path)
        for candidate in candidates:
            resolved = candidate.expanduser().resolve()
            if resolved.is_file() and (generated is None or resolved != generated.resolve()):
                return resolved
    return None


def encode_thumbnail_cmpr(
    thumbnail_path: Path,
    *,
    width: int = CUSTOM_STAGE_SSS_THUMB_WIDTH,
    height: int = CUSTOM_STAGE_SSS_THUMB_HEIGHT,
) -> bytes:
    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover - Pillow is required in project checks.
        raise RuntimeError("Pillow is required to convert custom SSS thumbnails") from exc

    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    with Image.open(thumbnail_path) as source:
        content = source.convert("RGB")
    content.thumbnail((width, height), resampling)
    image = Image.new("RGB", (width, height), (12, 14, 31))
    image.paste(
        content,
        ((width - content.width) // 2, (height - content.height) // 2),
    )
    return encode_thumbnail_image_cmpr(image, width=width, height=height)


def _rgb_to_rgb565(color: tuple[int, int, int]) -> int:
    red, green, blue = color
    return ((red >> 3) << 11) | ((green >> 2) << 5) | (blue >> 3)


def _rgb565_to_rgb(value: int) -> tuple[int, int, int]:
    red5 = (value >> 11) & 0x1F
    green6 = (value >> 5) & 0x3F
    blue5 = value & 0x1F
    return (
        (red5 << 3) | (red5 >> 2),
        (green6 << 2) | (green6 >> 4),
        (blue5 << 3) | (blue5 >> 2),
    )


def _encode_thumbnail_cmpr_block(colors: list[tuple[int, int, int]]) -> bytes:
    if len(colors) != 16:
        raise ValueError("CMPR sub-blocks must contain exactly 16 pixels")

    endpoint_a = colors[0]
    endpoint_b = colors[0]
    greatest_distance = -1
    for first_index, first in enumerate(colors):
        for second in colors[first_index + 1 :]:
            distance = sum((first[channel] - second[channel]) ** 2 for channel in range(3))
            if distance > greatest_distance:
                endpoint_a = first
                endpoint_b = second
                greatest_distance = distance

    color0 = _rgb_to_rgb565(endpoint_a)
    color1 = _rgb_to_rgb565(endpoint_b)
    if color0 < color1:
        color0, color1 = color1, color0
    elif color0 == color1:
        if color0 < 0xFFFF:
            color0 += 1
        else:
            color1 -= 1

    decoded0 = _rgb565_to_rgb(color0)
    decoded1 = _rgb565_to_rgb(color1)
    # GameCube CMPR uses the console's 3/8 interpolation rather than the
    # mathematically exact DXT1 thirds used by many desktop encoders.
    palette = (
        decoded0,
        decoded1,
        tuple((decoded1[channel] * 3 + decoded0[channel] * 5) >> 3 for channel in range(3)),
        tuple((decoded0[channel] * 3 + decoded1[channel] * 5) >> 3 for channel in range(3)),
    )

    rows = bytearray()
    for row in range(4):
        packed = 0
        for column in range(4):
            color = colors[row * 4 + column]
            palette_index = min(
                range(4),
                key=lambda index: sum(
                    (color[channel] - palette[index][channel]) ** 2
                    for channel in range(3)
                ),
            )
            packed |= palette_index << (6 - column * 2)
        rows.append(packed)
    return struct.pack(">HH", color0, color1) + bytes(rows)


def encode_thumbnail_image_cmpr(image, *, width: int, height: int) -> bytes:
    if width <= 0 or height <= 0 or width % 8 != 0 or height % 8 != 0:
        raise ValueError("CMPR thumbnail dimensions must be positive multiples of 8")
    if image.size != (width, height):
        raise ValueError(
            f"CMPR source image is {image.width}x{image.height}; expected {width}x{height}"
        )

    payload = bytearray()
    pixels = image.load()
    for tile_y in range(0, height, 8):
        for tile_x in range(0, width, 8):
            for subblock_y, subblock_x in ((0, 0), (0, 4), (4, 0), (4, 4)):
                colors = [
                    pixels[tile_x + subblock_x + x, tile_y + subblock_y + y]
                    for y in range(4)
                    for x in range(4)
                ]
                payload.extend(_encode_thumbnail_cmpr_block(colors))
    return bytes(payload)


def _decode_tlut_color(value: int, tlut_format: int) -> tuple[int, int, int]:
    if tlut_format == 0:  # IA8
        intensity = value & 0xFF
        return intensity, intensity, intensity
    if tlut_format == 1:  # RGB565
        return (
            ((value >> 11) & 0x1F) * 255 // 31,
            ((value >> 5) & 0x3F) * 255 // 63,
            (value & 0x1F) * 255 // 31,
        )
    if tlut_format == 2:  # RGB5A3
        if value & 0x8000:
            return (
                ((value >> 10) & 0x1F) * 255 // 31,
                ((value >> 5) & 0x1F) * 255 // 31,
                (value & 0x1F) * 255 // 31,
            )
        return (
            ((value >> 8) & 0x0F) * 17,
            ((value >> 4) & 0x0F) * 17,
            (value & 0x0F) * 17,
        )
    raise RuntimeError(f"Unsupported native SSS TLUT format {tlut_format}")


def original_tournament_sss_images(mnslmap_path: Path) -> dict:
    """Decode the six retail selector portraits from the player’s menu archive."""
    try:
        from PIL import Image
    except Exception as exc:  # pragma: no cover - Pillow is required in project checks.
        raise RuntimeError("Pillow is required to extract native SSS thumbnails") from exc

    source = mnslmap_path.read_bytes()
    data_start = 0x20

    def unpack(fmt: str, data_offset: int) -> tuple:
        file_offset = data_start + data_offset
        size = struct.calcsize(fmt)
        if file_offset < data_start or file_offset + size > len(source):
            raise RuntimeError(
                f"Native SSS texture offset 0x{data_offset:X} is outside {mnslmap_path}"
            )
        return struct.unpack_from(fmt, source, file_offset)

    result = {}
    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    for name, (image_desc_offset, tlut_desc_offset, source_width, source_height) in (
        ORIGINAL_TOURNAMENT_SSS_TEXTURES.items()
    ):
        image_data_offset, width, height, image_format = unpack(
            ">IHHI", image_desc_offset
        )
        if (width, height, image_format) != (source_width, source_height, 9):
            raise RuntimeError(
                f"Native SSS thumbnail {name} has unexpected descriptor "
                f"{width}x{height} format {image_format}"
            )
        tlut_data_offset, tlut_format, _tlut_name, entry_count = unpack(
            ">IIIH", tlut_desc_offset
        )
        if entry_count <= 0 or entry_count > 256:
            raise RuntimeError(
                f"Native SSS thumbnail {name} has invalid TLUT size {entry_count}"
            )

        image_bytes = source[
            data_start + image_data_offset :
            data_start + image_data_offset + width * height
        ]
        palette_bytes = source[
            data_start + tlut_data_offset :
            data_start + tlut_data_offset + entry_count * 2
        ]
        if len(image_bytes) != width * height or len(palette_bytes) != entry_count * 2:
            raise RuntimeError(f"Native SSS thumbnail {name} data is truncated")
        palette = [
            _decode_tlut_color(struct.unpack_from(">H", palette_bytes, index * 2)[0], tlut_format)
            for index in range(entry_count)
        ]
        image = Image.new("RGB", (width, height))
        byte_index = 0
        for block_y in range(0, height, 4):
            for block_x in range(0, width, 8):
                for y in range(4):
                    for x in range(8):
                        palette_index = image_bytes[byte_index]
                        byte_index += 1
                        if palette_index >= entry_count:
                            raise RuntimeError(
                                f"Native SSS thumbnail {name} uses palette index "
                                f"{palette_index} beyond {entry_count} entries"
                            )
                        image.putpixel((block_x + x, block_y + y), palette[palette_index])
        image = image.resize(
            (CUSTOM_STAGE_SSS_THUMB_WIDTH, CUSTOM_STAGE_SSS_THUMB_HEIGHT),
            resampling,
        )
        result[name] = image
    return result


def extract_original_tournament_sss_thumbnails(mnslmap_path: Path) -> dict[str, bytes]:
    return {
        name: encode_thumbnail_image_cmpr(image, width=CUSTOM_STAGE_SSS_THUMB_WIDTH,
                                          height=CUSTOM_STAGE_SSS_THUMB_HEIGHT)
        for name, image in original_tournament_sss_images(mnslmap_path).items()
    }


def stage_thumbnail_manifest(stage_json: Path, stage_data: Mapping[str, object]) -> dict | None:
    thumbnail_path = resolve_stage_bundled_thumbnail_path(stage_json, stage_data)
    if thumbnail_path is None:
        return None
    payload = encode_thumbnail_cmpr(thumbnail_path)
    return thumbnail_manifest_for_payload(thumbnail_path, payload)


def thumbnail_manifest_for_payload(thumbnail_path: Path, payload: bytes) -> dict:
    return {
        "source_file": file_manifest(thumbnail_path),
        "texture": {
            "format": CUSTOM_STAGE_SSS_THUMB_FORMAT,
            "width": CUSTOM_STAGE_SSS_THUMB_WIDTH,
            "height": CUSTOM_STAGE_SSS_THUMB_HEIGHT,
            "size": len(payload),
            "sha1": hashlib.sha1(payload).hexdigest(),
        },
    }


def stage_thumbnail_payload_and_manifest(
    stage_json: Path, stage_data: Mapping[str, object]
) -> tuple[bytes | None, dict | None]:
    thumbnail_path = resolve_stage_bundled_thumbnail_path(stage_json, stage_data)
    if thumbnail_path is None:
        return None, None
    with build_artifact_cache.session() as cache:
        key = cache.stage_key({}, stage_path=stage_json, extra={
            "format": "thumbnail-v1", "image": cache.input_fingerprint(thumbnail_path),
            "width": CUSTOM_STAGE_SSS_THUMB_WIDTH, "height": CUSTOM_STAGE_SSS_THUMB_HEIGHT,
        })
        cached = cache.load("thumbnail", key)
        if cached is None:
            with cache.measure("thumbnail_compile"):
                payload = encode_thumbnail_cmpr(thumbnail_path)
                cache.store("thumbnail", key, {"texture.bin": payload})
        else:
            payload = cached[0]["texture.bin"]
        cache.check_inputs()
    return payload, thumbnail_manifest_for_payload(thumbnail_path, payload)


def attach_stage_thumbnail(
    assignment: dict, stage_json: Path, stage_data: Mapping[str, object]
) -> dict | None:
    payload, manifest = stage_thumbnail_payload_and_manifest(stage_json, stage_data)
    assignment["thumbnail"] = manifest
    if payload is None:
        assignment.pop("thumbnail_cmpr", None)
    else:
        assignment["thumbnail_cmpr"] = payload
    return manifest


def thumbnail_payload_for_assignment(assignment: Mapping[str, object]) -> bytes | None:
    payload = assignment.get("thumbnail_cmpr")
    if payload is None:
        return None
    if not isinstance(payload, (bytes, bytearray)):
        raise RuntimeError("Custom SSS thumbnail payload must be bytes")
    payload_bytes = bytes(payload)
    if len(payload_bytes) != CUSTOM_STAGE_SSS_THUMB_PAYLOAD_SIZE:
        raise RuntimeError(
            "Custom SSS thumbnail payload must be "
            f"{CUSTOM_STAGE_SSS_THUMB_PAYLOAD_SIZE} bytes, got {len(payload_bytes)}"
        )
    return payload_bytes


def thumbnail_assignment_summary(assignment: Mapping[str, object]) -> dict:
    payload = assignment.get("thumbnail_cmpr")
    return {
        "thumbnail": assignment.get("thumbnail"),
        "thumbnail_present": isinstance(payload, (bytes, bytearray)),
    }


def assignment_summary(assignment: Mapping[str, object]) -> dict:
    summary: dict = {}
    for key, value in assignment.items():
        if key == "thumbnail_cmpr" or isinstance(value, (bytes, bytearray)):
            continue
        summary[key] = str(value) if isinstance(value, Path) else value
    return finalize_build_summary(summary)


def _runtime_descriptor_filename(value: object, *, label: str) -> str:
    filename = str(value or "")
    if not filename.startswith("/") or Path(filename).name != filename[1:]:
        raise RuntimeError(f"{label} must be an ISO-root filename beginning with /")
    try:
        filename.encode("ascii")
    except UnicodeEncodeError as exc:
        raise RuntimeError(f"{label} must be ASCII") from exc
    return filename


def patch_external_stage_mxdt_adapter(
    dol_data: bytearray,
    sections: list[dict[str, int | str]],
    offsets: Mapping[str, object],
    assignments: Iterable[Mapping[str, object]],
) -> dict[str, object]:
    descriptor_assignments: list[tuple[Mapping[str, object], Mapping[str, object]]] = []
    for assignment in assignments:
        descriptor = assignment.get("runtime_descriptor")
        if descriptor is None:
            continue
        if (
            assignment.get("route_kind") != "external"
            or not isinstance(descriptor, Mapping)
            or descriptor.get("schema") != EXTERNAL_STAGE_MXDT_ADAPTER_SCHEMA
        ):
            raise RuntimeError(
                f"External stage {assignment.get('external_stage_id')} has an "
                "unsupported runtime descriptor"
            )
        source_internal_stage_id = int(descriptor["source_internal_stage_id"])
        if source_internal_stage_id < 0 or source_internal_stage_id > 0xFFFF:
            raise RuntimeError(
                f"External stage {assignment.get('external_stage_id')} source "
                "internal stage ID must fit in u16"
            )
        _runtime_descriptor_filename(
            descriptor.get("descriptor_source_filename"),
            label="External descriptor source filename",
        )
        _runtime_descriptor_filename(
            descriptor.get("source_stage_filename"),
            label="External source stage filename",
        )
        descriptor_assignments.append((assignment, descriptor))

    if not descriptor_assignments:
        return {
            "schema": EXTERNAL_STAGE_MXDT_ADAPTER_SCHEMA,
            "enabled": False,
            "assignment_count": 0,
        }
    if EXTERNAL_STAGE_MXDT_ADAPTER_SYMBOLS is None:
        raise RuntimeError(
            "Descriptor-backed external stages require the decomp MxDt adapter; "
            "its per-slot exported symbol contract is not integrated"
        )
    required_semantics = {
        "descriptor_source_filename_by_sss_slot",
        "source_internal_stage_id_by_sss_slot",
        "source_stage_filename_by_sss_slot",
    }
    if set(EXTERNAL_STAGE_MXDT_ADAPTER_SYMBOLS) != required_semantics:
        raise RuntimeError(
            "The decomp MxDt adapter symbol map is incomplete; expected "
            + ", ".join(sorted(required_semantics))
        )
    raw_symbols = offsets.get("symbols")
    if not isinstance(raw_symbols, Mapping):
        raise RuntimeError("Offsets file has no symbols for the decomp MxDt adapter")

    resolved_symbols: dict[str, dict[str, int | str]] = {}
    for semantic, symbol_name in EXTERNAL_STAGE_MXDT_ADAPTER_SYMBOLS.items():
        symbol = raw_symbols.get(symbol_name)
        if not isinstance(symbol, Mapping):
            raise RuntimeError(
                f"Offsets file is missing decomp MxDt adapter symbol {symbol_name}"
            )
        resolved_symbols[semantic] = {
            "name": symbol_name,
            "address": int(symbol["address"]),
            "size": int(symbol.get("size") or 0),
        }

    id_symbol = resolved_symbols["source_internal_stage_id_by_sss_slot"]
    if int(id_symbol["size"]) != CUSTOM_PACKAGE_ENTRY_COUNT * 2:
        raise RuntimeError(
            f"Decomp MxDt adapter symbol {id_symbol['name']} must be "
            f"{CUSTOM_PACKAGE_ENTRY_COUNT * 2} bytes"
        )
    string_strides: dict[str, int] = {}
    for semantic in (
        "descriptor_source_filename_by_sss_slot",
        "source_stage_filename_by_sss_slot",
    ):
        symbol = resolved_symbols[semantic]
        size = int(symbol["size"])
        if size <= 0 or size % CUSTOM_PACKAGE_ENTRY_COUNT != 0:
            raise RuntimeError(
                f"Decomp MxDt adapter symbol {symbol['name']} must contain "
                f"{CUSTOM_PACKAGE_ENTRY_COUNT} fixed-size strings"
            )
        string_strides[semantic] = size // CUSTOM_PACKAGE_ENTRY_COUNT

    for slot_index in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        patch_u16(
            dol_data,
            sections,
            int(id_symbol["address"]) + slot_index * 2,
            0xFFFF,
            f"MxDt source internal stage ID slot {slot_index}",
        )
        for semantic, stride in string_strides.items():
            patch_bytes(
                dol_data,
                sections,
                int(resolved_symbols[semantic]["address"]) + slot_index * stride,
                b"\x00" * stride,
                f"MxDt {semantic} slot {slot_index}",
            )

    patched: list[dict[str, object]] = []
    for assignment, descriptor in descriptor_assignments:
        slot_index = int(assignment["slot_index"])
        source_internal_stage_id = int(descriptor["source_internal_stage_id"])
        patch_u16(
            dol_data,
            sections,
            int(id_symbol["address"]) + slot_index * 2,
            source_internal_stage_id,
            f"MxDt source internal stage ID slot {slot_index}",
        )
        for semantic in string_strides:
            value = _runtime_descriptor_filename(
                descriptor[semantic.removesuffix("_by_sss_slot")],
                label=f"MxDt {semantic} slot {slot_index}",
            )
            encoded = value.encode("ascii") + b"\x00"
            stride = string_strides[semantic]
            if len(encoded) > stride:
                raise RuntimeError(
                    f"MxDt {semantic} value {value!r} exceeds {stride - 1} "
                    "characters"
                )
            patch_bytes(
                dol_data,
                sections,
                int(resolved_symbols[semantic]["address"]) + slot_index * stride,
                encoded,
                f"MxDt {semantic} slot {slot_index}",
            )
        patched.append(
            {
                "external_stage_id": str(assignment["external_stage_id"]),
                "slot_index": slot_index,
                "descriptor_source_filename": str(
                    descriptor["descriptor_source_filename"]
                ),
                "source_internal_stage_id": source_internal_stage_id,
                "source_stage_filename": str(descriptor["source_stage_filename"]),
            }
        )
    return {
        "schema": EXTERNAL_STAGE_MXDT_ADAPTER_SCHEMA,
        "enabled": True,
        "assignment_count": len(patched),
        "symbols": resolved_symbols,
        "assignments": patched,
    }


def ingame_music_availability(assignments, randomized_music_pool):
    """Expose retail music plus imported tracks explicitly packaged by this build."""
    if generate_ingame_music_catalog.OUTPUT.read_text() != generate_ingame_music_catalog.generated_source():
        raise RuntimeError("In-game music catalog is stale; run tools/generate_ingame_music_catalog.py")
    rows = generate_ingame_music_catalog.catalog_rows()
    known_ids = {row["runtime_music_id"] for row in rows}
    packaged_ids = {int(track["runtime_music_id"]) for track in randomized_music_pool}
    for assignment in assignments:
        packaged_ids.update(int(track["runtime_music_id"])
                            for track in assignment.get("music_playlist") or [])
    if packaged_ids - known_ids:
        raise RuntimeError(f"Unknown in-game music IDs: {sorted(packaged_ids - known_ids)}")
    flags = [int(row["kind"] == "native" or row["runtime_music_id"] in packaged_ids)
             for row in rows]
    return bytes(flags + [0] * (CUSTOM_STAGE_MAX_RANDOM_MUSIC_TRACKS - len(flags)))


def patch_dol_for_stage_assignments(
    dol_path: Path,
    offsets_path: Path,
    assignments: Iterable[dict],
    output_path: Path,
    *,
    autostart_single_slot: bool = False,
    apply_ucf: bool = False,
    unlock_all_characters: bool = False,
    unlock_all_trophies: bool = True,
    boot_to_vs_css: bool = False,
    disable_items: bool = False,
    disable_rumble: bool = False,
    tournament_stocks: int = 4,
    tournament_timer_minutes: int = 8,
    patch_load_id_runtime_entries: bool = True,
    include_original_tournament_stages: bool = False,
    original_sss_thumbnail_payloads: Mapping[str, bytes] | None = None,
    randomized_music_pool: Iterable[Mapping[str, object]] = (),
) -> dict:
    normalized_assignments = []
    for raw_assignment in assignments:
        assignment = dict(raw_assignment)
        assignment.update(stage_folders.for_assignment(assignment))
        slot_index = int(assignment["slot_index"])
        expected_page_index = slot_index // CUSTOM_PACKAGE_SLOT_COUNT
        expected_visible_slot_index = slot_index % CUSTOM_PACKAGE_SLOT_COUNT
        expected_display_index = (
            expected_page_index * TOTAL_SSS_SLOTS + expected_visible_slot_index
        )
        expected_indices = {
            "package_entry_index": slot_index,
            "page_index": expected_page_index,
            "visible_slot_index": expected_visible_slot_index,
            "display_index": expected_display_index,
        }
        for key, expected_value in expected_indices.items():
            if key in assignment and int(assignment[key]) != expected_value:
                raise RuntimeError(
                    f"Custom stage assignment {key} must be {expected_value} "
                    f"for slot_index {slot_index}; got {assignment[key]}"
                )
            assignment[key] = expected_value
        normalized_assignments.append(assignment)

    assignments = normalized_assignments
    # A playable retail original can share a natural load ID with any custom
    # or hidden source. Its global fallback route must remain retail; custom
    # routing is then selected exclusively through the package-entry tables.
    patch_load_id_runtime_entries = bool(patch_load_id_runtime_entries and
                                        not include_original_tournament_stages)
    catalog_ids = [stage_catalog_order_id(entry) for entry in assignments]
    if len(set(catalog_ids)) != len(catalog_ids):
        raise RuntimeError("Editable stages must have unique GRCS stage identities")
    randomized_music_pool = list(randomized_music_pool)
    music_availability = ingame_music_availability(assignments, randomized_music_pool)
    original_entries = (
        [{**entry, **stage_folders.metadata("originals")}
         for entry in ORIGINAL_TOURNAMENT_SSS_ENTRIES]
        if include_original_tournament_stages
        else []
    )
    template_sources = {}
    for assignment in assignments:
        template = assignment.get("protected_template")
        if template:
            expected_slot = hidden_template_slot(str(template))["slot_index"]
            if ((template in NEUTRAL_TEMPLATE_IDS and not include_original_tournament_stages)
                    or assignment["slot_index"] != expected_slot):
                raise RuntimeError("Protected template must use its hidden backing entry")
            if template in template_sources:
                raise RuntimeError(f"Duplicate protected template: {template}")
            if template in EXTERNAL_TEMPLATE_SOURCES:
                protected_template_slot(str(template), assignments)
            stage_catalog_identity(assignment)
            assignment["hidden_template"] = True
            template_sources[str(template)] = assignment
    for template, entry in zip(NEUTRAL_TEMPLATE_IDS, original_entries):
        if template in template_sources:
            # Preserve the prior logical ID for music and order, while the
            # original's playable route remains wholly retail.
            entry.update(stage_catalog_identity(template_sources[template]))
    skin_parents = skin_parent_entries(assignments, original_entries)
    skin_themes = {}
    for assignment in assignments:
        theme = assignment.get("skin_theme")
        if theme not in stage_skin_catalog.SKIN_THEMES or (theme and not assignment.get("skin_of")):
            raise RuntimeError("Stage skin requires a supported theme and parent")
        skin_themes[int(assignment["slot_index"])] = stage_skin_catalog.SKIN_THEMES[theme]
    all_catalog_ids = [stage_catalog_order_id(entry) for entry in assignments
                       if not assignment_is_hidden(entry)] + [stage_catalog_order_id(entry) for entry in original_entries]
    if len(set(all_catalog_ids)) != len(all_catalog_ids):
        raise RuntimeError("Stages must have unique catalog ordering identities")
    original_sss_thumbnail_payloads = dict(original_sss_thumbnail_payloads or {})
    if not assignments:
        raise RuntimeError("At least one custom stage assignment is required")
    slot_indices = [int(assignment["slot_index"]) for assignment in assignments]
    if len(set(slot_indices)) != len(slot_indices):
        raise RuntimeError("Custom stage assignments must use unique package entries")
    original_package_entries = {int(entry["slot_index"]) for entry in original_entries}
    overlapping_entries = original_package_entries.intersection(slot_indices)
    if overlapping_entries:
        raise RuntimeError(
            "Custom stage assignments overlap reserved original tournament "
            f"package entry {min(overlapping_entries)}"
        )
    invalid_slot_indices = [
        slot_index
        for slot_index in slot_indices
        if slot_index < 0 or slot_index >= CUSTOM_PACKAGE_ENTRY_COUNT
    ]
    if invalid_slot_indices:
        raise RuntimeError(
            f"Custom stage assignment slot_index must be 0..{CUSTOM_PACKAGE_ENTRY_COUNT - 1}; "
            f"got {invalid_slot_indices[0]}"
        )
    load_ids = [int(assignment["load_id"]) for assignment in assignments]
    invalid_load_ids = [
        load_id
        for load_id in load_ids
        if load_id < 0 or load_id >= CUSTOM_LOADER_OVERRIDE_COUNT
    ]
    if invalid_load_ids:
        raise RuntimeError(
            f"Custom stage assignment load_id must be 0..{CUSTOM_LOADER_OVERRIDE_COUNT - 1}; "
            f"got {invalid_load_ids[0]}"
        )
    if tournament_stocks < 1 or tournament_stocks > 99:
        raise RuntimeError("Tournament stock count must be 1..99")
    if tournament_timer_minutes < 1 or tournament_timer_minutes > 99:
        raise RuntimeError("Tournament timer minutes must be 1..99")
    if len(randomized_music_pool) > CUSTOM_STAGE_MAX_RANDOM_MUSIC_TRACKS:
        raise RuntimeError(
            f"Randomized music pool has {len(randomized_music_pool)} tracks; "
            f"maximum is {CUSTOM_STAGE_MAX_RANDOM_MUSIC_TRACKS}"
        )

    offsets = load_offsets(offsets_path)
    for table_name, expected_bytes in (
        ("grExternalStageVanillaAddressByIndex", EXTERNAL_STAGE_ADDRESS_REMAP_MAX * 4),
        ("grExternalStageAddressDeltaIndexByIndex", EXTERNAL_STAGE_ADDRESS_REMAP_MAX),
        ("grExternalStageAddressDeltaByIndex", EXTERNAL_STAGE_ADDRESS_DELTA_MAX * 4),
    ):
        table_bytes = offsets["symbols"][table_name].get("size")
        if table_bytes != expected_bytes:
            raise RuntimeError(
                f"Imported-stage relocation table {table_name} has an incompatible exported size: "
                f"expected {expected_bytes} bytes, got {table_bytes}; "
                "rebuild Melee source and its matching offsets before building the ISO"
            )
    dol_data = bytearray(dol_path.read_bytes())
    sections = parse_dol_header(dol_data)
    external_stage_mxdt_adapter = patch_external_stage_mxdt_adapter(
        dol_data,
        sections,
        offsets,
        assignments,
    )

    old_pupupu_motion_callbacks_patched = False
    old_pupupu_motion_callback_patch = None
    if any(
        int(assignment["physical_stage_id"]) == OLDPUPUPU_INTERNAL_STAGE_ID
        and assignment.get("motion_platforms")
        for assignment in assignments
    ):
        old_pupupu_table_addr = symbol_address(offsets, "grOp_803E6688")
        map8_callbacks = (
            old_pupupu_table_addr
            + OLDPUPUPU_APPEND_OVERLAY_MAP_ID * STAGE_CALLBACKS_ENTRY_SIZE
        )
        init_addr = symbol_address(offsets, "Stage_OldPupupuCustomMotionInit")
        proc_addr = symbol_address(offsets, "Stage_OldPupupuCustomMotionProc")
        patch_u32(
            dol_data,
            sections,
            map8_callbacks + STAGE_CALLBACK_INIT_OFFSET,
            init_addr,
            "Old Dream Land custom motion init callback",
        )
        patch_u32(
            dol_data,
            sections,
            map8_callbacks + STAGE_CALLBACK_PROC_OFFSET,
            proc_addr,
            "Old Dream Land custom motion proc callback",
        )
        old_pupupu_motion_callbacks_patched = True
        old_pupupu_motion_callback_patch = {
            "table_symbol": "grOp_803E6688",
            "table_address": old_pupupu_table_addr,
            "map_id": OLDPUPUPU_APPEND_OVERLAY_MAP_ID,
            "entry_address": map8_callbacks,
            "init_address": init_addr,
            "proc_address": proc_addr,
        }

    base_override_addr = symbol_address(offsets, "grCustomStageBaseOverrideBySlot")
    for load_id in range(CUSTOM_LOADER_OVERRIDE_COUNT):
        patch_u8(dol_data, sections, base_override_addr + load_id, 0, f"base override {load_id}")

    physical_override_addr = symbol_address(offsets, "grCustomStagePhysicalOverrideByLoadId")
    for load_id in range(CUSTOM_LOADER_OVERRIDE_COUNT):
        patch_u8(
            dol_data,
            sections,
            physical_override_addr + load_id,
            0,
            f"physical override {load_id}",
        )

    sss_base_override_addr = symbol_address(offsets, "grCustomStageBaseOverrideBySssSlot")
    sss_physical_override_addr = symbol_address(
        offsets, "grCustomStagePhysicalOverrideBySssSlot"
    )
    for slot_index in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        patch_u8(
            dol_data,
            sections,
            sss_base_override_addr + slot_index,
            0,
            f"SSS slot base override {slot_index}",
        )
        patch_u8(
            dol_data,
            sections,
            sss_physical_override_addr + slot_index,
            0,
            f"SSS slot physical override {slot_index}",
        )

    patched_assignments: list[dict] = []
    for assignment in assignments:
        slot_index = int(assignment["slot_index"])
        runtime_stage_id = int(assignment["runtime_stage_id"])
        physical_stage_id = int(assignment["physical_stage_id"])
        override_value = runtime_stage_id if runtime_stage_id != physical_stage_id else 0
        if patch_load_id_runtime_entries:
            patch_u8(
                dol_data,
                sections,
                base_override_addr + int(assignment["load_id"]),
                override_value,
                f"stage base override {assignment['load_id']}",
            )
            patch_u8(
                dol_data,
                sections,
                physical_override_addr + int(assignment["load_id"]),
                physical_stage_id,
                f"stage physical override {assignment['load_id']}",
            )
        patch_u8(
            dol_data,
            sections,
            sss_base_override_addr + slot_index,
            override_value,
            f"SSS slot base override {slot_index}",
        )
        patch_u8(
            dol_data,
            sections,
            sss_physical_override_addr + slot_index,
            physical_stage_id,
            f"SSS slot physical override {slot_index}",
        )
        patched_assignments.append(
            {
                "load_id": assignment["load_id"],
                "custom_dat_path": assignment["custom_dat_path"],
                "package_entry_index": assignment["slot_index"],
                "page_index": assignment["page_index"],
                "visible_slot": assignment["visible_slot_index"],
                "display_index": assignment["display_index"],
                "runtime_stage_id": runtime_stage_id,
                "physical_stage_id": physical_stage_id,
                "base_override": override_value if patch_load_id_runtime_entries else 0,
                "physical_override": (
                    physical_stage_id if patch_load_id_runtime_entries else 0
                ),
                "sss_base_override": override_value,
                "sss_physical_override": physical_stage_id,
                "meta_stage_index": assignment.get("package_index", CUSTOM_STAGE_NO_META_STAGE_INDEX),
                "route_kind": assignment.get("route_kind", "custom"),
                "external_stage_id": assignment.get("external_stage_id"),
                "hidden_skin": bool(assignment.get("hidden_skin")),
                "skin_of": assignment.get("skin_of"),
                "skin_theme": assignment.get("skin_theme"),
                "skin_parent_entry": skin_parents.get(slot_index),
                "external_kind": int(assignment.get("external_kind", 0)),
                "runtime_descriptor": assignment.get("runtime_descriptor"),
                "load_id_runtime_entries": patch_load_id_runtime_entries,
                "motion_platforms": list(assignment.get("motion_platforms") or []),
                "music_playlist": list(assignment.get("music_playlist") or []),
                **thumbnail_assignment_summary(assignment),
            }
        )

    custom_paths_addr = symbol_address(offsets, "grCustomStageDatPathByLoadId")
    sss_custom_paths_addr = symbol_address(offsets, "grCustomStageDatPathBySssSlot")
    for load_id in range(CUSTOM_LOADER_OVERRIDE_COUNT):
        file_offset = require_ram_to_file(
            sections,
            custom_paths_addr + load_id * CUSTOM_STAGE_PATH_LENGTH,
            f"custom DAT path {load_id}",
        )
        dol_data[file_offset : file_offset + CUSTOM_STAGE_PATH_LENGTH] = b"\x00" * CUSTOM_STAGE_PATH_LENGTH

    for slot_index in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        file_offset = require_ram_to_file(
            sections,
            sss_custom_paths_addr + slot_index * CUSTOM_STAGE_PATH_LENGTH,
            f"SSS slot custom DAT path {slot_index}",
        )
        dol_data[file_offset : file_offset + CUSTOM_STAGE_PATH_LENGTH] = (
            b"\x00" * CUSTOM_STAGE_PATH_LENGTH
        )

    for assignment in assignments:
        slot_index = int(assignment["slot_index"])
        encoded_path = assignment["custom_dat_path"].encode("ascii") + b"\x00"
        if len(encoded_path) > CUSTOM_STAGE_PATH_LENGTH:
            raise RuntimeError(
                f"Custom stage path {assignment['custom_dat_path']} exceeds "
                f"{CUSTOM_STAGE_PATH_LENGTH - 1} characters"
            )
        if patch_load_id_runtime_entries:
            active_path_offset = require_ram_to_file(
                sections,
                custom_paths_addr + int(assignment["load_id"]) * CUSTOM_STAGE_PATH_LENGTH,
                f"custom DAT path {assignment['load_id']}",
            )
            dol_data[active_path_offset : active_path_offset + len(encoded_path)] = encoded_path
        sss_active_path_offset = require_ram_to_file(
            sections,
            sss_custom_paths_addr + slot_index * CUSTOM_STAGE_PATH_LENGTH,
            f"SSS slot custom DAT path {slot_index}",
        )
        dol_data[sss_active_path_offset : sss_active_path_offset + len(encoded_path)] = (
            encoded_path
        )

    sss_table_addr = symbol_address(offsets, "mnStageSel_803F06D0")
    sss_entry_size = 0x1C
    sss_preview_id_offset = 0x09
    sss_random_bit_offset = 0x0A
    sss_load_id_offset = 0x0B
    for assignment in assignments:
        visible_slot_index = int(assignment["visible_slot_index"])
        patch_u8(
            dol_data,
            sections,
            sss_table_addr
            + visible_slot_index * sss_entry_size
            + sss_random_bit_offset,
            visible_slot_index,
            f"SSS random bit slot {visible_slot_index}",
        )
        patch_u8(
            dol_data,
            sections,
            sss_table_addr
            + visible_slot_index * sss_entry_size
            + sss_load_id_offset,
            int(assignment["load_id"]),
            f"SSS load ID slot {visible_slot_index}",
        )

    for entry in original_entries:
        slot_index = int(entry["slot_index"])
        patch_u8(
            dol_data,
            sections,
            sss_table_addr + slot_index * sss_entry_size + sss_preview_id_offset,
            int(entry["preview_id"]),
            f"original SSS preview ID slot {slot_index}",
        )
        patch_u8(
            dol_data,
            sections,
            sss_table_addr + slot_index * sss_entry_size + sss_random_bit_offset,
            slot_index,
            f"original SSS random bit slot {slot_index}",
        )
        patch_u8(
            dol_data,
            sections,
            sss_table_addr + slot_index * sss_entry_size + sss_load_id_offset,
            int(entry["load_id"]),
            f"original SSS load ID slot {slot_index}",
        )

    visible_addr = symbol_address(offsets, "grCustomStageSssVisibleBySlot")
    visible_display_entries = {
        *(int(assignment["display_index"]) for assignment in assignments
          if not assignment_is_hidden(assignment)),
        *(int(entry["slot_index"]) for entry in original_entries),
        *(
            page_index * TOTAL_SSS_SLOTS + (TOTAL_SSS_SLOTS - 1)
            for page_index in range(CUSTOM_PACKAGE_PAGE_COUNT)
        ),
    }
    for display_index in range(CUSTOM_STAGE_SSS_DISPLAY_ENTRY_COUNT):
        patch_u8(
            dol_data,
            sections,
            visible_addr + display_index,
            0x02 if display_index in visible_display_entries else 0x00,
            f"SSS visibility display entry {display_index}",
        )

    route_kind_addr = symbol_address(offsets, "grCustomStageSssRouteKindBySlot")
    custom_display_entries = {
        int(assignment["display_index"])
        for assignment in assignments
        if assignment.get("route_kind", "custom") == "custom"
    }
    external_display_entries = {
        int(assignment["display_index"])
        for assignment in assignments
        if assignment.get("route_kind") == "external"
    }
    original_display_entries = {int(entry["slot_index"]) for entry in original_entries}
    for display_index in range(CUSTOM_STAGE_SSS_DISPLAY_ENTRY_COUNT):
        route_kind = 0
        if display_index in custom_display_entries:
            route_kind = 1
        elif display_index in external_display_entries:
            route_kind = 4
        elif display_index in original_display_entries:
            route_kind = 2
        elif display_index % TOTAL_SSS_SLOTS == TOTAL_SSS_SLOTS - 1:
            route_kind = 3
        patch_u8(
            dol_data,
            sections,
            route_kind_addr + display_index,
            route_kind,
            f"SSS route kind display entry {display_index}",
        )

    meta_stage_index_addr = symbol_address(offsets, "grCustomStageMetaStageIndexBySssSlot")
    meta_stage_indices = {
        int(assignment["slot_index"]): int(assignment["package_index"])
        for assignment in assignments
        if assignment.get("route_kind", "custom") == "custom"
        and "package_index" in assignment
    }
    for slot_index in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        patch_u16(
            dol_data,
            sections,
            meta_stage_index_addr + slot_index * 2,
            meta_stage_indices.get(slot_index, CUSTOM_STAGE_NO_META_STAGE_INDEX),
            f"SSS meta-stage index slot {slot_index}",
        )

    catalog_by_entry = {
        int(assignment["slot_index"]): (
            stage_catalog_identity(assignment) if "stage_id" in assignment
            else {"stage_id": stage_catalog_order_id(assignment)})
        for assignment in [*assignments, *original_entries]
    }
    for template in template_sources:
        if template in EXTERNAL_TEMPLATE_SOURCES:
            original = protected_template_slot(template, assignments)
            # Preserve the original's external order/music identity and native
            # gameplay route. The hidden asset supplies the copied GRCS identity.
            catalog_by_entry[int(original["slot_index"])]["protected_template"] = template
    template_addr = symbol_address(offsets, "grCustomStageSssTemplateByPackageEntry")
    folder_addr = symbol_address(offsets, "grCustomStageSssFolderByPackageEntry")
    folders_by_entry = {entry["slot_index"]: entry["folder_index"]
                        for entry in [*assignments, *original_entries]}
    duplicate_addr = symbol_address(offsets, "grCustomStageSssDuplicateAssetByPackageEntry")
    skin_parent_addr = symbol_address(offsets, "grCustomStageSkinParentByPackageEntry")
    skin_index_addr = symbol_address(offsets, "grCustomStageSssSkinIndexByAsset")
    skin_theme_addr = symbol_address(offsets, "grCustomStageSkinThemeByPackageEntry")
    skin_random_addr = symbol_address(offsets, "grCustomStageSkinRandomKeyByPackageEntry")
    skin_random_keys = stage_skin_random_keys(
        {entry: int(identity["stage_id"]) for entry, identity in catalog_by_entry.items()}, skin_parents)
    duplicate_sources = {
        protected_template_slot(template, assignments)["slot_index"]: source["slot_index"]
        for template, source in template_sources.items() if template != "pokemon_stadium"
    }
    identity_addr = symbol_address(offsets, "grCustomStageSssStageIdByPackageEntry")
    version_addr = symbol_address(offsets, "grCustomStageSssPackageVersionByPackageEntry")
    digest_addr = symbol_address(offsets, "grCustomStageSssPackageSha1ByPackageEntry")
    for entry in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        identity = catalog_by_entry.get(entry, {})
        patch_u8(dol_data, sections, folder_addr + entry,
                 folders_by_entry.get(entry, 0xFF), "catalog source folder")
        patch_u8(dol_data, sections, template_addr + entry,
                 int(bool(identity.get("protected_template"))), "catalog template")
        patch_u16(dol_data, sections, duplicate_addr + entry * 2,
                  duplicate_sources.get(entry, 0xFFFF), "catalog duplicate source")
        patch_u16(dol_data, sections, skin_parent_addr + entry * 2,
                  skin_parents.get(entry, 0xFFFF), "catalog skin parent")
        patch_u8(dol_data, sections, skin_index_addr + entry, 0xFF, "catalog initial random skin")
        patch_u32(dol_data, sections, skin_random_addr + entry * 4,
                  skin_random_keys.get(entry, 0), "catalog skin random preference")
        patch_u8(dol_data, sections, skin_theme_addr + entry, skin_themes.get(entry, 0), "catalog skin theme")
        patch_u32(dol_data, sections, identity_addr + entry * 4,
                  int(identity.get("stage_id", 0)), "catalog stage identity")
        patch_u16(dol_data, sections, version_addr + entry * 2,
                  int(identity.get("package_version", 0)), "catalog package version")
        digest = bytes.fromhex(identity.get("package_sha1", "00" * 20))
        for byte_index, value in enumerate(digest):
            patch_u8(dol_data, sections, digest_addr + entry * 20 + byte_index,
                     value, "catalog package digest")

    external_kind_addr = symbol_address(
        offsets, "grCustomStageExternalKindBySssSlot"
    )
    external_kind_by_slot = {
        int(assignment["slot_index"]): int(assignment.get("external_kind", 0))
        for assignment in assignments
        if assignment.get("route_kind") == "external"
    }
    for slot_index in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        patch_u8(
            dol_data,
            sections,
            external_kind_addr + slot_index,
            external_kind_by_slot.get(slot_index, 0),
            f"SSS external stage kind slot {slot_index}",
        )

    music_count_addr = symbol_address(
        offsets, "grCustomStageMusicCountBySssSlot"
    )
    music_id_addr = symbol_address(offsets, "grCustomStageMusicIdBySssSlot")
    music_weight_addr = symbol_address(
        offsets, "grCustomStageMusicWeightBySssSlot"
    )
    load_id_by_package_entry_addr = symbol_address(
        offsets, "grCustomStageLoadIdByPackageEntry"
    )
    random_enabled_addr = symbol_address(
        offsets, "grCustomStageRandomEnabledByPackageEntry"
    )
    random_ready_addr = symbol_address(
        offsets, "grCustomStageRandomReadyByPackageEntry"
    )
    load_id_by_package_entry = {
        int(assignment["slot_index"]): int(assignment["load_id"])
        for assignment in assignments
    }
    load_id_by_package_entry.update(
        {int(entry["slot_index"]): int(entry["load_id"]) for entry in original_entries}
    )
    visible_package_entries = {int(entry["slot_index"]) for entry in [*assignments, *original_entries]
                               if not assignment_is_hidden(entry)}
    for slot_index in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        is_visible = slot_index in visible_package_entries
        patch_u8(
            dol_data,
            sections,
            load_id_by_package_entry_addr + slot_index,
            load_id_by_package_entry.get(slot_index, 0xFF),
            f"load ID package entry {slot_index}",
        )
        patch_u8(
            dol_data,
            sections,
            random_enabled_addr + slot_index,
            1 if is_visible else 0,
            f"random enabled package entry {slot_index}",
        )
        patch_u8(
            dol_data,
            sections,
            random_ready_addr + slot_index,
            0,
            f"random ready package entry {slot_index}",
        )
    used_pages = {
        *(int(assignment["page_index"]) for assignment in assignments
          if not assignment_is_hidden(assignment)),
        *(0 for _entry in original_entries),
    }
    page_count = max(used_pages, default=0) + 1
    patch_u8(
        dol_data,
        sections,
        symbol_address(offsets, "grCustomStageSssPageCount"),
        page_count,
        "SSS page count",
    )

    for slot_index in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        patch_u8(
            dol_data,
            sections,
            music_count_addr + slot_index,
            0,
            f"music playlist count slot {slot_index}",
        )
        for music_index in range(CUSTOM_STAGE_MAX_MUSIC_TRACKS):
            flat = slot_index * CUSTOM_STAGE_MAX_MUSIC_TRACKS + music_index
            patch_u16(
                dol_data,
                sections,
                music_id_addr + flat * 2,
                0xFFFF,
                f"music ID slot {slot_index} entry {music_index}",
            )
            patch_u16(
                dol_data,
                sections,
                music_weight_addr + flat * 2,
                0,
                f"music weight slot {slot_index} entry {music_index}",
            )
    for assignment in assignments:
        slot_index = int(assignment["slot_index"])
        playlist = list(assignment.get("music_playlist") or [])
        if len(playlist) > CUSTOM_STAGE_MAX_MUSIC_TRACKS:
            raise RuntimeError(
                f"SSS slot {slot_index} has {len(playlist)} music tracks; "
                f"maximum is {CUSTOM_STAGE_MAX_MUSIC_TRACKS}"
            )
        patch_u8(
            dol_data,
            sections,
            music_count_addr + slot_index,
            len(playlist),
            f"music playlist count slot {slot_index}",
        )
        for music_index, playlist_entry in enumerate(playlist):
            flat = slot_index * CUSTOM_STAGE_MAX_MUSIC_TRACKS + music_index
            patch_u16(
                dol_data,
                sections,
                music_id_addr + flat * 2,
                int(playlist_entry["runtime_music_id"]),
                f"music ID slot {slot_index} entry {music_index}",
            )
            patch_u16(
                dol_data,
                sections,
                music_weight_addr + flat * 2,
                int(playlist_entry["weight"]),
                f"music weight slot {slot_index} entry {music_index}",
            )

    random_music_count_addr = symbol_address(
        offsets, "grCustomStageRandomMusicCount"
    )
    music_availability_addr = symbol_address(offsets, "grCustomMusicTrackAvailable")
    for music_index, available in enumerate(music_availability):
        patch_u8(dol_data, sections, music_availability_addr + music_index,
                 available, f"in-game music availability {music_index}")
    random_music_ids_addr = symbol_address(
        offsets, "grCustomStageRandomMusicIds"
    )
    patch_u8(
        dol_data,
        sections,
        random_music_count_addr,
        len(randomized_music_pool),
        "randomized stage music pool count",
    )
    for music_index in range(CUSTOM_STAGE_MAX_RANDOM_MUSIC_TRACKS):
        music_id = 0xFFFF
        if music_index < len(randomized_music_pool):
            music_id = int(
                randomized_music_pool[music_index]["runtime_music_id"]
            )
        patch_u16(
            dol_data,
            sections,
            random_music_ids_addr + music_index * 2,
            music_id,
            f"randomized stage music ID {music_index}",
        )

    external_address_remap = external_stage_address_remap_entries(
        offsets, assignments
    )
    external_remap_count_addr = symbol_address(
        offsets, "grExternalStageAddressRemapCount"
    )
    external_delta_count_addr = symbol_address(
        offsets, "grExternalStageAddressDeltaCount"
    )
    external_vanilla_address_addr = symbol_address(
        offsets, "grExternalStageVanillaAddressByIndex"
    )
    external_delta_index_addr = symbol_address(
        offsets, "grExternalStageAddressDeltaIndexByIndex"
    )
    external_delta_addr = symbol_address(
        offsets, "grExternalStageAddressDeltaByIndex"
    )
    external_address_deltas = sorted(
        {
            int(entry["runtime_address"]) - int(entry["vanilla_address"])
            for entry in external_address_remap
        }
    )
    if len(external_address_deltas) > EXTERNAL_STAGE_ADDRESS_DELTA_MAX:
        raise RuntimeError(
            "Imported stages require "
            f"{len(external_address_deltas)} address relocation deltas; "
            f"runtime capacity is {EXTERNAL_STAGE_ADDRESS_DELTA_MAX}"
        )
    external_delta_index = {
        delta: index for index, delta in enumerate(external_address_deltas)
    }
    patch_u16(
        dol_data,
        sections,
        external_remap_count_addr,
        len(external_address_remap),
        "external stage address remap count",
    )
    patch_u8(
        dol_data,
        sections,
        external_delta_count_addr,
        len(external_address_deltas),
        "external stage address delta count",
    )
    for index in range(EXTERNAL_STAGE_ADDRESS_REMAP_MAX):
        vanilla_address = 0
        delta_index = 0xFF
        if index < len(external_address_remap):
            vanilla_address = int(
                external_address_remap[index]["vanilla_address"]
            )
            delta = (
                int(external_address_remap[index]["runtime_address"])
                - vanilla_address
            )
            delta_index = external_delta_index[delta]
        patch_u32(
            dol_data,
            sections,
            external_vanilla_address_addr + index * 4,
            vanilla_address,
            f"external stage vanilla address {index}",
        )
        patch_u8(
            dol_data,
            sections,
            external_delta_index_addr + index,
            delta_index,
            f"external stage address delta index {index}",
        )
    for index in range(EXTERNAL_STAGE_ADDRESS_DELTA_MAX):
        delta = external_address_deltas[index] if index < len(external_address_deltas) else 0
        patch_u32(
            dol_data,
            sections,
            external_delta_addr + index * 4,
            delta & 0xFFFFFFFF,
            f"external stage address delta {index}",
        )

    color_addr = symbol_address(offsets, "grCustomStageSssIconColorBySlot")
    style_addr = symbol_address(offsets, "grCustomStageSssIconStyleBySlot")
    name_addr = symbol_address(offsets, "grCustomStageSssNameBySlot")
    icon_addr = symbol_address(offsets, "grCustomStageSssIconBySlot")
    for display_index in range(CUSTOM_STAGE_SSS_DISPLAY_ENTRY_COUNT):
        patch_bytes(
            dol_data,
            sections,
            color_addr + display_index * CUSTOM_STAGE_SSS_ICON_COLOR_LENGTH,
            b"\x00" * CUSTOM_STAGE_SSS_ICON_COLOR_LENGTH,
            f"SSS icon color display entry {display_index}",
        )
        patch_u8(
            dol_data,
            sections,
            style_addr + display_index,
            0,
            f"SSS icon style display entry {display_index}",
        )
        patch_bytes(
            dol_data,
            sections,
            name_addr + display_index * CUSTOM_STAGE_SSS_NAME_LENGTH,
            b"\x00" * CUSTOM_STAGE_SSS_NAME_LENGTH,
            f"SSS name display entry {display_index}",
        )
        patch_bytes(
            dol_data,
            sections,
            icon_addr + display_index * CUSTOM_STAGE_SSS_ICON_LENGTH,
            b"\x00" * CUSTOM_STAGE_SSS_ICON_LENGTH,
            f"SSS icon display entry {display_index}",
        )

    for entry in original_entries:
        slot_index = int(entry["slot_index"])
        patch_bytes(
            dol_data,
            sections,
            name_addr + slot_index * CUSTOM_STAGE_SSS_NAME_LENGTH,
            encode_fixed_ascii(
                str(entry["name"]), CUSTOM_STAGE_SSS_NAME_LENGTH, "Original Stage"
            ),
            f"original SSS name slot {slot_index}",
        )

    for assignment in assignments:
        slot_index = int(assignment["slot_index"])
        display_index = int(assignment["display_index"])
        menu_icon = str(assignment.get("menu_icon") or "")
        menu_name = str(assignment.get("menu_name") or "")
        if not menu_icon or not menu_name:
            menu_icon, menu_name = compact_stage_menu_label(
                str(assignment.get("stage_name") or "Custom Stage"),
                str(assignment.get("stage_slug") or ""),
            )
        menu_color = assignment.get("menu_color")
        if menu_color is None:
            menu_color = stage_menu_color(
                str(assignment.get("stage_name") or "Custom Stage"),
                str(assignment.get("stage_slug") or ""),
                int(assignment.get("package_index", slot_index)),
            )
        if len(menu_color) != CUSTOM_STAGE_SSS_ICON_COLOR_LENGTH:
            raise RuntimeError(f"SSS custom icon color for slot {slot_index} must be RGBA")
        menu_style = int(
            assignment.get(
                "menu_style",
                stage_menu_style(
                    str(assignment.get("stage_name") or "Custom Stage"),
                    str(assignment.get("stage_slug") or ""),
                    int(assignment.get("package_index", slot_index)),
                ),
            )
        )
        patch_bytes(
            dol_data,
            sections,
            color_addr + display_index * CUSTOM_STAGE_SSS_ICON_COLOR_LENGTH,
            bytes(int(channel) & 0xFF for channel in menu_color),
            f"SSS custom icon color slot {slot_index}",
        )
        patch_u8(
            dol_data,
            sections,
            style_addr + display_index,
            menu_style,
            f"SSS custom icon style slot {slot_index}",
        )
        patch_bytes(
            dol_data,
            sections,
            icon_addr + display_index * CUSTOM_STAGE_SSS_ICON_LENGTH,
            encode_fixed_ascii(menu_icon, CUSTOM_STAGE_SSS_ICON_LENGTH, "CUSTOM"),
            f"SSS custom icon slot {slot_index}",
        )
        patch_bytes(
            dol_data,
            sections,
            name_addr + display_index * CUSTOM_STAGE_SSS_NAME_LENGTH,
            encode_fixed_ascii(menu_name, CUSTOM_STAGE_SSS_NAME_LENGTH, "Custom Stage"),
            f"SSS custom name slot {slot_index}",
        )

    thumbnail_present_addr = symbol_address(offsets, "grCustomStageSssThumbnailPresentBySlot")
    thumbnail_cmpr_addr = symbol_address(offsets, "grCustomStageSssThumbnailCmprBySlot")
    empty_thumbnail = b"\x00" * CUSTOM_STAGE_SSS_THUMB_PAYLOAD_SIZE
    for display_index in range(CUSTOM_STAGE_SSS_DISPLAY_ENTRY_COUNT):
        patch_u8(
            dol_data,
            sections,
            thumbnail_present_addr + display_index,
            0,
            f"SSS thumbnail present display entry {display_index}",
        )
        patch_bytes(
            dol_data,
            sections,
            thumbnail_cmpr_addr
            + display_index * CUSTOM_STAGE_SSS_THUMB_PAYLOAD_SIZE,
            empty_thumbnail,
            f"SSS thumbnail CMPR display entry {display_index}",
        )

    for assignment in assignments:
        slot_index = int(assignment["slot_index"])
        display_index = int(assignment["display_index"])
        thumbnail_payload = thumbnail_payload_for_assignment(assignment)
        if thumbnail_payload is None:
            continue
        patch_u8(
            dol_data,
            sections,
            thumbnail_present_addr + display_index,
            1,
            f"SSS thumbnail present slot {slot_index}",
        )
        patch_bytes(
            dol_data,
            sections,
            thumbnail_cmpr_addr
            + display_index * CUSTOM_STAGE_SSS_THUMB_PAYLOAD_SIZE,
            thumbnail_payload,
            f"SSS thumbnail CMPR slot {slot_index}",
        )

    for entry in original_entries:
        slot_index = int(entry["slot_index"])
        thumbnail_payload = original_sss_thumbnail_payloads.get(str(entry["name"]))
        if thumbnail_payload is None:
            continue
        thumbnail_payload = thumbnail_payload_for_assignment(
            {"thumbnail_cmpr": thumbnail_payload}
        )
        patch_u8(
            dol_data,
            sections,
            thumbnail_present_addr + slot_index,
            1,
            f"original SSS thumbnail present slot {slot_index}",
        )
        patch_bytes(
            dol_data,
            sections,
            thumbnail_cmpr_addr + slot_index * CUSTOM_STAGE_SSS_THUMB_PAYLOAD_SIZE,
            thumbnail_payload,
            f"original SSS thumbnail CMPR slot {slot_index}",
        )
        entry["thumbnail_present"] = True
        entry["thumbnail_sha1"] = hashlib.sha1(thumbnail_payload).hexdigest()

    autostart_enabled = autostart_single_slot and len(assignments) == 1
    preview_flags_addr = symbol_address(offsets, "grCustomStagePreviewFlags")
    for index in range(4):
        patch_u8(
            dol_data,
            sections,
            preview_flags_addr + index,
            0x01 if autostart_enabled and index == 0 else 0x00,
            f"preview flag {index}",
        )

    autostart_addr = symbol_address(offsets, "grCustomStageAutoStartSingleSlot")
    patch_u8(
        dol_data,
        sections,
        autostart_addr + 0,
        0x01 if autostart_enabled else 0x00,
        "single-slot autostart flag",
    )
    patch_u8(
        dol_data,
        sections,
        autostart_addr + 1,
        0xB9 if autostart_enabled else 0xFF,
        "single-slot memcard-bypass guard",
    )

    apply_ucf_addr = symbol_address(offsets, "grCustomStageApplyUcf")
    unlock_all_addr = symbol_address(offsets, "grCustomStageUnlockAllCharacters")
    unlock_trophies_addr = symbol_address(offsets, "grCustomStageUnlockAllTrophies")
    boot_to_vs_css_addr = symbol_address(offsets, "grCustomStageBootToVsCss")
    disable_items_addr = symbol_address(offsets, "grCustomStageDisableItems")
    disable_rumble_addr = symbol_address(offsets, "grCustomStageDisableRumble")
    tournament_stocks_addr = symbol_address(offsets, "grCustomStageTournamentStockCount")
    tournament_timer_addr = symbol_address(offsets, "grCustomStageTournamentTimerMinutes")
    patch_u8(
        dol_data,
        sections,
        apply_ucf_addr,
        0x01 if apply_ucf else 0x00,
        "UCF runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        unlock_all_addr,
        0x01 if unlock_all_characters else 0x00,
        "unlock all characters runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        unlock_trophies_addr,
        0x01 if unlock_all_trophies else 0x00,
        "unlock all trophies runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        boot_to_vs_css_addr,
        0x01 if boot_to_vs_css else 0x00,
        "boot to VS CSS runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        disable_items_addr,
        0x01 if disable_items else 0x00,
        "disable items runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        disable_rumble_addr,
        0x01 if disable_rumble else 0x00,
        "disable rumble runtime flag",
    )
    patch_u8(
        dol_data,
        sections,
        tournament_stocks_addr,
        tournament_stocks,
        "tournament stock-count runtime setting",
    )
    patch_u8(
        dol_data,
        sections,
        tournament_timer_addr,
        tournament_timer_minutes,
        "tournament timer-minutes runtime setting",
    )

    motion_count_addr = symbol_address(offsets, "grCustomStageMotionCountBySssSlot")
    motion_child_addr = symbol_address(offsets, "grCustomStageMotionChildBySssSlot")
    motion_joint_addr = symbol_address(offsets, "grCustomStageMotionJointBySssSlot")
    motion_period_addr = symbol_address(offsets, "grCustomStageMotionPeriodBySssSlot")
    motion_phase_addr = symbol_address(offsets, "grCustomStageMotionPhaseBySssSlot")
    motion_start_x_addr = symbol_address(offsets, "grCustomStageMotionStartXBySssSlot")
    motion_start_y_addr = symbol_address(offsets, "grCustomStageMotionStartYBySssSlot")
    motion_end_x_addr = symbol_address(offsets, "grCustomStageMotionEndXBySssSlot")
    motion_end_y_addr = symbol_address(offsets, "grCustomStageMotionEndYBySssSlot")
    motion_point_count_addr = symbol_address(offsets, "grCustomStageMotionPointCountBySssSlot")
    motion_point_x_addr = symbol_address(offsets, "grCustomStageMotionPointXBySssSlot")
    motion_point_y_addr = symbol_address(offsets, "grCustomStageMotionPointYBySssSlot")
    for slot_index in range(CUSTOM_PACKAGE_ENTRY_COUNT):
        patch_u8(
            dol_data,
            sections,
            motion_count_addr + slot_index,
            0,
            f"motion count slot {slot_index}",
        )
        for motion_index in range(CUSTOM_STAGE_MAX_MOTION_PLATFORMS):
            flat = slot_index * CUSTOM_STAGE_MAX_MOTION_PLATFORMS + motion_index
            patch_u8(dol_data, sections, motion_child_addr + flat, 0, f"motion child {flat}")
            patch_u8(dol_data, sections, motion_joint_addr + flat, 0, f"motion joint {flat}")
            patch_u16(
                dol_data,
                sections,
                motion_period_addr + flat * 2,
                0,
                f"motion period {flat}",
            )
            patch_u16(
                dol_data,
                sections,
                motion_phase_addr + flat * 2,
                0,
                f"motion phase {flat}",
            )
            patch_f32(
                dol_data,
                sections,
                motion_start_x_addr + flat * 4,
                0.0,
                f"motion start x {flat}",
            )
            patch_f32(
                dol_data,
                sections,
                motion_start_y_addr + flat * 4,
                0.0,
                f"motion start y {flat}",
            )
            patch_f32(
                dol_data,
                sections,
                motion_end_x_addr + flat * 4,
                0.0,
                f"motion end x {flat}",
            )
            patch_f32(
                dol_data,
                sections,
                motion_end_y_addr + flat * 4,
                0.0,
                f"motion end y {flat}",
            )
            patch_u8(
                dol_data,
                sections,
                motion_point_count_addr + flat,
                0,
                f"motion point count {flat}",
            )
            for point_index in range(CUSTOM_STAGE_MAX_MOTION_PATH_POINTS):
                point_flat = flat * CUSTOM_STAGE_MAX_MOTION_PATH_POINTS + point_index
                patch_f32(
                    dol_data,
                    sections,
                    motion_point_x_addr + point_flat * 4,
                    0.0,
                    f"motion point x {point_flat}",
                )
                patch_f32(
                    dol_data,
                    sections,
                    motion_point_y_addr + point_flat * 4,
                    0.0,
                    f"motion point y {point_flat}",
                )

    for assignment in assignments:
        slot_index = int(assignment["slot_index"])
        motion_platforms = list(assignment.get("motion_platforms") or [])
        if len(motion_platforms) > CUSTOM_STAGE_MAX_MOTION_PLATFORMS:
            raise RuntimeError(
                f"Stage slot {slot_index} has {len(motion_platforms)} moving "
                f"platforms, max is {CUSTOM_STAGE_MAX_MOTION_PLATFORMS}"
            )
        patch_u8(
            dol_data,
            sections,
            motion_count_addr + slot_index,
            len(motion_platforms),
            f"motion count slot {slot_index}",
        )
        for motion_index, platform in enumerate(motion_platforms):
            flat = slot_index * CUSTOM_STAGE_MAX_MOTION_PLATFORMS + motion_index
            motion = platform["motion"]
            patch_u8(
                dol_data,
                sections,
                motion_child_addr + flat,
                int(platform["child_index"]),
                f"motion child slot {slot_index} index {motion_index}",
            )
            patch_u8(
                dol_data,
                sections,
                motion_joint_addr + flat,
                int(platform["joint_index"]),
                f"motion joint slot {slot_index} index {motion_index}",
            )
            patch_u16(
                dol_data,
                sections,
                motion_period_addr + flat * 2,
                int(motion["period"]),
                f"motion period slot {slot_index} index {motion_index}",
            )
            patch_u16(
                dol_data,
                sections,
                motion_phase_addr + flat * 2,
                int(motion["phase"]),
                f"motion phase slot {slot_index} index {motion_index}",
            )
            patch_f32(
                dol_data,
                sections,
                motion_start_x_addr + flat * 4,
                float(motion["start_x"]),
                f"motion start x slot {slot_index} index {motion_index}",
            )
            patch_f32(
                dol_data,
                sections,
                motion_start_y_addr + flat * 4,
                float(motion["start_y"]),
                f"motion start y slot {slot_index} index {motion_index}",
            )
            patch_f32(
                dol_data,
                sections,
                motion_end_x_addr + flat * 4,
                float(motion["end_x"]),
                f"motion end x slot {slot_index} index {motion_index}",
            )
            patch_f32(
                dol_data,
                sections,
                motion_end_y_addr + flat * 4,
                float(motion["end_y"]),
                f"motion end y slot {slot_index} index {motion_index}",
            )
            path_points = list(motion.get("path_points") or [])
            if path_points:
                if len(path_points) > CUSTOM_STAGE_MAX_MOTION_PATH_POINTS:
                    raise RuntimeError(
                        f"Stage slot {slot_index} motion platform {motion_index} has "
                        f"{len(path_points)} path points, max is "
                        f"{CUSTOM_STAGE_MAX_MOTION_PATH_POINTS}"
                    )
                patch_u8(
                    dol_data,
                    sections,
                    motion_point_count_addr + flat,
                    len(path_points),
                    f"motion point count slot {slot_index} index {motion_index}",
                )
                for point_index, point in enumerate(path_points):
                    point_flat = flat * CUSTOM_STAGE_MAX_MOTION_PATH_POINTS + point_index
                    patch_f32(
                        dol_data,
                        sections,
                        motion_point_x_addr + point_flat * 4,
                        float(point["x"]),
                        f"motion point x slot {slot_index} index {motion_index}.{point_index}",
                    )
                    patch_f32(
                        dol_data,
                        sections,
                        motion_point_y_addr + point_flat * 4,
                        float(point["y"]),
                        f"motion point y slot {slot_index} index {motion_index}.{point_index}",
                    )

    meta_runtime_staging = stage_meta_runtime_text_for_apploader(
        dol_data,
        contract=meta_runtime_linker_contract(offsets),
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(dol_data)
    return {
        "patched_dol": str(output_path),
        "patched_dol_sha1": build_decomp_iso.sha1_bytes(dol_data),
        "meta_runtime_staging": meta_runtime_staging,
        "autostart_single_slot": autostart_enabled,
        "runtime_options": {
            "ucf": bool(apply_ucf),
            "unlock_all_characters": bool(unlock_all_characters),
            "unlock_all_trophies": bool(unlock_all_trophies),
            "boot_to_vs_css": bool(boot_to_vs_css),
            "disable_items": bool(disable_items),
            "disable_rumble": bool(disable_rumble),
            "include_original_tournament_stages": bool(
                include_original_tournament_stages
            ),
            "external_stage_ids": [
                str(assignment["external_stage_id"])
                for assignment in assignments
                if assignment.get("route_kind") == "external"
            ],
            "randomized_stage_music_track_count": len(
                randomized_music_pool
            ),
            "ingame_music_track_count": sum(music_availability),
            "tournament_stocks": tournament_stocks,
            "tournament_timer_minutes": tournament_timer_minutes,
        },
        "old_pupupu_motion_callbacks_patched": old_pupupu_motion_callbacks_patched,
        "old_pupupu_motion_callback_patch": old_pupupu_motion_callback_patch,
        "external_stage_address_remap": external_address_remap,
        "external_stage_address_deltas": external_address_deltas,
        "external_stage_mxdt_adapter": external_stage_mxdt_adapter,
        "original_tournament_stages": original_entries,
        "assignments": patched_assignments,
    }


def patch_dol_for_single_stage(dol_path: Path, offsets_path: Path, assignment: dict, output_path: Path) -> dict:
    patch = patch_dol_for_stage_assignments(
        dol_path,
        offsets_path,
        [assignment],
        output_path,
        autostart_single_slot=True,
    )
    patched_assignment = patch["assignments"][0]
    return {
        **patch,
        "load_id": patched_assignment["load_id"],
        "custom_dat_path": patched_assignment["custom_dat_path"],
        "visible_slot": patched_assignment["visible_slot"],
        "runtime_stage_id": patched_assignment["runtime_stage_id"],
        "base_override": patched_assignment["base_override"],
    }


def read_iso_fst(handle: BinaryIO) -> dict:
    fst_offset = build_decomp_iso.read_file_u32_be(handle, build_decomp_iso.FST_OFFSET_POINTER)
    fst_size = build_decomp_iso.read_file_u32_be(handle, build_decomp_iso.FST_SIZE_POINTER)
    handle.seek(fst_offset)
    root_data = handle.read(0xC)
    entry_type, _name_offset, _parent, num_entries = build_decomp_iso.parse_fst_entry(root_data)
    if entry_type != 1:
        raise RuntimeError(f"FST root entry must be a directory, got type {entry_type}")

    entry_table_size = num_entries * 0xC
    if entry_table_size > fst_size:
        raise RuntimeError(f"FST entry table exceeds FST size: 0x{entry_table_size:X} > 0x{fst_size:X}")

    handle.seek(fst_offset)
    raw_entries = bytearray(handle.read(entry_table_size))
    string_table_offset = fst_offset + entry_table_size
    string_table_size = fst_size - entry_table_size
    handle.seek(string_table_offset)
    string_table = bytearray(handle.read(string_table_size))

    names: dict[int, str] = {}
    for index in range(num_entries):
        entry = raw_entries[index * 0xC : (index + 1) * 0xC]
        entry_type, name_offset, _file_offset, _file_size = build_decomp_iso.parse_fst_entry(entry)
        if entry_type == 0:
            names[index] = read_string(handle, string_table_offset, name_offset)

    return {
        "fst_offset": fst_offset,
        "fst_size": fst_size,
        "num_entries": num_entries,
        "raw_entries": raw_entries,
        "string_table": string_table,
        "names": names,
    }


def find_file_in_iso(iso_path: Path, filename: str) -> tuple[int, int]:
    with iso_path.open("rb") as handle:
        fst = read_iso_fst(handle)
        string_table_offset = int(fst["fst_offset"]) + int(fst["num_entries"]) * 0xC
        raw_entries = fst["raw_entries"]
        for index in range(int(fst["num_entries"])):
            entry = raw_entries[index * 0xC : (index + 1) * 0xC]
            entry_type, name_offset, file_offset, file_size = build_decomp_iso.parse_fst_entry(entry)
            if entry_type != 0:
                continue
            name = read_string(handle, string_table_offset, name_offset)
            if name == filename:
                return file_offset, file_size
    raise FileNotFoundError(f"{filename} was not found in {iso_path}")


def extract_iso_file(iso_path: Path, filename: str, output_path: Path, *, refresh: bool = False) -> Path:
    file_offset, file_size = find_file_in_iso(iso_path, filename)
    with iso_path.open("rb") as handle:
        handle.seek(file_offset)
        payload = handle.read(file_size)
    if len(payload) != file_size:
        raise RuntimeError(f"Could not read complete {filename} from {iso_path}")

    if output_path.is_file() and not refresh:
        if output_path.stat().st_size == file_size and output_path.read_bytes() == payload:
            return output_path

    output_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        dir=output_path.parent,
    )
    temporary_path = Path(temporary_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        temporary_path.replace(output_path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return output_path


def ensure_raw_assets(base_iso: Path, raw_dir: Path, *, refresh: bool = False) -> list[str]:
    extracted: list[str] = []
    for filename in REQUIRED_RAW_FILES:
        output_path = raw_dir / filename
        before = output_path.stat() if output_path.is_file() else None
        extract_iso_file(base_iso, filename, output_path, refresh=refresh)
        after = output_path.stat()
        if (
            refresh
            or before is None
            or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
        ):
            extracted.append(filename)
    return extracted


SAFE_RETAIL_RELOCATION_PREFIXES = ("Ty",)
RANDOMIZED_MUSIC_RETAIL_PRUNE_FILENAMES = ("MvOmake15.mth",)


def merged_file_ranges(
    rows: Iterable[tuple[int, int, int, str]],
) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for file_offset, file_size, _index, _name in sorted(rows):
        file_end = file_offset + file_size
        if merged and file_offset <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], file_end))
        else:
            merged.append((file_offset, file_end))
    return merged


def find_fst_padding_gap(
    rows: list[tuple[int, int, int, str]],
    *,
    fst_size: int,
    iso_size: int,
) -> int | None:
    merged = merged_file_ranges(rows)
    candidates: list[tuple[int, int]] = []
    for (_previous_start, previous_end), (next_start, _next_end) in zip(
        merged,
        merged[1:],
    ):
        candidate = align_up(previous_end)
        if candidate + fst_size <= next_start:
            candidates.append((next_start - candidate, candidate))
    if merged:
        candidate = align_up(merged[-1][1])
        if candidate + fst_size <= iso_size:
            candidates.append((iso_size - candidate, candidate))
    if not candidates:
        return None
    _gap_size, offset = min(candidates)
    return offset


def copy_iso_payload(
    source: BinaryIO,
    destination: BinaryIO,
    *,
    source_offset: int,
    destination_offset: int,
    size: int,
) -> None:
    source.seek(source_offset)
    destination.seek(destination_offset)
    remaining = size
    while remaining > 0:
        chunk = source.read(min(remaining, 8 * 1024 * 1024))
        if not chunk:
            raise RuntimeError(
                "Could not read complete ISO payload at "
                f"0x{source_offset:X} with size 0x{size:X}"
            )
        destination.write(chunk)
        remaining -= len(chunk)


def append_custom_stage_files_with_fixed_size_repack(
    *,
    handle: BinaryIO,
    iso_path: Path,
    fst: dict,
    custom_files: list[dict],
    pruned_retail_filenames: frozenset[str] = frozenset(),
) -> None:
    """Compact every FST payload so a fixed-size console image can grow its FST."""

    iso_size = iso_path.stat().st_size
    dol_offset = build_decomp_iso.read_file_u32_be(
        handle, build_decomp_iso.DOL_OFFSET_POINTER
    )
    dol_size = build_decomp_iso.embedded_dol_span(handle, dol_offset)
    new_fst_offset = align_up(dol_offset + dol_size)

    string_table = bytearray(fst["string_table"])
    for custom_file in custom_files:
        string_table += custom_file["filename"].encode("ascii") + b"\x00"
    new_entry_count = int(fst["num_entries"]) + len(custom_files)
    new_fst_size = new_entry_count * 0xC + len(string_table)
    payload_cursor = align_up(new_fst_offset + new_fst_size)

    raw_entries = bytearray(fst["raw_entries"])
    retail_payload_locations: dict[tuple[int, int], tuple[int, int]] = {}
    retail_payloads: list[dict[str, int]] = []
    pruned_retail_files: list[dict[str, object]] = []
    for index in range(int(fst["num_entries"])):
        entry = raw_entries[index * 0xC : (index + 1) * 0xC]
        entry_type, _name_offset, old_offset, file_size = (
            build_decomp_iso.parse_fst_entry(entry)
        )
        if entry_type != 0:
            continue
        name = str(fst["names"].get(index, ""))
        if name in pruned_retail_filenames:
            struct.pack_into(">I", raw_entries, index * 0xC + 4, 0)
            struct.pack_into(">I", raw_entries, index * 0xC + 8, 0)
            pruned_retail_files.append(
                {
                    "index": index,
                    "name": name,
                    "original_offset": old_offset,
                    "reclaimed_bytes": file_size,
                }
            )
            continue
        source_key = (old_offset, file_size)
        existing_location = retail_payload_locations.get(source_key)
        if existing_location is None:
            new_offset = payload_cursor
            retail_payload_locations[source_key] = (new_offset, file_size)
            retail_payloads.append(
                {
                    "old_offset": old_offset,
                    "new_offset": new_offset,
                    "size": file_size,
                }
            )
            payload_cursor = align_up(payload_cursor + file_size)
        else:
            new_offset, _existing_size = existing_location
        struct.pack_into(">I", raw_entries, index * 0xC + 4, new_offset)

    unique_custom_payloads: dict[str, dict] = {}
    for custom_file in custom_files:
        payload_sha1 = str(custom_file["payload_sha1"])
        if payload_sha1 in unique_custom_payloads:
            continue
        unique_custom_payloads[payload_sha1] = {
            "payload": custom_file["payload"],
            "offset": payload_cursor,
        }
        payload_cursor = align_up(payload_cursor + len(custom_file["payload"]))

    if payload_cursor > iso_size:
        raise RuntimeError(
            "ISO fixed-size full repack could not fit custom stage archives "
            f"(needs 0x{payload_cursor - new_fst_offset:X} bytes after "
            f"0x{new_fst_offset:X}; 0x{iso_size - new_fst_offset:X} available)"
        )

    missing_pruned_files = pruned_retail_filenames.difference(
        str(entry["name"]) for entry in pruned_retail_files
    )
    if missing_pruned_files:
        raise RuntimeError(
            "Requested retail space-reclamation files were not found: "
            + ", ".join(sorted(missing_pruned_files))
        )

    new_entries = bytearray(raw_entries)
    string_table = bytearray(fst["string_table"])
    seen_payloads: set[str] = set()
    for custom_file in custom_files:
        payload_sha1 = str(custom_file["payload_sha1"])
        payload_location = unique_custom_payloads[payload_sha1]
        file_offset = int(payload_location["offset"])
        file_size = len(custom_file["payload"])
        name_offset = len(string_table)
        string_table += custom_file["filename"].encode("ascii") + b"\x00"
        new_entries += struct.pack(">I", name_offset & 0x00FFFFFF)
        new_entries += struct.pack(">I", file_offset)
        new_entries += struct.pack(">I", file_size)
        custom_file["file_offset"] = file_offset
        custom_file["file_size"] = file_size
        assignment = custom_file["assignment"]
        assignment["installed_file_offset"] = file_offset
        assignment["installed_file_size"] = file_size
        assignment["installed_payload_sha1"] = payload_sha1
        assignment["deduped_payload"] = payload_sha1 in seen_payloads
        assignment["allocation_strategy"] = "fixed_size_full_repack"
        seen_payloads.add(payload_sha1)
    write_u32_be(new_entries, 8, new_entry_count)

    handle.flush()
    os.fsync(handle.fileno())
    scratch_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix=f".{iso_path.name}.repack-",
            suffix=".iso",
            dir=iso_path.parent,
            delete=False,
        ) as scratch_file:
            scratch_path = Path(scratch_file.name)
        shutil.copyfile(iso_path, scratch_path)

        with scratch_path.open("rb") as source:
            for payload in retail_payloads:
                copy_iso_payload(
                    source,
                    handle,
                    source_offset=int(payload["old_offset"]),
                    destination_offset=int(payload["new_offset"]),
                    size=int(payload["size"]),
                )

        for payload_sha1, payload in unique_custom_payloads.items():
            handle.seek(int(payload["offset"]))
            handle.write(payload["payload"])

        handle.seek(new_fst_offset)
        handle.write(new_entries)
        handle.write(string_table)
        write_file_u32_be(handle, build_decomp_iso.FST_OFFSET_POINTER, new_fst_offset)
        write_file_u32_be(handle, build_decomp_iso.FST_SIZE_POINTER, new_fst_size)
        write_file_u32_be(handle, build_decomp_iso.FST_MAX_SIZE_POINTER, new_fst_size)
        handle.flush()

        for payload_sha1, payload in unique_custom_payloads.items():
            handle.seek(int(payload["offset"]))
            installed_payload = handle.read(len(payload["payload"]))
            if build_decomp_iso.sha1_bytes(installed_payload) != payload_sha1:
                raise RuntimeError(
                    "Custom stage payload verification failed at ISO offset "
                    f"0x{int(payload['offset']):X}"
                )
    finally:
        if scratch_path is not None:
            scratch_path.unlink(missing_ok=True)

    for custom_file in custom_files:
        assignment = custom_file["assignment"]
        assignment["append_region_start"] = new_fst_offset
        assignment["append_fst_offset"] = new_fst_offset
        assignment["append_fst_size"] = new_fst_size
        assignment["retail_file_relocation_count"] = len(retail_payloads)
        assignment["pruned_retail_files"] = pruned_retail_files


def append_custom_stage_files_with_fixed_size_relocations(
    *,
    handle: BinaryIO,
    iso_path: Path,
    fst: dict,
    custom_files: list[dict],
    pruned_retail_filenames: frozenset[str] = frozenset(),
) -> None:
    iso_size = iso_path.stat().st_size
    raw_entries = bytearray(fst["raw_entries"])
    rows: list[tuple[int, int, int, str]] = []
    offset_ref_counts: dict[tuple[int, int], int] = {}
    for index in range(int(fst["num_entries"])):
        entry = raw_entries[index * 0xC : (index + 1) * 0xC]
        entry_type, _name_offset, file_offset, file_size = build_decomp_iso.parse_fst_entry(entry)
        if entry_type != 0 or file_size <= 0:
            continue
        name = str(fst["names"].get(index, ""))
        rows.append((file_offset, file_size, index, name))
        key = (file_offset, file_size)
        offset_ref_counts[key] = offset_ref_counts.get(key, 0) + 1
    rows.sort()
    if not rows:
        append_custom_stage_files_with_fixed_size_repack(
            handle=handle,
            iso_path=iso_path,
            fst=fst,
            custom_files=custom_files,
            pruned_retail_filenames=pruned_retail_filenames,
        )
        return

    string_table = bytearray(fst["string_table"])
    for custom_file in custom_files:
        string_table += custom_file["filename"].encode("ascii") + b"\x00"
    new_entry_count = int(fst["num_entries"]) + len(custom_files)
    new_fst_size = new_entry_count * 0xC + len(string_table)
    new_fst_offset = find_fst_padding_gap(
        rows,
        fst_size=new_fst_size,
        iso_size=iso_size,
    )
    if new_fst_offset is None:
        append_custom_stage_files_with_fixed_size_repack(
            handle=handle,
            iso_path=iso_path,
            fst=fst,
            custom_files=custom_files,
            pruned_retail_filenames=pruned_retail_filenames,
        )
        return

    dol_offset = build_decomp_iso.read_file_u32_be(
        handle, build_decomp_iso.DOL_OFFSET_POINTER
    )
    dol_size = build_decomp_iso.embedded_dol_span(handle, dol_offset)
    early_start = align_up(dol_offset + dol_size)
    first_file_offset = rows[0][0]
    if early_start >= first_file_offset:
        append_custom_stage_files_with_fixed_size_repack(
            handle=handle,
            iso_path=iso_path,
            fst=fst,
            custom_files=custom_files,
            pruned_retail_filenames=pruned_retail_filenames,
        )
        return

    unique_payloads: dict[str, dict] = {}
    for custom_file in custom_files:
        unique_payloads.setdefault(
            custom_file["payload_sha1"],
            {
                "sha1": custom_file["payload_sha1"],
                "payload": custom_file["payload"],
                "custom_files": [],
            },
        )["custom_files"].append(custom_file)

    early_capacity = first_file_offset - early_start
    early_usage = sum(
        align_up(len(payload["payload"])) for payload in unique_payloads.values()
    )
    swapped_payloads: dict[str, dict] = {}
    donor_relocations: list[dict] = []
    if early_usage > early_capacity:
        candidates: list[tuple[int, int, int, dict, tuple[int, int, int, str]]] = []
        for row_index, row in enumerate(rows[:-1]):
            donor_offset, donor_size, donor_index, donor_name = row
            if not donor_name.startswith(SAFE_RETAIL_RELOCATION_PREFIXES):
                continue
            if offset_ref_counts.get((donor_offset, donor_size), 0) != 1:
                continue
            slot_end = rows[row_index + 1][0]
            if donor_offset < new_fst_offset < slot_end:
                slot_end = new_fst_offset
            slot_capacity = slot_end - donor_offset
            for payload in unique_payloads.values():
                payload_size = len(payload["payload"])
                savings = align_up(payload_size) - align_up(donor_size)
                if savings <= 0 or align_up(payload_size) > slot_capacity:
                    continue
                candidates.append((savings, slot_capacity, donor_index, payload, row))

        used_donors: set[int] = set()
        used_payloads: set[str] = set()
        for savings, slot_capacity, donor_index, payload, row in sorted(
            candidates,
            key=lambda candidate: (
                candidate[0],
                -candidate[1],
                str(candidate[3]["sha1"]),
            ),
            reverse=True,
        ):
            payload_sha1 = str(payload["sha1"])
            if donor_index in used_donors or payload_sha1 in used_payloads:
                continue
            donor_offset, donor_size, _index, donor_name = row
            handle.seek(donor_offset)
            donor_payload = handle.read(donor_size)
            if len(donor_payload) != donor_size:
                raise RuntimeError(f"Could not read relocation donor {donor_name}")
            donor_relocations.append(
                {
                    "entry_index": donor_index,
                    "name": donor_name,
                    "old_offset": donor_offset,
                    "size": donor_size,
                    "sha1": build_decomp_iso.sha1_bytes(donor_payload),
                    "payload": donor_payload,
                    "replacement_sha1": payload_sha1,
                    "replacement_size": len(payload["payload"]),
                    "slot_capacity": slot_capacity,
                }
            )
            swapped_payloads[payload_sha1] = donor_relocations[-1]
            used_donors.add(donor_index)
            used_payloads.add(payload_sha1)
            early_usage -= savings
            if early_usage <= early_capacity:
                break

    if early_usage > early_capacity:
        append_custom_stage_files_with_fixed_size_repack(
            handle=handle,
            iso_path=iso_path,
            fst=fst,
            custom_files=custom_files,
            pruned_retail_filenames=pruned_retail_filenames,
        )
        return

    cursor = early_start
    payload_locations: dict[str, tuple[int, int]] = {}
    for payload_sha1, payload in unique_payloads.items():
        replacement = swapped_payloads.get(payload_sha1)
        if replacement is not None:
            payload_locations[payload_sha1] = (
                int(replacement["old_offset"]),
                len(payload["payload"]),
            )
            continue
        payload_locations[payload_sha1] = (cursor, len(payload["payload"]))
        cursor = align_up(cursor + len(payload["payload"]))

    for relocation in donor_relocations:
        relocation["new_offset"] = cursor
        struct.pack_into(
            ">I",
            raw_entries,
            int(relocation["entry_index"]) * 0xC + 4,
            cursor,
        )
        cursor = align_up(cursor + int(relocation["size"]))
    if cursor > first_file_offset:
        raise RuntimeError("Fixed-size custom stage allocation overflowed the pre-file gap")

    string_table = bytearray(fst["string_table"])
    new_entries = bytearray(raw_entries)
    seen_payloads: set[str] = set()
    for custom_file in custom_files:
        payload_sha1 = str(custom_file["payload_sha1"])
        file_offset, file_size = payload_locations[payload_sha1]
        name_offset = len(string_table)
        string_table += custom_file["filename"].encode("ascii") + b"\x00"
        new_entries += struct.pack(">I", name_offset & 0x00FFFFFF)
        new_entries += struct.pack(">I", file_offset)
        new_entries += struct.pack(">I", file_size)
        custom_file["file_offset"] = file_offset
        custom_file["file_size"] = file_size
        custom_file["assignment"]["installed_file_offset"] = file_offset
        custom_file["assignment"]["installed_file_size"] = file_size
        custom_file["assignment"]["installed_payload_sha1"] = payload_sha1
        custom_file["assignment"]["deduped_payload"] = payload_sha1 in seen_payloads
        custom_file["assignment"]["allocation_strategy"] = "fixed_size_retail_slot"
        replacement = swapped_payloads.get(payload_sha1)
        if replacement is not None:
            custom_file["assignment"]["reused_retail_slot"] = replacement["name"]
        seen_payloads.add(payload_sha1)
    write_u32_be(new_entries, 8, new_entry_count)

    written_payloads: set[str] = set()
    for custom_file in custom_files:
        payload_sha1 = str(custom_file["payload_sha1"])
        if payload_sha1 in written_payloads:
            continue
        written_payloads.add(payload_sha1)
        handle.seek(payload_locations[payload_sha1][0])
        handle.write(custom_file["payload"])
    for relocation in donor_relocations:
        handle.seek(int(relocation["new_offset"]))
        handle.write(relocation["payload"])

    handle.seek(new_fst_offset)
    handle.write(new_entries)
    handle.write(string_table)
    write_file_u32_be(handle, build_decomp_iso.FST_OFFSET_POINTER, new_fst_offset)
    write_file_u32_be(handle, build_decomp_iso.FST_SIZE_POINTER, new_fst_size)
    write_file_u32_be(handle, build_decomp_iso.FST_MAX_SIZE_POINTER, new_fst_size)

    for payload_sha1, (file_offset, file_size) in payload_locations.items():
        handle.seek(file_offset)
        installed_payload = handle.read(file_size)
        if build_decomp_iso.sha1_bytes(installed_payload) != payload_sha1:
            raise RuntimeError(
                f"Custom stage payload verification failed at ISO offset 0x{file_offset:X}"
            )
    for relocation in donor_relocations:
        handle.seek(int(relocation["new_offset"]))
        relocated_payload = handle.read(int(relocation["size"]))
        if build_decomp_iso.sha1_bytes(relocated_payload) != relocation["sha1"]:
            raise RuntimeError(
                f"Retail relocation verification failed for {relocation['name']}"
            )

    public_relocations = [
        {key: value for key, value in relocation.items() if key != "payload"}
        for relocation in donor_relocations
    ]
    for custom_file in custom_files:
        assignment = custom_file["assignment"]
        assignment["append_region_start"] = early_start
        assignment["append_fst_offset"] = new_fst_offset
        assignment["append_fst_size"] = new_fst_size
        assignment["retail_file_relocations"] = public_relocations


def append_custom_stage_files(
    iso_path: Path,
    assignments: Iterable[dict],
    *,
    pruned_retail_filenames: Iterable[str] = (),
) -> list[dict]:
    pruned_retail_filenames = frozenset(
        str(name) for name in pruned_retail_filenames
    )
    custom_assignments = sorted(
        assignments,
        key=lambda assignment: (
            int(assignment["load_id"]),
            int(assignment["slot_index"]),
            bool(assignment.get("support_file")),
            str(assignment["custom_dat_name"]),
        ),
    )
    if not custom_assignments:
        return []

    with iso_path.open("r+b") as handle:
        fst = read_iso_fst(handle)
        existing_names = set(fst["names"].values())
        custom_files: list[dict] = []
        seen_custom_names: set[str] = set()
        for assignment in custom_assignments:
            filename = assignment["custom_dat_name"]
            if filename in existing_names:
                raise RuntimeError(f"{filename} already exists in {iso_path}")
            if filename in seen_custom_names:
                raise RuntimeError(f"{filename} is assigned to multiple custom stages")
            seen_custom_names.add(filename)
            dat_path = Path(assignment["dat_path"])
            payload = dat_path.read_bytes()
            custom_files.append(
                {
                    "assignment": assignment,
                    "filename": filename,
                    "payload": payload,
                    "payload_sha1": build_decomp_iso.sha1_bytes(payload),
                }
            )

        string_table = bytearray(fst["string_table"])
        for custom_file in custom_files:
            string_table += custom_file["filename"].encode("ascii") + b"\x00"

        unique_payloads: dict[str, bytes] = {}
        for custom_file in custom_files:
            unique_payloads.setdefault(custom_file["payload_sha1"], custom_file["payload"])

        projected_entry_count = int(fst["num_entries"]) + len(custom_files)
        new_fst_size = projected_entry_count * 0xC + len(string_table)
        required_region_size = new_fst_size + sum(
            align_up(len(payload)) for payload in unique_payloads.values()
        )
        file_cursor = align_up(int(fst["fst_offset"]) + int(fst["fst_size"]))
        occupied_ranges: list[tuple[int, int]] = []
        raw_entries = fst["raw_entries"]
        for index in range(int(fst["num_entries"])):
            entry = raw_entries[index * 0xC : (index + 1) * 0xC]
            entry_type, _name_offset, file_offset, file_size = build_decomp_iso.parse_fst_entry(entry)
            if entry_type == 0:
                occupied_ranges.append((file_offset, file_offset + file_size))
        occupied_ranges.sort()

        region_start: int | None = None
        for start, end in occupied_ranges:
            if end <= file_cursor:
                continue
            candidate = align_up(file_cursor)
            if start - candidate >= required_region_size:
                region_start = candidate
                break
            file_cursor = align_up(end)

        if region_start is None:
            candidate = align_up(file_cursor)
            available_at_tail = max(0, iso_path.stat().st_size - candidate)
            if available_at_tail < required_region_size:
                append_custom_stage_files_with_fixed_size_relocations(
                    handle=handle,
                    iso_path=iso_path,
                    fst=fst,
                    custom_files=custom_files,
                    pruned_retail_filenames=pruned_retail_filenames,
                )
                return custom_assignments
            region_start = candidate

        file_cursor = region_start
        string_table = bytearray(fst["string_table"])
        new_entries = bytearray(fst["raw_entries"])
        payload_locations: dict[str, tuple[int, int]] = {}

        for custom_file in custom_files:
            payload = custom_file["payload"]
            name_offset = len(string_table)
            string_table += custom_file["filename"].encode("ascii") + b"\x00"
            payload_sha1 = custom_file["payload_sha1"]
            if payload_sha1 in payload_locations:
                file_offset, file_size = payload_locations[payload_sha1]
                deduped_payload = True
            else:
                file_offset = file_cursor
                file_size = len(payload)
                payload_locations[payload_sha1] = (file_offset, file_size)
                file_cursor = align_up(file_cursor + file_size)
                deduped_payload = False
            new_entries += struct.pack(">I", name_offset & 0x00FFFFFF)
            new_entries += struct.pack(">I", file_offset)
            new_entries += struct.pack(">I", file_size)
            custom_file["file_offset"] = file_offset
            custom_file["file_size"] = file_size
            custom_file["assignment"]["installed_file_offset"] = file_offset
            custom_file["assignment"]["installed_file_size"] = file_size
            custom_file["assignment"]["installed_payload_sha1"] = payload_sha1
            custom_file["assignment"]["deduped_payload"] = deduped_payload

        new_num_entries = int(fst["num_entries"]) + len(custom_files)
        write_u32_be(new_entries, 8, new_num_entries)
        new_fst_offset = align_up(file_cursor)
        if new_fst_offset + new_fst_size > region_start + required_region_size:
            raise RuntimeError("Custom stage region allocation overflowed unexpectedly")

        written_payloads: set[str] = set()
        for custom_file in custom_files:
            payload_sha1 = custom_file["payload_sha1"]
            if payload_sha1 in written_payloads:
                continue
            written_payloads.add(payload_sha1)
            payload = custom_file["payload"]
            handle.seek(custom_file["file_offset"])
            handle.write(payload)
            padding = align_up(len(payload)) - len(payload)
            if padding > 0:
                handle.write(b"\x00" * padding)

        handle.seek(new_fst_offset)
        handle.write(new_entries)
        handle.write(string_table)
        write_file_u32_be(handle, build_decomp_iso.FST_OFFSET_POINTER, new_fst_offset)
        write_file_u32_be(handle, build_decomp_iso.FST_SIZE_POINTER, new_fst_size)
        write_file_u32_be(handle, build_decomp_iso.FST_MAX_SIZE_POINTER, new_fst_size)
        for custom_file in custom_files:
            custom_file["assignment"]["append_region_start"] = region_start
            custom_file["assignment"]["append_fst_offset"] = new_fst_offset
            custom_file["assignment"]["append_fst_size"] = new_fst_size

    return custom_assignments


def verify_final_nintendont_compatibility(
    *,
    base_iso: Path,
    output_iso: Path,
    iso_patch: dict,
    dry_run: bool,
    allowed_pruned_retail_filenames: Iterable[str] = (),
) -> dict | None:
    if dry_run:
        return None
    report = build_decomp_iso.nintendont_compatibility_report(
        output_iso,
        expected_image_size=base_iso.stat().st_size,
    )
    build_decomp_iso.require_nintendont_compatibility(report)
    retail_integrity = build_decomp_iso.retail_payload_integrity_report(
        base_iso,
        output_iso,
        allowed_pruned_filenames=allowed_pruned_retail_filenames,
    )
    build_decomp_iso.require_retail_payload_integrity(retail_integrity)
    staging = iso_patch.get("meta_runtime_staging")
    if isinstance(staging, Mapping) and staging.get("present"):
        final_address = int(staging["final_address"])
        reserve_size = int(staging["reserve_size"])
        linked_size = int(staging["linked_size"])
        fst_max_size = int(report["fst_max_size"])
        fst_runtime_address = build_decomp_iso.GAMECUBE_MEM1_END - align_up(
            fst_max_size
        )
        reserve_end = final_address + reserve_size
        linked_end = final_address + linked_size
        clearance = {
            "schema": "melee.meta_runtime_fst_clearance/v1",
            "safe": reserve_end <= fst_runtime_address,
            "final_address": final_address,
            "linked_end": linked_end,
            "reserve_end": reserve_end,
            "fst_max_size": fst_max_size,
            "fst_runtime_address": fst_runtime_address,
            "clearance_bytes": fst_runtime_address - reserve_end,
        }
        iso_patch["meta_runtime_fst_clearance"] = clearance
        if not clearance["safe"]:
            raise RuntimeError(
                "Linked meta-runtime reserve overlaps the final FST runtime "
                f"range: reserve ends at 0x{reserve_end:08X}, but the FST "
                f"starts at 0x{fst_runtime_address:08X}"
            )
    iso_patch["nintendont_compatibility"] = report
    iso_patch["retail_payload_integrity"] = retail_integrity
    return report


def dat_collision_to_signature_input(coll: Any) -> dict[str, Any]:
    return {
        "vertices": [(float(x), float(y)) for x, y in coll.vertices],
        "lines": [
            {
                "v0": int(line.v0),
                "v1": int(line.v1),
                "prev0": int(line.prev0),
                "next0": int(line.next0),
                "prev1": int(line.prev1),
                "next1": int(line.next1),
                "hi_flags": int(line.hi_flags),
                "lo_flags": int(line.lo_flags),
            }
            for line in coll.lines
        ],
        "joints": [
            {
                "floor_start": int(joint.floor_start),
                "floor_count": int(joint.floor_count),
                "ceil_start": int(joint.ceil_start),
                "ceil_count": int(joint.ceil_count),
                "rwall_start": int(joint.rwall_start),
                "rwall_count": int(joint.rwall_count),
                "lwall_start": int(joint.lwall_start),
                "lwall_count": int(joint.lwall_count),
                "dyn_start": int(joint.dyn_start),
                "dyn_count": int(joint.dyn_count),
                "left": float(joint.left),
                "bottom": float(joint.bottom),
                "right": float(joint.right),
                "top": float(joint.top),
                "vtx_start": int(joint.vtx_start),
                "vtx_count": int(joint.vtx_count),
            }
            for joint in coll.joints
        ],
        "floor_start": int(coll.floor_start),
        "floor_count": int(coll.floor_count),
        "ceil_start": int(coll.ceil_start),
        "ceil_count": int(coll.ceil_count),
        "rwall_start": int(coll.rwall_start),
        "rwall_count": int(coll.rwall_count),
        "lwall_start": int(coll.lwall_start),
        "lwall_count": int(coll.lwall_count),
        "dyn_start": int(coll.dyn_start),
        "dyn_count": int(coll.dyn_count),
    }


def dat_collision_signature(dat_path: Path) -> dict[str, Any]:
    dat_parser, _stage_builder, _stage_templates = import_stage_modules()
    import stage_patcher  # type: ignore

    dat = dat_parser.DatFile(str(dat_path))
    coll = dat.get_coll_data()
    if coll is None:
        raise RuntimeError(f"DAT has no coll_data root: {dat_path}")
    return stage_patcher.generate_collision_signature(dat_collision_to_signature_input(coll))


def validate_dat_file(dat_path: Path) -> dict[str, Any]:
    dat_parser, _stage_builder, _stage_templates = import_stage_modules()
    import stage_patcher  # type: ignore

    dat = dat_parser.DatFile(str(dat_path))
    coll = dat.get_coll_data()
    map_head = dat.get_map_head()
    ground_param = dat.get_ground_param()
    root_names = [name for _offset, name in dat.roots]
    checks = [
        ("map_head", "map_head" in root_names and map_head is not None),
        ("coll_data", "coll_data" in root_names and coll is not None),
        ("grGroundParam", "grGroundParam" in root_names and ground_param is not None),
        ("map_ptcl_or_map_plit", "map_ptcl" in root_names or "map_plit" in root_names),
        ("yakumono_param", "yakumono_param" in root_names),
        ("itemdata", "itemdata" in root_names),
    ]
    failed = [name for name, ok in checks if not ok]
    if failed:
        raise RuntimeError(f"DAT validation failed for {dat_path.name}: {', '.join(failed)}")
    return {
        "root_count": int(dat.root_count),
        "model_desc_count": int(map_head.model_desc_count),
        "vertex_count": int(coll.vert_count),
        "line_count": int(coll.line_count),
        "floor_count": int(coll.floor_count),
        "joint_count": int(coll.joint_count),
        "collision_signature": stage_patcher.generate_collision_signature(
            dat_collision_to_signature_input(coll)
        ),
    }


def validate_runtime_editor_visual_contract(
    stage_data: dict,
    dat_path: Path,
    *,
    runtime_editor_package: bytes | None = None,
) -> dict[str, Any]:
    """Prove every runtime-editor wrapper locator exists in the emitted DAT."""

    dat_parser, stage_builder, _stage_templates = import_stage_modules()
    import stage_patcher  # type: ignore

    normalized = stage_builder.normalize_stage_def(stage_data)
    base_stage_id = stage_patcher.normalize_stage_id(normalized.get("baseStage"))
    locators = stage_patcher.static_overlay_runtime_locator_by_block_index(
        normalized,
        base_stage_id,
    )
    if not locators:
        raise RuntimeError(
            f"Runtime editor produced no visual wrapper locators for {dat_path.name}"
        )

    package_wrapper_count = None
    if runtime_editor_package is not None:
        from tools import meta_stage_compiler as grcs

        package = runtime_editor_package
        if len(package) < grcs.HEADER_SIZE:
            raise RuntimeError("Runtime editor visual contract has a truncated GRCS header")
        header = struct.unpack_from(grcs.HEADER_FORMAT, package)
        if (header[0] != grcs.GRCS_MAGIC
                or header[1] not in (grcs.GRCS_VERSION, grcs.GRCS_SHAPE_VERSION,
                                     grcs.GRCS_COLLISION_KIND_VERSION)
                or header[2] != grcs.HEADER_SIZE or header[3] != len(package)):
            raise RuntimeError("Runtime editor visual contract has an invalid GRCS header")
        component_count, component_offset, visual_offset = header[4], header[17], header[18]
        if (component_count != len(normalized["blocks"])
                or component_offset < grcs.HEADER_SIZE
                or component_offset + component_count * grcs.COMPONENT_SIZE > visual_offset
                or visual_offset > len(package)):
            raise RuntimeError("Runtime editor GRCS component layout differs from its visual DAT")
        package_wrapper_count = 0
        for block_index in range(component_count):
            row = struct.unpack_from(
                grcs.COMPONENT_FORMAT, package,
                component_offset + block_index * grcs.COMPONENT_SIZE,
            )
            flags = row[4]
            if not flags & grcs.FLAG_EDITOR_WRAPPER:
                continue
            locator = locators.get(block_index)
            if locator is None or (row[-2], row[-1]) != (
                locator["map_id"], locator["child_index"]
            ):
                raise RuntimeError(
                    f"Runtime editor GRCS component {block_index} wrapper "
                    f"({row[-2]}, {row[-1]}) differs from its visual DAT locator {locator}"
                )
            package_wrapper_count += 1
        if not package_wrapper_count:
            raise RuntimeError("Runtime editor GRCS has no editable visual wrappers")

    dat = dat_parser.DatFile(str(dat_path))
    map_head = dat.get_map_head()
    if map_head is None:
        raise RuntimeError(f"Runtime editor DAT has no map_head: {dat_path}")

    wrapper_counts: dict[int, int] = {}
    for map_id in sorted({int(locator["map_id"]) for locator in locators.values()}):
        if map_id < 0 or map_id >= map_head.model_desc_count:
            raise RuntimeError(
                f"Runtime editor wrapper map {map_id} is absent from "
                f"{dat_path.name} ({map_head.model_desc_count} descriptors)"
            )
        descriptor_root = int(map_head.model_descs[map_id].joint_ptr)
        if descriptor_root == 0:
            raise RuntimeError(
                f"Runtime editor wrapper map {map_id} has no JObj root in "
                f"{dat_path.name}"
            )
        wrapper = dat.ptr(descriptor_root + 0x08)
        wrapper_count = 0
        visited: set[int] = set()
        while (
            wrapper != 0
            and wrapper < dat.data_block_size
            and wrapper not in visited
        ):
            visited.add(wrapper)
            wrapper_count += 1
            wrapper = dat.ptr(wrapper + 0x0C)
        wrapper_counts[map_id] = wrapper_count

    for block_index, locator in sorted(locators.items()):
        map_id = int(locator["map_id"])
        child_index = int(locator["child_index"])
        if (child_index & stage_patcher.RUNTIME_EDITOR_DIRECT_CHILD_FLAG) == 0:
            raise RuntimeError(
                f"Runtime editor block {block_index} does not use a direct-child "
                f"wrapper locator in {dat_path.name}"
            )
        direct_index = child_index & ~stage_patcher.RUNTIME_EDITOR_DIRECT_CHILD_FLAG
        if direct_index >= wrapper_counts[map_id]:
            raise RuntimeError(
                f"Runtime editor block {block_index} expects wrapper {direct_index} "
                f"from map {map_id}, but {dat_path.name} only has "
                f"{wrapper_counts[map_id]} wrappers"
            )

    return {
        "wrapper_count": len(locators),
        "map_ids": sorted(wrapper_counts),
        "wrapper_counts_by_map": {
            str(map_id): wrapper_counts[map_id] for map_id in sorted(wrapper_counts)
        },
        **({"grcs_wrapper_count": package_wrapper_count} if package_wrapper_count is not None else {}),
    }


@build_artifact_cache.cached_build
def build_stage_dat(
    stage_json: Path,
    dat_output: Path,
    raw_dir: Path,
    *,
    enable_runtime_editor: bool = False,
    runtime_editor_package: bytes | None = None,
) -> tuple[dict, dict[str, Any]]:
    cache = build_artifact_cache.current()
    authored = cache.read_json_input(stage_json)
    with cache.measure("dat_cache_lookup"):
        key = cache.stage_key(authored, stage_path=stage_json, raw_dir=raw_dir, extra={
            "format": "stage-dat-v1", "runtime_editor": enable_runtime_editor,
            "package": hashlib.sha256(runtime_editor_package).hexdigest() if runtime_editor_package is not None else None,
        })
        cached = cache.load("dat", key)
    if cached is not None:
        files, metadata = cached
        build_artifact_cache.atomic_write(dat_output, files["stage.dat"])
        validation = metadata["validation"]
        for asset in validation.get("runtime_editor_palette_assets", []):
            path = dat_output.with_suffix(".palette") / asset["filename"]
            build_artifact_cache.atomic_write(path, files[asset["filename"]])
            asset["path"] = str(path.resolve())
        return metadata["stage_data"], validation
    with cache.measure("dat_compile"):
        stage_data, validation = _build_stage_dat_uncached(
            stage_json, dat_output, raw_dir, enable_runtime_editor=enable_runtime_editor,
            runtime_editor_package=runtime_editor_package,
        )
    files = {"stage.dat": dat_output.read_bytes()}
    for asset in validation.get("runtime_editor_palette_assets", []):
        files[asset["filename"]] = Path(asset["path"]).read_bytes()
    cache.store("dat", key, files, {"stage_data": stage_data, "validation": validation})
    return stage_data, validation


def _build_stage_dat_uncached(
    stage_json: Path, dat_output: Path, raw_dir: Path, *,
    enable_runtime_editor: bool = False, runtime_editor_package: bytes | None = None,
) -> tuple[dict, dict[str, Any]]:
    _dat_parser, stage_builder, _stage_templates = import_stage_modules()
    stage_data = json.loads(stage_json.read_text())
    previous_raw_dir = os.environ.get("MELEE_STAGE_BUILDER_RAW_DIR")
    os.environ["MELEE_STAGE_BUILDER_RAW_DIR"] = str(raw_dir.resolve())
    try:
        if enable_runtime_editor:
            import stage_patcher

            stage_data = stage_patcher.prepare_runtime_editor_stage(
                stage_builder.normalize_stage_def(stage_data),
            )
            runtime_editor = stage_data["runtimeEditor"]
            dat_bytes = stage_builder.build_single_stage_dat(
                stage_data, external_editor_palette=True,
            )
            palette_assets = stage_patcher.build_runtime_editor_palette_assets(
                stage_data, dat_output.with_suffix(".palette"),
            )
        else:
            dat_bytes = stage_builder.build_single_stage_dat(stage_data)
    finally:
        if previous_raw_dir is None:
            os.environ.pop("MELEE_STAGE_BUILDER_RAW_DIR", None)
        else:
            os.environ["MELEE_STAGE_BUILDER_RAW_DIR"] = previous_raw_dir
    dat_output.parent.mkdir(parents=True, exist_ok=True)
    dat_output.write_bytes(dat_bytes)
    validation = validate_dat_file(dat_output)
    if enable_runtime_editor:
        validation["runtime_editor_palette_assets"] = palette_assets
        validation["runtime_editor_visual_contract"] = (
            validate_runtime_editor_visual_contract(
                stage_data, dat_output, runtime_editor_package=runtime_editor_package,
            )
        )
        if stage_data["runtimeEditor"].get("palette") == "all":
            from stage_components import runtime_editor_palette_catalog

            catalog = runtime_editor_palette_catalog(
                include_native_bases=runtime_editor.get("nativeBaseSnapshots", True) is True
            )
            validation["runtime_editor_catalog"] = {
                "available_count": catalog["available_count"],
                "unavailable_count": catalog["unavailable_count"],
                "visual_archive_bytes": len(dat_bytes),
                "runtime_memory_verified": False,
            }
    return stage_data, validation


def file_manifest(path: Path, *, iso_path: str | None = None) -> dict:
    resolved = path.expanduser().resolve()
    manifest = {
        "path": str(resolved),
        "exists": resolved.is_file(),
        "size": None,
        "mtime_ns": None,
        "sha1": None,
    }
    if iso_path is not None:
        manifest["iso_path"] = iso_path
    if resolved.is_file():
        stat = resolved.stat()
        manifest.update(
            {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha1": (build_artifact_cache.current().fingerprint(resolved)["sha1"]
                         if build_artifact_cache.current() is not None
                         else build_decomp_iso.sha1_file(resolved)),
            }
        )
    return manifest


def default_build_summary_path(output_iso: Path) -> Path:
    return output_iso.expanduser().resolve().with_name(output_iso.name + ".manifest.json")


def write_build_summary(summary: Mapping[str, object], output_path: Path) -> Path:
    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return output_path


def _stable_file_identity(raw_manifest: object) -> dict[str, object | None]:
    if not isinstance(raw_manifest, Mapping):
        return {"path": None, "size": None, "sha1": None}
    return {
        "path": raw_manifest.get("path"),
        "size": raw_manifest.get("size"),
        "sha1": raw_manifest.get("sha1"),
    }


def _stable_thumbnail_identity(raw_thumbnail: object) -> dict[str, object | None] | None:
    if not isinstance(raw_thumbnail, Mapping):
        return None
    texture = raw_thumbnail.get("texture")
    if not isinstance(texture, Mapping):
        return None
    return {
        "texture": {
            "format": texture.get("format"),
            "size": texture.get("size"),
            "sha1": texture.get("sha1"),
        }
    }


def build_identity_payload(summary: Mapping[str, object]) -> dict[str, object]:
    stages: list[dict[str, object | None]] = []
    raw_stages = summary.get("stages")
    if isinstance(raw_stages, list):
        for raw_stage in raw_stages:
            if not isinstance(raw_stage, Mapping):
                continue
            stages.append(
                {
                    "package_index": raw_stage.get("package_index"),
                    "stage_name": raw_stage.get("stage_name"),
                    "stage_slug": raw_stage.get("stage_slug"),
                    "menu_name": raw_stage.get("menu_name"),
                    "menu_icon": raw_stage.get("menu_icon"),
                    "menu_color": raw_stage.get("menu_color"),
                    "menu_style": raw_stage.get("menu_style"),
                    "slot_id": raw_stage.get("slot_id"),
                    "slot_label": raw_stage.get("slot_label"),
                    "slot_index": raw_stage.get("slot_index"),
                    "folder_id": raw_stage.get("folder_id"),
                    "folder_index": raw_stage.get("folder_index"),
                    "page_index": raw_stage.get("page_index"),
                    "visible_slot_index": raw_stage.get("visible_slot_index"),
                    "load_id": raw_stage.get("load_id"),
                    "custom_dat_name": raw_stage.get("custom_dat_name"),
                    "custom_dat_path": raw_stage.get("custom_dat_path"),
                    "runtime_target_name": raw_stage.get("runtime_target_name"),
                    "runtime_stage_id": raw_stage.get("runtime_stage_id"),
                    "physical_stage_id": raw_stage.get("physical_stage_id"),
                    "hidden_skin": raw_stage.get("hidden_skin", False),
                    "skin_of": raw_stage.get("skin_of"),
                    "skin_theme": raw_stage.get("skin_theme"),
                    "skin_parent_entry": raw_stage.get("skin_parent_entry"),
                    "stage_json_file": _stable_file_identity(raw_stage.get("stage_json_file")),
                    "dat_file": _stable_file_identity(raw_stage.get("dat_file")),
                    "iso_dat": {
                        "path": raw_stage.get("iso_dat", {}).get("path")
                        if isinstance(raw_stage.get("iso_dat"), Mapping)
                        else None,
                        "size": raw_stage.get("iso_dat", {}).get("size")
                        if isinstance(raw_stage.get("iso_dat"), Mapping)
                        else None,
                        "sha1": raw_stage.get("iso_dat", {}).get("sha1")
                        if isinstance(raw_stage.get("iso_dat"), Mapping)
                        else None,
                    },
                    "collision_signature": raw_stage.get("collision_signature"),
                    "thumbnail": _stable_thumbnail_identity(raw_stage.get("thumbnail")),
                }
            )
    elif isinstance(summary.get("assignment"), Mapping):
        assignment = summary["assignment"]
        assert isinstance(assignment, Mapping)
        iso_dat = summary.get("iso_dat")
        stages.append(
            {
                "stage_name": summary.get("stage_name"),
                "stage_slug": assignment.get("stage_slug"),
                "menu_name": assignment.get("menu_name"),
                "menu_icon": assignment.get("menu_icon"),
                "menu_color": assignment.get("menu_color"),
                "menu_style": assignment.get("menu_style"),
                "slot_id": assignment.get("slot_id"),
                "slot_label": assignment.get("slot_label"),
                "slot_index": assignment.get("slot_index"),
                "page_index": assignment.get("page_index"),
                "visible_slot_index": assignment.get("visible_slot_index"),
                "load_id": assignment.get("load_id"),
                "custom_dat_name": assignment.get("custom_dat_name"),
                "custom_dat_path": assignment.get("custom_dat_path"),
                "runtime_target_name": assignment.get("runtime_target_name"),
                "runtime_stage_id": assignment.get("runtime_stage_id"),
                "physical_stage_id": assignment.get("physical_stage_id"),
                "stage_json_file": _stable_file_identity(summary.get("stage_json_file")),
                "dat_file": _stable_file_identity(summary.get("dat_file")),
                "iso_dat": {
                    "path": iso_dat.get("path") if isinstance(iso_dat, Mapping) else None,
                    "size": iso_dat.get("size") if isinstance(iso_dat, Mapping) else None,
                    "sha1": iso_dat.get("sha1") if isinstance(iso_dat, Mapping) else None,
                },
                "collision_signature": summary.get("collision_signature"),
                "thumbnail": _stable_thumbnail_identity(summary.get("thumbnail")),
            }
        )
    return {
        "schema": summary.get("schema"),
        "stage_count": summary.get("stage_count", 1),
        "capacity": summary.get("capacity"),
        "runtime_options": summary.get("runtime_options"),
        "character_skins": summary.get("character_skins", []),
        "character_skin_support": summary.get("character_skin_support", []),
        "base_iso_file": _stable_file_identity(summary.get("base_iso_file")),
        "output_iso_file": _stable_file_identity(summary.get("output_iso_file")),
        "offsets_file": _stable_file_identity(summary.get("offsets_file")),
        "output_offsets_file": _stable_file_identity(summary.get("output_offsets_file")),
        "stages": stages,
    }


def build_summary_id(summary: Mapping[str, object]) -> str:
    payload = build_identity_payload(summary)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(encoded).hexdigest()


def finalize_build_summary(summary: dict) -> dict:
    summary["stage_folders"] = stage_folders.registry()
    for stage in summary.get("stages", []):
        stage.update(stage_folders.for_source(str(stage["external_source"]))
                     if stage.get("external_source") else stage_folders.metadata("custom"))
    build_id = build_summary_id(summary)
    summary["build_id"] = build_id
    summary["build_provenance"] = {
        "schema": BUILD_PROVENANCE_SCHEMA,
        "build_id": build_id,
        "identity_payload_sha1": build_id,
        "builder": "tools/build_stage_iso.py",
    }
    return summary


def installed_assignment_summary(entry: dict) -> dict:
    summary = {
        "custom_dat_name": entry["custom_dat_name"],
        "custom_dat_path": entry["custom_dat_path"],
        "load_id": entry["load_id"],
        "slot_index": entry["slot_index"],
    }
    for key in ("page_index", "visible_slot_index", "display_index"):
        if key in entry:
            summary[key] = entry[key]
    for key in (
        "support_file",
        "character_skin_id",
        "character_portrait_archive",
        "character_support_asset",
        "external_stage_id",
        "external_stage_ids",
        "hidden_skin",
        "skin_of",
        "skin_theme",
        "skin_parent_entry",
        "external_file_role",
        "external_file_index",
        "runtime_editor_prototype_id",
        "runtime_editor_prototype_hash",
        "runtime_editor_asset_sha256",
    ):
        if key in entry:
            summary[key] = entry[key]
    for key in (
        "installed_file_offset",
        "installed_file_size",
        "installed_payload_sha1",
        "deduped_payload",
        "append_region_start",
        "append_fst_offset",
        "append_fst_size",
        "allocation_strategy",
        "reused_retail_slot",
        "retail_file_relocation_count",
        "retail_file_relocations",
    ):
        if key in entry:
            summary[key] = entry[key]
    return summary


def installed_by_slot(installed: Iterable[dict]) -> dict[int, dict]:
    result: dict[int, dict] = {}
    for entry in installed:
        if entry.get("support_file"):
            continue
        result[int(entry["slot_index"])] = installed_assignment_summary(entry)
    return result


def add_installed_stage_manifests(stage_summaries: list[dict], installed: Iterable[dict]) -> None:
    by_slot = installed_by_slot(installed)
    for stage in stage_summaries:
        dat_path = Path(str(stage["dat_path"]))
        installed_summary = by_slot.get(int(stage["slot_index"]))
        if stage.get("stage_json"):
            stage_json = Path(str(stage["stage_json"]))
            stage["stage_json_file"] = file_manifest(stage_json)
        stage["dat_file"] = file_manifest(dat_path)
        stage["iso_dat"] = {
            "path": stage["custom_dat_path"],
            "offset": installed_summary.get("installed_file_offset") if installed_summary else None,
            "size": installed_summary.get("installed_file_size") if installed_summary else None,
            "sha1": installed_summary.get("installed_payload_sha1") if installed_summary else None,
            "deduped": installed_summary.get("deduped_payload") if installed_summary else None,
        }


def add_installed_external_file_manifests(
    stage_summaries: list[dict], installed: Iterable[dict]
) -> None:
    installed_summaries = [installed_assignment_summary(entry) for entry in installed]
    for stage in stage_summaries:
        external_stage_id = stage.get("external_stage_id")
        if not external_stage_id:
            continue
        stage["installed_files"] = [
            entry
            for entry in installed_summaries
            if entry.get("external_stage_id") == external_stage_id
            or external_stage_id in (entry.get("external_stage_ids") or [])
        ]


def output_build_files(
    *,
    base_iso: Path,
    output_iso: Path,
    offsets_path: Path,
    output_offsets: Path,
) -> dict:
    return {
        "base_iso_file": file_manifest(base_iso),
        "output_iso_file": file_manifest(output_iso),
        "offsets_file": file_manifest(offsets_path),
        "output_offsets_file": file_manifest(output_offsets),
    }


def _summary_error(prefix: str, message: str) -> str:
    return f"{prefix}: {message}" if prefix else message


_COLLISION_SIGNATURE_REQUIRED_STRING_FIELDS = ("schema", "algorithm", "hash")
_COLLISION_SIGNATURE_REQUIRED_INT_FIELDS = (
    "vertex_count",
    "line_count",
    "joint_count",
    "floor_start",
    "floor_count",
    "ceiling_start",
    "ceiling_count",
    "right_wall_start",
    "right_wall_count",
    "left_wall_start",
    "left_wall_count",
    "dynamic_start",
    "dynamic_count",
)
_COLLISION_SIGNATURE_IDENTITY_FIELDS = (
    *_COLLISION_SIGNATURE_REQUIRED_STRING_FIELDS,
    *_COLLISION_SIGNATURE_REQUIRED_INT_FIELDS,
)


def _collision_signature_identity(signature: object) -> dict[str, object]:
    if not isinstance(signature, Mapping):
        return {}
    return {
        key: signature.get(key)
        for key in _COLLISION_SIGNATURE_IDENTITY_FIELDS
        if key in signature
    }


def _validate_summary_collision_signature(
    signature: object,
    *,
    prefix: str,
) -> list[str]:
    if str(STAGE_EDITOR) not in sys.path:
        sys.path.insert(0, str(STAGE_EDITOR))
    import stage_patcher  # type: ignore

    if not isinstance(signature, Mapping):
        return [_summary_error(prefix, "collision_signature must be an object")]

    errors: list[str] = []
    if signature.get("schema") != stage_patcher.COLLISION_SIGNATURE_SCHEMA:
        errors.append(
            _summary_error(
                prefix,
                "collision_signature.schema must be "
                f"{stage_patcher.COLLISION_SIGNATURE_SCHEMA!r}",
            )
        )
    if signature.get("algorithm") != stage_patcher.COLLISION_SIGNATURE_ALGORITHM:
        errors.append(
            _summary_error(
                prefix,
                "collision_signature.algorithm must be "
                f"{stage_patcher.COLLISION_SIGNATURE_ALGORITHM!r}",
            )
        )
    raw_hash = signature.get("hash")
    if not isinstance(raw_hash, str) or re.fullmatch(r"[0-9a-f]{16}", raw_hash) is None:
        errors.append(
            _summary_error(prefix, "collision_signature.hash must be 16 lowercase hex chars")
        )
    for key in _COLLISION_SIGNATURE_REQUIRED_INT_FIELDS:
        value = signature.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            errors.append(
                _summary_error(
                    prefix,
                    f"collision_signature.{key} must be a non-negative integer",
                )
            )
    return errors


def _validate_summary_surface_manifest(
    manifest: object,
    *,
    prefix: str,
) -> list[str]:
    if manifest is None:
        return []
    if not isinstance(manifest, Mapping):
        return [_summary_error(prefix, "surface_manifest must be an object")]

    errors: list[str] = []
    if manifest.get("schema") != "melee.surface_manifest/v1":
        errors.append(
            _summary_error(
                prefix,
                "surface_manifest.schema must be 'melee.surface_manifest/v1'",
            )
        )
    if manifest.get("ok") is not True:
        errors.append(_summary_error(prefix, "surface_manifest.ok must be true"))
    failures = manifest.get("failures")
    if failures not in (None, []):
        errors.append(_summary_error(prefix, "surface_manifest.failures must be empty"))

    entries = manifest.get("entries")
    if not isinstance(entries, list) or not entries:
        errors.append(_summary_error(prefix, "surface_manifest.entries must be a non-empty list"))
        return errors

    entry_count = manifest.get("entry_count")
    if entry_count is not None and entry_count != len(entries):
        errors.append(
            _summary_error(
                prefix,
                f"surface_manifest.entry_count must match entries length {len(entries)}",
            )
        )

    for index, raw_entry in enumerate(entries):
        entry_prefix = f"{prefix}.surface_manifest.entries[{index}]"
        if not isinstance(raw_entry, Mapping):
            errors.append(_summary_error(entry_prefix, "must be an object"))
            continue
        if raw_entry.get("ok", True) is not True:
            errors.append(_summary_error(entry_prefix, "ok must be true when present"))
        if raw_entry.get("failures") not in (None, []):
            errors.append(_summary_error(entry_prefix, "failures must be empty"))
        if raw_entry.get("collision_expected") is True:
            line_ids = raw_entry.get("line_ids")
            if not isinstance(line_ids, list) or not line_ids:
                errors.append(
                    _summary_error(
                        entry_prefix,
                        "collision-expected entries must list collision line_ids",
                    )
                )
        if raw_entry.get("visual_expected") is True and raw_entry.get("collision_expected") is True:
            edge_error = raw_entry.get("edge_error")
            if not isinstance(edge_error, (int, float)) or isinstance(edge_error, bool):
                errors.append(_summary_error(entry_prefix, "edge_error must be numeric"))
            elif abs(float(edge_error)) > 0.001:
                errors.append(
                    _summary_error(
                        entry_prefix,
                        f"edge_error must be <= 0.001, got {edge_error!r}",
                    )
                )
    return errors


def validate_stage_package_summary(
    summary: Mapping[str, object], *, iso_path: Path | None = None
) -> None:
    """Reject stale or non-package summaries before probing package ISOs.

    Package runtime dispatch is SSS-slot keyed.  Stale artifacts that use
    synthetic load IDs can enter the Training match scene while failing to
    spawn fighters, so probes must refuse those summaries up front.
    """

    errors: list[str] = []
    if summary.get("schema") != PACKAGE_STAGE_BUILD_SCHEMA:
        errors.append(
            f"schema must be {PACKAGE_STAGE_BUILD_SCHEMA!r}, got {summary.get('schema')!r}"
        )
    build_provenance = summary.get("build_provenance")
    if build_provenance is not None:
        if not isinstance(build_provenance, Mapping):
            errors.append("build_provenance must be an object")
        else:
            expected_build_id = build_summary_id(summary)
            actual_build_id = build_provenance.get("build_id")
            if actual_build_id != expected_build_id:
                errors.append(
                    "build_provenance.build_id "
                    f"{actual_build_id!r} does not match actual {expected_build_id!r}"
                )

    if iso_path is not None:
        output_iso = summary.get("output_iso")
        resolved_iso = iso_path.expanduser().resolve()
        if not isinstance(output_iso, str) or not output_iso:
            errors.append("output_iso is missing")
        elif Path(output_iso).expanduser().resolve() != resolved_iso:
            errors.append(f"output_iso {output_iso!r} does not match {str(resolved_iso)!r}")

        output_iso_file = summary.get("output_iso_file")
        if not isinstance(output_iso_file, Mapping):
            errors.append("output_iso_file manifest is missing")
        elif not resolved_iso.is_file():
            errors.append(f"output ISO does not exist: {resolved_iso}")
        else:
            actual = file_manifest(resolved_iso)
            for field in ("size", "sha1"):
                expected = output_iso_file.get(field)
                if expected in (None, ""):
                    errors.append(f"output_iso_file.{field} is missing")
                elif expected != actual[field]:
                    errors.append(
                        f"output_iso_file.{field} {expected!r} does not match "
                        f"actual {actual[field]!r}"
                    )

    stages = summary.get("stages")
    if not isinstance(stages, list) or not stages:
        errors.append("stages must be a non-empty list")
        stages = []

    seen_slots: set[int] = set()
    for index, raw_stage in enumerate(stages):
        prefix = f"stages[{index}]"
        if not isinstance(raw_stage, Mapping):
            errors.append(_summary_error(prefix, "must be an object"))
            continue
        slot_index = raw_stage.get("slot_index")
        if not isinstance(slot_index, int) or isinstance(slot_index, bool):
            errors.append(_summary_error(prefix, "slot_index must be an integer"))
            continue
        if slot_index < 0 or slot_index >= CUSTOM_PACKAGE_ENTRY_COUNT:
            errors.append(
                _summary_error(
                    prefix,
                    f"slot_index must be 0..{CUSTOM_PACKAGE_ENTRY_COUNT - 1}",
                )
            )
        if slot_index in seen_slots:
            errors.append(_summary_error(prefix, f"duplicate slot_index {slot_index}"))
        seen_slots.add(slot_index)

        external_stage_id = raw_stage.get("external_stage_id")
        external_stage = (
            external_stage_catalog.external_stage_catalog()["by_id"].get(external_stage_id)
            if isinstance(external_stage_id, str)
            else None
        )
        if external_stage_id is not None and external_stage is None:
            errors.append(
                _summary_error(prefix, f"unknown external_stage_id {external_stage_id!r}")
            )
        expected_dat_name = CUSTOM_STAGE_PACKAGE_FILENAME_TEMPLATE.format(slot_index)
        expected_dat_path = f"/{expected_dat_name}"
        if raw_stage.get("custom_dat_name") != expected_dat_name:
            errors.append(
                _summary_error(
                    prefix,
                    f"custom_dat_name must be {expected_dat_name!r}, "
                    f"got {raw_stage.get('custom_dat_name')!r}",
                )
            )
        if raw_stage.get("custom_dat_path") != expected_dat_path:
            errors.append(
                _summary_error(
                    prefix,
                    f"custom_dat_path must be {expected_dat_path!r}, "
                    f"got {raw_stage.get('custom_dat_path')!r}",
                )
            )
        if external_stage is not None:
            expected_runtime_target = str(external_stage["main_file"]["iso_path"])
            if raw_stage.get("runtime_target_name") != expected_runtime_target:
                errors.append(
                    _summary_error(
                        prefix,
                        f"runtime_target_name must preserve the external source "
                        f"filename {expected_runtime_target!r}, got "
                        f"{raw_stage.get('runtime_target_name')!r}",
                    )
                )
            if raw_stage.get("external_compatibility_status") != "playable":
                errors.append(
                    _summary_error(
                        prefix,
                        "external_compatibility_status must be 'playable'",
                    )
                )
            if (
                raw_stage.get("external_runtime_contract")
                != external_stage["native_runtime_contract"]
            ):
                errors.append(
                    _summary_error(
                        prefix,
                        "external_runtime_contract does not match the checked "
                        "catalog contract",
                    )
                )
            if raw_stage.get("runtime_descriptor") != external_stage.get(
                "runtime_descriptor"
            ):
                errors.append(
                    _summary_error(
                        prefix,
                        "runtime_descriptor does not match the checked catalog "
                        "contract",
                    )
                )

        stage_json = raw_stage.get("stage_json")
        load_id = raw_stage.get("load_id")
        if isinstance(stage_json, str) and stage_json:
            path = Path(stage_json).expanduser()
            if not path.is_absolute():
                path = ROOT / path
            if not path.is_file():
                errors.append(_summary_error(prefix, f"stage_json does not exist: {path}"))
            else:
                try:
                    expected_load_id = package_load_id_for_stage_data(
                        json.loads(path.read_text())
                    )
                except Exception as exc:  # noqa: BLE001 - report summary validation context.
                    errors.append(_summary_error(prefix, str(exc)))
                    expected_load_id = None
                if expected_load_id is not None and load_id != expected_load_id:
                    errors.append(
                        _summary_error(
                            prefix,
                            f"load_id must be natural package load ID {expected_load_id}, "
                            f"got {load_id!r}",
                        )
                    )
        elif external_stage is None:
            errors.append(_summary_error(prefix, "stage_json is missing"))
        elif load_id != int(external_stage["load_id"]):
            errors.append(
                _summary_error(
                    prefix,
                    f"load_id must be external stage load ID {external_stage['load_id']}, "
                    f"got {load_id!r}",
                )
            )

        collision_signature = raw_stage.get("collision_signature")
        if external_stage is None:
            errors.extend(
                _validate_summary_collision_signature(collision_signature, prefix=prefix)
            )
            errors.extend(
                _validate_summary_surface_manifest(
                    raw_stage.get("surface_manifest"),
                    prefix=prefix,
                )
            )
        dat_validation = raw_stage.get("dat_validation")
        if isinstance(dat_validation, Mapping):
            dat_collision_signature = dat_validation.get("collision_signature")
            if isinstance(dat_collision_signature, Mapping) and isinstance(
                collision_signature, Mapping
            ):
                expected = _collision_signature_identity(collision_signature)
                observed = _collision_signature_identity(dat_collision_signature)
                if observed != expected:
                    errors.append(
                        _summary_error(
                            prefix,
                            "dat_validation.collision_signature does not match "
                            "collision_signature",
                        )
                    )

    dol_patch = summary.get("dol_patch")
    if not isinstance(dol_patch, Mapping):
        errors.append("dol_patch is missing")
    else:
        assignments = dol_patch.get("assignments")
        if not isinstance(assignments, list) or not assignments:
            errors.append("dol_patch.assignments must be a non-empty list")
        else:
            for index, assignment in enumerate(assignments):
                prefix = f"dol_patch.assignments[{index}]"
                if not isinstance(assignment, Mapping):
                    errors.append(_summary_error(prefix, "must be an object"))
                    continue
                if assignment.get("load_id_runtime_entries") is not False:
                    errors.append(
                        _summary_error(
                            prefix,
                            "load_id_runtime_entries must be false for package builds",
                        )
                    )

    if errors:
        raise RuntimeError("invalid stage package summary:\n  - " + "\n  - ".join(errors))


def resolve_base_iso(base_iso: Path | None) -> Path:
    try:
        return build_decomp_iso.resolve_base_iso(base_iso)
    except SystemExit as error:
        raise RuntimeError(str(error)) from error


def default_offsets_path() -> Path:
    if DEFAULT_OFFSETS.is_file():
        return DEFAULT_OFFSETS
    probe_offsets = ROOT / ".runtime/artifacts/agent-offsets.probe.json"
    if probe_offsets.is_file():
        return probe_offsets
    return DEFAULT_OFFSETS


def build_stage_iso(
    *,
    stage_json: Path,
    dat_output: Path,
    output_iso: Path,
    base_iso: Path | None,
    dol_path: Path,
    offsets_path: Path,
    raw_dir: Path,
    refresh_raw: bool = False,
    dry_run: bool = False,
) -> dict:
    base_iso = resolve_base_iso(base_iso)
    stage_json = stage_json.expanduser().resolve()
    dat_output = dat_output.expanduser().resolve()
    output_iso = output_iso.expanduser().resolve()
    dol_path = dol_path.expanduser().resolve()
    offsets_path = offsets_path.expanduser().resolve()
    raw_dir = raw_dir.expanduser().resolve()

    if not stage_json.is_file():
        raise RuntimeError(f"Stage JSON does not exist: {stage_json}")
    if not dol_path.is_file():
        raise RuntimeError(f"Custom-loader DOL does not exist: {dol_path}")
    if not offsets_path.is_file():
        raise RuntimeError(f"Offsets file does not exist: {offsets_path}")

    costumes = character_skin_catalog.support_files()
    extracted = ensure_raw_assets(base_iso, raw_dir, refresh=refresh_raw)
    stage_data, dat_validation = build_stage_dat(stage_json, dat_output, raw_dir)
    assignment = make_single_stage_assignment(stage_data, dat_output)
    assignment["stage_json"] = stage_json
    assignment["stage_slug"] = stage_json.stem
    assignment["music_playlist"] = stage_music_playlist(stage_json)
    assignment["menu_icon"], assignment["menu_name"] = compact_stage_menu_label(
        str(assignment["stage_name"]), stage_json.stem
    )
    assignment["menu_color"] = stage_menu_color(str(assignment["stage_name"]), stage_json.stem)
    assignment["menu_style"] = stage_menu_style(str(assignment["stage_name"]), stage_json.stem)
    thumbnail = attach_stage_thumbnail(assignment, stage_json, stage_data)
    surface_manifest, _generated_collision_signature = stage_collision_contract(stage_data)
    collision_signature = dat_validation.get("collision_signature") or _generated_collision_signature

    with tempfile.TemporaryDirectory(prefix="stage-builder-dol-") as temp_dir:
        patched_dol = Path(temp_dir) / "main.stage-builder.dol"
        dol_patch = patch_dol_for_single_stage(dol_path, offsets_path, assignment, patched_dol)
        iso_patch = build_decomp_iso.build_iso_patch_summary(
            base_iso=base_iso,
            dol_path=patched_dol,
            output_iso=output_iso,
            dry_run=dry_run,
            offsets_path=offsets_path,
        )

    installed: list[dict] = []
    if not dry_run:
        installed = append_custom_stage_files(output_iso, [assignment, *costumes])
    verify_final_nintendont_compatibility(
        base_iso=base_iso,
        output_iso=output_iso,
        iso_patch=iso_patch,
        dry_run=dry_run,
    )
    stage_json_file = file_manifest(stage_json)
    dat_file = file_manifest(dat_output)
    installed_summary = installed_by_slot(installed).get(int(assignment["slot_index"]))
    output_offsets = build_decomp_iso.output_offsets_sidecar_path(output_iso)

    summary = {
        "schema": SINGLE_STAGE_BUILD_SCHEMA,
        "character_skins": character_skin_catalog.manifest(installed),
        "character_skin_support": character_skin_catalog.support_manifest(installed),
        "stage_json": str(stage_json),
        "stage_json_file": stage_json_file,
        "thumbnail": thumbnail,
        "stage_name": assignment["stage_name"],
        "dat_path": str(dat_output),
        "dat_file": dat_file,
        "dat_size": assignment["dat_size"],
        "dat_validation": dat_validation,
        "surface_manifest": surface_manifest,
        "collision_signature": collision_signature,
        "base_iso": str(base_iso),
        "output_iso": str(output_iso),
        "offsets": str(offsets_path),
        "output_offsets": str(output_offsets),
        **output_build_files(
            base_iso=base_iso,
            output_iso=output_iso,
            offsets_path=offsets_path,
            output_offsets=output_offsets,
        ),
        "raw_dir": str(raw_dir),
        "raw_extracted": extracted,
        "dry_run": dry_run,
        "assignment": assignment_summary(assignment),
        "iso_dat": {
            "path": assignment["custom_dat_path"],
            "offset": installed_summary.get("installed_file_offset")
            if installed_summary
            else None,
            "size": installed_summary.get("installed_file_size")
            if installed_summary
            else None,
            "sha1": installed_summary.get("installed_payload_sha1")
            if installed_summary
            else None,
            "deduped": installed_summary.get("deduped_payload")
            if installed_summary
            else None,
        },
        "dol_patch": dol_patch,
        "iso_patch": iso_patch,
        "installed": [installed_assignment_summary(entry) for entry in installed],
    }
    return summary


def build_tournament_stage_iso(
    *,
    slot_stage_json: Mapping[str, Path | str | None],
    dat_output_dir: Path,
    output_iso: Path,
    base_iso: Path | None,
    dol_path: Path,
    offsets_path: Path,
    raw_dir: Path,
    refresh_raw: bool = False,
    dry_run: bool = False,
) -> dict:
    base_iso = resolve_base_iso(base_iso)
    dat_output_dir = dat_output_dir.expanduser().resolve()
    output_iso = output_iso.expanduser().resolve()
    dol_path = dol_path.expanduser().resolve()
    offsets_path = offsets_path.expanduser().resolve()
    raw_dir = raw_dir.expanduser().resolve()

    if not dol_path.is_file():
        raise RuntimeError(f"Custom-loader DOL does not exist: {dol_path}")
    if not offsets_path.is_file():
        raise RuntimeError(f"Offsets file does not exist: {offsets_path}")

    extracted = ensure_raw_assets(base_iso, raw_dir, refresh=refresh_raw)
    dat_output_dir.mkdir(parents=True, exist_ok=True)

    slots_by_id = {str(slot["slot_id"]): slot for slot in tournament_stage_slots()}
    assignments: list[dict] = []
    stage_summaries: list[dict] = []
    for slot in tournament_stage_slots():
        slot_id = str(slot["slot_id"])
        stage_json_value = slot_stage_json.get(slot_id)
        if stage_json_value is None or str(stage_json_value) == "":
            continue
        stage_json = Path(stage_json_value).expanduser().resolve()
        if not stage_json.is_file():
            raise RuntimeError(f"Stage JSON does not exist for {slot_id}: {stage_json}")

        dat_output = dat_output_dir / f"{slot_id}-{stage_json.stem}.dat"
        stage_data, dat_validation = build_stage_dat(stage_json, dat_output, raw_dir)
        assignment = make_stage_assignment(stage_data, dat_output, slots_by_id[slot_id])
        stage_slug = stage_slug_for_stage_json(stage_json)
        assignment["stage_json"] = stage_json
        assignment["stage_slug"] = stage_slug
        assignment["music_playlist"] = stage_music_playlist(stage_json)
        assignment["menu_icon"], assignment["menu_name"] = compact_stage_menu_label(
            str(assignment["stage_name"]), stage_json.stem
        )
        assignment["menu_color"] = stage_menu_color(str(assignment["stage_name"]), stage_json.stem)
        assignment["menu_style"] = stage_menu_style(str(assignment["stage_name"]), stage_json.stem)
        thumbnail = attach_stage_thumbnail(assignment, stage_json, stage_data)
        surface_manifest, _generated_collision_signature = stage_collision_contract(stage_data)
        collision_signature = dat_validation.get("collision_signature") or _generated_collision_signature
        assignments.append(assignment)
        stage_summaries.append(
            {
                "stage_name": assignment["stage_name"],
                "stage_slug": stage_slug,
                "stage_relative_path": f"{stage_slug}.json",
                "thumbnail": thumbnail,
                "menu_icon": assignment["menu_icon"],
                "menu_name": assignment["menu_name"],
                "menu_color": assignment["menu_color"],
                "menu_style": assignment["menu_style"],
                "stage_json": str(stage_json),
                "dat_path": str(dat_output),
                "dat_size": assignment["dat_size"],
                "dat_validation": dat_validation,
                "surface_manifest": surface_manifest,
                "collision_signature": collision_signature,
                "slot_id": assignment["slot_id"],
                "slot_label": assignment["slot_label"],
                "slot_index": assignment["slot_index"],
                "load_id": assignment["load_id"],
                "custom_dat_name": assignment["custom_dat_name"],
                "custom_dat_path": assignment["custom_dat_path"],
                "runtime_stage_id": assignment["runtime_stage_id"],
                "physical_stage_id": assignment["physical_stage_id"],
                "motion_platforms": assignment.get("motion_platforms", []),
                "music_playlist": assignment.get("music_playlist", []),
            }
        )

    if not assignments:
        raise RuntimeError("No tournament stages were selected")

    costumes = character_skin_catalog.support_files()
    with tempfile.TemporaryDirectory(prefix="stage-builder-dol-") as temp_dir:
        patched_dol = Path(temp_dir) / "main.stage-builder-tournament.dol"
        dol_patch = patch_dol_for_stage_assignments(
            dol_path,
            offsets_path,
            assignments,
            patched_dol,
            autostart_single_slot=False,
        )
        iso_patch = build_decomp_iso.build_iso_patch_summary(
            base_iso=base_iso,
            dol_path=patched_dol,
            output_iso=output_iso,
            dry_run=dry_run,
            offsets_path=offsets_path,
        )

    installed: list[dict] = []
    if not dry_run:
        installed = append_custom_stage_files(output_iso, [*assignments, *costumes])
    verify_final_nintendont_compatibility(
        base_iso=base_iso,
        output_iso=output_iso,
        iso_patch=iso_patch,
        dry_run=dry_run,
    )
    add_installed_stage_manifests(stage_summaries, installed)
    output_offsets = build_decomp_iso.output_offsets_sidecar_path(output_iso)

    return finalize_build_summary({
        "schema": TOURNAMENT_STAGE_BUILD_SCHEMA,
        "character_skins": character_skin_catalog.manifest(installed),
        "character_skin_support": character_skin_catalog.support_manifest(installed),
        "stage_count": len(assignments),
        "stages": stage_summaries,
        "base_iso": str(base_iso),
        "output_iso": str(output_iso),
        "offsets": str(offsets_path),
        "output_offsets": str(output_offsets),
        **output_build_files(
            base_iso=base_iso,
            output_iso=output_iso,
            offsets_path=offsets_path,
            output_offsets=output_offsets,
        ),
        "raw_dir": str(raw_dir),
        "raw_extracted": extracted,
        "dry_run": dry_run,
        "dol_patch": dol_patch,
        "iso_patch": iso_patch,
        "installed": [installed_assignment_summary(entry) for entry in installed],
    })


def _publish_iso_candidate(candidate: Path, output: Path) -> None:
    """Commit the small offsets sidecar first and the complete ISO last.

    Until the last atomic replace succeeds, an exception restores the previous
    sidecar. No extra copy of the large previous ISO is needed.
    """
    candidate_offsets = build_decomp_iso.output_offsets_sidecar_path(candidate)
    output_offsets = build_decomp_iso.output_offsets_sidecar_path(output)
    if not candidate.is_file() or not candidate_offsets.is_file():
        raise RuntimeError("Package build did not produce its candidate ISO and offsets")
    backup = candidate.parent / "previous-offsets.json"
    had_offsets = output_offsets.exists()
    if had_offsets:
        shutil.copy2(output_offsets, backup)
    sidecar_published = False
    try:
        candidate_offsets.replace(output_offsets)
        sidecar_published = True
        candidate.replace(output)
    except BaseException as error:
        if sidecar_published:
            try:
                if had_offsets:
                    backup.replace(output_offsets)
                else:
                    output_offsets.unlink(missing_ok=True)
            except BaseException as rollback_error:
                raise build_publication.PublicationRollbackError(
                    candidate.parent, error,
                    [f"{output_offsets} from {backup if had_offsets else 'absent file'}: {rollback_error}"],
                ) from error
        raise


def _transactional_package_iso(function):
    @wraps(function)
    def wrapped(*, output_iso, **kwargs):
        if kwargs.get("dry_run", False):
            return function(output_iso=output_iso, **kwargs)
        output = Path(output_iso).expanduser().resolve()
        base = resolve_base_iso(kwargs.get("base_iso"))
        source_paths = {base, Path(kwargs["dol_path"]).expanduser().resolve(),
                        Path(kwargs["offsets_path"]).expanduser().resolve()}
        final_offsets = build_decomp_iso.output_offsets_sidecar_path(output)
        if output in source_paths or final_offsets in source_paths:
            raise RuntimeError("Package output must not overwrite a source ISO, DOL, or offsets")
        output.parent.mkdir(parents=True, exist_ok=True)
        with build_publication.PublicationWorkspace(output.parent, prefix=f".{output.name}-build-") as workspace:
            candidate = workspace.root / output.name
            with build_artifact_cache.session() as cache:
                summary = function(output_iso=candidate, **{**kwargs, "base_iso": base})
                replacements = {
                    str(candidate): str(output),
                    str(build_decomp_iso.output_offsets_sidecar_path(candidate)): str(final_offsets),
                }

                def final_paths(value):
                    if isinstance(value, dict):
                        return {key: final_paths(item) for key, item in value.items()}
                    if isinstance(value, list):
                        return [final_paths(item) for item in value]
                    return replacements.get(value, value) if isinstance(value, str) else value

                summary = finalize_build_summary(final_paths(summary))
                cache.check_inputs()
                _publish_iso_candidate(candidate, output)
                return summary
    return wrapped


def package_stage_assignment(
    stage_json: Path, stage_data: dict, dat_path: Path, slot: Mapping[str, object],
    identity: Mapping[str, object], index: int, *, used_icons: set[str], used_names: set[str],
) -> dict:
    """The complete table entry for one compiled stage in a package slot."""
    template_id = identity.get("protected_template")
    slot = {**slot, "load_id": package_load_id_for_stage_data(stage_data)}
    assignment = make_stage_assignment(stage_data, dat_path, slot, meta_runtime=bool(identity))
    assignment.update(identity)
    assignment["hidden_template"] = bool(template_id)
    apply_package_custom_stage_path(assignment)
    assignment["runtime_stage_id"] = CUSTOM_HOST_INTERNAL_STAGE_ID
    assignment["stage_json"] = stage_json
    assignment["stage_slug"] = stage_slug_for_stage_json(stage_json)
    assignment["music_playlist"] = stage_music_playlist(stage_json)
    menu_icon, menu_name = compact_stage_menu_label(str(assignment["stage_name"]), stage_json.stem)
    assignment["menu_icon"], assignment["menu_name"] = unique_package_menu_label(
        menu_icon, menu_name, package_index=index, used_icons=used_icons,
        used_names=used_names, hidden=bool(template_id),
    )
    assignment["menu_color"] = stage_menu_color(str(assignment["stage_name"]), stage_json.stem, index)
    assignment["menu_style"] = stage_menu_style(str(assignment["stage_name"]), stage_json.stem, index)
    assignment["package_index"] = index
    attach_stage_thumbnail(assignment, stage_json, stage_data)
    return assignment


@_transactional_package_iso
@build_artifact_cache.cached_build
def build_stage_package_iso(
    *,
    stage_json_paths: Iterable[Path | str],
    dat_output_dir: Path,
    output_iso: Path,
    base_iso: Path | None,
    dol_path: Path,
    offsets_path: Path,
    raw_dir: Path,
    refresh_raw: bool = False,
    dry_run: bool = False,
    apply_ucf: bool = True,
    unlock_all_characters: bool = True,
    unlock_all_trophies: bool = True,
    boot_to_vs_css: bool = True,
    disable_items: bool = True,
    disable_rumble: bool = True,
    tournament_stocks: int = 4,
    tournament_timer_minutes: int = 8,
    preserve_input_order: bool = False,
    include_original_tournament_stages: bool = False,
    external_stage_ids: Iterable[str] = (),
    external_stage_music: Mapping[str, object] | None = None,
    autostart_single_slot: bool = False,
    enable_runtime_editor: bool = False,
    meta_stage_identities: Iterable[Mapping[str, object]] | None = None,
    meta_stage_packages: Iterable[bytes] | None = None,
    stock_only: bool = False,
) -> dict:
    base_iso = resolve_base_iso(base_iso)
    dat_output_dir = dat_output_dir.expanduser().resolve()
    output_iso = output_iso.expanduser().resolve()
    dol_path = dol_path.expanduser().resolve()
    offsets_path = offsets_path.expanduser().resolve()
    raw_dir = raw_dir.expanduser().resolve()

    if not dol_path.is_file():
        raise RuntimeError(f"Custom-loader DOL does not exist: {dol_path}")
    if not offsets_path.is_file():
        raise RuntimeError(f"Offsets file does not exist: {offsets_path}")

    stage_jsons = [Path(value).expanduser().resolve() for value in stage_json_paths]
    identities = ([stage_catalog_identity(entry) for entry in meta_stage_identities]
                  if meta_stage_identities is not None else [])
    packages = list(meta_stage_packages) if meta_stage_packages is not None else []
    if meta_stage_packages is not None:
        if (not enable_runtime_editor or len(packages) != len(stage_jsons)
                or len(identities) != len(stage_jsons)):
            raise RuntimeError("GRCS visual contracts require matching editable package identities")
        for package, identity in zip(packages, identities, strict=True):
            if hashlib.sha1(package).hexdigest() != identity["package_sha1"]:
                raise RuntimeError("GRCS visual contract package differs from its catalog identity")
    if len({entry["stage_id"] for entry in identities}) != len(identities):
        raise RuntimeError("Editable stages must have unique GRCS stage identities")
    if identities and (len(identities) != len(stage_jsons) or not preserve_input_order):
        raise RuntimeError("Stage catalog identities require matching preserved package order")
    protected_count = sum(bool(entry["protected_template"]) for entry in identities)
    if (any(entry["protected_template"] in NEUTRAL_TEMPLATE_IDS for entry in identities)
            and not include_original_tournament_stages):
        raise RuntimeError("Protected templates require the original tournament tiles")
    external_stage_ids = tuple(external_stage_ids)
    if stock_only and (external_stage_ids or external_stage_music):
        raise ValueError("Stock profile cannot select external stages or music")
    external_stages = [] if stock_only else selected_stages_with_skins(
        external_stage_ids, include_originals=include_original_tournament_stages)
    randomized_music = music_catalog.randomized_runtime_pool()
    if stock_only:
        randomized_music = [entry for entry in randomized_music if entry["track"].startswith("melee:")]
    pruned_retail_filenames = () if stock_only else RANDOMIZED_MUSIC_RETAIL_PRUNE_FILENAMES
    skin_count = sum(bool(stage.get("skin_of")) for stage in external_stages)
    selected_external_ids = {str(stage["id"]) for stage in external_stages}
    for entry in identities:
        template_id = entry["protected_template"]
        if template_id in EXTERNAL_TEMPLATE_SOURCES and template_id not in selected_external_ids:
            raise RuntimeError(f"Protected imported template requires its original stage: {template_id}")
    external_stage_music = dict(external_stage_music or {})
    if not stage_jsons and not external_stages:
        raise RuntimeError("No custom or imported stages were selected")
    if not preserve_input_order:
        stage_jsons = order_stage_jsons_for_package(stage_jsons)

    slots = dynamic_stage_slots(
        include_original_tournament_stages=include_original_tournament_stages
    )
    hidden_entries = {hidden_template_slot(str(entry["protected_template"]))["slot_index"]
                      for entry in identities if entry["protected_template"]}
    slots = [slot for slot in slots if slot["slot_index"] not in hidden_entries]
    if len(stage_jsons) - protected_count + len(external_stages) > len(slots):
        raise RuntimeError(
            f"Selected {len(stage_jsons)} custom and {len(external_stages)} "
            f"imported stages, but the current SSS package supports "
            f"{len(slots)} combined stages"
        )

    extracted = ensure_raw_assets(base_iso, raw_dir, refresh=refresh_raw)
    external_by_id = {stage["id"]: stage for stage in external_stages}
    for skin in external_stages:
        parent_id = skin.get("skin_of")
        if parent_id:
            parent_dat = (raw_dir / ORIGINAL_SKIN_DAT_NAMES[parent_id]
                          if parent_id in ORIGINAL_SKIN_DAT_NAMES
                          else Path(external_by_id[parent_id]["main_file"]["source_path"]))
            stage_skin_catalog.verify_skin_equivalence(
                parent_dat, Path(skin["main_file"]["source_path"]))
    dat_output_dir.mkdir(parents=True, exist_ok=True)
    original_sss_thumbnails = (
        extract_original_tournament_sss_thumbnails(raw_dir / "MnSlMap.usd")
        if include_original_tournament_stages
        else {}
    )

    assignments: list[dict] = []
    support_file_assignments: list[dict] = [] if stock_only else character_skin_catalog.support_files()
    stage_summaries: list[dict] = []
    used_menu_icons: set[str] = set()
    used_menu_names: set[str] = set()
    dynamic_slot_index = 0
    for index, stage_json in enumerate(stage_jsons):
        if not stage_json.is_file():
            raise RuntimeError(f"Stage JSON does not exist: {stage_json}")

        dat_output = dat_output_dir / f"{index + 1:02d}-{stage_json.stem}.dat"
        stage_slug = stage_slug_for_stage_json(stage_json)
        stage_build_options = (
            {"enable_runtime_editor": True}
            if enable_runtime_editor
            else {}
        )
        if packages:
            stage_build_options["runtime_editor_package"] = packages[index]
        stage_data, dat_validation = build_stage_dat(
            stage_json,
            dat_output,
            raw_dir,
            **stage_build_options,
        )
        identity = identities[index] if identities else {}
        template_id = identity.get("protected_template")
        if template_id:
            slot = hidden_template_slot(str(template_id))
        else:
            slot = slots[dynamic_slot_index]
            dynamic_slot_index += 1
        assignment = package_stage_assignment(
            stage_json, stage_data, dat_output, slot, identity, index,
            used_icons=used_menu_icons, used_names=used_menu_names)
        if stock_only and any(not track["track"].startswith("melee:") for track in assignment["music_playlist"]):
            raise ValueError("Stock stage references imported music")
        thumbnail = assignment["thumbnail"]
        surface_manifest, _generated_collision_signature = stage_collision_contract(stage_data)
        collision_signature = dat_validation.get("collision_signature") or _generated_collision_signature
        assignments.append(assignment)
        merge_runtime_editor_palette_install_entries(
            support_file_assignments,
            dat_validation.get("runtime_editor_palette_assets", []),
            assignment,
        )
        stage_summary = {
            "package_index": index,
            "stage_name": assignment["stage_name"],
            "stage_slug": stage_slug,
            "stage_relative_path": f"{stage_slug}.json",
            "menu_icon": assignment["menu_icon"],
            "menu_name": assignment["menu_name"],
            "menu_color": assignment["menu_color"],
            "menu_style": assignment["menu_style"],
            "stage_json": str(stage_json),
            "dat_path": str(dat_output),
            "dat_size": assignment["dat_size"],
            "dat_validation": dat_validation,
            "surface_manifest": surface_manifest,
            "collision_signature": collision_signature,
            "slot_id": assignment["slot_id"],
            "slot_label": assignment["slot_label"],
            "slot_index": assignment["slot_index"],
            "page_index": assignment["page_index"],
            "visible_slot_index": assignment["visible_slot_index"],
            "display_index": assignment["display_index"],
            "load_id": assignment["load_id"],
            "custom_dat_name": assignment["custom_dat_name"],
            "custom_dat_path": assignment["custom_dat_path"],
            "runtime_stage_id": assignment["runtime_stage_id"],
            "physical_stage_id": assignment["physical_stage_id"],
            "runtime_target_name": assignment["runtime_target_name"],
            "motion_platforms": assignment.get("motion_platforms", []),
            "music_playlist": assignment.get("music_playlist", []),
            "thumbnail": thumbnail,
            "runtime_editor_enabled": enable_runtime_editor,
            "catalog_identity": identity,
            "hidden_template": bool(template_id),
            "protected_template": template_id or "",
            "duplication_source_slot": (protected_template_slot(str(template_id))["slot_index"]
                                        if template_id in NEUTRAL_TEMPLATE_IDS and template_id != "pokemon_stadium" else None),
            "source_logical_id": identity.get("stage_id"),
            "legacy_copy_source_only": template_id == "pokemon_stadium",
        }
        stage_summaries.append(stage_summary)

    imported_menu_labels: dict[str, tuple[set[str], set[str]]] = {}
    for external_index, external_stage in enumerate(external_stages):
        assignment_index = dynamic_slot_index + external_index
        assignment = make_external_stage_assignment(
            external_stage, slots[assignment_index]
        )
        # Qualify source identity above, prepare reviewed animation corrections,
        # then preserve its graphics bytes in console-aligned storage. Every
        # external scene takes this path; Dolphin acceptance cannot waive GX.
        animation_dat = dat_output_dir / f"external-{external_stage['id']}-animation.dat"
        animation_loops = stage_animation_loops.prepare_file(
            str(external_stage["id"]), Path(assignment["dat_path"]), animation_dat)
        prepared_dat = dat_output_dir / f"external-{external_stage['id']}.dat"
        graphics_storage = stage_gx_storage.prepare_file(
            animation_dat, prepared_dat)
        assignment["dat_path"] = prepared_dat
        assignment["dat_size"] = prepared_dat.stat().st_size
        assignment["hidden_skin"] = bool(external_stage.get("skin_of"))
        assignment["skin_of"] = external_stage.get("skin_of") or None
        assignment["skin_theme"] = external_stage.get("skin_theme")
        assignment["music_playlist"] = external_stage_music_playlist(
            str(external_stage["id"]), external_stage_music
        )
        folder_icons, folder_names = imported_menu_labels.setdefault(
            assignment["folder_id"], (set(), set()))
        assignment["menu_icon"], assignment["menu_name"] = unique_package_menu_label(
            str(assignment["menu_icon"]),
            str(assignment["menu_name"]),
            package_index=assignment_index,
            used_icons=folder_icons,
            used_names=folder_names,
            hidden=assignment["hidden_skin"],
        )
        assignment["menu_color"] = stage_menu_color(
            str(assignment["stage_name"]),
            str(assignment["external_stage_id"]),
            assignment_index,
        )
        assignment["menu_style"] = stage_menu_style(
            str(assignment["stage_name"]),
            str(assignment["external_stage_id"]),
            assignment_index,
        )
        thumbnail_path = Path(external_stage["thumbnail_path"])
        thumbnail_payload = encode_thumbnail_cmpr(thumbnail_path)
        thumbnail = thumbnail_manifest_for_payload(
            thumbnail_path, thumbnail_payload
        )
        assignment["thumbnail"] = thumbnail
        assignment["thumbnail_cmpr"] = thumbnail_payload
        assignments.append(assignment)
        merge_external_stage_install_entries(
            support_file_assignments,
            external_stage_install_entries(external_stage, assignment),
        )
        stage_summaries.append(
            {
                "package_index": None,
                "stage_name": assignment["stage_name"],
                "stage_slug": assignment["stage_slug"],
                "stage_relative_path": None,
                "external_stage_id": assignment["external_stage_id"],
                "hidden_skin": assignment["hidden_skin"],
                "skin_of": assignment["skin_of"],
                "skin_theme": assignment["skin_theme"],
                "external_source": assignment["external_source"],
                "external_kind": assignment["external_kind"],
                "external_compatibility_status": assignment[
                    "external_compatibility_status"
                ],
                "external_runtime_contract": assignment[
                    "external_runtime_contract"
                ],
                "runtime_descriptor": assignment["runtime_descriptor"],
                "source_manifest": external_stage["source_manifest"],
                "graphics_storage": graphics_storage,
                "animation_loops": animation_loops,
                "menu_icon": assignment["menu_icon"],
                "menu_name": assignment["menu_name"],
                "menu_color": assignment["menu_color"],
                "menu_style": assignment["menu_style"],
                "dat_path": str(assignment["dat_path"]),
                "dat_size": assignment["dat_size"],
                "slot_id": assignment["slot_id"],
                "slot_label": assignment["slot_label"],
                "slot_index": assignment["slot_index"],
                "page_index": assignment["page_index"],
                "visible_slot_index": assignment["visible_slot_index"],
                "display_index": assignment["display_index"],
                "load_id": assignment["load_id"],
                "custom_dat_name": assignment["custom_dat_name"],
                "custom_dat_path": assignment["custom_dat_path"],
                "runtime_stage_id": assignment["runtime_stage_id"],
                "physical_stage_id": assignment["physical_stage_id"],
                "runtime_target_name": assignment["runtime_target_name"],
                "motion_platforms": [],
                "music_playlist": assignment["music_playlist"],
                "thumbnail": thumbnail,
            }
        )

    skin_parents = skin_parent_entries(assignments, ORIGINAL_TOURNAMENT_SSS_ENTRIES
                                      if include_original_tournament_stages else ())
    for stage_summary in stage_summaries:
        if stage_summary.get("hidden_skin"):
            stage_summary["skin_parent_entry"] = skin_parents[stage_summary["slot_index"]]
        template_id = stage_summary.get("protected_template")
        if template_id in EXTERNAL_TEMPLATE_SOURCES:
            original = protected_template_slot(template_id, assignments)
            stage_summary["duplication_source_slot"] = original["slot_index"]
            stage_summary["source_logical_id"] = stage_catalog_order_id(original)
            if original.get("hidden_skin"):
                parent = skin_parents[original["slot_index"]]
                siblings = sorted(child for child, owner in skin_parents.items() if owner == parent)
                stage_summary["duplication_parent_slot"] = parent
                stage_summary["duplication_skin_index"] = siblings.index(original["slot_index"]) + 1

    support_file_assignments.extend(
        music_support_file_assignments(
            assignments,
            support_file_assignments,
            include_randomized_pool=not stock_only,
        )
    )

    with tempfile.TemporaryDirectory(prefix="stage-builder-dol-") as temp_dir:
        patched_dol = Path(temp_dir) / "main.stage-builder-package.dol"
        dol_patch = patch_dol_for_stage_assignments(
            dol_path,
            offsets_path,
            assignments,
            patched_dol,
            autostart_single_slot=autostart_single_slot,
            apply_ucf=apply_ucf,
            unlock_all_characters=unlock_all_characters,
            unlock_all_trophies=unlock_all_trophies,
            boot_to_vs_css=boot_to_vs_css,
            disable_items=disable_items,
            disable_rumble=disable_rumble,
            tournament_stocks=tournament_stocks,
            tournament_timer_minutes=tournament_timer_minutes,
            patch_load_id_runtime_entries=False,
            include_original_tournament_stages=include_original_tournament_stages,
            original_sss_thumbnail_payloads=original_sss_thumbnails,
            randomized_music_pool=randomized_music,
        )
        iso_patch = build_decomp_iso.build_iso_patch_summary(
            base_iso=base_iso,
            dol_path=patched_dol,
            output_iso=output_iso,
            dry_run=dry_run,
            offsets_path=offsets_path,
        )

    installed: list[dict] = []
    if not dry_run:
        installed = append_custom_stage_files(
            output_iso,
            [*assignments, *support_file_assignments],
            pruned_retail_filenames=pruned_retail_filenames,
        )
    verify_final_nintendont_compatibility(
        base_iso=base_iso,
        output_iso=output_iso,
        iso_patch=iso_patch,
        dry_run=dry_run,
        allowed_pruned_retail_filenames=pruned_retail_filenames,
    )
    add_installed_stage_manifests(stage_summaries, installed)
    add_installed_external_file_manifests(stage_summaries, installed)
    logical_ids = {entry["slot_index"]: stage_catalog_order_id(entry)
                   for entry in dol_patch.get("original_tournament_stages", [])}
    logical_ids.update({entry["slot_index"]: stage_catalog_order_id(entry)
                        for entry in assignments if not assignment_is_hidden(entry)})
    for entry in stage_summaries:
        if "duplication_parent_slot" in entry:
            entry["source_logical_id"] = logical_ids[entry["duplication_parent_slot"]]
    output_offsets = build_decomp_iso.output_offsets_sidecar_path(output_iso)

    return finalize_build_summary({
        "schema": PACKAGE_STAGE_BUILD_SCHEMA,
        "character_skins": [] if stock_only else character_skin_catalog.manifest(installed),
        "character_skin_support": [] if stock_only else character_skin_catalog.support_manifest(installed),
        "stage_count": len(assignments),
        "custom_stage_count": len(stage_jsons),
        "external_stage_count": len(external_stages) - skin_count,
        "skin_count": skin_count,
        "protected_template_count": protected_count,
        "hidden_template_count": protected_count,
        "original_stage_count": len(ORIGINAL_TOURNAMENT_SSS_ENTRIES)
        if include_original_tournament_stages
        else 0,
        "selectable_stage_count": len(assignments) - protected_count - skin_count
        + (
            len(ORIGINAL_TOURNAMENT_SSS_ENTRIES)
            if include_original_tournament_stages
            else 0
        ),
        "capacity": len(slots),
        "custom_stage_capacity": len(slots) - len(external_stages),
        "stages": stage_summaries,
        "base_iso": str(base_iso),
        "output_iso": str(output_iso),
        "offsets": str(offsets_path),
        "output_offsets": str(output_offsets),
        **output_build_files(
            base_iso=base_iso,
            output_iso=output_iso,
            offsets_path=offsets_path,
            output_offsets=output_offsets,
        ),
        "raw_dir": str(raw_dir),
        "raw_extracted": extracted,
        "dry_run": dry_run,
        "runtime_options": {
            "ucf": bool(apply_ucf),
            "unlock_all_characters": bool(unlock_all_characters),
            "unlock_all_trophies": bool(unlock_all_trophies),
            "boot_to_vs_css": bool(boot_to_vs_css),
            "disable_items": bool(disable_items),
            "disable_rumble": bool(disable_rumble),
            "include_original_tournament_stages": bool(
                include_original_tournament_stages
            ),
            "external_stage_ids": [stage["id"] for stage in external_stages],
            "external_stage_music": {
                str(stage_id): music_catalog.normalize_playlist(playlist)
                for stage_id, playlist in external_stage_music.items()
            },
            "randomized_stage_music_track_count": len(randomized_music),
            "tournament_stocks": tournament_stocks,
            "tournament_timer_minutes": tournament_timer_minutes,
        },
        "dol_patch": dol_patch,
        "iso_patch": iso_patch,
        "installed": [installed_assignment_summary(entry) for entry in installed],
    })


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-json", type=Path, default=DEFAULT_STAGE_JSON)
    parser.add_argument(
        "--package-stage-json",
        type=Path,
        action="append",
        default=[],
        help=(
            "Add one stage JSON to a multi-stage package ISO. Repeat for each "
            "stage; when present, package mode is used instead of --stage-json."
        ),
    )
    parser.add_argument("--dat-output", type=Path, default=DEFAULT_DAT_OUTPUT)
    parser.add_argument(
        "--dat-output-dir",
        type=Path,
        default=ROOT / ".runtime/artifacts/stage_builder_package",
        help="Directory for package DAT outputs when --package-stage-json is used.",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_ISO_OUTPUT)
    parser.add_argument("--base-iso", type=Path)
    parser.add_argument("--dol", type=Path, default=DEFAULT_DOL)
    parser.add_argument("--offsets", type=Path, default=default_offsets_path())
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--refresh-raw", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--summary-output",
        type=Path,
        help=(
            "Write the machine-readable build summary to this path. By default, "
            "non-JSON, non-dry-run builds write <output>.manifest.json."
        ),
    )
    parser.add_argument(
        "--no-summary-output",
        action="store_true",
        help="Do not write the default <output>.manifest.json sidecar.",
    )
    parser.add_argument(
        "--no-ucf",
        action="store_true",
        help="Disable UCF when building a package ISO. Package mode enables UCF by default.",
    )
    parser.add_argument(
        "--no-unlock-all-characters",
        action="store_true",
        help=(
            "Disable all-character unlock when building a package ISO. Package "
            "mode unlocks all characters by default."
        ),
    )
    parser.add_argument(
        "--no-unlock-all-trophies",
        action="store_true",
        help="Keep normal trophy ownership and unlock notices. Package mode unlocks all trophies by default.",
    )
    parser.add_argument(
        "--boot-to-vs-css",
        dest="boot_to_vs_css",
        action="store_true",
        default=True,
        help=(
            "Package mode only: boot directly to Versus character select and "
            "apply tournament stock/timer defaults. Enabled by default."
        ),
    )
    parser.add_argument(
        "--no-boot-to-vs-css",
        dest="boot_to_vs_css",
        action="store_false",
        help="Package mode only: disable direct boot to Versus character select.",
    )
    parser.add_argument(
        "--disable-items",
        dest="disable_items",
        action="store_true",
        default=True,
        help="Package mode only: set item frequency to None and turn every item off. Enabled by default.",
    )
    parser.add_argument(
        "--no-disable-items",
        dest="disable_items",
        action="store_false",
        help="Package mode only: leave item settings unchanged.",
    )
    parser.add_argument(
        "--disable-rumble",
        dest="disable_rumble",
        action="store_true",
        default=True,
        help="Package mode only: disable controller rumble for all four ports. Enabled by default.",
    )
    parser.add_argument(
        "--no-disable-rumble",
        dest="disable_rumble",
        action="store_false",
        help="Package mode only: leave controller rumble settings unchanged.",
    )
    parser.add_argument(
        "--include-original-tournament-stages",
        action="store_true",
        help=(
            "Package mode only: include exact native Battlefield, Dream Land, "
            "Yoshi's Story, Fountain of Dreams, Final Destination, and Pokemon "
            "Stadium alongside the custom stages."
        ),
    )
    parser.add_argument(
        "--include-external-stage",
        action="append",
        default=[],
        metavar="STAGE_ID",
        help=(
            "Package mode only: include one native stage from the checked-in "
            "external stage catalog. Repeat for multiple stages."
        ),
    )
    parser.add_argument(
        "--tournament-stocks",
        type=int,
        default=4,
        help="Stock count used when --boot-to-vs-css is enabled.",
    )
    parser.add_argument(
        "--tournament-timer-minutes",
        type=int,
        default=8,
        help="Stock match timer, in minutes, used when --boot-to-vs-css is enabled.",
    )
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.json:
            with contextlib.redirect_stdout(sys.stderr):
                if args.package_stage_json or args.include_external_stage:
                    summary = build_stage_package_iso(
                        stage_json_paths=args.package_stage_json,
                        dat_output_dir=args.dat_output_dir,
                        output_iso=args.output,
                        base_iso=args.base_iso,
                        dol_path=args.dol,
                        offsets_path=args.offsets,
                        raw_dir=args.raw_dir,
                        refresh_raw=args.refresh_raw,
                        dry_run=args.dry_run,
                        apply_ucf=not args.no_ucf,
                        unlock_all_characters=not args.no_unlock_all_characters,
                        unlock_all_trophies=not args.no_unlock_all_trophies,
                        boot_to_vs_css=args.boot_to_vs_css,
                        disable_items=args.disable_items,
                        disable_rumble=args.disable_rumble,
                        include_original_tournament_stages=(
                            args.include_original_tournament_stages
                        ),
                        external_stage_ids=args.include_external_stage,
                        tournament_stocks=args.tournament_stocks,
                        tournament_timer_minutes=args.tournament_timer_minutes,
                    )
                else:
                    summary = build_stage_iso(
                        stage_json=args.stage_json,
                        dat_output=args.dat_output,
                        output_iso=args.output,
                        base_iso=args.base_iso,
                        dol_path=args.dol,
                        offsets_path=args.offsets,
                        raw_dir=args.raw_dir,
                        refresh_raw=args.refresh_raw,
                        dry_run=args.dry_run,
                    )
        else:
            if args.package_stage_json or args.include_external_stage:
                summary = build_stage_package_iso(
                    stage_json_paths=args.package_stage_json,
                    dat_output_dir=args.dat_output_dir,
                    output_iso=args.output,
                    base_iso=args.base_iso,
                    dol_path=args.dol,
                    offsets_path=args.offsets,
                    raw_dir=args.raw_dir,
                    refresh_raw=args.refresh_raw,
                    dry_run=args.dry_run,
                    apply_ucf=not args.no_ucf,
                    unlock_all_characters=not args.no_unlock_all_characters,
                    unlock_all_trophies=not args.no_unlock_all_trophies,
                    boot_to_vs_css=args.boot_to_vs_css,
                    disable_items=args.disable_items,
                    disable_rumble=args.disable_rumble,
                    include_original_tournament_stages=(
                        args.include_original_tournament_stages
                    ),
                    external_stage_ids=args.include_external_stage,
                    tournament_stocks=args.tournament_stocks,
                    tournament_timer_minutes=args.tournament_timer_minutes,
                )
            else:
                summary = build_stage_iso(
                    stage_json=args.stage_json,
                    dat_output=args.dat_output,
                    output_iso=args.output,
                    base_iso=args.base_iso,
                    dol_path=args.dol,
                    offsets_path=args.offsets,
                    raw_dir=args.raw_dir,
                    refresh_raw=args.refresh_raw,
                    dry_run=args.dry_run,
                )
    except RuntimeError as error:
        raise SystemExit(str(error)) from error

    summary_output = None
    if args.summary_output is not None:
        summary_output = args.summary_output
    elif not args.json and not args.dry_run and not args.no_summary_output:
        summary_output = default_build_summary_path(Path(str(summary["output_iso"])))
    if summary_output is not None:
        write_build_summary(summary, summary_output)

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    elif args.package_stage_json or args.include_external_stage:
        if args.dry_run:
            print("Package dry run OK; no ISO was written.")
        else:
            print(f"Wrote {summary['output_iso']}")
        print(f"Stages: {summary['stage_count']} / {summary['capacity']}")
        print(
            "Runtime options: "
            f"UCF={'on' if summary['runtime_options']['ucf'] else 'off'}, "
            "unlock_all_characters="
            f"{'on' if summary['runtime_options']['unlock_all_characters'] else 'off'}, "
            "unlock_all_trophies="
            f"{'on' if summary['runtime_options']['unlock_all_trophies'] else 'off'}, "
            "boot_to_vs_css="
            f"{'on' if summary['runtime_options']['boot_to_vs_css'] else 'off'}, "
            "disable_items="
            f"{'on' if summary['runtime_options'].get('disable_items') else 'off'}, "
            "disable_rumble="
            f"{'on' if summary['runtime_options'].get('disable_rumble') else 'off'}, "
            "original_tournament_stages="
            f"{'on' if summary['runtime_options'].get('include_original_tournament_stages') else 'off'}, "
            f"stocks={summary['runtime_options']['tournament_stocks']}, "
            f"timer={summary['runtime_options']['tournament_timer_minutes']}m"
        )
        for stage in summary["stages"]:
            print(
                f"  slot {stage['slot_index']:02d}: {stage['stage_name']} "
                f"-> {stage['custom_dat_path']} load {stage['load_id']}"
            )
        print(f"Offsets sidecar: {summary['output_offsets']}")
        if summary_output is not None:
            print(f"Build summary: {summary_output}")
    else:
        if args.dry_run:
            print("Dry run OK; no ISO was written.")
        else:
            print(f"Wrote {summary['output_iso']}")
        print(f"Stage: {summary['stage_name']}")
        print(f"DAT: {summary['dat_path']} ({summary['dat_size']} bytes)")
        print(
            "Installed "
            f"{summary['assignment']['custom_dat_path']} "
            f"for load ID {summary['assignment']['load_id']} "
            f"on SSS slot {summary['assignment']['slot_index']}"
        )
        print(f"Offsets sidecar: {summary['output_offsets']}")
        if summary_output is not None:
            print(f"Build summary: {summary_output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
