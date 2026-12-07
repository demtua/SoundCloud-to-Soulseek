"""Main window: SoundCloud playlist on top (checkboxes), destination + options, downloads below."""
from __future__ import annotations

import io
import itertools
import logging
import os
import queue
import threading
import time
import tkinter as tk
import traceback
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageOps, ImageTk

from .. import __version__
from ..matching import MatchOptions
from ..pipeline import Options, TrackEvent, _fmt_dur
from ..textclean import Track, fold, parse_plain_line, safe_filename
from . import theme as T
from .engine import NOT_LOGGED_IN, Engine, Job, RunConfig
from ..missed import GOT_IT, MISSED, MissedTrack, MissedTracks
from ..paths import IS_CHROMEOS, chromeos_downloads, default_downloads, ensure_data_dir
from .. import spotify as sp
from . import editing, single_instance
from .missed_ui import MissedWindow
from .opener import open_folder, reveal_file
from .settings_store import (SPOTIFY_TOKEN_FILE, GuiSettings, forget_credentials, load_credentials,
                             load_settings, save_credentials, save_settings)
from .spotify_ui import SpotifySetupDialog, extract_client_id, playlist_menu
from .splash import Splash

log = logging.getLogger("sc2ss.gui")
ART = 44  # thumbnail size in logical pixels


