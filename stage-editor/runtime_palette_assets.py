"""Build self-contained, lazily loaded visual archives for editor prototypes."""
from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path
import struct

try:
    from tools import build_artifact_cache
except ModuleNotFoundError:  # direct tools/build_stage_iso.py execution
    import build_artifact_cache


def _empty_model_archive() -> bytearray:
    # A tiny private build skeleton; no retail stage data or scene services.
    data = bytearray(0xE0)
    struct.pack_into(">II", data, 0x28, 0x60, 1)
    struct.pack_into(">I", data, 0x60, 0xA0)
    struct.pack_into(">I", data, 0xA4, 0x70000000)
    struct.pack_into(">fff", data, 0xC0, 1, 1, 1)
    relocations = struct.pack(">II", 0x28, 0x60)
    root = struct.pack(">II", 0x20, 0)
    result = bytearray(32) + data + relocations + root + b"map_head\0"
    result.extend(bytes((-len(result)) % 32))
    struct.pack_into(">IIIII", result, 0, len(result), len(data), 2, 1, 0)
    return result


def _publish_visual_root(data: bytearray) -> bytes:
    import stage_patcher as patcher

    size, reloc_count = struct.unpack_from(">II", data, 4)
    descriptors, count = struct.unpack_from(">II", data, 32 + 0x28)
    descriptor_root = patcher._source_u32(data, descriptors + (count - 1) * 0x34)
    wrapper = patcher._source_u32(data, descriptor_root + 8)
    visual = patcher._source_u32(data, wrapper + 8)
    if not visual or patcher._source_u32(data, visual + 12):
        raise ValueError("Palette archive must contain exactly one complete visual root")
    result = bytearray(data[:32 + size + reloc_count * 4])
    result += struct.pack(">II", visual, 0) + b"editor_visual\0"
    result.extend(bytes((-len(result)) % 32))
    struct.pack_into(">III", result, 8, reloc_count, 1, 0)
    struct.pack_into(">I", result, 0, len(result))
    for index in range(reloc_count):
        pointer = patcher._u32(result, 32 + size + index * 4)
        if pointer + 4 > size or patcher._source_u32(result, pointer) >= size:
            raise ValueError("Palette archive contains an out-of-archive relocation")
    return bytes(result)


@build_artifact_cache.cached_build
def build_runtime_editor_palette_assets(stage_def: dict, output_dir: Path) -> list[dict]:
    """Write one visual-only DAT per selected prototype; never modify authorship."""
    import stage_builder
    import stage_patcher as patcher

    normalized = stage_builder.normalize_stage_def(stage_def)
    cache = build_artifact_cache.current()
    output_dir = Path(output_dir).resolve()
    assets = []
    emitted = {}
    for original in normalized.get("blocks", []):
        if not original.get("_runtimeEditorPalette"):
            continue
        block = deepcopy(original)
        prototype_id = str(block["component"]["definitionId"])
        prototype_hash = hashlib.sha1(prototype_id.encode()).hexdigest()[:8].upper()
        previous = emitted.get(prototype_hash)
        if previous is not None:
            if previous != prototype_id:
                raise ValueError(f"Editor prototype hash collision: {previous} and {prototype_id}")
            continue
        emitted[prototype_hash] = prototype_id
        block["x"] = block["y"] = 0.0
        visual = block["component"].get("visual", {})
        isolated = {
            "baseStage": "editor_palette",
            "runtimeEditor": {"componentPolicy": "all_gameplay", "palette": []},
            "blocks": [block],
        }
        key = cache.stage_key(isolated, extra={"format": "palette-v1"})
        cached = cache.load("palette", key)
        if cached is not None:
            content = cached[0]["prototype.dat"]
        else:
            with cache.measure("palette_compile"):
                archive = _empty_model_archive()
                if visual.get("kind") == "source_mesh_reference" and visual.get("sourceDObjs"):
                    archive, _ = patcher.append_source_stage_component_visuals(
                        archive, isolated, base_stage_id="editor_palette",
                    )
                else:
                    archive, _ = patcher.append_custom_geometry_descriptor(
                        archive, isolated, base_stage_id="editor_palette",
                        blocks_dir=stage_builder.raw_blocks_dir(),
                        texture_bundles=stage_builder._resolve_texture_bundles(isolated, stage_builder.raw_blocks_dir()),
                    )
                content = _publish_visual_root(archive)
                from stage_actor_animation import append_actor_animation
                content = append_actor_animation(content, prototype_id)
                cache.store("palette", key, {"prototype.dat": content})
        output_dir.mkdir(parents=True, exist_ok=True)
        filename = f"Ep{prototype_hash}.dat"
        path = output_dir / filename
        build_artifact_cache.atomic_write(path, content)
        assets.append({
            "prototype_id": prototype_id,
            "prototype_hash": prototype_hash,
            "filename": filename,
            "path": str(path),
            "size_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        })
    return assets
