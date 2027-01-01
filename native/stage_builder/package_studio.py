#!/usr/bin/env -S uv run python
"""Assemble Stage Builder's relocatable desktop authoring and setup companion."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def sha(path: Path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepared_portraits(directory: Path, profile: bytes, manifest: bytes) -> dict[str, bytes]:
    """Use our pinned renders so desktop GPU differences cannot change a pack."""
    base = Path("stage-editor/character-skins/dbz")
    paths = set()
    for asset in json.loads(manifest)["assets"]:
        name = asset["id"]
        if Path(name).name != name or not name.startswith("dbz_"):
            raise ValueError("Invalid DBZ portrait ID.")
        paths.update(base / "portraits" / folder / (name + suffix) for folder, suffix in (
            ("generated", ".png"), ("generated", "-render.png"), ("previews", ".png")))
        packed = Path(asset["portrait"]["source_path"])
        if packed.parent != base or not packed.match("MnDz*.dat"):
            raise ValueError(f"Invalid DBZ portrait texture archive: {packed}")
        paths.add(packed)
    images = {}
    for row in json.loads(profile)["files"]:
        target = Path(row["path"])
        if target not in paths:
            continue
        source = directory / target.relative_to(base)
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Missing prepared portrait: {target.name}")
        data = source.read_bytes()
        if len(data) != row["size"] or hashlib.sha256(data).hexdigest() != row["sha256"]:
            raise ValueError(f"Prepared portrait differs from the pinned catalog: {target.name}")
        images[target.as_posix()] = data
    if not images or set(images) != {p.as_posix() for p in paths}:
        raise ValueError("The pinned catalog does not cover the DBZ portrait manifest.")
    return images


def bundle_stage_photos(source: Path, destination: Path) -> None:
    """Package only pristine stage renders, never a player's photos or profile."""
    sys.path[:0] = [str(ROOT / "stage-editor"), str(ROOT)]
    from native_playtest import validate_rendered_photo

    renders = sorted(source.glob("*.auto.bmp"))
    if not renders:
        raise ValueError("The stage photo directory contains no default renders.")
    destination.mkdir()
    for path in renders:
        if path.is_symlink() or not re.fullmatch(r"[a-f0-9]{8}-[a-f0-9]{40}-00000000\.auto\.bmp", path.name):
            raise ValueError(f"Invalid default stage photo name: {path.name}")
        validate_rendered_photo(path)
        shutil.copyfile(path, destination / path.name)


def bundle_stage_patch(source: Path, destination: Path, platform: str) -> None:
    """Package this system's patched Melee Unlocked libraries, with the source and licence they come under."""
    manifest = json.loads((source / "manifest.json").read_bytes())
    if manifest.get("schema") != "melee.stage-builder.unlocked-patch/v1" or not manifest["libraries"].get(platform):
        raise ValueError("The stage patch folder has no Melee Unlocked library for this system.")
    manifest["libraries"] = {platform: manifest["libraries"][platform]}
    destination.mkdir()
    for name in ("source.patch", "LICENSE.txt", "README.txt"):
        shutil.copyfile(source / name, destination / name)
    for official, entry in manifest["libraries"][platform].items():
        if not re.fullmatch("[a-f0-9]{64}", official):
            raise ValueError("Invalid official library hash in the stage patch manifest.")
        for part in ("library", "exclusions"):
            path = PurePosixPath(entry[part])
            if path.is_absolute() or ".." in path.parts or sha(source / path) != entry[part + "_sha256"]:
                raise ValueError(f"Stage patch file differs from its manifest: {path}")
            (destination / path).parent.mkdir(exist_ok=True)
            shutil.copyfile(source / path, destination / path)
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def workspace_files(prepared_artwork: Path | None = None):
    """Assemble the same reviewed compiler/editor workspace from this release checkout."""
    manifest = json.loads((ROOT / "tools/studio-workspace-files.json").read_bytes())
    if manifest["schema"] != "melee.studio-workspace-files/v1":
        raise ValueError("Unsupported Studio workspace manifest")
    files = {}
    for name in manifest["files"]:
        relative = PurePosixPath(name)
        path = ROOT / relative
        if (relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name
                or ":" in name or "\\" in name or path.resolve() != path or name in files):
            raise ValueError(f"Invalid Studio workspace file: {name}")
        files[name] = path.read_bytes()
    if prepared_artwork is not None:
        lock = json.loads(files["assets.lock.json"])
        manifest = files["stage-editor/character-skins/dbz/manifest.json"]
        files.update(prepared_portraits(prepared_artwork, files["asset-catalog/" + lock["profile_path"]], manifest))
    return files


