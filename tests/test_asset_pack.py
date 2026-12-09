import hashlib
import json
from contextlib import closing
import sqlite3

import pytest

from tools import asset_pack


FIRST = "stage-editor/components/first.dat"
SECOND = "stage-editor/external-stages/mango_2010/audio/second.hps"
DISC = "iso/retail.iso"


@pytest.fixture
def libraries(tmp_path):
    source, recipient = tmp_path / "private", tmp_path / "player"
    catalog_file = "asset-catalog/profiles/test.json"
    rows = []
    for name, data in ((FIRST, b"stage"), (SECOND, b"music"), (DISC, b"personal-retail-disc")):
        path = source / name
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        rows.append({"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    manifest = json.dumps({"schema": "melee.asset-profile/v1", "files": rows}).encode()
    for root in (source, recipient):
        catalog = root / catalog_file
        catalog.parent.mkdir(parents=True)
        catalog.write_bytes(manifest)
        (root / "assets.lock.json").write_text(json.dumps({
            "schema": "melee.asset-lock/v1", "profile_path": "profiles/test.json",
            "profile_sha256": hashlib.sha256(manifest).hexdigest(),
        }))
    (source / "private-save").write_text("my personal settings")
    pack = tmp_path / "My stages.msbpack"
    asset_pack.export_pack(source, pack)
    return source, recipient, pack


def test_offline_roundtrip_only_contains_verified_assets(libraries):
    source, recipient, pack = libraries
    (recipient / DISC).parent.mkdir()
    (recipient / DISC).write_text("my disc")
    (recipient / "private-save").write_text("keep my settings")
    with closing(sqlite3.connect(pack)) as db:
        assert dict(db.execute("SELECT path, content FROM assets")) == {FIRST: b"stage", SECOND: b"music"}
    identity = asset_pack.verify_pack(pack, recipient)
    assert asset_pack.import_pack(pack, recipient) == asset_pack.verify_workspace(recipient) == identity
    (recipient / FIRST).write_text("OWNER CHANGED")
    with pytest.raises(ValueError, match=FIRST):
        asset_pack.verify_workspace(recipient)
    assert asset_pack.import_pack(pack, recipient) == identity
    assert (recipient / FIRST).read_bytes() == (source / FIRST).read_bytes()
    assert (recipient / DISC).read_text() == "my disc" and (recipient / "private-save").read_text() == "keep my settings"
    assert not list(pack.parent.glob("*.msbpack-*"))


def test_failed_export_never_publishes_incomplete_pack(libraries):
    source, recipient, pack = libraries
    original = pack.read_bytes()
    (source / SECOND).unlink()
    with pytest.raises(ValueError, match=SECOND):
        asset_pack.export_pack(source, pack)
    assert pack.read_bytes() == original
    assert asset_pack.verify_pack(pack, recipient)


@pytest.mark.parametrize(("change", "parameter", "error"), [
    ("DELETE FROM assets WHERE path=?", (SECOND,), SECOND),
    ("UPDATE assets SET content=? WHERE path=?", (b"trick", SECOND), SECOND),
    ("INSERT INTO assets VALUES (?,?)", ("iso/retail.iso", b"retail"), "unexpected entry"),
    ("INSERT INTO assets VALUES (?,?)", ("../../bad.exe", b"extra"), "unexpected entry"),
    ("UPDATE pack SET profile_sha256=?", ("made-up",), "different Stage Builder catalog"),
    ("CREATE VIEW unexpected AS SELECT * FROM assets", (), "unexpected database structure"),
])
def test_invalid_pack_never_changes_existing_data(libraries, change, parameter, error):
    source, recipient, pack = libraries
    (recipient / FIRST).parent.mkdir(parents=True)
    (recipient / FIRST).write_bytes(b"kept")
    with closing(sqlite3.connect(pack)) as db, db:
        db.execute(change, parameter)
    with pytest.raises(ValueError, match=error):
        asset_pack.import_pack(pack, recipient)
    assert (recipient / FIRST).read_bytes() == b"kept"
    assert not (recipient / SECOND).exists() and not (recipient / DISC).exists()


def test_failed_publication_restores_previous_files(libraries, monkeypatch):
    source, recipient, pack = libraries
    (recipient / FIRST).parent.mkdir(parents=True)
    (recipient / FIRST).write_bytes(b"before repair")
    replace = asset_pack.os.replace

    def fail_second(source, destination):
        if destination == recipient / SECOND:
            raise OSError("simulated disk failure")
        replace(source, destination)

    monkeypatch.setattr(asset_pack.os, "replace", fail_second)
    with pytest.raises(OSError, match="simulated disk failure"):
        asset_pack.import_pack(pack, recipient)
    assert (recipient / FIRST).read_bytes() == b"before repair"
    assert not (recipient / SECOND).exists()


def test_truncated_and_appended_pack_are_rejected(libraries, tmp_path):
    source, recipient, pack = libraries
    for data in (pack.read_bytes()[:-12], pack.read_bytes() + b"junk"):
        damaged = tmp_path / "copy.msbpack"
        damaged.write_bytes(data)
        with pytest.raises(ValueError):
            asset_pack.verify_pack(damaged, recipient)


def test_verify_uses_the_installed_catalog(libraries):
    source, recipient, pack = libraries
    catalog = recipient / "asset-catalog/profiles/test.json"
    catalog.write_bytes(catalog.read_bytes().replace(b"second.hps", b"chosen.hps"))
    with pytest.raises(ValueError, match="profile does not match"):
        asset_pack.import_pack(pack, recipient)


def test_verified_cache_rechecks_rewrites_replacements_and_missing_files(tmp_path):
    import os
    path = tmp_path / "stage"
    path.write_bytes(b"stage A")
    cache_file = tmp_path / "verified.json"
    digest = hashlib.sha256(b"stage A").hexdigest()
    cache = asset_pack.VerifiedFiles(cache_file)
    assert cache.matches(path, digest)
    cache.save()
    cache = asset_pack.VerifiedFiles(cache_file)
    assert cache.matches(path, digest)
    old = path.stat()
    path.write_bytes(b"stage B")
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert not cache.matches(path, digest)
    replacement = tmp_path / "new"
    replacement.write_bytes(b"stage C")
    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
    replacement.replace(path)
    assert not cache.matches(path, digest)
    path.unlink()
    assert not cache.matches(path, digest)
    path.write_bytes(b"stage A")
    assert not cache.matches(path, digest, size=7, sha1=hashlib.sha1(b"stage B").hexdigest())
