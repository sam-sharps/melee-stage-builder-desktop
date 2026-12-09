"""Compile the controller editor's stock catalog from extracted retail data."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from tools import (
    build_artifact_cache,
    build_decomp_iso,
    build_meta_stage_runtime_actions,
    build_stage_iso,
    meta_stage_compiler,
)
from native.stage_builder import console_data

ROOT = Path(__file__).resolve().parents[1]
# These are source-owned prototype IDs. Their order is part of a stock save's
# source identity. Append new pieces or publish a new profile version.
PALETTE = (
    "primitive_solid",
    "battlefield_left_platform",
    "dream_land_top_platform",
    "yoshis_story_left_platform",
    "fountain_left_platform",
    "generic_left_wall",
    "generic_right_wall",
    "battlefield_right_platform",
    "battlefield_top_platform",
    "dream_land_left_platform",
    "dream_land_right_platform",
    "yoshis_story_right_platform",
    "yoshis_story_top_platform",
    "fountain_right_platform",
    "yoshis_story_randall",
    "dream_land_terrain",
    "dream_land_whispy",
)


def validate_custom_stage(data: dict) -> None:
    # A portable stock document selects its geometry from installed prototypes.
    # An imported DAT or sidecar is a different profile and must be resolved there.
    if data.get("importedStage") or any(
        data.get(k) for k in ("thumbnail", "thumbnailPath", "stageIcon")
    ):
        raise ValueError(
            "Stock builds support authored stage geometry and built-in artwork only"
        )

    def check(value):
        if isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, dict):
            for key, child in value.items():
                if key in (
                    "sourceDat",
                    "source_dat",
                    "sourceDatPath",
                    "sourceDatCandidates",
                    "sourceVisualEnvironment",
                ):
                    raise ValueError(
                        f"Stock stage references external source data through {key}"
                    )
                check(child)

    check(data)


def build(
    iso: Path,
    dol: Path,
    offsets: Path,
    output: Path,
    work: Path,
    stages: list[Path],
    options: dict,
) -> dict:
    raw = ROOT / ".runtime/stage-builder/raw"
    os.environ["MELEE_STAGE_BUILDER_RAW_DIR"] = str(raw)
    os.environ["MELEE_BUILD_CACHE_DIR"] = str(work / "cache")
    build_decomp_iso.configure_native_builder_disc()
    build_stage_iso.ensure_raw_assets(iso, raw)
    from tools import generate_randall_component, generate_stage_actor_components
    from stage_components import COMPONENT_DEFINITIONS
    from stage_patcher import prepare_runtime_editor_stage

    # Derive moving actors and their terrain ownership anew from the clean disc.
    for manifest in (
        generate_randall_component.build_manifest(raw / "GrSt.dat"),
        generate_stage_actor_components.terrain_manifest(),
        generate_stage_actor_components.actor_manifest("dream_land_whispy"),
    ):
        for definition in manifest["definitions"]:
            COMPONENT_DEFINITIONS[definition["id"]] = definition
    authoring = output / "authoring"
    authoring.mkdir()
    shutil.copyfile(dol, authoring / "main.dol")
    shutil.copyfile(offsets, authoring / "offsets.json")
    shutil.copytree(raw, authoring / "raw")
    paths, packages, identities, entries = [], [], [], []
    library = output / "library"
    library.mkdir()
    stage_dir = work / "stages"
    stage_dir.mkdir()
    # Stadium itself is playable. Its historical hidden duplication template
    # uses Beyond Melee artwork, and the game does not offer it for new copies.
    sources = [("", path) for path in stages]
    if options["include_original_tournament_stages"]:
        sources.extend(
            (t, ROOT / "stage-editor/stages/neutral_templates" / f"{t}.json")
            for t in build_stage_iso.NEUTRAL_TEMPLATE_IDS
            if t != "pokemon_stadium"
        )
    max_custom = len(
        build_stage_iso.dynamic_stage_slots(
            include_original_tournament_stages=options[
                "include_original_tournament_stages"
            ]
        )
    ) - (len(sources) - len(stages))
    if len(stages) > max_custom:
        raise ValueError("Too many stages for the current catalog")
    for index, (template, source) in enumerate(sources):
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("An authored stage must be an object")
        if template:
            data["id"] = f"neutral_template_{template}"
        else:
            validate_custom_stage(data)
            if not data.get("id"):
                # Rebuilds of a user's named stage retain the same logical ID.
                data["id"] = data.get("name") or f"custom_stage_{index + 1}"
        data["runtimeEditor"] = {
            **(data.get("runtimeEditor") or {}),
            "palette": list(PALETTE),
        }
        path = stage_dir / (
            template + ".json" if template else f"custom_{index + 1:02}.json"
        )
        path.write_text(json.dumps(data, sort_keys=True))
        compiled = meta_stage_compiler.compile_stage(prepare_runtime_editor_stage(data))
        summary = compiled.summary
        package_sha1 = summary["package_sha1"]
        (library / f"{package_sha1}.grcs").write_bytes(compiled.package)
        (library / f"{package_sha1}.json").write_text(
            json.dumps(data, indent=2, sort_keys=True) + "\n"
        )
        entries.append(
            meta_stage_compiler.MetaStageBundleEntry(
                stage_id=("neutral_templates__" + template)
                if template
                else summary["stage"]["id"],
                stage_name=summary["stage"]["name"],
                base_template=summary["stage"]["base_template"],
                source=("stock/" + template)
                if template
                else "authored/" + str(summary["stage"]["id_hash"]),
                package=compiled.package,
            )
        )
        paths.append(path)
        packages.append(compiled.package)
        identities.append(
            {
                "stage_id": summary["stage"]["id_hash"],
                "package_sha1": summary["package_sha1"],
                "package_version": summary["package_format"]["version"],
                "identity_version": meta_stage_compiler.EDITOR_BASE_IDENTITY_VERSION,
                "protected_template": template,
            }
        )
    bundle = work / "stock.grcb"
    bundle.write_bytes(meta_stage_compiler.compile_stage_bundle(entries).bundle)
    embedded = work / "configured.dol"
    build_meta_stage_runtime_actions.write_meta_stage_embedded_bundle_dol(
        dol_path=dol,
        offsets_path=offsets,
        bundle_path=bundle,
        output_path=embedded,
        selected_stage_index=0,
    )
    image = output / "game.iso"
    with build_artifact_cache.session():
        summary = build_stage_iso.build_stage_package_iso(
            stage_json_paths=paths,
            dat_output_dir=work / "visuals",
            output_iso=image,
            base_iso=iso,
            dol_path=embedded,
            offsets_path=offsets,
            raw_dir=raw,
            preserve_input_order=True,
            include_original_tournament_stages=options[
                "include_original_tournament_stages"
            ],
            apply_ucf=options["ucf"],
            unlock_all_characters=options["unlock_all_characters"],
            unlock_all_trophies=options["unlock_all_trophies"],
            boot_to_vs_css=options["boot_to_vs_css"],
            disable_items=options["disable_items"],
            disable_rumble=options["disable_rumble"],
            tournament_stocks=options["tournament_stocks"],
            tournament_timer_minutes=options["tournament_timer_minutes"],
            autostart_single_slot=options["autostart_single_stage_preview"],
            enable_runtime_editor=True,
            meta_stage_identities=identities,
            meta_stage_packages=packages,
            stock_only=True,
        )
    data = output / "stage-builder.nmsb"
    build_decomp_iso.verify_native_builder_disc(image)
    receipt = console_data.extract(image, offsets, data)
    receipt.pop("iso")
    receipt.pop("offsets")
    data.with_suffix(".nmsb.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8", newline="\n")
    # The linked offsets are a build tool input. Keep them out of player storage.
    (output / "game.iso.offsets.json").unlink()
    return {
        "profile": "stock-v1",
        "templates": identities,
        "palette": list(PALETTE),
        "selectable_stages": summary["selectable_stage_count"],
        "imported_stages": summary["external_stage_count"],
        "skins": summary["skin_count"],
        "music_tracks": summary["runtime_options"][
            "randomized_stage_music_track_count"
        ],
        "grcb_sha256": hashlib.sha256(bundle.read_bytes()).hexdigest(),
    }


if __name__ == "__main__":
    import sys

    iso, dol, offsets, destination, work, options, *stages = map(Path, sys.argv[1:])
    summary = build(
        iso, dol, offsets, destination, work, stages, json.loads(options.read_text())
    )
    (destination / "catalog.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n")
