"""Offer the library's stages in the app's own online play.

Both players already have the same installed stages. The game exchanges a small
bank of edits to them, so neither player has to send or compile any files. A
library stage is written into that bank as a copy of the installed stage with
the same scenery, plus the edits that turn one into the other.

Each conversion is replayed through the importer and compiled again. A stage
that does not come back as the same stage is left out, never approximated.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import struct
import threading
import time
import unicodedata

import native_library
from tools import ingame_edit_card as card

FILENAME = "stage-builder-shared.bin"
BANK = 32768
# grcustommeta.h: GR_CUSTOM_META_MAX_RUNTIME_CLONES, grcustomeditformat.h: records per stage.
MAX_PIECES_ADDED, MAX_RECORDS = 33, 128
# What the edits can change. Everything else has to match the installed stage.
EDITABLE = {"id", "name", "description", "thumbnailPath", "blocks", "components", "music",
            "spawnPoints", "respawnPoints", "p1Spawn", "p2Spawn", "spawns", "respawns",
            "blastZone", "blastzone", "blastZones"}
POSITION, ROTATION, SCALE, HIDDEN, DROP, LEFT, RIGHT, TECH, MATERIAL, TRACTION = (1 << bit for bit in range(10))
DELETED, BOUNDS, SPAWN, RESPAWN = 0x800, 0x1000, 0x8000, 0x10000


class NotShareable(ValueError):
    """This stage cannot be expressed as edits to an installed stage."""


def _close(first, second, tolerance=2e-3):
    return all(abs(a - b) <= tolerance for a, b in zip(first, second, strict=True))


def _view(api, document, *, palette=()):
    """The document's pieces as the compiler, and therefore the game, sees them.

    The piece library is most of a package and the same in all of them. Only an
    installed stage, which supplies the pieces to copy, is compiled with it.
    """
    from tools import meta_stage_compiler
    from web_api import MATERIAL_ENGINE_CODES, StageCardEdits
    server = api.server
    stage = server.validate_authoring_stage_payload(deepcopy(document))
    stage["runtimeEditor"] = {"palette": palette if palette == "all" else list(palette)}
    compiled = meta_stage_compiler.compile_stage(server.stage_patcher.prepare_runtime_editor_stage(stage))
    summary = compiled.summary
    items = StageCardEdits(stage=document, records=[], stage_components=api._stage_components(), card_tool=card).by_hash
    motions = {row["component_index"]: row for row in summary["motions"]}
    pieces, prototypes, fixed = [], {}, []
    for part in summary["components"]:
        place, flags = part["transform"], part["flags"]
        piece = {
            "id": part["id_hash"].removeprefix("0x"), "prototype": part["prototype_hash"].removeprefix("0x"),
            "position": (place["x"], place["y"]), "rotation": (place["rotation"],),
            "scale": (place["scale_x"], place["scale_y"]),
            "surface": (flags["drop_through"], flags["ledge_grab"], flags["techable"]),
            "material": _material(part["material"], MATERIAL_ENGINE_CODES),
            "traction": part["traction_code"], "hidden": False, "shape": None, "kinds": [],
            "motion": _motion(motions.get(part["index"]), place),
        }
        if flags["editor_palette"]:
            prototypes[piece["prototype"]] = piece
            continue
        item = (items.get(piece["id"]) or {}).get("item") or {}
        piece.update(hidden=bool(item.get("hidden")), shape=_shape(item.get("shape")),
                     kinds=deepcopy(item.get("collisionKinds") or []))
        (pieces if flags["editor_wrapper"] else fixed).append(piece)
    return {"package": compiled.package, "pieces": pieces, "palette": prototypes, "fixed": fixed,
            "points": _points(compiled.package)}


def _material(name, codes):
    """The game's material number, or the name where the piece keeps its own."""
    return codes.get(str(name or "basic"), str(name))


def _shape(value):
    from component_shape import normalize_shape
    return normalize_shape(value) if value is not None else None


def _motion(row, place):
    if row is None:
        return {"type": "static", "period": 0, "phase": 0, "points": []}
    points = row["path_points"] if row["type"] == "path" else [row["start"], row["end"]]
    return {"type": row["type"], "period": row["period"], "phase": row["phase"],
            "points": [{"dx": point["x"] - place["x"], "dy": point["y"] - place["y"]} for point in points]}


