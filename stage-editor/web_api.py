#!/usr/bin/env -S uv run python
"""Backend endpoints for the web Stage Builder UI (``stage-editor/web/``).

``server.py`` installs this module once per server module object
(``WEB_API = web_api.install(sys.modules[__name__])``) and calls
``WEB_API.dispatch(handler, method, path)`` at the top of ``do_GET`` and
``do_POST``. Every server internal is read from that module object at request
time, so tests that patch ``STAGES_DIR``, icon directories, card paths, or
build functions on the loaded server module also patch this API.

Endpoints
---------
``GET /web/``, ``/web/index.html``, ``/web/<path>``
    Static files under ``stage-editor/web/`` (no-store; traversal is refused;
    a missing file is a clean JSON 404). ``GET /web`` redirects to ``/web/``.
``GET /api/web/bootstrap``
    Lean UI payload: capabilities, stages, packs, stage tree, templates
    (no embedded stage payloads), lean component definitions, sources, music.
``GET /api/web/templates/<id>``
    One template plus a stage payload ready for ``POST /api/stages/create``.
    Slug-backed template stages drop their ``id`` so the new stage takes its
    runtime identity from its own name.
``GET /api/components/<definitionId>/geometry``
    Piece-local silhouette geometry (see "Geometry" below).
``POST /api/web/validate``
    The ``/api/stages/save`` conversion and validation pipeline without
    writing; validation failures are ``200 {ok: false, errors}``.
``POST /api/jobs``, ``GET /api/jobs``, ``GET /api/jobs/<id>?since=<n>``
    Queued meta-stage build / build-and-launch jobs (see "Jobs" below).
``GET /api/runtime-editor/stages/<slug>/edits``
    In-game editor card records for one stage, readable change summaries,
    and the stage rehydrated with those edits (see "In-game edits" below).
``POST /api/web/reveal``
    ``open -R`` for paths inside ``.runtime/`` or ``stage-editor/output/``.
``POST /api/stages/duplicate``
    Copy a stage into a pack (default: the source stage's pack) and append
    it to a managed pack's ``stage_order`` and ``selected_stage_slugs``. The
    copy drops the source ``id`` so it never shares the original's identity.

Definition categories and the Common set
----------------------------------------
``category`` is decided in this order:

1. ``decor``: decorative definitions.
2. ``base``: the in-game editor's base rule (native base prefab visual or a
   "complete playable base" collision role), or a block type ending in
   ``_base``.
3. ``wall``: ``generic_left_wall`` / ``generic_right_wall`` (or the
   ``generic_wall`` picker family), the in-game wall rule (every collision
   segment is a wall), or predominantly vertical collision: wall segments make
   up at least 80% of the segment length and the block is at least twice as
   tall as it is wide.
4. ``platform``: neutral platform block types (``*_platform`` other than
   ``rot_platform``, or ``platform``), surface/horizontal-platform collision
   without explicit segments, or exactly one floor segment whose length is at
   least the total wall length (thin pieces, not wall-dominated stage bodies).
5. ``surface``: every other gameplay definition.

``common`` mirrors the in-game COMMON toggle: the curated
``grCustomEditUICommonPlatforms`` list parsed from
``melee-decomp/src/melee/gr/grcustomeditadapter.inc`` (with a built-in copy
when the decomp is absent) plus every ``base`` and ``wall``. Its in-game label
is returned as ``commonLabel``. ``primitive_solid`` (in-game "Platform") is
included in the catalog even though ``component_definitions()`` omits it.

Collision segments in the bootstrap are ``{from, to, direction, ledge, drop}``
in the definition's collision reference frame (``collisionReference``).
``ledge``/``drop`` are the default floor flags (``null`` on walls and
ceilings). Segments marked ``fixed: true`` keep raw line flags; all others
follow the piece's surface toggles once those differ from the definition
defaults (the compiler's ``inheritMaterial`` rule). ``transformDirection: true``
means the runtime re-derives the direction after rotation.

Geometry
--------
Coordinates are piece-local: centred on the definition block, with the
reference rotation removed and scaled so the block's default ``width`` and
``height`` equal ``reference.width``/``reference.height``. Clients map
local -> world by scaling ``item.width / reference.width`` and
``item.height / reference.height``, rotating by ``item.rotation`` and
translating by ``item.x``/``item.y``; ``reference.rotation`` is therefore
always 0 and ``default_rotation`` reports the removed rotation. Source-mesh
triangles follow the editor-v2 / runtime mapping: selectors are matched to
inventory groups by PObj/DObj/JObj offsets (falling back to
descriptor/DObj/PObj indices), ownership is ``ownedPositionTriangles``, then
``ownedPositionIndices``, then ``sourcePositionIndices``, then whole groups.
Pieces without a mesh return their chained collision polygon as ``outline``
(neutral bases, the primitive box), or ``triangles: [], outline: null`` for
plain rectangles. Mesh results are cached as JSON under
``.runtime/cache/geometry/<id>.json`` keyed by the inventory's mtime/size and
a hash of the definition's visual and block transform; one cache miss
computes and caches every definition that shares the inventory.

Jobs
----
One daemon worker thread runs queued jobs one at a time and retires when idle.
Jobs call the same
``run_meta_stage_build`` / ``run_meta_stage_build_and_launch`` functions the
classic endpoints use, so builds also serialize with them through the
source-pack build lock. ``server.py`` has no ``log()`` helper; instead the
job captures (a) ``server.build_progress(phase, message)`` calls, which set
``phase`` and append ``message`` (phases: ``capacity``, ``compile``,
``bundle``, ``iso``, ``launch``, ``reveal``; then ``done``), (b) everything
the worker thread writes to ``sys.stdout``/``sys.stderr`` (the stage patcher's
prints, tracebacks; still echoed to the console), and (c) the captured
stdout/stderr of ``subprocess.run`` calls made by the worker thread (last
200 lines per call). Other threads, such as request logging, are never
captured. The last 20 jobs are kept in memory.

In-game edits
-------------
Records are decoded with ``tools/ingame_edit_card.py`` from the server's
memory card path. The stage's identity comes from the last build summary
(``stage-editor/output/meta-stage/meta_stage_build.summary.json``); when the
summary is missing or lacks the stage, the records are matched by the
compiler's identity for the saved stage (camelCase stages lose ``id`` on
conversion, so their identity is the name) or by the raw ``id`` hash the
classic status endpoint uses, and ``stale`` is ``null``. The rehydrated stage
keeps its id, name, and saved format (components or blocks; camelCase or
builder keys) and only rewrites values that changed. Pieces resolve by the
compiler's component ids; copies become new pieces with id
``copy_<ordinal>_<sourceId>`` built from the saved (pre-edit) source or the
palette definition; scale records are relative to the definition's source
transform, as the GRCS runtime stores them; card material codes map back to
names (0 -> ``basic``, since in-game Basic and Rock share engine code 0);
traction codes map to the twelve levels; hidden pieces get ``hidden: true``.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import importlib
import importlib.util
import io
import json
import math
import os
import shutil
import queue
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from collections import OrderedDict
from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, unquote

from tools.desktop_dolphin import LaunchBlockedError


API_VERSION = 1
GEOMETRY_CACHE_VERSION = 1
MAX_JOBS = 20
JOB_WORKER_IDLE_SECONDS = 30.0
MAX_JOB_LINES = 10_000
MAX_LINE_LENGTH = 2_000
MAX_SUBPROCESS_LINES = 200
GZIP_MIN_BYTES = 16 * 1024
JOB_KINDS = ("build", "build-and-launch", "test-stage", "build-native", "build-curated")
JOB_CONTROL_KEYS = frozenset({"kind", "reveal"})
COORDINATE_DIGITS = 4
MESH_DIGITS = 3

COMMON_PLATFORMS_FALLBACK: tuple[tuple[str, str], ...] = (
    ("primitive_solid", "Platform"),
    ("battlefield_left_platform", "Battlefield Platform"),
    ("dream_land_top_platform", "Dream Land Platform"),
    ("yoshis_story_left_platform", "Yoshi Platform"),
    ("yoshis_story_randall", "Randall the Cloud"),
    ("beyond_melee_smashville_moving_platform", "Smashville Platform"),
    ("beyond_melee_diet_ps_surface_02_portable", "Stadium Platform"),
    ("fountain_left_platform", "Fountain Platform"),
    ("ace_build_arena_ferox_surface_03_portable", "Arena Ferox Platform"),
    ("ace_build_scuttle_town_surface_01_portable", "Scuttle Town Platform"),
    ("akaneia_fichina_left_platform", "Fichina Platform"),
    ("akaneia_hyrule64_tent_roof", "Hyrule Tent Roof"),
    ("akaneia_metal_cavern_surface_01_portable", "Metal Cavern Platform"),
    ("akaneia_peachs_castle_64_surface_01_portable", "Peach Castle Platform"),
    ("akaneia_planet_zebes_64_surface_02_portable", "Planet Zebes Platform"),
    ("akaneia_saffron_city_64_west_floating_platform", "Saffron Platform"),
    ("akaneia_saturn_valley_surface_01_portable", "Saturn Valley Platform"),
    ("akaneia_village_moving_platform", "Village Moving Platform"),
    ("beyond_melee_baby_bowsers_castle_surface_02_portable", "Baby Bowser Platform"),
    ("beyond_melee_dual_zone_surface_02_portable", "Dual Zone Platform"),
    ("beyond_melee_kongo_falls_surface_02_portable", "Kongo Falls Platform"),
    ("beyond_melee_kongo_jungle_64_surface_01_portable", "Kongo Jungle Platform"),
    ("beyond_melee_poke_float_stadium_2_surface_02_portable", "Poke Float Platform"),
    ("beyond_melee_sprout_tower_surface_01_portable", "Sprout Tower Platform"),
    ("beyond_melee_vapor_story_surface_02_portable", "Vapor Story Platform"),
    ("beyond_melee_wasteland_surface_01_portable", "Wasteland Platform"),
    ("beyond_melee_yoshi_island_zone_surface_01_portable", "Yoshi Island Platform"),
    ("project_rs_cookie_land_surface_02_portable", "Cookie Land Platform"),
)
COMMON_ADAPTER_PATH = Path("melee-decomp/src/melee/gr/grcustomeditadapter.inc")
_COMMON_ENTRY_PATTERN = re.compile(r'\{\s*"([^"\\]+)"\s*,\s*"([^"\\]+)"\s*\}')

# In-game material table order is NATIVE, BASIC, ROCK, GRASS, WOOD, METAL, ICE,
# RUBBER with engine codes 0, 0, 0, 3, 4, 6, 12, 2. NATIVE clears the record's
# material bit, and BASIC/ROCK share code 0, so 0 maps back to "basic".
CARD_MATERIAL_NAMES = {0: "basic", 2: "rubber", 3: "grass", 4: "wood", 6: "metal", 12: "ice"}
MATERIAL_LABELS = {
    "native": "Native",
    "basic": "Basic",
    "rock": "Rock",
    "grass": "Grass",
    "wood": "Wood",
    "metal": "Metal",
    "ice": "Ice",
    "rubber": "Rubber",
}
PROPERTY_POSITION = 0x00000001
PROPERTY_ROTATION = 0x00000002
PROPERTY_SCALE = 0x00000004
PROPERTY_HIDDEN = 0x00000008
PROPERTY_DROP_THROUGH = 0x00000010
PROPERTY_LEFT_LEDGE = 0x00000020
PROPERTY_RIGHT_LEDGE = 0x00000040
PROPERTY_TECHABLE = 0x00000080
PROPERTY_MATERIAL = 0x00000100
PROPERTY_TRACTION = 0x00000200
PROPERTY_LAYER = 0x00000400
PROPERTY_DELETED = 0x00000800
PROPERTY_OWNER = 0x00002000
PROPERTY_IS_BASE = 0x00004000
PALETTE_COMPONENT_PREFIX = "__editor_palette__"
CHANGE_KIND_ORDER = {"piece": 0, "copy": 1, "bounds": 2, "spawn": 3, "respawn": 4}
WALL_DIRECTIONS = frozenset({"lwall", "rwall"})
_DIRECTION_ALIASES = {
    "floor": "floor",
    "drop_through": "floor",
    "solid_floor": "floor",
    "platform": "floor",
    "ceiling": "ceiling",
    "ceil": "ceiling",
    "rwall": "rwall",
    "right_wall": "rwall",
    "rightwall": "rwall",
    "lwall": "lwall",
    "left_wall": "lwall",
    "leftwall": "lwall",
}


def install(server: ModuleType) -> "WebApi":
    """Create the web API bound to one loaded ``server.py`` module object."""

    return WebApi(server)


class HttpError(Exception):
    """An error with an HTTP status and an optional extra JSON payload."""

    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


# --------------------------------------------------------------------------- utils


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _finite(value: Any, fallback: float = 0.0) -> float:
    if isinstance(value, bool):
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    return number if math.isfinite(number) else fallback


def _round(value: float, digits: int = COORDINATE_DIGITS) -> float:
    rounded = round(float(value), digits)
    return 0.0 if rounded == 0 else rounded


def _format_number(value: float, digits: int = 1) -> str:
    text = f"{value:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _format_signed(value: float) -> str:
    return "0.0" if abs(value) < 0.05 else f"{value:+.1f}"


def _offset_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text, 16) if text.lower().startswith("0x") else int(text, 10)
    except ValueError:
        return None


def _first_present(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as temp_file:
            json.dump(payload, temp_file, separators=(",", ":"))
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def _load_repo_module(name: str, path: Path) -> ModuleType:
    """Return an already-imported module or import it from its repo path."""

    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not import {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


@lru_cache(maxsize=4)
def _common_labels_cached(path: str, mtime_ns: int) -> tuple[tuple[str, str], ...]:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return COMMON_PLATFORMS_FALLBACK
    start = text.find("grCustomEditUICommonPlatforms[]")
    if start < 0:
        return COMMON_PLATFORMS_FALLBACK
    end = text.find("};", start)
    pairs = tuple(_COMMON_ENTRY_PATTERN.findall(text[start : end if end > 0 else None]))
    return pairs or COMMON_PLATFORMS_FALLBACK


def common_definition_labels(root: Path) -> dict[str, str]:
    """Curated in-game COMMON library entries mapped to their in-game labels."""

    path = Path(root) / COMMON_ADAPTER_PATH
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError:
        return dict(COMMON_PLATFORMS_FALLBACK)
    return dict(_common_labels_cached(str(path), mtime_ns))


# ------------------------------------------------------------- definition catalog


def _segment_point(segment: dict[str, Any], key: str) -> tuple[float, float] | None:
    raw = segment.get(key)
    if raw is None:
        raw = segment.get({"from": "start", "to": "end"}[key])
    if isinstance(raw, dict):
        return _finite(raw.get("x")), _finite(raw.get("y"))
    if isinstance(raw, (list, tuple)) and len(raw) >= 2:
        return _finite(raw[0]), _finite(raw[1])
    return None


def _normalized_direction(raw: Any) -> str:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return {1: "floor", 2: "ceiling", 4: "rwall", 8: "lwall"}.get(raw, "floor")
    return _DIRECTION_ALIASES.get(str(raw or "floor").strip().lower(), "floor")


def _segment_lengths(segments: Iterable[dict[str, Any]]) -> dict[str, Any]:
    totals = {"floor": 0.0, "wall": 0.0, "ceiling": 0.0, "floor_count": 0}
    for segment in segments:
        start = _segment_point(segment, "from")
        end = _segment_point(segment, "to")
        if start is None or end is None:
            continue
        length = math.dist(start, end)
        direction = _normalized_direction(segment.get("direction"))
        if direction in WALL_DIRECTIONS:
            totals["wall"] += length
        elif direction == "ceiling":
            totals["ceiling"] += length
        else:
            totals["floor"] += length
            totals["floor_count"] += 1
    return totals


def definition_category(definition_id: str, definition: dict[str, Any]) -> str:
    """Library category for one definition (see the module docstring)."""

    if definition.get("kind") == "decorative":
        return "decor"
    if definition.get("kind") == "actor":
        return "hazard"
    block = definition.get("block") if isinstance(definition.get("block"), dict) else {}
    visual = definition.get("visual") if isinstance(definition.get("visual"), dict) else {}
    collision = (
        definition.get("collision") if isinstance(definition.get("collision"), dict) else {}
    )
    picker = (
        definition.get("runtimeEditorPicker")
        if isinstance(definition.get("runtimeEditorPicker"), dict)
        else {}
    )
    block_type = str(block.get("type") or "")
    if (
        visual.get("kind") == "native_base_prefab"
        or collision.get("role") == "complete playable base"
        or block_type.endswith("_base")
        or str(picker.get("family") or "").endswith("_base")
    ):
        return "base"
    segments = [
        segment for segment in block.get("collisionSegments") or [] if isinstance(segment, dict)
    ]
    directions = {_normalized_direction(segment.get("direction")) for segment in segments}
    lengths = _segment_lengths(segments)
    total_length = lengths["floor"] + lengths["wall"] + lengths["ceiling"]
    width = abs(_finite(block.get("width"), 1.0))
    height = abs(_finite(block.get("height"), 1.0))
    if (
        definition_id in ("generic_left_wall", "generic_right_wall")
        or picker.get("family") == "generic_wall"
        or (directions and directions <= WALL_DIRECTIONS)
        or (
            total_length > 0
            and lengths["wall"] >= 0.8 * total_length
            and height >= 2.0 * width
        )
    ):
        return "wall"
    if (
        (block_type.endswith("_platform") and block_type != "rot_platform")
        or block_type == "platform"
        or (not segments and collision.get("shape") in ("surface", "horizontal_platform"))
        or (lengths["floor_count"] == 1 and lengths["floor"] >= lengths["wall"])
    ):
        return "platform"
    return "surface"


def _proof_state(definition: dict[str, Any]) -> str | None:
    proof = definition.get("crossHostDolphinProof")
    state = str(proof.get("state") or "") if isinstance(proof, dict) else ""
    return state if state in ("verified", "needs_playtest") else None


def _lean_segment(segment: dict[str, Any], block: dict[str, Any]) -> dict[str, Any]:
    direction = _normalized_direction(segment.get("direction"))
    start = _segment_point(segment, "from") or (0.0, 0.0)
    end = _segment_point(segment, "to") or (0.0, 0.0)
    lean: dict[str, Any] = {
        "from": [_round(start[0]), _round(start[1])],
        "to": [_round(end[0]), _round(end[1])],
        "direction": direction,
    }
    raw_lo = segment.get("loFlags", segment.get("lo_flags"))
    if segment.get("inheritMaterial") is True:
        property_flags = segment.get("propertyFlags")
        if property_flags is None and raw_lo is not None:
            property_flags = (int(_finite(raw_lo)) >> 8) & 0xFF
        property_flags = int(_finite(property_flags)) & 0xFF
        drop = bool(property_flags & 0x01)
        ledge = bool(property_flags & 0x02)
    elif raw_lo is not None:
        lo_flags = int(_finite(raw_lo)) & 0xFFFF
        drop = bool(lo_flags & 0x0100)
        ledge = bool(lo_flags & 0x0200)
        lean["fixed"] = True
    else:
        drop = bool(segment.get("dropThrough", block.get("dropThrough", False)))
        ledge = bool(segment.get("ledgeGrab", block.get("ledgeGrab", False)))
    floor = direction == "floor"
    lean["ledge"] = ledge if floor else None
    lean["drop"] = drop if floor else None
    if segment.get("transformDirection") is True:
        lean["transformDirection"] = True
    return lean


def _visual_selectors(visual: dict[str, Any]) -> list[tuple[dict[str, Any], bool]]:
    """Mesh selectors as ``(selector, owns_whole_group)`` like editor-v2."""

    selectors: list[tuple[dict[str, Any], bool]] = []
    for key in ("sourceDObjs", "sourcePObjs"):
        for reference in visual.get(key) or []:
            if isinstance(reference, dict):
                selectors.append((reference, True))
    for group in visual.get("modelGroups") or []:
        if not isinstance(group, dict):
            continue
        descriptor = _first_present(group, "descriptor", "descriptorIndex", "descriptor_index")
        dobjs = group.get("dobjs") if isinstance(group.get("dobjs"), list) else []
        if dobjs:
            for dobj_index in dobjs:
                selectors.append(({**group, "descriptor": descriptor, "dobjIndex": dobj_index}, False))
        else:
            selectors.append(({**group, "descriptor": descriptor}, False))
    return selectors


def _inventory_name(visual: dict[str, Any]) -> str | None:
    if visual.get("kind") != "source_mesh_reference":
        return None
    name = str(visual.get("modelAsset") or "").strip()
    if not name or name.lower().endswith(".dat") or "/" in name or "\\" in name:
        return None
    return name if name.endswith(".json") else f"{name}.json"


def lean_definition(
    definition_id: str,
    definition: dict[str, Any],
    *,
    common_labels: dict[str, str],
    has_mesh: bool,
) -> dict[str, Any]:
    """Bootstrap entry for one definition, without heavy index arrays."""

    block = definition.get("block") if isinstance(definition.get("block"), dict) else {}
    visual = definition.get("visual") if isinstance(definition.get("visual"), dict) else {}
    source = definition.get("source") if isinstance(definition.get("source"), dict) else {}
    kind = definition.get("kind") if definition.get("kind") in ("decorative", "actor") else "gameplay"
    category = definition_category(definition_id, definition)
    lean_block: dict[str, Any] = {
        "type": str(block.get("type") or definition_id),
        "x": _finite(block.get("x")),
        "y": _finite(block.get("y")),
        "width": _finite(block.get("width"), 1.0),
        "height": _finite(block.get("height"), 1.0),
        "rotation": _finite(block.get("rotation")),
        "dropThrough": bool(block.get("dropThrough", False)),
        "ledgeGrab": bool(block.get("ledgeGrab", False)),
        "techable": bool(block.get("techable", True)),
        "material": block.get("material", "basic"),
        "color": block.get("color"),
    }
    for key in (
        "traction",
        "texture",
        "visualOnly",
        "collisionOnly",
        "visualHeight",
        "visualAnchor",
        "motion",
    ):
        if key in block:
            lean_block[key] = deepcopy(block[key])
    segments = [
        _lean_segment(segment, block)
        for segment in block.get("collisionSegments") or []
        if isinstance(segment, dict)
    ]
    if segments:
        reference = {
            "width": _finite(block.get("collisionReferenceWidth"), lean_block["width"]),
            "height": _finite(block.get("collisionReferenceHeight"), lean_block["height"]),
            "rotation": _finite(
                block.get("collisionReferenceRotation"), lean_block["rotation"]
            ),
        }
    else:
        reference = {"width": lean_block["width"], "height": lean_block["height"], "rotation": 0.0}
    reuse_policy = definition.get("reusePolicy")
    return {
        "id": definition_id,
        "name": str(definition.get("name") or definition_id),
        "kind": kind,
        "source": {
            "project": source.get("project"),
            "stage": source.get("stage"),
            "stageId": source.get("stageId"),
        },
        "reusable": definition.get("reusable", True) is not False,
        "reusePolicy": deepcopy(reuse_policy) if isinstance(reuse_policy, dict) else None,
        "surfaceEditable": kind == "gameplay" and definition.get("surfaceEditable") is not False,
        "renderLayer": visual.get("renderLayer", "background" if kind == "decorative" else "foreground"),
        "proof": _proof_state(definition),
        "category": category,
        "common": definition_id in common_labels or category in ("base", "wall"),
        "commonLabel": common_labels.get(definition_id),
        "block": lean_block,
        "collisionSegments": segments,
        "collisionReference": reference,
        "hasMesh": has_mesh,
        "modelAsset": str(visual.get("modelAsset")) if visual.get("modelAsset") else None,
    }


# ------------------------------------------------------------------- geometry


def _source_transform(visual: dict[str, Any], block: dict[str, Any]) -> dict[str, float]:
    raw = visual.get("sourceTransform") if isinstance(visual.get("sourceTransform"), dict) else {}
    return {
        "x": _finite(raw.get("x"), _finite(block.get("x"))),
        "y": _finite(raw.get("y"), _finite(block.get("y"))),
        "width": _finite(raw.get("width"), _finite(block.get("width"), 1.0)),
        "height": _finite(raw.get("height"), _finite(block.get("height"), 1.0)),
        "rotation": _finite(raw.get("rotation"), 0.0),
    }


def _group_matches_selector(group: dict[str, Any], selector: dict[str, Any]) -> bool:
    for selector_keys, group_key in (
        (("pobjOffset", "pobj_offset"), "pobj_offset"),
        (("dobjOffset", "dobj_offset"), "dobj_offset"),
        (("jobjOffset", "jobj_offset"), "jobj_offset"),
    ):
        wanted = _offset_int(_first_present(selector, *selector_keys))
        actual = _offset_int(group.get(group_key))
        if wanted is not None and actual is not None and wanted != actual:
            return False
    descriptor = _first_present(selector, "descriptor", "descriptorIndex", "descriptor_index")
    group_descriptor = _first_present(group, "descriptor_index", "descriptor")
    if descriptor is not None and _offset_int(descriptor) != _offset_int(group_descriptor):
        return False
    dobj_index = _first_present(selector, "dobjIndex", "dobj_index", "dobj")
    group_dobj = _first_present(group, "dobj_index", "dobj")
    if dobj_index is not None and _offset_int(dobj_index) != _offset_int(group_dobj):
        return False
    pobj_index = _first_present(selector, "pobjIndex", "pobj_index", "pobj")
    if (
        pobj_index is not None
        and group.get("pobj_index") is not None
        and _offset_int(pobj_index) != _offset_int(group.get("pobj_index"))
    ):
        return False
    return True


def _index_tuple(values: Any) -> tuple[int, ...]:
    if not isinstance(values, (list, tuple)):
        return ()
    result: list[int] = []
    for value in values:
        number = _offset_int(value)
        if number is not None:
            result.append(number)
    return tuple(result)


def _triangle_points(raw: Any) -> list[tuple[float, float]]:
    if not isinstance(raw, (list, tuple)):
        return []
    points = []
    for point in raw:
        if isinstance(point, (list, tuple)) and len(point) >= 2:
            points.append((_finite(point[0]), _finite(point[1])))
    return points


def owned_mesh_triangles(
    visual: dict[str, Any],
    inventory: dict[str, Any],
) -> list[list[tuple[float, float]]]:
    """World-space triangles owned by a definition's source-mesh selectors."""

    selectors = _visual_selectors(visual)
    if not selectors:
        return []
    component_indices = set(_index_tuple(
        visual.get("sourcePositionIndices", visual.get("source_position_indices"))
    ))
    triangles: list[list[tuple[float, float]]] = []
    for group in inventory.get("visual_groups") or []:
        if not isinstance(group, dict):
            continue
        matching = [(selector, whole) for selector, whole in selectors if _group_matches_selector(group, selector)]
        if not matching:
            continue
        owned_indices: set[int] = set()
        owned_triangles: set[tuple[int, ...]] = set()
        for selector, _whole in matching:
            owned_indices.update(_index_tuple(
                selector.get("ownedPositionIndices", selector.get("owned_position_indices"))
            ))
            for triangle in selector.get("ownedPositionTriangles", selector.get("owned_position_triangles")) or []:
                key = _index_tuple(triangle)
                if len(key) >= 3:
                    owned_triangles.add(key)
        owns_whole_group = False
        if not owned_indices and not owned_triangles:
            if component_indices:
                owned_indices = component_indices
            else:
                owns_whole_group = any(whole for _selector, whole in matching)
        selected: list[list[tuple[float, float]]] = []
        for triangle in group.get("indexed_triangles") or []:
            if not isinstance(triangle, dict):
                continue
            points = _triangle_points(triangle.get("points"))
            if len(points) < 3:
                continue
            indices = _index_tuple(triangle.get("position_indices", triangle.get("positionIndices")))
            if owned_triangles:
                if indices not in owned_triangles:
                    continue
            elif owned_indices:
                if len(indices) < 3 or not all(index in owned_indices for index in indices):
                    continue
            selected.append(points[:3])
        if not selected and owns_whole_group:
            for raw_triangle in group.get("triangles") or []:
                points = _triangle_points(raw_triangle)
                if len(points) >= 3:
                    selected.append(points[:3])
        triangles.extend(selected)
    return triangles


