"""Compile authored stage data into the versioned GRCS meta-stage package."""

from __future__ import annotations

import hashlib
import io
import json
import math
import re
import struct
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = ROOT / "stage-editor"
if str(STAGE_EDITOR) not in sys.path:
    sys.path.insert(0, str(STAGE_EDITOR))

import stage_builder  # type: ignore  # noqa: E402
import stage_patcher  # type: ignore  # noqa: E402
from component_schema import block_has_gameplay_collision, component_kind  # type: ignore  # noqa: E402
from stage_components import runtime_editor_component_category  # type: ignore  # noqa: E402


GRCS_MAGIC = b"GRCS"
GRCS_MAGIC_U32 = 0x47524353
GRCS_VERSION = 5
GRCS_SHAPE_VERSION = 6
GRCS_COLLISION_KIND_VERSION = 7
EXTENSION_HEADER_FORMAT = ">4sHHIII"
COLLISION_KIND_SECTION_FORMAT = ">4sHHI"
SHAPE_SECTION_HEADER_FORMAT = ">4sHHI"
SHAPE_RECORD_HEADER_FORMAT = ">4H"
SHAPE_POINT_FORMAT = ">4f"
SHAPE_TRIANGLE_FORMAT = ">4B"
EDITOR_BASE_IDENTITY_VERSION = 1
GRCB_MAGIC = b"GRCB"
GRCB_MAGIC_U32 = 0x47524342
GRCB_VERSION = 1
META_STAGE_BUILD_SCHEMA = "melee.meta_stage_build/v1"
META_STAGE_SUMMARY_SCHEMA = "melee.meta_stage_summary/v1"
META_STAGE_BUNDLE_SCHEMA = "melee.meta_stage_bundle/v1"
META_STAGE_BINDING_SCHEMA = "melee.meta_stage_binding_manifest/v1"

HEADER_FORMAT = ">4sHHI12H12I"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)
BUNDLE_HEADER_FORMAT = ">4sHHI4H4I"
BUNDLE_HEADER_SIZE = struct.calcsize(BUNDLE_HEADER_FORMAT)
BUNDLE_STAGE_FORMAT = ">IIIIII20sHH"
BUNDLE_STAGE_SIZE = struct.calcsize(BUNDLE_STAGE_FORMAT)
METADATA_FORMAT = ">IIII8fI"
METADATA_SIZE = struct.calcsize(METADATA_FORMAT)
COMPONENT_FORMAT = ">IIIHHHHHHfffIHHIIffHH"
COMPONENT_SIZE = struct.calcsize(COMPONENT_FORMAT)
VISUAL_FORMAT = ">HHIIfffIHH"
VISUAL_SIZE = struct.calcsize(VISUAL_FORMAT)
VERTEX_FORMAT = ">ff"
VERTEX_SIZE = struct.calcsize(VERTEX_FORMAT)
LINE_FORMAT = ">HHHHhhHH"
LINE_SIZE = struct.calcsize(LINE_FORMAT)
MOTION_FORMAT = ">HHHHffffHHI"
MOTION_SIZE = struct.calcsize(MOTION_FORMAT)
MOTION_POINT_FORMAT = ">ff"
MOTION_POINT_SIZE = struct.calcsize(MOTION_POINT_FORMAT)
SPAWN_FORMAT = ">ff"
SPAWN_SIZE = struct.calcsize(SPAWN_FORMAT)
STRING_RECORD_FORMAT = ">II"
STRING_RECORD_SIZE = struct.calcsize(STRING_RECORD_FORMAT)

COMPONENT_KIND_IDS = {
    "gameplay": 1,
    "decorative": 2,
    "collision": 3,
    "actor": 4,
}

MOTION_TYPE_IDS = {
    "linear": 1,
    "path": 2,
}

VISUAL_KIND_IDS = {
    "generated_box": 1,
    "asset_ref": 2,
    "source_mesh_reference": 3,
    "recreated_surface": 4,
}

FLAG_VISUAL_ENABLED = 0x0001
FLAG_COLLISION_ENABLED = 0x0002
FLAG_DROP_THROUGH = 0x0004
FLAG_LEDGE_GRAB = 0x0008
FLAG_DECORATIVE = 0x0010
FLAG_NON_TECHABLE = 0x0020
FLAG_EDITOR_WRAPPER = 0x0040
FLAG_EDITOR_PALETTE = 0x0080
FLAG_EDITOR_BASE = 0x0100
FLAG_EDITOR_WALL = 0x0200
FLAG_EDITOR_HAZARD = 0x0400
NO_INDEX = 0xFFFF
TRACTION_NONE = 0
MAX_RUNTIME_MOTIONS = 128
MAX_RUNTIME_COMPONENTS = 128
MAX_PACKAGE_VERTICES = 2048
MAX_PACKAGE_LINES = 1536
MAX_RUNTIME_VERTICES = 4096
MAX_RUNTIME_LINES = 3072
MAX_RUNTIME_CLONES = 33
MAX_RUNTIME_JOINTS = MAX_RUNTIME_COMPONENTS + MAX_RUNTIME_CLONES + 1
MAX_RUNTIME_BUNDLE_BYTES = 0x200000

STATIC_OVERLAY_RUNTIME_MAP_IDS = {
    "battlefield": 6,
    "final_destination": 6,
    "fountain_of_dreams": 3,
    "dream_land": 8,
    "yoshis_story": 3,
}


@dataclass(frozen=True)
class CompiledMetaStage:
    package: bytes
    summary: dict[str, Any]


@dataclass(frozen=True)
class MetaStageBundleEntry:
    stage_id: str
    stage_name: str
    base_template: str
    source: str
    package: bytes


@dataclass(frozen=True)
class CompiledMetaStageBundle:
    bundle: bytes
    summary: dict[str, Any]


class StringTable:
    def __init__(self) -> None:
        self._offsets: dict[str, int] = {}
        self._records: list[tuple[int, int]] = []
        self._data = bytearray()

    def add(self, value: object) -> int:
        text = "" if value is None else str(value)
        if text in self._offsets:
            return self._offsets[text]
        encoded = text.encode("utf-8")
        offset = len(self._data)
        self._data.extend(encoded)
        self._data.append(0)
        self._offsets[text] = offset
        self._records.append((offset, len(encoded)))
        return offset

    @property
    def count(self) -> int:
        return len(self._records)

    def record_bytes(self) -> bytes:
        return b"".join(
            struct.pack(STRING_RECORD_FORMAT, offset, length)
            for offset, length in self._records
        )

    def data_bytes(self) -> bytes:
        return bytes(self._data)


def _stable_u32(value: object) -> int:
    digest = hashlib.sha1(str(value).encode("utf-8")).digest()
    return struct.unpack(">I", digest[:4])[0]


def _stable_material_id(value: object) -> int:
    return _stable_u32(value or "basic") & 0xFFFF


def _component_traction_code(block: Mapping[str, object]) -> int:
    traction = block.get("traction")
    if traction is None:
        return TRACTION_NONE
    index = stage_patcher.custom_traction_level_index(traction)
    if index is None:
        supported = ", ".join(
            f"{value:g}" for value in stage_patcher.CUSTOM_TRACTION_LEVELS
        )
        raise ValueError(
            f"Unsupported block traction {traction!r}; "
            f"supported traction levels are: {supported}"
        )
    return index + 1


