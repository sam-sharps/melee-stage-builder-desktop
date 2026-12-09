#!/usr/bin/env -S uv run python
"""Server-side validation for authored stage JSON.

This catches stage-editor features that the current runtime cannot execute
before the DAT/ISO builders spend work on them.
"""

from __future__ import annotations

import math
from typing import Any

from component_schema import (
    COMPONENT_KINDS,
    COMPONENT_SCHEMA,
    block_has_gameplay_collision,
    component_kind,
)
from neutral_stage_prefabs import neutral_base_stage_for_type
from stage_defaults import CORE_BLOCK_TYPE_DEFAULTS, apply_stage_defaults
from stage_components import (
    locked_component_block_validation_errors,
    normalize_stage_components,
)
from stage_patcher import (
    CUSTOM_TRACTION_LEVELS,
    MAX_MOTION_PATH_POINTS,
    PLATFORM_TYPES,
    SURFACE_ONLY_TYPES,
    block_has_motion,
    custom_traction_level_index,
)
from stage_templates import (
    STAGE_ENVIRONMENT_SCHEMA,
    normalize_stage_environment,
    normalize_stage_id,
    supported_stage_ids,
    template_spec_for_stage_def,
)


MAX_MOVING_PLATFORMS = 128
ROTATION_EPSILON = 0.01
MIN_TRACTION = min(CUSTOM_TRACTION_LEVELS)
MAX_TRACTION = max(CUSTOM_TRACTION_LEVELS)
SUPPORTED_TRACTION_LEVELS = tuple(float(value) for value in CUSTOM_TRACTION_LEVELS)
SUPPORTED_MOTION_TYPES = ("linear", "path")
MIN_BLOCK_DIMENSION = 0.01
MIN_MOTION_PERIOD = 2
MAX_MOTION_PERIOD = 65535
MAX_MOTION_OFFSET = 20000.0
DEFAULT_PLATFORM_TYPES = frozenset(
    block_type
    for block_type in CORE_BLOCK_TYPE_DEFAULTS
    if block_type == "platform"
    or block_type == "rot_platform"
    or block_type.endswith("_platform")
)


class StageAuthoringValidationError(ValueError):
    """Raised when authored stage data uses unsupported runtime features."""

    def __init__(self, errors: list[dict[str, Any]]):
        self.errors = errors
        super().__init__(_format_error_summary(errors))


def _format_error_summary(errors: list[dict[str, Any]]) -> str:
    if not errors:
        return "Stage authoring validation failed"
    if len(errors) == 1:
        return str(errors[0].get("message") or "Stage authoring validation failed")
    return f"Stage authoring validation failed with {len(errors)} errors"


def stage_authoring_error_payload(error: StageAuthoringValidationError) -> dict[str, Any]:
    return {
        "success": False,
        "error": str(error),
        "error_code": "stage_authoring_validation_failed",
        "errors": error.errors,
    }


def _json_path(*parts: object) -> str:
    return "".join(f"/{part}" for part in parts)


def _error(
    code: str,
    message: str,
    *,
    path: str,
    source: str | None = None,
    **details: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "code": code,
        "message": message,
        "path": path,
    }
    if source:
        payload["source"] = source
    payload.update({key: _json_safe(value) for key, value in details.items()})
    return payload


def _json_safe(value: object) -> object:
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    return value


def _numeric_value(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) else None


