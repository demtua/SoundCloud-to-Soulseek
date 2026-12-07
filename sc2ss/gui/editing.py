"""Copy/paste that works everywhere in the app.

Tk only recognises Ctrl+V / C / X when the keyboard layout is Latin: with a Georgian or Russian
layout active the key arrives as a different letter and nothing happens. These bindings look at
the physical key instead. Text fields also get a right-click menu (Tk has none by default)."""
from __future__ import annotations

import tkinter as tk

from ..paths import IS_MAC, IS_WINDOWS
from . import theme as T

# physical key codes of V, C, X, A: Windows virtual-key codes / X11 (Linux) keycodes
_KEYS = ({86: "paste", 67: "copy", 88: "cut", 65: "select_all"} if IS_WINDOWS else
         {55: "paste", 54: "copy", 53: "cut", 38: "select_all"})
_LATIN = {"v", "c", "x", "a"}


def _select_all(w):
    w.select_range(0, "end")
    w.icursor("end")


def _selected(w) -> str:
    try:
        return w.selection_get() if w.selection_present() else ""
    except tk.TclError:
        return ""


def _editable(w) -> bool:
    return str(w.cget("state")) not in ("readonly", "disabled")


def paste(w):
    try:
        text = w.clipboard_get()
    except tk.TclError:
        return
    if not _editable(w):
        return
    text = " ".join(text.splitlines()).strip() if "\n" in text else text   # one-line fields
    if _selected(w):
        w.delete("sel.first", "sel.last")
    w.insert("insert", text)
    w.xview_moveto(1.0)


def copy(w):
    text = _selected(w)
    if text:
        w.clipboard_clear()
        w.clipboard_append(text)


def cut(w):
    if _selected(w) and _editable(w):
        copy(w)
        w.delete("sel.first", "sel.last")


_ACTIONS = {"paste": paste, "copy": copy, "cut": cut, "select_all": _select_all}


def on_ctrl_key(event) -> str | None:
    """Ctrl+<key> in a text field, any keyboard layout."""
    if event.keysym.lower() in _LATIN:
        return None                       # Latin layout: Tk's own bindings already handle it
    action = _KEYS.get(event.keycode)
    if action is None:
        return None
    _ACTIONS[action](event.widget)
    return "break"


def _menu(event):
    w = event.widget
    try:
        w.focus_set()
    except tk.TclError:
        return
    m = tk.Menu(w, tearoff=0, bg=T.CARD, fg=T.TEXT, activebackground=T.CARD_SELECTED,
                activeforeground="#ffffff", disabledforeground=T.FAINT, bd=0, font=(T.FONT, 10))
    has_sel = bool(_selected(w))
    try:
        has_clip = bool(w.clipboard_get())
    except tk.TclError:
        has_clip = False
    can_edit = _editable(w)
    m.add_command(label="Cut", command=lambda: cut(w), state="normal" if has_sel and can_edit else "disabled")
    m.add_command(label="Copy", command=lambda: copy(w), state="normal" if has_sel else "disabled")
    m.add_command(label="Paste", command=lambda: paste(w),
                  state="normal" if has_clip and can_edit else "disabled")
    m.add_separator()
    m.add_command(label="Select all", command=lambda: _select_all(w))
    m.tk_popup(event.x_root, event.y_root)
    return "break"


def install(root: tk.Misc) -> None:
    """Call once; applies to every text field (customtkinter entries use Tk's Entry inside)."""
    if IS_MAC:          # Cmd+V works in any layout on macOS; only add the menu
        root.bind_class("Entry", "<Button-2>", _menu, add="+")
        return
    root.bind_class("Entry", "<Control-KeyPress>", on_ctrl_key, add="+")
    root.bind_class("Entry", "<Button-3>", _menu, add="+")
