"""Send library stages to the player's Melee Unlocked, into its custom stage folder."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import threading

import unlocked_patch
import unlocked_stage

RECORD = "melee-unlocked.json"
STAGES = Path("Mods/StageBuilder")
IMPORTS = STAGES / "imports"
MUSIC = STAGES / "music"
# Tracks below this are on the disc.
DISC_TRACKS = 98
# The game reads no larger track.
MAX_TRACK = 64 << 20
# Terminal Battlefield's song is 83 seconds of music, repeated for half an hour. The game sends an opponent no song
# over 16 MB, so one pass goes there: {track: (the block it returns to, its samples in all)}.
ONE_PASS = {142: (7, 3_072_850)}
# Its stage select lists this many files from a folder.
LISTED = 32
APPLICATIONS = Path("/Applications")
LAUNCHER = "MeleeUnlockedLauncher.exe"
OPPONENTS = b"sbdownloads="
# Held while the record and the game's folder change.
_changing = threading.RLock()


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
    if result.returncode and sys.platform == "win32":  # a cancelled window ends with 0 there
        raise ValueError("Windows did not open the folder window.")
    if not path:
        return False
    if not _game(Path(path)):
        raise NotFound("That is not a Melee Unlocked " + ("folder" if sys.platform == "win32" else "app"))
    with _changing:
        _save(profile, {**_record(profile), "folder": path})
    return True


def _save(profile, record):
    from tools.pack_progress import atomic_text
    atomic_text(profile / RECORD, json.dumps(record, indent=2) + "\n")


def follow(profile, slug, moved_to=None):
    """A stage left its place in the library. What was sent of a deleted stage is the player's to keep."""
    with _changing:
        record = _record(profile)
        files = record.get("files", {})
        if slug in files.values():
            record["files"] = {file: moved_to if owner == slug else owner for file, owner in files.items()
                               if owner != slug or moved_to}
            _save(profile, record)


def show_folder(profile):
    """Open the folder of the sent stages, where the player can delete some."""
    folder = locate(profile)[0] / IMPORTS
    subprocess.run(["explorer.exe" if sys.platform == "win32" else "/usr/bin/open", str(folder)])


def _settings(game):
    """The launcher's settings file. It can hold the player's sign-in: show and log nothing from it."""
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/Melee Unlocked/launcher.ini"
    return game.with_name("launcher.ini")


def _opponents_stages(game, value=None):
    """The launcher's switch for stages that opponents send: "1", "0" or "" for never chosen, which is off.

    With a value it is set. None if there is no settings file: only the launcher can start one."""
    path = _settings(game)
    try:
        data = path.read_bytes()
    except OSError:
        return None
    lines = data.splitlines(keepends=True)
    chosen = [line.strip()[len(OPPONENTS):].decode("ascii", "replace") for line in lines if line.startswith(OPPONENTS)]
    if value is None:
        return chosen[-1] if chosen else ""
    lines = [line for line in lines if not line.startswith(OPPONENTS)]
    if value:
        end = b"\r\n" if b"\r\n" in data else b"\n"
        if lines and not lines[-1].endswith(b"\n"):
            lines[-1] += end
        lines.append(OPPONENTS + value.encode() + end)
    unlocked_patch.write(path, b"".join(lines))
    return value


def _switch(profile, on):
    """Stage support on or off: the patch, and the launcher's switch for opponents' stages with it."""
    _, game = locate(profile)
    opponents = _opponents_stages(game)
    record = _record(profile)
    before = record.get("opponents")  # how the switch was, if it was changed here
    new = "1" if on else before if opponents == "1" else None
    change = opponents is not None and new is not None and opponents != new
    # The launcher writes its settings again from memory.
    if change and unlocked_patch.in_use(game.with_name(LAUNCHER)):
        raise unlocked_patch.GameOpen(unlocked_patch.CLOSE)
    (unlocked_patch.add if on else unlocked_patch.remove)(game)
    record["support"] = on
    if not on:
        record.pop("opponents", None)
    elif change:
        record["opponents"] = opponents
    _save(profile, record)  # first, so that the switch is never changed without a record
    if change:
        _opponents_stages(game, new)