def _points(package):
    from tools import meta_stage_compiler as fmt
    header = struct.unpack_from(fmt.HEADER_FORMAT, package)
    meta = struct.unpack_from(fmt.METADATA_FORMAT, package, header[16])
    def table(offset, count):
        return [struct.unpack_from(fmt.SPAWN_FORMAT, package, offset + index * fmt.SPAWN_SIZE) for index in range(count)]
    # meta: three strings, flags, then the camera's and the blast zone's four sides.
    return {"camera": meta[4:8], "blast": meta[8:12],
            "spawn": table(header[23], header[10]), "respawn": table(header[24], header[11])}


def _same_motion(first, second):
    return (all(first[key] == second[key] for key in ("type", "period", "phase"))
            and len(first["points"]) == len(second["points"])
            and all(_close((a["dx"], a["dy"]), (b["dx"], b["dy"])) for a, b in zip(first["points"], second["points"])))


def _same_shape(first, second):
    if first is None or second is None:
        return first is second
    return (first["triangles"] == second["triangles"] and first.get("helpers") == second.get("helpers")
            and len(first["points"]) == len(second["points"])
            and all(_close(a, b, 1e-4) for a, b in zip(first["points"], second["points"])))


def _edits(target, source, *, added=False):
    """The properties of one piece that differ from the piece it starts as."""
    edit = {}
    for key, tolerance in (("position", 2e-3), ("rotation", 2e-3), ("scale", 1e-5)):
        # A new piece always states where it goes, as the editor's own copies do.
        if added or not _close(target[key], source[key], tolerance):
            edit[key] = target[key]
    if target["hidden"] != source["hidden"]:
        edit["hidden"] = target["hidden"]
    for index, key in enumerate(("drop", "ledges", "tech")):
        if target["surface"][index] != source["surface"][index]:
            edit[key] = target["surface"][index]
    if target["material"] != source["material"]:
        if not isinstance(target["material"], int):
            raise NotShareable("the editor does not offer a piece's material")
        edit["material"] = target["material"]
    if target["traction"] != source["traction"]:
        edit["traction"] = target["traction"]
    if not _same_shape(target["shape"], source["shape"]):
        edit["shape"] = target["shape"]
    if not _same_motion(target["motion"], source["motion"]):
        if target["motion"]["type"] not in ("static", source["motion"]["type"]):
            raise NotShareable("a piece moves in a way its original does not")
        edit["motion"] = target["motion"]
    if target["kinds"] != source["kinds"]:
        edit["kinds"] = target["kinds"]
    return edit


def _clone_id(stage_id, prototype, ordinal):
    """grcustomeditui.c: grCustomEditUIMakeCloneId."""
    value = 2166136261
    for word in (stage_id, prototype, ordinal):
        for octet in word.to_bytes(4, "big"):
            value = ((value ^ octet) * 16777619) & 0xFFFFFFFF
    return value or 1


def _plan(target, base):
    """Pair every piece with the installed piece it came from, or a new copy."""
    if (not _close(target["points"]["camera"], base["points"]["camera"], 0.01)
            or any(len(target["points"][key]) != len(base["points"][key]) for key in ("spawn", "respawn"))):
        raise NotShareable("the camera or spawn points do not match an installed stage")
    def fixed(view):
        return sorted(json.dumps({key: value for key, value in piece.items() if key != "id"}, sort_keys=True)
                      for piece in view["fixed"])
    if fixed(target) != fixed(base):
        raise NotShareable("its scenery does not match an installed stage")
    unused = {piece["id"]: piece for piece in base["pieces"]}
    pairs = []
    for piece in target["pieces"]:
        same = unused.get(piece["id"])
        pairs.append(unused.pop(piece["id"]) if same and same["prototype"] == piece["prototype"] else None)
    for index, piece in enumerate(target["pieces"]):
        if pairs[index] is None:
            match = next((item for item in unused.values() if item["prototype"] == piece["prototype"]), None)
            if match:
                pairs[index] = unused.pop(match["id"])
    rows = [({"deleted": True}, piece, False) for piece in unused.values()]
    for piece, original in zip(target["pieces"], pairs, strict=True):
        if original is not None:
            if edit := _edits(piece, original):
                rows.append((edit, original, False))
        elif (source := base["palette"].get(piece["prototype"])) is not None:
            rows.append((_edits(piece, source, added=True), source, True))
        else:
            raise NotShareable("a piece is not in the installed piece library")
    points = []
    if not _close(target["points"]["blast"], base["points"]["blast"]):
        points.append((BOUNDS, 0, target["points"]["blast"]))
    for key, mask in (("spawn", SPAWN), ("respawn", RESPAWN)):
        for index, (point, original) in enumerate(zip(target["points"][key], base["points"][key], strict=True)):
            if not _close(point, original):
                points.append((mask, index, point))
    if sum(added for _, _, added in rows) > MAX_PIECES_ADDED or len(rows) + len(points) > MAX_RECORDS:
        raise NotShareable("it has too many pieces")
    return rows, points


