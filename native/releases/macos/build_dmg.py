#!/usr/bin/env python3
"""Make a drag-to-Applications disk image from an assembled Stage Builder app."""
import argparse
from pathlib import Path
import plistlib
import subprocess
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "maintenance"))
from check_player_content import check_player


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    app = args.app.resolve(strict=True)
    metadata = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    if metadata.get("CFBundleIdentifier") != "local.melee.stagebuilder.full":
        parser.error("Expected a Melee Stage Builder app")
    resources = app / "Contents/Resources/resources"
    if not (resources / "studio/studio.json").is_file():
        parser.error("Expected a complete desktop Studio bundle")
    check_player(app)
    output = args.output.absolute()
    if output.exists() or output.is_symlink() or output.suffix.lower() != ".dmg":
        parser.error("Choose a new .dmg file")
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "staging"
        stage.mkdir()
        subprocess.run(["ditto", app, stage / app.name], check=True)
        (stage / "Applications").symlink_to("/Applications")
        image = Path(tmp) / "StageBuilder.dmg"
        subprocess.run(["hdiutil", "create", "-volname", "Melee Stage Builder", "-srcfolder", stage,
                        "-format", "UDZO", image], check=True)
        subprocess.run(["hdiutil", "verify", image], check=True)
        # Publish on the same volume without replacing a concurrently created file.
        output.hardlink_to(image)
    print(output)


if __name__ == "__main__":
    main()
