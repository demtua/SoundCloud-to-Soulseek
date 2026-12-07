"""The "Not downloaded" window: every track that couldn't be downloaded, from all sessions."""
from __future__ import annotations

import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox
from typing import TYPE_CHECKING

import customtkinter as ctk

from ..missed import MissedTrack, as_text, when_text
from ..textclean import fold
from . import theme as T

if TYPE_CHECKING:
    from .app import App

PAGE = 60   # rows shown at first; "Show more" adds the next ones
BATCH = 12  # rows built per step, so a long list doesn't freeze the window while it fills

# status -> (label, text color, pill background), like the Downloads panel
PILL = {"unavailable": ("UNAVAILABLE NOW", T.AMBER, T.PANEL),
        "not_found": ("NOT ON SOULSEEK", T.MUTED, T.BORDER),
        "failed": ("FAILED", T.FAIL, T.PANEL)}
REASON_COLOR = {"unavailable": T.AMBER, "failed": T.FAIL}
TABS = {"all": "All", "unavailable": "Unavailable at the moment", "missing": "Not on Soulseek"}
EMPTY = {"all": "Nothing here. Tracks that can't be downloaded are kept on this list, from every "
                "session,\nuntil you get them.",
         "unavailable": "Nothing here: tracks that are on Soulseek but couldn't be downloaded show up here.",
         "missing": "Nothing here: tracks that aren't on Soulseek at all show up here."}


