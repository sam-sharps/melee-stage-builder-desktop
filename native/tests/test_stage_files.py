"""An edited stage is a few files over the installed disc, never a new disc."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def builder(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "stage-editor"))
    import native_stage_files

    recipe = tmp_path / "curated.sbrecipe"
    recipe.write_bytes(b"recipe")
    monkeypatch.setenv("MELEE_STAGE_BUILDER_CURATED_RECIPE", str(recipe))
    pack = tmp_path / "packs/abcdef"
    (pack / "library").mkdir(parents=True)
    monkeypatch.setattr(native_stage_files.native_library, "_active_library", lambda profile: pack / "library")
    built = []

    def compile_stage(server, profile, installed, recipe, slug, source, work, output):
        built.append((slug, source))
        if source == b"broken":
            raise ValueError("This stage has no floor.")
        (output / "catalog.json").write_text(json.dumps({"slug": slug}))

    monkeypatch.setattr(native_stage_files, "_compile", compile_stage)
    return SimpleNamespace(module=native_stage_files, server=SimpleNamespace(ROOT=ROOT), profile=tmp_path,
                           recipe=recipe, built=built, cache=tmp_path / "studio-cache/stages")


def test_each_revision_is_compiled_once(builder):
    def build(slug="one", source=b"a"):
        return builder.module.stage_files(builder.server, builder.profile, slug, source)

    first = build()
    assert build() == first and builder.built == [("one", b"a")]
    assert build(source=b"b") != first and build(slug="two") != first
    builder.recipe.write_bytes(b"a newer app")
    assert build() != first and len(builder.built) == 4
    with pytest.raises(ValueError, match="no floor"):
        build(source=b"broken")
    assert len(list(builder.cache.iterdir())) == 4  # A failure leaves nothing behind.


def test_cache_keeps_the_stages_used_last(builder, monkeypatch):
    monkeypatch.setattr(builder.module, "KEEP", 2)
    outputs = []
    for number in range(4):
        outputs.append(builder.module.stage_files(builder.server, builder.profile, "one", bytes([number])))
        os.utime(outputs[-1], (number, number))
    assert set(builder.cache.iterdir()) == set(outputs[2:])


def test_opening_the_library_prepares_the_stage_changed_last(builder, capsys):
    stages = {name: builder.profile / f"{name}.json" for name in ("old", "new")}
    for age, (name, path) in enumerate(stages.items()):
        path.write_bytes(name.encode())
        os.utime(path, (age, age))
    builder.server.list_stage_library = lambda: [{"slug": name} for name in stages]
    builder.server.stage_json_path_from_slug = stages.get
    builder.module.prepare_recent(builder.server, builder.profile)
    assert builder.built == [("new", b"new")]
    # Opening the stage is what reports a problem. The library itself still opens.
    stages["new"].write_bytes(b"broken")
    builder.module.prepare_recent(builder.server, builder.profile)
    assert "no floor" in capsys.readouterr().out


def test_engine_lays_stage_files_over_the_disc(tmp_path):
    compiler = shutil.which("c++") or shutil.which("g++")
    if not compiler:
        pytest.skip("C++20 compiler required for native overlay test")
    pc = ROOT / "engine-src/overlay/src/pc"
    headers = tmp_path / "include/aurora"
    headers.mkdir(parents=True)
    # Only the overlay calls are needed from Aurora's disc interface.
    (headers / "dvd.h").write_text("""#pragma once
#include <cstddef>
#include <cstdint>
extern "C" {
struct AuroraOverlayCallbacks {
    void* (*open)(void*);
    void (*close)(void*);
    int64_t (*read)(void*, uint8_t*, size_t);
    int64_t (*seek)(void*, int64_t, int32_t);
};
struct AuroraOverlayFile { const char* fileName; void* userData; size_t size; };
struct AuroraOverlayResult;
void aurora_dvd_overlay_callbacks(const AuroraOverlayCallbacks*);
void aurora_dvd_overlay_files(const AuroraOverlayFile*, size_t, AuroraOverlayResult*);
}
""")
    exe = tmp_path / "stage-files.exe"
    subprocess.run([compiler, "-std=c++20", "-I", str(pc), "-I", str(headers.parent),
                    str(Path(__file__).with_name("stage_files.cpp")), str(pc / "stage_files.cpp"), "-o", str(exe)], check=True)
    subprocess.run([str(exe), str(tmp_path)], check=True, timeout=10)
