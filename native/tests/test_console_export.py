"""Export a selection and download the generated disc without changing local play."""
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


def test_save_console_iso_serves_the_export_and_preserves_local_play(tmp_path, monkeypatch):
    editor = Path(__file__).resolve().parents[2] / "stage-editor"
    monkeypatch.syspath_prepend(str(editor))
    monkeypatch.setenv("MELEE_USER_DIR", str(tmp_path))
    monkeypatch.setenv("MELEE_STAGE_BUILDER_RECIPE", str(tmp_path / "stock.sbrecipe"))
    import native_library
    import web_api

    pointer = tmp_path / "active-pack.txt"
    pointer.write_text("packs/current-selection\n")
    disc = b"independent console export"

    def compile_selection(server, payload, profile, output, *, curated_preset, console):
        assert console
        assert payload["options"]["external_stage_ids"] == ["terminal_gerudo_valley"]
        output.mkdir()
        (output / "game.iso").write_bytes(disc)
        (output / "catalog.json").write_text(json.dumps({"templates": []}))
        (output / "pack.json").write_text(json.dumps({"files": {"game.iso": hashlib.sha256(disc).hexdigest()}}))

    monkeypatch.setattr(native_library, "compile_player_selection", compile_selection)
    phases = []
    server = SimpleNamespace(ROOT=tmp_path, SERVER_DIR=editor, build_progress=phases.append)
    payload = {"stages": [], "options": {"external_stage_ids": ["terminal_gerudo_valley"]}}
    result = native_library.build_player_pack(server, payload, tmp_path, activate=False)
    assert phases == ["building_console_iso", "adding_stage_photos", "finishing_console_iso"]
    handler = Mock(wfile=io.BytesIO())
    api = web_api.WebApi(server)
    assert api.dispatch(handler, "GET", result["console_iso_url"])
    handler.send_response.assert_called_once_with(200)
    handler.send_header.assert_any_call("Content-Disposition", 'attachment; filename="Melee Stage Builder.iso"')
    handler.send_header.assert_any_call("Content-Length", str(len(disc)))
    assert handler.wfile.getvalue() == disc
    assert pointer.read_text() == "packs/current-selection\n"


def test_console_recipe_is_independent_of_desktop_and_shared_pack(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "stage-editor"))
    from tools import prepare_curated_pack
    import native_library
    from console_stage_photos import recipe_for_export

    desktop = tmp_path / "curated.sbrecipe"
    desktop.touch()
    console = tmp_path / "console-curated.sbrecipe"
    console.touch()
    monkeypatch.setenv("MELEE_STAGE_BUILDER_CURATED_RECIPE", str(desktop))
    monkeypatch.delenv("MELEE_STAGE_BUILDER_CURATED_CONSOLE_RECIPE", raising=False)
    assert recipe_for_export(curated=True) == desktop
    monkeypatch.setenv("MELEE_STAGE_BUILDER_CURATED_CONSOLE_RECIPE", str(console))
    monkeypatch.setenv("MELEE_STAGE_BUILDER_ISO", str(tmp_path / "own.iso"))
    (tmp_path / "asset-download-report.json").write_text(json.dumps({
        "schema": "melee.pack-build/v1", "complete": True, "required_outputs": 967, "verified": 967}))
    prepare = Mock()
    monkeypatch.setattr(prepare_curated_pack, "prepare", prepare)
    server = SimpleNamespace(ROOT=tmp_path, package_build_options=lambda _: {})
    for export, expected in ((True, console), (False, desktop)):
        native_library.compile_player_selection(server, {"stages": []}, tmp_path, tmp_path / "pack", console=export)
        assert prepare.call_args.args[:2] == (tmp_path / "own.iso", expected)
