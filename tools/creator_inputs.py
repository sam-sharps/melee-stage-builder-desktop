#!/usr/bin/env -S uv run python
"""Package and verify a local collection of the project's pinned original artwork."""
from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import zipfile

if __package__:
    from . import assets
else:
    import assets


MANIFEST = Path(__file__).with_name("creator_inputs.json")


def inventory() -> dict:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if manifest["schema"] != "melee.creator-inputs/v1":
        raise ValueError("Unsupported creator input manifest")
    return {row["path"]: row for row in manifest["files"]}


def verify_file(path: Path, row: dict) -> None:
    if not path.is_file() or not assets.matches(path, row):
        raise ValueError(f"Missing or changed creator input: {row['path']}")


def pose_geometry(path: Path, row: dict) -> bytes:
    """Keep the three render inputs from a recognized original capture."""
    if path.stat().st_size == row["size"]:
        verify_file(path, row)
        return path.read_bytes()
    if path.stat().st_size != row["source_size"] or assets.digest(path) != row["source_sha256"]:
        raise ValueError(f"Unknown source pose: {row['path']}")
    pose = json.loads(path.read_bytes())
    fields = {name: pose[name] for name in ("matrices", "hidden", "dobj_visibility")}
    result = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(result) != row["size"] or hashlib.sha256(result).hexdigest() != row["sha256"]:
        raise ValueError(f"Pose geometry does not match the manifest: {row['path']}")
    return result


def checked_directory(root: Path, rows: dict) -> None:
    directories = {p.as_posix() for name in rows for p in Path(name).parents}
    names = []
    for parent, children, files in os.walk(root):
        for child in children + files:
            path = Path(parent) / child
            name = path.relative_to(root).as_posix()
            if path.is_symlink() or name not in (directories if child in children else rows):
                raise ValueError(f"Unlisted or linked creator input: {name}")
        for child in files:
            name = (Path(parent) / child).relative_to(root).as_posix()
            verify_file(assets.safe_path(root, name), rows[name])
            names.append(name)
    if not names:
        raise ValueError("Empty creator input collection")


@contextmanager
def verified_inputs(path: Path) -> Iterator[Path]:
    """Yield the verified project-relative tree for a supplement ZIP or directory."""
    path = Path(path)
    if path.is_symlink():
        raise ValueError(f"Linked creator input collection: {path}")
    rows = inventory()
    if path.is_dir():
        checked_directory(path, rows)
        yield path
        return
    if not path.is_file() or not zipfile.is_zipfile(path):
        raise ValueError(f"Expected a creator input directory or ZIP: {path}")
    directories = {p.as_posix() for name in rows for p in Path(name).parents}
    try:
        with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory(prefix="melee-creator-") as work:
            dest = Path(work)
            names = set()
            for entry in archive.infolist():
                name = entry.filename
                mode = stat.S_IFMT(entry.external_attr >> 16)
                if entry.is_dir() and name[:-1] in directories and mode in (0, stat.S_IFDIR):
                    continue
                if name not in rows or name in names or mode not in (0, stat.S_IFREG):
                    raise ValueError(f"Unexpected or duplicate creator ZIP member: {name}")
                row = rows[name]
                if entry.file_size != row["size"] or entry.flag_bits & 1:
                    raise ValueError(f"Creator ZIP member differs from the manifest: {name}")
                target = assets.safe_path(dest, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output, 128 * 1024)
                verify_file(target, row)
                names.add(name)
            if not names:
                raise ValueError("Empty creator input collection")
            yield dest
    except zipfile.BadZipFile as exc:
        raise ValueError(f"Invalid creator ZIP: {exc}") from exc


def create(source: Path, destination: Path) -> int:
    """Build a reproducible ZIP of exactly the allowlisted files from a prepared tree."""
    if source.is_symlink() or not source.is_dir():
        raise ValueError(f"Expected a local project input tree: {source}")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Destination already exists: {destination}")
    if destination.suffix.lower() != ".zip":
        raise ValueError("Choose a .zip filename for the creator input collection")
    rows = inventory()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".creator-") as work:
        temporary = Path(work) / "creator-inputs.zip"
        with zipfile.ZipFile(temporary, "x") as archive:
            for name, row in sorted(rows.items()):
                file = assets.safe_path(source, name)
                entry = zipfile.ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | 0o644) << 16
                if row.get("provenance") == "captured_pose":
                    archive.writestr(entry, pose_geometry(file, row))
                    continue
                verify_file(file, row)
                with file.open("rb") as src, archive.open(entry, "w") as dst:
                    shutil.copyfileobj(src, dst, 128 * 1024)
        with verified_inputs(temporary):
            os.link(temporary, destination)
    return len(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("create", help="Build a ZIP from a local prepared tree")
    pack.add_argument("--from-tree", required=True, type=Path)
    pack.add_argument("--out", required=True, type=Path)
    verify = commands.add_parser("verify", help="Check a creator ZIP or an unpacked creator directory")
    verify.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "create":
            print(f"Wrote {create(args.from_tree, args.out)} verified creator files to {args.out}")
        else:
            with verified_inputs(args.path) as directory:
                count = sum(path.is_file() for path in directory.rglob("*"))
                print(f"Verified {count} creator files")
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
