"""Launch and stop the installed game's solo test without replacing the netplay pack."""
from __future__ import annotations

import atexit
from contextlib import contextmanager
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading

import native_library
from tools import stage_test_launch


def graphics_cache(profile: Path) -> Path:
    override = os.environ.get("MELEE_CACHE_DIR")
    return Path(override).expanduser().resolve() if override else profile


def validate_rendered_photo(path: Path) -> None:
    from PIL import Image
    if not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError("The game did not finish rendering the stage photo.")
    with Image.open(path) as image:
        if image.format != "BMP" or image.size != (256, 224):
            raise ValueError("The game returned an invalid stage photo.")
        if all(low == high for low, high in image.convert("RGB").getextrema()):
            raise ValueError("The game returned a blank stage photo.")


def capture_stage_photo(game: Path, pack: Path, index: int, output: Path, cache: Path,
                        profile: Path | None = None, *, replay=None) -> None:
    """Render one catalog stage with a private test config and a reusable GPU cache."""

    entries = json.loads((pack / "catalog.json").read_bytes())["templates"]
    if not 0 <= index < len(entries):
        raise ValueError("The stage is no longer present in this pack.")
    stage = replay or {"index": index, "stage": {"id_hash": entries[index]["stage_id"]}}
    output.parent.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".capture-", dir=output.parent) as temporary:
        work = Path(temporary).resolve()
        if profile is not None:
            # The isolated player needs its own retail graphics. The game checks
            # the cache's digest and can read the original disc if the cache is absent.
            for name in ("retail-graphics-v1.bin", "retail-iso.txt"):
                source = profile / name
                if source.is_file() and not source.is_symlink():
                    shutil.copyfile(source, work / name)
        image = work / "capture.bmp"
        config = work / "test.bin"
        config.write_bytes(stage_test_launch.configuration(stage, {"camera": "normal"}))
        env = {name: value for name, value in os.environ.items() if not name.startswith("MELEE_")}
        if replay:
            # Like the native photo worker, replay only this document's verified
            # private card. The engine refuses to capture a different edit digest.
            (work / native_library.STORES["local"]).write_bytes(replay["seed"])
            env["MELEE_STAGE_PHOTO_EDIT_DIGEST"] = replay["edits"]
        if retail := os.environ.get("MELEE_STAGE_BUILDER_ISO"):
            env["MELEE_STAGE_BUILDER_ISO"] = retail
        env.update(MELEE_STAGE_PHOTO_OUTPUT=str(image),
                   MELEE_USER_DIR=str(work), MELEE_CACHE_DIR=str(cache.resolve()),
                   MELEE_STAGE_BUILDER_DATA=str((pack / "stage-builder.nmsb").resolve()),
                   MELEE_STAGE_TEST_CONFIG=str(config), MELEE_GC_ADAPTER="0", MELEE_UPNP_DISABLE="1")
        with (work / "capture.log").open("wb") as log:
            try:
                subprocess.run(
                    [str(game.resolve()), "--no-card", str((pack / "game.iso").resolve())],
                    env=env, cwd=game.parent, stdin=subprocess.DEVNULL, stdout=log,
                    stderr=log, timeout=180, check=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                validate_rendered_photo(image)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                log.flush()
                with (work / "capture.log").open("rb") as source:
                    source.seek(max(0, source.seek(0, 2) - 4096))
                    detail = source.read().decode("utf-8", errors="replace").strip()
                raise ValueError(f"Could not render the stage photo: {exc}\n{detail}") from exc
        os.replace(image, output)


def prepare_preview_profile(profile, pack, preferences):
    """Use the normal install verifier for solo tests while keeping their saves and pack selection private."""
    preferences.mkdir(exist_ok=True)

    def copy_input(source, target, *, share_large=False):
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"A complete asset pack is required to test a stage. Missing or invalid: {source.name}")
        if share_large:
            if target.exists() and source.samefile(target):
                return
            target.unlink(missing_ok=True)
            try:
                os.link(source, target)
                return
            except OSError:
                pass  # FAT and some external drives need an ordinary file copy.
        shutil.copy2(source, target)

    share = "Stage Builder Assets.msbpack"
    copy_input(profile / share, preferences / share, share_large=True)
    for name in ("installed-assets.json", "asset-download-report.json", "retail-iso.txt"):
        copy_input(profile / name, preferences / name)
    if (profile / "launcher.cfg").is_file():
        shutil.copyfile(profile / "launcher.cfg", preferences / "launcher.cfg")
    graphics = profile / "retail-graphics-v1.bin"
    if graphics.is_file() and graphics.stat().st_size == 160168:
        shutil.copyfile(graphics, preferences / graphics.name)

    # A native selection is addressed by its receipt. The child checks these files,
    # the shared workspace and the user's asset pack through the ordinary Play gate.
    receipt = (pack / "pack.json").read_bytes()
    identity = hashlib.sha256(receipt).hexdigest()
    packs = preferences / "packs"
    target = packs / identity
    target.mkdir(parents=True, exist_ok=True)
    for name in json.loads(receipt)["files"]:
        source = pack / name
        if Path(name).anchor or not source.is_relative_to(pack) or source.resolve() != source:
            raise ValueError("Invalid file in the installed stage selection.")
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        copy_input(source, destination, share_large=name == "game.iso")
    (target / "pack.json").write_bytes(receipt)
    (preferences / "active-pack.txt").write_text(f"packs/{identity}\n", encoding="utf-8")
    for old in packs.iterdir():
        if old != target and re.fullmatch(r"[0-9a-f]{64}", old.name):
            try:
                shutil.rmtree(old)
            except OSError as error:
                # Windows can keep an old disc mapped after a reader closes.
                # The new revision has its own directory. Retry this old one
                # on the next preview or when Studio removes its scratch area.
                if getattr(error, "winerror", None) not in (32, 33):
                    raise
    return target


