#!/usr/bin/env -S uv run python
"""Agent-facing Dolphin harness for headless Melee automation."""

from __future__ import annotations

import argparse
import copy
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from tools import build_meta_stage_runtime_actions
    from tools import build_stage_iso
    from tools import custom_sss_layout
    from tools import external_stage_telemetry
    from tools import harness_events
    from tools import melee_iso
    from tools import stage_visual_oracle
    from tools import verify_moving_platform_runtime
    from tools import verify_custom_sss_visuals
    from tools import verify_ingame_editor_freeze
    from tools import verify_ingame_editor_reentry
    from tools import verify_meta_stage_runtime
    from tools import verify_meta_stage_platform_motion
    from tools import verify_stage_landing_visuals
    from tools import verify_stage_select_navigation
    from tools import verify_stage_runtime_collision
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import build_meta_stage_runtime_actions  # type: ignore
    import build_stage_iso  # type: ignore
    import custom_sss_layout  # type: ignore
    import external_stage_telemetry  # type: ignore
    import harness_events  # type: ignore
    import melee_iso  # type: ignore
    import stage_visual_oracle  # type: ignore
    import verify_moving_platform_runtime  # type: ignore
    import verify_custom_sss_visuals  # type: ignore
    import verify_ingame_editor_freeze  # type: ignore
    import verify_ingame_editor_reentry  # type: ignore
    import verify_meta_stage_runtime  # type: ignore
    import verify_meta_stage_platform_motion  # type: ignore
    import verify_stage_landing_visuals  # type: ignore
    import verify_stage_select_navigation  # type: ignore
    import verify_stage_runtime_collision  # type: ignore


DEFAULT_FPS = 60.0
U8_MAX = 0xFF
U32_MAX = 0xFFFFFFFF
PIPE_NAMES = ("bot", "bot2", "bot3", "bot4")
INPUT_PROFILES = ("pipe", "keyboard", "adapter")
INPUT_BATCH_SCHEMA = "melee.dolphin.inputs/v2"
ACTION_BATCH_SCHEMA = "melee.dolphin.action/v1"
MANUAL_LAUNCH_RECEIPT_SCHEMA = "melee.dolphin.manual_launch/v1"
MANUAL_LAUNCH_LIVE_SCHEMA = "melee.dolphin.manual_launch_live/v1"
DOLPHIN_LAUNCH_PROFILE_SCHEMA = "melee.dolphin.launch_profile/v1"
SCENARIO_RESULT_SCHEMA = "melee.dolphin.scenario_result/v1"
MELEE_GCI_SAVE_PATTERN = "*-GALE-*.gci"
STAGE_EDITOR_GCI_SAVE_PATTERN = "*-*-MeleeStageBuilder.gci"
MELEE_GCI_SOURCE_GAME_CODE = b"GALE"
DEFAULT_MELEE_GAME_ID = "GALE01"
SUPPORTED_SCENARIO_ACTION_TYPES = {
    "fighter_teleport",
    "guest_write",
    "input",
    "load_state",
    "meta_stage_bundle",
    "savestate",
    "screenshot",
    "stop",
    "video_start",
    "video_stop",
}
SCENARIO_KEYS = {
    "actions",
    "assertions",
    "boot",
    "calibration_sources",
    "completion_grace_seconds",
    "description",
    "exit_when_complete",
    "manifest_stage_targets",
    "timeout_seconds",
}
ACTION_COMMON_KEYS = {"at", "id", "manifest_stage", "type"}
ACTION_KEYS_BY_KIND = {
    "fighter_teleport": ACTION_COMMON_KEYS
    | {
        "clear_velocity",
        "platform_line_id",
        "platform_motion_index",
        "platform_x_offset",
        "platform_y_offset",
        "port",
        "set_air",
        "x",
        "y",
        "z",
    },
    "guest_write": ACTION_COMMON_KEYS
    | {
        "address",
        "manifest_stage_cursor_snap",
        "manifest_stage_select",
        "offset",
        "size",
        "symbol",
        "value",
        "writes",
    },
    "input": ACTION_COMMON_KEYS | {"entries", "pad", "steps", "transport"},
    "load_state": ACTION_COMMON_KEYS | {"path"},
    "meta_stage_bundle": ACTION_COMMON_KEYS
    | {
        "buffer_size",
        "bundle",
        "populate_sss",
        "sss_physical_stage_id",
        "sss_start_slot",
        "stage_index",
    },
    "savestate": ACTION_COMMON_KEYS | {"path"},
    "screenshot": ACTION_COMMON_KEYS | {"path"},
    "stop": ACTION_COMMON_KEYS,
    "video_start": ACTION_COMMON_KEYS | {"format", "mode", "path"},
    "video_stop": ACTION_COMMON_KEYS,
}
PATH_REQUIRED_ACTION_TYPES = {"load_state", "savestate", "screenshot"}
OUTPUT_PATH_ACTION_TYPES = {"savestate", "screenshot", "video_start"}
BOOT_PATH_FIELDS = {"dolphin", "iso", "load_state", "offsets", "package_summary"}
BOOT_KEYS = BOOT_PATH_FIELDS | {
    "config",
    "fresh_stage_editor_card",
    "manual_external_iso",
    "visual_keepalive_interval_frames",
}
SUPPORTED_SCENARIO_ASSERTION_TYPES = {
    "custom_sss_visual",
    "external_stage_visual",
    "ingame_editor_freeze",
    "ingame_editor_reentry",
    "match_survival",
    "meta_stage_platform_motion",
    "meta_stage_runtime",
    "meta_stage_sss_selection",
    "moving_platform_runtime",
    "player_state_window",
    "spawn_positions",
    "stage_landing_visual",
    "stage_visual_sequence",
    "stage_runtime_collision",
    "stage_select_navigation",
}
ASSERTION_COMMON_KEYS = {"id", "type"}
ASSERTION_KEYS_BY_KIND = {
    "custom_sss_visual": ASSERTION_COMMON_KEYS
    | {
        "allow_hidden_slots",
        "color_distance_threshold",
        "debug_overlay",
        "package_summary",
        "require_cursor_alignment",
        "require_icon_style",
        "require_menu_metadata",
        "require_metadata_telemetry",
        "require_selected_name",
        "require_telemetry",
        "require_thumbnail_exact",
        "screenshot",
        "selected_slot",
        "visible_count",
    },
    "external_stage_visual": ASSERTION_COMMON_KEYS
    | {
        "min_rows",
        "min_total_visible_pobj_count",
        "required_maps",
        "scene_key",
    },
    "ingame_editor_freeze": ASSERTION_COMMON_KEYS
    | {
        "max_match_frames_before_freeze",
        "max_request_frames_before_freeze",
        "min_observed_frames",
        "require_final_event",
    },
    "ingame_editor_reentry": ASSERTION_COMMON_KEYS
    | {
        "minimum_clone_count",
        "minimum_reentry_count",
        "require_stock_pause",
    },
    "match_survival": ASSERTION_COMMON_KEYS
    | {
        "custom_stage_dat_path",
        "custom_stage_sss_slot",
        "internal_stage_id",
        "manifest_stage",
        "max_abs_position",
        "min_match_rows",
        "min_player_rows",
        "min_stage_sfx_call_count",
        "min_bridged_stage_sfx_count",
        "min_actor_proc_call_count",
        "min_actor_sanitize_count",
        "min_actor_quarantine_count",
        "expected_actor_binding_miss_count",
        "expected_last_stage_sfx_id",
        "expected_last_sanitized_map_id",
        "expected_last_quarantined_map_id",
        "required_quarantined_map_ids",
        "package_summary",
        "require_stage_identity_latched",
        "required_player_ports",
        "scene_key",
        "stage_key",
        "stage_select_load_id",
    },
    "meta_stage_runtime": ASSERTION_COMMON_KEYS
    | {
        "build_summary",
        "expected_component_count",
        "expected_line_count",
        "expected_collision_joint_count",
        "expected_collision_line_count",
        "expected_collision_vertex_count",
        "expected_motion_count",
        "expected_respawn_count",
        "expected_spawn_count",
        "binding_float_tolerance",
        "metadata_float_tolerance",
        "min_binding_sample_count",
        "min_visual_sample_count",
        "min_rows",
        "require_active",
        "require_binding_sample",
        "require_collision_installed",
        "require_metadata_application",
        "require_motion_binding",
        "require_package_header_valid",
        "stage_id",
        "stage_index",
    },
    "meta_stage_platform_motion": ASSERTION_COMMON_KEYS
    | {
        "authored_tolerance",
        "component_id",
        "expected_authored_end",
        "expected_authored_start",
        "expected_player_character_kind",
        "expected_visual_pobj_count",
        "expected_wrapper_child_index",
        "expected_wrapper_map_id",
        "max_y_span",
        "min_applied_count",
        "min_player_contact_rows",
        "min_player_contact_span_frames",
        "min_rows",
        "min_y_span",
        "motion_index",
        "player_contact_frame_tolerance",
        "player_min_delta",
        "player_port",
        "require_player_contact",
        "require_visual_alignment",
        "require_visual_world_bounds",
        "required_player_x_span",
        "required_x_span",
        "selected_stage_index",
        "visual_alignment_tolerance",
        "visual_bounds_tolerance",
    },
    "meta_stage_sss_selection": ASSERTION_COMMON_KEYS
    | {
        "expected_meta_stage_index",
        "menu_key",
        "min_stage_select_rows",
        "require_metadata",
        "require_selected_state",
        "selected_slot",
        "visible_count",
    },
    "spawn_positions": ASSERTION_COMMON_KEYS
    | {
        "custom_stage_dat_path",
        "custom_stage_sss_slot",
        "expected_positions",
        "frame_window",
        "internal_stage_id",
        "max_abs_position",
        "package_summary",
        "ports",
        "require_stage_identity_latched",
        "scene_key",
        "stage_json",
        "stage_key",
        "stage_select_load_id",
        "start_after_match_frames",
        "tolerance",
        "x_tolerance",
        "y_tolerance",
    },
    "player_state_window": ASSERTION_COMMON_KEYS
    | {
        "action_state",
        "custom_stage_dat_path",
        "custom_stage_sss_slot",
        "damage_percent",
        "end_frame",
        "floor_component_index",
        "floor_clone_slot",
        "floor_flags",
        "floor_index",
        "floor_index_any",
        "floor_joint_index",
        "floor_material",
        "floor_package_line_index",
        "frame_window",
        "ground_or_air",
        "ground_or_air_key",
        "internal_stage_id",
        "manifest_stage",
        "max_abs_position",
        "max_damage_percent",
        "max_speed",
        "max_frame_gap",
        "min_abs_floor_normal_x",
        "min_consecutive_rows",
        "min_damage_percent",
        "min_matched_span_frames",
        "min_rows",
        "package_summary",
        "port",
        "require_floor_clone",
        "require_match_identity_stable",
        "require_stage_identity_latched",
        "scene_key",
        "stage_key",
        "stage_select_load_id",
        "start_after_match_frames",
        "start_frame",
        "tolerance",
        "x",
        "x_tolerance",
        "y",
        "y_tolerance",
    },
    "stage_landing_visual": ASSERTION_COMMON_KEYS
    | {
        "probe_port",
        "targets",
    },
    "stage_visual_sequence": ASSERTION_COMMON_KEYS
    | {
        "min_distinct_images",
        "min_pair_delta",
        "require_all_distinct",
        "require_foreground_each",
        "screenshots",
    },
    "stage_select_navigation": ASSERTION_COMMON_KEYS
    | {
        "custom_stage_dat_path",
        "dat_path",
        "exact_path",
        "expected_internal_stage_id",
        "expected_path",
        "expected_stage_key",
        "expected_stage_select_load_id",
        "internal_stage_id",
        "match_scene_key",
        "menu_key",
        "min_match_rows",
        "min_player_rows",
        "package_summary",
        "require_normal_hover",
        "require_stage_identity_latched",
        "required_player_ports",
        "selected_slot",
        "stage_key",
        "stage_select_load_id",
        "visible_count",
        "visible_slots",
    },
    "moving_platform_runtime": ASSERTION_COMMON_KEYS
    | {
        "expected_authored_end",
        "expected_authored_start",
        "expected_joint_index",
        "expected_length",
        "expected_line_ids",
        "expected_material",
        "expected_path_points",
        "expected_period",
        "expected_phase",
        "authored_point_tolerance",
        "length_tolerance",
        "max_length_spread",
        "max_y_spread",
        "min_delta",
        "min_path_points",
        "min_rows",
        "min_span",
        "min_y_span",
        "motion_index",
        "path_definition_tolerance",
        "path_visit_tolerance",
        "require_bidirectional_axis",
        "require_player_contact",
        "stage_key",
        "internal_stage_id",
        "custom_stage_sss_slot",
        "custom_stage_dat_path",
    },
    "stage_runtime_collision": ASSERTION_COMMON_KEYS
    | {
        "custom_stage_dat_path",
        "custom_stage_sss_slot",
        "expected_signature",
        "internal_stage_id",
        "min_ceiling_count",
        "min_dynamic_count",
        "min_floor_count",
        "min_left_wall_count",
        "min_right_wall_count",
        "min_rows",
        "package_summary",
        "require_signature_stable",
        "require_stage_identity_latched",
        "scene_key",
        "stage_key",
        "stage_select_load_id",
    },
}
STAGE_LANDING_VISUAL_TARGET_KEYS = {
    "block_type",
    "expected_custom_traction",
    "expected_floor",
    "expected_material",
    "expect_grounded",
    "manifest_line_ids",
    "motion_index",
    "motion_y_span",
    "name",
    "require_training_hud",
    "require_visible_support",
    "scene_key",
    "screenshot",
    "screenshot_action_id",
    "settle_frames",
    "support_color_tolerance",
    "support_crop",
    "support_expected_rgb",
    "support_min_color_ratio",
    "surface_id",
    "surface_y",
    "teleport_action_id",
    "teleport_y",
    "x",
    "x_tolerance",
}
EXTERNAL_STAGE_VISUAL_MAP_KEYS = {
    "map_id",
    "min_visible_pobj_count",
}
META_STAGE_RUNTIME_INT_ASSERTION_FIELDS = {
    "expected_component_count",
    "expected_collision_joint_count",
    "expected_collision_line_count",
    "expected_collision_vertex_count",
    "expected_line_count",
    "expected_motion_count",
    "expected_respawn_count",
    "expected_spawn_count",
    "min_binding_sample_count",
    "min_visual_sample_count",
    "min_rows",
    "stage_index",
}
META_STAGE_RUNTIME_STRING_ASSERTION_FIELDS = {
    "build_summary",
    "stage_id",
}
META_STAGE_RUNTIME_BOOL_ASSERTION_FIELDS = {
    "require_active",
    "require_binding_sample",
    "require_collision_installed",
    "require_metadata_application",
    "require_motion_binding",
    "require_package_header_valid",
}
META_STAGE_RUNTIME_FLOAT_ASSERTION_FIELDS = {
    "binding_float_tolerance",
    "metadata_float_tolerance",
}
MOVING_PLATFORM_FLOAT_ASSERTION_FIELDS = {
    "authored_point_tolerance",
    "expected_length",
    "length_tolerance",
    "max_length_spread",
    "max_y_spread",
    "min_delta",
    "min_span",
    "min_y_span",
    "path_definition_tolerance",
    "path_visit_tolerance",
}
MOVING_PLATFORM_INT_ASSERTION_FIELDS = {
    "custom_stage_sss_slot",
    "expected_joint_index",
    "expected_material",
    "expected_period",
    "expected_phase",
    "internal_stage_id",
    "min_path_points",
    "min_rows",
    "motion_index",
}
MOVING_PLATFORM_STRING_ASSERTION_FIELDS = {
    "custom_stage_dat_path",
    "stage_key",
}
STAGE_RUNTIME_COLLISION_INT_ASSERTION_FIELDS = {
    "custom_stage_sss_slot",
    "internal_stage_id",
    "min_ceiling_count",
    "min_dynamic_count",
    "min_floor_count",
    "min_left_wall_count",
    "min_right_wall_count",
    "min_rows",
    "stage_select_load_id",
}
STAGE_RUNTIME_COLLISION_STRING_ASSERTION_FIELDS = {
    "custom_stage_dat_path",
    "package_summary",
    "scene_key",
    "stage_key",
}
MATCH_SURVIVAL_INT_ASSERTION_FIELDS = {
    "custom_stage_sss_slot",
    "internal_stage_id",
    "min_match_rows",
    "min_player_rows",
    "stage_select_load_id",
}
MATCH_SURVIVAL_RUNTIME_INT_ASSERTION_FIELDS = {
    "expected_actor_binding_miss_count",
    "expected_last_quarantined_map_id",
    "expected_last_sanitized_map_id",
    "expected_last_stage_sfx_id",
    "min_actor_proc_call_count",
    "min_actor_quarantine_count",
    "min_actor_sanitize_count",
    "min_bridged_stage_sfx_count",
    "min_stage_sfx_call_count",
}
MATCH_SURVIVAL_STRING_ASSERTION_FIELDS = {
    "custom_stage_dat_path",
    "package_summary",
    "scene_key",
    "stage_key",
}
SPAWN_POSITION_INT_ASSERTION_FIELDS = {
    "custom_stage_sss_slot",
    "frame_window",
    "internal_stage_id",
    "stage_select_load_id",
    "start_after_match_frames",
}
SPAWN_POSITION_STRING_ASSERTION_FIELDS = {
    "custom_stage_dat_path",
    "package_summary",
    "scene_key",
    "stage_json",
    "stage_key",
}
PLAYER_STATE_WINDOW_INT_ASSERTION_FIELDS = {
    "action_state",
    "custom_stage_sss_slot",
    "end_frame",
    "floor_component_index",
    "floor_clone_slot",
    "floor_flags",
    "floor_index",
    "floor_joint_index",
    "floor_material",
    "floor_package_line_index",
    "frame_window",
    "ground_or_air",
    "internal_stage_id",
    "max_frame_gap",
    "min_consecutive_rows",
    "min_matched_span_frames",
    "min_rows",
    "port",
    "stage_select_load_id",
    "start_after_match_frames",
    "start_frame",
}
PLAYER_STATE_WINDOW_FLOAT_ASSERTION_FIELDS = {
    "damage_percent",
    "max_abs_position",
    "max_damage_percent",
    "max_speed",
    "min_abs_floor_normal_x",
    "min_damage_percent",
    "tolerance",
    "x",
    "x_tolerance",
    "y",
    "y_tolerance",
}
PLAYER_STATE_WINDOW_STRING_ASSERTION_FIELDS = {
    "custom_stage_dat_path",
    "ground_or_air_key",
    "package_summary",
    "scene_key",
    "stage_key",
}
MANIFEST_STAGE_TARGET_KEYS = {"manifest", "selector"}
MANIFEST_STAGE_SELECTOR_KEYS = {
    "custom_dat_path",
    "dat_path",
    "external_kind",
    "external_stage_id",
    "internal_stage_id",
    "load_id",
    "name",
    "physical_stage_id",
    "runtime_stage_id",
    "slot",
    "slot_index",
    "stage_name",
    "stage_slug",
    "slug",
}
VIDEO_START_MODES = {"ffmpeg", "images"}
ACTION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")
VIDEO_FORMAT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
CONTROLLER_BUTTONS = {
    "A",
    "B",
    "D_DOWN",
    "D_LEFT",
    "D_RIGHT",
    "D_UP",
    "L",
    "R",
    "START",
    "X",
    "Y",
    "Z",
}
ANALOG_FIELDS = ("sx", "sy", "cx", "cy", "lt", "rt")
INPUT_STATE_KEYS = {"buttons", *ANALOG_FIELDS}
INPUT_ENTRY_KEYS = {"frame", "pad", *INPUT_STATE_KEYS}
INPUT_STEP_OPERATION_KEYS = {"hold", "state", "tap", "wait"}
INPUT_STEP_KEYS_BY_OPERATION = {
    "hold": {"hold", "frames"},
    "state": {"state", "frames"},
    "tap": {"tap", "frames"},
    "wait": {"wait"},
}
NATIVE_EVENT_TRIGGER_WHERE_KEYS = {
    "scene_key",
    "menu_key",
    "major",
    "minor",
    "custom_stage_dat_path",
    "stage_identity_latched",
    "stage_select_load_id",
    "internal_stage_id",
    "stage_key",
    "slot_index",
    "custom_stage_sss_slot",
    "motion_index",
    "line_id",
    "ready",
    "confirm",
    "force",
    "start",
    "lockout",
}
NATIVE_EVENT_TRIGGER_WHERE_VALUE_TYPES = {
    "scene_key": "string",
    "menu_key": "string",
    "major": "u8",
    "minor": "u8",
    "custom_stage_dat_path": "string",
    "stage_identity_latched": "bool",
    "stage_select_load_id": "u8",
    "internal_stage_id": "u8",
    "stage_key": "string",
    "slot_index": "int",
    "custom_stage_sss_slot": "int",
    "motion_index": "int",
    "line_id": "int",
    "ready": "bool",
    "confirm": "int",
    "force": "int",
    "start": "int",
    "lockout": "int",
}
TRIGGER_WHERE_KEYS = NATIVE_EVENT_TRIGGER_WHERE_KEYS
EVENT_TRIGGER_BASE_KEYS = {"event", "kind", "where", "after_frames", "occurrence"}
FRAME_TRIGGER_KEYS = {"frame", "after_frames"}
ACTION_ID_REQUIRED_COMPLETION_KINDS = {
    "fighter_teleport",
    "guest_write",
    "input",
    "load_state",
    "stop",
    "video_stop",
}
EVENT_TRIGGER_WHERE_KEYS_BY_KIND = {
    "character_select.state": {
        "active_hand_count",
        "active_hand_port",
        "active_port_1",
        "active_port_2",
        "css_pending_scene_change",
        "css_ptr",
        "css_state_raw",
        "css_transition_request_raw",
        "cursors",
        "door_count",
        "focus_mode_key",
        "hand_holding",
        "hand_region_key",
        "hand_target_kind",
        "hand_target_port",
        "major",
        "match_type",
        "match_type_key",
        "menu_key",
        "minor",
        "ports",
        "ready",
        "scene_key",
        "scene_pending",
        "start_actionable",
        "start_enabled",
        "tag_focus",
        "tag_menu_active",
        "tag_menu_open",
        "tag_menu_port",
        "tag_menu_state_key",
        "transition_state",
    },
    "emulation.stop_requested": {"action_id", "trigger"},
    "external_stage.visual_state": {
        "custom_stage_sss_slot",
        "scene_key",
    },
    "frame.progress": set(),
    "guest_memory.poked": {"action_id", "trigger", "writes"},
    "guest_memory.write": {"address", "label", "size", "value_hex", "value_u64"},
    "meta_stage.visual_state": set(),
    "rumble.state": {
        "address",
        "css_ready",
        "disable_rumble_flag",
        "main_menu_ready",
        "major",
        "minor",
        "pointer_address",
        "scene_key",
        "settings",
        "sss_ready",
        "state_address",
    },
    "fighter.teleport_failed": {
        "action_id",
        "fighter_data_ptr",
        "platform_line_id",
        "platform_motion_index",
        "port",
        "reason",
        "trigger",
    },
    "fighter.teleported": {
        "action_id",
        "clear_velocity",
        "fighter_data_ptr",
        "port",
        "position",
        "platform_motion_index",
        "platform_line_id",
        "platform_resolved",
        "set_air",
        "trigger",
    },
    "input.script.loaded": {
        "action_id",
        "base_frame",
        "batch_id",
        "entries",
        "path",
    },
    "main_menu.state": {
        "buttons_raw",
        "candidate_score",
        "confirmed_selection",
        "confirmed_selection_key",
        "custom_settings_menu_open",
        "entering_menu",
        "hovered_selection",
        "hovered_selection_key",
        "legacy_candidate_score",
        "light_color_ptr",
        "light_lerp_frames",
        "major",
        "map_candidate_score",
        "menu_key",
        "menu_kind",
        "menu_kind_key",
        "minor",
        "prev_menu",
        "prev_menu_key",
        "ready",
        "randomized_stage_music_enabled",
        "retro_melee_enabled",
        "scene_key",
        "scene_pending",
        "source_address",
        "source_candidate_key",
        "transition_state",
        "x10_raw",
    },
    "match.state": {
        "custom_stage_dat_path",
        "custom_stage_music_id",
        "custom_stage_music_playlist_index",
        "custom_stage_music_sss_slot",
        "custom_stage_sss_slot",
        "internal_stage_id",
        "major",
        "match_local_frame",
        "minor",
        "scene_key",
        "scene_pending",
        "stage_identity_latched",
        "stage_key",
        "stage_name",
        "stage_select_load_id",
    },
    "meta_stage.bundle": {
        "buffer_address",
        "control_ranges_valid",
        "hash_algorithm",
        "header_readable",
        "header_size",
        "magic",
        "magic_u32",
        "offsets_present",
        "packages_offset",
        "ready",
        "ready_raw",
        "schema",
        "selected_stage_index",
        "selected_stage_index_valid",
        "stage_count",
        "state_hash",
        "string_count",
        "size",
        "total_size",
        "valid_header",
        "version",
    },
    "meta_stage.runtime": {
        "active",
        "active_raw",
        "active_package_offset",
        "active_package_size",
        "binding_sample_count",
        "component_bindings",
        "component_count",
        "control_ranges_valid",
        "hash_algorithm",
        "line_count",
        "motion_count",
        "offsets_present",
        "package_component_count",
        "package_header_readable",
        "package_header_size",
        "package_header_valid",
        "package_line_count",
        "package_magic",
        "package_magic_u32",
        "package_motion_count",
        "package_total_size",
        "package_version",
        "respawn_count",
        "schema",
        "selected_stage_index",
        "spawn_count",
        "state_hash",
    },
    "meta_stage.platform": {
        "authored_end",
        "authored_start",
        "center",
        "collision_count",
        "collision_start",
        "component_id",
        "component_index",
        "component_motion_index",
        "delta",
        "line_flags",
        "line_id",
        "map_hi_flags",
        "map_lo_flags",
        "material",
        "motion_applied_count",
        "motion_frame",
        "motion_index",
        "motion_type",
        "period",
        "phase",
        "point_count",
        "point_start",
        "prev_center",
        "schema",
        "selected_stage_index",
        "v0",
        "v1",
    },
    "scene.changed": {"scene_key", "major", "minor"},
    "menu.ready": {"menu_key", "scene_key", "major", "minor"},
    "player.state": {
        "action_state",
        "contact",
        "damage_percent",
        "env_flags",
        "facing",
        "fighter_data_ptr",
        "floor",
        "floor_component_index",
        "floor_clone_slot",
        "floor_custom_traction",
        "floor_effective_surface",
        "floor_flags",
        "floor_index",
        "floor_joint_index",
        "floor_material",
        "floor_normal",
        "floor_package_line_index",
        "floor_traction",
        "floor_traction_code",
        "floor_traction_source",
        "ground_or_air",
        "ground_or_air_key",
        "port",
        "position",
        "pos_delta",
        "velocity",
    },
    "savestate.load_failed": {"action_id", "path"},
    "savestate.load_requested": {"action_id", "path", "trigger"},
    "savestate.loaded": {
        "action_id",
        "core_state",
        "cpu_state",
        "cpu_stepping",
        "has_vi_callback",
        "path",
        "scheduled_events",
        "ticks",
    },
    "savestate.saved": {"action_id", "path", "trigger"},
    "screenshot.requested": {"action_id", "path", "trigger"},
    "screenshot.saved": {"path"},
    "stage_platform.state": {
        "authored_end",
        "authored_start",
        "center",
        "custom_stage_dat_path",
        "custom_stage_sss_slot",
        "delta",
        "dynamic_count",
        "dynamic_start",
        "floor_count",
        "floor_start",
        "joint_index",
        "internal_stage_id",
        "line_flags",
        "line_id",
        "map_hi_flags",
        "map_lo_flags",
        "motion_index",
        "period",
        "phase",
        "point_count",
        "path_points",
        "prev_center",
        "scene_key",
        "signal",
        "stage_identity_latched",
        "stage_select_load_id",
        "v0",
        "v1",
        "visual_transform",
        "vtx_count",
        "vtx_start",
    },
    "stage_editor.state": {
        "gesture_offsets_present",
        "palette_offsets_present",
        "catalog_offsets_present",
        "catalog_index",
        "catalog_count",
        "catalog_category",
        "catalog_all",
        "catalog_visible_count",
        "favorite_count",
        "draft_prototype_hash",
        "draft_visual_live",
        "palette_load_count",
        "palette_load_failure_count",
        "palette_resident_bytes",
        "palette_peak_resident_bytes",
        "palette_last_prototype_hash",
        "hold_kind",
        "pin_x",
        "pin_y",
        "blast_left",
        "blast_right",
        "blast_top",
        "blast_bottom",
        "prototype_offsets_present",
        "cursor_x",
        "cursor_y",
        "selection_count",
        "prototype_mode",
        "help_open",
        "history_count",
        "history_position",
        "model_revision",
        "model_error",
        "active_base_id",
        "active_package_sha1",
        "active_package_version",
        "active_stage_id_hash",
        "base_compatibility",
        "base_replace_confirm_pending",
        "base_replacement_count",
        "reset_confirm_pending",
        "stage_reset_count",
        "card_async_done",
        "card_async_result",
        "card_mount_active",
        "card_operation",
        "card_raw_result",
        "card_result",
        "card_shutdown_requested",
        "card_state",
        "card_watchdog_pump_count",
        "camera_control_active",
        "camera_distance",
        "camera_owned",
        "camera_pan_x",
        "camera_pan_y",
        "camera_reset_count",
        "clone_slot_release_count",
        "clone_teardown_balanced",
        "clone_wrapper_create_count",
        "clone_wrapper_destroy_count",
        "clone_wrapper_live_count",
        "controller_port",
        "edit_mode",
        "entry_dwell_ticks",
        "entry_failure",
        "entry_source",
        "freeze_acquire_count",
        "frozen_motion_frame",
        "hud_live",
        "item_count",
        "last_action",
        "last_start_trigger_after_consume",
        "last_start_trigger_before_consume",
        "loaded_record_count",
        "music_pause_owned",
        "normal_overrides_applied",
        "offsets_present",
        "overlay_create_count",
        "pause_owned",
        "reentry_count",
        "reentry_expected_fingerprint",
        "reentry_preserved",
        "requested_sss_slot",
        "requested_stage_index",
        "reset_released_clone_count",
        "resume_count",
        "runtime_fingerprint",
        "schema",
        "selected_component_id_hash",
        "selected_deleted",
        "selected_drop_through",
        "selected_hidden",
        "selected_is_clone",
        "selected_item",
        "selected_left_ledge",
        "selected_material",
        "selected_right_ledge",
        "selected_rotation",
        "selected_scale_x",
        "selected_scale_y",
        "selected_techable",
        "selected_traction_code",
        "selected_x",
        "selected_y",
        "state",
        "state_hash",
        "start_intercept_count",
        "start_intercepted_this_frame",
        "stock_pause_probe_ready",
        "stock_pause_timer",
        "stock_pauser",
        "stock_start_pass_through_count",
        "surface_property",
        "session_retained",
        "workspace_active",
    },
    "stage_editor.freeze": {
        "active",
        "entry_source",
        "fighters",
        "invariant_holds",
        "meta_motion",
        "observed_frames",
        "probes_ready_from_start",
        "proof_ready",
        "schema",
        "start_frame",
        "timer",
    },
    "stage_editor.pending_freeze": {
        "acquired",
        "entry_source",
        "fighters",
        "invariant_holds",
        "meta_motion",
        "observed_probe_frames",
        "pause_frame",
        "probe_start_frame",
        "proof_ready",
        "request_frame",
        "request_to_pause_frames",
        "schema",
        "timer",
    },
    "stage_select.custom_metadata": {
        "custom_stage_visibility_override_enabled",
        "major",
        "menu_key",
        "metadata_signature",
        "minor",
        "ready",
        "scene_key",
        "schema",
        "slot_count",
        "thumbnail_texture",
        "visible_slot_count",
    },
    "stage_runtime.state": {
        "collision_signature",
        "custom_stage_dat_path",
        "custom_stage_sss_slot",
        "ground_coll_joint_ptr",
        "ground_coll_line_ptr",
        "ground_coll_vtx_ptr",
        "internal_stage_id",
        "joint_count",
        "line_count",
        "map_coll_data_ptr",
        "match_local_frame",
        "scene_key",
        "source_joints_ptr",
        "source_lines_ptr",
        "source_verts_ptr",
        "stage_identity_latched",
        "stage_key",
        "stage_select_load_id",
        "vertex_count",
    },
    "stage_select.state": {
        "accept_gate_satisfied",
        "active_minor_scene",
        "confirm",
        "confirm_latch_raw",
        "cursor_snap_applied",
        "cursor_snap_delta_x",
        "cursor_snap_delta_y",
        "cursor_world_x",
        "cursor_world_y",
        "cursor_x",
        "cursor_y",
        "custom_stage_auto_start_enabled",
        "custom_stage_auto_start_reason_raw",
        "custom_stage_auto_start_request_raw",
        "custom_stage_preview_flag",
        "custom_stage_dat_path",
        "custom_stage_hover_sss_slot",
        "custom_stage_harness_force_sss_slot",
        "custom_stage_page_count",
        "custom_stage_page_index",
        "custom_stage_random_menu_page",
        "custom_stage_selected_sss_slot",
        "custom_stage_single_visible_slot",
        "custom_stage_visibility_override_enabled",
        "custom_stage_visible_slot_count",
        "force",
        "game_state_data_callback",
        "internal_stage_id",
        "lockout",
        "menu_key",
        "minor_scene_info_candidates",
        "minor_scene_leave_latch_raw",
        "move_latch_raw",
        "object_state_0",
        "object_state_1",
        "object_state_2",
        "object_window_hex",
        "pending_major_raw",
        "pending_minor",
        "pending_minor_raw",
        "ready",
        "scene_pending_raw",
        "selection_committed",
        "selection_state",
        "selected_slot_world_x",
        "selected_slot_world_y",
        "slot_index",
        "slot_kind",
        "slot_visibility_raw",
        "sss_ptr",
        "stage_key",
        "stage_name",
        "stage_select_load_id",
        "start",
        "transition_state",
        "trigger_has_a",
        "trigger_has_start",
        "trigger_word_raw",
    },
    "video.started": {
        "action_id",
        "format",
        "frames_as_images",
        "path",
        "trigger",
    },
    "video.stopped": {"action_id", "trigger", "was_active"},
}
SUPPORTED_EVENT_TRIGGER_KINDS = set(EVENT_TRIGGER_WHERE_KEYS_BY_KIND)
PYTHON_RESOLVED_EVENT_TRIGGER_KINDS = {
    "external_stage.visual_state",
    "savestate.load_failed",
    "savestate.load_requested",
    "savestate.loaded",
    "savestate.saved",
    "screenshot.requested",
    "screenshot.saved",
    "match.state",
    "meta_stage.bundle",
    "meta_stage.runtime",
    "meta_stage.visual_state",
    "meta_stage.platform",
    "stage_editor.state",
    "stage_editor.freeze",
    "stage_editor.pending_freeze",
    "stage_select.custom_metadata",
}
BASE_DOLPHIN_TELEMETRY_MARKERS = frozenset(
    {
        b"MELEE_DOLPHIN_CONTROL_DIR",
        b"MELEE_DOLPHIN_OFFSETS",
        b"agent.launch.context",
        b"melee.dolphin.telemetry/v1",
    }
)
BASE_ISO_ENV_VARS = ("MELEE_STAGE_BUILDER_ISO", "MELEE_BASE_ISO")
DEFAULT_DOLPHIN_CANDIDATES = (
    "dolphin-emu/build-agent/Binaries/dolphin-emu-nogui",
)
OFFSETS_SIDECAR_SUFFIX = ".offsets.json"
CONTROL_FILES_TO_CLEAR = (
    "inputs.json",
    "events.jsonl",
    "load_state_at_frame",
    "screenshot_at_frame",
    "save_state_at_frame",
    "save_state_on_scene",
    "save_state_on_ready",
    "stop_now",
    "stop_at_frame",
    "video_start",
    "video_stop",
    "video_start_at_frame",
    "video_stop_at_frame",
    "screenshot_now",
    "save_state_now",
)

DOLPHIN_INI_TEMPLATE = """[Core]
SIDevice0 = 6
SIDevice1 = 6
SIDevice2 = 6
SIDevice3 = 6
SlotA = 8

[Input]
BackgroundInput = True

[DSP]
DSPThread = True
Backend = No Audio Output
Volume = 0
Muted = True
MuteOnDisabledSpeedLimit = True
DumpAudioSilent = True

[Analytics]
Enabled = False
PermissionAsked = True
"""

MANUAL_DOLPHIN_INI_TEMPLATE = """[Core]
SIDevice0 = 6
SIDevice1 = 0
SIDevice2 = 0
SIDevice3 = 0
SlotA = 8

[Input]
BackgroundInput = True

[DSP]
DSPThread = True
Backend = No Audio Output
Volume = 0
Muted = True
MuteOnDisabledSpeedLimit = True
DumpAudioSilent = True

[Analytics]
Enabled = False
PermissionAsked = True
"""

ADAPTER_DOLPHIN_INI_TEMPLATE = """[Core]
SIDevice0 = 12
SIDevice1 = 12
SIDevice2 = 12
SIDevice3 = 12
SlotA = 8

[Input]
BackgroundInput = True

[DSP]
DSPThread = True
Backend = No Audio Output
Volume = 0
Muted = True
MuteOnDisabledSpeedLimit = True
DumpAudioSilent = True

[Analytics]
Enabled = False
PermissionAsked = True
"""

