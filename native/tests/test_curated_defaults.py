"""The desktop installer, setup preview and default game share one starter list."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import prepare_curated_pack


def test_installed_starters_and_launch_stage_agree():
    root = Path(__file__).resolve().parents[2]
    manifest = json.loads((root / "tools/studio-workspace-files.json").read_text())
    preset = json.loads((root / "tools/curated_pack.json").read_text())
    stages = root / "curated-seeds/stage-editor/stages"
    folder = json.loads((stages / "sam_test/.stage-pack").read_text())
    names = []
    for slug in preset["stages"]:
        source = stages / (slug + ".json")
        assert source.relative_to(root).as_posix() in manifest["files"]
        names.append(json.loads(source.read_text())["name"])
    assert names == ["Rotated Land", "Inverse Battlefield", "Levels", "Ultimate Destination"]
    assert folder["stage_order"] == folder["selected_stage_slugs"] == preset["stages"]
    assert folder["launch_stage_slug"] == preset["stages"][0]
    assert preset["options"]["include_original_tournament_stages"]
    assert {p.stem for p in (stages / "sam_test").glob("*.json")} == {
        Path(slug).name for slug in preset["stages"]
    }


def test_repair_uses_starter_without_recreating_players_moved_document(tmp_path):
    server = SimpleNamespace(
        sanitize_stage_path_parts=lambda slug: slug.split("/"),
        stage_json_path_from_slug=lambda slug: tmp_path / (slug + ".json"),
        package_custom_stage_capacity=lambda **kw: 10,
    )
    compiler = SimpleNamespace(selected_stages_with_skins=lambda *a, **kw: [], EXTERNAL_TEMPLATE_SOURCES={})
    options = {"include_original_tournament_stages": False, "external_stage_ids": []}
    slug = "sam_test/06_dream_land_64"
    args = (server, compiler, [slug], options)
    [(path, _)] = prepare_curated_pack._stage_sources(*args, starter=True)
    assert json.loads(path.read_bytes())["name"] == "Rotated Land"
    with pytest.raises(ValueError, match="missing"):
        prepare_curated_pack._stage_sources(*args)
    assert not list(tmp_path.iterdir())
