#!/usr/bin/env -S uv run python
"""Check isolated stage-catalog creation, independent saves, deletion and cold reload."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
try:
    from tools.ingame_edit_card import inspect_path
    from tools.run_meta_stage_runtime_catalog import catalog_logical_entries
    from tools import stage_folders
except ModuleNotFoundError:  # direct script execution
    from ingame_edit_card import inspect_path
    from run_meta_stage_runtime_catalog import catalog_logical_entries
    import stage_folders


def folder_mapping_report(catalog: dict, expected_entries: list[dict] | None = None) -> dict:
    """Check live page/slot publication against identity folders and saved order."""
    errors = []
    expected = {row["id"]: row["folder_id"] for row in (expected_entries or []) if "folder_id" in row}
    if not catalog.get("folder_mapping"):
        return {"passed": not expected, "errors": ["Folder telemetry is absent"] if expected else []}
    count = catalog.get("count")
    arrays = [catalog.get(key) for key in ("ids", "folders", "pages", "slots")]
    if (isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 128
            or any(not isinstance(values, list) or len(values) != count for values in arrays)):
        return {"passed": False, "errors": ["Folder telemetry arrays are incomplete"]}
    ids, folders, pages, slots = arrays
    registry = stage_folders.registry()
    if len(set(ids)) != count:
        errors.append("Logical identities are duplicated")
    rows = []
    for index, (identity, folder) in enumerate(zip(ids, folders, strict=True)):
        if isinstance(folder, bool) or not isinstance(folder, int) or not 0 <= folder < len(registry):
            errors.append(f"Entry {index} has an invalid folder")
            continue
        folder_id = registry[folder]["id"]
        # These fixture-created copies must live in Custom even when their
        # hidden source asset belongs to an imported original.
        expected_folder = expected.get(identity, "custom" if identity in (1, 2) else None)
        if expected and expected_folder is None:
            errors.append(f"Unexpected logical identity {identity}")
        elif expected_folder is not None and folder_id != expected_folder:
            errors.append(f"Identity {identity} has the wrong folder")
        rows.append({"folder_id": folder_id})
    if len(rows) == count:
        for page in stage_folders.pages(rows):
            for slot, index in enumerate(page["logical_indices"]):
                if pages[index] != page["page_index"] or slots[index] != slot:
                    errors.append(f"Identity {ids[index]} has the wrong display page or slot")
    return {"passed": not errors, "errors": errors}


def verify(runs: dict[str, Path], expected_iso_sha1: str, seed_card: Path | None = None,
           package_manifest: dict | None = None) -> dict:
    checks, cards, screenshots, event_sets = [], {}, {}, {}
    seed = inspect_path(seed_card) if seed_card else {'stages': []}
    expected_entries = catalog_logical_entries(package_manifest, seed) if package_manifest is not None else None
    initial_count = len(expected_entries) if expected_entries is not None else 34
    def check(name, passed, detail=None):
        checks.append({'name': name, 'passed': bool(passed), 'detail': detail})
    for lane, runtime in runs.items():
        result = json.loads((runtime / 'artifacts/last_scenario_result.json').read_text())
        events = [json.loads(line) for line in Path(result['events_archive_path']).read_text().splitlines() if line]
        event_sets[lane] = events
        check(lane + '_completed', result.get('status') == 'ok', result.get('status'))
        check(lane + '_exact_iso', result.get('dolphin_process', {}).get('launch_profile', {}).get('iso', {}).get('sha1') == expected_iso_sha1)
        missing = [x.get('id') for x in result.get('pending_actions', []) if not x.get('completed') and not x.get('id', '').endswith('failsafe')]
        check(lane + '_all_actions', not missing, missing)
        card_files = list((runtime / 'dolphin-user/GC/USA/Card A').glob('*-MeleeStageBuilder.gci'))
        check(lane + '_card_exists', len(card_files) == 1)
        cards[lane] = inspect_path(card_files[0]) if len(card_files) == 1 else {}
        for e in events:
            if e.get('kind') == 'screenshot.saved':
                path = Path(e['payload']['path'])
                screenshots[path.stem] = {'path': str(path), 'frame': e['frame'], 'lane': lane,
                    'sha1': hashlib.sha1(path.read_bytes()).hexdigest() if path.is_file() else None}
    def snapshot(lane, name, kind):
        frame = screenshots.get(name, {}).get('frame', -1)
        matches = [e for e in event_sets[lane] if e.get('kind') == kind and e.get('frame', 0) <= frame]
        return matches[-1]['payload'] if matches else {}
    def catalog(lane, name): return snapshot(lane, name, 'stage_select.state').get('catalog') or {}
    for lane, name, count, selected in [('create','create-manage',initial_count,None),('create','create-duplicated',initial_count+1,1),('copy','copy-duplicated',initial_count+2,2),('manage','manage-reordered',initial_count+2,2),('manage','manage-deleted',initial_count+1,None),('cold','cold-sss',initial_count+1,None)]:
        state = catalog(lane, name)
        check(name + '_count', state.get('count') == count, state)
        mapping = folder_mapping_report(state, expected_entries)
        check(name + '_folder_mapping', mapping['passed'], mapping['errors'])
        check(name + '_committed', state.get('status') == 2 and state.get('result') == 0, {'status':state.get('status'),'result':state.get('result')})
        if selected is not None: check(name + '_selection', state.get('selection_id') == selected, state.get('selection_id'))
    reordered = catalog('manage', 'manage-reordered').get('ids', [])
    check('copy2_moved_before_copy1', 1 in reordered and 2 in reordered and reordered.index(2) + 1 == reordered.index(1), reordered)
    check('delete_confirmation_is_visible_state', catalog('manage', 'manage-delete-confirm').get('manage_state') == 2)
    for lane, name, count, stage in [('create','create-editor',4,1),('create','create-playing',5,1),('copy','copy-editor',5,2),('copy','copy-playing',6,2),('cold','cold-editor',5,1),('cold','cold-playing',5,1)]:
        state = snapshot(lane, name, 'stage_editor.state')
        check(name + '_identity_and_geometry', state.get('item_count') == count and state.get('active_stage_id_hash') == stage and state.get('model_error') == 0 and state.get('state') == (5 if name.endswith('playing') else 3) and (not name.endswith('playing') or (state.get('card_result') == 0 and state.get('pause_owned') == 0 and state.get('hud_live') == 0)),
              {k:state.get(k) for k in ('state','item_count','active_stage_id_hash','model_error','card_result')})
    def stages(lane): return {s['stage_id_hash']:s for s in cards[lane].get('stages', [])}
    def records(lane, stage):
        return sorted(json.dumps({k:v for k,v in r.items() if k != 'stage_id_hash'}, sort_keys=True)
                      for r in stages(lane).get(stage, {}).get('records', []))
    first = records('create','00000001')
    check('copy1_saved_edits_exist', bool(first))
    for lane in ('copy','manage','cold'):
        check(lane + '_copy1_edits_unchanged', records(lane,'00000001') == first)
    second = records('copy','00000002')
    check('copy2_has_independent_extra_edit', len(second) > len(first) and set(first).issubset(second))
    check('copy2_removed_from_card', '00000002' not in stages('manage') and all(e['stage_id_hash'] != '00000002' for e in cards['manage'].get('catalog', [])))
    check('catalog_order_persists', cards['manage'].get('catalog_order') == cards['cold'].get('catalog_order'))
    check('surviving_copy_reorder_persists', cards['cold'].get('catalog_order', [])[:1] == ['00000001'] and catalog('cold','cold-sss').get('ids', [])[:1] == [1])
    original = {item['stage_id_hash']: item for item in seed['stages']}
    check('neutral_templates_have_no_saved_overrides', all(set(stages(lane)).issubset(set(original) | {'00000001','00000002'}) for lane in runs))
    for lane in runs:
        check(lane + '_favorites_preserved', cards[lane].get('favorite_keys', []) == seed.get('favorite_keys', []))
        check(lane + '_original_saved_stages_preserved', all(stages(lane).get(key) == value for key, value in original.items()), sorted(original))
    check('cold_visible_order_matches_card', catalog('cold','cold-sss').get('ids') == [int(x,16) for x in cards['cold'].get('catalog_order', [])])
    check('all_captured_files_exist', bool(screenshots) and all(x['sha1'] for x in screenshots.values()))
    return {'schema':'melee.stage_catalog_runtime_proof/v1','passed':all(c['passed'] for c in checks),
            'expected_iso_sha1':expected_iso_sha1,'checks':checks,'screenshots':screenshots,
            'cards':cards,'visual_review':'Fresh screenshots require separate manual spatial and UI review.'}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for lane in ('create','copy','manage','cold'):p.add_argument('--'+lane,type=Path,required=True)
    p.add_argument('--package-manifest',type=Path)
    p.add_argument('--seed-card',type=Path);p.add_argument('--expected-iso-sha1',required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args(); report=verify({x:getattr(a,x) for x in ('create','copy','manage','cold')},a.expected_iso_sha1,a.seed_card,
        json.loads(a.package_manifest.read_text()) if a.package_manifest else None)
    a.output.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({'passed':report['passed'],'checks':len(report['checks']),'failures':[x for x in report['checks'] if not x['passed']]},indent=2));return 0 if report['passed'] else 1
if __name__=='__main__':raise SystemExit(main())
