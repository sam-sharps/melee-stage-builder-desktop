"""Verify the stage-only patch trust boundary and local mirror behavior."""
from contextlib import contextmanager
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pack_inputs
import terminal_patch


def sha(data):
    return hashlib.sha256(data).hexdigest()


def spec_for(data):
    return {"filename": "test.xdelta", "size": len(data), "sha256": sha(data), "urls": []}


class QuietServer(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@contextmanager
def serve(directory):
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietServer, directory=str(directory))) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def test_mirror_and_cache_require_exact_bytes(tmp_path):
    payload = b"small VCDIFF fixture"
    spec = spec_for(payload)
    hosted, cache = tmp_path / "host", tmp_path / "cache"
    hosted.mkdir()
    (hosted / spec["filename"]).write_bytes(payload[::-1])
    with serve(hosted) as base:
        url = f"{base}/{spec['filename']}"
        with pytest.raises(ValueError, match="differ"):
            terminal_patch.acquire(spec, [url], {}, cache, False, [])
        assert not (cache / terminal_patch.original(spec, [])["vault_path"]).exists()
        (hosted / spec["filename"]).write_bytes(payload)
        path, label = terminal_patch.acquire(spec, [url], {}, cache, False, [])
        assert label == "downloaded" and path.read_bytes() == payload
    assert terminal_patch.acquire(spec, [url], {}, cache, True, []) == (path, "cached")
    fresh = tmp_path / "fresh"
    with pytest.raises(ValueError):
        terminal_patch.acquire(spec, [url], {}, fresh, True, [])
    assert terminal_patch.acquire(spec, [], {}, fresh, True, [hosted]) == (hosted / spec["filename"], "supplied")
    assert terminal_patch.acquire(spec, [], {len(payload): [hosted / spec["filename"]]}, fresh, True, [])[1] == "supplied"


@pytest.mark.parametrize("url", [
    "file:///etc/hosts", "http://example.invalid/x", "http://127.0.0.1.example.invalid/x",
    "http://127.0.0.1@example.invalid/x", "https://name:password@example.invalid/x", "http:///missing-host",
])
def test_insecure_mirrors_are_rejected(url):
    with pytest.raises(ValueError):
        pack_inputs.validate_patch_url(url)


def test_loopback_or_https_mirrors():
    for url in ["https://example.invalid/patch", "http://localhost:1234/patch", "http://[::1]:1234/patch"]:
        pack_inputs.validate_patch_url(url)
    with pytest.raises(ValueError):
        pack_inputs.validate_patch_url("http://localhost/patch", allow_loopback=False)


def test_only_verified_members_are_emitted(tmp_path):
    exe = shutil.which("xdelta3")
    if not exe:
        pytest.skip("xdelta3 is unavailable")
    src, stream, delta = (tmp_path / n for n in ("base", "stream", "patch"))
    src.write_bytes(b"original" * 1024)
    parts = [b"original" * 512, b"first byte differs" * 56]
    rows = [(f"archive-{i}", {"path": f"member-{i}", "size": len(part), "sha256": sha(part)})
            for i, part in enumerate(parts)]
    stream.write_bytes(b"".join(parts))
    terminal_patch.codec(exe, [*terminal_patch.ENCODE, "-e", "-s", src, stream, delta])
    spec = {**spec_for(delta.read_bytes()), "stream_sha256": sha(stream.read_bytes())}
    emitted = []
    emit = lambda data, label: emitted.append(data)
    terminal_patch.unpack(delta, src, spec, rows, tmp_path, emit, exe)
    assert emitted == parts
    emitted.clear()
    rows[-1][1]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="source member"):
        terminal_patch.unpack(delta, src, spec, rows, tmp_path, emit, exe)
    assert emitted == []
    with pytest.raises(ValueError, match="stream failed"):
        terminal_patch.unpack(delta, src, {**spec, "stream_sha256": "0"*64}, rows, tmp_path, emit, exe)
    with pytest.raises(ValueError, match="pinned identity"):
        terminal_patch.unpack(delta, src, {**spec, "sha256": "0"*64}, rows, tmp_path, emit, exe)
    assert emitted == []