def _without_component_traction(
    stage_data: Mapping[str, object],
) -> dict[str, object]:
    """Keep GRCS collision material bytes independent from traction."""
    result = dict(stage_data)
    blocks: list[object] = []
    for raw_block in stage_data.get("blocks", []):
        if not isinstance(raw_block, Mapping):
            blocks.append(raw_block)
            continue
        block = dict(raw_block)
        block.pop("traction", None)
        blocks.append(block)
    result["blocks"] = blocks
    return result


def _color_rgba(value: object) -> int:
    if isinstance(value, str):
        raw = value.strip()
        if raw.startswith("#") and len(raw) in {7, 9}:
            try:
                rgb = int(raw[1:7], 16)
                alpha = int(raw[7:9], 16) if len(raw) == 9 else 0xFF
                return ((rgb & 0xFFFFFF) << 8) | alpha
            except ValueError:
                pass
    return 0xFFFFFFFF


def _slug(value: object, fallback: str) -> str:
    raw = str(value or fallback).strip().lower()
    slug = re.sub(r"[^a-z0-9_]+", "_", raw).strip("_")
    return slug or fallback


def _point(entry: Mapping[str, object]) -> tuple[float, float]:
    return float(entry.get("x", 0.0) or 0.0), float(entry.get("y", 0.0) or 0.0)


def _bounds(stage_data: Mapping[str, object], keys: tuple[str, ...], fallback: Mapping[str, float]) -> dict[str, float]:
    raw = next(
        (
            stage_data.get(key)
            for key in keys
            if isinstance(stage_data.get(key), Mapping)
        ),
        None,
    )
    if not isinstance(raw, Mapping):
        return dict(fallback)
    return {
        "left": float(raw.get("left", fallback["left"]) or fallback["left"]),
        "right": float(raw.get("right", fallback["right"]) or fallback["right"]),
        "top": float(raw.get("top", fallback["top"]) or fallback["top"]),
        "bottom": float(raw.get("bottom", fallback["bottom"]) or fallback["bottom"]),
    }


def _line_owner_map(surface_manifest: Mapping[str, object]) -> dict[int, int]:
    owners: dict[int, int] = {}
    entries = surface_manifest.get("entries")
    if not isinstance(entries, list):
        return owners
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        block_index = entry.get("block_index")
        line_ids = entry.get("line_ids")
        if not isinstance(block_index, int) or not isinstance(line_ids, list):
            continue
        for line_id in line_ids:
            if isinstance(line_id, int) and line_id >= 0:
                owners.setdefault(line_id, block_index)
    return owners


def _component_id(block: Mapping[str, object], index: int) -> str:
    component = block.get("component")
    if isinstance(component, Mapping):
        component_id = component.get("id")
        if isinstance(component_id, str) and component_id.strip():
            return component_id.strip()
    return f"{index:02d}_{_slug(block.get('type'), 'component')}"


def _component_prototype_id(block: Mapping[str, object], index: int) -> str:
    component = block.get("component")
    if isinstance(component, Mapping):
        for key in ("definitionId", "prototypeId"):
            prototype_id = component.get(key)
            if isinstance(prototype_id, str) and prototype_id.strip():
                return prototype_id.strip()
    return str(block.get("type") or _component_id(block, index))


def _component_name(block: Mapping[str, object], index: int) -> str:
    component = block.get("component")
    if isinstance(component, Mapping):
        name = component.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return str(block.get("name") or block.get("type") or f"Component {index}")


def _component_prototype(block: Mapping[str, object], component_id: str) -> str:
    component = block.get("component")
    if isinstance(component, Mapping):
        for key in ("definitionId", "prototypeId"):
            value = component.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return component_id


def _component_source_scale(
    block: Mapping[str, object],
    visual: Mapping[str, object],
) -> tuple[float, float]:
    source_transform = visual.get("source_transform")
    if not isinstance(source_transform, Mapping):
        return 1.0, 1.0
    source_width = float(source_transform.get("width", 0.0) or 0.0)
    source_height = float(source_transform.get("height", 0.0) or 0.0)
    target_width = float(block.get("width", source_width) or source_width)
    target_height = float(block.get("height", source_height) or source_height)
    return (
        target_width / source_width if abs(source_width) > 1e-6 else 1.0,
        target_height / source_height if abs(source_height) > 1e-6 else 1.0,
    )


def _motion_visual_wrapper_bindings(
    normalized: Mapping[str, object],
    blocks: list[object],
    motions_by_block: Mapping[int, Mapping[str, object]],
) -> dict[int, dict[str, int]]:
    if not motions_by_block:
        return {}

    base_stage = str(normalized.get("baseStage") or "")
    bindings: dict[int, dict[str, int]] = {}
    if stage_patcher.runtime_editor_component_policy(normalized) is not None:
        # Editor-generated geometry lives in appended descriptors. Pair its
        # direct-child index with the same descriptor as the static bindings;
        # the legacy motion host below addresses a different native map.
        editor_locators = stage_patcher.static_overlay_runtime_locator_by_block_index(
            dict(normalized), base_stage,
        )
        bindings.update({index: dict(editor_locators[index]) for index in motions_by_block
                         if index in editor_locators})
    else:
        fallback_map_id = STATIC_OVERLAY_RUNTIME_MAP_IDS.get(base_stage)
        fallback_child_indices = stage_patcher.static_overlay_runtime_child_index_by_block_index(
            dict(normalized), base_stage,
        )
        for block_index in motions_by_block:
            if fallback_map_id is not None and block_index in fallback_child_indices:
                bindings[block_index] = {
                    "map_id": fallback_map_id,
                    "child_index": int(fallback_child_indices[block_index]),
                }

    source_motion_blocks = []
    for block_index in motions_by_block:
        block = blocks[block_index] if block_index < len(blocks) else None
        visual = _component_visual(block) if isinstance(block, Mapping) else {}
        if visual.get("kind") == "source_mesh_reference" and visual.get("source_dobjs"):
            source_motion_blocks.append(block_index)
    if source_motion_blocks:
        with redirect_stdout(io.StringIO()):
            source_bindings = stage_builder.build_stage_runtime_visual_bindings(
                dict(normalized)
            )
        for binding in source_bindings:
            block_index = binding.get("block_index")
            map_id = binding.get("map_id")
            child_index = binding.get("child_index")
            if (
                isinstance(block_index, int)
                and isinstance(map_id, int)
                and isinstance(child_index, int)
            ):
                bindings[block_index] = {
                    "map_id": map_id,
                    "child_index": child_index,
                }

    missing = sorted(
        block_index
        for block_index in motions_by_block
        if block_index not in bindings
        and isinstance(blocks[block_index], Mapping)
        and _component_kind(blocks[block_index]) != "collision"
    )
    if missing:
        raise ValueError(
            "Visible moving component has no runtime JObj wrapper binding: "
            f"block {missing[0]}"
        )
    return bindings


def _plain_json(value: object) -> object:
    return json.loads(json.dumps(value))


def _component_source_metadata(block: Mapping[str, object]) -> dict[str, object] | None:
    component = block.get("component")
    if isinstance(component, Mapping):
        source = component.get("source")
        if isinstance(source, Mapping):
            metadata = dict(_plain_json(source))
            # Native-base snapshots can be opened through an absolute local path.
            # Only the stable workspace-relative asset name belongs in the GRCS.
            dat_path = metadata.get("sourceDat")
            if metadata.get("method") == "curated_native_base_static_snapshot" and isinstance(dat_path, str):
                path = Path(dat_path)
                if path.is_relative_to(ROOT):
                    metadata["sourceDat"] = path.relative_to(ROOT).as_posix()
            return metadata
    return None


