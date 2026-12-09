"""Resolve the exact package that gives saved collision-edge IDs their meaning."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
import struct
from typing import Any


def source_package_identity(package: bytes) -> dict[str, Any]:
    """Identify an archived build without treating it as a compatible migration."""
    from tools import meta_stage_compiler as fmt

    if len(package) < fmt.HEADER_SIZE:
        raise ValueError("Truncated source package")
    header = struct.unpack_from(fmt.HEADER_FORMAT, package)
    if (header[0] != b"GRCS" or header[1] not in (5, 6, 7)
            or header[2] != fmt.HEADER_SIZE or header[3] != len(package)
            or header[16] != fmt.HEADER_SIZE
            or header[16] + fmt.METADATA_SIZE > len(package)):
        raise ValueError("Invalid source package identity")
    metadata = struct.unpack_from(fmt.METADATA_FORMAT, package, header[16])
    if not metadata[12]:
        raise ValueError("Source package has no stage identity")
    return {"stage_id_hash": f"{metadata[12]:08x}", "package_version": header[1],
            "package_sha1": hashlib.sha1(package).hexdigest()}


def package_component_source_edges(package: bytes, component_hash: int) -> list[dict[str, Any]]:
    """Recover immutable edge coordinates using the runtime's local bounds.

    Membership comes from each line's owner, not the component's first/count:
    floor, ceiling and wall partitions can make its lines noncontiguous. Motion
    collision is already origin-relative, just as in GetPackageComponentLocalBounds.
    This also serves the compiler, after it has rounded package data to float32.
    """
    from tools import meta_stage_compiler as fmt

    def require(condition: bool, message: str) -> None:
        if not condition:
            raise ValueError(f"Cannot resolve saved surface edges: {message}")

    require(len(package) >= fmt.HEADER_SIZE, "truncated package header")
    header = struct.unpack_from(fmt.HEADER_FORMAT, package)
    require(header[0] == b"GRCS" and header[1] in (5, 6, 7)
            and header[2] == fmt.HEADER_SIZE and header[3] == len(package), "invalid package header")
    offsets = header[16:28]
    require(offsets[0] == fmt.HEADER_SIZE and all(
        fmt.HEADER_SIZE <= value <= len(package) and value % 4 == 0 for value in offsets
    ) and all(a <= b for a, b in zip(offsets, offsets[1:])), "invalid package sections")

    def rows(section: int, count: int, record_format: str) -> list[tuple]:
        size = struct.calcsize(record_format)
        require(offsets[section] + size * count <= offsets[section + 1], "truncated source geometry")
        return [struct.unpack_from(record_format, package, offsets[section] + index * size)
                for index in range(count)]

    components = rows(1, header[4], fmt.COMPONENT_FORMAT)
    indices = [index for index, row in enumerate(components) if row[0] == component_hash]
    require(len(indices) == 1, "missing or ambiguous source component")
    index = indices[0]
    component = components[index]
    visuals = rows(2, header[5], fmt.VISUAL_FORMAT)
    vertices = rows(3, header[6], fmt.VERTEX_FORMAT)
    lines = rows(4, header[7], fmt.LINE_FORMAT)
    owned = [(line_id, line) for line_id, line in enumerate(lines) if line[6] == index]
    require(0 < len(owned) == component[7] <= 256 and owned[0][0] == component[6],
            "invalid component edge ownership")
    x, y, angle = component[9:12]
    scale_x, scale_y = component[17:19]
    require(all(math.isfinite(value) for value in (x, y, angle, scale_x, scale_y))
            and scale_x > 0 and scale_y > 0, "invalid source transform")
    sine, cosine = math.sin(math.radians(angle)), math.cos(math.radians(angle))
    local: dict[int, tuple[float, float]] = {}
    for _, line in owned:
        for vertex_id in line[:2]:
            require(vertex_id < len(vertices), "source endpoint is out of bounds")
            vx, vy = vertices[vertex_id]
            if component[8] == fmt.NO_INDEX:
                vx, vy = vx - x, vy - y
            point = ((vx * cosine + vy * sine) / scale_x,
                     (-vx * sine + vy * cosine) / scale_y)
            require(all(math.isfinite(value) for value in point), "non-finite source endpoint")
            local[vertex_id] = point
    left, right = min(p[0] for p in local.values()), max(p[0] for p in local.values())
    bottom, top = min(p[1] for p in local.values()), max(p[1] for p in local.values())
    if right - left < 0.0001 or top - bottom < 0.0001:
        require(component[5] < len(visuals), "flat source has no visual bounds")
        width, height = visuals[component[5]][4:6]
        require(math.isfinite(width) and math.isfinite(height) and width > 0 and height > 0,
                "invalid flat-source visual bounds")
        if right - left < 0.0001:
            right = width * 0.5 / scale_x
            left = -right
        if top - bottom < 0.0001:
            top = height * 0.5 / scale_y
            bottom = -top
    origin_x, origin_y = (x, y) if component[8] == fmt.NO_INDEX else (0.0, 0.0)
    world_from_source = [
        (right - left) * scale_x * cosine, -(top - bottom) * scale_y * sine,
        origin_x + left * scale_x * cosine - bottom * scale_y * sine,
        (right - left) * scale_x * sine, (top - bottom) * scale_y * cosine,
        origin_y + left * scale_x * sine + bottom * scale_y * cosine,
    ]
    return [{"line_id": line_id, "world_from_source": world_from_source, "source": sorted([
        [(local[vertex_id][0] - left) / (right - left),
         (local[vertex_id][1] - bottom) / (top - bottom)] for vertex_id in line[:2]
    ])} for line_id, line in owned if not line[2] & 0x80
        and line[2] & 0xF in (1, 2, 4, 8) and local[line[0]] != local[line[1]]]


def authoring_kinds_from_package(
    package: bytes, component_hash: int, entries: list[dict[str, int]],
) -> list[dict[str, Any]]:
    """Translate a complete card group, rejecting foreign or ambiguous edges."""
    from component_collision_kinds import normalize_collision_kinds, resolve_collision_kinds

    if not entries:
        return []
    edges = package_component_source_edges(package, component_hash)
    by_id = {edge["line_id"]: edge["source"] for edge in edges}
    kinds = {1: "floor", 2: "ceiling", 3: "left_wall", 4: "right_wall"}
    converted = []
    for entry in entries:
        if entry.get("line_id") not in by_id or entry.get("kind") not in kinds:
            raise ValueError("Saved surface type names an edge outside its original piece")
        converted.append({"source": by_id[entry["line_id"]], "kind": kinds[entry["kind"]]})
    converted = normalize_collision_kinds(converted)
    resolve_collision_kinds(converted, edges)
    return converted


def load_source_package(
    *,
    base: dict[str, Any],
    stage_hash: str,
    build_stage: dict[str, Any] | None,
    build_summary_path: Path,
) -> bytes:
    """Read a matching package without rewriting the card or build artifacts.

    Managed build output may have been replaced since the card was saved. Its
    content-addressed package history is an equally valid source; a similarly
    named current package is not.
    """
    expected = str(base.get("package_sha1") or "").lower()
    stage_hash = stage_hash.lower().removeprefix("0x")
    if not re.fullmatch(r"[0-9a-f]{40}", expected) or not re.fullmatch(r"[0-9a-f]{8}", stage_hash):
        raise ValueError("Saved surface types have an invalid source package identity")
    if base.get("identity_version") != 1:
        raise ValueError("Saved surface types use an unsupported package identity version")
    candidates: list[Path] = []
    if isinstance(build_stage, dict):
        record = build_stage.get("package_file")
        raw_path = record.get("path") if isinstance(record, dict) else None
        if isinstance(raw_path, str) and raw_path:
            path = Path(raw_path).expanduser()
            candidates.append(path if path.is_absolute() else build_summary_path.parent / path)
    candidates.append(build_summary_path.parent / "package-history" / f"{stage_hash}-{expected}.grcs")
    for path in dict.fromkeys(candidates):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if hashlib.sha1(data).hexdigest() != expected:
            continue
        identity = source_package_identity(data)
        if identity["package_version"] != base.get("package_version") or identity["stage_id_hash"] != stage_hash:
            raise ValueError("Saved surface types do not match the source package format")
        return data
    raise ValueError(
        "The original build package is needed to import saved surface types safely. "
        "It was not found in the last build or package history. Keep the card and "
        "restore that build's package before importing."
    )
