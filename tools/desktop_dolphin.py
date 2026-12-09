#!/usr/bin/env -S uv run python
"""Launch the installed Windows Dolphin with its existing user settings."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


WINDOWS_GAME_ID = "GALEMS"
SLIPPI_PATCHED_GAME_IDS = frozenset({"GALE01", "GALJ01", "GTME01"})
# Slippi 3.6.4's ASPECT_4_3 is 4; 2 is its analog aspect mode.
GAME_VIDEO_SETTINGS = {b"AspectRatio": b"4", b"Crop": b"False", b"wideScreenHack": b"False"}


class LaunchBlockedError(RuntimeError):
    """An expected desktop state requires the user to act before launch."""


def paths(payload: dict | None = None) -> tuple[Path, Path]:
    options = payload if isinstance(payload, dict) else {}
    executable = (
        options.get("slippi_dolphin") or options.get("clean_dolphin")
        or options.get("stock_dolphin") or os.environ.get("MELEE_SLIPPI_DOLPHIN")
        or os.environ.get("STAGE_EDITOR_CLEAN_DOLPHIN")
    )
    if not executable:
        roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
        executable = roaming / "Slippi Launcher/netplay/Slippi Dolphin.exe"
    executable = Path(executable).expanduser().resolve()
    user = Path(options.get("slippi_user_dir") or os.environ.get("MELEE_SLIPPI_USER_DIR")
                or executable.parent / "User").expanduser().resolve()
    return executable, user


def _launch_paths(payload: dict | None = None) -> tuple[Path, Path]:
    executable, user = paths(payload)
    if not executable.is_file():
        raise RuntimeError(f"Slippi Dolphin was not found: {executable}. Run Windows setup to select it.")
    if not (user / "Config/Dolphin.ini").is_file():
        raise RuntimeError(f"The existing Slippi profile was not found: {user}. Open Slippi Dolphin once to configure it.")
    return executable, user


def file_sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _game_video_ini(original: bytes) -> bytes:
    """Edit only the three display keys, retaining other settings and raw codes."""
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    settings = {key.lower(): (key, value) for key, value in GAME_VIDEO_SETTINGS.items()}
    missing = set(settings)
    result = []
    in_video = False
    found_video = False

    def add_missing() -> None:
        if not missing:
            return
        if result and not result[-1].endswith(b"\n"):
            result[-1] += newline
        for key, value in GAME_VIDEO_SETTINGS.items():
            if key.lower() in missing:
                result.append(key + b" = " + value + newline)
        missing.clear()

    for index, line in enumerate(original.splitlines(keepends=True)):
        parsed = line.removeprefix(b"\xef\xbb\xbf") if index == 0 else line
        section = re.match(rb"^\[([^\]]+)\]", parsed)
        if section:
            if in_video:
                add_missing()
            in_video = section[1].lower() == b"video_settings"
            found_video |= in_video
        elif in_video:
            assignment = re.match(rb"^[ \t]*([^=]+?)\s*=", parsed)
            key = assignment[1].strip().lower() if assignment else b""
            if key in settings:
                name, value = settings[key]
                ending = b"\r\n" if line.endswith(b"\r\n") else b"\n" if line.endswith(b"\n") else b""
                comment = re.search(rb"[ \t]+#.*?(?=\r?\n|$)", line)
                line = name + b" = " + value + (comment[0] if comment else b"") + ending
                missing.discard(key)
        result.append(line)
    if not found_video:
        if result and not result[-1].endswith(b"\n"):
            result[-1] += newline
        result.append(b"[Video_Settings]" + newline)
    add_missing()
    return b"".join(result)


def ensure_game_aspect_ratio(*, user: Path, game_id: str, revision: int, output_dir: Path) -> dict:
    """Keep custom games at 4:3 without changing the retail/global profile."""
    targets = [user / "GameSettings" / f"{game_id}.ini"]
    # Slippi loads revision-specific settings last. Preserve that file too,
    # repairing its display keys only if it already exists.
    revision_path = targets[0].with_name(f"{game_id}r{revision}.ini")
    if revision_path.is_file():
        targets.append(revision_path)
    files = []
    for path in targets:
        existed = path.exists()
        original = path.read_bytes() if existed else b""
        updated = _game_video_ini(original)
        before_hash = hashlib.sha256(original).hexdigest() if existed else None
        backup = None
        if updated != original:
            if existed:
                backup = output_dir / "slippi-profile-backups" / f"{path.name}.{before_hash}.bak"
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_bytes(original)
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(updated)
            try:
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        files.append({
            "path": str(path), "relative_path": str(path.relative_to(user)),
            "changed": updated != original, "created": not existed,
            "sha256_before": before_hash, "sha256_after": hashlib.sha256(path.read_bytes()).hexdigest(),
            "backup_path": str(backup) if backup else None,
            "backup_sha256": hashlib.sha256(backup.read_bytes()).hexdigest() if backup else None,
        })
    return {"aspect_ratio": "4:3", "crop": False, "widescreen_hack": False, "files": files}


def _windows_dolphin_processes(executable: Path, *, stop: bool = False) -> dict:
    """Inspect or stop only this installation, holding handles against PID reuse."""
    command = [
        "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(Path(__file__).with_name("windows_dolphin_processes.ps1")),
        "-Executable", str(executable),
    ]
    if stop:
        command.append("-StopActive")
    result = subprocess.run(
        command, capture_output=True, text=True, check=True, timeout=30 if stop else 10,
    )
    receipt = json.loads(result.stdout)
    fields = ("pids", "closed_pids", "forced_pids")
    if not isinstance(receipt, dict) or any(
        not isinstance(receipt.get(key), list)
        or any(type(pid) is not int or pid <= 0 for pid in receipt[key])
        or len(set(receipt[key])) != len(receipt[key])
        for key in fields
    ):
        raise RuntimeError("Dolphin returned an invalid process report.")
    if (set(receipt["closed_pids"]) != (set(receipt["pids"]) if stop else set())
            or not set(receipt["forced_pids"]).issubset(receipt["closed_pids"])):
        raise RuntimeError("Dolphin did not confirm that its previous processes exited.")
    return receipt


def _running_windows_pids(executable: Path) -> list[int]:
    return _windows_dolphin_processes(executable)["pids"]


def _stop_windows_dolphin(executable: Path) -> dict:
    return _windows_dolphin_processes(executable, stop=True)


def prepare_build_launch(payload: dict | None = None) -> dict:
    """Stop the configured Windows Dolphin before rewriting its game image."""
    receipt = {"platform": sys.platform, "closed_pids": [], "forced_pids": []}
    if sys.platform != "win32":
        return receipt
    executable, _user = _launch_paths(payload)
    try:
        stopped = _stop_windows_dolphin(executable)
        check_launch_available(payload)
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as error:
        raise LaunchBlockedError(
            "Could not stop Slippi Dolphin automatically; the build has not started. "
            f"Try Build & Launch again. {error}"
        ) from error
    return {**receipt, "platform": "windows",
            "closed_pids": stopped["closed_pids"], "forced_pids": stopped["forced_pids"]}


def check_launch_available(payload: dict | None = None) -> None:
    """Reject a second game if Dolphin opens during the build.

    Launch checks again because Slippi can open while a build is running.
    This check never closes a game or changes its profile or memory card.
    """
    if sys.platform == "win32":
        executable, _user = paths(payload)
        if _running_windows_pids(executable):
            raise LaunchBlockedError(
                "Slippi Dolphin is still open or opened during the build. "
                "Try Build & Launch again so only one game uses your memory card."
            )


def _windows_process_info(pid: int) -> dict | None:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    script = (
        "$ErrorActionPreference='Stop'; "
        f"$p=Get-CimInstance Win32_Process -Filter 'ProcessId={pid}'; "
        "if ($null -ne $p) { [pscustomobject]@{pid=$p.ProcessId; "
        "executable=$p.ExecutablePath; command_line=$p.CommandLine; "
        "started_at=$p.CreationDate.ToUniversalTime().ToString('o')} | ConvertTo-Json -Compress }"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, check=True, timeout=10)
    return json.loads(result.stdout) if result.stdout.strip() else None


def _windows_command_line_args(command: str) -> list[str]:
    # Use Windows' parser: shlex implements different backslash/quote rules.
    import ctypes
    from ctypes import wintypes
    argc = ctypes.c_int()
    parser = ctypes.windll.shell32.CommandLineToArgvW
    parser.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    parser.restype = ctypes.POINTER(wintypes.LPWSTR)
    args = parser(command, ctypes.byref(argc))
    if not args:
        raise RuntimeError("Could not inspect the running Slippi command.")
    try:
        return [args[i] for i in range(argc.value)]
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(args)


def _same_path(left: str, right: str | Path) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def _verified_test_process(receipt: dict, process: dict, executable: Path, user: Path) -> bool:
    try:
        if receipt.get("test_stage") is not True or receipt.get("pid") != process["pid"]:
            return False
        iso = receipt["iso"]["path"]
        expected = receipt["command"]
        actual = _windows_command_line_args(process["command_line"])
        if not isinstance(expected, list) or len(expected) != 5 or len(actual) != 5:
            return False
        if expected[1::2] != ["-u", "-e"] or actual[1::2] != ["-u", "-e"]:
            return False
        for index, path in ((0, executable), (2, user), (4, iso)):
            if not _same_path(expected[index], path) or not _same_path(actual[index], path):
                return False
        if not _same_path(receipt["dolphin_binary"], executable) or not _same_path(process["executable"], executable):
            return False
        # A reused PID with the same launch arguments is not our old process.
        created = datetime.fromisoformat(receipt["created_at"].replace("Z", "+00:00"))
        started = datetime.fromisoformat(process["started_at"].replace("Z", "+00:00"))
        return 0 <= (created - started).total_seconds() <= 30
    except (KeyError, TypeError, ValueError, OSError):
        return False


def _close_windows_window(pid: int, expected: dict) -> bool:
    # CloseMainWindow sends WM_CLOSE; it never terminates the process or bypasses
    # Dolphin's confirmation/save dialogs. Test Stage uses this conservative
    # path; Build & Launch has a separate explicit restart policy.
    literal = lambda value: "'" + str(value).replace("'", "''") + "'"
    script = (
        "$ErrorActionPreference='Stop'; "
        f"$c=Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}'; "
        "if ($null -eq $c) { 'true'; exit }; "
        f"if ($c.ExecutablePath -ine {literal(expected['executable'])} -or "
        f"$c.CommandLine -cne {literal(expected['command_line'])} -or "
        f"$c.CreationDate.ToUniversalTime().ToString('o') -cne {literal(expected['started_at'])}) "
        "{ 'false'; exit }; "
        f"$p=Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue; "
        "if ($null -eq $p) { 'true' } else { $p.CloseMainWindow().ToString().ToLowerInvariant() }"
    )
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True, check=True, timeout=10)
    return result.stdout.strip() == "true"


def _running_macos_dolphin_pids(executable: Path) -> list[int]:
    """Read the real executable column; argument text is not process identity."""
    target = executable.expanduser().resolve()
    names = {"Dolphin", "DolphinQt", "Slippi Dolphin", "dolphin-emu", "dolphin-emu-nogui"}
    if target.suffix.lower() == ".app":
        app_root = target
    else:
        app_root = None
        names.add(target.name)
    try:
        result = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True,
                                text=True, check=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError("Could not check whether Dolphin is open. Close Dolphin and retry Test Stage.") from error
    if not result.stdout.strip():
        raise RuntimeError("Could not check whether Dolphin is open. Close Dolphin and retry Test Stage.")
    pids = []
    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            raise RuntimeError("Could not check whether Dolphin is open. Close Dolphin and retry Test Stage.")
        process_path = Path(parts[1])
        if (process_path == target or process_path.name in names or
                (app_root is not None and process_path.is_relative_to(app_root / "Contents/MacOS"))):
            pids.append(int(parts[0]))
    return pids


def prepare_test_launch(receipt_path: Path, payload: dict | None = None,
                        *, mac_dolphin: Path | None = None) -> dict:
    """Require a safe desktop state before replacing any Test Stage artifact.

    Windows gracefully closes only a verified previous Test Stage. macOS asks
    the user to close any running Dolphin first. No process is force-killed and
    no profile/card file is edited; an unverified state blocks the rebuild.
    """
    if sys.platform == "darwin":
        if _running_macos_dolphin_pids(mac_dolphin or Path("/Applications/Dolphin.app")):
            raise RuntimeError("Close Dolphin before testing this stage so its game and memory card can finish safely. Then choose Test Stage again.")
        return {"closed_pid": None, "platform": "darwin"}
    if sys.platform != "win32":
        return {"closed_pid": None, "platform": sys.platform}
    executable, user = paths(payload)
    pids = _running_windows_pids(executable)
    if not pids:
        return {"closed_pid": None, "platform": "windows"}
    message = "Close the current Slippi Dolphin window before testing this stage; it is not a verified previous editor Test Stage."
    try:
        receipt = json.loads(Path(receipt_path).read_text())
    except (OSError, ValueError):
        raise RuntimeError(message) from None
    if not isinstance(receipt, dict) or len(pids) != 1 or receipt.get("pid") != pids[0]:
        raise RuntimeError(message)
    pid = pids[0]
    process = _windows_process_info(pid)
    if process is None:
        if _running_windows_pids(executable):
            raise RuntimeError(message)
        return {"closed_pid": None, "platform": "windows"}
    if not _verified_test_process(receipt, process, executable, user):
        raise RuntimeError(message)
    # Recheck ownership immediately before sending the window close request.
    current = _windows_process_info(pid)
    if current is None:
        return {"closed_pid": pid, "platform": "windows"}
    if current != process:
        raise RuntimeError(message)
    if not _close_windows_window(pid, process):
        raise RuntimeError("Close the previous Test Stage in Slippi Dolphin, then try again. Its window did not accept a close request.")
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        current = _windows_process_info(pid)
        if current is None:
            if _running_windows_pids(executable):
                raise RuntimeError("Another Slippi Dolphin window is open. Close it before testing this stage.")
            return {"closed_pid": pid, "platform": "windows"}
        if current != process:
            raise RuntimeError(message)
        time.sleep(0.25)
    raise RuntimeError("Confirm the close/stop dialog in the previous Test Stage window, then try again. The game was left running to protect its memory card.")


def launch(*, iso_path: Path, output_dir: Path, payload: dict | None = None) -> dict:
    executable, user = _launch_paths(payload)
    check_launch_available(payload)
    iso_path = iso_path.expanduser().resolve()
    with iso_path.open("rb") as source:
        header = source.read(8)
        game_id = header[:6].decode("ascii", errors="replace")
    # Slippi identifies these exact IDs as Melee and applies fixed-address hooks.
    # The source-linked custom DOL has moved those addresses. GALEMS keeps the
    # US region and GAL hardware prefix, with a separate memory-card maker ID.
    if game_id in SLIPPI_PATCHED_GAME_IDS:
        raise RuntimeError(
            "This ISO uses a retail game identity that enables Slippi's Melee patches. "
            "Rebuild with MELEE_STAGE_BUILDER_GAME_ID=GALEMS before launching it."
        )
    if len(header) != 8 or not game_id.isascii() or not game_id.isalnum():
        raise RuntimeError("The built ISO has an invalid game identity.")
    command = [str(executable), "-u", str(user), "-e", str(iso_path)]
    config_before = {
        str(path.relative_to(user)): file_sha1(path)
        for folder in (user / "Config", user / "GameSettings") if folder.is_dir()
        for path in sorted(folder.glob("*.ini")) if path.is_file()
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    display_override = ensure_game_aspect_ratio(
        user=user, game_id=game_id, revision=header[7], output_dir=output_dir,
    )
    stdout_path = output_dir / "dolphin.stdout.log"
    stderr_path = output_dir / "dolphin.stderr.log"
    with stdout_path.open("ab") as stdout, stderr_path.open("ab") as stderr:
        process = subprocess.Popen(command, cwd=executable.parent, stdout=stdout, stderr=stderr)
    if process.poll() is not None:
        raise RuntimeError(f"Slippi Dolphin exited before launch completed; see {stderr_path}.")
    return {
        "schema": "melee.dolphin.desktop_launch/v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "pid": process.pid,
        "command": command,
        "dolphin_binary": str(executable),
        "user_directory": str(user),
        "profile_mode": "existing",
        "profile_files_written": [entry["relative_path"] for entry in display_override["files"] if entry["changed"]],
        "display_override": display_override,
        "config_sha1_before": config_before,
        "iso": {"path": str(iso_path), "sha1": file_sha1(iso_path), "size": iso_path.stat().st_size},
        "game_id": game_id,
        "stdout_path": str(stdout_path),
        "stderr_path": str(stderr_path),
        "proof": {
            "command": command, "runner": "desktop_dolphin", "automated": False,
            "platform": "windows", "runtime_profile": "existing_slippi",
            "manual_launch": True, "uses_visible_windowing": True,
            "user_visible_dolphin_confirmed": False,
        },
    }
