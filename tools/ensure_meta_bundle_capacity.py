#!/usr/bin/env -S uv run python
"""Size ordinary linked stage data to the selected pack using its configured build."""

from __future__ import annotations

import json
from contextlib import contextmanager
import errno
from functools import wraps
from pathlib import Path
import subprocess
import sys
import threading
import time

try:
    import fcntl
except ImportError:  # Windows uses byte-range file locks.
    fcntl = None
    import msvcrt

try:
    from tools import build_decomp_dol, build_source_freshness
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    import build_decomp_dol  # type: ignore
    import build_source_freshness  # type: ignore


MAX_BUNDLE_BYTES = 0x200000
_build_lock = threading.RLock()
_build_state = threading.local()


@contextmanager
def exclusive_file_lock(handle):
    """Keep the same lock across processes on POSIX and native Windows."""
    if fcntl is not None:
        fcntl.flock(handle, fcntl.LOCK_EX)
    else:
        # msvcrt locks from the current file position; keep one byte present.
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        while True:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                time.sleep(0.1)
    try:
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_UN)
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def source_pack_build_lock():
    """Serialize shared pack outputs and source linking across local builders."""
    with _build_lock:
        if getattr(_build_state, "active", False):
            yield
            return
        lock_path = Path(__file__).resolve().parents[1] / ".runtime/source-pack-build.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as handle, exclusive_file_lock(handle):
            _build_state.active = True
            try:
                yield
            finally:
                _build_state.active = False


def serialized_source_pack_build(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with source_pack_build_lock():
            return function(*args, **kwargs)
    return wrapped


def aligned_capacity(size: int) -> int:
    if not 0 < size <= MAX_BUNDLE_BYTES:
        raise ValueError("Stage bundle must contain between 1 byte and 2 MiB")
    return (size + 31) & ~31


@serialized_source_pack_build
def ensure_capacity(*, dol_path: Path, offsets_path: Path, bundle_path: Path) -> bool:
    """Rebuild a source-linked DOL when its embedded data has the wrong size.

    No executable or heap address is fixed here. The linker relocates ordinary
    symbols, and the generated offsets are reread before packaging the ISO.
    Legacy builds keep their existing packaging contract.
    """
    payload = json.loads(offsets_path.read_text())
    if payload.get("runtime_layout") != "source-linked":
        return False
    desired = aligned_capacity(bundle_path.stat().st_size)

    def capacity() -> int:
        current = json.loads(offsets_path.read_text())
        return int(current.get("symbols", {}).get("grCustomMetaBundleBuffer", {}).get("size", 0))

    decomp = Path(__file__).resolve().parents[1] / "melee-decomp"
    if capacity() == desired and build_source_freshness.is_current(decomp, dol_path, offsets_path):
        return False
    options_path = offsets_path.parent / "custom-build-options.json"
    if not options_path.is_file():
        raise RuntimeError("Reconfigure the custom Melee source build before building this pack; its build settings are missing.")
    options = json.loads(options_path.read_text())
    args = options.get("configure_args")
    if (options.get("schema") != "melee.custom-build-options/v1"
            or not isinstance(args, list) or not all(isinstance(arg, str) for arg in args)
            or "--custom-stage-mod" not in args):
        raise RuntimeError("Invalid custom Melee build settings")
    decomp = Path(__file__).resolve().parents[1] / "melee-decomp"
    if not dol_path.resolve().is_relative_to(decomp) or not offsets_path.resolve().is_relative_to(decomp):
        raise RuntimeError("Automatic stage-data sizing requires the project Melee source build")
    environment = options.get("build_environment")
    if environment is not None:
        if not isinstance(environment, dict) or environment.get("kind") not in {"docker", "native"}:
            raise RuntimeError("Invalid build environment; rebuild with tools/build_decomp_dol.py.")
        kind = environment["kind"]
        required = ("docker", "image", "build_dir") if kind == "docker" else ("ninja", "platform", "build_dir")
        if not all(isinstance(environment.get(key), str) and environment[key] for key in required):
            if kind == "docker":
                raise RuntimeError("Invalid Docker build environment; rebuild with tools/build_decomp_dol.py using the original --docker and --image options.")
            raise RuntimeError("Invalid native build environment; rebuild with tools/build_decomp_dol.py --build-environment native.")
        if kind == "native" and environment["platform"] != sys.platform:
            raise RuntimeError("These native Melee build settings belong to another operating system. Run tools/build_decomp_dol.py on this computer before building a pack.")
        try:
            build_dir = build_decomp_dol.validate_build_dir(environment["build_dir"])
        except ValueError as error:
            raise RuntimeError(f"Invalid {kind} build directory") from error
        output = (decomp / build_dir / "GALE01").resolve()
        if (dol_path.resolve() != output / "main.dol"
                or offsets_path.resolve() != output / "agent-offsets.json"):
            raise RuntimeError(f"{kind.title()} build settings do not match the requested Melee outputs")
        command = [sys.executable, str(decomp.parent / "tools/build_decomp_dol.py"),
                   "--build-environment", kind,
                   "--build-dir", build_dir,
                   "--custom-stage-bundle-capacity", str(desired)]
        if kind == "docker":
            command += ["--docker", environment["docker"], "--image", environment["image"]]
        else:
            command += ["--ninja", environment["ninja"]]
        jobs = environment.get("jobs")
        if jobs is not None:
            if type(jobs) is not int or jobs <= 0:
                raise RuntimeError(f"Invalid {kind} build job count")
            command += ["--jobs", str(jobs)]
        commands = [command]
        build_cwd = decomp.parent
    else:
        if (sys.platform == "darwin" and options.get("ninja") == "/usr/bin/ninja"
                and not any(arg == "--wrapper" or arg.startswith("--wrapper=") for arg in args)):
            raise RuntimeError(
                "These Melee settings use a Linux container toolchain without saved Docker provenance. "
                "Rebuild with tools/build_decomp_dol.py using the original --build-dir, --docker and --image options, then retry the pack build."
            )
        replay = []
        skip = False
        for arg in args:
            if skip:
                skip = False
            elif arg == "--custom-stage-bundle-capacity":
                skip = True
            elif not arg.startswith("--custom-stage-bundle-capacity="):
                replay.append(arg)
        replay += ["--custom-stage-bundle-capacity", str(desired)]
        commands = [
            [sys.executable, "configure.py", *replay],
            [str(options.get("ninja") or "ninja"), "-j8",
             dol_path.resolve().relative_to(decomp).as_posix(),
             offsets_path.resolve().relative_to(decomp).as_posix()],
        ]
        build_cwd = decomp
    if environment is None:
        # The legacy direct-Ninja path must perform the same content/mtime
        # reconciliation as the modern build helper.
        started_source = build_source_freshness.prepare_build(decomp, dol_path, offsets_path)
    else:
        started_source = build_source_freshness.source_fingerprint(decomp)
    for command in commands:
        result = subprocess.run(command, cwd=build_cwd, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError("Could not rebuild Melee for the selected stage pack:\n" + (result.stdout + result.stderr)[-12000:])
    if capacity() != desired:
        raise RuntimeError("Rebuilt Melee offsets do not describe the requested stage-data capacity")
    build_source_freshness.record(decomp, dol_path, offsets_path, started_source=started_source)
    return True
