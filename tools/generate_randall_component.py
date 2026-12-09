#!/usr/bin/env -S uv run python
"""Curate Randall's exact retail cloud sprite and portable platform contract."""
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
from stage_builder import raw_blocks_dir


def build_visual_inventory(source_path: Path) -> dict:
    inventory = decode_source_stage_visual_inventory(
        source_path, stage_name="Yoshi's Story", stage_id="yoshis_story",
        project="Super Smash Bros. Melee NTSC-U Rev 2", source_file="/GrSt.dat",
    )
    groups = [group for group in inventory["visual_groups"]
              if group["descriptor_index"] == 2
              and group["jobj_offset"] == "0x183C8"
              and group["pobj_offset"] == "0x18360"]
    if len(groups) != 1 or not groups[0]["runtime_static_supported"]:
        raise ValueError("Retail Randall sprite ownership no longer matches")
    return {"schema": inventory["schema"], "source": inventory["source"],
            "visual_groups": groups}


def build_manifest(source_path: Path) -> dict:
    dat = DatFile(str(source_path))
    group = build_visual_inventory(source_path)["visual_groups"][0]
    selector = _source_dobj_reference(_curated_owned_visual(
        group, curation_key="randall_cloud", collision_group_index=0))
    line = dat.get_coll_data().lines[0]
    collision = dat.get_coll_data()
    if (collision.vertices[line.v0], collision.vertices[line.v1], line.lo_flags) != (
        (-8.75, 7.5), (8.25, 7.5), 0x100
    ):
        raise ValueError("Retail Randall collision no longer matches")
    # The authoring origin is the collision midpoint, not the sprite center.
    # Its texture has transparent padding; do not widen contact to the quad.
    source_transform = {
        "x": -137.0, "y": -47.5, "width": 17.0, "height": 26.0,
        "rotation": 0.0,
    }
    source = {
        "project": "Super Smash Bros. Melee NTSC-U Rev 2",
        "stage": "Yoshi's Story", "stageId": "yoshis_story",
        "file": "/GrSt.dat", "sourceDat": ".runtime/stage-builder/raw/GrSt.dat",
        "size": len(dat.raw), "sha1": hashlib.sha1(dat.raw).hexdigest(),
        "method": "curated_retail_randall_sprite",
    }
    # Keep reviewed metadata here so regenerating the manifest preserves it.
    # The reviewed-library gate rejects emitted assets that differ from this
    # tested asset; update this evidence only after another runtime review.
    proof = {
        "schema": "melee.stage_builder.cross_host_dolphin_proof/v1",
        "state": "verified", "required": True,
        "policy": "curated_exact_source_selectors",
        "host": "battlefield",
        "isoSha1": "f83572d33520b98fa93827c3e87ecc5a4bfd919e",
        "assetSha256": "a805cb94202774ba354ee48db636aca7e50fb8e1ed3ea60bc5b864091f9cd450",
        "artifacts": [
            ".runtime/artifacts/randall-fixed/battlefield-visual-review.json",
            ".runtime/artifacts/randall-fixed/carry-analysis.json",
            ".runtime/artifacts/randall-fixed/screenshots/randall-carry-60.png",
            ".runtime/artifacts/randall-fixed/screenshots/randall-carry-300.png",
        ],
        "reason": "Fresh Battlefield-host screenshots show the exact cloud supporting Fox at two positions; 42 grounded telemetry samples span 80 horizontal and 24 vertical units.",
    }
    definition = {
        "schema": COMPONENT_SCHEMA, "id": "yoshis_story_randall",
        "name": "Randall the Cloud", "kind": "gameplay",
        "source": source, "reusable": True, "surfaceEditable": True,
        "runtimeEditorCatalogExtension": True,
        "block": {
            "type": "rot_platform", "x": -100.0, "y": -20.0,
            "width": 17.0, "height": 26.0, "rotation": 0.0,
            "dropThrough": True, "ledgeGrab": False, "techable": True,
            "material": "native", "color": "#f6f2ed",
            "visualHeight": 26.0, "visualAnchor": "center",
            "motion": {
                "type": "path", "period": 600, "phase": 0,
                "points": [
                    {"dx": 0.0, "dy": 0.0}, {"dx": 200.0, "dy": 0.0},
                    {"dx": 0.0, "dy": -50.0}, {"dx": -200.0, "dy": 0.0},
                ],
            },
        },
        "visual": {
            "kind": "source_mesh_reference", "role": "moving cloud platform",
            "assetRef": "vanilla/yoshis_story/randall",
            "modelAsset": "yoshis_story_randall_visuals", "sourceDObjs": [selector],
            "sourceTransform": source_transform,
        },
        "collision": {
            "shape": "horizontal_platform", "sourceLines": [0],
            "sourceJoints": [0], "segmentCount": 1,
            "dropThrough": True, "ledgeGrab": False,
            "techable": True, "material": "native",
        },
        "sourceCuration": {
            "schema": "melee.stage_builder.source_component_curation/v1",
            "key": "randall_cloud", "sourceCollisionLines": [0],
            "sourceCollisionJoints": [0], "collisionMode": "horizontal_platform",
            "sourceVisualSelectors": [{"descriptor": 2, "dobjIndex": 0,
                                       "pobjOffset": "0x18360", "vdlOffset": "0x182C8"}],
            "sourceBindTransform": source_transform,
            "motionPolicy": "controlled_authoring_replacement",
            "sourceCallbacksImported": False,
            "runtimeContract": {
                "visual": "One exact cloud texture quad; all other map objects excluded.",
                "collision": "Retail 17-unit floor, centered 0.25 units left and 7.5 units above sprite origin.",
                "motion": "Editable four-point, 600-frame generic loop relative to placement; native route timing and puff effects are not imported.",
            },
        },
        "runtimeEditorPicker": {"family": "yoshis_story_randall", "name": "Randall the Cloud"},
        "crossHostDolphinProof": proof,
    }
    return {
        "schema": "melee.stage_builder.source_component_manifest/v1",
        "stage_id": "yoshis_story_randall", "name": "Randall portable component",
        "source": source, "definitions": [definition],
        "gameplay_components": [definition["id"]], "decorative_components": [],
        "selection": {"policy": "curated_exact_source_selectors",
                      "crossHostDolphinProof": proof},
    }


if __name__ == "__main__":
    source_path = raw_blocks_dir() / "GrSt.dat"
    output = ROOT / "stage-editor/components/manifests/yoshis_story_randall_portable_manifest.json"
    output.write_text(json.dumps(build_manifest(source_path), indent=2) + "\n")
    inventory = ROOT / "stage-editor/components/assets/yoshis_story_randall_visuals.json"
    inventory.write_text(json.dumps(build_visual_inventory(source_path), indent=2) + "\n")
    print(output)
