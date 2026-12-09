#!/usr/bin/env -S uv run python
"""Prepare private Melee assets required by ISO-backed project tests."""

from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

try:
    from . import build_decomp_dol, build_stage_iso
except ImportError:  # pragma: no cover - script execution path
    import build_decomp_dol  # type: ignore
    import build_stage_iso  # type: ignore


RAW_DIR_RELATIVE_PATH = Path(".runtime/stage-builder/raw")
PRIVATE_ASSETS_SKIP_REASON = (
    "private Melee raw DAT assets are unavailable; run "
    "./tools/prepare_private_assets.py (and unset MELEE_STAGE_BUILDER_RAW_DIR "
    "if it points elsewhere)"
)
MISSING_DECOMP_SOURCE_MESSAGE = (
    "melee-decomp source is missing; restore a complete clone or source snapshot "
    "of this repository. The Melee source is included in the checkout."
)


@dataclass(frozen=True)
class PrivateAssetsResult:
    base_iso: Path
    base_dol: Path
    base_dol_status: str
    raw_dir: Path
    raw_asset_count: int
    raw_assets_changed: tuple[str, ...]
    raw_assets_unchanged: tuple[str, ...]
    dry_run: bool


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def active_raw_dir(
    root: Path,
    *,
    environ: Mapping[str, str] | None = None,
) -> Path:
    environment = os.environ if environ is None else environ
    override = environment.get("MELEE_STAGE_BUILDER_RAW_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return root.expanduser().resolve() / RAW_DIR_RELATIVE_PATH


def raw_assets_available(
    root: Path,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    raw_dir = active_raw_dir(root, environ=environ)
    return all(
        (raw_dir / filename).is_file()
        for filename in build_stage_iso.REQUIRED_RAW_FILES
    )


def planned_raw_asset_changes(
    base_iso: Path,
    raw_dir: Path,
    *,
    refresh: bool,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    entries = [
        (filename, *build_stage_iso.find_file_in_iso(base_iso, filename))
        for filename in build_stage_iso.REQUIRED_RAW_FILES
    ]
    changed: list[str] = []
    unchanged: list[str] = []
    with base_iso.open("rb") as handle:
        for filename, file_offset, file_size in entries:
            output_path = raw_dir / filename
            matches = False
            if not refresh and output_path.is_file():
                if output_path.stat().st_size == file_size:
                    handle.seek(file_offset)
                    expected = handle.read(file_size)
                    if len(expected) != file_size:
                        raise RuntimeError(
                            f"Could not read complete {filename} from {base_iso}"
                        )
                    matches = output_path.read_bytes() == expected
            if matches:
                unchanged.append(filename)
            else:
                changed.append(filename)
    return tuple(changed), tuple(unchanged)


def prepare_private_assets(
    root: Path,
    *,
    base_iso_arg: Path | None,
    refresh_raw: bool,
    dry_run: bool,
    environ: Mapping[str, str] | None = None,
) -> PrivateAssetsResult:
    root = root.expanduser().resolve()
    decomp_root = root / "melee-decomp"
    if not (decomp_root / "configure.py").is_file():
        raise RuntimeError(MISSING_DECOMP_SOURCE_MESSAGE)
    raw_dir = active_raw_dir(root, environ=environ)

    base_iso = build_decomp_dol.resolve_base_iso(
        root,
        base_iso_arg,
        environ=environ,
    )
    # Resolution alone only proves that an explicit/environment path exists.
    # Validate the disc identity and the exact embedded retail DOL before using
    # the image as the source for any private artifact.
    build_decomp_dol.read_base_dol_from_iso(base_iso)
    base_dol = build_decomp_dol.ensure_base_dol(
        root,
        decomp_root,
        base_iso_arg=base_iso,
        dry_run=dry_run,
        environ=environ,
    )

    if dry_run:
        changed, unchanged = planned_raw_asset_changes(
            base_iso,
            raw_dir,
            refresh=refresh_raw,
        )
    else:
        extracted = build_stage_iso.ensure_raw_assets(
            base_iso,
            raw_dir,
            refresh=refresh_raw,
        )
        changed = tuple(extracted)
        unchanged = tuple(
            filename
            for filename in build_stage_iso.REQUIRED_RAW_FILES
            if filename not in changed
        )

    return PrivateAssetsResult(
        base_iso=base_iso,
        base_dol=base_dol.path,
        base_dol_status=base_dol.status,
        raw_dir=raw_dir,
        raw_asset_count=len(build_stage_iso.REQUIRED_RAW_FILES),
        raw_assets_changed=changed,
        raw_assets_unchanged=unchanged,
        dry_run=dry_run,
    )


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Validate a clean Melee Rev 2 ISO, ensure melee-decomp's verified "
            "original DOL, and extract the private raw DAT test assets."
        )
    )
    parser.add_argument(
        "--base-iso",
        type=Path,
        help=(
            "Clean Melee Rev 2 ISO. Defaults to MELEE_STAGE_BUILDER_ISO, "
            "MELEE_BASE_ISO, or an ISO under ./iso/."
        ),
    )
    parser.add_argument(
        "--refresh-raw",
        action="store_true",
        help="Re-extract every required raw DAT asset even when it already exists.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the ISO and planned assets without writing any files.",
    )
    return parser.parse_args(argv)


def print_result(result: PrivateAssetsResult) -> None:
    print(f"Base ISO verified: {result.base_iso}")
    if result.base_dol_status == "existing":
        print(f"Base DOL verified: {result.base_dol}")
    elif result.base_dol_status == "planned":
        print(f"Base DOL would be extracted: {result.base_dol}")
    else:
        print(f"Base DOL extracted: {result.base_dol}")

    changed_count = len(result.raw_assets_changed)
    unchanged_count = len(result.raw_assets_unchanged)
    if result.dry_run:
        print(
            f"Raw assets plan: {changed_count} extract/refresh, "
            f"{unchanged_count} keep at {result.raw_dir}"
        )
    else:
        print(
            f"Raw assets ready: {result.raw_asset_count} at {result.raw_dir} "
            f"({changed_count} extracted/refreshed)"
        )


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = prepare_private_assets(
            repo_root(),
            base_iso_arg=args.base_iso,
            refresh_raw=args.refresh_raw,
            dry_run=args.dry_run,
        )
    except (OSError, RuntimeError) as error:
        raise SystemExit(str(error)) from error
    print_result(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
