#!/usr/bin/env -S uv run python
"""Run the static Nintendont compatibility checks for a generated ISO."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    from tools import build_decomp_iso
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import build_decomp_iso  # type: ignore


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Verify the Melee title hook, fixed GameCube image size, DOL/FST layout, "
            "and FST payload bounds expected by Nintendont."
        )
    )
    parser.add_argument("--iso", type=Path, required=True, help="Generated ISO to inspect.")
    parser.add_argument(
        "--base-iso",
        type=Path,
        help="Optional source ISO whose exact byte size the output must preserve.",
    )
    parser.add_argument(
        "--allow-pruned-filename",
        action="append",
        default=[],
        help=(
            "Retail payload whose zero-length output entry is intentional. "
            "Repeat this option for multiple files."
        ),
    )
    parser.add_argument("--json", action="store_true", help="Print the full JSON report.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    iso = args.iso.expanduser().resolve()
    if not iso.is_file():
        raise SystemExit(f"ISO does not exist: {iso}")
    expected_size = None
    base_iso = None
    if args.base_iso is not None:
        base_iso = args.base_iso.expanduser().resolve()
        if not base_iso.is_file():
            raise SystemExit(f"Base ISO does not exist: {base_iso}")
        expected_size = base_iso.stat().st_size

    try:
        report = build_decomp_iso.nintendont_compatibility_report(
            iso,
            expected_image_size=expected_size,
        )
        retail_integrity = (
            build_decomp_iso.retail_payload_integrity_report(
                base_iso,
                iso,
                allowed_pruned_filenames=args.allow_pruned_filename,
            )
            if base_iso is not None
            else None
        )
    except RuntimeError as error:
        raise SystemExit(str(error)) from error

    if args.json:
        print(
            json.dumps(
                {
                    "nintendont_compatibility": report,
                    "retail_payload_integrity": retail_integrity,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"ISO: {iso}")
        print(f"Disc: {report['game_id']} / {report['disc_title']}")
        print(f"Size: 0x{int(report['image_size']):X}")
        for check in report["checks"]:
            status = "PASS" if check["ok"] else "FAIL"
            print(f"{status} {check['id']}: {check['detail']}")
        print("Nintendont compatibility: " + ("PASS" if report["compatible"] else "FAIL"))
        if retail_integrity is not None:
            for relocation in retail_integrity["relocations"]:
                status = "PASS" if relocation["content_matches"] else "FAIL"
                print(
                    f"{status} relocated {relocation['name']}: "
                    f"0x{relocation['base_offset']:X} -> 0x{relocation['output_offset']:X}"
                )
            print(
                "Retail payload integrity: "
                + ("PASS" if retail_integrity["compatible"] else "FAIL")
            )
    return 0 if report["compatible"] and (
        retail_integrity is None or retail_integrity["compatible"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
