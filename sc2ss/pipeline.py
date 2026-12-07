"""Search Soulseek for every track and download the biggest matching lossless file."""
from __future__ import annotations

import asyncio
import csv
import hashlib
import shutil
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .matching import SAME_QUALITY, Candidate, MatchOptions, rank_candidates
from .slsk import NotConnected
from .textclean import Track, build_queries, safe_filename
from .verify import verify_lossless


@dataclass
class Options:
    out_dir: Path
    match: MatchOptions = field(default_factory=MatchOptions)
    search_time: float = 10.0       # seconds to collect search results
    search_time_max: float = 30.0   # ...and keep listening up to this long if nothing usable came yet
    queue_timeout: float = 120.0    # give up on a peer that doesn't start sending by then
    stall_timeout: float = 60.0     # give up if a running transfer stops for this long
    max_attempts: int = 10          # people to try per track (refusals/unreachable don't count)
    connect_timeout: float = 30.0   # give up on a peer that can't even be reached by then
    concurrency: int = 2            # tracks processed in parallel
    min_speed: float = 0.0          # bytes/s; slower peers are dropped (except the last option)
    dry_run: bool = False
    progress_every: float = 10.0    # seconds between progress reports
    log_progress: bool = True       # write progress lines through `say`
    race_size: int = 3              # same-quality sources tried at once to find the fastest
    probe_time: float = 20.0        # in that quick round, a source must start sending within this
    probe_window: float = 6.0       # then speeds are compared for this long and the fastest kept
    busy_wait: float = 600.0        # max wait for someone busy sending us another track (per track)


@dataclass
class TrackEvent:
    """Structured progress for a GUI. kinds: searching, found, downloading, progress, retry,
    done, exists, not_found, failed, would_download"""
    index: int
    kind: str
    text: str = ""
    done: int = 0
    total: int = 0
    speed: float = 0.0
    candidate: Optional[Candidate] = None
    file: str = ""
    sources: Optional[list[Candidate]] = None   # kind "sources": other good files to switch to


SWITCHED = "switched by you"


class TrackControl:
    """Lets a UI steer a running track: drop the current source and switch to another one."""

    def __init__(self):
        self.downloading = False
        self._switch = False
        self._target: Optional[tuple[str, str]] = None

    def request_switch(self, target: Optional[tuple[str, str]] = None) -> bool:
        """Stop the current download and continue with `target` (username, remote path), or with
        the next best source when None. Ignored when nothing is downloading right now."""
        if not self.downloading:
            return False
        self._switch, self._target = True, target
        return True

    def check(self) -> Optional[str]:
        return SWITCHED if self._switch else None

    def take_target(self) -> Optional[tuple[str, str]]:
        target, self._target = self._target, None
        return target

    def peek_target(self) -> Optional[tuple[str, str]]:
        return self._target

    def begin(self):
        self.downloading, self._switch = True, False

    def end(self):
        self.downloading, self._switch = False, False


DROPPED = "a faster source was found"


ALL_AUDIO_FORMATS = ("flac", "wav", "mp3", "m4a", "aac", "ogg", "opus", "wma", "aiff", "aif",
                     "alac", "ape", "wv")


def _reason_kind(reason: str) -> str:
    """Group a failure reason for the 'can't be downloaded right now' summary."""
    r = (reason or "").lower()
    if r == SWITCHED:
        return "skipped by you"
    if "unreachable" in r:
        return "unreachable"
    if "didn't start" in r or "queue" in r:
        return "busy"
    if "too slow" in r:
        return "too slow"
    if "stalled" in r:
        return "stalled"
    if any(m in r for m in ("not a real", "broken", "size mismatch", "compressed", "isn't selected",
                             "no audio")):
        return "bad file"
    if is_refusal(r):
        return "refused"
    return "failed"


def _loose_matches(track: Track, results: list, opts: "Options") -> list[Candidate]:
    """Files that are this track (title, artist, version) in *any* audio format and any length:
    if there are some, the track is on Soulseek even when no file passed the strict checks."""
    probe = MatchOptions(formats=ALL_AUDIO_FORMATS, max_duration_diff=0, min_size_mb=0.3,
                         lossless_size_check=False)
    return rank_candidates(track, results, probe)


def _files(n: int) -> str:
    return f"{n} file{'s' if n != 1 else ''}"


