#!/usr/bin/env python3
"""Attach the native Stage Builder window and Studio companion to a built engine."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path[:0] = [str(ROOT), str(ROOT / "engine-src")]
from native.stage_builder import package_studio, windows_launcher
from native.windows import package as windows
from prepare import source_id

RECIPE = HERE / "stage_builder/engine-recipe.json"
APP = "Melee Stage Builder.app"
DISC_FORMATS = {".iso", ".gcm", ".ciso", ".rvz", ".wia", ".wbfs", ".msbpack", ".nmsb", ".slp"}


def packaged_engine(build: Path, requested: Path | None) -> Path:
    cache = build / "CMakeCache.txt"
    if not cache.is_file():
        raise ValueError(f"Missing engine CMake cache at {cache}")
    prefix = "CMAKE_HOME_DIRECTORY:INTERNAL="
    configured = next((line[len(prefix):] for line in cache.read_text(encoding="utf-8").splitlines()
                       if line.startswith(prefix)), "")
    if not configured or not Path(configured).is_dir():
        raise ValueError(f"Cannot find the engine source configured in {cache}")
    engine = Path(configured).resolve()
    if requested is not None and requested.resolve() != engine:
        raise ValueError(f"--engine must match the CMake source used by --build: {engine}")
    stamp = engine / ".stage-source-id"
    expected = source_id(ROOT / "melee-decomp/src")
    if not stamp.is_file() or stamp.read_text(encoding="utf-8").strip() != expected:
        raise ValueError("The configured engine source is stale. Rebuild with engine-src/build.py using a fresh --source.")
    built = build / ".stage-build-source-id"
    if not built.is_file() or built.read_text(encoding="utf-8").strip() != expected:
        raise ValueError("The native engine build is missing a matching source stamp. Rebuild with engine-src/build.py.")
    return engine


def check_engine_resources(folder: Path) -> None:
    if not (folder / "launcher.rml").is_file():
        raise ValueError("Expected the materialized native engine's launcher resources")
    for path in folder.rglob("*"):
        if path.is_symlink() or path.suffix.lower() in DISC_FORMATS or path.name == "studio":
            raise ValueError(f"Unexpected input in native engine resources: {path.relative_to(folder)}")
        if path.is_file() and path.name != "dht-nodes-v1" and path.suffix.lower() not in {
                ".png", ".rcss", ".rml", ".ttf", ".txt"}:
            raise ValueError(f"Unrecognized engine resource: {path.relative_to(folder)}")


def notices(engine: Path, location: Path):
    shutil.copytree(engine / "licenses", location / "licenses")
    shutil.copyfile(ROOT / "CREDITS.md", location / "CREDITS.md")


def windows_player(args, stage):
    engine, build = args.engine, args.build
    if not args.toolchain_bin:
        raise ValueError("A Windows build needs --toolchain-bin")
    # The embedded win32 icon is provided by the same prepared upstream checkout.
    os.environ["STAGE_BUILDER_ENGINE_SOURCE"] = str(engine)
    toolchain = args.toolchain_bin.resolve()
    dirs = [toolchain, *sorted((build / "_deps").glob("*nod*/bin"))]
    binaries = windows.resolve_binaries(build, dirs, args.redist_dir,
                                        lambda path: windows.imports(path, toolchain / "objdump.exe"))
    for name, path in binaries.items():
        shutil.copy2(path, stage / name)
    resource_source = engine / "resources"
    check_engine_resources(resource_source)
    resources = stage / "resources"
    shutil.copytree(resource_source, resources)
    notices(engine, stage)
    studio = package_studio.stage_verified(args.studio, resources / "studio", target_platform="win32")
    studio["sha256"] = windows_launcher.configure_companion(resources / "studio")
    recipe = json.loads(RECIPE.read_bytes())
    update = windows_launcher.install_player_launcher(stage, recipe["version"], toolchain, None, True)
    shutil.copyfile(HERE / "stage_builder/PLAYER.md", stage / "README.md")
    (stage / "WINDOWS.txt").write_text(windows_launcher.WINDOWS_INFO, encoding="utf-8")
    binary_hash = windows.sha256(build / "melee.exe")
    if windows.sha256(stage / "melee.exe") != binary_hash:
        raise ValueError("Native build changed during packaging")
    receipt = dict(product="native-melee-stage-builder", package_kind="native-melee-windows",
                   architecture="x86_64", version=recipe["version"], engine_recipe_sha256=windows.sha256(RECIPE),
                   profile_namespace="native-melee-stage-builder", binary_sha256=binary_hash,
                   source_build={"binary_sha256": binary_hash}, dll_imports_verified=True, runtime_verified=False,
                   studio=studio,
                   personal_disc_included=False, builder_data=None)
    receipt.update(update)
    receipt["files"] = {p.relative_to(stage).as_posix(): windows.sha256(p)
                        for p in sorted(stage.rglob("*")) if p.is_file()}
    (stage / "build.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    windows.verify_replaceable(stage)


def macho_dependencies(path):
    lines = subprocess.check_output(["otool", "-L", path], text=True).splitlines()[1:]
    return [line.strip().split(" (compatibility version", 1)[0] for line in lines if line.strip()]


def bundle_dylibs(executable, target, frameworks):
    """Resolve imports at their original paths and rebind them inside the app."""
    pending = [(executable, target)]
    selected = {}
    minimum_versions = []
    while pending:
        source, output = pending.pop()
        commands = subprocess.check_output(["otool", "-l", source], text=True)
        rpaths = re.findall(r"cmd LC_RPATH\s+cmdsize \d+\s+path (.+?) \(offset \d+\)", commands)
        minimum_versions += re.findall(r"\bminos (\d+(?:\.\d+)+)", commands)
        adjustments = []
        own_id = subprocess.check_output(["otool", "-D", source], text=True).splitlines()[1:]
        for dep in macho_dependencies(source):
            if dep in own_id or dep.startswith(("/usr/lib/", "/System/Library/")):
                continue
            name = Path(dep).name
            roots = [Path(item.replace("@loader_path", str(source.parent))
                          .replace("@executable_path", str(executable.parent))) for item in rpaths]
            if dep.startswith("@rpath/"):
                # Build targets such as SDL can be named by an rpath inherited
                # from the executable or by their sibling CMake build directory.
                options = [root / dep.removeprefix("@rpath/") for root in roots]
                options.extend([source.parent / name, executable.parent / "_deps/sdl-build" / name])
            else:
                options = [Path(dep.replace("@loader_path", str(source.parent))
                                .replace("@executable_path", str(executable.parent)))]
            actual = next((item.resolve() for item in options if item.is_file()), selected.get(name))
            if actual is None:
                raise ValueError(f"Unresolved macOS library {dep} for {source.name}")
            if name not in selected:
                selected[name] = actual
                shipped = frameworks / name
                shutil.copy2(actual, shipped)
                shipped.chmod(0o755)
                pending.append((actual, shipped))
            elif actual != selected[name]:
                raise ValueError(f"Conflicting macOS library name: {name}")
            new = "@rpath/" + name
            if new != dep:
                adjustments.extend(["-change", dep, new])
        if source != executable:
            adjustments.extend(["-id", "@rpath/" + output.name])
        wanted = "@executable_path/../Frameworks" if source == executable else "@loader_path"
        for path in rpaths:
            if path != wanted:
                adjustments.extend(["-delete_rpath", path])
        if wanted not in rpaths:
            adjustments.extend(["-add_rpath", wanted])
        if adjustments:
            subprocess.run(["install_name_tool", *adjustments, output], check=True)
    for image in [target, *(frameworks / name for name in selected)]:
        for dep in macho_dependencies(image):
            if not dep.startswith(("/usr/lib/", "/System/Library/")) and (
                    not dep.startswith("@rpath/") or not (frameworks / dep.removeprefix("@rpath/")).is_file()):
                raise ValueError(f"Unbundled library {dep} in {image.name}")
    return minimum_versions


def macos_player(args, stage):
    source = args.engine
    check_engine_resources(source / "resources")
    app = stage / APP
    target = app / "Contents"
    frameworks = target / "Frameworks"
    frameworks.mkdir(parents=True)
    (target / "MacOS").mkdir()
    resources = target / "Resources"
    resources.mkdir()
    binary = target / "MacOS/melee"
    executable = args.build / "melee"
    shutil.copy2(executable, binary)
    binary.chmod(0o755)
    subprocess.run(["strip", "-S", binary], check=True)
    minimum_versions = bundle_dylibs(executable, binary, frameworks)
    shutil.copy2(source / "platforms/macos/melee.icns", resources / "melee.icns")
    shutil.copytree(source / "resources", resources / "resources")
    # Let the engine prepare its own shader cache on this Mac's GPU.
    package_studio.stage_verified(args.studio, resources / "resources/studio", target_platform="darwin")
    notices(args.engine, resources)
    version = windows_launcher.release_number(None)
    template = (source / "platforms/macos/Info.plist").read_text(encoding="utf-8")
    data = plistlib.loads(template.replace("@MELEE_VERSION@", version).encode())
    data.update(CFBundleIdentifier="local.melee.stagebuilder.full", CFBundleName="Melee Stage Builder",
                CFBundleDisplayName="Melee Stage Builder")
    if minimum_versions:
        data["LSMinimumSystemVersion"] = max([*minimum_versions, data["LSMinimumSystemVersion"]],
                                             key=lambda v: tuple(map(int, v.split("."))))
    pack = "local.melee.stagebuilder.asset-pack"
    data.setdefault("UTExportedTypeDeclarations", []).append({
        "UTTypeIdentifier": pack, "UTTypeDescription": "Melee Stage Builder Asset Pack",
        "UTTypeConformsTo": ["public.data"], "UTTypeTagSpecification": {"public.filename-extension": ["msbpack"]}})
    data.setdefault("CFBundleDocumentTypes", []).append({"CFBundleTypeName": "Melee Stage Builder Asset Pack",
                      "CFBundleTypeRole": "Viewer", "LSHandlerRank": "Owner", "LSItemContentTypes": [pack]})
    (target / "Info.plist").write_bytes(plistlib.dumps(data))
    subprocess.run(["codesign", "--force", "--deep", "--sign", "-", "--timestamp=none", app], check=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, help="Optional check of the engine source configured by CMake")
    parser.add_argument("--build", type=Path, required=True, help="CMake output directory")
    parser.add_argument("--studio", type=Path, required=True, help="Verified companion from package_studio.py")
    parser.add_argument("--output", type=Path, required=True, help="New empty output name")
    parser.add_argument("--toolchain-bin", type=Path, help="Windows UCRT64 bin directory")
    parser.add_argument("--redist-dir", type=Path, help="Directory with the redistributable runtime DLLs")
    args = parser.parse_args()
    args.build = args.build.resolve(strict=True)
    try:
        args.engine = packaged_engine(args.build, args.engine)
    except ValueError as exc:
        parser.error(str(exc))
    output = args.output.absolute()
    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(args.engine):
        parser.error("Choose a new output outside the materialized engine source")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "player"
        stage.mkdir()
        if sys.platform == "darwin":
            macos_player(args, stage)
        elif sys.platform == "win32":
            windows_player(args, stage)
        else:
            parser.error("Package the desktop app on macOS or Windows")
        if sys.platform == "win32":
            # Copy so a normal Windows installation inherits its parent directory's ACL.
            sibling = output.parent / (".stage-player-" + uuid.uuid4().hex)
            try:
                shutil.copytree(stage, sibling)
                windows.verify_replaceable(sibling)
                sibling.rename(output)
            finally:
                if sibling.is_dir():
                    shutil.rmtree(sibling)
        else:
            stage.rename(output)
    print(output)


if __name__ == "__main__":
    main()
