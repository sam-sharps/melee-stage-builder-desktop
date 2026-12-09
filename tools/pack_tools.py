#!/usr/bin/env -S uv run python
"""Fetch the pinned creator-pack tools to player storage and verify their installed files."""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

LOCK = Path(__file__).with_name("pack_tools.json")
GROUPS = {"patches": {"xdelta3", "7zip"}, "audio": {"ffmpeg", "vgaudio", "dotnet"}, "recordings": {"yt-dlp"},
          "portraits": {"chromium"}}


def digest(path: Path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


PORTRAIT_RENDERS = "stage-editor/character-skins/dbz/portraits/generated/"


def is_portrait_render(name):
    return name.startswith(PORTRAIT_RENDERS) and name.endswith(".png")


def player_tool_groups(root: Path):
    """Packaged renders have already been built; only source installs need Chromium."""
    lock_path = root / "assets.lock.json"
    if lock_path.is_file():
        import assets
        profile = assets.load_profile(root, root / "asset-catalog")
        renders = [r for r in profile["files"] if is_portrait_render(r["path"])]
        if renders and all((p := root / r["path"]).is_file() and p.stat().st_size == r["size"]
                           and digest(p) == r["sha256"] for r in renders):
            return ("patches", "audio")
    return tuple(GROUPS)


def platform_key():
    machine = platform.machine().lower()
    arch = {"amd64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine)
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform) + "-" + arch


def relative(name):
    p = PurePosixPath(name)
    if not p.parts or p.is_absolute() or ".." in p.parts or "\\" in name or ":" in name:
        raise ValueError(f"Unexpected archive path: {name}")
    return Path(*p.parts)


def extract(spec, archive, output):
    kind = spec["kind"]
    if kind == "file":
        shutil.copyfile(archive, output / spec["path"])
        (output / spec["path"]).chmod(0o755)
        return
    strip = spec.get("strip", "")
    if kind.startswith("zip"):
        reader = zipfile.ZipFile(archive)
        entries = ((s.filename, s.is_dir(), (s.external_attr >> 16), lambda s=s: reader.open(s))
                   for s in reader.infolist())
    else:
        reader = tarfile.open(archive)
        entries = ((s.name, s.isdir(), s.mode, lambda s=s: reader.extractfile(s))
                   for s in reader if s.isdir() or s.isreg())
    with reader:
        for name, directory, mode, open_member in entries:
            if directory:
                continue
            if kind.endswith("member"):
                if name != spec["member"]:
                    continue
                filename = spec["path"]
            elif name.startswith(strip):
                filename = name[len(strip):]
            else:
                continue
            if stat.S_ISLNK(mode):
                raise ValueError(f"Unsupported link in tool package: {name}")
            target = output / relative(filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            with open_member() as src, target.open("xb") as dest:
                shutil.copyfileobj(src, dest)
            target.chmod(0o755 if mode & 0o111 or filename == spec["path"] else 0o644)


def file_map(root):
    return {p.relative_to(root).as_posix(): digest(p) for p in sorted(root.rglob("*"))
            if p.is_file() and not p.is_symlink() and p != root / "verified.json"}


def install(directory: Path, name: str, spec: dict, offline: bool, progress=None):
    version = spec["sha256"]
    dest = directory / name / version
    stamp = dest / "verified.json"
    if stamp.is_file():
        if dest.is_symlink() or any(x.is_symlink() for x in dest.rglob("*")) or file_map(dest) != json.loads(stamp.read_text()):
            raise ValueError(f"Installed {name} differs from its verified copy. Remove {dest} to reinstall.")
        if spec["kind"] == "file" and digest(dest / spec["path"]) != version:
            raise ValueError(f"Installed {name} failed its release SHA-256 check.")
        return str(dest / spec["path"])
    if offline:
        raise ValueError(f"{name} needs an initial download")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".install-", dir=dest.parent) as temp:
        temp = Path(temp)
        archive = temp / "download"
        request = urllib.request.Request(spec["url"], headers={"User-Agent": "Melee-Stage-Builder/1"})
        if progress:
            progress.transfer(name, 0, spec["size"])
        with urllib.request.urlopen(request, timeout=45) as response, archive.open("xb") as out:
            # Stream and enforce the pinned size before trusting local executable content.
            left = spec["size"]
            while left:
                chunk = response.read(min(1 << 20, left))
                if not chunk:
                    raise ValueError(f"Incomplete {name} download")
                out.write(chunk)
                left -= len(chunk)
                if progress:
                    progress.transfer(name, spec["size"] - left, spec["size"])
            if response.read(1):
                raise ValueError(f"{name} download exceeds its pinned size")
        if progress:
            progress.finish_transfer(name)
            progress.update("Installing setup tools", name)
        if digest(archive) != version:
            raise ValueError(f"{name} failed its release SHA-256 check")
        ready = temp / "ready"
        ready.mkdir()
        extract(spec, archive, ready)
        if not (ready / spec["path"]).is_file():
            raise ValueError(f"{name} executable missing from the verified archive")
        (ready / "verified.json").write_text(json.dumps(file_map(ready), sort_keys=True))
        try:
            ready.rename(dest)
        except OSError:
            # A concurrent instance may just have installed this same immutable revision.
            if not stamp.is_file():
                raise
            return install(directory, name, spec, True)
    return str(dest / spec["path"])


def existing_yt_dlp(directory: Path, spec: dict | None = None):
    executable = shutil.which("yt-dlp")
    if executable is None and sys.platform == "darwin":
        # Finder applications do not inherit the user's interactive shell PATH.
        locations = ("/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin"))
        executable = shutil.which("yt-dlp", path=os.pathsep.join(locations))
    if executable:
        return str(Path(executable).absolute())
    if spec is None:
        lock = json.loads(LOCK.read_text())
        spec = lock["platforms"].get(platform_key(), {}).get("yt-dlp")
    if spec:
        # Check its actual bytes before exposing the cached copy to the downloader.
        base = directory / "yt-dlp" / spec["sha256"]
        cached = base / spec["path"]
        try:
            if (not cached.is_symlink() and cached.is_file() and os.access(cached, os.X_OK)
                    and cached.stat().st_size == spec["size"] and digest(cached) == spec["sha256"]):
                return str(cached)
        except OSError:
            # An unavailable optional binary must leave local conversion and play available.
            return None
    return None


