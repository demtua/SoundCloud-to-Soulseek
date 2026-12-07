"""The GUI engine: background asyncio thread, login once, run jobs, report events, cancel."""
import queue
import time

import pytest

import sc2ss.gui.engine as engine_mod
from sc2ss.gui.engine import Engine, Job, RunConfig
from sc2ss.matching import MatchOptions
from sc2ss.pipeline import Options
from sc2ss.textclean import parse_soundcloud_title
from tests.test_pipeline import FakeSession, res


class FakeSlsk(FakeSession):
    instances = []
    slow = False
    results = None
    stuck_users = ()

    def __init__(self, username, password, incomplete_dir, listen_port=0, share_dirs=()):
        super().__init__(FakeSlsk.results or {"artist song": [res("u", r"x\Artist - Song.flac", 100)]},
                         stuck=FakeSlsk.stuck_users)
        self.client = None
        self.username = username
        FakeSlsk.instances.append(self)

    async def start(self):
        if self.username == "bad":
            raise RuntimeError("wrong password")
        self.client = object()

    async def stop(self):
        self.client = None

    async def download(self, cand, tmp, **kw):
        if FakeSlsk.slow:
            import asyncio
            await asyncio.sleep(30)
        return await super().download(cand, tmp, **kw)


@pytest.fixture(autouse=True)
def fake_slsk(monkeypatch):
    FakeSlsk.instances, FakeSlsk.slow, FakeSlsk.results, FakeSlsk.stuck_users = [], False, None, ()
    monkeypatch.setattr(engine_mod, "SoulseekSession", FakeSlsk)
    monkeypatch.setattr(engine_mod.asyncio, "sleep", _fast_sleep(engine_mod.asyncio.sleep))


def _fast_sleep(real):
    async def sleep(s, *a):  # skip the post-login settle delay
        await real(min(s, 0.01) if s == 2 else s)
    return sleep


def collect(q, job_ids, timeout=5):
    msgs, ended = [], set()
    deadline = time.time() + timeout
    while time.time() < deadline and ended != set(job_ids):
        try:
            m = q.get(timeout=0.1)
        except queue.Empty:
            continue
        msgs.append(m)
        if m[0] == "job_end":
            ended.add(m[1])
    return msgs


def cfg(tmp_path, user="me"):
    return RunConfig(user, "pw", 60000, (), Options(out_dir=tmp_path, match=MatchOptions(min_size_mb=0)))


def test_jobs_run_and_report(tmp_path):
    q = queue.Queue()
    eng = Engine(q.put)
    try:
        jobs = [Job(1, parse_soundcloud_title("Artist - Song"), tmp_path / "P"),
                Job(2, parse_soundcloud_title("Artist - Missing"), tmp_path / "P")]
        eng.start_jobs(jobs, cfg(tmp_path))
        msgs = collect(q, {1, 2})
    finally:
        eng.shutdown(2)
    assert ("conn", "online", "Logged in as me") in msgs
    ends = {m[1]: m[2] for m in msgs if m[0] == "job_end"}
    assert ends == {1: "downloaded", 2: "not_found"}
    assert (tmp_path / "P" / "Artist - Song.flac").exists()
    assert len(FakeSlsk.instances) == 1  # logged in once for both jobs


def test_login_failure_fails_jobs(tmp_path):
    q = queue.Queue()
    eng = Engine(q.put)
    try:
        eng.start_jobs([Job(1, parse_soundcloud_title("Artist - Song"), tmp_path)], cfg(tmp_path, "bad"))
        msgs = collect(q, {1})
    finally:
        eng.shutdown(2)
    assert any(m[0] == "conn" and m[1] == "error" and "wrong password" in m[2] for m in msgs)
    assert ("job_end", 1, "failed") in msgs


def test_change_source_from_the_gui(tmp_path):
    FakeSlsk.results = {"artist song": [res("stuck", r"a\Artist - Song.flac", 900),
                                        res("other", r"b\Artist - Song.flac", 500)]}
    FakeSlsk.stuck_users = {"stuck"}
    q = queue.Queue()
    eng = Engine(q.put)
    try:
        eng.start_jobs([Job(1, parse_soundcloud_title("Artist - Song"), tmp_path / "P")], cfg(tmp_path))
        seen = []
        deadline = time.time() + 5
        while time.time() < deadline:     # wait until the menu would have something to offer
            m = q.get(timeout=1)
            seen.append(m)
            if m[0] == "job" and m[2].kind == "sources" and m[2].sources:
                break
        time.sleep(0.1)
        eng.change_source(1, None)        # the "Next best source" menu item
        msgs = seen + collect(q, {1})
    finally:
        eng.shutdown(2)
    assert ("job_end", 1, "downloaded") in msgs
    done = next(m[2] for m in msgs if m[0] == "job" and m[2].kind == "done")
    assert done.candidate.username == "other"


def test_cancel(tmp_path):
    FakeSlsk.slow = True
    q = queue.Queue()
    eng = Engine(q.put)
    try:
        eng.start_jobs([Job(1, parse_soundcloud_title("Artist - Song"), tmp_path)], cfg(tmp_path))
        time.sleep(0.3)
        eng.cancel_all()
        msgs = collect(q, {1})
    finally:
        eng.shutdown(2)
    assert ("job_end", 1, "cancelled") in msgs


def _until(q, pred, timeout=5):
    msgs, deadline = [], time.time() + timeout
    while time.time() < deadline:
        try:
            m = q.get(timeout=0.1)
        except queue.Empty:
            continue
        msgs.append(m)
        if pred(m):
            break
    return msgs


def test_connect_logs_in_without_a_download(tmp_path):
    # Before: clicking "Offline" with no session yet showed "Reconnecting..." and did nothing
    q = queue.Queue()
    eng = Engine(q.put)
    try:
        eng.connect(cfg(tmp_path))
        msgs = _until(q, lambda m: m[:2] == ("conn", "online"))
        assert ("conn", "connecting", "Logging in as me…") in msgs
        assert msgs[-1] == ("conn", "online", "Logged in as me")
        eng.connect(cfg(tmp_path))                       # clicking again: same session, still online
        assert _until(q, lambda m: m[:2] == ("conn", "online"))[-1][:2] == ("conn", "online")
        jobs = [Job(1, parse_soundcloud_title("Artist - Song"), tmp_path / "P")]
        eng.start_jobs(jobs, cfg(tmp_path))
        assert ("job_end", 1, "downloaded") in collect(q, [1])
        assert len(FakeSlsk.instances) == 1              # downloads reuse the startup login
    finally:
        eng.shutdown(timeout=3)


def test_connect_with_wrong_password_says_so(tmp_path):
    q = queue.Queue()
    eng = Engine(q.put)
    try:
        eng.connect(cfg(tmp_path, user="bad"))
        msgs = _until(q, lambda m: m[:2] == ("conn", "error"))
        assert msgs[-1] == ("conn", "error", "Login failed: wrong password")
    finally:
        eng.shutdown(timeout=3)
