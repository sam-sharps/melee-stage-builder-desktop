"""The real library server stays browsable while asset setup owns the profile."""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from zipfile import ZipFile

import pytest

from native.stage_builder import package_studio
from tools.ensure_meta_bundle_capacity import exclusive_file_lock


def test_library_preview_is_available_during_an_asset_download(tmp_path):
    companion = tmp_path / "studio.py"
    shutil.copyfile(package_studio.HERE / "studio.py", companion)
    shutil.copyfile(package_studio.ROOT / "tools/pack_progress.py", tmp_path / "pack_progress.py")
    with ZipFile(tmp_path / "workspace.zip", "w") as archive:
        for name, data in package_studio.workspace_files().items():
            archive.writestr(name, data)
    profile = tmp_path / "player"
    profile.mkdir()
    parent = str(os.getpid())
    port = profile / f"studio-port-{parent}.txt"
    env = dict(os.environ)
    env.pop("MELEE_STAGE_BUILDER_WORKSPACE", None)
    # Exercise an offline loopback launch and keep a stack if CI stalls before
    # the server reports its port.
    launch = """
import faulthandler, runpy, socket, sys
def unexpected_dns(*args):
    raise AssertionError("The local library consulted DNS")
socket.getfqdn = unexpected_dns
faulthandler.dump_traceback_later(12)
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    with (profile / ".assets-setup.lock").open("a+b") as handle, exclusive_file_lock(handle):
        with subprocess.Popen([sys.executable, "-IB", "-c", launch, str(companion), "serve",
                               "--parent", parent, "--profile", str(profile)], env=env) as server:
            try:
                deadline = time.monotonic() + 15
                while not port.is_file():
                    if server.poll() is not None:
                        log = profile / "studio-server.log"
                        pytest.fail(log.read_text(errors="replace") if log.exists() else
                                    f"Studio exited before opening its log (status {server.returncode})")
                    if time.monotonic() >= deadline:
                        log = profile / "studio-server.log"
                        pytest.fail("Library did not open while asset setup held the profile lock\n"
                                    + (log.read_text(errors="replace") if log.exists() else "No server log"))
                    time.sleep(0.02)
                base = "http://127.0.0.1:" + port.read_text().strip()
                with urllib.request.urlopen(base + "/?desktop=1", timeout=5) as response:
                    page = response.read()
                    assert b"/setup/stages" in page and b"Find a stage" in page
                    assert b'id="desktop-home" href="/__stage_builder_home__"' in page
                with urllib.request.urlopen(base + "/setup/stages", timeout=5) as response:
                    names = {stage["name"] for stage in json.load(response)["stages"]}
                    assert {"Battlefield", "Gerudo Valley"} <= names
                with urllib.request.urlopen(base + "/setup/ready", timeout=5) as response:
                    assert json.load(response) == {"ready": False}
                with pytest.raises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(base + "/api/web/bootstrap", timeout=5)
                assert error.value.code == 409
                error.value.close()
                with pytest.raises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(urllib.request.Request(base + "/api/build", data=b"{}"), timeout=5)
                assert error.value.code == 409
                error.value.close()
                assert not (profile / f"studio-verified-{parent}.txt").exists()
            finally:
                server.terminate()
