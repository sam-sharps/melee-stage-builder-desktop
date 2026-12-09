#!/usr/bin/env -S uv run python
"""Verify the legacy 35-entry organizer fixture and its linear 24-slot grid."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

try:
    from .generate_stage_organizer_probes import LANES, make_scenario
    from .verify_stage_music_runtime import card_evidence
except ImportError:
    from generate_stage_organizer_probes import LANES, make_scenario
    from verify_stage_music_runtime import card_evidence


def inserted(order, source, target):
    result = list(order)
    result.insert(target, result.pop(source))
    return result


def verify(runs, iso_sha1, seed_card, random_seed_card):
    checks, events, cards, shots, results, records, versions, card_hashes = [], {}, {}, {}, {}, {}, {}, {}

    def check(name, passed, detail=None):
        checks.append({'name': name, 'passed': bool(passed), 'detail': detail})

    def snap(lane, name, kind='stage_select.state'):
        frame = shots.get(f'{lane}-{name}', {}).get('frame', -1)
        rows = [row for row in events.get(lane, []) if row.get('kind') == kind
                and 0 <= frame - row.get('frame', -1000) <= 30]
        return rows[-1].get('payload', {}) if rows else {}

    def catalog(lane, name):
        return snap(lane, name).get('catalog') or {}

    def flags(state):
        return dict(zip(state.get('ids', []), state.get('random_enabled', [])))

    def finish():
        return {'schema': 'melee.stage_organizer_runtime_proof/v1', 'passed': all(item['passed'] for item in checks),
                'expected_iso_sha1': iso_sha1, 'seed_sha1': hashlib.sha1(seed_card.read_bytes()).hexdigest(),
                'random_seed_sha1': hashlib.sha1(random_seed_card.read_bytes()).hexdigest(),
                'checks': checks, 'screenshots': shots, 'cards': cards,
                'visual_review': 'Separate original-pixel review must assess tile names, order, ghost/drop position and eligibility badges.'}

    seed, _, seed_records = card_evidence(seed_card)
    random_seed, _, random_records = card_evidence(random_seed_card)
    original = [int(value, 16) for value in seed['catalog_order']]
    check('seed_has_current_35_entry_order', len(original) == 35 and original[0] == 0x3875B3BD, original)
    check('all_four_lanes', set(runs) == set(LANES), sorted(runs))
    for lane in LANES:
        runtime = Path(runs.get(lane, '/nonexistent'))
        events[lane], cards[lane], records[lane] = [], {}, []
        try:
            result = json.loads((runtime / 'artifacts/last_scenario_result.json').read_text())
            results[lane] = result
            events[lane] = [json.loads(line) for line in Path(result['events_archive_path']).read_text().splitlines() if line]
            check(lane + '_events_readable', bool(events[lane]))
        except (OSError, ValueError, KeyError) as exc:
            check(lane + '_events_readable', False, str(exc))
            continue
        process = result.get('dolphin_process', {})
        profile = process.get('launch_profile', {})
        check(lane + '_completed', result.get('status') == 'ok' and process.get('returncode') == 0
              and not process.get('timed_out') and not process.get('force_killed'))
        check(lane + '_exact_iso', profile.get('iso', {}).get('sha1') == iso_sha1)
        check(lane + '_cold_boot', profile.get('load_state') is None and not any(
            row.get('kind', '').startswith('savestate.load') for row in events[lane]))
        check(lane + '_no_guest_injection', not any(row.get('kind') in (
            'guest_memory.poked', 'meta_stage.bundle_loaded', 'stage_editor.records_injected') for row in events[lane]))
        missing = [action.get('id') for action in result.get('pending_actions', [])
                   if not action.get('completed') and not action.get('id', '').endswith('failsafe')]
        end = max((row.get('frame', 0) for row in events[lane]), default=0)
        for action in make_scenario(lane)['actions']:
            ident, kind = action['id'], action['type']
            if ident.endswith('failsafe'):
                continue
            if kind == 'screenshot':
                name = Path(action['path']).stem
                rows = [row for row in events[lane] if row.get('kind') == 'screenshot.saved'
                        and Path(row.get('payload', {}).get('path', '')).stem == name]
                if len(rows) == 1:
                    path = Path(rows[0]['payload']['path'])
                    shots[name] = {'path': str(path), 'frame': rows[0]['frame'], 'lane': lane,
                                   'sha1': hashlib.sha1(path.read_bytes()).hexdigest() if path.is_file() else None}
                if len(rows) != 1 or not shots.get(name, {}).get('sha1'):
                    missing.append(ident)
            else:
                event_kind = {'script': 'input.script.loaded', 'stop': 'emulation.stop_requested'}[kind]
                rows = [row for row in events[lane] if row.get('kind') == event_kind
                        and row.get('payload', {}).get('action_id') == ident]
                if len(rows) != 1:
                    missing.append(ident)
                elif kind == 'script' and rows[0]['payload'].get('base_frame', rows[0]['frame']) + max(
                        entry['frame'] for entry in action['entries']) > end:
                    missing.append(ident + ':unfinished')
        check(lane + '_required_actions', not missing, missing)
        files = list((runtime / 'dolphin-user/GC/USA/Card A').glob('*-MeleeStageBuilder.gci'))
        try:
            if len(files) != 1:
                raise ValueError(f'Expected one editor card; found {len(files)}')
            cards[lane], versions[lane], records[lane] = card_evidence(files[0])
            card_hashes[lane] = hashlib.sha1(files[0].read_bytes()).hexdigest()
            check(lane + '_card_readable', True)
        except (OSError, ValueError) as exc:
            check(lane + '_card_readable', False, str(exc))
        check(lane + '_original_record_bytes_preserved', records[lane] == seed_records)
        check(lane + '_favorites_preserved', cards[lane].get('favorite_keys') == seed.get('favorite_keys'))
        # v10 adds component motion; its random exclusions retain the v8/v9
        # contract. Keep the allowlist explicit so unknown schemas fail closed.
        check(lane + '_random_capable_card', versions.get(lane) in (8, 9, 10, 11), versions.get(lane))
        check(lane + '_names_preserved', cards[lane].get('names') == seed.get('names'))

    observed = [event.get('payload', {}).get('catalog') or {}
                for lane_events in events.values() for event in lane_events
                if event.get('kind') == 'stage_select.state'
                and event.get('payload', {}).get('menu_key') == 'vs_sss'
                and event.get('payload', {}).get('catalog', {}).get('ids')]
    legacy_layout = bool(observed) and all(
        value.get('slots_per_page') == 24 and value.get('grid_columns') == 6
        and not value.get('folder_mapping') for value in observed)
    check('legacy_fixture_layout', legacy_layout,
          'Legacy-only fixture: its 35-entry seed and insertion targets require '
          'the linear 24-slot, six-column catalog. The current catalog has '
          '128 slots per folder and columns derived from the folder count; '
          'prepare a same-folder controller probe with '
          'run_meta_stage_runtime_catalog.catalog_grid_selection_entries and live '
          'pages/slots mappings; do not relabel this fixture as current proof.')
    if not legacy_layout:
        return finish()
    baseline = catalog('organize', 'baseline')
    check('baseline_order_matches_seed', baseline.get('ids') == original)
    source = original[0] if original else 0
    baseline_flags = {identity: f'{identity:08x}' not in seed.get('random_disabled', []) for identity in original}
    check('baseline_flags_match_seed', flags(baseline) == baseline_flags)
    expected = inserted(original, 0, 24) if len(original) > 24 else []
    for name, order, target in [('grabbed', original, 0), ('forward', expected, 24),
                               ('backward', original, 0), ('neighbor', inserted(original, 0, 1) if original else [], 1),
                               ('grab-again', original, 0), ('insert-preview', expected, 24)]:
        state = catalog('organize', name)
        check(name + '_stable_insertion', state.get('ids') == order and state.get('grabbed_stage_id') == source
              and state.get('grab_index') == target and state.get('manage_state') == 7, state)
        check(name + '_follows_target_page', snap('organize', name).get('custom_stage_page_index') == target // 24)
    for name, order in [('canceled', original), ('insert-saved', expected)]:
        state = catalog('organize', name)
        check(name + '_settled_order', state.get('ids') == order and state.get('grabbed_stage_id') == 0
              and state.get('manage_state') == 0 and state.get('status') == 2 and state.get('result') == 0, state)
    check('cancel_preserves_random_flags', flags(catalog('organize', 'canceled')) == baseline_flags)
    source_disabled = dict(baseline_flags)
    source_disabled[source] = False
    check('source_toggle_draft', flags(catalog('organize', 'source-disabled')) == source_disabled)
    copied = catalog('organize', 'copy-disabled')
    new_ids = set(copied.get('ids', [])) - set(original)
    copy_id = next(iter(new_ids)) if len(new_ids) == 1 else 0
    final_order = expected[:25] + [copy_id] + expected[25:]
    check('duplicate_inserts_one_new_logical_copy', copy_id != 0 and copied.get('ids') == final_order
          and copied.get('selection_id') == copy_id, copied)
    check('copy_inherits_disabled', flags(copied) == {**source_disabled, copy_id: False})
    final_flags = {**source_disabled, copy_id: True}
    check('copy_toggle_independent', flags(catalog('organize', 'copy-enabled')) == final_flags)
    check('cold_order_and_flags', catalog('cold', 'baseline').get('ids') == final_order
          and flags(catalog('cold', 'baseline')) == final_flags)
    expected_disabled = sorted(f'{identity:08x}' for identity, enabled in final_flags.items() if not enabled)
    expected_music = list(seed.get('music', []))
    inherited_music = next((value for value in expected_music if int(value['stage_id_hash'], 16) == source), None)
    if inherited_music:
        expected_music.append({**inherited_music, 'stage_id_hash': f'{copy_id:08x}'})
    expected_music.sort(key=lambda value: value['stage_id_hash'])
    for lane in LANES:
        check(lane + '_saved_order', cards[lane].get('catalog_order') == [f'{identity:08x}' for identity in final_order])
        check(lane + '_music_preserved', cards[lane].get('music') == expected_music)
        check(lane + '_prior_copies_preserved', all(value in cards[lane].get('catalog', []) for value in seed.get('catalog', [])))
        check(lane + '_only_expected_copy_added', len(cards[lane].get('catalog', [])) == len(seed.get('catalog', [])) + 1)
    for lane in ('organize', 'cold'):
        check(lane + '_saved_flags', cards[lane].get('random_disabled') == expected_disabled)
    check('organize_three_transactions', cards['organize'].get('generation') == seed['generation'] + 3,
          {'before': seed['generation'], 'after': cards['organize'].get('generation')})
    check('organize_left_to_css', snap('organize', 'left', 'character_select.state').get('menu_key') == 'vs_css')
    for before_name, after_name in [('insert-saved', 'source-disabled'), ('copy-closed', 'copy-enabled')]:
        begin = shots.get('organize-' + before_name, {}).get('frame', -1)
        end = shots.get('organize-' + after_name, {}).get('frame', -1)
        card_rows = [row for row in events['organize'] if row.get('kind') == 'stage_editor.state'
                     and begin < row.get('frame', -1) <= end]
        check(after_name + '_no_card_write', bool(card_rows) and not any(
            row.get('payload', {}).get('card_state') == 11 for row in card_rows))
    check('cold_card_unchanged', bool(card_hashes.get('organize')) and card_hashes.get('organize') == card_hashes.get('cold'))
    random_disabled = sorted(f'{identity:08x}' for identity in final_order if identity != copy_id)
    check('random_seed_is_exact_single_copy_pool', random_seed.get('random_disabled') == random_disabled
          and random_seed.get('catalog_order') == [f'{identity:08x}' for identity in final_order]
          and random_records == seed_records and random_seed.get('music') == expected_music)
    for lane in ('random_start', 'random_tile'):
        for name, enabled in [('baseline', True), ('empty', False), ('empty-refused', False), ('one-enabled', True)]:
            state = catalog(lane, name)
            check(lane + '_' + name + '_pool', state.get('ids') == final_order and flags(state) == {
                identity: enabled and identity == copy_id for identity in final_order}
                and state.get('random_pool_count') == int(enabled) and state.get('status') == 2
                and state.get('result') == 0, state)
        empty = shots.get(lane + '-empty', {}).get('frame', -1)
        refused = shots.get(lane + '-empty-refused', {}).get('frame', -1)
        one = shots.get(lane + '-one-enabled', {}).get('frame', -1)
        check(lane + '_empty_does_not_start_match', 0 <= empty < refused < one and not any(
            row.get('kind') == 'match.state' and row.get('frame', -1) < one for row in events[lane])
            and snap(lane, 'empty-refused').get('ready') is True)
        rejections = [row for row in events[lane] if row.get('kind') == 'random_stage.selection'
                      and empty < row.get('frame', -1) <= refused]
        check(lane + '_empty_random_refused', any(row.get('payload', {}).get('selected_sss_slot') == -1
              and row['payload'].get('had_enabled_slot') == 0 for row in rejections), rejections)
        match = snap(lane, 'playing', 'match.state')
        music = snap(lane, 'playing', 'stage_music.state')
        state = catalog(lane, 'one-enabled')
        asset = dict(zip(state.get('ids', []), state.get('assets', []))).get(copy_id)
        picks = [row for row in events[lane] if row.get('kind') == 'random_stage.selection'
                 and row.get('frame', -1) > one and row.get('payload', {}).get('had_enabled_slot') == 1]
        check(lane + '_only_enabled_logical_copy_launched', match.get('stage_identity_latched') is True
              and match.get('scene_key') == 'vs_match' and match.get('match_local_frame', -1) >= 60
              and music.get('selected_stage_id') == copy_id and match.get('custom_stage_sss_slot') == asset
              and len(picks) == 1 and picks[0]['payload'].get('selected_sss_slot') == asset,
              {'match': match, 'music': music, 'asset': asset, 'picks': picks})
        check(lane + '_net_zero_card_unchanged', card_hashes.get(lane) == hashlib.sha1(random_seed_card.read_bytes()).hexdigest())
        check(lane + '_flags_still_persisted', cards[lane].get('random_disabled') == random_disabled)
    for name, shot in shots.items():
        if name.endswith(('-playing', '-left')):
            continue
        state = catalog(shot['lane'], name.removeprefix(shot['lane'] + '-'))
        check(name + '_grid_contract', state.get('slots_per_page') == 24 and state.get('grid_columns') == 6
              and len(state.get('ids', [])) == state.get('count')
              and len(state.get('random_enabled', [])) == state.get('count'))
    pids = [results.get(lane, {}).get('dolphin_process', {}).get('pid') for lane in LANES]
    check('four_isolated_processes', all(isinstance(pid, int) and pid > 0 for pid in pids) and len(set(pids)) == 4, pids)
    check('four_isolated_runtimes', len({Path(value).resolve() for value in runs.values()}) == 4)
    return finish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for lane in LANES:
        parser.add_argument('--' + lane.replace('_', '-'), type=Path, required=True)
    parser.add_argument('--expected-iso-sha1', required=True)
    parser.add_argument('--seed-card', type=Path, required=True)
    parser.add_argument('--random-seed-card', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = verify({lane: getattr(args, lane) for lane in LANES}, args.expected_iso_sha1, args.seed_card, args.random_seed_card)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']),
                      'failures': [check for check in report['checks'] if not check['passed']]}, indent=2))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
