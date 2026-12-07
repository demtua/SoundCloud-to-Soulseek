"""Tracks that couldn't be downloaded, kept across sessions in missed_tracks.json (data folder).

A track goes on the list when a download ends as unavailable, not on Soulseek or failed, from
the app or the command line. It comes off again once it is downloaded (or found already on disk),
or when you remove it. Every change re-reads the file first, so the app and a command-line run
don't overwrite each other's entries."""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Callable, Iterable

from .paths import DATA_DIR
from .textclean import Track, fold

MISSED_FILE = DATA_DIR / "missed_tracks.json"
MISSED = ("unavailable", "not_found", "failed")   # statuses that put a track on the list
GOT_IT = ("downloaded", "exists")                  # statuses that take it off again
MAX_ENTRIES = 5000                                 # oldest drop off beyond this

_TRACK_FIELDS = {f.name for f in fields(Track)}
_TIME = "%Y-%m-%dT%H:%M:%S"


def track_key(track: Track) -> str:
    return fold(track.display)


def now_text() -> str:
    return time.strftime(_TIME)


@dataclass
class MissedTrack:
    track: Track
    status: str                 # unavailable | not_found | failed (the latest try)
    reason: str = ""            # what the app said, e.g. "Not on Soulseek · nobody shares this track"
    playlist: str = ""          # where it came from
    first_missed: str = ""      # local time, 2026-12-07T14:03:11
    last_tried: str = ""
    tries: int = 1

    @property
    def key(self) -> str:
        return track_key(self.track)

    @property
    def category(self) -> str:
        """Same grouping as the Downloads tabs: missing (not on Soulseek) | unavailable."""
        return "missing" if self.status == "not_found" else "unavailable"

    @property
    def short_reason(self) -> str:
        """The reason without the part the status label already says."""
        r = self.reason
        for prefix in ("Unavailable at the moment · ", "Not on Soulseek · "):
            if r.startswith(prefix):
                return r[len(prefix):]
        return r

    def to_json(self) -> dict:
        d = asdict(self)
        d["track"] = asdict(self.track)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "MissedTrack | None":
        try:
            t = {k: v for k, v in (d.get("track") or {}).items() if k in _TRACK_FIELDS}
            if not t.get("artist") and not t.get("title"):
                return None
            track = Track(**{"artist": "", "title": "", **t})
        except (TypeError, ValueError, AttributeError):
            return None
        try:
            tries = max(1, int(d.get("tries") or 1))
        except (TypeError, ValueError):
            tries = 1
        status = d.get("status") if d.get("status") in MISSED else "failed"
        return cls(track, status, str(d.get("reason") or ""), str(d.get("playlist") or ""),
                   str(d.get("first_missed") or ""), str(d.get("last_tried") or ""), tries)


