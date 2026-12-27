"""Compile one stage to run on the disc that is already installed.

A stage adds a gameplay package, its visual archive and its table entries to a
game that is otherwise unchanged. Those are the only files made here; the engine
lays them over the installed disc (engine-src/overlay/src/pc/stage_files.cpp).

    stage-builder.nmsb   the game's stage tables, holding only this stage
    files/               archives this stage needs that the disc does not have
    catalog.json         the same description a complete pack carries
    library/             the authored document and its gameplay package
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading

import native_library

# Every entry is a few megabytes at most and can always be compiled again.
KEEP = 32
_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _compiler_identity(root):
    from tools import prepare_player_pack
    digest = hashlib.sha256()
    for name in (*prepare_player_pack.compiler_sources(), "tools/prepare_curated_pack.py",
                 "stage-editor/native_stage_files.py"):
        digest.update((root / name).read_bytes())
    return digest.hexdigest()


@lru_cache(maxsize=1)
def _runtime(recipe, _modified, authoring, retail):
    from tools import prepare_curated_pack
    return prepare_curated_pack.linked_runtime(recipe, authoring, retail)


@lru_cache(maxsize=1)
def _disc_files(disc, _modified):
    from tools import build_decomp_iso
    with disc.open("rb") as handle:
        return frozenset(build_decomp_iso.read_fst_catalog(handle)["names"])


def stage_files(server, profile, slug, source):
    """The compiled files for this exact document, from the cache when it has them."""
    installed = native_library._active_library(profile).parent
    recipe = Path(os.environ["MELEE_STAGE_BUILDER_CURATED_RECIPE"])
    inputs = [slug, hashlib.sha256(source).hexdigest(), installed.name,
              hashlib.sha256(recipe.read_bytes()).hexdigest(), _compiler_identity(server.ROOT)]
    cache = profile / "studio-cache" / "stages"
    if cache.is_symlink() or cache.parent.is_symlink():
        raise ValueError("Invalid stage cache folder.")
    output = cache / hashlib.sha256(json.dumps(inputs).encode()).hexdigest()
    with _LOCK:
        if not (output / "catalog.json").is_file():
            cache.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".build-", dir=cache) as temporary:
                work = Path(temporary)
                staged = work / "stage"
                staged.mkdir()
                _compile(server, profile, installed, recipe, slug, source, work, staged)
                if output.exists():
                    shutil.rmtree(output)
                staged.rename(output)
        os.utime(output)
        entries = sorted((path for path in cache.iterdir() if not path.name.startswith(".")),
                         key=lambda path: path.stat().st_mtime_ns, reverse=True)
        for old in entries[KEEP:]:
            shutil.rmtree(old, ignore_errors=True)
    return output


def prepare_recent(server, profile):
    """Compile the stage changed last, which is the likeliest to be opened next.

    Loads the compiler with it, so every other stage opens quickly as well.
    """
    try:
        paths = {stage["slug"]: server.stage_json_path_from_slug(stage["slug"]) for stage in server.list_stage_library()}
        if paths:
            recent = max(paths, key=lambda slug: paths[slug].stat().st_mtime_ns)
            stage_files(server, profile, recent, paths[recent].read_bytes())
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        # Opening the stage itself reports a problem the player can act on.
        print(f"Could not prepare the last stage: {exc}", flush=True)


def _compile(server, profile, installed, recipe, slug, source, work, output):
    from native.stage_builder import console_data, package_data
    from tools import (build_meta_stage_runtime_actions, build_stage_iso, meta_stage_compiler,
                       music_catalog, prepare_curated_pack)
    import io
    import stage_builder
    import stage_patcher

    # One validated object produces both the gameplay package and its visuals.
    document = server.validate_authoring_stage_payload(json.loads(source.decode("utf-8-sig")), source=slug)
    stage = stage_builder.normalize_stage_def(stage_patcher.prepare_runtime_editor_stage(document))
    compiled = meta_stage_compiler.compile_stage(stage)
    package, summary = compiled.package, compiled.summary
    identity = {
        "stage_id": summary["stage"]["id_hash"],
        "package_version": summary["package_format"]["version"],
        "identity_version": meta_stage_compiler.EDITOR_BASE_IDENTITY_VERSION,
        "package_sha1": summary["package_sha1"],
        "protected_template": "",
    }
    files = output / "files"
    files.mkdir()
    visuals = work / "visuals.dat"
    visuals.write_bytes(stage_builder.build_single_stage_dat(stage, external_editor_palette=True))
    build_stage_iso.validate_dat_file(visuals)
    build_stage_iso.validate_runtime_editor_visual_contract(stage, visuals, runtime_editor_package=package)
    assignment = build_stage_iso.package_stage_assignment(
        server.stage_json_path_from_slug(slug), stage, visuals,
        build_stage_iso.dynamic_stage_slots(include_original_tournament_stages=False)[0],
        build_stage_iso.stage_catalog_identity(identity), 0, used_icons=set(), used_names=set())
    os.replace(visuals, files / assignment["custom_dat_name"])

    disc = installed / "game.iso"
    present = _disc_files(disc, disc.stat().st_mtime_ns)
    for entry in build_stage_iso.music_support_file_assignments([assignment], []):
        if entry["custom_dat_name"] not in present:
            shutil.copyfile(entry["dat_path"], files / entry["custom_dat_name"])
    # Pieces come with the installed disc. A disc made before a piece existed
    # still opens the stage: only the archives it lacks are built here.
    absent = [block for block in stage["blocks"] if block.get("_runtimeEditorPalette")
              and palette_archive(block["component"]["definitionId"]) not in present]
    if absent:
        stage_patcher.build_runtime_editor_palette_assets(
            stage_builder.NormalizedStage({**stage, "blocks": absent}), files)

    retail = Path(os.environ.get("MELEE_STAGE_BUILDER_ISO")
                  or (profile / "retail-iso.txt").read_text(encoding="utf-8").strip())
    runtime, symbols = _runtime(recipe, recipe.stat().st_mtime_ns, profile / "player-pack/authoring", retail)
    options = json.loads((installed / "catalog.json").read_bytes())["options"]
    offsets, dol, embedded = work / "offsets.json", work / "main.dol", work / "embedded.dol"
    offsets.write_bytes(symbols)
    dol.write_bytes(runtime)
    bundle = work / "stage.grcb"
    stage_id = "__".join(server.sanitize_stage_path_parts(slug))
    bundle.write_bytes(meta_stage_compiler.compile_stage_bundle([meta_stage_compiler.MetaStageBundleEntry(
        stage_id=stage_id, stage_name=summary["stage"]["name"],
        base_template=summary["stage"]["base_template"], source=stage_id, package=package)]).bundle)
    build_meta_stage_runtime_actions.write_meta_stage_embedded_bundle_dol(
        dol_path=dol, offsets_path=offsets, bundle_path=bundle, output_path=embedded, selected_stage_index=0)
    build_stage_iso.patch_dol_for_stage_assignments(
        embedded, offsets, [assignment], dol, patch_load_id_runtime_entries=False,
        randomized_music_pool=music_catalog.randomized_runtime_pool(),
        **prepare_curated_pack._game_options(options))
    tables = package_data.asset_identity((installed / "stage-builder.nmsb").read_bytes())
    data, _ = console_data.encode(console_data.parse_dol(io.BytesIO(dol.read_bytes())),
                                  json.loads(symbols)["symbols"], tables["bytes"], bytes.fromhex(tables["sha1"]))
    (output / "stage-builder.nmsb").write_bytes(data)
    library = output / "library"
    library.mkdir()
    (library / f"{identity['package_sha1']}.grcs").write_bytes(package)
    (library / f"{identity['package_sha1']}.json").write_bytes(source)
    # Written last: a folder with a catalog is complete.
    (output / "catalog.json").write_text(json.dumps({
        "profile": "curated-v1", "templates": [identity], "options": options,
        "documents": [{"slug": slug, "sha256": hashlib.sha256(source).hexdigest()}],
    }, indent=2) + "\n", encoding="utf-8")


def palette_archive(definition_id):
    return f"Ep{hashlib.sha1(definition_id.encode()).hexdigest()[:8].upper()}.dat"
