#!/usr/bin/env -S uv run python
"""Verify directly executable Python scripts use the project uv shebang."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path


EXPECTED_SHEBANG = "#!/usr/bin/env -S uv run python"
EXCLUDED_DIRS = {
    ".git",
    ".runtime",
    ".venv",
    "__pycache__",
    "build",
    "build-agent",
    "build-local",
    "dolphin-emu",
    "melee-decomp",
}


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def has_execute_bit(path: Path) -> bool:
    mode = path.stat().st_mode
    return bool(mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))


def iter_executable_python_files(root: Path) -> list[Path]:
    paths: list[Path] = []
    for current_root, dirs, files in os.walk(root):
        dirs[:] = sorted(
            directory
            for directory in dirs
            if directory not in EXCLUDED_DIRS
        )
        current_path = Path(current_root)
        for filename in sorted(files):
            if not filename.endswith(".py"):
                continue
            path = current_path / filename
            if path.is_symlink():
                continue
            if has_execute_bit(path):
                paths.append(path)
    return sorted(paths)


def first_line(path: Path) -> str:
    with path.open("rb") as handle:
        return handle.readline().decode("utf-8", errors="replace").rstrip("\r\n")


def uv_shebang_errors(root: Path) -> list[str]:
    errors: list[str] = []
    for path in iter_executable_python_files(root):
        found = first_line(path)
        if found != EXPECTED_SHEBANG:
            relative = path.relative_to(root)
            errors.append(
                f"{relative}: expected first line {EXPECTED_SHEBANG!r}, found {found!r}"
            )
    return errors


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check executable Python files for the project uv shebang."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=repo_root(),
        help="Repository root to scan. Defaults to this script's repository.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    root = args.root.resolve()
    errors = uv_shebang_errors(root)
    if errors:
        print("Executable Python scripts must use the project uv shebang.", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
