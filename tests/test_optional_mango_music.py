import hashlib

import pytest

from tools import build_stage_iso, external_stage_catalog as external, generate_ingame_music_catalog, music_catalog


@pytest.mark.parametrize("present", [set(), {147}, {148}, {147, 148}])
def test_partial_mango_recordings_use_retail_fallbacks_and_reserve_ids(monkeypatch, tmp_path, present):
    folder = tmp_path / "stage-editor/external-stages/mango_2010/audio"
    folder.mkdir(parents=True)
    monkeypatch.setattr(external, "ROOT", tmp_path)
    monkeypatch.setattr(external, "CATALOG_PATH", folder.parent.parent / "catalog.json")
    authored = []
    for track, (filename, _, replacement) in external.OPTIONAL_MANGO_MUSIC.copy().items():
        track_id = int(track.split(":")[1])
        payload = filename.encode()
        monkeypatch.setitem(external.OPTIONAL_MANGO_MUSIC, track,
                            (filename, hashlib.sha256(payload).hexdigest(), replacement))
        source = folder / filename
        if track_id in present:
            source.write_bytes(payload)
        elif track_id == 148:
            source.write_bytes(b"unverified recording")  # A changed publisher file is unavailable too.
        raw_file = {"role": "music", "source_path": f"mango_2010/audio/{filename}", "iso_path": filename,
                    "music_id": track_id, "expected_size": len(payload), "expected_sha1": hashlib.sha1(payload).hexdigest(),
                    "expected_md5": hashlib.md5(payload).hexdigest()}
        stage = {"id": "mango_stage", "source": "mango_2010", "files": [raw_file]}
        assert bool(external._expanded_files(stage)) == (track_id in present)
        authored.append({"track": track, "weight": track_id - 100})
    # A saved choice survives optional installs, even when the playable choice falls back.
    authored.append({"track": "mango_2010:146:battle_with_red", "weight": 91})
    assert music_catalog.normalize_playlist(authored) == authored
    runtime = music_catalog.runtime_playlist(authored)
    assert [track["runtime_music_id"] for track in runtime] == [
        147 if 147 in present else 78, 148 if 148 in present else 96, 146]
    assert [track["weight"] for track in runtime] == [47, 48, 91]
    pool = music_catalog.randomized_runtime_pool()
    assert len(pool) == 91 + len(present)
    rows = generate_ingame_music_catalog.catalog_rows()
    flags = build_stage_iso.ingame_music_availability([{"music_playlist": runtime}], pool)
    available = {row["runtime_music_id"] for row, bit in zip(rows, flags) if bit}
    assert {147, 148} & available == present
    assert {row["runtime_music_id"] for row in music_catalog.public_music_catalog()["tracks"]} == available
    assert {row["runtime_music_id"] for row in rows} >= {146, 147, 148}
    with pytest.raises(RuntimeError, match="does not exist"):
        external._expanded_files({"source": "mango_2010", "id": "required_music",
                                  "files": [{"role": "music", "source_path": "mango_2010/audio/ExMangoRed.hps"}]})
