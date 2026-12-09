"""Stage-character defaults applied only when constructing a new template.

Never apply these while normalizing saved documents: deleting a character is
an authored choice and must survive saving, rebuilding, and copying that stage.
"""
from copy import deepcopy


def with_stage_characters(stage: dict, stage_id: str) -> dict:
    result = deepcopy(stage)
    components = result.setdefault("components", [])
    existing = {piece.get("definitionId") for piece in components}
    if stage_id == "dream_land":
        for piece in components:
            if piece.get("definitionId") == "dream_land_base":
                piece["definitionId"] = "dream_land_terrain"
        if "dream_land_whispy" not in existing:
            components.append({"id": "dream_land_whispy", "definitionId": "dream_land_whispy"})
    elif stage_id == "yoshis_story" and "yoshis_story_randall" not in existing:
        components.append({"id": "yoshis_story_randall", "definitionId": "yoshis_story_randall"})
    return result
