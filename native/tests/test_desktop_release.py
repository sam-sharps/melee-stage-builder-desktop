"""Check the files the companion and Windows installer will actually distribute."""
import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from native.releases.windows import build_installer as installer
from native.stage_builder import package_studio


def digest(data):
    return hashlib.sha256(data).hexdigest()


def test_windows_app_icon_includes_native_sizes_for_shortcuts_and_explorer():
    with Image.open(installer.windows_launcher.APP_ICON) as icon:
        assert icon.format == 'ICO'
        for size in (16, 32, 48, 256):
            frame = icon.ico.getimage((size, size))
            assert frame.size == (size, size)
            assert frame.convert('RGBA').getchannel('A').getextrema() == (0, 255)


def test_companion_carries_the_reviewed_stage_editor_and_catalog():
    workspace = package_studio.workspace_files()
    lock = json.loads(workspace['assets.lock.json'])
    assert workspace['stage-editor/server.py'].strip()
    assert workspace['native/stage_builder/studio_content.py'].strip()
    catalog = workspace['asset-catalog/' + lock['profile_path']]
    assert digest(catalog) == lock['profile_sha256']
    assert json.loads(catalog)['files']
    assert all(Path(p).suffix.lower() not in {'.iso', '.gcm', '.nmsb', '.msbpack', '.xdelta'}
               for p in workspace)


@pytest.mark.parametrize('addition', [None, 'game.iso', 'resources/player.msbpack', 'resources/stage-builder.nmsb'])
def test_bring_your_own_disc_installer(tmp_path, addition):
    source = tmp_path / 'player'
    studio = {'sha256': 'studio.json', 'recipe_sha256': 'recipes/stock.sbrecipe', 'workspace_sha256': 'workspace.zip'}
    names = ['melee.exe', 'resources/studio/StageStudio.exe', *('resources/studio/' + f for f in studio.values())]
    if addition is not None:
        names.append(addition)
    files = {}
    for name in names:
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture: ' + name.encode())
        files[name] = digest(path.read_bytes())
    recipe_path = installer.NATIVE / 'stage_builder/engine-recipe.json'
    receipt = {'product': 'native-melee-stage-builder', 'package_kind': 'native-melee-windows',
               'architecture': 'x86_64', 'profile_namespace': 'native-melee-stage-builder',
               'dll_imports_verified': True, 'version': json.loads(recipe_path.read_bytes())['version'],
               'engine_recipe_sha256': digest(recipe_path.read_bytes()), 'personal_disc_included': False,
               'binary_sha256': files['melee.exe'], 'source_build': {'binary_sha256': files['melee.exe']},
               'files': files, 'studio': {key: files['resources/studio/' + name] for key, name in studio.items()}}
    (source / 'build.json').write_text(json.dumps(receipt))
    if addition is None:
        assert installer.verify_package(source, recipe_path) == receipt
        receipt['personal_disc_included'] = True
        (source / 'build.json').write_text(json.dumps(receipt))
        with pytest.raises(RuntimeError, match='bring-your-own-disc'):
            installer.verify_package(source, recipe_path)
    else:
        with pytest.raises(RuntimeError, match='bring-your-own-disc'):
            installer.verify_package(source, recipe_path)


def test_player_package_uses_the_source_that_built_its_executable(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import package_player

    source = tmp_path / 'custom source'
    source.mkdir()
    (tmp_path / 'CMakeCache.txt').write_text(f'CMAKE_HOME_DIRECTORY:INTERNAL={source.as_posix()}\n')
    monkeypatch.setattr(package_player, 'source_id', lambda canonical: 'current')
    (source / '.stage-source-id').write_text('current')
    stamp = tmp_path / '.stage-build-source-id'
    with pytest.raises(ValueError, match='source stamp'):
        package_player.packaged_engine(tmp_path, None)
    stamp.write_text('old')
    with pytest.raises(ValueError, match='source stamp'):
        package_player.packaged_engine(tmp_path, None)
    stamp.write_text('current')
    assert package_player.packaged_engine(tmp_path, None) == source.resolve()
    assert package_player.packaged_engine(tmp_path, source) == source.resolve()
    with pytest.raises(ValueError, match='must match the CMake source'):
        package_player.packaged_engine(tmp_path, tmp_path / 'other source')
    (source / '.stage-source-id').write_text('old')
    with pytest.raises(ValueError, match='configured engine source is stale'):
        package_player.packaged_engine(tmp_path, source)
