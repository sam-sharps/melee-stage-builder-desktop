"""Launch and stop the installed game's solo test without replacing the netplay pack."""
from __future__ import annotations

import atexit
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
                        profile: Path | None = None) -> None:
    """Render one catalog stage with a private test config and a reusable GPU cache."""

    entries = json.loads((pack / "catalog.json").read_bytes())["templates"]
    if not 0 <= index < len(entries):
        raise ValueError("The stage is no longer present in this pack.")
    stage = {"index": index, "stage": {"id_hash": entries[index]["stage_id"]}}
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


class NativePlaytest:
    def __init__(self):
        self.directory = None
        self.compiled_key = None
        self.process = None
        self.prepare_handoff = None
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

    @staticmethod
    def matching_stage(pack, source):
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
        return None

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
        source = path.read_bytes()
        options = stage_test_launch.parse_options(payload.get("test_options"))
        self.stop()
        if self.directory is None:
            self.directory = tempfile.TemporaryDirectory(dir=profile, prefix=".stage-test-")
            atexit.register(self.close)
        scratch = Path(self.directory.name)
        installed = native_library._active_library(profile).parent
        pack = installed
        stage = self.matching_stage(pack, source)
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
        config = scratch / "test.bin"
        config.write_bytes(stage_test_launch.configuration(stage, options))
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
