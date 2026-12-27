"""Mouse, panels and controller must share the same history and geometry."""

from pathlib import Path
import shutil
import subprocess

import pytest


@pytest.mark.parametrize("name", ["live_editor_mouse", "live_editor_commands"])
def test_desktop_edits_use_the_shared_model(tmp_path, name):
    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not compiler:
        pytest.skip("Requires a C compiler")
    sources = Path(__file__).resolve().parents[2] / "melee-decomp/src/melee/gr"
    executable = tmp_path / name
    subprocess.run([
        compiler, "-std=c11", "-DTARGET_PC=1", "-I", sources,
        Path(__file__).with_name(f"{name}.c"),
        sources / "grcustomeditmodel.c", sources / "grcustomeditshape.c",
        "-lm", "-o", executable,
    ], check=True)
    subprocess.run([executable], check=True)
