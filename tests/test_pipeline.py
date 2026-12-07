import asyncio

from aioslsk.protocol.primitives import FileData
from aioslsk.search.model import SearchResult

from sc2ss.matching import MatchOptions
from sc2ss.pipeline import Options, process_all
from sc2ss.slsk import DownloadResult
from sc2ss.textclean import parse_soundcloud_title


def res(user, path, size):
    return SearchResult(ticket=1, username=user, has_free_slots=True,
                        shared_items=[FileData(unknown=1, filename=path, filesize=size,
                                               extension="", attributes=[])])


def fake_audio(ext: str, size: int) -> bytes:
    """Minimal genuine FLAC / WAV headers padded with silence to `size` bytes."""
    import struct
    if ext == "wav":
        head = (b"RIFF" + struct.pack("<I", size - 8) + b"WAVE" + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 176400, 4, 16)
                + b"data" + struct.pack("<I", size - 44))
    else:  # FLAC: marker + last-block STREAMINFO (44.1 kHz, stereo, 16-bit, 10 s)
        info = struct.pack(">HH", 4096, 4096) + b"\0" * 6 + \
            ((44100 << 44) | (1 << 41) | (15 << 36) | 441000).to_bytes(8, "big") + b"\0" * 16
        head = b"fLaC" + bytes([0x80, 0, 0, 34]) + info
    return head + b"\0" * (size - len(head))


class FakeSession:
    def __init__(self, results_by_query, failing_users=(), bad_content=None, stuck=(), speeds=None,
                 stall_after=None):
        """failing_users: iterable of names (they time out) or {name: failure reason}.
        bad_content: {name: bytes} -> that peer sends this instead of real FLAC/WAV.
        stuck: peers that never start sending (until the download is told to stop).
        speeds: {name: bytes/s} -> transfer simulated in real time with progress reports.
        stall_after: {name: bytes} -> that peer stops sending after this many bytes."""
        self.stuck = set(stuck)
        self.speeds = speeds or {}
        self.stall_after = stall_after or {}
        self.sending, self.max_parallel = {}, {}   # per person: transfers to us now / at most
        self.results_by_query = results_by_query
        self.fail_reasons = (dict(failing_users) if isinstance(failing_users, dict)
                             else {u: "peer didn't start in time" for u in failing_users})
        self.bad_content = bad_content or {}
        self.queries, self.downloads, self.released = [], [], 0

    async def search(self, query, wait, on_rate_wait=None, **kwargs):
        self.queries.append(query)
        return self.results_by_query.setdefault(query, [])   # live list, like the real session

    async def download(self, cand, tmp, **kwargs):
        self.downloads.append((cand.username, cand.size))
        self.min_speeds = getattr(self, "min_speeds", []) + [kwargs.get("min_speed")]
        if cand.username in self.fail_reasons:
            return DownloadResult(False, self.fail_reasons[cand.username])
        if cand.username in self.speeds:
            u = cand.username
            self.sending[u] = self.sending.get(u, 0) + 1
            self.max_parallel[u] = max(self.max_parallel.get(u, 0), self.sending[u])
            try:
                rate, done = self.speeds[u], 0.0
                should_stop, progress = kwargs.get("should_stop"), kwargs.get("progress")
                while done < cand.size:
                    why = should_stop() if should_stop else None
                    if why:
                        return DownloadResult(False, why)
                    if u in self.stall_after and done >= self.stall_after[u]:
                        return DownloadResult(False, "transfer stalled")
                    await asyncio.sleep(0.02)
                    done = min(cand.size, done + rate * 0.02)
                    if progress:
                        progress(int(done), cand.size, rate)
            finally:
                self.sending[u] -= 1
        if cand.username in self.stuck:
            should_stop = kwargs.get("should_stop")
            for _ in range(500):  # up to 5 s
                why = should_stop() if should_stop else None
                if why:
                    return DownloadResult(False, why)
                await asyncio.sleep(0.01)
            return DownloadResult(False, "peer didn't start in time")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        bad = self.bad_content.get(cand.username)
        tmp.write_bytes(bad.ljust(cand.size, b"\0") if bad else fake_audio(cand.ext, cand.size))
        return DownloadResult(True, seconds=1.0, handle=object())

    async def release(self, result):
        self.released += 1


