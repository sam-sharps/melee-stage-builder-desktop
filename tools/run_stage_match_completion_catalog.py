#!/usr/bin/env -S uv run python
"""Run every selectable package stage through gameplay and VS Results."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from PIL import Image, ImageDraw, ImageStat

try:
    from tools import build_stage_iso
    from tools import external_stage_telemetry
    from tools import harness_events
    from tools import runtime_visual_state
    from tools import stage_visual_oracle
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import build_stage_iso
    import external_stage_telemetry
    import harness_events
    import runtime_visual_state
    import stage_visual_oracle


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ISO = ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso"
DEFAULT_OFFSETS = ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso.offsets.json"
DEFAULT_MANIFEST = ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso.manifest.json"
DEFAULT_DOLPHIN = ROOT / "dolphin-emu/build-agent/Binaries/dolphin-emu-nogui"
DEFAULT_OUTPUT_DIR = ROOT / ".runtime/artifacts/stage-match-completion-catalog"
RESULTS_MAJOR = 2
RESULTS_MINOR = 4
RUNTIME_REQUIREMENT_OPS = {
    "==",
    "!=",
    ">",
    ">=",
    "<",
    "<=",
    "present",
    "absent",
    "truthy",
    "falsy",
}
EXTERNAL_VISUAL_ACTOR_CANARIES = {
    "akaneia_sector_z": {
        "map_id": 3,
        "minimum_visible_pobjs": 1,
        "label": "R-wing actor",
        "allow_runtime_quarantine": True,
    },
}


def runtime_row_quarantines_map_id(payload: Mapping[str, Any], map_id: int) -> bool:
    """Return whether a runtime row's 64-bit quarantine mask contains map_id."""
    return external_stage_telemetry.row_quarantines_map_id(payload, map_id)


@dataclass(frozen=True)
class PackageStage:
    name: str
    slug: str
    category: str
    slot_index: int
    load_id: int
    internal_stage_id: int
    dat_path: str | None = None
    external_stage_id: str | None = None
    external_kind: int | None = None
    runtime_descriptor: dict[str, Any] | None = None


@dataclass(frozen=True)
class EvidenceProfile:
    id: str
    kind: str
    selector: dict[str, Any]
    config: dict[str, Any]


def slug(value: object, fallback: str = "stage") -> str:
    text = str(value or fallback).strip().lower()
    out: list[str] = []
    separator = False
    for char in text:
        if char.isalnum():
            out.append(char)
            separator = False
        elif not separator:
            out.append("_")
            separator = True
    return "".join(out).strip("_") or fallback


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def file_provenance(path: Path) -> dict[str, Any]:
    resolved = path.expanduser().resolve()
    digest = hashlib.sha1()
    with resolved.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return {
        "path": str(resolved),
        "size": resolved.stat().st_size,
        "sha1": digest.hexdigest(),
    }


def visual_archive_build(manifest: dict[str, Any]) -> dict[str, Any]:
    raw = manifest.get("visual_archive_build", manifest)
    if not isinstance(raw, dict):
        raise ValueError("runtime manifest has no visual_archive_build object")
    return raw


def package_stage_inventory(manifest: dict[str, Any]) -> list[PackageStage]:
    build = visual_archive_build(manifest)
    runtime_options = build.get("runtime_options", manifest.get("runtime_options", {}))
    if not isinstance(runtime_options, dict):
        runtime_options = {}

    stages: list[PackageStage] = []
    if runtime_options.get("include_original_tournament_stages") is True:
        for entry in build_stage_iso.ORIGINAL_TOURNAMENT_SSS_ENTRIES:
            stages.append(
                PackageStage(
                    name=str(entry["name"]),
                    slug=f"original/{slug(entry['name'])}",
                    category="original",
                    slot_index=int(entry["slot_index"]),
                    load_id=int(entry["load_id"]),
                    internal_stage_id=int(entry["physical_stage_id"]),
                )
            )

    raw_stages = build.get("stages")
    if not isinstance(raw_stages, list):
        raise ValueError("visual archive build has no stages list")
    for index, raw in enumerate(raw_stages):
        if not isinstance(raw, dict):
            raise ValueError(f"visual archive stage {index} is not an object")
        external_stage_id = raw.get("external_stage_id")
        category = "imported" if external_stage_id else "meta"
        stage_slug = str(raw.get("stage_slug") or raw.get("stage_name") or f"stage_{index}")
        runtime_stage_id = raw.get("runtime_stage_id", raw.get("physical_stage_id"))
        dat_path = raw.get("custom_dat_path")
        required = {
            "slot_index": raw.get("slot_index"),
            "load_id": raw.get("load_id"),
            "runtime_stage_id": runtime_stage_id,
        }
        for key, value in required.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"visual archive stage {index} has invalid {key}: {value!r}")
        if not isinstance(dat_path, str) or not dat_path.startswith("/"):
            raise ValueError(f"visual archive stage {index} has invalid custom_dat_path")
        if external_stage_id is not None and (
            isinstance(raw.get("external_kind"), bool)
            or not isinstance(raw.get("external_kind"), int)
            or int(raw["external_kind"]) <= 0
        ):
            raise ValueError(
                f"visual archive stage {index} has invalid external_kind"
            )
        stages.append(
            PackageStage(
                name=str(raw.get("stage_name") or stage_slug),
                slug=stage_slug,
                category=category,
                slot_index=int(raw["slot_index"]),
                load_id=int(raw["load_id"]),
                internal_stage_id=int(runtime_stage_id),
                dat_path=dat_path,
                external_stage_id=(
                    str(external_stage_id) if external_stage_id is not None else None
                ),
                external_kind=(
                    int(raw["external_kind"])
                    if external_stage_id is not None
                    else None
                ),
                runtime_descriptor=(
                    dict(raw["runtime_descriptor"])
                    if isinstance(raw.get("runtime_descriptor"), dict)
                    else None
                ),
            )
        )

    stages.sort(key=lambda stage: stage.slot_index)
    slots = [stage.slot_index for stage in stages]
    if len(slots) != len(set(slots)):
        raise ValueError("selectable package stages contain duplicate SSS slots")
    expected_count = build.get("selectable_stage_count")
    if isinstance(expected_count, int) and not isinstance(expected_count, bool):
        if len(stages) != expected_count:
            raise ValueError(
                f"stage inventory has {len(stages)} entries, expected {expected_count}"
            )
    return stages


def runtime_stock_count(manifest: dict[str, Any]) -> int:
    build = visual_archive_build(manifest)
    options = build.get("runtime_options", manifest.get("runtime_options", {}))
    raw = options.get("tournament_stocks", 4) if isinstance(options, dict) else 4
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1 or raw > 99:
        raise ValueError(f"invalid tournament stock count: {raw!r}")
    return raw


