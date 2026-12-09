#!/usr/bin/env -S uv run python
"""Generate retail play probes and verify retail versus hidden-copy routing."""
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

# Independent retail load/internal identities, not values accepted from a manifest.
RETAIL = {0: (31, 36), 2: (28, 28), 4: (8, 10), 6: (2, 12), 8: (32, 37), 10: (3, 16)}
IMPORTED_ORIGINALS = {
    'akaneia_hyrule_castle_64': (28, 28, 1),
    'akaneia_metal_cavern': (28, 60, 4),
    'terminal_gerudo_valley': (28, 28, 10),
    'terminal_vaporwave': (28, 36, 10),
    'terminal_battlefield': (28, 36, 10),
}


def saved_horizontal_contact(stage: dict, saved_stage: dict, *, x: float) -> dict:
    """Predict a saved platform contact from card transforms and SHA-checked GRCS.

    Deliberately bounded to one static authored platform: this is not a general
    collision solver and must reject rotated/moving/multiple-component cases.
    """
    summary = catalog.load_stage_summary(stage)
    layout = catalog.verify_meta_stage_runtime.runtime_collision_layout(summary)
    if not layout or saved_stage['base']['package_sha1'] != summary['package_sha1']:
        raise ValueError('Saved contact requires the exact package identity')
    visible = [c for c in summary['components'] if not c.get('flags', {}).get('editor_palette')]
    if len(visible) != 1 or visible[0].get('motion_index') is not None:
        raise ValueError('Saved contact requires one static authored component')
    component = visible[0]
    origin = component['transform']
    if origin['rotation'] != 0 or origin['scale_x'] <= 0 or origin['scale_y'] <= 0:
        raise ValueError('Saved contact requires an unrotated positive-scale prototype')
    edges = [e for e in summary['surface_manifest']['entries'] if e.get('collision_expected')
             and e.get('line_ids') == component['collision_line_ids']]
    if len(edges) != 1 or len(component['collision_line_ids']) != 1:
        raise ValueError('Saved contact requires one declared platform edge')
    edge = edges[0]['collision_edge']
    if edge['y0'] != edge['y1']:
        raise ValueError('Saved contact requires a horizontal edge')
    component_id = component['id_hash'].removeprefix('0x')
    records = saved_stage['records']
    clones = sorted((r for r in records if r.get('prototype_component_id_hash')),
                    key=lambda r: r['component_id_hash'])
    runtime_scale = catalog.player_contact_probe_for_stage(stage)['runtime_scale']
    candidates = []
    for record in records:
        if record['component_id_hash'] != component_id and record.get('prototype_component_id_hash') != component_id:
            raise ValueError('Saved contact contains another component')
        transform = record['transform']
        if transform['rotation'] != 0 or transform['scale_x'] <= 0 or transform['scale_y'] <= 0:
            raise ValueError('Saved contact requires unrotated positive-scale records')
        if record['boolean_values'].get('hidden') or record['boolean_values'].get('deleted'):
            continue
        xs = sorted((transform['x'] + (edge[f'x{i}'] - origin['x']) / origin['scale_x'] * transform['scale_x'])
                    * runtime_scale for i in (0, 1))
        y = (transform['y'] + (edge['y0'] - origin['y']) / origin['scale_y'] * transform['scale_y']) * runtime_scale
        if xs[0] + 8 <= x <= xs[1] - 8:
            candidates.append((y, record, xs))
    if not candidates:
        raise ValueError('No saved surface spans the probe coordinate with clearance')
    y, record, xs = max(candidates, key=lambda item: item[0])
    line = component['collision_line_ids'][0]
    clone_slot = clones.index(record) if record in clones else None
    floor = layout['package_to_runtime'][line]
    if clone_slot is not None:
        authored_lines = len(layout['package_to_runtime'])
        stride = (layout['collision_line_count'] - authored_lines) // layout['clone_capacity']
        floor = authored_lines + clone_slot * stride
    fields = {'floor_index_any': [floor], 'floor_package_line_index': line,
              'y': y, 'y_tolerance': .15}
    if clone_slot is not None:
        fields.update(floor_clone_slot=clone_slot, require_floor_clone=True)
    return {'assertion_fields': fields, 'component_id_hash': record['component_id_hash'],
            'duplicate_ordinal': record['duplicate_ordinal'], 'source_edge': edge,
            'saved_transform': record['transform'], 'world_span': xs,
            'predicted_surface_y': y, 'package_sha1': summary['package_sha1']}


