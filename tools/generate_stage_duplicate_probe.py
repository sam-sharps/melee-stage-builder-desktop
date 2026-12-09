#!/usr/bin/env -S uv run python
"""Regenerate the legacy linear 24-slot stage-copy and options fixture.

Current folder-based menus need a new probe; the paired verifier rejects them.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

try:
    from .run_meta_stage_runtime_catalog import cold_boot_vs_css_actions
    from .legacy_stage_catalog_probe import legacy_grid_selection_entries
except ImportError:
    from run_meta_stage_runtime_catalog import cold_boot_vs_css_actions
    from legacy_stage_catalog_probe import legacy_grid_selection_entries

DEFAULT_SCREENSHOTS = Path('.runtime/artifacts/stage-duplicate-proof/screenshots')
YOSHI_ID = 0x1443B135


def pulse(button):
    return [{'frame': 0, 'buttons': [button], 'sx': .5, 'sy': .5, 'cx': .5, 'cy': .5},
            {'frame': 8, 'buttons': []}]


def make_probe(copies=6, full=True, screenshots=DEFAULT_SCREENSHOTS):
    if isinstance(copies, bool) or not 2 <= copies <= 12:
        raise ValueError('copies must be in 2..12')
    actions = cold_boot_vs_css_actions()
    checkpoints = []
    previous = None
    path = lambda name: str(Path(screenshots) / ('duplicate-' + name + '.png'))

    def capture(name, at, state=0, action=None, copied=0, selection=None, kind='stage_select.state'):
        nonlocal previous
        actions.append({'id': 'duplicate-' + name, 'type': 'screenshot', 'at': at, 'path': path(name)})
        checkpoints.append(dict(name=name, state=state, action=action, copied=copied,
                                selection=selection, kind=kind))
        previous = name

    def step(name, button, state=1, action=None, copied=0, selection=None, settle=90, kind='stage_select.state'):
        anchor = {'kind': 'screenshot.saved', 'where': {'path': path(previous)}}
        actions.append({'id': 'duplicate-' + name + '-input', 'type': 'script', 'pad': 1,
                        'at': {**anchor, 'after_frames': 30}, 'entries': pulse(button)})
        capture(name, {**anchor, 'after_frames': 38 + settle}, state, action, copied, selection, kind)

    entries = legacy_grid_selection_entries(2)
    start = {'kind': 'stage_select.state', 'where': {'menu_key': 'vs_sss', 'ready': True, 'lockout': 0}}
    actions.append({'id': 'duplicate-position-input', 'type': 'script', 'pad': 1,
                    'at': {**start, 'after_frames': 120}, 'entries': entries})
    capture('baseline', {**start, 'after_frames': 120 + entries[-1]['frame'] + 120}, selection=YOSHI_ID)
    step('original-options', 'Y', action=0, selection=YOSHI_ID)
    for number in range(1, copies + 1):
        if number > 1:
            step(f'copy{number}-close', 'B', state=0, copied=number-1)
            # Reopening defaults to Edit on an editable copy. This is the
            # user's frozen path, and its long help label must be rendered.
            step(f'copy{number}-edit-detail', 'Y', action=6, copied=number-1)
            step(f'copy{number}-duplicate-detail', 'D_DOWN', action=0, copied=number-1)
        step(f'copy{number}-saved', 'A', action=0, copied=number, settle=360)
    if full:
        step('details-close', 'B', state=0, copied=copies)
        step('details-edit', 'Y', action=6, copied=copies)
        step('details-duplicate', 'D_DOWN', action=0, copied=copies)
        step('details-rename', 'D_DOWN', action=8, copied=copies)
        step('rename-open', 'A', state=11, copied=copies)
        step('rename-cancel', 'B', action=8, copied=copies)
        step('details-music', 'D_DOWN', action=4, copied=copies)
        step('music-open', 'A', state=5, copied=copies, settle=180)
        step('music-back', 'B', action=4, copied=copies, settle=180)
        step('details-move', 'D_DOWN', action=7, copied=copies)
        step('move-open', 'A', state=7, copied=copies)
        step('move-cancel', 'B', state=0, copied=copies)
        step('delete-options', 'Y', action=6, copied=copies)
        step('details-back', 'D_UP', action=5, copied=copies)
        step('details-delete', 'D_UP', action=1, copied=copies)
        step('delete-confirmation', 'A', state=2, action=1, copied=copies)
        step('delete-cancel', 'B', action=1, copied=copies)
        step('all-options-closed', 'B', state=0, copied=copies)
        step('random-toggled', 'Z', state=0, copied=copies)
        step('random-restored', 'Z', state=0, copied=copies)
    else:
        step('all-options-closed', 'B', state=0, copied=copies)
    step('left-to-css', 'B', copied=copies, settle=480, kind='character_select.state')
    actions += [
        {'id': 'duplicate-stop', 'type': 'stop', 'at': {'kind': 'screenshot.saved',
            'where': {'path': path(previous)}, 'after_frames': 120}},
        {'id': 'duplicate-failsafe', 'type': 'stop', 'at': {'frame': 24000}},
    ]
    scenario = {'description': 'Controller-only repeated stage duplication. Requires a disposable copy of '
        'the migrated Air generation11 editor card (one Fountain copy, next logical ID2), with original '
        'Yoshi at catalog index2. Reopens default Edit between copies; full mode exercises every action '
        'detail, rename/music/move/delete cancellation, and net-zero random toggles. Never resets a card. '
        'Run verify_stage_duplicate_runtime.py against exact ISO, seed and resulting isolated runtime.',
        'boot': {'iso': '.runtime/artifacts/meta_stage_decomp_main_dol.iso', 'fresh_stage_editor_card': False,
                 'visual_keepalive_interval_frames': 300},
        'timeout_seconds': 260 if copies > 6 else 240, 'actions': actions}
    return scenario, checkpoints


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--copies', type=int, default=6)
    parser.add_argument('--minimal', action='store_true')
    parser.add_argument('--screenshots', type=Path, default=DEFAULT_SCREENSHOTS)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    scenario, _ = make_probe(args.copies, not args.minimal, args.screenshots)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(scenario, indent=2) + '\n')
    print(args.output)


if __name__ == '__main__':
    main()