def _bounds(points: Iterable[tuple[float, float]]) -> dict[str, float] | None:
    xs: list[float] = []
    ys: list[float] = []
    for x, y in points:
        xs.append(x)
        ys.append(y)
    if not xs:
        return None
    return {
        "left": _round(min(xs)),
        "right": _round(max(xs)),
        "bottom": _round(min(ys)),
        "top": _round(max(ys)),
    }


def _rect_bounds(block: dict[str, Any]) -> dict[str, float]:
    half_width = abs(_finite(block.get("width"), 1.0)) / 2.0
    half_height = abs(_finite(block.get("height"), 1.0)) / 2.0
    return {
        "left": _round(-half_width),
        "right": _round(half_width),
        "bottom": _round(-half_height),
        "top": _round(half_height),
    }


def _chain_segments(segments: list[dict[str, Any]], tolerance: float = 0.05) -> list[list[tuple[float, float]]]:
    """Chain collision segments into polylines by shared endpoints."""

    edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for segment in segments:
        a = _segment_point(segment, "from")
        b = _segment_point(segment, "to")
        if a is None or b is None:
            continue
        if math.dist(a, b) > 1e-9:
            edges.append((a, b))
    remaining = list(range(len(edges)))
    chains: list[list[tuple[float, float]]] = []
    while remaining:
        first = remaining.pop(0)
        chain = [edges[first][0], edges[first][1]]
        grew = True
        while grew:
            grew = False
            if len(chain) > 2 and math.dist(chain[0], chain[-1]) <= tolerance:
                break
            for index in list(remaining):
                a, b = edges[index]
                if math.dist(a, chain[-1]) <= tolerance:
                    chain.append(b)
                elif math.dist(b, chain[-1]) <= tolerance:
                    chain.append(a)
                elif math.dist(b, chain[0]) <= tolerance:
                    chain.insert(0, a)
                elif math.dist(a, chain[0]) <= tolerance:
                    chain.insert(0, b)
                else:
                    continue
                remaining.remove(index)
                grew = True
                break
        if len(chain) > 2 and math.dist(chain[0], chain[-1]) <= tolerance:
            chain.pop()
        chains.append(chain)
    return chains


def _polygon_area(points: list[tuple[float, float]]) -> float:
    if len(points) < 3:
        return 0.0
    total = 0.0
    for index, (x0, y0) in enumerate(points):
        x1, y1 = points[(index + 1) % len(points)]
        total += x0 * y1 - x1 * y0
    return abs(total) / 2.0


def collision_outline(block: dict[str, Any]) -> list[tuple[float, float]] | None:
    """The largest chained collision polygon in piece-local coordinates."""

    segments = [segment for segment in block.get("collisionSegments") or [] if isinstance(segment, dict)]
    if not segments:
        return None
    chains = [chain for chain in _chain_segments(segments) if len(chain) >= 3]
    if not chains:
        return None
    best = max(chains, key=_polygon_area)
    width = _finite(block.get("width"), 1.0)
    height = _finite(block.get("height"), 1.0)
    reference_width = _finite(block.get("collisionReferenceWidth"), width) or width or 1.0
    reference_height = _finite(block.get("collisionReferenceHeight"), height) or height or 1.0
    reference_rotation = _finite(
        block.get("collisionReferenceRotation"), _finite(block.get("rotation"))
    )
    scale_x = width / reference_width if abs(reference_width) > 1e-9 else 1.0
    scale_y = height / reference_height if abs(reference_height) > 1e-9 else 1.0
    angle = math.radians(-reference_rotation)
    cos_a, sin_a = math.cos(angle), math.sin(angle)
    outline = []
    for x, y in best:
        local_x, local_y = x * scale_x, y * scale_y
        outline.append((local_x * cos_a - local_y * sin_a, local_x * sin_a + local_y * cos_a))
    if _polygon_area(outline) <= 1e-6:
        return None
    return outline


