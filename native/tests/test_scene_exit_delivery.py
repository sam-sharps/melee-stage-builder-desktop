"""Delay transport delivery across the real scene gate and input packet builder."""
import sys
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine-src/overlay"
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="The C transport fixture uses POSIX socket headers")


def function(source, signature):
    start = source.index(signature)
    return source[start:source.index("\n}", start) + 2]


@pytest.fixture(scope="module")
def scene_test(tmp_path_factory):
    directory = tmp_path_factory.mktemp("scene-delivery")
    net = (ENGINE / "src/pc/net.c").read_text()
    reliable = (ENGINE / "src/pc/net_reliable.c").read_text()
    internal = (ENGINE / "src/pc/net_internal.h").read_text()
    # Keep the production packet layout, proposal/reset logic, outgoing input
    # builder and reliable ACK dispatch. The fixture supplies their I/O.
    pieces = [
        internal[internal.index("typedef struct WirePad"):internal.index("/* Payload of the RULES")],
        function(internal, "typedef struct SceneMsg") + " __attribute__((packed)) SceneMsg;",
        net[net.index("#define SCENE_HANDOFF"):net.index("void net_scene_rel(")],
        function(net, "void net_scene_rel("),
        function(net, "static void scene_handoff_reset("),
        function(net, "bool pc_net_scene_hold("),
        function(net, "static void send_inputs("),
        function(reliable, "void on_rel_ack("),
    ]
    # send_inputs follows the implementation's globals in net.c; the header
    # below is included between the wire structs and the implementation.
    (directory / "wire.h").write_text("\n".join(pieces[:2]))
    (directory / "scene.c").write_text("\n".join(pieces[2:]))
    binary = directory / "scene"
    subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(directory),
                    str(Path(__file__).with_name("scene_exit_delivery.c")), "-o", str(binary)], check=True)
    return binary


@pytest.mark.parametrize("case", ["delayed", "prefilled", "reset", "timeout"])
def test_scene_delivery(scene_test, case):
    subprocess.run([str(scene_test), case], check=True, timeout=5)
