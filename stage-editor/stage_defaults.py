#!/usr/bin/env -S uv run python
"""Shared defaults for stage piece definitions."""

from __future__ import annotations

from copy import deepcopy

from component_schema import COMPONENT_SCHEMA
from neutral_stage_prefabs import neutral_base_component_definitions


def _piece(
    name: str,
    color: list[int],
    *,
    drop_through: bool,
    ledge_grab: bool,
    texture: str | None = None,
    visual_height: float | None = None,
    visual_anchor: str | None = None,
) -> dict:
    piece = {
        "name": name,
        "color": color,
        "dropThrough": drop_through,
        "ledgeGrab": ledge_grab,
    }
    if texture:
        piece["texture"] = texture
    if visual_height is not None:
        piece["visualHeight"] = visual_height
    if visual_anchor:
        piece["visualAnchor"] = visual_anchor
    return piece


def _component(
    component_id: str,
    name: str,
    *,
    source_stage: str,
    role: str,
    kind: str = "gameplay",
    collision_enabled: bool = True,
) -> dict:
    return {
        "schema": COMPONENT_SCHEMA,
        "id": component_id,
        "name": name,
        "kind": kind,
        "locked": kind == "gameplay",
        "source": {
            "stage": source_stage,
            "asset": component_id,
            "method": "semantic_rebuild",
        },
        "visual": {
            "role": role,
            "asset": component_id,
        },
        "collision": (
            {
                "role": role,
                "enabled": True,
            }
            if collision_enabled
            else False
        ),
    }