def collision_geometry(definition_id: str, definition: dict[str, Any]) -> dict[str, Any]:
    """Geometry for definitions without a decoded mesh (outline or rectangle)."""

    block = definition.get("block") if isinstance(definition.get("block"), dict) else {}
    outline = collision_outline(block)
    payload = {
        "id": definition_id,
        "reference": {
            "width": _finite(block.get("width"), 1.0),
            "height": _finite(block.get("height"), 1.0),
            "rotation": 0.0,
        },
        "default_rotation": _finite(block.get("rotation")),
        "triangles": [],
        "outline": None,
        "bounds": _rect_bounds(block),
        "source": "rect",
    }
    if outline:
        payload["outline"] = [[_round(x), _round(y)] for x, y in outline]
        payload["bounds"] = _bounds(outline) or payload["bounds"]
        payload["source"] = "outline"
    return payload


def mesh_geometry(
    definition_id: str,
    definition: dict[str, Any],
    inventory: dict[str, Any],
) -> dict[str, Any]:
    """Owned source-mesh triangles mapped into piece-local coordinates."""

    block = definition.get("block") if isinstance(definition.get("block"), dict) else {}
    visual = definition.get("visual") if isinstance(definition.get("visual"), dict) else {}
    source = _source_transform(visual, block)
    block_width = _finite(block.get("width"), 1.0)
    block_height = _finite(block.get("height"), 1.0)
    scale_x = block_width / source["width"] if abs(source["width"]) > 1e-9 else 1.0
    scale_y = block_height / source["height"] if abs(source["height"]) > 1e-9 else 1.0
    angle = math.radians(-source["rotation"])
    cos_a, sin_a = math.cos(angle), math.sin(angle)

    def local(point: tuple[float, float]) -> tuple[float, float]:
        dx = (point[0] - source["x"]) * scale_x
        dy = (point[1] - source["y"]) * scale_y
        return dx * cos_a - dy * sin_a, dx * sin_a + dy * cos_a

    triangles: list[list[float]] = []
    local_points: list[tuple[float, float]] = []
    for triangle in owned_mesh_triangles(visual, inventory):
        mapped = [local(point) for point in triangle]
        local_points.extend(mapped)
        triangles.append([_round(value, MESH_DIGITS) for point in mapped for value in point])
    if not triangles:
        fallback = collision_geometry(definition_id, definition)
        fallback["warning"] = "No owned source-mesh triangles matched this definition"
        return fallback
    return {
        "id": definition_id,
        "reference": {"width": block_width, "height": block_height, "rotation": 0.0},
        "default_rotation": _finite(block.get("rotation")),
        "triangles": triangles,
        "outline": None,
        "bounds": _bounds(local_points),
        "source": "mesh",
    }


