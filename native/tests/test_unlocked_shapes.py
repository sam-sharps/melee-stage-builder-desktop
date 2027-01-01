"""Reshaped pieces and forced surface types, written into a stage for Melee Unlocked."""
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT, ROOT / "stage-editor"):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
import unlocked_shapes as shapes
import unlocked_stage

FLOOR, CEILING, RIGHT, LEFT = 1, 2, 4, 8
LEDGE = 0x200
# A hill: the middle of the top edge pulled up by half the piece's height.
HILL = {"points": [(0, 0, 0, 0), (1, 0, 1, 0), (1, 1, 1, 1), (0, 1, 0, 1), (.5, 1, .5, 1.5)],
        "triangles": [(0, 1, 2), (2, 4, 0), (4, 3, 0)]}
FLAT = {"points": [(x, y, x, y) for x, y, *_ in HILL["points"]], "triangles": HILL["triangles"]}


def component(x=0, y=0, turn=0, motion=0xFFFF, flags=0x40, scale=(1, 1)):
    c = [0] * 21
    c[4], c[8], c[9], c[10], c[11], c[17], c[18] = flags, motion, x, y, turn, *scale
    return tuple(c)


def box(*extra, c=component()):
    """A solid 100 by 20, as the compiler writes it: floor, right wall, ceiling, left wall."""
    vertices = [(-50, 20), (50, 20), (50, 0), (-50, 0)]
    kinds = (FLOOR | LEDGE, RIGHT, CEILING, LEFT)
    lines = [(i, (i + 1) % 4, kind, 0, (i - 1) % 4, (i + 1) % 4, 0) for i, kind in enumerate(kinds)]
    return {"vertices": vertices, "lines": lines + list(extra), "components": [c]}


def bend(monkeypatch, package, shape=None, forced=()):
    monkeypatch.setattr(shapes, "_records", lambda data: ({}, dict(forced), []))
    bent = {}
    if shape:
        bent[0] = shapes._Cage(0, package["components"][0], shape, package["vertices"], package["lines"], [])
    shapes.bend_collision(package, b"", bent)
    points = package["vertices"]
    return [(points[line[0]], points[line[1]], line[2] & 15, line[4], line[5]) for line in package["lines"]]


def test_the_charts_match_the_ones_our_game_uses():
    subprocess.run([sys.executable, ROOT / "tools/generate_artwork_charts.py", "--check"], check=True)


def test_the_app_ships_what_the_exporter_reads():
    shipped = json.loads((ROOT / "tools/studio-workspace-files.json").read_text())["files"]
    assert {"stage-editor/unlocked_shapes.py", "stage-editor/components/artwork-charts.json",
            "tools/verify_meta_stage_runtime.py"} <= set(shipped)


def test_a_floor_becomes_two_slopes_that_stay_joined(monkeypatch):
    package = box()
    lines = bend(monkeypatch, package, HILL)
    assert lines == [((-50, 20), (0, 30), FLOOR, 4, 1), ((0, 30), (50, 20), FLOOR, 0, 2),
                     ((50, 20), (50, 0), RIGHT, 1, 3), ((50, 0), (-50, 0), CEILING, 2, 4),
                     ((-50, 0), (-50, 20), LEFT, 3, 0)]
    # Only the outer ends of the hill can be grabbed.
    assert package["inner_ends"][0] == [False, True] and package["inner_ends"][1] == [True, False]


def test_an_unmoved_cage_changes_nothing(monkeypatch):
    lines = bend(monkeypatch, box(), FLAT)
    assert [line[0] for line in lines] == [(-50, 20), (0, 20), (50, 20), (50, 0), (-50, 0)]
    assert [line[2] for line in lines] == [FLOOR, FLOOR, RIGHT, CEILING, LEFT]


def test_a_turned_and_resized_piece_bends_in_its_own_frame(monkeypatch):
    c = component(x=30, y=7, turn=90, scale=(2, .5))
    package = box(c=c)
    package["vertices"] = [(30 - y, 7 + x) for x, y in package["vertices"]]
    package["lines"] = [(*line[:2], kind, *line[3:]) for line, kind in zip(package["lines"], (LEFT, FLOOR, RIGHT, CEILING))]
    lines = bend(monkeypatch, package, HILL)
    assert lines[0][1] == pytest.approx((0, 7), abs=1e-4)
    assert [line[2] for line in lines] == [LEFT, LEFT, FLOOR, RIGHT, CEILING]


