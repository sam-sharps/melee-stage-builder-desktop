#!/usr/bin/env -S uv run python
"""Generate bounded, source-owned artwork charts without changing stage data.

Charts map normalized physical artwork p to a logical anchor q. Unlike saved
shape cages their target triangles may collapse onto a contact rail. The runtime
uses p + F(q) - q, preserving the original detail residual and depth.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
METADATA = ROOT / 'stage-editor/components/artwork-profiles.json'
REGISTRY = ROOT / 'stage-editor/components/library-reviewed.json'
HEADER = ROOT / 'melee-decomp/src/melee/gr/grcustomartworkprofiles.inc'
sys.path.insert(0, str(ROOT / 'stage-editor'))
from component_shape import initial_shape, map_shape, shape_errors  # noqa: E402
from stage_components import COMPONENT_DEFINITIONS, component_definition  # noqa: E402
from stage_patcher import SURFACE_ONLY_TYPES  # noqa: E402

SCHEMA = 'melee.artwork_profiles/v1'
MAX_TRIANGLES = 20
WHOLE_BASES = {'battlefield_base', 'dream_land_base', 'yoshis_story_base',
               'final_destination_base', 'fountain_base'}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def source_geometry(definition):
    """Mirror the immutable collision cage, including a flat axis fallback."""
    block = definition['block']
    segments = block.get('collisionSegments')
    if not segments:
        width, height = block['width'], block['height']
        if (block['type'] in SURFACE_ONLY_TYPES or
                definition.get('collision', {}).get('shape') == 'surface' or block.get('dropThrough')):
            # The compiler rotates helper surfaces around their floor at Y0.
            # Ordinary platform floors are on the top of their declared bounds.
            floor = 0 if block['type'] in SURFACE_ONLY_TYPES else height / 2
            segments = [{'from': [-width / 2, floor],
                         'to': [width / 2, floor], 'direction': 'floor'}]
        else:
            points = [(-width / 2, -height / 2), (width / 2, -height / 2),
                      (width / 2, height / 2), (-width / 2, height / 2)]
            segments = [{'from': points[i], 'to': points[(i + 1) % 4],
                         'direction': ('ceiling', 'rwall', 'floor', 'lwall')[i]}
                        for i in range(4)]
    points = [p for s in segments for p in (s['from'], s['to'])]
    low = [min(p[i] for p in points) for i in range(2)]
    high = [max(p[i] for p in points) for i in range(2)]
    for i, key in enumerate(('width', 'height')):
        if high[i] - low[i] < 1e-6:
            low[i], high[i] = -block[key] / 2, block[key] / 2
    size = [high[i] - low[i] for i in range(2)]
    if min(size) <= 0:
        raise ValueError('Artwork profile requires nondegenerate source bounds')
    return {'bounds': [*low, *high], 'segments': [
        {'from': [(s['from'][i] - low[i]) / size[i] for i in range(2)],
         'to': [(s['to'][i] - low[i]) / size[i] for i in range(2)],
         'kind': s['direction']} for s in segments]}


def thin_chart(geometry, depth):
    segments = geometry['segments']
    floors = {round(s['from'][1], 8) for s in segments}
    if (len(floors) != 1 or any(s['kind'] != 'floor' or
            abs(s['from'][1] - s['to'][1]) > 1e-7 for s in segments)):
        raise ValueError('Thin artwork rails require one flat floor-only chain')
    floor = segments[0]['from'][1]
    logical_height = geometry['bounds'][3] - geometry['bounds'][1]
    if not math.isfinite(depth) or depth <= 0 or not 0 < floor <= 1:
        raise ValueError('Invalid thin artwork section depth')
    ratio = logical_height * floor / depth
    result = initial_shape()
    for p in result['points']:
        p[3] = floor + (p[1] - floor) * ratio
    return result


def floor_band_chart(geometry, near_depth, fade_depth, end_fade, end_inset=0):
    """A local rail, with identity outside its continuously faded rectangle.

    The longest horizontal floor is selected by source geometry, never name.
    No other collision edge is allowed through the nonidentity region.
    """
    if not all(math.isfinite(v) for v in (near_depth, fade_depth, end_fade, end_inset)) or \
            not 0 < near_depth < fade_depth or end_fade <= 0 or end_inset < 0:
        raise ValueError('Invalid artwork floor band distances')
    candidates = [s for s in geometry['segments'] if s['kind'] == 'floor' and
                  abs(s['from'][1] - s['to'][1]) < 1e-7]
    if not candidates:
        raise ValueError('No horizontal floor for bounded artwork band')
    line = max(candidates, key=lambda s: abs(s['from'][0] - s['to'][0]))
    bounds = geometry['bounds']
    width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    left, right = sorted((line['from'][0], line['to'][0]))
    # A reviewed inward wall can enter the endpoint-width rectangle. Leave an
    # identity margin around it; validate_chart still proves every full edge.
    left, right = left + end_inset / width, right - end_inset / width
    # Keep the outside square corners canonical and avoid slivers at unit edges.
    left, right = max(left, .0001), min(right, .9999)
    top = line['from'][1]
    bottom, rail = top - fade_depth / height, top - near_depth / height
    inset = min(end_fade / width, (right - left) * .2)
    if not (0 < bottom < rail < top <= 1 and left + inset < right - inset):
        raise ValueError('Artwork band does not fit source bounds')
    coords = [(0, 0), (1, 0), (1, 1), (0, 1),
              (left, bottom), (right, bottom), (right, top), (left, top),
              (left + inset, rail), (right - inset, rail)]
    result = {'version': 1, 'points': [[x, y, x, y] for x, y in coords],
              'triangles': [[0, 1, 5], [0, 5, 4], [0, 4, 7], [0, 7, 3],
                            [1, 2, 6], [1, 6, 5], [4, 5, 9], [4, 9, 8],
                            [4, 8, 7], [5, 6, 9], [7, 8, 9], [7, 9, 6]]}
    if top < 1:
        result['triangles'] += [[3, 7, 6], [3, 6, 2]]
    result['points'][8][3] = result['points'][9][3] = top
    return result


def _cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def segment_samples(chart, segment):
    """Endpoints plus every cell crossing suffice for a piecewise affine map.

    Dense samples supplement this exact partition check for easier diagnostics.
    """
    a, b = segment['from'], segment['to']
    delta = [b[i] - a[i] for i in range(2)]
    values = {i / 32 for i in range(33)}
    for tri in chart['triangles']:
        for j in range(3):
            c, d = (chart['points'][tri[k]][:2] for k in (j, (j + 1) % 3))
            edge = [d[i] - c[i] for i in range(2)]
            den = _cross(delta, edge)
            if abs(den) <= 1e-12:
                continue
            offset = [c[i] - a[i] for i in range(2)]
            t, u = _cross(offset, edge) / den, _cross(offset, delta) / den
            if 0 < t < 1 and -1e-9 <= u <= 1 + 1e-9:
                values.add(t)
    ordered = sorted(values)
    values.update((a + b) / 2 for a, b in zip(ordered, ordered[1:]))
    return [[a[i] + t * delta[i] for i in range(2)] for t in sorted(values)]


def validate_chart(chart, geometry, *, max_triangles=MAX_TRIANGLES):
    if len(chart['triangles']) > max_triangles:
        raise ValueError('Artwork chart exceeds bounded triangle budget')
    # Saved shape validation also forbids collapsed TARGET cells. Artwork rails
    # intentionally collapse targets; validate source topology with identity q.
    source = {'version': 1, 'points': [p[:2] * 2 for p in chart['points']],
              'triangles': chart['triangles']}
    errors = shape_errors(source)
    if errors or any(not math.isfinite(v) for p in chart['points'] for v in p):
        raise ValueError('Invalid artwork source topology: ' + '; '.join(errors))
    for segment in geometry['segments']:
        for p in segment_samples(chart, segment):
            q = map_shape(chart, p)
            if max(abs(q[i] - p[i]) for i in range(2)) > 1e-7:
                raise ValueError('Artwork chart moves an immutable collision anchor')


def compile_mesh_binding(row, geometry):
    """Validate an explicitly reviewed mesh family, never infer rail semantics.

    Its complete source primitives must fit individual footprint rectangles;
    runtime repeats that check before using the conservative cell filter.
    """
    bindings = row.get('mesh_bindings', [])
    if len(bindings) > 1:
        raise ValueError('At most one reviewed mesh family per prototype is supported')
    if not bindings:
        return None
    binding = bindings[0]
    if not binding.get('id') or not binding.get('reason'):
        raise ValueError('Missing mesh binding rationale')
    chart = binding['chart']
    validate_chart(chart, geometry, max_triangles=122)
    bounds, padding = binding['world_bounds'], binding['normalized_padding']
    if (len(bounds) != 4 or not all(math.isfinite(v) for v in bounds) or
            bounds[2] <= bounds[0] or bounds[3] <= bounds[1] or
            not math.isfinite(padding) or not 0 < padding <= .0001):
        raise ValueError('Invalid mesh normalization/footprint padding')
    width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    normalize = lambda p: [(p[0] - bounds[0]) / width, (p[1] - bounds[1]) / height]
    regions = []
    for box in binding['footprints_world']:
        if (len(box) != 4 or not all(math.isfinite(v) for v in box) or
                box[2] <= box[0] or box[3] <= box[1]):
            raise ValueError('Invalid mesh footprint rectangle')
        lo, hi = normalize(box[:2]), normalize(box[2:])
        regions.append([lo[0] - padding, lo[1] - padding,
                        hi[0] + padding, hi[1] + padding])
    if not 1 <= len(regions) <= 4:
        raise ValueError('Invalid mesh footprint count')
    paths = binding['wrapper_paths']
    if not 1 <= len(paths) <= 2 or any(not 1 <= len(p) <= 4 or
            any(type(i) is not int or not 0 <= i < 256 for i in p) for p in paths):
        raise ValueError('Invalid mesh owner paths')
    signature = binding['source_signature']
    if (not 0 < signature['display_blocks'] <= 4096 or
            not 0 <= signature['position_first'] < 65536 or
            not 0 < signature['position_count'] <= 65536 - signature['position_first'] or
            len(signature['descriptors']) != 3 or
            signature['descriptors'][0] != [9, 3, 1, 3, 8, 6]):
        raise ValueError('Unsupported mesh source descriptor contract')
    for association in binding['associations']:
        outer, inner = normalize(association['outer']), normalize(association['inner'])
        if max(abs(a - b) for a, b in zip(map_shape(chart, outer), outer)) > 1e-7 or \
                max(abs(a - b) for a, b in zip(map_shape(chart, inner), outer)) > 1e-7:
            raise ValueError('Mesh rail association differs from chart')
    return {**binding, 'regions': regions,
            'normalized_pose': [[1 / width, 0, 0, -bounds[0] / width],
                                [0, 1 / height, 0, -bounds[1] / height]]}


def compile_profiles(data, registry):
    if data.get('schema') != SCHEMA:
        raise ValueError('Unsupported artwork profile schema')
    reviews = {r['prototype_id']: r for r in registry['pieces']}
    scene_components = {name for name, definition in COMPONENT_DEFINITIONS.items()
                        if definition.get('artworkProfileRequired') is True}
    required = ({k for k, r in reviews.items() if r['offered'] and r['category'] != 'hazards'}
                | WHOLE_BASES | scene_components)
    rows = data['profiles']
    names = [r['prototype_id'] for r in rows]
    if len(set(names)) != len(names) or set(names) != required:
        raise ValueError('Artwork metadata must cover the exact editable catalog and native bases')
    result = []
    for row in rows:
        name = row['prototype_id']
        definition = component_definition(name)
        if definition is None or row['definition_sha256'] != digest(definition):
            raise ValueError('Artwork source definition drift: ' + name)
        if name in scene_components:
            # Whole-scene terrain has its own qualification, separate from the
            # portable palette. Pin its source archive without promoting it to
            # Add Piece or pretending it has a reviewed reusable asset.
            path = ROOT / definition['source']['sourceDat']
            if row.get('source_asset_sha256') != hashlib.sha256(path.read_bytes()).hexdigest():
                raise ValueError('Scene artwork asset drift: ' + name)
        elif row['reviewed_asset_sha256'] != reviews[name]['asset_sha256']:
            raise ValueError('Reviewed artwork asset drift: ' + name)
        if not row.get('reason') or not row.get('source_measurement'):
            raise ValueError('Missing artwork policy rationale: ' + name)
        geometry = source_geometry(definition)
        if digest(geometry) != row['collision_sha256']:
            raise ValueError('Artwork collision source drift: ' + name)
        mode = row['mode']
        if mode == 'identity':
            chart = None
        elif mode == 'thin_rails':
            measurement = row['source_measurement']
            depth = measurement['source_floor_y'] - measurement['bounds'][1][0]
            if abs(depth - row['parameters']['artwork_depth_below_floor']) > 1e-8:
                raise ValueError('Artwork rail differs from measured source section: ' + name)
            chart = thin_chart(geometry, row['parameters']['artwork_depth_below_floor'])
        elif mode == 'floor_band':
            chart = floor_band_chart(geometry, **row['parameters'])
        else:
            raise ValueError('Unknown artwork profile mode: ' + str(mode))
        if chart:
            validate_chart(chart, geometry)
        result.append({**row, 'prototype_hash': hashlib.sha1(name.encode()).hexdigest()[:8],
                       'geometry': geometry, 'chart': chart,
                       'mesh_binding': compile_mesh_binding(row, geometry)})
    return result


def _float(value):
    text = f'{value:.9g}'
    if '.' not in text and 'e' not in text:
        text += '.0'
    return text + 'f'


def render_header(profiles):
    lines = ['/* Generated by tools/generate_artwork_profiles.py. Do not edit.',
             ' * Source artwork anchors only; no saved cage/card/package changes.',
             ' * NULL is an explicit identity policy (or an unknown prototype). */']
    charts = {}
    all_charts = [row['chart'] for row in profiles]
    all_charts += [row['mesh_binding']['chart'] for row in profiles if row['mesh_binding']]
    for chart in all_charts:
        if chart is None:
            continue
        key = digest(chart)
        if key in charts:
            continue
        symbol = f'grCustomArtworkChart{len(charts)}'
        charts[key] = symbol
        lines += [f'static const GrCustomEditShape {symbol} = {{',
                  f'    {len(chart["points"])}, {len(chart["triangles"])},', '    {']
        lines += ['        { ' + ', '.join(_float(v) for v in p) + ' },' for p in chart['points']]
        lines += ['    },', '    {']
        lines += ['        { ' + ', '.join(str(v) for v in t) + ' },' for t in chart['triangles']]
        lines += ['    },', '    { 0 }', '};']
    lines += ['static const struct {', '    u32 prototype_hash;',
              '    const GrCustomEditShape* chart;', '} grCustomArtworkProfiles[] = {']
    for row in profiles:
        symbol = '&' + charts[digest(row['chart'])] if row['chart'] else 'NULL'
        lines.append(f'    {{ 0x{row["prototype_hash"].upper()}U, {symbol} }}, /* {row["prototype_id"]}: {row["mode"]} */')
    lines += ['};', '', 'static const GrCustomEditShape*',
              'grCustomArtworkProfileForPrototype(u32 prototype_hash)', '{', '    u32 i;',
              '    for (i = 0; i < sizeof(grCustomArtworkProfiles) / sizeof(grCustomArtworkProfiles[0]); i++) {',
              '        if (grCustomArtworkProfiles[i].prototype_hash == prototype_hash) {',
              '            return grCustomArtworkProfiles[i].chart;', '        }', '    }',
              '    return NULL;', '}', '']
    lines += ['/* A family is resolved against its canonical source owner once.',
              ' * The normalized pose and whole-primitive footprint are also checked',
              ' * at draw time; raw archive offsets are provenance, never pointers. */',
              'typedef struct GrCustomArtworkMeshSource {',
              '    u32 prototype_hash;',
              '    const GrCustomShapeRenderArtworkBinding* binding;',
              '    u32 display_hash, position_hash;',
              '    u16 flags, display_blocks, position_first, position_count;',
              '    u8 path_count, path_length[2], paths[2][4];',
              '    u8 dobj_index, pobj_index;',
              '    u32 descriptors[3][6];',
              '    f32 normalized_pose[2][4];',
              '} GrCustomArtworkMeshSource;']
    families = [row for row in profiles if row['mesh_binding']]
    for index, row in enumerate(families):
        b = row['mesh_binding']
        lines += [f'static const GrCustomShapeRenderRegion grCustomArtworkMeshRegions{index}[] = {{']
        lines += ['    { ' + ', '.join(_float(v) for v in region) + ' },' for region in b['regions']]
        lines += ['};', f'static const GrCustomShapeRenderArtworkBinding grCustomArtworkMeshBinding{index} = {{',
                  f'    &{charts[digest(b["chart"])]}, grCustomArtworkMeshRegions{index}, {len(b["regions"])}', '};']
    lines += ['static const GrCustomArtworkMeshSource grCustomArtworkMeshSources[] = {']
    for index, row in enumerate(families):
        b, s = row['mesh_binding'], row['mesh_binding']['source_signature']
        paths = b['wrapper_paths'] + [[]] * (2 - len(b['wrapper_paths']))
        lines += ['    {', f'        0x{row["prototype_hash"].upper()}U, &grCustomArtworkMeshBinding{index},',
                  f'        0x{s["display_fnv1a32"]:08X}U, 0x{s["position_fnv1a32"]:08X}U,',
                  f'        {s["pobj_flags"]}, {s["display_blocks"]}, {s["position_first"]}, {s["position_count"]},',
                  f'        {len(b["wrapper_paths"])}, {{ {len(paths[0])}, {len(paths[1])} }},',
                  '        { ' + ', '.join('{ ' + ', '.join(map(str, path + [0] * (4 - len(path)))) + ' }' for path in paths) + ' },',
                  f'        {b["source_owner"]["dobj_index"]}, {b["source_owner"]["pobj_index"]},',
                  '        { ' + ', '.join('{ ' + ', '.join(map(str, d)) + ' }' for d in s['descriptors']) + ' },',
                  '        { ' + ', '.join('{ ' + ', '.join(_float(v) for v in p) + ' }' for p in b['normalized_pose']) + ' }', '    },']
    lines += ['};', '', 'static const GrCustomArtworkMeshSource*',
              'grCustomArtworkMeshForPrototype(u32 prototype_hash)', '{', '    u32 i;',
              '    for (i = 0; i < sizeof(grCustomArtworkMeshSources) / sizeof(grCustomArtworkMeshSources[0]); ++i)',
              '        if (grCustomArtworkMeshSources[i].prototype_hash == prototype_hash)',
              '            return &grCustomArtworkMeshSources[i];',
              '    return NULL;', '}', '']
    return '\n'.join(lines)


def measure_source_mesh(name, definition, inventory_cache=None, *, include_points=False):
    """Read exact owned source triangles; never create snapshots or build assets.

    Unsupported source skin/morph groups remain explicitly counted. Their empty
    triangle lists are not evidence of empty geometry. This scan verifies source
    rails and ownership; it does not replace emitted-asset or native proof.
    """
    import dat_parser
    import stage_patcher as patcher
    from hyrule64_visuals import decode_source_stage_visual_inventory

    visual, source = definition['visual'], definition.get('source', {})
    kind = visual['kind']
    if kind in ('generated_box', 'generated_geometry'):
        return {'method': 'generated axis-aligned primitive; no imported bevel or layered artwork',
                'mesh_count': 0, 'triangle_count': 0, 'unsupported_mesh_count': 0}
    native = {}
    for table in (patcher._EXACT_BATTLEFIELD_PLATFORM_SOURCE,
                  patcher._NATIVE_DREAM_PLATFORM_SOURCE,
                  patcher._NATIVE_YOSHI_PLATFORM_SOURCE,
                  patcher._NATIVE_FOUNTAIN_PLATFORM_SOURCE):
        native.update({k: v for k, v in table.items() if k != 'shared'})
    path = (ROOT / source['sourceDat'] if source.get('sourceDat') else
            ROOT / '.runtime/stage-builder/raw' / source['file'])
    cache = inventory_cache if inventory_cache is not None else {}
    if path not in cache:
        cache[path] = decode_source_stage_visual_inventory(path, include_triangle_depth=True)
    groups = cache[path]['visual_groups']
    selection, floor = {}, None
    if name in native:
        spec = native[name]
        groups = [g for g in groups if int(g['jobj_offset'], 16) == spec['jobj_off'] and
                  ('dobj_indices' not in spec or g['dobj_index'] in spec['dobj_indices'])]
        floor = spec['line_y']
    elif kind == 'native_base_prefab':
        dat, owned = dat_parser.DatFile(str(path)), set()

        def visit(offset, children=False, siblings=False, excluded=()):
            if not offset or offset in owned:
                return
            if offset not in excluded:
                owned.add(offset)
                if children:
                    visit(dat.u32(offset + 8), True, True, excluded)
            if siblings:
                visit(dat.u32(offset + 12), True, True, excluded)

        for root in patcher._neutral_base_source_root_specs(definition):
            visit(int(root['offset']), root.get('children', False),
                  root.get('siblings', False), root.get('exclude', ()))
        groups = [g for g in groups if int(g['jobj_offset'], 16) in owned]
    else:
        selection = {(int(s['jobjOffset'], 16), s['dobjIndex'], s['pobjIndex']): s
                     for s in visual['sourceDObjs']}
        groups = [g for g in groups if
                  (int(g['jobj_offset'], 16), g['dobj_index'], g['pobj_index']) in selection]
    points, triangle_count = [], 0
    for group in groups:
        selector = selection.get((int(group['jobj_offset'], 16),
                                  group['dobj_index'], group['pobj_index']), {})
        triangles = {tuple(sorted(t)) for t in selector.get('ownedPositionTriangles', [])}
        indices = set(selector.get('ownedPositionIndices', []))
        for triangle in group.get('indexed_triangles', []):
            ids = triangle['position_indices']
            if triangles and tuple(sorted(ids)) not in triangles:
                continue
            if indices and not all(i in indices for i in ids):
                continue
            ps = triangle['points3d']
            side = native.get(name, {}).get('side_filter')
            if side == 'left' and not all(p[0] < 0 for p in ps):
                continue
            if side == 'right' and not all(p[0] > 0 for p in ps):
                continue
            points.extend(ps)
            triangle_count += 1
    result = {'path': str(path.relative_to(ROOT)),
            'sha1': hashlib.sha1(path.read_bytes()).hexdigest(),
            'method': 'exact owned source triangles in bind-pose world coordinates',
            'mesh_count': len(groups), 'triangle_count': triangle_count,
            'unsupported_mesh_count': sum(not g['runtime_static_supported'] for g in groups),
            'bounds': [[min(p[i] for p in points), max(p[i] for p in points)]
                       for i in range(3)] if points else None,
            'source_floor_y': floor,
            'owned_roots': sorted({g['jobj_offset'] for g in groups})}
    if include_points:
        result['points3d'] = points
    return result


def verify_source_files(profiles):
    cache = {}
    for row in profiles:
        source = row['source_measurement']
        if not source.get('path'):
            continue
        path = ROOT / source['path']
        actual = hashlib.sha1(path.read_bytes()).hexdigest()
        if actual != source['sha1']:
            raise ValueError('Artwork archive changed; remeasure ' + row['prototype_id'])
        measured = measure_source_mesh(row['prototype_id'],
                                       component_definition(row['prototype_id']), cache)
        for key in ('mesh_count', 'triangle_count', 'unsupported_mesh_count', 'bounds', 'owned_roots'):
            if measured[key] != source[key]:
                raise ValueError('Artwork ownership/measurement drift: ' + row['prototype_id'])
        if row['mode'] == 'thin_rails':
            floor = measured['source_floor_y']
            if floor is None:
                definition = component_definition(row['prototype_id'])
                block = definition['block']
                transform = definition['visual'].get('sourceTransform', {})
                segments = block.get('collisionSegments')
                floor = transform.get('y', block['y']) + (segments[0]['from'][1] if segments else 0)
            if abs(floor - source['source_floor_y']) > 1e-8:
                raise ValueError('Artwork floor measurement drift: ' + row['prototype_id'])
        if row['mesh_binding']:
            verify_mesh_source(row, cache[path])


def _fnv1a32(data):
    value = 2166136261
    for byte in data:
        value = ((value ^ byte) * 16777619) & 0xFFFFFFFF
    return value


def verify_mesh_source(row, inventory):
    """Prove the reviewed selector, rail edges and entire primitive footprint."""
    import dat_parser

    b = row['mesh_binding']
    owner, signature = b['source_owner'], b['source_signature']
    groups = [g for g in inventory['visual_groups'] if
              int(g['jobj_offset'], 16) == int(owner['jobj_offset'], 16) and
              g['dobj_index'] == owner['dobj_index'] and g['pobj_index'] == owner['pobj_index']]
    if len(groups) != 1 or not groups[0]['runtime_static_supported']:
        raise ValueError('Mesh binding source ownership drift')
    g = groups[0]
    if (g['pobj_offset'] != owner['pobj_offset'] or
            g['display_list_blocks'] != signature['display_blocks'] or
            g['pobj_flags'] != signature['pobj_flags']):
        raise ValueError('Mesh binding source descriptor drift')
    dat = dat_parser.DatFile(str(ROOT / row['source_measurement']['path']))
    start = dat.data_block_start
    display = int(g['display_list_offset'], 16)
    if _fnv1a32(dat.raw[start + display:start + display + signature['display_blocks'] * 32]) != signature['display_fnv1a32']:
        raise ValueError('Mesh binding display signature drift')
    vdl = int(g['vdl_offset'], 16)
    for index, expected in enumerate(signature['descriptors']):
        v = vdl + index * 24
        actual = [dat.u32(v + i) for i in (0, 4, 8, 12)] + [dat.u8(v + 16), dat.u16(v + 18)]
        if actual != expected:
            raise ValueError('Mesh binding source descriptor drift')
    if dat.u32(vdl + 72) != 255:
        raise ValueError('Mesh binding descriptor count drift')
    first, count = signature['position_first'], signature['position_count']
    if g['position_indices'] != list(range(first, first + count)):
        raise ValueError('Mesh binding position range drift')
    position = start + dat.u32(vdl + 20) + first * 6
    if _fnv1a32(dat.raw[position:position + count * 6]) != signature['position_fnv1a32']:
        raise ValueError('Mesh binding position signature drift')
    bounds = b['world_bounds']
    def normalize(p):
        return [(p[i] - bounds[i]) / (bounds[i + 2] - bounds[i]) for i in range(2)]
    triangles = g['indexed_triangles']
    for triangle in triangles:
        points = [normalize(p) for p in triangle['points3d']]
        if not any(all(box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]
                       for p in points) for box in b['regions']):
            raise ValueError('A complete source primitive leaves its mesh footprint')
    edges = [(a, c) for t in triangles for a, c in zip(t['points3d'], t['points3d'][1:] + t['points3d'][:1])]
    near = lambda a, c: max(abs(x - y) for x, y in zip(a, c)) <= .0001
    for association in b['associations']:
        for outer, inner in zip(association['outer3d'], association['inner3d']):
            if not any((near(a, outer) and near(c, inner)) or (near(c, outer) and near(a, inner))
                       for a, c in edges):
                raise ValueError('Reviewed rail association is not an actual source edge')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--metadata', type=Path, default=METADATA)
    parser.add_argument('--output', type=Path, default=HEADER)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--verify-assets', action='store_true', help='Verify local private source archive bytes')
    args = parser.parse_args()
    rows = compile_profiles(json.loads(args.metadata.read_text()), json.loads(REGISTRY.read_text()))
    if args.verify_assets:
        verify_source_files(rows)
    expected = render_header(rows)
    if args.check:
        if args.output.read_text() != expected:
            raise SystemExit('Artwork profile header is stale; regenerate it')
    else:
        args.output.write_text(expected)
    print(json.dumps({'profiles': len(rows), 'bound': sum(r['chart'] is not None for r in rows),
                      'identity': sum(r['chart'] is None for r in rows),
                      'max_triangles': max(len(r['chart']['triangles']) for r in rows if r['chart'])}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