def opts(tmp_path, **kw):
    return Options(out_dir=tmp_path, match=MatchOptions(min_size_mb=0), **kw)


def test_biggest_first_then_falls_back_to_next_peer(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [
        res("small", r"x\Artist - Song.flac", 1000),
        res("huge_but_offline", r"x\Artist - Song.wav", 5000),
        res("big", r"y\Artist - Song.flac", 3000),
    ]}, failing_users={"huge_but_offline"})
    dest = tmp_path / "Playlist"

    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), dest, say=lambda m: None))

    assert session.downloads == [("huge_but_offline", 5000), ("big", 3000)]
    assert out.status == "downloaded" and out.user == "big"
    final = dest / "Artist - Song.flac"
    assert final.stat().st_size == 3000
    assert list((tmp_path / "_incomplete").iterdir()) == []   # temp file moved away
    assert session.released == 1


def test_tries_looser_query_when_first_finds_nothing(tmp_path):
    track = parse_soundcloud_title("Artist - Song (Someone Remix)")
    session = FakeSession({"artist song": [res("u", r"x\Artist - Song (Someone Remix).flac", 100)]})
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P", say=lambda m: None))
    assert session.queries == ["artist song someone", "artist song"]
    assert out.status == "downloaded"


def test_not_found_and_existing_and_dry_run(tmp_path):
    dest = tmp_path / "P"
    dest.mkdir()
    (dest / "Artist - Have.flac").write_bytes(b"1")
    tracks = [parse_soundcloud_title("Artist - Have"), parse_soundcloud_title("Artist - Missing"),
              parse_soundcloud_title("Artist - Song")]
    session = FakeSession({"artist song": [res("u", r"x\Artist - Song.flac", 100)]})
    outs = asyncio.run(process_all(session, tracks, opts(tmp_path, dry_run=True), dest, say=lambda m: None))
    assert [o.status for o in outs] == ["exists", "not_found", "would_download"]
    assert session.downloads == []


def test_min_speed_not_applied_to_last_option_and_events_emitted(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [res("a", r"a\Artist - Song.flac", 300),
                                           res("b", r"b\Artist - Song.flac", 200)]},
                          failing_users={"a"})
    events = []
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path, min_speed=500_000),
                                    tmp_path / "P", say=lambda m: None, emit=events.append))
    assert out.status == "downloaded"
    assert session.min_speeds == [500_000, 0.0]   # last remaining peer isn't held to the limit
    kinds = [e.kind for e in events]
    assert kinds[0] == "searching" and "retry" in kinds and kinds[-1] == "done"


def test_file_not_shared_searches_again_for_other_sharers(tmp_path):
    # Like the real log: the only match from the first search refuses with "File not shared."
    track = parse_soundcloud_title("Selfless Service - Broken Propaganda (Mova Remix)")
    f = r"x\05-selfless_service-broken_propaganda_(mova_remix).flac"
    session = FakeSession({
        "selfless service broken propaganda mova": [res("gi5p1nsorrow5", f, 400)],
        "selfless service broken propaganda": [res("gi5p1nsorrow5", f, 400),
                                               res("other_sharer", r"y\Selfless Service\Broken Propaganda (Mova Remix).flac", 300)],
    }, failing_users={"gi5p1nsorrow5": "File not shared."})
    events = []
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P",
                                    say=lambda m: None, emit=events.append))
    assert out.status == "downloaded" and out.user == "other_sharer"
    assert session.downloads == [("gi5p1nsorrow5", 400), ("other_sharer", 300)]  # refuser not retried
    assert any(e.kind == "searching" and "other sharers" in e.text for e in events)


def test_refusals_do_not_use_up_attempts(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [res("r1", r"a\Artist - Song.flac", 500),
                                           res("r2", r"b\Artist - Song.flac", 400),
                                           res("ok", r"c\Artist - Song.flac", 300)]},
                          failing_users={"r1": "File not shared.", "r2": "Banned"})
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path, max_attempts=1),
                                    tmp_path / "P", say=lambda m: None))
    assert out.status == "downloaded" and out.user == "ok"


