import hashlib
import json
import zipfile

import pytest

from tools import creator_inputs


@pytest.fixture
def example(tmp_path, monkeypatch):
    name = "stage-editor/thumbnails/example.png"
    tree = tmp_path / "tree"
    source = tree / name
    source.parent.mkdir(parents=True)
    source.write_bytes(b"example")
    row = {"path": name, "size": 7, "sha256": hashlib.sha256(b"example").hexdigest()}
    manifest = tmp_path / "allowlist.json"
    manifest.write_text(json.dumps({"schema": "melee.creator-inputs/v1", "files": [row]}))
    monkeypatch.setattr(creator_inputs, "MANIFEST", manifest)
    return name, tree


def test_create_reproducible_zip_with_only_listed_files(tmp_path, example):
    name, tree = example
    (tree / "unlisted.txt").write_bytes(b"unrelated source")
    archives = [tmp_path / filename for filename in ("one.zip", "two.zip")]
    for archive in archives:
        assert creator_inputs.create(tree, archive) == 1
        with creator_inputs.verified_inputs(archive) as verified:
            assert (verified / name).read_bytes() == b"example"
            assert not (verified / "unlisted.txt").exists()
    assert archives[0].read_bytes() == archives[1].read_bytes()


def test_directory_requires_matching_contents(example):
    name, tree = example
    with creator_inputs.verified_inputs(tree) as verified:
        assert verified == tree
    (tree / name).write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        with creator_inputs.verified_inputs(tree):
            pass


def test_zip_rejects_unlisted_members(tmp_path, example):
    name, _ = example
    archive = tmp_path / "unknown.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(name, b"example")
        output.writestr("unlisted.txt", b"other")
    with pytest.raises(ValueError, match="Unexpected"):
        with creator_inputs.verified_inputs(archive):
            pass


def test_pose_export_discards_session_metadata(tmp_path):
    fields = {"dobj_visibility": [[1]], "hidden": [False], "matrices": [[0, 1]]}
    raw = json.dumps(dict(fields, state={"recording": "local-machine"}, fighter=7)).encode()
    expected = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()
    row = {
        "path": "pose-7.json",
        "source_size": len(raw),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "size": len(expected),
        "sha256": hashlib.sha256(expected).hexdigest(),
    }
    path = tmp_path / "pose-7.json"
    path.write_bytes(raw)
    assert creator_inputs.pose_geometry(path, row) == expected
    path.write_bytes(expected)
    assert creator_inputs.pose_geometry(path, row) == expected
