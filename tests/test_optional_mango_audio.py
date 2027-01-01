"""Exercise recording acquisition, exact verification, and pack readiness."""
from argparse import Namespace
from contextlib import ExitStack
import hashlib
import io
import json
from pathlib import Path
import sys
import subprocess

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import download_pack as download
import pack_inputs
import pack_tools


def test_get_assets_can_prepare_the_recording_helper_from_a_clean_profile(tmp_path, monkeypatch):
    payload = b"test executable"
    sha = hashlib.sha256(payload).hexdigest()
    spec = {"kind": "file", "path": "yt-dlp", "size": len(payload),
            "url": "https://example.com/pinned-release", "sha256": sha}
    lock = tmp_path / "tools.json"
    lock.write_text(json.dumps({"platforms": {"test": {"yt-dlp": spec}}}))
    monkeypatch.setattr(pack_tools, "LOCK", lock)
    monkeypatch.setattr(pack_tools, "platform_key", lambda: "test")
    monkeypatch.setattr(pack_tools.shutil, "which", lambda *args, **kwargs: None)
    calls = []

    def fetch(request, timeout):
        calls.append(request.full_url)
        return io.BytesIO(payload)

    monkeypatch.setattr(pack_tools.urllib.request, "urlopen", fetch)
    tools = tmp_path / "profile" / "creator-tools"
    assert pack_tools.prepare(tools, ["recordings"], offline=True) == ({}, {})
    installed, issues = pack_tools.prepare(tools, ["audio"])
    assert not issues and Path(installed["yt-dlp"]).read_bytes() == payload
    assert pack_tools.prepare(tools, ["recordings"], offline=True) == (installed, {})
    assert calls == [spec["url"]]

    executable = Path(installed["yt-dlp"])
    executable.write_bytes(b"wrong executable")
    (executable.parent / "verified.json").write_text(json.dumps(pack_tools.file_map(executable.parent)))
    installed, issues = pack_tools.prepare(tools, ["recordings"])
    assert installed == {} and "SHA-256" in issues["yt-dlp"]
    assert calls == [spec["url"]]

    preferred = str(tmp_path / "existing" / "yt-dlp")
    monkeypatch.setattr(pack_tools.shutil, "which", lambda *args, **kwargs: preferred)
    assert pack_tools.prepare(tools, ["recordings"]) == ({"yt-dlp": preferred}, {})
    assert calls == [spec["url"]]