def test_refusing_peer_goes_last_on_later_tracks(tmp_path):
    tracks = [parse_soundcloud_title(f"Artist - Song {n}") for n in ("One", "Two", "Three")]
    results = {f"artist song {n}": [res("refuser", rf"x\Artist - Song {n.title()}.flac", 900),
                                    res("good", rf"y\Artist - Song {n.title()}.flac", 100)]
               for n in ("one", "two", "three")}
    session = FakeSession(results, failing_users={"refuser": "File not shared."})
    outs = asyncio.run(process_all(session, tracks, opts(tmp_path, concurrency=1), tmp_path / "P",
                                   say=lambda m: None))
    assert [o.status for o in outs] == ["downloaded"] * 3
    # biggest file first on track 1; after refusing, the peer is tried last, so never again here
    assert [u for u, _ in session.downloads] == ["refuser", "good", "good", "good"]
    assert session.peer_denials == {"refuser": 1}


def test_peer_refusing_twice_is_skipped(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [res("refuser", r"x\Artist - Song.flac", 900)],
                           "song": [res("refuser", r"x\Artist - Song.flac", 900)]},
                          failing_users={"refuser": "File not shared."})
    session.peer_denials = {"refuser": 2}       # refused on two earlier tracks
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P", say=lambda m: None))
    # it IS on Soulseek, just not obtainable from anyone right now
    assert session.downloads == [] and out.status == "unavailable"
    assert "1 refused earlier" in out.detail


def test_falls_back_to_lower_quality_from_other_people(tmp_path):
    # 24-bit copies (two people, both fail) -> 16-bit FLAC from a third person is taken
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [res("busy1", r"a\Artist - Song.flac", 8200),
                                           res("busy2", r"b\Artist - Song.flac", 8100),
                                           res("smaller", r"c\Artist - Song.flac", 4000)]},
                          failing_users={"busy1": "peer didn't start in time", "busy2": "peer unreachable"})
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P", say=lambda m: None))
    assert out.status == "downloaded" and out.user == "smaller" and out.size == 4000


def test_fake_flac_is_rejected_and_next_person_tried(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    mp3_bytes = b"\xff\xfb\x90\x64" + b"\0" * 60          # an MP3 frame, renamed to .flac
    session = FakeSession({"artist song": [res("faker", r"a\Artist - Song.flac", 9000),
                                           res("honest", r"b\Artist - Song.wav", 5000)]},
                          bad_content={"faker": mp3_bytes})
    events = []
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P",
                                    say=lambda m: None, emit=events.append))
    assert out.status == "downloaded" and out.user == "honest"
    assert out.file.endswith("Artist - Song.wav")
    assert any(e.kind == "retry" and "not a real FLAC/WAV (it's mp3)" in e.text for e in events)
    assert not list((tmp_path / "P").glob("*.flac"))  # the fake was deleted, not kept


def test_flac_named_file_with_wav_inside_gets_wav_extension(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [res("u", r"a\Artist - Song.flac", 500)]},
                          bad_content={"u": fake_audio("wav", 500)})
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P", say=lambda m: None))
    assert out.status == "downloaded" and out.file.endswith(".wav")


RACE = dict(probe_window=0.3, probe_time=2)   # short speed test for the tests


def test_same_quality_sources_raced_and_fastest_kept(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [res("slow", r"a\Artist - Song.flac", 20000),
                                           res("fast", r"b\Artist - Song.flac", 20100),
                                           res("mid", r"c\Artist - Song.flac", 19900)]},
                          speeds={"slow": 4000, "fast": 40000, "mid": 12000})
    events = []
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path, **RACE), tmp_path / "P",
                                    say=lambda m: None, emit=events.append))
    assert out.status == "downloaded" and out.user == "fast"
    assert sorted(u for u, _ in session.downloads) == ["fast", "mid", "slow"]   # all three tested at once
    assert any(e.kind == "downloading" and "testing 3 sources" in e.text for e in events)
    assert any(e.kind == "downloading" and e.text.startswith("fastest of 3") and e.candidate.username == "fast"
               for e in events)


def test_lower_quality_raced_when_no_top_quality_source_starts(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [res("busy1", r"a\Artist - Song.flac", 80000),
                                           res("busy2", r"b\Artist - Song.flac", 79500),
                                           res("lq_slow", r"c\Artist - Song.flac", 40000),
                                           res("lq_fast", r"d\Artist - Song.flac", 40100)]},
                          failing_users=["busy1", "busy2"],             # 24-bit holders never start
                          speeds={"lq_slow": 8000, "lq_fast": 80000})
    events = []
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path, **RACE), tmp_path / "P",
                                    say=lambda m: None, emit=events.append))
    assert out.status == "downloaded" and out.user == "lq_fast"
    assert [u for u, _ in session.downloads][:2] == ["busy1", "busy2"]        # top quality tried first
    assert any(e.kind == "retry" and "trying lower quality" in e.text for e in events)


