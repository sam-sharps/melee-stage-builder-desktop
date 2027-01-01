#!/usr/bin/env -S uv run python
"""Locked gameplay component definitions for the stage editor.

The stage builder still compiles to block-shaped collision/visual data, but
component stages use a higher-level authoring layer. A gameplay component owns
its visual identity, collision shape, flags, and material as one editable unit.
"""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from component_schema import COMPONENT_SCHEMA
from component_shape import normalize_shape
from component_collision_kinds import normalize_collision_kinds
from neutral_stage_prefabs import (
    NEUTRAL_BASE_STAGE_BY_TYPE,
    neutral_base_component_definitions,
    neutral_base_stage_for_type,
    neutral_platform_component_definitions,
)
from source_mesh_ownership import source_mesh_selector_ownership_error

LOCKED_COMPONENT_INSTANCE_SCHEMA = COMPONENT_SCHEMA
COMPONENT_MANIFEST_SCHEMA = "melee.stage_builder.component_import_manifest/v1"
SOURCE_COMPONENT_MANIFEST_SCHEMA = "melee.stage_builder.source_component_manifest/v1"
COMPONENT_MANIFEST_DIR = Path(__file__).resolve().parent / "components/manifests"
# Bushes, leaves and flowers that the asset pack's Dream Land Terrain lacks.
TERRAIN_SCENERY = Path(__file__).resolve().parent / "components/dream-land-scenery.json"

# The in-game editor embeds these portable gameplay components as dormant
# clone sources. Keep this list deliberately small and limited to parts whose
# visual and collision contracts are verified across neutral-stage hosts.
RUNTIME_EDITOR_DEFAULT_PALETTE_COMPONENT_IDS = (
    "battlefield_top_platform",
    "dream_land_top_platform",
    "yoshis_story_top_platform",
    "fountain_left_platform",
    "generic_left_wall",
)


AKANEIA_HYRULE64_SOURCE = {
    "project": "Akaneia Build",
    "project_url": "https://github.com/akaneia/akaneia-build",
    "release": "1.0.1",
    "stage": "Hyrule Castle 64",
    "stage_id": 72,
    "stage_descriptor": "data/stages/072.json",
    "stage_descriptor_url": "https://raw.githubusercontent.com/akaneia/akaneia-build/main/data/stages/072.json",
    "file": "/GrOHy.dat",
}


HYRULE64_COLLISION_VERTICES = (
    (-96.15, -24.25),
    (-92.00, -23.10),
    (-47.32, -1.60),
    (73.66, -1.60),
    (73.45, -29.11),
    (100.44, -29.11),
    (150.17, -29.11),
    (19.20, 71.40),
    (37.20, 71.40),
    (37.20, 47.00),
    (55.20, 47.00),
    (19.20, 22.60),
    (37.20, 22.60),
    (115.80, 21.80),
    (126.80, 21.80),
    (-47.26, -11.65),
    (131.00, -7.38),
    (111.80, -7.38),
    (149.78, -240.22),
    (-95.35, -235.48),
)

HYRULE64_COLLISION_LINES = {
    0: {"v0": 0, "v1": 1, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0200, "prev0": 13, "next0": 8},
    1: {"v0": 2, "v1": 3, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0000, "prev0": 14, "next0": 10},
    2: {"v0": 4, "v1": 5, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0000, "prev0": 10, "next0": 3},
    3: {"v0": 5, "v1": 6, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0200, "prev0": 2, "next0": 11},
    4: {"v0": 7, "v1": 8, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0104, "prev0": -1, "next0": -1},
    5: {"v0": 9, "v1": 10, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0104, "prev0": -1, "next0": -1},
    6: {"v0": 11, "v1": 12, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0104, "prev0": -1, "next0": -1},
    7: {"v0": 13, "v1": 14, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0004, "prev0": 15, "next0": 12},
    8: {"v0": 1, "v1": 15, "direction": "floor", "hiFlags": 0x0001, "loFlags": 0x0000, "prev0": 0, "next0": 14},
    9: {"v0": 16, "v1": 17, "direction": "ceiling", "hiFlags": 0x0002, "loFlags": 0x0004, "prev0": 12, "next0": 15},
    10: {"v0": 3, "v1": 4, "direction": "rwall", "hiFlags": 0x0004, "loFlags": 0x0000, "prev0": 1, "next0": 2},
    11: {"v0": 6, "v1": 18, "direction": "rwall", "hiFlags": 0x0004, "loFlags": 0x0400, "prev0": 3, "next0": -1},
    12: {"v0": 14, "v1": 16, "direction": "rwall", "hiFlags": 0x0004, "loFlags": 0x0004, "prev0": 7, "next0": 9},
    13: {"v0": 19, "v1": 0, "direction": "lwall", "hiFlags": 0x0008, "loFlags": 0x0400, "prev0": -1, "next0": 0},
    14: {"v0": 15, "v1": 2, "direction": "lwall", "hiFlags": 0x0008, "loFlags": 0x0000, "prev0": 8, "next0": 1},
    15: {"v0": 17, "v1": 13, "direction": "lwall", "hiFlags": 0x0008, "loFlags": 0x0004, "prev0": 9, "next0": 7},
}

HYRULE64_SOURCE_POSITION_INDICES = {
    "akaneia_hyrule64_main_floor": [
        8, 9, 14, 15, 21, 22, 23, 24, 28, 30, 41, 42, 43, 44, 45, 46, 47, 48,
        49, 90, 93, 102, 107, 113, 114, 156, 162, 166, 168, 185, 186, 187, 188,
        189, 190, 191,
    ],
    "akaneia_hyrule64_left_slope": [
        9, 10, 26, 27, 29, 30, 88, 89, 104, 105, 108, 109, 110, 111, 124, 125,
        126, 127, 128, 129, 130, 131, 132, 133, 134, 135, 136, 137,
    ],
    "akaneia_hyrule64_lower_platform": [50, 51, 52, 53, 54, 55, 56, 57, 74, 83, 84, 85, 208, 209, 210, 211],
    "akaneia_hyrule64_mid_platform": [58, 59, 60, 61, 62, 63, 64, 65, 75, 76, 81, 82, 212, 213, 214, 215],
    "akaneia_hyrule64_top_platform": [66, 67, 68, 69, 70, 71, 72, 73, 77, 78, 79, 80, 216, 217, 218, 219],
    "akaneia_hyrule64_tent_roof": [33, 34, 35, 36],
    "akaneia_hyrule64_right_walkway": [
        92, 93, 99, 101, 102, 107, 112, 113, 114, 115, 138, 139, 140, 141, 142,
        143, 144, 145, 146, 147, 148, 149, 150, 151, 152, 153, 154, 155, 156,
        157, 158, 159, 160, 161, 162, 163, 164, 165, 166, 167, 168, 169, 170,
        171, 172, 173, 174, 175, 176, 177, 178, 179, 180, 181, 182, 183, 184,
        185, 186, 187, 188,
    ],
}


def _h64_segments(line_ids: tuple[int, ...], *, origin_x: float, origin_y: float) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    for line_id in line_ids:
        line = HYRULE64_COLLISION_LINES[line_id]
        p0 = HYRULE64_COLLISION_VERTICES[int(line["v0"])]
        p1 = HYRULE64_COLLISION_VERTICES[int(line["v1"])]
        segments.append(
            {
                "sourceLineId": line_id,
                "from": [round(p0[0] - origin_x, 4), round(p0[1] - origin_y, 4)],
                "to": [round(p1[0] - origin_x, 4), round(p1[1] - origin_y, 4)],
                "direction": line["direction"],
                "hiFlags": line["hiFlags"],
                "loFlags": line["loFlags"],
                "prev0": line["prev0"],
                "next0": line["next0"],
            }
        )
    return segments


