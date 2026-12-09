#!/usr/bin/env -S uv run python
"""Curate Beyond Melee Smashville's moving platform without its scene callbacks."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "stage-editor"))

from component_schema import COMPONENT_SCHEMA
from dat_parser import DatFile
from hyrule64_visuals import decode_source_stage_visual_inventory
from source_stage_importer import _curated_owned_visual, _source_dobj_reference

COMPONENT_ID = "beyond_melee_smashville_moving_platform"
SOURCE_PATH = ROOT / "stage-editor/external-stages/beyond_melee_1_1_1/source-dats/GrSv.dat"
SOURCE_SHA1 = "c1d0d44f87cc1139b8ef5e017284d6760de80cd9"
# Every mesh beneath descriptor 2's moving-platform joint 0x125B68.
# The descriptor root's 21 scenery DObjs are deliberately not selected.
SOURCE_SELECTORS = (
    (0x125BA8, 0x1269B8), (0x125BE8, 0x126870),
    (0x125C28, 0x126728), (0x125C68, 0x126600),
    (0x125CA8, 0x1264F0), (0x125CE8, 0x1263E0),
    (0x125D28, 0x126298), (0x125D68, 0x126150),
    (0x125DA8, 0x126008), (0x125DE8, 0x125EF8),
)


def build_visual_inventory(source_path: Path = SOURCE_PATH) -> dict:
    if hashlib.sha1(source_path.read_bytes()).hexdigest() != SOURCE_SHA1:
        raise ValueError("Smashville source DAT does not match the curated Beyond Melee asset")
    inventory = decode_source_stage_visual_inventory(
        source_path, stage_name="Smashville", stage_id="beyond_melee_smashville",
        project="Beyond Melee 1.1.1", source_file="/GrSv.dat",
    )
    groups = [group for group in inventory["visual_groups"]
              if group["descriptor_index"] == 2
              and (int(group["jobj_offset"], 16), int(group["pobj_offset"], 16))
              in SOURCE_SELECTORS]
    if (len(groups) != len(SOURCE_SELECTORS)
            or any(not group["runtime_static_supported"]
                   or group["dobj_index"] != 0 or group["pobj_index"] != 0
                   for group in groups)):
        raise ValueError("Smashville moving-platform mesh ownership no longer matches")
    return {"schema": inventory["schema"], "source": inventory["source"],
            "visual_groups": groups}


def build_manifest(source_path: Path = SOURCE_PATH) -> dict:
    groups = build_visual_inventory(source_path)["visual_groups"]
    dat = DatFile(str(source_path))
    collision = dat.get_coll_data()
    line = collision.lines[0]
    if (collision.vertices[line.v0], collision.vertices[line.v1],
            line.hi_flags, line.lo_flags) != ((-25.0, 0.0), (25.0, 0.0), 1, 0x100):
        raise ValueError("Smashville moving-platform floor no longer matches")
    joint = collision.joints[1]
    if (joint.floor_start, joint.floor_count, joint.vtx_start, joint.vtx_count) != (0, 1, 0, 2):
        raise ValueError("Smashville moving-platform collision joint no longer matches")
    selectors = [_source_dobj_reference(_curated_owned_visual(
        group, curation_key="smashville_moving_platform", collision_group_index=1))
        for group in groups]
    # Center on the visible deck, not the animated source joint's bind origin.
    # Keep the native 50-unit floor: the mesh is 47.6758 units wide, with the
    # source floor extending 1.1621 units past the art on each end.
    source_transform = {
        "x": 56.7296, "y": 27.1679, "width": 50.0, "height": 3.5,
        "rotation": 0.0,
    }
    source = {
        "project": "Beyond Melee 1.1.1", "stage": "Smashville",
        "stageId": "beyond_melee_smashville", "file": "/GrSv.dat",
        "sourceDat": SOURCE_PATH.relative_to(ROOT).as_posix(),
        "size": len(dat.raw), "sha1": SOURCE_SHA1,
        "method": "curated_smashville_moving_platform_subtree",
    }
    proof = {
        "schema": "melee.stage_builder.cross_host_dolphin_proof/v1",
        "state": "verified", "required": True,
        "policy": "curated_exact_source_selectors",
        "artifacts": [
            ".runtime/artifacts/component-motion-parity-2026-10-04/delivery-carry-0/carry-analysis.json",
            ".runtime/artifacts/component-motion-parity-2026-10-04/delivery-carry-1/carry-analysis.json",
            ".runtime/artifacts/component-motion-parity-2026-10-04/delivery-carry-0/visual-review.json",
        ],
        "reason": "Scaled exact mesh supports and carries fighters through repeated diagonal cycles on Battlefield and Final Destination; per-component pixel/contact checks pass. Host-base rendering is reviewed separately.",
    }
    definition = {
        "schema": COMPONENT_SCHEMA, "id": COMPONENT_ID,
        "name": "Smashville Moving Platform", "kind": "gameplay",
        "source": source, "reusable": True, "surfaceEditable": True,
        "runtimeEditorCatalogExtension": True,
        "block": {
            "type": "rot_platform", "x": 0.0, "y": 35.0,
            "width": 50.0, "height": 3.5, "rotation": 0.0,
            "dropThrough": True, "ledgeGrab": False, "techable": True,
            "material": "native", "color": "#b8a07b",
            "visualHeight": 3.5, "visualAnchor": "center",
            "motion": {
                "type": "linear", "period": 240, "phase": 0,
                # Deltas are cumulative: both endpoints are relative to
                # placement, while resizing/rotating affects only geometry.
                "points": [{"dx": -40.0, "dy": 0.0}, {"dx": 80.0, "dy": 0.0}],
            },
        },
        "visual": {
            "kind": "source_mesh_reference", "role": "moving platform",
            "assetRef": "beyond_melee/smashville/moving_platform",
            "modelAsset": f"{COMPONENT_ID}_visuals", "sourceDObjs": selectors,
            "sourceTransform": source_transform,
        },
        "collision": {
            "shape": "horizontal_platform", "sourceLines": [0],
            "sourceJoints": [1], "segmentCount": 1,
            "dropThrough": True, "ledgeGrab": False,
            "techable": True, "material": "native",
        },
        "sourceCuration": {
            "schema": "melee.stage_builder.source_component_curation/v1",
            "key": "smashville_moving_platform", "sourceCollisionLines": [0],
            "sourceCollisionJoints": [1], "collisionMode": "horizontal_platform",
            "sourceVisualSelectors": [
                {key: selector[key] for key in
                 ("descriptor", "jobjOffset", "dobjIndex", "pobjOffset", "vdlOffset")}
                for selector in selectors
            ],
            "sourceBindTransform": source_transform,
            "motionPolicy": "controlled_authoring_replacement",
            "sourceCallbacksImported": False,
            "runtimeContract": {
                "visual": "All ten exact meshes beneath source moving-platform joint 0x125B68; main-stage scenery and native animations excluded.",
                "collision": "Native 50-unit drop-through floor centered on the visible deck, retaining 1.1621 units of source collision overhang at each end.",
                "motion": "Two editable placement-relative 2D endpoints, initially (-40, 0) and (40, 0), with a 240-frame generic ping-pong period. Geometry scaling and rotation do not change the route; native callbacks are not imported.",
            },
        },
        "runtimeEditorPicker": {"family": COMPONENT_ID, "name": "Smashville Moving Platform"},
        "crossHostDolphinProof": proof,
    }
    return {
        "schema": "melee.stage_builder.source_component_manifest/v1",
        "stage_id": COMPONENT_ID, "name": "Smashville moving platform portable component",
        "source": source, "definitions": [definition],
        "gameplay_components": [COMPONENT_ID], "decorative_components": [],
        "selection": {"policy": "curated_exact_source_selectors",
                      "crossHostDolphinProof": proof},
    }


if __name__ == "__main__":
    manifest = ROOT / f"stage-editor/components/manifests/{COMPONENT_ID}_portable_manifest.json"
    manifest.write_text(json.dumps(build_manifest(), indent=2) + "\n")
    inventory = ROOT / f"stage-editor/components/assets/{COMPONENT_ID}_visuals.json"
    inventory.write_text(json.dumps(build_visual_inventory(), indent=2) + "\n")
    print(manifest)