CORE_BLOCK_TYPE_DEFAULTS = {
    "battlefield_base": _piece(
        "Battlefield Base",
        [0x5A, 0x8A, 0x4A],
        drop_through=False,
        ledge_grab=True,
        texture="battlefield_platform",
    ),
    "battlefield_left_platform": _piece(
        "Battlefield Left Platform",
        [0x7A, 0xAA, 0x6A],
        drop_through=True,
        ledge_grab=False,
        texture="battlefield_platform",
    ),
    "battlefield_right_platform": _piece(
        "Battlefield Right Platform",
        [0x7A, 0xAA, 0x6A],
        drop_through=True,
        ledge_grab=False,
        texture="battlefield_platform",
    ),
    "battlefield_top_platform": _piece(
        "Battlefield Top Platform",
        [0x7A, 0xAA, 0x6A],
        drop_through=True,
        ledge_grab=False,
        texture="battlefield_platform",
    ),
    "final_destination_base": _piece(
        "Final Destination Base",
        [0x4A, 0x5A, 0x8A],
        drop_through=False,
        ledge_grab=True,
        texture="fd_main",
    ),
    "dream_land_base": _piece(
        "Dream Land Base",
        [0x6A, 0x7A, 0x5A],
        drop_through=False,
        ledge_grab=True,
        texture="dreamland_platform",
    ),
    "dream_land_left_platform": _piece(
        "Dream Land Left Platform",
        [0x8A, 0x9A, 0x7A],
        drop_through=True,
        ledge_grab=False,
        texture="dreamland_platform",
    ),
    "dream_land_right_platform": _piece(
        "Dream Land Right Platform",
        [0x8A, 0x9A, 0x7A],
        drop_through=True,
        ledge_grab=False,
        texture="dreamland_platform",
    ),
    "dream_land_top_platform": _piece(
        "Dream Land Top Platform",
        [0x8A, 0x9A, 0x7A],
        drop_through=True,
        ledge_grab=False,
        texture="dreamland_platform",
    ),
    "yoshis_story_base": _piece(
        "Yoshi's Story Base",
        [0x7A, 0x6A, 0x5A],
        drop_through=False,
        ledge_grab=True,
        visual_height=0.4,
        visual_anchor="top",
    ),
    "yoshis_story_left_platform": _piece(
        "Yoshi's Story Left Platform",
        [0x9A, 0x8A, 0x7A],
        drop_through=True,
        ledge_grab=False,
        texture="yoshis_platform",
    ),
    "yoshis_story_right_platform": _piece(
        "Yoshi's Story Right Platform",
        [0x9A, 0x8A, 0x7A],
        drop_through=True,
        ledge_grab=False,
        texture="yoshis_platform",
    ),
    "yoshis_story_top_platform": _piece(
        "Yoshi's Story Top Platform",
        [0xAA, 0x9A, 0x8A],
        drop_through=True,
        ledge_grab=False,
        texture="yoshis_platform",
    ),
    "fountain_base": _piece(
        "Fountain of Dreams Base",
        [0x5A, 0x6A, 0x8A],
        drop_through=False,
        ledge_grab=True,
        texture="fod_platform",
    ),
    "fountain_left_platform": _piece(
        "Fountain Left Platform",
        [0x7A, 0x8A, 0xAA],
        drop_through=True,
        ledge_grab=False,
        texture="fod_platform",
    ),
    "fountain_right_platform": _piece(
        "Fountain Right Platform",
        [0x7A, 0x8A, 0xAA],
        drop_through=True,
        ledge_grab=False,
        texture="fod_platform",
    ),
    "rainbow_cruise_solid_platform": _piece(
        "Rainbow Cruise Solid Platform",
        [0xB0, 0x82, 0x45],
        drop_through=False,
        ledge_grab=False,
        texture="rainbow_cruise_floor",
    ),
    "rot_platform": _piece(
        "Rotatable Surface",
        [0xD8, 0xB4, 0x6A],
        drop_through=True,
        ledge_grab=False,
    ),
    "wall": _piece("Wall", [0x6A, 0x6A, 0x6A], drop_through=False, ledge_grab=False),
    "ledge": _piece("Ledge Section", [0x6A, 0x8A, 0x6A], drop_through=False, ledge_grab=True),
    "small_plat": _piece("Small Platform", [0xAA, 0xAA, 0xAA], drop_through=True, ledge_grab=False),
    "platform": _piece("Platform", [0xAA, 0xAA, 0xAA], drop_through=True, ledge_grab=False),
    "solid": _piece("Solid", [0x88, 0x88, 0x88], drop_through=False, ledge_grab=True),
    "hyrule64_main_span": {
        **_piece(
            "Hyrule 64 Main Span",
            [0x8C, 0x7A, 0x52],
            drop_through=False,
            ledge_grab=True,
            texture="rainbow_cruise_floor",
        ),
        "component": _component(
            "akaneia_hyrule64/main_span",
            "Hyrule 64 Main Span",
            source_stage="Hyrule Castle 64",
            role="main_floor",
        ),
    },
    "hyrule64_left_tower": {
        **_piece(
            "Hyrule 64 Left Tower",
            [0x78, 0x68, 0x4E],
            drop_through=False,
            ledge_grab=True,
            texture="battlefield_platform",
        ),
        "component": _component(
            "akaneia_hyrule64/left_tower",
            "Hyrule 64 Left Tower",
            source_stage="Hyrule Castle 64",
            role="wall_floor",
        ),
    },
    "hyrule64_right_tower": {
        **_piece(
            "Hyrule 64 Right Tower",
            [0x78, 0x68, 0x4E],
            drop_through=False,
            ledge_grab=True,
            texture="battlefield_platform",
        ),
        "component": _component(
            "akaneia_hyrule64/right_tower",
            "Hyrule 64 Right Tower",
            source_stage="Hyrule Castle 64",
            role="wall_floor",
        ),
    },
    "hyrule64_center_platform": {
        **_piece(
            "Hyrule 64 Center Platform",
            [0xB3, 0x9C, 0x5A],
            drop_through=True,
            ledge_grab=False,
            texture="yoshis_platform",
        ),
        "component": _component(
            "akaneia_hyrule64/center_platform",
            "Hyrule 64 Center Platform",
            source_stage="Hyrule Castle 64",
            role="drop_through_platform",
        ),
    },
    "hyrule64_roof": {
        **_piece(
            "Hyrule 64 Roof",
            [0xA5, 0x72, 0x42],
            drop_through=False,
            ledge_grab=False,
            texture="fod_platform",
        ),
        "component": _component(
            "akaneia_hyrule64/roof",
            "Hyrule 64 Roof",
            source_stage="Hyrule Castle 64",
            role="solid_platform",
        ),
    },
    "hyrule64_background_keep": {
        **_piece(
            "Hyrule 64 Background Keep",
            [0x48, 0x55, 0x66],
            drop_through=False,
            ledge_grab=False,
            texture=None,
        ),
        "component": _component(
            "akaneia_hyrule64/background_keep",
            "Hyrule 64 Background Keep",
            source_stage="Hyrule Castle 64",
            role="background_prop",
            kind="decorative",
            collision_enabled=False,
        ),
        "collision": False,
        "visualOnly": True,
    },
}


