"""Built-in authored templates for the GRCS meta-stage compiler."""

from __future__ import annotations

import copy
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = ROOT / "stage-editor"
if str(STAGE_EDITOR) not in sys.path:
    sys.path.insert(0, str(STAGE_EDITOR))

import stage_templates  # type: ignore  # noqa: E402
from component_schema import COMPONENT_SCHEMA  # type: ignore  # noqa: E402


META_STAGE_TEMPLATE_IDS = (
    "meta_sandbox",
    "battlefield",
    "final_destination",
    "dream_land",
    "yoshis_story",
    "fountain_of_dreams",
)

META_SANDBOX_TEMPLATE = {
    "id": "meta_sandbox",
    "name": "Meta-Stage Sandbox",
    "baseStage": "battlefield",
    "metaStageTemplate": "meta_sandbox",
    "blocks": [
        {
            "type": "meta_sandbox_base",
            "x": 0,
            "y": -20,
            "width": 171.0,
            "height": 40,
            "rotation": 0,
            "dropThrough": False,
            "ledgeGrab": True,
            "material": "basic",
            "texture": "battlefield_platform",
            "color": "#5a8a4a",
            "component": {
                "schema": COMPONENT_SCHEMA,
                "id": "meta_sandbox/base",
                "name": "Generated Sandbox Base",
                "kind": "decorative",
                "locked": True,
                "source": {
                    "stage": "Meta-Stage Sandbox",
                    "asset": "generated/base",
                    "method": "compiler_generated_primitive",
                },
                "visual": {"role": "main_floor", "asset": "generated/box"},
                "collision": False,
            },
        },
        {
            "type": "meta_sandbox_moving_platform",
            "x": -35.0,
            "y": 34.0,
            "width": 48.0,
            "height": 4,
            "rotation": 0,
            "dropThrough": True,
            "ledgeGrab": False,
            "material": "wood",
            "texture": "battlefield_platform",
            "color": "#d8b46a",
            "motion": {
                "type": "linear",
                "dx": 70,
                "dy": 0,
                "period": 240,
                "phase": 0,
            },
            "component": {
                "schema": COMPONENT_SCHEMA,
                "id": "meta_sandbox/moving_platform",
                "name": "Generated Moving Platform",
                "kind": "gameplay",
                "locked": True,
                "source": {
                    "stage": "Meta-Stage Sandbox",
                    "asset": "generated/moving_platform",
                    "method": "compiler_generated_primitive",
                },
                "visual": {
                    "role": "drop_through_platform",
                    "asset": "generated/box",
                },
                "collision": {"role": "drop_through_platform", "enabled": True},
            },
        },
    ],
    "spawns": [
        {"x": -35, "y": 48},
        {"x": 0, "y": 4},
        {"x": 35, "y": 4},
        {"x": 0, "y": 4},
    ],
    "respawns": [
        {"x": -65, "y": 75},
        {"x": 65, "y": 75},
        {"x": -20, "y": 90},
        {"x": 20, "y": 90},
    ],
    "blast_zone": {"left": -230, "right": 230, "top": 200, "bottom": -120},
    "camera_bounds": {"left": -175, "right": 175, "top": 138, "bottom": -72},
}

POKEMON_STADIUM_TEMPLATE = {
    "id": "pokemon_stadium",
    "name": "Pokemon Stadium",
    "baseStage": "battlefield",
    "metaStageTemplate": "pokemon_stadium",
    "blocks": [
        {
            "type": "pokemon_stadium_base",
            "x": 0,
            "y": -20,
            "width": 198.0,
            "height": 40,
            "rotation": 0,
            "dropThrough": False,
            "ledgeGrab": True,
            "material": "basic",
            "texture": "stadium_main",
            "component": {
                "schema": COMPONENT_SCHEMA,
                "id": "pokemon_stadium/base",
                "name": "Pokemon Stadium Base",
                "kind": "gameplay",
                "locked": True,
                "source": {
                    "stage": "Pokemon Stadium",
                    "asset": "pokemon_stadium/base",
                    "method": "semantic_rebuild",
                },
                "visual": {"role": "main_floor", "asset": "pokemon_stadium/base"},
                "collision": {"role": "main_floor", "enabled": True},
            },
        },
        {
            "type": "pokemon_stadium_left_platform",
            "x": -57.0,
            "y": 28.0,
            "width": 46.0,
            "height": 2,
            "rotation": 0,
            "dropThrough": True,
            "ledgeGrab": False,
            "material": "basic",
            "texture": "stadium_platform",
            "component": {
                "schema": COMPONENT_SCHEMA,
                "id": "pokemon_stadium/left_platform",
                "name": "Pokemon Stadium Left Platform",
                "kind": "gameplay",
                "locked": True,
                "source": {
                    "stage": "Pokemon Stadium",
                    "asset": "pokemon_stadium/left_platform",
                    "method": "semantic_rebuild",
                },
                "visual": {
                    "role": "drop_through_platform",
                    "asset": "pokemon_stadium/left_platform",
                },
                "collision": {"role": "drop_through_platform", "enabled": True},
            },
        },
        {
            "type": "pokemon_stadium_right_platform",
            "x": 57.0,
            "y": 28.0,
            "width": 46.0,
            "height": 2,
            "rotation": 0,
            "dropThrough": True,
            "ledgeGrab": False,
            "material": "basic",
            "texture": "stadium_platform",
            "component": {
                "schema": COMPONENT_SCHEMA,
                "id": "pokemon_stadium/right_platform",
                "name": "Pokemon Stadium Right Platform",
                "kind": "gameplay",
                "locked": True,
                "source": {
                    "stage": "Pokemon Stadium",
                    "asset": "pokemon_stadium/right_platform",
                    "method": "semantic_rebuild",
                },
                "visual": {
                    "role": "drop_through_platform",
                    "asset": "pokemon_stadium/right_platform",
                },
                "collision": {"role": "drop_through_platform", "enabled": True},
            },
        },
    ],
    "spawns": [
        {"x": -30, "y": 10},
        {"x": -10, "y": 10},
        {"x": 10, "y": 10},
        {"x": 30, "y": 10},
    ],
    "respawns": [
        {"x": -55, "y": 55},
        {"x": 55, "y": 55},
        {"x": -25, "y": 75},
        {"x": 25, "y": 75},
    ],
    "blast_zone": {"left": -230, "right": 230, "top": 180, "bottom": -111},
    "camera_bounds": {"left": -180, "right": 180, "top": 130, "bottom": -80},
}