def _encode(plan, base, identity, stage_id):
    """Write the plan as the editor's own save records."""
    from component_collision_kinds import resolve_collision_kinds
    from tools.ingame_collision_import import package_component_source_edges
    rows, points = plan
    package_stage = int(identity["stage_id_hash"], 16)
    records, motions, shapes, kinds, ordinals = [], {}, {}, {}, {}

    def add(component, prototype, ordinal, mask, values, numbers, material=0, traction=0):
        records.append(struct.pack(
            ">IIIIIIfffffHHhHIHH20s", stage_id, component, package_stage if prototype else 0, prototype,
            mask, values, *numbers, material, traction, 0, ordinal, 0, identity["package_version"],
            card.EDITOR_IDENTITY_VERSION, bytes.fromhex(identity["package_sha1"])))

    for edit, source, added in rows:
        mask = values = 0
        numbers = [0.0] * 5
        for key, bit, start in (("position", POSITION, 0), ("rotation", ROTATION, 2), ("scale", SCALE, 3)):
            if key in edit:
                mask |= bit
                numbers[start:start + len(edit[key])] = edit[key]
        for key, bits in (("hidden", HIDDEN), ("drop", DROP), ("ledges", LEFT | RIGHT), ("tech", TECH), ("deleted", DELETED)):
            if key in edit:
                mask |= bits
                values |= bits if edit[key] else 0
        mask |= (MATERIAL if "material" in edit else 0) | (TRACTION if "traction" in edit else 0)
        index = len(records)
        for key, bit, table in (("motion", card.PROPERTY_MOTION, motions), ("shape", card.PROPERTY_SHAPE, shapes)):
            if key in edit:
                mask |= bit
                table[index] = edit[key]
        if "kinds" in edit:
            mask |= card.PROPERTY_COLLISION_KINDS
            kinds[index] = resolve_collision_kinds(edit["kinds"], package_component_source_edges(
                base["package"], int(source["id"], 16))) if edit["kinds"] else []
        component, prototype, ordinal = int(source["id"], 16), 0, 0
        if added:
            prototype = int(source["prototype"], 16)
            ordinal = ordinals[prototype] = ordinals.get(prototype, 0) + 1
            component = _clone_id(stage_id, prototype, ordinal)
        add(component, prototype, ordinal, mask, values, numbers, edit.get("material", 0), edit.get("traction", 0))
    for mask, index, sides in points:
        add(0, 0, index, mask, 0, [*sides, *[0.0] * (5 - len(sides))])
    return records, motions, shapes, kinds


def _music(document):
    playlist = (document.get("music") or {}).get("playlist") if isinstance(document.get("music"), dict) else None
    if not playlist:
        return None
    from tools.generate_ingame_music_catalog import catalog_rows
    known = {row["id"]: f"{row['key']:08x}" for row in catalog_rows()}
    keys = list(dict.fromkeys(known[row["track"]] for row in playlist if isinstance(row, dict) and row.get("track") in known))
    return keys[:card.EDITOR_MAX_MUSIC_TRACKS] or None


def _name(document):
    """The game's own text has fewer letters than the library's."""
    plain = unicodedata.normalize("NFKD", str(document.get("name") or ""))
    text = " ".join("".join(c if c.isascii() and (c.isalnum() or c in " -") else " " if not c.isascii() or c not in "'’" else ""
                            for c in plain if not unicodedata.combining(c)).split())
    return text[:card.EDITOR_NAME_LENGTH - 1].strip() or "Stage"


def _installed(server, pack):
    """Installed stages with the documents that produced them, permanent originals first."""
    catalog = json.loads((pack / "catalog.json").read_bytes())
    result = []
    for entry in catalog["templates"]:
        document = json.loads((pack / "library" / f"{entry['package_sha1']}.json").read_bytes().decode("utf-8-sig"))
        protected = entry.get("protected_template")
        if protected:
            neutral = protected in server.build_stage_iso.NEUTRAL_TEMPLATE_IDS
            document["id"] = ("neutral_template_" if neutral else "external_template_") + protected
        result.append({"document": document, "protected": bool(protected), "identity": {
            "stage_id_hash": entry["stage_id"].removeprefix("0x"), "package_version": entry["package_version"],
            "package_sha1": entry["package_sha1"]}})
    return sorted(result, key=lambda row: not row["protected"])


def _scenery(document):
    return {key: value for key, value in document.items() if key not in EDITABLE and value not in (None, {}, [])}


