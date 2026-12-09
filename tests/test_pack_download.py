"""Regression tests for staged upstream acquisition and exact-profile installation."""
import hashlib
import io
import json
from pathlib import Path
import sys
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import download_pack as download
import pack_inputs


class Response(io.BytesIO):
    headers = {}


def asset(name, data):
    return {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def original(data):
    return {"id": "item", "size": len(data), "hashes": {"sha256": hashlib.sha256(data).hexdigest()},
            "vault_path": "sources/demo/item.dat", "acquisition": {"mode": "manual", "urls": ["https://assets.textures.gg/file.dat"]}}


def test_windows_certificate_fallback_uses_system_https_and_pinned_size(tmp_path, monkeypatch):
    import ssl
    import urllib.error

    curl = tmp_path / "System32/curl.exe"
    curl.parent.mkdir()
    curl.touch()
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "win32")
    def rejected(_):
        raise urllib.error.URLError(ssl.SSLCertVerificationError("CA encoding"))
    monkeypatch.setattr(pack_inputs, "open_url", rejected)
    url = "https://web.archive.org/pinned"
    output = tmp_path / "retrieved"
    def run(command, **options):
        assert command[0] == str(curl) and command[-1] == url
        assert command[command.index("--proto") + 1] == command[command.index("--proto-redir") + 1] == "=https"
        assert command[command.index("--max-filesize") + 1] == "3"
        assert "--insecure" not in command and options["capture_output"]
        output.write_bytes(b"123")
        return pack_inputs.subprocess.CompletedProcess(command, 0, b"200")
    monkeypatch.setattr(pack_inputs.subprocess, "run", run)
    pack_inputs.fetch_one("direct", url, output, {"size": 3}, {})
    assert output.read_bytes() == b"123"

    monkeypatch.setattr(pack_inputs.subprocess, "run", lambda cmd, **kw:
                        pack_inputs.subprocess.CompletedProcess(cmd, 22, b"503"))
    with pytest.raises(urllib.error.HTTPError, match="503: Service Unavailable"):
        pack_inputs.fetch_one("direct", url, output, {"size": 3}, {})


def test_retries_transient_failures_then_verifies_once(tmp_path, monkeypatch):
    from urllib.error import HTTPError, URLError
    item = original(b"1234")
    calls, delays, labels = [], [], []
    def open_source(url):
        calls.append(url)
        if len(calls) == 1:
            raise URLError(ConnectionResetError("interrupted"))
        if len(calls) == 2:
            raise HTTPError(url, 503, "Unavailable", {"Retry-After": "3"}, None)
        return Response(b"1234")
    monkeypatch.setattr(pack_inputs, "open_url", open_source)
    monkeypatch.setattr(pack_inputs.time, "sleep", delays.append)
    path, origin = pack_inputs.acquire("demo", item, tmp_path, {}, {}, False,
                                       on_retry=lambda n, maximum: labels.append((n, maximum)))
    assert origin == "downloaded" and path.read_bytes() == b"1234"
    assert delays == [1, 3] and labels == [(1, 2), (2, 2)]
    assert pack_inputs.acquire("demo", item, tmp_path, {}, {}, False) == (path, "cached")
    assert len(calls) == 3


@pytest.mark.parametrize("status,header,expected_calls", [(503, {}, 3), (404, {}, 1),
                                                        (429, {"Retry-After": "300"}, 1)])
def test_retry_limits_and_permanent_failures(tmp_path, monkeypatch, status, header, expected_calls):
    from urllib.error import HTTPError
    calls = []
    def unavailable(url):
        calls.append(url)
        raise HTTPError(url, status, "Source unavailable", header, None)
    monkeypatch.setattr(pack_inputs, "open_url", unavailable)
    monkeypatch.setattr(pack_inputs.time, "sleep", lambda _: None)
    item = original(b"1234")
    with pytest.raises(ValueError, match=f"HTTP Error {status}"):
        pack_inputs.acquire("demo", item, tmp_path, {}, {}, False)
    assert len(calls) == expected_calls
    assert not (tmp_path / item["vault_path"]).exists()


