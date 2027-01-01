"""Stages sent to Melee Unlocked: where they go, what is kept, and the copy list that rebuilds them."""
import base64
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import random
import struct
import sys
import time
from types import SimpleNamespace
import zipfile
import zlib

import pytest

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT, ROOT / "stage-editor"):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
from authoring_validation import StageAuthoringValidationError
import unlocked_library
import unlocked_patch
import unlocked_stage


@pytest.fixture
def setup(monkeypatch, tmp_path):
    profile, game, stages = tmp_path / "profile", tmp_path / "game", tmp_path / "stages"
    for folder in (profile, game, stages):
        folder.mkdir()
    (game / "melee_game.dll").write_bytes(b"MZ" + unlocked_patch.PATCHED)
    monkeypatch.setattr(unlocked_library, "locate", lambda _: (game, game / "melee_game.dll"))
    monkeypatch.setattr(unlocked_library, "_disc", lambda _: None)
    monkeypatch.setattr(unlocked_patch.sys, "platform", "win32")
    monkeypatch.setattr(unlocked_patch, "_needs_compat", lambda: False)
    monkeypatch.setattr(unlocked_stage, "stage_file",
                        lambda document, disc, music: document["name"].encode())
    server = SimpleNamespace(
        stage_json_path_from_slug=lambda slug: stages / (slug + ".json"),
        is_stage_library_file=Path.is_file,
        read_stage_json=lambda path: json.loads(path.read_text()),
        validate_authoring_stage_payload=lambda document, source: document)

    def add(slug, name, **fields):
        (stages / (slug + ".json")).write_text(json.dumps({"name": name, **fields}))
    return SimpleNamespace(profile=profile, game=game, imports=game / unlocked_library.IMPORTS, add=add, stages=stages,
                           send=lambda *slugs: [unlocked_library.send(server, profile, slug) for slug in slugs])


def test_long_names_stay_listed_in_the_game():
    first = unlocked_library._file_name("Fountain of Dreams with a much longer name", set())
    second = unlocked_library._file_name("Fountain of Dreams with a much longer name", {first.lower()})
    assert unlocked_library._file_name("Luigi's Story", set()) == "Luigis Story.sbstage"
    assert first != second and max(len(first), len(second)) < 40