def bundle_pack_inputs(destination: Path, creator_zip: Path | None, terminal_patch: Path | None,
                       archived_pages: Path | None = None) -> None:
    from tools import assets, creator_inputs, pack_inputs

    if creator_zip is None and terminal_patch is None and archived_pages is None:
        return
    destination.mkdir()
    if creator_zip is not None:
        archive = destination / "stage-builder-creator-inputs.zip"
        shutil.copyfile(creator_zip, archive)
        with creator_inputs.verified_inputs(archive) as verified:
            if any(not (verified / name).is_file() for name in creator_inputs.inventory()):
                raise ValueError("Bundled creator inputs must include every file in the artwork manifest.")
    if terminal_patch is not None:
        spec = json.loads((ROOT / "tools/terminal_patch.json").read_text(encoding="utf-8"))
        patch = destination / spec["filename"]
        shutil.copyfile(terminal_patch, patch)
        if patch.stat().st_size != spec["size"] or sha(patch) != spec["sha256"]:
            raise ValueError("Bundled Terminal V2 patch differs from the pinned size or SHA-256.")
    if archived_pages is not None:
        if archived_pages.is_symlink() or not archived_pages.is_dir():
            raise ValueError("Choose the original Mango evidence directory.")
        profile = assets.load_profile(ROOT, ROOT / "asset-catalog")
        rows = {row["path"]: row for row in profile["files"]}
        for name in pack_inputs.LOCAL_MANGO_PAGES:
            source = assets.safe_path(archived_pages, name)
            if not source.is_file():
                raise ValueError(f"Missing archived page: {name}")
            target = destination / source.name
            shutil.copyfile(source, target)
            assets.verify_existing(target, rows[pack_inputs.MANGO_EVIDENCE_DIR + name])


