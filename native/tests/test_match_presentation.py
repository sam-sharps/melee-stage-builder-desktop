"""Exercise real preference migration and both players' match-report text."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from test_verified_pack import definitions


def test_frame_update_shows_only_ping_during_default_online_play(tmp_path):
    compiler = shutil.which("c++") or shutil.which("g++")
    if not compiler:
        pytest.skip("C++20 compiler required")
    pc = Path(__file__).resolve().parents[2] / "engine-src/overlay/src/pc"
    update = definitions(pc / "launcher.cpp", ['extern "C" void pc_menu_update(void)'])
    fixture = Path(__file__).with_name("ping_hud.cpp").read_text()
    source = tmp_path / "ping.cpp"
    source.write_text(fixture.replace("// INSTALLED MENU UPDATE", update))
    binary = tmp_path / "ping.exe"
    subprocess.run([compiler, "-std=c++20", "-I", str(pc), str(source), "-o", str(binary)], check=True)
    subprocess.run([binary], check=True)


def test_live_diagnostics_are_opt_in_and_reports_distinguish_delays(tmp_path):
    compiler = shutil.which("c++") or shutil.which("g++")
    if not compiler:
        pytest.skip("C++20 compiler required")
    pc = Path(__file__).resolve().parents[2] / "engine-src/overlay/src/pc"
    # The preference parser only uses SDL's enum names for keyboard/button validation.
    sdl = tmp_path / "SDL3"
    sdl.mkdir()
    symbols = (pc / "launcher_data.hpp").read_text() + (pc / "launcher_data.cpp").read_text()
    for header, prefix in (("SDL_scancode.h", "SDL_SCANCODE_"), ("SDL_gamepad.h", "SDL_GAMEPAD_BUTTON_")):
        values = sorted(set(re.findall(prefix + r"[A-Z_0-9]+", symbols)))
        (sdl / header).write_text("enum {" + ",".join(values) + "};\n")
    functions = definitions(pc / "launcher_data.cpp", ["bool parse_direct_port(", "bool valid_direct_host(",
                                                         "Preferences load_preferences("])
    source = tmp_path / "match_ui.cpp"
    fixture = Path(__file__).with_name("match_presentation.cpp").read_text()
    source.write_text(fixture.replace("// PREFERENCE FUNCTIONS", functions))
    binary = tmp_path / "match-ui.exe"
    subprocess.run([compiler, "-std=c++20", "-I", str(tmp_path), "-I", str(pc), str(source), "-o", str(binary)], check=True)
    subprocess.run([binary, tmp_path / "launcher.cfg"], check=True)


def test_report_uses_the_committed_picker_name_instead_of_its_retail_slot(tmp_path):
    compiler = shutil.which("cc") or shutil.which("clang") or shutil.which("gcc")
    if not compiler:
        pytest.skip("C compiler required")
    pc = Path(__file__).resolve().parents[2] / "engine-src/overlay/src/pc"
    fns = definitions(pc / "match_identity.h", ["static const char* pc_health_stage_name(",
                                                "static void pc_health_capture_identity("])
    fixture = Path(__file__).with_name("match_identity_fixture.c").read_text()
    source = tmp_path / "stage_identity.c"
    source.write_text(fixture.replace("/* CAPTURE FUNCTIONS */", fns))
    binary = tmp_path / "stage-identity.exe"
    subprocess.run([compiler, "-std=c11", str(source), "-o", str(binary)], check=True)
    subprocess.run([binary], check=True)
