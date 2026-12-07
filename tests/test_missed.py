"""The Not downloaded list: kept across sessions, updated as downloads end."""
import json
import time

from sc2ss.missed import MissedTracks, as_text, record_outcomes, when_text
from sc2ss.pipeline import TrackOutcome
from sc2ss.textclean import parse_plain_line, parse_soundcloud_title


def t(text, **kw):
    track = parse_soundcloud_title(text)
    for k, v in kw.items():
        setattr(track, k, v)
    return track


def test_misses_are_kept_and_survive_a_restart(tmp_path):
    path = tmp_path / "missed_tracks.json"
    store = MissedTracks(path)
    assert store.record(t("Artist - Gone", url="https://soundcloud.com/a/gone", duration=201.0),
                        "not_found", "Not on Soulseek · nobody shares this track", "My Set")
    assert store.record(t("Other - Busy"), "unavailable", "Unavailable at the moment · 3 busy", "My Set")

    again = MissedTracks(path)            # next session
    entries = again.all()
    assert {e.track.display for e in entries} == {"Artist - Gone", "Other - Busy"}
    gone = next(e for e in entries if e.track.title == "Gone")
    assert gone.status == "not_found" and gone.category == "missing"
    assert gone.playlist == "My Set" and gone.tries == 1
    assert gone.track.url == "https://soundcloud.com/a/gone" and gone.track.duration == 201.0
    assert gone.short_reason == "nobody shares this track"
    busy = next(e for e in entries if e.track.title == "Busy")
    assert busy.category == "unavailable" and busy.short_reason == "3 busy"


def test_a_second_miss_bumps_the_entry(tmp_path):
    store = MissedTracks(tmp_path / "m.json")
    store.record(t("Artist - Song"), "unavailable", "busy", "Set A")
    store.record(t("ARTIST - song"), "not_found", "nobody", "")     # same track, other spelling
    [e] = store.all()
    assert e.tries == 2 and e.status == "not_found" and e.reason == "nobody"
    assert e.playlist == "Set A"                                    # kept when the new one has none


def test_downloading_it_later_takes_it_off(tmp_path):
    store = MissedTracks(tmp_path / "m.json")
    store.record(t("Artist - Song"), "failed", "error")
    store.record(t("Artist - Other"), "failed", "error")
    assert store.resolve(t("Artist - Song"))
    assert [e.track.title for e in store.all()] == ["Other"]
    assert not store.resolve(t("Artist - Never missed"))           # nothing to change


def test_cancelled_and_done_are_not_misses(tmp_path):
    store = MissedTracks(tmp_path / "m.json")
    assert not store.record(t("Artist - Song"), "cancelled")
    assert not store.record(t("Artist - Song"), "downloaded")
    assert store.all() == [] and not (tmp_path / "m.json").exists()


def test_remove_and_clear(tmp_path):
    store = MissedTracks(tmp_path / "m.json")
    for name in ("A - 1", "B - 2", "C - 3"):
        store.record(t(name), "not_found")
    keys = [e.key for e in store.all() if e.track.artist in ("A", "B")]
    assert store.remove(keys) == 2
    assert len(store) == 1
    assert store.clear() == 1 and len(store) == 0


def test_two_writers_dont_lose_each_others_entries(tmp_path):
    # the app and a command-line run share the file
    path = tmp_path / "m.json"
    app, cli = MissedTracks(path), MissedTracks(path)
    assert len(app) == 0
    cli.record(t("Cli - Track"), "not_found")
    app.record(t("App - Track"), "unavailable")
    assert {e.track.artist for e in MissedTracks(path).all()} == {"Cli", "App"}
    assert {e.track.artist for e in app.all()} == {"Cli", "App"}


def test_newest_first(tmp_path, monkeypatch):
    store = MissedTracks(tmp_path / "m.json")
    stamps = iter(["2026-12-01T10:00:00", "2026-12-05T10:00:00", "2026-12-03T10:00:00"])
    monkeypatch.setattr("sc2ss.missed.now_text", lambda: next(stamps))
    for name in ("A - old", "B - newest", "C - middle"):
        store.record(t(name), "not_found")
    assert [e.track.artist for e in store.all()] == ["B", "C", "A"]


def test_broken_or_odd_file_doesnt_crash(tmp_path):
    path = tmp_path / "m.json"
    path.write_text("{not json", encoding="utf-8")
    assert MissedTracks(path).all() == []
    path.write_text(json.dumps({"tracks": [{"track": {}}, "junk", {"track": {"artist": "A", "title": "B",
                                                                          "unknown_field": 1},
                                                                "status": "weird", "tries": "x"}]}),
                    encoding="utf-8")
    [e] = MissedTracks(path).all()          # unknown fields / values are tolerated
    assert e.track.display == "A - B" and e.status == "failed" and e.tries == 1
    MissedTracks(path).record(t("Fresh - One"), "not_found")       # a bad file gets rewritten fine
    assert any(e.track.display == "Fresh - One" for e in MissedTracks(path).all())


def test_command_line_run_updates_the_list(tmp_path):
    store = MissedTracks(tmp_path / "m.json")
    store.record(t("Got - Now"), "unavailable", "busy")
    outcomes = [
        TrackOutcome(1, t("Got - Now"), "downloaded", file="x.flac"),
        TrackOutcome(2, t("Not - There"), "not_found",
                     detail="Not on Soulseek · nobody shares this track · searched: not there"),
        TrackOutcome(3, t("Busy - One"), "unavailable",
                     detail="Unavailable at the moment · 2 busy | u1: queued; u2: queued"),
        TrackOutcome(4, t("Had - It"), "exists"),
    ]
    assert record_outcomes(outcomes, "CLI Set", store)
    by = {e.track.artist: e for e in store.all()}
    assert set(by) == {"Not", "Busy"}
    assert by["Not"].reason == "Not on Soulseek · nobody shares this track"
    assert by["Busy"].reason == "Unavailable at the moment · 2 busy"
    assert by["Busy"].playlist == "CLI Set"


def test_exported_text_loads_back_as_a_track_list(tmp_path):
    store = MissedTracks(tmp_path / "m.json")
    store.record(t("Artist - Song (X Remix)"), "not_found")
    store.record(t("Other & Friend - Tune"), "unavailable")
    text = as_text(store.all())
    assert text.startswith("# ")
    back = [p for p in (parse_plain_line(line) for line in text.splitlines()) if p]
    assert sorted(b.display for b in back) == sorted(e.track.display for e in store.all())


def test_when_text():
    now = time.mktime((2026, 12, 7, 15, 0, 0, 0, 0, -1))
    assert when_text("2026-12-07T14:03:00", now) == "today 14:03"
    assert when_text("2026-12-06T09:12:00", now) == "yesterday 09:12"
    assert when_text("2026-12-03T09:12:00", now) == "3 Dec"
    assert when_text("2025-11-03T09:12:00", now) == "3 Nov 2025"
    assert when_text("", now) == "" and when_text("garbage", now) == ""