def _layout(document):
    return {key: value for key, value in document.items() if key not in ("id", "description", "thumbnailPath")}


class Converter:
    def __init__(self, api, pack):
        self.api, self.pack = api, pack
        self.installed = _installed(api.server, pack)
        self._base = lru_cache(maxsize=None)(self._base_view)
        self._done = {}

    def _base_view(self, index):
        row = self.installed[index]
        view = _view(self.api, row["document"], palette="all")
        if hashlib.sha1(view["package"]).hexdigest() != row["identity"]["package_sha1"]:
            raise NotShareable("the installed stage was made by another version")
        return view

    def has(self, document):
        """An unchanged installed stage is already on both players' stage select."""
        return any(_layout(row["document"]) == _layout(document) for row in self.installed)

    def convert(self, document):
        """Return the chosen installed stage and the edits, without a stage number."""
        key = hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()
        if key not in self._done:
            try:
                self._done[key] = self._convert(document)
            except (NotShareable, RuntimeError, ValueError, KeyError, TypeError, struct.error) as error:
                self._done[key] = error if isinstance(error, NotShareable) else NotShareable(str(error))
        result = self._done[key]
        if isinstance(result, Exception):
            raise result
        return result

    def _convert(self, document):
        reason = NotShareable("its scenery does not match an installed stage")
        target = None
        for index, row in enumerate(self.installed):
            if _scenery(row["document"]) != _scenery(document):
                continue
            try:
                target = target or _view(self.api, document)
                plan = _plan(target, self._base(index))
                self._verify(target, index, plan)
                return index, plan
            except ValueError as error:
                reason = error
        raise reason

    def encode(self, conversion, stage_id):
        index, plan = conversion
        return _encode(plan, self._base(index), self.installed[index]["identity"], stage_id)

    def _verify(self, target, index, plan):
        """Import the result the way the library does and compare the compiled stages."""
        base, row = self._base(index), self.installed[index]
        stage_id = 0x7FFFFFFF
        records, motions, shapes, kinds = _encode(plan, base, row["identity"], stage_id)
        bank = card._encoded_bank(bank_size=BANK, generation=1, records=records, motions=motions,
                                  shapes=shapes, collision_kinds=kinds)
        report, _ = native_library._parse_store(bank + bytes(BANK))
        stage = deepcopy(row["document"])
        if records:
            stage = native_library.apply_saved_stage(self.api, stage, base["package"], report, report["stages"][0], as_copy=True)
        view = _view(self.api, stage)
        for key in ("camera", "blast"):
            if not _close(view["points"][key], target["points"][key], 0.01):
                raise NotShareable("its boundaries changed in translation")
        for key in ("spawn", "respawn"):
            if any(not _close(a, b, 0.01) for a, b in zip(view["points"][key], target["points"][key], strict=True)):
                raise NotShareable("its spawn points changed in translation")
        left = list(view["pieces"])
        for piece in target["pieces"]:
            match = next((other for other in left if _same_piece(piece, other)), None)
            if match is None:
                raise NotShareable("a piece changed in translation")
            left.remove(match)
        if left:
            raise NotShareable("a removed piece came back")


def _same_piece(first, second):
    return (all(first[key] == second[key] for key in ("prototype", "hidden", "surface", "material", "traction", "kinds"))
            and all(_close(first[key], second[key], 0.01) for key in ("position", "scale"))
            and math.isclose((first["rotation"][0] - second["rotation"][0] + 180) % 360, 180, abs_tol=0.01)
            and _same_motion(first["motion"], second["motion"]) and _same_shape(first["shape"], second["shape"]))


