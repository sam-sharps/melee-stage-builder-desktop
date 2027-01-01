"""How the stage builder places a piece's art, its animation and its reshaped edges."""
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT, ROOT / "stage-editor"):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
import native_base_snapshot
import runtime_palette_assets
import stage_actor_animation
import stage_patcher
from tools import verify_meta_stage_runtime


def platform(x, turn, motion=None, **more):
    return {"type": "battlefield_top_platform", "x": x, "y": 45, "width": 50, "height": 9, "rotation": turn,
            "dropThrough": True, **({"motion": motion} if motion else {}), **more}


@pytest.mark.parametrize("turn", (0, 20, -35))
def test_a_platform_is_drawn_where_players_stand(turn):
    """Both the one that moves and the one that stays, as the plain box of a platform without art of its own."""
    path = {"type": "linear", "period": 240, "phase": 0, "points": [{"x": -45, "y": 45}, {"x": 0, "y": 45}]}
    data, count = stage_patcher.append_custom_geometry_descriptor(
        runtime_palette_assets._empty_model_archive(), {"runtimeEditor": {"componentPolicy": "all_gameplay"},
                                                        "blocks": [platform(-45, turn, path, exactVisual=False),
                                                                   platform(45, turn, exactVisual=False)]},
        base_stage_id="editor_palette")
    assert count == 2

    def read(kind, at):
        return struct.unpack_from(">" + kind, data, 32 + at)
    groups, number = read("2I", 0x28)
    wrapper = read("I", read("I", groups + (number - 1) * 52)[0] + 8)[0]
    for x in (-45, 45):
        assert read("3f", wrapper + 0x2C)[:2] == (x, 45)
        art = read("I", wrapper + 8)[0]
        # The art undoes the turn of its wrapper, and its corners are turned instead.
        assert read("f", wrapper + 0x1C)[0] == pytest.approx(math.radians(turn))
        assert read("f", art + 0x1C)[0] == pytest.approx(-math.radians(turn))
        assert read("2f", art + 0x2C) == pytest.approx((0, 0), abs=1e-5)
        material, mesh = read("2I", read("I", art + 0x10)[0] + 8)
        # Nothing drawn before the box hides it (compare: always), and nothing behind it that is drawn later does.
        flags, compare = (data[32 + read("I", material + 0x14)[0] + at] for at in (0, 8))
        assert flags & 0x30 == 0x30 and compare == 7
        # Its own far faces would too, so they are not drawn: every face runs clockwise seen from outside.
        assert read("H", mesh + 12)[0] == 0x8000
        points = read("I", read("I", mesh + 8)[0] + 0x14)[0]
        c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
        corners = [read("2f", points + index * 12) for index in range(8)]
        assert max(y * c - x * s for x, y in corners) == pytest.approx(4.5, abs=1e-4)
        wrapper = read("I", wrapper + 12)[0]


def battlefield(folder):
    """Battlefield's file with one plain mesh on the joint of its top platform."""
    source = bytearray(0x1B000)
    for at, value in ((0x1A768 + 0x10, 0x1A800), (0x1A808, 0x1A840), (0x1A80C, 0x1A880), (0x1A888, 0x9588),
                      (0x1A88C, 0x00000001), (0x1A890, 0x1A8C0), (0x9588, 9), (0x958C, 2), (0x95A0, 0xFF)):
        struct.pack_into(">I", source, at, value)
    struct.pack_into(">I", source, 0x959C, 0x380)
    (folder / "GrNBa.dat").write_bytes(struct.pack(">5I", 32 + len(source), len(source), 0, 0, 0) + bytes(12) + source)
    return str(folder)


@pytest.mark.parametrize("wrapped", (True, False))
def test_a_platform_keeps_its_art_when_something_moves(tmp_path, wrapped):
    """Only the one that moves without a wrapper is a box: the game would undo the turn and size of its art."""
    path = {"type": "linear", "period": 240, "phase": 0, "points": [{"x": -45, "y": 45}, {"x": 0, "y": 45}]}
    stage = {"blocks": [platform(-45, 20, path), platform(45, 20)],
             **({"runtimeEditor": {"componentPolicy": "all_gameplay"}} if wrapped else {})}
    data, _ = stage_patcher.append_custom_geometry_descriptor(
        runtime_palette_assets._empty_model_archive(), stage, blocks_dir=battlefield(tmp_path),
        base_stage_id="editor_palette" if wrapped else "dream_land")

    def read(kind, at):
        return struct.unpack_from(">" + kind, data, 32 + at)
    groups, number = read("2I", 0x28)
    piece = read("I", read("I", groups + (number - 1) * 52)[0] + 8)[0]
    sizes = []
    while piece:
        sizes.append(read("3f", (read("I", piece + 8)[0] if wrapped else piece) + 0x20))
        piece = read("I", piece + 12)[0]
    art = pytest.approx((50 / 47, 4.5, 1))
    assert sizes == [art if wrapped else (1, 1, 1), art]


def test_a_mesh_between_two_joints_is_frozen_only_when_it_is_used(tmp_path, monkeypatch):
    """Dream Land's flowers. The others in the file, and the file as others read it, stay as they are."""
    source = bytearray(0x200)
    struct.pack_into(">H", source, 0x100 + 12, 0x8000)
    struct.pack_into(">I", source, 0x140 + 20, 0x40)
    struct.pack_into(">H", source, 0x180 + 12, 0x2000)
    struct.pack_into(">I", source, 0x180 + 20, 0x40)
    path = tmp_path / "GrOp.dat"
    path.write_bytes(bytes(32) + source)
    frozen = []
    monkeypatch.setattr(native_base_snapshot, "bake_shared_joint_meshes",
                        lambda path, meshes: (frozen.append(meshes), (b"frozen", {}))[1])
    plain, flowers, skin = ({"pobjOffset": at} for at in ("0x00100", "0x00140", "0x00180"))
    assert stage_patcher._source_visual_bytes(path, [plain, skin]) == path.read_bytes() and not frozen
    assert stage_patcher._source_visual_bytes(path, [plain, flowers, flowers]) == b"frozen" and frozen == [[0x140]]