def originals_from_manifest(manifest: dict) -> dict[int, dict]:
    build = manifest.get('visual_archive_build', manifest)
    rows = manifest.get('dol_patch', build.get('dol_patch', {})).get('original_tournament_stages', [])
    originals = {row['slot_index']: row for row in rows}
    if len(rows) != 6 or set(originals) != set(RETAIL):
        raise ValueError('Expected all six retail tournament stages in the built manifest')
    for slot, (load, internal) in RETAIL.items():
        row = originals[slot]
        if row.get('load_id') != load or row.get('physical_stage_id') != internal:
            raise ValueError(f'Retail stage {slot} has incorrect native route')
        if not isinstance(row.get('stage_id'), int) or not row['stage_id']:
            raise ValueError(f'Retail stage {slot} lacks stable logical identity')
    return originals


def duplication_original_from_manifest(manifest: dict, template: dict) -> dict:
    """Resolve a protected native source independently from its editable copy."""
    template_id = template.get('protected_template')
    if template_id not in IMPORTED_ORIGINALS:
        return originals_from_manifest(manifest)[template['duplication_source_slot']]
    build = manifest.get('visual_archive_build', manifest)
    matches = [row for row in build.get('stages', [])
               if row.get('external_stage_id') == template_id
               and row.get('slot_index') == template.get('duplication_source_slot')]
    if len(matches) != 1:
        raise ValueError('Expected exactly one native imported duplication source')
    original = dict(matches[0])
    load, internal, kind = IMPORTED_ORIGINALS[template_id]
    is_skin = original.get('hidden_skin') is True
    if (original.get('package_index') is not None or original.get('hidden_template')
            or (is_skin and not original.get('skin_of'))
            or original.get('load_id') != load or original.get('runtime_stage_id') != internal
            or original.get('physical_stage_id') != internal or original.get('external_kind') != kind
            or original.get('custom_dat_path') != f'/GrCp{original["slot_index"]:02d}.dat'):
        raise ValueError('Imported original has incorrect native route')
    try:
        from tools.build_stage_iso import stage_catalog_order_id
    except ModuleNotFoundError:
        from build_stage_iso import stage_catalog_order_id
    if is_skin:
        route = catalog.installed_template_routes(manifest).get(template.get('package_index'), {})
        if route.get('duplication_source_slot') != original['slot_index'] or not route.get('duplication_skin_index'):
            raise ValueError('Skin lacks a qualified duplication route')
        original['stage_id'] = route['source_logical_id']
        original['duplication_parent_slot'] = route['duplication_parent_slot']
        original['duplication_skin_index'] = route['duplication_skin_index']
        originals = manifest.get('dol_patch', build.get('dol_patch', {})).get('original_tournament_stages', [])
        parents = [row for row in [*originals, *build.get('stages', [])]
                   if row.get('slot_index') == route['duplication_parent_slot']
                   and not row.get('hidden_skin') and not row.get('hidden_template')]
        if len(parents) != 1 or parents[0].get('package_index') is not None:
            raise ValueError('Skin requires one visible native parent route')
        original['duplication_parent_route'] = {key: parents[0].get(key)
            for key in ('slot_index', 'load_id', 'custom_dat_path')}
    else:
        original['stage_id'] = stage_catalog_order_id(original)
    if original['stage_id'] != template.get('source_logical_id'):
        raise ValueError('Imported duplication source lacks its stable native logical identity')
    return original


