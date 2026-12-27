#!/usr/bin/env -S uv run python
"""Compile a playable curated Stage Builder pack in the player's installed workspace."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__:
    from . import prepare_player_pack as player
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import prepare_player_pack as player

ROOT = Path(__file__).resolve().parents[1]


def _game_options(options):
    return {
        "apply_ucf": options["ucf"],
        **{
            key: options[key]
            for key in (
                "unlock_all_characters",
                "unlock_all_trophies",
                "boot_to_vs_css",
                "disable_items",
                "disable_rumble",
                "tournament_stocks",
                "tournament_timer_minutes",
            )
        },
    }


STARTER_STAGES = ROOT / "curated-seeds/stage-editor/stages"


def _stage_sources(server, compiler, requested, options, *, starter=False):
    sources = []
    for name in requested:
        path = Path(name)
        if path.is_absolute():
            path = path.resolve(strict=True)
            if not server.is_stage_library_file(path):
                raise ValueError(
                    "Choose a saved stage from the installed Stage Builder library."
                )
        elif starter:
            # A setup/repair must work even after a player has moved, changed
            # or deleted their editable copies of the four examples.
            path = STARTER_STAGES.joinpath(*server.sanitize_stage_path_parts(name)).with_suffix(".json")
        else:
            path = server.stage_json_path_from_slug(name)
        if not path.is_file():
            raise ValueError(f"Saved stage is missing: {name}")
        sources.append((path, ""))
    if len({path for path, _ in sources}) != len(sources):
        raise ValueError("A saved stage was selected more than once.")
    originals = options["include_original_tournament_stages"]
    ids = options["external_stage_ids"]
    if not sources and not ids and not originals:
        raise ValueError("Select a saved, imported, or original stage.")
    capacity = server.package_custom_stage_capacity(
        include_original_tournament_stages=originals,
        external_stage_count=len(ids),
        external_stage_ids=ids,
    )
    if len(sources) > capacity:
        raise ValueError(f"This stage selection has room for {capacity} saved stages.")
    if originals:
        sources.extend(
            (server.STAGES_DIR / "neutral_templates" / f"{key}.json", key)
            for key in compiler.NEUTRAL_TEMPLATE_IDS
        )
    installed = {
        stage["id"]
        for stage in compiler.selected_stages_with_skins(
            ids, include_originals=originals
        )
    }
    sources.extend(
        (server.STAGES_DIR / name, key)
        for key, name in compiler.EXTERNAL_TEMPLATE_SOURCES.items()
        if key in installed
    )
    return sources


def _compile(server, compiler, meta, sources, work, library):
    library.mkdir()
    packages, identities, entries, fingerprints = [], [], [], []
    for path, protected in sources:
        original = path.read_bytes()
        if path.is_relative_to(STARTER_STAGES):
            slug = path.relative_to(STARTER_STAGES).with_suffix("").as_posix()
        else:
            slug = server.stage_slug_from_path(path)
        doc = server.validate_authoring_stage_payload(
            json.loads(original.decode("utf-8-sig")), source=slug
        )
        stage_id = "__".join(server.sanitize_stage_path_parts(slug))
        if protected:
            neutral = protected in compiler.NEUTRAL_TEMPLATE_IDS
            doc["id"] = (
                "neutral_template_" if neutral else "external_template_"
            ) + protected
            if not neutral:
                stage_id = "external_template__" + protected
        stage = server.stage_patcher.prepare_runtime_editor_stage(doc)
        result = meta.compile_stage(stage)
        package, summary = result.package, result.summary
        digest = summary["package_sha1"]
        (library / f"{digest}.grcs").write_bytes(package)
        (library / f"{digest}.json").write_bytes(original)
        # The GRCB interns these strings. The logical identifier resolves its
        # source through catalog.json and is identical across installations.
        entries.append(
            meta.MetaStageBundleEntry(
                stage_id=stage_id,
                stage_name=summary["stage"]["name"],
                base_template=summary["stage"]["base_template"],
                source=stage_id,
                package=package,
            )
        )
        packages.append(package)
        identities.append(
            {
                "stage_id": summary["stage"]["id_hash"],
                "package_version": summary["package_format"]["version"],
                "identity_version": meta.EDITOR_BASE_IDENTITY_VERSION,
                "package_sha1": digest,
                "protected_template": protected,
            }
        )
        fingerprints.append(
            {"slug": slug, "sha256": hashlib.sha256(original).hexdigest()}
        )
    bundle = work / "curated.grcb"
    bundle.write_bytes(meta.compile_stage_bundle(entries).bundle)
    return bundle, packages, identities, fingerprints


def linked_runtime(recipe, authoring, iso):
    """The game's reviewed table layout: its linked data and the symbols addressing it."""
    manifest, delta, symbols = player.load_recipe(recipe, profile=player.CURATED_PROFILE)
    cached = authoring / "main.dol" if authoring else None
    if cached and cached.is_file() and player.file_digest(cached) == manifest["runtime_sha256"]:
        linked = cached.read_bytes()
    else:
        linked = player.apply_dol_delta(player.retail_dol(iso), delta)
    if hashlib.sha256(linked).hexdigest() != manifest["runtime_sha256"]:
        raise ValueError("The linked curated runtime differs from its recipe.")
    return linked, symbols


