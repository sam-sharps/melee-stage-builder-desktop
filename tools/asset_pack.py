#!/usr/bin/env -S uv run python
"""A portable, offline Stage Builder asset library bound to the installed catalog."""
from __future__ import annotations

import argparse
from contextlib import closing, nullcontext
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import json
import tempfile

if __package__:
    from . import assets
else:
    import assets


APPLICATION_ID = 0x4D534250  # MSBP
VERSION = 1
INFO_TABLE = "CREATE TABLE pack(profile_sha256 TEXT NOT NULL)"
ASSET_TABLE = "CREATE TABLE assets(path TEXT PRIMARY KEY NOT NULL, content BLOB NOT NULL)"
BUFFER = 1024 * 1024


def inventory(workspace: Path, catalog: Path | None = None):
    profile = assets.load_profile(workspace, catalog or workspace / "asset-catalog")
    files = {}
    disc_count = 0
    for row in profile["files"]:
        name = row["path"]
        if name.startswith("iso/") and name.lower().endswith(".iso"):
            disc_count += 1
            continue
        if not name.startswith("stage-editor/") or name in files:
            raise ValueError(f"Unexpected asset in the installed catalog: {name}")
        files[name] = row
    if disc_count != 1 or not files:
        raise ValueError("The installed catalog must identify the separate retail ISO and its assets.")
    return assets.load_lock(workspace)["profile_sha256"], files


def note(progress, phase, name, completed, total):
    if progress is not None:
        progress.update(phase, Path(name).name, completed, total, "files")


def file_stamp(path):
    try:
        info = path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    change = info.st_ctime_ns
    if os.name == "nt":
        # Python's Windows st_ctime can report creation time. NTFS ChangeTime
        # also changes on an in-place write that restores the old mtime.
        import ctypes
        import msvcrt
        with path.open("rb") as stream:
            basic = (ctypes.c_longlong * 5)()
            ok = ctypes.windll.kernel32.GetFileInformationByHandleEx(
                ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno())), 0,
                ctypes.byref(basic), ctypes.sizeof(basic))
            change = basic[3] if ok else 0
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, change]


