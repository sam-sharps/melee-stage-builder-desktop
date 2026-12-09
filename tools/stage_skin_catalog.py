#!/usr/bin/env -S uv run python
"""Validate curated stage skins without making artwork gameplay authority.

The external-stage catalog owns assets, callbacks and music. Its optional
``skin_of`` field groups a qualified asset under an existing stage. This module
checks that grouping and the static gameplay data; matching these bytes does
not replace callback qualification or visible artwork/contact verification.
"""

from __future__ import annotations

import hashlib
import json
import math
import struct
from pathlib import Path
from typing import Iterable, Mapping


CONTRACT_SCHEMA = "melee.stage_skin_gameplay/v1"
SKIN_THEMES = {None: 0, "animelee": 1}

# A texture-only lane is deliberately anchored to a reviewed retail archive.
# These roots are the Story Shy Guy article's model and material animation;
# map_head supplies the remaining stage and Randall models/animations. Different
# exports, additional articles or changed archive layouts need their own review.
# The hash prevents guessed object layouts from becoming a permissive fallback.
_RETAIL_TEXTURE_LAYOUTS = {
    "1ef0ccc51fc69bf2e06f55377111ec1b67e00438df0597bf6195c3032ae29f83": {
        "stage": "yoshis_story",
        "joint_roots": (0x2A768,),
        "material_animation_roots": (0x2D418,),
    },
}

# Model-changing dynamic scenes are not accepted by the general static lane.
# These exact exports were separately reviewed for native callback joint
# indices, collision links and motion curves. Pairing both complete archives
# prevents an artwork, animation or article edit from inheriting that review.
# See each source's qualification record for the bounded scene comparison.
_REVIEWED_RETAIL_SCENES = {
    ("1ef0ccc51fc69bf2e06f55377111ec1b67e00438df0597bf6195c3032ae29f83",
     "30f67d85154657ff267d078ab3a815528838799f1da79eee0e1055bd39558276"):
        "animelee_ce_yoshis_story",
    ("aa740cfbbeced294f058449caca8ac0380532521dde06ca4a6dcc03080cf6a6d",
     "8d65d2192d1f489a87f1a1b3a18258c10f34ca5d72d3f3d7ca1e1dce8972d740"):
        "animelee_ce_pokemon_stadium",
    ("1ef0ccc51fc69bf2e06f55377111ec1b67e00438df0597bf6195c3032ae29f83",
     "cf4dd8990a425f95f0989e5f56dd65a0db1f3287e793986233ba0d63a5044352"):
        "jellyfish_fields",
    ("1ef0ccc51fc69bf2e06f55377111ec1b67e00438df0597bf6195c3032ae29f83",
     "764983e9c2599d7643e2d02dfa308a0a802f438c9e88c6d4b5ae59ea71d4b423"):
        "hello_kitty_yoshis_story",
    ("aa740cfbbeced294f058449caca8ac0380532521dde06ca4a6dcc03080cf6a6d",
     "d2e23354286ff871c0e45a0993647d9f9d49547aed5a60cffd0b3e233f137e73"):
        "animelee_namek_stadium",
}

_GX_IMAGE_BLOCKS = {
    0: (8, 8, 32), 1: (8, 4, 32), 2: (8, 4, 32), 3: (4, 4, 32),
    4: (4, 4, 32), 5: (4, 4, 32), 6: (4, 4, 64), 8: (8, 8, 32),
    9: (8, 4, 32), 10: (4, 4, 32), 14: (8, 8, 32),
}


