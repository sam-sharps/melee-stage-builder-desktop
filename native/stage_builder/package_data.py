#!/usr/bin/env -S uv run python
"""Shared package identity checks for the exact console asset disc and data."""
from __future__ import annotations
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import struct

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('builder_package_console',HERE/'console_data.py')
console=importlib.util.module_from_spec(spec);spec.loader.exec_module(console)

def file_hash(path: Path, algorithm='sha256'):
    digest = hashlib.new(algorithm)
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def asset_identity(blob: bytes):
    if len(blob) < 12 or blob[:8] != console.MAGIC:
        raise RuntimeError('Invalid builder data header')
    count = struct.unpack_from('>I', blob, 8)[0]
    if not 1 <= count <= 130:
        raise RuntimeError('Invalid builder data record count')
    pos, asset = 12, None
    for _ in range(count):
        if len(blob) - pos < 8:
            raise RuntimeError('Truncated builder data record')
        key_length, width, size = struct.unpack_from('>HHI', blob, pos)
        pos += 8
        if not 1 <= key_length <= 127 or key_length + size > len(blob) - pos:
            raise RuntimeError('Invalid builder data record bounds')
        key = blob[pos:pos + key_length]
        pos += key_length
        if key == b'asset.iso':
            if asset is not None or width != 1 or size != 28:
                raise RuntimeError('Invalid or duplicate asset disc record')
            length = struct.unpack_from('>Q', blob, pos)[0]
            if not length:
                raise RuntimeError('Empty asset disc identity')
            asset = {'bytes': length, 'sha1': blob[pos + 8:pos + 28].hex()}
        pos += size
    if pos != len(blob) or asset is None:
        raise RuntimeError('Missing asset disc identity or trailing builder data')
    return asset


def verified_data(path: Path, personal_disc: Path | None, *, schema: Path | None = None):
    schema = schema or HERE / 'console-data-schema.json'
    max_bytes = 32 * 1024 * 1024
    with path.open('rb') as stream:
        blob = stream.read(max_bytes + 1)
    receipt = json.loads(path.with_suffix(path.suffix + '.json').read_text())
    if (not blob.startswith(console.MAGIC) or not 12 <= len(blob) <= max_bytes
            or receipt.get('format') != 'native-stage-builder-data/v1'
            or receipt.get('bytes') != len(blob)
            or receipt.get('sha256') != hashlib.sha256(blob).hexdigest()
            or receipt.get('schema_sha256') != file_hash(schema)):
        raise RuntimeError('Builder data or its export receipt differs from the reviewed schema')
    asset = asset_identity(blob)
    if receipt.get('records') != struct.unpack_from('>I', blob, 8)[0]:
        raise RuntimeError('Builder record count differs from its receipt')
    if personal_disc:
        if personal_disc.stat().st_size != asset['bytes'] or file_hash(personal_disc, 'sha1') != asset['sha1']:
            raise RuntimeError('Personal disc contents do not match the configured asset image')
        dol, _, _ = console.read_dol(personal_disc)
        if hashlib.sha256(dol).hexdigest() != receipt.get('dol_sha256'):
            raise RuntimeError('Personal disc does not match the DOL used to export builder data')
    # Export source paths are local evidence, not necessary package metadata.
    result = {k: receipt[k] for k in ('format', 'records', 'bytes', 'sha256', 'dol_sha256', 'schema_sha256')}
    result['asset_iso'] = asset
    return result


def stage_verified_data(path: Path, resources: Path, receipt: dict) -> None:
    destination = resources / 'stage-builder.nmsb'
    shutil.copy2(path, destination)
    if file_hash(destination) != receipt['sha256']:
        raise RuntimeError('Builder data changed during package staging')
    destination.with_suffix('.nmsb.json').write_text(json.dumps(receipt, indent=2) + '\n')

