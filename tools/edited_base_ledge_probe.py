#!/usr/bin/env -S uv run python
"""Generate and audit fighter-only ledge probes after real editor deformations.

The caller owns the exact-build, saved-geometry and isolated-card checks. This
module never authors a deformation or changes collision/fighter action state.
Only the initial airborne position is staged; grabs and getups use game input.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
from pathlib import Path
from typing import Any

FLOOR = 1
KIND_MASK = 15
LEDGE_GRAB = 0x200
ENABLED = 1 << 16
EMPTY = 1 << 7
HIDDEN = 1 << 18
CLIFF_WAIT = 253
CLIFF_CLIMB = {254, 255}
WAIT = 14


def ledge_probes(
    lines: list[dict[str, Any]], *, component_index: int, clone_slot: int = 65535
) -> list[dict[str, Any]]:
    """Find both authored lips and check Melee's connected-floor endpoint gate.

    Runtime lines must include MapLine.lo_flags as ``map_flags`` and the
    secondary adjacency as ``prev1``/``next1``. CollLine.flags alone cannot
    identify a ledge: its bit layout differs from the authored MapLine flags.
    """
    owned = {
        line["index"]: line
        for line in lines
        if line["component_index"] == component_index and line["clone_slot"] == clone_slot
    }
    if not owned:
        raise ValueError("The edited component has no installed collision")
    for line in owned.values():
        if not {"map_flags", "prev", "next", "prev1", "next1"} <= line.keys():
            raise ValueError("Decode MapLine flags and secondary adjacency before probing ledges")
        if not all(math.isfinite(value) for point in line["points"] for value in point):
            raise ValueError("Nonfinite installed collision")
    flagged = [
        line for line in owned.values()
        if line["flags"] & KIND_MASK == FLOOR and line["map_flags"] & LEDGE_GRAB
        and line["flags"] & ENABLED and not line["flags"] & (EMPTY | HIDDEN)
    ]
    if not flagged:
        raise ValueError("The edited component has no enabled floor ledge flags")
    probes = []
    for side, endpoint, direction in (("left", 0, "prev1"), ("right", 1, "next1")):
        choose = min if side == "left" else max
        lip = choose(flagged, key=lambda line: line["points"][endpoint][0])
        current = lip
        visited = set()
        while True:
            if current["index"] in visited:
                raise ValueError("Cyclic floor adjacency at the edited ledge")
            visited.add(current["index"])
            adjacent = owned.get(current[direction])
            # mpLineGetPrev/NextCheckInline uses the secondary contact only
            # while it is enabled, visible and within two units. Otherwise it
            # falls back to primary authored adjacency (the normal shape path).
            if (adjacent is None or not adjacent["flags"] & ENABLED
                    or adjacent["flags"] & HIDDEN
                    or math.dist(current["points"][endpoint], adjacent["points"][1 - endpoint]) >= 2):
                adjacent = owned.get(current[direction[:-1]])
            if adjacent is None or adjacent["flags"] & KIND_MASK != FLOOR:
                break
            current = adjacent
        point, chain_end = lip["points"][endpoint], current["points"][endpoint]
        gap = point[0] - chain_end[0] if side == "left" else chain_end[0] - point[0]
        if gap >= 5.0:
            raise ValueError(f"{side} ledge loses Melee's endpoint gate: floor extends {gap:.3f} units past the lip")
        probes.append({
            "side": side, "line_id": lip["index"], "ledge": list(point),
            "chain_endpoint": list(chain_end), "chain_gap": gap,
            "component_index": component_index, "clone_slot": clone_slot,
            "teleport": [point[0] + (-5.5 if side == "left" else 5.5), point[1] - 10.0],
            "inward_sx": 1.0 if side == "left" else 0.0,
        })
    if probes[0]["ledge"][0] >= probes[1]["ledge"][0]:
        raise ValueError("Need distinct left and right ledges")
    return probes


def probe_actions(
    probes: list[dict[str, Any]], *, start_at: dict[str, Any],
    output_dir: Path, prefix: str = "edited-base",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Append to an ordinary-input edit/reload scenario after returning to play."""
    actions: list[dict[str, Any]] = []
    plan = {"schema": "melee.edited_base_ledge_probe/v1", "probes": []}
    trigger = dict(start_at)
    for probe in probes:
        name = f"{prefix}-{probe['side']}"
        teleport_id = name + "-position"
        hold = output_dir / (name + "-hang.png")
        recovered = output_dir / (name + "-recovered.png")
        entry = {**probe, "teleport_id": teleport_id, "hang_image": str(hold),
                 "recovered_image": str(recovered)}
        plan["probes"].append(entry)
        actions.append({
            "id": name + "-controls", "type": "input", "pad": 1, "at": trigger,
            "entries": [
                {"frame": 0, "buttons": [], "sx": probe["inward_sx"], "sy": 0.5},
                # The stick must first become neutral before Melee permits a
                # subsequent inward input to initiate the ordinary getup.
                # Up would instead tap-jump and can land on a side platform.
                {"frame": 160, "sx": 0.5, "sy": 0.5},
                {"frame": 210, "sx": probe["inward_sx"], "sy": 0.5},
                {"frame": 218, "sx": 0.5, "sy": 0.5},
            ],
        })
        actions.append({
            "id": teleport_id, "type": "fighter_teleport", "port": 1,
            "at": {**trigger, "after_frames": trigger.get("after_frames", 0) + 20},
            "x": probe["teleport"][0], "y": probe["teleport"][1],
            "clear_velocity": True, "set_air": True,
        })
        for suffix, image, delay in (("hang", hold, 130), ("recovered", recovered, 320)):
            actions.append({
                "id": name + "-" + suffix, "type": "screenshot", "path": str(image),
                "at": {"kind": "fighter.teleported", "where": {"action_id": teleport_id},
                       "after_frames": delay},
            })
        trigger = {"kind": "screenshot.saved", "where": {"path": str(recovered)}, "after_frames": 60}
    return actions, plan


