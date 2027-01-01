#!/usr/bin/env -S uv run python
"""Verify meta-stage runtime telemetry emitted by the Dolphin harness."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import sys
from pathlib import Path
from typing import Any


REPORT_SCHEMA = "melee.meta_stage_runtime_report/v1"
RUNTIME_EVENT_KIND = "meta_stage.runtime"
COMPONENT_KIND_IDS = {
    "gameplay": 1,
    "decorative": 2,
    "collision": 3,
    "actor": 4,
}
VISUAL_KIND_IDS = {
    "generated_box": 1,
    "asset_ref": 2,
    "source_mesh_reference": 3,
    "recreated_surface": 4,
}
FLAG_VISUAL_ENABLED = 0x0001
FLAG_COLLISION_ENABLED = 0x0002
FLAG_DROP_THROUGH = 0x0004
FLAG_LEDGE_GRAB = 0x0008
FLAG_DECORATIVE = 0x0010
FLAG_NON_TECHABLE = 0x0020
FLAG_EDITOR_WRAPPER = 0x0040
FLAG_EDITOR_PALETTE = 0x0080
FLAG_EDITOR_BASE = 0x0100
FLAG_EDITOR_WALL = 0x0200
FLAG_EDITOR_HAZARD = 0x0400
MAX_RUNTIME_COMPONENTS = 128
MAX_PACKAGE_VERTICES = 2048
MAX_PACKAGE_LINES = 1536
MAX_RUNTIME_VERTICES = 4096
MAX_RUNTIME_LINES = 3072
MAX_RUNTIME_CLONES = 33
MAX_RUNTIME_JOINTS = MAX_RUNTIME_COMPONENTS + MAX_RUNTIME_CLONES + 1
MAX_SHAPED_COMPONENTS = 33
SHAPE_RESERVED_LINES = 256
SHAPE_RESERVED_VERTICES = 512
MAX_COLLISION_LINES = MAX_RUNTIME_LINES + MAX_SHAPED_COMPONENTS * SHAPE_RESERVED_LINES
MAX_COLLISION_VERTICES = MAX_RUNTIME_VERTICES + MAX_SHAPED_COMPONENTS * SHAPE_RESERVED_VERTICES

_STAGE_EDITOR = Path(__file__).resolve().parents[1] / "stage-editor"
if str(_STAGE_EDITOR) not in sys.path:
    sys.path.insert(0, str(_STAGE_EDITOR))
from component_shape import (normalize_shape, SHAPE_HELPER_BYTES, SHAPE_HELPER_FLAG,
                             shape_helpers_from_mask)  # noqa: E402


def _f32(value: float) -> float:
    return struct.unpack(">f", struct.pack(">f", value))[0]


def _extension_sections(data: bytes, header: tuple) -> tuple[int, int, int]:
    at = header[27]
    if (header[13:16] != (0, 1, 0) or not header[26] <= at <= len(data) - 20):
        raise ValueError("invalid GRCS extension header")
    magic, version, reserved, size, shapes, kinds = struct.unpack_from(">4sHHIII", data, at)
    if (magic != b"GEXT" or version != 1 or reserved or size != len(data) - at
            or size != 20 + shapes + kinds or shapes % 4 or kinds % 4 or kinds < 12):
        raise ValueError("invalid GEXT section")
    return at + 20, at + 20 + shapes, at + size


def _collision_kind_records(data: bytes, header: tuple) -> dict[int, list[dict[str, int]]]:
    if header[1] != 7:
        return {}
    _, at, end = _extension_sections(data, header)
    magic, version, count, size = struct.unpack_from(">4sHHI", data, at)
    if magic != b"GCKD" or version != 1 or not 0 < count <= header[4] or size != end - at:
        raise ValueError("invalid GCKD section")
    at += 12
    result, previous = {}, -1
    for _ in range(count):
        if end - at < 4:
            raise ValueError("truncated GCKD group")
        component, entries = struct.unpack_from(">HH", data, at)
        at += 4
        if not previous < component < header[4] or not 0 < entries <= 64 or entries * 4 > end - at:
            raise ValueError("invalid GCKD group")
        flags = struct.unpack_from(">H", data, header[17] + component * 64 + 14)[0]
        if not flags & FLAG_EDITOR_WRAPPER:
            raise ValueError("GCKD group lacks an editable runtime joint")
        previous_line, group = -1, []
        for _ in range(entries):
            line, kind, reserved = struct.unpack_from(">HBB", data, at)
            at += 4
            if not previous_line < line < header[7] or kind not in (1, 2, 3, 4) or reserved:
                raise ValueError("invalid GCKD entry")
            record = struct.unpack_from(">HHHHhhHH", data, header[20] + line * 16)
            vertices = [struct.unpack_from(">ff", data, header[19] + index * 8) for index in record[:2]]
            if record[6] != component or record[2] & 0x80 or vertices[0] == vertices[1]:
                raise ValueError("GCKD entry names a foreign or empty edge")
            group.append({"line_id": line, "kind": kind})
            previous_line = line
        result[component] = group
        previous = component
    if at != end:
        raise ValueError("trailing GCKD data")
    return result


def _shape_records(data: bytes, header: tuple) -> dict[int, dict[str, Any]]:
    if header[1] == 5:
        if any(header[13:16]) or header[27] not in (0, len(data)):
            raise ValueError("invalid legacy GRCS shape header")
        return {}
    if header[1] == 7:
        at, end, _ = _extension_sections(data, header)
        if at == end:
            return {}
        if end - at < 12:
            raise ValueError("truncated GSHP section")
        count = struct.unpack_from(">H", data, at + 6)[0]
        if not 0 < count <= header[4]:
            raise ValueError("invalid GRCS shape count")
    else:
        count, version, reserved = header[13:16]
        at, end = header[27], len(data)
        if not 0 < count <= header[4] or version != 1 or reserved or not header[26] <= at <= end - 12:
            raise ValueError("invalid GRCS shape header")
    magic, section_version, section_count, section_size = struct.unpack_from(">4sHHI", data, at)
    if (magic != b"GSHP" or section_version not in (1, 2)
            or section_count != count or section_size != end - at):
        raise ValueError("invalid GSHP section")
    at += 12
    shapes: dict[int, dict[str, Any]] = {}
    previous = -1
    for _ in range(count):
        if end - at < 8:
            raise ValueError("truncated GSHP record")
        component, point_count, triangle_count, reserved = struct.unpack_from(">4H", data, at)
        marked = bool(point_count & SHAPE_HELPER_FLAG)
        point_count &= ~SHAPE_HELPER_FLAG
        at += 8
        size = point_count * 16 + triangle_count * 4 + (SHAPE_HELPER_BYTES if marked else 0)
        if (not previous < component < header[4] or not 4 <= point_count <= 64
                or not 2 <= triangle_count <= 122 or reserved or size > end - at
                or (marked and section_version < 2)):
            raise ValueError("invalid GSHP record")
        points = [list(struct.unpack_from(">4f", data, at + i * 16)) for i in range(point_count)]
        at += point_count * 16
        records = [struct.unpack_from(">4B", data, at + i * 4) for i in range(triangle_count)]
        if any(record[3] for record in records):
            raise ValueError("invalid GSHP triangle padding")
        at += triangle_count * 4
        shape = {"version": 1, "points": points,
                 "triangles": [list(record[:3]) for record in records]}
        if marked:
            shape["version"] = 2
            shape["helpers"] = shape_helpers_from_mask(data[at:at + SHAPE_HELPER_BYTES], point_count)
            at += SHAPE_HELPER_BYTES
        shapes[component] = normalize_shape(shape)
        previous = component
    if at != end or len(shapes) > MAX_SHAPED_COMPONENTS:
        raise ValueError("GSHP shape arena capacity or trailing data")
    return shapes


def _shape_cell_affine(shape: dict[str, Any], triangle: list[int]) -> list[float]:
    a, b, c = (shape["points"][i] for i in triangle)
    sx, sy, ux, uy = (_f32(b[0]-a[0]), _f32(b[1]-a[1]), _f32(c[0]-a[0]), _f32(c[1]-a[1]))
    tx, ty, vx, vy = (_f32(b[2]-a[2]), _f32(b[3]-a[3]), _f32(c[2]-a[2]), _f32(c[3]-a[3]))
    d = _f32(_f32(sx*uy)-_f32(sy*ux))
    f = [_f32(_f32(_f32(tx*uy)-_f32(vx*sy))/d), _f32(_f32(_f32(vx*sx)-_f32(tx*ux))/d), 0.,
         _f32(_f32(_f32(ty*uy)-_f32(vy*sy))/d), _f32(_f32(_f32(vy*sx)-_f32(ty*ux))/d), 0.]
    f[2] = _f32(_f32(a[2]-_f32(f[0]*a[0]))-_f32(f[1]*a[1]))
    f[5] = _f32(_f32(a[3]-_f32(f[3]*a[0]))-_f32(f[4]*a[1]))
    return f


def _shape_split_line(shape: dict[str, Any], start: tuple[float, float], end: tuple[float, float]) -> list[dict[str, Any]]:
    """Mirror the portable C splitter, including float32 cut deduplication."""
    if any(not -1e-5 <= v <= 1 + 1e-5 for v in (*start, *end)):
        raise ValueError("shape source line outside normalized cage")
    # The corner of a turned piece can round to just outside its own cage.
    start, end = ([min(max(v, 0.), 1.) for v in point] for point in (start, end))
    if start == end:
        return []
    x0, y0 = start
    dx, dy = end[0]-x0, end[1]-y0
    cuts = [0., 1.]
    def cross(ax, ay, bx, by):
        return ax*by-ay*bx
    def cut(value):
        if 0 < value < 1:
            value = _f32(value)
            if not any(abs(value-old) <= 1e-6 for old in cuts):
                cuts.append(value)
    for triangle in shape["triangles"]:
        for i in range(3):
            a, b = shape["points"][triangle[i]], shape["points"][triangle[(i+1)%3]]
            ex, ey, qx, qy = b[0]-a[0], b[1]-a[1], a[0]-x0, a[1]-y0
            det = cross(dx,dy,ex,ey)
            if det:
                t, u = cross(qx,qy,ex,ey)/det, cross(qx,qy,dx,dy)/det
                if -1e-6 <= u <= 1+1e-6:
                    cut(t)
            elif cross(qx,qy,dx,dy) == 0:
                if abs(dx) >= abs(dy):
                    cut(qx/dx);cut((b[0]-x0)/dx)
                else:
                    cut(qy/dy);cut((b[1]-y0)/dy)
    cuts.sort()
    if len(cuts)-1 > SHAPE_RESERVED_LINES:
        raise ValueError("shape segment capacity exceeded")
    def point(t):
        return (_f32(x0+_f32(_f32(end[0]-x0)*t)), _f32(y0+_f32(_f32(end[1]-y0)*t)))
    segments = []
    for t0, t1 in zip(cuts, cuts[1:]):
        midpoint = point(_f32(_f32(t0+t1)*.5))
        affine = None
        for triangle in shape["triangles"]:
            a,b,c = (shape["points"][i] for i in triangle)
            def area(a,b,c):
                return _f32(_f32(_f32(b[0]-a[0])*_f32(c[1]-a[1]))-_f32(_f32(b[1]-a[1])*_f32(c[0]-a[0])))
            d = area(a,b,c)
            w0,w1 = _f32(area(midpoint,b,c)/d),_f32(area(a,midpoint,c)/d)
            w2 = _f32(_f32(1.-w0)-w1)
            if min(w0,w1,w2) >= -1e-6:
                affine = _shape_cell_affine(shape,triangle)
                break
        if affine is None:
            raise ValueError("shape line has no containing cell")
        def mapped(t):
            x,y = point(t)
            return (_f32(_f32(_f32(affine[0]*x)+_f32(affine[1]*y))+affine[2]),
                    _f32(_f32(_f32(affine[3]*x)+_f32(affine[4]*y))+affine[5]))
        a,b = mapped(t0),mapped(t1)
        segments.append({"t0":t0,"t1":t1,"x0":a[0],"y0":a[1],"x1":b[0],"y1":b[1],
                         "jacobian":[affine[i] for i in (0,1,3,4)]})
    return segments



def load_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with path.open() as handle:
        for line_no, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                event = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSONL event") from exc
            if isinstance(event, dict):
                events.append(event)
    return events


def load_build_summary(path: Path) -> dict[str, Any]:
    try:
        summary = json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise ValueError(f"meta-stage build summary not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"meta-stage build summary is not valid JSON: {path}") from exc
    if not isinstance(summary, dict):
        raise ValueError(f"meta-stage build summary {path} must be a JSON object")
    summary["_summary_path"] = str(path.resolve())
    return summary


def _count_value(counts: dict[str, Any], key: str) -> int | None:
    value = counts.get(key)
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def expected_counts_from_summary(
    build_summary: dict[str, Any],
    *,
    stage_index: int | None = None,
    stage_id: str | None = None,
) -> tuple[int | None, dict[str, int], dict[str, Any] | None]:
    stages = build_summary.get("stages")
    if not isinstance(stages, list) or not stages:
        raise ValueError("meta-stage build summary must contain a non-empty stages list")

    matches: list[dict[str, Any]] = []
    for raw_stage in stages:
        if not isinstance(raw_stage, dict):
            continue
        if stage_index is not None and raw_stage.get("index") != stage_index:
            continue
        if stage_id is not None and raw_stage.get("id") != stage_id:
            continue
        matches.append(raw_stage)
    if not matches:
        selector = f"stage_index={stage_index!r}, stage_id={stage_id!r}"
        raise ValueError(f"meta-stage build summary has no stage matching {selector}")
    if len(matches) > 1:
        selector = f"stage_index={stage_index!r}, stage_id={stage_id!r}"
        raise ValueError(f"meta-stage build summary has multiple stages matching {selector}")

    stage = matches[0]
    counts = stage.get("counts")
    if not isinstance(counts, dict):
        raise ValueError("selected meta-stage build summary stage has no counts object")
    selected_index = stage.get("index")
    resolved_stage_index = selected_index if isinstance(selected_index, int) else stage_index
    expected_counts: dict[str, int] = {}
    for summary_key, expected_key in (
        ("components", "component_count"),
        ("visuals", "visual_count"),
        ("lines", "line_count"),
        ("motions", "motion_count"),
        ("spawns", "spawn_count"),
        ("respawns", "respawn_count"),
    ):
        value = _count_value(counts, summary_key)
        if value is not None:
            expected_counts[expected_key] = value
    return resolved_stage_index, expected_counts, selected_stage_summary(
        build_summary,
        stage,
    )


def selected_stage_summary(
    build_summary: dict[str, Any],
    stage: dict[str, Any],
) -> dict[str, Any] | None:
    if isinstance(stage.get("binding_manifest"), dict) and isinstance(stage.get("components"), list):
        return stage
    summary_file = stage.get("summary_file")
    if not isinstance(summary_file, dict):
        return stage if isinstance(stage.get("stage"), dict) else None
    summary_path_value = summary_file.get("path")
    if not isinstance(summary_path_value, str) or not summary_path_value:
        return None
    summary_path = Path(summary_path_value).expanduser()
    if not summary_path.is_absolute():
        source_path = build_summary.get("_summary_path")
        if isinstance(source_path, str) and source_path:
            summary_path = Path(source_path).parent / summary_path
    if not summary_path.is_file():
        return stage if isinstance(stage.get("stage"), dict) else None
    payload = json.loads(summary_path.read_text())
    if isinstance(payload, dict):
        payload["_summary_path"] = str(summary_path.resolve())
        return payload
    return stage if isinstance(stage.get("stage"), dict) else None


def runtime_collision_layout(stage_summary: dict[str, Any] | None) -> dict[str, Any] | None:
    """Predict installed joints/clone reserves from the exact, SHA-checked GRCS.

    Package vertex/line counts describe authored data. Runtime duplicates shared
    vertices per joint and reserves bounded clone geometry for the editor.
    """
    if stage_summary is None or not stage_summary.get("_summary_path"):
        return None
    summary_path = Path(stage_summary["_summary_path"])
    package_path = summary_path.with_name(summary_path.name.removesuffix(".summary.json"))
    if package_path.suffix != ".grcs" or not package_path.is_file():
        if (stage_summary.get("runtime_editor") or {}).get("enabled"):
            raise ValueError(f"editor runtime verification requires GRCS package: {package_path}")
        return None
    data = package_path.read_bytes()
    expected_sha1 = stage_summary.get("package_sha1")
    if not expected_sha1 or hashlib.sha1(data).hexdigest() != expected_sha1:
        raise ValueError(f"GRCS package does not match build summary SHA1: {package_path}")
    header = struct.unpack_from(">4sHHI12H12I", data)
    if header[0] != b"GRCS" or header[1] not in (5, 6, 7) or header[2] != 84 or header[3] != len(data):
        raise ValueError(f"unsupported or invalid GRCS package: {package_path}")
    component_count, _, vertex_count, line_count = header[4:8]
    components = [struct.unpack_from(">IIIHHHHHHfffIHHIIffHH", data, header[17] + i * 64)
                  for i in range(component_count)]
    lines = [struct.unpack_from(">HHHHhhHH", data, header[20] + i * 16)
             for i in range(line_count)]
    if (component_count > MAX_RUNTIME_COMPONENTS
            or not 0 < vertex_count <= MAX_PACKAGE_VERTICES
            or not 0 < line_count <= MAX_PACKAGE_LINES):
        raise ValueError("GRCS package exceeds the installed runtime capacities")
    if any(line[6] != 0xFFFF and line[6] >= component_count for line in lines):
        raise ValueError("GRCS collision line has an invalid component owner")
    if any(v >= vertex_count for line in lines for v in line[:2]):
        raise ValueError("GRCS collision line has an invalid vertex")
    owned = {i: [j for j, line in enumerate(lines) if line[6] == i]
             for i in range(component_count)}
    def vertices(ids: list[int]) -> set[int]:
        return {v for line_id in ids for v in lines[line_id][:2]}
    component_joints = {i for i, component in enumerate(components)
                        if component[7] and (component[4] & FLAG_EDITOR_WRAPPER or component[8] != 0xFFFF)}
    joints = [(i, owned[i]) for i in sorted(component_joints)]
    residual = [i for i, line in enumerate(lines) if line[6] not in component_joints]
    if residual:
        joints.append((None, residual))
    vertex_total = sum(len(vertices(ids)) for _, ids in joints)
    if vertex_total > MAX_RUNTIME_VERTICES or len(joints) > MAX_RUNTIME_JOINTS:
        raise ValueError("GRCS per-joint geometry exceeds the installed runtime capacities")

    # grCustomMetaReserveClonePool reserves interchangeable slots. Each slot
    # fits the largest editable component, rather than copying a prototype's
    # existing line groups. Unassigned slots have placeholder dynamic lines.
    max_clone_vertices, max_clone_lines = 2, 1
    for i, component in enumerate(components):
        if component[4] & FLAG_EDITOR_WRAPPER:
            if i in component_joints:
                max_clone_vertices = max(max_clone_vertices, len(vertices(owned[i])))
            max_clone_lines = max(max_clone_lines, component[7])
    clone_count = min(
        MAX_RUNTIME_CLONES,
        (MAX_RUNTIME_VERTICES - vertex_total) // max_clone_vertices,
        (MAX_RUNTIME_LINES - line_count) // max_clone_lines,
        MAX_RUNTIME_JOINTS - len(joints),
    )
    vertex_total += clone_count * max_clone_vertices
    package_to_runtime: dict[int, int] = {}
    runtime_lines = 0
    for kind in (1, 2, 4, 8, 0):
        for component_index, ids in joints:
            for line_id in ids:
                line_kind = lines[line_id][2] & 0xF
                # grCustomMetaLineMatchesRuntimeKind makes every independent
                # component joint dynamic so edits can rotate/mirror its lines.
                runtime_kind = (0 if component_index is not None
                                else line_kind if line_kind in (1, 2, 4, 8) else 0)
                if runtime_kind != kind:
                    continue
                package_to_runtime[line_id] = runtime_lines
                runtime_lines += 1
        if kind == 0:
            runtime_lines += clone_count * max_clone_lines
    result = {
        "collision_vertex_count": vertex_total,
        "collision_line_count": runtime_lines,
        "collision_joint_count": len(joints) + clone_count,
        "clone_capacity": clone_count,
        # This is the package's editable source set, including hidden palette
        # prototypes. Runtime clones have separate registration and do not add
        # to grCustomMetaRuntimeRegisteredWrapperCount.
        "expected_wrapper_count": sum(bool(c[4] & FLAG_EDITOR_WRAPPER) for c in components),
        "package_to_runtime": package_to_runtime,
        "effective_materials": {i: lines[ids[0]][3] & 0xFF for i, ids in owned.items() if ids},
    }

    collision_kinds = _collision_kind_records(data, header)
    if collision_kinds:
        result["collision_kinds"] = collision_kinds
    shapes = _shape_records(data, header)
    if not shapes:
        return result
    package_vertices = [struct.unpack_from(">ff", data, header[19]+i*8) for i in range(vertex_count)]
    visuals = [struct.unpack_from(">HHIIfffIHH", data, header[18]+i*32) for i in range(header[5])]
    shape_components: dict[int, dict[str, Any]] = {}
    by_line: dict[int, list[dict[str, Any]]] = {}
    for owner, shape in shapes.items():
        component = components[owner]
        forced_kinds = {entry["line_id"]: (1, 2, 8, 4)[entry["kind"] - 1]
                        for entry in collision_kinds.get(owner, [])}
        if owner not in component_joints or not component[4] & FLAG_EDITOR_WRAPPER:
            raise ValueError("authored shape lacks an editable runtime joint")
        x, y, rotation, sx, sy = component[9], component[10], component[11], component[17], component[18]
        if not sx > 0 or not sy > 0:
            raise ValueError("invalid authored shape scale")
        angle = _f32(rotation * _f32(0.01745329252))
        c, sn = _f32(math.cos(angle)), _f32(math.sin(angle))
        def local(vertex):
            vx,vy = vertex
            if component[8] == 0xFFFF:
                vx,vy = _f32(vx-x),_f32(vy-y)
            return (_f32(_f32(_f32(vx*c)+_f32(vy*sn))/sx),
                    _f32(_f32(_f32(-vx*sn)+_f32(vy*c))/sy))
        local_points = {v:local(package_vertices[v]) for v in vertices(owned[owner])}
        left,right = min(p[0] for p in local_points.values()),max(p[0] for p in local_points.values())
        bottom,top = min(p[1] for p in local_points.values()),max(p[1] for p in local_points.values())
        if right-left < .0001 or top-bottom < .0001:
            if component[5] >= len(visuals):
                raise ValueError("collapsed shape bounds require a visual")
            visual = visuals[component[5]]
            if right-left < .0001:
                right = _f32(_f32(visual[4]*.5)/sx);left=-right
            if top-bottom < .0001:
                top = _f32(_f32(visual[5]*.5)/sy);bottom=-top
        width,height = _f32(right-left),_f32(top-bottom)
        if not width > 0 or not height > 0:
            raise ValueError("invalid shape cage dimensions")
        active_lines, inner_vertices = 0, 0
        active_original_vertices: set[int] = set()
        for package_id in owned[owner]:
            line = lines[package_id]
            by_line[package_id] = []
            if line[2]&0x80 or package_vertices[line[0]] == package_vertices[line[1]]:
                continue
            a,b = local_points[line[0]],local_points[line[1]]
            parts = _shape_split_line(shape,(_f32(_f32(a[0]-left)/width),_f32(_f32(a[1]-bottom)/height)),
                                      (_f32(_f32(b[0]-left)/width),_f32(_f32(b[1]-bottom)/height)))
            if not parts:
                raise ValueError("nonempty source line collapsed in shape cage")
            active_original_vertices.update(line[:2]);inner_vertices += len(parts)-1
            for part in parts:
                def world(px,py):
                    lx,ly = _f32(_f32(left+_f32(px*width))*sx),_f32(_f32(bottom+_f32(py*height))*sy)
                    return (_f32(x+_f32(_f32(c*lx)-_f32(sn*ly))), _f32(y+_f32(_f32(sn*lx)+_f32(c*ly))))
                a,b = world(part["x0"],part["y0"]),world(part["x1"],part["y1"])
                normal = {1:(0,1),2:(0,-1),4:(1,0),8:(-1,0)}.get(line[2]&15)
                if normal is None:
                    raise ValueError("shape source line has invalid collision kind")
                nx,ny=normal
                nx,ny=(nx*c+ny*sn)*sx,(-nx*sn+ny*c)*sy
                j=part["jacobian"]
                j=[j[0],j[1]*width/height,j[2]*height/width,j[3]]
                determinant=j[0]*j[3]-j[1]*j[2]
                nx,ny=(j[3]*nx-j[2]*ny)/determinant,(-j[1]*nx+j[0]*ny)/determinant
                nx,ny=c*nx/sx-sn*ny/sy,sn*nx/sx+c*ny/sy
                kind=(1 if ny>=0 else 2) if abs(ny)>=abs(nx) else (4 if nx>=0 else 8)
                kind = forced_kinds.get(package_id, kind)
                if package_id in forced_kinds and ((kind == 1 and a[0] > b[0]) or
                    (kind == 2 and a[0] < b[0]) or (kind == 8 and a[1] > b[1]) or (kind == 4 and a[1] < b[1])):
                    a, b = b, a
                by_line[package_id].append({"line_id":runtime_lines+active_lines,"x0":a[0],"y0":a[1],
                                           "x1":b[0],"y1":b[1],"kind":kind,"t0":part["t0"],"t1":part["t1"]})
                active_lines += 1
        active_vertices=len(active_original_vertices)+inner_vertices
        if active_lines>SHAPE_RESERVED_LINES or active_vertices>SHAPE_RESERVED_VERTICES:
            raise ValueError("authored shape exceeds per-component collision arena")
        shape_components[owner]={"line_start":runtime_lines,"vertex_start":vertex_total,
            "line_count":active_lines,"vertex_count":active_vertices,
            "joint_index":next(i for i,(index,_) in enumerate(joints) if index==owner),
            "bounds":{"left":left,"right":right,"bottom":bottom,"top":top}}
        runtime_lines += SHAPE_RESERVED_LINES;vertex_total += SHAPE_RESERVED_VERTICES
    result.update(collision_vertex_count=vertex_total,collision_line_count=runtime_lines,
                  shape_components=shape_components,shape_segments_by_package_line=by_line)
    return result


def stable_u32(value: object) -> int:
    digest = hashlib.sha1(str(value).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


def binding_flags(binding: dict[str, Any]) -> int:
    flags = 0
    visual = binding.get("visual")
    collision = binding.get("collision")
    authored_flags = binding.get("flags")
    if isinstance(visual, dict) and visual.get("enabled") is True:
        flags |= FLAG_VISUAL_ENABLED
    if isinstance(collision, dict) and collision.get("enabled") is True:
        flags |= FLAG_COLLISION_ENABLED
    if isinstance(authored_flags, dict):
        if authored_flags.get("drop_through") is True:
            flags |= FLAG_DROP_THROUGH
        if authored_flags.get("ledge_grab") is True:
            flags |= FLAG_LEDGE_GRAB
        if authored_flags.get("decorative") is True:
            flags |= FLAG_DECORATIVE
        if authored_flags.get("techable") is False:
            flags |= FLAG_NON_TECHABLE
    if isinstance(visual, dict) and isinstance(visual.get("wrapper_locator"), dict):
        flags |= FLAG_EDITOR_WRAPPER
    return flags


def editor_component_flags(component: dict[str, Any]) -> int:
    flags = component.get("flags")
    result = (
        FLAG_EDITOR_PALETTE
        if isinstance(flags, dict) and flags.get("editor_palette") is True
        else 0
    )
    if component.get("editor_category") == "bases":
        result |= FLAG_EDITOR_BASE
    elif component.get("editor_category") == "walls":
        result |= FLAG_EDITOR_WALL
    elif component.get("editor_category") == "hazards":
        result |= FLAG_EDITOR_HAZARD
    return result


def expected_binding_sample(
    stage_summary: dict[str, Any] | None,
    *,
    sample_count: int | None,
) -> list[dict[str, Any]]:
    if stage_summary is None:
        return []
    manifest = stage_summary.get("binding_manifest")
    components = stage_summary.get("components")
    if not isinstance(manifest, dict) or not isinstance(components, list):
        return []
    bindings = manifest.get("bindings")
    if not isinstance(bindings, list):
        return []
    components_by_index = {
        component.get("index"): component
        for component in components
        if isinstance(component, dict)
    }
    limit = len(bindings) if sample_count is None else min(sample_count, len(bindings))
    expected: list[dict[str, Any]] = []
    layout = runtime_collision_layout(stage_summary)
    for raw_binding in bindings[:limit]:
        if not isinstance(raw_binding, dict):
            continue
        component_index = raw_binding.get("component_index")
        component = components_by_index.get(component_index)
        if not isinstance(component, dict):
            continue
        visual = raw_binding.get("visual")
        collision = raw_binding.get("collision")
        motion = raw_binding.get("motion")
        material = raw_binding.get("material")
        transform = component.get("transform")
        if not all(
            isinstance(item, dict)
            for item in (visual, collision, motion, material, transform)
        ):
            continue
        expected.append(
            {
                "index": int(component_index),
                "readable": True,
                "component_id": str(raw_binding.get("component_id")),
                "id_hash": f"0x{stable_u32(raw_binding.get('component_id')):08x}",
                "kind": COMPONENT_KIND_IDS.get(str(raw_binding.get("kind")), 1),
                "flags": binding_flags(raw_binding) | editor_component_flags(component),
                "visual_binding_index": visual.get("binding_index"),
                "collision_start": collision.get("start"),
                "collision_count": int(collision.get("count", 0) or 0),
                "motion_index": motion.get("index"),
                "material": (layout["effective_materials"].get(component_index, 0) if layout else int(material.get("id", 0) or 0)),
                "authored_material": int(material.get("id", 0) or 0),
                "x": float(transform.get("x", 0.0) or 0.0),
                "y": float(transform.get("y", 0.0) or 0.0),
                "rotation": float(transform.get("rotation", 0.0) or 0.0),
            }
        )
    return expected


def expected_visual_sample(
    stage_summary: dict[str, Any] | None,
    *,
    sample_count: int | None,
) -> list[dict[str, Any]]:
    if stage_summary is None:
        return []
    visuals = stage_summary.get("visuals")
    if not isinstance(visuals, list):
        return []
    limit = len(visuals) if sample_count is None else min(sample_count, len(visuals))
    expected: list[dict[str, Any]] = []
    for raw_visual in visuals[:limit]:
        if not isinstance(raw_visual, dict):
            continue
        dimensions = raw_visual.get("dimensions")
        if not isinstance(dimensions, dict):
            continue
        expected.append(
            {
                "index": int(raw_visual.get("index", len(expected))),
                "readable": True,
                "component_index": int(raw_visual.get("component_index", 0) or 0),
                "kind": VISUAL_KIND_IDS.get(str(raw_visual.get("kind")), 2),
                "asset": str(raw_visual.get("asset")),
                "role": str(raw_visual.get("role")),
                "width": float(dimensions.get("width", 0.0) or 0.0),
                "height": float(dimensions.get("height", 0.0) or 0.0),
                "depth": float(dimensions.get("depth", 0.0) or 0.0),
                "color_rgba": str(raw_visual.get("color_rgba")),
                "flags": 0,
            }
        )
    return expected


def expected_line_binding_sample(
    stage_summary: dict[str, Any] | None,
    *,
    sample_count: int | None,
) -> tuple[list[dict[str, Any]], int]:
    if stage_summary is None:
        return [], 0
    counts = stage_summary.get("counts")
    components = stage_summary.get("components")
    manifest = stage_summary.get("binding_manifest")
    if not isinstance(counts, dict) or not isinstance(components, list):
        return [], 0
    bindings = manifest.get("bindings") if isinstance(manifest, dict) else None
    bindings_by_index = {
        binding.get("component_index"): binding
        for binding in bindings or []
        if isinstance(binding, dict)
    }
    line_count = _count_value(counts, "lines") or 0
    owners: dict[int, dict[str, Any]] = {}
    non_techable_line_count = 0
    for component in components:
        if not isinstance(component, dict):
            continue
        component_index = component.get("index")
        line_ids = component.get("collision_line_ids")
        flags = component.get("flags")
        if not isinstance(component_index, int) or not isinstance(line_ids, list):
            continue
        techable = not isinstance(flags, dict) or flags.get("techable") is not False
        binding = bindings_by_index.get(component_index)
        component_flags = binding_flags(binding) if isinstance(binding, dict) else 0
        component_flags |= editor_component_flags(component)
        for line_id in line_ids:
            if not isinstance(line_id, int) or isinstance(line_id, bool):
                continue
            owners[line_id] = {
                "component_index": component_index,
                "component_readable": True,
                "component_id": component.get("id"),
                "component_flags": component_flags,
                "techable": techable,
            }
            if not techable:
                non_techable_line_count += 1
    limit = line_count if sample_count is None else min(sample_count, line_count)
    expected: list[dict[str, Any]] = []
    for line_index in range(limit):
        owner = owners.get(line_index)
        expected.append(
            {
                "index": line_index,
                "readable": True,
                **(
                    owner
                    if owner is not None
                    else {
                        "component_index": None,
                        "component_readable": False,
                        "component_id": None,
                        "component_flags": 0,
                        "techable": True,
                    }
                ),
            }
        )
    return expected, non_techable_line_count


BOUND_KEYS = ("left", "right", "top", "bottom")


def expected_metadata_from_summary(
    stage_summary: dict[str, Any] | None,
) -> dict[str, dict[str, float]]:
    if stage_summary is None:
        return {}
    stage = stage_summary.get("stage")
    if not isinstance(stage, dict):
        return {}
    expected: dict[str, dict[str, float]] = {}
    for source_key, target_key in (
        ("camera_bounds", "camera_bounds"),
        ("blast_zone", "blast_zone"),
    ):
        raw_bounds = stage.get(source_key)
        if not isinstance(raw_bounds, dict):
            continue
        bounds: dict[str, float] = {}
        for key in BOUND_KEYS:
            value = raw_bounds.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                break
            bounds[key] = float(value)
        if len(bounds) == len(BOUND_KEYS):
            expected[target_key] = bounds
    return expected


def float_equal(actual: Any, expected: float, tolerance: float) -> bool:
    if isinstance(actual, bool) or not isinstance(actual, (int, float)):
        return False
    value = float(actual)
    return math.isfinite(value) and abs(value - expected) <= tolerance


def _bounds_from_payload(payload: dict[str, Any], key: str) -> dict[str, Any] | None:
    value = payload.get(key)
    return value if isinstance(value, dict) else None


def _bounds_failures(
    payload: dict[str, Any],
    *,
    expected_metadata: dict[str, dict[str, float]],
    metadata_float_tolerance: float,
) -> list[str]:
    failures: list[str] = []
    if "camera_bounds" not in expected_metadata:
        failures.append("selected meta-stage summary has no camera_bounds metadata")
    if "blast_zone" not in expected_metadata:
        failures.append("selected meta-stage summary has no blast_zone metadata")
    if failures:
        return failures

    if payload.get("package_metadata_readable") is not True:
        failures.append(
            f"package_metadata_readable {payload.get('package_metadata_readable')!r} is not true"
        )
    if payload.get("stage_info_readable") is not True:
        failures.append(f"stage_info_readable {payload.get('stage_info_readable')!r} is not true")

    comparisons = (
        ("package_camera_bounds", expected_metadata["camera_bounds"]),
        ("applied_camera_bounds", expected_metadata["camera_bounds"]),
        ("package_blast_zone", expected_metadata["blast_zone"]),
        ("applied_blast_zone", expected_metadata["blast_zone"]),
    )
    for payload_key, expected_bounds in comparisons:
        actual_bounds = _bounds_from_payload(payload, payload_key)
        if actual_bounds is None:
            failures.append(f"{payload_key} is not an object")
            continue
        for key in BOUND_KEYS:
            expected_value = expected_bounds[key]
            actual_value = actual_bounds.get(key)
            if not float_equal(actual_value, expected_value, metadata_float_tolerance):
                failures.append(
                    f"{payload_key}.{key} {actual_value!r} != expected {expected_value!r}"
                )
    return failures


def _payload_matches_selector(
    payload: dict[str, Any],
    *,
    stage_index: int | None,
    require_active: bool,
) -> bool:
    if stage_index is not None and payload.get("selected_stage_index") != stage_index:
        return False
    if require_active and payload.get("active") is not True:
        return False
    return True


def _compact_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "active": payload.get("active"),
        "selected_stage_index": payload.get("selected_stage_index"),
        "component_count": payload.get("component_count"),
        "visual_count": payload.get("visual_count"),
        "line_count": payload.get("line_count"),
        "motion_count": payload.get("motion_count"),
        "spawn_count": payload.get("spawn_count"),
        "respawn_count": payload.get("respawn_count"),
        "collision_installed": payload.get("collision_installed"),
        "collision_installed_raw": payload.get("collision_installed_raw"),
        "collision_vertex_count": payload.get("collision_vertex_count"),
        "collision_line_count": payload.get("collision_line_count"),
        "collision_joint_count": payload.get("collision_joint_count"),
        "editable_count": payload.get("editable_count"),
        "registered_wrapper_count": payload.get("registered_wrapper_count"),
        "package_header_valid": payload.get("package_header_valid"),
        "package_component_count": payload.get("package_component_count"),
        "package_visual_count": payload.get("package_visual_count"),
        "package_line_count": payload.get("package_line_count"),
        "package_motion_count": payload.get("package_motion_count"),
        "package_metadata_readable": payload.get("package_metadata_readable"),
        "stage_info_readable": payload.get("stage_info_readable"),
        "package_camera_bounds": payload.get("package_camera_bounds"),
        "package_blast_zone": payload.get("package_blast_zone"),
        "applied_camera_bounds": payload.get("applied_camera_bounds"),
        "applied_blast_zone": payload.get("applied_blast_zone"),
        "binding_sample_count": payload.get("binding_sample_count"),
        "line_binding_sample_count": payload.get("line_binding_sample_count"),
        "non_techable_line_count": payload.get("non_techable_line_count"),
        "visual_sample_count": payload.get("visual_sample_count"),
    }


def _visual_sample_failures(
    payload: dict[str, Any],
    *,
    min_visual_sample_count: int,
    expected_visuals: list[dict[str, Any]],
    visual_float_tolerance: float,
) -> list[str]:
    failures: list[str] = []
    sample_count = payload.get("visual_sample_count")
    visuals = payload.get("visual_bindings")
    if not isinstance(sample_count, int) or isinstance(sample_count, bool):
        failures.append(f"visual_sample_count {sample_count!r} is not an integer")
        return failures
    if sample_count < min_visual_sample_count:
        failures.append(
            f"visual_sample_count {sample_count} < required {min_visual_sample_count}"
        )
    if not isinstance(visuals, list):
        failures.append("visual_bindings is not a list")
        return failures
    if len(visuals) != sample_count:
        failures.append(
            f"visual_bindings length {len(visuals)} != visual_sample_count {sample_count}"
        )
    if expected_visuals and len(visuals) < len(expected_visuals):
        failures.append(
            f"visual_bindings length {len(visuals)} < expected visual sample {len(expected_visuals)}"
        )

    for position, raw_visual in enumerate(visuals):
        if not isinstance(raw_visual, dict):
            failures.append(f"visual_bindings[{position}] is not an object")
            continue
        if raw_visual.get("readable") is not True:
            failures.append(f"visual_bindings[{position}] is not readable")
        if raw_visual.get("index") != position:
            failures.append(
                f"visual_bindings[{position}].index {raw_visual.get('index')!r} "
                f"!= expected {position}"
            )
        if position < len(expected_visuals):
            expected = expected_visuals[position]
            for key in (
                "index",
                "readable",
                "component_index",
                "kind",
                "asset",
                "role",
                "color_rgba",
                "flags",
            ):
                if raw_visual.get(key) != expected.get(key):
                    failures.append(
                        f"visual_bindings[{position}].{key} "
                        f"{raw_visual.get(key)!r} != expected {expected.get(key)!r}"
                    )
            for key in ("width", "height", "depth"):
                if not float_equal(
                    raw_visual.get(key),
                    float(expected[key]),
                    visual_float_tolerance,
                ):
                    failures.append(
                        f"visual_bindings[{position}].{key} "
                        f"{raw_visual.get(key)!r} != expected {expected[key]!r}"
                    )
    return failures


def _binding_sample_failures(
    payload: dict[str, Any],
    *,
    min_binding_sample_count: int,
    require_motion_binding: bool,
    expected_motion_count: int | None,
    expected_bindings: list[dict[str, Any]],
    binding_float_tolerance: float,
) -> list[str]:
    failures: list[str] = []
    sample_count = payload.get("binding_sample_count")
    bindings = payload.get("component_bindings")
    if not isinstance(sample_count, int) or isinstance(sample_count, bool):
        failures.append(f"binding_sample_count {sample_count!r} is not an integer")
        return failures
    if sample_count < min_binding_sample_count:
        failures.append(
            f"binding_sample_count {sample_count} < required {min_binding_sample_count}"
        )
    if not isinstance(bindings, list):
        failures.append("component_bindings is not a list")
        return failures
    if len(bindings) != sample_count:
        failures.append(
            f"component_bindings length {len(bindings)} != binding_sample_count {sample_count}"
        )
    if expected_bindings and len(bindings) < len(expected_bindings):
        failures.append(
            f"component_bindings length {len(bindings)} < expected binding sample {len(expected_bindings)}"
        )

    observed_motion_binding = False
    for position, raw_binding in enumerate(bindings):
        if not isinstance(raw_binding, dict):
            failures.append(f"component_bindings[{position}] is not an object")
            continue
        if raw_binding.get("readable") is not True:
            failures.append(f"component_bindings[{position}] is not readable")
        if raw_binding.get("index") != position:
            failures.append(
                f"component_bindings[{position}].index {raw_binding.get('index')!r} "
                f"!= expected {position}"
            )
        visual_index = raw_binding.get("visual_binding_index")
        if visual_index is not None and visual_index != position:
            failures.append(
                f"component_bindings[{position}].visual_binding_index {visual_index!r} "
                f"!= expected {position} or null"
            )
        collision_count = raw_binding.get("collision_count")
        collision_start = raw_binding.get("collision_start")
        if not isinstance(collision_count, int) or isinstance(collision_count, bool):
            failures.append(
                f"component_bindings[{position}].collision_count {collision_count!r} "
                "is not an integer"
            )
        elif collision_count > 0 and not isinstance(collision_start, int):
            failures.append(
                f"component_bindings[{position}].collision_start {collision_start!r} "
                "is not an integer for a collision-bearing component"
            )
        motion_index = raw_binding.get("motion_index")
        if motion_index is not None:
            observed_motion_binding = True
            if not isinstance(motion_index, int) or isinstance(motion_index, bool):
                failures.append(
                    f"component_bindings[{position}].motion_index {motion_index!r} "
                    "is not an integer or null"
                )
        if position < len(expected_bindings):
            expected = expected_bindings[position]
            for key in (
                "index",
                "readable",
                "component_id",
                "id_hash",
                "kind",
                "flags",
                "visual_binding_index",
                "collision_start",
                "collision_count",
                "motion_index",
                "material",
            ):
                if raw_binding.get(key) != expected.get(key):
                    failures.append(
                        f"component_bindings[{position}].{key} "
                        f"{raw_binding.get(key)!r} != expected {expected.get(key)!r}"
                    )
            authored_surface = raw_binding.get("authored_surface")
            if isinstance(authored_surface, dict) and authored_surface.get("material") != expected.get("authored_material"):
                failures.append(f"component_bindings[{position}].authored_surface.material {authored_surface.get('material')!r} != expected {expected.get('authored_material')!r}")
            for key in ("x", "y", "rotation"):
                if not float_equal(raw_binding.get(key), float(expected[key]), binding_float_tolerance):
                    failures.append(
                        f"component_bindings[{position}].{key} "
                        f"{raw_binding.get(key)!r} != expected {expected[key]!r}"
                    )

    if require_motion_binding:
        if expected_motion_count == 0:
            failures.append("require_motion_binding was set but expected motion_count is 0")
        elif not observed_motion_binding:
            failures.append("no sampled component reported a motion binding")
    return failures


def _line_binding_sample_failures(
    payload: dict[str, Any],
    *,
    min_line_binding_sample_count: int,
    expected_lines: list[dict[str, Any]],
    expected_non_techable_line_count: int,
) -> list[str]:
    failures: list[str] = []
    sample_count = payload.get("line_binding_sample_count")
    lines = payload.get("line_bindings")
    if not isinstance(sample_count, int) or isinstance(sample_count, bool):
        return [f"line_binding_sample_count {sample_count!r} is not an integer"]
    if sample_count < min_line_binding_sample_count:
        failures.append(
            f"line_binding_sample_count {sample_count} < required {min_line_binding_sample_count}"
        )
    if not isinstance(lines, list):
        failures.append("line_bindings is not a list")
        return failures
    if len(lines) != sample_count:
        failures.append(
            f"line_bindings length {len(lines)} != line_binding_sample_count {sample_count}"
        )
    if expected_lines and len(lines) < len(expected_lines):
        failures.append(
            f"line_bindings length {len(lines)} < expected line sample {len(expected_lines)}"
        )
    observed_non_techable = payload.get("non_techable_line_count")
    if observed_non_techable != expected_non_techable_line_count:
        failures.append(
            f"non_techable_line_count {observed_non_techable!r} != expected "
            f"{expected_non_techable_line_count}"
        )
    for position, raw_line in enumerate(lines):
        if not isinstance(raw_line, dict):
            failures.append(f"line_bindings[{position}] is not an object")
            continue
        if position >= len(expected_lines):
            continue
        expected = expected_lines[position]
        for key in (
            "index",
            "readable",
            "component_index",
            "component_readable",
            "component_id",
            "component_flags",
            "techable",
        ):
            if raw_line.get(key) != expected.get(key):
                failures.append(
                    f"line_bindings[{position}].{key} {raw_line.get(key)!r} "
                    f"!= expected {expected.get(key)!r}"
                )
    return failures


def _runtime_installation_candidates(
    candidates: list[dict[str, Any]], layout: dict[str, Any],
    expected_counts: dict[str, int],
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Require complete visual registration after a monotonic loading prefix.

    Native collision installation precedes wrapper registration, even for
    ordinary unreshaped templates. Authored shapes also reserve one exact arena
    chunk each. Counts come from the SHA-verified GRCS; no geometry growth is
    allowed during registration unless that package contains authored shapes.
    """
    shape_count = len(layout.get("shape_components", {}))
    subject = "authored shape" if shape_count else "visual wrapper"
    wrappers = layout["expected_wrapper_count"]
    final_vertices = layout["collision_vertex_count"]
    final_lines = layout["collision_line_count"]
    base_vertices = final_vertices - shape_count * SHAPE_RESERVED_VERTICES
    base_lines = final_lines - shape_count * SHAPE_RESERVED_LINES
    stable, prefix, failures = [], [], []
    last_chunks = last_wrappers = 0
    began = False
    for row in candidates:
        frame = row.get("frame")
        if row.get("collision_installed") is not True:
            if began:
                failures.append(f"{subject} collision installation regressed at frame {frame}")
            continue
        began = True
        vertices = row.get("collision_vertex_count")
        lines = row.get("collision_line_count")
        registered = row.get("registered_wrapper_count")
        valid_integers = all(isinstance(v, int) and not isinstance(v, bool)
                             for v in (vertices, lines, registered, row.get("editable_count")))
        exact = (valid_integers and vertices == final_vertices and lines == final_lines
                 and registered == wrappers
                 and row.get("editable_count") == wrappers
                 and row.get("collision_joint_count") == layout["collision_joint_count"])
        if exact:
            stable.append(row)
            continue
        if stable:
            failures.append(f"{subject} runtime counts or wrappers regressed at frame {frame}")
            continue
        if valid_integers:
            vertex_delta, line_delta = vertices - base_vertices, lines - base_lines
            chunks = vertex_delta // SHAPE_RESERVED_VERTICES
            paired = (vertex_delta >= 0 and line_delta >= 0
                      and vertex_delta % SHAPE_RESERVED_VERTICES == 0
                      and line_delta == chunks * SHAPE_RESERVED_LINES
                      and last_chunks <= chunks <= shape_count)
        else:
            chunks, paired = -1, False
        unchanged_counts = all(row.get(key) == value for key, value in expected_counts.items()
                               if key not in ("collision_vertex_count", "collision_line_count"))
        package_counts = all(row.get("package_" + key) == expected_counts[key]
                             for key in ("component_count", "visual_count", "line_count", "motion_count")
                             if key in expected_counts)
        initializing = (paired and unchanged_counts and package_counts
                        and last_wrappers <= registered < wrappers
                        and row.get("editable_count") == wrappers
                        and row.get("motion_frame") == 0
                        and row.get("package_header_valid") is True
                        and row.get("collision_joint_count") == layout["collision_joint_count"])
        if not initializing:
            failures.append(
                f"invalid {subject} initialization prefix at frame {frame}: "
                f"collision_vertex_count={vertices!r}, collision_line_count={lines!r}, "
                f"registered_wrapper_count={registered!r}, expected wrappers={wrappers}"
            )
            continue
        last_chunks, last_wrappers = chunks, registered
        prefix.append({key: row.get(key) for key in (
            "frame", "collision_vertex_count", "collision_line_count",
            "collision_joint_count", "registered_wrapper_count", "motion_frame")})
    if not stable:
        failures.append(f"{subject} initialization never reached exact collision counts and complete wrappers")
    return stable, failures, {"ignored_initialization_rows": prefix,
        "ready_frame": stable[0].get("frame") if stable else None,
        "expected_wrapper_count": wrappers}


