#!/usr/bin/env -S uv run python
"""Check Python source syntax without importing modules or writing bytecode."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def check_file(path: Path) -> str | None:
    try:
        source = path.read_text()
        compile(source, str(path), "exec")
    except SyntaxError as exc:
        return f"{path}:{exc.lineno}: {exc.msg}"
    except OSError as exc:
        return f"{path}: {exc}"
    return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", help="Python source files to parse.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    errors = [error for raw_path in args.paths if (error := check_file(Path(raw_path)))]
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
