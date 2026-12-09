#!/usr/bin/env -S uv run python
"""Stage the native Windows binary with a checked, self-contained DLL closure."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess


# Match upstream's clean Windows 10/11 gate. Visual C++ runtime DLLs are not
# operating-system DLLs: they must be copied into the package if imported.
OS_DLLS = frozenset("""
kernel32.dll user32.dll gdi32.dll advapi32.dll shell32.dll ole32.dll
oleaut32.dll ntdll.dll winmm.dll version.dll imm32.dll setupapi.dll
bcrypt.dll bcryptprimitives.dll dxgi.dll d3d11.dll d3d12.dll ucrtbase.dll
ws2_32.dll crypt32.dll shlwapi.dll msvcrt.dll rpcrt4.dll userenv.dll
cfgmgr32.dll dwmapi.dll uxtheme.dll powrprof.dll dbghelp.dll winhttp.dll
iphlpapi.dll hid.dll
""".split())
VC_DLLS = frozenset({"vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll",
                     "msvcp140_atomic_wait.dll"})


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def imports(binary: Path, objdump: Path) -> set[str]:
    text = subprocess.check_output([str(objdump), "-p", str(binary)], text=True)
    return set(re.findall(r"DLL Name:\s*(\S+)", text))


def is_os_dll(name: str) -> bool:
    return name.lower() in OS_DLLS or name.lower().startswith(("api-ms-win-", "ext-ms-"))


def resolve_binaries(build: Path, search_dirs: list[Path], redist: Path | None,
                     inspect) -> dict[str, Path]:
    """Resolve every transitive import before touching a destination directory."""
    main = build / "melee.exe"
    if not main.is_file():
        raise RuntimeError(f"No built game found at {main}")
    if b"FP PERTURB" in main.read_bytes():
        raise RuntimeError("Refusing a determinism-test binary containing FP PERTURB")
    available: dict[str, Path] = {}
    for folder in [build, *search_dirs]:
        if folder.is_dir():
            for item in sorted(folder.iterdir()):
                if item.is_file() and item.suffix.lower() == ".dll":
                    available.setdefault(item.name.lower(), item)
    if redist and redist.is_dir():
        # Never silently make arbitrary System32 dependencies distributable.
        for item in redist.iterdir():
            if item.name.lower() in VC_DLLS and item.is_file():
                available.setdefault(item.name.lower(), item)
    selected = {"melee.exe": main}
    # Dawn also loads compiler DLLs dynamically (dxcompiler/dxil). Those have
    # no ordinary PE import edge from melee.exe but must still ship. CMake
    # stages the platform runtime set in the build root; validate all of it.
    selected.update({p.name.lower(): p for p in sorted(build.iterdir())
                     if p.is_file() and p.suffix.lower() == ".dll"})
    pending = list(selected.values())
    while pending:
        binary = pending.pop()
        for name in sorted(inspect(binary)):
            lower = name.lower()
            if lower in selected or is_os_dll(lower):
                continue
            source = available.get(lower)
            if source is None:
                raise RuntimeError(f"Missing {name}, imported by {binary.name}; package was not written")
            selected[lower] = source
            pending.append(source)
    return selected


def verify_replaceable(destination: Path) -> None:
    """Refuse to delete user additions or modifications in an earlier package."""
    if not destination.exists():
        return
    receipt = destination / "build.json"
    try:
        data = json.loads(receipt.read_text())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Destination exists without our build receipt: {destination}") from exc
    if data.get("package_kind") != "native-melee-windows":
        raise RuntimeError(f"Destination is not a native Windows package: {destination}")
    expected = data.get("files", {})
    actual = {p.relative_to(destination).as_posix(): sha256(p)
              for p in destination.rglob("*") if p.is_file() and p != receipt}
    if not expected or actual != expected or any(p.is_symlink() for p in destination.rglob("*")):
        raise RuntimeError(f"Destination has additions or changed files; preserve it and choose a new folder: {destination}")

