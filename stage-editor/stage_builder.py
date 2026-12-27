#!/usr/bin/env -S uv run python
"""
Stage assembler: takes a JSON stage definition and builds a complete stage DAT.

JSON format:
{
    "name": "Custom Stage",
    "blast_zone": {"left": -230, "right": 230, "top": 200, "bottom": -110},
    "camera_bounds": {"left": -150, "right": 150, "top": 130, "bottom": -60},
    "spawns": [
        {"x": -30, "y": 10},
        {"x": 30, "y": 10},
        {"x": -60, "y": 10},
        {"x": 60, "y": 10}
    ],
    "respawns": [
        {"x": -30, "y": 60},
        {"x": 30, "y": 60},
        {"x": -60, "y": 60},
        {"x": 60, "y": 60}
    ],
    "blocks": [
        {
            "x": 0, "y": -10,
            "width": 150, "height": 10,
            "type": "solid",
            "color": [100, 120, 80],
            "material": 0
        },
        {
            "x": -50, "y": 25,
            "width": 60, "height": 5,
            "type": "platform",
            "color": [120, 100, 80],
            "material": 4
        }
    ]
}

Block types:
  "solid" - full collision box (floor on top, walls on sides, ceiling on bottom)
  "platform" - drop-through platform (floor only, with platform flag)
"""

import os
import sys

from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from editor_format import convert_editor_json, is_editor_format
from authoring_validation import validate_stage_authoring
from stage_templates import (
    detect_exact_legal_base,
    normalize_stage_environment,
    template_spec_for_stage_def,
)
from stage_patcher import (
    append_imported_source_visuals,
    block_has_motion,
    build_native_battlefield_collision,
    generate_collision,
    get_native_battlefield_plan,
    load_template_collision,
    patch_battlefield,
)
from texture_extractor import extract_platform_texture


# Known texture names and where to extract them from.
# Maps texture_name -> (dat_filename, jobj_offset)
_TEXTURE_SOURCES = {
    "battlefield_platform":  ("GrNBa.dat", 0x1A6E8),  # CI8 64x32, platform surface
    "dreamland_platform":    ("GrOp.dat",  0x2168),    # CI4 64x64, platform model
    "yoshis_platform":       ("GrSt.dat",  0x28008),   # CMPR 64x64, cloud platform
    "fd_main":               ("GrNLa.dat", 0x277E8),   # RGBA8 128x128, main stage
    "fod_platform":          ("GrIz.dat",  0x108988),  # CMPR 128x32, platform surface
    "rainbow_cruise_floor":  ("GrRc.dat",  0x38CA8),   # CMPR 128x64, ship/floor surface
}


def _resolve_texture_bundles(stage_def, blocks_dir):
    """Extract texture bundles needed by blocks in the stage definition.

    Scans block "texture" fields, deduplicates, and extracts each unique
    texture from the corresponding raw stage DAT file.

    Args:
        stage_def: dict with "blocks" array
        blocks_dir: path to directory containing raw stage DAT files

    Returns:
        dict mapping texture_name -> TextureBundle
    """
    # Collect unique texture names requested by blocks
    needed = set()
    for block in stage_def.get("blocks", []):
        if block.get("renderInGame") is False:
            continue
        tex_name = block.get("texture")
        if tex_name:
            needed.add(tex_name)

    if not needed:
        return {}

    unknown = sorted(tex_name for tex_name in needed if tex_name not in _TEXTURE_SOURCES)
    if unknown:
        raise RuntimeError(f"Unknown texture '{unknown[0]}'")

    bundles = {}
    for tex_name in needed:
        dat_filename, jobj_offset = _TEXTURE_SOURCES[tex_name]
        dat_path = os.path.join(blocks_dir, dat_filename)

        if not os.path.isfile(dat_path):
            raise RuntimeError(f"{dat_path} not found for texture '{tex_name}'")

        if jobj_offset is not None:
            bundle = extract_platform_texture(dat_path, jobj_offset)
        else:
            # Auto-detect: try common platform JObj offsets
            # For now, use the first DObj with a texture on the stage model
            bundle = extract_platform_texture(dat_path, 0)

        if bundle:
            bundle.name = tex_name
            bundle.source_file = dat_filename
            bundles[tex_name] = bundle
            print(f"  Loaded texture '{tex_name}': {bundle}")
        else:
            raise RuntimeError(f"Could not extract texture '{tex_name}' from {dat_filename}")

    return bundles


