"""Behavioral checks for cold stage startup evidence, independent of Dolphin I/O.

VI frame counters continue advancing when a guest game or its render loop is
stuck. These checks deliberately require native progress and a measured response
to an input sent after the entrance sequence.
"""

from __future__ import annotations

import math
from typing import Any


def native_progress(before: dict, after: dict, *, minimum: int = 120) -> dict:
    """Compare same-match gm_80479D58 update and render submission counters.

    +4 counts completed guest render loops/XFB submissions, not host GPU fences
    or physical display presentation. Use fresh screenshots as separate proof.
    """
    deltas = {
        name: int(after[name]) - int(before[name])
        for name in ("vi_frame", "updates", "render_submissions")
    }
    failures = []
    if before["stage_slot"] != after["stage_slot"]:
        failures.append("Snapshots are not from the same selected stage.")
    if deltas["vi_frame"] <= 0:
        failures.append("Snapshots are not ordered in emulator time.")
    for name in ("updates", "render_submissions"):
        if deltas[name] < minimum:
            failures.append(f"Native {name} advanced {deltas[name]}; require {minimum}.")
    return {"ok": not failures, "failures": failures, "deltas": deltas,
            "before": before, "after": after, "minimum": minimum}


def fighter_input_response(
    samples: list[dict[str, Any]], *, input_frame: int, release_frame: int,
    port: int = 1, direction: int = 1, minimum_distance: float = 1.0,
    sample_gap: int = 30, settle_frames: int = 60,
    entrance_states: tuple[int, ...] = (322, 323, 324),
    movement_states: tuple[int, ...] = (15, 16, 17, 20, 21, 22, 23),
) -> dict:
    """Check entrance -> grounded Wait -> commanded movement -> ground contact.

    Samples are ordinary player.state telemetry events from one match. A stale
    position elsewhere in the match, another port, or a changed fighter object
    cannot stand in for a fresh response to the commanded stick direction.
    """
    if direction not in (-1, 1) or release_frame <= input_frame:
        raise ValueError("A directional input interval is required")
    rows = sorted((e for e in samples if e["payload"].get("port") == port),
                  key=lambda e: e["frame"])
    failures = []
    entrance = next((e for e in rows if e["frame"] < input_frame
                     and e["payload"].get("action_state") in entrance_states), None)
    waiting = next((e for e in rows if entrance is not None
                    and entrance["frame"] < e["frame"] < input_frame
                    and e["payload"].get("action_state") == 14
                    and e["payload"].get("ground_or_air_key") == "ground"), None)
    if entrance is None or waiting is None:
        failures.append("Did not observe the entrance sequence followed by grounded Wait.")
    before_rows = [e for e in rows if input_frame - sample_gap <= e["frame"] < input_frame]
    after_rows = [e for e in rows if input_frame < e["frame"] <= release_frame + sample_gap]
    baseline = before_rows[-1] if before_rows else None
    if baseline is None:
        failures.append("No fresh fighter sample before the input.")
    if not after_rows:
        failures.append("No fresh fighter sample during or just after the input.")
    peak = None
    if baseline is not None and after_rows:
        ptr = baseline["payload"].get("fighter_data_ptr")
        stable = [e for e in after_rows if ptr is not None
                  and e["payload"].get("fighter_data_ptr") == ptr]
        if not any(e["payload"].get("action_state") in movement_states for e in stable):
            failures.append("Fighter did not enter a walking or running action after the input.")
        start_x = float(baseline["payload"]["position"]["x"])
        moves = [(direction * (float(e["payload"]["position"]["x"]) - start_x), e)
                 for e in stable]
        moves = [(distance, e) for distance, e in moves if math.isfinite(distance)]
        if moves:
            distance, event = max(moves, key=lambda item: item[0])
            peak = {"distance": distance, "frame": event["frame"],
                    "action_state": event["payload"].get("action_state")}
        if peak is None or peak["distance"] < minimum_distance:
            failures.append("Fighter did not move in the commanded direction.")
    recovered = next((e for e in rows if release_frame <= e["frame"] <= release_frame + settle_frames
                      and baseline is not None
                      and e["payload"].get("fighter_data_ptr") == baseline["payload"].get("fighter_data_ptr")
                      and e["payload"].get("ground_or_air_key") == "ground"
                      and e["payload"].get("floor_index", -1) >= 0), None)
    if recovered is None:
        failures.append("No valid ground contact after releasing the input.")
    return {"ok": not failures, "failures": failures, "port": port,
            "input_frame": input_frame, "release_frame": release_frame,
            "entrance_frame": entrance["frame"] if entrance else None,
            "wait_frame": waiting["frame"] if waiting else None,
            "baseline_frame": baseline["frame"] if baseline else None,
            "response": peak, "ground_contact_frame": recovered["frame"] if recovered else None}
