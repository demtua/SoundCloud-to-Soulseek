"""Check that a downloaded file really is FLAC or WAV (by its contents, not its name)."""
from __future__ import annotations

import struct
from pathlib import Path

# WAV format tags that hold uncompressed audio: PCM, IEEE float, WAVE_FORMAT_EXTENSIBLE
_WAV_LOSSLESS_TAGS = {1, 3, 0xFFFE}


def _skip_id3(f) -> bytes:
    """Return the first bytes after an ID3v2 tag (some taggers put one in front of FLAC)."""
    head = f.read(10)
    if head[:3] == b"ID3" and len(head) == 10:
        size = (head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9]
        f.seek(10 + size + (10 if head[5] & 0x10 else 0))
        return f.read(64)
    return head + f.read(54)


def sniff(path: Path) -> str:
    """'flac', 'wav', or a best guess at what the file really is."""
    with open(path, "rb") as f:
        head = _skip_id3(f)
    if head[:4] == b"fLaC":
        return "flac"
    if head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"OggS":
        return "ogg"
    if head[4:8] == b"ftyp":
        return "m4a/mp4"
    if len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0:
        return "mp3"
    if head[:4] == b"FORM":
        return "aiff"
    return "unknown"


def _wav_format_tag(path: Path) -> int | None:
    with open(path, "rb") as f:
        f.seek(12)
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                return None
            cid, size = hdr[:4], struct.unpack("<I", hdr[4:])[0]
            if cid == b"fmt ":
                data = f.read(2)
                return struct.unpack("<H", data)[0] if len(data) == 2 else None
            f.seek(size + (size & 1), 1)


def verify_lossless(path: Path, allowed: tuple[str, ...] = ("flac", "wav")) -> tuple[str | None, str]:
    """Return (real_format, "") if the file is a genuine FLAC/WAV in `allowed`,
    else (None, reason)."""
    try:
        kind = sniff(path)
    except OSError as exc:
        return None, f"can't read file: {exc}"
    if kind not in ("flac", "wav"):
        return None, f"not a real FLAC/WAV (it's {kind})"
    if kind not in allowed:
        return None, f"file is really {kind.upper()}, which isn't selected"
    if kind == "wav":
        tag = _wav_format_tag(path)
        if tag not in _WAV_LOSSLESS_TAGS:
            return None, f"WAV with compressed audio inside (format {tag})"
        return "wav", ""
    try:  # make sure the FLAC stream header is intact and has audio
        from mutagen.flac import FLAC
        info = FLAC(str(path)).info
        if not info.length or not info.sample_rate:
            return None, "FLAC has no audio"
    except Exception as exc:
        return None, f"broken FLAC ({exc.__class__.__name__})"
    return "flac", ""
