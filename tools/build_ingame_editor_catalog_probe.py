#!/usr/bin/env -S uv run python
"""Generate controller-only catalog coverage from the exact compiled package.

The companion interaction verifier checks actual hashes, visual presence, load
counts and released payload bytes. Images remain separate visual evidence.
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
NATIVE_AND_MOVING = (
    "battlefield_base", "dream_land_base", "yoshis_story_base",
    "final_destination_base", "fountain_base", "akaneia_village_moving_platform",
)


def catalog_rows(summary: dict[str, Any], assets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use the package's authored-first order, never the asset manifest order."""
    by_id = {asset["prototype_id"]: asset for asset in assets}
    if len(by_id) != len(assets):
        raise ValueError("asset manifest contains duplicate prototype IDs")
    rows, seen = [], set()
    for component in summary["components"]:
        if not component["flags"].get("editor_wrapper"):
            continue
        prototype = component["prototype_id"]
        hash_value = int(str(component["prototype_hash"]), 16)
        identity = (prototype, hash_value)
        if identity in seen:
            continue
        seen.add(identity)
        asset = by_id[prototype]
        if hash_value != int(str(asset["prototype_hash"]), 16):
            raise ValueError(f"package/asset hash mismatch: {prototype}")
        external = bool(component["flags"].get("editor_palette"))
        size = asset["size_bytes"]
        if type(size) is not int or size <= 0:
            raise ValueError(f"invalid payload size: {prototype}")
        rows.append({"index": len(rows), "prototype_id": prototype,
                     "prototype_hash": hash_value, "external": external,
                     "is_base": component.get("editor_category") == "bases",
                     "resident_bytes": (size + 31) & ~31 if external else 0})
    if not rows:
        raise ValueError("package has no editor catalog")
    return rows


