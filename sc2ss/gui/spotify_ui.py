"""Spotify parts of the window: the one-time setup dialog and the playlist picker menu."""
from __future__ import annotations

import re
import tkinter as tk
import webbrowser
from typing import TYPE_CHECKING, Callable

import customtkinter as ctk

from ..spotify import DASHBOARD_URL, REDIRECT_URI, Playlist
from . import theme as T

if TYPE_CHECKING:
    from .app import App

CLIENT_ID = re.compile(r"^[0-9a-fA-F]{32}$")
_CLIENT_ID_IN = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])")


def extract_client_id(text: str) -> str | None:
    """The 32-character Client ID inside whatever was pasted (spaces, 'Client ID: …', a URL)."""
    m = _CLIENT_ID_IN.search(text or "")
    return m.group(0).lower() if m else None


class SpotifySetupDialog(ctk.CTkToplevel):
    """Explains how to make your own Spotify app (needed since Spotify's 2026 API rules) and takes
    its Client ID."""

    def __init__(self, app: "App", on_saved: Callable[[], None] | None = None):
        super().__init__(app, fg_color=T.BG)
        self.app, self.on_saved = app, on_saved
        self.title("Connect Spotify")
        self.resizable(False, False)
        self.transient(app)
        f = lambda size, w="normal", fam=None: ctk.CTkFont(family=fam or T.FONT, size=size, weight=w)

        ctk.CTkLabel(self, text="Connect your Spotify", text_color=T.TEXT, anchor="w",
                     font=f(18, "bold", T.FONT_DISPLAY)).grid(row=0, column=0, columnspan=3, sticky="w",
                                                             padx=20, pady=(18, 2))
        ctk.CTkLabel(self, text="One-time setup, about 3 minutes. Spotify only lets apps read your Liked "
                                "Songs and the playlists you made,\nand the account that creates the app "
                                "needs Premium.", text_color=T.MUTED, justify="left", anchor="w",
                     font=f(12)).grid(row=1, column=0, columnspan=3, sticky="w", padx=20, pady=(0, 10))

        steps = [
            ("1", "Open the Spotify developer dashboard and log in with your Spotify account.",
             ("Open dashboard", lambda: webbrowser.open(DASHBOARD_URL))),
            ("2", "Click  Create app.  Name: SC2SS.  Description: anything (e.g. \"my music downloader\").",
             None),
            ("3", f"Redirect URIs: paste  {REDIRECT_URI}  and click Add.", ("Copy", self._copy_uri)),
            ("4", "Under \"Which API/SDKs\", tick  Web API.  Agree to the terms and click Save.", None),
            ("5", "On the app's page, copy the  Client ID  and paste it below.", None),
        ]
        r = 2
        for num, text, button in steps:
            ctk.CTkLabel(self, text=num, width=26, height=26, corner_radius=13, fg_color=T.CARD_SELECTED,
                         text_color=T.ACCENT, font=f(12, "bold")).grid(row=r, column=0, sticky="n",
                                                                       padx=(20, 10), pady=5)
            ctk.CTkLabel(self, text=text, text_color=T.TEXT, anchor="w", justify="left", wraplength=470,
                         font=f(12)).grid(row=r, column=1, sticky="w", pady=5)
            if button:
                ctk.CTkButton(self, text=button[0], width=118, height=28, corner_radius=8,
                              fg_color="transparent", border_width=1, border_color=T.BORDER,
                              hover_color=T.CARD, text_color=T.MUTED, font=f(12),
                              command=button[1]).grid(row=r, column=2, sticky="e", padx=(10, 20), pady=5)
            r += 1

        row = ctk.CTkFrame(self, fg_color="transparent")
        row.grid(row=r, column=0, columnspan=3, sticky="ew", padx=20, pady=(12, 0))
        ctk.CTkLabel(row, text="Client ID", text_color=T.MUTED, font=f(12)).pack(side="left")
        self.entry = ctk.CTkEntry(row, width=330, fg_color=T.CARD, border_color=T.BORDER,
                                  text_color=T.TEXT, placeholder_text="32 letters and numbers",
                                  placeholder_text_color=T.FAINT)
        self.entry.pack(side="left", padx=10)
        ctk.CTkButton(row, text="Paste", width=70, height=28, corner_radius=8, fg_color=T.CARD,
                      hover_color=T.BORDER, text_color=T.TEXT, font=f(12),
                      command=self._paste).pack(side="left")
        if app.settings.spotify_client_id:
            self.entry.insert(0, app.settings.spotify_client_id)
        r += 1
        self.msg = ctk.CTkLabel(self, text="If Spotify later says you aren't allowed, open the app's "
                                           "Settings → User Management and add your own Spotify email.",
                                text_color=T.FAINT, anchor="w", justify="left", wraplength=560, font=f(11))
        self.msg.grid(row=r, column=0, columnspan=3, sticky="w", padx=20, pady=(8, 0))
        r += 1

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.grid(row=r, column=0, columnspan=3, sticky="e", padx=20, pady=18)
        ctk.CTkButton(btns, text="Cancel", width=90, fg_color=T.CARD, hover_color=T.BORDER,
                      command=self.destroy).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Connect", width=120, fg_color=T.ACCENT_BUTTON, hover_color=T.ACCENT_HOVER,
                      text_color="#ffffff", font=f(13, "bold"), command=self._connect).pack(side="left")
        self.bind("<Return>", lambda e: self._connect())
        self.bind("<Escape>", lambda e: self.destroy())
        self.after(150, self._focus)

    def _focus(self):
        try:
            self.grab_set()
            self.lift()
            self.entry.focus_set()
        except tk.TclError:
            pass

    def _copy_uri(self):
        self.clipboard_clear()
        self.clipboard_append(REDIRECT_URI)
        self.msg.configure(text=f"Copied {REDIRECT_URI}. Paste it into Redirect URIs on Spotify.",
                           text_color=T.ACCENT)

    def _paste(self):
        try:
            text = self.clipboard_get()
        except tk.TclError:
            text = ""
        cid = extract_client_id(text)
        if cid:
            self.entry.delete(0, "end")
            self.entry.insert(0, cid)
            self.msg.configure(text="Pasted. Click Connect.", text_color=T.ACCENT)
        else:
            self.msg.configure(text="The clipboard has no Client ID in it. On your app's page on the Spotify "
                                    "dashboard, copy the Client ID (32 letters and numbers), then click "
                                    "Paste again.", text_color=T.AMBER)

    def _connect(self):
        cid = extract_client_id(self.entry.get())
        if not cid:
            self.msg.configure(text="That isn't a Client ID: it's 32 letters and numbers, shown on your "
                                    "app's page on the Spotify dashboard.", text_color=T.AMBER)
            return
        self.app.set_spotify_client_id(cid)
        self.destroy()
        if self.on_saved:
            self.on_saved()