def _searches_working(session, n_results: int) -> bool:
    """Can an empty search be trusted to mean 'not on Soulseek'? Yes if this track's searches
    returned *something*, or the session got results for other searches in the last 5 minutes."""
    if n_results:
        return True
    if not getattr(session, "connected", True):
        return False
    if not hasattr(session, "last_results_at"):
        return True                     # a session that doesn't track this (e.g. in tests)
    last = session.last_results_at
    return last is not None and time.monotonic() - last < 300


def _tmp_path(incomplete_dir: Path, c: Candidate) -> Path:
    key = hashlib.sha1(f"{c.username}\0{c.path}".encode()).hexdigest()[:16]
    return incomplete_dir / f"{key}.{c.ext}.part"


def fmt_size(n: int) -> str:
    return f"{n / 1_048_576:.1f} MB"


def _race_batch(pool: list[Candidate], size: int) -> list[Candidate]:
    """Up to `size` sources (different people) from the best quality tier left in `pool`."""
    tier = pool[0].tier
    batch, users = [], set()
    for c in pool:
        if c.tier == tier and c.username not in users:
            batch.append(c)
            users.add(c.username)
            if len(batch) >= size:
                break
    return batch


@dataclass
class _RaceResult:
    winner: Optional[Candidate] = None
    result: Optional["object"] = None        # the winner's DownloadResult
    working: list = field(default_factory=list)       # were sending fine, just slower than the winner
    not_started: list = field(default_factory=list)   # didn't start in time (busy / queued us)
    failed: list = field(default_factory=list)        # (candidate, reason): refused, unreachable, broke
    switched: bool = False                            # the user asked for another source


async def _race(session, racers: list[Candidate], opts: Options, incomplete_dir: Path,
                control: Optional[TrackControl], quick: bool, min_speed: float,
                on_winner: Callable[[Candidate, Optional[float]], None],
                on_progress: Callable[[Candidate, int, int, float], None]) -> _RaceResult:
    """Start downloading the same track from all `racers` at once. As soon as one sends data,
    compare speeds for `probe_window` seconds, keep the fastest, drop the rest. With one racer
    this is a plain download. In the quick round a racer must start within `probe_time`."""
    loop = asyncio.get_running_loop()
    n = len(racers)
    stop: list[Optional[str]] = [None] * n
    first: list[Optional[tuple[float, int]]] = [None] * n   # (time, bytes) at first data
    last: list[Optional[tuple[float, int]]] = [None] * n
    tmps = [_tmp_path(incomplete_dir, c) for c in racers]
    win: dict[str, Optional[int]] = {"i": 0 if n == 1 else None}
    reported = {"t": 0.0}
    out = _RaceResult()

    def progress_for(i: int):
        def cb(done: int, total: int, speed: float):
            now = loop.time()
            if done > 0 and first[i] is None:
                first[i] = (now, done)
            last[i] = (now, done)
            if win["i"] == i and now - reported["t"] >= opts.progress_every:
                reported["t"] = now
                on_progress(racers[i], done, total, speed)
        return cb

    def stop_for(i: int):
        return lambda: stop[i] or (control.check() if control else None)

    def measured(i: int) -> float:
        (ta, ba), (tb, bb) = first[i], last[i]
        return (bb - ba) / (tb - ta) if tb > ta else 0.0

    queue_timeout = opts.probe_time if quick else opts.queue_timeout
    connect_timeout = min(opts.connect_timeout, max(5.0, opts.probe_time * 0.75)) if quick else opts.connect_timeout
    usage = _peer_usage(session)

    def busy(user: str):                         # mark the person busy with us until it ends
        usage[user] = usage.get(user, 0) + 1

        def release(_task):
            usage[user] = usage.get(user, 1) - 1
            if usage[user] <= 0:
                usage.pop(user, None)
        return release

    tasks = {}
    for i, c in enumerate(racers):
        release = busy(c.username)
        tasks[i] = asyncio.create_task(session.download(
            c, tmps[i], queue_timeout=queue_timeout, stall_timeout=opts.stall_timeout,
            progress=progress_for(i), progress_every=0.5, min_speed=min_speed,
            connect_timeout=connect_timeout, should_stop=stop_for(i)))
        tasks[i].add_done_callback(release)
    if n == 1:
        on_winner(racers[0], None)
    try:
        while tasks:
            await asyncio.wait(list(tasks.values()), timeout=0.25, return_when=asyncio.FIRST_COMPLETED)
            for i in [i for i, t in tasks.items() if t.done()]:
                res, c = tasks.pop(i).result(), racers[i]
                if res.ok:
                    if out.result is not None and out.result.ok:   # a second copy finished too: discard
                        await session.release(res)
                        tmps[i].unlink(missing_ok=True)
                        continue
                    if win["i"] != i:                  # finished during the speed test: it wins
                        win["i"] = i
                        for j in tasks:
                            stop[j] = DROPPED
                    out.winner, out.result = c, res
                elif (i == win["i"] and quick and first[i] is None and res.reason != SWITCHED
                      and not is_refusal(res.reason)):
                    out.not_started.append(c)          # lone quick-round source that didn't start yet
                elif i == win["i"]:
                    out.winner, out.result = c, res
                    out.switched = res.reason == SWITCHED
                elif res.reason == SWITCHED:
                    out.switched = True
                    (out.working if first[i] else out.not_started).append(c)
                elif res.reason == DROPPED:
                    out.working.append(c)
                elif is_refusal(res.reason) or first[i] is not None:
                    out.failed.append((c, res.reason))
                else:
                    out.not_started.append(c)
            if win["i"] is None and tasks:
                started = [i for i in tasks if first[i] is not None]
                if started:
                    elapsed = loop.time() - min(first[i][0] for i in started)
                    waiting = any(first[i] is None for i in tasks)
                    if elapsed >= opts.probe_window or (not waiting and elapsed >= min(2.0, opts.probe_window)):
                        best = max(started, key=measured)
                        win["i"] = best
                        for j in tasks:
                            if j != best:
                                stop[j] = DROPPED
                        on_winner(racers[best], measured(best))
    finally:
        for t in tasks.values():
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks.values(), return_exceptions=True)
    return out