def test_a_moving_piece_keeps_its_own_origin(monkeypatch):
    still = bend(monkeypatch, box(), HILL)
    assert bend(monkeypatch, box(c=component(x=500, y=-40, motion=3)), HILL) == still


def test_a_slope_past_45_degrees_is_a_wall(monkeypatch):
    steep = json.loads(json.dumps(HILL))
    steep["points"][4][3] = 4
    assert [line[2] for line in bend(monkeypatch, box(), steep)[:2]] == [LEFT, RIGHT]


def test_a_base_keeps_the_sides_that_did_not_move(monkeypatch):
    """The underside of a stock base slopes, and what it counts as may not change while it stays where it is."""
    shape = {"points": [(0, 0, 0, 0), (1, 0, 3, 0), (1, 1, 1, 1), (0, 1, 0, 1)], "triangles": [(0, 1, 2), (0, 2, 3)]}

    def underside(flags):
        lines = [(0, 1, FLOOR, 0, 2, 1, 0), (1, 2, RIGHT, 0, 0, 2, 0), (2, 0, LEFT, 0, 1, 0, 0)]
        return bend(monkeypatch, {"vertices": [(-50, 20), (50, 20), (-50, 0)], "lines": lines,
                                  "components": [component(flags=flags)]}, shape)[1]
    assert underside(shapes.EDITOR_BASE)[:3] == ((50, 20), (-50, 0), RIGHT)
    assert underside(0)[2] == FLOOR


def test_a_forced_ceiling_turns_round_and_lets_go(monkeypatch):
    package = box()
    lines = bend(monkeypatch, package, forced={0: CEILING})
    assert lines[0] == ((50, 20), (-50, 20), CEILING, -1, -1)
    # The walls no longer meet it end to start.
    assert lines[1][3] == -1 and lines[3][4] == -1
    assert lines[2][3:] == (1, 3)


def test_a_forced_floor_on_a_hill_keeps_its_ledges_outside(monkeypatch):
    package = box()
    lines = bend(monkeypatch, package, HILL, {0: CEILING})
    assert lines[:2] == [((0, 30), (-50, 20), CEILING, 1, -1), ((50, 20), (0, 30), CEILING, -1, 0)]
    assert package["inner_ends"][0] == [True, False] and package["inner_ends"][1] == [False, True]


def test_surfaces_with_no_length_are_left_out(monkeypatch):
    package = box()
    lines = package["lines"]
    package["vertices"].append((50, 20))
    # Between the floor and the right wall.
    lines.append((1, 4, FLOOR, 0, 0, 1, 0))
    lines[0] = (*lines[0][:5], 4, 0)
    lines[1] = (*lines[1][:4], 4, 2, 0)
    assert bend(monkeypatch, package, HILL) == bend(monkeypatch, box(), HILL)


# ------------------------------------------------------------------- the art

def art(corners=((-50, 0), (50, 0), (50, 20), (-50, 20)), frozen=False):
    """An archive with one piece: a joint at (10, 5), and under it a plate seen from the front.

    A frozen one still names a matrix at every corner, like Dream Land's flowers."""
    data, pointers = bytearray(0x400), []

    def pointer(at, to):
        struct.pack_into(">I", data, at, to)
        pointers.append(at)

    pointer(0x08, 0x40)                                  # map_head: the groups
    pointer(0x40, 0x80)                                  # the group's root
    for joint, move in ((0x80, (0, 0, 0)), (0xC0, (10, 5, 0)), (0x100, (0, 0, 0))):
        struct.pack_into(">9f", data, joint + 20, 0, 0, 0, 1, 1, 1, *move)
    pointer(0x88, 0xC0)
    pointer(0xC8, 0x100)
    pointer(0x110, 0x140)                                # joint, group, mesh
    pointer(0x14C, 0x160)
    pointer(0x168, 0x180)
    pointer(0x170, 0x200)
    struct.pack_into(">H", data, 0x16E, 1)
    if frozen:
        struct.pack_into(">4I", data, 0x180, 0, 1, 0, 0)
    for i, (name, count, kind, size, at) in enumerate(((9, 1, 4, 12, 0x220), (10, 0, 4, 12, 0x260),
                                                       (13, 1, 4, 8, 0x280)), frozen):
        struct.pack_into(">4IBBHI", data, 0x180 + i * 24, name, 2, count, kind, 0, 0, size, 0)
        pointer(0x180 + i * 24 + 20, at)
    struct.pack_into(">I", data, 0x180 + 72 + 24 * frozen, 255)
    data[0x200:0x203] = struct.pack(">BH", 0x80, 4)
    for i, (x, y, *z) in enumerate(corners):
        corner = bytes((0, i, 0, i))[not frozen:]
        data[0x203 + i * len(corner):0x203 + (i + 1) * len(corner)] = corner
        struct.pack_into(">3f", data, 0x220 + i * 12, x, y, *(z or [3]))
        struct.pack_into(">2f", data, 0x280 + i * 8, (x + 50) / 100, y / 20)
    struct.pack_into(">3f", data, 0x260, 0, 0.6, 0.8)
    names = b"map_head\0"
    body = bytes(data) + struct.pack(f">{len(pointers)}I", *sorted(pointers)) + struct.pack(">II", 0, 0) + names
    return struct.pack(">5I", 32 + len(body), len(data), len(pointers), 1, 0) + bytes(12) + body


def bent_mesh(shape, **more):
    package = box(c=component(x=10, y=5))
    package["vertices"] = [(x + 10, y + 5) for x, y in package["vertices"]]
    cage = shapes._Cage(0, package["components"][0], shape, package["vertices"], package["lines"], [])
    compiled = SimpleNamespace(summary={"components": [{"prototype_id": "a_test_piece"}]})
    after = shapes._Archive(shapes.bend_art(art(**more), package, compiled, {0: cage}))
    at = after.u32(after.u32(0x110) + 12)
    plain = SimpleNamespace(low=(0, 0), size=(1, 1))
    return cage, shapes._Mesh(after, at, [[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]], plain)


def test_art_is_cut_where_the_cage_folds_and_follows_it():
    cage, mesh = bent_mesh(HILL)
    corners = {(round(v[2], 2), round(v[3], 2), round(v[4], 2)) for v in mesh.vertices}
    assert {(-50, 0, 3), (50, 0, 3), (50, 20, 3), (-50, 20, 3), (0, 30, 3)} <= corners
    area = 0
    for code, run in mesh.runs:
        for triangle in shapes._triangles(code, len(run)):
            a, b, c = (mesh.vertices[run[i]] for i in triangle)
            area += ((b[2] - a[2]) * (c[3] - a[3]) - (b[3] - a[3]) * (c[2] - a[2])) / 2
            middle = [sum(v[k] for v in (a, b, c)) / 3 for k in range(2, 10)]
            # The picture says where this place was before, the cage where it belongs now.
            u, v = middle[6:8]
            for s, t, (p, q, r, d, e, f) in cage.split((u, v), (u, v + 1e-6))[:1]:
                assert middle[0] == pytest.approx((p * u + q * v + r) * 100 - 50, abs=.01)
                assert middle[1] == pytest.approx((d * u + e * v + f) * 20, abs=.01)
    assert area == pytest.approx(100 * 20 + 100 * 10 / 2, abs=.1)


def test_a_frozen_mesh_is_cut_like_any_other():
    _, mesh = bent_mesh(HILL, frozen=True)
    (start, _), matrix = mesh.slices[0], mesh.attributes[0]
    assert matrix[:2] == (0, 1) and {vertex[start] for vertex in mesh.vertices} == {0}
    assert len(mesh.vertices) == len(bent_mesh(HILL)[1].vertices)


@pytest.mark.parametrize("left, right", ((0, 0), (2.2e-5, -1e-5), (-1e-5, 2.2e-5), (3e-5, 3e-5), (-3e-5, 3e-5)))
def test_a_top_face_that_rounds_to_just_outside_the_cage_stays(left, right):
    """A turned platform's does, and it is seen exactly from its side."""
    top = ((-50, 20 + left, 0), (50, 20 + right, 0), (50, 20 + right, 9), (-50, 20 + left, 9))
    _, mesh = bent_mesh(HILL, corners=top)
    area = 0
    for code, run in mesh.runs:
        for triangle in shapes._triangles(code, len(run)):
            a, b, c = (mesh.vertices[run[i]] for i in triangle)
            area += abs((b[2] - a[2]) * (c[4] - a[4]) - (b[4] - a[4]) * (c[2] - a[2])) / 2
    assert area == pytest.approx(100 * 9, abs=.1)
    assert max(vertex[3] for vertex in mesh.vertices) == pytest.approx(30, abs=.01)


