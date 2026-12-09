"""Reviewed static scenes for Terminal V2, with explicit triangle ownership.

The original archives remain the native route. The derived archives only bake
the original stage-wide scale into model roots/collision; no geometry or texture
is synthesized. Backgrounds and Gerudo's timber scaffolding are independent
scene objects. Gameplay components never acquire scenery by proximity.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct

from dat_parser import DatFile
from hyrule64_visuals import decode_source_stage_visual_inventory, _world_matrices, _transform_point_matrix

SCHEMA = "melee.stage_builder.terminal_static_scene/v1"
ROOT = Path(__file__).resolve().parents[1]
HOST_STAGE = "battlefield"
HOST_WORLD_SCALE = .8
SOURCES = {
    "terminal_gerudo_valley": {"sha1": "bd89defe710dbdb91de8ee96e26c2b97de1407e3",
                              "terrain": 4, "background": 3, "scale": 1.3,
                              "base_lines": list(range(3, 11)), "base_joints": [3],
                              "hidden_zero_scale": [5, 6, 7], "unspawned": [2]},
    "terminal_vaporwave": {"sha1": "89ec455ff0fa98005b5141ae48384f28640e8a21",
                           "terrain": 6, "background": 1, "scale": .8,
                           "base_lines": [0, 3, 4, 5, 6, 7], "base_joints": [0],
                           "hidden_zero_scale": [], "unspawned": []},
    "terminal_battlefield": {"sha1": "96d210738f77b4bde3b760b78591db8d54f459eb",
                             "terrain": 6, "background": 1, "scale": .8,
                             "base_lines": [0, 1, *range(5, 23)], "base_joints": [0],
                             "hidden_zero_scale": [], "unspawned": []},
}


def prepared_archive_data(stage, path):
    """Map geometry into host-local space and landmarks into world space.

    GRCS collision and scene roots receive the Battlefield host's 0.8 scale at
    runtime. Landmark writes already undo that scale, so their source point
    tree must retain world coordinates instead of the geometry compensation.
    """
    sid = stage["id"]
    spec = SOURCES[sid]
    data = bytearray(Path(path).read_bytes())
    if hashlib.sha1(data).hexdigest() != spec["sha1"]:
        raise ValueError("Terminal scene changed; re-review exact ownership: " + sid)
    dat = DatFile(str(path))
    scale = dat.f32(dat.root_map["grGroundParam"])
    if abs(scale - spec["scale"]) > .00001:
        raise ValueError("Terminal source stage scale changed")
    head = dat.get_map_head()
    for descriptor in spec["hidden_zero_scale"]:
        root = head.model_descs[descriptor].joint_ptr
        if any(dat.f32(root + offset) != 0 for offset in (0x20, 0x24, 0x28)):
            raise ValueError("Gerudo hidden legacy actor became visible")
    geometry_scale = scale / HOST_WORLD_SCALE
    for descriptor in (0, spec["terrain"], spec["background"]):
        root = head.model_descs[descriptor].joint_ptr
        factor = scale if descriptor == 0 else geometry_scale
        for offset in (0x20, 0x24, 0x28, 0x2C, 0x30, 0x34):
            struct.pack_into(">f", data, 0x20 + root + offset,
                             dat.f32(root + offset) * factor)
    collision = dat.get_coll_data()
    vertex_data = dat.u32(dat.root_map["coll_data"])
    for index, point in enumerate(collision.vertices):
        struct.pack_into(">2f", data, 0x20 + vertex_data + index * 8,
                         point[0] * geometry_scale, point[1] * geometry_scale)
    return bytes(data), geometry_scale


def prepared_archive(stage, path):
    data, geometry_scale = prepared_archive_data(stage, path)
    output = ROOT / "stage-editor/components/assets/terminal" / (stage["id"] + ".dat")
    output.parent.mkdir(parents=True, exist_ok=True)
    if not output.exists() or output.read_bytes() != data:
        output.write_bytes(data)
    return output, geometry_scale


def source_points(dat):
    """Use native point IDs, not incidental child order (Gerudo differs)."""
    head = dat.root_map["map_head"]
    pointer, count = dat.u32(head), dat.u32(head + 4)
    points = {}
    for index in range(count):
        entry = pointer + index * 12
        root, pairs, pair_count = (dat.u32(entry + i) for i in (0, 4, 8))
        nodes = dat.walk_jobj_tree(root, max_depth=64)
        matrices = _world_matrices(dat, root)
        for pair in range(pair_count):
            node, point = struct.unpack_from(">hh", dat.raw, 0x20 + pairs + pair * 4)
            if not 0 <= node < len(nodes) or point in points:
                raise ValueError("Invalid or repeated Terminal landmark mapping")
            x, y, _ = _transform_point_matrix(matrices[nodes[node].offset], (0, 0, 0))
            points[point] = {"x": round(x, 4), "y": round(y, 4)}
    return points


def _landmarks(dat):
    points = source_points(dat)
    def rectangle(left, right):
        return {"left": points[left]["x"], "right": points[right]["x"],
                "top": points[left]["y"], "bottom": points[right]["y"]}
    values = {"spawnPoints": [points[i] for i in range(4)],
              "respawnPoints": [points.get(i, points[4]) for i in range(4, 8)],
              "cameraBounds": rectangle(149, 150), "blastZone": rectangle(151, 152)}
    ids = {"spawnPoints": list(range(4)), "respawnPoints": [i if i in points else 4 for i in range(4, 8)],
           "cameraBounds": [149, 150], "blastZone": [151, 152]}
    return {"schema": "melee.stage_builder.source_stage_landmarks/v1",
            "parser": "map_head_point_ids_world_space", "values": values,
            "fields": {key: {"source": "map_head_point_ids_world_space",
                             "sourcePointIds": ids[key], "fallback": False,
                             "description": "Exact native point map with original world scale."}
                       for key in values}, "fallbacks": [], "warnings": []}


def _triangle_owner(sid, visual, triangle, collisions, scale):
    """Reviewed source material/triangle regions, guarded by the archive hash."""
    points = triangle["points3d"]
    ys = [p[1] / scale for p in points]
    xs = [p[0] / scale for p in points]
    if sid == "terminal_gerudo_valley":
        # Vertical timber scaffold and its nails are decorative, not platforms.
        if visual["dobj_index"] in (15, 16):
            return None
        if min(ys) > 25:
            y = sum(ys) / len(ys)
            return min(range(3), key=lambda i: abs(collisions[i]["origin"]["y"] / scale - y))
        return 3
    if max(ys) < 20:
        return 0
    if min(ys) < 20:
        raise ValueError("A Terminal triangle crosses independent gameplay pieces")
    if sid == "terminal_vaporwave":
        # Both platforms end at X=0. Their vertical endcaps must remain with
        # the slab at that height, not fall through an X-sign tie to the right.
        return 1 if min(ys) > 55 else 2
    return 2 if min(ys) > 55 else (1 if sum(xs) < 0 else 3)


def _partition(visual, triangles):
    result = deepcopy(visual)
    result["indexed_triangles"] = triangles
    result["owned_position_triangles"] = [t["position_indices"] for t in triangles]
    result["owned_position_indices"] = sorted({i for t in triangles for i in t["position_indices"]})
    points = [p for t in triangles for p in t["points3d"]]
    result["bounds"] = {key: round(fn(p[axis] for p in points), 4)
                        for key, axis, fn in (("left", 0, min), ("right", 0, max),
                                             ("bottom", 1, min), ("top", 1, max),
                                             ("near_z", 2, min), ("far_z", 2, max))}
    result["ownership"] = {"policy": "reviewed_terminal_triangle_regions",
                           "triangleCount": len(triangles)}
    return result


def build_artifacts(stage, dat_path):
    # Local import keeps the generic importer independent of this curation.
    import source_stage_importer as generic

    sid, spec = stage["id"], SOURCES[stage["id"]]
    path, scale = prepared_archive(stage, dat_path)
    dat = DatFile(str(path))
    collision = dat.get_coll_data()
    inventory = decode_source_stage_visual_inventory(
        path, stage_name=stage["name"], project=stage["source_metadata"]["display_name"],
        source_file=stage["stage_file"]["iso_path"], stage_id=sid, include_triangle_depth=True)
    visible = [g for g in inventory["visual_groups"]
               if g["descriptor_index"] in (spec["terrain"], spec["background"])]
    if not visible or any(not g["runtime_static_supported"] for g in visible):
        raise ValueError("Terminal visible scene contains unsupported geometry")
    groups = [generic._collision_group(collision, lines)
              for lines in generic._playable_collision_groups(collision)]
    # Gerudo inherits overlapping global ceiling/right-wall index ranges from
    # its Dream Land host. Its actual lines (and joint3) mark the ledge wall as
    # right-wall. Keep each pinned source line's explicit collision kind.
    for group in groups:
        for segment in group["segments"]:
            kind = segment["hiFlags"] & 0xF
            if kind not in generic._DIRECTION_NAMES:
                raise ValueError("Terminal source has an ambiguous collision kind")
            segment["direction"] = generic._DIRECTION_NAMES[kind]
    base = next(g for g in groups if len(g["line_ids"]) > 1)
    # Collision order is a source contract, not a heuristic for this conversion.
    if base["line_ids"] != spec["base_lines"]:
        raise ValueError("Terminal base collision changed: " + repr(base["line_ids"]))
    assignments = defaultdict(list)
    for visual in visible:
        if visual["descriptor_index"] == spec["background"]:
            assignments["background"].append(visual)
            continue
        partitions = defaultdict(list)
        for triangle in visual["indexed_triangles"]:
            partitions[_triangle_owner(sid, visual, triangle, groups, scale)].append(triangle)
        for owner, triangles in partitions.items():
            assignments[owner].append(_partition(visual, triangles))
    source = generic._source_metadata(stage, path)
    source["sourceDat"] = path.relative_to(ROOT).as_posix()
    source["originalSource"] = {"path": Path(dat_path).relative_to(ROOT).as_posix(),
                                "sha1": spec["sha1"], "worldScale": spec["scale"]}
    source["geometryCoordinates"] = {"hostStage": HOST_STAGE,
                                     "hostWorldScale": HOST_WORLD_SCALE,
                                     "sourceToHostLocal": round(scale, 6)}
    definitions = []
    for index, group in enumerate(groups):
        definition = generic._component_definition(stage, source, group, assignments[index], index)
        definition["reusable"] = False
        definition["artworkProfileRequired"] = True
        definition["name"] = stage["name"] + (" Base" if group is base else f" Platform {index + 1}")
        if group is base:
            definition["collision"]["role"] = "complete playable base"
        definitions.append(definition)
    for owner, name in ((None, "Timber Scaffolding"), ("background", "Background")):
        if not assignments[owner]:
            continue
        definition = generic._component_definition(stage, source, None, assignments[owner],
                                                    len(definitions), scenery_depth_offset=0)
        definition.update(reusable=False, name=stage["name"] + " " + name)
        if owner == "background":
            definition["visual"].update(role="source background", renderLayer="background")
        definitions.append(definition)
    notes = ["Complete visible source scene frozen at its bind pose; source joint/material animation and callbacks are not imported.",
             "The unchanged opaque source stage remains available and is the parity fallback for source callbacks, hazards, and items."]
    if sid == "terminal_gerudo_valley":
        notes += ["Unspawned descriptor 2 and zero-scale legacy tree descriptors 5/6/7 are intentionally absent, matching the source runtime.",
                  "Timber scaffolding is independent decorative geometry. Moving a platform does not stretch or carry the posts."]
    quality = {"schema": generic.SOURCE_STAGE_IMPORT_QUALITY_SCHEMA, "tier": "static_complete",
               "label": "Static coverage complete", "editableVisualCoverage": 1.0,
               "collisionGroupCoverage": 1.0, "sourceRuntimeParity": False,
               "opaqueFallbackRecommended": True, "reasons": notes[:1]}
    manifest = {"schema": generic.SOURCE_COMPONENT_MANIFEST_SCHEMA, "stage_id": sid,
                "source": source, "dat": {"path": path.relative_to(ROOT).as_posix(), "available": True,
                                          "size": path.stat().st_size, "sha1": source["sha1"], "md5": source["md5"]},
                "visual_inventory": f"stage-editor/components/assets/{sid}_visuals.json",
                "opaque_fallback_id": sid, "authoring_policy": deepcopy(stage["authoring"]),
                "import_quality": quality, "capabilities": {
                    "locked_visual_collision": True, "static_source_meshes": True,
                    "complete_static_source_mesh_coverage": True, "collision_editing": True,
                    "cross_stage_reuse": False, "source_animations": False,
                    "source_runtime_callbacks": False, "opaque_fallback": True},
                "counts": {"collision_lines": collision.line_count, "collision_groups_detected": len(groups),
                           "gameplay_components": len(groups), "decorative_components": len(definitions) - len(groups),
                           "source_visual_groups": len(inventory["visual_groups"]),
                           "visible_source_visual_groups": len(visible), "supported_source_visual_groups": len(visible),
                           "intentionally_hidden_source_visual_groups": len(inventory["visual_groups"]) - len(visible),
                           "unsupported_source_visual_groups": 0, "runtime_unsupported_source_visual_groups": 0,
                           "runtime_visibility_managed_visual_groups": 0, "fallback_environment_visual_groups": 0,
                           "merged_collision_groups": 0},
                "collision_group_merges": [], "landmarks": _landmarks(dat), "warnings": notes,
                "definitions": definitions,
                "gameplay_components": [d["id"] for d in definitions if d["kind"] == "gameplay"],
                "decorative_components": [d["id"] for d in definitions if d["kind"] != "gameplay"]}
    inventory["conversion"] = {"schema": SCHEMA, "source": source["originalSource"],
                               "visibleDescriptors": [spec["background"], spec["terrain"]],
                               "hiddenZeroScaleDescriptors": spec["hidden_zero_scale"],
                               "unspawnedDescriptors": spec["unspawned"], "notes": notes}
    project = generic.source_stage_project(manifest)
    project["music"] = deepcopy(stage["default_music"])
    return {"manifest": manifest, "inventory": inventory, "project": project, "portable_manifest": None}
