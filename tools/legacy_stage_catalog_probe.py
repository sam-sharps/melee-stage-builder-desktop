"""Frozen positioning for historical linear 24-slot proof fixtures only.

These inputs preserve checked-in evidence scenarios; they are not supported
navigation for the current folder-based catalog. Their verifiers reject the
current layout. New probes use run_meta_stage_runtime_catalog's live mapping.
"""


def legacy_grid_selection_entries(logical_index: int) -> list[dict]:
    if isinstance(logical_index, bool) or not isinstance(logical_index, int) or not 0 <= logical_index < 128:
        raise ValueError("legacy logical stage index must be in 0..127")
    page, slot = divmod(logical_index, 24)
    row, column = divmod(slot, 6)
    x, y = -21.6 + 8.64 * column, 17.0 - 6.3 * row
    entries, tick = [], 0
    for _ in range(page):
        entries.extend([{"frame": tick, "buttons": ["R"]},
                        {"frame": tick + 8, "buttons": []}])
        tick += 30
    entries.extend([
        {"frame": tick, "sx": 0.0, "sy": 0.5},
        {"frame": tick + 60, "sx": 0.5, "sy": 0.5},
        {"frame": tick + 66, "sx": 0.5, "sy": 1.0},
        {"frame": tick + 126, "sx": 0.5, "sy": 0.5},
    ])
    tick += 132
    for axis, frames, value in (("sx", round((x + 27) / 1.5), 1.0),
                                ("sy", round((19 - y) / 1.5), 0.0)):
        if frames:
            entries.append({"frame": tick, "sx": .5, "sy": .5, axis: value})
            entries.append({"frame": tick + frames, "sx": .5, "sy": .5})
            tick += frames + 6
    return entries
