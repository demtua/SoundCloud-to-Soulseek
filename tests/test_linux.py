"""Linux / Chromebook support: launcher entry, ChromeOS paths, fonts, opening folders."""
import threading
from pathlib import Path

import pytest

from sc2ss import linux_install, paths
from sc2ss.gui import opener, theme

ROOT = Path(__file__).resolve().parent.parent


def test_setup_script_has_unix_line_endings():
    # A Windows line ending breaks bash on the Chromebook ("$'\r': command not found")
    assert b"\r" not in (ROOT / "sc2ss.sh").read_bytes()


def test_desktop_entry_quotes_paths_with_spaces_and_specials():
    entry = linux_install.desktop_entry("/home/me/.local/share/sc2ss/venv/bin/python",
                                        '/home/me/sc to ss "100%" $x')
    exec_line = next(l for l in entry.splitlines() if l.startswith("Exec="))
    assert exec_line == ('Exec="/home/me/.local/share/sc2ss/venv/bin/python" '
                         '"/home/me/sc to ss \\"100%%\\" \\$x/sc2ss_launcher.py"')
    assert "StartupWMClass=SC2SS" in entry and "Icon=sc2ss" in entry


def test_install_and_uninstall_launcher(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    linux_install.install("/usr/bin/python3", str(ROOT))
    assert linux_install.desktop_file().read_text().startswith("[Desktop Entry]")
    assert linux_install.icon_file().stat().st_size > 1000
    linux_install.uninstall()
    assert not linux_install.desktop_file().exists() and not linux_install.icon_file().exists()


def test_friendly_chromeos_paths(monkeypatch):
    monkeypatch.setattr(paths, "IS_CHROMEOS", True)
    assert paths.friendly_path("/mnt/chromeos/MyFiles/Downloads/SC2SS") == "My files › Downloads › SC2SS"
    assert paths.friendly_path("/mnt/chromeos/GoogleDrive/MyDrive/Music") == "Google Drive › My Drive › Music"
    assert paths.friendly_path(Path.home() / "SC2SS-source" / "downloads") == \
        "Linux files › SC2SS-source › downloads"
    monkeypatch.setattr(paths, "IS_CHROMEOS", False)
    assert paths.friendly_path("/mnt/chromeos/MyFiles/Downloads") == str(Path("/mnt/chromeos/MyFiles/Downloads"))


@pytest.fixture
def keep_fonts(monkeypatch):
    for name in ("FONT", "FONT_BOLD", "BOLD_WEIGHT", "FONT_DISPLAY"):
        monkeypatch.setattr(theme, name, getattr(theme, name))   # restored after the test


def test_fonts_on_linux_use_installed_ones(monkeypatch, keep_fonts):
    import tkinter.font
    monkeypatch.setattr(tkinter.font, "families", lambda root=None: ["DejaVu Sans", "Noto Sans", "Ubuntu Condensed"])
    assert theme.setup_fonts(None) == "Noto Sans / Ubuntu Condensed"
    assert (theme.FONT_BOLD, theme.BOLD_WEIGHT) == ("Noto Sans", "bold")


def test_fonts_on_windows_keep_segoe(monkeypatch, keep_fonts):
    import tkinter.font
    monkeypatch.setattr(tkinter.font, "families",
                        lambda root=None: ["Arial", "Segoe UI", "Segoe UI Semibold", "Bahnschrift"])
    theme.setup_fonts(None)
    assert (theme.FONT, theme.FONT_BOLD, theme.BOLD_WEIGHT, theme.FONT_DISPLAY) == \
        ("Segoe UI", "Segoe UI Semibold", "normal", "Bahnschrift")


def test_fonts_fall_back_when_nothing_known(monkeypatch, keep_fonts):
    import tkinter.font
    monkeypatch.setattr(tkinter.font, "families", lambda root=None: ["Some Odd Font"])
    theme.setup_fonts(None)
    assert theme.FONT == "Helvetica" and theme.FONT_DISPLAY == "Helvetica"


def _linux(monkeypatch, chromeos=False):
    monkeypatch.setattr(opener, "IS_WINDOWS", False)
    monkeypatch.setattr(opener, "IS_MAC", False)
    monkeypatch.setattr(opener, "IS_CHROMEOS", chromeos)
    monkeypatch.setattr(paths, "IS_CHROMEOS", chromeos)


def test_chromebook_open_folder_says_where_to_look(monkeypatch):
    _linux(monkeypatch, chromeos=True)
    got = []
    opener.open_folder("/mnt/chromeos/MyFiles/Downloads/SC2SS", lambda msg, copy: got.append((msg, copy)))
    assert got == [("Open the Files app → My files › Downloads › SC2SS", "")]


def test_linux_without_file_manager_reports_path(monkeypatch, tmp_path):
    _linux(monkeypatch)

    def no_such_program(*a, **k):
        raise FileNotFoundError("xdg-open")
    monkeypatch.setattr(opener.subprocess, "Popen", no_such_program)
    done, got = threading.Event(), []
    opener.open_folder(tmp_path, lambda msg, copy: (got.append((msg, copy)), done.set()))
    assert done.wait(5)
    assert got == [(f"Saved in {tmp_path}  (path copied)", str(tmp_path))]


def test_linux_reveal_file_opens_its_folder(monkeypatch, tmp_path):
    _linux(monkeypatch)
    f = tmp_path / "song.flac"
    f.write_bytes(b"x")
    calls = []

    class FakeProc:
        def __init__(self, cmd, **kw):
            calls.append(cmd)

        def wait(self, timeout=None):
            return 0
    monkeypatch.setattr(opener.subprocess, "Popen", FakeProc)
    opener.reveal_file(f, lambda *a: pytest.fail("should have opened"))
    for t in threading.enumerate():
        if t.name == "open-folder":
            t.join(5)
    assert calls == [["xdg-open", str(tmp_path)]]
