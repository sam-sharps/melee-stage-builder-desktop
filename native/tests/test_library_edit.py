"""Round-trip an actual geometry package and native two-bank editor save."""
import hashlib
import json
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

from native.stage_builder import studio
from tools import ingame_edit_card as card


@pytest.fixture
def library(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "stage-editor"))
    import server
    from web_api import WebApi

    profile = tmp_path / "profile"
    monkeypatch.setenv("MELEE_USER_DIR", str(profile))
    monkeypatch.setenv("MELEE_STAGE_BUILDER_GAME", str(tmp_path / "melee"))
    monkeypatch.setenv("MELEE_STAGE_BUILDER_RECIPE", str(tmp_path / "recipe"))
    monkeypatch.setattr(server, "STAGES_DIR", tmp_path / "stages")
    monkeypatch.setattr(server, "STAGE_ICONS_DIR", tmp_path / "icons")
    monkeypatch.setattr(server, "GENERATED_STAGE_ICONS_DIR", tmp_path / "rendered")
    monkeypatch.setattr(server, "THUMBNAILS_DIR", tmp_path / "thumbnails")
    (tmp_path / "melee").touch()
    (tmp_path / "recipe").touch()
    stage = json.loads((root / "stage-editor/stages/neutral_templates/battlefield.json").read_bytes())
    stage["id"] = "battlefield_custom"
    source = server.stage_json_path_from_slug("lab/arena")
    server.write_json_atomic(source, stage)
    normalized = server.validate_authoring_stage_payload(stage)
    compiled = server.meta_stage_compiler.compile_stage(server.stage_patcher.prepare_runtime_editor_stage(normalized))
    digest = hashlib.sha1(compiled.package).hexdigest()
    stage_id = compiled.summary["stage"]["id_hash"]
    pack = profile / "packs/abcdef"
    files = pack / "library"
    files.mkdir(parents=True)
    (files / f"{digest}.grcs").write_bytes(compiled.package)
    (files / f"{digest}.json").write_bytes(source.read_bytes())
    server.write_json_atomic(pack / "catalog.json", {
        "templates": [{"stage_id": stage_id, "package_sha1": digest, "protected_template": ""}],
        "documents": [{"sha256": hashlib.sha256(source.read_bytes()).hexdigest()}],
        "profile": "curated-v1",
    })
    (profile / "active-pack.txt").write_text("packs/abcdef\n")
    (profile / "stage-builder-local.bin").write_bytes(b"existing global save")
    inbox = profile / "studio-view-123-456"
    inbox.mkdir()
    monkeypatch.setattr(studio, "validate_install", lambda *args: ("packs/abcdef", "b" * 64))
    builds = []

    def stage_files(server, profile, slug, source):
        """The gameplay half of a real build. Visuals need the player's own disc."""
        document = server.validate_authoring_stage_payload(json.loads(source))
        result = server.meta_stage_compiler.compile_stage(server.stage_patcher.prepare_runtime_editor_stage(document))
        folder = tmp_path / "builds" / hashlib.sha256(source).hexdigest()
        if not folder.exists():
            builds.append(folder)
            (folder / "library").mkdir(parents=True)
            (folder / "files").mkdir()
            (folder / "files/GrCp00.dat").write_bytes(b"visuals")
            (folder / "stage-builder.nmsb").write_bytes(b"tables")
            sha = hashlib.sha1(result.package).hexdigest()
            (folder / f"library/{sha}.grcs").write_bytes(result.package)
            (folder / f"library/{sha}.json").write_bytes(source)
            server.write_json_atomic(folder / "catalog.json", {
                "templates": [{"stage_id": result.summary["stage"]["id_hash"], "package_sha1": sha, "protected_template": ""}],
                "documents": [{"sha256": hashlib.sha256(source).hexdigest()}], "profile": "curated-v1"})
        return folder

    import native_playtest
    import native_stage_photos
    monkeypatch.setattr(native_playtest, "stage_files", stage_files)
    monkeypatch.setattr(native_stage_photos, "stage_files", stage_files)
    api = WebApi(server)
    player = api.playtest
    player.owner = 123
    player.owner_alive = lambda pid: True
    player.prepare_handoff = lambda view: studio.embedded_preview_handoff(root, profile, 123, view, lambda: True)

    def launch(mode="edit"):
        player.start(server, {"stages": ["lab/arena"], "desktop_view": "456", "editor_mode": mode}, profile)
        folder, selected, catalog, slug, actual_mode = (inbox / "launch.txt").read_text().splitlines()
        assert (selected, slug, actual_mode) == ("packs/abcdef", "lab/arena", mode)
        (inbox / "launch.txt").unlink()
        return profile / folder

    def save(scratch, *, sha=digest, version=5, x=17.5):
        from component_shape import initial_shape, insert_shape_point, move_shape_point

        shape, index = insert_shape_point(initial_shape(), [.5, .5])
        shape = move_shape_point(shape, index, [.625, .5625])
        component = card._stable_u32(stage["components"][1]["id"])
        target = scratch / "user/stage-builder-local.bin"
        previous = card.parse_editor_file(target.read_bytes()) if target.exists() else {}
        logical, = struct.unpack_from(">I", (scratch / "test.bin").read_bytes(), 8)
        record = struct.pack(">IIIIIIfffffHHhHIHH20s", logical, component, 0, 0,
                             1 | card.PROPERTY_SHAPE, 0, x, 24.0, 0, 0, 0, 0, 0, 0, 0, 0, version, 1, bytes.fromhex(sha))
        bank = card._encoded_bank(bank_size=32768, generation=4, records=[record], shapes={0: shape},
                                  catalog=previous.get("catalog"), catalog_order=previous.get("catalog_order"),
                                  names=previous.get("names"))
        target.write_bytes(bank + bytes(32768))
        return shape

    yield SimpleNamespace(server=server, api=api, player=player, profile=profile, source=source,
                          launch=launch, save=save, identity=stage_id, digest=digest, builds=builds)
    player.close()


