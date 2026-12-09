"""Exercise the real solo editor's CSS confirmation, cancellation and camera handoff."""
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2] / "melee-decomp/src/melee"


def implementation(source, signature):
    start = source.index(signature + "\n{")
    return source[start:source.index("\n}", start) + 2]


def test_local_character_and_camera_transitions(tmp_path):
    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not compiler:
        pytest.skip("Requires a C compiler")
    gm = (ROOT / "gm/gmvsmode.c").read_text()
    camera = (ROOT / "cm/camera.c").read_text()
    harness = (Path(__file__).with_name("editor_fighter.c")).read_text()
    functions = [
        implementation(gm, "void grCustomLiveEditorChooseFighter(u32 stage_id)"),
        implementation(gm, "void onExitCss(GameModeState* state)"),
        implementation(camera, "bool grCustomCameraUseEditorView(void)"),
    ]
    source = tmp_path / "transitions.c"
    source.write_text(harness.replace("/* IMPLEMENTATION */", "\n".join(functions)))
    binary = tmp_path / "transitions"
    subprocess.run([compiler, "-std=c11", "-Wall", "-Werror", str(source), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
