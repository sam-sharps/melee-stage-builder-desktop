"""A solo test must pass the normal player gate without changing the active pack or any saves."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def stage_preview(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "stage-editor"))
    import native_playtest

    profile = tmp_path / "player"
    pack = profile / "packs" / "abc123"
    pack.mkdir(parents=True)
    (profile / "active-pack.txt").write_text("packs/abc123\n")
    for name in ("launcher.cfg", "retail-iso.txt", "installed-assets.json", "asset-download-report.json",
                 "Stage Builder Assets.msbpack", "MemoryCardA.raw"):
        (profile / name).write_text(name)
    (profile / "retail-graphics-v1.bin").write_bytes(bytes(160168))
    for name in ("game.iso", "stage-builder.nmsb"):
        (pack / name).write_bytes(name.encode())
    (pack / "pack.json").write_text(json.dumps({"files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                                          for p in pack.iterdir()}}))
    return native_playtest, profile, pack


def test_windows_reader_of_previous_disc_does_not_block_next_revision(stage_preview, tmp_path, monkeypatch):
    preview, profile, pack = stage_preview
    scratch = tmp_path / "scratch"
    previous = preview.prepare_preview_profile(profile, pack, scratch)
    receipt = json.loads((pack / "pack.json").read_bytes())
    edited = b"second Battlefield revision"
    (pack / "stage-builder.nmsb").write_bytes(edited)
    receipt["files"]["stage-builder.nmsb"] = hashlib.sha256(edited).hexdigest()
    (pack / "pack.json").write_text(json.dumps(receipt))

    def sharing_violation(path):
        assert path == previous
        error = PermissionError("the previous game.iso is still open")
        error.winerror = 32
        raise error

    with (previous / "game.iso").open("rb"), monkeypatch.context() as patch:
        if os.name != "nt":  # Windows' open file produces the real sharing violation.
            patch.setattr(preview.shutil, "rmtree", sharing_violation)
        current = preview.prepare_preview_profile(profile, pack, scratch)
        assert previous.is_dir() and current != previous
        assert (scratch / "active-pack.txt").read_text().strip() == f"packs/{current.name}"
        assert json.loads((current / "pack.json").read_bytes()) == receipt
        assert (current / "stage-builder.nmsb").read_bytes() == edited
    assert preview.prepare_preview_profile(profile, pack, scratch) == current
    assert not previous.exists()


@pytest.mark.parametrize("can_link", [True, False])
def test_preview_isolates_writes_and_preserves_required_inputs(stage_preview, tmp_path, monkeypatch, can_link):
    preview, profile, pack = stage_preview
    if not can_link:
        def no_links(*args):
            raise OSError("This filesystem does not support hard links")
        monkeypatch.setattr(os, "link", no_links)
    scratch = tmp_path / "scratch"
    active = preview.prepare_preview_profile(profile, pack, scratch)
    assert (scratch / (scratch / "active-pack.txt").read_text().strip()) == active
    assert active.name == hashlib.sha256((pack / "pack.json").read_bytes()).hexdigest()
    assert (active / "game.iso").read_bytes() == (pack / "game.iso").read_bytes()
    assert (scratch / "Stage Builder Assets.msbpack").read_bytes() == (profile / "Stage Builder Assets.msbpack").read_bytes()
    assert (scratch / "retail-graphics-v1.bin").read_bytes() == (profile / "retail-graphics-v1.bin").read_bytes()
    assert not (scratch / "MemoryCardA.raw").exists()
    for name in ("launcher.cfg", "retail-iso.txt", "installed-assets.json", "asset-download-report.json"):
        (scratch / name).write_text("test child")
        assert (profile / name).read_text() == name
    assert (profile / "active-pack.txt").read_text() == "packs/abc123\n"
    assert preview.prepare_preview_profile(profile, pack, scratch) == active
    (pack / "stage-builder.nmsb").unlink()
    with pytest.raises(ValueError, match="stage-builder.nmsb"):
        preview.prepare_preview_profile(profile, pack, scratch)
    (profile / "Stage Builder Assets.msbpack").unlink()
    with pytest.raises(ValueError, match="complete asset pack"):
        preview.prepare_preview_profile(profile, pack, scratch)


@pytest.mark.parametrize("embedded", [False, True])
def test_solo_preview_uses_isolated_selection(stage_preview, monkeypatch, tmp_path, embedded):
    preview, profile, pack = stage_preview
    import native_stage_photos
    stage = tmp_path / 'sample.json'
    stage.write_text('{}')
    server = SimpleNamespace(ROOT=tmp_path, stage_json_path_from_slug=lambda slug: stage,
                             is_stage_library_file=lambda path: path == stage)
    game = tmp_path / 'melee'
    game.touch()
    monkeypatch.setenv("MELEE_STAGE_BUILDER_GAME", str(game))
    monkeypatch.setenv("MELEE_NET_MODE", "host")
    monkeypatch.setenv("MELEE_NET", "127.0.0.1:4000")
    monkeypatch.setenv("MELEE_STAGE_PHOTO_OUTPUT", "unexpected")
    monkeypatch.setattr(native_stage_photos, "install_uploaded_artwork", lambda *args: None)
    monkeypatch.setattr(preview.NativePlaytest, "matching_stage", staticmethod(
        lambda pack, source: {"index": 0, "stage": {"id_hash": 123}}))
    launched = {}
    def start(args, **kwargs):
        launched.update(kwargs, args=args)
        return SimpleNamespace(poll=lambda: 0)
    monkeypatch.setattr(preview.subprocess, "Popen", start)
    test = preview.NativePlaytest()
    try:
        if embedded:
            requests = []
            original_ctime = (pack / "game.iso").stat().st_ctime_ns
            test.prepare_handoff = lambda view: lambda *args: requests.append(args)
            test.start(server, {"stages": ["sample"]}, profile)
            scratch, slug, selection_profile = requests.pop()
            assert slug == "sample" and scratch.parent == profile
            assert (scratch / "test.bin").read_bytes().startswith(b"GRTL")
            assert selection_profile == profile and (scratch / "user").is_dir()
            assert not (scratch / "user/active-pack.txt").exists()
            assert (pack / "game.iso").stat().st_ctime_ns == original_ctime
            assert not launched
            assert (profile / "active-pack.txt").read_text().strip() == "packs/abc123"
            return
        test.start(server, {"stages": ["sample"]}, profile)
        env = launched["env"]
        assert not {"MELEE_NET", "MELEE_NET_MODE", "MELEE_STAGE_PHOTO_OUTPUT"} & env.keys()
        assert env["MELEE_STAGE_BUILDER_WORKSPACE"] == str(server.ROOT)
        scratch = Path(env["MELEE_USER_DIR"])
        selected = scratch / (scratch / "active-pack.txt").read_text().strip()
        assert selected / "game.iso" == Path(launched["args"][-1])
        assert (profile / "active-pack.txt").read_text().strip() == "packs/abc123"
    finally:
        test.close()


def test_closing_and_reopening_studio_cancels_an_in_flight_test(stage_preview, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    import native_stage_photos
    from native.stage_builder import studio

    preview, profile, pack = stage_preview
    parent = 2345
    old_view, new_view = "123", "456"
    old_inbox = profile / f"studio-view-{parent}-{old_view}"
    new_inbox = profile / f"studio-view-{parent}-{new_view}"
    old_inbox.mkdir()
    stage = tmp_path / "stage.json"
    stage.write_text("{}")
    server = SimpleNamespace(stage_json_path_from_slug=lambda slug: stage, is_stage_library_file=lambda path: True)
    game = tmp_path / "melee"
    game.touch()
    monkeypatch.setenv("MELEE_STAGE_BUILDER_GAME", str(game))
    monkeypatch.setattr(preview.NativePlaytest, "matching_stage", staticmethod(
        lambda *args: {"index": 0, "stage": {"id_hash": 123}}))
    monkeypatch.setattr(studio, "validate_install", lambda *args: ("packs/abc123", "a" * 64))
    preparing, release = Event(), Event()

    def finish_artwork(*args):
        preparing.set()
        assert release.wait(3)

    monkeypatch.setattr(native_stage_photos, "install_uploaded_artwork", finish_artwork)
    player = preview.NativePlaytest()
    player.prepare_handoff = lambda view: studio.embedded_preview_handoff(tmp_path, profile, parent, view, lambda: True)
    try:
        with ThreadPoolExecutor(max_workers=1) as worker:
            old = worker.submit(player.start, server, {"stages": ["old"], "desktop_view": old_view}, profile)
            assert preparing.wait(3)
            old_inbox.rmdir()
            new_inbox.mkdir()
            release.set()
            with pytest.raises(ValueError, match="stage library was closed"):
                old.result(timeout=3)
        assert not (new_inbox / "launch.txt").exists()
        assert not old_inbox.exists()
        # A request that reaches the job queue after its window closes is
        # rejected before touching the shared scratch configuration.
        preparing.clear()
        with pytest.raises(ValueError, match="stage library was closed"):
            player.start(server, {"stages": ["late"], "desktop_view": old_view}, profile)
        assert not preparing.is_set()
        player.start(server, {"stages": ["current"], "desktop_view": new_view}, profile)
        assert (new_inbox / "launch.txt").read_text().splitlines()[1:] == [
            "packs/abc123", "a" * 64, "current", "installed"]
    finally:
        release.set()
        player.close()
