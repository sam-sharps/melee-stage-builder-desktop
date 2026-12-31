"""Stages sent to Melee Unlocked: where they go, what is kept, and the copy list that rebuilds them."""
import json
from pathlib import Path
import random
import struct
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT, ROOT / "stage-editor"):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
import unlocked_library
import unlocked_stage


@pytest.fixture
def setup(monkeypatch, tmp_path):
    profile, game, stages = tmp_path / "profile", tmp_path / "game", tmp_path / "stages"
    for folder in (profile, game, stages):
        folder.mkdir()
    (game / "melee_game.dll").write_bytes(b"MZ" + unlocked_library.PATCHED)
    monkeypatch.setattr(unlocked_library, "locate", lambda _: (game, game / "melee_game.dll"))
    monkeypatch.setattr(unlocked_library, "_disc", lambda _: None)
    monkeypatch.setattr(unlocked_stage, "stage_file",
                        lambda document, disc: (document["name"].encode(), document.get("size", 100)))
    server = SimpleNamespace(
        stage_json_path_from_slug=lambda slug: stages / (slug + ".json"),
        is_stage_library_file=Path.is_file,
        read_stage_json=lambda path: json.loads(path.read_text()),
        validate_authoring_stage_payload=lambda document, source: document)

    def add(slug, name, **fields):
        (stages / (slug + ".json")).write_text(json.dumps({"name": name, **fields}))
    return SimpleNamespace(profile=profile, game=game, imports=game / unlocked_library.IMPORTS, add=add,
                           send=lambda *slugs: unlocked_library.send(server, profile, slugs))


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


def test_a_rename_of_capitals_keeps_the_file(setup):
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


def test_one_bad_stage_does_not_stop_the_others(setup, monkeypatch):
    def stage_file(document, disc):
        if document["name"] == "Bad":
            raise RuntimeError("Its art is missing.")
        return b"stage", 5
    monkeypatch.setattr(unlocked_stage, "stage_file", stage_file)
    setup.add("a", "Bad")
    setup.add("b", "Good")
    result = setup.send("a", "b")
    assert [item["name"] for item in result["sent"]] == ["Good"]
    assert result["failed"] == [{"name": "Bad", "error": "Its art is missing."}]


def test_sending_again_follows_a_rename_and_keeps_other_files(setup):
    setup.add("a", "Levels")
    setup.add("b", "Levels")
    setup.imports.mkdir(parents=True)
    (setup.imports / "Temple.sbstage").write_bytes(b"from the game's own editor")
    result = setup.send("a", "b")
    assert [item["online"] for item in result["sent"]] == [True, True]
    assert names(setup) == ["Levels 2.sbstage", "Levels.sbstage", "Temple.sbstage"]
    setup.add("a", "Temple")
    setup.send("a")
    assert names(setup) == ["Levels 2.sbstage", "Temple 2.sbstage", "Temple.sbstage"]
    assert (setup.imports / "Temple.sbstage").read_bytes() == b"from the game's own editor"


def test_a_name_the_menu_cannot_show(setup):
    setup.add("a", "../Ünder: World?")
    result = setup.send("a")
    assert names(setup) == ["nder World.sbstage"]
    assert unlocked_library.sent_file(setup.profile, Path(result["sent"][0]["path"]).resolve())
    assert not unlocked_library.sent_file(setup.profile, (setup.game / "melee_game.dll").resolve())


def test_one_stage_that_cannot_be_sent_does_not_stop_the_rest(setup, monkeypatch):
    def stage_file(document, disc):
        if document["name"] == "Bad":
            raise unlocked_stage.UnlockedStageError("Too many surfaces.")
        return b"stage", unlocked_stage.ONLINE_LIMIT + 1
    monkeypatch.setattr(unlocked_stage, "stage_file", stage_file)
    setup.add("a", "Bad")
    setup.add("b", "Big")
    result = setup.send("a", "b")
    assert result["failed"] == [{"name": "Bad", "error": "Too many surfaces."}]
    assert [item["online"] for item in result["sent"]] == [False]


def test_an_unpatched_game_or_a_full_list_is_refused(setup):
    setup.add("a", "Levels")
    (setup.game / "melee_game.dll").write_bytes(b"MZ")
    with pytest.raises(ValueError, match="patch"):
        setup.send("a")
    assert not setup.imports.exists()
    (setup.game / "melee_game.dll").write_bytes(unlocked_library.PATCHED)
    setup.imports.mkdir(parents=True)
    for number in range(unlocked_library.LISTED):
        (setup.imports / f"{number}.sbstage").touch()
    result = setup.send("a")
    assert not result["sent"] and "32" in result["failed"][0]["error"]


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