def validate_skin_mappings(
    stages: Iterable[Mapping[str, object]], *, original_ids: Iterable[str]
) -> dict[str, dict[str, str]]:
    """Return one-level skin relationships, rejecting ambiguous catalog data."""
    originals = set(original_ids)
    by_id: dict[str, Mapping[str, object]] = {}
    for stage in stages:
        stage_id = stage.get("id")
        if not isinstance(stage_id, str) or not stage_id:
            raise RuntimeError("Stage skin mapping requires a stage ID")
        if stage_id in by_id or stage_id in originals:
            raise RuntimeError(f"Duplicate stage skin catalog ID: {stage_id}")
        by_id[stage_id] = stage

    result: dict[str, dict[str, str]] = {}
    for stage_id, stage in by_id.items():
        if stage.get("skin_theme") not in SKIN_THEMES:
            raise RuntimeError(f"Stage skin {stage_id} has unsupported theme")
        if stage.get("skin_of") is None:
            if stage.get("skin_theme") is not None:
                raise RuntimeError(f"Stage theme requires a skin parent: {stage_id}")
            continue
        parent_id = stage["skin_of"]
        if not isinstance(parent_id, str) or not parent_id:
            raise RuntimeError(f"Stage skin {stage_id} requires a parent ID")
        if parent_id == stage_id:
            raise RuntimeError(f"Stage skin {stage_id} cannot be its own parent")
        if parent_id not in originals and parent_id not in by_id:
            raise RuntimeError(f"Stage skin {stage_id} has unknown parent: {parent_id}")
        parent = by_id.get(parent_id)
        if parent is not None and parent.get("skin_of") is not None:
            raise RuntimeError(f"Stage skin {stage_id} cannot have another skin as parent")
        for entry in (stage, parent):
            if entry is None:
                continue
            compatibility = entry.get("compatibility")
            if entry.get("authoring_only") or (
                isinstance(compatibility, Mapping)
                and compatibility.get("status") != "playable"
            ):
                raise RuntimeError(f"Stage skin {stage_id} requires playable assets")
        result[stage_id] = {
            "id": stage_id,
            "parent_id": parent_id,
            "name": str(stage.get("name") or stage_id),
        }
    themed_parents: set[tuple[str, str]] = set()
    for stage_id, mapping in result.items():
        theme = by_id[stage_id].get("skin_theme")
        if theme:
            key = (mapping["parent_id"], str(theme))
            if key in themed_parents:
                raise RuntimeError(f"Stage parent has multiple defaults for theme: {key}")
            themed_parents.add(key)
    return result


class _Archive:
    """Small bounded reader for the gameplay roots of an HSD archive."""

    def __init__(self, path: Path):
        self._parse(path.read_bytes(), str(path))

    @classmethod
    def from_bytes(cls, raw: bytes) -> "_Archive":
        archive = cls.__new__(cls)
        archive._parse(raw, "in-memory archive")
        return archive

    def _parse(self, raw: bytes, label: str) -> None:
        if len(raw) < 0x20:
            raise RuntimeError(f"Stage skin archive header is truncated: {label}")
        size, data_size, reloc_count, root_count, extern_count = struct.unpack_from(
            ">5I", raw
        )
        roots_at = 0x20 + data_size + reloc_count * 4
        strings_at = roots_at + (root_count + extern_count) * 8
        if size > len(raw) or strings_at > size:
            raise RuntimeError(f"Stage skin archive sections are invalid: {label}")
        self.raw = raw
        self.data = raw[0x20 : 0x20 + data_size]
        self.roots: dict[str, int] = {}
        self.external_sites: set[int] = set()
        for index in range(root_count):
            offset, name_offset = struct.unpack_from(
                ">2I", raw, roots_at + index * 8
            )
            name_at = strings_at + name_offset
            end = raw.find(b"\0", name_at, size)
            if name_at >= size or end < 0:
                raise RuntimeError("Stage skin archive has an invalid root name")
            try:
                name = raw[name_at:end].decode("ascii")
            except UnicodeDecodeError as exc:
                raise RuntimeError("Stage skin archive root name is not ASCII") from exc
            if name in self.roots:
                raise RuntimeError(f"Stage skin archive repeats root: {name}")
            self.roots[name] = offset
        # Unresolved imports are chains of pointer sites, terminated by -1.
        # Stadium streams transformation models from other archives; only
        # declared external sites may be skipped by the local scene walk.
        for index in range(extern_count):
            site = struct.unpack_from(">I", raw, roots_at + (root_count + index) * 8)[0]
            while site != 0xFFFFFFFF:
                if site % 4 or site in self.external_sites:
                    raise RuntimeError("Stage skin has an invalid external pointer chain")
                self.external_sites.add(site)
                site = self.u32(site)

    def read(self, offset: int, size: int) -> bytes:
        if offset < 0 or size < 0 or offset + size > len(self.data):
            raise RuntimeError("Stage skin gameplay data is outside its archive")
        return self.data[offset : offset + size]

    def u32(self, offset: int) -> int:
        return struct.unpack(">I", self.read(offset, 4))[0]

    def local_pointer(self, offset: int) -> int:
        return 0 if offset in self.external_sites else self.u32(offset)

    def root(self, name: str) -> int:
        if name not in self.roots:
            raise RuntimeError(f"Stage skin archive lacks gameplay root: {name}")
        return self.roots[name]

    def point_tree(self, root: int) -> list[dict[str, object]]:
        nodes: list[dict[str, object]] = []
        seen: set[int] = set()
        pending = [(root, -1)]
        while pending:
            offset, parent = pending.pop()
            if offset in seen or len(nodes) >= 4096:
                raise RuntimeError("Stage skin landmark tree is cyclic or too large")
            seen.add(offset)
            node = self.read(offset, 0x40)
            _, flags, child, sibling = struct.unpack_from(">4I", node)
            index = len(nodes)
            nodes.append({"parent": parent, "flags": flags,
                          "transform": node[0x14:0x38].hex()})
            if sibling:
                pending.append((sibling, parent))
            if child:
                pending.append((child, index))
        return nodes