def test_finding_the_mac_app(monkeypatch, tmp_path):
    monkeypatch.setattr(unlocked_library.sys, "platform", "darwin")
    monkeypatch.setattr(unlocked_library.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(unlocked_library, "APPLICATIONS", tmp_path / "Applications")
    with pytest.raises(unlocked_library.NotFound):
        unlocked_library.locate(tmp_path)
    chosen = tmp_path / "elsewhere/Unlocked.app"
    for app in (tmp_path / "Applications/MeleeUnlocked.app", chosen):
        (app / "Contents/Resources").mkdir(parents=True)
        (app / "Contents/Resources/melee_game-arm64.so").touch()
    support = tmp_path / "Library/Application Support/Melee Unlocked/User/Slippi"
    assert unlocked_library.locate(tmp_path) == (support, tmp_path / "Applications/MeleeUnlocked.app/Contents/Resources/melee_game-arm64.so")
    unlocked_library._save(tmp_path, {"folder": str(chosen)})
    assert unlocked_library.locate(tmp_path)[1].is_relative_to(chosen)


def names(setup):
    return sorted(path.name for path in setup.imports.iterdir())


def test_a_rename_of_capitals_keeps_the_file(setup, tmp_path):
    (tmp_path / "case").touch()
    if not (tmp_path / "CASE").exists():
        pytest.skip("This disk tells capitals apart; those of Windows and Macs do not")
    setup.add("a", "Levels")
    setup.send("a")
    setup.add("a", "LEVELS")
    setup.send("a")
    assert [name.lower() for name in names(setup)] == ["levels.sbstage"]


def test_a_sent_stage_is_followed_in_the_library(setup):
    setup.add("a", "Levels")
    setup.send("a")
    unlocked_library.follow(setup.profile, "a", "folder/b")
    assert unlocked_library._record(setup.profile)["files"] == {"Levels.sbstage": "folder/b"}
    # Deleted from the library: what was sent stays, even when another stage gets its place there.
    unlocked_library.follow(setup.profile, "folder/b")
    setup.add("a", "Another")
    setup.send("a")
    assert names(setup) == ["Another.sbstage", "Levels.sbstage"]


def test_a_bad_stage_says_what_is_wrong(setup, monkeypatch):
    def stage_file(document, disc, music):
        raise {"Bad": RuntimeError("Its art is missing."), "Twice": StageAuthoringValidationError([{"message": "No floor."}, {}])}[document["name"]]
    monkeypatch.setattr(unlocked_stage, "stage_file", stage_file)
    setup.add("a", "Bad")
    setup.add("b", "Twice")
    for slug, text in (("cut", '{"name":'), ("list", "[]")):
        (setup.stages / (slug + ".json")).write_text(text)
    assert setup.send("a", "b", "cut", "list", "gone") == [
        {"error": "Its art is missing."}, {"error": "No floor."}, {"error": "This stage file is damaged."},
        {"error": "This stage file is damaged."}, {"error": "It is no longer in the library."}]
    assert not names(setup)


def test_sending_again_follows_a_rename_and_keeps_other_files(setup):
    setup.add("a", "Levels")
    setup.add("b", "Levels")
    setup.imports.mkdir(parents=True)
    (setup.imports / "Temple.sbstage").write_bytes(b"from the game's own editor")
    setup.send("a", "b")
    assert names(setup) == ["Levels 2.sbstage", "Levels.sbstage", "Temple.sbstage"]
    setup.add("a", "Temple")
    setup.send("a")
    assert names(setup) == ["Levels 2.sbstage", "Temple 2.sbstage", "Temple.sbstage"]
    assert (setup.imports / "Temple.sbstage").read_bytes() == b"from the game's own editor"


def test_a_name_the_menu_cannot_show(setup):
    setup.add("a", "../Ünder: World?")
    setup.send("a")
    assert names(setup) == ["nder World.sbstage"]


def test_an_unpatched_game_or_a_full_list_is_refused(setup, monkeypatch):
    setup.add("a", "Levels")
    (setup.game / "melee_game.dll").write_bytes(b"MZ")
    with pytest.raises(ValueError, match="patch"):
        setup.send("a")
    assert not setup.imports.exists()
    (setup.game / "melee_game.dll").write_bytes(unlocked_patch.PATCHED)
    setup.imports.mkdir(parents=True)
    for number in range(unlocked_library.LISTED):
        (setup.imports / f"{number}.sbstage").touch()
    monkeypatch.setattr(unlocked_stage, "stage_file", None)  # nothing is built for a stage that has no place
    assert setup.send("a") == [{"full": True}]


def test_a_full_list_still_takes_a_newer_copy(setup):
    setup.add("a", "Levels")
    setup.send("a")
    for number in range(unlocked_library.LISTED - 1):
        (setup.imports / f"{number}.sbstage").touch()
    setup.add("a", "Towers")
    setup.add("b", "Another")
    assert setup.send("a", "b") == [{"music_missing": []}, {"full": True}]
    assert len(names(setup)) == unlocked_library.LISTED


def test_stages_sent_at_the_same_time_are_all_remembered(setup, monkeypatch):
    build = unlocked_stage.stage_file
    monkeypatch.setattr(unlocked_stage, "stage_file", lambda *given: time.sleep(.02) or build(*given))
    for slug in "abcd":
        setup.add(slug, "Levels")
    with ThreadPoolExecutor() as pool:
        list(pool.map(setup.send, "abcd"))
    assert sorted(unlocked_library._record(setup.profile)["files"].values()) == list("abcd")
    setup.send(*"abcd")
    assert len(names(setup)) == 4


def decode_delta(data, sources):
    at = 0

    def varint():
        nonlocal at
        value = shift = 0
        while True:
            byte = data[at]
            at += 1
            value |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return value
    ops, shifts, place = [], [0] * len(sources), 0
    for _ in range(varint()):
        literal, length = varint(), varint()
        source = change = 0
        if length:
            source = data[at]
            at += 1
            change = varint()
            change = change >> 1 if not change & 1 else -(change + 1 >> 1)
        ops.append((literal, length, source, change))
    count = varint()
    literals, out = data[at:], bytearray()
    assert count == len(literals)
    for literal, length, source, change in ops:
        out += literals[:literal]
        literals = literals[literal:]
        if length:
            shifts[source] += change
            start = len(out) + shifts[source]
            out += sources[source][start:start + length]
    return bytes(out)


def test_the_copy_list_rebuilds_the_file_and_stays_small():
    rng = random.Random(4)
    sources = [rng.randbytes(20_000), rng.randbytes(9_000)]
    data = bytearray(sources[0][:8_000] + sources[1][1_000:7_000] + bytes(4_000) + sources[0][3_000:12_000])
    for at in range(0, len(data), 1_500):
        struct.pack_into(">f", data, at // 4 * 4, at * .37)
    encoded = unlocked_stage.encode_delta(bytes(data), sources)
    assert decode_delta(encoded, sources) == data
    assert len(encoded) < 4_600


def song(number, blocks=2):
    """The smallest track the game plays, different for each number."""
    data = bytearray(b" HALPST\0" + struct.pack(">3I", 32000, 2, 0x10000) + bytes(0x6C))
    struct.pack_into(">I", data, 0x48, 0x10000)
    for index in range(blocks):
        following = len(data) + 64 if index + 1 < blocks else 0x80
        data += struct.pack(">3I", 32, 31, following) + bytes(20) + bytes([number]) * 32
    return bytes(data)


def sent_stage(name, music):
    """A .sbstage as stage_file() writes it, with a little of everything before its music."""
    package = {"components": [], "spawns": [(1, 2)], "respawns": [(3, 4)], "motions": [], "motion_points": []}
    payload = b"MSBS" + bytes(12) + b"\1\4Gr.d" + bytes(8) + unlocked_stage.encode_delta(b"new" + bytes(range(90)), [
        bytes(range(90))]) + unlocked_stage._runtime(package, {"joint_of": {}, "lines": []}, {"blocks": []}, music)
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("stage.json", json.dumps({"format": "studio", "name": name, "data": base64.b64encode(
            packer.compress(payload) + packer.flush()).decode()}))
    return out.getvalue()


@pytest.fixture
def tracks(setup, monkeypatch, tmp_path):
    """Four of the app's own tracks as small files; the fourth is damaged."""
    from tools import music_catalog
    known = music_catalog.music_catalog()["by_id"]
    ids = {number: next(id for id, track in known.items() if track["runtime_music_id"] == number)
           for number in (98, 133, 141, 147)}
    for number, id in ids.items():
        source = tmp_path / f"source-{number}.hps"
        source.write_bytes(song(number) if number != 147 else b"version https://git-lfs")
        monkeypatch.setitem(known[id], "source_path", source)
    rows = {}

    def stage_file(document, disc, music):
        rows[document["name"]] = music
        return sent_stage(document["name"], music)
    monkeypatch.setattr(unlocked_stage, "stage_file", stage_file)
    folder = lambda: setup.game / unlocked_library.MUSIC
    return SimpleNamespace(
        rows=rows, folder=folder,
        files=lambda: sorted(path.name for path in folder().iterdir()) if folder().is_dir() else [],
        music=lambda *numbers, **extra: {"music": {"playlist": [
            {"track": ids.get(number, extra.get(str(number))), "weight": weight} for number, weight in numbers]}})


def test_music_goes_with_its_stage(setup, tracks):
    setup.add("a", "One", **tracks.music((98, 1000), (141, 1), (81, 500), **{"81": "melee:81:sp_zako"}))
    setup.add("b", "Two", **tracks.music((141, 50)))
    setup.add("c", "Plain")
    result = setup.send("a", "b", "c")
    assert [item["music_missing"] for item in result] == [[], [], []]
    assert tracks.rows == {"One": [(98, 255), (141, 1), (81, 128)], "Two": [(141, 50)], "Plain": []}
    assert tracks.files() == ["141.hps", "98.hps"]
    # Shared: it stays until neither uses it.
    setup.add("a", "One")
    setup.send("a")
    assert tracks.files() == ["141.hps"]
    (setup.imports / "Two.sbstage").unlink()
    setup.send("c")
    assert tracks.files() == []


def test_a_missing_or_damaged_track_does_not_stop_a_stage(setup, tracks):
    (setup.profile.parent / "source-141.hps").unlink()
    setup.add("a", "One", **tracks.music((141, 75), (147, 50), (98, 50)))
    setup.add("b", "Two", music={"playlist": [{"track": "nobody:7:knows"}]})
    result = setup.send("a", "b")
    assert result[0]["music_missing"] == ["Gerudo Valley (3DS)", "Final Fantasy X - Battle Theme"]
    assert result[1]["music_missing"]
    # The list says the same whatever is installed: the stage's identity online comes from it.
    assert tracks.rows == {"One": [(141, 75), (147, 50), (98, 50)], "Two": []}
    assert tracks.files() == ["98.hps"]


def test_the_players_own_track_files_stay(setup, tracks):
    tracks.folder().mkdir(parents=True)
    theirs = song(1, blocks=3)
    (tracks.folder() / "98.hps").write_bytes(theirs)
    setup.add("a", "One", **tracks.music((98, 1), (141, 1)))
    assert setup.send("a")[0]["music_missing"] == []
    assert (tracks.folder() / "98.hps").read_bytes() == theirs
    (tracks.folder() / "141.hps").write_bytes(b"their own version")
    setup.add("a", "One")
    setup.send("a")
    assert tracks.files() == ["141.hps", "98.hps"]


def test_only_whole_tracks_count(setup, tracks):
    source = setup.profile.parent / "source-98.hps"
    source.write_bytes(song(98)[:-32])
    setup.add("a", "One", **tracks.music((98, 1), (141, 1)))
    tracks.folder().mkdir(parents=True)
    (tracks.folder() / "141.hps").write_bytes(song(141)[:-1])  # not ours, so it stays
    missing = setup.send("a")[0]["music_missing"]
    assert missing == ["Metal Mario Fight", "Gerudo Valley (3DS)"]
    assert tracks.files() == ["141.hps"]
    source.write_bytes(song(98))
    (tracks.folder() / "141.hps").unlink()
    assert setup.send("a")[0]["music_missing"] == []
    assert tracks.files() == ["141.hps", "98.hps"]


def test_a_song_that_repeats_for_half_an_hour_goes_once():
    channel, music = 0x8000, random.Random(1)
    song = bytearray(b" HALPST\0" + bytes(0x78))
    parts = [(music.randbytes(channel), music.randbytes(channel)) for _ in range(4)]
    for index, (left, right) in enumerate(parts):
        song += struct.pack(">3I", 0x10000, 0xFFFF, 0x80 + (index + 1) % 4 * 0x10020) + bytes([index]) * 20 + left + right
    # Two blocks, two frames of 14 samples and 5 samples more.
    cut = unlocked_library._one_pass(bytes(song), 1, 2 * channel // 8 * 14 + 33)
    at = 0x80 + 2 * 0x10020
    assert cut[:at] == song[:at]
    assert struct.unpack_from(">3I", cut, at) == (64, 2 * 16 + 2 + 4, 0x80 + 0x10020) and cut[at + 12:at + 32] == bytes([2]) * 20
    assert cut[at + 32:] == parts[2][0][:32] + parts[2][1][:32]


@pytest.mark.parametrize("at, value", [
    (0, 0), (8, 7999), (12, 1), (16, 0x8000), (0x48, 0), (0x80, 0), (0x80, 33), (0x80, 1 << 30), (0x84, 32),
    (0x84, 1), (0x88, 0x40), (0x88, 0xA0), (0x88, 0x100000), (0xC8, 0xA0)])
def test_tracks_the_game_would_refuse(tmp_path, at, value):
    path = tmp_path / "track.hps"
    data = bytearray(song(98))
    path.write_bytes(data)
    assert unlocked_library._plays(path)
    struct.pack_into(">I", data, at, value)
    path.write_bytes(data)
    assert not unlocked_library._plays(path)


def test_a_track_stays_while_any_stage_there_lists_it(setup, tracks):
    setup.add("a", "One", **tracks.music((98, 1), (141, 1)))
    setup.send("a")
    # A stage somebody else sent, or one sent from here and renamed.
    (setup.imports / "Other.sbstage").write_bytes(sent_stage("Other", [(98, 5)]))
    setup.add("a", "One")
    setup.send("a")
    assert tracks.files() == ["98.hps"]
    # One that cannot be read may list it too; one that is not from this app does not.
    (setup.imports / "Other.sbstage").write_bytes(sent_stage("Other", [(98, 5)] * 3)[:-400])
    with zipfile.ZipFile(setup.imports / "Editor.sbstage", "w") as archive:
        archive.writestr("stage.json", '{"format": "sb", "data": 5}')
    with zipfile.ZipFile(setup.imports / "Later.sbstage", "w") as archive:
        archive.writestr("stage.json", '{"format": "studio", "data": ""}')
    setup.send("a")
    assert tracks.files() == ["98.hps"]
    (setup.imports / "Later.sbstage").unlink()
    setup.send("a")
    assert tracks.files() == []


def test_a_stage_that_cannot_be_written_leaves_no_track(setup, tracks):
    setup.add("a", "One", **tracks.music((98, 1)))
    (setup.imports / "One.sbstage.tmp").mkdir(parents=True)
    with pytest.raises((OSError, ValueError)):  # Windows takes the folder in the way for one it may not write
        setup.send("a")
    assert tracks.files() == []


def test_a_full_disk_costs_only_the_music(setup, tracks, monkeypatch):
    def copyfile(source, target):
        Path(target).write_bytes(b"part of it")
        raise OSError("No space left on device")
    monkeypatch.setattr(unlocked_library.shutil, "copyfile", copyfile)
    setup.add("a", "One", **tracks.music((98, 1)))
    assert setup.send("a")[0]["music_missing"] == ["Metal Mario Fight"]
    assert names(setup) == ["One.sbstage"] and tracks.files() == []


def test_another_game_folder_keeps_its_own_tracks(setup, tracks, monkeypatch, tmp_path):
    setup.add("a", "One", **tracks.music((98, 1)))
    setup.send("a")
    first, setup.game = setup.game, tmp_path / "another game"
    setup.game.mkdir()
    (setup.game / "melee_game.dll").write_bytes(unlocked_patch.PATCHED)
    monkeypatch.setattr(unlocked_library, "locate", lambda _: (setup.game, setup.game / "melee_game.dll"))
    setup.send("a")
    assert tracks.files() == ["98.hps"]
    setup.add("a", "One")
    setup.send("a")
    assert tracks.files() == []
    assert (first / unlocked_library.MUSIC / "98.hps").is_file()


def test_an_imported_stage_keeps_its_original_music(setup, tracks, monkeypatch):
    from tools import music_catalog
    # None of its files are here, and the list is still the same.
    stages = {"akaneia_fichina": {"files": [
        {"role": "music", "music_id": 133, "iso_path": "fichina.hps", "weight": 89}]}}
    monkeypatch.setattr(music_catalog.external_stage_catalog, "_raw_installation_catalog", lambda: ({}, stages))
    setup.add("a", "Fichina", importedStage={"assetId": "akaneia_fichina"})
    setup.add("b", "Mine", importedStage={"assetId": "akaneia_fichina"}, **tracks.music((98, 10)))
    setup.send("a", "b")
    assert tracks.rows == {"Fichina": [(133, 89)], "Mine": [(98, 10)]}


SIGNED_IN = b"fullscreen=1\r\nyougame_session=made-up\r\n"


@pytest.fixture
def support(setup, monkeypatch):
    """The patch as a flag in the one library file, and a launcher with settings."""
    library, state = setup.game / "melee_game.dll", SimpleNamespace(open=set())
    library.write_bytes(b"official")
    (setup.game / "launcher.ini").write_bytes(SIGNED_IN)

    def put(data):
        if "game" in state.open:
            raise unlocked_patch.GameOpen(unlocked_patch.CLOSE)
        library.write_bytes(data)

    def require(game):
        if game.read_bytes() == b"official":
            raise unlocked_patch.PatchNeeded("Add stage support to Melee Unlocked?")
        if game.read_bytes() != unlocked_patch.PATCHED:
            raise ValueError(unlocked_patch.UNSUPPORTED)
    monkeypatch.setattr(unlocked_patch, "add", lambda game: game.read_bytes() == b"official" and put(unlocked_patch.PATCHED))
    monkeypatch.setattr(unlocked_patch, "remove", lambda game: put(b"official"))
    monkeypatch.setattr(unlocked_patch, "require", require)
    monkeypatch.setattr(unlocked_patch, "in_use", lambda path: path.name == unlocked_library.LAUNCHER and "launcher" in state.open)
    state.library, state.ini, state.profile = library, setup.game / "launcher.ini", setup.profile
    state.switch = lambda on: unlocked_library.switch(setup.profile, on)
    state.now = lambda: unlocked_library.support(setup.profile)
    return state


def test_the_switch_also_allows_friends_stages_and_takes_it_back(support):
    assert not support.now()["on"] and support.ini.read_bytes() == SIGNED_IN
    shown = support.switch(True)
    assert shown["on"] and shown["opponents"] and "made-up" not in json.dumps(shown)
    assert support.ini.read_bytes() == SIGNED_IN + b"sbdownloads=1\r\n"
    assert not support.switch(False)["on"] and support.ini.read_bytes() == SIGNED_IN
    support.ini.write_bytes(b"sbdownloads=0\nfullscreen=1")
    support.switch(True)
    support.switch(True)
    assert support.ini.read_bytes() == b"fullscreen=1\nsbdownloads=1\n"
    support.switch(False)
    assert support.ini.read_bytes() == b"fullscreen=1\nsbdownloads=0\n"


def test_a_choice_the_player_made_stays(support):
    support.ini.write_bytes(b"sbdownloads=1\n")
    support.switch(True)
    support.switch(False)
    assert support.ini.read_bytes() == b"sbdownloads=1\n"
    support.switch(True)
    support.ini.write_bytes(b"sbdownloads=0\n")  # turned off later, in the launcher
    unlocked_library.keep(support.profile)
    assert support.ini.read_bytes() == b"sbdownloads=0\n" and not support.now()["opponents"]


@pytest.mark.parametrize("program", ["launcher", "game"])
def test_an_open_game_switches_nothing(support, program):
    support.open.add(program)
    with pytest.raises(unlocked_patch.GameOpen):
        support.switch(True)
    assert support.library.read_bytes() == b"official" and support.ini.read_bytes() == SIGNED_IN
    support.open.clear()
    support.switch(True)
    support.open.add(program)
    with pytest.raises(unlocked_patch.GameOpen):
        support.switch(False)
    assert support.now()["on"] and support.ini.read_bytes().endswith(b"sbdownloads=1\r\n")


def test_a_game_that_never_ran_gets_no_settings_file(support):
    support.ini.unlink()
    assert support.switch(True)["on"] and not support.ini.exists()


def test_it_stays_on_after_an_update_and_off_when_switched_off(support):
    support.switch(True)
    support.library.write_bytes(b"official")  # Melee Unlocked updated itself
    unlocked_library.keep(support.profile)
    assert support.now()["on"]
    support.library.write_bytes(b"official")
    support.open.add("game")
    shown = support.now()
    assert not shown["on"] and shown["problem"] == unlocked_patch.CLOSE
    support.open.clear()
    support.library.write_bytes(b"next version")
    shown = support.now()
    assert not shown["on"] and shown["problem"] == unlocked_patch.UNSUPPORTED
    support.library.write_bytes(b"official")
    support.switch(False)
    unlocked_library.keep(support.profile)
    assert support.library.read_bytes() == b"official" and not support.now()["problem"]


def test_support_from_an_older_app_is_kept_up(support):
    support.library.write_bytes(unlocked_patch.PATCHED)
    unlocked_library.keep(support.profile)
    support.library.write_bytes(b"official")
    assert support.now()["on"]


def test_no_game_found(support, monkeypatch):
    def locate(_):
        raise unlocked_library.NotFound("Melee Unlocked was not found")
    monkeypatch.setattr(unlocked_library, "locate", locate)
    assert support.now() == {"found": False}
    unlocked_library.keep(support.profile)