@pytest.mark.parametrize("mode", ["edit", "play"])
def test_edit_and_play_return_to_same_document_and_keep_active_pack(library, mode):
    lib = library
    scratch = lib.launch(mode)
    shape = lib.save(scratch)
    assert lib.player.collect_edits(lib.api, lib.profile) is None
    with pytest.raises(ValueError, match="Finish the open editor"):
        lib.launch()
    (scratch / "returned.txt").touch()
    assert lib.player.collect_edits(lib.api, lib.profile) == {"slug": "lab/arena", "saved": True}
    assert not scratch.exists()
    stage = json.loads(lib.source.read_bytes())
    assert stage["id"] == "battlefield_custom"
    platform = stage["components"][1]
    assert platform["transform"]["x"] == 17.5 and platform["shape"] == shape
    normalized = lib.server.validate_authoring_stage_payload(stage)
    lib.server.meta_stage_compiler.compile_stage(lib.server.stage_patcher.prepare_runtime_editor_stage(normalized))
    assert (lib.profile / "active-pack.txt").read_text() == "packs/abcdef\n"
    assert (lib.profile / "stage-builder-local.bin").read_bytes() == b"existing global save"
    assert lib.player.collect_edits(lib.api, lib.profile) is None


def test_template_copy_opens_installed_original_then_builds_only_its_edits(library):
    lib = library
    pack = lib.profile / "packs/abcdef"
    catalog = lib.server.read_stage_json(pack / "catalog.json")
    catalog["templates"][0]["protected_template"] = "battlefield"
    lib.server.write_json_atomic(pack / "catalog.json", catalog)
    original = pack / "library" / (lib.digest + ".json")
    untouched = original.read_bytes()
    document = json.loads(untouched)
    document.pop("id")
    document["name"] = "Tournament stage"
    lib.server.write_json_atomic(lib.source, document)

    scratch = lib.launch()
    assert not lib.builds and not (scratch / "stage").exists()
    seed = card.parse_editor_file((scratch / "user/stage-builder-local.bin").read_bytes())
    logical, index = struct.unpack_from(">IH", (scratch / "test.bin").read_bytes(), 8)
    assert logical != int(lib.identity, 16) and index == 0
    assert seed["catalog"][0]["stage_id_hash"] == f"{logical:08x}"
    assert seed["catalog"][0]["package_stage_id_hash"] == lib.identity.removeprefix("0x")
    assert seed["catalog"][0]["base"]["package_sha1"] == lib.digest
    lib.save(scratch)
    (scratch / "returned.txt").touch()
    assert lib.player.collect_edits(lib.api, lib.profile)["saved"]
    published = lib.source.read_bytes()

    # The saved document alone is enough to reopen it, including after a restart.
    lib.player.close()
    reopened = lib.launch("play")
    assert reopened != scratch and len(lib.builds) == 1
    assert (reopened / "stage/files/GrCp00.dat").read_bytes() == b"visuals"
    assert (reopened / "stage/stage-builder.nmsb").read_bytes() == b"tables"
    assert not (reopened / "user/stage-builder-local.bin").exists()
    (reopened / "returned.txt").touch()
    assert not lib.player.collect_edits(lib.api, lib.profile)["saved"]
    assert lib.source.read_bytes() == published

    reopened = lib.launch()
    assert len(lib.builds) == 1
    from native_library import source_package_identity
    package, = (lib.builds[0] / "library").glob("*.grcs")
    lib.save(reopened, x=-21.25, sha=package.stem, version=source_package_identity(package.read_bytes())["package_version"])
    (reopened / "returned.txt").touch()
    assert lib.player.collect_edits(lib.api, lib.profile)["saved"]
    updated = lib.server.read_stage_json(lib.source)
    assert updated["name"] == document["name"] and "id" not in updated
    assert updated["components"][1]["transform"]["x"] == -21.25
    assert original.read_bytes() == untouched