def test_rengoku_uses_official_file_host_when_mod_permalink_times_out(tmp_path, monkeypatch):
    from urllib.error import URLError

    item = original(b"zip fixture")
    item["id"] = "archive"
    urls = []

    def open_source(url):
        urls.append(url)
        if url == "https://gamebanana.com/dl/1816178":
            raise URLError(TimeoutError("timed out"))
        assert url == "https://files.gamebanana.com/mods/rengoku_marth.zip"
        return Response(b"zip fixture")

    monkeypatch.setattr(pack_inputs, "open_url", open_source)
    monkeypatch.setattr(pack_inputs.time, "sleep", lambda _: None)
    path, origin = pack_inputs.acquire("marth_rengoku", item, tmp_path, {}, download.load_overrides(), False)
    assert origin == "downloaded" and path.read_bytes() == b"zip fixture"
    assert len(urls) == 4 and urls[0] != urls[-1]


def test_mismatch_and_retry(monkeypatch, tmp_path):
    expected = b"1234"
    item = original(expected)
    monkeypatch.setattr(pack_inputs, "open_url", lambda u: Response(b"abcd"))
    with pytest.raises(ValueError, match="differ"):
        pack_inputs.acquire("demo", item, tmp_path, {}, {}, False)
    target = tmp_path / item["vault_path"]
    assert not target.exists()
    assert not list(target.parent.iterdir())
    monkeypatch.setattr(pack_inputs, "open_url", lambda u: Response(expected))
    assert pack_inputs.acquire("demo", item, tmp_path, {}, {}, False) == (target, "downloaded")
    assert pack_inputs.acquire("demo", item, tmp_path, {}, {}, True) == (target, "cached")
    target.write_bytes(b"bad")
    with pytest.raises(ValueError, match="preserved"):
        pack_inputs.acquire("demo", item, tmp_path, {}, {}, False)
    assert target.read_bytes() == b"bad"


def test_generated_and_retail_remain_local(tmp_path):
    item = original(b"1234")
    for mode in ["user_supplied", "preserved_project_art"]:
        item["acquisition"]["mode"] = mode
        assert pack_inputs.candidates(item, {"mode": "direct", "urls": ["https://example.org/demo.zip"]}) == []
    assert not pack_inputs.candidates(item, {})
    with pytest.raises(ValueError):
        pack_inputs.acquire("demo", item, tmp_path, {}, {}, True)


def test_authenticated_donor_inputs_and_duplicate_outputs(tmp_path):
    data = b"models"
    rows = [asset("assets/a.dat", data), asset("assets/b.dat", data)]
    out = download.Outputs(tmp_path, rows)
    out.emit(b"wrong!", "ignored")
    assert len(out.pending) == 2
    arc = tmp_path / "demo.zip"
    with zipfile.ZipFile(arc, "w") as z:
        z.writestr("../../unexpected.dat", data)
    out.archive(arc, "demo")
    assert not out.pending
    assert not (tmp_path.parent / "unexpected.dat").exists()
    assert all((tmp_path/r["path"]).read_bytes() == data for r in rows)
    again = download.Outputs(tmp_path, rows)
    assert not again.pending
    (tmp_path / rows[0]["path"]).write_bytes(b"other")
    with pytest.raises(ValueError, match="differs"):
        download.Outputs(tmp_path, rows)


def test_symlinks_and_unrelated_reports(tmp_path):
    dest = tmp_path / "output"
    dest.mkdir()
    (dest / "stage-editor").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic links"):
        download.Outputs(dest, [asset("stage-editor/a.dat", b"a")])
    file = tmp_path / "something.json"
    file.write_text("{}")
    assert not download.is_previous_report(file)
    file.write_text(json.dumps({"schema":"melee.pack-build/v1"}))
    assert download.is_previous_report(file)


def test_pin_and_export_roundtrip(tmp_path):
    project = download.ROOT
    catalog = project / "asset-catalog"
    assert download.main(["--catalog", str(catalog), "--export-catalog", str(tmp_path)]) == 0
    profile, sources, recipes = download.read_catalog(tmp_path)
    assert len(sources) == len(recipes) == 18
    assert len(profile["files"]) == 967
    (tmp_path / "catalog/melee_ntsc_1_02.json").write_text("{}")
    with pytest.raises(ValueError, match="differ"):
        download.read_catalog(tmp_path)


