"""A solo test runs on the installed disc without changing the active pack or any saves."""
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
    for name in ("game.iso", "stage-builder.nmsb"):
        (pack / name).write_bytes(name.encode())
    return native_playtest, profile, pack


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("embedded", [False, True])
def test_solo_preview_runs_on_installed_disc(stage_preview, monkeypatch, tmp_path, embedded, edited):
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
    built = tmp_path / "built"
    (built / "files").mkdir(parents=True)
    (built / "stage-builder.nmsb").write_bytes(b"edited tables")
    (built / "files/GrCp00.dat").write_bytes(b"edited visuals")
    monkeypatch.setattr(preview, "stage_files", lambda *args: built)
    monkeypatch.setattr(preview.NativePlaytest, "matching_stage", staticmethod(
        lambda folder, source: None if edited and folder == pack else {"index": 0, "stage": {"id_hash": 123}}))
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
            scratch, slug = requests.pop()
            assert slug == "sample" and scratch.parent == profile
            assert (scratch / "test.bin").read_bytes().startswith(b"GRTL")
            assert (scratch / "user").is_dir()
            assert (scratch / "stage").exists() == edited
            if edited:
                assert (scratch / "stage/stage-builder.nmsb").read_bytes() == b"edited tables"
                assert (scratch / "stage/files/GrCp00.dat").read_bytes() == b"edited visuals"
                # Returning to a stage that is in the pack uses the disc as it is.
                monkeypatch.setattr(preview.NativePlaytest, "matching_stage", staticmethod(
                    lambda folder, source: {"index": 0, "stage": {"id_hash": 123}}))
                test.start(server, {"stages": ["sample"]}, profile)
                assert not (scratch / "stage").exists()
            assert (pack / "game.iso").stat().st_ctime_ns == original_ctime
            assert not launched
            assert (profile / "active-pack.txt").read_text().strip() == "packs/abc123"
            return
        test.start(server, {"stages": ["sample"]}, profile)
        env = launched["env"]
        assert not {"MELEE_NET", "MELEE_NET_MODE", "MELEE_STAGE_PHOTO_OUTPUT"} & env.keys()
        assert env["MELEE_STAGE_BUILDER_WORKSPACE"] == str(server.ROOT)
        assert Path(env["MELEE_USER_DIR"]).parent.parent == profile
        assert Path(launched["args"][-1]) == pack / "game.iso"
        assert Path(env["MELEE_STAGE_BUILDER_DATA"]).parent == (built if edited else pack)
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
            "packs/abc123", "a" * 64, "current", "test"]
    finally:
        release.set()
        player.close()
