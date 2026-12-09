#!/usr/bin/env -S uv run python
"""Prepare native original→Duplicate character proof; preparation never boots Dolphin.

Uses the exact final package manifest to locate the hidden backings. Each run
must have a new disposable runtime, and verification checks the normal catalog,
saved copy identity, package bindings and native character/motion observations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    from tools import dolphin_agent as agent, run_meta_stage_runtime_catalog as catalog
    from tools import stage_actor_probe as actors, verify_neutral_stage_runtime as duplicate
except ImportError:
    import dolphin_agent as agent
    import run_meta_stage_runtime_catalog as catalog
    import stage_actor_probe as actors
    import verify_neutral_stage_runtime as duplicate


DEFAULTS = {
    "dream_land": ("dream_land_whispy", 1, 1, 0),
    "yoshis_story": ("yoshis_story_randall", 0, 0, 0),
    "akaneia_hyrule_castle_64": ("akaneia_hyrule64_tornado", 1, 0, 1),
}
HYRULE_TERRAIN = (
    "akaneia_hyrule64_terrain",
    "akaneia_hyrule64_editable_lower_platform",
    "akaneia_hyrule64_editable_mid_platform",
    "akaneia_hyrule64_editable_top_platform",
    "akaneia_hyrule64_editable_tent_roof",
)
# Randall is the first authored motion in its original-stage template. The
# contract below checks this before these exact source-symbol watches are used.
MOTION_WATCHES = {
    "grCustomMetaRuntimeVisualMotionValid": ("first_motion_valid", "u8"),
    "grCustomMetaRuntimeVisualMotionX": ("first_motion_x", "f32"),
    "grCustomMetaRuntimeVisualMotionY": ("first_motion_y", "f32"),
}


def file_hash(path):
    return hashlib.sha1(Path(path).read_bytes()).hexdigest()


def character_contract(summary, template_id):
    prototype, count, whispy, tornado = DEFAULTS[template_id]
    authored = [c for c in summary["components"]
                if not c.get("flags", {}).get("editor_palette")]
    found = [c for c in authored if c.get("prototype_id") == prototype]
    if len(found) != 1 or not found[0].get("flags", {}).get("visual"):
        raise ValueError(f"{template_id} must contain exactly one visible authored {prototype}")
    component = found[0]
    if not component.get("flags", {}).get("editor_wrapper") or not component.get("visual_wrapper_locator"):
        raise ValueError(f"{prototype} must have an independent editable visual wrapper")
    actual_actors = [c for c in authored if c.get("kind") == "actor"]
    if len(actual_actors) != count:
        raise ValueError(f"{template_id} contains unexpected default actors")
    motion = None
    if template_id == "yoshis_story":
        motions = [m for m in summary["motions"] if m.get("component_index") == component["index"]]
        if (len(motions) != 1 or motions[0].get("index") != 0
                or motions[0].get("type") != "path" or len(motions[0].get("path_points", [])) < 3
                or not component.get("flags", {}).get("collision")):
            raise ValueError("Randall must own visible collision and the first closed-path motion")
        motion = motions[0]
    elif component.get("flags", {}).get("collision"):
        raise ValueError("Stage character must not add a solid collision surface")
    terrain = []
    if template_id == "akaneia_hyrule_castle_64":
        motions = [m for m in summary["motions"] if m.get("component_index") == component["index"]]
        if len(motions) != 1 or motions[0].get("index") != 0 or motions[0].get("type") != "linear":
            raise ValueError("Tornado must own the first two-point linear motion")
        motion = motions[0]
        points = [motion.get(key, {}) for key in ("start", "end")]
        if any(not isinstance(p.get(axis), (int, float)) or not math.isfinite(p[axis])
               for p in points for axis in ("x", "y")) or points[0] == points[1]:
            raise ValueError("Tornado must have two distinct finite route endpoints")
        for prototype_id in HYRULE_TERRAIN:
            pieces = [c for c in authored if c.get("prototype_id") == prototype_id]
            if len(pieces) != 1 or not all(pieces[0].get("flags", {}).get(flag)
                                          for flag in ("collision", "visual", "editor_wrapper")):
                raise ValueError(f"Hyrule must contain one editable {prototype_id}")
            locator = pieces[0].get("visual_wrapper_locator")
            if not locator or any(locator == row["wrapper"] for row in terrain):
                raise ValueError("Hyrule terrain must have five independent visual wrappers")
            terrain.append({"prototype": prototype_id, "component_index": pieces[0]["index"],
                            "wrapper": locator})
        if len(authored) != 6:
            raise ValueError("Hyrule default copy must contain five terrain pieces and its tornado")
    return {"prototype": prototype, "component_index": component["index"],
            "actor_count": count, "whispy_count": whispy, "tornado_count": tornado,
            "motion": motion, "editable_terrain": terrain}


def make_scenario(stage, route, manifest, *, bundle, build_summary, shots):
    entries = catalog.catalog_logical_entries(manifest)
    positions = [i for i, row in enumerate(entries)
                 if row["asset"] == route["duplication_source_slot"]]
    if len(positions) != 1:
        raise ValueError("Duplicate source must have one visible original tile")
    logical = positions[0]
    visible = min(24, len(entries) - logical // 24 * 24)
    scenario = catalog.scenario_for_stage(stage, bundle=bundle, build_summary=build_summary,
        screenshot_dir=shots, timeout_seconds=180, require_player_contact=True,
        visible_count=visible, metadata_visible_count=visible, sss_slot_index=route["slot_index"],
        populate_sss=False, menu_mode="vs", template_route=route,
        catalog_grid=True, logical_index=logical)
    scenario["boot"] = {"fresh_stage_editor_card": True, "visual_keepalive_interval_frames": 60}
    scenario["description"] = (
        "Cold boot to the original stage's native SSS tile; controller-only Duplicate, "
        "check the new copy's Edit action, play it, observe its default character and "
        "terrain contact. No catalog/package/scene/editor injection. Review screenshots.")
    actions = scenario["actions"] = [a for a in scenario["actions"] if a["type"] != "stop"]
    playing = {"kind": "meta_stage.runtime", "where": {
        "active": True, "selected_stage_index": stage["index"], "package_header_valid": True}}
    for frame in (60, 360, 780, 1080, 1500):
        actions.append({"id": f"default-character-{frame}", "type": "screenshot",
            "at": {**playing, "after_frames": frame}, "path": str(shots / f"character-{frame:04d}.png")})
    if route.get("protected_template") == "yoshis_story":
        # The ordinary gameplay camera crops Randall's route beneath the base.
        # Pause the actual newly created copy and use the normal editor camera
        # controls to retain direct cloud pixels without modifying geometry.
        neutral = {"sx": .5, "sy": .5, "cx": .5, "cy": .5}

        def after_shot(name, frames):
            return {"kind": "screenshot.saved", "where": {
                "path": str(shots / f"{name}.png")}, "after_frames": frames}

        previous = "character-1500"
        for name, buttons in (("copy-paused", ["START"]),
                              ("copy-editor", ["Y", "B"]),
                              ("copy-canvas", ["B"]),
                              ("copy-fit", ["X"])):
            actions.append({"id": name + "-input", "type": "script", "pad": 1,
                "at": after_shot(previous, 20), "entries": [
                    {"frame": 0, "buttons": buttons, **neutral},
                    {"frame": 8, "buttons": [], **neutral}]})
            actions.append({"id": name, "type": "screenshot",
                "at": after_shot(previous, 140), "path": str(shots / f"{name}.png")})
            previous = name
        actions.append({"id": "default-character-stop", "type": "stop",
                        "at": after_shot("copy-fit", 60)})
    else:
        actions.append({"id": "default-character-stop", "type": "stop",
                        "at": {**playing, "after_frames": 1560}})
    actions.append({"id": "default-character-failsafe", "type": "stop", "at": {"frame": 9000}})
    agent.validate_scenario(scenario)
    return scenario, catalog.catalog_neutral_copy_insertion(manifest, entries, route["source_logical_id"])


def prepare(args):
    out = args.output.resolve()
    if out.exists():
        raise ValueError("Use a new output directory; prior proof artifacts are preserved")
    summary, manifest = actors.read(args.build_summary), actors.read(args.package_manifest)
    catalog.installed_sss_slot_map(manifest, summary)
    routes = catalog.installed_template_routes(manifest)
    stages = {s["index"]: s for s in summary["stages"]}
    plans = []
    for template_id in args.template or DEFAULTS:
        found = [r for r in routes.values() if r.get("protected_template") == template_id]
        if len(found) != 1:
            raise ValueError(f"Final build must include one protected {template_id} backing")
        route = found[0]
        original = duplicate.duplication_original_from_manifest(manifest, route)
        stage = stages[route["package_index"]]
        compiled = catalog.load_stage_summary(stage)
        if compiled.get("package_sha1") != route["catalog_identity"]["package_sha1"]:
            raise ValueError("Compiled summary does not describe the installed hidden package")
        contract = character_contract(compiled, template_id)
        contract["runtime_motion_scale"] = catalog.runtime_stage_scale(stage)
        lane = out / template_id
        scenario, insertion = make_scenario(stage, route, manifest, bundle=args.bundle.resolve(),
            build_summary=args.build_summary.resolve(), shots=lane / "screenshots")
        plans.append((lane, scenario, {"template_id": template_id, "original": original,
            "template": route, "contract": contract, "expected_copy_index": insertion,
            "iso_sha1": manifest["output_iso_file"]["sha1"],
            "package_manifest": str(args.package_manifest.resolve()),
            "package_manifest_sha1": file_hash(args.package_manifest),
            "build_summary": str(args.build_summary.resolve()),
            "build_summary_sha1": file_hash(args.build_summary),
            "compiled_summary": str(catalog.stage_summary_path(stage)),
            "compiled_summary_sha1": file_hash(catalog.stage_summary_path(stage)),
            "scenario": str(lane / "scenario.json")}))
    for lane, scenario, plan in plans:
        actors.write(lane / "scenario.json", scenario)
        actors.write(lane / "plan.json", plan)
    print(json.dumps({"lanes": [str(p[0]) for p in plans], "starts_dolphin": False}, indent=2))


def verify_character_samples(samples, contract):
    # Native stage creation starts the motion clock before the game scene has
    # finished loading. Actors are cleared and registered again during that
    # transition. Observe the settled gameplay window, matching the first
    # normal stage screenshot, rather than treating construction as gameplay.
    active = [s for s in samples if s.get("stage_active") and s.get("motion_frame", 0) >= 240]
    checks = {"stable_native_samples": len(active) >= 10}
    # Exclude initialization transients, then require the exact defaults across
    # the whole observation; a palette prototype alone cannot satisfy this.
    for field in ("actor_count", "whispy_count", "tornado_count"):
        checks["exact_" + field] = bool(active) and all(s.get(field) == contract[field] for s in active)
    if contract["whispy_count"]:
        checks["whispy_blows_both_directions"] = (
            any(s.get("whispy_wind", 0) > .1 for s in active)
            and any(s.get("whispy_wind", 0) < -.1 for s in active))
    if contract["motion"] is not None:
        positions = {(round(s.get("first_motion_x", 0), 2), round(s.get("first_motion_y", 0), 2))
                     for s in active if s.get("first_motion_valid")}
        ranges = [max((p[axis] for p in positions), default=0) - min((p[axis] for p in positions), default=0)
                  for axis in range(2)]
        if contract["motion"]["type"] == "path":
            checks["randall_live_path_motion"] = len(positions) > 20 and all(extent > 10 for extent in ranges)
        else:
            motion = contract["motion"]
            scale = abs(contract.get("runtime_motion_scale", 1.0))
            expected = [abs(motion["end"][axis] - motion["start"][axis]) * scale
                        for axis in ("x", "y")]
            # Wrapper origins may differ from component centers. Translation
            # ranges still prove the two-point span and reject runaway motion.
            checks["tornado_live_bounded_motion"] = len(positions) > 20 and all(
                (span * .95 <= extent <= span + .5) if span > .5 else extent <= .5
                for extent, span in zip(ranges, expected))
    return checks


def retained_runtime_result(result, samples):
    """Use the retained card directory after the short watcher alias is removed."""
    runtime = samples.resolve().parent
    artifacts = result.get("artifacts_dir")
    if artifacts is None:
        # Incomplete runs retain process diagnostics instead of the normal
        # top-level directories. They must still yield a failed proof report.
        stdout = result.get("dolphin_process", {}).get("stdout_path")
        artifacts = str(Path(stdout).parent) if stdout else ""
    if not artifacts or Path(artifacts).resolve() != runtime / "artifacts":
        raise ValueError("Actor samples must belong to the result's retained runtime")
    retained = runtime / "dolphin-user"
    if not retained.is_dir():
        raise ValueError("Retained Dolphin user directory is missing")
    resolved = result.copy()
    resolved["user_dir"] = str(retained)
    return resolved


def verify(args):
    plan = actors.read(args.plan)
    scenario = actors.read(plan["scenario"])
    result = retained_runtime_result(actors.read(args.result), args.samples)
    proof = duplicate.verify_result(result, scenario, plan["original"], template=plan["template"],
        expected_iso_sha1=plan["iso_sha1"], expected_copy_index=plan["expected_copy_index"])
    summary = actors.read(plan["build_summary"])
    stage = next(s for s in summary["stages"] if s["index"] == plan["template"]["package_index"])
    runtime_scale = catalog.runtime_stage_scale(stage)
    contract = {**plan["contract"], "runtime_motion_scale": runtime_scale}
    samples = [json.loads(line)["state"] for line in args.samples.read_text().splitlines()]
    checks = verify_character_samples(samples, contract)
    checks["manifest_motion_scale"] = ("runtime_motion_scale" not in plan["contract"]
        or plan["contract"]["runtime_motion_scale"] == runtime_scale)
    checks["scenario_assertions"] = bool(result.get("assertions")) and all(
        a.get("ok") is True for a in result.get("assertions", []))
    for key in ("package_manifest", "build_summary", "compiled_summary"):
        checks[key + "_unchanged"] = file_hash(plan[key]) == plan[key + "_sha1"]
    report = {"passed": proof["passed"] and all(checks.values()), "duplication": proof,
              "character_checks": checks, "contract": contract,
              "settled_gameplay_motion_frame_min": 240,
              "retained_user_dir": result["user_dir"],
              "limitations": "Review retained screenshots for appearance and layers; native counters do not prove art."}
    actors.write(args.output, report)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


def run(args):
    if args.runtime.exists():
        raise ValueError("Use a new isolated runtime; never overwrite prior proof")
    actors.WATCHES.update(MOTION_WATCHES)
    return actors.run(args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prep = commands.add_parser("prepare")
    for name in ("build-summary", "package-manifest", "bundle", "output"):
        prep.add_argument("--" + name, type=Path, required=True)
    prep.add_argument("--template", choices=DEFAULTS, action="append")
    prep.set_defaults(func=prepare)
    runner = commands.add_parser("run")
    for name in ("runtime", "scenario", "iso", "offsets", "dolphin"):
        runner.add_argument("--" + name, type=Path, required=True)
    runner.add_argument("--package-summary")
    runner.add_argument("--game-card", type=Path)
    runner.set_defaults(func=run)
    verifier = commands.add_parser("verify")
    for name in ("plan", "result", "samples", "output"):
        verifier.add_argument("--" + name, type=Path, required=True)
    verifier.set_defaults(func=verify)
    args = parser.parse_args()
    raise SystemExit(args.func(args) or 0)


if __name__ == "__main__":
    main()
