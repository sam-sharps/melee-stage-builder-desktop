# Building the native Stage Builder engine

The desktop game uses the shared editor, stage selection, and game logic in `melee-decomp/src`. The build fetches [999sian’s Melee port](https://github.com/999sian/melee-pc/tree/0fb0af3304d3469308b5574369a6ec86f145632f) at the pinned revision. It projects the console sources, applies the native compatibility patch and adds the Stage Builder launcher, rollback netplay, and desktop adapters from `overlay/`. The port’s [licensing notice](overlay/licenses/LICENSE.md) distinguishes the decompiled game from the [GPL-licensed platform code](overlay/licenses/COPYING). The [Aurora license](overlay/extern/aurora/LICENSE) covers its rendering and platform library. Additional notices accompany [miniupnpc](overlay/licenses/miniupnpc.txt), [Liberation Sans](overlay/resources/FONT-LICENSE.txt), [libm](overlay/src/pc/libm/LICENSE) and [mDNS](overlay/src/pc/mdns/LICENSE).

Run commands from the repository root with Python 3.13 or later, Git, Ninja and CMake 3.25 or later. On Apple Silicon install the Xcode Command Line Tools and the Homebrew packages `gcc`, `cmake`, `ninja` and `libusb`. On Windows install MSYS2 and its UCRT64 toolchain, CMake, Ninja and libusb. In an MSYS2 UCRT64 shell:

```sh
pacman -S --needed mingw-w64-ucrt-x86_64-toolchain mingw-w64-ucrt-x86_64-cmake mingw-w64-ucrt-x86_64-ninja mingw-w64-ucrt-x86_64-libusb
```

On either platform run:

```sh
python engine-src/build.py
```

The executable is `engine-src/build/macos/melee` on Mac and `engine-src/build/windows/melee.exe` on Windows. The build materializes source and upstream resources in `engine-src/.build-source/`. A clean build needs internet access for upstream code and dependencies. Existing checkouts and populated CMake dependency caches can be selected with `--upstream-cache` and `--dependency-cache`. The Windows toolchain defaults to `C:/msys64/ucrt64/bin`; change it with `--toolchain-bin`. Use `--configure-only` to prepare a development build directory.

Maintain shared game and editor code under `melee-decomp/src` and native adapters in `engine-src/overlay`. The four game source files listed under `omit` alongside the PowerPC assembly have native overrides for retail graphics storage. If you change shared gameplay in one of those four, mirror the change in its native override. Regenerate into a new `--source` directory after changing inputs. The engine reads the graphics tables from the player’s verified original US 1.02 disc on first play and keeps just those tables in the local player profile. The GPU builds its own pipeline cache.

The executable launches the complete app with the Studio companion, its build inputs, and the project’s player setup. See the build and packaging notes in the repository root for those steps.
