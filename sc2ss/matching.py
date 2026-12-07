"""Decide which Soulseek search results are the track we want, and rank them (biggest first)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

from .textclean import ALT_VERSION_WORDS, QUERY_IGNORE, Track, tokens

# aioslsk AttributeKey values
ATTR_BITRATE, ATTR_DURATION, ATTR_SAMPLE_RATE, ATTR_BIT_DEPTH = 0, 1, 4, 5

# Sanity bounds for lossless audio, in kbit/s, used when a peer doesn't report a duration.
# 16/44.1 FLAC is roughly 500-1100 kbps; 32-bit/192 kHz stereo WAV is 12288 kbps.
MIN_LOSSLESS_KBPS = 300
MAX_LOSSLESS_KBPS = 12_600
SAME_QUALITY = 0.03   # files within 3% of each other's size are treated as the same quality


@dataclass
class MatchOptions:
    formats: tuple[str, ...] = ("flac", "wav")
    max_duration_diff: float = 20.0   # seconds; 0 disables the duration check
    min_size_mb: float = 1.0
    lossless_size_check: bool = True  # size must fit a lossless bitrate (off when probing for MP3s)


@dataclass
class Candidate:
    username: str
    path: str                 # full remote path, used to request the download
    size: int
    ext: str
    has_free_slots: bool = False
    queue_size: int = 0
    avg_speed: int = 0
    duration: int | None = None
    sample_rate: int | None = None
    bit_depth: int | None = None
    bitrate: int | None = None
    artist_match: bool = True
    tier: int = 0             # quality tier: files within ~3% of each other's size share a tier
    notes: list[str] = field(default_factory=list)

    @property
    def basename(self) -> str:
        return re.split(r"[\\/]", self.path)[-1]

    @property
    def quality(self) -> str:
        bits = []
        if self.bit_depth:
            bits.append(f"{self.bit_depth}bit")
        if self.sample_rate:
            bits.append(f"{self.sample_rate / 1000:g}kHz")
        return f"{self.ext.upper()}" + (f" {'/'.join(bits)}" if bits else "")

    @property
    def size_mb(self) -> float:
        return self.size / 1_048_576


def _attrs(file_data) -> dict[int, int]:
    out = {}
    for a in getattr(file_data, "attributes", None) or []:
        out[int(a.key)] = int(a.value)
    return out


def _ext_of(path: str) -> str:
    name = re.split(r"[\\/]", path)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _contains_all(needles: Iterable[str], hay: set[str], allow_missing: int = 0) -> bool:
    needles = list(dict.fromkeys(needles))
    missing = sum(1 for n in needles if n not in hay)
    return missing <= allow_missing


def evaluate(track: Track, path: str, size: int, attrs: dict[int, int],
             opts: MatchOptions) -> tuple[bool, bool, str]:
    """Return (accepted, artist_matched, reason_if_rejected)."""
    ext = _ext_of(path)
    if ext not in opts.formats:
        return False, False, "format"
    if size < opts.min_size_mb * 1_048_576:
        return False, False, "too small"

    parts = re.split(r"[\\/]", path)
    name_tokens = set(tokens(parts[-1].rsplit(".", 1)[0], drop_stopwords=False))
    path_tokens = set(tokens(" ".join(parts), drop_stopwords=False))

    # 1) title words must be in the *file name* (not just the folder, which may be an album name)
    title_toks = [t for t in tokens(track.base_title) if t not in QUERY_IGNORE] or tokens(track.base_title)
    if not _contains_all(title_toks, name_tokens, allow_missing=1 if len(title_toks) >= 5 else 0):
        return False, False, "title"

    # 2) same version: a remix must name the remixer; an original must not be someone's remix
    own = set(tokens(track.title, drop_stopwords=False))
    if track.is_alt_version:
        if not _contains_all(track.version_required_tokens, name_tokens):
            return False, False, "version"
    else:
        extra_alt = (name_tokens & ALT_VERSION_WORDS) - own - {"edit"}
        if extra_alt:
            return False, False, "other version"

    # 3) duration (when both sides know it)
    file_dur = attrs.get(ATTR_DURATION) or None
    dur_confirmed = False
    if track.duration and opts.max_duration_diff > 0:
        if file_dur:
            diff = abs(file_dur - track.duration)
            if diff > opts.max_duration_diff:
                return False, False, "duration"
            dur_confirmed = diff <= 3
        elif opts.lossless_size_check:
            kbps = size * 8 / 1000 / track.duration
            if not (MIN_LOSSLESS_KBPS <= kbps <= MAX_LOSSLESS_KBPS):
                return False, False, "size/duration mismatch"

    # 4) artist anywhere in the path (folders often hold "Artist - Album")
    artist_ok = any(_contains_all(tokens(a), path_tokens) for a in track.artists + [track.artist])
    if not artist_ok and not dur_confirmed:
        return False, False, "artist"

    return True, artist_ok, ""


def rank_candidates(track: Track, results, opts: MatchOptions) -> list[Candidate]:
    """Filter aioslsk SearchResult objects down to matching files, biggest first."""
    seen: set[tuple[str, str]] = set()
    cands: list[Candidate] = []
    for res in results:
        for fd in res.shared_items:
            key = (res.username, fd.filename)
            if key in seen:
                continue
            seen.add(key)
            attrs = _attrs(fd)
            ok, artist_ok, _ = evaluate(track, fd.filename, fd.filesize, attrs, opts)
            if not ok:
                continue
            cands.append(Candidate(
                username=res.username,
                path=fd.filename,
                size=fd.filesize,
                ext=_ext_of(fd.filename),
                has_free_slots=bool(res.has_free_slots),
                queue_size=int(res.queue_size or 0),
                avg_speed=int(res.avg_speed or 0),
                duration=attrs.get(ATTR_DURATION),
                sample_rate=attrs.get(ATTR_SAMPLE_RATE),
                bit_depth=attrs.get(ATTR_BIT_DEPTH),
                bitrate=attrs.get(ATTR_BITRATE),
                artist_match=artist_ok,
            ))

    # Biggest file first, grouped into quality tiers: copies of the same release differ by a few
    # KB (tags, padding), so files within SAME_QUALITY of the tier's biggest count as equal.
    # Inside a tier, peers that can send right away go first. Every lower tier (smaller FLAC/WAV,
    # e.g. 16-bit after 24-bit) is still on the list as a fallback.
    # Artist-confirmed matches beat duration-only matches.
    cands.sort(key=lambda c: (not c.artist_match, -c.size))
    tier, top, group = 0, 0, None
    for c in cands:
        if c.artist_match != group or c.size < top * (1 - SAME_QUALITY):
            tier, top, group = tier + 1, c.size, c.artist_match
        c.tier = tier
    cands.sort(key=lambda c: (c.tier, not c.has_free_slots, c.queue_size, -c.avg_speed, -c.size))
    return cands
