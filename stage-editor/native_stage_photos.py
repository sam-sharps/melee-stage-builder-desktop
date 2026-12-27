"""Resolve Studio pictures against the same stage and edit identities as the game."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import threading

import native_library
from native_playtest import NativePlaytest, capture_stage_photo, graphics_cache, resume_stage, validate_rendered_photo

STEM = re.compile(r"[0-9a-f]{8}-[0-9a-f]{40}-[0-9a-f]{8}")
# The filesystem cache is shared by all HTTP requests. Only one offscreen game
# or one-stage compiler should compete with interactive play at a time.
_RENDER_LOCK = threading.Lock()


def photo_stem(entry, stage_id=None, edits="00000000"):
    stage_id = str(stage_id or entry["stage_id"]).removeprefix("0x")
    stem = f"{stage_id}-{entry['package_sha1']}-{edits}"
    if not STEM.fullmatch(stem):
        raise ValueError("Invalid native stage photo identity.")
    return stem


def cached_photo(profile, stem, *, allow_user=True):
    if not STEM.fullmatch(stem):
        raise ValueError("Invalid native stage photo identity.")
    local = profile / "stage-photos"
    candidates = [(local, "user"), (local, "auto")] if allow_user else [(local, "auto")]
    defaults = os.environ.get("MELEE_STAGE_PHOTO_DEFAULTS")
    if defaults and stem.endswith("-00000000"):
        candidates.append((Path(defaults), "auto"))
    for directory, kind in candidates:
        path = directory / f"{stem}.{kind}.bmp"
        if not directory.is_symlink() and not path.is_symlink() and path.is_file():
            return path
    return None


def pack_stage(profile, *, source=None, template=None):
    for directory in native_library._libraries(profile):
        pack = directory.parent
        if pack.is_symlink() or directory.is_symlink() or not (pack / "catalog.json").is_file():
            continue
        entries = json.loads((pack / "catalog.json").read_bytes())["templates"]
        if template is not None:
            index = next((i for i, item in enumerate(entries) if item.get("protected_template") == template), None)
        else:
            match = NativePlaytest.matching_stage(pack, source)
            index = match["index"] if match else None
        if index is not None:
            return pack, index, photo_stem(entries[index])
    return None


def _source_link(profile, source, *, use_curated=None):
    if use_curated is None:
        curated = native_library.curated_state(profile)
        use_curated = bool(curated["assets"] and curated["recipe"])
    value = os.environ.get("MELEE_STAGE_BUILDER_CURATED_RECIPE" if use_curated else "MELEE_STAGE_BUILDER_RECIPE")
    if not value or not Path(value).is_file():
        return use_curated, None
    recipe = Path(value)
    with recipe.open("rb") as stream:
        recipe_digest = hashlib.file_digest(stream, "sha256").digest()
    key = hashlib.sha256(source + recipe_digest).hexdigest()
    directory = profile / "stage-photo-sources"
    link = directory / (key + ".txt")
    if directory.is_symlink() or link.is_symlink():
        raise ValueError("Invalid stage photo cache.")
    return use_curated, link


def remember_editor_photo(server, scratch, source, stage_id, package, edits):
    """A playtest may already have rendered the exact final revision."""
    stem = f"{stage_id}-{package}-{edits}"
    folder = scratch / "user/stage-photos"
    destination = scratch.parent / "stage-photos"
    if not STEM.fullmatch(stem) or destination.is_symlink() or folder.is_symlink():
        return
    picture = folder / (stem + ".auto.bmp")
    if picture.is_symlink() or not picture.is_file():
        return
    try:
        _, link = _source_link(scratch.parent, source)
        if link:
            validate_rendered_photo(picture)
            server.write_bytes_atomic(destination / picture.name, picture.read_bytes())
            server.write_text_atomic(link, stem)
    except (OSError, ValueError):
        pass  # A missing thumbnail must never prevent the stage itself saving.


def _install_upload(server, profile, slug, stem):
    from PIL import Image, ImageOps
    source = server.custom_stage_icon_path(slug)
    if source.is_symlink() or not source.is_file():
        return
    directory = profile / "stage-photos"
    if directory.is_symlink():
        raise ValueError("Invalid stage photo folder.")
    content = source.read_bytes()
    signature = hashlib.sha256(content).hexdigest()
    marker = directory / (stem + ".upload")
    user = directory / (stem + ".user.bmp")
    if marker.is_symlink() or user.is_symlink():
        raise ValueError("Invalid stage photo file.")
    if marker.is_file() and marker.read_text() == signature and user.is_file():
        return  # A later F4 capture is the player's current selection.
    with Image.open(io.BytesIO(content)) as image:
        out = io.BytesIO()
        ImageOps.pad(image.convert("RGB"), (256, 224), method=Image.Resampling.LANCZOS, color=(26, 26, 46)).save(out, "BMP")
    server.write_bytes_atomic(user, out.getvalue())
    server.write_text_atomic(marker, signature)


def install_uploaded_artwork(server, profile, pack, stages):
    """Bind the exact saved documents to their local game photos after compilation."""
    if not stages:
        return
    catalog = json.loads((pack / "catalog.json").read_bytes())
    for slug in stages:
        source = server.stage_json_path_from_slug(slug).read_bytes()
        match = NativePlaytest.matching_stage(pack, source)
        if match:
            stem = photo_stem(catalog["templates"][match["index"]])
            if server.custom_stage_icon_path(slug).is_file():
                with _RENDER_LOCK:
                    _install_upload(server, profile, slug, stem)
            _, link = _source_link(profile, source, use_curated=catalog.get("profile") == "curated-v1")
            if link is not None:
                server.write_text_atomic(link, stem)


def sync_installed_upload(server, profile, slug):
    if not os.environ.get("MELEE_STAGE_BUILDER_RECIPE"):
        return
    source = server.stage_json_path_from_slug(slug).read_bytes()
    match = pack_stage(profile, source=source)
    if match:
        with _RENDER_LOCK:
            _install_upload(server, profile, slug, match[2])


def rendered_photo_for_pack(profile, pack, index):
    entries = json.loads((pack / "catalog.json").read_bytes())["templates"]
    stem = photo_stem(entries[index])
    if cached := cached_photo(profile, stem):
        return cached
    with _RENDER_LOCK:
        cached = cached_photo(profile, stem)
        if cached:
            return cached
        directory = profile / "stage-photos"
        if directory.is_symlink():
            raise ValueError("Invalid stage photo folder.")
        game = Path(os.environ.get("MELEE_STAGE_BUILDER_GAME", ""))
        if not game.is_file():
            raise FileNotFoundError("Open the installed game to render this stage.")
        output = directory / f"{stem}.auto.bmp"
        capture_stage_photo(game, pack, index, output, graphics_cache(profile), profile)
        return output


def restore_automatic(path, profile):
    source = path.read_bytes()
    match = pack_stage(profile, source=source)
    if match:
        stem = match[2]
    else:
        _, link = _source_link(profile, source)
        if link is None or not link.is_file():
            return
        stem = link.read_text().strip()
    if STEM.fullmatch(stem) and not (profile / "stage-photos").is_symlink():
        with _RENDER_LOCK:
            (profile / "stage-photos" / f"{stem}.user.bmp").unlink(missing_ok=True)
            (profile / "stage-photos" / f"{stem}.upload").unlink(missing_ok=True)


def photo_for_stage(server, profile, *, slug=None, template=None):
    if slug is not None:
        path = server.stage_json_path_from_slug(slug)
        if not server.is_stage_library_file(path) or server.stage_slug_from_path(path) != slug:
            raise FileNotFoundError("Unknown saved stage.")
        source = path.read_bytes()
    else:
        source = None

    match = pack_stage(profile, source=source, template=template)
    if match:
        pack, index, stem = match
        if slug is not None and server.custom_stage_icon_path(slug).is_file():
            with _RENDER_LOCK:
                _install_upload(server, profile, slug, stem)
        return rendered_photo_for_pack(profile, pack, index)
    game = Path(os.environ.get("MELEE_STAGE_BUILDER_GAME", ""))
    if not game.is_file() or not os.environ.get("MELEE_STAGE_BUILDER_RECIPE"):
        if slug is not None:
            custom = server.custom_stage_icon_path(slug)
            if not custom.is_symlink() and custom.is_file():
                return custom
        raise FileNotFoundError("Open the installed game to render this stage.")
    photo_dir = profile / "stage-photos"
    if photo_dir.is_symlink():
        raise ValueError("Invalid stage photo folder.")
    with _RENDER_LOCK:
        if source is None:
            raise FileNotFoundError("The stage template is not installed.")
        # A draft may be absent from every installed pack. Keep a small pointer
        # after disposing of its temporary ISO. A changed document or recipe
        # must go through compilation again.
        use_curated, link = _source_link(profile, source)
        if link is None:
            raise FileNotFoundError("Install the desktop stage compiler to render a new stage.")
        if link.is_file():
            stem = link.read_text().strip()
            if STEM.fullmatch(stem):
                _install_upload(server, profile, slug, stem)
                if cached := cached_photo(profile, stem):
                    return cached
        custom = server.custom_stage_icon_path(slug)
        if not custom.is_symlink() and custom.is_file():
            return custom
        installed = native_library._active_library(profile).parent
        copy = NativePlaytest.matching_stage(installed, source, allow_copy=True)
        if copy:
            entry = json.loads((installed / "catalog.json").read_bytes())["templates"][copy["index"]]
            if cached := cached_photo(profile, photo_stem(entry), allow_user=False):
                return cached
        # Returning before the opening animation finishes leaves no automatic
        # photo. Render from the same installed stage and save as the editor.
        replay = resume_stage(getattr(server, "WEB_API", None), profile, source, installed)
        if replay and replay["edits"] != "00000000":
            index = replay["index"]
            entry = json.loads((installed / "catalog.json").read_bytes())["templates"][index]
            stem = photo_stem(entry, replay["stage"]["id_hash"], replay["edits"])
            cached = cached_photo(profile, stem)
            if cached is None:
                cached = photo_dir / f"{stem}.auto.bmp"
                capture_stage_photo(game, installed, index, cached, graphics_cache(profile), profile, replay=replay)
            server.write_text_atomic(link, stem)
            return cached
        with tempfile.TemporaryDirectory(prefix=".stage-photo-", dir=profile) as tmp:
            pack = Path(tmp) / "pack"
            request = {"stages": [slug], "content_profile": "curated" if use_curated else "stock",
                       "options": {"include_original_tournament_stages": False, "external_stage_ids": [],
                                   "external_stage_music": {}}}
            native_library.compile_player_selection(server, request, profile, pack)
            result = NativePlaytest.matching_stage(pack, source)
            if not result or path.read_bytes() != source:
                raise ValueError("The stage changed while preparing its photo.")
            index = result["index"]
            entry = json.loads((pack / "catalog.json").read_bytes())["templates"][index]
            stem = photo_stem(entry)
            cached = cached_photo(profile, stem)
            if cached is None:
                cached = photo_dir / f"{stem}.auto.bmp"
                capture_stage_photo(game, pack, index, cached, graphics_cache(profile), profile)
            server.write_text_atomic(link, stem)
            return cached