def _source_visual_is_managed_externally(block: dict, stage_def: dict) -> bool:
    component = block.get("component")
    if not isinstance(component, dict):
        return False
    imported = stage_def.get("importedStage")
    imported_asset_id = (
        str(imported.get("assetId") or imported.get("id") or "")
        if isinstance(imported, dict)
        else ""
    )
    policy = component.get("reusePolicy")
    if (
        isinstance(policy, dict)
        and policy.get("mode") == "source_stage_only"
        and imported_asset_id == str(policy.get("assetId") or "")
    ):
        return True

    visual = component.get("visual")
    if not isinstance(visual, dict) or visual.get("kind") != "source_mesh_reference":
        return False
    if isinstance(visual.get("sourceDObjs"), list) and visual["sourceDObjs"]:
        return True

    source = component.get("source")
    source_file = str(source.get("file") or "") if isinstance(source, dict) else ""
    return imported_asset_id == "akaneia_hyrule64" and source_file == "/GrOHy.dat"


def _generated_visual_stage_def(stage_def: dict) -> dict:
    """Hide externally cloned source meshes from generated overlay geometry."""

    return {**stage_def, "blocks": [
        {**block, "renderInGame": False}
        if isinstance(block, dict) and _source_visual_is_managed_externally(block, stage_def) else block
        for block in stage_def.get("blocks", [])
    ]}


class NormalizedStage(dict):
    """Validated build data, treated as read-only from here on.

    The gameplay package and the visual archive are two views of one stage.
    Compiling both from the same object validates it and builds its meshes once.
    """

    def __init__(self, *args):
        super().__init__(*args)
        self.visual_builds = {}


def normalize_stage_def(stage_def):
    """Normalize editor-format JSON into build-format stage data."""
    if isinstance(stage_def, NormalizedStage):
        return stage_def
    if is_editor_format(stage_def):
        stage_def = convert_editor_json(stage_def)
    stage_def = normalize_stage_environment(stage_def)
    return NormalizedStage(validate_stage_authoring(stage_def))


def raw_blocks_dir():
    """Return the active raw DAT directory for stage assembly."""
    env = os.environ.get("MELEE_STAGE_BUILDER_RAW_DIR")
    if env:
        return Path(env).expanduser().resolve()

    script_dir = Path(__file__).resolve().parent
    candidates = [
        script_dir / "blocks" / "raw",
        script_dir.parent / ".runtime" / "stage-builder" / "raw",
    ]
    for candidate in candidates:
        if (candidate / "GrNBa.dat").is_file():
            return candidate.resolve()
    return candidates[1].resolve()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


AKANEIA_HYRULE64_SOURCE_DAT = (
    _repo_root() / "stage-editor/components/assets/akaneia_hyrule64/GrOHy.dat"
)


