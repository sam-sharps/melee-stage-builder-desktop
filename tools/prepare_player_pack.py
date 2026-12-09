#!/usr/bin/env -S uv run python
"""Prepare the stock controller editor from a player's own US 1.02 disc."""

from __future__ import annotations

import argparse
import bz2
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RETAIL_SIZE = 1459978240
RETAIL_SHA256 = "0de05981a34156b9cedcef73c73d4244ac05cf6149ab3c9cfed917698819e464"
PROFILE = "melee.stage-builder.stock/v1"
CURATED_PROFILE = "melee.stage-builder.curated/v1"

# Installed code comes exclusively from the trusted application. Recipes contain
# a delta of the pre-catalog executable and symbol metadata; never Python or DATs.
TOOL_MODULES = (
    "build_artifact_cache build_decomp_iso build_meta_stage_runtime_actions build_publication "
    "build_stage_iso character_portrait_bank character_skin_catalog external_stage_catalog "
    "extract_gamecube_iso_file generate_ingame_music_catalog generate_randall_component "
    "generate_stage_actor_components ingame_collision_import melee_iso meta_stage_compiler "
    "music_catalog stage_animation_loops stage_folders stage_gx_storage stage_skin_catalog "
    "stage_icon_renderer stock_content verify_meta_stage_runtime"
).split()
EDITOR_MODULES = (
    "authoring_validation component_collision_kinds component_schema component_shape dat_parser "
    "editor_format hyrule64_visual_patcher hyrule64_visuals native_base_snapshot "
    "neutral_stage_prefabs runtime_palette_assets source_bind_pose source_mesh_ownership "
    "source_stage_importer stage_actor_animation stage_actor_assets stage_builder stage_components "
    "stage_defaults stage_patcher stage_templates terminal_stage_conversion texture_extractor"
).split()
TEMPLATES = (
    "battlefield",
    "dream_land",
    "final_destination",
    "fountain_of_dreams",
    "yoshis_story",
)


def compiler_sources():
    return (
        *("tools/" + name + ".py" for name in TOOL_MODULES),
        *("stage-editor/" + name + ".py" for name in EDITOR_MODULES),
        *(
            "stage-editor/stages/neutral_templates/" + name + ".json"
            for name in TEMPLATES
        ),
        "native/stage_builder/console_data.py",
        "native/stage_builder/console-data-schema.json",
        "melee-decomp/src/melee/gr/grcustommusiccatalog.inc",
    )


def file_digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify_retail(path: Path) -> None:
    if path.stat().st_size != RETAIL_SIZE or file_digest(path) != RETAIL_SHA256:
        raise ValueError(
            "Select an unmodified Super Smash Bros. Melee USA revision 2 (1.02) ISO."
        )


def retail_dol(path: Path) -> bytes:
    import struct

    with path.open("rb") as disc:
        disc.seek(0x420)
        start = int.from_bytes(disc.read(4), "big")
        disc.seek(start)
        h = disc.read(0x100)
        sizes = struct.unpack_from(">18I", h, 0x90)
        offsets = struct.unpack_from(">18I", h)
        size = max(o + n for o, n in zip(offsets, sizes))
        if not 0x100 < size <= 16 * 1024 * 1024:
            raise ValueError("Invalid retail executable length")
        disc.seek(start)
        return disc.read(size)


def _number(data: bytes) -> int:
    if len(data) != 8:
        raise ValueError("Truncated BSDIFF number")
    value = int.from_bytes(data, "little")
    return -(value & ((1 << 63) - 1)) if value >> 63 else value


def _decompress(block: bytes, limit: int) -> bytes:
    stream = bz2.BZ2Decompressor()
    output = stream.decompress(block, max_length=limit + 1)
    if len(output) > limit or not stream.eof or stream.unused_data:
        raise ValueError("Invalid compressed recipe stream")
    return output