def retail_scenario(original: dict, screenshot_dir: Path, *, visible_count: int = 29,
                    timeout_seconds: int = 75, catalog_grid: bool = False,
                    logical_index: int | None = None,
                    catalog_entries: list[dict] | None = None) -> dict:
    if catalog_entries is not None:
        positions = [i for i, entry in enumerate(catalog_entries)
                     if entry['id'] == original['stage_id']]
        if len(positions) != 1 or (logical_index is not None and logical_index != positions[0]):
            raise ValueError('Retail stage must have one matching logical catalog position')
        logical_index, catalog_grid = positions[0], True
        page, _slot = catalog.catalog_grid_position(logical_index, catalog_entries=catalog_entries)
        visible_count = sum(catalog.catalog_grid_position(i, catalog_entries=catalog_entries)[0] == page
                            for i in range(len(catalog_entries)))
    slot = original['slot_index']
    load, internal = RETAIL[slot]
    prefix = f'retail-{slot:02d}-{catalog.slug(original["name"])}'
    actions = catalog.populated_custom_sss_selection_actions(
        bundle=Path('unused'), stage_index=slot, stage_id=prefix,
        visible_count=visible_count, sss_slot_index=slot,
        populate_sss=False, menu_mode='vs', catalog_grid=catalog_grid,
        logical_index=logical_index, catalog_entries=catalog_entries)[:-1]

    def path(name): return str(screenshot_dir / f'{prefix}-{name}.png')
    def after(name, delay):
        return {'kind': 'screenshot.saved', 'where': {'path': path(name)}, 'after_frames': delay}
    def shot(name, at):
        actions.append({'id': prefix + '-' + name, 'type': 'screenshot', 'at': at, 'path': path(name)})
    def press(name, button, at):
        actions.append({'id': prefix + '-' + name, 'type': 'script', 'pad': 1, 'at': at,
                        'entries': [{'frame': 0, 'buttons': [button], 'sx': .5, 'sy': .5},
                                    {'frame': 8, 'buttons': []}]})

    screen_slot = catalog.catalog_grid_position(logical_index, catalog_entries=catalog_entries)[1] if catalog_grid and logical_index is not None else slot
    navigation_frames = max(entry["frame"] for entry in actions[-1]["entries"])
    shot('sss', {'kind': 'input.script.loaded', 'where': {
         'action_id': f'select_meta_stage_custom_sss_slot_{screen_slot}'},
         'after_frames': max(420, navigation_frames + 120)})
    press('open', 'Y', after('sss', 120))
    shot('options', after('sss', 360))
    press('close', 'B', after('options', 120))
    press('play', 'A', after('options', 360))
    match = {'scene_key': 'vs_match', 'stage_identity_latched': True,
             'stage_select_load_id': load, 'internal_stage_id': internal}
    shot('loaded', {'kind': 'match.state', 'where': match, 'after_frames': 300})
    shot('playing', {'kind': 'match.state', 'where': match, 'after_frames': 600})
    actions += [
        {'id': prefix + '-stop', 'type': 'stop', 'at': after('playing', 30)},
        {'id': prefix + '-failsafe', 'type': 'stop', 'at': {'frame': 7000}},
    ]
    return {'description': 'Cold boot retail tournament stage through A Play. Y options is inspected and cancelled; no stage, card, or cursor memory injection.',
            'timeout_seconds': timeout_seconds, 'actions': actions,
            'assertions': [{'id': prefix + '-survival', 'type': 'match_survival',
                            'scene_key': 'vs_match', 'stage_select_load_id': load,
                            'internal_stage_id': internal, 'require_stage_identity_latched': True,
                            'min_match_rows': 10, 'min_player_rows': 10, 'required_player_ports': [1, 2], 'max_abs_position': 2000.0}]}


