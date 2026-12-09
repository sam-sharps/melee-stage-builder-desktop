# Building the console target and testing it in Dolphin

The customized console game lives in [melee-decomp](../melee-decomp/). The [Dolphin source](../dolphin-emu/) in the same checkout includes the input, screenshot, and telemetry hooks used by the test harness. Run the commands below from the repository root.

## Console

Supply a clean US 1.02 Melee disc. Preparation verifies the disc, extracts its executable to `melee-decomp/orig/GALE01/sys/main.dol`, and prepares the local data used by the stage compiler. The console configure step derives game tables from that executable. The toolchain also extracts the two required SDK font data sets during the build.

```sh
uv sync --frozen
uv run python tools/prepare_private_assets.py --base-iso "/path/to/Melee.iso"
uv run python tools/build_decomp_dol.py --base-iso "/path/to/Melee.iso"
uv run python tools/build_decomp_iso.py --base-iso "/path/to/Melee.iso" \
  --output .runtime/artifacts/stage-builder.iso
```

The DOL wrapper uses the native toolchain on Windows and Linux/amd64 Docker on Mac or Linux. Start a compatible Docker daemon before running it on Mac. The last command creates an ISO with the linked executable. For a particular set of stages, use the desktop app’s **Stage packs & console ISO → Export console ISO** once the complete asset pack has been installed. See [preparing the assets](rebuilding-the-pack.md).

## Dolphin harness

Initialize the bundled dependencies, then configure Dolphin with CMake and Ninja. The root Git submodules here supply third-party libraries inside the Dolphin source tree.

```sh
git submodule update --init --recursive
cmake -S dolphin-emu -B dolphin-emu/build-agent -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DENABLE_QT=OFF -DUSE_SYSTEM_SDL3=OFF -DUSE_SYSTEM_FMT=OFF
cmake --build dolphin-emu/build-agent --target dolphin-nogui
```

The harness can check the scenario files without a disc. To exercise a real boot, prepare its local runtime and provide your game image. The video scenario records input, a screenshot, and a video of the boot sequence.

```sh
uv run python tools/dolphin_agent.py validate-scenarios
uv run python tools/dolphin_agent.py prepare-runtime
uv run python tools/dolphin_agent.py run-scenario \
  --scenario tools/scenarios/boot_to_menu_video_probe.json \
  --platform headless --iso "/path/to/Melee.iso"
```

See the [scenario directory](../tools/scenarios/) for the other checks. Harness results go under `.runtime/`. Retail boot checks accept the clean disc directly. To inspect custom-stage symbols, supply the built ISO and its matching offsets sidecar. Local discs, extracted game files, saves, and captured footage stay outside source control.