def _geometry_definition_key(definition: dict[str, Any]) -> str:
    block = definition.get("block") if isinstance(definition.get("block"), dict) else {}
    material = {
        "visual": definition.get("visual"),
        "block": {key: block.get(key) for key in ("x", "y", "width", "height", "rotation")},
    }
    encoded = json.dumps(material, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()


# -------------------------------------------------------------- in-game edits


def _container_for(item: dict[str, Any], key: str, keys: tuple[str, ...]) -> dict[str, Any]:
    """Return the dict a component instance stores ``key``-style values in."""

    existing = item.get(key)
    if isinstance(existing, dict):
        return existing
    if any(name in item for name in keys):
        return item
    created: dict[str, Any] = {}
    item[key] = created
    return created


TRANSFORM_KEYS = ("x", "y", "width", "height", "rotation")
SURFACE_KEYS = ("material", "traction", "dropThrough", "ledgeGrab", "techable")
# Engine material codes of saved material names (stage_patcher.MATERIAL_MAP).
MATERIAL_ENGINE_CODES = {
    "basic": 0,
    "rock": 0,
    "stone": 0,
    "grass": 3,
    "wood": 4,
    "metal": 6,
    "ice": 12,
    "rubber": 2,
    "dirt": 2,
}


def _stage_point_keys(stage: dict[str, Any], *, editor_format: bool) -> dict[str, str]:
    def pick(camel: str, snake: str) -> str:
        if camel in stage:
            return camel
        if snake in stage:
            return snake
        return camel if editor_format else snake

    return {
        "blast": pick("blastZone", "blast_zone"),
        "spawn": pick("spawnPoints", "spawns"),
        "respawn": pick("respawnPoints", "respawns"),
    }


class StageCardEdits:
    """Apply decoded in-game card records to a saved stage JSON document."""

    def __init__(
        self,
        *,
        stage: dict[str, Any],
        records: list[dict[str, Any]],
        stage_components: ModuleType,
        card_tool: ModuleType,
        normalized_points: dict[str, list[dict[str, float]]] | None = None,
        source_package: bytes | None = None,
    ) -> None:
        self.stage = deepcopy(stage)
        self.records = records
        self.sc = stage_components
        self.card = card_tool
        self.normalized_points = normalized_points or {}
        self.source_package = source_package
        self.collision_kind_fields: dict[int, list[dict[str, Any]] | None] = {}
        self.warnings: list[str] = []
        self.changes: list[dict[str, Any]] = []
        self.editor_format = any(
            key in stage for key in ("spawnPoints", "blastZone", "cameraBounds")
        )
        self.keys = _stage_point_keys(self.stage, editor_format=self.editor_format)
        components = self.stage.get("components")
        self.components: list[Any] | None = (
            components if isinstance(components, list) and components else None
        )
        blocks = self.stage.get("blocks")
        self.blocks: list[Any] = blocks if isinstance(blocks, list) else []
        self.entries: list[dict[str, Any]] = []
        self.by_hash: dict[str, dict[str, Any]] = {}
        self.record_entries: dict[str, dict[str, Any]] = {}
        self.deleted: set[int] = set()
        self._index_items()
        self.prototype_definitions = self._prototype_definitions()

    # ---------------------------------------------------------------- indexing

    def _hash(self, value: str) -> str:
        return f"{self.card._stable_u32(value):08x}"

    def _definition(self, definition_id: str | None) -> dict[str, Any] | None:
        if not definition_id:
            return None
        lookup = getattr(self.sc, "_runtime_editor_definition", None)
        if lookup is not None:
            return lookup(definition_id)
        return self.sc.COMPONENT_DEFINITIONS.get(definition_id)

    def _add_entry(
        self,
        *,
        container: str,
        index: int,
        item: dict[str, Any],
        candidates: list[str],
        definition_id: str | None,
        scale_reference: dict[str, Any] | None,
    ) -> None:
        primary = candidates[0]
        entry = {
            "container": container,
            "index": index,
            "item": item,
            "original": deepcopy(item),
            "component_id": primary,
            "definition_id": definition_id,
            "scale_reference": scale_reference,
        }
        self.entries.append(entry)
        for candidate in candidates:
            self.by_hash.setdefault(self._hash(candidate), entry)

    def _source_scale_reference(self, visual: Any) -> dict[str, Any] | None:
        if not isinstance(visual, dict):
            return None
        transform = visual.get("sourceTransform")
        if not isinstance(transform, dict):
            return None
        return {
            "width": _finite(transform.get("width")) or None,
            "height": _finite(transform.get("height")) or None,
        }

    def _index_items(self) -> None:
        sc = self.sc
        definitions = getattr(sc, "COMPONENT_DEFINITIONS", {})
        neutral_platforms = getattr(sc, "NEUTRAL_PLATFORM_COMPONENT_IDS", frozenset())
        from stage_defaults import BLOCK_TYPE_DEFAULTS
        position = 0
        if self.components is not None:
            for index, item in enumerate(self.components):
                position += 1
                if not isinstance(item, dict):
                    continue
                definition_id = sc._instance_definition_id(item)
                component_id = sc._component_instance_id(item, definition_id, index)
                definition = self._definition(definition_id)
                self._add_entry(
                    container="components",
                    index=index,
                    item=item,
                    candidates=[component_id],
                    definition_id=definition_id if definition is not None else None,
                    scale_reference=self._source_scale_reference(
                        definition.get("visual") if definition else None
                    ),
                )
        for index, block in enumerate(self.blocks):
            if not isinstance(block, dict):
                position += 1
                continue
            component = block.get("component") if isinstance(block.get("component"), dict) else None
            if self.components is not None and component is not None:
                continue
            candidates: list[str] = []
            if component and str(component.get("id") or "").strip():
                candidates.append(str(component["id"]).strip())
            block_type = str(block.get("type") or "")
            # A legacy block's defaults can assign a fixed component ID even
            # when its JSON only names a type (e.g. Yoshi's native base).
            if component is None:
                default_component = BLOCK_TYPE_DEFAULTS.get(block_type, {}).get("component")
                if default_component and default_component.get("id"):
                    candidates.append(default_component["id"])
            definition_id = None
            if component:
                definition_id = str(
                    component.get("definitionId") or component.get("componentId") or ""
                ) or None
            if not definition_id and block_type in definitions and block_type not in neutral_platforms:
                definition_id = block_type
            definition = self._definition(definition_id)
            scale_reference = None
            if component is not None:
                scale_reference = self._source_scale_reference(component.get("visual"))
            if definition is not None:
                if block.get("id"):
                    candidates.append(str(block["id"]))
                candidates.append(f"{definition_id}:{index}")
                if scale_reference is None:
                    scale_reference = self._source_scale_reference(definition.get("visual"))
            slug = self.card._slug(block_type, "component")
            candidates.append(f"{position:02d}_{slug}")
            if position != index:
                candidates.append(f"{index:02d}_{slug}")
            name_definition = definition_id or (block_type if block_type in definitions else None)
            self._add_entry(
                container="blocks",
                index=index,
                item=block,
                candidates=candidates,
                definition_id=name_definition,
                scale_reference=scale_reference,
            )
            position += 1

    def _prototype_definitions(self) -> dict[str, str]:
        mapping: dict[str, str] = {}
        definitions = dict(getattr(self.sc, "COMPONENT_DEFINITIONS", {}))
        definitions.setdefault("primitive_solid", {})
        for definition_id in definitions:
            mapping.setdefault(self._hash(definition_id), definition_id)
            mapping.setdefault(self._hash(PALETTE_COMPONENT_PREFIX + definition_id), definition_id)
        return mapping

    # ------------------------------------------------------------- base values

    def _definition_block(self, definition_id: str | None) -> dict[str, Any]:
        definition = self._definition(definition_id)
        block = definition.get("block") if isinstance(definition, dict) else None
        return block if isinstance(block, dict) else {}

    def _base_transform(self, entry: dict[str, Any]) -> dict[str, float]:
        item = entry["item"]
        defaults = self._definition_block(entry.get("definition_id"))
        if entry["container"] == "components":
            transform = item.get("transform") if isinstance(item.get("transform"), dict) else item
        else:
            transform = item
        return {
            key: _finite(
                transform.get(key, item.get(key, defaults.get(key))),
                1.0 if key in ("width", "height") else 0.0,
            )
            for key in TRANSFORM_KEYS
        }

    def _base_surface(self, entry: dict[str, Any]) -> dict[str, Any]:
        item = entry["item"]
        defaults = self._definition_block(entry.get("definition_id"))
        if entry["container"] == "components":
            surface = item.get("surface") if isinstance(item.get("surface"), dict) else item
        else:
            surface = item
        result = {}
        for key, fallback in (
            ("material", "basic"),
            ("traction", None),
            ("dropThrough", False),
            ("ledgeGrab", False),
            ("techable", True),
        ):
            result[key] = surface.get(key, defaults.get(key, fallback))
        result["hidden"] = bool(item.get("hidden", False))
        return result

    def _entry_name(self, entry: dict[str, Any] | None, fallback: str | None = None) -> str | None:
        if entry is None:
            return fallback
        definition = self._definition(entry.get("definition_id"))
        if isinstance(definition, dict) and definition.get("name"):
            return str(definition["name"])
        item = entry["item"]
        component = item.get("component") if isinstance(item.get("component"), dict) else {}
        return str(
            component.get("name") or item.get("name") or item.get("type") or entry["component_id"]
        )

    # ------------------------------------------------------------ record decode

    def _mask(self, record: dict[str, Any]) -> int:
        return int(str(record.get("property_mask") or "0"), 16)

    def _flag(self, record: dict[str, Any], bit: int) -> bool | None:
        if not self._mask(record) & bit:
            return None
        return bool(int(str(record.get("property_values") or "0"), 16) & bit)

    def _record_fields(self, record: dict[str, Any]) -> dict[str, Any]:
        mask = self._mask(record)
        transform = record.get("transform") or {}
        fields: dict[str, Any] = {}
        if mask & PROPERTY_POSITION:
            fields["x"] = _round(_finite(transform.get("x")))
            fields["y"] = _round(_finite(transform.get("y")))
        if mask & PROPERTY_ROTATION:
            fields["rotation"] = _round(_finite(transform.get("rotation")))
        if mask & PROPERTY_SCALE:
            fields["scale_x"] = _round(_finite(transform.get("scale_x"), 1.0))
            fields["scale_y"] = _round(_finite(transform.get("scale_y"), 1.0))
        for bit, name in (
            (PROPERTY_HIDDEN, "hidden"),
            (PROPERTY_DELETED, "deleted"),
            (PROPERTY_DROP_THROUGH, "drop_through"),
            (PROPERTY_LEFT_LEDGE, "left_ledge"),
            (PROPERTY_RIGHT_LEDGE, "right_ledge"),
            (PROPERTY_TECHABLE, "techable"),
            (PROPERTY_IS_BASE, "is_base"),
        ):
            value = self._flag(record, bit)
            if value is not None:
                fields[name] = value
        if mask & PROPERTY_MATERIAL:
            code = int(record.get("material") or 0)
            fields["material_code"] = code
            fields["material"] = CARD_MATERIAL_NAMES.get(code)
        if mask & PROPERTY_TRACTION:
            code = int(record.get("traction_code") or 0)
            fields["traction_code"] = code
            fields["traction"] = self.card._traction_from_code(code)
        if mask & PROPERTY_LAYER:
            fields["layer"] = int(record.get("layer") or 0)
        if mask & PROPERTY_OWNER:
            fields["owner_component_id_hash"] = record.get("owner_component_id_hash")
        if mask & self.card.PROPERTY_MOTION:
            fields["motion"] = deepcopy(record["motion"])
        if "shape" in record:
            from component_shape import normalize_shape
            fields["shape"] = normalize_shape(record["shape"])
        kinds = self.collision_kind_fields.get(id(record))
        if kinds is not None:
            fields["collisionKinds"] = deepcopy(kinds)
        if record.get("prototype_component_id_hash"):
            fields["prototype_component_id_hash"] = record["prototype_component_id_hash"]
            fields["duplicate_ordinal"] = int(record.get("duplicate_ordinal") or 0)
        return fields

    # ------------------------------------------------------------------- apply

    def apply(self) -> None:
        # Resolve every source edge first so an invalid later record cannot
        # leave a partly applied stage or a misleading list of changes.
        self.collision_kind_fields = {
            id(record): self.card.collision_kinds_to_authoring(record, self.source_package)
            for record in self.records
        }
        for record in self.records:
            if self.collision_kind_fields[id(record)] is None or self._flag(record, PROPERTY_DELETED):
                continue
            component_hash = str(record.get("component_id_hash") or "")
            prototype = record.get("prototype_component_id_hash")
            if not prototype:
                if component_hash not in self.by_hash:
                    raise self.card.CardFormatError("The piece with saved surface types is missing from this stage")
                continue
            source = self.by_hash.get(str(prototype))
            definition = source.get("definition_id") if source else self.prototype_definitions.get(str(prototype))
            container = "components" if self.components is not None else "blocks"
            if (source is None or source["container"] != container) and not self._definition_block(definition):
                raise self.card.CardFormatError("The copied piece with saved surface types has no usable prototype")
        for record in self.records:
            kind = record.get("kind")
            if kind in ("spawn", "respawn"):
                self._apply_spawn(record, kind)
            elif kind == "blast_bounds":
                self._apply_bounds(record)
            elif record.get("prototype_component_id_hash"):
                self._apply_copy(record)
            else:
                self._apply_piece(record)
        if self.deleted:
            for container in (self.components, self.blocks):
                if container is not None:
                    container[:] = [item for item in container if id(item) not in self.deleted]
        self.changes.sort(key=lambda change: CHANGE_KIND_ORDER.get(change["kind"], 9))

    def unsupported_import_fields(self) -> set[str]:
        """Reject metadata only when rebuilding would change its meaning.

        Native dirty records always include OWNER and IS_BASE, even when only
        a route changed. Match the package's base classification and the native
        model's sole-surviving-base inference after copies/deletions are applied.
        Hidden bases count; dormant palette prototypes do not. Authoring has no
        explicit owner, base-role override, or layer field, so real changes to
        those values must still block Apply.
        """
        roles: dict[int, bool] = {}
        for entry in self.entries:
            if id(entry["item"]) in self.deleted:
                continue
            if entry["container"] == "components":
                block = self.sc._compile_component_instance(entry["item"], index=entry["index"])
            else:
                block = self.sc._compile_component_block(entry["item"], index=entry["index"])
            if block is not None and not block.get("_runtimeEditorPalette"):
                roles[id(entry["item"])] = self.sc.runtime_editor_component_category(block) == "bases"
        bases = [key for key, is_base in roles.items() if is_base]
        owner_hashes = {"00000000"}
        if len(bases) == 1:
            owner_hashes = {
                key for key, entry in {**self.by_hash, **self.record_entries}.items()
                if id(entry["item"]) == bases[0]
            }
            owner_hashes.update(
                self._hash(entry["component_id"]) for entry in self.entries
                if id(entry["item"]) == bases[0]
            )
        unsupported: set[str] = set()
        for record in self.records:
            if record.get("kind") in ("spawn", "respawn", "blast_bounds"):
                continue
            fields = self._record_fields(record)
            if fields.get("deleted"):
                continue  # The rebuilt document removes this piece entirely.
            entry = self.record_entries.get(str(record.get("component_id_hash") or ""))
            is_base = roles.get(id(entry["item"])) if entry is not None else None
            if "is_base" in fields and (is_base is None or fields["is_base"] != is_base):
                unsupported.add("base roles")
            if "owner_component_id_hash" in fields:
                owner = str(fields["owner_component_id_hash"] or "00000000")
                expected = {"00000000"} if is_base else owner_hashes
                if is_base is None or owner not in expected:
                    unsupported.add("piece ownership")
            if "layer" in fields and fields["layer"] != 0:
                unsupported.add("layers")
            if any(fields.get(key, 1) < 0 for key in ("scale_x", "scale_y")):
                unsupported.add("mirrored pieces")
        return unsupported

    def _scaled_dimensions(
        self,
        entry_reference: dict[str, Any] | None,
        base: dict[str, float],
        fields: dict[str, Any],
    ) -> tuple[float, float]:
        reference = entry_reference or {}
        scale_x = abs(_finite(fields.get("scale_x"), 1.0))
        scale_y = abs(_finite(fields.get("scale_y"), 1.0))
        reference_width = reference.get("width") or base["width"]
        reference_height = reference.get("height") or base["height"]
        return _round(reference_width * scale_x), _round(reference_height * scale_y)

    def _translate_motion(
        self, entry: dict[str, Any], item: dict[str, Any], dx: float, dy: float,
    ) -> None:
        """Keep the runtime route offset when a saved origin is moved.

        Relative waypoints follow the new origin already. Absolute points and
        linear endpoints need the same translation as the component; rotation
        and scale affect the piece, not the runtime motion path.
        """
        defaults = self._definition_block(entry.get("definition_id"))
        motion = item.get("motion", defaults.get("motion"))
        if not isinstance(motion, dict):
            return
        shifted = deepcopy(motion)
        changed = False
        points = shifted.get("points")
        waypoints = list(points) if isinstance(points, list) else []
        waypoints.append(shifted.get("end"))
        for point in waypoints:
            if not isinstance(point, dict):
                continue
            for key, delta in (("x", dx), ("y", dy)):
                if key in point and delta:
                    point[key] = _finite(point[key]) + delta
                    changed = True
        for key, delta in (("endX", dx), ("endY", dy), ("x2", dx), ("y2", dy)):
            if key in shifted and delta:
                shifted[key] = _finite(shifted[key]) + delta
                changed = True
        if changed:
            item["motion"] = shifted

    def _write_values(
        self,
        entry: dict[str, Any],
        item: dict[str, Any],
        fields: dict[str, Any],
        base: dict[str, float],
    ) -> list[str]:
        """Write changed record values into ``item``; return readable parts.

        Values equal to the saved stage are left untouched so applying the
        rehydrated stage produces a minimal document diff.
        """

        parts: list[str] = []
        components = entry["container"] == "components"

        def transform() -> dict[str, Any]:
            return _container_for(item, "transform", TRANSFORM_KEYS) if components else item

        def surface() -> dict[str, Any]:
            return _container_for(item, "surface", SURFACE_KEYS) if components else item

        if "x" in fields:
            dx = fields["x"] - base["x"]
            dy = fields["y"] - base["y"]
            if abs(dx) > 1e-4 or abs(dy) > 1e-4:
                target = transform()
                target["x"] = fields["x"]
                target["y"] = fields["y"]
                self._translate_motion(entry, item, dx, dy)
                if abs(dx) > 0.005 or abs(dy) > 0.005:
                    parts.append(f"Moved {_format_signed(dx)}, {_format_signed(dy)}")
        if "rotation" in fields:
            delta = (fields["rotation"] - base["rotation"] + 180.0) % 360.0 - 180.0
            if abs(delta) > 1e-4:
                transform()["rotation"] = fields["rotation"]
                if abs(delta) > 0.05:
                    parts.append(f"Rotated {_format_number(delta)}°")
        if "scale_x" in fields:
            width, height = self._scaled_dimensions(entry.get("scale_reference"), base, fields)
            if abs(width - base["width"]) > 1e-3 or abs(height - base["height"]) > 1e-3:
                target = transform()
                target["width"] = width
                target["height"] = height
                if abs(width - base["width"]) > 0.005 or abs(height - base["height"]) > 0.005:
                    parts.append(f"Resized {_format_number(width)} x {_format_number(height)}")
            if fields["scale_x"] < 0:
                transform()["mirrorX"] = True
                parts.append("Mirrored")
                self._warn(
                    "Mirrored pieces keep mirrorX, but the desktop compiler does not apply it yet"
                )
        if "motion" in fields:
            route = self.card.motion_to_authoring(fields["motion"],
                fields.get("x", base["x"]), fields.get("y", base["y"]))
            if "motion" not in item or item["motion"] != route:
                item["motion"] = route
                parts.append("Changed movement route")
        if "shape" in fields and item.get("shape") != fields["shape"]:
            if fields["shape"] is None:
                item.pop("shape", None)
            else:
                item["shape"] = deepcopy(fields["shape"])
            parts.append("Changed piece shape")
        if "collisionKinds" in fields and item.get("collisionKinds", []) != fields["collisionKinds"]:
            item["collisionKinds"] = deepcopy(fields["collisionKinds"])
            parts.append("Changed surface types" if fields["collisionKinds"] else "Restored automatic surface types")
        base_surface = self._base_surface(entry)
        if "hidden" in fields:
            if fields["hidden"]:
                item["hidden"] = True
                if not base_surface.get("hidden"):
                    parts.append("Hidden")
            elif base_surface.get("hidden"):
                item.pop("hidden", None)
                parts.append("Shown")
        if "drop_through" in fields and bool(base_surface.get("dropThrough")) != fields["drop_through"]:
            surface()["dropThrough"] = fields["drop_through"]
            parts.append(f"Drop-through {'on' if fields['drop_through'] else 'off'}")
        left = fields.get("left_ledge")
        right = fields.get("right_ledge")
        if left is not None or right is not None:
            previous = bool(base_surface.get("ledgeGrab"))
            left = previous if left is None else left
            right = previous if right is None else right
            if left != right:
                self._warn(
                    "In-game left/right ledges differ; the saved stage has one ledgeGrab, "
                    "so it is on when either ledge is on"
                )
                parts.append(
                    f"Left ledge {'on' if left else 'off'}, right ledge {'on' if right else 'off'}"
                )
            elif previous != left:
                parts.append(f"Ledges {'on' if left else 'off'}")
            if bool(left or right) != previous:
                surface()["ledgeGrab"] = bool(left or right)
        if "techable" in fields and bool(base_surface.get("techable", True)) != fields["techable"]:
            surface()["techable"] = fields["techable"]
            parts.append(f"Tech {'on' if fields['techable'] else 'off'}")
        if "material_code" in fields:
            name = fields.get("material")
            previous_material = str(base_surface.get("material") or "native")
            if name is None:
                self._warn(
                    f"Unknown in-game material code {fields['material_code']}; material left unchanged"
                )
            elif MATERIAL_ENGINE_CODES.get(previous_material) != fields["material_code"]:
                surface()["material"] = name
                parts.append(f"Material {MATERIAL_LABELS.get(name, name)}")
        if "traction_code" in fields:
            traction = fields.get("traction")
            previous_traction = base_surface.get("traction")
            same = (
                traction is None and previous_traction is None
            ) or (
                traction is not None
                and previous_traction is not None
                and abs(_finite(previous_traction, -1.0) - traction) <= 1e-6
            )
            if not same:
                if traction is None:
                    surface().pop("traction", None)
                else:
                    surface()["traction"] = traction
                    parts.append(f"Traction {traction:.2f}x")
        return parts

    def _warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)

    def _apply_piece(self, record: dict[str, Any]) -> None:
        component_hash = str(record.get("component_id_hash") or "")
        fields = self._record_fields(record)
        entry = self.by_hash.get(component_hash)
        if entry is None:
            self._warn(f"Card record for piece {component_hash} does not match any piece in this stage")
            self.changes.append({
                "kind": "piece",
                "component_id": None,
                "component_id_hash": component_hash,
                "component_name": None,
                "summary": f"Unknown piece {component_hash} (not applied)",
                "fields": fields,
            })
            return
        self.record_entries[component_hash] = entry
        change = {
            "kind": "piece",
            "component_id": entry["component_id"],
            "component_id_hash": component_hash,
            "component_name": self._entry_name(entry),
            "summary": "",
            "fields": fields,
        }
        if fields.get("deleted"):
            self.deleted.add(id(entry["item"]))
            change["summary"] = "Deleted"
            self.changes.append(change)
            return
        base = self._base_transform(entry)
        parts = self._write_values(entry, entry["item"], fields, base)
        if not parts:
            return
        change["summary"] = " · ".join(parts)
        self.changes.append(change)

    def _apply_copy(self, record: dict[str, Any]) -> None:
        prototype_hash = str(record.get("prototype_component_id_hash") or "")
        component_hash = str(record.get("component_id_hash") or "")
        fields = self._record_fields(record)
        ordinal = int(record.get("duplicate_ordinal") or 0)
        if fields.get("deleted"):
            return
        source_entry = self.by_hash.get(prototype_hash)
        definition_id = source_entry.get("definition_id") if source_entry else None
        if source_entry is None:
            definition_id = self.prototype_definitions.get(prototype_hash)
        if source_entry is None and definition_id is None:
            self._warn(f"Copy {component_hash} has an unknown prototype {prototype_hash}; not applied")
            self.changes.append({
                "kind": "copy",
                "component_id": None,
                "component_id_hash": component_hash,
                "component_name": None,
                "summary": "Copy of an unknown piece (not applied)",
                "fields": fields,
            })
            return
        source_id = source_entry["component_id"] if source_entry else str(definition_id)
        copy_id = f"copy_{ordinal}_{source_id}"
        source_name = self._entry_name(source_entry, fallback=None) or self._definition_name(definition_id)
        existing = next(
            (entry for entry in self.entries if entry["component_id"] == copy_id),
            None,
        )
        if existing is not None:
            self.record_entries[component_hash] = existing
            base = self._base_transform(existing)
            parts = self._write_values(existing, existing["item"], fields, base)
            self.changes.append({
                "kind": "copy",
                "component_id": copy_id,
                "component_id_hash": component_hash,
                "component_name": source_name,
                "summary": " · ".join(["Copy already in stage", *parts]),
                "fields": fields,
            })
            return
        container = "components" if self.components is not None else "blocks"
        if source_entry is not None and source_entry["container"] == container:
            # Copies start from the saved (pre-edit) source, as the runtime
            # clone starts from the packaged component plus its own record.
            item = deepcopy(source_entry["original"])
            item.pop("hidden", None)
            item.pop("slot", None)
            if container == "components":
                item["id"] = copy_id
                item.pop("instanceId", None)
            else:
                item["id"] = copy_id
                component = item.get("component")
                if isinstance(component, dict):
                    component["id"] = copy_id
            scale_reference = source_entry.get("scale_reference")
            base_entry = {**source_entry, "item": item}
        else:
            defaults = self._definition_block(definition_id)
            if not defaults:
                self._warn(f"Copy {component_hash} uses a raw block prototype that cannot be copied")
                return
            if container == "components":
                item = {
                    "id": copy_id,
                    "definitionId": definition_id,
                    "transform": {key: _finite(defaults.get(key), 1.0 if key in ("width", "height") else 0.0) for key in TRANSFORM_KEYS},
                    "surface": {},
                }
            else:
                item = {
                    "id": copy_id,
                    "type": definition_id,
                    **{key: _finite(defaults.get(key), 1.0 if key in ("width", "height") else 0.0) for key in TRANSFORM_KEYS},
                }
                for key in ("dropThrough", "ledgeGrab", "techable", "material", "traction"):
                    if key in defaults:
                        item[key] = deepcopy(defaults[key])
            definition = self._definition(definition_id)
            scale_reference = self._source_scale_reference(
                definition.get("visual") if isinstance(definition, dict) else None
            )
            base_entry = {
                "container": container,
                "index": -1,
                "item": item,
                "component_id": copy_id,
                "definition_id": definition_id,
                "scale_reference": scale_reference,
            }
        base = self._base_transform(base_entry)
        parts = self._write_values(base_entry, item, fields, base)
        if isinstance(item.get("surface"), dict) and not item["surface"]:
            item.pop("surface")
        if container == "components":
            target = self.components
        else:
            target = self.blocks
            self.stage["blocks"] = self.blocks
        target.append(item)
        new_entry = {**base_entry, "item": item, "component_id": copy_id, "index": len(target) - 1}
        self.entries.append(new_entry)
        self.record_entries[component_hash] = new_entry
        location = ""
        if "x" in fields:
            location = f" at {_format_number(fields['x'])}, {_format_number(fields['y'])}"
        extra = [part for part in parts if not part.startswith("Moved")]
        self.changes.append({
            "kind": "copy",
            "component_id": copy_id,
            "component_id_hash": component_hash,
            "component_name": source_name,
            "summary": " · ".join([f"Copy of {source_name or source_id}{location}", *extra]),
            "fields": fields,
        })

    def _definition_name(self, definition_id: str | None) -> str | None:
        definition = self._definition(definition_id)
        if isinstance(definition, dict) and definition.get("name"):
            return str(definition["name"])
        return definition_id

    def _apply_bounds(self, record: dict[str, Any]) -> None:
        bounds = record.get("blast_bounds") or {}
        values = {key: _round(_finite(bounds.get(key))) for key in ("left", "right", "top", "bottom")}
        key = self.keys["blast"]
        previous = self.stage.get(key) if isinstance(self.stage.get(key), dict) else {}
        self.stage[key] = {**previous, **values}
        self.changes.append({
            "kind": "bounds",
            "component_id": None,
            "component_id_hash": None,
            "component_name": "Blast zone",
            "summary": (
                f"Blast zone L {_format_number(values['left'])} R {_format_number(values['right'])} "
                f"T {_format_number(values['top'])} B {_format_number(values['bottom'])}"
            ),
            "fields": values,
        })

    def _apply_spawn(self, record: dict[str, Any], kind: str) -> None:
        index = int(record.get("spawn_index") or 0)
        point = record.get("spawn_point") or {}
        x = _round(_finite(point.get("x")))
        y = _round(_finite(point.get("y")))
        key = self.keys[kind]
        points = self.stage.get(key)
        if not isinstance(points, list):
            points = []
        defaults = self.normalized_points.get(kind) or []
        while len(points) <= index:
            fallback = defaults[len(points)] if len(points) < len(defaults) else {"x": x, "y": y}
            entry = {"x": _finite(fallback.get("x")), "y": _finite(fallback.get("y"))}
            if key == "spawnPoints":
                entry["player"] = len(points) + 1
            points.append(entry)
        current = points[index]
        if isinstance(current, dict):
            current["x"] = x
            current["y"] = y
        elif isinstance(current, (list, tuple)) and len(current) >= 2:
            points[index] = [x, y, *current[2:]]
        else:
            points[index] = {"x": x, "y": y}
        self.stage[key] = points
        label = f"P{index + 1}" if kind == "spawn" else f"R{index + 1}"
        noun = "spawn" if kind == "spawn" else "respawn"
        self.changes.append({
            "kind": kind,
            "component_id": None,
            "component_id_hash": None,
            "component_name": label,
            "summary": f"{label} {noun} moved to {_format_number(x)}, {_format_number(y)}",
            "fields": {"index": index, "x": x, "y": y},
        })


