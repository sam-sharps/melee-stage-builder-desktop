"""The read-only stage library is available before content setup completes."""
import json
import shutil
from pathlib import Path

from native.stage_builder import studio
from tools.meta_stage_compiler import _stable_u32


def test_preview_uses_the_matching_shipped_stage_photos_before_install(tmp_path, monkeypatch):
    photos = tmp_path / "stage-photos"
    photos.mkdir()
    monkeypatch.setattr(studio, "HERE", tmp_path)
    root = tmp_path / "workspace"
    (root / "tools").mkdir(parents=True)
    # The production catalog has two stages named Gerudo Valley. Select both
    # in this test so a future name-only match cannot attach the wrong image.
    selection = {"stages": [], "options": {"include_original_tournament_stages": True,
                                            "external_stage_ids": ["ace_build_gerudo_valley", "terminal_gerudo_valley"]}}
    (root / "tools/curated_pack.json").write_text(json.dumps(selection))
    catalog = Path("stage-editor/external-stages/catalog.json")
    (root / catalog).parent.mkdir(parents=True)
    shutil.copyfile(Path(__file__).resolve().parents[1] / catalog, root / catalog)
    fixture = {}
    for identity in ("neutral_template_battlefield", "external_template_terminal_gerudo_valley"):
        name = f"{_stable_u32(identity):08x}-{'1' * 40}-00000000.auto.bmp"
        (photos / name).touch()
        fixture[identity] = name
    cards = studio.preview_stages(root)
    battlefield = next(card for card in cards if card["group"] == "Melee originals" and card["name"] == "Battlefield")
    assert battlefield["photo"] == fixture["neutral_template_battlefield"]
    gerudos = [card for card in cards if card["name"] == "Gerudo Valley"]
    assert len(gerudos) == 2
    assert [card["photo"] for card in gerudos].count(fixture["external_template_terminal_gerudo_valley"]) == 1
    assert next(card for card in gerudos if "Terminal" in card["group"])["photo"]
    assert all(card["photo"] is None for card in gerudos if "Terminal" not in card["group"])
