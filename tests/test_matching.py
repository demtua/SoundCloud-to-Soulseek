from aioslsk.protocol.primitives import Attribute, FileData
from aioslsk.search.model import SearchResult

from sc2ss.matching import MatchOptions, rank_candidates
from sc2ss.textclean import parse_soundcloud_title

MB = 1_048_576


def fd(path, size_mb, duration=None):
    attrs = [Attribute(1, duration)] if duration else []
    return FileData(unknown=1, filename=path, filesize=int(size_mb * MB), extension="", attributes=attrs)


def result(user, *files, free=True):
    return SearchResult(ticket=1, username=user, has_free_slots=free, shared_items=list(files))


def test_filters_and_ranks_biggest_first():
    track = parse_soundcloud_title("Artist - Song", duration=300)
    results = [
        result("u1",
               fd(r"@@music\Artist\Album\03 - Artist - Song.flac", 40, 301),          # ok
               fd(r"@@music\Artist\Album\Artist - Song (Someone Remix).flac", 45, 300),  # other version
               fd(r"@@music\Artist\Album\Artist - Song.mp3", 10, 300),               # format
               fd(r"@@music\Artist\Artist - Full Album.flac", 400, 3600),            # title
               fd(r"@@music\Artist\Artist - Song (live).flac", 41, 600)),            # duration
        result("u2",
               fd(r"music\Artist - Song.wav", 60, 300),                              # ok, biggest
               fd(r"music\Various\07 Song.flac", 90, 300),                           # no artist, duration ok
               fd(r"music\Artist - Song [24bit].flac", 500)),                        # too big for 5 min
    ]
    cands = rank_candidates(track, results, MatchOptions())
    assert [(c.username, c.basename) for c in cands] == [
        ("u2", "Artist - Song.wav"),
        ("u1", "03 - Artist - Song.flac"),
        ("u2", "07 Song.flac"),      # artist not confirmed -> ranked after confirmed matches
    ]
    assert cands[0].ext == "wav"


def test_remix_requires_remixer_name():
    track = parse_soundcloud_title("Artist - Song (Someone Remix)")
    results = [result("u",
                      fd(r"m\Artist - Song (Original Mix).flac", 50),
                      fd(r"m\Artist - Song (Someone Remix).flac", 40),
                      fd(r"m\Artist - Song (Other Guy Remix).flac", 60))]
    cands = rank_candidates(track, results, MatchOptions())
    assert [c.basename for c in cands] == ["Artist - Song (Someone Remix).flac"]


def test_radio_edit_is_not_treated_as_a_remix():
    track = parse_soundcloud_title("Artist - Song (Radio Edit)")
    results = [result("u", fd(r"m\Artist - Song (Radio Edit).flac", 20),
                      fd(r"m\Artist - Song (X Remix).flac", 30))]
    assert [c.basename for c in rank_candidates(track, results, MatchOptions())] == \
        ["Artist - Song (Radio Edit).flac"]


def test_title_must_be_in_filename_not_only_folder():
    track = parse_soundcloud_title("Artist - Song")
    results = [result("u", fd(r"m\Artist - Song (Album)\01 Other Track.flac", 40))]
    assert rank_candidates(track, results, MatchOptions()) == []


def test_same_file_prefers_free_slot():
    track = parse_soundcloud_title("Artist - Song")
    results = [result("busy", fd(r"a\Artist - Song.flac", 40), free=False),
               result("free", fd(r"b\Artist - Song.flac", 40), free=True)]
    assert [c.username for c in rank_candidates(track, results, MatchOptions())] == ["free", "busy"]


def result_q(user, path, size_mb, free, queue=0):
    return SearchResult(ticket=1, username=user, has_free_slots=free, queue_size=queue,
                        shared_items=[fd(path, size_mb)])


def test_same_quality_tier_prefers_people_who_can_send_now():
    # Real log case: four ~82 MB copies of the same 24-bit release, first ones busy
    track = parse_soundcloud_title("Artist - Song")
    results = [result_q("busy_big", r"a\Artist - Song.flac", 82.5, free=False, queue=40),
               result_q("busy", r"b\Artist - Song.flac", 82.1, free=False, queue=3),
               result_q("free", r"c\Artist - Song.flac", 82.0, free=True),
               result_q("free16", r"d\Artist - Song.flac", 41.0, free=True)]
    order = [c.username for c in rank_candidates(track, results, MatchOptions())]
    # same tier: free first, then shortest queue; the 16-bit copy stays as the lower-quality fallback
    assert order == ["free", "busy", "busy_big", "free16"]


def test_vinyl_position_not_required_in_file_name():
    # real case: 3682 results for "psychosis" were all rejected because "b" and "1" were required
    track = parse_soundcloud_title("The Hanged Man - B.1 Psychosis")
    results = [result("u", fd(r"m\The Hanged Man\B1 - Psychosis.flac", 40),
                      fd(r"m\The Hanged Man - Psychosis.wav", 60))]
    assert [c.basename for c in rank_candidates(track, results, MatchOptions())] == \
        ["The Hanged Man - Psychosis.wav", "B1 - Psychosis.flac"]


def test_wav_only():
    track = parse_soundcloud_title("Artist - Song")
    results = [result("u", fd(r"a\Artist - Song.flac", 40), fd(r"a\Artist - Song.wav", 30))]
    cands = rank_candidates(track, results, MatchOptions(formats=("wav",)))
    assert [c.ext for c in cands] == ["wav"]
