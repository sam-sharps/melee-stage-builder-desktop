#!/usr/bin/env -S uv run python
"""Generate short controller-only probes from the preserved card's logical order."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

try:
    from .ingame_edit_card import inspect_path
    from .run_meta_stage_runtime_catalog import cold_boot_vs_css_actions, catalog_grid_selection_entries
except ImportError:
    from ingame_edit_card import inspect_path
    from run_meta_stage_runtime_catalog import cold_boot_vs_css_actions, catalog_grid_selection_entries

LANES = ('netzero', 'back_music', 'launch_a', 'launch_start', 'cold')
BATTLEFIELD = 0x3875B3BD


def pulse(button):
    return [{'frame': 0, 'buttons': [button], 'sx': .5, 'sy': .5, 'cx': .5, 'cy': .5},
            {'frame': 8, 'buttons': []}]


def burst():
    # Start on logical slot0. Six full-stick frames traverse one 8.64-unit cell.
    # Net result: slots0/1 flipped; slot2 flipped twice and restored.
    entries = []
    for tick in (0, 16, 32, 62, 92, 108):
        entries += [{**pulse('Z')[0], 'frame': tick}, {'frame': tick + 8, 'buttons': []}]
    entries += [{'frame': 48, 'sx': 1}, {'frame': 54, 'sx': .5},
                {'frame': 78, 'sx': 1}, {'frame': 84, 'sx': .5}]
    return sorted(entries, key=lambda e: e['frame'])


def make_scenario(lane, order, screenshots):
    if lane not in LANES or len(order) < 3 or len(order) > 96 or len(set(order)) != len(order):
        raise ValueError('Expected a supported lane and complete unique logical order')
    if BATTLEFIELD not in order:
        raise ValueError('The protected Battlefield original is needed for the music-cancel probe')
    actions = cold_boot_vs_css_actions()
    for action in actions:
        if action['type'] == 'script':
            action['at']['after_frames'] = max(60, action['at'].get('after_frames', 0))
    previous = None
    path = lambda name: str(Path(screenshots).resolve() / f'{lane}-{name}.png')

    def capture(name, at):
        nonlocal previous
        actions.append({'id': f'{lane}-{name}', 'type': 'screenshot', 'at': at, 'path': path(name)})
        previous = name

    def step(name, entries, settle=180):
        anchor = {'kind': 'screenshot.saved', 'where': {'path': path(previous)}}
        actions.append({'id': f'{lane}-{name}-input', 'type': 'script', 'pad': 1,
                        'at': {**anchor, 'after_frames': 120}, 'entries': entries})
        capture(name, {**anchor, 'after_frames': 120 + entries[-1]['frame'] + settle})

    position = catalog_grid_selection_entries(0)
    start = {'kind': 'stage_select.state', 'where': {'menu_key': 'vs_sss', 'ready': True, 'lockout': 0}}
    actions.append({'id': f'{lane}-position-input', 'type': 'script', 'pad': 1,
                    'at': {**start, 'after_frames': 120}, 'entries': position})
    capture('baseline', {**start, 'after_frames': 120 + position[-1]['frame'] + 180})
    if lane == 'netzero':
        step('draft', pulse('Z') + [{**e, 'frame': e['frame'] + 16} for e in pulse('Z')])
    elif lane == 'back_music':
        step('draft', burst())
        step('music-target', catalog_grid_selection_entries(order.index(BATTLEFIELD)))
        step('options', pulse('Y'))
        step('music', pulse('D_DOWN') + [{**e, 'frame': e['frame'] + 24} for e in pulse('A')])
        step('music-canceled', pulse('B'))
        step('draft-retained', pulse('B'))
    elif lane in ('launch_a', 'launch_start'):
        step('draft', pulse('Z'))
    if lane != 'cold':
        button = 'A' if lane == 'launch_a' else 'START' if lane == 'launch_start' else 'B'
        anchor = {'kind': 'screenshot.saved', 'where': {'path': path(previous)}}
        actions.append({'id': f'{lane}-boundary-input', 'type': 'script', 'pad': 1,
                        'at': {**anchor, 'after_frames': 120}, 'entries': pulse(button)})
        if lane.startswith('launch_'):
            capture('finished', {'kind': 'match.state', 'where': {'scene_key': 'vs_match',
                    'stage_identity_latched': True}, 'after_frames': 180})
        else:
            capture('finished', {**anchor, 'after_frames': 360})
    actions += [{'id': f'{lane}-stop', 'type': 'stop', 'at': {'kind': 'screenshot.saved',
                    'where': {'path': path(previous)}, 'after_frames': 100}},
                {'id': f'{lane}-failsafe', 'type': 'stop', 'at': {'frame': 9000}}]
    return {'description': 'Lazy random flags: controller-only isolated card proof. Cold uses back_music output; '
            'every other lane uses the original preserved seed. No stage/cursor/card guest writes.',
            'boot': {'iso': '.runtime/artifacts/meta_stage_decomp_main_dol.iso',
                     'fresh_stage_editor_card': False, 'visual_keepalive_interval_frames': 300},
            'timeout_seconds': 100, 'actions': actions}


def generate(seed_card, output_dir):
    seed_card, output_dir = Path(seed_card).resolve(), Path(output_dir).resolve()
    seed = inspect_path(seed_card)
    order = [int(x, 16) for x in seed['catalog_order']]
    output_dir.mkdir(parents=True, exist_ok=True)
    scenarios = {}
    for lane in LANES:
        scenario = make_scenario(lane, order, output_dir / 'screenshots')
        p = output_dir / f'{lane}.json'
        p.write_text(json.dumps(scenario, indent=2) + '\n')
        scenarios[lane] = str(p)
    plan = {'schema': 'melee.lazy_random_plan/v1', 'seed_card': str(seed_card),
            'seed_sha1': hashlib.sha1(seed_card.read_bytes()).hexdigest(),
            'seed_generation': seed['generation'], 'order': order, 'scenarios': scenarios,
            'cold_seed_lane': 'back_music', 'burst_indices': [0, 0, 0, 1, 2, 2]}
    (output_dir / 'plan.json').write_text(json.dumps(plan, indent=2) + '\n')
    return plan


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--seed-card', type=Path, required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    args = p.parse_args()
    print(json.dumps(generate(args.seed_card, args.output_dir), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
