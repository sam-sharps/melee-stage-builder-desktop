#!/usr/bin/env -S uv run python
"""Write the artwork charts as JSON for unlocked_shapes.py.

The charts live in grcustomartworkprofiles.inc, which the installed app does
not carry. Run this after generate_artwork_profiles.py.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import struct

ROOT = Path(__file__).resolve().parents[1]
HEADER = ROOT / 'melee-decomp/src/melee/gr/grcustomartworkprofiles.inc'
CHARTS = ROOT / 'stage-editor/components/artwork-charts.json'


def _values(text):
    """C initialisers as nested lists."""
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.S).replace('{', '[').replace('}', ']')
    text = re.sub(r'(0x[0-9A-Fa-f]+)U', lambda m: str(int(m[1], 16)), text)
    text = re.sub(r'(?<=[0-9.])f\b', '', text)
    text = re.sub(r'&?\b([A-Za-z_]\w*)', r'"\1"', text)
    return json.loads(re.sub(r',(\s*\])', r'\1', text))


def _single(value):
    return struct.unpack('>f', struct.pack('>f', value))[0]


def charts(header):
    tables = {name: _values(body) for name, body in
              re.findall(r'(\w+)(?:\[\])? = (\{.*?\n?\});', header, flags=re.S)}
    numbers = {name: int(name.removeprefix('grCustomArtworkChart')) for name in tables
               if re.fullmatch(r'grCustomArtworkChart\d+', name)}
    rows = [tables[name] for name in sorted(numbers, key=numbers.get)]
    result = {'charts': [{'points': [[_single(v) for v in p] for p in points], 'triangles': triangles}
                         for _, _, points, triangles, _ in rows],
              'pieces': {f'{key:08x}': numbers.get(chart)
                         for key, chart in tables['grCustomArtworkProfiles']},
              'meshes': {}}
    for (key, binding, display, places, flags, blocks, first, count, paths, lengths, steps,
         group, mesh, attributes, pose) in tables['grCustomArtworkMeshSources']:
        chart, regions, _ = tables[binding]
        result['meshes'][f'{key:08x}'] = {
            'chart': numbers[chart], 'regions': [[_single(v) for v in box] for box in tables[regions]],
            'paths': [path[:length] for path, length in zip(steps[:paths], lengths)],
            'group': group, 'mesh': mesh, 'flags': flags, 'blocks': blocks, 'first': first, 'count': count,
            'display_hash': display, 'position_hash': places, 'attributes': attributes,
            'pose': [[_single(v) for v in row] for row in pose]}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    expected = json.dumps(charts(HEADER.read_text()), separators=(',', ':')) + '\n'
    if not args.check:
        CHARTS.write_text(expected)
    elif CHARTS.read_text() != expected:
        raise SystemExit('artwork-charts.json is stale; regenerate it')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
