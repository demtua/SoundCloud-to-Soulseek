"""Read your own Spotify Liked Songs and playlists (Spotify Web API, login with PKCE).

Spotify rules since February 2026: an app in Development Mode needs its owner to have Premium,
and it can only read the track list of playlists the logged-in user owns or collaborates on
(plus Liked Songs). Setup: create an app at developer.spotify.com/dashboard with the redirect
URI below, then paste its Client ID into SC2SS. No client secret is used or stored."""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .textclean import (_FEAT_INLINE, _VERSION_HINT, Track, _clean_brackets, split_artists,
                        strip_invisible)

REDIRECT_PORT = 43019
REDIRECT_URI = f"http://127.0.0.1:{REDIRECT_PORT}/callback"
SCOPES = "user-library-read playlist-read-private playlist-read-collaborative"
AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
DASHBOARD_URL = "https://developer.spotify.com/dashboard"
LIKED_URL = "https://open.spotify.com/collection/tracks"
PAGE = 50   # Spotify's maximum page size for these endpoints


class SpotifyError(Exception):
    pass


class NeedLogin(SpotifyError):
    """No saved login, or Spotify no longer accepts it (expired after ~6 months, or revoked)."""


class NotYours(SpotifyError):
    """Spotify only shares the track list of playlists you own or collaborate on."""


# ------------------------------------------------------------------------------- links / titles
_PLAYLIST_LINK = re.compile(r"(?:open\.spotify\.com/(?:intl-[\w-]+/)?(?:user/[^/]+/)?playlist/|"
                            r"spotify:(?:user:[^:]+:)?playlist:)([A-Za-z0-9]{10,})")
_LIKED_LINK = re.compile(r"open\.spotify\.com/(?:intl-[\w-]+/)?collection/tracks|"
                         r"spotify:(?:user:[^:]+:)?collection(?::tracks)?$")


def parse_link(text: str) -> tuple[str, str] | None:
    """('liked', '') or ('playlist', id) for a Spotify link, else None."""
    text = (text or "").strip()
    if _LIKED_LINK.search(text):
        return ("liked", "")
    m = _PLAYLIST_LINK.search(text)
    return ("playlist", m.group(1)) if m else None


def is_spotify_link(text: str) -> bool:
    return "spotify.com" in (text or "") or (text or "").strip().startswith("spotify:")


def playlist_link(playlist_id: str) -> str:
    return f"https://open.spotify.com/playlist/{playlist_id}"


def parse_track_name(name: str, artists: list[str], duration_ms: int | None = None, url: str = "",
                     artwork_url: str = "") -> Track:
    """Spotify gives clean artists; titles look like 'Glue - Someone Remix', 'Song (feat. X)',
    'Song - 2011 Remaster'. Turn that into the same Track shape the SoundCloud parser makes."""
    name = strip_invisible(name)
    artists = [strip_invisible(a) for a in artists if a and a.strip()] or ["Unknown Artist"]
    title, versions, featured, subtitles = _clean_brackets(name)
    # " - Someone Remix" / " - Radio Edit" / " - 2011 Remaster" / " - Live at X": version info
    parts = re.split(r"\s+[-–—]\s+", title)
    base = parts[0]
    for extra in parts[1:]:
        if _VERSION_HINT.search(extra) or re.search(r"\b(19|20)\d\d\b", extra):
            versions.append(extra)
        elif extra:
            subtitles.append(extra)
    fm = _FEAT_INLINE.search(base)
    if fm:
        featured.extend(split_artists(re.sub(r"^\s*(?:feat\.?|ft\.?|featuring)\s+", "", fm.group(0),
                                             flags=re.I)))
        base = base[: fm.start()]
    base = base.strip(" -–|:\"'") or name.strip()
    # a remix/edit tag wins over remaster/year notes, which never need to be in a file name
    keep = [v for v in versions if re.search(r"remix|rmx|mix|edit|dub|bootleg|rework|vip|live|"
                                             r"instrumental|acapella|version|extended|radio", v, re.I)
            and not re.fullmatch(r"(?i)\s*(\d{4}\s+)?remaster(ed)?(\s+\d{4})?(\s+version)?\s*", v)]
    version = keep[0] if keep else ""
    full = base + "".join(f" ({s})" for s in subtitles) + (f" ({version})" if version else "")
    return Track(artist=", ".join(artists), title=full, base_title=base, version=version,
                 featured=featured,
                 duration=(duration_ms / 1000) if duration_ms else None,
                 source_title=f"{', '.join(artists)} - {name}", url=url, artwork_url=artwork_url)


