#!/usr/bin/env -S uv run python
"""Build the Win32 launcher, or add it to a verified earlier Windows player package."""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "windows"

def icon_path() -> Path:
    engine = Path(os.environ.get("STAGE_BUILDER_ENGINE_SOURCE", HERE.parents[1] / "engine-src/.build-source"))
    return engine / "platforms/windows/melee.ico"

NAME = "Melee Stage Builder.exe"
LEGACY = "Start Native Stage Builder.cmd"
UPDATER = "StageBuilderUpdate.exe"
TRUST = HERE.parent / "releases/windows/update-trust.json"

def release_number(value: str | None) -> str:
    value = value if value is not None else (SOURCE / "release-version.txt").read_text().strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){3}", value) or any(
            int(part) >= 65535 for part in value.split(".")):
        raise ValueError("A Windows release requires four canonical numeric components below 65535")
    return value


def update_settings(test_config: Path | None) -> tuple[str, str, str]:
    data = json.loads((test_config or TRUST).read_bytes())
    if set(data) - ({"api_base_url"} if test_config else set()) != ({"repository", "modulus", "exponent", "base_url"} if test_config else
                     {"repository", "modulus", "exponent"}):
        raise ValueError("Invalid Windows update trust configuration")
    repo = data["repository"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", repo) or data["exponent"] != "AQAB":
        raise ValueError("Invalid Windows release repository or key exponent")
    modulus = data["modulus"]
    raw = base64.b64decode(modulus, validate=True)
    if len(raw) != 384 or not raw[0] & 128 or base64.b64encode(raw).decode() != modulus:
        raise ValueError("Expected a canonical RSA-3072 modulus")
    api = "https://api.github.com"
    if test_config:
        url = data["base_url"]
        if not re.fullmatch(r"http://(?:localhost|127\.0\.0\.1):[0-9]{1,5}/" + re.escape(repo), url):
            raise ValueError("Update QA builds require an explicit loopback release repository")
        origin = urlsplit(url)
        api = origin.scheme + "://" + origin.netloc + "/api/v3"
        if data.get("api_base_url", api) != api:
            raise ValueError("The QA GitHub API must use the same loopback origin")
    return api, repo, modulus


def build_updater(stage: Path, version: str, test_config: Path | None) -> None:
    api, repo, modulus = update_settings(test_config)
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with tempfile.TemporaryDirectory(dir=stage.parent) as tmp:
        trust = Path(tmp) / "UpdateTrust.cs"
        trust.write_text(
            "using System.Reflection;\n"
            f'[assembly: AssemblyVersion("{version}")]\n[assembly: AssemblyFileVersion("{version}")]\n'
            'internal static class UpdateTrust {\n'
            f'    internal const string ApiUrl = "{api}";\n    internal const string Repo = "{repo}";\n'
            f'    internal const string Modulus = "{modulus}";\n}}\n', encoding="ascii")
        output = Path(tmp) / UPDATER
        subprocess.run([str(csc), "/nologo", "/optimize+", "/warnaserror+", "/target:winexe",
                        "/platform:x64", "/win32icon:" + str(icon_path()),
                        "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
                        "/reference:System.Web.Extensions.dll", "/reference:System.Core.dll",
                        "/out:" + str(output), str(trust), str(SOURCE / "StageBuilderUpdate.cs"),
                        str(SOURCE / "UpdateRelease.cs"), str(SOURCE / "UpdateWindow.cs"),
                        str(SOURCE / "GitHubAssets.cs"), str(SOURCE / "GitHubCredentials.cs")], check=True)
        verify_executable(output)
        shutil.copy2(output, stage / UPDATER)


def verify_prebuilt_version(exe: Path, version: str) -> None:
    # Query the signed executable's fixed version resource, independent of the receipt.
    dll = ctypes.windll.version
    size = dll.GetFileVersionInfoSizeW(str(exe), None)
    buffer = ctypes.create_string_buffer(size)
    value = ctypes.c_void_p()
    length = ctypes.c_uint()
    if (not size or not dll.GetFileVersionInfoW(str(exe), 0, size, buffer)
            or not dll.VerQueryValueW(buffer, "\\", ctypes.byref(value), ctypes.byref(length))
            or length.value < 16):
        raise ValueError("The prebuilt GUI launcher has no readable Windows version")
    signature, _, hi, lo = struct.unpack("<4I", ctypes.string_at(value, 16))
    actual = f"{hi >> 16}.{hi & 65535}.{lo >> 16}.{lo & 65535}"
    if (signature != 0xFEEF04BD or actual != version or
            "StageBuilderUpdate.exe".encode("utf-16le") not in exe.read_bytes()):
        raise ValueError("The prebuilt launcher must support signed updates and match the Windows release")



def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_executable(path: Path) -> None:
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) == 64 and header[:2] == b"MZ":
            stream.seek(struct.unpack_from("<I", header, 60)[0])
            pe = stream.read(94)
            if (len(pe) == 94 and pe[:6] == b"PE\0\0\x64\x86"
                    and struct.unpack_from("<H", pe, 24)[0] == 0x20b
                    and struct.unpack_from("<H", pe, 92)[0] == 2):
                return
    raise ValueError(f"{path} must be an x64 Windows GUI executable")


