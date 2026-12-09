"""Shared interpretation of Dolphin stage render-tree telemetry."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def integer(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def stage_gobjs(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw_gobjs = payload.get("stage_gobjs")
    if not isinstance(raw_gobjs, list):
        return []
    return [gobj for gobj in raw_gobjs if isinstance(gobj, Mapping)]


def visible_pobj_count(gobj: Mapping[str, Any]) -> int:
    return max(integer(gobj.get("visible_pobj_count")) or 0, 0)


def is_fully_nonrendering(gobj: Mapping[str, Any]) -> bool:
    node_count = integer(gobj.get("node_count"))
    return (
        node_count is not None
        and node_count > 0
        and integer(gobj.get("hidden_node_count")) == node_count
        and visible_pobj_count(gobj) == 0
        and integer(gobj.get("gx_link")) == 0xFF
        and gobj.get("render_cb") is None
    )
