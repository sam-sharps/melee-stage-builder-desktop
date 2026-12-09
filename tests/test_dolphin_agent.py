from __future__ import annotations

import json
import io
import contextlib
import configparser
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image, ImageDraw

from tools import build_meta_stage_runtime_actions
from tools import custom_sss_layout, verify_custom_sss_visuals
from tools import dolphin_agent
from tools import meta_stage_compiler
from tools import meta_stage_templates


ROOT = Path(__file__).resolve().parents[1]
STAGE_FIXTURES = ROOT / "tests/fixtures/stages"
META_STAGE_TEST_SUITE = ROOT / "stage-editor/stages/meta_stage_test_suite"


def write_test_disc_image(
    path: Path,
    *,
    game_id: bytes = b"GALE01",
    revision: int = 2,
) -> None:
    data = bytearray(8)
    data[:6] = game_id
    data[7] = revision
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def selector_draw_rect(slot_index: int) -> custom_sss_layout.Rect:
    x, y = custom_sss_layout.tile_anchor(slot_index)
    return custom_sss_layout.Rect(x - 36.0, y - 28.0, x + 36.0, y + 20.0)


def write_fake_dolphin(root: Path, body: str) -> Path:
    path = root / "fake_dolphin.py"
    path.write_text(
        "\n".join(
            [
                "#!/usr/bin/env python3",
                "# MELEE_DOLPHIN_CONTROL_DIR",
                "# MELEE_DOLPHIN_OFFSETS",
                "# agent.launch.context",
                "# melee.dolphin.telemetry/v1",
                "# character_select.state",
                "# match.state",
                "# menu.ready",
                "# scene.changed",
                "# scene_key",
                "# stage_select.custom_metadata",
                "# stage_select.state",
                "import sys, time",
                body,
            ]
        )
        + "\n"
    )
    path.chmod(0o755)
    return path


def write_uninstrumented_dolphin(root: Path, body: str) -> Path:
    path = root / "stock_dolphin.py"
    path.write_text(
        "\n".join(
            [
                "#!/usr/bin/env python3",
                "import sys, time",
                body,
            ]
        )
        + "\n"
    )
    path.chmod(0o755)
    return path


def stage_runtime_collision_signature() -> dict[str, object]:
    return {
        "schema": "melee.collision_signature/v1",
        "algorithm": "fnv1a64-mapcoll-v1-f32be",
        "hash": "0000000000abc123",
        "vertex_count": 8,
        "line_count": 7,
        "joint_count": 2,
        "floor_start": 0,
        "floor_count": 4,
        "ceiling_start": 4,
        "ceiling_count": 1,
        "right_wall_start": 5,
        "right_wall_count": 1,
        "left_wall_start": 6,
        "left_wall_count": 1,
        "dynamic_start": 7,
        "dynamic_count": 0,
    }


META_STAGE_CAMERA_BOUNDS = {"left": -175.0, "right": 175.0, "top": 138.0, "bottom": -72.0}
META_STAGE_BLAST_ZONE = {"left": -230.0, "right": 230.0, "top": 200.0, "bottom": -120.0}


def meta_stage_build_summary() -> dict[str, object]:
    return {
        "schema": "melee.meta_stage_build/v1",
        "stage_count": 1,
        "stages": [
            {
                "id": "meta_sandbox",
                "index": 0,
                "counts": {
                    "components": 2,
                    "visuals": 2,
                    "lines": 7,
                    "motions": 1,
                    "spawns": 4,
                    "respawns": 4,
                },
                "stage": {
                    "camera_bounds": META_STAGE_CAMERA_BOUNDS,
                    "blast_zone": META_STAGE_BLAST_ZONE,
                },
            }
        ],
    }


def meta_stage_runtime_event() -> dict[str, object]:
    return {
        "kind": "meta_stage.runtime",
        "frame": 120,
        "payload": {
            "active": True,
            "selected_stage_index": 0,
            "component_count": 2,
            "visual_count": 2,
            "line_count": 7,
            "motion_count": 1,
            "spawn_count": 4,
            "respawn_count": 4,
            "package_header_valid": True,
            "package_component_count": 2,
            "package_visual_count": 2,
            "package_line_count": 7,
            "package_motion_count": 1,
            "package_metadata_readable": True,
            "stage_info_readable": True,
            "package_camera_bounds": META_STAGE_CAMERA_BOUNDS,
            "package_blast_zone": META_STAGE_BLAST_ZONE,
            "applied_camera_bounds": META_STAGE_CAMERA_BOUNDS,
            "applied_blast_zone": META_STAGE_BLAST_ZONE,
            "binding_sample_count": 2,
            "component_bindings": [
                {
                    "index": 0,
                    "readable": True,
                    "visual_binding_index": 0,
                    "collision_start": 0,
                    "collision_count": 6,
                    "motion_index": None,
                },
                {
                    "index": 1,
                    "readable": True,
                    "visual_binding_index": 1,
                    "collision_start": 6,
                    "collision_count": 1,
                    "motion_index": 0,
                },
            ],
            "visual_sample_count": 2,
            "visual_bindings": [
                {
                    "index": 0,
                    "readable": True,
                    "component_index": 0,
                    "kind": 1,
                    "asset": "generated/box",
                    "role": "main_floor",
                    "width": 171.0,
                    "height": 40.0,
                    "depth": 40.0,
                    "color_rgba": "0x5a8a4aff",
                    "flags": 0,
                },
                {
                    "index": 1,
                    "readable": True,
                    "component_index": 1,
                    "kind": 1,
                    "asset": "generated/box",
                    "role": "drop_through_platform",
                    "width": 48.0,
                    "height": 4.0,
                    "depth": 4.0,
                    "color_rgba": "0xd8b46aff",
                    "flags": 0,
                },
            ],
        },
    }


def fake_meta_stage_offsets() -> dict[str, object]:
    base = 0x80510000
    symbols = (
        build_meta_stage_runtime_actions.REQUIRED_SYMBOLS
        + build_meta_stage_runtime_actions.SSS_REQUIRED_SYMBOLS
    )
    return {
        "schema": "melee.agent.offsets/v1",
        "custom_stage_mod": True,
        "symbols": {
            symbol: {"address": base + index * 0x20000}
            for index, symbol in enumerate(symbols)
        },
    }


def sample_meta_stage_bundle() -> bytes:
    stage = meta_stage_templates.stage_from_template_id("meta_sandbox")
    compiled = meta_stage_compiler.compile_stage(stage)
    bundle = meta_stage_compiler.compile_stage_bundle(
        [
            meta_stage_compiler.MetaStageBundleEntry(
                stage_id="meta_sandbox",
                stage_name="Meta-Stage Sandbox",
                base_template="battlefield",
                source='{"type":"test"}',
                package=compiled.package,
            )
        ]
    )
    return bundle.bundle


def write_launch_package_summary(
    path: Path,
    *,
    iso: Path,
    offsets: Path,
    slot_index: int = 7,
    stage_json: Path = META_STAGE_TEST_SUITE / "13_battlefield_original.json",
) -> None:
    summary = {
        "schema": dolphin_agent.build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA,
        "output_iso": str(iso.resolve()),
        "output_offsets": str(offsets.resolve()),
        "output_iso_file": dolphin_agent.file_manifest(iso),
        "output_offsets_file": dolphin_agent.file_manifest(offsets),
        "stages": [
            {
                "slot_index": slot_index,
                "package_index": slot_index,
                "stage_json": str(stage_json),
                "custom_dat_name": f"GrCp{slot_index:02d}.dat",
                "custom_dat_path": f"/GrCp{slot_index:02d}.dat",
                "load_id": 31,
                "runtime_stage_id": 36,
                "physical_stage_id": 36,
                "runtime_target_name": "GrNBa.dat",
                "collision_signature": stage_runtime_collision_signature(),
            }
        ],
        "dol_patch": {
            "assignments": [
                {
                    "load_id_runtime_entries": False,
                }
            ]
        },
    }
    summary["build_id"] = dolphin_agent.build_stage_iso.build_summary_id(summary)
    summary["build_provenance"] = {
        "schema": dolphin_agent.build_stage_iso.BUILD_PROVENANCE_SCHEMA,
        "build_id": summary["build_id"],
        "identity_payload_sha1": summary["build_id"],
        "builder": "tests/test_dolphin_agent.py",
    }
    path.write_text(json.dumps(summary))


