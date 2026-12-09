#!/usr/bin/env -S uv run python
"""Verify the legacy 24-slot repeated-copy fixture, panels, and saved data."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

try:
    from .generate_stage_duplicate_probe import make_probe, YOSHI_ID
    from .verify_stage_music_runtime import card_evidence
except ImportError:
    from generate_stage_duplicate_probe import make_probe, YOSHI_ID
    from verify_stage_music_runtime import card_evidence


def verify(runtime, iso_sha1, seed_card, build_summary, copies=6, full=True):
    runtime, seed_card = Path(runtime), Path(seed_card)
    scenario, checkpoints = make_probe(copies, full)
    checks, shots = [], {}

    def check(name, passed, detail=None):
        checks.append(dict(name=name, passed=bool(passed), detail=detail))

    def finish():
        return {'schema': 'melee.stage_duplicate_runtime_proof/v1',
            'passed': all(item['passed'] for item in checks), 'checks': checks,
            'expected_iso_sha1': iso_sha1, 'copies': copies, 'full_options': full,
            'screenshots': shots,
            'visual_review': 'Review original pixels separately for readable, unclipped names and help text; telemetry alone does not prove text appearance.'}

    try:
        seed, _, seed_records = card_evidence(seed_card)
        summary = json.loads(Path(build_summary).read_text())
        package = next(row for row in summary['stages']
                       if row.get('stage_slug') == 'neutral_templates/yoshis_story')
        package_identity = {'package_version': package['package_version'],
                            'identity_version': package['identity_version'],
                            'package_sha1': package['package_sha1']}
        result = json.loads((runtime / 'artifacts/last_scenario_result.json').read_text())
        events = [json.loads(line) for line in Path(result['events_archive_path']).read_text().splitlines() if line]
        files = list((runtime / 'dolphin-user/GC/USA/Card A').glob('*-MeleeStageBuilder.gci'))
        if len(files) != 1:
            raise ValueError('Expected exactly one saved editor card')
        final, version, final_records = card_evidence(files[0])
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        check('evidence_readable', False, str(exc))
        return finish()
    check('seed_contract', seed['generation'] == 11 and seed['next_catalog_id'] == 2
          and len(seed['catalog']) == 1 and len(seed['catalog_order']) > 2
          and seed['catalog_order'][2] == f'{YOSHI_ID:08x}'
          and not any(row['stage_id_hash'] == f'{YOSHI_ID:08x}' for row in seed['stages']), seed['generation'])
    process = result.get('dolphin_process', {})
    profile = process.get('launch_profile', {})
    check('normal_completion', result.get('status') == 'ok' and process.get('returncode') == 0
          and not process.get('timed_out') and not process.get('force_killed'))
    check('exact_iso', profile.get('iso', {}).get('sha1') == iso_sha1)
    check('cold_boot', profile.get('load_state') is None and not any(
        event.get('kind', '').startswith('savestate.load') for event in events))
    check('controller_only', not any(event.get('kind') in ('memory.write', 'guest.write', 'guest_write.applied',
        'fighter.teleported', 'stage_select.cursor_snapped') or event.get('kind', '').startswith('guest_write')
        for event in events))
    observed = [event.get('payload', {}).get('catalog') or {} for event in events
                if event.get('kind') == 'stage_select.state'
                and event.get('payload', {}).get('menu_key') == 'vs_sss'
                and event.get('payload', {}).get('catalog', {}).get('ids')]
    legacy_layout = bool(observed) and all(
        value.get('slots_per_page') == 24 and value.get('grid_columns') == 6
        and not value.get('folder_mapping') for value in observed)
    check('legacy_fixture_layout', legacy_layout,
          'Legacy-only fixture: requires the linear 24-slot, six-column catalog. '
          'The current catalog has 128 slots per folder and columns derived '
          'from the folder count. Prepare a new controller probe using '
          'run_meta_stage_runtime_catalog.catalog_grid_selection_entries and live '
          'pages/slots mappings; do not apply page*24 arithmetic to current evidence.')
    if not legacy_layout:
        return finish()
    end = max((event.get('frame', 0) for event in events), default=0)
    missing = []
    for action in scenario['actions']:
        ident, kind = action['id'], action['type']
        if ident.endswith('failsafe'):
            continue
        if kind == 'screenshot':
            stem = Path(action['path']).stem
            rows = [e for e in events if e.get('kind') == 'screenshot.saved'
                    and Path(e.get('payload', {}).get('path', '')).stem == stem]
            if len(rows) != 1:
                missing.append(ident)
                continue
            image = Path(rows[0]['payload']['path'])
            if not image.is_file():
                missing.append(ident + ':missing-file')
                continue
            shots[stem.removeprefix('duplicate-')] = {'path': str(image), 'frame': rows[0]['frame'],
                'sha1': hashlib.sha1(image.read_bytes()).hexdigest()}
        else:
            event_kind = {'script': 'input.script.loaded', 'stop': 'emulation.stop_requested'}[kind]
            rows = [e for e in events if e.get('kind') == event_kind and e.get('payload', {}).get('action_id') == ident]
            if len(rows) != 1:
                missing.append(ident)
            elif kind == 'script' and rows[0]['payload'].get('base_frame', rows[0]['frame']) + max(
                    entry['frame'] for entry in action['entries']) > end:
                missing.append(ident + ':unfinished')
    check('all_inputs_and_captures_completed', not missing, missing)
    check('completed_through_live_frames', bool(shots.get('left-to-css'))
          and end >= shots.get('left-to-css', {}).get('frame', end) + 100)

    def snapshot(point):
        frame = shots.get(point['name'], {}).get('frame', -1)
        if point['kind'] == 'character_select.state':
            # CSS is change-emitted, unlike the SSS heartbeat. Retain its last
            # state only within the latest positively identified CSS scene.
            scenes = [e for e in events if e.get('kind') == 'scene.changed' and e.get('frame', -1) <= frame]
            if not scenes or scenes[-1].get('payload', {}).get('current', {}).get('scene_key') != 'vs_css':
                return {}
            entered = scenes[-1]['frame']
            rows = [e for e in events if e.get('kind') == point['kind']
                    and entered <= e.get('frame', -1) <= frame]
            return rows[-1].get('payload', {}) if rows else {}
        rows = [e for e in events if e.get('kind') == point['kind'] and 0 <= frame - e.get('frame', -1000) <= 30]
        return rows[-1].get('payload', {}) if rows else {}

    def hovered_id(state):
        catalog = state.get('catalog') or {}
        ids = catalog.get('ids', [])
        page, slot = state.get('custom_stage_page_index'), state.get('slot_index')
        if (catalog.get('slots_per_page') != 24 or catalog.get('grid_columns') != 6
                or not isinstance(page, int) or not isinstance(slot, int)
                or page < 0 or not 0 <= slot < 24):
            return None
        index = page * 24 + slot
        return ids[index] if index < len(ids) else None

    baseline_state = snapshot(checkpoints[0])
    baseline = baseline_state.get('catalog') or {}
    original = baseline.get('ids', [])
    original_flags = dict(zip(original, baseline.get('random_enabled', [])))
    expected_new_ids = set(range(2, copies + 2))
    check('initial_yoshi_selected', len(original) > 2 and original[2] == YOSHI_ID
          and hovered_id(baseline_state) == YOSHI_ID)
    check('seed_order_relative_preserved', [x for x in original if f'{x:08x}' in seed['catalog_order']] ==
          [int(x, 16) for x in seed['catalog_order'] if int(x, 16) in original])
    check('seed_random_flags', all(original_flags.get(x) == (f'{x:08x}' not in seed['random_disabled']) for x in original))
    last_order = original
    for point in checkpoints:
        name, copied = point['name'], point['copied']
        state = snapshot(point)
        if point['kind'] == 'character_select.state':
            check(name + '_alive', state.get('menu_key') == 'vs_css' and state.get('ready') is True
                  and state.get('start_actionable') is True)
            continue
        catalog = state.get('catalog') or {}
        order = catalog.get('ids', [])
        ids = set(range(2, copied + 2))
        selected = point['selection'] if point['selection'] is not None else (copied + 1 if copied else YOSHI_ID)
        check(name + '_catalog', catalog.get('status') == 2 and catalog.get('result') == 0
              and len(order) == len(original) + copied and len(set(order)) == len(order)
              and set(order) == set(original) | ids
              and [x for x in order if x not in ids] == original, catalog)
        check(name + '_panel', catalog.get('manage_state') == point['state']
              and (point['action'] is None or catalog.get('manage_action') == point['action'])
              and (hovered_id(state) == selected if point['state'] == 0
                   else catalog.get('selection_id') == selected), catalog)
        expected_flags = {**original_flags, **{x: original_flags.get(YOSHI_ID) for x in ids}}
        if name == 'random-toggled':
            expected_flags[selected] = not expected_flags[selected]
        actual_flags = dict(zip(order, catalog.get('random_enabled', [])))
        check(name + '_random_flags', actual_flags == expected_flags)
        if name in ('music-open', 'music-back'):
            music = snapshot({**point, 'kind': 'stage_music.state'})
            expected_music_state = 1 if name == 'music-open' else 0
            check(name + '_music_completed', music.get('ui_state') == expected_music_state
                  and music.get('stage_id') == (selected if name == 'music-open' else 0)
                  and music.get('result') == 0, music)
        if name.startswith('copy') and name.endswith('-saved') and copied > 1:
            check(name + '_inserted_after_source', copied in order and copied + 1 in order
                  and order.index(copied + 1) == order.index(copied) + 1)
        if copied == copies:
            last_order = order
    expected_catalog = list(seed['catalog']) + [dict(stage_id_hash=f'{i:08x}',
        package_stage_id_hash=f'{YOSHI_ID:08x}', kind='copy', base=package_identity) for i in sorted(expected_new_ids)]
    check('saved_copy_identity', sorted(final['catalog'], key=lambda x: x['stage_id_hash']) ==
          sorted(expected_catalog, key=lambda x: x['stage_id_hash']), final['catalog'])
    check('exact_transactions', final['generation'] == seed['generation'] + copies, final['generation'])
    check('next_copy_id', final['next_catalog_id'] == copies + 2)
    check('motion_capable_valid_banks', version in (10, 11) and not final['bank_errors'] and final['valid_banks'] == [0, 1])
    check('prior_records_preserved', final_records == seed_records)
    for key in ('favorite_keys', 'music', 'names', 'random_disabled'):
        check(key + '_preserved', final[key] == seed[key])
    check('prior_stage_edits_preserved', all(stage in final['stages'] for stage in seed['stages']))
    check('copy_records_empty', all(not stage['records'] for stage in final['stages']
          if int(stage['stage_id_hash'], 16) in expected_new_ids))
    check('saved_visible_order', [int(x, 16) for x in final['catalog_order'] if int(x, 16) in last_order] == last_order)
    report = finish()
    report['seed_sha1'] = hashlib.sha1(seed_card.read_bytes()).hexdigest()
    report['final_card_sha1'] = hashlib.sha1(files[0].read_bytes()).hexdigest()
    report['expected_display_names'] = [f"Yoshi's Story Copy {i}" for i in sorted(expected_new_ids)]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--expected-iso-sha1', required=True)
    parser.add_argument('--seed-card', type=Path, required=True)
    parser.add_argument('--build-summary', type=Path, required=True)
    parser.add_argument('--copies', type=int, default=6)
    parser.add_argument('--minimal', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = verify(args.runtime, args.expected_iso_sha1, args.seed_card, args.build_summary, args.copies, not args.minimal)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']),
        'failures': [x for x in report['checks'] if not x['passed']]}, indent=2))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
