#!/usr/bin/env -S uv run python
"""Verify four isolated stage-music lanes against native events and saved cards."""
from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import re
import sys
import wave
from pathlib import Path

try:
    from .ingame_edit_card import EDITOR_VERSION, extract_editor_file, inspect_path, parse_bank
except ImportError:
    from ingame_edit_card import EDITOR_VERSION, extract_editor_file, inspect_path, parse_bank

ROOT = Path(__file__).resolve().parents[1]
LANES = ('template', 'imported', 'cold', 'modes')
TEMPLATE_ID = 0x3875B3BD
KEYS = (0x55A94E72, 0xAC6E0F44, 0x4DD4FED9, 0x4D489209)
KEY_TO_ID = dict(zip(KEYS, (1, 2, 3, 98)))
MAX_SNAPSHOT_AGE = 30  # Native music telemetry emits every 15 frames.


def scenario(lane):
    return json.loads((ROOT / f'tools/scenarios/stage_music_{lane}_probe.json').read_text())


def card_evidence(path):
    report = inspect_path(path)
    data = extract_editor_file(path.read_bytes()).data
    bank_size = len(data) // 2
    start = report['active_bank'] * bank_size
    bank = data[start:start + bank_size]
    decoded = parse_bank(bank, report['active_bank'])
    # Exact encoded bytes detect changes that a normalized JSON comparison misses.
    records = sorted(bank[64 + i * 80:64 + (i + 1) * 80].hex()
                     for i in range(decoded['record_count']))
    return report, decoded['version'], records


def pcm_levels(path, end_frame, capture_frames):
    """Measure settled windows; reject unsupported PCM and incomplete alignment."""
    with wave.open(str(path), 'rb') as wav:
        if wav.getsampwidth() != 2 or wav.getcomptype() != 'NONE':
            raise ValueError('Expected uncompressed 16-bit DSP PCM')
        rate, frames = wav.getframerate(), wav.getnframes()
        duration = frames / rate
        # NTSC VI rate is about 59.94 Hz; tolerate the dump startup offset.
        if abs(duration - end_frame / 59.94) > 2:
            raise ValueError('DSP duration cannot be aligned to this event archive')
        levels = {}
        for name, frame in capture_frames.items():
            end = duration + (frame - end_frame) / 59.94 - .4
            start = end - 1.4
            if start < 0 or end > duration:
                raise ValueError(f'No complete settled audio window for {name}')
            wav.setpos(int(start * rate))
            samples = array.array('h', wav.readframes(int(1.4 * rate)))
            if sys.byteorder != 'little':
                samples.byteswap()
            if len(samples) < int(1.3 * rate) * wav.getnchannels():
                raise ValueError(f'Truncated DSP audio window for {name}')
            levels[name] = math.sqrt(sum(x * x for x in samples) / len(samples))
        return {'path': str(path), 'duration_seconds': duration, 'rms': levels,
                'alignment': 'end-aligned NTSC frame clock; 1.4 s window ending 0.4 s before capture'}


