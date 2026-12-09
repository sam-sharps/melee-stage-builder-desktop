#!/usr/bin/env -S uv run python
"""List, manually import, and verify pinned asset inputs. Never downloads or runs recipes."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
HASH_LENGTHS = {"sha256": 64, "sha1": 40, "md5": 32}


def safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if (not value or path.is_absolute() or "\\" in value or ":" in value
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError(f"Unsafe relative path: {value!r}")
    return path


def load_catalog(directory: Path) -> dict[str, dict]:
    result = {}
    paths = set()
    for path in sorted(directory.glob("*.json")):
        source = json.loads(path.read_text())
        sid = source.get("id")
        if source.get("schema") != "melee.asset-source/v1":
            raise ValueError(f"Unsupported source schema: {path.name}")
        if not isinstance(sid, str) or not re.fullmatch(r"[a-z0-9_]+", sid):
            raise ValueError(f"Invalid source ID: {sid!r}")
        if sid in result or path.stem != sid:
            raise ValueError(f"Duplicate or mismatched source ID: {sid}")
        input_ids = set()
        for item in source["inputs"]:
            iid = item["id"]
            if not re.fullmatch(r"[a-z0-9_]+", iid) or iid in input_ids:
                raise ValueError(f"Invalid or duplicate input ID: {sid}:{iid}")
            input_ids.add(iid)
            rel = safe_relative(item["vault_path"])
            if rel.parts[0] != "sources" or len(rel.parts) < 3:
                raise ValueError(f"Input outside source directory: {rel}")
            if str(rel) in paths:
                raise ValueError(f"Duplicate vault path: {rel}")
            paths.add(str(rel))
            hashes = item.get("hashes", {})
            if "sha256" not in hashes:
                raise ValueError(f"SHA256 required: {sid}:{iid}")
            for algorithm, digest in hashes.items():
                if algorithm not in HASH_LENGTHS or not re.fullmatch(
                    rf"[0-9a-f]{{{HASH_LENGTHS[algorithm]}}}", digest
                ):
                    raise ValueError(f"Invalid {algorithm} hash: {sid}:{iid}")
            size = item.get("size")
            if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                raise ValueError(f"Byte size required: {sid}:{iid}")
        result[sid] = source
    if not result:
        raise ValueError(f"No catalog entries in {directory}")
    for source in result.values():
        unknown = set(source.get("dependencies", [])) - result.keys()
        if unknown:
            raise ValueError(f"Unknown source dependencies: {sorted(unknown)}")
    return result


def check_file(path: Path, item: dict) -> str | None:
    if not path.exists():
        return "missing"
    if path.is_symlink() or not path.is_file():
        return "not a regular file"
    if path.stat().st_size != item["size"]:
        return f"size mismatch (expected {item['size']}, found {path.stat().st_size})"
    hashes = {name: hashlib.new(name) for name in item["hashes"]}
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            for digest in hashes.values():
                digest.update(chunk)
    for name, expected in item["hashes"].items():
        if hashes[name].hexdigest() != expected:
            return f"{name} mismatch"
    return None


def vault_target(vault: Path, relative: str) -> Path:
    # Reject symlinked parents, including dangling symlinks. Inputs cannot escape
    # the chosen vault through either catalog traversal or pre-existing links.
    if vault.is_symlink():
        raise ValueError(f"Symlinked vault: {vault}")
    # Resolve platform aliases above the selected vault (for example macOS /var).
    base = vault.resolve()
    target = base.joinpath(*safe_relative(relative).parts)
    for part in (target, *target.parents):
        if part.is_symlink():
            raise ValueError(f"Symlinked vault path: {part}")
        if part == base:
            break
    return target


def import_file(vault: Path, input_file: Path, item: dict) -> Path:
    target = vault_target(vault, item["vault_path"])
    problem = check_file(input_file, item)
    if problem:
        raise ValueError(f"Input rejected: {problem}")
    if target.exists():
        problem = check_file(target, item)
        if problem:
            raise ValueError(f"Existing vault file preserved: {problem}")
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".import-", delete=False) as handle:
            temp = Path(handle.name)
            with input_file.open("rb") as source:
                shutil.copyfileobj(source, handle, length=1024 * 1024)
            handle.flush()
            os.fsync(handle.fileno())
        # Verify the copied bytes as well: the input might have changed during copy.
        problem = check_file(temp, item)
        if problem:
            raise ValueError(f"Copied input rejected: {problem}")
        vault_target(vault, item["vault_path"])
        try:
            os.link(temp, target)  # Atomic create, never overwrites an existing input.
        except FileExistsError:
            problem = check_file(target, item)
            if problem:
                raise ValueError(f"Existing vault file preserved: {problem}")
        return target
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def selected_sources(catalog: dict, requested: list[str] | None) -> list[dict]:
    ids = requested or sorted(catalog)
    unknown = set(ids) - catalog.keys()
    if unknown:
        raise ValueError(f"Unknown source: {', '.join(sorted(unknown))}")
    return [catalog[sid] for sid in ids]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "catalog")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list", help="List source IDs and original input requirements")
    listing.add_argument("--source", action="append")
    verify = commands.add_parser("verify", help="Verify all required originals, or selected sources")
    verify.add_argument("--vault", type=Path, required=True)
    verify.add_argument("--source", action="append")
    verify.add_argument("--include-optional", action="store_true")
    imp = commands.add_parser("import", help="Verify and copy one manually acquired input")
    imp.add_argument("--vault", type=Path, required=True)
    imp.add_argument("--source", required=True)
    imp.add_argument("--input", required=True)
    imp.add_argument("--file", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        catalog = load_catalog(args.catalog)
        if args.command == "import":
            source = selected_sources(catalog, [args.source])[0]
            items = [item for item in source["inputs"] if item["id"] == args.input]
            if not items:
                raise ValueError(f"Unknown input: {args.source}:{args.input}")
            print(import_file(args.vault, args.file, items[0]))
            return 0
        failed = 0
        for source in selected_sources(catalog, args.source):
            if args.command == "list":
                print(f"{source['id']}: {source['title']} ({source['version']})")
            for item in source["inputs"]:
                if args.command == "list":
                    required = "required" if item.get("required", True) else "optional"
                    print(f"  {item['id']} [{required}] {item['size']} bytes -> {item['vault_path']}")
                elif item.get("required", True) or args.include_optional:
                    path = vault_target(args.vault, item["vault_path"])
                    problem = check_file(path, item)
                    failed += bool(problem)
                    print(f"{source['id']}:{item['id']}: {problem or 'verified'}")
        return 1 if failed else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
