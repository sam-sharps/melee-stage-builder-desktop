"""Stage support added to Melee Unlocked: which files are touched, and when nothing is."""
import hashlib
import json
from pathlib import Path
import plistlib
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT, ROOT / "stage-editor"):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
import unlocked_patch
from native.stage_builder import package_studio


def sha(data):
    return hashlib.sha256(data).hexdigest()


def library(name, patched=False):
    data = b"MZ " + name + (unlocked_patch.PATCHED if patched else b"")
    return data, b"# dll_size %d\n%s" % (len(data), name)


MAIN, COMPAT, MAC = library(b"main"), library(b"compat"), library(b"mac")
NEW_MAIN, NEW_COMPAT, NEW_MAC = library(b"new main", True), library(b"new compat", True), library(b"new mac", True)


def put(path, pair):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pair[0])
    path.with_suffix(".snapexcl").write_bytes(pair[1])


@pytest.fixture
def carried(tmp_path):
    folder, libraries = tmp_path / "stage-patch", {}
    for system, official, name, patched in (("win32", MAIN, "windows/melee_game.dll", NEW_MAIN),
                                            ("win32", COMPAT, "windows/melee_game_compat.dll", NEW_COMPAT),
                                            ("darwin", MAC, "macos/melee_game.so", NEW_MAC)):
        put(folder / name, patched)
        libraries.setdefault(system, {})[sha(official[0])] = {
            "version": "1.1.23", "official_exclusions_sha256": sha(official[1]), "library": name, "library_sha256": sha(patched[0]),
            "exclusions": str(Path(name).with_suffix(".snapexcl")), "exclusions_sha256": sha(patched[1])}
    (folder / "manifest.json").write_text(json.dumps(
        {"schema": "melee.stage-builder.unlocked-patch/v1", "libraries": libraries}))
    for name in ("source.patch", "LICENSE.txt", "README.txt"):
        (folder / name).write_text(name)
    return folder


@pytest.fixture
def game(carried, monkeypatch, tmp_path):
    monkeypatch.setenv("MELEE_STAGE_BUILDER_UNLOCKED_PATCH", str(carried))
    monkeypatch.setattr(unlocked_patch.sys, "platform", "win32")
    monkeypatch.setattr(unlocked_patch, "_needs_compat", lambda: False)
    put(tmp_path / "game/melee_game.dll", MAIN)
    return tmp_path / "game/melee_game.dll"


def read(path):
    return path.read_bytes(), path.with_suffix(".snapexcl").read_bytes()


def originals(path):
    return tuple(item.with_name(item.name + ".original").read_bytes() for item in (path, path.with_suffix(".snapexcl")))


def files(game):
    return {path.name: path.read_bytes() for path in game.parent.iterdir()}


def test_the_player_is_asked_then_never_again_until_an_update(game):
    with pytest.raises(unlocked_patch.PatchNeeded, match="^Add stage support"):
        unlocked_patch.require(game)
    unlocked_patch.add(game)
    unlocked_patch.require(game)
    assert read(game) == NEW_MAIN and originals(game) == MAIN
    before = files(game)
    unlocked_patch.add(game)
    assert files(game) == before and len(before) == 4
    put(game, MAIN)  # the game's updater puts its own files back
    with pytest.raises(unlocked_patch.PatchNeeded):
        unlocked_patch.require(game)


def test_both_libraries_are_patched_and_one_that_came_later_is_asked_about(game):
    unlocked_patch.add(game)
    compat = game.with_name("melee_game_compat.dll")
    put(compat, COMPAT)
    with pytest.raises(unlocked_patch.PatchNeeded):
        unlocked_patch.require(game)
    unlocked_patch.add(game)
    unlocked_patch.require(game)
    assert read(compat) == NEW_COMPAT and originals(compat) == COMPAT and originals(game) == MAIN


def test_an_unknown_version_is_never_written(game):
    put(game, library(b"next version"))
    before = files(game)
    for action in (unlocked_patch.require, unlocked_patch.add):
        with pytest.raises(ValueError, match="not ready for this version") as raised:
            action(game)
        assert not isinstance(raised.value, unlocked_patch.PatchNeeded)
    assert files(game) == before