def switch(profile, on):
    with _changing:
        _switch(profile, on)
        return support(profile)


def support(profile):
    """Stage support on Windows, for the player: {found, folder, on, problem, opponents: whether theirs are on too}."""
    with _changing:
        try:
            _, game = locate(profile)
        except NotFound:
            return {"found": False}
        keep(profile)
        on, problem = False, ""
        try:
            unlocked_patch.require(game)
            on = True
        except unlocked_patch.PatchNeeded:
            if _record(profile).get("support"):
                problem = unlocked_patch.CLOSE
        except ValueError as error:
            problem = str(error)
        return {"found": True, "folder": str(game.parent), "on": on, "problem": problem,
                "opponents": _opponents_stages(game) == "1"}


def keep(profile):
    """Where stage support is on, put it back after an update of Melee Unlocked. Quiet: support() and send() say
    what is wrong."""
    with _changing:
        try:
            _, game = locate(profile)
            record = _record(profile)
            if "support" not in record and unlocked_patch.added(game):  # added by an older app
                record["support"] = True
                _save(profile, record)
            if record.get("support"):
                unlocked_patch.add(game)
        except (OSError, ValueError):
            pass


def open_game(profile):
    """Start the Mac app with stage support. False if it opened without."""
    _, game = locate(profile)
    # The launcher writes its settings again from memory, so only while it is closed. A player's own choice stays.
    if unlocked_patch.supported(game) and not unlocked_patch.running(game.parents[2]) and _opponents_stages(game) == "":
        _opponents_stages(game, "1")
    return unlocked_patch.open_game(profile, game)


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


def _music(document):
    """([(catalog track, weight)], what could not be read)"""
    from tools import music_catalog
    try:
        return [(entry["track"], entry["weight"]) for entry in music_catalog.stage_playlist(document)], []
    except Exception:  # whatever is wrong with its music, the stage still plays
        return [], ["Its music list"]


def _plays(path):
    """Whether the game can play this file. The same check as st_plays() in its studio_music.c."""
    size = path.stat().st_size
    with open(path, "rb") as file:
        head = file.read(0x80)
        if size < 0xC0 or size > MAX_TRACK or head[:8] != b" HALPST\0":
            return False
        rate, channels, left = struct.unpack_from(">3I", head, 8)
        if not 8000 <= rate <= 48000 or channels != 2 or left != 0x10000 or head[0x48:0x4C] != head[0x10:0x14]:
            return False
        blocks, last, at = set(), 0, 0x80
        while at not in blocks:
            if at % 32 or not last < at <= size - 32:
                return False
            blocks.add(at)
            last = at
            file.seek(at)
            length, end, following = struct.unpack(">3I", file.read(12))
            if not 0 < length <= min(0x10000, size - at - 32) or length % 32 or not 2 <= end < length:
                return False
            if following == 0xFFFFFFFF:
                break
            at = following
        return True


