# Melee Stage Builder

The root README is for players. Keep the working example and the instructions for trying the app short.

Edit the console game in `melee-decomp/`, the custom Dolphin harness in `dolphin-emu/`, and the desktop port in `engine-src/`. Studio, native launchers, installers and the Windows update feed are in `native/`. Stage and pack authoring live in `stage-editor/`, with the content downloader in `tools/`. See [upstream revisions and integration](docs/upstreams.md) before syncing with any of the three public projects.

- [Native app and installer build](native/README.md)
- [Console build and Dolphin harness](docs/console-and-dolphin.md)
- [Content inputs and credits](CREDITS.md)

Keep the publication repo private during preparation. Keep development history, player saves, discs, downloaded mods, prepared asset packs, signing secrets, and compiled releases out of source commits. Stage the reviewed files and run `python3 maintenance/check_source.py` before publishing an update to the source tree. The initial commit is a source snapshot independent of the development repositories.

Run `uv run --frozen pytest -q` for the editor, asset library, native scene transitions and packaging tests. The Windows and macOS packaging commands also scan the assembled player and its embedded ZIPs for game discs, complete asset packs and known upstream donor archives. [Player build instructions](native/README.md)
