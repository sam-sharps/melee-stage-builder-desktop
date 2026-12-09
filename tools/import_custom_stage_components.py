#!/usr/bin/env -S uv run python
"""Write constrained component artifacts for known custom-stage sources."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
STAGE_EDITOR = ROOT / "stage-editor"
sys.path.insert(0, str(STAGE_EDITOR))

from stage_components import (  # noqa: E402
    component_import_manifest,
    source_mesh_selector_ownership_error,
)
from source_stage_importer import (  # noqa: E402
    build_source_stage_artifacts,
    source_stage_spec,
    source_stage_ids,
)


DEFAULT_MANIFEST = STAGE_EDITOR / "components/manifests/akaneia_hyrule64_manifest.json"
PORTABLE_HYRULE_MANIFEST = (
    STAGE_EDITOR / "components/manifests/akaneia_hyrule64_portable_manifest.json"
)
IMPORTED_STAGE_DIR = STAGE_EDITOR / "stages"

PORTABLE_HYRULE_COMPONENTS = {
    "akaneia_hyrule_castle_64_surface_04": (
        "akaneia_hyrule64_top_platform",
        "Hyrule 64 Top Platform",
    ),
    "akaneia_hyrule_castle_64_surface_05": (
        "akaneia_hyrule64_mid_platform",
        "Hyrule 64 Mid Platform",
    ),
    "akaneia_hyrule_castle_64_surface_06": (
        "akaneia_hyrule64_lower_platform",
        "Hyrule 64 Lower Platform",
    ),
    "akaneia_hyrule_castle_64_surface_07": (
        "akaneia_hyrule64_tent_roof",
        "Hyrule 64 Tent Roof",
    ),
}
PORTABLE_HYRULE_CROSS_STAGE_COMPONENTS = {"akaneia_hyrule64_tent_roof"}
PORTABLE_PROOF_SCHEMA = "melee.stage_builder.cross_host_dolphin_proof/v1"


def cross_host_dolphin_proof_state(policy: str) -> dict:
    return {
        "schema": PORTABLE_PROOF_SCHEMA,
        "state": "needs_playtest",
        "required": True,
        "label": "Needs Dolphin playtest",
        "policy": policy,
        "reason": (
            "Static compile and source-selector checks are not release proof; "
            "a cross-host Dolphin visual/contact proof must be attached before "
            "claiming this component is verified."
        ),
        "artifacts": [],
    }


def portable_hyrule_manifest() -> dict:
    source_manifest = build_source_stage_artifacts("akaneia_hyrule_castle_64")[
        "manifest"
    ]
    selected = []
    for definition in source_manifest["definitions"]:
        replacement = PORTABLE_HYRULE_COMPONENTS.get(str(definition.get("id") or ""))
        if replacement is None:
            continue
        component_id, name = replacement
        definition = json.loads(json.dumps(definition))
        definition["id"] = component_id
        definition["name"] = name
        definition["reusable"] = component_id in PORTABLE_HYRULE_CROSS_STAGE_COMPONENTS
        if definition["reusable"]:
            definition["crossHostDolphinProof"] = cross_host_dolphin_proof_state(
                "curated_static_source_meshes"
            )
        if not definition["reusable"]:
            definition["reusePolicy"] = {
                "mode": "source_stage_only",
                "assetId": "akaneia_hyrule64",
                "reason": (
                    "This platform's visible presentation depends on the shared Hyrule "
                    "Castle scene and is not an independently portable source mesh."
                ),
            }
        definition["visual"]["assetRef"] = f"akaneia/hyrule64/{component_id.removeprefix('akaneia_hyrule64_')}"
        # Reuse the existing decoded inventory for editor previews; the runtime
        # selectors still point at the exact source DObjs/PObjs in GrOHy.dat.
        definition["visual"]["modelAsset"] = "akaneia_hyrule64_visuals"
        source_transform = definition["visual"]["sourceTransform"]
        accepted_selectors = []
        rejected_selectors = []
        for selector in definition["visual"]["sourceDObjs"]:
            rejection = source_mesh_selector_ownership_error(selector, source_transform)
            if rejection:
                rejected_selectors.append(
                    {
                        "descriptor": selector.get("descriptor"),
                        "dobjIndex": selector.get("dobjIndex"),
                        "pobjOffset": selector.get("pobjOffset"),
                        "reason": rejection,
                    }
                )
            else:
                accepted_selectors.append(selector)
        if not accepted_selectors:
            raise RuntimeError(f"Portable component {component_id} owns no source meshes")
        definition["visual"]["sourceDObjs"] = accepted_selectors
        if rejected_selectors:
            definition["visual"]["rejectedSourceDObjs"] = rejected_selectors
        selected.append(definition)
    if len(selected) != len(PORTABLE_HYRULE_COMPONENTS):
        found = {definition["id"] for definition in selected}
        raise RuntimeError(
            "Could not generate every portable Hyrule component; "
            f"generated {sorted(found)}"
        )
    return {
        **source_manifest,
        "name": "Hyrule Castle 64 portable components",
        "capabilities": {
            **source_manifest.get("capabilities", {}),
            "cross_stage_reuse": True,
        },
        "definitions": selected,
        "counts": {
            **source_manifest.get("counts", {}),
            "gameplay_components": len(selected),
            "decorative_components": 0,
            "portable_components": len(PORTABLE_HYRULE_CROSS_STAGE_COMPONENTS),
        },
        "selection": {
            "policy": "curated_static_source_meshes",
            "crossHostDolphinProof": cross_host_dolphin_proof_state(
                "curated_static_source_meshes"
            ),
            "excluded": (
                "Coupled floors, Hyrule platforms, offscreen boundaries, and scenery "
                "remain available only through the whole-stage Hyrule template."
            ),
        },
    }


def write_json_atomic(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as handle:
            temp_path = Path(handle.name)
            json.dump(payload, handle, indent=2, sort_keys=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return path


def imported_stage_project_path(stage_id: str) -> Path:
    stage = source_stage_spec(stage_id)
    source = stage.get("source_metadata", {})
    library_slug = str(source.get("library_slug") or stage.get("source") or "custom")
    normalized = "".join(
        character if character.isalnum() else "_"
        for character in library_slug.casefold()
    ).strip("_")
    normalized = "_".join(part for part in normalized.split("_") if part)
    if not normalized:
        raise ValueError(f"Source {stage.get('source')!r} has no usable library slug")
    return IMPORTED_STAGE_DIR / f"imported_{normalized}" / f"{stage_id}.json"


def publishes_editor_project(stage_id: str) -> bool:
    stage = source_stage_spec(stage_id)
    authoring = stage.get("authoring")
    return not isinstance(authoring, dict) or authoring.get(
        "publish_editor_project"
    ) is not False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate component import manifests for supported custom stages.",
    )
    default_sources = source_stage_ids()
    supported_sources = source_stage_ids(include_authoring_only=True)
    parser.add_argument(
        "--source",
        choices=(
            "akaneia-hyrule64",
            "akaneia-hyrule64-portable",
            "all",
            "all-authoring",
            *supported_sources,
        ),
        default="all",
        help=(
            "Custom stage source to convert, all runtime-installable sources, "
            "or all authoring sources."
        ),
    )
    parser.add_argument(
        "--dat",
        type=Path,
        default=None,
        help="Optional extracted source DAT path, such as files/GrOHy.dat from Akaneia.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Manifest JSON output path for a single source.",
    )
    args = parser.parse_args(argv)

    dat_path = None
    if args.dat is not None:
        resolved = args.dat.expanduser().resolve()
        if not resolved.is_file():
            parser.error(f"--dat does not exist: {resolved}")
        dat_path = str(resolved)

    if args.source == "akaneia-hyrule64":
        manifest = component_import_manifest(dat_path=dat_path)
        output = (args.output or DEFAULT_MANIFEST).expanduser().resolve()
        write_json_atomic(output, manifest)
        print(json.dumps({"ok": True, "manifest": str(output)}))
        return 0

    if args.source == "akaneia-hyrule64-portable":
        if args.dat is not None:
            parser.error("--dat is not supported by the portable Hyrule importer")
        manifest = portable_hyrule_manifest()
        output = (args.output or PORTABLE_HYRULE_MANIFEST).expanduser().resolve()
        write_json_atomic(output, manifest)
        print(json.dumps({"ok": True, "manifest": str(output)}))
        return 0

    if args.source == "all":
        selected = default_sources
    elif args.source == "all-authoring":
        selected = supported_sources
    else:
        selected = [args.source]
    if args.dat is not None and len(selected) != 1:
        parser.error("--dat may only be used with one source")
    if args.output is not None and len(selected) != 1:
        parser.error("--output may only be used with one source")

    written: list[dict[str, object]] = []
    for stage_id in selected:
        artifacts = build_source_stage_artifacts(stage_id, dat_path=args.dat)
        manifest_path = (
            args.output.expanduser().resolve()
            if args.output is not None
            else STAGE_EDITOR / f"components/manifests/{stage_id}_manifest.json"
        )
        inventory_path = STAGE_EDITOR / f"components/assets/{stage_id}_visuals.json"
        project_path = imported_stage_project_path(stage_id)
        write_json_atomic(manifest_path, artifacts["manifest"])
        write_json_atomic(inventory_path, artifacts["inventory"])
        publish_project = publishes_editor_project(stage_id)
        if publish_project:
            write_json_atomic(project_path, artifacts["project"])
        elif not (source_stage_spec(stage_id).get("authoring") or {}).get(
            "preserve_unpublished_project", False
        ):
            project_path.unlink(missing_ok=True)
        record: dict[str, object] = {
            "stage_id": stage_id,
            "manifest": str(manifest_path.resolve()),
            "inventory": str(inventory_path.resolve()),
            "project_published": publish_project,
        }
        if publish_project:
            record["project"] = str(project_path.resolve())
        portable_manifest = artifacts.get("portable_manifest")
        if portable_manifest is not None:
            portable_path = (
                args.output.expanduser().resolve().with_name(
                    f"{args.output.stem}_portable{args.output.suffix or '.json'}"
                )
                if args.output is not None
                else STAGE_EDITOR
                / f"components/manifests/{stage_id}_portable_manifest.json"
            )
            write_json_atomic(portable_path, portable_manifest)
            record["portable_manifest"] = str(portable_path.resolve())
        written.append(record)
    print(json.dumps({"ok": True, "artifacts": written}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