# ------------------------------------------------------------------------ jobs


class _ThreadTee:
    """Text stream wrapper that echoes everything and captures one thread."""

    def __init__(self, original: Any, capture: Callable[[str], None], owner: "_JobOutputCapture") -> None:
        self._original = original
        self._capture = capture
        self._owner = owner

    def write(self, text: Any) -> Any:
        owner = self._owner
        if owner.active and threading.get_ident() == owner.thread_id and isinstance(text, str):
            try:
                self._capture(text)
            except Exception:  # pragma: no cover - capture must never break output
                pass
        return self._original.write(text)

    def flush(self) -> Any:
        return self._original.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._original, name)


class _JobOutputCapture:
    """Capture the worker thread's stdout/stderr and captured subprocess output."""

    def __init__(self, append_line: Callable[[str], None]) -> None:
        self.append_line = append_line
        self.thread_id = threading.get_ident()
        self.active = False
        self._buffers = {"stdout": "", "stderr": ""}
        self._streams: dict[str, tuple[Any, _ThreadTee]] = {}
        self._original_run: Callable[..., Any] | None = None
        self._run_wrapper: Callable[..., Any] | None = None

    def install(self) -> None:
        self.active = True
        for name in ("stdout", "stderr"):
            original = getattr(sys, name)
            tee = _ThreadTee(original, lambda text, stream=name: self._feed(stream, text), self)
            self._streams[name] = (original, tee)
            setattr(sys, name, tee)
        original_run = subprocess.run
        capture = self

        def run(*args: Any, **kwargs: Any) -> Any:
            if not capture.active or threading.get_ident() != capture.thread_id:
                return original_run(*args, **kwargs)
            try:
                completed = original_run(*args, **kwargs)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                capture._subprocess_output(args, kwargs, error.stdout, error.stderr)
                raise
            capture._subprocess_output(
                args,
                kwargs,
                getattr(completed, "stdout", None),
                getattr(completed, "stderr", None),
            )
            return completed

        self._original_run = original_run
        self._run_wrapper = run
        subprocess.run = run

    def uninstall(self) -> None:
        self.active = False
        for name, (original, tee) in self._streams.items():
            if getattr(sys, name) is tee:
                setattr(sys, name, original)
        if self._run_wrapper is not None and subprocess.run is self._run_wrapper:
            subprocess.run = self._original_run  # type: ignore[assignment]
        for name, rest in self._buffers.items():
            if rest.strip():
                self.append_line(rest)
            self._buffers[name] = ""

    def _feed(self, stream: str, text: str) -> None:
        buffer = self._buffers[stream] + text.replace("\r\n", "\n").replace("\r", "\n")
        *lines, rest = buffer.split("\n")
        self._buffers[stream] = rest
        for line in lines:
            self.append_line(line)

    def _subprocess_output(self, args: tuple[Any, ...], kwargs: dict[str, Any], stdout: Any, stderr: Any) -> None:
        if stdout is None and stderr is None:
            return
        command = args[0] if args else kwargs.get("args")
        if isinstance(command, (list, tuple)):
            rendered = shlex.join(str(part) for part in command)
        else:
            rendered = str(command)
        if len(rendered) > 300:
            rendered = rendered[:297] + "..."
        lines: list[str] = []
        for stream in (stdout, stderr):
            if isinstance(stream, bytes):
                stream = stream.decode("utf-8", errors="replace")
            if isinstance(stream, str):
                lines.extend(line for line in stream.splitlines() if line.strip())
        self.append_line(f"$ {rendered}")
        if len(lines) > MAX_SUBPROCESS_LINES:
            omitted = len(lines) - MAX_SUBPROCESS_LINES
            lines = [f"... {omitted} earlier lines omitted", *lines[-MAX_SUBPROCESS_LINES:]]
        for line in lines:
            self.append_line(f"  {line}")


class _Job:
    def __init__(self, *, job_id: str, kind: str, payload: dict[str, Any], reveal: bool) -> None:
        self.id = job_id
        self.kind = kind
        self.payload = payload
        self.reveal = reveal
        self.stages = [str(stage) for stage in payload.get("stages") or []]
        self.launch_stage_slug = str(payload.get("launch_stage_slug") or "") or None
        self.status = "queued"
        self.phase = "queued"
        self.lines: list[str] = []
        self.truncated = False
        self.created_at = _now_iso()
        self.started_at: str | None = None
        self.finished_at: str | None = None
        self.started_monotonic: float | None = None
        self.finished_monotonic: float | None = None
        self.result: dict[str, Any] | None = None
        self.error: str | None = None
        self.errors: list[Any] | None = None


