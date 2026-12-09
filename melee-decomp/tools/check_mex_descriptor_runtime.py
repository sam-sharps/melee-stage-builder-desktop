#!/usr/bin/env -S uv run python
"""Validate that an m-ex MxDt archive fits the decomp runtime adapter."""

from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path


HEADER_SIZE = 0x20
MEX_DATA_SIZE = 0x30
MEX_METADATA_SIZE = 0x28
STAGE_DATA_SIZE = 0x34
STAGE_CALLBACK_SIZE = 0x14
MOVING_COLLISION_SIZE = 0x06
MAX_STAGE_COUNT = 4096
MAX_MOVING_COLLISION_COUNT = 64
DOL_ADDRESS_START = 0x80000000
DOL_ADDRESS_END = 0x81800000

CALLBACK_FAMILIES = {
    0x80223868: ("TSeak", 4),
    0x8021FC64: ("TCaptain", 4),
    0x80222E80: ("TPikachu", 4),
    0x80213464: ("Greens", 7),
    0x8022022C: ("TDonkey", 4),
    0x801E3030: ("Story", 4),
    0x8021A740: ("Last", 10),
}

STAGE_CALLBACK_OFFSETS = (0x0C, 0x10, 0x14, 0x18, 0x1C, 0x20, 0x24)
DEFAULT_RUNTIME_SOURCE = (
    Path(__file__).resolve().parents[1] / "src/melee/gr/grexternal.c"
)


class MxDt:
    def __init__(self, path: Path):
        self.path = path
        self.raw = path.read_bytes()
        self._require_file_range(0, HEADER_SIZE, "archive header")
        (
            file_size,
            self.data_size,
            relocation_count,
            public_count,
            extern_count,
        ) = struct.unpack_from(">5I", self.raw, 0)
        if file_size != len(self.raw):
            raise ValueError(
                f"archive size mismatch: header={file_size}, file={len(self.raw)}"
            )
        if not 0 < self.data_size <= len(self.raw) - HEADER_SIZE:
            raise ValueError(f"invalid data block size: {self.data_size}")
        if public_count <= 0 or extern_count != 0:
            raise ValueError(
                "runtime companions require public roots and no unresolved externs"
            )

        table_offset = HEADER_SIZE + self.data_size
        self._require_file_range(
            table_offset, relocation_count * 4, "relocation table"
        )
        table_offset += relocation_count * 4
        self._require_file_range(table_offset, public_count * 8, "public table")
        public_entries = [
            struct.unpack_from(">2I", self.raw, table_offset + index * 8)
            for index in range(public_count)
        ]
        table_offset += public_count * 8
        self._require_file_range(table_offset, 1, "symbol table")
        self.symbols_offset = table_offset
        self.roots = {
            self.c_string_symbol(symbol): offset
            for offset, symbol in public_entries
        }

    def _require_file_range(self, offset: int, size: int, label: str) -> None:
        if offset < 0 or size < 0 or offset + size > len(self.raw):
            raise ValueError(f"{label} is outside the archive")

    def require_data_range(self, offset: int, size: int, label: str) -> None:
        if offset < 0 or size < 0 or offset + size > self.data_size:
            raise ValueError(f"{label} is outside the MxDt data block")

    def u32(self, offset: int) -> int:
        self.require_data_range(offset, 4, f"u32 at 0x{offset:X}")
        return struct.unpack_from(">I", self.raw, HEADER_SIZE + offset)[0]

    def s32(self, offset: int) -> int:
        self.require_data_range(offset, 4, f"s32 at 0x{offset:X}")
        return struct.unpack_from(">i", self.raw, HEADER_SIZE + offset)[0]

    def u8(self, offset: int) -> int:
        self.require_data_range(offset, 1, f"u8 at 0x{offset:X}")
        return self.raw[HEADER_SIZE + offset]

    def c_string_symbol(self, offset: int) -> str:
        start = self.symbols_offset + offset
        self._require_file_range(start, 1, "public symbol")
        end = self.raw.find(b"\0", start)
        if end < 0:
            raise ValueError("public symbol is not NUL terminated")
        return self.raw[start:end].decode("ascii")

    def c_string_data(self, offset: int, label: str) -> str:
        self.require_data_range(offset, 1, label)
        start = HEADER_SIZE + offset
        end = self.raw.find(b"\0", start, HEADER_SIZE + self.data_size)
        if end < 0:
            raise ValueError(f"{label} is not NUL terminated")
        return self.raw[start:end].decode("utf-8", errors="replace")