@contextmanager
def _library_edits(server, profile):
    """Serialize acceptance of a live save across open windows and app instances."""
    from tools.ensure_meta_bundle_capacity import exclusive_file_lock
    with server.STAGE_LIBRARY_WRITE_LOCK, (profile / ".studio-edits.lock").open("a+b") as lock:
        with exclusive_file_lock(lock):
            yield


def _pending_sessions(profile):
    # Only a native editor session owns its directory. Legacy tests and photo
    # jobs have no journal and must never be swept when opening the library.
    for folder in sorted(profile.glob(".stage-test-*")):
        journal = folder / "editor.json"
        if (not re.fullmatch(r"\.stage-test-[a-z0-9_]{8,48}", folder.name)
                or folder.is_symlink() or journal.is_symlink() or not journal.is_file()):
            continue
        try:
            session = json.loads(journal.read_bytes())
            if not isinstance(session, dict) or session.get("schema") != "melee.library-edit/v1":
                continue
            if (type(session.get("owner")) is not int or not 0 < session["owner"] < 2**32
                    or not re.fullmatch(r"[0-9]{1,20}", session["view"])
                    or not isinstance(session.get("slug"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", session["revision"])
                    or not re.fullmatch(r"[0-9a-f]{40}", session["package"])
                    or session.get("copy_id") is not None and not re.fullmatch(r"[0-9a-f]{8}", session["copy_id"])
                    or (folder / "user").is_symlink()):
                raise ValueError("Invalid stage editor journal")
        except (OSError, ValueError, KeyError, TypeError):
            # Leave damaged drafts on disk. Never let a single corrupt journal
            # prevent the other stages (and their drafts) from opening.
            session = None
        yield folder, session


def _private_copy(pack, package, source):
    """Create the same local catalog entry as Copy stage, on an empty private card."""
    card = native_library.card
    base = native_library.source_package_identity(package)
    original = base.pop("stage_id_hash")
    occupied = {int(entry["stage_id"], 16)
                for entry in json.loads((pack / "catalog.json").read_bytes())["templates"]}
    logical = 1
    while logical in occupied:
        logical += 1
    copy_id = f"{logical:08x}"
    entry = {"stage_id_hash": copy_id, "package_stage_id_hash": original,
             "base": dict(base, identity_version=card.EDITOR_IDENTITY_VERSION)}
    names = []
    name = json.loads(source).get("name")
    # The console name format is narrower than the library's. Preserve the
    # library name even if it cannot also be shown on the console-style tile.
    if name:
        try:
            card._validate_stage_name(name)
            names.append({"stage_id_hash": copy_id, "name": name})
        except card.CardFormatError:
            pass
    bank = card._encoded_bank(bank_size=32768, generation=1, records=[], catalog=[entry],
                              catalog_order=[copy_id], next_catalog_id=logical + 1, names=names)
    return copy_id, bank + bytes(32768)


def _resume_path(profile, source):
    # Moving a stage between folders keeps both its exact bytes and its cache.
    return profile / "studio-cache" / f"editor-{hashlib.sha256(source).hexdigest()}.bin"


def resume_stage(api, profile, source, pack):
    """Use the previous card only when replaying it reproduces the entire saved document."""
    cached = _resume_path(profile, source)
    if api is None or cached.parent.is_symlink() or cached.is_symlink() or not cached.is_file():
        return None
    try:
        with cached.open("rb") as handle:
            seed = handle.read(65537)
        report, _ = native_library._parse_store(seed)
        entry, = native_library._visible_stages(report)
        digest = entry["base"]["package_sha1"]
        templates = json.loads((pack / "catalog.json").read_bytes())["templates"]
        index = next(i for i, row in enumerate(templates) if row["package_sha1"] == digest)
        copy_id = entry["stage_id_hash"] if "package_stage_id_hash" in entry else None
        if not copy_id and templates[index].get("protected_template"):
            return None
        original = pack / "library" / digest
        package = original.with_suffix(".grcs").read_bytes()
        baseline = json.loads(original.with_suffix(".json").read_bytes())
        current = json.loads(source)
        for field in ("name", "id"):
            if field in current:
                baseline[field] = current[field]
            else:
                baseline.pop(field, None)
        raw = json.dumps(baseline, ensure_ascii=False).encode("utf-8")
        if _replay(api, baseline, package, entry["stage_id_hash"], report) != current:
            return None
        return {"index": index, "stage": {"id_hash": "0x" + entry["stage_id_hash"]},
                "copy_id": copy_id, "seed": seed, "baseline": raw, "edits": entry["photo_edit_digest"]}
    except (OSError, ValueError, KeyError, StopIteration, TypeError, RuntimeError):
        # The authored JSON remains authoritative if a cache or a recipe changes.
        return None


def _replay(api, stage, package, stage_id, report):
    identity = native_library.source_package_identity(package)
    package_id = identity.pop("stage_id_hash")
    entries = native_library._visible_stages(report)
    if not entries and stage_id == package_id:
        return stage
    if len(entries) != 1 or entries[0]["stage_id_hash"] != stage_id:
        raise ValueError("The editor saved a different stage.")
    entry = entries[0]
    expected = dict(identity, identity_version=native_library.card.EDITOR_IDENTITY_VERSION)
    if (entry.get("package_stage_id_hash", stage_id) != package_id
            or entry.get("base", expected) != expected
            or any(record["base"] != expected for record in entry["records"])):
        raise ValueError("The editor saved changes against different geometry.")
    return native_library.apply_saved_stage(api, stage, package, report, entry, as_copy=False)


def _accept_edit(api, scratch, session):
    """Acknowledge only after atomic publication. Retry safely after a crash."""
    server = api.server
    slug = session["slug"]
    source = (scratch / "source.json").read_bytes()
    if hashlib.sha256(source).hexdigest() != session["revision"]:
        raise ValueError("The editor's starting document has changed.")
    package = (scratch / "source.grcs").read_bytes()
    identity = native_library.source_package_identity(package)
    if identity["package_sha1"] != session["package"]:
        raise ValueError("The editor's starting geometry has changed.")
    user = scratch / "user"
    stage_id = session.get("copy_id") or identity["stage_id_hash"]
    baseline = source
    if session.get("baseline"):
        # A resumed card contains *all* edits since the installed base, so
        # applying it to the latest JSON would duplicate newly added pieces.
        baseline = (scratch / "baseline.json").read_bytes()
        if hashlib.sha256(baseline).hexdigest() != session["baseline"]:
            raise ValueError("The original stage layout has changed.")
    stage = json.loads(baseline)
    edits = None
    card = user / native_library.STORES["local"]
    if card.is_symlink():
        raise ValueError("Invalid editor save location.")
    if card.is_file():
        report, _ = native_library._read_store(user, "local")
        stage = _replay(api, stage, package, stage_id, report)
        edits = next((row["photo_edit_digest"] for row in report["stages"] if row["stage_id_hash"] == stage_id), None)
    elif session.get("baseline"):
        raise ValueError("The editor's working copy is missing.")

    # The scratch profile is dedicated to one stage. F4 can precede later
    # changes to geometry, so the last manual shot wins over automatic photos.
    directory = user / "stage-photos"
    photos = [] if directory.is_symlink() else [
        photo for photo in directory.glob(f"{stage_id}-{session['package']}-????????.user.bmp")
        if not photo.is_symlink() and photo.is_file()
    ]
    changed = stage != json.loads(source)
    if not changed and not photos:
        if edits:
            from native_stage_photos import remember_editor_photo
            remember_editor_photo(server, scratch, source, stage_id, session["package"], edits)
        return {"slug": slug, "saved": False}
    path = server.stage_json_path_from_slug(slug)
    if (not server.is_stage_library_path(path) or server.stage_slug_from_path(path) != slug
            or server.stage_library_purpose(slug) != "user"):
        raise ValueError("The original stage is outside the library.")
    current = path.read_bytes() if path.is_file() else None
    result = {"slug": slug, "saved": True}
    if current != source and (current is None or json.loads(current) != stage):
        # A second window may have moved, deleted or saved the same document.
        # Use a deterministic recovery name so retries never create duplicates.
        suffix = hashlib.sha256(scratch.name.encode()).hexdigest()[:10]
        path = path.with_stem(path.stem + "_recovered_" + suffix)
        stage["name"] = server.stage_name(stage) + " (recovered)"
        stage.pop("id", None)
        server.validate_authoring_stage_payload(stage)
        if path.exists() and server.read_stage_json(path) != stage:
            raise ValueError("The recovered stage was changed in another window.")
        result.update(slug=server.stage_slug_from_path(path),
                      message="The original changed in another window. Saved a recovered copy.")
        changed = True
    if changed:
        server.write_json_atomic(path, stage)
        if card.is_file():
            cached = _resume_path(scratch.parent, path.read_bytes())
            if not cached.parent.is_symlink():
                try:
                    server.write_bytes_atomic(cached, card.read_bytes())
                    previous = _resume_path(scratch.parent, source)
                    if previous != cached and result["slug"] == slug:
                        previous.unlink(missing_ok=True)
                except OSError:
                    pass  # Recompiling from the saved document still works.
    if edits:
        from native_stage_photos import remember_editor_photo
        remember_editor_photo(server, scratch, path.read_bytes(), stage_id, session["package"], edits)
    if photos:
        from PIL import Image
        import io
        photo = max(photos, key=lambda p: p.stat().st_mtime_ns)
        validate_rendered_photo(photo)
        with Image.open(photo) as image:
            encoded = io.BytesIO()
            image.convert("RGB").save(encoded, "PNG")
        server.write_bytes_atomic(server.custom_stage_icon_path(result["slug"]), encoded.getvalue())
    return result


class NativePlaytest:
    def __init__(self, api=None):
        self.api = api
        self.directory = None
        self.compiled_key = None
        self.process = None
        self.prepare_handoff = None
        self.owner = None
        self.owner_alive = None
        self.lock = threading.RLock()

    def stop(self):
        with self.lock:
            if self.process and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.process = None

    def close(self):
        with self.lock:
            self.stop()
            if self.directory is not None:
                self.directory.cleanup()
                self.directory = None

    def _editing(self, folder, session):
        if (folder / "returned.txt").is_file():
            return False
        return self.owner_alive(session["owner"]) and (
            folder.parent / f"studio-view-{session['owner']}-{session['view']}").is_dir()

    def require_published(self, server, profile, slugs):
        if self.owner is None:
            return
        with _library_edits(server, profile):
            for _, session in _pending_sessions(profile):
                if session and session["slug"] in slugs:
                    raise ValueError(f"Finish editing {session['slug']} and return to the library first.")

    def collect_edits(self, api, profile):
        """Reconcile on return to the library, including after a player crash."""
        if self.owner is None:
            return None
        results = []
        with _library_edits(api.server, profile):
            for folder, session in _pending_sessions(profile):
                if session is None:
                    results.append({"saved": False, "error": f"Could not read a draft. Its files are still in {folder}."})
                    continue
                if self._editing(folder, session):
                    continue
                try:
                    result = _accept_edit(api, folder, session)
                    returned = folder / "returned.txt"
                    if returned.is_file() and returned.read_text().strip() == "error":
                        result["error"] = "Could not open the stage. Try again."
                    (folder / "editor.json").unlink()
                    shutil.rmtree(folder, ignore_errors=True)
                except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
                    result = {"slug": session["slug"], "saved": False,
                              "error": f"Draft kept. Reopen the stage to continue editing. {error}"}
                results.append(result)
        return next((result for result in results if result.get("error")), results[-1] if results else None)

    def _open_editor(self, server, profile, payload, stage, pack, source, options, handoff):
        """Keep the engine's save and its source together until the library accepts them."""
        selected, = payload["stages"]
        entry = json.loads((pack / "catalog.json").read_bytes())["templates"][stage["index"]]
        digest = entry["package_sha1"]
        if not re.fullmatch(r"[0-9a-f]{40}", digest):
            raise ValueError("The installed stage catalog is damaged.")
        package = (pack / "library" / (digest + ".grcs")).read_bytes()
        identity = native_library.source_package_identity(package)
        if identity["package_sha1"] != digest or identity["stage_id_hash"] != entry["stage_id"].removeprefix("0x"):
            raise ValueError("The selected stage's geometry has changed.")
        session = {"schema": "melee.library-edit/v1", "owner": self.owner, "view": payload["desktop_view"],
                   "slug": selected, "revision": hashlib.sha256(source).hexdigest(), "package": digest}
        seed = stage.get("seed")
        if seed is not None:
            session["baseline"] = hashlib.sha256(stage["baseline"]).hexdigest()
            session["copy_id"] = stage["copy_id"]
        elif entry.get("protected_template") or stage.get("copy"):
            copy_id, seed = _private_copy(pack, package, source)
            stage = dict(stage, stage={"id_hash": "0x" + copy_id})
            session["copy_id"] = copy_id
        config = stage_test_launch.configuration(stage, options)
        with _library_edits(server, profile):
            path = server.stage_json_path_from_slug(selected)
            if server.stage_slug_from_path(path) != selected or path.read_bytes() != source:
                raise ValueError("The stage changed while opening. Choose it again.")
            scratch = None
            for folder, pending in _pending_sessions(profile):
                if pending is None:
                    continue
                if self._editing(folder, pending):
                    if pending["owner"] == self.owner or pending["slug"] == selected:
                        raise ValueError("Finish the open editor first.")
                    continue
                if pending["slug"] == selected:
                    if (pending["revision"], pending["package"]) != (session["revision"], digest):
                        raise ValueError("A draft uses an older stage. Reopen the library to recover it.")
                    scratch = folder
                    break
            # A fresh directory also prevents in-memory and on-disk save files
            # from a preceding stage leaking into the next edit.
            retry = scratch is not None
            if scratch is None:
                scratch = Path(tempfile.mkdtemp(dir=profile, prefix=".stage-test-"))
            try:
                preferences = scratch / "user"
                preferences.mkdir(exist_ok=True)
                installed = native_library._active_library(profile).parent
                if pack == installed:
                    selection = profile
                else:
                    prepare_preview_profile(profile, pack, preferences)
                    selection = preferences
                if not retry:
                    if seed is not None:
                        server.write_bytes_atomic(preferences / native_library.STORES["local"], seed)
                    if "baseline" in stage:
                        server.write_bytes_atomic(scratch / "baseline.json", stage["baseline"])
                    server.write_bytes_atomic(scratch / "source.json", source)
                    server.write_bytes_atomic(scratch / "source.grcs", package)
                server.write_bytes_atomic(scratch / "test.bin", config)
                server.write_json_atomic(scratch / "editor.json", session)
                (scratch / "returned.txt").unlink(missing_ok=True)
                handoff(scratch, selected, selection, payload["editor_mode"])
            except Exception:
                if retry:
                    (scratch / "returned.txt").touch()
                else:
                    shutil.rmtree(scratch, ignore_errors=True)
                raise
        return {"success": True, "native_test": True, "message": "Opening stage…"}

    @staticmethod
    def matching_stage(pack, source, *, allow_copy=False):
        catalog = pack / "catalog.json"
        if not catalog.is_file():
            return None
        metadata = json.loads(catalog.read_bytes())
        stock_inputs = []
        if metadata.get("profile") == "stock-v1":
            # The stock compiler adds a default ID and a palette to its stored
            # JSON. Its receipt retains the exact input hashes in catalog order.
            receipt = json.loads((pack / "pack.json").read_bytes())
            stock_inputs = receipt["inputs"]["stages"]
        digest = hashlib.sha256(source).hexdigest()
        documents = metadata.get("documents") or []
        if allow_copy:
            def layout(data):
                value = json.loads(data)
                value.pop("id", None)
                value.pop("name", None)
                return value
            requested = layout(source)
        copy = None
        for index, entry in enumerate(metadata["templates"]):
            if not re.fullmatch(r"[0-9a-f]{40}", entry["package_sha1"]):
                raise ValueError("The installed stage catalog is damaged.")
            path = pack / "library" / (entry["package_sha1"] + ".json")
            if index < len(stock_inputs):
                matches = stock_inputs[index] == digest
            elif index < len(documents):
                matches = documents[index].get("sha256") == digest
            else:
                matches = path.is_file() and path.stat().st_size == len(source) and path.read_bytes() == source
            if matches and path.is_file():
                return {"index": index, "stage": {"id_hash": entry["stage_id"]}}
            if (allow_copy and (not copy or entry.get("protected_template"))
                    and path.is_file() and layout(path.read_bytes()) == requested):
                # A starter may happen to share a stock layout. Bind stock
                # copies to the permanent template rather than a removable seed.
                copy = {"index": index, "stage": {"id_hash": entry["stage_id"]}, "copy": True}
        return copy

    def start(self, server, payload, profile):
        with self.lock:
            return self._start(server, payload, profile)

    def _start(self, server, payload, profile):
        open_in_player = self.prepare_handoff(payload.get("desktop_view")) if self.prepare_handoff else None
        game = Path(os.environ.get("MELEE_STAGE_BUILDER_GAME", ""))
        if not game.is_file():
            raise ValueError("Open the stage editor from the installed Melee Stage Builder app to test a stage.")
        selected, = payload["stages"]
        path = server.stage_json_path_from_slug(selected)
        if not server.is_stage_library_file(path):
            raise ValueError("Save this stage in your library before testing it.")
        mode = payload.get("editor_mode")
        if mode is not None and (mode not in ("edit", "play") or not open_in_player or self.owner is None):
            raise ValueError("Open the stage from the desktop library to edit it.")
        if mode and server.stage_library_purpose(selected) != "user":
            raise ValueError("Create a copy of this template before editing.")
        source = path.read_bytes()
        options = stage_test_launch.parse_options(payload.get("test_options"))
        self.stop()
        if self.directory is None:
            self.directory = tempfile.TemporaryDirectory(dir=profile, prefix=".stage-test-")
            atexit.register(self.close)
        scratch = Path(self.directory.name)
        installed = native_library._active_library(profile).parent
        pack = installed
        stage = self.matching_stage(pack, source, allow_copy=True) if mode else self.matching_stage(pack, source)
        if stage is None and mode:
            stage = resume_stage(self.api, profile, source, pack)
            if stage is None and self.compiled_key is not None:
                stage = resume_stage(self.api, profile, source, scratch / "pack")
                if stage is not None:
                    pack = scratch / "pack"
        if stage is None:
            # A test compiles one saved stage. Subsequent camera or fighter changes
            # reuse those bytes for the lifetime of this Studio session.
            pack = scratch / "pack"
            build_options = dict(payload.get("options") or {}, include_original_tournament_stages=False,
                                 external_stage_ids=[], external_stage_music={})
            build_payload = dict(payload, options=build_options)
            recipe_key = "MELEE_STAGE_BUILDER_CURATED_RECIPE" if payload.get("content_profile") == "curated" else "MELEE_STAGE_BUILDER_RECIPE"
            recipe = Path(os.environ[recipe_key])
            report = profile / "asset-download-report.json"
            key = (selected, hashlib.sha256(source).digest(), json.dumps(build_options, sort_keys=True),
                   recipe, recipe.stat().st_mtime_ns, report.stat().st_mtime_ns if report.is_file() else None)
            if key != self.compiled_key or not pack.is_dir():
                self.compiled_key = None
                if pack.exists():
                    shutil.rmtree(pack)
                native_library.compile_player_selection(server, build_payload, profile, pack)
                self.compiled_key = key
            stage = self.matching_stage(pack, source)
            if stage is None:
                raise ValueError("The stage changed while preparing the test. Save and test again.")
        from native_stage_photos import install_uploaded_artwork
        install_uploaded_artwork(server, profile, pack, [selected])
        if mode:
            return self._open_editor(server, profile, payload, stage, pack, source, options, open_in_player)
        test_data = stage_test_launch.configuration(stage, options)
        config = scratch / "test.bin"
        config.write_bytes(test_data)
        preferences = scratch / "user"
        if open_in_player is not None and pack == installed:
            # Adding an ISO hard link changes the identity monitored by the open Home window.
            # Use its verified files directly; give only the solo saves a scratch directory.
            preferences.mkdir(exist_ok=True)
            open_in_player(scratch, selected, profile)
            return {"success": True, "native_test": True, "message": "Starting your stage…"}
        pack = prepare_preview_profile(profile, pack, preferences)
        if open_in_player is not None:
            open_in_player(scratch, selected, preferences)
            return {"success": True, "native_test": True, "message": "Starting your stage…"}
        cache = graphics_cache(profile)
        cache.mkdir(exist_ok=True)
        env = {name: value for name, value in os.environ.items() if not name.startswith("MELEE_")}
        env.update(MELEE_USER_DIR=str(preferences), MELEE_CACHE_DIR=str(cache),
                   MELEE_STAGE_BUILDER_WORKSPACE=str(server.ROOT),
                   MELEE_STAGE_PHOTO_DIR=str(profile / "stage-photos"),
                   MELEE_STAGE_BUILDER_DATA=str(pack / "stage-builder.nmsb"),
                   MELEE_STAGE_TEST_CONFIG=str(config))
        with (profile / "stage-test.log").open("wb") as log:
            self.process = subprocess.Popen([str(game), "--no-card", str(pack / "game.iso")], env=env,
                                            cwd=game.parent, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return {"success": True, "native_test": True, "message": "Close the game window to return to your stage."}
