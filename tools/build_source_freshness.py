"""Content receipts for the source-linked game executable.

Capacity alone does not establish that a DOL was built from current source.
The receipt includes source, build settings and outputs; missing receipts force
one normal incremental compiler run. Generated build directories are excluded.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

SCHEMA = "melee.source-build-receipt/v2"


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_paths(decomp: Path) -> dict[str, Path]:
    decomp = decomp.resolve()
    paths = [decomp / "configure.py", decomp / "orig/GALE01/sys/main.dol"]
    for folder in ("src", "libs", "config", "tools"):
        paths.extend(p for p in (decomp / folder).rglob("*") if p.is_file()
                     and not {"__pycache__", ".git", "target"}.intersection(p.parts)
                     and p.suffix not in {".pyc", ".pyo"})
    result = {path.relative_to(decomp).as_posix(): path for path in paths}
    for name in ("build_source_freshness.py", "build_decomp_dol.py", "ensure_meta_bundle_capacity.py"):
        result[f"@builder/{name}"] = Path(__file__).with_name(name)
    return result


def _input_hashes(paths: dict[str, Path]) -> dict[str, str]:
    return {name: file_hash(path) if path.is_file() else "missing"
            for name, path in sorted(paths.items())}


def _fingerprint(inputs: dict[str, str]) -> str:
    # Sort normalized names, not host Path objects (Windows compares those
    # case-insensitively). Identical sources then have identical receipts.
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def source_fingerprint(decomp: Path) -> str:
    return _fingerprint(_input_hashes(_source_paths(decomp)))


def _receipt_path(offsets: Path) -> Path:
    return offsets.with_name("source-build-receipt.json")


def _state(decomp: Path, dol: Path, offsets: Path, inputs: dict[str, str] | None = None) -> dict:
    inputs = inputs if inputs is not None else _input_hashes(_source_paths(decomp))
    return {"schema": SCHEMA, "source": _fingerprint(inputs), "inputs": inputs,
            "settings": file_hash(offsets.with_name("custom-build-options.json")),
            "dol": file_hash(dol), "offsets": file_hash(offsets)}


def prepare_build(decomp: Path, dol: Path, offsets: Path) -> str:
    """Make content changes visible to Ninja, including backdated copies.

    Ninja already knows source/header dependencies, but ordinarily compares
    mtimes. Refresh only changed inputs that predate existing outputs. A legacy
    or missing receipt conservatively refreshes all inputs once; subsequent
    builds keep normal incremental reuse. Source bytes are never rewritten.
    """
    paths = _source_paths(decomp)
    inputs = _input_hashes(paths)
    try:
        previous = json.loads(_receipt_path(offsets).read_text())
    except (OSError, ValueError):
        previous = None
    known = (isinstance(previous, dict) and previous.get("schema") == SCHEMA
             and isinstance(previous.get("inputs"), dict)
             and all(isinstance(k, str) and isinstance(v, str) for k, v in previous["inputs"].items())
             and previous.get("source") == _fingerprint(previous["inputs"]))
    old_inputs = previous["inputs"] if known else {}
    changed = [path for name, path in paths.items()
               if not name.startswith("@builder/") and inputs[name] != old_inputs.get(name)
               and path.is_file()]
    if changed:
        # Correct future-dated generated files restored from an archive. Do not
        # move source inputs into the future: generator dependencies such as
        # configure.py would keep Ninja's freshly written manifest dirty.
        outputs = [(p, p.stat()) for p in dol.parent.rglob("*") if p.is_file()]
        modified = time.time_ns()
        for path, stamp in outputs:
            if stamp.st_mtime_ns >= modified:
                os.utime(path, ns=(stamp.st_atime_ns, modified - 1_000_000_000))
        newest = max((p.stat().st_mtime_ns for p, _ in outputs), default=0)
        for path in changed:
            before = path.stat()
            if before.st_mtime_ns <= newest or before.st_mtime_ns > modified:
                os.utime(path, ns=(before.st_atime_ns, modified))
                # Verify strict ordering after filesystem rounding (NTFS uses
                # 100 ns units), rather than certifying a skipped compilation.
                if path.stat().st_mtime_ns <= newest:
                    raise RuntimeError(f"Cannot make changed build input newer than cached objects: {path}")
    if known:
        # A damaged generated output can otherwise look newer than every input
        # and get certified again without Ninja regenerating it.
        for name, path in (("dol", dol), ("offsets", offsets)):
            if path.is_file() and file_hash(path) != previous.get(name):
                path.unlink()
    return _fingerprint(inputs)


def is_current(decomp: Path, dol: Path, offsets: Path) -> bool:
    try:
        receipt = json.loads(_receipt_path(offsets).read_text())
        return receipt == _state(decomp, dol, offsets)
    except (OSError, ValueError, TypeError):
        return False


def record(decomp: Path, dol: Path, offsets: Path, *, started_source: str) -> None:
    inputs = _input_hashes(_source_paths(decomp))
    if _fingerprint(inputs) != started_source:
        raise RuntimeError("Melee source changed during compilation. Retry the build.")
    path = _receipt_path(offsets)
    content = json.dumps(_state(decomp, dol, offsets, inputs), indent=2) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=".source-build-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