def test_slower_working_source_is_next_if_the_fastest_breaks(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    session = FakeSession({"artist song": [res("fast", r"a\Artist - Song.flac", 30000),
                                           res("ok", r"b\Artist - Song.flac", 30100),
                                           res("lower", r"c\Artist - Song.flac", 15000)]},
                          speeds={"fast": 30000, "ok": 15000, "lower": 50000},
                          stall_after={"fast": 20000})
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path, **RACE), tmp_path / "P",
                                    say=lambda m: None))
    # "fast" wins the test then stalls -> "ok" (same quality, was working) before the lower quality
    assert out.status == "downloaded" and out.user == "ok"


def test_late_search_results_are_used(tmp_path):
    # Like SoulseekQt: a reply that arrives after the search window is still picked up.
    track = parse_soundcloud_title("Incendie - Secular Dawn (SMFORMA Remix)")
    q = "incendie secular dawn smforma"

    class LateSession(FakeSession):
        async def download(self, cand, tmp, **kw):
            if cand.username == "DarkR3D":   # stalls; meanwhile a late reply comes in
                self.results_by_query[q].append(
                    res("late_sharer", r"m\Incendie\06 - Secular Dawn (SMforma Remix).flac", 5000))
                self.downloads.append((cand.username, cand.size))
                return DownloadResult(False, "transfer stalled")
            return await super().download(cand, tmp, **kw)

    session = LateSession({q: [res("DarkR3D", r"x\Incendie\06 - Secular Dawn (SMforma Remix).flac", 5100)]})
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P", say=lambda m: None))
    assert out.status == "downloaded" and out.user == "late_sharer"
    assert session.queries == [q]          # found without even needing the looser searches


def test_lost_connection_fails_track_with_clear_message(tmp_path):
    from sc2ss.slsk import KICKED_MSG, NotConnected

    class KickedSession(FakeSession):
        async def search(self, query, wait, **kw):
            raise NotConnected(KICKED_MSG)

    events = []
    [out] = asyncio.run(process_all(KickedSession({}), [parse_soundcloud_title("Artist - Song")],
                                    opts(tmp_path), tmp_path / "P", say=lambda m: None, emit=events.append))
    assert out.status == "failed" and "signed in somewhere else" in out.detail
    assert events[-1].kind == "failed" and "SoulseekQt" in events[-1].text


def test_quick_round_message_says_didnt_start(tmp_path):
    track = parse_soundcloud_title("Revolt - Avoid Infecting Fears")
    session = FakeSession({"revolt avoid infecting fears": [
        res("ResDog", r"m\05. Revolt - Avoid Infecting Fears.flac", 3000)]}, failing_users=["ResDog"])
    events = []
    asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P", say=lambda m: None,
                            emit=events.append))
    texts = [e.text for e in events if e.kind == "retry"]
    assert any("ResDog didn't start within" in t for t in texts)
    assert not any(" started within" in t and "didn't" not in t for t in texts)


def test_two_tracks_from_one_person_are_sent_one_after_the_other(tmp_path):
    # Real case from the log: DarkR3D had two of the tracks; asking for both at once lost one.
    tracks = [parse_soundcloud_title("Heightened Sentiments - New Flesh"),
              parse_soundcloud_title("Incendie - Secular Dawn (SMFORMA Remix)")]
    session = FakeSession({
        "heightened sentiments new flesh": [res("DarkR3D", r"d\Heightened Sentiments - New Flesh.flac", 20000)],
        "incendie secular dawn smforma": [res("DarkR3D", r"d\Incendie\06 - Secular Dawn (SMforma Remix).flac", 16000)],
    }, speeds={"DarkR3D": 40000})
    events = []
    outs = asyncio.run(process_all(session, tracks, opts(tmp_path, **RACE), tmp_path / "P",
                                   say=lambda m: None, emit=events.append))
    assert [o.status for o in outs] == ["downloaded", "downloaded"]
    assert session.max_parallel["DarkR3D"] == 1          # never two files at once from one person
    assert any(e.kind == "waiting" and "Waiting for DarkR3D to finish sending you another track" in e.text
               for e in events)


