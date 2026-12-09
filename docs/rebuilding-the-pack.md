# Preparing the complete asset pack

Each desktop player supplies an unmodified US 1.02 Melee ISO. The portable `.msbpack` holds 966 separately verified files. It can be used offline with **Open asset pack**. The original disc, player saves, and controller settings stay separate. A missing or changed asset prevents play. The local pack includes individual game files, including the Pokémon Stadium stage used by the Mango build, alongside material from other mods. The catalog records their sources and known terms.

The [source catalog](../asset-catalog/catalog/) identifies each mod, its upstream author or contributors, the original source page, and the recorded redistribution terms. The [acquisition recipes](../tools/pack_sources.json) and [file inventory](../asset-catalog/profiles/hello-kitty-yoshis-story-2026-11-20.json) identify the exact content expected by this build.

## Rebuild locally

From the repository root on Windows or Mac, use the project's locked Python environment. List the sources, then prepare their files in a separate directory.

```sh
uv sync --frozen
uv run python tools/download_pack.py --list
uv run python tools/download_pack.py --iso "/path/to/Melee.iso" --separate-iso \
  --creator-inputs "/path/to/stage-builder-creator-inputs.zip" \
  --input-dir "/path/to/supplemental-originals" --tool-dir .runtime/player-tools \
  --output .runtime/rebuilt-pack --report .runtime/asset-report.json
uv run python -c "import shutil; shutil.copyfile('assets.lock.json', '.runtime/rebuilt-pack/assets.lock.json')"
uv run python tools/asset_pack.py export ".runtime/Stage Builder Assets.msbpack" \
  --workspace .runtime/rebuilt-pack --catalog asset-catalog
```

Only a complete inventory can be exported. In the app, **Show asset pack** locates an already prepared portable file in Finder or Explorer. A copy can be verified independently:

```sh
uv run python tools/asset_pack.py verify "/path/to/Stage Builder Assets.msbpack"
```

**Get assets** can retrieve the sources recorded in the catalog while they remain available at the expected hashes. The Git checkout contains the recipes and attribution. A maintainer assembling the full player also needs the following local inputs.

- **Terminal V2.** Supply either a matching Terminal V2 donor or `stage-builder-terminal-v2-assets-v1.xdelta`. The companion patch reconstructs Gerudo Valley, Vaporwave, Terminal Battlefield, their stage table and four tracks using the player's disc. Its release manifest has no hosted mirror. The maintainer can generate it with `tools/terminal_patch.py` from matching copies of both discs. [Terminal upstream](https://gamebanana.com/mods/647863) · [Patch identity](../tools/terminal_patch.json)
- **Creator material.** Supply the exact project artwork collection through `--creator-inputs`. It includes stage diagrams, screenshots, original portrait work, and pose information used to reproduce historical thumbnails and costume portraits. `tools/creator_inputs.py verify` checks the supplied archive and `create --from-tree` assembles it from matching originals. [Artwork inventory](../tools/creator_inputs.json)
- **Mango–Lucky Pride Match.** The downloader uses an existing `yt-dlp` or downloads a checksum-verified release into the player's tool folder when **Get assets** runs on Windows or Mac. It retrieves the two recordings in format 251 and verifies each size and SHA-256. If a recording becomes unavailable, use a matching local WebM or a complete pack. For the two historical HTML snapshots, point the Studio packager's `--archived-pages` at the original `stage-editor/external-stages/mango_2010/evidence` directory, or pass that directory to the downloader with `--input-dir`. [Mango–Lucky Pride Match set](https://www.youtube.com/watch?v=ZS_wtLB6ywI) · [yt-dlp's standalone executable license and dependencies](https://github.com/yt-dlp/yt-dlp#licensing)
- **Previously prepared files.** Pass `--prepared-dir /path/to/asset-tree` for verified files from an existing build. Add `--offline` to restrict acquisition to supplied inputs and previously cached files. A partial download can be retried using the same cache and destination.

To build the console executable recipe used by Studio, first compile the customized console target with the player's disc. `tools/make_stock_recipe.py` accepts the freshly linked DOL and its matching symbol offsets and can generate both regular and curated recipes locally. Games, generated recipes, complete asset packs, and the supplemental inputs are local build products.
