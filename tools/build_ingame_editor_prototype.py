#!/usr/bin/env -S uv run python
"""Build the editor prototype through the server pipeline, in an isolated folder."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT_DIR = ROOT / ".runtime/artifacts/in-game-editor-prototype"
FIXTURE = ROOT / "tests/fixtures/stages/ingame_editor_full_catalog.json"
STAGE_SLUG = "ingame_editor_battlefield_all_components"

if str(ROOT / "stage-editor") not in sys.path:
    sys.path.insert(0, str(ROOT / "stage-editor"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server  # noqa: E402
import stage_builder  # noqa: E402
from stage_components import RUNTIME_EDITOR_DEFAULT_PALETTE_COMPONENT_IDS  # noqa: E402
from tools.stage_icon_renderer import render_stage_icon  # noqa: E402
from tools.ensure_meta_bundle_capacity import serialized_source_pack_build  # noqa: E402


@contextmanager
def isolated_server_paths(output_dir: Path):
    """Scope process-local server destinations; never start the HTTP server."""
    output_dir = output_dir.expanduser().resolve()
    protected = (ROOT / "stage-editor/stages", ROOT / "stage-editor/output")
    if ROOT.is_relative_to(output_dir) or any(output_dir.is_relative_to(path) for path in protected):
        raise ValueError("prototype output must be outside the user's stages and normal editor output")
    packages = output_dir / "meta-stage"
    iso = output_dir / "editor.iso"
    replacements = {
        "OUTPUT_DIR": output_dir,
        "STAGES_DIR": output_dir / "stages",
        "GENERATED_STAGE_ICONS_DIR": output_dir / "icons",
        "META_STAGE_OUTPUT_DIR": packages,
        "META_STAGE_BUNDLE": packages / "meta_stage_bundle.grcb",
        "META_STAGE_BUNDLE_SUMMARY": packages / "meta_stage_bundle.grcb.summary.json",
        "META_STAGE_BUILD_SUMMARY": packages / "meta_stage_build.summary.json",
        "META_STAGE_VISUAL_DAT_DIR": packages / "visual-archives",
        "META_STAGE_RUNTIME_ISO": iso,
        "META_STAGE_RUNTIME_OFFSETS": iso.with_suffix(".iso.offsets.json"),
        "META_STAGE_RUNTIME_MANIFEST": iso.with_suffix(".iso.manifest.json"),
        "META_STAGE_RUNTIME_PACKAGE_SUMMARY": iso.with_suffix(".iso.package-summary.json"),
    }
    previous = {name: getattr(server, name) for name in replacements}
    try:
        for name, value in replacements.items():
            setattr(server, name, value)
        yield output_dir
    finally:
        for name, value in previous.items():
            setattr(server, name, value)


@serialized_source_pack_build
def build_prototype(
    output_dir: Path, *, palette: str = "all", package_only: bool = False,
    native_base_snapshots: bool | None = None,
) -> dict:
    if palette not in {"all", "default"}:
        raise ValueError("palette must be 'all' or 'default'")
    with isolated_server_paths(output_dir) as output_dir:
        stage = json.loads(FIXTURE.read_text())
        stage["id"] = STAGE_SLUG
        stage["name"] = "Battlefield Editor"
        stage["runtimeEditor"]["nativeBaseSnapshots"] = (
            palette == "all" if native_base_snapshots is None else native_base_snapshots
        )
        stage["runtimeEditor"]["palette"] = (
            "all" if palette == "all" else list(RUNTIME_EDITOR_DEFAULT_PALETTE_COMPONENT_IDS)
        )
        icon_stage = deepcopy(stage)
        icon_stage["runtimeEditor"]["palette"] = []
        icon_path = output_dir / "icons" / f"{STAGE_SLUG}.png"
        render_stage_icon(stage_builder.normalize_stage_def(icon_stage), icon_path, force=True)
        stage["thumbnailPath"] = str(icon_path)
        stage_path = server.STAGES_DIR / f"{STAGE_SLUG}.json"
        server.write_json_atomic(stage_path, stage)
        payload = {
            "stages": [STAGE_SLUG], "launch_stage_slug": STAGE_SLUG,
            "options": {"boot_to_vs_css": True, "include_original_tournament_stages": False},
        }
        summary = server.build_meta_stage_bundle(payload)
        result = {
            "schema": "melee.ingame_editor_prototype_build/v1",
            "palette": palette,
            "native_base_snapshots": stage["runtimeEditor"]["nativeBaseSnapshots"],
            "stage_slug": STAGE_SLUG,
            "stage_json": str(stage_path),
            "source_fixture": str(FIXTURE),
            "bundle_file": summary["bundle_file"],
            "build_summary_file": summary["summary_file"],
            "iso": None,
            "offsets": None,
            "runtime_verified": False,
        }
        if not package_only:
            iso, offsets, _manifest = server.ensure_meta_stage_runtime_iso(
                payload, summary=summary,
                launch_stage=server.resolve_meta_stage_launch_stage(summary, payload),
            )
            result.update({
                "iso": str(iso), "offsets": str(offsets),
                "iso_manifest": str(server.META_STAGE_RUNTIME_MANIFEST),
                "iso_file": server.build_stage_iso.file_manifest(iso),
            })
        server.write_json_atomic(output_dir / "prototype.build.json", result)
        return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--palette", choices=("all", "default"), default="all")
    parser.add_argument("--native-base-snapshots", action=argparse.BooleanOptionalAction, default=None,
                        help="Include portable static native base snapshots for runtime validation.")
    parser.add_argument("--package-only", action="store_true", help="Compile the bundle without reading or building a DOL/ISO.")
    args = parser.parse_args(argv)
    result = build_prototype(
        args.output_dir, palette=args.palette, package_only=args.package_only,
        native_base_snapshots=args.native_base_snapshots,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
