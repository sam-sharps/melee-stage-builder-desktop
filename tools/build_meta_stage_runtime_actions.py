#!/usr/bin/env -S uv run python
"""Build Dolphin guest-write actions for staging a GRCB bundle at runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path
from typing import Any

try:
    from . import meta_stage_compiler
except ImportError:  # pragma: no cover - script execution path
    import meta_stage_compiler  # type: ignore


SCHEMA = "melee.meta_stage_runtime_guest_writes/v1"
DEFAULT_BUFFER_SIZE = 0x10000
SSS_BACKING_SLOT_COUNT = 30
SSS_SELECTABLE_SLOT_COUNT = 29
SSS_SLOT_COUNT = SSS_SELECTABLE_SLOT_COUNT
SSS_NAME_LENGTH = 24
SSS_BATTLEFIELD_STAGE_ID = 36
SSS_CUSTOM_STAGE_ID = 71
BASE_TEMPLATE_PHYSICAL_STAGE_IDS = {
    "battlefield": 36,
    "final_destination": 37,
    "dream_land": 28,
    "yoshis_story": 10,
    "fountain_of_dreams": 12,
    "meta_sandbox": 36,
}
NO_META_STAGE_INDEX = 0xFFFF
REQUIRED_SYMBOLS = (
    "grCustomMetaBundleBuffer",
    "grCustomMetaBundleSize",
    "grCustomMetaSelectedBundleStageIndex",
    "grCustomMetaBundleReady",
)
SSS_REQUIRED_SYMBOLS = (
    "grCustomStageSssVisibleBySlot",
    "grCustomStageSssRouteKindBySlot",
    "grCustomStageSssNameBySlot",
    "grCustomStageBaseOverrideBySssSlot",
    "grCustomStagePhysicalOverrideBySssSlot",
    "grCustomStageMetaStageIndexBySssSlot",
)


def file_record(path: Path) -> dict[str, object]:
    data = path.read_bytes()
    return {
        "path": str(path),
        "size": len(data),
        "sha1": hashlib.sha1(data).hexdigest(),
    }


def symbol_address(offsets: dict[str, Any], symbol: str) -> int:
    symbols = offsets.get("symbols")
    if not isinstance(symbols, dict):
        raise ValueError("offsets file does not contain a symbols object")
    entry = symbols.get(symbol)
    if not isinstance(entry, dict):
        raise ValueError(f"offsets file does not contain symbol {symbol!r}")
    address = entry.get("address")
    if not isinstance(address, int):
        raise ValueError(f"offsets symbol {symbol!r} has no integer address")
    if address < 0 or address > 0xFFFFFFFF:
        raise ValueError(f"offsets symbol {symbol!r} address exceeds u32 range")
    return address


def bundle_stage_count(bundle: bytes) -> int:
    return bundle_header(bundle)["stage_count"]


def bundle_header(bundle: bytes) -> dict[str, int]:
    if len(bundle) < meta_stage_compiler.BUNDLE_HEADER_SIZE:
        raise ValueError("bundle is too small to contain a GRCB header")
    unpacked = struct.unpack_from(meta_stage_compiler.BUNDLE_HEADER_FORMAT, bundle, 0)
    magic = unpacked[0]
    version = unpacked[1]
    header_size = unpacked[2]
    total_size = unpacked[3]
    stage_count = unpacked[4]
    if magic != meta_stage_compiler.GRCB_MAGIC:
        raise ValueError("bundle is not a GRCB file")
    if version != meta_stage_compiler.GRCB_VERSION:
        raise ValueError(f"unsupported GRCB version: {version}")
    if header_size != meta_stage_compiler.BUNDLE_HEADER_SIZE:
        raise ValueError(f"unsupported GRCB header size: {header_size}")
    if total_size != len(bundle):
        raise ValueError(
            f"GRCB total_size {total_size} does not match file size {len(bundle)}"
        )
    return {
        "stage_count": int(stage_count),
        "string_count": int(unpacked[5]),
        "records_offset": int(unpacked[8]),
        "strings_offset": int(unpacked[9]),
        "string_data_offset": int(unpacked[10]),
        "packages_offset": int(unpacked[11]),
    }


def bundle_string(bundle: bytes, header: dict[str, int], offset: int) -> str:
    string_data_offset = header["string_data_offset"]
    packages_offset = header["packages_offset"]
    string_data_size = packages_offset - string_data_offset
    if offset < 0 or offset >= string_data_size:
        raise ValueError(f"GRCB string offset {offset} is outside string data")
    start = string_data_offset + offset
    end = bundle.find(b"\0", start, packages_offset)
    if end < 0:
        raise ValueError(f"GRCB string offset {offset} is not null terminated")
    return bundle[start:end].decode("utf-8", errors="replace")


def bundle_stage_records(bundle: bytes) -> list[dict[str, Any]]:
    header = bundle_header(bundle)
    records: list[dict[str, Any]] = []
    for index in range(header["stage_count"]):
        offset = header["records_offset"] + index * meta_stage_compiler.BUNDLE_STAGE_SIZE
        unpacked = struct.unpack_from(meta_stage_compiler.BUNDLE_STAGE_FORMAT, bundle, offset)
        records.append(
            {
                "index": index,
                "stage_id": bundle_string(bundle, header, int(unpacked[0])),
                "stage_name": bundle_string(bundle, header, int(unpacked[1])),
                "base_template": bundle_string(bundle, header, int(unpacked[2])),
                "source": bundle_string(bundle, header, int(unpacked[3])),
                "package_offset": int(unpacked[4]),
                "package_size": int(unpacked[5]),
                "slot_index": int(unpacked[7]),
                "flags": int(unpacked[8]),
            }
        )
    return records


def u8_write(address: int, value: int) -> dict[str, int]:
    return {"address": address, "value": value, "size": 1}


def u32_write(address: int, value: int) -> dict[str, int]:
    return {"address": address, "value": value, "size": 4}


def byte_writes(data: bytes, base_address: int) -> list[dict[str, int]]:
    writes: list[dict[str, int]] = []
    offset = 0
    while offset + 4 <= len(data):
        value = int.from_bytes(data[offset : offset + 4], "big")
        writes.append(u32_write(base_address + offset, value))
        offset += 4
    while offset < len(data):
        writes.append(u8_write(base_address + offset, data[offset]))
        offset += 1
    return writes


def bundle_byte_writes(bundle: bytes, base_address: int) -> list[dict[str, int]]:
    return byte_writes(bundle, base_address)


def u16_byte_writes(address: int, value: int) -> list[dict[str, int]]:
    if value < 0 or value > 0xFFFF:
        raise ValueError(f"u16 value {value} is outside range")
    return [
        u8_write(address, (value >> 8) & 0xFF),
        u8_write(address + 1, value & 0xFF),
    ]


def u8_byte_writes(data: bytes, base_address: int) -> list[dict[str, int]]:
    return [u8_write(base_address + offset, value) for offset, value in enumerate(data)]


def sss_name_bytes(name: str) -> bytes:
    encoded = name.encode("utf-8")[: SSS_NAME_LENGTH - 1]
    return encoded + bytes(SSS_NAME_LENGTH - len(encoded))


def sss_physical_stage_id_for_record(stage_record: dict[str, Any]) -> int:
    base_template = str(stage_record.get("base_template") or "battlefield")
    try:
        return BASE_TEMPLATE_PHYSICAL_STAGE_IDS[base_template]
    except KeyError as exc:
        stage_id = stage_record.get("stage_id")
        raise ValueError(
            f"stage {stage_id!r} uses unsupported SSS base_template "
            f"{base_template!r}"
        ) from exc


def sss_population_writes(
    *,
    addresses: dict[str, int],
    stage_records: list[dict[str, Any]],
    start_slot: int,
    physical_stage_id: int | None,
) -> tuple[list[dict[str, int]], dict[int, int]]:
    if start_slot < 0 or start_slot >= SSS_SELECTABLE_SLOT_COUNT:
        raise ValueError(
            f"SSS start slot {start_slot} is outside selectable range "
            f"0..{SSS_SELECTABLE_SLOT_COUNT - 1}"
        )
    if physical_stage_id is not None and (
        physical_stage_id < 0 or physical_stage_id > 0xFF
    ):
        raise ValueError("SSS physical stage id must fit in u8")
    if len(stage_records) > SSS_SELECTABLE_SLOT_COUNT - start_slot:
        raise ValueError(
            f"bundle has {len(stage_records)} stages, but only "
            f"{SSS_SELECTABLE_SLOT_COUNT - start_slot} selectable SSS slots "
            f"are available from start slot {start_slot}"
        )

    visible_base = addresses["grCustomStageSssVisibleBySlot"]
    route_base = addresses["grCustomStageSssRouteKindBySlot"]
    name_base = addresses["grCustomStageSssNameBySlot"]
    runtime_base = addresses["grCustomStageBaseOverrideBySssSlot"]
    physical_base = addresses["grCustomStagePhysicalOverrideBySssSlot"]
    meta_index_base = addresses["grCustomStageMetaStageIndexBySssSlot"]
    writes: list[dict[str, int]] = []
    slot_physical_stage_ids: dict[int, int] = {}
    hidden_physical_stage_id = 0 if physical_stage_id is None else physical_stage_id

    for slot in range(SSS_BACKING_SLOT_COUNT):
        writes.append(u8_write(visible_base + slot, 0))
        writes.append(u8_write(route_base + slot, 0xFF))
        writes.append(u8_write(runtime_base + slot, 0))
        writes.append(u8_write(physical_base + slot, hidden_physical_stage_id))
        writes.extend(
            u16_byte_writes(meta_index_base + slot * 2, NO_META_STAGE_INDEX)
        )
        writes.extend(u8_byte_writes(bytes(SSS_NAME_LENGTH), name_base + slot * SSS_NAME_LENGTH))

    for stage_record in stage_records:
        slot = start_slot + int(stage_record["index"])
        slot_physical_stage_id = (
            physical_stage_id
            if physical_stage_id is not None
            else sss_physical_stage_id_for_record(stage_record)
        )
        writes.append(u8_write(visible_base + slot, 2))
        writes.append(u8_write(route_base + slot, 1))
        writes.append(u8_write(runtime_base + slot, SSS_CUSTOM_STAGE_ID))
        writes.append(u8_write(physical_base + slot, slot_physical_stage_id))
        writes.extend(
            u16_byte_writes(meta_index_base + slot * 2, int(stage_record["index"]))
        )
        writes.extend(
            u8_byte_writes(
                sss_name_bytes(str(stage_record["stage_name"])),
                name_base + slot * SSS_NAME_LENGTH,
            )
        )
        slot_physical_stage_ids[slot] = slot_physical_stage_id
    return writes, slot_physical_stage_ids


def build_runtime_action_summary(
    *,
    bundle_path: Path,
    offsets_path: Path,
    stage_index: int | None,
    frame: int,
    action_id: str,
    buffer_size: int | None = None,
    populate_sss: bool = False,
    sss_start_slot: int = 0,
    sss_physical_stage_id: int | None = None,
) -> dict[str, Any]:
    bundle_path = bundle_path.expanduser().resolve()
    offsets_path = offsets_path.expanduser().resolve()
    bundle = bundle_path.read_bytes()
    offsets = json.loads(offsets_path.read_text())
    linked_capacity = None
    if offsets.get("runtime_layout") == "source-linked":
        linked_capacity = offsets.get("symbols", {}).get(
            "grCustomMetaBundleBuffer", {}
        ).get("size")
        if (type(linked_capacity) is not int or
                not 0 < linked_capacity <= meta_stage_compiler.MAX_RUNTIME_BUNDLE_BYTES):
            raise ValueError("Source-linked stage bundle allocation has no valid size")
    if buffer_size is None:
        buffer_size = linked_capacity or DEFAULT_BUFFER_SIZE
    elif linked_capacity is not None and buffer_size > linked_capacity:
        raise ValueError("Requested runtime buffer size exceeds linked stage bundle allocation")
    stage_records = bundle_stage_records(bundle)
    stage_count = len(stage_records)
    if len(bundle) > buffer_size:
        raise ValueError(
            f"bundle size {len(bundle)} exceeds runtime buffer size {buffer_size}"
        )
    if stage_index is None:
        if stage_count or populate_sss:
            raise ValueError("An unselected bundle must be empty and cannot populate stage select")
    elif stage_index < 0 or stage_index >= stage_count or stage_index > 0xFFFF:
        raise ValueError(
            f"stage index {stage_index} is outside bundle stage range 0..{stage_count - 1}"
        )
    if frame < 0:
        raise ValueError("frame must be non-negative")

    required_symbols = list(REQUIRED_SYMBOLS)
    if populate_sss:
        required_symbols.extend(SSS_REQUIRED_SYMBOLS)
    addresses = {symbol: symbol_address(offsets, symbol) for symbol in required_symbols}
    selected_index = stage_index if stage_index is not None else 0xFFFF
    selected_high = (selected_index >> 8) & 0xFF
    selected_low = selected_index & 0xFF
    trigger = {"frame": frame}
    writes: list[dict[str, int]] = [
        u8_write(addresses["grCustomMetaBundleReady"], 0),
        u32_write(addresses["grCustomMetaBundleSize"], 0),
    ]
    if populate_sss:
        sss_writes, sss_physical_stage_ids_by_slot = sss_population_writes(
            addresses=addresses,
            stage_records=stage_records,
            start_slot=sss_start_slot,
            physical_stage_id=sss_physical_stage_id,
        )
        writes.extend(sss_writes)
    else:
        sss_physical_stage_ids_by_slot = {}
    writes.extend(bundle_byte_writes(bundle, addresses["grCustomMetaBundleBuffer"]))
    writes.extend(
        [
            u8_write(addresses["grCustomMetaSelectedBundleStageIndex"], selected_high),
            u8_write(addresses["grCustomMetaSelectedBundleStageIndex"] + 1, selected_low),
            u32_write(addresses["grCustomMetaBundleSize"], len(bundle)),
            u8_write(addresses["grCustomMetaBundleReady"], 1),
        ]
    )

    action = {
        "id": action_id,
        "type": "guest_write",
        "at": trigger,
        "writes": writes,
    }
    return {
        "schema": SCHEMA,
        "bundle_file": file_record(bundle_path),
        "offsets_file": file_record(offsets_path),
        "stage_index": stage_index,
        "stage_count": stage_count,
        "stage_records": stage_records,
        "buffer_size": buffer_size,
        "sss": {
            "populated": populate_sss,
            "start_slot": sss_start_slot if populate_sss else None,
            "physical_stage_id": sss_physical_stage_id if populate_sss else None,
            "physical_stage_id_mode": (
                "explicit"
                if populate_sss and sss_physical_stage_id is not None
                else "base_template"
                if populate_sss
                else None
            ),
            "physical_stage_ids_by_slot": (
                {
                    str(slot): stage_id
                    for slot, stage_id in sorted(sss_physical_stage_ids_by_slot.items())
                }
                if populate_sss
                else {}
            ),
            "slot_count": stage_count if populate_sss else 0,
        },
        "write_count": len(writes),
        "symbols": addresses,
        "action": action,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Compiled GRCB bundle path.")
    parser.add_argument("--offsets", type=Path, required=True, help="Agent offsets JSON.")
    parser.add_argument("--stage-index", type=int, default=0, help="Bundle stage index to select.")
    parser.add_argument("--frame", type=int, default=1, help="Frame trigger for the guest write action.")
    parser.add_argument(
        "--action-id",
        default="stage_meta_bundle",
        help="Dolphin action id to write into the action payload.",
    )
    parser.add_argument(
        "--populate-sss",
        action="store_true",
        help="Also populate custom SSS slots from the bundle and map them to GRCB stage indices.",
    )
    parser.add_argument(
        "--sss-start-slot",
        type=int,
        default=0,
        help="First SSS slot to populate when --populate-sss is used.",
    )
    parser.add_argument(
        "--sss-physical-stage-id",
        type=int,
        default=None,
        help=(
            "Physical stage id written for all populated SSS slots. "
            "Defaults to the GRCB entry base_template mapping."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Output JSON path. Defaults to BUNDLE.guest_write_action.json.",
    )
    parser.add_argument("--json", action="store_true", help="Print the action summary JSON.")
    return parser.parse_args(argv)


def write_meta_stage_embedded_bundle_dol(
    *,
    dol_path: Path,
    offsets_path: Path,
    bundle_path: Path,
    output_path: Path,
    selected_stage_index: int | None,
) -> dict:
    try:
        from . import build_stage_iso
    except ImportError:
        import build_stage_iso

    runtime_summary = build_runtime_action_summary(
        bundle_path=bundle_path,
        offsets_path=offsets_path,
        stage_index=selected_stage_index,
        frame=0,
        action_id="embedded_meta_stage_bundle",
        populate_sss=False,
    )
    action = runtime_summary.get("action")
    if not isinstance(action, dict):
        raise RuntimeError("Meta-stage embedded bundle action was not generated")
    writes = action.get("writes")
    if not isinstance(writes, list):
        raise RuntimeError("Meta-stage embedded bundle action has no writes")

    dol_data = bytearray(dol_path.read_bytes())
    sections = build_stage_iso.parse_dol_header(dol_data)
    patched_count = 0
    skipped_unmapped: list[dict] = []
    for index, write in enumerate(writes):
        if not isinstance(write, dict):
            continue
        address = int(write["address"])
        if build_stage_iso.ram_to_file(sections, address) is None:
            skipped_unmapped.append(
                {
                    "index": index,
                    "address": address,
                    "size": int(write.get("size", 0)),
                }
            )
            continue
        build_stage_iso.patch_guest_write(
            dol_data,
            sections,
            write,
            label=f"embedded meta-stage write {index}",
        )
        patched_count += 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(dol_data)
    return {
        "patched_dol": str(output_path),
        "patched_dol_sha1": hashlib.sha1(dol_data).hexdigest(),
        "runtime_action_summary": runtime_summary,
        "patched_write_count": patched_count,
        "skipped_unmapped_writes": skipped_unmapped,
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    output = (
        args.output.expanduser().resolve()
        if args.output is not None
        else args.bundle.expanduser().resolve().with_suffix(
            args.bundle.suffix + ".guest_write_action.json"
        )
    )
    summary = build_runtime_action_summary(
        bundle_path=args.bundle,
        offsets_path=args.offsets,
        stage_index=args.stage_index,
        frame=args.frame,
        action_id=args.action_id,
        populate_sss=args.populate_sss,
        sss_start_slot=args.sss_start_slot,
        sss_physical_stage_id=args.sss_physical_stage_id,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    summary["output_file"] = file_record(output)
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(f"wrote {output}")
        print(f"guest_write_count={summary['write_count']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