def parse_positive_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def parse_non_negative_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def parse_finite_float(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{label} must be a finite number")
    return parsed


def parse_runtime_requirements(value: Any, *, profile_id: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"evidence profile {profile_id!r} runtime_requirements must be a list")
    requirements: list[dict[str, Any]] = []
    for index, raw in enumerate(value):
        label = f"evidence profile {profile_id!r} runtime_requirements[{index}]"
        if not isinstance(raw, dict):
            raise ValueError(f"{label} must be an object")
        field = raw.get("field")
        if not isinstance(field, str) or not field.strip():
            raise ValueError(f"{label} has invalid field")
        path_parts = [part for part in field.split(".") if part]
        if ".".join(path_parts) != field or not all(
            part.replace("_", "").isalnum() for part in path_parts
        ):
            raise ValueError(f"{label} field must be a dotted identifier")
        op = raw.get("op", "==")
        if not isinstance(op, str) or op not in RUNTIME_REQUIREMENT_OPS:
            raise ValueError(f"{label} has unsupported op {op!r}")
        if op in {"present", "absent", "truthy", "falsy"}:
            if "value" in raw:
                raise ValueError(f"{label} op {op!r} must not include value")
            value = None
        else:
            if "value" not in raw:
                raise ValueError(f"{label} op {op!r} requires value")
            value = raw["value"]
            if op in {">", ">=", "<", "<="}:
                parse_finite_float(value, f"{label} value")
            elif isinstance(value, (dict, list)):
                raise ValueError(f"{label} value must be a scalar")
        requirements.append({"field": field, "op": op, "value": value})
    return requirements


def stage_selector_value(stage: PackageStage, key: str) -> Any:
    aliases = {
        "stage_slug": "slug",
        "slug": "slug",
        "stage_name": "name",
        "name": "name",
        "category": "category",
        "slot": "slot_index",
        "slot_index": "slot_index",
        "load_id": "load_id",
        "internal_stage_id": "internal_stage_id",
        "runtime_stage_id": "internal_stage_id",
        "dat_path": "dat_path",
        "custom_dat_path": "dat_path",
        "external_stage_id": "external_stage_id",
        "external_kind": "external_kind",
    }
    attr = aliases.get(key)
    if attr is None:
        raise ValueError(f"unsupported evidence selector key: {key}")
    return getattr(stage, attr)


def stage_matches_selector(stage: PackageStage, selector: Mapping[str, Any]) -> bool:
    if not selector:
        raise ValueError("evidence profile selector must not be empty")
    for key, expected in selector.items():
        observed = stage_selector_value(stage, key)
        if isinstance(expected, list):
            if observed not in expected:
                return False
        elif observed != expected:
            return False
    return True


def validate_damage_delta_profile(profile: EvidenceProfile) -> None:
    config = profile.config
    port = parse_positive_int(config.get("port", 1), f"evidence profile {profile.id!r} port")
    if port > 4:
        raise ValueError(f"evidence profile {profile.id!r} port must be 1..4")
    for key in ("x", "y"):
        if key not in config:
            raise ValueError(f"damage_delta evidence profile {profile.id!r} is missing {key}")
        parse_finite_float(config[key], f"evidence profile {profile.id!r} {key}")
    if "z" in config:
        parse_finite_float(config["z"], f"evidence profile {profile.id!r} z")
    parse_non_negative_int(
        config.get("at_after_match_frames", 420),
        f"evidence profile {profile.id!r} at_after_match_frames",
    )
    parse_positive_int(
        config.get("baseline_window_frames", 180),
        f"evidence profile {profile.id!r} baseline_window_frames",
    )
    parse_positive_int(
        config.get("damage_window_frames", 360),
        f"evidence profile {profile.id!r} damage_window_frames",
    )
    parse_positive_int(
        config.get("min_rows_after", 1),
        f"evidence profile {profile.id!r} min_rows_after",
    )
    if "screenshot_after_frames" in config:
        parse_non_negative_int(
            config["screenshot_after_frames"],
            f"evidence profile {profile.id!r} screenshot_after_frames",
        )
    for key in ("min_damage_delta", "min_post_damage", "max_baseline_damage"):
        if key in config:
            value = parse_finite_float(config[key], f"evidence profile {profile.id!r} {key}")
            if value < 0.0:
                raise ValueError(f"evidence profile {profile.id!r} {key} must be non-negative")
    for key in ("set_air", "clear_velocity"):
        if key in config and not isinstance(config[key], bool):
            raise ValueError(f"evidence profile {profile.id!r} {key} must be a boolean")
    parse_runtime_requirements(
        config.get("runtime_requirements"),
        profile_id=profile.id,
    )


def validate_evidence_profile(profile: EvidenceProfile) -> None:
    if profile.kind == "damage_delta":
        validate_damage_delta_profile(profile)
    else:
        raise ValueError(f"unsupported evidence profile kind: {profile.kind!r}")


def load_evidence_spec(path: Path) -> list[EvidenceProfile]:
    payload = load_json(path)
    schema = payload.get("schema")
    if schema not in {None, "melee.stage_match_completion_evidence/v1"}:
        raise ValueError(f"{path} has unsupported evidence schema {schema!r}")
    raw_profiles = payload.get("profiles")
    if not isinstance(raw_profiles, list):
        raise ValueError(f"{path} must contain a profiles list")
    profiles: list[EvidenceProfile] = []
    for index, raw in enumerate(raw_profiles):
        if not isinstance(raw, dict):
            raise ValueError(f"{path} profiles[{index}] is not an object")
        profile_id = raw.get("id")
        kind = raw.get("kind")
        selector = raw.get("selector")
        if not isinstance(profile_id, str) or not profile_id:
            raise ValueError(f"{path} profiles[{index}] has invalid id")
        if not isinstance(kind, str) or not kind:
            raise ValueError(f"{path} profiles[{index}] has invalid kind")
        if not isinstance(selector, dict) or not selector:
            raise ValueError(f"{path} profiles[{index}] has invalid selector")
        config = dict(raw)
        config.pop("id", None)
        config.pop("kind", None)
        config.pop("selector", None)
        profile = EvidenceProfile(
            id=profile_id,
            kind=kind,
            selector=dict(selector),
            config=config,
        )
        validate_evidence_profile(profile)
        profiles.append(profile)
    return profiles


def load_evidence_specs(paths: Iterable[Path]) -> list[EvidenceProfile]:
    profiles: list[EvidenceProfile] = []
    seen: set[str] = set()
    for path in paths:
        for profile in load_evidence_spec(path.expanduser().resolve()):
            if profile.id in seen:
                raise ValueError(f"duplicate evidence profile id: {profile.id}")
            seen.add(profile.id)
            profiles.append(profile)
    return profiles


def evidence_profiles_for_stage(
    stage: PackageStage,
    profiles: Iterable[EvidenceProfile],
) -> list[EvidenceProfile]:
    return [profile for profile in profiles if stage_matches_selector(stage, profile.selector)]


def stage_identity(stage: PackageStage) -> dict[str, Any]:
    identity: dict[str, Any] = {
        "scene_key": "vs_match",
        "stage_select_load_id": stage.load_id,
        "internal_stage_id": stage.internal_stage_id,
        "custom_stage_sss_slot": stage.slot_index,
        "require_stage_identity_latched": True,
    }
    if stage.dat_path is not None:
        identity["custom_stage_dat_path"] = stage.dat_path
    return identity


def evidence_action_id(profile: EvidenceProfile, stage: PackageStage, suffix: str) -> str:
    return f"evidence_{slug(profile.id)}_{stage.slot_index}_{suffix}"


def damage_delta_probe_actions(
    profile: EvidenceProfile,
    stage: PackageStage,
    *,
    match_trigger: dict[str, Any],
    screenshot_dir: Path,
    scenario_prefix: str,
) -> list[dict[str, Any]]:
    config = profile.config
    teleport_id = evidence_action_id(profile, stage, "teleport")
    actions: list[dict[str, Any]] = [
        {
            "id": teleport_id,
            "type": "fighter_teleport",
            "at": {
                **match_trigger,
                "after_frames": int(config.get("at_after_match_frames", 420)),
            },
            "port": int(config.get("port", 1)),
            "x": float(config["x"]),
            "y": float(config["y"]),
            "z": float(config.get("z", 0.0)),
            "set_air": bool(config.get("set_air", True)),
            "clear_velocity": bool(config.get("clear_velocity", True)),
        }
    ]
    if "screenshot_after_frames" in config:
        actions.append(
            {
                "id": evidence_action_id(profile, stage, "screenshot"),
                "type": "screenshot",
                "at": {
                    "kind": "fighter.teleported",
                    "where": {"action_id": teleport_id},
                    "after_frames": int(config["screenshot_after_frames"]),
                },
                "path": str(
                    screenshot_dir
                    / f"{scenario_prefix}-evidence-{slug(profile.id)}.png"
                ),
            }
        )
    return actions


def evidence_probe_actions(
    profiles: Iterable[EvidenceProfile],
    stage: PackageStage,
    *,
    match_trigger: dict[str, Any],
    screenshot_dir: Path,
    scenario_prefix: str,
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    for profile in profiles:
        if profile.kind == "damage_delta":
            actions.extend(
                damage_delta_probe_actions(
                    profile,
                    stage,
                    match_trigger=match_trigger,
                    screenshot_dir=screenshot_dir,
                    scenario_prefix=scenario_prefix,
                )
            )
    return actions


def evidence_probe_metadata(
    profiles: Iterable[EvidenceProfile],
    stage: PackageStage,
) -> list[dict[str, Any]]:
    metadata: list[dict[str, Any]] = []
    for profile in profiles:
        entry = {
            "id": profile.id,
            "kind": profile.kind,
            "selector": profile.selector,
        }
        if profile.kind == "damage_delta":
            entry["teleport_action_id"] = evidence_action_id(profile, stage, "teleport")
            entry["port"] = int(profile.config.get("port", 1))
            entry["min_damage_delta"] = float(
                profile.config.get("min_damage_delta", 1.0)
            )
        requirements = parse_runtime_requirements(
            profile.config.get("runtime_requirements"),
            profile_id=profile.id,
        )
        if requirements:
            entry["runtime_requirements"] = requirements
        metadata.append(entry)
    return metadata


def stage_selection_action(stage: PackageStage) -> dict[str, Any]:
    if stage.category == "original":
        writes = [
            {"symbol": "mnStageSel_804D6CAE", "value": stage.slot_index, "size": 1},
            {"symbol": "mnStageSel_804D6CAF", "value": 2, "size": 1},
        ]
    else:
        writes = [
            {
                "symbol": "grCustomStageHarnessForceSssSlot",
                "value": stage.slot_index,
                "size": 1,
            }
        ]
    return {
        "id": f"select_{slug(stage.slug)}_slot_{stage.slot_index}",
        "type": "guest_write",
        "at": {
            "kind": "stage_select.state",
            "where": {"menu_key": "vs_sss", "ready": True, "lockout": 0},
            "after_frames": 90,
        },
        "writes": writes,
    }


def visual_capture_trigger(stage: PackageStage) -> dict[str, Any]:
    if stage.category == "meta":
        return {"kind": "meta_stage.visual_state"}
    if stage.category == "imported":
        return {
            "kind": "external_stage.visual_state",
            "where": {"custom_stage_sss_slot": stage.slot_index},
        }
    return {
        "kind": "player.state",
        "where": {"port": 1, "ground_or_air_key": "ground"},
    }


def scenario_for_stage(
    stage: PackageStage,
    *,
    stock_count: int,
    screenshot_dir: Path,
    timeout_seconds: int,
    evidence_profiles: Iterable[EvidenceProfile] = (),
    capture_screenshots: bool = True,
) -> dict[str, Any]:
    if stock_count < 1:
        raise ValueError("stock_count must be positive")
    prefix = f"{stage.slot_index:02d}-{slug(stage.slug)}"
    evidence_profiles = list(evidence_profiles)
    match_trigger = {
        "kind": "match.state",
        "where": {"scene_key": "vs_match", "stage_identity_latched": True},
    }
    visual_trigger = visual_capture_trigger(stage)
    actions: list[dict[str, Any]] = [
        {
            "id": f"open_vs_sss_{prefix}",
            "type": "guest_write",
            "at": {
                "kind": "menu.ready",
                "where": {"menu_key": "vs_css"},
                "after_frames": 120,
            },
            "writes": [{"symbol": "mnCharSel_804D6CF6", "value": 1, "size": 1}],
        },
        stage_selection_action(stage),
    ]
    if capture_screenshots:
        for label, after_frames in (("early", 60), ("middle", 480), ("late", 900)):
            actions.append(
                {
                    "id": f"capture_{prefix}_{label}",
                    "type": "screenshot",
                    "at": {**visual_trigger, "after_frames": after_frames},
                    "path": str(screenshot_dir / f"{prefix}-{label}.png"),
                }
            )

    actions.extend(
        evidence_probe_actions(
            evidence_profiles,
            stage,
            match_trigger=match_trigger,
            screenshot_dir=screenshot_dir,
            scenario_prefix=prefix,
        )
    )

    for stock_index in range(stock_count):
        actions.append(
            {
                "id": f"ko_p2_{prefix}_stock_{stock_index + 1}",
                "type": "fighter_teleport",
                "at": {
                    **match_trigger,
                    "after_frames": 1380 + stock_index * 700,
                },
                "port": 2,
                "x": 0,
                "y": -500,
                "set_air": True,
                "clear_velocity": True,
            }
        )

    if capture_screenshots:
        actions.append(
            {
                "id": f"capture_{prefix}_results",
                "type": "screenshot",
                "at": {
                    "kind": "scene.changed",
                    "where": {"major": RESULTS_MAJOR, "minor": RESULTS_MINOR},
                    "after_frames": 180,
                },
                "path": str(screenshot_dir / f"{prefix}-results.png"),
            },
        )
    actions.extend(
        [
            {
                "id": f"stop_{prefix}_after_results",
                "type": "stop",
                "at": {
                    "kind": "scene.changed",
                    "where": {"major": RESULTS_MAJOR, "minor": RESULTS_MINOR},
                    "after_frames": 300,
                },
            },
            {
                "id": f"stop_{prefix}_on_timeout",
                "type": "stop",
                "at": {"frame": 7600 + stock_count * 700},
            },
        ]
    )

    assertion = {
        "id": f"survive_{prefix}_until_match_end",
        "type": "match_survival",
        **stage_identity(stage),
        "min_match_rows": 1200,
        "min_player_rows": 20,
        "required_player_ports": [1, 2],
        "max_abs_position": 5000,
    }
    return {
        "timeout_seconds": timeout_seconds,
        "description": (
            "Generated by tools/run_stage_match_completion_catalog.py. "
            f"Loads {stage.name} from package SSS slot {stage.slot_index}, observes "
            "sustained gameplay, ends every configured stock, and requires VS Results."
        ),
        "assertions": [assertion],
        "actions": actions,
    }


def load_events(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    log = harness_events.load_event_log(path)
    return log.events, log.failures


def event_reached_results(event: dict[str, Any]) -> bool:
    if event.get("kind") != "scene.changed":
        return False
    payload = event.get("payload")
    current = payload.get("current") if isinstance(payload, dict) else None
    return (
        isinstance(current, dict)
        and current.get("major") == RESULTS_MAJOR
        and current.get("minor") == RESULTS_MINOR
    )


def event_current_scene(event: dict[str, Any]) -> dict[str, Any] | None:
    if event.get("kind") != "scene.changed":
        return None
    payload = event.get("payload")
    current = payload.get("current") if isinstance(payload, dict) else None
    return current if isinstance(current, dict) else None


def first_results_frame(events: Iterable[dict[str, Any]]) -> int | None:
    frames = [
        frame
        for event in events
        if event_reached_results(event)
        for frame in [event_frame(event)]
        if frame is not None
    ]
    return min(frames) if frames else None


def first_match_frame(events: Iterable[dict[str, Any]]) -> int | None:
    frames = []
    for event in events:
        current = event_current_scene(event)
        frame = event_frame(event)
        if current is None or frame is None:
            continue
        if current.get("scene_key") == "vs_match" or (
            current.get("major") == 2 and current.get("minor") == 2
        ):
            frames.append(frame)
    return min(frames) if frames else None


def fresh_runtime_reset_proof(events: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    match_frame = first_match_frame(events)
    candidates: list[dict[str, Any]] = []
    for event in events:
        frame = event_frame(event)
        current = event_current_scene(event)
        if frame is None or current is None:
            continue
        if match_frame is not None and frame >= match_frame:
            continue
        if current.get("scene_key") == "title" or (
            current.get("major") == 0 and current.get("minor") == 0
        ):
            candidates.append(
                {
                    "frame": frame,
                    "major": current.get("major"),
                    "minor": current.get("minor"),
                    "scene_key": current.get("scene_key"),
                }
            )
    proof = {
        "observed": bool(candidates),
        "frame": candidates[0]["frame"] if candidates else None,
        "match_frame": match_frame,
    }
    failures = [] if candidates else ["fresh runtime boot/reset telemetry was not observed before match"]
    return proof, failures


def post_results_stop_proof(events: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    results_frame = first_results_frame(events)
    matching_stops: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "emulation.stop_requested":
            continue
        frame = event_frame(event)
        if frame is None or results_frame is None or frame < results_frame:
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        trigger = payload.get("trigger")
        if not isinstance(trigger, dict):
            continue
        if trigger.get("type") != "scene":
            continue
        if trigger.get("major") != RESULTS_MAJOR or trigger.get("minor") != RESULTS_MINOR:
            continue
        matching_stops.append(
            {
                "frame": frame,
                "action_id": payload.get("action_id"),
                "trigger": dict(trigger),
            }
        )
    proof = {
        "observed": bool(matching_stops),
        "results_frame": results_frame,
        "stop_frame": matching_stops[0]["frame"] if matching_stops else None,
        "action_id": matching_stops[0]["action_id"] if matching_stops else None,
    }
    failures = [] if matching_stops else ["post-results emulation stop/reset telemetry was not observed"]
    return proof, failures


def event_frame(event: dict[str, Any]) -> int | None:
    return harness_events.event_frame(event)


def event_payloads(
    events: Iterable[Mapping[str, Any]], kind: str
) -> list[dict[str, Any]]:
    return harness_events.payloads_for_kind(events, kind)


def player_damage_percent(event: dict[str, Any], *, port: int) -> float | None:
    if event.get("kind") != "player.state":
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict) or payload.get("port") != port:
        return None
    damage = payload.get("damage_percent")
    if isinstance(damage, bool) or not isinstance(damage, (int, float)):
        return None
    parsed = float(damage)
    return parsed if math.isfinite(parsed) else None


def player_damage_rows(
    events: Iterable[dict[str, Any]],
    *,
    port: int,
    start_frame: int,
    end_frame: int,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event in events:
        frame = event_frame(event)
        damage = player_damage_percent(event, port=port)
        if frame is None or damage is None or frame < start_frame or frame > end_frame:
            continue
        rows.append({"frame": frame, "damage_percent": damage})
    return rows


def fighter_teleport_frame(
    events: Iterable[dict[str, Any]],
    *,
    action_id: str,
    port: int,
) -> int | None:
    for event in events:
        if event.get("kind") != "fighter.teleported":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        if payload.get("action_id") != action_id or payload.get("port") != port:
            continue
        return event_frame(event)
    return None


def external_runtime_candidate_payloads(
    events: Iterable[dict[str, Any]], stage: PackageStage
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    payloads = event_payloads(events, "external_stage.runtime")
    expected_kind = stage.external_kind
    candidates = [
        payload
        for payload in payloads
        if expected_kind is None or payload.get("kind") == expected_kind
    ]
    return payloads, candidates


def payload_field_value(payload: Mapping[str, Any], field: str) -> tuple[bool, Any]:
    current: Any = payload
    for part in field.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return False, None
        current = current[part]
    return True, current


def numeric_payload_value(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def runtime_requirement_satisfied(payload: Mapping[str, Any], requirement: Mapping[str, Any]) -> bool:
    field = str(requirement["field"])
    op = str(requirement["op"])
    exists, observed = payload_field_value(payload, field)
    expected = requirement.get("value")
    if op == "present":
        return exists
    if op == "absent":
        return not exists
    if op == "truthy":
        return exists and bool(observed)
    if op == "falsy":
        return exists and not bool(observed)
    if not exists:
        return False
    if op in {">", ">=", "<", "<="}:
        observed_number = numeric_payload_value(observed)
        expected_number = numeric_payload_value(expected)
        if observed_number is None or expected_number is None:
            return False
        if op == ">":
            return observed_number > expected_number
        if op == ">=":
            return observed_number >= expected_number
        if op == "<":
            return observed_number < expected_number
        return observed_number <= expected_number
    if op == "==":
        return observed == expected
    if op == "!=":
        return observed != expected
    return False


def summarize_observed_values(
    payloads: Iterable[Mapping[str, Any]], field: str
) -> list[Any]:
    values: list[Any] = []
    for payload in payloads:
        exists, observed = payload_field_value(payload, field)
        if not exists:
            continue
        if observed not in values:
            values.append(observed)
    return values[:8]


def evaluate_runtime_requirements(
    events: list[dict[str, Any]],
    stage: PackageStage,
    profile: EvidenceProfile,
) -> tuple[list[dict[str, Any]], list[str]]:
    requirements = parse_runtime_requirements(
        profile.config.get("runtime_requirements"),
        profile_id=profile.id,
    )
    if not requirements:
        return [], []
    _, candidates = external_runtime_candidate_payloads(events, stage)
    reports: list[dict[str, Any]] = []
    failures: list[str] = []
    for requirement in requirements:
        observed_values = summarize_observed_values(candidates, str(requirement["field"]))
        ok = any(runtime_requirement_satisfied(payload, requirement) for payload in candidates)
        report = {
            "field": requirement["field"],
            "op": requirement["op"],
            "value": requirement.get("value"),
            "ok": ok,
            "observed_values": observed_values,
            "candidate_count": len(candidates),
        }
        reports.append(report)
        if not ok:
            expected = (
                f" {requirement.get('value')!r}"
                if requirement["op"] not in {"present", "absent", "truthy", "falsy"}
                else ""
            )
            failures.append(
                f"evidence profile {profile.id!r} runtime requirement "
                f"{requirement['field']} {requirement['op']}{expected} was not met; "
                f"observed {observed_values or 'no values'}"
            )
    return reports, failures


def evaluate_damage_delta_evidence(
    events: list[dict[str, Any]],
    stage: PackageStage,
    profile: EvidenceProfile,
) -> dict[str, Any]:
    config = profile.config
    port = int(config.get("port", 1))
    teleport_action_id = evidence_action_id(profile, stage, "teleport")
    teleport_frame = fighter_teleport_frame(
        events,
        action_id=teleport_action_id,
        port=port,
    )
    baseline_window = int(config.get("baseline_window_frames", 180))
    damage_window = int(config.get("damage_window_frames", 360))
    min_rows_after = int(config.get("min_rows_after", 1))
    min_damage_delta = float(config.get("min_damage_delta", 1.0))
    failures: list[str] = []
    baseline_rows: list[dict[str, Any]] = []
    post_rows: list[dict[str, Any]] = []
    baseline_damage: float | None = None
    max_post_damage: float | None = None
    damage_delta: float | None = None
    runtime_requirements, runtime_failures = evaluate_runtime_requirements(
        events,
        stage,
        profile,
    )
    failures.extend(runtime_failures)

    if teleport_frame is None:
        failures.append(
            f"evidence profile {profile.id!r} missing fighter.teleported telemetry"
        )
    else:
        baseline_rows = player_damage_rows(
            events,
            port=port,
            start_frame=max(0, teleport_frame - baseline_window),
            end_frame=max(0, teleport_frame - 1),
        )
        post_rows = player_damage_rows(
            events,
            port=port,
            start_frame=teleport_frame,
            end_frame=teleport_frame + damage_window,
        )
        if not baseline_rows:
            failures.append(f"evidence profile {profile.id!r} has no baseline damage rows")
        if len(post_rows) < min_rows_after:
            failures.append(
                f"evidence profile {profile.id!r} post-teleport damage rows "
                f"{len(post_rows)} < required {min_rows_after}"
            )
        if baseline_rows and post_rows:
            baseline_damage = float(baseline_rows[-1]["damage_percent"])
            max_post_damage = max(float(row["damage_percent"]) for row in post_rows)
            damage_delta = max_post_damage - baseline_damage
            if damage_delta < min_damage_delta:
                failures.append(
                    f"evidence profile {profile.id!r} damage delta "
                    f"{damage_delta:.3f} < required {min_damage_delta:.3f}"
                )
            if "min_post_damage" in config:
                minimum = float(config["min_post_damage"])
                if max_post_damage < minimum:
                    failures.append(
                        f"evidence profile {profile.id!r} max post damage "
                        f"{max_post_damage:.3f} < required {minimum:.3f}"
                    )
            if "max_baseline_damage" in config:
                maximum = float(config["max_baseline_damage"])
                if baseline_damage > maximum:
                    failures.append(
                        f"evidence profile {profile.id!r} baseline damage "
                        f"{baseline_damage:.3f} > allowed {maximum:.3f}"
                    )

    return {
        "id": profile.id,
        "kind": profile.kind,
        "ok": not failures,
        "failures": failures,
        "stage_slug": stage.slug,
        "slot_index": stage.slot_index,
        "port": port,
        "teleport_action_id": teleport_action_id,
        "teleport_frame": teleport_frame,
        "baseline_window_frames": baseline_window,
        "damage_window_frames": damage_window,
        "baseline_row_count": len(baseline_rows),
        "post_row_count": len(post_rows),
        "baseline_damage_percent": baseline_damage,
        "max_post_damage_percent": max_post_damage,
        "damage_delta": damage_delta,
        "min_damage_delta": min_damage_delta,
        "runtime_requirements": runtime_requirements,
    }


def evaluate_evidence_profiles(
    events: list[dict[str, Any]],
    stage: PackageStage,
    profiles: Iterable[EvidenceProfile],
) -> tuple[list[dict[str, Any]], list[str]]:
    reports: list[dict[str, Any]] = []
    failures: list[str] = []
    for profile in profiles:
        if profile.kind == "damage_delta":
            report = evaluate_damage_delta_evidence(events, stage, profile)
        else:
            report = {
                "id": profile.id,
                "kind": profile.kind,
                "ok": False,
                "failures": [f"unsupported evidence profile kind {profile.kind!r}"],
            }
        reports.append(report)
        if not report.get("ok"):
            failures.extend(str(item) for item in report.get("failures", []))
    return reports, failures


def image_is_meaningful(path: Path) -> bool:
    if not path.is_file():
        return False
    with Image.open(path) as image:
        rgb = image.convert("RGB")
        if rgb.width < 320 or rgb.height < 240:
            return False
        extrema = ImageStat.Stat(rgb.resize((64, 64))).extrema
        return any(high - low >= 8 for low, high in extrema)


def external_runtime_proof_score(payload: Mapping[str, Any]) -> tuple[int, ...]:
    return tuple(
        int(payload.get(key) or 0)
        for key in (
            "load_status",
            "ground_create_count",
            "damage_hazard_active_count",
            "damage_hazard_call_count",
        )
    )


def external_runtime_base_failures(
    proof: Mapping[str, Any], stage: PackageStage
) -> list[str]:
    checks = (
        (proof.get("offsets_present") is True, "runtime offsets are unavailable"),
        (proof.get("ranges_valid") is True, "runtime telemetry ranges are invalid"),
        (proof.get("failure_reason") == 0, "runtime reported a load failure"),
        (
            isinstance(proof.get("load_status"), int)
            and int(proof["load_status"]) >= 5,
            "runtime never reached ground-requested status",
        ),
        (
            proof.get("host_stage_id") == stage.internal_stage_id,
            "runtime host stage ID does not match the package",
        ),
        (isinstance(proof.get("archive"), str), "runtime stage archive is absent"),
        (isinstance(proof.get("host_data"), str), "runtime host data is absent"),
        (isinstance(proof.get("map_head"), str), "runtime map_head is absent"),
        (
            isinstance(proof.get("ground_map_count"), int)
            and int(proof["ground_map_count"]) > 0,
            "runtime created no ground maps",
        ),
    )
    return [message for ok, message in checks if not ok]


def mxdt_runtime_failures(
    proof: Mapping[str, Any], descriptor: Mapping[str, Any]
) -> list[str]:
    mex = proof.get("mex")
    if not isinstance(mex, dict):
        return ["MxDt runtime telemetry is absent"]

    expected_ground_map_count = int(descriptor.get("map_gobj_count") or 0)
    expected_callback_count = int(
        descriptor.get("map_callback_count")
        or descriptor.get("map_gobj_count")
        or 0
    )
    expected_motion_count = int(
        descriptor.get("moving_collision_point_count") or 0
    )
    checks = (
        (mex.get("offsets_present") is True, "MxDt offsets are unavailable"),
        (mex.get("ranges_valid") is True, "MxDt telemetry ranges are invalid"),
        (mex.get("active") is True, "MxDt adapter was not active"),
        (
            mex.get("internal_id") == int(descriptor["source_internal_stage_id"]),
            "MxDt source internal stage ID does not match",
        ),
        (
            mex.get("companion_path") == descriptor["descriptor_source_filename"],
            "MxDt companion path does not match",
        ),
        (
            mex.get("source_stage_filename") == descriptor["source_stage_filename"],
            "MxDt source stage filename does not match",
        ),
        (
            isinstance(mex.get("companion_archive"), str),
            "MxDt companion archive is absent",
        ),
        (isinstance(mex.get("mex_data"), str), "MxDt mexData is absent"),
        (isinstance(mex.get("descriptor"), str), "MxDt descriptor is absent"),
        (
            mex.get("map_callback_mode") in {1, 2},
            "MxDt map callback mode is unsupported",
        ),
        (
            isinstance(mex.get("map_callbacks"), str),
            "MxDt source callback table is absent",
        ),
        (
            isinstance(mex.get("resolved_map_callbacks"), str),
            "MxDt resolved callback table is absent",
        ),
        (
            proof.get("configured_map_count") == expected_ground_map_count
            and proof.get("ground_map_count") == expected_ground_map_count,
            "MxDt source ground map count does not match",
        ),
        # Model/callback rows describe available map kinds, not live instances.
        # Native lifecycle functions can skip dormant rows (Final Destination,
        # Battlefield, Mushroom Kingdom I) or instantiate a row repeatedly
        # (Green Greens). Exact descriptor capacities remain checked above.
        (
            external_stage_telemetry.max_integer([proof], "ground_create_count") > 0,
            "MxDt native lifecycle created no stage objects",
        ),
        (
            external_stage_telemetry.max_integer([proof], "actor_binding_count") > 0,
            "MxDt native lifecycle bound no stage objects",
        ),
        (
            mex.get("map_callback_count") == expected_callback_count,
            "MxDt map callback count does not match",
        ),
        (
            mex.get("moving_collision_count") == expected_motion_count,
            "MxDt moving-collision count does not match",
        ),
        (
            mex.get("unmapped_callback") is None,
            "MxDt runtime contains an unmapped callback",
        ),
    )
    failures = [message for ok, message in checks if not ok]
    if mex.get("map_callback_mode") == 2 and (
        mex.get("direct_callback_count") != mex.get("remapped_callback_count")
    ):
        failures.append("MxDt direct callback table was not fully remapped")
    return failures


def external_runtime_proof(
    events: Iterable[dict[str, Any]], stage: PackageStage
) -> tuple[dict[str, Any] | None, list[str]]:
    if stage.external_stage_id is None:
        return None, []
    failures: list[str] = []
    payloads, candidates = external_runtime_candidate_payloads(events, stage)
    if not payloads:
        return None, ["external-stage runtime telemetry was not observed"]
    expected_kind = stage.external_kind
    if not candidates:
        observed = sorted(
            {
                payload.get("kind")
                for payload in payloads
                if isinstance(payload.get("kind"), int)
            }
        )
        return None, [
            f"external-stage runtime kind {expected_kind} was not observed; got {observed}"
        ]
    proof = dict(max(candidates, key=external_runtime_proof_score))
    failures.extend(external_runtime_base_failures(proof, stage))
    binding_miss_values = [
        int(payload["actor_binding_miss_count"])
        for payload in candidates
        if isinstance(payload.get("actor_binding_miss_count"), int)
        and not isinstance(payload.get("actor_binding_miss_count"), bool)
    ]
    max_binding_misses = max(binding_miss_values, default=0)
    if max_binding_misses > 0:
        failures.append(
            f"runtime reported {max_binding_misses} guarded actor callback binding miss(es)"
        )
    proof["max_actor_binding_miss_count"] = max_binding_misses

    descriptor = stage.runtime_descriptor
    if descriptor is not None:
        failures.extend(mxdt_runtime_failures(proof, descriptor))
    return proof, failures


def visual_state_event_kind(stage: PackageStage) -> str:
    return (
        "meta_stage.visual_state"
        if stage.category == "meta"
        else "external_stage.visual_state"
    )


def summarize_visual_samples(samples: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    nonfinite_samples: list[dict[str, Any]] = []
    nonrendering_nonfinite_samples: list[dict[str, Any]] = []
    visible_pobj_peak = 0
    for sample_index, payload in enumerate(samples):
        sample_nonfinite: list[dict[str, Any]] = []
        sample_nonrendering_nonfinite: list[dict[str, Any]] = []
        sample_visible = 0
        for gobj in runtime_visual_state.stage_gobjs(payload):
            nonfinite_count = gobj.get("nonfinite_world_node_count")
            if isinstance(nonfinite_count, int) and nonfinite_count > 0:
                observation = {
                    "map_id": gobj.get("map_id"),
                    "count": nonfinite_count,
                }
                target = (
                    sample_nonrendering_nonfinite
                    if runtime_visual_state.is_fully_nonrendering(gobj)
                    else sample_nonfinite
                )
                target.append(observation)
            sample_visible += runtime_visual_state.visible_pobj_count(gobj)
        visible_pobj_peak = max(visible_pobj_peak, sample_visible)
        if sample_nonfinite:
            nonfinite_samples.append(
                {"sample_index": sample_index, "gobjs": sample_nonfinite}
            )
        if sample_nonrendering_nonfinite:
            nonrendering_nonfinite_samples.append(
                {
                    "sample_index": sample_index,
                    "gobjs": sample_nonrendering_nonfinite,
                }
            )
    return {
        "nonfinite_samples": nonfinite_samples,
        "nonrendering_nonfinite_samples": nonrendering_nonfinite_samples,
        "visible_pobj_peak": visible_pobj_peak,
    }


def meta_wrapper_integrity_proof(
    events: Iterable[Mapping[str, Any]],
    samples: Iterable[Mapping[str, Any]],
) -> tuple[set[int], list[dict[str, Any]], list[str]]:
    wrapper_map_ids: set[int] = set()
    for payload in event_payloads(events, "meta_stage.runtime"):
        if payload.get("active") is not True:
            continue
        bindings = payload.get("component_bindings")
        if not isinstance(bindings, list):
            continue
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            locator = binding.get("visual_wrapper_locator")
            map_id = locator.get("map_id") if isinstance(locator, dict) else None
            if isinstance(map_id, int) and map_id >= 0:
                wrapper_map_ids.add(map_id)

    failures: list[str] = []
    route_violations: list[dict[str, Any]] = []
    sample_rows = list(samples)
    for map_id in sorted(wrapper_map_ids):
        observations: list[dict[str, Any]] = []
        for sample_index, payload in enumerate(sample_rows):
            for gobj in runtime_visual_state.stage_gobjs(payload):
                if gobj.get("map_id") != map_id:
                    continue
                flags = gobj.get("ground_flags_11")
                observations.append(
                    {
                        "sample_index": sample_index,
                        "ground_flags_11": flags,
                        "visible_pobj_count": gobj.get("visible_pobj_count"),
                    }
                )
                if isinstance(flags, int) and flags & 0xE0:
                    route_violations.append(
                        {
                            "map_id": map_id,
                            "sample_index": sample_index,
                            "ground_flags_11": flags,
                        }
                    )
        if not observations:
            failures.append(f"meta-stage wrapper map {map_id} was not instantiated")
        elif not any(
            isinstance(item.get("visible_pobj_count"), int)
            and item["visible_pobj_count"] > 0
            for item in observations
        ):
            failures.append(f"meta-stage wrapper map {map_id} has no visible geometry")

    if not wrapper_map_ids:
        failures.append("meta-stage runtime reported no visual wrapper locators")
    if route_violations:
        failures.append(
            "meta-stage wrapper map camera route does not match the gameplay camera"
        )
    return wrapper_map_ids, route_violations, failures


def external_actor_canary_proof(
    events: Iterable[Mapping[str, Any]],
    samples: Iterable[Mapping[str, Any]],
    stage: PackageStage,
) -> tuple[dict[str, Any] | None, list[str]]:
    if stage.external_stage_id not in EXTERNAL_VISUAL_ACTOR_CANARIES:
        return None, []

    config = EXTERNAL_VISUAL_ACTOR_CANARIES[stage.external_stage_id]
    map_id = int(config["map_id"])
    minimum_visible = int(config["minimum_visible_pobjs"])
    observations = [
        {
            "sample_index": sample_index,
            "visible_pobj_count": gobj.get("visible_pobj_count"),
            "nonfinite_world_node_count": gobj.get("nonfinite_world_node_count"),
        }
        for sample_index, payload in enumerate(samples)
        for gobj in runtime_visual_state.stage_gobjs(payload)
        if gobj.get("map_id") == map_id
    ]
    activated = any(
        isinstance(item.get("visible_pobj_count"), int)
        and item["visible_pobj_count"] >= minimum_visible
        for item in observations
    )
    quarantined = any(
        runtime_row_quarantines_map_id(payload, map_id)
        for payload in event_payloads(events, "external_stage.runtime")
    )
    proof = {
        "label": config["label"],
        "map_id": map_id,
        "activated": activated,
        "quarantined": quarantined,
        "observations": observations,
    }
    if activated or (
        config.get("allow_runtime_quarantine") is True and quarantined
    ):
        return proof, []
    return proof, [
        f"{config['label']} map {map_id} neither became visibly active "
        "nor reported its explicit runtime quarantine"
    ]


def runtime_visual_integrity_proof(
    events: list[dict[str, Any]],
    stage: PackageStage,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate render-tree state without depending on exact screenshot pixels."""
    if stage.category == "original":
        return None, []

    event_kind = visual_state_event_kind(stage)
    samples = event_payloads(events, event_kind)
    if not samples:
        return {
            "event_kind": event_kind,
            "sample_count": 0,
            "nonfinite_sample_count": 0,
            "nonfinite_samples": [],
            "nonrendering_nonfinite_sample_count": 0,
            "nonrendering_nonfinite_samples": [],
            "visible_pobj_peak": 0,
            "wrapper_map_ids": [],
            "wrapper_route_violations": [],
        }, [f"{event_kind} telemetry is absent"]

    summary = summarize_visual_samples(samples)
    failures: list[str] = []
    nonfinite_samples = summary["nonfinite_samples"]
    if nonfinite_samples:
        failures.append(
            f"{event_kind} reported renderable non-finite world transforms in "
            f"{len(nonfinite_samples)} sample(s)"
        )
    if summary["visible_pobj_peak"] <= 0:
        failures.append(f"{event_kind} reported no visible stage geometry")

    wrapper_map_ids: set[int] = set()
    wrapper_route_violations: list[dict[str, Any]] = []
    actor_canary = None
    if stage.category == "meta":
        wrapper_map_ids, wrapper_route_violations, wrapper_failures = (
            meta_wrapper_integrity_proof(events, samples)
        )
        failures.extend(wrapper_failures)
    else:
        actor_canary, actor_failures = external_actor_canary_proof(
            events, samples, stage
        )
        failures.extend(actor_failures)

    nonrendering_samples = summary["nonrendering_nonfinite_samples"]
    proof = {
        "event_kind": event_kind,
        "sample_count": len(samples),
        "nonfinite_sample_count": len(nonfinite_samples),
        "nonfinite_samples": nonfinite_samples,
        "nonrendering_nonfinite_sample_count": len(nonrendering_samples),
        "nonrendering_nonfinite_samples": nonrendering_samples,
        "visible_pobj_peak": summary["visible_pobj_peak"],
        "wrapper_map_ids": sorted(wrapper_map_ids),
        "wrapper_route_violations": wrapper_route_violations,
        "actor_canary": actor_canary,
    }
    return proof, failures


def visual_state_visible_pobj_count(event: Mapping[str, Any]) -> int:
    payload = event.get("payload")
    if not isinstance(payload, Mapping):
        return 0
    stage_gobjs = payload.get("stage_gobjs")
    if not isinstance(stage_gobjs, list):
        return 0
    return sum(
        int(gobj["visible_pobj_count"])
        for gobj in stage_gobjs
        if isinstance(gobj, Mapping)
        and isinstance(gobj.get("visible_pobj_count"), int)
        and not isinstance(gobj.get("visible_pobj_count"), bool)
        and int(gobj["visible_pobj_count"]) > 0
    )


def screenshot_runtime_readiness_proof(
    events: list[dict[str, Any]],
    scenario: Mapping[str, Any],
    stage: PackageStage,
) -> tuple[dict[str, Any] | None, list[str]]:
    if stage.category == "original":
        return None, []

    event_kind = visual_state_event_kind(stage)
    ready_events = [
        event
        for event in events
        if event.get("kind") == event_kind
        and isinstance(event.get("frame"), int)
        and visual_state_visible_pobj_count(event) > 0
        and (
            stage.category != "imported"
            or not isinstance(event.get("payload"), Mapping)
            or event["payload"].get("custom_stage_sss_slot") in (
                None,
                stage.slot_index,
            )
        )
    ]
    first_ready_frame = min(
        (int(event["frame"]) for event in ready_events),
        default=None,
    )
    requested_by_action: dict[str, int] = {}
    for event in events:
        if event.get("kind") != "screenshot.requested":
            continue
        frame = event.get("frame")
        payload = event.get("payload")
        if not isinstance(frame, int) or not isinstance(payload, Mapping):
            continue
        action_id = payload.get("action_id")
        if isinstance(action_id, str):
            requested_by_action[action_id] = frame

    gameplay_actions = [
        action
        for action in scenario.get("actions", [])
        if isinstance(action, Mapping)
        and action.get("type") == "screenshot"
        and stage_visual_oracle.is_gameplay_screenshot(Path(str(action.get("path", ""))))
    ]
    failures: list[str] = []
    captures: list[dict[str, Any]] = []
    if first_ready_frame is None:
        failures.append(f"{event_kind} never reported visible stage geometry")
    for action in gameplay_actions:
        action_id = action.get("id")
        request_frame = (
            requested_by_action.get(action_id)
            if isinstance(action_id, str)
            else None
        )
        ready_before_capture = (
            first_ready_frame is not None
            and request_frame is not None
            and request_frame >= first_ready_frame
        )
        captures.append(
            {
                "action_id": action_id,
                "request_frame": request_frame,
                "ready_before_capture": ready_before_capture,
            }
        )
        if not isinstance(action_id, str):
            failures.append("gameplay screenshot action has no id")
        elif request_frame is None:
            failures.append(
                f"gameplay screenshot {action_id!r} has no screenshot.requested event"
            )
        elif first_ready_frame is not None and request_frame < first_ready_frame:
            failures.append(
                f"gameplay screenshot {action_id!r} was requested at frame "
                f"{request_frame} before visible stage geometry at frame "
                f"{first_ready_frame}"
            )

    proof = {
        "event_kind": event_kind,
        "first_ready_frame": first_ready_frame,
        "ready_sample_count": len(ready_events),
        "captures": captures,
    }
    return proof, failures


def evaluate_stage_result(
    result: dict[str, Any],
    *,
    scenario: dict[str, Any],
    stage: PackageStage | None = None,
    evidence_profiles: Iterable[EvidenceProfile] = (),
    require_visual_integrity: bool = False,
    require_screenshot_integrity: bool = False,
) -> dict[str, Any]:
    failures: list[str] = []
    if result.get("status") != "ok":
        failures.append(f"scenario status is {result.get('status')!r}")
    assertions = [item for item in result.get("assertions", []) if isinstance(item, dict)]
    if not assertions or any(item.get("ok") is not True for item in assertions):
        failures.append("scenario assertions did not all pass")

    archive = result.get("events_archive_path")
    archive_path = Path(str(archive)) if archive else Path()
    events, event_parse_failures = load_events(archive_path)
    failures.extend(event_parse_failures)
    if not any(event_reached_results(event) for event in events):
        failures.append("VS Results scene was not observed")
    reset_proof: dict[str, Any] | None = None
    stop_proof: dict[str, Any] | None = None
    cpu_exceptions = [event for event in events if event.get("kind") == "cpu.exception"]
    invalid_accesses = [
        event for event in events if event.get("kind") == "memory.invalid_access"
    ]
    if cpu_exceptions:
        failures.append(f"{len(cpu_exceptions)} CPU exception event(s) observed")
    if invalid_accesses:
        failures.append(f"{len(invalid_accesses)} invalid memory event(s) observed")
    runtime_proof = None
    visual_integrity_proof = None
    screenshot_runtime_readiness = None
    evidence_reports: list[dict[str, Any]] = []
    if stage is not None:
        reset_proof, reset_failures = fresh_runtime_reset_proof(events)
        failures.extend(reset_failures)
        stop_proof, stop_failures = post_results_stop_proof(events)
        failures.extend(stop_failures)
        runtime_proof, runtime_failures = external_runtime_proof(events, stage)
        failures.extend(runtime_failures)
        if require_visual_integrity:
            visual_integrity_proof, visual_integrity_failures = (
                runtime_visual_integrity_proof(events, stage)
            )
            failures.extend(visual_integrity_failures)
        if require_screenshot_integrity:
            screenshot_runtime_readiness, readiness_failures = (
                screenshot_runtime_readiness_proof(events, scenario, stage)
            )
            failures.extend(readiness_failures)
        evidence_reports, evidence_failures = evaluate_evidence_profiles(
            events,
            stage,
            evidence_profiles,
        )
        failures.extend(evidence_failures)

    screenshot_paths = [
        Path(str(action["path"]))
        for action in scenario.get("actions", [])
        if isinstance(action, dict) and action.get("type") == "screenshot"
    ]
    bad_screenshots = [str(path) for path in screenshot_paths if not image_is_meaningful(path)]
    if bad_screenshots:
        failures.append(f"{len(bad_screenshots)} screenshot(s) missing or visually blank")
    screenshot_integrity = None
    if require_screenshot_integrity:
        gameplay_paths = [
            path for path in screenshot_paths
            if stage_visual_oracle.is_gameplay_screenshot(path)
        ]
        screenshot_reports = [
            stage_visual_oracle.analyze_gameplay_screenshot(path)
            for path in gameplay_paths
        ]
        passed = sum(report.get("ok") is True for report in screenshot_reports)
        minimum = len(gameplay_paths)
        screenshot_integrity = {
            "ok": bool(gameplay_paths) and passed >= minimum,
            "minimum_passes": minimum,
            "passed": passed,
            "total": len(gameplay_paths),
            "screenshots": screenshot_reports,
        }
        if not gameplay_paths:
            failures.append("visual catalog run has no gameplay screenshots")
        elif passed < minimum:
            failures.append(
                f"only {passed}/{len(gameplay_paths)} gameplay screenshot(s) "
                "contain visible foreground stage structure; every requested "
                "gameplay screenshot must pass"
            )
    return {
        "ok": not failures,
        "failures": failures,
        "events_archive_path": str(archive_path) if archive else None,
        "results_reached": any(event_reached_results(event) for event in events),
        "fresh_runtime_reset_proof": reset_proof,
        "post_results_stop_proof": stop_proof,
        "cpu_exception_count": len(cpu_exceptions),
        "invalid_memory_access_count": len(invalid_accesses),
        "external_runtime_proof": runtime_proof,
        "visual_integrity_proof": visual_integrity_proof,
        "screenshot_runtime_readiness": screenshot_runtime_readiness,
        "evidence": evidence_reports,
        "screenshots": [str(path) for path in screenshot_paths],
        "bad_screenshots": bad_screenshots,
        "screenshot_integrity": screenshot_integrity,
    }


def run_scenario(
    *,
    scenario_path: Path,
    iso: Path,
    offsets: Path,
    dolphin: Path,
    timeout_seconds: int,
    graphics_profile: str,
) -> tuple[dict[str, Any], subprocess.CompletedProcess[str]]:
    command = [
        str(ROOT / "tools/dolphin_agent.py"),
        "run-scenario",
        "--scenario",
        str(scenario_path),
        "--iso",
        str(iso),
        "--offsets",
        str(offsets),
        "--dolphin",
        str(dolphin),
        "--platform",
        "headless",
        "--timeout",
        str(timeout_seconds),
        "--graphics-profile",
        graphics_profile,
    ]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        payload = {
            "status": "runner_error",
            "stdout": completed.stdout[-4000:],
            "stderr": completed.stderr[-4000:],
        }
    if not isinstance(payload, dict):
        payload = {"status": "runner_error", "payload": payload}
    return payload, completed


def paste_thumbnail(
    canvas: Image.Image,
    path: Path,
    *,
    box: tuple[int, int, int, int],
) -> bool:
    if not path.is_file():
        return False
    left, top, right, bottom = box
    with Image.open(path) as source:
        image = source.convert("RGB")
    image.thumbnail((right - left, bottom - top))
    x = left + (right - left - image.width) // 2
    y = top + (bottom - top - image.height) // 2
    canvas.paste(image, (x, y))
    return True


def make_contact_sheet(runs: Iterable[dict[str, Any]], output_path: Path) -> None:
    tile_width = 720
    image_height = 250
    label_height = 48
    tiles: list[Image.Image] = []
    for run in runs:
        screenshots = [Path(path) for path in run.get("screenshots", [])]
        chosen = screenshots[-2:] if len(screenshots) >= 2 else screenshots
        strip = Image.new("RGB", (tile_width, image_height), (32, 0, 0))
        for index, path in enumerate(chosen[:2]):
            left = index * (tile_width // 2)
            paste_thumbnail(
                strip,
                path,
                box=(left, 0, left + tile_width // 2, image_height),
            )
        tile = Image.new("RGB", (tile_width, label_height + image_height), (18, 18, 18))
        draw = ImageDraw.Draw(tile)
        marker = "OK" if run.get("ok") else "FAIL"
        draw.text(
            (10, 14),
            f"{marker} slot {run.get('slot_index'):02d} {run.get('name')} "
            f"({run.get('category')}, run {run.get('repetition')})",
            fill=(245, 245, 245),
        )
        tile.paste(strip, (0, label_height))
        tiles.append(tile)
    if not tiles:
        return
    columns = min(2, len(tiles))
    rows = (len(tiles) + columns - 1) // columns
    sheet = Image.new(
        "RGB",
        (columns * tile_width, rows * (label_height + image_height)),
        (0, 0, 0),
    )
    for index, tile in enumerate(tiles):
        sheet.paste(
            tile,
            ((index % columns) * tile_width, (index // columns) * tile.height),
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path)


def make_gameplay_contact_sheet(
    runs: Iterable[dict[str, Any]], output_path: Path
) -> None:
    entries: list[tuple[dict[str, Any], Path]] = []
    for run in runs:
        for raw_path in run.get("screenshots", []):
            path = Path(str(raw_path))
            if stage_visual_oracle.is_gameplay_screenshot(path):
                entries.append((run, path))
    if not entries:
        return

    columns = min(6, len(entries))
    tile_width = 320
    image_height = 264
    label_height = 24
    tile_height = image_height + label_height
    rows = (len(entries) + columns - 1) // columns
    sheet = Image.new(
        "RGB",
        (columns * tile_width, rows * tile_height),
        (15, 15, 15),
    )
    draw = ImageDraw.Draw(sheet)
    for index, (run, path) in enumerate(entries):
        column = index % columns
        row = index // columns
        phase = path.stem.rsplit("-", 1)[-1]
        draw.text(
            (column * tile_width + 4, row * tile_height + 5),
            f"{run.get('slot_index'):02d} {run.get('name')} {phase}",
            fill=(245, 245, 245),
        )
        paste_thumbnail(
            sheet,
            path,
            box=(
                column * tile_width,
                row * tile_height + label_height,
                (column + 1) * tile_width,
                (row + 1) * tile_height,
            ),
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path)


def selected_inventory(stages: list[PackageStage], requested: set[str]) -> list[PackageStage]:
    if not requested:
        return stages
    selected = [
        stage
        for stage in stages
        if {str(stage.slot_index), stage.slug, stage.name, slug(stage.slug)} & requested
    ]
    if not selected:
        raise ValueError("no requested stage matched the package inventory")
    return selected


def stage_repetition_plan(
    stage: PackageStage,
    *,
    repetitions: int,
    imported_repetitions: int,
    teardown_stress_repetitions: int,
) -> list[str]:
    base = max(repetitions, imported_repetitions if stage.category == "imported" else 1)
    purposes = ["primary"] * base
    if stage.category == "imported":
        purposes.extend(["teardown_stress"] * teardown_stress_repetitions)
    return purposes


def planned_run_count(
    stages: Iterable[PackageStage],
    *,
    repetitions: int,
    imported_repetitions: int,
    teardown_stress_repetitions: int,
) -> int:
    return sum(
        len(
            stage_repetition_plan(
                stage,
                repetitions=repetitions,
                imported_repetitions=imported_repetitions,
                teardown_stress_repetitions=teardown_stress_repetitions,
            )
        )
        for stage in stages
    )


def run_catalog(args: argparse.Namespace) -> dict[str, Any]:
    manifest_path = args.manifest.expanduser().resolve()
    manifest = load_json(manifest_path)
    stages = selected_inventory(package_stage_inventory(manifest), set(args.stage))
    stock_count = runtime_stock_count(manifest)
    evidence_profiles = load_evidence_specs(args.evidence_spec)
    output_dir = args.output_dir.expanduser().resolve()
    graphics_profile = "functional" if args.functional_only else "visual"
    provenance = {
        "iso": file_provenance(args.iso),
        "offsets": file_provenance(args.offsets),
        "manifest": file_provenance(manifest_path),
        "dolphin": file_provenance(args.dolphin),
    }
    scenario_dir = output_dir / "scenarios"
    screenshot_dir = output_dir / "screenshots"
    scenario_dir.mkdir(parents=True, exist_ok=True)
    screenshot_dir.mkdir(parents=True, exist_ok=True)

    runs: list[dict[str, Any]] = []
    planned_runs = planned_run_count(
        stages,
        repetitions=args.repetitions,
        imported_repetitions=args.imported_repetitions,
        teardown_stress_repetitions=args.teardown_stress_repetitions,
    )
    for stage in stages:
        stage_evidence_profiles = evidence_profiles_for_stage(stage, evidence_profiles)
        repetition_purposes = stage_repetition_plan(
            stage,
            repetitions=args.repetitions,
            imported_repetitions=args.imported_repetitions,
            teardown_stress_repetitions=args.teardown_stress_repetitions,
        )
        for repetition, run_purpose in enumerate(repetition_purposes, start=1):
            run_screenshot_dir = screenshot_dir / f"run-{repetition}"
            run_screenshot_dir.mkdir(parents=True, exist_ok=True)
            scenario = scenario_for_stage(
                stage,
                stock_count=stock_count,
                screenshot_dir=run_screenshot_dir,
                timeout_seconds=args.timeout_seconds,
                evidence_profiles=stage_evidence_profiles,
                capture_screenshots=not args.functional_only,
            )
            scenario_path = scenario_dir / (
                f"{stage.slot_index:02d}-{slug(stage.slug)}-run-{repetition}.json"
            )
            scenario_path.write_text(json.dumps(scenario, indent=2, sort_keys=True) + "\n")
            print(
                f"[{len(runs) + 1}] slot {stage.slot_index:02d} {stage.name} "
                f"({stage.category}, run {repetition}, {run_purpose})",
                file=sys.stderr,
                flush=True,
            )
            result, completed = run_scenario(
                scenario_path=scenario_path,
                iso=args.iso.expanduser().resolve(),
                offsets=args.offsets.expanduser().resolve(),
                dolphin=args.dolphin.expanduser().resolve(),
                timeout_seconds=args.timeout_seconds,
                graphics_profile=graphics_profile,
            )
            evaluation = evaluate_stage_result(
                result,
                scenario=scenario,
                stage=stage,
                evidence_profiles=stage_evidence_profiles,
                require_visual_integrity=True,
                require_screenshot_integrity=not args.functional_only,
            )
            runs.append(
                {
                    "name": stage.name,
                    "slug": stage.slug,
                    "category": stage.category,
                    "slot_index": stage.slot_index,
                    "repetition": repetition,
                    "run_purpose": run_purpose,
                    "fresh_runtime": True,
                    "evidence_profile_ids": [
                        profile.id for profile in stage_evidence_profiles
                    ],
                    "ok": evaluation["ok"],
                    "failures": evaluation["failures"],
                    "status": result.get("status"),
                    "returncode": completed.returncode,
                    "scenario_path": str(scenario_path),
                    "result_path": result.get("result_path"),
                    **evaluation,
                }
            )
            report_path = output_dir / "report.json"
            report_path.write_text(
                json.dumps(
                    {
                        "schema": "melee.stage_match_completion_catalog/v1",
                        "ok": all(run["ok"] for run in runs),
                        "complete": False,
                        "iso": str(args.iso.expanduser().resolve()),
                        "manifest": str(manifest_path),
                        "stock_count": stock_count,
                        "planned_run_count": planned_runs,
                        "fresh_runtime_per_run": True,
                        "functional_only": args.functional_only,
                        "graphics_profile": graphics_profile,
                        "provenance": provenance,
                        "repetition_config": {
                            "repetitions": args.repetitions,
                            "imported_repetitions": args.imported_repetitions,
                            "teardown_stress_repetitions": args.teardown_stress_repetitions,
                        },
                        "runs": runs,
                    },
                    indent=2,
                    sort_keys=True,
                )
                + "\n"
            )
            if args.fail_fast and not evaluation["ok"]:
                break
        if args.fail_fast and runs and not runs[-1]["ok"]:
            break

    contact_sheet = output_dir / "contact-sheet.png"
    make_contact_sheet(runs, contact_sheet)
    gameplay_contact_sheet = output_dir / "all-gameplay-contact-sheet.png"
    make_gameplay_contact_sheet(runs, gameplay_contact_sheet)
    report = {
        "schema": "melee.stage_match_completion_catalog/v1",
        "ok": all(run["ok"] for run in runs),
        "complete": len(runs) == planned_runs,
        "iso": str(args.iso.expanduser().resolve()),
        "offsets": str(args.offsets.expanduser().resolve()),
        "manifest": str(manifest_path),
        "stock_count": stock_count,
        "stage_count": len(stages),
        "run_count": len(runs),
        "planned_run_count": planned_runs,
        "fresh_runtime_per_run": True,
        "functional_only": args.functional_only,
        "graphics_profile": graphics_profile,
        "provenance": provenance,
        "repetition_config": {
            "repetitions": args.repetitions,
            "imported_repetitions": args.imported_repetitions,
            "teardown_stress_repetitions": args.teardown_stress_repetitions,
        },
        "imported_repetitions": args.imported_repetitions,
        "evidence_spec_count": len(args.evidence_spec),
        "evidence_profile_count": len(evidence_profiles),
        "contact_sheet": str(contact_sheet),
        "gameplay_contact_sheet": (
            str(gameplay_contact_sheet) if gameplay_contact_sheet.is_file() else None
        ),
        "runs": runs,
    }
    (output_dir / "report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n"
    )
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", type=Path, default=DEFAULT_ISO)
    parser.add_argument("--offsets", type=Path, default=DEFAULT_OFFSETS)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--dolphin", type=Path, default=DEFAULT_DOLPHIN)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--timeout-seconds", type=int, default=120)
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--imported-repetitions", type=int, default=1)
    parser.add_argument("--teardown-stress-repetitions", type=int, default=0)
    parser.add_argument("--evidence-spec", type=Path, action="append", default=[])
    parser.add_argument("--stage", action="append", default=[])
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument(
        "--functional-only",
        action="store_true",
        help=(
            "Run lifecycle, Results, and memory-safety checks without screenshot "
            "actions. Intended for Null-backend catalog sweeps; visual validation "
            "remains a separate required pass."
        ),
    )
    args = parser.parse_args(argv)
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    if args.imported_repetitions < 1:
        parser.error("--imported-repetitions must be positive")
    if args.teardown_stress_repetitions < 0:
        parser.error("--teardown-stress-repetitions must be non-negative")
    return args


def main(argv: list[str] | None = None) -> int:
    report = run_catalog(parse_args(argv))
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["ok"] and report["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
