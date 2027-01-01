"""Save a stage for Melee Unlocked's studio stage patch.

The game builds the stage in memory from the player's own disc. The file only
says which parts of which disc files to copy, plus the few bytes that are new,
so a stage made from Melee's own pieces is a few KB and holds no game art.
The reader is sourceport/game/mexstages/studio/ in the Melee Unlocked patch;
its README describes the format.
"""
from __future__ import annotations

import base64
from functools import lru_cache
import io
import json
import math
from pathlib import Path
import struct
import zipfile
import zlib

import unlocked_shapes

MAGIC = b"MSBS"
VERSION = 1
HOSTS = {"battlefield": 31, "final_destination": 32, "dream_land": 28,
         "yoshis_story": 8, "fountain_of_dreams": 2}
HOST_FILES = {"battlefield": "GrNBa.dat", "final_destination": "GrNLa.dat", "dream_land": "GrOp.dat",
              "yoshis_story": "GrSt.dat", "fountain_of_dreams": "GrIz.dat"}
# The stage's own code binds these collision groups to its scenery, so custom
# collision starts after them (stage_patcher's runtime joint layouts).
STATIC_JOINT = {"final_destination": 1, "yoshis_story": 1, "fountain_of_dreams": 3}
NONE = 0xFFFF
FLOOR, CEILING, RIGHT_WALL, LEFT_WALL = 1, 2, 4, 8
KINDS = (FLOOR, CEILING, RIGHT_WALL, LEFT_WALL)
LEDGE, EMPTY = 0x200, 0x80
SURFACE_NO_TECH, SURFACE_NO_LEFT_LEDGE, SURFACE_NO_RIGHT_LEDGE = 1, 2, 4
# What the game's own reader accepts.
MAX_ARCHIVE = 4 << 20
MAX_FILE = 2_000_000
ACTORS = {"dream_land_whispy": 1, "akaneia_hyrule64_tornado": 2}


class UnlockedStageError(ValueError):
    """The stage uses something Melee Unlocked cannot play; the text is for the player."""


# --------------------------------------------------------------- the disc

class Disc:
    def __init__(self, path):
        self.path = Path(path)
        with self.path.open("rb") as handle:
            handle.seek(0x424)
            offset, size = struct.unpack(">II", handle.read(8))
            handle.seek(offset)
            table = handle.read(size)
        count = struct.unpack_from(">I", table, 8)[0]
        self.files = {}
        for index in range(1, count):
            name, start, length = struct.unpack_from(">III", table, index * 12)
            if name >> 24:
                continue
            at = count * 12 + (name & 0xFFFFFF)
            self.files[table[at:table.index(0, at)].decode("shift_jis")] = start, length

    @lru_cache(maxsize=8)
    def read(self, name):
        start, length = self.files[name]
        with self.path.open("rb") as handle:
            handle.seek(start)
            return handle.read(length)


# ------------------------------------------------------------ copy + insert

GRAM = 16


def _index(sources):
    grams = {}
    for number, source in enumerate(sources):
        for at in range(0, len(source) - GRAM, 4):
            gram = source[at:at + GRAM]
            found = grams.setdefault(gram, [])
            if len(found) < 6:
                found.append((number, at))
    return grams


