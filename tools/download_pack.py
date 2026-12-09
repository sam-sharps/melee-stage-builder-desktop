#!/usr/bin/env -S uv run python
"""Build the pinned Stage Builder asset profile from creator downloads and local originals."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
from typing import NamedTuple
import shutil
import subprocess
import tempfile
import zipfile

import assets
from extract_gamecube_iso_file import read_fst
from pack_progress import Progress
import pack_inputs
import terminal_patch

ROOT = Path(__file__).resolve().parents[1]
# Digest of the sorted input-record and per-source recipe names and contents in the locked commit.
CATALOG_DIGEST = "bd93cdb9840a1cbfb4ae753f748375a0f2f80b1adec5dbfcb4023aecdd6bb88d"


# These original web captures document the historical pack and are local source inputs.
DOCUMENTARY_PAGES = {pack_inputs.MANGO_EVIDENCE_DIR + name for name in pack_inputs.LOCAL_MANGO_PAGES}


class MangoTrack(NamedTuple):
    title: str
    source: str
    song: str


MANGO = "stage-editor/external-stages/mango_2010/"
MANGO_TRACKS = {
    "mango_2010:ffx_battle_theme_square_enix_original_ost_webm": MangoTrack(
        "Final Fantasy X Battle Theme", MANGO + "source-audio/ffx-battle-theme--square-enix-original-ost.webm",
        MANGO + "audio/ExMangoFFX.hps"),
    "mango_2010:beat_to_wonderland_dj_excellence_bootleg_webm": MangoTrack(
        "Beat to Wonderland", MANGO + "source-audio/beat-to-wonderland--dj-excellence-bootleg.webm",
        MANGO + "audio/ExMangoBeat.hps"),
}
ARCHIVAL_AND_AUDIO = DOCUMENTARY_PAGES | {p for track in MANGO_TRACKS.values() for p in (track.source, track.song)}


def playable_ready(all_rows, selected_rows, missing_paths):
    return len(all_rows) == len(selected_rows) == 967 and not missing_paths


def read_catalog(catalog):
    profile = assets.load_profile(ROOT, catalog)
    ids = sorted({s for row in profile["files"] for s in row["source_ids"]})
    records = [f"{folder}/{sid}.json" for folder in ("catalog", "recipes") for sid in ids]
    digest = hashlib.sha256()
    sources, recipes = {}, {}
    for name in sorted(records):
        data = assets.safe_path(catalog, name).read_bytes()
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        mapping = sources if name.startswith("catalog/") else recipes
        mapping[Path(name).stem] = json.loads(data)
    if digest.hexdigest() != CATALOG_DIGEST:
        raise ValueError("source records or recipes differ from this version's pinned metadata")
    return profile, sources, recipes


def files_by_size(dirs, sizes):
    result = defaultdict(list)
    for directory in dirs:
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"Local inputs must be regular directories: {directory}")
        for parent, subdirs, files in os.walk(directory):
            subdirs[:] = [s for s in subdirs if not s.startswith(".") and not (Path(parent) / s).is_symlink()]
            for filename in files:
                path = Path(parent) / filename
                if not path.is_symlink() and path.is_file() and path.stat().st_size in sizes:
                    result[path.stat().st_size].append(path)
    return result


class Outputs:
    def __init__(self, root, rows, progress=None, *, separate_disc=None):
        self.progress = progress
        self.root = root
        self.rows = rows
        self.pending = {}
        self.by_digest = defaultdict(list)
        self.sizes = set()
        self.receipts = {}
        for index, row in enumerate(rows):
            name = row["path"]
            if progress:
                progress.update("Checking installed files", Path(name).name, index, len(rows), "files")
            if separate_disc and name.startswith("iso/") and name.lower().endswith(".iso"):
                if row["sha256"] != separate_disc:
                    raise ValueError("The asset catalog and the required retail disc disagree.")
                self.receipts[name] = "verified separate retail ISO"
                continue
            target = assets.safe_path(root, name)
            if target.exists():
                assets.verify_existing(target, row)
                self.receipts[name] = "existing verified output"
            else:
                self.pending[name] = row
                self.by_digest[row["sha256"]].append(row)
                self.sizes.add(row["size"])

    def publish(self, row, origin, writer):
        if row["path"] not in self.pending:
            return
        target = assets.safe_path(self.root, row["path"])
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".prepare-") as td:
            tmp = Path(td) / "asset"
            writer(tmp)
            if not assets.matches(tmp, row):
                raise ValueError("prepared output failed profile verification: " + row["path"])
            assets.safe_path(self.root, row["path"])
            try:
                assets.install_if_missing(tmp, target, row)
            except FileExistsError:
                assets.verify_existing(target, row)
        self.receipts[row["path"]] = origin
        del self.pending[row["path"]]
        if self.progress:
            self.progress.update("Preparing pack files", Path(row["path"]).name, len(self.receipts), len(self.rows), "files")

    def file(self, path, sha, origin):
        for row in self.by_digest.get(sha, []):
            self.publish(row, origin, lambda dest: shutil.copyfile(path, dest))

    def emit(self, data, origin):
        if len(data) in self.sizes:
            sha = hashlib.sha256(data).hexdigest()
            for row in self.by_digest.get(sha, []):
                self.publish(row, origin, lambda dest: dest.write_bytes(data))

    def disc(self, path, sid):
        with path.open("rb") as disc:
            for entry in read_fst(disc):
                if not entry.is_dir and entry.size in self.sizes:
                    disc.seek(entry.file_offset)
                    self.emit(disc.read(entry.size), f"disc {sid}: {entry.path}")

    def archive(self, path, sid):
        if not zipfile.is_zipfile(path):
            return
        with zipfile.ZipFile(path) as archive:
            for member in archive.infolist():
                if not member.is_dir() and member.file_size in self.sizes:
                    self.emit(archive.read(member), f"archive {sid}: {member.filename}")


def collect_optional_members(source, archive_path, inputs, cache):
    """Give the generation recipes independently pinned members, without unpacking file names."""
    wanted = {i["size"]: [] for i in source["inputs"] if not i.get("required", True) and i["id"] != "patch"}
    if not wanted or not zipfile.is_zipfile(archive_path):
        return
    for item in source["inputs"]:
        if not item.get("required", True) and item["id"] != "patch":
            wanted[item["size"]].append(item)
    with zipfile.ZipFile(archive_path) as archive:
        for member in archive.infolist():
            if member.file_size not in wanted:
                continue
            data = archive.read(member)
            sha = hashlib.sha256(data).hexdigest()
            for item in wanted[member.file_size]:
                key = source["id"], item["id"]
                if key in inputs or item["hashes"]["sha256"] != sha:
                    continue
                dest = assets.safe_path(cache, item["vault_path"])
                dest.parent.mkdir(parents=True, exist_ok=True)
                row = {"path": item["vault_path"], "size": item["size"], "sha256": sha}
                if not dest.exists():
                    with tempfile.TemporaryDirectory(dir=dest.parent) as td:
                        tmp = Path(td) / "member"
                        tmp.write_bytes(data)
                        try:
                            assets.install_if_missing(tmp, dest, row)
                        except FileExistsError:
                            pass
                assets.verify_existing(dest, row)
                inputs[key] = dest


def load_overrides():
    path = ROOT / "tools/pack_sources.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text())
    if data["schema"] != "melee.pack-acquisition/v1":
        raise ValueError("unsupported download source manifest")
    return data["inputs"]


def generate(writer, paths, donors):
    if not writer.pending.keys() - DOCUMENTARY_PAGES:
        return
    import pack_generated
    pack_generated.generate(writer.root, list(writer.pending.values()), paths, donors, writer.emit)


def is_previous_report(path):
    if not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
        return False
    try:
        previous = json.loads(path.read_bytes())
    except (ValueError, UnicodeError):
        return False
    return isinstance(previous, dict) and previous.get("schema") == "melee.pack-build/v1"


@contextmanager
def player_tool_environment(directory, selected, sources, recipes, offline, terminal_delta=False, portrait_rendering=True, progress=None):
    import pack_tools
    groups = []
    if terminal_delta or any(pack_inputs.donor_spec(sources[sid], recipes[sid]) for sid in selected):
        groups.append("patches")
    if "mango_2010" in selected:
        groups.append("audio")
    if portrait_rendering and "animelee_dbz_costumes" in selected:
        groups.append("portraits")
    if not groups:
        yield
        return
    if directory.is_symlink():
        raise ValueError("Tool installation directory cannot be a symbolic link")
    options = {"progress": progress} if progress and progress.path else {}
    paths, issues = pack_tools.prepare(directory.resolve(), groups, offline=offline, **options)
    # Local recordings can still be converted if the YouTube helper is unavailable.
    issues.pop("yt-dlp", None)
    if issues:
        raise ValueError("Tool preparation failed: " + " | ".join(f"{name}: {error}" for name, error in sorted(issues.items())))
    with tool_environment(paths):
        yield


@contextmanager
def tool_environment(paths):
    import pack_tools
    updates = {k: v for k, v in pack_tools.environment(paths).items() if os.environ.get(k) != v}
    previous = {k: os.environ.get(k) for k in updates}
    os.environ.update(updates)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def build(args, profile, sources, recipes, creator_dirs, stack, catalog):
    requested = set(args.source or sources)
    if requested - sources.keys():
        raise ValueError("unknown source: " + ", ".join(sorted(requested - sources.keys())))
    selected = requested.copy()
    while more := {s for sid in selected for s in sources[sid]["dependencies"]} - selected:
        selected.update(more)
    rows = [r for r in profile["files"] if set(r["source_ids"]) <= selected and requested.intersection(r["source_ids"])]
    progress = Progress(getattr(args, "progress_file", None))
    progress.update("Verifying your Melee ISO", args.iso.name if args.iso else "")
    if args.iso and not pack_inputs.file_matches(args.iso, sources["melee_ntsc_1_02"]["inputs"][0]):
        raise ValueError("--iso does not match the pinned clean NTSC-U 1.02 disc")
    if not args.iso and "melee_ntsc_1_02" in selected:
        raise ValueError("Supply your clean Melee NTSC-U 1.02 disc with --iso")
    progress.update("Checking installed files")
    separate_disc = (sources["melee_ntsc_1_02"]["inputs"][0]["hashes"]["sha256"]
                     if args.iso and getattr(args, "separate_iso", False) else None)
    writer = Outputs(args.output, rows, progress, separate_disc=separate_disc)
    overrides = load_overrides()
    inputs, notes, errors, warnings, missing_inputs = {}, {}, {}, {}, {}
    if creator_dirs:
        from creator_inputs import inventory
        for directory in creator_dirs:
            for name in inventory():
                candidate = assets.safe_path(directory, name)
                if candidate.is_file():
                    inputs["creator_inputs", name] = candidate
    args.cache.mkdir(parents=True, exist_ok=True)
    args.output.mkdir(parents=True, exist_ok=True)
    auxiliary = [(r["source_ids"][0], item) for r in rows if (item := pack_inputs.auxiliary_original(r))]
    sizes = {i["size"] for sid in selected for i in sources[sid]["inputs"]} | {i["size"] for _, i in auxiliary}
    terminal = terminal_patch.load(profile) if terminal_patch.SOURCE in selected else None
    if terminal:
        sizes.add(terminal[0]["size"])
    by_size = files_by_size([*args.input_dir, *creator_dirs], sizes)
    # Supplement inputs are opt-in exact outputs. Attribute them separately from reproduction.
    supplements = [(path, "creator supplement") for path in creator_dirs]
    supplements += [(path, "supplied prepared file") for path in args.prepared_dir]
    for directory, origin in supplements:
        for row in list(writer.pending.values()):
            path = assets.safe_path(directory, row["path"])
            if path.is_file() and assets.matches(path, row):
                writer.file(path, row["sha256"], origin)
    terminal_disc_needed = False
    patch_path, patch_origin, patch_error = None, None, None
    if terminal:
        spec, members = terminal
        terminal_disc_needed = any(row["path"] in writer.pending for _, row in members)
        if terminal_disc_needed:
            try:
                patch_path, patch_origin = terminal_patch.acquire(
                    spec, args.terminal_patch_url, by_size, args.cache, args.offline,
                    [terminal_patch.METADATA.parent, ROOT, catalog])
            except (ValueError, OSError) as exc:
                patch_error = str(exc)
    required_pending = bool(writer.pending.keys() - ARCHIVAL_AND_AUDIO)
    if (args.tool_dir and not required_pending and not args.offline and not shutil.which("yt-dlp")
            and any(track.source in writer.pending for track in MANGO_TRACKS.values())):
        import pack_tools
        if not args.tool_dir.is_symlink():
            paths, issues = pack_tools.prepare(args.tool_dir, ["recordings"], progress=progress)
            if paths:
                stack.enter_context(tool_environment(paths))
            if "yt-dlp" in issues:
                progress.issue("Recording downloader: " + issues["yt-dlp"])
    if args.tool_dir and required_pending:
        import pack_tools
        stack.enter_context(player_tool_environment(args.tool_dir, selected, sources, recipes, args.offline,
                                                    terminal_delta=patch_path is not None,
                                                    portrait_rendering=any(map(pack_tools.is_portrait_render, writer.pending)), progress=progress))
    if patch_path:
        try:
            progress.update("Applying stage patch", "Terminal V2")
            terminal_patch.unpack(patch_path, args.iso, spec, members, args.cache, writer.emit)
            inputs[terminal_patch.SOURCE, terminal_patch.KEY] = patch_path
            notes[f"{terminal_patch.SOURCE}:{terminal_patch.KEY}"] = patch_origin
            terminal_disc_needed = False
        except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            patch_error = str(exc)
    if writer.pending:
        def resolve(job):
            sid, item = job
            if sid == "melee_ntsc_1_02":
                return args.iso, "supplied retail ISO"
            label = f"{sid}:{item['id']}"
            track = MANGO_TRACKS.get(label)
            if track and track.source in writer.receipts:
                return assets.safe_path(writer.root, track.source), "verified output original"
            override = overrides.get(label, {})
            if override.get("project_path"):
                supplied = assets.safe_path(ROOT, override["project_path"])
                if pack_inputs.file_matches(supplied, item):
                    return supplied, "supplied project source"
            filename = Path(item.get("filename") or item["vault_path"]).name
            name = f"{sources[sid].get('title', sid)} · {filename}"
            try:
                return pack_inputs.acquire(sid, item, args.cache, by_size, overrides,
                                           args.offline or not item.get("required", True),
                                           on_bytes=lambda count, total: progress.transfer(name, count, total),
                                           on_retry=lambda n, limit: progress.transfer(name, 0, 0,
                                                                                     f"{name} (retry {n} of {limit})"))
            finally:
                progress.finish_transfer(name)

        jobs = []
        for sid in sorted(selected):
            if sid == terminal_patch.SOURCE and not terminal_disc_needed:
                continue
            for item in sources[sid]["inputs"]:
                track = MANGO_TRACKS.get(f"{sid}:{item['id']}")
                if track:
                    if track.source in writer.pending or track.song in writer.pending:
                        jobs.append((sid, item))
                elif required_pending and (item.get("required", True) or item["size"] in by_size):
                    jobs.append((sid, item))
        jobs += [(sid, item) for sid, item in auxiliary
                 if any(r["path"] in writer.pending for r in writer.by_digest[item["hashes"]["sha256"]])]
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [(sid, item, pool.submit(resolve, (sid, item))) for sid, item in jobs]
            for index, (sid, item, future) in enumerate(futures, 1):
                title = sources[sid].get("title", sid)
                filename = item.get("filename") or Path(item["vault_path"]).name
                progress.update("Checking source files", f"{title} · {filename}", index - 1, len(futures), "files")
                key = sid, item["id"]
                label = ":".join(key)
                try:
                    path, origin = future.result()
                except (OSError, ValueError) as exc:
                    if item.get("required", True):
                        errors[label] = str(exc)
                        progress.issue(f"Required: {filename} — {exc}")
                        missing_inputs[label] = {"filename": filename, "source": title,
                                                 "optional_for_play": False,
                                                 "size": item["size"], "hashes": item["hashes"]}
                        if key == (terminal_patch.SOURCE, "disc") and patch_error:
                            default_hint = terminal_patch.original(spec, [])["acquisition"]["reason"]
                            if patch_error != default_hint:
                                errors[label] += f" Stage patch alternative: {patch_error}"
                            missing_inputs[label]["alternative"] = {
                                "filename": spec["filename"], "size": spec["size"], "hashes": {"sha256": spec["sha256"]}}
                    continue
                inputs[key] = path
                notes[label] = origin
                writer.file(path, item["hashes"]["sha256"], f"{origin}: {label}")
                if item["id"] == "archive" or path.suffix.lower() == ".zip":
                    writer.archive(path, sid)
                    collect_optional_members(sources[sid], path, inputs, args.cache)
        for sid in sorted(selected):
            if not writer.pending.keys() - ARCHIVAL_AND_AUDIO:
                break
            progress.update("Preparing stage assets", sources[sid].get("title", sid), len(writer.receipts), len(rows), "files")
            try:
                donor = args.iso if sid == "melee_ntsc_1_02" else None
                with pack_inputs.decoded_donor(sources[sid], recipes[sid], inputs, args.iso, args.cache) as decoded:
                    donor = decoded or donor
                    if donor:
                        writer.disc(donor, sid)
                        generate(writer, inputs, {sid: donor, "melee_ntsc_1_02": args.iso})
            except (ValueError, OSError, RuntimeError, ImportError, subprocess.CalledProcessError) as exc:
                errors[f"{sid}:prepare"] = str(exc)
        if args.tool_dir and not required_pending and any(track.song in writer.pending and track.source in writer.receipts
                                                          for track in MANGO_TRACKS.values()):
            try:
                stack.enter_context(player_tool_environment(args.tool_dir, {"mango_2010"}, sources, recipes, args.offline, progress=progress))
            except (ValueError, OSError) as exc:
                errors["mango_2010:audio_tools"] = str(exc)
        try:
            if "mango_2010:audio_tools" not in errors:
                generate(writer, inputs, {"melee_ntsc_1_02": args.iso} if args.iso else {})
        except (ValueError, OSError, RuntimeError, ImportError, subprocess.CalledProcessError) as exc:
            errors["generate"] = str(exc)
        if writer.pending.keys() - ARCHIVAL_AND_AUDIO:
            try:
                import pack_components
                progress.update("Preparing stage geometry", "", len(writer.receipts), len(rows), "files")
                pack_components.generate(writer.root, list(writer.pending.values()), writer.emit, iso=args.iso)
            except (ValueError, OSError, RuntimeError, ImportError, subprocess.CalledProcessError) as exc:
                errors["stage_components"] = str(exc)
    for label, track in MANGO_TRACKS.items():
        if track.source not in writer.pending and track.song not in writer.pending:
            continue
        if label in errors:
            reason = errors[label]
        else:
            reason = "the pinned song could not be encoded; check the audio tools"
        status = "track unavailable" if track.song in writer.pending else "historical WebM unavailable"
        errors[label] = (f"{track.title} — {status}: {reason}. "
                           f"Retry, or supply {Path(track.source).name} via --input-dir.")
    lock = assets.load_lock(ROOT)
    return {"schema": "melee.pack-build/v1", "profile": profile["profile"], "profile_sha256": lock["profile_sha256"],
            "catalog_commit": lock["catalog_commit"],
            "selected_sources": sorted(requested), "required_outputs": len(rows), "verified": len(writer.receipts),
            "complete": not writer.pending, "playable_ready": playable_ready(profile["files"], rows, writer.pending),
            "inputs": notes, "missing_inputs": missing_inputs, "issues": errors, "warnings": warnings, "outputs": writer.receipts,
            "missing": [{"path": r["path"], "size": r["size"], "sha256": r["sha256"], "source_ids": r["source_ids"],
                         "optional_for_play": False} for r in writer.pending.values()]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, help="Directory holding the pinned catalog, recipes and profiles")
    parser.add_argument("--iso", type=Path, help="Your unmodified NTSC-U 1.02 disc")
    parser.add_argument("--cache", type=Path, default=ROOT / ".runtime/pack-downloads")
    parser.add_argument("--tool-dir", type=Path, help="Prepare and use pinned patch, audio and portrait tools in this directory")
    parser.add_argument("--output", type=Path, default=ROOT / ".runtime/rebuilt-pack", help="Destination for code-relative build inputs")
    parser.add_argument("--separate-iso", action="store_true", help="Verify the supplied disc in place and leave it outside the asset workspace")
    parser.add_argument("--source", action="append", help="Build only this source's profile rows (repeatable)")
    parser.add_argument("--terminal-patch-url", action="append", default=[], metavar="URL",
                        help="Verified Terminal V2 stage-only xdelta mirror (HTTPS, or loopback HTTP for local testing; repeatable)")
    parser.add_argument("--input-dir", type=Path, action="append", default=[], help="Search this folder for verified original inputs")
    parser.add_argument("--prepared-dir", type=Path, action="append", default=[], help="Explicit supplement with already prepared, code-relative files")
    parser.add_argument("--creator-inputs", type=Path, action="append", default=[], help="Verified creator-inputs folder or ZIP (repeatable)")
    parser.add_argument("--progress-file", type=Path, help="Update the desktop status during setup")
    parser.add_argument("--report", type=Path, help="Write detailed JSON input and output receipts")
    parser.add_argument("--offline", action="store_true", help="Use only verified cached and supplied files")
    parser.add_argument("--list", action="store_true", help="List included sources without downloading")
    parser.add_argument("--export-catalog", type=Path, help="Copy the pinned payload-free metadata for a standalone distribution")
    args = parser.parse_args(argv)
    try:
        for mirror in args.terminal_patch_url:
            pack_inputs.validate_patch_url(mirror)
        lock = assets.load_lock(ROOT)
        bundled = ROOT / "asset-catalog"
        catalog = args.catalog or bundled
        if not args.catalog and not bundled.is_dir() and hasattr(assets, "default_checkout"):
            catalog = assets.default_checkout(ROOT, lock, "catalog")
        profile, sources, recipes = read_catalog(catalog)
        if args.export_catalog:
            names = [lock["profile_path"]] + [f"{folder}/{sid}.json" for sid in sources for folder in ("catalog", "recipes")]
            for name in names:
                src = assets.safe_path(catalog, name)
                dst = assets.safe_path(args.export_catalog, name)
                if dst.exists() and dst.read_bytes() != src.read_bytes():
                    raise ValueError(f"metadata destination differs: {name}")
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with dst.open("xb") as fp:
                        fp.write(src.read_bytes())
            print(f"Exported {len(names)} verified metadata files")
            return 0
        if args.list:
            for sid, source in sources.items():
                print(f"{sid}\t{source['title']}\t{source['version']}")
            return 0
        if any(p.is_symlink() for p in [args.cache, args.output, *args.prepared_dir]):
            raise ValueError("cache, output, and prepared roots cannot be symlinks")
        with ExitStack() as stack:
            creator_dirs = []
            if args.creator_inputs:
                from creator_inputs import verified_inputs
                creator_dirs = [stack.enter_context(verified_inputs(path)) for path in args.creator_inputs]
            result = build(args, profile, sources, recipes, creator_dirs, stack, catalog)
        if args.report:
            if args.report.is_symlink() or args.report.exists() and not is_previous_report(args.report):
                raise ValueError(f"report destination is an existing unrelated file: {args.report}")
            args.report.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".pack-report-", dir=args.report.parent, delete=False) as fp:
                json.dump(result, fp, indent=2)
                fp.write("\n")
                name = fp.name
            os.replace(name, args.report)
        print(f"Verified {result['verified']} of {result['required_outputs']} output files for {result['profile']}.")
        for key, issue in result["issues"].items():
            print(f"  {key}: {issue}")
        for key, warning in result["warnings"].items():
            print(f"  Warning ({key}): {warning}")
        if result["missing"]:
            print(f"  {len(result['missing'])} missing outputs; use --report for paths and required hashes.")
        return 0 if result["complete"] else 1
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        Progress(args.progress_file).update("Asset setup failed", str(exc), state="error", issues=[f"Required: {exc}"])
        parser.exit(2, f"Pack build failed: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