def _sustained(rows: list[dict[str, Any]], predicate: Any) -> bool:
    start = previous = None
    for event in sorted(rows, key=lambda row: row["frame"]):
        frame = event["frame"]
        if not predicate(event["payload"]):
            start = previous = None
            continue
        if start is None or frame - previous > 75:
            start = frame
        previous = frame
        if frame - start >= 30:
            return True
    return False


def audit_events(plan: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    """Require sustained ledge waiting, then grounded recovery on this base."""
    checks: dict[str, bool] = {"both_sides": {p["side"] for p in plan["probes"]} == {"left", "right"}}
    details = []
    for probe in plan["probes"]:
        name = probe["teleport_id"]
        placed = [event for event in events if event.get("kind") == "fighter.teleported"
                  and event.get("payload", {}).get("action_id") == name]
        checks[name + "_one_placement"] = len(placed) == 1
        if len(placed) != 1:
            continue
        frame = placed[0]["frame"]
        rows = [event for event in events if event.get("kind") == "player.state"
                and event.get("payload", {}).get("port") == 1
                and frame + 25 <= event["frame"] <= frame + 340]
        hang = [event for event in rows if event["frame"] <= frame + 150]
        recovery = [event for event in rows if event["frame"] >= frame + 240]
        x, y = probe["ledge"]
        def hanging(payload: dict[str, Any]) -> bool:
            position = payload.get("position", {})
            return (payload.get("action_state") == CLIFF_WAIT
                    and payload.get("ground_or_air_key") == "air"
                    and abs(position.get("x", math.inf) - x) < 20
                    and y - 35 < position.get("y", math.inf) < y + 2)
        def grounded(payload: dict[str, Any]) -> bool:
            clone = payload.get("floor_clone_slot")
            # Telemetry exposes the native NO_INDEX sentinel as JSON null.
            same_owner = clone == (None if probe["clone_slot"] == 65535 else probe["clone_slot"])
            return (payload.get("action_state") == WAIT
                    and payload.get("ground_or_air_key") == "ground"
                    and payload.get("floor_component_index") == probe["component_index"]
                    and same_owner)
        checks[name + "_sustained_cliff_wait"] = _sustained(hang, hanging)
        checks[name + "_ordinary_getup"] = any(
            frame + 180 <= event["frame"] <= frame + 250
            and event["payload"].get("action_state") in CLIFF_CLIMB for event in rows)
        checks[name + "_sustained_grounded_recovery"] = _sustained(recovery, grounded)
        for label in ("hang_image", "recovered_image"):
            checks[name + "_" + label + "_saved"] = any(
                event.get("kind") == "screenshot.saved"
                and event.get("payload", {}).get("path") == probe[label] for event in events)
        details.append({"side": probe["side"], "teleport_frame": frame,
                        "hang_samples": len(hang), "recovery_samples": len(recovery)})
    return {"ok": all(checks.values()), "checks": checks, "details": details,
            "scope": "Actual grab and ordinary ledge getup after fighter-only placement; visual review and exact-build/geometry checks remain separate."}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--events", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    opener = gzip.open if args.events.suffix == ".gz" else open
    with opener(args.events, "rt") as stream:
        events = [json.loads(line) for line in stream if line.strip()]
    report = audit_events(json.loads(args.plan.read_text()), events)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
