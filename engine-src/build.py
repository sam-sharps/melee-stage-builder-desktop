#!/usr/bin/env python3
"""Prepare, configure and compile the Stage Builder engine for the current desktop."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from prepare import HERE, prepare, source_id


def build_engine(source: Path, output: Path, cmake_args: list[str], env: dict[str, str],
                 identity: str, jobs: int, configure_only: bool) -> None:
    stamp = output / ".stage-build-source-id"
    matches = stamp.is_file() and stamp.read_bytes().strip() == identity.encode("ascii")
    cache = output / "CMakeCache.txt"
    configured = cache.is_file() or (output / "build.ninja").exists()
    configure = ["cmake", "-S", str(source), "-B", str(output)]
    if cache.is_file():
        settings = cache.read_text(encoding="utf-8", errors="replace").splitlines()
        previous = next((row.partition("=")[2] for row in settings if row.startswith("CMAKE_HOME_DIRECTORY:")), "")
        if previous and Path(previous).resolve() != source.resolve():
            matches = False
            # CMake ties its cache to one source path. Reconfigure in place,
            # retaining downloads and the toolchain flags recorded by the user.
            configure.append("--fresh")
            for row in settings:
                if re.match(r"CMAKE_(?:C|CXX|ASM|EXE_LINKER|SHARED_LINKER|MODULE_LINKER|STATIC_LINKER)_FLAGS(?:_\w+)?:STRING=", row):
                    configure.append("-D" + row)
    if not matches:
        # A failed rebuild can already have replaced individual objects.
        stamp.unlink(missing_ok=True)
    subprocess.run([*configure, *cmake_args], env=env, check=True)
    if configure_only:
        return
    command = ["cmake", "--build", str(output), "--target", "melee", "--parallel", str(jobs)]
    if configured and not matches:
        # Projected sources retain their original modification times. An object
        # can therefore look fresh even when it came from an older source tree.
        command.append("--clean-first")
    subprocess.run(command, env=env, check=True)
    stamp.write_text(identity + "\n", encoding="ascii")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    target = "windows" if sys.platform == "win32" else "macos"
    parser.add_argument("--output", type=Path, default=HERE / "build" / target)
    parser.add_argument("--source", type=Path, default=HERE / ".build-source")
    parser.add_argument("--upstream-cache", type=Path, default=HERE / ".upstream")
    parser.add_argument("--dependency-cache", type=Path, help="An existing CMake _deps with populated *-src directories")
    parser.add_argument("--toolchain-bin", type=Path, default=Path("C:/msys64/ucrt64/bin"))
    parser.add_argument("--jobs", type=int, default=8)
    parser.add_argument("--configure-only", action="store_true")
    args = parser.parse_args()
    if sys.platform not in ("darwin", "win32") or args.jobs < 1:
        parser.error("Choose macOS or Windows with at least one build job.")
    canonical = HERE.parent / "melee-decomp" / "src"
    source, build = args.source.resolve(), args.output.resolve()
    identity = source_id(canonical)
    if not source.exists():
        prepare(source, args.upstream_cache.resolve(), canonical)
    elif not (source / ".stage-source-id").is_file() or (source / ".stage-source-id").read_text().strip() != identity:
        parser.error("The engine inputs have changed. Supply a new --source directory to prepare the current sources.")
    env = os.environ.copy()
    release = (HERE.parent / "native/stage_builder/windows/release-version.txt").read_text().strip()
    args_cmake = ["-G", "Ninja", "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
                  "-DAURORA_SDL3_PROVIDER=vendor", "-DAURORA_SDL3_LINKAGE=shared",
                  "-DAURORA_DAWN_PROVIDER=package", "-DAURORA_NOD_PROVIDER=package",
                  "-DAURORA_ENABLE_TESTS=OFF", f"-DMELEE_VERSION={release}",
                  f"-DPython3_EXECUTABLE={sys.executable}"]
    if target == "windows":
        tools = args.toolchain_bin.resolve()
        if not (tools / "gcc.exe").is_file():
            parser.error(f"Missing MSYS2 UCRT64 GCC in {tools}")
        env["PATH"] = os.pathsep.join([str(tools), str(tools.parents[1] / "usr/bin"), env["PATH"]])
        args_cmake.extend([f"-DCMAKE_TOOLCHAIN_FILE={HERE / 'windows-ucrt64.cmake'}",
                           f"-DLibUSB_LIBRARY={tools.parent / 'lib/libusb-1.0.a'}",
                           f"-DLibUSB_INCLUDE_PATH={tools.parent / 'include/libusb-1.0'}"])
    else:
        gcc = env.get("GCC_BIN") or next((path for v in range(20, 12, -1) if (path := shutil.which(f"gcc-{v}"))), None)
        if not gcc:
            parser.error("Set GCC_BIN to Homebrew GCC's executable.")
        env["GCC_BIN"] = gcc
        args_cmake.extend(["-DCMAKE_C_COMPILER=clang", "-DCMAKE_CXX_COMPILER=clang++"])
    if args.dependency_cache:
        cache = args.dependency_cache.resolve()
        if not cache.is_dir():
            parser.error(f"Missing CMake dependency cache {cache}")
        args_cmake.extend(f"-DFETCHCONTENT_SOURCE_DIR_{p.name[:-4].upper()}={p}"
                          for p in sorted(cache.glob("*-src")) if p.is_dir())
    build_engine(source, build, args_cmake, env, identity, args.jobs, args.configure_only)


if __name__ == "__main__":
    main()
