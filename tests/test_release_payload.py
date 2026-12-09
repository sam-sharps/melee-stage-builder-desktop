from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from maintenance.check_player_content import check_stream, donor_hashes


def archive(entries):
    content = BytesIO()
    with ZipFile(content, 'w') as out:
        for name, data in entries.items():
            out.writestr(name, data)
    return content.getvalue()


def test_checks_nested_studio_workspace_for_assets():
    for header in (bytes(28) + bytes.fromhex("c2339f3d"), b"SQLite format 3\x00" + bytes(52) + b"MSBP"):
        payload = archive({"workspace.zip": archive({"artwork.bin": header})})
        with pytest.raises(ValueError, match="workspace.zip!/artwork.bin"):
            check_stream(BytesIO(payload), "package", len(payload), {})


def test_archive_identification_uses_catalog_content(tmp_path):
    content = b"test upstream download"
    (tmp_path / "test.json").write_text(json.dumps({"inputs": [{
        "filename": "builder.7z", "kind": "original_input", "size": len(content),
        "hashes": {"sha256": sha256(content).hexdigest()},
    }]}))
    donors = donor_hashes(tmp_path)
    with pytest.raises(ValueError, match="builder.7z"):
        check_stream(BytesIO(content), "renamed.data", len(content), donors)
    check_stream(BytesIO(b"X" * len(content)), "unrelated", len(content), donors)


def test_production_catalog_protects_full_akaneia_and_retail_inputs():
    donors = donor_hashes(Path(__file__).resolve().parents[1] / "asset-catalog/catalog")
    names = {name for hashes in donors.values() for name in hashes.values()}
    assert "Akaneia.Builder.1.0.1.7z" in names
    assert "Super Smash Bros. Melee (USA) (En,Ja) (Rev 2).iso" in names