def _component_source(block: Mapping[str, object]) -> str:
    source = _component_source_metadata(block)
    catalog = block.get("_runtimeEditorCatalog")
    if isinstance(catalog, Mapping):
        source = {**(source or {}), "runtimeEditorCatalog": dict(catalog)}
    if source is not None:
        return json.dumps(source, sort_keys=True, separators=(",", ":"))
    return ""


def _component_kind(block: Mapping[str, object]) -> str:
    component = block.get("component")
    kind = component_kind(component if isinstance(component, dict) else None)
    if kind not in COMPONENT_KIND_IDS:
        return "gameplay"
    return kind or "gameplay"


def _component_visual(block: Mapping[str, object]) -> dict[str, object]:
    component = block.get("component")
    visual = component.get("visual") if isinstance(component, Mapping) else None
    if isinstance(visual, Mapping):
        asset = str(
            visual.get("asset")
            or visual.get("assetRef")
            or visual.get("modelAsset")
            or block.get("texture")
            or block.get("type")
            or "generated/box"
        )
        role = str(visual.get("role") or block.get("type") or "component")
        kind = str(
            visual.get("kind")
            or ("generated_box" if asset.startswith("generated/") else "asset_ref")
        )
        model_asset = visual.get("modelAsset")
        asset_ref = visual.get("assetRef")
        model_groups = visual.get("modelGroups")
        source_dobjs = visual.get("sourceDObjs")
        source_position_indices = visual.get("sourcePositionIndices")
        source_transform = visual.get("sourceTransform")
    else:
        asset = str(block.get("texture") or block.get("type") or "generated/box")
        role = str(block.get("type") or "component")
        kind = "generated_box" if asset.startswith("generated/") else "asset_ref"
        model_asset = None
        asset_ref = None
        model_groups = None
        source_dobjs = None
        source_position_indices = None
        source_transform = None
    return {
        "asset": asset,
        "role": role,
        "kind": kind,
        "asset_ref": str(asset_ref) if isinstance(asset_ref, str) and asset_ref else None,
        "model_asset": str(model_asset)
        if isinstance(model_asset, str) and model_asset
        else None,
        "model_groups": _plain_json(model_groups) if isinstance(model_groups, list) else None,
        "source_dobjs": _plain_json(source_dobjs) if isinstance(source_dobjs, list) else None,
        "source_position_indices": [
            int(index)
            for index in source_position_indices
            if isinstance(index, int) and not isinstance(index, bool)
        ]
        if isinstance(source_position_indices, list)
        else None,
        "source_transform": _plain_json(source_transform)
        if isinstance(source_transform, Mapping)
        else None,
    }


def _block_motion_by_index(blocks: Iterable[Mapping[str, object]]) -> dict[int, dict[str, object]]:
    motions: dict[int, dict[str, object]] = {}
    for index, block in enumerate(blocks):
        motion = stage_patcher.normalize_block_motion(dict(block))
        if motion is not None:
            motions[index] = motion
    return motions


def _line_ids_for_block(line_owners: Mapping[int, int], block_index: int) -> list[int]:
    return sorted(line_id for line_id, owner in line_owners.items() if owner == block_index)


def _component_collision_is_transform_isolated(
    collision: Mapping[str, object],
    line_ids: list[int],
    line_owners: Mapping[int, int],
    block_index: int,
) -> bool:
    lines = collision.get("lines")
    if not isinstance(lines, list) or not line_ids:
        return False
    owned = set(line_ids)
    owned_vertices: set[int] = set()
    for line_id in line_ids:
        if line_id < 0 or line_id >= len(lines) or not isinstance(lines[line_id], Mapping):
            return False
        line = lines[line_id]
        owned_vertices.update((int(line["v0"]), int(line["v1"])))
        for key in ("prev0", "next0", "prev1", "next1"):
            raw_reference = line.get(key, -1)
            reference = int(raw_reference) if raw_reference is not None else -1
            if reference >= 0 and reference not in owned:
                return False
    for line_id, line in enumerate(lines):
        if line_id in owned or not isinstance(line, Mapping):
            continue
        if line_owners.get(line_id) == block_index:
            return False
        if int(line["v0"]) in owned_vertices or int(line["v1"]) in owned_vertices:
            return False
    return True


def _reorder_collision_lines_for_component_ranges(
    collision: dict[str, object],
    surface_manifest: dict[str, object],
    line_owners: Mapping[int, int] | None = None,
) -> dict[int, int]:
    """Keep engine direction ranges stable and group owners within each range.

    Host DAT collision may preserve native floor slots (notably Yoshi's Story),
    while the runtime requires floor, ceiling, and wall partitions. Reorder only
    within each direction partition and remap topology references. Component
    records summarize first owned line plus ownership count; each line's
    component_index is the authoritative membership binding.
    """
    lines = collision.get("lines")
    if not isinstance(lines, list) or not lines:
        return _line_owner_map(surface_manifest)

    owners = (
        dict(line_owners)
        if line_owners is not None
        else _line_owner_map(surface_manifest)
    )
    ordered_indices: list[int] = []
    covered: set[int] = set()
    ranges = (
        ("floor_start", "floor_count"),
        ("ceil_start", "ceil_count"),
        ("rwall_start", "rwall_count"),
        ("lwall_start", "lwall_count"),
        ("dyn_start", "dyn_count"),
    )
    for start_key, count_key in ranges:
        start = int(collision.get(start_key, 0) or 0)
        count = int(collision.get(count_key, 0) or 0)
        indices = list(range(start, min(start + count, len(lines))))
        indices.sort(
            key=lambda line_id: (
                owners.get(line_id) is None,
                owners.get(line_id, 0),
                line_id,
            )
        )
        ordered_indices.extend(indices)
        covered.update(indices)
    ordered_indices.extend(index for index in range(len(lines)) if index not in covered)

    old_to_new = {old: new for new, old in enumerate(ordered_indices)}
    if any(old != new for old, new in old_to_new.items()):
        reordered = []
        for old_index in ordered_indices:
            line = dict(lines[old_index])
            for key in ("prev0", "next0", "prev1", "next1"):
                raw_reference = line.get(key, -1)
                reference = int(raw_reference) if raw_reference is not None else -1
                if reference >= 0:
                    line[key] = old_to_new.get(reference, -1)
            reordered.append(line)
        collision["lines"] = reordered

        entries = surface_manifest.get("entries")
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                line_ids = entry.get("line_ids")
                if isinstance(line_ids, list):
                    entry["line_ids"] = sorted(
                        old_to_new[line_id]
                        for line_id in line_ids
                        if isinstance(line_id, int) and line_id in old_to_new
                    )

    reordered_owners = {
        old_to_new[line_id]: block_index
        for line_id, block_index in owners.items()
        if line_id in old_to_new
    }
    return reordered_owners


def _pack_sections(sections: list[bytes]) -> tuple[bytes, list[int]]:
    out = bytearray()
    offsets: list[int] = []
    for section in sections:
        while len(out) % 4:
            out.append(0)
        offsets.append(len(out))
        out.extend(section)
    return bytes(out), offsets


def _align4(value: int) -> int:
    return (value + 3) & ~3


