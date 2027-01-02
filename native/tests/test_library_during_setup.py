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


SLOW_LIBRARY = '''
import http.server, pathlib, socketserver, sys, time, types
profile = pathlib.Path(sys.argv[2])
def log(line):
    with (profile / "order.txt").open("a") as out:
        out.write(line + "\\n")
def installed_catalog():
    while not (profile / "go").exists():
        time.sleep(0.02)
    log("catalog")
WEB_API = types.SimpleNamespace(playtest=types.SimpleNamespace(), installed_catalog_file=None, installed_catalog=installed_catalog)
WEB_DIR = OUTPUT_DIR = profile / "web"
class StageEditorHTTPServer(http.server.ThreadingHTTPServer):
    def server_bind(self):  # Like the real one: no reverse DNS, which is slow on some computers.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
class StageEditorHandler(http.server.BaseHTTPRequestHandler):
    def send_json_response(self, code, value):
        self.send_response(code); self.end_headers()
sys.modules["unlocked_library"] = types.SimpleNamespace(keep=lambda profile: None)
sys.modules["native_stage_files"] = types.SimpleNamespace(prepare_recent=lambda server, profile: log("recent"))
sys.modules["online_library"] = types.SimpleNamespace(start=lambda api, profile, ready: log("online"))
'''


def test_library_answers_before_its_slow_preparation(tmp_path):
    """After an update the first preparation can outlast the launcher's patience."""
    root, profile = tmp_path / "root", tmp_path / "player"
    (root / "stage-editor").mkdir(parents=True)
    (root / "stage-editor/server.py").write_text(SLOW_LIBRARY)
    profile.mkdir()
    parent, identity = str(os.getpid()), "a" * 64
    (profile / "active-pack.txt").write_text("packs/one")
    (profile / "installed-assets.json").write_text(json.dumps({"profile_sha256": identity}))
    (profile / f"studio-verified-{parent}.txt").write_text(f"packs/one\n{identity}\n")
    port, order = profile / f"studio-port-{parent}.txt", profile / "order.txt"
    launch = ("import pathlib, sys; sys.path.insert(0, sys.argv[1]); from native.stage_builder import studio; "
              "studio.serve(pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[2]), int(sys.argv[4]), embedded=True)")
    with subprocess.Popen([sys.executable, "-IB", "-c", launch, str(package_studio.ROOT), str(profile), str(root), parent]) as server:
        def wait_for(done):
            deadline = time.monotonic() + 15
            while not done():
                assert server.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
        try:
            wait_for(port.is_file)
            with urllib.request.urlopen(f"http://127.0.0.1:{port.read_text()}/setup/ready", timeout=5) as response:
                assert response.status == 200
            assert not order.exists()
            (profile / "go").touch()
            wait_for(lambda: order.is_file() and "online" in order.read_text())
            assert order.read_text().split() == ["catalog", "recent", "online"]
        finally:
            server.terminate()
