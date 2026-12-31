#!/usr/bin/env -S uv run python
"""HTTP server for the active stage builder web UI."""

from __future__ import annotations

import http.server
import base64
import binascii
import io
import json
import hashlib
import os
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from copy import deepcopy
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import unquote

try:
    from PIL import Image, ImageOps
except Exception:  # pragma: no cover - thumbnails are a UI convenience
    Image = ImageOps = None


ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = Path(__file__).resolve().parent
WEB_DIR = SERVER_DIR / "web"
INGAME_EDITOR_PROTOTYPE_DIR = SERVER_DIR / "in-game-editor-prototype"
OUTPUT_DIR = SERVER_DIR / "output"
STAGES_DIR = SERVER_DIR / "stages"
STAGE_PACK_MANIFEST_FILENAME = ".stage-pack"
STAGE_PACK_SCHEMA = "melee.stage_pack/v1"
STAGE_LIBRARY_MANIFEST_FILENAME = ".stage-library"
STAGE_LIBRARY_SCHEMA = "melee.stage_library/v1"
STAGE_LIBRARY_PURPOSES = frozenset({"user", "test", "reference"})
CANONICAL_STAGE_DIR = STAGES_DIR / "meta_stage_test_suite"
DEFAULT_BATTLEFIELD_STAGE = CANONICAL_STAGE_DIR / "13_battlefield_original.json"
# Pinned inputs supplied by the asset pack. Library changes write and remove
# only the generated or custom icons in the two directories below.
THUMBNAILS_DIR = SERVER_DIR / "thumbnails"
GENERATED_STAGE_ICONS_DIR = SERVER_DIR / "generated-stage-icons"
STAGE_ICONS_DIR = SERVER_DIR / "stage-icons"
MAX_STAGE_ICON_UPLOAD_BYTES = 8 * 1024 * 1024
COMPONENT_ASSETS_DIR = SERVER_DIR / "components" / "assets"
COMPONENT_MANIFESTS_DIR = SERVER_DIR / "components" / "manifests"
CURRENT_STAGE_JSON = OUTPUT_DIR / "current_stage.json"
CURRENT_STAGE_DAT = OUTPUT_DIR / "current_stage.dat"
CURRENT_STAGE_ISO = OUTPUT_DIR / "CustomMelee.iso"
CURRENT_STAGE_MANIFEST = OUTPUT_DIR / "CustomMelee.iso.manifest.json"
CURRENT_STAGE_LAUNCH_RECEIPT = OUTPUT_DIR / "CustomMelee.launch-receipt.json"
TOURNAMENT_DAT_DIR = OUTPUT_DIR / "tournament"
PACKAGE_DAT_DIR = OUTPUT_DIR / "package"
PACKAGE_STAGE_ISO = PACKAGE_DAT_DIR / "stage_builder_package.iso"
PACKAGE_STAGE_MANIFEST = PACKAGE_DAT_DIR / "stage_builder_package.iso.manifest.json"
PACKAGE_STAGE_LAUNCH_RECEIPT = PACKAGE_DAT_DIR / "stage_builder_package.launch-receipt.json"
META_STAGE_OUTPUT_DIR = OUTPUT_DIR / "meta-stage"
META_STAGE_BUNDLE = META_STAGE_OUTPUT_DIR / "meta_stage_bundle.grcb"
META_STAGE_BUNDLE_SUMMARY = META_STAGE_BUNDLE.with_suffix(META_STAGE_BUNDLE.suffix + ".summary.json")
META_STAGE_BUILD_SUMMARY = META_STAGE_OUTPUT_DIR / "meta_stage_build.summary.json"
META_STAGE_VISUAL_DAT_DIR = META_STAGE_OUTPUT_DIR / "visual-archives"
META_STAGE_RUNTIME_ISO = ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso"
META_STAGE_RUNTIME_OFFSETS = ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso.offsets.json"
META_STAGE_RUNTIME_MANIFEST = ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso.manifest.json"
META_STAGE_RUNTIME_PACKAGE_SUMMARY = (
    ROOT / ".runtime/artifacts/meta_stage_decomp_main_dol.iso.package-summary.json"
)
META_STAGE_PREVIEW_OUTPUT_DIR = ROOT / ".runtime/artifacts/meta-stage-editor-preview"
META_STAGE_PREVIEW_SCENARIO_DIR = META_STAGE_PREVIEW_OUTPUT_DIR / "scenarios"
META_STAGE_PREVIEW_SCREENSHOT_DIR = META_STAGE_PREVIEW_OUTPUT_DIR / "screenshots"
META_STAGE_PREVIEW_RECEIPT = META_STAGE_PREVIEW_OUTPUT_DIR / "launch_receipt.json"
MUSIC_PREVIEW_CACHE_DIR = ROOT / ".runtime/music-previews"
RUNTIME_EDITOR_CARD_PATH = (
    ROOT / ".runtime/dolphin-user/GC/USA/Card A/01-GALE-MeleeStageBuilder.gci"
)
RUNTIME_EDITOR_CARD_BACKUP_DIR = ROOT / ".runtime/artifacts/memory-card-backups"
META_STAGE_PREVIEW_TIMEOUT_SECONDS = int(os.environ.get("STAGE_EDITOR_META_PREVIEW_TIMEOUT", "900"))
RAW_DIR = ROOT / ".runtime/stage-builder/raw"
PROOF_SCENARIO = ROOT / "tools/scenarios/legacy_single_stage_video_probe.json"
TOURNAMENT_PROOF_SCENARIO = ROOT / "tools/scenarios/stage_builder_tournament_first_slot_video_probe.json"
PACKAGE_PROOF_OUTPUT_DIR = ROOT / ".runtime/artifacts/stage-package-visual-probe/editor-package-preview"
PACKAGE_PROOF_SCENARIO_DIR = ROOT / ".runtime/scenarios/stage-package-visual-probe-editor-package-preview"
PACKAGE_PROOF_TIMEOUT_SECONDS = 260
DOLPHIN_AGENT = ROOT / "tools/dolphin_agent.py"
DEFAULT_DOLPHIN_BINARY = ROOT / "dolphin-emu/build-agent/Binaries/dolphin-emu-nogui"
LAUNCH_RECEIPT_SCHEMA = "melee.stage_builder.launch_receipt/v1"
AUTHORING_CAPABILITIES_SCHEMA = "melee.stage_builder.authoring_capabilities/v1"
EDITOR_V2_API_VERSION = 2
PORT = int(os.environ.get("STAGE_EDITOR_PORT", "8080"))


def meta_stage_visual_builder_source_paths() -> list[Path]:
    """Return implementation files whose contents affect a runtime ISO build."""
    tool_sources = (
        ROOT / "tools/build_decomp_iso.py",
        ROOT / "tools/build_meta_stage_runtime_actions.py",
        ROOT / "tools/build_stage_iso.py",
        ROOT / "tools/custom_sss_layout.py",
        ROOT / "tools/external_stage_catalog.py",
        ROOT / "tools/stage_skin_catalog.py",
        ROOT / "tools/stage_folders.py",
        ROOT / "tools/ensure_meta_bundle_capacity.py",
        ROOT / "tools/meta_stage_compiler.py",
        ROOT / "tools/music_catalog.py",
        ROOT / "tools/generate_ingame_music_catalog.py",
        ROOT / "tools/stage_icon_renderer.py",
    )
    external_stage_sources = tuple(
        path for path in (SERVER_DIR / "external-stages").rglob("*") if path.is_file()
    )
    shared_external_sources = tuple(
        path
        for path in (SERVER_DIR / "components/assets/akaneia_hyrule64").rglob("*")
        if path.is_file()
    )
    return sorted(
        (
            path.resolve()
            for path in (
                *SERVER_DIR.glob("*.py"),
                *tool_sources,
                *external_stage_sources,
                *shared_external_sources,
            )
        ),
        key=str,
    )

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SERVER_DIR))

from tools import build_decomp_iso, build_meta_stage, build_stage_iso, build_meta_stage_runtime_actions, desktop_dolphin, external_stage_catalog, ingame_edit_card, meta_stage_compiler, music_catalog  # noqa: E402
from tools import stage_folders  # noqa: E402
if sys.platform != "win32":
    from tools import dolphin_agent  # noqa: E402
else:
    dolphin_agent = None
    os.environ.setdefault(build_decomp_iso.OUTPUT_GAME_ID_ENV_VAR, desktop_dolphin.WINDOWS_GAME_ID)
from tools import palette_package_migration, stage_test_launch  # noqa: E402
from tools.ensure_meta_bundle_capacity import serialized_source_pack_build  # noqa: E402
from tools.stage_icon_renderer import (  # noqa: E402
    STAGE_ICON_HEIGHT,
    STAGE_ICON_RENDER_VERSION,
    STAGE_ICON_WIDTH,
    render_stage_icon,
)
from tools import run_meta_stage_runtime_catalog  # noqa: E402
from authoring_validation import (  # noqa: E402
    StageAuthoringValidationError,
    SUPPORTED_TRACTION_LEVELS,
    stage_authoring_error_payload,
    validate_stage_authoring,
)
from stage_components import (  # noqa: E402
    RUNTIME_EDITOR_DEFAULT_PALETTE_COMPONENT_IDS,
    component_definitions,
    normalize_stage_components,
)
from editor_format import convert_editor_json, is_editor_format  # noqa: E402
import stage_patcher  # noqa: E402
from stage_templates import (  # noqa: E402
    STAGE_ENVIRONMENT_SCHEMA,
    STAGE_TEMPLATE_SPECS,
    supported_stage_ids,
)
import web_api  # noqa: E402

ORIGINAL_TOURNAMENT_STAGE_COUNT = len(
    build_stage_iso.ORIGINAL_TOURNAMENT_SSS_ENTRIES
)
RUNTIME_EDITOR_CARD_WRITE_LOCK = threading.Lock()
# Pack membership, filenames and icons share a library across HTTP request threads.
# Higher-level operations (such as duplicating a stage) call other writers.
STAGE_LIBRARY_WRITE_LOCK = threading.RLock()
# Web build jobs attach a per-thread sink; the classic endpoints run without
# one, so build_progress() is a no-op for them.
BUILD_PROGRESS = threading.local()


def build_progress(phase: str, message: str = "") -> None:
    """Report a natural build step to an attached web build job, if any."""
    sink = getattr(BUILD_PROGRESS, "sink", None)
    if sink is not None:
        sink(phase, message)


def meta_stage_visual_icon_source_paths(stage_json_paths: list[Path]) -> list[Path]:
    """Resolve intentional artwork inputs; in-game geometry previews need no bitmap."""

    paths: list[Path] = []
    for stage_json in stage_json_paths:
        stage_data = json.loads(stage_json.read_bytes())
        if not isinstance(stage_data, dict):
            raise RuntimeError(f"Stage JSON must contain an object: {stage_json}")
        icon_path = build_stage_iso.resolve_stage_bundled_thumbnail_path(stage_json, stage_data)
        if icon_path is not None:
            paths.append(icon_path.resolve())
    return paths


def deterministic_file_manifest(path: Path) -> dict:
    """Return a file manifest stable enough to compare as a cache key."""

    manifest = build_stage_iso.file_manifest(path)
    manifest.pop("mtime_ns", None)
    return manifest


@dataclass(frozen=True)
class ProofLaunch:
    process: subprocess.Popen
    command: list[str]
    receipt: dict
    receipt_path: Path


@dataclass(frozen=True)
class PackageProofLaunch:
    process: subprocess.Popen
    stage: dict
    command: list[str]
    output_dir: Path
    report_path: Path
    receipt: dict
    receipt_path: Path


@dataclass(frozen=True)
class MetaStagePreviewLaunch:
    process: subprocess.Popen
    stage: dict
    command: list[str]
    scenario_path: Path
    screenshot_dir: Path
    receipt: dict
    receipt_path: Path


@dataclass(frozen=True)
class CleanDolphinLaunch:
    pid: int
    command: list[str]
    receipt: dict
    receipt_path: Path


MIME_TYPES = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "application/javascript",
    ".json": "application/json",
    ".png": "image/png",
    ".bmp": "image/bmp",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".m4a": "audio/mp4",
    ".mjs": "application/javascript",
    ".map": "application/json",
    ".ttf": "font/ttf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".webp": "image/webp",
}


class RequestBodyError(RuntimeError):
    """Raised when a request body is present but cannot be parsed as JSON."""


class StagePackConflictError(RuntimeError):
    """Raised when a pack operation would delete or overwrite referenced data."""

    def __init__(
        self,
        message: str,
        *,
        owned_stage_slugs: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.owned_stage_slugs = list(owned_stage_slugs or [])


def reveal_file_in_finder(path: Path) -> dict[str, object]:
    resolved = path.expanduser().resolve()
    result: dict[str, object] = {
        "path": str(resolved),
        "revealed": False,
    }
    if sys.platform not in {"darwin", "win32"}:
        result["error"] = "Showing files is available on macOS and Windows."
        return result
    if not resolved.is_file():
        result["error"] = f"Built ISO does not exist: {resolved}"
        return result

    try:
        completed = subprocess.run(
            (["explorer.exe", "/select," + str(resolved)] if sys.platform == "win32"
             else ["open", "-R", str(resolved)]),
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
    except OSError as error:
        result["error"] = str(error)
        return result
    # Explorer may return 1 after delegating to its already running process.
    if completed.returncode != 0 and not (sys.platform == "win32" and completed.returncode == 1):
        result["error"] = (
            completed.stderr or completed.stdout or "Finder could not reveal the built ISO."
        ).strip()
        return result

    result["revealed"] = True
    return result


def sanitize_slug(value: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "_" for ch in value.strip())
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned.strip("_") or "custom_stage"


def sanitize_stage_path_parts(value: str, *, allow_empty: bool = False) -> list[str]:
    normalized = str(value or "").strip().replace("\\", "/")
    if normalized.endswith(".json"):
        normalized = normalized[:-5]
    parts = [sanitize_slug(part) for part in normalized.split("/") if part.strip()]
    if not parts and not allow_empty:
        return ["custom_stage"]
    return parts


def sanitize_stage_folder(value: str) -> str:
    return "/".join(sanitize_stage_path_parts(value, allow_empty=True))


def sanitize_stage_pack_slug(value: str) -> str:
    return sanitize_slug(value)


def stage_json_path_from_slug(value: str) -> Path:
    parts = sanitize_stage_path_parts(value)
    return STAGES_DIR.joinpath(*parts).with_suffix(".json")


def stage_pack_dir_from_slug(value: str) -> Path:
    slug = sanitize_stage_pack_slug(value)
    if slug == "neutral_templates":
        raise ValueError("Neutral copy templates are protected build assets")
    return STAGES_DIR / slug


def stage_pack_manifest_path(value: str) -> Path:
    return stage_pack_dir_from_slug(value) / STAGE_PACK_MANIFEST_FILENAME


def path_resolves_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def is_stage_library_path(path: Path) -> bool:
    if path.suffix.lower() != ".json" or not path_resolves_inside(path, STAGES_DIR):
        return False
    # These immutable backing packages are read directly by the build pipeline,
    # never authored through public stage or pack routes.
    return path.resolve().relative_to(STAGES_DIR.resolve()).parts[0] != "neutral_templates"


def is_stage_library_file(path: Path) -> bool:
    return is_stage_library_path(path) and path.is_file()



def stage_slug_from_path(path: Path) -> str:
    relative = path.resolve().relative_to(STAGES_DIR.resolve()).with_suffix("")
    return relative.as_posix()


def stage_folder_from_slug(slug: str) -> str:
    parent = Path(slug).parent.as_posix()
    return "" if parent == "." else parent


def stage_pack_display_name(slug: str) -> str:
    return " ".join(word.capitalize() for word in slug.replace("-", "_").split("_") if word)


def normalized_stage_library_purpose(value: object) -> str:
    return value if isinstance(value, str) and value in STAGE_LIBRARY_PURPOSES else "user"


def read_stage_library_purposes() -> dict[str, dict[str, str]]:
    """Explicit library metadata, independent of display names or stage contents."""
    purposes: dict[str, dict[str, str]] = {"folders": {}, "stages": {}}
    # Installed compiler examples have default labels. A user's per-folder or
    # per-stage choices in their library, and their pack manifests, take priority.
    for registry_path in (SERVER_DIR / "player-stage-library.json",
                          STAGES_DIR / STAGE_LIBRARY_MANIFEST_FILENAME):
        if not registry_path.is_file() or not path_resolves_inside(registry_path, registry_path.parent):
            continue
        try:
            registry = read_stage_json(registry_path)
            if isinstance(registry, dict) and registry.get("schema") == STAGE_LIBRARY_SCHEMA:
                for kind in purposes:
                    entries = registry.get(kind)
                    if isinstance(entries, dict):
                        for slug, entry in entries.items():
                            if isinstance(entry, dict):
                                purposes[kind][slug] = normalized_stage_library_purpose(entry.get("purpose"))
        except (OSError, ValueError):
            pass
    for path in STAGES_DIR.rglob(STAGE_PACK_MANIFEST_FILENAME):
        if not path.is_file() or not path_resolves_inside(path, STAGES_DIR):
            continue
        try:
            manifest = read_stage_json(path)
            if isinstance(manifest, dict) and manifest.get("schema") == STAGE_PACK_SCHEMA:
                slug = path.parent.resolve().relative_to(STAGES_DIR.resolve()).as_posix()
                purposes["folders"][slug] = normalized_stage_library_purpose(manifest.get("purpose"))
        except (OSError, ValueError):
            continue
    return purposes


def stage_library_purpose(
    slug: str, *, is_folder: bool = False,
    library_purposes: dict[str, dict[str, str]] | None = None,
) -> str:
    purposes = read_stage_library_purposes() if library_purposes is None else library_purposes
    if not is_folder and slug in purposes["stages"]:
        return purposes["stages"][slug]
    folder = slug if is_folder else stage_folder_from_slug(slug)
    while folder:
        if folder in purposes["folders"]:
            return purposes["folders"][folder]
        folder = stage_folder_from_slug(folder)
    return "user"


def stage_thumbnail_key(slug: str) -> str:
    return "__".join(sanitize_stage_path_parts(slug))


def read_stage_json(path: Path) -> dict:
    return json.loads(path.read_bytes())


def write_text_atomic(path: Path, contents: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
            newline="\n",
        ) as temp_file:
            temp_path = Path(temp_file.name)
            temp_file.write(contents)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return path


def write_bytes_atomic(path: Path, contents: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)
            temp_file.write(contents)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, path)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return path


def write_json_atomic(path: Path, payload: object, *, sort_keys: bool = False) -> Path:
    contents = json.dumps(payload, indent=2, sort_keys=sort_keys, allow_nan=False) + "\n"
    return write_text_atomic(path, contents)


def normalized_stage_icon_png(data_url: str) -> bytes:
    if Image is None or ImageOps is None:
        raise RuntimeError("Pillow is required to process stage-select icons")
    header, separator, encoded = data_url.partition(",")
    if (
        not separator
        or not header.lower().startswith("data:image/")
        or ";base64" not in header.lower()
    ):
        raise ValueError("Stage-select icon must be a base64 image upload")
    if len(encoded) > MAX_STAGE_ICON_UPLOAD_BYTES * 2:
        raise ValueError("Stage-select icon is too large")
    try:
        payload = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError("Stage-select icon contains invalid image data") from error
    if not payload or len(payload) > MAX_STAGE_ICON_UPLOAD_BYTES:
        raise ValueError("Stage-select icon must be 8 MB or smaller")

    try:
        with Image.open(io.BytesIO(payload)) as source:
            source.load()
            image = source.convert("RGB")
    except (OSError, ValueError) as error:
        raise ValueError("Stage-select icon is not a supported image") from error

    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    image = ImageOps.pad(
        image,
        (STAGE_ICON_WIDTH, STAGE_ICON_HEIGHT),
        method=resampling,
        color=(26, 26, 46),
        centering=(0.5, 0.5),
    )
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def stage_name(stage_data: dict) -> str:
    return str(stage_data.get("name") or "Custom Stage")


def runtime_editor_stage_id(stage_data: dict) -> str:
    return meta_stage_compiler._slug(
        stage_data.get("id") or stage_name(stage_data),
        "meta_stage",
    )


def runtime_editor_stage_id_hash(stage_data: dict) -> str:
    return f"{meta_stage_compiler._stable_u32(runtime_editor_stage_id(stage_data)):08x}"


def runtime_editor_card_status(
    slug: str,
    *,
    card_path: Path | None = None,
) -> dict:
    unmanaged = card_path is None and sys.platform == "win32"
    if card_path is None:
        card_path = RUNTIME_EDITOR_CARD_PATH
    stage_path = stage_json_path_from_slug(slug)
    if not is_stage_library_file(stage_path):
        raise FileNotFoundError(f"Stage not found: {slug}")
    resolved_slug = stage_slug_from_path(stage_path)
    stage_data = read_stage_json(stage_path)
    stage_id = runtime_editor_stage_id(stage_data)
    stage_hash = runtime_editor_stage_id_hash(stage_data)
    status = {
        "slug": resolved_slug,
        "name": stage_name(stage_data),
        "stage_id": stage_id,
        "stage_id_hash": stage_hash,
        "card_present": card_path.is_file(),
        "has_saved_edits": False,
        "record_count": 0,
        "generation": None,
        "card_error": "",
    }
    if unmanaged:
        status.update(card_present=False, management_supported=False,
                      management_note=windows_card_management_note())
        return status
    if not card_path.is_file():
        return status
    try:
        extracted = ingame_edit_card.extract_editor_file(card_path.read_bytes())
        report = ingame_edit_card.parse_editor_file(extracted.data)
    except (OSError, ingame_edit_card.CardFormatError) as error:
        status["card_error"] = str(error)
        return status
    saved_stage = next(
        (
            saved
            for saved in report["stages"]
            if saved["stage_id_hash"] == stage_hash
        ),
        None,
    )
    status["generation"] = report["generation"]
    if saved_stage is not None:
        status["has_saved_edits"] = True
        status["record_count"] = len(saved_stage["records"])
    return status


def check_reset_stage_identity(status: dict, expected_hash: str) -> None:
    if expected_hash != status["stage_id_hash"]:
        raise ValueError("The selected stage changed; reopen the reset dialog and try again")


def reset_runtime_editor_stage(
    slug: str,
    *,
    expected_stage_id_hash: str | None = None,
    card_path: Path | None = None,
    backup_dir: Path | None = None,
) -> dict:
    if card_path is None and sys.platform == "win32":
        raise RuntimeError(windows_card_management_note())
    if card_path is None:
        card_path = RUNTIME_EDITOR_CARD_PATH
    if backup_dir is None:
        backup_dir = RUNTIME_EDITOR_CARD_BACKUP_DIR
    with STAGE_LIBRARY_WRITE_LOCK, RUNTIME_EDITOR_CARD_WRITE_LOCK:
        status = runtime_editor_card_status(slug, card_path=card_path)
        if expected_stage_id_hash is not None:
            check_reset_stage_identity(status, expected_stage_id_hash)
        if status["card_error"]:
            raise RuntimeError(
                "The in-game editor memory card could not be read: "
                + status["card_error"]
            )
        if not status["card_present"]:
            raise FileNotFoundError("No in-game editor memory-card save was found")
        if not status["has_saved_edits"]:
            raise ValueError(f"{status['name']} has no saved in-game edits to reset")

        source = card_path.read_bytes()
        rewritten, result = ingame_edit_card.delete_stage_overrides(
            source,
            status["stage_id_hash"],
        )
        if not result["changed"]:
            raise RuntimeError("The memory-card save changed before it could be reset")

        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        backup_path = backup_dir / f"{card_path.stem}.{timestamp}{card_path.suffix}"
        write_bytes_atomic(backup_path, source)
        write_bytes_atomic(card_path, rewritten)
        updated_status = runtime_editor_card_status(slug, card_path=card_path)
        if updated_status["card_error"] or updated_status["has_saved_edits"]:
            write_bytes_atomic(card_path, source)
            raise RuntimeError("The reset memory-card save failed post-write validation")
        return {
            **updated_status,
            "changed": True,
            "removed_record_count": result["removed_record_count"],
            "generation_before": result["generation_before"],
            "generation_after": result["generation_after"],
            "backup_path": str(backup_path.resolve()),
        }


def windows_card_management_note() -> str:
    return "In-game edits are saved on your Slippi memory card. Review or change them in the game."


def stop_dolphin_for_runtime_editor_card_write() -> dict:
    if sys.platform == "win32":
        raise RuntimeError(windows_card_management_note())
    runtime = dolphin_agent.runtime_root(ROOT)
    pids: set[int] = set()
    marker = dolphin_agent.active_manual_launch_marker(runtime)
    if marker is not None:
        pid = marker.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool):
            pids.add(pid)
    for candidate in (
        Path("/Applications/Dolphin.app"),
        Path("/Applications/Dolphin.app/Contents/MacOS/DolphinQt"),
        DEFAULT_DOLPHIN_BINARY,
    ):
        pids.update(dolphin_agent.matching_dolphin_process_ids(candidate))
    terminated: list[int] = []
    failed: list[int] = []
    for pid in sorted(pids):
        if dolphin_agent.terminate_process_id(pid):
            terminated.append(pid)
        else:
            failed.append(pid)
    if failed:
        raise RuntimeError(
            "Close Dolphin before resetting in-game edits; could not stop process "
            + ", ".join(str(pid) for pid in failed)
        )
    dolphin_agent.manual_launch_live_path(runtime).unlink(missing_ok=True)
    return {"terminated": terminated}


