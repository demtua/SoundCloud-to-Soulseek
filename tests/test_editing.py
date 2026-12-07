"""Pasting: Ctrl+V with a Georgian/Russian keyboard layout, right-click menu, Client ID cleanup."""
import tkinter as tk
from types import SimpleNamespace

import pytest

from sc2ss.gui import editing
from sc2ss.gui.spotify_ui import extract_client_id
from sc2ss.paths import IS_WINDOWS

CID = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize("pasted, expected", [
    (CID, CID),
    (f"  {CID}\r\n", CID),                                   # copied with a line break / spaces
    (f"Client ID\n{CID}\nView client secret", CID),         # copied a bit of the page around it
    (CID.upper(), CID),
    (f"https://developer.spotify.com/dashboard/{CID}/settings", CID),
    ("not an id", None),
    (CID[:-1], None),                                        # one character missing
    (CID + "0", None),                                       # one too many
])
def test_client_id_is_found_in_whatever_was_pasted(pasted, expected):
    assert extract_client_id(pasted) == expected


@pytest.fixture(scope="module")
def root():
    # one Tk for the whole module, like the app (re-creating Tk in one process is flaky on Windows)
    try:
        r = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display ({exc})")
    r.withdraw()
    editing.install(r)
    yield r
    r.destroy()


@pytest.fixture
def entry(root):
    e = tk.Entry(root)
    e.pack()
    root.update()
    yield root, e
    e.destroy()


V, A = (86, 65) if IS_WINDOWS else (55, 38)


def test_ctrl_v_pastes_with_georgian_layout(entry):
    root, e = entry
    root.clipboard_clear()
    root.clipboard_append(CID)
    # With the Georgian layout active, Ctrl+V arrives as the Georgian letter on the V key
    ev = SimpleNamespace(widget=e, keysym="Georgian_vin", keycode=V)
    assert editing.on_ctrl_key(ev) == "break"
    root.update()
    assert e.get() == CID


def test_paste_replaces_selection_and_flattens_line_breaks(entry):
    root, e = entry
    e.insert(0, "old text")
    e.select_range(0, "end")
    root.clipboard_clear()
    root.clipboard_append(f"\n{CID}\r\n")
    editing.paste(e)
    assert e.get() == CID


def test_copy_and_cut(entry):
    root, e = entry
    e.insert(0, "abc def")
    e.select_range(0, 3)
    editing.cut(e)
    assert e.get() == " def" and root.clipboard_get() == "abc"


def test_ctrl_a_selects_all_with_georgian_layout(entry):
    root, e = entry
    e.insert(0, "hello")
    editing.on_ctrl_key(SimpleNamespace(widget=e, keysym="Georgian_an", keycode=A))
    assert e.selection_present() and e.selection_get() == "hello"


def test_latin_layout_is_left_to_tk(entry):
    root, e = entry
    assert editing.on_ctrl_key(SimpleNamespace(widget=e, keysym="v", keycode=V)) is None


def test_bindings_are_installed_for_every_text_field(entry):
    root, e = entry
    assert root.bind_class("Entry", "<Control-KeyPress>")
    assert root.bind_class("Entry", "<Button-3>" if not editing.IS_MAC else "<Button-2>")
