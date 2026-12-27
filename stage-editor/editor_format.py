#!/usr/bin/env -S uv run python
"""Convert browser editor JSON into the build pipeline format."""

from copy import deepcopy


def hex_to_rgb(hex_color):
    """Convert '#5a8a4a' to [90, 138, 74]."""
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2]
    return [int(h[i : i + 2], 16) for i in (0, 2, 4)]


def convert_editor_json(editor_data):
    """Convert the editor's camelCase JSON format to build-stage JSON."""
    blocks = []
    for b in editor_data.get("blocks", []):
        block = {
            "x": b.get("x", 0),
            "y": b.get("y", 0),
            "width": b.get("width", 20),
            "height": b.get("height", 6),
            # Preserve the editor's piece identity so downstream code can
            # infer platform behavior and visuals from the original block type.
            "type": b.get("type", "platform" if b.get("dropThrough", False) else "solid"),
            "rotation": b.get("rotation", 0),
            "dropThrough": bool(b.get("dropThrough", False)),
            "ledgeGrab": b.get("ledgeGrab", not b.get("dropThrough", False)),
            "techable": b.get("techable", True),
            "material": b.get("material", "basic"),
        }

        slot = b.get("slot")
        if slot:
            block["slot"] = slot

        color = b.get("color")
        if isinstance(color, str) and color.startswith("#"):
            block["color"] = hex_to_rgb(color)
        elif isinstance(color, list):
            block["color"] = color

        if "texture" in b:
            block["texture"] = b.get("texture")
        if "visual" in b:
            block["visual"] = bool(b.get("visual"))
        if "visualOnly" in b:
            block["visualOnly"] = bool(b.get("visualOnly"))
        if "collision" in b:
            block["collision"] = bool(b.get("collision"))
        if "exactVisual" in b:
            block["exactVisual"] = bool(b.get("exactVisual"))
        if "collisionOnly" in b:
            block["collisionOnly"] = bool(b.get("collisionOnly"))
        if "visualHeight" in b:
            block["visualHeight"] = b.get("visualHeight")
        if "visualAnchor" in b:
            block["visualAnchor"] = b.get("visualAnchor")
        if "traction" in b:
            block["traction"] = b.get("traction")
        for key in (
            "collisionSegments",
            "collisionReferenceWidth",
            "collisionReferenceHeight",
            "collisionReferenceRotation",
            "visualZ",
            "renderInGame",
        ):
            if key in b:
                block[key] = b.get(key)
        if "motion" in b:
            block["motion"] = b.get("motion")
        for key in ("shape", "collisionKinds"):
            if key in b:
                block[key] = deepcopy(b[key])
        if isinstance(b.get("component"), dict):
            block["component"] = b.get("component")
        if isinstance(b.get("probe"), dict):
            block["probe"] = b.get("probe")

        blocks.append(block)

    spawns = [
        {"x": sp.get("x", 0), "y": sp.get("y", 0)}
        for sp in editor_data.get("spawnPoints", [])
    ]
    respawns = [
        {"x": rp.get("x", 0), "y": rp.get("y", 0)}
        for rp in editor_data.get("respawnPoints", [])
    ]

    bz = editor_data.get("blastZone", {})
    blast_zone = {
        "left": bz.get("left", -230),
        "right": bz.get("right", 230),
        "top": bz.get("top", 200),
        "bottom": bz.get("bottom", -110),
    }

    cb = editor_data.get("cameraBounds", {})
    camera_bounds = {
        "left": cb.get("left", -170),
        "right": cb.get("right", 170),
        "top": cb.get("top", 130),
        "bottom": cb.get("bottom", -70),
    }

    converted = {
        "name": editor_data.get("name", "Custom Stage"),
        "blocks": blocks,
        "spawns": spawns,
        "respawns": respawns,
        "blast_zone": blast_zone,
        "camera_bounds": camera_bounds,
    }

    if "id" in editor_data:
        converted["id"] = editor_data["id"]

    if isinstance(editor_data.get("components"), list):
        converted["components"] = editor_data["components"]
    if isinstance(editor_data.get("sourceManifest"), dict):
        converted["sourceManifest"] = editor_data["sourceManifest"]
    if isinstance(editor_data.get("importedStage"), dict):
        converted["importedStage"] = editor_data["importedStage"]
    if isinstance(editor_data.get("environment"), dict):
        converted["environment"] = editor_data["environment"]
    if isinstance(editor_data.get("runtimeEditor"), dict):
        converted["runtimeEditor"] = editor_data["runtimeEditor"]

    native_layout = editor_data.get("nativeLayout")
    if isinstance(native_layout, str) and native_layout:
        converted["nativeLayout"] = native_layout

    base_stage = editor_data.get("baseStage")
    if isinstance(base_stage, str) and base_stage:
        converted["baseStage"] = base_stage

    return converted


def is_editor_format(data):
    """Check if the JSON uses the editor's key names (camelCase)."""
    return "spawnPoints" in data or "blastZone" in data or "cameraBounds" in data
