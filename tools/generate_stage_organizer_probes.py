#!/usr/bin/env -S uv run python
"""Regenerate the legacy 35-entry/24-slot organizer fixture and its seeds.

Current folder-based menus need a new probe; the paired verifier rejects them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

try:
    from . import ingame_edit_card as card
    from .run_meta_stage_runtime_catalog import cold_boot_vs_css_actions
    from .legacy_stage_catalog_probe import legacy_grid_selection_entries
except ImportError:
    import ingame_edit_card as card
    from run_meta_stage_runtime_catalog import cold_boot_vs_css_actions
    from legacy_stage_catalog_probe import legacy_grid_selection_entries

ROOT = Path(__file__).resolve().parents[1]
LANES = ('organize', 'cold', 'random_start', 'random_tile')
DEFAULT_SCREENSHOTS = Path('.runtime/artifacts/stage-organizer-proof/screenshots')


def pulse(button):
    return [{'frame': 0, 'buttons': [button], 'sx': .5, 'sy': .5, 'cx': .5, 'cy': .5},
            {'frame': 8, 'buttons': []}]


def random_tile_entries():
    # Clamp both axes, then position the real cursor in the random circle.
    return [{'frame': 0, 'buttons': [], 'sx': 0, 'sy': .5},
            {'frame': 60, 'sx': .5}, {'frame': 66, 'sy': 1},
            {'frame': 126, 'sy': .5}, {'frame': 132, 'sx': 1},
            {'frame': 139, 'sx': .5}, {'frame': 145, 'sy': 0},
            {'frame': 166, 'sy': .5}]


def make_scenario(lane, screenshots=DEFAULT_SCREENSHOTS):
    if lane not in LANES:
        raise ValueError('Unknown organizer lane')
    actions = cold_boot_vs_css_actions()
    for action in actions:
        if action['type'] == 'script':
            action['at']['after_frames'] = max(60, action['at'].get('after_frames', 0))
    path = lambda name: str(Path(screenshots) / f'{lane}-{name}.png')
    previous = None

    def capture(name, at):
        nonlocal previous
        actions.append({'id': f'{lane}-{name}', 'type': 'screenshot', 'at': at, 'path': path(name)})
        previous = name

    def step(name, entries, settle=180):
        anchor = {'kind': 'screenshot.saved', 'where': {'path': path(previous)}}
        actions.append({'id': f'{lane}-{name}-input', 'type': 'script', 'pad': 1,
                        'at': {**anchor, 'after_frames': 120}, 'entries': entries})
        capture(name, {**anchor, 'after_frames': 120 + max(e['frame'] for e in entries) + settle})

    entries = legacy_grid_selection_entries(0 if lane == 'organize' else 25)
    start = {'kind': 'stage_select.state', 'where': {'menu_key': 'vs_sss', 'ready': True, 'lockout': 0}}
    actions.append({'id': f'{lane}-position-input', 'type': 'script', 'pad': 1,
                    'at': {**start, 'after_frames': 120}, 'entries': entries})
    capture('baseline', {**start, 'after_frames': 120 + entries[-1]['frame'] + 180})
    if lane == 'organize':
        step('grabbed', pulse('X'))
        step('forward', pulse('R'))
        step('backward', pulse('L'))
        step('neighbor', pulse('D_RIGHT'))
        step('canceled', pulse('B'))
        step('grab-again', pulse('X'))
        step('insert-preview', pulse('R'))
        step('insert-saved', pulse('A'), 360)
        step('source-disabled', pulse('Z'), 360)
        step('options', pulse('Y'))
        step('copy-disabled', pulse('A'), 480)
        step('copy-closed', pulse('B'))
        step('copy-enabled', pulse('Z'), 180)
        # Random badges above are draft state. One B flushes the batch and
        # returns to CSS automatically; stopping in SSS would not persist it.
        step('left', pulse('B'), 600)
    elif lane.startswith('random_'):
        step('empty', pulse('Z'), 360)
        if lane == 'random_tile':
            step('empty-circle', random_tile_entries())
        step('empty-refused', pulse('START' if lane == 'random_start' else 'A'), 240)
        if lane == 'random_tile':
            # Stay on page one; position slot one without another page press.
            step('return-to-copy', legacy_grid_selection_entries(1))
        step('one-enabled', pulse('Z'), 360)
        if lane == 'random_tile':
            step('one-circle', random_tile_entries())
        actions.append({'id': f'{lane}-play-input', 'type': 'script', 'pad': 1,
                        'at': {'kind': 'screenshot.saved', 'where': {'path': path(previous)}, 'after_frames': 120},
                        'entries': pulse('START' if lane == 'random_start' else 'A')})
        capture('playing', {'kind': 'match.state', 'where': {'scene_key': 'vs_match', 'stage_identity_latched': True}, 'after_frames': 180})
    actions += [
        {'id': f'{lane}-stop', 'type': 'stop', 'at': {'kind': 'screenshot.saved', 'where': {'path': path(previous)}, 'after_frames': 100}},
        {'id': f'{lane}-failsafe', 'type': 'stop', 'at': {'frame': 18000}},
    ]
    return {'description': 'Cold isolated-card organizer proof. Only real controller inputs change guest state. '
            'Organize requires the current 35-entry Air catalog with Battlefield first; cold uses its saved output. '
            'Organize leaves SSS with B to flush its random draft; random lanes toggle off/on with net zero writes. '
            'Random lanes use the derived disposable card with only the new copy at index25 enabled. '
            'Screenshots and card readback must be checked by verify_stage_organizer_runtime.py.',
            'boot': {'iso': '.runtime/artifacts/meta_stage_decomp_main_dol.iso', 'fresh_stage_editor_card': False,
                     'visual_keepalive_interval_frames': 300},
            'timeout_seconds': 180, 'actions': actions}


def narrow_random_card(container, only_enabled):
    """Return a new container; retain records and every unrelated preference byte."""
    extracted = card.extract_editor_file(container)
    before = card.parse_editor_file(extracted.data)
    ids = [int(value, 16) for value in before['catalog_order']]
    if only_enabled not in ids or len(ids) < 26 or len(ids) != len(set(ids)):
        raise ValueError('A complete committed organizer order containing the enabled copy is required')
    disabled = (set(int(value, 16) for value in before['random_disabled']) | set(ids)) - {only_enabled}
    bank_size = len(extracted.data) // 2
    active = before['active_bank']
    old = extracted.data[active * bank_size:(active + 1) * bank_size]
    records = [old[64 + i * 80:64 + (i + 1) * 80] for i in range(before['record_count'])]
    bank = card._encoded_bank(bank_size=bank_size, generation=before['generation'] + 1, records=records,
        favorite_keys=[int(key, 16) for key in before['favorite_keys']], catalog=before['catalog'],
        catalog_order=before['catalog_order'], next_catalog_id=before['next_catalog_id'],
        music=before['music'], random_disabled=sorted(disabled), names=before['names'])
    data = bytearray(extracted.data)
    data[(1 - active) * bank_size:(2 - active) * bank_size] = bank
    rewritten = card._replace_editor_file(container, extracted, bytes(data))
    return rewritten, {'schema': 'melee.organizer_random_seed/v1',
        'source_sha1': hashlib.sha1(container).hexdigest(), 'output_sha1': hashlib.sha1(rewritten).hexdigest(),
        'only_enabled_id': f'{only_enabled:08x}', 'visible_order': before['catalog_order'],
        'random_disabled': [f'{value:08x}' for value in sorted(disabled)],
        'scope': 'Disposable proof fixture only. Native Z must disable and re-enable the final eligible stage.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    scenarios = sub.add_parser('scenarios')
    scenarios.add_argument('--output-dir', type=Path, default=ROOT / 'tools/scenarios')
    scenarios.add_argument('--screenshots-dir', type=Path, default=DEFAULT_SCREENSHOTS)
    seed = sub.add_parser('seed')
    seed.add_argument('--source-card', type=Path, required=True)
    seed.add_argument('--output-card', type=Path, required=True)
    seed.add_argument('--only-enabled-id', type=lambda text: int(text, 16), required=True)
    args = parser.parse_args()
    if args.command == 'scenarios':
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for lane in LANES:
            (args.output_dir / f'stage_organizer_{lane}_probe.json').write_text(json.dumps(make_scenario(lane, args.screenshots_dir), indent=2) + '\n')
    else:
        if args.source_card.resolve() == args.output_card.resolve() or args.output_card.exists():
            raise ValueError('Choose a new disposable output path; existing cards are never overwritten')
        data, report = narrow_random_card(args.source_card.read_bytes(), args.only_enabled_id)
        args.output_card.parent.mkdir(parents=True, exist_ok=True)
        args.output_card.write_bytes(data)
        args.output_card.with_suffix('.seed.json').write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
