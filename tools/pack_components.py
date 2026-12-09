"""Regenerate locked component geometry from verified local stage archives."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EDITOR = Path("stage-editor")
CATALOG = EDITOR / "external-stages/catalog.json"
MODULES = ("source_stage_importer", "component_schema", "component_shape", "dat_parser",
           "hyrule64_visuals", "source_mesh_ownership", "source_bind_pose",
           "terminal_stage_conversion", "texture_extractor")

SPECIAL_INPUTS = {
    "hyrule": EDITOR / "components/assets/akaneia_hyrule64/GrOHy.dat",
    "smashville": CATALOG.parent / "beyond_melee_1_1_1/source-dats/GrSv.dat",
}
SPECIAL_TOOLS = ("generate_hyrule_terrain", "generate_randall_component", "generate_stage_actor_components",
                 "generate_smashville_moving_platform_component", "import_custom_stage_components")


def _hyrule_v1_indices(raw, group, entries):
    """Decode the two direct color widths recognized by the original Hyrule importer."""
    cursor = 0x20 + int(group["display_list_offset"], 16)
    end = cursor + group["display_list_blocks"] * 0x20
    indices = []
    while cursor + 3 <= end and raw[cursor]:
        count = struct.unpack_from(">H", raw, cursor + 1)[0]
        cursor += 3
        for _ in range(count):
            for entry in entries:
                if entry["attr"] == 0xFF:
                    break
                if entry["type"] in (2, 3):
                    size = entry["type"] - 1
                    if entry["attr"] == 9:
                        indices.append(int.from_bytes(raw[cursor:cursor + size], "big"))
                    cursor += size
                elif entry["type"] == 1 and entry["attr"] == 0x0B:
                    cursor += {0: 2, 1: 4}.get(entry["format"], 0)
            if cursor > end:
                return indices
    return indices


def _hyrule_v1_inventory(path):
    """Reproduce the original signed-16 vertex and triangle-list preview from GrOHy.dat."""
    from dat_parser import DatFile
    from hyrule64_visuals import (
        _bounds, _transform_point, _triangles_for_points, _vtx_attr_entries,
        decode_hyrule64_visual_inventory,
    )
    dat = DatFile(str(path))
    inventory = decode_hyrule64_visual_inventory(path)
    nodes = {(desc_index, node.offset): node
             for desc_index, desc in enumerate(dat.get_map_head().model_descs)
             for node in dat.walk_jobj_tree(desc.joint_ptr, max_depth=64)}
    fields = ("descriptor_index", "jobj_offset", "dobj_index", "dobj_offset", "pobj_offset",
              "vdl_offset", "display_list_offset", "display_list_blocks", "texture")
    groups = []
    for current in inventory["visual_groups"]:
        group = {field: current[field] for field in fields}
        entries = _vtx_attr_entries(dat, int(group["vdl_offset"], 16))
        indices = _hyrule_v1_indices(dat.raw, group, entries)
        node = nodes[(group["descriptor_index"], int(group["jobj_offset"], 16))]
        position = next((entry for entry in entries if entry["attr"] == 9), None)
        vertices = []
        if position:
            scale = 1 << position["frac"]
            for index in indices:
                offset = 0x20 + position["buffer"] + index * position["stride"]
                if offset + 6 <= len(dat.raw):
                    xyz = struct.unpack_from(">hhh", dat.raw, offset)
                    vertices.append((index, _transform_point(node, tuple(value / scale for value in xyz))))
        points = [point for index, point in vertices]
        triangles = _triangles_for_points(points)
        group.update(vertex_count=len(indices), unique_position_count=len(set(indices)),
                     bounds=_bounds(points) if points else {}, triangles=triangles,
                     indexed_triangles=[
                         {"position_indices": [index for index, _ in vertices[i * 3:i * 3 + 3]], "points": tri}
                         for i, tri in enumerate(triangles)])
        groups.append(group)
    inventory["visual_groups"] = groups
    inventory.pop("animated_descriptor_indices")
    inventory["source"].pop("stage_id")
    inventory["source"]["path"] = SPECIAL_INPUTS["hyrule"].as_posix()
    inventory["warnings"] = [
        "This inventory decodes source visual mesh positions for editor/import use; it is not a complete arbitrary-HSD renderer."
    ]
    return inventory


def _hyrule_v1_manifest(portable):
    """Project the historical editor defaults and mesh-group annotations onto the verified import."""
    from stage_components import _gameplay_collision, _gameplay_visual, component_import_manifest
    manifest = component_import_manifest()
    gameplay = manifest["gameplay_components"]
    for definition in gameplay + manifest["decorative_components"]:
        definition["visual"].pop("sourceTransform", None)
        definition["visual"].pop("sourcePositionIndices", None)
    imported = {row["id"]: row for row in portable["definitions"]}
    restored = []
    for slot in ("lower_platform", "mid_platform", "top_platform", "tent_roof"):
        row = imported["akaneia_hyrule64_" + slot]
        block = row["block"]
        roof = slot == "tent_roof"
        if roof:
            # The original editor gave the roof a hand-sized manipulation box.
            transform = dict(x=121.3, y=7.2, width=20, height=32, rotation=0)
        else:
            transform = {}
            for key in ("x", "y", "width", "height"):
                value = float(block[key])
                transform[key] = int(value) if value.is_integer() else value
            transform["rotation"] = block["rotation"]
        restored.append({
            "id": row["id"], "name": row["name"], "kind": row["kind"], "source": manifest["source"],
            "visual": _gameplay_visual(
                row["visual"]["assetRef"], "right-side solid tent roof" if roof else "drop-through platform",
                model_groups=({"descriptor": 2, "dobjs": [11] if roof else [2, 12, 13]},)),
            "collision": _gameplay_collision(
                shape="explicit_segments", drop_through=not roof, ledge_grab=False, material="wood",
                source_lines=tuple(row["collision"]["sourceLines"])),
            "defaultTransform": transform,
        })
    walkway = next(i for i, row in enumerate(gameplay) if row["id"] == "akaneia_hyrule64_right_walkway")
    gameplay[walkway:walkway] = restored
    manifest["warnings"].append("The visible tower lip shares DObj 5 with a larger castle-support mesh, "
                                "so its bounded editor surface and offscreen source boundary are represented separately.")
    return manifest


def _specials(groups):
    from tools import generate_stage_actor_components as actors, generate_randall_component as randall
    from tools import generate_smashville_moving_platform_component as moving
    from tools import generate_hyrule_terrain, import_custom_stage_components
    from hyrule64_visuals import decode_source_stage_visual_inventory
    reviews = json.loads((ROOT / "tools/pack_component_reviews.json").read_bytes())
    base = Path("stage-editor/components")

    def write(folder, filename, data, sort=False):
        for definition in data.get("definitions", []):
            rec = reviews.get(filename, {}).get(definition["id"])
            if rec:
                clean = {k: v for k, v in definition.items() if k != "crossHostDolphinProof"}
                identity = hashlib.sha256(json.dumps(clean, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                if identity == rec["definition_sha256"]:
                    definition["crossHostDolphinProof"] = rec["review"]
        target = base / folder / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, indent=2, sort_keys=sort) + "\n", encoding="utf-8", newline="\n")

    def piece(name, manifest, inventory):
        write("manifests", name + "_portable_manifest.json", manifest)
        write("assets", name + "_visuals.json", inventory)

    if "retail" in groups:
        raw = Path.cwd() / ".runtime/stage-builder/raw"
        yoshi = raw / "GrSt.dat"
        piece("yoshis_story_randall", randall.build_manifest(yoshi), randall.build_visual_inventory(yoshi))
        piece(actors.WHISPY, actors.actor_manifest(actors.WHISPY), actors.actor_inventory(actors.WHISPY))
        terrain = actors.terrain_manifest()
        definition = terrain["definitions"][0]
        inventory = decode_source_stage_visual_inventory(Path.cwd() / definition["source"]["sourceDat"])
        refs = {(s["jobjOffset"], s["dobjIndex"], s["pobjOffset"]) for s in definition["visual"]["sourceDObjs"]}
        inventory["visual_groups"] = [g for g in inventory["visual_groups"]
            if (g["jobj_offset"], g["dobj_index"], g["pobj_offset"]) in refs]
        piece(actors.TERRAIN, terrain, inventory)
    if "smashville" in groups:
        piece(moving.COMPONENT_ID, moving.build_manifest(), moving.build_visual_inventory())
    if "hyrule" in groups:
        portable = import_custom_stage_components.portable_hyrule_manifest()
        write("assets", "akaneia_hyrule64_visuals.json", _hyrule_v1_inventory(Path.cwd() / SPECIAL_INPUTS["hyrule"]), True)
        write("manifests", "akaneia_hyrule64_manifest.json", _hyrule_v1_manifest(portable))
        write("manifests", "akaneia_hyrule64_portable_manifest.json", portable)
        write("manifests", "akaneia_hyrule64_terrain_manifest.json", generate_hyrule_terrain.build_manifest())
        piece(actors.TORNADO, actors.actor_manifest(actors.TORNADO), actors.actor_inventory(actors.TORNADO))


def _worker(stage_ids):
    editor = Path.cwd() / EDITOR
    sys.path.insert(0, str(editor))
    sys.path.insert(0, str(Path.cwd()))
    from source_stage_importer import build_source_stage_artifacts
    special = [s[1:] for s in stage_ids if s.startswith("+")]
    if special:
        _specials(special)
    stage_ids = [s for s in stage_ids if not s.startswith("+")]
    for stage_id in stage_ids:
        artifacts = build_source_stage_artifacts(stage_id)
        for key, kind, suffix in (("manifest", "manifests", "_manifest"),
                                  ("inventory", "assets", "_visuals"),
                                  ("portable_manifest", "manifests", "_portable_manifest")):
            if artifacts[key] is not None:
                target = editor / "components" / kind / f"{stage_id}{suffix}.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(artifacts[key], indent=2) + "\n", encoding="utf-8", newline="\n")


def generate(output, rows, emit, iso=None):
    wanted = {r["path"]: r for r in rows if r["path"].startswith("stage-editor/components/")
              and r["path"].endswith(".json")}
    if not wanted:
        return
    catalog = json.loads((ROOT / CATALOG).read_bytes())
    # Some importers also generate sibling files next to their input. An isolated
    # tree keeps those writes away from both the user's install and other recipes.
    with tempfile.TemporaryDirectory(prefix="msb-geometry-") as tmp:
        work = Path(tmp)
        (work / CATALOG).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / CATALOG, work / CATALOG)
        for name in MODULES:
            shutil.copyfile(ROOT / EDITOR / (name + ".py"), work / EDITOR / (name + ".py"))
        stage_ids = []
        for stage in catalog["stages"]:
            sid = stage["id"]
            if not any(Path(name).stem in (sid + "_manifest", sid + "_visuals", sid + "_portable_manifest") for name in wanted):
                continue
            record = next((f for f in stage["files"] if f.get("role") == "stage"), None)
            if record is None:
                continue
            relative = CATALOG.parent / record["source_path"]
            source = output / relative
            if not source.is_file():
                continue
            target = work / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            stage_ids.append(sid)
        special = set()
        for group, relative in SPECIAL_INPUTS.items():
            if not any(group in name for name in wanted) or not (output / relative).is_file():
                continue
            special.add(group)
            target = work / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(output / relative, target)
        if iso and any("dream_land" in name or "randall" in name for name in wanted):
            from extract_gamecube_iso_file import read_fst
            raw = work / ".runtime/stage-builder/raw"
            raw.mkdir(parents=True)
            with iso.open("rb") as fp:
                for entry in read_fst(fp):
                    name = entry.path.strip("/")
                    if name in ("GrSt.dat", "GrOp.dat"):
                        fp.seek(entry.file_offset)
                        (raw / name).write_bytes(fp.read(entry.size))
            special.add("retail")
        if special:
            files = [EDITOR / (n + ".py") for n in (
                "authoring_validation", "component_collision_kinds", "editor_format",
                "native_base_snapshot", "neutral_stage_prefabs", "runtime_palette_assets",
                "stage_actor_animation", "stage_actor_assets", "stage_builder", "stage_components",
                "stage_defaults", "stage_patcher", "stage_templates")]
            files += [Path("tools") / (n + ".py") for n in SPECIAL_TOOLS]
            for relative in files:
                target = work / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / relative, target)
            stage_ids.extend("+" + s for s in sorted(special))
        if stage_ids:
            proc = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).resolve()), *stage_ids],
                                  cwd=work, capture_output=True, text=True)
            for name, row in wanted.items():
                artifact = work / name
                if artifact.is_file():
                    data = artifact.read_bytes()
                    if hashlib.sha256(data).hexdigest() == row["sha256"]:
                        emit(data, "stage component importer from verified donor geometry")
            if proc.returncode:
                raise RuntimeError("Component reconstruction failed: " + proc.stderr[-1400:])


if __name__ == "__main__":
    _worker(sys.argv[1:])