def generate(summary: dict[str, Any], assets: list[dict[str, Any]], *,
             iso: str, manifest: str, artifact_dir: str,
             indices: list[int] | None = None,
             place: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    rows = catalog_rows(summary, assets)
    selected = list(range(len(rows))) if indices is None else indices
    if not selected or len(set(selected)) != len(selected) or any(
            type(i) is not int or not 0 <= i < len(rows) for i in selected):
        raise ValueError("indices must be distinct existing catalog entries")
    if place and len(selected) > 8:
        raise ValueError("placement probe is bounded to eight entries / sixteen undo steps")
    template = json.loads((HERE / "scenarios/ingame_editor_prototype_interactions_probe.json").read_text())
    scenario = copy.deepcopy(template)
    scenario["description"] = (
        "Controller-only catalog " + ("preview/place/delete" if place else "preview/cancel") +
        " walk for the exact compiled package. "
        "The only guest write selects the installed SSS slot. Verify the companion "
        "expectations; visual presence telemetry does not replace image inspection."
    )
    scenario["timeout_seconds"] = 300
    scenario["boot"]["iso"] = iso
    scenario["manifest_stage_targets"]["editor_target"]["manifest"] = manifest
    scenario["actions"] = scenario["actions"][:7]
    old_dir = "./.runtime/artifacts/in-game-editor-prototype"
    def relocate(value: Any) -> Any:
        if isinstance(value, str):
            return value.replace(old_dir, artifact_dir)
        if isinstance(value, list):
            return [relocate(v) for v in value]
        if isinstance(value, dict):
            return {k: relocate(v) for k, v in value.items()}
        return value
    scenario = relocate(scenario)
    actions = scenario["actions"]
    authored_count = sum(1 for c in summary["components"]
                         if c["flags"].get("editor_wrapper") and not c["flags"].get("editor_palette"))
    authored_bases = [int(c["id_hash"], 16) for c in summary["components"]
                      if c["flags"].get("editor_wrapper") and not c["flags"].get("editor_palette")
                      and c.get("editor_category") == "bases"]
    active_reference = 0
    baseline = "interaction-tiles.png"
    plan: dict[str, Any] = {"snapshots": {"initial": baseline}, "checks": []}
    previous, previous_index, loads, peak, history = baseline, 0, 0, 0, 0
    stable = {"state": 3, "item_count": authored_count, "selection_count": 0,
              "history_count": 1, "history_position": 0, "clone_wrapper_live_count": 0,
              "catalog_count": len(rows), "catalog_offsets_present": True,
              "palette_offsets_present": True, "palette_load_failure_count": 0}
    def anchor(path: str, delay: int) -> dict[str, Any]:
        return {"kind": "screenshot.saved", "where": {"path": f"{artifact_dir}/{path}"},
                "after_frames": delay}
    def check(label: str, values: dict[str, Any]) -> None:
        plan["checks"].append({"id": label, "kind": "fields", "at": label, "equals": values})
    for index in selected:
        row = rows[index]
        stable["history_count"] = history + 1
        stable["history_position"] = history
        label = f"catalog_preview_{index:03d}"
        preview, cancelled = f"catalog-preview-{index:03d}.png", f"catalog-cancel-{index:03d}.png"
        entries = []
        direction = "D_RIGHT" if index >= previous_index else "D_LEFT"
        distance = abs(index - previous_index)
        for step in range(distance):
            entries.extend(({"frame": step * 8, "buttons": [direction]},
                            {"frame": step * 8 + 2, "buttons": []}))
        entries.extend(({"frame": distance * 8 + 10, "buttons": ["A"]},
                        {"frame": distance * 8 + 12, "buttons": []}))
        actions.append({"id": f"{label}_input", "type": "script", "pad": 1,
                        "at": anchor(previous, 30), "entries": entries})
        actions.append({"id": label, "type": "screenshot",
                        "at": anchor(previous, 30 + distance * 8 + 100),
                        "path": f"{artifact_dir}/{preview}"})
        loads += int(row["external"])
        peak = max(peak, row["resident_bytes"])
        plan["snapshots"][label] = preview
        expected = {**stable, "prototype_mode": 2, "catalog_index": index,
                    "draft_prototype_hash": row["prototype_hash"], "draft_visual_live": 1,
                    "palette_load_count": loads, "palette_resident_bytes": row["resident_bytes"],
                    "palette_peak_resident_bytes": peak}
        if row["external"]:
            expected["palette_last_prototype_hash"] = row["prototype_hash"]
        check(label, expected)
        cancel_anchor = preview
        cancel_entries = [{"frame": 0, "buttons": ["B"]}, {"frame": 2, "buttons": []}]
        if place:
            # First placement positions the cursor at (80,80); later drafts
            # inherit that cursor without accumulating movement.
            moves = 16 if history == 0 else 0
            entries = []
            for step in range(moves):
                entries.extend(({"frame": step * 8, "buttons": ["R", "D_RIGHT", "D_UP"]},
                                {"frame": step * 8 + 2, "buttons": []}))
            entries.extend(({"frame": moves * 8 + 10, "buttons": ["A"]},
                            {"frame": moves * 8 + 12, "buttons": []}))
            placed = f"catalog-placed-{index:03d}.png"
            placed_label = f"catalog_placed_{index:03d}"
            actions.append({"id": f"{placed_label}_input", "type": "script", "pad": 1,
                            "at": anchor(preview, 30), "entries": entries})
            actions.append({"id": placed_label, "type": "screenshot",
                            "at": anchor(preview, 30 + moves * 8 + 100),
                            "path": f"{artifact_dir}/{placed}"})
            plan["snapshots"][placed_label] = placed
            history += 1
            check(placed_label, {**stable, "prototype_mode": 0,
                                 "draft_visual_live": 0, "item_count": authored_count + 1,
                                 "selection_count": 1, "selected_is_clone": 1,
                                 "selected_x": 80, "selected_y": 80, "selected_rotation": 0,
                                 "selected_scale_x": 1, "selected_scale_y": 1,
                                 "clone_wrapper_live_count": 1,
                                 "history_count": history + 1, "history_position": history,
                                 "palette_load_count": loads,
                                 "palette_resident_bytes": row["resident_bytes"]})
            cancel_anchor = placed
            cancel_entries = [{"frame": 0, "buttons": ["Y"]}, {"frame": 2, "buttons": []},
                              {"frame": 16, "buttons": ["R", "A"]}, {"frame": 18, "buttons": []}]
            history += 1
            stable["history_count"] = history + 1
            stable["history_position"] = history
            # This is the last resolved placement context, not a component
            # identity for the authored base. Selecting a non-base clone may
            # resolve the only remaining base even after the clone is deleted.
            if row["is_base"]:
                active_reference = 0
            elif len(authored_bases) == 1:
                active_reference = authored_bases[0]
        label = f"catalog_cancel_{index:03d}"
        actions.append({"id": f"{label}_input", "type": "script", "pad": 1,
                        "at": anchor(cancel_anchor, 30), "entries": cancel_entries})
        actions.append({"id": label, "type": "screenshot", "at": anchor(cancel_anchor, 120),
                        "path": f"{artifact_dir}/{cancelled}"})
        plan["snapshots"][label] = cancelled
        check(label, {**stable, "prototype_mode": 1, "catalog_index": index,
                      "draft_visual_live": 0, "palette_load_count": loads,
                      "palette_resident_bytes": 0, "palette_peak_resident_bytes": peak,
                      **({"active_base_id": active_reference} if place else {})})
        plan["checks"].append({"id": f"{label}_stage_unchanged", "kind": "same",
                               "before": "initial", "after": label, "fields": [
                                   *([] if place else ["active_base_id"]),
                                   "blast_left", "blast_right", "blast_top", "blast_bottom"]})
        previous, previous_index = cancelled, index
    actions.append({"id": "catalog_finish_input", "type": "script", "pad": 1,
                    "at": anchor(previous, 30), "entries": [
                        {"frame": 0, "buttons": ["B"]}, {"frame": 2, "buttons": []},
                        {"frame": 16, "buttons": ["START"]}, {"frame": 18, "buttons": []}]})
    playing = f"{artifact_dir}/catalog-playing.png"
    actions.append({"id": "catalog_playing", "type": "screenshot", "path": playing,
                    "at": {"kind": "stage_editor.state", "where": {
                        "state": 5, "card_result": 0, "card_state": 0,
                        "pause_owned": 0, "hud_live": 0}, "after_frames": 60}})
    plan["snapshots"]["finished"] = "catalog-playing.png"
    check("finished", {"state": 5, "card_result": 0, "pause_owned": 0, "hud_live": 0,
                       "item_count": authored_count, "history_position": history,
                       "clone_wrapper_live_count": 0, "palette_load_count": loads,
                       "palette_load_failure_count": 0, "palette_resident_bytes": 0})
    actions.extend((
        {"id": "catalog_stop", "type": "stop", "at": anchor("catalog-playing.png", 30)},
        {"id": "catalog_fail_safe", "type": "stop", "at": {"frame": 4000 + len(selected) * 700}},
    ))
    plan["catalog_coverage"] = [rows[i] for i in selected]
    return scenario, plan


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--iso", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--native-and-moving", action="store_true",
                        help="preview the five native bases and moving Village platform")
    parser.add_argument("--place", action="store_true",
                        help="place/delete each selected piece; requires --native-and-moving")
    args = parser.parse_args()
    summary, assets = json.loads(args.summary.read_text()), json.loads(args.assets.read_text())
    rows = catalog_rows(summary, assets)
    indices = None
    if args.native_and_moving:
        by_id = {row["prototype_id"]: row["index"] for row in rows}
        indices = [by_id[name] for name in NATIVE_AND_MOVING]
    if args.place and not args.native_and_moving:
        parser.error("--place requires --native-and-moving")
    scenario, plan = generate(summary, assets, iso=args.iso, manifest=args.manifest,
                              artifact_dir=str(args.output_dir), indices=indices, place=args.place)
    from dolphin_agent import validate_scenario
    validate_scenario(scenario)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for name, value in (("catalog-probe.json", scenario), ("catalog-expectations.json", plan)):
        (args.output_dir / name).write_text(json.dumps(value, indent=2) + "\n")
    print(json.dumps({"pieces": len(plan["catalog_coverage"]), "output_dir": str(args.output_dir),
                      "external_loads": sum(row["external"] for row in plan["catalog_coverage"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