def test_a_platform_that_slopes_away_at_its_ends_still_does():
    """Battlefield's do: their art is below the floor there, on the disc as well."""
    c = component(x=10, y=5)
    package = {"vertices": [(-40, 15), (60, 15)], "lines": [(0, 1, FLOOR, 0, -1, -1, 0)], "components": [c]}
    cage = shapes._Cage(0, c, HILL, package["vertices"], package["lines"], [(0, 0, 0, 0, 100, 20)])
    compiled = SimpleNamespace(summary={"components": [{"prototype_id": "battlefield_top_platform"}]})
    plate = art(((-50, -10), (50, -10), (46, 10), (-46, 10)))
    after = shapes._Archive(shapes.bend_art(plate, package, compiled, {0: cage}))
    plain = SimpleNamespace(low=(0, 0), size=(1, 1))
    mesh = shapes._Mesh(after, after.u32(after.u32(0x110) + 12), [[[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]]], plain)
    assert [part[:2] for part in cage.bend(package["vertices"], package["lines"][0])] == [
        [(-40, 15), (10, 25)], [(10, 25), (60, 15)]]
    corners = {(round(v[2], 2), round(v[3], 2)) for v in mesh.vertices}
    # On the floor up to where the slopes begin, and as far below it at the very ends as before.
    assert {(-46, 10.8), (0, 20), (46, 10.8), (-50, -10), (50, -10)} <= corners
    assert all(y <= 20 - abs(x) / 5 + .01 for x, y in corners)


def test_shading_follows_the_new_slopes():
    _, mesh = bent_mesh(HILL)
    lengths = {round(math.hypot(*v[5:8]), 2) for v in mesh.vertices}
    assert lengths == {1.0}
    # The left slope climbs 10 over 50, so what faced up now leans left.
    slope = next(v for v in mesh.vertices if v[2] == -50 and v[3] == 20)
    assert slope[5] < -.05 and slope[7] > .7


def test_art_that_stays_put_is_not_cut():
    _, mesh = bent_mesh(FLAT)
    assert sum(len(run) for _, run in mesh.runs) <= 12
    assert {(v[2], v[3]) for v in mesh.vertices} <= {(-50, 0), (50, 0), (50, 20), (-50, 20), (0, 20)}


def test_a_mesh_past_the_formats_limits_is_refused(monkeypatch):
    monkeypatch.setattr(shapes, "MOST", 3)
    with pytest.raises(ValueError, match="too much art"):
        bent_mesh(HILL)


def test_a_piece_with_no_size_cannot_be_reshaped():
    package = box()
    with pytest.raises(ValueError, match="no size"):
        shapes._Cage(0, package["components"][0], HILL, [(0, 0)] * 4, package["lines"], [])


@pytest.mark.parametrize("base, bound", (("battlefield", 0), ("dream_land", 0), ("final_destination", 1),
                                         ("yoshis_story", 1), ("fountain_of_dreams", 3)))
def test_surfaces_stay_out_of_the_groups_the_host_moves(base, bound):
    """Those groups follow the host's own scenery (the GrJoint tables of grlast.c and grizumi.c, and the one in
    GrSt.dat). A base that is moved would move its surfaces a second time."""
    package = box(c=component(x=40, y=30))
    package["lines"] = [(*line, 0) for line in package["lines"]]
    first = unlocked_stage.STATIC_JOINT.get(base, 0)
    collision = unlocked_stage._collision(package, first)
    assert first == bound and {line["joint"] for line in collision["lines"]} == {bound}
    assert all(joint == bytes(len(joint)) for joint in collision["joints"][:bound])


def test_a_stage_that_is_too_big_says_so(monkeypatch):
    import random
    monkeypatch.setattr(unlocked_stage, "build_payload",
                        lambda *_: (random.Random(1).randbytes(1_600_000), b"", "battlefield"))
    with pytest.raises(unlocked_stage.UnlockedStageError, match="too big for Melee Unlocked"):
        unlocked_stage.stage_json({"name": "Big"}, None)


def test_scenery_of_its_own_is_shown_without_a_moving_piece():
    package = {"components": [], "spawns": [], "respawns": [], "motions": [], "motion_points": []}
    rows = unlocked_stage._runtime(package, {"joint_of": {}, "lines": []}, {"blocks": []}, [], range(6, 8))
    assert rows[:3] == bytes([2, 6, 7])
