#!/usr/bin/env -S uv run python
"""Legal-stage template/runtime metadata for exact single-stage previews."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from stage_defaults import CORE_BLOCK_TYPE_DEFAULTS


STAGE_ENVIRONMENT_SCHEMA = "melee.stage_builder.environment/v1"
SOURCE_VISUAL_ENVIRONMENT_SCHEMA = "melee.stage_builder.source_visual_environment/v1"


@dataclass(frozen=True)
class StageCallbackSpec:
    callbacks_ptr: int
    on_init: int
    on_demo_init: int
    on_load: int
    on_start: int
    callback4: int
    callback5: int
    callback6: int
    flags2: int
    x2c: int
    x30: int


@dataclass(frozen=True)
class StageTemplateSpec:
    stage_id: str
    name: str
    dat_filename: str
    exact_signature: dict
    callbacks: StageCallbackSpec


BF_CALLBACKS = StageCallbackSpec(
    callbacks_ptr=0x803E7DA0,
    on_init=0x80219CA4,
    on_demo_init=0x80219C98,
    on_load=0x80219D54,
    on_start=0x80219D58,
    callback4=0x80219D7C,
    callback5=0x8021A610,
    callback6=0x8021A618,
    flags2=0x00000001,
    x2c=0x00000000,
    x30=0x00000000,
)

FD_CALLBACKS = StageCallbackSpec(
    callbacks_ptr=0x803E7EBC,
    on_init=0x8021A740,
    on_demo_init=0x8021A620,
    on_load=0x8021A7C4,
    on_start=0x8021A7C8,
    callback4=0x8021A7EC,
    callback5=0x8021C740,
    callback6=0x8021C748,
    flags2=0x00000001,
    x2c=0x804D4968,
    x30=0x00000001,
)

YS_CALLBACKS = StageCallbackSpec(
    callbacks_ptr=0x803E26F0,
    on_init=0x801E3030,
    on_demo_init=0x801E302C,
    on_load=0x801E30A8,
    on_start=0x801E30AC,
    callback4=0x801E30D0,
    callback5=0x801E36D0,
    callback6=0x801E36D8,
    flags2=0x00000001,
    x2c=0x00000000,
    x30=0x00000000,
)

FOD_CALLBACKS = StageCallbackSpec(
    callbacks_ptr=0x803E0D74,
    on_init=0x801CBB88,
    on_demo_init=0x801CBB84,
    on_load=0x801CBC0C,
    on_start=0x801CBCBC,
    callback4=0x801CBCE0,
    callback5=0x801CD278,
    callback6=0x801CD280,
    flags2=0x00000001,
    x2c=0x803E0D60,
    x30=0x00000003,
)

DL_CALLBACKS = StageCallbackSpec(
    callbacks_ptr=0x803E6688,
    on_init=0x802107E0,
    on_demo_init=0x802107DC,
    on_load=0x80210884,
    on_start=0x80210888,
    callback4=0x802108AC,
    callback5=0x80211CA0,
    callback6=0x80211CA8,
    flags2=0x00000001,
    x2c=0x00000000,
    x30=0x00000000,
)


def _signature(*, blocks: list[dict], spawns: list[dict], respawns: list[dict], blast_zone: dict, camera_bounds: dict) -> dict:
    return {
        "blocks": blocks,
        "spawns": spawns,
        "respawns": respawns,
        "blast_zone": blast_zone,
        "camera_bounds": camera_bounds,
    }


STAGE_TEMPLATE_SPECS: dict[str, StageTemplateSpec] = {
    "battlefield": StageTemplateSpec(
        stage_id="battlefield",
        name="Battlefield",
        dat_filename="GrNBa.dat",
        callbacks=BF_CALLBACKS,
        exact_signature=_signature(
            blocks=[
                {"type": "battlefield_base", "x": 0, "y": -25, "width": 171, "height": 50, "rotation": 0, "dropThrough": False, "ledgeGrab": True, "material": "native"},
                {"type": "battlefield_left_platform", "slot": "left", "x": -48.5, "y": 33, "width": 47, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
                {"type": "battlefield_right_platform", "slot": "right", "x": 48.5, "y": 33, "width": 47, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
                {"type": "battlefield_top_platform", "slot": "top", "x": 0, "y": 67, "width": 47, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
            ],
            spawns=[{"x": -30, "y": 10}, {"x": -10, "y": 10}, {"x": 10, "y": 10}, {"x": 30, "y": 10}],
            respawns=[{"x": -70, "y": 70}, {"x": 50, "y": 70}, {"x": -30, "y": 90}, {"x": 30, "y": 90}],
            # Effective world-space bounds after Battlefield's native 0.8 scale.
            blast_zone={"left": -224, "right": 224, "top": 200, "bottom": -108.8},
            camera_bounds={"left": -160, "right": 160, "top": 136, "bottom": -47.2},
        ),
    ),
    "dream_land": StageTemplateSpec(
        stage_id="dream_land",
        name="Dream Land 64",
        dat_filename="GrOp.dat",
        callbacks=DL_CALLBACKS,
        exact_signature=_signature(
            blocks=[
                {"type": "dream_land_base", "x": 0, "y": -17.8737, "width": 154.5426, "height": 35.765, "rotation": 0, "dropThrough": False, "ledgeGrab": True, "material": "native"},
                {"type": "dream_land_left_platform", "x": -46.56, "y": 29.14, "width": 29.67, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
                {"type": "dream_land_right_platform", "x": 47.39, "y": 29.24, "width": 31.37, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
                {"type": "dream_land_top_platform", "x": 0, "y": 50.43, "width": 38.04, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
            ],
            spawns=[{"x": -28, "y": 12}, {"x": -8, "y": 12}, {"x": 12, "y": 12}, {"x": 30, "y": 12}],
            respawns=[{"x": -56.5, "y": 20.22}, {"x": -36.5, "y": 20.22}, {"x": 36.5, "y": 20.22}, {"x": 58.5, "y": 20.22}],
            blast_zone={"left": -255, "right": 255, "top": 250, "bottom": -123},
            camera_bounds={"left": -165, "right": 165, "top": 190, "bottom": -81},
        ),
    ),
    "yoshis_story": StageTemplateSpec(
        stage_id="yoshis_story",
        name="Yoshi's Story",
        dat_filename="GrSt.dat",
        callbacks=YS_CALLBACKS,
        exact_signature=_signature(
            blocks=[
                {"type": "yoshis_story_base", "x": 0, "y": -97.5, "width": 160, "height": 195, "rotation": 0, "dropThrough": False, "ledgeGrab": True, "material": "native"},
                {"type": "yoshis_story_left_platform", "x": -62.5, "y": 32.5, "width": 45, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
                {"type": "yoshis_story_right_platform", "x": 62.5, "y": 32.5, "width": 45, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
                {"type": "yoshis_story_top_platform", "x": 0, "y": 59, "width": 45, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
            ],
            spawns=[{"x": -30, "y": 10}, {"x": -10, "y": 10}, {"x": 10, "y": 10}, {"x": 30, "y": 10}],
            respawns=[{"x": -53, "y": 20}, {"x": 53, "y": 20}, {"x": -32, "y": 90}, {"x": 32, "y": 90}],
            # Effective world-space bounds after Yoshi's Story's native 0.7 scale.
            blast_zone={"left": -175.7, "right": 173.6, "top": 168, "bottom": -91},
            camera_bounds={"left": -126, "right": 125.3, "top": 118.3, "bottom": -49.7},
        ),
    ),
    "final_destination": StageTemplateSpec(
        stage_id="final_destination",
        name="Final Destination",
        dat_filename="GrNLa.dat",
        callbacks=FD_CALLBACKS,
        exact_signature=_signature(
            blocks=[
                {"type": "final_destination_base", "x": 0, "y": -27.6941, "width": 171.1314, "height": 55.3882, "rotation": 0, "dropThrough": False, "ledgeGrab": True, "material": "native"},
            ],
            spawns=[{"x": -30, "y": 10}, {"x": -10, "y": 10}, {"x": 10, "y": 10}, {"x": 30, "y": 10}],
            respawns=[{"x": -50, "y": 70}, {"x": 50, "y": 70}, {"x": -25, "y": 45}, {"x": 25, "y": 45}],
            blast_zone={"left": -246, "right": 246, "top": 188, "bottom": -140},
            camera_bounds={"left": -170, "right": 170, "top": 114, "bottom": -80},
        ),
    ),
    "fountain_of_dreams": StageTemplateSpec(
        stage_id="fountain_of_dreams",
        name="Fountain of Dreams",
        dat_filename="GrIz.dat",
        callbacks=FOD_CALLBACKS,
        exact_signature=_signature(
            blocks=[
                {"type": "fountain_base", "x": 0, "y": -164.53884, "width": 168.9268, "height": 330.74109, "rotation": 0, "dropThrough": False, "ledgeGrab": True, "material": "native"},
                {"type": "fountain_left_platform", "x": -49, "y": 25, "width": 38, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
                {"type": "fountain_right_platform", "x": 49, "y": 25, "width": 38, "height": 2, "rotation": 0, "dropThrough": True, "ledgeGrab": False, "material": "native"},
            ],
            spawns=[{"x": -28, "y": 10}, {"x": -8, "y": 10}, {"x": 12, "y": 10}, {"x": 30, "y": 10}],
            respawns=[{"x": 35, "y": 180}, {"x": -35, "y": 180}, {"x": 55, "y": 19.7}, {"x": -55, "y": 19.7}],
            # Effective world-space bounds after Fountain's native 0.75 scale.
            blast_zone={"left": -198.75, "right": 198.75, "top": 202.5, "bottom": -146.25},
            camera_bounds={"left": -123.75, "right": 123.75, "top": 112.5, "bottom": -84.75},
        ),
    ),
}

ALIAS_STAGE_IDS = {
    "fountain": "fountain_of_dreams",
}

SINGLE_STAGE_PREVIEW_HOST = {
    "battlefield": {
        "slot_id": "battlefield",
        "slot_label": "Battlefield",
        "slot_index": 24,
        "target_name": "GrNBa.dat",
        "stage_data_addr": 0x803E7E38,
        "preview_mode": "training_battlefield",
        "icon_frame": 0x18,
        "callbacks": BF_CALLBACKS,
    },
    "final_destination": {
        "slot_id": "final_destination",
        "slot_label": "Final Destination",
        "slot_index": 25,
        "target_name": "GrNLa.dat",
        "stage_data_addr": 0x803E7F90,
        "preview_mode": "training_single_slot_match",
        "icon_frame": 0x19,
        "callbacks": FD_CALLBACKS,
    },
    "yoshis_story": {
        "slot_id": "yoshis_story",
        "slot_label": "Yoshi's Story",
        "slot_index": 6,
        "target_name": "GrSt.dat",
        "stage_data_addr": 0x803E274C,
        "preview_mode": "training_single_slot_match",
        "icon_frame": 0x08,
        "callbacks": YS_CALLBACKS,
    },
    "fountain_of_dreams": {
        "slot_id": "fountain",
        "slot_label": "Fountain of Dreams",
        "slot_index": 8,
        "target_name": "GrIz.dat",
        "stage_data_addr": 0x803E0E5C,
        "preview_mode": "training_single_slot_match",
        "icon_frame": 0x0A,
        "callbacks": FOD_CALLBACKS,
    },
    "dream_land": {
        "slot_id": "dream_land",
        "slot_label": "Dream Land 64",
        "slot_index": 26,
        "target_name": "GrOp.dat",
        "stage_data_addr": 0x803E6748,
        "preview_mode": "training_single_slot_match",
        "icon_frame": 0x1A,
        "callbacks": DL_CALLBACKS,
    },
}


def normalize_stage_id(value: str | None) -> str:
    if not value:
        return ""
    return ALIAS_STAGE_IDS.get(value, value)


def environment_stage_id(stage_def: dict) -> str:
    """Return the scene archive selected independently from gameplay pieces."""
    environment = stage_def.get("environment")
    if isinstance(environment, dict):
        source_stage = environment.get("sourceStage")
        if isinstance(source_stage, str) and source_stage:
            return normalize_stage_id(source_stage)
    return normalize_stage_id(stage_def.get("baseStage"))


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    values: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in values:
            values.append(text)
    return values


def normalize_source_visual_environment(stage_def: dict) -> dict | None:
    environment = stage_def.get("environment")
    raw_environment = (
        environment.get("sourceVisualEnvironment")
        if isinstance(environment, dict)
        else None
    )
    imported = stage_def.get("importedStage")
    imported = imported if isinstance(imported, dict) else {}
    if isinstance(raw_environment, dict):
        source_visual_environment = dict(raw_environment)
    else:
        source_visual_environment = {}

    roots = _string_list(
        source_visual_environment.get("roots")
        or source_visual_environment.get("sourceEnvironmentRoots")
        or imported.get("sourceEnvironmentRoots")
    )
    if not roots:
        return None

    source_stage_id = str(
        source_visual_environment.get("sourceStageId")
        or imported.get("assetId")
        or imported.get("id")
        or ""
    )
    source_dat = str(
        source_visual_environment.get("sourceDat")
        or imported.get("sourceDat")
        or imported.get("source_dat")
        or imported.get("sourceDatPath")
        or ""
    )
    preserve_source_visuals = source_visual_environment.get(
        "preserveSourceVisuals",
        imported.get("preserveSourceVisuals", True),
    )
    replace_host_visuals = source_visual_environment.get(
        "replaceHostVisuals",
        imported.get("replaceHostVisuals", True),
    )
    return {
        "schema": SOURCE_VISUAL_ENVIRONMENT_SCHEMA,
        "sourceStageId": source_stage_id,
        "sourceDat": source_dat,
        "roots": roots,
        "preserveSourceVisuals": preserve_source_visuals is not False,
        "replaceHostVisuals": replace_host_visuals is not False,
    }


def normalize_stage_environment(stage_def: dict) -> dict:
    """Normalize the explicit scene contract and mirror it to legacy baseStage."""
    normalized = dict(stage_def)
    environment = normalized.get("environment")
    if isinstance(environment, dict):
        environment = dict(environment)
    else:
        environment = {}
    source_stage = normalize_stage_id(
        environment.get("sourceStage") or normalized.get("baseStage") or "battlefield"
    )
    environment["schema"] = STAGE_ENVIRONMENT_SCHEMA
    environment["sourceStage"] = source_stage
    environment.setdefault("background", "native")
    environment.setdefault("lighting", "native")
    environment.setdefault("audio", "native")
    source_visual_environment = normalize_source_visual_environment(
        {**normalized, "environment": environment}
    )
    if source_visual_environment is None:
        environment.pop("sourceVisualEnvironment", None)
    else:
        environment["sourceVisualEnvironment"] = source_visual_environment
    normalized["environment"] = environment
    # The DAT builder still consumes baseStage in a few low-level adapters.
    # Keep it as a derived compatibility mirror rather than authoring identity.
    normalized["baseStage"] = source_stage
    return normalized


def supported_stage_ids() -> tuple[str, ...]:
    return tuple(sorted(STAGE_TEMPLATE_SPECS))


def template_path(blocks_dir: str | Path, spec: StageTemplateSpec) -> Path:
    return Path(blocks_dir) / spec.dat_filename


def template_spec_for_stage_id(stage_id: str | None) -> StageTemplateSpec:
    """Return the legal-stage template for a normalized or aliased stage id."""
    normalized = normalize_stage_id(stage_id)
    if not normalized:
        return STAGE_TEMPLATE_SPECS["battlefield"]
    try:
        return STAGE_TEMPLATE_SPECS[normalized]
    except KeyError as exc:
        supported = ", ".join(supported_stage_ids())
        raise ValueError(
            f"Unsupported baseStage {stage_id!r}; supported base stages: {supported}"
        ) from exc


def template_spec_for_stage_def(stage_def: dict) -> StageTemplateSpec:
    """Return the selected environment/host template for a stage definition."""
    return template_spec_for_stage_id(environment_stage_id(stage_def))


def _block_signature(block: dict) -> tuple:
    return (
        block.get("type"),
        block.get("slot"),
        round(float(block.get("x", 0.0)), 2),
        round(float(block.get("y", 0.0)), 2),
        round(float(block.get("width", 0.0)), 2),
        round(float(block.get("height", 0.0)), 2),
        round(float(block.get("rotation", 0.0) or 0.0), 2),
        bool(block.get("dropThrough", False)),
        bool(block.get("ledgeGrab", False)),
        block.get("material"),
    )


def _block_has_exact_bypass_override(block: dict) -> bool:
    """Return True when non-signature metadata should still force a DAT build."""
    motion = block.get("motion")
    if isinstance(motion, dict) and bool(motion.get("type", "linear")):
        return True

    if "traction" in block:
        try:
            traction = float(block.get("traction"))
        except (TypeError, ValueError):
            return True
        if abs(traction - 1.0) > 0.001:
            return True

    if "visual" in block and block.get("visual") is False:
        return True
    if "collisionOnly" in block and block.get("collisionOnly") is True:
        return True

    default_texture = CORE_BLOCK_TYPE_DEFAULTS.get(block.get("type"), {}).get("texture")
    if "texture" in block and default_texture is not None and block.get("texture") != default_texture:
        return True
    if "texture" in block and default_texture is None and block.get("texture"):
        return True

    return False


def _point_signature(points: list[dict]) -> tuple:
    return tuple((round(float(point.get("x", 0.0)), 2), round(float(point.get("y", 0.0)), 2)) for point in points)


def _rect_signature(rect: dict) -> tuple:
    return (
        round(float(rect.get("left", 0.0)), 2),
        round(float(rect.get("right", 0.0)), 2),
        round(float(rect.get("top", 0.0)), 2),
        round(float(rect.get("bottom", 0.0)), 2),
    )


def detect_exact_legal_base(stage_def: dict) -> StageTemplateSpec | None:
    stage_id = environment_stage_id(stage_def)
    spec = STAGE_TEMPLATE_SPECS.get(stage_id)
    if spec is None:
        return None

    signature = spec.exact_signature
    blocks = stage_def.get("blocks", [])
    if any(_block_has_exact_bypass_override(block) for block in blocks):
        return None
    if tuple(_block_signature(block) for block in blocks) != tuple(_block_signature(block) for block in signature["blocks"]):
        return None

    if _point_signature(stage_def.get("spawns", [])) != _point_signature(signature["spawns"]):
        return None
    if _point_signature(stage_def.get("respawns", [])) != _point_signature(signature["respawns"]):
        return None
    if _rect_signature(stage_def.get("blast_zone", {})) != _rect_signature(signature["blast_zone"]):
        return None
    if _rect_signature(stage_def.get("camera_bounds", {})) != _rect_signature(signature["camera_bounds"]):
        return None

    return spec


def single_stage_preview_host(stage_def: dict) -> dict:
    base_spec = template_spec_for_stage_def(stage_def)
    return SINGLE_STAGE_PREVIEW_HOST[base_spec.stage_id]