def test_an_unknown_second_library_does_not_stop_the_one_in_use(game):
    compat = game.with_name("melee_game_compat.dll")
    put(compat, library(b"older version"))
    unlocked_patch.add(game)
    unlocked_patch.require(game)
    assert read(game) == NEW_MAIN and read(compat) == library(b"older version")


def test_a_processor_that_needs_the_second_library(game, monkeypatch):
    monkeypatch.setattr(unlocked_patch, "_needs_compat", lambda: True)
    before = files(game)
    with pytest.raises(ValueError, match="Press Play"):
        unlocked_patch.add(game)
    assert files(game) == before
    put(game.with_name("melee_game_compat.dll"), library(b"next version"))
    with pytest.raises(ValueError, match="not ready"):
        unlocked_patch.require(game)


def test_an_older_patch_is_updated_and_keeps_the_true_originals(game):
    unlocked_patch.add(game)
    put(game, library(b"first patch", True))
    with pytest.raises(unlocked_patch.PatchNeeded, match="^Update stage support"):
        unlocked_patch.require(game)
    unlocked_patch.add(game)
    assert read(game) == NEW_MAIN and originals(game) == MAIN
    # Stopped between its two files.
    game.with_suffix(".snapexcl").write_bytes(MAIN[1])
    with pytest.raises(unlocked_patch.PatchNeeded):
        unlocked_patch.require(game)
    unlocked_patch.add(game)
    assert read(game) == NEW_MAIN and originals(game) == MAIN


def test_the_kept_original_list_is_never_replaced_by_another(game):
    unlocked_patch.add(game)
    # Only the library came back, so the patch's own list is beside it.
    game.write_bytes(MAIN[0])
    unlocked_patch.add(game)
    assert read(game) == NEW_MAIN and originals(game) == MAIN
    game.write_bytes(MAIN[0])
    game.with_suffix(".snapexcl").unlink()
    unlocked_patch.add(game)
    assert read(game) == NEW_MAIN and originals(game) == MAIN


# The program too: the game can run from a copy of the library in memory, with the file closed.
@pytest.mark.parametrize("name", ["melee_game.dll", "melee_source.exe", "melee_source_compat.exe"])
def test_a_running_game_changes_nothing(game, monkeypatch, name):
    for program in unlocked_patch.WINDOWS_PROGRAMS:
        game.with_name(program).write_bytes(b"MZ")
    before, real = files(game), Path.open

    def in_use(path, mode="r", *rest, **more):
        if path.name == name and mode == "r+b":
            raise PermissionError(13, "in use")
        return real(path, mode, *rest, **more)
    monkeypatch.setattr(unlocked_patch.Path, "open", in_use)
    with pytest.raises(unlocked_patch.GameOpen, match="Close Melee Unlocked"):
        unlocked_patch.add(game)
    assert files(game) == before


def test_removing_it_leaves_the_folder_as_it_was(game):
    compat = game.with_name("melee_game_compat.dll")
    put(compat, COMPAT)
    before = files(game)
    unlocked_patch.remove(game)  # nothing was added yet
    assert files(game) == before and not unlocked_patch.added(game)
    unlocked_patch.add(game)
    assert unlocked_patch.added(game)
    unlocked_patch.remove(game)
    assert files(game) == before and not unlocked_patch.added(game)


def test_removing_it_again_finishes_what_was_stopped(game):
    before = files(game)
    unlocked_patch.add(game)
    game.with_suffix(".snapexcl").write_bytes(MAIN[1])  # the list is back, the library is not
    unlocked_patch.remove(game)
    assert files(game) == before
    unlocked_patch.add(game)
    game.write_bytes(MAIN[0])  # the game's updater brought the library, and our list is beside it
    unlocked_patch.remove(game)
    assert files(game) == before


def test_removing_it_after_an_update_keeps_the_new_version(game):
    unlocked_patch.add(game)
    newer = library(b"next version")
    put(game, newer)
    unlocked_patch.remove(game)
    assert read(game) == newer and len(files(game)) == 2


