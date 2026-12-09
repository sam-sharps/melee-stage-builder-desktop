"""Shared discovery helpers for a local clean Melee Rev 2 ISO."""

from __future__ import annotations

from pathlib import Path


EXPECTED_GAME_ID = "GALE01"
EXPECTED_REVISION = 2


class IsoDiscoveryError(RuntimeError):
    """Raised when local ISO auto-discovery cannot choose one valid candidate."""


def read_disc_identity(path: Path) -> tuple[str, int]:
    try:
        with path.open("rb") as handle:
            header = handle.read(8)
    except OSError as error:
        raise RuntimeError(f"could not read disc header: {error}") from error
    if len(header) != 8:
        raise RuntimeError("file is too small to contain a GameCube disc header")
    return header[:6].decode("ascii", errors="replace"), header[7]


def candidate_validation_error(path: Path) -> str | None:
    try:
        game_id, revision = read_disc_identity(path)
    except RuntimeError as error:
        return str(error)
    if game_id != EXPECTED_GAME_ID or revision != EXPECTED_REVISION:
        return (
            f"expected {EXPECTED_GAME_ID} revision {EXPECTED_REVISION}, "
            f"got {game_id} revision {revision}"
        )
    return None


def direct_iso_candidates(iso_dir: Path) -> list[Path]:
    if not iso_dir.is_dir():
        return []
    return sorted(
        path.resolve()
        for path in iso_dir.iterdir()
        if path.is_file() and path.suffix.lower() == ".iso"
    )


def discover_melee_rev2_iso(
    iso_dir: Path,
    *,
    selection_hint: str,
) -> Path:
    resolved_dir = iso_dir.expanduser().resolve()
    candidates = direct_iso_candidates(resolved_dir)
    if not candidates:
        raise IsoDiscoveryError(
            f"No .iso files found directly under {resolved_dir}. Add a clean "
            f"Melee Rev 2 ISO or select one with {selection_hint}."
        )

    valid: list[Path] = []
    invalid: list[tuple[Path, str]] = []
    for candidate in candidates:
        error = candidate_validation_error(candidate)
        if error is None:
            valid.append(candidate)
        else:
            invalid.append((candidate, error))

    if len(valid) == 1:
        return valid[0]
    if len(valid) > 1:
        choices = "\n".join(f"  - {path}" for path in valid)
        raise IsoDiscoveryError(
            "Multiple valid Melee Rev 2 ISOs were found directly under "
            f"{resolved_dir}:\n{choices}\nSelect one with {selection_hint}."
        )

    details = "\n".join(f"  - {path}: {error}" for path, error in invalid)
    raise IsoDiscoveryError(
        "No valid Melee Rev 2 ISO "
        f"({EXPECTED_GAME_ID}, revision {EXPECTED_REVISION}) was found directly "
        f"under {resolved_dir}:\n{details}\nSelect one with {selection_hint}."
    )
