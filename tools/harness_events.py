"""Shared parsing and selection helpers for Dolphin JSONL telemetry."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class EventRow:
    line_number: int
    event: dict[str, Any]


@dataclass(frozen=True)
class EventLog:
    rows: list[EventRow]
    failures: list[str]

    @property
    def events(self) -> list[dict[str, Any]]:
        return [row.event for row in self.rows]


def load_event_log(path: Path) -> EventLog:
    rows: list[EventRow] = []
    failures: list[str] = []
    if not path.is_file():
        return EventLog(rows=rows, failures=failures)

    for line_number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            failures.append(f"invalid JSONL event at line {line_number}: {exc.msg}")
            continue
        if not isinstance(value, dict):
            failures.append(f"JSONL event at line {line_number} is not an object")
            continue
        rows.append(EventRow(line_number=line_number, event=value))
    return EventLog(rows=rows, failures=failures)


def event_frame(event: Mapping[str, Any]) -> int | None:
    frame = event.get("frame")
    if isinstance(frame, bool) or not isinstance(frame, int):
        return None
    return frame


def payloads_for_kind(
    events: Iterable[Mapping[str, Any]], kind: str
) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != kind:
            continue
        payload = event.get("payload")
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads
