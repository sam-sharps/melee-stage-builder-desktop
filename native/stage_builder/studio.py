#!/usr/bin/env python3
"""Stage Builder's bundled desktop companion. All player writes go to the native profile."""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import zipfile

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
CREATOR_INPUTS_NAME = "stage-builder-creator-inputs.zip"
SHARE_FILE = "Stage Builder Assets.msbpack"
INSTALL_RECEIPT = "installed-assets.json"
STARTER_FOLDER = Path("stage-editor/stages/sam_test")
STARTERS_SEEDED = ".starter-stages-seeded"
# Hash the original documents, not their names or parsed stage contents. A
# player may have edited a stage in place while keeping the same name and ID.
RETIRED_STARTERS = {
    "05_luigi_s_story": "775011616716072745da087bbe1def57b563e4f2d982a5cbac04e18a8e2ef060",
    "11_battlefield_new": "d70a70eb49c11df2a4b87843b486d5a6ad8dab0c700c7c0ad281b69a39f071d8",
}


# The native app starts Studio in Python isolated mode, before its workspace is
# extracted. The installer includes the same progress writer beside this script.
sys.path.insert(0, str(HERE if (HERE / "pack_progress.py").is_file() else HERE.parents[1] / "tools"))
from pack_progress import atomic_text, exclusive_file_lock


def _shipped_sample(path: Path, digest: str) -> bool:
    try:
        if not path.is_file() or path.resolve() != path.absolute() or path.stat().st_size > 65536:
            return False
        return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == digest
    except FileNotFoundError:
        return False  # A second Studio process finished the upgrade first.


def _retire_samples(root: Path, files: set[str]) -> None:
    """Upgrade an existing library once, leaving its active playable pack intact."""
    folder = root / STARTER_FOLDER
    seeds = root / "curated-seeds" / STARTER_FOLDER
    retired = {}
    for name, digest in RETIRED_STARTERS.items():
        seed = seeds / (name + ".json")
        if seed.relative_to(root).as_posix() in files:
            continue
        # Overlaid workspace ZIPs leave the previous release's seed files behind.
        if _shipped_sample(seed, digest):
            seed.unlink(missing_ok=True)
        retired["sam_test/" + name] = digest

    marker = root / STARTERS_SEEDED
    if not retired or marker.exists() or not (folder.is_dir() or (root.parent / INSTALL_RECEIPT).is_file()):
        return
    # Take the same lock as the native editor before touching any player
    # documents or selections.
    with (root.parent / ".studio-edits.lock").open("a+b") as lock, exclusive_file_lock(lock):
        if not marker.exists():
            _archive_unused_samples(root, retired)
            # A player may have moved or deleted the entire folder.
            atomic_text(marker, "1\n")


def _archive_unused_samples(root: Path, retired: dict[str, str]) -> None:
    library = root / "stage-editor/stages"
    starter = root / STARTER_FOLDER / ".stage-pack"
    manifest = {}
    try:
        for path in library.rglob(".stage-pack"):
            if path.resolve() != path.absolute():
                return  # Keep everything if we cannot establish which stages are in use.
            data = json.loads(path.read_bytes())
            if not isinstance(data, dict) or not isinstance(data.get("launch_stage_slug", ""), str):
                return
            for key in ("stage_order", "selected_stage_slugs"):
                values = data.get(key, [])
                if not isinstance(values, list) or not all(isinstance(slug, str) for slug in values):
                    return
            if path == starter:
                manifest = data
                continue
            for slug in list(retired):
                if (data.get("launch_stage_slug") == slug or slug in data.get("stage_order", [])
                        or slug in data.get("selected_stage_slugs", [])):
                    del retired[slug]
        for path in root.parent.glob(".stage-test-*/editor.json"):
            retired.pop(json.loads(path.read_bytes())["slug"], None)
    except (OSError, ValueError, KeyError, TypeError):
        return

    removed = set()
    backup = None
    for slug, digest in retired.items():
        path = library / (slug + ".json")
        icon = root / "stage-editor/stage-icons" / (slug.replace("/", "__") + ".png")
        if icon.exists() or not _shipped_sample(path, digest):
            continue
        if backup is None:
            backup = Path(tempfile.mkdtemp(prefix="retired-starter-stages-", dir=root.parent))
        path.rename(backup / path.name)
        removed.add(slug)
    if not removed or not manifest:
        return
    for key in ("stage_order", "selected_stage_slugs"):
        if isinstance(manifest.get(key), list):
            manifest[key] = [slug for slug in manifest[key] if slug not in removed]
    if manifest.get("launch_stage_slug") in removed:
        selected = manifest.get("selected_stage_slugs", manifest.get("stage_order"))
        manifest["launch_stage_slug"] = selected[0] if selected else ""
    atomic_text(starter, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")


def workspace(profile: Path) -> Path:
    override = os.environ.get("MELEE_STAGE_BUILDER_WORKSPACE")
    if override:
        root = Path(override).resolve(strict=True)
        if not (root / "stage-editor/server.py").is_file():
            raise ValueError("The configured Stage Builder workspace has no editor server.")
        return root
    root = profile / "studio-workspace"
    source = HERE / "workspace.zip"
    marker = root / ".studio-version"
    with source.open("rb") as handle:
        version = hashlib.file_digest(handle, "sha256").hexdigest()
    root.mkdir(exist_ok=True)
    # The asset check and the library start together after an update. Windows
    # refuses to read, replace or resolve a file that the other one is writing.
    with (profile / ".studio-workspace.lock").open("a+b") as lock, exclusive_file_lock(lock):
        if not marker.is_file() or marker.read_text() != version:
            _extract_workspace(root, source)
            atomic_text(marker, version)
    return root


def _extract_workspace(root: Path, source: Path) -> None:
    with zipfile.ZipFile(source) as archive:
        for name in archive.namelist():
            target = (root / name).resolve()
            if not target.is_relative_to(root.resolve()) or not name or archive.getinfo(name).is_dir():
                raise ValueError("The Studio workspace archive is invalid.")
            # Seed initial authoring documents once. App updates preserve local edits.
            if name.startswith("stage-editor/stages/") and target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as src, tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
                shutil.copyfileobj(src, out)
            os.replace(out.name, target)
        _retire_samples(root, set(archive.namelist()))


def parent_alive(pid: int) -> bool:
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 258
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def complete_assets(profile: Path) -> bool:
    path = profile / "asset-download-report.json"
    if not path.is_file():
        return False
    report = json.loads(path.read_bytes())
    return (report.get("complete") is True and report.get("verified") == 967
            and report.get("required_outputs") == 967 and not report.get("missing"))


def seed_curated(root: Path) -> None:
    seeds = root / "curated-seeds"
    if not seeds.is_dir():
        return
    marker = root / STARTERS_SEEDED
    starter = seeds / STARTER_FOLDER
    seeded = marker.exists()
    for source in seeds.rglob("*"):
        if seeded and source.is_relative_to(starter):
            continue
        dest = root / source.relative_to(seeds)
        if source.is_file() and not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                with dest.open("xb") as out, source.open("rb") as src:
                    shutil.copyfileobj(src, out)
            except FileExistsError:
                continue
    if not seeded and starter.is_dir():
        atomic_text(marker, "1\n")


def configure_library_catalog(api, root, profile, identity):
    version_file = root / ".studio-version"
    if version_file.is_file():
        version = version_file.read_text().strip()
        if re.fullmatch("[0-9a-f]{64}", version) and re.fullmatch("[0-9a-f]{64}", identity):
            api.installed_catalog_file = profile / "studio-cache" / f"library-{version}-{identity}.json"


def preview_stages(root: Path):
    """Read the pack's bundled names and pictures without consulting a partial download."""
    from tools.build_stage_iso import NEUTRAL_TEMPLATE_IDS, ORIGINAL_TOURNAMENT_SSS_ENTRIES
    from tools.meta_stage_compiler import _slug, _stable_u32
    selection = json.loads((root / "tools/curated_pack.json").read_bytes())
    catalog = json.loads((root / "stage-editor/external-stages/catalog.json").read_bytes())
    sources = catalog["sources"]
    photos = {}
    for path in sorted((HERE / "stage-photos").glob("*.auto.bmp")):
        photos.setdefault(path.name.partition("-")[0], path.name)
    cards = []

    def add(name, group, editor_id):
        key = f"{_stable_u32(_slug(editor_id, 'meta_stage')):08x}"
        cards.append({"name": name, "group": group, "photo": photos.get(key)})

    for slug in selection["stages"]:
        stage = json.loads((root / "curated-seeds/stage-editor/stages" / (slug + ".json")).read_bytes())
        add(stage["name"], "Custom stages", stage.get("id") or stage["name"])
    if selection["options"]["include_original_tournament_stages"]:
        for template_id, stage in zip(NEUTRAL_TEMPLATE_IDS, ORIGINAL_TOURNAMENT_SSS_ENTRIES, strict=True):
            add(stage["name"], "Melee originals", "neutral_template_" + template_id)
    included = set(selection["options"]["external_stage_ids"])
    for stage in catalog["stages"]:
        if stage["id"] in included:
            add(stage["name"], sources[stage["source"]]["display_name"], "external_template_" + stage["id"])
    return cards


def embedded_preview_handoff(root, profile, parent, view, ready):
    from tools.pack_progress import Progress
    from urllib.parse import quote

    if not isinstance(view, str) or not re.fullmatch(r"[0-9]{1,20}", view):
        raise ValueError("Reopen the stage library to edit or test a stage.")
    inbox = profile / f"studio-view-{parent}-{view}"
    if not inbox.is_dir() or inbox.is_symlink():
        raise ValueError("The stage library was closed.")

    def open_in_player(scratch, stage, mode="test"):
        if not ready():
            raise ValueError("The installed pack changed. Verify your assets and try again.")
        selection, identity = validate_install(root, profile, HERE / "recipes/curated.sbrecipe", Progress(None))
        if mode not in ("test", "edit", "play"):
            raise ValueError("Unknown stage editor mode.")
        fields = [scratch.name, selection, identity, quote(stage, safe="/"), mode]
        record = "\n".join(fields) + "\n"
        try:
            atomic_text(inbox / "launch.txt", record)
        except FileNotFoundError:
            raise ValueError("The stage library was closed.") from None

    return open_in_player


def stage_support(profile: Path, on: bool) -> tuple[int, str]:
    """Turn stage support in Melee Unlocked on or off for the installer and the uninstaller, without a workspace.

    Returns what they go by: 0 done, 3 if the player has to close the game first, else 1; and what to tell the player."""
    os.environ["MELEE_STAGE_BUILDER_UNLOCKED_PATCH"] = str(HERE / "stage-patch")
    archive = HERE / "workspace.zip"
    sys.path[:0] = [str(archive), str(archive / "stage-editor")]
    import unlocked_library
    import unlocked_patch
    if not on and not profile.is_dir():
        return 0, ""
    try:
        profile.mkdir(parents=True, exist_ok=True)
        unlocked_library.switch(profile, on)
    except unlocked_library.NotFound as error:
        return (1, str(error)) if on else (0, "")
    except unlocked_patch.GameOpen as error:
        return 3, str(error)
    except (OSError, ValueError) as error:
        return 1, str(error)
    return 0, ""


def serve(root: Path, profile: Path, parent: int, *, embedded=False) -> None:
    os.environ.setdefault("MELEE_STAGE_PHOTO_DEFAULTS", str(HERE / "stage-photos"))
    os.environ.setdefault("MELEE_STAGE_BUILDER_UNLOCKED_PATCH", str(HERE / "stage-patch"))
    sys.path[:0] = [str(path) for path in (root, root / "stage-editor") if str(path) not in sys.path]
    spec = importlib.util.spec_from_file_location("stage_studio_server", root / "stage-editor/server.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    import unlocked_library
    if sys.platform == "win32":
        threading.Thread(target=unlocked_library.keep, args=(profile,), daemon=True).start()
    # The launcher verifies this exact installation before giving the library write access.
    verified = profile / f"studio-verified-{parent}.txt"
    def ready():
        try:
            active, identity = verified.read_text().splitlines()
            return (active == (profile / "active-pack.txt").read_text().strip()
                    and re.fullmatch("[a-f0-9]{64}", identity) is not None
                    and json.loads((profile / INSTALL_RECEIPT).read_bytes())["profile_sha256"] == identity)
        except (OSError, ValueError, KeyError, TypeError):
            return False

    if embedded:
        module.WEB_API.playtest.owner = parent
        module.WEB_API.playtest.owner_alive = parent_alive
        module.WEB_API.playtest.prepare_handoff = lambda view: embedded_preview_handoff(root, profile, parent, view, ready)

    def load_fixed_catalog():
        receipt = json.loads((profile / INSTALL_RECEIPT).read_bytes())
        configure_library_catalog(module.WEB_API, root, profile, receipt["profile_sha256"])
        module.WEB_API.installed_catalog()

    def prepare():
        """The slow work, in the order the player is likely to need it."""
        while not ready():
            time.sleep(0.25)
        load_fixed_catalog()
        if embedded:
            from native_stage_files import prepare_recent
            import online_library
            prepare_recent(module, profile)
            online_library.start(module.WEB_API, profile, ready)

    class LocalHandler(module.StageEditorHandler):
        def parse_request(self):
            if not super().parse_request():
                return False
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host or self.headers.get("Origin") not in (None, "http://" + host):
                self.send_error(403)
                return False
            return True

        def do_GET(self):
            path = self.path.partition("?")[0]
            if path == "/setup/ready":
                self.send_json_response(200, {"ready": bool(ready())})
            elif path == "/setup/stages":
                self.send_json_response(200, {"stages": preview_stages(root)})
            elif path.startswith("/setup/photo/"):
                name = path.removeprefix("/setup/photo/")
                if re.fullmatch(r"[a-f0-9]{8}-[a-f0-9]{40}-00000000\.auto\.bmp", name):
                    self.serve_static_file(HERE / "stage-photos" / name, HERE / "stage-photos")
                else:
                    self.send_error(404)
            elif ready():
                if path == "/api/web/bootstrap" and module.WEB_API.installed_catalog_file is None:
                    load_fixed_catalog()
                super().do_GET()
            elif path in ("", "/", "/index.html"):
                self.serve_static_file(module.WEB_DIR / "pack-preview.html", module.WEB_DIR)
            elif path == "/styles/00-tokens.css":
                self.serve_static_file(module.WEB_DIR / "styles/00-tokens.css", module.WEB_DIR)
            elif path.startswith("/fonts/"):
                self.serve_static_file(module.WEB_DIR / path.lstrip("/"), module.WEB_DIR / "fonts")
            else:
                self.send_checking()

        def do_POST(self):
            if ready():
                super().do_POST()
            else:
                self.send_checking()

        def send_checking(self):
            """The launcher is still checking the assets, or a pack that was just chosen."""
            self.send_json_response(409, {"success": False, "error_code": "checking_assets",
                                          "error": "Finish asset setup to use this part of the library."})

        def send_cors_headers(self):
            self.send_header("Vary", "Origin")

    module.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    port = profile / f"studio-port-{parent}.txt"
    with module.StageEditorHTTPServer(("127.0.0.1", 0), LocalHandler) as httpd:
        httpd.timeout = 0.75
        atomic_text(port, str(httpd.server_port))
        # The launcher gives up on a library that does not answer, so nothing slow comes before this.
        threading.Thread(target=prepare, daemon=True).start()
        try:
            while parent_alive(parent):
                httpd.handle_request()
        finally:
            port.unlink(missing_ok=True)


def run(args, root: Path) -> str:
    if sys.platform == "win32":
        game = HERE.parent.parent / "melee.exe"
    elif sys.platform == "darwin":
        game = HERE.parents[2] / "MacOS/melee"
    else:
        game = HERE.parent.parent / "melee"
    if game.is_file():
        os.environ["MELEE_STAGE_BUILDER_GAME"] = str(game)
    retail_config = args.profile / "retail-iso.txt"
    retail = retail_config.read_text(encoding="utf-8").strip() if retail_config.exists() else ""
    if retail:
        os.environ["MELEE_STAGE_BUILDER_ISO"] = retail
    recipe = Path(os.environ.get("MELEE_STAGE_BUILDER_RECIPE", HERE / "recipes/stock.sbrecipe"))
    os.environ["MELEE_STAGE_BUILDER_RECIPE"] = str(recipe)
    curated = HERE / "recipes/curated.sbrecipe"
    if curated.is_file():
        os.environ["MELEE_STAGE_BUILDER_CURATED_RECIPE"] = str(curated)
    for name, setting in (("console-stock.sbrecipe", "MELEE_STAGE_BUILDER_CONSOLE_RECIPE"),
                          ("console-curated.sbrecipe", "MELEE_STAGE_BUILDER_CURATED_CONSOLE_RECIPE")):
        console_recipe = HERE / "recipes" / name
        if console_recipe.is_file():
            os.environ[setting] = str(console_recipe)
    if args.action == "serve":
        serve(root, args.profile, args.parent, embedded=getattr(args, "embedded", False))
        return ""
    sys.path[:0] = [str(path) for path in (root, root / "stage-editor") if str(path) not in sys.path]
    from tools import asset_pack, prepare_player_pack
    from tools.ensure_meta_bundle_capacity import source_pack_build_lock
    from tools.pack_progress import Progress

    profile = args.profile
    progress_path = profile / f"studio-action-{args.parent}.txt"
    progress = Progress(progress_path)
    verified = profile / f"studio-verified-{args.parent}.txt"
    with (profile / ".assets-setup.lock").open("a+b") as lock, exclusive_file_lock(lock):
        verified.unlink(missing_ok=True)
        if args.action == "verify-assets":
            selection, identity = validate_install(root, profile, curated, progress)
            atomic_text(verified, f"{selection}\n{identity}\n")
            return "Stage pack ready."
        if not curated.is_file():
            raise ValueError("This app is missing its stage pack recipe. Install a fresh copy of the app.")
        progress.update("Checking your Melee ISO", "Looking for a verified US 1.02 disc")
        iso = find_retail_iso(args.iso, retail, prepare_player_pack.verify_retail)
        os.environ["MELEE_STAGE_BUILDER_ISO"] = str(iso)
        atomic_text(retail_config, str(iso))
        # Keep the last files recoverable; an interrupted attempt cannot authorize play.
        (profile / INSTALL_RECEIPT).unlink(missing_ok=True)
        managed = profile / SHARE_FILE
        with tempfile.TemporaryDirectory(prefix=".install-assets-", dir=profile) as tmp:
            staged = Path(tmp) / SHARE_FILE
            if args.pack:
                if args.pack.suffix.lower() != ".msbpack" or not args.pack.is_file():
                    raise ValueError("Choose a Stage Builder .msbpack file.")
                progress.update("Opening asset pack", args.pack.name)
                shutil.copyfile(args.pack, staged)
                identity = asset_pack.import_pack(staged, root, progress=progress)
                receipt = {"schema": "melee.pack-build/v1", "profile_sha256": identity,
                           "required_outputs": 967, "verified": 967, "complete": True,
                           "playable_ready": True, "missing": []}
                atomic_text(profile / "asset-download-report.json", json.dumps(receipt) + "\n")
            else:
                progress.update("Checking bundled stage artwork and patches")
                result = get_assets(root, profile, str(iso), args.input_dir, progress_file=progress_path)
                receipt = json.loads((profile / "asset-download-report.json").read_bytes())
                if not complete_assets(profile):
                    progress.update(result, "Retry setup or open a complete asset pack.", state="error",
                                    issues=asset_issues(receipt))
                    raise ValueError(result)
                identity = asset_pack.export_pack(root, staged, progress=progress)
            seed_curated(root)
            progress.update("Installing stages for local and online play")
            import native_library
            import server
            with source_pack_build_lock():
                native_library.build_player_pack(server, {"stages": []}, profile, activate=True, curated_preset=True)
            progress.update("Checking installed stages")
            selection = check_active(profile, curated, identity)
            # Prepare the read-only component catalog during the one-time install.
            # Player-made packs, stages, stage photos and edits are always read live.
            if (root / ".studio-version").is_file():
                progress.update("Preparing the stage library")
                configure_library_catalog(server.WEB_API, root, profile, identity)
                server.WEB_API.installed_catalog()
            pack_sha256 = prepare_player_pack.file_digest(staged)
            os.replace(staged, managed)
            atomic_text(profile / INSTALL_RECEIPT, json.dumps({
                "schema": "melee.complete-assets/v1", "profile_sha256": identity, "share_sha256": pack_sha256
            }) + "\n")
            atomic_text(verified, f"{selection}\n{identity}\n")
    message = "All assets are ready. Choose Stage builder, Play locally or Play online."
    progress.update(message, state="ready")
    return message


def check_active(profile, recipe, identity, verified=None):
    from native.stage_builder.package_data import asset_identity
    from tools.asset_pack import VerifiedFiles
    from tools import prepare_player_pack as player

    pointer = profile / "active-pack.txt"
    selection = pointer.read_text(encoding="utf-8").strip() if pointer.is_file() else ""
    if not re.fullmatch(r"packs/[0-9a-f]{64}", selection):
        raise ValueError("Choose Get assets or open a complete asset pack to install the stages.")
    active = profile / selection
    receipt = active / "pack.json"
    if (active.parent.is_symlink() or active.is_symlink() or not receipt.is_file() or receipt.is_symlink()
            or player.file_digest(receipt) != active.name):
        raise ValueError("The installed stage pack receipt changed. Open the asset pack again.")
    info = json.loads(receipt.read_bytes())
    files = info.get("files", {})
    if (info.get("format") != player.CURATED_PROFILE or info.get("asset_profile_sha256") != identity
            or info.get("recipe_sha256") != player.file_digest(recipe)
            or not {"game.iso", "stage-builder.nmsb", "stage-builder.nmsb.json", "catalog.json"} <= files.keys()):
        raise ValueError("This stage selection needs the complete asset pack. Open the asset pack again.")
    # The same verified disc identity gates direct launches, local play and netplay.
    # Read its expected SHA-1 from the data that will actually be loaded by the game.
    verified = verified or VerifiedFiles()
    data = active / "stage-builder.nmsb"
    if (data.resolve() != data or not verified.matches(data, files["stage-builder.nmsb"])
            or data.stat().st_size > 32 * 1024 * 1024):
        raise ValueError("Missing or changed installed stage file: stage-builder.nmsb. Open the asset pack again.")
    disc = asset_identity(data.read_bytes())
    for name, digest in files.items():
        path = active / name
        if (not path.is_relative_to(active) or path.resolve() != path or
                not verified.matches(path, digest, disc["bytes"] if name == "game.iso" else None,
                                     disc["sha1"] if name == "game.iso" else None)):
            raise ValueError(f"Missing or changed installed stage file: {name}. Open the asset pack again.")
    if pointer.read_text(encoding="utf-8").strip() != selection:
        raise ValueError("The selected stage pack changed during verification. Try again.")
    return selection


def validate_install(root, profile, recipe, progress):
    from tools import asset_pack, prepare_player_pack

    installed = profile / INSTALL_RECEIPT
    if not installed.is_file() or not complete_assets(profile):
        raise ValueError("A complete asset pack is required. Choose Get assets or Open asset pack.")
    info = json.loads(installed.read_bytes())
    managed = profile / SHARE_FILE
    progress.update("Checking your installed asset pack", managed.name)
    if managed.is_symlink() or not managed.is_file():
        raise ValueError(f"Missing asset pack: {SHARE_FILE}. Open the asset pack again.")
    verified = asset_pack.VerifiedFiles(profile / ".verified-files-v1.json")
    if not verified.matches(managed, info.get("share_sha256")):
        # Identify the offending asset when possible, even if the file was replaced.
        asset_pack.verify_pack(managed, root, progress=progress)
        raise ValueError("The asset pack on disk changed. Open the asset pack again.")
    identity = asset_pack.verify_workspace(root, progress=progress, verified=verified)
    if info.get("schema") != "melee.complete-assets/v1" or identity != info.get("profile_sha256"):
        raise ValueError("This asset pack belongs to another version of the app.")
    progress.update("Checking installed stages")
    selection = check_active(profile, recipe, identity, verified)
    verified.save()
    return selection, identity


class ChooseRetailISO(ValueError):
    """Signal the native file chooser after a missing or unusable Slippi setting."""


def slippi_iso_paths():
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    # Slippi Launcher's electron-settings filename is Settings (without an extension).
    for folder in ("Slippi Launcher", "slippi-launcher"):
        settings = base / folder / "Settings"
        try:
            if settings.stat().st_size > 4 * 1024 * 1024:
                continue
            raw = json.loads(settings.read_bytes())
            value = raw["settings"]["isoPath"]
            if isinstance(value, str) and Path(value).is_absolute():
                yield Path(value)
        except (OSError, ValueError, KeyError, TypeError):
            continue


def find_retail_iso(chosen, remembered, verify):
    if chosen:
        verify(chosen)
        return chosen.resolve(strict=True)
    candidates = ([Path(remembered)] if remembered else []) + list(slippi_iso_paths())
    for path in dict.fromkeys(candidates):
        try:
            if path.is_absolute() and path.is_file():
                verify(path)
                return path.resolve(strict=True)
        except (OSError, ValueError):
            continue
    raise ChooseRetailISO("Choose your unmodified US Melee 1.02 ISO to continue setup.")


def stock_transaction(profile: Path, plan: dict) -> None:
    for key in ("revision", "history"):
        if len(plan[key]) != 32 or any(c not in "0123456789abcdef" for c in plan[key]):
            raise ValueError("Stock upgrade journal has an invalid identifier.")
    current = profile / "player-pack"
    pending = profile / (".stock-ready-" + plan["revision"])
    archive = profile / "packs" / plan["history"]
    if any(p.is_symlink() for p in (current, pending, archive, archive.parent)):
        raise ValueError("The stock upgrade paths must be ordinary local folders.")
    journal = profile / ".stock-upgrade.json"
    # A pending directory is only scheduled after the stock compiler has
    # published its verified pack receipt. Keep both packs if recovery is ambiguous.
    if current.is_dir() and (current / "pack.json").is_file():
        if hashlib.sha256((current / "pack.json").read_bytes()).hexdigest() == plan["new_receipt"]:
            journal.unlink(missing_ok=True)
            return
    if not pending.is_dir():
        if archive.is_dir() and not current.exists():
            archive.rename(current)
        raise ValueError("The pending stock pack is missing. Your previous pack has been preserved.")
    if hashlib.sha256((pending / "pack.json").read_bytes()).hexdigest() != plan["new_receipt"]:
        raise ValueError("The pending stock pack receipt has changed.")
    archive.parent.mkdir(exist_ok=True)
    if current.exists():
        if archive.exists() or hashlib.sha256((current / "pack.json").read_bytes()).hexdigest() != plan["old_receipt"]:
            raise ValueError("Existing stock pack changed during upgrade. Both versions are preserved.")
        current.rename(archive)
    try:
        pending.rename(current)
    except BaseException:
        if archive.exists() and not current.exists():
            archive.rename(current)
        raise
    journal.unlink(missing_ok=True)


def install_stock(root: Path, profile: Path, iso: Path, recipe: Path) -> None:
    sys.path.insert(0, str(root))
    from tools import prepare_player_pack as player

    current = profile / "player-pack"
    journal = profile / ".stock-upgrade.json"
    with (profile / ".stock-setup.lock").open("a+b") as lock, exclusive_file_lock(lock):
        if journal.is_file():
            stock_transaction(profile, json.loads(journal.read_text()))
        if current.is_symlink():
            raise ValueError("Choose a regular stock pack folder.")
        if not current.exists() or not any(current.iterdir()):
            player.prepare(iso, recipe, current, source_root=root)
            return
        receipt = current / "pack.json"
        if not receipt.is_file():
            raise ValueError("The existing player-pack folder is unrelated. Move it aside and select Set up game again.")
        installed = json.loads(receipt.read_text())
        if installed.get("format") != player.PROFILE:
            raise ValueError("The existing player-pack is unrelated and has been preserved.")
        compiler = hashlib.sha256()
        for path in player.compiler_sources():
            compiler.update(path.encode() + b"\0" + bytes.fromhex(player.file_digest(root / path)))
        inputs = installed.get("inputs", {})
        if (inputs.get("recipe_sha256") == player.file_digest(recipe) and
                inputs.get("compiler_sha256") == compiler.hexdigest() and
                player.output_files(current) == installed.get("files")):
            player.verify_retail(iso)
            return
        revision = uuid.uuid4().hex
        fresh = profile / (".stock-ready-" + revision)
        player.prepare(iso, recipe, fresh, source_root=root)
        plan = {"revision": revision, "history": uuid.uuid4().hex,
                "old_receipt": player.file_digest(receipt), "new_receipt": player.file_digest(fresh / "pack.json")}
        atomic_text(journal, json.dumps(plan))
        stock_transaction(profile, plan)


def bundled_input_args() -> list[str]:
    receipt = HERE / "studio.json"
    if not receipt.is_file():
        return []
    directory = HERE / "pack-inputs"
    options = []
    for name, expected in json.loads(receipt.read_bytes())["files"].items():
        if not name.startswith("pack-inputs/"):
            continue
        source = HERE / name
        if source.parent != directory or source.is_symlink() or not source.is_file():
            raise ValueError(f"Bundled input {name} is missing or invalid. Extract a fresh copy of the app.")
        with source.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"Bundled input {name} has changed. Extract a fresh copy of the app.")
        if source.name == CREATOR_INPUTS_NAME:
            options.extend(["--creator-inputs", str(source)])
        elif "--input-dir" not in options:
            options.extend(["--input-dir", str(directory)])
    return options


def get_assets(root: Path, profile: Path, retail: str, input_dir: Path | None, *, progress_file: Path | None = None) -> str:
    sys.path.insert(0, str(root / "tools"))
    import creator_inputs
    import pack_tools
    from tools.pack_progress import Progress
    progress = Progress(progress_file)

    report = profile / "asset-download-report.json"
    # Each attempt gets a fresh report destination. A previous full or partial
    # receipt cannot be mistaken for a command that failed before writing one.
    try:
        bundled = bundled_input_args()
        sources_file = profile / "asset-inputs.json"
        sources = json.loads(sources_file.read_text()) if sources_file.is_file() else {"folders": [], "collections": []}
        if input_dir:
            folder = input_dir.resolve(strict=True)
            if not folder.is_dir():
                raise ValueError("Choose a folder containing creator downloads.")
            candidate = folder / CREATOR_INPUTS_NAME
            if candidate.is_file():
                with creator_inputs.verified_inputs(candidate):
                    cache = profile / "asset-cache/creator-inputs"
                    cache.mkdir(parents=True, exist_ok=True)
                    with candidate.open("rb") as src:
                        fingerprint = hashlib.file_digest(src, "sha256").hexdigest()
                    saved = cache / (fingerprint + ".zip")
                    if not saved.exists():
                        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp, candidate.open("rb") as src:
                            shutil.copyfileobj(src, tmp)
                        Path(tmp.name).replace(saved)
                if str(saved) not in sources["collections"]:
                    sources["collections"].append(str(saved))
            if str(folder) not in sources["folders"]:
                sources["folders"].append(str(folder))
            atomic_text(sources_file, json.dumps(sources, indent=2))
        tool_dir = profile / "creator-tools"
        tool_receipt = profile / "creator-tools.json"
        playable_retry = complete_assets(profile)
        if playable_retry:
            # The downloader checks the actual files and prepares only tools it needs.
            # The downloader prepares only the tools needed for a retry.
            tool_report = json.loads(tool_receipt.read_bytes()) if tool_receipt.is_file() else {"ready": {}, "issues": {}}
            installed = {}
            executable = pack_tools.existing_yt_dlp(tool_dir)
            if executable:
                installed["yt-dlp"] = executable
            tool_report["ready"].pop("yt-dlp", None)
            tool_report["ready"].update(installed)
            tool_report.pop("optional", None)
        else:
            progress.update("Checking tools for stages and music")
            options = {"progress": progress} if progress_file else {}
            installed, issues = pack_tools.prepare(tool_dir, pack_tools.player_tool_groups(root), **options)
            tool_report = {"ready": installed, "issues": issues}
        atomic_text(tool_receipt, json.dumps(tool_report, indent=2))
        with tempfile.TemporaryDirectory(dir=profile, prefix=".asset-result-") as temp:
            fresh = Path(temp) / "receipt.json"
            command = [sys.executable, "-B", str(root / "tools/download_pack.py"), "--iso", retail, "--separate-iso",
                       "--cache", str(profile / "asset-cache"), "--output", str(root), "--report", str(fresh), *bundled]
            if progress_file:
                command.extend(["--progress-file", str(progress_file)])
            if playable_retry:
                command.extend(["--tool-dir", str(tool_dir)])
            for folder in sources["folders"]:
                if Path(folder).is_dir():
                    command.extend(["--input-dir", folder])
            for collection in sources["collections"]:
                if Path(collection).is_file():
                    command.extend(["--creator-inputs", collection])
            progress.update("Checking bundled and cached assets")
            completed = subprocess.run(command, cwd=root, env=pack_tools.environment(installed), stdout=sys.stdout, stderr=sys.stderr)
            if not fresh.is_file():
                if progress_file and progress_file.is_file():
                    previous = progress_file.read_text(encoding="utf-8").splitlines()
                    if len(previous) >= 6 and previous[1] == "error":
                        raise RuntimeError(previous[5] or previous[0])
                raise RuntimeError("The downloader stopped before writing its receipt. See studio-action.log.")
            outcome = json.loads(fresh.read_text())
            if completed.returncode > 1 or completed.returncode < 0:
                raise RuntimeError("The downloader stopped. See studio-action.log.")
            if tool_report.get("issues"):
                outcome["tool_issues"] = tool_report["issues"]
                atomic_text(fresh, json.dumps(outcome, indent=2))
            os.replace(fresh, report)
    except Exception as error:
        atomic_text(report, json.dumps({"schema": "melee.stage-builder.asset-attempt/v1", "complete": False,
                                        "playable_ready": False, "error": str(error)}, indent=2))
        raise
    if complete_assets(profile):
        seed_curated(root)
    return asset_status(outcome)


def asset_status(report):
    count = report.get("verified", len(report.get("outputs", {})))
    total = report.get("required_outputs", count)
    verified = f"{count} of {total} assets verified."
    if report.get("complete") and count == total:
        return verified
    required = max(len(report.get("missing", [])), total - count)
    label = "file" if required == 1 else "files"
    return f"{verified} {required} required {label} missing."


def asset_issues(report):
    """Present the actual failed inputs, retaining detailed paths in the JSON receipt."""
    inputs = report.get("missing_inputs", {})
    required = {row["sha256"] for row in report.get("missing", [])
                if isinstance(row, dict) and row.get("sha256")}
    details = []
    for field, default_kind in (("issues", "Download"), ("tool_issues", "Tool"), ("warnings", "Required")):
        for key, reason in report.get(field, {}).items():
            entry = inputs.get(key, {})
            label = entry.get("filename") or key
            if entry.get("source"):
                label = f"{entry['source']} · {label}"
            if "[WinError 10054]" in reason or "[Errno 54] Connection reset" in reason:
                reason = re.sub(r"<urlopen error \[(?:WinError 10054|Errno 54)\][^>]+>", "connection reset by server", reason)
            if "yt-dlp is unavailable" in reason and "track unavailable:" in reason:
                label = reason.split(" — track unavailable:", 1)[0]
                reason = "Retry the recording downloader or import the matching WebM."
            reason = reason.replace("via --input-dir", "with Import asset folder").replace("with --input-dir", "with Import asset folder")
            kind = default_kind
            if field == "issues" and entry.get("hashes", {}).get("sha256") in required:
                kind = "Required"
            details.append(f"{kind}: {label} — {reason}")
    if not details:
        for entry in report.get("missing", []):
            if isinstance(entry, dict):
                details.append(f"Required: {entry['path']}")
    return details


def previous_setup(profile):
    """Restore a failed older profile's receipt without overwriting newer feedback."""
    target = profile / "studio-last-setup.txt"
    receipt = profile / "asset-download-report.json"
    if not receipt.is_file() or (profile / INSTALL_RECEIPT).is_file():
        return
    previous = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
    if previous and (len(previous) < 2 or previous[1] not in ("warning", "ready")):
        return
    report = json.loads(receipt.read_bytes())
    if report.get("error"):
        title = "Previous setup failed."
        issues = ["Required: " + str(report["error"])]
    elif "required_outputs" in report and report.get("missing"):
        title, issues = asset_status(report), asset_issues(report)
    elif report.get("complete"):
        title = "Install your complete asset pack to play."
        issues = ["Open asset pack or choose Get assets to check the previous installation."]
    else:
        return
    fields = [title, "error", 0, 0, "", "Retry setup or open a complete asset pack.", *issues]
    atomic_text(target, "\n".join(" ".join(str(x).split()) for x in fields) + "\n")



def finish_status(status, message, code):
    # Keep the downloader's named files and causes. Crashes before a receipt
    # exists still get a terminal state with the last active phase or file.
    old = status.read_text(encoding="utf-8").splitlines()
    state = old[1] if len(old) > 1 else ""
    if code == 2:
        fields = [message, "choose_iso", 0, 0, "", ""]
    elif code == 1 and state != "error":
        detail = message.removeprefix("Setup failed. ")
        item = old[5] if len(old) > 5 and old[5] else (old[0] if old else "")
        fields = [message, "error", 0, 0, "", item, f"Required: {detail}", *old[6:]]
    elif code == 0 and state not in {"ready", "warning"}:
        fields = [message, "ready", 0, 0, "", ""]
    else:
        fields = old
    snapshot = "\n".join(" ".join(str(x).split()) for x in fields) + "\n"
    atomic_text(status, snapshot)
    if code != 2:
        atomic_text(status.with_name("studio-last-setup.txt"), snapshot)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["serve", "prepare", "assets", "previous-setup", "verify-assets", "verify-session",
                                           "stage-support-on", "stage-support-off"])
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--parent", type=int, default=0)
    parser.add_argument("--embedded", action="store_true")
    parser.add_argument("--iso", type=Path)
    parser.add_argument("--input-dir", type=Path)
    parser.add_argument("--pack", type=Path)
    parser.add_argument("--message", type=Path, help="Where stage-support writes what to tell the player")
    args = parser.parse_args(argv)
    if args.action.startswith("stage-support-"):
        code, message = stage_support(args.profile.resolve(), args.action.endswith("on"))
        if args.message:
            args.message.write_text(message, encoding="utf-8")
        return code
    if args.parent <= 0:
        parser.error("parent must be a live native process ID")
    args.profile = args.profile.resolve()
    if args.action == "previous-setup":
        # Migration is read-only apart from its first saved summary. Do not
        # open the action log, touch the active job's file or unpack the app.
        try:
            previous_setup(args.profile)
        except (OSError, ValueError, KeyError, TypeError):
            return 1
        return 0
    args.profile.mkdir(parents=True, exist_ok=True)
    os.environ["MELEE_USER_DIR"] = str(args.profile)
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    if args.action == "verify-session":
        # One private pair of process pipes per native Home window. Idle workers
        # block on stdin and exit on EOF, including when the game is terminated.
        reply = sys.stdout.buffer
        args.action = "verify-assets"
        status = args.profile / f"studio-action-{args.parent}.txt"
        while sys.stdin.buffer.read(1) == b"V":
            try:
                message = run(args, workspace(args.profile))
                code = 0
            except Exception as error:
                message, code = f"Setup failed. {error}", 1
            finish_status(status, message, code)
            reply.write(b"0" if code else b"1")
            reply.flush()
        return 0
    log = args.profile / ("studio-server.log" if args.action == "serve" else "studio-action.log")
    with log.open("w", encoding="utf-8", buffering=1) as stream, contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
        # Tools launch subprocesses for isolation. Route their real file descriptors
        # too, including on Windows where the GUI interpreter has no console.
        for fd in (1, 2):
            os.dup2(stream.fileno(), fd)
        code = 0
        status = args.profile / f"studio-action-{args.parent}.txt"
        if args.action != "serve":
            atomic_text(status, "Opening your setup workspace…\nworking\n0\n0\n\n\n")
        try:
            message = run(args, workspace(args.profile))
        except ChooseRetailISO as error:
            message = str(error)
            code = 2
        except Exception as error:
            traceback.print_exc()
            detail = str(error) if not isinstance(error, subprocess.CalledProcessError) else "See studio-action.log for the tool's error."
            message = f"Setup failed. {detail}"
            code = 1
        if args.action != "serve":
            finish_status(status, message, code)
        return code


if __name__ == "__main__":
    raise SystemExit(main())
