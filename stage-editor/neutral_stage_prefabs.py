#!/usr/bin/env -S uv run python
"""Canonical neutral-stage base prefabs extracted from the vanilla DATs.

Each prefab owns the complete playable base collision topology. Coordinates are
stored in vanilla world space and converted to component-local coordinates so
one authored transform can translate, scale, and rotate the full base.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any


NEUTRAL_BASE_PREFAB_SCHEMA = "melee.stage_builder.neutral_base_prefab/v1"
NEUTRAL_PLATFORM_PREFAB_SCHEMA = "melee.stage_builder.neutral_platform_prefab/v1"


_RAW_BASE_LINES: dict[str, tuple[tuple[Any, ...], ...]] = {
    "battlefield": (
        (0, (-85.5, 0.0), (-75.0, 0.0), "floor", 2, 0, 17, 1),
        (1, (-75.0, 0.0), (75.0, 0.0), "floor", 0, 0, 0, 5),
        (5, (75.0, 0.0), (85.5, 0.0), "floor", 2, 0, 1, 16),
        (6, (-44.5, -22.5), (-81.225, -7.5), "ceiling", 0, 0, 18, 17),
        (7, (-13.0, -50.0), (-36.5, -43.5), "ceiling", 0, 0, 11, 21),
        (8, (12.8938, -39.0717), (-12.8938, -39.0717), "ceiling", 0, 0, 22, 11),
        (9, (36.5, -43.5), (13.0, -50.0), "ceiling", 0, 0, 12, 22),
        (10, (81.225, -7.5), (44.5, -22.5), "ceiling", 0, 0, 16, 14),
        (11, (-12.8938, -39.0717), (-13.0, -50.0), "rwall", 0, 0, 8, 7),
        (12, (38.0, -36.0), (36.5, -43.5), "rwall", 0, 0, 13, 9),
        (13, (41.0, -31.0), (38.0, -36.0), "rwall", 0, 0, 15, 12),
        (14, (44.5, -22.5), (47.5, -26.5), "rwall", 0, 0, 10, 15),
        (15, (47.5, -26.5), (41.0, -31.0), "rwall", 0, 0, 14, 13),
        (16, (85.5, 0.0), (81.225, -7.5), "rwall", 0, 0, 5, 10),
        (17, (-81.225, -7.5), (-85.5, 0.0), "lwall", 0, 0, 6, 0),
        (18, (-47.5, -26.5), (-44.5, -22.5), "lwall", 0, 0, 19, 6),
        (19, (-41.0, -31.0), (-47.5, -26.5), "lwall", 0, 0, 20, 18),
        (20, (-38.0, -36.0), (-41.0, -31.0), "lwall", 0, 0, 21, 19),
        (21, (-36.5, -43.5), (-38.0, -36.0), "lwall", 0, 0, 7, 20),
        (22, (13.0, -50.0), (12.8938, -39.0717), "lwall", 0, 0, 9, 8),
    ),
    "dream_land": (
        (3, (-77.2713, 0.0088), (-67.6124, 0.0088), "floor", 2, 0, 9, 4),
        (4, (-67.6124, 0.0088), (67.6124, 0.0088), "floor", 0, 0, 3, 5),
        (5, (67.6124, 0.0088), (77.2713, 0.0088), "floor", 2, 0, 4, 8),
        (6, (65.7626, -35.7562), (-65.7626, -35.7562), "ceiling", 0, 0, 7, 10),
        (7, (76.3389, -11.0417), (65.7626, -35.7562), "rwall", 0, 0, 8, 6),
        (8, (77.2713, 0.0088), (76.3389, -11.0417), "rwall", 0, 0, 5, 7),
        (9, (-76.3389, -11.0417), (-77.2713, 0.0088), "lwall", 0, 0, 10, 3),
        (10, (-65.7626, -35.7562), (-76.3389, -11.0417), "lwall", 0, 0, 6, 9),
    ),
    "yoshis_story": (
        (2, (-80.0, -5.0), (-56.0, 0.0), "floor", 2, 18, 18, 3),
        (3, (-56.0, 0.0), (56.0, 0.0), "floor", 0, 18, 2, 6),
        (6, (56.0, 0.0), (80.0, -5.0), "floor", 2, 18, 3, 17),
        (7, (75.25, -44.0), (75.25, -66.0), "rwall", 0, 18, 13, 8),
        (8, (75.25, -66.0), (76.75, -67.5), "rwall", 0, 18, 7, 11),
        (9, (75.25, -17.5), (75.25, -38.5), "rwall", 0, 18, 14, 10),
        (10, (75.25, -38.5), (76.75, -40.0), "rwall", 0, 18, 9, 12),
        (11, (76.75, -67.5), (76.75, -195.0), "rwall", 0, 18, 8, -1),
        (12, (76.75, -40.0), (76.75, -42.5), "rwall", 0, 18, 10, 13),
        (13, (76.75, -42.5), (75.25, -44.0), "rwall", 0, 18, 12, 7),
        (14, (76.75, -15.0), (75.25, -17.5), "rwall", 0, 18, 15, 9),
        (15, (78.5, -11.0), (76.75, -15.0), "rwall", 0, 18, 16, 14),
        (16, (80.0, -9.5), (78.5, -11.0), "rwall", 0, 18, 17, 15),
        (17, (80.0, -5.0), (80.0, -9.5), "rwall", 0, 18, 6, 16),
        (18, (-80.0, -9.5), (-80.0, -5.0), "lwall", 0, 18, 19, 2),
        (19, (-78.5, -11.0), (-80.0, -9.5), "lwall", 0, 18, 24, 18),
        (20, (-78.0, -195.0), (-78.0, -67.5), "lwall", 0, 18, -1, 21),
        (21, (-78.0, -67.5), (-75.25, -64.75), "lwall", 0, 18, 20, 26),
        (22, (-76.75, -40.0), (-75.25, -38.5), "lwall", 0, 18, 23, 28),
        (23, (-76.75, -42.5), (-76.75, -40.0), "lwall", 0, 18, 27, 22),
        (24, (-76.75, -15.0), (-78.5, -11.0), "lwall", 0, 18, 25, 19),
        (25, (-75.25, -17.5), (-76.75, -15.0), "lwall", 0, 18, 28, 24),
        (26, (-75.25, -64.75), (-75.25, -44.0), "lwall", 0, 18, 21, 27),
        (27, (-75.25, -44.0), (-76.75, -42.5), "lwall", 0, 18, 26, 23),
        (28, (-75.25, -38.5), (-75.25, -17.5), "lwall", 0, 18, 22, 25),
    ),
    "final_destination": (
        (0, (-85.5657, 0.0), (-75.0, 0.0), "floor", 2, 0, 11, 1),
        (1, (-75.0, 0.0), (75.0, 0.0), "floor", 0, 0, 0, 2),
        (2, (75.0, 0.0), (85.5657, 0.0), "floor", 2, 0, 1, 9),
        (3, (-47.456, -55.3882), (-53.7736, -54.2584), "ceiling", 0, 0, 4, 15),
        (4, (47.456, -55.3882), (-47.456, -55.3882), "ceiling", 0, 0, 5, 3),
        (5, (53.7736, -54.2584), (47.456, -55.3882), "ceiling", 0, 0, 6, 4),
        (6, (61.4195, -47.3663), (53.7736, -54.2584), "rwall", 0, 0, 8, 5),
        (7, (65.7993, -20.4538), (65.8374, -31.3443), "rwall", 0, 0, 10, 8),
        (8, (65.8374, -31.3443), (61.4195, -47.3663), "rwall", 0, 0, 7, 6),
        (9, (85.5657, 0.0), (85.5657, -10.5), "rwall", 0, 0, 2, 10),
        (10, (85.5657, -10.5), (65.7993, -20.4538), "rwall", 0, 0, 9, 7),
        (11, (-85.5657, -10.5), (-85.5657, 0.0), "lwall", 0, 0, 13, 0),
        (12, (-65.8374, -31.3443), (-65.7993, -20.4538), "lwall", 0, 0, 14, 13),
        (13, (-65.7993, -20.4538), (-85.5657, -10.5), "lwall", 0, 0, 12, 11),
        (14, (-61.4195, -47.3663), (-65.8374, -31.3443), "lwall", 0, 0, 15, 12),
        (15, (-53.7736, -54.2584), (-61.4195, -47.3663), "lwall", 0, 0, 3, 14),
    ),
    "fountain_of_dreams": (
        (3, (-84.4634, 0.8317), (-71.4458, 0.8317), "floor", 2, 2, 23, 4),
        (4, (-71.4458, 0.8317), (-68.3477, 0.0037), "floor", 0, 10, 3, 5),
        (5, (-68.3477, 0.0037), (68.3477, 0.0037), "floor", 0, 10, 4, 6),
        (6, (68.3477, 0.0037), (71.4459, 0.8317), "floor", 0, 10, 5, 7),
        (7, (71.4459, 0.8317), (84.4634, 0.8317), "floor", 2, 2, 6, 22),
        (8, (-40.7439, -60.2145), (-54.9057, -55.8823), "ceiling", 0, 0, 9, 29),
        (9, (-25.2104, -64.8907), (-40.7439, -60.2145), "ceiling", 0, 0, 30, 8),
        (10, (40.7439, -60.2145), (25.2105, -64.8907), "ceiling", 0, 0, 11, 15),
        (11, (54.9057, -55.8823), (40.7439, -60.2145), "ceiling", 0, 0, 16, 10),
        (12, (11.5782, -95.7734), (11.2539, -329.90939), "rwall", 0, 0, 13, -1),
        (13, (13.5568, -82.6232), (11.5782, -95.7734), "rwall", 0, 0, 14, 12),
        (14, (17.2828, -72.374), (13.5568, -82.6232), "rwall", 0, 0, 15, 13),
        (15, (25.2105, -64.8907), (17.2828, -72.374), "rwall", 0, 0, 10, 14),
        (16, (63.4715, -49.9761), (54.9057, -55.8823), "rwall", 0, 0, 17, 11),
        (17, (69.2095, -42.9409), (63.4715, -49.9761), "rwall", 0, 0, 18, 16),
        (18, (73.2365, -34.8237), (69.2095, -42.9409), "rwall", 0, 0, 19, 17),
        (19, (75.8298, -26.071), (73.2365, -34.8237), "rwall", 0, 0, 20, 18),
        (20, (79.3108, -19.5523), (75.8298, -26.071), "rwall", 0, 0, 21, 19),
        (21, (84.3458, -5.8617), (79.3108, -19.5523), "rwall", 0, 0, 22, 20),
        (22, (84.4634, 0.8317), (84.3458, -5.8617), "rwall", 0, 0, 7, 21),
        (23, (-84.3458, -5.8617), (-84.4634, 0.8317), "lwall", 0, 0, 24, 3),
        (24, (-79.3108, -19.5523), (-84.3458, -5.8617), "lwall", 0, 0, 25, 23),
        (25, (-75.8298, -26.071), (-79.3108, -19.5523), "lwall", 0, 0, 26, 24),
        (26, (-73.2365, -34.8237), (-75.8298, -26.071), "lwall", 0, 0, 27, 25),
        (27, (-69.2095, -42.9409), (-73.2365, -34.8237), "lwall", 0, 0, 28, 26),
        (28, (-63.4715, -49.9761), (-69.2095, -42.9409), "lwall", 0, 0, 29, 27),
        (29, (-54.9057, -55.8823), (-63.4715, -49.9761), "lwall", 0, 0, 8, 28),
        (30, (-17.2828, -72.374), (-25.2104, -64.8907), "lwall", 0, 0, 31, 9),
        (31, (-13.5567, -82.6232), (-17.2828, -72.374), "lwall", 0, 0, 32, 30),
        (32, (-11.5782, -95.7734), (-13.5567, -82.6232), "lwall", 0, 0, 33, 31),
        (33, (-11.2539, -329.90939), (-11.5782, -95.7734), "lwall", 0, 0, -1, 32),
    ),
}


_PREFAB_INFO = {
    "battlefield": {
        "type": "battlefield_base",
        "name": "Battlefield Base",
        "file": "GrNBa.dat",
        "color": "#5a8a4a",
        "texture": "battlefield_platform",
        "bounds": (-85.5, -50.0, 85.5, 0.0),
        "legacy": (0.0, -20.0, 171.0, 40.0),
        "visual_descriptor": 6,
        "visual_groups": (
            {
                "id": "playable_mesh",
                "role": "playable base mesh",
                "roots": (
                    {"offset": 0x1A3E8, "children": True},
                    {"offset": 0x1A668},
                ),
            },
            {
                "id": "attached_scenery",
                "role": "base-attached foreground detail",
                "roots": ({"offset": 0x1A6A8},),
            },
        ),
    },
    "dream_land": {
        "type": "dream_land_base",
        "name": "Dream Land Base",
        "file": "GrOp.dat",
        "color": "#6a7a5a",
        "texture": "dreamland_platform",
        "bounds": (-77.2713, -35.7562, 77.2713, 0.0088),
        "legacy": (0.0, -20.0, 154.54, 40.0),
        "visual_descriptor": 4,
        "visual_groups": (
            {
                "id": "playable_mesh",
                "role": "playable base mesh",
                "transform_strategy": "native_root",
                "roots": (
                    {
                        "offset": 0x10A48,
                        "children": True,
                        "exclude": (0x10AC8, 0x10B08, 0x10B48),
                    },
                ),
            },
            {
                "id": "attached_scenery",
                "role": "Wispy and base-attached vegetation",
                "transform_strategy": "native_root",
                "roots": (
                    {"offset": 0x020E8, "children": True},
                    {"offset": 0x0DFC8, "children": True},
                    {"offset": 0x033A8, "children": True},
                ),
            },
        ),
    },
    "yoshis_story": {
        "type": "yoshis_story_base",
        "name": "Yoshi's Story Base",
        "file": "GrSt.dat",
        "color": "#7a6a5a",
        "texture": "yoshis_platform",
        "bounds": (-80.0, -195.0, 80.0, 0.0),
        "legacy": (0.0, -20.0, 112.0, 40.0),
        "visual_descriptor": 3,
        "visual_groups": (
            {
                "id": "playable_mesh",
                "role": "playable island mesh",
                "runtime_editor_transform_strategy": "reparent",
                "roots": ({"offset": 0x16908},),
            },
            {
                "id": "attached_scenery",
                "role": "base-attached paper scenery",
                "runtime_editor_transform_strategy": "reparent",
                "roots": ({"offset": 0x16948},),
            },
        ),
    },
    "final_destination": {
        "type": "final_destination_base",
        "name": "Final Destination Base",
        "file": "GrNLa.dat",
        "color": "#4a5a8a",
        "texture": "fd_main",
        "bounds": (-85.5657, -55.3882, 85.5657, 0.0),
        "legacy": (0.0, -20.0, 171.14, 40.0),
        "visual_descriptor": 3,
        "visual_groups": (
            {
                "id": "playable_mesh",
                "role": "playable base mesh",
                # FD's native animation initializes its materials; detached
                # bind-pose DObjs retain magenta placeholder floor graphics.
                # Keep the complete descriptor hierarchy and animate it in
                # place, linked to the runtime base transform like Dream Land.
                "transform_strategy": "native_root",
                "roots": ({"offset": 0x0F448, "children": True},),
            },
            {
                "id": "attached_scenery",
                "role": "base-attached foreground detail",
                "transform_strategy": "native_root",
                # Retail map objects 1/2 are the near/far floor graphics at
                # y=0. They belong to the platform, not the distant scene.
                "roots": ({"offset": 0x10048}, {"offset": 0x105C8}),
            },
        ),
    },
    "fountain_of_dreams": {
        "type": "fountain_base",
        "name": "Fountain of Dreams Base",
        "file": "GrIz.dat",
        "color": "#5a6a8a",
        "texture": "fod_platform",
        "bounds": (-84.4634, -329.90939, 84.4634, 0.8317),
        "legacy": (0.0, -20.0, 136.7, 40.0),
        "visual_descriptor": 3,
        "visual_groups": (
            {
                "id": "playable_mesh",
                "role": "playable fountain mesh",
                "roots": ({"offset": 0xF4928},),
            },
            {
                "id": "attached_scenery",
                "role": "base-attached fountain architecture and reflections",
                "roots": (
                    {"offset": 0xF4968, "children": True, "siblings": True},
                ),
            },
        ),
    },
}


def _round(value: float) -> float:
    return round(float(value), 5)


def _definition(stage_id: str) -> dict[str, Any]:
    info = _PREFAB_INFO[stage_id]
    left, bottom, right, top = info["bounds"]
    x = (left + right) / 2.0
    y = (bottom + top) / 2.0
    width = right - left
    height = top - bottom
    floor_slots = {2: 2, 3: 3, 6: 6} if stage_id == "yoshis_story" else {}
    segments = []
    for line_id, start, end, direction, prop, material, prev0, next0 in _RAW_BASE_LINES[stage_id]:
        segment = {
            "sourceLineId": line_id,
            "from": [_round(start[0] - x), _round(start[1] - y)],
            "to": [_round(end[0] - x), _round(end[1] - y)],
            "direction": direction,
            "propertyFlags": prop,
            "sourceMaterial": material,
            "inheritMaterial": True,
            "transformDirection": True,
            "prev0": prev0,
            "next0": next0,
        }
        if line_id in floor_slots:
            segment["nativeFloorSlot"] = floor_slots[line_id]
        segments.append(segment)

    component_id = str(info["type"])
    source_groups = []
    source_roots = []
    for source_group in info["visual_groups"]:
        roots = [deepcopy(root) for root in source_group["roots"]]
        source_groups.append(
            {
                "id": str(source_group["id"]),
                "role": str(source_group["role"]),
                "transformWithBase": True,
                "transformStrategy": str(
                    source_group.get("transform_strategy", "clone")
                ),
                "runtimeEditorTransformStrategy": str(
                    source_group.get(
                        "runtime_editor_transform_strategy",
                        source_group.get("transform_strategy", "clone"),
                    )
                ),
                "roots": roots,
            }
        )
        source_roots.extend(deepcopy(roots))
    return {
        "schema": NEUTRAL_BASE_PREFAB_SCHEMA,
        "id": component_id,
        "name": info["name"],
        "kind": "gameplay",
        "surfaceEditable": True,
        "source": {
            "stage": stage_id,
            "file": info["file"],
            "method": "vanilla_base_prefab",
        },
        "block": {
            "type": component_id,
            "x": _round(x),
            "y": _round(y),
            "width": _round(width),
            "height": _round(height),
            "rotation": 0.0,
            "dropThrough": False,
            "ledgeGrab": True,
            "material": "native",
            "color": info["color"],
            "texture": info["texture"],
            "collisionSegments": segments,
            "collisionReferenceWidth": _round(width),
            "collisionReferenceHeight": _round(height),
            "collisionReferenceRotation": 0.0,
        },
        "visual": {
            "kind": "native_base_prefab",
            "assetRef": f"vanilla/{stage_id}/base",
            "modelAsset": info["file"],
            "role": "playable base and attached near-field scenery",
            "sourceTransform": {
                "x": _round(x),
                "y": _round(y),
                "width": _round(width),
                "height": _round(height),
                "rotation": 0.0,
            },
            "sourceDescriptor": int(info["visual_descriptor"]),
            "sourceGroups": source_groups,
            # Kept as a flattened compatibility view for inventories and
            # older tooling. The patcher treats sourceGroups as authoritative.
            "sourceRoots": source_roots,
            "distantScenePolicy": "preserve_world_space",
            "independentPlatformPolicy": "preserve_component_transform",
        },
        "collision": {
            "shape": "explicit_segments",
            "role": "complete playable base",
            "enabled": True,
            "segmentCount": len(segments),
            "surfaceMaterialMode": "native_or_component_override",
        },
        "legacyTransform": {
            "x": info["legacy"][0],
            "y": info["legacy"][1],
            "width": info["legacy"][2],
            "height": info["legacy"][3],
        },
    }


NEUTRAL_BASE_PREFABS = {
    stage_id: _definition(stage_id)
    for stage_id in _PREFAB_INFO
}
NEUTRAL_BASE_PREFABS_BY_TYPE = {
    definition["id"]: definition
    for definition in NEUTRAL_BASE_PREFABS.values()
}


def neutral_base_prefabs() -> dict[str, dict[str, Any]]:
    return deepcopy(NEUTRAL_BASE_PREFABS)


def neutral_base_component_definitions() -> dict[str, dict[str, Any]]:
    return deepcopy(NEUTRAL_BASE_PREFABS_BY_TYPE)


def neutral_base_definition_for_type(block_type: object) -> dict[str, Any] | None:
    definition = NEUTRAL_BASE_PREFABS_BY_TYPE.get(str(block_type or ""))
    return deepcopy(definition) if definition is not None else None


def neutral_base_visual_descriptor(stage_id: object) -> int | None:
    """Return the runtime-created descriptor that owns a neutral stage base."""
    info = _PREFAB_INFO.get(str(stage_id or ""))
    return int(info["visual_descriptor"]) if info is not None else None


NEUTRAL_BASE_STAGE_BY_TYPE = {
    str(info["type"]): stage_id for stage_id, info in _PREFAB_INFO.items()
}


def neutral_base_stage_for_type(block_type: object) -> str | None:
    return NEUTRAL_BASE_STAGE_BY_TYPE.get(str(block_type or ""))


_PLATFORM_PREFAB_INFO: dict[str, dict[str, Any]] = {
    "battlefield_left_platform": {
        "name": "Battlefield Left Platform",
        "stage": "battlefield",
        "file": "GrNBa.dat",
        "transform": (-48.5, 33.0, 47.0, 2.0),
        "slot": "left",
        "color": "#7aaa6a",
        "texture": "battlefield_platform",
    },
    "battlefield_right_platform": {
        "name": "Battlefield Right Platform",
        "stage": "battlefield",
        "file": "GrNBa.dat",
        "transform": (48.5, 33.0, 47.0, 2.0),
        "slot": "right",
        "color": "#7aaa6a",
        "texture": "battlefield_platform",
    },
    "battlefield_top_platform": {
        "name": "Battlefield Top Platform",
        "stage": "battlefield",
        "file": "GrNBa.dat",
        "transform": (0.0, 67.0, 47.0, 2.0),
        "slot": "top",
        "color": "#7aaa6a",
        "texture": "battlefield_platform",
    },
    "dream_land_left_platform": {
        "name": "Dream Land Left Platform",
        "stage": "dream_land",
        "file": "GrOp.dat",
        "transform": (-46.56, 29.14, 29.67, 2.0),
        "color": "#8a9a7a",
        "texture": "dreamland_platform",
    },
    "dream_land_right_platform": {
        "name": "Dream Land Right Platform",
        "stage": "dream_land",
        "file": "GrOp.dat",
        "transform": (47.39, 29.24, 31.37, 2.0),
        "color": "#8a9a7a",
        "texture": "dreamland_platform",
    },
    "dream_land_top_platform": {
        "name": "Dream Land Top Platform",
        "stage": "dream_land",
        "file": "GrOp.dat",
        "transform": (0.0, 50.43, 38.04, 2.0),
        "color": "#8a9a7a",
        "texture": "dreamland_platform",
    },
    "yoshis_story_left_platform": {
        "name": "Yoshi's Story Left Platform",
        "stage": "yoshis_story",
        "file": "GrSt.dat",
        "transform": (-62.5, 32.5, 45.0, 2.0),
        "color": "#9a8a7a",
        "texture": "yoshis_platform",
    },
    "yoshis_story_right_platform": {
        "name": "Yoshi's Story Right Platform",
        "stage": "yoshis_story",
        "file": "GrSt.dat",
        "transform": (62.5, 32.5, 45.0, 2.0),
        "color": "#9a8a7a",
        "texture": "yoshis_platform",
    },
    "yoshis_story_top_platform": {
        "name": "Yoshi's Story Top Platform",
        "stage": "yoshis_story",
        "file": "GrSt.dat",
        "transform": (0.0, 59.0, 45.0, 2.0),
        "color": "#aa9a8a",
        "texture": "yoshis_platform",
    },
    "fountain_left_platform": {
        "name": "Fountain of Dreams Left Platform",
        "stage": "fountain_of_dreams",
        "file": "GrIz.dat",
        "transform": (-49.0, 25.0, 38.0, 2.0),
        "color": "#7a8aaa",
        "texture": "fod_platform",
    },
    "fountain_right_platform": {
        "name": "Fountain of Dreams Right Platform",
        "stage": "fountain_of_dreams",
        "file": "GrIz.dat",
        "transform": (49.0, 25.0, 38.0, 2.0),
        "color": "#7a8aaa",
        "texture": "fod_platform",
    },
}


_PLATFORM_PICKER_NAMES = {
    "battlefield": "Battlefield Platform",
    "dream_land": "Dream Land Platform",
    "yoshis_story": "Yoshi's Story Platform",
    "fountain_of_dreams": "Fountain of Dreams Platform",
}


def _platform_definition(component_id: str, info: dict[str, Any]) -> dict[str, Any]:
    x, y, width, height = info["transform"]
    block = {
        "type": component_id,
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "rotation": 0.0,
        "dropThrough": True,
        "ledgeGrab": False,
        "material": "native",
        "color": info["color"],
        "texture": info["texture"],
    }
    if info.get("slot"):
        block["slot"] = info["slot"]
    return {
        "schema": NEUTRAL_PLATFORM_PREFAB_SCHEMA,
        "id": component_id,
        "name": info["name"],
        "kind": "gameplay",
        "surfaceEditable": True,
        "source": {
            "stage": info["stage"],
            "file": info["file"],
            "method": "vanilla_platform_prefab",
        },
        "block": block,
        "visual": {
            "kind": "native_stage_piece",
            "assetRef": f"vanilla/{info['stage']}/{component_id}",
            "modelAsset": info["file"],
            "role": "playable drop-through platform",
            "sourceTransform": {
                "x": x,
                "y": y,
                "width": width,
                "height": height,
                "rotation": 0.0,
            },
        },
        "collision": {
            "shape": "surface",
            "role": "drop-through platform",
            "enabled": True,
            "dropThrough": True,
            "ledgeGrab": False,
            "material": "native",
        },
        "runtimeEditorPicker": {
            "family": f"{info['stage']}_platform",
            "name": _PLATFORM_PICKER_NAMES[info["stage"]],
        },
    }


NEUTRAL_PLATFORM_COMPONENTS = {
    component_id: _platform_definition(component_id, info)
    for component_id, info in _PLATFORM_PREFAB_INFO.items()
}


def neutral_platform_component_definitions() -> dict[str, dict[str, Any]]:
    return deepcopy(NEUTRAL_PLATFORM_COMPONENTS)
