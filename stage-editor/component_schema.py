#!/usr/bin/env -S uv run python
"""Component metadata helpers for locked stage-editor pieces."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


COMPONENT_SCHEMA = "melee.stage_builder.component/v1"
COMPONENT_KINDS = ("gameplay", "decorative", "collision", "actor")


def clone_component(component: object) -> dict[str, Any] | None:
    if not isinstance(component, dict):
        return None
    return deepcopy(component)


def component_kind(component: dict[str, Any] | None) -> str | None:
    if not isinstance(component, dict):
        return None
    kind = component.get("kind")
    if not isinstance(kind, str) or not kind:
        return "gameplay"
    return kind


def component_collision_enabled(component: dict[str, Any] | None) -> bool:
    if not isinstance(component, dict):
        return True
    collision = component.get("collision")
    if collision is False:
        return False
    if isinstance(collision, dict) and collision.get("enabled") is False:
        return False
    return component_kind(component) not in ("decorative", "actor")


def block_has_gameplay_collision(block: dict[str, Any]) -> bool:
    if block.get("visualOnly", False):
        return False
    if block.get("collision", True) is False:
        return False
    component = clone_component(block.get("component"))
    if component is not None and not component_collision_enabled(component):
        return False
    return True
