"""Spotify: title parsing, links, paging, token refresh, rate limits, and the browser login
(run against a fake Spotify; the little login web server on 127.0.0.1 is real)."""
import base64
import hashlib
import json
import socket
import threading
import time
import urllib.parse
import urllib.request

import pytest

from sc2ss import spotify as sp
from sc2ss.matching import MatchOptions, evaluate
from sc2ss.textclean import build_queries


# ------------------------------------------------------------------------------- titles
@pytest.mark.parametrize("name, artists, base, version, title", [
    ("Glue - Someone Remix", ["Bicep"], "Glue", "Someone Remix", "Glue (Someone Remix)"),
    ("Come Closer - Marcel Dettmann Remix", ["Boy Harsher", "Marcel Dettmann"], "Come Closer",
     "Marcel Dettmann Remix", "Come Closer (Marcel Dettmann Remix)"),
    ("Heroes - 2017 Remaster", ["David Bowie"], "Heroes", "", "Heroes"),
    ("Blue Monday - Remastered 2015", ["New Order"], "Blue Monday", "", "Blue Monday"),
    ("Get Lucky (feat. Pharrell Williams) - Radio Edit", ["Daft Punk", "Pharrell Williams"],
     "Get Lucky", "Radio Edit", "Get Lucky (Radio Edit)"),
    ("Delilah (pull me out of this)", ["Fred again.."], "Delilah", "", "Delilah (pull me out of this)"),
    ("Strings of Life - Live at Dekmantel", ["Derrick May"], "Strings of Life", "Live at Dekmantel",
     "Strings of Life (Live at Dekmantel)"),
    ("Ohne Hände (Maschinendub)", ["Ancient Methods", "Black Egg"], "Ohne Hände", "", "Ohne Hände (Maschinendub)"),
    ("Sing Like A Bird", ["Marco Shuttle"], "Sing Like A Bird", "", "Sing Like A Bird"),
])
def test_spotify_titles(name, artists, base, version, title):
    t = sp.parse_track_name(name, artists, 395110)
    assert (t.base_title, t.version, t.title) == (base, version, title)
    assert t.artist == ", ".join(artists)
    assert t.duration == pytest.approx(395.11)


def test_featured_artist_from_title():
    t = sp.parse_track_name("Get Lucky (feat. Pharrell Williams)", ["Daft Punk"])
    assert t.featured == ["Pharrell Williams"] and t.duration is None


def test_spotify_track_searches_and_matches_like_soundcloud_ones():
    t = sp.parse_track_name("Mute - Remco Beekwilder Machine Funk Remix", ["Under Black Helmet"], 395110)
    assert build_queries(t)[0] == "under black helmet mute remco beekwilder machine funk"
    assert t.artists == ["Under Black Helmet"]
    good = r"Music\Under Black Helmet\02 - Mute (Remco Beekwilder Machine Funk remix).flac"
    other_mix = r"Music\Under Black Helmet\01 - Mute (Original Mix).flac"
    ok, artist_ok, _ = evaluate(t, good, 45_000_000, {1: 395}, MatchOptions())
    assert ok and artist_ok
    assert not evaluate(t, other_mix, 45_000_000, {1: 395}, MatchOptions())[0]
    assert not evaluate(t, good, 45_000_000, {1: 30}, MatchOptions())[0]     # e.g. a 30 s clip


@pytest.mark.parametrize("link, expected", [
    ("https://open.spotify.com/collection/tracks", ("liked", "")),
    ("https://open.spotify.com/intl-de/collection/tracks", ("liked", "")),
    ("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc123", ("playlist", "37i9dQZF1DXcBWIGoYBM5M")),
    ("https://open.spotify.com/intl-fr/playlist/5ABHKGoOzxkaa28ttQV9sE", ("playlist", "5ABHKGoOzxkaa28ttQV9sE")),
    ("spotify:playlist:5ABHKGoOzxkaa28ttQV9sE", ("playlist", "5ABHKGoOzxkaa28ttQV9sE")),
    ("https://open.spotify.com/artist/0OdUWJ0sBjDrqHygGUXeCF", None),
    ("https://soundcloud.com/someone/sets/x", None),
])
def test_links(link, expected):
    assert sp.parse_link(link) == expected


def test_track_from_api_skips_episodes_and_removed_tracks():
    assert sp.track_from_api({"type": "episode", "name": "Podcast"}) is None
    assert sp.track_from_api({}) is None
    t = sp.track_from_api({"type": "track", "name": "Faith", "artists": [{"name": "Traumprinz"}],
                           "duration_ms": 300000, "external_urls": {"spotify": "https://open.spotify.com/track/x"},
                           "album": {"images": [{"url": "big", "width": 640}, {"url": "mid", "width": 300},
                                                {"url": "small", "width": 64}]}})
    assert (t.display, t.artwork_url, t.url) == ("Traumprinz - Faith", "small", "https://open.spotify.com/track/x")