def _one_pass(song, back_to, samples):
    """A song of whole 64 KB blocks, ended after so many samples and looped to the start of a block."""
    block, channel = 0x10020, 0x8000
    blocks, rest = divmod(samples, channel // 8 * 14)
    frame, last = divmod(rest - 1, 14)
    size = (frame // 2 + 1) * 16
    at = 0x80 + blocks * block
    left, right = at + 32, at + 32 + channel
    return (song[:at] + struct.pack(">3I", size * 2, frame * 16 + 2 + last, 0x80 + back_to * block) + song[at + 12:left]
            + song[left:left + size] + song[right:right + size])


def _track_file(folder, track):
    return folder / MUSIC / f"{track}.hps"


def _stamp(path):
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns]


def _put_tracks(folder, tracks, ours, save):
    """Put the tracks that are not on the disc where the game looks for them. ours: {id: stamp}, the files send()
    wrote there. Returns the names of the tracks that will not play. Any other file with a track's number is the
    player's, or came from an opponent, and stays."""
    missing = []
    for track in tracks:
        number = track["runtime_music_id"]
        if number < DISC_TRACKS:
            continue
        source, target = Path(track["source_path"]), _track_file(folder, number)
        temporary = target.with_suffix(".tmp")
        try:
            if target.is_file():
                if _plays(target):
                    continue
                if _stamp(target) != ours.get(str(number)):
                    raise OSError("damaged, and not ours to replace")
            if not _plays(source):
                raise OSError("damaged")
            target.parent.mkdir(parents=True, exist_ok=True)
            if number in ONE_PASS:
                temporary.write_bytes(_one_pass(source.read_bytes(), *ONE_PASS[number]))
            else:
                shutil.copyfile(source, temporary)
            ours[str(number)] = _stamp(temporary)
            save()  # before the file has its name, so that none is ever left without a record
            os.replace(temporary, target)
        except OSError:
            missing.append(track["name"])
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return missing


def _prune_tracks(folder, ours):
    """Remove the tracks send() wrote that no stage in the game's folders lists any more."""
    used = set()
    try:
        for path in (folder / STAGES).rglob("*.sbstage") if ours else ():
            used.update(unlocked_stage.listed_tracks(path))
    except (OSError, ValueError):
        return  # a stage that cannot be read may need any of them
    for number, stamp in list(ours.items()):
        if int(number) in used:
            continue
        path = _track_file(folder, number)
        try:
            if path.is_file() and _stamp(path) == stamp:  # else it is the player's own
                path.unlink()
        except OSError:
            continue  # the game is reading it: the next send tries again
        del ours[number]


def send(server, profile, slug, patch=False):
    """Write a stage where the game lists it, in place of the file it got before. patch: add stage support first.

    Returns {music_missing}, {error} if there is something wrong with this stage, or {full: True}."""
    with _changing:
        folder, game = locate(profile)
        if patch:
            _switch(profile, True)
        elif _record(profile).get("support"):
            unlocked_patch.add(game)
        unlocked_patch.require(game)
        target = folder / IMPORTS
        try:
            target.mkdir(parents=True, exist_ok=True)
        except PermissionError as error:
            raise ValueError(unlocked_patch.locked(target)) from error
        disc = _disc(profile)
        record = _record(profile)
        files = record.setdefault("files", {})
        tracks = record.setdefault("tracks", {}).setdefault(str(folder), {})
        listed = {item.name.lower() for item in target.glob("*.sbstage")}
        old = next((file for file, owner in files.items() if owner == slug), None)
        listed.discard((old or "").lower())
        if len(listed) >= LISTED:
            return {"full": True}
        path = server.stage_json_path_from_slug(slug)
        if not server.is_stage_library_file(path):
            return {"error": "It is no longer in the library."}
        try:
            document = server.read_stage_json(path)
            name = str(document.get("name") or path.stem)
            playlist, music_missing = _music(document)
            music = unlocked_stage.music_rows([(track["runtime_music_id"], weight) for track, weight in playlist])
            data = unlocked_stage.stage_file(server.validate_authoring_stage_payload(document, source=slug), disc, music)
        except (json.JSONDecodeError, UnicodeDecodeError, AttributeError, LookupError, TypeError):
            return {"error": "This stage file is damaged."}
        except (ValueError, RuntimeError, OSError) as error:
            several = getattr(error, "errors", None)
            return {"error": str(several[0]["message"] if several else error)}
        file = _file_name(name, listed)
        temporary = target / (file + ".tmp")
        try:
            temporary.write_bytes(data)
            os.replace(temporary, target / file)
        except PermissionError as error:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise ValueError(unlocked_patch.locked(target)) from error
        if old and old != file:
            if old.lower() != file.lower():  # else it is the file just written
                (target / old).unlink(missing_ok=True)
            files.pop(old)
        files[file] = slug
        _save(profile, record)
        # Last, so that a full disk costs the stage its music and not the other way round.
        music_missing += _put_tracks(folder, [track for track, _ in playlist], tracks, lambda: _save(profile, record))
        _prune_tracks(folder, tracks)
        _save(profile, record)
        return {"music_missing": music_missing}
