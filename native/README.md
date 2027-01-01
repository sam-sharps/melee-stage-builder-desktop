# Build the desktop app

The game, Studio companion and installer are built separately. Use Python 3.13 and uv. Run these examples from the repository root. The [engine source recipe](../engine-src/) prepares the pinned source for the game. The [console sources](../melee-decomp/) supply the linked console runtime.

## Studio

Take `stock.sbrecipe` and `curated.sbrecipe` from the installed app’s `resources/studio/recipes/` folder to retain compatibility with existing player profiles. On macOS, it’s under `Contents/Resources/` inside the app. For console export, build the stock and curated PowerPC runtimes from the current console sources, then make a patch from your own clean US Melee 1.02 disc for each. In the example below, `stock/` and `curated/` hold the linked DOL and matching symbol export for each runtime.

```sh
uv run --with bsdiff4 python tools/make_stock_recipe.py --iso game.iso --dol stock/main.dol --offsets stock/agent-offsets.json --output console-stock.sbrecipe
uv run --with bsdiff4 python tools/make_stock_recipe.py --iso game.iso --dol curated/main.dol --offsets curated/agent-offsets.json --curated --output console-curated.sbrecipe
uv run python native/stage_builder/package_studio.py --recipe stock.sbrecipe --curated-recipe curated.sbrecipe --console-recipe console-stock.sbrecipe --curated-console-recipe console-curated.sbrecipe --output build/studio
```

Run the companion build on each target OS. It assembles the editor and downloader and bundles their Python dependencies. The player hosts the library and console export in its main window with WKWebView on macOS or WebView2 on Windows. Windows players need the WebView2 Evergreen Runtime. [Workspace manifest](../tools/studio-workspace-files.json)

For the complete **Get assets** workflow, supply the matching creator artwork ZIP with `--creator-inputs`, Terminal V2 diff with `--terminal-patch`, DBZ portrait directory with `--prepared-artwork`, and the Mango pack's original `evidence` directory with `--archived-pages`. The packager reads only the two pinned historical HTML snapshots from that directory. It verifies each supplemental input. A build without those supplements can use **Open asset pack** with an existing complete `.msbpack` and the player's own ISO.

To include default pictures for the stage picker, render the stages with the native player and pass the output directory to the Studio packager with `--stage-photos`. For `--pack`, use the installed pack directory containing `catalog.json` and `game.iso`.

```sh
uv run python native/stage_builder/capture_stage_photos.py --game /path/to/melee --pack /path/to/installed/pack --output build/stage-photos --cache build/photo-cache
```

To let the app add stage support to Melee Unlocked, pass the `stage-patch` folder with `--stage-patch`. It holds the patched game libraries for each system, a `manifest.json` that names the SHA-256 of the official library each one replaces, their source patch and the GPL-3.0 text. The packager takes the files for its own system. A build without it can only send stages to a copy that already has the patch.

To check a packaged release, set `STAGE_BUILDER_TEST_PLAYER` to the installed executable and `STAGE_BUILDER_TEST_PROFILE` to a complete player profile that has played once. Run `uv run pytest native/tests/test_photo_graphics_inputs.py`. The release checks render Battlefield once from the player's ISO and once using only its cached graphics. Both use scratch profiles.

## Windows x64

Build the native engine in `engine-src/build/windows`. Install the UCRT64 toolchain, .NET Framework compiler, Inno Setup 6, and WebView2 Runtime. In PowerShell, use fresh output paths and substitute your own tool locations as needed.

```powershell
$toolchain = 'C:\msys64\ucrt64\bin'
$inno = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
uv run python native/package_player.py --build engine-src/build/windows --studio build/studio --toolchain-bin $toolchain --output build/windows-player
uv run python native/releases/windows/build_installer.py --package build/windows-player --compiler $inno --output-dir build/windows-release
```

If the build imports Microsoft runtime DLLs that are outside the toolchain, pass their redistributable directory to `package_player.py --redist-dir`. The packager resolves dependencies and copies the native GUI launcher and updater. The installer rechecks the resulting package. The packager reads the prepared engine source directory from the build’s CMake cache.

The resulting file is **Melee-Stage-Builder-Setup.exe**. The [signed update feed guide](releases/windows/UPDATES.md) describes release preparation and publication.

## macOS (Apple Silicon)

Prepare and build the engine for macOS. The desktop packager resolves SDL and the other dylibs from the compiled CMake target and verifies that their load paths resolve on another Mac.

```sh
uv run python native/package_player.py --build engine-src/build/macos --studio build/studio --output build/mac-player
uv run python native/releases/macos/build_dmg.py --app "build/mac-player/Melee Stage Builder.app" --output build/Melee-Stage-Builder-macOS.dmg
```

The local app carries an ad hoc signature and each player’s data stays in their own profile. For a public Mac release, the distributor can sign the app and disk image with their own Developer ID and submit it to Apple for notarization. [Player setup](stage_builder/PLAYER.md)
