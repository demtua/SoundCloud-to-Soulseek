"""Animated splash screen built around the brand logo.

Uses assets/splash.png (or assets/logo.png, or any *splash*.png / *logo*.png in the project folder).
A logo with a transparent background is centered on a light card with bubbles rising from it;
an opaque picture is shown full-bleed instead."""
from __future__ import annotations

import math
import random
import time
import tkinter as tk
from typing import Callable

from PIL import Image, ImageDraw, ImageFont, ImageTk

from . import theme as T

BASE_W, BASE_H = 720, 405
CARD_BG = (246, 248, 245)
INK = (34, 38, 34)
MUTED = (120, 128, 120)
STATUS = [(0.0, "Mixing reagents…"), (0.9, "Heating the samples…"),
          (1.9, "Distilling lossless audio…"), (2.7, "Ready.")]


# Fallbacks when Bahnschrift (Windows) is missing, e.g. on Linux / Chromebook
BOLD_FILES = ["arialbd.ttf", "DejaVuSansCondensed-Bold.ttf", "DejaVuSans-Bold.ttf",
              "NotoSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arimo-Bold.ttf"]
REGULAR_FILES = ["arial.ttf", "DejaVuSans.ttf", "NotoSans-Regular.ttf",
                 "LiberationSans-Regular.ttf", "Arimo-Regular.ttf"]


