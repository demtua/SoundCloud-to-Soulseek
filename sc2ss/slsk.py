"""Thin wrapper around aioslsk (open-source Soulseek client) for searching and downloading."""
from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .matching import Candidate

log = logging.getLogger("sc2ss.slsk")


class SlidingWindowLimiter:
    """At most `max_calls` per `period` seconds. The Soulseek server bans clients that search
    too fast; ~30 searches per 220 s is a commonly used safe value."""

    def __init__(self, max_calls: int, period: float):
        self.max_calls, self.period = max_calls, period
        self._calls: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self, on_wait: Optional[Callable[[float], None]] = None):
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= self.period:
                    self._calls.popleft()
                if len(self._calls) < self.max_calls:
                    self._calls.append(now)
                    return
                wait = self.period - (now - self._calls[0]) + 0.1
                if on_wait:
                    on_wait(wait)
                await asyncio.sleep(wait)


@dataclass
class DownloadResult:
    ok: bool
    reason: str = ""
    seconds: float = 0.0
    handle: object = None     # aioslsk Transfer, pass to SoulseekSession.release() when done


ProgressCb = Callable[[int, int, float], None]   # bytes_done, total, speed (bytes/s)
StatusCb = Callable[[str, str], None]            # state (online|offline|error|warning), message

KICKED_MSG = ("Logged out: this Soulseek account signed in somewhere else (e.g. SoulseekQt). "
              "Only one program can use an account at a time.")

# aioslsk pings the server every 5 minutes; many home routers drop a connection that's idle for
# less than that, which showed up as "Disconnected, reconnecting…" every ~5 minutes.
SERVER_PING_INTERVAL = 60.0
PORT_TRIES = 10     # if the listening port is taken, try the next pairs: 60002/60003, 60004/…


def _can_listen(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):          # Windows: like a real listener
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
            s.listen(1)
            return True
        except OSError:
            return False


def free_port_pair(start: int, tries: int = PORT_TRIES) -> Optional[int]:
    """First port p >= start (stepping by 2) where both p and p+1 are free (Soulseek listens on
    both: plain and obfuscated)."""
    for port in range(start, start + 2 * tries, 2):
        if port + 1 <= 65535 and _can_listen(port) and _can_listen(port + 1):
            return port
    return None


PORT_BUSY_MSG = ("Soulseek ports {a}–{b} are all in use. Is SC2SS (or SoulseekQt / Nicotine+) "
                 "already open? Close it, or pick another port in Settings.")


class NotConnected(Exception):
    """The Soulseek server connection is down and didn't come back in time."""