@dataclass
class TrackOutcome:
    index: int
    track: Track
    status: str            # downloaded | exists | not_found | failed | would_download
    file: str = ""
    size: int = 0
    user: str = ""
    detail: str = ""


def _fmt_dur(seconds: float | None) -> str:
    if not seconds:
        return "?:??"
    s = int(round(seconds))
    return f"{s // 60}:{s % 60:02d}"


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    for n in range(2, 1000):
        p = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not p.exists():
            return p
    raise FileExistsError(path)


MAX_TRIES = 25  # hard cap per track, counting instant refusals

# Quick failures: the peer refused or couldn't be reached. They don't use up an attempt.
_REFUSALS = ("not shared", "banned", "too many", "pending shutdown", "queue full",
             "disallowed", "file read error", "remote file error", "unreachable")
# Of those, the ones that say something about the *peer*, not just that one file.
_PEER_REFUSALS = ("not shared", "banned", "too many", "pending shutdown", "queue full", "unreachable")
_PEER_BLOCKS = ("banned", "pending shutdown")  # skip this peer for the rest of the session at once


def is_refusal(reason: str) -> bool:
    r = (reason or "").lower()
    return any(m in r for m in _REFUSALS)


def _strike(denials: dict[str, int], user: str, reason: str) -> None:
    r = (reason or "").lower()
    if any(m in r for m in _PEER_BLOCKS):
        denials[user] = denials.get(user, 0) + 2
    elif any(m in r for m in _PEER_REFUSALS):
        denials[user] = denials.get(user, 0) + 1


def _denied(denials: dict[str, int], user: str) -> bool:
    """Peers that refused twice (any tracks) are skipped; once = tried last."""
    return denials.get(user, 0) >= 2


def _peer_usage(session) -> dict[str, int]:
    """username -> how many of our downloads that person is busy with right now (all tracks)."""
    d = getattr(session, "peer_usage", None)
    if d is None:
        d = {}
        try:
            session.peer_usage = d
        except AttributeError:
            pass
    return d


def _peer_denials(session) -> dict[str, int]:
    d = getattr(session, "peer_denials", None)
    if d is None:
        d = {}
        try:
            session.peer_denials = d
        except AttributeError:
            pass
    return d


def existing_download(dest_dir: Path, stem: str, formats: tuple[str, ...]) -> Path | None:
    for fmt in formats:
        p = dest_dir / f"{stem}.{fmt}"
        if p.exists() and p.stat().st_size > 0:
            return p
    return None


