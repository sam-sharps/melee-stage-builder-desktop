import base64
import hashlib
import json
import shutil
import subprocess

import pytest

from native.releases.windows import update_feed as feed


@pytest.fixture(scope="module")
def keys(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("The release signing tests use OpenSSL.")
    root = tmp_path_factory.mktemp("test-signing")
    key = root / "test.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072",
                    "-out", str(key)], check=True, capture_output=True)
    text = subprocess.check_output(["openssl", "rsa", "-in", str(key), "-noout", "-modulus"]).decode().strip()
    public = root / "test.json"
    public.write_text(json.dumps({"modulus": base64.b64encode(bytes.fromhex(text.split("=")[1])).decode(),
                                 "exponent": "AQAB"}))
    return key, public


@pytest.fixture
def release(tmp_path, keys):
    installer = tmp_path / "Built-Setup.exe"
    installer.write_bytes(b"test installer payload")
    receipt = tmp_path / "build-receipt.json"
    receipt.write_text(json.dumps({"format": "native-melee-studio-windows-installer/v1",
                                  "windows_update_version": "0.2.0.18", "windows_update_test_feed": False,
                                  "windows_update_trust_sha256": hashlib.sha256(keys[1].read_bytes()).hexdigest(),
                                  "installer": installer.name, "iso_sha256": None, "builder_data_sha256": None,
                                  "bytes": installer.stat().st_size, "sha256": hashlib.sha256(installer.read_bytes()).hexdigest()}))
    return installer, receipt, tmp_path / "publish"


def test_deterministic_signed_release(release, keys):
    exe, receipt, output = release
    key, public = keys
    for directory in (output, output.with_name("second")):
        doc = feed.prepare(exe, receipt, key, directory, public)
        assert feed.verify(directory, public) == doc
        assert doc["tag"] == "v0.2.0.18-windows"
        assert (directory / feed.INSTALLER).read_bytes() == exe.read_bytes()
    assert (output / feed.SIGNATURE).read_bytes() == (output.with_name("second") / feed.SIGNATURE).read_bytes()
    with pytest.raises(FileExistsError):
        feed.prepare(exe, receipt, key, output, public)


@pytest.mark.parametrize("name", [feed.INSTALLER, feed.MANIFEST, feed.SIGNATURE])
def test_modified_release_is_rejected(release, keys, name):
    exe, receipt, output = release
    key, public = keys
    feed.prepare(exe, receipt, key, output, public)
    p = output / name
    payload = bytearray(p.read_bytes())
    payload[-1] ^= 1
    p.write_bytes(payload)
    with pytest.raises(ValueError):
        feed.verify(output, public)


@pytest.mark.parametrize(("field", "value"), [
    ("format", "native-melee-private-windows-installer/v1"), ("iso_sha256", "f" * 64),
    ("builder_data_sha256", "f" * 64), ("windows_update_test_feed", True),
    ("windows_update_test_feed", None), ("sha256", "0" * 64), ("bytes", 55),
    ("windows_update_trust_sha256", None), ("windows_update_trust_sha256", "0" * 64),
    ("windows_update_version", "0.2.0.65536"), ("windows_update_version", "0.2.00.18"),
])
def test_build_receipt_gates_publication(release, keys, field, value):
    exe, receipt, output = release
    key, public = keys
    doc = json.loads(receipt.read_bytes())
    doc[field] = value
    receipt.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        feed.prepare(exe, receipt, key, output, public)
    assert not output.exists()


def test_wrong_signing_key_does_not_emit_an_update(release, keys):
    exe, receipt, output = release
    key, _ = keys
    data = json.loads(receipt.read_bytes())
    data["windows_update_trust_sha256"] = hashlib.sha256(feed.TRUST.read_bytes()).hexdigest()
    receipt.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="pinned public key"):
        feed.prepare(exe, receipt, key, output)
    assert not output.exists()