def _retail_texture_ranges(
    archive: _Archive, layout: Mapping[str, object] | None = None
) -> list[tuple[int, int]]:
    """Validate local scene texture storage and return its bounded payloads.

    All descriptor bytes, vertex data, animation curves, pointers and archive
    tables remain protected. Palette lengths use GX's 32-byte load granularity.
    The optional reviewed layout adds article roots outside map_head. Hardware
    bounds and address alignment apply to every skin, including reviewed scenes.
    Non-power-of-two textures are not rejected: GX can represent them, and
    the release GX library does not enforce its debug-only wrap assertions.
    """
    ranges: set[tuple[int, int]] = set()
    objects: list[tuple[int, int]] = []
    seen: set[tuple[int, str]] = set()
    sizes = {
        "joint": 0x40, "dobj": 0x10, "mobj": 0x18, "tobj": 0x5C,
        "mat_joint": 0x0C, "mat_anim": 0x10, "tex_anim": 0x18,
        "image": 0x18, "palette": 0x10,
    }

    def protect(offset: int, size: int) -> None:
        archive.read(offset, size)
        objects.append((offset, offset + size))

    def payload(offset: int, size: int) -> None:
        archive.read(offset, size)
        if not size or offset % 32:
            raise RuntimeError("Stage skin texture payload is empty or unaligned")
        ranges.add((offset, offset + size))

    def visit(offset: int, kind: str) -> None:
        if not offset or (offset, kind) in seen:
            return
        if len(seen) >= 8192:
            raise RuntimeError("Stage skin texture graph is too large")
        seen.add((offset, kind))
        protect(offset, sizes[kind])
        fields = {
            "joint": ((8, "joint"), (12, "joint"), (16, "dobj")),
            "dobj": ((4, "dobj"), (8, "mobj")),
            "mobj": ((8, "tobj"),),
            "tobj": ((4, "tobj"), (0x4C, "image"), (0x50, "palette")),
            "mat_joint": ((0, "mat_joint"), (4, "mat_joint"), (8, "mat_anim")),
            "mat_anim": ((0, "mat_anim"), (8, "tex_anim")),
            "tex_anim": ((0, "tex_anim"),),
        }.get(kind, ())
        if kind == "joint" and archive.u32(offset + 4) & 0x4020:
            # Particle/spline JObjs reinterpret +0x10 instead of owning a DObj.
            fields = fields[:2]
        if kind == "image":
            image, width, height, fmt, mipmaps, min_lod, max_lod = struct.unpack(
                ">IHHIIff", archive.read(offset, 0x18))
            if fmt not in _GX_IMAGE_BLOCKS or not 0 < width <= 1024 or not 0 < height <= 1024:
                raise RuntimeError("Stage skin has unsupported texture dimensions/format")
            if (not all(math.isfinite(lod) for lod in (min_lod, max_lod)) or
                    not 0 <= min_lod <= max_lod <= 10):
                raise RuntimeError("Stage skin has invalid texture mip levels")
            bw, bh, size = _GX_IMAGE_BLOCKS[fmt]
            total = 0
            for _ in range(math.floor(max_lod) + 1 if mipmaps else 1):
                total += ((width + bw - 1) // bw) * ((height + bh - 1) // bh) * size
                width, height = max(1, width // 2), max(1, height // 2)
            payload(image, total)
        elif kind == "palette":
            count = struct.unpack(">H", archive.read(offset + 12, 2))[0]
            if archive.u32(offset + 4) not in (0, 1, 2) or not 0 < count <= 16384:
                raise RuntimeError("Stage skin has invalid texture palette")
            payload(archive.u32(offset), (count * 2 + 31) & ~31)
        elif kind == "tex_anim":
            for field, count_field, entry_kind in (
                (12, 20, "image"), (16, 22, "palette")
            ):
                count = struct.unpack(">H", archive.read(offset + count_field, 2))[0]
                table = archive.u32(offset + field)
                if count > 256 or (count and not table):
                    raise RuntimeError("Stage skin has invalid texture animation table")
                protect(table, count * 4)
                for index in range(count):
                    visit(archive.u32(table + index * 4), entry_kind)
        for field, child_kind in fields:
            visit(archive.local_pointer(offset + field), child_kind)

    head = archive.root("map_head")
    models, count = struct.unpack(">2I", archive.read(head + 8, 8))
    protect(head, 0x30)
    protect(models, count * 0x34)
    for index in range(count):
        model = models + index * 0x34
        visit(archive.local_pointer(model), "joint")
        animations = archive.local_pointer(model + 8)
        if animations:
            for animation_index in range(256):
                entry = animations + animation_index * 4
                protect(entry, 4)
                root = archive.u32(entry)
                if not root:
                    break
                visit(root, "mat_joint")
            else:
                raise RuntimeError("Stage skin material animation list is unterminated")
    for root in (layout or {}).get("joint_roots", ()):
        visit(root, "joint")
    for root in (layout or {}).get("material_animation_roots", ()):
        visit(root, "mat_joint")
    for start, end in ranges:
        if any(start < obj_end and obj_start < end for obj_start, obj_end in objects):
            raise RuntimeError("Stage skin texture payload overlaps its descriptors")
    return sorted(ranges)


def validate_skin_texture_storage(path: str | Path) -> dict[str, object]:
    """Reject texture fields that the console would truncate or read out of bounds."""
    archive = _Archive(Path(path))
    digest = hashlib.sha256(archive.raw).hexdigest()
    ranges = _retail_texture_ranges(archive, _RETAIL_TEXTURE_LAYOUTS.get(digest))
    return {"schema": "melee.stage_skin_texture_storage/v1",
            "archive_sha256": digest, "texture_payload_count": len(ranges)}


def _texture_only_equivalence(
    base: _Archive, skin: _Archive, layout: Mapping[str, object]
) -> dict[str, object]:
    """Require exact archive identity except reviewed texture/palette storage."""
    if len(base.raw) != len(skin.raw):
        raise RuntimeError("Stage skin changes reviewed retail archive layout")
    ranges = _retail_texture_ranges(base, layout)
    normalized = []
    for archive in (base, skin):
        data = bytearray(archive.raw)
        for start, end in ranges:
            data[start + 0x20:end + 0x20] = bytes(end - start)
        normalized.append(data)
    if normalized[0] != normalized[1]:
        raise RuntimeError("Stage skin changes non-texture gameplay or animation data")
    return {
        "schema": CONTRACT_SCHEMA, "equivalent": True,
        "qualification": "reviewed_retail_texture_payloads",
        "retail_stage": layout["stage"],
        "texture_payload_count": len(ranges),
        "gameplay_sha256": hashlib.sha256(normalized[0]).hexdigest(),
    }


def _gameplay_dat_contract(path: str | Path, *, reviewed_dynamic: bool = False) -> dict[str, object]:
    """Read exact static collision, landmarks and stage parameters.

    Relocated archive pointers and artwork are omitted. Binary float values
    remain exact, including signed zero. Linked/dynamic collision needs a
    separate animation-aware qualification and is rejected by this first lane.
    """
    archive = _Archive(Path(path))
    coll = archive.root("coll_data")
    collision_header = bytearray(archive.read(coll, 0x2C))
    vertices, vertex_count, lines, line_count = struct.unpack_from(
        ">4I", collision_header
    )
    groups, group_count = struct.unpack_from(">2I", collision_header, 0x24)
    if not reviewed_dynamic and struct.unpack_from(">H", collision_header, 0x22)[0]:
        raise RuntimeError("Stage skin has dynamic collision requiring qualification")
    for offset in (0, 8, 0x24):
        collision_header[offset:offset + 4] = bytes(4)
    collision = {
        "header": collision_header.hex(),
        "vertices": archive.read(vertices, vertex_count * 8).hex(),
        "lines": archive.read(lines, line_count * 0x10).hex(),
        "groups": archive.read(groups, group_count * 0x28).hex(),
    }

    ground = bytearray(archive.read(archive.root("grGroundParam"), 0xDC))
    params, count = struct.unpack_from(">2I", ground, 0xB0)
    ground[0xB0:0xB4] = bytes(4)
    stage_params = archive.read(params, count * 0x64).hex()

    map_head = archive.root("map_head")
    point_maps, map_count, models, model_count = struct.unpack(
        ">4I", archive.read(map_head, 0x10)
    )
    archive.read(models, model_count * 0x34)
    for index in range(model_count):
        if not reviewed_dynamic and archive.u32(models + index * 0x34 + 0x24):
            raise RuntimeError("Stage skin has linked collision requiring qualification")
    archive.read(point_maps, map_count * 0x0C)
    landmarks = []
    for index in range(map_count):
        root, points, count = struct.unpack(
            ">3I", archive.read(point_maps + index * 0x0C, 0x0C)
        )
        tree = archive.point_tree(root)
        mappings = archive.read(points, count * 4)
        for point_index in range(count):
            node = struct.unpack_from(">h", mappings, point_index * 4)[0]
            if not 0 <= node < len(tree):
                raise RuntimeError("Stage skin landmark mapping has an invalid joint")
        landmarks.append({"tree": tree, "mapping": mappings.hex()})
    return {"schema": CONTRACT_SCHEMA, "collision": collision,
            "ground": ground.hex(), "stage_params": stage_params,
            "landmarks": landmarks}


def gameplay_dat_contract(path: str | Path) -> dict[str, object]:
    """Read exact static gameplay; dynamic scenes require a separate review."""
    return _gameplay_dat_contract(path)


def verify_skin_equivalence(
    base_dat: str | Path, skin_dat: str | Path
) -> dict[str, object]:
    """Reject a cosmetic skin when it changes the base's gameplay contract."""
    base_archive, skin_archive = _Archive(Path(base_dat)), _Archive(Path(skin_dat))
    base_digest = hashlib.sha256(base_archive.raw).hexdigest()
    # Cosmetic equivalence is not hardware safety. Even a byte-identical or
    # previously reviewed archive must fit the console's texture registers.
    skin_digest = hashlib.sha256(skin_archive.raw).hexdigest()
    _retail_texture_ranges(skin_archive, _RETAIL_TEXTURE_LAYOUTS.get(skin_digest))
    if base_archive.raw == skin_archive.raw:
        return {"schema": CONTRACT_SCHEMA, "equivalent": True,
                "qualification": "identical_archive", "gameplay_sha256": base_digest}
    reviewed = _REVIEWED_RETAIL_SCENES.get((base_digest, skin_digest))
    if reviewed is not None:
        base = _gameplay_dat_contract(base_dat, reviewed_dynamic=True)
        skin = _gameplay_dat_contract(skin_dat, reviewed_dynamic=True)
        if base != skin:
            raise RuntimeError("Reviewed stage skin changes core gameplay data")
        return {"schema": CONTRACT_SCHEMA, "equivalent": True,
                "qualification": "reviewed_retail_scene", "review": reviewed,
                "retail_sha256": base_digest, "skin_sha256": skin_digest,
                "gameplay_sha256": hashlib.sha256(json.dumps(
                    base, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}
    if base_digest in _RETAIL_TEXTURE_LAYOUTS:
        return _texture_only_equivalence(
            base_archive, skin_archive, _RETAIL_TEXTURE_LAYOUTS[base_digest])
    base = gameplay_dat_contract(base_dat)
    skin = gameplay_dat_contract(skin_dat)
    differences = [key for key in base if base[key] != skin[key]]
    if differences:
        raise RuntimeError("Stage skin changes gameplay data: " + ", ".join(differences))
    digest = hashlib.sha256(
        json.dumps(base, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {"schema": CONTRACT_SCHEMA, "equivalent": True,
            "qualification": "static_gameplay_contract",
            "gameplay_sha256": digest}