class ScenarioValidationTests(unittest.TestCase):
    def write_visual_archive_manifest(
        self,
        path: Path,
        *,
        external_stage_id: str = "akaneia_village",
        stage_name: str = "Village",
        stage_slug: str = "external/akaneia_village",
        slot_index: int = 11,
        load_id: int = 28,
        runtime_stage_id: int = 60,
        physical_stage_id: int | None = None,
        custom_dat_path: str = "/GrManifest.dat",
        external_kind: int = 2,
    ) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "schema": "melee.meta_stage_runtime_iso_manifest/v1",
                    "visual_archive_build": {
                        "stages": [
                            {
                                "stage_name": stage_name,
                                "stage_slug": stage_slug,
                                "slot_index": slot_index,
                                "load_id": load_id,
                                "runtime_stage_id": runtime_stage_id,
                                "physical_stage_id": (
                                    runtime_stage_id
                                    if physical_stage_id is None
                                    else physical_stage_id
                                ),
                                "custom_dat_path": custom_dat_path,
                                "external_stage_id": external_stage_id,
                                "external_kind": external_kind,
                            }
                        ]
                    },
                }
            )
            + "\n"
        )

    def test_checked_in_scenarios_validate_without_dolphin(self) -> None:
        root = Path(__file__).resolve().parents[1]
        failures: list[str] = []
        for scenario_path in sorted((root / "tools/scenarios").glob("*.json")):
            try:
                scenario = json.loads(scenario_path.read_text())
                dolphin_agent.validate_scenario(scenario)
            except Exception as exc:  # pragma: no cover - failure aggregation
                failures.append(f"{scenario_path.name}: {exc}")

        self.assertEqual([], failures)

    def test_external_stage_probes_are_manifest_targeted(self) -> None:
        expectations = {
            "external_stage_hyrule_castle_64_probe.json": (
                "hyrule_castle_64",
                "akaneia_hyrule_castle_64",
            ),
            "external_stage_village_probe.json": ("village", "akaneia_village"),
            "external_stage_peachs_castle_64_probe.json": (
                "peachs_castle_64",
                "akaneia_peachs_castle_64",
            ),
            "external_stage_metal_cavern_probe.json": (
                "metal_cavern",
                "akaneia_metal_cavern",
            ),
            "external_stage_delfino_plaza_probe.json": (
                "delfino_plaza",
                "akaneia_delfino_plaza",
            ),
            "external_stage_sector_z_probe.json": (
                "sector_z",
                "akaneia_sector_z",
            ),
            "external_stage_planet_zebes_64_probe.json": (
                "planet_zebes_64",
                "akaneia_planet_zebes_64",
            ),
            "external_stage_gamecube_probe.json": (
                "gamecube",
                "akaneia_gamecube",
            ),
        }

        for index, (filename, (target_name, external_stage_id)) in enumerate(
            expectations.items(),
            start=1,
        ):
            with self.subTest(filename=filename):
                scenario = json.loads((ROOT / "tools/scenarios" / filename).read_text())
                dolphin_agent.validate_scenario(scenario)

                self.assertEqual(
                    external_stage_id,
                    scenario["manifest_stage_targets"][target_name]["selector"][
                        "external_stage_id"
                    ],
                )
                force_action = next(
                    action
                    for action in scenario["actions"]
                    if action["id"].endswith("_force_stage_slot")
                )
                self.assertEqual(target_name, force_action["manifest_stage_select"])
                self.assertNotIn("writes", force_action)

                stage_assertions = [
                    assertion
                    for assertion in scenario["assertions"]
                    if assertion["type"] in {"match_survival", "player_state_window"}
                ]
                self.assertGreaterEqual(len(stage_assertions), 2)
                for assertion in stage_assertions:
                    self.assertEqual(target_name, assertion["manifest_stage"])
                    self.assertNotIn("custom_stage_sss_slot", assertion)
                    self.assertNotIn("custom_stage_dat_path", assertion)
                    self.assertNotIn("internal_stage_id", assertion)

                with tempfile.TemporaryDirectory() as temp_dir:
                    root = Path(temp_dir)
                    self.write_visual_archive_manifest(
                        root
                        / ".runtime/artifacts/meta_stage_decomp_main_dol.iso.manifest.json",
                        external_stage_id=external_stage_id,
                        stage_name=target_name,
                        stage_slug=f"external/{external_stage_id}",
                        slot_index=20 + index,
                        runtime_stage_id=50 + index,
                        custom_dat_path=f"/GrResolved{index}.dat",
                    )
                    resolved = dolphin_agent.resolve_scenario_manifest_stage_references(
                        scenario,
                        root=root,
                    )

                resolved_force_action = next(
                    action
                    for action in resolved["actions"]
                    if action["id"].endswith("_force_stage_slot")
                )
                self.assertEqual(
                    [
                        {
                            "symbol": "grCustomStageHarnessForceSssSlot",
                            "value": 20 + index,
                            "size": 1,
                        }
                    ],
                    resolved_force_action["writes"],
                )
                for assertion in resolved["assertions"][:2]:
                    self.assertEqual(20 + index, assertion["custom_stage_sss_slot"])
                    self.assertEqual(
                        f"/GrResolved{index}.dat",
                        assertion["custom_stage_dat_path"],
                    )
                    self.assertEqual(50 + index, assertion["internal_stage_id"])

    def test_manifest_stage_resolution_updates_guest_write_and_assertion_identity(
        self,
    ) -> None:
        scenario = {
            "manifest_stage_targets": {
                "village": {
                    "manifest": ".runtime/artifacts/current.iso.manifest.json",
                    "selector": {"external_stage_id": "akaneia_village"},
                }
            },
            "actions": [
                {
                    "id": "village_force_stage_slot",
                    "type": "guest_write",
                    "at": {"frame": 30},
                    "manifest_stage_select": "village",
                },
                {
                    "id": "village_hover_stage_slot",
                    "type": "guest_write",
                    "at": {"frame": 20},
                    "manifest_stage_cursor_snap": "village",
                },
                {
                    "id": "village_press_start",
                    "type": "script",
                    "manifest_stage": "village",
                    "pad": 1,
                    "at": {
                        "kind": "match.state",
                        "where": {
                            "scene_key": "vs_match",
                            "stage_identity_latched": True,
                        },
                    },
                    "entries": [
                        {"frame": 0, "buttons": ["START"]},
                        {"frame": 8, "buttons": []},
                    ],
                }
            ],
            "assertions": [
                {
                    "id": "village_survives",
                    "type": "match_survival",
                    "manifest_stage": "village",
                    "scene_key": "vs_match",
                    "min_match_rows": 10,
                },
                {
                    "id": "village_grounded",
                    "type": "player_state_window",
                    "manifest_stage": "village",
                    "port": 1,
                    "min_rows": 1,
                    "frame_window": 30,
                },
            ],
        }

        dolphin_agent.validate_scenario(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.write_visual_archive_manifest(
                root / ".runtime/artifacts/current.iso.manifest.json",
                slot_index=19,
                load_id=28,
                runtime_stage_id=60,
                custom_dat_path="/GrAcCurrent.dat",
            )

            resolved = dolphin_agent.resolve_scenario_manifest_stage_references(
                scenario,
                root=root,
            )

        actions = dolphin_agent.validate_scenario(resolved)
        assertions = dolphin_agent.load_assertions(resolved)

        self.assertEqual(
            [
                {
                    "symbol": "grCustomStageHarnessForceSssSlot",
                    "value": 19,
                    "size": 1,
                }
            ],
            actions[0].raw["writes"],
        )
        self.assertEqual(
            [
                {
                    "symbol": "grCustomStageSssCursorSnapRequest",
                    "value": 20,
                    "size": 1,
                }
            ],
            actions[1].raw["writes"],
        )
        self.assertNotIn("manifest_stage", actions[2].raw)
        self.assertEqual(
            {
                "scene_key": "vs_match",
                "stage_identity_latched": True,
                "custom_stage_sss_slot": 19,
                "custom_stage_dat_path": "/GrAcCurrent.dat",
                "stage_select_load_id": 28,
                "internal_stage_id": 60,
            },
            actions[2].raw["at"]["where"],
        )
        for assertion in assertions:
            self.assertNotIn("manifest_stage", assertion.raw)
            self.assertEqual(19, assertion.raw["custom_stage_sss_slot"])
            self.assertEqual("/GrAcCurrent.dat", assertion.raw["custom_stage_dat_path"])
            self.assertEqual(28, assertion.raw["stage_select_load_id"])
            self.assertEqual(60, assertion.raw["internal_stage_id"])

    def test_meta_stage_manifest_identity_omits_native_host_stage_key(self) -> None:
        self.assertIsNone(
            dolphin_agent.package_stage_key(
                {
                    "runtime_stage_id": 71,
                    "runtime_target_name": "GrSt.dat",
                    "custom_dat_path": "/GrCp01.dat",
                }
            )
        )
        self.assertEqual(
            "yoshis_story",
            dolphin_agent.package_stage_key(
                {
                    "runtime_stage_id": 10,
                    "runtime_target_name": "GrSt.dat",
                    "custom_dat_path": "/GrNative.dat",
                }
            ),
        )

    def test_manifest_stage_resolution_includes_original_tournament_stages(
        self,
    ) -> None:
        scenario = {
            "manifest_stage_targets": {
                "battlefield": {
                    "manifest": "current.iso.manifest.json",
                    "selector": {
                        "name": "Battlefield",
                        "slot_index": 0,
                        "load_id": 31,
                        "physical_stage_id": 36,
                    },
                }
            },
            "actions": [
                {
                    "id": "select_battlefield",
                    "type": "guest_write",
                    "at": {"frame": 30},
                    "manifest_stage_select": "battlefield",
                }
            ],
            "assertions": [
                {
                    "id": "battlefield_survives",
                    "type": "match_survival",
                    "manifest_stage": "battlefield",
                    "scene_key": "vs_match",
                    "min_match_rows": 10,
                }
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest_path = root / "current.iso.manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "visual_archive_build": {
                            "stages": [
                                {
                                    "stage_name": "Custom Battlefield",
                                    "slot_index": 1,
                                    "load_id": 31,
                                    "runtime_stage_id": 71,
                                    "physical_stage_id": 36,
                                    "custom_dat_path": "/GrCp01.dat",
                                }
                            ],
                            "dol_patch": {
                                "original_tournament_stages": [
                                    {
                                        "name": "Battlefield",
                                        "slot_index": 0,
                                        "load_id": 31,
                                        "physical_stage_id": 36,
                                    }
                                ]
                            },
                        }
                    }
                )
                + "\n"
            )

            resolved = dolphin_agent.resolve_scenario_manifest_stage_references(
                scenario,
                root=root,
            )

        actions = dolphin_agent.validate_scenario(resolved)
        assertions = dolphin_agent.load_assertions(resolved)
        self.assertEqual(
            [
                {"symbol": "mnStageSel_804D6CAE", "value": 0, "size": 1},
                {"symbol": "mnStageSel_804D6CAF", "value": 2, "size": 1},
            ],
            actions[0].raw["writes"],
        )
        self.assertEqual(0, assertions[0].raw["custom_stage_sss_slot"])
        self.assertEqual(31, assertions[0].raw["stage_select_load_id"])
        self.assertEqual(36, assertions[0].raw["internal_stage_id"])
        self.assertEqual("battlefield", assertions[0].raw["stage_key"])
        self.assertNotIn("custom_stage_dat_path", assertions[0].raw)

    def test_manifest_stage_resolution_rejects_stale_inline_identity(self) -> None:
        scenario = {
            "manifest_stage_targets": {
                "peach": {
                    "manifest": "current.iso.manifest.json",
                    "selector": {"external_stage_id": "akaneia_peachs_castle_64"},
                }
            },
            "actions": [],
            "assertions": [
                {
                    "id": "peach_survives",
                    "type": "match_survival",
                    "manifest_stage": "peach",
                    "custom_stage_sss_slot": 2,
                    "min_match_rows": 10,
                }
            ],
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.write_visual_archive_manifest(
                root / "current.iso.manifest.json",
                external_stage_id="akaneia_peachs_castle_64",
                stage_name="Peach's Castle 64",
                stage_slug="external/akaneia_peachs_castle_64",
                slot_index=7,
                runtime_stage_id=28,
                custom_dat_path="/GrOPcCurrent.dat",
            )

            with self.assertRaisesRegex(ValueError, "conflicts with manifest_stage"):
                dolphin_agent.resolve_scenario_manifest_stage_references(
                    scenario,
                    root=root,
                )

    def test_moving_platform_product_scenario_uses_current_visible_slot(self) -> None:
        scenario_path = (
            ROOT / "tools/scenarios/meta_stage_sandbox_moving_platform_carry_probe.json"
        )
        scenario = json.loads(scenario_path.read_text())

        actions = dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)

        self.assertEqual("meta_stage_bundle", actions[0].kind)
        self.assertEqual(0, actions[0].raw["stage_index"])
        self.assertTrue(actions[0].raw["populate_sss"])
        self.assertEqual(0, actions[0].raw["sss_start_slot"])
        self.assertEqual("character_select.state", actions[0].trigger["kind"])
        self.assertEqual(1, actions[0].trigger["after_frames"])
        self.assertEqual("input", actions[1].kind)
        self.assertEqual("frame", actions[1].trigger["type"])
        self.assertEqual("input", actions[2].kind)
        self.assertEqual("character_select.state", actions[2].trigger["kind"])
        self.assertIn("Cold-boot", scenario["description"])
        self.assertIn(
            "must not use an SSS savestate fixture",
            scenario["description"],
        )
        self.assertFalse(
            any(action.trigger.get("kind") == "savestate.loaded" for action in actions)
        )
        force_action = next(
            action
            for action in actions
            if action.id == "force_meta_sandbox_from_populated_sss_slot"
        )
        self.assertEqual("guest_write", force_action.kind)
        self.assertEqual("training_sss", force_action.trigger["where"]["menu_key"])
        self.assertEqual(0, force_action.trigger["where"]["lockout"])
        self.assertEqual(
            "grCustomStageHarnessForceSssSlot",
            force_action.raw["writes"][0]["symbol"],
        )
        self.assertEqual(0, force_action.raw["writes"][0]["value"])
        self.assertEqual("meta_stage_sss_selection", assertions[0].kind)
        self.assertEqual(0, assertions[0].raw["selected_slot"])
        self.assertEqual(0, assertions[0].raw["expected_meta_stage_index"])
        visual_assertion = next(
            assertion
            for assertion in assertions
            if assertion.id == "meta_stage_sandbox_custom_sss_visual"
        )
        self.assertEqual("custom_sss_visual", visual_assertion.kind)
        self.assertEqual(0, visual_assertion.raw["selected_slot"])
        self.assertEqual(
            "./.runtime/artifacts/meta-stages/meta_stage_build.summary.json",
            visual_assertion.raw["package_summary"],
        )
        self.assertFalse(visual_assertion.raw["require_telemetry"])
        self.assertTrue(visual_assertion.raw["require_metadata_telemetry"])
        self.assertTrue(visual_assertion.raw["require_selected_name"])
        runtime_assertion = next(
            assertion
            for assertion in assertions
            if assertion.id == "meta_stage_sandbox_runtime_from_sss_selection"
        )
        self.assertEqual("meta_stage_runtime", runtime_assertion.kind)
        self.assertEqual("meta_sandbox", runtime_assertion.raw["stage_id"])
        self.assertEqual(0, runtime_assertion.raw["stage_index"])
        self.assertTrue(runtime_assertion.raw["require_motion_binding"])
        self.assertEqual(2, runtime_assertion.raw["min_binding_sample_count"])
        teleport_action = next(
            action
            for action in actions
            if action.id == "teleport_p1_to_live_meta_stage_platform"
        )
        self.assertEqual("fighter_teleport", teleport_action.kind)
        self.assertEqual("meta_stage.platform", teleport_action.trigger["kind"])
        self.assertEqual(0, teleport_action.raw["platform_motion_index"])
        motion_assertion = next(
            assertion
            for assertion in assertions
            if assertion.id == "meta_stage_sandbox_platform_carries_player"
        )
        self.assertEqual("meta_stage_platform_motion", motion_assertion.kind)
        self.assertEqual(0, motion_assertion.raw["selected_stage_index"])
        self.assertEqual(0, motion_assertion.raw["motion_index"])
        self.assertEqual(
            "meta_sandbox/moving_platform",
            motion_assertion.raw["component_id"],
        )
        self.assertTrue(motion_assertion.raw["require_player_contact"])
        screenshot_actions = [
            action
            for action in actions
            if action.kind == "screenshot"
            and action.id.startswith("meta_stage_platform_contact_frame_")
        ]
        self.assertEqual(3, len(screenshot_actions))
        self.assertTrue(any(action.kind == "video_start" for action in actions))
        self.assertTrue(any(action.kind == "video_stop" for action in actions))

    def test_meta_stage_sss_selection_assertion_report_checks_metadata_and_selected_slot(self) -> None:
        assertion = dolphin_agent.ScenarioAssertion(
            raw={
                "id": "meta_stage_sandbox_sss_selection",
                "type": "meta_stage_sss_selection",
                "menu_key": "training_sss",
                "selected_slot": 0,
                "expected_meta_stage_index": 0,
                "visible_count": 7,
            },
            id="meta_stage_sandbox_sss_selection",
            kind="meta_stage_sss_selection",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            events = [
                {
                    "kind": "stage_select.custom_metadata",
                    "frame": 10,
                    "payload": {
                        "menu_key": "training_sss",
                        "visible_slot_count": 7,
                        "slots": [
                            {"slot_index": 0, "meta_stage_index": 0},
                        ],
                    },
                },
                {
                    "kind": "stage_select.state",
                    "frame": 24,
                    "payload": {
                        "menu_key": "training_sss",
                        "slot_index": 0,
                        "confirm": 2,
                        "start": 0,
                        "selection_state": "stage_hover",
                        "custom_stage_selected_sss_slot": 0,
                    },
                },
            ]
            events_path.write_text("\n".join(json.dumps(event) for event in events) + "\n")

            report = dolphin_agent.meta_stage_sss_selection_assertion_report(
                assertion,
                events_path=events_path,
            )

        self.assertTrue(report["ok"])
        self.assertEqual(1, len(report["metadata_matches"]))
        self.assertEqual(1, len(report["stage_select_matches"]))

    def test_unknown_top_level_scenario_fields_are_rejected(self) -> None:
        scenario = {"timeout_second": 12, "actions": []}

        with self.assertRaisesRegex(ValueError, "unsupported top-level field\\(s\\)"):
            dolphin_agent.validate_scenario(scenario)

    def test_description_must_be_non_empty_string(self) -> None:
        scenario = {"description": "", "actions": []}

        with self.assertRaisesRegex(ValueError, "description must be a non-empty string"):
            dolphin_agent.validate_scenario(scenario)

    def test_calibration_sources_must_be_list_of_strings(self) -> None:
        for sources in ("preview_stage.py", ["valid", ""]):
            with self.subTest(sources=sources):
                scenario = {"calibration_sources": sources, "actions": []}

                with self.assertRaisesRegex(ValueError, "calibration_sources"):
                    dolphin_agent.validate_scenario(scenario)

    def test_duplicate_action_ids_are_rejected(self) -> None:
        scenario = {
            "actions": [
                {"id": "duplicate", "type": "stop", "at": {"frame": 1}},
                {"id": "duplicate", "type": "stop", "at": {"frame": 2}},
            ]
        }

        with self.assertRaisesRegex(ValueError, "Duplicate action id"):
            dolphin_agent.validate_scenario(scenario)

    def test_explicit_action_ids_must_be_safe_strings(self) -> None:
        bad_ids = [None, "", ["bad"], "bad/id", "bad\nid"]
        for bad_id in bad_ids:
            with self.subTest(action_id=bad_id):
                scenario = {"actions": [{"id": bad_id, "type": "stop", "at": {"frame": 1}}]}

                with self.assertRaisesRegex(ValueError, "scenario action 1 id"):
                    dolphin_agent.validate_scenario(scenario)

    def test_top_level_timeout_seconds_must_be_positive_number(self) -> None:
        for timeout in ("30", True, 0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=timeout):
                scenario = {"timeout_seconds": timeout, "actions": []}

                with self.assertRaisesRegex(ValueError, "timeout_seconds"):
                    dolphin_agent.validate_scenario(scenario)

    def test_top_level_completion_grace_seconds_must_be_non_negative_number(self) -> None:
        for grace in ("2", True, -1, float("inf"), float("nan")):
            with self.subTest(grace=grace):
                scenario = {"completion_grace_seconds": grace, "actions": []}

                with self.assertRaisesRegex(ValueError, "completion_grace_seconds"):
                    dolphin_agent.validate_scenario(scenario)

    def test_top_level_exit_when_complete_must_be_boolean(self) -> None:
        scenario = {"exit_when_complete": "false", "actions": []}

        with self.assertRaisesRegex(ValueError, "exit_when_complete must be a boolean"):
            dolphin_agent.validate_scenario(scenario)

    def test_lra_start_exit_probe_preserves_vs_pause_combo(self) -> None:
        scenario_path = ROOT / "tools/scenarios/lra_start_exits_vs_match_probe.json"
        scenario = json.loads(scenario_path.read_text())
        actions = dolphin_agent.validate_scenario(scenario)
        by_id = {action.id: action for action in actions}

        self.assertEqual(
            [
                "select_vs_css_p1_fox",
                "select_vs_css_p2_falco",
                "lra_probe_force_vs_stage_select",
                "lra_probe_stage_select_submit",
                "lra_probe_pause_match",
                "lra_probe_press_lra_start",
                "lra_probe_stop_on_returned_vs_css",
            ],
            [action.id for action in actions],
        )
        css_start = by_id["lra_probe_force_vs_stage_select"].raw
        self.assertEqual("script", css_start["type"])
        self.assertEqual("character_select.state", css_start["at"]["kind"])
        self.assertEqual(
            {"menu_key": "vs_css", "ready": True, "start_actionable": True},
            css_start["at"]["where"],
        )
        submit_where = by_id["lra_probe_stage_select_submit"].raw["at"]["where"]
        self.assertEqual("vs_sss", submit_where["menu_key"])
        self.assertEqual(0, submit_where["slot_index"])
        self.assertEqual("/GrCp00.dat", submit_where["custom_stage_dat_path"])

        pause_entries = by_id["lra_probe_pause_match"].raw["entries"]
        self.assertEqual(["START"], pause_entries[0]["buttons"])
        combo_entries = by_id["lra_probe_press_lra_start"].raw["entries"]
        self.assertEqual({"L", "R", "A"}, set(combo_entries[0]["buttons"]))
        self.assertEqual({"L", "R", "A", "START"}, set(combo_entries[1]["buttons"]))
        self.assertEqual(
            {
                "type": "ready",
                "menu_key": "vs_css",
                "after_frames": 45,
                "occurrence": 2,
            },
            dolphin_agent.native_non_input_trigger(
                by_id["lra_probe_stop_on_returned_vs_css"].trigger
            ),
        )

    def test_moving_platform_runtime_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "motion_contract",
                    "type": "moving_platform_runtime",
                    "stage_key": "dream_land",
                    "internal_stage_id": 28,
                    "custom_stage_sss_slot": 7,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "motion_index": 1,
                    "min_rows": 8,
                    "min_span": 60,
                    "min_y_span": 25,
                    "min_path_points": 4,
                    "require_player_contact": True,
                    "require_bidirectional_axis": "either",
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("motion_contract", assertions[0].id)

    def test_meta_stage_runtime_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "meta_runtime_contract",
                    "type": "meta_stage_runtime",
                    "build_summary": "./.runtime/artifacts/meta-stages/meta_stage_build.summary.json",
                    "stage_index": 0,
                    "stage_id": "meta_sandbox",
                    "min_rows": 1,
                    "require_package_header_valid": True,
                    "require_binding_sample": True,
                    "min_binding_sample_count": 2,
                    "min_visual_sample_count": 2,
                    "require_motion_binding": True,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("meta_runtime_contract", assertions[0].id)

    def test_stage_runtime_collision_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "collision_contract",
                    "type": "stage_runtime_collision",
                    "custom_stage_sss_slot": 7,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "require_stage_identity_latched": True,
                    "require_signature_stable": True,
                    "min_rows": 2,
                    "min_floor_count": 4,
                    "min_ceiling_count": 1,
                    "min_left_wall_count": 1,
                    "min_right_wall_count": 1,
                    "expected_signature": {
                        "schema": "melee.collision_signature/v1",
                        "algorithm": "fnv1a64-mapcoll-v1-f32be",
                        "hash": "0000000000abc123",
                    },
                }
            ],
            "actions": [],
        }

        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("collision_contract", assertions[0].id)

    def test_stage_runtime_collision_assertion_requires_expected_source(self) -> None:
        scenarios = [
            {"assertions": [{"type": "stage_runtime_collision"}], "actions": []},
            {
                "assertions": [
                    {
                        "type": "stage_runtime_collision",
                        "package_summary": "package.json",
                        "expected_signature": {"hash": "0000000000abc123"},
                    }
                ],
                "actions": [],
            },
        ]
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    dolphin_agent.validate_scenario(scenario)

    def test_custom_sss_visual_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss_visual",
                    "type": "custom_sss_visual",
                    "screenshot": "./.runtime/artifacts/custom_sss_stage_select_stable.png",
                    "visible_count": 6,
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "allow_hidden_slots": True,
                    "require_cursor_alignment": True,
                    "require_menu_metadata": True,
                    "require_icon_style": True,
                    "require_selected_name": True,
                    "require_thumbnail_exact": True,
                    "color_distance_threshold": 96.0,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("sss_visual", assertions[0].id)

    def test_custom_sss_visual_assertion_accepts_package_summary(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "custom_sss_visual",
                    "screenshot": "./.runtime/artifacts/custom_sss_stage_select_stable.png",
                    "package_summary": "./.runtime/artifacts/stage_builder_package_6_stage_select.summary.json",
                    "visible_count": 6,
                    "selected_slot": 0,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)

    def test_custom_sss_visual_assertion_accepts_metadata_telemetry_requirement(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "custom_sss_visual",
                    "screenshot": "./.runtime/artifacts/custom_sss_stage_select_stable.png",
                    "package_summary": "./.runtime/artifacts/stage_builder_package_6_stage_select.summary.json",
                    "selected_slot": 0,
                    "require_metadata_telemetry": True,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)

    def test_stage_landing_visual_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "landing",
                    "type": "stage_landing_visual",
                    "probe_port": 1,
                    "targets": [
                        {
                            "name": "01_platform",
                            "screenshot": "./.runtime/artifacts/platform.png",
                            "x": 0.0,
                            "surface_y": 34.0,
                            "expected_floor": 2,
                            "expected_material": 4,
                            "expected_custom_traction": 1.5,
                            "block_type": "platform",
                            "manifest_line_ids": [2],
                            "expect_grounded": True,
                            "x_tolerance": 18.0,
                        }
                    ],
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("landing", assertions[0].id)

    def test_external_stage_visual_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "external_visual",
                    "type": "external_stage_visual",
                    "scene_key": "vs_match",
                    "min_rows": 2,
                    "min_total_visible_pobj_count": 28,
                    "required_maps": [
                        {"map_id": 0, "min_visible_pobj_count": 0},
                        {"map_id": 3, "min_visible_pobj_count": 4},
                    ],
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("external_visual", assertions[0].id)

    def test_match_survival_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "probe_survival",
                    "type": "match_survival",
                    "scene_key": "training_match",
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "custom_stage_sss_slot": 5,
                    "require_stage_identity_latched": True,
                    "min_match_rows": 120,
                    "min_player_rows": 8,
                    "min_stage_sfx_call_count": 1,
                    "expected_last_stage_sfx_id": 0,
                    "min_bridged_stage_sfx_count": 1,
                    "min_actor_proc_call_count": 1,
                    "min_actor_sanitize_count": 1,
                    "min_actor_quarantine_count": 1,
                    "expected_actor_binding_miss_count": 0,
                    "expected_last_sanitized_map_id": 3,
                    "expected_last_quarantined_map_id": 3,
                    "required_quarantined_map_ids": [3, 35],
                    "required_player_ports": [1],
                    "max_abs_position": 10000.0,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("probe_survival", assertions[0].id)

    def test_match_survival_assertion_accepts_package_summary(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "match_survival",
                    "package_summary": "./.runtime/artifacts/stage_builder_package_6_stage_select.summary.json",
                    "custom_stage_sss_slot": 4,
                    "min_match_rows": 60,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)

    def test_stage_select_navigation_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "slot_7_navigation",
                    "type": "stage_select_navigation",
                    "expected_path": [0, 1, 3, 5, 7],
                    "exact_path": True,
                    "visible_count": 8,
                    "visible_slots": [0, 1, 2, 3, 4, 5, 6, 7],
                    "selected_slot": 7,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "require_normal_hover": True,
                    "require_stage_identity_latched": True,
                    "min_match_rows": 60,
                    "min_player_rows": 1,
                    "required_player_ports": [1],
                    "menu_key": "training_sss",
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("slot_7_navigation", assertions[0].id)

    def test_stage_select_navigation_assertion_accepts_package_summary_defaults(
        self,
    ) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "stage_select_navigation",
                    "package_summary": "./.runtime/artifacts/stage_builder_package_8.summary.json",
                    "selected_slot": 7,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)

    def test_stage_select_navigation_assertion_accepts_sparse_visible_slots(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "stage_select_navigation",
                    "expected_path": [0, 8],
                    "exact_path": True,
                    "visible_count": 2,
                    "visible_slots": [0, 8],
                    "selected_slot": 8,
                    "custom_stage_dat_path": "/GrCp08.dat",
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)

    def test_stage_select_navigation_assertion_rejects_bad_fields(self) -> None:
        base = {"type": "stage_select_navigation", "expected_path": [0, 4]}
        bad_cases = [
            ("expected_path", []),
            ("expected_path", [0, 0]),
            ("expected_path", ["0"]),
            ("visible_slots", []),
            ("visible_slots", [0, 0]),
            ("visible_count", 0),
            ("selected_slot", -1),
            ("exact_path", "true"),
            ("require_stage_identity_latched", "true"),
            ("require_normal_hover", "true"),
            ("required_player_ports", []),
            ("required_player_ports", [0]),
            ("min_match_rows", 0),
            ("min_player_rows", -1),
            ("custom_stage_dat_path", ""),
            ("package_summary", ""),
        ]
        for key, value in bad_cases:
            with self.subTest(key=key, value=value):
                assertion = dict(base)
                assertion[key] = value
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(scenario)

    def test_stage_select_navigation_assertion_rejects_conflicting_aliases(self) -> None:
        alias_pairs = [
            ("custom_stage_dat_path", "/GrCp04.dat", "dat_path", "/GrCp04.dat"),
            ("stage_select_load_id", 31, "expected_stage_select_load_id", 31),
            ("internal_stage_id", 36, "expected_internal_stage_id", 36),
            ("stage_key", "battlefield", "expected_stage_key", "battlefield"),
        ]
        for first_key, first_value, second_key, second_value in alias_pairs:
            with self.subTest(first_key=first_key, second_key=second_key):
                scenario = {
                    "assertions": [
                        {
                            "type": "stage_select_navigation",
                            "expected_path": [0, 4],
                            first_key: first_value,
                            second_key: second_value,
                        }
                    ],
                    "actions": [],
                }

                with self.assertRaisesRegex(ValueError, "only one"):
                    dolphin_agent.validate_scenario(scenario)

    def test_stage_select_navigation_assertion_rejects_visible_count_mismatch(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "stage_select_navigation",
                    "expected_path": [0, 8],
                    "visible_count": 3,
                    "visible_slots": [0, 8],
                }
            ],
            "actions": [],
        }

        with self.assertRaisesRegex(ValueError, "visible_count"):
            dolphin_agent.validate_scenario(scenario)

    def test_match_survival_assertion_rejects_bad_fields(self) -> None:
        base = {"type": "match_survival", "min_match_rows": 1}
        bad_cases = [
            ("min_match_rows", 0),
            ("min_match_rows", "1"),
            ("required_player_ports", []),
            ("required_player_ports", [0]),
            ("required_player_ports", [5]),
            ("required_player_ports", [True]),
            ("required_quarantined_map_ids", []),
            ("required_quarantined_map_ids", [64]),
            ("expected_actor_binding_miss_count", -1),
            ("require_stage_identity_latched", "true"),
            ("max_abs_position", -1.0),
            ("custom_stage_dat_path", ""),
            ("package_summary", ""),
        ]
        for key, value in bad_cases:
            with self.subTest(key=key, value=value):
                assertion = dict(base)
                assertion[key] = value
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(scenario)

    def test_meta_stage_platform_motion_assertion_accepts_player_contact_fields(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "meta_stage_platform_carry",
                    "type": "meta_stage_platform_motion",
                    "selected_stage_index": 0,
                    "motion_index": 0,
                    "component_id": "meta_sandbox/moving_platform",
                    "min_rows": 4,
                    "required_x_span": 20.0,
                    "require_visual_alignment": True,
                    "visual_alignment_tolerance": 0.25,
                    "expected_wrapper_map_id": 6,
                    "expected_wrapper_child_index": 4,
                    "require_player_contact": True,
                    "player_port": 1,
                    "min_player_contact_rows": 2,
                    "min_player_contact_span_frames": 30,
                    "required_player_x_span": 12.0,
                    "player_contact_frame_tolerance": 45,
                    "player_min_delta": 0.05,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)

    def test_meta_stage_platform_motion_assertion_rejects_bad_player_contact_fields(self) -> None:
        base = {"type": "meta_stage_platform_motion", "require_player_contact": True}
        bad_cases = [
            ("require_player_contact", "true"),
            ("require_visual_alignment", "true"),
            ("visual_alignment_tolerance", -0.1),
            ("expected_wrapper_map_id", -1),
            ("expected_wrapper_child_index", -1),
            ("player_port", 0),
            ("player_port", 5),
            ("min_player_contact_rows", 0),
            ("min_player_contact_span_frames", -1),
            ("required_player_x_span", -1.0),
            ("player_contact_frame_tolerance", -1),
            ("player_min_delta", -0.1),
        ]
        for key, value in bad_cases:
            with self.subTest(key=key, value=value):
                assertion = dict(base)
                assertion[key] = value
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(scenario)

    def test_player_state_window_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "player_contact",
                    "type": "player_state_window",
                    "scene_key": "training_match",
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "custom_stage_sss_slot": 5,
                    "package_summary": "summary.json",
                    "require_floor_clone": True,
                    "require_stage_identity_latched": True,
                    "require_match_identity_stable": True,
                    "port": 1,
                    "min_rows": 1,
                    "min_consecutive_rows": 2,
                    "min_matched_span_frames": 1,
                    "max_frame_gap": 2,
                    "frame_window": 120,
                    "x": 10.0,
                    "y": 20.0,
                    "tolerance": 0.5,
                    "ground_or_air_key": "ground",
                    "floor_index": 2,
                    "floor_component_index": 3,
                    "floor_material": 4,
                    "min_abs_floor_normal_x": 0.1,
                    "max_speed": 1.0,
                    "min_damage_percent": 10.0,
                    "max_damage_percent": 20.0,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("player_contact", assertions[0].id)

    def test_player_state_trigger_accepts_floor_component_identity(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "component_contact",
                    "type": "screenshot",
                    "path": ".runtime/artifacts/component-contact.png",
                    "at": {
                        "kind": "player.state",
                        "where": {
                            "port": 1,
                            "ground_or_air_key": "ground",
                            "floor_index": 6,
                            "floor_component_index": 3,
                        },
                    },
                }
            ]
        }

        dolphin_agent.validate_scenario(scenario)

    def test_player_state_window_assertion_rejects_bad_fields(self) -> None:
        base = {"type": "player_state_window", "port": 1}
        bad_cases = [
            ("port", 0),
            ("port", 5),
            ("port", True),
            ("min_rows", 0),
            ("min_abs_floor_normal_x", -0.1),
            ("min_consecutive_rows", 0),
            ("min_matched_span_frames", -1),
            ("max_frame_gap", 0),
            ("frame_window", 0),
            ("start_after_match_frames", -1),
            ("end_frame", -1),
            ("tolerance", -1.0),
            ("max_speed", -1.0),
            ("min_damage_percent", -1.0),
            ("x_tolerance", "3"),
            ("ground_or_air_key", ""),
            ("custom_stage_dat_path", ""),
            ("require_stage_identity_latched", "true"),
            ("require_match_identity_stable", "true"),
            ("require_floor_clone", "true"),
            ("package_summary", ""),
        ]
        for key, value in bad_cases:
            with self.subTest(key=key, value=value):
                assertion = dict(base)
                assertion[key] = value
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(scenario)

        with self.assertRaisesRegex(ValueError, "end_frame"):
            dolphin_agent.validate_scenario(
                {
                    "assertions": [
                        {
                            "type": "player_state_window",
                            "start_frame": 10,
                            "end_frame": 9,
                        }
                    ],
                    "actions": [],
                }
            )

    def test_player_state_window_assertion_accepts_floor_index_any(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "player_contact",
                    "type": "player_state_window",
                    "port": 1,
                    "min_rows": 1,
                    "floor_index_any": [0, 1, 2],
                    "ground_or_air_key": "ground",
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("player_contact", assertions[0].id)

    def test_player_state_window_assertion_accepts_airborne_floor_index(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "player_air",
                    "type": "player_state_window",
                    "port": 1,
                    "min_rows": 1,
                    "floor_index": -1,
                    "floor_index_any": [-1, 0],
                    "ground_or_air_key": "air",
                }
            ],
            "actions": [],
        }

        with self.assertRaisesRegex(ValueError, "must not define both"):
            dolphin_agent.validate_scenario(scenario)

        scenario["assertions"][0].pop("floor_index_any")
        dolphin_agent.validate_scenario(scenario)

        scenario["assertions"][0]["floor_index"] = -2
        with self.assertRaisesRegex(ValueError, "must be -1 or greater"):
            dolphin_agent.validate_scenario(scenario)

        scenario["assertions"][0].pop("floor_index")
        scenario["assertions"][0]["floor_index_any"] = [-1, 0]
        dolphin_agent.validate_scenario(scenario)

        scenario["assertions"][0]["floor_index_any"] = [-2]
        with self.assertRaisesRegex(ValueError, "must be >= -1"):
            dolphin_agent.validate_scenario(scenario)

    def test_player_state_window_assertion_rejects_floor_index_conflict(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "player_contact",
                    "type": "player_state_window",
                    "floor_index": 1,
                    "floor_index_any": [0, 1, 2],
                }
            ],
            "actions": [],
        }

        with self.assertRaisesRegex(
            ValueError,
            "must not define both floor_index and floor_index_any",
        ):
            dolphin_agent.validate_scenario(scenario)

    def test_spawn_positions_assertion_is_valid(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "spawn_contract",
                    "type": "spawn_positions",
                    "scene_key": "training_match",
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "custom_stage_sss_slot": 5,
                    "require_stage_identity_latched": True,
                    "expected_positions": [
                        {"port": 1, "x": -30.0, "y": 10.0},
                        {"port": 2, "x": -10.0, "y": 10.0},
                    ],
                    "ports": [1, 2],
                    "frame_window": 120,
                    "tolerance": 4.0,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)
        assertions = dolphin_agent.load_assertions(scenario)
        self.assertEqual("spawn_contract", assertions[0].id)

    def test_spawn_positions_assertion_rejects_bad_fields(self) -> None:
        base = {
            "type": "spawn_positions",
            "expected_positions": [{"port": 1, "x": 0.0, "y": 0.0}],
        }
        bad_cases = [
            ("expected_positions", []),
            ("expected_positions", [{"port": 0, "x": 0.0, "y": 0.0}]),
            ("expected_positions", [{"port": 1, "x": "0", "y": 0.0}]),
            ("expected_positions", [{"port": 1, "x": 0.0, "y": 0.0, "z": 0.0}]),
            ("ports", []),
            ("ports", [True]),
            ("ports", [1, 1]),
            ("frame_window", 0),
            ("start_after_match_frames", -1),
            ("tolerance", -1.0),
            ("x_tolerance", "3"),
            ("require_stage_identity_latched", "true"),
            ("custom_stage_dat_path", ""),
        ]
        for key, value in bad_cases:
            with self.subTest(key=key, value=value):
                assertion = dict(base)
                assertion[key] = value
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(scenario)

    def test_spawn_positions_assertion_requires_one_expected_source(self) -> None:
        for assertion in (
            {"type": "spawn_positions"},
            {
                "type": "spawn_positions",
                "expected_positions": [{"port": 1, "x": 0.0, "y": 0.0}],
                "stage_json": "stage.json",
            },
        ):
            with self.subTest(assertion=assertion):
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaisesRegex(ValueError, "exactly one"):
                    dolphin_agent.validate_scenario(scenario)

    def test_custom_sss_visual_assertion_requires_screenshot(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "custom_sss_visual",
                    "visible_count": 6,
                    "selected_slot": 0,
                }
            ],
            "actions": [],
        }

        with self.assertRaisesRegex(ValueError, "screenshot"):
            dolphin_agent.validate_scenario(scenario)

    def test_custom_sss_visual_assertion_requires_visible_count_or_package_summary(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "custom_sss_visual",
                    "screenshot": "./.runtime/artifacts/custom_sss_stage_select_stable.png",
                    "selected_slot": 0,
                }
            ],
            "actions": [],
        }

        with self.assertRaisesRegex(ValueError, "visible_count"):
            dolphin_agent.validate_scenario(scenario)

    def test_custom_sss_visual_assertion_rejects_bad_option_types(self) -> None:
        base = {
            "type": "custom_sss_visual",
            "screenshot": "./.runtime/artifacts/custom_sss_stage_select_stable.png",
            "visible_count": 6,
            "selected_slot": 0,
        }
        bad_cases = [
            ("visible_count", "6"),
            ("visible_count", True),
            ("visible_count", 0),
            ("visible_count", 30),
            ("selected_slot", "0"),
            ("selected_slot", True),
            ("selected_slot", -1),
            ("selected_slot", 6),
            ("require_telemetry", "true"),
            ("allow_hidden_slots", "true"),
            ("require_cursor_alignment", "true"),
            ("require_menu_metadata", "true"),
            ("require_icon_style", "true"),
            ("require_metadata_telemetry", "true"),
            ("color_distance_threshold", -1),
            ("color_distance_threshold", "10"),
        ]
        for key, value in bad_cases:
            with self.subTest(key=key, value=value):
                assertion = dict(base)
                assertion[key] = value
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(scenario)

    def test_custom_sss_visual_metadata_telemetry_accepts_visible_count(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "custom_sss_visual",
                    "screenshot": "./.runtime/artifacts/custom_sss_stage_select_stable.png",
                    "visible_count": 6,
                    "selected_slot": 0,
                    "require_metadata_telemetry": True,
                }
            ],
            "actions": [],
        }

        dolphin_agent.validate_scenario(scenario)

    def test_stage_landing_visual_assertion_rejects_bad_fields(self) -> None:
        valid_target = {
            "name": "01_platform",
            "screenshot": "./.runtime/artifacts/platform.png",
            "x": 0.0,
            "surface_y": 34.0,
        }
        bad_assertions = [
            {"type": "stage_landing_visual", "probe_port": 0, "targets": [valid_target]},
            {"type": "stage_landing_visual", "probe_port": 5, "targets": [valid_target]},
            {"type": "stage_landing_visual", "probe_port": "1", "targets": [valid_target]},
            {"type": "stage_landing_visual", "targets": []},
            {"type": "stage_landing_visual", "targets": [{**valid_target, "name": "bad/name"}]},
            {"type": "stage_landing_visual", "targets": [{**valid_target, "screenshot": ""}]},
            {"type": "stage_landing_visual", "targets": [{**valid_target, "x": "0"}]},
            {
                "type": "stage_landing_visual",
                "targets": [{**valid_target, "manifest_line_ids": [2, 2]}],
            },
            {
                "type": "stage_landing_visual",
                "targets": [{**valid_target, "unexpected": True}],
            },
            {
                "type": "stage_landing_visual",
                "targets": [valid_target, dict(valid_target)],
            },
        ]
        for assertion in bad_assertions:
            with self.subTest(assertion=assertion):
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(scenario)

    def test_external_stage_visual_assertion_rejects_bad_map_contracts(self) -> None:
        bad_assertions = [
            {"type": "external_stage_visual", "required_maps": []},
            {"type": "external_stage_visual", "required_maps": [{}]},
            {
                "type": "external_stage_visual",
                "required_maps": [{"map_id": -1}],
            },
            {
                "type": "external_stage_visual",
                "required_maps": [{"map_id": 3}, {"map_id": 3}],
            },
            {
                "type": "external_stage_visual",
                "required_maps": [{"map_id": 3, "unexpected": True}],
            },
            {
                "type": "external_stage_visual",
                "required_maps": [
                    {"map_id": 3, "min_visible_pobj_count": -1}
                ],
            },
        ]
        for assertion in bad_assertions:
            with self.subTest(assertion=assertion):
                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(
                        {"assertions": [assertion], "actions": []}
                    )

    def test_assertions_must_be_a_list(self) -> None:
        scenario = {"assertions": {"type": "moving_platform_runtime"}, "actions": []}

        with self.assertRaisesRegex(ValueError, "assertions"):
            dolphin_agent.validate_scenario(scenario)

    def test_unknown_assertion_type_is_rejected(self) -> None:
        scenario = {"assertions": [{"type": "shell", "command": "true"}], "actions": []}

        with self.assertRaisesRegex(ValueError, "Unsupported scenario assertion type"):
            dolphin_agent.validate_scenario(scenario)

    def test_moving_platform_runtime_assertion_rejects_bad_axis(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "moving_platform_runtime",
                    "require_bidirectional_axis": "diagonal",
                }
            ],
            "actions": [],
        }

        with self.assertRaisesRegex(ValueError, "require_bidirectional_axis"):
            dolphin_agent.validate_scenario(scenario)

    def test_moving_platform_runtime_assertion_rejects_negative_threshold(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "moving_platform_runtime",
                    "min_span": -1,
                }
            ],
            "actions": [],
        }

        with self.assertRaisesRegex(ValueError, "min_span must be non-negative"):
            dolphin_agent.validate_scenario(scenario)

    def test_moving_platform_runtime_assertion_rejects_bad_filter_types(self) -> None:
        base = {"type": "moving_platform_runtime"}
        bad_cases = [
            ("stage_key", 28),
            ("stage_key", ""),
            ("custom_stage_dat_path", 7),
            ("custom_stage_dat_path", ""),
            ("internal_stage_id", "28"),
            ("internal_stage_id", True),
            ("internal_stage_id", -1),
            ("custom_stage_sss_slot", "7"),
            ("custom_stage_sss_slot", True),
            ("custom_stage_sss_slot", -1),
            ("motion_index", "1"),
            ("motion_index", True),
            ("motion_index", -1),
        ]
        for key, value in bad_cases:
            with self.subTest(key=key, value=value):
                assertion = dict(base)
                assertion[key] = value
                scenario = {"assertions": [assertion], "actions": []}

                with self.assertRaises(ValueError):
                    dolphin_agent.validate_scenario(scenario)

    def test_path_actions_require_path(self) -> None:
        scenario = {"actions": [{"type": "screenshot", "at": {"frame": 1}}]}

        with self.assertRaisesRegex(ValueError, "must define a path"):
            dolphin_agent.validate_scenario(scenario)

    def test_actions_reject_unknown_fields_for_type(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_shot",
                    "type": "screenshot",
                    "path": ".runtime/artifacts/shot.png",
                    "pth": ".runtime/artifacts/shot.png",
                    "at": {"frame": 1},
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "unsupported field\\(s\\): pth"):
            dolphin_agent.validate_scenario(scenario)

    def test_path_actions_require_non_empty_string_path(self) -> None:
        scenario = {"actions": [{"type": "screenshot", "path": None, "at": {"frame": 1}}]}

        with self.assertRaisesRegex(ValueError, "non-empty string"):
            dolphin_agent.validate_scenario(scenario)

    def test_output_paths_must_be_unique(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "first_shot",
                    "type": "screenshot",
                    "path": "./.runtime/artifacts/shot.png",
                    "at": {"frame": 1},
                },
                {
                    "id": "second_shot",
                    "type": "screenshot",
                    "path": ".runtime/artifacts/shot.png",
                    "at": {"frame": 2},
                },
            ]
        }

        with self.assertRaisesRegex(ValueError, "write the same output path"):
            dolphin_agent.validate_scenario(scenario)

    def test_output_path_uniqueness_canonicalizes_relative_segments(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "first_state",
                    "type": "savestate",
                    "path": ".runtime/artifacts/state.sav",
                    "at": {"frame": 1},
                },
                {
                    "id": "second_state",
                    "type": "savestate",
                    "path": ".runtime/old/../artifacts/state.sav",
                    "at": {"frame": 2},
                },
            ]
        }

        with self.assertRaisesRegex(ValueError, "write the same output path"):
            dolphin_agent.validate_scenario(scenario)

    def test_default_video_output_paths_must_be_unique(self) -> None:
        scenario = {
            "actions": [
                {"id": "first_video", "type": "video_start", "at": {"frame": 1}},
                {"id": "stop_first_video", "type": "video_stop", "at": {"frame": 5}},
                {"id": "second_video", "type": "video_start", "at": {"frame": 10}},
                {"id": "stop_second_video", "type": "video_stop", "at": {"frame": 15}},
            ]
        }

        with self.assertRaisesRegex(ValueError, "write the same output path"):
            dolphin_agent.validate_scenario(scenario)

    def test_video_start_requires_later_video_stop(self) -> None:
        scenario = {
            "actions": [
                {"id": "start_video", "type": "video_start", "at": {"frame": 1}},
                {"id": "stop_match", "type": "stop", "at": {"frame": 30}},
            ]
        }

        with self.assertRaisesRegex(ValueError, "must be followed by a video_stop"):
            dolphin_agent.validate_scenario(scenario)

    def test_video_start_path_must_be_string_when_present(self) -> None:
        scenario = {
            "actions": [
                {"id": "bad_video", "type": "video_start", "path": 7, "at": {"frame": 1}}
            ]
        }

        with self.assertRaisesRegex(ValueError, "path must be a non-empty string"):
            dolphin_agent.validate_scenario(scenario)

    def test_video_start_rejects_unsafe_format(self) -> None:
        for fmt in (None, "", "bad/path", ".."):
            with self.subTest(fmt=fmt):
                scenario = {
                    "actions": [
                        {
                            "id": "bad_video",
                            "type": "video_start",
                            "format": fmt,
                            "at": {"frame": 1},
                        }
                    ]
                }

                with self.assertRaisesRegex(ValueError, "format"):
                    dolphin_agent.validate_scenario(scenario)

    def test_video_stop_requires_prior_video_start(self) -> None:
        scenario = {"actions": [{"id": "stop_video", "type": "video_stop", "at": {"frame": 1}}]}

        with self.assertRaisesRegex(ValueError, "must follow a video_start"):
            dolphin_agent.validate_scenario(scenario)

    def test_video_stop_frame_trigger_cannot_run_before_video_start(self) -> None:
        scenario = {
            "actions": [
                {"id": "start_video", "type": "video_start", "at": {"frame": 10}},
                {"id": "stop_video", "type": "video_stop", "at": {"frame": 5}},
            ]
        }

        with self.assertRaisesRegex(ValueError, "scheduled before video_start"):
            dolphin_agent.validate_scenario(scenario)

    def test_actions_must_be_objects(self) -> None:
        scenario = {"actions": ["stop"]}

        with self.assertRaisesRegex(ValueError, "must be an object"):
            dolphin_agent.validate_scenario(scenario)

    def test_boot_must_be_object(self) -> None:
        scenario = {"boot": "default", "actions": []}

        with self.assertRaisesRegex(ValueError, "scenario 'boot' must be an object"):
            dolphin_agent.validate_scenario(scenario)

    def test_boot_path_fields_must_be_strings(self) -> None:
        scenario = {"boot": {"iso": 42}, "actions": []}

        with self.assertRaisesRegex(ValueError, "boot.iso must be a non-empty string"):
            dolphin_agent.validate_scenario(scenario)

    def test_boot_offsets_path_must_be_string(self) -> None:
        scenario = {"boot": {"offsets": 42}, "actions": []}

        with self.assertRaisesRegex(ValueError, "boot.offsets must be a non-empty string"):
            dolphin_agent.validate_scenario(scenario)

    def test_boot_package_summary_path_must_be_string(self) -> None:
        scenario = {"boot": {"package_summary": 42}, "actions": []}

        with self.assertRaisesRegex(ValueError, "boot.package_summary must be a non-empty string"):
            dolphin_agent.validate_scenario(scenario)

    def test_boot_package_summary_path_is_accepted(self) -> None:
        scenario = {"boot": {"package_summary": ".runtime/artifacts/package.summary.json"}, "actions": []}

        dolphin_agent.validate_scenario(scenario)

    def test_boot_rejects_unknown_fields(self) -> None:
        scenario = {"boot": {"isoo": "./iso/GALE01.iso"}, "actions": []}

        with self.assertRaisesRegex(ValueError, "boot has unsupported field\\(s\\): isoo"):
            dolphin_agent.validate_scenario(scenario)

    def test_boot_config_must_be_list_of_strings(self) -> None:
        scenario = {"boot": {"config": ["Dolphin.Core.EmulationSpeed=0.0", 7]}, "actions": []}

        with self.assertRaisesRegex(ValueError, "boot.config entry 2"):
            dolphin_agent.validate_scenario(scenario)

    def test_boot_manual_external_iso_marker_must_be_boolean(self) -> None:
        scenario = {"boot": {"manual_external_iso": "yes"}, "actions": []}

        with self.assertRaisesRegex(ValueError, "manual_external_iso must be a boolean"):
            dolphin_agent.validate_scenario(scenario)

    def test_trigger_requires_frame_event_or_kind(self) -> None:
        scenario = {"actions": [{"type": "stop", "at": {"where": {"ready": True}}}]}

        with self.assertRaisesRegex(ValueError, "must define 'frame', 'event', or 'kind'"):
            dolphin_agent.validate_scenario(scenario)

    def test_trigger_must_be_an_object(self) -> None:
        scenario = {"actions": [{"type": "stop", "at": ["frame", 1]}]}

        with self.assertRaisesRegex(ValueError, "trigger 'at' must be an object"):
            dolphin_agent.validate_scenario(scenario)

    def test_frame_trigger_must_resolve_to_non_negative_frame(self) -> None:
        scenario = {"actions": [{"type": "stop", "at": {"frame": 1, "after_frames": -2}}]}

        with self.assertRaisesRegex(ValueError, "must be non-negative"):
            dolphin_agent.validate_scenario(scenario)

    def test_frame_trigger_rejects_float_frame(self) -> None:
        scenario = {"actions": [{"type": "stop", "at": {"frame": 1.9}}]}

        with self.assertRaisesRegex(ValueError, "frame must be an integer"):
            dolphin_agent.validate_scenario(scenario)

    def test_event_trigger_rejects_string_after_frames(self) -> None:
        scenario = {
            "actions": [
                {"type": "stop", "at": {"kind": "scene.changed", "after_frames": "4"}}
            ]
        }

        with self.assertRaisesRegex(ValueError, "after_frames must be an integer"):
            dolphin_agent.validate_scenario(scenario)

    def test_event_trigger_rejects_negative_after_frames(self) -> None:
        scenario = {
            "actions": [
                {"type": "stop", "at": {"kind": "scene.changed", "after_frames": -1}}
            ]
        }

        with self.assertRaisesRegex(ValueError, "after_frames must be non-negative"):
            dolphin_agent.validate_scenario(scenario)

    def test_event_trigger_rejects_zero_occurrence(self) -> None:
        scenario = {
            "actions": [
                {"type": "stop", "at": {"kind": "scene.changed", "occurrence": 0}}
            ]
        }

        with self.assertRaisesRegex(ValueError, "occurrence must be at least 1"):
            dolphin_agent.validate_scenario(scenario)

    def test_event_trigger_rejects_unknown_kind(self) -> None:
        scenario = {"actions": [{"type": "stop", "at": {"kind": "stage_select.ready"}}]}

        with self.assertRaisesRegex(ValueError, "Unsupported event trigger kind"):
            dolphin_agent.validate_scenario(scenario)

    def test_event_trigger_rejects_unsupported_where_field(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "stop",
                    "at": {
                        "kind": "stage_select.state",
                        "where": {"selection_typo": "no_hover"},
                    },
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "unsupported where field\\(s\\): selection_typo"):
            dolphin_agent.validate_scenario(scenario)

    def test_stage_select_trigger_accepts_package_page_telemetry(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": "./page-two.png",
                    "at": {
                        "kind": "stage_select.state",
                        "where": {
                            "menu_key": "vs_sss",
                            "custom_stage_page_count": 2,
                            "custom_stage_page_index": 1,
                            "custom_stage_random_menu_page": 1,
                        },
                    },
                }
            ]
        }

        dolphin_agent.validate_scenario(scenario)

    def test_stage_editor_trigger_accepts_card_fsm_telemetry(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "stop",
                    "at": {
                        "kind": "stage_editor.state",
                        "where": {
                            "card_state": 15,
                            "card_operation": 2,
                            "card_async_done": 1,
                            "card_mount_active": 0,
                            "card_shutdown_requested": 1,
                            "card_async_result": 0,
                            "card_raw_result": 0,
                            "card_watchdog_pump_count": 0,
                        },
                    },
                }
            ]
        }

        dolphin_agent.validate_scenario(scenario)

    def test_event_trigger_where_must_be_object(self) -> None:
        for where in ([], [["scene_key", "title"]]):
            with self.subTest(where=where):
                scenario = {
                    "actions": [
                        {
                            "type": "stop",
                            "at": {"kind": "scene.changed", "where": where},
                        }
                    ]
                }

                with self.assertRaisesRegex(ValueError, "where clause must be an object"):
                    dolphin_agent.validate_scenario(scenario)

    def test_event_trigger_rejects_misplaced_rich_where_field(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "stop",
                    "at": {
                        "kind": "stage_select.state",
                        "selection_state": "no_hover",
                    },
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "unsupported top-level field\\(s\\)"):
            dolphin_agent.validate_scenario(scenario)

    def test_top_level_native_where_key_normalizes_into_where(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "stop",
                    "at": {
                        "kind": "match.state",
                        "scene_key": "training_match",
                        "stage_identity_latched": True,
                    },
                }
            ]
        }

        action = dolphin_agent.validate_scenario(scenario)[0]

        self.assertEqual(
            {
                "scene_key": "training_match",
                "stage_identity_latched": True,
            },
            action.trigger["where"],
        )

    def test_load_state_only_allows_frame_triggers(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "load_state",
                    "path": ".runtime/artifacts/state.sav",
                    "at": {"event": "scene.title"},
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "only supports frame triggers"):
            dolphin_agent.validate_scenario(scenario)

    def test_runtime_load_state_paths_must_exist(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "missing_state",
                    "type": "load_state",
                    "path": ".runtime/artifacts/missing.sav",
                    "at": {"frame": 1},
                }
            ]
        }
        actions = dolphin_agent.validate_scenario(scenario)

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(FileNotFoundError, "missing_state"):
                dolphin_agent.validate_runtime_action_paths(Path(temp_dir), actions)

    def test_runtime_load_state_paths_accept_existing_file(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "existing_state",
                    "type": "load_state",
                    "path": ".runtime/artifacts/state.sav",
                    "at": {"frame": 1},
                }
            ]
        }
        actions = dolphin_agent.validate_scenario(scenario)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            state_path = (root / ".runtime/artifacts/state.sav").resolve()
            state_path.parent.mkdir(parents=True)
            state_path.write_text("state")

            dolphin_agent.validate_runtime_action_paths(root, actions)

    def test_ready_trigger_normalizes_to_native_trigger(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/ready.png",
                    "at": {"event": "ready.training_sss", "after_frames": 5},
                }
            ]
        }

        action = dolphin_agent.validate_scenario(scenario)[0]

        self.assertEqual(
            {
                "type": "ready",
                "menu_key": "training_sss",
                "after_frames": 5,
            },
            dolphin_agent.native_non_input_trigger(action.trigger),
        )

    def test_menu_ready_rejects_unmatchable_where_fields(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/ready.png",
                    "at": {
                        "kind": "menu.ready",
                        "where": {"menu_key": "training_sss", "ready": True},
                    },
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "unsupported where field\\(s\\): ready"):
            dolphin_agent.validate_scenario(scenario)

    def test_menu_ready_supported_extra_where_stays_python_resolved(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/ready.png",
                    "at": {
                        "kind": "menu.ready",
                        "where": {
                            "menu_key": "training_sss",
                            "scene_key": "training_sss",
                        },
                    },
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {
            "kind": "menu.ready",
            "payload": {
                "menu_key": "training_sss",
                "scene": {"scene_key": "training_sss"},
            },
        }

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))
        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_custom_metadata_trigger_is_supported_and_python_resolved(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/sss.png",
                    "at": {
                        "kind": "stage_select.custom_metadata",
                        "where": {
                            "menu_key": "training_sss",
                            "ready": True,
                            "visible_slot_count": 6,
                        },
                    },
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {
            "kind": "stage_select.custom_metadata",
            "payload": {
                "menu_key": "training_sss",
                "ready": True,
                "visible_slot_count": 6,
            },
        }

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))
        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_saved_artifact_trigger_matches_relative_and_absolute_paths(self) -> None:
        relative_path = ".runtime/artifacts/ready.png"
        scenario = {
            "actions": [
                {
                    "type": "stop",
                    "at": {
                        "kind": "screenshot.saved",
                        "where": {"path": relative_path},
                    },
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {
            "kind": "screenshot.saved",
            "payload": {"path": str(Path(relative_path).resolve())},
        }

        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_fresh_stage_editor_card_fixture_removes_only_dedicated_save(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            user = Path(temp_dir)
            card_dir = user / "GC/USA/Card A"
            card_dir.mkdir(parents=True)
            editor = card_dir / "01-GALE-MeleeStageBuilder.gci"
            melee = card_dir / "01-GALE-SuperSmashBros0110290334.gci"
            editor.write_bytes(b"editor")
            melee.write_bytes(b"melee")

            report = dolphin_agent.prepare_stage_editor_card_fixture(user, fresh=True)

            self.assertTrue(report["requested_fresh"])
            self.assertEqual(
                [str(editor.resolve())],
                [row["path"] for row in report["removed"]],
            )
            self.assertFalse(editor.exists())
            self.assertTrue(melee.exists())
            self.assertEqual([], report["remaining"])

    def test_boot_visual_keepalive_interval_frames_schema(self) -> None:
        for value in (0, 60, 600):
            with self.subTest(value=value):
                dolphin_agent.validate_scenario(
                    {
                        "boot": {"visual_keepalive_interval_frames": value},
                        "actions": [],
                    }
                )

        bad_cases = (
            (True, "non-negative integer"),
            (-1, "non-negative integer"),
            (12.5, "non-negative integer"),
            ("600", "non-negative integer"),
            (1, "0 or at least 60"),
        )
        for value, message in bad_cases:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, message):
                    dolphin_agent.validate_scenario(
                        {
                            "boot": {"visual_keepalive_interval_frames": value},
                            "actions": [],
                        }
                    )

    def test_meta_stage_bundle_trigger_is_supported_and_python_resolved(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/meta_bundle.png",
                    "at": {
                        "kind": "meta_stage.bundle",
                        "where": {
                            "ready": True,
                            "valid_header": True,
                            "selected_stage_index": 2,
                        },
                    },
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {
            "kind": "meta_stage.bundle",
            "payload": {
                "ready": True,
                "valid_header": True,
                "selected_stage_index": 2,
                "stage_count": 7,
            },
        }

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))
        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_meta_stage_runtime_trigger_is_supported_and_python_resolved(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/meta_runtime.png",
                    "at": {
                        "kind": "meta_stage.runtime",
                        "where": {
                            "active": True,
                            "selected_stage_index": 1,
                            "component_count": 4,
                            "package_header_valid": True,
                        },
                    },
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {
            "kind": "meta_stage.runtime",
            "payload": {
                "active": True,
                "selected_stage_index": 1,
                "component_count": 4,
                "line_count": 7,
                "package_header_valid": True,
                "binding_sample_count": 4,
            },
        }

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))
        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_match_state_rich_where_is_python_resolved(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/match.png",
                    "at": {
                        "kind": "match.state",
                        "where": {
                            "scene_key": "training_match",
                            "stage_key": "fourside",
                        },
                    },
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {
            "kind": "match.state",
            "payload": {
                "scene_key": "training_match",
                "stage_key": "fourside",
            },
        }

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))
        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_fighter_teleport_rich_match_where_is_python_resolved(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "strict_land",
                    "type": "fighter_teleport",
                    "at": {
                        "kind": "match.state",
                        "where": {
                            "scene_key": "training_match",
                            "custom_stage_dat_path": "/GrCp04.dat",
                            "stage_select_load_id": 31,
                            "internal_stage_id": 36,
                            "stage_key": "battlefield",
                        },
                    },
                    "port": 1,
                    "x": 0,
                    "y": 30,
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {
            "kind": "match.state",
            "payload": {
                "scene_key": "training_match",
                "custom_stage_dat_path": "/GrCp04.dat",
                "stage_select_load_id": 31,
                "internal_stage_id": 36,
                "stage_key": "battlefield",
            },
        }

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))
        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_scene_changed_rejects_unmatchable_where_fields(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/changed.png",
                    "at": {
                        "kind": "scene.changed",
                        "where": {"scene_key": "training_sss", "stage_key": "temple"},
                    },
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "unsupported where field\\(s\\): stage_key"):
            dolphin_agent.validate_scenario(scenario)

    def test_unsupported_native_event_where_stays_python_resolved(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/no_hover.png",
                    "at": {
                        "kind": "stage_select.state",
                        "where": {"selection_state": "no_hover"},
                    },
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {"kind": "stage_select.state", "payload": {"selection_state": "no_hover"}}

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))
        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_supported_native_event_where_is_kept_native(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "guest_write",
                    "at": {
                        "kind": "stage_select.state",
                        "where": {"menu_key": "training_sss", "confirm": 2},
                    },
                    "writes": [{"address": 2151887640, "value": 1}],
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        self.assertEqual(
            {
                "type": "event",
                "kind": "stage_select.state",
                "where": {"menu_key": "training_sss", "confirm": 2},
            },
            dolphin_agent.native_non_input_trigger(action.trigger),
        )

    def test_guest_write_event_trigger_must_be_native(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "guest_write",
                    "at": {
                        "kind": "stage_select.state",
                        "where": {"menu_key": "training_sss", "selection_state": "stage_hover"},
                    },
                    "writes": [{"address": 2151887640, "value": 1}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "scheduled natively"):
            dolphin_agent.validate_scenario(scenario)

    def test_native_event_where_rejects_stringified_int(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "guest_write",
                    "at": {
                        "kind": "stage_select.state",
                        "where": {"menu_key": "training_sss", "confirm": "2"},
                    },
                    "writes": [{"address": 2151887640, "value": 1}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "where.confirm must be an integer"):
            dolphin_agent.validate_scenario(scenario)

    def test_native_event_where_rejects_stringified_bool(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "guest_write",
                    "at": {
                        "kind": "match.state",
                        "where": {
                            "scene_key": "training_match",
                            "stage_identity_latched": "true",
                        },
                    },
                    "writes": [{"address": 2151887640, "value": 1}],
                }
            ]
        }

        with self.assertRaisesRegex(
            ValueError, "where.stage_identity_latched must be a boolean"
        ):
            dolphin_agent.validate_scenario(scenario)

    def test_native_event_where_rejects_stringified_u32(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "guest_write",
                    "at": {
                        "kind": "scene.changed",
                        "where": {"scene_key": "training_sss", "major": "3"},
                    },
                    "writes": [{"address": 2151887640, "value": 1}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "where.major must be an integer"):
            dolphin_agent.validate_scenario(scenario)

    def test_native_event_where_rejects_scene_id_overflow(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "guest_write",
                    "at": {
                        "kind": "scene.changed",
                        "where": {"major": 0x100, "minor": 0},
                    },
                    "writes": [{"address": 2151887640, "value": 1}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "where.major exceeds u8 range"):
            dolphin_agent.validate_scenario(scenario)

    def test_lbcard_bypass_guest_write_uses_native_trigger(self) -> None:
        root = Path(__file__).resolve().parents[1]
        scenario_path = root / "tools/scenarios/stage_select_no_hover_start_match_lbcard_bypass_probe.json"
        scenario = json.loads(scenario_path.read_text())
        actions = dolphin_agent.validate_scenario(scenario)
        action = next(
            item
            for item in actions
            if item.id == "normalize_lbcard_interlock_before_training_match_transition"
        )

        self.assertEqual(
            {
                "type": "event",
                "kind": "stage_select.state",
                "where": {
                    "menu_key": "training_sss",
                    "slot_index": 5,
                    "confirm": 2,
                    "start": 0,
                },
            },
            dolphin_agent.native_non_input_trigger(action.trigger),
        )

    def test_native_event_where_keys_match_dolphin_parser(self) -> None:
        core_cpp = (ROOT / "dolphin-emu/Source/Core/Core/Core.cpp").read_text()
        parser_match = re.search(
            r"static std::optional<AgentQueuedTrigger> ParseAgentQueuedTrigger.*?"
            r'if \(type == "event"\).*?return trigger;',
            core_cpp,
            re.S,
        )
        self.assertIsNotNone(parser_match)
        assert parser_match is not None

        parsed_fields = set(
            re.findall(r'JSON(?:String|U32|Int|Bool)Field\(where, "([^"]+)"\)', parser_match.group(0))
        )

        self.assertEqual(dolphin_agent.NATIVE_EVENT_TRIGGER_WHERE_KEYS, parsed_fields)

    def test_custom_settings_state_is_available_to_main_menu_triggers(self) -> None:
        main_menu_fields = dolphin_agent.EVENT_TRIGGER_WHERE_KEYS_BY_KIND[
            "main_menu.state"
        ]

        self.assertIn("custom_settings_menu_open", main_menu_fields)
        self.assertIn("retro_melee_enabled", main_menu_fields)
        self.assertIn("randomized_stage_music_enabled", main_menu_fields)

    def test_dolphin_trigger_parsers_reject_non_object_where(self) -> None:
        core_cpp = (ROOT / "dolphin-emu/Source/Core/Core/Core.cpp").read_text()

        self.assertGreaterEqual(
            core_cpp.count("if (!where_value->is<picojson::object>())"),
            2,
        )

    def test_dolphin_emits_stage_runtime_collision_identity(self) -> None:
        core_cpp = (ROOT / "dolphin-emu/Source/Core/Core/Core.cpp").read_text()

        self.assertIn('"mpLib_804D64B4"', core_cpp)
        self.assertIn('"stage_runtime.state"', core_cpp)
        self.assertIn("kAgentCollisionSignatureAlgorithm", core_cpp)
        self.assertIn("map_coll_data_ptr", core_cpp)
        self.assertIn("active_stage_runtime_live_state_hash", core_cpp)
        self.assertIn("melee.stage_runtime.live_collision/v1", core_cpp)
        self.assertIn("runtime_line_metadata_ok", core_cpp)
        self.assertIn("editor_live_refresh_due", core_cpp)
        self.assertIn("live_state_valid", core_cpp)

    def test_dolphin_emits_external_actor_callback_binding_health(self) -> None:
        core_cpp = (ROOT / "dolphin-emu/Source/Core/Core/Core.cpp").read_text()

        for symbol in (
            "grExternalStageRuntimeActorBindingCount",
            "grExternalStageRuntimeActorBindingMissCount",
            "grExternalStageRuntimeActorBindingReleaseCount",
        ):
            self.assertIn(f'"{symbol}"', core_cpp)
        for field in (
            "actor_binding_count",
            "actor_binding_miss_count",
            "actor_binding_release_count",
            "quarantined_map_mask_high",
        ):
            self.assertIn(f'\\"{field}\\"', core_cpp)
        self.assertIn("stage_gobj_count < 64", core_cpp)
        self.assertIn("gobj_index < 64", core_cpp)

    def test_stage_visual_telemetry_shares_one_tree_snapshotter(self) -> None:
        core_cpp = (ROOT / "dolphin-emu/Source/Core/Core/Core.cpp").read_text()
        helper_body = core_cpp.split("const auto snapshot_stage_visual_tree", 1)[1].split(
            "static constexpr std::string_view kExternalStageRuntimeSchema", 1
        )[0]

        self.assertEqual(1, helper_body.count("std::function<void(u32, bool)> visit_jobj"))
        self.assertIn("snapshot_stage_visual_tree(jobj, 128, 32, true)", core_cpp)
        self.assertIn("snapshot_stage_visual_tree(jobj, 96, 64, false)", core_cpp)

    def test_dolphin_emits_meta_stage_bundle_identity(self) -> None:
        core_cpp = (ROOT / "dolphin-emu/Source/Core/Core/Core.cpp").read_text()

        for symbol in (
            "stage_info",
            "grCustomMetaBundleBuffer",
            "grCustomMetaBundleSize",
            "grCustomMetaSelectedBundleStageIndex",
            "grCustomMetaBundleReady",
            "grCustomMetaRuntimeStageActive",
            "grCustomMetaRuntimeStageIndex",
            "grCustomMetaRuntimeComponentCount",
            "grCustomMetaRuntimeVisualCount",
            "grCustomMetaRuntimeLineCount",
            "grCustomMetaRuntimeMotionCount",
            "grCustomMetaRuntimeSpawnCount",
            "grCustomMetaRuntimeRespawnCount",
            "grCustomMetaRuntimeCollisionInstalled",
            "grCustomMetaRuntimeCollisionVertexCount",
            "grCustomMetaRuntimeCollisionLineCount",
            "grCustomMetaRuntimeCollisionJointCount",
        ):
            self.assertIn(f'"{symbol}"', core_cpp)

        self.assertIn('"meta_stage.bundle"', core_cpp)
        self.assertIn('"meta_stage.runtime"', core_cpp)
        self.assertIn("kMetaStageBundleMagicGRCB", core_cpp)
        self.assertIn("melee.meta_stage.bundle/v1", core_cpp)
        self.assertIn("melee.meta_stage.runtime/v1", core_cpp)
        self.assertIn("fnv1a64-runtime-state-v10", core_cpp)
        self.assertIn("AgentCustomTractionForCode", core_cpp)
        self.assertIn("resolve_meta_stage_floor_traction", core_cpp)
        self.assertIn("floor_traction_code", core_cpp)
        self.assertIn("floor_traction_source", core_cpp)
        self.assertIn("traction_code", core_cpp)
        self.assertIn("traction", core_cpp)
        self.assertIn("custom_meta_selected_bundle_stage_index", core_cpp)
        self.assertIn("custom_meta_runtime_component_count", core_cpp)
        self.assertIn("custom_meta_runtime_visual_count", core_cpp)
        self.assertIn("collision_installed", core_cpp)
        self.assertIn("collision_installed_raw", core_cpp)
        self.assertIn("collision_vertex_count", core_cpp)
        self.assertIn("collision_joint_count", core_cpp)
        self.assertIn("package_metadata_readable", core_cpp)
        self.assertIn("stage_info_readable", core_cpp)
        self.assertIn("package_camera_bounds", core_cpp)
        self.assertIn("applied_camera_bounds", core_cpp)
        self.assertIn("kStageInfoCameraXOffset", core_cpp)
        self.assertIn("kStageInfoCameraYOffset", core_cpp)
        self.assertIn("camera_x_offset", core_cpp)
        self.assertIn("camera_y_offset", core_cpp)
        self.assertIn("selected_stage_index_valid", core_cpp)
        self.assertIn("kMetaStagePackageVersion = 5", core_cpp)
        self.assertIn("kMetaStagePackageHeaderSize = 84", core_cpp)
        self.assertIn("kMetaStageMetadataRecordSize = 52", core_cpp)
        self.assertIn("kMetaStageComponentRecordSize = 64", core_cpp)
        self.assertIn("kMetaStageVisualRecordSize = 32", core_cpp)
        self.assertIn("package_motion_point_count", core_cpp)
        self.assertIn("path_points", core_cpp)
        self.assertIn("kMetaStageRuntimeBindingSampleLimit", core_cpp)
        self.assertIn("component_bindings", core_cpp)
        self.assertIn("visual_bindings", core_cpp)
        self.assertIn("line_binding_sample_count", core_cpp)
        self.assertIn("non_techable_line_count", core_cpp)
        self.assertIn("line_bindings", core_cpp)
        self.assertIn("component_id", core_cpp)
        self.assertIn("read_meta_stage_package_string", core_cpp)
        self.assertIn("package_header_valid", core_cpp)
        self.assertIn("package_component_count", core_cpp)
        self.assertIn("package_visual_count", core_cpp)
        self.assertIn("mem.Read_U32(buffer + 0x14)", core_cpp)
        self.assertIn("mem.Read_U32(buffer + stage_record_offset + 0x10)", core_cpp)
        self.assertIn("Host_Message(HostMessageID::WMUserStop)", core_cpp)

    def test_scene_changed_with_mixed_where_stays_python_resolved(self) -> None:
        scenario = {
            "actions": [
                {
                    "type": "screenshot",
                    "path": ".runtime/artifacts/scene.png",
                    "at": {
                        "kind": "scene.changed",
                        "where": {"scene_key": "training_sss", "major": 3},
                    },
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))

    def test_scripted_input_submission_writes_manifest(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "press_start",
                    "type": "script",
                    "pad": 2,
                    "at": {"frame": 10, "after_frames": 2},
                    "entries": [{"frame": 0, "buttons": ["START", "A", "A"]}],
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            control = Path(temp_dir) / "control"
            dolphin_agent.submit_scripted_input_action(control, action)
            manifest_path = next((control / "inputs.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        self.assertEqual(dolphin_agent.INPUT_BATCH_SCHEMA, payload["schema"])
        self.assertEqual("press_start", payload["action_id"])
        self.assertEqual({"type": "frame", "frame": 12}, payload["trigger"])
        self.assertEqual(1, payload["entries"][0]["pad"])
        self.assertEqual(["A", "START"], payload["entries"][0]["buttons"])

    def test_scripted_input_rejects_entries_and_steps_together(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "ambiguous_inputs",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [{"frame": 0, "buttons": ["A"]}],
                    "steps": [{"tap": ["B"]}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "only one of 'entries' or 'steps'"):
            dolphin_agent.validate_scenario(scenario)

    def test_script_alias_rejects_ignored_transport(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "pipe_script",
                    "type": "script",
                    "transport": "pipe",
                    "at": {"frame": 1},
                    "entries": [{"frame": 0, "buttons": ["A"]}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "script action alias only supports transport"):
            dolphin_agent.validate_scenario(scenario)

    def test_explicit_entry_pad_uses_one_based_user_numbering(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "press_a_port_two",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [{"frame": 0, "pad": 2, "buttons": ["A"]}],
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        self.assertEqual(1, dolphin_agent.build_scripted_input_entries(action)[0]["pad"])

    def test_explicit_entry_pad_rejects_zero(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_pad",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [{"frame": 0, "pad": 0, "buttons": ["A"]}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "pad must be 1-4"):
            dolphin_agent.validate_scenario(scenario)

    def test_explicit_entry_frame_rejects_negative_value(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_entry_frame",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [{"frame": -1, "buttons": ["A"]}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "entry 1 frame must be non-negative"):
            dolphin_agent.validate_scenario(scenario)

    def test_step_wait_rejects_negative_value(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_wait",
                    "type": "script",
                    "at": {"frame": 1},
                    "steps": [{"wait": -1}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "step 1 wait must be non-negative"):
            dolphin_agent.validate_scenario(scenario)

    def test_step_frames_rejects_negative_value(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_frames",
                    "type": "script",
                    "at": {"frame": 1},
                    "steps": [{"tap": ["A"], "frames": -1}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "step 1 frames must be non-negative"):
            dolphin_agent.validate_scenario(scenario)

    def test_entry_buttons_must_be_a_list(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_entry_buttons",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [{"frame": 0, "buttons": "START"}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "buttons must be a list"):
            dolphin_agent.validate_scenario(scenario)

    def test_step_tap_buttons_must_be_a_list(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_tap_buttons",
                    "type": "script",
                    "at": {"frame": 1},
                    "steps": [{"tap": "START", "frames": 2}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "buttons must be a list"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_unknown_button(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_button",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [{"frame": 0, "buttons": ["A", "NOPE"]}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "unsupported button\\(s\\): NOPE"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_out_of_range_axis(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_axis",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [{"frame": 0, "sx": 1.2}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "sx must be between 0.0 and 1.0"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_non_numeric_axis(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_axis",
                    "type": "script",
                    "at": {"frame": 1},
                    "steps": [{"state": {"sx": "right"}, "frames": 1}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "sx must be a number"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_unsorted_entries(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "unsorted_entries",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [
                        {"frame": 2, "buttons": ["A"]},
                        {"frame": 1, "buttons": []},
                    ],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "sorted by nondecreasing frame"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_empty_entries(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "empty_entries",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "entries must be a non-empty list"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_unknown_entry_fields(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_entry_field",
                    "type": "script",
                    "at": {"frame": 1},
                    "entries": [{"frame": 0, "buttonz": ["A"]}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "entry 1 has unsupported field\\(s\\): buttonz"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_unknown_step_fields(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_step_field",
                    "type": "script",
                    "at": {"frame": 1},
                    "steps": [{"tap": ["A"], "framez": 2}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "step 1 has unsupported field\\(s\\): framez"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_ambiguous_steps(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "ambiguous_step",
                    "type": "script",
                    "at": {"frame": 1},
                    "steps": [{"wait": 1, "tap": ["A"]}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "step 1 must define exactly one"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_rejects_unknown_state_fields(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_state_field",
                    "type": "script",
                    "at": {"frame": 1},
                    "steps": [{"state": {"sx": 0.5, "snap": True}}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "state patch has unsupported field\\(s\\): snap"):
            dolphin_agent.validate_scenario(scenario)

    def test_scripted_input_requires_entries_or_steps(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "empty_steps",
                    "type": "script",
                    "at": {"frame": 1},
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "steps must be a non-empty list"):
            dolphin_agent.validate_scenario(scenario)

    def test_guest_write_submission_writes_native_event_manifest(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "normalize_lbcard",
                    "type": "guest_write",
                    "at": {
                        "kind": "stage_select.state",
                        "where": {"menu_key": "training_sss", "confirm": 2},
                    },
                    "writes": [
                        {"address": 2151887640, "value": 1, "size": 4},
                        {"address": 2151887644, "value": 0, "size": 4},
                    ],
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            dolphin_agent.submit_non_input_action(root, control, action)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        self.assertEqual(dolphin_agent.ACTION_BATCH_SCHEMA, payload["schema"])
        self.assertEqual("normalize_lbcard", payload["action_id"])
        self.assertEqual("guest_write", payload["kind"])
        self.assertEqual(
            {
                "type": "event",
                "kind": "stage_select.state",
                "where": {"menu_key": "training_sss", "confirm": 2},
            },
            payload["trigger"],
        )
        self.assertEqual(
            [
                {"address": 2151887640, "value": 1, "size": 4},
                {"address": 2151887644, "value": 0, "size": 4},
            ],
            payload["writes"],
        )

    def test_guest_write_symbol_submission_resolves_offsets_symbol(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "select_slot",
                    "type": "guest_write",
                    "at": {"frame": 12},
                    "writes": [
                        {"symbol": "mnStageSel_804D6CAE", "value": 8, "size": 1},
                    ],
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            offsets = root / "offsets.json"
            offsets.write_text(
                json.dumps(
                    {
                        "symbols": {
                            "mnStageSel_804D6CAE": {
                                "address": 0x804D7CD6,
                            }
                        }
                    }
                )
            )
            dolphin_agent.submit_non_input_action(root, control, action, offsets)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        self.assertEqual(
            [{"address": 0x804D7CD6, "value": 8, "size": 1}],
            payload["writes"],
        )

    def test_guest_write_symbol_submission_resolves_symbol_offset(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "normalize_lbcard",
                    "type": "guest_write",
                    "at": {"frame": 12},
                    "writes": [
                        {"symbol": "lb_80433318", "offset": 4, "value": 0, "size": 4},
                    ],
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            offsets = root / "offsets.json"
            offsets.write_text(
                json.dumps(
                    {
                        "symbols": {
                            "lb_80433318": {
                                "address": 0x80479EB8,
                            }
                        }
                    }
                )
            )
            dolphin_agent.submit_non_input_action(root, control, action, offsets)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        self.assertEqual(
            [{"address": 0x80479EBC, "value": 0, "size": 4}],
            payload["writes"],
        )

    def test_guest_write_address_submission_rejects_offset(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_offset",
                    "type": "guest_write",
                    "at": {"frame": 12},
                    "writes": [
                        {"address": 0x80479EB8, "offset": 4, "value": 0, "size": 4},
                    ],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "offset requires a symbol"):
            dolphin_agent.validate_scenario(scenario)

    def test_guest_write_symbol_submission_requires_offsets(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "select_slot",
                    "type": "guest_write",
                    "at": {"frame": 12},
                    "symbol": "mnStageSel_804D6CAE",
                    "value": 8,
                    "size": 1,
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            with self.assertRaisesRegex(ValueError, "no offsets file"):
                dolphin_agent.submit_non_input_action(root, control, action)

    def test_meta_stage_bundle_action_is_valid(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_meta_sandbox",
                    "type": "meta_stage_bundle",
                    "bundle": ".runtime/artifacts/meta-stages/meta_stage_bundle.grcb",
                    "stage_index": 0,
                    "at": {"frame": 7},
                }
            ]
        }

        action = dolphin_agent.validate_scenario(scenario)[0]

        self.assertEqual("load_meta_sandbox", action.id)
        self.assertEqual("meta_stage_bundle", action.kind)
        self.assertEqual(7, action.resolved_frame)

    def test_meta_stage_bundle_action_accepts_sss_population_options(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_meta_sandbox",
                    "type": "meta_stage_bundle",
                    "bundle": ".runtime/artifacts/meta-stages/meta_stage_bundle.grcb",
                    "stage_index": 0,
                    "populate_sss": True,
                    "sss_start_slot": 2,
                    "sss_physical_stage_id": 36,
                    "at": {"frame": 7},
                }
            ]
        }

        action = dolphin_agent.validate_scenario(scenario)[0]

        self.assertEqual("meta_stage_bundle", action.kind)
        self.assertTrue(action.raw["populate_sss"])
        self.assertEqual(2, action.raw["sss_start_slot"])

    def test_meta_stage_bundle_action_allows_python_resolved_event_trigger(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_meta_sandbox",
                    "type": "meta_stage_bundle",
                    "bundle": ".runtime/artifacts/meta-stages/meta_stage_bundle.grcb",
                    "at": {
                        "kind": "savestate.loaded",
                    },
                }
            ]
        }

        action = dolphin_agent.validate_scenario(scenario)[0]
        event = {
            "kind": "savestate.loaded",
            "frame": 10,
            "payload": {"action_id": "__boot_load_state__"},
        }

        self.assertIsNone(dolphin_agent.native_non_input_trigger(action.trigger))
        self.assertTrue(dolphin_agent.matches_event_trigger(action.trigger, event))

    def test_meta_stage_bundle_action_requires_bundle_path_at_runtime(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_meta_sandbox",
                    "type": "meta_stage_bundle",
                    "bundle": "missing/meta_stage_bundle.grcb",
                    "at": {"frame": 7},
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(FileNotFoundError, "bundle does not exist"):
                dolphin_agent.validate_runtime_action_paths(Path(temp_dir), [action])

    def test_meta_stage_bundle_submission_expands_to_guest_write_manifest(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_meta_sandbox",
                    "type": "meta_stage_bundle",
                    "bundle": "meta_stage_bundle.grcb",
                    "stage_index": 0,
                    "at": {"frame": 7},
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            bundle_path = root / "meta_stage_bundle.grcb"
            offsets_path = root / "offsets.json"
            bundle = sample_meta_stage_bundle()
            bundle_path.write_bytes(bundle)
            offsets_path.write_text(json.dumps(fake_meta_stage_offsets()) + "\n")

            dolphin_agent.submit_non_input_action(root, control, action, offsets_path)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        metadata = payload["meta_stage_bundle"]
        symbols = metadata["symbols"]
        writes = payload["writes"]
        self.assertEqual(dolphin_agent.ACTION_BATCH_SCHEMA, payload["schema"])
        self.assertEqual("load_meta_sandbox", payload["action_id"])
        self.assertEqual("guest_write", payload["kind"])
        self.assertEqual({"type": "frame", "frame": 7}, payload["trigger"])
        self.assertEqual(build_meta_stage_runtime_actions.SCHEMA, metadata["schema"])
        self.assertEqual(0, metadata["stage_index"])
        self.assertEqual(1, metadata["stage_count"])
        self.assertEqual(len(writes), metadata["write_count"])
        self.assertEqual(0, writes[0]["value"])
        self.assertEqual(symbols["grCustomMetaBundleReady"], writes[0]["address"])
        self.assertEqual(0, writes[1]["value"])
        self.assertEqual(symbols["grCustomMetaBundleSize"], writes[1]["address"])
        self.assertEqual(symbols["grCustomMetaBundleBuffer"], writes[2]["address"])
        self.assertEqual(0, writes[-4]["value"])
        self.assertEqual(symbols["grCustomMetaSelectedBundleStageIndex"], writes[-4]["address"])
        self.assertEqual(0, writes[-3]["value"])
        self.assertEqual(symbols["grCustomMetaSelectedBundleStageIndex"] + 1, writes[-3]["address"])
        self.assertEqual(len(bundle), writes[-2]["value"])
        self.assertEqual(symbols["grCustomMetaBundleSize"], writes[-2]["address"])
        self.assertEqual(1, writes[-1]["value"])
        self.assertEqual(symbols["grCustomMetaBundleReady"], writes[-1]["address"])

    def test_meta_stage_bundle_submission_can_populate_sss_metadata(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_meta_sandbox",
                    "type": "meta_stage_bundle",
                    "bundle": "meta_stage_bundle.grcb",
                    "stage_index": 0,
                    "populate_sss": True,
                    "sss_start_slot": 4,
                    "at": {"frame": 7},
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            bundle_path = root / "meta_stage_bundle.grcb"
            offsets_path = root / "offsets.json"
            bundle_path.write_bytes(sample_meta_stage_bundle())
            offsets_path.write_text(json.dumps(fake_meta_stage_offsets()) + "\n")

            dolphin_agent.submit_non_input_action(root, control, action, offsets_path)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        metadata = payload["meta_stage_bundle"]
        symbols = metadata["symbols"]
        writes = payload["writes"]
        writes_by_address = {
            int(write["address"]): int(write["value"])
            for write in writes
        }
        visible_base = symbols["grCustomStageSssVisibleBySlot"]
        route_base = symbols["grCustomStageSssRouteKindBySlot"]
        name_base = symbols["grCustomStageSssNameBySlot"]
        meta_index_base = symbols["grCustomStageMetaStageIndexBySssSlot"]

        self.assertEqual(
            {
                "populated": True,
                "start_slot": 4,
                "physical_stage_id": None,
                "physical_stage_id_mode": "base_template",
                "physical_stage_ids_by_slot": {"4": 36},
                "slot_count": 1,
            },
            metadata["sss"],
        )
        self.assertEqual(0, writes_by_address[visible_base])
        self.assertEqual(2, writes_by_address[visible_base + 4])
        self.assertEqual(0xFF, writes_by_address[route_base])
        self.assertEqual(1, writes_by_address[route_base + 4])
        self.assertEqual(0, writes_by_address[meta_index_base + 4 * 2])
        self.assertEqual(0, writes_by_address[meta_index_base + 4 * 2 + 1])
        name_bytes = bytes(
            writes_by_address[name_base + 4 * 24 + offset]
            for offset in range(len("Meta-Stage Sandbox"))
        )
        self.assertEqual(b"Meta-Stage Sandbox", name_bytes)

    def test_meta_stage_bundle_submission_requires_offsets(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_meta_sandbox",
                    "type": "meta_stage_bundle",
                    "bundle": "meta_stage_bundle.grcb",
                    "stage_index": 0,
                    "at": {"frame": 7},
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            bundle_path = root / "meta_stage_bundle.grcb"
            bundle_path.write_bytes(sample_meta_stage_bundle())

            with self.assertRaisesRegex(ValueError, "requires an offsets file"):
                dolphin_agent.submit_non_input_action(root, control, action)

    def test_fighter_teleport_submission_writes_resolved_match_manifest(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "land_left_platform",
                    "type": "fighter_teleport",
                    "at": {
                        "kind": "match.state",
                        "where": {"scene_key": "training_match", "stage_identity_latched": True},
                        "after_frames": 30,
                    },
                    "port": 1,
                    "x": -57.5,
                    "y": 50,
                    "z": 0,
                    "clear_velocity": True,
                    "set_air": True,
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            action.resolved_frame = 1234
            dolphin_agent.submit_non_input_action(root, control, action)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        self.assertEqual(dolphin_agent.ACTION_BATCH_SCHEMA, payload["schema"])
        self.assertEqual("land_left_platform", payload["action_id"])
        self.assertEqual("fighter_teleport", payload["kind"])
        self.assertEqual(
            {"type": "frame", "frame": 1234},
            payload["trigger"],
        )
        self.assertEqual(1, payload["port"])
        self.assertEqual(-57.5, payload["x"])
        self.assertEqual(50.0, payload["y"])
        self.assertEqual(0.0, payload["z"])
        self.assertIs(payload["clear_velocity"], True)
        self.assertIs(payload["set_air"], True)

    def test_fighter_teleport_can_target_live_stage_platform(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "land_on_motion_platform",
                    "type": "fighter_teleport",
                    "at": {
                        "kind": "match.state",
                        "where": {"scene_key": "training_match"},
                        "after_frames": 30,
                    },
                    "port": 1,
                    "x": -35,
                    "y": 52,
                    "platform_motion_index": 0,
                    "platform_x_offset": 0,
                    "platform_y_offset": 18,
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            action.resolved_frame = 1234
            dolphin_agent.submit_non_input_action(root, control, action)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        self.assertEqual(0, payload["platform_motion_index"])
        self.assertEqual(0.0, payload["platform_x_offset"])
        self.assertEqual(18.0, payload["platform_y_offset"])

    def test_fighter_teleport_can_target_live_collision_line(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "land_on_imported_platform",
                    "type": "fighter_teleport",
                    "at": {"kind": "stage_runtime.state", "after_frames": 15},
                    "port": 1,
                    "x": 0,
                    "y": 70,
                    "platform_line_id": 0,
                    "platform_x_offset": 2,
                    "platform_y_offset": 18,
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            action.resolved_frame = 1234
            dolphin_agent.submit_non_input_action(root, control, action)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())

        self.assertEqual(0, payload["platform_line_id"])
        self.assertEqual(2.0, payload["platform_x_offset"])
        self.assertEqual(18.0, payload["platform_y_offset"])

    def test_fighter_teleport_accepts_expanded_shaped_collision_arena(self) -> None:
        for line in (2158, 11519):
            with self.subTest(line=line):
                payload = dolphin_agent.normalize_fighter_teleport(
                    "shaped_floor", {"x": 0, "y": 0, "platform_line_id": line}
                )
                self.assertEqual(payload["platform_line_id"], line)
        for line in (-1, 11520):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, "0..11519"):
                dolphin_agent.normalize_fighter_teleport(
                    "outside_pool", {"x": 0, "y": 0, "platform_line_id": line}
                )

    def test_fighter_teleport_rejects_two_platform_targets(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "ambiguous_platform",
                    "type": "fighter_teleport",
                    "at": {"frame": 10},
                    "port": 1,
                    "x": 0,
                    "y": 70,
                    "platform_motion_index": 0,
                    "platform_line_id": 0,
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "cannot target both"):
            dolphin_agent.validate_scenario(scenario)

    def test_fighter_teleport_requires_finite_coordinates(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_teleport",
                    "type": "fighter_teleport",
                    "at": {"frame": 12},
                    "x": float("nan"),
                    "y": 12,
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "finite number"):
            dolphin_agent.validate_scenario(scenario)

    def test_guest_write_singleton_requires_address_and_value(self) -> None:
        scenario = {
            "actions": [
                {"id": "bad_write", "type": "guest_write", "at": {"frame": 1}, "address": 1}
            ]
        }

        with self.assertRaisesRegex(ValueError, "address.*value"):
            dolphin_agent.validate_scenario(scenario)

    def test_guest_write_entries_require_address_and_value(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_write",
                    "type": "guest_write",
                    "at": {"frame": 1},
                    "writes": [{"address": 1}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "entry 1.*address.*value"):
            dolphin_agent.validate_scenario(scenario)

    def test_guest_write_entries_require_integer_fields(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_write",
                    "type": "guest_write",
                    "at": {"frame": 1},
                    "writes": [{"address": 1, "value": "not-an-int"}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "entry 1 value must be an integer"):
            dolphin_agent.validate_scenario(scenario)

    def test_guest_write_entries_reject_float_addresses(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_write",
                    "type": "guest_write",
                    "at": {"frame": 1},
                    "writes": [{"address": 1.9, "value": 0}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "entry 1 address must be an integer"):
            dolphin_agent.validate_scenario(scenario)

    def test_guest_write_entries_reject_bool_values(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_write",
                    "type": "guest_write",
                    "at": {"frame": 1},
                    "writes": [{"address": 1, "value": True}],
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "entry 1 value must be an integer"):
            dolphin_agent.validate_scenario(scenario)

    def test_guest_write_entries_reject_values_outside_dolphin_widths(self) -> None:
        bad_writes = [
            ({"address": 0x1_0000_0000, "value": 0}, "address exceeds u32"),
            ({"address": 1, "value": 0x100, "size": 1}, "value exceeds u8"),
            ({"address": 1, "value": 0x1_0000_0000, "size": 4}, "value exceeds u32"),
        ]
        for write, message in bad_writes:
            with self.subTest(write=write):
                scenario = {
                    "actions": [
                        {
                            "id": "bad_write",
                            "type": "guest_write",
                            "at": {"frame": 1},
                            "writes": [write],
                        }
                    ]
                }

                with self.assertRaisesRegex(ValueError, message):
                    dolphin_agent.validate_scenario(scenario)

    def test_video_start_rejects_unknown_mode(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "bad_video",
                    "type": "video_start",
                    "mode": "frames",
                    "at": {"frame": 1},
                }
            ]
        }

        with self.assertRaisesRegex(ValueError, "mode must be one of"):
            dolphin_agent.validate_scenario(scenario)

    def test_video_start_images_submission_writes_directory_manifest(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "capture_frames",
                    "type": "video_start",
                    "mode": "images",
                    "path": ".runtime/artifacts/frame_dump",
                    "at": {"frame": 12},
                },
                {"id": "stop_frames", "type": "video_stop", "at": {"frame": 30}},
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            dolphin_agent.submit_non_input_action(root, control, action)
            manifest_path = next((control / "actions.d").glob("*.json"))
            payload = json.loads(manifest_path.read_text())
            output_path = Path(payload["path"])
            output_is_dir = output_path.is_dir()

        self.assertEqual(dolphin_agent.ACTION_BATCH_SCHEMA, payload["schema"])
        self.assertEqual("capture_frames", payload["action_id"])
        self.assertEqual("video_start", payload["kind"])
        self.assertEqual({"type": "frame", "frame": 12}, payload["trigger"])
        self.assertEqual("images", payload["mode"])
        self.assertEqual("avi", payload["format"])
        self.assertTrue(output_is_dir)

    def test_resolve_iso_prefers_clean_rev2_over_stale_stage_editor_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            stale_custom = root / "stage-editor/output/CustomMelee.iso"
            clean_rev2 = root / "iso/Super Smash Bros. Melee (USA) (En,Ja) (Rev 2).iso"
            stale_custom.parent.mkdir(parents=True)
            stale_custom.write_text("")
            write_test_disc_image(clean_rev2)

            resolved = dolphin_agent.resolve_iso(root)

        self.assertEqual(clean_rev2.resolve(), resolved)

    def test_resolve_iso_discovers_arbitrarily_named_rev2_iso(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            clean_rev2 = root / "iso/my-clean-disc.iso"
            write_test_disc_image(clean_rev2)

            with mock.patch.dict(dolphin_agent.os.environ, {}, clear=True):
                resolved = dolphin_agent.resolve_iso(root)

        self.assertEqual(clean_rev2.resolve(), resolved)

    def test_resolve_iso_selects_only_valid_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            valid = root / "iso/valid.iso"
            write_test_disc_image(valid)
            write_test_disc_image(root / "iso/wrong-revision.iso", revision=1)
            write_test_disc_image(root / "iso/wrong-game.iso", game_id=b"GM8E01")

            with mock.patch.dict(dolphin_agent.os.environ, {}, clear=True):
                resolved = dolphin_agent.resolve_iso(root)

        self.assertEqual(valid.resolve(), resolved)

    def test_resolve_iso_reports_multiple_valid_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "iso/first.iso"
            second = root / "iso/second.iso"
            write_test_disc_image(first)
            write_test_disc_image(second)

            with (
                mock.patch.dict(dolphin_agent.os.environ, {}, clear=True),
                self.assertRaises(FileNotFoundError) as error,
            ):
                dolphin_agent.resolve_iso(root)

        message = str(error.exception)
        self.assertIn("Multiple valid Melee Rev 2 ISOs", message)
        self.assertIn(str(first.resolve()), message)
        self.assertIn(str(second.resolve()), message)
        self.assertIn("--iso", message)

    def test_resolve_iso_requires_explicit_override_to_exist(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            clean_rev2 = root / "iso/Super Smash Bros. Melee (USA) (En,Ja) (Rev 2).iso"
            missing = root / "missing.iso"
            clean_rev2.parent.mkdir(parents=True)
            clean_rev2.write_text("")

            with self.assertRaisesRegex(FileNotFoundError, "Explicit ISO does not exist"):
                dolphin_agent.resolve_iso(root, str(missing))

    def test_resolve_iso_accepts_env_clean_rev2_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            env_iso = root / "external/Super Smash Bros. Melee (USA) (En,Ja) (Rev 2).iso"
            env_iso.parent.mkdir(parents=True)
            env_iso.write_text("")

            with mock.patch.dict(
                dolphin_agent.os.environ,
                {"MELEE_STAGE_BUILDER_ISO": str(env_iso)},
                clear=False,
            ):
                resolved = dolphin_agent.resolve_iso(root)

        self.assertEqual(env_iso.resolve(), resolved)

    def test_resolve_dolphin_does_not_default_to_build_local(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            build_local = root / "dolphin-emu/build-local/Binaries/dolphin-emu-nogui"
            build_local.parent.mkdir(parents=True)
            build_local.write_text("")

            with self.assertRaisesRegex(FileNotFoundError, "Dolphin binary"):
                dolphin_agent.resolve_dolphin(root)

            resolved = dolphin_agent.resolve_dolphin(root, str(build_local))

        self.assertEqual(build_local.resolve(), resolved)

    def test_resolve_dolphin_does_not_default_to_gui_binary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            gui_binary = root / "dolphin-emu/build-agent/Binaries/dolphin-emu"
            gui_binary.parent.mkdir(parents=True)
            gui_binary.write_text("")

            with self.assertRaisesRegex(FileNotFoundError, "Dolphin binary"):
                dolphin_agent.resolve_dolphin(root)

            resolved = dolphin_agent.resolve_dolphin(root, str(gui_binary))

        self.assertEqual(gui_binary.resolve(), resolved)

    def test_resolve_dolphin_requires_explicit_override_to_exist(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            build_agent = root / "dolphin-emu/build-agent/Binaries/dolphin-emu-nogui"
            missing = root / "missing-dolphin"
            build_agent.parent.mkdir(parents=True)
            build_agent.write_text("")

            with self.assertRaisesRegex(FileNotFoundError, "Explicit Dolphin binary does not exist"):
                dolphin_agent.resolve_dolphin(root, str(missing))

    def test_resolve_dolphin_accepts_app_bundle_override(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = root / "Dolphin.app"
            executable = app / "Contents/MacOS/Dolphin"
            executable.parent.mkdir(parents=True)
            executable.write_text("")

            resolved = dolphin_agent.resolve_dolphin(root, str(app))

        self.assertEqual(executable.resolve(), resolved)

    def test_resolve_dolphin_rejects_app_bundle_without_executable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = root / "Dolphin.app"
            (app / "Contents/MacOS").mkdir(parents=True)

            with self.assertRaisesRegex(
                FileNotFoundError,
                "Explicit Dolphin app has no executable",
            ):
                dolphin_agent.resolve_dolphin(root, str(app))

    def test_build_launch_command_only_passes_platform_to_nogui_binary(self) -> None:
        root = Path("/tmp/runtime")
        iso = Path("/tmp/game.iso")

        nogui = dolphin_agent.build_launch_command(
            dolphin=Path("dolphin-emu-nogui"),
            iso=iso,
            user=root,
            platform="headless",
            extra_config=[],
        )
        gui = dolphin_agent.build_launch_command(
            dolphin=Path("/Applications/Dolphin.app/Contents/MacOS/Dolphin"),
            iso=iso,
            user=root,
            platform="macos",
            extra_config=[],
        )
        qt = dolphin_agent.build_launch_command(
            dolphin=Path("DolphinQt"),
            iso=iso,
            user=root,
            platform="macos",
            extra_config=[],
        )

        self.assertIn("--platform=headless", nogui)
        self.assertNotIn("--platform=macos", gui)
        self.assertNotIn("--platform=macos", qt)

    def test_build_launch_command_collapses_duplicate_config_keys_to_final_value(self) -> None:
        command = dolphin_agent.build_launch_command(
            dolphin=Path("/Applications/Dolphin.app/Contents/MacOS/Dolphin"),
            iso=Path("/tmp/game.iso"),
            user=Path("/tmp/runtime"),
            platform="macos",
            extra_config=[
                "Main.DSP.Backend=No Audio Output",
                "Main.DSP.Volume=0",
                "Main.DSP.Muted=True",
                "Main.DSP.Backend=Cubeb",
                "Main.DSP.Volume=100",
                "Main.DSP.Muted=False",
            ],
        )

        overrides = [
            command[index + 1]
            for index, value in enumerate(command)
            if value == "-C"
        ]
        self.assertEqual(
            [
                "Dolphin.DSP.Backend=Cubeb",
                "Dolphin.DSP.Volume=100",
                "Dolphin.DSP.Muted=False",
            ],
            overrides,
        )

    def test_audio_suppression_report_uses_effective_last_write_wins_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            dolphin_ini = Path(temp_dir) / "Dolphin.ini"
            dolphin_ini.write_text(dolphin_agent.DOLPHIN_INI_TEMPLATE)

            report = dolphin_agent.audio_suppression_report(
                config_overrides=[
                    *dolphin_agent.DEFAULT_DOLPHIN_CONFIG_OVERRIDES,
                    "Dolphin.DSP.Backend=CoreAudio",
                ],
                dolphin_ini=dolphin_ini,
            )

        self.assertFalse(report["ok"])
        self.assertEqual(
            {"expected": "No Audio Output", "actual": "CoreAudio"},
            report["wrong_effective_launch_overrides"]["Dolphin.DSP.Backend"],
        )
        self.assertIn(
            "effective audio launch override",
            "\n".join(report["failures"]),
        )

    def test_launch_profile_not_comparable_when_audio_override_reenables_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = dolphin_agent.ensure_runtime(root)
            iso = root / "game.iso"
            iso.write_bytes(b"GALE01")
            dolphin = write_fake_dolphin(root, "time.sleep(10)")

            profile = dolphin_agent.dolphin_launch_profile(
                runner="run-scenario",
                command=[],
                iso=iso,
                dolphin=dolphin,
                offsets=None,
                runtime=runtime,
                platform="headless",
                input_profile="pipe",
                load_state=None,
                config_overrides=[
                    *dolphin_agent.DEFAULT_DOLPHIN_CONFIG_OVERRIDES,
                    "Dolphin.DSP.Muted=False",
                ],
            )

        self.assertFalse(profile["audio_suppression"]["ok"])
        self.assertFalse(profile["harness_comparable"])
        self.assertIn(
            "audio suppression is not effective",
            profile["manual_headless_comparability"]["failures"],
        )

    def test_dolphin_binary_preflight_rejects_stock_or_stale_agent_binary(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "wait_for_slot",
                    "type": "stop",
                    "at": {
                        "kind": "match.state",
                        "where": {
                            "scene_key": "training_match",
                            "custom_stage_sss_slot": 4,
                        },
                    },
                }
            ]
        }
        actions = dolphin_agent.validate_scenario(scenario)

        with tempfile.TemporaryDirectory() as temp_dir:
            stale = Path(temp_dir) / "DolphinQt"
            stale.write_bytes(
                b"MELEE_DOLPHIN_CONTROL_DIR\0"
                b"MELEE_DOLPHIN_OFFSETS\0"
                b"agent.launch.context\0"
                b"melee.dolphin.telemetry/v1\0"
                b"scene_key\0"
            )

            with self.assertRaisesRegex(RuntimeError, "custom_stage_sss_slot"):
                dolphin_agent.validate_dolphin_binary_supports_actions(stale, actions)

    def test_dolphin_binary_preflight_accepts_required_event_fields(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "wait_for_slot",
                    "type": "stop",
                    "at": {
                        "kind": "match.state",
                        "where": {
                            "scene_key": "training_match",
                            "custom_stage_sss_slot": 4,
                        },
                    },
                }
            ]
        }
        actions = dolphin_agent.validate_scenario(scenario)

        with tempfile.TemporaryDirectory() as temp_dir:
            binary = Path(temp_dir) / "dolphin-emu-nogui"
            binary.write_bytes(
                b"MELEE_DOLPHIN_CONTROL_DIR\0"
                b"MELEE_DOLPHIN_OFFSETS\0"
                b"agent.launch.context\0"
                b"melee.dolphin.telemetry/v1\0"
                b"match.state\0"
                b"scene_key\0"
                b"custom_stage_sss_slot\0"
            )

            dolphin_agent.validate_dolphin_binary_supports_actions(binary, actions)

    def test_resolve_offsets_uses_explicit_or_iso_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "decomp_main_dol.iso"
            sidecar = root / "decomp_main_dol.iso.offsets.json"
            explicit = root / "explicit-offsets.json"
            missing = root / "missing-offsets.json"
            iso.write_text("")
            sidecar.write_text("{}")
            explicit.write_text("{}")

            self.assertEqual(sidecar.resolve(), dolphin_agent.resolve_offsets(iso))
            self.assertEqual(explicit.resolve(), dolphin_agent.resolve_offsets(iso, str(explicit)))
            with self.assertRaisesRegex(FileNotFoundError, "Explicit offsets file does not exist"):
                dolphin_agent.resolve_offsets(iso, str(missing))

    def test_launch_package_summary_guard_records_selected_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "package.iso"
            offsets = root / "package.iso.offsets.json"
            summary = root / "package.summary.json"
            iso.write_bytes(b"package iso")
            offsets.write_text("{}")
            write_launch_package_summary(summary, iso=iso, offsets=offsets)

            guard = dolphin_agent.validate_launch_package_summary(
                summary,
                iso=iso,
                offsets=offsets,
            )

        self.assertTrue(guard["ok"])
        self.assertEqual(str(summary.resolve()), guard["path"])
        self.assertEqual(str(iso.resolve()), guard["selected_iso"]["path"])
        self.assertEqual(str(offsets.resolve()), guard["selected_offsets"]["path"])
        self.assertEqual(guard["build_id"], guard["actual_build_id"])

    def test_launch_package_summary_guard_rejects_offsets_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "package.iso"
            expected_offsets = root / "package.iso.offsets.json"
            selected_offsets = root / "other.offsets.json"
            summary = root / "package.summary.json"
            iso.write_bytes(b"package iso")
            expected_offsets.write_text("{}")
            selected_offsets.write_text("{}")
            write_launch_package_summary(summary, iso=iso, offsets=expected_offsets)

            with self.assertRaisesRegex(RuntimeError, "selected offsets .*do not match"):
                dolphin_agent.validate_launch_package_summary(
                    summary,
                    iso=iso,
                    offsets=selected_offsets,
                )

    def test_launch_package_summary_guard_auto_discovers_runtime_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "package.iso"
            offsets = root / "package.iso.offsets.json"
            summary = root / "package.summary.json"
            iso.write_bytes(b"package iso")
            offsets.write_text("{}")
            write_launch_package_summary(summary, iso=iso, offsets=offsets)

            guard = dolphin_agent.launch_package_summary_guard(
                root=root,
                explicit_value=None,
                iso=iso,
                offsets=offsets,
            )

        assert guard is not None
        self.assertTrue(guard["ok"])
        self.assertTrue(guard["auto_discovered"])
        self.assertEqual(str(summary.resolve()), guard["path"])
        self.assertIn(str(summary.resolve()), guard["candidate_paths"])

    def test_launch_package_summary_guard_skips_single_stage_summary_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "moving_platform_demo.iso"
            offsets = root / "moving_platform_demo.iso.offsets.json"
            summary = root / "moving_platform_demo.summary.json"
            iso.write_bytes(b"single stage iso")
            offsets.write_text("{}")
            summary.write_text(
                json.dumps({"schema": dolphin_agent.build_stage_iso.SINGLE_STAGE_BUILD_SCHEMA})
            )

            guard = dolphin_agent.launch_package_summary_guard(
                root=root,
                explicit_value=None,
                iso=iso,
                offsets=offsets,
            )

        self.assertIsNone(guard)

    def test_launch_package_summary_guard_skips_meta_runtime_manifest_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "meta_stage_decomp_main_dol.iso"
            offsets = root / "meta_stage_decomp_main_dol.iso.offsets.json"
            manifest = root / "meta_stage_decomp_main_dol.iso.manifest.json"
            iso.write_bytes(b"meta runtime iso")
            offsets.write_text("{}")
            manifest.write_text(
                json.dumps({"schema": "melee.stage_builder.meta_runtime_iso/v1"})
            )

            guard = dolphin_agent.launch_package_summary_guard(
                root=root,
                explicit_value=None,
                iso=iso,
                offsets=offsets,
            )

        self.assertIsNone(guard)

    def test_launch_package_summary_guard_auto_discovers_iso_manifest_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "package.iso"
            offsets = root / "package.iso.offsets.json"
            manifest = root / "package.iso.manifest.json"
            iso.write_bytes(b"package iso")
            offsets.write_text("{}")
            write_launch_package_summary(manifest, iso=iso, offsets=offsets)

            guard = dolphin_agent.launch_package_summary_guard(
                root=root,
                explicit_value=None,
                iso=iso,
                offsets=offsets,
            )

        assert guard is not None
        self.assertTrue(guard["ok"])
        self.assertTrue(guard["auto_discovered"])
        self.assertEqual(str(manifest.resolve()), guard["path"])

    def test_event_stream_preserves_partial_json_line(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "events.jsonl"
            stream = dolphin_agent.EventStream(path)
            path.write_text('{"kind": "partial"')

            first_poll = stream.poll()
            with path.open("a") as handle:
                handle.write(', "frame": 12, "payload": {}}\n')
            second_poll = stream.poll()

        self.assertEqual([], first_poll)
        self.assertEqual([{"kind": "partial", "frame": 12, "payload": {}}], second_poll)

    def test_action_id_bound_completion_rejects_unidentified_event(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "normalize_lbcard",
                    "type": "guest_write",
                    "at": {"frame": 1},
                    "writes": [{"address": 2151887640, "value": 1}],
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        self.assertFalse(
            dolphin_agent.action_matches_completion_event(
                Path.cwd(), action, {"kind": "guest_memory.poked", "payload": {}}
            )
        )
        self.assertFalse(
            dolphin_agent.action_matches_completion_event(
                Path.cwd(),
                action,
                {"kind": "guest_memory.poked", "payload": {"action_id": "other"}},
            )
        )
        self.assertTrue(
            dolphin_agent.action_matches_completion_event(
                Path.cwd(),
                action,
                {"kind": "guest_memory.poked", "payload": {"action_id": "normalize_lbcard"}},
            )
        )

    def test_screenshot_completion_requires_saved_event_and_materialized_file(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "capture",
                    "type": "screenshot",
                    "path": ".runtime/artifacts/shot.png",
                    "at": {"frame": 1},
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            dolphin_agent.submit_non_input_action(root, control, action)
            shot_path = dolphin_agent.expected_action_output_path(root, action)
            assert shot_path is not None
            saved_event = {"kind": "screenshot.saved", "payload": {"path": str(shot_path)}}
            requested_event = {"kind": "screenshot.requested", "payload": {"path": str(shot_path)}}

            self.assertFalse(
                dolphin_agent.action_matches_completion_event(root, action, requested_event)
            )
            self.assertFalse(dolphin_agent.action_matches_completion_event(root, action, saved_event))
            shot_path.write_bytes(b"png")
            self.assertTrue(dolphin_agent.action_matches_completion_event(root, action, saved_event))

    def test_savestate_completion_requires_saved_event_and_materialized_file(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "save_fixture",
                    "type": "savestate",
                    "path": ".runtime/artifacts/state.sav",
                    "at": {"frame": 1},
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            dolphin_agent.submit_non_input_action(root, control, action)
            state_path = dolphin_agent.expected_action_output_path(root, action)
            assert state_path is not None
            saved_event = {
                "kind": "savestate.saved",
                "payload": {"action_id": "save_fixture", "path": str(state_path)},
            }

            self.assertFalse(dolphin_agent.action_matches_completion_event(root, action, saved_event))
            state_path.write_bytes(b"state")
            self.assertTrue(dolphin_agent.action_matches_completion_event(root, action, saved_event))

    def test_load_state_failure_event_matches_action(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_fixture",
                    "type": "load_state",
                    "path": ".runtime/artifacts/state.sav",
                    "at": {"frame": 1},
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            state_path = (root / ".runtime/artifacts/state.sav").resolve()
            event = {
                "kind": "savestate.load_failed",
                "payload": {"action_id": "load_fixture", "path": str(state_path)},
            }
            other_event = {
                "kind": "savestate.load_failed",
                "payload": {"action_id": "other", "path": str(state_path)},
            }
            path_only_event = {
                "kind": "savestate.load_failed",
                "payload": {"path": str(state_path)},
            }

            self.assertTrue(dolphin_agent.action_matches_failure_event(root, action, event))
            self.assertFalse(dolphin_agent.action_matches_failure_event(root, action, other_event))
            self.assertFalse(
                dolphin_agent.action_matches_failure_event(root, action, path_only_event)
            )

    def test_load_state_completion_event_requires_action_id(self) -> None:
        scenario = {
            "actions": [
                {
                    "id": "load_fixture",
                    "type": "load_state",
                    "path": ".runtime/artifacts/state.sav",
                    "at": {"frame": 1},
                }
            ]
        }
        action = dolphin_agent.validate_scenario(scenario)[0]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir).resolve()
            state_path = (root / ".runtime/artifacts/state.sav").resolve()
            event = {
                "kind": "savestate.loaded",
                "payload": {"action_id": "load_fixture", "path": str(state_path)},
            }
            path_only_event = {
                "kind": "savestate.loaded",
                "payload": {"path": str(state_path)},
            }

            self.assertTrue(dolphin_agent.action_matches_completion_event(root, action, event))
            self.assertFalse(
                dolphin_agent.action_matches_completion_event(root, action, path_only_event)
            )

    def test_run_scenario_missing_file_does_not_prepare_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            args = SimpleNamespace(
                scenario=str(root / "missing.json"),
                iso=None,
                dolphin=None,
                load_state=None,
                platform="headless",
                timeout=1.0,
            )
            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent, "ensure_runtime") as ensure_runtime,
            ):
                with self.assertRaises(FileNotFoundError):
                    dolphin_agent.run_scenario(args)

            ensure_runtime.assert_not_called()
            self.assertFalse((root / ".runtime").exists())

    def test_run_scenario_reports_dolphin_crash_with_logs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scenario = root / "scenario.json"
            iso = root / "game.iso"
            scenario.write_text(
                json.dumps(
                    {
                        "actions": [
                            {"id": "late_stop", "type": "stop", "at": {"frame": 999999}}
                        ]
                    }
                )
            )
            iso.write_bytes(b"GALE01")
            dolphin = write_fake_dolphin(
                root,
                "\n".join(
                    [
                        "sys.stdout.write('booting test\\n')",
                        "sys.stdout.flush()",
                        "sys.stderr.write('test failed\\n')",
                        "sys.stderr.flush()",
                        "sys.exit(42)",
                    ]
                ),
            )
            args = SimpleNamespace(
                scenario=str(scenario),
                iso=str(iso),
                dolphin=str(dolphin),
                load_state=None,
                offsets=None,
                platform="headless",
                timeout=1.0,
            )
            stdout = io.StringIO()
            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                contextlib.redirect_stdout(stdout),
            ):
                result = dolphin_agent.run_scenario(args)

            output = json.loads(stdout.getvalue())
            persisted = json.loads(
                (root / ".runtime/artifacts/last_scenario_result.json").read_text()
            )
            self.assertEqual(1, result)
            self.assertEqual("dolphin_exited", output["status"])
            self.assertTrue(Path(output["result_path"]).is_file())
            self.assertEqual(
                output,
                json.loads(Path(output["result_path"]).read_text()),
            )
            self.assertEqual(42, output["dolphin_process"]["returncode"])
            self.assertIn("booting test", output["dolphin_process"]["stdout_tail"])
            self.assertIn("test failed", output["dolphin_process"]["stderr_tail"])
            self.assertEqual(output, persisted)
            launch_profile = output["dolphin_process"]["launch_profile"]
            self.assertEqual(dolphin_agent.DOLPHIN_LAUNCH_PROFILE_SCHEMA, launch_profile["schema"])
            self.assertEqual("run-scenario", launch_profile["runner"])
            self.assertEqual("pipe", launch_profile["input_profile"])
            self.assertEqual(str(iso.resolve()), launch_profile["iso"]["path"])
            self.assertEqual(str(dolphin.resolve()), launch_profile["dolphin_binary"]["path"])
            self.assertTrue(launch_profile["dolphin_binary"]["agent_marker_check"]["ok"])
            self.assertTrue(launch_profile["audio_suppression"]["ok"])
            self.assertEqual(
                str(root / ".runtime/dolphin-user"),
                launch_profile["runtime_dirs"]["user_dir"],
            )
            self.assertEqual(
                str((root / ".runtime/dolphin-user/Config/Dolphin.ini").resolve()),
                launch_profile["runtime_config"]["dolphin_ini"]["path"],
            )

    def test_run_scenario_uses_boot_package_summary_guard_in_launch_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scenario = root / "scenario.json"
            iso = root / "package.iso"
            offsets = root / "package.iso.offsets.json"
            summary = root / "package.summary.json"
            iso.write_bytes(b"package iso")
            offsets.write_text("{}")
            write_launch_package_summary(summary, iso=iso, offsets=offsets)
            scenario.write_text(
                json.dumps(
                    {
                        "boot": {"package_summary": "package.summary.json"},
                        "actions": [
                            {"id": "late_stop", "type": "stop", "at": {"frame": 999999}}
                        ],
                    }
                )
            )
            dolphin = write_fake_dolphin(root, "sys.exit(42)")
            args = SimpleNamespace(
                scenario=str(scenario),
                iso=str(iso),
                dolphin=str(dolphin),
                load_state=None,
                offsets=None,
                package_summary=None,
                platform="headless",
                timeout=1.0,
            )
            stdout = io.StringIO()

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                contextlib.redirect_stdout(stdout),
            ):
                result = dolphin_agent.run_scenario(args)

            output = json.loads(stdout.getvalue())
            guard = output["dolphin_process"]["launch_profile"]["package_summary_guard"]

        self.assertEqual(1, result)
        self.assertEqual("dolphin_exited", output["status"])
        self.assertTrue(guard["ok"])
        self.assertEqual(str(summary.resolve()), guard["path"])
        self.assertEqual(str(iso.resolve()), guard["selected_iso"]["path"])
        self.assertEqual(str(offsets.resolve()), guard["selected_offsets"]["path"])

    def test_run_scenario_auto_discovers_package_summary_guard(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scenario = root / "scenario.json"
            iso = root / "package.iso"
            offsets = root / "package.iso.offsets.json"
            summary = root / "package.summary.json"
            iso.write_bytes(b"package iso")
            offsets.write_text("{}")
            write_launch_package_summary(summary, iso=iso, offsets=offsets)
            scenario.write_text(
                json.dumps(
                    {
                        "actions": [
                            {"id": "late_stop", "type": "stop", "at": {"frame": 999999}}
                        ],
                    }
                )
            )
            dolphin = write_fake_dolphin(root, "sys.exit(42)")
            args = SimpleNamespace(
                scenario=str(scenario),
                iso=str(iso),
                dolphin=str(dolphin),
                load_state=None,
                offsets=None,
                package_summary=None,
                platform="headless",
                timeout=1.0,
            )
            stdout = io.StringIO()

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                contextlib.redirect_stdout(stdout),
            ):
                result = dolphin_agent.run_scenario(args)

            output = json.loads(stdout.getvalue())
            guard = output["dolphin_process"]["launch_profile"]["package_summary_guard"]

        self.assertEqual(1, result)
        self.assertTrue(guard["ok"])
        self.assertTrue(guard["auto_discovered"])
        self.assertEqual(str(summary.resolve()), guard["path"])

    def test_run_scenario_package_summary_mismatch_fails_before_popen(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scenario = root / "scenario.json"
            selected_iso = root / "selected.iso"
            selected_offsets = root / "selected.iso.offsets.json"
            expected_iso = root / "expected.iso"
            expected_offsets = root / "expected.iso.offsets.json"
            summary = root / "package.summary.json"
            selected_iso.write_bytes(b"selected iso")
            selected_offsets.write_text("{}")
            expected_iso.write_bytes(b"expected iso")
            expected_offsets.write_text("{}")
            write_launch_package_summary(summary, iso=expected_iso, offsets=expected_offsets)
            scenario.write_text(json.dumps({"actions": []}))
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                scenario=str(scenario),
                iso=str(selected_iso),
                dolphin=str(dolphin),
                load_state=None,
                offsets=str(selected_offsets),
                package_summary=str(summary),
                platform="headless",
                timeout=1.0,
            )

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent, "ensure_runtime") as ensure_runtime,
                mock.patch.object(dolphin_agent.subprocess, "Popen") as popen,
            ):
                with self.assertRaisesRegex(RuntimeError, "invalid launch package summary"):
                    dolphin_agent.run_scenario(args)

        popen.assert_not_called()
        ensure_runtime.assert_not_called()

    def test_run_scenario_auto_discovered_package_summary_mismatch_fails_before_popen(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scenario = root / "scenario.json"
            selected_iso = root / "package.iso"
            selected_offsets = root / "package.iso.offsets.json"
            expected_iso = root / "expected.iso"
            expected_offsets = root / "expected.iso.offsets.json"
            summary = root / "package.summary.json"
            selected_iso.write_bytes(b"selected iso")
            selected_offsets.write_text("{}")
            expected_iso.write_bytes(b"expected iso")
            expected_offsets.write_text("{}")
            write_launch_package_summary(summary, iso=expected_iso, offsets=expected_offsets)
            scenario.write_text(json.dumps({"actions": []}))
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                scenario=str(scenario),
                iso=str(selected_iso),
                dolphin=str(dolphin),
                load_state=None,
                offsets=str(selected_offsets),
                package_summary=None,
                platform="headless",
                timeout=1.0,
            )

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent, "ensure_runtime") as ensure_runtime,
                mock.patch.object(dolphin_agent.subprocess, "Popen") as popen,
            ):
                with self.assertRaisesRegex(RuntimeError, "invalid launch package summary"):
                    dolphin_agent.run_scenario(args)

        popen.assert_not_called()
        ensure_runtime.assert_not_called()

    def test_run_scenario_reports_timeout_with_process_summary(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scenario = root / "scenario.json"
            iso = root / "game.iso"
            scenario.write_text(
                json.dumps(
                    {
                        "timeout_seconds": 1.0,
                        "actions": [
                            {"id": "late_stop", "type": "stop", "at": {"frame": 999999}}
                        ],
                    }
                )
            )
            iso.write_bytes(b"GALE01")
            dolphin = write_fake_dolphin(
                root,
                "sys.stdout.write('still alive\\n'); sys.stdout.flush(); time.sleep(10)",
            )
            args = SimpleNamespace(
                scenario=str(scenario),
                iso=str(iso),
                dolphin=str(dolphin),
                load_state=None,
                offsets=None,
                platform="headless",
                timeout=1.0,
            )
            stdout = io.StringIO()
            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                contextlib.redirect_stdout(stdout),
            ):
                result = dolphin_agent.run_scenario(args)

            output = json.loads(stdout.getvalue())
            self.assertEqual(1, result)
            self.assertEqual("timeout", output["status"])
            self.assertTrue(Path(output["result_path"]).is_file())
            self.assertTrue(output["dolphin_process"]["timed_out"])
            self.assertTrue(output["dolphin_process"]["terminated_by_harness"])
            self.assertIn("still alive", output["dolphin_process"]["stdout_tail"])

    def test_run_scenario_allows_in_flight_native_action_completion_grace(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            scenario = root / "scenario.json"
            iso = root / "game.iso"
            scenario.write_text(
                json.dumps(
                    {
                        "timeout_seconds": 1.0,
                        "completion_grace_seconds": 5.0,
                        "actions": [
                            {
                                "id": "success_stop",
                                "type": "stop",
                                "at": {"event": "scene.title"},
                            }
                        ],
                    }
                )
            )
            iso.write_bytes(b"GALE01")
            dolphin = write_fake_dolphin(
                root,
                "\n".join(
                    [
                        "import glob, json, os",
                        "control = os.environ['MELEE_DOLPHIN_CONTROL_DIR']",
                        "events = os.path.join(control, 'events.jsonl')",
                        "actions = os.path.join(control, 'actions.d')",
                        "def emit(kind, frame, payload=None):",
                        "    with open(events, 'a') as handle:",
                        "        handle.write(json.dumps({'kind': kind, 'frame': frame, 'payload': payload or {}}) + '\\n')",
                        "emit('scene.title', 1)",
                        "while not glob.glob(os.path.join(actions, '*.json')):",
                        "    time.sleep(0.01)",
                        "time.sleep(1.1)",
                        "emit('emulation.stop_requested', 2, {'action_id': 'success_stop'})",
                        "time.sleep(10)",
                    ]
                ),
            )
            real_popen = subprocess.Popen
            events_path = root / ".runtime/control/events.jsonl"

            def popen_after_trigger(
                *popen_args: object,
                **popen_kwargs: object,
            ) -> subprocess.Popen[bytes]:
                process = real_popen(*popen_args, **popen_kwargs)
                trigger_deadline = time.monotonic() + 10.0
                while time.monotonic() < trigger_deadline:
                    if events_path.is_file() and "scene.title" in events_path.read_text():
                        return process
                    time.sleep(0.01)
                process.terminate()
                self.fail("fake Dolphin did not emit scene.title before the test deadline")

            args = SimpleNamespace(
                scenario=str(scenario),
                iso=str(iso),
                dolphin=str(dolphin),
                load_state=None,
                offsets=None,
                platform="headless",
                timeout=1.0,
            )
            stdout = io.StringIO()
            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(
                    dolphin_agent.subprocess,
                    "Popen",
                    side_effect=popen_after_trigger,
                ),
                contextlib.redirect_stdout(stdout),
            ):
                result = dolphin_agent.run_scenario(args)

            output = json.loads(stdout.getvalue())
            self.assertEqual(0, result)
            self.assertEqual("ok", output["status"])
            self.assertFalse(output["dolphin_process"]["timed_out"])
            self.assertEqual(
                "completed",
                output["dolphin_process"]["exit_reason"],
            )
            self.assertTrue(output["dolphin_process"]["scenario_deadline_expired"])
            self.assertTrue(
                output["dolphin_process"]["completion_observed_after_deadline"]
            )
            self.assertFalse(output["dolphin_process"]["killed_after_timeout"])
            self.assertFalse(output["dolphin_process"]["force_killed"])

    def test_raw_pipe_path_bad_pad_does_not_prepare_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with mock.patch.object(dolphin_agent, "ensure_runtime") as ensure_runtime:
                with self.assertRaisesRegex(ValueError, "pad must be 1-4"):
                    dolphin_agent.raw_pipe_path(root, 0)

            ensure_runtime.assert_not_called()
            self.assertFalse((root / ".runtime").exists())

    def test_prepare_runtime_respects_active_runtime_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            stderr = io.StringIO()
            with (
                dolphin_agent.RuntimeLock(dolphin_agent.runtime_root(root)),
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(sys, "stderr", stderr),
            ):
                result = dolphin_agent.prepare_runtime_command(SimpleNamespace())

        self.assertEqual(2, result)
        self.assertIn("already owns this runtime", stderr.getvalue())

    def test_video_stop_completion_requires_active_recording(self) -> None:
        scenario = {
            "actions": [
                {"id": "start_video", "type": "video_start", "at": {"frame": 1}},
                {"id": "stop_video", "type": "video_stop", "at": {"frame": 2}},
            ]
        }
        actions = dolphin_agent.validate_scenario(scenario)
        start_action = actions[0]
        action = actions[1]

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / "control"
            dolphin_agent.submit_non_input_action(root, control, start_action)
            video_path = dolphin_agent.expected_action_output_path(root, start_action)
            assert video_path is not None

            self.assertFalse(
                dolphin_agent.action_matches_completion_event(
                    root,
                    action,
                    {
                        "kind": "video.stopped",
                        "payload": {"action_id": "stop_video", "was_active": False},
                    },
                )
            )
            self.assertFalse(
                dolphin_agent.action_matches_completion_event(
                    root,
                    action,
                    {
                        "kind": "video.stopped",
                        "payload": {"action_id": "stop_video", "was_active": True},
                    },
                )
            )
            video_path.write_bytes(b"avi")
            self.assertTrue(
                dolphin_agent.action_matches_completion_event(
                    root,
                    action,
                    {
                        "kind": "video.stopped",
                        "payload": {"action_id": "stop_video", "was_active": True},
                    },
                )
            )

    def test_success_stop_completes_redundant_frame_stop(self) -> None:
        scenario = {
            "actions": [
                {"id": "success_stop", "type": "stop", "at": {"event": "scene.title"}},
                {"id": "timeout_stop", "type": "stop", "at": {"frame": 120}},
            ]
        }
        actions = dolphin_agent.validate_scenario(scenario)
        in_flight = {action.id: action for action in actions}

        dolphin_agent.complete_action(actions[0], in_flight=in_flight)
        dolphin_agent.complete_redundant_stop_actions(actions, in_flight=in_flight)

        self.assertTrue(actions[0].completed)
        self.assertTrue(actions[1].completed)

    def test_frame_timeout_stop_does_not_complete_success_stop(self) -> None:
        scenario = {
            "actions": [
                {"id": "success_stop", "type": "stop", "at": {"event": "scene.title"}},
                {"id": "timeout_stop", "type": "stop", "at": {"frame": 120}},
            ]
        }
        actions = dolphin_agent.validate_scenario(scenario)
        in_flight = {action.id: action for action in actions}

        dolphin_agent.complete_action(actions[1], in_flight=in_flight)
        dolphin_agent.complete_redundant_stop_actions(actions, in_flight=in_flight)

        self.assertFalse(actions[0].completed)
        self.assertTrue(actions[1].completed)


class ScenarioAssertionExecutionTests(unittest.TestCase):
    def write_events(self, path: Path, events: list[dict[str, object]]) -> None:
        path.write_text("\n".join(json.dumps(event) for event in events) + "\n")

    def external_visual_events(
        self, *, include_floor: bool
    ) -> list[dict[str, object]]:
        stage_gobjs = [
            {"map_id": 0, "visible_pobj_count": 0},
            {"map_id": 1, "visible_pobj_count": 7},
            {"map_id": 2, "visible_pobj_count": 17},
        ]
        if include_floor:
            stage_gobjs.append({"map_id": 3, "visible_pobj_count": 4})
        return [
            {
                "kind": "external_stage.visual_state",
                "frame": frame,
                "payload": {
                    "scene_key": "vs_match",
                    "stage_gobjs": stage_gobjs,
                },
            }
            for frame in (900, 1020)
        ]

    def test_complete_assertion_report_accepts_exception_style_verifier(self) -> None:
        report = {"ok": False, "failures": []}
        verifier = {"observed_rows": 4}

        completed = dolphin_agent.complete_assertion_report(report, verifier)

        self.assertTrue(completed["ok"])
        self.assertEqual(verifier, completed["report"])

    def test_complete_assertion_report_preserves_verifier_failures(self) -> None:
        report = {"ok": False, "failures": []}
        verifier = {"ok": False, "failures": ["missing runtime rows"]}

        completed = dolphin_agent.complete_assertion_report(report, verifier)

        self.assertFalse(completed["ok"])
        self.assertEqual(["missing runtime rows"], completed["failures"])

    def test_external_stage_visual_assertion_requires_rendered_floor_map(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "arena_floor",
                    "type": "external_stage_visual",
                    "scene_key": "vs_match",
                    "min_rows": 2,
                    "min_total_visible_pobj_count": 28,
                    "required_maps": [
                        {"map_id": 0},
                        {"map_id": 1, "min_visible_pobj_count": 7},
                        {"map_id": 2, "min_visible_pobj_count": 17},
                        {"map_id": 3, "min_visible_pobj_count": 4},
                    ],
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(
                events_path,
                self.external_visual_events(include_floor=True),
            )
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(4, reports[0]["report"]["map_visible_peaks"]["3"])

    def test_external_stage_visual_assertion_rejects_background_only_false_pass(
        self,
    ) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "arena_floor",
                    "type": "external_stage_visual",
                    "scene_key": "vs_match",
                    "min_rows": 2,
                    "min_total_visible_pobj_count": 28,
                    "required_maps": [
                        {"map_id": 3, "min_visible_pobj_count": 4}
                    ],
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(
                events_path,
                self.external_visual_events(include_floor=False),
            )
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertIn(
            "external visual map 3 was never observed",
            reports[0]["failures"],
        )
        self.assertIn(
            "external visual PObj total peak 24 < required 28",
            reports[0]["failures"],
        )

    def write_package_summary(
        self,
        path: Path,
        *,
        slot_index: int,
        stage_json: Path,
        load_id: int = 31,
        runtime_stage_id: int = 36,
        runtime_target_name: str = "GrNBa.dat",
        visible_slots: list[int] | None = None,
    ) -> None:
        summary: dict[str, object] = {
            "schema": dolphin_agent.build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA,
            "stages": [
                {
                    "slot_index": slot_index,
                    "package_index": slot_index,
                    "stage_json": str(stage_json),
                    "custom_dat_name": f"GrCp{slot_index:02d}.dat",
                    "custom_dat_path": f"/GrCp{slot_index:02d}.dat",
                    "load_id": load_id,
                    "runtime_stage_id": runtime_stage_id,
                    "physical_stage_id": runtime_stage_id,
                    "runtime_target_name": runtime_target_name,
                    "collision_signature": self.stage_runtime_collision_signature(),
                }
            ],
            "dol_patch": {
                "assignments": [
                    {
                        "load_id_runtime_entries": False,
                    }
                ]
            },
        }
        if visible_slots is not None:
            summary["stage_select_contract"] = {
                "schema": "melee.stage_select_contract/v1",
                "initial_slot": 0,
                "visible_slots": visible_slots,
            }
        path.write_text(json.dumps(summary))

    def write_custom_sss_image(
        self,
        path: Path,
        *,
        visible_count: int = 2,
        selected_slot: int = 0,
        hidden_background_slot: int | None = None,
        selected_name_readout: bool = False,
        wrong_size: bool = False,
    ) -> None:
        image = Image.new("RGB", (320, 240) if wrong_size else (640, 528), (5, 8, 20))
        if wrong_size:
            image.save(path)
            return
        draw = ImageDraw.Draw(image)
        for slot in range(visible_count):
            rect = custom_sss_layout.tile_rect(slot)
            draw.rectangle(
                verify_custom_sss_visuals._logical_rect_bounds(image, rect),
                fill=(60, 150, 210),
            )
        if hidden_background_slot is not None:
            rect = custom_sss_layout.tile_rect(hidden_background_slot)
            draw.rectangle(
                verify_custom_sss_visuals._logical_rect_bounds(image, rect),
                fill=(120, 170, 230),
            )
        selector = selector_draw_rect(selected_slot)
        draw.rectangle(
            verify_custom_sss_visuals._logical_rect_bounds(image, selector),
            outline=(235, 0, 0),
            width=4,
        )
        if selected_name_readout:
            name_bounds = verify_custom_sss_visuals._logical_rect_bounds(
                image,
                custom_sss_layout.selected_name_rect(),
            )
            draw.rectangle(name_bounds, fill=(0, 0, 0))
            draw.rectangle(
                (
                    name_bounds[0] + 18,
                    name_bounds[1] + 10,
                    name_bounds[2] - 72,
                    name_bounds[3] - 10,
                ),
                fill=(245, 245, 245),
            )
        image.save(path)

    def write_match_screenshot(self, path: Path) -> None:
        image = Image.new("RGB", (640, 527), (8, 10, 24))
        pixels = image.load()
        for y in range(image.height):
            for x in range(image.width):
                pixels[x, y] = (
                    8 + (x * 3 + y) % 44,
                    10 + (x + y * 2) % 36,
                    26 + (x * 2 + y * 3) % 70,
                )
        draw = ImageDraw.Draw(image)
        draw.rectangle((12, 38, 245, 72), outline=(252, 151, 0), width=4)
        draw.rectangle((35, 45, 75, 56), fill=(252, 151, 0))
        draw.rectangle((95, 45, 135, 56), fill=(252, 151, 0))
        draw.rectangle((155, 45, 225, 56), fill=(252, 151, 0))
        draw.rectangle((165, 318, 460, 338), fill=(172, 150, 92))
        draw.rectangle((175, 300, 445, 316), fill=(68, 184, 74))
        draw.rectangle((280, 240, 360, 253), fill=(215, 193, 82))
        draw.ellipse((260, 252, 286, 287), fill=(220, 132, 50))
        draw.rectangle((318, 238, 336, 292), fill=(230, 230, 230))
        image.save(path)

    def stage_landing_visual_assertion(self) -> dict[str, object]:
        return {
            "id": "landing",
            "type": "stage_landing_visual",
            "probe_port": 1,
            "targets": [
                {
                    "name": "01_platform",
                    "screenshot": "platform.png",
                    "x": 0.0,
                    "surface_y": 34.0,
                    "expected_floor": 2,
                    "expected_material": 4,
                    "expected_custom_traction": 1.5,
                    "block_type": "platform",
                    "manifest_line_ids": [2],
                    "expect_grounded": True,
                    "x_tolerance": 18.0,
                }
            ],
        }

    def stage_landing_visual_events(
        self,
        screenshot: Path,
        *,
        airborne: bool = False,
    ) -> list[dict[str, object]]:
        return [
            {
                "kind": "match.state",
                "frame": 100,
                "payload": {"scene_key": "training_match"},
            },
            {
                "kind": "fighter.teleported",
                "frame": 80,
                "payload": {"action_id": "teleport_01_platform", "port": 1},
            },
            {
                "kind": "screenshot.requested",
                "frame": 100,
                "payload": {
                    "action_id": "screenshot_01_platform",
                    "path": str(screenshot.resolve()),
                },
            },
            {
                "kind": "screenshot.saved",
                "frame": 105,
                "payload": {"path": str(screenshot.resolve())},
            },
            {
                "kind": "player.state",
                "frame": 101,
                "payload": {
                    "port": 1,
                    "position": {"x": 0.0, "y": 34.0},
                    "ground_or_air_key": "air" if airborne else "ground",
                    "floor_index": -1 if airborne else 2,
                    "floor_material": 4,
                    "floor_custom_traction": 1.5,
                },
            },
        ]

    def custom_sss_events(
        self,
        screenshot: Path,
        *,
        saved_frame: int = 12,
        hover_slot: int | None = None,
    ) -> list[dict[str, object]]:
        return [
            {
                "kind": "stage_select.state",
                "frame": 10,
                "payload": {
                    "menu_key": "training_sss",
                    "ready": True,
                    "custom_stage_visibility_override_enabled": True,
                    "custom_stage_visible_slot_count": 2,
                    "slot_index": 0,
                    **(
                        {"custom_stage_hover_sss_slot": hover_slot}
                        if hover_slot is not None
                        else {}
                    ),
                },
            },
            {
                "kind": "screenshot.saved",
                "frame": saved_frame,
                "payload": {"path": str(screenshot.resolve())},
            },
        ]

    def custom_sss_metadata_event(
        self,
        *,
        name: str = "A",
        dat_path: str = "/GrCp00.dat",
    ) -> dict[str, object]:
        return {
            "kind": "stage_select.custom_metadata",
            "frame": 9,
            "payload": {
                "schema": "melee.stage_select.custom_metadata/v1",
                "menu_key": "training_sss",
                "scene_key": "training_sss",
                "major": 3,
                "minor": 3,
                "ready": True,
                "custom_stage_visibility_override_enabled": True,
                "slot_count": 30,
                "visible_slot_count": 2,
                "metadata_signature": {"algorithm": "fnv1a64-custom-sss-metadata-v1", "hash": "abc"},
                "thumbnail_texture": {
                    "format": "gx_cmpr_tiled_8x8",
                    "width": 64,
                    "height": 56,
                    "size": 7168,
                    "hash_algorithm": "sha1",
                },
                "slots": [
                    {
                        "slot_index": 0,
                        "visible_raw": 2,
                        "visible": True,
                        "stage_select_load_id": 31,
                        "runtime_stage_id": 36,
                        "physical_stage_id": 36,
                        "custom_stage_dat_path": dat_path,
                        "menu_name": name,
                        "menu_icon": "FORGE",
                        "menu_style": 0,
                        "menu_color": [44, 128, 148, 222],
                        "thumbnail_present": False,
                    },
                    {
                        "slot_index": 1,
                        "visible_raw": 2,
                        "visible": True,
                        "stage_select_load_id": 28,
                        "runtime_stage_id": 28,
                        "physical_stage_id": 28,
                        "custom_stage_dat_path": "/GrCp01.dat",
                        "menu_name": "B",
                        "menu_icon": "GALE",
                        "menu_style": 1,
                        "menu_color": [88, 154, 92, 222],
                        "thumbnail_present": False,
                    },
                ],
            },
        }

    def moving_platform_events(self) -> list[dict[str, object]]:
        return [
            {
                "kind": "stage_platform.state",
                "payload": {
                    "line_id": 3,
                    "v0": {"x": 0.0, "y": 10.0},
                    "v1": {"x": 10.0, "y": 10.0},
                    "center": {"x": 5.0, "y": 10.0},
                    "delta": {"x": 1.0, "y": 0.0},
                },
            },
            {
                "kind": "stage_platform.state",
                "payload": {
                    "line_id": 3,
                    "v0": {"x": 4.0, "y": 10.0},
                    "v1": {"x": 14.0, "y": 10.0},
                    "center": {"x": 9.0, "y": 10.0},
                    "delta": {"x": -1.0, "y": 0.0},
                },
            },
        ]

    def filtered_moving_platform_events(self) -> list[dict[str, object]]:
        return [
            {
                "kind": "match.state",
                "frame": 10,
                "payload": {
                    "scene_key": "training_match",
                    "stage_key": "dream_land",
                    "internal_stage_id": 28,
                    "custom_stage_sss_slot": 7,
                    "custom_stage_dat_path": "/GrCp07.dat",
                },
            },
            {
                "kind": "stage_platform.state",
                "frame": 11,
                "payload": {
                    "line_id": 8,
                    "motion_index": 0,
                    "custom_stage_sss_slot": 7,
                    "v0": {"x": 0.0, "y": 10.0},
                    "v1": {"x": 10.0, "y": 10.0},
                    "center": {"x": 5.0, "y": 10.0},
                    "delta": {"x": 1.0, "y": 0.0},
                },
            },
            {
                "kind": "stage_platform.state",
                "frame": 12,
                "payload": {
                    "line_id": 3,
                    "motion_index": 1,
                    "custom_stage_sss_slot": 7,
                    "v0": {"x": 0.0, "y": 10.0},
                    "v1": {"x": 10.0, "y": 10.0},
                    "center": {"x": 5.0, "y": 10.0},
                    "delta": {"x": 1.0, "y": 0.0},
                },
            },
            {
                "kind": "stage_platform.state",
                "frame": 13,
                "payload": {
                    "line_id": 3,
                    "motion_index": 1,
                    "custom_stage_sss_slot": 7,
                    "v0": {"x": 4.0, "y": 10.0},
                    "v1": {"x": 14.0, "y": 10.0},
                    "center": {"x": 9.0, "y": 10.0},
                    "delta": {"x": -1.0, "y": 0.0},
                },
            },
        ]

    def match_survival_events(self) -> list[dict[str, object]]:
        events: list[dict[str, object]] = []
        for frame in range(100, 115):
            events.append(
                {
                    "kind": "match.state",
                    "frame": frame,
                    "payload": {
                        "scene_key": "training_match",
                        "stage_identity_latched": True,
                        "custom_stage_dat_path": "/GrCp05.dat",
                        "stage_select_load_id": 31,
                        "internal_stage_id": 36,
                        "stage_key": "battlefield",
                        "custom_stage_sss_slot": 5,
                    },
                }
            )
            if frame % 2 == 0:
                events.append(
                    {
                        "kind": "player.state",
                        "frame": frame,
                        "payload": {
                            "port": 1,
                            "position": {"x": float(frame - 100), "y": 8.0},
                        },
                    }
                )
        return events

    def player_state_window_events(self) -> list[dict[str, object]]:
        return [
            {
                "kind": "match.state",
                "frame": 100,
                "payload": {
                    "scene_key": "training_match",
                    "stage_identity_latched": True,
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "custom_stage_sss_slot": 5,
                },
            },
            {
                "kind": "player.state",
                "frame": 112,
                "payload": {
                    "port": 1,
                    "match_local_frame": 12,
                    "position": {"x": 10.25, "y": 19.75},
                    "velocity": {"x": 0.1, "y": 0.2},
                    "ground_or_air": 0,
                    "ground_or_air_key": "ground",
                    "floor_index": 2,
                    "floor_component_index": 3,
                    "floor_material": 4,
                    "floor_flags": 0,
                    "floor_normal": {"x": 0.0, "y": 1.0},
                    "action_state": 14,
                    "damage_percent": 14.0,
                },
            },
        ]

    def player_state_window_run_events(
        self,
        frames: list[int],
        *,
        payload_overrides: dict[int, dict[str, object]] | None = None,
    ) -> list[dict[str, object]]:
        events = [self.player_state_window_events()[0]]
        for frame in frames:
            payload = {
                "port": 1,
                "match_local_frame": frame - 100,
                "position": {"x": 10.2, "y": 19.9},
                "velocity": {"x": 0.1, "y": 0.1},
                "ground_or_air": 0,
                "ground_or_air_key": "ground",
                "floor_index": 2,
                "floor_component_index": 3,
                "floor_material": 4,
                "floor_flags": 0,
                "floor_normal": {"x": 0.0, "y": 1.0},
                "action_state": 14,
                "damage_percent": 14.0,
            }
            payload.update((payload_overrides or {}).get(frame, {}))
            events.append(
                {
                    "kind": "player.state",
                    "frame": frame,
                    "payload": payload,
                }
            )
        return events

    def player_state_window_assertion(self) -> dict[str, object]:
        return {
            "id": "player_contact",
            "type": "player_state_window",
            "scene_key": "training_match",
            "custom_stage_dat_path": "/GrCp05.dat",
            "stage_select_load_id": 31,
            "internal_stage_id": 36,
            "stage_key": "battlefield",
            "custom_stage_sss_slot": 5,
            "require_stage_identity_latched": True,
            "port": 1,
            "min_rows": 1,
            "frame_window": 30,
            "x": 10.0,
            "y": 20.0,
            "tolerance": 0.5,
            "ground_or_air_key": "ground",
            "ground_or_air": 0,
            "floor_index": 2,
            "floor_component_index": 3,
            "floor_material": 4,
            "floor_flags": 0,
            "action_state": 14,
            "max_speed": 1.0,
        }

    def stage_select_navigation_events(self) -> list[dict[str, object]]:
        events: list[dict[str, object]] = [
            {
                "kind": "stage_select.state",
                "frame": 100,
                "payload": {
                    "menu_key": "training_sss",
                    "slot_index": 0,
                    "custom_stage_hover_sss_slot": 0,
                    "selection_state": "stage_hover",
                    "slot_kind": "stage",
                    "ready": True,
                    "lockout": 0,
                    "confirm": 0,
                    "start": 0,
                    "scene_pending_raw": 0,
                    "custom_stage_visible_slot_count": 8,
                    "custom_stage_selected_sss_slot": -1,
                    "custom_stage_dat_path": "/GrCp00.dat",
                    "slot_visibility_raw": 2,
                },
            },
            {
                "kind": "stage_select.state",
                "frame": 120,
                "payload": {
                    "menu_key": "training_sss",
                    "slot_index": 1,
                    "custom_stage_hover_sss_slot": 1,
                    "selection_state": "stage_hover",
                    "slot_kind": "stage",
                    "ready": True,
                    "lockout": 0,
                    "confirm": 0,
                    "start": 0,
                    "scene_pending_raw": 0,
                    "custom_stage_visible_slot_count": 8,
                    "custom_stage_selected_sss_slot": -1,
                    "custom_stage_dat_path": "/GrCp01.dat",
                    "slot_visibility_raw": 2,
                },
            },
            {
                "kind": "stage_select.state",
                "frame": 140,
                "payload": {
                    "menu_key": "training_sss",
                    "slot_index": 3,
                    "custom_stage_hover_sss_slot": 3,
                    "selection_state": "stage_hover",
                    "slot_kind": "stage",
                    "ready": True,
                    "lockout": 0,
                    "confirm": 0,
                    "start": 0,
                    "scene_pending_raw": 0,
                    "custom_stage_visible_slot_count": 8,
                    "custom_stage_selected_sss_slot": -1,
                    "custom_stage_dat_path": "/GrCp03.dat",
                    "slot_visibility_raw": 2,
                },
            },
            {
                "kind": "stage_select.state",
                "frame": 145,
                "payload": {
                    "menu_key": "training_sss",
                    "slot_index": 5,
                    "custom_stage_hover_sss_slot": 5,
                    "selection_state": "stage_hover",
                    "slot_kind": "stage",
                    "ready": True,
                    "lockout": 0,
                    "confirm": 0,
                    "start": 0,
                    "scene_pending_raw": 0,
                    "custom_stage_visible_slot_count": 8,
                    "custom_stage_selected_sss_slot": -1,
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "slot_visibility_raw": 2,
                },
            },
            {
                "kind": "stage_select.state",
                "frame": 150,
                "payload": {
                    "menu_key": "training_sss",
                    "slot_index": 7,
                    "custom_stage_hover_sss_slot": 7,
                    "selection_state": "stage_hover",
                    "slot_kind": "stage",
                    "ready": True,
                    "lockout": 0,
                    "confirm": 0,
                    "start": 0,
                    "scene_pending_raw": 0,
                    "custom_stage_visible_slot_count": 8,
                    "custom_stage_selected_sss_slot": -1,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "slot_visibility_raw": 2,
                },
            },
            {
                "kind": "stage_select.state",
                "frame": 158,
                "payload": {
                    "menu_key": "training_sss",
                    "slot_index": 7,
                    "custom_stage_hover_sss_slot": 7,
                    "selection_state": "stage_hover",
                    "slot_kind": "stage",
                    "ready": True,
                    "lockout": 0,
                    "confirm": 0,
                    "start": 0,
                    "scene_pending_raw": 0,
                    "custom_stage_visible_slot_count": 8,
                    "custom_stage_selected_sss_slot": -1,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "slot_visibility_raw": 2,
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                },
            },
            {
                "kind": "stage_select.state",
                "frame": 160,
                "payload": {
                    "menu_key": "training_sss",
                    "slot_index": 7,
                    "custom_stage_hover_sss_slot": 7,
                    "selection_state": "stage_hover",
                    "slot_kind": "stage",
                    "ready": True,
                    "lockout": 0,
                    "confirm": 0,
                    "start": 0,
                    "scene_pending_raw": 0,
                    "custom_stage_visible_slot_count": 8,
                    "custom_stage_selected_sss_slot": 7,
                    "selection_committed": True,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "slot_visibility_raw": 2,
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                },
            },
        ]
        for index in range(64):
            frame = 200 + index
            events.append(
                {
                    "kind": "match.state",
                    "frame": frame,
                    "payload": {
                        "scene_key": "training_match",
                        "scene_pending": 0,
                        "stage_identity_latched": True,
                        "custom_stage_sss_slot": 7,
                        "custom_stage_dat_path": "/GrCp07.dat",
                        "stage_select_load_id": 31,
                        "internal_stage_id": 36,
                        "stage_key": "battlefield",
                        "match_local_frame": index,
                    },
                }
            )
            if index % 8 == 0:
                events.append(
                    {
                        "kind": "player.state",
                        "frame": frame,
                        "payload": {
                            "port": 1,
                            "fighter_data_ptr": "0x80c66f80",
                        },
                    }
                )
        return events

    def spawn_position_events(self) -> list[dict[str, object]]:
        identity = {
            "scene_key": "training_match",
            "match_local_frame": 0,
            "stage_identity_latched": True,
            "custom_stage_dat_path": "/GrCp05.dat",
            "stage_select_load_id": 31,
            "internal_stage_id": 36,
            "stage_key": "battlefield",
            "custom_stage_sss_slot": 5,
        }
        return [
            {
                "kind": "player.state",
                "frame": 90,
                "payload": {"port": 1, "position": {"x": 999.0, "y": 999.0}},
            },
            {
                "kind": "match.state",
                "frame": 100,
                "payload": identity,
            },
            {
                "kind": "player.state",
                "frame": 100,
                "payload": {"port": 1, "position": {"x": -30.0, "y": 10.0}},
            },
            {
                "kind": "player.state",
                "frame": 100,
                "payload": {"port": 2, "position": {"x": -10.0, "y": 10.0}},
            },
            {
                "kind": "player.state",
                "frame": 101,
                "payload": {"port": 3, "position": {"x": 10.0, "y": 10.0}},
            },
            {
                "kind": "player.state",
                "frame": 101,
                "payload": {"port": 4, "position": {"x": 30.0, "y": 10.0}},
            },
            {
                "kind": "match.state",
                "frame": 102,
                "payload": {**identity, "match_local_frame": 2},
            },
            {
                "kind": "fighter.teleported",
                "frame": 105,
                "payload": {"port": 1, "position": {"x": 100.0, "y": 100.0}},
            },
            {
                "kind": "player.state",
                "frame": 106,
                "payload": {"port": 1, "position": {"x": -20.0, "y": 10.0}},
            },
        ]

    def spawn_positions_assertion(self) -> dict[str, object]:
        return {
            "id": "spawn",
            "type": "spawn_positions",
            "scene_key": "training_match",
            "custom_stage_dat_path": "/GrCp05.dat",
            "stage_select_load_id": 31,
            "internal_stage_id": 36,
            "stage_key": "battlefield",
            "custom_stage_sss_slot": 5,
            "require_stage_identity_latched": True,
            "expected_positions": [
                {"port": 1, "x": -30.0, "y": 10.0},
                {"port": 2, "x": -10.0, "y": 10.0},
                {"port": 3, "x": 10.0, "y": 10.0},
                {"port": 4, "x": 30.0, "y": 10.0},
            ],
            "frame_window": 20,
            "tolerance": 0.5,
        }

    def stage_runtime_collision_signature(self) -> dict[str, object]:
        return {
            "schema": "melee.collision_signature/v1",
            "algorithm": "fnv1a64-mapcoll-v1-f32be",
            "hash": "0000000000abc123",
            "vertex_count": 8,
            "line_count": 7,
            "joint_count": 2,
            "floor_start": 0,
            "floor_count": 4,
            "ceiling_start": 4,
            "ceiling_count": 1,
            "right_wall_start": 5,
            "right_wall_count": 1,
            "left_wall_start": 6,
            "left_wall_count": 1,
            "dynamic_start": 7,
            "dynamic_count": 0,
        }

    def stage_runtime_collision_events(
        self,
        *,
        signature: dict[str, object] | None = None,
    ) -> list[dict[str, object]]:
        return [
            {
                "kind": "stage_runtime.state",
                "frame": 110,
                "payload": {
                    "scene_key": "training_match",
                    "match_local_frame": 10,
                    "stage_identity_latched": True,
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "custom_stage_sss_slot": 5,
                    "collision_signature": signature or self.stage_runtime_collision_signature(),
                },
            },
            {
                "kind": "stage_runtime.state",
                "frame": 170,
                "payload": {
                    "scene_key": "training_match",
                    "match_local_frame": 70,
                    "stage_identity_latched": True,
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "custom_stage_sss_slot": 5,
                    "collision_signature": signature or self.stage_runtime_collision_signature(),
                },
            },
        ]

    def stage_runtime_collision_assertion(self) -> dict[str, object]:
        return {
            "id": "collision",
            "type": "stage_runtime_collision",
            "scene_key": "training_match",
            "custom_stage_dat_path": "/GrCp05.dat",
            "stage_select_load_id": 31,
            "internal_stage_id": 36,
            "stage_key": "battlefield",
            "custom_stage_sss_slot": 5,
            "require_stage_identity_latched": True,
            "require_signature_stable": True,
            "min_rows": 2,
            "min_floor_count": 4,
            "min_ceiling_count": 1,
            "min_left_wall_count": 1,
            "min_right_wall_count": 1,
            "expected_signature": self.stage_runtime_collision_signature(),
        }

    def test_moving_platform_runtime_assertion_passes(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "motion",
                    "type": "moving_platform_runtime",
                    "min_rows": 2,
                    "min_span": 3,
                    "require_player_contact": False,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.moving_platform_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(2, reports[0]["report"]["stage_platform_rows"])

    def test_moving_platform_runtime_assertion_passes_identity_filters(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "motion",
                    "type": "moving_platform_runtime",
                    "stage_key": "dream_land",
                    "internal_stage_id": 28,
                    "custom_stage_sss_slot": 7,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "motion_index": 1,
                    "min_rows": 2,
                    "min_span": 3,
                    "require_player_contact": False,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.filtered_moving_platform_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(2, reports[0]["report"]["stage_platform_rows"])
        self.assertEqual([3], reports[0]["report"]["line_ids"])
        self.assertEqual("dream_land", reports[0]["report"]["filters"]["stage_key"])
        self.assertEqual(1, reports[0]["report"]["filters"]["motion_index"])

    def test_moving_platform_runtime_assertion_reports_failure(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "motion",
                    "type": "moving_platform_runtime",
                    "min_rows": 3,
                    "require_player_contact": False,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.moving_platform_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "expected at least 3")

    def test_stage_runtime_collision_assertion_passes(self) -> None:
        scenario = {"assertions": [self.stage_runtime_collision_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.stage_runtime_collision_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            "melee.stage_runtime_collision_report/v1",
            reports[0]["report"]["schema"],
        )
        self.assertEqual(2, reports[0]["report"]["matching_rows"])

    def test_meta_stage_runtime_assertion_passes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            events_path = root / "events.jsonl"
            summary_path = root / "meta_stage_build.summary.json"
            self.write_events(events_path, [meta_stage_runtime_event()])
            summary_path.write_text(json.dumps(meta_stage_build_summary()) + "\n")
            scenario = {
                "assertions": [
                    {
                        "id": "meta_runtime_contract",
                        "type": "meta_stage_runtime",
                        "build_summary": str(summary_path),
                        "stage_index": 0,
                        "stage_id": "meta_sandbox",
                        "require_binding_sample": True,
                        "require_metadata_application": True,
                        "require_motion_binding": True,
                    }
                ],
                "actions": [],
            }
            assertions = dolphin_agent.load_assertions(scenario)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            "melee.meta_stage_runtime_report/v1",
            reports[0]["report"]["schema"],
        )
        self.assertEqual(1, reports[0]["report"]["matching_rows"])

    def test_stage_runtime_collision_assertion_reports_hash_mismatch(self) -> None:
        assertion = self.stage_runtime_collision_assertion()
        bad_signature = self.stage_runtime_collision_signature()
        bad_signature["hash"] = "0000000000def456"
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(
                events_path,
                self.stage_runtime_collision_events(signature=bad_signature),
            )

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertIn(
            "collision_signature.hash '0000000000def456' != expected '0000000000abc123'",
            reports[0]["failures"],
        )

    def test_stage_runtime_collision_assertion_uses_package_summary(self) -> None:
        assertion = {
            "id": "collision",
            "type": "stage_runtime_collision",
            "package_summary": "package.json",
            "custom_stage_sss_slot": 5,
            "require_stage_identity_latched": True,
            "min_rows": 2,
        }
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "package.json").write_text(
                json.dumps(
                    {
                        "stages": [
                            {
                                "slot_index": 5,
                                "custom_dat_path": "/GrCp05.dat",
                                "load_id": 31,
                                "runtime_stage_id": 36,
                                "collision_signature": self.stage_runtime_collision_signature(),
                            }
                        ]
                    }
                )
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.stage_runtime_collision_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            {
                "custom_stage_dat_path": "/GrCp05.dat",
                "custom_stage_sss_slot": 5,
                "internal_stage_id": 36,
                "stage_identity_latched": True,
                "stage_key": "battlefield",
                "stage_select_load_id": 31,
            },
            reports[0]["report"]["filters"],
        )

    def test_stage_runtime_collision_assertion_reports_package_summary_conflict(
        self,
    ) -> None:
        conflict_cases = [
            ("custom_stage_dat_path", "/GrCp04.dat"),
            ("stage_select_load_id", 12),
            ("internal_stage_id", 28),
            ("stage_key", "dream_land"),
        ]
        for field, value in conflict_cases:
            with self.subTest(field=field):
                assertion = {
                    "id": "collision",
                    "type": "stage_runtime_collision",
                    "package_summary": "summary.json",
                    "custom_stage_sss_slot": 5,
                    "require_stage_identity_latched": True,
                    "min_rows": 1,
                    field: value,
                }
                scenario = {"assertions": [assertion], "actions": []}
                assertions = dolphin_agent.load_assertions(scenario)
                with tempfile.TemporaryDirectory() as temp_dir:
                    root = Path(temp_dir)
                    self.write_package_summary(
                        root / "summary.json",
                        slot_index=5,
                        stage_json=META_STAGE_TEST_SUITE / "13_battlefield_original.json",
                    )
                    events_path = root / "events.jsonl"
                    self.write_events(events_path, self.stage_runtime_collision_events())

                    reports = dolphin_agent.evaluate_scenario_assertions(
                        assertions,
                        events_path=events_path,
                        root=root,
                    )

                self.assertFalse(reports[0]["ok"])
                self.assertRegex(
                    reports[0]["failures"][0],
                    "conflicts with package_summary",
                )

    def test_stage_landing_visual_assertion_passes(self) -> None:
        scenario = {"assertions": [self.stage_landing_visual_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            self.write_match_screenshot(screenshot)
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.stage_landing_visual_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            "melee.stage_landing_visual_report/v1",
            reports[0]["report"]["schema"],
        )
        self.assertEqual(1, reports[0]["report"]["target_count"])
        self.assertTrue(reports[0]["report"]["targets"][0]["telemetry_ok"])
        self.assertTrue(reports[0]["report"]["targets"][0]["visual_ok"])

    def test_stage_landing_visual_assertion_prefers_grounded_landing_state(self) -> None:
        scenario = {"assertions": [self.stage_landing_visual_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            self.write_match_screenshot(screenshot)
            events = self.stage_landing_visual_events(screenshot)
            events[-1]["payload"]["ground_or_air_key"] = "air"
            events.append(
                {
                    "kind": "player.state",
                    "frame": 105,
                    "payload": {
                        "port": 1,
                        "position": {"x": 0.0, "y": 34.0},
                        "ground_or_air_key": "ground",
                        "floor_index": 2,
                        "floor_material": 4,
                        "floor_custom_traction": 1.5,
                    },
                }
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        target = reports[0]["report"]["targets"][0]
        self.assertTrue(target["telemetry_ok"])
        self.assertEqual(105, target["nearest_player_frame"])

    def test_stage_landing_visual_assertion_reports_pixel_failure(self) -> None:
        scenario = {"assertions": [self.stage_landing_visual_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            Image.new("RGB", (640, 527), (0, 0, 0)).save(screenshot)
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.stage_landing_visual_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        target = reports[0]["report"]["targets"][0]
        self.assertTrue(target["telemetry_ok"])
        self.assertFalse(target["visual_ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "unique colors|luma")

    def test_stage_landing_visual_assertion_reports_telemetry_failure(self) -> None:
        scenario = {"assertions": [self.stage_landing_visual_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            self.write_match_screenshot(screenshot)
            events_path = root / "events.jsonl"
            self.write_events(
                events_path,
                self.stage_landing_visual_events(screenshot, airborne=True),
            )

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        target = reports[0]["report"]["targets"][0]
        self.assertFalse(target["telemetry_ok"])
        self.assertTrue(target["visual_ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "ground_or_air|floor_index")

    def test_stage_landing_visual_assertion_reports_x_mismatch(self) -> None:
        scenario = {"assertions": [self.stage_landing_visual_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            self.write_match_screenshot(screenshot)
            events = self.stage_landing_visual_events(screenshot)
            events[-1]["payload"]["position"]["x"] = 32.0
            events_path = root / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        target = reports[0]["report"]["targets"][0]
        self.assertFalse(target["telemetry_ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "player_x")

    def test_stage_landing_visual_assertion_reports_custom_traction_mismatch(self) -> None:
        scenario = {"assertions": [self.stage_landing_visual_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            self.write_match_screenshot(screenshot)
            events = self.stage_landing_visual_events(screenshot)
            events[-1]["payload"]["floor_custom_traction"] = 1.0
            events_path = root / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        target = reports[0]["report"]["targets"][0]
        self.assertFalse(target["telemetry_ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "floor_custom_traction")

    def test_stage_landing_visual_assertion_can_require_visible_support_crop(self) -> None:
        assertion = self.stage_landing_visual_assertion()
        target = assertion["targets"][0]
        target.update(
            {
                "scene_key": "vs_match",
                "screenshot_action_id": "capture_focus",
                "teleport_action_id": "warp_focus",
                "require_training_hud": False,
                "require_visible_support": True,
                "support_crop": [280, 240, 360, 253],
                "support_expected_rgb": [[215, 193, 82]],
                "support_min_color_ratio": 0.2,
            }
        )
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            self.write_match_screenshot(screenshot)
            events = self.stage_landing_visual_events(screenshot)
            events[0]["payload"]["scene_key"] = "vs_match"
            events[1]["payload"]["action_id"] = "warp_focus"
            events[2]["payload"]["action_id"] = "capture_focus"
            events_path = root / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        target_report = reports[0]["report"]["targets"][0]
        self.assertTrue(target_report["telemetry_ok"])
        self.assertTrue(target_report["visual_ok"])
        self.assertTrue(target_report["visible_support_ok"])
        self.assertGreaterEqual(
            target_report["visible_support"]["expected_color_ratio"],
            0.2,
        )

    def test_stage_landing_visual_assertion_reports_missing_visible_support(self) -> None:
        assertion = self.stage_landing_visual_assertion()
        assertion["targets"][0].update(
            {
                "require_visible_support": True,
                "support_crop": [20, 100, 80, 130],
                "support_expected_rgb": [[215, 193, 82]],
                "support_min_color_ratio": 0.2,
            }
        )
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            self.write_match_screenshot(screenshot)
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.stage_landing_visual_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        target_report = reports[0]["report"]["targets"][0]
        self.assertTrue(target_report["telemetry_ok"])
        self.assertFalse(target_report["visual_ok"])
        self.assertFalse(target_report["visible_support_ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "visible support")

    def test_stage_landing_visual_assertion_handles_bad_request_frame(self) -> None:
        scenario = {"assertions": [self.stage_landing_visual_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "platform.png"
            self.write_match_screenshot(screenshot)
            events = self.stage_landing_visual_events(screenshot)
            del events[2]["frame"]
            events_path = root / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        target = reports[0]["report"]["targets"][0]
        self.assertFalse(target["telemetry_ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "screenshot.requested")

    def test_match_survival_assertion_passes(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "survival",
                    "type": "match_survival",
                    "scene_key": "training_match",
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "custom_stage_sss_slot": 5,
                    "require_stage_identity_latched": True,
                    "min_match_rows": 12,
                    "min_player_rows": 4,
                    "required_player_ports": [1],
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.match_survival_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual("melee.match_survival_report/v1", reports[0]["report"]["schema"])
        self.assertEqual(15, reports[0]["report"]["match_rows"])
        self.assertEqual(8, reports[0]["report"]["player_rows_by_port"]["1"])

    def test_match_survival_assertion_checks_external_stage_sfx_bridge(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "bumper_sfx",
                    "type": "match_survival",
                    "scene_key": "training_match",
                    "min_match_rows": 12,
                    "min_stage_sfx_call_count": 1,
                    "expected_last_stage_sfx_id": 0,
                    "min_bridged_stage_sfx_count": 1,
                }
            ],
            "actions": [],
        }
        events = self.match_survival_events()
        events.append(
            {
                "kind": "external_stage.runtime",
                "frame": 112,
                "payload": {
                    "stage_sfx_call_count": 1,
                    "last_stage_sfx_id": 0,
                    "bridged_stage_sfx_count": 1,
                },
            }
        )
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            {
                "max_call_count": 1,
                "last_id": 0,
                "max_bridged_count": 1,
            },
            reports[0]["report"]["stage_sfx"],
        )

    def test_match_survival_assertion_checks_external_actor_guard(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "actor_guard",
                    "type": "match_survival",
                    "scene_key": "training_match",
                    "min_match_rows": 12,
                    "min_actor_proc_call_count": 300,
                    "min_actor_sanitize_count": 1,
                    "min_actor_quarantine_count": 1,
                    "expected_actor_binding_miss_count": 0,
                    "expected_last_sanitized_map_id": 3,
                    "expected_last_quarantined_map_id": 3,
                    "required_quarantined_map_ids": [3, 35],
                }
            ],
            "actions": [],
        }
        events = self.match_survival_events()
        events.append(
            {
                "kind": "external_stage.runtime",
                "frame": 112,
                "payload": {
                    "actor_proc_call_count": 420,
                    "actor_sanitize_count": 1,
                    "actor_quarantine_count": 1,
                    "actor_binding_count": 12,
                    "actor_binding_miss_count": 0,
                    "actor_binding_release_count": 3,
                    "last_sanitized_map_id": 3,
                    "last_quarantined_map_id": 3,
                    "quarantined_map_mask": "0x00000008",
                    "quarantined_map_mask_high": "0x00000008",
                },
            }
        )
        events.append(
            {
                "kind": "external_stage.runtime",
                "frame": 113,
                "payload": {
                    "actor_proc_call_count": 0,
                    "actor_sanitize_count": 0,
                    "actor_quarantine_count": 0,
                    "actor_binding_count": 0,
                    "actor_binding_miss_count": 0,
                    "actor_binding_release_count": 0,
                    "last_sanitized_map_id": -1,
                    "last_quarantined_map_id": -1,
                    "quarantined_map_mask": "0x00000000",
                    "quarantined_map_mask_high": "0x00000000",
                },
            }
        )
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            "0x00000008",
            reports[0]["report"]["actor_guard"]["quarantined_map_mask"],
        )
        self.assertEqual(
            "0x00000008",
            reports[0]["report"]["actor_guard"]["quarantined_map_mask_high"],
        )
        self.assertEqual(12, reports[0]["report"]["actor_guard"]["max_binding_count"])
        self.assertEqual(
            0,
            reports[0]["report"]["actor_guard"]["max_binding_miss_count"],
        )

    def test_match_survival_assertion_rejects_cpu_exception(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "survival",
                    "type": "match_survival",
                    "scene_key": "training_match",
                    "min_match_rows": 12,
                }
            ],
            "actions": [],
        }
        events = self.match_survival_events()
        events.append(
            {
                "kind": "cpu.exception",
                "frame": 110,
                "payload": {"exception": "isi", "pc": "0x67657420"},
            }
        )
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "cpu.exception")
        self.assertEqual(1, len(reports[0]["report"]["cpu_exceptions"]))

    def test_match_survival_assertion_rejects_invalid_memory_access(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "survival",
                    "type": "match_survival",
                    "scene_key": "vs_match",
                    "min_match_rows": 12,
                }
            ],
            "actions": [],
        }
        events = self.match_survival_events()
        events.append(
            {
                "kind": "memory.invalid_access",
                "frame": 110,
                "payload": {
                    "access": "read",
                    "address": "0x0000000c",
                    "pc": "0x812ffb6c",
                },
            }
        )
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(
            "\n".join(reports[0]["failures"]), "memory.invalid_access"
        )
        self.assertEqual(
            1, len(reports[0]["report"]["invalid_memory_accesses"])
        )

    def test_dolphin_reports_non_mmu_invalid_memory_accesses(self) -> None:
        core_h = (ROOT / "dolphin-emu/Source/Core/Core/Core.h").read_text()
        core_cpp = (ROOT / "dolphin-emu/Source/Core/Core/Core.cpp").read_text()
        mmu_cpp = (
            ROOT / "dolphin-emu/Source/Core/Core/PowerPC/MMU.cpp"
        ).read_text()

        self.assertIn("EmitAgentInvalidMemoryAccessTelemetry", core_h)
        self.assertIn('"memory.invalid_access"', core_cpp)
        self.assertIn("EmitAgentInvalidMemoryAccessTelemetry", mmu_cpp)

    def test_invalid_memory_access_fails_even_without_survival_assertion(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, [{
                "kind": "memory.invalid_access", "frame": 1147,
                "payload": {"access": "write", "address": "0x00000074",
                            "pc": "0x8035526c", "lr": "0x801cfdc4"},
            }])
            reports = dolphin_agent.evaluate_scenario_assertions(
                [], events_path=events_path,
            )
        self.assertEqual(1, len(reports))
        self.assertFalse(reports[0]["ok"])
        self.assertEqual("emulator_memory_safety", reports[0]["type"])
        self.assertEqual("0x00000074", reports[0]["report"][
            "invalid_memory_accesses"][0]["payload"]["address"])

    def test_memory_safety_guard_keeps_clean_no_assertion_run_valid(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.match_survival_events())
            reports = dolphin_agent.evaluate_scenario_assertions(
                [], events_path=events_path,
            )
        self.assertEqual([], reports)

    def test_match_survival_assertion_uses_package_summary_defaults(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "survival",
                    "type": "match_survival",
                    "package_summary": "summary.json",
                    "scene_key": "training_match",
                    "custom_stage_sss_slot": 5,
                    "require_stage_identity_latched": True,
                    "min_match_rows": 12,
                    "min_player_rows": 4,
                    "required_player_ports": [1],
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.write_package_summary(
                root / "summary.json",
                slot_index=5,
                stage_json=META_STAGE_TEST_SUITE / "13_battlefield_original.json",
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.match_survival_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            {
                "custom_stage_dat_path": "/GrCp05.dat",
                "custom_stage_sss_slot": 5,
                "internal_stage_id": 36,
                "scene_key": "training_match",
                "stage_identity_latched": True,
                "stage_key": "battlefield",
                "stage_select_load_id": 31,
            },
            reports[0]["report"]["filters"],
        )

    def test_match_survival_assertion_reports_package_summary_conflict(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "survival",
                    "type": "match_survival",
                    "package_summary": "summary.json",
                    "custom_stage_sss_slot": 5,
                    "custom_stage_dat_path": "/GrCp04.dat",
                    "min_match_rows": 1,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.write_package_summary(
                root / "summary.json",
                slot_index=5,
                stage_json=META_STAGE_TEST_SUITE / "13_battlefield_original.json",
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.match_survival_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "conflicts with package_summary")

    def test_match_survival_assertion_reports_identity_drift(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "survival",
                    "type": "match_survival",
                    "scene_key": "training_match",
                    "custom_stage_dat_path": "/GrCp05.dat",
                    "min_match_rows": 12,
                }
            ],
            "actions": [],
        }
        events = self.match_survival_events()
        events.append(
            {
                "kind": "match.state",
                "frame": 116,
                "payload": {
                    "scene_key": "training_match",
                    "custom_stage_dat_path": "/GrCp04.dat",
                },
            }
        )
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "failed required identity filters")

    def test_player_state_window_assertion_passes(self) -> None:
        scenario = {"assertions": [self.player_state_window_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual("melee.player_state_window_report/v1", reports[0]["report"]["schema"])
        self.assertEqual(1, reports[0]["report"]["matched_rows"])

    def test_player_state_window_assertion_requires_damage_range(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["min_damage_percent"] = 10.0
        assertion["max_damage_percent"] = 20.0
        assertions = dolphin_agent.load_assertions(
            {"assertions": [assertion], "actions": []}
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])

        assertion["min_damage_percent"] = 15.0
        assertions = dolphin_agent.load_assertions(
            {"assertions": [assertion], "actions": []}
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertIn("damage_percent", "\n".join(reports[0]["failures"]))

    def test_player_state_window_assertion_requires_sloped_floor_normal(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["min_abs_floor_normal_x"] = 0.2
        assertions = dolphin_agent.load_assertions(
            {"assertions": [assertion], "actions": []}
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )
        self.assertFalse(reports[0]["ok"])
        self.assertIn("floor_normal.x", "\n".join(reports[0]["failures"]))

        events = self.player_state_window_events()
        events[-1]["payload"]["floor_normal"] = {"x": -0.75, "y": 0.66}
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )
        self.assertTrue(reports[0]["ok"], reports[0]["failures"])

    def test_player_state_window_assertion_requires_clone_without_fixed_slot(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["require_floor_clone"] = True
        assertions = dolphin_agent.load_assertions(
            {"assertions": [assertion], "actions": []}
        )
        events = self.player_state_window_events()

        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )
        self.assertFalse(reports[0]["ok"])
        self.assertIn("floor clone identity", "\n".join(reports[0]["failures"]))

        events[-1]["payload"]["floor_clone_slot"] = 8
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)
            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )
        self.assertTrue(reports[0]["ok"], reports[0]["failures"])

    def test_player_state_window_assertion_reports_mismatch(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["floor_material"] = 7
        assertion["x"] = 30.0
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        failures = "\n".join(reports[0]["failures"])
        self.assertIn("matching player.state rows", failures)
        self.assertIn("floor_material", failures)
        self.assertIn("x delta", failures)

    def test_player_state_window_assertion_matches_floor_index_any(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion.pop("floor_index")
        assertion["floor_index_any"] = [1, 2, 3]
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])

    def test_player_state_window_assertion_reports_floor_index_any_mismatch(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion.pop("floor_index")
        assertion["floor_index_any"] = [8, 9]
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertIn("floor_index", "\n".join(reports[0]["failures"]))

    def test_player_state_window_assertion_accepts_sustained_matched_run(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["min_rows"] = 3
        assertion["min_consecutive_rows"] = 3
        assertion["min_matched_span_frames"] = 2
        assertion["max_frame_gap"] = 1
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_run_events([112, 113, 114]))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(3, reports[0]["report"]["best_matched_run"]["row_count"])
        self.assertEqual(2, reports[0]["report"]["best_matched_run"]["span_frames"])

    def test_player_state_window_assertion_rejects_sparse_matched_rows_when_continuity_required(
        self,
    ) -> None:
        assertion = self.player_state_window_assertion()
        assertion["min_rows"] = 2
        assertion["min_consecutive_rows"] = 2
        assertion["min_matched_span_frames"] = 2
        assertion["max_frame_gap"] = 1
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.player_state_window_run_events([112, 115]))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        failures = "\n".join(reports[0]["failures"])
        self.assertIn("consecutive matching player.state rows", failures)
        self.assertIn("matched player.state span", failures)
        self.assertEqual(2, reports[0]["report"]["matched_rows"])

    def test_player_state_window_assertion_splits_run_on_nonmatching_considered_row(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["min_rows"] = 2
        assertion["min_consecutive_rows"] = 2
        assertion.pop("max_frame_gap", None)
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(
                events_path,
                self.player_state_window_run_events(
                    [112, 113, 114],
                    payload_overrides={113: {"floor_material": 7}},
                ),
            )

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertEqual(2, reports[0]["report"]["matched_rows"])
        self.assertEqual(
            [1, 1],
            [run["row_count"] for run in reports[0]["report"]["matched_runs"]],
        )
        self.assertIn("consecutive matching player.state rows", "\n".join(reports[0]["failures"]))

    def test_player_state_window_assertion_uses_best_span_run_independently(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["min_rows"] = 5
        assertion["min_consecutive_rows"] = 3
        assertion["min_matched_span_frames"] = 10
        assertion["frame_window"] = 60
        assertion.pop("max_frame_gap", None)
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(
                events_path,
                self.player_state_window_run_events(
                    [112, 113, 114, 115, 130, 140],
                    payload_overrides={115: {"floor_material": 7}},
                ),
            )

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        report = reports[0]["report"]
        self.assertEqual(3, report["best_matched_run_by_count"]["row_count"])
        self.assertEqual(2, report["best_matched_run_by_count"]["span_frames"])
        self.assertEqual(2, report["best_matched_run_by_span"]["row_count"])
        self.assertEqual(10, report["best_matched_run_by_span"]["span_frames"])

    def test_player_state_window_assertion_uses_package_summary_defaults(self) -> None:
        assertion = self.player_state_window_assertion()
        for key in ("custom_stage_dat_path", "stage_select_load_id", "internal_stage_id", "stage_key"):
            assertion.pop(key)
        assertion["package_summary"] = "summary.json"
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.write_package_summary(
                root / "summary.json",
                slot_index=5,
                stage_json=META_STAGE_TEST_SUITE / "13_battlefield_original.json",
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            {
                "custom_stage_dat_path": "/GrCp05.dat",
                "custom_stage_sss_slot": 5,
                "internal_stage_id": 36,
                "scene_key": "training_match",
                "stage_identity_latched": True,
                "stage_key": "battlefield",
                "stage_select_load_id": 31,
            },
            reports[0]["report"]["filters"],
        )

    def test_player_state_window_assertion_reports_package_summary_conflict(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["package_summary"] = "summary.json"
        assertion["custom_stage_dat_path"] = "/GrCp04.dat"
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.write_package_summary(
                root / "summary.json",
                slot_index=5,
                stage_json=META_STAGE_TEST_SUITE / "13_battlefield_original.json",
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.player_state_window_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "conflicts with package_summary")

    def test_player_state_window_assertion_reports_identity_drift_when_required(self) -> None:
        assertion = self.player_state_window_assertion()
        assertion["require_match_identity_stable"] = True
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        events = self.player_state_window_events()
        events.append(
            {
                "kind": "match.state",
                "frame": 118,
                "payload": {
                    "scene_key": "training_match",
                    "stage_identity_latched": True,
                    "custom_stage_dat_path": "/GrCp04.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "custom_stage_sss_slot": 5,
                },
            }
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(
            "\n".join(reports[0]["failures"]),
            "match.state row\\(s\\) in window failed required identity filters",
        )
        self.assertEqual(1, len(reports[0]["report"]["identity_drift_rows"]))

    def test_stage_select_navigation_assertion_passes(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "slot_7_navigation",
                    "type": "stage_select_navigation",
                    "expected_path": [0, 1, 3, 5, 7],
                    "exact_path": True,
                    "visible_count": 8,
                    "visible_slots": [0, 1, 2, 3, 4, 5, 6, 7],
                    "selected_slot": 7,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "require_normal_hover": True,
                    "require_stage_identity_latched": True,
                    "min_match_rows": 60,
                    "min_player_rows": 1,
                    "required_player_ports": [1],
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, self.stage_select_navigation_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual([0, 1, 3, 5, 7], reports[0]["report"]["slot_path"])
        self.assertEqual(64, reports[0]["report"]["match_rows"])
        self.assertEqual([1], reports[0]["report"]["player_ports"])

    def test_stage_select_navigation_assertion_uses_package_summary_defaults(
        self,
    ) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "slot_7_navigation",
                    "type": "stage_select_navigation",
                    "package_summary": "summary.json",
                    "selected_slot": 7,
                    "require_normal_hover": True,
                    "require_stage_identity_latched": True,
                    "min_match_rows": 60,
                    "min_player_rows": 1,
                    "required_player_ports": [1],
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.write_package_summary(
                root / "summary.json",
                slot_index=7,
                stage_json=META_STAGE_TEST_SUITE / "13_battlefield_original.json",
                visible_slots=[0, 1, 2, 3, 4, 5, 6, 7],
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.stage_select_navigation_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual([0, 1, 3, 5, 7], reports[0]["report"]["expected_path"])
        self.assertEqual("/GrCp07.dat", reports[0]["report"]["dat_path"])
        self.assertEqual(31, reports[0]["report"]["expected_stage_select_load_id"])
        self.assertEqual(36, reports[0]["report"]["expected_internal_stage_id"])
        self.assertEqual("battlefield", reports[0]["report"]["expected_stage_key"])

    def test_package_summary_assertion_rejects_launched_iso_mismatch(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "slot_7_navigation",
                    "type": "stage_select_navigation",
                    "package_summary": "summary.json",
                    "selected_slot": 7,
                    "require_stage_identity_latched": True,
                    "min_match_rows": 60,
                    "min_player_rows": 1,
                    "required_player_ports": [1],
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            expected_iso = root / "expected.iso"
            launched_iso = root / "launched.iso"
            expected_iso.write_bytes(b"expected package iso")
            launched_iso.write_bytes(b"different package iso")
            summary_path = root / "summary.json"
            self.write_package_summary(
                summary_path,
                slot_index=7,
                stage_json=META_STAGE_TEST_SUITE / "13_battlefield_original.json",
                visible_slots=[0, 1, 2, 3, 4, 5, 6, 7],
            )
            summary = json.loads(summary_path.read_text())
            summary["output_iso"] = str(expected_iso)
            summary["output_iso_file"] = dolphin_agent.file_manifest(expected_iso)
            summary_path.write_text(json.dumps(summary))
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.stage_select_navigation_events())

            correct_reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
                iso_path=expected_iso,
            )
            mismatched_reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
                iso_path=launched_iso,
            )

        self.assertTrue(correct_reports[0]["ok"], correct_reports[0]["failures"])
        self.assertFalse(mismatched_reports[0]["ok"])
        self.assertRegex(
            "\n".join(mismatched_reports[0]["failures"]),
            "output_iso .*does not match",
        )

    def test_stage_select_navigation_assertion_reports_package_summary_conflict(
        self,
    ) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "slot_7_navigation",
                    "type": "stage_select_navigation",
                    "package_summary": "summary.json",
                    "expected_path": [0, 3, 7],
                    "selected_slot": 7,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self.write_package_summary(
                root / "summary.json",
                slot_index=7,
                stage_json=META_STAGE_TEST_SUITE / "13_battlefield_original.json",
                visible_slots=[0, 1, 2, 3, 4, 5, 6, 7],
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.stage_select_navigation_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "conflicts with package_summary")

    def test_stage_select_navigation_assertion_reports_route_drift(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "slot_7_navigation",
                    "type": "stage_select_navigation",
                    "expected_path": [0, 1, 3, 5, 7],
                    "exact_path": True,
                    "visible_count": 8,
                    "selected_slot": 7,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "require_stage_identity_latched": True,
                }
            ],
            "actions": [],
        }
        events = [
            event
            for event in self.stage_select_navigation_events()
            if not (
                event.get("kind") == "stage_select.state"
                    and event.get("payload", {}).get("slot_index") == 5
            )
        ]
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "slot path mismatch")

    def test_stage_select_navigation_assertion_reports_stage_identity_drift(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "slot_7_navigation",
                    "type": "stage_select_navigation",
                    "expected_path": [0, 1, 3, 5, 7],
                    "selected_slot": 7,
                    "custom_stage_dat_path": "/GrCp07.dat",
                    "stage_select_load_id": 31,
                    "internal_stage_id": 36,
                    "stage_key": "battlefield",
                    "require_stage_identity_latched": True,
                    "min_match_rows": 1,
                }
            ],
            "actions": [],
        }
        events = self.stage_select_navigation_events()
        for event in events:
            payload = event.get("payload")
            if event.get("kind") == "match.state" and isinstance(payload, dict):
                payload["stage_select_load_id"] = 2
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            events_path = Path(temp_dir) / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "no match.state")

    def test_spawn_positions_assertion_passes(self) -> None:
        scenario = {"assertions": [self.spawn_positions_assertion()], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.spawn_position_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual("melee.spawn_positions_report/v1", reports[0]["report"]["schema"])
        self.assertEqual(4, reports[0]["report"]["observed_count"])
        self.assertEqual(100, reports[0]["report"]["ports"][0]["observed"]["frame"])

    def test_spawn_positions_assertion_reports_position_mismatch(self) -> None:
        assertion = self.spawn_positions_assertion()
        assertion["expected_positions"] = [{"port": 1, "x": -40.0, "y": 10.0}]
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.spawn_position_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "spawn delta")

    def test_spawn_positions_assertion_reports_missing_port(self) -> None:
        assertion = self.spawn_positions_assertion()
        assertion["expected_positions"] = [{"port": 1, "x": -30.0, "y": 10.0}]
        assertion["ports"] = [1]
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        events = [
            event
            for event in self.spawn_position_events()
            if not (
                event.get("kind") == "player.state"
                and isinstance(event.get("payload"), dict)
                and event["payload"].get("port") == 1
            )
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            events_path = root / "events.jsonl"
            self.write_events(events_path, events)

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex(reports[0]["failures"][0], "port 1")

    def test_spawn_positions_assertion_reads_stage_json_source(self) -> None:
        assertion = self.spawn_positions_assertion()
        assertion.pop("expected_positions")
        assertion["stage_json"] = "stage.json"
        assertion["ports"] = [1, 2]
        scenario = {"assertions": [assertion], "actions": []}
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "stage.json").write_text(
                json.dumps(
                    {
                        "spawnPoints": [
                            {"player": 1, "x": -30.0, "y": 10.0},
                            {"player": 2, "x": -10.0, "y": 10.0},
                        ]
                    }
                )
            )
            events_path = root / "events.jsonl"
            self.write_events(events_path, self.spawn_position_events())

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(2, reports[0]["report"]["expected_count"])

    def test_custom_sss_visual_assertion_passes(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss",
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "visible_count": 2,
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "allow_hidden_slots": True,
                    "debug_overlay": "overlay.png",
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            self.write_custom_sss_image(screenshot)
            self.write_events(events_path, self.custom_sss_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )
            overlay_exists = Path(reports[0]["report"]["debug_overlay"]).is_file()

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual("melee.custom_sss_visual_report/v1", reports[0]["report"]["schema"])
        self.assertTrue(reports[0]["report"]["telemetry"]["ok"])
        self.assertTrue(overlay_exists)

    def test_custom_sss_visual_assertion_checks_selected_name_when_required(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss",
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "visible_count": 2,
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "require_selected_name": True,
                    "allow_hidden_slots": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            self.write_custom_sss_image(screenshot, selected_name_readout=True)
            self.write_events(events_path, self.custom_sss_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertTrue(reports[0]["report"]["selected_name"]["checked"])

    def test_custom_sss_visual_assertion_reports_missing_selected_name(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss",
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "visible_count": 2,
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "require_selected_name": True,
                    "allow_hidden_slots": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            self.write_custom_sss_image(screenshot)
            self.write_events(events_path, self.custom_sss_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "selected stage name readout")

    def test_custom_sss_visual_assertion_reports_visual_failure(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss",
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "visible_count": 2,
                    "selected_slot": 0,
                    "allow_hidden_slots": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            self.write_custom_sss_image(screenshot, wrong_size=True)
            self.write_events(events_path, self.custom_sss_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "unsupported screenshot size")

    def test_custom_sss_visual_assertion_uses_package_summary(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss",
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "package_summary": "summary.json",
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "allow_hidden_slots": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            (root / "summary.json").write_text(
                json.dumps(
                    {
                        "stages": [
                            {"slot_index": 0, "menu_name": "A"},
                            {"slot_index": 1, "menu_name": "B"},
                        ]
                    }
                )
            )
            self.write_custom_sss_image(screenshot)
            self.write_events(events_path, self.custom_sss_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertEqual(
            str((root / "summary.json").resolve()),
            reports[0]["report"]["package_summary"],
        )

    def test_custom_sss_visual_assertion_checks_metadata_telemetry(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss",
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "package_summary": "summary.json",
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "require_metadata_telemetry": True,
                    "allow_hidden_slots": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            (root / "summary.json").write_text(
                json.dumps(
                    {
                        "stages": [
                            {
                                "slot_index": 0,
                                "menu_name": "A",
                                "menu_icon": "FORGE",
                                "menu_color": [44, 128, 148, 222],
                                "menu_style": 0,
                                "custom_dat_path": "/GrCp00.dat",
                                "load_id": 31,
                                "runtime_stage_id": 36,
                                "physical_stage_id": 36,
                            },
                            {
                                "slot_index": 1,
                                "menu_name": "B",
                                "menu_icon": "GALE",
                                "menu_color": [88, 154, 92, 222],
                                "menu_style": 1,
                                "custom_dat_path": "/GrCp01.dat",
                                "load_id": 28,
                                "runtime_stage_id": 28,
                                "physical_stage_id": 28,
                            },
                        ]
                    }
                )
            )
            self.write_custom_sss_image(screenshot)
            self.write_events(
                events_path,
                [self.custom_sss_metadata_event(), *self.custom_sss_events(screenshot)],
            )

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])
        self.assertTrue(reports[0]["report"]["metadata_telemetry"]["ok"])

    def test_custom_sss_visual_assertion_reports_metadata_telemetry_failure(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss",
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "package_summary": "summary.json",
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "require_metadata_telemetry": True,
                    "allow_hidden_slots": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            (root / "summary.json").write_text(
                json.dumps(
                    {
                        "stages": [
                            {
                                "slot_index": 0,
                                "menu_name": "A",
                                "custom_dat_path": "/GrCp00.dat",
                            },
                            {"slot_index": 1, "menu_name": "B"},
                        ]
                    }
                )
            )
            self.write_custom_sss_image(screenshot)
            self.write_events(
                events_path,
                [
                    self.custom_sss_metadata_event(dat_path="/GrCp07.dat"),
                    *self.custom_sss_events(screenshot),
                ],
            )

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "metadata telemetry")
        self.assertRegex("\n".join(reports[0]["failures"]), "custom_stage_dat_path")

    def test_custom_sss_visual_assertion_reports_required_telemetry_failure(self) -> None:
        scenario = {
            "assertions": [
                {
                    "id": "sss",
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "visible_count": 2,
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "allow_hidden_slots": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            self.write_custom_sss_image(screenshot)
            self.write_events(events_path, self.custom_sss_events(screenshot, saved_frame=8))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "screenshot.saved")

    def test_custom_sss_visual_assertion_honors_allow_hidden_slots(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "visible_count": 2,
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "allow_hidden_slots": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            self.write_custom_sss_image(screenshot, hidden_background_slot=6)
            self.write_events(events_path, self.custom_sss_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertTrue(reports[0]["ok"], reports[0]["failures"])

    def test_custom_sss_visual_assertion_checks_cursor_alignment_when_required(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "visible_count": 2,
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "allow_hidden_slots": True,
                    "require_cursor_alignment": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            self.write_custom_sss_image(screenshot)
            self.write_events(events_path, self.custom_sss_events(screenshot, hover_slot=1))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "custom_stage_hover_sss_slot")

    def test_custom_sss_visual_assertion_checks_menu_metadata_when_required(self) -> None:
        scenario = {
            "assertions": [
                {
                    "type": "custom_sss_visual",
                    "screenshot": "sss.png",
                    "package_summary": "summary.json",
                    "selected_slot": 0,
                    "require_telemetry": True,
                    "allow_hidden_slots": True,
                    "require_menu_metadata": True,
                    "require_icon_style": True,
                }
            ],
            "actions": [],
        }
        assertions = dolphin_agent.load_assertions(scenario)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            screenshot = root / "sss.png"
            events_path = root / "events.jsonl"
            (root / "summary.json").write_text(
                json.dumps({"stages": [{"slot_index": 0}]})
            )
            self.write_custom_sss_image(screenshot, visible_count=1)
            self.write_events(events_path, self.custom_sss_events(screenshot))

            reports = dolphin_agent.evaluate_scenario_assertions(
                assertions,
                events_path=events_path,
                root=root,
            )

        self.assertFalse(reports[0]["ok"])
        self.assertRegex("\n".join(reports[0]["failures"]), "menu_name metadata")
        self.assertRegex("\n".join(reports[0]["failures"]), "menu_icon metadata")


class DolphinLaunchConfigTests(unittest.TestCase):
    def test_visual_keepalive_submits_periodic_overwriting_screenshots(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / ".runtime/control"
            control.mkdir(parents=True)
            actions = dolphin_agent.validate_scenario(
                {
                    "actions": [
                        {"id": "stop", "type": "stop", "at": {"frame": 1800}}
                    ]
                }
            )

            report = dolphin_agent.prepare_visual_keepalive(
                root=root,
                control=control,
                actions=actions,
                interval_frames=600,
            )

            batches = sorted((control / "actions.d").glob("*.json"))
            payloads = [json.loads(path.read_text()) for path in batches]
            self.assertEqual(3, report["submitted_count"])
            self.assertEqual([600, 1200, 1800], [row["trigger"]["frame"] for row in payloads])
            self.assertEqual(1, len({row["path"] for row in payloads}))

    def test_visual_keepalive_zero_disables_periodic_screenshots(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            control = root / ".runtime/control"
            control.mkdir(parents=True)

            report = dolphin_agent.prepare_visual_keepalive(
                root=root,
                control=control,
                actions=[],
                interval_frames=0,
            )

            self.assertIsNotNone(report)
            self.assertFalse(report["enabled"])
            self.assertEqual(0, report["submitted_count"])
            self.assertEqual([], list((control / "actions.d").glob("*.json")))

    def test_auto_graphics_profile_uses_metal_for_screenshots(self) -> None:
        actions = dolphin_agent.validate_scenario(
            {
                "actions": [
                    {
                        "id": "capture",
                        "type": "screenshot",
                        "path": ".runtime/artifacts/capture.png",
                        "at": {"frame": 10},
                    }
                ]
            }
        )

        profile, overrides = dolphin_agent.resolve_graphics_profile(
            "auto", actions=actions
        )

        self.assertEqual("visual", profile)
        self.assertIn("Dolphin.Core.GFXBackend=Metal", overrides)
        self.assertIn("Dolphin.Core.CPUThread=False", overrides)
        self.assertNotIn("Dolphin.Core.GFXBackend=Null", overrides)

    def test_auto_graphics_profile_uses_null_for_telemetry_only(self) -> None:
        actions = dolphin_agent.validate_scenario(
            {"actions": [{"id": "stop", "type": "stop", "at": {"frame": 10}}]}
        )

        profile, overrides = dolphin_agent.resolve_graphics_profile(
            "auto", actions=actions
        )

        self.assertEqual("functional", profile)
        self.assertIn("Dolphin.Core.GFXBackend=Null", overrides)
        self.assertNotIn("Dolphin.Core.CPUThread=False", overrides)

    def test_functional_graphics_profile_rejects_visual_actions(self) -> None:
        actions = dolphin_agent.validate_scenario(
            {
                "actions": [
                    {
                        "id": "capture",
                        "type": "screenshot",
                        "path": ".runtime/artifacts/capture.png",
                        "at": {"frame": 10},
                    }
                ]
            }
        )

        with self.assertRaisesRegex(ValueError, "cannot run screenshot or video"):
            dolphin_agent.resolve_graphics_profile("functional", actions=actions)

    def test_graphics_profile_report_rejects_null_visual_evidence(self) -> None:
        actions = dolphin_agent.validate_scenario(
            {
                "actions": [
                    {
                        "id": "capture",
                        "type": "screenshot",
                        "path": ".runtime/artifacts/capture.png",
                        "at": {"frame": 10},
                    }
                ]
            }
        )

        report = dolphin_agent.graphics_profile_report(
            selected_profile="visual",
            config_overrides=["Dolphin.Core.GFXBackend=Null"],
            actions=actions,
        )

        self.assertFalse(report["ok"])
        self.assertEqual("Null", report["backend"])
        self.assertTrue(report["visual_actions_present"])

    def test_atomic_control_write_stages_outside_watched_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            actions = Path(temp_dir) / "actions.d"
            target = actions / "queued-action.json"

            dolphin_agent.write_json_atomic(target, {"ready": True})

            self.assertEqual({"ready": True}, json.loads(target.read_text()))
            self.assertEqual([target], [path for path in actions.iterdir() if path.is_file()])
            self.assertEqual([], list((actions / ".atomic-write").iterdir()))

    def test_default_dolphin_config_mutes_audio(self) -> None:
        self.assertIn("Backend = No Audio Output", dolphin_agent.DOLPHIN_INI_TEMPLATE)
        self.assertIn("Volume = 0", dolphin_agent.DOLPHIN_INI_TEMPLATE)
        self.assertIn("Muted = True", dolphin_agent.DOLPHIN_INI_TEMPLATE)
        self.assertIn(
            "Dolphin.DSP.Backend=No Audio Output",
            dolphin_agent.DEFAULT_DOLPHIN_CONFIG_OVERRIDES,
        )
        self.assertIn("Dolphin.DSP.Volume=0", dolphin_agent.DEFAULT_DOLPHIN_CONFIG_OVERRIDES)
        self.assertIn("Dolphin.DSP.Muted=True", dolphin_agent.DEFAULT_DOLPHIN_CONFIG_OVERRIDES)

    def test_default_pipe_profile_stays_fully_qualified(self) -> None:
        config = dolphin_agent.build_gc_pad_config()

        self.assertIn("Device = Pipe/0/bot", config)
        self.assertIn("Buttons/A = `Pipe/0/bot:Button A`", config)
        self.assertNotIn("Quartz/0/Keyboard", config)

    def test_pipe_trigger_clicks_and_pressure_use_separate_gcpad_controls(self) -> None:
        config = configparser.ConfigParser(interpolation=None)
        config.read_string(dolphin_agent.build_gc_pad_config())

        # Dolphin's MixedTriggers reads L/R as digital clicks and L-Analog /
        # R-Analog as pressure. The ordinary Buttons group has no L/R controls.
        for index, pipe_name in enumerate(dolphin_agent.PIPE_NAMES, start=1):
            with self.subTest(pad=index):
                section = config[f"GCPad{index}"]
                for trigger in ("L", "R"):
                    self.assertEqual(
                        f"`Pipe/0/{pipe_name}:Button {trigger}`",
                        section[f"Triggers/{trigger}"],
                    )
                    self.assertEqual(
                        f"`Pipe/0/{pipe_name}:Axis {trigger} +`",
                        section[f"Triggers/{trigger}-Analog"],
                    )
                    self.assertNotIn(f"Buttons/{trigger}", section)

    def test_keyboard_profile_is_p1_only(self) -> None:
        config = dolphin_agent.build_keyboard_gc_pad_config()

        self.assertIn("Device = Quartz/0/Keyboard & Mouse", config)
        self.assertIn("Buttons/A = `X`", config)
        self.assertIn("Buttons/Start = `Return`", config)
        self.assertNotIn("Pipe/0/bot", config)
        p2 = config.split("[GCPad2]", 1)[1].split("[GCPad3]", 1)[0]
        self.assertNotIn("Buttons/A", p2)

    def test_prepare_runtime_keyboard_profile_writes_isolated_user_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            runtime = dolphin_agent.ensure_runtime(root, input_profile="keyboard")
            pad_config = (runtime["user"] / "Config/GCPadNew.ini").read_text()
            dolphin_config = (runtime["user"] / "Config/Dolphin.ini").read_text()

        self.assertIn("Buttons/A = `X`", pad_config)
        self.assertIn("SIDevice1 = 0", dolphin_config)

    def test_prepare_runtime_pipe_profile_uses_repo_local_gci_card(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            runtime = dolphin_agent.ensure_runtime(root, input_profile="pipe")
            dolphin_config = (runtime["user"] / "Config/Dolphin.ini").read_text()

        self.assertIn("SlotA = 8", dolphin_config)

    def test_prepare_runtime_adapter_profile_uses_usb_adapter_for_all_ports(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            runtime = dolphin_agent.ensure_runtime(root, input_profile="adapter")
            dolphin_config = (runtime["user"] / "Config/Dolphin.ini").read_text()

        for port in range(4):
            self.assertIn(f"SIDevice{port} = 12", dolphin_config)
        self.assertIn("SlotA = 8", dolphin_config)

    def test_kill_existing_dolphin_processes_terminates_marker_and_matching_pids(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = root / ".runtime"
            dolphin = root / "Dolphin"
            dolphin.write_text("")
            dolphin_agent.write_json_atomic(
                dolphin_agent.manual_launch_live_path(runtime),
                {
                    "schema": dolphin_agent.MANUAL_LAUNCH_LIVE_SCHEMA,
                    "pid": 101,
                    "receipt_path": str(runtime / "receipt.json"),
                },
            )

            with (
                mock.patch.object(dolphin_agent, "process_is_running", return_value=True),
                mock.patch.object(dolphin_agent, "matching_dolphin_process_ids", return_value={202}),
                mock.patch.object(dolphin_agent, "terminate_process_id", return_value=True) as terminate,
            ):
                report = dolphin_agent.kill_existing_dolphin_processes(runtime, dolphin)

            marker_exists = dolphin_agent.manual_launch_live_path(runtime).exists()

        self.assertEqual([101, 202], report["pids"])
        self.assertEqual([101, 202], report["terminated"])
        self.assertEqual([], report["failed"])
        self.assertFalse(marker_exists)
        self.assertEqual([mock.call(101), mock.call(202)], terminate.call_args_list)


class DolphinManualLaunchTests(unittest.TestCase):
    def test_manual_launch_starts_dolphin_with_runtime_env_and_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            offsets = root / "game.iso.offsets.json"
            iso.write_bytes(b"GALE01")
            offsets.write_text("{}")
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            nogui_dolphin = root / "dolphin-emu-nogui"
            dolphin.rename(nogui_dolphin)
            dolphin = nogui_dolphin
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=["GFX.Settings.InternalResolution=2"],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )
            popen_calls: list[dict[str, object]] = []

            class FakeProcess:
                pid = 4321
                returncode = None

                def wait(self, timeout: float | None = None) -> int:
                    return 0

                def terminate(self) -> None:
                    return None

                def kill(self) -> None:
                    return None

            def fake_popen(command: list[str], **kwargs: object) -> FakeProcess:
                popen_calls.append({"command": command, **kwargs})
                env = kwargs["env"]
                self.assertIsInstance(env, dict)
                control_dir = Path(str(env["MELEE_DOLPHIN_CONTROL_DIR"]))
                (control_dir / "events.jsonl").write_text(
                    json.dumps(
                        {
                            "kind": "agent.launch.context",
                            "frame": 1,
                            "payload": {
                                "control_dir": str(control_dir),
                                "control_env_present": True,
                                "offsets_env": str(offsets.resolve()),
                                "offsets_env_present": True,
                                "offsets_loaded": True,
                                "offsets_source_path": str(offsets.resolve()),
                            },
                        }
                    )
                    + "\n"
                )
                return FakeProcess()

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen", side_effect=fake_popen),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                result = dolphin_agent.launch_manual(args)

            output = json.loads(stdout.getvalue())
            receipt_path = Path(output["receipt_path"])
            receipt = json.loads(receipt_path.read_text())
            live_marker = json.loads(
                dolphin_agent.manual_launch_live_path(root / ".runtime").read_text()
            )
            control = root / ".runtime/control"

        self.assertEqual(0, result)
        self.assertEqual("launched", output["status"])
        self.assertEqual(4321, receipt["pid"])
        self.assertEqual("macos", receipt["platform"])
        self.assertEqual("keyboard", receipt["input_profile"])
        self.assertFalse(receipt["user_visible_dolphin_confirmed"])
        self.assertEqual(
            dolphin_agent.DOLPHIN_LAUNCH_PROFILE_SCHEMA,
            receipt["launch_profile"]["schema"],
        )
        self.assertEqual("launch-manual", receipt["launch_profile"]["runner"])
        self.assertEqual("keyboard", receipt["launch_profile"]["input_profile"])
        self.assertTrue(receipt["launch_profile"]["manual_launch"])
        self.assertFalse(receipt["visual_only"])
        self.assertTrue(receipt["agent_telemetry_supported"])
        self.assertTrue(receipt["harness_comparable"])
        self.assertIsInstance(receipt["started_at_ns"], int)
        self.assertTrue(receipt["agent_launch_context"]["present"])
        self.assertTrue(receipt["agent_launch_context"]["ok"])
        self.assertEqual(0.0, receipt["agent_launch_context"]["timeout_seconds"])
        self.assertTrue(receipt["launch_profile"]["agent_telemetry_supported"])
        self.assertTrue(receipt["launch_profile"]["harness_comparable"])
        self.assertEqual(
            [],
            receipt["launch_profile"]["manual_headless_comparability"]["failures"],
        )
        self.assertTrue(receipt["launch_profile"]["audio_suppression"]["ok"])
        self.assertEqual(dolphin_agent.MANUAL_LAUNCH_LIVE_SCHEMA, live_marker["schema"])
        self.assertEqual(4321, live_marker["pid"])
        self.assertEqual(str(iso.resolve()), receipt["iso"]["path"])
        self.assertEqual(str(offsets.resolve()), receipt["offsets"]["path"])
        self.assertIn("--platform=macos", popen_calls[0]["command"])
        self.assertIn(f"--user={root / '.runtime/dolphin-user'}", popen_calls[0]["command"])
        self.assertIn("Dolphin.Core.EmulationSpeed=1.0", popen_calls[0]["command"])
        self.assertIn("Graphics.Settings.InternalResolution=2", popen_calls[0]["command"])
        env = popen_calls[0]["env"]
        self.assertIsInstance(env, dict)
        self.assertEqual(str(control), env["MELEE_DOLPHIN_CONTROL_DIR"])
        self.assertEqual(str(offsets.resolve()), env["MELEE_DOLPHIN_OFFSETS"])

    def test_manual_launch_without_agent_context_is_not_harness_comparable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            offsets = root / "game.iso.offsets.json"
            iso.write_bytes(b"GALE01")
            offsets.write_text("{}")
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                package_summary=None,
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )

            class FakeProcess:
                pid = 4322
                returncode = None

                def wait(self, timeout: float | None = None) -> int:
                    return 0

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen", return_value=FakeProcess()),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                result = dolphin_agent.launch_manual(args)

            receipt = json.loads(stdout.getvalue())["receipt"]

        self.assertEqual(0, result)
        self.assertTrue(receipt["agent_telemetry_supported"])
        self.assertFalse(receipt["harness_comparable"])
        self.assertFalse(receipt["launch_profile"]["harness_comparable"])
        self.assertFalse(receipt["agent_launch_context"]["present"])
        self.assertIn(
            "agent.launch.context was not confirmed",
            "\n".join(receipt["launch_profile"]["manual_headless_comparability"]["failures"]),
        )

    def test_manual_launch_writes_package_summary_guard_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "package.iso"
            offsets = root / "package.iso.offsets.json"
            summary = root / "package.summary.json"
            iso.write_bytes(b"package iso")
            offsets.write_text("{}")
            write_launch_package_summary(summary, iso=iso, offsets=offsets)
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                package_summary=str(summary),
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )

            class FakeProcess:
                pid = 43
                returncode = None

                def wait(self, timeout: float | None = None) -> int:
                    return 0

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen", return_value=FakeProcess()),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                result = dolphin_agent.launch_manual(args)

            output = json.loads(stdout.getvalue())
            receipt = output["receipt"]
            guard = receipt["package_summary_guard"]
            profile_guard = receipt["launch_profile"]["package_summary_guard"]

        self.assertEqual(0, result)
        self.assertTrue(guard["ok"])
        self.assertEqual(guard, receipt["package_summary"])
        self.assertEqual(guard, profile_guard)
        self.assertEqual(str(summary.resolve()), guard["path"])
        self.assertEqual(str(iso.resolve()), guard["selected_iso"]["path"])
        self.assertEqual(str(offsets.resolve()), guard["selected_offsets"]["path"])

    def test_manual_launch_auto_discovers_package_summary_guard_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "package.iso"
            offsets = root / "package.iso.offsets.json"
            summary = root / "package.summary.json"
            iso.write_bytes(b"package iso")
            offsets.write_text("{}")
            write_launch_package_summary(summary, iso=iso, offsets=offsets)
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                package_summary=None,
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )

            class FakeProcess:
                pid = 44
                returncode = None

                def wait(self, timeout: float | None = None) -> int:
                    return 0

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen", return_value=FakeProcess()),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                result = dolphin_agent.launch_manual(args)

            receipt = json.loads(stdout.getvalue())["receipt"]
            guard = receipt["package_summary_guard"]

        self.assertEqual(0, result)
        self.assertTrue(guard["ok"])
        self.assertTrue(guard["auto_discovered"])
        self.assertEqual(str(summary.resolve()), guard["path"])

    def test_manual_launch_package_summary_mismatch_fails_before_popen(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            selected_iso = root / "selected.iso"
            selected_offsets = root / "selected.iso.offsets.json"
            expected_iso = root / "expected.iso"
            expected_offsets = root / "expected.iso.offsets.json"
            summary = root / "package.summary.json"
            selected_iso.write_bytes(b"selected iso")
            selected_offsets.write_text("{}")
            expected_iso.write_bytes(b"expected iso")
            expected_offsets.write_text("{}")
            write_launch_package_summary(summary, iso=expected_iso, offsets=expected_offsets)
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(selected_iso),
                dolphin=str(dolphin),
                offsets=str(selected_offsets),
                package_summary=str(summary),
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent, "ensure_runtime") as ensure_runtime,
                mock.patch.object(dolphin_agent.subprocess, "Popen") as popen,
            ):
                with self.assertRaisesRegex(RuntimeError, "invalid launch package summary"):
                    dolphin_agent.launch_manual(args)

        popen.assert_not_called()
        ensure_runtime.assert_not_called()

    def test_manual_launch_without_offsets_omits_offsets_env(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            iso.write_bytes(b"GALE01")
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )
            popen_calls: list[dict[str, object]] = []

            class FakeProcess:
                pid = 12

                def wait(self, timeout: float | None = None) -> int:
                    return 0

            def fake_popen(command: list[str], **kwargs: object) -> FakeProcess:
                popen_calls.append({"command": command, **kwargs})
                return FakeProcess()

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen", side_effect=fake_popen),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                result = dolphin_agent.launch_manual(args)

            output = json.loads(stdout.getvalue())

        self.assertEqual(0, result)
        self.assertIsNone(output["receipt"]["offsets"])
        env = popen_calls[0]["env"]
        self.assertIsInstance(env, dict)
        self.assertNotIn("MELEE_DOLPHIN_OFFSETS", env)

    def test_manual_launch_rejects_uninstrumented_dolphin_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            iso.write_bytes(b"GALE01")
            dolphin = write_uninstrumented_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen") as popen,
            ):
                with self.assertRaisesRegex(RuntimeError, "missing required agent telemetry"):
                    dolphin_agent.launch_manual(args)

        popen.assert_not_called()

    def test_visual_only_manual_launch_marks_receipt_not_harness_comparable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            iso.write_bytes(b"GALE01")
            dolphin = write_uninstrumented_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=True,
                telemetry_timeout=0.0,
            )
            popen_calls: list[dict[str, object]] = []

            class FakeProcess:
                pid = 91

                def wait(self, timeout: float | None = None) -> int:
                    return 0

            def fake_popen(command: list[str], **kwargs: object) -> FakeProcess:
                popen_calls.append({"command": command, **kwargs})
                return FakeProcess()

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen", side_effect=fake_popen),
                contextlib.redirect_stdout(io.StringIO()) as stdout,
            ):
                result = dolphin_agent.launch_manual(args)

            output = json.loads(stdout.getvalue())
            receipt = output["receipt"]

        self.assertEqual(0, result)
        self.assertEqual(1, len(popen_calls))
        env = popen_calls[0]["env"]
        self.assertIsInstance(env, dict)
        self.assertNotIn("MELEE_DOLPHIN_CONTROL_DIR", env)
        self.assertNotIn("MELEE_DOLPHIN_OFFSETS", env)
        self.assertTrue(receipt["visual_only"])
        self.assertFalse(receipt["agent_telemetry_supported"])
        self.assertFalse(receipt["harness_comparable"])
        self.assertIsNone(receipt["agent_launch_context"])
        self.assertTrue(receipt["launch_profile"]["visual_only"])
        self.assertFalse(receipt["launch_profile"]["agent_telemetry_supported"])
        self.assertFalse(receipt["launch_profile"]["harness_comparable"])
        self.assertIsNotNone(receipt["visual_only_limitations"])
        self.assertTrue(receipt["visual_only_limitations"]["agent_control_dir_ignored_by_dolphin"])
        self.assertFalse(receipt["visual_only_limitations"]["queued_actions_supported"])
        self.assertIn(
            "launch is visual-only and not telemetry comparable",
            receipt["launch_profile"]["manual_headless_comparability"]["failures"],
        )

    def test_visual_only_manual_launch_rejects_load_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            state = root / "state.sav"
            iso.write_bytes(b"GALE01")
            state.write_bytes(b"state")
            dolphin = write_uninstrumented_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                load_state=str(state),
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=True,
                telemetry_timeout=0.0,
            )

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen") as popen,
            ):
                with self.assertRaisesRegex(ValueError, "--load-state requires"):
                    dolphin_agent.launch_manual(args)

        popen.assert_not_called()

    def test_visual_only_manual_launch_rejects_pipe_input_profile(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            iso.write_bytes(b"GALE01")
            dolphin = write_uninstrumented_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                package_summary=None,
                load_state=None,
                platform="macos",
                input_profile="pipe",
                config=[],
                detach=True,
                allow_uninstrumented=True,
                telemetry_timeout=0.0,
            )

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen") as popen,
            ):
                with self.assertRaisesRegex(ValueError, "--input-profile pipe requires"):
                    dolphin_agent.launch_manual(args)

        popen.assert_not_called()

    def test_visual_only_manual_launch_rejects_headless_platform(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            iso.write_bytes(b"GALE01")
            dolphin = write_uninstrumented_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                package_summary=None,
                load_state=None,
                platform="headless",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=True,
                telemetry_timeout=0.0,
            )

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen") as popen,
            ):
                with self.assertRaisesRegex(ValueError, "--platform headless requires"):
                    dolphin_agent.launch_manual(args)

        popen.assert_not_called()

    def test_manual_launch_respects_active_runtime_lock(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            iso = root / "game.iso"
            iso.write_bytes(b"GALE01")
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )
            stderr = io.StringIO()
            with (
                dolphin_agent.RuntimeLock(dolphin_agent.runtime_root(root)),
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen") as popen,
                mock.patch.object(sys, "stderr", stderr),
            ):
                result = dolphin_agent.launch_manual(args)

        self.assertEqual(2, result)
        popen.assert_not_called()
        self.assertIn("already owns this runtime", stderr.getvalue())

    def test_detached_manual_launch_blocks_runtime_until_pid_exits(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = dolphin_agent.runtime_root(root)
            runtime.mkdir(parents=True)
            dolphin_agent.write_json_atomic(
                dolphin_agent.manual_launch_live_path(runtime),
                {
                    "schema": dolphin_agent.MANUAL_LAUNCH_LIVE_SCHEMA,
                    "pid": os.getpid(),
                    "receipt_path": str(runtime / "artifacts/manual_launch_receipt.json"),
                },
            )
            stderr = io.StringIO()
            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(sys, "stderr", stderr),
            ):
                result = dolphin_agent.prepare_runtime_command(SimpleNamespace())

        self.assertEqual(2, result)
        self.assertIn("Manual Dolphin launch pid", stderr.getvalue())

    def test_stale_detached_manual_launch_marker_is_cleared(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = dolphin_agent.runtime_root(root)
            runtime.mkdir(parents=True)
            marker = dolphin_agent.manual_launch_live_path(runtime)
            dolphin_agent.write_json_atomic(
                marker,
                {
                    "schema": dolphin_agent.MANUAL_LAUNCH_LIVE_SCHEMA,
                    "pid": 999999999,
                },
            )
            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                result = dolphin_agent.prepare_runtime_command(SimpleNamespace())
            marker_exists = marker.exists()

        self.assertEqual(0, result)
        self.assertFalse(marker_exists)

    def test_manual_launch_clears_stale_control_batches_before_popen(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            runtime = dolphin_agent.ensure_runtime(root)
            (runtime["control"] / "events.jsonl").write_text("{}\n")
            (runtime["inputs"] / "stale.json").write_text("{}")
            (runtime["actions"] / "stale.json").write_text("{}")
            iso = root / "game.iso"
            iso.write_bytes(b"GALE01")
            dolphin = write_fake_dolphin(root, "time.sleep(10)")
            args = SimpleNamespace(
                iso=str(iso),
                dolphin=str(dolphin),
                offsets=None,
                load_state=None,
                platform="macos",
                input_profile="keyboard",
                config=[],
                detach=True,
                allow_uninstrumented=False,
                telemetry_timeout=0.0,
            )

            class FakeProcess:
                pid = 13

                def wait(self, timeout: float | None = None) -> int:
                    return 0

            with (
                mock.patch.object(dolphin_agent, "repo_root", return_value=root),
                mock.patch.object(dolphin_agent.subprocess, "Popen", return_value=FakeProcess()),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                result = dolphin_agent.launch_manual(args)
            events_exists = (runtime["control"] / "events.jsonl").exists()
            input_files = list(runtime["inputs"].iterdir())
            stale_action_files = list(runtime["actions"].glob("stale.json"))

        self.assertEqual(0, result)
        self.assertFalse(events_exists)
        self.assertEqual([], input_files)
        self.assertEqual([], stale_action_files)


class InputCompilationTests(unittest.TestCase):
    def test_compile_steps_tap_releases_buttons(self) -> None:
        entries = dolphin_agent.compile_steps(
            [{"tap": ["START", "A"], "frames": 3}],
            start_frame=10,
            pad=0,
        )

        self.assertEqual(10, entries[0]["frame"])
        self.assertEqual(["A", "START"], entries[0]["buttons"])
        self.assertEqual(13, entries[1]["frame"])
        self.assertEqual([], entries[1]["buttons"])


class PipeSessionTests(unittest.TestCase):
    def test_pipe_session_fails_fast_without_reader(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            pipe_path = Path(temp_dir) / "pad.fifo"
            os.mkfifo(pipe_path)

            with self.assertRaisesRegex(RuntimeError, "no active Dolphin reader"):
                dolphin_agent.PipeSession(pipe_path)


class DolphinAgentCliTests(unittest.TestCase):
    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "tools/dolphin_agent.py", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def assert_cli_error_without_traceback(
        self,
        result: subprocess.CompletedProcess[str],
        expected: str,
    ) -> None:
        self.assertNotEqual(0, result.returncode)
        self.assertIn(expected, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_run_scenario_missing_file_reports_clean_error(self) -> None:
        result = self.run_cli("run-scenario", "--scenario", "/tmp/does-not-exist-scenario.json")

        self.assert_cli_error_without_traceback(result, "does-not-exist-scenario.json")

    def test_run_scenario_rejects_non_positive_timeout(self) -> None:
        result = self.run_cli(
            "run-scenario",
            "--scenario",
            "/tmp/does-not-exist-scenario.json",
            "--timeout",
            "0",
        )

        self.assert_cli_error_without_traceback(result, "must be a positive finite number")

    def test_manual_launch_missing_iso_reports_clean_error(self) -> None:
        result = self.run_cli("launch-manual", "--iso", "/tmp/does-not-exist-game.iso")

        self.assert_cli_error_without_traceback(result, "does-not-exist-game.iso")

    def test_manual_launch_rejects_bad_platform_without_traceback(self) -> None:
        result = self.run_cli(
            "launch-manual",
            "--iso",
            "/tmp/does-not-exist-game.iso",
            "--platform",
            "windows",
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("invalid choice", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_manual_launch_rejects_negative_telemetry_timeout(self) -> None:
        result = self.run_cli(
            "launch-manual",
            "--iso",
            "/tmp/does-not-exist-game.iso",
            "--telemetry-timeout",
            "-0.1",
        )

        self.assert_cli_error_without_traceback(
            result,
            "must be a non-negative finite number",
        )

    def test_send_pipe_bad_pad_reports_clean_error(self) -> None:
        result = self.run_cli("send-pipe", "--pad", "0", "--command", "PRESS A")

        self.assert_cli_error_without_traceback(result, "pad must be 1-4")

    def test_run_macro_rejects_non_positive_fps(self) -> None:
        result = self.run_cli(
            "run-macro",
            "--pad",
            "1",
            "--steps-file",
            "/tmp/missing-macro.json",
            "--fps",
            "0",
        )

        self.assert_cli_error_without_traceback(result, "must be a positive finite number")

    def test_run_macro_missing_file_reports_clean_error(self) -> None:
        result = self.run_cli("run-macro", "--pad", "1", "--steps-file", "/tmp/missing-macro.json")

        self.assert_cli_error_without_traceback(result, "missing-macro.json")

    def test_run_macro_validates_steps_before_opening_pipe(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            macro_path = Path(temp_dir) / "bad-macro.json"
            macro_path.write_text(
                json.dumps(
                    [
                        {"tap": ["A"], "frames": 1},
                        {"tap": ["B"], "framez": 1},
                    ]
                )
            )

            result = self.run_cli("run-macro", "--pad", "1", "--steps-file", str(macro_path))

        self.assert_cli_error_without_traceback(result, "step 2 has unsupported field")
        self.assertNotIn("no active Dolphin reader", result.stderr)

    def test_run_macro_validates_file_pad_before_opening_pipe(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            macro_path = Path(temp_dir) / "bad-pad-macro.json"
            macro_path.write_text(
                json.dumps(
                    {
                        "type": "input",
                        "pad": "1",
                        "steps": [{"tap": ["A"], "frames": 1}],
                    }
                )
            )

            result = self.run_cli("run-macro", "--steps-file", str(macro_path))

        self.assert_cli_error_without_traceback(result, "macro pad must be an integer")
        self.assertNotIn("no active Dolphin reader", result.stderr)


if __name__ == "__main__":
    unittest.main()
