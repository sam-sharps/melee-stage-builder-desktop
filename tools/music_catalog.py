#!/usr/bin/env -S uv run python
"""Music catalog, playlist validation, and browser-preview generation."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from functools import lru_cache
from pathlib import Path
from typing import Mapping

try:
    from tools import external_stage_catalog, extract_gamecube_iso_file
except ModuleNotFoundError:  # Direct execution from the tools directory.
    import external_stage_catalog  # type: ignore
    import extract_gamecube_iso_file  # type: ignore


ROOT = Path(__file__).resolve().parents[1]
AKANEIA_MUSIC_DIR = ROOT / "stage-editor" / "external-stages" / "akaneia" / "music"
TERMINAL_MUSIC_DIR = ROOT / "stage-editor/external-stages/terminal_v2/audio"
PROJECT_RS_MUSIC_DIR = ROOT / "stage-editor/external-stages/project_rs_1_0/audio"
MANGO_MUSIC_DIR = ROOT / "stage-editor/external-stages/mango_2010/audio"
CATALOG_SCHEMA = "melee.stage_builder.music_catalog/v1"
MAX_PLAYLIST_TRACKS = 16
MAX_RANDOMIZED_TRACKS = 96
MIN_TRACK_WEIGHT = 1
MAX_TRACK_WEIGHT = 1000
# Bound lock storage while coalescing concurrent requests for the same preview.
_PREVIEW_LOCKS = tuple(threading.Lock() for _ in range(16))

# These are the exact indices consumed by lbAudioAx_80023F28. testnz.hps is
# present in the retail table after the function's 0x62-entry upper bound, so
# it is intentionally not offered as a playable track.
NATIVE_TRACK_FILENAMES = (
    "1p_qk.hps", "akaneia.hps", "baloon.hps", "bigblue.hps",
    "castle.hps", "continue.hps", "corneria.hps", "docmari.hps",
    "ending.hps", "famidemo.hps", "ff_1p01.hps", "ff_1p02.hps",
    "ff_bad.hps", "ff_dk.hps", "ff_emb.hps", "ff_flat.hps",
    "ff_fox.hps", "ff_fzero.hps", "ff_good.hps", "ff_ice.hps",
    "ff_kirby.hps", "ff_link.hps", "ff_mario.hps", "ff_nes.hps",
    "ff_poke.hps", "ff_samus.hps", "ff_step1.hps", "ff_step2.hps",
    "ff_step3.hps", "ff_yoshi.hps", "flatzone.hps", "fourside.hps",
    "gameover.hps", "garden.hps", "greatbay.hps", "greens.hps",
    "howto.hps", "howto_s.hps", "hyaku.hps", "hyaku2.hps",
    "icemt.hps", "inis1_01.hps", "inis1_02.hps", "inis2_01.hps",
    "inis2_02.hps", "intro_es.hps", "intro_nm.hps", "item_h.hps",
    "item_s.hps", "izumi.hps", "kongo.hps", "kraid.hps",
    "menu01.hps", "menu02.hps", "menu3.hps", "mrider.hps",
    "mutecity.hps", "old_dk.hps", "old_kb.hps", "old_ys.hps",
    "onetto.hps", "onetto2.hps", "opening.hps", "pokesta.hps",
    "pstadium.hps", "pura.hps", "rcruise.hps", "s_info1.hps",
    "s_info2.hps", "s_info3.hps", "s_new1.hps", "s_new2.hps",
    "s_newcom.hps", "s_select.hps", "saria.hps", "shrine.hps",
    "siren.hps", "smari3.hps", "sp_end.hps", "sp_giga.hps",
    "sp_metal.hps", "sp_zako.hps", "swm_15min.hps", "target.hps",
    "venom.hps", "vl_battle.hps", "vl_castle.hps", "vl_corneria.hps",
    "vl_cosmos.hps", "vl_figure1.hps", "vl_figure2.hps", "vl_fzero.hps",
    "vl_last_v2.hps", "vs_hyou1.hps", "vs_hyou2.hps", "yorster.hps",
    "ystory.hps", "zebes.hps",
)

NATIVE_TRACK_NAMES = {
    1: "Fire Emblem (Meeting Theme)",
    2: "Balloon Fight",
    3: "Big Blue",
    4: "Princess Peach's Castle",
    6: "Corneria",
    7: "Dr. Mario (Fever)",
    30: "Flat Zone",
    31: "Fourside",
    33: "Kongo Jungle",
    34: "Great Bay",
    35: "Green Greens",
    38: "Multi-Man Melee",
    39: "Multi-Man Melee (Alternate)",
    40: "Icicle Mountain",
    41: "Mushroom Kingdom",
    43: "Mushroom Kingdom (Alternate)",
    49: "Fountain of Dreams",
    50: "Jungle Japes",
    51: "Brinstar Depths",
    55: "Mach Rider",
    56: "Mute City",
    57: "Kongo Jungle 64",
    58: "Dream Land 64",
    59: "Yoshi's Island 64",
    60: "Onett",
    61: "Pollyanna",
    63: "Battle Theme",
    64: "Pokemon Stadium",
    65: "Poke Floats",
    66: "Rainbow Cruise",
    74: "Saria's Song",
    75: "Temple",
    76: "Brinstar Escape Shaft",
    77: "Super Mario Bros. 3",
    78: "Final Destination",
    79: "Giga Bowser",
    80: "Metal Battle",
    81: "Battlefield / Race to the Finish",
    83: "Targets!",
    84: "Venom",
    95: "Yoshi's Island",
    96: "Yoshi's Story",
    97: "Brinstar",
}

# Full-length battle and stage music only. Short fanfares, menu cues, jingles,
# item themes, intros, and shortened duplicate tracks remain valid runtime IDs
# but do not clutter the authoring picker.
NATIVE_SELECTABLE_MUSIC_IDS = frozenset(NATIVE_TRACK_NAMES)

# Akaneia Build 1.0.1 music IDs and filenames are taken from its music.json
# and disc FST. ID 125 is intentionally omitted because it is a short Sonic
# victory fanfare rather than stage music.
AKANEIA_TRACKS = (
    (98, "Metal Mario Fight", "mcavern.hps"),
    (99, "Peach's Castle 64", "old_castle.hps"),
    (100, "Hyrule Castle 64", "old_hyrule.hps"),
    (101, "Mushroom Kingdom 64", "old_mush.hps"),
    (102, "Saffron City 64", "old_saffron.hps"),
    (103, "Planet Zebes 64", "old_zebes.hps"),
    (104, "Star Wolf", "starwolf.hps"),
    (105, "Open Your Heart", "sonic.hps"),
    (106, "Title (Animal Crossing)", "ac_title.hps"),
    (107, "Go K.K. Rider! (Live)", "kk_go.hps"),
    (108, "K.K. Cruisin' (Live)", "kk_urban.hps"),
    (109, "K.K. Western (Live)", "kk_west.hps"),
    (110, "K.K. Gumbo (Live)", "kk_new.hps"),
    (111, "Rockin' K.K. (Live)", "kk_rock.hps"),
    (112, "DJ K.K. (Live)", "kk_euro.hps"),
    (113, "K.K. Condor (Live)", "kk_peru.hps"),
    (114, "Green Hill Zone", "ghz.hps"),
    (115, "Delfino Plaza", "delfino.hps"),
    (116, "Ricco Harbor", "ricco.hps"),
    (117, "Luigi's Mansion (Main Theme)", "mansion.hps"),
    (118, "1AM (Dawn)", "1am.hps"),
    (119, "7AM (Day)", "7am.hps"),
    (120, "2PM (Evening)", "2pm.hps"),
    (121, "5PM (Night)", "5pm.hps"),
    (122, "Gym Theme", "pgym.hps"),
    (123, "Dolphin Park / Title", "doltitle.hps"),
    (124, "King Dedede's Theme", "dedede.hps"),
    (126, "You've Come Far (Coffee Break)", "kouhi.hps"),
    (127, "GameCube Realm", "gcnrealm.hps"),
    (128, "Area 6", "area6.hps"),
    (129, "Mt. Dedede", "mtdedede.hps"),
    (130, "Dark Golden Land", "goldenland.hps"),
    (131, "Flippant Foe", "flippant.hps"),
    (132, "Castle Theme (Yoshi's Island)", "castleisland.hps"),
    (133, "Fichina", "fichina.hps"),
    (134, "It Doesn't Matter", "sonic2.hps"),
    (135, "Believe In Myself", "tails.hps"),
    (136, "Sector Z", "old_sectorz.hps"),
    (137, "Violet City", "violet.hps"),
    (138, "Green Hill Zone (Alternate)", "ghz2.hps"),
)

# Source m-ex IDs are local to each mod and overlap Akaneia's. These distinct
# authoring/runtime IDs resolve directly to installed paths, independent of the
# active stage's descriptor. Keep them stable for stage music preferences.
TERMINAL_TRACKS = (
    (139, "shploink_overdose", "Shploink Overdose", "Shploink Overdose.hps", "Shploink Overdose.hps"),
    (140, "gerudo_valley_sr", "Gerudo Valley (SR)", "Gerudo Valley (SR).hps", "Gerudo Valley (SR).hps"),
    (141, "gerudo_valley_3ds", "Gerudo Valley (3DS)", "Gerudo Valley (3DS).hps", "Gerudo Valley (3DS).hps"),
    (142, "battlefield_ssf2", "Battlefield (Super Smash Flash 2)",
     "Battlefield - Super Smash Flash 2 Music Extended.hps", "ExTermBF.hps"),
)
PROJECT_RS_TRACKS = (
    (143, "meta_crystal", "Meta Crystal (Super Smash Bros.)",
     "Meta Crystal - Super Smash Bros..hps", "ExRSMeta.hps"),
    (144, "cookie_land", "Cookie Land", "Cookie Land.hps", "ExRSCookie.hps"),
    (145, "trainer_battle", "Trainer Battle", "Trainer Battle.hps", "ExRSTrain.hps"),
)

LEGACY_TRACK_ID_ALIASES = {
    "external:akaneia_hyrule_castle_64:100": "akaneia:100:old_hyrule",
    "external:akaneia_village:106": "akaneia:106:ac_title",
}

MANGO_TRACKS = (
    (146, "battle_with_red", "Battle with Red (warinside)",
     "ExMangoRed.hps", "ExMangoRed.hps"),
    (147, "ffx_battle_theme", "Final Fantasy X - Battle Theme",
     "ExMangoFFX.hps", "ExMangoFFX.hps"),
    (148, "beat_to_wonderland", "Beat To Wonderland (DJ Excellence)",
     "ExMangoBeat.hps", "ExMangoBeat.hps"),
)


def _humanize_filename(filename: str) -> str:
    stem = Path(filename).stem
    words = stem.replace("_", " ").split()
    return " ".join(word.upper() if word in {"dk", "nes"} else word.title() for word in words)


def _native_track(music_id: int, filename: str) -> dict[str, object]:
    stem = Path(filename).stem
    return {
        "id": f"melee:{music_id:02d}:{stem}",
        "name": NATIVE_TRACK_NAMES.get(music_id, _humanize_filename(filename)),
        "source": "Super Smash Bros. Melee 1.02",
        "category": "Melee music",
        "source_label": "MELEE",
        "runtime_music_id": music_id,
        "kind": "native",
        "selectable": music_id in NATIVE_SELECTABLE_MUSIC_IDS,
        "iso_path": f"audio/{filename}",
        "filename": filename,
    }


def _akaneia_source_and_iso_path(music_id: int, filename: str) -> tuple[Path, str]:
    if music_id == 100:
        return (
            ROOT / "stage-editor" / "external-stages" / "akaneia"
            / "hyrule_castle_64" / "audio" / filename,
            "ExHy.hps",
        )
    if music_id == 106:
        return (
            ROOT / "stage-editor" / "external-stages" / "akaneia"
            / "village" / "audio" / filename,
            "ExAc00.hps",
        )
    return AKANEIA_MUSIC_DIR / filename, filename


def _akaneia_tracks() -> list[dict[str, object]]:
    tracks: list[dict[str, object]] = []
    for music_id, name, filename in AKANEIA_TRACKS:
        source_path, iso_path = _akaneia_source_and_iso_path(music_id, filename)
        tracks.append(
            {
                "id": f"akaneia:{music_id}:{Path(filename).stem}",
                "name": name,
                "source": "Akaneia Build 1.0.1",
                "category": "Akaneia music",
                "source_label": "AKANEIA",
                "runtime_music_id": music_id,
                "kind": "imported",
                "selectable": True,
                "source_path": source_path,
                "iso_path": iso_path,
                "filename": filename,
            }
        )
    return tracks


def _source_tracks(namespace: str, name: str, source: str, directory: Path,
                   records: tuple, *, label: str | None = None) -> list[dict[str, object]]:
    return [
        {
            "id": f"{namespace}:{music_id}:{slug}",
            "name": track_name,
            "source": source,
            "category": f"{name} music",
            "source_label": label or name.upper(),
            "runtime_music_id": music_id,
            "kind": "imported",
            "selectable": True,
            "source_path": directory / filename,
            "iso_path": iso_path,
            "filename": filename,
            "external_stage_id": f"{namespace}_music",
        }
        for music_id, slug, track_name, filename, iso_path in records
    ]


@lru_cache(maxsize=1)
def music_catalog() -> dict[str, object]:
    tracks = [
        _native_track(music_id, filename)
        for music_id, filename in enumerate(NATIVE_TRACK_FILENAMES)
    ]
    tracks.extend(_akaneia_tracks())
    tracks.extend(_source_tracks("terminal", "Terminal", "Super Smash Bros. Terminal V2",
                                 TERMINAL_MUSIC_DIR, TERMINAL_TRACKS))
    tracks.extend(_source_tracks("project_rs", "Project RS", "project//RS Public Beta 1.0",
                                 PROJECT_RS_MUSIC_DIR, PROJECT_RS_TRACKS, label="PROJ RS"))
    tracks.extend(_source_tracks("mango_2010", "Mango Lucky", "Mango Lucky Pride Match",
                                 MANGO_MUSIC_DIR, MANGO_TRACKS, label="MANGO"))
    if len({track["runtime_music_id"] for track in tracks}) != len(tracks):
        raise RuntimeError("Music catalog runtime IDs must be unique")
    return {
        "schema": CATALOG_SCHEMA,
        "max_playlist_tracks": MAX_PLAYLIST_TRACKS,
        "tracks": tracks,
        "by_id": {str(track["id"]): track for track in tracks},
    }


def public_music_catalog() -> dict[str, object]:
    catalog = music_catalog()
    tracks = []
    unavailable = external_stage_catalog.optional_music_fallbacks()
    for track in catalog["tracks"]:
        if not track.get("selectable") or track["id"] in unavailable:
            continue
        public_track = {
            key: value
            for key, value in track.items()
            if key not in {"selectable", "source_path"}
        }
        public_track["preview_url"] = f"/api/music-preview/{track['id']}"
        tracks.append(public_track)
    return {
        "schema": catalog["schema"],
        "max_playlist_tracks": catalog["max_playlist_tracks"],
        "tracks": tracks,
    }


def normalize_playlist(raw_playlist: object) -> list[dict[str, object]]:
    if raw_playlist is None:
        return []
    if isinstance(raw_playlist, Mapping):
        raw_playlist = raw_playlist.get("playlist", [])
    if not isinstance(raw_playlist, list):
        raise RuntimeError("Music playlist must be a list")
    if len(raw_playlist) > MAX_PLAYLIST_TRACKS:
        raise RuntimeError(
            f"Music playlist supports at most {MAX_PLAYLIST_TRACKS} tracks"
        )

    known_tracks = music_catalog()["by_id"]
    playlist: list[dict[str, object]] = []
    for index, raw_entry in enumerate(raw_playlist):
        if not isinstance(raw_entry, Mapping):
            raise RuntimeError(f"Music playlist entry {index + 1} must be an object")
        track_id = str(raw_entry.get("track") or raw_entry.get("track_id") or "")
        track_id = LEGACY_TRACK_ID_ALIASES.get(track_id, track_id)
        if track_id not in known_tracks:
            raise RuntimeError(f"Unknown music track: {track_id or '<empty>'}")
        try:
            weight = int(raw_entry.get("weight", 100))
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f"Music playlist entry {index + 1} weight must be an integer"
            ) from exc
        if weight < MIN_TRACK_WEIGHT or weight > MAX_TRACK_WEIGHT:
            raise RuntimeError(
                f"Music playlist weights must be {MIN_TRACK_WEIGHT}..{MAX_TRACK_WEIGHT}"
            )
        playlist.append({"track": track_id, "weight": weight})
    return playlist


def playable_playlist(raw_playlist: object) -> list[dict[str, object]]:
    """Resolve optional recordings for this install without altering saved authoring data."""
    playlist = normalize_playlist(raw_playlist)
    fallbacks = external_stage_catalog.optional_music_fallbacks()
    for entry in playlist:
        track_id = str(entry["track"])
        entry["track"] = fallbacks.get(track_id, track_id)
    return playlist


def runtime_playlist(raw_playlist: object) -> list[dict[str, object]]:
    tracks_by_id = music_catalog()["by_id"]
    return [
        {
            **entry,
            "runtime_music_id": int(tracks_by_id[str(entry["track"])]["runtime_music_id"]),
        }
        for entry in playable_playlist(raw_playlist)
    ]


def randomized_runtime_pool() -> list[dict[str, object]]:
    unavailable = external_stage_catalog.optional_music_fallbacks()
    tracks = [
        track
        for track in music_catalog()["tracks"]
        if track.get("selectable") and track["id"] not in unavailable
    ]
    if len(tracks) > MAX_RANDOMIZED_TRACKS:
        raise RuntimeError(
            f"Randomized stage music supports at most {MAX_RANDOMIZED_TRACKS} "
            f"tracks; catalog has {len(tracks)}"
        )
    return [
        {
            "track": str(track["id"]),
            "runtime_music_id": int(track["runtime_music_id"]),
        }
        for track in tracks
    ]


def stage_playlist(document: Mapping[str, object]) -> list[dict[str, object]]:
    """The music a stage document plays, or its original's when it is imported and
    names none. As written, so it is the same whatever is installed here."""
    playlist = normalize_playlist(document.get("music"))
    imported = document.get("importedStage")
    if not playlist and isinstance(imported, Mapping) and imported.get("assetId"):
        playlist = external_playlist(str(imported["assetId"]))
    tracks_by_id = music_catalog()["by_id"]
    return [{"track": tracks_by_id[str(entry["track"])], "weight": entry["weight"]} for entry in playlist]


def default_external_playlist(stage_id: str) -> list[dict[str, object]]:
    return playable_playlist(external_playlist(stage_id))


def external_playlist(stage_id: str) -> list[dict[str, object]]:
    """The list its catalog entry gives, whatever of the stage is installed."""
    stage = external_stage_catalog._raw_installation_catalog()[1].get(stage_id)
    if stage is None or stage.get("authoring_only"):
        return []
    if stage.get("default_music") is not None:
        return normalize_playlist(stage["default_music"])
    tracks_by_runtime_id = {
        int(track["runtime_music_id"]): track
        for track in music_catalog()["tracks"]
        if track["kind"] == "imported"
    }
    playlist: list[dict[str, object]] = []
    for entry in stage["files"]:
        if entry.get("role") != "music" or "music_id" not in entry:
            continue
        matching = tracks_by_runtime_id.get(int(entry["music_id"]))
        if matching is None:
            continue
        if str(matching["iso_path"]) != str(entry["iso_path"]):
            raise RuntimeError(
                f"External stage {stage_id} music ID {entry['music_id']} "
                "does not identify its installed soundtrack"
            )
        playlist.append(
            {
                "track": str(matching["id"]),
                "weight": int(entry.get("weight", 100)),
            }
        )
    return playlist


def _preview_cache_key(track_id: str) -> str:
    digest = hashlib.sha1(track_id.encode("utf-8")).hexdigest()[:12]
    return f"{digest}-{track_id.split(':')[-1]}"


def _native_source(track: Mapping[str, object], base_iso: Path, source_dir: Path) -> Path:
    output = source_dir / f"{_preview_cache_key(str(track['id']))}.hps"
    if output.is_file() and output.stat().st_mtime_ns >= base_iso.stat().st_mtime_ns:
        return output
    with base_iso.open("rb") as handle:
        entries = extract_gamecube_iso_file.read_fst(handle)
        matches = extract_gamecube_iso_file.matching_entries(
            entries, str(track["iso_path"])
        )
        if len(matches) != 1:
            raise RuntimeError(
                f"Could not find {track['iso_path']} exactly once in {base_iso}"
            )
        with tempfile.TemporaryDirectory(prefix=".extract-", dir=source_dir) as temp_dir:
            candidate = Path(temp_dir) / output.name
            extract_gamecube_iso_file.extract_file(handle, matches[0], candidate)
            candidate.replace(output)
    return output


def preview_source(track_id: str, *, base_iso: Path, source_dir: Path) -> Path:
    try:
        track = music_catalog()["by_id"][track_id]
    except KeyError as exc:
        raise KeyError(f"Unknown music track: {track_id}") from exc
    if "source_path" in track:
        source = Path(track["source_path"])
        if not source.is_file():
            raise RuntimeError(f"Imported music source is missing: {source}")
        return source
    return _native_source(track, base_iso, source_dir)


def ensure_preview(track_id: str, *, base_iso: Path, cache_dir: Path) -> Path:
    key = f"{cache_dir.resolve()}:{track_id}".encode("utf-8")
    lock = _PREVIEW_LOCKS[hashlib.sha256(key).digest()[0] % len(_PREVIEW_LOCKS)]
    with lock:
        return _ensure_preview(track_id, base_iso=base_iso, cache_dir=cache_dir)


def _ensure_preview(track_id: str, *, base_iso: Path, cache_dir: Path) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    source_dir = cache_dir / "sources"
    source_dir.mkdir(parents=True, exist_ok=True)
    source = preview_source(track_id, base_iso=base_iso, source_dir=source_dir)
    output = cache_dir / f"{_preview_cache_key(track_id)}.m4a"
    if output.is_file() and output.stat().st_mtime_ns >= source.stat().st_mtime_ns:
        return output

    vgmstream = shutil.which("vgmstream-cli")
    ffmpeg = shutil.which("ffmpeg")
    if vgmstream is None or ffmpeg is None:
        raise RuntimeError(
            "Music preview requires vgmstream-cli and ffmpeg. Install these tools "
            "and restart the editor (on macOS: brew install vgmstream ffmpeg)."
        )

    # Publish on the same filesystem even when the project is on another volume.
    with tempfile.TemporaryDirectory(prefix=".preview-", dir=cache_dir) as temp_dir:
        temp_root = Path(temp_dir)
        wav = temp_root / "preview.wav"
        encoded = temp_root / "preview.m4a"
        subprocess.run(
            [vgmstream, "-i", "-o", str(wav), str(source)],
            check=True,
            capture_output=True,
            text=True,
        )
        subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(wav), "-c:a", "aac", "-b:a", "160k",
                "-movflags", "+faststart", str(encoded),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        os.replace(encoded, output)
    return output


def main() -> int:
    print(json.dumps(public_music_catalog(), indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