def generated_stage_icon_path(slug: str) -> Path:
    return GENERATED_STAGE_ICONS_DIR / (
        f"{stage_thumbnail_key(slug)}.v{STAGE_ICON_RENDER_VERSION}.png"
    )


def custom_stage_icon_path(slug: str) -> Path:
    return STAGE_ICONS_DIR / f"{stage_thumbnail_key(slug)}.png"


def generated_stage_icon_url(slug: str) -> str:
    return (
        f"/generated-stage-icons/{stage_thumbnail_key(slug)}"
        f".v{STAGE_ICON_RENDER_VERSION}.png"
    )


def custom_stage_icon_url(slug: str) -> str:
    return f"/stage-icons/{stage_thumbnail_key(slug)}.png"


def ensure_stage_thumbnail(slug: str, stage_data: dict, *, force: bool = False) -> Path | None:
    if Image is None:
        return None
    try:
        preview_stage_data = normalize_stage_components(stage_data)
    except ValueError:
        preview_stage_data = stage_data
    return render_stage_icon(
        preview_stage_data,
        generated_stage_icon_path(slug),
        force=force,
    )


def stage_library_entry(
    path: Path, stage_data: dict, *, refresh_thumbnail: bool = False,
    library_purposes: dict[str, dict[str, str]] | None = None,
) -> dict:
    slug = stage_slug_from_path(path)
    player_photos = bool(os.environ.get("MELEE_STAGE_BUILDER_RECIPE") or os.environ.get("MELEE_STAGE_PHOTO_DEFAULTS"))
    if not player_photos:
        ensure_stage_thumbnail(slug, stage_data, force=refresh_thumbnail)
    custom_icon = custom_stage_icon_path(slug)
    automatic = (f"/api/web/stage-photo/authored/{slug}?v={path.stat().st_mtime_ns}"
                 if player_photos else generated_stage_icon_url(slug))
    icon_source = "custom" if custom_icon.is_file() else ("photo" if player_photos else "generated")
    thumbnail = custom_stage_icon_url(slug) if custom_icon.is_file() else automatic
    folder = stage_folder_from_slug(slug)
    try:
        normalized = normalize_stage_components(stage_data)
    except ValueError:
        normalized = stage_data
    source_manifest = stage_data.get("sourceManifest")
    imported_stage = stage_data.get("importedStage")
    source_metadata = (
        source_manifest.get("source")
        if isinstance(source_manifest, dict)
        and isinstance(source_manifest.get("source"), dict)
        else {}
    )
    import_quality = (
        source_manifest.get("importQuality")
        if isinstance(source_manifest, dict)
        and isinstance(source_manifest.get("importQuality"), dict)
        else (
            imported_stage.get("importQuality")
            if isinstance(imported_stage, dict)
            and isinstance(imported_stage.get("importQuality"), dict)
            else None
        )
    )
    return {
        "slug": slug,
        "name": stage_name(stage_data),
        "path": str(path),
        "relative_path": f"{slug}.json",
        "folder": folder,
        "purpose": stage_library_purpose(slug, library_purposes=library_purposes),
        "filename": path.name,
        # Dormant Add Piece prototypes are build backing data, not placements.
        # An authored piece still counts when the user has hidden it.
        "block_count": sum(
            block.get("_runtimeEditorPalette") is not True
            for block in normalized.get("blocks", [])
        ),
        "component_count": len(stage_data.get("components", [])) if isinstance(stage_data.get("components"), list) else 0,
        "base_stage": (
            stage_data.get("environment", {}).get("sourceStage")
            if isinstance(stage_data.get("environment"), dict)
            else stage_data.get("baseStage")
        ) or "",
        "thumbnail": thumbnail,
        "generated_thumbnail": automatic,
        "stage_photo": automatic if player_photos else None,
        "custom_icon": custom_stage_icon_url(slug) if custom_icon.is_file() else "",
        "icon_source": icon_source,
        "import_quality": import_quality,
        "source_project": str(source_metadata.get("project") or ""),
        "source_stage_id": str(source_metadata.get("stageId") or ""),
    }


def build_stage_tree(stages: list[dict]) -> list[dict]:
    root: dict[str, object] = {"folders": {}, "stages": []}

    for stage in stages:
        folder = str(stage.get("folder") or "")
        node = root
        for part in [part for part in folder.split("/") if part]:
            folders = node.setdefault("folders", {})
            assert isinstance(folders, dict)
            node = folders.setdefault(part, {"folders": {}, "stages": []})
        stage_list = node.setdefault("stages", [])
        assert isinstance(stage_list, list)
        stage_list.append(stage)

    def emit_children(node: dict[str, object], prefix: str = "") -> list[dict]:
        children: list[dict] = []
        folders = node.get("folders")
        if isinstance(folders, dict):
            for name in sorted(folders):
                child_prefix = f"{prefix}/{name}" if prefix else name
                child_node = folders[name]
                if isinstance(child_node, dict):
                    children.append(
                        {
                            "type": "folder",
                            "name": name,
                            "path": child_prefix,
                            "children": emit_children(child_node, child_prefix),
                        }
                    )
        stage_entries = node.get("stages")
        if isinstance(stage_entries, list):
            for stage in sorted(stage_entries, key=lambda item: str(item.get("name", "")).casefold()):
                children.append({"type": "stage", "stage": stage})
        return children

    return emit_children(root)


def list_stage_library() -> list[dict]:
    stages: list[dict] = []
    STAGES_DIR.mkdir(parents=True, exist_ok=True)
    library_purposes = read_stage_library_purposes()
    for path in sorted(STAGES_DIR.rglob("*.json")):
        if path.name == STAGE_PACK_MANIFEST_FILENAME:
            continue
        if path.relative_to(STAGES_DIR).parts[0] == "neutral_templates":
            # Immutable copy sources are installed automatically with retail
            # originals. They are not authored/playable library entries.
            continue
        if not is_stage_library_file(path):
            continue
        try:
            data = read_stage_json(path)
            stages.append(stage_library_entry(path, data, library_purposes=library_purposes))
        except Exception:
            continue
    return stages


def stage_belongs_to_pack(stage: dict, pack_slug: str) -> bool:
    folder = str(stage.get("folder") or "")
    return folder == pack_slug or folder.startswith(f"{pack_slug}/")


def normalized_stage_pack_composition(
    slug: str,
    stages: list[dict],
    manifest: dict,
) -> dict[str, object]:
    available = [
        str(stage.get("slug") or "")
        for stage in stages
        if stage.get("slug")
    ]
    available_set = set(available)
    owned = [
        str(stage.get("slug") or "")
        for stage in stages
        if stage_belongs_to_pack(stage, slug) and stage.get("slug")
    ]
    raw_order = manifest.get("stage_order")
    ordered: list[str] = []
    if isinstance(raw_order, list):
        for value in raw_order:
            stage_slug = str(value or "")
            if stage_slug in available_set and stage_slug not in ordered:
                ordered.append(stage_slug)

    raw_selected = manifest.get("selected_stage_slugs")
    if isinstance(raw_selected, list):
        selected_values = [
            str(value or "")
            for value in raw_selected
            if str(value or "") in available_set
        ]
        ordered.extend(
            stage_slug for stage_slug in selected_values if stage_slug not in ordered
        )
        selected_set = set(selected_values)
        ordered.extend(stage_slug for stage_slug in owned if stage_slug not in ordered)
        selected = [stage_slug for stage_slug in ordered if stage_slug in selected_set]
    else:
        ordered.extend(stage_slug for stage_slug in owned if stage_slug not in ordered)
        selected = list(ordered)

    launch_stage_slug = str(manifest.get("launch_stage_slug") or "")
    if launch_stage_slug not in selected:
        launch_stage_slug = selected[0] if selected else ""
    return {
        "stage_order": ordered,
        "selected_stage_slugs": selected,
        "launch_stage_slug": launch_stage_slug,
    }


def stage_pack_entry(
    slug: str, stages: list[dict], manifest: dict | None = None, *,
    library_purposes: dict[str, dict[str, str]] | None = None, known_external_ids=None,
) -> dict:
    manifest = manifest if isinstance(manifest, dict) else {}
    name = str(manifest.get("name") or stage_pack_display_name(slug) or slug)
    composition = normalized_stage_pack_composition(slug, stages, manifest)
    entry = {
        "slug": slug,
        "name": name,
        "purpose": (
            normalized_stage_library_purpose(manifest.get("purpose")) if manifest else
            stage_library_purpose(slug, is_folder=True, library_purposes=library_purposes)
        ),
        "stage_count": len(composition["stage_order"]),
        "build_stage_count": len(composition["selected_stage_slugs"]),
        "managed": bool(manifest),
        **composition,
    }
    if isinstance(manifest.get("package_options"), dict):
        try:
            entry["package_options"] = saved_pack_options(manifest["package_options"], known_external_ids=known_external_ids)
        except RuntimeError:
            pass
    return entry


def list_stage_packs(stages: list[dict] | None = None, *, known_external_ids=None) -> list[dict]:
    stages = list_stage_library() if stages is None else stages
    manifests: dict[str, dict] = {}
    STAGES_DIR.mkdir(parents=True, exist_ok=True)
    library_purposes = read_stage_library_purposes()
    for path in sorted(STAGES_DIR.rglob(STAGE_PACK_MANIFEST_FILENAME)):
        if not path_resolves_inside(path, STAGES_DIR) or not path.is_file():
            continue
        try:
            slug = path.parent.resolve().relative_to(STAGES_DIR.resolve()).as_posix()
            payload = read_stage_json(path)
            if payload.get("schema") != STAGE_PACK_SCHEMA:
                continue
            manifests[slug] = payload
        except Exception:
            continue

    inferred_folders = {
        str(stage.get("folder") or "")
        for stage in stages
        if str(stage.get("folder") or "")
    }
    for folder in inferred_folders:
        if any(folder == slug or folder.startswith(f"{slug}/") for slug in manifests):
            continue
        manifests[folder] = {}

    return sorted(
        (stage_pack_entry(slug, stages, manifest, library_purposes=library_purposes, known_external_ids=known_external_ids)
         for slug, manifest in manifests.items()),
        key=lambda pack: (str(pack["name"]).casefold(), str(pack["slug"])),
    )


def write_stage_pack_manifest(pack_dir: Path, name: str) -> Path:
    return write_json_atomic(
        pack_dir / STAGE_PACK_MANIFEST_FILENAME,
        {
            "schema": STAGE_PACK_SCHEMA,
            "name": name.strip(),
            "purpose": "user",
        },
    )


def stage_library_write(operation):
    @wraps(operation)
    def serialized(*args, **kwargs):
        with STAGE_LIBRARY_WRITE_LOCK:
            return operation(*args, **kwargs)

    return serialized


def read_managed_stage_pack_manifest(pack_slug: str) -> tuple[str, Path, dict]:
    normalized_slug = sanitize_stage_pack_slug(pack_slug)
    manifest_path = stage_pack_manifest_path(normalized_slug)
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Managed stage pack not found: {normalized_slug}")
    payload = read_stage_json(manifest_path)
    if payload.get("schema") != STAGE_PACK_SCHEMA:
        raise ValueError(f"Unsupported stage pack manifest: {manifest_path}")
    return normalized_slug, manifest_path, dict(payload)


@stage_library_write
def save_stage_pack_package_options(pack_slug: str, raw_options: object) -> dict:
    normalized_slug = sanitize_stage_pack_slug(pack_slug)
    if not stage_pack_exists(normalized_slug):
        raise FileNotFoundError(f"Stage pack not found: {normalized_slug}")
    if not isinstance(raw_options, dict):
        raise ValueError("Stage pack package options must be an object")

    manifest_path = stage_pack_manifest_path(normalized_slug)
    manifest: dict = {}
    if manifest_path.is_file():
        payload = read_stage_json(manifest_path)
        if payload.get("schema") != STAGE_PACK_SCHEMA:
            raise ValueError(f"Unsupported stage pack manifest: {manifest_path}")
        manifest = dict(payload)
    manifest["schema"] = STAGE_PACK_SCHEMA
    manifest.setdefault("purpose", stage_library_purpose(normalized_slug, is_folder=True))
    manifest["name"] = str(
        manifest.get("name") or stage_pack_display_name(normalized_slug)
    )
    manifest["package_options"] = saved_pack_options(raw_options)
    write_json_atomic(manifest_path, manifest)

    stages = list_stage_library()
    return stage_pack_entry(normalized_slug, stages, manifest)


@stage_library_write
def save_stage_pack_composition(
    pack_slug: str,
    *,
    stage_order: object,
    selected_stage_slugs: object,
    launch_stage_slug: object,
) -> dict:
    normalized_slug = sanitize_stage_pack_slug(pack_slug)
    if not stage_pack_exists(normalized_slug):
        raise FileNotFoundError(f"Stage pack not found: {normalized_slug}")
    if not isinstance(stage_order, list) or not isinstance(selected_stage_slugs, list):
        raise ValueError("Stage pack order and selection must be arrays")

    manifest_path = stage_pack_manifest_path(normalized_slug)
    manifest: dict = {}
    if manifest_path.is_file():
        payload = read_stage_json(manifest_path)
        if payload.get("schema") != STAGE_PACK_SCHEMA:
            raise ValueError(f"Unsupported stage pack manifest: {manifest_path}")
        manifest = dict(payload)
    manifest["schema"] = STAGE_PACK_SCHEMA
    manifest.setdefault("purpose", stage_library_purpose(normalized_slug, is_folder=True))
    manifest["name"] = str(
        manifest.get("name") or stage_pack_display_name(normalized_slug)
    )
    manifest["stage_order"] = [str(value or "") for value in stage_order]
    manifest["selected_stage_slugs"] = [
        str(value or "") for value in selected_stage_slugs
    ]
    manifest["launch_stage_slug"] = str(launch_stage_slug or "")

    stages = list_stage_library()
    composition = normalized_stage_pack_composition(normalized_slug, stages, manifest)
    manifest.update(composition)
    write_json_atomic(manifest_path, manifest)
    return stage_pack_entry(normalized_slug, stages, manifest)


@stage_library_write
def rename_stage_pack(pack_slug: str, name: str) -> dict:
    display_name = name.strip()
    if not display_name:
        raise ValueError("Stage pack name is required")
    normalized_slug, manifest_path, manifest = read_managed_stage_pack_manifest(
        pack_slug
    )
    manifest["name"] = display_name
    write_json_atomic(manifest_path, manifest)
    return stage_pack_entry(normalized_slug, list_stage_library(), manifest)


@stage_library_write
def duplicate_stage_pack(
    source_pack_slug: str,
    name: str,
    *,
    slug: str = "",
) -> dict:
    display_name = name.strip()
    if not display_name:
        raise ValueError("Stage pack name is required")
    source_slug, _source_path, source_manifest = read_managed_stage_pack_manifest(
        source_pack_slug
    )
    target_slug = sanitize_stage_pack_slug(slug or display_name)
    target_dir = stage_pack_dir_from_slug(target_slug)
    if not path_resolves_inside(target_dir, STAGES_DIR):
        raise ValueError("Stage pack path must stay inside the stage library")
    if target_dir.exists():
        raise FileExistsError(f"Stage pack already exists: {target_slug}")

    stages = list_stage_library()
    composition = normalized_stage_pack_composition(
        source_slug,
        stages,
        source_manifest,
    )
    target_manifest = {
        "schema": STAGE_PACK_SCHEMA,
        "name": display_name,
        # Duplicating is an explicit adoption into the user's own library.
        # Its shared stage references retain their source classification.
        "purpose": "user",
        **composition,
    }
    if isinstance(source_manifest.get("package_options"), dict):
        target_manifest["package_options"] = deepcopy(
            source_manifest["package_options"]
        )

    target_dir.mkdir(parents=True, exist_ok=False)
    try:
        write_json_atomic(
            target_dir / STAGE_PACK_MANIFEST_FILENAME,
            target_manifest,
        )
    except Exception:
        for path in target_dir.iterdir():
            if path.is_file():
                path.unlink()
        target_dir.rmdir()
        raise
    return stage_pack_entry(target_slug, stages, target_manifest)


@stage_library_write
def delete_stage_pack(
    pack_slug: str,
    *,
    delete_owned_stages: bool = False,
) -> dict:
    normalized_slug, manifest_path, manifest = read_managed_stage_pack_manifest(
        pack_slug
    )
    stages = list_stage_library()
    owned_stage_slugs = [
        str(stage["slug"])
        for stage in stages
        if stage_belongs_to_pack(stage, normalized_slug)
    ]
    owned_stage_set = set(owned_stage_slugs)
    composition = normalized_stage_pack_composition(
        normalized_slug,
        stages,
        manifest,
    )
    referenced_stage_slugs = [
        stage_slug
        for stage_slug in composition["stage_order"]
        if stage_slug not in owned_stage_set
    ]

    if owned_stage_slugs and not delete_owned_stages:
        raise StagePackConflictError(
            "Stage pack owns stage files; set delete_owned_stages to true to delete them",
            owned_stage_slugs=owned_stage_slugs,
        )

    deleted_owned_stage_slugs: list[str] = []
    if delete_owned_stages:
        for stage_slug in owned_stage_slugs:
            delete_stage_from_library(stage_slug)
            deleted_owned_stage_slugs.append(stage_slug)

    manifest_path.unlink()
    pack_dir = stage_pack_dir_from_slug(normalized_slug)
    for directory in sorted(
        (path for path in pack_dir.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            pass
    try:
        pack_dir.rmdir()
    except OSError:
        pass

    return {
        "slug": normalized_slug,
        "name": str(manifest.get("name") or stage_pack_display_name(normalized_slug)),
        "deleted_owned_stage_slugs": deleted_owned_stage_slugs,
        "preserved_referenced_stage_slugs": referenced_stage_slugs,
    }


def stage_pack_exists(pack_slug: str, stages: list[dict] | None = None) -> bool:
    pack_dir = stage_pack_dir_from_slug(pack_slug)
    if not path_resolves_inside(pack_dir, STAGES_DIR):
        return False
    if stage_pack_manifest_path(pack_slug).is_file():
        return True
    stages = list_stage_library() if stages is None else stages
    return any(stage_belongs_to_pack(stage, sanitize_stage_pack_slug(pack_slug)) for stage in stages)


def next_stage_path_in_pack(pack_slug: str, slug_base: str) -> Path:
    pack_dir = stage_pack_dir_from_slug(pack_slug)
    if not path_resolves_inside(pack_dir, STAGES_DIR):
        raise ValueError("Stage pack path must stay inside the stage library")

    existing_paths = [
        path
        for path in pack_dir.glob("*.json")
        if path.name != STAGE_PACK_MANIFEST_FILENAME and is_stage_library_file(path)
    ]
    indices = []
    for path in existing_paths:
        prefix = path.stem.split("_", 1)[0]
        if prefix.isdigit():
            indices.append(int(prefix))
    next_index = max(indices, default=-1) + 1

    # Windows limits the whole path, and the profile's own part of it is long.
    cleaned_base = sanitize_slug(slug_base)[:60].strip("_")
    prefix, separator, remainder = cleaned_base.partition("_")
    if separator and prefix.isdigit() and remainder:
        cleaned_base = remainder
    while True:
        candidate = pack_dir / f"{next_index:02d}_{cleaned_base}.json"
        if not candidate.exists():
            return candidate
        next_index += 1


@stage_library_write
def create_stage_in_pack(
    pack_slug: str, stage_data: dict, slug_base: str = "", *, source_slug: str = "", icon_data_url: str = "",
) -> dict:
    normalized_pack_slug = sanitize_stage_pack_slug(pack_slug)
    if not stage_pack_exists(normalized_pack_slug):
        raise FileNotFoundError(f"Stage pack not found: {normalized_pack_slug}")
    validate_authoring_stage_payload(stage_data)
    path = next_stage_path_in_pack(
        normalized_pack_slug,
        slug_base or stage_name(stage_data),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, stage_data)
    target_slug = stage_slug_from_path(path)
    try:
        if icon_data_url:
            write_bytes_atomic(custom_stage_icon_path(target_slug), normalized_stage_icon_png(icon_data_url))
        elif source_slug:
            copy_custom_stage_icon(source_slug, target_slug)
        return stage_library_entry(path, stage_data, refresh_thumbnail=True)
    except Exception:
        remove_stage_files(path, target_slug)
        raise


def copy_custom_stage_icon(source_slug: str, target_slug: str) -> bool:
    source_icon = custom_stage_icon_path(source_slug)
    if not source_icon.is_file():
        return False
    write_bytes_atomic(custom_stage_icon_path(target_slug), source_icon.read_bytes())
    return True


@stage_library_write
def copy_stage_to_pack(source_slug: str, target_pack: str, name: str = "") -> dict:
    source_path = stage_json_path_from_slug(source_slug)
    if not is_stage_library_file(source_path):
        raise FileNotFoundError(f"Stage not found: {source_slug}")
    stage_data = read_stage_json(source_path)
    source_name = stage_name(stage_data)
    stage_data["name"] = name.strip() or f"{source_name} Copy"
    return create_stage_in_pack(
        target_pack, stage_data, source_path.stem, source_slug=stage_slug_from_path(source_path),
    )


@stage_library_write
def save_custom_stage_icon(slug: str, data_url: str) -> dict:
    path = stage_json_path_from_slug(slug)
    if not is_stage_library_file(path):
        raise FileNotFoundError(f"Stage not found: {slug}")
    resolved_slug = stage_slug_from_path(path)
    write_bytes_atomic(custom_stage_icon_path(resolved_slug), normalized_stage_icon_png(data_url))
    if os.environ.get("MELEE_STAGE_BUILDER_RECIPE"):
        import native_stage_photos
        import native_library
        native_stage_photos.sync_installed_upload(sys.modules[__name__], native_library.profile_directory(), resolved_slug)
    return stage_library_entry(path, read_stage_json(path))


@stage_library_write
def reset_custom_stage_icon(slug: str) -> dict:
    path = stage_json_path_from_slug(slug)
    if not is_stage_library_file(path):
        raise FileNotFoundError(f"Stage not found: {slug}")
    resolved_slug = stage_slug_from_path(path)
    custom_stage_icon_path(resolved_slug).unlink(missing_ok=True)
    stage_data = read_stage_json(path)
    if os.environ.get("MELEE_STAGE_BUILDER_RECIPE"):
        import native_stage_photos
        import native_library
        native_stage_photos.restore_automatic(path, native_library.profile_directory())
    return stage_library_entry(path, stage_data)


def remove_stage_references_from_pack_manifests(stage_slug: str) -> None:
    for manifest_path in sorted(STAGES_DIR.rglob(STAGE_PACK_MANIFEST_FILENAME)):
        if not path_resolves_inside(manifest_path, STAGES_DIR) or not manifest_path.is_file():
            continue
        try:
            manifest = read_stage_json(manifest_path)
        except Exception:
            continue
        if manifest.get("schema") != STAGE_PACK_SCHEMA:
            continue

        changed = False
        for key in ("stage_order", "selected_stage_slugs"):
            values = manifest.get(key)
            if not isinstance(values, list):
                continue
            filtered = [value for value in values if str(value or "") != stage_slug]
            if filtered != values:
                manifest[key] = filtered
                changed = True

        if str(manifest.get("launch_stage_slug") or "") == stage_slug:
            selected = manifest.get("selected_stage_slugs")
            order = manifest.get("stage_order")
            candidates = selected if isinstance(selected, list) else order
            manifest["launch_stage_slug"] = (
                str(candidates[0] or "") if isinstance(candidates, list) and candidates else ""
            )
            changed = True

        if changed:
            write_json_atomic(manifest_path, manifest)


def follow_sent_stage(slug: str, moved_to: str | None = None) -> None:
    import native_library
    import unlocked_library
    unlocked_library.follow(native_library.profile_directory(), slug, moved_to)


def remove_stage_files(path: Path, slug: str) -> None:
    """Take a stage out of the library. Its document stays in deleted-stages, for a change of mind."""
    kept = STAGES_DIR.parent / "deleted-stages"
    kept.mkdir(exist_ok=True)
    os.replace(path, kept / f"{time.strftime('%Y%m%d-%H%M%S')}_{time.time_ns() % 10**9:09d}_{path.name}")
    generated_stage_icon_path(slug).unlink(missing_ok=True)
    custom_stage_icon_path(slug).unlink(missing_ok=True)


@stage_library_write
def move_stage_to_pack(slug: str, target: str) -> dict:
    """Move a document and its picture while retaining saved disc selections."""
    source = stage_json_path_from_slug(slug)
    if not is_stage_library_file(source) or stage_slug_from_path(source) != slug:
        raise FileNotFoundError("Choose an existing library stage.")
    if not target or target != sanitize_stage_pack_slug(target) or not stage_pack_exists(target):
        raise FileNotFoundError("Choose an existing destination folder.")
    if stage_library_purpose(slug) != "user" or stage_library_purpose(target, is_folder=True) != "user":
        raise ValueError("Make a copy to move a template to your library.")
    stage = read_stage_json(source)
    if stage_folder_from_slug(slug) == target:
        return stage_library_entry(source, stage)
    destination = next_stage_path_in_pack(target, source.stem)
    new_slug = stage_slug_from_path(destination)
    # References can cross folders, including saved ISO selections. Preserve
    # both relative order and explicit exclusion, and avoid changing stage IDs.
    changes = []
    for path in STAGES_DIR.rglob(STAGE_PACK_MANIFEST_FILENAME):
        if not path.is_file() or not path_resolves_inside(path, STAGES_DIR):
            continue
        original = path.read_bytes()
        try:
            manifest = json.loads(original)
        except ValueError:
            continue
        if not isinstance(manifest, dict) or manifest.get("schema") != STAGE_PACK_SCHEMA:
            continue
        changed = False
        for key in ("stage_order", "selected_stage_slugs"):
            items = manifest.get(key)
            if isinstance(items, list) and slug in items:
                manifest[key] = [new_slug if item == slug else item for item in items]
                changed = True
        if manifest.get("launch_stage_slug") == slug:
            manifest["launch_stage_slug"] = new_slug
            changed = True
        if changed:
            changes.append((path, original, manifest))

    copied_icon = False
    published = []
    try:
        write_bytes_atomic(destination, source.read_bytes())
        copied_icon = copy_custom_stage_icon(slug, new_slug)
        entry = stage_library_entry(destination, stage, refresh_thumbnail=True)
        for path, original, manifest in changes:
            write_json_atomic(path, manifest)
            published.append((path, original))
        source.unlink()
    except Exception:
        for path, original in reversed(published):
            write_bytes_atomic(path, original)
        destination.unlink(missing_ok=True)
        if copied_icon:
            custom_stage_icon_path(new_slug).unlink(missing_ok=True)
        raise
    # The original has moved. A locked cache file cannot invalidate the move.
    for path in (custom_stage_icon_path(slug), generated_stage_icon_path(slug)):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    follow_sent_stage(slug, new_slug)
    return entry


@stage_library_write
def delete_stage_from_library(slug: str) -> dict:
    path = stage_json_path_from_slug(slug)
    if not is_stage_library_file(path):
        raise FileNotFoundError(f"Stage not found: {slug}")

    stage_data = read_stage_json(path)
    resolved_slug = stage_slug_from_path(path)
    remove_stage_files(path, resolved_slug)
    remove_stage_references_from_pack_manifests(resolved_slug)
    follow_sent_stage(resolved_slug)
    return {
        "slug": resolved_slug,
        "name": stage_name(stage_data),
        "folder": stage_folder_from_slug(resolved_slug),
    }


@stage_library_write
def create_stage_pack(
    name: str,
    *,
    slug: str = "",
    starter_stage: dict | None = None,
    starter_slug: str = "",
) -> tuple[dict, dict | None]:
    display_name = name.strip()
    if not display_name:
        raise ValueError("Stage pack name is required")
    base_slug = pack_slug = sanitize_stage_pack_slug(slug or display_name)[:60].strip("_")
    pack_dir = stage_pack_dir_from_slug(pack_slug)
    if not path_resolves_inside(pack_dir, STAGES_DIR):
        raise ValueError("Stage pack path must stay inside the stage library")
    # A renamed folder keeps its old place, so a free name can have a taken one.
    number = 1
    while pack_dir.exists():
        number += 1
        pack_slug = f"{base_slug}_{number}"
        pack_dir = stage_pack_dir_from_slug(pack_slug)
    if starter_stage is not None:
        validate_authoring_stage_payload(starter_stage)

    pack_dir.mkdir(parents=True, exist_ok=False)
    try:
        write_stage_pack_manifest(pack_dir, display_name)
        starter_entry = None
        if starter_stage is not None:
            starter_entry = create_stage_in_pack(
                pack_slug,
                starter_stage,
                starter_slug or stage_name(starter_stage),
            )
    except Exception:
        for path in pack_dir.iterdir():
            if path.is_file():
                path.unlink()
        pack_dir.rmdir()
        raise

    stages = list_stage_library()
    pack = next(pack for pack in list_stage_packs(stages) if pack["slug"] == pack_slug)
    return pack, starter_entry


def package_stage_capacity() -> int:
    return len(build_stage_iso.dynamic_stage_slots())


def package_custom_stage_capacity(
    *,
    include_original_tournament_stages: bool = False,
    external_stage_count: int = 0,
    external_stage_ids: Iterable[str] = (),
) -> int:
    external_stage_ids = tuple(external_stage_ids)
    reserved_slots = (
        ORIGINAL_TOURNAMENT_STAGE_COUNT + len(build_stage_iso.NEUTRAL_TEMPLATE_IDS)
        if include_original_tournament_stages else 0
    )
    installed = build_stage_iso.selected_stages_with_skins(
        external_stage_ids, include_originals=include_original_tournament_stages)
    reserved_slots += sum(stage["id"] in build_stage_iso.EXTERNAL_TEMPLATE_SOURCES
                          for stage in installed)
    reserved_slots += sum(bool(stage.get("skin_of")) and stage["id"] not in external_stage_ids
                          for stage in installed)
    return max(0, package_stage_capacity() - reserved_slots - external_stage_count)


def authoring_capabilities_payload() -> dict:
    traction_levels = [float(value) for value in SUPPORTED_TRACTION_LEVELS]
    playtest_capacity = package_stage_capacity()
    # Count the actual embedded palette, including compatibility prototypes that
    # are not offered in Add Piece. Reviewed additions consume runtime slots too.
    palette_stage = normalize_stage_components({
        "blocks": [],
        "runtimeEditor": {"componentPolicy": "all_gameplay", "palette": "all"},
    })
    palette_count = sum(block.get("_runtimeEditorPalette") is True
                        for block in palette_stage["blocks"])
    external_catalog = external_stage_catalog.external_stage_catalog()
    external_compatibility = external_catalog["compatibility"]
    return {
        "schema": AUTHORING_CAPABILITIES_SCHEMA,
        "test_stage": stage_test_launch.capabilities(),
        "desktop_launch": {
            "name": "Slippi Dolphin" if sys.platform == "win32" else "Dolphin",
            "preserves_profile": sys.platform == "win32",
            "description": ("Build & launch opens Slippi Dolphin in 4:3 with your existing controller and sound settings."
                            if sys.platform == "win32" else "Build & launch opens the ISO in /Applications/Dolphin.app."),
        },
        "editor_v2": {
            "api_version": EDITOR_V2_API_VERSION,
            "canonical_stage_pack_references": True,
            "component_budget": {
                "runtime_capacity": meta_stage_compiler.MAX_RUNTIME_COMPONENTS,
                "embedded_palette_count": palette_count,
                "authored_capacity": max(0, meta_stage_compiler.MAX_RUNTIME_COMPONENTS - palette_count),
            },
        },
        "playtest_iso": {
            "capacity": playtest_capacity,
            "build_endpoint": "/api/meta-stage/build",
            "build_and_launch_endpoint": "/api/meta-stage/build-and-launch",
        },
        "package": {
            "capacity": playtest_capacity,
            "hidden_template_count": len(build_stage_iso.NEUTRAL_TEMPLATE_IDS),
            "external_hidden_template_ids": list(build_stage_iso.EXTERNAL_TEMPLATE_SOURCES),
            "stage_skins": [{"id": stage["id"], "name": stage["name"], "parent": stage["skin_of"]}
                            for stage in external_catalog["stages"] if stage.get("skin_of")],
            "custom_capacity_with_originals": package_custom_stage_capacity(
                include_original_tournament_stages=True,
            ),
        },
        "stage_select": {
            "columns": 6,
            "slots_per_page": 24,
            "max_entries": stage_folders.LOGICAL_CAPACITY,
            "default_groups": [folder["id"] for folder in stage_folders.registry()],
            "saved_order_takes_precedence": True,
            "order_scope": "folder",
        },
        "stage_folders": stage_folders.registry(),
        "original_tournament_stages": {
            "count": ORIGINAL_TOURNAMENT_STAGE_COUNT,
            "default_included": False,
            "option_key": "include_original_tournament_stages",
        },
        "external_stages": {
            "default_included": [],
            "compatibility_schema": external_compatibility["schema"],
            "status_counts": external_compatibility["status_counts"],
            "stages": [
                {
                    "id": stage["id"],
                    "name": stage["name"],
                    "source": stage["source"],
                    **stage_folders.for_source(stage["source"]),
                    "source_name": stage["source_manifest"].get(
                        "display_name", stage["source"]
                    ),
                    "default_music_playlist": music_catalog.default_external_playlist(
                        str(stage["id"])
                    ),
                }
                for stage in external_catalog["stages"]
                if not stage.get("skin_of")
            ],
            "inventory": [
                {
                    "id": stage["id"],
                    "name": stage["name"],
                    "source": stage["source"],
                    "source_name": external_catalog["sources"]
                    .get(stage["source"], {})
                    .get("display_name", stage["source"]),
                    "status": stage["status"],
                    "reasons": stage["reasons"],
                    "required_runtime_features": stage[
                        "required_runtime_features"
                    ],
                    "source_dat": str(stage["source_path"].relative_to(ROOT)),
                    "source_internal_stage_id": stage.get(
                        "source_internal_stage_id"
                    ),
                    "callback_profile": stage.get("callback_profile"),
                    "runtime_descriptor": stage.get("runtime_descriptor"),
                    "installation": stage["installation"],
                }
                for stage in external_compatibility["stages"]
            ],
        },
        "meta_stage": {
            "bundle_export": True,
            "bundle_schema": meta_stage_compiler.META_STAGE_BUNDLE_SCHEMA,
            "build_schema": meta_stage_compiler.META_STAGE_BUILD_SCHEMA,
            "build_endpoint": "/api/meta-stage/build",
            "build_and_launch_endpoint": "/api/meta-stage/build-and-launch",
        },
        "traction": {
            "default": 1.0,
            "supported_levels": traction_levels,
            "min": min(traction_levels),
            "max": max(traction_levels),
        },
        "surface_behavior": {
            "techable_default": True,
            "techable_contacts": ["floor", "wall", "ceiling"],
            "drop_through_editable": True,
            "ledge_grab_editable": True,
        },
        "environment": {
            "schema": STAGE_ENVIRONMENT_SCHEMA,
            "source_stages": list(supported_stage_ids()),
            "modes": ["native", "none"],
            "independent_from_components": True,
        },
    }


CANONICAL_TEMPLATE_STAGE_SLUGS = {
    "battlefield": "meta_stage_test_suite/13_battlefield_original",
    "final_destination": "meta_stage_test_suite/14_final_destination_original",
    "dream_land": "meta_stage_test_suite/15_dream_land_original",
    "yoshis_story": "meta_stage_test_suite/16_yoshis_story_original",
    "fountain_of_dreams": "meta_stage_test_suite/17_fountain_of_dreams_original",
}
CURATED_TEMPLATE_STAGE_SLUGS = {
    "meta_stage_test_suite/18_hyrule_castle_64_original": {
        "id": "akaneia_hyrule_castle_64",
        "name": "Hyrule Castle 64",
        "source": "Akaneia Build",
        "component_source": "Hyrule Castle 64",
        "description": "Editable Hyrule Castle 64 with its original sky, separate terrain pieces, and tornado.",
    },
}


def builtin_stage_template_payload(stage_id: str) -> dict:
    from stage_template_characters import with_stage_characters
    spec = STAGE_TEMPLATE_SPECS[stage_id]
    signature = deepcopy(spec.exact_signature)
    components = []
    for index, block in enumerate(signature.get("blocks", [])):
        block_type = str(block.get("type") or "")
        instance = {
            "id": f"{block_type}_{index + 1}",
            "definitionId": block_type,
            "transform": {
                key: deepcopy(block.get(key))
                for key in ("x", "y", "width", "height", "rotation")
            },
            "surface": {
                key: deepcopy(block.get(key))
                for key in ("material", "traction", "dropThrough", "ledgeGrab", "techable")
                if key in block
            },
        }
        if "slot" in block:
            instance["slot"] = deepcopy(block["slot"])
        components.append(instance)
    return with_stage_characters({
        "name": spec.name,
        "baseStage": stage_id,
        "environment": {
            "schema": STAGE_ENVIRONMENT_SCHEMA,
            "sourceStage": stage_id,
            "background": "native",
            "lighting": "native",
            "audio": "native",
        },
        "components": components,
        "blocks": [],
        "spawnPoints": [
            {**deepcopy(point), "player": index + 1}
            for index, point in enumerate(signature.get("spawns", []))
        ],
        "respawnPoints": deepcopy(signature.get("respawns", [])),
        "blastZone": deepcopy(signature.get("blast_zone", {})),
        "cameraBounds": deepcopy(signature.get("camera_bounds", {})),
    }, stage_id)


def reviewed_imported_stage_templates() -> dict[str, dict]:
    """Only explicitly reviewed source layouts can enter new-template discovery."""
    path = SERVER_DIR / "components" / "templates-reviewed.json"
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(registry, dict) or registry.get("schema") != "melee.editable_template_review/v1":
        return {}
    rows = registry.get("templates")
    if not isinstance(rows, list):
        return {}
    return {
        row["source_stage_id"]: row
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("source_stage_id"), str)
        and isinstance(row.get("canonical_slug"), str)
        and row.get("scope") == "complete_static_layout"
        and row.get("visible_support") == "passes"
        and row.get("runtime_report") and row.get("visual_review")
        and isinstance(row.get("stage_sha256"), str)
        and len(row["stage_sha256"]) == 64
    }


def imported_stage_is_editable_template(stage: dict) -> bool:
    # Extraction percentages do not establish moving geometry, visual support,
    # or callback parity. Fail closed on new/unreviewed or changed source files.
    review = reviewed_imported_stage_templates().get(stage.get("source_stage_id"))
    quality = stage.get("import_quality")
    if review is None or not isinstance(quality, dict):
        return False
    if quality.get("tier") != "static_complete" or stage.get("slug") != review["canonical_slug"]:
        return False
    try:
        source_bytes = Path(stage["path"]).read_bytes()
    except (KeyError, OSError, TypeError, ValueError):
        return False
    return hashlib.sha256(source_bytes).hexdigest() == review["stage_sha256"]


def canonical_imported_stage_slugs() -> dict[str, str]:
    """Match the source importer's published project locations, not user copies."""
    catalog = json.loads(external_stage_catalog.CATALOG_PATH.read_bytes())
    sources = catalog.get("sources", {})
    slugs = {}
    for stage in catalog.get("stages", []):
        if (stage.get("authoring") or {}).get("publish_editor_project") is False:
            continue
        source = sources.get(stage.get("source"), {})
        library_slug = sanitize_slug(str(source.get("library_slug") or stage.get("source") or "custom"))
        stage_id = str(stage["id"])
        slugs[stage_id] = f"imported_{library_slug}/{stage_id}"
    return slugs


def editable_stage_templates(stages: list[dict]) -> list[dict]:
    stages_by_slug = {str(stage.get("slug") or ""): stage for stage in stages}
    source_by_stage_id = {
        stage["id"]: stage["source"]
        for stage in json.loads(external_stage_catalog.CATALOG_PATH.read_bytes())["stages"]
    }
    templates: list[dict] = []
    for stage_id in supported_stage_ids():
        spec = STAGE_TEMPLATE_SPECS[stage_id]
        stage_entry = stages_by_slug.get(CANONICAL_TEMPLATE_STAGE_SLUGS.get(stage_id, ""), {})
        templates.append(
            {
                "id": f"melee_{stage_id}",
                "name": spec.name,
                "source": "Super Smash Bros. Melee",
                **stage_folders.metadata("originals"),
                "component_source": stage_id,
                "description": "Editable stage layout built from reusable native stage pieces.",
                "thumbnail": stage_entry.get("thumbnail", ""),
                "component_count": len(builtin_stage_template_payload(stage_id)["components"]),
                "stage": builtin_stage_template_payload(stage_id),
            }
        )

    for slug, metadata in CURATED_TEMPLATE_STAGE_SLUGS.items():
        stage = stages_by_slug.get(slug)
        if not stage:
            continue
        templates.append(
            {
                **metadata,
                **stage_folders.for_source(source_by_stage_id[metadata["id"]]),
                "thumbnail": stage.get("thumbnail", ""),
                "component_count": stage.get("component_count", 0),
                "stage_slug": slug,
            }
        )

    canonical_imports = canonical_imported_stage_slugs()
    used_template_ids = {template["id"] for template in templates}
    for slug in sorted(set(canonical_imports.values())):
        stage = stages_by_slug.get(slug)
        if not stage or canonical_imports.get(stage.get("source_stage_id")) != slug:
            continue
        if not imported_stage_is_editable_template(stage):
            continue
        source_project = str(stage.get("source_project") or "Imported custom stage")
        template_id = f"source_{sanitize_slug(str(stage['name']))}"
        if template_id in used_template_ids:
            template_id += f"_{sanitize_slug(stage['source_stage_id'])}"
        used_template_ids.add(template_id)
        templates.append(
            {
                "id": template_id,
                "name": stage["name"],
                "source": source_project,
                **stage_folders.for_source(source_by_stage_id[stage["source_stage_id"]]),
                "component_source": stage["name"],
                "description": "Editable static layout. Source-stage motion and hazards are not included.",
                "thumbnail": stage.get("thumbnail", ""),
                "component_count": stage.get("component_count", 0),
                "stage_slug": stage["slug"],
            }
        )
    return templates


def component_source_catalog(
    definitions: dict[str, dict],
    templates: list[dict],
) -> list[dict]:
    template_by_source = {
        str(template.get("component_source") or ""): template
        for template in templates
    }
    grouped: dict[str, dict] = {}
    for definition in definitions.values():
        if (definition.get("reusable") is False
                or definition.get("catalogAvailability", {}).get("available") is False):
            continue
        source = definition.get("source") if isinstance(definition.get("source"), dict) else {}
        source_name = str(source.get("stage") or source.get("project") or "Authoring")
        group = grouped.setdefault(
            source_name,
            {
                "id": sanitize_slug(source_name),
                "name": source_name,
                "component_count": 0,
                "gameplay_count": 0,
                "decorative_count": 0,
                "proof_states": {},
                "template_id": "",
            },
        )
        group["component_count"] += 1
        if definition.get("kind") == "decorative":
            group["decorative_count"] += 1
        else:
            group["gameplay_count"] += 1
        proof = definition.get("crossHostDolphinProof")
        if isinstance(proof, dict):
            proof_state = str(proof.get("state") or "").strip()
            if proof_state:
                group["proof_states"][proof_state] = (
                    int(group["proof_states"].get(proof_state, 0)) + 1
                )
        template = template_by_source.get(source_name)
        if template:
            group["template_id"] = template["id"]
    return sorted(grouped.values(), key=lambda entry: str(entry["name"]).casefold())


def repo_stage_payload() -> dict:
    capabilities = authoring_capabilities_payload()
    stages = list_stage_library()
    definitions = component_definitions()
    templates = editable_stage_templates(stages)
    slots = []
    for slot in build_stage_iso.tournament_stage_slots():
        slot_payload = {
            "slot_id": slot["slot_id"],
            "label": slot["slot_label"],
            "slot_index": slot["slot_index"],
            "target_name": slot["target_name"],
            "default_stage": "",
            "stage_name": "",
        }
        if slot["slot_id"] == "battlefield" and DEFAULT_BATTLEFIELD_STAGE.is_file():
            slot_payload["default_stage"] = "meta_stage_test_suite/13_battlefield_original"
            slot_payload["stage_name"] = "Battlefield Original"
        slots.append(slot_payload)
    return {
        "stages": stages,
        "component_definitions": definitions,
        "stage_templates": templates,
        "component_sources": component_source_catalog(definitions, templates),
        "stage_packs": list_stage_packs(stages),
        "stage_tree": build_stage_tree(stages),
        "tournament_slots": slots,
        "playtest_iso_capacity": capabilities["playtest_iso"]["capacity"],
        "package_capacity": capabilities["package"]["capacity"],
        "authoring_capabilities": capabilities,
    }


def prepare_stage_payload(raw_payload: dict) -> dict:
    if is_editor_format(raw_payload):
        return convert_editor_json(raw_payload)
    return raw_payload


def validate_authoring_stage_payload(stage_data: dict, *, source: str | None = None) -> dict:
    return validate_stage_authoring(prepare_stage_payload(stage_data), source=source)


def validate_authoring_stage_file(path: Path) -> dict:
    return validate_authoring_stage_payload(read_stage_json(path), source=str(path))


def build_current_stage(stage_data: dict) -> dict:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    builder_data = validate_authoring_stage_payload(stage_data)
    write_json_atomic(CURRENT_STAGE_JSON, builder_data)
    base_iso = build_stage_iso.resolve_base_iso(None)
    build_stage_iso.ensure_raw_assets(base_iso, RAW_DIR)
    _saved_stage, validation = build_stage_iso.build_stage_dat(
        CURRENT_STAGE_JSON,
        CURRENT_STAGE_DAT,
        RAW_DIR,
    )
    return {
        "stage_name": stage_name(builder_data),
        "dat_path": str(CURRENT_STAGE_DAT),
        "dat_size": CURRENT_STAGE_DAT.stat().st_size,
        "dat_validation": validation,
    }


def build_current_iso() -> dict:
    if not CURRENT_STAGE_JSON.is_file():
        raise RuntimeError("No stage JSON found. Run /api/build first.")
    validate_authoring_stage_file(CURRENT_STAGE_JSON)
    summary = build_stage_iso.build_stage_iso(
        stage_json=CURRENT_STAGE_JSON,
        dat_output=CURRENT_STAGE_DAT,
        output_iso=CURRENT_STAGE_ISO,
        base_iso=None,
        dol_path=build_stage_iso.DEFAULT_DOL,
        offsets_path=build_stage_iso.default_offsets_path(),
        raw_dir=RAW_DIR,
    )
    persist_build_manifest(summary)
    return summary


def persist_build_manifest(
    summary: dict,
    *,
    manifest_path: Path = CURRENT_STAGE_MANIFEST,
) -> Path:
    return write_json_atomic(manifest_path, summary, sort_keys=True)


def _validate_manifest_file(
    summary: dict,
    *,
    manifest_key: str,
    path_key: str,
    expected_path: Path | None = None,
) -> None:
    manifest = summary.get(manifest_key)
    if not isinstance(manifest, dict):
        raise RuntimeError(f"{manifest_key} manifest is missing")

    raw_path = summary.get(path_key)
    if not isinstance(raw_path, str) or not raw_path:
        raise RuntimeError(f"{path_key} is missing")
    resolved_path = Path(raw_path).expanduser().resolve()
    if expected_path is not None and resolved_path != expected_path.expanduser().resolve():
        raise RuntimeError(
            f"{path_key} {str(resolved_path)!r} does not match "
            f"{str(expected_path.expanduser().resolve())!r}"
        )
    if not resolved_path.is_file():
        raise RuntimeError(f"{path_key} does not exist: {resolved_path}")

    actual = build_stage_iso.file_manifest(resolved_path)
    for field in ("size", "sha1"):
        expected = manifest.get(field)
        if expected in (None, ""):
            raise RuntimeError(f"{manifest_key}.{field} is missing")
        if expected != actual[field]:
            raise RuntimeError(
                f"{manifest_key}.{field} {expected!r} does not match "
                f"actual {actual[field]!r}"
            )


def canonical_offsets_sidecar(iso_path: Path) -> Path:
    resolved_iso = iso_path.expanduser().resolve()
    return resolved_iso.with_name(resolved_iso.name + ".offsets.json")


def summary_offsets_path(summary: dict) -> Path:
    offsets_path = Path(str(summary.get("output_offsets") or "")).expanduser()
    if not offsets_path.is_absolute():
        offsets_path = (ROOT / offsets_path).resolve()
    return offsets_path.resolve()


def persist_meta_stage_runtime_package_summary(
    summary: dict,
    *,
    package_summary_path: Path | None = None,
    iso_path: Path | None = None,
    offsets_path: Path | None = None,
) -> Path:
    package_summary_path = package_summary_path or META_STAGE_RUNTIME_PACKAGE_SUMMARY
    iso_path = iso_path or META_STAGE_RUNTIME_ISO
    offsets_path = offsets_path or META_STAGE_RUNTIME_OFFSETS
    if summary.get("schema") != build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA:
        raise RuntimeError("Meta-stage visual archive build has no package summary")
    build_stage_iso.validate_stage_package_summary(summary, iso_path=iso_path)
    declared_offsets = summary_offsets_path(summary)
    if declared_offsets != offsets_path.expanduser().resolve():
        raise RuntimeError(
            f"Meta-stage package summary offsets {declared_offsets} do not match "
            f"{offsets_path.expanduser().resolve()}"
        )
    _validate_manifest_file(
        summary,
        manifest_key="output_offsets_file",
        path_key="output_offsets",
        expected_path=offsets_path,
    )
    return write_json_atomic(package_summary_path, summary, sort_keys=True)


def validate_current_iso_manifest(
    *,
    manifest_path: Path = CURRENT_STAGE_MANIFEST,
    iso_path: Path = CURRENT_STAGE_ISO,
) -> dict:
    if not iso_path.is_file():
        raise RuntimeError("No custom ISO found. Run /api/inject first.")
    if not manifest_path.is_file():
        raise RuntimeError(f"Build manifest is missing: {manifest_path}")

    summary = json.loads(manifest_path.read_text())
    if summary.get("schema") == build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA:
        build_stage_iso.validate_stage_package_summary(summary, iso_path=iso_path)
    elif summary.get("schema") not in {
        build_stage_iso.SINGLE_STAGE_BUILD_SCHEMA,
        build_stage_iso.TOURNAMENT_STAGE_BUILD_SCHEMA,
    }:
        raise RuntimeError(f"Unsupported build manifest schema: {summary.get('schema')!r}")
    else:
        _validate_manifest_file(
            summary,
            manifest_key="output_iso_file",
            path_key="output_iso",
            expected_path=iso_path,
        )

    _validate_manifest_file(
        summary,
        manifest_key="output_offsets_file",
        path_key="output_offsets",
    )
    offsets_path = summary_offsets_path(summary)
    canonical_offsets = canonical_offsets_sidecar(iso_path)
    if offsets_path.resolve() != canonical_offsets:
        raise RuntimeError(
            f"output_offsets {offsets_path} is not the canonical sidecar "
            f"for {iso_path}: {canonical_offsets}"
        )
    return summary


def parse_launch_options(payload: dict | None = None) -> dict:
    raw_options = payload if isinstance(payload, dict) else {}
    platform = str(
        raw_options.get("proof_platform")
        or raw_options.get("launch_platform")
        or os.environ.get("STAGE_EDITOR_PROOF_PLATFORM")
        or "headless"
    )
    if platform not in {"headless", "macos"}:
        raise RuntimeError("Proof launch platform must be 'headless' or 'macos'")

    raw_dolphin = (
        raw_options.get("dolphin")
        or raw_options.get("proof_dolphin")
        or raw_options.get("launch_dolphin")
        or os.environ.get("STAGE_EDITOR_DOLPHIN")
    )
    dolphin = str(raw_dolphin).strip() if raw_dolphin not in (None, "") else None
    return {"platform": platform, "dolphin": dolphin}


def requested_clean_dolphin_launch(payload: dict | None) -> bool:
    if not isinstance(payload, dict):
        return sys.platform == "win32"
    mode = str(
        payload.get("launch_mode")
        or payload.get("preview_mode")
        or payload.get("preview_dolphin")
        or ""
    ).strip()
    return (not mode and sys.platform == "win32") or mode in {"clean_dolphin", "stock_dolphin", "applications_dolphin", "slippi", "slippi_dolphin"} or (
        payload.get("use_clean_dolphin") is True
    )


def requested_play_with_sound(payload: dict | None) -> bool:
    if not isinstance(payload, dict):
        return False
    launch_options = payload.get("launch_options")
    if isinstance(launch_options, dict):
        return launch_options.get("play_with_sound") is True
    # Accept the original request shape for older editor clients.
    raw_options = payload.get("options")
    if not isinstance(raw_options, dict):
        raw_options = payload
    return raw_options.get("play_with_sound") is True


def clean_dolphin_app_path(payload: dict | None = None) -> str:
    raw_options = payload if isinstance(payload, dict) else {}
    raw_dolphin = (
        raw_options.get("clean_dolphin")
        or raw_options.get("stock_dolphin")
        or os.environ.get("STAGE_EDITOR_CLEAN_DOLPHIN")
        or "/Applications/Dolphin.app"
    )
    return str(raw_dolphin).strip()


def command_option(command: list[str], name: str) -> str | None:
    prefix = f"{name}="
    for index, value in enumerate(command):
        if value == name and index + 1 < len(command):
            return command[index + 1]
        if value.startswith(prefix):
            return value[len(prefix) :]
    return None


def proof_command_context(command: list[str]) -> dict:
    platform = command_option(command, "--platform") or "headless"
    dolphin_override = command_option(command, "--dolphin")
    offsets_override = command_option(command, "--offsets")
    dolphin_binary = Path(dolphin_override).expanduser().resolve() if dolphin_override else DEFAULT_DOLPHIN_BINARY
    runner = (
        "run_stage_package_visual_probes"
        if any("run_stage_package_visual_probes.py" in item for item in command)
        else "run-scenario"
    )
    return {
        "command": command,
        "runner": runner,
        "automated": True,
        "platform": platform,
        "dolphin_binary": build_stage_iso.file_manifest(dolphin_binary),
        "offsets": (
            build_stage_iso.file_manifest(Path(offsets_override).expanduser())
            if offsets_override
            else None
        ),
        "uses_explicit_dolphin": bool(dolphin_override),
        "uses_explicit_offsets": bool(offsets_override),
        "runtime_profile": (
            "headless_harness" if platform == "headless" else "macos_scenario_harness"
        ),
        "uses_visible_windowing": platform == "macos",
        "manual_launch": False,
        "user_visible_dolphin_confirmed": False,
        "scenario": command_option(command, "--scenario"),
    }


def proof_launch_message(prefix: str, receipt: dict, *, package_aware: bool = False) -> str:
    proof = receipt.get("proof") if isinstance(receipt, dict) else None
    platform = proof.get("platform") if isinstance(proof, dict) else None
    runtime = "macOS/windowed" if platform == "macos" else "headless"
    package_note = " package-aware" if package_aware else ""
    return f"{prefix} Dolphin {runtime}{package_note} proof run"


def stage_launch_summary(stage: dict | None) -> dict | None:
    if not isinstance(stage, dict):
        return None
    keep_keys = (
        "package_index",
        "stage_name",
        "stage_slug",
        "stage_json",
        "stage_json_file",
        "dat_path",
        "dat_file",
        "dat_size",
        "slot_id",
        "slot_label",
        "slot_index",
        "load_id",
        "custom_dat_name",
        "custom_dat_path",
        "runtime_stage_id",
        "physical_stage_id",
        "runtime_target_name",
        "iso_dat",
        "thumbnail",
        "menu_icon",
        "menu_name",
        "menu_color",
        "menu_style",
        "motion_platforms",
    )
    return {key: stage[key] for key in keep_keys if key in stage}


def default_launch_stage(summary: dict) -> dict | None:
    if summary.get("schema") == build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA:
        stages = summary.get("stages")
        if isinstance(stages, list) and stages:
            return stages[0] if isinstance(stages[0], dict) else None
        return None
    if "assignment" not in summary:
        return None
    return {
        "stage_name": summary.get("stage_name"),
        "stage_json": summary.get("stage_json"),
        "stage_json_file": summary.get("stage_json_file"),
        "dat_path": summary.get("dat_path"),
        "dat_file": summary.get("dat_file"),
        "dat_size": summary.get("dat_size"),
        "slot_index": summary.get("assignment", {}).get("slot_index")
        if isinstance(summary.get("assignment"), dict)
        else None,
        "load_id": summary.get("assignment", {}).get("load_id")
        if isinstance(summary.get("assignment"), dict)
        else None,
        "custom_dat_name": summary.get("assignment", {}).get("custom_dat_name")
        if isinstance(summary.get("assignment"), dict)
        else None,
        "custom_dat_path": summary.get("assignment", {}).get("custom_dat_path")
        if isinstance(summary.get("assignment"), dict)
        else None,
        "runtime_stage_id": summary.get("assignment", {}).get("runtime_stage_id")
        if isinstance(summary.get("assignment"), dict)
        else None,
        "physical_stage_id": summary.get("assignment", {}).get("physical_stage_id")
        if isinstance(summary.get("assignment"), dict)
        else None,
        "iso_dat": summary.get("iso_dat"),
        "thumbnail": summary.get("thumbnail"),
    }


def build_launch_receipt(
    *,
    summary: dict,
    manifest_path: Path,
    iso_path: Path,
    command: list[str],
    pid: int,
    selected_stage: dict | None = None,
    output_dir: Path | None = None,
    report_path: Path | None = None,
) -> dict:
    offsets_path = summary_offsets_path(summary)
    return {
        "schema": LAUNCH_RECEIPT_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "workspace": str(ROOT),
        "pid": pid,
        "build_schema": summary.get("schema"),
        "build_id": summary.get("build_id"),
        "build_provenance": summary.get("build_provenance"),
        "stage_count": summary.get("stage_count", 1),
        "capacity": summary.get("capacity"),
        "runtime_options": summary.get("runtime_options", {}),
        "iso": build_stage_iso.file_manifest(iso_path),
        "manifest": build_stage_iso.file_manifest(manifest_path),
        "offsets": build_stage_iso.file_manifest(offsets_path),
        "proof": proof_command_context(command),
        "selected_stage": stage_launch_summary(selected_stage or default_launch_stage(summary)),
        "proof_output_dir": str(output_dir) if output_dir is not None else None,
        "proof_report_path": str(report_path) if report_path is not None else None,
    }


def write_launch_receipt(receipt: dict, receipt_path: Path) -> Path:
    return write_json_atomic(receipt_path, receipt, sort_keys=True)


def build_proof_command(
    *,
    scenario: Path,
    iso_path: Path,
    offsets_path: Path,
    payload: dict | None = None,
) -> list[str]:
    options = parse_launch_options(payload)
    command = [
        sys.executable,
        str(DOLPHIN_AGENT),
        "run-scenario",
        "--scenario",
        str(scenario),
        "--iso",
        str(iso_path),
        "--offsets",
        str(offsets_path),
        "--platform",
        options["platform"],
    ]
    if options["dolphin"]:
        command.extend(["--dolphin", options["dolphin"]])
    return command


def build_clean_dolphin_command(
    *,
    iso_path: Path,
    offsets_path: Path,
    payload: dict | None = None,
    manifest_path: Path | None = None,
    summary: dict | None = None,
    kill_existing: bool = True,
) -> list[str]:
    command = [
        sys.executable,
        str(DOLPHIN_AGENT),
        "launch-manual",
        "--iso",
        str(iso_path),
        "--offsets",
        str(offsets_path),
        "--dolphin",
        clean_dolphin_app_path(payload),
        "--platform",
        "macos",
        "--input-profile",
        "adapter",
        "--allow-uninstrumented",
        "--detach",
    ]
    if kill_existing:
        command.insert(-1, "--kill-existing-dolphin")
    if (
        manifest_path is not None
        and isinstance(summary, dict)
        and summary.get("schema") == build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA
    ):
        command.extend(["--package-summary", str(manifest_path)])
    if requested_play_with_sound(payload):
        for override in (
            "Dolphin.DSP.Backend=Cubeb",
            "Dolphin.DSP.Volume=100",
            "Dolphin.DSP.Muted=False",
            "Dolphin.DSP.MuteOnDisabledSpeedLimit=False",
        ):
            command.extend(["--config", override])
    return command


def launch_clean_dolphin(
    *,
    payload: dict | None = None,
    manifest_path: Path | None = None,
    iso_path: Path | None = None,
    receipt_path: Path | None = None,
) -> CleanDolphinLaunch:
    manifest_path = manifest_path or CURRENT_STAGE_MANIFEST
    iso_path = iso_path or CURRENT_STAGE_ISO
    receipt_path = receipt_path or CURRENT_STAGE_LAUNCH_RECEIPT
    summary = validate_current_iso_manifest(manifest_path=manifest_path, iso_path=iso_path)
    if sys.platform == "win32":
        receipt = desktop_dolphin.launch(iso_path=iso_path, output_dir=receipt_path.parent, payload=payload)
        write_launch_receipt(receipt, receipt_path)
        return CleanDolphinLaunch(pid=receipt["pid"], command=receipt["command"],
                                  receipt=receipt, receipt_path=receipt_path)
    command = build_clean_dolphin_command(
        iso_path=iso_path,
        offsets_path=summary_offsets_path(summary),
        payload=payload,
        manifest_path=manifest_path,
        summary=summary,
    )
    completed = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(details or f"clean Dolphin launch failed with exit code {completed.returncode}")
    try:
        output = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"clean Dolphin launch returned invalid JSON: {completed.stdout!r}") from exc
    receipt = output.get("receipt")
    if not isinstance(receipt, dict):
        raise RuntimeError("clean Dolphin launch did not return a receipt")
    pid = output.get("pid")
    if not isinstance(pid, int):
        raise RuntimeError("clean Dolphin launch did not return a process id")
    write_launch_receipt(receipt, receipt_path)
    return CleanDolphinLaunch(
        pid=pid,
        command=command,
        receipt=receipt,
        receipt_path=receipt_path,
    )


def selected_stage_json_by_slot(payload: dict | None) -> dict[str, Path]:
    raw_slots = payload.get("slots") if isinstance(payload, dict) else None
    if not isinstance(raw_slots, dict):
        raw_slots = {}

    selected: dict[str, Path] = {}
    for slot in build_stage_iso.tournament_stage_slots():
        slot_id = str(slot["slot_id"])
        slug = str(raw_slots.get(slot_id) or "").strip()
        if not slug:
            continue
        path = stage_json_path_from_slug(slug)
        if slug.split("/", 1)[0] == "neutral_templates":
            raise RuntimeError("Include original stages using the original tournament stages option")
        if not is_stage_library_file(path):
            raise RuntimeError(f"Stage not found for {slot_id}: {slug}")
        selected[slot_id] = path
    return selected


def build_tournament_iso(payload: dict | None) -> dict:
    selected = selected_stage_json_by_slot(payload)
    if not selected:
        if is_stage_library_file(DEFAULT_BATTLEFIELD_STAGE):
            selected["battlefield"] = DEFAULT_BATTLEFIELD_STAGE
    for stage_json in selected.values():
        validate_authoring_stage_file(stage_json)
    summary = build_stage_iso.build_tournament_stage_iso(
        slot_stage_json=selected,
        dat_output_dir=TOURNAMENT_DAT_DIR,
        output_iso=CURRENT_STAGE_ISO,
        base_iso=None,
        dol_path=build_stage_iso.DEFAULT_DOL,
        offsets_path=build_stage_iso.default_offsets_path(),
        raw_dir=RAW_DIR,
    )
    persist_build_manifest(summary)
    return summary


def selected_stage_json_list(payload: dict | None, *, enforce_capacity: bool = True) -> list[Path]:
    raw_stages = payload.get("stages") if isinstance(payload, dict) else None
    if raw_stages is None:
        raw_stages = [stage["slug"] for stage in list_stage_library()]
    if not isinstance(raw_stages, list):
        raise RuntimeError("Package stages must be an ordered list")

    selected: list[Path] = []
    seen: set[str] = set()
    for raw_slug in raw_stages:
        if isinstance(raw_slug, dict):
            raw_slug = raw_slug.get("slug") or raw_slug.get("path") or raw_slug.get("relative_path")
        slug = "/".join(sanitize_stage_path_parts(str(raw_slug or "")))
        if not slug or slug in seen:
            continue
        seen.add(slug)
        if slug.split("/", 1)[0] == "neutral_templates":
            raise RuntimeError("Include original stages using the original tournament stages option")
        path = stage_json_path_from_slug(slug)
        if not is_stage_library_file(path):
            raise RuntimeError(f"Stage not found: {raw_slug}")
        selected.append(path)
    include_original_tournament_stages = False
    external_stage_count = 0
    external_stage_ids = ()
    if enforce_capacity:
        options = package_build_options(payload)
        include_original_tournament_stages = options[
            "include_original_tournament_stages"
        ]
        external_stage_count = len(options["external_stage_ids"])
        external_stage_ids = options["external_stage_ids"]
    capacity = (
        package_custom_stage_capacity(
            include_original_tournament_stages=include_original_tournament_stages,
            external_stage_count=external_stage_count,
            external_stage_ids=external_stage_ids,
        )
        if enforce_capacity
        else 0
    )
    if enforce_capacity and len(selected) > capacity:
        reservations = []
        if include_original_tournament_stages:
            reservations.append(
                f"{ORIGINAL_TOURNAMENT_STAGE_COUNT} original tournament stages"
            )
        if external_stage_count:
            reservations.append(f"{external_stage_count} imported stages")
        reservation = (
            f" after reserving slots for {' and '.join(reservations)}"
            if reservations
            else ""
        )
        raise RuntimeError(
            f"Selected {len(selected)} stages, but the current SSS package "
            f"supports {capacity} custom stages{reservation}"
        )
    return selected


def selected_meta_stage_json_list(payload: dict | None) -> list[Path]:
    selected = selected_stage_json_list(payload, enforce_capacity=False)
    if not selected:
        options = package_build_options(payload)
        if (not options["include_original_tournament_stages"]
                and not options["external_stage_ids"]):
            raise RuntimeError("Select at least one saved, imported, or original stage to build")
    return selected


def saved_pack_options(raw_options: dict, *, known_external_ids=None) -> dict:
    settings = package_build_options({"options": raw_options}, known_external_ids=known_external_ids)
    if "content_profile" in raw_options:
        choice = raw_options["content_profile"]
        if choice not in ("stock", "curated"):
            raise RuntimeError("Choose Retail Melee or Sam's mod pack as the content source.")
        settings["content_profile"] = choice
    return settings


def package_build_options(payload: dict | None, *, known_external_ids=None) -> dict:
    option_names = {
        "ucf",
        "unlock_all_characters",
        "unlock_all_trophies",
        "boot_to_vs_css",
        "disable_items",
        "disable_rumble",
        "play_with_sound",
        "autostart_single_stage_preview",
        "include_original_tournament_stages",
        "external_stage_ids",
        "external_stage_music",
        "tournament_stocks",
        "tournament_timer_minutes",
    }
    raw_options: dict = {}
    if isinstance(payload, dict):
        top_level_options = {
            name: payload[name] for name in option_names if name in payload
        }
        if "options" in payload:
            nested_options = payload["options"]
            if not isinstance(nested_options, dict):
                raise RuntimeError("options must be an object")
            if top_level_options:
                raise RuntimeError(
                    "Build options must use either payload.options or top-level "
                    "option keys, not both"
                )
            raw_options = nested_options
        else:
            raw_options = top_level_options

    def bool_option(name: str, default: bool) -> bool:
        value = raw_options.get(name, default)
        if isinstance(value, bool):
            return value
        if value in (0, 1):
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().casefold()
            if normalized in {"true", "1", "yes", "on"}:
                return True
            if normalized in {"false", "0", "no", "off"}:
                return False
        raise RuntimeError(f"{name} option must be a boolean")

    try:
        tournament_stocks = int(raw_options.get("tournament_stocks", 4) or 4)
        tournament_timer_minutes = int(raw_options.get("tournament_timer_minutes", 8) or 8)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Tournament stock and timer options must be integers") from exc
    raw_external_stage_ids = raw_options.get("external_stage_ids", [])
    if not isinstance(raw_external_stage_ids, list):
        raise RuntimeError("external_stage_ids option must be a list")
    if not all(isinstance(stage_id, str) for stage_id in raw_external_stage_ids):
        raise RuntimeError("external_stage_ids entries must be strings")
    selected_ids = list(dict.fromkeys(raw_external_stage_ids))
    if selected_ids and (known_external_ids is None or not set(selected_ids) <= known_external_ids):
        selected_ids = [stage["id"] for stage in external_stage_catalog.selected_external_stages(selected_ids)]
    raw_external_stage_music = raw_options.get("external_stage_music", {})
    if not isinstance(raw_external_stage_music, dict):
        raise RuntimeError("external_stage_music option must be an object")
    if raw_external_stage_music and known_external_ids is None:
        known_external_ids = {stage["id"] for stage in external_stage_catalog.external_stage_catalog()["stages"]}
    unknown_music_stage_ids = sorted(set(raw_external_stage_music) - (known_external_ids or set()))
    if unknown_music_stage_ids:
        raise RuntimeError(
            f"external_stage_music references unknown stage: {unknown_music_stage_ids[0]}"
        )
    external_stage_music = {
        str(stage_id): music_catalog.normalize_playlist(raw_playlist)
        for stage_id, raw_playlist in raw_external_stage_music.items()
    }
    return {
        "ucf": bool_option("ucf", True),
        "unlock_all_characters": bool_option("unlock_all_characters", True),
        "unlock_all_trophies": bool_option("unlock_all_trophies", True),
        "boot_to_vs_css": bool_option("boot_to_vs_css", True),
        "disable_items": bool_option("disable_items", True),
        "disable_rumble": bool_option("disable_rumble", True),
        "play_with_sound": bool_option("play_with_sound", False),
        "autostart_single_stage_preview": bool_option(
            "autostart_single_stage_preview", False
        ),
        "include_original_tournament_stages": bool_option(
            "include_original_tournament_stages", False
        ),
        "external_stage_ids": selected_ids,
        "external_stage_music": external_stage_music,
        "tournament_stocks": tournament_stocks,
        "tournament_timer_minutes": tournament_timer_minutes,
    }