def _validate_bundle_package(entry: MetaStageBundleEntry, index: int) -> None:
    if len(entry.package) < HEADER_SIZE:
        raise ValueError(f"bundle stage {index} package is too small")
    unpacked = struct.unpack_from(HEADER_FORMAT, entry.package, 0)
    magic = unpacked[0]
    version = unpacked[1]
    header_size = unpacked[2]
    total_size = unpacked[3]
    if magic != GRCS_MAGIC:
        raise ValueError(f"bundle stage {index} is not a GRCS package")
    if version not in (GRCS_VERSION, GRCS_SHAPE_VERSION, GRCS_COLLISION_KIND_VERSION):
        raise ValueError(
            f"bundle stage {index} GRCS version {version} is not supported"
        )
    if header_size != HEADER_SIZE:
        raise ValueError(
            f"bundle stage {index} GRCS header size {header_size} is not supported"
        )
    if total_size != len(entry.package):
        raise ValueError(
            f"bundle stage {index} GRCS total_size {total_size} does not match "
            f"package length {len(entry.package)}"
        )


def compile_stage_bundle(entries: Iterable[MetaStageBundleEntry]) -> CompiledMetaStageBundle:
    # Import-only packs have no editable packages. Their ordinary GRCB header
    # still describes a valid, empty catalog without inventing a filler stage.
    bundle_entries = list(entries)
    for index, entry in enumerate(bundle_entries):
        _validate_bundle_package(entry, index)

    strings = StringTable()
    string_offsets: list[tuple[int, int, int, int]] = []
    for entry in bundle_entries:
        string_offsets.append(
            (
                strings.add(entry.stage_id),
                strings.add(entry.stage_name),
                strings.add(entry.base_template),
                strings.add(entry.source),
            )
        )

    string_records = strings.record_bytes()
    string_data = strings.data_bytes()
    records_offset = BUNDLE_HEADER_SIZE
    strings_offset = _align4(records_offset + len(bundle_entries) * BUNDLE_STAGE_SIZE)
    string_data_offset = _align4(strings_offset + len(string_records))
    packages_offset = _align4(string_data_offset + len(string_data))

    package_offsets: list[int] = []
    cursor = packages_offset
    for entry in bundle_entries:
        cursor = _align4(cursor)
        package_offsets.append(cursor)
        cursor += len(entry.package)
    total_size = cursor

    bundle = bytearray(total_size)
    bundle[:BUNDLE_HEADER_SIZE] = struct.pack(
        BUNDLE_HEADER_FORMAT,
        GRCB_MAGIC,
        GRCB_VERSION,
        BUNDLE_HEADER_SIZE,
        total_size,
        len(bundle_entries),
        strings.count,
        0,
        0,
        records_offset,
        strings_offset,
        string_data_offset,
        packages_offset,
    )

    records = bytearray()
    stage_summaries: list[dict[str, object]] = []
    for index, entry in enumerate(bundle_entries):
        sha1 = hashlib.sha1(entry.package).digest()
        records.extend(
            struct.pack(
                BUNDLE_STAGE_FORMAT,
                *string_offsets[index],
                package_offsets[index],
                len(entry.package),
                sha1,
                index,
                0,
            )
        )
        bundle[package_offsets[index] : package_offsets[index] + len(entry.package)] = (
            entry.package
        )
        stage_summaries.append(
            {
                "index": index,
                "id": entry.stage_id,
                "name": entry.stage_name,
                "base_template": entry.base_template,
                "source": entry.source,
                "package": {
                    "offset": package_offsets[index],
                    "size": len(entry.package),
                    "sha1": sha1.hex(),
                },
            }
        )

    bundle[records_offset : records_offset + len(records)] = records
    bundle[strings_offset : strings_offset + len(string_records)] = string_records
    bundle[string_data_offset : string_data_offset + len(string_data)] = string_data
    bundle_bytes = bytes(bundle)
    summary = {
        "schema": META_STAGE_BUNDLE_SCHEMA,
        "runtime_capacity": {
            "bundle_bytes": total_size,
            "bundle_buffer_bytes": MAX_RUNTIME_BUNDLE_BYTES,
            "fits_bundle_buffer": total_size <= MAX_RUNTIME_BUNDLE_BYTES,
            "note": "This is the supported bundle budget, not reserved RAM. The source build sizes its embedded data to the actual bundle.",
        },
        "package_format": {
            "magic": GRCB_MAGIC.decode("ascii"),
            "version": GRCB_VERSION,
            "header_size": BUNDLE_HEADER_SIZE,
            "record_size": BUNDLE_STAGE_SIZE,
            "total_size": len(bundle_bytes),
        },
        "counts": {
            "stages": len(stage_summaries),
            "strings": strings.count,
        },
        "sections": {
            "records": {
                "offset": records_offset,
                "size": len(records),
            },
            "strings": {
                "offset": strings_offset,
                "size": len(string_records),
            },
            "string_data": {
                "offset": string_data_offset,
                "size": len(string_data),
            },
            "packages": {
                "offset": packages_offset,
                "size": len(bundle_bytes) - packages_offset,
            },
        },
        "stages": stage_summaries,
        "bundle_sha1": hashlib.sha1(bundle_bytes).hexdigest(),
    }
    return CompiledMetaStageBundle(bundle=bundle_bytes, summary=summary)


def _validate_collision_kind_spans(component: dict[str, Any], resolved: list[dict[str, int]],
                                   edges: list[dict[str, Any]], motion: dict[str, Any] | None) -> None:
    """Refuse unresolved surface axes in every authored fragment before packing.

    Reuse the runtime predictor's float32 cage splitter. The native transaction
    also validates its final parent matrix and live route; this cold-package
    preflight cannot replace that check.
    """
    from tools.verify_meta_stage_runtime import _f32, _shape_split_line

    by_line = {edge["line_id"]: edge for edge in edges}
    shape = component.get("shape")
    transform = component["transform"]
    margin = 0.0
    if motion is not None:
        points = motion["path_points"] or [motion["start"], motion["end"]]
        margin = 2 * max(abs(point["x"] - transform["x"]) + abs(point["y"] - transform["y"])
                         for point in points)
    for entry in resolved:
        edge = by_line[entry["line_id"]]
        a, b = edge["source"]
        parts = (_shape_split_line(shape, tuple(a), tuple(b)) if shape else
                 [{"x0": a[0], "y0": a[1], "x1": b[0], "y1": b[1]}])
        axis = 0 if entry["kind"] in (1, 2) else 1
        matrix = edge["world_from_source"]
        offset = transform["x" if axis == 0 else "y"] if motion is not None else 0.0
        def world(x: float, y: float) -> float:
            row = axis * 3
            return _f32(matrix[row] * x + matrix[row + 1] * y + matrix[row + 2] + offset)
        try:
            for part in parts:
                first, second = world(part["x0"], part["y0"]), world(part["x1"], part["y1"])
                magnitude = _f32(max(abs(first), abs(second)) + margin)
                # Match the native guard's two float32 ULP clearance in source
                # world units; no absolute epsilon rejects deliberately small art.
                ulp = math.ldexp(1.0, max(-149, math.frexp(magnitude)[1] - 24)) if magnitude else math.ldexp(1.0, -149)
                if not math.isfinite(magnitude) or abs(second - first) <= 2 * ulp:
                    raise ValueError("unresolved surface axis")
        except (ValueError, OverflowError) as error:
            raise ValueError(f"collisionKinds line {entry['line_id']} cannot use this surface type "
                             "after the piece's shape, rotation or motion") from error


