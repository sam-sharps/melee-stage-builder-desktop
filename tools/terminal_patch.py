#!/usr/bin/env -S uv run python
"""Create and verify the pinned Terminal V2 stage-only patch using local disc images."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

import assets
from extract_gamecube_iso_file import read_fst
import pack_inputs


ROOT = Path(__file__).resolve().parents[1]
METADATA = Path(__file__).with_name("terminal_patch.json")
SOURCE = "terminal_v2"
KEY = "stage_asset_patch"
PREFIX = "stage-editor/external-stages/terminal_v2/"
ENCODE = ("-9", "-S", "none", "-A", "-D", "-B", "67108864", "-W", "8388608")


def load(profile):
    spec = json.loads(METADATA.read_text())
    if spec["schema"] != "melee.terminal-stage-patch/v1" or Path(spec["filename"]).name != spec["filename"]:
        raise ValueError("Invalid Terminal patch recipe")
    pinned = {r["path"]: r for r in profile["files"] if r["source_ids"] == [SOURCE]
              and r["path"].startswith(PREFIX) and Path(r["path"]).suffix in (".dat", ".hps")}
    members = spec["members"]
    if (len(pinned) != 8 or [m["output"] for m in members] != sorted(pinned)
            or len({m["member"] for m in members}) != len(pinned)):
        raise ValueError("Terminal patch members differ from the pinned profile")
    ordered = [(m["member"], pinned[m["output"]]) for m in members]
    return spec, ordered


def original(spec, mirrors):
    return {"id": KEY, "filename": spec["filename"], "size": spec["size"], "hashes": {"sha256": spec["sha256"]},
            "vault_path": f"patches/{SOURCE}/{spec['filename']}", "acquisition": {
                "mode": "manual", "urls": list(dict.fromkeys([*mirrors, *spec["urls"]])),
                "reason": f"Supply {spec['filename']} with --input-dir or provide --terminal-patch-url."}}


def acquire(spec, mirrors, local_by_size, cache, offline, adjacent_dirs):
    item = original(spec, mirrors)
    urls = item["acquisition"]["urls"]
    for url in urls:
        pack_inputs.validate_patch_url(url)
    local = list(local_by_size.get(item["size"], []))
    local.extend(assets.safe_path(directory, spec["filename"]) for directory in adjacent_dirs)
    override = {"mode": "terminal_patch", "urls": urls, "reason": item["acquisition"]["reason"]}
    return pack_inputs.acquire(SOURCE, item, cache, {item["size"]: local}, {f"{SOURCE}:{KEY}": override}, offline)


def codec(executable, args):
    # Ignore user codec options that could vary the canonical stream or select an external decompressor.
    env = os.environ.copy()
    env.pop("XDELTA", None)
    subprocess.run([executable, *args], env=env, check=True)


def unpack(patch, iso, spec, members, work, emit, executable=None):
    if not pack_inputs.file_matches(patch, original(spec, [])):
        raise ValueError("Terminal stage patch differs from its pinned identity")
    with tempfile.TemporaryDirectory(dir=work, prefix=".terminal-stage-") as scratch:
        stream = Path(scratch) / "members"
        codec(executable or pack_inputs.executable("xdelta3"),
              ["-D", "-R", "-d", "-s", iso.resolve(), patch.resolve(), stream.resolve()])
        if stream.stat().st_size != sum(r["size"] for _, r in members) or assets.digest(stream) != spec["stream_sha256"]:
            raise ValueError("Terminal stage stream failed verification")
        with stream.open("rb") as fp:
            for _, row in members:
                if hashlib.sha256(fp.read(row["size"])).hexdigest() != row["sha256"]:
                    raise ValueError("Terminal source member differs from the profile: " + row["path"])
            fp.seek(0)
            for name, row in members:
                emit(fp.read(row["size"]), f"Terminal V2 stage-only patch: {name}")


def create(iso, donor, out, exe, spec, members, sources):
    item = original(spec, [])
    for path, sid in [(iso, "melee_ntsc_1_02"), (donor, SOURCE)]:
        if not pack_inputs.file_matches(path, sources[sid]["inputs"][0]):
            raise ValueError(f"Wrong source disc for {sid}: {path}")
    row = {"path": spec["filename"], "size": item["size"], "sha256": spec["sha256"]}
    if out.exists() or out.is_symlink():
        assets.verify_existing(out, row)
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as td:
        stream, patch = Path(td) / "members", Path(td) / "patch"
        with donor.open("rb") as fp, stream.open("xb") as target:
            entries = {e.path: e for e in read_fst(fp) if not e.is_dir}
            for name, expected in members:
                entry = entries.get(name)
                if not entry or entry.size != expected["size"]:
                    raise ValueError(f"Missing or unexpected Terminal source: {name}")
                fp.seek(entry.file_offset)
                data = fp.read(entry.size)
                if hashlib.sha256(data).hexdigest() != expected["sha256"]:
                    raise ValueError(f"Terminal source member differs: {name}")
                target.write(data)
        if assets.digest(stream) != spec["stream_sha256"]:
            raise ValueError("Terminal source stream differs")
        codec(exe, [*ENCODE, "-e", "-s", iso.resolve(), stream.resolve(), patch.resolve()])
        if not pack_inputs.file_matches(patch, item):
            raise ValueError("Generated patch differs from its pinned identity; use the release-pinned xdelta3")
        try:
            assets.install_if_missing(patch, out, row)
        except FileExistsError:
            assets.verify_existing(out, row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iso", required=True, type=Path, help="Your clean NTSC-U 1.02 retail disc")
    parser.add_argument("--donor", required=True, type=Path, help="Your original Terminal V2 disc")
    parser.add_argument("--output", required=True, type=Path, help="Destination for the stage-only xdelta")
    parser.add_argument("--xdelta3", type=Path, help="Path to the release-pinned xdelta3")
    parser.add_argument("--catalog", type=Path)
    args = parser.parse_args()
    try:
        import download_pack
        catalog = args.catalog or ROOT / "asset-catalog"
        if not args.catalog and not catalog.is_dir() and hasattr(assets, "default_checkout"):
            catalog = assets.default_checkout(ROOT, assets.load_lock(ROOT), "catalog")
        profile, sources, _ = download_pack.read_catalog(catalog)
        spec, members = load(profile)
        executable = str(args.xdelta3.resolve()) if args.xdelta3 else pack_inputs.executable("xdelta3")
        create(args.iso, args.donor, args.output, executable, spec, members, sources)
        print(f"{spec['sha256']}  {args.output} ({spec['size']} bytes)")
    except (KeyError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"Terminal patch creation failed: {exc}\n")


if __name__ == "__main__":
    main()
