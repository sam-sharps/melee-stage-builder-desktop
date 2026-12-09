"""Verified immutable build artifacts; inputs are hashed once per build session.

The cache is disposable. It never owns authored stages, card saves, or the live
ISO. A missing/corrupt entry is a miss, and publication uses a sibling rename.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
_current = ContextVar("stage_build_cache", default=None)


def json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def atomic_write(path: Path, content: bytes):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.read_bytes() == content:
        return
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class BuildCache:
    def __init__(self, root: Path | None = None):
        self.root = Path(root or os.environ.get("MELEE_BUILD_CACHE_DIR") or ROOT / ".runtime/build-cache/v1")
        self._fingerprints = {}
        self._shared = {}
        self.counts = {}
        self.timings = {}
        self._used = set()
        self._inputs = {}
        self._published = set()

    def fingerprint(self, path):
        path = Path(path).resolve()
        if not path.is_file():
            return {"path": str(path), "missing": True}
        before = path.stat()
        stamp = (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        saved = self._fingerprints.get(str(path))
        if saved is not None and saved[0] == stamp:
            return saved[1]
        sha = hashlib.sha256()
        sha1 = hashlib.sha1()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                sha.update(chunk)
                sha1.update(chunk)
        after = path.stat()
        if stamp != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise RuntimeError(f"Build input changed while it was read: {path}")
        result = {"path": str(path), "size": before.st_size, "sha256": sha.hexdigest(), "sha1": sha1.hexdigest()}
        self._fingerprints[str(path)] = (stamp, result)
        return result

    def files_key(self, paths):
        return digest([self.input_fingerprint(p) for p in sorted(set(map(Path, paths)), key=str)])

    def input_fingerprint(self, path):
        result = self.fingerprint(path)
        resolved = str(Path(path).resolve())
        stamp = self._fingerprints.get(resolved, (None,))[0] if Path(path).is_file() else None
        if resolved in self._inputs and self._inputs[resolved] != stamp:
            self.check_inputs()
        self._inputs[resolved] = stamp
        return result

    def read_json_input(self, path):
        """Read JSON against the same file version used by the input guard."""
        path = Path(path)
        self.input_fingerprint(path)
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        finally:
            # A save between fingerprinting and reading must not bind the new
            # bytes (or their references) to an earlier cache key.
            self.check_inputs(paths=[str(path.resolve())])
        return value

    def check_inputs(self, *, paths=None):
        for name in self._inputs if paths is None else paths:
            stamp = self._inputs[name]
            try:
                path = Path(name)
                stat = path.stat()
                actual = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) if path.is_file() else None
            except FileNotFoundError:
                actual = None
            if actual != stamp:
                for folder in self._published:
                    shutil.rmtree(folder, ignore_errors=True)
                raise RuntimeError(f"Build input changed during compilation; retry the build: {name}")

    def asset_key(self, raw_dir: Path | None = None):
        """Conservative library closure, separate from authored stages and C/DOL.

        A library change invalidates all stage assets initially. Stage JSONs are
        separate keys, so ordinary editing invalidates only the changed stage.
        """
        raw = Path(raw_dir or os.environ.get("MELEE_STAGE_BUILDER_RAW_DIR") or ROOT / ".runtime/stage-builder/raw").resolve()
        cache_key = str(raw)
        if cache_key not in self._shared:
            editor = ROOT / "stage-editor"
            paths = [ROOT / "pyproject.toml", ROOT / "uv.lock"]
            paths += [p for p in editor.glob("*.py") if p.name != "web_api.py"]
            paths += [ROOT / "tools" / name for name in (
                "build_artifact_cache.py", "build_publication.py", "meta_stage_compiler.py", "meta_stage_templates.py",
                "build_stage_iso.py", "stage_icon_renderer.py", "palette_package_migration.py",
                "ingame_collision_import.py", "verify_meta_stage_runtime.py",
                "custom_sss_layout.py",
                "external_stage_catalog.py", "stage_skin_catalog.py", "stage_gx_storage.py", "stage_animation_loops.py", "stage_folders.py", "music_catalog.py", "generate_ingame_music_catalog.py",
            )]
            for folder in (editor / "components", editor / "external-stages", editor / "blocks", raw, raw.parent / "blocks"):
                if folder.is_dir():
                    paths.extend(p for p in folder.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
            self._shared[cache_key] = self.files_key(paths)
        return self._shared[cache_key]

    def stage_key(self, data, *, stage_path: Path | None = None, raw_dir: Path | None = None, extra=None):
        # Include arbitrary external references as well as the managed library.
        # JSON references are followed recursively; paths are relative to the
        # authoring file, project, or stage-editor, just as the builder resolves.
        seen = set()
        if stage_path is not None and Path(stage_path).is_file():
            self.input_fingerprint(stage_path)
        def walk(value, base):
            if isinstance(value, dict):
                for child in value.values():
                    walk(child, base)
            elif isinstance(value, list):
                for child in value:
                    walk(child, base)
            elif isinstance(value, str) and len(value) < 4096 and "://" not in value:
                candidate = Path(value)
                try:
                    candidate = candidate.expanduser()
                except RuntimeError:
                    # Discovery also sees labels; leave unresolved text alone.
                    # A real unsupported source path is rejected by the builder.
                    pass
                if candidate.suffix.lower() not in {".json", ".dat", ".usd", ".tpl", ".png", ".jpg", ".jpeg", ".webp", ".hps"}:
                    return
                choices = [candidate] if candidate.is_absolute() else [base / candidate, ROOT / candidate, ROOT / "stage-editor" / candidate]
                for path in choices:
                    path = path.resolve()
                    if path in seen:
                        continue
                    seen.add(path)
                    if path.is_file() and path.suffix.lower() == ".json":
                        try:
                            walk(self.read_json_input(path), path.parent)
                        except (ValueError, UnicodeError):
                            pass  # The real builder reports malformed sources.
        walk(data, Path(stage_path).resolve().parent if stage_path else ROOT)
        return digest({"data": data, "library": self.asset_key(raw_dir), "references": self.files_key(seen), "extra": extra})

    def _count(self, namespace, kind):
        row = self.counts.setdefault(namespace, {"hits": 0, "misses": 0, "corrupt": 0})
        row[kind] = row.get(kind, 0) + 1

    def load(self, namespace, key, *, count=True):
        folder = self.root / namespace / key
        try:
            record = json.loads((folder / "entry.json").read_text(encoding="utf-8"))
            if not isinstance(record, dict) or record.get("key") != key or record.get("schema") != 1:
                raise ValueError("cache entry identity mismatch")
            if not isinstance(record.get("files"), dict):
                raise ValueError("invalid artifact inventory")
            files = {}
            for name, expected in record["files"].items():
                if Path(name).name != name:
                    raise ValueError("invalid artifact name")
                content = (folder / name).read_bytes()
                if len(content) != expected["size"] or hashlib.sha256(content).hexdigest() != expected["sha256"]:
                    raise ValueError("cache artifact checksum mismatch")
                files[name] = content
            metadata = json.loads(files.pop("metadata.json"))
        except (OSError, ValueError, KeyError, TypeError):
            if count:
                self._count(namespace, "misses")
                if folder.exists():
                    self._count(namespace, "corrupt")
            return None
        if count:
            self._count(namespace, "hits")
        self._used.add(folder)
        return files, metadata

    def store(self, namespace, key, files, metadata=None):
        parent = self.root / namespace
        parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".pending-", dir=parent))
        try:
            artifacts = {**files, "metadata.json": json_bytes(metadata)}
            manifests = {}
            for name, content in artifacts.items():
                if Path(name).name != name or name == "entry.json":
                    raise ValueError("invalid artifact name")
                (temporary / name).write_bytes(content)
                manifests[name] = {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
            (temporary / "entry.json").write_bytes(json_bytes({"schema": 1, "key": key, "files": manifests}))
            target = parent / key
            if target.exists():
                if self.load(namespace, key, count=False) is not None:
                    return  # Valid entries are immutable, even across builders.
                quarantine = temporary.with_name(temporary.name + "-corrupt")
                try:
                    target.rename(quarantine)
                except FileNotFoundError:
                    pass  # Another builder already quarantined this entry.
                else:
                    shutil.rmtree(quarantine)
            try:
                temporary.rename(target)
                self._published.add(target)
            except OSError:
                # Concurrent standalone builders may publish the same key.
                if self.load(namespace, key, count=False) is None:
                    raise
            self._used.add(target)
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)

    def prune(self, max_bytes=2 * 1024 ** 3):
        """Bound disposable artifacts to 2 GiB; never cache whole ISO images.

        Touch directories, not artifact bytes. Only complete entries underneath
        the cache are candidates, and eviction cannot change copied live outputs.
        """
        for path in self._used:
            try:
                os.utime(path, None)
            except OSError:
                pass
        entries = []
        for record in self.root.glob("*/*/entry.json"):
            folder = record.parent
            if folder.is_symlink():
                continue
            try:
                size = sum(p.stat().st_size for p in folder.iterdir() if p.is_file())
                entries.append((folder.stat().st_mtime_ns, size, folder))
            except OSError:
                continue
        total = sum(size for _, size, _ in entries)
        for _, size, folder in sorted(entries):
            if total <= max_bytes:
                break
            try:
                shutil.rmtree(folder)
            except OSError:
                continue
            total -= size

    @contextmanager
    def measure(self, name):
        start = time.perf_counter()
        try:
            yield
        finally:
            self.timings[name] = self.timings.get(name, 0.0) + time.perf_counter() - start

    def report(self):
        return {"cache": {name: dict(counts) for name, counts in self.counts.items()},
                "timings_seconds": {name: round(value, 4) for name, value in self.timings.items()}}


def current():
    return _current.get()


@contextmanager
def session():
    existing = current()
    if existing is not None:
        yield existing
        return
    cache = BuildCache()
    token = _current.set(cache)
    try:
        yield cache
    finally:
        _current.reset(token)
        cache.prune()


def cached_build(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with session() as cache, cache.measure(function.__name__):
            result = function(*args, **kwargs)
            cache.check_inputs()
            return result
    return wrapped
