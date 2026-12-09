"""Qualified visual costumes installed alongside the source-owned skin packs.

Costume slots and input behavior belong to melee-decomp's ftskinpack.h. Each
entry here supplies the exact archive that that runtime expects on the disc.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re

try:
    from . import build_artifact_cache, character_portrait_bank
except ImportError:  # Direct builder script execution.
    import build_artifact_cache
    import character_portrait_bank

ROOT = Path(__file__).resolve().parents[1]
ASSET_DIR = ROOT / "stage-editor/character-skins"
DATA_MANIFESTS = ("animelee/manifest.json", "marth_levi/manifest.json", "dbz/manifest.json")


@dataclass(frozen=True)
class CharacterSkin:
    id: str
    name: str
    fighter: int
    costume: int
    filename: str
    sha256: str
    portrait_symbol: str | None = None
    source_path: str | None = None
    pack_id: str | None = None
    base_color: int = 0
    theme: str | None = None
    portrait_filename: str | None = None


@dataclass(frozen=True)
class PortraitArchive:
    filename: str
    sha256: str
    source_path: str | None = None


@dataclass(frozen=True)
class SupportAsset:
    filename: str
    sha256: str
    source_path: str
    root: str


PORTRAIT_ARCHIVE = PortraitArchive(
    "MnSkins.dat",
    "e5987cdff1372412a242ad85e14c46519070fd4cd9f07283866701d387acfda7",
)


SKINS = (
    CharacterSkin(
        "falco_pink_jacket", "Pink Jacket", 22, 4, "PlFcPk.dat",
        "97bcd2b85063ee55ca0e1204e234dfac138779bdbaa0529fd637fd0d3798a36e",
        "falco_pink_jacket_portrait",
    ),
    CharacterSkin(
        "marth_rengoku", "Rengoku", 18, 5, "PlMsRg.dat",
        "31898b64368d13953efa7a3ebb2564995f1147e66e0d692e5e4bb08bd7319bdb",
        "marth_rengoku_portrait",
    ),
)


def _asset_path(source_path: str, filename: str) -> str:
    try:
        path = Path(source_path).relative_to("stage-editor/character-skins")
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Character asset must be inside character-skins") from exc
    if ".." in path.parts or path.name != filename:
        raise RuntimeError("Character asset path does not match its disc filename")
    return path.as_posix()


def _identity(filename: str, digest: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_]+\.dat", filename):
        raise RuntimeError(f"Invalid character asset filename: {filename}")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise RuntimeError(f"Invalid character asset hash: {filename}")


def catalog(cache: build_artifact_cache.BuildCache):
    """Read current asset manifests, registering them with the build guard."""
    skins = list(SKINS)
    portraits = {PORTRAIT_ARCHIVE.filename: PORTRAIT_ARCHIVE} if PORTRAIT_ARCHIVE else {}
    support = []
    for relative in DATA_MANIFESTS:
        data = cache.read_json_input(ASSET_DIR / relative)
        if data.get("schema") != "melee.character_skin_assets/v1":
            raise RuntimeError(f"Unsupported character skin manifest: {relative}")
        for item in data.get("support_assets", []):
            _identity(item["filename"], item["sha256"])
            if not item["root"].isascii() or not item["root"].isidentifier():
                raise RuntimeError(f"Invalid character support root: {item['filename']}")
            support.append(SupportAsset(
                item["filename"], item["sha256"],
                _asset_path(item["source_path"], item["filename"]), item["root"]))
        for item in data.get("portrait_archives", []):
            _identity(item["filename"], item["sha256"])
            portrait = PortraitArchive(item["filename"], item["sha256"],
                                      _asset_path(item["source_path"], item["filename"]))
            if portrait.filename in portraits and portraits[portrait.filename] != portrait:
                raise RuntimeError(f"Conflicting character portrait: {portrait.filename}")
            portraits[portrait.filename] = portrait
        for item in data["assets"]:
            _identity(item["filename"], item["sha256"])
            if not all(type(item[key]) is int and 0 <= item[key] < limit
                       for key, limit in (("fighter", 33), ("costume", 64),
                                          ("base_color", 6))):
                raise RuntimeError(f"Invalid character costume mapping: {item['id']}")
            theme = item.get("theme")
            if theme not in (None, "animelee"):
                raise RuntimeError(f"Unsupported character theme: {theme}")
            portrait = item.get("portrait") or {}
            skins.append(CharacterSkin(
                id=item["id"], name=item["pack_name"], fighter=item["fighter"],
                costume=item["costume"], filename=item["filename"], sha256=item["sha256"],
                source_path=_asset_path(item["source_path"], item["filename"]),
                pack_id=item["pack_id"], base_color=item["base_color"], theme=theme,
                portrait_symbol=portrait.get("symbol"),
                portrait_filename=portrait.get("filename"),
            ))
    ids, slots, filenames = set(), set(), set(portraits)
    for skin in skins:
        if skin.id in ids or (skin.fighter, skin.costume) in slots or skin.filename in filenames:
            raise RuntimeError(f"Duplicate character asset or costume slot: {skin.id}")
        ids.add(skin.id)
        slots.add((skin.fighter, skin.costume))
        filenames.add(skin.filename)
        if skin.portrait_symbol:
            name = skin.portrait_filename or (PORTRAIT_ARCHIVE.filename if PORTRAIT_ARCHIVE else None)
            if (name not in portraits or not skin.portrait_symbol.isascii()
                    or not skin.portrait_symbol.isidentifier()):
                raise RuntimeError(f"Character skin {skin.name}: unresolved portrait archive/root")
    for asset in support:
        if asset.filename in filenames:
            raise RuntimeError(f"Duplicate character support asset: {asset.filename}")
        filenames.add(asset.filename)
    return skins, tuple(portraits.values()), support


def _costume_path(skin: CharacterSkin) -> Path:
    return ASSET_DIR / (skin.source_path or f"{skin.id}/{skin.filename}")


def _portrait_path(archive: PortraitArchive) -> Path:
    return ASSET_DIR / (archive.source_path or archive.filename)


def resident_portrait_bank(cache, skins, portraits):
    """Compile qualified source art once; install only the compact resident bank."""
    if not portraits:
        return None
    files = [Path(character_portrait_bank.__file__)]
    for portrait in portraits:
        source = _portrait_path(portrait)
        if cache.input_fingerprint(source).get("sha256") != portrait.sha256:
            raise RuntimeError(
                f"Character portraits: missing or modified portrait archive {source}. "
                "Restore the qualified asset before building.")
        files.append(source)
    required = sorted({(skin.portrait_filename or PORTRAIT_ARCHIVE.filename,
                        skin.portrait_symbol) for skin in skins if skin.portrait_symbol})
    key = build_artifact_cache.digest({
        "files": cache.files_key(files), "roots": required,
        "sources": [(a.filename, a.filename != (PORTRAIT_ARCHIVE.filename if PORTRAIT_ARCHIVE else None))
                    for a in portraits],
    })
    namespace = "character-portrait-bank"
    cached = cache.load(namespace, key)
    if cached is None:
        collected = {}
        for archive in portraits:
            source = _portrait_path(archive)
            indexed = not PORTRAIT_ARCHIVE or archive.filename != PORTRAIT_ARCHIVE.filename
            for portrait in character_portrait_bank.read_portraits(source.read_bytes(), indexed=indexed):
                collected[archive.filename, portrait.symbol] = portrait
        missing = set(required) - collected.keys()
        if missing:
            raise RuntimeError(f"Character portraits: missing qualified roots {sorted(missing)}")
        raw, stats = character_portrait_bank.build_bank([collected[key] for key in required])
        cache.check_inputs(paths=[str(path.resolve()) for path in files[1:]])
        cache.store(namespace, key, {character_portrait_bank.FILENAME: raw}, stats)
    else:
        payloads, stats = cached
        raw = payloads[character_portrait_bank.FILENAME]
    path = cache.root / namespace / key / character_portrait_bank.FILENAME
    return {"path": path, "sha256": hashlib.sha256(raw).hexdigest(), **stats}


def cache_key(cache: build_artifact_cache.BuildCache) -> str:
    """Invalidate the final disc, without recompiling unchanged stage meshes."""
    skins, portraits, support = catalog(cache)
    files = [Path(__file__), Path(character_portrait_bank.__file__),
             *(ASSET_DIR / name for name in DATA_MANIFESTS),
             *(_costume_path(skin) for skin in skins),
             *(_portrait_path(archive) for archive in portraits),
             *(ASSET_DIR / asset.source_path for asset in support)]
    return cache.files_key(files)


def support_files() -> list[dict]:
    """Validate before building and register assets with the input-change guard."""
    files = []
    with build_artifact_cache.session() as cache:
        skins, portraits, support = catalog(cache)
        for skin in skins:
            source = _costume_path(skin)
            identity = cache.input_fingerprint(source)
            if identity.get("sha256") != skin.sha256:
                raise RuntimeError(
                    f"Character skin {skin.name}: missing or modified costume archive "
                    f"{source}. Restore the qualified asset before building."
                )
            files.append({
                "support_file": True,
                "character_skin_id": skin.id,
                "load_id": 0,
                "slot_index": -1,
                "dat_path": source,
                "custom_dat_name": skin.filename,
                "custom_dat_path": f"/{skin.filename}",
            })
        bank = resident_portrait_bank(cache, skins, portraits)
        if bank:
            files.append({
                "support_file": True,
                "character_portrait_archive": True,
                "load_id": 0,
                "slot_index": -1,
                "dat_path": bank["path"],
                "custom_dat_name": character_portrait_bank.FILENAME,
                "custom_dat_path": f"/{character_portrait_bank.FILENAME}",
            })
        for asset in support:
            source = ASSET_DIR / asset.source_path
            if cache.input_fingerprint(source).get("sha256") != asset.sha256:
                raise RuntimeError(f"Character support: missing or modified asset {source}")
            files.append({
                "support_file": True,
                "character_support_asset": asset.filename,
                "load_id": 0, "slot_index": -1, "dat_path": source,
                "custom_dat_name": asset.filename,
                "custom_dat_path": f"/{asset.filename}",
            })
    return files


def manifest(installed: list[dict]) -> list[dict]:
    by_id = {entry["character_skin_id"]: entry for entry in installed
             if "character_skin_id" in entry}
    result = []
    with build_artifact_cache.session() as cache:
        skins, archives, _ = catalog(cache)
        bank = resident_portrait_bank(cache, skins, archives)
    portraits = {entry["custom_dat_name"]: entry for entry in installed
                 if entry.get("character_portrait_archive")}
    archives = {archive.filename: archive for archive in archives}
    for skin in skins:
        entry = by_id.get(skin.id, {})
        result.append({
            "id": skin.id, "name": skin.name, "fighter": skin.fighter,
            "costume": skin.costume, "path": f"/{skin.filename}",
            "sha256": skin.sha256,
            "pack_id": skin.pack_id or skin.id,
            "base_color": skin.base_color,
            "theme": skin.theme,
            "installed_size": entry.get("installed_file_size"),
            "installed_sha1": entry.get("installed_payload_sha1"),
        })
        if skin.portrait_symbol:
            name = skin.portrait_filename or PORTRAIT_ARCHIVE.filename
            archive = archives[name]
            portrait = portraits.get(character_portrait_bank.FILENAME, {})
            result[-1]["portrait"] = {
                "symbol": skin.portrait_symbol,
                "path": f"/{character_portrait_bank.FILENAME}",
                "sha256": bank["sha256"],
                "source_path": f"/{name}",
                "source_sha256": archive.sha256,
                "installed_size": portrait.get("installed_file_size"),
                "installed_sha1": portrait.get("installed_payload_sha1"),
            }
    return result


def support_manifest(installed: list[dict]) -> list[dict]:
    with build_artifact_cache.session() as cache:
        _, _, assets = catalog(cache)
    installed = {entry["character_support_asset"]: entry for entry in installed
                 if entry.get("character_support_asset")}
    return [{"path": f"/{asset.filename}", "root": asset.root,
             "sha256": asset.sha256,
             "installed_size": installed.get(asset.filename, {}).get("installed_file_size"),
             "installed_sha1": installed.get(asset.filename, {}).get("installed_payload_sha1")}
            for asset in assets]
