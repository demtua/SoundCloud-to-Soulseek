"""`SC2SS.exe --selftest`: check that everything the app needs is really inside the exe.
Writes the result to %APPDATA%\\SC2SS\\selftest.txt (a windowed exe has no console)."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import traceback
from pathlib import Path

from . import __version__
from .paths import APP_DIR, DATA_DIR, FROZEN, IS_CHROMEOS, default_downloads, ensure_data_dir


def _tk() -> str:
    import tkinter
    from .gui import theme
    root = tkinter.Tk()
    root.withdraw()
    fonts = theme.setup_fonts(root)
    root.destroy()
    return f"Tk {tkinter.TkVersion}, fonts: {fonts}"


def _customtkinter() -> str:
    import customtkinter
    theme = Path(customtkinter.__file__).parent / "assets" / "themes" / "blue.json"
    if not theme.is_file():
        raise FileNotFoundError(theme)
    return customtkinter.__version__


def _logo() -> str:
    from .gui import theme
    path = theme.find_brand_image()
    if not path:
        raise FileNotFoundError("no logo bundled")
    theme.app_icon(64)
    return path.name


def _soundcloud() -> str:
    from yt_dlp import YoutubeDL, version
    with YoutubeDL({"quiet": True, "logger": None}) as ydl:
        ie = ydl.get_info_extractor("Soundcloud")
    return f"yt-dlp {version.__version__}, {ie.IE_NAME} extractor"


def _soulseek() -> str:
    from aioslsk.client import SoulSeekClient
    from aioslsk.settings import CredentialsSettings, Settings, SharesSettings

    async def run():
        with tempfile.TemporaryDirectory() as d:
            client = SoulSeekClient(Settings(
                credentials=CredentialsSettings(username="selftest", password="x"),
                shares=SharesSettings(scan_on_start=False, download=d)))
            await client.start(connect=False)       # all services up, no network
            await client.stop()
    asyncio.run(run())
    import aioslsk
    return f"aioslsk {getattr(aioslsk, '__version__', '')} client starts".replace("  ", " ")


def _spotify() -> str:
    import socket
    from . import spotify
    from .gui import spotify_ui  # noqa: F401
    spotify.make_pkce()
    with socket.socket() as s:      # the browser login comes back to this port
        try:
            s.bind(("127.0.0.1", spotify.REDIRECT_PORT))
        except OSError as e:
            raise OSError(f"login port {spotify.REDIRECT_PORT} can't be used ({e.strerror or e})")
    return f"login port {spotify.REDIRECT_PORT} free"


def _flac_check() -> str:
    import mutagen.flac  # noqa: F401
    from .verify import verify_lossless  # noqa: F401
    return "mutagen ok"


def _data_dir() -> str:
    d = ensure_data_dir()
    probe = d / ".write-test"
    probe.write_text("ok")
    probe.unlink()
    return str(d)


CHECKS = [("window toolkit", _tk), ("customtkinter + themes", _customtkinter), ("logo", _logo),
          ("SoundCloud reader", _soundcloud), ("Spotify", _spotify), ("Soulseek client", _soulseek),
          ("FLAC/WAV check", _flac_check), ("settings folder writable", _data_dir)]


def run() -> int:
    system = sys.platform + (" (Chromebook)" if IS_CHROMEOS else "")
    lines = [f"SC2SS {__version__} self-test ({'exe' if FROZEN else 'source'}, {system}, "
             f"Python {sys.version.split()[0]})",
             f"app files: {APP_DIR}", f"default downloads: {default_downloads()}", ""]
    ok = True
    for name, fn in CHECKS:
        try:
            lines.append(f"OK    {name}: {fn()}")
        except Exception as exc:
            ok = False
            lines.append(f"FAIL  {name}: {exc!r}")
            lines.extend("      " + l for l in traceback.format_exc().splitlines()[-4:])
    lines += ["", "RESULT: " + ("all good" if ok else "PROBLEMS FOUND")]
    try:
        ensure_data_dir()
        (DATA_DIR / "selftest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass
    if sys.stdout:          # started from a terminal (Linux): show it there too
        try:
            print("\n".join(lines))
        except (OSError, UnicodeError):
            pass
    return 0 if ok else 1
