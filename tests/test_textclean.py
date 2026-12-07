import pytest

from sc2ss.textclean import build_queries, fold, parse_soundcloud_title as parse, safe_filename


@pytest.mark.parametrize("raw, uploader, meta, artist, title, version", [
    ("PREMIERE | Artist Name - Song Title (Someone Remix) [FREE DL]", "Promo Channel", None,
     "Artist Name", "Song Title (Someone Remix)", "Someone Remix"),
    ("Artist ft. Guest - Song [LABEL042]", "x", None, "Artist", "Song", ""),
    ("Song (feat. Guest)", "Artist Official", None, "Artist", "Song", ""),
    ("Song", "Some Label Records", "Real Artist", "Real Artist", "Song", ""),
    ("Label - Artist - Song", "Label", None, "Artist", "Song", ""),
    ("Artist - Song - Someone Remix", "x", None, "Artist", "Song (Someone Remix)", "Someone Remix"),
    ("Artist – Song (Extended Mix)", "x", None, "Artist", "Song (Extended Mix)", "Extended Mix"),
    ("Jay-Z - Song", "x", None, "Jay-Z", "Song", ""),
    ("Artist - Song #techno #house", "x", None, "Artist", "Song", ""),
    ("Artist - Song (2019) [OUT NOW]", "x", None, "Artist", "Song", ""),
    ("Free Download: Artist - Song (Official Audio)", "x", None, "Artist", "Song", ""),
    ("Artist -Song", "x", None, "Artist", "Song", ""),
    ("Artist - Song | Free Download", "x", None, "Artist", "Song", ""),
    ("Fred again.. - Delilah (pull me out of this) #house", "x", None,
     "Fred again..", "Delilah (pull me out of this)", ""),
])
def test_parse(raw, uploader, meta, artist, title, version):
    t = parse(raw, uploader=uploader, metadata_artist=meta)
    assert (t.artist, t.title, t.version) == (artist, title, version)


def test_featured_collected():
    assert parse("Artist ft. Guest - Song").featured == ["Guest"]
    assert parse("Artist - Song (feat. A & B)").featured == ["A", "B"]


@pytest.mark.parametrize("raw, alt, required", [
    ("Artist - Song (Someone Remix)", True, ["someone"]),
    ("Artist - Song (Extended Mix)", False, []),
    ("Artist - Song (Radio Edit)", False, []),
    ("Artist - Song (Original Mix)", False, []),
    ("Artist - Song (VIP)", True, ["vip"]),
    ("Artist - Song (Dimitri From Paris Edit)", True, ["dimitri", "from", "paris"]),
])
def test_version_kind(raw, alt, required):
    t = parse(raw)
    assert t.is_alt_version is alt
    assert t.version_required_tokens == required


def test_queries_go_from_specific_to_loose():
    t = parse("Artist Name - Song Title (Someone Remix)")
    assert build_queries(t) == [
        "artist name song title someone",
        "artist name song title",
        "song title someone",
    ]


def test_queries_drop_feat_and_stopwords():
    t = parse("Florence and the Machine - Dog Days Are Over")
    assert build_queries(t)[0] == "florence dog days are over"


@pytest.mark.parametrize("raw", [
    "Extermination Expression ‎ - Jerusalem PT:261",          # invisible LRM + colon (from a real run)
    "Artist, Name - Song (Someone's Remix) [Label 001].",
    "A$AP Rocky - L$D (feat. X) {VIP}",
    "Sigur Rós - Hoppípolla!!!",
    "DJ Name​ – “Quoted” Track / Part 2 ~ (Edit) 🔥★#techno",
    "909distortion & AXGGAA - Artery (Original Mix)",
    "Fred again.. - Delilah (pull me out of this)",
])
def test_search_queries_are_plain_words(raw):
    import re
    queries = build_queries(parse(raw, uploader="Some Uploader"))
    assert queries
    for q in queries:
        # only letters/digits separated by single spaces: no , ) . : - * " ' or other symbols
        assert re.fullmatch(r"[^\W_]+( [^\W_]+)*", q), q


@pytest.mark.parametrize("raw, artist, title, query", [
    # from your real run
    ("The Hanged Man - B.1 Psychosis", "The Hanged Man", "Psychosis", "hanged man psychosis"),
    ("Heightened Sentiments - New Flesh VA", "Heightened Sentiments", "New Flesh", "heightened sentiments new flesh"),
    # side / track positions and VA tags
    ("Artist - B2 Song", "Artist", "Song", "artist song"),
    ("Artist - A1. Song Name", "Artist", "Song Name", "artist song name"),
    ("Artist - AA1 Song", "Artist", "Song", "artist song"),
    ("B1. Artist - Song", "Artist", "Song", "artist song"),
    ("Artist - Song (B1)", "Artist", "Song", "artist song"),
    ("Artist - 03. Song", "Artist", "Song", "artist song"),
    ("01 - Artist - Song", "Artist", "Song", "artist song"),
    ("VA - Artist - Song", "Artist", "Song", "artist song"),
    ("V/A - Artist - Song [LBL001]", "Artist", "Song", "artist song"),
    ("Artist - Song (VA)", "Artist", "Song", "artist song"),
    # must NOT be touched
    ("D12 - Purple Pills", "D12", "Purple Pills", "d12 purple pills"),
    ("Artist - Like a G6", "Artist", "Like a G6", "artist like g6"),
    ("E-40 - Song", "E-40", "Song", "40 song"),
    ("Artist - B2B Session", "Artist", "B2B Session", "artist b2b session"),
    ("2 Unlimited - Get Ready", "2 Unlimited", "Get Ready", "unlimited get ready"),
    ("Artist - Ça va", "Artist", "Ça va", "artist ca"),   # 'va' only skipped in the search
])
def test_release_noise_removed(raw, artist, title, query):
    t = parse(raw, uploader="Some Label")
    assert (t.artist, t.title) == (artist, title)
    assert build_queries(t)[0] == query


def test_various_artists_metadata_falls_back_to_uploader():
    t = parse("Song Name", uploader="Real Artist", metadata_artist="Various Artists")
    assert t.artist == "Real Artist"


def test_invisible_characters_removed():
    t = parse("Extermination Expression ‎ - Jerusalem PT:261")
    assert t.artist == "Extermination Expression"
    assert t.display == "Extermination Expression - Jerusalem PT:261"
    assert safe_filename(t.display) == "Extermination Expression - Jerusalem PT_261"


def test_fold():
    assert fold("Beyoncé – Don't Stop") == "beyonce dont stop"
    assert fold("A$AP Rocky") == "asap rocky"


def test_safe_filename():
    assert safe_filename('AC/DC: "Back"?') == "AC_DC_ _Back__"
    assert safe_filename("CON") == "_CON"