class MissedTracks:
    def __init__(self, path: Path = MISSED_FILE):
        self.path = Path(path)
        self._cache: list[MissedTrack] = []
        self._stamp = None

    # ---- reading ---------------------------------------------------------------------------
    def _file_stamp(self):
        try:
            st = self.path.stat()
            return st.st_mtime_ns, st.st_size
        except OSError:
            return None

    def _read(self) -> dict[str, MissedTrack]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        out: dict[str, MissedTrack] = {}
        for d in data.get("tracks", []) if isinstance(data, dict) else []:
            e = MissedTrack.from_json(d) if isinstance(d, dict) else None
            if e and e.key not in out:
                out[e.key] = e
        return out

    def all(self) -> list[MissedTrack]:
        """Every missed track, most recently tried first. Re-reads the file only if it changed."""
        stamp = self._file_stamp()
        if stamp != self._stamp:
            self._cache = sorted(self._read().values(), key=lambda e: e.last_tried, reverse=True)
            self._stamp = stamp
        return list(self._cache)

    def __len__(self) -> int:
        return len(self.all())

    # ---- changing --------------------------------------------------------------------------
    def _write(self, entries: dict[str, MissedTrack]) -> None:
        items = sorted(entries.values(), key=lambda e: e.last_tried, reverse=True)[:MAX_ENTRIES]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "tracks": [e.to_json() for e in items]},
                                  indent=1, ensure_ascii=False), encoding="utf-8")
        for attempt in range(5):     # Windows: another program may be reading the file right now
            try:
                os.replace(tmp, self.path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05)
        self._cache, self._stamp = items, self._file_stamp()

    def _change(self, fn: Callable[[dict[str, MissedTrack]], bool]) -> bool:
        entries = self._read()
        changed = fn(entries)
        if changed:
            self._write(entries)
        return changed

    def update(self, missed: Iterable[tuple[Track, str, str]] = (), got: Iterable[Track] = (),
               playlist: str = "") -> bool:
        """missed: (track, status, reason) to add or bump; got: tracks downloaded since.
        Returns True if the list changed."""
        missed, got = list(missed), list(got)
        when = now_text()

        def apply(entries: dict[str, MissedTrack]) -> bool:
            changed = False
            for track in got:
                changed |= entries.pop(track_key(track), None) is not None
            for track, status, reason in missed:
                if status not in MISSED:
                    continue
                key = track_key(track)
                old = entries.get(key)
                if old:
                    old.track, old.status, old.reason = track, status, reason or old.reason
                    old.playlist = playlist or old.playlist
                    old.last_tried, old.tries = when, old.tries + 1
                else:
                    entries[key] = MissedTrack(track, status, reason, playlist, when, when)
                changed = True
            return changed
        return self._change(apply)

    def record(self, track: Track, status: str, reason: str = "", playlist: str = "") -> bool:
        return self.update(missed=[(track, status, reason)], playlist=playlist)

    def resolve(self, track: Track) -> bool:
        """The track was downloaded after all: take it off the list."""
        return self.update(got=[track])

    def remove(self, keys: Iterable[str]) -> int:
        keys = set(keys)
        n = 0

        def apply(entries):
            nonlocal n
            for k in keys:
                n += entries.pop(k, None) is not None
            return n > 0
        self._change(apply)
        return n

    def clear(self) -> int:
        n = 0

        def apply(entries):
            nonlocal n
            n = len(entries)
            entries.clear()
            return n > 0
        self._change(apply)
        return n


def record_outcomes(outcomes, playlist: str, store: MissedTracks | None = None) -> bool:
    """Command line: put a run's misses on the list and take its downloads off."""
    missed = [(o.track, o.status, o.detail.split(" | ")[0].split(" · searched:")[0])
              for o in outcomes if o.status in MISSED]
    got = [o.track for o in outcomes if o.status in GOT_IT]
    return (store or MissedTracks()).update(missed, got, playlist)


def as_text(entries: Iterable[MissedTrack]) -> str:
    """'Artist - Title' lines: the format Open .txt… (and the command line) reads back."""
    lines = [f"# SC2SS: tracks not downloaded yet ({time.strftime('%Y-%m-%d')})"]
    lines += [e.track.display for e in entries]
    return "\n".join(lines) + "\n"


def when_text(stamp: str, now: float | None = None) -> str:
    """'today 14:03', 'yesterday 09:12', '3 Dec', '3 Dec 2025'."""
    try:
        t = time.strptime(stamp, _TIME)
    except (TypeError, ValueError):
        return ""
    now_t = time.localtime(now)
    day = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1))
    today = time.mktime((now_t.tm_year, now_t.tm_mon, now_t.tm_mday, 12, 0, 0, 0, 0, -1))
    days = round((today - day) / 86400)
    clock = f"{t.tm_hour:02d}:{t.tm_min:02d}"
    if days == 0:
        return f"today {clock}"
    if days == 1:
        return f"yesterday {clock}"
    month = time.strftime("%b", t)
    return f"{t.tm_mday} {month}" if t.tm_year == now_t.tm_year else f"{t.tm_mday} {month} {t.tm_year}"