def compile_stage(
    stage_data: Mapping[str, object],
    *,
    source_path: Path | None = None,
) -> CompiledMetaStage:
    normalized = stage_builder.normalize_stage_def(dict(stage_data))
    editor_component_policy = stage_patcher.runtime_editor_component_policy(normalized)
    collision_stage = _without_component_traction(normalized)
    collision = stage_patcher.generate_collision(
        collision_stage, include_component_ownership=True
    )
    surface_manifest = stage_patcher.generate_surface_manifest(
        collision_stage,
        collision,
    )
    if not surface_manifest.get("ok", False):
        raise ValueError(
            "stage surface manifest is not valid for meta-stage compilation: "
            + "; ".join(str(item) for item in surface_manifest.get("failures", []))
        )

    strings = StringTable()
    stage_id = _slug(normalized.get("id") or normalized.get("name"), "meta_stage")
    stage_name = str(normalized.get("name") or stage_id)
    base_stage = str(normalized.get("baseStage") or "custom")
    meta_template = str(normalized.get("metaStageTemplate") or stage_id)
    stage_id_offset = strings.add(stage_id)
    stage_name_offset = strings.add(stage_name)
    base_stage_offset = strings.add(base_stage)

    camera = _bounds(
        normalized,
        ("camera_bounds", "cameraBounds"),
        {"left": -180.0, "right": 180.0, "top": 150.0, "bottom": -80.0},
    )
    blast = _bounds(
        normalized,
        ("blast_zone", "blastZone"),
        {"left": -240.0, "right": 240.0, "top": 200.0, "bottom": -120.0},
    )
    metadata = struct.pack(
        METADATA_FORMAT,
        stage_id_offset,
        stage_name_offset,
        base_stage_offset,
        0,
        camera["left"],
        camera["right"],
        camera["top"],
        camera["bottom"],
        blast["left"],
        blast["right"],
        blast["top"],
        blast["bottom"],
        _stable_u32(stage_id),
    )

    blocks = list(normalized.get("blocks", []))
    line_owners = _line_owner_map(surface_manifest)
    if (
        editor_component_policy
        == stage_patcher.RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY
        or any(isinstance(block, Mapping) and block.get("_runtimeEditorPalette") for block in blocks)
    ):
        for block_index, block in enumerate(blocks):
            if (
                not isinstance(block, Mapping)
                or (editor_component_policy != stage_patcher.RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY
                    and not block.get("_runtimeEditorPalette"))
                or _component_kind(block) != "gameplay"
                or not block_has_gameplay_collision(dict(block))
            ):
                continue
            explicit_line_ids = collision.get("component_line_ids", {}).get(
                block_index
            )
            if explicit_line_ids is None:
                explicit_line_ids = stage_patcher.collision_line_ids_for_explicit_segments(
                    collision, dict(block)
                )
            for line_id in explicit_line_ids:
                existing_owner = line_owners.get(line_id)
                if existing_owner not in (None, block_index):
                    raise ValueError(
                        f"runtime editor collision line {line_id} is shared by "
                        f"gameplay components {existing_owner} and {block_index}"
                    )
                line_owners[line_id] = block_index
    line_owners = _reorder_collision_lines_for_component_ranges(
        collision,
        surface_manifest,
        line_owners,
    )
    wrapper_locators = stage_patcher.static_overlay_runtime_locator_by_block_index(
        normalized, base_stage
    )
    motions_by_block = _block_motion_by_index(blocks)
    if len(motions_by_block) > MAX_RUNTIME_MOTIONS:
        raise ValueError(
            f"GRCS supports at most {MAX_RUNTIME_MOTIONS} moving components"
        )
    motion_index_by_block = {
        block_index: motion_index
        for motion_index, block_index in enumerate(sorted(motions_by_block))
    }
    motion_wrapper_bindings = _motion_visual_wrapper_bindings(
        normalized,
        blocks,
        motions_by_block,
    )

    component_summaries: list[dict[str, object]] = []
    visual_summaries: list[dict[str, object]] = []
    binding_summaries: list[dict[str, object]] = []
    component_records = bytearray()
    visual_records = bytearray()
    block_to_component_index: dict[int, int] = {}
    for block_index, block in enumerate(blocks):
        if not isinstance(block, Mapping):
            continue
        kind = _component_kind(block)
        authored_collision_enabled = block_has_gameplay_collision(dict(block))
        if kind == "gameplay" and not authored_collision_enabled:
            raise ValueError(
                f"gameplay component {block_index} has no collision; "
                "use decorative or collision kind explicitly"
            )

        component_index = len(component_summaries)
        block_to_component_index[block_index] = component_index
        line_ids = _line_ids_for_block(line_owners, block_index)
        collision_enabled = authored_collision_enabled and bool(line_ids)
        package_kind = "decorative" if kind == "gameplay" and not line_ids else kind
        motion_index = motion_index_by_block.get(block_index, NO_INDEX)
        component_id = _component_id(block, block_index)
        prototype_id = _component_prototype_id(block, block_index)
        component_name = _component_name(block, block_index)
        component_prototype = _component_prototype(block, component_id)
        component_source = _component_source_metadata(block)
        source = _component_source(block)
        visual_enabled = package_kind != "collision"
        visual_index = NO_INDEX
        visual = _component_visual(block)
        if visual_enabled:
            visual_index = len(visual_summaries)
            visual_kind = str(visual["kind"])
            visual_asset = str(visual["asset"])
            visual_role = str(visual["role"])
            visual_width = float(block.get("width", 0.0) or 0.0)
            visual_height = float(block.get("height", 0.0) or 0.0)
            visual_depth = float(block.get("depth", visual_height) or visual_height)
            visual_color = _color_rgba(block.get("color"))
            visual_records.extend(
                struct.pack(
                    VISUAL_FORMAT,
                    component_index,
                    VISUAL_KIND_IDS.get(visual_kind, VISUAL_KIND_IDS["asset_ref"]),
                    strings.add(visual_asset),
                    strings.add(visual_role),
                    visual_width,
                    visual_height,
                    visual_depth,
                    visual_color,
                    0,
                    0,
                )
            )
            visual_summaries.append(
                {
                    "index": visual_index,
                    "component_index": component_index,
                    "component_id": component_id,
                    "kind": visual_kind,
                    "asset": visual_asset,
                    "asset_ref": visual.get("asset_ref"),
                    "model_asset": visual.get("model_asset"),
                    "model_groups": visual.get("model_groups"),
                    "source_dobjs": visual.get("source_dobjs"),
                    "source_position_indices": visual.get("source_position_indices"),
                    "source_transform": visual.get("source_transform"),
                    "role": visual_role,
                    "dimensions": {
                        "width": visual_width,
                        "height": visual_height,
                        "depth": visual_depth,
                    },
                    "color_rgba": f"0x{visual_color:08x}",
                }
            )
        first_line = line_ids[0] if line_ids else NO_INDEX
        line_count = len(line_ids)
        material_id = _stable_material_id(block.get("material", "basic"))
        traction_code = _component_traction_code(block)
        wrapper_locator = (
            motion_wrapper_bindings.get(block_index)
            or wrapper_locators.get(block_index)
        )
        editor_wrapper = bool(
            visual_enabled
            and wrapper_locator is not None
            and (kind == "actor" or (
                collision_enabled
                and _component_collision_is_transform_isolated(
                    collision, line_ids, line_owners, block_index
                )
            ))
        )
        if (
            editor_component_policy
            == stage_patcher.RUNTIME_EDITOR_COMPONENT_POLICY_ALL_GAMEPLAY
            and kind in ("gameplay", "actor")
            and not editor_wrapper
        ):
            raise ValueError(
                f"runtime editor gameplay component {component_id!r} has no "
                "isolated visual/collision wrapper"
            )
        if motion_index != NO_INDEX and visual_enabled and not editor_wrapper:
            raise ValueError(
                f"moving visual component {block_index} has no isolated "
                "runtime wrapper locator"
            )
        wrapper_map_id = (
            int(wrapper_locator["map_id"]) if editor_wrapper else NO_INDEX
        )
        wrapper_child_index = (
            int(wrapper_locator["child_index"]) if editor_wrapper else NO_INDEX
        )
        flags = 0
        category = runtime_editor_component_category(dict(block))
        if category == "bases":
            flags |= FLAG_EDITOR_BASE
        elif category == "walls":
            flags |= FLAG_EDITOR_WALL
        elif category == "hazards":
            flags |= FLAG_EDITOR_HAZARD
        if visual_enabled:
            flags |= FLAG_VISUAL_ENABLED
        if collision_enabled:
            flags |= FLAG_COLLISION_ENABLED
        if bool(block.get("dropThrough", False)):
            flags |= FLAG_DROP_THROUGH
        if bool(block.get("ledgeGrab", False)):
            flags |= FLAG_LEDGE_GRAB
        if package_kind == "decorative":
            flags |= FLAG_DECORATIVE
        if collision_enabled and not bool(block.get("techable", True)):
            flags |= FLAG_NON_TECHABLE
        if editor_wrapper:
            flags |= FLAG_EDITOR_WRAPPER
        editor_palette = block.get("_runtimeEditorPalette") is True
        if editor_palette:
            if not editor_wrapper:
                raise ValueError(
                    f"runtime editor palette component {component_id!r} has no "
                    "isolated visual/collision wrapper"
                )
            flags |= FLAG_EDITOR_PALETTE
        scale_x, scale_y = _component_source_scale(block, visual)
        component_records.extend(
            struct.pack(
                COMPONENT_FORMAT,
                _stable_u32(component_id),
                strings.add(component_id),
                strings.add(component_name),
                COMPONENT_KIND_IDS[package_kind],
                flags,
                visual_index,
                first_line,
                line_count,
                motion_index,
                float(block.get("x", 0.0) or 0.0),
                float(block.get("y", 0.0) or 0.0),
                float(block.get("rotation", 0.0) or 0.0),
                strings.add(source),
                material_id,
                traction_code,
                _stable_u32(prototype_id),
                strings.add(prototype_id),
                scale_x,
                scale_y,
                wrapper_map_id,
                wrapper_child_index,
            )
        )
        component_summaries.append(
            {
                "index": component_index,
                "id": component_id,
                "id_hash": f"0x{_stable_u32(component_id):08x}",
                "prototype_id": prototype_id,
                "prototype_hash": f"0x{_stable_u32(prototype_id):08x}",
                "name": component_name,
                "kind": package_kind,
                "authored_kind": kind,
                "editor_category": category,
                "flags": {
                    "visual": visual_enabled,
                    "collision": collision_enabled,
                    "authored_collision": authored_collision_enabled,
                    "drop_through": bool(block.get("dropThrough", False)),
                    "ledge_grab": bool(block.get("ledgeGrab", False)),
                    "techable": bool(block.get("techable", True)),
                    "editor_wrapper": editor_wrapper,
                    "editor_palette": editor_palette,
                },
                "transform": {
                    "x": float(block.get("x", 0.0) or 0.0),
                    "y": float(block.get("y", 0.0) or 0.0),
                    "rotation": float(block.get("rotation", 0.0) or 0.0),
                    "width": float(block.get("width", 0.0) or 0.0),
                    "height": float(block.get("height", 0.0) or 0.0),
                    "scale_x": scale_x,
                    "scale_y": scale_y,
                },
                "collision_line_ids": line_ids,
                "motion_index": None if motion_index == NO_INDEX else motion_index,
                "material": block.get("material", "basic"),
                "material_id": material_id,
                "traction": block.get("traction"),
                "traction_code": traction_code,
                "visual_index": None if visual_index == NO_INDEX else visual_index,
                "prototype": component_prototype,
                "visual_wrapper_locator": {
                    "map_id": wrapper_map_id,
                    "child_index": wrapper_child_index,
                }
                if editor_wrapper
                else None,
                "source": component_source,
            }
        )
        binding_summaries.append(
            {
                "component_index": component_index,
                "component_id": component_id,
                "prototype_id": prototype_id,
                "component_name": component_name,
                "kind": package_kind,
                "authored": {
                    "kind": kind,
                    "collision": authored_collision_enabled,
                },
                "visual": {
                    "enabled": visual_enabled,
                    "binding_index": None if visual_index == NO_INDEX else visual_index,
                    "kind": visual.get("kind") if visual_enabled else None,
                    "asset": visual.get("asset") if visual_enabled else None,
                    "asset_ref": visual.get("asset_ref") if visual_enabled else None,
                    "model_asset": visual.get("model_asset") if visual_enabled else None,
                    "model_groups": visual.get("model_groups") if visual_enabled else None,
                    "source_dobjs": visual.get("source_dobjs") if visual_enabled else None,
                    "source_position_indices": visual.get("source_position_indices")
                    if visual_enabled
                    else None,
                    "role": visual.get("role") if visual_enabled else None,
                    "wrapper_locator": {
                        "map_id": wrapper_map_id,
                        "child_index": wrapper_child_index,
                    }
                    if editor_wrapper
                    else None,
                },
                "collision": {
                    "enabled": collision_enabled,
                    "start": None if first_line == NO_INDEX else first_line,
                    "count": line_count,
                    "line_ids": line_ids,
                },
                "motion": {
                    "index": None if motion_index == NO_INDEX else motion_index,
                },
                "material": {
                    "name": block.get("material", "basic"),
                    "id": material_id,
                },
                "traction": {
                    "value": block.get("traction"),
                    "code": traction_code,
                },
                "flags": {
                    "drop_through": bool(block.get("dropThrough", False)),
                    "ledge_grab": bool(block.get("ledgeGrab", False)),
                    "techable": bool(block.get("techable", True)),
                    "decorative": package_kind == "decorative",
                    "editor_wrapper": editor_wrapper,
                },
                "visual_wrapper_locator": {
                    "map_id": wrapper_map_id,
                    "child_index": wrapper_child_index,
                }
                if editor_wrapper
                else None,
            }
        )

    vertex_records = bytearray()
    for vertex in collision.get("vertices", []):
        vertex_records.extend(
            struct.pack(VERTEX_FORMAT, float(vertex[0]), float(vertex[1]))
        )

    line_records = bytearray()
    for line_index, line in enumerate(collision.get("lines", [])):
        owner_block = line_owners.get(line_index)
        component_index = (
            block_to_component_index.get(owner_block, NO_INDEX)
            if owner_block is not None
            else NO_INDEX
        )
        line_records.extend(
            struct.pack(
                LINE_FORMAT,
                int(line["v0"]),
                int(line["v1"]),
                int(line.get("hi_flags", 0)),
                int(line.get("lo_flags", 0)),
                int(line.get("prev0", -1)),
                int(line.get("next0", -1)),
                component_index,
                0,
            )
        )

    motion_records = bytearray()
    motion_summaries: list[dict[str, object]] = []
    motion_point_records = bytearray()
    motion_point_summaries: list[dict[str, float]] = []
    for block_index in sorted(motions_by_block):
        motion = motions_by_block[block_index]
        component_index = block_to_component_index[block_index]
        motion_type = str(motion.get("type") or "linear")
        point_start = 0
        point_count = 0
        path_point_summary: list[dict[str, float]] = []
        path_points = motion.get("path_points") if motion_type == "path" else None
        if isinstance(path_points, list):
            point_start = len(motion_point_summaries)
            for point in path_points:
                if not isinstance(point, Mapping):
                    continue
                x, y = _point(point)
                point_summary = {"x": x, "y": y}
                path_point_summary.append(point_summary)
                motion_point_summaries.append(point_summary)
                motion_point_records.extend(struct.pack(MOTION_POINT_FORMAT, x, y))
            point_count = len(path_point_summary)
        motion_records.extend(
            struct.pack(
                MOTION_FORMAT,
                component_index,
                MOTION_TYPE_IDS.get(motion_type, 1),
                int(motion["period"]),
                int(motion["phase"]),
                float(motion["start_x"]),
                float(motion["start_y"]),
                float(motion["end_x"]),
                float(motion["end_y"]),
                point_start,
                point_count,
                0,
            )
        )
        motion_summaries.append(
            {
                "index": len(motion_summaries),
                "component_index": component_index,
                "component_id": component_summaries[component_index]["id"],
                "type": motion_type,
                "period": int(motion["period"]),
                "phase": int(motion["phase"]),
                "start": {"x": float(motion["start_x"]), "y": float(motion["start_y"])},
                "end": {"x": float(motion["end_x"]), "y": float(motion["end_y"])},
                "path_points": path_point_summary,
                "path_point_start": point_start,
                "path_point_count": point_count,
            }
        )

    spawn_records = bytearray()
    spawns = [
        {"x": x, "y": y}
        for x, y in (
            _point(entry)
            for entry in (
                normalized.get("spawns")
                or normalized.get("spawnPoints")
                or []
            )
        )
    ]
    for spawn in spawns:
        spawn_records.extend(struct.pack(SPAWN_FORMAT, spawn["x"], spawn["y"]))

    respawn_records = bytearray()
    respawns = [
        {"x": x, "y": y}
        for x, y in (
            _point(entry)
            for entry in (
                normalized.get("respawns")
                or normalized.get("respawnPoints")
                or []
            )
        )
    ]
    for respawn in respawns:
        respawn_records.extend(struct.pack(SPAWN_FORMAT, respawn["x"], respawn["y"]))

    string_records = strings.record_bytes()
    string_data = strings.data_bytes()
    # Preserve the undeformed source mesh/collision. Runtime applies this
    # optional instance-local field after loading, so rebuilding cannot warp it
    # twice. No-shape packages retain their exact v5 section/header bytes.
    shape_summaries = []
    shape_records = bytearray()
    shape_section_version = 1
    for block_index, component_index in block_to_component_index.items():
        component = component_summaries[component_index]
        block = blocks[block_index]
        shape = block.get("shape")
        if shape is None:
            continue
        from component_shape import normalize_shape, shape_helper_mask, SHAPE_HELPER_FLAG
        shape = normalize_shape(shape)
        # Validate the actual float32 values the native runtime will read;
        # rounding must not turn a legal desktop cell into a collapsed one.
        shape["points"] = [list(struct.unpack(SHAPE_POINT_FORMAT,
                                            struct.pack(SHAPE_POINT_FORMAT, *point)))
                           for point in shape["points"]]
        shape = normalize_shape(shape)
        helpers = shape_helper_mask(shape) if shape.get("helpers") else b""
        if helpers:
            shape_section_version = 2
        shape_records.extend(struct.pack(SHAPE_RECORD_HEADER_FORMAT,
                                         component["index"], len(shape["points"]) | (SHAPE_HELPER_FLAG if helpers else 0),
                                         len(shape["triangles"]), 0))
        for point in shape["points"]:
            shape_records.extend(struct.pack(SHAPE_POINT_FORMAT, *point))
        for triangle in shape["triangles"]:
            shape_records.extend(struct.pack(SHAPE_TRIANGLE_FORMAT, *triangle, 0))
        shape_records.extend(helpers)
        component["shape"] = shape
        shape_summaries.append({"component_index": component["index"], "component_id": component["id"], **shape})
    shape_section = (struct.pack(SHAPE_SECTION_HEADER_FORMAT, b"GSHP", shape_section_version, len(shape_summaries),
                                 12 + len(shape_records)) + shape_records) if shape_summaries else b""
    package_version = GRCS_SHAPE_VERSION if shape_summaries else GRCS_VERSION
    body, offsets = _pack_sections(
        [
            metadata,
            bytes(component_records),
            bytes(visual_records),
            bytes(vertex_records),
            bytes(line_records),
            bytes(motion_records),
            bytes(motion_point_records),
            bytes(spawn_records),
            bytes(respawn_records),
            string_records,
            string_data,
            bytes(shape_section),
        ]
    )
    absolute_offsets = [HEADER_SIZE + offset for offset in offsets]
    total_size = HEADER_SIZE + len(body)
    header = struct.pack(
        HEADER_FORMAT,
        GRCS_MAGIC,
        package_version,
        HEADER_SIZE,
        total_size,
        len(component_summaries),
        len(visual_summaries),
        len(collision.get("vertices", [])),
        len(collision.get("lines", [])),
        len(motion_summaries),
        len(motion_point_summaries),
        len(spawns),
        len(respawns),
        strings.count,
        len(shape_summaries),
        1 if shape_summaries else 0,
        0,
        *absolute_offsets,
    )
    package = header + body
    # Authoring identifies immutable local source endpoints, never package line
    # ordinals: direction partitions can reorder them after a rotation. Resolve
    # against the exact float32 source package before adding optional defaults.
    collision_kind_summaries = []
    collision_kind_records = bytearray()
    for block_index, component_index in block_to_component_index.items():
        authored = blocks[block_index].get("collisionKinds")
        if not authored:
            continue
        from component_collision_kinds import resolve_collision_kinds
        from tools.ingame_collision_import import package_component_source_edges
        component = component_summaries[component_index]
        if not component["flags"]["editor_wrapper"]:
            raise ValueError("collisionKinds requires an editable runtime component")
        source_edges = package_component_source_edges(package, _stable_u32(component["id"]))
        resolved = resolve_collision_kinds(authored, source_edges)
        motion = next((item for item in motion_summaries if item["component_index"] == component_index), None)
        _validate_collision_kind_spans(component, resolved, source_edges, motion)
        collision_kind_records.extend(struct.pack(">HH", component_index, len(resolved)))
        for entry in resolved:
            collision_kind_records.extend(struct.pack(">HBB", entry["line_id"], entry["kind"], 0))
        component["collisionKinds"] = authored
        collision_kind_summaries.append({"component_index": component_index,
            "component_id": component["id"], "entries": resolved})
    extension_section = shape_section
    if collision_kind_summaries:
        kind_section = struct.pack(COLLISION_KIND_SECTION_FORMAT, b"GCKD", 1,
            len(collision_kind_summaries), 12 + len(collision_kind_records)) + collision_kind_records
        extension_section = struct.pack(EXTENSION_HEADER_FORMAT, b"GEXT", 1, 0,
            20 + len(shape_section) + len(kind_section), len(shape_section), len(kind_section))
        extension_section += shape_section + kind_section
        # Existing source sections/flags are untouched; runtime applies forced
        # types after loading through the same validated geometry transaction.
        body = body[:offsets[-1]] + extension_section
        package_version = GRCS_COLLISION_KIND_VERSION
        total_size = HEADER_SIZE + len(body)
        fields = list(struct.unpack(HEADER_FORMAT, header))
        fields[1], fields[3] = package_version, total_size
        fields[13:16] = [0, 1, 0]
        package = struct.pack(HEADER_FORMAT, *fields) + body
    catalog_capacity = None
    if normalized.get("_runtimeEditorCatalog") is not None:
        # The engine separates component joints, duplicating shared package
        # vertices where needed. Reserve from that actual runtime footprint.
        joint_lines = [set(component["collision_line_ids"]) for component in component_summaries
                       if component["collision_line_ids"] and
                       (component["flags"]["editor_wrapper"] or component["motion_index"] is not None)]
        residual_lines = set(range(len(collision["lines"]))) - set().union(*joint_lines)
        if residual_lines:
            joint_lines.append(residual_lines)
        runtime_vertices = sum(len({int(collision["lines"][line_id][key])
                                    for line_id in lines for key in ("v0", "v1")})
                               for lines in joint_lines)
        clone_sources = [component for component in component_summaries
                         if component["flags"]["editor_wrapper"]]
        max_clone_vertices = max(2, max((len({
            int(collision["lines"][line_id][key])
            for line_id in component["collision_line_ids"] for key in ("v0", "v1")
        }) for component in clone_sources), default=0))
        max_clone_lines = max(1, max((len(component["collision_line_ids"]) for component in clone_sources), default=0))
        catalog_capacity = {
            "components": len(component_summaries),
            "component_limit": MAX_RUNTIME_COMPONENTS,
            "package_vertices": len(collision["vertices"]),
            "package_lines": len(collision["lines"]),
            "package_vertex_limit": MAX_PACKAGE_VERTICES,
            "package_line_limit": MAX_PACKAGE_LINES,
            "runtime_vertices_before_clones": runtime_vertices,
            "runtime_joints_before_clones": len(joint_lines),
            "max_clone_vertices": max_clone_vertices,
            "max_clone_lines": max_clone_lines,
            "clone_slots": MAX_RUNTIME_CLONES,
            "vertices_with_clones": runtime_vertices + MAX_RUNTIME_CLONES * max_clone_vertices,
            "lines_with_clones": len(collision["lines"]) + MAX_RUNTIME_CLONES * max_clone_lines,
            "joints_with_clones": len(joint_lines) + MAX_RUNTIME_CLONES,
            "vertex_limit": MAX_RUNTIME_VERTICES,
            "line_limit": MAX_RUNTIME_LINES,
            "joint_limit": MAX_RUNTIME_JOINTS,
            "package_bytes": len(package),
            "bundle_buffer_bytes": MAX_RUNTIME_BUNDLE_BYTES,
            "requires_lazy_clone_slots": True,
            "visual_archive_bytes": None,
            "memory_proof": "Bundle storage is build-sized. DAT bytes and HSD heap usage require separate runtime measurement.",
        }
        for used, limit in (("components", "component_limit"),
                            ("package_vertices", "package_vertex_limit"),
                            ("package_lines", "package_line_limit"),
                            ("vertices_with_clones", "vertex_limit"),
                            ("lines_with_clones", "line_limit"),
                            ("joints_with_clones", "joint_limit"),
                            ("package_bytes", "bundle_buffer_bytes")):
            if catalog_capacity[used] > catalog_capacity[limit]:
                raise ValueError(
                    f"runtime editor catalog capacity exceeded: {used}={catalog_capacity[used]} "
                    f"> {limit}={catalog_capacity[limit]}; select a smaller palette or increase "
                    "the corresponding runtime capacity after memory validation"
                )
    summary = {
        "schema": META_STAGE_SUMMARY_SCHEMA,
        "package_format": {
            "magic": GRCS_MAGIC.decode("ascii"),
            "version": package_version,
            "header_size": HEADER_SIZE,
            "total_size": len(package),
        },
        "source": {
            "path": str(source_path) if source_path else None,
            "format": "stage-editor-json",
            "source_manifest": _plain_json(normalized.get("sourceManifest"))
            if isinstance(normalized.get("sourceManifest"), Mapping)
            else None,
            "imported_stage": _plain_json(normalized.get("importedStage"))
            if isinstance(normalized.get("importedStage"), Mapping)
            else None,
        },
        "stage": {
            "id": stage_id,
            "id_hash": f"0x{_stable_u32(stage_id):08x}",
            "name": stage_name,
            "base_template": base_stage,
            "meta_template": meta_template,
            "camera_bounds": camera,
            "blast_zone": blast,
            "spawns": spawns,
            "respawns": respawns,
        },
        "shapes": shape_summaries,
        **({"collision_kinds": collision_kind_summaries} if collision_kind_summaries else {}),
        "runtime_editor": {
            "enabled": editor_component_policy is not None,
            "component_policy": editor_component_policy,
            "editable_gameplay_component_count": sum(
                component["kind"] == "gameplay"
                and component["flags"]["editor_wrapper"]
                and not component["flags"]["editor_palette"]
                for component in component_summaries
            ),
            "palette_component_count": sum(
                component["flags"]["editor_palette"]
                for component in component_summaries
            ),
            **({"catalog": normalized["_runtimeEditorCatalog"], "capacity": catalog_capacity}
               if catalog_capacity is not None else {}),
        },
        "counts": {
            "components": len(component_summaries),
            "visuals": len(visual_summaries),
            "vertices": len(collision.get("vertices", [])),
            "lines": len(collision.get("lines", [])),
            "motions": len(motion_summaries),
            "motion_points": len(motion_point_summaries),
            "spawns": len(spawns),
            "respawns": len(respawns),
            "strings": strings.count,
        },
        "sections": {
            name: {"offset": offset, "size": size}
            for name, offset, size in zip(
                (
                    "metadata",
                    "components",
                    "visuals",
                    "vertices",
                    "lines",
                    "motions",
                    "motion_points",
                    "spawns",
                    "respawns",
                    "strings",
                    "string_data",
                    "extensions" if collision_kind_summaries else "shapes" if shape_summaries else "reserved",
                ),
                absolute_offsets,
                (
                    len(metadata),
                    len(component_records),
                    len(visual_records),
                    len(vertex_records),
                    len(line_records),
                    len(motion_records),
                    len(motion_point_records),
                    len(spawn_records),
                    len(respawn_records),
                    len(string_records),
                    len(string_data),
                    len(extension_section),
                ),
                strict=True,
            )
        },
        "components": component_summaries,
        "visuals": visual_summaries,
        "binding_manifest": {
            "schema": META_STAGE_BINDING_SCHEMA,
            "component_count": len(binding_summaries),
            "bindings": binding_summaries,
        },
        "motions": motion_summaries,
        "motion_points": motion_point_summaries,
        "surface_manifest": surface_manifest,
        "package_sha1": hashlib.sha1(package).hexdigest(),
    }
    return CompiledMetaStage(package=package, summary=summary)


def compile_stage_file(stage_json: Path) -> CompiledMetaStage:
    stage_json = stage_json.expanduser().resolve()
    return compile_stage(json.loads(stage_json.read_text()), source_path=stage_json)
