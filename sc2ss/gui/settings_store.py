"""Persist GUI settings (gui_settings.json) and Soulseek credentials (.env)."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from ..paths import DATA_DIR, default_downloads, ensure_data_dir

SETTINGS_FILE = DATA_DIR / "gui_settings.json"
ENV_FILE = DATA_DIR / ".env"
SPOTIFY_TOKEN_FILE = DATA_DIR / "spotify_token.json"   # your Spotify login (never shared)


@dataclass
class GuiSettings:
    dest_dir: str = str(default_downloads())
    playlist_subfolder: bool = True
    flac: bool = True
    wav: bool = True
    concurrency: int = 2
    max_attempts: int = 10
    min_speed_kbps: int = 0
    queue_timeout: int = 120
    max_duration_diff: int = 20
    search_time: int = 10
    port: int = 60000
    share_dir: str = ""
    last_url: str = ""
    spotify_client_id: str = ""     # from your own app at developer.spotify.com (not a secret)


def load_settings() -> GuiSettings:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return GuiSettings()
    known = {f.name for f in fields(GuiSettings)}
    s = GuiSettings()
    for k, v in data.items():
        if k in known and isinstance(v, type(getattr(s, k))):
            setattr(s, k, v)
    # A download folder saved on another PC (e.g. C:\Users\someone-else\...) -> use the default
    dest = Path(s.dest_dir)
    if not dest.exists() and not dest.parent.exists():
        s.dest_dir = str(default_downloads())
    return s


def save_settings(s: GuiSettings) -> None:
    try:
        ensure_data_dir()
        SETTINGS_FILE.write_text(json.dumps(asdict(s), indent=2), encoding="utf-8")
    except OSError:
        pass


def load_credentials() -> tuple[str, str]:
    values: dict[str, str] = {}
    if ENV_FILE.is_file():
        try:
            from dotenv import dotenv_values
            values = {k: v or "" for k, v in dotenv_values(ENV_FILE).items()}
        except Exception:
            values = {}
    user = os.environ.get("SLSK_USERNAME") or values.get("SLSK_USERNAME", "")
    password = os.environ.get("SLSK_PASSWORD") or values.get("SLSK_PASSWORD", "")
    return user, password


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rewrite_env(updates: dict[str, str | None]) -> None:
    ensure_data_dir()
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.is_file() else []
    out, done = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in updates:
            if updates[key] is not None and key not in done:
                out.append(f"{key}={_quote(updates[key])}")
            done.add(key)
        else:
            out.append(line)
    for key, value in updates.items():
        if key not in done and value is not None:
            out.append(f"{key}={_quote(value)}")
    ENV_FILE.write_text("\n".join(out) + "\n", encoding="utf-8")


def save_credentials(user: str, password: str) -> None:
    _rewrite_env({"SLSK_USERNAME": user, "SLSK_PASSWORD": password})


def forget_credentials() -> None:
    if ENV_FILE.is_file():
        _rewrite_env({"SLSK_USERNAME": None, "SLSK_PASSWORD": None})
