"""Read a SoundCloud playlist / album / track URL into a list of Track objects (via yt-dlp)."""
from __future__ import annotations

import logging
import re
from typing import Callable, Optional

from .textclean import Track, parse_soundcloud_title

# yt-dlp names SoundCloud artwork sizes; 100x100 is plenty for a list thumbnail
_ARTWORK_PREFERENCE = ("large", "t67x67", "t300x300", "badge", "crop", "t500x500", "original")


class _YtdlLogger:
    """Send yt-dlp output to logging (it must not write to a missing console under pythonw)."""
    _log = logging.getLogger("yt_dlp")

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        self._log.warning(msg)

    def error(self, msg):
        self._log.error(msg)


def _normalize_url(url: str) -> str:
    url = url.strip()
    url = re.sub(r"^https?://(m\.|www\.)?soundcloud\.com", "https://soundcloud.com", url)
    return url.split("#")[0].split("?")[0]  # drop ?si=...&utm_source=... share params


def _artwork(info: dict) -> str:
    thumbs = {t.get("id"): t.get("url") for t in info.get("thumbnails") or [] if t.get("url")}
    for key in _ARTWORK_PREFERENCE:
        if thumbs.get(key):
            return thumbs[key]
    return info.get("thumbnail") or next(iter(thumbs.values()), "")


def _to_track(info: dict) -> Track:
    artists = info.get("artists") or []
    duration = info.get("duration")
    track = parse_soundcloud_title(
        raw_title=info.get("title") or info.get("track") or "",
        uploader=info.get("uploader") or "",
        metadata_artist=artists[0] if artists else None,
        duration=float(duration) if duration else None,
        url=info.get("webpage_url") or info.get("url") or "",
    )
    track.artwork_url = _artwork(info)
    return track


def fetch_playlist(url: str, log: Callable[[str], None] = print,
                   on_playlist: Optional[Callable[[str, int], None]] = None,
                   on_track: Optional[Callable[[int, int, Track], None]] = None,
                   should_stop: Optional[Callable[[], bool]] = None) -> tuple[str, list[Track]]:
    """Return (playlist_title, tracks). Works for sets/albums, single tracks and user pages.
    `on_playlist(title, count)` and `on_track(i, count, track)` report progress as it loads."""
    from yt_dlp import YoutubeDL  # imported lazily: it's slow to import

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noprogress": True,
            "logger": _YtdlLogger()}
    tracks: list[Track] = []
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(_normalize_url(url), download=False, process=False)
        if info.get("_type") not in ("playlist", "multi_video"):
            track = _to_track(info)
            title = info.get("title") or "SoundCloud"
            if on_playlist:
                on_playlist(title, 1)
            if on_track:
                on_track(1, 1, track)
            return title, [track]

        title = info.get("title") or "SoundCloud playlist"
        entries = list(info.get("entries") or [])
        log(f"Playlist: {title} ({len(entries)} tracks) - reading track info...")
        if on_playlist:
            on_playlist(title, len(entries))
        for i, entry in enumerate(entries, 1):
            if should_stop and should_stop():
                break
            try:
                if entry.get("title") and entry.get("uploader"):
                    full = entry
                else:
                    full = ydl.extract_info(entry["url"], download=False, process=False,
                                            ie_key=entry.get("ie_key"))
                track = _to_track(full)
                tracks.append(track)
                if on_track:
                    on_track(i, len(entries), track)
            except Exception as exc:  # deleted / geo-blocked / private track
                log(f"  ! skipped playlist item {i}: {str(exc).splitlines()[0][:150]}")
            if i % 10 == 0:
                log(f"  ...{i}/{len(entries)}")
    return title, tracks