FOUNTAIN_OF_DREAMS_TEMPLATE = {
    "id": "fountain_of_dreams",
    "name": "Fountain of Dreams",
    "baseStage": "fountain_of_dreams",
    "blocks": [
        {
            "type": "fountain_base",
            "x": 0,
            "y": -164.53884,
            "width": 168.9268,
            "height": 330.74109,
            "rotation": 0,
            "dropThrough": False,
            "ledgeGrab": True,
            "material": "native",
            "component": {
                "schema": COMPONENT_SCHEMA,
                "id": "fountain_of_dreams/base",
                "name": "Fountain of Dreams Base",
                "kind": "gameplay",
                "locked": True,
                "source": {
                    "stage": "Fountain of Dreams",
                    "asset": "fountain_of_dreams/base",
                    "method": "vanilla_base_prefab",
                },
                "visual": {
                    "kind": "native_base_prefab",
                    "role": "main_floor",
                    "asset": "fountain_of_dreams/base",
                },
                "collision": {"role": "main_floor", "enabled": True},
            },
        },
        {
            "type": "fountain_left_platform",
            "x": -49,
            "y": 25,
            "width": 38,
            "height": 2,
            "rotation": 0,
            "dropThrough": True,
            "ledgeGrab": False,
            "material": "native",
        },
        {
            "type": "fountain_right_platform",
            "x": 49,
            "y": 25,
            "width": 38,
            "height": 2,
            "rotation": 0,
            "dropThrough": True,
            "ledgeGrab": False,
            "material": "native",
        },
    ],
    "spawns": [
        {"x": -28, "y": 10},
        {"x": -8, "y": 10},
        {"x": 12, "y": 10},
        {"x": 30, "y": 10},
    ],
    "respawns": [
        {"x": 35, "y": 180},
        {"x": -35, "y": 180},
        {"x": 55, "y": 19.7},
        {"x": -55, "y": 19.7},
    ],
    "blast_zone": {
        "left": -198.75,
        "right": 198.75,
        "top": 202.5,
        "bottom": -146.25,
    },
    "camera_bounds": {
        "left": -123.75,
        "right": 123.75,
        "top": 112.5,
        "bottom": -84.75,
    },
}


def supported_template_ids() -> tuple[str, ...]:
    return META_STAGE_TEMPLATE_IDS


def stage_from_template_id(template_id: str) -> dict[str, Any]:
    """Return a build-format authored stage for a meta-stage template id."""
    normalized = stage_templates.normalize_stage_id(template_id)
    if normalized == "meta_sandbox":
        return copy.deepcopy(META_SANDBOX_TEMPLATE)
    if normalized == "pokemon_stadium":
        return copy.deepcopy(POKEMON_STADIUM_TEMPLATE)
    if normalized == "fountain_of_dreams":
        return copy.deepcopy(FOUNTAIN_OF_DREAMS_TEMPLATE)
    spec = stage_templates.template_spec_for_stage_id(normalized)
    signature = copy.deepcopy(spec.exact_signature)
    return {
        "id": spec.stage_id,
        "name": spec.name,
        "baseStage": spec.stage_id,
        "blocks": signature["blocks"],
        "spawns": signature["spawns"],
        "respawns": signature["respawns"],
        "blast_zone": signature["blast_zone"],
        "camera_bounds": signature["camera_bounds"],
    }
