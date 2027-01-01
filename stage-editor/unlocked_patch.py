"""Stage support for Melee Unlocked: its game library with our patch, carried by the installed app.

The stage-patch folder holds manifest.json and the patched libraries. The manifest names the SHA-256 of each
official library a patched one replaces, so any other version is left alone. On Windows the files in the game's
folder are replaced, and the official ones kept beside them. A Mac app must stay as it was signed, so there the
game is started with the patched library instead.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

# Only a game with the patch has this text (studio_stage.c).
PATCHED = b"studio: %s on stage"
WINDOWS_LIBRARIES = ("melee_game.dll", "melee_game_compat.dll")
WINDOWS_PROGRAMS = ("melee_source.exe", "melee_source_compat.exe")
UNSUPPORTED = "Stage support is not ready for this version of Melee Unlocked yet. Look for an update of Melee Stage Builder."
DAMAGED = "This app's stage support files are damaged. Install a fresh copy of the app."


class PatchNeeded(ValueError):
    """The app can add stage support to this game; the text asks the player."""


class GameOpen(ValueError):
    """The player has to close the game first; the text says so."""


def locked(folder):
    """What to say when the system keeps this folder from us."""
    return ("Windows does not let this app" if sys.platform == "win32" else "This app may not") + f" change the files in {folder}."


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _carried():
    """{official SHA-256: {version, official_exclusions_sha256, and the patched files}} for this system."""
    folder = os.environ.get("MELEE_STAGE_BUILDER_UNLOCKED_PATCH")
    if not folder:
        return {}
    try:
        manifest = json.loads((Path(folder) / "manifest.json").read_bytes())
        return {official: {**entry, "folder": Path(folder)}
                for official, entry in manifest["libraries"].get(sys.platform, {}).items()}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(DAMAGED) from error


def _files(entry):
    """The patched library and its snapshot list, which only fits that library."""
    result = []
    for name in ("library", "exclusions"):
        try:
            data = (entry["folder"] / entry[name]).read_bytes()
        except OSError as error:
            raise ValueError(DAMAGED) from error
        if _sha(data) != entry[name + "_sha256"]:
            raise ValueError(DAMAGED)
        result.append(data)
    return result


def _write(path, data):
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _original(path):
    return path.with_name(path.name + ".original")


def _state(library, carried):
    """(state, manifest entry): missing, ready, official, old (another build of the patch) or unknown."""
    if not library.is_file():
        return "missing", None
    data = library.read_bytes()
    digest = _sha(data)
    if digest in carried:
        return "official", carried[digest]
    exclusions = library.with_suffix(".snapexcl")
    for entry in carried.values():
        if digest == entry["library_sha256"]:
            whole = exclusions.is_file() and _sha(exclusions.read_bytes()) == entry["exclusions_sha256"]
            return "ready" if whole else "old", entry
    if PATCHED not in data:
        return "unknown", None
    kept = _original(library)
    entry = carried.get(_sha(kept.read_bytes())) if kept.is_file() else None
    return ("old", entry) if entry else ("ready", None)


def _needs_compat():
    """Unlocked runs its second library on a processor without AVX2."""
    if sys.platform != "win32":
        return False
    import ctypes
    present = ctypes.windll.kernel32.IsProcessorFeaturePresent
    # Older Windows answers no to both; only one that knows SSSE3 (36) can be believed about AVX2 (40).
    return bool(present(36)) and not present(40)


def _windows(folder):
    carried = _carried()
    states = {name: _state(folder / name, carried) for name in WINDOWS_LIBRARIES}
    used = states[WINDOWS_LIBRARIES[_needs_compat()]][0]
    if not carried:
        if used != "ready":
            raise ValueError("This Melee Unlocked does not have the Stage Builder patch. Add the patch, then send again.")
        return {}
    if used == "missing":
        raise ValueError("Press Play in Melee Unlocked once, so it gets the files this computer needs. Then send again.")
    if used == "unknown":
        raise ValueError(UNSUPPORTED)
    return {folder / name: (state, entry) for name, (state, entry) in states.items() if state in ("official", "old")}


def require(game):
    """Raise unless a stage sent to this game can be played there."""
    if sys.platform == "darwin":
        if not _carried() and PATCHED not in game.read_bytes():
            raise ValueError("This app does not have stage support for Melee Unlocked.")
        return
    pending = _windows(game.parent)
    if any(state == "official" for state, _ in pending.values()):
        raise PatchNeeded("Add stage support to Melee Unlocked?")
    if pending:
        raise PatchNeeded("Update stage support in Melee Unlocked?")


def add(game):
    """Put the patched library in place of every official one in the folder. Again after each update of the game."""
    if sys.platform == "darwin":
        return
    pending = _windows(game.parent)
    if not pending:
        return
    work = [(library, state, _files(entry)) for library, (state, entry) in pending.items()]
    try:
        with tempfile.TemporaryFile(dir=game.parent):
            pass
    except PermissionError as error:
        raise ValueError(locked(game.parent)) from error
    try:
        # Windows refuses these while the game runs. The library alone does not tell: the game can read it into
        # memory and close it.
        for path in [*pending, *map(game.with_name, WINDOWS_PROGRAMS)]:
            if path.is_file():
                with path.open("r+b"):
                    pass
        for library, state, (data, exclusions) in work:
            listed = library.with_suffix(".snapexcl")
            if state == "official":
                _write(_original(library), library.read_bytes())
                # Not one that belongs to another library: a good one may be kept already.
                official = listed.read_bytes() if listed.is_file() else b""
                if _sha(official) == pending[library][1]["official_exclusions_sha256"]:
                    _write(_original(listed), official)
            _write(library, data)
            _write(listed, exclusions)
    except PermissionError as error:
        # A read-only file refuses the same way as one in use.
        if not all(os.access(path, os.W_OK) for path in game.parent.glob("melee_*")):
            raise ValueError(locked(game.parent)) from error
        raise GameOpen("Close Melee Unlocked first.") from error


def can_open():
    try:
        return sys.platform == "darwin" and bool(_carried())
    except ValueError:  # sending says what is wrong; the library page has to load
        return False


def _ps(*options):
    return subprocess.run(["/bin/ps", *options], capture_output=True, text=True, errors="replace").stdout.splitlines()


def _open_without(app, setting):
    """Whether its launcher or its game runs, from this copy of the app or another, but was not started with this."""
    programs = tuple("/Contents/MacOS/" + path.name for path in (app / "Contents/MacOS").iterdir())
    running = [line.split()[0] for line in _ps("-axo", "pid=,comm=") if line.strip().endswith(programs)]
    # -E adds what each was started with.
    return bool(running) and any(setting not in line for line in _ps("-Eww", "-o", "command=", "-p", ",".join(running)))


def _version(app):
    try:
        return plistlib.loads((app / "Contents/Info.plist").read_bytes()).get("CFBundleShortVersionString")
    except Exception:  # an app without a readable one has no version we know
        return None


def open_game(profile, game):
    """Start the Mac app with the patched library. False if it opened without stage support."""
    app = game.parents[2]
    data, carried = game.read_bytes(), _carried()
    entry, patched = carried.get(_sha(data)), PATCHED in data
    if patched:  # put into the app itself, maybe an older build of it
        version = _version(app)
        entry = next((entry for entry in carried.values() if entry["version"] == version), None)
    library = profile / "melee-unlocked" / entry["library_sha256"][:16] / "melee_game.so" if entry else None
    setting = f"MELEE_GAME_DLL={library}" if entry else ""
    # open only brings a running app to the front, still with the library it has.
    if _open_without(app, setting):
        raise GameOpen("Close Melee Unlocked first.")
    command = ["/usr/bin/open"]
    if entry:
        _keep_for_mac(library, entry)
        command += ["--env", setting]
    result = subprocess.run([*command, str(app)], capture_output=True, text=True, errors="replace")
    if result.returncode:
        raise ValueError(result.stderr.strip() or "macOS did not open it.")
    return patched or bool(entry)


def _keep_for_mac(library, entry):
    """The game loads the library for every match, so it needs a place that stays when this app moves or closes."""
    folder = library.parent
    home = folder.parent
    files = dict(zip((library, library.with_suffix(".snapexcl")), _files(entry)))
    if not all(path.is_file() and path.read_bytes() == data for path, data in files.items()):
        shutil.rmtree(home, ignore_errors=True)
        home.mkdir(parents=True)
        with tempfile.TemporaryDirectory(dir=home) as temporary:
            new = Path(temporary) / "new"
            new.mkdir()
            for path, data in files.items():
                (new / path.name).write_bytes(data)
            new.rename(folder)
