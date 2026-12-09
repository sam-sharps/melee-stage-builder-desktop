"""Production keyed store phase with two independent peer state machines."""

from pathlib import Path
import ctypes as C
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENGINE = ROOT / "engine-src/overlay"
pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="The dynamic-library fixture uses a POSIX compiler"
)


@pytest.fixture(scope="module")
def peers(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("builder-handshake")
    headers = tmp / "pc"
    headers.mkdir()
    (headers / "net_dht.h").write_text(
        "#include <stddef.h>\nvoid pc_dht_sha1(const void*, size_t, unsigned char[20]);\n"
    )
    source = Path(__file__).with_name("builder_handshake.c")
    libs = []
    for name in ("host", "guest"):
        library = tmp / (name + (".dylib" if sys.platform == "darwin" else ".so"))
        command = [
            "cc",
            "-std=c11",
            "-shared",
            "-fPIC",
            "-I",
            str(tmp),
            "-I",
            str(ENGINE / "src"),
            str(source),
            str(ENGINE / "src/pc/net_builder_store.c"),
            "-o",
            str(library),
        ]
        if sys.platform != "darwin":
            command.append("-lcrypto")
        subprocess.run(command, check=True)
        lib = C.CDLL(str(library))
        lib.fixture_tick.argtypes = [C.c_int, C.c_uint64]
        lib.fixture_receive.argtypes = [C.c_uint8, C.POINTER(C.c_uint8), C.c_int]
        libs.append(lib)
    return libs


def pop(peer):
    kind = C.c_uint8()
    buf = (C.c_uint8 * 256)()
    n = peer.fixture_pop(C.byref(kind), buf)
    return None if n < 0 else (kind.value, bytes(buf[:n]))


def deliver(peer, message):
    kind, data = message
    peer.fixture_receive(
        kind, (C.c_uint8 * len(data)).from_buffer_copy(data), len(data)
    )


def start(peers, host_size=32768, guest_size=32768):
    host, guest = peers
    host.fixture_init(1, host_size, 7)
    guest.fixture_init(0, guest_size, 99)
    return host, guest


def play_handshake(h, g, cadence=1):
    for frame in range(6500):
        h.fixture_tick(frame, frame * 16)
        g.fixture_tick(frame, frame * 16)
        if frame % cadence == 0:
            for src, dst in ((h, g), (g, h)):
                message = pop(src)
                if message:
                    deliver(dst, message)
        if h.fixture_state() == g.fixture_state() == 2:
            assert h.fixture_start() == g.fixture_start() > frame
            return frame
        assert h.fixture_state() != 3 and g.fixture_state() != 3
    pytest.fail("stage library handshake never completed")


@pytest.mark.parametrize(
    ("host_size", "guest_size"), [(0, 0), (0, 163), (531, 0), (32768, 32768)]
)
def test_roundtrip_both_libraries_agree_and_restore_local(peers, host_size, guest_size):
    h, g = start(peers, host_size, guest_size)
    frame = play_handshake(h, g, cadence=10)
    if host_size == 32768:
        assert frame > 120
    for peer in (h, g):
        assert peer.pc_net_builder_library() == 1
        assert bool(peer.pc_net_builder_has_stages(1)) == bool(host_size)
        assert bool(peer.pc_net_builder_has_stages(2)) == bool(guest_size)
        assert not peer.pc_net_builder_select_library(3)
        assert all(
            peer.fixture_imported(i) == (i * 19 + 7) % 256 for i in range(host_size)
        )
        assert peer.pc_net_builder_select_library(2)
        assert all(
            peer.fixture_imported(i) == (i * 19 + 99) % 256 for i in range(guest_size)
        )
        if guest_size:
            peer.fixture_edit(19, 252)
        assert peer.pc_net_builder_select_library(1)
        if host_size:
            assert peer.fixture_imported(19) == (19 * 19 + 7) % 256
        assert peer.pc_net_builder_select_library(2)
        if guest_size:
            assert peer.fixture_imported(19) == 252
        peer.fixture_disconnect()
        assert not peer.pc_net_builder_library() and not peer.fixture_mounted()
    assert all(h.fixture_local(i) == (i * 19 + 7) % 256 for i in range(host_size))
    assert all(g.fixture_local(i) == (i * 19 + 99) % 256 for i in range(guest_size))


def test_full_queue_never_skips_first_header(peers):
    h, g = start(peers, 0, 0)
    h.fixture_queue(0)
    for frame in range(5):
        h.fixture_tick(frame, frame * 16)
    assert pop(h) is None and h.fixture_state() == 1
    h.fixture_queue(1)
    h.fixture_tick(6, 96)
    message = pop(h)
    assert message[0] == 3
    deliver(g, message)
    g.fixture_tick(6, 96)
    assert pop(g)[0] == 3 and g.fixture_state() == 1


def test_import_failure_never_acks_or_plays(peers):
    h, g = start(peers, 0, 0)
    g.fixture_import_allowed(0)
    h.fixture_tick(0, 0)
    deliver(g, pop(h))
    g.fixture_tick(0, 0)
    assert g.fixture_state() == 3 and g.fixture_imports() == 0 and pop(g) is None


def test_unkeyed_header_cannot_import(peers):
    h, g = start(peers, 0, 0)
    g.fixture_keyed(0)
    h.fixture_tick(0, 0)
    deliver(g, pop(h))
    g.fixture_tick(0, 0)
    assert g.fixture_imports() == 0 and pop(g) is None and g.fixture_state() == 1


def test_wrong_tag_and_timeout_fail_closed(peers):
    h, g = start(peers, 0, 0)
    h.fixture_tick(0, 0)
    kind, data = pop(h)
    deliver(g, (kind, bytes([data[0] ^ 1]) + data[1:]))
    assert g.fixture_state() == 3 and not g.fixture_imports()
    h, g = start(peers)
    h.fixture_tick(7200, 120000)
    assert h.fixture_state() == 3


def test_rules_before_guest_wait_arms_pending_phase(peers):
    h, g = start(peers, 0, 0)
    g.fixture_early_guest()
    assert g.fixture_state() == 1
    play_handshake(h, g)


def test_private_lobby_shares_public_matchmaking_keeps_library_local(peers):
    h, g = start(peers, 300, 400)
    for peer in (h, g):
        peer.fixture_lobby(True)
    play_handshake(h, g)
    for peer in (h, g):
        assert peer.pc_net_builder_select_library(2)
    h, g = start(peers, 300, 400)
    for peer in (h, g):
        peer.fixture_lobby(False)
        assert peer.fixture_state() == 2 and not peer.pc_net_builder_library()
        assert not peer.fixture_imports() and pop(peer) is None


def test_pair_ack_binds_both_library_digests(peers):
    h, g = start(peers, 104, 79)
    for frame in range(30):
        for src, dst in ((h, g), (g, h)):
            src.fixture_tick(frame, frame * 16)
            while (message := pop(src)) is not None:
                kind, data = message
                if kind == 5:
                    deliver(dst, (kind, data[:-1] + bytes([data[-1] ^ 1])))
                    assert dst.fixture_state() == 3
                    return
                deliver(dst, message)
    pytest.fail("no library acknowledgement")