COMMON_DOLPHIN_CONFIG_OVERRIDES = (
    "Dolphin.Core.EmulationSpeed=0.0",
    "Dolphin.DSP.Backend=No Audio Output",
    "Dolphin.DSP.Volume=0",
    "Dolphin.DSP.Muted=True",
    "Dolphin.DSP.MuteOnDisabledSpeedLimit=True",
    "Dolphin.Movie.DumpFramesSilent=True",
    "Graphics.Settings.InternalResolution=1",
    "Graphics.Settings.ShowSpeedColors=False",
)

FUNCTIONAL_DOLPHIN_CONFIG_OVERRIDES = (
    *COMMON_DOLPHIN_CONFIG_OVERRIDES,
    "Dolphin.Core.GFXBackend=Null",
)

VISUAL_DOLPHIN_CONFIG_OVERRIDES = (
    *COMMON_DOLPHIN_CONFIG_OVERRIDES,
    # Unlimited dual-core runs can advance guest telemetry ahead of Metal's
    # presented frame. Keep visual evidence synchronized while retaining the
    # speed benefit of an uncapped emulation clock.
    "Dolphin.Core.CPUThread=False",
    "Dolphin.Core.GFXBackend=Metal",
)

# Compatibility alias for callers that intentionally want the fastest,
# telemetry-only harness profile.
DEFAULT_DOLPHIN_CONFIG_OVERRIDES = FUNCTIONAL_DOLPHIN_CONFIG_OVERRIDES
GRAPHICS_PROFILES = ("auto", "functional", "visual")
VISUAL_ACTION_TYPES = frozenset({"screenshot", "video_start"})
VISUAL_KEEPALIVE_ARTIFACT = ".runtime/artifacts/.visual-keepalive.png"

MANUAL_DOLPHIN_CONFIG_OVERRIDES = (
    "Dolphin.Core.EmulationSpeed=1.0",
    "Dolphin.DSP.Backend=No Audio Output",
    "Dolphin.DSP.Volume=0",
    "Dolphin.DSP.Muted=True",
    "Dolphin.DSP.MuteOnDisabledSpeedLimit=True",
    "Dolphin.Movie.DumpFramesSilent=True",
    "Graphics.Settings.InternalResolution=1",
    "Graphics.Settings.ShowSpeedColors=False",
)

REQUIRED_AUDIO_CONFIG_OVERRIDES = (
    "Dolphin.DSP.Backend=No Audio Output",
    "Dolphin.DSP.Volume=0",
    "Dolphin.DSP.Muted=True",
    "Dolphin.DSP.MuteOnDisabledSpeedLimit=True",
)
REQUIRED_EFFECTIVE_AUDIO_CONFIG = {
    "Dolphin.DSP.Backend": "No Audio Output",
    "Dolphin.DSP.Volume": "0",
    "Dolphin.DSP.Muted": "True",
    "Dolphin.DSP.MuteOnDisabledSpeedLimit": "True",
}
REQUIRED_DOLPHIN_INI_AUDIO_LINES = (
    "Backend = No Audio Output",
    "Volume = 0",
    "Muted = True",
    "MuteOnDisabledSpeedLimit = True",
    "DumpAudioSilent = True",
)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def first_existing_file(candidates: list[Path], description: str) -> Path:
    checked: list[Path] = []
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        checked.append(resolved)
        if resolved.is_file():
            return resolved
    searched = "\n".join(str(path) for path in checked)
    raise FileNotFoundError(f"No {description} found. Checked:\n{searched}")


def explicit_existing_file(value: str, description: str) -> Path:
    resolved = Path(value).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Explicit {description} does not exist: {resolved}")
    return resolved


