#!/usr/bin/env -S uv run python
"""Preserve exact native material animation in portable stage actor DATs.

The two curated meshes retain source order. Their materials consume the two
MatAnim entries below; source item callbacks, hitboxes, and stage code are never
copied. The typed traversal is deliberately closed rather than treating every
integer in an animation descriptor as a pointer.
"""
from __future__ import annotations

from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "stage-editor"))


def append_actor_animation(archive: bytes, prototype_id: str,
                           source_path: Path | None = None) -> bytes:
    if prototype_id not in {"akaneia_hyrule64_tornado", "dream_land_whispy"}:
        return archive
    import stage_patcher as patcher
    from dat_parser import DatFile

    tornado = prototype_id == "akaneia_hyrule64_tornado"
    source = DatFile(str(source_path or ROOT / (
        "stage-editor/components/assets/akaneia_hyrule64/GrOHy.dat" if tornado else
        ".runtime/stage-builder/raw/GrOp.dat")))
    symbol = "editor_actor_matanim" if tornado else "editor_whispy_matanims"
    if symbol in patcher._dat_root_entries(archive):
        raise ValueError("Actor animation root already exists")
    data_size = struct.unpack_from(">I", archive, 4)[0]
    payload = bytearray()
    relocs: list[int] = []
    copied: dict[tuple[int, str], int] = {}
    extra_roots: list[tuple[str, int]] = []

    def fresh(size: int) -> int:
        payload.extend(bytes((-(data_size + len(payload))) % 4))
        target = data_size + len(payload)
        payload.extend(bytes(size))
        return target

    def allocate(offset: int, size: int, kind: str, alignment: int = 4) -> int:
        key = (offset, kind)
        if key in copied:
            return copied[key]
        if offset <= 0 or size <= 0 or offset + size > source.data_block_size:
            raise ValueError(f"Invalid {kind} animation range {offset:#x}+{size:#x}")
        payload.extend(bytes((-(data_size + len(payload))) % alignment))
        target = data_size + len(payload)
        payload.extend(source.raw[32 + offset:32 + offset + size])
        copied[key] = target
        return target

    def pointer(target: int, value: int) -> None:
        struct.pack_into(">I", payload, target - data_size, value)
        if value:
            relocs.append(target)

    def clone(offset: int, kind: str) -> int:
        if not offset:
            return 0
        if (offset, kind) in copied:
            return copied[offset, kind]
        sizes = {"joint": 12, "material": 16, "texture": 24,
                 "aobj": 16, "fobj": 20, "image": 24, "tlut": 16}
        target = allocate(offset, sizes[kind], kind)
        fields: list[tuple[int, str]] = []
        if kind == "joint":
            fields = [(0, "joint"), (4, "joint"), (8, "material")]
        elif kind == "material":
            fields = [(0, "material"), (4, "aobj"), (8, "texture")]
            # Melee ignores this exporter flag; it is not a renderanim pointer.
            if source.u32(offset + 12) not in (0, 1):
                raise ValueError("Unsupported source material render animation")
            pointer(target + 12, 0)
        elif kind == "texture":
            fields = [(0, "texture"), (8, "aobj")]
            for field, count_field, entry_kind in ((12, 20, "image"), (16, 22, "tlut")):
                count = source.u16(offset + count_field)
                table = source.u32(offset + field)
                if count == 0 and table == 0:
                    pointer(target + field, 0)
                    continue
                if not 0 < count <= 256 or not table:
                    raise ValueError("Unexpected actor texture animation table")
                destination = allocate(table, count * 4, entry_kind + "_table")
                for i in range(count):
                    pointer(destination + i * 4, clone(source.u32(table + i * 4), entry_kind))
                pointer(target + field, destination)
        elif kind == "aobj":
            fields = [(8, "fobj")]
            if source.u32(offset + 12):
                raise ValueError("Actor animation cannot reference a scene object")
        elif kind == "fobj":
            fields = [(0, "fobj")]
            stream = source.u32(offset + 16)
            length = source.u32(offset + 4)
            pointer(target + 16, allocate(stream, length, "fobj_stream"))
        elif kind == "image":
            length = patcher._exact_image_data_size(source.raw, offset)
            pointer(target, allocate(source.u32(offset), length, "image_bytes", 32))
        elif kind == "tlut":
            length = source.u16(offset + 12) * 2
            pointer(target, allocate(source.u32(offset), length, "tlut_bytes", 32))
        for field, next_kind in fields:
            pointer(target + field, clone(source.u32(offset + field), next_kind))
        return target

    if tornado:
        # Guard exact source ownership against an upstream archive replacement.
        entry = source.u32(source.root_map["itemdata"])
        if source.u32(entry) != 5000:
            raise ValueError("Expected Hyrule tornado item kind 5000")
        article = source.u32(entry + 4)
        states = source.u32(article + 12)
        root = source.u32(states + 4)
        if root != 0x69534:
            raise ValueError("Tornado animation ownership changed; re-review source")
        animation = clone(root, "joint")
    else:
        desc = source.get_map_head().model_descs[7]
        if desc.joint_ptr != 0x33A8 or desc.mat_anim_ptr != 0x692C:
            raise ValueError("Whispy face ownership changed; re-review source")
        animation = fresh(16)
        joint_animations = fresh(16)
        extra_roots.append(("editor_whispy_jointanims", joint_animations))
        face_joints = (0x3428, 0x3468, 0x34A8, 0x34E8, 0x3528)
        for state_index, state in enumerate((0, 1, 4, 5)):
            materials = {}

            def walk(joint: int, anim: int) -> None:
                while joint and anim:
                    if joint in face_joints:
                        materials[joint] = source.u32(anim + 8)
                    walk(source.u32(joint + 8), source.u32(anim))
                    joint, anim = source.u32(joint + 12), source.u32(anim + 4)

            walk(desc.joint_ptr, source.u32(desc.mat_anim_ptr + state * 4))
            if set(materials) != set(face_joints) or not all(materials.values()):
                raise ValueError("Whispy face animation is incomplete")
            # Exact selector order: five trunk/root meshes, five canopy panels,
            # then the five independently animated native face meshes.
            chain = [fresh(16) for _ in range(10)] + [
                clone(materials[joint], "material") for joint in face_joints]
            for left, right in zip(chain, chain[1:]):
                pointer(left, right)
            root = fresh(12)
            pointer(root + 8, chain[0])
            pointer(animation + state_index * 4, root)

            def face_animation(joint: int, anim: int) -> int:
                """Match the preserved root/parent/five-face source JObj tree."""
                if not joint or not anim:
                    raise ValueError("Whispy joint animation is incomplete")
                if joint not in (0x33A8, 0x33E8, *face_joints):
                    return 0
                target = fresh(20)
                pointer(target + 8, clone(source.u32(anim + 8), "aobj"))
                if source.u32(anim + 12):
                    raise ValueError("Whispy face cannot depend on source constraints")
                struct.pack_into(">I", payload, target - data_size + 16, source.u32(anim + 16))
                child = source.u32(joint + 8)
                sibling = source.u32(joint + 12)
                if child:
                    pointer(target, face_animation(child, source.u32(anim)))
                if sibling:
                    pointer(target + 4, face_animation(sibling, source.u32(anim + 4)))
                return target

            pointer(joint_animations + state_index * 4, face_animation(
                desc.joint_ptr, source.u32(desc.anim_joint_ptr + state * 4)))
    result = patcher._append_data_block(bytearray(archive), payload, relocs)
    size, n_reloc, n_root, n_extern = struct.unpack_from(">IIII", result, 4)
    roots_start = 32 + size + n_reloc * 4
    externs_start = roots_start + n_root * 8
    strings_start = externs_start + n_extern * 8
    roots = bytes(result[roots_start:externs_start])
    externs = bytes(result[externs_start:strings_start])
    strings = bytes(result[strings_start:]).rstrip(b"\0") + b"\0"
    new_roots = [(symbol, animation), *extra_roots]
    for name, offset in new_roots:
        roots += struct.pack(">II", offset, len(strings))
        strings += name.encode("ascii") + b"\0"
    result = result[:roots_start] + roots + externs + strings
    result += bytes((-len(result)) % 32)
    struct.pack_into(">I", result, 0, len(result))
    struct.pack_into(">I", result, 12, n_root + len(new_roots))
    return bytes(result)
