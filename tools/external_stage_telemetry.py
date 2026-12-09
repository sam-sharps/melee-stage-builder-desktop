"""Pure helpers for aggregating external-stage runtime telemetry."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


ACTOR_COUNTER_FIELDS = {
    "max_proc_call_count": "actor_proc_call_count",
    "max_sanitize_count": "actor_sanitize_count",
    "max_quarantine_count": "actor_quarantine_count",
    "max_binding_count": "actor_binding_count",
    "max_binding_miss_count": "actor_binding_miss_count",
    "max_binding_release_count": "actor_binding_release_count",
}


def integer(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def unsigned_word(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value & 0xFFFFFFFF
    if not isinstance(value, str):
        return None
    try:
        return int(value, 0) & 0xFFFFFFFF
    except ValueError:
        return None


def max_integer(payloads: Iterable[Mapping[str, Any]], field: str) -> int:
    return max(
        (
            value
            for payload in payloads
            if (value := integer(payload.get(field))) is not None
        ),
        default=0,
    )


def latest_counted_integer(
    payloads: Iterable[Mapping[str, Any]],
    *,
    value_field: str,
    counter_field: str,
    require_non_negative: bool = False,
) -> int | None:
    for payload in reversed(list(payloads)):
        value = integer(payload.get(value_field))
        counter = integer(payload.get(counter_field))
        if value is None or counter is None or counter <= 0:
            continue
        if require_non_negative and value < 0:
            continue
        return value
    return None


def aggregate_word(payloads: Iterable[Mapping[str, Any]], field: str) -> int:
    result = 0
    for payload in payloads:
        value = unsigned_word(payload.get(field))
        if value is not None:
            result |= value
    return result


def row_quarantines_map_id(payload: Mapping[str, Any], map_id: int) -> bool:
    quarantine_count = integer(payload.get("actor_quarantine_count"))
    if (
        isinstance(map_id, bool)
        or not isinstance(map_id, int)
        or map_id < 0
        or map_id >= 64
        or quarantine_count is None
        or quarantine_count <= 0
    ):
        return False

    mask_field = (
        "quarantined_map_mask"
        if map_id < 32
        else "quarantined_map_mask_high"
    )
    mask = unsigned_word(payload.get(mask_field))
    return mask is not None and bool(mask & (1 << (map_id % 32)))


def summarize_actor_guard(
    payloads: Iterable[Mapping[str, Any]],
) -> dict[str, int | None]:
    rows = list(payloads)
    summary: dict[str, int | None] = {
        output_field: max_integer(rows, source_field)
        for output_field, source_field in ACTOR_COUNTER_FIELDS.items()
    }
    summary.update(
        {
            "last_sanitized_map_id": latest_counted_integer(
                rows,
                value_field="last_sanitized_map_id",
                counter_field="actor_sanitize_count",
                require_non_negative=True,
            ),
            "last_quarantined_map_id": latest_counted_integer(
                rows,
                value_field="last_quarantined_map_id",
                counter_field="actor_quarantine_count",
                require_non_negative=True,
            ),
            "quarantined_map_mask": aggregate_word(rows, "quarantined_map_mask"),
            "quarantined_map_mask_high": aggregate_word(
                rows, "quarantined_map_mask_high"
            ),
        }
    )
    return summary
