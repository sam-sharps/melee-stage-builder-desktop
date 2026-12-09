#!/usr/bin/env -S uv run python
"""Verify compiled meta-stage surface semantics across a build summary."""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
STAGE_EDITOR = ROOT / "stage-editor"
if str(STAGE_EDITOR) not in sys.path:
    sys.path.insert(0, str(STAGE_EDITOR))

from tools import meta_stage_compiler  # noqa: E402
from tools import run_meta_stage_runtime_catalog as runtime_catalog  # noqa: E402
import stage_patcher  # noqa: E402


DEFAULT_REPORT = ROOT / ".runtime/artifacts/meta-stage-surface-semantics/report.json"
FLAG_DROP_THROUGH_LINE = 0x0100
FLAG_LEDGE_GRAB_LINE = 0x0200

STAGE_REQUIREMENTS: dict[str, dict[str, int]] = {
    "meta_sandbox": {"min_solid_components": 1, "min_drop_through_components": 1, "min_ledge_components": 1},
    "battlefield": {"min_solid_components": 1, "min_drop_through_components": 3, "min_ledge_components": 1},
    "final_destination": {"min_solid_components": 1, "max_drop_through_components": 0, "min_ledge_components": 1},
    "dream_land": {"min_solid_components": 1, "min_drop_through_components": 3, "min_ledge_components": 1},
    "yoshis_story": {"min_solid_components": 3, "min_drop_through_components": 3, "min_ledge_components": 3},
    "fountain_of_dreams": {"min_solid_components": 3, "min_drop_through_components": 2, "min_ledge_components": 3},
    "pokemon_stadium": {"min_solid_components": 1, "min_drop_through_components": 2, "min_ledge_components": 1},
    "hyrule_castle_64": {"min_solid_components": 5, "min_drop_through_components": 3, "min_ledge_components": 2},
    "hybrid_fd_dream_platform": {"min_solid_components": 1, "min_drop_through_components": 2, "min_ledge_components": 1},
}


def _resolve_path(raw: Any, *, base: Path) -> Path:
    if isinstance(raw, dict):
        raw = raw.get("path")
    if not isinstance(raw, str) or not raw:
        raise ValueError("missing path")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def package_path_for_stage(stage: dict[str, Any], *, build_summary_path: Path) -> Path:
    try:
        return _resolve_path(stage.get("package_file"), base=build_summary_path.parent)
    except ValueError as exc:
        raise ValueError(f"stage {stage.get('id')!r} has no package_file path") from exc


def parse_grcs_lines(package_path: Path) -> list[dict[str, int]]:
    package = package_path.read_bytes()
    if len(package) < meta_stage_compiler.HEADER_SIZE:
        raise ValueError(f"{package_path} is too small to contain a GRCS header")
    unpacked = struct.unpack_from(meta_stage_compiler.HEADER_FORMAT, package, 0)
    magic = unpacked[0]
    version = unpacked[1]
    header_size = unpacked[2]
    total_size = unpacked[3]
    line_count = unpacked[7]
    lines_offset = unpacked[20]
    if magic != meta_stage_compiler.GRCS_MAGIC:
        raise ValueError(f"{package_path} is not a GRCS package")
    if version != meta_stage_compiler.GRCS_VERSION:
        raise ValueError(f"{package_path} GRCS version {version} is unsupported")
    if header_size != meta_stage_compiler.HEADER_SIZE:
        raise ValueError(f"{package_path} header size {header_size} is unsupported")
    if total_size != len(package):
        raise ValueError(f"{package_path} total_size {total_size} != file size {len(package)}")
    line_table_end = lines_offset + line_count * meta_stage_compiler.LINE_SIZE
    if line_table_end > len(package):
        raise ValueError(f"{package_path} line table extends past end of package")

    lines: list[dict[str, int]] = []
    for line_index in range(line_count):
        offset = lines_offset + line_index * meta_stage_compiler.LINE_SIZE
        (
            v0,
            v1,
            hi_flags,
            lo_flags,
            prev0,
            next0,
            component_index,
            reserved,
        ) = struct.unpack_from(meta_stage_compiler.LINE_FORMAT, package, offset)
        lines.append(
            {
                "index": line_index,
                "v0": v0,
                "v1": v1,
                "hi_flags": hi_flags,
                "lo_flags": lo_flags,
                "prev0": prev0,
                "next0": next0,
                "component_index": component_index,
                "reserved": reserved,
                "material": lo_flags & 0xFF,
                "drop_through": 1 if lo_flags & FLAG_DROP_THROUGH_LINE else 0,
                "ledge_grab": 1 if lo_flags & FLAG_LEDGE_GRAB_LINE else 0,
            }
        )
    return lines


def parse_grcs_components(package_path: Path) -> dict[int, dict[str, int]]:
    package = package_path.read_bytes()
    if len(package) < meta_stage_compiler.HEADER_SIZE:
        raise ValueError(f"{package_path} is too small to contain a GRCS header")
    unpacked = struct.unpack_from(meta_stage_compiler.HEADER_FORMAT, package, 0)
    magic = unpacked[0]
    version = unpacked[1]
    header_size = unpacked[2]
    total_size = unpacked[3]
    component_count = unpacked[4]
    components_offset = unpacked[17]
    if magic != meta_stage_compiler.GRCS_MAGIC:
        raise ValueError(f"{package_path} is not a GRCS package")
    if version != meta_stage_compiler.GRCS_VERSION:
        raise ValueError(f"{package_path} GRCS version {version} is unsupported")
    if header_size != meta_stage_compiler.HEADER_SIZE:
        raise ValueError(f"{package_path} header size {header_size} is unsupported")
    if total_size != len(package):
        raise ValueError(f"{package_path} total_size {total_size} != file size {len(package)}")
    component_table_end = (
        components_offset + component_count * meta_stage_compiler.COMPONENT_SIZE
    )
    if component_table_end > len(package):
        raise ValueError(f"{package_path} component table extends past end of package")

    components: dict[int, dict[str, int]] = {}
    for component_index in range(component_count):
        offset = components_offset + component_index * meta_stage_compiler.COMPONENT_SIZE
        unpacked_component = struct.unpack_from(
            meta_stage_compiler.COMPONENT_FORMAT,
            package,
            offset,
        )
        components[component_index] = {
            "index": component_index,
            "stable_id": unpacked_component[0],
            "kind_id": unpacked_component[3],
            "flags": unpacked_component[4],
            "visual_index": unpacked_component[5],
            "first_line": unpacked_component[6],
            "line_count": unpacked_component[7],
            "motion_index": unpacked_component[8],
            "material_id": unpacked_component[13],
            "traction_code": unpacked_component[14],
        }
    return components


def _component_flags(component: dict[str, Any]) -> dict[str, bool]:
    flags = component.get("flags")
    if not isinstance(flags, dict):
        return {}
    return {
        "visual": flags.get("visual") is True,
        "collision": flags.get("collision") is True,
        "drop_through": flags.get("drop_through") is True,
        "ledge_grab": flags.get("ledge_grab") is True,
        "techable": flags.get("techable") is not False,
    }


def _line_records_for_component(
    component: dict[str, Any],
    lines_by_index: dict[int, dict[str, int]],
) -> list[dict[str, int]]:
    line_ids = component.get("collision_line_ids")
    if not isinstance(line_ids, list):
        return []
    records: list[dict[str, int]] = []
    for raw_line_id in line_ids:
        if isinstance(raw_line_id, bool) or not isinstance(raw_line_id, int):
            continue
        line = lines_by_index.get(raw_line_id)
        if line is not None:
            records.append(line)
    return records


def _expected_material_id(component: dict[str, Any]) -> int | None:
    material_id = component.get("material_id")
    if isinstance(material_id, bool) or not isinstance(material_id, int):
        return None
    return material_id & 0xFFFF


def _expected_line_material(component: dict[str, Any]) -> int | None:
    material = component.get("material")
    if material is None or material == "native":
        return None
    return int(stage_patcher.material_byte_for_block({"material": material}))


def _expected_traction_code(component: dict[str, Any]) -> int | None:
    code = component.get("traction_code")
    if isinstance(code, bool) or not isinstance(code, int):
        return None
    return code & 0xFFFF