def _font(size: int, variations=("Bold",), fallbacks=BOLD_FILES) -> ImageFont.FreeTypeFont:
    try:
        f = ImageFont.truetype("bahnschrift.ttf", size)
        for v in variations:
            try:
                f.set_variation_by_name(v)
                break
            except Exception:
                continue
        return f
    except OSError:
        pass
    for name in fallbacks:      # Pillow also searches the Linux font folders for these names
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _ease_out(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


class Bubbles:
    """Green bubbles (rings and dots, like the logo's) rising from an emitter area."""

    def __init__(self, scale: float, area: tuple[float, float, float, float], seed: int | None = None):
        self.s, self.area = scale, area            # area = x0, x1, y_start, y_end (display px)
        self.rnd = random.Random(seed)
        self.live: list[dict] = []
        self.last = 0.0

    def _spawn(self, t: float):
        x0, x1, y0, _ = self.area
        r = self.rnd.uniform(3, 8) * self.s
        self.live.append({"t0": t, "x": self.rnd.uniform(x0, x1), "y": y0 + self.rnd.uniform(-6, 6) * self.s,
                          "r": r, "ring": self.rnd.random() < 0.55, "speed": self.rnd.uniform(38, 70) * self.s,
                          "wob": self.rnd.uniform(4, 10) * self.s, "ph": self.rnd.uniform(0, 6.28),
                          "life": self.rnd.uniform(1.2, 2.2)})

    def draw(self, frame: Image.Image, t: float, ss: int = 2):
        if t > 0.3:
            while self.last < t:
                self.last += 1 / 11  # ~11 bubbles per second
                if self.last > 0.3:
                    self._spawn(self.last)
        self.live = [b for b in self.live if t - b["t0"] < b["life"]]
        if not self.live:
            return
        layer = Image.new("RGBA", (frame.width * ss, frame.height * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        for b in self.live:
            age = t - b["t0"]
            k = age / b["life"]
            grow = 0.6 + 0.4 * _ease_out(age / 0.3)
            x = b["x"] + math.sin(b["ph"] + age * 4) * b["wob"]
            y = b["y"] - b["speed"] * age
            r = b["r"] * grow
            alpha = int(255 * (1 - k ** 2))
            c = T.BRAND + (alpha,)
            box = [(x - r) * ss, (y - r) * ss, (x + r) * ss, (y + r) * ss]
            if b["ring"]:
                d.ellipse(box, outline=c, width=max(2, int(r * ss * 0.32)))
            else:
                d.ellipse(box, fill=c)
        frame.alpha_composite(layer.reduce(ss))


class Splash:
    DURATION = 3.0
    FADE = 0.35

    def __init__(self, master: tk.Misc, on_done: Callable[[], None], version: str = ""):
        self.master, self.on_done, self.version = master, on_done, version
        self.scale = s = max(1.0, min(3.0, master.winfo_fpixels("1i") / 96.0))
        self.w, self.h = int(BASE_W * s), int(BASE_H * s)

        self.top = tk.Toplevel(master)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg="#ffffff")
        sw, sh = self.top.winfo_screenwidth(), self.top.winfo_screenheight()
        self.top.geometry(f"{self.w}x{self.h}+{(sw - self.w) // 2}+{(sh - self.h) // 2}")
        self.label = tk.Label(self.top, bd=0, highlightthickness=0, cursor="hand2")
        self.label.pack()
        self.label.bind("<Button-1>", lambda e: self._skip())
        # Closing the splash (Alt+F4, Esc) must still open the app, not leave it hidden
        self.top.protocol("WM_DELETE_WINDOW", self._skip)
        self.top.bind("<Escape>", lambda e: self._skip())

        self.f_title = _font(int(64 * s), ("Condensed Bold", "Bold"))
        self.f_sub = _font(int(14 * s), ("SemiBold", "Bold"))
        self.f_small = _font(int(12 * s), ("Regular",), REGULAR_FILES)

        self.mode, self.bg, self.logo, self.logo_pos = "text", self._card(), None, (0, 0)
        brand = T.load_brand()
        if brand is not None and T.has_transparency(brand):
            self.mode = "logo"
            self._place_logo(T.trim(brand), T.logo_graphic(brand))
        elif brand is not None:
            self.mode = "photo"
            self.bg = self._cover(brand)
            self.bubbles = None
        if self.mode == "text":
            self.bubbles = Bubbles(s, (self.w * 0.42, self.w * 0.58, self.h * 0.42, 0))

        self._photo = None
        self._fading = False
        self.start = time.perf_counter()
        self._tick()

    # ---- layout ---------------------------------------------------------------------------
    def _card(self) -> Image.Image:
        bg = Image.new("RGBA", (self.w, self.h), CARD_BG + (255,))
        glow = Image.radial_gradient("L").resize((self.w, self.w), Image.BILINEAR).crop(
            (0, (self.w - self.h) // 2 + int(self.h * 0.12), self.w, (self.w - self.h) // 2 + int(self.h * 1.12)))
        glow = glow.point(lambda v: int(max(0, 150 - v) * 0.22))
        bg.paste(Image.new("RGBA", bg.size, T.BRAND + (255,)), (0, 0), glow)
        return bg

    def _place_logo(self, logo: Image.Image, graphic: Image.Image):
        s = self.scale
        box_w, box_h = 330 * s, 250 * s
        k = min(box_w / logo.width, box_h / logo.height)
        self.logo = logo.resize((max(1, int(logo.width * k)), max(1, int(logo.height * k))), Image.LANCZOS)
        lx, ly = (self.w - self.logo.width) // 2, int(34 * s)
        self.logo_pos = (lx, ly)
        gh = graphic.height * k  # the picture part, above the wordmark
        self.bubbles = Bubbles(s, (lx + self.logo.width * 0.25, lx + self.logo.width * 0.75,
                                   ly + gh * 0.45, ly))
        self.text_top = ly + self.logo.height + 22 * s

    def _cover(self, img: Image.Image) -> Image.Image:
        k = max(self.w / img.width, self.h / img.height)
        img = img.resize((int(img.width * k) + 1, int(img.height * k) + 1), Image.LANCZOS)
        left, top = (img.width - self.w) // 2, (img.height - self.h) // 2
        img = img.crop((left, top, left + self.w, top + self.h))
        shade = Image.linear_gradient("L").resize((self.w, self.h)).point(lambda v: int(max(0, v - 120) * 1.4))
        img.paste(Image.new("RGBA", img.size, (0, 0, 0, 255)), (0, 0), shade)
        return img

    # ---- frame rendering --------------------------------------------------------------------
    def _spaced_width(self, d, text, font, spacing):
        return sum(d.textlength(ch, font=font) + spacing for ch in text) - spacing

    def _spaced(self, d, xy, text, font, fill, spacing):
        x, y = xy
        for ch in text:
            d.text((x, y), ch, font=font, fill=fill)
            x += d.textlength(ch, font=font) + spacing
        return x

    def _tagline(self, d, y, color):
        """'SC2SS · SOUNDCLOUD → SOULSEEK', centered, with a drawn arrow."""
        s, sp = self.scale, 2.5 * self.scale
        left, right = "SC2SS   ·   SOUNDCLOUD", "SOULSEEK"
        arrow_w = 40 * s
        total = self._spaced_width(d, left, self.f_sub, sp) + arrow_w + self._spaced_width(d, right, self.f_sub, sp)
        x = (self.w - total) / 2
        x = self._spaced(d, (x, y), left, self.f_sub, color, sp)
        ay = y + 9 * s
        d.line([x + 8 * s, ay, x + 28 * s, ay], fill=T.BRAND, width=max(2, int(2 * s)))
        d.polygon([(x + 31 * s, ay), (x + 24 * s, ay - 4.5 * s), (x + 24 * s, ay + 4.5 * s)], fill=T.BRAND)
        self._spaced(d, (x + arrow_w, y), right, self.f_sub, color, sp)

    def _centered(self, d, y, text, font, fill):
        d.text(((self.w - d.textlength(text, font=font)) / 2, y), text, font=font, fill=fill)

    def _render(self, t: float) -> Image.Image:
        s = self.scale
        frame = self.bg.copy()
        light = self.mode != "photo"
        ink, muted = (INK, MUTED) if light else ((245, 245, 245), (205, 205, 210))

        if self.mode == "logo":
            a = _ease_out(t / 0.6)
            logo = self.logo
            if a < 1:
                logo = logo.copy()
                logo.putalpha(logo.getchannel("A").point(lambda v: int(v * a)))
            lx, ly = self.logo_pos
            frame.alpha_composite(logo, (lx, int(ly + (1 - a) * 14 * s)))
        d = ImageDraw.Draw(frame)
        if self.mode == "text":
            self._centered(d, 70 * s, "SC2SS", self.f_title, ink)
            self.text_top = 170 * s
        if getattr(self, "bubbles", None):
            self.bubbles.draw(frame, t)
            d = ImageDraw.Draw(frame)

        if self.mode != "photo":
            ta = _ease_out((t - 0.35) / 0.6)
            col = tuple(int(c * ta + CARD_BG[i] * (1 - ta)) for i, c in enumerate(INK))
            self._tagline(d, self.text_top, col)
            mcol = tuple(int(c * ta + CARD_BG[i] * (1 - ta)) for i, c in enumerate(MUTED))
            self._centered(d, self.text_top + 26 * s, "Made by Dextro Lab",
                           self.f_small, mcol)

        status = [txt for at, txt in STATUS if t >= at][-1]
        d.text((22 * s, self.h - 30 * s), status, font=self.f_small, fill=muted)
        if self.version:
            vw = d.textlength(self.version, font=self.f_small)
            d.text((self.w - 22 * s - vw, self.h - 30 * s), self.version, font=self.f_small, fill=muted)
        d.rectangle([0, self.h - 4 * s, self.w, self.h], fill=(222, 228, 221) if light else (40, 40, 40))
        d.rectangle([0, self.h - 4 * s, self.w * min(1.0, t / self.DURATION), self.h], fill=T.BRAND)
        return frame.convert("RGB")

    # ---- animation loop -------------------------------------------------------------------
    def _tick(self):
        if self._fading:
            return
        t = time.perf_counter() - self.start
        self._photo = ImageTk.PhotoImage(self._render(min(t, self.DURATION)))
        self.label.configure(image=self._photo)
        if t >= self.DURATION:
            self._fade(time.perf_counter())
        else:
            self.top.after(15, self._tick)

    def _skip(self):
        if not self._fading:
            self._fade(time.perf_counter())

    def _fade(self, started: float):
        self._fading = True
        k = (time.perf_counter() - started) / self.FADE
        if k >= 1:
            self.top.destroy()
            self.on_done()
            return
        try:
            self.top.attributes("-alpha", 1 - k)
        except tk.TclError:
            pass
        self.top.after(15, lambda: self._fade(started))