def _new_panic_contexts(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Find newly saved HSD panics without treating stale contexts as crashes.

    HSD keeps its debug OSContext after a panic, including in savestates. Its
    first readable value is therefore a baseline, not evidence of a new panic.
    The backtrace is read from guest stack memory which can later be reused;
    only the saved registers identify a newly captured context.
    """
    baseline: tuple[int, ...] | None = None
    panics: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") == "savestate.loaded":
            baseline = None
            continue
        if event.get("kind") != "hsd_heap.state":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict) or payload.get("panic_context_readable") is not True:
            continue
        context = payload.get("saved_panic_context")
        if not isinstance(context, dict):
            continue
        try:
            saved = tuple(int(context[key], 0) if isinstance(context[key], str)
                          else int(context[key]) for key in ("pc", "lr", "sp"))
        except (KeyError, TypeError, ValueError):
            continue
        if saved != (0, 0, 0) and not all(0x80000000 <= value < 0x81800000 for value in saved):
            continue
        if baseline is not None and saved != baseline and saved[0]:
            panics.append({"frame": event.get("frame"), **context})
        baseline = saved
    return panics


def verify_events(
    events: list[dict[str, Any]],
    *,
    build_summary: dict[str, Any] | None = None,
    stage_index: int | None = None,
    stage_id: str | None = None,
    expected_component_count: int | None = None,
    expected_line_count: int | None = None,
    expected_collision_vertex_count: int | None = None,
    expected_collision_line_count: int | None = None,
    expected_collision_joint_count: int | None = None,
    expected_motion_count: int | None = None,
    expected_spawn_count: int | None = None,
    expected_respawn_count: int | None = None,
    min_rows: int = 1,
    require_active: bool = True,
    require_package_header_valid: bool = True,
    require_collision_installed: bool = False,
    require_binding_sample: bool = False,
    min_binding_sample_count: int = 1,
    min_visual_sample_count: int | None = None,
    require_line_binding_sample: bool = False,
    min_line_binding_sample_count: int = 1,
    require_motion_binding: bool = False,
    binding_float_tolerance: float = 0.01,
    require_metadata_application: bool = False,
    metadata_float_tolerance: float = 0.01,
) -> dict[str, Any]:
    expected_counts: dict[str, int] = {}
    resolved_stage_index = stage_index
    stage_summary: dict[str, Any] | None = None
    if build_summary is not None:
        resolved_stage_index, expected_counts, stage_summary = expected_counts_from_summary(
            build_summary,
            stage_index=stage_index,
            stage_id=stage_id,
        )
    layout = runtime_collision_layout(stage_summary)
    if layout is not None:
        expected_counts.update({key: layout[key] for key in ("collision_vertex_count", "collision_line_count", "collision_joint_count")})
    explicit_counts = {
        "component_count": expected_component_count,
        "line_count": expected_line_count,
        "collision_vertex_count": expected_collision_vertex_count,
        "collision_line_count": expected_collision_line_count,
        "collision_joint_count": expected_collision_joint_count,
        "motion_count": expected_motion_count,
        "spawn_count": expected_spawn_count,
        "respawn_count": expected_respawn_count,
    }
    for key, value in explicit_counts.items():
        if value is not None:
            expected_counts[key] = value
    resolved_min_visual_sample_count = (
        min_binding_sample_count
        if min_visual_sample_count is None
        else min_visual_sample_count
    )
    expected_bindings = expected_binding_sample(
        stage_summary,
        sample_count=min_binding_sample_count if require_binding_sample else None,
    )
    expected_visuals = expected_visual_sample(
        stage_summary,
        sample_count=resolved_min_visual_sample_count if require_binding_sample else None,
    )
    expected_lines, expected_non_techable_line_count = expected_line_binding_sample(
        stage_summary,
        sample_count=(
            min_line_binding_sample_count if require_line_binding_sample else None
        ),
    )
    expected_metadata = expected_metadata_from_summary(stage_summary)

    candidates: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != RUNTIME_EVENT_KIND:
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        if _payload_matches_selector(
            payload,
            stage_index=resolved_stage_index,
            require_active=require_active,
        ):
            candidates.append({"frame": event.get("frame"), **payload})

    # Stage loading can expose the selected package one frame before collision
    # installation finishes. Validate the installed runtime when it appears;
    # retain incomplete rows when it never appears so the failure stays useful.
    panic_contexts = _new_panic_contexts(events)
    failures: list[str] = [
        f"new HSD panic context at frame {context['frame']}: saved PC {context['pc']}"
        for context in panic_contexts
    ]
    shape_initialization: dict[str, Any] | None = None
    wrapper_initialization: dict[str, Any] | None = None
    if require_collision_installed and layout and layout.get("expected_wrapper_count"):
        candidates, initialization_failures, wrapper_initialization = _runtime_installation_candidates(candidates, layout, expected_counts)
        if layout.get("shape_components"):
            shape_initialization = wrapper_initialization
        failures.extend(initialization_failures)
    elif require_collision_installed:
        installed = [row for row in candidates if row.get("collision_installed") is True]
        if installed:
            candidates = installed

    if len(candidates) < min_rows:
        failures.append(f"matching meta_stage.runtime rows {len(candidates)} < required {min_rows}")

    observed = candidates[0] if candidates else None
    if observed is not None:
        if require_package_header_valid and observed.get("package_header_valid") is not True:
            failures.append(
                f"package_header_valid {observed.get('package_header_valid')!r} is not true"
            )
        if require_collision_installed:
            if observed.get("collision_installed") is not True:
                raw_status = observed.get("collision_installed_raw")
                suffix = (
                    f" (raw_status {raw_status!r})"
                    if raw_status not in (None, 0, 1)
                    else ""
                )
                failures.append(
                    f"collision_installed {observed.get('collision_installed')!r} is not true"
                    f"{suffix}"
                )
            if "collision_joint_count" not in expected_counts:
                expected_counts["collision_joint_count"] = 1
        for key, expected in expected_counts.items():
            actual = observed.get(key)
            if actual != expected:
                failures.append(f"{key} {actual!r} != expected {expected!r}")
        package_field_pairs = (
            ("package_component_count", "component_count"),
            ("package_visual_count", "visual_count"),
            ("package_line_count", "line_count"),
            ("package_motion_count", "motion_count"),
        )
        for package_key, count_key in package_field_pairs:
            if count_key not in expected_counts:
                continue
            actual = observed.get(package_key)
            expected = expected_counts[count_key]
            if actual != expected:
                failures.append(f"{package_key} {actual!r} != expected {expected!r}")
        if require_binding_sample:
            failures.extend(
                _binding_sample_failures(
                    observed,
                    min_binding_sample_count=min_binding_sample_count,
                    require_motion_binding=require_motion_binding,
                    expected_motion_count=expected_counts.get("motion_count"),
                    expected_bindings=expected_bindings,
                    binding_float_tolerance=binding_float_tolerance,
                )
            )
            failures.extend(
                _visual_sample_failures(
                    observed,
                    min_visual_sample_count=resolved_min_visual_sample_count,
                    expected_visuals=expected_visuals,
                    visual_float_tolerance=binding_float_tolerance,
                )
            )
        if require_line_binding_sample:
            failures.extend(
                _line_binding_sample_failures(
                    observed,
                    min_line_binding_sample_count=min_line_binding_sample_count,
                    expected_lines=expected_lines,
                    expected_non_techable_line_count=expected_non_techable_line_count,
                )
            )
        if require_metadata_application:
            failures.extend(
                _bounds_failures(
                    observed,
                    expected_metadata=expected_metadata,
                    metadata_float_tolerance=metadata_float_tolerance,
                )
            )

    return {
        "schema": REPORT_SCHEMA,
        "ok": not failures,
        "filters": {
            "stage_index": resolved_stage_index,
            "stage_id": stage_id,
            "require_active": require_active,
        },
        "expected_counts": expected_counts,
        "expected_binding_sample": expected_bindings,
        "expected_visual_sample": expected_visuals,
        "expected_line_binding_sample": expected_lines,
        "expected_non_techable_line_count": expected_non_techable_line_count,
        "expected_metadata": expected_metadata,
        "observed": _compact_payload(observed) if observed is not None else None,
        "matching_rows": len(candidates),
        "shape_initialization": shape_initialization,
        "wrapper_initialization": wrapper_initialization,
        "new_panic_contexts": panic_contexts,
        "min_rows": min_rows,
        "require_package_header_valid": require_package_header_valid,
        "require_collision_installed": require_collision_installed,
        "require_binding_sample": require_binding_sample,
        "min_binding_sample_count": min_binding_sample_count,
        "min_visual_sample_count": resolved_min_visual_sample_count,
        "require_line_binding_sample": require_line_binding_sample,
        "min_line_binding_sample_count": min_line_binding_sample_count,
        "require_motion_binding": require_motion_binding,
        "binding_float_tolerance": binding_float_tolerance,
        "require_metadata_application": require_metadata_application,
        "metadata_float_tolerance": metadata_float_tolerance,
        "failures": failures,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--build-summary", type=Path)
    parser.add_argument("--stage-index", type=int)
    parser.add_argument("--stage-id")
    parser.add_argument("--expected-component-count", type=int)
    parser.add_argument("--expected-line-count", type=int)
    parser.add_argument("--expected-collision-vertex-count", type=int)
    parser.add_argument("--expected-collision-line-count", type=int)
    parser.add_argument("--expected-collision-joint-count", type=int)
    parser.add_argument("--expected-motion-count", type=int)
    parser.add_argument("--expected-spawn-count", type=int)
    parser.add_argument("--expected-respawn-count", type=int)
    parser.add_argument("--min-rows", type=int, default=1)
    parser.add_argument("--allow-inactive", action="store_true")
    parser.add_argument("--allow-invalid-package-header", action="store_true")
    parser.add_argument("--require-collision-installed", action="store_true")
    parser.add_argument("--require-binding-sample", action="store_true")
    parser.add_argument("--min-binding-sample-count", type=int, default=1)
    parser.add_argument("--min-visual-sample-count", type=int)
    parser.add_argument("--require-line-binding-sample", action="store_true")
    parser.add_argument("--min-line-binding-sample-count", type=int, default=1)
    parser.add_argument("--require-motion-binding", action="store_true")
    parser.add_argument("--binding-float-tolerance", type=float, default=0.01)
    parser.add_argument("--require-metadata-application", action="store_true")
    parser.add_argument("--metadata-float-tolerance", type=float, default=0.01)
    args = parser.parse_args()

    build_summary = (
        load_build_summary(args.build_summary)
        if args.build_summary is not None
        else None
    )
    report = verify_events(
        load_events(args.events),
        build_summary=build_summary,
        stage_index=args.stage_index,
        stage_id=args.stage_id,
        expected_component_count=args.expected_component_count,
        expected_line_count=args.expected_line_count,
        expected_collision_vertex_count=args.expected_collision_vertex_count,
        expected_collision_line_count=args.expected_collision_line_count,
        expected_collision_joint_count=args.expected_collision_joint_count,
        expected_motion_count=args.expected_motion_count,
        expected_spawn_count=args.expected_spawn_count,
        expected_respawn_count=args.expected_respawn_count,
        min_rows=args.min_rows,
        require_active=not args.allow_inactive,
        require_package_header_valid=not args.allow_invalid_package_header,
        require_collision_installed=args.require_collision_installed,
        require_binding_sample=args.require_binding_sample,
        min_binding_sample_count=args.min_binding_sample_count,
        min_visual_sample_count=args.min_visual_sample_count,
        require_line_binding_sample=args.require_line_binding_sample,
        min_line_binding_sample_count=args.min_line_binding_sample_count,
        require_motion_binding=args.require_motion_binding,
        binding_float_tolerance=args.binding_float_tolerance,
        require_metadata_application=args.require_metadata_application,
        metadata_float_tolerance=args.metadata_float_tolerance,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