def build(api, profile, converter):
    """Return one save with this player's stages, and why any stage is not in it."""
    server = api.server
    taken = {int(row["identity"]["stage_id_hash"], 16) for row in converter.installed}
    stages, skipped = [], {}
    for entry in server.list_stage_library():
        slug = entry["slug"]
        if server.stage_library_purpose(slug) != "user":
            continue
        path = server.stage_json_path_from_slug(slug)
        try:
            document = server.read_stage_json(path)
            if not converter.has(document):
                stages.append((path.stat().st_mtime_ns, slug, document, converter.convert(document)))
        except (OSError, ValueError) as error:
            skipped[slug] = str(error)
    parts = {"records": [], "motions": {}, "shapes": {}, "collision_kinds": {}, "catalog": [], "names": [], "music": [],
             "random_disabled": []}
    _add_game_saves(api, profile, converter, taken, stages, skipped, parts)
    bank = bytes(BANK)
    number = 0
    chosen = []
    # When a library is larger than one save, the newest stages go first.
    for _, slug, document, conversion in sorted(stages, key=lambda stage: stage[0], reverse=True):
        number += 1
        while number in taken:
            number += 1
        stage_hash = f"{number:08x}"
        records, *sparse = converter.encode(conversion, number)
        start = len(parts["records"])
        identity = converter.installed[conversion[0]]["identity"]
        music = _music(document)
        larger = {
            **parts, "records": parts["records"] + records,
            **{key: parts[key] | {start + index: value for index, value in table.items()}
               for key, table in zip(("motions", "shapes", "collision_kinds"), sparse)},
            "catalog": [*parts["catalog"], {
                "stage_id_hash": stage_hash, "package_stage_id_hash": identity["stage_id_hash"],
                "base": {"package_version": identity["package_version"], "package_sha1": identity["package_sha1"],
                         "identity_version": card.EDITOR_IDENTITY_VERSION}}],
            "names": [*parts["names"], {"stage_id_hash": stage_hash, "name": _name(document)}],
            "music": [*parts["music"], *([{"stage_id_hash": stage_hash, "mode": "playlist", "track_keys": music}] if music else [])],
        }
        try:
            bank = card._encoded_bank(bank_size=BANK, generation=1, next_catalog_id=number + 1,
                                      catalog_order=[row["stage_id_hash"] for row in larger["catalog"]], **larger)
        except card.CardFormatError:
            skipped[slug] = "there is no room for more stages"
            continue
        parts = larger
        chosen.append(slug)
    return (bank + bytes(BANK) if chosen else None), chosen, skipped


def _add_game_saves(api, profile, converter, taken, stages, skipped, parts):
    """Stages made in the game itself, and its choices for installed stages."""
    store = profile / native_library.STORES["local"]
    try:
        report, revision = native_library._read_store(profile, "local")
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        skipped[store.name] = str(error)
        return
    for entry in native_library._visible_stages(report):
        if not entry["records"]:
            continue
        label = f"{store.name}:{entry['stage_id_hash']}"
        try:
            document = native_library.saved_document(api, profile, "local", entry["stage_id_hash"], revision)
            stages.append((store.stat().st_mtime_ns, label, document, converter.convert(document)))
        except (OSError, ValueError, KeyError) as error:
            skipped[label] = str(error)
    installed = {f"{value:08x}" for value in taken}
    parts["random_disabled"] = [value for value in report["random_disabled"] if value in installed]
    for key in ("names", "music"):
        parts[key] = [row for row in report[key] if row["stage_id_hash"] in installed]


def _signature(server, profile):
    from native_stage_files import _compiler_identity
    files = [profile / "active-pack.txt", profile / native_library.STORES["local"], *server.STAGES_DIR.rglob("*.json")]
    rows = [(_compiler_identity(server.ROOT) + hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 0, 0)]
    for path in files:
        try:
            info = path.stat()
            rows.append((str(path), info.st_mtime_ns, info.st_size))
        except OSError:
            continue
    return hashlib.sha256(json.dumps(sorted(rows)).encode()).hexdigest()


class SharedLibrary:
    """Keeps the save for online play in step with the library."""

    def __init__(self, api, profile):
        self.api, self.profile = api, profile
        self.receipt = profile / "studio-cache" / "shared-online.txt"
        self.converter = self.pack = None
        try:
            self.signature = self.receipt.read_text()
        except OSError:
            self.signature = None

    def refresh(self):
        signature = _signature(self.api.server, self.profile)
        if signature == self.signature:
            return False
        pack = native_library._active_library(self.profile).parent
        if self.converter is None or pack != self.pack:
            self.converter, self.pack = Converter(self.api, pack), pack
        data, chosen, skipped = build(self.api, self.profile, self.converter)
        output = self.profile / FILENAME
        if data is None:
            output.unlink(missing_ok=True)
        elif not output.is_file() or output.read_bytes() != data:
            self.api.server.write_bytes_atomic(output, data)
        for slug, reason in skipped.items():
            print(f"Not shared online: {slug}: {reason}", flush=True)
        print(f"Shared online: {len(chosen)} stages", flush=True)
        self.signature = signature
        self.receipt.parent.mkdir(exist_ok=True)
        self.api.server.write_text_atomic(self.receipt, signature)
        return True

    def keep(self, ready, interval=1.0):
        while True:
            try:
                if ready():
                    self.refresh()
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
                print(f"Could not prepare stages for online play: {error}", flush=True)
                time.sleep(10)
            time.sleep(interval)


def start(api, profile, ready):
    threading.Thread(target=SharedLibrary(api, Path(profile)).keep, args=(ready,), daemon=True).start()