def verify_events(events: list[dict], scenario: dict, original: dict, *,
                  template: dict | None = None, card: dict | None = None,
                  seed: dict | None = None, require_files: bool = True,
                  expected_copy_index: int | None = None) -> dict:
    checks, shots = [], {}
    def check(name, passed, detail=None):
        checks.append({'name': name, 'passed': bool(passed), 'detail': detail})
    def rows(kind): return [e for e in events if e.get('kind') == kind]
    def snapshot(frame, kind):
        found = [e for e in rows(kind) if e.get('frame', -1) <= frame]
        return found[-1].get('payload', {}) if found else {}
    def shot_frame(suffix):
        matches = [(key, value['frame']) for key, value in shots.items() if key.endswith('-' + suffix)]
        # "copy-options" is a separate later view from the original "options".
        matches.sort(key=lambda item: len(item[0]))
        return matches[0][1] if matches else -1
    def state(suffix): return snapshot(shot_frame(suffix), 'stage_select.state')
    def meta_slot(suffix, logical):
        values = snapshot(shot_frame(suffix), 'stage_select.custom_metadata').get('slots', [])
        return next((x for x in values if x.get('logical_stage_id') == logical and x.get('visible') is True), {})

    last_frame = max((e.get('frame', 0) for e in events), default=0)
    missing = []
    for action in scenario['actions']:
        if action['id'].endswith('failsafe') or 'timeout_stop' in action['id']:
            continue
        kind = action['type']
        if kind == 'screenshot':
            found = [e for e in rows('screenshot.saved')
                     if Path(e.get('payload', {}).get('path', '')) == Path(action['path'])]
            if len(found) != 1:
                missing.append(action['id'])
                continue
            path = Path(action['path'])
            if require_files and not path.is_file():
                missing.append(action['id'] + ':file')
            shots[path.stem] = {'path': str(path), 'frame': found[0]['frame'],
                                'sha1': hashlib.sha1(path.read_bytes()).hexdigest() if path.is_file() else None}
        else:
            completion = {'script': 'input.script.loaded', 'fighter_teleport': 'fighter.teleported',
                          'stop': 'emulation.stop_requested'}.get(kind)
            found = [e for e in rows(completion) if e.get('payload', {}).get('action_id') == action['id']]
            if len(found) != 1:
                missing.append(action['id'])
            elif kind == 'script' and found[0]['payload'].get('base_frame', found[0]['frame']) + max(
                    entry['frame'] for entry in action['entries']) > last_frame:
                missing.append(action['id'] + ':unfinished')
    check('required_actions_completed', not missing, missing)
    check('native_controller_selection', not any(a['type'] in {'guest_write', 'meta_stage_bundle', 'load_state'}
          for a in scenario['actions']))
    slot = original['slot_index']
    imported = original.get('external_stage_id') in IMPORTED_ORIGINALS
    load, internal = (IMPORTED_ORIGINALS[original['external_stage_id']][:2]
                      if imported else RETAIL[slot])
    original_id = original['stage_id']
    origin_suffix = 'original' if template else 'sss'
    source = meta_slot(origin_suffix, original_id)
    # Tile telemetry describes the logical parent even after a skin changes its
    # presentation. Verify that parent here; the committed copy's asset, DAT and
    # runtime package below independently prove the concrete selected skin.
    tile_route = original.get('duplication_parent_route', original)
    tile_path = tile_route.get('custom_dat_path')
    tile_check = ('skin_parent_tile_identity' if original.get('hidden_skin') else
                  'imported_tile_identity' if imported else 'retail_tile_identity')
    check(tile_check, source.get('package_entry') == tile_route['slot_index']
          and source.get('stage_select_load_id') == tile_route['load_id']
          and source.get('meta_stage_index') is None
          and (source.get('custom_stage_dat_path') == tile_path if tile_path
               else source.get('custom_stage_dat_path') in ('', None))
          and source.get('thumbnail_present') is True, source)
    options = state('options').get('catalog', {})
    check('original_options', options.get('manage_state') == 1 and options.get('status') == 2
          and options.get('result') == 0 and options.get('selection_id') == original_id
          and options.get('manage_action') == (4 if slot == 10 and not imported else 0), options)
    before = state(origin_suffix).get('catalog', {})
    matches = [e for e in rows('match.state') if e.get('payload', {}).get('scene_key') == 'vs_match'
               and e['payload'].get('stage_identity_latched') is True]
    check('real_match_started', bool(matches) and max(e['payload'].get('match_local_frame', 0) for e in matches) >= 240)
    if template:
        after = state('duplicated').get('catalog', {})
        added = set(after.get('ids', [])) - set(before.get('ids', []))
        copy_id = next(iter(added)) if len(added) == 1 else 0
        check('one_copy_committed', copy_id != 0 and copy_id != original_id
              and after.get('count') == before.get('count', 0) + 1
              and set(before.get('ids', [])).issubset(after.get('ids', []))
              and after.get('status') == 2 and after.get('result') == 0
              and after.get('manage_state') == 1 and after.get('selection_id') == copy_id, after)
        ids_before, ids_after = before.get('ids', []), after.get('ids', [])
        # Grouped catalog reports supply an independently predicted insertion
        # index from immutable manifest types and seed order. Historical
        # reports retain their original adjacent-copy contract.
        expected_index = expected_copy_index if expected_copy_index is not None else (
            ids_before.index(original_id) + 1 if original_id in ids_before else -1)
        expected_order = list(ids_before)
        valid_index = (type(expected_index) is int and 0 <= expected_index <= len(ids_before))
        if valid_index:
            expected_order.insert(expected_index, copy_id)
        check('copy_inserted_at_expected_position', valid_index and copy_id != 0
              and ids_after == expected_order,
              {'expected_index': expected_index, 'expected_order': expected_order, 'actual_order': ids_after})
        mapped = meta_slot('sss', copy_id)
        selection = state('sss')
        selected_catalog = selection.get('catalog', {})
        selected_ids, selected_assets = selected_catalog.get('ids', []), selected_catalog.get('assets', [])
        copy_index = selected_ids.index(copy_id) if copy_id in selected_ids else -1
        # The native catalog table is current after a mutation; older Dolphin
        # binaries emit custom_metadata only for the initial static tile table.
        # Match DAT + runtime package checks below complete the identity chain.
        check('copy_maps_hidden_package', 0 <= copy_index < len(selected_assets)
              and selected_assets[copy_index] == template['slot_index']
              and (not mapped or (mapped.get('package_entry') == template['slot_index']
                   and mapped.get('meta_stage_index') == template['package_index']
                   and mapped.get('custom_stage_dat_path') == template['custom_dat_path'])),
              {'catalog_copy_index': copy_index, 'catalog_assets': selected_assets,
               'refreshed_tile_metadata': mapped or None})
        if before.get('folder_mapping'):
            folders = selected_catalog.get('folders', [])
            pages = selected_catalog.get('pages', [])
            slots = selected_catalog.get('slots', [])
            has_position = 0 <= copy_index < min(len(folders), len(pages), len(slots))
            check('copy_selected_in_custom_folder', has_position and folders[copy_index] == 1
                  and selection.get('custom_stage_page_index') == pages[copy_index]
                  and selection.get('slot_index') == slots[copy_index],
                  {'logical_index': copy_index, 'folders': folders,
                   'pages': pages, 'slots': slots})
        copy_options = state('copy-options').get('catalog', {})
        check('copy_exposes_edit', copy_options.get('manage_state') == 1
              and copy_options.get('manage_action') == 6 and copy_options.get('selection_id') == copy_id,
              copy_options)
        check('copy_match_route', bool(matches) and all(e['payload'].get('custom_stage_sss_slot') == template['slot_index']
              and e['payload'].get('custom_stage_dat_path') == template['custom_dat_path']
              and e['payload'].get('stage_select_load_id') == template['load_id']
              and e['payload'].get('internal_stage_id') == template['runtime_stage_id'] for e in matches))
        check('copy_runtime_logical_identity', any(e.get('payload', {}).get('active_stage_id_hash') == copy_id
              and e['payload'].get('state') == 5 and e['payload'].get('hud_live') == 0
              for e in rows('stage_editor.state')))
        active = [e for e in rows('meta_stage.runtime') if e.get('payload', {}).get('active') is True]
        check('copy_runtime_package', bool(active) and all(e['payload'].get('selected_stage_index') == template['package_index']
              and e['payload'].get('package_header_valid') is True for e in active))
        if card is not None:
            key = f'{copy_id:08x}'
            source_key = f'{original_id:08x}'
            saved = next((e for e in card.get('catalog', []) if e['stage_id_hash'] == key), {})
            identity = template['catalog_identity']
            check('copy_saved_identity', saved.get('kind') == 'copy' and saved.get('package_stage_id_hash') == f'{identity["stage_id"]:08x}'
                  and saved.get('base') == {'package_version': identity['package_version'],
                                           'identity_version': identity.get('identity_version', 1),
                                           'package_sha1': identity['package_sha1']}, saved)
            check('fresh_template_geometry', all(not e.get('records') for e in card.get('stages', [])
                                                 if e['stage_id_hash'] == key))
            check('copy_order_saved', card.get('catalog_order') == [f'{value:08x}' for value in ids_after])
            music = {e['stage_id_hash']: {k: v for k, v in e.items() if k != 'stage_id_hash'} for e in card.get('music', [])}
            check('copy_inherits_original_music', music.get(key) == music.get(source_key))
            if seed is not None:
                check('existing_card_records_and_favorites_preserved',
                      [e for e in card.get('stages', []) if e['stage_id_hash'] != key] == seed.get('stages')
                      and card.get('favorite_keys') == seed.get('favorite_keys'))
                check('existing_catalog_preserved', [e for e in card.get('catalog', []) if e['stage_id_hash'] != key] == seed.get('catalog', []))
                check('existing_music_preserved', [e for e in card.get('music', []) if e['stage_id_hash'] != key] == seed.get('music', []))
    else:
        check('retail_match_route', bool(matches) and all(
            e['payload'].get('stage_select_load_id') == load and e['payload'].get('internal_stage_id') == internal
            # Core's match field falls back to the visible asset when the raw
            # custom selection is -1. Native route and raw SSS latch disambiguate.
            and e['payload'].get('custom_stage_sss_slot') in (-1, None, slot)
            and e['payload'].get('custom_stage_dat_path') in ('', None) for e in matches))
        check('retail_raw_custom_selection_unset', any(e.get('payload', {}).get('confirm') == 2
              and e['payload'].get('slot_index') == slot
              and e['payload'].get('custom_stage_selected_sss_slot') == -1
              for e in rows('stage_select.state')))
        # Runtime state is emitted on change. A cold-boot inactive sample plus
        # no active sample throughout the lane proves no custom activation.
        meta = rows('meta_stage.runtime')
        check('retail_meta_inactive', any(e.get('payload', {}).get('offsets_present') is True for e in meta)
              and all(e.get('payload', {}).get('active') is False for e in meta))
        check('retail_not_editing', all(e.get('payload', {}).get('hud_live', 0) == 0
              and e.get('payload', {}).get('pause_owned', 0) == 0 for e in rows('stage_editor.state')))
        if card is not None and seed is not None:
            keys = ('stages', 'favorite_keys', 'catalog', 'catalog_order', 'music')
            check('retail_card_unchanged', all(card.get(k) == seed.get(k) for k in keys))
    return {'passed': all(c['passed'] for c in checks), 'checks': checks, 'screenshots': shots}