# ------------------------------------------------------------------------------- fake Spotify
def _track(i):
    return {"type": "track", "name": f"Song {i}", "artists": [{"name": f"Artist {i}"}], "duration_ms": 200000 + i}


class FakeSpotify:
    """Answers like the Web API. `routes` maps a path to a list of (status, json, headers) replies."""

    def __init__(self):
        self.calls = []
        self.routes = {}
        self.token_replies = []

    def __call__(self, method, url, *, data=None, headers=None, timeout=20):
        self.calls.append((method, url, data, headers))
        if url == sp.TOKEN_URL:
            status, body = self.token_replies.pop(0)
            return status, {}, json.dumps(body).encode()
        path = url[len(sp.API):] if url.startswith(sp.API) else url
        replies = self.routes[path]
        status, body, hdrs = replies.pop(0) if len(replies) > 1 else replies[0]
        return status, hdrs, json.dumps(body).encode()


def _client(tmp_path, fake, token=None, sleep=None):
    f = tmp_path / "spotify_token.json"
    if token is not False:
        f.write_text(json.dumps(token or {"client_id": "c" * 32, "access_token": "A1", "refresh_token": "R1",
                                          "expires_at": time.time() + 3000}))
    return sp.SpotifyClient("c" * 32, f, http=fake, open_browser=lambda u: None,
                            sleep=sleep or (lambda s: None))


def test_liked_songs_paging(tmp_path):
    fake = FakeSpotify()
    fake.routes["/me/tracks?limit=50"] = [(200, {"total": 3, "items": [{"track": _track(1)}, {"track": _track(2)}],
                                             "next": sp.API + "/me/tracks?offset=2&limit=50"}, {})]
    fake.routes["/me/tracks?offset=2&limit=50"] = [(200, {"total": 3, "items": [{"track": None}, {"track": _track(3)}],
                                                       "next": None}, {})]
    totals, got = [], []
    n = _client(tmp_path, fake).liked_tracks(totals.append, lambda i, total, t: got.append((i, total, t.display)))
    assert n == 3 and totals == [3]
    assert got == [(1, 3, "Artist 1 - Song 1"), (2, 3, "Artist 2 - Song 2"), (3, 3, "Artist 3 - Song 3")]
    assert fake.calls[0][3]["Authorization"] == "Bearer A1"


def test_playlist_items_use_new_item_field(tmp_path):
    fake = FakeSpotify()
    fake.routes["/playlists/PL1/items?limit=50"] = [(200, {"total": 2, "next": None, "items": [
        {"item": _track(1)}, {"item": {"type": "episode", "name": "Talk"}}]}, {})]
    got = []
    _client(tmp_path, fake).playlist_tracks("PL1", lambda n: None, lambda i, n, t: got.append(t.display))
    assert got == ["Artist 1 - Song 1"]


def test_playlist_you_dont_own_explains_why(tmp_path):
    fake = FakeSpotify()
    fake.routes["/playlists/PL2/items?limit=50"] = [(403, {"error": {"status": 403, "message": "Forbidden"}}, {})]
    with pytest.raises(sp.NotYours, match="playlists you made"):
        _client(tmp_path, fake).playlist_tracks("PL2", lambda n: None, lambda *a: None)


def test_rate_limit_waits_and_retries(tmp_path):
    fake = FakeSpotify()
    fake.routes["/me/tracks?limit=1"] = [(429, {}, {"Retry-After": "7"}), (200, {"total": 42}, {})]
    slept = []
    assert _client(tmp_path, fake, sleep=slept.append).liked_count() == 42
    assert slept == [7.0]


def test_expired_access_token_is_refreshed_and_saved(tmp_path):
    fake = FakeSpotify()
    fake.token_replies = [(200, {"access_token": "A2", "expires_in": 3600, "refresh_token": "R2"})]
    fake.routes["/me/tracks?limit=1"] = [(200, {"total": 5}, {})]
    c = _client(tmp_path, fake, token={"client_id": "c" * 32, "access_token": "A1", "refresh_token": "R1",
                                       "expires_at": time.time() - 10})
    assert c.liked_count() == 5
    method, url, data, _ = fake.calls[0]
    assert (method, url, data) == ("POST", sp.TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": "R1",
                                                          "client_id": "c" * 32})
    saved = json.loads(c.token_file.read_text())
    assert saved["access_token"] == "A2" and saved["refresh_token"] == "R2"
    assert fake.calls[1][3]["Authorization"] == "Bearer A2"


