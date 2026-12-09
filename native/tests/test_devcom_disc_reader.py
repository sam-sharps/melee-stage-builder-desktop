"""Execute native DVD callbacks that must release the prior preview disc."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_native_dvd_readers_close_before_reuse_or_unmount(tmp_path):
    compiler = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not compiler:
        pytest.skip("A C11 compiler is required for the native DVD fixture")
    root = Path(__file__).resolve().parents[2]
    rel = Path("sysdolphin/baselib/devcom.c")
    target = tmp_path / rel
    target.parent.mkdir(parents=True)
    shutil.copyfile(root / "melee-decomp/src" / rel, target)
    # Project just this file as the desktop engine build does.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(tmp_path)
    subprocess.run(["git", "-c", "apply.whitespace=nowarn", "apply", "--include=" + rel.as_posix(),
                    str(root / "engine-src/console-compat.patch")], cwd=tmp_path, env=env, check=True)
    projected = target.read_text()
    start = projected.index("struct HSD_DevCom {")
    (tmp_path / "request.h").write_text(projected[start:projected.index("\n};", start) + 3])
    relay = projected.index("static inline int getRelayBufIdx(")
    callbacks = projected.index("static void HSD_DevComDVDMemCallback(s32")
    reader = (projected[relay:projected.index("\n}", relay) + 2] + "\n" +
              projected[callbacks:projected.index("static inline int HSD_DevComGetDestType", callbacks)])
    (tmp_path / "reader.h").write_text(reader)
    exe = tmp_path / "readers.exe"
    subprocess.run([compiler, "-std=c11", "-I", str(tmp_path), str(Path(__file__).with_name("devcom_disc_reader.c")),
                    "-o", str(exe)], check=True)
    subprocess.run([str(exe)], check=True, timeout=5)
