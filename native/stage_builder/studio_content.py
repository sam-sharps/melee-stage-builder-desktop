"""Load recovered retail actor pieces into the live desktop authoring registry."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import tempfile


def register_stock(root: Path, profile: Path, server) -> bool:
    """Prepare the editor's three retail-supported actors and their web meshes."""
    raw_source = profile / "player-pack/authoring/raw"
    if not (raw_source / "GrSt.dat").is_file() or not (raw_source / "GrOp.dat").is_file():
        return False
    raw = root / ".runtime/stage-builder/raw"
    raw.mkdir(parents=True, exist_ok=True)
    for donor in raw_source.iterdir():
        target = raw / donor.name
        if donor.is_file() and not target.exists():
            with tempfile.NamedTemporaryFile(dir=raw, delete=False) as tmp, donor.open("rb") as src:
                shutil.copyfileobj(src, tmp)
            Path(tmp.name).replace(target)
    from tools import generate_randall_component as randall, generate_stage_actor_components as actors
    import stage_components

    key = hashlib.sha256(b"studio-retail-actors/v1")
    for path in (Path(__file__), Path(randall.__file__), Path(actors.__file__), raw / "GrSt.dat", raw / "GrOp.dat"):
        key.update(path.read_bytes())
    cache = root / ".runtime/studio-retail-actors" / key.hexdigest()
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache.parent) as temp:
            target = Path(temp) / "ready"
            target.mkdir()
            terrain = actors.terrain_manifest()
            assets = (
                ("yoshis_story_randall", randall.build_manifest(raw / "GrSt.dat"), randall.build_visual_inventory(raw / "GrSt.dat")),
                (actors.WHISPY, actors.actor_manifest(actors.WHISPY), actors.actor_inventory(actors.WHISPY)),
                (actors.TERRAIN, terrain, actors.terrain_inventory(terrain["definitions"][0])),
            )
            definitions = {}
            for name, manifest, inventory in assets:
                (target / (name + "_visuals.json")).write_text(json.dumps(inventory, separators=(",", ":")))
                definitions.update((item["id"], item) for item in manifest["definitions"])
            (target / "definitions.json").write_text(json.dumps(definitions))
            try:
                target.rename(cache)
            except OSError:
                if not cache.is_dir():
                    raise
    server.COMPONENT_ASSETS_DIR = cache
    stage_components.COMPONENT_DEFINITIONS.update(json.loads((cache / "definitions.json").read_text()))
    return True


def register_curated(root: Path, server) -> None:
    from tools import external_stage_catalog
    import stage_components
    full = root / "stage-editor/external-stages"
    external_stage_catalog.CATALOG_PATH = full / "catalog.json"
    external_stage_catalog.COMPATIBILITY_PATH = full / "compatibility.json"
    for function in vars(external_stage_catalog).values():
        if hasattr(function, "cache_clear"):
            function.cache_clear()
    stage_components.reload_source_component_definitions()
    server.COMPONENT_ASSETS_DIR = root / "stage-editor/components/assets"
