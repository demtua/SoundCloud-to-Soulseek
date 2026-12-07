"""Runs the Soulseek side on a background asyncio loop and reports back through `post()`.

Messages posted (all tuples):
    ("conn", state, text)        state: connecting | online | error
    ("job", job_id, TrackEvent)  progress of one download job
    ("job_end", job_id, status)  final status: downloaded | exists | not_found | failed | cancelled
"""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..pipeline import Options, TrackControl, TrackEvent, process_track
from ..slsk import SoulseekSession
from ..textclean import Track

log = logging.getLogger("sc2ss.engine")

NOT_LOGGED_IN = "Not logged in to Soulseek"   # a job's failure text when the login itself failed


@dataclass
class Job:
    id: int
    track: Track
    dest_dir: Path


@dataclass
class RunConfig:
    username: str
    password: str
    port: int
    share_dirs: tuple[str, ...]
    opts: Options = field(repr=False, default=None)


class Engine:
    def __init__(self, post: Callable[[tuple], None]):
        self.post = post
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="sc2ss-engine", daemon=True)
        self._thread.start()
        self.session: SoulseekSession | None = None
        self._session_key = None
        self._login_lock: asyncio.Lock | None = None
        self._sem: asyncio.Semaphore | None = None
        self._sem_size = 0
        self._tasks: dict[int, asyncio.Task] = {}
        self._controls: dict[int, TrackControl] = {}
        self._cancelled: set[int] = set()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def _call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    # ---- called from the GUI thread -------------------------------------------------------
    def start_jobs(self, jobs: list[Job], cfg: RunConfig) -> None:
        self._call(self._start_jobs(jobs, cfg))

    def cancel_job(self, job_id: int) -> None:
        def cancel():
            self._cancelled.add(job_id)
            task = self._tasks.get(job_id)
            if task:
                task.cancel()
        self.loop.call_soon_threadsafe(cancel)

    def change_source(self, job_id: int, target: tuple[str, str] | None = None) -> None:
        """Drop the job's current download and switch to `target` (username, path) or the next best."""
        def switch():
            control = self._controls.get(job_id)
            if control and not control.request_switch(target):
                self.post(("job_note", job_id, "Nothing is downloading right now"))
        self.loop.call_soon_threadsafe(switch)

    def reconnect(self) -> None:
        """Log back in on the current session (e.g. after being kicked by another login)."""
        async def go():
            if self.session is not None and self.session.client is not None:
                await self.session.reconnect()
        self._call(go())

    def connect(self, cfg: RunConfig) -> None:
        """Log in now: at startup, or when the connection status is clicked. Logs in fresh when
        there's no session yet (before, a click then did nothing and showed 'Reconnecting…'
        forever), or logs back in on the existing one."""
        async def go():
            ok = await self._ensure_session(cfg)
            if ok and getattr(self.session, "connected", True):
                port = getattr(self.session, "active_port", cfg.port)
                note = "" if port == cfg.port else f" · port {cfg.port} was busy, using {port}"
                self.post(("conn", "online", f"Logged in as {cfg.username}{note}"))
        self._call(go())

    def cancel_all(self) -> None:
        def cancel():
            for job_id, task in list(self._tasks.items()):
                self._cancelled.add(job_id)
                task.cancel()
        self.loop.call_soon_threadsafe(cancel)

    def shutdown(self, timeout: float = 8.0) -> None:
        try:
            self._call(self._shutdown()).result(timeout)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)

    # ---- on the engine loop -----------------------------------------------------------------
    async def _ensure_session(self, cfg: RunConfig) -> bool:
        if self._login_lock is None:
            self._login_lock = asyncio.Lock()
        key = (cfg.username, cfg.password, cfg.port, cfg.share_dirs)
        async with self._login_lock:
            if self.session is not None and self.session.client is not None:
                if key == self._session_key or self._tasks:
                    # same account (or downloads running): reuse it, logging back in if we were
                    # kicked / disconnected, so running downloads keep their session
                    if not getattr(self.session, "connected", True):
                        await self.session.reconnect()
                    return True  # account changes apply once running downloads are finished
                await self.session.stop()
                self.session = None
            self.post(("conn", "connecting", f"Logging in as {cfg.username}…"))
            session = SoulseekSession(cfg.username, cfg.password, cfg.opts.out_dir / "_incomplete",
                                      listen_port=cfg.port, share_dirs=cfg.share_dirs)
            session.on_status = lambda state, text: self.post(("conn", state, text))
            try:
                await asyncio.wait_for(session.start(), timeout=40)
            except Exception as exc:
                await session.stop()
                msg = str(exc) or exc.__class__.__name__
                log.warning("login failed: %s", msg)
                if "listening port" in msg.lower():
                    msg = (f"Soulseek port {cfg.port} is in use. Is SC2SS (or SoulseekQt / Nicotine+) "
                           f"already open? Close it, or pick another port in Settings.")
                self.post(("conn", "error", f"Login failed: {msg}"))
                return False
            self.session, self._session_key = session, key
            port = getattr(session, "active_port", cfg.port)
            note = "" if port == cfg.port else f" · port {cfg.port} was busy, using {port}"
            self.post(("conn", "online", f"Logged in as {cfg.username}{note}"))
            await asyncio.sleep(2)  # let the distributed network settle before searching
            return True

    async def _start_jobs(self, jobs: list[Job], cfg: RunConfig):
        if not await self._ensure_session(cfg):
            for job in jobs:
                self.post(("job", job.id, TrackEvent(job.id, "failed", NOT_LOGGED_IN)))
                self.post(("job_end", job.id, "failed"))
            return
        if self._sem is None or self._sem_size != cfg.opts.concurrency:
            self._sem, self._sem_size = asyncio.Semaphore(max(1, cfg.opts.concurrency)), cfg.opts.concurrency
        for job in jobs:
            if job.id in self._cancelled:
                self.post(("job", job.id, TrackEvent(job.id, "cancelled", "Stopped")))
                self.post(("job_end", job.id, "cancelled"))
                continue
            task = self.loop.create_task(self._run_job(job, cfg, self._sem))
            self._tasks[job.id] = task
            task.add_done_callback(lambda _t, jid=job.id: self._tasks.pop(jid, None))

    async def _run_job(self, job: Job, cfg: RunConfig, sem: asyncio.Semaphore):
        emit = lambda ev: self.post(("job", job.id, ev))  # noqa: E731
        status = "failed"
        control = self._controls[job.id] = TrackControl()
        try:
            async with sem:
                incomplete = cfg.opts.out_dir / "_incomplete"
                incomplete.mkdir(parents=True, exist_ok=True)
                outcome = await process_track(self.session, job.id, 0, job.track, cfg.opts,
                                              job.dest_dir, incomplete, say=log.info, emit=emit,
                                              control=control)
                status = outcome.status
        except asyncio.CancelledError:
            status = "cancelled"
            emit(TrackEvent(job.id, "cancelled", "Stopped"))
        except Exception as exc:
            log.exception("job %s crashed", job.id)
            emit(TrackEvent(job.id, "failed", f"error: {exc}"))
        finally:
            self._controls.pop(job.id, None)
            self.post(("job_end", job.id, status))

    async def _shutdown(self):
        for task in list(self._tasks.values()):
            task.cancel()
        if self._tasks:
            await asyncio.wait(list(self._tasks.values()), timeout=5)
        if self.session is not None:
            await self.session.stop()
            self.session = None
