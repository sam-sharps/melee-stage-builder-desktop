"""Rebuild derived Stage Builder assets from the player's verified files."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Callable
from importlib import util
from pathlib import Path

from PIL import Image

try:
    from . import (
        build_character_portraits,
        extract_gamecube_iso_file,
        prepare_namek_stage_skin,
    )
except ImportError:  # download_pack.py can also be run directly
    import build_character_portraits
    import extract_gamecube_iso_file
    import prepare_namek_stage_skin

ROOT = Path(__file__).resolve().parents[1]
SKINS = Path("stage-editor/character-skins")
EXTERNAL = Path("stage-editor/external-stages")
DBZ = SKINS / "dbz"
CE = SKINS / "animelee"
LOG = logging.getLogger(__name__)
# Whole historical capture and its render-relevant geometry, respectively.
POSE_DIGESTS = {
    1: (
        "457560e6f962107979002f52cadcce9fd8c2014a96a3a8e90120aafee81f3097",
        "38b90c1968293cde9bc8b90bc60d458b618eb9640499ac9f239743e35fe097f2",
    ),
    2: (
        "3dc85876a04d14b766448b3e1fae63185f9947c6a88a9fa4d5830c16671b78f4",
        "9da42a7452fd0f37f57989cc4d4b25f750a2da06a7bc55eac51d3fd0758144ca",
    ),
    7: (
        "8f607faaafa9ce105a67c55282fefd11d02c941de38a7b08dd76bb0c6230ba30",
        "a06edf616358f9e0d2b9063eeeed43df8933f6a07592b6c70ad42eae5773ef86",
    ),
    8: (
        "55714c2da001c5769d5aaea5f927cbbbcf644838bdc538c0f43364e108f3217d",
        "62db344fed73d34305178e6ee2285e024283dad159ffc9b1a557898e0e9c6905",
    ),
    15: (
        "20fb589efbaadb520a3768441d11f8dde8832b4ec373e607993b2a28b5e6e1d9",
        "412741cd32781b7eb8b82308a8d59af3c4e719833a32a2c6053073954c2c34b7",
    ),
    18: (
        "826347dd610b8f124a68c097f1fdc36397f429187d97699a630650f3859676a8",
        "107330cffffc3d6ba0aa14a8245a204c6aff7dddb75932a50cc94ab97874ae18",
    ),
    22: (
        "d9c5672f8046bc2b82c3ab4c2e7eec3d797a2a2550677d0e3f1714fa1e8bee75",
        "21f205b02da34bce944028329bda2a80444b45912347f11f02adbb08b0d87a62",
    ),
    25: (
        "41425d96e32a2274263a09471739704402c50251c14aec5b84ec02e23ff4be46",
        "956fb0ddd96fbebcca3a459dc0d6945cad87234ae7cd5aae08a09174ff45fdd0",
    ),
}


def _recipe_module(path):
    spec = util.spec_from_file_location(path.stem, path)
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _png(image):
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _disc_file(disc, path):
    with disc.open("rb") as f:
        for entry in extract_gamecube_iso_file.read_fst(f):
            if not entry.is_dir and entry.path.strip("/").lower() == path.lower():
                f.seek(entry.file_offset)
                return f.read(entry.size)
    raise ValueError(f"Missing donor disc member {path}")


class _Targets:
    def __init__(self, root, rows, emit):
        self.root = root
        self.rows = {Path(row["path"]): row for row in rows}
        self.emit = emit

    def want(self, path):
        return path in self.rows and not (self.root / path).is_file()

    def write(self, path, data, label):
        if not self.want(path):
            return
        expected = self.rows[path]["sha256"]
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected:
            LOG.warning(
                "%s: %s produced SHA-256 %s, expected %s", path, label, digest, expected
            )
            return
        self.emit(data, label)

    def any_under(self, folder):
        return any(p.is_relative_to(folder) and self.want(p) for p in self.rows)


def _stage_icons(target, donor, source_id):
    icon_folder = EXTERNAL / (
        "animelee/icons" if source_id == "animelee_ce" else "mango_2010/icons"
    )
    if not target.any_under(icon_folder):
        return
    meta = json.loads(
        (ROOT / EXTERNAL / "animelee/icons/source-manifest.json").read_text()
    )
    if source_id == "animelee_ce":
        images = [(row, Path(row["path"])) for row in meta["images"]]
    else:
        stadium = next(
            row for row in meta["images"] if row["stage"] == "Pokemon Stadium"
        )
        images = [(stadium, EXTERNAL / "mango_2010/icons/pokemon-stadium.png")]
    if not any(target.want(path) for _, path in images):
        return
    archive = _disc_file(donor, "MnSlMap.usd")
    for row, path in images:
        if not target.want(path):
            continue
        start, w, h, fmt = struct.unpack_from(
            ">IHHI", archive, 32 + row["source_image_descriptor"]
        )
        pal, pal_fmt, _, count = struct.unpack_from(
            ">IIIH", archive, 32 + row["source_palette_descriptor"]
        )
        if (w, h, fmt, pal_fmt) != (row["width"], row["height"], 9, 1) or count != 256:
            continue
        colors = []
        for (v,) in struct.iter_unpack(">H", archive[32 + pal : 32 + pal + 512]):
            colors.extend(
                (
                    (v >> 11) * 255 // 31,
                    ((v >> 5) & 63) * 255 // 63,
                    (v & 31) * 255 // 31,
                )
            )
        tiled = archive[32 + start : 32 + start + w * h]
        linear = bytearray(w * h)
        at = 0
        for y in range(0, h, 4):
            for x in range(0, w, 8):
                for line in range(y, y + 4):
                    linear[line * w + x : line * w + x + 8] = tiled[at : at + 8]
                    at += 8
        icon = Image.frombytes("P", (w, h), bytes(linear))
        icon.putpalette(colors)
        target.write(
            path, _png(icon.convert("RGB")), f"{source_id} native stage-select artwork"
        )


def _ce_portraits(target, disc):
    metadata = json.loads((ROOT / CE / "portrait-source-manifest.json").read_text())
    manifest = json.loads((ROOT / CE / "manifest.json").read_text())
    records = {row["asset_id"]: row for row in metadata["portraits"]}
    assets = manifest["assets"]
    if not any(
        target.want(Path(records[a["id"]]["source_path"]))
        or target.want(Path(a["portrait"]["source_path"]))
        for a in assets
    ):
        return
    archive = _disc_file(disc, "MnSlChr.usd")
    if hashlib.sha256(archive).hexdigest() != metadata["source_sha256"]:
        raise ValueError(
            "The English Animelee character-select archive does not match the portrait recipe."
        )
    convert = _recipe_module(ROOT / DBZ / "rebuild_portraits.py")
    groups = defaultdict(list)
    for asset in assets:
        record = records[asset["id"]]
        start = 32 + record["image_payload"]
        pixels = archive[start : start + 136 * 188]
        start = 32 + record["palette_payload"]
        palette = archive[start : start + 512]
        path = Path(record["source_path"])
        if target.want(path):
            target.write(
                path,
                _png(convert.decode(pixels, palette)),
                "decoded Animelee character-select artwork",
            )
        groups[Path(asset["portrait"]["source_path"])].append(
            (record["symbol"], 136, 188, pixels, palette)
        )
    for path, entries in groups.items():
        if target.want(path):
            target.write(
                path,
                build_character_portraits.build_indexed_archive(entries),
                "packed Animelee character-select artwork",
            )


def _render_models(target, folder, rendered, poses, assets):
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        LOG.warning(
            "DBZ model rendering needs Playwright and its Chromium installation"
        )
        return
    renderer = _recipe_module(folder / "render_portraits.py")
    with sync_playwright() as runtime:
        try:
            browser = runtime.chromium.launch(
                executable_path=os.environ.get("MELEE_PORTRAIT_BROWSER"),
                headless=True,
                args=[
                    "--use-angle=swiftshader",
                    "--enable-webgl",
                    "--enable-unsafe-swiftshader",
                ],
            )
        except Error as exc:
            LOG.warning("DBZ model rendering needs Chromium with SwiftShader: %s", exc)
            return
        try:
            page = browser.new_page(viewport={"width": 544, "height": 752})
            page.goto((folder / "render_portraits.html").as_uri())
            for asset in assets:
                model = renderer.make_model(
                    dict(asset, source_path=str(target.root / asset["source_path"])),
                    poses[asset["fighter"]].parent,
                )
                camera = renderer.portrait_camera(asset, model)
                raw = renderer.render_portrait(page, model, camera)
                target.write(
                    rendered / (asset["id"] + "-render.png"),
                    raw,
                    "rendered pinned DBZ costume and pose",
                )
                with Image.open(io.BytesIO(raw)) as image:
                    small = image.resize((136, 188), Image.Resampling.LANCZOS)
                target.write(
                    rendered / (asset["id"] + ".png"),
                    _png(small),
                    "downsampled DBZ model render",
                )
        finally:
            browser.close()


def _pose_matches(path, fighter):
    if not path.is_file():
        return False
    raw = path.read_bytes()
    original_digest, geometry_digest = POSE_DIGESTS[fighter]
    if hashlib.sha256(raw).hexdigest() == original_digest:
        return True
    try:
        pose = json.loads(raw)
        geometry = {key: pose[key] for key in ("matrices", "hidden", "dobj_visibility")}
    except (KeyError, TypeError, ValueError, UnicodeDecodeError):
        return False
    encoded = json.dumps(geometry, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest() == geometry_digest


def _dbz_portraits(target, originals):
    folder = ROOT / DBZ
    manifest = json.loads((folder / "manifest.json").read_text())
    assets = manifest["assets"]
    rendered = DBZ / "portraits/generated"
    previews = DBZ / "portraits/previews"
    external_poses = os.getenv("MELEE_DBZ_POSES")
    poses = {}
    needed = []
    for asset in assets:
        name = asset["id"]
        final = rendered / (name + ".png")
        high = rendered / (name + "-render.png")
        if not (target.want(final) or target.want(high)):
            continue
        if (target.root / high).is_file() and target.want(final):
            with Image.open(target.root / high) as image:
                small = image.resize((136, 188), Image.Resampling.LANCZOS)
            target.write(final, _png(small), "downsampled DBZ model render")
            continue
        if not (target.root / asset["source_path"]).is_file():
            continue
        fighter = asset["fighter"]
        if fighter not in poses:
            name = f"pose-{fighter}.json"
            key = ("creator_inputs", (rendered / name).as_posix())
            pose = originals.get(key)
            if pose is None and external_poses:
                pose = Path(external_poses) / name
            poses[fighter] = pose if pose and _pose_matches(pose, fighter) else None
            if not poses[fighter]:
                original, geometry = POSE_DIGESTS[fighter]
                LOG.warning(
                    "DBZ model rendering needs %s from --creator-inputs or MELEE_DBZ_POSES (original SHA-256 %s or geometry SHA-256 %s)",
                    name,
                    original,
                    geometry,
                )
        if poses[fighter]:
            needed.append(asset)
    if needed:
        _render_models(target, folder, rendered, poses, needed)
    convert = _recipe_module(folder / "rebuild_portraits.py")
    groups = defaultdict(list)
    for asset in assets:
        groups[Path(asset["portrait"]["source_path"])].append(asset)
    for path, entries in groups.items():
        images = []
        for asset in entries:
            name = asset["id"]
            source = target.root / rendered / (name + ".png")
            preview = previews / (name + ".png")
            if not source.is_file() or not (target.want(path) or target.want(preview)):
                continue
            with Image.open(source) as img:
                pixels, palette = convert.encode(img)
            images.append((asset["portrait"]["symbol"], 136, 188, pixels, palette))
            if target.want(preview):
                target.write(
                    preview,
                    _png(convert.decode(pixels, palette)),
                    "decoded DBZ CSS palette preview",
                )
        if len(images) == len(entries) and target.want(path):
            target.write(
                path,
                build_character_portraits.build_indexed_archive(images),
                "packed DBZ character-select artwork",
            )


def _terminal_stages(target):
    outputs = Path("stage-editor/components/assets/terminal")
    if not target.any_under(outputs):
        return
    # The standalone DAT decoder imports its sibling stage-editor modules.
    editor = str(ROOT / "stage-editor")
    if editor not in sys.path:
        sys.path.insert(0, editor)
    import terminal_stage_conversion

    files = {
        "terminal_gerudo_valley": "GrGv.dat",
        "terminal_vaporwave": "GrVw.dat",
        "terminal_battlefield": "GrNBa.dat",
    }
    for stage, filename in files.items():
        source = target.root / EXTERNAL / "terminal_v2/source-dats" / filename
        path = outputs / (stage + ".dat")
        if target.want(path) and source.is_file():
            data, _ = terminal_stage_conversion.prepared_archive_data(
                {"id": stage}, source
            )
            target.write(path, data, "Terminal V2 host-scale geometry and collision")


def _mango_audio(target):
    folder = EXTERNAL / "mango_2010"
    if not target.any_under(folder / "audio"):
        return
    recipe = ROOT / folder / "audio"
    tracks = json.loads((recipe / "conversion.json").read_text())["tracks"]
    available = [
        track
        for track in tracks
        if target.want(folder / track["output_file"])
        and (target.root / folder / track["source_file"]).is_file()
    ]
    if not available:
        return
    encoder = os.getenv("MELEE_VGAUDIOCLI") or shutil.which("VGAudioCli")
    dotnet = os.getenv("MELEE_DOTNET") or shutil.which("dotnet")
    ffmpeg = os.getenv("MELEE_FFMPEG") or shutil.which("ffmpeg")
    if not (ffmpeg and encoder) or (
        Path(encoder).suffix.lower() == ".dll" and not dotnet
    ):
        LOG.warning(
            "Mango HPS encoding requires ffmpeg 8.1.1 and VGAudioCli 2.2.1 (MELEE_VGAUDIOCLI); a DLL also needs dotnet (MELEE_DOTNET)"
        )
        return
    command = [
        sys.executable,
        str(recipe / "rebuild_audio.py"),
        "--source-dir",
        str(target.root / folder),
        "--vgaudio",
        encoder,
        "--ffmpeg",
        ffmpeg,
    ]
    if Path(encoder).suffix.lower() == ".dll":
        command.extend(["--dotnet", dotnet])
    with tempfile.TemporaryDirectory(prefix="stage-builder-hps-") as temporary:
        for track in available:
            output = Path(temporary) / Path(track["output"]).stem
            result = subprocess.run(
                [*command, "--track", track["output"], "--output-dir", str(output)],
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode:
                LOG.warning(
                    "%s: Mango HPS encoder failed: %s",
                    track["output"],
                    result.stderr.strip(),
                )
                continue
            target.write(
                folder / track["output_file"],
                (output / track["output"]).read_bytes(),
                "Mango PCM crossfade and DSP ADPCM encode",
            )


def generate(
    output: Path,
    rows: list[dict],
    originals: dict[tuple[str, str], Path],
    donors: dict[str, Path],
    emit: Callable[[bytes, str], None],
) -> None:
    target = _Targets(output.resolve(), rows, emit)
    _terminal_stages(target)
    _mango_audio(target)
    for sid in ("melee_ntsc_1_02", "animelee_ce"):
        if disc := donors.get(sid):
            _stage_icons(target, disc, sid)
    if "animelee_ce" in donors and target.any_under(CE):
        _ce_portraits(target, donors["animelee_ce"])
    if target.any_under(DBZ):
        _dbz_portraits(target, originals)
    parent = EXTERNAL / "animelee_namek"
    source = target.root / parent / "source-dats/GrPs-ANIMELEE-NAMEK.usd"
    for path in target.rows:
        if target.want(path) and path.parent == parent / "runtime" and source.is_file():
            fixed, _ = prepare_namek_stage_skin.prepare(source.read_bytes())
            target.write(path, fixed, "Namek native screen and terrain repair")
    for name in ("falco_pink_jacket", "marth_levi"):
        folder = SKINS / name
        source = target.root / folder / "portrait-source.png"
        path = folder / "portrait.png"
        if target.want(path) and source.is_file():
            with Image.open(source) as img:
                resized = img.convert("RGBA").resize(
                    (136, 188), Image.Resampling.LANCZOS
                )
                if name == "marth_levi":
                    canvas = Image.new("RGBA", (136, 188))
                    canvas.alpha_composite(resized)
                    resized = canvas
                target.write(
                    path, _png(resized), "resized selected-card source portrait"
                )
    path = SKINS / "MnSkins.dat"
    if target.want(path):
        pictures = []
        for name in ("marth_rengoku", "marth_levi", "falco_pink_jacket"):
            pic = target.root / SKINS / name / "portrait.png"
            if pic.is_file():
                with Image.open(pic) as img:
                    pictures.append((name + "_portrait", img.convert("RGBA")))
        if len(pictures) == 3:
            target.write(
                path,
                build_character_portraits.build_archive(pictures),
                "packed three selected-card portraits",
            )
