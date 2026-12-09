"""Keep an older Ninja object from entering a package after re-projecting sources."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.fixture
def compile_game(tmp_path, monkeypatch):
    if not shutil.which("cmake") or not shutil.which("ninja"):
        pytest.skip("CMake and Ninja required for the native build regression")
    engine = Path(__file__).resolve().parents[2] / "engine-src"
    monkeypatch.syspath_prepend(str(engine))
    spec = importlib.util.spec_from_file_location("build_stage_engine", engine / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    source, output = tmp_path / "source", tmp_path / "build"
    source.mkdir()
    (source / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.15)\nproject(probe C)\n"
        "add_executable(melee main.c)\ntarget_compile_definitions(melee PRIVATE USER_FLAG=${USER_FLAG})\n"
    )
    src = source / "main.c"
    args = ["-G", "Ninja", "-DUSER_FLAG=23"]
    def build(identity, configure_only=False, *, projected=None, extra_args=()):
        module.build_engine(projected or source, output, [*args, *extra_args], os.environ.copy(),
                            identity, 1, configure_only)
    return src, output, build


@pytest.mark.parametrize("legacy", [False, True], ids=["older-source", "unstamped-build"])
def test_reprojected_older_sources_recompile_and_preserve_dependency_cache(compile_game, legacy):
    src, output, build = compile_game
    binary = output / ("melee.exe" if sys.platform == "win32" else "melee")
    src.write_text("int main(void) { return USER_FLAG; }\n")
    build("a" * 64)
    assert subprocess.run([binary]).returncode == 23
    stamp = output / ".stage-build-source-id"
    assert stamp.read_text().strip() == "a" * 64
    if legacy:
        stamp.unlink()
    cached = output / "_deps" / "upstream-src" / "downloaded.txt"
    cached.parent.mkdir(parents=True)
    cached.write_text("keep the downloaded dependency")
    src.write_text("int main(void) { return USER_FLAG + 1; }\n")
    os.utime(src, (1_000_000_000, 1_000_000_000))
    build("b" * 64, configure_only=True)
    assert not stamp.exists()
    assert subprocess.run([binary]).returncode == 23
    build("b" * 64)
    assert subprocess.run([binary]).returncode == 24
    assert stamp.read_text().strip() == "b" * 64
    assert cached.is_file()
    last_link = binary.stat().st_mtime_ns
    build("b" * 64)
    assert binary.stat().st_mtime_ns == last_link


def test_failed_rebuild_cannot_certify_the_previous_binary(compile_game):
    src, output, build = compile_game
    src.write_text("int main(void) { return 0; }\n")
    build("a" * 64)
    src.write_text("#error Deliberately fail to compile this revision\n")
    with pytest.raises(subprocess.CalledProcessError):
        build("b" * 64)
    assert not (output / ".stage-build-source-id").exists()


def test_projecting_to_new_source_directory_preserves_compiler_flags(compile_game):
    src, output, build = compile_game
    binary = output / ("melee.exe" if sys.platform == "win32" else "melee")
    src.write_text("int main(void) { return LOCAL_FLAG; }\n")
    build("a" * 64, extra_args=["-DCMAKE_C_FLAGS:STRING=-DLOCAL_FLAG=25"])
    assert subprocess.run([binary]).returncode == 25
    projected = src.parent.with_name("new-source")
    shutil.copytree(src.parent, projected)
    (projected / src.name).write_text("int main(void) { return LOCAL_FLAG + 1; }\n")
    build("b" * 64, projected=projected)
    assert subprocess.run([binary]).returncode == 26