def build(dest: Path, version: str, toolchain_bin: Path) -> None:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:-stage-builder-preview\.|\.)(\d+)", version)
    if not match:
        raise ValueError(f"Invalid launcher version: {version}")
    compiler, resource_compiler = (toolchain_bin.resolve() / f"{tool}.exe" for tool in ("gcc", "windres"))
    env = dict(os.environ, PATH=str(compiler.parent) + os.pathsep + os.environ.get("PATH", ""))
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        temp = Path(temp)
        rc = temp / "launcher.rc"
        rc.write_text(f'#define APP_DISPLAY_VERSION "{version}"\n'
                      f'#define APP_NUMERIC_VERSION {",".join(match.groups())}\n' +
                      (SOURCE / "launcher.rc").read_text(encoding="utf-8").replace('"melee.ico"', '"' + icon_path().resolve().as_posix() + '"'), encoding="utf-8")
        subprocess.run([resource_compiler, "-I", SOURCE, rc, "-O", "coff", temp / "icon.o"],
                       cwd=SOURCE, env=env, check=True)
        subprocess.run([compiler, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-s",
                        "-mwindows", "-municode", "-Wl,--no-insert-timestamp", SOURCE / "launcher.c",
                        temp / "icon.o", "-lshell32", "-lole32", "-luuid", "-o", temp / NAME],
                       env=env, check=True)
        verify_executable(temp / NAME)
        os.replace(temp / NAME, dest)


def install_launcher(stage: Path, version: str, toolchain_bin: Path | None,
                     launcher_exe: Path | None = None) -> None:
    if launcher_exe:
        verify_executable(launcher_exe)
        shutil.copy2(launcher_exe, stage / NAME)
    else:
        if not toolchain_bin:
            raise ValueError("Select the Windows UCRT64 toolchain or a prebuilt launcher")
        build(stage / NAME, version, toolchain_bin)
    (stage / LEGACY).unlink(missing_ok=True)


def configure_companion(companion: Path) -> str:
    """Keep Python child processes quiet, including in previously built companions."""
    receipt_path = companion / "studio.json"
    receipt = json.loads(receipt_path.read_bytes())
    sites = [name.removesuffix("PIL/__init__.py") for name in receipt["files"]
             if name.lower().endswith("/site-packages/pil/__init__.py")]
    if len(sites) != 1:
        raise ValueError("Cannot locate the bundled Windows interpreter's site-packages")
    name = sites[0] + "sitecustomize.py"
    target = companion / name
    policy = SOURCE / "sitecustomize.py"
    if target.exists() and sha256(target) != sha256(policy):
        raise ValueError("The bundled interpreter already has a different site customization")
    shutil.copy2(policy, target)
    receipt["files"][name] = sha256(target)
    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return sha256(receipt_path)


def install_player_launcher(stage, engine_version, toolchain_bin, launcher_exe, studio, version=None, test_config=None):
    if not studio:
        if version or test_config:
            raise ValueError("Automatic updates are only available for Studio player installers")
        install_launcher(stage, engine_version, toolchain_bin, launcher_exe)
        return {}
    version = release_number(version)
    if launcher_exe:
        verify_executable(launcher_exe)
        verify_prebuilt_version(launcher_exe, version)
    install_launcher(stage, version, toolchain_bin, launcher_exe)
    build_updater(stage, version, test_config)
    return {"windows_update_version":version, "windows_update_test_feed":test_config is not None,
            "windows_update_trust_sha256":sha256(test_config or TRUST)}


def upgrade(source: Path, destination: Path, toolchain_bin: Path | None, launcher_exe: Path | None,
            *, release_version: str | None = None, update_test_config: Path | None = None):
    spec = importlib.util.spec_from_file_location("base_package", HERE.parent / "windows/package.py")
    base = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(base)
    if source.is_symlink() or (hasattr(source, "is_junction") and source.is_junction()):
        raise ValueError("Choose a regular Windows package")
    source, destination = source.resolve(), destination.resolve()
    if destination.exists() or destination.is_relative_to(source):
        raise ValueError("Choose a fresh destination outside the source package")
    base.verify_replaceable(source)
    receipt = json.loads((source / "build.json").read_bytes())
    if (receipt.get("product") != "native-melee-stage-builder" or not receipt.get("source_build")
            or receipt["source_build"].get("binary_sha256") != sha256(source / "melee.exe")):
        raise ValueError("Expected a Stage Builder package with a verified game executable")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / destination.name
        shutil.copytree(source, stage)
        base.verify_replaceable(stage)
        receipt.update(install_player_launcher(stage, receipt["version"], toolchain_bin, launcher_exe,
                                               receipt.get("personal_disc_included") is False and bool(receipt.get("studio")),
                                               release_version, update_test_config))
        if receipt.get("studio"):
            receipt["studio"]["sha256"] = configure_companion(stage / "resources/studio")
        (stage / "WINDOWS.txt").write_text(WINDOWS_INFO, encoding="utf-8")
        receipt["files"] = {p.relative_to(stage).as_posix(): sha256(p) for p in sorted(stage.rglob("*"))
                            if p.is_file() and p != stage / "build.json"}
        (stage / "build.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
        base.verify_replaceable(stage)
        stage.rename(destination)


WINDOWS_INFO = (
    "Open Melee Stage Builder.exe to start the app.\n"
    "Settings and saved stages use %APPDATA%\\native-melee-stage-builder by default.\n"
    "Launcher output is in Logs\\launcher.log inside this profile. Game diagnostics are in melee-pc.log.\n"
    "Installed Studio releases automatically check GitHub for signed updates. See Logs\\update.log in the player profile.\n"
    "Host and join use direct peer play. Both players need the same release and complete asset pack.\n"
)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--toolchain-bin", type=Path)
    group.add_argument("--launcher-exe", type=Path, help="An already built launcher, e.g. after Authenticode signing")
    parser.add_argument("--release-version", help="Four-part Windows application release number")
    parser.add_argument("--update-test-config", type=Path, help="Build a loopback-only QA updater with a separate public key")
    args = parser.parse_args()
    upgrade(args.package, args.destination, args.toolchain_bin, args.launcher_exe,
            release_version=args.release_version, update_test_config=args.update_test_config)
    print(args.destination)
