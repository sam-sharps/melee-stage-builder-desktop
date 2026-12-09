#!/usr/bin/env -S uv run python
"""Safely prune transient local runtime artifacts.

The repo keeps durable proof fixtures under .runtime/artifacts. This tool
therefore defaults to a dry run and only considers known transient directories.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path


TRANSIENT_TARGETS = {
    "scenario-runs": (".runtime/artifacts/scenario-runs",),
    "generated-scenarios": (".runtime/scenarios",),
    "stage-editor-output": ("stage-editor/output",),
}
ARTIFACTS_DIR = ".runtime/artifacts"


@dataclass(frozen=True)
class CleanupCandidate:
    path: Path
    target: str
    kind: str
    bytes: int
    mtime: float

    def to_json(self, root: Path) -> dict[str, object]:
        return {
            "path": str(self.path.relative_to(root)),
            "target": self.target,
            "kind": self.kind,
            "bytes": self.bytes,
            "mtime": self.mtime,
        }


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def path_size(path: Path) -> int:
    if path.is_symlink():
        try:
            return path.lstat().st_size
        except FileNotFoundError:
            return 0
    if path.is_file():
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0
    total = 0
    for child in path.rglob("*"):
        if child.is_symlink():
            try:
                total += child.lstat().st_size
            except FileNotFoundError:
                pass
        elif child.is_file():
            try:
                total += child.stat().st_size
            except FileNotFoundError:
                pass
    return total


def path_mtime(path: Path) -> float | None:
    try:
        return path.lstat().st_mtime if path.is_symlink() else path.stat().st_mtime
    except FileNotFoundError:
        return None


def is_stale(path: Path, *, cutoff: float) -> bool:
    mtime = path_mtime(path)
    return mtime is not None and mtime < cutoff


def cleanup_roots(root: Path, targets: set[str]) -> list[tuple[str, Path]]:
    selected = []
    for target in sorted(targets):
        for relative in TRANSIENT_TARGETS[target]:
            selected.append((target, root / relative))
    return selected


def path_is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def cleanup_root_is_safe(path: Path, root: Path) -> bool:
    root_resolved = root.resolve()
    try:
        return path_is_relative_to(path.resolve(), root_resolved)
    except FileNotFoundError:
        return False


def candidate_delete_is_safe(path: Path, root: Path) -> bool:
    root_resolved = root.resolve()
    try:
        parent_resolved = path.parent.resolve()
    except FileNotFoundError:
        return False
    if not path_is_relative_to(parent_resolved, root_resolved):
        return False
    if path.is_symlink():
        return True
    try:
        return path_is_relative_to(path.resolve(), root_resolved)
    except FileNotFoundError:
        return False


def discover_candidates(
    root: Path,
    *,
    targets: set[str],
    max_age_days: float,
    now: float | None = None,
) -> list[CleanupCandidate]:
    cutoff = (time.time() if now is None else now) - max_age_days * 24 * 60 * 60
    candidates: list[CleanupCandidate] = []
    for target, target_root in cleanup_roots(root, targets):
        if not target_root.exists():
            continue
        if not cleanup_root_is_safe(target_root, root):
            continue
        for child in sorted(target_root.iterdir()):
            if not is_stale(child, cutoff=cutoff):
                continue
            if child.is_symlink():
                kind = "symlink"
            else:
                kind = "dir" if child.is_dir() else "file"
            mtime = path_mtime(child)
            if mtime is None:
                continue
            candidates.append(
                CleanupCandidate(
                    path=child,
                    target=target,
                    kind=kind,
                    bytes=path_size(child),
                    mtime=mtime,
                )
            )
    return candidates


def delete_candidate(candidate: CleanupCandidate, *, root: Path | None = None) -> None:
    if root is not None and not candidate_delete_is_safe(candidate.path, root):
        raise RuntimeError(f"refusing to delete path outside cleanup root: {candidate.path}")
    if candidate.path.is_dir() and not candidate.path.is_symlink():
        try:
            shutil.rmtree(candidate.path)
        except FileNotFoundError:
            pass
    else:
        candidate.path.unlink(missing_ok=True)


def candidate_summary(
    candidates: list[CleanupCandidate],
    *,
    root: Path,
    top: int,
) -> dict[str, object]:
    by_target: dict[str, dict[str, object]] = {}
    for candidate in candidates:
        target = by_target.setdefault(candidate.target, {"count": 0, "bytes": 0})
        target["count"] = int(target["count"]) + 1
        target["bytes"] = int(target["bytes"]) + candidate.bytes
    largest = sorted(candidates, key=lambda candidate: candidate.bytes, reverse=True)[:top]
    mtimes = [candidate.mtime for candidate in candidates]
    return {
        "by_target": by_target,
        "largest_candidates": [candidate.to_json(root) for candidate in largest],
        "oldest_mtime": min(mtimes) if mtimes else None,
        "newest_mtime": max(mtimes) if mtimes else None,
    }


def artifact_category(path: Path) -> str:
    if path.is_symlink():
        return "symlink"
    suffix = path.suffix.lower().lstrip(".")
    return suffix or "no-extension"


def runtime_artifact_report(root: Path, *, top: int = 20) -> dict[str, object]:
    artifact_root = root / ARTIFACTS_DIR
    if not artifact_root.exists():
        return {
            "schema": "melee.runtime_artifacts_report/v1",
            "artifact_root": str(artifact_root),
            "exists": False,
            "total_bytes": 0,
            "file_count": 0,
            "by_extension": {},
            "top_files": [],
            "top_directories": [],
            "oldest_mtime": None,
            "newest_mtime": None,
        }
    if not cleanup_root_is_safe(artifact_root, root):
        raise RuntimeError(f"artifact root resolves outside repository: {artifact_root}")

    files: list[dict[str, object]] = []
    by_extension: dict[str, dict[str, object]] = {}
    by_directory: dict[str, dict[str, object]] = {}
    for path in sorted(artifact_root.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        if not (path.is_file() or path.is_symlink()):
            continue
        size = path_size(path)
        try:
            mtime = path.lstat().st_mtime if path.is_symlink() else path.stat().st_mtime
        except FileNotFoundError:
            continue
        relative = path.relative_to(root)
        category = artifact_category(path)
        files.append(
            {
                "path": str(relative),
                "bytes": size,
                "mtime": mtime,
                "extension": category,
            }
        )
        extension_summary = by_extension.setdefault(category, {"count": 0, "bytes": 0})
        extension_summary["count"] = int(extension_summary["count"]) + 1
        extension_summary["bytes"] = int(extension_summary["bytes"]) + size

        artifact_relative = path.relative_to(artifact_root)
        first_part = artifact_relative.parts[0] if artifact_relative.parts else "."
        directory_key = "." if len(artifact_relative.parts) == 1 else first_part
        directory_summary = by_directory.setdefault(directory_key, {"file_count": 0, "bytes": 0})
        directory_summary["file_count"] = int(directory_summary["file_count"]) + 1
        directory_summary["bytes"] = int(directory_summary["bytes"]) + size

    top_files = sorted(files, key=lambda item: int(item["bytes"]), reverse=True)[:top]
    top_directories = [
        {"path": f"{ARTIFACTS_DIR}/{name}" if name != "." else ARTIFACTS_DIR, **summary}
        for name, summary in by_directory.items()
    ]
    top_directories.sort(key=lambda item: int(item["bytes"]), reverse=True)
    mtimes = [float(item["mtime"]) for item in files]
    return {
        "schema": "melee.runtime_artifacts_report/v1",
        "artifact_root": str(artifact_root),
        "exists": True,
        "total_bytes": sum(int(item["bytes"]) for item in files),
        "file_count": len(files),
        "by_extension": by_extension,
        "top_files": top_files,
        "top_directories": top_directories[:top],
        "oldest_mtime": min(mtimes) if mtimes else None,
        "newest_mtime": max(mtimes) if mtimes else None,
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Dry-run cleanup for known transient runtime outputs. Use --apply "
            "to delete listed candidates."
        )
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=repo_root(),
        help="Repository root. Defaults to this tool's checkout.",
    )
    parser.add_argument(
        "--target",
        choices=sorted(TRANSIENT_TARGETS),
        action="append",
        help="Transient target to inspect. Repeatable. Defaults to all targets.",
    )
    parser.add_argument(
        "--max-age-days",
        type=float,
        default=14.0,
        help="Only list entries older than this many days. Default: 14.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete candidates. Without this flag the command is read-only.",
    )
    parser.add_argument(
        "--report-large-artifacts",
        action="store_true",
        help="Read-only report of durable .runtime/artifacts disk usage.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=20,
        help="Number of largest entries to show in reports. Default: 20.",
    )
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.max_age_days < 0:
        raise SystemExit("--max-age-days must be non-negative")
    if args.top < 1:
        raise SystemExit("--top must be positive")
    root = args.root.resolve()
    if args.report_large_artifacts:
        if args.apply:
            raise SystemExit("--report-large-artifacts cannot be combined with --apply")
        payload = runtime_artifact_report(root, top=args.top)
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            print(
                f"Runtime artifacts: {payload['file_count']} files, "
                f"{payload['total_bytes']} bytes"
            )
            print("By extension:")
            for extension, summary in sorted(
                payload["by_extension"].items(),
                key=lambda item: int(item[1]["bytes"]),
                reverse=True,
            ):
                print(f"{extension}\t{summary['count']}\t{summary['bytes']}")
            print("Largest files:")
            for item in payload["top_files"]:
                print(f"{item['bytes']}\t{item['path']}")
        return 0

    targets = set(args.target or TRANSIENT_TARGETS)
    candidates = discover_candidates(root, targets=targets, max_age_days=args.max_age_days)
    total_bytes = sum(candidate.bytes for candidate in candidates)

    if args.apply:
        for candidate in candidates:
            delete_candidate(candidate, root=root)

    payload = {
        "applied": bool(args.apply),
        "candidate_count": len(candidates),
        "bytes": total_bytes,
        "targets": sorted(targets),
        "candidates": [candidate.to_json(root) for candidate in candidates],
        **candidate_summary(candidates, root=root, top=args.top),
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        verb = "Deleted" if args.apply else "Would delete"
        print(f"{verb} {len(candidates)} entries, {total_bytes} bytes")
        for candidate in sorted(candidates, key=lambda item: item.bytes, reverse=True)[: args.top]:
            print(f"{candidate.target}\t{candidate.kind}\t{candidate.bytes}\t{candidate.path.relative_to(root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