def test_free_person_with_same_quality_is_preferred_over_a_busy_one(tmp_path):
    t1, t2 = parse_soundcloud_title("Artist - One"), parse_soundcloud_title("Artist - Two")
    session = FakeSession({
        "artist one": [res("X", r"x\Artist - One.flac", 40000)],
        "artist two": [res("X", r"x\Artist - Two.flac", 30100), res("Y", r"y\Artist - Two.flac", 30000)],
    }, speeds={"X": 40000, "Y": 40000})
    outs = asyncio.run(process_all(session, [t1, t2], opts(tmp_path, **RACE), tmp_path / "P",
                                   say=lambda m: None))
    assert [o.user for o in outs] == ["X", "Y"]          # track 2 didn't queue behind X
    assert session.max_parallel["X"] == 1


def test_waits_for_busy_person_with_better_quality_then_gives_up_after_budget(tmp_path):
    t1, t2 = parse_soundcloud_title("Artist - One"), parse_soundcloud_title("Artist - Two")
    results = {"artist one": [res("X", r"x\Artist - One.flac", 400000)],
               "artist two": [res("X", r"x\Artist - Two.wav", 90000), res("Z", r"z\Artist - Two.flac", 30000)]}
    # X takes ~1 s for track 1. With enough patience track 2 gets X's bigger WAV...
    s1 = FakeSession(dict(results), speeds={"X": 400000, "Z": 50000})
    outs = asyncio.run(process_all(s1, [t1, t2], opts(tmp_path, busy_wait=10, **RACE), tmp_path / "P1",
                                   say=lambda m: None))
    assert [o.user for o in outs] == ["X", "X"] and outs[1].file.endswith(".wav")
    # ...with only 0.3 s of patience it takes the smaller FLAC from Z instead
    s2 = FakeSession(dict(results), speeds={"X": 400000, "Z": 50000})
    outs = asyncio.run(process_all(s2, [t1, t2], opts(tmp_path, busy_wait=0.3, **RACE), tmp_path / "P2",
                                   say=lambda m: None))
    assert [o.user for o in outs] == ["X", "Z"]
    assert s1.max_parallel["X"] == s2.max_parallel["X"] == 1


def _switch_scenario(tmp_path, target):
    from sc2ss.pipeline import TrackControl, process_track
    track = parse_soundcloud_title("Artist - Song")
    files = {u: rf"{u}\Artist - Song.flac" for u in ("stuck", "b", "c")}
    session = FakeSession({"artist song": [res("stuck", files["stuck"], 900), res("b", files["b"], 800),
                                           res("c", files["c"], 700)]}, stuck={"stuck"})
    control, events = TrackControl(), []

    async def run():
        async def user_clicks():
            while not control.downloading:      # wait until "stuck" is being downloaded
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert control.request_switch((target, files[target]) if target else None)
        clicker = asyncio.create_task(user_clicks())
        (tmp_path / "inc").mkdir()
        out = await process_track(session, 1, 1, track, opts(tmp_path, max_attempts=1), tmp_path / "P",
                                  tmp_path / "inc", say=lambda m: None, emit=events.append, control=control)
        await clicker
        return out
    return asyncio.run(run()), session, events


def test_change_source_to_a_chosen_person(tmp_path):
    out, session, events = _switch_scenario(tmp_path, "c")
    assert [u for u, _ in session.downloads] == ["stuck", "c"]     # jumped past "b" as chosen
    assert out.status == "downloaded" and out.user == "c"           # max_attempts=1: switch is free
    assert session.peer_denials == {}                               # no mark against "stuck"
    first_sources = next(e.sources for e in events if e.kind == "sources")
    assert [c.username for c in first_sources] == ["b", "c"]        # what the menu offers
    assert any(e.kind == "retry" and "Switched away from stuck" in e.text for e in events)


def test_change_source_next_best(tmp_path):
    out, session, _ = _switch_scenario(tmp_path, None)
    assert [u for u, _ in session.downloads] == ["stuck", "b"]
    assert out.user == "b"


def test_switch_request_ignored_when_not_downloading():
    from sc2ss.pipeline import TrackControl
    c = TrackControl()
    assert c.request_switch() is False and c.check() is None