def test_original_page_can_be_supplied_under_another_name(tmp_path):
    folder = "stage-editor/external-stages/mango_2010/evidence/"
    row = asset(folder + "music/battle-with-red--artist-page.html", b"retained HTML")
    item = pack_inputs.auxiliary_original(row)
    assert pack_inputs.candidates(item, {}) == []
    elsewhere = tmp_path / "retained-index"
    elsewhere.write_bytes(b"retained HTML")
    cache = tmp_path / "cache"
    with pytest.raises(ValueError, match="original archived page"):
        pack_inputs.acquire("mango", item, cache, {}, {}, False)
    assert pack_inputs.acquire("mango", item, cache, {item["size"]: [elsewhere]}, {}, True) == (elsewhere, "supplied")


def test_packager_includes_only_the_two_pinned_historical_pages(tmp_path, monkeypatch):
    from native.stage_builder import package_studio
    from tools import assets

    source = tmp_path / "evidence"
    rows = []
    for name in pack_inputs.LOCAL_MANGO_PAGES:
        path = source / name
        path.parent.mkdir(parents=True)
        data = name.encode()
        path.write_bytes(data)
        rows.append(asset(pack_inputs.MANGO_EVIDENCE_DIR + name, data))
    (source / "unrelated.iso").write_bytes(b"never include this")
    monkeypatch.setattr(assets, "load_profile", lambda *args: {"files": rows})
    output = tmp_path / "pack-inputs"
    package_studio.bundle_pack_inputs(output, None, None, source)
    assert {path.name for path in output.iterdir()} == {"battle-with-red--artist-page.html", "original-release-2010.html"}
    for row in rows:
        item = pack_inputs.auxiliary_original(row)
        winner, origin = pack_inputs.acquire("mango_2010", item, tmp_path / "cache",
                                            download.files_by_size([output], {row["size"]}), {}, True)
        assert origin == "supplied" and assets.matches(winner, row)
    (source / pack_inputs.LOCAL_MANGO_PAGES[0]).write_bytes(b"different snapshot")
    with pytest.raises(ValueError, match="differs"):
        package_studio.bundle_pack_inputs(tmp_path / "changed", None, None, source)


def test_play_ready_requires_the_full_gameplay_profile():
    rows = range(967)
    document = "stage-editor/external-stages/mango_2010/evidence/music/battle-with-red--artist-page.html"
    assert download.playable_ready(rows, rows, [])
    assert not download.playable_ready(rows, rows, [document])
    assert not download.playable_ready(rows, rows, ["stage-editor/character-skins/MnSkins.dat"])
    assert not download.playable_ready(rows, rows[:2], [])


def test_pinned_tools_are_scoped_and_offline(monkeypatch, tmp_path):
    import os
    import pack_tools
    calls = []
    def prepare(directory, groups, offline):
        calls.append((directory, groups, offline))
        return {"ffmpeg": str(directory / "ffmpeg")}, {}
    monkeypatch.setattr(pack_tools, "prepare", prepare)
    monkeypatch.setenv("MELEE_FFMPEG", "previous-ffmpeg")
    def enter():
        sid = "mango_2010"
        return download.player_tool_environment(tmp_path, {sid}, {sid: {"id": sid}}, {sid: {"steps": []}}, True)
    with enter():
        assert os.environ["MELEE_FFMPEG"] == str(tmp_path / "ffmpeg")
        assert calls == [(tmp_path.resolve(), ["audio"], True)]
    assert os.environ["MELEE_FFMPEG"] == "previous-ffmpeg"
    monkeypatch.setattr(pack_tools, "prepare", lambda *a, **k: ({}, {"ffmpeg": "needs an initial download"}))
    with pytest.raises(ValueError, match="ffmpeg: needs an initial download"), enter():
        pass


def test_wait_for_windows_status_reader_before_opening_iso_picker(tmp_path, monkeypatch):
    from native.stage_builder import studio
    import pack_progress

    status = tmp_path / "studio-action-1.txt"
    status.write_text("Checking your Melee ISO\nworking\n0\n0\n\n\n", encoding="utf-8")
    replace = pack_progress.os.replace
    failures = [5, 32, 33]
    waits = []
    def replace_with_reader(source, destination):
        if failures:
            error = PermissionError("reader still has file open")
            error.winerror = failures.pop(0)
            raise error
        replace(source, destination)
    monkeypatch.setattr(pack_progress.os, "replace", replace_with_reader)
    monkeypatch.setattr(pack_progress, "sleep", waits.append)
    studio.finish_status(status, "Choose your ISO", 2)
    assert status.read_text().splitlines()[:2] == ["Choose your ISO", "choose_iso"]
    assert len(waits) == 3
    assert list(tmp_path.iterdir()) == [status]


