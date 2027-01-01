"""The installer switches stage support with studio.py alone, straight from the packed workspace."""
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def studio(tmp_path):
    folder = tmp_path / "studio"
    folder.mkdir()
    (folder / "studio.py").write_bytes((ROOT / "native/stage_builder/studio.py").read_bytes())
    (folder / "pack_progress.py").write_bytes((ROOT / "tools/pack_progress.py").read_bytes())
    with zipfile.ZipFile(folder / "workspace.zip", "w") as archive:
        for path in [*(ROOT / "stage-editor").glob("*.py"), *(ROOT / "native/stage_builder").glob("*.py")]:
            archive.write(path, path.relative_to(ROOT))

    def run(action):
        note = tmp_path / "note.txt"
        done = subprocess.run([sys.executable, "-I", "-B", studio_py, f"stage-support-{action}", "--profile", str(tmp_path / "profile"),
                               "--message", str(note)], capture_output=True, text=True, timeout=30,
                              env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
        assert not done.stderr, done.stderr
        return done.returncode, note.read_text(encoding="utf-8")
    studio_py = str(folder / "studio.py")
    return run


def test_without_melee_unlocked_on_says_so_and_off_has_nothing_to_do(studio, tmp_path):
    assert studio("off") == (0, "") and not (tmp_path / "profile").exists()
    code, note = studio("on")
    assert code == 1 and "Melee Unlocked" in note
    assert studio("off") == (0, "")


@pytest.mark.skipif(sys.platform != "darwin", reason="Uses the Mac places")
def test_on_and_off_are_recorded_and_friends_stages_follow(studio, tmp_path):
    game = tmp_path / "Downloads/MeleeUnlocked.app/Contents/Resources/melee_game-arm64.so"
    settings = tmp_path / "Library/Application Support/Melee Unlocked/launcher.ini"
    for path, data in ((game, b"official"), (settings, b"fullscreen=1\n")):
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
    assert studio("on") == (0, "") and settings.read_bytes() == b"fullscreen=1\nsbdownloads=1\n"
    record = tmp_path / "profile/melee-unlocked.json"
    assert json.loads(record.read_text()) == {"support": True, "opponents": ""}
    assert studio("off") == (0, "") and settings.read_bytes() == b"fullscreen=1\n"
    assert json.loads(record.read_text()) == {"support": False}