def test_save_photo_without_geometry_change_and_skip_damaged_journal(library):
    lib = library
    from PIL import Image

    corrupt = lib.profile / ".stage-test-00000000"
    corrupt.mkdir()
    (corrupt / "editor.json").write_text("{")
    scratch = lib.launch()
    source = lib.source.read_bytes()
    photos = scratch / "user/stage-photos"
    photos.mkdir()
    image = Image.new("RGB", (256, 224))
    image.putpixel((0, 0), (0, 200, 240))
    image.save(photos / f"{lib.identity.removeprefix('0x')}-{lib.digest}-00000000.user.bmp")
    (scratch / "returned.txt").touch()
    assert "Could not read a draft" in lib.player.collect_edits(lib.api, lib.profile)["error"]
    with Image.open(lib.server.custom_stage_icon_path("lab/arena")) as thumbnail:
        assert thumbnail.format == "PNG" and thumbnail.getpixel((0, 0)) == (0, 200, 240)
    assert lib.source.read_bytes() == source
    assert corrupt.is_dir() and not scratch.exists()


@pytest.mark.parametrize("already_captured", [True, False])
def test_thumbnail_shows_the_saved_edit(library, monkeypatch, already_captured):
    lib = library
    import native_library
    import native_playtest
    import native_stage_photos
    from PIL import Image

    scratch = lib.launch()
    lib.save(scratch)
    report, _ = native_library._read_store(scratch / "user", "local")
    edits = report["stages"][0]["photo_edit_digest"]
    photos = scratch / "user/stage-photos"
    photos.mkdir()
    image = Image.new("RGB", (256, 224))
    image.putpixel((0, 0), (0, 200, 240))
    photo_key = f"{lib.identity.removeprefix('0x')}-{lib.digest}-{edits}.auto.bmp"
    image.save(photos / (photo_key if already_captured else photo_key.replace(edits, "00000000")))
    (scratch / "returned.txt").touch()
    assert lib.player.collect_edits(lib.api, lib.profile)["saved"]
    assert not scratch.exists()

    def render(command, *, env, **kwargs):
        assert not already_captured
        build, = lib.builds
        assert Path(command[-1]) == lib.profile / "packs/abcdef/game.iso"
        assert Path(env["MELEE_STAGE_BUILDER_DATA"]) == build / "stage-builder.nmsb"
        image.save(env["MELEE_STAGE_PHOTO_OUTPUT"])

    monkeypatch.setattr(native_playtest.subprocess, "run", render)
    photo = native_stage_photos.photo_for_stage(lib.server, lib.profile, slug="lab/arena")
    assert (photo.name == photo_key) == already_captured
    native_playtest.validate_rendered_photo(photo)
    assert native_stage_photos.photo_for_stage(lib.server, lib.profile, slug="lab/arena") == photo


def test_failed_publication_keeps_reopenable_draft_and_prevents_stale_export(library, monkeypatch):
    lib = library
    original = lib.source.read_bytes()
    scratch = lib.launch()
    lib.save(scratch)
    (scratch / "returned.txt").touch()
    with monkeypatch.context() as patch:
        def fail(path, document):
            raise OSError("disk full")
        patch.setattr(lib.server, "write_json_atomic", fail)
        assert "disk full" in lib.player.collect_edits(lib.api, lib.profile)["error"]
    assert lib.source.read_bytes() == original
    with pytest.raises(ValueError, match="Finish editing"):
        lib.player.require_published(lib.server, lib.profile, ["lab/arena"])
    reopened = lib.launch()
    assert reopened == scratch and not (scratch / "returned.txt").exists()
    assert (scratch / "user/stage-builder-local.bin").is_file()
    (scratch / "returned.txt").touch()
    assert lib.player.collect_edits(lib.api, lib.profile)["saved"]
    lib.player.require_published(lib.server, lib.profile, ["lab/arena"])


