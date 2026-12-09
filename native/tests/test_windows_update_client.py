"""Build-time boundaries for an independently versioned, pinned Windows updater."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("windows_update_build", ROOT / "native/stage_builder/windows_launcher.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def test_production_trust_is_pinned_in_shipping_source():
    api, repository, modulus = launcher.update_settings(None)
    assert api == "https://api.github.com"
    assert repository == "sam-sharps/melee-stage-builder-desktop"
    assert len(modulus) == 512
    assert launcher.release_number(None) == (launcher.SOURCE / "release-version.txt").read_text().strip()


@pytest.mark.parametrize("version", ["1.2.3", "1.2.3.04", "-1.2.3.4", "1.2.3.65535", "1.2.3.4\n"])
def test_windows_release_number_must_fit_version_resource(version):
    with pytest.raises(ValueError):
        launcher.release_number(version)


def test_test_feed_requires_loopback_and_uses_qa_public_key(tmp_path):
    data = json.loads(launcher.TRUST.read_bytes())
    data.update(repository="qa/stage-builder", base_url="http://127.0.0.1:42685/qa/stage-builder")
    config = tmp_path / "qa.json"
    config.write_text(json.dumps(data))
    assert launcher.update_settings(config) == ("http://127.0.0.1:42685/api/v3", data["repository"], data["modulus"])
    for overrides in ({"base_url": "https://example.com/qa/stage-builder"},
                      {"api_base_url": "https://api.github.com"},
                      {"base_url": "http://127.0.0.1:50/../../qa/stage-builder"},
                      {"modulus": "YWJj"}, {"exponent": "Aw=="}, {"token": "unused"}):
        config.write_text(json.dumps(dict(data, **overrides)))
        with pytest.raises(ValueError):
            launcher.update_settings(config)


def test_public_and_qa_receipts_identify_exact_pinned_update_trust(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "install_launcher", lambda *args: None)
    seen = []
    monkeypatch.setattr(launcher, "build_updater", lambda target, version, config: seen.append((version, config)))
    qa = tmp_path / "qa.json"
    qa.write_text("local test trust")
    for config in (None, qa):
        metadata = launcher.install_player_launcher(tmp_path, "preview.17", None, None, True, "0.2.0.19", config)
        assert seen[-1] == ("0.2.0.19", config)
        assert metadata == {"windows_update_version":"0.2.0.19", "windows_update_test_feed":config is not None,
                            "windows_update_trust_sha256":launcher.sha256(config or launcher.TRUST)}
