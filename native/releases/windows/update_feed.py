#!/usr/bin/env -S uv run python
"""Prepare and verify the three public Windows update assets from a Studio installer."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
TRUST = HERE / "update-trust.json"
INSTALLER = "Melee-Stage-Builder-Setup.exe"
MANIFEST = "windows-update.json"
SIGNATURE = "windows-update.sig"
MAX_INSTALLER = 2 * 1024**3 - 1


def manifest_for(version: str, installer: Path) -> dict:
    if not isinstance(version, str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){3}", version):
        raise ValueError("Use a canonical four-part Windows installer version.")
    if any(int(part) > 65535 for part in version.split(".")):
        raise ValueError("A Windows version component exceeds 65535.")
    size = installer.stat().st_size
    if not 0 < size <= MAX_INSTALLER:
        raise ValueError("Unexpected Windows installer size.")
    with installer.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "schema": 1, "product": "melee-stage-builder", "platform": "windows-x64", "channel": "release",
        "version": version, "tag": f"v{version}-windows", "asset": INSTALLER, "size": size, "sha256": digest,
    }


def manifest_bytes(document: dict) -> bytes:
    return (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def der(tag: int, value: bytes) -> bytes:
    length = len(value)
    encoded = length.to_bytes(max(1, (length.bit_length() + 7) // 8), "big")
    if length >= 128:
        encoded = bytes([0x80 | len(encoded)]) + encoded
    return bytes([tag]) + encoded + value


def public_key_der(trust_file: Path) -> bytes:
    """Encode the same pinned RSA parameters the Windows verifier imports."""
    trust = json.loads(trust_file.read_bytes())
    modulus = base64.b64decode(trust["modulus"], validate=True)
    if len(modulus) != 384 or modulus[0] < 128 or trust["exponent"] != "AQAB":
        raise ValueError("Expected the pinned 3072-bit RSA update key with exponent 65537.")
    # X.509 SubjectPublicKeyInfo: rsaEncryption OID with NULL parameters, then the RSA BIT STRING.
    algorithm = der(0x30, der(0x06, bytes.fromhex("2a864886f70d010101")) + der(0x05, b""))
    key = der(0x30, der(0x02, b"\0" + modulus) + der(0x02, bytes.fromhex("010001")))
    return der(0x30, algorithm + der(0x03, b"\0" + key))


def verify(directory: Path, trust: Path = TRUST) -> dict:
    paths = list(directory.iterdir())
    if ({p.name for p in paths} != {INSTALLER, MANIFEST, SIGNATURE} or
            any(p.is_symlink() or not p.is_file() for p in paths)):
        raise ValueError("A public Windows release folder must contain just the three update assets.")
    manifest, signature = directory / MANIFEST, directory / SIGNATURE
    if manifest.stat().st_size > 4096 or signature.stat().st_size != 384:
        raise ValueError("Invalid update manifest or signature size.")
    with tempfile.TemporaryDirectory() as tmp:
        public_key = Path(tmp) / "public.der"
        public_key.write_bytes(public_key_der(trust))
        check = subprocess.run(["openssl", "dgst", "-sha256", "-keyform", "DER", "-verify", str(public_key),
                                "-signature", str(signature), str(manifest)], capture_output=True)
        if check.returncode:
            raise ValueError("Update signature does not match the pinned public key.")
    raw = manifest.read_bytes()
    document = json.loads(raw)
    expected = manifest_for(document["version"], directory / INSTALLER)
    if manifest_bytes(expected) != raw:
        raise ValueError("Update manifest differs from the installer bytes or the supported release format.")
    return expected


def studio_receipt(installer: Path, receipt_path: Path, trust: Path) -> dict:
    receipt = json.loads(receipt_path.read_bytes())
    if (receipt.get("format") != "native-melee-studio-windows-installer/v1"
            or receipt.get("windows_update_test_feed") is not False
            or "iso_sha256" not in receipt or receipt["iso_sha256"] is not None
            or "builder_data_sha256" not in receipt or receipt["builder_data_sha256"] is not None):
        raise ValueError("A production Studio installer receipt for the bring-your-own-disc package is required.")
    if receipt.get("windows_update_trust_sha256") != hashlib.sha256(trust.read_bytes()).hexdigest():
        raise ValueError("The installer's update trust configuration differs from the release configuration.")
    if not installer.is_file() or installer.is_symlink() or installer.suffix.lower() != ".exe":
        raise ValueError("Choose the built Windows Setup executable.")
    if installer.name != receipt.get("installer"):
        raise ValueError("Installer filename differs from its build receipt.")
    return receipt


def verified_manifest(staged_installer: Path, receipt: dict) -> dict:
    manifest = manifest_for(receipt.get("windows_update_version"), staged_installer)
    if manifest["sha256"] != receipt.get("sha256") or manifest["size"] != receipt.get("bytes"):
        raise ValueError("Installer bytes differ from the build receipt.")
    return manifest


def prepare(installer: Path, receipt_path: Path, key: Path, output: Path, trust: Path = TRUST) -> dict:
    receipt = studio_receipt(installer, receipt_path, trust)
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"Choose a fresh release directory: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "release"
        stage.mkdir()
        shutil.copyfile(installer, stage / INSTALLER)
        manifest = verified_manifest(stage / INSTALLER, receipt)
        manifest_path = stage / MANIFEST
        manifest_path.write_bytes(manifest_bytes(manifest))
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key), "-out", str(stage / SIGNATURE),
                        str(manifest_path)], check=True)
        verify(stage, trust)
        stage.rename(output)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    create = actions.add_parser("prepare", help="create the three signed release assets")
    for name in ("installer", "receipt", "key", "output-dir"):
        create.add_argument("--" + name, type=Path, required=True)
    check = actions.add_parser("verify", help="check all three assets with the pinned public key")
    check.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "prepare":
        result = prepare(args.installer, args.receipt, args.key, args.output_dir)
    else:
        result = verify(args.directory)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
