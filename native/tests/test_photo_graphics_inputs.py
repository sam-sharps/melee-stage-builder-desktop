"""Exercise the native selector's isolated thumbnail inputs, including offline use."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("graphics_input", ["retail-iso.txt", "retail-graphics-v1.bin"])
def test_installed_release_renders_battlefield(tmp_path, monkeypatch, graphics_input):
    player = os.environ.get("STAGE_BUILDER_TEST_PLAYER")
    profile_path = os.environ.get("STAGE_BUILDER_TEST_PROFILE")
    if not player and not profile_path:
        pytest.skip("Set STAGE_BUILDER_TEST_PLAYER and STAGE_BUILDER_TEST_PROFILE to test a packaged game")
    assert player and profile_path, "Supply both the installed executable and a complete player profile"
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "stage-editor"))
    import native_playtest

    profile = Path(profile_path)
    pack = profile / (profile / "active-pack.txt").read_text().strip()
    templates = json.loads((pack / "catalog.json").read_bytes())["templates"]
    index = next(i for i, item in enumerate(templates)
                 if json.loads((pack / "library" / (item["package_sha1"] + ".json")).read_bytes())["name"] == "Battlefield")
    isolated = tmp_path / "profile"
    isolated.mkdir()
    shutil.copyfile(profile / graphics_input, isolated / graphics_input)
    monkeypatch.delenv("MELEE_STAGE_BUILDER_ISO", raising=False)
    output = tmp_path / "Battlefield.bmp"
    native_playtest.capture_stage_photo(Path(player), pack, index, output, tmp_path / "gpu", isolated)
    native_playtest.validate_rendered_photo(output)


def test_studio_photo_uses_the_players_graphics_in_an_isolated_worker(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "stage-editor"))
    import native_playtest
    from PIL import Image

    pack, profile = tmp_path / "pack", tmp_path / "profile"
    pack.mkdir()
    profile.mkdir()
    (pack / "catalog.json").write_text('{"templates":[{"stage_id":"0x1234"}]}')
    (profile / "retail-graphics-v1.bin").write_bytes(bytes(160168))
    (profile / "retail-iso.txt").write_text("local.iso")
    (profile / "stage-builder-local.bin").write_bytes(b"private save")
    monkeypatch.setenv("MELEE_NET_MODE", "join")

    def render(command, *, env, **kwargs):
        scratch = Path(env["MELEE_USER_DIR"])
        assert scratch != profile
        assert (scratch / "retail-graphics-v1.bin").read_bytes() == bytes(160168)
        assert (scratch / "retail-iso.txt").read_text() == "local.iso"
        assert not (scratch / "stage-builder-local.bin").exists()
        assert "MELEE_NET_MODE" not in env and env["MELEE_GC_ADAPTER"] == "0"
        picture = Image.new("RGB", (256, 224))
        picture.putpixel((10, 10), (255, 255, 255))
        picture.save(env["MELEE_STAGE_PHOTO_OUTPUT"])

    monkeypatch.setattr(native_playtest.subprocess, "run", render)
    image = tmp_path / "photos" / "auto.bmp"
    native_playtest.capture_stage_photo(tmp_path / "melee", pack, 0, image, tmp_path / "cache", profile)
    assert list(image.parent.iterdir()) == [image]


@pytest.fixture(scope="module")
def seed_scratch(tmp_path_factory):
    compiler = shutil.which("c++") or shutil.which("g++")
    if not compiler:
        pytest.skip("A C++20 compiler is required for the native photo worker")
    directory = tmp_path_factory.mktemp("photo-inputs")
    source = directory / "photo_inputs.cpp"
    source.write_text(
        '#include "stage_photo_graphics.hpp"\n'
        'int main(int argc, char** argv) {\n'
        '    return stage_photo::copy_graphics_inputs(argv[1], argv[2], argc > 3 ? argv[3] : nullptr) ? 0 : 1;\n'
        '}\n'
    )
    binary = directory / "photo_inputs.exe"
    pc = Path(__file__).resolve().parents[2] / "engine-src/overlay/src/pc"
    subprocess.run([compiler, "-std=c++20", "-I", str(pc), str(source), "-o", str(binary)], check=True)
    return binary


def test_worker_copies_only_local_graphics_inputs(seed_scratch, tmp_path):
    profile, scratch = tmp_path / "player", tmp_path / "render"
    profile.mkdir()
    scratch.mkdir()
    cache, locator = "retail-graphics-v1.bin", "retail-iso.txt"
    (profile / cache).write_bytes(bytes(160168))
    (profile / "stage-builder-local.bin").write_bytes(b"private local edits")
    (profile / "peers.txt").write_bytes(b"private peer configuration")
    subprocess.run([seed_scratch, profile, scratch], check=True)
    assert {p.name for p in scratch.iterdir()} == {cache}
    assert (scratch / cache).read_bytes() == (profile / cache).read_bytes()
    (scratch / cache).unlink()

    (profile / cache).write_bytes(b"incomplete cache")
    assert subprocess.run([seed_scratch, profile, scratch]).returncode == 1
    assert not list(scratch.iterdir())
    subprocess.run([seed_scratch, profile, scratch, "original disc.iso"], check=True)
    assert (scratch / locator).read_text() == "original disc.iso\n"
    assert not (profile / locator).exists()
    (scratch / locator).unlink()

    (profile / locator).write_bytes(b"player-selected disc.iso\r\n")
    subprocess.run([seed_scratch, profile, scratch, "other disc.iso"], check=True)
    assert (scratch / locator).read_bytes() == (profile / locator).read_bytes()
    assert {p.name for p in scratch.iterdir()} == {locator}
