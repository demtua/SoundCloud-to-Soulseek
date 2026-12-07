"""Show a downloaded file or folder in the system's file manager (Explorer, Finder, Linux)."""
from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path
from typing import Callable

from ..paths import IS_CHROMEOS, IS_MAC, IS_WINDOWS, friendly_path

# notify(message, text_to_copy) runs when the folder can't be opened directly (may be any thread)
Notify = Callable[[str, str], None]


def _linux_open(folder: Path, notify: Notify) -> None:
    """xdg-open in the background; tell the user where the folder is if nothing opened it."""
    def run():
        for cmd in (["xdg-open", str(folder)], ["gio", "open", str(folder)]):
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError:
                continue
            try:
                if proc.wait(timeout=4) == 0:
                    return
            except subprocess.TimeoutExpired:
                return       # a file manager is running in the foreground: it opened
        notify(f"Saved in {folder}  (path copied)", str(folder))
    threading.Thread(target=run, daemon=True, name="open-folder").start()


def open_folder(folder: str | Path, notify: Notify) -> None:
    folder = Path(folder)
    if IS_WINDOWS:
        os.startfile(folder)  # type: ignore[attr-defined]
    elif IS_MAC:
        subprocess.Popen(["open", str(folder)])
    elif IS_CHROMEOS:
        # The Linux side of a Chromebook can't open the Files app; say where to look instead
        notify(f"Open the Files app → {friendly_path(folder)}", "")
    else:
        _linux_open(folder, notify)


def reveal_file(path: str | Path, notify: Notify) -> None:
    p = Path(path)
    if not p.exists():
        if p.parent.exists():
            open_folder(p.parent, notify)
        return
    if IS_WINDOWS:
        subprocess.Popen(["explorer", "/select,", str(p)])
    elif IS_MAC:
        subprocess.Popen(["open", "-R", str(p)])
    else:
        open_folder(p.parent, notify)
