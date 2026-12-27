"""Upgrade the editable samples without changing packs or user-authored stages."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import zipfile

import pytest

from native.stage_builder import studio


REPO = Path(__file__).resolve().parents[2]
LIBRARY = Path("stage-editor/stages")
SAMPLES = LIBRARY / "sam_test"
SEEDS = Path("curated-seeds") / SAMPLES
LEGACY = REPO / "tests/fixtures/stages/catalog_identity/sam_test"
LUIGI, BATTLEFIELD = "05_luigi_s_story", "11_battlefield_new"
KEPT = ["06_dream_land_64", "08_inverse_battlefield_2", "09_levels", "10_ultimate_destination"]


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.delenv("MELEE_STAGE_BUILDER_WORKSPACE", raising=False)
    monkeypatch.setattr(studio, "HERE", tmp_path)
    with zipfile.ZipFile(tmp_path / "workspace.zip", "w") as archive:
        for source in (REPO / SEEDS).iterdir():
            archive.write(source, source.relative_to(REPO))
        for name in (LIBRARY / "neutral_templates/battlefield.json", Path("tools/curated_pack.json")):
            archive.write(REPO / name, name)
        archive.writestr("curated-seeds/stage-editor/stages/imported_terminal/template.json", "{}")
    path = tmp_path / "player"
    path.mkdir()
    return path


def old_library(profile):
    root = profile / "studio-workspace"
    shutil.copytree(LEGACY, root / SEEDS)
    shutil.copytree(LEGACY, root / SAMPLES)
    (root / ".studio-version").write_text("old")
    (profile / studio.INSTALL_RECEIPT).write_text("{}")
    order = ["sam_test/" + name for name in [LUIGI, *KEPT, BATTLEFIELD]]
    manifest = {"schema": "melee.stage_pack/v1", "name": "My stages", "package_options": {"ucf": False},
                "stage_order": order, "selected_stage_slugs": order, "launch_stage_slug": order[0]}
    (root / SAMPLES / ".stage-pack").write_text(json.dumps(manifest))
    return root


def test_fresh_library_and_asset_reinstall(profile):
    root = studio.workspace(profile)
    studio.seed_curated(root)
    folder = root / SAMPLES
    assert sorted(path.stem for path in folder.glob("*.json")) == KEPT
    stages = ["sam_test/" + name for name in KEPT]
    assert json.loads((root / "tools/curated_pack.json").read_bytes())["stages"] == stages
    pack = json.loads((folder / ".stage-pack").read_bytes())
    assert pack["stage_order"] == pack["selected_stage_slugs"] == stages
    assert pack["launch_stage_slug"] == stages[0]
    assert (root / LIBRARY / "neutral_templates/battlefield.json").is_file()
    moved = folder.with_name("My stages")
    folder.rename(moved)
    (moved / "09_levels.json").unlink()
    template = root / LIBRARY / "imported_terminal/template.json"
    template.unlink()
    studio.seed_curated(root)
    assert template.is_file() and not folder.exists()
    assert not (moved / "09_levels.json").exists()


def test_upgrade_archives_only_exact_originals_and_retains_folder_settings(profile):
    root = old_library(profile)
    folder = root / SAMPLES
    active = profile / "active-pack.txt"
    active.write_bytes(b"packs/current\n")
    artwork = root / "stage-editor/thumbnails/sam_test__05_luigi_s_story.png"
    artwork.parent.mkdir()
    artwork.write_bytes(b"pinned creator input")
    old_backup = profile / "retired-starter-stages-previous"
    old_backup.mkdir()
    (old_backup / (LUIGI + ".json")).write_bytes(b"previous backup")
    previous = {}
    for name, newline in ((LUIGI, b"\r\n"), (BATTLEFIELD, b"\n")):
        path = folder / (name + ".json")
        previous[name] = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline)
        path.write_bytes(previous[name])
        (root / SEEDS / path.name).write_bytes(previous[name])
    pack = json.loads((folder / ".stage-pack").read_bytes())
    pack["stage_order"].reverse()
    pack["selected_stage_slugs"] = ["sam_test/" + name for name in (LUIGI, KEPT[2], KEPT[1])]
    (folder / ".stage-pack").write_text(json.dumps(pack))
    studio.workspace(profile)
    studio.seed_curated(root)
    assert active.read_bytes() == b"packs/current\n"
    assert artwork.read_bytes() == b"pinned creator input"
    assert sorted(path.stem for path in folder.glob("*.json")) == KEPT
    assert sorted(path.stem for path in (root / SEEDS).glob("*.json")) == KEPT
    pack["stage_order"] = ["sam_test/" + name for name in reversed(KEPT)]
    pack["selected_stage_slugs"].pop(0)
    pack["launch_stage_slug"] = pack["selected_stage_slugs"][0]
    assert json.loads((folder / ".stage-pack").read_bytes()) == pack
    backup, = set(profile.glob("retired-starter-stages-*")) - {old_backup}
    assert (old_backup / (LUIGI + ".json")).read_bytes() == b"previous backup"
    for name, contents in previous.items():
        assert (backup / (name + ".json")).read_bytes() == contents
    # Re-imported stages with a former sample's ID belong to the player.
    shutil.copyfile(backup / (LUIGI + ".json"), folder / (LUIGI + ".json"))
    (root / ".studio-version").unlink()
    studio.workspace(profile)
    assert (folder / (LUIGI + ".json")).read_bytes() == previous[LUIGI]


@pytest.mark.parametrize("reason", ["edited", "selection", "icon", "pending", "link", "invalid selection"])
def test_existing_work_is_never_retired(profile, reason):
    root = old_library(profile)
    path = root / SAMPLES / (LUIGI + ".json")
    selection = root / LIBRARY / "iso_selection_friday/.stage-pack"
    if reason == "edited":
        path.write_bytes(path.read_bytes() + b"\n")
    elif reason == "selection":
        selection.parent.mkdir()
        selection.write_text(json.dumps({"selected_stage_slugs": ["sam_test/" + LUIGI]}))
    elif reason == "icon":
        icon = root / "stage-editor/stage-icons/sam_test__05_luigi_s_story.png"
        icon.parent.mkdir()
        icon.touch()
    elif reason == "pending":
        pending = profile / ".stage-test-123/editor.json"
        pending.parent.mkdir()
        pending.write_text(json.dumps({"slug": "sam_test/" + LUIGI}))
    elif reason == "link":
        target = path.rename(profile / "saved.json")
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("Creating symlinks is unavailable")
    else:
        selection.parent.mkdir()
        selection.write_text("{")
    contents = path.read_bytes()
    saved = selection.read_bytes() if selection.exists() else None
    studio.workspace(profile)
    studio.seed_curated(root)
    assert path.read_bytes() == contents
    if saved is not None:
        assert selection.read_bytes() == saved
    assert not (root / SEEDS / path.name).exists()
    assert "sam_test/" + LUIGI in json.loads((root / SAMPLES / ".stage-pack").read_bytes())["stage_order"]


def test_previous_install_with_all_starters_deleted_remains_empty(profile):
    root = old_library(profile)
    shutil.rmtree(root / SAMPLES)
    studio.workspace(profile)
    studio.seed_curated(root)
    assert not (root / SAMPLES).exists()


def test_library_and_verifier_can_upgrade_at_the_same_time(profile):
    root = old_library(profile)
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(studio.workspace, [profile, profile])) == [root, root]
    backup, = profile.glob("retired-starter-stages-*")
    assert sorted(file.stem for file in backup.iterdir()) == [LUIGI, BATTLEFIELD]
    pack = json.loads((root / SAMPLES / ".stage-pack").read_bytes())
    assert pack["stage_order"] == pack["selected_stage_slugs"] == ["sam_test/" + name for name in KEPT]