def test_permanent_status_error_keeps_previous_snapshot_and_cleans_temp(tmp_path, monkeypatch):
    import pack_progress

    status = tmp_path / "status.txt"
    status.write_text("previous", encoding="utf-8")
    def fail(*args):
        raise PermissionError("permanent denial")
    monkeypatch.setattr(pack_progress.os, "replace", fail)
    monkeypatch.setattr(pack_progress, "sleep", lambda *_: pytest.fail("unexpected retry"))
    with pytest.raises(PermissionError):
        pack_progress.atomic_text(status, "next")
    assert status.read_text() == "previous"
    assert list(tmp_path.iterdir()) == [status]


def test_transfer_snapshot_names_active_file_tracks_bytes_and_retry_reuses_verified_cache(tmp_path, monkeypatch):
    from itertools import count
    import pack_progress

    payload = b"textures"
    item = original(payload)
    path = tmp_path / "status.txt"
    progress = pack_progress.Progress(path)
    progress.update("Checking source files", "Test skin", 0, 1, "files")
    monkeypatch.setattr(pack_progress, "monotonic", lambda: next(ticks))
    ticks = count(100)
    observed = []

    class Stream(Response):
        def read(self, size):
            observed.append(path.read_text(encoding="utf-8").splitlines())
            return super().read(min(4, size))

    monkeypatch.setattr(pack_inputs, "open_url", lambda _: Stream(payload))
    def notify(received, size):
        progress.transfer("Test skin · item.dat", received, size)
    cached, origin = pack_inputs.acquire("demo", item, tmp_path / "cache", {}, {}, False, notify)
    progress.finish_transfer("Test skin · item.dat")
    assert origin == "downloaded" and cached.read_bytes() == payload
    assert [r[2:5] for r in observed] == [["0", "8", "bytes"], ["4", "8", "bytes"], ["8", "8", "bytes"]]
    assert all(r[:2] == ["Downloading", "working"] and r[5] == "Test skin · item.dat" for r in observed)
    assert path.read_text(encoding="utf-8").splitlines()[0] == "Checking source files"
    monkeypatch.setattr(pack_inputs, "open_url", lambda _: pytest.fail("verified input downloaded twice"))
    assert pack_inputs.acquire("demo", item, tmp_path / "cache", {}, {}, False, notify) == (cached, "cached")


def test_parallel_progress_preserves_a_readable_file_and_resets_after_retry(tmp_path):
    from pack_progress import Progress

    path = tmp_path / "status.txt"
    progress = Progress(path)
    progress.update("Checking sources", "", 0, 2, "files")
    progress.transfer("One.zip", 1, 10)
    progress.transfer("Two.zip", 9, 25)
    assert path.read_text(encoding="utf-8").splitlines()[5] == "One.zip"
    progress.issue("Download failed: Missing.dat — connection reset")
    progress.finish_transfer("One.zip")
    assert path.read_text(encoding="utf-8").splitlines()[2:] == ["9", "25", "bytes", "Two.zip", "Download failed: Missing.dat — connection reset"]
    Progress(path).update("Checking your ISO")
    assert "Missing.dat" not in path.read_text()


def test_separate_disc_is_verified_in_place_without_reading_an_old_copy(tmp_path):
    sha = hashlib.sha256(b"external-verified-ISO").hexdigest()
    row = {"path": "iso/retail.iso", "size": 0, "sha256": sha}
    stale = tmp_path / row["path"]
    stale.parent.mkdir()
    stale.write_bytes(b"abandoned-previous-copy")
    outputs = download.Outputs(tmp_path, [row], separate_disc=sha)
    assert outputs.receipts == {row["path"]: "verified separate retail ISO"}
    assert not outputs.pending
    assert stale.read_bytes() == b"abandoned-previous-copy"
    with pytest.raises(ValueError, match="disagree"):
        download.Outputs(tmp_path, [row], separate_disc="not-the-retail-hash")