def resolve_dolphin_app_binary(path: Path) -> Path | None:
    if path.suffix != ".app" or not path.is_dir():
        return None
    candidates = [
        path / "Contents/MacOS/Dolphin",
        path / "Contents/MacOS/DolphinQt",
        path / "Contents/MacOS/dolphin-emu",
        path / "Contents/MacOS/dolphin-emu-nogui",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return None


def explicit_existing_dolphin(value: str) -> Path:
    resolved = Path(value).expanduser().resolve()
    app_binary = resolve_dolphin_app_binary(resolved)
    if app_binary is not None:
        return app_binary
    if not resolved.is_file():
        if resolved.suffix == ".app" and resolved.is_dir():
            raise FileNotFoundError(f"Explicit Dolphin app has no executable: {resolved}")
        raise FileNotFoundError(f"Explicit Dolphin binary does not exist: {resolved}")
    return resolved


def build_gc_pad_config() -> str:
    sections: list[str] = []
    for index, pipe_name in enumerate(PIPE_NAMES, start=1):
        q = f"Pipe/0/{pipe_name}"
        sections.append(
            "\n".join(
                [
                    f"[GCPad{index}]",
                    f"Device = {q}",
                    f"Buttons/A = `{q}:Button A`",
                    f"Buttons/B = `{q}:Button B`",
                    f"Buttons/X = `{q}:Button X`",
                    f"Buttons/Y = `{q}:Button Y`",
                    f"Buttons/Z = `{q}:Button Z`",
                    f"Buttons/Start = `{q}:Button START`",
                    f"D-Pad/Up = `{q}:Button D_UP`",
                    f"D-Pad/Down = `{q}:Button D_DOWN`",
                    f"D-Pad/Left = `{q}:Button D_LEFT`",
                    f"D-Pad/Right = `{q}:Button D_RIGHT`",
                    f"Main Stick/Up = `{q}:Axis MAIN Y +`",
                    f"Main Stick/Down = `{q}:Axis MAIN Y -`",
                    f"Main Stick/Left = `{q}:Axis MAIN X -`",
                    f"Main Stick/Right = `{q}:Axis MAIN X +`",
                    "Main Stick/Calibration = 100.00 141.42 100.00 141.42 100.00 141.42 100.00 141.42",
                    f"C-Stick/Up = `{q}:Axis C Y +`",
                    f"C-Stick/Down = `{q}:Axis C Y -`",
                    f"C-Stick/Left = `{q}:Axis C X -`",
                    f"C-Stick/Right = `{q}:Axis C X +`",
                    "C-Stick/Calibration = 100.00 141.42 100.00 141.42 100.00 141.42 100.00 141.42",
                    # GCPad's mixed trigger group owns both full-click buttons
                    # and analog pressure; Buttons/L and Buttons/R are ignored.
                    f"Triggers/L = `{q}:Button L`",
                    f"Triggers/R = `{q}:Button R`",
                    f"Triggers/L-Analog = `{q}:Axis L +`",
                    f"Triggers/R-Analog = `{q}:Axis R +`",
                ]
            )
        )
    return "\n".join(sections) + "\n"


def build_keyboard_gc_pad_config() -> str:
    keyboard_pad1 = "\n".join(
        [
            "[GCPad1]",
            "Device = Quartz/0/Keyboard & Mouse",
            "Buttons/A = `X`",
            "Buttons/B = `Z`",
            "Buttons/X = `C`",
            "Buttons/Y = `S`",
            "Buttons/Z = `D`",
            "Buttons/Start = `Return`",
            "Buttons/L = `Q`",
            "Buttons/R = `W`",
            "D-Pad/Up = `T`",
            "D-Pad/Down = `G`",
            "D-Pad/Left = `F`",
            "D-Pad/Right = `H`",
            "Main Stick/Up = `Up Arrow`",
            "Main Stick/Down = `Down Arrow`",
            "Main Stick/Left = `Left Arrow`",
            "Main Stick/Right = `Right Arrow`",
            "Main Stick/Modifier = `Shift`",
            "Main Stick/Calibration = 100.00 141.42 100.00 141.42 100.00 141.42 100.00 141.42",
            "C-Stick/Up = `I`",
            "C-Stick/Down = `K`",
            "C-Stick/Left = `J`",
            "C-Stick/Right = `L`",
            "C-Stick/Modifier = `Ctrl`",
            "C-Stick/Calibration = 100.00 141.42 100.00 141.42 100.00 141.42 100.00 141.42",
            "Triggers/L = `Q`",
            "Triggers/R = `W`",
        ]
    )
    sections = [keyboard_pad1]
    for index in range(2, 5):
        sections.append(f"[GCPad{index}]\nDevice = Quartz/0/Keyboard & Mouse")
    return "\n".join(sections) + "\n"


def gc_pad_config_for_profile(profile: str) -> str:
    if profile == "pipe":
        return build_gc_pad_config()
    if profile in {"keyboard", "adapter"}:
        return build_keyboard_gc_pad_config()
    raise ValueError(f"unsupported input profile: {profile}")


def dolphin_ini_for_profile(profile: str) -> str:
    if profile == "pipe":
        return DOLPHIN_INI_TEMPLATE
    if profile == "keyboard":
        return MANUAL_DOLPHIN_INI_TEMPLATE
    if profile == "adapter":
        return ADAPTER_DOLPHIN_INI_TEMPLATE
    raise ValueError(f"unsupported input profile: {profile}")


def resolve_iso(root: Path, override: str | None = None) -> Path:
    if override:
        return explicit_existing_file(override, "ISO")
    for env_var in BASE_ISO_ENV_VARS:
        value = os.environ.get(env_var)
        if value:
            return explicit_existing_file(value, f"ISO from ${env_var}")
    try:
        return melee_iso.discover_melee_rev2_iso(
            root / "iso",
            selection_hint="--iso or MELEE_STAGE_BUILDER_ISO",
        )
    except melee_iso.IsoDiscoveryError as error:
        raise FileNotFoundError(str(error)) from error


def resolve_dolphin(root: Path, override: str | None = None) -> Path:
    if override:
        return explicit_existing_dolphin(override)
    candidates: list[Path] = []
    candidates.extend(root / relative_path for relative_path in DEFAULT_DOLPHIN_CANDIDATES)
    return first_existing_file(candidates, "Dolphin binary")


def resolve_offsets(iso: Path, override: str | None = None) -> Path | None:
    if override:
        return explicit_existing_file(override, "offsets file")
    sidecar = iso.with_name(iso.name + OFFSETS_SIDECAR_SUFFIX)
    if sidecar.is_file():
        return sidecar.resolve()
    return None


def resolve_package_summary_path(root: Path, value: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError("package summary path must be a non-empty string")
    return resolve_action_path(root, value)


def package_summary_sidecar_candidates(iso: Path) -> list[Path]:
    resolved = iso.expanduser().resolve()
    candidates = [
        resolved.with_suffix(".summary.json"),
        resolved.with_name(resolved.name + ".summary.json"),
        resolved.with_name(resolved.name + ".manifest.json"),
        resolved.with_suffix(".manifest.json"),
    ]
    deduped: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        candidate = candidate.expanduser().resolve()
        if candidate in seen:
            continue
        seen.add(candidate)
        deduped.append(candidate)
    return deduped


def auto_discover_package_summary_path(iso: Path) -> Path | None:
    for candidate in package_summary_sidecar_candidates(iso):
        if not candidate.is_file():
            continue
        try:
            summary = json.loads(candidate.read_text())
        except json.JSONDecodeError:
            continue
        if not isinstance(summary, dict):
            continue
        if summary.get("schema") == build_stage_iso.SINGLE_STAGE_BUILD_SCHEMA:
            continue
        if summary.get("schema") == build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA:
            return candidate
    return None


def validation_error_items(exc: Exception) -> list[str]:
    items: list[str] = []
    for line in str(exc).splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("invalid stage package summary"):
            continue
        if stripped.startswith("- "):
            stripped = stripped[2:].strip()
        items.append(stripped)
    return items or [str(exc)]


def validate_launch_package_summary(
    summary_path: Path,
    *,
    iso: Path,
    offsets: Path | None,
) -> dict[str, Any]:
    summary_path = summary_path.expanduser().resolve()
    try:
        summary = json.loads(summary_path.read_text())
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"package summary not found: {summary_path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"package summary is not valid JSON: {summary_path}") from exc
    if not isinstance(summary, dict):
        raise ValueError(f"package summary {summary_path} must contain a JSON object")

    errors: list[str] = []
    try:
        build_stage_iso.validate_stage_package_summary(summary, iso_path=iso)
    except RuntimeError as exc:
        errors.extend(validation_error_items(exc))

    selected_iso = file_manifest(iso)
    output_iso_file = summary.get("output_iso_file")
    if isinstance(output_iso_file, dict):
        expected_iso_path = output_iso_file.get("path")
        if not isinstance(expected_iso_path, str) or not expected_iso_path:
            errors.append("output_iso_file.path is missing")
        else:
            resolved_expected_iso_path = Path(expected_iso_path).expanduser().resolve()
            if resolved_expected_iso_path != iso.expanduser().resolve():
                errors.append(
                    "output_iso_file.path "
                    f"{str(resolved_expected_iso_path)!r} does not match selected ISO "
                    f"{str(iso.expanduser().resolve())!r}"
                )

    expected_offsets = summary.get("output_offsets")
    if not isinstance(expected_offsets, str) or not expected_offsets:
        errors.append("package summary output_offsets must be a non-empty string")
    else:
        resolved_expected_offsets = Path(expected_offsets).expanduser().resolve()
        if offsets is None:
            errors.append(
                "package summary declares output_offsets "
                f"{str(resolved_expected_offsets)!r}, but no offsets sidecar was selected"
            )
        elif offsets.expanduser().resolve() != resolved_expected_offsets:
            errors.append(
                "selected offsets "
                f"{str(offsets.expanduser().resolve())!r} do not match package summary "
                f"output_offsets {str(resolved_expected_offsets)!r}"
            )

    output_offsets_file = summary.get("output_offsets_file")
    if isinstance(output_offsets_file, dict):
        if offsets is None:
            errors.append("package summary has output_offsets_file but no offsets sidecar was selected")
        elif not offsets.is_file():
            errors.append(f"selected offsets sidecar does not exist: {offsets}")
        else:
            actual_offsets = file_manifest(offsets)
            expected_path = output_offsets_file.get("path")
            if not isinstance(expected_path, str) or not expected_path:
                errors.append("output_offsets_file.path is missing")
            else:
                resolved_expected_path = Path(expected_path).expanduser().resolve()
                if resolved_expected_path != offsets.expanduser().resolve():
                    errors.append(
                        "output_offsets_file.path "
                        f"{str(resolved_expected_path)!r} does not match selected offsets "
                        f"{str(offsets.expanduser().resolve())!r}"
                    )
            for field in ("size", "sha1"):
                expected = output_offsets_file.get(field)
                if expected in (None, ""):
                    errors.append(f"output_offsets_file.{field} is missing")
                elif expected != actual_offsets[field]:
                    errors.append(
                        f"output_offsets_file.{field} {expected!r} does not match "
                        f"actual {actual_offsets[field]!r}"
                    )
    else:
        errors.append("package summary output_offsets_file must be an object")

    if errors:
        raise RuntimeError(
            "invalid launch package summary:\n  - " + "\n  - ".join(errors)
        )

    actual_build_id = None
    if summary.get("schema") == build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA:
        actual_build_id = build_stage_iso.build_summary_id(summary)

    return {
        "ok": True,
        "path": str(summary_path.expanduser().resolve()),
        "file": file_manifest(summary_path),
        "summary_file": file_manifest(summary_path),
        "schema": summary.get("schema"),
        "build_id": summary.get("build_id"),
        "actual_build_id": actual_build_id,
        "output_iso": summary.get("output_iso"),
        "output_offsets": summary.get("output_offsets"),
        "selected_iso": selected_iso,
        "selected_offsets": file_manifest(offsets) if offsets is not None else None,
        "output_iso_file": output_iso_file,
        "output_offsets_file": output_offsets_file,
        "stage_count": len(summary.get("stages") or []),
    }


def launch_package_summary_guard(
    *,
    root: Path,
    explicit_value: str | None,
    iso: Path,
    offsets: Path | None,
) -> dict[str, Any] | None:
    summary_path: Path | None
    auto_discovered = False
    if explicit_value:
        summary_path = resolve_package_summary_path(root, explicit_value)
    else:
        summary_path = auto_discover_package_summary_path(iso)
        auto_discovered = summary_path is not None
    if summary_path is None:
        return None
    guard = validate_launch_package_summary(summary_path, iso=iso, offsets=offsets)
    guard["auto_discovered"] = auto_discovered
    guard["candidate_paths"] = [
        str(candidate) for candidate in package_summary_sidecar_candidates(iso)
    ]
    return guard


def offset_symbol_address(offsets_path: Path, symbol: str) -> int:
    data = json.loads(offsets_path.read_text())
    symbols = data.get("symbols")
    if not isinstance(symbols, dict):
        raise ValueError(f"offsets file does not contain a symbols object: {offsets_path}")
    entry = symbols.get(symbol)
    if not isinstance(entry, dict):
        raise ValueError(f"offsets file {offsets_path} does not contain symbol {symbol!r}")
    address = entry.get("address")
    if not isinstance(address, int) or isinstance(address, bool):
        raise ValueError(f"offsets symbol {symbol!r} has no integer address")
    if address < 0 or address > U32_MAX:
        raise ValueError(f"offsets symbol {symbol!r} address exceeds u32 range")
    return address


def runtime_root(root: Path) -> Path:
    return root / ".runtime"


def manual_launch_live_path(runtime: Path) -> Path:
    return runtime / "manual_launch_live.json"


def process_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def active_manual_launch_marker(runtime: Path) -> dict[str, Any] | None:
    marker_path = manual_launch_live_path(runtime)
    if not marker_path.is_file():
        return None
    try:
        marker = json.loads(marker_path.read_text())
    except (OSError, json.JSONDecodeError):
        marker_path.unlink(missing_ok=True)
        return None
    pid = marker.get("pid")
    if isinstance(pid, int) and not isinstance(pid, bool) and process_is_running(pid):
        return marker
    marker_path.unlink(missing_ok=True)
    return None


def terminate_process_id(pid: int, *, timeout_seconds: float = 2.0) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not process_is_running(pid):
            return True
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        if not process_is_running(pid):
            return True
        time.sleep(0.05)
    return not process_is_running(pid)


def matching_dolphin_process_ids(dolphin: Path) -> set[int]:
    target = str(dolphin.expanduser().resolve())
    names = {dolphin.name, "Dolphin", "DolphinQt"}
    try:
        completed = subprocess.run(
            ["ps", "-axo", "pid=,comm=,args="],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return set()
    if completed.returncode != 0:
        return set()
    current_pid = os.getpid()
    matches: set[int] = set()
    for line in completed.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        if pid == current_pid:
            continue
        command = parts[1]
        args = parts[2] if len(parts) > 2 else ""
        command_name = Path(command).name
        if command == target or command_name in names or (target in args and command_name in names):
            matches.add(pid)
    return matches


def kill_existing_dolphin_processes(runtime: Path, dolphin: Path) -> dict[str, Any]:
    marker_path = manual_launch_live_path(runtime)
    marker = active_manual_launch_marker(runtime)
    pids: set[int] = set()
    if marker is not None:
        pid = marker.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool):
            pids.add(pid)
    pids.update(matching_dolphin_process_ids(dolphin))

    terminated: list[int] = []
    failed: list[int] = []
    for pid in sorted(pids):
        if terminate_process_id(pid):
            terminated.append(pid)
        else:
            failed.append(pid)
    if not failed:
        marker_path.unlink(missing_ok=True)
    return {
        "requested": bool(pids),
        "pids": sorted(pids),
        "terminated": terminated,
        "failed": failed,
    }


def user_dir(root: Path) -> Path:
    return runtime_root(root) / "dolphin-user"


def default_dolphin_user_dir() -> Path:
    return Path.home() / "Library/Application Support/Dolphin"


def validate_melee_game_id(game_id: str) -> bytes:
    try:
        encoded = game_id.encode("ascii")
    except UnicodeEncodeError as exc:
        raise RuntimeError(f"Invalid non-ASCII GameCube game ID: {game_id!r}") from exc
    if len(encoded) != 6:
        raise RuntimeError(f"GameCube game ID must be exactly six bytes: {game_id!r}")
    return encoded


def iso_game_id(iso: Path) -> str:
    with iso.open("rb") as handle:
        raw_game_id = handle.read(6)
    if len(raw_game_id) != 6:
        raise RuntimeError(f"ISO is too small to contain a GameCube game ID: {iso}")
    try:
        return raw_game_id.decode("ascii")
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"ISO has a non-ASCII GameCube game ID: {iso}") from exc


def seed_manual_melee_save(user: Path, *, output_game_id: str = DEFAULT_MELEE_GAME_ID) -> None:
    encoded_game_id = validate_melee_game_id(output_game_id)
    output_game_code = encoded_game_id[:4]
    destination_dir = user / "GC/USA/Card A"
    destination_dir.mkdir(parents=True, exist_ok=True)
    melee_save = next(
        (path for path in sorted(destination_dir.glob(MELEE_GCI_SAVE_PATTERN)) if path.is_file()),
        None,
    )
    if melee_save is None:
        source_dir = default_dolphin_user_dir() / "GC/USA/Card A"
        source = next(
            (path for path in sorted(source_dir.glob(MELEE_GCI_SAVE_PATTERN)) if path.is_file()),
            None,
        )
        if source is None:
            return
        melee_save = destination_dir / source.name
        if source.resolve() != melee_save.resolve():
            shutil.copy2(source, melee_save)

    if output_game_code == MELEE_GCI_SOURCE_GAME_CODE:
        return
    output_code_text = output_game_code.decode("ascii")
    output_pattern = f"*-{output_code_text}-*.gci"
    if any(destination_dir.glob(output_pattern)):
        return
    custom_name = melee_save.name.replace("-GALE-", f"-{output_code_text}-", 1)
    if custom_name == melee_save.name:
        raise RuntimeError(
            f"Could not derive {output_code_text} save name from {melee_save.name}"
        )
    custom_save = destination_dir / custom_name
    shutil.copy2(melee_save, custom_save)
    with custom_save.open("r+b") as handle:
        source_game_code = handle.read(4)
        if source_game_code != MELEE_GCI_SOURCE_GAME_CODE:
            custom_save.unlink(missing_ok=True)
            raise RuntimeError(
                f"Expected a GALE Melee GCI save, got {source_game_code!r}: {melee_save}"
            )
        handle.seek(0)
        handle.write(output_game_code)


def control_dir(root: Path) -> Path:
    return runtime_root(root) / "control"


def input_batch_dir(root_or_control: Path) -> Path:
    control = root_or_control if root_or_control.name == "control" else control_dir(root_or_control)
    return control / "inputs.d"


def action_batch_dir(root_or_control: Path) -> Path:
    control = root_or_control if root_or_control.name == "control" else control_dir(root_or_control)
    return control / "actions.d"


def artifacts_dir(root: Path) -> Path:
    return runtime_root(root) / "artifacts"


def ensure_runtime(
    root: Path,
    *,
    input_profile: str = "pipe",
    output_game_id: str = DEFAULT_MELEE_GAME_ID,
) -> dict[str, Path]:
    runtime = runtime_root(root)
    user = user_dir(root)
    control = control_dir(root)
    artifacts = artifacts_dir(root)
    config = user / "Config"
    pipes = user / "Pipes"
    inputs = input_batch_dir(control)
    actions = action_batch_dir(control)
    runtime.mkdir(parents=True, exist_ok=True)
    user.mkdir(parents=True, exist_ok=True)
    control.mkdir(parents=True, exist_ok=True)
    inputs.mkdir(parents=True, exist_ok=True)
    actions.mkdir(parents=True, exist_ok=True)
    artifacts.mkdir(parents=True, exist_ok=True)
    config.mkdir(parents=True, exist_ok=True)
    pipes.mkdir(parents=True, exist_ok=True)
    (config / "GCPadNew.ini").write_text(gc_pad_config_for_profile(input_profile))
    (config / "Dolphin.ini").write_text(dolphin_ini_for_profile(input_profile))
    seed_manual_melee_save(user, output_game_id=output_game_id)
    for pipe_name in PIPE_NAMES:
        pipe_path = pipes / pipe_name
        if pipe_path.exists():
            if not stat.S_ISFIFO(pipe_path.stat().st_mode):
                pipe_path.unlink()
                os.mkfifo(pipe_path)
        else:
            os.mkfifo(pipe_path)
    return {
        "runtime": runtime,
        "user": user,
        "control": control,
        "inputs": inputs,
        "actions": actions,
        "artifacts": artifacts,
        "pipes": pipes,
    }


def prepare_stage_editor_card_fixture(user: Path, *, fresh: bool) -> dict[str, Any]:
    card_dir = user / "GC/USA/Card A"
    candidates = sorted(card_dir.glob(STAGE_EDITOR_GCI_SAVE_PATTERN))
    removed: list[dict[str, Any]] = []
    if fresh:
        for path in candidates:
            if not path.is_file():
                continue
            removed.append(file_manifest(path))
            path.unlink()
    return {
        "requested_fresh": fresh,
        "pattern": STAGE_EDITOR_GCI_SAVE_PATTERN,
        "removed": removed,
        "remaining": [
            file_manifest(path)
            for path in sorted(card_dir.glob(STAGE_EDITOR_GCI_SAVE_PATTERN))
            if path.is_file()
        ],
    }


def _clear_dir_contents(path: Path) -> None:
    if not path.exists():
        return
    for child in path.iterdir():
        if child.is_dir():
            _clear_dir_contents(child)
            child.rmdir()
        else:
            child.unlink()


def clear_control_dir(control: Path) -> None:
    for name in CONTROL_FILES_TO_CLEAR:
        path = control / name
        if path.exists():
            path.unlink()
    _clear_dir_contents(input_batch_dir(control))
    _clear_dir_contents(action_batch_dir(control))


class RuntimeLockError(RuntimeError):
    pass


class RuntimeLock:
    def __init__(self, runtime: Path) -> None:
        self.path = runtime / "run.lock"
        self._handle: Any | None = None

    def __enter__(self) -> "RuntimeLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        manual_marker = active_manual_launch_marker(self.path.parent)
        if manual_marker is not None:
            pid = manual_marker.get("pid")
            receipt = manual_marker.get("receipt_path")
            detail = f" Receipt: {receipt}." if isinstance(receipt, str) else ""
            raise RuntimeLockError(
                f"Manual Dolphin launch pid {pid} already owns this runtime. "
                f"Close it before starting another harness run.{detail}"
            )
        self._handle = self.path.open("a+")
        try:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self._handle.close()
            self._handle = None
            raise RuntimeLockError(
                "Another run-scenario invocation already owns this runtime. "
                "Wait for it to finish before starting a new one."
            ) from exc
        self._handle.seek(0)
        self._handle.truncate()
        payload = {
            "pid": os.getpid(),
            "started_at_ns": time.time_ns(),
        }
        self._handle.write(json.dumps(payload) + "\n")
        self._handle.flush()
        os.fsync(self._handle.fileno())
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._handle is None:
            return
        try:
            self._handle.seek(0)
            self._handle.truncate()
            self._handle.flush()
        finally:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
            self._handle.close()
            self._handle = None


def write_text_atomic(path: Path, contents: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = path.parent / ".atomic-write"
    staging_dir.mkdir(exist_ok=True)
    temp = staging_dir / f"{path.name}.{os.getpid()}.{time.time_ns()}.tmp"
    try:
        temp.write_text(contents)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_json_atomic(path: Path, payload: Any) -> None:
    write_text_atomic(path, json.dumps(payload, indent=2, sort_keys=True) + "\n")


class EventStream:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._offset = 0

    def poll(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        events: list[dict[str, Any]] = []
        with self.path.open("r") as handle:
            handle.seek(self._offset)
            while True:
                line_start = handle.tell()
                line = handle.readline()
                if not line:
                    break
                if not line.endswith("\n"):
                    handle.seek(line_start)
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            self._offset = handle.tell()
        return events


def neutral_state() -> dict[str, Any]:
    return {
        "buttons": [],
        "sx": 0.5,
        "sy": 0.5,
        "cx": 0.5,
        "cy": 0.5,
        "lt": 0.0,
        "rt": 0.0,
    }


def normalize_buttons(buttons: Any) -> list[str]:
    if buttons is None:
        return []
    if not isinstance(buttons, list):
        raise ValueError("buttons must be a list")
    normalized: list[str] = []
    invalid: list[str] = []
    for button in buttons:
        if not isinstance(button, str) or button not in CONTROLLER_BUTTONS:
            invalid.append(str(button))
        else:
            normalized.append(button)
    if invalid:
        raise ValueError("unsupported button(s): " + ", ".join(sorted(set(invalid))))
    return sorted(set(normalized))


def parse_analog_field(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number between 0.0 and 1.0")
    parsed = float(value)
    if parsed < 0.0 or parsed > 1.0:
        raise ValueError(f"{label} must be between 0.0 and 1.0")
    return parsed


def merge_state(state: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("input state patch must be an object")
    extra_keys = sorted(set(patch) - INPUT_STATE_KEYS)
    if extra_keys:
        raise ValueError("input state patch has unsupported field(s): " + ", ".join(extra_keys))
    merged = dict(state)
    for key in ANALOG_FIELDS:
        if key in patch:
            merged[key] = parse_analog_field(patch[key], key)
    if "buttons" in patch:
        merged["buttons"] = normalize_buttons(patch["buttons"])
    return merged


def parse_int_field(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    return value


def parse_non_negative_int(value: Any, label: str) -> int:
    parsed = parse_int_field(value, label)
    if parsed < 0:
        raise ValueError(f"{label} must be non-negative")
    return parsed


def parse_positive_int(value: Any, label: str) -> int:
    parsed = parse_int_field(value, label)
    if parsed <= 0:
        raise ValueError(f"{label} must be positive")
    return parsed


def parse_finite_float_field(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f"{label} must be a finite number")
    return parsed


def parse_bool_field(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be a boolean")
    return value


def compile_steps(steps: list[dict[str, Any]], start_frame: int, pad: int) -> list[dict[str, Any]]:
    if not isinstance(steps, list) or not steps:
        raise ValueError("input action steps must be a non-empty list")
    frame = start_frame
    state = neutral_state()
    entries: list[dict[str, Any]] = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            raise ValueError(f"input action step {index} must be an object")
        operations = sorted(set(step) & INPUT_STEP_OPERATION_KEYS)
        if len(operations) != 1:
            raise ValueError(
                f"input action step {index} must define exactly one of: hold, state, tap, wait"
            )
        operation = operations[0]
        extra_keys = sorted(set(step) - INPUT_STEP_KEYS_BY_OPERATION[operation])
        if extra_keys:
            raise ValueError(
                f"input action step {index} has unsupported field(s): "
                + ", ".join(extra_keys)
            )
        if "wait" in step:
            frame += parse_non_negative_int(step["wait"], f"input action step {index} wait")
            continue
        if "tap" in step:
            buttons = normalize_buttons(step["tap"])
            hold_frames = parse_non_negative_int(
                step.get("frames", 2), f"input action step {index} frames"
            )
            state = merge_state(state, {"buttons": buttons})
            entries.append({"frame": frame, "pad": pad, **state})
            frame += hold_frames
            state = merge_state(state, {"buttons": []})
            entries.append({"frame": frame, "pad": pad, **state})
            continue
        if "state" in step:
            state = merge_state(state, step["state"])
            entries.append({"frame": frame, "pad": pad, **state})
            frame += parse_non_negative_int(
                step.get("frames", 1), f"input action step {index} frames"
            )
            continue
        if "hold" in step:
            state = merge_state(state, step["hold"])
            entries.append({"frame": frame, "pad": pad, **state})
            frame += parse_non_negative_int(
                step.get("frames", 1), f"input action step {index} frames"
            )
            continue
        raise ValueError(f"Unsupported step: {step}")
    if not entries:
        raise ValueError("input action steps must produce at least one input entry")
    return entries


def parse_pad(raw_pad: Any) -> int:
    pad = parse_one_based_pad(raw_pad)
    return pad - 1


def parse_one_based_pad(raw_pad: Any, label: str = "pad") -> int:
    pad = parse_int_field(raw_pad, label)
    if pad < 1 or pad > 4:
        raise ValueError(f"{label} must be 1-4")
    return pad


def normalize_relative_entries(entries: list[dict[str, Any]], default_pad: int) -> list[dict[str, Any]]:
    if not isinstance(entries, list) or not entries:
        raise ValueError("input action entries must be a non-empty list")
    normalized: list[dict[str, Any]] = []
    previous_frame = -1
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"input action entry {index} must be an object")
        extra_keys = sorted(set(entry) - INPUT_ENTRY_KEYS)
        if extra_keys:
            raise ValueError(
                f"input action entry {index} has unsupported field(s): "
                + ", ".join(extra_keys)
            )
        merged = dict(entry)
        merged["frame"] = parse_non_negative_int(
            merged.get("frame", 0), f"input action entry {index} frame"
        )
        if merged["frame"] < previous_frame:
            raise ValueError("input action entries must be sorted by nondecreasing frame")
        previous_frame = merged["frame"]
        merged["pad"] = default_pad if "pad" not in merged else parse_pad(merged["pad"])
        for key in ANALOG_FIELDS:
            if key in merged:
                merged[key] = parse_analog_field(merged[key], f"input action entry {index} {key}")
        if "buttons" in merged:
            merged["buttons"] = normalize_buttons(merged["buttons"])
        normalized.append(merged)
    return normalized


def legacy_event_trigger_to_spec(event_name: str) -> dict[str, Any]:
    if event_name in {"scene.changed", "menu.ready"}:
        return {
            "type": "event",
            "kind": event_name,
        }
    if event_name.startswith("scene."):
        return {
            "type": "event",
            "kind": "scene.changed",
            "where": {"scene_key": event_name.split(".", 1)[1]},
        }
    if event_name.startswith("ready."):
        return {
            "type": "event",
            "kind": "menu.ready",
            "where": {"menu_key": event_name.split(".", 1)[1]},
        }
    return {"type": "event", "kind": event_name}


def normalize_trigger(raw: dict[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        trigger: dict[str, Any] = {}
    elif isinstance(raw, dict):
        trigger = dict(raw)
    else:
        raise ValueError("scenario action trigger 'at' must be an object")
    if not trigger:
        return {"type": "frame", "frame": 0}
    if "frame" in trigger:
        extra_keys = sorted(set(trigger) - FRAME_TRIGGER_KEYS)
        if extra_keys:
            raise ValueError(
                "frame trigger has unsupported field(s): " + ", ".join(extra_keys)
            )
        frame = parse_non_negative_int(trigger["frame"], "frame")
        frame += parse_non_negative_int(trigger.get("after_frames", 0), "frame after_frames")
        if frame < 0:
            raise ValueError("frame trigger must resolve to a non-negative frame")
        return {
            "type": "frame",
            "frame": frame,
        }
    if "event" in trigger:
        normalized = legacy_event_trigger_to_spec(str(trigger["event"]))
    elif "kind" in trigger:
        normalized = {"type": "event", "kind": str(trigger["kind"])}
    else:
        raise ValueError("scenario action trigger must define 'frame', 'event', or 'kind'")
    extra_keys = sorted(
        set(trigger) - EVENT_TRIGGER_BASE_KEYS - TRIGGER_WHERE_KEYS
    )
    if extra_keys:
        raise ValueError(
            "event trigger has unsupported top-level field(s): "
            + ", ".join(extra_keys)
            + "; put event payload filters under 'where'"
        )
    normalized_where = normalized.get("where", {})
    if not isinstance(normalized_where, dict):
        raise ValueError("event trigger where clause must be an object")
    if "where" in trigger and not isinstance(trigger["where"], dict):
        raise ValueError("event trigger where clause must be an object")
    where = dict(normalized_where)
    if "where" in trigger:
        where.update(trigger["where"])
    for key in sorted(TRIGGER_WHERE_KEYS):
        if key in trigger:
            where[key] = trigger[key]
    if where:
        normalized["where"] = where
    after_frames = parse_non_negative_int(
        trigger.get("after_frames", normalized.get("after_frames", 0)),
        "event trigger after_frames",
    )
    if after_frames < 0:
        raise ValueError("event trigger after_frames must be non-negative")
    occurrence = parse_int_field(
        trigger.get("occurrence", normalized.get("occurrence", 1)),
        "event trigger occurrence",
    )
    if occurrence < 1:
        raise ValueError("event trigger occurrence must be at least 1")
    normalized["after_frames"] = after_frames
    normalized["occurrence"] = occurrence
    return normalized


def native_event_where_supported(where: dict[str, Any]) -> bool:
    return set(where).issubset(NATIVE_EVENT_TRIGGER_WHERE_KEYS)


def normalize_action_type(raw: dict[str, Any]) -> tuple[str, str | None]:
    if "type" not in raw:
        raise ValueError("scenario action is missing required field 'type'")
    raw_type = str(raw["type"])
    if raw_type == "script":
        if "transport" in raw and raw["transport"] != "scripted":
            raise ValueError("script action alias only supports transport 'scripted'")
        return "input", "scripted"
    if raw_type == "input":
        return "input", str(raw.get("transport", "scripted"))
    return raw_type, None


def positive_finite_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive finite number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return parsed


def non_negative_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a non-negative finite number") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("must be a non-negative finite number")
    return parsed


def parse_guest_write_specs(raw: dict[str, Any]) -> list[dict[str, int | str]]:
    writes_raw = raw.get("writes")
    if writes_raw is None:
        if ("address" not in raw and "symbol" not in raw) or "value" not in raw:
            raise ValueError(
                "guest_write action must define 'address' or 'symbol' and 'value' "
                "or a non-empty writes list"
            )
        writes_raw = [
            {
                key: raw[key]
                for key in ("address", "symbol", "offset", "value", "size")
                if key in raw
            }
        ]
    if not isinstance(writes_raw, list) or not writes_raw:
        raise ValueError("guest_write action must define a non-empty writes list")

    writes: list[dict[str, int | str]] = []
    for index, entry in enumerate(writes_raw, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"guest_write entry {index} must be an object")
        has_address = "address" in entry
        has_symbol = "symbol" in entry
        if has_address == has_symbol or "value" not in entry:
            raise ValueError(
                f"guest_write entry {index} must define exactly one of 'address' or "
                "'symbol' and define 'value'"
            )
        value = parse_int_field(entry["value"], f"guest_write entry {index} value")
        size = parse_int_field(entry.get("size", 4), f"guest_write entry {index} size")
        offset = parse_int_field(entry.get("offset", 0), f"guest_write entry {index} offset")
        if has_address:
            if "offset" in entry:
                raise ValueError(f"guest_write entry {index} offset requires a symbol")
            address = parse_int_field(entry["address"], f"guest_write entry {index} address")
            if address < 0:
                raise ValueError(f"guest_write entry {index} has negative address")
            if address > U32_MAX:
                raise ValueError(f"guest_write entry {index} address exceeds u32 range")
            address_or_symbol: dict[str, int | str] = {"address": address}
        else:
            symbol = entry["symbol"]
            if not isinstance(symbol, str) or not symbol:
                raise ValueError(f"guest_write entry {index} symbol must be a non-empty string")
            if offset < 0:
                raise ValueError(f"guest_write entry {index} has negative offset")
            if offset > U32_MAX:
                raise ValueError(f"guest_write entry {index} offset exceeds u32 range")
            address_or_symbol = {"symbol": symbol, "offset": offset}
        if value < 0:
            raise ValueError(f"guest_write entry {index} has negative value")
        if size not in {1, 4}:
            raise ValueError(f"guest_write entry {index} must use size 1 or 4, got {size}")
        if size == 1 and value > U8_MAX:
            raise ValueError(f"guest_write entry {index} value exceeds u8 range")
        if size == 4 and value > U32_MAX:
            raise ValueError(f"guest_write entry {index} value exceeds u32 range")
        writes.append({**address_or_symbol, "value": value, "size": size})
    return writes


def normalize_guest_writes(
    raw: dict[str, Any], offsets_path: Path | None = None
) -> list[dict[str, int]]:
    writes: list[dict[str, int]] = []
    for index, entry in enumerate(parse_guest_write_specs(raw), start=1):
        if "address" in entry:
            address = int(entry["address"])
        else:
            if offsets_path is None:
                raise ValueError(
                    f"guest_write entry {index} uses symbol {entry['symbol']!r}, "
                    "but no offsets file is available"
                )
            address = offset_symbol_address(offsets_path, str(entry["symbol"]))
            address += int(entry.get("offset", 0))
            if address > U32_MAX:
                raise ValueError(f"guest_write entry {index} resolved address exceeds u32 range")
        writes.append(
            {
                "address": address,
                "value": int(entry["value"]),
                "size": int(entry["size"]),
            }
        )
    return writes


def normalize_fighter_teleport(action_id: str, raw: dict[str, Any]) -> dict[str, Any]:
    missing = [key for key in ("x", "y") if key not in raw]
    if missing:
        raise ValueError(
            f"fighter_teleport action {action_id!r} is missing required field(s): "
            + ", ".join(missing)
        )
    port = parse_one_based_pad(raw.get("port", 1), f"fighter_teleport action {action_id!r} port")
    payload = {
        "port": port,
        "x": parse_finite_float_field(raw["x"], f"fighter_teleport action {action_id!r} x"),
        "y": parse_finite_float_field(raw["y"], f"fighter_teleport action {action_id!r} y"),
        "z": parse_finite_float_field(
            raw.get("z", 0.0), f"fighter_teleport action {action_id!r} z"
        ),
        "clear_velocity": parse_bool_field(
            raw.get("clear_velocity", True),
            f"fighter_teleport action {action_id!r} clear_velocity",
        ),
        "set_air": parse_bool_field(
            raw.get("set_air", True), f"fighter_teleport action {action_id!r} set_air"
        ),
    }
    if "platform_motion_index" in raw:
        index = parse_int_field(
            raw["platform_motion_index"],
            f"fighter_teleport action {action_id!r} platform_motion_index",
        )
        if index < 0 or index >= 4:
            raise ValueError(
                f"fighter_teleport action {action_id!r} platform_motion_index must be 0..3"
            )
        payload["platform_motion_index"] = index
        payload["platform_x_offset"] = parse_finite_float_field(
            raw.get("platform_x_offset", 0.0),
            f"fighter_teleport action {action_id!r} platform_x_offset",
        )
        payload["platform_y_offset"] = parse_finite_float_field(
            raw.get("platform_y_offset", 0.0),
            f"fighter_teleport action {action_id!r} platform_y_offset",
        )
    if "platform_line_id" in raw:
        if "platform_motion_index" in raw:
            raise ValueError(
                f"fighter_teleport action {action_id!r} cannot target both "
                "platform_motion_index and platform_line_id"
            )
        line_id = parse_int_field(
            raw["platform_line_id"],
            f"fighter_teleport action {action_id!r} platform_line_id",
        )
        if line_id < 0 or line_id >= 3072 + 33 * 256:
            raise ValueError(
                f"fighter_teleport action {action_id!r} platform_line_id "
                "must be 0..11519"
            )
        payload["platform_line_id"] = line_id
        payload["platform_x_offset"] = parse_finite_float_field(
            raw.get("platform_x_offset", 0.0),
            f"fighter_teleport action {action_id!r} platform_x_offset",
        )
        payload["platform_y_offset"] = parse_finite_float_field(
            raw.get("platform_y_offset", 0.0),
            f"fighter_teleport action {action_id!r} platform_y_offset",
        )
    return payload


def extract_event_fields(event: dict[str, Any]) -> dict[str, Any]:
    kind = event.get("kind")
    payload = event.get("payload", {})
    if not isinstance(payload, dict):
        return {}
    if kind == "scene.changed":
        current = payload.get("current", {})
        return {
            "scene_key": current.get("scene_key"),
            "major": current.get("major"),
            "minor": current.get("minor"),
        }
    if kind == "menu.ready":
        scene = payload.get("scene", {})
        return {
            "menu_key": payload.get("menu_key"),
            "scene_key": scene.get("scene_key"),
            "major": scene.get("major"),
            "minor": scene.get("minor"),
        }
    if kind == "stage_select.state":
        return {
            **payload,
            "menu_key": payload.get("menu_key"),
            "slot_index": payload.get("slot_index"),
            "ready": payload.get("ready"),
            "confirm": payload.get("confirm"),
            "force": payload.get("force"),
            "start": payload.get("start"),
            "lockout": payload.get("lockout"),
        }
    if kind == "character_select.state":
        return {
            **payload,
            "menu_key": payload.get("menu_key"),
            "scene_key": payload.get("scene_key"),
            "major": payload.get("major"),
            "minor": payload.get("minor"),
            "css_state_raw": payload.get("css_state_raw"),
            "css_ptr": payload.get("css_ptr"),
            "door_count": payload.get("door_count"),
            "ready": payload.get("ready"),
            "scene_pending": payload.get("scene_pending"),
        }
    return dict(payload)


def matches_event_trigger(trigger: dict[str, Any], event: dict[str, Any]) -> bool:
    if trigger.get("type") != "event":
        return False
    if event.get("kind") != trigger.get("kind"):
        return False
    expected = trigger.get("where", {})
    if not expected:
        return True
    fields = extract_event_fields(event)
    for key, value in expected.items():
        observed = fields.get(key)
        if key == "path" and trigger.get("kind") in {
            "savestate.loaded",
            "savestate.saved",
            "screenshot.saved",
            "video.started",
            "video.stopped",
        }:
            if _normalized_path_string(observed) != _normalized_path_string(value):
                return False
        elif observed != value:
            return False
    return True


def native_non_input_trigger(trigger: dict[str, Any]) -> dict[str, Any] | None:
    if trigger.get("type") != "event":
        return None

    where = dict(trigger.get("where", {}))
    kind = str(trigger.get("kind"))
    after_frames = int(trigger.get("after_frames", 0))
    occurrence = max(1, int(trigger.get("occurrence", 1)))

    if kind in PYTHON_RESOLVED_EVENT_TRIGGER_KINDS:
        return None

    if kind == "scene.changed":
        if not (set(where).issubset({"scene_key"}) or set(where).issubset({"major", "minor"})):
            return None
        payload: dict[str, Any] = {"type": "scene"}
        if "scene_key" in where:
            payload["scene_key"] = str(where["scene_key"])
        else:
            if "major" in where:
                payload["major"] = int(where["major"])
            else:
                payload["any_major"] = True
            if "minor" in where:
                payload["minor"] = int(where["minor"])
            else:
                payload["any_minor"] = True
        if after_frames:
            payload["after_frames"] = after_frames
        if occurrence != 1:
            payload["occurrence"] = occurrence
        return payload

    if kind == "menu.ready":
        if set(where) != {"menu_key"}:
            return None
        payload = {
            "type": "ready",
            "menu_key": str(where["menu_key"]),
        }
        if after_frames:
            payload["after_frames"] = after_frames
        if occurrence != 1:
            payload["occurrence"] = occurrence
        return payload

    if not native_event_where_supported(where):
        return None

    payload = {
        "type": "event",
        "kind": kind,
    }
    if where:
        payload["where"] = where
    if after_frames:
        payload["after_frames"] = after_frames
    if occurrence != 1:
        payload["occurrence"] = occurrence
    return payload


@dataclass
class ScenarioAction:
    raw: dict[str, Any]
    id: str
    kind: str
    transport: str | None
    trigger: dict[str, Any]
    resolved_frame: int | None = None
    submitted: bool = False
    armed: bool = False
    completed: bool = False
    match_count: int = 0
    submission: dict[str, Any] | None = None
    paired_video_start: "ScenarioAction | None" = None


@dataclass(frozen=True)
class ScenarioAssertion:
    raw: dict[str, Any]
    id: str
    kind: str


def resolve_action_path(root: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (root / path).resolve()


def load_actions(scenario: dict[str, Any]) -> list[ScenarioAction]:
    actions: list[ScenarioAction] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(scenario.get("actions", []), start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"scenario action {index} must be an object")
        kind, transport = normalize_action_type(raw)
        action_id = normalize_action_id(raw, index, kind)
        if action_id in seen_ids:
            raise ValueError(f"Duplicate action id in scenario: {action_id}")
        seen_ids.add(action_id)
        trigger = normalize_trigger(raw.get("at"))
        resolved_frame = trigger.get("frame") if kind != "input" and trigger.get("type") == "frame" else None
        actions.append(
            ScenarioAction(
                raw=raw,
                id=action_id,
                kind=kind,
                transport=transport,
                trigger=trigger,
                resolved_frame=resolved_frame,
            )
        )
    return actions


def load_assertions(scenario: dict[str, Any]) -> list[ScenarioAssertion]:
    raw_assertions = scenario.get("assertions", [])
    if not isinstance(raw_assertions, list):
        raise ValueError("scenario 'assertions' must be a list when present")
    assertions: list[ScenarioAssertion] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_assertions, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"scenario assertion {index} must be an object")
        kind = raw.get("type")
        if not isinstance(kind, str) or not kind:
            raise ValueError(f"scenario assertion {index} type must be a non-empty string")
        assertion_id = normalize_assertion_id(raw, index, kind)
        if assertion_id in seen_ids:
            raise ValueError(f"Duplicate assertion id in scenario: {assertion_id}")
        seen_ids.add(assertion_id)
        assertions.append(ScenarioAssertion(raw=raw, id=assertion_id, kind=kind))
    return assertions


def normalize_assertion_id(raw: dict[str, Any], index: int, kind: str) -> str:
    if "id" not in raw:
        return f"assertion_{index:03d}_{kind}"
    assertion_id = raw["id"]
    if not isinstance(assertion_id, str) or not assertion_id:
        raise ValueError(f"scenario assertion {index} id must be a non-empty string")
    if not ACTION_ID_PATTERN.fullmatch(assertion_id):
        raise ValueError(
            f"scenario assertion {index} id may only contain letters, digits, underscore, dot, and dash"
        )
    return assertion_id


def normalize_action_id(raw: dict[str, Any], index: int, kind: str) -> str:
    if "id" not in raw:
        return f"action_{index:03d}_{kind}"
    action_id = raw["id"]
    if not isinstance(action_id, str) or not action_id:
        raise ValueError(f"scenario action {index} id must be a non-empty string")
    if not ACTION_ID_PATTERN.fullmatch(action_id):
        raise ValueError(
            f"scenario action {index} id may only contain letters, digits, underscore, dot, and dash"
        )
    return action_id


def validate_action(action: ScenarioAction) -> None:
    if action.kind not in SUPPORTED_SCENARIO_ACTION_TYPES:
        raise ValueError(f"Unsupported scenario action type: {action.kind}")
    validate_action_fields(action)
    completion_event_kind(action)
    validate_event_trigger_where(action)
    if "manifest_stage" in action.raw:
        validate_manifest_stage_reference(
            action.raw["manifest_stage"],
            f"{action.kind} action {action.id!r} manifest_stage",
        )
        if action.trigger.get("type") != "event":
            raise ValueError(
                f"{action.kind} action {action.id!r} manifest_stage requires "
                "an event trigger"
            )
        trigger_kind = str(action.trigger.get("kind"))
        allowed_where = EVENT_TRIGGER_WHERE_KEYS_BY_KIND.get(trigger_kind, set())
        identity_keys = set(manifest_stage_identity_defaults({}))
        if not (allowed_where & identity_keys):
            raise ValueError(
                f"{action.kind} action {action.id!r} manifest_stage cannot target "
                f"{trigger_kind}"
            )

    if action.kind == "input":
        if action.transport != "scripted":
            raise ValueError(
                f"run-scenario only supports scripted input actions, got {action.transport!r}"
            )
        has_entries = "entries" in action.raw
        has_steps = "steps" in action.raw
        if has_entries and has_steps:
            raise ValueError(
                f"input action {action.id!r} must define only one of 'entries' or 'steps'"
            )
        build_scripted_input_entries(action)
        return

    if action.kind in PATH_REQUIRED_ACTION_TYPES:
        path = action.raw.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError(
                f"{action.kind} action {action.id!r} must define a path as a non-empty string"
            )
        if action.kind == "load_state" and action.trigger.get("type") != "frame":
            raise ValueError(f"load_state action {action.id!r} only supports frame triggers")

    if action.kind == "guest_write":
        if action.trigger.get("type") == "event" and native_non_input_trigger(action.trigger) is None:
            raise ValueError(
                f"guest_write action {action.id!r} uses an event trigger that cannot be "
                "scheduled natively by Dolphin"
            )
        manifest_stage_fields = [
            key
            for key in ("manifest_stage_cursor_snap", "manifest_stage_select")
            if key in action.raw
        ]
        if manifest_stage_fields:
            if len(manifest_stage_fields) != 1:
                raise ValueError(
                    f"guest_write action {action.id!r} must define only one manifest "
                    "stage operation"
                )
            manifest_stage_field = manifest_stage_fields[0]
            validate_manifest_stage_reference(
                action.raw[manifest_stage_field],
                f"guest_write action {action.id!r} {manifest_stage_field}",
            )
            if any(
                key in action.raw
                for key in ("address", "offset", "size", "symbol", "value", "writes")
            ):
                raise ValueError(
                    f"guest_write action {action.id!r} must not mix "
                    f"{manifest_stage_field} with raw guest write fields"
                )
        else:
            parse_guest_write_specs(action.raw)

    if action.kind == "meta_stage_bundle":
        bundle = action.raw.get("bundle")
        if not isinstance(bundle, str) or not bundle:
            raise ValueError(
                f"meta_stage_bundle action {action.id!r} bundle must be a non-empty string"
            )
        if "stage_index" in action.raw:
            parse_non_negative_int(
                action.raw["stage_index"],
                f"meta_stage_bundle action {action.id!r} stage_index",
            )
        if "buffer_size" in action.raw:
            buffer_size = parse_positive_int(
                action.raw["buffer_size"],
                f"meta_stage_bundle action {action.id!r} buffer_size",
            )
            if buffer_size > build_meta_stage_runtime_actions.DEFAULT_BUFFER_SIZE:
                raise ValueError(
                    f"meta_stage_bundle action {action.id!r} buffer_size exceeds "
                    f"{build_meta_stage_runtime_actions.DEFAULT_BUFFER_SIZE}"
                )
        if "populate_sss" in action.raw and not isinstance(action.raw["populate_sss"], bool):
            raise ValueError(
                f"meta_stage_bundle action {action.id!r} populate_sss must be a boolean"
            )
        if "sss_start_slot" in action.raw:
            sss_start_slot = parse_non_negative_int(
                action.raw["sss_start_slot"],
                f"meta_stage_bundle action {action.id!r} sss_start_slot",
            )
            if sss_start_slot >= build_meta_stage_runtime_actions.SSS_SLOT_COUNT:
                raise ValueError(
                    f"meta_stage_bundle action {action.id!r} sss_start_slot must be below "
                    f"{build_meta_stage_runtime_actions.SSS_SLOT_COUNT}"
                )
        if "sss_physical_stage_id" in action.raw:
            sss_physical_stage_id = parse_non_negative_int(
                action.raw["sss_physical_stage_id"],
                f"meta_stage_bundle action {action.id!r} sss_physical_stage_id",
            )
            if sss_physical_stage_id > U8_MAX:
                raise ValueError(
                    f"meta_stage_bundle action {action.id!r} sss_physical_stage_id "
                    "must fit in u8"
                )

    if action.kind == "fighter_teleport":
        normalize_fighter_teleport(action.id, action.raw)

    if action.kind == "video_start":
        normalize_video_start_mode(action.id, action.raw.get("mode", "ffmpeg"))
        normalize_video_format(action.id, action.raw.get("format", "avi"))
        if "path" in action.raw:
            path = action.raw.get("path")
            if not isinstance(path, str) or not path:
                raise ValueError(
                    f"video_start action {action.id!r} path must be a non-empty string"
                )


def validate_action_fields(action: ScenarioAction) -> None:
    allowed = ACTION_KEYS_BY_KIND[action.kind]
    extra_keys = sorted(set(action.raw) - allowed)
    if extra_keys:
        raise ValueError(
            f"{action.kind} action {action.id!r} has unsupported field(s): "
            + ", ".join(extra_keys)
        )


def validate_assertion(assertion: ScenarioAssertion) -> None:
    if assertion.kind not in SUPPORTED_SCENARIO_ASSERTION_TYPES:
        raise ValueError(f"Unsupported scenario assertion type: {assertion.kind}")
    allowed = ASSERTION_KEYS_BY_KIND[assertion.kind]
    extra_keys = sorted(set(assertion.raw) - allowed)
    if extra_keys:
        raise ValueError(
            f"{assertion.kind} assertion {assertion.id!r} has unsupported field(s): "
            + ", ".join(extra_keys)
        )
    if assertion.kind == "moving_platform_runtime":
        validate_moving_platform_runtime_assertion(assertion)
    elif assertion.kind == "ingame_editor_freeze":
        validate_ingame_editor_freeze_assertion(assertion)
    elif assertion.kind == "ingame_editor_reentry":
        validate_ingame_editor_reentry_assertion(assertion)
    elif assertion.kind == "meta_stage_runtime":
        validate_meta_stage_runtime_assertion(assertion)
    elif assertion.kind == "meta_stage_platform_motion":
        validate_meta_stage_platform_motion_assertion(assertion)
    elif assertion.kind == "meta_stage_sss_selection":
        validate_meta_stage_sss_selection_assertion(assertion)
    elif assertion.kind == "custom_sss_visual":
        validate_custom_sss_visual_assertion(assertion)
    elif assertion.kind == "external_stage_visual":
        validate_external_stage_visual_assertion(assertion)
    elif assertion.kind == "match_survival":
        validate_match_survival_assertion(assertion)
    elif assertion.kind == "player_state_window":
        validate_player_state_window_assertion(assertion)
    elif assertion.kind == "spawn_positions":
        validate_spawn_positions_assertion(assertion)
    elif assertion.kind == "stage_landing_visual":
        validate_stage_landing_visual_assertion(assertion)
    elif assertion.kind == "stage_visual_sequence":
        validate_stage_visual_sequence_assertion(assertion)
    elif assertion.kind == "stage_runtime_collision":
        validate_stage_runtime_collision_assertion(assertion)
    elif assertion.kind == "stage_select_navigation":
        validate_stage_select_navigation_assertion(assertion)


def validate_ingame_editor_freeze_assertion(
    assertion: ScenarioAssertion,
) -> None:
    if "min_observed_frames" in assertion.raw:
        parsed = parse_positive_int(
            assertion.raw["min_observed_frames"],
            f"ingame_editor_freeze assertion {assertion.id!r} "
            "min_observed_frames",
        )
        if parsed < 2:
            raise ValueError(
                f"ingame_editor_freeze assertion {assertion.id!r} "
                "min_observed_frames must be at least 2"
            )
    if "require_final_event" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_final_event"],
            f"ingame_editor_freeze assertion {assertion.id!r} "
            "require_final_event",
        )
    if "max_match_frames_before_freeze" in assertion.raw:
        parse_non_negative_int(
            assertion.raw["max_match_frames_before_freeze"],
            f"ingame_editor_freeze assertion {assertion.id!r} "
            "max_match_frames_before_freeze",
        )
    if "max_request_frames_before_freeze" in assertion.raw:
        parse_non_negative_int(
            assertion.raw["max_request_frames_before_freeze"],
            f"ingame_editor_freeze assertion {assertion.id!r} "
            "max_request_frames_before_freeze",
        )


def validate_ingame_editor_reentry_assertion(
    assertion: ScenarioAssertion,
) -> None:
    if "minimum_reentry_count" in assertion.raw:
        parse_non_negative_int(
            assertion.raw["minimum_reentry_count"],
            f"ingame_editor_reentry assertion {assertion.id!r} "
            "minimum_reentry_count",
        )
    if "minimum_clone_count" in assertion.raw:
        parse_positive_int(
            assertion.raw["minimum_clone_count"],
            f"ingame_editor_reentry assertion {assertion.id!r} "
            "minimum_clone_count",
        )
    if "require_stock_pause" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_stock_pause"],
            f"ingame_editor_reentry assertion {assertion.id!r} "
            "require_stock_pause",
        )


def validate_custom_sss_visual_assertion(assertion: ScenarioAssertion) -> None:
    screenshot = assertion.raw.get("screenshot")
    if not isinstance(screenshot, str) or not screenshot:
        raise ValueError(
            f"custom_sss_visual assertion {assertion.id!r} screenshot must be a non-empty string"
        )
    package_summary = assertion.raw.get("package_summary")
    if package_summary is not None and (
        not isinstance(package_summary, str) or not package_summary
    ):
        raise ValueError(
            f"custom_sss_visual assertion {assertion.id!r} package_summary "
            "must be a non-empty string"
        )
    visible_count = assertion.raw.get("visible_count")
    if package_summary is None:
        parsed_visible_count = parse_positive_int(
            visible_count,
            f"custom_sss_visual assertion {assertion.id!r} visible_count",
        )
        try:
            verify_custom_sss_visuals.expected_slots_from_visible_count(parsed_visible_count)
        except ValueError as exc:
            raise ValueError(
                f"custom_sss_visual assertion {assertion.id!r} visible_count: {exc}"
            ) from exc
    elif visible_count is not None:
        parsed_visible_count = parse_positive_int(
            visible_count,
            f"custom_sss_visual assertion {assertion.id!r} visible_count",
        )
        try:
            verify_custom_sss_visuals.expected_slots_from_visible_count(parsed_visible_count)
        except ValueError as exc:
            raise ValueError(
                f"custom_sss_visual assertion {assertion.id!r} visible_count: {exc}"
            ) from exc
    selected_slot = assertion.raw.get("selected_slot")
    parsed_selected_slot = parse_non_negative_int(
        selected_slot,
        f"custom_sss_visual assertion {assertion.id!r} selected_slot",
    )
    if isinstance(visible_count, int) and not isinstance(visible_count, bool):
        if parsed_selected_slot >= visible_count:
            raise ValueError(
                f"custom_sss_visual assertion {assertion.id!r} selected_slot "
                f"must be less than visible_count"
            )
    for key in (
        "allow_hidden_slots",
        "require_cursor_alignment",
        "require_icon_style",
        "require_menu_metadata",
        "require_metadata_telemetry",
        "require_selected_name",
        "require_telemetry",
        "require_thumbnail_exact",
    ):
        if key in assertion.raw:
            parse_bool_field(
                assertion.raw[key],
                f"custom_sss_visual assertion {assertion.id!r} {key}",
            )
    if "color_distance_threshold" in assertion.raw:
        threshold = parse_finite_float_field(
            assertion.raw["color_distance_threshold"],
            f"custom_sss_visual assertion {assertion.id!r} color_distance_threshold",
        )
        if threshold < 0.0:
            raise ValueError(
                "custom_sss_visual assertion "
                f"{assertion.id!r} color_distance_threshold must be non-negative"
            )
    debug_overlay = assertion.raw.get("debug_overlay")
    if debug_overlay is not None and (
        not isinstance(debug_overlay, str) or not debug_overlay
    ):
        raise ValueError(
            f"custom_sss_visual assertion {assertion.id!r} debug_overlay "
            "must be a non-empty string"
        )


def validate_nullable_non_negative_int(value: Any, label: str) -> int | None:
    if value is None:
        return None
    return parse_non_negative_int(value, label)


def validate_nullable_finite_float(value: Any, label: str) -> float | None:
    if value is None:
        return None
    return parse_finite_float_field(value, label)


def validate_stage_landing_visual_target(raw: Any, *, assertion: ScenarioAssertion, index: int) -> None:
    label = f"stage_landing_visual assertion {assertion.id!r} targets[{index}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be an object")
    extra_keys = sorted(set(raw) - STAGE_LANDING_VISUAL_TARGET_KEYS)
    if extra_keys:
        raise ValueError(
            f"{label} has unsupported field(s): " + ", ".join(extra_keys)
        )
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError(f"{label} name must be a non-empty string")
    if not ACTION_ID_PATTERN.fullmatch(name):
        raise ValueError(
            f"{label} name may only contain letters, digits, underscore, dot, and dash"
        )
    screenshot = raw.get("screenshot")
    if not isinstance(screenshot, str) or not screenshot:
        raise ValueError(f"{label} screenshot must be a non-empty string")
    parse_finite_float_field(raw.get("x"), f"{label} x")
    parse_finite_float_field(raw.get("surface_y"), f"{label} surface_y")
    for key in ("expected_floor", "expected_material", "motion_index", "settle_frames"):
        if key in raw:
            validate_nullable_non_negative_int(raw[key], f"{label} {key}")
    for key in (
        "expected_custom_traction",
        "motion_y_span",
        "teleport_y",
        "x_tolerance",
    ):
        if key in raw:
            value = validate_nullable_finite_float(raw[key], f"{label} {key}")
            if (
                value is not None
                and key in {"motion_y_span", "x_tolerance"}
                and value < 0.0
            ):
                raise ValueError(f"{label} {key} must be non-negative")
    for key in ("block_type", "surface_id"):
        if key not in raw:
            continue
        value = raw[key]
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"{label} {key} must be null or a non-empty string")
    for key in ("expect_grounded", "require_training_hud", "require_visible_support"):
        if key in raw:
            parse_bool_field(raw[key], f"{label} {key}")
    for key in ("scene_key", "screenshot_action_id", "teleport_action_id"):
        if key not in raw:
            continue
        value = raw[key]
        if value is not None and (not isinstance(value, str) or not value):
            raise ValueError(f"{label} {key} must be null or a non-empty string")
        if (
            isinstance(value, str)
            and key.endswith("_action_id")
            and not ACTION_ID_PATTERN.fullmatch(value)
        ):
            raise ValueError(
                f"{label} {key} may only contain letters, digits, underscore, dot, and dash"
            )
    if "support_crop" in raw:
        crop = raw["support_crop"]
        if crop is not None:
            if not isinstance(crop, list) or len(crop) != 4:
                raise ValueError(
                    f"{label} support_crop must be null or a list of 4 integers"
                )
            parsed_crop = [
                parse_non_negative_int(value, f"{label} support_crop[{index}]")
                for index, value in enumerate(crop)
            ]
            if parsed_crop[2] <= parsed_crop[0] or parsed_crop[3] <= parsed_crop[1]:
                raise ValueError(
                    f"{label} support_crop right/bottom must be greater than left/top"
                )
    if "support_expected_rgb" in raw:
        colors = raw["support_expected_rgb"]
        if colors is not None:
            if not isinstance(colors, list):
                raise ValueError(
                    f"{label} support_expected_rgb must be null or a list of RGB triples"
                )
            for color_index, color in enumerate(colors):
                if not isinstance(color, list) or len(color) != 3:
                    raise ValueError(
                        f"{label} support_expected_rgb[{color_index}] must be an RGB triple"
                    )
                for channel_index, channel in enumerate(color):
                    parsed = parse_int_field(
                        channel,
                        f"{label} support_expected_rgb[{color_index}][{channel_index}]",
                    )
                    if parsed < 0 or parsed > 255:
                        raise ValueError(
                            f"{label} support_expected_rgb[{color_index}][{channel_index}] "
                            "must be 0..255"
                        )
    for key in ("support_color_tolerance", "support_min_color_ratio"):
        if key in raw:
            value = validate_nullable_finite_float(raw[key], f"{label} {key}")
            if value is not None and value < 0.0:
                raise ValueError(f"{label} {key} must be non-negative")
    if "manifest_line_ids" in raw:
        line_ids = raw["manifest_line_ids"]
        if not isinstance(line_ids, list):
            raise ValueError(f"{label} manifest_line_ids must be a list")
        seen_line_ids: set[int] = set()
        for line_index, line_id in enumerate(line_ids, start=1):
            parsed = parse_non_negative_int(
                line_id,
                f"{label} manifest_line_ids[{line_index}]",
            )
            if parsed in seen_line_ids:
                raise ValueError(
                    f"{label} manifest_line_ids contains duplicate value {parsed}"
                )
            seen_line_ids.add(parsed)


def validate_stage_landing_visual_assertion(assertion: ScenarioAssertion) -> None:
    if "probe_port" in assertion.raw:
        port = parse_int_field(
            assertion.raw["probe_port"],
            f"stage_landing_visual assertion {assertion.id!r} probe_port",
        )
        if port < 1 or port > 4:
            raise ValueError(
                f"stage_landing_visual assertion {assertion.id!r} probe_port must be 1..4"
            )
    targets = assertion.raw.get("targets")
    if not isinstance(targets, list) or not targets:
        raise ValueError(
            f"stage_landing_visual assertion {assertion.id!r} targets "
            "must be a non-empty list"
        )
    seen_names: set[str] = set()
    for index, target in enumerate(targets):
        validate_stage_landing_visual_target(target, assertion=assertion, index=index)
        target_name = str(target["name"])
        if target_name in seen_names:
            raise ValueError(
                f"stage_landing_visual assertion {assertion.id!r} targets "
                f"contains duplicate name {target_name!r}"
            )
        seen_names.add(target_name)


def validate_external_stage_visual_assertion(
    assertion: ScenarioAssertion,
) -> None:
    if "scene_key" in assertion.raw:
        scene_key = assertion.raw["scene_key"]
        if not isinstance(scene_key, str) or not scene_key:
            raise ValueError(
                f"external_stage_visual assertion {assertion.id!r} scene_key "
                "must be a non-empty string"
            )
    if "min_rows" in assertion.raw:
        parse_positive_int(
            assertion.raw["min_rows"],
            f"external_stage_visual assertion {assertion.id!r} min_rows",
        )
    if "min_total_visible_pobj_count" in assertion.raw:
        parse_non_negative_int(
            assertion.raw["min_total_visible_pobj_count"],
            f"external_stage_visual assertion {assertion.id!r} "
            "min_total_visible_pobj_count",
        )
    required_maps = assertion.raw.get("required_maps")
    if not isinstance(required_maps, list) or not required_maps:
        raise ValueError(
            f"external_stage_visual assertion {assertion.id!r} required_maps "
            "must be a non-empty list"
        )
    seen_map_ids: set[int] = set()
    for index, requirement in enumerate(required_maps):
        label = (
            f"external_stage_visual assertion {assertion.id!r} "
            f"required_maps[{index}]"
        )
        if not isinstance(requirement, dict):
            raise ValueError(f"{label} must be an object")
        extra_keys = sorted(set(requirement) - EXTERNAL_STAGE_VISUAL_MAP_KEYS)
        if extra_keys:
            raise ValueError(
                f"{label} has unsupported field(s): " + ", ".join(extra_keys)
            )
        if "map_id" not in requirement:
            raise ValueError(f"{label} must define map_id")
        map_id = parse_non_negative_int(requirement["map_id"], f"{label} map_id")
        if map_id in seen_map_ids:
            raise ValueError(f"{label} duplicates map_id {map_id}")
        seen_map_ids.add(map_id)
        if "min_visible_pobj_count" in requirement:
            parse_non_negative_int(
                requirement["min_visible_pobj_count"],
                f"{label} min_visible_pobj_count",
            )


def validate_stage_visual_sequence_assertion(assertion: ScenarioAssertion) -> None:
    screenshots = assertion.raw.get("screenshots")
    if not isinstance(screenshots, list) or len(screenshots) < 2:
        raise ValueError(
            f"stage_visual_sequence assertion {assertion.id!r} screenshots "
            "must contain at least two paths"
        )
    for index, screenshot in enumerate(screenshots):
        if not isinstance(screenshot, str) or not screenshot:
            raise ValueError(
                f"stage_visual_sequence assertion {assertion.id!r} "
                f"screenshots[{index}] must be a non-empty string"
            )
    if "min_distinct_images" in assertion.raw:
        minimum = parse_positive_int(
            assertion.raw["min_distinct_images"],
            f"stage_visual_sequence assertion {assertion.id!r} min_distinct_images",
        )
        if minimum > len(screenshots):
            raise ValueError(
                f"stage_visual_sequence assertion {assertion.id!r} "
                "min_distinct_images cannot exceed screenshot count"
            )
    if "min_pair_delta" in assertion.raw:
        delta = parse_finite_float_field(
            assertion.raw["min_pair_delta"],
            f"stage_visual_sequence assertion {assertion.id!r} min_pair_delta",
        )
        if delta < 0.0:
            raise ValueError(
                f"stage_visual_sequence assertion {assertion.id!r} "
                "min_pair_delta must be non-negative"
            )
    for key in ("require_all_distinct", "require_foreground_each"):
        if key in assertion.raw:
            parse_bool_field(
                assertion.raw[key],
                f"stage_visual_sequence assertion {assertion.id!r} {key}",
            )


def validate_moving_platform_runtime_assertion(assertion: ScenarioAssertion) -> None:
    for key in sorted(MOVING_PLATFORM_FLOAT_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = parse_finite_float_field(
            assertion.raw[key],
            f"moving_platform_runtime assertion {assertion.id!r} {key}",
        )
        if value < 0.0:
            raise ValueError(
                f"moving_platform_runtime assertion {assertion.id!r} {key} must be non-negative"
            )
    for key in sorted(MOVING_PLATFORM_INT_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        parse_non_negative_int(
            assertion.raw[key],
            f"moving_platform_runtime assertion {assertion.id!r} {key}",
        )
    for key in sorted(MOVING_PLATFORM_STRING_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"moving_platform_runtime assertion {assertion.id!r} {key} "
                "must be a non-empty string"
            )
    for key in ("expected_line_ids",):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, list) or not value:
            raise ValueError(
                f"moving_platform_runtime assertion {assertion.id!r} {key} "
                "must be a non-empty integer list"
            )
        for index, item in enumerate(value):
            parse_non_negative_int(
                item,
                f"moving_platform_runtime assertion {assertion.id!r} {key}[{index}]",
            )
    for key in ("expected_authored_start", "expected_authored_end"):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, dict):
            raise ValueError(
                f"moving_platform_runtime assertion {assertion.id!r} {key} "
                "must be an object"
            )
        for axis in ("x", "y"):
            parse_finite_float_field(
                value.get(axis),
                f"moving_platform_runtime assertion {assertion.id!r} {key}.{axis}",
            )
    if "expected_path_points" in assertion.raw:
        points = assertion.raw["expected_path_points"]
        if not isinstance(points, list) or not points:
            raise ValueError(
                f"moving_platform_runtime assertion {assertion.id!r} expected_path_points "
                "must be a non-empty list"
            )
        for index, point in enumerate(points):
            if not isinstance(point, dict):
                raise ValueError(
                    f"moving_platform_runtime assertion {assertion.id!r} "
                    f"expected_path_points[{index}] must be an object"
                )
            for axis in ("x", "y"):
                parse_finite_float_field(
                    point.get(axis),
                    "moving_platform_runtime assertion "
                    f"{assertion.id!r} expected_path_points[{index}].{axis}",
                )
    if "require_player_contact" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_player_contact"],
            f"moving_platform_runtime assertion {assertion.id!r} require_player_contact",
        )
    if "require_bidirectional_axis" in assertion.raw:
        axis = assertion.raw["require_bidirectional_axis"]
        if axis not in {"x", "y", "either"}:
            raise ValueError(
                "moving_platform_runtime assertion "
                f"{assertion.id!r} require_bidirectional_axis must be x, y, or either"
            )


def validate_meta_stage_runtime_assertion(assertion: ScenarioAssertion) -> None:
    for key in sorted(META_STAGE_RUNTIME_INT_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        label = f"meta_stage_runtime assertion {assertion.id!r} {key}"
        if key in {"min_binding_sample_count", "min_rows"}:
            parse_positive_int(assertion.raw[key], label)
        else:
            parse_non_negative_int(assertion.raw[key], label)
    for key in sorted(META_STAGE_RUNTIME_STRING_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"meta_stage_runtime assertion {assertion.id!r} {key} "
                "must be a non-empty string"
            )
    for key in sorted(META_STAGE_RUNTIME_BOOL_ASSERTION_FIELDS):
        if key in assertion.raw:
            parse_bool_field(
                assertion.raw[key],
                f"meta_stage_runtime assertion {assertion.id!r} {key}",
            )
    for key in sorted(META_STAGE_RUNTIME_FLOAT_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = parse_finite_float_field(
            assertion.raw[key],
            f"meta_stage_runtime assertion {assertion.id!r} {key}",
        )
        if value < 0.0:
            raise ValueError(
                f"meta_stage_runtime assertion {assertion.id!r} {key} must be non-negative"
            )


def validate_meta_stage_platform_motion_assertion(assertion: ScenarioAssertion) -> None:
    for key in (
        "min_rows",
        "min_applied_count",
        "motion_index",
        "selected_stage_index",
        "min_player_contact_rows",
        "min_player_contact_span_frames",
        "player_contact_frame_tolerance",
        "expected_wrapper_map_id",
        "expected_wrapper_child_index",
        "expected_visual_pobj_count",
        "expected_player_character_kind",
    ):
        if key in assertion.raw:
            parser = (
                parse_positive_int
                if key in {"min_rows", "min_player_contact_rows"}
                else parse_non_negative_int
            )
            parser(
                assertion.raw[key],
                f"meta_stage_platform_motion assertion {assertion.id!r} {key}",
            )
    if "player_port" in assertion.raw:
        port = parse_int_field(
            assertion.raw["player_port"],
            f"meta_stage_platform_motion assertion {assertion.id!r} player_port",
        )
        if port < 1 or port > 4:
            raise ValueError(
                f"meta_stage_platform_motion assertion {assertion.id!r} "
                "player_port must be 1..4"
            )
    for key in (
        "required_x_span",
        "min_y_span",
        "max_y_span",
        "authored_tolerance",
        "required_player_x_span",
        "player_min_delta",
        "visual_alignment_tolerance",
        "visual_bounds_tolerance",
    ):
        if key in assertion.raw:
            value = parse_finite_float_field(
                assertion.raw[key],
                f"meta_stage_platform_motion assertion {assertion.id!r} {key}",
            )
            if value < 0:
                raise ValueError(
                    f"meta_stage_platform_motion assertion {assertion.id!r} {key} "
                    "must be non-negative"
                )
    for key in ("expected_authored_start", "expected_authored_end"):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, dict):
            raise ValueError(
                f"meta_stage_platform_motion assertion {assertion.id!r} {key} "
                "must be an object"
            )
        parse_finite_float_field(
            value.get("x"),
            f"meta_stage_platform_motion assertion {assertion.id!r} {key}.x",
        )
        parse_finite_float_field(
            value.get("y"),
            f"meta_stage_platform_motion assertion {assertion.id!r} {key}.y",
        )
    if "component_id" in assertion.raw and not isinstance(assertion.raw["component_id"], str):
        raise ValueError(
            f"meta_stage_platform_motion assertion {assertion.id!r} component_id "
            "must be a string"
        )
    if "require_player_contact" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_player_contact"],
            f"meta_stage_platform_motion assertion {assertion.id!r} require_player_contact",
        )
    if "require_visual_alignment" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_visual_alignment"],
            f"meta_stage_platform_motion assertion {assertion.id!r} "
            "require_visual_alignment",
        )
    if "require_visual_world_bounds" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_visual_world_bounds"],
            f"meta_stage_platform_motion assertion {assertion.id!r} "
            "require_visual_world_bounds",
        )


def validate_meta_stage_sss_selection_assertion(assertion: ScenarioAssertion) -> None:
    parse_non_negative_int(
        assertion.raw.get("selected_slot"),
        f"meta_stage_sss_selection assertion {assertion.id!r} selected_slot",
    )
    parse_non_negative_int(
        assertion.raw.get("expected_meta_stage_index"),
        f"meta_stage_sss_selection assertion {assertion.id!r} expected_meta_stage_index",
    )
    for key in ("visible_count", "min_stage_select_rows"):
        if key in assertion.raw:
            parse_positive_int(
                assertion.raw[key],
                f"meta_stage_sss_selection assertion {assertion.id!r} {key}",
            )
    for key in ("require_metadata", "require_selected_state"):
        if key in assertion.raw:
            parse_bool_field(
                assertion.raw[key],
                f"meta_stage_sss_selection assertion {assertion.id!r} {key}",
            )
    if "menu_key" in assertion.raw:
        value = assertion.raw["menu_key"]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"meta_stage_sss_selection assertion {assertion.id!r} menu_key "
                "must be a non-empty string"
            )


