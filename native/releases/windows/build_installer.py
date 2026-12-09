#!/usr/bin/env -S uv run python
"""Wrap a verified, self-contained Windows package in a per-user installer."""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
NATIVE = HERE.parents[1]
sys.path.insert(0, str(NATIVE / 'stage_builder'))
sys.path.insert(0, str(NATIVE.parent / 'maintenance'))
from check_player_content import check_player
import windows_launcher
from package_data import file_hash

GUI_LAUNCHER = windows_launcher.NAME


def verify_package(package: Path, recipe_path: Path) -> dict:
    """Reject missing assets, altered files, additions and the wrong source recipe."""
    if (package.is_symlink() or (hasattr(package, 'is_junction') and package.is_junction())
            or not package.is_dir()):
        raise RuntimeError('Package must be a real directory')
    receipt = json.loads((package / 'build.json').read_text(encoding='utf-8'))
    recipe = json.loads(recipe_path.read_text(encoding='utf-8'))
    required = {'product': 'native-melee-stage-builder', 'package_kind': 'native-melee-windows',
                'architecture': 'x86_64', 'profile_namespace': 'native-melee-stage-builder',
                'dll_imports_verified': True,
                'version': recipe['version'], 'engine_recipe_sha256': file_hash(recipe_path)}
    for key, expected in required.items():
        if receipt.get(key) != expected:
            raise RuntimeError(f'Package identity mismatch: {key}')
    files = receipt.get('files', {})
    if not files or 'build.json' in files:
        raise RuntimeError('Invalid package file manifest')
    normalized = set()
    for name, digest in files.items():
        path = PurePosixPath(name)
        # Refuse traversal, Windows alternate streams, ambiguous case and Inno syntax.
        if (path.is_absolute() or '..' in path.parts or '.' in path.parts
                or path.as_posix() != name or re.search(r'[\\:"{}\r\n]', name)
                or any(part.endswith((' ', '.')) for part in path.parts)
                or name.casefold() in normalized or not re.fullmatch('[0-9a-f]{64}', digest)):
            raise RuntimeError(f'Unsafe package path or hash: {name}')
        normalized.add(name.casefold())
    actual = {}
    for path in package.rglob('*'):
        if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
            raise RuntimeError('Package must not contain links or junctions')
        if path.is_file() and path != package / 'build.json':
            actual[path.relative_to(package).as_posix()] = file_hash(path)
    if actual != files:
        raise RuntimeError('Package has missing, changed or unrecorded files')
    binary = files.get('melee.exe')
    if not binary or binary != receipt.get('binary_sha256') or binary != receipt.get('source_build', {}).get('binary_sha256'):
        raise RuntimeError('Executable does not match the source build receipt')
    if receipt.get('personal_disc_included') is not False:
        raise RuntimeError("Only bring-your-own-disc players can be packaged for this release.")
    studio = receipt.get('studio') or {}
    identities = {'sha256': 'studio.json', 'workspace_sha256': 'workspace.zip',
                  'recipe_sha256': 'recipes/stock.sbrecipe'}
    if (not studio or receipt.get('builder_data') is not None
            or any(PurePosixPath(n).suffix.lower() in {
                '.iso', '.gcm', '.ciso', '.rvz', '.wia', '.wbfs', '.msbpack', '.nmsb'
            } for n in files)
            or 'resources/studio/StageStudio.exe' not in files
            or any(not studio.get(k) or files.get('resources/studio/' + path) != studio[k]
                   for k, path in identities.items())):
        raise RuntimeError('The bring-your-own-disc installer requires a verified Studio and no game image.')
    return receipt


def inno_string(value: str) -> str:
    if re.search(r'["\r\n]', value):
        raise RuntimeError('Installer paths cannot contain quotes or newlines')
    return value


def check_gui_launcher(package: Path, receipt: dict) -> None:
    if GUI_LAUNCHER not in receipt['files']:
        raise RuntimeError('The Windows Studio package needs its native GUI launcher.')
    windows_launcher.verify_executable(package / GUI_LAUNCHER)


def studio_update_version(receipt: dict) -> str:
    version = receipt.get('windows_update_version')
    if (not isinstance(version, str)
            or not re.fullmatch(r'(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){3}', version)
            or any(int(part) > 65535 for part in version.split('.'))
            or type(receipt.get('windows_update_test_feed')) is not bool):
        raise ValueError('Build a Studio package with a four-part Windows update version and feed identity.')
    return version


def inno_tool_path(path: Path) -> str:
    return '$q' + inno_string(str(path.resolve())).replace('$', '$$') + '$q'


def signed_compiler_args(sign_tool: Path | None, thumbprint: str | None,
                         dlib: Path | None = None, metadata: Path | None = None) -> list[str]:
    if not any((sign_tool, thumbprint, dlib, metadata)):
        return []
    if not sign_tool:
        raise ValueError('Supply --sign-tool for a signed release.')
    if dlib or metadata:
        if thumbprint or not (dlib and metadata):
            raise ValueError('Artifact Signing requires both the signing DLL and metadata, with no local thumbprint.')
        identity = f'/dlib {inno_tool_path(dlib)} /dmdf {inno_tool_path(metadata)}'
        timestamp = 'http://timestamp.acs.microsoft.com'
    else:
        if not re.fullmatch('[0-9a-fA-F]{40}', thumbprint or ''):
            raise ValueError('Select a code-signing certificate by its 40-digit SHA-1 thumbprint.')
        identity = f'/sha1 {thumbprint}'
        timestamp = 'http://timestamp.digicert.com'
    return [f'/Sstagebuilder={inno_tool_path(sign_tool)} sign {identity} /fd SHA256 '
            f'/tr {timestamp} /td SHA256 $f']