def _worker(config):
    # All project modules run from the trusted installed compiler's workspace.
    # Imported stage data is local and declarative; the player never invokes a linker.
    sys.path[:0] = [str(ROOT), str(ROOT / "stage-editor")]
    import server
    from native.stage_builder import console_data, package_data
    from tools import (
        asset_pack,
        build_artifact_cache,
        build_decomp_iso,
        build_meta_stage_runtime_actions,
        build_stage_iso,
        external_stage_catalog,
        meta_stage_compiler,
    )

    iso, recipe, output, work = (
        Path(config[name]) for name in ("iso", "recipe", "output", "work")
    )
    build_decomp_iso.configure_native_builder_disc()
    catalog_root = ROOT / "asset-catalog"
    asset_identity = asset_pack.verify_workspace(ROOT, catalog=catalog_root)
    linked, symbol_data = linked_runtime(
        recipe, Path(config["authoring"]) if config.get("authoring") else None, iso)
    dol, offsets = work / "main.dol", work / "offsets.json"
    dol.write_bytes(linked)
    offsets.write_bytes(symbol_data)
    symbols = json.loads(symbol_data)
    if not symbols.get("vanilla_address_map"):
        raise ValueError("The curated recipe lacks the imported-stage address map.")
    # Legacy curated manifests name this project-relative raw directory. The
    # extractor verifies each member against the supplied disc before reuse.
    raw = ROOT / ".runtime/stage-builder/raw"
    build_stage_iso.ensure_raw_assets(iso, raw)
    os.environ["MELEE_STAGE_BUILDER_RAW_DIR"] = str(raw)
    request = json.loads((ROOT / "tools/curated_pack.json").read_text())
    options = server.package_build_options(
        {"options": dict(request["options"], **(config["options"] or {}))}
    )
    selection = request["stages"] if config["stages"] is None else config["stages"]
    sources = _stage_sources(
        server, build_stage_iso, selection, options, starter=config["stages"] is None
    )
    with build_artifact_cache.session():
        bundle, packages, identities, documents = _compile(
            server,
            build_stage_iso,
            meta_stage_compiler,
            sources,
            work,
            output / "library",
        )
        capacity = symbols["symbols"]["grCustomMetaBundleBuffer"]["size"]
        if bundle.stat().st_size > capacity:
            raise ValueError(
                f"This pack requires {bundle.stat().st_size} bytes; the installed curated runtime fits {capacity}."
            )
        configured, embedded = work / "configured.dol", work / "embedded.dol"
        flags = _game_options(options)
        build_stage_iso.patch_dol_runtime_options(dol, offsets, configured, **flags)
        build_meta_stage_runtime_actions.write_meta_stage_embedded_bundle_dol(
            dol_path=configured,
            offsets_path=offsets,
            bundle_path=bundle,
            output_path=embedded,
            selected_stage_index=0 if packages else None,
        )
        image = output / "game.iso"
        summary = build_stage_iso.build_stage_package_iso(
            stage_json_paths=[p for p, _ in sources],
            dat_output_dir=work / "visuals",
            output_iso=image,
            base_iso=iso,
            dol_path=embedded,
            offsets_path=offsets,
            raw_dir=raw,
            **flags,
            include_original_tournament_stages=options[
                "include_original_tournament_stages"
            ],
            external_stage_ids=options["external_stage_ids"],
            external_stage_music=options["external_stage_music"],
            autostart_single_slot=options["autostart_single_stage_preview"],
            preserve_input_order=True,
            enable_runtime_editor=True,
            meta_stage_identities=identities,
            meta_stage_packages=packages,
        )
    data = output / "stage-builder.nmsb"
    build_decomp_iso.verify_native_builder_disc(image)
    receipt = console_data.extract(image, offsets, data)
    receipt.pop("iso", None)
    receipt.pop("offsets", None)
    data.with_suffix(".nmsb.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8", newline="\n")
    verified = package_data.verified_data(data, image)
    (output / "game.iso.offsets.json").unlink(missing_ok=True)
    if any(
        player.file_digest(path) != doc["sha256"]
        for (path, _), doc in zip(sources, documents)
    ):
        raise ValueError(
            "A selected stage changed during compilation. Build the pack again."
        )
    catalog = {
        "profile": "curated-v1",
        "templates": identities,
        "documents": documents,
        "options": options,
        "selectable_stages": summary["selectable_stage_count"],
        "imported_stages": summary["external_stage_count"],
        "skins": summary["skin_count"],
        "native_records": verified["records"],
        "music_tracks": summary["runtime_options"][
            "randomized_stage_music_track_count"
        ],
        "grcb_sha256": player.file_digest(bundle),
    }
    if external_stage_catalog.optional_music_fallbacks():
        raise ValueError("A required Mango recording changed during stage installation. Open the asset pack again.")
    (output / "catalog.json").write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    pack = {
        "format": player.CURATED_PROFILE,
        "asset_profile_sha256": asset_identity,
        "recipe_sha256": player.file_digest(recipe),
        "files": player.output_files(output),
    }
    (output / "pack.json").write_text(json.dumps(pack, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def prepare(
    iso: Path,
    recipe: Path,
    output: Path,
    *,
    workspace: Path | None = None,
    stages: list[str] | None = None,
    options: dict | None = None,
    authoring: Path | None = None,
) -> Path:
    """Prepare a complete pack; publish its directory only after native tables verify."""
    iso, recipe = iso.resolve(strict=True), recipe.resolve(strict=True)
    root = (workspace or ROOT).resolve(strict=True)
    if output.is_symlink() or output.exists():
        raise FileExistsError(f"Choose a new curated pack destination: {output}")
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    player.verify_retail(iso)
    with tempfile.TemporaryDirectory(prefix=".curated-", dir=output.parent) as tmp:
        work = Path(tmp)
        staged = work / "pack"
        staged.mkdir()
        request = work / "build.json"
        request.write_text(
            json.dumps(
                {
                    "iso": str(iso),
                    "recipe": str(recipe),
                    "work": str(work),
                    "output": str(staged),
                    "stages": [str(p) for p in stages] if stages is not None else None,
                    "options": options,
                    "authoring": str(authoring) if authoring else None,
                }
            )
        )
        env = os.environ.copy()
        # The Studio process can be serving a stock catalog concurrently.
        env.pop("MELEE_STAGE_BUILDER_STOCK_ONLY", None)
        env.pop("MELEE_STAGE_BUILDER_CATALOG_DIR", None)
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-X", "utf8",
                "-B",
                str(root / "tools/prepare_curated_pack.py"),
                "--build-request",
                str(request),
            ],
            cwd=root,
            env=env,
            check=True,
        )
        if output.exists():
            raise FileExistsError(f"A curated pack already occupies {output}")
        staged.rename(output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-request", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--iso", type=Path)
    parser.add_argument("--recipe", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--stage", action="append")
    parser.add_argument("--options", type=Path, help="JSON object with game options")
    args = parser.parse_args()
    if args.build_request:
        _worker(json.loads(args.build_request.read_text()))
    else:
        if not all((args.iso, args.recipe, args.output)):
            parser.error("--iso, --recipe and --output are required")
        prepare(
            args.iso,
            args.recipe,
            args.output,
            workspace=args.workspace,
            stages=args.stage,
            options=json.loads(args.options.read_text()) if args.options else None,
        )


if __name__ == "__main__":
    main()