def validate_stage_runtime_collision_assertion(assertion: ScenarioAssertion) -> None:
    has_package_summary = "package_summary" in assertion.raw
    has_expected_signature = "expected_signature" in assertion.raw
    if has_package_summary == has_expected_signature:
        raise ValueError(
            f"stage_runtime_collision assertion {assertion.id!r} must define exactly one of "
            "package_summary or expected_signature"
        )
    if has_expected_signature:
        signature = assertion.raw["expected_signature"]
        if not isinstance(signature, dict) or not signature:
            raise ValueError(
                f"stage_runtime_collision assertion {assertion.id!r} "
                "expected_signature must be a non-empty object"
            )
    for key in sorted(STAGE_RUNTIME_COLLISION_INT_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        label = f"stage_runtime_collision assertion {assertion.id!r} {key}"
        if key == "min_rows":
            parse_positive_int(assertion.raw[key], label)
        else:
            parse_non_negative_int(assertion.raw[key], label)
    for key in sorted(STAGE_RUNTIME_COLLISION_STRING_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"stage_runtime_collision assertion {assertion.id!r} {key} "
                "must be a non-empty string"
            )
    for key in ("require_signature_stable", "require_stage_identity_latched"):
        if key in assertion.raw:
            parse_bool_field(
                assertion.raw[key],
                f"stage_runtime_collision assertion {assertion.id!r} {key}",
            )


def validate_match_survival_assertion(assertion: ScenarioAssertion) -> None:
    for key in sorted(MATCH_SURVIVAL_INT_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = (
            parse_positive_int(assertion.raw[key], f"match_survival assertion {assertion.id!r} {key}")
            if key == "min_match_rows"
            else parse_non_negative_int(
                assertion.raw[key], f"match_survival assertion {assertion.id!r} {key}"
            )
        )
        if key == "min_player_rows" and value < 0:
            raise ValueError(
                f"match_survival assertion {assertion.id!r} min_player_rows must be non-negative"
            )
    for key in sorted(MATCH_SURVIVAL_RUNTIME_INT_ASSERTION_FIELDS):
        if key in assertion.raw:
            parse_non_negative_int(
                assertion.raw[key],
                f"match_survival assertion {assertion.id!r} {key}",
            )
    for key in sorted(MATCH_SURVIVAL_STRING_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"match_survival assertion {assertion.id!r} {key} must be a non-empty string"
            )
    if "require_stage_identity_latched" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_stage_identity_latched"],
            f"match_survival assertion {assertion.id!r} require_stage_identity_latched",
        )
    if "max_abs_position" in assertion.raw:
        max_abs_position = parse_finite_float_field(
            assertion.raw["max_abs_position"],
            f"match_survival assertion {assertion.id!r} max_abs_position",
        )
        if max_abs_position < 0.0:
            raise ValueError(
                f"match_survival assertion {assertion.id!r} max_abs_position must be non-negative"
            )
    if "required_player_ports" in assertion.raw:
        ports = assertion.raw["required_player_ports"]
        if not isinstance(ports, list) or not ports:
            raise ValueError(
                f"match_survival assertion {assertion.id!r} required_player_ports "
                "must be a non-empty list"
            )
        for index, port in enumerate(ports, start=1):
            parsed_port = parse_int_field(
                port,
                f"match_survival assertion {assertion.id!r} required_player_ports[{index}]",
            )
            if parsed_port < 1 or parsed_port > 4:
                raise ValueError(
                    f"match_survival assertion {assertion.id!r} required_player_ports[{index}] "
                    "must be 1..4"
                )
    if "required_quarantined_map_ids" in assertion.raw:
        map_ids = assertion.raw["required_quarantined_map_ids"]
        if not isinstance(map_ids, list) or not map_ids:
            raise ValueError(
                f"match_survival assertion {assertion.id!r} "
                "required_quarantined_map_ids must be a non-empty list"
            )
        for index, map_id in enumerate(map_ids):
            parsed = parse_non_negative_int(
                map_id,
                f"match_survival assertion {assertion.id!r} "
                f"required_quarantined_map_ids[{index}]",
            )
            if parsed >= 64:
                raise ValueError(
                    f"match_survival assertion {assertion.id!r} "
                    f"required_quarantined_map_ids[{index}] must be below 64"
                )


def validate_player_state_window_assertion(assertion: ScenarioAssertion) -> None:
    port = parse_int_field(
        assertion.raw.get("port", 1),
        f"player_state_window assertion {assertion.id!r} port",
    )
    if port < 1 or port > 4:
        raise ValueError(f"player_state_window assertion {assertion.id!r} port must be 1..4")

    for key in sorted(PLAYER_STATE_WINDOW_INT_ASSERTION_FIELDS - {"port"}):
        if key not in assertion.raw:
            continue
        label = f"player_state_window assertion {assertion.id!r} {key}"
        if key in {"frame_window", "max_frame_gap", "min_consecutive_rows", "min_rows"}:
            parse_positive_int(assertion.raw[key], label)
        elif key == "floor_index":
            floor_index = parse_int_field(assertion.raw[key], label)
            if floor_index < -1:
                raise ValueError(f"{label} must be -1 or greater")
        else:
            parse_non_negative_int(assertion.raw[key], label)

    for key in sorted(PLAYER_STATE_WINDOW_FLOAT_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = parse_finite_float_field(
            assertion.raw[key],
            f"player_state_window assertion {assertion.id!r} {key}",
        )
        if (
            key
            in {
                "damage_percent",
                "max_abs_position",
                "max_damage_percent",
                "max_speed",
                "min_abs_floor_normal_x",
                "min_damage_percent",
                "tolerance",
                "x_tolerance",
                "y_tolerance",
            }
            and value < 0.0
        ):
            raise ValueError(f"player_state_window assertion {assertion.id!r} {key} must be non-negative")

    if "min_damage_percent" in assertion.raw and "max_damage_percent" in assertion.raw:
        minimum = float(assertion.raw["min_damage_percent"])
        maximum = float(assertion.raw["max_damage_percent"])
        if maximum < minimum:
            raise ValueError(
                f"player_state_window assertion {assertion.id!r} max_damage_percent "
                "must be >= min_damage_percent"
            )

    for key in sorted(PLAYER_STATE_WINDOW_STRING_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"player_state_window assertion {assertion.id!r} {key} "
                "must be a non-empty string"
            )

    if "start_frame" in assertion.raw and "end_frame" in assertion.raw:
        start = parse_non_negative_int(
            assertion.raw["start_frame"],
            f"player_state_window assertion {assertion.id!r} start_frame",
        )
        end = parse_non_negative_int(
            assertion.raw["end_frame"],
            f"player_state_window assertion {assertion.id!r} end_frame",
        )
        if end < start:
            raise ValueError(
                f"player_state_window assertion {assertion.id!r} end_frame must be >= start_frame"
            )

    for key in (
        "require_floor_clone",
        "require_match_identity_stable",
        "require_stage_identity_latched",
    ):
        if key in assertion.raw:
            parse_bool_field(
                assertion.raw[key],
                f"player_state_window assertion {assertion.id!r} {key}",
            )
    if "floor_index_any" in assertion.raw:
        parse_unique_int_list(
            assertion.raw["floor_index_any"],
            f"player_state_window assertion {assertion.id!r} floor_index_any",
            min_value=-1,
        )
    if "floor_index" in assertion.raw and "floor_index_any" in assertion.raw:
        raise ValueError(
            f"player_state_window assertion {assertion.id!r} must not define both "
            "floor_index and floor_index_any"
        )


def parse_unique_int_list(value: Any, label: str, *, min_value: int = 0) -> list[int]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a non-empty list")
    seen: set[int] = set()
    parsed_values: list[int] = []
    for index, item in enumerate(value, start=1):
        parsed = parse_int_field(item, f"{label}[{index}]")
        if parsed < min_value:
            raise ValueError(f"{label}[{index}] must be >= {min_value}")
        if parsed in seen:
            raise ValueError(f"{label} contains duplicate value {parsed}")
        seen.add(parsed)
        parsed_values.append(parsed)
    return parsed_values


def validate_stage_select_navigation_assertion(assertion: ScenarioAssertion) -> None:
    if "expected_path" in assertion.raw:
        expected_path = parse_unique_int_list(
            assertion.raw.get("expected_path"),
            f"stage_select_navigation assertion {assertion.id!r} expected_path",
        )
    elif "package_summary" in assertion.raw:
        expected_path = []
    else:
        raise ValueError(
            f"stage_select_navigation assertion {assertion.id!r} expected_path "
            "is required unless package_summary is defined"
        )
    if "visible_count" in assertion.raw:
        parse_positive_int(
            assertion.raw["visible_count"],
            f"stage_select_navigation assertion {assertion.id!r} visible_count",
        )
    if "visible_slots" in assertion.raw:
        parse_unique_int_list(
            assertion.raw["visible_slots"],
            f"stage_select_navigation assertion {assertion.id!r} visible_slots",
        )
    if "selected_slot" in assertion.raw:
        parse_non_negative_int(
            assertion.raw["selected_slot"],
            f"stage_select_navigation assertion {assertion.id!r} selected_slot",
        )
    if assertion.raw.get("exact_path") is not None:
        parse_bool_field(
            assertion.raw["exact_path"],
            f"stage_select_navigation assertion {assertion.id!r} exact_path",
        )
    if "require_stage_identity_latched" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_stage_identity_latched"],
            "stage_select_navigation assertion "
            f"{assertion.id!r} require_stage_identity_latched",
        )
    if "require_normal_hover" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_normal_hover"],
            f"stage_select_navigation assertion {assertion.id!r} require_normal_hover",
        )
    for key in (
        "expected_stage_select_load_id",
        "stage_select_load_id",
        "expected_internal_stage_id",
        "internal_stage_id",
        "min_match_rows",
        "min_player_rows",
    ):
        if key not in assertion.raw:
            continue
        label = f"stage_select_navigation assertion {assertion.id!r} {key}"
        if key == "min_match_rows":
            parse_positive_int(assertion.raw[key], label)
        else:
            parse_non_negative_int(assertion.raw[key], label)
    if "required_player_ports" in assertion.raw:
        parse_port_list(
            assertion.raw["required_player_ports"],
            f"stage_select_navigation assertion {assertion.id!r} required_player_ports",
        )
    for key in (
        "custom_stage_dat_path",
        "dat_path",
        "expected_stage_key",
        "stage_key",
        "menu_key",
        "match_scene_key",
        "package_summary",
    ):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"stage_select_navigation assertion {assertion.id!r} {key} "
                "must be a non-empty string"
            )
    if "custom_stage_dat_path" in assertion.raw and "dat_path" in assertion.raw:
        raise ValueError(
            f"stage_select_navigation assertion {assertion.id!r} must define only one of "
            "custom_stage_dat_path or dat_path"
        )
    if (
        "expected_stage_select_load_id" in assertion.raw
        and "stage_select_load_id" in assertion.raw
    ):
        raise ValueError(
            f"stage_select_navigation assertion {assertion.id!r} must define only one of "
            "expected_stage_select_load_id or stage_select_load_id"
        )
    if "expected_internal_stage_id" in assertion.raw and "internal_stage_id" in assertion.raw:
        raise ValueError(
            f"stage_select_navigation assertion {assertion.id!r} must define only one of "
            "expected_internal_stage_id or internal_stage_id"
        )
    if "expected_stage_key" in assertion.raw and "stage_key" in assertion.raw:
        raise ValueError(
            f"stage_select_navigation assertion {assertion.id!r} must define only one of "
            "expected_stage_key or stage_key"
        )
    if "visible_count" in assertion.raw and "visible_slots" in assertion.raw:
        visible_count = int(assertion.raw["visible_count"])
        visible_slots = parse_unique_int_list(
            assertion.raw["visible_slots"],
            f"stage_select_navigation assertion {assertion.id!r} visible_slots",
        )
        if visible_count != len(visible_slots):
            raise ValueError(
                f"stage_select_navigation assertion {assertion.id!r} visible_count "
                "must match visible_slots length"
            )
    if "expected_path" in assertion.raw and len(expected_path) < 1:
        raise ValueError(
            f"stage_select_navigation assertion {assertion.id!r} expected_path "
            "must contain at least one slot"
        )


def parse_port_list(value: Any, label: str) -> set[int]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{label} must be a non-empty list")
    ports: set[int] = set()
    for index, port in enumerate(value, start=1):
        parsed_port = parse_int_field(port, f"{label}[{index}]")
        if parsed_port < 1 or parsed_port > 4:
            raise ValueError(f"{label}[{index}] must be 1..4")
        if parsed_port in ports:
            raise ValueError(f"{label} contains duplicate port {parsed_port}")
        ports.add(parsed_port)
    return ports