def build(package: Path, compiler: Path, output_dir: Path, *, sign_tool: Path | None = None,
          sign_cert_sha1: str | None = None, sign_dlib: Path | None = None,
          sign_metadata: Path | None = None) -> Path:
    if package.is_symlink() or (hasattr(package, 'is_junction') and package.is_junction()):
        raise RuntimeError('Package must be a real directory')
    package, compiler, output_dir = package.resolve(), compiler.resolve(), output_dir.resolve()
    if output_dir == package or output_dir.is_relative_to(package):
        raise RuntimeError('Installer output must be outside the payload')
    receipt = verify_package(package, NATIVE / 'stage_builder/engine-recipe.json')
    version = receipt['version']
    signing = signed_compiler_args(sign_tool, sign_cert_sha1, sign_dlib, sign_metadata)
    check_player(package)
    check_gui_launcher(package, receipt)
    numeric_version = studio_update_version(receipt)
    trust_hash = receipt.get('windows_update_trust_sha256')
    if (not isinstance(trust_hash, str) or not re.fullmatch('[0-9a-f]{64}', trust_hash)
            or (not receipt['windows_update_test_feed'] and trust_hash != file_hash(HERE / 'update-trust.json'))):
        raise ValueError('The Windows updater trust configuration differs from the installer build.')
    if 'StageBuilderUpdate.exe' not in receipt['files']:
        raise ValueError('The Windows Studio package is missing its update helper.')
    if sign_tool:
        subprocess.run([str(sign_tool.resolve()), 'verify', '/pa', '/tw',
                        str(package / GUI_LAUNCHER)], check=True)
    product = 'Melee Stage Builder'
    filename = 'Melee-Stage-Builder-Setup'
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / (filename + '.exe')
    if destination.exists() or destination.with_suffix('.json').exists():
        raise RuntimeError('Release output already exists; choose a new output directory')
    with tempfile.TemporaryDirectory(prefix='installer-', dir=output_dir) as work:
        work = Path(work)
        definitions = {
            'Payload': str(package), 'ReleaseVersion': numeric_version,
            'NumericVersion': numeric_version,
            'InstallerOutput': str(work), 'InstallerFilename': filename,
            'DisplayName': product,
            'LaunchExe': GUI_LAUNCHER,
            'LaunchArgs': '',
            'ApplicationId': '{{2F8A2D6E-11DF-4D6A-A900-68D029B8F32A}',
        }
        source = ''.join(f'#define {key} "{inno_string(value)}"\n' for key, value in definitions.items())
        icon = inno_string(str(windows_launcher.icon_path().resolve()))
        source += f'#define SetupIcon "{icon}"\n'
        if signing:
            source += '#define SignRelease\n'
        source += (HERE / 'installer.iss').read_text(encoding='utf-8')
        script = work / 'release.iss'
        script.write_text(source, encoding='utf-8-sig')
        command = [str(compiler), '/Qp', *signing, str(script)]
        result = subprocess.run(command, text=True, capture_output=True)
        (output_dir / 'compiler.log').write_text(result.stdout + result.stderr, encoding='utf-8')
        if result.returncode:
            raise RuntimeError(f'Installer compiler failed ({result.returncode}); see compiler.log')
        # Prevent a changing source package from being published during compilation.
        if verify_package(package, NATIVE / 'stage_builder/engine-recipe.json') != receipt:
            raise RuntimeError('Package receipt changed during compilation')
        staged = work / destination.name
        if sign_tool:
            subprocess.run([str(sign_tool.resolve()), 'verify', '/pa', '/tw', str(staged)], check=True)
        evidence = {
            'format': 'native-melee-studio-windows-installer/v1',
            'version': version,
            'installer': destination.name, 'sha256': file_hash(staged), 'bytes': staged.stat().st_size,
            'package_receipt_sha256': file_hash(package / 'build.json'),
            'payload_files': len(receipt['files']) + 1,
            'binary_sha256': receipt['binary_sha256'],
            'iso_sha256': receipt['files'].get('resources/game.iso'),
            'builder_data_sha256': receipt['files'].get('resources/stage-builder.nmsb'),
            'engine_recipe_sha256': receipt['engine_recipe_sha256'],
            'compiler_sha256': file_hash(compiler),
            'installer_script_sha256': file_hash(HERE / 'installer.iss'),
            'scope': 'current-user', 'profile_preserved': '%APPDATA%\\native-melee-stage-builder',
            'windows_code_signed': bool(signing), 'runtime_verified': False,
        }
        if sign_cert_sha1:
            evidence['installer_signing_certificate_sha1'] = sign_cert_sha1.upper()
        elif sign_dlib:
            evidence['installer_signing_provider'] = 'Microsoft Artifact Signing'
        evidence['windows_update_version'] = numeric_version
        evidence['windows_update_test_feed'] = receipt['windows_update_test_feed']
        evidence['windows_update_trust_sha256'] = trust_hash
        staged.rename(destination)
        destination.with_suffix('.json').write_text(json.dumps(evidence, indent=2) + '\n', encoding='utf-8')
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('package', 'compiler', 'output-dir'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--sign-tool', type=Path, help='Windows SDK signtool.exe')
    parser.add_argument('--sign-cert-sha1', help='Thumbprint of the signing identity in the current user certificate store')
    parser.add_argument('--sign-dlib', type=Path, help='Microsoft Artifact Signing client DLL')
    parser.add_argument('--sign-metadata', type=Path, help='Microsoft Artifact Signing certificate profile metadata')
    args = parser.parse_args()
    print(build(args.package, args.compiler, args.output_dir,
                sign_tool=args.sign_tool, sign_cert_sha1=args.sign_cert_sha1,
                sign_dlib=args.sign_dlib, sign_metadata=args.sign_metadata))


if __name__ == '__main__':
    main()