def _neutral_prefab_component(definition: dict) -> dict:
    return {
        "schema": COMPONENT_SCHEMA,
        "id": definition["id"],
        "definitionId": definition["id"],
        "name": definition["name"],
        "kind": "gameplay",
        "locked": True,
        "lockedVisualCollision": True,
        "surfaceEditable": True,
        "source": deepcopy(definition["source"]),
        "visual": deepcopy(definition["visual"]),
        "collision": deepcopy(definition["collision"]),
    }


for _prefab_id, _prefab_definition in neutral_base_component_definitions().items():
    CORE_BLOCK_TYPE_DEFAULTS[_prefab_id] = {
        **deepcopy(_prefab_definition["block"]),
        "name": _prefab_definition["name"],
        "component": _neutral_prefab_component(_prefab_definition),
    }

LEGACY_BLOCK_ALIASES = {
    "bf_main": "battlefield_base",
    "bf_plat": "battlefield_left_platform",
    "fd_main": "final_destination_base",
    "dl_main": "dream_land_base",
    "dl_plat": "dream_land_left_platform",
    "ys_main": "yoshis_story_base",
    "ys_plat_side": "yoshis_story_left_platform",
    "ys_plat_top": "yoshis_story_top_platform",
    "fod_main": "fountain_base",
    "fod_plat": "fountain_left_platform",
}

BLOCK_TYPE_DEFAULTS = dict(CORE_BLOCK_TYPE_DEFAULTS)
for alias, target in LEGACY_BLOCK_ALIASES.items():
    BLOCK_TYPE_DEFAULTS[alias] = dict(CORE_BLOCK_TYPE_DEFAULTS[target])


def apply_stage_defaults(stage_def: dict) -> dict:
    """Return a copy of a stage definition with per-block defaults applied."""
    normalized = deepcopy(stage_def)
    blocks = []

    for raw_block in normalized.get("blocks", []):
        block = dict(raw_block)
        defaults = BLOCK_TYPE_DEFAULTS.get(block.get("type"), {})

        if "color" not in block and "color" in defaults:
            block["color"] = list(defaults["color"])
        if "texture" not in block and defaults.get("texture"):
            block["texture"] = defaults["texture"]
        if "visualHeight" not in block and "visualHeight" in defaults:
            block["visualHeight"] = defaults["visualHeight"]
        if "visualAnchor" not in block and "visualAnchor" in defaults:
            block["visualAnchor"] = defaults["visualAnchor"]
        if "dropThrough" not in block and "dropThrough" in defaults:
            block["dropThrough"] = bool(defaults["dropThrough"])
        if "ledgeGrab" not in block and "ledgeGrab" in defaults:
            block["ledgeGrab"] = bool(defaults["ledgeGrab"])
        if "material" not in block:
            block["material"] = "basic"
        if "component" not in block and defaults.get("component"):
            block["component"] = deepcopy(defaults["component"])
        if "collisionSegments" not in block and defaults.get("collisionSegments"):
            block["collisionSegments"] = deepcopy(defaults["collisionSegments"])
        for key in (
            "collisionReferenceWidth",
            "collisionReferenceHeight",
            "collisionReferenceRotation",
        ):
            if key not in block and key in defaults:
                block[key] = defaults[key]
        if "collision" not in block and "collision" in defaults:
            block["collision"] = defaults["collision"]
        if "visualOnly" not in block and "visualOnly" in defaults:
            block["visualOnly"] = defaults["visualOnly"]

        blocks.append(block)

    normalized["blocks"] = blocks
    return normalized
