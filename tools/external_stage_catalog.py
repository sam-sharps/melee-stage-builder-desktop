#!/usr/bin/env -S uv run python
"""Load and validate native stages imported from another Melee build."""

from __future__ import annotations

import hashlib
import json
import os
import struct
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Mapping


ROOT = Path(__file__).resolve().parents[1]
CATALOG_DIR = Path(os.environ.get("MELEE_STAGE_BUILDER_CATALOG_DIR", ROOT / "stage-editor/external-stages"))
CATALOG_PATH = CATALOG_DIR / "catalog.json"
CATALOG_SCHEMA = "melee.external_stage_catalog/v1"
COMPATIBILITY_PATH = CATALOG_DIR / "compatibility.json"
COMPATIBILITY_SCHEMA = "melee.external_stage_compatibility/v1"
MEX_STAGE_CATALOG_SCHEMA = "melee.mex_stage_catalog/v1"
MEX_STAGE_CALLBACK_FIELDS = (
    "onStageInit",
    "onUnknown1",
    "onStageLoad",
    "onStageGo",
    "onUnknown2",
    "onUnknown3",
    "onUnknown4",
)
HSD_ARCHIVE_HEADER_SIZE = 0x20
MEX_FUNCTION_HEADER_SIZE = 0x20
MEX_FUNCTION_RELOCATION_SIZE = 0x8
MEX_FUNCTION_ENTRY_SIZE = 0x8
MEX_MAP_GOBJ_FUNCTION_ENTRY_SIZE = 0x14
MEX_FUNCTION_SUPPORTED_RELOCATION_COMMANDS = frozenset({1, 4, 6, 10, 26})
EXTERNAL_STAGE_STATUSES = frozenset(
    {"playable", "static_only", "unsupported", "blocked"}
)
# Texture/music variants retain the matching retail StageData and callbacks.
# These are internal stage IDs followed by external load IDs, not m-ex IDs.
RETAIL_SKIN_ROUTES = {
    "battlefield": (36, 31),
    "dream_land": (28, 28),
    "fountain_of_dreams": (12, 2),
    "final_destination": (37, 32),
    "yoshis_story": (10, 8),
    "pokemon_stadium": (16, 3),
}
MEX_CALLBACK_FAMILY_BY_STAGE_INIT = {
    0x80223868: ("tseak", 4),
    0x8021FC64: ("tcaptain", 4),
    0x80222E80: ("tpikachu", 4),
    0x8022022C: ("tdonkey", 4),
    0x801E3030: ("story", 4),
    0x80213464: ("greens", 7),
    0x8021A740: ("last", 10),
    0x80219CA4: ("battle", 7),
    # M-ex exports the six ordinary Dream Land rows through its collision
    # controller. Retail's remaining three actor rows are not in this table.
    0x802107E0: ("oldpupupu", 6),
    0x8020E79C: ("oldyoshi", 6),
    0x801FA90C: ("inishie1", 4),
}