def _resolve_imported_source_dat(stage_def: dict, blocks_dir: Path) -> Path | None:
    imported = stage_def.get("importedStage")
    if not isinstance(imported, dict):
        imported = {}
    asset_id = str(imported.get("assetId") or imported.get("id") or "")
    environment = stage_def.get("environment")
    source_visual_environment = (
        environment.get("sourceVisualEnvironment")
        if isinstance(environment, dict)
        else None
    )
    if (
        isinstance(source_visual_environment, dict)
        and source_visual_environment.get("preserveSourceVisuals") is False
    ):
        return None
    if imported.get("preserveSourceVisuals") is False:
        return None

    raw_candidates = []
    if isinstance(source_visual_environment, dict):
        value = source_visual_environment.get("sourceDat")
        if isinstance(value, str) and value.strip():
            raw_candidates.append(value)
    for key in ("sourceDat", "source_dat", "sourceDatPath"):
        value = imported.get(key)
        if isinstance(value, str) and value.strip():
            raw_candidates.append(value)
    candidates = imported.get("sourceDatCandidates")
    if isinstance(candidates, list):
        raw_candidates.extend(str(value) for value in candidates if str(value).strip())

    for block in stage_def.get("blocks", []):
        if not isinstance(block, dict):
            continue
        component = block.get("component")
        if not isinstance(component, dict):
            continue
        visual = component.get("visual")
        source = component.get("source")
        if not isinstance(visual, dict) or not visual.get("sourceDObjs"):
            continue
        if isinstance(source, dict) and isinstance(source.get("sourceDat"), str):
            raw_candidates.append(source["sourceDat"])

    if asset_id == "akaneia_hyrule64":
        raw_candidates.extend(
            [
                str(AKANEIA_HYRULE64_SOURCE_DAT),
                str(blocks_dir / "GrOHy.dat"),
            ]
        )
    elif asset_id:
        try:
            from source_stage_importer import source_stage_spec

            raw_candidates.append(str(source_stage_spec(asset_id)["dat_path"]))
        except ValueError:
            pass

    if not raw_candidates:
        return None

    for raw_candidate in raw_candidates:
        candidate = Path(raw_candidate).expanduser()
        if not candidate.is_absolute():
            candidate = _repo_root() / candidate
        if candidate.is_file():
            return candidate.resolve()
    return None


def _stage_build_inputs(stage_def):
    blocks_dir = raw_blocks_dir()
    raw_imported_source_dat = _resolve_imported_source_dat(stage_def, blocks_dir)
    normalized = normalize_stage_def(stage_def)
    base_template = template_spec_for_stage_def(normalized)
    imported_source_dat = raw_imported_source_dat or _resolve_imported_source_dat(
        normalized,
        blocks_dir,
    )
    template_dat_path = str(blocks_dir / base_template.dat_filename)
    return (
        blocks_dir,
        normalized,
        base_template,
        imported_source_dat,
        template_dat_path,
    )


def _collision_for_build(
    stage_def,
    *,
    base_template,
    imported_source_dat,
    template_dat_path,
):
    exact_template = detect_exact_legal_base(stage_def)
    native_plan = get_native_battlefield_plan(stage_def)
    has_motion = any(block_has_motion(block) for block in stage_def.get("blocks", []))
    if imported_source_dat is not None:
        return generate_collision(stage_def)
    if exact_template is not None and base_template.stage_id != "fountain_of_dreams":
        # Preserve retail collision arrays and joint partitioning byte-for-byte
        # at the prefab's default transform.
        return load_template_collision(template_dat_path)
    if base_template.stage_id == "battlefield" and native_plan is not None and not has_motion:
        return build_native_battlefield_collision(template_dat_path, stage_def)
    return generate_collision(stage_def)


def build_stage_collision(stage_def):
    """Return the normalized stage and exact collision used by the DAT build."""
    (
        _blocks_dir,
        normalized,
        base_template,
        imported_source_dat,
        template_dat_path,
    ) = _stage_build_inputs(stage_def)
    collision = _collision_for_build(
        normalized,
        base_template=base_template,
        imported_source_dat=imported_source_dat,
        template_dat_path=template_dat_path,
    )
    return normalized, collision