def playlist_menu(app: "App", liked: int, playlists: list[Playlist],
                  on_pick: Callable[[str, str, str], None], on_disconnect: Callable[[], None]) -> tk.Menu:
    """Liked Songs + your playlists; playlists you only follow are shown greyed out (Spotify
    doesn't give apps their track lists)."""
    m = tk.Menu(app, tearoff=0, bg=T.CARD, fg=T.TEXT, activebackground=T.CARD_SELECTED,
                activeforeground="#ffffff", disabledforeground=T.FAINT, bd=0, font=(T.FONT, 10))
    m.add_command(label=f"♥  Liked Songs   ·   {liked} tracks",
                  command=lambda: on_pick("liked", "", "Liked Songs"))
    mine = [p for p in playlists if p.mine]
    other = [p for p in playlists if not p.mine]
    if mine:
        m.add_separator()
        for p in mine:
            m.add_command(label=f"{p.name[:60]}   ·   {p.total} tracks",
                          command=lambda p=p: on_pick("playlist", p.id, p.name))
    if other:
        m.add_separator()
        m.add_command(label="Followed, not yours (Spotify won't share these):", state="disabled")
        for p in other[:15]:
            m.add_command(label=f"   {p.name[:55]}  ·  by {p.owner[:25]}", state="disabled")
        if len(other) > 15:
            m.add_command(label=f"   … and {len(other) - 15} more", state="disabled")
    m.add_separator()
    m.add_command(label="Disconnect Spotify", command=on_disconnect)
    return m
