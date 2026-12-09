"""Local file integrity and placement helpers for player content."""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_path(root: Path, value: str, *, checked_parents=None) -> Path:
    relative = PurePosixPath(value)
    if not value or relative.is_absolute() or any(p in ("", ".", "..") for p in value.split("/")) or "\\" in value or ":" in value:
        raise ValueError(f"Unsafe asset path: {value!r}")
    candidate = root / relative
    current = root
    for index, part in enumerate(relative.parts):
        current /= part
        parent = checked_parents is not None and index + 1 < len(relative.parts)
        if parent and current in checked_parents:
            continue
        if current.is_symlink():
            raise ValueError(f"Asset paths must not traverse symbolic links: {value}")
        if parent:
            checked_parents.add(current)
    return candidate


def load_lock(root: Path) -> dict:
    lock = json.loads((root / "assets.lock.json").read_text())
    if lock["schema"] != "melee.asset-lock/v1":
        raise ValueError("Unsupported asset lock")
    return lock


def load_profile(root: Path, catalog: Path) -> dict:
    lock = load_lock(root)
    path = safe_path(catalog, lock["profile_path"])
    if digest(path) != lock["profile_sha256"]:
        raise ValueError("Asset profile does not match assets.lock.json; use the pinned catalog revision")
    profile = json.loads(path.read_text())
    if profile["schema"] != "melee.asset-profile/v1":
        raise ValueError("Unsupported asset profile")
    return profile


def matches(path: Path, row: dict) -> bool:
    return path.is_file() and path.stat().st_size == row["size"] and digest(path) == row["sha256"]


def verify_existing(target: Path, row: dict) -> None:
    if target.is_symlink() or not matches(target, row):
        raise ValueError(f"Existing asset differs; preserve or move it before hydrating: {row['path']}")


def install_if_missing(temporary: Path, target: Path, row: dict) -> bool:
    if os.name == "nt":
        os.rename(temporary, target)  # Windows refuses an existing destination.
        return True
    try:
        os.link(temporary, target)
        return True
    except OSError as error:
        if error.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM):
            raise
    # exFAT has no exclusive rename or hard links. Write only to the inode we
    # created, even if another program replaces its name during the copy.
    with temporary.open("rb") as source, target.open("xb") as destination:
        try:
            shutil.copyfileobj(source, destination)
            destination.flush()
        except BaseException:
            if target.exists() and os.path.samestat(target.lstat(), os.fstat(destination.fileno())):
                target.unlink()
            raise
        verify_existing(target, row)
        return os.path.samestat(target.lstat(), os.fstat(destination.fileno()))
