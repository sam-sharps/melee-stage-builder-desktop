#!/usr/bin/env -S uv run python
"""Summarize `stage_select.state` telemetry from `.runtime/control/events.jsonl`.

This is a compact debugging helper for SSS work. It filters the JSONL stream to
`stage_select.state`, applies an optional frame window, and prints selected
payload diffs against the previous stage-select event. Raw latch changes are
called out explicitly so confirm / move pulses are easy to spot.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


DEFAULT_FIELDS = (
    "menu_key",
    "slot_index",
    "slot_kind",
    "stage_key",
    "stage_select_load_id",
    "internal_stage_id",
    "selection_state",
    "transition_state",
    "ready",
    "lockout",
    "confirm",
    "force",
    "start",
    "selection_committed",
    "cursor_x",
    "cursor_y",
    "object_state_0",
    "object_state_1",
    "object_state_2",
    "object_window_hex",
    "move_latch_raw",
    "confirm_latch_raw",
)

LATCH_FIELDS = ("move_latch_raw", "confirm_latch_raw")


@dataclass(frozen=True)
class StageSelectEvent:
    line_number: int
    seq: int | None
    frame: int | None
    payload: dict[str, Any]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Summarize stage_select.state transitions from an events.jsonl file."
        )
    )
    parser.add_argument(
        "events_path",
        nargs="?",
        default=".runtime/control/events.jsonl",
        help="Path to the events.jsonl file. Defaults to ./.runtime/control/events.jsonl.",
    )
    parser.add_argument(
        "--center-frame",
        type=int,
        help="Center the output window around this frame.",
    )
    parser.add_argument(
        "--before",
        type=int,
        default=20,
        help="Frames before --center-frame to include. Default: 20.",
    )
    parser.add_argument(
        "--after",
        type=int,
        default=20,
        help="Frames after --center-frame to include. Default: 20.",
    )
    parser.add_argument(
        "--start-frame",
        type=int,
        help="Inclusive lower frame bound.",
    )
    parser.add_argument(
        "--end-frame",
        type=int,
        help="Inclusive upper frame bound.",
    )
    parser.add_argument(
        "--fields",
        default=",".join(DEFAULT_FIELDS),
        help=(
            "Comma-separated payload fields to diff. Use 'all' to diff every "
            "payload field found in the window."
        ),
    )
    parser.add_argument(
        "--max-events",
        type=int,
        default=0,
        help="Maximum number of windowed stage_select.state events to print. 0 means no limit.",
    )
    return parser.parse_args()


def load_stage_select_events(path: Path) -> list[StageSelectEvent]:
    events: list[StageSelectEvent] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"invalid JSON on line {line_number}: {exc.msg}"
                ) from exc
            if event.get("kind") != "stage_select.state":
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            events.append(
                StageSelectEvent(
                    line_number=line_number,
                    seq=event.get("seq"),
                    frame=event.get("frame"),
                    payload=payload,
                )
            )
    return events


def resolve_frame_window(args: argparse.Namespace) -> tuple[int | None, int | None]:
    start_frame = args.start_frame
    end_frame = args.end_frame
    if args.center_frame is not None:
        centered_start = args.center_frame - args.before
        centered_end = args.center_frame + args.after
        start_frame = centered_start if start_frame is None else max(start_frame, centered_start)
        end_frame = centered_end if end_frame is None else min(end_frame, centered_end)
    if start_frame is not None and end_frame is not None and start_frame > end_frame:
        raise ValueError("start frame is greater than end frame")
    return start_frame, end_frame


def event_in_window(
    event: StageSelectEvent, start_frame: int | None, end_frame: int | None
) -> bool:
    frame = event.frame
    if frame is None:
        return start_frame is None and end_frame is None
    if start_frame is not None and frame < start_frame:
        return False
    if end_frame is not None and frame > end_frame:
        return False
    return True


def collect_fields(
    events: Iterable[StageSelectEvent], requested: str
) -> list[str]:
    if requested.strip().lower() != "all":
        fields = [field.strip() for field in requested.split(",") if field.strip()]
        if not fields:
            raise ValueError("no diff fields selected")
        return fields

    ordered_fields: list[str] = []
    seen: set[str] = set()
    for event in events:
        for key in event.payload:
            if key not in seen:
                seen.add(key)
                ordered_fields.append(key)
    if not ordered_fields:
        raise ValueError("no payload fields available in selected events")
    return ordered_fields


def format_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float):
        return f"{value:.2f}"
    return json.dumps(value, sort_keys=True)


def diff_fields(
    previous: StageSelectEvent | None, current: StageSelectEvent, fields: Iterable[str]
) -> list[str]:
    if previous is None:
        return [f"{field}=<init {format_value(current.payload.get(field))}>" for field in fields]

    diffs: list[str] = []
    for field in fields:
        before = previous.payload.get(field)
        after = current.payload.get(field)
        if before != after:
            diffs.append(f"{field}: {format_value(before)} -> {format_value(after)}")
    return diffs


def summarize_sequence(events: list[StageSelectEvent]) -> str:
    if not events:
        return "(empty)"

    states: list[str] = []
    for event in events:
        state = event.payload.get("selection_state")
        if state is None:
            continue
        if not states or states[-1] != state:
            states.append(str(state))
    return " -> ".join(states) if states else "(none)"


def rising_edge_frames(
    all_events: list[StageSelectEvent],
    window_events: list[StageSelectEvent],
    field: str,
) -> list[int]:
    rises: list[int] = []
    event_index = {id(event): idx for idx, event in enumerate(all_events)}
    for event in window_events:
        index = event_index[id(event)]
        previous_value = None
        if index > 0:
            previous_value = all_events[index - 1].payload.get(field)
        current_value = event.payload.get(field)
        if previous_value == 0 and current_value == 1 and event.frame is not None:
            rises.append(event.frame)
    return rises


def build_header(
    path: Path,
    all_events: list[StageSelectEvent],
    window_events: list[StageSelectEvent],
    fields: list[str],
    start_frame: int | None,
    end_frame: int | None,
) -> list[str]:
    lines = [
        f"events: {path}",
        f"stage_select.state events: total={len(all_events)} window={len(window_events)}",
    ]
    if window_events:
        first = window_events[0].frame
        last = window_events[-1].frame
        lines.append(f"window frames: requested={start_frame}..{end_frame} actual={first}..{last}")
        lines.append(f"selection_state path: {summarize_sequence(window_events)}")
        for field in LATCH_FIELDS:
            rises = rising_edge_frames(all_events, window_events, field)
            rise_text = ", ".join(str(frame) for frame in rises) if rises else "(none)"
            lines.append(f"{field} rises: {rise_text}")
    else:
        lines.append(f"window frames: requested={start_frame}..{end_frame} actual=(empty)")
    lines.append(f"diff fields: {', '.join(fields)}")
    return lines


def main() -> int:
    args = parse_args()
    path = Path(args.events_path).expanduser().resolve()
    if not path.exists():
        print(f"error: file not found: {path}", file=sys.stderr)
        return 1

    try:
        all_events = load_stage_select_events(path)
        start_frame, end_frame = resolve_frame_window(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    selected_events = [
        event for event in all_events if event_in_window(event, start_frame, end_frame)
    ]
    printed_events = selected_events
    if args.max_events > 0:
        printed_events = printed_events[: args.max_events]

    try:
        fields = collect_fields(selected_events or all_events, args.fields)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    header = build_header(path, all_events, selected_events, fields, start_frame, end_frame)
    for line in header:
        print(line)

    if not printed_events:
        return 0

    event_index = {id(event): idx for idx, event in enumerate(all_events)}
    print("")
    for event in printed_events:
        previous = None
        index = event_index[id(event)]
        if index > 0:
            previous = all_events[index - 1]
        summary = (
            f"frame={event.frame} seq={event.seq} line={event.line_number} "
            f"state={event.payload.get('selection_state')} "
            f"slot={event.payload.get('slot_index')} "
            f"stage={event.payload.get('stage_key')} "
            f"ready={format_value(event.payload.get('ready'))}"
        )
        print(summary)

        diffs = diff_fields(previous, event, fields)
        if diffs:
            for diff in diffs:
                print(f"  - {diff}")
        else:
            print("  - no selected-field changes")

        latch_notes = []
        for field in LATCH_FIELDS:
            value = event.payload.get(field)
            if value:
                latch_notes.append(f"{field}={format_value(value)}")
        if latch_notes:
            print(f"  - raw_latches: {', '.join(latch_notes)}")
        print("")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
