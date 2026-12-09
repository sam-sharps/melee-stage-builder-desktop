#!/usr/bin/env -S uv run python
"""Generate paired retail/saved-FD probes and verify native recovery evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

try:
    from tools import run_meta_stage_runtime_catalog as catalog
    from tools.ingame_edit_card import inspect_path
except ModuleNotFoundError:
    import run_meta_stage_runtime_catalog as catalog
    from ingame_edit_card import inspect_path

FD_PACKAGE = '89eac1dc'
FD_SHA1 = '060a9f59e2404f86d7be1b4dca19728f85775995'
FD_COMPONENT = '1cae5a75'
PROBES = ('left-ledge', 'right-ledge', 'left-bevel', 'right-bevel', 'underside')
WALL_MASK, CEILING_MASK = 0xFFF, 0x6000


def saved_copy(card: dict) -> dict:
    copies = [row for row in card['catalog'] if row['kind'] == 'copy'
              and row['package_stage_id_hash'] == FD_PACKAGE]
    if len(copies) != 1:
        raise ValueError('Expected exactly one saved FD copy')
    copy = copies[0]
    stage = next(row for row in card['stages'] if row['stage_id_hash'] == copy['stage_id_hash'])
    if copy['base']['package_sha1'] != FD_SHA1 or stage['base']['package_sha1'] != FD_SHA1:
        raise ValueError('FD probe requires the unchanged retail-base package identity')
    if len(stage['records']) != 1 or stage['records'][0]['component_id_hash'] != FD_COMPONENT:
        raise ValueError('FD probe requires one saved native base and no additional geometry')
    record = stage['records'][0]
    transform = record['transform']
    if transform['rotation'] != 0 or transform['scale_x'] != 1 or transform['scale_y'] != 1:
        raise ValueError('Paired recovery probes require translation-only saved geometry')
    if record['boolean_values'].get('hidden') or record['boolean_values'].get('deleted'):
        raise ValueError('Saved base must be visible')
    return {'logical_id': copy['stage_id_hash'],
            'logical_index': card['catalog_order'].index(copy['stage_id_hash']),
            'shift': [transform['x'], transform['y'] + 27.6941],
            'saved_transform': transform, 'package_sha1': FD_SHA1}


def make_scenario(lane: str, evidence: dict, screenshot_dir: Path) -> dict:
    if lane not in ('retail', 'copy'):
        raise ValueError(lane)
    logical_index = evidence['logical_index'] if lane == 'copy' else evidence['retail_index']
    slot = logical_index % 24
    shift = evidence['shift'] if lane == 'copy' else [0, 0]
    actions = catalog.populated_custom_sss_selection_actions(
        bundle=Path('unused'), stage_index=10, stage_id='fd-' + lane,
        visible_count=24, sss_slot_index=slot, logical_index=logical_index,
        catalog_grid=True, populate_sss=False, menu_mode='vs')[:-1]
    prefix = 'fd-' + lane

    def after(kind, key, value, frames=0):
        return {'kind': kind, 'where': {key: value}, 'after_frames': frames}

    def shot(name, at):
        path = str((screenshot_dir / (prefix + '-' + name + '.png')).resolve())
        actions.append({'id': prefix + '-' + name, 'type': 'screenshot', 'at': at, 'path': path})
        return path

    def script(name, at, entries):
        actions.append({'id': prefix + '-' + name, 'type': 'script', 'pad': 1,
                        'at': at, 'entries': entries})

    def teleport(name, at, x, y):
        ident = prefix + '-' + name
        actions.append({'id': ident, 'type': 'fighter_teleport', 'at': at, 'port': 1,
                        'x': x + shift[0], 'y': y + shift[1],
                        'clear_velocity': True, 'set_air': True})
        return ident

    sss = shot('sss', after('input.script.loaded', 'action_id',
                           f'select_meta_stage_custom_sss_slot_{slot}', 420))
    script('play', after('screenshot.saved', 'path', sss, 30),
           [{'frame': 0, 'buttons': ['A'], 'sx': .5, 'sy': .5}, {'frame': 8, 'buttons': []}])
    match = {'kind': 'match.state', 'where': {'scene_key': 'vs_match',
             'stage_identity_latched': True, 'stage_select_load_id': 32,
             'internal_stage_id': 71 if lane == 'copy' else 37}, 'after_frames': 360}
    loaded = shot('loaded', match)
    floor = teleport('floor', after('screenshot.saved', 'path', loaded, 30), 0, 8)
    last = shot('floor-contact', after('fighter.teleported', 'action_id', floor, 60))
    for probe in PROBES:
        # Land between attempts, restoring the same ordinary jump state.
        reset = teleport(probe + '-reset', after('screenshot.saved', 'path', last, 30), 0, 8)
        left = probe.startswith('left')
        x = (-91.0657 if left else 91.0657) if 'ledge' in probe else (-75 if left else 75)
        y = -10 if 'ledge' in probe else -38
        if probe == 'underside':
            x, y = 0, -79
        start = teleport(probe + '-setup', after('fighter.teleported', 'action_id', reset, 60), x, y)
        sx = 1 if left else 0
        if 'ledge' in probe:
            entries = [{'frame': 0, 'sx': .5, 'sy': .5, 'buttons': []},
                       {'frame': 20, 'sx': sx, 'sy': .5},
                       {'frame': 135, 'sx': sx, 'sy': .5},
                       {'frame': 140, 'sx': .5, 'sy': .5}]
        else:
            sx = (.7 if left else .3) if probe != 'underside' else .5
            entries = [{'frame': 0, 'sx': .5, 'sy': .5, 'buttons': []},
                       {'frame': 31, 'sx': sx, 'sy': .5, 'buttons': ['X']},
                       {'frame': 34, 'buttons': []},
                       {'frame': 75, 'sx': .5, 'sy': .5}]
        # The host delivers script files asynchronously. Load 30frames before
        # the native queued teleport, so the first effective entry cannot be
        # skipped by an 8-15frame control-directory polling delay.
        script(probe + '-input', after('fighter.teleported', 'action_id', reset, 30), entries)
        shot(probe + '-early', after('fighter.teleported', 'action_id', start, 12))
        last = shot(probe + '-contact', after('fighter.teleported', 'action_id', start, 75))
    actions.extend([
        {'id': prefix + '-stop', 'type': 'stop', 'at': after('screenshot.saved', 'path', last, 45)},
        {'id': prefix + '-failsafe', 'type': 'stop', 'at': {'frame': 8500}},
    ])
    return {'description': 'Paired native FD recovery probe. Real controller menu entry; only fighter placement is injected. Saved stage/card untouched.',
            'timeout_seconds': 140, 'boot': {'fresh_stage_editor_card': False},
            'actions': actions, 'assertions': []}


def verify_events(events: list[dict], scenario: dict, *, require_files=True) -> dict:
    checks, samples = [], {}
    floor_setup = next(a for a in scenario['actions'] if a['id'] in ('fd-copy-floor', 'fd-retail-floor'))
    lane = 'copy' if floor_setup['id'] == 'fd-copy-floor' else 'retail'
    shift = [floor_setup['x'], floor_setup['y'] - 8]

    def check(name, passed, detail=None):
        checks.append({'name': name, 'passed': bool(passed), 'detail': detail})

    def rows(kind):
        return [e for e in events if e.get('kind') == kind]

    end = max((e.get('frame', 0) for e in events), default=0)
    for action in scenario['actions']:
        if action['id'].endswith('failsafe'):
            continue
        completion = {'script': 'input.script.loaded', 'fighter_teleport': 'fighter.teleported',
                      'stop': 'emulation.stop_requested', 'screenshot': 'screenshot.saved'}[action['type']]
        found = [e for e in rows(completion) if (e['payload'].get('path') == action['path']
                 if action['type'] == 'screenshot' else e['payload'].get('action_id') == action['id'])]
        valid = len(found) == 1
        if valid and action['type'] == 'screenshot' and require_files:
            valid = Path(action['path']).is_file() and Path(action['path']).stat().st_size > 1024
        if valid and action['type'] == 'script':
            valid = found[0]['payload'].get('base_frame', found[0]['frame']) + max(e['frame'] for e in action['entries']) <= end
        check('completed_' + action['id'], valid)
    match = [e['payload'] for e in rows('match.state') if e['payload'].get('stage_identity_latched')]
    expected_internal = 71 if lane == 'copy' else 37
    check('native_fd_route', bool(match) and all(p.get('stage_select_load_id') == 32 and p.get('internal_stage_id') == expected_internal for p in match))
    runtime = [e['payload'] for e in rows('meta_stage.runtime')]
    active = [p for p in runtime if p.get('active')]
    check('custom_only_for_saved_copy', (bool(active) and any(p.get('selected_stage_index') == 10 and p.get('collision_installed') is True for p in active)
          and all(p.get('selected_stage_index') == 10 for p in active)) if lane == 'copy' else not active)
    players = [e for e in rows('player.state') if e['payload'].get('port') == 1]
    for probe in ('floor', *PROBES):
        ident = 'fd-' + lane + '-' + probe + ('' if probe == 'floor' else '-setup')
        starts = [e for e in rows('fighter.teleported') if e['payload'].get('action_id') == ident]
        window = [e for e in players if starts and 1 <= e['frame'] - starts[0]['frame'] <= (105 if 'ledge' in probe else 60)]
        samples[probe] = [{'frame': e['frame'] - starts[0]['frame'],
                          'action': e['payload']['action_state'],
                          'x': e['payload']['position']['x'] - shift[0],
                          'y': e['payload']['position']['y'] - shift[1],
                          'env_flags': e['payload']['env_flags']} for e in window]
        check(probe + '_sampled', len(window) >= 3, len(window))
        if probe == 'floor':
            check('floor_contact', any(e['payload'].get('ground_or_air_key') == 'ground'
                  and abs(e['payload']['position']['y'] - shift[1]) <= .2 for e in window))
        elif 'ledge' in probe:
            direction = -1 if probe.startswith('left') else 1
            hangs = [e for e in window if e['payload']['action_state'] == 253
                     and 65 <= direction * (e['payload']['position']['x'] - shift[0]) <= 110
                     and -40 <= e['payload']['position']['y'] - shift[1] <= 5]
            check(probe + '_cliff_wait', len(hangs) >= 2 and hangs[-1]['frame'] - hangs[0]['frame'] >= 15)
        elif 'bevel' in probe:
            side_mask = 0x3F if probe.startswith('left') else 0xFC0
            direction = -1 if probe.startswith('left') else 1
            # Wall flags can rise and clear between the native 15frame samples.
            # Independently require the physical response: the inward jump is
            # pushed out from x75 to the lip, then lands on the top near x84.
            outward = any(direction * p['x'] >= 84 for p in samples[probe])
            landed = any(e['payload'].get('ground_or_air_key') == 'ground'
                         and abs(e['payload']['position']['y'] - shift[1]) <= .2
                         and 80 <= direction * (e['payload']['position']['x'] - shift[0]) <= 86
                         for e in window)
            check(probe + '_outward_wall_response_and_landing', outward and landed,
                  {'outward': outward, 'landed': landed,
                   'wall_flag_sampled': any(e['payload']['env_flags'] & side_mask for e in window)})
            check(probe + '_no_false_ceiling', all(not e['payload']['env_flags'] & CEILING_MASK
                  and e['payload']['action_state'] != 250 for e in window))
        else:
            check('true_underside_ceiling', any(e['payload']['env_flags'] & CEILING_MASK for e in window))
    return {'passed': all(c['passed'] for c in checks), 'checks': checks, 'samples': samples}


def verify_runs(runs: dict[str, Path], plan: dict, expected_iso_sha1: str, seed_card: Path) -> dict:
    reports, checks = {}, []
    seed_sha1 = hashlib.sha1(seed_card.read_bytes()).hexdigest()
    for lane in ('retail', 'copy'):
        runtime = runs[lane]
        result = json.loads((runtime / 'artifacts/last_scenario_result.json').read_text())
        events = [json.loads(line) for line in Path(result['events_archive_path']).read_text().splitlines() if line]
        scenario = json.loads(Path(plan['scenarios'][lane]).read_text())
        reports[lane] = verify_events(events, scenario)
        process = result['dolphin_process']
        profile = process['launch_profile']
        for name, passed in {
            'finished': result['status'] == 'ok' and process.get('returncode') == 0 and not process.get('timed_out'),
            'exact_iso': profile['iso']['sha1'] == expected_iso_sha1,
            'fresh_boot': profile.get('load_state') is None,
            'audio_muted': profile.get('audio_suppression', {}).get('ok') is True,
        }.items():
            checks.append({'name': lane + '_' + name, 'passed': passed})
        cards = list((runtime / 'dolphin-user/GC/USA/Card A').glob('*-MeleeStageBuilder.gci'))
        checks.append({'name': lane + '_saved_card_byte_identical', 'passed': len(cards) == 1 and hashlib.sha1(cards[0].read_bytes()).hexdigest() == seed_sha1})
    for probe in ('left-bevel', 'right-bevel', 'underside'):
        a, b = (reports[lane]['samples'][probe] for lane in ('retail', 'copy'))
        difference = abs(max((p['y'] for p in a), default=-9999) - max((p['y'] for p in b), default=9999))
        checks.append({'name': probe + '_retail_ascent_matches_saved_copy', 'passed': difference <= 8,
                       'difference': difference, 'tolerance': 8})
    return {'schema': 'melee.fd_recovery_runtime/v1', 'passed': all(r['passed'] for r in reports.values()) and all(c['passed'] for c in checks),
            'iso_sha1': expected_iso_sha1, 'seed_card_sha1': seed_sha1, 'lanes': reports, 'checks': checks,
            'visual_review': 'Review all original captures for artwork attachment, visible support, wall contact and ledge hangs before final acceptance.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed-card', type=Path, required=True)
    parser.add_argument('--generate', type=Path)
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--retail-runtime', type=Path)
    parser.add_argument('--copy-runtime', type=Path)
    parser.add_argument('--expected-iso-sha1')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.generate:
        card = inspect_path(args.seed_card)
        evidence = saved_copy(card)
        evidence['retail_index'] = card['catalog_order'].index(FD_PACKAGE)
        args.generate.mkdir(parents=True, exist_ok=True)
        plan = {'seed_card': str(args.seed_card.resolve()), 'evidence': evidence, 'scenarios': {}}
        for lane in ('retail', 'copy'):
            path = args.generate / ('fd-' + lane + '.json')
            path.write_text(json.dumps(make_scenario(lane, evidence, args.generate / 'screenshots'), indent=2) + '\n')
            plan['scenarios'][lane] = str(path.resolve())
        (args.generate / 'plan.json').write_text(json.dumps(plan, indent=2) + '\n')
        print(json.dumps(plan))
        return 0
    if not all((args.plan, args.retail_runtime, args.copy_runtime, args.expected_iso_sha1, args.output)):
        parser.error('verification requires --plan, --retail-runtime, --copy-runtime, --expected-iso-sha1 and --output')
    report = verify_runs({'retail': args.retail_runtime, 'copy': args.copy_runtime},
                         json.loads(args.plan.read_text()), args.expected_iso_sha1, args.seed_card)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': report['passed'], 'output': str(args.output)}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