def _resolve_catalog_path(raw_path: object, *, label: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise RuntimeError(f"{label} must be a non-empty relative path")
    path = (CATALOG_PATH.parent / raw_path).resolve()
    if not path.is_relative_to(ROOT):
        raise RuntimeError(f"{label} escapes the project: {raw_path}")
    if not path.is_file():
        raise RuntimeError(f"{label} does not exist: {path}")
    return path


def _resolve_root_path(raw_path: object, *, label: str) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise RuntimeError(f"{label} must be a non-empty project-relative path")
    path = (ROOT / raw_path).resolve()
    if not path.is_relative_to(ROOT):
        raise RuntimeError(f"{label} escapes the project: {raw_path}")
    if not path.is_file():
        raise RuntimeError(f"{label} does not exist: {path}")
    return path


def _iso_filename(raw_path: object, *, label: str) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise RuntimeError(f"{label} must be a non-empty filename")
    filename = raw_path.strip()
    if Path(filename).name != filename or "/" in filename or "\\" in filename:
        raise RuntimeError(f"{label} must be installed at the ISO root: {filename}")
    try:
        filename.encode("ascii")
    except UnicodeEncodeError as exc:
        raise RuntimeError(f"{label} must be ASCII: {filename}") from exc
    return filename


def _iso_root_filename(raw_path: object, *, label: str) -> str:
    """Normalize source descriptors that sometimes omit their leading slash."""

    if not isinstance(raw_path, str) or not raw_path.strip():
        raise RuntimeError(f"{label} must be a non-empty filename")
    normalized = raw_path.strip().replace("\\", "/")
    filename = _iso_filename(Path(normalized).name, label=label)
    return f"/{filename}"


def _map_callback_family(callbacks: Mapping[str, object]) -> tuple[str, int]:
    stage_init = int(callbacks["onStageInit"])
    return MEX_CALLBACK_FAMILY_BY_STAGE_INIT.get(stage_init, ("unsupported", 0))


def _digest_file(path: Path, algorithm: str) -> str:
    digest = hashlib.new(algorithm)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# The full catalog retains these two stable IDs even in installations where
# the independently distributed recordings could not be reproduced exactly.
OPTIONAL_MANGO_MUSIC = {
    "mango_2010:147:ffx_battle_theme": (
        "ExMangoFFX.hps", "f43c7e9188434c9fc701c98bb99ad543a10bc2bdce70a7e27d58733813eb7b64",
        "melee:78:sp_end",
    ),
    "mango_2010:148:beat_to_wonderland": (
        "ExMangoBeat.hps", "262812f90e56cd8745ee11f1b2f83996c471e8358af4eeb96eed90c94edf9f6f",
        "melee:96:ystory",
    ),
}


@lru_cache(maxsize=8)
def _optional_recording_digest(path: Path, stamp: tuple[int, ...]) -> str:
    return _digest_file(path, "sha256")


def optional_music_fallbacks() -> dict[str, str]:
    missing = {}
    folder = ROOT / "stage-editor/external-stages/mango_2010/audio"
    for track_id, (filename, expected, fallback) in OPTIONAL_MANGO_MUSIC.items():
        path = folder / filename
        try:
            stat = path.stat()
            actual = _optional_recording_digest(path, (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
        except OSError:
            actual = None
        if actual != expected:
            missing[track_id] = fallback
    return missing


def _verified_file_provenance(
    raw_file: Mapping[str, object],
    source_path: Path,
    *,
    stage_id: object,
    iso_path: str,
) -> dict[str, object]:
    missing = [
        field
        for field in ("expected_size", "expected_sha1", "expected_md5")
        if raw_file.get(field) in (None, "")
    ]
    if missing:
        raise RuntimeError(
            f"External stage {stage_id} file {iso_path} is missing required "
            f"fingerprints: {', '.join(missing)}"
        )
    expected_size = int(raw_file["expected_size"])
    expected_sha1 = str(raw_file["expected_sha1"]).casefold()
    expected_md5 = str(raw_file["expected_md5"]).casefold()
    actual_size = source_path.stat().st_size
    if actual_size != expected_size:
        raise RuntimeError(
            f"External stage {stage_id} file {iso_path} size mismatch: "
            f"expected {expected_size}, got {actual_size}"
        )
    actual_sha1 = _digest_file(source_path, "sha1")
    if actual_sha1.casefold() != expected_sha1:
        raise RuntimeError(
            f"External stage {stage_id} file {iso_path} SHA1 mismatch: "
            f"expected {expected_sha1}, got {actual_sha1}"
        )
    actual_md5 = _digest_file(source_path, "md5")
    if actual_md5.casefold() != expected_md5:
        raise RuntimeError(
            f"External stage {stage_id} file {iso_path} MD5 mismatch: "
            f"expected {expected_md5}, got {actual_md5}"
        )
    return {
        "expected_size": expected_size,
        "expected_sha1": expected_sha1,
        "expected_md5": expected_md5,
    }


def _expanded_files(stage: Mapping[str, object]) -> list[dict]:
    raw_files = stage.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise RuntimeError(f"External stage {stage.get('id')} has no files")

    files: list[dict] = []
    seen_iso_paths: set[str] = set()
    for file_index, raw_file in enumerate(raw_files):
        if not isinstance(raw_file, Mapping):
            raise RuntimeError(
                f"External stage {stage.get('id')} file {file_index} must be an object"
            )
        role = str(raw_file.get("role") or "support")
        if role == "music" and stage.get("source") == "mango_2010":
            absent = optional_music_fallbacks()
            if any(raw_file.get("iso_path") == OPTIONAL_MANGO_MUSIC[key][0]
                   and raw_file.get("source_path") == f"mango_2010/audio/{OPTIONAL_MANGO_MUSIC[key][0]}"
                   for key in absent):
                continue
        raw_glob = raw_file.get("glob")
        if raw_glob is not None:
            if not isinstance(raw_glob, str) or not raw_glob:
                raise RuntimeError(f"External stage {stage.get('id')} has an invalid glob")
            excluded = {
                _resolve_catalog_path(path, label="external stage excluded file")
                for path in raw_file.get("exclude", [])
            }
            paths = sorted(
                path.resolve()
                for path in CATALOG_PATH.parent.glob(raw_glob)
                if path.is_file() and path.resolve() not in excluded
            )
            if not paths:
                raise RuntimeError(
                    f"External stage {stage.get('id')} glob matched no files: {raw_glob}"
                )
            entries = [(path, path.name) for path in paths]
        else:
            path = _resolve_catalog_path(
                raw_file.get("source_path"),
                label=f"external stage {stage.get('id')} file",
            )
            entries = [
                (
                    path,
                    _iso_filename(
                        raw_file.get("iso_path") or path.name,
                        label=f"external stage {stage.get('id')} ISO path",
                    ),
                )
            ]

        for source_path, iso_path in entries:
            iso_path = _iso_filename(
                iso_path, label=f"external stage {stage.get('id')} ISO path"
            )
            if iso_path in seen_iso_paths:
                raise RuntimeError(
                    f"External stage {stage.get('id')} repeats ISO file {iso_path}"
                )
            seen_iso_paths.add(iso_path)
            entry = {
                "role": role,
                "source_path": source_path,
                "iso_path": iso_path,
            }
            entry.update(
                _verified_file_provenance(
                    raw_file,
                    source_path,
                    stage_id=stage.get("id"),
                    iso_path=iso_path,
                )
            )
            if "music_id" in raw_file:
                entry["music_id"] = int(raw_file["music_id"])
                entry["weight"] = int(raw_file.get("weight", 100))
            files.append(entry)
    return files


def _verified_manifest_file(
    raw_file: Mapping[str, object],
    *,
    label: str,
) -> dict[str, object]:
    path = _resolve_root_path(raw_file.get("path"), label=label)
    missing = [
        field for field in ("size", "sha1", "md5") if raw_file.get(field) in (None, "")
    ]
    if missing:
        raise RuntimeError(f"{label} is missing {', '.join(missing)}")
    expected_size = int(raw_file["size"])
    expected_sha1 = str(raw_file["sha1"]).casefold()
    expected_md5 = str(raw_file["md5"]).casefold()
    if path.stat().st_size != expected_size:
        raise RuntimeError(
            f"{label} size mismatch: expected {expected_size}, got {path.stat().st_size}"
        )
    actual_sha1 = _digest_file(path, "sha1")
    actual_md5 = _digest_file(path, "md5")
    if actual_sha1.casefold() != expected_sha1:
        raise RuntimeError(
            f"{label} SHA1 mismatch: expected {expected_sha1}, got {actual_sha1}"
        )
    if actual_md5.casefold() != expected_md5:
        raise RuntimeError(
            f"{label} MD5 mismatch: expected {expected_md5}, got {actual_md5}"
        )
    return {
        "path": path,
        "size": expected_size,
        "sha1": expected_sha1,
        "md5": expected_md5,
    }


def _catalog_stage_file_manifest(
    stage_id: str,
    raw_catalog_stage: Mapping[str, object],
    source_path: Path,
) -> dict[str, object]:
    for raw_file in _expanded_files(raw_catalog_stage):
        if raw_file["role"] != "stage":
            continue
        if Path(raw_file["source_path"]).resolve() != source_path.resolve():
            continue
        return {
            "path": source_path,
            "size": int(raw_file["expected_size"]),
            "sha1": str(raw_file["expected_sha1"]),
            "md5": str(raw_file["expected_md5"]),
        }
    raise RuntimeError(
        f"External stage {stage_id} catalog entry does not fingerprint "
        f"{source_path.relative_to(ROOT)}"
    )


def _stage_source_dat_manifests(
    raw_stages: Iterable[Mapping[str, object]],
    profiles: Mapping[str, object],
    raw_catalog_by_id: Mapping[str, Mapping[str, object]],
) -> dict[str, dict[int, dict[str, object]]]:
    by_descriptor_source: dict[str, dict[int, dict[str, object]]] = {}
    for raw_stage in raw_stages:
        stage_id = str(raw_stage.get("id") or "").strip()
        if not stage_id:
            continue
        profile_id = str(raw_stage.get("profile") or "").strip()
        profile = profiles.get(profile_id)
        if not isinstance(profile, Mapping):
            continue
        descriptor_source_id = profile.get("descriptor_source")
        if descriptor_source_id is None:
            continue
        raw_catalog_stage = raw_catalog_by_id.get(stage_id)
        if raw_catalog_stage is None:
            continue
        source_path = _resolve_catalog_path(
            raw_stage.get("source_dat"),
            label=f"external stage compatibility {stage_id} source DAT",
        )
        try:
            internal_id = int(raw_stage["source_internal_stage_id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(
                f"External stage {stage_id} has no MxDt internal stage ID"
            ) from exc
        by_descriptor_source.setdefault(str(descriptor_source_id), {})[
            internal_id
        ] = _catalog_stage_file_manifest(stage_id, raw_catalog_stage, source_path)
    return by_descriptor_source


def _source_runtime_descriptors(
    source_id: str,
    descriptor_source: Mapping[str, object],
    source_dat_by_internal_id: Mapping[int, Mapping[str, object]],
) -> dict[str, object]:
    stage_catalog_path = _resolve_catalog_path(
        descriptor_source.get("stage_catalog_path")
        or str(Path(str(descriptor_source["source_path"])).parent / "stage-catalog.json"),
        label=f"external descriptor source {source_id} stage catalog",
    )
    payload = json.loads(stage_catalog_path.read_bytes())
    if payload.get("schema") != MEX_STAGE_CATALOG_SCHEMA:
        raise RuntimeError(
            f"Unsupported {source_id} stage catalog schema: "
            f"{payload.get('schema')}"
        )
    source_file = payload.get("source")
    if not isinstance(source_file, Mapping):
        raise RuntimeError(f"{source_id} stage catalog has no MxDt source manifest")
    mxdt = _verified_manifest_file(source_file, label=f"{source_id} MxDt.dat")
    if Path(mxdt["path"]) != Path(descriptor_source["source_path"]):
        raise RuntimeError(
            f"{source_id} stage catalog source does not match descriptor source"
        )
    mxdt_data = Path(mxdt["path"]).read_bytes()
    raw_stages = payload.get("stages")
    if not isinstance(raw_stages, list):
        raise RuntimeError(f"{source_id} stage catalog stages must be a list")
    require_all_custom_descriptors = bool(
        descriptor_source.get("require_all_custom_descriptors")
    )

    stages: list[dict[str, object]] = []
    by_internal_id: dict[int, dict[str, object]] = {}
    by_source_path: dict[Path, dict[str, object]] = {}
    for raw_stage in raw_stages:
        if not isinstance(raw_stage, Mapping):
            raise RuntimeError(f"{source_id} stage descriptors must be objects")
        internal_id = int(raw_stage["internalId"])
        # A curated replacement can occupy a retail slot in its source mod.
        # Its source classification stays truthful; an explicit fingerprinted
        # installation entry, rather than that classification, opts it in.
        if (raw_stage.get("classification") != "custom"
                and internal_id not in source_dat_by_internal_id):
            continue
        if internal_id in by_internal_id:
            raise RuntimeError(f"{source_id} repeats internal stage ID {internal_id}")
        callbacks = raw_stage.get("callbacks")
        if not isinstance(callbacks, Mapping):
            raise RuntimeError(
                f"{source_id} stage {internal_id} has no callback descriptor"
            )
        missing_callbacks = [
            field for field in MEX_STAGE_CALLBACK_FIELDS if field not in callbacks
        ]
        if missing_callbacks:
            raise RuntimeError(
                f"{source_id} stage {internal_id} is missing callback fields: "
                + ", ".join(missing_callbacks)
            )
        callback_family, map_callback_count = _map_callback_family(callbacks)
        directory_file = raw_stage.get("directoryFile")
        if isinstance(directory_file, Mapping) and directory_file.get("available") is True:
            source_dat = _verified_manifest_file(
                directory_file,
                label=f"{source_id} stage {internal_id} source DAT",
            )
        else:
            source_dat = dict(source_dat_by_internal_id.get(internal_id) or {})
            if not source_dat:
                if not require_all_custom_descriptors:
                    continue
                raise RuntimeError(
                    f"{source_id} stage {internal_id} source DAT is unavailable"
                )
        file_name = _iso_root_filename(
            str(raw_stage.get("fileName") or ""),
            label=f"{source_id} stage {internal_id} descriptor filename",
        )
        source_stage_filename = f"/{Path(source_dat['path']).name}"
        if file_name != source_stage_filename:
            raise RuntimeError(
                f"{source_id} stage {internal_id} descriptor filename "
                f"{file_name!r} does not match {source_stage_filename!r}"
            )
        moving_pointer = int(raw_stage.get("movingCollisionPointer") or 0)
        moving_count = int(raw_stage.get("movingCollisionPointCount") or 0)
        if moving_count < 0 or (moving_count == 0) != (moving_pointer == 0):
            raise RuntimeError(
                f"{source_id} stage {internal_id} has inconsistent moving-collision "
                "metadata"
            )
        map_functions = int(raw_stage.get("mapGobjFunctions") or 0)
        if map_functions <= 0:
            raise RuntimeError(
                f"{source_id} stage {internal_id} has no map-GObj function table"
            )
        stage_dat = Path(source_dat["path"]).read_bytes()
        public_symbols = _archive_public_symbols(
            stage_dat,
            label=f"{source_id} stage {internal_id} source DAT",
        )
        try:
            map_head_offset = public_symbols["map_head"]
        except KeyError as exc:
            raise RuntimeError(
                f"{source_id} stage {internal_id} DAT has no map_head"
            ) from exc
        map_gobj_count = _read_u32(
            stage_dat,
            HSD_ARCHIVE_HEADER_SIZE + map_head_offset + 0x0C,
            label=f"{source_id} stage {internal_id} map count",
        )
        if map_gobj_count <= 0 or map_gobj_count > 256:
            raise RuntimeError(
                f"{source_id} stage {internal_id} has invalid map-GObj count "
                f"{map_gobj_count}"
            )
        callback_table_mode = "archive_relative"
        direct_callback_table_address = 0
        if 0x80000000 <= map_functions < 0x81800000:
            callback_table_mode = "direct_address"
            direct_callback_table_address = map_functions
            map_function_addresses: list[int] = []
        else:
            if map_callback_count:
                map_table_start, map_table_end = _archive_data_range(
                    mxdt_data,
                    map_functions,
                    map_callback_count * MEX_MAP_GOBJ_FUNCTION_ENTRY_SIZE,
                    label=f"{source_id} stage {internal_id} map-GObj function table",
                )
                map_function_addresses = sorted(
                    {
                        value
                        for row in struct.iter_unpack(
                            ">5I", mxdt_data[map_table_start:map_table_end]
                        )
                        # StageCallbacks ends with a flags word. In particular,
                        # 0x80000000 is a valid flag, not a vanilla code address.
                        for value in row[:4]
                        if 0x80000000 <= value < 0x81800000
                    }
                )
            else:
                map_function_addresses = []
        lifecycle_addresses = {
            int(callbacks[field])
            for field in MEX_STAGE_CALLBACK_FIELDS
            if 0x80000000 <= int(callbacks[field]) < 0x81800000
        }
        callback_addresses = lifecycle_addresses | set(map_function_addresses)
        if direct_callback_table_address:
            callback_addresses.add(direct_callback_table_address)
        stage = {
            "internal_stage_id": internal_id,
            "declared_internal_stage_id": int(raw_stage["declaredInternalId"]),
            "name": str(raw_stage.get("name") or ""),
            "file_name": file_name,
            "callbacks": {
                field: f"0x{int(callbacks[field]):08X}"
                for field in MEX_STAGE_CALLBACK_FIELDS
            },
            "map_gobj_functions_offset": map_functions,
            "map_gobj_functions_offset_hex": f"0x{map_functions:X}",
            "callback_family": callback_family,
            "callback_table_mode": callback_table_mode,
            "direct_callback_table_address": (
                f"0x{direct_callback_table_address:08X}"
                if direct_callback_table_address
                else None
            ),
            "map_gobj_count": map_gobj_count,
            "map_callback_count": map_callback_count,
            "map_gobj_function_addresses": [
                f"0x{address:08X}" for address in map_function_addresses
            ],
            "moving_collision_pointer": moving_pointer,
            "moving_collision_pointer_hex": (
                f"0x{moving_pointer:X}" if moving_pointer else "0x0"
            ),
            "moving_collision_point_count": moving_count,
            "vanilla_callback_addresses": [
                f"0x{address:08X}" for address in sorted(callback_addresses)
            ],
            "source_dat": {
                **{
                    key: value
                    for key, value in source_dat.items()
                    if key != "path"
                },
                "path": str(Path(source_dat["path"]).relative_to(ROOT)),
            },
        }
        stages.append(stage)
        by_internal_id[internal_id] = stage
        by_source_path[Path(source_dat["path"])] = stage

    return {
        "schema": MEX_STAGE_CATALOG_SCHEMA,
        "path": stage_catalog_path,
        "mxdt": {
            **{key: value for key, value in mxdt.items() if key != "path"},
            "path": str(Path(mxdt["path"]).relative_to(ROOT)),
        },
        "stages": stages,
        "by_internal_id": by_internal_id,
        "by_source_path": by_source_path,
    }


def _raw_installation_catalog() -> tuple[dict[str, object], dict[str, Mapping]]:
    payload = json.loads(CATALOG_PATH.read_bytes())
    if payload.get("schema") != CATALOG_SCHEMA:
        raise RuntimeError(
            f"Unsupported external stage catalog schema: {payload.get('schema')}"
        )
    raw_stages = payload.get("stages")
    if not isinstance(raw_stages, list):
        raise RuntimeError("External stage catalog stages must be a list")
    by_id: dict[str, Mapping] = {}
    for raw_stage in raw_stages:
        if not isinstance(raw_stage, Mapping):
            raise RuntimeError("External stage catalog entries must be objects")
        stage_id = str(raw_stage.get("id") or "").strip()
        if not stage_id or stage_id in by_id:
            raise RuntimeError(f"Invalid or duplicate external stage id: {stage_id!r}")
        by_id[stage_id] = raw_stage
    return payload, by_id


def _installation_contract(
    stage_id: str,
    status: str,
    profile: Mapping[str, object],
    raw_catalog_stage: Mapping[str, object] | None,
) -> dict[str, object]:
    selectable = status == "playable"
    if selectable and raw_catalog_stage is None:
        raise RuntimeError(
            f"Playable external stage {stage_id} has no catalog installation entry"
        )
    if selectable and raw_catalog_stage.get("authoring_only") is True:
        raise RuntimeError(
            f"Playable external stage {stage_id} is marked authoring_only"
        )
    if (
        not selectable
        and raw_catalog_stage is not None
        and raw_catalog_stage.get("authoring_only") is not True
    ):
        raise RuntimeError(
            f"Non-playable external stage {stage_id} has an installable catalog entry"
        )

    candidate_files: list[dict[str, object]] = []
    stage_select: dict[str, object] | None = None
    if raw_catalog_stage is not None:
        for raw_file in _expanded_files(raw_catalog_stage):
            source_path = Path(raw_file["source_path"])
            candidate_files.append(
                {
                    "role": str(raw_file["role"]),
                    "source_path": str(source_path.relative_to(ROOT)),
                    "iso_path": str(raw_file["iso_path"]),
                    "size": int(raw_file["expected_size"]),
                    "sha1": str(raw_file["expected_sha1"]),
                    "md5": str(raw_file["expected_md5"]),
                }
            )
        stage_select = {
            "name": str(raw_catalog_stage.get("name") or stage_id),
            "menu_icon": str(raw_catalog_stage.get("menu_icon") or ""),
            "thumbnail": (
                str(raw_catalog_stage.get("thumbnail"))
                if raw_catalog_stage.get("thumbnail")
                else None
            ),
            "runtime_kind": int(raw_catalog_stage.get("runtime_kind") or 0),
            "runtime_host_internal_stage_id": int(
                raw_catalog_stage.get("runtime_host_internal_stage_id") or 0
            ),
            "load_id": int(raw_catalog_stage.get("load_id") or 0),
        }
        stage_select["ready"] = all(
            (
                stage_select["name"],
                stage_select["menu_icon"],
                stage_select["thumbnail"],
                stage_select["runtime_kind"]
                or profile.get("runtime_descriptor") == "retail_stage_callbacks",
                stage_select["runtime_host_internal_stage_id"],
            )
        )
    if selectable and (stage_select is None or stage_select["ready"] is not True):
        raise RuntimeError(
            f"Playable external stage {stage_id} has incomplete stage-select metadata"
        )

    return {
        "selectable": selectable,
        "catalog_entry": stage_id if raw_catalog_stage is not None else None,
        "catalog_mode": (
            "installable"
            if selectable
            else "authoring_only"
            if raw_catalog_stage is not None
            else "inventory_only"
        ),
        "runtime_descriptor": str(
            profile.get("runtime_descriptor") or "unspecified"
        ),
        "candidate_files": candidate_files,
        "installed_files": list(candidate_files) if selectable else [],
        "stage_select": stage_select,
    }


def _runtime_function_roots(stage: Mapping[str, object]) -> list[dict[str, str]]:
    raw_roots = stage.get("runtime_function_roots")
    if not isinstance(raw_roots, list) or not raw_roots:
        raise RuntimeError(
            f"External stage {stage.get('id')} must declare runtime_function_roots"
        )
    roots: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, raw_root in enumerate(raw_roots):
        if not isinstance(raw_root, Mapping):
            raise RuntimeError(
                f"External stage {stage.get('id')} runtime function root {index} "
                "must be an object"
            )
        name = str(raw_root.get("name") or "").strip()
        container = str(raw_root.get("container") or "single").strip()
        if not name or name in seen:
            raise RuntimeError(
                f"External stage {stage.get('id')} has an invalid or duplicate "
                f"runtime function root: {name!r}"
            )
        if container not in {"single", "array"}:
            raise RuntimeError(
                f"External stage {stage.get('id')} runtime function root {name} "
                f"has unsupported container {container!r}"
            )
        seen.add(name)
        roots.append({"name": name, "container": container})
    return roots


def _retail_skin_runtime_contract(
    stage: Mapping[str, object], stage_path: Path
) -> dict[str, object]:
    """Restrict callback-free imports to an explicitly supported retail skin.

    Exact gameplay/texture-only equivalence is checked against the build's
    clean source DAT before packaging. This gate binds that asset to its
    original callback family instead of accepting arbitrary kind-zero imports.
    """
    parent = stage.get("skin_of")
    route = RETAIL_SKIN_ROUTES.get(parent) if isinstance(parent, str) else None
    if (
        route is None
        or stage.get("runtime_kind") != 0
        or (stage.get("runtime_host_internal_stage_id"), stage.get("load_id")) != route
        or stage.get("runtime_function_roots") != []
    ):
        raise RuntimeError(
            f"Retail skin {stage.get('id')} requires its original parent, host, "
            "load ID and empty runtime function roots"
        )
    symbols = _archive_public_symbols(stage_path.read_bytes(), label=str(stage_path))
    if not {"map_head", "coll_data", "grGroundParam"} <= symbols.keys():
        raise RuntimeError(f"Retail skin {stage.get('id')} lacks stage data roots")
    if {"grFunction", "itFunction"} & symbols.keys():
        raise RuntimeError(f"Retail skin {stage.get('id')} contains external callbacks")
    return {
        "schema": "melee.retail_stage_skin_runtime/v1",
        "stage_id": stage["id"],
        "mode": "retail_stage_callbacks",
        "parent": parent,
        "host_internal_stage_id": route[0],
        "load_id": route[1],
    }


@lru_cache(maxsize=1)
def compatibility_manifest() -> dict:
    payload = json.loads(COMPATIBILITY_PATH.read_bytes())
    if payload.get("schema") != COMPATIBILITY_SCHEMA:
        raise RuntimeError(
            "Unsupported external stage compatibility schema: "
            f"{payload.get('schema')}"
        )
    profiles = payload.get("profiles")
    callback_profiles = payload.get("callback_profiles")
    raw_descriptor_sources = payload.get("descriptor_sources")
    raw_stages = payload.get("stages")
    if not isinstance(profiles, Mapping):
        raise RuntimeError("External stage compatibility profiles must be an object")
    if not isinstance(callback_profiles, Mapping):
        raise RuntimeError(
            "External stage compatibility callback_profiles must be an object"
        )
    if not isinstance(raw_descriptor_sources, Mapping):
        raise RuntimeError(
            "External stage compatibility descriptor_sources must be an object"
        )
    if not isinstance(raw_stages, list):
        raise RuntimeError("External stage compatibility stages must be a list")
    _raw_catalog, raw_catalog_by_id = _raw_installation_catalog()

    descriptor_sources: dict[str, dict[str, object]] = {}
    for source_id, raw_source in raw_descriptor_sources.items():
        if not isinstance(raw_source, Mapping):
            raise RuntimeError(
                f"External descriptor source {source_id} must be an object"
            )
        if raw_source.get("format") != "mex_mxdt":
            raise RuntimeError(
                f"External descriptor source {source_id} has unsupported format "
                f"{raw_source.get('format')!r}"
            )
        source_path = _resolve_catalog_path(
            raw_source.get("source_path"),
            label=f"external descriptor source {source_id}",
        )
        iso_path = _iso_filename(
            raw_source.get("iso_path"),
            label=f"external descriptor source {source_id} ISO path",
        )
        provenance = _verified_file_provenance(
            raw_source,
            source_path,
            stage_id=source_id,
            iso_path=iso_path,
        )
        per_slot_fields = raw_source.get("per_slot_fields")
        if (
            raw_source.get("adapter_status") != "required"
            or not isinstance(per_slot_fields, list)
            or set(per_slot_fields)
            != {
                "descriptor_source_filename",
                "source_internal_stage_id",
                "source_stage_filename",
            }
        ):
            raise RuntimeError(
                f"External descriptor source {source_id} has an incomplete "
                "adapter contract"
            )
        descriptor_sources[str(source_id)] = {
            **dict(raw_source),
            "source_path": source_path,
            "iso_path": iso_path,
            **provenance,
        }
    source_dat_by_descriptor_source = _stage_source_dat_manifests(
        raw_stages,
        profiles,
        raw_catalog_by_id,
    )
    source_catalogs = {
        source_id: _source_runtime_descriptors(
            source_id,
            source,
            source_dat_by_descriptor_source.get(source_id, {}),
        )
        for source_id, source in descriptor_sources.items()
    }

    stages: list[dict[str, object]] = []
    stage_ids: set[str] = set()
    status_counts = {status: 0 for status in sorted(EXTERNAL_STAGE_STATUSES)}
    for raw_stage in raw_stages:
        if not isinstance(raw_stage, Mapping):
            raise RuntimeError("External stage compatibility entries must be objects")
        stage_id = str(raw_stage.get("id") or "").strip()
        if not stage_id or stage_id in stage_ids:
            raise RuntimeError(
                f"Invalid or duplicate external stage compatibility id: {stage_id!r}"
            )
        profile_id = str(raw_stage.get("profile") or "").strip()
        profile = profiles.get(profile_id)
        if not isinstance(profile, Mapping):
            raise RuntimeError(
                f"External stage {stage_id} references unknown compatibility "
                f"profile {profile_id!r}"
            )
        descriptor_source_id = profile.get("descriptor_source")
        descriptor_source = None
        if descriptor_source_id is not None:
            descriptor_source = descriptor_sources.get(str(descriptor_source_id))
            if not isinstance(descriptor_source, Mapping):
                raise RuntimeError(
                    f"External stage {stage_id} references unknown descriptor "
                    f"source {descriptor_source_id!r}"
                )
        status = str(profile.get("status") or "")
        if status not in EXTERNAL_STAGE_STATUSES:
            raise RuntimeError(
                f"External stage compatibility profile {profile_id} has invalid "
                f"status {status!r}"
            )
        reasons = profile.get("reasons")
        if (
            not isinstance(reasons, list)
            or not reasons
            or not all(isinstance(reason, str) and reason.strip() for reason in reasons)
        ):
            raise RuntimeError(
                f"External stage compatibility profile {profile_id} must explain "
                "its status"
            )
        required_runtime_features = profile.get("required_runtime_features")
        if (
            not isinstance(required_runtime_features, list)
            or not required_runtime_features
            or not all(
                isinstance(feature, str) and feature.strip()
                for feature in required_runtime_features
            )
        ):
            raise RuntimeError(
                f"External stage compatibility profile {profile_id} must list "
                "required_runtime_features"
            )
        callback_profile_id = raw_stage.get("callback_profile")
        callback_profile = None
        if callback_profile_id is not None:
            callback_profile = callback_profiles.get(str(callback_profile_id))
            if not isinstance(callback_profile, Mapping):
                raise RuntimeError(
                    f"External stage {stage_id} references unknown callback profile "
                    f"{callback_profile_id!r}"
                )
        source_path = _resolve_catalog_path(
            raw_stage.get("source_dat"),
            label=f"external stage compatibility {stage_id} source DAT",
        )
        source_id = str(raw_stage.get("source") or "").strip()
        raw_catalog_stage = raw_catalog_by_id.get(stage_id)
        if (
            raw_catalog_stage is not None
            and str(raw_catalog_stage.get("source") or "") != source_id
        ):
            raise RuntimeError(
                f"External stage {stage_id} source differs between catalog and "
                "compatibility manifest"
            )

        source_runtime_descriptor = None
        if descriptor_source is not None:
            if status == "playable" and callback_profile is None:
                raise RuntimeError(
                    f"Playable external stage {stage_id} has no callback profile"
                )
            try:
                internal_id = int(raw_stage["source_internal_stage_id"])
                source_catalog = source_catalogs[str(descriptor_source_id)]
                source_runtime_descriptor = source_catalog["by_internal_id"][internal_id]
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError(
                    f"External stage {stage_id} has no matching MxDt descriptor"
                ) from exc
            if Path(source_runtime_descriptor["source_dat"]["path"]) != (
                source_path.relative_to(ROOT)
            ):
                raise RuntimeError(
                    f"External stage {stage_id} source DAT does not match its "
                    "MxDt descriptor"
                )
            if str(source_runtime_descriptor["name"]) != str(raw_stage.get("name")):
                raise RuntimeError(
                    f"External stage {stage_id} name does not match its MxDt "
                    "descriptor"
                )
            if callback_profile is not None:
                expected_init = int(str(callback_profile["on_stage_init"]), 0)
                observed_init = int(
                    str(source_runtime_descriptor["callbacks"]["onStageInit"]), 0
                )
                if observed_init != expected_init:
                    raise RuntimeError(
                        f"External stage {stage_id} callback profile does not match "
                        "its MxDt descriptor"
                    )
            expected_moving_count = int(
                raw_stage.get("moving_collision_point_count") or 0
            )
            observed_moving_count = int(
                source_runtime_descriptor["moving_collision_point_count"]
            )
            if observed_moving_count != expected_moving_count:
                raise RuntimeError(
                    f"External stage {stage_id} moving-collision count does not "
                    "match its MxDt descriptor"
                )

        installation = _installation_contract(
            stage_id,
            status,
            profile,
            raw_catalog_stage,
        )
        if (
            status == "playable"
            and callback_profile is not None
            and installation["stage_select"][
                "runtime_host_internal_stage_id"
            ]
            != int(callback_profile["host_internal_stage_id"])
        ):
            raise RuntimeError(
                f"Playable external stage {stage_id} runtime host does not match "
                "its callback profile"
            )
        if (
            status == "playable"
            and callback_profile is not None
            and callback_profile.get("host_supported_by_current_bridge") is not True
        ):
            raise RuntimeError(
                f"Playable external stage {stage_id} uses a callback profile "
                "unsupported by the current bridge"
            )
        runtime_descriptor = None
        if source_runtime_descriptor is not None:
            if descriptor_source is None:
                raise RuntimeError(
                    f"External stage {stage_id} has no MxDt descriptor source"
                )
            stage_dat = source_runtime_descriptor["source_dat"]
            runtime_descriptor = {
                "schema": str(descriptor_source["adapter_contract"]),
                "adapter_status": str(descriptor_source["adapter_status"]),
                "descriptor_source_id": str(descriptor_source_id),
                "descriptor_source_filename": f"/{descriptor_source['iso_path']}",
                "source_internal_stage_id": int(
                    source_runtime_descriptor["internal_stage_id"]
                ),
                "source_stage_filename": str(
                    source_runtime_descriptor["file_name"]
                ),
                "callbacks": dict(source_runtime_descriptor["callbacks"]),
                "map_gobj_functions_offset": int(
                    source_runtime_descriptor["map_gobj_functions_offset"]
                ),
                "map_gobj_functions_offset_hex": str(
                    source_runtime_descriptor["map_gobj_functions_offset_hex"]
                ),
                "callback_table_mode": str(
                    source_runtime_descriptor["callback_table_mode"]
                ),
                "direct_callback_table_address": source_runtime_descriptor[
                    "direct_callback_table_address"
                ],
                "map_gobj_count": int(
                    source_runtime_descriptor["map_gobj_count"]
                ),
                "map_callback_count": int(
                    source_runtime_descriptor["map_callback_count"]
                ),
                "vanilla_callback_addresses": list(
                    source_runtime_descriptor["vanilla_callback_addresses"]
                ),
                "moving_collision_pointer": int(
                    source_runtime_descriptor["moving_collision_pointer"]
                ),
                "moving_collision_point_count": int(
                    source_runtime_descriptor["moving_collision_point_count"]
                ),
            }
            required_runtime_files = [
                {
                    "role": "stage",
                    "source_path": str(stage_dat["path"]),
                    "iso_path": str(runtime_descriptor["source_stage_filename"]).lstrip(
                        "/"
                    ),
                    "size": int(stage_dat["size"]),
                    "sha1": str(stage_dat["sha1"]),
                    "md5": str(stage_dat["md5"]),
                },
                {
                    "role": "runtime_descriptor_source",
                    "source_path": str(
                        Path(descriptor_source["source_path"]).relative_to(ROOT)
                    ),
                    "iso_path": str(descriptor_source["iso_path"]),
                    "size": int(descriptor_source["expected_size"]),
                    "sha1": str(descriptor_source["expected_sha1"]),
                    "md5": str(descriptor_source["expected_md5"]),
                },
            ]
            candidate_by_iso = {
                str(entry["iso_path"]): entry
                for entry in installation["candidate_files"]
            }
            for required in required_runtime_files:
                candidate_by_iso.setdefault(str(required["iso_path"]), required)
            installation["candidate_files"] = list(candidate_by_iso.values())
            if status == "playable":
                installed_by_iso = {
                    str(entry["iso_path"]): entry
                    for entry in installation["installed_files"]
                }
                for candidate in required_runtime_files:
                    installed = installed_by_iso.get(str(candidate["iso_path"]))
                    if installed != candidate:
                        raise RuntimeError(
                            f"Playable external stage {stage_id} does not install "
                            f"required runtime file {candidate['iso_path']}"
                        )
        stage = {
            **dict(raw_stage),
            "status": status,
            "reasons": list(reasons),
            "required_runtime_features": list(required_runtime_features),
            "source_path": source_path,
            "callback_profile_contract": (
                dict(callback_profile) if callback_profile is not None else None
            ),
            "source_runtime_descriptor": (
                dict(source_runtime_descriptor)
                if source_runtime_descriptor is not None
                else None
            ),
            "runtime_descriptor": runtime_descriptor,
            "installation": installation,
        }
        stages.append(stage)
        stage_ids.add(stage_id)
        status_counts[status] += 1

    missing_compatibility = sorted(set(raw_catalog_by_id) - stage_ids)
    if missing_compatibility:
        raise RuntimeError(
            "External stage catalog entries have no compatibility status: "
            + ", ".join(missing_compatibility)
        )
    for source_id, source in descriptor_sources.items():
        if source.get("require_all_custom_descriptors") is not True:
            continue
        external_source_id = str(source.get("source_id") or source_id.removesuffix("_mxdt"))
        missing_descriptors = sorted(
            set(source_catalogs[source_id]["by_internal_id"])
            - {
                int(stage["source_internal_stage_id"])
                for stage in stages
                if stage["source"] == external_source_id
            }
        )
        if missing_descriptors:
            raise RuntimeError(
                f"{source_id} MxDt descriptors are absent from the compatibility "
                "inventory: "
                + ", ".join(str(stage_id) for stage_id in missing_descriptors)
            )

    return {
        "schema": COMPATIBILITY_SCHEMA,
        "path": COMPATIBILITY_PATH,
        "source_catalogs": source_catalogs,
        "descriptor_sources": descriptor_sources,
        "status_definitions": dict(payload.get("status_definitions") or {}),
        "profiles": dict(profiles),
        "callback_profiles": dict(callback_profiles),
        "status_counts": status_counts,
        "stages": stages,
        "by_id": {str(stage["id"]): stage for stage in stages},
    }


def _read_u32(data: bytes, offset: int, *, label: str) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise RuntimeError(f"{label} points outside its DAT archive")
    return struct.unpack_from(">I", data, offset)[0]


def _archive_data_range(
    data: bytes,
    data_offset: int,
    size: int,
    *,
    label: str,
) -> tuple[int, int]:
    start = HSD_ARCHIVE_HEADER_SIZE + data_offset
    end = start + size
    if data_offset < 0 or size < 0 or start < HSD_ARCHIVE_HEADER_SIZE or end > len(data):
        raise RuntimeError(f"{label} points outside its DAT archive")
    return start, end


def _archive_public_symbols(data: bytes, *, label: str) -> dict[str, int]:
    if len(data) < HSD_ARCHIVE_HEADER_SIZE:
        raise RuntimeError(f"{label} is too small to be an HSD DAT archive")
    file_size, data_size, relocation_count, root_count, reference_count = (
        struct.unpack_from(">5I", data, 0)
    )
    if file_size > len(data) or data_size > len(data) - HSD_ARCHIVE_HEADER_SIZE:
        raise RuntimeError(f"{label} has an invalid HSD DAT header")
    root_table = HSD_ARCHIVE_HEADER_SIZE + data_size + relocation_count * 4
    string_table = root_table + (root_count + reference_count) * 8
    if string_table > len(data):
        raise RuntimeError(f"{label} has an invalid HSD DAT symbol table")

    symbols: dict[str, int] = {}
    for index in range(root_count):
        entry_offset = root_table + index * 8
        data_offset = _read_u32(data, entry_offset, label=f"{label} root {index}")
        name_offset = _read_u32(data, entry_offset + 4, label=f"{label} root {index}")
        name_start = string_table + name_offset
        if name_start >= len(data):
            raise RuntimeError(f"{label} root {index} has an invalid name")
        name_end = data.find(b"\0", name_start)
        if name_end < 0:
            raise RuntimeError(f"{label} root {index} name is not terminated")
        name = data[name_start:name_end].decode("ascii", errors="strict")
        symbols[name] = data_offset
    return symbols


def _mex_function_vanilla_addresses(
    data: bytes, function_offset: int, *, label: str
) -> set[int]:
    header_offset = HSD_ARCHIVE_HEADER_SIZE + function_offset
    if header_offset + MEX_FUNCTION_HEADER_SIZE > len(data):
        raise RuntimeError(f"{label} has an invalid MEX function header")
    _, instruction_table, instruction_count = struct.unpack_from(">3I", data, header_offset)
    if instruction_count > 100_000:
        raise RuntimeError(f"{label} has an unreasonable relocation count")
    addresses: set[int] = set()
    for index in range(instruction_count):
        entry_offset = HSD_ARCHIVE_HEADER_SIZE + instruction_table + index * 8
        _read_u32(data, entry_offset, label=f"{label} relocation {index}")
        target = _read_u32(data, entry_offset + 4, label=f"{label} relocation {index}")
        if target & 0xF0000000 == 0x80000000:
            addresses.add(target)
    return addresses


def _mex_function_embedded_address_candidates(
    data: bytes, function_offset: int, *, label: str
) -> set[int]:
    header_offset = HSD_ARCHIVE_HEADER_SIZE + function_offset
    if header_offset + MEX_FUNCTION_HEADER_SIZE > len(data):
        raise RuntimeError(f"{label} has an invalid MEX function header")
    code_offset, _, _, _, _, code_size = struct.unpack_from(
        ">6I", data, header_offset
    )
    code_start = HSD_ARCHIVE_HEADER_SIZE + code_offset
    code_end = code_start + code_size
    if code_start < HSD_ARCHIVE_HEADER_SIZE or code_end > len(data):
        raise RuntimeError(f"{label} has an invalid MEX code range")

    candidates: set[int] = set()
    for offset in range(code_start, code_end - 3, 4):
        value = _read_u32(data, offset, label=f"{label} embedded word")
        if 0x80000000 <= value < 0x81800000:
            candidates.add(value)

    candidates.update(
        _mex_function_split_address_candidates(
            data,
            function_offset,
            label=label,
        )
    )
    return candidates


def _mex_function_split_address_candidates(
    data: bytes, function_offset: int, *, label: str
) -> set[int]:
    header_offset = HSD_ARCHIVE_HEADER_SIZE + function_offset
    if header_offset + MEX_FUNCTION_HEADER_SIZE > len(data):
        raise RuntimeError(f"{label} has an invalid MEX function header")
    code_offset, _, _, _, _, code_size = struct.unpack_from(
        ">6I", data, header_offset
    )
    code_start = HSD_ARCHIVE_HEADER_SIZE + code_offset
    code_end = code_start + code_size
    if code_start < HSD_ARCHIVE_HEADER_SIZE or code_end > len(data):
        raise RuntimeError(f"{label} has an invalid MEX code range")

    # PowerPC commonly materializes an absolute address as adjacent
    # `lis rN, high` and `ori/addi rN, rN, low` instructions. These constants
    # are not represented by one 32-bit word, so a literal-word scan cannot
    # see them. Akaneia Village uses this form for fields inside stage_info.
    candidates: set[int] = set()
    for offset in range(code_start, code_end - 7, 4):
        upper = _read_u32(data, offset, label=f"{label} split-address upper")
        lower = _read_u32(data, offset + 4, label=f"{label} split-address lower")
        upper_opcode = upper >> 26
        upper_register = (upper >> 21) & 0x1F
        upper_base_register = (upper >> 16) & 0x1F
        if upper_opcode != 15 or upper_base_register != 0:  # lis/addis rN, r0, high
            continue

        lower_opcode = lower >> 26
        lower_source_register = (lower >> 21) & 0x1F
        lower_target_register = (lower >> 16) & 0x1F
        low = lower & 0xFFFF
        if (
            lower_opcode == 24  # ori rN, rN, low
            and lower_source_register == upper_register
            and lower_target_register == upper_register
        ):
            value = ((upper & 0xFFFF) << 16) | low
        elif (
            lower_opcode == 14  # addi rN, rN, low
            and lower_source_register == upper_register
            and lower_target_register == upper_register
        ):
            signed_low = low if low < 0x8000 else low - 0x10000
            value = (((upper & 0xFFFF) << 16) + signed_low) & 0xFFFFFFFF
        else:
            continue
        if 0x80000000 <= value < 0x81800000:
            candidates.add(value)
    return candidates


def _validate_mex_function_contract(
    data: bytes,
    function_offset: int,
    *,
    label: str,
) -> dict[str, int]:
    header_offset = HSD_ARCHIVE_HEADER_SIZE + function_offset
    if header_offset + MEX_FUNCTION_HEADER_SIZE > len(data):
        raise RuntimeError(f"{label} has an invalid MEX function header")
    (
        code_offset,
        instruction_table,
        instruction_count,
        function_entry_table,
        function_entry_count,
        code_size,
        _debug_symbol_count,
        _debug_symbols,
    ) = struct.unpack_from(">8I", data, header_offset)
    if code_size < 4 or code_size % 4 != 0:
        raise RuntimeError(
            f"{label} has unsupported executable code size {code_size}; "
            "the current runtime requires non-empty 4-byte PowerPC instructions"
        )
    _archive_data_range(data, code_offset, code_size, label=f"{label} code")
    if instruction_count > 100_000:
        raise RuntimeError(f"{label} has an unreasonable relocation count")
    instruction_start, _ = _archive_data_range(
        data,
        instruction_table,
        instruction_count * MEX_FUNCTION_RELOCATION_SIZE,
        label=f"{label} relocation table",
    )
    if function_entry_count <= 0 or function_entry_count > 256:
        raise RuntimeError(f"{label} has an invalid function entry count")
    function_entry_start, _ = _archive_data_range(
        data,
        function_entry_table,
        function_entry_count * MEX_FUNCTION_ENTRY_SIZE,
        label=f"{label} function entry table",
    )

    for index in range(instruction_count):
        entry_offset = instruction_start + index * MEX_FUNCTION_RELOCATION_SIZE
        command_and_offset, target = struct.unpack_from(">2I", data, entry_offset)
        command = command_and_offset >> 24
        code_patch_offset = command_and_offset & 0x00FFFFFF
        if command not in MEX_FUNCTION_SUPPORTED_RELOCATION_COMMANDS:
            raise RuntimeError(
                f"{label} relocation {index} uses unsupported command {command}"
            )
        if code_patch_offset % 2 != 0 or code_patch_offset + 4 > code_size:
            raise RuntimeError(
                f"{label} relocation {index} patches outside its code range"
            )
        if target & 0xF0000000 != 0x80000000 and target >= code_size:
            raise RuntimeError(
                f"{label} relocation {index} has an invalid local target"
            )

    for index in range(function_entry_count):
        entry_offset = function_entry_start + index * MEX_FUNCTION_ENTRY_SIZE
        _table_index, code_entry_offset = struct.unpack_from(">2I", data, entry_offset)
        if code_entry_offset >= code_size:
            raise RuntimeError(
                f"{label} function entry {index} points outside its code range"
            )

    return {
        "code_size": code_size,
        "relocation_count": instruction_count,
        "function_entry_count": function_entry_count,
    }


def validate_native_runtime_contract(
    stage_id: str,
    stage_path: Path,
    runtime_function_roots: Iterable[Mapping[str, object]],
) -> dict[str, object]:
    data = stage_path.read_bytes()
    public_symbols = _archive_public_symbols(data, label=str(stage_path))
    functions: list[dict[str, object]] = []
    for root in runtime_function_roots:
        root_name = str(root["name"])
        try:
            root_offset = public_symbols[root_name]
        except KeyError as exc:
            raise RuntimeError(
                f"External stage {stage_id} DAT has no {root_name!r} public symbol"
            ) from exc
        if root["container"] == "single":
            function_offsets = [root_offset]
        else:
            container_offset = HSD_ARCHIVE_HEADER_SIZE + root_offset
            function_count = _read_u32(
                data,
                container_offset,
                label=f"{stage_path} {root_name} count",
            )
            if function_count <= 0 or function_count > 256:
                raise RuntimeError(
                    f"External stage {stage_id} {root_name} has an invalid count"
                )
            _archive_data_range(
                data,
                root_offset,
                4 + function_count * 4,
                label=f"{stage_path} {root_name} container",
            )
            function_offsets = [
                _read_u32(
                    data,
                    container_offset + 4 + index * 4,
                    label=f"{stage_path} {root_name}[{index}]",
                )
                for index in range(function_count)
            ]
        for index, function_offset in enumerate(function_offsets):
            functions.append(
                {
                    "root": root_name,
                    "index": index,
                    **_validate_mex_function_contract(
                        data,
                        function_offset,
                        label=f"{stage_path} {root_name}[{index}]",
                    ),
                }
            )
    if not functions:
        raise RuntimeError(
            f"External stage {stage_id} has no executable runtime functions"
        )
    return {
        "schema": "melee.external_stage_native_runtime_contract/v1",
        "stage_id": stage_id,
        "function_count": len(functions),
        "functions": functions,
    }


@lru_cache(maxsize=None)
def _external_stage_vanilla_addresses(stage_id: str) -> tuple[int, ...]:
    stage = external_stage_catalog()["by_id"][stage_id]
    runtime_descriptor = stage.get("runtime_descriptor")
    if isinstance(runtime_descriptor, Mapping):
        return runtime_descriptor_vanilla_addresses(runtime_descriptor)
    stage_path = Path(stage["main_file"]["source_path"])
    data = stage_path.read_bytes()
    public_symbols = _archive_public_symbols(data, label=str(stage_path))
    addresses: set[int] = set()
    for root in stage["runtime_function_roots"]:
        root_name = root["name"]
        try:
            root_offset = public_symbols[root_name]
        except KeyError as exc:
            raise RuntimeError(
                f"External stage {stage_id} DAT has no {root_name!r} public symbol"
            ) from exc
        if root["container"] == "single":
            function_offsets = [root_offset]
        else:
            container_offset = HSD_ARCHIVE_HEADER_SIZE + root_offset
            function_count = _read_u32(
                data, container_offset, label=f"{stage_path} {root_name} count"
            )
            if function_count > 256:
                raise RuntimeError(
                    f"External stage {stage_id} {root_name} has an unreasonable count"
                )
            function_offsets = [
                _read_u32(
                    data,
                    container_offset + 4 + index * 4,
                    label=f"{stage_path} {root_name}[{index}]",
                )
                for index in range(function_count)
            ]
        for index, function_offset in enumerate(function_offsets):
            addresses.update(
                _mex_function_vanilla_addresses(
                    data,
                    function_offset,
                    label=f"{stage_path} {root_name}[{index}]",
                )
            )
    return tuple(sorted(addresses))


@lru_cache(maxsize=None)
def _external_stage_embedded_address_candidates(stage_id: str) -> tuple[int, ...]:
    stage = external_stage_catalog()["by_id"][stage_id]
    if isinstance(stage.get("runtime_descriptor"), Mapping):
        return ()
    stage_path = Path(stage["main_file"]["source_path"])
    data = stage_path.read_bytes()
    public_symbols = _archive_public_symbols(data, label=str(stage_path))
    addresses: set[int] = set()
    for root in stage["runtime_function_roots"]:
        root_name = root["name"]
        root_offset = public_symbols[root_name]
        if root["container"] == "single":
            function_offsets = [root_offset]
        else:
            container_offset = HSD_ARCHIVE_HEADER_SIZE + root_offset
            function_count = _read_u32(
                data, container_offset, label=f"{stage_path} {root_name} count"
            )
            function_offsets = [
                _read_u32(
                    data,
                    container_offset + 4 + index * 4,
                    label=f"{stage_path} {root_name}[{index}]",
                )
                for index in range(function_count)
            ]
        for index, function_offset in enumerate(function_offsets):
            addresses.update(
                _mex_function_embedded_address_candidates(
                    data,
                    function_offset,
                    label=f"{stage_path} {root_name}[{index}]",
                )
            )
    return tuple(sorted(addresses))


@lru_cache(maxsize=None)
def _external_stage_split_address_candidates(stage_id: str) -> tuple[int, ...]:
    stage = external_stage_catalog()["by_id"][stage_id]
    if isinstance(stage.get("runtime_descriptor"), Mapping):
        return ()
    stage_path = Path(stage["main_file"]["source_path"])
    data = stage_path.read_bytes()
    public_symbols = _archive_public_symbols(data, label=str(stage_path))
    addresses: set[int] = set()
    for root in stage["runtime_function_roots"]:
        root_name = root["name"]
        root_offset = public_symbols[root_name]
        if root["container"] == "single":
            function_offsets = [root_offset]
        else:
            container_offset = HSD_ARCHIVE_HEADER_SIZE + root_offset
            function_count = _read_u32(
                data, container_offset, label=f"{stage_path} {root_name} count"
            )
            function_offsets = [
                _read_u32(
                    data,
                    container_offset + 4 + index * 4,
                    label=f"{stage_path} {root_name}[{index}]",
                )
                for index in range(function_count)
            ]
        for index, function_offset in enumerate(function_offsets):
            addresses.update(
                _mex_function_split_address_candidates(
                    data,
                    function_offset,
                    label=f"{stage_path} {root_name}[{index}]",
                )
            )
    return tuple(sorted(addresses))


@lru_cache(maxsize=1)
def external_stage_catalog() -> dict:
    payload = json.loads(CATALOG_PATH.read_bytes())
    if payload.get("schema") != CATALOG_SCHEMA:
        raise RuntimeError(
            f"Unsupported external stage catalog schema: {payload.get('schema')}"
        )
    sources = payload.get("sources")
    if not isinstance(sources, Mapping):
        raise RuntimeError("External stage catalog sources must be an object")
    raw_stages = payload.get("stages")
    if not isinstance(raw_stages, list):
        raise RuntimeError("External stage catalog stages must be a list")
    compatibility = compatibility_manifest()

    stages: list[dict] = []
    stage_ids: set[str] = set()
    for raw_stage in raw_stages:
        if not isinstance(raw_stage, Mapping):
            raise RuntimeError("External stage catalog entries must be objects")
        stage_id = str(raw_stage.get("id") or "").strip()
        if not stage_id or stage_id in stage_ids:
            raise RuntimeError(f"Invalid or duplicate external stage id: {stage_id!r}")
        source_id = str(raw_stage.get("source") or "")
        if source_id not in sources:
            raise RuntimeError(
                f"External stage {stage_id} references unknown source {source_id!r}"
            )
        try:
            compatibility_entry = compatibility["by_id"][stage_id]
        except KeyError as exc:
            raise RuntimeError(
                f"External stage {stage_id} has no compatibility status"
            ) from exc
        stage_ids.add(stage_id)
        authoring_only = raw_stage.get("authoring_only") is True
        status = str(compatibility_entry["status"])
        if authoring_only and status == "playable":
            raise RuntimeError(
                f"External stage {stage_id} is marked playable but authoring_only"
            )
        if not authoring_only and status != "playable":
            raise RuntimeError(
                f"External stage {stage_id} is installable in catalog.json but its "
                f"compatibility status is {status}"
            )
        if authoring_only:
            continue
        files = _expanded_files(raw_stage)
        main_files = [entry for entry in files if entry["role"] == "stage"]
        if len(main_files) != 1:
            raise RuntimeError(
                f"External stage {stage_id} must have exactly one role=stage file"
            )
        thumbnail = _resolve_catalog_path(
            raw_stage.get("thumbnail"), label=f"external stage {stage_id} thumbnail"
        )
        raw_thumbnail_fingerprint = raw_stage.get("thumbnail_fingerprint")
        if not isinstance(raw_thumbnail_fingerprint, Mapping):
            raise RuntimeError(
                f"External stage {stage_id} thumbnail is missing required fingerprints"
            )
        thumbnail_fingerprint = _verified_file_provenance(
            raw_thumbnail_fingerprint,
            thumbnail,
            stage_id=stage_id,
            iso_path=str(raw_stage["thumbnail"]),
        )
        runtime_descriptor = compatibility_entry.get("runtime_descriptor")
        if isinstance(runtime_descriptor, Mapping):
            raw_roots = raw_stage.get("runtime_function_roots")
            if raw_roots not in (None, []):
                raise RuntimeError(
                    f"Descriptor-backed external stage {stage_id} must not also "
                    "declare embedded runtime_function_roots"
                )
            runtime_function_roots: list[dict[str, str]] = []
            native_runtime_contract = {
                "schema": str(runtime_descriptor["schema"]),
                "stage_id": stage_id,
                "mode": "mxdt_sidecar",
                "descriptor_source_filename": str(
                    runtime_descriptor["descriptor_source_filename"]
                ),
                "source_internal_stage_id": int(
                    runtime_descriptor["source_internal_stage_id"]
                ),
                "source_stage_filename": str(
                    runtime_descriptor["source_stage_filename"]
                ),
                "map_gobj_count": int(runtime_descriptor["map_gobj_count"]),
                "map_callback_count": int(
                    runtime_descriptor["map_callback_count"]
                ),
                "moving_collision_point_count": int(
                    runtime_descriptor["moving_collision_point_count"]
                ),
            }
        elif compatibility_entry["installation"]["runtime_descriptor"] == "retail_stage_callbacks":
            runtime_function_roots = []
            native_runtime_contract = _retail_skin_runtime_contract(
                raw_stage, Path(main_files[0]["source_path"])
            )
        else:
            runtime_function_roots = _runtime_function_roots(raw_stage)
            native_runtime_contract = validate_native_runtime_contract(
                stage_id,
                Path(main_files[0]["source_path"]),
                runtime_function_roots,
            )
        stages.append(
            {
                "id": stage_id,
                "source": source_id,
                "source_manifest": dict(sources[source_id]),
                "name": str(raw_stage.get("name") or stage_id),
                "skin_of": raw_stage.get("skin_of"),
                "skin_theme": raw_stage.get("skin_theme"),
                "default_music": raw_stage.get("default_music"),
                "menu_icon": str(raw_stage.get("menu_icon") or "EXT"),
                "runtime_kind": int(raw_stage.get("runtime_kind") or 0),
                "runtime_host_internal_stage_id": int(
                    raw_stage.get("runtime_host_internal_stage_id") or 0
                ),
                "load_id": int(raw_stage.get("load_id") or 0),
                "runtime_function_roots": runtime_function_roots,
                "runtime_descriptor": (
                    dict(runtime_descriptor)
                    if isinstance(runtime_descriptor, Mapping)
                    else None
                ),
                "native_runtime_contract": native_runtime_contract,
                "compatibility": dict(compatibility_entry),
                "thumbnail_path": thumbnail,
                "thumbnail_fingerprint": thumbnail_fingerprint,
                "files": files,
                "main_file": main_files[0],
                "music": {
                    int(entry["music_id"]): {
                        "iso_path": str(entry["iso_path"]),
                        "weight": int(entry.get("weight", 100)),
                    }
                    for entry in files
                    if "music_id" in entry
                },
            }
        )
    return {
        "schema": CATALOG_SCHEMA,
        "path": CATALOG_PATH,
        "sources": dict(sources),
        "compatibility": compatibility,
        "stages": stages,
        "by_id": {stage["id"]: stage for stage in stages},
    }


def selected_external_stages(stage_ids: Iterable[str]) -> list[dict]:
    catalog = external_stage_catalog()
    selected: list[dict] = []
    seen: set[str] = set()
    for raw_stage_id in stage_ids:
        stage_id = str(raw_stage_id)
        if stage_id in seen:
            continue
        seen.add(stage_id)
        try:
            selected.append(dict(catalog["by_id"][stage_id]))
        except KeyError as exc:
            compatibility = catalog["compatibility"]["by_id"].get(stage_id)
            if isinstance(compatibility, Mapping):
                reason = str(compatibility["reasons"][0])
                raise RuntimeError(
                    f"External stage {stage_id} is {compatibility['status']}, "
                    f"not playable: {reason}"
                ) from exc
            raise RuntimeError(f"Unknown external stage: {stage_id}") from exc
    return selected


def external_stage_vanilla_addresses(stage: Mapping[str, object]) -> tuple[int, ...]:
    return _external_stage_vanilla_addresses(str(stage["id"]))


def runtime_descriptor_vanilla_addresses(
    runtime_descriptor: Mapping[str, object],
) -> tuple[int, ...]:
    if runtime_descriptor.get("schema") != "melee.external_stage_mxdt_adapter/v1":
        raise RuntimeError("Unsupported external stage runtime descriptor schema")
    raw_addresses = runtime_descriptor.get("vanilla_callback_addresses")
    if not isinstance(raw_addresses, list) or not raw_addresses:
        raise RuntimeError(
            "External stage runtime descriptor has no vanilla callback addresses"
        )
    addresses = tuple(sorted({int(str(address), 0) for address in raw_addresses}))
    if not all(0x80000000 <= address < 0x81800000 for address in addresses):
        raise RuntimeError(
            "External stage runtime descriptor contains an invalid callback address"
        )
    return addresses


def external_stage_embedded_address_candidates(
    stage: Mapping[str, object],
) -> tuple[int, ...]:
    return _external_stage_embedded_address_candidates(str(stage["id"]))


def external_stage_split_address_candidates(
    stage: Mapping[str, object],
) -> tuple[int, ...]:
    return _external_stage_split_address_candidates(str(stage["id"]))


if __name__ == "__main__":
    compatibility = compatibility_manifest()
    printable = {
        "schema": external_stage_catalog()["schema"],
        "compatibility": {
            "schema": compatibility["schema"],
            "status_counts": compatibility["status_counts"],
            "stages": [
                {
                    **{
                        key: value
                        for key, value in stage.items()
                        if key not in {"source_path", "callback_profile_contract"}
                    },
                    "source_path": str(stage["source_path"]),
                    "callback_profile_contract": stage[
                        "callback_profile_contract"
                    ],
                }
                for stage in compatibility["stages"]
            ],
        },
        "stages": [
            {
                **{
                    key: value
                    for key, value in stage.items()
                    if key not in {"files", "main_file", "compatibility"}
                },
                "compatibility": {
                    **{
                        key: value
                        for key, value in stage["compatibility"].items()
                        if key != "source_path"
                    },
                    "source_path": str(stage["compatibility"]["source_path"]),
                },
                "thumbnail_path": str(stage["thumbnail_path"]),
                "files": [
                    {**entry, "source_path": str(entry["source_path"])}
                    for entry in stage["files"]
                ],
            }
            for stage in external_stage_catalog()["stages"]
        ],
    }
    print(json.dumps(printable, indent=2, sort_keys=True))