def build_package_iso(payload: dict | None) -> dict:
    selected = selected_stage_json_list(payload)
    for stage_json in selected:
        validate_authoring_stage_file(stage_json)
    options = package_build_options(payload)
    summary = build_stage_iso.build_stage_package_iso(
        stage_json_paths=selected,
        dat_output_dir=PACKAGE_DAT_DIR,
        output_iso=PACKAGE_STAGE_ISO,
        base_iso=None,
        dol_path=build_stage_iso.DEFAULT_DOL,
        offsets_path=build_stage_iso.default_offsets_path(),
        raw_dir=RAW_DIR,
        apply_ucf=options["ucf"],
        unlock_all_characters=options["unlock_all_characters"],
        unlock_all_trophies=options["unlock_all_trophies"],
        boot_to_vs_css=options["boot_to_vs_css"],
        disable_items=options["disable_items"],
        disable_rumble=options["disable_rumble"],
        include_original_tournament_stages=options[
            "include_original_tournament_stages"
        ],
        external_stage_ids=options["external_stage_ids"],
        external_stage_music=options["external_stage_music"],
        autostart_single_slot=options["autostart_single_stage_preview"],
        tournament_stocks=options["tournament_stocks"],
        tournament_timer_minutes=options["tournament_timer_minutes"],
    )
    persist_build_manifest(summary, manifest_path=PACKAGE_STAGE_MANIFEST)
    return summary


from tools import build_artifact_cache  # noqa: E402
from tools.build_publication import StagedOutputs  # noqa: E402


