"""Bridge native controller saves and immutable authored packs in this user's profile."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile

from tools import ingame_edit_card as card
from tools.ingame_collision_import import source_package_identity

STORES = {"local": "stage-builder-local.bin", "session": "stage-builder-session.bin"}


def profile_directory() -> Path:
    override = os.environ.get("MELEE_USER_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/native-melee-stage-builder"
    if sys.platform == "win32":
        return Path(os.environ["APPDATA"]) / "native-melee-stage-builder"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "native-melee-stage-builder"


def _read_store(profile, store):
    with (profile / STORES[store]).open("rb") as handle:
        data = handle.read(65537)
    return _parse_store(data)


def _parse_store(data):
    if len(data) != 65536:
        raise ValueError("The native save is not a complete 64 KiB catalog.")
    report = card.parse_editor_file(data)
    # Use the same record bytes the native game fingerprints. Per-record sparse
    # data belongs directly after its base record, independent of other stages.
    grouped = {entry["stage_id_hash"]: iter(entry["records"]) for entry in report["stages"]}
    digests = {}
    offset = report["active_bank"] * (len(data) // 2) + card.EDITOR_HEADER_SIZE
    for index in range(report["record_count"]):
        raw = data[offset:offset + card.EDITOR_RECORD_SIZE]
        offset += card.EDITOR_RECORD_SIZE
        stage = raw[:4].hex()
        record = next(grouped[stage])
        if "motion" in record:
            raw += card._encoded_motion(index, record["motion"])[4:44]
        if "shape" in record:
            raw += card._encoded_shape(index, record["shape"])[4:]
        if "collision_kinds" in record:
            raw += card._encoded_collision_kinds(index, record["collision_kinds"])[2:]
        value = digests.get(stage, 2166136261)
        for octet in raw:
            value = ((value ^ octet) * 16777619) & 0xffffffff
        digests[stage] = value
    for entry in report["stages"]:
        value = digests.get(entry["stage_id_hash"])
        entry["photo_edit_digest"] = f"{(value or 1) if value is not None else 0:08x}"
    return report, hashlib.sha256(data).hexdigest()


def _visible_stages(report):
    deleted = {entry["stage_id_hash"] for entry in report["catalog"] if entry["kind"] == "deleted"}
    stages = {entry["stage_id_hash"]: entry for entry in report["stages"]}
    # A native rename or music-only edit does not write a geometry record.
    # Like the game, these preferences bind to a logical stage in the active pack.
    for entry in (*report["names"], *report["music"]):
        stage_id = entry["stage_id_hash"]
        stages.setdefault(stage_id, {"stage_id_hash": stage_id, "records": []})
    order = dict.fromkeys([*report["catalog_order"], *stages])
    return [stages[key] for key in order if key in stages and key not in deleted]


def _active_library(profile):
    active = profile / "active-pack.txt"
    if active.is_file():
        reference = active.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"packs/[0-9a-fA-F_-]{1,128}", reference):
            raise ValueError("The active native pack reference is invalid.")
        if (profile / "packs").is_symlink() or (profile / reference).is_symlink():
            raise ValueError("The active native pack must be installed in this profile.")
        return profile / reference / "library"
    return profile / "player-pack/library"


def _libraries(profile):
    return list(dict.fromkeys([_active_library(profile), profile / "player-pack/library",
                               *sorted((profile / "packs").glob("*/library"))]))


def _saved_title(profile, entry):
    """Read the display name from the same fingerprinted GRCS that the game uses."""
    from tools import meta_stage_compiler as fmt
    stage_hash = entry.get("package_stage_id_hash", entry["stage_id_hash"])
    try:
        base = entry.get("base") or _matching_active_base(_active_library(profile), stage_hash)
        digest = base["package_sha1"]
        for directory in _libraries(profile):
            path = directory / (digest + ".grcs")
            if not path.is_file():
                continue
            package = path.read_bytes()
            identity = source_package_identity(package)
            if identity["package_sha1"] != digest or identity["stage_id_hash"] != stage_hash:
                continue
            header = struct.unpack_from(fmt.HEADER_FORMAT, package)
            meta = struct.unpack_from(fmt.METADATA_FORMAT, package, header[16])
            start = header[26] + meta[1]
            end = package.find(b"\x00", start, header[27])
            if start < end <= len(package):
                title = package[start:end].decode("utf-8")
                return title + (" Copy" if "package_stage_id_hash" in entry else "")
    except (ValueError, OSError, struct.error):
        pass  # The save is still listable when its source pack is unavailable.
    return None


def list_saved(profile):
    items, errors = [], []
    titles = {}
    for store in STORES:
        try:
            report, revision = _read_store(profile, store)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            errors.append(f"{store.capitalize()} save: {exc}")
            continue
        names = {r["stage_id_hash"]: r["name"] for r in report["names"]}
        for entry in _visible_stages(report):
            stage_id = entry["stage_id_hash"]
            title = names.get(stage_id)
            if not title:
                key = (entry.get("base", {}).get("package_sha1"), entry.get("package_stage_id_hash"), stage_id)
                if key not in titles:
                    titles[key] = _saved_title(profile, entry)
                title = titles[key]
            item = {"store": store, "revision": revision, "id": stage_id,
                    "name": title, "edits": len(entry["records"]),
                    "copy": "package_stage_id_hash" in entry}
            photo = saved_photo(profile, entry)
            if photo:
                item["stage_photo"] = f"/api/web/stage-photo/saved/{photo.stem}?v={photo.stat().st_mtime_ns}"
            items.append(item)
    return {"stages": items, "warnings": errors}


def saved_photo(profile, entry):
    from native_stage_photos import cached_photo, photo_stem
    logical = entry["stage_id_hash"]
    original = entry.get("package_stage_id_hash", logical)
    try:
        base = entry.get("base") or _matching_active_base(_active_library(profile), original)
        edits = entry.get("photo_edit_digest", "00000000")
        picture = cached_photo(profile, photo_stem(base, logical, edits))
        if picture is None and logical != original and edits == "00000000":
            # An untouched duplicate can share the framed scene of its original.
            picture = cached_photo(profile, photo_stem(base, original), allow_user=False)
        return picture
    except (OSError, ValueError):
        return None


def _matching_active_base(directory, stage_hash):
    candidates = []
    for path in sorted(directory.glob("*.grcs")):
        identity = source_package_identity(path.read_bytes())
        if identity["stage_id_hash"] == stage_hash:
            candidates.append({**identity, "identity_version": 1})
    if len(candidates) != 1:
        raise ValueError("Choose the active pack containing this stage. Its saved name or music has no geometry fingerprint.")
    return candidates[0]


def _verified_snapshot(server, directory, digest, stage_hash, package):
    filename = f"{digest}.json"
    data = (directory / filename).read_bytes()
    document = json.loads(data)
    if not isinstance(document, dict):
        raise ValueError("The saved stage source is not an authoring document.")
    receipt = directory.parent / "pack.json"
    if receipt.is_file():
        files = json.loads(receipt.read_bytes()).get("files", {})
        if files.get("library/" + filename) != hashlib.sha256(data).hexdigest():
            raise ValueError("The saved stage's authoring document differs from its pack receipt.")
        return document

    # Earlier curated packs retained the source and GRCS without a receipt.
    # Reproduce the original protected-template ID when the builder supplied it.
    normalized = server.validate_authoring_stage_payload(document)
    for prefix, ids in (("neutral_template_", server.build_stage_iso.NEUTRAL_TEMPLATE_IDS),
                        ("external_template_", server.build_stage_iso.EXTERNAL_TEMPLATE_SOURCES)):
        for key in ids:
            candidate = prefix + key
            if f"{card._stable_u32(candidate):08x}" == stage_hash:
                normalized["id"] = candidate
    compiled = server.meta_stage_compiler.compile_stage(
        server.stage_patcher.prepare_runtime_editor_stage(normalized))
    if compiled.package != package:
        raise ValueError("The saved stage's authoring document does not rebuild its original geometry.")
    return document


def _read_base(api, profile, entry):
    stage_hash = entry.get("package_stage_id_hash", entry["stage_id_hash"])
    active = _active_library(profile)
    base = entry.get("base")
    if base is None:
        base = _matching_active_base(active, stage_hash)
        library_dirs = [active]
    else:
        library_dirs = _libraries(profile)
    digest = base["package_sha1"]
    if not re.fullmatch(r"[a-f0-9]{40}", digest):
        raise ValueError("Invalid saved package identity.")
    server = api.server
    for directory in library_dirs:
        package_path = directory / f"{digest}.grcs"
        if package_path.is_file() and (directory / f"{digest}.json").is_file():
            package = package_path.read_bytes()
            identity = source_package_identity(package)
            if (identity["package_sha1"] != digest or identity["stage_id_hash"] != stage_hash
                    or identity["package_version"] != base["package_version"]
                    or base["identity_version"] != 1):
                raise ValueError("The saved stage's base in the library failed verification.")
            return _verified_snapshot(server, directory, digest, stage_hash, package), package
    # Builds from before the library kept snapshots can still be used when
    # recompiling the present source proves it produces exactly the same base.
    summary = Path(server.META_STAGE_BUILD_SUMMARY)
    if summary.is_file():
        for candidate in json.loads(summary.read_bytes()).get("stages", []):
            h, version, identity, sha, missing = card._summary_stage_identity(candidate)
            if missing or (h, version, identity, sha) != (
                    stage_hash, base["package_version"], base["identity_version"], digest):
                continue
            path = server.stage_json_path_from_slug(candidate["stage_slug"])
            if not path.is_file():
                continue
            raw = server.read_stage_json(path)
            normalized = server.validate_authoring_stage_payload(raw)
            if key := candidate.get("protected_template"):
                prefix = "neutral_template_" if key in server.build_stage_iso.NEUTRAL_TEMPLATE_IDS else "external_template_"
                normalized["id"] = prefix + key
            package = server.meta_stage_compiler.compile_stage(
                server.stage_patcher.prepare_runtime_editor_stage(normalized)).package
            if hashlib.sha1(package).hexdigest() == digest:
                return raw, package
    raise ValueError("Open the pack this stage was made with. Its exact original pieces are needed to import the edits.")


def _apply_saved_music(document, preferences):
    if preferences is None:
        return
    if preferences["mode"] == "random":
        raise ValueError("This stage uses random music from the entire installed catalog. Choose a playlist or default music in the game before importing it.")
    from tools.generate_ingame_music_catalog import catalog_rows
    tracks = {f"{row['key']:08x}": row["id"] for row in catalog_rows()}
    playlist = []
    for key in preferences["track_keys"]:
        if key not in tracks:
            raise ValueError(f"The saved playlist needs track {key} from its original music catalog.")
        playlist.append({"track": tracks[key], "weight": 100})
    document["music"] = {"playlist": playlist}


def apply_saved_stage(api, document, package, report, entry, *, as_copy):
    """Replay a native save on the exact document and geometry that produced it."""
    stage_id = entry["stage_id_hash"]
    from web_api import StageCardEdits
    try:
        edits = StageCardEdits(stage=document, records=entry["records"], stage_components=api._stage_components(),
                               card_tool=card, normalized_points=api._normalized_points(document), source_package=package)
        edits.apply()
        unsupported = edits.unsupported_import_fields()
        if unsupported or edits.warnings:
            details = sorted(unsupported) + edits.warnings
            raise ValueError("The editor cannot preserve all changes in this revision. " + " ".join(details))
        stage = edits.stage
        name = next((r["name"] for r in report["names"] if r["stage_id_hash"] == stage_id), None)
        stage["name"] = name or stage.get("name", "Stage") + (" Copy" if as_copy and "package_stage_id_hash" in entry else "")
        if as_copy:
            stage.pop("id", None)
        _apply_saved_music(stage, next((r for r in report["music"] if r["stage_id_hash"] == stage_id), None))
        api.server.validate_authoring_stage_payload(stage)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    return stage


def saved_document(api, profile, store, stage_id, revision, *, include_icon=False):
    if not isinstance(store, str) or store not in STORES or not isinstance(stage_id, str):
        raise ValueError("Choose a native save and a stage.")
    report, current = _read_store(profile, store)
    if current != revision:
        raise ValueError("The native save changed. Reopen the list to select its latest revision.")
    entry = next((e for e in _visible_stages(report) if e["stage_id_hash"] == stage_id), None)
    if entry is None:
        raise ValueError("This stage is no longer present in the native save.")
    document, package = _read_base(api, profile, entry)
    stage = apply_saved_stage(api, document, package, report, entry, as_copy=True)
    if include_icon:
        photo = saved_photo(profile, entry)
        icon = None
        if photo is not None and photo.name.endswith(".user.bmp"):
            import base64
            import io
            from PIL import Image
            with Image.open(photo) as image:
                buffer = io.BytesIO()
                image.convert("RGB").save(buffer, "PNG")
                icon = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        return {"stage": stage, "icon": icon}
    return stage


def snapshot_sources(server, summary_path, directory):
    directory.mkdir()
    for entry in json.loads(summary_path.read_bytes())["stages"]:
        path = server.stage_json_path_from_slug(entry["stage_slug"])
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry.get("authoring_sha256"):
            raise ValueError("A stage changed during publication. Build the pack again.")
        package = Path(entry["package_file"]["path"]).read_bytes()
        digest = hashlib.sha1(package).hexdigest()
        if digest != entry["package_sha1"]:
            raise ValueError("The compiled stage changed during publication. Build the pack again.")
        (directory / f"{digest}.json").write_bytes(data)
        (directory / f"{digest}.grcs").write_bytes(package)


def publish_build(server, result, profile):
    from native.stage_builder import console_data, package_data
    iso = Path(result["iso_path"])
    packs = profile / "packs"
    packs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=packs) as tmp:
        stage = Path(tmp) / "pack"
        stage.mkdir()
        image = stage / "game.iso"
        # Staging is on the destination volume. An independent copy also
        # survives subsequent in-place writes to an old build output.
        shutil.copyfile(iso, image)
        native_data = stage / "stage-builder.nmsb"
        console_data.extract(image, Path(result["offsets_path"]), native_data)
        verified = package_data.verified_data(native_data, image)
        snapshot_sources(server, Path(result["manifest_path"]), stage / "library")
        pack_id = verified["asset_iso"]["sha1"]
        destination = packs / pack_id
        if destination.exists():
            package_data.verified_data(destination / native_data.name, destination / image.name)
            if (destination / native_data.name).read_bytes() != native_data.read_bytes():
                raise ValueError("A pack with this disc has different native tables.")
            for path in (stage / "library").iterdir():
                if (destination / "library" / path.name).read_bytes() != path.read_bytes():
                    raise ValueError("This installed pack has different authoring sources.")
        else:
            stage.rename(destination)
        server.write_bytes_atomic(profile / "active-pack.txt", f"packs/{pack_id}\n".encode())
    return {**result, "iso_path": str(destination / image.name),
            "message": "Pack selected. Return to Native Melee Stage Builder to play locally or with a friend."}


def curated_state(profile):
    recipe = os.environ.get("MELEE_STAGE_BUILDER_CURATED_RECIPE")
    report_path = profile / "asset-download-report.json"
    try:
        report = json.loads(report_path.read_bytes())
    except (OSError, ValueError):
        report = {}
    ready = (report.get("schema") == "melee.pack-build/v1" and report.get("complete") is True
             and report.get("required_outputs") == report.get("verified") == 967 and not report.get("missing"))
    return {"recipe": bool(recipe and Path(recipe).is_file()), "assets": ready,
            "verified": report.get("verified", 0), "required_outputs": report.get("required_outputs", 0),
            "complete": ready}


def compile_player_selection(server, payload, profile, pack, *, curated_preset=False, console=False):
    """Compile only the selected stages into a new output directory."""
    raw_disc = os.environ.get("MELEE_STAGE_BUILDER_ISO")
    if not raw_disc:
        remembered = profile / "retail-iso.txt"
        if not remembered.is_file():
            raise ValueError("Choose your clean Melee ISO in the app's game setup first.")
        raw_disc = remembered.read_text(encoding="utf-8").strip()
    stages = [server.stage_json_path_from_slug(slug) for slug in payload["stages"]]
    if any(not server.is_stage_library_file(path) for path in stages):
        raise ValueError("A selected stage is no longer in the library.")
    options = None if curated_preset else server.package_build_options(payload)
    state = curated_state(profile)
    if not state["recipe"]:
        raise ValueError("Install a version of Stage Builder with the stage pack recipe.")
    if not state["assets"]:
        raise ValueError("Open a complete asset pack or finish Get assets in the native app.")
    from tools import prepare_curated_pack
    if console:
        from console_stage_photos import recipe_for_export
        recipe = recipe_for_export(curated=True)
    else:
        recipe = Path(os.environ["MELEE_STAGE_BUILDER_CURATED_RECIPE"])
    prepare_curated_pack.prepare(Path(raw_disc), recipe, pack, workspace=server.ROOT,
        stages=None if curated_preset else [str(path) for path in stages],
        options=options, authoring=profile / "player-pack/authoring")


def build_player_pack(server, payload, profile, *, activate, curated_preset=False):
    from tools import prepare_player_pack
    build_root = profile / "packs"
    build_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=build_root) as tmp:
        pack = Path(tmp) / "output"
        server.build_progress("preparing_playable_stages" if activate else "building_console_iso")
        compile_player_selection(server, payload, profile, pack, curated_preset=curated_preset, console=not activate)
        from native_stage_photos import install_uploaded_artwork
        server.build_progress("adding_stage_photos")
        install_uploaded_artwork(server, profile, pack, payload["stages"])
        if not activate:
            from console_stage_photos import bake_for_export
            bake_for_export(pack, profile)
        server.build_progress("finishing_stage_pack" if activate else "finishing_console_iso")
        receipt = (pack / "pack.json").read_bytes()
        pack_id = hashlib.sha256(receipt).hexdigest()
        installed = build_root / pack_id
        try:
            intact = ((installed / "pack.json").read_bytes() == receipt
                      and prepare_player_pack.output_files(installed) == json.loads(receipt)["files"])
        except (OSError, ValueError):
            intact = False
        if not intact:
            if installed.exists():
                installed.rename(Path(tmp) / "damaged")
            pack.rename(installed)
        if activate:
            server.write_bytes_atomic(profile / "active-pack.txt", f"packs/{pack_id}\n".encode())
    return {"success": True, "iso_path": str(installed / "game.iso"),
            "console_iso_url": None if activate else f"/api/web/console-iso/{pack_id}",
            "message": ("Pack selected. Return to Native Melee Stage Builder to play." if activate
                        else "Console ISO ready.")}