def verify_result(result: dict, scenario: dict, original: dict, *, template: dict | None = None,
                  expected_iso_sha1: str | None = None, seed_card: Path | None = None,
                  expected_copy_index: int | None = None) -> dict:
    events = [json.loads(line) for line in Path(result['events_archive_path']).read_text().splitlines() if line]
    cards = list((Path(result['user_dir']) / 'GC/USA/Card A').glob('*-MeleeStageBuilder.gci'))
    seed = inspect_path(seed_card) if seed_card else None
    proof = verify_events(events, scenario, original, template=template,
                          card=inspect_path(cards[0]) if len(cards) == 1 else None, seed=seed,
                          expected_copy_index=expected_copy_index)
    process = result.get('dolphin_process', {})
    profile = process.get('launch_profile', {})
    checks = proof['checks']
    checks += [{'name': 'completed_cleanly', 'passed': result.get('status') == 'ok'
                and process.get('returncode') == 0 and not process.get('force_killed')},
               {'name': 'fresh_boot', 'passed': profile.get('load_state') is None
                and not any(e.get('kind', '').startswith('savestate.load') for e in events)}]
    if expected_iso_sha1 is not None:
        checks.append({'name': 'exact_iso', 'passed': profile.get('iso', {}).get('sha1') == expected_iso_sha1})
    if template is not None or seed_card is not None:
        checks.append({'name': 'exactly_one_saved_card', 'passed': len(cards) == 1})
    proof['passed'] = all(c['passed'] for c in checks)
    return proof


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--generate-retail', type=Path, help='Write six scenarios and retail-plan.json; never starts Dolphin')
    parser.add_argument('--screenshots', type=Path)
    parser.add_argument('--retail-runtime-root', type=Path, help='Contains retail-0, retail-2, ... isolated runtimes')
    parser.add_argument('--catalog-report', type=Path)
    parser.add_argument('--expected-iso-sha1')
    parser.add_argument('--seed-card', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text())
    originals = originals_from_manifest(manifest)
    entries = catalog.catalog_logical_entries(manifest, inspect_path(args.seed_card) if args.seed_card else None)
    scenario_options = {'catalog_entries': entries} if any('folder_id' in entry for entry in entries) else {}
    if args.generate_retail:
        args.generate_retail.mkdir(parents=True, exist_ok=True)
        screenshots = (args.screenshots or args.generate_retail / 'screenshots').resolve()
        plan = []
        for slot, original in originals.items():
            path = args.generate_retail / f'retail-{slot}.json'
            path.write_text(json.dumps(retail_scenario(original, screenshots, **scenario_options), indent=2) + '\n')
            plan.append({'slot': slot, 'scenario': str(path.resolve()), 'original': original})
        (args.generate_retail / 'retail-plan.json').write_text(json.dumps(plan, indent=2) + '\n')
        print(json.dumps({'generated': len(plan), 'plan': str(args.generate_retail / 'retail-plan.json')}))
        return 0
    if not args.expected_iso_sha1 or not args.output or not args.retail_runtime_root or not args.catalog_report:
        parser.error('verification requires --retail-runtime-root, --catalog-report, --expected-iso-sha1 and --output')
    lanes = {}
    for slot, original in originals.items():
        runtime = args.retail_runtime_root / f'retail-{slot}'
        result = json.loads((runtime / 'artifacts/last_scenario_result.json').read_text())
        scenario = retail_scenario(original, (args.screenshots or args.retail_runtime_root / 'screenshots').resolve(), **scenario_options)
        lanes[f'retail-{slot}'] = verify_result(result, scenario, original,
            expected_iso_sha1=args.expected_iso_sha1, seed_card=args.seed_card)
    report = json.loads(args.catalog_report.read_text())
    templates = catalog.installed_template_routes(manifest)
    duplicate_stages = [row for row in report['stages'] if row['stage_index'] in templates]
    for row in duplicate_stages:
        template = templates[row['stage_index']]
        result = json.loads(Path(row['result_path']).read_text())
        scenario = json.loads(Path(row['scenario']).read_text())
        lanes[f'copy-{row["stage_index"]}'] = verify_result(result, scenario, duplication_original_from_manifest(manifest, template),
            template=template, expected_iso_sha1=args.expected_iso_sha1, seed_card=args.seed_card,
            expected_copy_index=row.get("expected_copy_index"))
    expected_templates = {key for key, value in templates.items() if not value.get('legacy_copy_source_only')}
    expected_packages = {row['package_index'] for row in manifest['visual_archive_build']['stages']
                         if row.get('package_index') is not None and not row.get('legacy_copy_source_only')}
    imported_count = sum(value.get('protected_template') in IMPORTED_ORIGINALS for value in templates.values())
    complete = {row['stage_index'] for row in duplicate_stages} == expected_templates and len(duplicate_stages) == 5 + imported_count
    complete = complete and {row['stage_index'] for row in report['stages']} == expected_packages
    output = {'schema': 'melee.neutral_stage_runtime_proof/v1', 'passed': complete and report.get('ok') is True
              and all(lane['passed'] for lane in lanes.values()), 'five_template_lanes': complete,
              'expected_iso_sha1': args.expected_iso_sha1, 'lanes': lanes,
              'visual_review': 'Screenshots need separate spatial, surface and UI review.'}
    args.output.write_text(json.dumps(output, indent=2) + '\n')
    print(json.dumps({'passed': output['passed'], 'lanes': len(lanes), 'output': str(args.output)}))
    return 0 if output['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