def test_dead_owner_recovery_never_overwrites_a_newer_revision(library):
    lib = library
    scratch = lib.launch()
    lib.save(scratch)
    stage = json.loads(lib.source.read_bytes())
    stage["name"] = "Newer document"
    lib.server.write_json_atomic(lib.source, stage)
    lib.player.owner_alive = lambda pid: False
    result = lib.player.collect_edits(lib.api, lib.profile)
    assert result["saved"] and "recovered" in result["message"]
    recovered = lib.server.read_stage_json(lib.server.stage_json_path_from_slug(result["slug"]))
    assert recovered["components"][1]["transform"]["x"] == 17.5
    assert json.loads(lib.source.read_bytes()) == stage


def test_wrong_package_cannot_corrupt_stage(library):
    lib = library
    original = lib.source.read_bytes()
    scratch = lib.launch()
    lib.save(scratch, sha="12" * 20)
    (scratch / "returned.txt").touch()
    result = lib.player.collect_edits(lib.api, lib.profile)
    assert "different geometry" in result["error"]
    assert scratch.is_dir() and lib.source.read_bytes() == original


def test_legacy_blocks_keep_ownership_and_edited_surface_types(library):
    from editor_format import convert_editor_json
    from web_api import StageCardEdits, PROPERTY_POSITION, PROPERTY_OWNER

    # Older authored Yoshi stages have only the block type and an editor alias.
    # The actual game uses the default base ID for the platform's owner.
    path = library.server.SERVER_DIR / "stages/meta_stage_test_suite/07_yoshis_story_modified_left_platform.json"
    stage = library.server.read_stage_json(path)
    base, left = stage["blocks"][:2]
    base["id"] = "yoshis_story_base:0"
    record = {"component_id_hash": f"{card._stable_u32('01_' + left['type']):08x}",
              "owner_component_id_hash": f"{card._stable_u32('yoshis_story_base'):08x}",
              "property_mask": hex(PROPERTY_POSITION | PROPERTY_OWNER), "transform": {"x": -20, "y": 35}}
    edits = StageCardEdits(stage=stage, records=[record], stage_components=library.api._stage_components(), card_tool=card)
    edits.apply()
    assert not edits.warnings and not edits.unsupported_import_fields()
    assert edits.stage["blocks"][1]["x"] == -20
    kinds = [{"source": [[0, 0], [1, 0]], "kind": "floor"}]
    left["collisionKinds"] = kinds
    assert convert_editor_json(stage)["blocks"][1]["collisionKinds"] == kinds


def test_move_preserves_identity_photo_and_saved_disc_references(library):
    lib = library
    server = lib.server
    original = lib.source.read_bytes()
    server.write_bytes_atomic(server.custom_stage_icon_path("lab/arena"), b"photo")
    server.write_stage_pack_manifest(server.STAGES_DIR / "favorites", "Favorites")
    selection = server.stage_pack_manifest_path("saved_disc")
    server.write_json_atomic(selection, {
        "schema": server.STAGE_PACK_SCHEMA, "name": "Tournament",
        "stage_order": ["other/arena", "lab/arena"], "selected_stage_slugs": ["lab/arena"],
        "launch_stage_slug": "lab/arena",
    })
    entry = server.move_stage_to_pack("lab/arena", "favorites")
    slug = entry["slug"]
    assert slug.startswith("favorites/") and not lib.source.exists()
    assert server.stage_json_path_from_slug(slug).read_bytes() == original
    assert server.custom_stage_icon_path(slug).read_bytes() == b"photo"
    assert not server.custom_stage_icon_path("lab/arena").exists()
    assert json.loads(selection.read_bytes()) == {
        "schema": server.STAGE_PACK_SCHEMA, "name": "Tournament",
        "stage_order": ["other/arena", slug], "selected_stage_slugs": [slug], "launch_stage_slug": slug,
    }


