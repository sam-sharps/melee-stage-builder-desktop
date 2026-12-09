#!/usr/bin/env -S uv run python
"""Inventory stage descriptors from an m-ex MxDt.dat archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import BinaryIO, Iterable


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = ROOT / "stage-editor"
if str(STAGE_EDITOR) not in sys.path:
    sys.path.insert(0, str(STAGE_EDITOR))

from dat_parser import DatFile  # noqa: E402

try:
    from tools import extract_gamecube_iso_file
except ImportError:  # pragma: no cover - direct script execution
    import extract_gamecube_iso_file  # type: ignore


CATALOG_SCHEMA = "melee.mex_stage_catalog/v1"
DEFAULT_FIRST_CUSTOM_INTERNAL_ID = 71
CALLBACK_FIELDS = (
    ("onStageInit", 0x0C),
    ("onUnknown1", 0x10),
    ("onStageLoad", 0x14),
    ("onStageGo", 0x18),
    ("onUnknown2", 0x1C),
    ("onUnknown3", 0x20),
    ("onUnknown4", 0x24),
)


def _digest_bytes(data: bytes, algorithm: str) -> str:
    digest = hashlib.new(algorithm)
    digest.update(data)
    return digest.hexdigest()


def _file_manifest(path: Path) -> dict[str, object]:
    data = path.read_bytes()
    try:
        display_path = str(path.resolve().relative_to(ROOT))
    except ValueError:
        display_path = str(path.resolve())
    return {
        "path": display_path,
        "size": len(data),
        "sha1": _digest_bytes(data, "sha1"),
        "md5": _digest_bytes(data, "md5"),
    }


def _require_range(dat: DatFile, offset: int, size: int, *, label: str) -> None:
    if offset < 0 or size < 0 or offset + size > dat.data_block_size:
        raise ValueError(
            f"{label} range 0x{offset:X}..0x{offset + size:X} is outside "
            f"the MxDt data block"
        )


def _pointer(dat: DatFile, offset: int, *, label: str, allow_null: bool = False) -> int:
    _require_range(dat, offset, 4, label=f"{label} pointer field")
    pointer = dat.u32(offset)
    if pointer == 0:
        if allow_null:
            return 0
        raise ValueError(f"{label} pointer is null")
    _require_range(dat, pointer, 1, label=label)
    return pointer


def _decode_c_string(dat: DatFile, pointer: int, *, label: str) -> str:
    if pointer == 0:
        return ""
    _require_range(dat, pointer, 1, label=label)
    start = dat.data_block_start + pointer
    limit = dat.data_block_start + dat.data_block_size
    end = dat.raw.find(b"\0", start, limit)
    if end < 0:
        raise ValueError(f"{label} is not NUL terminated")
    payload = dat.raw[start:end]
    for encoding in ("utf-8", "shift_jis"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    return payload.decode("latin-1")


def parse_mxdt_stage_catalog(
    mxdt_path: str | Path,
    *,
    first_custom_internal_id: int = DEFAULT_FIRST_CUSTOM_INTERNAL_ID,
) -> dict[str, object]:
    """Return stage names, DAT paths, callbacks, and motion metadata."""

    path = Path(mxdt_path).expanduser().resolve()
    dat = DatFile(path)
    try:
        root = dat.root_map["mexData"]
    except KeyError as exc:
        raise ValueError(f"{path} has no mexData root") from exc
    _require_range(dat, root, 0x38, label="mexData")

    meta = _pointer(dat, root + 0x00, label="MEX metadata")
    _require_range(dat, meta, 0x40, label="MEX metadata")
    stage_count = dat.s32(meta + 0x10)
    external_stage_count = dat.s32(meta + 0x14)
    if stage_count < 0 or stage_count > 4096:
        raise ValueError(f"MxDt internal stage count is unreasonable: {stage_count}")

    stage_data = _pointer(dat, root + 0x28, label="MEX stage data")
    _require_range(dat, stage_data, 0x1C, label="MEX stage data")
    stage_names = _pointer(dat, stage_data + 0x10, label="MEX stage name table")
    stage_functions = _pointer(
        dat,
        root + 0x2C,
        label="MEX stage function table",
    )
    _require_range(
        dat,
        stage_names,
        stage_count * 4,
        label="MEX stage name table",
    )
    _require_range(
        dat,
        stage_functions,
        stage_count * 4,
        label="MEX stage function table",
    )

    stages: list[dict[str, object]] = []
    for index in range(stage_count):
        name_pointer = _pointer(
            dat,
            stage_names + index * 4,
            label=f"stage {index} name",
            allow_null=True,
        )
        function_pointer = _pointer(
            dat,
            stage_functions + index * 4,
            label=f"stage {index} function descriptor",
            allow_null=True,
        )
        name = _decode_c_string(dat, name_pointer, label=f"stage {index} name")

        if function_pointer == 0:
            stages.append(
                {
                    "internalId": index,
                    "declaredInternalId": None,
                    "name": name,
                    "fileName": "",
                    "classification": (
                        "custom" if index >= first_custom_internal_id else "stock"
                    ),
                    "callbacks": {},
                    "hasExecutableCallbacks": False,
                    "mapGobjFunctions": 0,
                    "movingCollisionPointer": 0,
                    "movingCollisionPointCount": 0,
                }
            )
            continue

        _require_range(
            dat,
            function_pointer,
            0x34,
            label=f"stage {index} function descriptor",
        )
        file_pointer = _pointer(
            dat,
            function_pointer + 0x08,
            label=f"stage {index} filename",
            allow_null=True,
        )
        file_name = _decode_c_string(
            dat,
            file_pointer,
            label=f"stage {index} filename",
        )
        callbacks = {
            name: dat.u32(function_pointer + offset)
            for name, offset in CALLBACK_FIELDS
        }
        stages.append(
            {
                "internalId": index,
                "declaredInternalId": dat.s32(function_pointer),
                "name": name,
                "fileName": file_name,
                "classification": (
                    "custom" if index >= first_custom_internal_id else "stock"
                ),
                "callbacks": callbacks,
                "hasExecutableCallbacks": any(callbacks.values()),
                "mapGobjFunctions": dat.u32(function_pointer + 0x04),
                "movingCollisionPointer": dat.u32(function_pointer + 0x2C),
                "movingCollisionPointCount": dat.s32(function_pointer + 0x30),
            }
        )

    return {
        "schema": CATALOG_SCHEMA,
        "source": _file_manifest(path),
        "mex": {
            "versionMajor": dat.u8(meta + 0x00),
            "versionMinor": dat.u8(meta + 0x01),
            "flags": dat.u16(meta + 0x02),
            "internalStageCount": stage_count,
            "externalStageCount": external_stage_count,
            "firstCustomInternalId": first_custom_internal_id,
        },
        "stages": stages,
    }


def _entry_payload(
    iso: BinaryIO,
    entry: extract_gamecube_iso_file.FstEntry,
) -> bytes:
    iso.seek(entry.file_offset)
    payload = iso.read(entry.size)
    if len(payload) != entry.size:
        raise ValueError(f"Could not read complete ISO file {entry.path}")
    return payload


def attach_iso_provenance(
    catalog: dict[str, object],
    iso_path: str | Path,
    *,
    extract_dir: str | Path | None = None,
) -> dict[str, object]:
    """Match stage descriptors to ISO files and optionally extract them."""

    path = Path(iso_path).expanduser().resolve()
    output_dir = Path(extract_dir).expanduser().resolve() if extract_dir else None
    with path.open("rb") as iso:
        entries = {
            f"/{entry.path.lstrip('/')}": entry
            for entry in extract_gamecube_iso_file.read_fst(iso)
            if not entry.is_dir
        }
        for raw_stage in catalog["stages"]:
            stage = raw_stage
            file_name = str(stage.get("fileName") or "")
            entry = entries.get(file_name)
            if entry is None:
                stage["isoFile"] = {
                    "path": file_name,
                    "available": False,
                }
                continue
            payload = _entry_payload(iso, entry)
            manifest: dict[str, object] = {
                "path": f"/{entry.path.lstrip('/')}",
                "available": True,
                "offset": entry.file_offset,
                "size": entry.size,
                "sha1": _digest_bytes(payload, "sha1"),
                "md5": _digest_bytes(payload, "md5"),
            }
            if output_dir is not None:
                destination = output_dir / Path(entry.path).name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(payload)
                manifest["extractedPath"] = str(destination)
            stage["isoFile"] = manifest

    catalog["iso"] = {
        "path": str(path),
        "size": path.stat().st_size,
    }
    return catalog


def attach_stage_directory_provenance(
    catalog: dict[str, object],
    stage_dir: str | Path,
) -> dict[str, object]:
    """Attach fingerprints for DATs extracted into a flat source directory."""

    root = Path(stage_dir).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Stage DAT directory does not exist: {root}")
    for raw_stage in catalog["stages"]:
        stage = raw_stage
        file_name = str(stage.get("fileName") or "")
        basename = Path(file_name).name
        candidate = root / basename if basename else root / "__missing__"
        if not basename or not candidate.is_file():
            stage["directoryFile"] = {
                "path": file_name,
                "available": False,
            }
            continue
        stage["directoryFile"] = {
            **_file_manifest(candidate),
            "available": True,
            "fstPath": file_name,
        }
    try:
        display_root = str(root.relative_to(ROOT))
    except ValueError:
        display_root = str(root)
    catalog["stageDirectory"] = {"path": display_root}
    return catalog


def filtered_stages(
    stages: Iterable[dict[str, object]],
    *,
    custom_only: bool,
    named_only: bool,
) -> list[dict[str, object]]:
    return [
        stage
        for stage in stages
        if (not custom_only or stage["classification"] == "custom")
        and (not named_only or bool(stage["name"]))
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mxdt", type=Path, required=True, help="Extracted MxDt.dat.")
    parser.add_argument("--iso", type=Path, help="Optional source ISO for file fingerprints.")
    parser.add_argument(
        "--stage-dir",
        type=Path,
        help="Optional flat directory of extracted stage DATs for file fingerprints.",
    )
    parser.add_argument(
        "--extract-dir",
        type=Path,
        help="Extract every matched stage DAT while attaching ISO provenance.",
    )
    parser.add_argument("--output", type=Path, help="Write JSON to this path.")
    parser.add_argument("--custom-only", action="store_true")
    parser.add_argument("--named-only", action="store_true")
    parser.add_argument(
        "--first-custom-internal-id",
        type=int,
        default=DEFAULT_FIRST_CUSTOM_INTERNAL_ID,
    )
    args = parser.parse_args(argv)
    if args.iso and args.stage_dir:
        parser.error("--iso and --stage-dir are mutually exclusive")

    catalog = parse_mxdt_stage_catalog(
        args.mxdt,
        first_custom_internal_id=args.first_custom_internal_id,
    )
    if args.iso:
        attach_iso_provenance(catalog, args.iso, extract_dir=args.extract_dir)
    elif args.stage_dir:
        attach_stage_directory_provenance(catalog, args.stage_dir)
    elif args.extract_dir:
        parser.error("--extract-dir requires --iso")
    catalog["stages"] = filtered_stages(
        catalog["stages"],
        custom_only=args.custom_only,
        named_only=args.named_only,
    )
    rendered = json.dumps(catalog, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered)
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
