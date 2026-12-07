"""Add SC2SS (with its logo) to the Linux / Chromebook app launcher, or remove it again.

Used by sc2ss.sh:  python -m sc2ss.linux_install install <python> <project dir>
                   python -m sc2ss.linux_install uninstall"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_ID = "sc2ss"


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def desktop_file() -> Path:
    return _data_home() / "applications" / f"{APP_ID}.desktop"


def icon_file() -> Path:
    return _data_home() / "icons" / "hicolor" / "256x256" / "apps" / f"{APP_ID}.png"


def exec_quote(arg: str) -> str:
    """Quote one argument for a .desktop Exec= line (freedesktop rules)."""
    out = arg.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return '"' + out.replace("%", "%%") + '"'


def desktop_entry(python: str, project_dir: str) -> str:
    launcher = project_dir.rstrip("/") + "/sc2ss_launcher.py"   # Linux path, also when tested on Windows
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=SC2SS",
        "GenericName=SoundCloud to Soulseek",
        "Comment=Download SoundCloud playlists as FLAC/WAV from Soulseek · made by Dextro Lab",
        f"Exec={exec_quote(python)} {exec_quote(launcher)}",
        f"Path={project_dir}",
        f"Icon={APP_ID}",
        "Terminal=false",
        "Categories=AudioVideo;Audio;Network;",
        "StartupWMClass=SC2SS",
        "",
    ])


def install(python: str, project_dir: str) -> None:
    sys.path.insert(0, project_dir)
    from sc2ss.gui import theme
    icon = icon_file()
    icon.parent.mkdir(parents=True, exist_ok=True)
    theme.app_icon(256).save(icon)
    entry = desktop_file()
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(desktop_entry(python, project_dir), encoding="utf-8")
    entry.chmod(0o755)
    print(f"Added SC2SS to the app launcher ({entry})")


def uninstall() -> None:
    for f in (desktop_file(), icon_file()):
        if f.exists():
            f.unlink()
            print(f"Removed {f}")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "install":
        install(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 2 and sys.argv[1] == "uninstall":
        uninstall()
    else:
        sys.exit(__doc__)
