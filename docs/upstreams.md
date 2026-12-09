# Working with upstream

The console game and Dolphin are ordinary directories in this repository. Edit them here. The original private forks are unnecessary for building, comparing, or contributing changes. [upstreams.json](../upstreams.json) records the public commits behind each component. The initial publication commit includes subsequent Stage Builder work.

| Directory | Public base | What Stage Builder changes |
| --- | --- | --- |
| `melee-decomp/` | [doldecomp/melee at 4847219](https://github.com/doldecomp/melee/tree/4847219d958e7500acf90fbd4233a7c02978adef) | Console stage editor, custom stage loading, menus, saves, and game behavior shared with desktop |
| `dolphin-emu/` | [Dolphin at 49d5299](https://github.com/dolphin-emu/dolphin/tree/49d5299f1e41930d31cc83dc28c4c583589ff674) | A developer build for frame-exact controller input, telemetry and capture. Players run Melee natively. |
| `engine-src/` | [melee-pc at 0fb0af3](https://github.com/999sian/melee-pc/tree/0fb0af3304d3469308b5574369a6ec86f145632f) | Desktop integration, rendering, and netplay. Its preparation script applies the checked-in changes and shares game code with the console tree. |

The old Dolphin fork began with a snapshot that dropped its parent history. The original checkout identifies its first custom commit as `9ee327b`, a direct child of upstream `49d5299`. Dolphin’s public third-party library revisions remain Git submodules under `dolphin-emu/Externals`. The root [.gitmodules](../.gitmodules) supplies their URLs.

## Compare or contribute a change

From the repository root, fetch the recorded upstream base. This downloads the objects needed for a comparison without adding parents to the publication commit. For example, to see only the Stage Builder changes to Dolphin's core:

```sh
git fetch --no-tags --depth=1 https://github.com/dolphin-emu/dolphin.git 49d5299f1e41930d31cc83dc28c4c583589ff674
git diff FETCH_HEAD HEAD:dolphin-emu -- Source/Core/Core
```

For the console game, use its URL and base from the table and compare `FETCH_HEAD HEAD:melee-decomp -- src`. To prepare an upstream contribution, choose the relevant paths or hunks, write the diff with `git diff --binary`, and apply it on a branch in an upstream checkout. Review the result against that project's contribution guidelines.

## Bring in a newer version

Create a review branch here and keep the old and candidate upstream SHAs. Fetch both public commits. In a clean worktree, export the upstream change for the paths being integrated and apply it with the subtree prefix. For example:

```sh
git diff --binary "$old" "$new" -- Source CMake > dolphin-upstream.patch
git apply --3way --directory=dolphin-emu dolphin-upstream.patch
```

That example integrates two directories. Before advancing the recorded base, inspect the **whole** upstream diff, including added and removed files, dependency pins, notices and build configuration. Dolphin's upstream submodule path changes also need the corresponding prefix in the root `.gitmodules`. Keep disc-derived tables generated from the player's own disc. Exercise the affected build and update `upstreams.json` in the integration commit. For native port updates, update the pin and compatibility inputs in `engine-src/` together.