def apply_dol_delta(old: bytes, patch: bytes) -> bytes:
    """Apply standard BSDIFF40 to one bounded console executable."""
    if patch[:8] != b"BSDIFF40" or len(patch) < 32:
        raise ValueError("Unrecognized console executable patch")
    c, d, size = (_number(patch[i : i + 8]) for i in (8, 16, 24))
    if min(c, d) < 0 or 32 + c + d > len(patch) or not 0 < size <= 16 * 1024 * 1024:
        raise ValueError("Invalid console executable patch lengths")
    control = _decompress(patch[32 : 32 + c], 16 * 1024 * 1024)
    diff = _decompress(patch[32 + c : 32 + c + d], size)
    extra = _decompress(patch[32 + c + d :], size)
    out = bytearray()
    di = ei = oldpos = 0
    if len(control) % 24:
        raise ValueError("Invalid console executable patch controls")
    for i in range(0, len(control), 24):
        a, b, shift = (_number(control[j : j + 8]) for j in (i, i + 8, i + 16))
        if (
            min(a, b) < 0
            or di + a > len(diff)
            or ei + b > len(extra)
            or len(out) + a + b > size
        ):
            raise ValueError("Invalid console executable patch range")
        segment = bytearray(diff[di : di + a])
        lo, hi = max(0, -oldpos), min(a, len(old) - oldpos)
        if hi > lo:
            segment[lo:hi] = bytes(
                (x + y) & 255
                for x, y in zip(segment[lo:hi], old[oldpos + lo : oldpos + hi])
            )
        out.extend(segment)
        out.extend(extra[ei : ei + b])
        di += a
        ei += b
        oldpos += a + shift
    if (len(out), di, ei) != (size, len(diff), len(extra)):
        raise ValueError("Incomplete console executable patch")
    return bytes(out)


def load_recipe(path: Path, *, profile: str = PROFILE) -> tuple[dict, bytes, bytes]:
    limits = {"recipe.json": 16384, "runtime.bsdiff": 16 << 20,
              "symbols.json": (8 if profile == CURATED_PROFILE else 2) << 20}
    with zipfile.ZipFile(path) as archive:
        records = archive.infolist()
        if (
            len(records) != len(limits)
            or {r.filename for r in records} != limits.keys()
        ):
            raise ValueError("Unexpected files in stock recipe")
        if any(info.file_size > limits[info.filename] for info in records):
            raise ValueError("Stock recipe exceeds its size limits")
        manifest = json.loads(archive.read("recipe.json"))
        patch, symbols = archive.read("runtime.bsdiff"), archive.read("symbols.json")
    if (
        manifest.get("format") != profile
        or manifest.get("retail_sha256") != RETAIL_SHA256
        or manifest.get("patch_sha256") != hashlib.sha256(patch).hexdigest()
        or manifest.get("symbols_sha256") != hashlib.sha256(symbols).hexdigest()
    ):
        raise ValueError("Stock recipe integrity check failed")
    return manifest, patch, symbols


def build_options(options: dict | None) -> dict:
    result = dict(
        ucf=True,
        unlock_all_characters=True,
        unlock_all_trophies=True,
        boot_to_vs_css=True,
        disable_items=True,
        disable_rumble=True,
        autostart_single_stage_preview=False,
        include_original_tournament_stages=True,
        tournament_stocks=4,
        tournament_timer_minutes=8,
    )
    if options is not None and not isinstance(options, dict):
        raise ValueError("Build options must be an object")
    for key, value in (options or {}).items():
        if key == "play_with_sound":
            continue  # launch-time presentation
        if (key == "external_stage_ids" and value == []) or (
            key == "external_stage_music" and value == {}
        ):
            continue
        if key not in result:
            raise ValueError(f"Unsupported stock build option: {key}")
        if key in ("tournament_stocks", "tournament_timer_minutes"):
            if type(value) is not int or not 1 <= value <= 99:
                raise ValueError(f"{key} must be an integer between 1 and 99")
        elif type(value) is not bool:
            raise ValueError(f"{key} must be true or false")
        result[key] = value
    return result