@pytest.mark.parametrize("damage", ["missing", "another"])
def test_without_the_right_originals_nothing_is_removed(game, damage):
    unlocked_patch.add(game)
    kept = game.with_name(game.name + ".original")
    kept.unlink() if damage == "missing" else kept.write_bytes(b"MZ of another version")
    before = files(game)
    with pytest.raises(ValueError, match="Install Melee Unlocked again"):
        unlocked_patch.remove(game)
    assert files(game) == before


def test_a_running_game_keeps_the_patch(game, monkeypatch):
    unlocked_patch.add(game)
    before = files(game)
    monkeypatch.setattr(unlocked_patch, "in_use", lambda path: path.name == "melee_source.exe")
    with pytest.raises(unlocked_patch.GameOpen):
        unlocked_patch.remove(game)
    assert files(game) == before


def test_what_each_system_is_offered(game, monkeypatch):
    assert unlocked_patch.offered() == "switch"
    monkeypatch.setattr(unlocked_patch.sys, "platform", "darwin")
    assert unlocked_patch.offered() == "open"
    monkeypatch.setenv("MELEE_STAGE_BUILDER_UNLOCKED_PATCH", str(game.parent / "none"))
    assert not unlocked_patch.offered()


def test_damaged_files_of_the_app_change_nothing(game, carried):
    before = files(game)
    (carried / "windows/melee_game.dll").write_bytes(b"cut short")
    with pytest.raises(ValueError, match="damaged"):
        unlocked_patch.add(game)
    assert files(game) == before


def test_an_app_without_the_patch_only_sends_to_a_game_that_has_it(game, monkeypatch):
    monkeypatch.setenv("MELEE_STAGE_BUILDER_UNLOCKED_PATCH", str(game.parent / "none"))
    with pytest.raises(ValueError, match="Add the patch, then send again"):
        unlocked_patch.require(game)
    put(game, NEW_MAIN)
    unlocked_patch.require(game)


@pytest.fixture
def mac(carried, monkeypatch, tmp_path):
    monkeypatch.setenv("MELEE_STAGE_BUILDER_UNLOCKED_PATCH", str(carried))
    monkeypatch.setattr(unlocked_patch.sys, "platform", "darwin")
    app = tmp_path / "Melee Unlocked.app"
    put(app / "Contents/Resources/melee_game-arm64.so", MAC)
    (app / "Contents/MacOS").mkdir()
    (app / "Contents/MacOS/UnlockedTestLauncher").touch()
    commands, running = [], {"1": ("/sbin/launchd", "")}  # {process: (program, what it was started with)}

    def run(command, **_):
        lines = []
        if command[0] != "/bin/ps":
            commands.append(command)
        elif "-p" in command:
            lines = [" ".join(running[process]) for process in command[-1].split(",")]
        else:
            lines = [f"  {process} {program}" for process, (program, _) in running.items()]
        return unlocked_patch.subprocess.CompletedProcess(command, 0, "\n".join(lines) + "\n", "")
    monkeypatch.setattr(unlocked_patch.subprocess, "run", run)
    return app, app / "Contents/Resources/melee_game-arm64.so", commands, running


def test_the_mac_app_is_opened_with_the_patch_and_left_as_it_is(mac, tmp_path):
    app, game, commands, _ = mac
    unlocked_patch.require(game)
    profile = tmp_path / "profile"
    for _ in range(2):
        assert unlocked_patch.open_game(profile, game)
    assert commands[0] == commands[1] and commands[0][:2] == ["/usr/bin/open", "--env"] and commands[0][3] == str(app)
    kept = Path(commands[0][2].removeprefix("MELEE_GAME_DLL="))
    assert kept.is_relative_to(profile) and read(kept) == NEW_MAC and read(game) == MAC
    # A changed or older copy is put right, and none are left over.
    kept.write_bytes(b"cut short")
    (kept.parents[1] / "older").mkdir()
    unlocked_patch.open_game(profile, game)
    assert read(kept) == NEW_MAC and [path.name for path in kept.parents[1].iterdir()] == [kept.parent.name]


