#!/usr/bin/env -S uv run python
"""Generate import manifests for custom stages we want to rebuild as components."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any


IMPORT_MANIFEST_SCHEMA = "melee.stage_builder.import_manifest/v1"

HYRULE64_COMPONENTS = [
    {
        "id": "akaneia_hyrule64/main_span",
        "name": "Hyrule 64 Main Span",
        "kind": "gameplay",
        "role": "main_floor",
        "editorType": "hyrule64_main_span",
        "collision": "solid floor with ledges",
        "visual": "semantic primitive using Rainbow Cruise floor texture",
    },
    {
        "id": "akaneia_hyrule64/left_tower",
        "name": "Hyrule 64 Left Tower",
        "kind": "gameplay",
        "role": "wall_floor",
        "editorType": "hyrule64_left_tower",
        "collision": "solid support with ledge-enabled top",
        "visual": "semantic primitive using Battlefield platform texture",
    },
    {
        "id": "akaneia_hyrule64/right_tower",
        "name": "Hyrule 64 Right Tower",
        "kind": "gameplay",
        "role": "wall_floor",
        "editorType": "hyrule64_right_tower",
        "collision": "solid support with ledge-enabled top",
        "visual": "semantic primitive using Battlefield platform texture",
    },
    {
        "id": "akaneia_hyrule64/center_platform",
        "name": "Hyrule 64 Center Platform",
        "kind": "gameplay",
        "role": "drop_through_platform",
        "editorType": "hyrule64_center_platform",
        "collision": "drop-through floor line",
        "visual": "semantic primitive using Yoshi's Story platform texture",
    },
    {
        "id": "akaneia_hyrule64/roof",
        "name": "Hyrule 64 Roof",
        "kind": "gameplay",
        "role": "solid_platform",
        "editorType": "hyrule64_roof",
        "collision": "solid floor line",
        "visual": "semantic primitive using Fountain platform texture",
    },
    {
        "id": "akaneia_hyrule64/background_keep",
        "name": "Hyrule 64 Background Keep",
        "kind": "decorative",
        "role": "background_prop",
        "editorType": "hyrule64_background_keep",
        "collision": "disabled",
        "visual": "semantic primitive silhouette",
    },
]


def file_sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_head(path: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except Exception:
        return None
    return result.stdout.strip() or None


def read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise RuntimeError(f"{path} must contain a JSON object")
    return data


def raw_asset_payload(raw_dat: Path | None, expected_name: str) -> dict[str, Any]:
    if raw_dat is None:
        return {
            "required": [expected_name],
            "availableInRepo": False,
            "nextStep": (
                f"When a user-provided ISO or DAT is available, extract {expected_name} "
                "into .runtime/research and rerun this tool with --raw-dat."
            ),
        }

    resolved = raw_dat.expanduser().resolve()
    if not resolved.is_file():
        raise RuntimeError(f"--raw-dat does not exist: {resolved}")
    return {
        "required": [expected_name],
        "availableInRepo": False,
        "providedRawDat": {
            "path": str(resolved),
            "size": resolved.stat().st_size,
            "sha1": file_sha1(resolved),
        },
    }


def build_manifest(
    *,
    akaneia_stage: Path,
    akaneia_root: Path | None = None,
    twentyxx_root: Path | None = None,
    raw_dat: Path | None = None,
) -> dict[str, Any]:
    descriptor = read_json(akaneia_stage)
    stage_name = str(descriptor.get("name") or "Custom Stage")
    file_name = str(descriptor.get("fileName") or "")
    expected_dat = Path(file_name).name or "stage.dat"
    akaneia_repo = akaneia_root or akaneia_stage.parent.parent.parent

    sources: list[dict[str, Any]] = [
        {
            "project": "Akaneia Build",
            "repository": "https://github.com/akaneia/akaneia-build",
            "commit": git_head(akaneia_repo),
            "files": [
                str(akaneia_stage.relative_to(akaneia_repo))
                if akaneia_stage.resolve().is_relative_to(akaneia_repo.resolve())
                else str(akaneia_stage),
                "data/sss.json",
                "akaneia.mexproj",
            ],
            "stageDescriptor": {
                "stageId": int(akaneia_stage.stem) if akaneia_stage.stem.isdigit() else akaneia_stage.stem,
                "name": stage_name,
                "fileName": file_name,
                "soundBank": descriptor.get("soundBank"),
                "movingCollisionCount": descriptor.get("movingCollisionCount"),
            },
        }
    ]

    if twentyxx_root is not None:
        sources.append(
            {
                "project": "20XX Hack Pack",
                "repository": "https://github.com/DRGN-DRC/20XX-HACK-PACK",
                "commit": git_head(twentyxx_root),
                "files": [
                    "20XXHP Costume List.xls",
                    "20XXHP 5.0 Code Library/Stages.txt",
                    "Changelog.txt",
                ],
                "notes": [
                    "20XXHP documents Hyrule Castle 64 as one of its custom-stage additions.",
                    "The public repo contains code/library notes and patch tooling, not standalone imported stage DAT assets.",
                ],
            }
        )

    return {
        "schema": IMPORT_MANIFEST_SCHEMA,
        "name": stage_name,
        "status": "raw_dat_attached" if raw_dat else "semantic_rebuild_without_raw_dat",
        "summary": (
            f"Public Akaneia metadata identifies {stage_name} as {akaneia_stage.name} "
            f"with fileName {file_name}. This manifest records available metadata "
            "and the editor-component decomposition used by the semantic rebuild fixture."
        ),
        "sources": sources,
        "rawAssets": raw_asset_payload(raw_dat, expected_dat),
        "components": HYRULE64_COMPONENTS if stage_name == "Hyrule Castle 64" else [],
        "unsupportedOrUnverified": [
            f"Original {expected_dat} JOBJ tree",
            "Original texture/material set",
            "Original collision vertex coordinates",
            "Original camera and blast-zone values",
            "Any stage-specific callbacks beyond descriptor metadata",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--akaneia-stage", type=Path, required=True)
    parser.add_argument("--akaneia-root", type=Path)
    parser.add_argument("--twentyxx-root", type=Path)
    parser.add_argument("--raw-dat", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    manifest = build_manifest(
        akaneia_stage=args.akaneia_stage,
        akaneia_root=args.akaneia_root,
        twentyxx_root=args.twentyxx_root,
        raw_dat=args.raw_dat,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, sort_keys=False) + "\n")
    print(json.dumps({"output": str(args.output), "name": manifest["name"], "status": manifest["status"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