def row(path, content):
    return {"path": path, "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "source_ids": ["mango_2010"]}


def originals():
    data = {}
    urls = ["https://www.youtube.com/watch?v=0yuV3H-LPQw", "https://www.youtube.com/watch?v=nT3-32Fmn0o"]
    for (label, track), url in zip(download.MANGO_TRACKS.items(), urls):
        raw = (label + " exact opus").encode()
        name = Path(track.source).name
        identity = row(track.source, raw)
        item = {"id": label.split(":")[1], "filename": name, "size": len(raw), "hashes": {"sha256": identity["sha256"]},
                "required": True, "vault_path": f"cache/{name}", "acquisition": {"mode": "manual", "urls": [url]}}
        data[url] = (track, raw, item)
    return data


@pytest.mark.parametrize(("result", "warning"), [("no_tool", "yt-dlp is unavailable"), ("unavailable", "not offering"),
                                                   ("denied", "denied access"), ("error", "network or upstream"),
                                                   ("wrong", "size or SHA-256"), ("too_large", "exceeded"),
                                                   ("timeout", "timed out")])
def test_youtube_failures_do_not_publish(monkeypatch, tmp_path, result, warning):
    url, (_, raw, item) = next(iter(originals().items()))
    monkeypatch.setattr(pack_inputs.shutil, "which", lambda name: None if result == "no_tool" else "/installed/yt-dlp")
    def run(command, **kwargs):
        assert command[-2:] == ["--", url] and command[command.index("-f")+1] == "251[ext=webm]"
        assert command[command.index("--max-filesize")+1] == str(len(raw))
        assert command[command.index("--fixup")+1] == "never"
        if result == "timeout":
            raise subprocess.TimeoutExpired(command, 90)
        if result == "wrong":
            Path(command[command.index("-o")+1]).write_bytes(b"x" * len(raw))
        return Namespace(returncode=0 if result in ("wrong", "too_large") else 1,
                         stderr={"unavailable": "Requested format is not available", "denied": "HTTP Error 403",
                                 "error": "DNS connection failure"}.get(result, ""))
    monkeypatch.setattr(pack_inputs.subprocess, "run", run)
    monkeypatch.setattr(pack_inputs.time, "sleep", lambda seconds: None)
    with pytest.raises(ValueError, match=warning):
        pack_inputs.acquire("mango_2010", item, tmp_path, {}, download.load_overrides(), False)
    assert not (tmp_path / item["vault_path"]).exists()
    assert not list(tmp_path.rglob(".download-*"))


def test_a_refused_youtube_request_is_tried_again(monkeypatch, tmp_path):
    url, (_, raw, item) = next(iter(originals().items()))
    monkeypatch.setattr(pack_inputs.shutil, "which", lambda name: "/installed/yt-dlp")
    waits, answers = [], iter(["HTTP Error 403: Forbidden", "HTTP Error 429", ""])
    def run(command, **kwargs):
        error = next(answers)
        if not error:
            Path(command[command.index("-o")+1]).write_bytes(raw)
        return Namespace(returncode=bool(error), stderr=error)
    monkeypatch.setattr(pack_inputs.subprocess, "run", run)
    monkeypatch.setattr(pack_inputs.time, "sleep", waits.append)
    pack_inputs.fetch_one("youtube", url, tmp_path / "track.webm", item, {})
    assert (tmp_path / "track.webm").read_bytes() == raw and waits == [2, 5]


def test_full_ready_and_exact_resume(monkeypatch, tmp_path):
    data = originals()
    docs = {name: name.encode() for name in download.DOCUMENTARY_PAGES}
    ordered = [row(track.source, raw) for track, raw, _ in data.values()]
    ordered += [row(track.song, b"HPS"+raw) for track, raw, _ in data.values()]
    ordered += [row(name, value) for name, value in docs.items()]
    out = tmp_path / "out"
    out.mkdir()
    for i in range(961):
        path = f"mandatory-{i}"
        (out / path).write_bytes(b"ready")
        ordered.append(row(path, b"ready"))
    profile = {"files": ordered, "profile": "fixture-967"}
    sources = {"mango_2010": {"id":"mango_2010", "inputs":[item for _,_,item in data.values()], "dependencies":[]}}
    args = Namespace(source=None, output=out, cache=tmp_path/"cache", iso=None, tool_dir=None,
                     terminal_patch_url=[], offline=True, input_dir=[], prepared_dir=[])
    def build():
        with ExitStack() as stack:
            return download.build(args, profile, sources, {"mango_2010": {"steps":[]}}, [], stack, tmp_path)
    installed = None
    monkeypatch.setattr(pack_inputs.shutil, "which", lambda name: installed)
    calls = []
    def yt(command, **kwargs):
        assert command[0] == installed and command[command.index("-f")+1] == "251[ext=webm]"
        url = command[-1]
        calls.append(url)
        Path(command[command.index("-o")+1]).write_bytes(data[url][1])
        return Namespace(returncode=0, stderr="")
    monkeypatch.setattr(pack_inputs.subprocess, "run", yt)
    def encode(writer, inputs, donors):
        for track, _, _ in data.values():
            path = writer.root / track.source
            if path.is_file():
                writer.emit(b"HPS" + path.read_bytes(), "test encoder")
    monkeypatch.setattr(download, "generate", encode)
    monkeypatch.setattr(download.pack_inputs, "decoded_donor", lambda *a: pytest.fail("retried an unrelated donor"))
    result = build()
    assert not result["playable_ready"] and not result["complete"] and result["verified"] == 961
    assert not result["warnings"] and len(result["issues"]) == 4 and not calls
    assert {r["path"] for r in result["missing"]} == download.ARCHIVAL_AND_AUDIO
    assert all(not r["optional_for_play"] for r in result["missing"])
    assert all("offline mode" in result["issues"][label] for label in download.MANGO_TRACKS)
    args.offline = False
    result = build()
    assert all("yt-dlp is unavailable" in result["issues"][label] for label in download.MANGO_TRACKS)
    manual = tmp_path / "manual"
    manual.mkdir()
    for path, content in docs.items():
        (manual / Path(path).name).write_bytes(content)
    args.input_dir = [manual]
    installed = "/test/installed/yt-dlp"
    result = build()
    assert sorted(calls) == sorted(data) and result["complete"] and result["playable_ready"]
    assert not result["warnings"] and all(result["inputs"][label] == "downloaded" for label in download.MANGO_TRACKS)
    # Retry without network or a downloader, first from cached bytes and then from a verified source already installed.
    calls.clear()
    args.offline = True
    installed = None
    for track, _, _ in data.values():
        (out/track.source).unlink()
        (out/track.song).unlink()
    result = build()
    assert result["complete"] and not calls
    assert all(result["inputs"][label] == "cached" for label in download.MANGO_TRACKS)
    for track, _, item in data.values():
        (out/track.song).unlink()
        (args.cache/item["vault_path"]).unlink()
    result = build()
    assert result["complete"] and not calls
    assert all(result["inputs"][label] == "verified output original" for label in download.MANGO_TRACKS)
    for track, _, _ in data.values():
        (out/track.song).unlink()
    args.tool_dir = tmp_path / "unavailable-encoder"
    monkeypatch.setattr(pack_tools, "prepare", lambda directory, groups, offline: ({}, {"ffmpeg":"unavailable"}))
    result = build()
    assert result["verified"] == 965 and not result["playable_ready"] and not result["complete"]
    assert not result["warnings"] and "ffmpeg" in result["issues"]["mango_2010:audio_tools"]
    assert not download.playable_ready(ordered, ordered[:-1], [])
    assert not download.playable_ready(ordered, ordered, [download.MANGO + "audio/ExMangoRed.hps"])


def test_existing_cache_and_supplied_recording_precede_youtube(monkeypatch, tmp_path):
    _, (_, raw, item) = next(iter(originals().items()))
    monkeypatch.setattr(pack_inputs.subprocess, "run", lambda *a, **k: pytest.fail("network attempted"))
    source = tmp_path/"previous download"
    source.write_bytes(raw)
    cache = tmp_path/"cache"
    assert pack_inputs.acquire("mango_2010", item, cache, {len(raw):[source]}, download.load_overrides(), False)[1] == "supplied"
    cached = cache/item["vault_path"]
    cached.parent.mkdir(parents=True)
    cached.write_bytes(raw)
    assert pack_inputs.acquire("mango_2010", item, cache, {}, download.load_overrides(), False)[1] == "cached"
    cached.write_bytes(b"corrupt previously cached bytes")
    assert pack_inputs.acquire("mango_2010", item, cache, {len(raw):[source]}, download.load_overrides(), False)[1] == "supplied"
    assert cached.read_bytes() == b"corrupt previously cached bytes"
