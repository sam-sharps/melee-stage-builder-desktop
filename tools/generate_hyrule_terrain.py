#!/usr/bin/env -S uv run python
"""Curate Hyrule's complete scene with five independent terrain pieces.

The legacy document split connected collision and shared position buffers into
overlapping fragments. These selectors partition triangles, not vertex indices:
each emitted wrapper owns its render state and can move or reshape independently.
The static sky owns a separate wrapper and never follows terrain edits.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "stage-editor"))
from dat_parser import DatFile
from hyrule64_visuals import decode_source_stage_visual_inventory
from source_stage_importer import _component_definition, _source_dobj_reference

SOURCE = ROOT / "stage-editor/components/assets/akaneia_hyrule64/GrOHy.dat"
MANIFEST = ROOT / "stage-editor/components/manifests/akaneia_hyrule64_terrain_manifest.json"
STAGE = ROOT / "stage-editor/stages/meta_stage_test_suite/18_hyrule_castle_64_original.json"
LEGACY_STAGE = ROOT / "tests/fixtures/stages/imported_templates/18_hyrule_castle_64_original.json"
ASSET_ID = "akaneia_hyrule64_editable"
TERRAIN_ID = "akaneia_hyrule64_terrain"
BACKGROUND_ID = "akaneia_hyrule64_sky"


def _key(selector):
    return int(selector["descriptor"]), int(selector["dobjIndex"]), int(selector["pobjOffset"], 0)


def _triangle_key(indices):
    # A selector may rotate its triangle's start vertex, but never its winding.
    a, b, c = map(int, indices)
    return min((a, b, c), (b, c, a), (c, a, b))


def _background_definition(dat, inventory, source):
    descriptor = dat.get_map_head().model_descs[1]
    # This source has an allocated but empty joint-animation array. Merely
    # seeing its nonzero pointer does not mean the sky needs animation support.
    if ((descriptor.anim_joint_ptr and dat.u32(descriptor.anim_joint_ptr))
            or descriptor.mat_anim_ptr or descriptor.shape_anim_ptr):
        raise ValueError("Hyrule background animation changed; review the static scene")
    groups = [g for g in inventory["visual_groups"] if g["descriptor_index"] == 1]
    if not groups or any(not g["runtime_static_supported"] for g in groups):
        raise ValueError("Hyrule background is not a complete static mesh")
    definition = _component_definition(
        {"id": ASSET_ID, "name": "Hyrule Castle 64"}, source, None, groups, 0,
        scenery_depth_offset=0,
    )
    definition.update(id=BACKGROUND_ID, name="Hyrule Castle 64 Sky", reusable=False)
    definition["block"]["type"] = BACKGROUND_ID
    definition["visual"].update(
        assetRef="akaneia/hyrule64/sky", modelAsset="akaneia_hyrule64_visuals",
        role="source background", renderLayer="background",
    )
    return definition


def build_manifest():
    if hashlib.sha1(SOURCE.read_bytes()).hexdigest() != "f7987665d0a600b31eeb27ac09160ba5cfebbd29":
        raise ValueError("Hyrule source changed; review triangle and collision ownership first")
    legacy = json.loads((MANIFEST.parent / "akaneia_hyrule64_portable_manifest.json").read_text())
    by_id = {d["id"]: d for d in legacy["definitions"]}
    pieces = []
    reserved = {}
    for suffix in ("lower_platform", "mid_platform", "top_platform", "tent_roof"):
        piece = deepcopy(by_id[f"akaneia_hyrule64_{suffix}"])
        piece["id"] = f"akaneia_hyrule64_editable_{suffix}"
        piece["reusable"] = True
        piece["runtimeEditorCatalogExtension"] = True
        piece.pop("reusePolicy", None)
        piece["runtimeEditorPicker"] = {"family": piece["id"], "name": piece["name"]}
        for selector in piece["visual"]["sourceDObjs"]:
            # The only unpartitioned tent selector is its dedicated window.
            if not selector.get("ownedPositionTriangles"):
                continue
            target = reserved.setdefault(_key(selector), set())
            for indices in selector["ownedPositionTriangles"]:
                key = _triangle_key(indices)
                if key in target:
                    raise ValueError("Hyrule independent pieces overlap")
                target.add(key)
        pieces.append(piece)

    inventory = decode_source_stage_visual_inventory(SOURCE)
    groups = [g for g in inventory["visual_groups"] if g["descriptor_index"] == 2]
    selectors = []
    triangle_count = 0
    for group in groups:
        selector = _source_dobj_reference(group)
        triangles = group["indexed_triangles"]
        # DObj 11 is the tent's whole, dedicated window mesh.
        if group["dobj_index"] == 11:
            continue
        reserved_triangles = reserved.get(_key(selector), set())
        source_keys = {_triangle_key(t["position_indices"]) for t in triangles}
        if not reserved_triangles <= source_keys:
            raise ValueError("Independent Hyrule selector no longer matches its source triangles")
        selected = [t for t in triangles if _triangle_key(t["position_indices"]) not in reserved_triangles]
        if not selected:
            continue
        points = [point for triangle in selected for point in triangle["points"]]
        selector["selectionBounds"] = {
            "left": min(p[0] for p in points), "right": max(p[0] for p in points),
            "bottom": min(p[1] for p in points), "top": max(p[1] for p in points),
        }
        selector["ownedPositionTriangles"] = [t["position_indices"] for t in selected]
        selector["ownedPositionIndices"] = sorted({i for t in selected for i in t["position_indices"]})
        selector["ownership"] = {
            "mode": "curated_exact_source_selector", "curationKey": "hyrule_connected_terrain",
            "ownedTriangleCount": len(selected),
            "ownedPositionIndexCount": len(selector["ownedPositionIndices"]),
            "sourcePositionIndexCount": len(group["position_indices"]),
        }
        selectors.append(selector)
        triangle_count += len(selected)

    dat = DatFile(str(SOURCE))
    coll = dat.get_coll_data()
    line_ids = [0, 1, 2, 3, 8, 10, 11, 13, 14]
    points = [coll.vertices[v] for i in line_ids for v in (coll.lines[i].v0, coll.lines[i].v1)]
    left, right = min(p[0] for p in points), max(p[0] for p in points)
    bottom, top = min(p[1] for p in points), max(p[1] for p in points)
    transform = {"x": (left + right) / 2, "y": (bottom + top) / 2,
                 "width": right - left, "height": top - bottom, "rotation": 0.0}
    segments = []
    for i in line_ids:
        line = coll.lines[i]
        segments.append({
            "sourceLineId": i, "sourceJointId": 0,
            "from": [coll.vertices[line.v0][0] - transform["x"], coll.vertices[line.v0][1] - transform["y"]],
            "to": [coll.vertices[line.v1][0] - transform["x"], coll.vertices[line.v1][1] - transform["y"]],
            "direction": {1: "floor", 2: "ceiling", 4: "rwall", 8: "lwall"}[line.hi_flags & 15],
            "hiFlags": line.hi_flags, "loFlags": line.lo_flags,
            "prev0": line.prev0, "next0": line.next0, "prev1": line.prev1, "next1": line.next1,
        })
    terrain = {
        "schema": "melee.stage_builder.component/v1", "id": TERRAIN_ID,
        "name": "Hyrule Castle Terrain", "kind": "gameplay", "source": deepcopy(legacy["source"]),
        "reusable": True, "surfaceEditable": True, "runtimeEditorCatalogExtension": True,
        "runtimeEditorPicker": {"family": TERRAIN_ID, "name": "Hyrule Castle Terrain"},
        "block": {"type": "rot_platform", **transform, "dropThrough": False,
                  "ledgeGrab": True, "techable": True, "material": "native", "color": "#85806a",
                  "collisionSegments": segments, "collisionReferenceWidth": transform["width"],
                  "collisionReferenceHeight": transform["height"], "collisionReferenceRotation": 0.0},
        "visual": {"kind": "source_mesh_reference", "role": "connected castle terrain and attached scenery",
                   "assetRef": "akaneia/hyrule64/connected_terrain", "modelAsset": "akaneia_hyrule64_visuals",
                   "sourceDObjs": selectors, "sourceTransform": transform},
        "collision": {"shape": "explicit_segments", "role": "complete playable base",
                      "sourceLines": line_ids, "sourceJoints": [0], "segmentCount": len(line_ids)},
    }
    definitions = [terrain, *pieces]
    previous = ({d["id"]: d for d in json.loads(MANIFEST.read_text())["definitions"]}
                if MANIFEST.exists() else {})
    for definition in definitions:
        definition["crossHostDolphinProof"] = {
            "schema": "melee.stage_builder.cross_host_dolphin_proof/v1", "state": "needs_playtest",
            "required": True, "policy": "curated_exact_source_triangles", "artifacts": [],
            "reason": "Exact disjoint source selectors and isolated collision; fresh gameplay proof required before library review.",
        }
        old = previous.get(definition["id"], {})
        if ({key: value for key, value in old.items() if key != "crossHostDolphinProof"}
                == {key: value for key, value in definition.items() if key != "crossHostDolphinProof"}):
            definition["crossHostDolphinProof"] = deepcopy(old.get("crossHostDolphinProof", definition["crossHostDolphinProof"]))
    background = _background_definition(dat, inventory, legacy["source"])
    return {
        "schema": "melee.stage_builder.source_component_manifest/v1", "stage_id": ASSET_ID,
        "name": "Editable Hyrule Castle 64", "source": deepcopy(legacy["source"]),
        "definitions": [*definitions, background],
        "gameplay_components": [d["id"] for d in definitions],
        "decorative_components": [BACKGROUND_ID],
        "selection": {"policy": "curated_exact_source_triangles", "sourceDescriptor": 2,
                      "terrainTriangles": triangle_count, "sourceTriangleCount": sum(len(g["indexed_triangles"]) for g in groups),
                      "backgroundDescriptor": 1,
                      "backgroundTriangleCount": sum(len(g["indexed_triangles"]) for g in inventory["visual_groups"] if g["descriptor_index"] == 1),
                      "notes": "Connected collision remains one base. Attached castle scenery follows that base; three platforms and the tent own separate disjoint triangles. The complete static sky is independent and retains its source pose and depth."},
    }


def build_stage():
    stage = json.loads(LEGACY_STAGE.read_text())
    stage["importedStage"]["assetId"] = ASSET_ID
    source_environment = {
        "schema": "melee.stage_builder.source_visual_environment/v1",
        "sourceStageId": "akaneia_hyrule_castle_64",
        "sourceDat": SOURCE.relative_to(ROOT).as_posix(),
        "roots": ["map_plit"], "preserveSourceVisuals": True,
        "replaceHostVisuals": True,
    }
    stage["environment"] = {
        "schema": "melee.stage_builder.environment/v1", "sourceStage": "battlefield",
        "background": "native", "lighting": "native", "audio": "native",
        "sourceVisualEnvironment": source_environment,
    }
    stage["importedStage"].update(
        sourceEnvironmentRoots=["map_plit"],
        sourceVisualEnvironment=deepcopy(source_environment),
    )
    stage["sourceManifest"]["manifest"] = MANIFEST.relative_to(ROOT).as_posix()
    stage["sourceManifest"]["conversion"] = "isolated-source-triangle-components"
    stage["components"] = [{"id": "castle-terrain", "definitionId": TERRAIN_ID}]
    for suffix in ("lower_platform", "mid_platform", "top_platform", "tent_roof"):
        stage["components"].append({"id": suffix.replace("_", "-"), "definitionId": f"akaneia_hyrule64_editable_{suffix}"})
    stage["components"].append({"id": "hyrule-sky", "definitionId": BACKGROUND_ID})
    stage["components"].append({
        "id": "hyrule_tornado", "definitionId": "akaneia_hyrule64_tornado",
        "transform": {"x": 30.0, "y": 19.2672, "width": 58.3086, "height": 42.125, "rotation": 0.0},
    })
    # Start above real supporting surfaces, rather than underneath the castle.
    stage["spawnPoints"] = [{"x": x, "y": y, "player": i + 1}
                            for i, (x, y) in enumerate(((-35, 6), (10, 6), (50, 6), (90, -21)))]
    return stage


if __name__ == "__main__":
    MANIFEST.write_text(json.dumps(build_manifest(), indent=2) + "\n")
    STAGE.write_text(json.dumps(build_stage(), indent=2) + "\n")
    print(MANIFEST)
    print(STAGE)