class SoulseekSession:
    EMPTY_STREAK_WARN = 8       # this many searches in a row with zero results -> warn

    def __init__(self, username: str, password: str, incomplete_dir: Path, *,
                 listen_port: int = 60000, share_dirs: tuple[str, ...] = (),
                 searches_per_window: int = 30, search_window: float = 220.0,
                 result_linger: float = 180.0):
        self.username, self.password = username, password
        self.incomplete_dir = Path(incomplete_dir)
        self.listen_port = listen_port
        self.active_port = listen_port      # the port really used (another if it was taken)
        self.share_dirs = share_dirs
        self.limiter = SlidingWindowLimiter(searches_per_window, search_window)
        self.client = None
        self.peer_denials: dict[str, int] = {}  # username -> refusals this session (see pipeline)
        self.peer_usage: dict[str, int] = {}    # username -> our downloads they're busy with now
        self.on_status: Optional[StatusCb] = None
        self.kicked = False
        self.empty_streak = 0
        self.last_results_at: Optional[float] = None   # last time any search got results
        self.result_linger = result_linger      # keep collecting late search results this long
        self._reconnect_lock: Optional[asyncio.Lock] = None

    # ---- connection state -------------------------------------------------------------------
    def _status(self, state: str, text: str):
        log.info("connection: %s: %s", state, text)
        if self.on_status:
            try:
                self.on_status(state, text)
            except Exception:
                log.exception("status callback failed")

    @property
    def connected(self) -> bool:
        if self.client is None or self.client.session is None:
            return False
        from aioslsk.network.connection import ConnectionState
        return self.client.network.server_connection.state == ConnectionState.CONNECTED

    def _register_events(self):
        # aioslsk keeps only *weak* references to listeners, so these must be methods of this
        # (long-lived) object; local functions would be garbage-collected and never called.
        from aioslsk.events import KickedEvent, SessionDestroyedEvent, SessionInitializedEvent
        self.client.events.register(KickedEvent, self._on_kicked)
        self.client.events.register(SessionDestroyedEvent, self._on_session_destroyed)
        self.client.events.register(SessionInitializedEvent, self._on_login)

    async def _on_kicked(self, event):
        self.kicked = True
        self._status("error", KICKED_MSG)

    async def _on_session_destroyed(self, event):
        if not self.kicked:
            self._status("offline", "Disconnected from Soulseek, reconnecting…")

    async def _on_login(self, event):
        self.kicked, self.empty_streak = False, 0
        self._status("online", f"Logged in as {self.username}")

    async def reconnect(self) -> bool:
        """Log in again on the same client (running downloads keep working)."""
        if self.client is None:
            return False
        if self._reconnect_lock is None:
            self._reconnect_lock = asyncio.Lock()
        async with self._reconnect_lock:
            if self.connected:
                return True
            self._status("connecting", f"Reconnecting as {self.username}…")
            try:
                from aioslsk.network.connection import ConnectionState
                if self.client.network.server_connection.state != ConnectionState.CONNECTED:
                    await asyncio.wait_for(self.client.network.connect_server(), timeout=30)
                if self.client.session is None:
                    await asyncio.wait_for(self.client.login(), timeout=30)
            except Exception as exc:
                self._status("error", f"Reconnect failed: {exc or exc.__class__.__name__}")
                return False
            return self.connected

    async def wait_connected(self, timeout: float, on_wait: Optional[Callable[[str], None]] = None) -> bool:
        """Wait for the server connection to come back (aioslsk reconnects by itself after a
        network drop, but not after being kicked: then we try once ourselves)."""
        if self.connected:
            return True
        if on_wait:
            on_wait(KICKED_MSG if self.kicked else "Waiting for the Soulseek connection…")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(1)
            if self.connected:
                return True
        return False

    def _make_client(self):
        """Build the aioslsk client (no network yet): pick free listening ports, ping often."""
        from aioslsk.client import SoulSeekClient
        from aioslsk.settings import (CredentialsSettings, ListeningSettings, NetworkSettings,
                                      ReconnectSettings, SearchSendSettings, SearchSettings,
                                      ServerSettings, Settings, SharedDirectorySettingEntry,
                                      SharesSettings)

        port = free_port_pair(self.listen_port)
        if port is None:
            raise RuntimeError(PORT_BUSY_MSG.format(a=self.listen_port,
                                                    b=self.listen_port + 2 * PORT_TRIES - 1))
        if port != self.listen_port:
            log.warning("listening port %d is taken, using %d/%d instead", self.listen_port, port, port + 1)
        self.active_port = port
        self.incomplete_dir.mkdir(parents=True, exist_ok=True)
        settings = Settings(
            credentials=CredentialsSettings(username=self.username, password=self.password),
            network=NetworkSettings(
                server=ServerSettings(reconnect=ReconnectSettings(auto=True)),
                listening=ListeningSettings(port=port, obfuscated_port=port + 1)),
            searches=SearchSettings(send=SearchSendSettings(store_results=True, request_timeout=0)),
            shares=SharesSettings(
                scan_on_start=bool(self.share_dirs),
                download=str(self.incomplete_dir),
                directories=[SharedDirectorySettingEntry(path=d) for d in self.share_dirs],
            ),
        )
        self.client = SoulSeekClient(settings)
        try:   # keep the server connection from looking idle (read every round by aioslsk)
            self.client.server_manager._ping_task.interval = SERVER_PING_INTERVAL
        except AttributeError:
            log.warning("couldn't change the server ping interval (aioslsk changed?)")
        self._register_events()

    async def start(self):
        self._make_client()
        await self.client.start()
        await self.client.login()

    async def stop(self):
        if self.client is not None:
            try:
                await asyncio.wait_for(self.client.stop(), timeout=15)
            except Exception:
                pass
            self.client = None

    async def search(self, query: str, wait: float, on_rate_wait=None,
                     wanted: Optional[Callable[[list], bool]] = None, max_wait: Optional[float] = None,
                     on_wait: Optional[Callable[[str], None]] = None, reconnect_wait: float = 60.0) -> list:
        """Run a network-wide search. Collect results for `wait` seconds; if `wanted(results)` is
        still False then, keep listening up to `max_wait` (results from slow / firewalled peers
        arrive late). The returned list is *live*: results arriving afterwards (for
        `result_linger` seconds) are appended to it, like SoulseekQt keeps a search open."""
        if not self.connected:
            if self.kicked:
                await self.reconnect()
            if not await self.wait_connected(reconnect_wait, on_wait):
                raise NotConnected(KICKED_MSG if self.kicked else "Not connected to Soulseek")
        await self.limiter.acquire(on_rate_wait)
        from aioslsk.exceptions import ConnectionWriteError
        try:
            request = await self.client.searches.search(query)
        except ConnectionWriteError:  # connection dropped right now: wait for it and retry once
            if not await self.wait_connected(reconnect_wait, on_wait):
                raise NotConnected(KICKED_MSG if self.kicked else "Lost the Soulseek connection")
            request = await self.client.searches.search(query)

        started = time.monotonic()
        await asyncio.sleep(wait)
        if wanted is not None and max_wait:
            while time.monotonic() - started < max_wait and not wanted(request.results):
                await asyncio.sleep(1)

        def forget():
            try:
                self.client.searches.remove_request(request)
            except (KeyError, AttributeError):
                pass
        asyncio.get_running_loop().call_later(self.result_linger, forget)

        if request.results:
            self.empty_streak = 0
            self.last_results_at = time.monotonic()   # proof that searching works right now
        else:
            self.empty_streak += 1
            if self.empty_streak == self.EMPTY_STREAK_WARN:
                self._status("warning", "Searches return nothing. Is this Soulseek account also "
                                        "logged in somewhere else (e.g. SoulseekQt)?")
        return request.results

    async def download(self, cand: Candidate, tmp_path: Path, *, queue_timeout: float,
                       stall_timeout: float, progress: Optional[ProgressCb] = None,
                       progress_every: float = 10.0, min_speed: float = 0.0,
                       speed_window: float = 30.0, connect_timeout: float = 30.0,
                       should_stop: Optional[Callable[[], Optional[str]]] = None) -> DownloadResult:
        """Download one file to `tmp_path`. Gives up (and deletes the partial file) if the peer
        doesn't start sending within `queue_timeout`, stops sending for `stall_timeout`, or
        (when `min_speed` > 0, in bytes/s) averages less than `min_speed` over `speed_window` s."""
        from aioslsk.transfer.model import Transfer, TransferDirection
        from aioslsk.transfer.state import TransferState

        S = TransferState.State
        transfer = Transfer(cand.username, cand.path, TransferDirection.DOWNLOAD)
        transfer.local_path = str(tmp_path)
        transfer = await self.client.transfers.add(transfer)
        if transfer.state.VALUE in (S.VIRGIN, S.FAILED, S.ABORTED, S.INCOMPLETE, S.PAUSED):
            await self.client.transfers.queue(transfer)

        loop_start = time.monotonic()
        last_bytes, last_change, last_report = -1, loop_start, 0.0
        sending_since: Optional[float] = None
        samples: deque[tuple[float, int]] = deque()
        done = False
        try:
            while True:
                await asyncio.sleep(0.5)
                now = time.monotonic()
                state = transfer.state.VALUE
                got = transfer.bytes_transfered

                if state == S.COMPLETE:
                    done = True
                    return DownloadResult(True, seconds=now - loop_start, handle=transfer)
                if state in (S.FAILED, S.ABORTED):
                    return DownloadResult(False, transfer.fail_reason or transfer.abort_reason
                                          or state.name.lower(), now - loop_start)
                if should_stop is not None:  # e.g. the user picked a different source
                    why = should_stop()
                    if why:
                        return DownloadResult(False, why, now - loop_start)

                if got != last_bytes and (got > 0 or last_bytes > 0):
                    last_bytes, last_change = got, now
                if last_bytes <= 0:
                    # Never even got our request through to the peer: they're offline or
                    # unreachable (both behind firewalls). No point waiting the full queue time.
                    if (state == S.QUEUED and not transfer.remotely_queued
                            and now - loop_start > connect_timeout):
                        return DownloadResult(False, "peer unreachable", now - loop_start)
                    if now - loop_start > queue_timeout:
                        where = transfer.place_in_queue
                        return DownloadResult(False, "peer didn't start in time"
                                              + (f" (queue position {where})" if where else ""),
                                              now - loop_start)
                elif now - last_change > stall_timeout:
                    return DownloadResult(False, "transfer stalled", now - loop_start)

                if min_speed > 0 and state == S.DOWNLOADING and got > 0:
                    sending_since = sending_since or now
                    samples.append((now, got))
                    while samples and now - samples[0][0] > speed_window:
                        samples.popleft()
                    t0, b0 = samples[0]
                    if now - sending_since >= speed_window and now - t0 >= speed_window * 0.8:
                        avg = (got - b0) / (now - t0)
                        if avg < min_speed:
                            return DownloadResult(False, f"too slow ({avg / 1024:.0f} KB/s)",
                                                  now - loop_start)

                if progress and state == S.DOWNLOADING and now - last_report >= progress_every:
                    last_report = now
                    progress(got, transfer.filesize or cand.size, transfer.get_speed())
        finally:
            if not done:  # abort deletes the partial file
                try:
                    await self.client.transfers.abort(transfer)
                except Exception:
                    pass
                await self.release(transfer)

    async def release(self, transfer_or_result):
        """Detach a transfer from aioslsk. Call this for a completed download only *after* moving
        the file away from tmp_path."""
        transfer = getattr(transfer_or_result, "handle", transfer_or_result)
        if transfer is None or self.client is None:
            return
        try:
            await self.client.transfers.remove(transfer)
        except Exception:
            pass
