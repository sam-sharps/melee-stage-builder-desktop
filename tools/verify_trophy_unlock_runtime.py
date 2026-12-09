#!/usr/bin/env -S uv run python
"""Verify a fresh trophy-unlock probe completed a match without a prize detour."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def verify(result: dict, events: list[dict], expected_iso_sha1: str) -> dict:
    checks = []
    process = result.get('dolphin_process', {})
    profile = process.get('launch_profile', {})

    def check(name, passed, detail=None):
        checks.append({'name': name, 'passed': bool(passed), 'detail': detail})

    def trophy_state(event):
        return event.get('payload', {}).get('trophies', {})

    def unlocked(event):
        state = trophy_state(event)
        return state.get('offsets_present') is True and state.get('unlock_enabled') is True and (
            state.get('owned_count'), state.get('pending_notice_count')) == (293, 0)

    def compact(event):
        return {'frame': event.get('frame'), 'seq': event.get('seq'), 'trophies': trophy_state(event)} if event else None

    scenes = [event for event in events if event.get('kind') == 'scene.changed']
    matches = [event for event in events if event.get('kind') == 'match.state' and
               event.get('payload', {}).get('scene_key') == 'vs_match']
    results = [event for event in scenes if (event.get('payload', {}).get('current', {}).get('major'),
               event.get('payload', {}).get('current', {}).get('minor')) == (2, 4)]
    match_frame = matches[0]['frame'] if matches else None
    result_frame = results[0]['frame'] if results else None
    css = [event for event in events if event.get('kind') == 'character_select.state' and
           event.get('payload', {}).get('menu_key') == 'vs_css' and event.get('payload', {}).get('ready')]
    before = [event for event in css if match_frame is not None and event['frame'] < match_frame]
    after = [event for event in css if result_frame is not None and event['frame'] > result_frame]
    check('scenario_completed', result.get('status') == 'ok', result.get('status'))
    check('exact_iso', profile.get('iso', {}).get('sha1') == expected_iso_sha1, profile.get('iso'))
    check('fresh_boot', profile.get('load_state') is None, profile.get('load_state'))
    check('boot_css_has_all_293_without_pending_notices', bool(before) and all(unlocked(e) for e in before),
          compact(before[0]) if before else None)
    check('completed_vs_match_reached_results', match_frame is not None and result_frame is not None and
          result_frame > match_frame, {'match_frame': match_frame, 'results_frame': result_frame})
    teleports = [event for event in events if event.get('kind') == 'fighter.teleported' and
                 str(event.get('payload', {}).get('action_id', '')).startswith('trophy_ko_p2_stock_')]
    check('four_p2_kos_requested_before_results', len(teleports) == 4 and all(
        event['payload'].get('port') == 2 and event['payload'].get('position', {}).get('y') == -500 and
        result_frame is not None and event['frame'] < result_frame for event in teleports),
        [{'frame': e.get('frame'), 'action_id': e['payload'].get('action_id')} for e in teleports])
    check('returned_css_retains_all_293_without_pending_notices', bool(after) and all(unlocked(e) for e in after),
          compact(after[0]) if after else None)
    prizes = [event for event in scenes if event.get('payload', {}).get('current', {}).get('major') == 2 and
              event.get('payload', {}).get('current', {}).get('minor') == 192]
    check('no_vs_prize_scene', not prizes, [{'frame': e['frame'], 'current': e['payload'].get('current')} for e in prizes])
    pending = [item.get('id') for item in result.get('pending_actions', [])
               if not item.get('completed') and item.get('id') != 'trophy_failsafe']
    check('all_required_actions_completed', not pending, pending)
    screenshots = {}
    for filename in ('boot-css.png', 'match.png', 'results.png', 'returned-css.png'):
        saved = [event for event in events if event.get('kind') == 'screenshot.saved' and
                 event.get('payload', {}).get('path', '').endswith('/trophy-unlock-proof/' + filename)]
        screenshots[filename] = saved[-1]['payload']['path'] if saved else None
        check('captured_' + filename, bool(saved), {'frame': saved[-1]['frame']} if saved else None)
    return {'schema': 'melee.trophy_unlock_runtime_proof/v1', 'passed': all(c['passed'] for c in checks),
            'checks': checks, 'screenshots': screenshots, 'expected_iso_sha1': expected_iso_sha1,
            'visual_review': 'Run the screenshot analyzer and inspect the fresh images separately.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--result', type=Path, required=True)
    parser.add_argument('--expected-iso-sha1', required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    result = json.loads(args.result.read_text())
    events_path = Path(result['events_archive_path'])
    events = [json.loads(line) for line in events_path.read_text().splitlines() if line]
    report = verify(result, events, args.expected_iso_sha1)
    report['result'] = str(args.result.resolve())
    report['events'] = str(events_path)
    for filename, value in report['screenshots'].items():
        path = Path(value) if value else None
        present = path is not None and path.is_file() and path.stat().st_size > 0
        report['checks'].append({'name': 'file_' + filename, 'passed': present})
        report['screenshots'][filename] = {'path': value, 'sha1': hashlib.sha1(path.read_bytes()).hexdigest() if present else None}
    report['passed'] = all(check['passed'] for check in report['checks'])
    text = json.dumps(report, indent=2) + '\n'
    if args.output:
        args.output.write_text(text)
    else:
        print(text, end='')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
