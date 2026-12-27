"""Exercise the native disc-check callback that unlocks the Home screen."""
from pathlib import Path
import shutil
import subprocess

import pytest


def definitions(path, signatures):
    source = path.read_text()
    pieces = []
    for signature in signatures:
        start = source.index(signature)
        brace = source.index("{", start)
        depth = 1
        end = brace + 1
        while depth:
            depth += (source[end] == "{") - (source[end] == "}")
            end += 1
        pieces.append(source[start:end])
    return "\n".join(pieces)


def test_completed_verification_updates_home_and_unlocks_only_the_active_pack(tmp_path):
    compiler = shutil.which("c++") or shutil.which("g++")
    if not compiler:
        pytest.skip("C++20 compiler required for native launcher test")
    pc = Path(__file__).resolve().parents[2] / "engine-src/overlay/src/pc"
    probe = Path(__file__).with_name("verified_pack.cpp").read_text()
    paths = definitions(pc / "stage_studio.hpp", [
        "inline std::string utf8(", "inline std::string read_line(", "inline fs::path active_dir(",
        "inline bool regular(", "inline fs::path share_file(", "inline bool has_install(",
    ])
    actions = definitions(pc / "launcher.cpp", [
        "void inspect(", "void finish_inspection(", "void show_setup_status(", "bool begin_game()",
    ])
    source = tmp_path / "verified.cpp"
    source.write_text(probe.replace("// ASSET_PATHS", paths).replace("// NATIVE_ACTIONS", actions))
    exe = tmp_path / "verified.exe"
    subprocess.run([compiler, "-std=c++20", "-pthread", "-I", str(pc), str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe), str(tmp_path)], check=True, timeout=10)


def test_pack_preview_retries_and_returns_to_the_same_editor(tmp_path):
    compiler = shutil.which("c++") or shutil.which("g++")
    if not compiler:
        pytest.skip("C++20 compiler required for native launcher test")
    pc = Path(__file__).resolve().parents[2] / "engine-src/overlay/src/pc"
    probe = Path(__file__).with_name("pack_preview_return.cpp").read_text()
    paths = definitions(pc / "stage_studio.hpp", [
        "inline std::string utf8(", "inline std::string read_line(", "inline std::string read_setup_report(", "inline bool finish_session(",
        "inline fs::path active_dir(", "inline bool regular(", "inline fs::path share_file(", "inline bool has_install(",
    ])
    record = next(line for line in (pc / "launcher.h").read_text().splitlines() if line.startswith("typedef struct PcStageTest"))
    probe = (probe.replace("// ASSET_PATHS", paths).replace("// TEST_RECORD", record)
             .replace("// USE_STAGE", definitions(pc / "stage_studio.hpp", ["inline bool use_stage("]))
             .replace("// RECORD_IO", definitions(pc / "main.c", ["bool pc_read_stage_test(", "void pc_apply_stage_test("]))
             .replace("// ACTUAL_ROUTE", definitions(pc / "launcher.cpp", ["bool valid_editor_route("]))
             .replace("// NATIVE_ACTIONS", definitions(pc / "launcher.cpp", ["void check_studio_preview(", "void resume_editor("])))
    source = tmp_path / "preview.cpp"
    source.write_text(probe)
    exe = tmp_path / "preview.exe"
    subprocess.run([compiler, "-std=c++20", str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe), str(tmp_path)], check=True, timeout=10)

def test_home_and_library_controller_navigation(tmp_path):
    compiler = shutil.which("c++") or shutil.which("g++")
    if not compiler:
        pytest.skip("C++20 compiler required for native launcher test")
    pc = Path(__file__).resolve().parents[2] / "engine-src/overlay/src/pc"
    probe = Path(__file__).with_name("library_navigation.cpp").read_text()
    actions = definitions(pc / "launcher.cpp", ["void controller_navigation("])
    source = tmp_path / "navigation.cpp"
    source.write_text(probe.replace("// NATIVE_ACTIONS", actions))
    exe = tmp_path / "navigation.exe"
    subprocess.run([compiler, "-std=c++20", "-I", str(pc), str(source), "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True, timeout=10)