def test_pinned_recipe_only_describes_stage_data():
    from download_pack import read_catalog
    catalog = terminal_patch.ROOT / "asset-catalog"
    profile, _, _ = read_catalog(catalog)
    spec, rows = terminal_patch.load(profile)
    assert len(rows) == 8
    assert {Path(m).suffix for m, _ in rows} == {".dat", ".hps"}
    assert spec["size"] < sum(row["size"] for _, row in rows)


@pytest.mark.parametrize("usable_patch,donor_provided", [(True, False), (False, True), (False, False)])
def test_downloader_accepts_either_input_and_reports_the_alternative(tmp_path, monkeypatch, usable_patch, donor_provided):
    from argparse import Namespace
    from contextlib import ExitStack
    import download_pack
    import pack_components

    source = terminal_patch.SOURCE
    read = tmp_path / "originals"
    read.mkdir()
    retail = tmp_path / "retail.bin"
    retail.write_bytes(b"test retail disc")
    donor_bytes, payload, patch_bytes = b"test donor disc", b"stage-only", b"test VCDIFF"
    row = {"path": "stage-editor/fixture.dat", "source_ids": [source], "size": len(payload), "sha256": sha(payload)}
    profile = {"profile": "fixture", "files": [row]}
    members = [("fixture.dat", row)]
    spec = spec_for(patch_bytes)
    if donor_provided:
        (read / "donor.bin").write_bytes(donor_bytes)
    if usable_patch:
        (read / spec["filename"]).write_bytes(patch_bytes)
    def item(key, data):
        return {"id": key, "vault_path": key, "filename": key + ".iso", "size": len(data),
                "hashes": {"sha256": sha(data)}, "acquisition": {"mode": "user_supplied"}}
    sources = {source: {"id": source, "inputs": [item("disc", donor_bytes)], "dependencies": ["melee_ntsc_1_02"]},
               "melee_ntsc_1_02": {"id": "melee_ntsc_1_02", "inputs": [item("base_iso", retail.read_bytes())],
                                   "dependencies": []}}
    monkeypatch.setattr(terminal_patch, "load", lambda profile: (spec, members))
    def emit_patch(patch, iso, recipe, files, work, emit):
        assert patch.read_bytes() == patch_bytes and iso == retail
        emit(payload, "decoded patch")
    monkeypatch.setattr(terminal_patch, "unpack", emit_patch)
    def disc(writer, path, sid):
        if sid == source:
            assert path.read_bytes() == donor_bytes
            writer.emit(payload, "local donor")
    monkeypatch.setattr(download_pack.Outputs, "disc", disc)
    monkeypatch.setattr(download_pack, "generate", lambda *args: None)
    monkeypatch.setattr(pack_components, "generate", lambda *args, **kwargs: None)
    args = Namespace(source=[source], output=tmp_path / "out", cache=tmp_path / "cache", iso=retail,
                     tool_dir=None, terminal_patch_url=[], offline=True, input_dir=[read], prepared_dir=[])
    with ExitStack() as stack:
        result = download_pack.build(args, profile, sources, {sid: {"steps": []} for sid in sources}, [], stack, tmp_path)
    assert result["complete"] == (usable_patch or donor_provided)
    if usable_patch:
        assert result["inputs"]["terminal_v2:stage_asset_patch"] == "supplied"
        assert "terminal_v2:disc" not in result["inputs"]
        assert not result["missing_inputs"] and not result["issues"]
    elif donor_provided:
        assert result["inputs"]["terminal_v2:disc"] == "supplied"
        assert not result["missing_inputs"] and not result["issues"]
    else:
        entry = result["missing_inputs"]["terminal_v2:disc"]["alternative"]
        assert entry["hashes"]["sha256"] == spec["sha256"]
