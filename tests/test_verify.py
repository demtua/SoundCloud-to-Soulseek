import struct

import pytest

from sc2ss.verify import verify_lossless
from tests.test_pipeline import fake_audio


@pytest.mark.parametrize("content, expected", [
    (fake_audio("flac", 200), ("flac", "")),
    (fake_audio("wav", 200), ("wav", "")),
    (b"ID3\x04\x00\x00\x00\x00\x00\x0a" + b"\0" * 10 + fake_audio("flac", 200), ("flac", "")),  # ID3 in front
    (b"\0" * 200, (None, "not a real FLAC/WAV (it's unknown)")),
    (b"\xff\xfb\x90\x64" + b"\0" * 200, (None, "not a real FLAC/WAV (it's mp3)")),
    (b"\0\0\0\x20ftypM4A " + b"\0" * 200, (None, "not a real FLAC/WAV (it's m4a/mp4)")),
    (b"OggS" + b"\0" * 200, (None, "not a real FLAC/WAV (it's ogg)")),
    (b"fLaC" + b"\0" * 200, (None, "broken FLAC (FLACNoHeaderError)")),
])
def test_verify(tmp_path, content, expected):
    p = tmp_path / "x.flac"
    p.write_bytes(content)
    result = verify_lossless(p)
    assert result[0] == expected[0]
    assert result[1].startswith(expected[1].split(" (")[0])


def test_wav_with_mp3_inside_is_rejected(tmp_path):
    p = tmp_path / "x.wav"
    p.write_bytes(b"RIFF" + struct.pack("<I", 100) + b"WAVE" + b"fmt " +
                  struct.pack("<IHHIIHH", 16, 0x55, 2, 44100, 16000, 1, 0) + b"data" + b"\0" * 64)
    assert verify_lossless(p) == (None, "WAV with compressed audio inside (format 85)")


def test_respects_selected_formats(tmp_path):
    p = tmp_path / "x.flac"
    p.write_bytes(fake_audio("wav", 200))
    assert verify_lossless(p, allowed=("flac",))[0] is None
