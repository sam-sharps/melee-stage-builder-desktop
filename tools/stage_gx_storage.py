"""Prepare imported stage graphics for the console's GX memory contract.

HSD borrows PObj display-list pointers directly from its archive. GX discards
their low five address bits, while Dolphin can silently stop decoding the
resulting malformed list. Copying the exact command bytes to aligned storage
preserves geometry and materials without changing any source data addresses.
"""
from __future__ import annotations

import hashlib
import struct
from pathlib import Path

try:
    from .stage_skin_catalog import _Archive
except ImportError:  # pragma: no cover - standalone tooling
    from stage_skin_catalog import _Archive


SCHEMA = "melee.stage_gx_storage/v1"


def _display_lists(archive: _Archive) -> list[tuple[int, int, int]]:
    """Return (pointer site, data offset, byte count) for native stage PObjs."""
    head = archive.root("map_head")
    models, count = struct.unpack(">2I", archive.read(head + 8, 8))
    if count > 4096:
        raise RuntimeError("Stage map model table is too large")
    archive.read(models, count * 0x34)
    pending = [(archive.local_pointer(models + i * 0x34), "joint")
               for i in range(count)]
    # Ground's itemdata is a null-terminated GroundItemData* table. Each entry
    # points to Article at +4, then ItemModelDesc at +0x10, then HSD_Joint at +0.
    # These models (e.g. Story's Shy Guys) need the same rules as map geometry.
    if "itemdata" in archive.roots:
        table = archive.roots["itemdata"]
        for index in range(4096):
            entry = archive.local_pointer(table + index * 4)
            if not entry:
                break
            article = archive.local_pointer(entry + 4)
            model = archive.local_pointer(article + 0x10) if article else 0
            if model:
                pending.append((archive.local_pointer(model), "joint"))
        else:
            raise RuntimeError("Stage item table is unterminated")
    if "quake_model_set" in archive.roots:
        # DynamicModelDesc::joint, loaded by grLib_801C9F6C.
        pending.append((archive.local_pointer(archive.roots["quake_model_set"]), "joint"))
    seen = set()
    result = []
    sizes = {"joint": 0x40, "dobj": 0x10, "pobj": 0x18}
    fields = {"joint": ((8, "joint"), (12, "joint"), (16, "dobj")),
              "dobj": ((4, "dobj"), (12, "pobj")), "pobj": ((4, "pobj"),)}
    while pending:
        offset, kind = pending.pop()
        if not offset or (offset, kind) in seen:
            continue
        if len(seen) >= 32768:
            raise RuntimeError("Stage graphics graph is too large")
        seen.add((offset, kind))
        archive.read(offset, sizes[kind])
        children = fields[kind]
        if kind == "joint" and archive.u32(offset + 4) & 0x4020:
            children = children[:2]  # Particle/spline joints do not own DObjs.
        if kind == "pobj":
            blocks = struct.unpack(">H", archive.read(offset + 14, 2))[0]
            pointer = archive.u32(offset + 16)
            size = blocks * 32
            if size:
                archive.read(pointer, size)
                result.append((offset + 16, pointer, size))
        pending.extend((archive.local_pointer(offset + field), child_kind)
                       for field, child_kind in children)
    return sorted(result)


def validate_display_lists(data: bytes) -> dict:
    """Reject a malformed or misaligned map display list before packaging."""
    lists = _display_lists(_Archive.from_bytes(data))
    for site, pointer, _ in lists:
        if pointer % 32:
            raise RuntimeError(
                f"Stage display list at {pointer:#x} (pointer {site:#x}) "
                "is not 32-byte aligned")
    return {"schema": SCHEMA, "display_list_count": len(lists),
            "sha256": hashlib.sha256(data).hexdigest()}


def prepare(data: bytes) -> tuple[bytes, dict]:
    """Relocate only unaligned command lists, preserving every command byte."""
    archive = _Archive.from_bytes(data)
    lists = _display_lists(archive)
    source_hash = hashlib.sha256(data).hexdigest()
    size, data_size, reloc_count = struct.unpack_from(">3I", data)
    relocations = struct.unpack_from(f">{reloc_count}I", data, 32 + data_size)
    output = bytearray(data[:32 + data_size])
    copied = {}
    patches = []
    for site, pointer, length in lists:
        if pointer % 32 == 0:
            continue
        if relocations.count(site) != 1:
            raise RuntimeError("Stage display-list pointer lacks one relocation entry")
        key = (pointer, length)
        if key not in copied:
            output.extend(bytes(-(len(output) - 32) % 32))
            copied[key] = len(output) - 32
            output.extend(archive.read(pointer, length))
        target = copied[key]
        struct.pack_into(">I", output, 32 + site, target)
        patches.append({"pointer_site": site, "source_offset": pointer,
                        "output_offset": target, "size": length,
                        "sha256": hashlib.sha256(archive.read(pointer, length)).hexdigest()})
    if patches:
        new_data_size = len(output) - 32
        # Appending leaves all preexisting object/vertex/animation addresses and
        # every relocation site valid. Only two header words and pointer values
        # change; the relocation, public, external and string tables are exact.
        output.extend(data[32 + data_size:])
        struct.pack_into(">2I", output, 0, size + new_data_size - data_size,
                         new_data_size)
        result = bytes(output)
    else:
        result = data
    validation = validate_display_lists(result)
    return result, {"schema": SCHEMA, "source_sha256": source_hash,
                    "output_sha256": validation["sha256"],
                    "display_list_count": len(lists), "relocated_count": len(patches),
                    "copied_list_count": len(copied), "patches": patches}


def prepare_file(source: Path, destination: Path) -> dict:
    """Write a derived package input; the imported creator asset is untouched."""
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve():
        raise RuntimeError("Prepared stage graphics must not overwrite their source")
    output, report = prepare(source.read_bytes())
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(output)
    return report
