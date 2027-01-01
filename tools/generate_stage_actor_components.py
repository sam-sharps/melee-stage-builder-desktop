#!/usr/bin/env -S uv run python
"""Curate stage actors and Dream Land terrain with disjoint source ownership."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "stage-editor"))
from component_schema import COMPONENT_SCHEMA
from hyrule64_visuals import decode_source_stage_visual_inventory
from native_base_snapshot import bake_shared_joint_meshes
from source_stage_importer import _curated_owned_visual, _source_dobj_reference
from stage_components import component_definition
from stage_actor_assets import prepare_whispy_source, WHISPY_SOURCE_METHOD, WHISPY_RETAIL_SHA1

WHISPY = "dream_land_whispy"
TORNADO = "akaneia_hyrule64_tornado"
TERRAIN = "dream_land_terrain"
WHISPY_JOINTS = {0x22A8, 0x22E8, 0x2328, 0x2368, 0x23A8,
                 0x3428, 0x3468, 0x34A8, 0x34E8, 0x3528}
WHISPY_CANOPY = (0x2428, 4)
MANIFESTS = ROOT / "stage-editor/components/manifests"
ASSETS = ROOT / "stage-editor/components/assets"
# The asset pack pins the terrain's manifest, which lacks two bushes, the
# leaves over Whispy and the flowers. stage_components adds them from this file.
SCENERY = ROOT / "stage-editor/components/dream-land-scenery.json"


def is_whispy_mesh(group: dict) -> bool:
    """Native ownership removed from the original terrain, before derivation."""
    joint = int(group.get("jobj_offset") or group["jobjOffset"], 0)
    dobj = int(group.get("dobj_index", group.get("dobjIndex", -1)))
    return joint in WHISPY_JOINTS or (joint, dobj) == WHISPY_CANOPY


def is_whispy_actor_mesh(group: dict) -> bool:
    joint = int(group.get("jobj_offset") or group["jobjOffset"], 0)
    return joint in WHISPY_JOINTS or joint == WHISPY_CANOPY[0]


def actor_inventory(prototype: str) -> dict:
    if prototype == WHISPY:
        path = prepare_whispy_source()
        result = decode_source_stage_visual_inventory(
            path, stage_name="Dream Land", project="Super Smash Bros. Melee",
            source_file="/GrOp.dat", stage_id="dream_land")
        result["visual_groups"] = [g for g in result["visual_groups"] if is_whispy_actor_mesh(g)]
        expected = 15
    elif prototype == TORNADO:
        path = ASSETS / "akaneia_hyrule64/GrOHy.dat"
        result = decode_source_stage_visual_inventory(
            path, stage_name="Hyrule Castle 64", project="Akaneia Build",
            source_file="/GrOHy.dat", stage_id="akaneia_hyrule_castle_64",
            joint_roots={0: 0x6DA28})
        expected = 2
    else:
        raise ValueError(f"Unknown stage actor: {prototype}")
    if len(result["visual_groups"]) != expected or any(
            not g["runtime_static_supported"] for g in result["visual_groups"]):
        raise ValueError(f"Stage actor ownership changed: {prototype}")
    return result


def _retain_identical_proof(definition: dict, previous_path: Path) -> None:
    if not previous_path.exists():
        return
    previous = json.loads(previous_path.read_text())["definitions"][0]
    # Normalize tuple-valued source roots to their saved JSON list form. Proof
    # covers the complete definition: source, ownership, transforms and behavior.
    unproved = lambda item: json.dumps(
        {key: value for key, value in item.items() if key != "crossHostDolphinProof"},
        sort_keys=True, separators=(",", ":"))
    if unproved(previous) == unproved(definition):
        definition["crossHostDolphinProof"] = deepcopy(previous.get(
            "crossHostDolphinProof", definition["crossHostDolphinProof"]))


def actor_manifest(prototype: str) -> dict:
    inventory = actor_inventory(prototype)
    whispy = prototype == WHISPY
    name = "Whispy Woods" if whispy else "Hyrule Tornado"
    bounds = [g["bounds"] for g in inventory["visual_groups"]]
    left, right = min(b["left"] for b in bounds), max(b["right"] for b in bounds)
    bottom, top = min(b["bottom"] for b in bounds), max(b["top"] for b in bounds)
    transform = {"x": round((left + right) / 2, 6), "y": round((bottom + top) / 2, 6),
                 "width": round(right - left, 6), "height": round(top - bottom, 6), "rotation": 0.0}
    selectors = [_source_dobj_reference(_curated_owned_visual(
        group, curation_key=prototype, collision_group_index=0))
        for group in inventory["visual_groups"]]
    if not whispy:
        for selector in selectors:
            selector["jointRoot"] = "0x6DA28"
    source = {"project": inventory["source"]["project"],
              "stage": inventory["source"]["stage"],
              "stageId": inventory["source"]["stage_id"],
              "sourceDat": inventory["source"]["path"],
              "file": inventory["source"]["file"],
              "sha1": inventory["source"]["sha1"],
              "method": "curated_stage_actor"}
    if whispy:
        source.update(method=WHISPY_SOURCE_METHOD,
                      originalSourceDat=".runtime/stage-builder/raw/GrOp.dat",
                      originalSha1=WHISPY_RETAIL_SHA1)
    proof = {"state": "needs_playtest", "required": True,
             "policy": "curated_exact_source_selectors", "artifacts": []}
    definition = {
        "schema": COMPONENT_SCHEMA, "id": prototype, "name": name, "kind": "actor",
        "source": source, "reusable": True, "surfaceEditable": False,
        "runtimeEditorCatalogExtension": True,
        "block": {"type": "rot_platform", **transform, "collision": False,
                  "visualOnly": True, "visualAnchor": "center", "visualHeight": transform["height"],
                  "color": "#6f9745" if whispy else "#d2c5ab"},
        "visual": {"kind": "source_mesh_reference", "role": "background wind character" if whispy else "foreground tornado",
                   "renderLayer": "background" if whispy else "foreground",
                   "assetRef": f"actors/{prototype}", "modelAsset": f"{prototype}_visuals",
                   "sourceDObjs": selectors, "sourceTransform": transform},
        "collision": {"enabled": False},
        "runtimeEditorPicker": {"family": prototype, "name": name},
        "sourceCuration": {"schema": "melee.stage_builder.source_component_curation/v1",
                           "key": prototype, "sourceCallbacksImported": False,
                           "runtimeContract": {"effect": "stage-wide periodic wind" if whispy else "local lifting tornado",
                                               "collision": "No solid collision; effect follows the live actor instance."}},
        "crossHostDolphinProof": proof,
    }
    if whispy:
        definition["sourceCuration"]["canopy"] = {
            "joint": "0x02428", "dobjIndices": [0, 1, 2, 3, 4],
            "scaleX": 0.48, "translateX": -17.0,
            "note": "Complete leaf crown compressed over the central trunk; original terrain archive is unchanged.",
        }
    if not whispy:
        definition["block"]["motion"] = {
            "type": "linear", "period": 360, "phase": 0,
            "points": [{"dx": -25.0, "dy": 0.0}, {"dx": 50.0, "dy": 0.0}],
        }
    _retain_identical_proof(definition, MANIFESTS / f"{prototype}_portable_manifest.json")
    return {"schema": "melee.stage_builder.source_component_manifest/v1",
            "stage_id": prototype, "name": name, "source": source,
            "definitions": [definition], "actor_components": [prototype],
            "gameplay_components": [], "decorative_components": []}


def terrain_manifest() -> dict:
    definition = component_definition("dream_land_base")
    definition["id"] = TERRAIN
    definition["name"] = "Dream Land Terrain"
    definition["reusable"] = True
    definition["runtimeEditorCatalogExtension"] = True
    definition["source"]["sourceDat"] = ".runtime/stage-builder/raw/GrOp.dat"
    definition["source"]["method"] = "curated_dream_land_terrain_without_whispy"
    inventory = decode_source_stage_visual_inventory(ROOT / definition["source"]["sourceDat"])
    definition["source"]["sha1"] = inventory["source"]["sha1"]
    groups = [g for g in inventory["visual_groups"] if not is_whispy_mesh(g) and (
        g["descriptor_index"] == 5 or (g["descriptor_index"] == 4 and
        int(g["jobj_offset"], 0) not in (0x10AC8, 0x10B08, 0x10B48)))]
    # The asset pack pins these bytes; "Get assets" fails if the selection changes.
    if len(groups) != 33 or any(not g["runtime_static_supported"] for g in groups):
        raise ValueError("Dream Land terrain ownership changed")
    definition["visual"]["kind"] = "source_mesh_reference"
    definition["visual"]["sourceDObjs"] = [_source_dobj_reference(g) for g in groups]
    definition["visual"]["modelAsset"] = f"{TERRAIN}_visuals"
    definition["visual"]["role"] = "playable terrain and surrounding vegetation; Whispy is separate"
    definition["runtimeEditorPicker"] = {"family": TERRAIN, "name": definition["name"]}
    definition["block"]["type"] = "rot_platform"
    definition.pop("legacyTransform", None)
    definition["crossHostDolphinProof"] = {"state": "needs_playtest", "required": True,
        "policy": "curated_exact_source_selectors", "artifacts": []}
    _retain_identical_proof(definition, MANIFESTS / f"{TERRAIN}_portable_manifest.json")
    return {"schema": "melee.stage_builder.source_component_manifest/v1",
            "stage_id": TERRAIN, "name": definition["name"], "source": definition["source"],
            "definitions": [definition], "gameplay_components": [TERRAIN], "decorative_components": []}


def terrain_scenery() -> list[dict]:
    path = ROOT / ".runtime/stage-builder/raw/GrOp.dat"
    groups = decode_source_stage_visual_inventory(path)["visual_groups"]
    # Each row of flowers hangs between two joints, so the stage builder freezes it.
    flowers = {g["pobj_offset"] for g in groups if not g["runtime_static_supported"]}
    with tempfile.TemporaryDirectory() as folder:
        frozen = Path(folder) / path.name
        frozen.write_bytes(bake_shared_joint_meshes(path, sorted(int(at, 0) for at in flowers))[0])
        groups = decode_source_stage_visual_inventory(frozen)["visual_groups"]
    return [_source_dobj_reference(g) for g in groups if g["jobj_offset"] in ("0x035A8", "0x035E8")
            or (int(g["jobj_offset"], 0), g["dobj_index"]) == WHISPY_CANOPY or g["pobj_offset"] in flowers]


def terrain_inventory(definition: dict) -> dict:
    inventory = decode_source_stage_visual_inventory(ROOT / definition["source"]["sourceDat"])
    selectors = {(s["jobjOffset"], s["dobjIndex"], s["pobjOffset"])
                 for s in definition["visual"]["sourceDObjs"]}
    inventory["visual_groups"] = [g for g in inventory["visual_groups"]
                                  if (g["jobj_offset"], g["dobj_index"], g["pobj_offset"]) in selectors]
    return inventory


def main() -> None:
    for prototype in (WHISPY, TORNADO):
        (MANIFESTS / f"{prototype}_portable_manifest.json").write_text(json.dumps(actor_manifest(prototype), indent=2) + "\n")
        (ASSETS / f"{prototype}_visuals.json").write_text(json.dumps(actor_inventory(prototype), indent=2) + "\n")
    SCENERY.write_text(json.dumps(terrain_scenery(), separators=(",", ":")) + "\n")
    terrain = terrain_manifest()
    (MANIFESTS / f"{TERRAIN}_portable_manifest.json").write_text(json.dumps(terrain, indent=2) + "\n")
    inventory = terrain_inventory(terrain["definitions"][0])
    (ASSETS / f"{TERRAIN}_visuals.json").write_text(json.dumps(inventory, indent=2) + "\n")


if __name__ == "__main__":
    main()