def test_a_mac_version_we_do_not_know_opens_as_it_is(mac, tmp_path):
    app, game, commands, _ = mac
    put(game, library(b"next version"))
    unlocked_patch.require(game)
    assert not unlocked_patch.open_game(tmp_path, game)
    assert commands == [["/usr/bin/open", str(app)]]


def test_a_mac_app_that_was_patched_itself(mac, tmp_path):
    app, game, commands, _ = mac
    put(game, library(b"first patch", True))
    # Its version is not known: it opens as it is, and it has stage support.
    assert unlocked_patch.open_game(tmp_path, game)
    assert commands == [["/usr/bin/open", str(app)]]
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleShortVersionString": "1.1.23"}))
    assert unlocked_patch.open_game(tmp_path, game)
    assert read(Path(commands[1][2].removeprefix("MELEE_GAME_DLL="))) == NEW_MAC


@pytest.mark.parametrize("manifest", ['{"libraries": {"dar', "[]", "{}", '{"libraries": {"darwin": {"a": 1}}}'])
def test_a_damaged_manifest_only_stops_sending(mac, carried, manifest):
    assert unlocked_patch.offered()
    (carried / "manifest.json").write_text(manifest)
    assert not unlocked_patch.offered()
    with pytest.raises(ValueError, match="damaged"):
        unlocked_patch.require(mac[1])


def test_a_mac_app_that_is_not_found_can_be_chosen_when_opening(mac, monkeypatch, tmp_path):
    import native_library
    import unlocked_library
    import web_api
    api, answers = web_api.WebApi.__new__(web_api.WebApi), []
    monkeypatch.setattr(unlocked_library.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(api, "_send_json", lambda _, status, body: answers.append(body), raising=False)
    monkeypatch.setattr(api, "_read_json_object", lambda body: body, raising=False)
    monkeypatch.setattr(native_library, "profile_directory", lambda: tmp_path)
    found = []

    def locate(_):
        if not found:
            raise unlocked_library.NotFound("Melee Unlocked was not found")
        return tmp_path, found[0]
    monkeypatch.setattr(unlocked_library, "locate", locate)
    with pytest.raises(web_api.HttpError) as refused:
        api._open_melee_unlocked({})
    assert refused.value.extra["error_code"] == "melee_unlocked_not_found"
    monkeypatch.setattr(unlocked_library, "choose", lambda _: False)
    api._open_melee_unlocked({"choose": True})
    monkeypatch.setattr(unlocked_library, "choose", lambda _: found.append(mac[1]) or True)
    api._open_melee_unlocked({"choose": True})
    assert answers == [{"success": True, "cancelled": True}, {"success": True, "supported": True}]


def test_an_open_mac_game_comes_to_the_front_if_it_was_opened_here(mac, tmp_path):
    _, game, commands, running = mac
    program = "/Applications/Melee Unlocked.app/Contents/MacOS/UnlockedTestLauncher"
    unlocked_patch.open_game(tmp_path, game)
    running["70"] = running["71"] = program, "HOME=/ " + commands[0][2]
    assert unlocked_patch.open_game(tmp_path, game) and commands[0] == commands[1]
    running["71"] = program, "HOME=/"
    with pytest.raises(unlocked_patch.GameOpen, match="Close Melee Unlocked"):
        unlocked_patch.open_game(tmp_path, game)
    assert len(commands) == 2


def test_the_packaged_app_gets_the_libraries_of_its_own_system(carried, tmp_path):
    package_studio.bundle_stage_patch(carried, tmp_path / "win", "win32")
    found = {path.relative_to(tmp_path / "win").as_posix() for path in (tmp_path / "win").rglob("*") if path.is_file()}
    assert found == {"manifest.json", "source.patch", "LICENSE.txt", "README.txt", "windows/melee_game.dll",
                     "windows/melee_game.snapexcl", "windows/melee_game_compat.dll", "windows/melee_game_compat.snapexcl"}
    assert list(json.loads((tmp_path / "win/manifest.json").read_text())["libraries"]) == ["win32"]
    (carried / "macos/melee_game.so").write_bytes(b"another build")
    with pytest.raises(ValueError, match="differs"):
        package_studio.bundle_stage_patch(carried, tmp_path / "mac", "darwin")
