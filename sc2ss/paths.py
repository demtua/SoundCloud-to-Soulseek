"""Where the app reads its bundled files and writes user data.

Running from source: everything stays next to the code (as before).
Running as SC2SS.exe: bundled files come from inside the exe, while settings, login and the log
go to %APPDATA%\\SC2SS and downloads default to Music\\SC2SS, so it works on any PC.
On a Chromebook (Linux): downloads default to the ChromeOS Downloads folder when it is shared
with Linux, so the music shows up in the Files app."""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
PROJECT_DIR = Path(__file__).resolve().parent.parent
APP_DIR = Path(getattr(sys, "_MEIPASS", PROJECT_DIR))      # read-only files shipped with the app

IS_WINDOWS = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

# Inside a Chromebook's Linux container: ChromeOS folders shared with Linux appear here
CHROMEOS_FILES = Path("/mnt/chromeos")
IS_CHROMEOS = IS_LINUX and (Path("/dev/.cros_milestone").exists()
                            or Path("/opt/google/cros-containers").exists())


def _data_dir() -> Path:
    if not FROZEN:
        return PROJECT_DIR
    if IS_WINDOWS:
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "SC2SS"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "SC2SS"


DATA_DIR = _data_dir()                                       # settings, .env, log


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR


def chromeos_downloads() -> Path | None:
    """The ChromeOS Downloads folder, if it was shared with Linux (Files app: right-click
    Downloads -> Share with Linux)."""
    d = CHROMEOS_FILES / "MyFiles" / "Downloads"
    return d if IS_CHROMEOS and d.is_dir() and os.access(d, os.W_OK) else None


def default_downloads() -> Path:
    shared = chromeos_downloads()
    if shared:
        return shared / "SC2SS"
    if not FROZEN:
        return PROJECT_DIR / "downloads"
    music = Path.home() / "Music"
    return (music if music.is_dir() else Path.home()) / "SC2SS"


def friendly_path(path: str | Path) -> str:
    """How a folder is named in the ChromeOS Files app ('My files › Downloads › SC2SS');
    elsewhere just the path."""
    p = Path(path)
    if not IS_CHROMEOS:
        return str(p)
    names = [
        (CHROMEOS_FILES / "MyFiles", ["My files"]),
        (CHROMEOS_FILES / "GoogleDrive" / "MyDrive", ["Google Drive", "My Drive"]),
        (CHROMEOS_FILES / "GoogleDrive" / "SharedDrives", ["Google Drive", "Shared drives"]),
        (CHROMEOS_FILES / "removable", []),
        (Path.home(), ["Linux files"]),
    ]
    for root, label in names:
        try:
            rest = p.relative_to(root).parts
        except ValueError:
            continue
        return " › ".join([*label, *rest]) or str(p)
    return str(p)