def verify(runs: dict[str, Path], iso_sha1: str, seed_card: Path) -> dict:
    checks, cards, events, screenshots, audio, results, versions, records = [], {}, {}, {}, {}, {}, {}, {}

    def check(name, passed, detail=None):
        checks.append({'name': name, 'passed': bool(passed), 'detail': detail})

    def snapshot(lane, name, kind='stage_music.state'):
        shot = screenshots.get(f'{lane}-{name}', {})
        frame = shot.get('frame', -1)
        rows = [e for e in events.get(lane, []) if e.get('kind') == kind
                and 0 <= frame - e.get('frame', -1000) <= MAX_SNAPSHOT_AGE]
        return rows[-1].get('payload', {}) if rows else {}

    seed, _, seed_records = card_evidence(seed_card)
    seed_sha1 = hashlib.sha1(seed_card.read_bytes()).hexdigest()
    check('all_four_lanes', set(runs) == set(LANES), sorted(runs))
    for lane in LANES:
        runtime = Path(runs.get(lane, '/nonexistent'))
        events[lane], cards[lane], records[lane] = [], {}, []
        try:
            result = json.loads((runtime / 'artifacts/last_scenario_result.json').read_text())
            results[lane] = result
            events[lane] = [json.loads(line) for line in Path(result['events_archive_path']).read_text().splitlines() if line]
            check(lane + '_evidence_readable', bool(events[lane]))
        except (OSError, ValueError, KeyError) as exc:
            check(lane + '_evidence_readable', False, str(exc))
            continue
        process = result.get('dolphin_process', {})
        profile = process.get('launch_profile', {})
        check(lane + '_completed', result.get('status') == 'ok' and process.get('returncode') == 0
              and not process.get('timed_out') and not process.get('force_killed'))
        check(lane + '_exact_iso', profile.get('iso', {}).get('sha1') == iso_sha1)
        check(lane + '_host_audio_muted', profile.get('audio_suppression', {}).get('ok') is True)
        check(lane + '_fresh_boot', profile.get('load_state') is None and not any(
            e.get('kind', '').startswith('savestate.load') for e in events[lane]))
        missing = [a.get('id') for a in result.get('pending_actions', [])
                   if not a.get('completed') and not a.get('id', '').endswith('failsafe')]
        actions = scenario(lane)['actions']
        check(lane + '_unique_action_ids', len({a['id'] for a in actions}) == len(actions))
        last_frame = max(e.get('frame', 0) for e in events[lane])
        for action in actions:
            ident, kind = action['id'], action['type']
            if ident.endswith('failsafe'):
                continue
            if kind == 'screenshot':
                name = Path(action['path']).stem
                rows = [e for e in events[lane] if e.get('kind') == 'screenshot.saved'
                        and Path(e.get('payload', {}).get('path', '')).stem == name]
                if len(rows) == 1:
                    path = Path(rows[0]['payload']['path'])
                    screenshots[name] = {'path': str(path), 'frame': rows[0]['frame'], 'lane': lane,
                        'sha1': hashlib.sha1(path.read_bytes()).hexdigest() if path.is_file() else None}
                if len(rows) != 1 or not screenshots.get(name, {}).get('sha1'):
                    missing.append(ident)
            else:
                completion = {'script': 'input.script.loaded', 'guest_write': 'guest_memory.poked',
                              'stop': 'emulation.stop_requested'}.get(kind)
                rows = [e for e in events[lane] if e.get('kind') == completion
                        and e.get('payload', {}).get('action_id') == ident]
                if len(rows) != 1:
                    missing.append(ident)
                elif kind == 'script' and rows[0]['payload'].get('base_frame', rows[0]['frame']) + max(
                        entry.get('frame', 0) for entry in action['entries']) > last_frame:
                    missing.append(ident + ':script_not_finished')
        check(lane + '_required_actions', not missing, missing)
        card_files = list((runtime / 'dolphin-user/GC/USA/Card A').glob('*-MeleeStageBuilder.gci'))
        try:
            if len(card_files) != 1:
                raise ValueError(f'Expected one editor card; found {len(card_files)}')
            cards[lane], versions[lane], records[lane] = card_evidence(card_files[0])
            check(lane + '_card_readable', True)
        except (OSError, ValueError) as exc:
            check(lane + '_card_readable', False, str(exc))
        check(lane + '_original_records_preserved', records[lane] == seed_records)
        check(lane + '_favorites_preserved', cards[lane].get('favorite_keys') == seed.get('favorite_keys'))
        check(lane + '_card_music_format', 7 <= versions.get(lane, 0) <= EDITOR_VERSION, versions.get(lane))
        match = snapshot(lane, 'playing', 'match.state')
        check(lane + '_match_started', match.get('stage_identity_latched') is True
              and match.get('scene_key') == 'vs_match' and match.get('match_local_frame', -1) >= 60, match)
        playing = snapshot(lane, 'playing')
        check(lane + '_preview_stopped_before_play', playing.get('preview_key') == 0
              and playing.get('ui_state') == 0 and playing.get('result') == 0)
        check(lane + '_playback_telemetry_agrees', playing.get('match_music_id', -1) >= 0
              and playing.get('match_music_id') == match.get('custom_stage_music_id'))

    pids = [results.get(lane, {}).get('dolphin_process', {}).get('pid') for lane in LANES]
    check('isolated_fresh_processes', all(isinstance(p, int) and p > 0 for p in pids)
          and len(set(pids)) == 4, pids)
    check('isolated_runtime_directories', len({Path(r).resolve() for r in runs.values()}) == 4)

    def music(lane):
        return {m['stage_id_hash']: m for m in cards[lane].get('music', [])}

    def pref(stage, keys=(), mode='playlist'):
        return {'stage_id_hash': f'{stage:08x}', 'mode': mode, 'track_keys': [f'{k:08x}' for k in keys]}

    def draft(lane, name, stage, mode, keys):
        row = snapshot(lane, name)
        check(f'{lane}_{name}_draft', row.get('ui_state') == 1 and row.get('result') == 0
              and row.get('stage_id') == stage and row.get('mode') == mode
              and row.get('count') == len(keys) and row.get('track_keys') == list(keys), row)

    def catalog(lane, name):
        return snapshot(lane, name, 'stage_select.state').get('catalog') or {}

    first, second, third, imported = KEYS
    imported_id = snapshot('imported', 'music').get('stage_id', 0)
    modes_id = snapshot('modes', 'music').get('stage_id', 0)
    check('imported_route_identity', imported_id & 0xF0000000 == 0xF0000000, imported_id)
    check('modes_distinct_identity', modes_id not in (0, 1, TEMPLATE_ID, imported_id), modes_id)
    for lane, stage, asset in [('template', TEMPLATE_ID, 0), ('imported', imported_id, 12),
                                ('cold', imported_id, 12), ('modes', modes_id, 1)]:
        initial = catalog(lane, 'sss')
        routed = [identity for identity, backing in zip(initial.get('ids', []), initial.get('assets', []))
                  if backing == asset]
        check(lane + '_intended_asset', initial.get('status') == 2 and initial.get('result') == 0
              and routed == [stage], {'expected_asset': asset, 'logical_ids': routed})
    for name, stage, keys in [('music', TEMPLATE_ID, ()), ('one-song', TEMPLATE_ID, (first,)),
        ('two-songs', TEMPLATE_ID, (first, second)), ('copy-inherited', 1, (first, second)),
        ('copy-independent', 1, (first, second, third))]:
        draft('template', name, stage, 0 if not keys else 2, keys)
    draft('imported', 'music', imported_id, 0, ())
    draft('imported', 'native-selected', imported_id, 2, (first,))
    draft('imported', 'import-stopped', imported_id, 2, (first, imported))
    for name, keys in [('music', (first, imported)), ('draft-removed', (imported,)), ('restored', (first, imported))]:
        draft('cold', name, imported_id, 2, keys)
    for name, mode in [('music', 0), ('random', 1), ('random-reloaded', 1),
                       ('default', 0), ('default-reloaded', 0), ('random-again', 1)]:
        draft('modes', name, modes_id, mode, ())
    seed_music = {m['stage_id_hash']: m for m in seed.get('music', [])}
    expected_music = {
        'template': {**seed_music, f'{TEMPLATE_ID:08x}': pref(TEMPLATE_ID, (first, second)),
                     '00000001': pref(1, (first, second, third))},
        'imported': {**seed_music, f'{imported_id:08x}': pref(imported_id, (first, imported))},
        'cold': {**seed_music, f'{imported_id:08x}': pref(imported_id, (first, imported))},
        'modes': {**seed_music, f'{modes_id:08x}': pref(modes_id, mode='random')},
    }
    for lane in LANES:
        check(lane + '_exact_music_preferences', music(lane) == expected_music[lane]
              and cards[lane].get('music_count') == len(expected_music[lane]), music(lane))
        original_catalog = seed.get('catalog', [])
        actual_catalog = cards[lane].get('catalog', [])
        additions = [e for e in actual_catalog if e not in original_catalog]
        check(lane + '_catalog_preserved', all(e in actual_catalog for e in original_catalog)
              and (len(additions) == 1 and additions[0].get('stage_id_hash') == '00000001'
                   and additions[0].get('package_stage_id_hash') == f'{TEMPLATE_ID:08x}'
                   and additions[0].get('kind') == 'copy' if lane == 'template' else not additions))
        order = cards[lane].get('catalog_order', [])
        original_order = seed.get('catalog_order', [])
        if lane == 'template':
            visible_before = catalog(lane, 'sss').get('ids', [])
            wanted = list(visible_before)
            if TEMPLATE_ID in wanted:
                wanted.insert(wanted.index(TEMPLATE_ID) + 1, 1)
            wanted += [int(k, 16) for k in original_order if int(k, 16) not in wanted]
            check('template_copy_inserted_without_reordering', bool(visible_before)
                  and order == [f'{k:08x}' for k in wanted], order)
        else:
            check(lane + '_order_preserved', order == original_order)
            check(lane + '_copy_allocator_preserved', cards[lane].get('next_catalog_id') == seed.get('next_catalog_id'))
    for lane, stage, count, ids in [('template', 1, 3, (1, 2, 3)),
                                   ('imported', imported_id, 2, (1, 98)), ('cold', imported_id, 2, (1, 98))]:
        row = snapshot(lane, 'playing')
        check(lane + '_saved_playlist_cached_and_playing', row.get('selected_stage_id') == stage
              and row.get('selected_mode') == 2 and row.get('selected_count') == count
              and row.get('match_music_id') in ids, row)
    row = snapshot('modes', 'playing')
    # Available catalog membership is checked against the generated manifest, not merely >=0.
    # The scenario's build includes this generated catalog; exclude non-catalog IDs.
    catalog_text = (ROOT / 'melee-decomp/src/melee/gr/grcustommusiccatalog.inc').read_text()
    available_ids = {int(value) for value in re.findall(r'\{\s*0x[0-9A-Fa-f]+U?,\s*(\d+),', catalog_text)}
    check('random_mode_cached_and_playing', row.get('selected_stage_id') == modes_id
          and row.get('selected_mode') == 1 and row.get('selected_count') == 0
          and row.get('match_music_id') in available_ids, row)
    check('cold_cancel_did_not_write', cards['cold'].get('generation') == cards['imported'].get('generation')
          and music('cold') == music('imported'))
    for lane, names in {'template': ('saved', 'duplicated', 'copy-saved'),
                        'imported': ('saved',), 'cold': ('canceled', 'closed'),
                        'modes': ('random-saved', 'default-saved', 'final-saved')}.items():
        for name in names:
            c = catalog(lane, name)
            stage = (1 if name in ('duplicated', 'copy-saved') else TEMPLATE_ID) if lane == 'template' else (
                modes_id if lane == 'modes' else imported_id)
            check(f'{lane}_{name}_settled', c.get('status') == 2 and c.get('result') == 0
                  and c.get('manage_state') == 1 and c.get('selection_id') == stage
                  and snapshot(lane, name).get('ui_state') == 0, c)

    # Counter changes prove that the chosen X actions, rather than browsing, own preview.
    for lane, names in {'template': [('music', 0, 0, 0), ('one-song', 0, 0, 0),
        ('preview-a-playing', first, 1, 0), ('preview-stopped', 0, 1, 1),
        ('two-songs-playing', second, 2, 1), ('two-songs', 0, 2, 2),
        ('copy-inherited', 0, 2, 2), ('copy-independent', 0, 2, 2), ('playing', 0, 2, 2)],
        'imported': [('music', 0, 0, 0), ('native-selected', 0, 0, 0),
                     ('import-preview', imported, 1, 0), ('import-stopped', 0, 1, 1), ('playing', 0, 1, 1)],
        'cold': [('music', 0, 0, 0), ('restored', 0, 0, 0), ('playing', 0, 0, 0)],
        'modes': [('music', 0, 0, 0), ('default-reloaded', 0, 0, 0), ('playing', 0, 0, 0)]}.items():
        for name, key, starts, stops in names:
            s = snapshot(lane, name)
            check(f'{lane}_{name}_preview', (s.get('preview_key'), s.get('preview_starts'), s.get('preview_stops'))
                  == (key, starts, stops) and s.get('preview_music_id') == KEY_TO_ID.get(key, -1), s)

    for lane, names in {'template': ['preview-a-playing', 'preview-stopped', 'two-songs-playing', 'two-songs'],
                        'imported': ['import-preview', 'import-stopped']}.items():
        try:
            wavs = list((Path(runs.get(lane, '/nonexistent')) / 'dolphin-user/Dump/Audio').glob('*_dspdump.wav'))
            if len(wavs) != 1:
                raise ValueError(f'Expected one DSP dump; found {len(wavs)}')
            audio[lane] = pcm_levels(wavs[0], max(e.get('frame', 0) for e in events[lane]),
                {name: screenshots[f'{lane}-{name}']['frame'] for name in names})
            levels = audio[lane]['rms']
            check(lane + '_preview_pcm', all(levels[name] > 20 for name in names[::2]), levels)
            check(lane + '_stop_pcm', all(levels[name] < 2 for name in names[1::2]), levels)
        except (OSError, ValueError, KeyError, EOFError, wave.Error) as exc:
            check(lane + '_pcm_evidence', False, str(exc))
    return {'schema': 'melee.stage_music_runtime_proof/v2', 'passed': all(c['passed'] for c in checks),
            'iso_sha1': iso_sha1, 'seed_card_sha1': seed_sha1, 'checks': checks,
            'cards': cards, 'screenshots': screenshots, 'audio': audio,
            'limits': 'Visual layout requires separate screenshot review. PCM proves preview activity/silence, not audible song identity. Global-random precedence is not asserted by these lanes.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for lane in LANES:
        parser.add_argument('--' + lane, type=Path, required=True)
    parser.add_argument('--iso-sha1', '--expected-iso-sha1', dest='iso_sha1', required=True)
    parser.add_argument('--seed-card', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = verify({lane: getattr(args, lane) for lane in LANES}, args.iso_sha1, args.seed_card)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'passed': report['passed'], 'checks': len(report['checks']),
                     'failures': [c for c in report['checks'] if not c['passed']]}, indent=2))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
