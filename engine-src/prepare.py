#!/usr/bin/env python3
"""Combine the pinned public desktop port with this project's shared game and platform code."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
UPSTREAM = "https://github.com/999sian/melee-pc.git"
REVISION = "0fb0af3304d3469308b5574369a6ec86f145632f"
# The desktop build uses neither the upstream's example data nor its pre-recorded GPU caches.
SECTIONS = ["CMakeLists.txt", "VERSION", "cmake", "extern", "src", "resources", "platforms", "licenses", "tools"]
EXCLUDED = [":(exclude,glob)tools/*.db.gz", ":(exclude,glob)tools/**/*.db.gz"]


def source_id(canonical: Path) -> str:
    digest = hashlib.sha256(REVISION.encode())
    for parent, rels in ((HERE, ["overlay", "console-compat.patch", "console-files.json", "prepare.py"]),
                         (canonical, ["Runtime", "melee", "sysdolphin"])):
        for name in rels:
            node = parent / name
            files = sorted(node.rglob("*")) if node.is_dir() else [node]
            for file in files:
                if file.is_file() and file.name != ".DS_Store":
                    digest.update(file.relative_to(parent).as_posix().encode() + b"\0")
                    digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def prepare(destination: Path, repository: Path, canonical: Path) -> None:
    if destination.exists() or destination.is_symlink():
        raise ValueError(f"Choose a fresh output directory: {destination}")
    spec = json.loads((HERE / "console-files.json").read_text(encoding="utf-8"))
    for name in spec["roots"]:
        if not (canonical / name).is_dir():
            raise ValueError(f"Missing shared game sources: {canonical / name}")
    if not repository.exists():
        if repository != HERE / ".upstream":
            raise ValueError(f"Missing upstream cache: {repository}")
        subprocess.run(["git", "init", "--bare", str(repository)], check=True)
    git = ["git", "-C", str(repository)]
    has_base = subprocess.run([*git, "cat-file", "-t", REVISION], capture_output=True)
    if has_base.returncode or has_base.stdout.strip() != b"commit":
        if repository != HERE / ".upstream":
            raise ValueError(f"The supplied cache needs the public port commit {REVISION}.")
        subprocess.run([*git, "fetch", "--depth=1", UPSTREAM, REVISION], check=True)

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".engine-", dir=destination.parent) as temporary:
        work = Path(temporary)
        snapshot = work / "upstream.tar"
        subprocess.run([*git, "archive", "-o", str(snapshot), REVISION, "--", *SECTIONS, *EXCLUDED], check=True)
        stage = work / "source"
        stage.mkdir()
        with tarfile.open(snapshot) as archive:
            archive.extractall(stage, filter="data")
        for name in spec["roots"]:
            target = stage / "src" / name
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(canonical / name, target, ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))
        for name in spec["omit"]:
            (stage / "src" / name).unlink(missing_ok=True)
        # The surrounding source checkout must not redirect git apply to its work tree.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["GIT_CEILING_DIRECTORIES"] = str(stage)
        subprocess.run(["git", "-c", "apply.whitespace=nowarn", "apply", "--", str(HERE / "console-compat.patch")],
                       cwd=stage / "src", env=env, check=True)
        shutil.copytree(HERE / "overlay", stage, dirs_exist_ok=True)
        (stage / ".stage-source-id").write_text(source_id(canonical) + "\n")
        stage.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / ".build-source")
    parser.add_argument("--upstream-cache", type=Path, default=HERE / ".upstream",
                        help="Optional existing Git database containing the pinned public port commit.")
    parser.add_argument("--console-src", type=Path, default=HERE.parent / "melee-decomp" / "src")
    args = parser.parse_args()
    prepare(args.output.absolute(), args.upstream_cache.absolute(), args.console_src.absolute())