def validate_spawn_positions_assertion(assertion: ScenarioAssertion) -> None:
    source_keys = [
        key
        for key in ("expected_positions", "stage_json", "package_summary")
        if key in assertion.raw
    ]
    if len(source_keys) != 1:
        raise ValueError(
            f"spawn_positions assertion {assertion.id!r} must define exactly one of "
            "expected_positions, stage_json, or package_summary"
        )

    for key in sorted(SPAWN_POSITION_INT_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        label = f"spawn_positions assertion {assertion.id!r} {key}"
        if key == "frame_window":
            parse_positive_int(assertion.raw[key], label)
        else:
            parse_non_negative_int(assertion.raw[key], label)
    for key in sorted(SPAWN_POSITION_STRING_ASSERTION_FIELDS):
        if key not in assertion.raw:
            continue
        value = assertion.raw[key]
        if not isinstance(value, str) or not value:
            raise ValueError(
                f"spawn_positions assertion {assertion.id!r} {key} "
                "must be a non-empty string"
            )

    if "ports" in assertion.raw:
        parse_port_list(assertion.raw["ports"], f"spawn_positions assertion {assertion.id!r} ports")
    if "require_stage_identity_latched" in assertion.raw:
        parse_bool_field(
            assertion.raw["require_stage_identity_latched"],
            f"spawn_positions assertion {assertion.id!r} require_stage_identity_latched",
        )

    for key in ("max_abs_position", "tolerance", "x_tolerance", "y_tolerance"):
        if key not in assertion.raw:
            continue
        value = parse_finite_float_field(
            assertion.raw[key],
            f"spawn_positions assertion {assertion.id!r} {key}",
        )
        if value < 0.0:
            raise ValueError(f"spawn_positions assertion {assertion.id!r} {key} must be non-negative")

    if "expected_positions" in assertion.raw:
        positions = assertion.raw["expected_positions"]
        if not isinstance(positions, list) or not positions:
            raise ValueError(
                f"spawn_positions assertion {assertion.id!r} expected_positions "
                "must be a non-empty list"
            )
        seen_ports: set[int] = set()
        for index, position in enumerate(positions, start=1):
            label = f"spawn_positions assertion {assertion.id!r} expected_positions[{index}]"
            if not isinstance(position, dict):
                raise ValueError(f"{label} must be an object")
            extra_keys = sorted(set(position) - {"port", "x", "y"})
            if extra_keys:
                raise ValueError(f"{label} has unsupported field(s): " + ", ".join(extra_keys))
            port = parse_int_field(position.get("port"), f"{label} port")
            if port < 1 or port > 4:
                raise ValueError(f"{label} port must be 1..4")
            if port in seen_ports:
                raise ValueError(
                    f"spawn_positions assertion {assertion.id!r} expected_positions "
                    f"contains duplicate port {port}"
                )
            seen_ports.add(port)
            parse_finite_float_field(position.get("x"), f"{label} x")
            parse_finite_float_field(position.get("y"), f"{label} y")


def validate_event_trigger_where(action: ScenarioAction) -> None:
    if action.trigger.get("type") != "event":
        return
    kind = str(action.trigger.get("kind"))
    if kind not in SUPPORTED_EVENT_TRIGGER_KINDS:
        raise ValueError(f"Unsupported event trigger kind for action {action.id!r}: {kind}")
    allowed = EVENT_TRIGGER_WHERE_KEYS_BY_KIND.get(kind)
    where = action.trigger.get("where", {})
    if not isinstance(where, dict):
        raise ValueError(f"{kind} trigger where clause must be an object")
    unsupported = sorted(set(where) - allowed)
    if unsupported:
        fields = ", ".join(unsupported)
        raise ValueError(
            f"{kind} trigger for action {action.id!r} uses unsupported where field(s): {fields}"
        )
    for key, value in where.items():
        if key in NATIVE_EVENT_TRIGGER_WHERE_VALUE_TYPES:
            validate_native_event_trigger_where_value(action.id, kind, key, value)


def validate_native_event_trigger_where_value(
    action_id: str, kind: str, key: str, value: Any
) -> None:
    value_type = NATIVE_EVENT_TRIGGER_WHERE_VALUE_TYPES[key]
    label = f"{kind} trigger for action {action_id!r} where.{key}"
    if value_type == "string":
        if not isinstance(value, str):
            raise ValueError(f"{label} must be a string")
        return
    if value_type == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{label} must be a boolean")
        return
    if value_type == "u32":
        parsed = parse_non_negative_int(value, label)
        if parsed > U32_MAX:
            raise ValueError(f"{label} exceeds u32 range")
        return
    if value_type == "u8":
        parsed = parse_non_negative_int(value, label)
        if parsed > U8_MAX:
            raise ValueError(f"{label} exceeds u8 range")
        return
    if value_type == "int":
        parse_int_field(value, label)
        return
    raise AssertionError(f"unknown native trigger where value type: {value_type}")


def default_video_output_path(action: ScenarioAction) -> str:
    fmt = normalize_video_format(action.id, action.raw.get("format", "avi"))
    mode = normalize_video_start_mode(action.id, action.raw.get("mode", "ffmpeg"))
    default_name = f"video.{fmt}" if mode != "images" else "video"
    return f".runtime/artifacts/{default_name}"


def output_path_for_action(action: ScenarioAction) -> str | None:
    if action.kind not in OUTPUT_PATH_ACTION_TYPES:
        return None
    if action.kind == "video_start":
        return str(action.raw.get("path") or default_video_output_path(action))
    return str(action.raw["path"])


def canonical_scenario_path(raw_path: str) -> Path:
    path = Path(raw_path).expanduser()
    if path.is_absolute():
        return path.resolve()
    return (repo_root() / path).resolve()


def validate_unique_output_paths(actions: list[ScenarioAction]) -> None:
    seen: dict[Path, str] = {}
    for action in actions:
        raw_path = output_path_for_action(action)
        if raw_path is None:
            continue
        path = canonical_scenario_path(raw_path)
        if path in seen:
            raise ValueError(
                f"actions {seen[path]!r} and {action.id!r} write the same output path: {raw_path}"
            )
        seen[path] = action.id


def validate_scenario(scenario: dict[str, Any]) -> list[ScenarioAction]:
    if not isinstance(scenario, dict):
        raise ValueError("scenario file must contain a JSON object")
    validate_scenario_metadata(scenario)
    validate_runtime_config(scenario)
    validate_boot_config(scenario)
    if not isinstance(scenario.get("actions", []), list):
        raise ValueError("scenario 'actions' must be a list when present")
    actions = load_actions(scenario)
    assertions = load_assertions(scenario)
    for action in actions:
        validate_action(action)
    for assertion in assertions:
        validate_assertion(assertion)
    validate_video_action_order(actions)
    validate_unique_output_paths(actions)
    return actions


def validate_scenario_metadata(scenario: dict[str, Any]) -> None:
    extra_keys = sorted(set(scenario) - SCENARIO_KEYS)
    if extra_keys:
        raise ValueError("scenario has unsupported top-level field(s): " + ", ".join(extra_keys))
    if "description" in scenario:
        description = scenario["description"]
        if not isinstance(description, str) or not description.strip():
            raise ValueError("scenario description must be a non-empty string")
    if "calibration_sources" in scenario:
        sources = scenario["calibration_sources"]
        if not isinstance(sources, list):
            raise ValueError("scenario calibration_sources must be a list of strings")
        for index, source in enumerate(sources, start=1):
            if not isinstance(source, str) or not source:
                raise ValueError(
                    f"scenario calibration_sources entry {index} must be a non-empty string"
                )
    if "manifest_stage_targets" in scenario:
        validate_manifest_stage_targets_config(scenario["manifest_stage_targets"])


def validate_manifest_stage_reference(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} must be a non-empty string")
    if not ACTION_ID_PATTERN.fullmatch(value):
        raise ValueError(
            f"{label} may only contain letters, digits, underscore, dot, and dash"
        )
    return value


def validate_manifest_stage_selector(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        raise ValueError(f"{label} selector must be a non-empty object")
    extra_keys = sorted(set(value) - MANIFEST_STAGE_SELECTOR_KEYS)
    if extra_keys:
        raise ValueError(f"{label} selector has unsupported field(s): " + ", ".join(extra_keys))
    for key, item in value.items():
        item_label = f"{label} selector.{key}"
        if key in {
            "external_kind",
            "internal_stage_id",
            "load_id",
            "physical_stage_id",
            "runtime_stage_id",
            "slot",
            "slot_index",
        }:
            parse_non_negative_int(item, item_label)
        else:
            if not isinstance(item, str) or not item:
                raise ValueError(f"{item_label} must be a non-empty string")
    return dict(value)


def validate_manifest_stage_targets_config(value: Any) -> None:
    if not isinstance(value, dict) or not value:
        raise ValueError("scenario manifest_stage_targets must be a non-empty object")
    for key, target in value.items():
        validate_manifest_stage_reference(key, "scenario manifest_stage_targets key")
        label = f"scenario manifest_stage_targets.{key}"
        if not isinstance(target, dict):
            raise ValueError(f"{label} must be an object")
        extra_keys = sorted(set(target) - MANIFEST_STAGE_TARGET_KEYS)
        if extra_keys:
            raise ValueError(f"{label} has unsupported field(s): " + ", ".join(extra_keys))
        manifest = target.get("manifest")
        if not isinstance(manifest, str) or not manifest:
            raise ValueError(f"{label} manifest must be a non-empty string")
        validate_manifest_stage_selector(target.get("selector"), label)


def validate_runtime_config(scenario: dict[str, Any]) -> None:
    if "timeout_seconds" in scenario:
        timeout = scenario["timeout_seconds"]
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise ValueError("scenario timeout_seconds must be a positive number")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("scenario timeout_seconds must be a positive finite number")
    if "completion_grace_seconds" in scenario:
        grace = scenario["completion_grace_seconds"]
        if isinstance(grace, bool) or not isinstance(grace, (int, float)):
            raise ValueError("scenario completion_grace_seconds must be a non-negative number")
        if not math.isfinite(grace) or grace < 0:
            raise ValueError(
                "scenario completion_grace_seconds must be a non-negative finite number"
            )
    if "exit_when_complete" in scenario and not isinstance(scenario["exit_when_complete"], bool):
        raise ValueError("scenario exit_when_complete must be a boolean")


def validate_boot_config(scenario: dict[str, Any]) -> None:
    if "boot" not in scenario:
        return
    boot = scenario["boot"]
    if not isinstance(boot, dict):
        raise ValueError("scenario 'boot' must be an object when present")
    extra_keys = sorted(set(boot) - BOOT_KEYS)
    if extra_keys:
        raise ValueError("boot has unsupported field(s): " + ", ".join(extra_keys))
    for field in sorted(BOOT_PATH_FIELDS):
        value = boot.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or not value:
            raise ValueError(f"boot.{field} must be a non-empty string")
    if "manual_external_iso" in boot and not isinstance(boot["manual_external_iso"], bool):
        raise ValueError("boot.manual_external_iso must be a boolean when present")
    if "fresh_stage_editor_card" in boot and not isinstance(
        boot["fresh_stage_editor_card"], bool
    ):
        raise ValueError("boot.fresh_stage_editor_card must be a boolean when present")
    if "visual_keepalive_interval_frames" in boot:
        interval = boot["visual_keepalive_interval_frames"]
        if isinstance(interval, bool) or not isinstance(interval, int):
            raise ValueError(
                "boot.visual_keepalive_interval_frames must be a non-negative integer"
            )
        if interval < 0:
            raise ValueError(
                "boot.visual_keepalive_interval_frames must be a non-negative integer"
            )
        if 0 < interval < 60:
            raise ValueError(
                "boot.visual_keepalive_interval_frames must be 0 or at least 60"
            )
    config = boot.get("config", [])
    if not isinstance(config, list):
        raise ValueError("boot.config must be a list of Dolphin -C override strings")
    for index, value in enumerate(config, start=1):
        if not isinstance(value, str) or not value:
            raise ValueError(f"boot.config entry {index} must be a non-empty string")


def validate_runtime_action_paths(root: Path, actions: list[ScenarioAction]) -> None:
    for action in actions:
        if action.kind == "load_state":
            path = resolve_action_path(root, str(action.raw["path"]))
            if not path.is_file():
                raise FileNotFoundError(f"load_state action {action.id!r} path does not exist: {path}")
        if action.kind == "meta_stage_bundle":
            path = resolve_action_path(root, str(action.raw["bundle"]))
            if not path.is_file():
                raise FileNotFoundError(
                    f"meta_stage_bundle action {action.id!r} bundle does not exist: {path}"
                )


def required_dolphin_binary_markers(actions: list[ScenarioAction]) -> set[bytes]:
    markers = set(BASE_DOLPHIN_TELEMETRY_MARKERS)
    for action in actions:
        trigger = action.trigger
        if trigger.get("type") != "event":
            continue
        kind = trigger.get("kind")
        if isinstance(kind, str) and kind:
            markers.add(kind.encode("utf-8"))
        where = trigger.get("where", {})
        if isinstance(where, dict):
            markers.update(str(key).encode("utf-8") for key in where)
    return markers


def validate_dolphin_binary_supports_actions(
    dolphin: Path, actions: list[ScenarioAction]
) -> None:
    payload = dolphin.read_bytes()
    missing = [
        marker.decode("utf-8", errors="replace")
        for marker in sorted(required_dolphin_binary_markers(actions))
        if marker not in payload
    ]
    if missing:
        raise RuntimeError(
            f"Dolphin binary {dolphin} is missing required agent telemetry marker(s): "
            + ", ".join(missing)
            + ". Rebuild the selected Dolphin target or use "
            "./dolphin-emu/build-agent/Binaries/dolphin-emu-nogui."
        )


def validate_video_action_order(actions: list[ScenarioAction]) -> None:
    video_start: ScenarioAction | None = None
    for action in actions:
        if action.kind == "video_start":
            if video_start is not None:
                raise ValueError(
                    f"video_start action {video_start.id!r} must be followed by a video_stop "
                    f"before video_start action {action.id!r}"
                )
            video_start = action
        elif action.kind == "video_stop":
            if video_start is None:
                raise ValueError(f"video_stop action {action.id!r} must follow a video_start action")
            if (
                video_start.resolved_frame is not None
                and action.resolved_frame is not None
                and action.resolved_frame < video_start.resolved_frame
            ):
                raise ValueError(
                    f"video_stop action {action.id!r} is scheduled before "
                    f"video_start action {video_start.id!r}"
                )
            action.paired_video_start = video_start
            video_start = None
    if video_start is not None:
        raise ValueError(
            f"video_start action {video_start.id!r} must be followed by a video_stop action"
        )


def next_batch_path(control: Path, action_id: str) -> Path:
    stamp = f"{time.time_ns():020d}"
    safe_action_id = action_id.replace("/", "_")
    return input_batch_dir(control) / f"{stamp}_{safe_action_id}.json"


def next_action_path(control: Path, action_id: str) -> tuple[Path, int]:
    sequence = time.time_ns()
    stamp = f"{sequence:020d}"
    safe_action_id = action_id.replace("/", "_")
    return action_batch_dir(control) / f"{stamp}_{safe_action_id}.json", sequence


def build_scripted_input_entries(action: ScenarioAction) -> list[dict[str, Any]]:
    default_pad = parse_pad(action.raw.get("pad", 1))
    if "entries" in action.raw:
        return normalize_relative_entries(action.raw["entries"], default_pad)
    return compile_steps(action.raw.get("steps", []), 0, default_pad)


def normalize_video_start_mode(action_id: str, raw_mode: Any) -> str:
    mode = str(raw_mode)
    if mode not in VIDEO_START_MODES:
        valid_modes = ", ".join(sorted(VIDEO_START_MODES))
        raise ValueError(f"video_start action {action_id!r} mode must be one of: {valid_modes}")
    return mode


def normalize_video_format(action_id: str, raw_format: Any) -> str:
    if not isinstance(raw_format, str) or not raw_format:
        raise ValueError(f"video_start action {action_id!r} format must be a non-empty token")
    if not VIDEO_FORMAT_PATTERN.fullmatch(raw_format):
        raise ValueError(
            f"video_start action {action_id!r} format may only contain letters, digits, underscore, and dash"
        )
    return raw_format


def submit_scripted_input_action(control: Path, action: ScenarioAction) -> None:
    if action.transport != "scripted":
        raise ValueError(f"run-scenario only supports scripted input actions, got {action.transport!r}")
    trigger = action.trigger
    if action.resolved_frame is not None:
        trigger = {"type": "frame", "frame": int(action.resolved_frame)}
    payload = {
        "schema": INPUT_BATCH_SCHEMA,
        "action_id": action.id,
        "trigger": trigger,
        "entries": build_scripted_input_entries(action),
    }
    batch_path = next_batch_path(control, action.id)
    payload["batch_id"] = batch_path.stem
    write_json_atomic(batch_path, payload)
    action.submission = payload
    action.submitted = True
    action.completed = False


def extract_event_action_id(event: dict[str, Any]) -> str | None:
    payload = event.get("payload", {})
    if isinstance(event.get("action_id"), str):
        return str(event["action_id"])
    if isinstance(payload, dict):
        if isinstance(payload.get("action_id"), str):
            return str(payload["action_id"])
        request = payload.get("request")
        if isinstance(request, dict) and isinstance(request.get("action_id"), str):
            return str(request["action_id"])
    return None


def completion_event_kind(action: ScenarioAction) -> str:
    if action.kind == "input":
        return "input.script.loaded"
    if action.kind == "fighter_teleport":
        return "fighter.teleported"
    if action.kind == "guest_write":
        return "guest_memory.poked"
    if action.kind == "meta_stage_bundle":
        return "guest_memory.poked"
    if action.kind == "load_state":
        return "savestate.loaded"
    if action.kind == "video_start":
        return "video.started"
    if action.kind == "video_stop":
        return "video.stopped"
    if action.kind == "stop":
        return "emulation.stop_requested"
    if action.kind == "savestate":
        return "savestate.saved"
    if action.kind == "screenshot":
        return "screenshot.saved"
    raise ValueError(f"Unsupported scenario action type: {action.kind}")


def action_summary(action: ScenarioAction) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "id": action.id,
        "kind": action.kind,
        "transport": action.transport,
        "trigger": action.trigger,
        "resolved_frame": action.resolved_frame,
        "submitted": action.submitted,
        "armed": action.armed,
        "completed": action.completed,
        "match_count": action.match_count,
        "raw": action.raw,
    }
    if action.submission is not None:
        summary["submission"] = action.submission
    return summary


def complete_action(
    action: ScenarioAction,
    *,
    in_flight: dict[str, ScenarioAction],
) -> None:
    action.completed = True
    action.armed = False
    in_flight.pop(action.id, None)


def complete_redundant_stop_actions(
    actions: list[ScenarioAction],
    *,
    in_flight: dict[str, ScenarioAction],
) -> None:
    if not any(
        action.completed and action.kind == "stop" and action.trigger.get("type") != "frame"
        for action in actions
    ):
        return
    for action in actions:
        if (
            action.kind == "stop"
            and action.trigger.get("type") == "frame"
            and not action.completed
        ):
            complete_action(action, in_flight=in_flight)


def submit_non_input_action(
    root: Path, control: Path, action: ScenarioAction, offsets_path: Path | None = None
) -> None:
    trigger_payload = native_non_input_trigger(action.trigger)
    if trigger_payload is None:
        if action.resolved_frame is None:
            raise ValueError(f"Action {action.id} is not yet frame-resolved and has no native trigger")
        trigger_payload = {
            "type": "frame",
            "frame": int(action.resolved_frame),
        }

    batch_path, sequence = next_action_path(control, action.id)
    payload_kind = "guest_write" if action.kind == "meta_stage_bundle" else action.kind
    payload: dict[str, Any] = {
        "schema": ACTION_BATCH_SCHEMA,
        "action_id": action.id,
        "kind": payload_kind,
        "sequence": sequence,
        "trigger": trigger_payload,
    }

    if action.kind in {"screenshot", "savestate", "load_state"}:
        path = resolve_action_path(root, action.raw["path"])
        if action.kind == "load_state":
            if not path.is_file():
                raise FileNotFoundError(f"load_state action {action.id!r} path does not exist: {path}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
        payload["path"] = str(path)
    elif action.kind == "fighter_teleport":
        payload.update(normalize_fighter_teleport(action.id, action.raw))
    elif action.kind == "guest_write":
        unresolved_manifest_fields = [
            key
            for key in ("manifest_stage_cursor_snap", "manifest_stage_select")
            if key in action.raw
        ]
        if unresolved_manifest_fields:
            raise ValueError(
                f"guest_write action {action.id!r} still has unresolved "
                f"{unresolved_manifest_fields[0]}"
            )
        payload["writes"] = normalize_guest_writes(action.raw, offsets_path)
    elif action.kind == "meta_stage_bundle":
        if offsets_path is None:
            raise ValueError(
                f"meta_stage_bundle action {action.id!r} requires an offsets file"
            )
        bundle_path = resolve_action_path(root, str(action.raw["bundle"]))
        stage_index = int(action.raw.get("stage_index", 0))
        buffer_size = int(
            action.raw.get(
                "buffer_size",
                build_meta_stage_runtime_actions.DEFAULT_BUFFER_SIZE,
            )
        )
        runtime_summary = build_meta_stage_runtime_actions.build_runtime_action_summary(
            bundle_path=bundle_path,
            offsets_path=offsets_path,
            stage_index=stage_index,
            frame=int(action.resolved_frame or 0),
            action_id=action.id,
            buffer_size=buffer_size,
            populate_sss=bool(action.raw.get("populate_sss", False)),
            sss_start_slot=int(action.raw.get("sss_start_slot", 0)),
            sss_physical_stage_id=(
                int(action.raw["sss_physical_stage_id"])
                if "sss_physical_stage_id" in action.raw
                else None
            ),
        )
        payload["writes"] = runtime_summary["action"]["writes"]
        payload["meta_stage_bundle"] = {
            "schema": build_meta_stage_runtime_actions.SCHEMA,
            "bundle_file": runtime_summary["bundle_file"],
            "offsets_file": runtime_summary["offsets_file"],
            "stage_index": runtime_summary["stage_index"],
            "stage_count": runtime_summary["stage_count"],
            "sss": runtime_summary["sss"],
            "buffer_size": runtime_summary["buffer_size"],
            "write_count": runtime_summary["write_count"],
            "symbols": runtime_summary["symbols"],
        }
    elif action.kind == "video_start":
        fmt = normalize_video_format(action.id, action.raw.get("format", "avi"))
        mode = normalize_video_start_mode(action.id, action.raw.get("mode", "ffmpeg"))
        default_name = f"video.{fmt}" if mode != "images" else "video"
        path = resolve_action_path(
            root, action.raw.get("path") or str(control.parent / "artifacts" / default_name)
        )
        if mode == "images":
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
        payload["path"] = str(path)
        payload["format"] = fmt
        payload["mode"] = mode
    elif action.kind in {"stop", "video_stop"}:
        pass
    else:
        raise ValueError(f"Unsupported scenario action type: {action.kind}")

    write_json_atomic(batch_path, payload)
    action.submission = payload
    action.submitted = True
    action.armed = True


def prepare_visual_keepalive(
    *,
    root: Path,
    control: Path,
    actions: list[ScenarioAction],
    interval_frames: Any,
) -> dict[str, Any] | None:
    if interval_frames is None:
        return None
    if isinstance(interval_frames, bool) or not isinstance(interval_frames, int):
        raise ValueError("boot.visual_keepalive_interval_frames must be an integer")
    if interval_frames == 0:
        return {
            "enabled": False,
            "interval_frames": 0,
            "until_frame": 0,
            "submitted_count": 0,
            "artifact_path": str(resolve_action_path(root, VISUAL_KEEPALIVE_ARTIFACT)),
        }
    if interval_frames < 60:
        raise ValueError("boot.visual_keepalive_interval_frames must be at least 60")

    frame_limits = [
        int(action.resolved_frame)
        for action in actions
        if action.resolved_frame is not None
    ]
    frame_limits.extend(
        int(action.trigger.get("after_frames", 0)) + 2000
        for action in actions
        if action.trigger.get("type") == "event"
    )
    until_frame = max(frame_limits, default=interval_frames)
    keepalive_path = resolve_action_path(root, VISUAL_KEEPALIVE_ARTIFACT)
    keepalive_path.unlink(missing_ok=True)
    submitted_frames: list[int] = []
    for frame in range(interval_frames, until_frame + 1, interval_frames):
        action = ScenarioAction(
            raw={"type": "screenshot", "path": VISUAL_KEEPALIVE_ARTIFACT},
            id=f"__visual_keepalive_{frame:08d}",
            kind="screenshot",
            transport=None,
            trigger={"type": "frame", "frame": frame},
            resolved_frame=frame,
        )
        submit_non_input_action(root, control, action)
        submitted_frames.append(frame)
    return {
        "enabled": True,
        "interval_frames": interval_frames,
        "until_frame": until_frame,
        "submitted_count": len(submitted_frames),
        "artifact_path": str(keepalive_path),
    }


def expected_action_output_path(root: Path, action: ScenarioAction) -> Path | None:
    if action.submission is not None and isinstance(action.submission.get("path"), str):
        return Path(str(action.submission["path"]))
    if "path" in action.raw:
        return resolve_action_path(root, str(action.raw["path"]))
    return None


def output_artifact_has_data(path: Path) -> bool:
    if path.is_dir():
        return any(child.is_file() and child.stat().st_size > 0 for child in path.iterdir())
    return path.is_file() and path.stat().st_size > 0


def canonicalize_config_override(override: str) -> str:
    """Translate internal/legacy config system labels to Dolphin CLI names."""
    key, separator, value = override.partition("=")
    if not separator:
        return override
    system, dot, remainder = key.strip().partition(".")
    if not dot:
        return override
    system = {"Main": "Dolphin", "GFX": "Graphics"}.get(system, system)
    return f"{system}.{remainder}={value}"


def collapse_config_overrides(config_overrides: list[str]) -> list[str]:
    """Canonicalize config keys and keep only each key's final value."""
    collapsed: list[str | None] = []
    key_indexes: dict[str, int] = {}
    for override in config_overrides:
        override = canonicalize_config_override(override)
        key, separator, _ = override.partition("=")
        normalized_key = key.strip() if separator else ""
        if normalized_key:
            previous_index = key_indexes.get(normalized_key)
            if previous_index is not None:
                collapsed[previous_index] = None
            key_indexes[normalized_key] = len(collapsed)
        collapsed.append(override)
    return [override for override in collapsed if override is not None]


def build_launch_command(
    *,
    dolphin: Path,
    iso: Path,
    user: Path,
    platform: str,
    extra_config: list[str],
) -> list[str]:
    command = [
        str(dolphin),
        f"--user={user}",
        "-a",
        "HLE",
    ]
    if dolphin.name == "dolphin-emu-nogui":
        command.insert(1, f"--platform={platform}")
    for override in collapse_config_overrides(extra_config):
        command.extend(["-C", override])
    command.append(f"--exec={iso}")
    return command


def action_matches_completion_event(root: Path, action: ScenarioAction, event: dict[str, Any]) -> bool:
    kind = event.get("kind")
    payload = event.get("payload", {})
    if kind != completion_event_kind(action):
        return False

    event_action_id = extract_event_action_id(event)
    if event_action_id is not None and event_action_id != action.id:
        return False
    if action.kind in ACTION_ID_REQUIRED_COMPLETION_KINDS and event_action_id is None:
        return False

    if action.kind in {"screenshot", "savestate", "load_state", "video_start"}:
        expected_path = expected_action_output_path(root, action)
        if expected_path is None:
            return False
        if payload.get("path") != str(expected_path):
            return False
        if action.kind == "screenshot":
            return expected_path.exists()
        if action.kind == "savestate":
            return output_artifact_has_data(expected_path)
        return True
    if action.kind == "video_stop":
        if payload.get("was_active") is not True:
            return False
        if action.paired_video_start is None:
            return False
        expected_path = expected_action_output_path(root, action.paired_video_start)
        return expected_path is not None and output_artifact_has_data(expected_path)

    return True


def action_matches_failure_event(root: Path, action: ScenarioAction, event: dict[str, Any]) -> bool:
    if action.kind != "load_state" or event.get("kind") != "savestate.load_failed":
        return False

    event_action_id = extract_event_action_id(event)
    if event_action_id != action.id:
        return False

    payload = event.get("payload", {})
    if not isinstance(payload, dict):
        return False
    expected_path = expected_action_output_path(root, action)
    return expected_path is not None and payload.get("path") == str(expected_path)


def moving_platform_runtime_assertion_kwargs(assertion: ScenarioAssertion) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    for key in (
        MOVING_PLATFORM_FLOAT_ASSERTION_FIELDS
        | MOVING_PLATFORM_INT_ASSERTION_FIELDS
        | MOVING_PLATFORM_STRING_ASSERTION_FIELDS
    ):
        if key in assertion.raw:
            kwargs[key] = assertion.raw[key]
    if "require_player_contact" in assertion.raw:
        kwargs["require_player_contact"] = assertion.raw["require_player_contact"]
    if "require_bidirectional_axis" in assertion.raw:
        kwargs["require_bidirectional_axis"] = assertion.raw["require_bidirectional_axis"]
    for key in (
        "expected_authored_start",
        "expected_authored_end",
        "expected_line_ids",
        "expected_path_points",
    ):
        if key in assertion.raw:
            kwargs[key] = assertion.raw[key]
    return kwargs


def meta_stage_runtime_assertion_kwargs(
    assertion: ScenarioAssertion,
    *,
    root: Path,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if "build_summary" in assertion.raw:
        summary_path = resolve_action_path(root, str(assertion.raw["build_summary"]))
        kwargs["build_summary"] = verify_meta_stage_runtime.load_build_summary(summary_path)
    for key in META_STAGE_RUNTIME_INT_ASSERTION_FIELDS:
        if key in assertion.raw:
            kwargs[key] = int(assertion.raw[key])
    for key in META_STAGE_RUNTIME_BOOL_ASSERTION_FIELDS:
        if key in assertion.raw:
            kwargs[key] = bool(assertion.raw[key])
    for key in META_STAGE_RUNTIME_FLOAT_ASSERTION_FIELDS:
        if key in assertion.raw:
            kwargs[key] = float(assertion.raw[key])
    if "stage_id" in assertion.raw:
        kwargs["stage_id"] = assertion.raw["stage_id"]
    return kwargs


def meta_stage_platform_motion_assertion_kwargs(assertion: ScenarioAssertion) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    for key in (
        "selected_stage_index",
        "motion_index",
        "component_id",
        "min_rows",
        "required_x_span",
        "min_y_span",
        "max_y_span",
        "min_applied_count",
        "expected_authored_start",
        "expected_authored_end",
        "authored_tolerance",
        "require_visual_alignment",
        "visual_alignment_tolerance",
        "expected_wrapper_map_id",
        "expected_wrapper_child_index",
        "require_visual_world_bounds",
        "visual_bounds_tolerance",
        "expected_visual_pobj_count",
        "require_player_contact",
        "player_port",
        "expected_player_character_kind",
        "min_player_contact_rows",
        "min_player_contact_span_frames",
        "required_player_x_span",
        "player_contact_frame_tolerance",
        "player_min_delta",
    ):
        if key in assertion.raw:
            kwargs[key] = assertion.raw[key]
    return kwargs


def package_summary_stage_for_assertion(
    assertion: ScenarioAssertion,
    root: Path,
    *,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    summary, summary_path = load_package_summary_for_assertion(
        assertion,
        root,
        iso_path=iso_path,
    )
    stages = summary.get("stages") if isinstance(summary, dict) else None
    if not isinstance(stages, list) or not stages:
        raise ValueError(f"package_summary {summary_path} must define non-empty stages")

    slot: int | None = None
    slot_key: str | None = None
    for candidate_key in ("custom_stage_sss_slot", "selected_slot"):
        if candidate_key in assertion.raw:
            slot = int(assertion.raw[candidate_key])
            slot_key = candidate_key
            break
    if slot is not None:
        matches = [
            stage
            for stage in stages
            if isinstance(stage, dict) and package_stage_slot(stage) == slot
        ]
        if len(matches) != 1:
            raise ValueError(
                f"package_summary {summary_path} has {len(matches)} stage(s) matching "
                f"{slot_key} {slot}"
            )
        return matches[0]
    if len(stages) == 1 and isinstance(stages[0], dict):
        return stages[0]
    raise ValueError(
        f"{assertion.kind} assertion {assertion.id!r} using package_summary "
        "must also define custom_stage_sss_slot or selected_slot when the package "
        "has multiple stages"
    )


def load_package_summary_for_assertion(
    assertion: ScenarioAssertion,
    root: Path,
    *,
    iso_path: Path | None = None,
) -> tuple[dict[str, Any], Path]:
    summary_path = resolve_action_path(root, str(assertion.raw["package_summary"]))
    try:
        summary = json.loads(summary_path.read_text())
    except FileNotFoundError as exc:
        raise ValueError(f"package_summary not found: {summary_path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"package_summary is not valid JSON: {summary_path}") from exc
    if not isinstance(summary, dict):
        raise ValueError(f"package_summary {summary_path} must contain a JSON object")
    if summary.get("schema") == build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA:
        build_stage_iso.validate_stage_package_summary(summary, iso_path=iso_path)
    return summary, summary_path


RUNTIME_TARGET_NAME_TO_STAGE_KEY = {
    "GrNBa.dat": "battlefield",
    "GrNLa.dat": "final_destination",
    "GrSt.dat": "yoshis_story",
    "GrIz.dat": "fountain_of_dreams",
    "GrOp.dat": "dream_land",
}
INTERNAL_STAGE_ID_TO_STAGE_KEY = {
    36: "battlefield",
    37: "final_destination",
    10: "yoshis_story",
    12: "fountain_of_dreams",
    28: "dream_land",
}


def package_stage_slot(stage: dict[str, Any]) -> int | None:
    for key in ("slot_index", "package_index", "custom_stage_sss_slot"):
        value = stage.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def package_stage_dat_path(stage: dict[str, Any]) -> str | None:
    custom_dat_path = stage.get("custom_dat_path")
    if isinstance(custom_dat_path, str) and custom_dat_path:
        return custom_dat_path
    iso_dat = stage.get("iso_dat")
    if isinstance(iso_dat, dict):
        path = iso_dat.get("path")
        if isinstance(path, str) and path:
            return path
    return None


def package_stage_internal_id(stage: dict[str, Any]) -> int | None:
    for key in ("runtime_stage_id", "physical_stage_id", "internal_stage_id"):
        value = stage.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def package_stage_key(stage: dict[str, Any]) -> str | None:
    stage_key = stage.get("stage_key")
    if isinstance(stage_key, str) and stage_key:
        return stage_key
    if (
        stage.get("runtime_stage_id")
        == build_meta_stage_runtime_actions.SSS_CUSTOM_STAGE_ID
        and package_stage_dat_path(stage) is not None
    ):
        return None
    runtime_target_name = stage.get("runtime_target_name")
    if isinstance(runtime_target_name, str):
        mapped = RUNTIME_TARGET_NAME_TO_STAGE_KEY.get(runtime_target_name)
        if mapped is not None:
            return mapped
    internal_id = package_stage_internal_id(stage)
    if internal_id is not None:
        return INTERNAL_STAGE_ID_TO_STAGE_KEY.get(internal_id)
    return None


def manifest_stage_entries(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    build = manifest.get("visual_archive_build")
    source = build if isinstance(build, dict) else manifest
    stage_groups: list[tuple[str, Any]] = [("stages", source.get("stages"))]
    dol_patch = source.get("dol_patch")
    if isinstance(dol_patch, dict):
        stage_groups.append(
            (
                "dol_patch.original_tournament_stages",
                dol_patch.get("original_tournament_stages"),
            )
        )

    entries: list[dict[str, Any]] = []
    for label, stages in stage_groups:
        if stages is None:
            continue
        if not isinstance(stages, list):
            raise ValueError(f"manifest stage target source {label} must be a list")
        group_entries = [stage for stage in stages if isinstance(stage, dict)]
        if len(group_entries) != len(stages):
            raise ValueError(
                f"manifest stage target source {label} has a non-object stage entry"
            )
        entries.extend(group_entries)

    if not entries:
        raise ValueError("manifest stage target source must define non-empty stages")
    return entries


def manifest_stage_selector_value(stage: dict[str, Any], key: str) -> Any:
    if key in {"slot", "slot_index"}:
        return package_stage_slot(stage)
    if key in {"custom_dat_path", "dat_path"}:
        return package_stage_dat_path(stage)
    if key == "internal_stage_id":
        return package_stage_internal_id(stage)
    if key == "runtime_stage_id":
        return stage.get("runtime_stage_id", stage.get("internal_stage_id"))
    if key == "physical_stage_id":
        return stage.get("physical_stage_id")
    if key in {"stage_name", "name"}:
        return stage.get("stage_name", stage.get("name"))
    if key in {"stage_slug", "slug"}:
        return stage.get("stage_slug", stage.get("slug"))
    if key in {"external_stage_id", "external_kind", "load_id"}:
        return stage.get(key)
    raise ValueError(f"unsupported manifest stage selector key: {key}")


def manifest_stage_matches_selector(
    stage: dict[str, Any],
    selector: dict[str, Any],
) -> bool:
    for key, expected in selector.items():
        if manifest_stage_selector_value(stage, key) != expected:
            return False
    return True


def resolve_manifest_stage_target(
    *,
    root: Path,
    name: str,
    target: dict[str, Any],
) -> dict[str, Any]:
    manifest_path = resolve_action_path(root, str(target["manifest"]))
    try:
        manifest = json.loads(manifest_path.read_text())
    except FileNotFoundError as exc:
        raise ValueError(
            f"manifest_stage target {name!r} manifest not found: {manifest_path}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"manifest_stage target {name!r} manifest is not valid JSON: {manifest_path}"
        ) from exc
    if not isinstance(manifest, dict):
        raise ValueError(
            f"manifest_stage target {name!r} manifest must contain a JSON object"
        )
    selector = validate_manifest_stage_selector(
        target.get("selector"),
        f"manifest_stage target {name!r}",
    )
    matches = [
        stage
        for stage in manifest_stage_entries(manifest)
        if manifest_stage_matches_selector(stage, selector)
    ]
    if len(matches) != 1:
        raise ValueError(
            f"manifest_stage target {name!r} matched {len(matches)} stages "
            f"with selector {selector!r} in {manifest_path}"
        )
    return dict(matches[0])


def load_manifest_stage_targets(
    scenario: dict[str, Any],
    *,
    root: Path,
) -> dict[str, dict[str, Any]]:
    raw_targets = scenario.get("manifest_stage_targets")
    if raw_targets is None:
        return {}
    validate_manifest_stage_targets_config(raw_targets)
    return {
        str(name): resolve_manifest_stage_target(root=root, name=str(name), target=target)
        for name, target in raw_targets.items()
    }


def stage_selection_guest_writes(stage: dict[str, Any]) -> list[dict[str, Any]]:
    slot = package_stage_slot(stage)
    if slot is None:
        raise ValueError("manifest-selected stage has no slot_index")
    if package_stage_dat_path(stage) is not None or stage.get("external_stage_id") is not None:
        return [{"symbol": "grCustomStageHarnessForceSssSlot", "value": slot, "size": 1}]
    return [
        {"symbol": "mnStageSel_804D6CAE", "value": slot, "size": 1},
        {"symbol": "mnStageSel_804D6CAF", "value": 2, "size": 1},
    ]


def stage_cursor_snap_guest_writes(stage: dict[str, Any]) -> list[dict[str, Any]]:
    slot = package_stage_slot(stage)
    if slot is None:
        raise ValueError("manifest-hovered stage has no slot_index")
    if package_stage_dat_path(stage) is None and stage.get("external_stage_id") is None:
        raise ValueError("manifest-hovered stage is not a custom DAT stage")
    request = slot + 1
    if request > U8_MAX:
        raise ValueError("manifest-hovered stage slot does not fit the cursor request")
    return [
        {
            "symbol": "grCustomStageSssCursorSnapRequest",
            "value": request,
            "size": 1,
        }
    ]


def manifest_stage_identity_defaults(stage: dict[str, Any]) -> dict[str, Any]:
    return {
        "custom_stage_sss_slot": package_stage_slot(stage),
        "custom_stage_dat_path": package_stage_dat_path(stage),
        "stage_select_load_id": stage.get("load_id"),
        "internal_stage_id": package_stage_internal_id(stage),
        "stage_key": package_stage_key(stage),
    }


def resolve_manifest_stage_ref(
    raw_ref: Any,
    targets: dict[str, dict[str, Any]],
    *,
    label: str,
) -> dict[str, Any]:
    ref = validate_manifest_stage_reference(raw_ref, label)
    try:
        return targets[ref]
    except KeyError as exc:
        raise ValueError(f"{label} references unknown manifest_stage target {ref!r}") from exc


def resolve_manifest_stage_action(
    raw: dict[str, Any],
    targets: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    resolved = copy.deepcopy(raw)
    if raw.get("type") == "guest_write":
        manifest_stage_fields = [
            key
            for key in ("manifest_stage_cursor_snap", "manifest_stage_select")
            if key in raw
        ]
        if len(manifest_stage_fields) > 1:
            raise ValueError(
                f"guest_write action {raw.get('id', '<unknown>')!r} must define "
                "only one manifest stage operation"
            )
        if manifest_stage_fields:
            manifest_stage_field = manifest_stage_fields[0]
            stage = resolve_manifest_stage_ref(
                raw[manifest_stage_field],
                targets,
                label=(
                    f"guest_write action {raw.get('id', '<unknown>')} "
                    f"{manifest_stage_field}"
                ),
            )
            resolved.pop(manifest_stage_field, None)
            if manifest_stage_field == "manifest_stage_cursor_snap":
                resolved["writes"] = stage_cursor_snap_guest_writes(stage)
            else:
                resolved["writes"] = stage_selection_guest_writes(stage)

    if "manifest_stage" in raw:
        stage = resolve_manifest_stage_ref(
            raw["manifest_stage"],
            targets,
            label=(
                f"{raw.get('type', 'action')} action "
                f"{raw.get('id', '<unknown>')} manifest_stage"
            ),
        )
        resolved.pop("manifest_stage", None)
        trigger = resolved.get("at")
        if not isinstance(trigger, dict) or not isinstance(trigger.get("where"), dict):
            raise ValueError(
                f"{raw.get('type', 'action')} action "
                f"{raw.get('id', '<unknown>')!r} manifest_stage requires "
                "an event trigger where clause"
            )
        trigger_kind = str(trigger.get("kind"))
        allowed_where = EVENT_TRIGGER_WHERE_KEYS_BY_KIND.get(trigger_kind, set())
        for key, value in manifest_stage_identity_defaults(stage).items():
            if key not in allowed_where or value is None:
                continue
            if key in trigger["where"] and trigger["where"][key] != value:
                raise ValueError(
                    f"{raw.get('type', 'action')} action "
                    f"{raw.get('id', '<unknown>')!r} {key} "
                    f"{trigger['where'][key]!r} conflicts with manifest_stage "
                    f"{value!r}"
                )
            trigger["where"].setdefault(key, value)
    return resolved


def resolve_manifest_stage_assertion(
    raw: dict[str, Any],
    targets: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if "manifest_stage" not in raw:
        return raw
    stage = resolve_manifest_stage_ref(
        raw["manifest_stage"],
        targets,
        label=f"{raw.get('type', 'scenario')} assertion {raw.get('id', '<unknown>')} manifest_stage",
    )
    resolved = dict(raw)
    resolved.pop("manifest_stage", None)
    allowed = ASSERTION_KEYS_BY_KIND.get(str(raw.get("type")), set())
    for key, value in manifest_stage_identity_defaults(stage).items():
        if key not in allowed or value is None:
            continue
        if key in resolved and resolved[key] != value:
            raise ValueError(
                f"{raw.get('type', 'scenario')} assertion {raw.get('id', '<unknown>')} "
                f"{key} {resolved[key]!r} conflicts with manifest_stage {value!r}"
            )
        resolved.setdefault(key, value)
    return resolved


def resolve_scenario_manifest_stage_references(
    scenario: dict[str, Any],
    *,
    root: Path,
) -> dict[str, Any]:
    targets = load_manifest_stage_targets(scenario, root=root)
    if not targets:
        return scenario
    resolved = copy.deepcopy(scenario)
    resolved["actions"] = [
        resolve_manifest_stage_action(action, targets)
        if isinstance(action, dict)
        else action
        for action in resolved.get("actions", [])
    ]
    resolved["assertions"] = [
        resolve_manifest_stage_assertion(assertion, targets)
        if isinstance(assertion, dict)
        else assertion
        for assertion in resolved.get("assertions", [])
    ]
    return resolved


def package_summary_visible_slots(summary: dict[str, Any]) -> tuple[int, ...]:
    contract = summary.get("stage_select_contract")
    if isinstance(contract, dict) and isinstance(contract.get("visible_slots"), list):
        return tuple(
            parse_unique_int_list(
                contract["visible_slots"],
                "package_summary stage_select_contract.visible_slots",
            )
        )
    stages = summary.get("stages")
    if not isinstance(stages, list):
        raise ValueError("package_summary must define stages")
    slots = sorted(
        slot
        for stage in stages
        if isinstance(stage, dict)
        for slot in [package_stage_slot(stage)]
        if slot is not None
    )
    if not slots:
        raise ValueError("package_summary has no package stage slots")
    if len(set(slots)) != len(slots):
        raise ValueError("package_summary has duplicate package stage slots")
    return tuple(slots)


def package_summary_initial_slot(summary: dict[str, Any]) -> int:
    contract = summary.get("stage_select_contract")
    if isinstance(contract, dict):
        initial_slot = contract.get("initial_slot")
        if isinstance(initial_slot, int) and not isinstance(initial_slot, bool):
            return initial_slot
    return 0


def package_stage_route_from_summary(
    summary: dict[str, Any],
    selected_stage: dict[str, Any],
    *,
    visible_slots: tuple[int, ...],
) -> list[int]:
    route = selected_stage.get("route_from_initial")
    if isinstance(route, list):
        return parse_unique_int_list(route, "package_summary selected stage route_from_initial")

    selected_slot = package_stage_slot(selected_stage)
    if selected_slot is None:
        raise ValueError("package_summary selected stage has no slot_index")
    contract = summary.get("stage_select_contract")
    if isinstance(contract, dict) and isinstance(contract.get("stages"), list):
        selected_slug = selected_stage.get("stage_slug")
        for raw_stage in contract["stages"]:
            if not isinstance(raw_stage, dict):
                continue
            contract_slot = raw_stage.get("sss_slot_index", raw_stage.get("slot_index"))
            if contract_slot != selected_slot and raw_stage.get("stage_slug") != selected_slug:
                continue
            route = raw_stage.get("route_from_initial")
            if isinstance(route, list):
                return parse_unique_int_list(
                    route,
                    "package_summary stage_select_contract.stages.route_from_initial",
                )
    return custom_sss_layout.slot_path_between(
        package_summary_initial_slot(summary),
        selected_slot,
        visible_slots=visible_slots,
        visible_count=len(visible_slots),
    )


def merge_package_default(
    raw: dict[str, Any],
    kwargs: dict[str, Any],
    *,
    keys: tuple[str, ...],
    target_key: str,
    value: Any,
    assertion: ScenarioAssertion,
) -> None:
    if value is None:
        return
    for key in keys:
        if key in raw and raw[key] != value:
            raise ValueError(
                f"{assertion.kind} assertion {assertion.id!r} {key} "
                f"{raw[key]!r} conflicts with package_summary {value!r}"
            )
    if not any(key in raw for key in keys):
        kwargs[target_key] = value


def package_stage_identity_defaults(
    selected_stage: dict[str, Any],
) -> dict[str, Any]:
    return {
        "custom_stage_sss_slot": package_stage_slot(selected_stage),
        "custom_stage_dat_path": package_stage_dat_path(selected_stage),
        "stage_select_load_id": selected_stage.get("load_id"),
        "internal_stage_id": package_stage_internal_id(selected_stage),
        "stage_key": package_stage_key(selected_stage),
    }


def merge_package_stage_identity_defaults(
    raw: dict[str, Any],
    target: dict[str, Any],
    *,
    selected_stage: dict[str, Any],
    assertion: ScenarioAssertion,
) -> None:
    for key, value in package_stage_identity_defaults(selected_stage).items():
        merge_package_default(
            raw,
            target,
            keys=(key,),
            target_key=key,
            value=value,
            assertion=assertion,
        )


def stage_runtime_collision_assertion_kwargs(
    assertion: ScenarioAssertion,
    *,
    root: Path,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    raw = assertion.raw
    selected_stage: dict[str, Any] | None = None
    if "package_summary" in raw:
        selected_stage = package_summary_stage_for_assertion(
            assertion,
            root,
            iso_path=iso_path,
        )
        dat_validation = selected_stage.get("dat_validation")
        expected_signature = selected_stage.get("collision_signature")
        if not isinstance(expected_signature, dict) and isinstance(dat_validation, dict):
            expected_signature = dat_validation.get("collision_signature")
        if not isinstance(expected_signature, dict) and isinstance(dat_validation, dict):
            expected_signature = dat_validation
        if not isinstance(expected_signature, dict) or not expected_signature:
            raise ValueError(
                f"package_summary selected stage for assertion {assertion.id!r} "
                "has no collision_signature"
            )
    else:
        expected_signature = raw["expected_signature"]

    kwargs: dict[str, Any] = {
        "expected_signature": expected_signature,
        "require_stage_identity_latched": bool(raw.get("require_stage_identity_latched", False)),
        "require_signature_stable": bool(raw.get("require_signature_stable", False)),
    }

    if selected_stage is not None:
        merge_package_stage_identity_defaults(
            raw,
            kwargs,
            selected_stage=selected_stage,
            assertion=assertion,
        )

    for key in STAGE_RUNTIME_COLLISION_INT_ASSERTION_FIELDS:
        if key in raw:
            kwargs[key] = int(raw[key])
    for key in STAGE_RUNTIME_COLLISION_STRING_ASSERTION_FIELDS - {"package_summary"}:
        if key in raw:
            kwargs[key] = raw[key]
    for key in ("require_stage_identity_latched", "require_signature_stable"):
        if key in raw:
            kwargs[key] = bool(raw[key])
    return kwargs


def stage_select_navigation_assertion_kwargs(
    assertion: ScenarioAssertion,
    *,
    root: Path,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    raw = assertion.raw
    selected_stage: dict[str, Any] | None = None
    summary: dict[str, Any] | None = None
    if "package_summary" in raw:
        summary, _summary_path = load_package_summary_for_assertion(
            assertion,
            root,
            iso_path=iso_path,
        )
        selected_stage = package_summary_stage_for_assertion(
            assertion,
            root,
            iso_path=iso_path,
        )

    kwargs: dict[str, Any] = {
        "exact_path": bool(raw.get("exact_path", False)),
        "require_stage_identity_latched": bool(
            raw.get("require_stage_identity_latched", False)
        ),
        "require_normal_hover": bool(raw.get("require_normal_hover", False)),
        "menu_key": raw.get("menu_key", "training_sss"),
        "match_scene_key": raw.get("match_scene_key"),
    }
    if selected_stage is not None and summary is not None:
        selected_slot = package_stage_slot(selected_stage)
        identity = package_stage_identity_defaults(selected_stage)
        visible_slots = package_summary_visible_slots(summary)
        visible_count = len(visible_slots)
        expected_path = package_stage_route_from_summary(
            summary,
            selected_stage,
            visible_slots=visible_slots,
        )
        defaults = {
            "selected_slot": selected_slot,
            "visible_count": visible_count,
            "visible_slots": visible_slots,
            "expected_path": tuple(expected_path),
            "dat_path": identity["custom_stage_dat_path"],
            "expected_stage_select_load_id": identity["stage_select_load_id"],
            "expected_internal_stage_id": identity["internal_stage_id"],
            "expected_stage_key": identity["stage_key"],
        }
        merge_package_default(
            raw,
            kwargs,
            keys=("selected_slot",),
            target_key="selected_slot",
            value=defaults["selected_slot"],
            assertion=assertion,
        )
        merge_package_default(
            raw,
            kwargs,
            keys=("visible_count",),
            target_key="visible_count",
            value=defaults["visible_count"],
            assertion=assertion,
        )
        if "visible_slots" in raw:
            raw_visible_slots = tuple(
                parse_unique_int_list(
                    raw["visible_slots"],
                    f"stage_select_navigation assertion {assertion.id!r} visible_slots",
                )
            )
            if raw_visible_slots != defaults["visible_slots"]:
                raise ValueError(
                    f"stage_select_navigation assertion {assertion.id!r} visible_slots "
                    f"{raw_visible_slots!r} conflicts with package_summary "
                    f"{defaults['visible_slots']!r}"
                )
        else:
            kwargs["visible_slots"] = defaults["visible_slots"]
        if "expected_path" in raw:
            raw_expected_path = tuple(
                parse_unique_int_list(
                    raw["expected_path"],
                    f"stage_select_navigation assertion {assertion.id!r} expected_path",
                )
            )
            if raw_expected_path != defaults["expected_path"]:
                raise ValueError(
                    f"stage_select_navigation assertion {assertion.id!r} expected_path "
                    f"{raw_expected_path!r} conflicts with package_summary "
                    f"{defaults['expected_path']!r}"
                )
        else:
            kwargs["expected_path"] = list(defaults["expected_path"])
        merge_package_default(
            raw,
            kwargs,
            keys=("custom_stage_dat_path", "dat_path"),
            target_key="dat_path",
            value=defaults["dat_path"],
            assertion=assertion,
        )
        merge_package_default(
            raw,
            kwargs,
            keys=("expected_stage_select_load_id", "stage_select_load_id"),
            target_key="expected_stage_select_load_id",
            value=defaults["expected_stage_select_load_id"],
            assertion=assertion,
        )
        merge_package_default(
            raw,
            kwargs,
            keys=("expected_internal_stage_id", "internal_stage_id"),
            target_key="expected_internal_stage_id",
            value=defaults["expected_internal_stage_id"],
            assertion=assertion,
        )
        merge_package_default(
            raw,
            kwargs,
            keys=("expected_stage_key", "stage_key"),
            target_key="expected_stage_key",
            value=defaults["expected_stage_key"],
            assertion=assertion,
        )
    if "expected_path" not in kwargs:
        kwargs["expected_path"] = [
            int(slot)
            for slot in parse_unique_int_list(
                raw["expected_path"],
                f"stage_select_navigation assertion {assertion.id!r} expected_path",
            )
        ]
    optional_int_fields = {
        "visible_count": "visible_count",
        "selected_slot": "selected_slot",
        "expected_stage_select_load_id": "expected_stage_select_load_id",
        "stage_select_load_id": "expected_stage_select_load_id",
        "expected_internal_stage_id": "expected_internal_stage_id",
        "internal_stage_id": "expected_internal_stage_id",
        "min_match_rows": "min_match_rows",
        "min_player_rows": "min_player_rows",
    }
    for source_key, target_key in optional_int_fields.items():
        if source_key in raw:
            kwargs[target_key] = int(raw[source_key])
    if "visible_slots" in raw:
        kwargs["visible_slots"] = tuple(
            parse_unique_int_list(
                raw["visible_slots"],
                f"stage_select_navigation assertion {assertion.id!r} visible_slots",
            )
        )
    if "required_player_ports" in raw:
        kwargs["required_player_ports"] = parse_port_list(
            raw["required_player_ports"],
            f"stage_select_navigation assertion {assertion.id!r} required_player_ports",
        )
    optional_string_fields = {
        "dat_path": "dat_path",
        "custom_stage_dat_path": "dat_path",
        "expected_stage_key": "expected_stage_key",
        "stage_key": "expected_stage_key",
    }
    for source_key, target_key in optional_string_fields.items():
        if source_key in raw:
            kwargs[target_key] = raw[source_key]
    return kwargs


def custom_sss_visual_assertion_report(
    assertion: ScenarioAssertion,
    *,
    root: Path,
    events_path: Path,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    screenshot = resolve_action_path(root, str(assertion.raw["screenshot"]))
    selected_slot = parse_non_negative_int(
        assertion.raw["selected_slot"],
        f"custom_sss_visual assertion {assertion.id!r} selected_slot",
    )
    package_summary_value = assertion.raw.get("package_summary")
    package_summary: Path | None = None
    summary: dict[str, Any] | None = None
    if isinstance(package_summary_value, str):
        summary, package_summary = load_package_summary_for_assertion(
            assertion,
            root,
            iso_path=iso_path,
        )
        expected_slots = verify_custom_sss_visuals.expected_slots_from_summary(
            summary,
            summary_root=package_summary.parent,
        )
    else:
        visible_count = parse_positive_int(
            assertion.raw["visible_count"],
            f"custom_sss_visual assertion {assertion.id!r} visible_count",
        )
        expected_slots = verify_custom_sss_visuals.expected_slots_from_visible_count(visible_count)

    visible_count = (
        parse_positive_int(
            assertion.raw["visible_count"],
            f"custom_sss_visual assertion {assertion.id!r} visible_count",
        )
        if "visible_count" in assertion.raw
        else len(expected_slots)
    )
    color_distance_threshold = None
    if "color_distance_threshold" in assertion.raw:
        color_distance_threshold = parse_finite_float_field(
            assertion.raw["color_distance_threshold"],
            f"custom_sss_visual assertion {assertion.id!r} color_distance_threshold",
        )
    events = verify_custom_sss_visuals.load_json_or_jsonl(events_path)
    verifier_report = verify_custom_sss_visuals.verify_screenshot(
        screenshot,
        expected_slots,
        selected_slot=selected_slot,
        require_selector_alignment=bool(assertion.raw.get("require_cursor_alignment", True)),
        check_hidden_slots=not bool(assertion.raw.get("allow_hidden_slots", False)),
        color_distance_threshold=color_distance_threshold,
        require_menu_metadata=bool(assertion.raw.get("require_menu_metadata", False)),
        require_icon_style=bool(assertion.raw.get("require_icon_style", False)),
        require_selected_name=bool(assertion.raw.get("require_selected_name", False)),
        require_thumbnail_exact=bool(assertion.raw.get("require_thumbnail_exact", False)),
    )
    telemetry = verify_custom_sss_visuals.verify_telemetry(
        events,
        visible_count=visible_count,
        selected_slot=selected_slot,
        screenshot_path=screenshot,
        require_cursor_alignment=bool(assertion.raw.get("require_cursor_alignment", False)),
    )
    verifier_report["telemetry"] = telemetry
    if bool(assertion.raw.get("require_telemetry", True)) and not telemetry["ok"]:
        verifier_report["ok"] = False
        verifier_report.setdefault("failures", []).extend(
            f"telemetry: {failure}" for failure in telemetry["failures"]
        )
    require_metadata_telemetry = bool(assertion.raw.get("require_metadata_telemetry", False))
    metadata_telemetry = verify_custom_sss_visuals.verify_metadata_telemetry(
        events,
        expected_slots,
        visible_count=visible_count,
        screenshot_path=screenshot,
        required=require_metadata_telemetry,
    )
    verifier_report["metadata_telemetry"] = metadata_telemetry
    if require_metadata_telemetry and not metadata_telemetry["ok"]:
        verifier_report["ok"] = False
        verifier_report.setdefault("failures", []).extend(
            f"metadata telemetry: {failure}"
            for failure in metadata_telemetry["failures"]
        )
    if "debug_overlay" in assertion.raw:
        overlay = resolve_action_path(root, str(assertion.raw["debug_overlay"]))
        verify_custom_sss_visuals.write_debug_overlay(screenshot, verifier_report, overlay)
        verifier_report["debug_overlay"] = str(overlay)
    if package_summary is not None:
        verifier_report["package_summary"] = str(package_summary)
    return verifier_report


def stage_landing_visual_targets_for_assertion(
    assertion: ScenarioAssertion,
    *,
    root: Path,
) -> list[verify_stage_landing_visuals.LandingVisualTarget]:
    targets: list[verify_stage_landing_visuals.LandingVisualTarget] = []
    for raw in assertion.raw["targets"]:
        manifest_line_ids = raw.get("manifest_line_ids", [])
        targets.append(
            verify_stage_landing_visuals.LandingVisualTarget(
                name=str(raw["name"]),
                x=float(raw["x"]),
                surface_y=float(raw["surface_y"]),
                expected_floor=(
                    int(raw["expected_floor"])
                    if raw.get("expected_floor") is not None
                    else None
                ),
                expected_material=(
                    int(raw["expected_material"])
                    if raw.get("expected_material") is not None
                    else None
                ),
                expected_custom_traction=(
                    float(raw["expected_custom_traction"])
                    if raw.get("expected_custom_traction") is not None
                    else None
                ),
                block_type=str(raw.get("block_type", "surface")),
                screenshot_path=resolve_action_path(root, str(raw["screenshot"])),
                manifest_line_ids=(
                    tuple(int(line_id) for line_id in manifest_line_ids)
                    if isinstance(manifest_line_ids, list)
                    else ()
                ),
                surface_id=(
                    str(raw["surface_id"])
                    if raw.get("surface_id") is not None
                    else None
                ),
                expect_grounded=bool(raw.get("expect_grounded", True)),
                settle_frames=(
                    int(raw["settle_frames"])
                    if raw.get("settle_frames") is not None
                    else None
                ),
                x_tolerance=float(raw.get("x_tolerance", 18.0)),
                teleport_y=(
                    float(raw["teleport_y"])
                    if raw.get("teleport_y") is not None
                    else None
                ),
                motion_index=(
                    int(raw["motion_index"])
                    if raw.get("motion_index") is not None
                    else None
                ),
                motion_y_span=(
                    float(raw["motion_y_span"])
                    if raw.get("motion_y_span") is not None
                    else 0.0
                ),
                scene_key=str(raw.get("scene_key", "training_match")),
                screenshot_action_id=(
                    str(raw["screenshot_action_id"])
                    if raw.get("screenshot_action_id") is not None
                    else None
                ),
                teleport_action_id=(
                    str(raw["teleport_action_id"])
                    if raw.get("teleport_action_id") is not None
                    else None
                ),
                require_training_hud=bool(raw.get("require_training_hud", True)),
                require_visible_support=bool(
                    raw.get("require_visible_support", False)
                ),
                support_crop=(
                    tuple(int(value) for value in raw["support_crop"])
                    if raw.get("support_crop") is not None
                    else None
                ),
                support_expected_rgb=(
                    tuple(
                        tuple(int(channel) for channel in color)
                        for color in raw["support_expected_rgb"]
                    )
                    if raw.get("support_expected_rgb") is not None
                    else ()
                ),
                support_color_tolerance=(
                    float(raw["support_color_tolerance"])
                    if raw.get("support_color_tolerance") is not None
                    else verify_stage_landing_visuals.SUPPORT_DEFAULT_COLOR_TOLERANCE
                ),
                support_min_color_ratio=(
                    float(raw["support_min_color_ratio"])
                    if raw.get("support_min_color_ratio") is not None
                    else verify_stage_landing_visuals.SUPPORT_DEFAULT_MIN_COLOR_RATIO
                ),
            )
        )
    return targets


def stage_landing_visual_target_failures(item: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if not bool(item.get("telemetry_ok")):
        telemetry_failure_start = len(failures)
        if item.get("screenshot_request_frame") is None:
            failures.append("missing screenshot.requested telemetry")
        if item.get("screenshot_saved_frame") is None:
            failures.append("missing screenshot.saved telemetry")
        if item.get("teleport_frame") is None:
            failures.append("missing matching fighter.teleported telemetry")
        if item.get("matched_match_state_frame") is None:
            failures.append("missing nearby match.state telemetry")
        if item.get("nearest_player_frame") is None:
            failures.append("missing nearby player.state telemetry")
        if item.get("expect_grounded") is True and item.get("ground_or_air") != "ground":
            failures.append(
                f"player ground_or_air is {item.get('ground_or_air')!r}, expected ground"
            )
        if (
            item.get("expect_grounded") is False
            and item.get("ground_or_air") == "ground"
        ):
            failures.append("player is grounded, expected airborne")
        expected_floor = item.get("expected_floor")
        if item.get("expect_grounded") is True:
            if expected_floor is not None and item.get("floor_index") != expected_floor:
                failures.append(
                    f"floor_index {item.get('floor_index')!r} != expected {expected_floor!r}"
                )
            if expected_floor is None:
                floor_index = item.get("floor_index")
                if (
                    not isinstance(floor_index, int)
                    or isinstance(floor_index, bool)
                    or floor_index < 0
                ):
                    failures.append(f"floor_index {floor_index!r} is not a valid floor")
        if (
            item.get("expected_material") is not None
            and item.get("floor_material") != item.get("expected_material")
        ):
            failures.append(
                f"floor_material {item.get('floor_material')!r} != "
                f"expected {item.get('expected_material')!r}"
            )
        expected_custom_traction = item.get("expected_custom_traction")
        floor_custom_traction = item.get("floor_custom_traction")
        if expected_custom_traction is not None:
            if not isinstance(floor_custom_traction, (int, float)) or isinstance(
                floor_custom_traction, bool
            ):
                failures.append(
                    f"floor_custom_traction {floor_custom_traction!r} is not numeric"
                )
            elif (
                abs(float(floor_custom_traction) - float(expected_custom_traction))
                > 0.005
            ):
                failures.append(
                    f"floor_custom_traction {floor_custom_traction!r} != "
                    f"expected {expected_custom_traction!r}"
                )
        player_x = item.get("player_x")
        expected_x = item.get("expected_x")
        x_tolerance = item.get("x_tolerance", 18.0)
        if (
            isinstance(player_x, (int, float))
            and not isinstance(player_x, bool)
            and isinstance(expected_x, (int, float))
            and not isinstance(expected_x, bool)
        ):
            if abs(float(player_x) - float(expected_x)) > float(x_tolerance):
                failures.append(
                    f"player_x {player_x!r} is outside tolerance {x_tolerance!r} "
                    f"from expected {expected_x!r}"
                )
        elif expected_x is not None:
            failures.append(f"player_x {player_x!r} is not numeric")
        player_y = item.get("player_y")
        if not isinstance(player_y, (int, float)) or isinstance(player_y, bool):
            failures.append(f"player_y {player_y!r} is not numeric")
        elif item.get("expect_grounded") is True and float(player_y) <= -80:
            failures.append(f"player_y {player_y!r} is below grounded sanity threshold")
        elif item.get("expect_grounded") is False and float(player_y) <= -190:
            failures.append(f"player_y {player_y!r} is below airborne sanity threshold")
        if item.get("manifest_line_matches") is False:
            failures.append("landed floor did not match manifest_line_ids")
        if len(failures) == telemetry_failure_start:
            failures.append("telemetry_ok was false")
    if not bool(item.get("visual_ok")):
        visual_failures = item.get("visual_failures")
        if isinstance(visual_failures, list) and visual_failures:
            failures.extend(f"visual: {failure}" for failure in visual_failures)
        else:
            failures.append("visual pixel check failed")
    return failures


def stage_landing_visual_assertion_report(
    assertion: ScenarioAssertion,
    *,
    events_path: Path,
    root: Path,
) -> dict[str, Any]:
    targets = stage_landing_visual_targets_for_assertion(assertion, root=root)
    probe_port = int(assertion.raw.get("probe_port", 1))
    target_reports = verify_stage_landing_visuals.analyze_run(
        targets,
        events_path,
        probe_port=probe_port,
    )
    failures: list[str] = []
    failed_targets: list[str] = []
    for item in target_reports:
        target_failures = stage_landing_visual_target_failures(item)
        if target_failures:
            target = str(item.get("target"))
            failed_targets.append(target)
            failures.extend(f"{target}: {failure}" for failure in target_failures)

    return {
        "schema": "melee.stage_landing_visual_report/v1",
        "ok": not failures,
        "events": str(events_path),
        "probe_port": probe_port,
        "target_count": len(target_reports),
        "failed_targets": failed_targets,
        "targets": target_reports,
        "failures": failures,
    }


def stage_visual_sequence_assertion_report(
    assertion: ScenarioAssertion,
    *,
    root: Path,
) -> dict[str, Any]:
    screenshots = [
        resolve_action_path(root, str(path))
        for path in assertion.raw["screenshots"]
    ]
    report = stage_visual_oracle.analyze_screenshot_sequence(
        screenshots,
        min_distinct_images=int(assertion.raw.get("min_distinct_images", 2)),
        min_pair_delta=float(
            assertion.raw.get(
                "min_pair_delta", stage_visual_oracle.DEFAULT_MIN_PAIR_DELTA
            )
        ),
        require_all_distinct=bool(
            assertion.raw.get("require_all_distinct", True)
        ),
        require_foreground_each=bool(
            assertion.raw.get("require_foreground_each", True)
        ),
    )
    return {
        "schema": "melee.stage_visual_sequence_report/v1",
        **report,
    }


def load_jsonl_events(path: Path) -> list[dict[str, Any]]:
    return harness_events.load_event_log(path).events


def meta_stage_sss_selection_assertion_report(
    assertion: ScenarioAssertion,
    *,
    events_path: Path,
) -> dict[str, Any]:
    selected_slot = parse_non_negative_int(
        assertion.raw.get("selected_slot"),
        f"meta_stage_sss_selection assertion {assertion.id!r} selected_slot",
    )
    expected_meta_stage_index = parse_non_negative_int(
        assertion.raw.get("expected_meta_stage_index"),
        f"meta_stage_sss_selection assertion {assertion.id!r} expected_meta_stage_index",
    )
    menu_key = str(assertion.raw.get("menu_key", "training_sss"))
    visible_count = (
        parse_positive_int(
            assertion.raw["visible_count"],
            f"meta_stage_sss_selection assertion {assertion.id!r} visible_count",
        )
        if "visible_count" in assertion.raw
        else None
    )
    min_stage_select_rows = (
        parse_positive_int(
            assertion.raw["min_stage_select_rows"],
            f"meta_stage_sss_selection assertion {assertion.id!r} min_stage_select_rows",
        )
        if "min_stage_select_rows" in assertion.raw
        else 1
    )
    require_metadata = (
        parse_bool_field(
            assertion.raw["require_metadata"],
            f"meta_stage_sss_selection assertion {assertion.id!r} require_metadata",
        )
        if "require_metadata" in assertion.raw
        else True
    )
    require_selected_state = (
        parse_bool_field(
            assertion.raw["require_selected_state"],
            f"meta_stage_sss_selection assertion {assertion.id!r} require_selected_state",
        )
        if "require_selected_state" in assertion.raw
        else True
    )
    events = load_jsonl_events(events_path)
    failures: list[str] = []

    metadata_matches: list[dict[str, Any]] = []
    metadata_rows = [
        event
        for event in events
        if event.get("kind") == "stage_select.custom_metadata"
        and isinstance(event.get("payload"), dict)
        and event["payload"].get("menu_key") == menu_key
    ]
    for event in metadata_rows:
        payload = event["payload"]
        if (
            visible_count is not None
            and payload.get("visible_slot_count") != visible_count
        ):
            continue
        slots = payload.get("slots")
        if not isinstance(slots, list):
            continue
        for slot in slots:
            if not isinstance(slot, dict):
                continue
            if slot.get("slot_index") != selected_slot:
                continue
            if slot.get("meta_stage_index") != expected_meta_stage_index:
                continue
            metadata_matches.append({"frame": event.get("frame"), "slot": slot})

    stage_select_matches: list[dict[str, Any]] = []
    stage_select_rows = [
        event
        for event in events
        if event.get("kind") == "stage_select.state"
        and isinstance(event.get("payload"), dict)
        and event["payload"].get("menu_key") == menu_key
    ]
    for event in stage_select_rows:
        payload = event["payload"]
        catalog = payload.get("catalog")
        if isinstance(catalog, dict) and catalog.get("slots_per_page"):
            # A movable logical tile and its immutable backing asset no longer
            # have the same number. Resolve the metadata at selection time and
            # prove both logical identity and asset routing.
            prior = [row for row in metadata_matches if row["frame"] <= event.get("frame", -1)]
            selected = prior[-1]["slot"] if prior else {}
            matches = (payload.get("slot_index") == selected_slot
                       and bool(selected)
                       and payload.get("custom_stage_selected_sss_slot") == selected.get("package_entry")
                       and catalog.get("selected_logical_id") == selected.get("logical_stage_id"))
        else:
            matches = payload.get("custom_stage_selected_sss_slot") == selected_slot
        if matches:
            stage_select_matches.append(
                {
                    "frame": event.get("frame"),
                    "slot_index": payload.get("slot_index"),
                    "confirm": payload.get("confirm"),
                    "start": payload.get("start"),
                    "selection_state": payload.get("selection_state"),
                }
            )

    if require_metadata and not metadata_matches:
        failures.append(
            "no stage_select.custom_metadata row mapped "
            f"slot {selected_slot} to meta-stage index {expected_meta_stage_index}"
        )
    if visible_count is not None and metadata_rows:
        if not any(
            row.get("payload", {}).get("visible_slot_count") == visible_count
            for row in metadata_rows
        ):
            failures.append(
                f"no metadata row reported visible_slot_count {visible_count}"
            )
    if require_selected_state and len(stage_select_matches) < min_stage_select_rows:
        failures.append(
            f"only {len(stage_select_matches)} stage_select.state row(s) reported "
            f"custom_stage_selected_sss_slot {selected_slot}; expected at least "
            f"{min_stage_select_rows}"
        )

    return {
        "schema": "melee.meta_stage_sss_selection_report/v1",
        "ok": not failures,
        "events": str(events_path),
        "filters": {
            "menu_key": menu_key,
            "selected_slot": selected_slot,
            "expected_meta_stage_index": expected_meta_stage_index,
            "visible_count": visible_count,
        },
        "metadata_row_count": len(metadata_rows),
        "metadata_matches": metadata_matches[:5],
        "stage_select_row_count": len(stage_select_rows),
        "stage_select_matches": stage_select_matches[:10],
        "failures": failures,
    }


def match_survival_filters(
    assertion: ScenarioAssertion,
    *,
    root: Path,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    filters: dict[str, Any] = {}
    raw = assertion.raw
    if "package_summary" in raw:
        selected_stage = package_summary_stage_for_assertion(
            assertion,
            root,
            iso_path=iso_path,
        )
        merge_package_stage_identity_defaults(
            raw,
            filters,
            selected_stage=selected_stage,
            assertion=assertion,
        )
    for key in sorted(MATCH_SURVIVAL_STRING_ASSERTION_FIELDS | MATCH_SURVIVAL_INT_ASSERTION_FIELDS):
        if key == "package_summary":
            continue
        if key in assertion.raw and key not in {"min_match_rows", "min_player_rows"}:
            filters[key] = assertion.raw[key]
    if assertion.raw.get("require_stage_identity_latched") is True:
        filters["stage_identity_latched"] = True
    return filters


def spawn_position_filters(assertion: ScenarioAssertion) -> dict[str, Any]:
    filters: dict[str, Any] = {}
    for key in sorted(SPAWN_POSITION_STRING_ASSERTION_FIELDS | SPAWN_POSITION_INT_ASSERTION_FIELDS):
        if key in {"frame_window", "package_summary", "stage_json", "start_after_match_frames"}:
            continue
        if key in assertion.raw:
            filters[key] = assertion.raw[key]
    if assertion.raw.get("require_stage_identity_latched") is True:
        filters["stage_identity_latched"] = True
    return filters


def player_state_window_filters(
    assertion: ScenarioAssertion,
    *,
    root: Path,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    filters: dict[str, Any] = {}
    raw = assertion.raw
    if "package_summary" in raw:
        selected_stage = package_summary_stage_for_assertion(
            assertion,
            root,
            iso_path=iso_path,
        )
        merge_package_stage_identity_defaults(
            raw,
            filters,
            selected_stage=selected_stage,
            assertion=assertion,
        )
    for key in sorted(
        PLAYER_STATE_WINDOW_STRING_ASSERTION_FIELDS | PLAYER_STATE_WINDOW_INT_ASSERTION_FIELDS
    ):
        if key in {
            "action_state",
            "end_frame",
            "floor_component_index",
            "floor_clone_slot",
            "floor_flags",
            "floor_index",
            "floor_joint_index",
            "floor_material",
            "floor_package_line_index",
            "frame_window",
            "ground_or_air",
            "ground_or_air_key",
            "max_frame_gap",
            "min_consecutive_rows",
            "min_matched_span_frames",
            "min_rows",
            "package_summary",
            "port",
            "start_after_match_frames",
            "start_frame",
        }:
            continue
        if key in assertion.raw:
            filters[key] = assertion.raw[key]
    if assertion.raw.get("require_stage_identity_latched") is True:
        filters["stage_identity_latched"] = True
    return filters


def parse_spawn_position_point(
    point: Any,
    *,
    index: int,
    source: str,
    default_port: int | None = None,
) -> dict[str, Any]:
    if not isinstance(point, dict):
        raise ValueError(f"{source} must be an object")
    raw_port = point.get("port", point.get("player", default_port))
    port = parse_int_field(raw_port, f"{source} port")
    if port < 1 or port > 4:
        raise ValueError(f"{source} port must be 1..4")
    x = parse_finite_float_field(point.get("x"), f"{source} x")
    y = parse_finite_float_field(point.get("y"), f"{source} y")
    return {"port": port, "x": x, "y": y, "source": source, "index": index}


def expected_spawn_positions_from_stage_json(path: Path) -> list[dict[str, Any]]:
    try:
        stage = json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise ValueError(f"stage_json not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"stage_json is not valid JSON: {path}") from exc
    if not isinstance(stage, dict):
        raise ValueError(f"stage_json must contain an object: {path}")
    source_key = "spawnPoints" if isinstance(stage.get("spawnPoints"), list) else "spawns"
    points = stage.get(source_key)
    if not isinstance(points, list) or not points:
        raise ValueError(f"stage_json {path} must define non-empty spawnPoints or spawns")
    positions: list[dict[str, Any]] = []
    seen_ports: set[int] = set()
    for index, point in enumerate(points[:4], start=1):
        parsed = parse_spawn_position_point(
            point,
            index=index,
            source=f"{path}:{source_key}[{index - 1}]",
            default_port=index,
        )
        port = int(parsed["port"])
        if port in seen_ports:
            raise ValueError(f"stage_json {path} contains duplicate spawn port {port}")
        seen_ports.add(port)
        positions.append(parsed)
    return positions


def package_summary_stage_json_for_assertion(
    assertion: ScenarioAssertion,
    root: Path,
    *,
    iso_path: Path | None = None,
) -> Path:
    summary, summary_path = load_package_summary_for_assertion(
        assertion,
        root,
        iso_path=iso_path,
    )
    stages = summary.get("stages") if isinstance(summary, dict) else None
    if not isinstance(stages, list) or not stages:
        raise ValueError(f"package_summary {summary_path} must define non-empty stages")
    selected_stage: dict[str, Any] | None = None
    if "custom_stage_sss_slot" in assertion.raw:
        slot = int(assertion.raw["custom_stage_sss_slot"])
        matches = [
            stage
            for stage in stages
            if isinstance(stage, dict)
            and (
                stage.get("slot_index") == slot
                or stage.get("package_index") == slot
                or stage.get("custom_stage_sss_slot") == slot
            )
        ]
        if len(matches) != 1:
            raise ValueError(
                f"package_summary {summary_path} has {len(matches)} stage(s) matching "
                f"custom_stage_sss_slot {slot}"
            )
        selected_stage = matches[0]
    elif len(stages) == 1 and isinstance(stages[0], dict):
        selected_stage = stages[0]
    else:
        raise ValueError(
            f"spawn_positions assertion {assertion.id!r} using package_summary "
            "must also define custom_stage_sss_slot when the package has multiple stages"
        )
    stage_json = selected_stage.get("stage_json") or (
        selected_stage.get("stage_json_file", {}).get("path")
        if isinstance(selected_stage.get("stage_json_file"), dict)
        else None
    )
    if not isinstance(stage_json, str) or not stage_json:
        raise ValueError(f"package_summary {summary_path} selected stage has no stage_json path")
    return resolve_action_path(summary_path.parent, stage_json)


def expected_spawn_positions_for_assertion(
    assertion: ScenarioAssertion,
    *,
    root: Path,
    iso_path: Path | None = None,
) -> list[dict[str, Any]]:
    if "expected_positions" in assertion.raw:
        positions = [
            parse_spawn_position_point(
                point,
                index=index,
                source=f"expected_positions[{index - 1}]",
            )
            for index, point in enumerate(assertion.raw["expected_positions"], start=1)
        ]
    elif "stage_json" in assertion.raw:
        positions = expected_spawn_positions_from_stage_json(
            resolve_action_path(root, str(assertion.raw["stage_json"]))
        )
    else:
        positions = expected_spawn_positions_from_stage_json(
            package_summary_stage_json_for_assertion(
                assertion,
                root,
                iso_path=iso_path,
            )
        )

    if "ports" in assertion.raw:
        requested_ports = parse_port_list(
            assertion.raw["ports"],
            f"spawn_positions assertion {assertion.id!r} ports",
        )
        positions = [position for position in positions if int(position["port"]) in requested_ports]
        present_ports = {int(position["port"]) for position in positions}
        missing_ports = sorted(requested_ports - present_ports)
        if missing_ports:
            raise ValueError(
                f"spawn_positions assertion {assertion.id!r} expected source is missing "
                f"port(s): {', '.join(str(port) for port in missing_ports)}"
            )
    return sorted(positions, key=lambda position: int(position["port"]))


def payload_matches_filters(payload: dict[str, Any], filters: dict[str, Any]) -> bool:
    for key, expected in filters.items():
        if payload.get(key) != expected:
            return False
    return True


def event_frame(event: dict[str, Any]) -> int | None:
    return harness_events.event_frame(event)


def finite_player_position(payload: dict[str, Any], max_abs_position: float) -> bool:
    position = payload.get("position")
    if not isinstance(position, dict):
        return False
    for axis in ("x", "y"):
        value = position.get(axis)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        parsed = float(value)
        if not math.isfinite(parsed) or abs(parsed) > max_abs_position:
            return False
    return True


def player_position_xy(payload: dict[str, Any], max_abs_position: float) -> tuple[float, float] | None:
    if not finite_player_position(payload, max_abs_position):
        return None
    position = payload.get("position")
    if not isinstance(position, dict):
        return None
    return float(position["x"]), float(position["y"])


def compact_player_row(event: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "frame": event.get("frame"),
        "match_local_frame": payload.get("match_local_frame"),
        "position": payload.get("position"),
        "velocity": payload.get("velocity"),
        "ground_or_air_key": payload.get("ground_or_air_key"),
        "ground_or_air": payload.get("ground_or_air"),
        "floor_index": payload.get("floor_index"),
        "floor_component_index": payload.get("floor_component_index"),
        "floor_package_line_index": payload.get("floor_package_line_index"),
        "floor_clone_slot": payload.get("floor_clone_slot"),
        "floor_joint_index": payload.get("floor_joint_index"),
        "floor_material": payload.get("floor_material"),
        "floor_effective_surface": payload.get("floor_effective_surface"),
        "floor_traction_code": payload.get("floor_traction_code"),
        "floor_traction_source": payload.get("floor_traction_source"),
        "floor_flags": payload.get("floor_flags"),
        "floor_normal": payload.get("floor_normal"),
        "action_state": payload.get("action_state"),
        "damage_percent": payload.get("damage_percent"),
    }


def player_velocity_speed(payload: dict[str, Any]) -> float | None:
    velocity = payload.get("velocity")
    if not isinstance(velocity, dict):
        return None
    x = velocity.get("x")
    y = velocity.get("y")
    if isinstance(x, bool) or isinstance(y, bool):
        return None
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        return None
    speed = math.hypot(float(x), float(y))
    return speed if math.isfinite(speed) else None


def player_payload_matches_window_assertion(
    payload: dict[str, Any],
    assertion: ScenarioAssertion,
    *,
    max_abs_position: float,
) -> tuple[bool, list[str], dict[str, Any]]:
    failures: list[str] = []
    observed: dict[str, Any] = {}
    expected_int_fields = (
        "action_state",
        "floor_component_index",
        "floor_clone_slot",
        "floor_flags",
        "floor_index",
        "floor_joint_index",
        "floor_material",
        "floor_package_line_index",
        "ground_or_air",
    )
    for key in expected_int_fields:
        if key not in assertion.raw:
            continue
        observed[key] = payload.get(key)
        if payload.get(key) != assertion.raw[key]:
            failures.append(f"{key} {payload.get(key)!r} != {assertion.raw[key]!r}")
    if "require_floor_clone" in assertion.raw:
        clone_slot = payload.get("floor_clone_slot")
        observed["floor_clone_slot"] = clone_slot
        is_clone = (
            isinstance(clone_slot, int)
            and not isinstance(clone_slot, bool)
            and clone_slot >= 0
        )
        if is_clone != assertion.raw["require_floor_clone"]:
            failures.append(
                f"floor clone identity {is_clone!r} != "
                f"{assertion.raw['require_floor_clone']!r}"
            )
    if "floor_index_any" in assertion.raw:
        expected_floor_indexes = parse_unique_int_list(
            assertion.raw["floor_index_any"],
            f"player_state_window assertion {assertion.id!r} floor_index_any",
        )
        observed["floor_index"] = payload.get("floor_index")
        if payload.get("floor_index") not in expected_floor_indexes:
            failures.append(
                f"floor_index {payload.get('floor_index')!r} not in {expected_floor_indexes!r}"
            )
    if "ground_or_air_key" in assertion.raw:
        observed["ground_or_air_key"] = payload.get("ground_or_air_key")
        if payload.get("ground_or_air_key") != assertion.raw["ground_or_air_key"]:
            failures.append(
                f"ground_or_air_key {payload.get('ground_or_air_key')!r} "
                f"!= {assertion.raw['ground_or_air_key']!r}"
            )

    if any(
        key in assertion.raw
        for key in ("damage_percent", "min_damage_percent", "max_damage_percent")
    ):
        raw_damage = payload.get("damage_percent")
        observed["damage_percent"] = raw_damage
        if (
            isinstance(raw_damage, bool)
            or not isinstance(raw_damage, (int, float))
            or not math.isfinite(float(raw_damage))
        ):
            failures.append("damage_percent is missing or non-finite")
        else:
            damage = float(raw_damage)
            if "damage_percent" in assertion.raw:
                expected = float(assertion.raw["damage_percent"])
                tolerance = float(assertion.raw.get("tolerance", 0.01))
                if abs(damage - expected) > tolerance:
                    failures.append(
                        f"damage_percent delta {damage - expected:.3f} exceeds "
                        f"tolerance {tolerance:.3f}"
                    )
            if "min_damage_percent" in assertion.raw:
                minimum = float(assertion.raw["min_damage_percent"])
                if damage < minimum:
                    failures.append(f"damage_percent {damage:.3f} < minimum {minimum:.3f}")
            if "max_damage_percent" in assertion.raw:
                maximum = float(assertion.raw["max_damage_percent"])
                if damage > maximum:
                    failures.append(f"damage_percent {damage:.3f} > maximum {maximum:.3f}")

    if "x" in assertion.raw or "y" in assertion.raw:
        xy = player_position_xy(payload, max_abs_position)
        observed["position"] = payload.get("position")
        if xy is None:
            failures.append("position is missing, non-finite, or outside max_abs_position")
        else:
            expected_x = assertion.raw.get("x")
            expected_y = assertion.raw.get("y")
            x_tolerance = float(assertion.raw.get("x_tolerance", assertion.raw.get("tolerance", 0.5)))
            y_tolerance = float(assertion.raw.get("y_tolerance", assertion.raw.get("tolerance", 0.5)))
            if expected_x is not None:
                dx = xy[0] - float(expected_x)
                observed["x_delta"] = dx
                if abs(dx) > x_tolerance:
                    failures.append(f"x delta {dx:.3f} exceeds tolerance {x_tolerance:.3f}")
            if expected_y is not None:
                dy = xy[1] - float(expected_y)
                observed["y_delta"] = dy
                if abs(dy) > y_tolerance:
                    failures.append(f"y delta {dy:.3f} exceeds tolerance {y_tolerance:.3f}")

    if "max_speed" in assertion.raw:
        speed = player_velocity_speed(payload)
        observed["speed"] = speed
        max_speed = float(assertion.raw["max_speed"])
        if speed is None:
            failures.append("velocity is missing or non-finite")
        elif speed > max_speed:
            failures.append(f"speed {speed:.3f} exceeds max_speed {max_speed:.3f}")

    if "min_abs_floor_normal_x" in assertion.raw:
        floor_normal = payload.get("floor_normal")
        observed["floor_normal"] = floor_normal
        normal_x = (
            floor_normal.get("x")
            if isinstance(floor_normal, dict)
            else None
        )
        minimum = float(assertion.raw["min_abs_floor_normal_x"])
        if (
            isinstance(normal_x, bool)
            or not isinstance(normal_x, (int, float))
            or not math.isfinite(float(normal_x))
        ):
            failures.append("floor_normal.x is missing or non-finite")
        elif abs(float(normal_x)) < minimum:
            failures.append(
                f"abs(floor_normal.x) {abs(float(normal_x)):.3f} "
                f"< minimum {minimum:.3f}"
            )

    return not failures, failures, observed


def player_state_matched_runs(
    samples: list[dict[str, Any]],
    *,
    max_frame_gap: int | None,
) -> list[dict[str, Any]]:
    runs: list[list[dict[str, Any]]] = []
    current_run: list[dict[str, Any]] = []
    previous_matched_frame: int | None = None

    for sample in sorted(
        samples,
        key=lambda item: (
            item.get("row", {}).get("frame")
            if isinstance(item.get("row"), dict)
            and isinstance(item.get("row", {}).get("frame"), int)
            else -1,
        ),
    ):
        row = sample.get("row")
        if not isinstance(row, dict):
            continue
        frame = row.get("frame")
        if not bool(sample.get("matched")) or not isinstance(frame, int):
            if current_run:
                runs.append(current_run)
                current_run = []
            previous_matched_frame = None
            continue
        if (
            current_run
            and max_frame_gap is not None
            and previous_matched_frame is not None
            and frame - previous_matched_frame > max_frame_gap
        ):
            runs.append(current_run)
            current_run = []
        current_run.append(row)
        previous_matched_frame = frame

    if current_run:
        runs.append(current_run)

    reports: list[dict[str, Any]] = []
    for run in runs:
        first_frame = run[0]["frame"]
        last_frame = run[-1]["frame"]
        reports.append(
            {
                "start_frame": first_frame,
                "end_frame": last_frame,
                "span_frames": last_frame - first_frame,
                "row_count": len(run),
                "rows": run,
            }
        )
    return reports


def player_state_window_assertion_report(
    assertion: ScenarioAssertion,
    *,
    events_path: Path,
    root: Path,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    events = load_jsonl_events(events_path)
    filters = player_state_window_filters(assertion, root=root, iso_path=iso_path)
    port = int(assertion.raw.get("port", 1))
    min_rows = int(assertion.raw.get("min_rows", 1))
    frame_window = int(assertion.raw.get("frame_window", 180))
    start_after_match_frames = int(assertion.raw.get("start_after_match_frames", 0))
    max_abs_position = float(assertion.raw.get("max_abs_position", 10000.0))
    raw_max_frame_gap = assertion.raw.get("max_frame_gap")
    max_frame_gap = int(raw_max_frame_gap) if raw_max_frame_gap is not None else None

    matching_match_events = [
        event
        for event in events
        if event.get("kind") == "match.state"
        and isinstance(event.get("payload"), dict)
        and payload_matches_filters(event["payload"], filters)
    ]
    first_match_frame = event_frame(matching_match_events[0]) if matching_match_events else None
    if "start_frame" in assertion.raw:
        window_start = int(assertion.raw["start_frame"])
    elif first_match_frame is not None:
        window_start = first_match_frame + start_after_match_frames
    else:
        window_start = 0
    if "end_frame" in assertion.raw:
        window_end = int(assertion.raw["end_frame"])
    else:
        window_end = window_start + frame_window

    failures: list[str] = []
    if filters and not matching_match_events:
        failures.append("no match.state row matched required identity filters")

    window_match_events = [
        event
        for event in events
        if event.get("kind") == "match.state"
        and (frame := event_frame(event)) is not None
        and window_start <= frame <= window_end
        and isinstance(event.get("payload"), dict)
    ]
    identity_drift_events = [
        event
        for event in window_match_events
        if not payload_matches_filters(event["payload"], filters)
    ]
    if filters and assertion.raw.get("require_match_identity_stable") is True and identity_drift_events:
        failures.append(
            f"{len(identity_drift_events)} match.state row(s) in window failed required identity filters"
        )

    considered_rows: list[dict[str, Any]] = []
    matched_rows: list[dict[str, Any]] = []
    match_samples: list[dict[str, Any]] = []
    row_failures: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "player.state":
            continue
        frame = event_frame(event)
        if frame is None or frame < window_start or frame > window_end:
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict) or payload.get("port") != port:
            continue
        compact_row = compact_player_row(event, payload)
        considered_rows.append(compact_row)
        ok, payload_failures, observed = player_payload_matches_window_assertion(
            payload,
            assertion,
            max_abs_position=max_abs_position,
        )
        match_samples.append({"row": compact_row, "matched": ok})
        if ok:
            matched_rows.append(compact_row)
        elif len(row_failures) < 10:
            row_failures.append(
                {
                    "row": compact_row,
                    "observed": observed,
                    "failures": payload_failures,
                }
            )

    if len(matched_rows) < min_rows:
        failures.append(
            f"matching player.state rows for port {port} {len(matched_rows)} < required {min_rows}"
        )
        if row_failures:
            failures.extend(row_failures[0]["failures"])

    matched_runs = player_state_matched_runs(match_samples, max_frame_gap=max_frame_gap)
    best_run_by_count = max(
        matched_runs,
        key=lambda run: (int(run["row_count"]), int(run["span_frames"])),
        default=None,
    )
    best_run_by_span = max(
        matched_runs,
        key=lambda run: (int(run["span_frames"]), int(run["row_count"])),
        default=None,
    )
    gap_label = (
        f"with max_frame_gap {max_frame_gap}"
        if max_frame_gap is not None
        else "without a max_frame_gap limit"
    )
    min_consecutive_rows = assertion.raw.get("min_consecutive_rows")
    if min_consecutive_rows is not None:
        best_count = int(best_run_by_count["row_count"]) if best_run_by_count else 0
        required_count = int(min_consecutive_rows)
        if best_count < required_count:
            failures.append(
                f"consecutive matching player.state rows for port {port} "
                f"{best_count} < required {required_count} {gap_label}"
            )
    min_matched_span_frames = assertion.raw.get("min_matched_span_frames")
    if min_matched_span_frames is not None:
        best_span = int(best_run_by_span["span_frames"]) if best_run_by_span else 0
        required_span = int(min_matched_span_frames)
        if best_span < required_span:
            failures.append(
                f"matched player.state span for port {port} {best_span} < "
                f"required {required_span} frames {gap_label}"
            )

    return {
        "schema": "melee.player_state_window_report/v1",
        "ok": not failures,
        "filters": filters,
        "events": str(events_path),
        "port": port,
        "window": {
            "start_frame": window_start,
            "end_frame": window_end,
            "frame_window": frame_window,
            "start_after_match_frames": start_after_match_frames,
        },
        "match_rows": len(matching_match_events),
        "window_match_rows": len(window_match_events),
        "max_frame_gap": max_frame_gap,
        "identity_drift_rows": [
            {
                "frame": event.get("frame"),
                "payload": event.get("payload"),
            }
            for event in identity_drift_events[:10]
        ],
        "considered_rows": len(considered_rows),
        "matched_rows": len(matched_rows),
        "matched_runs": matched_runs,
        "best_matched_run": best_run_by_count,
        "best_matched_run_by_count": best_run_by_count,
        "best_matched_run_by_span": best_run_by_span,
        "first_match": matched_rows[0] if matched_rows else None,
        "sample_failures": row_failures,
        "failures": failures,
    }


def external_stage_visual_assertion_report(
    assertion: ScenarioAssertion,
    *,
    events_path: Path,
) -> dict[str, Any]:
    events = load_jsonl_events(events_path)
    scene_key = assertion.raw.get("scene_key")
    min_rows = int(assertion.raw.get("min_rows", 1))
    min_total_visible = int(
        assertion.raw.get("min_total_visible_pobj_count", 0)
    )
    required_maps = [
        {
            "map_id": int(requirement["map_id"]),
            "min_visible_pobj_count": int(
                requirement.get("min_visible_pobj_count", 0)
            ),
        }
        for requirement in assertion.raw["required_maps"]
    ]
    visual_rows: list[dict[str, Any]] = []
    map_visible_peaks: dict[int, int] = {}
    total_visible_peak = 0
    matching_rows = 0

    for event in events:
        if event.get("kind") != "external_stage.visual_state":
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        if scene_key is not None and payload.get("scene_key") != scene_key:
            continue
        visible_by_map: dict[int, int] = {}
        stage_gobjs = payload.get("stage_gobjs")
        if isinstance(stage_gobjs, list):
            for gobj in stage_gobjs:
                if not isinstance(gobj, dict):
                    continue
                map_id = gobj.get("map_id")
                visible_pobjs = gobj.get("visible_pobj_count")
                if (
                    isinstance(map_id, int)
                    and not isinstance(map_id, bool)
                    and isinstance(visible_pobjs, int)
                    and not isinstance(visible_pobjs, bool)
                ):
                    visible_by_map[map_id] = max(
                        visible_by_map.get(map_id, 0), visible_pobjs
                    )
                    map_visible_peaks[map_id] = max(
                        map_visible_peaks.get(map_id, 0), visible_pobjs
                    )
        total_visible = sum(max(count, 0) for count in visible_by_map.values())
        total_visible_peak = max(total_visible_peak, total_visible)
        missing_or_incomplete = [
            requirement
            for requirement in required_maps
            if requirement["map_id"] not in visible_by_map
            or visible_by_map[requirement["map_id"]]
            < requirement["min_visible_pobj_count"]
        ]
        row_ok = not missing_or_incomplete and total_visible >= min_total_visible
        if row_ok:
            matching_rows += 1
        visual_rows.append(
            {
                "frame": event_frame(event),
                "visible_by_map": {
                    str(map_id): count
                    for map_id, count in sorted(visible_by_map.items())
                },
                "total_visible_pobj_count": total_visible,
                "ok": row_ok,
            }
        )

    failures: list[str] = []
    if matching_rows < min_rows:
        failures.append(
            f"external visual rows satisfying map contract {matching_rows} "
            f"< required {min_rows}"
        )
    for requirement in required_maps:
        map_id = requirement["map_id"]
        required_visible = requirement["min_visible_pobj_count"]
        observed_visible = map_visible_peaks.get(map_id)
        if observed_visible is None:
            failures.append(f"external visual map {map_id} was never observed")
        elif observed_visible < required_visible:
            failures.append(
                f"external visual map {map_id} visible PObjs {observed_visible} "
                f"< required {required_visible}"
            )
    if total_visible_peak < min_total_visible:
        failures.append(
            f"external visual PObj total peak {total_visible_peak} "
            f"< required {min_total_visible}"
        )

    return {
        "schema": "melee.external_stage_visual_report/v1",
        "ok": not failures,
        "scene_key": scene_key,
        "visual_rows": len(visual_rows),
        "matching_rows": matching_rows,
        "min_rows": min_rows,
        "required_maps": required_maps,
        "map_visible_peaks": {
            str(map_id): count
            for map_id, count in sorted(map_visible_peaks.items())
        },
        "total_visible_pobj_peak": total_visible_peak,
        "min_total_visible_pobj_count": min_total_visible,
        "samples": visual_rows[:10],
        "failures": failures,
    }


def match_survival_assertion_report(
    assertion: ScenarioAssertion,
    *,
    events_path: Path,
    root: Path,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    events = load_jsonl_events(events_path)
    filters = match_survival_filters(assertion, root=root, iso_path=iso_path)
    min_match_rows = int(assertion.raw.get("min_match_rows", 1))
    min_player_rows = int(assertion.raw.get("min_player_rows", 0))
    required_ports = assertion.raw.get("required_player_ports", [])
    if not isinstance(required_ports, list):
        required_ports = []
    required_ports_set = {int(port) for port in required_ports if isinstance(port, int)}
    max_abs_position = float(assertion.raw.get("max_abs_position", 10000.0))

    match_events = [event for event in events if event.get("kind") == "match.state"]
    matching_match_events = [
        event
        for event in match_events
        if isinstance(event.get("payload"), dict)
        and payload_matches_filters(event["payload"], filters)
    ]

    failures: list[str] = []
    exception_events = [
        {
            "frame": event.get("frame"),
            "payload": event.get("payload"),
        }
        for event in events
        if event.get("kind") == "cpu.exception"
    ]
    if exception_events:
        failures.append(f"{len(exception_events)} cpu.exception event(s) observed")
    invalid_memory_access_events = [
        {
            "frame": event.get("frame"),
            "payload": event.get("payload"),
        }
        for event in events
        if event.get("kind") == "memory.invalid_access"
    ]
    if invalid_memory_access_events:
        failures.append(
            f"{len(invalid_memory_access_events)} memory.invalid_access event(s) observed"
        )
    if len(matching_match_events) < min_match_rows:
        failures.append(
            f"matching match.state rows {len(matching_match_events)} < required {min_match_rows}"
        )

    first_frame = event_frame(matching_match_events[0]) if matching_match_events else None
    last_frame = event_frame(matching_match_events[-1]) if matching_match_events else None
    if first_frame is not None:
        drifted = [
            {
                "frame": event.get("frame"),
                "payload": event.get("payload"),
            }
            for event in match_events
            if (event_frame(event) or -1) >= first_frame
            and isinstance(event.get("payload"), dict)
            and not payload_matches_filters(event["payload"], filters)
        ]
        if drifted:
            failures.append(
                f"{len(drifted)} match.state row(s) after first match failed required identity filters"
            )

    player_rows_by_port: dict[int, int] = {}
    invalid_player_rows: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") != "player.state":
            continue
        frame = event_frame(event)
        if first_frame is not None and frame is not None and frame < first_frame:
            continue
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        port = payload.get("port")
        if not isinstance(port, int) or isinstance(port, bool):
            continue
        if required_ports_set and port not in required_ports_set:
            continue
        player_rows_by_port[port] = player_rows_by_port.get(port, 0) + 1
        if not finite_player_position(payload, max_abs_position):
            invalid_player_rows.append({"frame": frame, "port": port, "position": payload.get("position")})

    if required_ports_set:
        for port in sorted(required_ports_set):
            observed = player_rows_by_port.get(port, 0)
            if observed < min_player_rows:
                failures.append(
                    f"player.state rows for port {port} {observed} < required {min_player_rows}"
                )
    elif min_player_rows and sum(player_rows_by_port.values()) < min_player_rows:
        failures.append(
            f"player.state rows {sum(player_rows_by_port.values())} < required {min_player_rows}"
        )
    if invalid_player_rows:
        failures.append(f"{len(invalid_player_rows)} player.state row(s) had invalid positions")

    external_stage_runtime_rows = [
        event
        for event in events
        if event.get("kind") == "external_stage.runtime"
        and (frame := event_frame(event)) is not None
        and (first_frame is None or frame >= first_frame)
        and isinstance(event.get("payload"), dict)
    ]
    external_stage_runtime_payloads = [
        event["payload"] for event in external_stage_runtime_rows
    ]
    max_stage_sfx_call_count = external_stage_telemetry.max_integer(
        external_stage_runtime_payloads, "stage_sfx_call_count"
    )
    max_bridged_stage_sfx_count = external_stage_telemetry.max_integer(
        external_stage_runtime_payloads, "bridged_stage_sfx_count"
    )
    last_stage_sfx_id = external_stage_telemetry.latest_counted_integer(
        external_stage_runtime_payloads,
        value_field="last_stage_sfx_id",
        counter_field="stage_sfx_call_count",
    )
    actor_guard = external_stage_telemetry.summarize_actor_guard(
        external_stage_runtime_payloads
    )
    min_stage_sfx_call_count = assertion.raw.get("min_stage_sfx_call_count")
    if (
        min_stage_sfx_call_count is not None
        and max_stage_sfx_call_count < int(min_stage_sfx_call_count)
    ):
        failures.append(
            f"stage SFX calls {max_stage_sfx_call_count} < required "
            f"{int(min_stage_sfx_call_count)}"
        )
    min_bridged_stage_sfx_count = assertion.raw.get("min_bridged_stage_sfx_count")
    if (
        min_bridged_stage_sfx_count is not None
        and max_bridged_stage_sfx_count < int(min_bridged_stage_sfx_count)
    ):
        failures.append(
            f"bridged stage SFX calls {max_bridged_stage_sfx_count} < required "
            f"{int(min_bridged_stage_sfx_count)}"
        )
    expected_last_stage_sfx_id = assertion.raw.get("expected_last_stage_sfx_id")
    if (
        expected_last_stage_sfx_id is not None
        and last_stage_sfx_id != int(expected_last_stage_sfx_id)
    ):
        failures.append(
            f"last stage SFX id {last_stage_sfx_id!r} != required "
            f"{int(expected_last_stage_sfx_id)}"
        )
    for field, summary_field in (
        ("min_actor_proc_call_count", "max_proc_call_count"),
        ("min_actor_sanitize_count", "max_sanitize_count"),
        ("min_actor_quarantine_count", "max_quarantine_count"),
    ):
        observed = int(actor_guard[summary_field] or 0)
        required = assertion.raw.get(field)
        if required is not None and observed < int(required):
            failures.append(
                f"{field.removeprefix('min_')} {observed} < required {int(required)}"
            )
    expected_actor_binding_miss_count = assertion.raw.get(
        "expected_actor_binding_miss_count"
    )
    if (
        expected_actor_binding_miss_count is not None
        and actor_guard["max_binding_miss_count"]
        != int(expected_actor_binding_miss_count)
    ):
        failures.append(
            "actor_binding_miss_count "
            f"{actor_guard['max_binding_miss_count']} != required "
            f"{int(expected_actor_binding_miss_count)}"
        )
    for field, summary_field in (
        ("expected_last_sanitized_map_id", "last_sanitized_map_id"),
        ("expected_last_quarantined_map_id", "last_quarantined_map_id"),
    ):
        observed = actor_guard[summary_field]
        expected = assertion.raw.get(field)
        if expected is not None and observed != int(expected):
            failures.append(
                f"{field.removeprefix('expected_')} {observed!r} != required {int(expected)}"
            )
    required_quarantined_map_ids = assertion.raw.get(
        "required_quarantined_map_ids", []
    )
    quarantined_map_mask = int(actor_guard["quarantined_map_mask"] or 0)
    quarantined_map_mask_high = int(
        actor_guard["quarantined_map_mask_high"] or 0
    )
    for map_id in required_quarantined_map_ids:
        parsed_map_id = int(map_id)
        mask = (
            quarantined_map_mask
            if parsed_map_id < 32
            else quarantined_map_mask_high
        )
        bit = parsed_map_id if parsed_map_id < 32 else parsed_map_id - 32
        if mask & (1 << bit) == 0:
            failures.append(
                "quarantined map masks "
                f"0x{quarantined_map_mask_high:08x}{quarantined_map_mask:08x} "
                f"do not contain map {parsed_map_id}"
            )

    return {
        "schema": "melee.match_survival_report/v1",
        "ok": not failures,
        "filters": filters,
        "match_rows": len(matching_match_events),
        "min_match_rows": min_match_rows,
        "first_frame": first_frame,
        "last_frame": last_frame,
        "player_rows_by_port": {str(port): count for port, count in sorted(player_rows_by_port.items())},
        "min_player_rows": min_player_rows,
        "required_player_ports": sorted(required_ports_set),
        "invalid_player_rows": invalid_player_rows[:10],
        "cpu_exceptions": exception_events[:10],
        "invalid_memory_accesses": invalid_memory_access_events[:10],
        "external_stage_runtime_rows": len(external_stage_runtime_rows),
        "stage_sfx": {
            "max_call_count": max_stage_sfx_call_count,
            "last_id": last_stage_sfx_id,
            "max_bridged_count": max_bridged_stage_sfx_count,
        },
        "actor_guard": {
            **actor_guard,
            "quarantined_map_mask": f"0x{quarantined_map_mask:08x}",
            "quarantined_map_mask_high": f"0x{quarantined_map_mask_high:08x}",
        },
        "failures": failures,
    }


def spawn_positions_assertion_report(
    assertion: ScenarioAssertion,
    *,
    events_path: Path,
    root: Path,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    events = load_jsonl_events(events_path)
    filters = spawn_position_filters(assertion)
    expected_positions = expected_spawn_positions_for_assertion(
        assertion,
        root=root,
        iso_path=iso_path,
    )
    expected_by_port = {int(position["port"]): position for position in expected_positions}
    frame_window = int(assertion.raw.get("frame_window", 180))
    start_after_match_frames = int(assertion.raw.get("start_after_match_frames", 0))
    tolerance = float(assertion.raw.get("tolerance", 3.0))
    x_tolerance = float(assertion.raw.get("x_tolerance", tolerance))
    y_tolerance = float(assertion.raw.get("y_tolerance", tolerance))
    max_abs_position = float(assertion.raw.get("max_abs_position", 10000.0))

    matching_match_events = [
        event
        for event in events
        if event.get("kind") == "match.state"
        and isinstance(event.get("payload"), dict)
        and payload_matches_filters(event["payload"], filters)
        and event_frame(event) is not None
    ]
    failures: list[str] = []
    first_match_frame = event_frame(matching_match_events[0]) if matching_match_events else None
    if first_match_frame is None:
        failures.append("no matching match.state rows found")
        window_start = None
        window_end = None
    else:
        window_start = first_match_frame + start_after_match_frames
        window_end = window_start + frame_window

    teleport_cutoff_by_port: dict[int, int] = {}
    if first_match_frame is not None:
        for event in events:
            if event.get("kind") != "fighter.teleported":
                continue
            frame = event_frame(event)
            if frame is None or frame < first_match_frame:
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            port = payload.get("port")
            if not isinstance(port, int) or isinstance(port, bool) or port < 1 or port > 4:
                continue
            teleport_cutoff_by_port[port] = min(
                frame,
                teleport_cutoff_by_port.get(port, frame),
            )

    observed_by_port: dict[int, tuple[dict[str, Any], float, float]] = {}
    invalid_rows: list[dict[str, Any]] = []
    if window_start is not None and window_end is not None:
        for event in events:
            if event.get("kind") != "player.state":
                continue
            frame = event_frame(event)
            if frame is None or frame < window_start or frame > window_end:
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            port = payload.get("port")
            if not isinstance(port, int) or isinstance(port, bool):
                continue
            if port not in expected_by_port or port in observed_by_port:
                continue
            cutoff = teleport_cutoff_by_port.get(port)
            if cutoff is not None and frame >= cutoff:
                continue
            xy = player_position_xy(payload, max_abs_position)
            if xy is None:
                invalid_rows.append(
                    {"frame": frame, "port": port, "position": payload.get("position")}
                )
                continue
            observed_by_port[port] = (event, xy[0], xy[1])

    port_reports: list[dict[str, Any]] = []
    for port, expected in sorted(expected_by_port.items()):
        port_report: dict[str, Any] = {
            "port": port,
            "expected": {
                "x": expected["x"],
                "y": expected["y"],
                "source": expected.get("source"),
            },
            "observed": None,
            "delta": None,
            "distance": None,
            "x_tolerance": x_tolerance,
            "y_tolerance": y_tolerance,
            "teleport_cutoff_frame": teleport_cutoff_by_port.get(port),
            "ok": False,
        }
        observed = observed_by_port.get(port)
        if observed is None:
            failures.append(f"no pre-teleport player.state row observed for port {port}")
            port_reports.append(port_report)
            continue
        event, observed_x, observed_y = observed
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        dx = observed_x - float(expected["x"])
        dy = observed_y - float(expected["y"])
        ok = abs(dx) <= x_tolerance and abs(dy) <= y_tolerance
        if not ok:
            failures.append(
                f"port {port} spawn delta ({dx:.3f}, {dy:.3f}) exceeds "
                f"tolerance ({x_tolerance:.3f}, {y_tolerance:.3f})"
            )
        port_report.update(
            {
                "observed": compact_player_row(event, payload),
                "delta": {"x": dx, "y": dy},
                "distance": math.hypot(dx, dy),
                "ok": ok,
            }
        )
        port_reports.append(port_report)

    if invalid_rows:
        failures.append(f"{len(invalid_rows)} player.state row(s) had invalid positions")

    return {
        "schema": "melee.spawn_positions_report/v1",
        "ok": not failures,
        "filters": filters,
        "events": str(events_path),
        "first_match_frame": first_match_frame,
        "match_rows": len(matching_match_events),
        "window": {
            "start_frame": window_start,
            "end_frame": window_end,
            "frame_window": frame_window,
            "start_after_match_frames": start_after_match_frames,
        },
        "expected_count": len(expected_positions),
        "observed_count": len(observed_by_port),
        "ports": port_reports,
        "invalid_player_rows": invalid_rows[:10],
        "failures": failures,
    }


def complete_assertion_report(
    report: dict[str, Any], verifier_report: dict[str, Any]
) -> dict[str, Any]:
    report["ok"] = bool(verifier_report.get("ok", True))
    report["report"] = verifier_report
    if not report["ok"]:
        report["failures"] = list(verifier_report.get("failures", []))
    return report


def evaluate_scenario_assertion(
    assertion: ScenarioAssertion,
    *,
    events_path: Path,
    root: Path | None = None,
    iso_path: Path | None = None,
) -> dict[str, Any]:
    if root is None:
        root = repo_root()
    report: dict[str, Any] = {
        "id": assertion.id,
        "type": assertion.kind,
        "ok": False,
        "failures": [],
    }
    try:
        if assertion.kind == "moving_platform_runtime":
            verifier_report = verify_moving_platform_runtime.verify_events(
                verify_moving_platform_runtime.load_events(events_path),
                **moving_platform_runtime_assertion_kwargs(assertion),
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "ingame_editor_freeze":
            verifier_report = verify_ingame_editor_freeze.verify_events(
                verify_ingame_editor_freeze.load_events(events_path),
                min_observed_frames=assertion.raw.get(
                    "min_observed_frames", 2
                ),
                require_final_event=assertion.raw.get(
                    "require_final_event", True
                ),
                max_request_frames_before_freeze=assertion.raw.get(
                    "max_request_frames_before_freeze", 180
                ),
                max_match_frames_before_freeze=assertion.raw.get(
                    "max_match_frames_before_freeze"
                ),
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "ingame_editor_reentry":
            verifier_report = verify_ingame_editor_reentry.verify_events(
                verify_ingame_editor_reentry.load_events(events_path),
                minimum_reentry_count=assertion.raw.get(
                    "minimum_reentry_count", 1
                ),
                minimum_clone_count=assertion.raw.get(
                    "minimum_clone_count", 0
                ),
                require_stock_pause=assertion.raw.get(
                    "require_stock_pause", False
                ),
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "meta_stage_runtime":
            verifier_report = verify_meta_stage_runtime.verify_events(
                verify_meta_stage_runtime.load_events(events_path),
                **meta_stage_runtime_assertion_kwargs(
                    assertion,
                    root=root,
                ),
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "meta_stage_platform_motion":
            verifier_report = verify_meta_stage_platform_motion.verify_events(
                verify_meta_stage_platform_motion.load_events(events_path),
                **meta_stage_platform_motion_assertion_kwargs(assertion),
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "meta_stage_sss_selection":
            verifier_report = meta_stage_sss_selection_assertion_report(
                assertion,
                events_path=events_path,
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "stage_runtime_collision":
            verifier_report = verify_stage_runtime_collision.verify_events(
                verify_stage_runtime_collision.load_events(events_path),
                **stage_runtime_collision_assertion_kwargs(
                    assertion,
                    root=root,
                    iso_path=iso_path,
                ),
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "stage_select_navigation":
            verifier_report = verify_stage_select_navigation.verify_events(
                verify_stage_select_navigation.load_events(events_path),
                **stage_select_navigation_assertion_kwargs(
                    assertion,
                    root=root,
                    iso_path=iso_path,
                ),
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "custom_sss_visual":
            verifier_report = custom_sss_visual_assertion_report(
                assertion,
                root=root,
                events_path=events_path,
                iso_path=iso_path,
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "external_stage_visual":
            verifier_report = external_stage_visual_assertion_report(
                assertion,
                events_path=events_path,
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "stage_landing_visual":
            verifier_report = stage_landing_visual_assertion_report(
                assertion,
                events_path=events_path,
                root=root,
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "stage_visual_sequence":
            verifier_report = stage_visual_sequence_assertion_report(
                assertion,
                root=root,
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "match_survival":
            verifier_report = match_survival_assertion_report(
                assertion,
                events_path=events_path,
                root=root,
                iso_path=iso_path,
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "player_state_window":
            verifier_report = player_state_window_assertion_report(
                assertion,
                events_path=events_path,
                root=root,
                iso_path=iso_path,
            )
            return complete_assertion_report(report, verifier_report)
        if assertion.kind == "spawn_positions":
            verifier_report = spawn_positions_assertion_report(
                assertion,
                events_path=events_path,
                root=root,
                iso_path=iso_path,
            )
            return complete_assertion_report(report, verifier_report)
        raise ValueError(f"Unsupported scenario assertion type: {assertion.kind}")
    except Exception as exc:  # noqa: BLE001 - convert verifier exceptions to scenario JSON.
        report["failures"] = [str(exc)]
        return report


def evaluate_scenario_assertions(
    assertions: list[ScenarioAssertion],
    *,
    events_path: Path,
    root: Path | None = None,
    iso_path: Path | None = None,
) -> list[dict[str, Any]]:
    reports = [
        evaluate_scenario_assertion(
            assertion,
            events_path=events_path,
            root=root,
            iso_path=iso_path,
        )
        for assertion in assertions
    ]
    # NoGUI may continue after Dolphin's panic handler reports an invalid
    # access. A rendered stage or grounded fighter cannot make that run safe.
    invalid_accesses = [
        {"frame": event.get("frame"), "payload": event.get("payload")}
        for event in load_jsonl_events(events_path)
        if event.get("kind") == "memory.invalid_access"
    ]
    if invalid_accesses:
        reports.append({
            "id": "emulator_memory_safety",
            "type": "emulator_memory_safety",
            "ok": False,
            "failures": [
                f"{len(invalid_accesses)} memory.invalid_access event(s) observed"
            ],
            "report": {"invalid_memory_accesses": invalid_accesses[:10]},
        })
    return reports


def read_log_tail(path: Path, max_bytes: int = 8192) -> str:
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - max_bytes), os.SEEK_SET)
        return handle.read().decode("utf-8", errors="replace")


def file_manifest(path: Path) -> dict[str, Any]:
    resolved = path.expanduser().resolve()
    manifest: dict[str, Any] = {
        "path": str(resolved),
        "exists": resolved.is_file(),
        "size": None,
        "mtime_ns": None,
        "sha1": None,
    }
    if resolved.is_file():
        stat_result = resolved.stat()
        sha1 = hashlib.sha1()
        with resolved.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                sha1.update(chunk)
        manifest.update(
            {
                "size": stat_result.st_size,
                "mtime_ns": stat_result.st_mtime_ns,
                "sha1": sha1.hexdigest(),
            }
        )
    return manifest


def dolphin_binary_marker_report(dolphin: Path, actions: list[ScenarioAction]) -> dict[str, Any]:
    required = sorted(
        marker.decode("utf-8", errors="replace")
        for marker in required_dolphin_binary_markers(actions)
    )
    missing: list[str] = []
    if dolphin.is_file():
        payload = dolphin.read_bytes()
        missing = [
            marker.decode("utf-8", errors="replace")
            for marker in sorted(required_dolphin_binary_markers(actions))
            if marker not in payload
        ]
    else:
        missing = list(required)
    return {
        "ok": not missing,
        "required_markers": required,
        "missing_markers": missing,
    }


def split_config_override(override: str) -> tuple[str, str] | None:
    if "=" not in override:
        return None
    key, value = override.split("=", 1)
    key = key.strip()
    if not key:
        return None
    return key, value.strip()


def effective_config_values(config_overrides: list[str]) -> tuple[dict[str, str], list[str]]:
    values: dict[str, str] = {}
    malformed: list[str] = []
    for override in config_overrides:
        parsed = split_config_override(override)
        if parsed is None:
            malformed.append(override)
            continue
        key, value = parsed
        values[key] = value
    return values, malformed


def scenario_has_visual_actions(actions: list[ScenarioAction]) -> bool:
    return any(action.kind in VISUAL_ACTION_TYPES for action in actions)


def resolve_graphics_profile(
    requested: str | None,
    *,
    actions: list[ScenarioAction],
) -> tuple[str, tuple[str, ...]]:
    profile = requested or "auto"
    if profile not in GRAPHICS_PROFILES:
        raise ValueError(
            f"graphics profile must be one of {', '.join(GRAPHICS_PROFILES)}, got {profile!r}"
        )
    visual_actions_present = scenario_has_visual_actions(actions)
    if profile == "auto":
        profile = "visual" if visual_actions_present else "functional"
    if profile == "functional" and visual_actions_present:
        raise ValueError(
            "functional graphics profile cannot run screenshot or video actions; "
            "use --graphics-profile visual or auto"
        )
    overrides = (
        VISUAL_DOLPHIN_CONFIG_OVERRIDES
        if profile == "visual"
        else FUNCTIONAL_DOLPHIN_CONFIG_OVERRIDES
    )
    return profile, overrides


def graphics_profile_report(
    *,
    selected_profile: str | None,
    config_overrides: list[str],
    actions: list[ScenarioAction],
) -> dict[str, Any]:
    effective, malformed = effective_config_values(
        collapse_config_overrides(config_overrides)
    )
    backend = effective.get("Dolphin.Core.GFXBackend")
    visual_actions_present = scenario_has_visual_actions(actions)
    failures: list[str] = []
    if malformed:
        failures.append("malformed config override(s): " + ", ".join(malformed))
    if selected_profile == "visual" and backend != "Metal":
        failures.append(f"visual profile requires Metal, got {backend!r}")
    if selected_profile == "functional" and backend != "Null":
        failures.append(f"functional profile requires Null, got {backend!r}")
    if visual_actions_present and backend == "Null":
        failures.append("visual actions cannot run with the Null graphics backend")
    return {
        "selected": selected_profile,
        "backend": backend,
        "visual_actions_present": visual_actions_present,
        "ok": not failures,
        "failures": failures,
    }


def audio_suppression_report(
    *,
    config_overrides: list[str],
    dolphin_ini: Path,
) -> dict[str, Any]:
    failures: list[str] = []
    config_overrides = collapse_config_overrides(config_overrides)
    missing_overrides = [
        override for override in REQUIRED_AUDIO_CONFIG_OVERRIDES if override not in config_overrides
    ]
    if missing_overrides:
        failures.append("missing launch override(s): " + ", ".join(missing_overrides))

    effective_overrides, malformed_overrides = effective_config_values(config_overrides)
    if malformed_overrides:
        failures.append("malformed launch override(s): " + ", ".join(malformed_overrides))
    wrong_effective_values: dict[str, dict[str, str | None]] = {}
    for key, expected in REQUIRED_EFFECTIVE_AUDIO_CONFIG.items():
        actual = effective_overrides.get(key)
        if actual != expected:
            wrong_effective_values[key] = {"expected": expected, "actual": actual}
    if wrong_effective_values:
        failures.append(
            "effective audio launch override(s) are not muted: "
            + ", ".join(
                f"{key}={details['actual']!r} expected {details['expected']!r}"
                for key, details in wrong_effective_values.items()
            )
        )

    missing_ini_lines: list[str] = []
    ini_text = dolphin_ini.read_text() if dolphin_ini.is_file() else ""
    if not ini_text:
        failures.append(f"missing Dolphin.ini: {dolphin_ini}")
    else:
        missing_ini_lines = [
            line for line in REQUIRED_DOLPHIN_INI_AUDIO_LINES if line not in ini_text
        ]
        if missing_ini_lines:
            failures.append("missing Dolphin.ini audio line(s): " + ", ".join(missing_ini_lines))

    return {
        "ok": not failures,
        "launch_overrides_ok": not missing_overrides,
        "dolphin_ini_ok": not missing_ini_lines and dolphin_ini.is_file(),
        "required_launch_overrides": list(REQUIRED_AUDIO_CONFIG_OVERRIDES),
        "missing_launch_overrides": missing_overrides,
        "required_effective_launch_overrides": dict(REQUIRED_EFFECTIVE_AUDIO_CONFIG),
        "effective_launch_overrides": {
            key: effective_overrides.get(key) for key in REQUIRED_EFFECTIVE_AUDIO_CONFIG
        },
        "wrong_effective_launch_overrides": wrong_effective_values,
        "malformed_launch_overrides": malformed_overrides,
        "required_dolphin_ini_lines": list(REQUIRED_DOLPHIN_INI_AUDIO_LINES),
        "missing_dolphin_ini_lines": missing_ini_lines,
        "failures": failures,
    }


def dolphin_launch_profile(
    *,
    runner: str,
    command: list[str],
    iso: Path,
    dolphin: Path,
    offsets: Path | None,
    runtime: dict[str, Path],
    platform: str,
    input_profile: str,
    load_state: Path | None,
    config_overrides: list[str],
    actions: list[ScenarioAction] | None = None,
    visual_only: bool = False,
    package_summary_guard: dict[str, Any] | None = None,
    graphics_profile: str | None = None,
) -> dict[str, Any]:
    action_list = actions or []
    default_dolphin = (repo_root() / DEFAULT_DOLPHIN_CANDIDATES[0]).resolve()
    dolphin_ini = runtime["user"] / "Config/Dolphin.ini"
    gc_pad_ini = runtime["user"] / "Config/GCPadNew.ini"
    marker_report = dolphin_binary_marker_report(dolphin, action_list)
    agent_telemetry_supported = bool(marker_report.get("ok"))
    audio_report = audio_suppression_report(
        config_overrides=config_overrides,
        dolphin_ini=dolphin_ini,
    )
    graphics_report = graphics_profile_report(
        selected_profile=graphics_profile,
        config_overrides=config_overrides,
        actions=action_list,
    )
    harness_comparable = agent_telemetry_supported and not visual_only and bool(
        audio_report.get("ok")
    )
    comparability_failures: list[str] = []
    if visual_only:
        comparability_failures.append("launch is visual-only and not telemetry comparable")
    elif not agent_telemetry_supported:
        comparability_failures.append("Dolphin binary does not support agent telemetry")
    if not audio_report.get("ok"):
        comparability_failures.append("audio suppression is not effective")
    launch_env = {
        "MELEE_DOLPHIN_CONTROL_DIR": None if visual_only else str(runtime["control"]),
        "MELEE_DOLPHIN_OFFSETS": None if visual_only or offsets is None else str(offsets),
    }
    return {
        "schema": DOLPHIN_LAUNCH_PROFILE_SCHEMA,
        "runner": runner,
        "platform": platform,
        "input_profile": input_profile,
        "manual_launch": runner == "launch-manual",
        "uses_visible_windowing": platform == "macos",
        "visual_only": bool(visual_only),
        "agent_telemetry_supported": agent_telemetry_supported,
        "harness_comparable": harness_comparable,
        "dolphin_binary": {
            **file_manifest(dolphin),
            "is_default_agent_binary": dolphin.expanduser().resolve() == default_dolphin,
            "binary_name": dolphin.name,
            "agent_marker_check": marker_report,
        },
        "iso": file_manifest(iso),
        "offsets": file_manifest(offsets) if offsets is not None else None,
        "package_summary_guard": package_summary_guard,
        "load_state": file_manifest(load_state) if load_state is not None else None,
        "runtime_dirs": {
            "user_dir": str(runtime["user"]),
            "control_dir": str(runtime["control"]),
            "inputs_dir": str(runtime["inputs"]),
            "actions_dir": str(runtime["actions"]),
            "artifacts_dir": str(runtime["artifacts"]),
        },
        "runtime_config": {
            "dolphin_ini": file_manifest(dolphin_ini),
            "gc_pad_ini": file_manifest(gc_pad_ini),
        },
        "audio_suppression": audio_report,
        "graphics": graphics_report,
        "config_overrides": list(config_overrides),
        "command": list(command),
        "env": launch_env,
        "manual_headless_comparability": {
            "comparable_receipt_schema": MANUAL_LAUNCH_RECEIPT_SCHEMA,
            "harness_comparable": harness_comparable,
            "agent_telemetry_required": not visual_only,
            "shared_invariants": [
                "iso.sha1",
                "offsets.sha1",
                "dolphin_binary.sha1",
                "runtime_dirs.user_dir",
                "audio_suppression.ok",
            ],
            "expected_differences": [
                "runner",
                "input_profile",
                "platform",
                "uses_visible_windowing",
                "Dolphin.Core.EmulationSpeed",
            ],
            "failures": comparability_failures,
        },
    }


def scenario_result_path(runtime: dict[str, Path]) -> Path:
    return runtime["artifacts"] / "last_scenario_result.json"


def emit_scenario_result(runtime: dict[str, Path], payload: dict[str, Any]) -> None:
    payload.setdefault("schema", SCENARIO_RESULT_SCHEMA)
    status = str(payload.get("status", "unknown"))
    status_slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", status).strip("_") or "unknown"
    result_id = str(payload.get("result_id") or f"{time.time_ns()}_{status_slug}")
    payload["result_id"] = result_id
    run_dir = runtime["artifacts"] / "scenario-runs"
    run_dir.mkdir(parents=True, exist_ok=True)
    result_path = run_dir / f"{result_id}.json"
    payload["result_path"] = str(result_path)

    events_path = runtime["control"] / "events.jsonl"
    if events_path.is_file():
        events_archive_path = run_dir / f"{result_id}.events.jsonl"
        events_archive_path.write_bytes(events_path.read_bytes())
        payload["events_archive_path"] = str(events_archive_path)
        payload.setdefault("events_path", str(events_path))

    write_json_atomic(scenario_result_path(runtime), payload)
    write_json_atomic(result_path, payload)
    print(json.dumps(payload, indent=2))


def _normalized_path_string(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    stripped = value.rstrip("/\\")
    try:
        return str(Path(stripped).expanduser().resolve())
    except OSError:
        return stripped


def agent_launch_context_report(
    *,
    events_path: Path,
    launch_profile: dict[str, Any],
) -> dict[str, Any]:
    events = load_jsonl_events(events_path)
    context_events = [event for event in events if event.get("kind") == "agent.launch.context"]
    if not context_events:
        return {
            "ok": False,
            "events_path": str(events_path),
            "present": False,
            "failures": ["no agent.launch.context telemetry was emitted"],
        }

    event = context_events[0]
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "events_path": str(events_path),
            "present": True,
            "event": event,
            "failures": ["agent.launch.context payload is not an object"],
        }

    failures: list[str] = []
    env = launch_profile.get("env")
    env = env if isinstance(env, dict) else {}
    expected_control = _normalized_path_string(env.get("MELEE_DOLPHIN_CONTROL_DIR"))
    observed_control = _normalized_path_string(payload.get("control_dir"))
    if expected_control is not None and observed_control != expected_control:
        failures.append(
            f"control_dir {observed_control!r} != expected {expected_control!r}"
        )
    if payload.get("control_env_present") is not True:
        failures.append("control env was not present in Dolphin")

    expected_offsets = _normalized_path_string(env.get("MELEE_DOLPHIN_OFFSETS"))
    observed_offsets_env = _normalized_path_string(payload.get("offsets_env"))
    observed_offsets_source = _normalized_path_string(payload.get("offsets_source_path"))
    offsets_loaded = payload.get("offsets_loaded")
    if expected_offsets is None:
        if payload.get("offsets_env_present") is True:
            failures.append("offsets env was present when launch profile had no offsets")
        if offsets_loaded is True:
            failures.append("offsets loaded when launch profile had no offsets")
    else:
        if observed_offsets_env != expected_offsets:
            failures.append(
                f"offsets_env {observed_offsets_env!r} != expected {expected_offsets!r}"
            )
        if observed_offsets_source != expected_offsets:
            failures.append(
                f"offsets_source_path {observed_offsets_source!r} != expected {expected_offsets!r}"
            )
        if offsets_loaded is not True:
            failures.append("offsets file was not loaded by Dolphin")

    return {
        "ok": not failures,
        "events_path": str(events_path),
        "present": True,
        "frame": event.get("frame"),
        "payload": payload,
        "failures": failures,
    }


def dolphin_process_report(
    *,
    process: subprocess.Popen[Any],
    command: list[str],
    stdout_path: Path,
    stderr_path: Path,
    events_path: Path,
    timed_out: bool,
    terminated_by_harness: bool,
    killed_after_timeout: bool,
    scenario_deadline_expired: bool,
    completion_observed_after_deadline: bool,
    termination_grace_timed_out: bool,
    force_killed: bool,
    exit_reason: str | None,
    last_event: dict[str, Any] | None,
    launch_profile: dict[str, Any],
) -> dict[str, Any]:
    return {
        "pid": process.pid,
        "command": command,
        "returncode": process.returncode,
        "exit_reason": exit_reason,
        "timed_out": timed_out,
        "terminated_by_harness": terminated_by_harness,
        "killed_after_timeout": killed_after_timeout,
        "scenario_deadline_expired": scenario_deadline_expired,
        "completion_observed_after_deadline": completion_observed_after_deadline,
        "termination_grace_timed_out": termination_grace_timed_out,
        "force_killed": force_killed,
        "stdout_path": str(stdout_path),
        "stderr_path": str(stderr_path),
        "stdout_tail": read_log_tail(stdout_path),
        "stderr_tail": read_log_tail(stderr_path),
        "last_event": last_event,
        "launch_profile": launch_profile,
        "agent_launch_context": agent_launch_context_report(
            events_path=events_path,
            launch_profile=launch_profile,
        ),
    }


def manual_launch_receipt(
    *,
    process: subprocess.Popen[Any],
    command: list[str],
    iso: Path,
    dolphin: Path,
    offsets: Path | None,
    package_summary: dict[str, Any] | None,
    runtime: dict[str, Path],
    platform: str,
    input_profile: str,
    load_state: Path | None,
    stdout_path: Path,
    stderr_path: Path,
    launch_profile: dict[str, Any],
    started_at_ns: int,
    visual_only: bool,
    agent_launch_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    visual_only_limitations = None
    if visual_only:
        visual_only_limitations = {
            "agent_offsets_ignored_by_dolphin": offsets is not None,
            "agent_control_dir_ignored_by_dolphin": True,
            "queued_actions_supported": False,
            "structured_telemetry_supported": False,
            "package_summary_guard_is_prelaunch_only": package_summary is not None,
        }

    return {
        "schema": MANUAL_LAUNCH_RECEIPT_SCHEMA,
        "pid": process.pid,
        "started_at_ns": started_at_ns,
        "command": command,
        "platform": platform,
        "input_profile": input_profile,
        "visual_only": bool(visual_only),
        "agent_telemetry_supported": bool(launch_profile.get("agent_telemetry_supported")),
        "harness_comparable": bool(launch_profile.get("harness_comparable")),
        "iso": file_manifest(iso),
        "dolphin": file_manifest(dolphin),
        "offsets": file_manifest(offsets) if offsets is not None else None,
        "package_summary": package_summary,
        "package_summary_guard": package_summary,
        "load_state": file_manifest(load_state) if load_state is not None else None,
        "runtime": {
            "user_dir": str(runtime["user"]),
            "control_dir": str(runtime["control"]),
            "inputs_dir": str(runtime["inputs"]),
            "actions_dir": str(runtime["actions"]),
            "artifacts_dir": str(runtime["artifacts"]),
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
        },
        "launch_profile": launch_profile,
        "agent_launch_context": agent_launch_context,
        "visual_only_limitations": visual_only_limitations,
        "user_visible_dolphin_confirmed": False,
    }


def wait_for_agent_launch_context(
    *,
    events_path: Path,
    launch_profile: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    deadline = time.time() + max(0.0, timeout)
    report = agent_launch_context_report(
        events_path=events_path,
        launch_profile=launch_profile,
    )
    while not report.get("present") and time.time() < deadline:
        time.sleep(0.05)
        report = agent_launch_context_report(
            events_path=events_path,
            launch_profile=launch_profile,
        )
    report["timeout_seconds"] = timeout
    return report


def agent_launch_context_is_ok(agent_launch_context: dict[str, Any] | None) -> bool:
    return (
        isinstance(agent_launch_context, dict)
        and agent_launch_context.get("present") is True
        and agent_launch_context.get("ok") is True
    )


def launch_profile_with_manual_observation(
    launch_profile: dict[str, Any],
    *,
    agent_launch_context: dict[str, Any] | None,
    visual_only: bool,
) -> dict[str, Any]:
    profile = copy.deepcopy(launch_profile)
    comparability = profile.get("manual_headless_comparability")
    if not isinstance(comparability, dict):
        comparability = {}
    failures = [
        str(failure)
        for failure in comparability.get("failures", [])
        if isinstance(failure, str)
    ]
    context_ok = agent_launch_context_is_ok(agent_launch_context)
    context_required = not visual_only
    if context_required and not context_ok:
        if isinstance(agent_launch_context, dict):
            context_failures = agent_launch_context.get("failures")
            if isinstance(context_failures, list) and context_failures:
                detail = "; ".join(str(item) for item in context_failures)
            else:
                detail = "agent launch context was not confirmed"
        else:
            detail = "agent launch context was not captured"
        failures.append(f"agent.launch.context was not confirmed: {detail}")

    comparable = (
        bool(profile.get("agent_telemetry_supported"))
        and not bool(profile.get("visual_only"))
        and bool(profile.get("audio_suppression", {}).get("ok"))
        and context_ok
    )
    profile["harness_comparable"] = comparable
    comparability.update(
        {
            "harness_comparable": comparable,
            "agent_launch_context_required": context_required,
            "agent_launch_context_ok": context_ok,
            "failures": failures,
        }
    )
    profile["manual_headless_comparability"] = comparability
    return profile


def write_manual_launch_live_marker(
    *,
    runtime: Path,
    process: subprocess.Popen[Any],
    receipt_path: Path,
    command: list[str],
    iso: Path,
) -> None:
    write_json_atomic(
        manual_launch_live_path(runtime),
        {
            "schema": MANUAL_LAUNCH_LIVE_SCHEMA,
            "pid": process.pid,
            "started_at_ns": time.time_ns(),
            "receipt_path": str(receipt_path),
            "command": command,
            "iso": str(iso),
        },
    )


def queue_manual_load_state(root: Path, control: Path, load_state: Path, offsets: Path | None) -> None:
    action = ScenarioAction(
        raw={"type": "load_state", "path": str(load_state), "at": {"frame": 2}},
        id="__manual_load_state__",
        kind="load_state",
        transport=None,
        trigger={"type": "frame", "frame": 2},
        resolved_frame=2,
    )
    submit_non_input_action(root, control, action, offsets)


def launch_manual(args: argparse.Namespace) -> int:
    root = repo_root()
    iso = resolve_iso(root, args.iso)
    dolphin = resolve_dolphin(root, args.dolphin)
    offsets = resolve_offsets(iso, args.offsets)
    package_summary = launch_package_summary_guard(
        root=root,
        explicit_value=getattr(args, "package_summary", None),
        iso=iso,
        offsets=offsets,
    )
    load_state = Path(args.load_state).expanduser().resolve() if args.load_state else None
    if load_state is not None and not load_state.is_file():
        raise FileNotFoundError(f"manual load-state path does not exist: {load_state}")
    allow_uninstrumented = bool(getattr(args, "allow_uninstrumented", False))
    telemetry_timeout = float(getattr(args, "telemetry_timeout", 0.5))
    marker_report = dolphin_binary_marker_report(dolphin, [])
    visual_only = False
    if marker_report["ok"]:
        validate_dolphin_binary_supports_actions(dolphin, [])
    elif allow_uninstrumented:
        if load_state is not None:
            raise ValueError(
                "--load-state requires an instrumented Dolphin; "
                "visual-only uninstrumented launches cannot consume queued actions"
            )
        if args.input_profile == "pipe":
            raise ValueError(
                "--input-profile pipe requires an instrumented Dolphin; "
                "use --input-profile keyboard or adapter for visual-only uninstrumented launches"
            )
        if args.platform != "macos":
            raise ValueError(
                "--platform headless requires the instrumented dolphin-emu-nogui binary; "
                "visual-only uninstrumented launches must use --platform macos"
            )
        visual_only = True
    else:
        validate_dolphin_binary_supports_actions(dolphin, [])

    if bool(getattr(args, "kill_existing_dolphin", False)):
        kill_existing_dolphin_processes(runtime_root(root), dolphin)

    try:
        with RuntimeLock(runtime_root(root)):
            runtime = ensure_runtime(
                root,
                input_profile=args.input_profile,
                output_game_id=iso_game_id(iso),
            )
            clear_control_dir(runtime["control"])
            if load_state is not None:
                queue_manual_load_state(root, runtime["control"], load_state, offsets)

            extra_config = list(MANUAL_DOLPHIN_CONFIG_OVERRIDES)
            extra_config.extend(args.config or [])
            extra_config = collapse_config_overrides(extra_config)
            command = build_launch_command(
                dolphin=dolphin,
                iso=iso,
                user=runtime["user"],
                platform=args.platform,
                extra_config=extra_config,
            )
            launch_profile = dolphin_launch_profile(
                runner="launch-manual",
                command=command,
                iso=iso,
                dolphin=dolphin,
                offsets=offsets,
                runtime=runtime,
                platform=args.platform,
                input_profile=args.input_profile,
                load_state=load_state,
                config_overrides=extra_config,
                actions=[],
                visual_only=visual_only,
                package_summary_guard=package_summary,
            )
            env = dict(os.environ)
            if visual_only:
                env.pop("MELEE_DOLPHIN_CONTROL_DIR", None)
                env.pop("MELEE_DOLPHIN_OFFSETS", None)
            else:
                env["MELEE_DOLPHIN_CONTROL_DIR"] = str(runtime["control"])
            if offsets is not None and not visual_only:
                env["MELEE_DOLPHIN_OFFSETS"] = str(offsets)
            else:
                env.pop("MELEE_DOLPHIN_OFFSETS", None)

            stdout_path = runtime["artifacts"] / "dolphin.manual.stdout.log"
            stderr_path = runtime["artifacts"] / "dolphin.manual.stderr.log"
            receipt_path = runtime["artifacts"] / "manual_launch_receipt.json"
            receipt_path.unlink(missing_ok=True)
            with stdout_path.open("ab") as stdout_handle, stderr_path.open("ab") as stderr_handle:
                started_at_ns = time.time_ns()
                popen_kwargs: dict[str, Any] = {
                    "env": env,
                    "stdout": stdout_handle,
                    "stderr": stderr_handle,
                }
                if args.detach:
                    popen_kwargs["start_new_session"] = True
                process = subprocess.Popen(command, **popen_kwargs)
                agent_context = (
                    None
                    if visual_only
                    else wait_for_agent_launch_context(
                        events_path=runtime["control"] / "events.jsonl",
                        launch_profile=launch_profile,
                        timeout=telemetry_timeout,
                    )
                )
                launch_profile = launch_profile_with_manual_observation(
                    launch_profile,
                    agent_launch_context=agent_context,
                    visual_only=visual_only,
                )
                receipt = manual_launch_receipt(
                    process=process,
                    command=command,
                    iso=iso,
                    dolphin=dolphin,
                    offsets=offsets,
                    package_summary=package_summary,
                    runtime=runtime,
                    platform=args.platform,
                    input_profile=args.input_profile,
                    load_state=load_state,
                    stdout_path=stdout_path,
                    stderr_path=stderr_path,
                    launch_profile=launch_profile,
                    started_at_ns=started_at_ns,
                    visual_only=visual_only,
                    agent_launch_context=agent_context,
                )
                write_json_atomic(receipt_path, receipt)
                if args.detach:
                    write_manual_launch_live_marker(
                        runtime=runtime["runtime"],
                        process=process,
                        receipt_path=receipt_path,
                        command=command,
                        iso=iso,
                    )
                print(
                    json.dumps(
                        {
                            "status": "launched",
                            "pid": process.pid,
                            "receipt_path": str(receipt_path),
                            "receipt": receipt,
                        },
                        indent=2,
                    )
                )
                if args.detach:
                    return 0
                try:
                    return int(process.wait())
                except KeyboardInterrupt:
                    process.terminate()
                    try:
                        return int(process.wait(timeout=3))
                    except subprocess.TimeoutExpired:
                        process.kill()
                        return int(process.wait(timeout=3))
    except RuntimeLockError as exc:
        print(str(exc), file=sys.stderr)
        return 2


def run_scenario(args: argparse.Namespace) -> int:
    root = repo_root()
    scenario_path = Path(args.scenario).expanduser().resolve()
    scenario = json.loads(scenario_path.read_text())
    scenario = resolve_scenario_manifest_stage_references(scenario, root=root)
    actions = validate_scenario(scenario)
    assertions = load_assertions(scenario)
    validate_runtime_action_paths(root, actions)
    boot = scenario.get("boot", {})
    iso = resolve_iso(root, args.iso or boot.get("iso"))
    dolphin = resolve_dolphin(root, args.dolphin or boot.get("dolphin"))
    offsets = resolve_offsets(
        iso,
        getattr(args, "offsets", None) or boot.get("offsets"),
    )
    package_summary = launch_package_summary_guard(
        root=root,
        explicit_value=getattr(args, "package_summary", None) or boot.get("package_summary"),
        iso=iso,
        offsets=offsets,
    )
    validate_dolphin_binary_supports_actions(dolphin, actions)
    load_state = None
    if args.load_state or boot.get("load_state"):
        load_state = Path(args.load_state or boot["load_state"]).expanduser().resolve()
        if not load_state.is_file():
            raise FileNotFoundError(f"boot load_state path does not exist: {load_state}")

    try:
        with RuntimeLock(runtime_root(root)):
            runtime = ensure_runtime(root, output_game_id=iso_game_id(iso))
            stage_editor_card_fixture = prepare_stage_editor_card_fixture(
                runtime["user"],
                fresh=bool(boot.get("fresh_stage_editor_card", False)),
            )
            clear_control_dir(runtime["control"])
            if load_state is not None:
                boot_action_id = "__boot_load_state__"
                existing_ids = {action.id for action in actions}
                while boot_action_id in existing_ids:
                    boot_action_id += "_"
                actions.insert(
                    0,
                    ScenarioAction(
                        raw={"type": "load_state", "path": str(load_state), "at": {"frame": 2}},
                        id=boot_action_id,
                        kind="load_state",
                        transport=None,
                        trigger={"type": "frame", "frame": 2},
                        resolved_frame=2,
                    ),
                )
            for action in actions:
                if action.kind == "input" and action.trigger.get("type") == "frame":
                    submit_scripted_input_action(runtime["control"], action)

            graphics_profile, profile_config = resolve_graphics_profile(
                getattr(args, "graphics_profile", "auto"),
                actions=actions,
            )
            extra_config = list(profile_config)
            extra_config.extend(scenario.get("boot", {}).get("config", []))
            extra_config.extend(getattr(args, "config", None) or [])
            # The selected profile owns the backend even when a scenario carries
            # stale config copied from an older harness run.
            extra_config.append(
                "Dolphin.Core.GFXBackend="
                + ("Metal" if graphics_profile == "visual" else "Null")
            )
            extra_config = collapse_config_overrides(extra_config)
            visual_keepalive_interval = boot.get("visual_keepalive_interval_frames")
            if visual_keepalive_interval is not None and graphics_profile != "visual":
                raise ValueError(
                    "boot.visual_keepalive_interval_frames requires the visual graphics profile"
                )
            visual_keepalive = prepare_visual_keepalive(
                root=root,
                control=runtime["control"],
                actions=actions,
                interval_frames=visual_keepalive_interval,
            )

            env = dict(os.environ)
            env["MELEE_DOLPHIN_CONTROL_DIR"] = str(runtime["control"])
            if offsets is not None:
                env["MELEE_DOLPHIN_OFFSETS"] = str(offsets)
            else:
                env.pop("MELEE_DOLPHIN_OFFSETS", None)
            launch_command = build_launch_command(
                dolphin=dolphin,
                iso=iso,
                user=runtime["user"],
                platform=args.platform,
                extra_config=extra_config,
            )
            launch_profile = dolphin_launch_profile(
                runner="run-scenario",
                command=launch_command,
                iso=iso,
                dolphin=dolphin,
                offsets=offsets,
                runtime=runtime,
                platform=args.platform,
                input_profile="pipe",
                load_state=load_state,
                config_overrides=extra_config,
                actions=actions,
                package_summary_guard=package_summary,
                graphics_profile=graphics_profile,
            )
            launch_profile["stage_editor_card_fixture"] = stage_editor_card_fixture
            launch_profile["visual_keepalive"] = visual_keepalive
            stdout_path = runtime["artifacts"] / "dolphin.stdout.log"
            stderr_path = runtime["artifacts"] / "dolphin.stderr.log"
            stdout_handle = stdout_path.open("wb")
            stderr_handle = stderr_path.open("wb")
            process = subprocess.Popen(
                launch_command,
                env=env,
                stdout=stdout_handle,
                stderr=stderr_handle,
            )

            stream = EventStream(runtime["control"] / "events.jsonl")
            current_frame = 0
            last_event: dict[str, Any] | None = None
            timeout_seconds = float(scenario.get("timeout_seconds", args.timeout))
            deadline = time.time() + timeout_seconds
            timed_out = False
            terminated_by_harness = False
            scenario_deadline_expired = False
            completion_observed_after_deadline = False
            termination_grace_timed_out = False
            force_killed = False
            exit_reason: str | None = None
            completion_grace_seconds = float(scenario.get("completion_grace_seconds", 2.0))
            in_flight: dict[str, ScenarioAction] = {}
            failed_actions: dict[str, dict[str, Any]] = {}
            pending_save_completions: dict[str, dict[str, Any]] = {}
            for action in actions:
                if action.kind == "input" and action.submitted:
                    in_flight[action.id] = action

            def process_events() -> None:
                nonlocal current_frame, last_event
                for event in stream.poll():
                    last_event = event
                    current_frame = max(current_frame, int(event.get("frame", 0)))
                    for action in actions:
                        if action.completed or action.resolved_frame is not None or action.submitted:
                            continue
                        if matches_event_trigger(action.trigger, event):
                            action.match_count += 1
                            if action.match_count >= int(action.trigger.get("occurrence", 1)):
                                resolved = int(event.get("frame", 0)) + int(action.trigger.get("after_frames", 0))
                                action.resolved_frame = max(current_frame + 1, resolved)
                    event_action_id = extract_event_action_id(event)
                    if event_action_id is not None:
                        matched_action = in_flight.get(event_action_id)
                        if (
                            matched_action is not None
                            and matched_action.kind == "savestate"
                            and event.get("kind") == "savestate.saved"
                            and event.get("payload", {}).get("path")
                            == str(expected_action_output_path(root, matched_action))
                        ):
                            # Dolphin acknowledges the snapshot before its
                            # asynchronous file write finishes. Retain only the
                            # matching in-flight acknowledgment, then recheck it
                            # within the existing run/grace/final-drain bounds.
                            pending_save_completions[matched_action.id] = event
                        if matched_action is not None and action_matches_failure_event(root, matched_action, event):
                            failed_actions[matched_action.id] = {
                                "action": action_summary(matched_action),
                                "event": event,
                            }
                            continue
                        if matched_action is not None and action_matches_completion_event(root, matched_action, event):
                            complete_action(matched_action, in_flight=in_flight)
                            continue
                    for action_id, action in list(in_flight.items()):
                        if action_matches_failure_event(root, action, event):
                            failed_actions[action.id] = {
                                "action": action_summary(action),
                                "event": event,
                            }
                            break
                        if action_matches_completion_event(root, action, event):
                            complete_action(action, in_flight=in_flight)
                            break
                for action_id, event in list(pending_save_completions.items()):
                    action = in_flight.get(action_id)
                    if action is None or action_id in failed_actions:
                        pending_save_completions.pop(action_id)
                    elif action_matches_completion_event(root, action, event):
                        complete_action(action, in_flight=in_flight)
                        pending_save_completions.pop(action_id)

            def wait_for_deadline_grace() -> bool:
                nonlocal exit_reason, terminated_by_harness, completion_observed_after_deadline
                if completion_grace_seconds <= 0 or not in_flight:
                    return False
                grace_deadline = time.time() + completion_grace_seconds
                while time.time() < grace_deadline:
                    process_events()
                    if failed_actions:
                        terminated_by_harness = True
                        exit_reason = "action_failed"
                        process.terminate()
                        return True
                    if process.poll() is not None:
                        exit_reason = "process_exited"
                        return True
                    if all(action.completed for action in actions):
                        completion_observed_after_deadline = True
                        if scenario.get("exit_when_complete", True):
                            terminated_by_harness = True
                            exit_reason = "completed"
                            process.terminate()
                        return True
                    time.sleep(0.02)
                process_events()
                if all(action.completed for action in actions):
                    completion_observed_after_deadline = True
                    if scenario.get("exit_when_complete", True):
                        terminated_by_harness = True
                        exit_reason = "completed"
                        process.terminate()
                    return True
                return False

            try:
                while time.time() < deadline:
                    process_events()
                    if failed_actions:
                        terminated_by_harness = True
                        exit_reason = "action_failed"
                        process.terminate()
                        break
                    if process.poll() is not None:
                        exit_reason = "process_exited"
                        break

                    for action in actions:
                        if action.armed:
                            continue
                        if action.id in in_flight:
                            continue
                        if action.kind == "input":
                            if action.completed or action.submitted or action.resolved_frame is None:
                                continue
                            submit_scripted_input_action(runtime["control"], action)
                            in_flight[action.id] = action
                            continue
                        if action.completed:
                            continue
                        if action.resolved_frame is None and native_non_input_trigger(action.trigger) is None:
                            continue
                        submit_non_input_action(root, runtime["control"], action, offsets)
                        in_flight[action.id] = action

                    if all(action.completed for action in actions):
                        if scenario.get("exit_when_complete", True):
                            terminated_by_harness = True
                            exit_reason = "completed"
                            process.terminate()
                            break
                    time.sleep(0.02)
                else:
                    process_events()
                    if process.poll() is not None:
                        exit_reason = "process_exited"
                    elif all(action.completed for action in actions):
                        scenario_deadline_expired = True
                        if scenario.get("exit_when_complete", True):
                            terminated_by_harness = True
                            exit_reason = "completed"
                            process.terminate()
                    else:
                        scenario_deadline_expired = True
                        if wait_for_deadline_grace():
                            pass
                        else:
                            timed_out = True
                            terminated_by_harness = True
                            exit_reason = "timeout"
                            process.terminate()
            finally:
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    termination_grace_timed_out = True
                    force_killed = True
                    process.kill()
                    process.wait(timeout=3)
                stdout_handle.close()
                stderr_handle.close()
                process_events()
                complete_redundant_stop_actions(actions, in_flight=in_flight)

            if timed_out and all(action.completed for action in actions):
                timed_out = False
                completion_observed_after_deadline = True
                exit_reason = "completed"

            process_report = dolphin_process_report(
                process=process,
                command=launch_command,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
                events_path=runtime["control"] / "events.jsonl",
                timed_out=timed_out,
                terminated_by_harness=terminated_by_harness,
                killed_after_timeout=timed_out and force_killed,
                scenario_deadline_expired=scenario_deadline_expired,
                completion_observed_after_deadline=completion_observed_after_deadline,
                termination_grace_timed_out=termination_grace_timed_out,
                force_killed=force_killed,
                exit_reason=exit_reason,
                last_event=last_event,
                launch_profile=launch_profile,
            )

            if failed_actions:
                emit_scenario_result(
                    runtime,
                    {
                        "status": "failed",
                        "failed_actions": list(failed_actions.values()),
                        "dolphin_process": process_report,
                    },
                )
                return 1

            if timed_out:
                pending = [action_summary(action) for action in actions if not action.completed]
                emit_scenario_result(
                    runtime,
                    {
                        "status": "timeout",
                        "pending_actions": pending,
                        "dolphin_process": process_report,
                    },
                )
                return 1

            if (
                exit_reason == "process_exited"
                and any(not action.completed for action in actions)
            ):
                pending = [action_summary(action) for action in actions if not action.completed]
                emit_scenario_result(
                    runtime,
                    {
                        "status": "dolphin_exited",
                        "pending_actions": pending,
                        "dolphin_process": process_report,
                    },
                )
                return 1

            if process.returncode not in (0, None) and not terminated_by_harness:
                emit_scenario_result(
                    runtime,
                    {
                        "status": "dolphin_crashed",
                        "dolphin_process": process_report,
                    },
                )
                return 1

            if any(not action.completed for action in actions):
                pending = [action_summary(action) for action in actions if not action.completed]
                emit_scenario_result(
                    runtime,
                    {
                        "status": "incomplete",
                        "pending_actions": pending,
                        "dolphin_process": process_report,
                    },
                )
                return 1
            assertion_reports = evaluate_scenario_assertions(
                assertions,
                events_path=runtime["control"] / "events.jsonl",
                root=root,
                iso_path=iso,
            )
            failed_assertions = [
                report for report in assertion_reports if not bool(report.get("ok"))
            ]
            if failed_assertions:
                emit_scenario_result(
                    runtime,
                    {
                        "status": "assertion_failed",
                        "assertions": assertion_reports,
                        "failed_assertions": failed_assertions,
                        "events_path": str(runtime["control"] / "events.jsonl"),
                        "dolphin_process": process_report,
                    },
                )
                return 1
            emit_scenario_result(
                runtime,
                {
                    "status": "ok",
                    "events_path": str(runtime["control"] / "events.jsonl"),
                    "artifacts_dir": str(runtime["artifacts"]),
                    "inputs_dir": str(runtime["inputs"]),
                    "actions_dir": str(runtime["actions"]),
                    "user_dir": str(runtime["user"]),
                    "assertions": assertion_reports,
                    "dolphin_process": process_report,
                },
            )
            return 0
    except RuntimeLockError as exc:
        print(str(exc), file=sys.stderr)
        return 2


def raw_pipe_path(root: Path, pad: int) -> Path:
    pad = parse_one_based_pad(pad)
    runtime = ensure_runtime(root)
    return runtime["pipes"] / PIPE_NAMES[pad - 1]


class PipeSession:
    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except FileNotFoundError as exc:
            raise RuntimeError(f"pad pipe does not exist: {path}") from exc
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                raise RuntimeError(
                    f"pad pipe has no active Dolphin reader: {path}. "
                    "Start a scenario with live pipe input before sending commands."
                ) from exc
            raise
        self.handle = os.fdopen(fd, "w")

    def send(self, command: str) -> None:
        try:
            self.handle.write(command.rstrip() + "\n")
            self.handle.flush()
        except BrokenPipeError as exc:
            raise RuntimeError(f"pad pipe reader closed while sending command: {self.path}") from exc

    def close(self) -> None:
        self.handle.close()


def build_pipe_commands(previous: dict[str, Any], target: dict[str, Any]) -> list[str]:
    commands: list[str] = []
    previous_buttons = set(previous.get("buttons", []))
    target_buttons = set(target.get("buttons", []))
    for button in sorted(target_buttons - previous_buttons):
        commands.append(f"PRESS {button}")
    for button in sorted(previous_buttons - target_buttons):
        commands.append(f"RELEASE {button}")
    if previous.get("sx") != target.get("sx") or previous.get("sy") != target.get("sy"):
        commands.append(f"SET MAIN {target.get('sx', 0.5)} {target.get('sy', 0.5)}")
    if previous.get("cx") != target.get("cx") or previous.get("cy") != target.get("cy"):
        commands.append(f"SET C {target.get('cx', 0.5)} {target.get('cy', 0.5)}")
    if previous.get("lt") != target.get("lt"):
        commands.append(f"SET L {target.get('lt', 0.0)}")
    if previous.get("rt") != target.get("rt"):
        commands.append(f"SET R {target.get('rt', 0.0)}")
    return commands


def load_macro_steps(path: Path) -> tuple[int | None, list[dict[str, Any]]]:
    payload = json.loads(path.read_text())
    if isinstance(payload, list):
        return None, payload
    if not isinstance(payload, dict):
        raise ValueError("macro file must be a JSON array or an input action object")
    raw_type = payload.get("type", "input")
    if raw_type not in {"input", "script"}:
        raise ValueError("macro object must use type 'input' or 'script'")
    steps = payload.get("steps")
    if not isinstance(steps, list):
        raise ValueError("macro object must contain a 'steps' array")
    pad = parse_one_based_pad(payload["pad"], "macro pad") if "pad" in payload else None
    return pad, steps


def validate_macro_steps(steps: list[dict[str, Any]], pad: int) -> None:
    compile_steps(steps, 0, pad - 1)


def run_macro(args: argparse.Namespace) -> int:
    root = repo_root()
    file_pad, steps = load_macro_steps(Path(args.steps_file).expanduser().resolve())
    pad = args.pad if args.pad is not None else file_pad
    if pad is None:
        raise ValueError("run-macro needs --pad or a 'pad' field in the macro file")
    pad = parse_one_based_pad(pad)
    validate_macro_steps(steps, pad)
    try:
        pipe = PipeSession(raw_pipe_path(root, pad))
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    current = neutral_state()
    try:
        for step in steps:
            if "wait" in step:
                time.sleep(float(step["wait"]) / args.fps)
                continue
            if "tap" in step:
                buttons = normalize_buttons(step["tap"])
                target = merge_state(current, {"buttons": buttons})
                for command in build_pipe_commands(current, target):
                    pipe.send(command)
                time.sleep(float(step.get("frames", 2)) / args.fps)
                current = merge_state(target, {"buttons": []})
                for command in build_pipe_commands(target, current):
                    pipe.send(command)
                continue
            payload = step.get("state") or step.get("hold")
            if payload is None:
                raise ValueError(f"Unsupported macro step: {step}")
            target = merge_state(current, payload)
            for command in build_pipe_commands(current, target):
                pipe.send(command)
            current = target
            time.sleep(float(step.get("frames", 1)) / args.fps)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        pipe.close()
    return 0


def send_pipe(args: argparse.Namespace) -> int:
    try:
        pipe = PipeSession(raw_pipe_path(repo_root(), args.pad))
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    try:
        pipe.send(args.command)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        pipe.close()
    return 0


def prepare_runtime_command(_: argparse.Namespace) -> int:
    root = repo_root()
    try:
        with RuntimeLock(runtime_root(root)):
            input_profile = getattr(_, "input_profile", "pipe")
            paths = ensure_runtime(root, input_profile=input_profile)
            clear_control_dir(paths["control"])
            print(
                json.dumps(
                    {
                        "input_profile": input_profile,
                        "user_dir": str(paths["user"]),
                        "control_dir": str(paths["control"]),
                        "inputs_dir": str(paths["inputs"]),
                        "actions_dir": str(paths["actions"]),
                        "artifacts_dir": str(paths["artifacts"]),
                        "pipes": [str(paths["pipes"] / name) for name in PIPE_NAMES],
                    },
                    indent=2,
                )
            )
            return 0
    except RuntimeLockError as exc:
        print(str(exc), file=sys.stderr)
        return 2


def validate_scenario_command(args: argparse.Namespace) -> int:
    scenario_path = Path(args.scenario).expanduser().resolve()
    try:
        scenario = json.loads(scenario_path.read_text())
        actions = validate_scenario(scenario)
        assertions = load_assertions(scenario)
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        print(f"{scenario_path}: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "status": "ok",
                "scenario": str(scenario_path),
                "action_count": len(actions),
                "assertion_count": len(assertions),
                "actions": [
                    {
                        "id": action.id,
                        "kind": action.kind,
                        "transport": action.transport,
                        "trigger": action.trigger,
                        "native_trigger": native_non_input_trigger(action.trigger)
                        if action.kind != "input"
                        else None,
                    }
                    for action in actions
                ],
                "assertions": [
                    {
                        "id": assertion.id,
                        "kind": assertion.kind,
                        "raw": assertion.raw,
                    }
                    for assertion in assertions
                ],
            },
            indent=2,
        )
    )
    return 0


def validate_scenarios_command(args: argparse.Namespace) -> int:
    root = repo_root()
    scenario_paths = (
        [Path(raw).expanduser().resolve() for raw in args.paths]
        if args.paths
        else sorted((root / "tools/scenarios").glob("*.json"))
    )

    failures: dict[str, list[str]] = {}
    for scenario_path in scenario_paths:
        try:
            scenario = json.loads(scenario_path.read_text())
            validate_scenario(scenario)
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            failures[str(scenario_path)] = [str(exc)]

    summary = {
        "checked": len(scenario_paths),
        "failed": len(failures),
        "failures": failures,
    }
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    elif failures:
        print(f"Scenario validation failed for {len(failures)} of {len(scenario_paths)} file(s):")
        for path, errors in failures.items():
            print(f"- {path}")
            for error in errors:
                print(f"  - {error}")
    else:
        print(f"Validated {len(scenario_paths)} scenario file(s).")
    return 1 if failures else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Headless Dolphin automation harness.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare-runtime", help="Create the isolated user/control runtime.")
    prepare.add_argument(
        "--input-profile",
        choices=INPUT_PROFILES,
        default="pipe",
        help="Controller profile to write into the isolated Dolphin user directory.",
    )
    prepare.set_defaults(func=prepare_runtime_command)

    validate = subparsers.add_parser(
        "validate-scenario",
        help="Parse and validate a scenario JSON without launching Dolphin.",
    )
    validate.add_argument("--scenario", required=True, help="Scenario JSON file.")
    validate.set_defaults(func=validate_scenario_command)

    validate_all = subparsers.add_parser(
        "validate-scenarios",
        help="Validate scenario JSON files without launching Dolphin.",
    )
    validate_all.add_argument(
        "paths",
        nargs="*",
        help="Scenario JSON files. Defaults to all files under ./tools/scenarios/.",
    )
    validate_all.add_argument("--json", action="store_true", help="Print a machine-readable summary.")
    validate_all.set_defaults(func=validate_scenarios_command)

    scenario = subparsers.add_parser("run-scenario", help="Launch Dolphin and execute a scenario JSON.")
    scenario.add_argument("--scenario", required=True, help="Scenario JSON file.")
    scenario.add_argument("--iso", help="Override ISO path.")
    scenario.add_argument("--dolphin", help="Override Dolphin binary path.")
    scenario.add_argument("--offsets", help="Override decomp-generated agent offsets JSON path.")
    scenario.add_argument(
        "--package-summary",
        help=(
            "Validate that this package summary matches the selected ISO and offsets "
            "sidecar before launching. Overrides boot.package_summary."
        ),
    )
    scenario.add_argument("--load-state", help="Optional savestate to boot from.")
    scenario.add_argument("--platform", choices=["headless", "macos"], default="headless")
    scenario.add_argument("--timeout", type=positive_finite_float, default=120.0)
    scenario.add_argument(
        "--graphics-profile",
        choices=GRAPHICS_PROFILES,
        default="auto",
        help=(
            "Use Null graphics for telemetry-only runs or Metal for visual evidence. "
            "Auto selects Metal whenever the scenario captures screenshots or video."
        ),
    )
    scenario.add_argument(
        "-C",
        "--config",
        action="append",
        default=[],
        help="Additional Dolphin -C config override. May be repeated.",
    )
    scenario.set_defaults(func=run_scenario)

    manual = subparsers.add_parser(
        "launch-manual",
        help="Launch Dolphin with the harness runtime for manual windowed testing.",
    )
    manual.add_argument("--iso", help="Override ISO path.")
    manual.add_argument("--dolphin", help="Override Dolphin binary path.")
    manual.add_argument("--offsets", help="Override decomp-generated agent offsets JSON path.")
    manual.add_argument(
        "--package-summary",
        help=(
            "Validate that this package summary matches the selected ISO and offsets "
            "sidecar before launching."
        ),
    )
    manual.add_argument("--load-state", help="Optional savestate queued at frame 2 after boot.")
    manual.add_argument("--platform", choices=["headless", "macos"], default="macos")
    manual.add_argument("--input-profile", choices=INPUT_PROFILES, default="keyboard")
    manual.add_argument(
        "-C",
        "--config",
        action="append",
        default=[],
        help="Additional Dolphin -C config override. May be repeated.",
    )
    manual.add_argument(
        "--detach",
        action="store_true",
        help="Return immediately after launch instead of holding the runtime lock.",
    )
    manual.add_argument(
        "--allow-uninstrumented",
        action="store_true",
        help=(
            "Allow a stock/non-agent Dolphin binary for visual-only manual testing. "
            "The receipt is marked not harness-comparable."
        ),
    )
    manual.add_argument(
        "--telemetry-timeout",
        type=non_negative_float,
        default=0.5,
        help="Seconds to wait for agent.launch.context telemetry before writing the receipt.",
    )
    manual.add_argument(
        "--kill-existing-dolphin",
        action="store_true",
        help="Terminate existing Dolphin processes before launching.",
    )
    manual.set_defaults(func=launch_manual)

    pipe = subparsers.add_parser("send-pipe", help="Send one raw command to a pad pipe.")
    pipe.add_argument("--pad", type=int, required=True)
    pipe.add_argument("--command", required=True)
    pipe.set_defaults(func=send_pipe)

    macro = subparsers.add_parser("run-macro", help="Execute a realtime macro JSON file over a pad pipe.")
    macro.add_argument("--pad", type=int, help="Pad 1-4. Optional if the macro file already includes a pad.")
    macro.add_argument("--steps-file", required=True, help="JSON list of macro steps or an input action object.")
    macro.add_argument("--fps", type=positive_finite_float, default=DEFAULT_FPS)
    macro.set_defaults(func=run_macro)

    return parser.parse_args()


def main() -> int:
    try:
        args = parse_args()
        return int(args.func(args))
    except (OSError, json.JSONDecodeError, TypeError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