class VerifiedFiles:
    """Reuse successful content checks only while the same ordinary file is unchanged."""

    def __init__(self, cache_file=None):
        self.path = cache_file
        self.rows = {}
        self.changed = False
        if cache_file is not None:
            try:
                if not cache_file.is_symlink() and cache_file.stat().st_size <= 2 * 1024 * 1024:
                    rows = json.loads(cache_file.read_bytes())
                    if isinstance(rows, dict):
                        self.rows = rows
            except (OSError, ValueError):
                pass

    def matches(self, path, expected, size=None, sha1=None):
        stamp = file_stamp(path)
        if stamp is None or (size is not None and stamp[2] != size):
            return False
        key = str(path)
        entry = [expected, sha1, *stamp]
        reusable = bool(stamp[1] and stamp[4])
        if reusable and self.rows.get(key) == entry:
            return True
        primary = hashlib.sha256()
        secondary = hashlib.sha1() if sha1 else None
        with path.open("rb") as stream:
            while block := stream.read(BUFFER):
                primary.update(block)
                if secondary is not None:
                    secondary.update(block)
        if (primary.hexdigest() != expected or (secondary and secondary.hexdigest() != sha1)
                or file_stamp(path) != stamp):
            return False
        if reusable:
            self.rows[key] = entry
            self.changed = True
        return True

    def save(self):
        if self.path is None or not self.changed:
            return
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False, mode="w") as out:
            json.dump(self.rows, out, separators=(",", ":"))
        try:
            os.replace(out.name, self.path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def verify_workspace(workspace: Path, *, catalog=None, progress=None, verified=None) -> str:
    identity, files = inventory(workspace, catalog)
    checked_parents = set()
    for completed, (name, row) in enumerate(files.items(), 1):
        target = assets.safe_path(workspace, name, checked_parents=checked_parents)
        matches = (verified.matches(target, row["sha256"], row["size"]) if verified is not None
                   else assets.matches(target, row))
        if not matches:
            raise ValueError(f"Missing or damaged required asset: {name}")
        note(progress, "Verifying installed assets", name, completed, len(files))
    return identity


def transfer_content(source, destination, row):
    digest = hashlib.sha256()
    size = 0
    while chunk := source.read(BUFFER):
        size += len(chunk)
        if size > row["size"]:
            break
        digest.update(chunk)
        if destination is not None:
            destination.write(chunk)
    if size != row["size"] or digest.hexdigest() != row["sha256"]:
        raise ValueError(f"Damaged required asset: {row['path']}")


def export_pack(workspace: Path, destination: Path, *, catalog=None, progress=None) -> str:
    """Publish only a completely verified library, always as one closed database file."""
    identity, files = inventory(workspace, catalog)
    if destination.is_symlink() or destination.suffix.lower() != ".msbpack":
        raise ValueError("Choose an ordinary .msbpack file for the asset pack.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".asset-export-", dir=destination.parent) as temporary:
        staged = Path(temporary) / "pack"
        with closing(sqlite3.connect(staged)) as db, db:
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.execute(f"PRAGMA user_version={VERSION}")
            db.execute(INFO_TABLE)
            db.execute(ASSET_TABLE)
            db.execute("INSERT INTO pack VALUES (?)", (identity,))
            for completed, (name, row) in enumerate(sorted(files.items()), 1):
                source = assets.safe_path(workspace, name)
                if not source.is_file():
                    raise ValueError(f"Missing required asset: {name}")
                key = db.execute("INSERT INTO assets VALUES (?, zeroblob(?))",
                                 (name, row["size"])).lastrowid
                with source.open("rb") as stream, db.blobopen("assets", "content", key) as blob:
                    transfer_content(stream, blob, row)
                note(progress, "Creating shareable asset pack", name, completed, len(files))
        os.replace(staged, destination)
    return identity


def read_pack(source, workspace, catalog, progress, staged=None):
    identity, files = inventory(workspace, catalog)
    if source.is_symlink() or not source.is_file():
        raise ValueError("Choose an existing Stage Builder asset pack.")
    # Bound both the outer file and individual SQLite allocations using the trusted catalog.
    file_size = source.stat().st_size
    payload_size = sum(row["size"] for row in files.values())
    if file_size > payload_size + (len(files) + 16) * 8192:
        raise ValueError("The asset pack is larger than the installed catalog permits.")
    uri = source.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, max(row["size"] for row in files.values()) + 4096)
        if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                or db.execute("PRAGMA user_version").fetchone()[0] != VERSION):
            raise ValueError("This file is not a supported Stage Builder asset pack.")
        schema = db.execute("SELECT name, sql FROM sqlite_schema ORDER BY name LIMIT 4").fetchall()
        if schema != [("assets", ASSET_TABLE), ("pack", INFO_TABLE), ("sqlite_autoindex_assets_1", None)]:
            raise ValueError("The asset pack has an unexpected database structure.")
        if db.execute("SELECT profile_sha256 FROM pack LIMIT 2").fetchall() != [(identity,)]:
            raise ValueError("This asset pack requires a different Stage Builder catalog.")
        if db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0] != file_size:
            raise ValueError("The asset pack file is truncated or contains extra data.")
        entries = {}
        entries_query = ("SELECT rowid, CASE WHEN typeof(path) = 'text' AND length(CAST(path AS BLOB)) <= 512 "
                         "THEN path END, length(content), typeof(content) FROM assets")
        for key, name, size, kind in db.execute(entries_query):
            if name not in files or name in entries:
                raise ValueError("The asset pack contains an unexpected entry.")
            if size != files[name]["size"] or kind != "blob":
                raise ValueError(f"Damaged required asset: {name}")
            entries[name] = key
        missing = sorted(files.keys() - entries.keys())
        if missing:
            noun = "file" if len(missing) == 1 else "files"
            raise ValueError(f"Asset pack incomplete. {len(missing)} required {noun} missing: {missing[0]}")
        pending = {}
        for completed, (name, row) in enumerate(files.items(), 1):
            dest = None
            if staged is not None:
                installed = assets.safe_path(workspace, name)
                if not assets.matches(installed, row):
                    dest = staged / str(completed)
                    pending[name] = dest
            with db.blobopen("assets", "content", entries[name], readonly=True) as blob, (
                dest.open("xb") if dest is not None else nullcontext()
            ) as output:
                transfer_content(blob, output, row)
            note(progress, "Verifying asset pack", name, completed, len(files))
    return identity, pending


def verify_pack(source: Path, workspace: Path, *, catalog=None, progress=None) -> str:
    try:
        return read_pack(source, workspace, catalog, progress)[0]
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot read the Stage Builder asset pack: {exc}") from exc


def import_pack(source: Path, workspace: Path, *, catalog=None, progress=None) -> str:
    """Verify all data before publishing any file. Leave the separate retail ISO alone."""
    with tempfile.TemporaryDirectory(dir=workspace, prefix=".asset-import-") as temporary:
        staged = Path(temporary)
        try:
            identity, pending = read_pack(source, workspace, catalog, progress, staged)
        except sqlite3.Error as exc:
            raise ValueError(f"Cannot read the Stage Builder asset pack: {exc}") from exc
        installed = []
        try:
            for completed, (name, resource) in enumerate(pending.items(), 1):
                target = assets.safe_path(workspace, name)
                target.parent.mkdir(parents=True, exist_ok=True)
                backup = None
                if target.exists():
                    # Keep the original until every checked replacement is published.
                    backup = resource.with_suffix(".previous")
                    shutil.copy2(target, backup)
                published = resource.stat()
                os.replace(resource, target)
                installed.append((name, backup, published))
                note(progress, "Installing verified assets", name, completed, len(pending))
        except BaseException:
            for name, backup, published in reversed(installed):
                target = assets.safe_path(workspace, name)
                if target.exists() and os.path.samestat(target.stat(), published):
                    if backup is None:
                        target.unlink()
                    else:
                        os.replace(backup, target)
            raise
    return identity


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["export", "verify", "import"])
    p.add_argument("pack", type=Path)
    p.add_argument("--workspace", type=Path, default=Path(__file__).resolve().parents[1])
    p.add_argument("--catalog", type=Path)
    args = p.parse_args()
    if args.action == "export":
        print(export_pack(args.workspace, args.pack, catalog=args.catalog))
    else:
        action = verify_pack if args.action == "verify" else import_pack
        print(action(args.pack, args.workspace, catalog=args.catalog))