async def process_track(session, idx: int, total: int, track: Track, opts: Options,
                        dest_dir: Path, incomplete_dir: Path, say: Callable[[str], None],
                        emit: Optional[Callable[[TrackEvent], None]] = None,
                        control: Optional[TrackControl] = None) -> TrackOutcome:
    tag = f"[{idx}/{total}] {track.display}" if total else f"[{idx}] {track.display}"
    stem = safe_filename(track.display)
    ev = emit or (lambda e: None)

    have = existing_download(dest_dir, stem, opts.match.formats)
    if have:
        say(f"{tag}: already downloaded ({have.name})")
        ev(TrackEvent(idx, "exists", f"Already downloaded: {have.name}", file=str(have)))
        return TrackOutcome(idx, track, "exists", file=str(have), size=have.stat().st_size)

    denials = _peer_denials(session)
    tried_queries: list[str] = []
    tried_files: set[tuple[str, str]] = set()
    failed_users: set[str] = set()
    reasons: list[str] = []
    attempts = tries = 0   # attempts: real tries (limited by max_attempts); tries: incl. instant refusals
    found_any = False

    # Every search's results, kept *live*: replies that arrive late (slow / firewalled peers) are
    # appended by the session, so later rounds see them too, like a search window in SoulseekQt.
    result_sets: list[list] = []
    user_reason: dict[str, str] = {}             # why each person couldn't send it (for the summary)
    working_keys: set[tuple[str, str]] = set()   # were sending fine, dropped as slower: retry first
    patient_keys: list[tuple[str, str]] = []     # didn't start quickly (busy / queued): try last

    def key(c: Candidate) -> tuple[str, str]:
        return (c.username, c.path)

    def usable(c: Candidate) -> bool:
        return c.username not in failed_users and not _denied(denials, c.username)

    def pool() -> tuple[list[Candidate], list[Candidate]]:
        """(quick, patient) candidates from everything found so far, best first."""
        ranked = [c for c in rank_candidates(track, [r for rs in result_sets for r in rs], opts.match)
                  if usable(c)]
        ranked.sort(key=lambda c: denials.get(c.username, 0) > 0)   # stable: refused-once go last
        quick = ([c for c in ranked if key(c) in working_keys]
                 + [c for c in ranked if key(c) not in tried_files])
        by_key = {key(c): c for c in ranked}
        return quick, [by_key[k] for k in patient_keys if k in by_key]

    usage = _peer_usage(session)
    loop = asyncio.get_running_loop()
    wait_left = [opts.busy_wait]                 # per-track budget for waiting on busy people

    def peer_free(c: Candidate) -> bool:
        """Not sending us anything for another track right now."""
        return usage.get(c.username, 0) == 0

    async def wait_for_peers(cands: list[Candidate]) -> str:
        """Wait until one of these people finishes sending us another track. Returns
        'free' | 'better' (a free person with the same quality appeared) | 'switch' (Change
        source picked one) | 'skip' (Change source: next best) | 'timeout'."""
        users = sorted({c.username for c in cands})
        floor = max(c.size for c in cands) * (1 - SAME_QUALITY)
        who = users[0] if len(users) == 1 else f"{len(users)} people"
        if wait_left[0] <= 0:
            return "timeout"
        say(f"{tag}: best copy is with {', '.join(users)}, busy sending you another track: waiting")
        q_now, p_now = pool()
        ev(TrackEvent(idx, "sources", sources=[c for c in q_now + p_now if c.username not in users]))
        ev(TrackEvent(idx, "waiting", f"Waiting for {who} to finish sending you another track…",
                      candidate=cands[0] if len(users) == 1 else None, total=cands[0].size))
        if control:
            control.begin()                      # lets "Change source" interrupt the wait
        started, last_pool = loop.time(), loop.time()
        try:
            while True:
                await asyncio.sleep(0.25)
                now = loop.time()
                if now - started >= wait_left[0]:
                    return "timeout"
                if control and control.check():
                    return "switch" if control.peek_target() else "skip"
                if any(usage.get(u, 0) == 0 for u in users):
                    return "free"
                if now - last_pool >= 2:         # late results may bring a free, equally good copy
                    last_pool = now
                    if any(peer_free(c) and c.size >= floor for c in pool()[0]):
                        return "better"
        finally:
            wait_left[0] -= loop.time() - started
            if control:
                control.end()

    def search_wanted(results: list) -> bool:
        return any(usable(c) and key(c) not in tried_files
                   for c in rank_candidates(track, results, opts.match))

    # Go through the searches from specific to loose. If every sharer found so far fails
    # (e.g. "File not shared."), the next search is used to find *other* sharers of the track.
    for query in build_queries(track):
        if attempts >= opts.max_attempts or tries >= MAX_TRIES:
            break
        tried_queries.append(query)
        ev(TrackEvent(idx, "searching", f"Looking for other sharers: “{query}”" if found_any
                      else f"Searching “{query}”"))

        def on_rate_wait(w: float):
            say(f"{tag}: search rate limit, waiting {w:.0f}s")
            ev(TrackEvent(idx, "searching", f"Search limit reached, waiting {w:.0f}s…"))

        def on_conn_wait(msg: str):
            say(f"{tag}: {msg}")
            ev(TrackEvent(idx, "searching", msg))

        try:
            results = await session.search(query, opts.search_time, on_rate_wait=on_rate_wait,
                                           wanted=search_wanted, max_wait=opts.search_time_max,
                                           on_wait=on_conn_wait)
        except NotConnected as exc:
            say(f"{tag}: {exc}")
            ev(TrackEvent(idx, "failed", str(exc)))
            return TrackOutcome(idx, track, "failed", detail=str(exc))
        result_sets.append(results)
        quick, patient = pool()
        n_files = sum(len(r.shared_items) for r in results)
        say(f"{tag}: '{query}' -> {n_files} results, {len(quick) + len(patient)} usable matching "
            f"{'/'.join(opts.match.formats)}")
        if not quick and not patient:
            continue
        if not found_any:
            ev(TrackEvent(idx, "found", f"{len(quick) + len(patient)} matching file(s) from {n_files} results"))
        found_any = True

        if opts.dry_run:
            best = (quick or patient)[0]
            say(f"{tag}: would download {best.size_mb:.1f} MB {best.quality} "
                f"({_fmt_dur(best.duration)}) from {best.username}: {best.basename}")
            ev(TrackEvent(idx, "would_download", best.basename, candidate=best, total=best.size))
            return TrackOutcome(idx, track, "would_download", file=best.path, size=best.size,
                                user=best.username)

        # Quick rounds: race up to `race_size` sources of the best quality left, keep the fastest.
        # When nobody of that quality starts sending, move down to the next quality. Sources that
        # didn't start in time (busy / queued) get a patient try at the end.
        while attempts < opts.max_attempts and tries < MAX_TRIES:
            quick, patient = pool()               # re-read: picks up late search results
            target = control.take_target() if control else None
            chosen = next((c for c in quick + patient if key(c) == target), None) if target else None
            if chosen:                                    # picked in "Change source": give it a full chance
                batch, fast = [chosen], False
            elif quick:
                top = quick[0].tier          # ranked order: working first, refused-before last
                best = [c for c in quick if c.tier == top]
                free_best = [c for c in best if peer_free(c)]
                if free_best:                             # never race someone already sending us a file
                    batch, fast = _race_batch(free_best, max(1, opts.race_size)), True
                else:
                    # The best quality is only with people busy sending us *another* track. Most
                    # Soulseek clients send one file at a time per person, so wait for them.
                    if await wait_for_peers(best) in ("timeout", "skip"):
                        for c in best:                    # stop waiting: try lower quality first
                            tried_files.add(key(c))
                            if key(c) not in patient_keys:
                                patient_keys.append(key(c))
                            user_reason.setdefault(c.username, "busy with your other download")
                    continue
            elif patient:
                free_patient = [c for c in patient if peer_free(c)]
                if free_patient:
                    batch, fast = [free_patient[0]], False
                elif await wait_for_peers(patient) in ("timeout", "skip"):
                    batch, fast = [patient[0]], False     # out of patience: queue with them anyway
                else:
                    continue
            else:
                break
            batch_keys = {key(c) for c in batch}
            users = {c.username for c in batch}
            working_keys.difference_update(batch_keys)
            patient_keys[:] = [k for k in patient_keys if k not in batch_keys]
            quick = [c for c in quick if key(c) not in batch_keys]
            patient = [c for c in patient if key(c) not in batch_keys]
            # tell the UI which other good files it can switch to
            ev(TrackEvent(idx, "sources", sources=[c for c in quick + patient if c.username not in users]))
            # Don't drop a slow peer if it's the last working option: slow beats nothing.
            others_left = attempts + 1 < opts.max_attempts and (
                len(batch) > 1 or any(c.username not in users for c in quick))
            min_speed = opts.min_speed if others_left else 0.0

            first = batch[0]
            if len(batch) > 1:
                say(f"{tag}: testing {len(batch)} sources of {first.size_mb:.0f} MB {first.quality} for speed: "
                    + ", ".join(c.username for c in batch))
                ev(TrackEvent(idx, "downloading", f"{fmt_size(first.size)} · {first.quality} · testing "
                              f"{len(batch)} sources for speed…", total=first.size))

            def on_winner(c: Candidate, speed: Optional[float], _n=len(batch)):
                if _n > 1:
                    note = f"fastest of {_n}" + (f" at {speed / 1_048_576:.2f} MB/s" if speed else "")
                    say(f"{tag}: {note}: {c.username}")
                else:
                    note = "Waiting for peer…" if not c.has_free_slots else "Connecting…"
                    say(f"{tag}: downloading {c.size_mb:.1f} MB {c.quality} from {c.username}"
                        f"{'' if c.has_free_slots else ' (peer has a queue)'}: {c.basename}")
                ev(TrackEvent(idx, "downloading", note, candidate=c, total=c.size))

            def on_progress(c: Candidate, done: int, total_bytes: int, speed: float):
                if opts.log_progress:
                    pct = 100 * done / total_bytes if total_bytes else 0
                    say(f"{tag}: {pct:5.1f}% of {total_bytes / 1_048_576:.1f} MB @ {speed / 1_048_576:.2f} MB/s")
                ev(TrackEvent(idx, "progress", done=done, total=total_bytes, speed=speed, candidate=c))

            tries += len(batch)
            tried_files.update((c.username, c.path) for c in batch)
            if control:
                control.begin()
            try:
                race = await _race(session, batch, opts, incomplete_dir, control, fast, min_speed,
                                   on_winner, on_progress)
            finally:
                if control:
                    control.end()

            for c, why in race.failed:                    # refused / unreachable / broke off
                failed_users.add(c.username)
                user_reason[c.username] = why
                reasons.append(f"{c.username}: {why}")
                if is_refusal(why):
                    _strike(denials, c.username, why)
                say(f"{tag}: {c.username}: {why}")
            working_keys.update(key(c) for c in race.working)     # fine, just slower: next in line
            patient_keys.extend(k for k in (key(c) for c in race.not_started) if k not in patient_keys)
            for c in race.not_started:
                user_reason.setdefault(c.username, "didn't start in time")

            if race.winner is None:
                if race.switched:
                    ev(TrackEvent(idx, "retry", "Switching source…"))
                    continue
                quick, patient = pool()
                if quick and quick[0].tier != first.tier and quick[0].size < first.size:
                    nxt = "trying lower quality"
                elif quick:
                    nxt = "trying other sources"
                else:
                    nxt = "waiting longer for busy sources" if patient else "no sources left"
                who = "None of the sources" if len(batch) > 1 else first.username
                say(f"{tag}: {who} didn't start sending within {opts.probe_time:.0f}s, {nxt}")
                ev(TrackEvent(idx, "retry", f"{who} didn't start within {opts.probe_time:.0f}s — {nxt}"))
                continue

            cand, res = race.winner, race.result
            tmp = _tmp_path(incomplete_dir, cand)
            if res.ok:
                actual = tmp.stat().st_size if tmp.exists() else -1
                real_fmt, bad = (None, f"size mismatch ({actual} != {cand.size})") \
                    if cand.size and actual != cand.size else verify_lossless(tmp, opts.match.formats)
                if real_fmt is None:  # wrong size, or not genuinely FLAC/WAV inside: discard it
                    await session.release(res)
                    tmp.unlink(missing_ok=True)
                    res.ok, res.reason = False, bad
                else:
                    dest_dir.mkdir(parents=True, exist_ok=True)
                    final = _unique_path(dest_dir / f"{stem}.{real_fmt}")
                    shutil.move(str(tmp), str(final))
                    await session.release(res)
                    speed = actual / res.seconds if res.seconds else 0
                    say(f"{tag}: DONE -> {final.name} ({cand.size_mb:.1f} MB, {speed / 1_048_576:.2f} MB/s)")
                    ev(TrackEvent(idx, "done", final.name, done=actual, total=actual, speed=speed,
                                  candidate=cand, file=str(final)))
                    return TrackOutcome(idx, track, "downloaded", file=str(final), size=actual,
                                        user=cand.username)

            failed_users.add(cand.username)
            user_reason[cand.username] = res.reason
            reasons.append(f"{cand.username}: {res.reason}")
            if res.reason == SWITCHED:  # the user's choice: no attempt used, no mark against the peer
                say(f"{tag}: switched away from {cand.username} by request")
                ev(TrackEvent(idx, "retry", f"Switched away from {cand.username}", candidate=cand))
                continue
            if is_refusal(res.reason):
                _strike(denials, cand.username, res.reason)
                note = "refused"
            else:
                attempts += 1
                note = "failed"
            say(f"{tag}: {note} by {cand.username} ({res.reason}), trying another person")
            ev(TrackEvent(idx, "retry", f"{cand.username}: {res.reason} — trying another person",
                          candidate=cand))

    everything = [r for rs in result_sets for r in rs]
    wanted_fmt = "/".join(f.upper() for f in opts.match.formats)

    def unavailable(why: str) -> TrackOutcome:
        text = f"Unavailable at the moment · {why}"
        say(f"{tag}: {text}")
        ev(TrackEvent(idx, "unavailable", text))
        return TrackOutcome(idx, track, "unavailable",
                            detail=text + (" | " + "; ".join(reasons) if reasons else ""))

    # 1) Good FLAC/WAV sources exist, but nobody could send: say why, per person
    sharers = {c.username for c in rank_candidates(track, everything, opts.match)}
    if sharers:
        kinds = Counter(_reason_kind(user_reason[u]) if u in user_reason
                        else ("refused earlier" if _denied(denials, u) else "not tried")
                        for u in sharers)
        n = len(sharers)
        return unavailable(f"on Soulseek ({n} source{'s' if n != 1 else ''}) but nobody can send it "
                           "right now: " + ", ".join(f"{c} {k}" for k, c in kinds.most_common()))

    # 2) The track is on Soulseek, just not in a usable form right now
    loose = _loose_matches(track, everything, opts)
    if loose:
        lossless = [c for c in loose if c.ext in opts.match.formats]
        if lossless:
            return unavailable(f"{wanted_fmt} on Soulseek, but a different length than the SoundCloud "
                               f"version (maybe another edit) · {_files(len(lossless))}")
        kinds = Counter(c.ext for c in loose)
        return unavailable(f"on Soulseek only as {', '.join(k.upper() for k, _ in kinds.most_common())} "
                           f"right now, not {wanted_fmt} · {_files(len(loose))}")

    # 3) Nothing found. Only call that "not on Soulseek" if searching was actually working.
    if not _searches_working(session, sum(len(r.shared_items) for r in everything)):
        return unavailable("Soulseek searches weren't returning anything (connection problem?), "
                           "so it couldn't be checked. Try again.")
    text = "Not on Soulseek · nobody shares this track"
    say(f"{tag}: {text}")
    ev(TrackEvent(idx, "not_found", text))
    return TrackOutcome(idx, track, "not_found", detail=f"{text} · searched: " + " | ".join(tried_queries))


