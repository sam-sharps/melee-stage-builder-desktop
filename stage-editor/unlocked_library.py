"""Send library stages to the player's Melee Unlocked, into its custom stage folder."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

import unlocked_stage

RECORD = "melee-unlocked.json"
IMPORTS = Path("Mods/StageBuilder/imports")
# Its stage select lists this many files from a folder.
LISTED = 32
APPLICATIONS = Path("/Applications")
# Only a game with the stage patch has this text (studio_stage.c).
PATCHED = b"studio: %s on stage"


class NotFound(ValueError):
    """Melee Unlocked is not in a place we know; the player can point to it."""


def _record(profile):
    try:
        record = json.loads((profile / RECORD).read_bytes())
        return record if isinstance(record, dict) and isinstance(record.get("files", {}), dict) else {}
    except (OSError, ValueError):
        return {}


def _registered():
    """Its launcher registers meleeunlocked:// links, and keeps them pointing at itself."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\meleeunlocked\shell\open\command") as key:
            command = winreg.QueryValueEx(key, None)[0]
    except OSError:
        return None
    found = re.match(r'"([^"]+)"', str(command))
    return Path(found[1]).parent if found else None


def _game(folder):
    """The game library in a Windows folder or a Mac app."""
    for path in (folder / "melee_game.dll", folder / "Contents/Resources/melee_game-arm64.so"):
        if path.is_file():
            return path
    return None


def locate(profile):
    """(folder that holds Mods, game library)"""
    chosen = _record(profile).get("folder")
    if sys.platform == "darwin":
        folder = Path.home() / "Library/Application Support/Melee Unlocked/User/Slippi"
        places = [Path(root) / name for root in (APPLICATIONS, Path.home() / "Applications", Path.home() / "Downloads")
                  for name in ("MeleeUnlocked.app", "Melee Unlocked.app")]
        for app in ([Path(chosen)] if chosen else []) + places:
            if game := _game(app):
                return folder, game
    else:
        for folder in (chosen, _registered() if sys.platform == "win32" else None):
            if folder and (game := _game(Path(folder))):
                return Path(folder), game
    raise NotFound("Melee Unlocked was not found")


def choose(profile):
    """Ask for it with the system's own window. False if the player closed that window."""
    if sys.platform == "win32":
        command = ["powershell.exe", "-NoProfile", "-STA", "-Command",
                   "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
                   "Add-Type -AssemblyName System.Windows.Forms;"
                   "$d=New-Object Windows.Forms.FolderBrowserDialog;$d.ShowNewFolderButton=$false;"
                   "$d.Description='Choose your Melee Unlocked folder';"
                   "$f=New-Object Windows.Forms.Form;$f.TopMost=$true;"
                   "if($d.ShowDialog($f) -eq 'OK'){[Console]::Write($d.SelectedPath)}"]
    else:
        command = ["osascript", "-e", 'POSIX path of (choose file of type {"app"} with prompt "Choose Melee Unlocked")']
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    path = result.stdout.strip()
    if not path:
        return False
    if not _game(Path(path)):
        raise NotFound("That is not a Melee Unlocked " + ("folder" if sys.platform == "win32" else "app"))
    _save(profile, {**_record(profile), "folder": path})
    return True


def _save(profile, record):
    from tools.pack_progress import atomic_text
    atomic_text(profile / RECORD, json.dumps(record, indent=2) + "\n")


def sent_file(profile, path):
    """Whether this is a file that send() wrote."""
    try:
        return path.name in _record(profile).get("files", {}) and path.parent == (locate(profile)[0] / IMPORTS).resolve()
    except NotFound:
        return False


def follow(profile, slug, moved_to=None):
    """A stage left its place in the library. What was sent of a deleted stage is the player's to keep."""
    record = _record(profile)
    files = record.get("files", {})
    if slug in files.values():
        record["files"] = {file: moved_to if owner == slug else owner for file, owner in files.items()
                           if owner != slug or moved_to}
        _save(profile, record)


def _file_name(name, taken):
    # The game's menu shows plain letters only, and leaves out any file whose whole name is over 39.
    base = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 _-]", " ", re.sub("['’]", "", name))).strip()[:28].strip() or "Stage"
    number, result = 1, base
    while result.lower() + ".sbstage" in taken:
        number += 1
        result = f"{base} {number}"
    return result + ".sbstage"


def _disc(profile):
    path = os.environ.get("MELEE_STAGE_BUILDER_ISO")
    if not path:
        try:
            path = (profile / "retail-iso.txt").read_text(encoding="utf-8").strip()
        except OSError:
            raise ValueError("Choose your Melee disc in the app's setup first.") from None
    if not Path(path).is_file():
        raise ValueError("Your Melee disc is not where it was. Choose it again in the app's setup.")
    return unlocked_stage.Disc(path)


def send(server, profile, slugs):
    """Write each stage where the game lists it. A stage sent again replaces its earlier file."""
    folder, game = locate(profile)
    if PATCHED not in game.read_bytes():
        raise ValueError("This Melee Unlocked does not have the Stage Builder patch. Add the patch, then send again.")
    target = folder / IMPORTS
    target.mkdir(parents=True, exist_ok=True)
    disc = _disc(profile)
    record = _record(profile)
    files = record.setdefault("files", {})
    sent, failed = [], []
    for slug in slugs:
        path = server.stage_json_path_from_slug(slug)
        if not server.is_stage_library_file(path):
            raise ValueError("This stage is no longer in the library.")
        document = server.validate_authoring_stage_payload(server.read_stage_json(path), source=slug)
        name = str(document.get("name") or path.stem)
        try:
            data, size = unlocked_stage.stage_file(document, disc)
        except (ValueError, RuntimeError, OSError) as error:
            failed.append({"name": name, "error": str(error)})
            continue
        listed = {item.name.lower() for item in target.glob("*.sbstage")}
        old = next((file for file, owner in files.items() if owner == slug), None)
        listed.discard((old or "").lower())
        if len(listed) >= LISTED:
            failed.append({"name": name, "error":
                           f"Melee Unlocked lists {LISTED} stages at most. Delete some from its imports folder first."})
            continue
        file = _file_name(name, listed)
        temporary = target / (file + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target / file)
        if old and old != file:
            if old.lower() != file.lower():  # else it is the file just written
                (target / old).unlink(missing_ok=True)
            files.pop(old)
        files[file] = slug
        _save(profile, record)
        sent.append({"name": name, "path": str(target / file), "online": size <= unlocked_stage.ONLINE_LIMIT})
    return {"sent": sent, "failed": failed}