def _component_semantics(
    component: dict[str, Any],
    lines_by_index: dict[int, dict[str, int]],
    package_components_by_index: dict[int, dict[str, int]],
) -> dict[str, Any]:
    flags = _component_flags(component)
    line_records = _line_records_for_component(component, lines_by_index)
    line_ids = [line["index"] for line in line_records]
    line_drop_count = sum(1 for line in line_records if line["drop_through"])
    line_ledge_count = sum(1 for line in line_records if line["ledge_grab"])
    materials = sorted({line["material"] for line in line_records})
    expected_material = _expected_material_id(component)
    expected_line_material = _expected_line_material(component)
    expected_traction_code = _expected_traction_code(component)
    component_index = component.get("index")
    package_component = (
        package_components_by_index.get(component_index)
        if isinstance(component_index, int) and not isinstance(component_index, bool)
        else None
    )
    package_material = (
        package_component.get("material_id")
        if isinstance(package_component, dict)
        else None
    )
    package_traction_code = (
        package_component.get("traction_code")
        if isinstance(package_component, dict)
        else None
    )
    failures: list[str] = []

    kind = str(component.get("kind") or "")
    if kind == "gameplay":
        if not flags.get("visual"):
            failures.append("gameplay component is missing visual flag")
        if not flags.get("collision"):
            failures.append("gameplay component is missing collision flag")
        if flags.get("collision") and not line_records:
            failures.append("collision-enabled gameplay component has no package line records")
        if line_records and expected_line_material is not None:
            mismatched_materials = sorted(
                {
                    line["material"]
                    for line in line_records
                    if line["material"] != expected_line_material
                }
            )
            if mismatched_materials:
                failures.append(
                    "package line material byte(s) "
                    f"{mismatched_materials} do not match expected line "
                    f"material {expected_line_material} for material "
                    f"{component.get('material')!r}"
                )
    if expected_material is not None:
        if package_component is None:
            failures.append("summary component has no package component record")
        elif package_material != expected_material:
            failures.append(
                "package component material id "
                f"{package_material} does not match expected {expected_material} "
                f"for material {component.get('material')!r}"
            )
    if expected_traction_code is not None:
        if package_component is None:
            failures.append("summary component has no package component record")
        elif package_traction_code != expected_traction_code:
            failures.append(
                "package component traction code "
                f"{package_traction_code} does not match expected "
                f"{expected_traction_code} for traction "
                f"{component.get('traction')!r}"
            )
    if kind == "decorative":
        if flags.get("collision"):
            failures.append("decorative component unexpectedly has collision flag")
        if line_records:
            failures.append("decorative component unexpectedly owns package line records")

    if package_component is not None:
        package_techable = not bool(
            package_component.get("flags", 0) & meta_stage_compiler.FLAG_NON_TECHABLE
        )
        if package_techable != flags.get("techable", True):
            failures.append(
                f"package techable flag {package_techable} does not match "
                f"summary {flags.get('techable', True)}"
            )

    if flags.get("drop_through"):
        if line_drop_count == 0:
            failures.append("drop-through component has no package line with drop-through bit")
    elif line_drop_count:
        failures.append("non-drop-through component owns package line with drop-through bit")

    if flags.get("ledge_grab"):
        if line_ledge_count == 0:
            failures.append("ledge-grab component has no package line with ledge bit")
    elif line_ledge_count:
        failures.append("non-ledge component owns package line with ledge bit")

    return {
        "id": component.get("id"),
        "index": component.get("index"),
        "kind": kind,
        "flags": flags,
        "line_ids": line_ids,
        "line_drop_through_count": line_drop_count,
        "line_ledge_grab_count": line_ledge_count,
        "materials": materials,
        "material_name": component.get("material"),
        "expected_material": expected_material,
        "expected_line_material": expected_line_material,
        "package_material": package_material,
        "traction": component.get("traction"),
        "expected_traction_code": expected_traction_code,
        "package_traction_code": package_traction_code,
        "failures": failures,
    }


def _count_components(components: list[dict[str, Any]], *, flag: str | None = None, solid: bool = False) -> int:
    count = 0
    for component in components:
        flags = _component_flags(component)
        if component.get("kind") != "gameplay" or not flags.get("collision"):
            continue
        if solid and flags.get("drop_through"):
            continue
        if flag is not None and not flags.get(flag):
            continue
        count += 1
    return count


