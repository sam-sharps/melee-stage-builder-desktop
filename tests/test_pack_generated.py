"""Regression tests for independently supplied, hash-verified render inputs."""

import hashlib
import json
from pathlib import Path

from PIL import Image

from tools import pack_generated as recipes


def test_pose_hash_covers_only_geometry(tmp_path, monkeypatch):
    geometry = {
        "matrices": [[[1.0, 0.0]]],
        "hidden": [False],
        "dobj_visibility": [[True]],
    }
    expected = hashlib.sha256(
        json.dumps(geometry, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    monkeypatch.setitem(recipes.POSE_DIGESTS, 17, ("00" * 32, expected))
    path = tmp_path / "pose-17.json"
    path.write_text(json.dumps({**geometry, "state": {"frame": 20}}, indent=4))
    assert recipes._pose_matches(path, 17)
    path.write_text(json.dumps({**geometry, "hidden": [True]}))
    assert not recipes._pose_matches(path, 17)
    path.write_bytes(b"unreadable json")
    assert not recipes._pose_matches(path, 17)


def test_absent_pose_does_not_read_a_development_capture_or_block_other_recipes(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.delenv("MELEE_DBZ_POSES", raising=False)
    manifest = json.loads((recipes.ROOT / recipes.DBZ / "manifest.json").read_text())
    asset = manifest["assets"][0]
    model = tmp_path / asset["source_path"]
    model.parent.mkdir(parents=True)
    model.write_bytes(b"renderer should not open this without the pose")
    high = recipes.DBZ / "portraits/generated" / (asset["id"] + "-render.png")
    falco = recipes.SKINS / "falco_pink_jacket"
    source = tmp_path / falco / "portrait-source.png"
    source.parent.mkdir(parents=True)
    image = Image.new("RGBA", (136, 188), (40, 80, 120, 255))
    image.save(source)
    expected = source.read_bytes()
    rows = [
        {"path": high.as_posix(), "sha256": "00" * 32},
        {
            "path": (falco / "portrait.png").as_posix(),
            "sha256": hashlib.sha256(expected).hexdigest(),
        },
    ]
    emitted = []
    recipes.generate(tmp_path, rows, {}, {}, lambda data, origin: emitted.append(data))
    assert emitted == [expected]
    assert "needs pose-" in caplog.text


def test_unmatched_result_cannot_reach_the_installer(tmp_path, caplog):
    rows = [{"path": "any", "sha256": hashlib.sha256(b"expected").hexdigest()}]
    emitted = []
    targets = recipes._Targets(tmp_path, rows, lambda data, label: emitted.append(data))
    targets.write(Path("any"), b"changed", "recipe")
    assert not emitted
    assert "produced SHA-256" in caplog.text