async def process_all(session, tracks: list[Track], opts: Options, dest_dir: Path,
                      say: Callable[[str], None] = print,
                      emit: Optional[Callable[[TrackEvent], None]] = None) -> list[TrackOutcome]:
    incomplete_dir = opts.out_dir / "_incomplete"
    incomplete_dir.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(max(1, opts.concurrency))
    total = len(tracks)

    async def run(i: int, t: Track) -> TrackOutcome:
        async with sem:
            try:
                return await process_track(session, i, total, t, opts, dest_dir, incomplete_dir,
                                           say, emit)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # one broken track shouldn't stop the playlist
                say(f"[{i}/{total}] {t.display}: error: {exc!r}")
                if emit:
                    emit(TrackEvent(i, "failed", f"error: {exc}"))
                return TrackOutcome(i, t, "failed", detail=f"error: {exc!r}")

    return list(await asyncio.gather(*(run(i, t) for i, t in enumerate(tracks, 1))))


def write_report(outcomes: list[TrackOutcome], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["no", "status", "artist", "title", "soundcloud_title", "duration",
                    "file", "size_mb", "soulseek_user", "detail", "soundcloud_url"])
        for o in outcomes:
            w.writerow([o.index, o.status, o.track.artist, o.track.title, o.track.source_title,
                        _fmt_dur(o.track.duration), o.file,
                        f"{o.size / 1_048_576:.1f}" if o.size else "", o.user, o.detail, o.track.url])