def test_gives_up_after_max_attempts(tmp_path):
    track = parse_soundcloud_title("Artist - Song")
    users = [f"u{i}" for i in range(6)]
    session = FakeSession({"artist song": [res(u, rf"{u}\Artist - Song.flac", 100 + i)
                                           for i, u in enumerate(users)]}, failing_users=users)
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path, max_attempts=3),
                                    tmp_path / "P", say=lambda m: None))
    # 6 quick tries (two races of 3, none start), then 3 patient tries count as the 3 attempts
    assert out.status == "unavailable" and len(session.downloads) == 6 + 3
    assert out.detail.startswith("Unavailable at the moment · on Soulseek (6 sources) but nobody can "
                                 "send it right now: 6 busy")


def test_marks_on_soulseek_but_unavailable_with_reasons(tmp_path):
    track = parse_soundcloud_title("Revolt - Avoid Infecting Fears")
    f = r"m\05. Revolt - Avoid Infecting Fears.flac"
    session = FakeSession({"revolt avoid infecting fears": [res("ResDog", f, 3000), res("a", f, 3000),
                                                            res("b", f, 3000)]},
                          failing_users={"ResDog": "peer didn't start in time (queue position 12)",
                                         "a": "File not shared.", "b": "peer unreachable"})
    events = []
    [out] = asyncio.run(process_all(session, [track], opts(tmp_path), tmp_path / "P", say=lambda m: None,
                                    emit=events.append))
    assert out.status == "unavailable"
    assert events[-1].kind == "unavailable"
    prefix = "Unavailable at the moment · on Soulseek (3 sources) but nobody can send it right now: "
    assert events[-1].text.startswith(prefix)
    assert set(events[-1].text[len(prefix):].split(", ")) == {"1 busy", "1 refused", "1 unreachable"}


def _file(user, path, size=6_000_000, duration=None):
    from aioslsk.protocol.primitives import Attribute
    return SearchResult(ticket=1, username=user, shared_items=[FileData(
        unknown=1, filename=path, filesize=size, extension="",
        attributes=[Attribute(1, duration)] if duration else [])])


def _final(tmp_path, session, track="Artist - Song", duration=None):
    events = []
    t = parse_soundcloud_title(track, duration=duration)
    [out] = asyncio.run(process_all(session, [t], opts(tmp_path), tmp_path / "P",
                                    say=lambda m: None, emit=events.append))
    return out, events[-1]


def test_only_mp3_on_soulseek_is_unavailable_not_missing(tmp_path):
    out, last = _final(tmp_path, FakeSession({"artist song": [
        _file("u1", r"x\Artist - Song.mp3"), _file("u2", r"y\Artist - Song.mp3"), _file("u3", r"z\Artist - Song.m4a")]}))
    assert out.status == "unavailable"
    assert last.text == "Unavailable at the moment · on Soulseek only as MP3, M4A right now, not FLAC/WAV · 3 files"


def test_flac_with_other_length_is_unavailable_not_missing(tmp_path):
    out, last = _final(tmp_path, FakeSession({"artist song": [
        _file("u1", r"x\Artist - Song.flac", 40_000_000, duration=420)]}), duration=300)
    assert out.status == "unavailable"
    assert "FLAC/WAV on Soulseek, but a different length than the SoundCloud version" in last.text


def test_definitely_not_on_soulseek(tmp_path):
    # searches work (they return other files) but nothing is this track, in any format
    out, last = _final(tmp_path, FakeSession({"artist song": [_file("u1", r"x\Other Band - Other Song.flac")],
                                              "song": [_file("u2", r"y\Someone - Different.mp3")]}))
    assert out.status == "not_found" and last.text == "Not on Soulseek · nobody shares this track"


def test_empty_searches_while_soulseek_seems_down_are_not_called_missing(tmp_path):
    import time as _time

    class Session(FakeSession):
        connected = True
        last_results_at = None              # no search has returned anything yet this session

    out, last = _final(tmp_path, Session({}))
    assert out.status == "unavailable" and "searches weren't returning anything" in last.text

    healthy = Session({})
    healthy.last_results_at = _time.monotonic()   # other searches just worked fine
    out2, last2 = _final(tmp_path, healthy)
    assert out2.status == "not_found" and last2.text == "Not on Soulseek · nobody shares this track"
