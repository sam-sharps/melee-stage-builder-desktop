#!/usr/bin/env -S uv run python
"""Prepare/verify an isolated 33-piece editor save/cold-reload; never run Dolphin."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from . import dolphin_agent, ingame_edit_card as card, run_meta_stage_runtime_catalog as catalog
except ImportError:
    import dolphin_agent
    import ingame_edit_card as card
    import run_meta_stage_runtime_catalog as catalog

SMASHVILLE = "beyond_melee_smashville_moving_platform"
CLONES = 30
TOTAL = 33


def read(path):
    return json.loads(Path(path).read_text())


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n")


def event(kind, where, delay=12):
    return {"kind": kind, "where": where, "after_frames": delay}


def ui(where, delay=12):
    return event("stage_editor.state", where, delay)


def make_lane(base, folder, lane, select_frames=9):
    """Chain native input to measured counts, never synthetic editor state."""
    scenario = deepcopy(base)
    scenario["timeout_seconds"] = 180
    scenario["description"] = (
        "ISOLATED DISPOSABLE RUNTIME ONLY. "
        + ("Fresh editor card; duplicate authored Smashville 30 times, refuse piece34, save33. "
           if lane == "fill" else "Cold boot the exact fill ISO/card; verify all30 saved clones, no reset or writes. ")
        + "Real VS CSS and installed SSS; no guest editor writes or savestate."
    )
    scenario["boot"] = {"fresh_stage_editor_card": lane == "fill",
                        "visual_keepalive_interval_frames": 60}
    actions = scenario["actions"] = [a for a in scenario["actions"] if a["type"] != "stop"]

    def script(name, at, entries):
        actions.append({"id": name, "type": "script", "pad": 1, "at": at, "entries": entries})

    def neutral(frame):
        return {"frame": frame, "buttons": [], "sx": .5, "sy": .5, "cx": .5, "cy": .5}

    def tap(name, at, buttons):
        script(name, at, [{**neutral(0), "buttons": buttons}, neutral(6)])

    def shot(name, at):
        path = str((folder / "screenshots" / (name + ".png")).resolve())
        actions.append({"id": name, "type": "screenshot", "at": at, "path": path})
        return event("screenshot.saved", {"path": path}, 12)

    playing = event("match.state", {"scene_key": "vs_match", "stage_identity_latched": True}, 180)
    if lane == "reload":
        shot("cold-playing-180", playing)
        shot("cold-playing-300", {**playing, "after_frames": 300})
    tap("pressure-pause", {**playing, "after_frames": 420}, ["START"])
    tap("pressure-enter", ui({"state": 5, "workspace_active": 1,
        "stock_start_pass_through_count": 1, "stock_pause_probe_ready": True,
        "stock_pauser": 0, "hud_live": 0}, 20), ["Y", "B"])
    initial = shot("editor-initial", ui({"state": 3, "prototype_mode": 0,
        "item_count": 3 if lane == "fill" else TOTAL,
        "clone_wrapper_live_count": 0 if lane == "fill" else CLONES,
        "selection_count": 0, "model_error": 0, "hud_live": 1, "pause_owned": 1}, 30))
    if lane == "fill":
        script("pressure-cursor", initial, [{**neutral(0), "sy": 1}, neutral(select_frames)])
        tap("pressure-select", {**initial, "after_frames": 12 + select_frames + 18}, ["A"])
        trigger = ui({"state": 3, "prototype_mode": 0, "selected_item": 1,
                      "selection_count": 1, "model_error": 0})
        for count in range(1, CLONES + 1):
            tap(f"duplicate-{count:02d}", trigger, ["X"])
            trigger = ui({"state": 3, "prototype_mode": 0, "item_count": 3 + count,
                "clone_wrapper_live_count": count, "selection_count": 1,
                "selected_is_clone": 1, "model_error": 0})
        full = shot("full-33", {**trigger, "after_frames": 30})
        tap("duplicate-excess", full, ["X"])
        refused = shot("capacity-refused", ui({"state": 3, "item_count": TOTAL,
            "clone_wrapper_live_count": CLONES, "model_error": 4}, 18))
        tap("clear-selection", refused, ["B"])
        script("zoom-out", {**refused, "after_frames": 42},
               [{**neutral(0), "buttons": ["L", "R"], "cy": 0}, neutral(90)])
        final = shot("full-33-wide", {**refused, "after_frames": 150})
        tap("pressure-save-play", final, ["START"])
        saved = shot("saved-playing", ui({"state": 5, "item_count": TOTAL,
            "clone_wrapper_live_count": CLONES, "last_action": 8,
            "card_result": 0, "hud_live": 0, "pause_owned": 0}, 90))
        last = shot("saved-playing-later", {**saved, "after_frames": 180})
    else:
        last = shot("cold-editor-33", {**initial, "after_frames": 30})
    actions.extend([
        {"id": "pressure-stop", "type": "stop", "at": {**last, "after_frames": 30}},
        {"id": "pressure-failsafe", "type": "stop", "at": {"frame": 12000}},
    ])
    dolphin_agent.validate_scenario(scenario)
    return scenario


def prepare(args):
    summary, manifest = read(args.build_summary), read(args.package_manifest)
    matches = [s for s in summary["stages"] if s["id"] == args.stage]
    if len(matches) != 1:
        raise ValueError("--stage must uniquely match a built stage ID")
    stage = matches[0]
    detail = catalog.load_stage_summary(stage)
    components = detail["components"]
    authored = [c for c in components if not c["flags"]["editor_palette"]]
    palette = [c for c in components if c["flags"]["editor_palette"]]
    if (len(authored) != 3 or authored[1]["prototype_id"] != SMASHVILLE
            or authored[1]["transform"]["x"] != 0 or authored[1]["transform"]["y"] != 35
            or detail["stage"]["base_template"] != "battlefield"):
        raise ValueError("Pressure cursor calibration requires the unchanged three-piece Moving Platforms Battlefield fixture")
    if len(palette) < 95 or not {SMASHVILLE, "yoshis_story_randall"} <= {c["prototype_id"] for c in palette}:
        raise ValueError("Pressure proof requires the full95-prototype shared backing palette")
    slots, _visible = catalog.installed_sss_slot_map(manifest, summary)
    entries = catalog.catalog_logical_entries(manifest)
    slot = slots[stage["index"]]
    positions = [i for i, row in enumerate(entries) if row["asset"] == slot]
    if len(positions) != 1:
        raise ValueError("Built stage must have one installed logical tile")
    logical = positions[0]
    visible = min(24, len(entries) - logical // 24 * 24)
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    plan = {"schema": "melee.editor_pressure_probe/v1", "stage_id": args.stage,
        "stage_index": stage["index"], "stage_id_hash": detail["stage"]["id_hash"].removeprefix("0x"),
        "package_sha1": detail["package_sha1"], "iso_sha1": manifest["output_iso_file"]["sha1"],
        "build_summary": str(args.build_summary.resolve()), "package_manifest": str(args.package_manifest.resolve()),
        "authored_count": 3, "clone_count": CLONES, "visible_count": TOTAL,
        "palette_count": len(palette), "component_count": len(components),
        "source_component_hash": authored[1]["id_hash"].removeprefix("0x"),
        "moving_map_id": authored[1]["visual_wrapper_locator"]["map_id"], "lanes": {}}
    for lane in ("fill", "reload"):
        folder = out / lane
        (folder / "screenshots").mkdir(parents=True, exist_ok=True)
        base = catalog.scenario_for_stage(stage, bundle=args.bundle.resolve(),
            build_summary=args.build_summary.resolve(), screenshot_dir=folder / "screenshots",
            timeout_seconds=180, require_player_contact=False, visible_count=visible,
            metadata_visible_count=visible, sss_slot_index=slot, populate_sss=False,
            use_loaded_sss_fixture=False, menu_mode="vs", catalog_grid=True, logical_index=logical)
        scenario = make_lane(base, folder, lane, args.select_frames)
        path = folder / "scenario.json"
        write(path, scenario)
        plan["lanes"][lane] = {"scenario": str(path)}
    plan["instructions"] = ["Use an isolated disposable runtime. Fill intentionally starts with an empty editor card.",
        "After fill, copy its actual MeleeStageBuilder.gci to saved-card.gci; preserve the same card for reload.",
        "Run reload in a new Dolphin process with the exact same ISO and the saved card; no savestate or fresh-card flag.",
        "Keep a second card snapshot after reload; verifier requires exact identity and byte-preservation.",
        "Screenshots require manual inspection. Visual node telemetry is capped128 per map, so it cannot enumerate all30 meshes."]
    write(out / "plan.json", plan)
    print(json.dumps(plan, indent=2))


def verify_lane(plan, lane, result, events):
    checks = []

    def check(name, passed, detail=None):
        checks.append({"name": lane + ":" + name, "passed": bool(passed), "detail": detail})

    process = result.get("dolphin_process", {})
    launch = process.get("launch_profile", {})
    check("completed", result.get("status") == "ok" and process.get("returncode") == 0
          and not process.get("timed_out") and not process.get("force_killed"))
    check("exact_iso", launch.get("iso", {}).get("sha1") == plan["iso_sha1"])
    check("cold_process", launch.get("load_state") is None and not any(
        e["kind"].startswith("savestate.load") for e in events))
    check("no_injection_or_memory_fault", not any(e["kind"] in {
        "guest_memory.poked", "meta_stage.bundle_loaded", "stage_editor.records_injected",
        "memory.invalid_access", "hsd.assert", "os.panic"} for e in events))
    scenario = read(plan["lanes"][lane]["scenario"])
    shots = {}
    for action in scenario["actions"]:
        if action["id"].endswith("failsafe"):
            continue
        kind = {"script": "input.script.loaded", "screenshot": "screenshot.saved", "stop": "emulation.stop_requested"}.get(action["type"])
        if kind is None:
            check("controller_only_action", False, action)
            continue
        rows = [e for e in events if e["kind"] == kind and (
            e.get("payload", {}).get("path") == action["path"] if action["type"] == "screenshot"
            else e.get("payload", {}).get("action_id") == action["id"])]
        passed = len(rows) == 1
        if passed and action["type"] == "script":
            passed = rows[0]["payload"].get("base_frame", rows[0]["frame"]) + max(e["frame"] for e in action["entries"]) <= max(e["frame"] for e in events)
        if passed and action["type"] == "screenshot":
            passed = Path(action["path"]).is_file()
            shots[action["id"]] = rows[0]["frame"]
        check("action_" + action["id"], passed)
    states = sorted([e for e in events if e["kind"] == "stage_editor.state"], key=lambda e: e["frame"])
    frames = [e["frame"] for e in states]

    def at(name):
        i = bisect_right(frames, shots.get(name, -1)) - 1
        return states[i]["payload"] if i >= 0 else {}

    initial = at("editor-initial")
    check("initial_count", initial.get("item_count") == (3 if lane == "fill" else TOTAL)
          and initial.get("clone_wrapper_live_count") == (0 if lane == "fill" else CLONES), initial.get("item_count"))
    check("exact_package", initial.get("active_package_sha1") == plan["package_sha1"]
          and initial.get("active_stage_id_hash") == int(plan["stage_id_hash"], 16))
    # State events are emitted on change. Include the state already in effect
    # at the first screenshot, even when the rest of the inspection is idle.
    first_state = max(0, bisect_right(frames, shots.get("editor-initial", -1)) - 1)
    relevant = [e["payload"] for e in states[first_state:]]
    check("no_entry_or_palette_failure", bool(relevant) and all(
        s.get("entry_failure") == 0 and s.get("palette_load_failure_count") == 0 and s.get("state") != 6 for s in relevant))
    check("never_over_budget", bool(relevant) and all(s.get("item_count", 999) <= TOTAL
          and s.get("clone_wrapper_live_count", 999) <= CLONES for s in relevant))
    if lane == "fill":
        full, refused, saved = at("full-33"), at("capacity-refused"), at("saved-playing")
        for name, state in (("full", full), ("refused", refused), ("saved", saved)):
            check(name + "_33_and_30", state.get("item_count") == TOTAL and state.get("clone_wrapper_live_count") == CLONES)
        errors = [s["payload"] for s in states if shots.get("full-33", 0) < s["frame"] <= shots.get("capacity-refused", -1)]
        check("explicit_capacity_refusal", any(s.get("model_error") == 4 for s in errors))
        check("refusal_transaction_unchanged", full.get("model_revision") is not None
              and full.get("model_revision") == refused.get("model_revision")
              and full.get("clone_wrapper_create_count") == refused.get("clone_wrapper_create_count"))
        check("saved_and_resumed", saved.get("state") == 5 and saved.get("last_action") == 8
              and saved.get("card_result") == 0 and saved.get("pause_owned") == 0)
        start, end = shots.get("saved-playing", 10**12), shots.get("saved-playing-later", -1)
    else:
        restored = at("cold-editor-33")
        check("cold_restored_30", restored.get("normal_overrides_applied") == 1
              and restored.get("loaded_record_count", 0) >= CLONES
              and restored.get("item_count") == TOTAL and restored.get("clone_wrapper_live_count") == CLONES)
        start, end = shots.get("cold-playing-180", 10**12), shots.get("cold-playing-300", -1)
    runtime = [e["payload"] for e in events if e["kind"] == "meta_stage.runtime" and start <= e["frame"] <= end]
    check("full_palette_and_live_clones", bool(runtime) and all(
        p.get("active") and p.get("collision_installed") and p.get("active_clone_count") == CLONES
        and p.get("component_count") == plan["component_count"] and p.get("clone_capacity", 0) >= CLONES for p in runtime))
    ticks = [p.get("motion_frame", -1) for p in runtime]
    check("motion_clock_resumed", len(ticks) >= 2 and max(ticks) - min(ticks) >= 60,
          {"samples": len(ticks), "first": ticks[0] if ticks else None, "last": ticks[-1] if ticks else None})
    movers = [(e["payload"].get("visual_transform") or {}).get("world_origin") for e in events
        if e["kind"] == "meta_stage.platform" and e["payload"].get("component_index") == 1
        and start <= e["frame"] <= end]
    positions = [(p["x"], p["y"]) for p in movers if p and all(isinstance(p.get(k), (int, float)) and math.isfinite(p[k]) for k in ("x", "y"))]
    check("moving_art_resumed", len(positions) >= 2 and any(math.dist(positions[0], p) > 1 for p in positions[1:]))
    heap_rows = [e["payload"] for e in events if e["kind"] == "hsd_heap.state" and start <= e["frame"] <= end]
    active_heaps = [h for p in heap_rows for h in p.get("heaps", []) if h.get("active")]
    check("heap_accounting_intact", bool(active_heaps) and all(h.get("accounting_complete")
        and h.get("accounting_matches_size") and not h.get("free", {}).get("corrupt_or_unreadable")
        and not h.get("allocated", {}).get("corrupt_or_unreadable") for h in active_heaps))
    visuals = [g for e in events if e["kind"] == "meta_stage.visual_state" and start <= e["frame"] <= end
               for g in e["payload"].get("stage_gobjs", []) if g.get("map_id") == plan["moving_map_id"]]
    visual_evidence = {"sample_count": len(visuals), "max_visible_pobjs": max((g.get("visible_pobj_count", 0) for g in visuals), default=None),
        "node_limit": 128, "note": "Map traversal caps128 nodes; counts are lower bounds, not proof of all30 clone meshes."}
    if visuals:
        check("sampled_mover_meshes_present", all(g.get("visible_pobj_count", 0) >= 11
              and g.get("nonfinite_world_node_count", 0) == 0 for g in visuals), visual_evidence)
    return checks, visual_evidence


def verify_cards(plan, saved, reloaded):
    checks = [{"name": "cold_card_byte_preservation", "passed": saved == reloaded,
               "sha1": hashlib.sha1(saved).hexdigest()}]
    parsed = card.parse_editor_file(card.extract_editor_file(saved).data)
    stages = [s for s in parsed["stages"] if s["stage_id_hash"] == plan["stage_id_hash"]]
    records = stages[0]["records"] if len(stages) == 1 else []
    clones = [r for r in records if r.get("prototype_component_id_hash") not in (None, "00000000")]
    checks.append({"name": "card_has_exact30_smashville_clones", "passed": len(clones) == CLONES
        and len({r["component_id_hash"] for r in clones}) == CLONES
        and len({r["duplicate_ordinal"] for r in clones}) == CLONES
        and all(r["prototype_component_id_hash"] == plan["source_component_hash"]
            and r["prototype_stage_id_hash"] == plan["stage_id_hash"]
            and not r["boolean_values"].get("hidden") and not r["boolean_values"].get("deleted")
            and r["base"]["package_sha1"] == plan["package_sha1"] for r in clones)})
    return checks


def verify(args):
    plan = read(args.plan)
    checks, visuals, results = [], {}, {}
    for lane, path in (("fill", args.fill_result), ("reload", args.reload_result)):
        result = read(path)
        results[lane] = result
        events_path = Path(result.get("events_archive_path") or result["events_path"])
        events = [json.loads(line) for line in events_path.read_text().splitlines() if line]
        lane_checks, visuals[lane] = verify_lane(plan, lane, result, events)
        checks.extend(lane_checks)
    checks.append({"name": "distinct_processes", "passed": all(r.get("dolphin_process", {}).get("pid") for r in results.values())
                   and results["fill"]["dolphin_process"]["pid"] != results["reload"]["dolphin_process"]["pid"]})
    checks.extend(verify_cards(plan, args.saved_card.read_bytes(), args.reload_card.read_bytes()))
    report = {"schema": "melee.editor_pressure_runtime/v1", "passed": all(c["passed"] for c in checks),
              "checks": checks, "sampled_visuals": visuals,
              "limitation": "Telemetry and card evidence do not replace manual screenshot inspection. No claim that all lazy palette assets are simultaneously resident."}
    write(args.output, report)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    for name in ("build-summary", "package-manifest", "bundle", "output"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--stage", default="moving_platforms__battlefield")
    p.add_argument("--select-frames", type=int, default=9)
    v = sub.add_parser("verify")
    for name in ("plan", "fill-result", "reload-result", "saved-card", "reload-card", "output"):
        v.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    return prepare(args) if args.command == "prepare" else verify(args)


if __name__ == "__main__":
    raise SystemExit(main())