def _validate_callback(address: int, label: str) -> None:
    if address != 0 and not DOL_ADDRESS_START <= address < DOL_ADDRESS_END:
        raise ValueError(f"{label} is not a direct DOL callback: 0x{address:08X}")


def _c_function_body(source: str, name: str) -> str:
    signature = source.find(f"{name}(")
    if signature < 0:
        raise ValueError(f"runtime source has no {name} function")
    opening = source.find("{", signature)
    if opening < 0:
        raise ValueError(f"runtime source has no body for {name}")
    depth = 0
    for index in range(opening, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[opening + 1 : index]
    raise ValueError(f"runtime source has an unterminated {name} body")


def validate_runtime_ownership_contract(path: Path) -> None:
    source = path.read_text()
    release = _c_function_body(source, "grExternalStageReleaseMexCompanion")
    prepare = _c_function_body(source, "grExternalStagePrepare")
    load = _c_function_body(source, "grExternalStageLoadMexCompanion")

    release_tokens = (
        "grExternalStageLoadedMexCompanion = NULL;",
        "grExternalStageLoadedMexCompanionImage = NULL;",
        "lbHeap_80015CA8(0, image);",
        "lbHeap_80015CA8(0, archive);",
    )
    missing = [token for token in release_tokens if token not in release]
    if missing:
        raise ValueError(
            "MxDt companion release contract is incomplete: "
            + ", ".join(missing)
        )
    release_call = prepare.find("grExternalStageReleaseMexCompanion();")
    reset = prepare.find("grExternalStagePendingKind = kind;")
    if release_call < 0 or reset < 0 or release_call > reset:
        raise ValueError(
            "MxDt companion must be released before preparing the next stage"
        )
    parse = load.find("HSD_ArchiveParse(")
    retain_archive = load.find(
        "grExternalStageLoadedMexCompanion = archive;"
    )
    retain_image = load.find(
        "grExternalStageLoadedMexCompanionImage = data;"
    )
    if (
        parse < 0
        or retain_archive < parse
        or retain_image < parse
    ):
        raise ValueError(
            "MxDt companion ownership must be retained only after parsing"
        )


def resolve_callback_table_mode(
    pointer: int,
    table_size: int,
    data_size: int,
    direct_table_remaps: dict[int, int],
) -> tuple[str, int]:
    if pointer == 0:
        raise ValueError("MxDt map callback table is null")
    if 0 <= pointer <= data_size - table_size:
        return "archive-relative", pointer
    if 0 <= pointer < data_size:
        raise ValueError("MxDt archive map callback table is truncated")
    try:
        runtime_pointer = direct_table_remaps[pointer]
    except KeyError as exc:
        raise ValueError(
            f"MxDt direct map callback table has no exact DOL remap: "
            f"0x{pointer:08X}"
        ) from exc
    if (
        not DOL_ADDRESS_START <= runtime_pointer < DOL_ADDRESS_END
        or runtime_pointer % 4 != 0
    ):
        raise ValueError(
            f"MxDt direct map callback table remaps outside the DOL: "
            f"0x{runtime_pointer:08X}"
        )
    return "direct-remap", runtime_pointer


def validate_callback_table_mode_contract() -> None:
    archive_mode = resolve_callback_table_mode(0x100, 0x50, 0x1000, {})
    if archive_mode != ("archive-relative", 0x100):
        raise ValueError("archive-relative callback-table self-test failed")
    direct_mode = resolve_callback_table_mode(
        0x803E94B8,
        0x50,
        0x1000,
        {0x803E94B8: 0x80401234},
    )
    if direct_mode != ("direct-remap", 0x80401234):
        raise ValueError("direct callback-table remap self-test failed")
    try:
        resolve_callback_table_mode(0x803E94B8, 0x50, 0x1000, {})
    except ValueError:
        pass
    else:
        raise ValueError("unmapped direct callback-table self-test failed")


def validate_stage(
    mxdt: MxDt,
    descriptors: int,
    stage_id: int,
    direct_table_remaps: dict[int, int],
    expected_filename: str | None = None,
) -> dict[str, object]:
    descriptor = mxdt.u32(descriptors + stage_id * 4)
    if descriptor == 0:
        raise ValueError(f"stage {stage_id} has no descriptor")
    mxdt.require_data_range(descriptor, STAGE_DATA_SIZE, f"stage {stage_id} descriptor")
    declared_id = mxdt.s32(descriptor)
    if declared_id != stage_id:
        raise ValueError(
            f"stage {stage_id} descriptor declares internal ID {declared_id}"
        )

    filename_pointer = mxdt.u32(descriptor + 0x08)
    filename = mxdt.c_string_data(filename_pointer, f"stage {stage_id} filename")
    filename_leaf = filename[1:] if filename.startswith("/") else filename
    if not filename_leaf or "/" in filename_leaf or "\\" in filename_leaf:
        raise ValueError(
            f"stage {stage_id} descriptor filename is not an ISO-root file: "
            f"{filename!r}"
        )
    normalized_filename = f"/{filename_leaf}"
    normalized_expected = None
    if expected_filename is not None:
        expected_leaf = (
            expected_filename[1:]
            if expected_filename.startswith("/")
            else expected_filename
        )
        if (
            not expected_leaf
            or "/" in expected_leaf
            or "\\" in expected_leaf
        ):
            raise ValueError(
                f"stage {stage_id} expected filename is not an ISO-root file: "
                f"{expected_filename!r}"
            )
        normalized_expected = f"/{expected_leaf}"
    if normalized_expected is not None and normalized_filename != normalized_expected:
        raise ValueError(
            f"stage {stage_id} filename mismatch: "
            f"descriptor={filename!r}, expected={expected_filename!r}"
        )
    on_init = mxdt.u32(descriptor + 0x0C)
    try:
        family, callback_count = CALLBACK_FAMILIES[on_init]
    except KeyError as exc:
        raise ValueError(
            f"stage {stage_id} uses unsupported OnInit 0x{on_init:08X}"
        ) from exc

    for offset in STAGE_CALLBACK_OFFSETS:
        _validate_callback(
            mxdt.u32(descriptor + offset),
            f"stage {stage_id} descriptor callback +0x{offset:X}",
        )

    map_callbacks = mxdt.u32(descriptor + 0x04)
    callback_table_mode, resolved_map_callbacks = resolve_callback_table_mode(
        map_callbacks,
        callback_count * STAGE_CALLBACK_SIZE,
        mxdt.data_size,
        direct_table_remaps,
    )
    direct_callbacks = 0
    if callback_table_mode == "archive-relative":
        for map_id in range(callback_count):
            for callback_index in range(4):
                address = mxdt.u32(
                    map_callbacks
                    + map_id * STAGE_CALLBACK_SIZE
                    + callback_index * 4
                )
                _validate_callback(
                    address,
                    f"stage {stage_id} map {map_id} callback {callback_index}",
                )
                direct_callbacks += address != 0

    moving_pointer = mxdt.u32(descriptor + 0x2C)
    moving_count = mxdt.s32(descriptor + 0x30)
    if not 0 <= moving_count <= MAX_MOVING_COLLISION_COUNT:
        raise ValueError(
            f"stage {stage_id} moving-collision count is invalid: {moving_count}"
        )
    if moving_count:
        mxdt.require_data_range(
            moving_pointer,
            moving_count * MOVING_COLLISION_SIZE,
            f"stage {stage_id} moving-collision table",
        )
        for index in range(moving_count):
            _, map_id, _ = struct.unpack_from(
                ">3h",
                mxdt.raw,
                HEADER_SIZE + moving_pointer + index * MOVING_COLLISION_SIZE,
            )
            if not 0 <= map_id < callback_count:
                raise ValueError(
                    f"stage {stage_id} moving collision {index} uses map {map_id}"
                )

    return {
        "internalId": stage_id,
        "filename": filename,
        "callbackFamily": family,
        "mapCallbackMode": callback_table_mode,
        "mapCallbackSource": f"0x{map_callbacks:08X}",
        "mapCallbackResolved": f"0x{resolved_map_callbacks:08X}",
        "mapCallbackCount": callback_count,
        "directMapCallbackCount": direct_callbacks,
        "movingCollisionCount": moving_count,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mxdt", type=Path, required=True)
    parser.add_argument("--first-custom-id", type=int, default=71)
    parser.add_argument("--stage-id", type=int, action="append")
    parser.add_argument(
        "--runtime-source",
        type=Path,
        default=DEFAULT_RUNTIME_SOURCE,
        help="decomp adapter source used for the ownership contract check",
    )
    parser.add_argument(
        "--expect-stage-filename",
        action="append",
        default=[],
        metavar="ID=/GrStage.dat",
        help="require an exact descriptor filename for an internal stage ID",
    )
    parser.add_argument(
        "--callback-table-remap",
        action="append",
        default=[],
        metavar="SOURCE=RUNTIME",
        help="allow one exact direct callback-table pointer remap",
    )
    args = parser.parse_args()
    runtime_source = args.runtime_source.resolve()
    validate_runtime_ownership_contract(runtime_source)
    validate_callback_table_mode_contract()

    expected_filenames: dict[int, str] = {}
    for value in args.expect_stage_filename:
        try:
            stage_id_text, filename = value.split("=", 1)
            stage_id = int(stage_id_text, 0)
        except ValueError as exc:
            raise ValueError(
                f"invalid --expect-stage-filename value: {value!r}"
            ) from exc
        if stage_id in expected_filenames:
            raise ValueError(f"duplicate expected filename for stage {stage_id}")
        expected_filenames[stage_id] = filename
    direct_table_remaps: dict[int, int] = {}
    for value in args.callback_table_remap:
        try:
            source_text, runtime_text = value.split("=", 1)
            source = int(source_text, 0)
            runtime = int(runtime_text, 0)
        except ValueError as exc:
            raise ValueError(
                f"invalid --callback-table-remap value: {value!r}"
            ) from exc
        if source in direct_table_remaps:
            raise ValueError(
                f"duplicate callback-table remap for 0x{source:08X}"
            )
        direct_table_remaps[source] = runtime

    mxdt = MxDt(args.mxdt.resolve())
    try:
        mex_data = mxdt.roots["mexData"]
    except KeyError as exc:
        raise ValueError("archive has no mexData root") from exc
    mxdt.require_data_range(mex_data, MEX_DATA_SIZE, "mexData")
    metadata = mxdt.u32(mex_data)
    mxdt.require_data_range(metadata, MEX_METADATA_SIZE, "MEX metadata")
    if mxdt.u8(metadata) != 1:
        raise ValueError("adapter supports MxDt major version 1")
    stage_count = mxdt.s32(metadata + 0x10)
    if not 0 < stage_count <= MAX_STAGE_COUNT:
        raise ValueError(f"invalid internal stage count: {stage_count}")
    descriptors = mxdt.u32(mex_data + 0x2C)
    mxdt.require_data_range(
        descriptors, stage_count * 4, "MEX stage descriptor table"
    )

    stage_ids = args.stage_id
    if stage_ids is None:
        stage_ids = [
            stage_id
            for stage_id in range(args.first_custom_id, stage_count)
            if mxdt.u32(descriptors + stage_id * 4) != 0
        ]
    unknown_expectations = sorted(set(expected_filenames) - set(stage_ids))
    if unknown_expectations:
        raise ValueError(
            "expected filenames target unselected stage IDs: "
            + ", ".join(str(stage_id) for stage_id in unknown_expectations)
        )
    results = [
        validate_stage(
            mxdt,
            descriptors,
            stage_id,
            direct_table_remaps,
            expected_filenames.get(stage_id),
        )
        for stage_id in stage_ids
    ]
    print(
        json.dumps(
            {
                "mxdt": str(mxdt.path),
                "runtimeSource": str(runtime_source),
                "callbackTableModeSelfTest": "passed",
                "internalStageCount": stage_count,
                "validatedStageCount": len(results),
                "callbackFamilies": sorted(
                    {str(result["callbackFamily"]) for result in results}
                ),
                "stages": results,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