def _match(data, at, source, offset):
    limit = min(len(data) - at, len(source) - offset)
    length, step = 0, 4096
    while length < limit:
        size = min(step, limit - length)
        if data[at + length:at + length + size] == source[offset + length:offset + length + size]:
            length += size
        elif size == 1:
            break
        else:
            step = max(1, size // 8)
    return length


def make_delta(data, sources):
    """[(literal bytes, source, offset, length)]; the last entry may copy nothing."""
    grams = _index(sources)
    ops, literal, at = [], bytearray(), 0
    shift = [0] * len(sources)
    last = 0
    while at < len(data):
        best = (0, 0, 0)
        # Staying in step with the last copy costs almost nothing to store, and
        # a stage is mostly its template with small patches.
        offset = at + shift[last]
        if 0 <= offset < len(sources[last]):
            length = _match(data, at, sources[last], offset)
            if length >= 8:
                best = length + 12, last, offset
        if at % 4 == 0 and best[0] < 512:
            gram = data[at:at + GRAM]
            if gram.count(gram[:1]) != len(gram):
                for number, offset in grams.get(gram, ()):
                    length = _match(data, at, sources[number], offset)
                    if length > best[0]:
                        best = length, number, offset
        if best[0] < 16:
            literal.append(data[at])
            at += 1
            continue
        _, last, offset = best
        length = _match(data, at, sources[last], offset)
        ops.append((bytes(literal), last, offset, length))
        literal.clear()
        shift[last] = offset - at
        at += length
    if literal:
        ops.append((bytes(literal), 0, 0, 0))
    return ops


def _varint(value):
    out = bytearray()
    while value > 127:
        out.append(value & 127 | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def encode_delta(data, sources):
    ops = make_delta(data, sources)
    table, literals, shift, at = bytearray(_varint(len(ops))), bytearray(), [0] * len(sources), 0
    for literal, source, offset, length in ops:
        literals += literal
        at += len(literal)
        table += _varint(len(literal)) + _varint(length)
        if length:
            change = offset - at - shift[source]
            shift[source] = offset - at
            table += bytes([source]) + _varint(change * 2 if change >= 0 else -change * 2 - 1)
            at += length
    return bytes(table) + _varint(len(literals)) + bytes(literals)


# --------------------------------------------------------------- the package

def _package(compiled):
    data = compiled.package
    header = struct.unpack_from(">4sHHI12H12I", data)
    counts, sections = header[4:16], header[16:28]
    component = struct.Struct(">IIIHHHHHHfffIHHIIffHH")
    return {
        "components": [component.unpack_from(data, sections[1] + i * 64) for i in range(counts[0])],
        "vertices": [struct.unpack_from(">ff", data, sections[3] + i * 8) for i in range(counts[2])],
        "lines": [struct.unpack_from(">HHHHhhHH", data, sections[4] + i * 16) for i in range(counts[3])],
        "motions": [struct.unpack_from(">HHHHffffHHI", data, sections[5] + i * 32) for i in range(counts[4])],
        "motion_points": [struct.unpack_from(">ff", data, sections[6] + i * 8) for i in range(counts[5])],
        "spawns": [struct.unpack_from(">ff", data, sections[7] + i * 8) for i in range(counts[6])],
        "respawns": [struct.unpack_from(">ff", data, sections[8] + i * 8) for i in range(counts[7])],
    }


def _collision(package, static_joint):
    """The stage's collision as groups the game's loader understands: everything
    that stands still in one, and one more for each moving piece."""
    moving = [i for i, c in enumerate(package["components"]) if c[8] != NONE and c[7]]
    joint_of = {component: static_joint + 1 + n for n, component in enumerate(moving)}
    pieces, place_of = [], {}
    for index, line in enumerate(package["lines"]):
        v0, v1, high, low, before, after, component, _ = line
        a, b = package["vertices"][v0], package["vertices"][v1]
        if component in joint_of:
            x, y = package["components"][component][9:11]
            a, b = (a[0] + x, a[1] + y), (b[0] + x, b[1] + y)
        if high & EMPTY or a == b:
            continue
        kind = high & 15
        if kind not in KINDS:
            raise UnlockedStageError("This stage has a surface with no direction.")
        place_of[index] = len(pieces)
        pieces.append({"a": a, "b": b, "kind": kind, "high": high, "low": low, "line": index,
                       "joint": joint_of.get(component, static_joint), "component": component,
                       "before": before, "after": after})
    order = sorted(range(len(pieces)), key=lambda i: (KINDS.index(pieces[i]["kind"]), pieces[i]["joint"]))
    new_place = {old: new for new, old in enumerate(order)}
    place = {line: new_place[old] for line, old in place_of.items()}
    count = static_joint + 1 + len(moving)
    vertices, starts = [], []
    for joint in range(count):
        starts.append(len(vertices))
        seen = {}
        for piece in pieces:
            if piece["joint"] == joint:
                piece["v"] = []
                for point in (piece["a"], piece["b"]):
                    if point not in seen:
                        seen[point] = len(vertices)
                        vertices.append(point)
                    piece["v"].append(seen[point])
    lines = [pieces[i] for i in order]
    records = [struct.pack(">HHhhhhHH", *line["v"], place.get(line["before"], -1), place.get(line["after"], -1),
                           -1, -1, line["high"], line["low"]) for line in lines]

    def ranges(joint=None):
        out = []
        for kind in KINDS:
            found = [i for i, line in enumerate(lines) if line["kind"] == kind and joint in (None, line["joint"])]
            out += [found[0] if found else 0, len(found)]
        return out + [0, 0]

    joints = []
    for joint, start in enumerate(starts):
        own = vertices[start:starts[joint + 1] if joint + 1 < count else None]
        bounds = ((min(x for x, _ in own) - 8, min(y for _, y in own) - 8,
                   max(x for x, _ in own) + 8, max(y for _, y in own) + 8) if own else (0, 0, 0, 0))
        joints.append(struct.pack(">10h4fhh", *ranges(joint), *bounds, start, len(own)))
    if not lines or len(vertices) > 2000 or len(lines) > 1500 or count > 200:
        raise UnlockedStageError("This stage has too many surfaces for Melee Unlocked.")
    return {"vertices": vertices, "records": records, "joints": joints, "ranges": ranges(),
            "lines": lines, "joint_of": joint_of}


# --------------------------------------------------------------- the archive

def _roots(data):
    _, size, relocations, publics, externs = struct.unpack_from(">5I", data)
    table = 0x20 + size + 4 * relocations
    strings = table + 8 * (publics + externs)
    result = {}
    for index in range(publics):
        offset, name = struct.unpack_from(">II", data, table + 8 * index)
        result[data[strings + name:data.index(b"\0", strings + name)].decode("ascii")] = offset
    return result


def replace_collision(data, collision):
    """Point the archive's coll_data at new arrays added to the end of its data."""
    size, count = struct.unpack_from(">II", data, 4)
    at = 0x20 + _roots(data)["coll_data"]
    body = bytearray(data[:0x20 + size])
    body += bytes(-len(body) % 32)
    places = []
    for part in (b"".join(struct.pack(">ff", *v) for v in collision["vertices"]),
                 b"".join(collision["records"]), b"".join(collision["joints"])):
        places.append(len(body) - 0x20)
        body += part + bytes(-len(part) % 4)
    struct.pack_into(">IiIi10hIi", body, at, places[0], len(collision["vertices"]), places[1],
                     len(collision["records"]), *collision["ranges"], places[2], len(collision["joints"]))
    relocations = set(struct.unpack_from(f">{count}I", data, 0x20 + size))
    relocations |= {at - 0x20, at - 0x20 + 8, at - 0x20 + 36}
    tail = data[0x20 + size + 4 * count:]
    body += bytes(-len(body) % 4)
    struct.pack_into(">III", body, 0, len(body) + 4 * len(relocations) + len(tail), len(body) - 0x20, len(relocations))
    return bytes(body) + b"".join(struct.pack(">I", r) for r in sorted(relocations)) + tail


# --------------------------------------------------------------- the runtime

def _map_count(archive):
    return struct.unpack_from(">I", archive, 0x20 + _roots(archive)["map_head"] + 12)[0]


def _runtime(package, collision, stage, music, added=()):
    """added: the scenery groups that the host's own file does not have. Its code shows only its own."""
    components = package["components"]
    out = bytearray()
    maps = sorted({c[19] for c in components if c[19] != NONE and c[4] & 0x40} | set(added))
    if any(m > 63 for m in maps):
        raise UnlockedStageError("This stage has too many scenery groups for Melee Unlocked.")
    out += bytes([len(maps), *maps])
    for points in (package["spawns"][:4], package["respawns"][:4]):
        out.append(len(points))
        for point in points:
            out += struct.pack(">ff", *point)
    motions = []
    for component, kind, period, phase, sx, sy, ex, ey, start, count, _ in package["motions"]:
        c = components[component]
        x, y = c[9:11]
        points = package["motion_points"][start:start + count] if kind == 2 else []
        motions.append(struct.pack(">HBHBHHffffB", collision["joint_of"].get(component, NONE),
                                   c[19] if c[19] != NONE else 255, c[20], kind, period, phase,
                                   sx - x, sy - y, ex - x, ey - y, len(points))
                       + b"".join(struct.pack(">ff", px - x, py - y) for px, py in points))
    out += bytes([len(motions)]) + b"".join(motions)
    blocks = [block for block in stage["blocks"] if not block.get("_runtimeEditorPalette")]
    surfaces = []
    for index, line in enumerate(collision["lines"]):
        if line["component"] == NONE:
            continue
        c = components[line["component"]]
        flags = SURFACE_NO_TECH if c[4] & 0x20 else 0
        if line["kind"] == FLOOR and line["low"] & LEDGE:
            left, right = package["inner_ends"].get(line["line"], (False, False))
            flags |= SURFACE_NO_LEFT_LEDGE * left | SURFACE_NO_RIGHT_LEDGE * right
        traction = c[14]
        if flags or traction:
            surfaces.append(struct.pack(">HBB", index, traction, flags))
    out += struct.pack(">H", len(surfaces)) + b"".join(surfaces)
    actors = []
    for index, block in enumerate(blocks):
        kind = ACTORS.get((block.get("component") or {}).get("definitionId"))
        if kind:
            c = components[index]
            motion = next((n for n, m in enumerate(package["motions"]) if m[0] == index), 255)
            actors.append(struct.pack(">BBHBfffff", kind, c[19], c[20], motion, c[9], c[10], c[11],
                                      math.copysign(float(block.get("width") or 0), c[17]),
                                      float(block.get("height") or 0)))
    out += bytes([len(actors)]) + b"".join(actors)
    out.append(len(music))
    for track, weight in music:
        out += struct.pack(">HB", track, weight)
    return bytes(out)


# --------------------------------------------------------------- the file

def compile_stage(document):
    """The document as (stage, compiled package, retail-format stage archive)."""
    import stage_builder
    import stage_patcher
    from tools import meta_stage_compiler
    document = {**document, "runtimeEditor": {**(document.get("runtimeEditor") or {}), "palette": []}}
    stage = stage_builder.normalize_stage_def(stage_patcher.prepare_runtime_editor_stage(document))
    return stage, meta_stage_compiler.compile_stage(stage), stage_builder.build_single_stage_dat(stage)


def _source_names(disc, compiled, base):
    names = [HOST_FILES[base]]
    for component in compiled.summary["components"]:
        source = component.get("source")
        names.append((source.get("file") if isinstance(source, dict) else None) or "")
    for visual in compiled.summary["visuals"]:
        names.append(visual.get("model_asset") or "")
    names += HOST_FILES.values()
    return [name for name in dict.fromkeys(Path(name).name for name in names) if name in disc.files]


def music_rows(playlist):
    """[(track, 1..255)], from [(track, weight)]. The odds stay the same."""
    odds = {}
    for track, weight in playlist:
        odds[track] = odds.get(track, 0) + weight
    top = max(odds.values(), default=0)
    return [(track, weight if top <= 255 else max(1, round(weight * 255 / top))) for track, weight in odds.items()]


def listed_tracks(path):
    """The tracks a .sbstage lists. A stage of the game's own editor has none."""
    try:
        with zipfile.ZipFile(path) as archive:
            with archive.open("stage.json") as file:
                stage = json.loads(file.read(MAX_FILE))
    except (zipfile.BadZipFile, KeyError, ValueError, RuntimeError, EOFError, zlib.error):
        return []  # nor does the game read it
    if not isinstance(stage, dict) or stage.get("format") != "studio":
        return []
    try:
        data = zlib.decompressobj(-15).decompress(base64.b64decode(stage["data"]), MAX_ARCHIVE)
        at = 16

        def count(size):
            nonlocal at
            at += size
            return int.from_bytes(data[at - size:at], "big")

        def varint():
            nonlocal at
            value = shift = 0
            while True:
                byte = data[at + shift // 7]
                value |= (byte & 127) << shift
                shift += 7
                if byte < 128:
                    at += shift // 7
                    return value
                if shift > 28:
                    raise ValueError
        for _ in range(count(1)):
            at += data[at] + 9
        steps = varint()
        if steps > 1 << 17:
            raise ValueError
        for _ in range(steps):
            varint()
            if varint():
                at += 1
                varint()
        new = varint()
        at += new
        at += data[at] + 1  # map objects
        for _ in range(2):  # spawn points and respawn points
            at += data[at] * 8 + 1
        for _ in range(count(1)):  # moving pieces
            at += 27 + data[at + 26] * 8
        for size, each in ((2, 4), (1, 25)):  # surfaces and hazards
            number = count(size)
            at += number * each
        rows = list(struct.iter_unpack(">HB", data[at + 1:]))
        if len(rows) != data[at]:
            raise ValueError
        return [track for track, _ in rows]
    except (KeyError, IndexError, TypeError, ValueError, struct.error, zlib.error):
        raise UnlockedStageError(f"{Path(path).name} could not be read.") from None


def build_payload(document, disc, music=()):
    stage, compiled, archive = compile_stage(document)
    base = compiled.summary["stage"]["base_template"]
    if base not in HOSTS:
        raise UnlockedStageError("Melee Unlocked has no stage to host this one.")
    package = _package(compiled)
    bent = unlocked_shapes.cages(package, compiled.package)
    archive = unlocked_shapes.bend_art(archive, package, compiled, bent)
    unlocked_shapes.bend_collision(package, compiled.package, bent)
    collision = _collision(package, STATIC_JOINT.get(base, 0))
    archive = replace_collision(archive, collision)
    if len(archive) > MAX_ARCHIVE:
        raise UnlockedStageError(unlocked_shapes.TOO_MUCH_ART)
    names = _source_names(disc, compiled, base)
    # Files that add nothing cost the game a read, so only the used ones stay.
    used = sorted({source for _, source, _, length in make_delta(archive, [disc.read(n) for n in names]) if length})
    names = [names[i] for i in used]
    sources = [disc.read(name) for name in names]
    head = MAGIC + struct.pack(">HBBII", VERSION, HOSTS[base], 0, len(archive), zlib.crc32(archive))
    head += bytes([len(names)])
    for name, source in zip(names, sources):
        head += bytes([len(name)]) + name.encode("ascii") + struct.pack(">II", len(source), zlib.crc32(source))
    added = range(_map_count(disc.read(HOST_FILES[base])), _map_count(archive))
    return head + encode_delta(archive, sources) + _runtime(package, collision, stage, music, added), archive, base


def stage_json(document, disc, music=()):
    payload, _, base = build_payload(document, disc, music)
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    packed = packer.compress(payload) + packer.flush()
    data = json.dumps({"format": "studio", "version": VERSION, "name": str(document.get("name") or "Stage")[:32],
                       "host": HOSTS[base], "size": len(payload),
                       "data": base64.b64encode(packed).decode("ascii")}, separators=(",", ":")).encode("utf-8")
    if len(data) >= MAX_FILE:
        raise UnlockedStageError("This stage is too big for Melee Unlocked. Use fewer pieces, "
                                 "or fewer points in the reshaped ones.")
    return data


def stage_file(document, disc, music=()):
    """A .sbstage: a stored zip holding stage.json. music: what music_rows() gives."""
    data = stage_json(document, disc, music)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(zipfile.ZipInfo("stage.json", (2000, 1, 1, 0, 0, 0)), data)
    return out.getvalue()