class JobRunner:
    """Queue meta-stage builds and run them one at a time on a daemon thread."""

    def __init__(self, api: "WebApi") -> None:
        self.api = api
        self._lock = threading.RLock()
        self._jobs: "OrderedDict[str, _Job]" = OrderedDict()
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._worker: threading.Thread | None = None

    # ------------------------------------------------------------------ state

    def submit(self, kind: str, payload: dict[str, Any], *, reveal: bool) -> _Job:
        job = _Job(job_id=uuid.uuid4().hex[:12], kind=kind, payload=payload, reveal=reveal)
        count = len(job.stages)
        self._append(job, f"Queued {kind} of {count} stage{'' if count == 1 else 's'}")
        with self._lock:
            self._jobs[job.id] = job
            self._prune_locked()
            # Enqueue under the same lock used by idle retirement. Otherwise a
            # submitter can observe a live worker just as it decides to exit.
            self._queue.put(job.id)
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._work,
                    name="stage-builder-web-jobs",
                    daemon=True,
                )
                self._worker.start()
        return job

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Block until every queued job finished (used by tests and shutdown)."""

        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._lock:
                busy = any(job.status in ("queued", "running") for job in self._jobs.values())
            if not busy:
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def _prune_locked(self) -> None:
        while len(self._jobs) > MAX_JOBS:
            removable = next(
                (job_id for job_id, job in self._jobs.items() if job.status in ("done", "failed")),
                None,
            )
            if removable is None:
                return
            del self._jobs[removable]

    def _append(self, job: _Job, line: Any) -> None:
        text = str(line).rstrip()
        if not text.strip():
            return
        with self._lock:
            if len(job.lines) >= MAX_JOB_LINES:
                if not job.truncated:
                    job.lines.append("[log truncated]")
                    job.truncated = True
                return
            job.lines.append(text[:MAX_LINE_LENGTH])

    def _progress(self, job: _Job, phase: str, message: str = "") -> None:
        with self._lock:
            if phase:
                job.phase = str(phase)
            if message:
                self._append(job, message)

    def snapshot(
        self,
        job_id: str,
        since: int = 0,
        *,
        include_lines: bool = True,
        include_result: bool = True,
    ) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            return self._snapshot_locked(job, since, include_lines, include_result)

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                self._snapshot_locked(job, 0, False, False)
                for job in reversed(list(self._jobs.values()))
            ]

    def _snapshot_locked(
        self,
        job: _Job,
        since: int,
        include_lines: bool,
        include_result: bool,
    ) -> dict[str, Any]:
        if job.started_monotonic is None:
            elapsed = 0.0
        elif job.finished_monotonic is not None:
            elapsed = job.finished_monotonic - job.started_monotonic
        else:
            elapsed = time.monotonic() - job.started_monotonic
        payload: dict[str, Any] = {
            "id": job.id,
            "kind": job.kind,
            "status": job.status,
            "phase": job.phase,
            "stages": list(job.stages),
            "launch_stage_slug": job.launch_stage_slug,
            "reveal": job.reveal,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "elapsed_seconds": round(elapsed, 3),
            "line_count": len(job.lines),
            "error": job.error,
            "errors": job.errors,
        }
        if include_lines:
            start = min(max(0, since), len(job.lines))
            payload["lines"] = job.lines[start:]
            payload["next"] = len(job.lines)
        if include_result:
            payload["result"] = job.result
        return payload

    # ----------------------------------------------------------------- worker

    def _work(self) -> None:
        while True:
            try:
                job_id = self._queue.get(timeout=JOB_WORKER_IDLE_SECONDS)
            except queue.Empty:
                with self._lock:
                    if not self._queue.empty():
                        continue  # A submitter won the timeout/retirement race.
                    self._worker = None
                    return
            try:
                with self._lock:
                    job = self._jobs.get(job_id)
                if job is not None:
                    self._run(job)
            except Exception:  # pragma: no cover - keep the worker alive
                traceback.print_exc()
            finally:
                self._queue.task_done()

    def _run(self, job: _Job) -> None:
        server = self.api.server
        with self._lock:
            job.status = "running"
            job.phase = "starting"
            job.started_at = _now_iso()
            job.started_monotonic = time.monotonic()
        capture = _JobOutputCapture(lambda line: self._append(job, line))
        progress_state = getattr(server, "BUILD_PROGRESS", None)
        validation_error = getattr(server, "StageAuthoringValidationError", ())
        status = "failed"
        result: dict[str, Any] | None = None
        error_text: str | None = None
        error_items: list[Any] | None = None
        try:
            capture.install()
            if progress_state is not None:
                progress_state.sink = lambda phase, message="": self._progress(job, phase, message)
            count = len(job.stages)
            self._append(job, f"Started {job.kind} of {count} stage{'' if count == 1 else 's'}")
            if job.kind != "test-stage":
                self._note_capacity(job)
            result = self._execute(job)
            status = "done"
        except validation_error as error:  # type: ignore[misc]
            error_text = str(error)
            error_items = list(getattr(error, "errors", []) or [])
            self._append(job, f"Validation failed: {error_text}")
            for item in error_items:
                if isinstance(item, dict):
                    self._append(job, f"  {item.get('path') or '/'}: {item.get('message') or item}")
        except LaunchBlockedError as error:
            error_text = str(error)
            print(f"Launch blocked: {error_text}", file=sys.stderr)
        except (Exception, SystemExit) as error:
            error_text = str(error) or error.__class__.__name__
            traceback.print_exc()
        finally:
            if progress_state is not None:
                progress_state.sink = None
            capture.uninstall()
            with self._lock:
                finished = time.monotonic()
                elapsed = finished - (job.started_monotonic or finished)
                if status == "done":
                    self._append(job, f"Finished in {elapsed:.1f}s")
                    job.phase = "done"
                    job.error = None
                else:
                    job.error = error_text or "interrupted"
                    self._append(job, f"Failed after {elapsed:.1f}s: {job.error}")
                job.result = result
                job.errors = error_items
                job.finished_at = _now_iso()
                job.finished_monotonic = finished
                job.status = status

    def _note_capacity(self, job: _Job) -> None:
        server = self.api.server
        try:
            selected = server.selected_meta_stage_json_list(job.payload)
            options = server.package_build_options(job.payload)
            capacity = server.package_custom_stage_capacity(
                include_original_tournament_stages=options["include_original_tournament_stages"],
                external_stage_count=len(options["external_stage_ids"]),
            )
        except Exception:
            return
        self._progress(
            job,
            "capacity",
            f"{len(selected)} selected stage{'' if len(selected) == 1 else 's'}; "
            f"{capacity} custom stage-select slots available",
        )

    def _execute(self, job: _Job) -> dict[str, Any]:
        from tools import build_artifact_cache
        with build_artifact_cache.session() as cache:
            with cache.measure("total"):
                result = self._build_or_launch(job)
            report = cache.report()
            result.update(report)
            reused = sum(counts.get("hits", 0) for counts in report["cache"].values())
            if reused:
                self._progress(job, "cache", f"Reused {reused} unchanged build artifacts")
        iso_file = result.get("output_iso_file")
        if isinstance(iso_file, dict) and iso_file.get("sha1"):
            result.setdefault("iso_sha1", iso_file["sha1"])
        return result

    def _build_or_launch(self, job: _Job) -> dict[str, Any]:
        server = self.api.server
        if job.kind == "test-stage" and os.environ.get("MELEE_STAGE_BUILDER_RECIPE"):
            import native_library
            from tools.ensure_meta_bundle_capacity import source_pack_build_lock
            self._progress(job, "preparing_stage_test")
            with source_pack_build_lock():
                return self.api.playtest.start(server, job.payload, native_library.profile_directory())
        if job.kind == "build-curated" or (job.kind in {"build", "build-native"} and os.environ.get("MELEE_STAGE_BUILDER_RECIPE")):
            import native_library
            from tools.ensure_meta_bundle_capacity import source_pack_build_lock
            with source_pack_build_lock():
                profile = native_library.profile_directory()
                self.api.playtest.require_published(server, profile, job.stages)
                return native_library.build_player_pack(server, job.payload, profile,
                                                        activate=job.kind != "build", curated_preset=job.kind == "build-curated")
        if job.kind == "build-native":
            import native_library
            from tools.ensure_meta_bundle_capacity import source_pack_build_lock
            with source_pack_build_lock():
                built = server.run_meta_stage_build(job.payload, reveal=False)
                return native_library.publish_build(server, built, native_library.profile_directory())
        if job.kind == "build":
            return dict(server.run_meta_stage_build(job.payload, reveal=job.reveal))
        if job.kind == "test-stage":
            result = dict(server.run_meta_stage_test(job.payload))
        else:
            result = dict(server.run_meta_stage_build_and_launch(job.payload))
        iso_path = Path(str(result.get("iso_path") or server.META_STAGE_RUNTIME_ISO))
        result.setdefault("iso_path", str(iso_path))
        if "output_iso_file" not in result:
            try:
                manifest = json.loads(Path(str(result.get("runtime_manifest_path") or server.META_STAGE_RUNTIME_MANIFEST)).read_text())
            except (OSError, ValueError):
                manifest = {}
            if isinstance(manifest, dict) and isinstance(manifest.get("output_iso_file"), dict):
                result["output_iso_file"] = manifest["output_iso_file"]
        if job.reveal:
            self._progress(job, "reveal", "Revealing the ISO in Finder")
            finder = server.reveal_file_in_finder(iso_path)
            result["finder_revealed"] = bool(finder.get("revealed"))
            result["finder_error"] = finder.get("error")
        return result


# ----------------------------------------------------------------------- API


_SAFE_CACHE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}")
_GEOMETRY_ROUTE = re.compile(r"^/api/components/(?P<id>[^/]+)/geometry$")
RUNTIME_EDITOR_PREFIX = "/api/runtime-editor/stages/"
EDITS_SUFFIX = "/edits"


@lru_cache(maxsize=2)
def _original_selector_art(archive: Path, stamp: tuple[int, int]) -> dict[str, str]:
    from tools.build_stage_iso import original_tournament_sss_images

    portraits = {}
    for name, image in original_tournament_sss_images(archive).items():
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        portraits[name] = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    return portraits


class WebApi:
    """Routes for the web Stage Builder, bound to one server module object."""

    def __init__(self, server: ModuleType) -> None:
        self.server = server
        self.root = Path(server.ROOT)
        self.web_dir = Path(server.SERVER_DIR) / "web"
        self.geometry_cache_dir = self.root / ".runtime" / "cache" / "geometry"
        from native_playtest import NativePlaytest
        self.playtest = NativePlaytest(self)
        self.jobs = JobRunner(self)
        self._geometry_lock = threading.Lock()
        self.installed_catalog_file = None
        self._installed_catalog = None
        self._installed_catalog_lock = threading.Lock()

    # ------------------------------------------------------------- modules

    def _stage_components(self) -> ModuleType:
        module = sys.modules.get("stage_components")
        if module is not None:
            return module
        return importlib.import_module("stage_components")

    def _card_tool(self) -> ModuleType:
        module = getattr(self.server, "ingame_edit_card", None)
        if isinstance(module, ModuleType):
            return module
        return _load_repo_module("tools.ingame_edit_card", self.root / "tools" / "ingame_edit_card.py")

    # ------------------------------------------------------------- dispatch

    def dispatch(self, handler: Any, method: str, path: str) -> bool:
        """Handle a web API path; return ``False`` to let ``server.py`` route it."""

        route = self._route(method, path)
        if route is None:
            return False
        try:
            route(handler)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except HttpError as error:
            self._send_json(
                handler,
                error.status,
                {"success": False, "error": error.message, **error.extra},
            )
        except Exception as error:
            traceback.print_exc()
            self._send_json(
                handler,
                500,
                {"success": False, "error": str(error) or error.__class__.__name__},
            )
        return True

    def _route(self, method: str, path: str) -> Callable[[Any], None] | None:
        if method == "GET":
            if path in ("/v2", "/v2/", "/editor-v2", "/editor-v2/",
                        "/editor-v2/index.html", "/editor", "/editor/",
                        "/editor/index.html"):
                return self._redirect_root
            if path == "/web":
                return self._redirect_web
            if path == "/web/" or path.startswith("/web/"):
                return lambda handler: self._serve_web(handler, path)
            download = re.fullmatch(r"/api/web/console-iso/([0-9a-f]{64})", path)
            if download and os.environ.get("MELEE_STAGE_BUILDER_RECIPE"):
                return lambda handler: self._console_iso(handler, download.group(1))
            art = re.fullmatch(r"/api/web/stage-art/([a-zA-Z0-9_-]+)", path)
            if art:
                return lambda handler: self._stage_art(handler, art.group(1))
            photo = re.fullmatch(r"/api/web/stage-photo/(authored|template|saved)/([\w./-]+)", unquote(path))
            if photo and (os.environ.get("MELEE_STAGE_BUILDER_RECIPE") or os.environ.get("MELEE_STAGE_PHOTO_DEFAULTS")):
                return lambda handler: self._stage_photo(handler, photo[1], photo[2])
            if path == "/api/web/bootstrap":
                return self._get_bootstrap
            if path.startswith("/api/web/templates/"):
                template_id = unquote(path[len("/api/web/templates/") :])
                return lambda handler: self._get_template(handler, template_id)
            match = _GEOMETRY_ROUTE.match(path)
            if match:
                definition_id = unquote(match.group("id"))
                return lambda handler: self._get_geometry(handler, definition_id)
            if path == "/api/native-library":
                return self._native_saved
            if path == "/api/jobs":
                return self._list_jobs
            if path.startswith("/api/jobs/"):
                job_id = unquote(path[len("/api/jobs/") :])
                return lambda handler: self._get_job(handler, job_id)
            if path.startswith(RUNTIME_EDITOR_PREFIX) and path.endswith(EDITS_SUFFIX):
                slug = unquote(path[len(RUNTIME_EDITOR_PREFIX) : -len(EDITS_SUFFIX)])
                if not self._is_edits_route(slug):
                    return None
                return lambda handler: self._get_edits(handler, slug)
            return None
        if method == "POST":
            return {
                "/api/web/validate": self._post_validate,
                "/api/native-library/document": self._native_document,
                "/api/jobs": self._post_job,
                "/api/web/reveal": self._post_reveal,
                "/api/web/melee-unlocked": self._post_melee_unlocked,
                "/api/web/melee-unlocked/open": self._open_melee_unlocked,
                "/api/web/melee-unlocked/support": self._support_melee_unlocked,
                "/api/web/melee-unlocked/folder": self._show_melee_unlocked_folder,
                "/api/web/playtest/stop": self._stop_playtest,
                "/api/stages/duplicate": self._post_duplicate,
                "/api/stages/move": self._post_move,
            }.get(path)
        return None

    def _is_edits_route(self, slug: str) -> bool:
        """Keep ``GET /api/runtime-editor/stages/<slug>`` for stages named ``edits``."""

        server = self.server
        if not slug.strip():
            return False
        if server.is_stage_library_file(server.stage_json_path_from_slug(slug)):
            return True
        return not server.is_stage_library_file(
            server.stage_json_path_from_slug(f"{slug}{EDITS_SUFFIX}")
        )

    # ------------------------------------------------------------- responses

    def _send_json(self, handler: Any, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, separators=(",", ":"), default=str).encode("utf-8")
        headers = getattr(handler, "headers", None)
        accept = str(headers.get("Accept-Encoding", "") if headers is not None else "")
        encoded = data
        if len(data) >= GZIP_MIN_BYTES and "gzip" in accept.lower():
            encoded = gzip.compress(data, compresslevel=6)
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(encoded)))
        handler.send_header("Cache-Control", "no-store")
        if encoded is not data:
            handler.send_header("Content-Encoding", "gzip")
            handler.send_header("Vary", "Accept-Encoding")
        handler.send_cors_headers()
        handler.end_headers()
        handler.wfile.write(encoded)

    def _read_json_object(self, handler: Any) -> dict[str, Any]:
        try:
            payload = handler.read_json_body()
        except self.server.RequestBodyError as error:
            raise HttpError(400, str(error)) from error
        if payload is None:
            raise HttpError(400, "No JSON body")
        if not isinstance(payload, dict):
            raise HttpError(400, "Request body must be a JSON object")
        return payload

    def _redirect_web(self, handler: Any) -> None:
        handler.send_response(302)
        handler.send_header("Location", "/web/")
        handler.send_header("Content-Length", "0")
        handler.send_header("Cache-Control", "no-store")
        handler.send_cors_headers()
        handler.end_headers()

    def _redirect_root(self, handler: Any) -> None:
        handler.send_response(302)
        handler.send_header("Location", "/")
        handler.send_header("Content-Length", "0")
        handler.send_header("Cache-Control", "no-store")
        handler.send_cors_headers()
        handler.end_headers()

    def _serve_web(self, handler: Any, path: str) -> None:
        web_dir = Path(self.web_dir)
        if path in ("/web/", "/web/index.html"):
            target = web_dir / "index.html"
        else:
            relative = unquote(path[len("/web/") :])
            if "\x00" in relative:
                raise HttpError(400, "Invalid path")
            target = web_dir / relative
        handler.serve_static_file(target, web_dir)

    # ------------------------------------------------------------- bootstrap

    def _native_saved(self, handler: Any) -> None:
        import native_library
        self._send_json(handler, 200, native_library.list_saved(native_library.profile_directory()))

    def _native_document(self, handler: Any) -> None:
        import native_library
        body = self._read_json_object(handler)
        try:
            stage = native_library.saved_document(self, native_library.profile_directory(),
                body.get("store"), body.get("id"), body.get("revision"), include_icon=True)
        except (ValueError, FileNotFoundError) as exc:
            raise HttpError(409, str(exc)) from exc
        self._send_json(handler, 200, stage)

    def _melee_unlocked(self, handler: Any, action: Callable[..., dict[str, Any]]) -> None:
        """Answer with what ``action(profile, body)`` returns. ``choose`` asks the player where the game is first."""
        import native_library
        import unlocked_library
        import unlocked_patch
        body = self._read_json_object(handler)
        profile = native_library.profile_directory()
        try:
            if body.get("choose") and not unlocked_library.choose(profile):
                result = {"cancelled": True}
            else:
                result = action(profile, body)
        except unlocked_library.NotFound as exc:
            raise HttpError(409, str(exc), error_code="melee_unlocked_not_found") from exc
        except unlocked_patch.PatchNeeded as exc:
            raise HttpError(409, str(exc), error_code="melee_unlocked_needs_patch") from exc
        except unlocked_patch.GameOpen as exc:
            raise HttpError(409, str(exc), error_code="melee_unlocked_is_open") from exc
        except (ValueError, RuntimeError, OSError) as exc:
            raise HttpError(409, str(exc)) from exc
        self._send_json(handler, 200, {"success": True, **result})

    def _post_melee_unlocked(self, handler: Any) -> None:
        """``{stage: slug, choose: bool, patch: bool}``: put the stage in Melee Unlocked's custom stage folder."""
        import unlocked_library

        def send(profile: Path, body: dict[str, Any]) -> dict[str, Any]:
            if not isinstance(body.get("stage"), str):
                raise HttpError(400, "stage must be a stage slug")
            return unlocked_library.send(self.server, profile, body["stage"], bool(body.get("patch")))
        self._melee_unlocked(handler, send)

    def _open_melee_unlocked(self, handler: Any) -> None:
        """``{choose: bool}``: start the Mac app with stage support."""
        import unlocked_library
        self._melee_unlocked(handler, lambda profile, _: {
            "supported": unlocked_library.open_game(profile)})

    def _support_melee_unlocked(self, handler: Any) -> None:
        """``{on: bool, choose: bool}``: turn stage support on or off on Windows, or only tell how it is."""
        import unlocked_library
        self._melee_unlocked(handler, lambda profile, body: unlocked_library.switch(profile, body["on"])
                             if isinstance(body.get("on"), bool) else unlocked_library.support(profile))

    def _show_melee_unlocked_folder(self, handler: Any) -> None:
        import unlocked_library
        self._melee_unlocked(handler, lambda profile, _: unlocked_library.show_folder(profile) or {})

    def _stop_playtest(self, handler: Any) -> None:
        self._read_json_object(handler)
        self.playtest.stop()
        self._send_json(handler, 200, {"success": True})

    def _console_iso(self, handler: Any, pack_id: str) -> None:
        import native_library
        packs = native_library.profile_directory() / "packs"
        pack = packs / pack_id
        receipt, disc = pack / "pack.json", pack / "game.iso"
        if (any(path.is_symlink() for path in (packs, pack, receipt, disc)) or
                not receipt.is_file() or not disc.is_file()):
            raise HttpError(404, "Console ISO unavailable.")
        data = receipt.read_bytes()
        if hashlib.sha256(data).hexdigest() != pack_id or "game.iso" not in json.loads(data)["files"]:
            raise HttpError(404, "Console ISO unavailable.")
        with disc.open("rb") as stream:
            handler.send_response(200)
            handler.send_header("Content-Type", "application/octet-stream")
            handler.send_header("Content-Disposition", 'attachment; filename="Melee Stage Builder.iso"')
            handler.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size))
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            shutil.copyfileobj(stream, handler.wfile, 1024 * 1024)

    def _player_setup(self):
        if not os.environ.get("MELEE_STAGE_BUILDER_RECIPE"):
            return None
        import native_library
        profile = native_library.profile_directory()
        return {**native_library.curated_state(profile),
                "has_ingame_saves": any((profile / name).is_file() for name in native_library.STORES.values())}

    def _stage_art(self, handler: Any, stage_id: str) -> None:
        stage = self.server.external_stage_catalog.external_stage_catalog()["by_id"].get(stage_id)
        if not stage or not stage.get("thumbnail_path"):
            raise HttpError(404, "Stage artwork is unavailable")
        # Only catalog-resolved images have a route. The client supplies a stage ID.
        thumbnail = Path(stage["thumbnail_path"])
        handler.serve_static_file(thumbnail, thumbnail.parent)

    def _stage_photo(self, handler, kind, key):
        import native_library
        import native_stage_photos as photos
        profile = native_library.profile_directory()
        try:
            if kind == "saved":
                stem, _, kind = key.rpartition(".")
                if kind not in ("user", "auto"):
                    raise ValueError("Unknown photo.")
                image = photos.cached_photo(profile, stem, allow_user=kind == "user")
            elif kind == "template":
                image = photos.photo_for_stage(self.server, profile, template=key)
            else:
                image = photos.photo_for_stage(self.server, profile, slug=key)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            handler.log_message("Stage photo for %s failed: %s", key, exc)
            raise HttpError(404, "Stage photo unavailable.") from exc
        if image is None:
            raise HttpError(404, "Stage photo unavailable.")
        handler.serve_static_file(image, image.parent)

    def _selector_art(self) -> dict:
        archive = self.server.RAW_DIR / "MnSlMap.usd"
        originals = {}
        try:
            stat = archive.stat()
            originals = _original_selector_art(archive, (stat.st_mtime_ns, stat.st_size))
        except (RuntimeError, OSError):
            # Source-only and partially initialized libraries still display names.
            pass
        installed = self.server.external_stage_catalog.external_stage_catalog()["stages"]
        return {
            "originals": originals,
            "imports": {item["id"]: f"/api/web/stage-art/{item['id']}"
                        for item in installed if item.get("thumbnail_path") and not item.get("skin_of")},
        }

    def _get_bootstrap(self, handler: Any) -> None:
        self._send_json(handler, 200, self.bootstrap_payload())

    def installed_catalog(self):
        """Cache only the fixed catalog for this installed app and asset revision."""
        def build():
            return {"capabilities": self.server.authoring_capabilities_payload(),
                    "selector_art": self._selector_art(), "definitions": self.definitions_catalog()}
        path = self.installed_catalog_file
        if path is None:
            return build()
        with self._installed_catalog_lock:
            if self._installed_catalog is None:
                try:
                    cached = json.loads(path.read_bytes())
                    if not all(isinstance(cached[key], dict) for key in
                               ("capabilities", "selector_art", "definitions")):
                        raise ValueError("Incomplete library catalog")
                except (OSError, ValueError, KeyError, TypeError):
                    cached = build()
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w",
                                                     encoding="utf-8") as stream:
                        json.dump(cached, stream, separators=(",", ":"))
                    try:
                        os.replace(stream.name, path)
                    finally:
                        Path(stream.name).unlink(missing_ok=True)
                self._installed_catalog = cached
            return self._installed_catalog

    def bootstrap_payload(self) -> dict[str, Any]:
        import unlocked_patch
        server = self.server
        fixed = self.installed_catalog()
        editor_result = None
        if self.playtest.owner is not None:
            import native_library
            editor_result = self.playtest.collect_edits(self, native_library.profile_directory())
        stages = server.list_stage_library()
        stages_by_slug = {str(stage.get("slug") or ""): stage for stage in stages}
        templates = [
            self._template_entry(template, stages_by_slug)
            for template in server.editable_stage_templates(stages)
        ]
        canonical_imports = set(server.canonical_imported_stage_slugs().values())
        available_imports = {template["stage_slug"] for template in templates
                             if template.get("kind") == "imported"}
        # Keep reference/user documents readable, while unavailable canonical
        # imports cannot bypass the template gate through Existing Stages.
        stages = [{**stage, "creation_available": (
            stage.get("slug") not in canonical_imports
            or stage.get("slug") in available_imports
        )} for stage in stages]
        definitions = fixed["definitions"]
        capabilities = fixed["capabilities"]
        accepted_ids = {stage["id"] for stage in capabilities["external_stages"]["stages"]}
        accepted_ids.update(stage["id"] for stage in capabilities["package"]["stage_skins"])
        return {
            "success": True,
            "api_version": API_VERSION,
            "player_setup": self._player_setup(),
            "editor_result": editor_result,
            "selector_art": fixed["selector_art"],
            "capabilities": fixed["capabilities"],
            "stages": stages,
            "packs": server.list_stage_packs(stages, known_external_ids=accepted_ids),
            "stage_tree": server.build_stage_tree(stages),
            "templates": templates,
            "definitions": definitions,
            "sources": self._sources(definitions, templates),
            "music": server.music_catalog.public_music_catalog(),
            "melee_unlocked": unlocked_patch.offered(),
        }

    def _all_definitions(self) -> dict[str, dict[str, Any]]:
        definitions = dict(self.server.component_definitions())
        if "primitive_solid" not in definitions:
            solid = self._stage_components().component_definition("primitive_solid")
            if isinstance(solid, dict):
                definitions = {"primitive_solid": solid, **definitions}
        return definitions

    def _inventory_path(self, visual: dict[str, Any]) -> Path | None:
        name = _inventory_name(visual)
        if name is None:
            return None
        path = Path(self.server.COMPONENT_ASSETS_DIR) / name
        return path if path.is_file() else None

    def definitions_catalog(self) -> dict[str, dict[str, Any]]:
        labels = common_definition_labels(self.root)
        # Retain every definition for existing documents and geometry lookup.
        # New placements use the same explicit visual-review gate as the game.
        reviewed_path = self.root / "stage-editor/components/library-reviewed.json"
        try:
            reviewed = json.loads(reviewed_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            reviewed = {}
        from tools.generate_reviewed_component_library import approved_rows
        try:
            offered = {piece["prototype_id"]: piece for piece in approved_rows(reviewed)}
        except (KeyError, TypeError, ValueError):
            offered = {}
        available = {
            entry["definition_id"]
            for entry in self._stage_components().runtime_editor_palette_catalog(
                include_native_bases=True
            )["entries"]
            if entry["available"]
        }
        inventories: dict[str, bool] = {}
        catalog: dict[str, dict[str, Any]] = {}
        for definition_id, definition in self._all_definitions().items():
            visual = definition.get("visual") if isinstance(definition.get("visual"), dict) else {}
            name = _inventory_name(visual)
            has_mesh = False
            if name is not None and _visual_selectors(visual):
                if name not in inventories:
                    inventories[name] = (Path(self.server.COMPONENT_ASSETS_DIR) / name).is_file()
                has_mesh = inventories[name]
            catalog[definition_id] = lean_definition(
                definition_id,
                definition,
                common_labels=labels,
                has_mesh=has_mesh,
            )
            entry = catalog[definition_id]
            motion_type = {
                "yoshis_story_randall": "path",
                "beyond_melee_smashville_moving_platform": "linear",
                "akaneia_hyrule64_tornado": "linear",
            }.get(definition_id)
            if motion_type is not None:
                entry["motionEditor"] = {
                    "type": motion_type,
                    "minPoints": 2,
                    "maxPoints": 4 if motion_type == "path" else 2,
                    "framesPerSecond": 60,
                }
            approval = offered.get(definition_id)
            entry["addable"] = (approval is not None and definition_id in available
                                and definition.get("catalogAvailability", {}).get("available") is not False)
            entry["review"] = None
            if approval is not None:
                # These labels state the observed evidence, not the older
                # importer crossHostDolphinProof marker or general game parity.
                if approval.get("stage_effect_verified") is True:
                    state, label = "effect_tested", "Effect tested"
                elif approval.get("contact_verified") is True:
                    state, label = "contact_tested", "Contact tested"
                else:
                    state, label = "visual_reviewed", "Visual reviewed"
                entry["review"] = {"state": state, "label": label}
                entry["category"] = {
                    "bases": "base", "platforms": "platform", "walls": "wall", "hazards": "hazard",
                }.get(approval.get("category"), entry["category"])
            entry["common"] = entry["addable"] and (
                definition_id in labels or entry["category"] in ("base", "wall", "hazard")
            )
        return catalog

    def _template_entry(
        self,
        template: dict[str, Any],
        stages_by_slug: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        server = self.server
        slug = str(template.get("stage_slug") or "") or None
        stage_entry = stages_by_slug.get(slug or "", {})
        embedded = template.get("stage") if isinstance(template.get("stage"), dict) else None
        curated = getattr(server, "CURATED_TEMPLATE_STAGE_SLUGS", {})
        if embedded is not None:
            kind = "neutral"
            base_stage = str(embedded.get("baseStage") or template.get("component_source") or "")
            source_stage_id = str(template.get("component_source") or base_stage)
        else:
            kind = "curated" if slug in curated else "imported"
            base_stage = str(stage_entry.get("base_stage") or "")
            source_stage_id = str(stage_entry.get("source_stage_id") or "")
            if not source_stage_id and kind == "curated":
                source_stage_id = str(template.get("id") or "")
        return {
            "id": str(template.get("id") or ""),
            "name": str(template.get("name") or ""),
            "kind": kind,
            "base_stage": base_stage or None,
            "source_stage_id": source_stage_id or None,
            "stage_slug": slug,
            "stage_photo": (f"/api/web/stage-photo/template/{base_stage}" if embedded is not None
                            else stage_entry.get("stage_photo")) if (os.environ.get("MELEE_STAGE_BUILDER_RECIPE")
                            or os.environ.get("MELEE_STAGE_PHOTO_DEFAULTS")) else None,
            # Neutral templates have no file-backed stage or thumbnail. Supply
            # their small, already-loaded layouts to the chooser in one response.
            "preview_layout": {key: embedded[key] for key in ("components", "blocks") if key in embedded}
            if embedded is not None else None,
            "thumbnail": str(template.get("thumbnail") or "") or None,
            "description": str(template.get("description") or ""),
            "source": template.get("source") or None,
            "folder_id": template.get("folder_id"),
            "folder_name": template.get("folder_name"),
            "folder_index": template.get("folder_index"),
            "component_source": template.get("component_source") or None,
            "component_count": int(template.get("component_count") or 0),
        }

    def _sources(
        self,
        definitions: dict[str, dict[str, Any]],
        templates: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        template_by_source = {
            str(template["component_source"]): template
            for template in templates
            if template.get("component_source")
        }
        grouped: dict[str, dict[str, Any]] = {}
        for definition in definitions.values():
            source = definition.get("source") or {}
            name = str(source.get("stage") or source.get("project") or "Authoring")
            group = grouped.setdefault(
                name,
                {
                    "id": self.server.sanitize_slug(name),
                    "name": name,
                    "project": source.get("project"),
                    "definition_ids": [],
                },
            )
            group["definition_ids"].append(definition["id"])
            if not group["project"] and source.get("project"):
                group["project"] = source.get("project")
        for group in grouped.values():
            template = template_by_source.get(group["name"])
            group["template_available"] = template is not None
            group["template_id"] = template["id"] if template else None
            if not group["project"] and template:
                group["project"] = template.get("source")
        return sorted(grouped.values(), key=lambda group: str(group["name"]).casefold())

    # ------------------------------------------------------------- templates

    def _get_template(self, handler: Any, template_id: str) -> None:
        server = self.server
        stages = server.list_stage_library()
        stages_by_slug = {str(stage.get("slug") or ""): stage for stage in stages}
        template = next(
            (
                candidate
                for candidate in server.editable_stage_templates(stages)
                if str(candidate.get("id") or "") == template_id
            ),
            None,
        )
        if template is None:
            raise HttpError(404, f"Template not found: {template_id}")
        if isinstance(template.get("stage"), dict):
            stage = deepcopy(template["stage"])
        else:
            slug = str(template.get("stage_slug") or "")
            path = server.stage_json_path_from_slug(slug)
            if not slug or not server.is_stage_library_file(path):
                raise HttpError(404, f"Template stage not found: {slug or template_id}")
            stage = server.read_stage_json(path)
            if not isinstance(stage, dict):
                raise HttpError(500, f"Template stage is not an object: {slug}")
            stage.pop("id", None)
        self._send_json(
            handler,
            200,
            {
                "success": True,
                "template": self._template_entry(template, stages_by_slug),
                "stage": stage,
            },
        )

    # -------------------------------------------------------------- geometry

    def _get_geometry(self, handler: Any, definition_id: str) -> None:
        self._send_json(handler, 200, {"success": True, **self.component_geometry(definition_id)})

    def _definition(self, definition_id: str) -> dict[str, Any] | None:
        if not definition_id:
            return None
        return self._stage_components().component_definition(definition_id)

    def component_geometry(self, definition_id: str) -> dict[str, Any]:
        definition = self._definition(definition_id)
        if definition is None:
            raise HttpError(404, f"Unknown component definition: {definition_id}")
        visual = definition.get("visual") if isinstance(definition.get("visual"), dict) else {}
        inventory_path = self._inventory_path(visual)
        if inventory_path is None or not _visual_selectors(visual):
            return collision_geometry(definition_id, definition)
        key = self._geometry_cache_key(definition, inventory_path)
        cached = self._read_geometry_cache(definition_id, key)
        if cached is not None:
            return cached
        with self._geometry_lock:
            cached = self._read_geometry_cache(definition_id, key)
            if cached is not None:
                return cached
            inventory = json.loads(inventory_path.read_text())
            result = mesh_geometry(definition_id, definition, inventory)
            self._write_geometry_cache(definition_id, key, result)
            # One parse of a (possibly 10 MB) inventory fills the cache for
            # every definition that shares it.
            definitions = getattr(self._stage_components(), "COMPONENT_DEFINITIONS", {})
            for sibling_id, sibling in definitions.items():
                visual = sibling.get("visual") if isinstance(sibling, dict) else None
                if (
                    sibling_id == definition_id
                    or not isinstance(visual, dict)
                    or _inventory_name(visual) != inventory_path.name
                    or not _visual_selectors(visual)
                ):
                    continue
                sibling_key = self._geometry_cache_key(sibling, inventory_path)
                if self._read_geometry_cache(sibling_id, sibling_key) is None:
                    self._write_geometry_cache(
                        sibling_id,
                        sibling_key,
                        mesh_geometry(sibling_id, sibling, inventory),
                    )
            return result

    def _write_geometry_cache(
        self,
        definition_id: str,
        key: dict[str, Any],
        geometry: dict[str, Any],
    ) -> None:
        try:
            _write_json_atomic(
                self._geometry_cache_path(definition_id),
                {"key": key, "geometry": geometry},
            )
        except OSError:
            pass

    def _geometry_cache_path(self, definition_id: str) -> Path:
        name = definition_id
        if not _SAFE_CACHE_NAME.fullmatch(name):
            name = "id_" + hashlib.sha1(definition_id.encode("utf-8")).hexdigest()[:20]
        return Path(self.geometry_cache_dir) / f"{name}.json"

    def _geometry_cache_key(self, definition: dict[str, Any], inventory_path: Path) -> dict[str, Any]:
        stat = inventory_path.stat()
        return {
            "version": GEOMETRY_CACHE_VERSION,
            "inventory": {
                "name": inventory_path.name,
                "mtime_ns": stat.st_mtime_ns,
                "size": stat.st_size,
            },
            "definition": _geometry_definition_key(definition),
        }

    def _read_geometry_cache(self, definition_id: str, key: dict[str, Any]) -> dict[str, Any] | None:
        try:
            payload = json.loads(self._geometry_cache_path(definition_id).read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or payload.get("key") != key:
            return None
        geometry = payload.get("geometry")
        return geometry if isinstance(geometry, dict) else None

    # -------------------------------------------------------------- validate

    def _post_validate(self, handler: Any) -> None:
        server = self.server
        payload = self._read_json_object(handler)
        stage = payload.get("stage") if "stage" in payload else payload
        if not isinstance(stage, dict):
            raise HttpError(400, "Stage payload must be an object")
        try:
            server.validate_authoring_stage_payload(stage)
        except server.StageAuthoringValidationError as error:
            result = {"success": True, "ok": False, "errors": list(error.errors)}
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            result = {
                "success": True,
                "ok": False,
                "errors": [
                    {
                        "code": "invalid_stage_payload",
                        "message": str(error) or error.__class__.__name__,
                        "path": "",
                    }
                ],
            }
        else:
            result = {"success": True, "ok": True, "errors": []}
        self._send_json(handler, 200, result)

    # ------------------------------------------------------------------ jobs

    def _post_job(self, handler: Any) -> None:
        server = self.server
        body = self._read_json_object(handler)
        kind = str(body.get("kind") or "").strip()
        if kind not in JOB_KINDS:
            raise HttpError(400, "unknown stage build action")
        raw_stages = body.get("stages")
        if not isinstance(raw_stages, list):
            raise HttpError(400, "stages must be a list of stage slugs")
        stages: list[str] = []
        for value in raw_stages:
            if isinstance(value, dict):
                value = value.get("slug")
            if not isinstance(value, str) or not value.strip():
                raise HttpError(400, "stages must contain stage slugs")
            stages.append(value.strip())
        reveal = body.get("reveal", False)
        if not isinstance(reveal, bool):
            raise HttpError(400, "reveal must be a boolean")
        for key in ("options", "launch_options", "test_options"):
            if body.get(key) is not None and not isinstance(body.get(key), dict):
                raise HttpError(400, f"{key} must be an object")
        payload = {
            key: deepcopy(value)
            for key, value in body.items()
            if key not in JOB_CONTROL_KEYS and value is not None
        }
        payload["stages"] = stages
        if kind in {"build-and-launch", "test-stage"}:
            payload.setdefault("launch_mode", "clean_dolphin")
            payload.setdefault("launch_options", {})
        if kind == "test-stage":
            from tools import stage_test_launch
            if len(stages) != 1:
                raise HttpError(400, "Choose one saved stage to open.")
            if payload.get("editor_mode") not in (None, "edit", "play"):
                raise HttpError(400, "Choose Edit or Play.")
            if payload.get("editor_mode") and self.playtest.owner is None:
                raise HttpError(400, "Open the stage from the desktop library to edit it.")
            try:
                payload["test_options"] = stage_test_launch.parse_options(payload.get("test_options"))
            except ValueError as error:
                raise HttpError(400, str(error)) from error
            payload["launch_stage_slug"] = stages[0]
        launch_slug = str(payload.get("launch_stage_slug") or "").strip()
        if launch_slug:
            def canonical(value: str) -> str:
                return "/".join(server.sanitize_stage_path_parts(value))

            if canonical(launch_slug) not in {canonical(stage) for stage in stages}:
                raise HttpError(400, "launch_stage_slug must be one of the selected stages")
        if kind == "build-curated":
            if stages or payload.get("options") or payload.get("content_profile"):
                raise HttpError(400, "The preset already defines its stages and build options.")
            if not self._player_setup():
                raise HttpError(400, "Open the native app and set up your game first.")
        if payload.get("content_profile") not in (None, "stock", "curated"):
            raise HttpError(400, "Unknown content source.")
        try:
            if kind != "build-curated":
                server.selected_meta_stage_json_list(payload)
                server.package_build_options(payload)
        except RuntimeError as error:
            raise HttpError(400, str(error)) from error
        job = self.jobs.submit(kind, payload, reveal=reveal)
        self._send_json(
            handler,
            202,
            {
                "success": True,
                "job_id": job.id,
                "job": self.jobs.snapshot(job.id, include_lines=False, include_result=False),
            },
        )

    def _list_jobs(self, handler: Any) -> None:
        self._send_json(handler, 200, {"success": True, "jobs": self.jobs.list_jobs()})

    def _get_job(self, handler: Any, job_id: str) -> None:
        raw_path = str(getattr(handler, "path", "") or "")
        query = parse_qs(raw_path.split("?", 1)[1]) if "?" in raw_path else {}
        raw_since = (query.get("since") or ["0"])[0]
        try:
            since = int(raw_since or 0)
        except ValueError as error:
            raise HttpError(400, "since must be an integer") from error
        snapshot = self.jobs.snapshot(job_id, since)
        if snapshot is None:
            raise HttpError(404, f"Job not found: {job_id}")
        self._send_json(handler, 200, {"success": True, **snapshot})

    # ----------------------------------------------------------------- edits

    def _get_edits(self, handler: Any, slug: str) -> None:
        self._send_json(handler, 200, {"success": True, **self.stage_edits(slug)})

    def _summary_entry_for(
        self,
        summary: dict[str, Any],
        slug: str,
        stage_path: Path,
    ) -> dict[str, Any] | None:
        server = self.server
        wanted = "/".join(server.sanitize_stage_path_parts(slug))
        resolved = stage_path.resolve()
        for entry in summary.get("stages") or []:
            if not isinstance(entry, dict):
                continue
            entry_slug = str(entry.get("stage_slug") or "")
            if entry_slug and "/".join(server.sanitize_stage_path_parts(entry_slug)) == wanted:
                return entry
            stage_json = entry.get("stage_json")
            if isinstance(stage_json, str) and stage_json:
                try:
                    if Path(stage_json).expanduser().resolve() == resolved:
                        return entry
                except (OSError, RuntimeError):
                    continue
        return None

    def _normalized_points(self, stage: dict[str, Any]) -> dict[str, list[dict[str, float]]]:
        try:
            normalized = self.server.validate_authoring_stage_payload(deepcopy(stage))
        except Exception:
            return {}
        points: dict[str, list[dict[str, float]]] = {}
        for kind, keys in (("spawn", ("spawns", "spawnPoints")), ("respawn", ("respawns", "respawnPoints"))):
            raw = next((normalized.get(key) for key in keys if isinstance(normalized.get(key), list)), [])
            points[kind] = [
                {"x": _finite(point.get("x")), "y": _finite(point.get("y"))}
                for point in raw
                if isinstance(point, dict)
            ]
        return points

    def _identity_hashes(self, stage: dict[str, Any]) -> list[str]:
        """Stage hashes a build may use: compiler identity first, then raw ``id``.

        Conversion preserves explicit IDs; older authored documents without
        one use the compiler's normalized name. Match the built identity first.
        """

        server = self.server
        hashes: list[str] = []
        compiler = getattr(server, "meta_stage_compiler", None)
        if compiler is not None:
            try:
                converted = server.prepare_stage_payload(deepcopy(stage))
                stage_id = compiler._slug(
                    converted.get("id") or converted.get("name"), "meta_stage"
                )
                hashes.append(f"{compiler._stable_u32(stage_id):08x}")
            except Exception:
                pass
        legacy = server.runtime_editor_stage_id_hash(stage)
        if legacy not in hashes:
            hashes.append(legacy)
        return hashes

    def stage_edits(self, slug: str) -> dict[str, Any]:
        server = self.server
        stage_path = server.stage_json_path_from_slug(slug)
        if not server.is_stage_library_file(stage_path):
            raise HttpError(404, f"Stage not found: {slug}")
        resolved_slug = server.stage_slug_from_path(stage_path)
        stage_data = server.read_stage_json(stage_path)
        if not isinstance(stage_data, dict):
            raise HttpError(500, f"Stage JSON is not an object: {resolved_slug}")
        if server.sys.platform == "win32":
            return {
                **server.runtime_editor_card_status(slug),
                "records": [], "changes": [], "card_copies": [],
                "rehydrated_stage": None, "warnings": [],
            }
        card = self._card_tool()
        warnings: list[str] = []
        # Identity notes only matter when the card holds records for the stage.
        identity_notes: list[str] = []

        summary_path = Path(server.META_STAGE_BUILD_SUMMARY)
        build_summary_found = False
        summary_entry: dict[str, Any] | None = None
        if summary_path.is_file():
            try:
                summary = json.loads(summary_path.read_text())
            except (OSError, ValueError) as error:
                identity_notes.append(f"The last build summary could not be read: {error}")
            else:
                if isinstance(summary, dict):
                    build_summary_found = True
                    summary_entry = self._summary_entry_for(summary, resolved_slug, stage_path)
                else:
                    identity_notes.append("The last build summary is not a JSON object")

        current_hashes = self._identity_hashes(stage_data)
        identity = None
        stage_hash = current_hashes[0]
        if summary_entry is not None:
            identity = card._summary_stage_identity(summary_entry)
            if identity[0]:
                stage_hash = identity[0]
                if identity[0] not in current_hashes:
                    identity_notes.append(
                        "This stage's identity changed since the last build (renamed?); "
                        "showing card edits saved for the built identity"
                    )
            try:
                if stage_path.stat().st_mtime > summary_path.stat().st_mtime:
                    identity_notes.append(
                        "The stage was saved after the last build; card edits apply to the built version"
                    )
            except OSError:
                pass
        elif build_summary_found:
            identity_notes.append(
                "The last build does not include this stage; card edits are matched by its "
                "current identity and package freshness is unknown"
            )
        else:
            identity_notes.append(
                "No build summary found; card edits are matched by the stage's current "
                "identity and package freshness is unknown"
            )

        card_path = Path(server.RUNTIME_EDITOR_CARD_PATH)
        card_present = card_path.is_file()
        records: list[dict[str, Any]] = []
        base: dict[str, Any] | None = None
        generation = None
        copies: list[dict[str, Any]] = []
        if card_present:
            try:
                extracted = card.extract_editor_file(card_path.read_bytes())
                report = card.parse_editor_file(extracted.data)
            except (OSError, card.CardFormatError) as error:
                warnings.append(f"The in-game editor memory card could not be read: {error}")
            else:
                generation = report.get("generation")
                if identity is None or not identity[0]:
                    saved_hashes = {
                        saved.get("stage_id_hash")
                        for saved in report.get("stages") or []
                        if isinstance(saved, dict) and saved.get("records")
                    }
                    stage_hash = next(
                        (candidate for candidate in current_hashes if candidate in saved_hashes),
                        stage_hash,
                    )
                for saved in report.get("stages") or []:
                    if not isinstance(saved, dict):
                        continue
                    if saved.get("stage_id_hash") == stage_hash and saved.get("records"):
                        records = list(saved["records"])
                        base = saved.get("base") if isinstance(saved.get("base"), dict) else None
                    elif saved.get("package_stage_id_hash") == stage_hash:
                        copies.append(
                            {
                                "stage_id_hash": saved.get("stage_id_hash"),
                                "record_count": len(saved.get("records") or []),
                            }
                        )

        if records:
            warnings.extend(identity_notes)
        stale = None
        build_package_sha1 = identity[3] if identity is not None else None
        if records and identity is not None:
            if identity[4]:
                warnings.append(
                    "The build summary lacks package identity fields ("
                    + ", ".join(identity[4])
                    + "); package freshness is unknown"
                )
            elif base is not None:
                stale = not (
                    base.get("package_version") == identity[1]
                    and base.get("identity_version") == identity[2]
                    and base.get("package_sha1") == identity[3]
                )
                if stale:
                    warnings.append(
                        "These in-game edits were saved against a different package than the last build"
                    )

        changes: list[dict[str, Any]] = []
        rehydrated: dict[str, Any] | None = None
        rehydrated_errors: list[Any] | None = None
        unsupported_fields: set[str] = set()
        has_surface_records = any(int(str(record.get("property_mask") or "0"), 16)
                                  & card.PROPERTY_COLLISION_KINDS for record in records)
        for record in records:
            mask = int(str(record.get("property_mask") or "0"), 16)
            for bit, label in (
                (PROPERTY_OWNER, "piece ownership"),
                (PROPERTY_IS_BASE, "base roles"),
                (PROPERTY_LAYER, "layers"),
            ):
                if mask & bit:
                    unsupported_fields.add(label)
            transform = record.get("transform") or {}
            if mask & PROPERTY_SCALE and any(
                _finite(transform.get(key), 1.0) < 0 for key in ("scale_x", "scale_y")
            ):
                unsupported_fields.add("mirrored pieces")
        if records:
            try:
                source_package = None
                if any(record.get("collision_kinds") for record in records):
                    from tools.ingame_collision_import import load_source_package
                    source_package = load_source_package(
                        base=base or {}, stage_hash=stage_hash,
                        build_stage=summary_entry, build_summary_path=summary_path)
                edits = StageCardEdits(
                    stage=stage_data,
                    records=records,
                    stage_components=self._stage_components(),
                    card_tool=card,
                    normalized_points=self._normalized_points(stage_data),
                    source_package=source_package,
                )
                edits.apply()
                unsupported_fields = edits.unsupported_import_fields()
            except Exception as error:
                if not isinstance(error, (card.CardFormatError, ValueError)):
                    traceback.print_exc()
                warnings.append(f"The card edits could not be applied to this stage: {error}")
                if has_surface_records:
                    unsupported_fields.add("unresolved surface types")
            else:
                changes = edits.changes
                rehydrated = edits.stage
                for warning in edits.warnings:
                    if warning not in warnings:
                        warnings.append(warning)
                try:
                    normalized = server.validate_authoring_stage_payload(deepcopy(rehydrated))
                    if any(record.get("collision_kinds") for record in records):
                        # A source definition may have changed since the card
                        # was saved. Resolve against the current build geometry
                        # before enabling Apply, without publishing artifacts.
                        server.meta_stage_compiler.compile_stage(
                            server.stage_patcher.prepare_runtime_editor_stage(normalized))
                except server.StageAuthoringValidationError as error:
                    rehydrated_errors = list(error.errors)
                    warnings.append(f"The rehydrated stage does not pass validation: {error}")
                except Exception as error:
                    rehydrated_errors = [{"message": str(error)}]
                    if any(record.get("collision_kinds") for record in records):
                        unsupported_fields.add("surface types incompatible with the current piece")
                    warnings.append(f"The rehydrated stage could not be validated: {error}")
        if unsupported_fields:
            warnings.append(
                "Apply is unavailable: the web document cannot preserve these in-game "
                "changes yet: " + ", ".join(sorted(unsupported_fields)) + ". Your card is unchanged."
            )

        return {
            "slug": resolved_slug,
            "name": server.stage_name(stage_data),
            "stage_id_hash": stage_hash,
            "card_present": card_present,
            "has_saved_edits": bool(records),
            "record_count": len(records),
            "generation": generation,
            "stale": stale,
            "package_sha1": base.get("package_sha1") if base else None,
            "build_package_sha1": build_package_sha1,
            "build_summary_found": build_summary_found,
            "build_includes_stage": summary_entry is not None,
            "records": records,
            "changes": changes,
            "rehydrated_stage": rehydrated,
            "rehydrated_errors": rehydrated_errors,
            "unsupported_import_fields": sorted(unsupported_fields),
            "import_supported": not unsupported_fields,
            "card_copies": copies,
            "warnings": warnings,
        }

    # ---------------------------------------------------------------- reveal

    def _post_reveal(self, handler: Any) -> None:
        server = self.server
        body = self._read_json_object(handler)
        raw_path = body.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
            raise HttpError(400, "path is required", revealed=False)
        candidate = Path(raw_path.strip()).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate
        resolved = candidate.resolve()
        allowed_roots = [
            (self.root / ".runtime").resolve(),
            Path(server.OUTPUT_DIR).resolve(),
        ]
        import native_library
        profile = native_library.profile_directory()
        in_pack = (resolved.name == "game.iso" and resolved.parent.parent == (profile / "packs").resolve())
        if not in_pack and not any(_inside(resolved, allowed) for allowed in allowed_roots):
            raise HttpError(
                400,
                "Reveal is limited to .runtime/ and stage-editor/output/",
                revealed=False,
            )
        if not resolved.exists():
            raise HttpError(404, f"Path does not exist: {resolved}", revealed=False)
        result: dict[str, Any] = {"success": True, "revealed": False, "path": str(resolved)}
        if server.sys.platform not in {"darwin", "win32"}:
            result["error"] = "Showing files is available on macOS and Windows."
        else:
            try:
                completed = server.subprocess.run(
                    (f'explorer.exe /select,"{resolved}"' if server.sys.platform == "win32"
                     else ["open", "-R", str(resolved)]),
                    cwd=server.ROOT,
                    capture_output=True,
                    text=True,
                )
            except OSError as error:
                result["error"] = str(error)
            else:
                if completed.returncode == 0 or (server.sys.platform == "win32" and completed.returncode == 1):
                    result["revealed"] = True
                else:
                    result["error"] = (
                        completed.stderr or completed.stdout or "Finder could not reveal the path."
                    ).strip()
        self._send_json(handler, 200, result)

    # ------------------------------------------------------------- duplicate

    def _pack_for_stage(self, slug: str) -> str | None:
        server = self.server
        folder = server.stage_folder_from_slug(slug)
        if not folder:
            return None
        return folder.split("/", 1)[0]

    def _append_to_managed_pack(self, pack_slug: str, stage_slug: str) -> dict[str, Any] | None:
        server = self.server
        normalized = server.sanitize_stage_pack_slug(pack_slug)
        manifest_path = server.stage_pack_manifest_path(normalized)
        stages = server.list_stage_library()
        if not manifest_path.is_file():
            return next(
                (pack for pack in server.list_stage_packs(stages) if pack.get("slug") == normalized),
                None,
            )
        manifest = server.read_stage_json(manifest_path)
        if not isinstance(manifest, dict) or manifest.get("schema") != server.STAGE_PACK_SCHEMA:
            return None
        entry = server.stage_pack_entry(normalized, stages, manifest)
        order = list(entry["stage_order"])
        selected = list(entry["selected_stage_slugs"])
        if stage_slug not in order:
            order.append(stage_slug)
        if stage_slug not in selected:
            selected.append(stage_slug)
        return server.save_stage_pack_composition(
            normalized,
            stage_order=order,
            selected_stage_slugs=selected,
            launch_stage_slug=entry.get("launch_stage_slug") or stage_slug,
        )

    def _post_move(self, handler: Any) -> None:
        body = self._read_json_object(handler)
        slug, target = body.get("slug"), body.get("pack")
        if not isinstance(slug, str) or not isinstance(target, str):
            raise HttpError(400, "Choose a stage and a destination folder.")
        import native_library
        try:
            self.playtest.require_published(self.server, native_library.profile_directory(), [slug])
            stage = self.server.move_stage_to_pack(slug, target)
        except FileNotFoundError as exc:
            raise HttpError(404, str(exc)) from exc
        except ValueError as exc:
            raise HttpError(409, str(exc)) from exc
        self._send_json(handler, 200, {"success": True, "stage": stage, "previous_slug": slug})

    def _post_duplicate(self, handler: Any) -> None:
        body = self._read_json_object(handler)
        with self.server.STAGE_LIBRARY_WRITE_LOCK:
            entry, pack = self._duplicate_stage(body)
        self._send_json(handler, 201, {"success": True, "stage": entry, "pack": pack})

    def _duplicate_stage(self, body: dict[str, Any]) -> tuple[dict, dict | None]:
        server = self.server
        slug = str(body.get("slug") or "").strip()
        if not slug:
            raise HttpError(400, "Stage slug is required")
        source_path = server.stage_json_path_from_slug(slug)
        if not server.is_stage_library_file(source_path):
            raise HttpError(404, f"Stage not found: {slug}")
        source_slug = server.stage_slug_from_path(source_path)
        stage_data = server.read_stage_json(source_path)
        if not isinstance(stage_data, dict):
            raise HttpError(400, f"Stage JSON is not an object: {source_slug}")
        pack = str(body.get("pack") or "").strip() or self._pack_for_stage(source_slug)
        if not pack:
            raise HttpError(400, "Choose a target pack; this stage is not inside a pack folder")
        name = str(body.get("name") or "").strip() or f"{server.stage_name(stage_data)} Copy"
        duplicate = deepcopy(stage_data)
        duplicate["name"] = name
        duplicate.pop("id", None)
        try:
            entry = server.create_stage_in_pack(pack, duplicate, source_path.stem, source_slug=source_slug)
        except FileNotFoundError as error:
            raise HttpError(404, str(error)) from error
        except server.StageAuthoringValidationError as error:
            payload = server.stage_authoring_error_payload(error)
            raise HttpError(400, payload.pop("error"), **{k: v for k, v in payload.items() if k != "success"}) from error
        except ValueError as error:
            raise HttpError(400, str(error)) from error
        try:
            pack_entry = self._append_to_managed_pack(pack, entry["slug"])
        except Exception:
            server.delete_stage_from_library(entry["slug"])
            raise
        return entry, pack_entry
