#!/usr/bin/env -S uv run python
"""Verify deferred random-flag bank writes, boundary ordering, and cold persistence."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

try:
    from .generate_lazy_random_probes import LANES
    from .verify_stage_music_runtime import card_evidence
except ImportError:
    from generate_lazy_random_probes import LANES
    from verify_stage_music_runtime import card_evidence


def write_intervals(events):
    """Count bank transactions, not the repeated async WAIT samples."""
    intervals, active = [], None
    for e in events:
        if e.get('kind') != 'stage_editor.state':
            continue
        p, frame = e.get('payload', {}), e['frame']
        state = p.get('card_state')
        if state in (10, 11):
            if active is None:
                active = {'start': frame, 'end': frame, 'operation': p.get('card_operation')}
            active['end'] = frame
        elif active is not None:
            active.update(completion=frame, state=state, result=p.get('card_raw_result'),
                          mounted=p.get('card_mount_active'), shutdown=p.get('card_shutdown_requested'))
            intervals.append(active)
            active = None
    if active is not None:
        intervals.append(active)
    return intervals


def verify(runs, plan_path, iso_sha1):
    plan = json.loads(Path(plan_path).read_text())
    seed_path = Path(plan['seed_card'])
    seed, _, seed_records = card_evidence(seed_path)
    checks, lanes, cards, card_hashes = [], {}, {}, {}

    def check(name, ok, detail=None):
        checks.append({'name': name, 'passed': bool(ok), 'detail': detail})

    order = [int(x, 16) for x in seed['catalog_order']]
    initial_disabled = set(seed.get('random_disabled', []))
    initial = {i: f'{i:08x}' not in initial_disabled for i in order}
    after_back = {i: (not v if i in order[:2] else v) for i, v in initial.items()}
    check('seed_matches_plan', hashlib.sha1(seed_path.read_bytes()).hexdigest() == plan['seed_sha1']
          and order == plan['order'] and seed['generation'] == plan['seed_generation'])
    check('all_lanes', set(runs) == set(LANES), sorted(runs))
    for lane in LANES:
        runtime = Path(runs.get(lane, '/nonexistent'))
        try:
            result = json.loads((runtime / 'artifacts/last_scenario_result.json').read_text())
            events = [json.loads(x) for x in Path(result['events_archive_path']).read_text().splitlines() if x]
            scenario = json.loads(Path(plan['scenarios'][lane]).read_text())
            files = list((runtime / 'dolphin-user/GC/USA/Card A').glob('*-MeleeStageBuilder.gci'))
            if len(files) != 1 or not events:
                raise ValueError('Expected native events and exactly one editor card')
            saved, _, records = card_evidence(files[0])
            cards[lane], card_hashes[lane] = saved, hashlib.sha1(files[0].read_bytes()).hexdigest()
        except (KeyError, OSError, ValueError) as exc:
            check(lane + '_readable', False, str(exc))
            continue
        process = result.get('dolphin_process', {})
        profile = process.get('launch_profile', {})
        check(lane + '_completed_exact_iso', result.get('status') == 'ok' and process.get('returncode') == 0
              and not process.get('force_killed') and not process.get('timed_out')
              and profile.get('iso', {}).get('sha1') == iso_sha1)
        check(lane + '_cold_controller_only', profile.get('load_state') is None and not any(
            e['kind'] in ('guest_memory.poked', 'meta_stage.bundle_loaded', 'stage_editor.records_injected')
            or e['kind'].startswith('savestate.load') for e in events))
        # SI controller telemetry has a separate sequence counter and frame0.
        # Only the core stream shares the scenario's emulation frame clock.
        core = [e for e in events if e.get('source', 'dolphin.core') == 'dolphin.core']
        check(lane + '_ordered_event_stream', bool(core)
              and all(a['frame'] <= b['frame'] for a, b in zip(core, core[1:]))
              and all(a.get('seq', -1) < b.get('seq', 0) for a, b in zip(core, core[1:])))
        shots, scripts, missing = {}, {}, []
        end = max(e['frame'] for e in events)
        for action in scenario['actions']:
            ident, kind = action['id'], action['type']
            if ident.endswith('failsafe'):
                continue
            if kind == 'screenshot':
                rows = [e for e in events if e['kind'] == 'screenshot.saved'
                        and e['payload'].get('path') == action['path']]
                if len(rows) != 1 or not Path(action['path']).is_file() or not Path(action['path']).stat().st_size:
                    missing.append(ident)
                else:
                    shots[ident.removeprefix(lane + '-')] = rows[0]['frame']
            else:
                expected_kind = {'script': 'input.script.loaded', 'stop': 'emulation.stop_requested'}.get(kind)
                rows = [e for e in events if e['kind'] == expected_kind and e['payload'].get('action_id') == ident]
                if len(rows) != 1:
                    missing.append(ident)
                elif kind == 'script':
                    base = rows[0]['payload'].get('base_frame', rows[0]['frame'])
                    scripts[ident] = base
                    if base + max(x['frame'] for x in action['entries']) > end:
                        missing.append(ident + ':unfinished')
        missing += [x.get('id') for x in result.get('pending_actions', [])
                    if not x.get('completed') and not x.get('id', '').endswith('failsafe')]
        check(lane + '_required_actions', not missing, missing)

        def at(name, kind='stage_select.state', max_age=30):
            frame = shots.get(name, -1)
            rows = [e for e in events if e['kind'] == kind and 0 <= frame - e['frame'] <= max_age]
            return rows[-1]['payload'] if rows else {}

        def flags(payload):
            c = payload.get('catalog', {})
            ids, enabled = c.get('ids', []), c.get('random_enabled', [])
            return dict(zip(ids, map(bool, enabled))) if len(ids) == len(enabled) else {}

        baseline = at('baseline')
        expected_initial = after_back if lane == 'cold' else initial
        check(lane + '_baseline_order_and_flags', baseline.get('catalog', {}).get('ids') == order
              and flags(baseline) == expected_initial)
        expected_final = after_back if lane in ('back_music', 'cold') else dict(initial)
        if lane.startswith('launch_'):
            expected_final[order[0]] = not expected_final[order[0]]
        latencies = []
        if lane != 'cold':
            check(lane + '_draft_visible_ready', flags(at('draft')) == expected_final
                  and at('draft').get('catalog', {}).get('status') == 2
                  and at('draft').get('catalog', {}).get('manage_state') == 0)
            sequence = [0, 0] if lane == 'netzero' else plan['burst_indices'] if lane == 'back_music' else [0]
            cursor, desired = 0, dict(initial)
            start = scripts.get(lane + '-draft-input', -1)
            draft_action = next(a for a in scenario['actions'] if a['id'] == lane + '-draft-input')
            toggle_ticks = [e['frame'] for e in draft_action['entries'] if 'Z' in e.get('buttons', [])]
            rows = [e for e in events if e['kind'] == 'stage_select.state'
                    and start <= e['frame'] <= shots.get('draft', -1)]
            for index, tick in zip(sequence, toggle_ticks):
                desired[order[index]] = not desired[order[index]]
                while cursor < len(rows) and (rows[cursor]['frame'] < start + tick
                        or flags(rows[cursor]['payload']) != desired):
                    cursor += 1
                # SSS emits at least every15 frames; allow its sampling delay
                # plus the controller's two-frame input handoff.
                if cursor == len(rows) or rows[cursor]['frame'] > start + tick + 18:
                    break
                latencies.append(rows[cursor]['frame'] - start - tick)
                cursor += 1
            else:
                cursor = -1
            check(lane + '_every_toggle_observed', cursor == -1 and len(latencies) == len(sequence), latencies)
        if lane == 'back_music':
            catalog = at('music').get('catalog', {})
            check('music_picker_opened', catalog.get('manage_state') == 5, catalog)
            check('music_cancel_keeps_random_draft', flags(at('draft-retained')) == expected_final
                  and at('draft-retained').get('catalog', {}).get('manage_state') == 0)
        intervals = write_intervals(events)
        boundary = scripts.get(lane + '-boundary-input')
        expected_writes = 0 if lane in ('netzero', 'cold') else 1
        check(lane + '_bank_write_count', len(intervals) == expected_writes, intervals)
        check(lane + '_no_write_before_boundary', not intervals or boundary is not None
              and all(i['start'] >= boundary for i in intervals))
        # Boundary continuation can shut the card down in the same frame as
        # DONE, publishing reset IDLE before Dolphin samples it. Both require
        # successful bank generation/readback below and released ownership.
        check(lane + '_writes_complete', all(i.get('state') in (0, 16) and i.get('result') == 0
              and i.get('mounted') == 0 for i in intervals), intervals)
        check(lane + '_no_card_errors', not any(e['kind'] == 'stage_editor.state'
              and e['frame'] >= shots.get('baseline', 0) and e['payload'].get('card_state') == 17 for e in events))
        check(lane + '_card_telemetry_present', any(e['kind'] == 'stage_editor.state' for e in events)
              and any(e['kind'] == 'frame.progress' and e['frame'] >= shots.get('baseline', 0) for e in events))
        if boundary is not None:
            destination = 'vs_match' if lane.startswith('launch_') else 'vs_css'
            transitions = [e['frame'] for e in events if e['kind'] == 'scene.changed' and e['frame'] >= boundary
                           and e['payload'].get('current', {}).get('scene_key') == destination]
            check(lane + '_transition_after_commit', bool(transitions) and (not intervals
                  or 'completion' in intervals[-1] and transitions[0] >= intervals[-1]['completion']), transitions)
            kind = 'match.state' if lane.startswith('launch_') else 'character_select.state'
            # CSS emits on changes rather than a periodic heartbeat. Its scene
            # transition must also occur after this lane's boundary input.
            finished = at('finished', kind, 30 if lane.startswith('launch_') else 300)
            check(lane + '_destination_reached', finished.get('scene_key') == destination
                  and (finished.get('stage_identity_latched') is True if lane.startswith('launch_') else finished.get('ready') is True), finished)
        if lane.startswith('launch_'):
            music = at('finished', 'stage_music.state')
            selected = music.get('selected_stage_id')
            picks = [e for e in events if e['kind'] == 'random_stage.selection' and boundary is not None and e['frame'] >= boundary
                     and e['payload'].get('had_enabled_slot')]
            assets = dict(zip(order, baseline.get('catalog', {}).get('assets', [])))
            check(lane + '_selected_identity', selected == order[0] if lane == 'launch_a' else
                  selected in expected_final and expected_final[selected]
                  and len(picks) == 1 and picks[0]['payload'].get('selected_sss_slot') == assets.get(selected), music)
        expected_disabled = set(initial_disabled)
        for identity, enabled in expected_final.items():
            key = f'{identity:08x}'
            if enabled:
                expected_disabled.discard(key)
            else:
                expected_disabled.add(key)
        check(lane + '_saved_flags', saved.get('random_disabled') == sorted(expected_disabled))
        check(lane + '_generation', saved['generation'] == seed['generation'] + (lane not in ('netzero',)), saved['generation'])
        check(lane + '_other_card_data_preserved', records == seed_records and all(saved.get(k) == seed.get(k)
              for k in ('favorite_keys', 'catalog', 'catalog_order', 'next_catalog_id', 'music', 'names')))
        lanes[lane] = {'runtime': str(runtime), 'screenshots': shots, 'write_intervals': intervals,
                       'card_sha1': card_hashes[lane], 'generation': saved['generation'],
                       'toggle_observation_latency_frames': latencies}
    check('netzero_card_bytes_unchanged', card_hashes.get('netzero') == plan['seed_sha1'])
    check('cold_card_bytes_unchanged', bool(card_hashes.get('back_music')) and card_hashes.get('cold') == card_hashes.get('back_music'))
    return {'schema': 'melee.lazy_random_runtime_proof/v1', 'ok': all(c['passed'] for c in checks),
            'expected_iso_sha1': iso_sha1, 'plan': str(Path(plan_path).resolve()), 'checks': checks, 'lanes': lanes}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--plan', type=Path, required=True)
    p.add_argument('--expected-iso-sha1', required=True)
    for lane in LANES:
        p.add_argument('--' + lane.replace('_', '-'), type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    report = verify({lane: getattr(args, lane) for lane in LANES}, args.plan, args.expected_iso_sha1)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'ok': report['ok'], 'checks': len(report['checks']),
                      'failures': [c for c in report['checks'] if not c['passed']]}, indent=2))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
