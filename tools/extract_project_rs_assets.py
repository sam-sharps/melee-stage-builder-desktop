#!/usr/bin/env -S uv run python
"""Restore pinned project//RS assets from the official locally patched source ISO.

Does not distribute, build or patch the source game. Catalog PNGs are reviewed
source-preview captures and are retained separately from disc payloads.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

try:
    from tools.extract_gamecube_iso_file import read_fst
except ImportError:  # direct script execution
    from extract_gamecube_iso_file import read_fst

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "stage-editor/external-stages/catalog.json"
SOURCE_ISO_SHA1 = "353274c59286eb0a767517b5be5a1d86e742b8e4"


def extract_assets(iso: Path) -> list[dict[str, object]]:
    with iso.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha1").hexdigest()
        if digest != SOURCE_ISO_SHA1:
            raise ValueError(f"Not the pinned project//RS Public Beta 1.0 image: {digest}")
        entries = [entry for entry in read_fst(handle) if not entry.is_dir]
        catalog = json.loads(CATALOG.read_text())
        files = {
            file["source_path"]: file
            for stage in catalog["stages"]
            if stage["source"] == "project_rs_1_0"
            for file in stage["files"]
        }
        prepared = []
        for relative, file in files.items():
            output = CATALOG.parent / relative
            matches = [entry for entry in entries if Path(entry.path).name == output.name]
            if len(matches) != 1:
                raise ValueError(f"Expected one exact source filename for {relative}")
            entry = matches[0]
            handle.seek(entry.file_offset)
            payload = handle.read(entry.size)
            actual = {
                "expected_size": len(payload),
                "expected_sha1": hashlib.sha1(payload).hexdigest(),
                "expected_md5": hashlib.md5(payload).hexdigest(),
            }
            if any(actual[key] != file[key] for key in actual):
                raise ValueError(f"Source payload fingerprint mismatch: {entry.path}")
            prepared.append((output, payload, entry.path, actual))
    # Check every payload before replacing any destination.
    for output, payload, _, _ in prepared:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(payload)
    return [
        {"source": source, "output": str(output.relative_to(ROOT)), **fingerprints}
        for output, _, source, fingerprints in prepared
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps({"iso_sha1": SOURCE_ISO_SHA1, "files": extract_assets(args.iso)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