def prepare(
    iso: Path,
    recipe: Path,
    output: Path,
    stages: list[Path] | None = None,
    *,
    options: dict | None = None,
    source_root=ROOT,
) -> Path:
    iso, recipe = iso.resolve(strict=True), recipe.resolve(strict=True)
    if output.is_symlink():
        raise ValueError("Choose a local pack directory")
    output = output.resolve()
    if (
        output in (iso, recipe)
        or iso.is_relative_to(output)
        or recipe.is_relative_to(output)
    ):
        raise ValueError(
            "Keep the original ISO and recipe outside the output directory"
        )
    verify_retail(iso)
    manifest, patch, symbols = load_recipe(recipe)
    stage_paths = [p.resolve(strict=True) for p in stages or []]
    options = build_options(options)
    if not stage_paths and not options["include_original_tournament_stages"]:
        raise ValueError(
            "Select at least one stage or include the original tournament stages"
        )
    compiler_identity = hashlib.sha256()
    for name in compiler_sources():
        compiler_identity.update(name.encode("utf-8") + b"\0")
        compiler_identity.update(bytes.fromhex(file_digest(source_root / name)))
    inputs = {
        "recipe_sha256": file_digest(recipe),
        "retail_sha256": RETAIL_SHA256,
        "compiler_sha256": compiler_identity.hexdigest(),
        "stages": [file_digest(p) for p in stage_paths],
        "options": options,
    }
    existing = output / "pack.json"
    if existing.is_file():
        receipt = json.loads(existing.read_text())
        if (
            receipt.get("format") == PROFILE
            and receipt.get("inputs") == inputs
            and receipt.get("files") == output_files(output)
        ):
            return output
        raise ValueError(
            "Existing pack has different inputs or modified files. Choose a fresh output directory."
        )
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("Choose an empty or new output directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".player-pack-", dir=output.parent) as tmp:
        work = Path(tmp)
        compiler = work / "compiler"
        for name in compiler_sources():
            dst = compiler / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_root / name, dst)
        staged_identity = hashlib.sha256()
        for name in compiler_sources():
            staged_identity.update(name.encode("utf-8") + b"\0")
            staged_identity.update(bytes.fromhex(file_digest(compiler / name)))
        if staged_identity.digest() != compiler_identity.digest():
            raise ValueError("Stage compiler files changed during preparation")
        linked = apply_dol_delta(retail_dol(iso), patch)
        if hashlib.sha256(linked).hexdigest() != manifest["runtime_sha256"]:
            raise ValueError("Console runtime reconstruction mismatch")
        dol = work / "main.dol"
        offsets = work / "offsets.json"
        dol.write_bytes(linked)
        offsets.write_bytes(symbols)
        pack = work / "pack"
        pack.mkdir()
        input_dir = work / "custom"
        input_dir.mkdir()
        isolated_stages = []
        for i, (path, digest) in enumerate(zip(stage_paths, inputs["stages"])):
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("A selected stage changed during preparation")
            dst = input_dir / f"stage-{i:02}.json"
            dst.write_bytes(raw)
            isolated_stages.append(dst)
        # -I removes user site/PYTHONPATH. cwd is the complete stock-only
        # resource tree. No global build cache or hydrated donor tree is used.
        options_path = work / "options.json"
        options_path.write_text(json.dumps(options, sort_keys=True))
        command = (
            "import runpy,sys;sys.path.insert(0,'.');"
            "runpy.run_module('tools.stock_content',run_name='__main__')"
        )
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("MELEE_", "PYTHON"))
        }
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-X", "utf8",
                "-B",
                "-c",
                command,
                str(iso),
                str(dol),
                str(offsets),
                str(pack),
                str(work),
                str(options_path),
                *map(str, isolated_stages),
            ],
            cwd=compiler,
            env=env,
            check=True,
        )
        inputs_after = {
            **inputs,
            "recipe_sha256": file_digest(recipe),
            "retail_sha256": file_digest(iso),
            "stages": [file_digest(p) for p in stage_paths],
            "options": options,
        }
        if inputs_after != inputs:
            raise ValueError("Build inputs changed during preparation")
        receipt = {"format": PROFILE, "inputs": inputs, "files": output_files(pack)}
        (pack / "pack.json").write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
        )
        try:
            if output.is_dir():
                output.rmdir()  # only an empty directory
            pack.rename(output)
        except OSError:
            # Another preparer can finish the same immutable pack concurrently.
            # Keep both processes out of an existing or user-modified tree.
            if (
                not existing.is_file()
                or json.loads(existing.read_text()) != receipt
                or output_files(output) != receipt["files"]
            ):
                raise
    return output


def output_files(folder: Path) -> dict[str, str]:
    return {
        p.relative_to(folder).as_posix(): file_digest(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p != folder / "pack.json"
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, required=True)
    parser.add_argument("--recipe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--stage", type=Path, action="append", default=[])
    parser.add_argument(
        "--options", type=Path, help="Validated build options as a JSON object"
    )
    args = parser.parse_args()
    try:
        opts = json.loads(args.options.read_text()) if args.options else None
        print(prepare(args.iso, args.recipe, args.output, args.stage, options=opts))
    except (
        OSError,
        ValueError,
        KeyError,
        zipfile.BadZipFile,
        subprocess.CalledProcessError,
    ) as exc:
        parser.exit(1, f"Could not prepare the stock stage pack: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