def _integer_value(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    if not math.isfinite(numeric) or numeric != int(numeric):
        return None
    return int(numeric)


def _supported_traction_label() -> str:
    return ", ".join(f"{value:g}" for value in SUPPORTED_TRACTION_LEVELS)


def _block_type(block: dict[str, Any]) -> str:
    return str(block.get("type") or "solid")


def _is_platform_or_surface(block: dict[str, Any]) -> bool:
    block_type = _block_type(block)
    return (
        block_type in PLATFORM_TYPES
        or block_type in SURFACE_ONLY_TYPES
        or block_type in DEFAULT_PLATFORM_TYPES
        or block_type == "angled_platform"
        or bool(block.get("dropThrough", False))
    )


def _block_has_floor(block: dict[str, Any]) -> bool:
    width = _numeric_value(block.get("width"))
    height = _numeric_value(block.get("height"))
    return (
        width is not None
        and height is not None
        and width > MIN_BLOCK_DIMENSION
        and height > MIN_BLOCK_DIMENSION
    )


def _active_motion_blocks(blocks: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    return [
        (index, block)
        for index, block in enumerate(blocks)
        if isinstance(block, dict)
        and block_has_motion(block)
        and block_has_gameplay_collision(block)
    ]


def _validate_required_number(
    errors: list[dict[str, Any]],
    obj: dict[str, Any],
    key: str,
    *,
    path: str,
    source: str | None,
    code: str,
    message: str,
    positive: bool = False,
    details: dict[str, Any] | None = None,
) -> float | None:
    value = _numeric_value(obj.get(key))
    if value is None:
        errors.append(
            _error(
                code,
                message,
                path=path,
                source=source,
                field=key,
                value=obj.get(key),
                **(details or {}),
            )
        )
        return None
    if positive and value <= MIN_BLOCK_DIMENSION:
        errors.append(
            _error(
                code,
                message,
                path=path,
                source=source,
                field=key,
                value=value,
                min=MIN_BLOCK_DIMENSION,
                **(details or {}),
            )
        )
        return None
    return value


def _validate_optional_number(
    errors: list[dict[str, Any]],
    obj: dict[str, Any],
    key: str,
    *,
    path: str,
    source: str | None,
    code: str,
    message: str,
    positive: bool = False,
    details: dict[str, Any] | None = None,
) -> float | None:
    if key not in obj:
        return None
    return _validate_required_number(
        errors,
        obj,
        key,
        path=path,
        source=source,
        code=code,
        message=message,
        positive=positive,
        details=details,
    )


def _validate_bounds(
    errors: list[dict[str, Any]],
    stage: dict[str, Any],
    key: str,
    *,
    path: str,
    source: str | None,
) -> dict[str, float] | None:
    if key not in stage:
        return None
    bounds = stage.get(key)
    if not isinstance(bounds, dict):
        errors.append(
            _error(
                "invalid_bounds",
                f"{key} must be an object with left/right/top/bottom numbers",
                path=path,
                source=source,
                value=bounds,
            )
        )
        return None
    values: dict[str, float] = {}
    for field in ("left", "right", "top", "bottom"):
        value = _validate_required_number(
            errors,
            bounds,
            field,
            path=_json_path(path.strip("/"), field),
            source=source,
            code="invalid_bounds",
            message=f"{key}.{field} must be a finite number",
            details={"bounds": key},
        )
        if value is not None:
            values[field] = value
    if len(values) == 4:
        if values["left"] >= values["right"]:
            errors.append(
                _error(
                    "invalid_bounds_order",
                    f"{key}.left must be less than {key}.right",
                    path=path,
                    source=source,
                    left=values["left"],
                    right=values["right"],
                    bounds=key,
                )
            )
        if values["bottom"] >= values["top"]:
            errors.append(
                _error(
                    "invalid_bounds_order",
                    f"{key}.bottom must be less than {key}.top",
                    path=path,
                    source=source,
                    bottom=values["bottom"],
                    top=values["top"],
                    bounds=key,
                )
            )
    return values if len(values) == 4 else None


def _validate_first_bounds(
    errors: list[dict[str, Any]],
    stage: dict[str, Any],
    keys: tuple[str, ...],
    *,
    source: str | None,
) -> dict[str, float] | None:
    for key in keys:
        if key in stage:
            return _validate_bounds(errors, stage, key, path=_json_path(key), source=source)
    return None


def _validate_camera_inside_blast_zone(
    errors: list[dict[str, Any]],
    camera_bounds: dict[str, float] | None,
    blast_zone: dict[str, float] | None,
    *,
    source: str | None,
) -> None:
    if camera_bounds is None or blast_zone is None:
        return
    if (
        camera_bounds["left"] < blast_zone["left"]
        or camera_bounds["right"] > blast_zone["right"]
        or camera_bounds["bottom"] < blast_zone["bottom"]
        or camera_bounds["top"] > blast_zone["top"]
    ):
        errors.append(
            _error(
                "camera_bounds_outside_blast_zone",
                "Camera bounds must stay inside the blast zone",
                path="/camera_bounds",
                source=source,
                camera_bounds=camera_bounds,
                blast_zone=blast_zone,
            )
        )


def _validate_point_list(
    errors: list[dict[str, Any]],
    stage: dict[str, Any],
    key: str,
    *,
    source: str | None,
    blast_zone: dict[str, float] | None,
) -> None:
    if key not in stage:
        return
    points = stage.get(key)
    if not isinstance(points, list):
        errors.append(
            _error(
                "invalid_stage_points",
                f"{key} must be a list of point objects",
                path=_json_path(key),
                source=source,
                value=points,
            )
        )
        return
    if len(points) != 4:
        errors.append(
            _error(
                "invalid_stage_point_count",
                f"{key} must contain exactly four point objects",
                path=_json_path(key),
                source=source,
                count=len(points),
                expected=4,
            )
        )
    for index, point in enumerate(points):
        point_path = _json_path(key, index)
        if not isinstance(point, dict):
            errors.append(
                _error(
                    "invalid_stage_point",
                    f"{key}[{index}] must be an object with finite x/y numbers",
                    path=point_path,
                    source=source,
                    value=point,
                )
            )
            continue
        x = _validate_required_number(
            errors,
            point,
            "x",
            path=_json_path(key, index, "x"),
            source=source,
            code="invalid_stage_point",
            message=f"{key}[{index}].x must be a finite number",
        )
        y = _validate_required_number(
            errors,
            point,
            "y",
            path=_json_path(key, index, "y"),
            source=source,
            code="invalid_stage_point",
            message=f"{key}[{index}].y must be a finite number",
        )
        if x is not None and y is not None and blast_zone is not None:
            if (
                x < blast_zone["left"]
                or x > blast_zone["right"]
                or y < blast_zone["bottom"]
                or y > blast_zone["top"]
            ):
                errors.append(
                    _error(
                        "stage_point_outside_blast_zone",
                        f"{key}[{index}] must be inside the blast zone",
                        path=point_path,
                        source=source,
                        x=x,
                        y=y,
                        blast_zone=blast_zone,
                    )
                )


def _validate_first_point_list(
    errors: list[dict[str, Any]],
    stage: dict[str, Any],
    keys: tuple[str, ...],
    *,
    source: str | None,
    blast_zone: dict[str, float] | None,
) -> None:
    for key in keys:
        if key in stage:
            _validate_point_list(errors, stage, key, source=source, blast_zone=blast_zone)
            return


def _motion_point_xy(
    point: Any,
    *,
    default_x: float,
    default_y: float,
) -> tuple[float | None, float | None]:
    if not isinstance(point, dict):
        return None, None
    if "x" in point or "y" in point:
        x = _numeric_value(point.get("x", default_x))
        y = _numeric_value(point.get("y", default_y))
        return x, y
    dx = _numeric_value(point.get("dx", 0.0))
    dy = _numeric_value(point.get("dy", 0.0))
    if dx is None or dy is None:
        return None, None
    return default_x + dx, default_y + dy


def _validate_motion(
    errors: list[dict[str, Any]],
    block: dict[str, Any],
    *,
    block_index: int,
    source: str | None,
    x: float,
    y: float,
) -> None:
    # An explicit null disables a component definition's default route. It must
    # survive normalization so reopening the document does not inherit it again.
    if "motion" not in block or block["motion"] is None:
        return
    motion = block.get("motion")
    path = _json_path("blocks", block_index, "motion")
    if not isinstance(motion, dict):
        errors.append(
            _error(
                "invalid_motion",
                "Block motion must be an object",
                path=path,
                source=source,
                block_index=block_index,
                value=motion,
            )
        )
        return
    points = motion.get("points")
    raw_type = motion.get(
        "type",
        "path" if isinstance(points, list) and len(points) >= 3 else "linear",
    )
    motion_type = str(raw_type).lower() if raw_type is not None else "linear"
    if motion_type not in SUPPORTED_MOTION_TYPES:
        errors.append(
            _error(
                "unsupported_motion_type",
                f"Motion type must be one of {', '.join(SUPPORTED_MOTION_TYPES)}",
                path=_json_path("blocks", block_index, "motion", "type"),
                source=source,
                block_index=block_index,
                value=raw_type,
                supported_motion_types=list(SUPPORTED_MOTION_TYPES),
            )
        )
        return

    period = _integer_value(motion.get("period", MIN_MOTION_PERIOD))
    if period is None or period < MIN_MOTION_PERIOD or period > MAX_MOTION_PERIOD:
        errors.append(
            _error(
                "invalid_motion_period",
                f"Motion period must be an integer from {MIN_MOTION_PERIOD} to {MAX_MOTION_PERIOD}",
                path=_json_path("blocks", block_index, "motion", "period"),
                source=source,
                block_index=block_index,
                value=motion.get("period"),
                min=MIN_MOTION_PERIOD,
                max=MAX_MOTION_PERIOD,
            )
        )
        period = None
    phase = _integer_value(motion.get("phase", 0))
    if phase is None or phase < 0 or (period is not None and phase >= period):
        errors.append(
            _error(
                "invalid_motion_phase",
                "Motion phase must be an integer in the range [0, period)",
                path=_json_path("blocks", block_index, "motion", "phase"),
                source=source,
                block_index=block_index,
                value=motion.get("phase"),
                period=period,
            )
        )

    origin_x, origin_y = x, y

    def validate_offset(px: float, py: float, point_index: int) -> None:
        if (not math.isfinite(px) or not math.isfinite(py)
                or abs(px - origin_x) > MAX_MOTION_OFFSET
                or abs(py - origin_y) > MAX_MOTION_OFFSET):
            errors.append(_error(
                "motion_point_bounds",
                "Motion point offsets must be within -20000 to 20000 stage units",
                path=path, source=source, block_index=block_index,
                point_index=point_index, max_offset=MAX_MOTION_OFFSET,
            ))

    end_x = x + (_numeric_value(motion.get("dx", 0.0)) or 0.0)
    end_y = y + (_numeric_value(motion.get("dy", 0.0)) or 0.0)
    for field in ("dx", "dy", "endX", "endY", "x2", "y2"):
        if field in motion and _numeric_value(motion.get(field)) is None:
            errors.append(
                _error(
                    "invalid_motion_coordinate",
                    f"motion.{field} must be a finite number",
                    path=_json_path("blocks", block_index, "motion", field),
                    source=source,
                    block_index=block_index,
                    value=motion.get(field),
                )
            )

    if motion_type == "path":
        if not isinstance(points, list):
            errors.append(
                _error(
                    "invalid_motion_path",
                    "Path motion requires a points list",
                    path=_json_path("blocks", block_index, "motion", "points"),
                    source=source,
                    block_index=block_index,
                    value=points,
                )
            )
            return
        if len(points) < 2 or len(points) > MAX_MOTION_PATH_POINTS:
            errors.append(
                _error(
                    "invalid_motion_path_point_count",
                    f"Path motion requires 2 to {MAX_MOTION_PATH_POINTS} points",
                    path=_json_path("blocks", block_index, "motion", "points"),
                    source=source,
                    block_index=block_index,
                    count=len(points),
                    min=2,
                    max=MAX_MOTION_PATH_POINTS,
                )
            )
            return
        default_x, default_y = x, y
        for point_index, point in enumerate(points):
            px, py = _motion_point_xy(point, default_x=default_x, default_y=default_y)
            if px is None or py is None:
                errors.append(
                    _error(
                        "invalid_motion_path_point",
                        "Motion path points must provide finite x/y or dx/dy numbers",
                        path=_json_path("blocks", block_index, "motion", "points", point_index),
                        source=source,
                        block_index=block_index,
                        point_index=point_index,
                        value=point,
                    )
                )
                continue
            validate_offset(px, py, point_index)
            default_x, default_y = px, py
        return

    if isinstance(motion.get("end"), dict):
        maybe_end_x, maybe_end_y = _motion_point_xy(motion["end"], default_x=x, default_y=y)
        if maybe_end_x is None or maybe_end_y is None:
            errors.append(
                _error(
                    "invalid_motion_end",
                    "motion.end must provide finite x/y or dx/dy numbers",
                    path=_json_path("blocks", block_index, "motion", "end"),
                    source=source,
                    block_index=block_index,
                    value=motion.get("end"),
                )
            )
        else:
            end_x, end_y = maybe_end_x, maybe_end_y
    elif isinstance(points, list) and len(points) >= 2:
        maybe_start_x, maybe_start_y = _motion_point_xy(points[0], default_x=x, default_y=y)
        maybe_end_x, maybe_end_y = _motion_point_xy(
            points[1],
            default_x=maybe_start_x if maybe_start_x is not None else x,
            default_y=maybe_start_y if maybe_start_y is not None else y,
        )
        if None in (maybe_start_x, maybe_start_y, maybe_end_x, maybe_end_y):
            errors.append(
                _error(
                    "invalid_motion_path_point",
                    "Linear motion points must provide finite x/y or dx/dy numbers",
                    path=_json_path("blocks", block_index, "motion", "points"),
                    source=source,
                    block_index=block_index,
                    value=points,
                )
            )
        else:
            x, y = float(maybe_start_x), float(maybe_start_y)
            end_x, end_y = float(maybe_end_x), float(maybe_end_y)
    else:
        if "endX" in motion:
            value = _numeric_value(motion.get("endX"))
            if value is not None:
                end_x = value
        if "endY" in motion:
            value = _numeric_value(motion.get("endY"))
            if value is not None:
                end_y = value
        if "x2" in motion:
            value = _numeric_value(motion.get("x2"))
            if value is not None:
                end_x = value
        if "y2" in motion:
            value = _numeric_value(motion.get("y2"))
            if value is not None:
                end_y = value

    # Coincident endpoints are valid: runtime interpolation divides by period,
    # not distance. Keeping them permits dragging a route through itself or
    # intentionally pausing at a repeated waypoint without losing the route.
    validate_offset(x, y, 0)
    validate_offset(end_x, end_y, 1)


def _validate_component_contract(
    errors: list[dict[str, Any]],
    block: dict[str, Any],
    *,
    block_index: int,
    source: str | None,
) -> None:
    if "component" not in block:
        return
    component = block.get("component")
    path = _json_path("blocks", block_index, "component")
    if not isinstance(component, dict):
        errors.append(
            _error(
                "invalid_component",
                "Block component metadata must be an object",
                path=path,
                source=source,
                block_index=block_index,
                value=component,
            )
        )
        return

    schema = component.get("schema")
    if schema not in (None, COMPONENT_SCHEMA):
        errors.append(
            _error(
                "unsupported_component_schema",
                f"Component schema must be {COMPONENT_SCHEMA}",
                path=_json_path("blocks", block_index, "component", "schema"),
                source=source,
                block_index=block_index,
                value=schema,
                supported_schema=COMPONENT_SCHEMA,
            )
        )

    component_id = component.get("id")
    if not isinstance(component_id, str) or not component_id.strip():
        errors.append(
            _error(
                "invalid_component_id",
                "Component id must be a non-empty string",
                path=_json_path("blocks", block_index, "component", "id"),
                source=source,
                block_index=block_index,
                value=component_id,
            )
        )

    kind = component_kind(component)
    if kind not in COMPONENT_KINDS:
        errors.append(
            _error(
                "unsupported_component_kind",
                f"Component kind must be one of {', '.join(COMPONENT_KINDS)}",
                path=_json_path("blocks", block_index, "component", "kind"),
                source=source,
                block_index=block_index,
                value=kind,
                supported_kinds=list(COMPONENT_KINDS),
            )
        )
        return

    visual = component.get("visual")
    collision = component.get("collision")
    has_visual = not block.get("collisionOnly", False) and block.get("visual", True) is not False
    has_collision = block_has_gameplay_collision(block)

    if kind == "gameplay":
        if component.get("locked") is not True:
            errors.append(
                _error(
                    "unlocked_gameplay_component",
                    "Gameplay components must be locked so visual and collision edit together",
                    path=_json_path("blocks", block_index, "component", "locked"),
                    source=source,
                    block_index=block_index,
                    value=component.get("locked"),
                )
            )
        if not isinstance(visual, dict):
            errors.append(
                _error(
                    "missing_component_visual",
                    "Gameplay components must include visual metadata",
                    path=_json_path("blocks", block_index, "component", "visual"),
                    source=source,
                    block_index=block_index,
                    value=visual,
                )
            )
        if not isinstance(collision, dict) or collision.get("enabled") is False or not has_collision:
            errors.append(
                _error(
                    "missing_component_collision",
                    "Gameplay components must include enabled collision metadata",
                    path=_json_path("blocks", block_index, "component", "collision"),
                    source=source,
                    block_index=block_index,
                    value=collision,
                )
            )
        if not has_visual or not has_collision:
            errors.append(
                _error(
                    "component_binding_mismatch",
                    "Gameplay component blocks must keep both visual and collision enabled",
                    path=_json_path("blocks", block_index),
                    source=source,
                    block_index=block_index,
                    has_visual=has_visual,
                    has_collision=has_collision,
                )
            )
        return

    if kind == "decorative":
        if not isinstance(visual, dict):
            errors.append(
                _error(
                    "missing_component_visual",
                    "Decorative components must include visual metadata",
                    path=_json_path("blocks", block_index, "component", "visual"),
                    source=source,
                    block_index=block_index,
                    value=visual,
                )
            )
        explicitly_enables_collision = block.get("collision") is True or block.get("visualOnly") is False
        if not has_visual or has_collision or explicitly_enables_collision:
            errors.append(
                _error(
                    "decorative_component_collision_mismatch",
                    "Decorative components must be visual-only with collision disabled",
                    path=_json_path("blocks", block_index),
                    source=source,
                    block_index=block_index,
                    has_visual=has_visual,
                    has_collision=has_collision,
                    explicit_collision=block.get("collision"),
                    explicit_visual_only=block.get("visualOnly"),
                )
            )
        return

    if kind == "collision":
        if not isinstance(collision, dict) or collision.get("enabled") is False:
            errors.append(
                _error(
                    "missing_component_collision",
                    "Collision components must include enabled collision metadata",
                    path=_json_path("blocks", block_index, "component", "collision"),
                    source=source,
                    block_index=block_index,
                    value=collision,
                )
            )


def validate_stage_authoring(stage_data: dict[str, Any], *, source: str | None = None) -> dict[str, Any]:
    """Return normalized stage data or raise structured authoring errors."""

    if not isinstance(stage_data, dict):
        raise StageAuthoringValidationError(
            [
                _error(
                    "invalid_stage_payload",
                    "Stage payload must be an object",
                    path="",
                    source=source,
                )
            ]
        )

    try:
        normalized = normalize_stage_environment(
            normalize_stage_components(apply_stage_defaults(stage_data))
        )
    except ValueError as exc:
        raise StageAuthoringValidationError(
            [
                _error(
                    "invalid_components",
                    str(exc),
                    path="/components",
                    source=source,
                )
            ]
        ) from exc
    blocks = normalized.get("blocks", [])
    if not isinstance(blocks, list):
        raise StageAuthoringValidationError(
            [
                _error(
                    "invalid_blocks",
                    "Stage blocks must be a list",
                    path="/blocks",
                    source=source,
                )
            ]
        )

    errors: list[dict[str, Any]] = []
    environment = normalized.get("environment")
    if not isinstance(environment, dict):
        errors.append(
            _error(
                "invalid_environment",
                "Stage environment must be an object",
                path="/environment",
                source=source,
                value=environment,
            )
        )
    else:
        if environment.get("schema") != STAGE_ENVIRONMENT_SCHEMA:
            errors.append(
                _error(
                    "unsupported_environment_schema",
                    f"Environment schema must be {STAGE_ENVIRONMENT_SCHEMA}",
                    path="/environment/schema",
                    source=source,
                    value=environment.get("schema"),
                )
            )
        for field in ("background", "lighting", "audio"):
            value = environment.get(field)
            if value not in ("native", "none"):
                errors.append(
                    _error(
                        "unsupported_environment_mode",
                        f"Environment {field} must be 'native' or 'none'",
                        path=f"/environment/{field}",
                        source=source,
                        value=value,
                    )
                )
    for component_error in locked_component_block_validation_errors(normalized):
        if source is not None and "source" not in component_error:
            component_error = dict(component_error)
            component_error["source"] = source
        errors.append(component_error)
    try:
        base_template = template_spec_for_stage_def(normalized)
        base_stage = base_template.stage_id
    except ValueError as exc:
        base_stage = normalize_stage_id(str(normalized.get("baseStage") or "battlefield"))
        errors.append(
            _error(
                "unsupported_base_stage",
                str(exc),
                path="/baseStage",
                source=source,
                base_stage=base_stage,
                supported_base_stages=list(supported_stage_ids()),
            )
        )

    moving_blocks = _active_motion_blocks(blocks)
    if len(moving_blocks) > MAX_MOVING_PLATFORMS:
        errors.append(
            _error(
                "too_many_moving_platforms",
                (
                    f"Stage has {len(moving_blocks)} moving platforms; "
                    f"at most {MAX_MOVING_PLATFORMS} are supported"
                ),
                path="/blocks",
                source=source,
                count=len(moving_blocks),
                limit=MAX_MOVING_PLATFORMS,
            )
        )

    blast_zone = _validate_first_bounds(
        errors,
        normalized,
        ("blast_zone", "blastZone"),
        source=source,
    )
    camera_bounds = _validate_first_bounds(
        errors,
        normalized,
        ("camera_bounds", "cameraBounds"),
        source=source,
    )
    _validate_camera_inside_blast_zone(
        errors,
        camera_bounds,
        blast_zone,
        source=source,
    )
    _validate_first_point_list(
        errors,
        normalized,
        ("spawns", "spawnPoints"),
        source=source,
        blast_zone=blast_zone,
    )
    _validate_first_point_list(
        errors,
        normalized,
        ("respawns", "respawnPoints"),
        source=source,
        blast_zone=blast_zone,
    )

    for block_index, block in moving_blocks:
        path = _json_path("blocks", block_index, "motion")
        block_type = _block_type(block)
        if not _is_platform_or_surface(block):
            errors.append(
                _error(
                    "unsupported_motion_block_type",
                    (
                        "Runtime moving collision currently supports "
                        f"platform/surface blocks only, not {block_type!r}"
                    ),
                    path=path,
                    source=source,
                    block_index=block_index,
                    block_type=block_type,
                )
            )

    has_floor_surface = False
    for block_index, block in enumerate(blocks):
        if not isinstance(block, dict):
            errors.append(
                _error(
                    "invalid_block",
                    "Stage blocks must be objects",
                    path=_json_path("blocks", block_index),
                    source=source,
                    block_index=block_index,
                    value=block,
                )
            )
            continue

        if "techable" in block and not isinstance(block.get("techable"), bool):
            errors.append(
                _error(
                    "invalid_techable",
                    "Block techable must be a boolean",
                    path=_json_path("blocks", block_index, "techable"),
                    source=source,
                    block_index=block_index,
                    block_type=_block_type(block),
                    value=block.get("techable"),
                )
            )

        x = _validate_required_number(
            errors,
            block,
            "x",
            path=_json_path("blocks", block_index, "x"),
            source=source,
            code="invalid_block_geometry",
            message="Block x must be a finite number",
            details={"block_index": block_index, "block_type": _block_type(block)},
        )
        y = _validate_required_number(
            errors,
            block,
            "y",
            path=_json_path("blocks", block_index, "y"),
            source=source,
            code="invalid_block_geometry",
            message="Block y must be a finite number",
            details={"block_index": block_index, "block_type": _block_type(block)},
        )
        width = _validate_required_number(
            errors,
            block,
            "width",
            path=_json_path("blocks", block_index, "width"),
            source=source,
            code="invalid_block_geometry",
            message="Block width must be a finite positive number",
            positive=True,
            details={"block_index": block_index, "block_type": _block_type(block)},
        )
        height = _validate_required_number(
            errors,
            block,
            "height",
            path=_json_path("blocks", block_index, "height"),
            source=source,
            code="invalid_block_geometry",
            message="Block height must be a finite positive number",
            positive=True,
            details={"block_index": block_index, "block_type": _block_type(block)},
        )
        _validate_optional_number(
            errors,
            block,
            "visualHeight",
            path=_json_path("blocks", block_index, "visualHeight"),
            source=source,
            code="invalid_block_geometry",
            message="Block visualHeight must be a finite positive number",
            positive=True,
            details={"block_index": block_index, "block_type": _block_type(block)},
        )
        _validate_optional_number(
            errors,
            block,
            "visualZ",
            path=_json_path("blocks", block_index, "visualZ"),
            source=source,
            code="invalid_block_geometry",
            message="Block visualZ must be a finite number",
            details={"block_index": block_index, "block_type": _block_type(block)},
        )
        _validate_optional_number(
            errors,
            block,
            "z",
            path=_json_path("blocks", block_index, "z"),
            source=source,
            code="invalid_block_geometry",
            message="Block z must be a finite number",
            details={"block_index": block_index, "block_type": _block_type(block)},
        )
        if x is not None and y is not None and width is not None and height is not None:
            _validate_component_contract(
                errors,
                block,
                block_index=block_index,
                source=source,
            )
            if block_has_gameplay_collision(block):
                has_floor_surface = True
                _validate_motion(
                    errors,
                    block,
                    block_index=block_index,
                    source=source,
                    x=x,
                    y=y,
                )
            elif component_kind(block.get("component")) == "actor":
                _validate_motion(errors, block, block_index=block_index,
                                 source=source, x=x, y=y)
            elif block_has_motion(block):
                errors.append(
                    _error(
                        "visual_only_motion_unsupported",
                        "Visual-only components cannot use runtime collision motion",
                        path=_json_path("blocks", block_index, "motion"),
                        source=source,
                        block_index=block_index,
                        block_type=_block_type(block),
                    )
                )

        rotation = _numeric_value(block.get("rotation", 0))
        if rotation is None:
            errors.append(
                _error(
                    "invalid_rotation",
                    "Block rotation must be a finite number",
                    path=_json_path("blocks", block_index, "rotation"),
                    source=source,
                    block_index=block_index,
                    block_type=_block_type(block),
                    value=block.get("rotation"),
                )
            )
        elif (
            abs(rotation) > ROTATION_EPSILON
            and not _is_platform_or_surface(block)
            and neutral_base_stage_for_type(block.get("type")) is None
        ):
            block_type = _block_type(block)
            errors.append(
                _error(
                    "unsupported_rotation_block_type",
                    f"Rotation is supported only on platform/surface blocks or neutral base prefabs, not {block_type!r}",
                    path=_json_path("blocks", block_index, "rotation"),
                    source=source,
                    block_index=block_index,
                    block_type=block_type,
                    value=rotation,
                )
            )

        if "traction" in block:
            traction = _numeric_value(block.get("traction"))
            if traction is None or traction < MIN_TRACTION or traction > MAX_TRACTION:
                errors.append(
                    _error(
                        "invalid_traction",
                        (
                            "Block traction must be a finite number between "
                            f"{MIN_TRACTION:g} and {MAX_TRACTION:g}"
                        ),
                        path=_json_path("blocks", block_index, "traction"),
                        source=source,
                        block_index=block_index,
                        block_type=_block_type(block),
                        value=block.get("traction"),
                        min=MIN_TRACTION,
                        max=MAX_TRACTION,
                        supported_levels=list(SUPPORTED_TRACTION_LEVELS),
                    )
                )
            elif custom_traction_level_index(traction) is None:
                errors.append(
                    _error(
                        "unsupported_traction",
                        (
                            "Block traction must be one of the runtime-supported "
                            f"CUSTOM_TRACTION_LEVELS: {_supported_traction_label()}"
                        ),
                        path=_json_path("blocks", block_index, "traction"),
                        source=source,
                        block_index=block_index,
                        block_type=_block_type(block),
                        value=traction,
                        supported_levels=list(SUPPORTED_TRACTION_LEVELS),
                    )
                )

    if not has_floor_surface:
        errors.append(
            _error(
                "no_floor_surfaces",
                "Stage must include at least one finite positive-size floor surface",
                path="/blocks",
                source=source,
            )
        )

    if errors:
        raise StageAuthoringValidationError(errors)
    return normalized
