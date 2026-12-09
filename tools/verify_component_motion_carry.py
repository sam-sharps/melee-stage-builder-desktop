#!/usr/bin/env -S uv run python
"""Verify bounded moving-component routes and repeatable grounded fighter carry.

Configuration supplies authored route points and an explicit world_scale
(Battlefield uses 0.8; Final Destination uses 1.0). Only a constant contact offset and one fixed
0..3-frame sampling lag are fitted; route size, speed and drift are never fitted.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
from statistics import median


def route_position(spec, frame):
    points = [(float(p["x"]), float(p["y"])) for p in spec["points"]]
    period = int(spec["period"])
    phase = int(spec.get("phase", 0))
    scaled = ((frame + phase) % period) / period
    if spec["type"] == "linear":
        a, b = points
        alpha = scaled * 2 if scaled <= 0.5 else (1 - scaled) * 2
    else:
        scaled *= len(points)
        index = int(scaled)
        a, b, alpha = points[index], points[(index + 1) % len(points)], scaled - index
    scale = float(spec["world_scale"])
    return tuple((a[i] + (b[i] - a[i]) * alpha) * scale for i in (0, 1))


def _point(payload):
    point = payload.get("position", {})
    values = point.get("x"), point.get("y")
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values):
        return None
    return values


def _motion_tick_at(runtime, frames, frame, tolerance):
    """Align clocks using timestamps only; never select a clock by fighter fit.

    Capture frames and guest motion ticks can advance at different rates. A
    missing runtime event between two nearby observations must not invent one
    tick per capture frame. Interpolate their measured clock difference; retain
    bounded nearest-sample extrapolation when no nearby bracket is available.
    """
    index = bisect_left(frames, frame)
    candidates = runtime[max(0, index - 1):index + 1]
    nearest = min(candidates, key=lambda e: abs(e["frame"] - frame)) if candidates else None
    if nearest is None or abs(frame - nearest["frame"]) > tolerance:
        return None
    tick = nearest["payload"].get("motion_frame")
    if not isinstance(tick, int):
        return None
    gap = frame - nearest["frame"]
    aligned = tick + gap
    correction = None
    if gap and 0 < index < len(runtime):
        before, after = runtime[index - 1], runtime[index]
        elapsed = after["frame"] - before["frame"]
        first, last = before["payload"].get("motion_frame"), after["payload"].get("motion_frame")
        if (0 < elapsed <= 2 * tolerance and isinstance(first, int)
                and isinstance(last, int) and last >= first):
            aligned = first + (last - first) * (frame - before["frame"]) / elapsed
            if aligned != tick + gap:
                correction = {"frame": frame, "before_frame": before["frame"], "before_tick": first,
                              "after_frame": after["frame"], "after_tick": last,
                              "interpolated_tick": aligned, "unit_rate_tick": tick + gap,
                              "observed_tick_bounds": [first, last],
                              "uncertainty_note": "Fractional clock is a linear estimate between these measured ticks, not an observed guest tick."}
    return aligned, abs(gap), correction


def verify_events(events, specs, *, min_cycles=2, carry_tolerance=0.5,
                  repeat_tolerance=0.1, clock_tolerance_frames=15):
    reports = []
    for spec in specs:
        period = int(spec["period"])
        points = spec["points"]
        if (period < 2 or spec["type"] not in {"linear", "path"}
                or (spec["type"] == "linear" and len(points) != 2)
                or not 2 <= len(points) <= 4 or spec["world_scale"] <= 0
                or not math.isfinite(float(spec["world_scale"]))):
            raise ValueError("invalid route specification")
        if not all(math.isfinite(float(p[k])) for p in points for k in ("x", "y")):
            raise ValueError("route points must be finite")
        port, component = int(spec["port"]), int(spec["component_index"])
        failures = []
        runtime = sorted([e for e in events if e.get("kind") == "meta_stage.runtime"
                          and e.get("payload", {}).get("active") is True
                          and e["payload"].get("collision_installed") is True
                          and e["payload"].get("selected_stage_index") == spec.get("stage_index", 0)],
                         key=lambda e: e["frame"])
        runtime_frames = [e["frame"] for e in runtime]
        teleports = [e["frame"] for e in events if e.get("kind") == "fighter.teleported"
                     and e.get("payload", {}).get("port") == port]
        start = int(spec.get("start_frame", max(teleports, default=0)))
        if spec.get("after_teleport", True) and not teleports and "start_frame" not in spec:
            failures.append("no teleport or explicit analysis start identifies the contact epoch")
        contacts, player_rows, missing_clock, clock_corrections = [], [], 0, []
        for event in events:
            payload = event.get("payload", {})
            if event.get("kind") != "player.state" or payload.get("port") != port or event["frame"] < start:
                continue
            player_rows.append(event)
            if payload.get("ground_or_air_key") != "ground" or payload.get("floor_component_index") != component:
                continue
            position = _point(payload)
            if position is None:
                failures.append("contact row has a non-finite or missing position")
                continue
            clock = _motion_tick_at(runtime, runtime_frames, event["frame"], clock_tolerance_frames)
            if clock is None:
                missing_clock += 1
                continue
            tick, gap, correction = clock
            if correction is not None:
                clock_corrections.append(correction)
            contacts.append({"frame": event["frame"], "tick": tick,
                             "position": position, "clock_gap": gap,
                             "floor_index": payload.get("floor_index")})
        contacts.sort(key=lambda row: row["frame"])
        report = {"component_id": spec.get("component_id"), "component_index": component,
                  "port": port, "world_scale": spec["world_scale"], "period": period,
                  "contact_rows": len(contacts), "analysis_start_frame": start,
                  "carry_tolerance": carry_tolerance, "repeat_tolerance": repeat_tolerance,
                  "clock_alignment": "measured-bracket interpolation; bounded unit-rate extrapolation only without a nearby bracket",
                  "nonunit_clock_interpolations": clock_corrections}
        if missing_clock:
            failures.append(f"{missing_clock} contact rows lack a nearby runtime motion clock")
        if len(contacts) < 8:
            failures.append("fewer than eight grounded contact samples")
        if contacts:
            span = contacts[-1]["tick"] - contacts[0]["tick"]
            steps = [b["tick"] - a["tick"] for a, b in zip(contacts, contacts[1:])]
            if any(step <= 0 for step in steps):
                failures.append("motion clock reset or repeated across contact samples")
            if span < period * min_cycles:
                failures.append(f"contact spans {span / period:.2f} cycles; need {min_cycles}")
            settled = [e for e in player_rows if e["frame"] >= contacts[0]["frame"]]
            ratio = len(contacts) / max(1, len(settled))
            if ratio < 0.95 or max(steps, default=0) > 45:
                failures.append("grounded carry is interrupted or undersampled")
            fits = []
            for lag in range(4):
                residuals = [tuple(row["position"][i] - route_position(spec, row["tick"] - lag)[i]
                                   for i in (0, 1)) for row in contacts]
                offset = tuple(median(row[i] for row in residuals) for i in (0, 1))
                error = max(math.dist(row, offset) for row in residuals)
                fits.append((error, lag, offset))
            error, lag, offset = min(fits)
            if error > carry_tolerance:
                failures.append(f"carry departs from the authored route by {error:.4f} world units")
            if abs(offset[0]) > float(spec["half_width_world"]) + carry_tolerance or abs(offset[1]) > 2:
                failures.append("constant contact offset lies outside the platform surface")
            corrected = [tuple(row["position"][i] - offset[i] for i in (0, 1)) for row in contacts]
            corners = [(p["x"] * spec["world_scale"], p["y"] * spec["world_scale"]) for p in points]
            low = tuple(min(p[i] for p in corners) for i in (0, 1))
            high = tuple(max(p[i] for p in corners) for i in (0, 1))
            if any(not low[i] - carry_tolerance <= point[i] <= high[i] + carry_tolerance
                   for point in corrected for i in (0, 1)):
                failures.append("observed carry escapes the authored endpoint bounds")
            segments = len(corners) if spec["type"] == "path" else 2
            speed = max(math.dist(a, b) for a, b in zip(corners, corners[1:] + corners[:1])) * segments / period
            endpoint_tolerance = speed * max(steps, default=0) / 2 + carry_tolerance
            endpoint_errors = [min(math.dist(point, corner) for point in corrected) for corner in corners]
            if any(distance > endpoint_tolerance for distance in endpoint_errors):
                failures.append("samples do not cover every route endpoint within the sampling tolerance")
            phase_groups = defaultdict(list)
            for row in contacts:
                phase_groups[(row["tick"] - lag + spec.get("phase", 0)) % period].append(row)
            repeat_errors = [math.dist(rows[0]["position"], row["position"])
                             for rows in phase_groups.values() for row in rows[1:]]
            if len(repeat_errors) < 4:
                failures.append("fewer than four same-phase observations across repeated cycles")
            if max(repeat_errors, default=0) > repeat_tolerance:
                failures.append("same-phase positions drift between repeated cycles")
            wraps = ((contacts[-1]["tick"] - lag + spec.get("phase", 0)) // period
                     - (contacts[0]["tick"] - lag + spec.get("phase", 0)) // period)
            reversals = None
            if spec["type"] == "linear":
                direction = tuple(corners[1][i] - corners[0][i] for i in (0, 1))
                signs = []
                for a, b in zip(corrected, corrected[1:]):
                    delta = sum((b[i] - a[i]) * direction[i] for i in (0, 1))
                    if abs(delta) > 0.01 and (not signs or (delta > 0) != signs[-1]):
                        signs.append(delta > 0)
                reversals = max(0, len(signs) - 1)
                if reversals < min_cycles * 2 - 1:
                    failures.append("observed motion does not repeatedly reverse at both endpoints")
            report.update(contact_span_frames=span, cycles_observed=span / period,
                          grounded_fraction=ratio, fixed_sampling_lag_frames=lag,
                          contact_offset_world={"x": offset[0], "y": offset[1]},
                          max_carry_error=error, max_clock_gap_frames=max(r["clock_gap"] for r in contacts),
                          endpoint_errors=endpoint_errors, endpoint_sampling_tolerance=endpoint_tolerance,
                          observed_span={"x": max(p[0] for p in corrected) - min(p[0] for p in corrected),
                                         "y": max(p[1] for p in corrected) - min(p[1] for p in corrected)},
                          expected_span={"x": high[0] - low[0], "y": high[1] - low[1]},
                          repeat_pairs=len(repeat_errors), max_cycle_drift=max(repeat_errors, default=0),
                          loop_wraps=wraps, reversals=reversals,
                          runtime_floor_indices=sorted({r["floor_index"] for r in contacts}))
        # The platform event's line_id/center can refer to a stale native line.
        # Its sampled JObj world origin is independently authoritative for the
        # visual wrapper; never use that misleading line center as carry proof.
        visual_errors = []
        for event in events:
            payload = event.get("payload", {})
            if (event.get("kind") != "meta_stage.platform" or event["frame"] < start
                    or payload.get("component_index") != component
                    or payload.get("selected_stage_index") != spec.get("stage_index", 0)):
                continue
            visual = payload.get("visual_transform") or {}
            origin, tick = visual.get("world_origin"), visual.get("motion_frame")
            if not isinstance(origin, dict) or not isinstance(tick, int):
                continue
            position = _point({"position": origin})
            if position is not None:
                visual_errors.append(math.dist(position, route_position(spec, tick)))
        if not visual_errors:
            failures.append("no sampled visual world origins accompany the carry proof")
        elif max(visual_errors) > 0.05:
            failures.append("visual wrapper origin departs from the authored route")
        report.update(visual_rows=len(visual_errors), max_visual_route_error=max(visual_errors, default=None),
                      ok=not failures, failures=failures)
        reports.append(report)
    return {"schema": "melee.component_motion_carry/v1", "ok": bool(reports) and all(r["ok"] for r in reports),
            "components": reports,
            "limitation": "Telemetry proves bounded routes and grounded carry; screenshots must separately prove visible mesh support."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    event_bytes, config_bytes = args.events.read_bytes(), args.config.read_bytes()
    events = [json.loads(line) for line in event_bytes.splitlines() if line.strip()]
    report = verify_events(events, json.loads(config_bytes)["components"])
    report["events"] = str(args.events.resolve())
    report["events_sha1"] = hashlib.sha1(event_bytes).hexdigest()
    report["config"] = str(args.config.resolve())
    report["config_sha1"] = hashlib.sha1(config_bytes).hexdigest()
    text = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    print(text, end="")
    raise SystemExit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
