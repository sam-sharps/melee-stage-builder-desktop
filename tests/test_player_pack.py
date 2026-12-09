"""Stock-player bootstrap and executable-delta invariants without a game disc."""

import bz2
import hashlib
import json
import zipfile

import pytest

from tools import build_stage_iso, prepare_player_pack as player


def number(value):
    packed = ((1 << 63) | -value) if value < 0 else value
    return packed.to_bytes(8, "little")


def delta(controls, differences, extra, size):
    control = bz2.compress(b"".join(number(i) for row in controls for i in row))
    differences = bz2.compress(differences)
    return (
        b"BSDIFF40"
        + number(len(control))
        + number(len(differences))
        + number(size)
        + control
        + differences
        + bz2.compress(extra)
    )


def test_console_delta_copies_and_repositions_the_players_original_bytes():
    patch = delta([(2, 1, -3), (3, 1, 0)], bytes([0, 1, 42, 0, 0]), b"xy", 7)
    assert player.apply_dol_delta(b"ABC", patch) == b"ACx*ABy"


@pytest.mark.parametrize(
    "patch",
    [
        b"not a patch",
        delta([(2, 0, 0)], b"\0", b"", 2),
        delta([(0, 2, 0)], b"", b"x", 2),
        delta([(0, 1, 0)], b"", b"XX", 1),
        delta([(0, 0, 0)], b"", b"", 1),
    ],
)
def test_malformed_console_delta_rejected(patch):
    with pytest.raises(ValueError):
        player.apply_dol_delta(b"original", patch)


def test_recipe_has_an_exact_non_executable_archive_inventory(tmp_path):
    path = tmp_path / "stock.sbrecipe"
    manifest = {
        "format": player.PROFILE,
        "retail_sha256": player.RETAIL_SHA256,
        "symbols_sha256": hashlib.sha256(b"{}").hexdigest(),
        "patch_sha256": hashlib.sha256(b"test").hexdigest(),
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("recipe.json", json.dumps(manifest))
        archive.writestr("symbols.json", b"{}")
        archive.writestr("runtime.bsdiff", b"test")
    assert player.load_recipe(path) == (manifest, b"test", b"{}")
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("do.py", "pass")
    with pytest.raises(ValueError, match="Unexpected"):
        player.load_recipe(path)


def test_stock_profile_preserves_runtime_options_and_rejects_missing_packs():
    options = player.build_options(
        {
            "tournament_stocks": 3,
            "include_original_tournament_stages": False,
            "external_stage_ids": [],
            "play_with_sound": True,
        }
    )
    assert options["tournament_stocks"] == 3
    assert not options["include_original_tournament_stages"]
    assert "play_with_sound" not in options
    for invalid in (
        {"ucf": "false"},
        {"tournament_timer_minutes": 0},
        {"external_stage_ids": ["a-mod"]},
        {"external_stage_music": {"a": []}},
    ):
        with pytest.raises(ValueError):
            player.build_options(invalid)


def test_stock_compiler_has_only_checked_in_source_and_original_templates():
    files = player.compiler_sources()
    assert len(set(files)) == len(files)
    assert all((player.ROOT / f).is_file() for f in files)
    assert all("external-stages" not in f and "character-skins" not in f for f in files)
    assert all(
        not f.lower().endswith((".dat", ".dol", ".iso", ".hps", ".png")) for f in files
    )
    assert not any("pokemon_stadium.json" in f for f in files)


def test_stock_address_remaps_do_not_touch_the_optional_catalog(monkeypatch):
    def unexpected():
        pytest.fail("stock build read the optional catalog")

    monkeypatch.setattr(
        build_stage_iso.external_stage_catalog, "external_stage_catalog", unexpected
    )
    assert (
        build_stage_iso.external_stage_address_remap_entries({}, [{"slot_index": 1}])
        == []
    )
