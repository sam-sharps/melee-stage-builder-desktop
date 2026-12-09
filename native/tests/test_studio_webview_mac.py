from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from threading import Thread

import pytest


@pytest.mark.skipif(sys.platform != "darwin", reason="Uses Cocoa and WebKit")
def test_pack_editor_document_survives_two_solo_previews(tmp_path):
    compiler = shutil.which("clang++")
    pkg_config = shutil.which("pkg-config")
    if not compiler or not pkg_config or subprocess.run([pkg_config, "--exists", "sdl3"]).returncode:
        pytest.skip("Requires clang++ and the SDL3 development package")
    flags = subprocess.check_output([pkg_config, "--cflags", "--libs", "sdl3"], text=True)
    fixture = Path(__file__).with_name("studio_webview_mac.mm")
    pc = fixture.parents[2] / "engine-src/overlay/src/pc"
    binary = tmp_path / "studio-test"
    subprocess.run([compiler, "-std=c++20", "-fobjc-arc", "-I", pc, fixture,
                    pc / "native_studio_mac.mm", *shlex.split(flags), "-framework", "Cocoa",
                    "-framework", "WebKit", "-o", binary], check=True)

    (tmp_path / "index.html").write_text('<input aria-label="Selected platform">')
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=tmp_path)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            run = subprocess.run([binary, f"http://127.0.0.1:{server.server_port}/"], timeout=45)
            if run.returncode == 77:
                pytest.skip("Requires a macOS desktop session")
            run.check_returncode()
        finally:
            server.shutdown()
            thread.join()