def build_stage_dat_with_runtime_bindings(
    stage_def,
    runtime_visual_locators=None,
    *,
    external_editor_palette=False,
):
    """Build a custom stage by patching the selected legal-stage template.

    Instead of building a DAT from scratch (which crashes because the game
    expects structures like map_ptcl, yakumono_param, itemdata, etc.), we
    patch the selected base DAT — replacing collision/general points and
    appending static authored platform visuals while preserving the base
    stage's background, lighting, and non-platform identity.

    Args:
        stage_def: dict parsed from JSON (see module docstring for format)

    Returns:
        tuple of the complete DAT bytes and runtime visual wrapper bindings
    """
    stage_def = normalize_stage_def(stage_def)
    builds = stage_def.visual_builds
    if runtime_visual_locators is None and external_editor_palette in builds:
        return builds[external_editor_palette]
    (
        blocks_dir,
        stage_def,
        base_template,
        imported_source_dat,
        template_dat_path,
    ) = _stage_build_inputs(stage_def)
    if external_editor_palette:
        stage_def = {**stage_def, "_externalRuntimeEditorPalette": True}
    collision = _collision_for_build(
        stage_def,
        base_template=base_template,
        imported_source_dat=imported_source_dat,
        template_dat_path=template_dat_path,
    )
    exact_template = detect_exact_legal_base(stage_def)
    native_plan = get_native_battlefield_plan(stage_def)
    has_motion = any(block_has_motion(block) for block in stage_def.get("blocks", []))
    uses_native_battlefield_collision = (
        imported_source_dat is None
        and exact_template is None
        and base_template.stage_id == "battlefield"
        and native_plan is not None
        and not has_motion
    )
    visual_stage_def = _generated_visual_stage_def(stage_def)
    if uses_native_battlefield_collision:
        texture_bundles = {}
    else:
        texture_bundles = _resolve_texture_bundles(visual_stage_def, blocks_dir)

    dat_bytes = patch_battlefield(
        template_dat_path,
        collision,
        stage_def=visual_stage_def,
        texture_bundles=texture_bundles,
        blocks_dir=blocks_dir,
        base_stage_id=base_template.stage_id,
        patch_visuals=True,
        allow_template_resize=imported_source_dat is not None,
    )
    runtime_visual_bindings = []
    if imported_source_dat is not None:
        dat_bytes, _visual_count = append_imported_source_visuals(
            bytearray(dat_bytes),
            stage_def,
            str(imported_source_dat),
            base_stage_id=base_template.stage_id,
            binding_report=runtime_visual_bindings,
            runtime_locators=runtime_visual_locators,
        )
    for prototype in ("dream_land_whispy", "akaneia_hyrule64_tornado"):
        if any(block.get("component", {}).get("definitionId") == prototype
               and not block.get("_runtimeEditorPalette")
               for block in stage_def.get("blocks", [])):
            from stage_actor_animation import append_actor_animation
            dat_bytes = append_actor_animation(bytes(dat_bytes), prototype)
    builds[external_editor_palette] = bytes(dat_bytes), runtime_visual_bindings
    return builds[external_editor_palette]


def build_stage_dat(stage_def, runtime_visual_locators=None, *, external_editor_palette=False):
    """Build a custom stage DAT without returning its internal binding report."""
    dat_bytes, _runtime_visual_bindings = build_stage_dat_with_runtime_bindings(
        stage_def,
        runtime_visual_locators=runtime_visual_locators,
        external_editor_palette=external_editor_palette,
    )
    return dat_bytes


def build_stage_runtime_visual_bindings(stage_def):
    """Build and inspect the exact DAT wrappers used by GRCS visual motion."""
    # Editor wrappers are addressed by sibling, so leaving the shared palette's
    # meshes in their own archives does not renumber them.
    _dat_bytes, runtime_visual_bindings = build_stage_dat_with_runtime_bindings(
        stage_def, external_editor_palette=stage_def.get("runtimeEditor") is not None,
    )
    return runtime_visual_bindings


def build_single_stage_dat(stage_def, runtime_visual_locators=None, *, external_editor_palette=False):
    """Build a stage definition through the controlled custom-stage path."""
    return build_stage_dat(
        stage_def,
        runtime_visual_locators=runtime_visual_locators,
        external_editor_palette=external_editor_palette,
    )


# ============================================================= entry point

if __name__ == "__main__":
    import json

    script_dir = os.path.dirname(os.path.abspath(__file__))

    if len(sys.argv) > 1:
        json_path = sys.argv[1]
    else:
        json_path = os.path.join(script_dir, "test_stage.json")

    output_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(script_dir, "output", "test_stage.dat")

    if not os.path.isfile(json_path):
        print(f"ERROR: JSON file not found: {json_path}")
        sys.exit(1)

    with open(json_path) as f:
        stage_def = json.load(f)

    dat_bytes = build_single_stage_dat(stage_def)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(dat_bytes)

    print(f"Built stage: {output_path} ({len(dat_bytes)} bytes)")