@pytest.mark.parametrize("action", ["delete", "move"])
def test_pinned_asset_thumbnail_survives_stage_changes(library, monkeypatch, action):
    server = library.server
    slug = "sam_test/06_dream_land_64"
    original = server.THUMBNAILS_DIR / "sam_test__06_dream_land_64.png"
    server.write_bytes_atomic(original, b"immutable pack input")
    stamp = original.stat().st_mtime_ns
    path = server.stage_json_path_from_slug(slug)
    server.write_bytes_atomic(path, library.source.read_bytes())
    monkeypatch.delenv("MELEE_STAGE_BUILDER_RECIPE")
    monkeypatch.delenv("MELEE_STAGE_PHOTO_DEFAULTS", raising=False)
    entry = server.stage_library_entry(path, server.read_stage_json(path), refresh_thumbnail=True)
    assert entry["icon_source"] == "generated"
    assert server.generated_stage_icon_path(slug).is_file()
    server.write_bytes_atomic(server.custom_stage_icon_path(slug), b"my custom shot")
    if action == "move":
        server.write_stage_pack_manifest(server.STAGES_DIR / "saved", "Saved")
        server.move_stage_to_pack(slug, "saved")
    else:
        server.delete_stage_from_library(slug)
    assert original.read_bytes() == b"immutable pack input"
    assert original.stat().st_mtime_ns == stamp
    assert not server.generated_stage_icon_path(slug).exists()
    assert not server.custom_stage_icon_path(slug).exists()


def test_a_refused_draft_cannot_hold_a_changed_stage(library):
    lib = library
    scratch = lib.launch()
    lib.save(scratch, sha="12" * 20)
    draft = (scratch / "user/stage-builder-local.bin").read_bytes()
    (scratch / "returned.txt").touch()
    assert lib.player.collect_edits(lib.api, lib.profile)["error"]
    # A rename makes the package match again under a new document.
    stage = json.loads(lib.source.read_bytes())
    lib.server.write_json_atomic(lib.source, {**stage, "name": "Renamed"})
    source = lib.source.read_bytes()
    catalog = lib.profile / "packs/abcdef/catalog.json"
    data = json.loads(catalog.read_bytes())
    data["documents"][0]["sha256"] = hashlib.sha256(source).hexdigest()
    lib.server.write_json_atomic(catalog, data)
    reopened = lib.launch()
    assert reopened != scratch and not scratch.exists()
    kept = lib.profile / "set-aside-drafts" / scratch.name.lstrip(".")
    assert (kept / "user/stage-builder-local.bin").read_bytes() == draft


def test_deleting_keeps_a_copy_and_reaches_saved_selections(library):
    server = library.server
    original = library.source.read_bytes()
    server.write_stage_pack_manifest(server.STAGES_DIR / "lab", "Lab")
    selection = server.stage_pack_manifest_path("saved_disc")
    server.write_json_atomic(selection, {
        "schema": server.STAGE_PACK_SCHEMA, "name": "Tournament", "stage_order": ["lab/arena"],
        "selected_stage_slugs": ["lab/arena"], "launch_stage_slug": "lab/arena"})
    server.delete_stage_pack("lab", delete_owned_stages=True)
    assert not library.source.exists()
    assert json.loads(selection.read_bytes())["stage_order"] == []
    kept, = (server.STAGES_DIR.parent / "deleted-stages").iterdir()
    assert kept.read_bytes() == original and kept.name.endswith("_arena.json")


def test_names_that_are_taken_long_or_not_latin(library):
    server = library.server
    stage = json.loads(library.source.read_bytes())
    first, _ = server.create_stage_pack("Folder 1", slug="folder_folder_1")
    server.rename_stage_pack(first["slug"], "Tournament")
    second, _ = server.create_stage_pack("Folder 1", slug="folder_folder_1")
    assert first["slug"] != second["slug"] and second["name"] == "Folder 1"
    entry = server.create_stage_in_pack(first["slug"], {**stage, "name": "A" * 240})
    assert len(entry["slug"].split("/")[1]) < 70 and entry["name"] == "A" * 240
    entry = server.create_stage_in_pack(first["slug"], {**stage, "name": "日本"})
    from urllib.parse import quote
    assert library.api._route("GET", "/api/web/stage-photo/authored/" + quote(entry["slug"]))
    # One damaged folder file must not stop a move somewhere else.
    server.stage_pack_manifest_path(second["slug"]).write_text("{")
    assert server.move_stage_to_pack("lab/arena", first["slug"])["slug"].startswith(first["slug"])
