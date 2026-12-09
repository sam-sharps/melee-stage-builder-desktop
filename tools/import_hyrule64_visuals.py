#!/usr/bin/env -S uv run python
"""Generate a model-backed Hyrule Castle 64 visual inventory asset."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = ROOT / "stage-editor"
sys.path.insert(0, str(STAGE_EDITOR))

from hyrule64_visuals import decode_hyrule64_visual_inventory  # noqa: E402


DEFAULT_DAT = STAGE_EDITOR / "components/assets/akaneia_hyrule64/GrOHy.dat"
DEFAULT_OUTPUT = STAGE_EDITOR / "components/assets/akaneia_hyrule64_visuals.json"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Decode Akaneia Hyrule Castle 64 visual groups into JSON.",
    )
    parser.add_argument("--dat", type=Path, default=DEFAULT_DAT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    dat_path = args.dat.expanduser().resolve()
    if not dat_path.is_file():
        parser.error(f"source DAT does not exist: {dat_path}")

    output_path = args.output.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = decode_hyrule64_visual_inventory(dat_path)
    output_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"ok": True, "output": str(output_path), "groups": len(payload["visual_groups"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
