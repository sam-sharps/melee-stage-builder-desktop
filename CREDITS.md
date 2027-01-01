# Credits and source terms

Melee Stage Builder is a personal project by Sam Sharps. Its contributions include the stage editor, save format, stage and pack authoring, and the desktop and netplay integration.

Super Smash Bros. Melee and its original game content are credited to Nintendo and HAL Laboratory. This project builds on the [Melee decompilation](https://github.com/doldecomp/melee/tree/4847219d958e7500acf90fbd4233a7c02978adef) and [999sian’s native Melee port](https://github.com/999sian/melee-pc/tree/0fb0af3304d3469308b5574369a6ec86f145632f). The native port's [licensing notice](https://github.com/999sian/melee-pc/blob/0fb0af3304d3469308b5574369a6ec86f145632f/licenses/LICENSE.md) distinguishes GPL-3.0-or-later host code from the decompiled game code. The console test harness uses [Dolphin](https://github.com/dolphin-emu/dolphin). Preserve the license notices for each upstream component and its third-party dependencies.

The [stage and costume catalog](asset-catalog/catalog/) records source pages, versions, contributors, and known distribution terms for each of the 18 sources. The [Akaneia team](https://github.com/akaneia/akaneia-build/releases/tag/1.0.1) supplied the Hyrule Castle 64 port used by the importer. The Gerudo Valley stage in the library comes from [Super Smash Bros. Terminal V2](https://gamebanana.com/mods/647863). Each player obtains or supplies their game and mod content separately. A catalog entry records how to identify an input and gives credit to its creators.

The desktop port includes native translations of stage behavior from the Akaneia Build, including Fichina and Hyrule Castle. The [Akaneia source record](asset-catalog/catalog/akaneia_1_0_1.json) identifies the creators and release. This repository has no recorded redistribution permission for those translations. Review that point and the [native port’s source terms](engine-src/overlay/licenses/LICENSE.md) before public distribution.

The stage support that the app adds to Melee Unlocked is a changed game library of [Melee Unlocked](https://github.com/Hero88go/melee-unlocked), by Hero88go and its contributors, under the GPL-3.0. The installed app keeps the library, its source patch and the license together in `stage-patch`.

Chakra Petch, JetBrains Mono, and Silkscreen are distributed with their authors’ [SIL Open Font License](stage-editor/web/fonts/LICENSE.txt).

This repository retains the terms attached to the upstream work. Sam has not selected a separate license for his original Stage Builder contributions.
