#!/usr/bin/env -S uv run python
"""Build a stage JSON into a GRCS custom meta-stage package."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

try:
    from . import meta_stage_compiler
    from . import meta_stage_templates
except ImportError:  # pragma: no cover - script execution path
    import meta_stage_compiler  # type: ignore
    import meta_stage_templates  # type: ignore


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STAGE_JSON = (
    ROOT / "stage-editor/stages/meta_stage_test_suite/13_battlefield_original.json"
)
DEFAULT_OUTPUT = ROOT / ".runtime/artifacts/meta_stage_sandbox.grcs"
DEFAULT_MANIFEST_OUTPUT_DIR = ROOT / ".runtime/artifacts/meta-stages"
DEFAULT_STAGE_LIBRARY_DIR = ROOT / "stage-editor/stages"


def slug(value: object, fallback: str) -> str:
    raw = str(value or fallback).strip().lower()
    text = re.sub(r"[^a-z0-9_]+", "_", raw).strip("_")
    return text or fallback


def stage_path_parts(value: object) -> list[str]:
    normalized = str(value or "").strip().replace("\\", "/")
    if normalized.endswith(".json"):
        normalized = normalized[:-5]
    parts = [slug(part, "stage") for part in normalized.split("/") if part.strip()]
    return parts or ["stage"]


def stage_library_path(raw_slug: object, stage_root: Path) -> tuple[str, Path]:
    parts = stage_path_parts(raw_slug)
    normalized_slug = "/".join(parts)
    path = stage_root.expanduser().resolve().joinpath(*parts).with_suffix(".json")
    try:
        path.resolve().relative_to(stage_root.expanduser().resolve())
    except ValueError as exc:
        raise ValueError(f"saved stage slug escapes stage root: {raw_slug!r}") from exc
    return normalized_slug, path


def file_record(path: Path) -> dict[str, object]:
    data = path.read_bytes()
    return {
        "path": str(path),
        "size": len(data),
        "sha1": hashlib.sha1(data).hexdigest(),
    }


def clean_meta_stage_output_dir(output_dir: Path) -> list[Path]:
    """Remove files managed by multi-stage GRCS/GRCB builds."""

    if not output_dir.exists():
        return []

    removed: list[Path] = []
    managed_names = {
        "meta_stage_bundle.grcb",
        "meta_stage_bundle.grcb.summary.json",
        "meta_stage_build.summary.json",
    }
    for path in sorted(output_dir.iterdir()):
        if not path.is_file():
            continue
        if (
            path.name in managed_names
            or path.name.endswith(".grcs")
            or path.name.endswith(".grcs.summary.json")
        ):
            path.unlink()
            removed.append(path)
    return removed


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Compile a stage JSON into a GRCS meta-stage package."
    )
    parser.add_argument("stage_json", nargs="?", type=Path, help="Stage JSON to compile.")
    parser.add_argument("--manifest", type=Path, help="Build manifest selecting several meta-stages.")
    parser.add_argument(
        "--saved-stage",
        action="append",
        default=[],
        metavar="SLUG",
        help=(
            "Saved stage slug under --stage-root to include in a GRCB bundle. "
            "Repeat to preserve a custom package order."
        ),
    )
    parser.add_argument(
        "--all-saved-stages",
        action="store_true",
        help="Compile every saved stage JSON under --stage-root into one GRCB bundle.",
    )
    parser.add_argument(
        "--stage-root",
        type=Path,
        default=DEFAULT_STAGE_LIBRARY_DIR,
        help="Saved stage library root used by --saved-stage/--all-saved-stages.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help="Output .grcs package path for single-stage builds.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_MANIFEST_OUTPUT_DIR,
        help="Output directory for manifest builds.",
    )
    parser.add_argument(
        "--summary",
        type=Path,
        help="Optional output JSON summary path. Defaults to OUTPUT.summary.json.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print the build summary JSON to stdout.",
    )
    return parser.parse_args(argv)


def resolve_manifest_path(raw_path: object, manifest_root: Path) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("manifest stage entry path must be a non-empty string")
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        candidate = manifest_root / path
        path = candidate if candidate.exists() else ROOT / path
    return path.resolve()


def load_manifest_stage(
    entry: dict[str, object],
    *,
    manifest_root: Path,
) -> tuple[dict[str, object], dict[str, object], str]:
    template_id = entry.get("template")
    if isinstance(template_id, str) and template_id.strip():
        stage_data = meta_stage_templates.stage_from_template_id(template_id.strip())
        stage_id = slug(entry.get("id") or stage_data.get("id") or template_id, "stage")
        return (
            stage_data,
            {"type": "template", "template": template_id.strip()},
            stage_id,
        )

    stage_path = resolve_manifest_path(entry.get("path"), manifest_root)
    stage_data = json.loads(stage_path.read_text())
    stage_id = slug(entry.get("id") or stage_data.get("id") or stage_data.get("name") or stage_path.stem, "stage")
    return (
        stage_data,
        {"type": "stage_json", "path": str(stage_path)},
        stage_id,
    )


def build_manifest(args: argparse.Namespace) -> dict[str, object]:
    manifest_path = args.manifest.expanduser().resolve()
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("schema") != meta_stage_compiler.META_STAGE_BUILD_SCHEMA:
        raise ValueError(
            "meta-stage build manifest schema must be "
            f"{meta_stage_compiler.META_STAGE_BUILD_SCHEMA!r}"
        )
    entries = manifest.get("stages")
    if not isinstance(entries, list) or not entries:
        raise ValueError("meta-stage build manifest must contain a non-empty stages list")

    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    clean_meta_stage_output_dir(output_dir)

    stage_summaries: list[dict[str, object]] = []
    bundle_entries: list[meta_stage_compiler.MetaStageBundleEntry] = []
    compiled_templates: set[str] = set()
    compiled_stage_ids: set[str] = set()
    for index, raw_entry in enumerate(entries):
        if not isinstance(raw_entry, dict):
            raise ValueError(f"manifest stage entry {index} must be an object")
        stage_data, source, stage_id = load_manifest_stage(
            raw_entry,
            manifest_root=manifest_path.parent,
        )
        compiled = meta_stage_compiler.compile_stage(stage_data)
        output = output_dir / f"{index:02d}-{stage_id}.grcs"
        summary_path = output.with_suffix(output.suffix + ".summary.json")
        output.write_bytes(compiled.package)
        summary_path.write_text(
            json.dumps(compiled.summary, indent=2, sort_keys=True) + "\n"
        )
        template_id = raw_entry.get("template")
        if isinstance(template_id, str) and template_id.strip():
            compiled_templates.add(template_id.strip())
        compiled_stage_ids.add(stage_id)
        bundle_entries.append(
            meta_stage_compiler.MetaStageBundleEntry(
                stage_id=stage_id,
                stage_name=str(compiled.summary["stage"]["name"]),
                base_template=str(compiled.summary["stage"]["base_template"]),
                source=json.dumps(source, sort_keys=True, separators=(",", ":")),
                package=compiled.package,
            )
        )
        stage_summaries.append(
            {
                "id": stage_id,
                "index": index,
                "source": source,
                "stage_json": (
                    source["path"]
                    if source.get("type") == "stage_json"
                    else None
                ),
                "stage": compiled.summary["stage"],
                "counts": compiled.summary["counts"],
                "package_file": file_record(output),
                "summary_file": file_record(summary_path),
                "package_version": compiled.summary["package_format"]["version"],
                "identity_version": (
                    meta_stage_compiler.EDITOR_BASE_IDENTITY_VERSION
                ),
                "package_sha1": compiled.summary["package_sha1"],
                "surface_manifest_ok": compiled.summary["surface_manifest"]["ok"],
            }
        )

    bundle = meta_stage_compiler.compile_stage_bundle(bundle_entries)
    bundle_path = output_dir / "meta_stage_bundle.grcb"
    bundle_summary_path = bundle_path.with_suffix(bundle_path.suffix + ".summary.json")
    bundle_path.write_bytes(bundle.bundle)
    bundle_summary_path.write_text(
        json.dumps(bundle.summary, indent=2, sort_keys=True) + "\n"
    )

    required_templates = [
        str(item)
        for item in manifest.get("required_templates", [])
        if isinstance(item, str) and item.strip()
    ]
    missing_required = sorted(set(required_templates) - compiled_templates)
    required_stage_ids = [
        str(item)
        for item in manifest.get("required_stage_ids", [])
        if isinstance(item, str) and item.strip()
    ]
    missing_required_stage_ids = sorted(set(required_stage_ids) - compiled_stage_ids)
    build_summary = {
        "schema": meta_stage_compiler.META_STAGE_BUILD_SCHEMA,
        "name": manifest.get("name"),
        "manifest_file": file_record(manifest_path),
        "output_dir": str(output_dir),
        "stage_count": len(stage_summaries),
        "stages": stage_summaries,
        "bundle": bundle.summary,
        "bundle_file": file_record(bundle_path),
        "bundle_summary_file": file_record(bundle_summary_path),
        "coverage": {
            "required_templates": required_templates,
            "compiled_template_ids": sorted(compiled_templates),
            "missing_required_templates": missing_required,
            "required_stage_ids": required_stage_ids,
            "compiled_stage_ids": sorted(compiled_stage_ids),
            "missing_required_stage_ids": missing_required_stage_ids,
        },
    }
    summary_path = (
        args.summary.expanduser().resolve()
        if args.summary is not None
        else output_dir / "meta_stage_build.summary.json"
    )
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(build_summary, indent=2, sort_keys=True) + "\n")
    build_summary["summary_file"] = file_record(summary_path)
    return build_summary


def selected_saved_stage_paths(args: argparse.Namespace) -> list[tuple[str, Path]]:
    stage_root = args.stage_root.expanduser().resolve()
    if args.all_saved_stages:
        paths = sorted(stage_root.rglob("*.json"), key=lambda path: path.relative_to(stage_root).as_posix())
        return [
            (
                path.relative_to(stage_root).with_suffix("").as_posix(),
                path.resolve(),
            )
            for path in paths
        ]
    selected: list[tuple[str, Path]] = []
    for raw_slug in args.saved_stage:
        normalized_slug, path = stage_library_path(raw_slug, stage_root)
        if not path.is_file():
            raise ValueError(f"saved stage not found: {normalized_slug} ({path})")
        selected.append((normalized_slug, path))
    if not selected:
        raise ValueError("select at least one saved stage with --saved-stage or --all-saved-stages")
    return selected


def build_saved_stage_selection(args: argparse.Namespace) -> dict[str, object]:
    selected = selected_saved_stage_paths(args)
    output_dir = args.output_dir.expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    clean_meta_stage_output_dir(output_dir)

    stage_summaries: list[dict[str, object]] = []
    bundle_entries: list[meta_stage_compiler.MetaStageBundleEntry] = []
    selected_slugs: list[str] = []
    for index, (stage_slug, stage_path) in enumerate(selected):
        selected_slugs.append(stage_slug)
        stage_data = json.loads(stage_path.read_text())
        stage_id = "__".join(stage_path_parts(stage_slug))
        compiled = meta_stage_compiler.compile_stage(stage_data, source_path=stage_path)
        output = output_dir / f"{index:02d}-{stage_id}.grcs"
        summary_path = output.with_suffix(output.suffix + ".summary.json")
        output.write_bytes(compiled.package)
        summary_path.write_text(
            json.dumps(compiled.summary, indent=2, sort_keys=True) + "\n"
        )
        source = {
            "type": "stage_editor_saved_stage",
            "slug": stage_slug,
            "path": str(stage_path),
        }
        bundle_entries.append(
            meta_stage_compiler.MetaStageBundleEntry(
                stage_id=stage_id,
                stage_name=str(compiled.summary["stage"]["name"]),
                base_template=str(compiled.summary["stage"]["base_template"]),
                source=json.dumps(source, sort_keys=True, separators=(",", ":")),
                package=compiled.package,
            )
        )
        stage_summaries.append(
            {
                "id": stage_id,
                "index": index,
                "stage_slug": stage_slug,
                "stage_json": str(stage_path),
                "source": source,
                "stage": compiled.summary["stage"],
                "counts": compiled.summary["counts"],
                "package_file": file_record(output),
                "summary_file": file_record(summary_path),
                "package_version": compiled.summary["package_format"]["version"],
                "identity_version": (
                    meta_stage_compiler.EDITOR_BASE_IDENTITY_VERSION
                ),
                "package_sha1": compiled.summary["package_sha1"],
                "surface_manifest_ok": compiled.summary["surface_manifest"]["ok"],
            }
        )

    bundle = meta_stage_compiler.compile_stage_bundle(bundle_entries)
    bundle_path = output_dir / "meta_stage_bundle.grcb"
    bundle_summary_path = bundle_path.with_suffix(bundle_path.suffix + ".summary.json")
    bundle_path.write_bytes(bundle.bundle)
    bundle_summary_path.write_text(
        json.dumps(bundle.summary, indent=2, sort_keys=True) + "\n"
    )
    build_summary = {
        "schema": meta_stage_compiler.META_STAGE_BUILD_SCHEMA,
        "name": "Saved Stage Meta-Stage Build",
        "source": {
            "type": "stage_editor_saved_stage_selection",
            "stage_root": str(args.stage_root.expanduser().resolve()),
            "selected_stage_slugs": selected_slugs,
        },
        "output_dir": str(output_dir),
        "stage_count": len(stage_summaries),
        "stages": stage_summaries,
        "bundle": bundle.summary,
        "bundle_file": file_record(bundle_path),
        "bundle_summary_file": file_record(bundle_summary_path),
        "coverage": {
            "selected_stage_slugs": selected_slugs,
            "compiled_stage_ids": [stage["id"] for stage in stage_summaries],
        },
    }
    summary_path = (
        args.summary.expanduser().resolve()
        if args.summary is not None
        else output_dir / "meta_stage_build.summary.json"
    )
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(build_summary, indent=2, sort_keys=True) + "\n")
    build_summary["summary_file"] = file_record(summary_path)
    return build_summary


def build_single_stage(args: argparse.Namespace) -> dict[str, object]:
    stage_json = args.stage_json or DEFAULT_STAGE_JSON
    compiled = meta_stage_compiler.compile_stage_file(stage_json)
    output = args.output.expanduser()
    summary_path = (
        args.summary.expanduser()
        if args.summary is not None
        else output.with_suffix(output.suffix + ".summary.json")
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(compiled.package)
    summary_path.write_text(json.dumps(compiled.summary, indent=2, sort_keys=True) + "\n")
    return compiled.summary


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    saved_stage_mode = bool(args.saved_stage) or bool(args.all_saved_stages)
    selected_modes = [
        args.manifest is not None,
        args.stage_json is not None,
        saved_stage_mode,
    ]
    if sum(1 for selected in selected_modes if selected) > 1:
        raise SystemExit("stage_json, --manifest, and saved-stage selection are mutually exclusive")
    if args.manifest is not None:
        summary = build_manifest(args)
    elif saved_stage_mode:
        summary = build_saved_stage_selection(args)
    else:
        summary = build_single_stage(args)
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    elif args.manifest is not None or saved_stage_mode:
        print(f"wrote {summary['stage_count']} meta-stage package(s) to {summary['output_dir']}")
        print(f"wrote {summary['summary_file']['path']}")
    else:
        print(f"wrote {args.output.expanduser()}")
        summary_path = args.summary or args.output.with_suffix(args.output.suffix + ".summary.json")
        print(f"wrote {summary_path.expanduser()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