@serialized_source_pack_build
@build_artifact_cache.cached_build
def build_meta_stage_bundle(payload: dict | None) -> dict:
    cache = build_artifact_cache.current()
    build_progress("capacity", "Checking the selected stages against stage-select capacity")
    selected = selected_meta_stage_json_list(payload)
    runtime_options = package_build_options(payload)
    include_original_tournament_stages = runtime_options[
        "include_original_tournament_stages"
    ]
    capacity = package_custom_stage_capacity(
        include_original_tournament_stages=include_original_tournament_stages,
        external_stage_count=len(runtime_options["external_stage_ids"]),
        external_stage_ids=runtime_options["external_stage_ids"],
    )
    if len(selected) > capacity:
        reservations = []
        if include_original_tournament_stages:
            reservations.append(
                f"{ORIGINAL_TOURNAMENT_STAGE_COUNT} original tournament stages"
            )
        if runtime_options["external_stage_ids"]:
            reservations.append(
                f"{len(runtime_options['external_stage_ids'])} imported stages"
            )
        reservation = f" while including {' and '.join(reservations)}" if reservations else ""
        raise RuntimeError(
            f"Selected {len(selected)} stages, but the current SSS package{reservation} "
            f"supports at most {capacity} custom stages"
        )
    # Bind hidden sources by compiled index. A user can also select the same
    # Hyrule source file as a visible stage without hiding or renaming that copy.
    protected_templates: dict[int, str] = {}
    if include_original_tournament_stages:
        for template_id in build_stage_iso.NEUTRAL_TEMPLATE_IDS:
            path = (STAGES_DIR / "neutral_templates" / f"{template_id}.json").resolve()
            if not path.is_file():
                raise RuntimeError(f"Neutral stage template is missing: {path}")
            protected_templates[len(selected)] = template_id
            selected.append(path)
    installed_external_ids = {stage["id"] for stage in build_stage_iso.selected_stages_with_skins(
        runtime_options["external_stage_ids"], include_originals=include_original_tournament_stages)}
    for template_id, relative_path in build_stage_iso.EXTERNAL_TEMPLATE_SOURCES.items():
        if template_id not in installed_external_ids:
            continue
        path = (STAGES_DIR / relative_path).resolve()
        if not path.is_file():
            raise RuntimeError(f"Imported editable stage template is missing: {path}")
        protected_templates[len(selected)] = template_id
        selected.append(path)
    META_STAGE_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with cache.measure("stage_input_hashing"):
        stage_keys = [cache.stage_key(
            cache.read_json_input(path), stage_path=path, raw_dir=RAW_DIR,
            extra={"format": "grcs-v1", "protected_template": protected_templates.get(index, "")},
        ) for index, path in enumerate(selected)]
        bundle_key = build_artifact_cache.digest({
            "format": "bundle-v2", "stages": list(zip(map(str, selected), stage_keys)),
            "output": str(META_STAGE_OUTPUT_DIR.resolve()),
        })
    cached_bundle = cache.load("bundle", bundle_key)
    if cached_bundle is not None:
        files, metadata = cached_bundle
        with cache.measure("bundle_cache_validation"):
            valid = all(cache.fingerprint(Path(entry["path"])) == entry for entry in metadata["outputs"])
        if valid:
            summary = json.loads(files["summary.json"])
            summary["runtime_options"] = runtime_options
            summary.update(cache.report())
            build_progress("cache", f"Reusing all {len(selected)} unchanged stage packages and their bundle")
            write_json_atomic(META_STAGE_BUILD_SUMMARY, summary, sort_keys=True)
            summary["summary_file"] = build_stage_iso.file_manifest(META_STAGE_BUILD_SUMMARY)
            return summary
        cache.counts["bundle"]["hits"] -= 1
        cache.counts["bundle"]["misses"] += 1
    # History outlives the managed package files and changes of selected pack.
    # Only exact binaries accepted by the compatibility verifier may authorize
    # rebinding a save; summary names and hashes alone are not compatibility.
    package_history = META_STAGE_OUTPUT_DIR / "package-history"
    package_history.mkdir(parents=True, exist_ok=True)

    def remember_package(package: bytes) -> None:
        from tools.ingame_collision_import import source_package_identity
        try:
            identity = source_package_identity(package)
        except ValueError:
            return
        # Retain shaped/v7 sources for lossless card import too. Archiving does
        # not authorize save rebinding; the migration verifier below still does.
        path = package_history / f"{identity['stage_id_hash']}-{identity['package_sha1']}.grcs"
        if not path.is_file() or path.read_bytes() != package:
            write_bytes_atomic(path, package)

    previous_bindings = []
    if META_STAGE_BUILD_SUMMARY.is_file():
        try:
            previous_summary = json.loads(META_STAGE_BUILD_SUMMARY.read_text())
            previous_bindings = previous_summary.get("palette_compatibility", [])
            previous_stages = previous_summary.get("stages", [])
            if not isinstance(previous_bindings, list):
                previous_bindings = []
            if not isinstance(previous_stages, list):
                previous_stages = []
        except (OSError, ValueError, TypeError, AttributeError):
            previous_stages = []
        for entry in previous_stages:
            try:
                path = Path(entry["package_file"]["path"])
                if path.parent.resolve() == META_STAGE_OUTPUT_DIR.resolve() and path.is_file():
                    remember_package(path.read_bytes())
            except (OSError, ValueError, KeyError, TypeError):
                continue
    with StagedOutputs(META_STAGE_OUTPUT_DIR) as outputs:
        def stage_output(path: Path, content: bytes) -> dict:
            candidate = outputs.write(path, content)
            return {**build_stage_iso.file_manifest(candidate), "path": str(path.resolve())}

        def json_output(path: Path, payload: object) -> dict:
            content = (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
            return stage_output(path, content)

        stage_summaries: list[dict] = []
        bundle_entries: list[meta_stage_compiler.MetaStageBundleEntry] = []
        selected_slugs: list[str] = []
        palette_compatibility = []
        for index, stage_json in enumerate(selected):
            protected_template = protected_templates.get(index, "")
            stage_slug = stage_slug_from_path(stage_json)
            selected_slugs.append(stage_slug)
            stage_id = "__".join(sanitize_stage_path_parts(stage_slug))
            if protected_template in build_stage_iso.EXTERNAL_TEMPLATE_SOURCES:
                stage_id = "external_template__" + protected_template
            cached_stage = cache.load("grcs", stage_keys[index])
            if cached_stage is None:
                build_progress("compile", f"Compiling {stage_slug} ({index + 1}/{len(selected)})")
                with cache.measure("grcs_compile"):
                    stage_data = validate_authoring_stage_file(stage_json)
                    if protected_template:
                        prefix = ("neutral_template_" if protected_template in build_stage_iso.NEUTRAL_TEMPLATE_IDS
                                  else "external_template_")
                        stage_data["id"] = prefix + protected_template
                    stage_data = stage_patcher.prepare_runtime_editor_stage(stage_data)
                    compiled = meta_stage_compiler.compile_stage(stage_data)
                    summary_bytes = (json.dumps(compiled.summary, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
                    cache.store("grcs", stage_keys[index], {"package.grcs": compiled.package, "summary.json": summary_bytes})
            else:
                build_progress("cache", f"Reusing {stage_slug} ({index + 1}/{len(selected)})")
                artifacts, _metadata = cached_stage
                summary_bytes = artifacts["summary.json"]
                compiled = meta_stage_compiler.CompiledMetaStage(
                    package=artifacts["package.grcs"], summary=json.loads(summary_bytes),
                )
            stage_hash = str(compiled.summary["stage"]["id_hash"]).lower().removeprefix("0x").zfill(8)
            for old_path in sorted(package_history.glob(f"{stage_hash}-*.grcs")):
                try:
                    old_package = old_path.read_bytes()
                    # A matching filename narrows the search, never proves identity.
                    old_sha = hashlib.sha1(old_package).hexdigest()
                    if old_path.name != f"{stage_hash}-{old_sha}.grcs":
                        continue
                    binding = palette_package_migration.validate_palette_expansion(old_package, compiled.package)
                except (OSError, palette_package_migration.PaletteExpansionError):
                    continue  # Authored changes and damaged history cannot migrate.
                if binding["stage_id_hash"] != stage_hash:
                    continue
                if binding["old_sha1"] != binding["new_sha1"]:
                    palette_compatibility.append(binding)
                for previous in previous_bindings:
                    if (isinstance(previous, dict)
                            and previous.get("stage_id_hash") == binding["stage_id_hash"]
                            and previous.get("new_sha1") == binding["old_sha1"]):
                        palette_compatibility.append({**previous, "new_sha1": binding["new_sha1"]})
            remember_package(compiled.package)
            package_path = META_STAGE_OUTPUT_DIR / f"{index:02d}-{stage_id}.grcs"
            summary_path = package_path.with_suffix(package_path.suffix + ".summary.json")
            package_manifest = stage_output(package_path, compiled.package)
            summary_manifest = stage_output(summary_path, summary_bytes)

            source = {
                "type": "stage_editor_saved_stage",
                "slug": stage_slug,
                "path": str(stage_json.resolve()),
            }
            bundle_entries.append(
                meta_stage_compiler.MetaStageBundleEntry(
                    stage_id=stage_id,
                    stage_name=str(compiled.summary["stage"]["name"]),
                    base_template=str(compiled.summary["stage"]["base_template"]),
                    source=json.dumps(source, sort_keys=True, separators=(",", ":")),
                    package=compiled.package,
                )
            )
            stage_summaries.append(
                {
                    "id": stage_id,
                    "index": index,
                    "stage_slug": stage_slug,
                    "stage_json": str(stage_json.resolve()),
                    "source": source,
                    "stage": compiled.summary["stage"],
                    "counts": compiled.summary["counts"],
                    "runtime_editor": compiled.summary["runtime_editor"],
                    "package_file": package_manifest,
                    "summary_file": summary_manifest,
                    "package_version": compiled.summary["package_format"]["version"],
                    "identity_version": (
                        meta_stage_compiler.EDITOR_BASE_IDENTITY_VERSION
                    ),
                    "package_sha1": compiled.summary["package_sha1"],
                    "authoring_sha256": cache.input_fingerprint(stage_json)["sha256"],
                    "protected_template": protected_template,
                    "surface_manifest_ok": compiled.summary["surface_manifest"]["ok"],
                }
            )

        build_progress("bundle", f"Writing the meta-stage bundle ({len(bundle_entries)} stages)")
        with cache.measure("bundle_assembly"):
            bundle = meta_stage_compiler.compile_stage_bundle(bundle_entries)
        bundle_manifest = stage_output(META_STAGE_BUNDLE, bundle.bundle)
        bundle_summary_manifest = json_output(META_STAGE_BUNDLE_SUMMARY, bundle.summary)
        palette_compatibility = list({
            (entry["stage_id_hash"], entry["package_version"], entry["old_sha1"]): entry
            for entry in palette_compatibility
        }.values())
        summary = {
            "schema": meta_stage_compiler.META_STAGE_BUILD_SCHEMA,
            "name": "Stage Editor Meta-Stage Build",
            "source": {
                "type": "stage_editor",
                "selected_stage_slugs": selected_slugs,
            },
            "runtime_options": runtime_options,
            "output_dir": str(META_STAGE_OUTPUT_DIR.resolve()),
            "stage_count": len(stage_summaries),
            "palette_compatibility": palette_compatibility,
            "stages": stage_summaries,
            "bundle": bundle.summary,
            "bundle_file": bundle_manifest,
            "bundle_summary_file": bundle_summary_manifest,
            "coverage": {
                "selected_stage_slugs": selected_slugs,
                "compiled_stage_ids": [stage["id"] for stage in stage_summaries],
            },
        }
        output_paths = [META_STAGE_BUNDLE, META_STAGE_BUNDLE_SUMMARY]
        for stage in stage_summaries:
            output_paths.extend(Path(stage[name]["path"]) for name in ("package_file", "summary_file"))
        summary.update(cache.report())
        json_output(META_STAGE_BUILD_SUMMARY, summary)
        active = {*output_paths, META_STAGE_BUILD_SUMMARY}
        obsolete = [path for path in META_STAGE_OUTPUT_DIR.iterdir()
                    if path.is_file() and path not in active
                    and (path.name.endswith(".grcs") or path.name.endswith(".grcs.summary.json"))]
        outputs.commit(remove=obsolete, verify=cache.check_inputs)
        cache.store("bundle", bundle_key, {"summary.json": build_artifact_cache.json_bytes(summary)},
                    {"outputs": [cache.fingerprint(path) for path in output_paths]})
        summary["summary_file"] = build_stage_iso.file_manifest(META_STAGE_BUILD_SUMMARY)
        return summary


def migrate_runtime_editor_palette(summary: dict) -> dict:
    """Preserve saved layouts after a verified library-only package upgrade."""
    if sys.platform == "win32":
        return {"changed": False, "management_supported": False,
                "reason": windows_card_management_note()}
    bindings = summary.get("palette_compatibility") or []
    if not bindings:
        return {"changed": False}
    with RUNTIME_EDITOR_CARD_WRITE_LOCK:
        # Flush before checking even existence: Dolphin may still hold the first
        # saved derivative in memory while its on-disk card is absent or empty.
        stop_dolphin_for_runtime_editor_card_write()
        if not RUNTIME_EDITOR_CARD_PATH.is_file():
            return {"changed": False}
        source = RUNTIME_EDITOR_CARD_PATH.read_bytes()
        rewritten, result = ingame_edit_card.rebase_palette_packages(source, bindings)
        if result["changed"]:
            RUNTIME_EDITOR_CARD_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            backup = RUNTIME_EDITOR_CARD_BACKUP_DIR / f"palette-upgrade.{timestamp}.gci"
            write_bytes_atomic(backup, source)
            write_bytes_atomic(RUNTIME_EDITOR_CARD_PATH, rewritten)
            result["backup_path"] = str(backup.resolve())
        return result


def meta_stage_preview_timeout_seconds(payload: dict | None) -> int:
    raw_options = payload if isinstance(payload, dict) else {}
    raw_timeout = raw_options.get("meta_preview_timeout_seconds")
    if raw_timeout in (None, ""):
        return max(30, META_STAGE_PREVIEW_TIMEOUT_SECONDS)
    try:
        timeout = int(raw_timeout)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("Meta-stage preview timeout must be an integer number of seconds") from exc
    if timeout < 30:
        raise RuntimeError("Meta-stage preview timeout must be at least 30 seconds")
    return timeout


def _looks_like_local_dependency_path(value: str) -> bool:
    if not value or value.startswith("data:") or "://" in value:
        return False
    suffix = Path(value).suffix.lower()
    return suffix in {".dat", ".json", ".usd", ".tpl", ".png"}


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    deduped: list[Path] = []
    for path in paths:
        key = str(path.expanduser().resolve())
        if key in seen:
            continue
        seen.add(key)
        deduped.append(Path(key))
    return deduped


def _candidate_dependency_paths(value: str, *, stage_json_path: Path | None = None) -> list[Path]:
    raw = value.strip()
    if not _looks_like_local_dependency_path(raw):
        return []
    path = Path(raw).expanduser()
    candidates: list[Path] = []
    if path.is_absolute():
        candidates.append(path)
    else:
        if stage_json_path is not None:
            base_path = stage_json_path if stage_json_path.is_dir() else stage_json_path.parent
            candidates.append(base_path / path)
        candidates.append(ROOT / path)
        candidates.append(SERVER_DIR / path)
        if path.suffix.lower() == ".dat":
            candidates.append(RAW_DIR / path.name)
    return _dedupe_paths(candidates)


def _resolve_dependency_path(value: str, *, stage_json_path: Path | None = None) -> Path | None:
    candidates = _candidate_dependency_paths(value, stage_json_path=stage_json_path)
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    return candidates[0].resolve() if candidates else None


def _runtime_dependency_path_from_key(
    key: str,
    value: str,
    *,
    parent_keys: tuple[str, ...],
    stage_json_path: Path | None,
) -> Path | None:
    normalized_key = key.replace("_", "").replace("-", "").casefold()
    normalized_parent_keys = {
        parent.replace("_", "").replace("-", "").casefold() for parent in parent_keys
    }
    if normalized_key == "modelasset":
        model_asset = value.strip()
        if not model_asset:
            return None
        for candidate in (
            _resolve_dependency_path(model_asset, stage_json_path=stage_json_path),
            _resolve_dependency_path(
                f"{model_asset}.json",
                stage_json_path=COMPONENT_ASSETS_DIR,
            ),
        ):
            if candidate is not None and candidate.is_file():
                return candidate
        return _resolve_dependency_path(model_asset, stage_json_path=stage_json_path)
    if normalized_key in {
        "sourcedat",
        "sourcedatpath",
        "sourcefiledat",
        "supportdat",
        "supportdatpath",
        "visualinventory",
        "visualinventorypath",
        "sourceinventory",
        "sourceinventorypath",
    }:
        return _resolve_dependency_path(value, stage_json_path=stage_json_path)
    if normalized_key in {"manifest", "manifestpath", "sourcemanifest", "sourcemanifestpath"}:
        if Path(value).suffix.lower() == ".json":
            return _resolve_dependency_path(value, stage_json_path=stage_json_path)
        return None
    if normalized_key == "path" and normalized_parent_keys.intersection(
        {"dat", "sourcedat", "supportdat", "sourcefile", "visualinventory"}
    ):
        return _resolve_dependency_path(value, stage_json_path=stage_json_path)
    if normalized_key == "file" and Path(value).suffix.lower() == ".dat":
        raw_path = Path(value).expanduser()
        if raw_path.is_absolute() and not raw_path.is_file():
            return None
        return _resolve_dependency_path(value, stage_json_path=stage_json_path)
    return None


def _collect_runtime_dependency_paths_from_payload(
    payload: object,
    *,
    stage_json_path: Path | None = None,
    parent_keys: tuple[str, ...] = (),
) -> list[Path]:
    paths: list[Path] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            if isinstance(value, str):
                path = _runtime_dependency_path_from_key(
                    str(key),
                    value,
                    parent_keys=parent_keys,
                    stage_json_path=stage_json_path,
                )
                if path is not None:
                    paths.append(path)
            elif isinstance(value, list):
                normalized_key = str(key).replace("_", "").replace("-", "").casefold()
                if normalized_key in {
                    "sourcedats",
                    "sourcedatcandidates",
                    "supportdats",
                    "supportdatpaths",
                    "visualinventories",
                }:
                    for item in value:
                        if isinstance(item, str):
                            path = _resolve_dependency_path(
                                item,
                                stage_json_path=stage_json_path,
                            )
                            if path is not None:
                                paths.append(path)
                paths.extend(
                    _collect_runtime_dependency_paths_from_payload(
                        value,
                        stage_json_path=stage_json_path,
                        parent_keys=(*parent_keys, str(key)),
                    )
                )
            elif isinstance(value, dict):
                paths.extend(
                    _collect_runtime_dependency_paths_from_payload(
                        value,
                        stage_json_path=stage_json_path,
                        parent_keys=(*parent_keys, str(key)),
                    )
                )
    elif isinstance(payload, list):
        for item in payload:
            paths.extend(
                _collect_runtime_dependency_paths_from_payload(
                    item,
                    stage_json_path=stage_json_path,
                    parent_keys=parent_keys,
                )
            )
    return paths


def _component_manifest_definitions(manifest: dict) -> list[dict]:
    definitions: list[dict] = []
    for key in ("definitions", "gameplay_components", "decorative_components"):
        raw_definitions = manifest.get(key)
        if not isinstance(raw_definitions, list):
            continue
        definitions.extend(
            definition for definition in raw_definitions if isinstance(definition, dict)
        )
    return definitions


def _component_definition_manifest_index() -> dict[str, tuple[Path, dict]]:
    index: dict[str, tuple[Path, dict]] = {}
    if not COMPONENT_MANIFESTS_DIR.is_dir():
        return index
    for manifest_path in sorted(COMPONENT_MANIFESTS_DIR.glob("*_manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        for definition in _component_manifest_definitions(manifest):
            definition_id = str(definition.get("id") or "")
            if definition_id:
                index.setdefault(definition_id, (manifest_path.resolve(), manifest))
    return index


def _stage_component_definition_ids(stage_data: dict) -> set[str]:
    definition_ids: set[str] = set()
    definitions = component_definitions()
    components = stage_data.get("components")
    if isinstance(components, list):
        for component in components:
            if not isinstance(component, dict):
                continue
            raw_id = (
                component.get("definitionId")
                or component.get("componentId")
                or component.get("component")
                or component.get("type")
            )
            if raw_id:
                definition_ids.add(str(raw_id))
    blocks = stage_data.get("blocks")
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            component = block.get("component")
            if isinstance(component, dict):
                raw_id = (
                    component.get("definitionId")
                    or component.get("componentId")
                    or component.get("component")
                    or component.get("type")
                )
                if raw_id:
                    definition_ids.add(str(raw_id))
            block_type = str(block.get("type") or "")
            if block_type in definitions:
                definition_ids.add(block_type)
    return definition_ids


def meta_stage_runtime_dependency_paths(stage_json_paths: list[Path]) -> list[Path]:
    """Return all source files reachable by selected stages' component visuals."""

    paths: list[Path] = []
    definitions = component_definitions()
    manifest_index = _component_definition_manifest_index()
    for stage_json_path in stage_json_paths:
        stage_json_path = stage_json_path.expanduser().resolve()
        stage_data = read_stage_json(stage_json_path)
        if not isinstance(stage_data, dict):
            raise RuntimeError(f"Stage JSON must contain an object: {stage_json_path}")
        paths.extend(
            _collect_runtime_dependency_paths_from_payload(
                stage_data,
                stage_json_path=stage_json_path,
            )
        )
        for definition_id in sorted(_stage_component_definition_ids(stage_data)):
            definition = definitions.get(definition_id)
            if isinstance(definition, dict):
                paths.extend(
                    _collect_runtime_dependency_paths_from_payload(
                        definition,
                        stage_json_path=stage_json_path,
                    )
                )
            manifest_entry = manifest_index.get(definition_id)
            if manifest_entry is None:
                continue
            manifest_path, manifest = manifest_entry
            paths.append(manifest_path)
            paths.extend(
                _collect_runtime_dependency_paths_from_payload(
                    manifest,
                    stage_json_path=manifest_path,
                )
            )
    return sorted(_dedupe_paths(paths), key=str)


def meta_stage_runtime_dependency_file_manifests(stage_json_paths: list[Path]) -> list[dict]:
    return [
        deterministic_file_manifest(path)
        for path in meta_stage_runtime_dependency_paths(stage_json_paths)
    ]


def meta_stage_runtime_asset_key(stage_json_paths: list[Path]) -> str:
    """Bind ISO reuse to the same complete visual inputs as its DAT caches."""
    cache = build_artifact_cache.current() or build_artifact_cache.BuildCache()
    return build_artifact_cache.digest({
        "library": cache.asset_key(RAW_DIR),
        "character_skins": build_stage_iso.character_skin_catalog.cache_key(cache),
        "stages": [cache.stage_key(cache.read_json_input(path), stage_path=path, raw_dir=RAW_DIR)
                   for path in stage_json_paths],
    })


def meta_stage_runtime_manifest_matches(
    manifest: dict,
    *,
    runtime_options: dict,
    bundle_path: Path,
    dol_path: Path,
    offsets_path: Path,
    stage_json_paths: list[Path],
    output_iso_path: Path = META_STAGE_RUNTIME_ISO,
    visual_builder_source_paths: list[Path] | None = None,
    visual_icon_source_paths: list[Path] | None = None,
) -> bool:
    if not isinstance(manifest, dict) or manifest.get("schema") != "melee.stage_builder.meta_runtime_iso/v1":
        return False
    recorded_options = manifest.get("runtime_options")
    if not isinstance(recorded_options, dict):
        return False
    # Sound belongs to the desktop launch profile and never changes ISO bytes.
    # Keep every game/build option in the comparison, including unknown keys.
    iso_options = lambda options: {key: value for key, value in options.items()
                                   if key != "play_with_sound"}
    if iso_options(recorded_options) != iso_options(runtime_options):
        return False
    if manifest.get("visual_archive_runtime_editor") is not True:
        return False
    if not manifest.get("asset_cache_key"):
        return False  # Legacy receipts lack palette/transitive visual coverage.
    if manifest["asset_cache_key"] != meta_stage_runtime_asset_key(stage_json_paths):
        return False
    bundle_file = manifest.get("embedded_bundle_file")
    source_dol_file = manifest.get("source_dol_file")
    offsets_file = manifest.get("offsets_file")
    output_iso_file = manifest.get("output_iso_file")
    visual_archive_sources = manifest.get("visual_archive_source_files")
    visual_builder_sources = manifest.get("visual_archive_builder_source_files")
    visual_icon_sources = manifest.get("visual_archive_icon_source_files")
    runtime_dependency_files = manifest.get("runtime_dependency_files")
    visual_archive_build = manifest.get("visual_archive_build")
    option_patch = manifest.get("option_patch")
    staging = option_patch.get("meta_runtime_staging") if isinstance(option_patch, dict) else None
    try:
        contract = build_stage_iso.meta_runtime_linker_contract(
            build_stage_iso.load_offsets(offsets_path)
        )
    except (FileNotFoundError, RuntimeError, ValueError, KeyError, TypeError):
        return False
    if not isinstance(staging, dict):
        return False
    if contract is None:
        if (
            staging.get("runtime_layout") != "source-linked"
            or staging.get("present") is not False
            or staging.get("staged") is not False
            or staging.get("header_rewritten") is not False
        ):
            return False
    elif (
        staging.get("present") is not True
        or staging.get("staged") is not True
        or staging.get("final_address") != contract["final_address"]
        or staging.get("load_address") != contract["load_address"]
        or staging.get("reserve_size") != contract["reserve_size"]
        or staging.get("linked_size") != contract["linked_size"]
        or not isinstance(staging.get("size"), int)
        or staging["size"] < contract["linked_size"]
        or staging["size"] > build_stage_iso.align_up(contract["linked_size"])
    ):
        return False
    if (
        not isinstance(bundle_file, dict)
        or not isinstance(source_dol_file, dict)
        or not isinstance(offsets_file, dict)
        or not isinstance(output_iso_file, dict)
        or not isinstance(visual_archive_sources, list)
        or not isinstance(visual_builder_sources, list)
        or not isinstance(visual_icon_sources, list)
        or not isinstance(runtime_dependency_files, list)
        or not isinstance(visual_archive_build, dict)
        or visual_archive_build.get("custom_stage_count") != len(stage_json_paths)
    ):
        return False
    try:
        expected_sources = [build_stage_iso.file_manifest(path) for path in stage_json_paths]
        expected_builder_sources = [
            build_stage_iso.file_manifest(path)
            for path in (
                visual_builder_source_paths
                if visual_builder_source_paths is not None
                else meta_stage_visual_builder_source_paths()
            )
        ]
        expected_icon_sources = [
            build_stage_iso.file_manifest(path)
            for path in (
                visual_icon_source_paths
                if visual_icon_source_paths is not None
                else meta_stage_visual_icon_source_paths(stage_json_paths)
            )
        ]
        expected_runtime_dependencies = meta_stage_runtime_dependency_file_manifests(
            stage_json_paths
        )
        with output_iso_path.open("rb") as handle:
            output_disc_header = build_decomp_iso.read_disc_header(handle)
        output_game_id, output_disc_title = build_decomp_iso.resolve_output_disc_identity()
        source_identity = lambda entry: (
            entry.get("path"),
            entry.get("exists"),
            entry.get("size"),
            entry.get("sha1"),
        )
        return (
            bundle_file.get("sha1") == build_stage_iso.file_manifest(bundle_path).get("sha1")
            and source_dol_file.get("sha1") == build_stage_iso.file_manifest(dol_path).get("sha1")
            and offsets_file.get("sha1")
            == build_stage_iso.file_manifest(offsets_path).get("sha1")
            and [source_identity(entry) for entry in visual_archive_sources]
            == [source_identity(entry) for entry in expected_sources]
            and [source_identity(entry) for entry in visual_builder_sources]
            == [source_identity(entry) for entry in expected_builder_sources]
            and [source_identity(entry) for entry in visual_icon_sources]
            == [source_identity(entry) for entry in expected_icon_sources]
            and runtime_dependency_files == expected_runtime_dependencies
            and output_iso_file.get("sha1")
            == build_stage_iso.file_manifest(output_iso_path).get("sha1")
            and output_disc_header.get("game_id") == output_game_id
            and output_disc_header.get("title") == output_disc_title
        )
    except (FileNotFoundError, RuntimeError):
        return False


write_meta_stage_embedded_bundle_dol = build_meta_stage_runtime_actions.write_meta_stage_embedded_bundle_dol


def clean_meta_stage_visual_archives() -> list[Path]:
    """Remove stale generated DATs before rebuilding the selected visual set."""

    if not META_STAGE_VISUAL_DAT_DIR.exists():
        return []
    removed: list[Path] = []
    for path in sorted(META_STAGE_VISUAL_DAT_DIR.glob("*.dat")):
        if path.is_file():
            path.unlink()
            removed.append(path)
    return removed


@serialized_source_pack_build
@build_artifact_cache.cached_build
def ensure_meta_stage_runtime_iso(
    payload: dict | None = None,
    *,
    summary: dict | None = None,
    launch_stage: dict | None = None,
) -> tuple[Path, Path, dict]:
    cache = build_artifact_cache.current()
    runtime_options = package_build_options(payload)
    dol_path = build_stage_iso.DEFAULT_DOL.expanduser().resolve()
    offsets_path = build_stage_iso.default_offsets_path().expanduser().resolve()
    if not dol_path.is_file():
        raise RuntimeError(
            f"Meta-stage runtime DOL is missing: {dol_path}. Build melee-decomp first."
        )
    if not offsets_path.is_file():
        raise RuntimeError(
            f"Meta-stage runtime offsets are missing: {offsets_path}. Build melee-decomp first."
        )
    if not META_STAGE_BUNDLE.is_file():
        raise RuntimeError("Meta-stage bundle is missing. Build the selected stages first.")

    build_progress("capacity", "Checking the runtime DOL bundle capacity")
    from tools.ensure_meta_bundle_capacity import ensure_capacity

    with cache.measure("runtime_dol"):
        ensure_capacity(dol_path=dol_path, offsets_path=offsets_path,
                        bundle_path=META_STAGE_BUNDLE)

    stage = launch_stage or (
        resolve_meta_stage_launch_stage(summary, payload, required=False)
        if isinstance(summary, dict)
        else {"index": 0}
    )
    selected_stage_index = int(stage.get("index", 0)) if stage is not None else None
    stages = summary.get("stages") if isinstance(summary, dict) else None
    if not isinstance(stages, list) or (not stages and not runtime_options["external_stage_ids"]):
        raise RuntimeError("Meta-stage build summary has no visual archive sources")
    stage_json_paths: list[Path] = []
    for stage_entry in stages:
        if not isinstance(stage_entry, dict):
            raise RuntimeError("Meta-stage build summary has an invalid stage entry")
        stage_json = stage_entry.get("stage_json")
        if not isinstance(stage_json, str) or not stage_json:
            raise RuntimeError("Meta-stage build stage has no saved JSON path")
        stage_json_path = Path(stage_json).expanduser().resolve()
        if not stage_json_path.is_file():
            raise RuntimeError(f"Meta-stage saved JSON is missing: {stage_json_path}")
        stage_json_paths.append(stage_json_path)

    asset_cache_key = meta_stage_runtime_asset_key(stage_json_paths)
    if META_STAGE_RUNTIME_ISO.is_file() and META_STAGE_RUNTIME_OFFSETS.is_file() and META_STAGE_RUNTIME_MANIFEST.is_file():
        try:
            manifest = json.loads(META_STAGE_RUNTIME_MANIFEST.read_text())
        except json.JSONDecodeError:
            manifest = {}
        if meta_stage_runtime_manifest_matches(
            manifest,
            runtime_options=runtime_options,
            bundle_path=META_STAGE_BUNDLE,
            dol_path=dol_path,
            offsets_path=offsets_path,
            stage_json_paths=stage_json_paths,
        ):
            cached_package_summary = manifest.get("visual_archive_build")
            if isinstance(cached_package_summary, dict):
                try:
                    persist_meta_stage_runtime_package_summary(
                        cached_package_summary
                    )
                except RuntimeError:
                    pass
                else:
                    cache._count("iso", "hits")
                    build_progress("iso", "Runtime ISO is up to date; reusing the cached build")
                    return (
                        META_STAGE_RUNTIME_ISO,
                        META_STAGE_RUNTIME_OFFSETS,
                        manifest,
                    )

    cache._count("iso", "misses")
    build_progress("iso", "Patching the runtime DOL and building changed visual archives and the ISO")
    try:
        base_iso = build_decomp_iso.resolve_base_iso(None)
    except SystemExit as exc:
        raise RuntimeError(str(exc)) from exc

    with tempfile.TemporaryDirectory(prefix="meta-stage-runtime-dol-") as temp_dir:
        temp_path = Path(temp_dir)
        option_dol = temp_path / "main.meta-runtime-options.dol"
        embedded_dol = temp_path / "main.meta-runtime-embedded-bundle.dol"
        option_patch = build_stage_iso.patch_dol_runtime_options(
            dol_path,
            offsets_path,
            option_dol,
            apply_ucf=runtime_options["ucf"],
            unlock_all_characters=runtime_options["unlock_all_characters"],
            unlock_all_trophies=runtime_options["unlock_all_trophies"],
            boot_to_vs_css=runtime_options["boot_to_vs_css"],
            disable_items=runtime_options["disable_items"],
            disable_rumble=runtime_options["disable_rumble"],
            tournament_stocks=runtime_options["tournament_stocks"],
            tournament_timer_minutes=runtime_options["tournament_timer_minutes"],
        )
        embedded_patch = write_meta_stage_embedded_bundle_dol(
            dol_path=option_dol,
            offsets_path=offsets_path,
            bundle_path=META_STAGE_BUNDLE,
            output_path=embedded_dol,
            selected_stage_index=selected_stage_index,
        )
        clean_meta_stage_visual_archives()
        visual_archive_build = build_stage_iso.build_stage_package_iso(
            stage_json_paths=stage_json_paths,
            dat_output_dir=META_STAGE_VISUAL_DAT_DIR,
            output_iso=META_STAGE_RUNTIME_ISO,
            base_iso=base_iso,
            dol_path=embedded_dol,
            offsets_path=offsets_path,
            raw_dir=RAW_DIR,
            apply_ucf=runtime_options["ucf"],
            unlock_all_characters=runtime_options["unlock_all_characters"],
            unlock_all_trophies=runtime_options["unlock_all_trophies"],
            boot_to_vs_css=runtime_options["boot_to_vs_css"],
            disable_items=runtime_options["disable_items"],
            disable_rumble=runtime_options["disable_rumble"],
            include_original_tournament_stages=runtime_options[
                "include_original_tournament_stages"
            ],
            external_stage_ids=runtime_options["external_stage_ids"],
            external_stage_music=runtime_options["external_stage_music"],
            autostart_single_slot=runtime_options[
                "autostart_single_stage_preview"
            ],
            tournament_stocks=runtime_options["tournament_stocks"],
            tournament_timer_minutes=runtime_options["tournament_timer_minutes"],
            preserve_input_order=True,
            enable_runtime_editor=True,
            meta_stage_identities=[{
                "stage_id": entry["stage"]["id_hash"],
                "package_version": entry["package_version"],
                "identity_version": entry["identity_version"],
                "package_sha1": entry["package_sha1"],
                "protected_template": entry.get("protected_template", ""),
            } for entry in stages],
            meta_stage_packages=[
                Path(entry["package_file"]["path"]).read_bytes() for entry in stages
            ],
        )
        built_stage_paths = [
            Path(str(entry.get("stage_json"))).expanduser().resolve()
            for entry in visual_archive_build.get("stages", [])
            if isinstance(entry, dict) and entry.get("stage_json")
        ]
        if built_stage_paths != stage_json_paths:
            raise RuntimeError("Visual archive order drifted from the GRCB stage order")
        iso_patch = visual_archive_build["iso_patch"]
    if not META_STAGE_RUNTIME_ISO.is_file() or not META_STAGE_RUNTIME_OFFSETS.is_file():
        raise RuntimeError("Meta-stage runtime ISO build did not produce the expected ISO/offsets")
    manifest = {
        "schema": "melee.stage_builder.meta_runtime_iso/v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "runtime_options": runtime_options,
        "selected_stage_index": selected_stage_index,
        "visual_archive_runtime_editor": True,
        "asset_cache_key": asset_cache_key,
        "source_dol_file": build_stage_iso.file_manifest(dol_path),
        "offsets_file": build_stage_iso.file_manifest(offsets_path),
        "embedded_bundle_file": build_stage_iso.file_manifest(META_STAGE_BUNDLE),
        "visual_archive_source_files": [
            build_stage_iso.file_manifest(path) for path in stage_json_paths
        ],
        "visual_archive_builder_source_files": [
            build_stage_iso.file_manifest(path)
            for path in meta_stage_visual_builder_source_paths()
        ],
        "visual_archive_icon_source_files": [
            build_stage_iso.file_manifest(path)
            for path in meta_stage_visual_icon_source_paths(stage_json_paths)
        ],
        "runtime_dependency_files": meta_stage_runtime_dependency_file_manifests(
            stage_json_paths
        ),
        "option_patch": option_patch,
        "embedded_patch": embedded_patch,
        "visual_archive_build": visual_archive_build,
        "iso_patch": iso_patch,
        "output_iso_file": build_stage_iso.file_manifest(META_STAGE_RUNTIME_ISO),
        "output_offsets_file": build_stage_iso.file_manifest(META_STAGE_RUNTIME_OFFSETS),
    }
    cache.check_inputs()
    persist_meta_stage_runtime_package_summary(visual_archive_build)
    manifest.update(cache.report())
    write_json_atomic(META_STAGE_RUNTIME_MANIFEST, manifest, sort_keys=True)
    return META_STAGE_RUNTIME_ISO, META_STAGE_RUNTIME_OFFSETS, manifest


def resolve_meta_stage_launch_stage(
    summary: dict, payload: dict | None = None, *, required: bool = True,
) -> dict | None:
    stages = summary.get("stages")
    if not isinstance(stages, list):
        raise RuntimeError("Meta-stage build summary has no stages to launch")

    if isinstance(payload, dict):
        raw_index = payload.get("launch_stage_index", payload.get("preview_stage_index"))
        if raw_index not in (None, ""):
            if isinstance(raw_index, bool):
                raise RuntimeError("Meta-stage launch index must be an integer")
            try:
                requested_index = int(raw_index)
            except (TypeError, ValueError) as exc:
                raise RuntimeError("Meta-stage launch index must be an integer") from exc
            for stage in stages:
                if isinstance(stage, dict) and stage.get("index") == requested_index:
                    return stage
            raise RuntimeError(f"Meta-stage launch index was not built: {requested_index}")

        raw_slug = str(payload.get("launch_stage_slug") or payload.get("preview_stage_slug") or "").strip()
        if raw_slug:
            requested_slug = "/".join(sanitize_stage_path_parts(raw_slug))
            requested_key = stage_thumbnail_key(requested_slug)
            for stage in stages:
                if not isinstance(stage, dict):
                    continue
                stage_slug = "/".join(sanitize_stage_path_parts(str(stage.get("stage_slug") or "")))
                stage_id = str(stage.get("id") or "")
                slug_keys = {
                    stage_slug,
                    stage_thumbnail_key(stage_slug),
                    stage_id,
                    stage_thumbnail_key(stage_id),
                }
                json_value = str(stage.get("stage_json") or "")
                if json_value:
                    try:
                        json_slug = stage_slug_from_path(Path(json_value).expanduser().resolve())
                    except Exception:
                        json_slug = Path(json_value).with_suffix("").name
                    slug_keys.add("/".join(sanitize_stage_path_parts(json_slug)))
                    slug_keys.add(stage_thumbnail_key(json_slug))
                if requested_slug in slug_keys or requested_key in slug_keys:
                    return stage
            raise RuntimeError(f"Meta-stage launch stage was not built: {raw_slug}")

    if not stages:
        if required:
            raise RuntimeError("Meta-stage build summary has no editable stages to launch directly")
        return None
    first_stage = stages[0]
    if not isinstance(first_stage, dict):
        raise RuntimeError("Meta-stage build summary has no concrete stage entries")
    return first_stage


def meta_stage_launch_summary(stage: dict | None) -> dict | None:
    if not isinstance(stage, dict):
        return None
    stage_payload = stage.get("stage") if isinstance(stage.get("stage"), dict) else {}
    return {
        "stage_index": stage.get("index"),
        "stage_id": stage.get("id"),
        "stage_slug": stage.get("stage_slug"),
        "stage_json": stage.get("stage_json"),
        "stage_name": stage_payload.get("name") or stage.get("id"),
        "base_template": stage_payload.get("base_template"),
        "counts": stage.get("counts"),
        "package_file": stage.get("package_file"),
        "summary_file": stage.get("summary_file"),
    }


def meta_stage_preview_output_dir(stage: dict) -> Path:
    stage_index = int(stage["index"])
    stage_id = run_meta_stage_runtime_catalog.slug(stage.get("id") or stage.get("stage_slug") or stage_index)
    return META_STAGE_PREVIEW_OUTPUT_DIR / f"{stage_index:02d}-{stage_id}"


def meta_stage_preview_scenario(
    *,
    stage: dict,
    summary_path: Path,
    bundle_path: Path,
    screenshot_dir: Path,
    timeout_seconds: int,
) -> dict:
    stages = json.loads(summary_path.read_text()).get("stages")
    stage_count = len(stages) if isinstance(stages, list) else int(stage.get("index", 0)) + 1
    visible_count = min(
        stage_count,
        run_meta_stage_runtime_catalog.custom_sss_layout.CUSTOM_PACKAGE_SLOT_COUNT,
    )
    scenario = run_meta_stage_runtime_catalog.scenario_for_stage(
        stage,
        bundle=bundle_path,
        build_summary=summary_path,
        screenshot_dir=screenshot_dir,
        timeout_seconds=timeout_seconds,
        require_player_contact=False,
        visible_count=visible_count,
        use_loaded_sss_fixture=False,
    )
    preview_stop_frame = max(600, timeout_seconds * 60 - 240)
    scenario["description"] = (
        "Generated by stage-editor/server.py for an interactive meta-stage "
        "Build & Launch preview. It stages the selected GRCB, populates the "
        "custom SSS, selects the preview slot, and keeps Dolphin running for "
        "manual inspection."
    )
    scenario["timeout_seconds"] = timeout_seconds
    scenario["completion_grace_seconds"] = 3
    scenario["actions"] = [
        action
        for action in scenario.get("actions", [])
        if not (isinstance(action, dict) and action.get("type") == "stop")
    ]
    scenario["actions"].append(
        {
            "id": "meta_stage_editor_preview_stop",
            "type": "stop",
            "at": {"frame": preview_stop_frame},
        }
    )
    return scenario


def build_meta_stage_preview_command(
    *,
    scenario_path: Path,
    iso_path: Path,
    offsets_path: Path,
    payload: dict | None = None,
    timeout_seconds: int,
) -> list[str]:
    options = parse_launch_options(payload)
    dolphin = options["dolphin"] or str(run_meta_stage_runtime_catalog.DEFAULT_DOLPHIN)
    command = [
        sys.executable,
        str(DOLPHIN_AGENT),
        "run-scenario",
        "--scenario",
        str(scenario_path),
        "--iso",
        str(iso_path),
        "--offsets",
        str(offsets_path),
        "--dolphin",
        dolphin,
        "--platform",
        options["platform"],
        "--timeout",
        str(timeout_seconds),
    ]
    return command


def build_meta_stage_launch_receipt(
    *,
    summary: dict,
    stage: dict,
    iso_path: Path,
    offsets_path: Path,
    runtime_manifest: dict,
    command: list[str],
    pid: int,
    scenario_path: Path,
    screenshot_dir: Path,
) -> dict:
    return {
        "schema": LAUNCH_RECEIPT_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "workspace": str(ROOT),
        "pid": pid,
        "build_schema": summary.get("schema"),
        "stage_count": summary.get("stage_count", 1),
        "iso": build_stage_iso.file_manifest(iso_path),
        "offsets": build_stage_iso.file_manifest(offsets_path),
        "manifest": build_stage_iso.file_manifest(META_STAGE_BUILD_SUMMARY),
        "runtime_manifest": build_stage_iso.file_manifest(META_STAGE_RUNTIME_MANIFEST),
        "runtime_options": runtime_manifest.get("runtime_options"),
        "meta_stage_bundle": build_stage_iso.file_manifest(META_STAGE_BUNDLE),
        "selected_stage": meta_stage_launch_summary(stage),
        "proof": proof_command_context(command),
        "scenario": build_stage_iso.file_manifest(scenario_path),
        "proof_output_dir": str(screenshot_dir),
        "proof_report_path": str(ROOT / ".runtime/artifacts/last_scenario_result.json"),
    }


def launch_meta_stage_preview_run(
    payload: dict | None = None,
    *,
    summary: dict | None = None,
    receipt_path: Path | None = None,
) -> MetaStagePreviewLaunch:
    summary = summary or json.loads(META_STAGE_BUILD_SUMMARY.read_text())
    receipt_path = receipt_path or META_STAGE_PREVIEW_RECEIPT
    stage = resolve_meta_stage_launch_stage(summary, payload)
    iso_path, offsets_path, runtime_manifest = ensure_meta_stage_runtime_iso(
        payload,
        summary=summary,
        launch_stage=stage,
    )
    migrate_runtime_editor_palette(summary)
    build_progress("launch", "Starting the meta-stage preview run")
    timeout_seconds = meta_stage_preview_timeout_seconds(payload)
    output_dir = meta_stage_preview_output_dir(stage)
    scenario_dir = META_STAGE_PREVIEW_SCENARIO_DIR
    screenshot_dir = META_STAGE_PREVIEW_SCREENSHOT_DIR / output_dir.name
    scenario_dir.mkdir(parents=True, exist_ok=True)
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    scenario_path = scenario_dir / f"{output_dir.name}.json"
    scenario = meta_stage_preview_scenario(
        stage=stage,
        summary_path=META_STAGE_BUILD_SUMMARY,
        bundle_path=META_STAGE_BUNDLE,
        screenshot_dir=screenshot_dir,
        timeout_seconds=timeout_seconds,
    )
    write_json_atomic(scenario_path, scenario, sort_keys=True)
    command = build_meta_stage_preview_command(
        scenario_path=scenario_path,
        iso_path=iso_path,
        offsets_path=offsets_path,
        payload=payload,
        timeout_seconds=timeout_seconds,
    )
    process = subprocess.Popen(command, cwd=ROOT)
    receipt = build_meta_stage_launch_receipt(
        summary=summary,
        stage=stage,
        iso_path=iso_path,
        offsets_path=offsets_path,
        runtime_manifest=runtime_manifest,
        command=command,
        pid=process.pid,
        scenario_path=scenario_path,
        screenshot_dir=screenshot_dir,
    )
    write_launch_receipt(receipt, receipt_path)
    return MetaStagePreviewLaunch(
        process=process,
        stage=stage,
        command=command,
        scenario_path=scenario_path,
        screenshot_dir=screenshot_dir,
        receipt=receipt,
        receipt_path=receipt_path,
    )


def launch_meta_stage_clean_dolphin(
    payload: dict | None = None,
    *,
    summary: dict,
    stage: dict | None,
    receipt_path: Path | None = None,
    prepared: tuple[Path, Path, dict] | None = None,
) -> CleanDolphinLaunch:
    receipt_path = receipt_path or META_STAGE_PREVIEW_RECEIPT
    iso_path, offsets_path, runtime_manifest = prepared or ensure_meta_stage_runtime_iso(
        payload, summary=summary, launch_stage=stage)
    manifest_path = iso_path.with_suffix(".iso.manifest.json") if prepared else META_STAGE_RUNTIME_MANIFEST
    if prepared is None:
        migrate_runtime_editor_palette(summary)
    build_progress("launch", "Starting Dolphin")
    if sys.platform == "win32":
        receipt = desktop_dolphin.launch(iso_path=iso_path, output_dir=receipt_path.parent, payload=payload)
        receipt.update({
            "build_schema": summary.get("schema"), "stage_count": summary.get("stage_count", 1),
            "selectable_stage_count": runtime_manifest.get("visual_archive_build", {}).get("selectable_stage_count"),
            "runtime_options": runtime_manifest.get("runtime_options"),
            "selected_stage": meta_stage_launch_summary(stage),
            "runtime_manifest": build_stage_iso.file_manifest(manifest_path),
            "meta_stage_bundle": build_stage_iso.file_manifest(META_STAGE_BUNDLE),
        })
        write_launch_receipt(receipt, receipt_path)
        return CleanDolphinLaunch(pid=receipt["pid"], command=receipt["command"],
                                  receipt=receipt, receipt_path=receipt_path)
    command = build_clean_dolphin_command(
        iso_path=iso_path,
        offsets_path=offsets_path,
        payload=payload,
        manifest_path=manifest_path,
        summary=runtime_manifest,
        kill_existing=prepared is None,
    )
    completed = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(details or f"clean Dolphin launch failed with exit code {completed.returncode}")
    try:
        output = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"clean Dolphin launch returned invalid JSON: {completed.stdout!r}") from exc
    receipt = output.get("receipt")
    if not isinstance(receipt, dict):
        raise RuntimeError("clean Dolphin launch did not return a receipt")
    pid = output.get("pid")
    if not isinstance(pid, int):
        raise RuntimeError("clean Dolphin launch did not return a process id")
    receipt.update(
        {
            "build_schema": summary.get("schema"),
            "stage_count": summary.get("stage_count", 1),
            "selectable_stage_count": runtime_manifest.get("visual_archive_build", {}).get("selectable_stage_count"),
            "manifest": build_stage_iso.file_manifest(META_STAGE_BUILD_SUMMARY),
            "runtime_manifest": build_stage_iso.file_manifest(manifest_path),
            "runtime_options": runtime_manifest.get("runtime_options"),
            "meta_stage_bundle": build_stage_iso.file_manifest(META_STAGE_BUNDLE),
            "selected_stage": meta_stage_launch_summary(stage),
        }
    )
    write_launch_receipt(receipt, receipt_path)
    return CleanDolphinLaunch(
        pid=pid,
        command=command,
        receipt=receipt,
        receipt_path=receipt_path,
    )


def launch_proof_run(
    scenario: Path = PROOF_SCENARIO,
    payload: dict | None = None,
    *,
    manifest_path: Path | None = None,
    iso_path: Path | None = None,
    receipt_path: Path | None = None,
) -> ProofLaunch:
    manifest_path = manifest_path or CURRENT_STAGE_MANIFEST
    iso_path = iso_path or CURRENT_STAGE_ISO
    receipt_path = receipt_path or CURRENT_STAGE_LAUNCH_RECEIPT
    summary = validate_current_iso_manifest(
        manifest_path=manifest_path,
        iso_path=iso_path,
    )
    if not scenario.is_file():
        raise RuntimeError(f"Proof scenario is missing: {scenario}")
    command = build_proof_command(
        scenario=scenario,
        iso_path=iso_path,
        offsets_path=summary_offsets_path(summary),
        payload=payload,
    )
    process = subprocess.Popen(command, cwd=ROOT)
    receipt = build_launch_receipt(
        summary=summary,
        manifest_path=manifest_path,
        iso_path=iso_path,
        command=command,
        pid=process.pid,
    )
    write_launch_receipt(receipt, receipt_path)
    return ProofLaunch(
        process=process,
        command=command,
        receipt=receipt,
        receipt_path=receipt_path,
    )


def resolve_package_launch_stage(summary: dict, payload: dict | None = None) -> dict:
    stages = summary.get("stages")
    if not isinstance(stages, list) or not stages:
        raise RuntimeError("Package build summary has no stages to launch")

    def stage_slot(stage: object) -> int | None:
        if not isinstance(stage, dict):
            return None
        slot_index = stage.get("slot_index")
        return slot_index if isinstance(slot_index, int) else None

    by_slot = {slot: stage for stage in stages if (slot := stage_slot(stage)) is not None}
    if not by_slot:
        raise RuntimeError("Package build summary has no concrete SSS slots")

    if isinstance(payload, dict):
        raw_slot = payload.get("launch_slot_index", payload.get("preview_slot_index"))
        if raw_slot not in (None, ""):
            if isinstance(raw_slot, bool):
                raise RuntimeError("Package launch slot must be an integer")
            try:
                requested_slot = int(raw_slot)
            except (TypeError, ValueError) as exc:
                raise RuntimeError("Package launch slot must be an integer") from exc
            stage = by_slot.get(requested_slot)
            if stage is None:
                raise RuntimeError(f"Package launch slot {requested_slot} was not built")
            return stage

        raw_slug = str(payload.get("launch_stage_slug") or payload.get("preview_stage_slug") or "").strip()
        if raw_slug:
            requested_slug = "/".join(sanitize_stage_path_parts(raw_slug))
            requested_key = stage_thumbnail_key(requested_slug)
            for stage in stages:
                if not isinstance(stage, dict):
                    continue
                summary_slug = "/".join(sanitize_stage_path_parts(str(stage.get("stage_slug") or "")))
                json_value = str(stage.get("stage_json") or "")
                json_slug = ""
                if json_value:
                    json_slug = Path(json_value).with_suffix("").name
                    try:
                        json_path = Path(json_value).expanduser().resolve()
                        json_slug = stage_slug_from_path(json_path)
                    except Exception:
                        pass
                slug_keys = {summary_slug, stage_thumbnail_key(summary_slug)}
                if json_slug:
                    slug_keys.add("/".join(sanitize_stage_path_parts(json_slug)))
                    slug_keys.add(stage_thumbnail_key(json_slug))
                if requested_slug in slug_keys or requested_key in slug_keys:
                    return stage
            raise RuntimeError(f"Package launch stage was not built: {raw_slug}")

    return by_slot[min(by_slot)]


def package_proof_output_dir(stage: dict) -> Path:
    slot_index = int(stage["slot_index"])
    slug = sanitize_slug(str(stage.get("stage_slug") or f"slot_{slot_index}"))
    return PACKAGE_PROOF_OUTPUT_DIR / f"{slot_index:02d}-{slug}"


def package_proof_report_path(output_dir: Path) -> Path:
    return output_dir / "package_report.json"


def build_package_proof_command(
    *,
    iso_path: Path,
    manifest_path: Path,
    offsets_path: Path,
    stage: dict,
    output_dir: Path,
    scenario_dir: Path = PACKAGE_PROOF_SCENARIO_DIR,
    fresh_sss_capture: bool = True,
    payload: dict | None = None,
) -> list[str]:
    slot_index = stage.get("slot_index")
    if not isinstance(slot_index, int):
        raise RuntimeError("Package proof stage is missing a concrete slot index")
    options = parse_launch_options(payload)

    command = [
        sys.executable,
        str(ROOT / "tools/run_stage_package_visual_probes.py"),
        "--iso",
        str(iso_path),
        "--package-summary",
        str(manifest_path),
        "--offsets",
        str(offsets_path),
        "--slot",
        str(slot_index),
        "--timeout-per-stage",
        str(PACKAGE_PROOF_TIMEOUT_SECONDS),
        "--output-dir",
        str(output_dir),
        "--scenario-dir",
        str(scenario_dir),
        "--fail-fast",
        "--platform",
        options["platform"],
    ]
    if options["dolphin"]:
        command.extend(["--dolphin", options["dolphin"]])
    if fresh_sss_capture:
        command.append("--fresh-sss-capture")
    return command


def launch_package_proof_run(
    payload: dict | None = None,
    *,
    manifest_path: Path | None = None,
    iso_path: Path | None = None,
    receipt_path: Path | None = None,
    fresh_sss_capture: bool = True,
) -> PackageProofLaunch:
    manifest_path = manifest_path or PACKAGE_STAGE_MANIFEST
    iso_path = iso_path or PACKAGE_STAGE_ISO
    receipt_path = receipt_path or PACKAGE_STAGE_LAUNCH_RECEIPT
    summary = validate_current_iso_manifest(manifest_path=manifest_path, iso_path=iso_path)
    if summary.get("schema") != build_stage_iso.PACKAGE_STAGE_BUILD_SCHEMA:
        raise RuntimeError(f"Current manifest is not a package build: {summary.get('schema')!r}")
    stage = resolve_package_launch_stage(summary, payload)
    output_dir = package_proof_output_dir(stage)
    report_path = package_proof_report_path(output_dir)
    command = build_package_proof_command(
        iso_path=iso_path,
        manifest_path=manifest_path,
        offsets_path=summary_offsets_path(summary),
        stage=stage,
        output_dir=output_dir,
        fresh_sss_capture=fresh_sss_capture,
        payload=payload,
    )
    process = subprocess.Popen(command, cwd=ROOT)
    receipt = build_launch_receipt(
        summary=summary,
        manifest_path=manifest_path,
        iso_path=iso_path,
        command=command,
        pid=process.pid,
        selected_stage=stage,
        output_dir=output_dir,
        report_path=report_path,
    )
    write_launch_receipt(receipt, receipt_path)
    return PackageProofLaunch(
        process=process,
        stage=stage,
        command=command,
        output_dir=output_dir,
        report_path=report_path,
        receipt=receipt,
        receipt_path=receipt_path,
    )


@serialized_source_pack_build
def run_meta_stage_build(payload: dict | None, *, reveal: bool = True) -> dict:
    """Build the selected saved stages into the runtime ISO.

    Returns the ``/api/meta-stage/build`` response body. The classic endpoint
    always reveals the ISO in Finder; web build jobs pass ``reveal``.
    """
    summary = build_meta_stage_bundle(payload)
    launch_stage = resolve_meta_stage_launch_stage(summary, payload, required=False)
    iso_path, offsets_path, runtime_manifest = ensure_meta_stage_runtime_iso(
        payload,
        summary=summary,
        launch_stage=launch_stage,
    )
    palette_migration = migrate_runtime_editor_palette(summary)
    if reveal:
        build_progress("reveal", "Revealing the ISO in Finder")
        finder_result = reveal_file_in_finder(iso_path)
    else:
        finder_result = {"path": str(iso_path), "revealed": False}
    return {
        "success": True,
        "bundle_path": str(META_STAGE_BUNDLE),
        "manifest_path": str(META_STAGE_BUILD_SUMMARY),
        "bundle_file": summary["bundle_file"],
        "bundle_summary_file": summary["bundle_summary_file"],
        "summary_file": summary.get("summary_file"),
        "iso_path": str(iso_path),
        "finder_revealed": bool(finder_result["revealed"]),
        "finder_error": finder_result.get("error"),
        "offsets_path": str(offsets_path),
        "runtime_manifest_path": str(META_STAGE_RUNTIME_MANIFEST),
        "output_iso_file": runtime_manifest.get("output_iso_file"),
        "stage_count": summary["stage_count"],
        "selectable_stage_count": runtime_manifest.get("visual_archive_build", {}).get("selectable_stage_count"),
        "stages": summary["stages"],
        "coverage": summary["coverage"],
        "palette_migration": palette_migration,
    }


@serialized_source_pack_build
def run_meta_stage_build_and_launch(payload: dict | None) -> dict:
    """Build the selected saved stages and launch the selected one.

    Returns the ``/api/meta-stage/build-and-launch`` response body.
    """
    restart = None
    if sys.platform == "win32" and requested_clean_dolphin_launch(payload):
        build_progress("stop", "Closing Dolphin before rebuilding")
        restart = desktop_dolphin.prepare_build_launch(payload)
        if restart["forced_pids"]:
            build_progress("stop", "Dolphin did not close normally; stopped it before rebuilding")
    summary = build_meta_stage_bundle(payload)
    if requested_clean_dolphin_launch(payload):
        launch_stage = resolve_meta_stage_launch_stage(summary, payload, required=False)
        clean_launch = launch_meta_stage_clean_dolphin(
            payload,
            summary=summary,
            stage=launch_stage,
        )
        selected_stage = meta_stage_launch_summary(launch_stage)
        pid = clean_launch.pid
        launch_command = clean_launch.command
        launch_receipt = clean_launch.receipt
        launch_receipt_path = clean_launch.receipt_path
        scenario_path = None
        proof_output_dir = None
        proof_report_path = None
    else:
        launch = launch_meta_stage_preview_run(payload, summary=summary)
        selected_stage = meta_stage_launch_summary(launch.stage)
        pid = launch.process.pid
        launch_command = launch.command
        launch_receipt = launch.receipt
        launch_receipt_path = launch.receipt_path
        scenario_path = str(launch.scenario_path)
        proof_output_dir = str(launch.screenshot_dir)
        proof_report_path = str(ROOT / ".runtime/artifacts/last_scenario_result.json")
    return {
        "success": True,
        "bundle_path": str(META_STAGE_BUNDLE),
        "manifest_path": str(META_STAGE_BUILD_SUMMARY),
        "bundle_file": summary["bundle_file"],
        "bundle_summary_file": summary["bundle_summary_file"],
        "summary_file": summary.get("summary_file"),
        "stage_count": summary["stage_count"],
        "selectable_stage_count": launch_receipt.get("selectable_stage_count"),
        "stages": summary["stages"],
        "runtime_options": summary.get("runtime_options"),
        "coverage": summary["coverage"],
        "pid": pid,
        "dolphin_restart": restart,
        "proof_stage_index": selected_stage.get("stage_index") if selected_stage else None,
        "proof_stage_slug": selected_stage.get("stage_slug") if selected_stage else None,
        "selected_stage": selected_stage,
        "proof_output_dir": proof_output_dir,
        "proof_report_path": proof_report_path,
        "scenario_path": scenario_path,
        "runtime_options": launch_receipt.get("runtime_options"),
        "runtime_manifest_path": str(META_STAGE_RUNTIME_MANIFEST),
        "launch_command": launch_command,
        "proof_command": launch_command,
        "launch_receipt_path": str(launch_receipt_path),
        "launch_receipt": launch_receipt,
        "message": "Built meta-stage bundle and launched Dolphin",
    }


@serialized_source_pack_build
@build_artifact_cache.cached_build
def run_meta_stage_test(payload: dict) -> dict:
    """Launch the current saved web stage directly into a temporary solo session."""
    options = stage_test_launch.parse_options(payload.get("test_options"))
    selected = selected_meta_stage_json_list(payload)
    if len(selected) != 1:
        raise RuntimeError("Test Stage requires exactly one saved stage")
    output_dir = ROOT / ".runtime/artifacts/test-stage"
    receipt_path = output_dir / "launch_receipt.json"
    desktop_dolphin.prepare_test_launch(
        receipt_path=receipt_path, payload=payload,
        mac_dolphin=Path(clean_dolphin_app_path(payload)) if sys.platform == "darwin" else None)
    summary = build_meta_stage_bundle(payload)
    stage = resolve_meta_stage_launch_stage(summary, payload)
    built = ensure_meta_stage_runtime_iso(payload, summary=summary, launch_stage=stage)
    build_progress("test_launch", "Preparing solo Test Stage")
    cache = build_artifact_cache.current()
    with cache.measure("test_image"):
        iso, offsets, manifest = stage_test_launch.prepare(
            base_iso=built[0], offsets_path=built[1], manifest=built[2],
            stage=stage, options=options, output_dir=output_dir)
    with cache.measure("desktop_launch"):
        launched = launch_meta_stage_clean_dolphin(
            payload, summary=summary, stage=stage, receipt_path=receipt_path,
            prepared=(iso, offsets, manifest))
    launched.receipt.update(test_stage=True, test_options=options)
    write_launch_receipt(launched.receipt, receipt_path)
    return {"success": True, "iso_path": str(iso), "offsets_path": str(offsets),
            "output_iso_file": manifest["output_iso_file"],
            "runtime_manifest_path": str(iso.with_suffix(".iso.manifest.json")),
            "bundle_path": str(META_STAGE_BUNDLE), "manifest_path": str(META_STAGE_BUILD_SUMMARY),
            "stage_count": 1, "selected_stage": meta_stage_launch_summary(stage),
            "test_options": options, "pid": launched.pid, "launch_command": launched.command,
            "launch_receipt_path": str(receipt_path), "launch_receipt": launched.receipt,
            "message": f"Testing with {stage_test_launch.CHARACTERS[options['character']]}. Restart: L + R + Start."}


class StageEditorHTTPServer(http.server.ThreadingHTTPServer):
    # Chromium fetches many ES modules and geometry files on a cold page load.
    # Let those connections queue while the handler threads start.
    request_queue_size = socket.SOMAXCONN

    def server_bind(self):
        # The editor listens on a numeric loopback address. Its desktop launch
        # should not wait for reverse DNS when the network is slow or offline.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class StageEditorHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        print(f"[stage-editor] {fmt % args}")

    def profile_request(self) -> bool:
        path = self.path.partition("?")[0]
        return (path.startswith(("/api/native-library", "/api/jobs"))
                or path in {"/api/web/bootstrap", "/api/web/reveal"})

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if self.profile_request():
            hosts = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            host = self.headers.get("Host", "")
            if (host not in hosts or self.headers.get("Origin") not in (None, "http://" + host)
                    or self.headers.get("Sec-Fetch-Site") == "cross-site"):
                self.send_error(403, "Open Stage Builder locally to access the player library.")
                return False
        return True

    def send_cors_headers(self) -> None:
        if self.profile_request():
            self.send_header("Vary", "Origin")
            return
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def do_OPTIONS(self) -> None:
        self.send_response(200)
        self.send_cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self.send_json_response(200, {"schema": "melee.stage_builder.health/v1", "root": str(ROOT)})
            return
        if WEB_API.dispatch(self, "GET", path):
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.send_cors_headers()
            self.end_headers()
            return
        if path == "/api/stages":
            self.handle_list_stages()
            return
        if path == "/api/authoring/capabilities":
            self.handle_authoring_capabilities()
            return
        if path == "/api/music-catalog":
            self.send_json_response(200, music_catalog.public_music_catalog())
            return
        if path.startswith("/api/runtime-editor/stages/"):
            self.handle_runtime_editor_stage_status(
                unquote(path[len("/api/runtime-editor/stages/") :])
            )
            return
        if path.startswith("/api/music-preview/"):
            self.handle_music_preview(
                unquote(path[len("/api/music-preview/") :])
            )
            return
        if path.startswith("/api/stages/"):
            self.handle_get_stage(unquote(path[len("/api/stages/") :]))
            return
        if path.startswith("/thumbnails/"):
            self.serve_static_file(THUMBNAILS_DIR / path[len("/thumbnails/") :], THUMBNAILS_DIR)
            return
        if path.startswith("/generated-stage-icons/"):
            self.serve_static_file(
                GENERATED_STAGE_ICONS_DIR / path[len("/generated-stage-icons/") :],
                GENERATED_STAGE_ICONS_DIR,
            )
            return
        if path.startswith("/stage-icons/"):
            self.serve_static_file(STAGE_ICONS_DIR / path[len("/stage-icons/") :], STAGE_ICONS_DIR)
            return
        if path.startswith("/components/assets/"):
            self.serve_static_file(
                COMPONENT_ASSETS_DIR / path[len("/components/assets/") :],
                COMPONENT_ASSETS_DIR,
            )
            return
        if path in {"", "/", "/index.html"}:
            self.serve_static_file(WEB_DIR / "index.html", WEB_DIR)
            return
        if path in {
            "/in-game-editor-prototype",
            "/in-game-editor-prototype/",
        }:
            self.serve_static_file(
                INGAME_EDITOR_PROTOTYPE_DIR / "index.html",
                INGAME_EDITOR_PROTOTYPE_DIR,
            )
            return
        if path.startswith("/in-game-editor-prototype/"):
            self.serve_static_file(
                INGAME_EDITOR_PROTOTYPE_DIR
                / path[len("/in-game-editor-prototype/") :],
                INGAME_EDITOR_PROTOTYPE_DIR,
            )
            return
        self.send_json_response(404, {"success": False, "error": f"Not found: {path}"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if WEB_API.dispatch(self, "POST", path):
            return
        handlers = {
            "/api/build": self.handle_build,
            "/api/stage-packs/create": self.handle_create_stage_pack,
            "/api/stage-packs/composition": self.handle_stage_pack_composition,
            "/api/stage-packs/delete": self.handle_delete_stage_pack,
            "/api/stage-packs/duplicate": self.handle_duplicate_stage_pack,
            "/api/stage-packs/package-options": self.handle_stage_pack_package_options,
            "/api/stage-packs/rename": self.handle_rename_stage_pack,
            "/api/stages/create": self.handle_create_stage,
            "/api/stages/copy": self.handle_copy_stage,
            "/api/stages/delete": self.handle_delete_stage,
            "/api/stages/icon": self.handle_stage_icon,
            "/api/stages/icon/reset": self.handle_reset_stage_icon,
            "/api/stages/save": self.handle_save_stage,
            "/api/runtime-editor/stages/reset": self.handle_reset_runtime_editor_stage,
            "/api/inject": self.handle_inject,
            "/api/launch": self.handle_launch,
            "/api/build-and-launch": self.handle_build_and_launch,
            "/api/tournament/build": self.handle_tournament_build,
            "/api/tournament/build-and-launch": self.handle_tournament_build_and_launch,
            "/api/package/build": self.handle_package_build,
            "/api/package/build-and-launch": self.handle_package_build_and_launch,
            "/api/playtest-iso/build": self.handle_package_build,
            "/api/playtest-iso/build-and-launch": self.handle_package_build_and_launch,
            "/api/meta-stage/build": self.handle_meta_stage_build,
            "/api/meta-stage/build-and-launch": self.handle_meta_stage_build_and_launch,
        }
        handler = handlers.get(path)
        if handler is None:
            self.send_json_response(404, {"success": False, "error": f"Unknown endpoint: {path}"})
            return
        handler()

    def serve_file(self, path: Path) -> None:
        self.serve_static_file(path, WEB_DIR)

    def handle_music_preview(self, track_id: str) -> None:
        try:
            base_iso = build_stage_iso.resolve_base_iso(None)
            preview = music_catalog.ensure_preview(
                track_id,
                base_iso=base_iso,
                cache_dir=MUSIC_PREVIEW_CACHE_DIR,
            )
        except KeyError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
            return
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})
            return
        self.serve_media_file(preview)

    def serve_media_file(self, path: Path) -> None:
        size = path.stat().st_size
        start = 0
        end = size - 1
        status = 200
        range_header = self.headers.get("Range", "").strip()
        if range_header:
            if not range_header.startswith("bytes=") or "," in range_header:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            raw_start, separator, raw_end = range_header[6:].partition("-")
            if not separator:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            try:
                if raw_start:
                    start = int(raw_start)
                    end = int(raw_end) if raw_end else end
                else:
                    suffix_length = int(raw_end)
                    if suffix_length <= 0:
                        raise ValueError
                    start = max(0, size - suffix_length)
            except ValueError:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            if start < 0 or start >= size or end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            end = min(end, size - 1)
            status = 206

        content_length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", MIME_TYPES.get(path.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(content_length))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, max-age=86400")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_cors_headers()
        self.end_headers()
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = content_length
            while remaining > 0:
                chunk = handle.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                remaining -= len(chunk)

    def serve_static_file(self, path: Path, root: Path) -> None:
        resolved = path.resolve()
        root_resolved = root.resolve()
        try:
            resolved.relative_to(root_resolved)
        except ValueError:
            self.send_json_response(403, {"success": False, "error": "Forbidden"})
            return
        if not resolved.is_file():
            self.send_json_response(404, {"success": False, "error": f"Not found: {path.name}"})
            return
        payload = resolved.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", MIME_TYPES.get(resolved.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(payload)

    def read_json_body(self) -> object | None:
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except ValueError as exc:
            raise RequestBodyError("Invalid Content-Length header") from exc
        if content_length <= 0:
            return None
        try:
            body = self.rfile.read(content_length).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RequestBodyError("Request body must be UTF-8 JSON") from exc
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise RequestBodyError(f"Invalid JSON body: {exc.msg}") from exc

    def send_json_response(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_cors_headers()
        self.end_headers()
        self.wfile.write(data)

    def handle_list_stages(self) -> None:
        self.send_json_response(200, {"success": True, **repo_stage_payload()})

    def handle_authoring_capabilities(self) -> None:
        self.send_json_response(
            200,
            {
                "success": True,
                "authoring_capabilities": authoring_capabilities_payload(),
            },
        )

    def handle_get_stage(self, slug: str) -> None:
        path = stage_json_path_from_slug(slug)
        if not is_stage_library_file(path):
            self.send_json_response(404, {"success": False, "error": f"Stage not found: {slug}"})
            return
        stage = read_stage_json(path)
        entry = stage_library_entry(path, stage)
        self.send_json_response(
            200,
            {
                "success": True,
                "slug": entry["slug"],
                "stage": stage,
                "stage_info": entry,
            },
        )

    def handle_runtime_editor_stage_status(self, slug: str) -> None:
        try:
            self.send_json_response(
                200,
                {"success": True, "runtime_editor": runtime_editor_card_status(slug)},
            )
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except ValueError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_reset_runtime_editor_stage(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(
                    400,
                    {"success": False, "error": "Reset payload must be an object"},
                )
                return
            slug = str(payload.get("slug") or "").strip()
            if not slug:
                self.send_json_response(
                    400,
                    {"success": False, "error": "Stage slug is required"},
                )
                return
            if payload.get("confirm") is not True:
                self.send_json_response(
                    400,
                    {"success": False, "error": "Reset confirmation is required"},
                )
                return
            before = runtime_editor_card_status(slug)
            expected_hash = str(payload.get("expected_stage_id_hash") or "").lower()
            check_reset_stage_identity(before, expected_hash)
            dolphin = stop_dolphin_for_runtime_editor_card_write()
            result = reset_runtime_editor_stage(slug, expected_stage_id_hash=expected_hash)
            self.send_json_response(
                200,
                {"success": True, "runtime_editor": result, "dolphin": dolphin},
            )
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except ValueError as error:
            self.send_json_response(409, {"success": False, "error": str(error)})
        except RuntimeError as error:
            self.send_json_response(409, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_create_stage_pack(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(400, {"success": False, "error": "Pack payload must be an object"})
                return
            starter_stage = payload.get("starter_stage")
            if starter_stage is not None and not isinstance(starter_stage, dict):
                self.send_json_response(400, {"success": False, "error": "Starter stage must be an object"})
                return
            pack, stage = create_stage_pack(
                str(payload.get("name") or ""),
                slug=str(payload.get("slug") or ""),
                starter_stage=starter_stage,
                starter_slug=str(payload.get("starter_slug") or ""),
            )
            self.send_json_response(
                201,
                {
                    "success": True,
                    "pack": pack,
                    "stage": stage,
                },
            )
        except FileExistsError as error:
            self.send_json_response(409, {"success": False, "error": str(error)})
        except (RequestBodyError, StageAuthoringValidationError, ValueError) as error:
            payload = stage_authoring_error_payload(error) if isinstance(error, StageAuthoringValidationError) else {
                "success": False,
                "error": str(error),
            }
            self.send_json_response(400, payload)
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_stage_pack_package_options(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(
                    400,
                    {"success": False, "error": "Pack options payload must be an object"},
                )
                return
            pack = save_stage_pack_package_options(
                str(payload.get("pack") or ""),
                payload.get("options"),
            )
            self.send_json_response(200, {"success": True, "pack": pack})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except (RequestBodyError, RuntimeError, ValueError) as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_stage_pack_composition(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(
                    400,
                    {"success": False, "error": "Pack composition payload must be an object"},
                )
                return
            pack = save_stage_pack_composition(
                str(payload.get("pack") or ""),
                stage_order=payload.get("stage_order"),
                selected_stage_slugs=payload.get("selected_stage_slugs"),
                launch_stage_slug=payload.get("launch_stage_slug"),
            )
            self.send_json_response(200, {"success": True, "pack": pack})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except (RequestBodyError, ValueError) as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_rename_stage_pack(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(
                    400,
                    {"success": False, "error": "Pack rename payload must be an object"},
                )
                return
            pack = rename_stage_pack(
                str(payload.get("pack") or ""),
                str(payload.get("name") or ""),
            )
            self.send_json_response(200, {"success": True, "pack": pack})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except (RequestBodyError, ValueError) as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_duplicate_stage_pack(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(
                    400,
                    {"success": False, "error": "Pack duplicate payload must be an object"},
                )
                return
            pack = duplicate_stage_pack(
                str(payload.get("pack") or ""),
                str(payload.get("name") or ""),
                slug=str(payload.get("slug") or ""),
            )
            self.send_json_response(201, {"success": True, "pack": pack})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except FileExistsError as error:
            self.send_json_response(409, {"success": False, "error": str(error)})
        except (RequestBodyError, ValueError) as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_delete_stage_pack(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(
                    400,
                    {"success": False, "error": "Pack delete payload must be an object"},
                )
                return
            delete_owned_stages = payload.get("delete_owned_stages", False)
            if not isinstance(delete_owned_stages, bool):
                self.send_json_response(
                    400,
                    {
                        "success": False,
                        "error": "delete_owned_stages must be a boolean",
                    },
                )
                return
            deleted_pack = delete_stage_pack(
                str(payload.get("pack") or ""),
                delete_owned_stages=delete_owned_stages,
            )
            self.send_json_response(
                200,
                {"success": True, "deleted_pack": deleted_pack},
            )
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except StagePackConflictError as error:
            self.send_json_response(
                409,
                {
                    "success": False,
                    "error": str(error),
                    "owned_stage_slugs": error.owned_stage_slugs,
                },
            )
        except (RequestBodyError, ValueError) as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_create_stage(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(400, {"success": False, "error": "Stage payload must be an object"})
                return
            stage_data = payload.get("stage")
            if not isinstance(stage_data, dict):
                self.send_json_response(400, {"success": False, "error": "Stage must be an object"})
                return
            entry = create_stage_in_pack(
                str(payload.get("pack") or ""),
                stage_data,
                str(payload.get("slug") or ""),
                source_slug=str(payload.get("source_slug") or "").strip(),
                icon_data_url=str(payload.get("icon") or ""),
            )
            self.send_json_response(201, {"success": True, "stage": entry})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except (RequestBodyError, StageAuthoringValidationError, ValueError) as error:
            payload = stage_authoring_error_payload(error) if isinstance(error, StageAuthoringValidationError) else {
                "success": False,
                "error": str(error),
            }
            self.send_json_response(400, payload)
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_copy_stage(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(400, {"success": False, "error": "Copy payload must be an object"})
                return
            entry = copy_stage_to_pack(
                str(payload.get("source_slug") or ""),
                str(payload.get("target_pack") or ""),
                str(payload.get("name") or ""),
            )
            self.send_json_response(201, {"success": True, "stage": entry})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except (RequestBodyError, StageAuthoringValidationError, ValueError) as error:
            payload = stage_authoring_error_payload(error) if isinstance(error, StageAuthoringValidationError) else {
                "success": False,
                "error": str(error),
            }
            self.send_json_response(400, payload)
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_delete_stage(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(400, {"success": False, "error": "Delete payload must be an object"})
                return
            slug = str(payload.get("slug") or "").strip()
            if not slug:
                self.send_json_response(400, {"success": False, "error": "Stage slug is required"})
                return
            deleted_stage = delete_stage_from_library(slug)
            self.send_json_response(200, {"success": True, "deleted_stage": deleted_stage})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except (RequestBodyError, ValueError) as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_stage_icon(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(400, {"success": False, "error": "Icon payload must be an object"})
                return
            slug = str(payload.get("slug") or "").strip()
            data_url = str(payload.get("data_url") or "")
            if not slug or not data_url:
                self.send_json_response(400, {"success": False, "error": "Stage slug and image are required"})
                return
            entry = save_custom_stage_icon(slug, data_url)
            self.send_json_response(200, {"success": True, "stage": entry})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except (RequestBodyError, ValueError) as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_reset_stage_icon(self) -> None:
        try:
            payload = self.read_json_body()
            if not isinstance(payload, dict):
                self.send_json_response(400, {"success": False, "error": "Icon payload must be an object"})
                return
            slug = str(payload.get("slug") or "").strip()
            if not slug:
                self.send_json_response(400, {"success": False, "error": "Stage slug is required"})
                return
            entry = reset_custom_stage_icon(slug)
            self.send_json_response(200, {"success": True, "stage": entry})
        except FileNotFoundError as error:
            self.send_json_response(404, {"success": False, "error": str(error)})
        except (RequestBodyError, ValueError) as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_save_stage(self) -> None:
        try:
            payload = self.read_json_body()
            if payload is None:
                self.send_json_response(400, {"success": False, "error": "No JSON body"})
                return
            stage_data = payload.get("stage") if isinstance(payload, dict) and "stage" in payload else payload
            if not isinstance(stage_data, dict):
                self.send_json_response(400, {"success": False, "error": "Stage payload must be an object"})
                return
            validate_authoring_stage_payload(stage_data)
            raw_path = payload.get("path") or payload.get("relative_path")
            if raw_path:
                path = stage_json_path_from_slug(str(raw_path))
            else:
                slug = sanitize_slug(str(payload.get("slug") or stage_name(stage_data)))
                folder = sanitize_stage_folder(str(payload.get("folder") or ""))
                if folder:
                    path = STAGES_DIR.joinpath(*folder.split("/"), f"{slug}.json")
                else:
                    path = STAGES_DIR / f"{slug}.json"
            if not is_stage_library_path(path):
                self.send_json_response(
                    400,
                    {"success": False, "error": "Stage path must stay inside the stage library"},
                )
                return
            with STAGE_LIBRARY_WRITE_LOCK:
                write_json_atomic(path, stage_data)
                entry = stage_library_entry(path, stage_data, refresh_thumbnail=True)
            self.send_json_response(
                200,
                {
                    "success": True,
                    "stage": entry,
                },
            )
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_build(self) -> None:
        try:
            stage_data = self.read_json_body()
            if stage_data is None:
                self.send_json_response(400, {"success": False, "error": "No JSON body"})
                return
            if not isinstance(stage_data, dict):
                self.send_json_response(400, {"success": False, "error": "Stage payload must be an object"})
                return
            result = build_current_stage(stage_data)
            self.send_json_response(200, {"success": True, **result})
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_inject(self) -> None:
        try:
            summary = build_current_iso()
            self.send_json_response(
                200,
                {
                    "success": True,
                    "iso_path": str(CURRENT_STAGE_ISO),
                    "manifest_path": str(CURRENT_STAGE_MANIFEST),
                    "output_iso_file": summary.get("output_iso_file"),
                    "stage_name": summary["stage_name"],
                    "dat_size": summary["dat_size"],
                    "assignment": summary["assignment"],
                },
            )
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_launch(self) -> None:
        try:
            payload = self.read_json_body()
            if requested_clean_dolphin_launch(payload):
                launch = launch_clean_dolphin(payload=payload)
                self.send_json_response(
                    200,
                    {
                        "success": True,
                        "pid": launch.pid,
                        "iso_path": str(CURRENT_STAGE_ISO),
                        "manifest_path": str(CURRENT_STAGE_MANIFEST)
                        if CURRENT_STAGE_MANIFEST.is_file()
                        else None,
                        "launch_receipt_path": str(launch.receipt_path),
                        "launch_receipt": launch.receipt,
                        "launch_command": launch.command,
                        "proof_command": launch.command,
                        "message": "Started clean Dolphin.app visual preview",
                    },
                )
                return
            launch = launch_proof_run(payload=payload)
            self.send_json_response(
                200,
                {
                    "success": True,
                    "pid": launch.process.pid,
                    "iso_path": str(CURRENT_STAGE_ISO),
                    "manifest_path": str(CURRENT_STAGE_MANIFEST)
                    if CURRENT_STAGE_MANIFEST.is_file()
                    else None,
                    "launch_receipt_path": str(launch.receipt_path),
                    "launch_receipt": launch.receipt,
                    "proof_command": launch.command,
                    "message": proof_launch_message("Started", launch.receipt),
                },
            )
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_build_and_launch(self) -> None:
        try:
            stage_data = self.read_json_body()
            if stage_data is None:
                self.send_json_response(400, {"success": False, "error": "No JSON body"})
                return
            if not isinstance(stage_data, dict):
                self.send_json_response(400, {"success": False, "error": "Stage payload must be an object"})
                return
            build_result = build_current_stage(stage_data)
            iso_summary = build_current_iso()
            clean_launch = requested_clean_dolphin_launch(stage_data)
            if clean_launch:
                launch = launch_clean_dolphin(payload=stage_data)
                pid = launch.pid
                command = launch.command
                message = "Built ISO and started clean Dolphin.app visual preview"
            else:
                launch = launch_proof_run(payload=stage_data)
                pid = launch.process.pid
                command = launch.command
                message = proof_launch_message(
                    "Built ISO and started",
                    launch.receipt,
                )
            self.send_json_response(
                200,
                {
                    "success": True,
                    **build_result,
                    "iso_path": str(CURRENT_STAGE_ISO),
                    "manifest_path": str(CURRENT_STAGE_MANIFEST),
                    "output_iso_file": iso_summary.get("output_iso_file"),
                    "pid": pid,
                    "assignment": iso_summary["assignment"],
                    "launch_receipt_path": str(launch.receipt_path),
                    "launch_receipt": launch.receipt,
                    "launch_command": command,
                    "proof_command": command,
                    "message": message,
                },
            )
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_tournament_build(self) -> None:
        try:
            payload = self.read_json_body()
            summary = build_tournament_iso(payload)
            self.send_json_response(
                200,
                {
                    "success": True,
                    "iso_path": str(CURRENT_STAGE_ISO),
                    "manifest_path": str(CURRENT_STAGE_MANIFEST),
                    "output_iso_file": summary.get("output_iso_file"),
                    "stages": summary["stages"],
                    "installed": summary["installed"],
                },
            )
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_tournament_build_and_launch(self) -> None:
        try:
            payload = self.read_json_body()
            summary = build_tournament_iso(payload)
            clean_launch = requested_clean_dolphin_launch(payload)
            if clean_launch:
                launch = launch_clean_dolphin(payload=payload)
                pid = launch.pid
                command = launch.command
                message = "Built ISO and started clean Dolphin.app visual preview"
            else:
                launch = launch_proof_run(TOURNAMENT_PROOF_SCENARIO, payload=payload)
                pid = launch.process.pid
                command = launch.command
                message = proof_launch_message(
                    "Built ISO and started",
                    launch.receipt,
                )
            self.send_json_response(
                200,
                {
                    "success": True,
                    "iso_path": str(CURRENT_STAGE_ISO),
                    "manifest_path": str(CURRENT_STAGE_MANIFEST),
                    "output_iso_file": summary.get("output_iso_file"),
                    "pid": pid,
                    "stages": summary["stages"],
                    "installed": summary["installed"],
                    "launch_receipt_path": str(launch.receipt_path),
                    "launch_receipt": launch.receipt,
                    "launch_command": command,
                    "proof_command": command,
                    "message": message,
                },
            )
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_package_build(self) -> None:
        try:
            payload = self.read_json_body()
            summary = build_package_iso(payload)
            self.send_json_response(
                200,
                {
                    "success": True,
                    "iso_path": str(PACKAGE_STAGE_ISO),
                    "manifest_path": str(PACKAGE_STAGE_MANIFEST),
                    "output_iso_file": summary.get("output_iso_file"),
                    "capacity": summary["capacity"],
                    "stages": summary["stages"],
                    "installed": summary["installed"],
                    "runtime_options": summary["runtime_options"],
                },
            )
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    @serialized_source_pack_build
    def handle_meta_stage_build(self) -> None:
        try:
            payload = self.read_json_body()
            self.send_json_response(200, run_meta_stage_build(payload))
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    @serialized_source_pack_build
    def handle_meta_stage_build_and_launch(self) -> None:
        try:
            payload = self.read_json_body()
            self.send_json_response(200, run_meta_stage_build_and_launch(payload))
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})

    def handle_package_build_and_launch(self) -> None:
        try:
            payload = self.read_json_body()
            summary = build_package_iso(payload)
            clean_launch = requested_clean_dolphin_launch(payload)
            if clean_launch:
                preview_stage = resolve_package_launch_stage(summary, payload)
                launch = launch_clean_dolphin(
                    payload=payload,
                    manifest_path=PACKAGE_STAGE_MANIFEST,
                    iso_path=PACKAGE_STAGE_ISO,
                    receipt_path=PACKAGE_STAGE_LAUNCH_RECEIPT,
                )
                pid = launch.pid
                command = launch.command
                proof_slot_index = preview_stage.get("slot_index")
                proof_stage_slug = preview_stage.get("stage_slug")
                proof_output_dir = None
                proof_report_path = None
                manual_preview_stage = stage_launch_summary(preview_stage)
                message = "Built custom stage package ISO and started clean Dolphin.app visual preview"
            else:
                launch = launch_package_proof_run(payload)
                pid = launch.process.pid
                command = launch.command
                proof_slot_index = launch.stage.get("slot_index")
                proof_stage_slug = launch.stage.get("stage_slug")
                proof_output_dir = str(launch.output_dir)
                proof_report_path = str(launch.report_path)
                manual_preview_stage = None
                message = proof_launch_message(
                    "Built custom stage package ISO and started",
                    launch.receipt,
                    package_aware=True,
                )
            self.send_json_response(
                200,
                {
                    "success": True,
                    "iso_path": str(PACKAGE_STAGE_ISO),
                    "manifest_path": str(PACKAGE_STAGE_MANIFEST),
                    "output_iso_file": summary.get("output_iso_file"),
                    "pid": pid,
                    "capacity": summary["capacity"],
                    "stages": summary["stages"],
                    "installed": summary["installed"],
                    "runtime_options": summary["runtime_options"],
                    "proof_slot_index": proof_slot_index,
                    "proof_stage_slug": proof_stage_slug,
                    "proof_output_dir": proof_output_dir,
                    "proof_report_path": proof_report_path,
                    "manual_preview_stage": manual_preview_stage,
                    "launch_command": command,
                    "proof_command": command,
                    "launch_receipt_path": str(launch.receipt_path),
                    "launch_receipt": launch.receipt,
                    "message": message,
                },
            )
        except RequestBodyError as error:
            self.send_json_response(400, {"success": False, "error": str(error)})
        except StageAuthoringValidationError as error:
            self.send_json_response(400, stage_authoring_error_payload(error))
        except Exception as error:
            traceback.print_exc()
            self.send_json_response(500, {"success": False, "error": str(error)})


WEB_API = web_api.install(sys.modules[__name__])


def main() -> int:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    server = StageEditorHTTPServer(("127.0.0.1", PORT), StageEditorHandler)
    print(f"Stage editor running at http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping stage editor.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