def _component(
    component_id: str,
    name: str,
    *,
    kind: str,
    block: dict[str, Any],
    visual: dict[str, Any],
    collision: dict[str, Any] | None,
    source: dict[str, Any],
    links: tuple[dict[str, Any], ...] = (),
    reusable: bool = True,
    reuse_policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    visual_payload = deepcopy(visual)
    visual_payload.setdefault(
        "sourceTransform",
        {
            key: block.get(key)
            for key in ("x", "y", "width", "height", "rotation")
            if key in block
        },
    )
    payload = {
        "id": component_id,
        "name": name,
        "kind": kind,
        "source": deepcopy(source),
        "block": deepcopy(block),
        "visual": visual_payload,
        "collision": deepcopy(collision) if collision is not None else None,
        "reusable": reusable,
    }
    if reuse_policy:
        payload["reusePolicy"] = deepcopy(reuse_policy)
    if links:
        payload["links"] = deepcopy(list(links))
    return payload


HYRULE64_ASSEMBLY_ONLY_REUSE_POLICY = {
    "mode": "source_stage_only",
    "assetId": "akaneia_hyrule64",
    "reason": (
        "This mesh shares source geometry with neighboring Hyrule Castle pieces "
        "and cannot be transformed independently."
    ),
}


def _generic_wall_definition(
    component_id: str,
    name: str,
    *,
    direction: str,
) -> dict[str, Any]:
    height = 36.0
    if direction == "lwall":
        start, end = [0.0, -height / 2.0], [0.0, height / 2.0]
    else:
        start, end = [0.0, height / 2.0], [0.0, -height / 2.0]
    segment = {
        "from": start,
        "to": end,
        "direction": direction,
        "hiFlags": 0x0008 if direction == "lwall" else 0x0004,
        "loFlags": 0x0000,
        "prev0": -1,
        "next0": -1,
        "prev1": -1,
        "next1": -1,
        "transformDirection": True,
    }
    block = _gameplay_block(
        x=0.0,
        y=0.0,
        width=4.0,
        height=height,
        drop_through=False,
        ledge_grab=False,
        material="basic",
        color="#78858e",
        texture="",
        collision_segments=[segment],
        collision_reference_width=4.0,
        collision_reference_height=height,
    )
    definition = _component(
        component_id,
        name,
        kind="gameplay",
        block=block,
        visual={
            "assetRef": f"authoring/{component_id}",
            "kind": "generated_geometry",
            "role": f"generic {direction} wall",
        },
        collision={
            "shape": "explicit_segments",
            "dropThrough": False,
            "ledgeGrab": False,
            "material": "basic",
            "directions": [direction],
            "segmentCount": 1,
        },
        source={
            "project": "Melee Stage Builder",
            "stage": "Primitives",
            "file": "generated",
        },
    )
    definition["runtimeEditorPicker"] = {
        "family": "generic_wall",
        "name": "Wall",
    }
    return definition


def _gameplay_block(
    *,
    x: float,
    y: float,
    width: float,
    height: float = 3.0,
    rotation: float = 0.0,
    drop_through: bool = False,
    ledge_grab: bool = False,
    material: str = "rock",
    color: str = "#8a846c",
    texture: str = "rainbow_cruise_floor",
    collision_segments: list[dict[str, Any]] | None = None,
    collision_reference_width: float | None = None,
    collision_reference_height: float | None = None,
    collision_reference_rotation: float | None = None,
) -> dict[str, Any]:
    block = {
        "type": "rot_platform",
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "rotation": rotation,
        "dropThrough": drop_through,
        "ledgeGrab": ledge_grab,
        "material": material,
        "color": color,
        "texture": texture,
        "visualHeight": max(height, 4.0),
        "visualAnchor": "center",
    }
    if collision_segments:
        block["collisionSegments"] = deepcopy(collision_segments)
        block["collisionReferenceWidth"] = collision_reference_width or width
        block["collisionReferenceHeight"] = collision_reference_height or height
        block["collisionReferenceRotation"] = (
            collision_reference_rotation if collision_reference_rotation is not None else rotation
        )
    return block


def _gameplay_visual(
    asset_ref: str,
    role: str,
    *,
    model_groups: tuple[dict[str, Any], ...] = (),
    source_position_indices: tuple[int, ...] = (),
) -> dict[str, Any]:
    visual = {
        "assetRef": asset_ref,
        "modelAsset": "akaneia_hyrule64_visuals",
        "kind": "source_mesh_reference" if model_groups else "recreated_surface",
        "role": role,
    }
    if model_groups:
        visual["modelGroups"] = deepcopy(list(model_groups))
    if source_position_indices:
        visual["sourcePositionIndices"] = list(source_position_indices)
    return visual


def _gameplay_collision(
    *,
    shape: str,
    drop_through: bool,
    ledge_grab: bool,
    material: str,
    source_lines: tuple[int, ...] = (),
) -> dict[str, Any]:
    collision = {
        "shape": shape,
        "dropThrough": drop_through,
        "ledgeGrab": ledge_grab,
        "material": material,
    }
    if source_lines:
        collision["sourceLines"] = list(source_lines)
        collision["segmentCount"] = len(source_lines)
    return collision


COMPONENT_DEFINITIONS: dict[str, dict[str, Any]] = {
    "akaneia_hyrule64_main_floor": _component(
        "akaneia_hyrule64_main_floor",
        "Hyrule 64 Main Floor",
        kind="gameplay",
        block=_gameplay_block(
            x=13.17,
            y=-1.6,
            width=120.98,
            height=4,
            drop_through=False,
            ledge_grab=False,
            material="rock",
            color="#85806a",
            collision_segments=_h64_segments((1,), origin_x=13.17, origin_y=-1.6),
        ),
        visual=_gameplay_visual(
            "akaneia/hyrule64/main_floor",
            "main solid floor",
            model_groups=({"descriptor": 2, "dobjs": [1, 8, 9]},),
            source_position_indices=tuple(HYRULE64_SOURCE_POSITION_INDICES["akaneia_hyrule64_main_floor"]),
        ),
        collision=_gameplay_collision(
            shape="explicit_segments",
            drop_through=False,
            ledge_grab=False,
            material="rock",
            source_lines=(1,),
        ),
        source=AKANEIA_HYRULE64_SOURCE,
        reusable=False,
        reuse_policy=HYRULE64_ASSEMBLY_ONLY_REUSE_POLICY,
    ),
    "akaneia_hyrule64_left_slope": _component(
        "akaneia_hyrule64_left_slope",
        "Hyrule 64 Left Slope",
        kind="gameplay",
        block=_gameplay_block(
            x=-69.63,
            y=-17.38,
            width=46.2,
            height=4,
            rotation=0,
            drop_through=False,
            ledge_grab=False,
            material="rock",
            color="#756f5e",
            collision_segments=_h64_segments((8, 14), origin_x=-69.63, origin_y=-17.38),
        ),
        visual=_gameplay_visual(
            "akaneia/hyrule64/left_slope",
            "connected solid slope",
            model_groups=({"descriptor": 2, "dobjs": [5]},),
            source_position_indices=tuple(HYRULE64_SOURCE_POSITION_INDICES["akaneia_hyrule64_left_slope"]),
        ),
        collision=_gameplay_collision(
            shape="explicit_segments",
            drop_through=False,
            ledge_grab=False,
            material="rock",
            source_lines=(8, 14),
        ),
        source=AKANEIA_HYRULE64_SOURCE,
        reusable=False,
        reuse_policy=HYRULE64_ASSEMBLY_ONLY_REUSE_POLICY,
    ),
    "akaneia_hyrule64_tower_lip": _component(
        "akaneia_hyrule64_tower_lip",
        "Hyrule 64 Tower Lip",
        kind="gameplay",
        block=_gameplay_block(
            x=-94.08,
            y=-23.68,
            width=5,
            height=4,
            rotation=0,
            drop_through=False,
            ledge_grab=True,
            material="rock",
            color="#6e725f",
            collision_segments=_h64_segments((0,), origin_x=-94.08, origin_y=-23.68),
        ),
        visual={
            "assetRef": "akaneia/hyrule64/tower_lip",
            "modelAsset": "akaneia_hyrule64_visuals",
            "kind": "recreated_surface",
            "role": "left tower playable lip",
            "sourceMeshLimitation": (
                "The source lip shares DObj 5 with the castle support mesh and "
                "cannot be transformed independently."
            ),
        },
        collision=_gameplay_collision(
            shape="explicit_segments",
            drop_through=False,
            ledge_grab=True,
            material="rock",
            source_lines=(0,),
        ),
        source=AKANEIA_HYRULE64_SOURCE,
        links=(
            {
                "definitionId": "akaneia_hyrule64_left_boundary_wall",
                "relationship": "source_collision_neighbor",
                "sharedSourceVertex": 0,
            },
        ),
        reusable=False,
        reuse_policy=HYRULE64_ASSEMBLY_ONLY_REUSE_POLICY,
    ),
    "akaneia_hyrule64_left_boundary_wall": _component(
        "akaneia_hyrule64_left_boundary_wall",
        "Hyrule 64 Left Boundary Wall",
        kind="gameplay",
        block={
            **_gameplay_block(
                x=-95.75,
                y=-129.865,
                width=2,
                height=211.23,
                rotation=0,
                drop_through=False,
                ledge_grab=False,
                material="rock",
                color="#985b5b",
                texture="",
                collision_segments=_h64_segments((13,), origin_x=-95.75, origin_y=-129.865),
            ),
            "renderInGame": False,
        },
        visual={
            "assetRef": "akaneia/hyrule64/left_boundary_wall",
            "modelAsset": "akaneia_hyrule64_visuals",
            "kind": "collision_boundary",
            "role": "offscreen left boundary wall",
            "sourceMeshLimitation": (
                "Source line 13 is an offscreen gameplay boundary without an "
                "independently transformable visible mesh."
            ),
        },
        collision=_gameplay_collision(
            shape="explicit_segments",
            drop_through=False,
            ledge_grab=False,
            material="rock",
            source_lines=(13,),
        ),
        source=AKANEIA_HYRULE64_SOURCE,
        links=(
            {
                "definitionId": "akaneia_hyrule64_tower_lip",
                "relationship": "source_collision_neighbor",
                "sharedSourceVertex": 0,
            },
        ),
        reusable=False,
        reuse_policy=HYRULE64_ASSEMBLY_ONLY_REUSE_POLICY,
    ),
    "akaneia_hyrule64_right_walkway": _component(
        "akaneia_hyrule64_right_walkway",
        "Hyrule 64 Right Walkway",
        kind="gameplay",
        block=_gameplay_block(
            x=111.81,
            y=-29.11,
            width=76.72,
            height=4,
            drop_through=False,
            ledge_grab=True,
            material="rock",
            color="#777160",
            collision_segments=_h64_segments((10, 2, 3, 11), origin_x=111.81, origin_y=-29.11),
        ),
        visual=_gameplay_visual(
            "akaneia/hyrule64/right_walkway",
            "right connected solid floor",
            model_groups=({"descriptor": 2, "dobjs": [6, 7]},),
            source_position_indices=tuple(HYRULE64_SOURCE_POSITION_INDICES["akaneia_hyrule64_right_walkway"]),
        ),
        collision=_gameplay_collision(
            shape="explicit_segments",
            drop_through=False,
            ledge_grab=True,
            material="rock",
            source_lines=(10, 2, 3, 11),
        ),
        source=AKANEIA_HYRULE64_SOURCE,
        reusable=False,
        reuse_policy=HYRULE64_ASSEMBLY_ONLY_REUSE_POLICY,
    ),
    "akaneia_hyrule64_castle_backdrop": _component(
        "akaneia_hyrule64_castle_backdrop",
        "Hyrule 64 Castle Backdrop",
        kind="decorative",
        block={
            "type": "akaneia_hyrule64_castle_backdrop",
            "x": 0,
            "y": 40,
            "width": 220,
            "height": 70,
            "rotation": 0,
            "color": "#465a55",
            "dropThrough": False,
            "ledgeGrab": False,
            "material": "basic",
            "collision": False,
            "visualOnly": True,
            "renderInGame": False,
            "visualZ": -8,
        },
        visual={
            "assetRef": "akaneia/hyrule64/castle_backdrop",
            "modelAsset": "akaneia_hyrule64_visuals",
            "kind": "source_mesh_reference",
            "role": "background only",
            "modelGroups": [
                {"descriptor": 2, "dobjs": [0, 3, 4, 5, 6, 7, 10]},
            ],
        },
        collision=None,
        source=AKANEIA_HYRULE64_SOURCE,
        reusable=False,
        reuse_policy=HYRULE64_ASSEMBLY_ONLY_REUSE_POLICY,
    ),
    "generic_left_wall": _generic_wall_definition(
        "generic_left_wall",
        "Left Wall",
        direction="lwall",
    ),
    "generic_right_wall": _generic_wall_definition(
        "generic_right_wall",
        "Right Wall",
        direction="rwall",
    ),
}

# Neutral bases use the same locked visual/collision component contract as the
# imported Hyrule pieces, but their surface material and traction remain
# authorable across every collision segment in the prefab.
COMPONENT_DEFINITIONS.update(neutral_base_component_definitions())
NEUTRAL_PLATFORM_COMPONENT_DEFINITIONS = neutral_platform_component_definitions()
NEUTRAL_PLATFORM_COMPONENT_IDS = frozenset(NEUTRAL_PLATFORM_COMPONENT_DEFINITIONS)
COMPONENT_DEFINITIONS.update(NEUTRAL_PLATFORM_COMPONENT_DEFINITIONS)


_BUILTIN_COMPONENT_IDS = frozenset(COMPONENT_DEFINITIONS)


def _load_source_component_definitions() -> dict[str, dict[str, Any]]:
    definitions: dict[str, dict[str, Any]] = {}
    if not COMPONENT_MANIFEST_DIR.is_dir():
        return definitions
    for manifest_path in sorted(COMPONENT_MANIFEST_DIR.glob("*_manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Could not load component manifest {manifest_path}: {exc}") from exc
        if manifest.get("schema") != SOURCE_COMPONENT_MANIFEST_SCHEMA:
            continue
        raw_definitions = manifest.get("definitions")
        if not isinstance(raw_definitions, list):
            raise ValueError(f"Source component manifest has no definitions: {manifest_path}")
        for raw_definition in raw_definitions:
            if not isinstance(raw_definition, dict):
                raise ValueError(f"Invalid component definition in {manifest_path}")
            definition_id = str(raw_definition.get("id") or "")
            if not definition_id:
                raise ValueError(f"Unnamed component definition in {manifest_path}")
            if definition_id in _BUILTIN_COMPONENT_IDS or definition_id in definitions:
                raise ValueError(f"Duplicate component definition {definition_id!r}")
            definition = deepcopy(raw_definition)
            if "reusable" not in definition:
                source_asset = str(
                    manifest.get("opaque_fallback_id")
                    or manifest.get("stage_id")
                    or definition.get("source", {}).get("opaqueFallbackId")
                    or ""
                )
                definition["reusable"] = False
                definition["reusePolicy"] = {
                    "mode": "source_stage_only",
                    "assetId": source_asset,
                    "reason": (
                        "This source-stage decomposition reconstructs its original stage; "
                        "it has not been curated as an independently portable component."
                    ),
                }
            definitions[definition_id] = definition
    if "dream_land_terrain" in definitions:
        definitions["dream_land_terrain"]["visual"]["sourceDObjs"] += json.loads(TERRAIN_SCENERY.read_text())
    return definitions


def reload_source_component_definitions() -> None:
    validated = _load_source_component_definitions()
    COMPONENT_DEFINITIONS.update(validated)


reload_source_component_definitions()


def _solid_surface_definition() -> dict[str, Any]:
    """One exact box, shared by the generated mesh and explicit collision."""
    corners = [(-26.0, 4.0), (26.0, 4.0), (26.0, -4.0), (-26.0, -4.0)]
    directions = [("floor", 1), ("rwall", 4), ("ceiling", 2), ("lwall", 8)]
    segments = [
        {
            "from": list(corners[index]),
            "to": list(corners[(index + 1) % 4]),
            "direction": direction,
            "hiFlags": flag,
            "loFlags": 0x0200 if index == 0 else 0,
            "prev0": (index - 1) % 4,
            "next0": (index + 1) % 4,
            "transformDirection": True,
        }
        for index, (direction, flag) in enumerate(directions)
    ]
    definition = _component(
        "primitive_solid", "Solid Surface", kind="gameplay",
        block=_gameplay_block(
            x=0.0, y=0.0, width=52.0, height=8.0,
            drop_through=False, ledge_grab=True, material="basic",
            color="#7f8994", texture="", collision_segments=segments,
            collision_reference_width=52.0, collision_reference_height=8.0,
        ),
        visual={"kind": "generated_box", "assetRef": "generated/box",
                "role": "solid surface"},
        collision={"shape": "explicit_segments", "segmentCount": 4},
        source={"project": "Melee Stage Builder", "stage": "Primitives", "file": "generated"},
    )
    definition["block"].pop("visualHeight")
    return definition


@lru_cache(maxsize=8)
def _native_base_snapshot_selectors(definition_id: str, source_path: str, mtime_ns: int):
    """Decode only the exact native roots already owned by a base prefab."""
    import dat_parser
    import stage_patcher
    from hyrule64_visuals import decode_source_stage_visual_inventory
    from source_stage_importer import _source_dobj_reference

    definition = COMPONENT_DEFINITIONS[definition_id]
    dat = dat_parser.DatFile(source_path)
    owned = set()

    def visit(offset, *, children=False, siblings=False, excluded=()):
        if not offset or offset in owned:
            return
        if offset >= dat.data_block_size:
            raise ValueError(f"Native base root 0x{offset:X} is outside its archive")
        if offset not in excluded:
            owned.add(offset)
            if children:
                visit(dat.u32(offset + 8), children=True, siblings=True, excluded=excluded)
        if siblings:
            visit(dat.u32(offset + 12), children=True, siblings=True, excluded=excluded)

    for root in stage_patcher._neutral_base_source_root_specs(definition):
        visit(int(root["offset"]), children=bool(root.get("children")),
              siblings=bool(root.get("siblings")), excluded=root.get("exclude", ()))
    inventory = decode_source_stage_visual_inventory(source_path)
    groups = [group for group in inventory["visual_groups"]
              if int(group["jobj_offset"], 16) in owned]
    if not groups:
        raise ValueError("native base snapshot owns no rendered geometry")
    unsupported = [int(group["pobj_offset"], 16) for group in groups
                   if not group["runtime_static_supported"]]
    if unsupported:
        from native_base_snapshot import bake_shared_joint_meshes

        baked, report = bake_shared_joint_meshes(Path(source_path), unsupported)
        digest = hashlib.sha1(baked).hexdigest()
        cache = Path(__file__).resolve().parents[1] / ".runtime/stage-builder/native-base-snapshots"
        cache.mkdir(parents=True, exist_ok=True)
        baked_path = cache / f"{definition_id}-{digest}.dat"
        if not baked_path.exists():
            baked_path.write_bytes(baked)
        baked_path.with_suffix(".json").write_text(json.dumps(report, indent=2) + "\n")
        source_path = str(baked_path)
        inventory = decode_source_stage_visual_inventory(source_path)
        groups = [group for group in inventory["visual_groups"]
                  if int(group["jobj_offset"], 16) in owned]
        if any(not group["runtime_static_supported"] for group in groups):
            raise ValueError("native base still has unsupported geometry after baking")
    return [_source_dobj_reference(group) for group in groups], source_path


def runtime_editor_native_base_snapshot(definition_id: str) -> dict[str, Any]:
    """Build a static, portable snapshot without changing authored native bases."""
    definition = deepcopy(COMPONENT_DEFINITIONS[definition_id])
    if definition.get("visual", {}).get("kind") != "native_base_prefab":
        raise ValueError(f"{definition_id!r} is not a native base")
    raw_dir = Path(os.environ.get("MELEE_STAGE_BUILDER_RAW_DIR") or
                   Path(__file__).resolve().parents[1] / ".runtime/stage-builder/raw")
    source_path = raw_dir / definition["source"]["file"]
    if not source_path.is_file():
        raise ValueError("native base snapshot requires its prepared retail DAT")
    selectors, snapshot_path = deepcopy(_native_base_snapshot_selectors(
        definition_id, str(source_path), source_path.stat().st_mtime_ns
    ))
    definition["source"]["sourceDat"] = snapshot_path
    definition["source"]["method"] = "curated_native_base_static_snapshot"
    definition["visual"]["kind"] = "source_mesh_reference"
    definition["visual"]["sourceDObjs"] = selectors
    definition["block"]["type"] = "rot_platform"
    definition.pop("legacyTransform", None)
    definition["crossHostDolphinProof"] = {
        "state": "needs_playtest", "required": True,
        "policy": "curated_native_base_roots_static_snapshot",
        "reason": "Complete owned native geometry is retained at its bind pose; scene animation is frozen.",
        "artifacts": [],
    }
    errors = component_runtime_visual_errors(definition)
    if errors:
        raise ValueError("; ".join(errors))
    return definition


def _runtime_editor_definition(definition_id: str) -> dict[str, Any] | None:
    # The web catalog already adds this primitive itself; do not duplicate it
    # in the public component_definitions inventory.
    if definition_id == "primitive_solid":
        return _solid_surface_definition()
    return COMPONENT_DEFINITIONS.get(definition_id)


def runtime_editor_component_category(block: dict[str, Any]) -> str:
    component = block.get("component") or {}
    if component.get("kind") == "actor":
        return "hazards"
    visual = component.get("visual") or {}
    collision = component.get("collision") or {}
    if visual.get("kind") == "native_base_prefab" or (
        isinstance(collision, dict) and collision.get("role") == "complete playable base"
    ):
        return "bases"
    directions = {segment.get("direction") for segment in block.get("collisionSegments", [])}
    if directions and directions <= {"lwall", "rwall"}:
        return "walls"
    return "platforms"


def runtime_editor_palette_catalog(*, include_native_bases: bool = True) -> dict[str, Any]:
    """Inventory statically portable prototypes without claiming playtest proof.

    The pieces are the same for every stage, so the inventory is made once for
    a set of source archives and shared. Treat it as read-only.
    """
    raw_dir = Path(os.environ.get("MELEE_STAGE_BUILDER_RAW_DIR") or
                   Path(__file__).resolve().parents[1] / ".runtime/stage-builder/raw")
    archives = {path for definition in COMPONENT_DEFINITIONS.values()
                if (path := _definition_source_dat_path(definition))}
    if include_native_bases:
        archives.update(raw_dir / definition["source"]["file"] for definition in COMPONENT_DEFINITIONS.values()
                        if definition.get("visual", {}).get("kind") == "native_base_prefab")
    return _palette_catalog(include_native_bases, str(raw_dir), tuple(
        (str(path), path.stat().st_mtime_ns if path.is_file() else None) for path in sorted(archives)))


@lru_cache(maxsize=4)
def _palette_catalog(include_native_bases: bool, _raw_dir: str, _archives: tuple) -> dict[str, Any]:
    import stage_patcher

    entries = []
    definitions = {"primitive_solid": _solid_surface_definition(), **COMPONENT_DEFINITIONS}
    for definition_id, definition in definitions.items():
        if not definition.get("reusable", True):
            continue
        snapshot_error = None
        if include_native_bases and definition.get("visual", {}).get("kind") == "native_base_prefab":
            try:
                definition = runtime_editor_native_base_snapshot(definition_id)
            except ValueError as exc:
                snapshot_error = str(exc)
        errors = component_runtime_visual_errors(definition)
        if snapshot_error:
            errors.append(snapshot_error)
        if (definition.get("reusePolicy") or {}).get("mode") == "source_stage_only":
            errors.append("source-stage-only partition is not a portable prototype")
        visual_kind = definition.get("visual", {}).get("kind")
        actor = definition.get("kind") == "actor"
        if definition.get("kind") not in ("gameplay", "actor"):
            errors.append("runtime clone API requires a gameplay component or actor")
        if visual_kind == "native_base_prefab" and not snapshot_error:
            errors.append("host-bound native base; use the authored base's runtime picker entry")
        block = _compile_component_instance({"definitionId": definition_id}, index=0, definition=definition)
        vertices = lines = 0
        if not errors:
            collision = stage_patcher.generate_collision(
                {"blocks": [block]}, include_component_ownership=True
            )
            vertices, lines = len(collision["vertices"]), len(collision["lines"])
            if block.get("collisionSegments"):
                try:
                    owned = collision.get("component_line_ids", {}).get(0)
                    if owned is None:
                        owned = stage_patcher.collision_line_ids_for_explicit_segments(collision, block)
                except ValueError as exc:
                    errors.append(str(exc))
                else:
                    if len(owned) != lines:
                        errors.append("collision contains duplicate/unowned lines; not an isolated clone prototype")
            if not lines and not actor:
                errors.append("prototype has no collision")
        proof = deepcopy(definition.get("crossHostDolphinProof") or {
            "state": "generated" if visual_kind in {"generated_box", "generated_geometry"} else "native",
        })
        entries.append({
            "definition_id": definition_id,
            "name": definition["name"],
            "category": runtime_editor_component_category(block),
            "available": not errors,
            "extension": definition.get("runtimeEditorCatalogExtension") is True,
            "reasons": errors,
            "proof": proof,
            "vertices": vertices,
            "lines": lines,
            "source_dat": str(_definition_source_dat_path(definition) or ""),
        })
    return {
        "schema": "melee.runtime_editor_catalog/v1",
        "selection": "all",
        "entries": entries,
        "available_count": sum(entry["available"] for entry in entries),
        "unavailable_count": sum(not entry["available"] for entry in entries),
        "source_stage_only_excluded": sorted(
            key for key, definition in definitions.items() if not definition.get("reusable", True)
        ),
        "runtime_proof": "compile-only; archive load, memory, visuals and contact require Dolphin proof",
    }


def component_definitions() -> dict[str, dict[str, Any]]:
    definitions = deepcopy(COMPONENT_DEFINITIONS)
    for definition in definitions.values():
        if definition.get("kind") == "gameplay":
            definition.setdefault("surfaceEditable", True)
    return definitions


def _definition_source_dat_path(definition: dict[str, Any]) -> Path | None:
    source = definition.get("source")
    if not isinstance(source, dict):
        return None
    from stage_actor_assets import ensure_derived_actor_source
    ensure_derived_actor_source(source)
    raw_path = source.get("sourceDat")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    return path.resolve()


def component_runtime_visual_errors(
    definition: dict[str, Any],
    *,
    imported_asset_id: str = "",
) -> list[str]:
    """Return runtime-visual contract failures for one component definition."""

    errors: list[str] = []
    policy = definition.get("reusePolicy")
    if isinstance(policy, dict) and policy.get("mode") == "source_stage_only":
        required_asset = str(policy.get("assetId") or "")
        if imported_asset_id != required_asset:
            errors.append(
                f"is only supported inside the {required_asset or 'source-stage'} template"
            )
        return errors

    visual = definition.get("visual")
    if not isinstance(visual, dict) or visual.get("kind") != "source_mesh_reference":
        return errors

    source_dobjs = visual.get("sourceDObjs")
    if not isinstance(source_dobjs, list) or not source_dobjs:
        errors.append("declares a source mesh but has no portable sourceDObjs")
        return errors

    source_dat = _definition_source_dat_path(definition)
    if source_dat is None or not source_dat.is_file():
        errors.append("declares portable sourceDObjs but has no readable source DAT")

    source_transform = visual.get("sourceTransform")
    if not isinstance(source_transform, dict):
        errors.append("has no sourceTransform for its portable source mesh")
    else:
        try:
            width = float(source_transform.get("width", 0) or 0)
            height = float(source_transform.get("height", 0) or 0)
        except (TypeError, ValueError):
            width = height = 0.0
        if width <= 0 or height <= 0:
            errors.append("has a non-positive portable source-mesh transform")

    for index, selector in enumerate(source_dobjs):
        if not isinstance(selector, dict):
            errors.append(f"has a non-object sourceDObjs[{index}] selector")
            continue
        missing = [
            field
            for field in ("descriptor", "dobjIndex", "pobjOffset", "vdlOffset")
            if selector.get(field) is None
        ]
        if missing:
            errors.append(
                f"has an incomplete sourceDObjs[{index}] selector ({', '.join(missing)})"
            )
            continue
        ownership_error = source_mesh_selector_ownership_error(selector, source_transform)
        if ownership_error:
            errors.append(f"sourceDObjs[{index}] {ownership_error}")
    return errors


def component_definition(component_id: str) -> dict[str, Any] | None:
    definition = _runtime_editor_definition(component_id)
    if definition is None:
        return None
    result = deepcopy(definition)
    if result.get("kind") == "gameplay":
        result.setdefault("surfaceEditable", True)
    return result


def _instance_definition_id(instance: dict[str, Any]) -> str:
    raw = (
        instance.get("definitionId")
        or instance.get("componentId")
        or instance.get("component")
        or instance.get("type")
        or ""
    )
    return str(raw)


def _component_instance_id(instance: dict[str, Any], definition_id: str, index: int) -> str:
    raw = instance.get("id") or instance.get("instanceId")
    if raw:
        return str(raw)
    return f"{definition_id}:{index}"


def _runtime_collision_metadata(definition: dict[str, Any]) -> dict[str, Any] | bool:
    collision = definition.get("collision")
    if not isinstance(collision, dict):
        return False
    visual = definition.get("visual") if isinstance(definition.get("visual"), dict) else {}
    payload = deepcopy(collision)
    payload.setdefault("enabled", True)
    payload.setdefault("role", visual.get("role") or payload.get("shape") or "collision")
    return payload


def _surface_editable(definition: dict[str, Any]) -> bool:
    return (
        definition.get("kind") == "gameplay"
        and definition.get("surfaceEditable") is not False
    )


def _component_metadata(
    definition: dict[str, Any],
    *,
    instance_id: str,
) -> dict[str, Any]:
    metadata = {
        "schema": LOCKED_COMPONENT_INSTANCE_SCHEMA,
        "id": instance_id,
        "definitionId": definition["id"],
        "name": definition["name"],
        "kind": definition["kind"],
        "locked": definition["kind"] == "gameplay",
        "lockedVisualCollision": definition["kind"] == "gameplay",
        # Definitions are read-only. A stage holds many instances of a piece and
        # these selectors are by far its largest part, so instances share them.
        "source": definition["source"],
        "visual": definition["visual"],
        "collision": _runtime_collision_metadata(definition),
        "reusable": definition.get("reusable", True),
    }
    if _surface_editable(definition):
        metadata["surfaceEditable"] = True
    if definition.get("links"):
        metadata["links"] = deepcopy(definition["links"])
    if definition.get("reusePolicy"):
        metadata["reusePolicy"] = deepcopy(definition["reusePolicy"])
    return metadata


def _compile_component_instance(
    instance: dict[str, Any], *, index: int, definition: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(instance, dict):
        raise ValueError(f"components[{index}] must be an object")
    definition_id = _instance_definition_id(instance)
    definition = definition or _runtime_editor_definition(definition_id)
    if definition is None:
        raise ValueError(f"Unknown component definition: {definition_id!r}")
    if definition["kind"] not in ("gameplay", "decorative", "actor"):
        raise ValueError(f"Unsupported component kind for {definition_id!r}: {definition['kind']!r}")
    if not isinstance(definition.get("visual"), dict):
        raise ValueError(f"Component {definition_id!r} must define visual metadata")
    if definition["kind"] == "gameplay" and not isinstance(definition.get("collision"), dict):
        raise ValueError(f"Gameplay component {definition_id!r} must define both visual and collision")

    block = deepcopy(definition["block"])
    transform = instance.get("transform") if isinstance(instance.get("transform"), dict) else instance
    for key in ("x", "y", "width", "height", "rotation"):
        if key in transform:
            block[key] = transform[key]
    for key in ("slot", "motion"):
        if key in instance:
            block[key] = deepcopy(instance[key])
    if instance.get("shape") is not None:
        block["shape"] = normalize_shape(instance["shape"])
    if "collisionKinds" in instance:
        block["collisionKinds"] = normalize_collision_kinds(instance["collisionKinds"])
    if _surface_editable(definition):
        surface = instance.get("surface") if isinstance(instance.get("surface"), dict) else instance
        surface_overrides: dict[str, bool] = {}
        for key in ("material", "traction", "dropThrough", "ledgeGrab", "techable"):
            if key in surface:
                block[key] = deepcopy(surface[key])
                if (
                    key in ("dropThrough", "ledgeGrab")
                    and bool(surface[key]) != bool(definition["block"].get(key, False))
                ):
                    surface_overrides[key] = True
        if surface_overrides:
            block["_surfaceOverrides"] = surface_overrides
    block["component"] = _component_metadata(
        definition,
        instance_id=_component_instance_id(instance, definition_id, index),
    )
    if isinstance(block["component"].get("collision"), dict):
        for key in ("material", "dropThrough", "ledgeGrab", "techable"):
            if key in block:
                block["component"]["collision"][key] = deepcopy(block[key])
    block["name"] = definition["name"]
    if definition["kind"] in ("decorative", "actor"):
        block["collision"] = False
        block["visualOnly"] = True
    return block


def _compile_component_block(block: dict[str, Any], *, index: int) -> dict[str, Any]:
    component = block.get("component")
    definition_id = ""
    instance_id = ""
    if isinstance(component, dict):
        definition_id = str(component.get("definitionId") or component.get("componentId") or "")
        instance_id = str(component.get("id") or component.get("instanceId") or "")
    block_type = str(block.get("type") or "")
    if (
        not definition_id
        and block_type in COMPONENT_DEFINITIONS
        and block_type not in NEUTRAL_PLATFORM_COMPONENT_IDS
    ):
        definition_id = block_type
    if _runtime_editor_definition(definition_id) is None:
        return deepcopy(block)
    definition = _runtime_editor_definition(definition_id)

    legacy_transform = definition.get("legacyTransform")
    is_legacy_neutral_base = False
    if isinstance(legacy_transform, dict):
        is_legacy_neutral_base = all(
            abs(float(block.get(key, legacy_transform[key])) - float(legacy_transform[key])) <= 0.02
            for key in ("x", "y", "width", "height")
        ) and abs(float(block.get("rotation", 0) or 0)) <= 0.02

    transform_source = definition["block"] if is_legacy_neutral_base else block

    instance = {
        "id": instance_id or block.get("id") or f"{definition_id}:{index}",
        "definitionId": definition_id,
        "x": transform_source.get("x"),
        "y": transform_source.get("y"),
        "width": transform_source.get("width"),
        "height": transform_source.get("height"),
        "rotation": transform_source.get("rotation", 0),
    }
    for key in ("slot", "motion", "shape", "collisionKinds"):
        if key in block:
            instance[key] = deepcopy(block[key])
    if _surface_editable(definition):
        legacy_materials = {
            "battlefield_base": "basic",
            "dream_land_base": "basic",
            "yoshis_story_base": "basic",
            "final_destination_base": "metal",
            "fountain_base": "basic",
        }
        material = block.get("material")
        if is_legacy_neutral_base and material == legacy_materials.get(definition_id):
            material = "native"
        instance["surface"] = {}
        if material is not None:
            instance["surface"]["material"] = deepcopy(material)
        for key in ("traction", "dropThrough", "ledgeGrab", "techable"):
            if key in block:
                instance["surface"][key] = deepcopy(block[key])
    compiled = _compile_component_instance(
        instance, index=index,
        definition=(runtime_editor_native_base_snapshot(definition_id)
                    if block.get("_runtimeEditorNativeBase") else None),
    )
    if compiled is not None:
        # Keep explicit invalid authoring states visible to the validator.
        # Silently replacing `collision: false` with the locked definition's
        # collision contract would let malformed gameplay components compile.
        for key in ("collision", "visualOnly"):
            if key in block:
                compiled[key] = deepcopy(block[key])
        for key in (
            "_runtimeEditorNativeBase",
            "_runtimeEditorPalette",
            "_runtimeEditorPaletteDefinitionId",
            "_runtimeEditorPaletteFamily",
            "_runtimeEditorPaletteName",
            "_runtimeEditorCatalog",
        ):
            if key in block:
                compiled[key] = deepcopy(block[key])
        palette_name = str(block.get("_runtimeEditorPaletteName") or "").strip()
        if palette_name:
            compiled["name"] = palette_name
            if isinstance(compiled.get("component"), dict):
                compiled["component"]["name"] = palette_name
    if compiled is not None and is_legacy_neutral_base:
        compiled["_legacyNeutralBaseUpgraded"] = definition_id
    return compiled if compiled is not None else deepcopy(block)


def _is_legacy_yoshi_slope(block: object) -> bool:
    if not isinstance(block, dict) or block.get("type") != "rot_platform":
        return False
    x = float(block.get("x", 0) or 0)
    expected_rotation = 11.77 if x < 0 else -11.77
    # Old editor saves can drift by a few hundredths while serializing or
    # nudging these helper slopes. They still belong to the legacy fake base.
    position_tolerance = 0.1
    return (
        abs(abs(x) - 68.0) <= position_tolerance
        and abs(float(block.get("y", 0) or 0) + 2.5) <= position_tolerance
        and abs(float(block.get("width", 0) or 0) - 24.52) <= 0.02
        and abs(float(block.get("height", 0) or 0) - 3.0) <= 0.02
        and abs(float(block.get("rotation", 0) or 0) - expected_rotation) <= 0.02
    )


def normalize_stage_components(stage_data: dict[str, Any]) -> dict[str, Any]:
    """Compile stage-level component instances into builder-compatible blocks."""
    normalized = deepcopy(stage_data)
    # Validate primitive blocks too; component-backed blocks are validated again
    # when converted, so repeated normalizations retain exactly the same shape.
    for raw in normalized.get("blocks", []) if isinstance(normalized.get("blocks", []), list) else []:
        if isinstance(raw, dict) and raw.get("shape") is not None:
            raw["shape"] = normalize_shape(raw["shape"])
        if isinstance(raw, dict) and "collisionKinds" in raw:
            raw["collisionKinds"] = normalize_collision_kinds(raw["collisionKinds"])
    components = normalized.get("components")
    raw_blocks = normalized.get("blocks", [])
    # Some saved stages carry an empty component list alongside their canonical
    # blocks. Only a non-empty list is authoritative; treating [] as such makes
    # a second normalization pass discard every component-backed block.
    has_components = isinstance(components, list) and bool(components)
    blocks: list[dict[str, Any]] = []

    if has_components:
        for index, instance in enumerate(components):
            compiled = _compile_component_instance(instance, index=index)
            if compiled is not None:
                blocks.append(compiled)

    if isinstance(raw_blocks, list):
        for index, block in enumerate(raw_blocks):
            if not isinstance(block, dict):
                blocks.append(block)
                continue
            if has_components and isinstance(block.get("component"), dict):
                continue
            blocks.append(_compile_component_block(block, index=index))

    runtime_editor = normalized.get("runtimeEditor")
    palette = (
        runtime_editor.get("palette")
        if isinstance(runtime_editor, dict)
        else None
    )
    full_catalog = palette == "all"
    palette_extensions = (
        runtime_editor.get("paletteExtensions", [])
        if isinstance(runtime_editor, dict)
        else []
    )
    if not isinstance(palette_extensions, list) or any(
        not isinstance(item, str) or not item for item in palette_extensions
    ):
        raise ValueError("runtimeEditor.paletteExtensions must be a component ID list")
    if palette_extensions and not full_catalog:
        raise ValueError("runtimeEditor.paletteExtensions requires palette='all'")
    if full_catalog:
        catalog = runtime_editor_palette_catalog(
            include_native_bases=runtime_editor.get("nativeBaseSnapshots", True) is True
        )
        normalized["_runtimeEditorCatalog"] = catalog
        # Keep legacy prototypes for old documents while every reviewed portable
        # extension is included by default. The reviewed registry remains the
        # Add Piece gate in both editors; embedding is not proof or approval.
        reviewed_path = Path(__file__).resolve().parent / "components/library-reviewed.json"
        reviewed = json.loads(reviewed_path.read_text(encoding="utf-8"))
        reviewed_ids = {
            entry["prototype_id"] for entry in reviewed.get("pieces", [])
            if isinstance(entry, dict) and entry.get("offered") is True
        }
        palette = [entry["definition_id"] for entry in catalog["entries"]
                   if entry["available"] and not entry["extension"]]
        # Append in release order: later approvals must not move an existing
        # dormant prototype, since its authored geometry is save identity data.
        extension_order = ("yoshis_story_randall", "beyond_melee_smashville_moving_platform",
                           "dream_land_whispy", "akaneia_hyrule64_tornado")
        approved_extensions = [entry["definition_id"] for entry in catalog["entries"]
                               if entry["available"] and entry["extension"]
                               and entry["definition_id"] in reviewed_ids]
        palette.extend(sorted(approved_extensions, key=lambda definition_id: (
            extension_order.index(definition_id) if definition_id in extension_order else len(extension_order),
            definition_id,
        )))
        entries_by_id = {entry["definition_id"]: entry for entry in catalog["entries"]}
        for definition_id in palette_extensions:
            entry = entries_by_id.get(definition_id)
            if entry is None or not entry["extension"]:
                raise ValueError(f"Unknown runtime editor catalog extension: {definition_id!r}")
            if not entry["available"]:
                raise ValueError(f"Unavailable runtime editor catalog extension: {definition_id!r}")
            if definition_id not in palette:
                palette.append(definition_id)
    elif palette is not None and not isinstance(palette, list):
        raise ValueError("runtimeEditor.palette must be a component ID list or 'all'")
    if isinstance(palette, list):
        existing_palette_families = {
            str(
                block.get("_runtimeEditorPaletteFamily")
                or block.get("_runtimeEditorPaletteDefinitionId")
                or ""
            )
            for block in blocks
            if isinstance(block, dict) and block.get("_runtimeEditorPalette") is True
        }
        catalog_x = max(
            [1000.0] + [float(block.get("x", 0)) + abs(float(block.get("width", 0)))
                        for block in blocks if isinstance(block, dict)]
        )
        catalog_entries = {entry["definition_id"]: entry for entry in catalog["entries"]} if full_catalog else {}
        for palette_index, definition_id in enumerate(palette):
            definition_id = str(definition_id or "")
            if not definition_id:
                continue
            definition = _runtime_editor_definition(definition_id)
            if definition is None:
                raise ValueError(
                    f"Unknown runtime editor palette component: {definition_id!r}"
                )
            if definition.get("kind") not in ("gameplay", "actor") or not definition.get(
                "reusable", True
            ):
                raise ValueError(
                    "Runtime editor palette components must be reusable gameplay or actor "
                    f"components: {definition_id!r}"
                )
            picker = definition.get("runtimeEditorPicker")
            picker_family = definition_id
            picker_name = str(definition.get("name") or definition_id)
            if isinstance(picker, dict) and not full_catalog:
                picker_family = str(picker.get("family") or definition_id)
                picker_name = str(picker.get("name") or picker_name)
            if picker_family in existing_palette_families:
                continue
            native_snapshot = (full_catalog and runtime_editor.get("nativeBaseSnapshots", True) is True
                               and definition.get("visual", {}).get("kind") == "native_base_prefab")
            if native_snapshot:
                definition = runtime_editor_native_base_snapshot(definition_id)
            if full_catalog:
                # Disjoint source islands prevent wide components from sharing
                # collision vertices with adjacent prototypes or authored parts.
                catalog_x += float(definition["block"]["width"]) / 2 + 32
            compiled = _compile_component_instance(
                {
                    "id": f"__editor_palette__{definition_id}",
                    "definitionId": definition_id,
                    # Give every dormant prototype unique authored geometry so
                    # collision normalization cannot merge it with a visible
                    # stage component. The runtime hides these source joints.
                    "transform": {
                        "x": catalog_x if full_catalog else 1000.0 + palette_index * 100.0,
                        "y": -1000.0,
                    },
                },
                index=len(blocks) + palette_index, definition=definition,
            )
            if compiled is None:
                continue
            if native_snapshot:
                compiled["_runtimeEditorNativeBase"] = True
            compiled["_runtimeEditorPalette"] = True
            compiled["_runtimeEditorPaletteDefinitionId"] = definition_id
            compiled["_runtimeEditorPaletteFamily"] = picker_family
            compiled["_runtimeEditorPaletteName"] = picker_name
            if full_catalog:
                entry = catalog_entries[definition_id]
                compiled["_runtimeEditorCatalog"] = {
                    "category": entry["category"], "proof": entry["proof"]["state"],
                }
                catalog_x += float(definition["block"]["width"]) / 2 + 32
            compiled["name"] = picker_name
            if isinstance(compiled.get("component"), dict):
                compiled["component"]["name"] = picker_name
            blocks.append(compiled)
            existing_palette_families.add(picker_family)

    upgraded_yoshi_base = any(
        isinstance(block, dict)
        and block.get("_legacyNeutralBaseUpgraded") == "yoshis_story_base"
        for block in blocks
    )
    if upgraded_yoshi_base:
        blocks = [block for block in blocks if not _is_legacy_yoshi_slope(block)]
    for block in blocks:
        if isinstance(block, dict):
            block.pop("_legacyNeutralBaseUpgraded", None)

    normalized["blocks"] = blocks
    neutral_base_stages = {
        stage_id
        for block in blocks
        if isinstance(block, dict)
        if (stage_id := neutral_base_stage_for_type(block.get("type"))) is not None
    }
    current_base_stage = str(normalized.get("baseStage") or "")
    supported_neutral_hosts = set(NEUTRAL_BASE_STAGE_BY_TYPE.values()) | {"fountain"}
    if (
        not isinstance(normalized.get("environment"), dict)
        and
        len(neutral_base_stages) == 1
        and (not current_base_stage or current_base_stage in supported_neutral_hosts)
    ):
        # A neutral base prefab owns the host DAT that supplies its exact native
        # model. Other neutral-stage platforms are already portable exact-mesh
        # components, so keeping a stale host here only creates visual drift.
        normalized["baseStage"] = next(iter(neutral_base_stages))
    return normalized


def locked_component_block_validation_errors(stage_data: dict[str, Any]) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    imported = stage_data.get("importedStage")
    imported_asset_id = (
        str(imported.get("assetId") or imported.get("id") or "")
        if isinstance(imported, dict)
        else ""
    )
    for index, block in enumerate(stage_data.get("blocks", [])):
        if not isinstance(block, dict):
            continue
        component = block.get("component")
        block_type = str(block.get("type") or "")
        if component is None and (
            block_type not in COMPONENT_DEFINITIONS
            or block_type in NEUTRAL_PLATFORM_COMPONENT_IDS
        ):
            continue
        if not isinstance(component, dict):
            errors.append(
                {
                    "code": "invalid_locked_component",
                    "message": "Locked component blocks must carry component metadata",
                    "path": f"/blocks/{index}/component",
                    "block_index": index,
                }
            )
            continue
        definition_id = str(component.get("definitionId") or "")
        if not definition_id:
            block_type = str(block.get("type") or "")
            if (
                block_type in COMPONENT_DEFINITIONS
                and block_type not in NEUTRAL_PLATFORM_COMPONENT_IDS
            ):
                definition_id = block_type
            else:
                continue
        definition = _runtime_editor_definition(definition_id)
        if definition is None:
            errors.append(
                {
                    "code": "unknown_locked_component",
                    "message": f"Unknown locked component definition {definition_id!r}",
                    "path": f"/blocks/{index}/component/definitionId",
                    "block_index": index,
                    "definitionId": definition_id,
                }
            )
            continue
        for message in component_runtime_visual_errors(
            definition,
            imported_asset_id=imported_asset_id,
        ):
            errors.append(
                {
                    "code": "unsupported_component_runtime_visual",
                    "message": f"Component {definition_id!r} {message}",
                    "path": f"/blocks/{index}/component/visual",
                    "block_index": index,
                    "definitionId": definition_id,
                }
            )
        if definition["kind"] == "gameplay":
            if component.get("lockedVisualCollision") is not True:
                errors.append(
                    {
                        "code": "unlocked_gameplay_component",
                        "message": "Gameplay components must lock visual and collision metadata together",
                        "path": f"/blocks/{index}/component/lockedVisualCollision",
                        "block_index": index,
                        "definitionId": definition_id,
                    }
                )
            if not isinstance(component.get("visual"), dict) or not isinstance(component.get("collision"), dict):
                errors.append(
                    {
                        "code": "incomplete_gameplay_component",
                        "message": "Gameplay components must define both visual and collision metadata",
                        "path": f"/blocks/{index}/component",
                        "block_index": index,
                        "definitionId": definition_id,
                    }
                )
            if block.get("collisionOnly") is True or block.get("visual", True) is False:
                errors.append(
                    {
                        "code": "disabled_gameplay_component_visual",
                        "message": "Gameplay components cannot disable their visual/collision pair",
                        "path": f"/blocks/{index}",
                        "block_index": index,
                        "definitionId": definition_id,
                    }
                )
    return errors


def component_import_manifest(*, dat_path: str | None = None) -> dict[str, Any]:
    components = []
    decorative = []
    for definition in COMPONENT_DEFINITIONS.values():
        entry = {
            "id": definition["id"],
            "name": definition["name"],
            "kind": definition["kind"],
            "source": deepcopy(definition["source"]),
            "visual": deepcopy(definition["visual"]),
            "collision": deepcopy(definition["collision"]),
            "defaultTransform": {
                key: definition["block"].get(key)
                for key in ("x", "y", "width", "height", "rotation")
                if key in definition["block"]
            },
        }
        if definition.get("links"):
            entry["links"] = deepcopy(definition["links"])
        if definition["source"].get("stage") == "Hyrule Castle 64":
            if definition["kind"] == "decorative":
                decorative.append(entry)
            else:
                components.append(entry)
    warnings = [
        "Public Akaneia metadata names /GrOHy.dat; the verified extracted DAT is checked in through Git LFS.",
        "This manifest is a component recreation scaffold, not an arbitrary DAT import result.",
    ]
    if dat_path:
        warnings = [warning for warning in warnings if "DAT itself" not in warning]
    return {
        "schema": COMPONENT_MANIFEST_SCHEMA,
        "source": deepcopy(AKANEIA_HYRULE64_SOURCE),
        "dat": {"path": dat_path, "available": bool(dat_path)},
        "warnings": warnings,
        "gameplay_components": components,
        "decorative_components": decorative,
    }
