"""Only one SC2SS at a time. A second copy can't get the Soulseek ports, and logging in twice
with one account kicks the other copy, so a second start offers to switch to (or replace) the
open window instead. Works by holding a small local socket that the next copy can talk to."""
from __future__ import annotations

import socket
import threading
from typing import Callable, Optional

PORT = 47917
_HELLO, _ME = b"SC2SS?", b"SC2SS!"


class InstanceLock:
    def __init__(self, port: int = PORT):
        self.port = port
        self.on_command: Optional[Callable[[str], None]] = None   # "show" / "quit", any thread
        self._sock: Optional[socket.socket] = None

    def acquire(self) -> bool:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", self.port))
            s.listen(4)
        except OSError:
            s.close()
            return False
        self._sock = s
        threading.Thread(target=self._serve, daemon=True, name="single-instance").start()
        return True

    def _serve(self):
        while self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.settimeout(2)
                    data = conn.recv(64).strip()
                    if data == _HELLO:
                        conn.sendall(_ME)
                    elif data in (b"show", b"quit"):
                        conn.sendall(b"ok")
                        if self.on_command:
                            self.on_command(data.decode())
                except OSError:
                    continue

    def release(self):
        s, self._sock = self._sock, None
        if s is not None:
            s.close()


def _ask(message: bytes, port: int, timeout: float = 2.0) -> Optional[bytes]:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as c:
            c.settimeout(timeout)
            c.sendall(message)
            return c.recv(64)
    except OSError:
        return None


def other_running(port: int = PORT) -> bool:
    return _ask(_HELLO, port) == _ME


def send(command: str, port: int = PORT) -> bool:
    """Ask the open SC2SS to "show" its window or "quit" (it still asks about running downloads)."""
    return _ask(command.encode(), port) == b"ok"
