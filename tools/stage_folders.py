"""Shared source folders for the browser picker and native stage catalog.

Folder numbers are runtime metadata, never stage identities or package slots.
Authored stages and in-game copies belong to Custom, regardless of their source.
"""

from __future__ import annotations

from collections.abc import Mapping


FOLDERS = (
    ("originals", "Original Neutrals", None),
    ("custom", "Custom", None),
    ("akaneia", "Akaneia", "akaneia_1_0_1"),
    ("beyond_melee", "Beyond Melee", "beyond_melee_1_1_1"),
    ("ace_build", "ACE Build", "ace_build_1_0_1"),
    ("project_rs", "Project RS", "project_rs_1_0"),
    ("terminal", "Terminal", "terminal_v2"),
)
LOGICAL_CAPACITY = 128
SLOTS_PER_PAGE = LOGICAL_CAPACITY


def registry() -> list[dict]:
    return [
        {"id": key, "name": name, "index": index, "source": source}
        for index, (key, name, source) in enumerate(FOLDERS)
    ]


def metadata(folder_id: str) -> dict:
    for index, (key, name, _source) in enumerate(FOLDERS):
        if key == folder_id:
            return {"folder_id": key, "folder_name": name, "folder_index": index}
    raise ValueError(f"Unknown stage folder: {folder_id}")


def for_source(source_id: str) -> dict:
    if source_id in {"mango_2010", "animelee_dbz", "animelee_ce",
                     "jellyfish_fields", "animelee_namek", "night_cherry_blossom",
                     "hello_kitty_yoshis_story"}:
        # These hidden variants belong to their original neutral-stage tiles.
        return metadata("originals")
    for key, _name, source in FOLDERS:
        if source is not None and source == source_id:
            return metadata(key)
    raise ValueError(f"Stage source has no folder: {source_id}")


def for_assignment(entry: Mapping[str, object], *, original: bool = False) -> dict:
    if original:
        return metadata("originals")
    if entry.get("route_kind") == "external":
        return for_source(str(entry["external_source"]))
    return metadata("custom")


def pages(entries: list[Mapping[str, object]]) -> list[dict]:
    """Map existing logical indices to folder pages without changing identity."""
    if len(entries) > LOGICAL_CAPACITY:
        raise ValueError(f"Stage catalog exceeds {LOGICAL_CAPACITY} entries")
    grouped = {key: [] for key, _name, _source in FOLDERS}
    for index, entry in enumerate(entries):
        folder_id = str(entry["folder_id"])
        if folder_id not in grouped:
            raise ValueError(f"Unknown stage folder: {folder_id}")
        grouped[folder_id].append(index)
    result = []
    for key, name, _source in FOLDERS:
        indices = grouped[key]
        count = max(1 if key == "custom" else 0,
                    (len(indices) + SLOTS_PER_PAGE - 1) // SLOTS_PER_PAGE)
        for page in range(count):
            result.append({
                **metadata(key), "page_index": len(result),
                "folder_page": page, "folder_page_count": count,
                "label": name if count == 1 else f"{name} {page + 1}/{count}",
                "logical_indices": indices[page * SLOTS_PER_PAGE:(page + 1) * SLOTS_PER_PAGE],
            })
    return result