def _requirement_failures(stage_id: str, components: list[dict[str, Any]]) -> list[str]:
    requirements = STAGE_REQUIREMENTS.get(stage_id, {})
    observed = {
        "solid_components": _count_components(components, solid=True),
        "drop_through_components": _count_components(components, flag="drop_through"),
        "ledge_components": _count_components(components, flag="ledge_grab"),
    }
    failures: list[str] = []
    for key, expected in requirements.items():
        if key.startswith("min_"):
            observed_key = key.removeprefix("min_")
            actual = observed.get(observed_key, 0)
            if actual < expected:
                failures.append(f"{observed_key} {actual} < required {expected}")
        elif key.startswith("max_"):
            observed_key = key.removeprefix("max_")
            actual = observed.get(observed_key, 0)
            if actual > expected:
                failures.append(f"{observed_key} {actual} > allowed {expected}")
    return failures


def verify_stage_semantics(stage: dict[str, Any], *, build_summary_path: Path) -> dict[str, Any]:
    stage_id = str(stage.get("id") or "")
    stage_index = stage.get("index")
    stage_summary = runtime_catalog.load_stage_summary(stage)
    raw_components = stage_summary.get("components")
    if not isinstance(raw_components, list):
        raise ValueError(f"stage {stage_id!r} summary has no components list")
    components = [component for component in raw_components if isinstance(component, dict)]
    package_path = package_path_for_stage(stage, build_summary_path=build_summary_path)
    line_records = parse_grcs_lines(package_path)
    lines_by_index = {line["index"]: line for line in line_records}
    package_components_by_index = parse_grcs_components(package_path)

    component_reports = [
        _component_semantics(component, lines_by_index, package_components_by_index)
        for component in components
    ]
    component_failures = [
        f"{component.get('id')}: {failure}"
        for component in component_reports
        for failure in component.get("failures", [])
    ]
    requirement_failures = _requirement_failures(stage_id, components)
    package_owner_failures = [
        f"line {line['index']} component_index {line['component_index']} has no matching summary component"
        for line in line_records
        if line["component_index"] != meta_stage_compiler.NO_INDEX
        and not any(component.get("index") == line["component_index"] for component in components)
    ]

    failures = component_failures + requirement_failures + package_owner_failures
    material_names = sorted(
        {
            str(component.get("material"))
            for component in components
            if component.get("kind") == "gameplay" and component.get("material") is not None
        }
    )
    material_bytes = sorted({line["material"] for line in line_records})
    return {
        "stage_id": stage_id,
        "stage_index": stage_index,
        "ok": not failures,
        "package": str(package_path),
        "component_count": len(components),
        "line_count": len(line_records),
        "coverage": {
            "gameplay_components": sum(1 for component in components if component.get("kind") == "gameplay"),
            "decorative_components": sum(1 for component in components if component.get("kind") == "decorative"),
            "solid_components": _count_components(components, solid=True),
            "drop_through_components": _count_components(components, flag="drop_through"),
            "ledge_components": _count_components(components, flag="ledge_grab"),
            "material_names": material_names,
            "material_bytes": material_bytes,
        },
        "components": component_reports,
        "requirements": STAGE_REQUIREMENTS.get(stage_id, {}),
        "failures": failures,
    }


def run_surface_semantics_catalog(args: argparse.Namespace) -> dict[str, Any]:
    build_summary_path = args.build_summary.expanduser().resolve()
    build_summary = runtime_catalog.load_json(build_summary_path)
    stages = runtime_catalog.selected_stages(
        build_summary,
        set(args.stage) if args.stage else None,
    )
    stage_reports = [
        verify_stage_semantics(stage, build_summary_path=build_summary_path)
        for stage in stages
    ]
    report = {
        "schema": "melee.meta_stage_surface_semantics_catalog_report/v1",
        "build_summary": str(build_summary_path),
        "stage_count": len(stage_reports),
        "ok": all(stage["ok"] for stage in stage_reports),
        "stages": stage_reports,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--build-summary",
        type=Path,
        default=ROOT / ".runtime/artifacts/meta-stages/meta_stage_build.summary.json",
    )
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    parser.add_argument(
        "--stage",
        action="append",
        default=[],
        help="Only verify stages matching this stage id or index. May be repeated.",
    )
    return parser.parse_args()


def main() -> int:
    report = run_surface_semantics_catalog(parse_args())
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
