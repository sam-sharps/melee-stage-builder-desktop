"""A library stage reaches the friend's game as edits to a stage both already have."""
from copy import deepcopy
import json
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def online():
    import sys
    sys.path.insert(0, str(ROOT / "stage-editor"))
    try:
        import online_library
        yield online_library
    finally:
        sys.path.remove(str(ROOT / "stage-editor"))


def piece(name, prototype="b" * 8, **changes):
    return {"id": name, "prototype": prototype, "position": (0.0, 0.0), "rotation": (0.0,), "scale": (1.0, 1.0),
            "surface": (False, False, True), "material": "native", "traction": 0, "hidden": False, "shape": None,
            "kinds": [], "motion": {"type": "static", "period": 0, "phase": 0, "points": []}, **changes}


def view(*pieces, **points):
    return {"package": b"", "fixed": [], "pieces": list(pieces),
            "palette": {"b" * 8: piece("c" * 8), "d" * 8: piece("e" * 8, "d" * 8)},
            "points": {"camera": (-1, 1, 1, -1), "blast": (-2, 2, 2, -2), "spawn": [(0, 0)], "respawn": [(0, 5)], **points}}


IDENTITY = {"stage_id_hash": "0000beef", "package_version": 5, "package_sha1": "12" * 20}


def save(online, target, base, stage_id=7):
    records, motions, shapes, kinds = online._encode(online._plan(target, base), base, IDENTITY, stage_id)
    bank = online.card._encoded_bank(bank_size=online.BANK, generation=1, records=records, motions=motions,
                                     shapes=shapes, collision_kinds=kinds)
    stages = online.card.parse_editor_file(bank + bytes(online.BANK))["stages"]
    return stages[0]["records"] if stages else []


def test_only_differences_are_sent(online):
    base = view(piece("11111111"), piece("22222222"))
    assert save(online, view(piece("11111111"), piece("22222222")), base) == []
    moved, = save(online, view(piece("11111111", position=(3.0, 4.0)), piece("22222222")), base)
    assert moved["component_id_hash"] == "11111111" and moved["properties"] == ["position"]
    assert (moved["transform"]["x"], moved["transform"]["y"]) == (3, 4)


def test_removed_added_and_changed_pieces(online):
    base = view(piece("11111111"), piece("22222222"))
    target = view(piece("11111111", surface=(True, True, True), material=12, traction=3, hidden=True),
                  piece("99999999", "d" * 8, position=(9.0, 9.0)), piece("88888888", "d" * 8))
    rows = {row["component_id_hash"]: row for row in save(online, target, base)}
    assert rows["22222222"]["boolean_values"] == {"deleted": True}
    changed = rows["11111111"]
    assert changed["boolean_values"] == {"hidden": True, "drop_through": True, "left_ledge": True, "right_ledge": True}
    assert changed["material"] == 12 and changed["traction_code"] == 3
    copies = [row for row in rows.values() if row["prototype_component_id_hash"]]
    assert [row["duplicate_ordinal"] for row in copies] == [1, 2]
    assert all(row["prototype_stage_id_hash"] == "0000beef" and row["prototype_component_id_hash"] == "d" * 8 for row in copies)
    # grcustomeditui.c names the copies the same way, so later edits cannot collide.
    assert {row["component_id_hash"] for row in copies} == {f"{online._clone_id(7, 0xdddddddd, n):08x}" for n in (1, 2)}


def test_boundaries_and_spawns(online):
    rows = save(online, view(piece("11111111"), blast=(-3, 3, 3, -3), spawn=[(8, 9)]), view(piece("11111111")))
    assert {row["kind"] for row in rows} == {"blast_bounds", "spawn"}


@pytest.mark.parametrize("target", [
    view(piece("11111111"), camera=(-5, 5, 5, -5)),
    view(piece("11111111"), spawn=[(0, 0), (1, 1)]),
    view(piece("11111111"), piece("99999999", "f" * 8)),
    view(piece("11111111", material="lava")),
    view(piece("11111111", motion={"type": "linear", "period": 60, "phase": 0, "points": [{"dx": 0, "dy": 0}] * 2})),
    view(piece("11111111"), *(piece(f"{n:08x}", "d" * 8) for n in range(1, 35))),
])
def test_a_stage_the_edits_cannot_describe_is_refused(online, target):
    with pytest.raises(online.NotShareable):
        online._plan(target, view(piece("11111111")))


def test_names_fit_the_game(online):
    for name, expected in (("Sam's Été!", "Sams Ete"), ("\u57ce", "Stage"), ("x" * 50, "x" * 31), (None, "Stage")):
        assert online._name({"name": name}) == expected
        online.card._validate_stage_name(expected)


@pytest.fixture
def library(online, tmp_path):
    """A library of documents and a converter that reads edits from them."""
    folder = tmp_path / "stages"
    folder.mkdir()

    class Converter:
        installed = [{"identity": {**IDENTITY, "stage_id_hash": "00000001"}, "document": {}}]

        def has(self, document):
            return document.get("installed", False)

        def convert(self, document):
            if document.get("unsupported"):
                raise online.NotShareable("its scenery does not match an installed stage")
            return 0, document["pieces"]

        def encode(self, conversion, stage_id):
            target = view(piece("11111111"), *(piece(f"{n:08x}", "d" * 8) for n in range(1, conversion[1] + 1)))
            return online._encode(online._plan(target, view(piece("11111111"))), view(), IDENTITY, stage_id)

    def add(slug, age, **document):
        import os
        (folder / f"{slug}.json").write_text(json.dumps({"name": slug, "pieces": 1, **document}))
        os.utime(folder / f"{slug}.json", (1000 - age, 1000 - age))

    server = SimpleNamespace(
        list_stage_library=lambda: [{"slug": path.stem} for path in sorted(folder.glob("*.json"))],
        stage_library_purpose=lambda slug: "reference" if slug == "reference" else "user",
        stage_json_path_from_slug=lambda slug: folder / f"{slug}.json", read_stage_json=lambda path: json.loads(path.read_text()))
    return SimpleNamespace(add=add, build=lambda: online.build(SimpleNamespace(server=server), tmp_path, Converter()))


def test_library_becomes_one_save(online, library):
    library.add("older", 5)
    library.add("newer", 1, pieces=2)
    library.add("starter", 0, installed=True)
    library.add("reference", 0)
    library.add("other", 0, unsupported=True)
    data, chosen, skipped = library.build()
    assert chosen == ["newer", "older"] and list(skipped) == ["other"]
    report = online.card.parse_editor_file(data)
    assert len(data) == 65536 and report["generation"] == 1
    # 00000001 belongs to an installed stage, so the copies are numbered after it.
    assert [(row["stage_id_hash"], row["name"]) for row in report["names"]] == [("00000002", "newer"), ("00000003", "older")]
    assert report["catalog_order"] == ["00000002", "00000003"]
    assert [len(stage["records"]) for stage in report["stages"]] == [2, 1]


def test_an_empty_library_shares_nothing(library):
    library.add("starter", 0, installed=True)
    assert library.build() == (None, [], {})


def test_newest_stages_come_first_when_there_is_no_room(library, online):
    for number in range(40):
        library.add(f"stage{number:02}", number)
    data, chosen, skipped = library.build()
    assert chosen == [f"stage{number:02}" for number in range(online.card.EDITOR_MAX_CATALOG)]
    assert len(skipped) == 40 - len(chosen)
    online.card.parse_editor_file(data)