def build(output: Path, recipe: Path, python: Path, curated_recipe: Path | None = None,
          creator_zip: Path | None = None, terminal_patch: Path | None = None, prepared_artwork: Path | None = None,
          stage_photos: Path | None = None, archived_pages: Path | None = None, stage_patch: Path | None = None,
          *, console_recipe: Path | None = None, curated_console_recipe: Path | None = None):
    sys.path.insert(0, str(ROOT))
    from tools.prepare_player_pack import CURATED_PROFILE, load_recipe
    load_recipe(recipe)
    if output.exists():
        raise ValueError("Choose a fresh Studio output folder.")
    prefix = Path(subprocess.check_output([python, "-I", "-c", "import sys; print(sys.base_prefix)"], text=True).strip())
    if not (prefix / "BUILD").is_file() or prefix.name.startswith("Python.framework"):
        raise ValueError("Select an unmodified uv-managed python-build-standalone interpreter.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".stage-studio-", dir=output.parent) as temp:
        stage = Path(temp) / "studio"
        stage.mkdir()
        bundle_pack_inputs(stage / "pack-inputs", creator_zip, terminal_patch, archived_pages)
        if stage_photos is not None:
            bundle_stage_photos(stage_photos, stage / "stage-photos")
        if stage_patch is not None:
            bundle_stage_patch(stage_patch, stage / "stage-patch", sys.platform)
        runtime = stage / "python"
        shutil.copytree(prefix, runtime, symlinks=True, ignore=shutil.ignore_patterns(
            "__pycache__", "*.pyc", "*.pyo", "*.a", "site-packages", "pip", "pip3", "pip3.*"))
        for path in runtime.rglob("*"):
            if path.is_symlink() and (not path.resolve().is_relative_to(runtime.resolve()) or not path.exists()):
                raise ValueError(f"Non-relocatable runtime link: {path.relative_to(runtime)}")
        bundled = runtime / ("python.exe" if sys.platform == "win32" else "bin/python3")
        paths = json.loads(subprocess.check_output([bundled, "-I", "-c",
            "import json,sys,sysconfig;print(json.dumps([sys.prefix,sysconfig.get_paths()['purelib']]))"], text=True))
        if Path(paths[0]).resolve() != runtime.resolve():
            raise ValueError("Copied interpreter does not resolve its own runtime.")
        site = Path(paths[1])
        site.mkdir(parents=True, exist_ok=True)
        lock = tomllib.loads((ROOT / "uv.lock").read_text())
        requirements = Path(temp) / "requirements.txt"
        modules = {"pillow", "playwright", "pyee", "typing-extensions", "greenlet"}
        lines = []
        for package in lock["package"]:
            if package["name"] in modules:
                hashes = " ".join("--hash=" + wheel["hash"] for wheel in package["wheels"])
                lines.append(f"{package['name']}=={package['version']} {hashes}")
        requirements.write_text("\n".join(lines) + "\n")
        subprocess.run(["uv", "pip", "install", "--python", bundled, "--target", site, "--only-binary", ":all:",
                        "--no-deps", "--require-hashes", "-r", requirements], check=True)
        subprocess.run([bundled, "-I", "-B", "-c", "import ssl,bz2,sqlite3;sqlite3.connect(':memory:').close();from PIL import Image;Image.new('RGB',(1,1)).tobytes()"], check=True)
        shutil.copy2(HERE / "studio.py", stage / "studio.py")
        shutil.copy2(ROOT / "tools/pack_progress.py", stage / "pack_progress.py")
        (stage / "recipes").mkdir()
        shutil.copy2(recipe, stage / "recipes/stock.sbrecipe")
        if curated_recipe:
            load_recipe(curated_recipe, profile=CURATED_PROFILE)
            shutil.copy2(curated_recipe, stage / "recipes/curated.sbrecipe")
        if console_recipe is not None:
            load_recipe(console_recipe)
            shutil.copy2(console_recipe, stage / "recipes/console-stock.sbrecipe")
        if curated_console_recipe is not None:
            load_recipe(curated_console_recipe, profile=CURATED_PROFILE)
            shutil.copy2(curated_console_recipe, stage / "recipes/console-curated.sbrecipe")
        with zipfile.ZipFile(stage / "workspace.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            for name, contents in sorted(workspace_files(prepared_artwork).items()):
                info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
                archive.writestr(info, contents, compress_type=zipfile.ZIP_DEFLATED)
        if sys.platform == "win32":
            subprocess.run([sys.executable, HERE / "build_studio_window.py", "--output", stage], check=True)
        # Each package owns this complete companion. Copy and verify only this closure.
        receipt = {"schema": "melee.stage-builder.studio/v1", "platform": sys.platform,
                   "files": inventory(stage)}
        (stage / "studio.json").write_text(json.dumps(receipt, indent=2) + "\n")
        stage.rename(output)


def inventory(folder: Path):
    result = {}
    for path in sorted(folder.rglob("*")):
        if path == folder / "studio.json":
            continue
        if path.is_symlink():
            result[path.relative_to(folder).as_posix()] = "link:" + str(path.readlink())
        elif path.is_file():
            result[path.relative_to(folder).as_posix()] = sha(path)
    return result


def stage_verified(source: Path, dest: Path, *, target_platform: str):
    if source.is_symlink() or dest.exists():
        raise ValueError("Studio requires a fresh destination and a regular source folder.")
    receipt = json.loads((source / "studio.json").read_text())
    if receipt.get("schema") != "melee.stage-builder.studio/v1" or receipt.get("platform") != target_platform:
        raise ValueError("The editor companion targets a different platform.")
    if receipt["files"] != inventory(source):
        raise ValueError("The editor companion has changed since assembly.")
    shutil.copytree(source, dest, symlinks=True)
    if inventory(dest) != receipt["files"]:
        raise ValueError("The staged editor companion differs from its receipt.")
    return {"sha256": sha(dest / "studio.json"), "workspace_sha256": sha(dest / "workspace.zip"),
            "recipe_sha256": sha(dest / "recipes/stock.sbrecipe")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recipe", type=Path, required=True)
    parser.add_argument("--curated-recipe", type=Path, required=True, help="Local build recipe for the complete stage pack")
    parser.add_argument("--console-recipe", type=Path, help="Stock PowerPC recipe for exported discs")
    parser.add_argument("--curated-console-recipe", type=Path, help="Complete-pack PowerPC recipe for exported discs")
    parser.add_argument("--creator-inputs", type=Path, help="Bundle the verified creator artwork ZIP with the player")
    parser.add_argument("--prepared-artwork", type=Path, help="Bundle the verified portrait PNGs and texture archives from this DBZ artwork directory")
    parser.add_argument("--stage-photos", type=Path, help="Bundle default stage renders from capture_stage_photos.py")
    parser.add_argument("--stage-patch", type=Path, help="Bundle the patched Melee Unlocked libraries from this stage-patch folder")
    parser.add_argument("--terminal-patch", type=Path, help="Bundle the pinned Terminal V2 stage patch with the player")
    parser.add_argument("--archived-pages", type=Path, help="Bundle the two pinned historical pages from the Mango evidence directory")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--python", type=Path, help="Base python-build-standalone interpreter")
    args = parser.parse_args()
    if args.stage_patch is None:
        print("No --stage-patch: this app cannot add stage support to Melee Unlocked.", file=sys.stderr)
    python = args.python or Path(subprocess.check_output(
        ["uv", "python", "find", "--managed-python", "--no-project", "3.13"], text=True).strip())
    build(args.output.resolve(), args.recipe, python, args.curated_recipe,
          args.creator_inputs, args.terminal_patch, args.prepared_artwork, args.stage_photos, args.archived_pages, args.stage_patch,
          console_recipe=args.console_recipe, curated_console_recipe=args.curated_console_recipe)


if __name__ == "__main__":
    main()