def trunc(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def fmt_mb(n: int) -> str:
    return f"{n / 1_048_576:.1f} MB"


def fmt_eta(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60}:{seconds % 60:02d}" if seconds < 3600 else f"{seconds // 3600}h{seconds % 3600 // 60:02d}"


# ===================================================================================== rows
class TrackRow:
    """One SoundCloud track with a checkbox."""

    def __init__(self, app: "App", parent, number: int, track: Track):
        self.app, self.track, self.number = app, track, number
        self.var = tk.BooleanVar(value=False)
        self.frame = ctk.CTkFrame(parent, fg_color=T.CARD, corner_radius=10)
        self.frame.grid(row=number, column=0, sticky="ew", padx=(2, 6), pady=3)
        self.frame.grid_columnconfigure(3, weight=1)

        self.cb = ctk.CTkCheckBox(self.frame, text="", width=22, checkbox_width=20, checkbox_height=20,
                                  corner_radius=5, border_width=2, fg_color=T.ACCENT, hover_color=T.ACCENT_HOVER,
                                  border_color=T.FAINT, checkmark_color="#ffffff", variable=self.var,
                                  command=lambda: self.app.on_row_toggled(self, shift=False))
        self.cb.grid(row=0, column=0, rowspan=2, padx=(12, 2), pady=8)
        bg = T.CARD
        self.num = tk.Label(self.frame, text=str(number), bg=bg, fg=T.FAINT, font=(T.FONT, 9), width=3, anchor="e")
        self.num.grid(row=0, column=1, rowspan=2, padx=(0, 8))
        self.art = tk.Label(self.frame, image=app.art_for(track.artwork_url), bg=bg, bd=0)
        self.art.grid(row=0, column=2, rowspan=2, pady=6)
        self.title = tk.Label(self.frame, text=trunc(track.title, 90), bg=bg, fg=T.TEXT,
                              font=(T.FONT_BOLD, 10, T.BOLD_WEIGHT), anchor="w")
        self.title.grid(row=0, column=3, sticky="sw", padx=(12, 8), pady=(7, 0))
        sub = track.artist
        if track.source_title and fold(track.source_title) != fold(track.display):
            sub += f"     ·     {trunc(track.source_title, 80)}"
        self.sub = tk.Label(self.frame, text=sub, bg=bg, fg=T.MUTED, font=(T.FONT, 9), anchor="w")
        self.sub.grid(row=1, column=3, sticky="nw", padx=(12, 8), pady=(0, 7))
        self.dur = tk.Label(self.frame, text=_fmt_dur(track.duration), bg=bg, fg=T.MUTED, font=(T.FONT, 9))
        self.dur.grid(row=0, column=4, rowspan=2, padx=(4, 16))

        self._labels = [self.num, self.art, self.title, self.sub, self.dur]
        for w in [self.frame, *self._labels]:
            w.bind("<Button-1>", self._click)
            w.bind("<Shift-Button-1>", self._shift_click)

    def _click(self, _e=None):
        self.var.set(not self.var.get())
        self.app.on_row_toggled(self, shift=False)

    def _shift_click(self, _e=None):
        self.var.set(not self.var.get())
        self.app.on_row_toggled(self, shift=True)

    def set_checked(self, value: bool):
        self.var.set(value)
        self.refresh()

    def refresh(self):
        bg = T.CARD_SELECTED if self.var.get() else T.CARD
        self.frame.configure(fg_color=bg)
        for w in self._labels:
            w.configure(bg=bg)

    def set_art(self, photo):
        self.art.configure(image=photo)


class JobRow:
    """One download in the bottom panel."""

    # status -> (label, text color, pill background). Finished-OK pills are solid green.
    STYLE = {
        "queued": ("QUEUED", T.FAINT, T.PANEL), "searching": ("SEARCHING", T.BLUE, T.PANEL),
        "waiting": ("WAITING", T.BLUE, T.PANEL),    # best person is busy sending another of our tracks
        "found": ("FOUND", T.BLUE, T.PANEL), "downloading": ("DOWNLOADING", T.ACCENT, T.PANEL),
        "progress": ("DOWNLOADING", T.ACCENT, T.PANEL), "retry": ("RETRYING", T.AMBER, T.PANEL),
        "done": ("DONE", T.ACCENT_DARK_TEXT, T.ACCENT), "exists": ("HAVE IT", T.ACCENT_DARK_TEXT, T.ACCENT),
        "unavailable": ("UNAVAILABLE NOW", T.AMBER, T.PANEL),      # on Soulseek, can't get it now
        "not_found": ("NOT ON SOULSEEK", T.MUTED, T.BORDER),        # nobody shares it in FLAC/WAV
        "failed": ("FAILED", T.FAIL, T.PANEL), "cancelled": ("STOPPED", T.FAINT, T.PANEL),
    }
    FINISHED = {"done", "exists", "not_found", "unavailable", "failed", "cancelled"}

    def __init__(self, app: "App", parent, job: Job, key, playlist: str = ""):
        self.app, self.job, self.key = app, job, key
        self.playlist = playlist      # where the track came from (for the Not downloaded list)
        self.kind = "queued"
        self.file = ""
        self.reason = ""              # why it couldn't be downloaded
        self.cand = None
        self.frame = ctk.CTkFrame(parent, fg_color=T.CARD, corner_radius=10)
        self.frame.grid(row=job.id, column=0, sticky="ew", padx=(2, 6), pady=3)
        self.frame.grid_columnconfigure(1, weight=1)
        bg = T.CARD
        self.art = tk.Label(self.frame, image=app.art_for(job.track.artwork_url), bg=bg, bd=0)
        self.art.grid(row=0, column=0, rowspan=2, padx=(10, 0), pady=6)
        self.title = tk.Label(self.frame, text=trunc(job.track.display, 80), bg=bg, fg=T.TEXT,
                              font=(T.FONT_BOLD, 10, T.BOLD_WEIGHT), anchor="w")
        self.title.grid(row=0, column=1, sticky="sw", padx=12, pady=(7, 0))
        self.detail = tk.Label(self.frame, text="Waiting…", bg=bg, fg=T.MUTED, font=(T.FONT, 9), anchor="w")
        self.detail.grid(row=1, column=1, sticky="nw", padx=12, pady=(0, 7))
        self.pill = ctk.CTkLabel(self.frame, text="QUEUED", width=126, height=22, corner_radius=6,
                                 fg_color=T.PANEL, text_color=T.FAINT,
                                 font=ctk.CTkFont(family=T.FONT, size=11, weight="bold"))
        self.pill.grid(row=0, column=2, rowspan=2, padx=6)
        self.bar = ctk.CTkProgressBar(self.frame, width=170, height=6, corner_radius=3,
                                      fg_color=T.BORDER, progress_color=T.ACCENT)
        self.bar.set(0)
        self.bar.grid(row=0, column=3, sticky="s", padx=8, pady=(10, 2))
        self.pct = tk.Label(self.frame, text="", bg=bg, fg=T.MUTED, font=(T.FONT, 8))
        self.pct.grid(row=1, column=3, sticky="n", padx=8)
        self.btn = ctk.CTkButton(self.frame, text="Cancel", width=74, height=28, corner_radius=8,
                                 fg_color="transparent", border_width=1, border_color=T.BORDER,
                                 hover_color=T.BORDER, text_color=T.MUTED,
                                 font=ctk.CTkFont(family=T.FONT, size=12), command=self._action)
        self.btn.grid(row=0, column=5, rowspan=2, padx=(6, 12))
        # other good files for this track; shown while waiting/downloading so you can jump ship
        self.sources: list = []
        self.switch_btn = ctk.CTkButton(self.frame, text="Change source", width=136, height=28,
                                        corner_radius=8, fg_color="transparent", border_width=1,
                                        border_color=T.ACCENT_HOVER, hover_color=T.CARD_SELECTED,
                                        text_color=T.ACCENT, font=ctk.CTkFont(family=T.FONT, size=12),
                                        command=self._show_sources)
        self.switch_btn.grid(row=0, column=4, rowspan=2, padx=(4, 0))
        self.switch_btn.grid_remove()
        self._labels = [self.art, self.title, self.detail, self.pct]
        for w in [self.frame, *self._labels]:
            w.bind("<Double-Button-1>", lambda e: self.file and self.app.show_file(self.file))
        self._animating = False

    @property
    def finished(self) -> bool:
        return self.kind in self.FINISHED

    @property
    def category(self) -> str:
        """Which Downloads tab the row belongs to: active | finished | unavailable | missing."""
        if self.kind in ("done", "exists"):
            return "finished"
        if self.kind == "not_found":
            return "missing"                  # not on Soulseek
        if self.kind in ("unavailable", "failed", "cancelled"):
            return "unavailable"              # on Soulseek (or unknown), couldn't get it right now
        return "active"

    def _set_pill(self, kind: str):
        text, color, bg = self.STYLE.get(kind, (kind.upper(), T.MUTED, T.PANEL))
        self.pill.configure(text=text, text_color=color, fg_color=bg)

    def _indeterminate(self, on: bool):
        if on and not self._animating:
            self.bar.configure(mode="indeterminate", progress_color=T.BLUE)
            self.bar.start()
            self._animating = True
        elif not on and self._animating:
            self.bar.stop()
            self.bar.configure(mode="determinate", progress_color=T.ACCENT)
            self._animating = False

    def _cand_text(self) -> str:
        c = self.cand
        if not c:
            return ""
        return f"{fmt_mb(c.size)} · {c.quality} · {trunc(c.username, 24)}"

    def apply(self, ev: TrackEvent):
        kind = ev.kind
        if kind == "progress" and self.kind not in ("downloading", "progress"):
            kind = "progress"
        self.kind = kind
        self._set_pill(kind)
        if ev.candidate is not None:
            self.cand = ev.candidate

        if kind in ("searching", "found", "waiting"):
            self._indeterminate(True)
            text = ev.text if kind != "waiting" or not ev.candidate else \
                f"{fmt_mb(ev.candidate.size)} · {ev.candidate.quality} · {ev.text}"
            self.detail.configure(text=trunc(text, 110), fg=T.MUTED)
        elif kind == "downloading":
            self._indeterminate(False)
            self.bar.configure(progress_color=T.ACCENT)
            self.bar.set(0)
            self.pct.configure(text="0%")
            # ev.candidate is None while several sources are being speed-tested
            self.detail.configure(text=f"{self._cand_text()} · {ev.text}" if ev.candidate else ev.text,
                                  fg=T.MUTED)
        elif kind == "progress":
            self._indeterminate(False)
            frac = ev.done / ev.total if ev.total else 0
            self.bar.configure(progress_color=T.ACCENT)
            self.bar.set(frac)
            eta = f" · {fmt_eta((ev.total - ev.done) / ev.speed)} left" if ev.speed > 0 else ""
            self.pct.configure(text=f"{frac * 100:.0f}%")
            self.detail.configure(text=f"{self._cand_text()} · {ev.speed / 1_048_576:.2f} MB/s{eta}", fg=T.MUTED)
        elif kind == "retry":
            self._indeterminate(False)
            self.bar.set(0)
            self.pct.configure(text="")
            self.detail.configure(text=trunc(ev.text, 110), fg=T.AMBER)
        elif kind in ("done", "exists"):
            self._indeterminate(False)
            self.file = ev.file
            self.bar.configure(progress_color=T.GREEN)
            self.bar.set(1)
            self.pct.configure(text="100%" if kind == "done" else "")
            if kind == "done":
                speed = f" · avg {ev.speed / 1_048_576:.2f} MB/s" if ev.speed else ""
                self.detail.configure(text=f"{trunc(Path(ev.file).name, 60)} · {self._cand_text()}{speed}", fg=T.MUTED)
            else:
                self.detail.configure(text=trunc(ev.text, 110), fg=T.MUTED)
            self.btn.configure(text="Show")
        elif kind in ("not_found", "unavailable", "failed", "cancelled"):
            self._indeterminate(False)
            self.bar.configure(progress_color=T.BORDER)  # hide the dot an empty bar still draws
            self.bar.set(0)
            self.pct.configure(text="")
            color = {"failed": T.FAIL, "unavailable": T.AMBER}.get(kind, T.MUTED)
            self.reason = ev.text
            self.detail.configure(text=trunc(ev.text, 120), fg=color)
            self.btn.configure(text="Retry")
        self._update_switch()

    # ---- change source ------------------------------------------------------------------
    def set_sources(self, sources):
        self.sources = list(sources or [])
        self._update_switch()

    def _update_switch(self):
        if self.kind in ("downloading", "progress", "waiting") and self.sources:
            self.switch_btn.configure(text=f"Change source ({len(self.sources)})")
            self.switch_btn.grid()
        else:
            self.switch_btn.grid_remove()

    def build_sources_menu(self) -> tk.Menu:
        m = tk.Menu(self.frame, tearoff=0, bg=T.CARD, fg=T.TEXT, activebackground=T.ACCENT_BUTTON,
                    activeforeground="#ffffff", disabledforeground=T.MUTED, bd=0, font=(T.FONT, 10))
        started = self.kind == "progress" and self.bar.get() > 0
        m.add_command(label="Switch source" + ("  (this download restarts from 0%)" if started else ""),
                      state="disabled")
        m.add_separator()
        m.add_command(label="Next best source", command=lambda: self._switch(None))
        m.add_separator()
        shown = self.sources[:15]
        for c in shown:
            slot = "free slot" if c.has_free_slots else (f"queue {c.queue_size}" if c.queue_size else "busy")
            m.add_command(label=f"{fmt_mb(c.size):>9}   {c.quality}   ·   {trunc(c.username, 24)}   ·   {slot}",
                          command=lambda c=c: self._switch((c.username, c.path)))
        if len(self.sources) > len(shown):
            m.add_command(label=f"…and {len(self.sources) - len(shown)} more", state="disabled")
        return m

    def _show_sources(self):
        if not self.sources:
            return
        menu = self.build_sources_menu()
        x = self.switch_btn.winfo_rootx()
        y = self.switch_btn.winfo_rooty() + self.switch_btn.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _switch(self, target):
        self.app.engine.change_source(self.job.id, target)
        who = f" to {target[0]}" if target else ""
        self.detail.configure(text=f"Switching source{who}…", fg=T.AMBER)
        self.switch_btn.grid_remove()

    def reset(self, job: Job):
        self.job = job
        self.kind, self.file, self.cand, self.reason = "queued", "", None, ""
        self._set_pill("queued")
        self.bar.configure(progress_color=T.ACCENT)
        self.bar.set(0)
        self.pct.configure(text="")
        self.detail.configure(text="Waiting…", fg=T.MUTED)
        self.btn.configure(text="Cancel")
        self.set_sources([])

    def _action(self):
        if self.kind in ("done", "exists"):
            self.app.show_file(self.file)
        elif self.finished:
            self.app.retry_job(self)
        else:
            self.app.engine.cancel_job(self.job.id)
            self.detail.configure(text="Stopping…")

    def destroy(self):
        self._indeterminate(False)
        self.frame.destroy()

    def set_art(self, photo):
        self.art.configure(image=photo)


# ================================================================================== settings
class SettingsDialog(ctk.CTkToplevel):
    def __init__(self, app: "App", reason: str = ""):
        super().__init__(app, fg_color=T.BG)
        self.app = app
        self.title("Settings")
        self.resizable(False, False)
        self.transient(app)
        s = app.settings
        pad = {"padx": 18}

        def section(text, row):
            ctk.CTkLabel(self, text=text, text_color=T.TEXT, anchor="w",
                         font=ctk.CTkFont(family=T.FONT_DISPLAY, size=16, weight="bold")
                         ).grid(row=row, column=0, columnspan=3, sticky="w", pady=(16, 4), **pad)

        def field(label, row, value, hint="", width=200, show=None):
            ctk.CTkLabel(self, text=label, text_color=T.MUTED, anchor="w").grid(row=row, column=0, sticky="w", **pad)
            e = ctk.CTkEntry(self, width=width, fg_color=T.CARD, border_color=T.BORDER, text_color=T.TEXT, show=show)
            e.insert(0, str(value))
            e.grid(row=row, column=1, sticky="w", pady=4)
            if hint:
                ctk.CTkLabel(self, text=hint, text_color=T.FAINT, anchor="w",
                             font=ctk.CTkFont(family=T.FONT, size=11)).grid(row=row, column=2, sticky="w", padx=(10, 18))
            return e

        r = 0
        if reason:
            ctk.CTkLabel(self, text=reason, text_color=T.AMBER, anchor="w").grid(
                row=r, column=0, columnspan=3, sticky="w", pady=(14, 0), **pad)
            r += 1
        section("Soulseek account", r); r += 1
        user, pw = app.creds
        self.e_user = field("Username", r, user, "a new name is registered on first login"); r += 1
        self.e_pass = field("Password", r, pw, show="•"); r += 1
        self.remember = tk.BooleanVar(value=app.remember)
        ctk.CTkCheckBox(self, text="Remember on this PC (saved in .env)", variable=self.remember,
                        fg_color=T.ACCENT, hover_color=T.ACCENT_HOVER, border_color=T.FAINT,
                        text_color=T.MUTED).grid(row=r, column=1, columnspan=2, sticky="w", pady=4); r += 1

        section("Downloads", r); r += 1
        self.e_conc = field("Parallel downloads", r, s.concurrency, "tracks at the same time (1–8)", 80); r += 1
        self.e_attempts = field("People to try", r, s.max_attempts,
                                "per track, down to smaller FLAC/WAV · refusals don't count", 80); r += 1
        self.e_minspeed = field("Minimum speed", r, s.min_speed_kbps,
                                "KB/s · slower peers are swapped for the next file · 0 = off", 80); r += 1
        self.e_queue = field("Wait for busy peer", r, s.queue_timeout, "seconds before trying the next file", 80); r += 1
        self.e_dur = field("Max length difference", r, s.max_duration_diff, "seconds vs. SoundCloud / Spotify · 0 = off", 80); r += 1
        self.e_search = field("Search time", r, s.search_time, "seconds to collect results", 80); r += 1

        section("Network", r); r += 1
        self.e_port = field("Listening port", r, s.port, "also uses port + 1", 80); r += 1
        self.e_share = field("Share folder", r, s.share_dir, "", 300)
        ctk.CTkButton(self, text="Browse…", width=80, fg_color=T.CARD, hover_color=T.BORDER,
                      command=self._pick_share).grid(row=r, column=2, sticky="w", padx=(10, 18)); r += 1
        ctk.CTkLabel(self, text="Many Soulseek users only upload to people who share something.",
                     text_color=T.FAINT, font=ctk.CTkFont(family=T.FONT, size=11)).grid(
            row=r, column=1, columnspan=2, sticky="w"); r += 1

        section("Spotify", r); r += 1
        self.e_spotify = field("Client ID", r, s.spotify_client_id, "", 300)
        ctk.CTkButton(self, text="Setup help…", width=100, fg_color=T.CARD, hover_color=T.BORDER,
                      command=self._spotify_help).grid(row=r, column=2, sticky="w", padx=(10, 18)); r += 1
        logged_in = bool(s.spotify_client_id) and app.spotify_client().logged_in
        sp_row = ctk.CTkFrame(self, fg_color="transparent")
        sp_row.grid(row=r, column=1, columnspan=2, sticky="w"); r += 1
        self.sp_state = ctk.CTkLabel(sp_row, text="Logged in to Spotify" if logged_in else
                                     "Not logged in yet: click Spotify ▾ in the main window",
                                     text_color=T.ACCENT if logged_in else T.FAINT,
                                     font=ctk.CTkFont(family=T.FONT, size=11))
        self.sp_state.pack(side="left")
        if logged_in:
            ctk.CTkButton(sp_row, text="Disconnect", width=90, height=24, fg_color="transparent",
                          border_width=1, border_color=T.BORDER, hover_color=T.CARD, text_color=T.MUTED,
                          command=self._spotify_logout).pack(side="left", padx=10)

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.grid(row=r, column=0, columnspan=3, sticky="e", padx=18, pady=18)
        ctk.CTkButton(btns, text="Cancel", width=90, fg_color=T.CARD, hover_color=T.BORDER,
                      command=self.destroy).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Save", width=110, fg_color=T.ACCENT_BUTTON, hover_color=T.ACCENT_HOVER,
                      command=self._save).pack(side="left")

        self.bind("<Return>", lambda e: self._save())
        self.bind("<Escape>", lambda e: self.destroy())
        self.after(150, self._focus)

    def _focus(self):
        try:
            self.grab_set()
            self.lift()
            (self.e_pass if self.e_user.get() else self.e_user).focus_set()
        except tk.TclError:
            pass

    def _pick_share(self):
        d = filedialog.askdirectory(parent=self, title="Folder to share on Soulseek")
        if d:
            self.e_share.delete(0, "end")
            self.e_share.insert(0, d)

    def _spotify_help(self):
        self.destroy()
        SpotifySetupDialog(self.app)

    def _spotify_logout(self):
        self.app.spotify_client().logout()
        self.sp_state.configure(text="Disconnected from Spotify", text_color=T.MUTED)

    @staticmethod
    def _int(entry, default, lo, hi):
        try:
            return max(lo, min(hi, int(float(entry.get().strip()))))
        except ValueError:
            return default

    def _save(self):
        s = self.app.settings
        s.concurrency = self._int(self.e_conc, s.concurrency, 1, 8)
        s.max_attempts = self._int(self.e_attempts, s.max_attempts, 1, 25)
        s.min_speed_kbps = self._int(self.e_minspeed, s.min_speed_kbps, 0, 100_000)
        s.queue_timeout = self._int(self.e_queue, s.queue_timeout, 10, 3600)
        s.max_duration_diff = self._int(self.e_dur, s.max_duration_diff, 0, 600)
        s.search_time = self._int(self.e_search, s.search_time, 3, 60)
        s.port = self._int(self.e_port, s.port, 1024, 65534)
        s.share_dir = self.e_share.get().strip()
        raw = self.e_spotify.get().strip()
        cid = (extract_client_id(raw) or "") if raw else ""     # tolerant of spaces / extra text
        if raw and not cid:
            messagebox.showwarning("Settings", "The Spotify Client ID should be 32 letters and numbers "
                                   "(from your app on developer.spotify.com). It wasn't changed.", parent=self)
        else:
            self.app.set_spotify_client_id(cid)
        save_settings(s)
        user, pw = self.e_user.get().strip(), self.e_pass.get()
        self.app.creds = (user, pw)
        self.app.remember = self.remember.get()
        try:
            if self.app.remember and user and pw:
                save_credentials(user, pw)
            elif not self.app.remember:
                forget_credentials()
        except OSError as exc:
            messagebox.showwarning("Settings", f"Couldn't write .env: {exc}", parent=self)
        self.app.set_status("Settings saved")
        self.destroy()
        self.app.connect_now(quiet=True)   # log in (again) with the saved account


# ===================================================================================== app
class App(ctk.CTk):
    def __init__(self, splash: bool = True):
        ctk.set_appearance_mode("dark")
        super().__init__(fg_color=T.BG, className="SC2SS")   # className: Linux app launcher icon
        self.withdraw()
        T.setup_fonts(self)
        editing.install(self)       # Ctrl+V in any keyboard layout + right-click Paste
        self._closing = False
        self.title("SC2SS — SoundCloud → Soulseek")
        self.minsize(1000, 680)
        self.report_callback_exception = self._on_tk_error

        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.engine = Engine(self.events.put)
        self.settings: GuiSettings = load_settings()
        self.creds = load_credentials()
        self.remember = bool(self.creds[0] and self.creds[1])

        self.scale = ctk.ScalingTracker.get_widget_scaling(self)
        self.art_px = int(ART * self.scale)
        self._placeholder = ImageTk.PhotoImage(T.placeholder_art(self.art_px))
        self._art_cache: dict[str, ImageTk.PhotoImage] = {}
        self._art_pending: set[str] = set()
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="artwork")

        self.track_rows: list[TrackRow] = []
        self._track_keys: set[str] = set()
        self._last_clicked: TrackRow | None = None
        self.playlist_title = ""
        self._load_gen = 0
        self.job_rows: dict[int, JobRow] = {}
        self._active_keys: set = set()
        self._job_seq = itertools.count(1)
        self._status_after = None
        self._sp_client: sp.SpotifyClient | None = None
        self._sp_busy = False
        self.missed = MissedTracks()                  # tracks not downloaded, across sessions
        self.missed_win: MissedWindow | None = None

        self._icon = ImageTk.PhotoImage(T.app_icon(64))
        self.iconphoto(True, self._icon)
        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_after = self.after(60, self._poll)

        self.splash = Splash(self, on_done=self.reveal, version=f"v{__version__}") if splash else None
        if not splash:
            self.after(10, self.reveal)

    # ---------------------------------------------------------------- layout
    def _font(self, size, weight="normal", family=None):
        return ctk.CTkFont(family=family or T.FONT, size=size, weight=weight)

    def _ghost(self, parent, text, cmd, width=90):
        return ctk.CTkButton(parent, text=text, width=width, height=30, corner_radius=8,
                             fg_color="transparent", border_width=1, border_color=T.BORDER,
                             hover_color=T.CARD, text_color=T.MUTED, font=self._font(12), command=cmd)

    def _primary(self, parent, text, cmd, width=110, height=36):
        return ctk.CTkButton(parent, text=text, width=width, height=height, corner_radius=10,
                             fg_color=T.ACCENT_BUTTON, hover_color=T.ACCENT_HOVER, text_color="#ffffff",
                             font=self._font(13, "bold"), command=cmd)

    def _build(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=3)
        self.grid_rowconfigure(4, weight=2)

        # header ---------------------------------------------------------------------------
        hdr = ctk.CTkFrame(self, fg_color="transparent")
        hdr.grid(row=0, column=0, sticky="ew", padx=22, pady=(16, 4))
        self._logo = ctk.CTkImage(T.app_icon(160), size=(40, 40))
        ctk.CTkLabel(hdr, image=self._logo, text="").pack(side="left")
        ctk.CTkLabel(hdr, text="SC2SS", text_color=T.TEXT,
                     font=self._font(26, "bold", T.FONT_DISPLAY)).pack(side="left", padx=(8, 0))
        ctk.CTkLabel(hdr, text="SoundCloud  →  Soulseek   ·   made by Dextro Lab",
                     text_color=T.MUTED, font=self._font(13)).pack(side="left", padx=14, pady=(5, 0))
        self._ghost(hdr, "⚙  Settings", self.open_settings, 110).pack(side="right")
        self.missed_btn = self._ghost(hdr, "Not downloaded", self.open_missed, 150)
        self.missed_btn.pack(side="right", padx=(0, 8))
        self._update_missed_btn()
        self.conn_label = ctk.CTkLabel(hdr, text="●  Offline", text_color=T.FAINT, font=self._font(12))
        self.conn_label.pack(side="right", padx=14)
        self._conn_state = "offline"
        self.conn_label.bind("<Button-1>", lambda e: self._click_connection())

        # url bar --------------------------------------------------------------------------
        bar = ctk.CTkFrame(self, fg_color=T.PANEL, corner_radius=14)
        bar.grid(row=1, column=0, sticky="ew", padx=20, pady=6)
        bar.grid_columnconfigure(0, weight=1)
        self.url_entry = ctk.CTkEntry(bar, height=40, corner_radius=10, border_width=1,
                                      border_color=T.BORDER, fg_color=T.CARD, text_color=T.TEXT,
                                      placeholder_text="Paste a SoundCloud or Spotify playlist link…",
                                      placeholder_text_color=T.FAINT, font=self._font(14))
        self.url_entry.grid(row=0, column=0, sticky="ew", padx=(12, 8), pady=12)
        if self.settings.last_url:
            self.url_entry.insert(0, self.settings.last_url)
        self.url_entry.bind("<Return>", lambda e: self.load_source())
        self.load_btn = self._primary(bar, "Load", self.load_source, 96, 40)
        self.load_btn.grid(row=0, column=1, padx=(0, 8))
        self.spotify_btn = self._ghost(bar, "Spotify ▾", self.open_spotify, 96)
        self.spotify_btn.grid(row=0, column=2, padx=(0, 8))
        self._ghost(bar, "Open .txt…", self.open_text_file, 100).grid(row=0, column=3, padx=(0, 12))

        # playlist panel ---------------------------------------------------------------------
        pl = ctk.CTkFrame(self, fg_color=T.PANEL, corner_radius=14)
        pl.grid(row=2, column=0, sticky="nsew", padx=20, pady=6)
        pl.grid_columnconfigure(0, weight=1)
        pl.grid_rowconfigure(2, weight=1)
        head = ctk.CTkFrame(pl, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 2))
        self.pl_title = ctk.CTkLabel(head, text="No playlist loaded", text_color=T.TEXT,
                                     font=self._font(17, "bold", T.FONT_DISPLAY))
        self.pl_title.pack(side="left")
        self.pl_count = ctk.CTkLabel(head, text="", text_color=T.MUTED, font=self._font(12))
        self.pl_count.pack(side="left", padx=12, pady=(3, 0))
        self._ghost(head, "Invert", self.invert_selection, 70).pack(side="right")
        self._ghost(head, "None", lambda: self.select_all(False), 64).pack(side="right", padx=6)
        self._ghost(head, "Select all", lambda: self.select_all(True), 90).pack(side="right")
        self.sel_label = ctk.CTkLabel(head, text="", text_color=T.MUTED, font=self._font(12))
        self.sel_label.pack(side="right", padx=12)
        self.pl_progress = ctk.CTkProgressBar(pl, mode="indeterminate", height=3, corner_radius=2,
                                              fg_color=T.PANEL, progress_color=T.ACCENT)
        self.pl_progress.grid(row=1, column=0, sticky="ew", padx=16, pady=(4, 2))
        self.pl_progress.grid_remove()
        self.track_list = ctk.CTkScrollableFrame(pl, fg_color="transparent", corner_radius=0, height=80,
                                                 scrollbar_button_color=T.BORDER,
                                                 scrollbar_button_hover_color=T.FAINT)
        self.track_list.grid(row=2, column=0, sticky="nsew", padx=(10, 4), pady=(2, 10))
        self.track_list.grid_columnconfigure(0, weight=1)
        self.pl_empty = ctk.CTkLabel(self.track_list, text_color=T.FAINT, font=self._font(13), justify="center",
                                     text="Paste a SoundCloud or Spotify link above and press Load, "
                                          "or click Spotify ▾ for your Liked Songs.\n"
                                          "Tick the tracks you want (shift-click selects a range), then Download.")
        self.pl_empty.grid(row=0, column=0, pady=60)

        # action bar -------------------------------------------------------------------------
        act = ctk.CTkFrame(self, fg_color=T.PANEL, corner_radius=14)
        act.grid(row=3, column=0, sticky="ew", padx=20, pady=6)
        act.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(act, text="Save to", text_color=T.MUTED, font=self._font(13)).grid(
            row=0, column=0, padx=(16, 8), pady=12)
        self.dest_var = tk.StringVar(value=self.settings.dest_dir)
        ctk.CTkEntry(act, textvariable=self.dest_var, height=36, corner_radius=10, border_width=1,
                     border_color=T.BORDER, fg_color=T.CARD, text_color=T.TEXT, font=self._font(13)
                     ).grid(row=0, column=1, sticky="ew", pady=12)
        self._ghost(act, "Browse…", self.choose_destination, 90).grid(row=0, column=2, padx=8)
        self.subfolder_var = tk.BooleanVar(value=self.settings.playlist_subfolder)
        self.flac_var = tk.BooleanVar(value=self.settings.flac)
        self.wav_var = tk.BooleanVar(value=self.settings.wav)
        for col, (text, var) in enumerate([("Playlist subfolder", self.subfolder_var),
                                           ("FLAC", self.flac_var), ("WAV", self.wav_var)], start=3):
            ctk.CTkCheckBox(act, text=text, variable=var, width=20, checkbox_width=18, checkbox_height=18,
                            corner_radius=4, border_width=2, fg_color=T.ACCENT, hover_color=T.ACCENT_HOVER,
                            border_color=T.FAINT, text_color=T.MUTED, font=self._font(12)
                            ).grid(row=0, column=col, padx=8)
        self.dl_btn = self._primary(act, "↓  Download selected", self.download_selected, 230, 40)
        self.dl_btn.grid(row=0, column=6, padx=(10, 14))

        # downloads panel --------------------------------------------------------------------
        dl = ctk.CTkFrame(self, fg_color=T.PANEL, corner_radius=14)
        dl.grid(row=4, column=0, sticky="nsew", padx=20, pady=(6, 4))
        dl.grid_columnconfigure(0, weight=1)
        dl.grid_rowconfigure(2, weight=1)
        dhead = ctk.CTkFrame(dl, fg_color="transparent")
        dhead.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 2))
        ctk.CTkLabel(dhead, text="Downloads", text_color=T.TEXT,
                     font=self._font(17, "bold", T.FONT_DISPLAY)).pack(side="left")
        # filter tabs (own row): All / Downloading / Finished / Unavailable / Not on Soulseek
        tabs = ctk.CTkFrame(dl, fg_color="transparent")
        tabs.grid(row=1, column=0, sticky="w", padx=16, pady=(4, 2))
        self.dl_filter = "all"
        self._tabs_state = None
        self.filter_btns: dict[str, ctk.CTkButton] = {}
        for key, label in self.FILTER_LABELS.items():
            b = ctk.CTkButton(tabs, text=label, width=56, height=28, corner_radius=8, border_width=1,
                              font=self._font(12), command=lambda k=key: self.set_filter(k))
            b.pack(side="left", padx=(0, 6))
            self.filter_btns[key] = b
        stop = ctk.CTkButton(dhead, text="■  Stop all", width=96, height=30, corner_radius=8,
                             fg_color="transparent", border_width=1, border_color=T.DANGER_DEEP,
                             hover_color=T.DANGER_DEEP, text_color=T.FAIL, font=self._font(12),
                             command=self.stop_all)
        stop.pack(side="right")
        self.stop_btn = stop
        self.clear_btn = self._ghost(dhead, "Clear finished & failed", self.clear_view, 120)
        self.clear_btn.pack(side="right", padx=6)
        self.retry_all_btn = self._ghost(dhead, "↻  Retry all", self.retry_all_failed, 96)
        self._ghost(dhead, "Open folder", self.open_destination, 100).pack(side="right")
        self.job_list = ctk.CTkScrollableFrame(dl, fg_color="transparent", corner_radius=0, height=80,
                                               scrollbar_button_color=T.BORDER,
                                               scrollbar_button_hover_color=T.FAINT)
        self.job_list.grid(row=2, column=0, sticky="nsew", padx=(10, 4), pady=(2, 10))
        self.job_list.grid_columnconfigure(0, weight=1)
        self.dl_empty = ctk.CTkLabel(self.job_list, text="Nothing downloading yet.",
                                     text_color=T.FAINT, font=self._font(13))
        self.dl_empty.grid(row=0, column=0, pady=36)

        # status bar -------------------------------------------------------------------------
        sb = ctk.CTkFrame(self, fg_color="transparent", height=24)
        sb.grid(row=5, column=0, sticky="ew", padx=24, pady=(0, 8))
        self.status_label = ctk.CTkLabel(sb, text="", text_color=T.MUTED, font=self._font(12), anchor="w")
        self.status_label.pack(side="left")
        ctk.CTkLabel(sb, text=f"v{__version__}", text_color=T.FAINT, font=self._font(11)).pack(side="right")
        self._update_selection_ui()
        self._update_summary()      # style the filter tabs now, not only after the first download

    def reveal(self):
        w, h = int(1180 * self.scale), int(860 * self.scale)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(w, sw - 40), min(h, sh - 80)
        self.geometry(f"{int(w / self.scale)}x{int(h / self.scale)}+{(sw - w) // 2}+{max(0, (sh - h) // 2 - 20)}")
        self.deiconify()
        self.lift()
        self.focus_force()
        self.after(300, lambda: self.connect_now(quiet=True))   # log in right away, like SoulseekQt
        if not self.creds[0]:
            self.set_status("Tip: open Settings to enter your Soulseek account.", sticky=True)
        elif IS_CHROMEOS and not chromeos_downloads():
            self.set_status("Tip: in the Files app, right-click Downloads → Share with Linux, "
                            "then restart SC2SS to save music straight into Downloads.", sticky=True)

    # ---------------------------------------------------------------- small helpers
    def set_status(self, text: str, sticky: bool = False, color: str = T.MUTED):
        self.status_label.configure(text=text, text_color=color)
        if self._status_after:
            self.after_cancel(self._status_after)
            self._status_after = None
        if not sticky:
            self._status_after = self.after(7000, lambda: self.status_label.configure(text=""))

    def art_for(self, url: str):
        if url and url in self._art_cache:
            return self._art_cache[url]
        if url and url not in self._art_pending:
            self._art_pending.add(url)
            self._pool.submit(self._fetch_art, url)
        return self._placeholder

    def _fetch_art(self, url: str):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = resp.read(3_000_000)
            img = ImageOps.fit(Image.open(io.BytesIO(data)).convert("RGB"), (self.art_px, self.art_px),
                               Image.LANCZOS)
            self.events.put(("art", url, T.rounded(img, max(4, self.art_px // 7))))
        except Exception:
            self.events.put(("art", url, None))

    # ---------------------------------------------------------------- playlist
    def open_text_file(self):
        path = filedialog.askopenfilename(parent=self, title="Track list (one 'Artist - Title' per line)",
                                          filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if path:
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, path)
            self.load_source()

    def load_source(self):
        src = self.url_entry.get().strip().strip('"')
        if not src:
            self.set_status("Paste a SoundCloud or Spotify link first, or click Spotify.", color=T.AMBER)
            return
        is_file = Path(src).is_file()
        if sp.is_spotify_link(src):
            if not sp.parse_link(src):
                self.set_status("That Spotify link isn't a playlist or your Liked Songs. "
                                "Click Spotify to pick one.", color=T.AMBER)
                return
            if not self.settings.spotify_client_id:
                SpotifySetupDialog(self, on_saved=self.load_source)
                return
            if self._sp_busy:
                self.set_status("Finish the Spotify login in your browser first.", color=T.AMBER)
                return
        elif not is_file and "soundcloud.com" not in src and "snd.sc" not in src:
            self.set_status("That doesn't look like a SoundCloud or Spotify link, or a .txt file.",
                            color=T.AMBER)
            return
        self._load_gen += 1
        gen = self._load_gen
        self._clear_tracks()
        self.pl_title.configure(text="Loading…")
        self.pl_count.configure(text="")
        self.pl_progress.grid()
        self.pl_progress.start()
        self.load_btn.configure(state="disabled")
        self.settings.last_url = "" if is_file else src
        save_settings(self.settings)
        threading.Thread(target=self._load_worker, args=(src, is_file, gen), daemon=True).start()

    def _load_worker(self, src: str, is_file: bool, gen: int):
        post = self.events.put
        try:
            if is_file:
                lines = Path(src).read_text(encoding="utf-8-sig").splitlines()
                tracks = [t for t in (parse_plain_line(x) for x in lines) if t]
                post(("pl_start", gen, Path(src).stem, len(tracks)))
                for i, t in enumerate(tracks, 1):
                    post(("pl_track", gen, i, len(tracks), t))
            elif sp.is_spotify_link(src):
                self._load_spotify(src, gen)
            else:
                from ..soundcloud import fetch_playlist
                fetch_playlist(src, log=lambda m: log.info(m),
                               on_playlist=lambda title, n: post(("pl_start", gen, title, n)),
                               on_track=lambda i, n, t: post(("pl_track", gen, i, n, t)),
                               should_stop=lambda: gen != self._load_gen)
            post(("pl_done", gen, None))
        except Exception as exc:
            log.exception("loading %s failed", src)
            post(("pl_done", gen, str(exc).splitlines()[0][:200] or exc.__class__.__name__))

    # ---------------------------------------------------------------- Spotify
    def spotify_client(self) -> sp.SpotifyClient:
        cid = self.settings.spotify_client_id
        if self._sp_client is None or self._sp_client.client_id != cid:
            self._sp_client = sp.SpotifyClient(cid, SPOTIFY_TOKEN_FILE)
        return self._sp_client

    def set_spotify_client_id(self, cid: str):
        if cid != self.settings.spotify_client_id:
            self.settings.spotify_client_id = cid
            save_settings(self.settings)
            self._sp_client = None

    def _sp_call(self, fn):
        """Run fn(client) in a worker thread, logging in first (in the browser) when needed."""
        client = self.spotify_client()
        for attempt in (1, 2):
            if not client.logged_in:
                self.events.put(("sp_status", "Log in to Spotify in the browser window that just opened…"))
                self._sp_busy = True
                try:
                    client.login()
                finally:
                    self._sp_busy = False
                self.events.put(("sp_status", "Connected to Spotify"))
            try:
                return fn(client)
            except sp.NeedLogin:
                if attempt == 2:
                    raise
        return None

    def open_spotify(self):
        if not self.settings.spotify_client_id:
            SpotifySetupDialog(self, on_saved=self.open_spotify)
            return
        if self._sp_busy:
            self.set_status("Waiting for the Spotify login in your browser…", sticky=True, color=T.AMBER)
            return
        self.spotify_btn.configure(state="disabled", text="Spotify…")
        self.set_status("Getting your Spotify playlists…", sticky=True)

        def work():
            try:
                liked, playlists = self._sp_call(lambda c: (c.liked_count(), c.playlists()))
                self.events.put(("sp_menu", liked, playlists))
            except Exception as exc:
                log.warning("spotify: %s", exc)
                self.events.put(("sp_error", str(exc) or exc.__class__.__name__))
        threading.Thread(target=work, daemon=True, name="spotify").start()

    def _show_spotify_menu(self, liked: int, playlists: list):
        def pick(kind, pid, name):
            link = sp.LIKED_URL if kind == "liked" else sp.playlist_link(pid)
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, link)
            self.load_source()

        def disconnect():
            self.spotify_client().logout()
            self.set_status("Disconnected from Spotify. Click Spotify to log in again.")
        menu = playlist_menu(self, liked, playlists, pick, disconnect)
        menu.update_idletasks()
        b = self.spotify_btn
        x = b.winfo_rootx() + b.winfo_width() - menu.winfo_reqwidth()   # right-aligned under the button
        menu.tk_popup(max(0, x), b.winfo_rooty() + b.winfo_height() + 2)

    def _load_spotify(self, src: str, gen: int):
        """Worker thread: Liked Songs or one of your playlists -> the track list."""
        kind, pid = sp.parse_link(src)
        post = self.events.put

        def run(client: sp.SpotifyClient):
            if kind == "liked":
                title = "Liked Songs (Spotify)"
                fetch = lambda **kw: client.liked_tracks(**kw)
            else:
                title = client.playlist_name(pid)
                fetch = lambda **kw: client.playlist_tracks(pid, **kw)
            fetch(on_total=lambda n: post(("pl_start", gen, title, n)),
                  on_track=lambda i, n, t: post(("pl_track", gen, i, n, t)),
                  should_stop=lambda: gen != self._load_gen)
        self._sp_call(run)

    def _clear_tracks(self):
        for row in self.track_rows:
            row.frame.destroy()
        self.track_rows.clear()
        self._track_keys.clear()
        self._last_clicked = None
        self.pl_empty.grid_remove()
        self._update_selection_ui()

    def _add_track(self, track: Track):
        key = fold(track.display)
        if key in self._track_keys:
            return
        self._track_keys.add(key)
        if not self.track_rows:
            self.pl_empty.grid_remove()
        self.track_rows.append(TrackRow(self, self.track_list, len(self.track_rows) + 1, track))
        self._update_selection_ui()

    def on_row_toggled(self, row: TrackRow, shift: bool):
        if shift and self._last_clicked is not None and self._last_clicked in self.track_rows:
            a, b = sorted((self.track_rows.index(self._last_clicked), self.track_rows.index(row)))
            for r in self.track_rows[a:b + 1]:
                r.set_checked(row.var.get())
        row.refresh()
        self._last_clicked = row
        self._update_selection_ui()

    def select_all(self, value: bool):
        for r in self.track_rows:
            r.set_checked(value)
        self._update_selection_ui()

    def invert_selection(self):
        for r in self.track_rows:
            r.set_checked(not r.var.get())
        self._update_selection_ui()

    def _update_selection_ui(self):
        n = sum(1 for r in self.track_rows if r.var.get())
        total = len(self.track_rows)
        self.sel_label.configure(text=f"{n} of {total} selected" if total else "")
        self.dl_btn.configure(text=f"↓  Download selected ({n})" if n else "↓  Download selected")

    # ---------------------------------------------------------------- downloads
    def choose_destination(self):
        d = filedialog.askdirectory(parent=self, title="Where should downloads go?",
                                    initialdir=self.dest_var.get() or str(default_downloads()))
        if d:
            self.dest_var.set(os.path.normpath(d))
            self._remember_options()

    def open_destination(self):
        p = Path(self.dest_var.get())
        if self.subfolder_var.get() and self.playlist_title and (p / safe_filename(self.playlist_title)).exists():
            p = p / safe_filename(self.playlist_title)
        p.mkdir(parents=True, exist_ok=True)
        open_folder(p, self.notify)

    def show_file(self, path: str):
        reveal_file(path, self.notify)

    def notify(self, text: str, copy: str = ""):
        """Safe from any thread: a status-bar message, optionally copying a path to the clipboard."""
        self.events.put(("note", text, copy))

    def _remember_options(self):
        s = self.settings
        s.dest_dir = self.dest_var.get().strip()
        s.playlist_subfolder = self.subfolder_var.get()
        s.flac, s.wav = self.flac_var.get(), self.wav_var.get()
        save_settings(s)

    def _run_config(self) -> RunConfig | None:
        formats = tuple(f for f, v in (("flac", self.flac_var.get()), ("wav", self.wav_var.get())) if v)
        if not formats:
            messagebox.showinfo("Formats", "Tick FLAC and/or WAV.", parent=self)
            return None
        user, pw = self.creds
        if not user or not pw:
            self.open_settings("Enter your Soulseek account to start downloading.")
            return None
        dest_root = Path(self.dest_var.get().strip() or default_downloads()).expanduser()
        try:
            dest_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Destination", f"Can't use this folder:\n{exc}", parent=self)
            return None
        s = self.settings
        opts = Options(out_dir=dest_root,
                       match=MatchOptions(formats=formats, max_duration_diff=float(s.max_duration_diff)),
                       search_time=float(s.search_time), queue_timeout=float(s.queue_timeout),
                       concurrency=s.concurrency, max_attempts=s.max_attempts,
                       min_speed=s.min_speed_kbps * 1024.0,
                       progress_every=1.0, log_progress=False)
        return RunConfig(user, pw, s.port, (s.share_dir,) if s.share_dir else (), opts)

    def _dest_dir(self, root: Path, playlist: str) -> Path:
        if self.subfolder_var.get() and playlist:
            return root / safe_filename(playlist)
        return root

    def _enqueue(self, items: list[tuple[Track, Path, str, "JobRow | None"]], cfg: RunConfig,
                 show: bool = True) -> int:
        """Start downloads. items: (track, folder, playlist name, row to reuse). A track already
        in the list as finished/failed reuses its row instead of getting a second one."""
        jobs = []
        for track, dest, playlist, row in items:
            key = (fold(track.display), str(dest).lower())
            if key in self._active_keys:
                continue
            if row is None:
                row = next((r for r in self.job_rows.values() if r.key == key and r.finished), None)
            job = Job(next(self._job_seq), track, dest)
            if row is None:
                row = JobRow(self, self.job_list, job, key, playlist)
            else:
                self.job_rows.pop(row.job.id, None)
                row.reset(job)
                row.playlist = playlist or row.playlist
            self.job_rows[job.id] = row
            self._active_keys.add(key)
            self._place_row(row)
            jobs.append(job)
        if jobs:
            self.engine.start_jobs(jobs, cfg)
        if jobs and show and self.dl_filter in ("finished", "unavailable", "missing"):
            self.set_filter("active")   # show the new downloads
        else:
            self._update_summary()
        return len(jobs)

    def download_selected(self):
        rows = [r for r in self.track_rows if r.var.get()]
        if not rows:
            self.set_status("Tick at least one track first.", color=T.AMBER)
            return
        cfg = self._run_config()
        if not cfg:
            return
        self._remember_options()
        dest = self._dest_dir(cfg.opts.out_dir, self.playlist_title)
        n = self._enqueue([(r.track, dest, self.playlist_title, None) for r in rows], cfg)
        if not n:
            self.set_status("Those tracks are already in the download list.")
            return
        self.set_status(f"Added {n} track(s) → {dest}")

    def download_missed(self, entries: list[MissedTrack]) -> int | None:
        """From the Not downloaded window: try these again, each into its playlist's folder under
        the current Save to. None if the download can't start (no account / format)."""
        cfg = self._run_config()
        if not cfg:
            return None
        self._remember_options()
        root = cfg.opts.out_dir
        n = self._enqueue([(e.track, self._dest_dir(root, e.playlist), e.playlist, None)
                           for e in entries], cfg)
        if n:
            self.set_status(f"Trying {n} track(s) from the Not downloaded list again…")
        return n

    def _restart(self, rows: list[JobRow]) -> int:
        cfg = self._run_config()
        if not cfg:
            return 0
        return self._enqueue([(r.job.track, r.job.dest_dir, r.playlist, r) for r in rows], cfg, show=False)

    def retry_job(self, row: JobRow):
        self._restart([row])

    def retry_all_failed(self):
        """Retry everything in the current tab (Unavailable or Not on Soulseek): people come and go."""
        tab = self.dl_filter if self.dl_filter in ("unavailable", "missing") else None
        n = self._restart([r for r in self.job_rows.values()
                           if r.category == tab or (tab is None and r.category in ("unavailable", "missing"))])
        if n:
            self.set_status(f"Retrying {n} track(s)…")

    def stop_all(self):
        self.engine.cancel_all()
        self.set_status("Stopping all downloads…")

    # ---- downloads filter ---------------------------------------------------------------
    FILTER_LABELS = {"all": "All", "active": "Downloading", "finished": "Finished",
                     "unavailable": "Unavailable at the moment", "missing": "Not on Soulseek"}
    EMPTY_TEXT = {"all": "Nothing downloading yet.", "active": "Nothing downloading right now.",
                  "finished": "No finished downloads yet.",
                  "unavailable": "Nothing here: tracks that are on Soulseek but can't be downloaded at "
                                 "the moment (busy, refused, only MP3…) show up here.",
                  "missing": "Nothing here: tracks that aren't on Soulseek at all show up here."}
    CLEAR_TEXT = {"all": "Clear finished", "active": "Clear", "finished": "Clear finished",
                  "unavailable": "Clear unavailable", "missing": "Clear not on Soulseek"}
    TAB_ALERT = {"unavailable": T.AMBER, "missing": T.MUTED}   # count color when not selected

    def set_filter(self, key: str):
        self.dl_filter = key
        for row in self.job_rows.values():
            self._place_row(row)
        try:
            self.job_list._parent_canvas.yview_moveto(0)
        except Exception:
            pass
        self._update_summary()

    def _shown(self, row: JobRow) -> bool:
        return self.dl_filter == "all" or row.category == self.dl_filter

    def _place_row(self, row: JobRow):
        if self._shown(row):
            row.frame.grid()
        else:
            row.frame.grid_remove()

    def clear_view(self):
        """Remove finished/failed rows in the current tab (running downloads stay)."""
        for jid, row in list(self.job_rows.items()):
            if row.finished and self._shown(row):
                row.destroy()
                del self.job_rows[jid]
        self._update_summary()

    def _update_summary(self):
        rows = list(self.job_rows.values())
        counts = {"all": len(rows), "active": 0, "finished": 0, "unavailable": 0, "missing": 0}
        for r in rows:
            counts[r.category] += 1
        f = self.dl_filter
        clearable = any(r.finished and self._shown(r) for r in rows)
        state = (f, tuple(counts.values()), clearable)
        if state == self._tabs_state:
            return
        self._tabs_state = state
        for key, b in self.filter_btns.items():
            sel, n = key == f, counts[key]
            text_color = "#ffffff" if sel else (self.TAB_ALERT.get(key, T.MUTED) if n else T.MUTED)
            b.configure(text=f"{self.FILTER_LABELS[key]}  {n}" if n else self.FILTER_LABELS[key],
                        fg_color=T.ACCENT_BUTTON if sel else "transparent",
                        border_color=T.ACCENT_BUTTON if sel else T.BORDER,
                        hover_color=T.ACCENT_HOVER if sel else T.CARD, text_color=text_color)
        if f == "active":  # running downloads can't be cleared, so no button here
            self.clear_btn.pack_forget()
        else:
            self.clear_btn.configure(text=self.CLEAR_TEXT[f], state="normal" if clearable else "disabled")
            self.clear_btn.pack(side="right", padx=6, after=self.stop_btn)
        if f in ("unavailable", "missing") and counts[f]:
            self.retry_all_btn.pack(side="right", padx=(6, 0), after=self.clear_btn)
        else:
            self.retry_all_btn.pack_forget()
        if any(self._shown(r) for r in rows):
            self.dl_empty.grid_remove()
        else:
            self.dl_empty.configure(text=self.EMPTY_TEXT[f])
            self.dl_empty.grid()

    # ---------------------------------------------------------------- not downloaded list
    def _remember_result(self, row: JobRow, status: str):
        """Keep the Not downloaded list (all sessions) up to date as each download ends."""
        try:
            if status in GOT_IT:
                changed = self.missed.resolve(row.job.track)
            elif status in MISSED and row.reason != NOT_LOGGED_IN:   # a login problem isn't the track's
                changed = self.missed.record(row.job.track, status, row.reason, row.playlist)
            else:
                return                                                 # stopped by you
        except (OSError, ValueError) as exc:
            log.warning("couldn't update %s: %s", self.missed.path.name, exc)
            return
        if changed:
            self.on_missed_changed()

    def on_missed_changed(self):
        self._update_missed_btn()
        if self.missed_win is not None:
            try:
                self.missed_win.refresh()
            except tk.TclError:
                self.missed_win = None

    def _update_missed_btn(self):
        n = len(self.missed)
        self.missed_btn.configure(text=f"Not downloaded  {n}" if n else "Not downloaded",
                                  text_color=T.AMBER if n else T.MUTED)

    def open_missed(self):
        win = self.missed_win
        if win is not None and win.winfo_exists():
            win.refresh()
            win.show()
            return
        self.missed_win = MissedWindow(self)
        self._update_missed_btn()   # the command line may have added some since the app started

    # ---------------------------------------------------------------- settings / events
    def open_settings(self, reason: str = ""):
        SettingsDialog(self, reason)

    def _poll(self):
        deadline = time.perf_counter() + 0.04
        try:
            while time.perf_counter() < deadline:
                self._handle(self.events.get_nowait())
        except queue.Empty:
            pass
        self._poll_after = self.after(50, self._poll)

    def _handle(self, msg: tuple):
        kind = msg[0]
        if kind == "job":
            row = self.job_rows.get(msg[1])
            if row and msg[2].kind == "sources":
                row.set_sources(msg[2].sources)
            elif row:
                before = row.category
                row.apply(msg[2])
                if row.category != before:   # e.g. Downloading -> Finished: move it between tabs
                    self._place_row(row)
                self._update_summary()
        elif kind in ("sp_menu", "sp_error"):
            self.spotify_btn.configure(state="normal", text="Spotify ▾")
            if kind == "sp_error":
                self.set_status(f"Spotify: {msg[1]}", sticky=True, color=T.FAIL)
            else:
                self.set_status("")
                self._show_spotify_menu(msg[1], msg[2])
        elif kind == "instance":            # another SC2SS was started
            if msg[1] == "quit":
                self._on_close()
            else:
                self.deiconify()
                self.lift()
                self.attributes("-topmost", True)
                self.after(400, lambda: self.attributes("-topmost", False))
                self.focus_force()
                self.set_status("SC2SS was already open, so here it is.")
        elif kind == "sp_status":
            self.set_status(msg[1], sticky=True)
        elif kind == "note":
            if msg[2]:
                self.clipboard_clear()
                self.clipboard_append(msg[2])
            self.set_status(msg[1], sticky=True)
        elif kind == "job_note":
            row = self.job_rows.get(msg[1])
            if row:
                row.detail.configure(text=msg[2], fg=T.MUTED)
        elif kind == "job_end":
            row = self.job_rows.get(msg[1])
            if row:
                self._active_keys.discard(row.key)
                self._remember_result(row, msg[2])
                self._update_summary()
        elif kind == "pl_track":
            if msg[1] == self._load_gen:
                self._add_track(msg[4])
                self.pl_count.configure(text=f"{msg[2]} / {msg[3]} loaded")
        elif kind == "pl_start":
            if msg[1] == self._load_gen:
                self.playlist_title = msg[2]
                self.pl_title.configure(text=trunc(msg[2], 60))
                self.pl_count.configure(text=f"{msg[3]} tracks")
        elif kind == "pl_done":
            if msg[1] == self._load_gen:
                self.pl_progress.stop()
                self.pl_progress.grid_remove()
                self.load_btn.configure(state="normal")
                n = len(self.track_rows)
                self.pl_count.configure(text=f"{n} track{'s' if n != 1 else ''}")
                if msg[2]:
                    self.pl_title.configure(text="Couldn't load playlist")
                    self.set_status(msg[2], sticky=True, color=T.FAIL)
                elif not n:
                    self.pl_title.configure(text="No tracks found")
        elif kind == "art":
            url, img = msg[1], msg[2]
            self._art_pending.discard(url)
            if img is None:
                return
            photo = ImageTk.PhotoImage(img)
            self._art_cache[url] = photo
            for r in self.track_rows:
                if r.track.artwork_url == url:
                    r.set_art(photo)
            for r in self.job_rows.values():
                if r.job.track.artwork_url == url:
                    r.set_art(photo)
            if self.missed_win is not None:
                self.missed_win.set_art(url, photo)
        elif kind == "conn":
            state, text = msg[1], msg[2]
            self._conn_state = state
            color = {"online": T.GREEN, "connecting": T.AMBER, "error": T.FAIL,
                     "warning": T.AMBER, "offline": T.AMBER}.get(state, T.FAINT)
            short = text
            if state == "error" and text.startswith("Logged out"):
                short = "Logged out (account used elsewhere) · click to reconnect"
            elif state == "error":
                short = "Not connected · click to reconnect"
            elif state == "warning":
                short = "Searches return nothing · click to reconnect"
            self.conn_label.configure(text=f"●  {trunc(short, 60)}", text_color=color,
                                      cursor="hand2" if state in ("error", "warning", "offline") else "")
            if state in ("error", "warning"):
                self.set_status(text, sticky=True, color=T.FAIL if state == "error" else T.AMBER)
            elif state == "online":
                self.set_status(text)

    def _click_connection(self):
        if self._conn_state in ("error", "warning", "offline"):
            self.connect_now()

    def connect_now(self, quiet: bool = False) -> bool:
        """Log in to Soulseek (fresh, or back in). quiet: at startup, don't pop up dialogs."""
        if quiet and not (self.creds[0] and self.creds[1] and (self.flac_var.get() or self.wav_var.get())):
            return False
        cfg = self._run_config()
        if cfg is None:
            return False
        self._conn_state = "connecting"
        self.conn_label.configure(text=f"●  Connecting as {cfg.username}…", text_color=T.AMBER, cursor="")
        self.engine.connect(cfg)
        return True

    def _on_tk_error(self, exc, val, tb):
        if self._closing:       # timers firing while the window is being torn down: harmless
            log.debug("ignored while closing: %r", val)
            return
        log.error("UI error:\n%s", "".join(traceback.format_exception(exc, val, tb)))
        self.set_status(f"Error: {val}", color=T.FAIL)

    def _on_close(self):
        active = any(not r.finished for r in self.job_rows.values())
        if active and not messagebox.askyesno("Quit", "Downloads are still running.\nStop them and quit?",
                                              parent=self):
            return
        self._closing = True
        self._remember_options()
        self.withdraw()
        self.after_cancel(self._poll_after)
        self.engine.shutdown(timeout=6)
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.destroy()


def main() -> None:
    import sys
    for name in ("stdout", "stderr"):  # pythonw has no console
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    logging.basicConfig(filename=str(ensure_data_dir() / "sc2ss_gui.log"), level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s: %(message)s", encoding="utf-8")
    logging.getLogger("aioslsk").setLevel(logging.CRITICAL)
    logging.getLogger("async_upnp_client").setLevel(logging.CRITICAL)

    lock = single_instance.InstanceLock()
    if not lock.acquire():
        if single_instance.other_running():
            if not _second_copy(lock):
                return
        else:
            log.warning("single-instance port %d is used by another program; not guarding", lock.port)
    app = App(splash="--no-splash" not in sys.argv)
    lock.on_command = lambda cmd: app.events.put(("instance", cmd))
    try:
        app.mainloop()
    finally:
        lock.release()


def _second_copy(lock: "single_instance.InstanceLock") -> bool:
    """SC2SS is already open. Returns True if this copy should start (the old one closed)."""
    root = tk.Tk()
    root.withdraw()
    try:
        choice = messagebox.askyesnocancel(
            "SC2SS is already open",
            "SC2SS is already running. Two copies can't share the Soulseek connection.\n\n"
            "Yes: close the open one and start this one (e.g. after an update)\n"
            "No: switch to the open one", parent=root)
        if choice is True and single_instance.send("quit"):
            deadline = time.monotonic() + 60   # it may first ask about running downloads
            while time.monotonic() < deadline:
                if lock.acquire():
                    return True
                time.sleep(0.25)
            messagebox.showinfo("SC2SS", "The open SC2SS didn't close (maybe you chose to keep its "
                                "downloads running), so it stays open.", parent=root)
        if choice is not None:
            single_instance.send("show")
        return False
    finally:
        root.destroy()