def trunc(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _sig(e: MissedTrack) -> tuple:
    return e.status, e.reason, e.playlist, e.last_tried, e.tries


class MissedRow:
    def __init__(self, win: "MissedWindow", parent, entry: MissedTrack):
        self.win, self.entry, self.sig = win, entry, _sig(entry)
        t = entry.track
        self.var = tk.BooleanVar(value=entry.key in win.selected)
        bg = T.CARD
        self.frame = ctk.CTkFrame(parent, fg_color=bg, corner_radius=10)
        self.frame.grid_columnconfigure(2, weight=1)
        self.cb = ctk.CTkCheckBox(self.frame, text="", width=22, checkbox_width=20, checkbox_height=20,
                                  corner_radius=5, border_width=2, fg_color=T.ACCENT,
                                  hover_color=T.ACCENT_HOVER, border_color=T.FAINT, checkmark_color="#ffffff",
                                  variable=self.var, command=lambda: win.on_toggle(self, shift=False))
        self.cb.grid(row=0, column=0, rowspan=2, padx=(12, 2), pady=8)
        self.art = tk.Label(self.frame, image=win.app.art_for(t.artwork_url), bg=bg, bd=0)
        self.art.grid(row=0, column=1, rowspan=2, padx=(6, 0), pady=6)
        self.title = tk.Label(self.frame, text=trunc(t.display, 80), bg=bg, fg=T.TEXT,
                              font=(T.FONT_BOLD, 10, T.BOLD_WEIGHT), anchor="w")
        self.title.grid(row=0, column=2, sticky="sw", padx=12, pady=(7, 0))
        self.why = tk.Label(self.frame, text=trunc(entry.short_reason, 105), bg=bg,
                            fg=REASON_COLOR.get(entry.status, T.MUTED), font=(T.FONT, 9), anchor="w")
        self.why.grid(row=1, column=2, sticky="nw", padx=12, pady=(0, 7))
        self.where = tk.Label(self.frame, text=trunc(entry.playlist, 32), bg=bg, fg=T.MUTED,
                              font=(T.FONT, 9), anchor="e")
        self.where.grid(row=0, column=3, sticky="se", padx=8, pady=(7, 0))
        tries = f"  ·  {entry.tries} tries" if entry.tries > 1 else ""
        self.when = tk.Label(self.frame, text=when_text(entry.last_tried) + tries, bg=bg, fg=T.FAINT,
                             font=(T.FONT, 9), anchor="e")
        self.when.grid(row=1, column=3, sticky="ne", padx=8, pady=(0, 7))
        text, color, pill_bg = PILL.get(entry.status, PILL["failed"])
        ctk.CTkLabel(self.frame, text=text, width=126, height=22, corner_radius=6, fg_color=pill_bg,
                     text_color=color, font=ctk.CTkFont(family=T.FONT, size=11, weight="bold")
                     ).grid(row=0, column=4, rowspan=2, padx=6)
        ctk.CTkButton(self.frame, text="Retry", width=74, height=28, corner_radius=8,
                      fg_color="transparent", border_width=1, border_color=T.BORDER, hover_color=T.BORDER,
                      text_color=T.MUTED, font=ctk.CTkFont(family=T.FONT, size=12),
                      command=lambda: win.download([self.entry])).grid(row=0, column=5, rowspan=2,
                                                                         padx=(6, 12))
        self._labels = [self.art, self.title, self.why, self.where, self.when]
        for w in [self.frame, *self._labels]:
            w.bind("<Button-1>", lambda e: self._click(shift=False))
            w.bind("<Shift-Button-1>", lambda e: self._click(shift=True))
            w.bind("<Double-Button-1>", lambda e: self.win.open_link(self.entry))
            w.bind("<Button-3>", self._menu)
        self.refresh()

    def _click(self, shift: bool):
        self.var.set(not self.var.get())
        self.win.on_toggle(self, shift)

    def _menu(self, event):
        self.win.row_menu(self, event)

    def refresh(self):
        bg = T.CARD_SELECTED if self.var.get() else T.CARD
        self.frame.configure(fg_color=bg)
        for w in self._labels:
            w.configure(bg=bg)

    def set_checked(self, value: bool):
        self.var.set(value)
        self.refresh()


class MissedWindow(ctk.CTkToplevel):
    """Not modal: the main window keeps working while this is open, and the list updates live
    as downloads end."""

    def __init__(self, app: "App"):
        super().__init__(app, fg_color=T.BG)
        self.app = app
        self.title("Not downloaded · SC2SS")
        self.minsize(860, 480)
        self.filter = "all"
        self.query = ""
        self.limit = PAGE
        self.selected: set[str] = set()
        self.entries: list[MissedTrack] = []     # everything on the list
        self.shown: list[MissedTrack] = []       # after tab + search
        self.rows: dict[str, MissedRow] = {}
        self._last_clicked: str | None = None
        self._search_after = None
        self._status_after = None
        self._gen = 0                            # render generation (stale row building stops)
        self._build()
        self.refresh()
        self._place()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda e: self.close())
        self.bind("<Delete>", lambda e: None if isinstance(e.widget, tk.Entry) else self.remove_selected())
        self.after(150, self.show)         # CustomTkinter re-shows new windows, which can drop them behind
        self.after(250, self._set_icon)    # it also puts its own icon on new windows first

    # ---------------------------------------------------------------- layout
    def _font(self, size, weight="normal", family=None):
        return ctk.CTkFont(family=family or T.FONT, size=size, weight=weight)

    def _ghost(self, parent, text, cmd, width=90):
        return ctk.CTkButton(parent, text=text, width=width, height=30, corner_radius=8,
                             fg_color="transparent", border_width=1, border_color=T.BORDER,
                             hover_color=T.CARD, text_color=T.MUTED, font=self._font(12), command=cmd)

    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=22, pady=(16, 2))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="Not downloaded", text_color=T.TEXT, anchor="w",
                     font=self._font(22, "bold", T.FONT_DISPLAY)).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(head, text="Every track that couldn't be downloaded, from all sessions. "
                                "A track leaves this list once you get it.",
                     text_color=T.MUTED, anchor="w", font=self._font(12)).grid(row=1, column=0, sticky="w")
        # No textvariable (CustomTkinter hides the placeholder of entries that have one): Tk's
        # validate hook sees every edit instead, typed or pasted from the right-click menu.
        on_edit = self.register(lambda: self._search_soon() or True)
        self.search = ctk.CTkEntry(head, width=260, height=34, corner_radius=10, border_width=1,
                                   border_color=T.BORDER, fg_color=T.CARD, text_color=T.TEXT,
                                   placeholder_text="Search artist, title or playlist…",
                                   placeholder_text_color=T.FAINT, font=self._font(13),
                                   validate="key", validatecommand=(on_edit,))
        self.search.grid(row=0, column=1, rowspan=2, sticky="e")

        panel = ctk.CTkFrame(self, fg_color=T.PANEL, corner_radius=14)
        panel.grid(row=2, column=0, sticky="nsew", padx=20, pady=(8, 6))
        panel.grid_columnconfigure(0, weight=1)
        panel.grid_rowconfigure(1, weight=1)
        bar = ctk.CTkFrame(panel, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 4))
        self.tab_btns: dict[str, ctk.CTkButton] = {}
        for key, label in TABS.items():
            b = ctk.CTkButton(bar, text=label, width=56, height=28, corner_radius=8, border_width=1,
                              font=self._font(12), command=lambda k=key: self.set_filter(k))
            b.pack(side="left", padx=(0, 6))
            self.tab_btns[key] = b
        self._ghost(bar, "None", lambda: self.select_all(False), 64).pack(side="right")
        self._ghost(bar, "Select all", lambda: self.select_all(True), 90).pack(side="right", padx=6)
        self.sel_label = ctk.CTkLabel(bar, text="", text_color=T.MUTED, font=self._font(12))
        self.sel_label.pack(side="right", padx=8)

        self.list = ctk.CTkScrollableFrame(panel, fg_color="transparent", corner_radius=0,
                                           scrollbar_button_color=T.BORDER,
                                           scrollbar_button_hover_color=T.FAINT)
        self.list.grid(row=1, column=0, sticky="nsew", padx=(10, 4), pady=(2, 10))
        self.list.grid_columnconfigure(0, weight=1)
        self.empty = ctk.CTkLabel(self.list, text="", text_color=T.FAINT, font=self._font(13),
                                  justify="center")
        self.more_btn = self._ghost(self.list, "Show more", self._show_more, 220)

        act = ctk.CTkFrame(self, fg_color="transparent")
        act.grid(row=3, column=0, sticky="ew", padx=20, pady=(4, 4))
        self.remove_btn = self._ghost(act, "Remove from list", self.remove_selected, 140)
        self.remove_btn.pack(side="left")
        self._ghost(act, "Clear all…", self.clear_all, 96).pack(side="left", padx=8)
        self.dl_btn = ctk.CTkButton(act, text="↓  Download again", width=250, height=40, corner_radius=10,
                                    fg_color=T.ACCENT_BUTTON, hover_color=T.ACCENT_HOVER,
                                    text_color="#ffffff", font=self._font(13, "bold"),
                                    command=lambda: self.download(self._targets()))
        self.dl_btn.pack(side="right")
        self.save_btn = self._ghost(act, "Save as .txt…", self.save_txt, 120)
        self.save_btn.pack(side="right", padx=8)
        self.copy_btn = self._ghost(act, "Copy list", self.copy_list, 96)
        self.copy_btn.pack(side="right")

        self.status = ctk.CTkLabel(self, text="", text_color=T.MUTED, font=self._font(12), anchor="w")
        self.status.grid(row=4, column=0, sticky="ew", padx=24, pady=(0, 10))

    def _place(self):
        scale = getattr(self.app, "scale", 1.0) or 1.0
        w, h = int(1000 * scale), int(660 * scale)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(w, sw - 40), min(h, sh - 80)
        try:
            x = self.app.winfo_rootx() + (self.app.winfo_width() - w) // 2
            y = self.app.winfo_rooty() + (self.app.winfo_height() - h) // 3
        except tk.TclError:
            x, y = (sw - w) // 2, (sh - h) // 2
        x, y = max(0, min(x, sw - w)), max(0, min(y, sh - h - 40))
        self.geometry(f"{int(w / scale)}x{int(h / scale)}+{x}+{y}")

    def _set_icon(self):
        try:
            self.iconphoto(False, self.app._icon)
        except (tk.TclError, AttributeError):
            pass

    def show(self):
        self.deiconify()
        self.lift()
        self.focus_force()

    def close(self):
        self.app.missed_win = None
        self.destroy()

    # ---------------------------------------------------------------- list
    def refresh(self, keep_scroll: bool = True):
        """Re-read the list (it changes as downloads end) and redraw what's shown."""
        self.entries = self.app.missed.all()
        keys = {e.key for e in self.entries}
        self.selected &= keys
        q = fold(self.query).split()

        def matches(e: MissedTrack) -> bool:
            if self.filter != "all" and e.category != self.filter:
                return False
            hay = fold(f"{e.track.display} {e.track.source_title} {e.playlist}")
            return all(w in hay for w in q)
        self.shown = [e for e in self.entries if matches(e)]
        self._render(keep_scroll)
        self._update_bar()

    def _render(self, keep_scroll: bool):
        """Show self.shown[:limit] in order. Rows that didn't change are kept (so a live update
        doesn't redraw everything); new ones are built a few at a time so the window stays quick."""
        self._gen += 1
        top = self.list._parent_canvas.yview()[0] if keep_scroll else 0.0
        visible = self.shown[: self.limit]
        want = {e.key for e in visible}
        for key in [k for k in self.rows if k not in want]:
            self.rows.pop(key).frame.destroy()
        todo = []
        for i, e in enumerate(visible):
            row = self.rows.get(e.key)
            if row is not None and row.sig != _sig(e):
                self.rows.pop(e.key).frame.destroy()
                row = None
            if row is None:
                todo.append((i, e))
            else:
                row.entry = e
                row.frame.grid(row=i, column=0, sticky="ew", padx=(2, 6), pady=3)
        left = len(self.shown) - len(visible)
        if left > 0:
            self.more_btn.configure(text=f"Show {min(PAGE, left)} more  ({left} not shown)")
            self.more_btn.grid(row=len(visible), column=0, pady=(8, 12))
        else:
            self.more_btn.grid_remove()
        if visible:
            self.empty.grid_remove()
        else:
            self.empty.configure(text="No tracks match your search." if self.query.strip() and self.entries
                                 else EMPTY[self.filter])
            self.empty.grid(row=0, column=0, pady=70)
        self._build_rows(todo, self._gen, top)

    def _build_rows(self, todo: list, gen: int, top: float):
        if gen != self._gen or not self.winfo_exists():   # a newer render took over / closed
            return
        for i, e in todo[:BATCH]:
            row = self.rows[e.key] = MissedRow(self, self.list, e)
            row.frame.grid(row=i, column=0, sticky="ew", padx=(2, 6), pady=3)
        if todo[BATCH:]:
            self.after(1, self._build_rows, todo[BATCH:], gen, top)
        else:
            self.update_idletasks()
            self.list._parent_canvas.yview_moveto(top)

    def _show_more(self):
        self.limit += PAGE
        self._render(keep_scroll=True)
        self._update_bar()

    def _search_soon(self):
        if self._search_after:
            self.after_cancel(self._search_after)
        self._search_after = self.after(200, self._search)

    def _search(self):
        self._search_after = None
        query = self.search.get()
        if query == self.query:
            return
        self.query, self.limit = query, PAGE
        self.refresh(keep_scroll=False)

    def set_filter(self, key: str):
        self.filter, self.limit = key, PAGE
        self.refresh(keep_scroll=False)

    def set_art(self, url: str, photo):
        for row in self.rows.values():
            if row.entry.track.artwork_url == url:
                row.art.configure(image=photo)

    # ---------------------------------------------------------------- selection
    def on_toggle(self, row: MissedRow, shift: bool):
        value = row.var.get()
        order = [e.key for e in self.shown[: self.limit]]
        if shift and self._last_clicked in order and row.entry.key in order:
            a, b = sorted((order.index(self._last_clicked), order.index(row.entry.key)))
            for key in order[a:b + 1]:
                self._select(key, value)
        self._select(row.entry.key, value)
        self._last_clicked = row.entry.key
        self._update_bar()

    def _select(self, key: str, value: bool):
        (self.selected.add if value else self.selected.discard)(key)
        row = self.rows.get(key)
        if row is not None:
            row.set_checked(value)

    def select_all(self, value: bool):
        for e in self.shown:
            self._select(e.key, value)
        self._update_bar()

    def _picked(self) -> list[MissedTrack]:
        return [e for e in self.shown if e.key in self.selected]

    def _targets(self) -> list[MissedTrack]:
        """The ticked tracks, or every track shown when none are ticked."""
        return self._picked() or list(self.shown)

    def _update_bar(self):
        counts = {"all": len(self.entries), "unavailable": 0, "missing": 0}
        for e in self.entries:
            counts[e.category] += 1
        for key, b in self.tab_btns.items():
            sel, n = key == self.filter, counts[key]
            alert = T.AMBER if key == "unavailable" else T.MUTED
            b.configure(text=f"{TABS[key]}  {n}" if n else TABS[key],
                        fg_color=T.ACCENT_BUTTON if sel else "transparent",
                        border_color=T.ACCENT_BUTTON if sel else T.BORDER,
                        hover_color=T.ACCENT_HOVER if sel else T.CARD,
                        text_color="#ffffff" if sel else (alert if n else T.MUTED))
        picked, shown = len(self._picked()), len(self.shown)
        self.sel_label.configure(text=f"{picked} of {shown} selected" if picked else
                                 (f"{shown} track{'s' if shown != 1 else ''}" if shown else ""))
        if picked:
            self.dl_btn.configure(text=f"↓  Download again ({picked})", state="normal")
        else:
            self.dl_btn.configure(text=f"↻  Retry all shown ({shown})" if shown else "↓  Download again",
                                  state="normal" if shown else "disabled")
        self.remove_btn.configure(text=f"Remove from list ({picked})" if picked else "Remove from list",
                                  state="normal" if picked else "disabled")
        for b in (self.copy_btn, self.save_btn):
            b.configure(state="normal" if shown else "disabled")

    # ---------------------------------------------------------------- actions
    def say(self, text: str, color: str = T.MUTED):
        self.status.configure(text=text, text_color=color)
        if self._status_after:
            self.after_cancel(self._status_after)
        self._status_after = self.after(8000, lambda: self.status.configure(text=""))

    def download(self, entries: list[MissedTrack]):
        if not entries:
            return
        n = self.app.download_missed(entries)
        if n is None:          # no account / no format ticked: the main window asks for it
            return
        if n:
            self.say(f"Added {n} track{'s' if n != 1 else ''} to Downloads in the main window. "
                     "They come off this list when they finish downloading.", T.ACCENT)
            for e in entries:
                self._select(e.key, False)
            self._update_bar()
        else:
            self.say("Those tracks are already downloading.")

    def remove_selected(self):
        picked = self._picked()
        if not picked:
            return
        n = self.app.missed.remove(e.key for e in picked)
        self.app.on_missed_changed()
        self.say(f"Removed {n} track{'s' if n != 1 else ''} from the list.")

    def clear_all(self):
        if not self.entries:
            return
        if not messagebox.askyesno("Clear the list",
                                   f"Remove all {len(self.entries)} tracks from the Not downloaded list?\n"
                                   "Your music files aren't touched.", parent=self):
            return
        self.app.missed.clear()
        self.selected.clear()
        self.app.on_missed_changed()
        self.say("The list is empty now.")

    def copy_list(self):
        entries = self._targets()
        self.clipboard_clear()
        self.clipboard_append(as_text(entries))
        self.say(f"Copied {len(entries)} track{'s' if len(entries) != 1 else ''} "
                 "(one 'Artist - Title' per line).")

    def save_txt(self):
        entries = self._targets()
        if not entries:
            return
        path = filedialog.asksaveasfilename(parent=self, title="Save the list",
                                            defaultextension=".txt", initialfile="Not downloaded.txt",
                                            initialdir=self.app.dest_var.get() or None,
                                            filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        try:
            Path(path).write_text(as_text(entries), encoding="utf-8")
        except OSError as exc:
            self.say(f"Couldn't save: {exc}", T.FAIL)
            return
        self.say(f"Saved {len(entries)} tracks to {path}. Open .txt… in the main window loads it back.")

    def open_link(self, entry: MissedTrack):
        url = entry.track.url
        if url.startswith(("http://", "https://")):
            webbrowser.open(url)
            self.say("Opened the track's page in your browser.")

    def row_menu(self, row: MissedRow, event):
        e = row.entry
        m = tk.Menu(self, tearoff=0, bg=T.CARD, fg=T.TEXT, activebackground=T.ACCENT_BUTTON,
                    activeforeground="#ffffff", disabledforeground=T.MUTED, bd=0, font=(T.FONT, 10))
        m.add_command(label="Download again", command=lambda: self.download([e]))
        if e.track.url.startswith(("http://", "https://")):
            site = "Spotify" if "spotify." in e.track.url else "SoundCloud" if "soundcloud." in e.track.url \
                else "the web"
            m.add_command(label=f"Open on {site}", command=lambda: self.open_link(e))
        m.add_command(label="Copy 'Artist - Title'", command=lambda: self._copy_one(e))
        m.add_separator()
        m.add_command(label="Remove from list", command=lambda: self._remove_one(e))
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            m.grab_release()

    def _copy_one(self, e: MissedTrack):
        self.clipboard_clear()
        self.clipboard_append(e.track.display)
        self.say(f"Copied: {e.track.display}")

    def _remove_one(self, e: MissedTrack):
        self.app.missed.remove([e.key])
        self.app.on_missed_changed()
        self.say(f"Removed: {e.track.display}")