def prepare(directory: Path, groups=tuple(GROUPS), offline=False, progress=None):
    directory = directory.resolve()
    lock = json.loads(LOCK.read_text())
    target = platform_key()
    available, issues = {}, {}
    specs = lock["platforms"].get(target, {})
    if "audio" in groups or "recordings" in groups:
        yt_dlp = existing_yt_dlp(directory, specs.get("yt-dlp"))
        if yt_dlp:
            available["yt-dlp"] = yt_dlp
    if not specs:
        return available, {"platform": f"Automatic tool downloads are unavailable for {target}."}
    wanted = {name for group in groups for name in GROUPS[group]}
    if offline or "yt-dlp" in available:
        wanted.discard("yt-dlp")
    elif "audio" in groups:
        wanted.add("yt-dlp")
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        options = {"progress": progress} if progress else {}
        jobs = {pool.submit(install, directory, k, v, offline, **options): k for k, v in specs.items() if k in wanted}
        for count, future in enumerate(concurrent.futures.as_completed(jobs), 1):
            name = jobs[future]
            try:
                available[name] = future.result()
            except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
                issues[name] = str(exc)
                if progress:
                    progress.issue(f"Tool: {name} — {exc}")
            finally:
                if progress:
                    progress.finish_transfer(name)
                    progress.update("Checking setup tools", name, count, len(jobs), "tools")
    return available, issues


def environment(paths: dict[str, str]) -> dict[str, str]:
    env = os.environ.copy()
    bins = [str(Path(path).parent) for name, path in paths.items() if name != "yt-dlp"]
    if "yt-dlp" in paths:
        bins.append(str(Path(paths["yt-dlp"]).parent))
    env["PATH"] = os.pathsep.join([*bins, env.get("PATH", "")])
    for name, key in (("ffmpeg", "MELEE_FFMPEG"), ("vgaudio", "MELEE_VGAUDIOCLI"),
                      ("dotnet", "MELEE_DOTNET"), ("chromium", "MELEE_PORTRAIT_BROWSER")):
        if name in paths:
            env[key] = paths[name]
    if "ffmpeg" in paths and platform_key() in {"macos-x86_64", "windows-x86_64"}:
        env["MELEE_CREATOR_PCM_FORMAT"] = "sse2-floor"
    if "dotnet" in paths:
        env["DOTNET_ROOT"] = str(Path(paths["dotnet"]).parent)
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--group", choices=GROUPS, action="append")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    files, issues = prepare(args.directory, args.group or tuple(GROUPS), args.offline)
    print(json.dumps({"ready": files, "issues": issues}, indent=2))
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