def _artwork(album: dict | None) -> str:
    images = [i for i in (album or {}).get("images") or [] if i.get("url")]
    if not images:
        return ""
    sized = sorted((i for i in images if i.get("width")), key=lambda i: i["width"])
    for img in sized:
        if img["width"] >= 64:
            return img["url"]
    return (sized or images)[-1]["url"]


def track_from_api(obj: dict) -> Track | None:
    if not obj or obj.get("type", "track") != "track" or not obj.get("name"):
        return None   # removed track, or a podcast episode
    return parse_track_name(obj["name"], [a.get("name", "") for a in obj.get("artists") or []],
                            obj.get("duration_ms"), (obj.get("external_urls") or {}).get("spotify", ""),
                            _artwork(obj.get("album")))


# ------------------------------------------------------------------------------- HTTP
Http = Callable[..., "tuple[int, dict, bytes]"]


def urllib_http(method: str, url: str, *, data: dict | None = None, headers: dict | None = None,
                timeout: float = 20) -> tuple[int, dict, bytes]:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    hdrs = {"User-Agent": "SC2SS", **(headers or {})}
    if body is not None:
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read() or b""
    except (urllib.error.URLError, OSError) as e:
        raise SpotifyError(f"Can't reach Spotify ({getattr(e, 'reason', e)}). Check your internet.")


def _json(body: bytes) -> dict:
    try:
        return json.loads(body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}


def _error_text(body: bytes) -> str:
    j = _json(body)
    err = j.get("error")
    if isinstance(err, dict):
        return str(err.get("message") or err)
    return str(j.get("error_description") or err or body[:200].decode("utf-8", "replace"))


# ------------------------------------------------------------------------------- login (PKCE)
def make_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


_DONE_PAGE = """<!doctype html><meta charset="utf-8"><title>SC2SS</title>
<body style="font-family:system-ui,sans-serif;background:#0e0f0e;color:#ecf0ec;display:flex;
align-items:center;justify-content:center;height:90vh;margin:0"><div style="text-align:center">
<h2 style="color:#31a62e">{title}</h2><p>{text}</p></div></body>"""


def _wait_for_code(state: str, timeout: float, should_stop: Callable[[], bool] | None) -> str:
    """Run a one-shot web server on 127.0.0.1 that receives Spotify's redirect."""
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            if u.path != "/callback" or q.get("state", [""])[0] != state:
                self.send_response(404)
                self.end_headers()
                return
            if "code" in q:
                result["code"] = q["code"][0]
                page = _DONE_PAGE.format(title="SC2SS is connected to Spotify",
                                         text="You can close this tab and go back to SC2SS.")
            else:
                result["error"] = q.get("error", ["unknown error"])[0]
                page = _DONE_PAGE.format(title="Spotify login cancelled",
                                         text=f"Spotify said: {result['error']}. You can close this tab.")
            data = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    try:
        server = http.server.HTTPServer(("127.0.0.1", REDIRECT_PORT), Handler)
    except OSError as e:
        raise SpotifyError(f"Port {REDIRECT_PORT} is in use, so the Spotify login can't finish "
                           f"({e.strerror or e}). Close the other program using it and try again.")
    server.timeout = 0.5
    deadline = time.monotonic() + timeout
    try:
        while not result and time.monotonic() < deadline:
            if should_stop and should_stop():
                raise SpotifyError("Spotify login cancelled.")
            server.handle_request()
    finally:
        server.server_close()
    if "error" in result:
        if result["error"] == "access_denied":
            raise SpotifyError("You didn't allow SC2SS on the Spotify page.")
        raise SpotifyError(f"Spotify login failed: {result['error']}")
    if "code" not in result:
        raise SpotifyError("The Spotify login timed out. Click Spotify again to retry.")
    return result["code"]


