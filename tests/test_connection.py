"""Soulseek connection robustness: busy listening ports, keep-alive pings, one SC2SS at a time."""
import socket
import threading
import time

import pytest

from sc2ss import slsk
from sc2ss.gui import single_instance


def _free_block(n=4, start=52000):
    """A port p where p..p+n-1 are all free right now."""
    for p in range(start, start + 2000, 2):
        if all(slsk._can_listen(p + i) for i in range(n)):
            return p
    pytest.skip("no free ports")


def _listen(port):
    s = socket.socket()
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    s.bind(("0.0.0.0", port))
    s.listen(1)
    return s


def test_free_port_pair_skips_a_taken_port():
    p = _free_block()
    assert slsk.free_port_pair(p) == p
    with _listen(p + 1):            # e.g. the old SC2SS still holding 60001
        assert slsk.free_port_pair(p) == p + 2
    assert slsk.free_port_pair(p) == p


def test_all_ports_taken_gives_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.setattr(slsk, "free_port_pair", lambda start, tries=slsk.PORT_TRIES: None)
    s = slsk.SoulseekSession("u", "p", tmp_path / "inc", listen_port=60000)
    with pytest.raises(RuntimeError, match="already open"):
        s._make_client()


def test_client_uses_free_ports_and_pings_every_minute(tmp_path):
    p = _free_block()
    with _listen(p):
        s = slsk.SoulseekSession("u", "p", tmp_path / "inc", listen_port=p)
        s._make_client()
    assert s.active_port == p + 2
    assert s.client.settings.network.listening.port == p + 2
    assert s.client.settings.network.listening.obfuscated_port == p + 3
    assert s.client.server_manager._ping_task.interval == slsk.SERVER_PING_INTERVAL == 60


def test_only_one_copy_and_the_second_can_ask_the_first():
    port = _free_block(1, 53000)
    first = single_instance.InstanceLock(port)
    got = []
    first.on_command = got.append
    assert first.acquire()
    try:
        second = single_instance.InstanceLock(port)
        assert not second.acquire()
        assert single_instance.other_running(port)
        assert single_instance.send("show", port)
        assert single_instance.send("quit", port)
        deadline = time.monotonic() + 3
        while len(got) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert got == ["show", "quit"]
    finally:
        first.release()
    assert not single_instance.other_running(port)
    third = single_instance.InstanceLock(port)
    assert third.acquire()                      # free again once the first copy closed
    third.release()


def test_unrelated_program_on_the_lock_port_is_not_mistaken_for_sc2ss():
    port = _free_block(1, 54000)
    srv = socket.socket()
    srv.bind(("127.0.0.1", port))
    srv.listen(1)

    def answer():
        conn, _ = srv.accept()
        with conn:
            conn.recv(64)
            conn.sendall(b"HTTP/1.0 400 Bad Request\r\n\r\n")
    threading.Thread(target=answer, daemon=True).start()
    try:
        assert not single_instance.other_running(port)
    finally:
        srv.close()
