#!/usr/bin/env -S uv run python
"""Build controller-only placed-mesh audit scenarios for an exact library order.

The ordered prototype IDs must come from the runtime catalog being audited.
This tool never approves a piece: inspect every *-clean.png at original detail
and record its geometry ownership verdict separately from telemetry.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def audit_rows(summary: dict, assets: list[dict], order: list[str]) -> list[dict]:
    components = {}
    for component in summary['components']:
        if component['flags'].get('editor_wrapper'):
            components.setdefault(component['prototype_id'], component)
    payloads = {asset['prototype_id']: asset for asset in assets}
    if not order or len(set(order)) != len(order):
        raise ValueError('Catalog order must contain distinct prototype IDs')
    if len(payloads) != len(assets):
        raise ValueError('Duplicate palette asset identity')
    rows = []
    for index, prototype in enumerate(order):
        component, asset = components[prototype], payloads[prototype]
        identity = int(component['prototype_hash'], 16)
        if identity != int(asset['prototype_hash'], 16) or asset['size_bytes'] <= 0:
            raise ValueError(f'Invalid palette payload identity: {prototype}')
        bounds = component['transform']
        rows.append({'catalog_index': index, 'prototype_id': prototype,
                     'prototype_hash': identity,
                     'external': bool(component['flags'].get('editor_palette')),
                     'width': bounds['width'], 'height': bounds['height'],
                     'resident_bytes': ((asset['size_bytes'] + 31) & ~31)
                     if component['flags'].get('editor_palette') else 0})
    return rows


def generate(rows: list[dict], indices: list[int], *, iso: str, manifest: str,
             artifact_dir: str, stage_slug: str, authored_count: int = 4) -> tuple[dict, dict]:
    if not indices or len(indices) > 8 or indices != sorted(set(indices)):
        raise ValueError('Use one to eight increasing, distinct catalog indices')
    if any(type(i) is not int or not 0 <= i < len(rows) for i in indices):
        raise ValueError('Index is outside the runtime catalog')
    directory = Path(artifact_dir)
    scenario = json.loads((HERE / 'scenarios/ingame_editor_library_probe.json').read_text())
    scenario['actions'] = scenario['actions'][:7]
    scenario['boot']['iso'] = iso
    scenario['timeout_seconds'] = 180
    scenario['description'] = ('Fresh isolated-card, controller-only library audit. Place each actual '
        'mesh at (0,200), inspect it without selection handles, then undo placement. Only the installed '
        'SSS cursor is guest-written. Geometry/contact approval requires separate original-image review.')
    target = scenario['manifest_stage_targets']['editor_target']
    target['manifest'] = manifest
    target['selector']['stage_slug'] = stage_slug

    def relocate(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace('.runtime/artifacts/editor-library-proof', artifact_dir)
        if isinstance(value, list): return [relocate(v) for v in value]
        if isinstance(value, dict): return {k: relocate(v) for k, v in value.items()}
        return value

    scenario = relocate(scenario)
    scenario['actions'][-1]['at']['where']['item_count'] = authored_count
    actions = scenario['actions']
    plan = {'require_freeze': False, 'snapshots': {}, 'checks': [],
            'catalog_coverage': [copy.deepcopy(rows[i]) for i in indices]}

    def anchor(image: str, delay: int = 10) -> dict:
        return {'kind': 'screenshot.saved', 'where': {'path': str(directory / image)}, 'after_frames': delay}

    def script(label: str, previous: str, entries: list[dict]) -> None:
        actions.append({'id': label, 'type': 'script', 'pad': 1, 'at': anchor(previous), 'entries': entries})

    def shot(label: str, previous: str, delay: int, expected: dict) -> str:
        name = label + '.png'
        actions.append({'id': label, 'type': 'screenshot', 'at': anchor(previous, delay),
                        'path': str(directory / name)})
        plan['snapshots'][label] = name
        check = {'id': label, 'kind': 'fields', 'at': label, 'equals': expected}
        if 'camera_pan_y' in expected:
            # Script boundaries may contribute one camera frame; a 1.5-unit
            # interval proves framing without weakening exact clone identities.
            y = expected.pop('camera_pan_y')
            check.update(minimum={'camera_pan_y': y - 1.5}, maximum={'camera_pan_y': y + 1.5})
        if 'selected_y' in expected:
            # The mesh must remain in the isolated camera region. Exact nudge
            # timing belongs to the model interaction suite, not visual QA.
            expected.pop('selected_y')
            check.setdefault('minimum', {})['selected_y'] = 195
            check.setdefault('maximum', {})['selected_y'] = 200
        plan['checks'].append(check)
        return name

    entries = [{'frame': 0, 'buttons': ['R', 'A']}, {'frame': 2, 'buttons': []},
               {'frame': 10, 'buttons': ['Y']}, {'frame': 12, 'buttons': []}]
    for i in range(4):
        entries.extend(({'frame': 20 + i * 10, 'buttons': ['L']}, {'frame': 22 + i * 10, 'buttons': []}))
    script('audit_open_all', 'library-fitted.png', entries)
    previous = shot('audit-ready', 'library-fitted.png', 85,
                    {'state': 3, 'prototype_mode': 1, 'catalog_category': 0, 'catalog_all': 1,
                     'catalog_visible_count': len(rows), 'catalog_index': 0})
    last, loads = 0, 0
    for number, index in enumerate(indices):
        row = rows[index]
        name = f'piece-{index:03d}'
        target_distance = max(120, row['width'] * 1.5, row['height'] * 3)
        zoom_frames = round(abs(258.3575 - target_distance) / 6)
        # The known Battlefield host's fitted distance is 258.3575. Camera
        # motion is real controller input; every held interval supplies all
        # controls because scenario script entries do not retain omitted axes.
        entries = [{'frame': 0, 'buttons': ['B']}, {'frame': 2, 'buttons': []},
                   {'frame': 10, 'buttons': ['L', 'R', 'X']}, {'frame': 12, 'buttons': []},
                   {'frame': 20, 'buttons': ['L', 'R'], 'sy': 1.0},
                   {'frame': 120, 'buttons': ['L', 'R'], 'sy': 0.5,
                    'cy': 1.0 if target_distance < 258.3575 else 0.0},
                   {'frame': 120 + zoom_frames, 'buttons': [], 'sy': 0.5, 'cy': 0.5},
                   {'frame': 130 + zoom_frames, 'buttons': ['R', 'A']},
                   {'frame': 132 + zoom_frames, 'buttons': []}]
        script(name + '-camera', previous, entries)
        previous = shot(name + '-framed', previous, 160 + zoom_frames,
                        {'state': 3, 'prototype_mode': 1, 'catalog_category': 0,
                         'catalog_all': 1, 'camera_pan_y': 150})
        distance, entries, frame = index - last, [], 0
        for button, count in (('D_DOWN', distance // 6), ('D_RIGHT', distance % 6)):
            for _ in range(count):
                entries.extend(({'frame': frame, 'buttons': [button]}, {'frame': frame + 2, 'buttons': []}))
                frame += 16
        entries.extend(({'frame': frame + 2, 'buttons': ['A']}, {'frame': frame + 4, 'buttons': []}))
        script(name + '-choose', previous, entries)
        draft = shot(name + '-draft', previous, frame + 50,
                     {'state': 3, 'prototype_mode': 2, 'draft_prototype_hash': row['prototype_hash'],
                      'draft_visual_live': 1, 'palette_load_failure_count': 0})
        entries, frame = [], 0
        for _ in range(40 if number == 0 else 0):
            entries.extend(({'frame': frame, 'buttons': ['R', 'D_UP']}, {'frame': frame + 2, 'buttons': []}))
            frame += 16
        entries.extend(({'frame': frame + 2, 'buttons': ['A']}, {'frame': frame + 4, 'buttons': []}))
        script(name + '-place', draft, entries)
        loads += int(row['external'])
        placed = shot(name + '-placed', draft, frame + 45,
                      {'state': 3, 'prototype_mode': 0, 'selected_is_clone': 1, 'selected_x': 0,
                       'selected_y': 200, 'selected_rotation': 0, 'selected_scale_x': 1,
                       'selected_scale_y': 1, 'selection_count': 1, 'item_count': authored_count + 1,
                       'clone_wrapper_live_count': 1, 'palette_load_count': loads,
                       'palette_resident_bytes': row['resident_bytes'], 'palette_load_failure_count': 0})
        script(name + '-deselect', placed, [{'frame': 0, 'buttons': ['B']}, {'frame': 2, 'buttons': []}])
        clean = shot(name + '-clean', placed, 35,
                     {'state': 3, 'prototype_mode': 0, 'selection_count': 0,
                      'item_count': authored_count + 1, 'clone_wrapper_live_count': 1})
        script(name + '-delete', clean,
               [{'frame': 0, 'buttons': ['L', 'B']}, {'frame': 2, 'buttons': []},
                {'frame': 24, 'buttons': ['R', 'A']}, {'frame': 26, 'buttons': []}])
        previous = shot(name + '-deleted', clean, 65,
                        {'state': 3, 'prototype_mode': 1, 'catalog_category': 0, 'catalog_all': 1,
                         'catalog_index': index, 'selection_count': 0, 'item_count': authored_count,
                         'clone_wrapper_live_count': 0, 'palette_resident_bytes': 0,
                         'palette_load_failure_count': 0})
        last = index
    actions.extend(({'id': 'audit_done', 'type': 'stop', 'at': anchor(previous, 5)},
                    {'id': 'audit_timeout', 'type': 'stop', 'at': {'frame': 12000}}))
    for action in actions:
        if action['type'] != 'script': continue
        entries = action['entries']
        for previous, entry in zip(entries, entries[1:]):
            if (previous.get('buttons') and previous.get('buttons') != ['L', 'R']
                    and entry.get('buttons') == [] and entry['frame'] - previous['frame'] == 2):
                entry['frame'] = previous['frame'] + 8
    return scenario, plan


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('summary', 'assets', 'catalog-order', 'output-dir'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--iso', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--stage-slug', default='sam_test/11_battlefield_new')
    args = parser.parse_args()
    summary = json.loads(args.summary.read_text())
    rows = audit_rows(summary, json.loads(args.assets.read_text()), json.loads(args.catalog_order.read_text()))
    authored = sum(c['flags'].get('editor_wrapper', False) and not c['flags'].get('editor_palette', False)
                   for c in summary['components'])
    from dolphin_agent import validate_scenario
    for start in range(0, len(rows), 8):
        directory = args.output_dir / f'batch-{start // 8:02d}'
        scenario, plan = generate(rows, list(range(start, min(start + 8, len(rows)))), iso=args.iso,
                                  manifest=args.manifest, artifact_dir=str(directory),
                                  stage_slug=args.stage_slug, authored_count=authored)
        validate_scenario(scenario)
        directory.mkdir(parents=True, exist_ok=False)
        for name, value in (('scenario.json', scenario), ('expectations.json', plan)):
            (directory / name).write_text(json.dumps(value, indent=2) + '\n')
    print(json.dumps({'pieces': len(rows), 'batches': (len(rows) + 7) // 8,
                      'output_dir': str(args.output_dir)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