# ------------------------------------------------------------------------------- client
@dataclass
class Playlist:
    id: str
    name: str
    total: int
    owner: str
    mine: bool          # owned or collaborative: Spotify shares its track list
    image: str = ""


class SpotifyClient:
    def __init__(self, client_id: str, token_file: Path, *, http: Http = urllib_http,
                 open_browser: Callable[[str], object] = webbrowser.open, sleep=time.sleep):
        self.client_id = (client_id or "").strip()
        self.token_file = Path(token_file)
        self.http, self.open_browser, self.sleep = http, open_browser, sleep
        self._tok: dict = self._load()
        self._me: dict | None = None
        self._lock = threading.Lock()

    # ---- saved login
    def _load(self) -> dict:
        try:
            tok = json.loads(self.token_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return tok if tok.get("client_id") == self.client_id and tok.get("refresh_token") else {}

    def _save(self, data: dict) -> None:
        tok = {"client_id": self.client_id,
               "access_token": data["access_token"],
               "expires_at": time.time() + int(data.get("expires_in", 3600)) - 60,
               "refresh_token": data.get("refresh_token") or self._tok.get("refresh_token", ""),
               "scope": data.get("scope", self._tok.get("scope", ""))}
        self._tok = tok
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.token_file.with_name(self.token_file.name + ".tmp")
        tmp.write_text(json.dumps(tok), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.token_file)

    @property
    def logged_in(self) -> bool:
        return bool(self._tok.get("refresh_token"))

    def logout(self) -> None:
        self._tok, self._me = {}, None
        try:
            self.token_file.unlink()
        except OSError:
            pass

    # ---- login
    def login(self, timeout: float = 180, should_stop: Callable[[], bool] | None = None) -> None:
        if not self.client_id:
            raise SpotifyError("No Spotify Client ID yet: add it in Settings.")
        verifier, challenge = make_pkce()
        state = secrets.token_urlsafe(16)
        url = AUTH_URL + "?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": self.client_id, "redirect_uri": REDIRECT_URI,
            "code_challenge_method": "S256", "code_challenge": challenge, "scope": SCOPES,
            "state": state})
        waiter: dict = {}

        def wait():
            try:
                waiter["code"] = _wait_for_code(state, timeout, should_stop)
            except Exception as e:
                waiter["error"] = e
        t = threading.Thread(target=wait, daemon=True, name="spotify-login")
        t.start()
        time.sleep(0.2)            # let the little server start before the browser comes back
        if "error" in waiter:
            raise waiter["error"]
        self.open_browser(url)
        t.join(timeout + 5)
        if "error" in waiter:
            raise waiter["error"]
        if "code" not in waiter:
            raise SpotifyError("The Spotify login timed out. Click Spotify again to retry.")
        status, _, body = self.http("POST", TOKEN_URL, data={
            "grant_type": "authorization_code", "code": waiter["code"], "redirect_uri": REDIRECT_URI,
            "client_id": self.client_id, "code_verifier": verifier})
        if status != 200:
            raise SpotifyError(f"Spotify login failed: {_error_text(body)}")
        self._save(_json(body))

    def _access_token(self) -> str:
        with self._lock:
            if not self.logged_in:
                raise NeedLogin("Log in to Spotify first.")
            if self._tok.get("access_token") and time.time() < self._tok.get("expires_at", 0):
                return self._tok["access_token"]
            status, _, body = self.http("POST", TOKEN_URL, data={
                "grant_type": "refresh_token", "refresh_token": self._tok["refresh_token"],
                "client_id": self.client_id})
            if status == 200:
                self._save(_json(body))
                return self._tok["access_token"]
            if status in (400, 401):      # invalid_grant: expired (6 months) or revoked
                self.logout()
                raise NeedLogin("Spotify asked to log in again.")
            raise SpotifyError(f"Spotify error {status}: {_error_text(body)}")

    # ---- API
    def get(self, path: str, params: dict | None = None) -> dict:
        url = path if path.startswith("http") else API + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        refreshed = False
        for _ in range(6):
            token = self._access_token()
            status, headers, body = self.http("GET", url, headers={"Authorization": f"Bearer {token}"})
            if status == 200:
                return _json(body)
            if status == 401 and not refreshed:        # token expired early: refresh once
                self._tok["expires_at"] = 0
                refreshed = True
                continue
            if status == 429 or status >= 500:
                wait = headers.get("Retry-After") or headers.get("retry-after") or "2"
                self.sleep(min(60.0, max(1.0, float(wait) if str(wait).isdigit() else 2.0)))
                continue
            if status == 403:
                raise NotYours(_error_text(body))
            if status == 404:
                raise SpotifyError("Spotify couldn't find that playlist.")
            raise SpotifyError(f"Spotify error {status}: {_error_text(body)}")
        raise SpotifyError("Spotify is busy right now (too many requests). Try again in a minute.")

    def me(self) -> dict:
        if self._me is None:
            self._me = self.get("/me")
        return self._me

    def playlists(self) -> list[Playlist]:
        try:
            me_id = self.me().get("id")
        except NotYours:
            me_id = None
        out: list[Playlist] = []
        url, params = "/me/playlists", {"limit": PAGE}
        while url:
            page = self.get(url, params)
            for p in page.get("items") or []:
                if not p or not p.get("id"):
                    continue
                owner = p.get("owner") or {}
                count = (p.get("items") or p.get("tracks") or {}).get("total") or 0
                images = p.get("images") or []
                mine = bool(p.get("collaborative")) or me_id is None or owner.get("id") == me_id
                out.append(Playlist(p["id"], p.get("name") or "(no name)", int(count),
                                    owner.get("display_name") or owner.get("id") or "", mine,
                                    images[-1]["url"] if images else ""))
            url, params = page.get("next"), None
        return out

    def liked_count(self) -> int:
        return int(self.get("/me/tracks", {"limit": 1}).get("total") or 0)

    def _paged_tracks(self, path: str, on_total: Callable[[int], None],
                      on_track: Callable[[int, int, Track], None], should_stop) -> int:
        url, params, n, total = path, {"limit": PAGE}, 0, None
        while url:
            if should_stop and should_stop():
                break
            page = self.get(url, params)
            if total is None:
                total = int(page.get("total") or 0)
                on_total(total)
            for entry in page.get("items") or []:
                obj = (entry or {}).get("item") or (entry or {}).get("track")
                t = track_from_api(obj) if obj else None
                if t:
                    n += 1
                    on_track(n, total, t)
            url, params = page.get("next"), None
        return n

    def liked_tracks(self, on_total, on_track, should_stop=None) -> int:
        return self._paged_tracks("/me/tracks", on_total, on_track, should_stop)

    def playlist_tracks(self, playlist_id: str, on_total, on_track, should_stop=None) -> int:
        try:
            return self._paged_tracks(f"/playlists/{playlist_id}/items", on_total, on_track, should_stop)
        except NotYours:
            raise NotYours("Spotify only shares the track list of playlists you made or "
                           "collaborate on. Copy its songs into a playlist of your own, then load that.")

    def playlist_name(self, playlist_id: str) -> str:
        try:
            return self.get(f"/playlists/{playlist_id}", {"fields": "name"}).get("name") or "Spotify playlist"
        except SpotifyError:
            return "Spotify playlist"