def test_401_refreshes_once(tmp_path):
    fake = FakeSpotify()
    fake.token_replies = [(200, {"access_token": "A2", "expires_in": 3600})]
    fake.routes["/me/tracks?limit=1"] = [(401, {"error": {"message": "expired"}}, {}), (200, {"total": 1}, {})]
    c = _client(tmp_path, fake)
    assert c.liked_count() == 1
    assert json.loads(c.token_file.read_text())["refresh_token"] == "R1"   # kept when none is returned


def test_revoked_login_asks_to_log_in_again(tmp_path):
    fake = FakeSpotify()
    fake.token_replies = [(400, {"error": "invalid_grant", "error_description": "Refresh token revoked"})]
    c = _client(tmp_path, fake, token={"client_id": "c" * 32, "access_token": "A1", "refresh_token": "R1",
                                       "expires_at": 0})
    with pytest.raises(sp.NeedLogin):
        c.liked_count()
    assert not c.logged_in and not c.token_file.exists()


def test_login_for_another_client_id_is_ignored(tmp_path):
    f = tmp_path / "spotify_token.json"
    f.write_text(json.dumps({"client_id": "d" * 32, "refresh_token": "R"}))
    assert not sp.SpotifyClient("c" * 32, f).logged_in


def test_playlists_mark_which_ones_spotify_shares(tmp_path):
    fake = FakeSpotify()
    fake.routes["/me"] = [(200, {"id": "me1", "display_name": "Me"}, {})]
    fake.routes["/me/playlists?limit=50"] = [(200, {"next": None, "items": [
        {"id": "a", "name": "Mine", "owner": {"id": "me1"}, "items": {"total": 12}, "images": []},
        {"id": "b", "name": "Shared", "owner": {"id": "friend"}, "collaborative": True, "tracks": {"total": 3}},
        {"id": "c", "name": "Editorial", "owner": {"id": "spotify", "display_name": "Spotify"},
         "items": {"total": 50}, "images": [{"url": "big"}, {"url": "small"}]},
    ]}, {})]
    pls = _client(tmp_path, fake).playlists()
    assert [(p.id, p.mine, p.total) for p in pls] == [("a", True, 12), ("b", True, 3), ("c", False, 50)]
    assert pls[2].owner == "Spotify" and pls[2].image == "small"


# ------------------------------------------------------------------------------- browser login
def _port_free():
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", sp.REDIRECT_PORT))
            return True
        except OSError:
            return False


needs_port = pytest.mark.skipif(not _port_free(), reason="login port in use")


def _browser(answer):
    """A fake browser: checks the authorize URL, then lets Spotify 'redirect' back to SC2SS."""
    seen = {}

    def open_browser(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        seen.update(q)
        target = q["redirect_uri"] + "?" + urllib.parse.urlencode({**answer, "state": q["state"]})

        def go():
            with urllib.request.urlopen(target, timeout=5) as r:
                seen["page"] = r.read().decode()
        threading.Thread(target=go, daemon=True).start()
    return open_browser, seen


@needs_port
def test_browser_login_saves_tokens(tmp_path):
    fake = FakeSpotify()
    fake.token_replies = [(200, {"access_token": "A1", "expires_in": 3600, "refresh_token": "R1",
                                 "scope": sp.SCOPES})]
    open_browser, seen = _browser({"code": "the-code"})
    c = sp.SpotifyClient("c" * 32, tmp_path / "tok.json", http=fake, open_browser=open_browser)
    c.login(timeout=10)
    assert c.logged_in and json.loads((tmp_path / "tok.json").read_text())["refresh_token"] == "R1"
    assert seen["redirect_uri"] == "http://127.0.0.1:43019/callback" and seen["code_challenge_method"] == "S256"
    assert set(seen["scope"].split()) == {"user-library-read", "playlist-read-private", "playlist-read-collaborative"}
    _, _, data, _ = fake.calls[0]
    assert data["code"] == "the-code" and "client_secret" not in data
    challenge = base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).decode().rstrip("=")
    assert challenge == seen["code_challenge"]
    time.sleep(0.2)
    assert "connected to Spotify" in seen.get("page", "")


@needs_port
def test_browser_login_denied(tmp_path):
    open_browser, _ = _browser({"error": "access_denied"})
    c = sp.SpotifyClient("c" * 32, tmp_path / "tok.json", http=FakeSpotify(), open_browser=open_browser)
    with pytest.raises(sp.SpotifyError, match="didn't allow"):
        c.login(timeout=10)
    assert not c.logged_in


@needs_port
def test_login_port_busy_is_explained(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", sp.REDIRECT_PORT))
        s.listen(1)
        c = sp.SpotifyClient("c" * 32, tmp_path / "tok.json", http=FakeSpotify(), open_browser=lambda u: None)
        with pytest.raises(sp.SpotifyError, match="43019 is in use"):
            c.login(timeout=3)