def test_dream_lands_terrain_has_its_flowers():
    import stage_components
    meshes = json.loads(stage_components.TERRAIN_SCENERY.read_text())
    flowers = {mesh["jobjOffset"] for mesh in meshes if mesh["bounds"]["bottom"] == -.75}
    assert flowers == {"0x036A8", "0x03768", "0x0E088", "0x0E148", "0x0E208"} and len(meshes) == 8


def test_an_actor_joins_a_stage_that_names_outside_parts(tmp_path):
    """Yoshi's Story is the one host file that does."""
    source = bytearray(0x69600)
    struct.pack_into(">I", source, 0x100, 0x110)
    struct.pack_into(">2I", source, 0x110, 5000, 0x120)
    struct.pack_into(">I", source, 0x120 + 12, 0x140)
    struct.pack_into(">I", source, 0x140 + 4, 0x69534)

    def archive(data, publics, externs):
        names = b"".join(name + b"\0" for name, _ in publics + externs)
        rows = b"".join(struct.pack(">2I", at, names.index(name)) for name, at in publics + externs)
        return struct.pack(">5I", 32 + len(data) + len(rows + names), len(data), 0, len(publics), len(externs)) + bytes(12) + data + rows + names
    path = tmp_path / "source.dat"
    path.write_bytes(archive(bytes(source), [(b"itemdata", 0x100)], []))
    stage = archive(bytes(64), [(b"map_head", 32)], [(b"outside_a", 4), (b"outside_b", 8)])
    data = stage_actor_animation.append_actor_animation(stage, "akaneia_hyrule64_tornado", path)
    size, relocations, publics, externs = struct.unpack_from(">4I", data, 4)
    table = 32 + size + relocations * 4
    names = data[table + (publics + externs) * 8:]
    rows = [(names[name:names.index(b"\0", name)], at) for at, name in struct.iter_unpack(">2I", data[table:table + (publics + externs) * 8])]
    assert (publics, externs, len(data)) == (2, 2, struct.unpack_from(">I", data)[0])
    assert rows == [(b"map_head", 32), (b"editor_actor_matanim", 64), (b"outside_a", 4), (b"outside_b", 8)]


SHAPE = {"points": [(0, 0, 0, 0), (1, 0, 1, 0), (1, 1, 1, 1), (0, 1, 0, 1), (.5, 1, .5, 1.5)],
         "triangles": [(0, 1, 2), (2, 4, 0), (4, 3, 0)]}
SPLIT = r"""
#include "grcustomshapecollision.h"
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char** argv)
{
    static const float points[5][4] = {{0, 0, 0, 0}, {1, 0, 1, 0}, {1, 1, 1, 1}, {0, 1, 0, 1}, {.5F, 1, .5F, 1.5F}};
    static const unsigned char triangles[3][3] = {{0, 1, 2}, {2, 4, 0}, {4, 3, 0}};
    static GrCustomEditShape shape;
    static GrCustomShapeCollisionSegment out[8];
    float v[4];
    int i, n;
    if (argc != 5) return 2;
    shape.point_count = 5; shape.triangle_count = 3;
    for (i = 0; i < 5; ++i) {
        shape.points[i].source_x = points[i][0]; shape.points[i].source_y = points[i][1];
        shape.points[i].target_x = points[i][2]; shape.points[i].target_y = points[i][3];
    }
    for (i = 0; i < 3; ++i) {
        shape.triangles[i].a = triangles[i][0]; shape.triangles[i].b = triangles[i][1]; shape.triangles[i].c = triangles[i][2];
    }
    for (i = 0; i < 4; ++i) v[i] = (float) atof(argv[i + 1]);
    n = grCustomShapeCollisionSplit(&shape, v[0], v[1], v[2], v[3], out, 8);
    for (i = 0; i < n; ++i) printf("%g %g %g %g\n", out[i].x0, out[i].y0, out[i].x1, out[i].y1);
    return n < 0;
}
"""


def test_an_edge_that_rounds_to_just_outside_the_cage_still_bends(tmp_path):
    """The corners of a turned platform do. The game and the check before it have to agree."""
    compiler = shutil.which("cc")
    if compiler is None:
        pytest.skip("A host C compiler is required")
    code = ROOT / "melee-decomp/src/melee/gr"
    (tmp_path / "split.c").write_text(SPLIT)
    subprocess.run([compiler, "-Wall", "-Wextra", "-Werror", "-I", code, tmp_path / "split.c", code / "grcustomshapecollision.c",
                    code / "grcustomeditshape.c", "-lm", "-o", tmp_path / "split"], check=True)

    def split(*edge):
        done = subprocess.run([tmp_path / "split", *map(str, edge)], capture_output=True, text=True)
        try:
            check = verify_meta_stage_runtime._shape_split_line(SHAPE, edge[:2], edge[2:])
        except ValueError:
            check = None
        assert done.returncode == (check is None)
        game = [[float(value) for value in line.split()] for line in done.stdout.splitlines()]
        assert game == [pytest.approx([part[key] for key in ("x0", "y0", "x1", "y1")], abs=1e-6) for part in check or ()]
        return game
    hill = [[0, 1, .5, 1.5], [.5, 1.5, 1, 1]]
    assert split(0, 1, 1, 1) == split(0, 1.0000004, 1.000002, 1.000001) == split(-.000002, 1, 1, 1) == hill
    assert split(0, 1.001, 1, 1) == []
