"""Colors, fonts and brand images shared by the GUI."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

from ..paths import APP_DIR, DATA_DIR

BG = "#0e0f0e"
PANEL = "#161816"
CARD = "#1d201d"
CARD_SELECTED = "#172617"
BORDER = "#2a2e2a"
TEXT = "#ecf0ec"
MUTED = "#8a918a"
FAINT = "#5c635c"

BRAND = (49, 166, 46)          # Dextro Lab green, sampled from the logo
ACCENT = "#31a62e"
ACCENT_HOVER = "#278a25"
ACCENT_BUTTON = "#2b9628"      # a touch darker so white button text stays readable
ACCENT_DARK_TEXT = "#0c1a0c"
GREEN = ACCENT
AMBER = "#d9a521"
FAIL = "#f0525a"
DANGER_DEEP = "#4a1215"
BLUE = "#5b9cf0"

FONT = "Segoe UI"
FONT_BOLD = "Segoe UI Semibold"
BOLD_WEIGHT = "normal"        # FONT_BOLD is already a semibold family on Windows
FONT_DISPLAY = "Bahnschrift"

# Linux / Chromebook: the Windows fonts above don't exist there, so use the first one installed
UI_FONTS = ["Segoe UI", "Noto Sans", "Roboto", "Arimo", "Ubuntu", "Cantarell", "Liberation Sans",
            "DejaVu Sans"]
DISPLAY_FONTS = ["Bahnschrift", "Roboto Condensed", "Ubuntu Condensed", "Noto Sans Display",
                 "DejaVu Sans Condensed"]


def setup_fonts(root) -> str:
    """Pick fonts that exist on this computer (call once a Tk window exists). Returns a summary."""
    global FONT, FONT_BOLD, BOLD_WEIGHT, FONT_DISPLAY
    from tkinter import font as tkfont
    installed = set(tkfont.families(root))
    if "Segoe UI" in installed and "Segoe UI Semibold" in installed:
        FONT, FONT_BOLD, BOLD_WEIGHT = "Segoe UI", "Segoe UI Semibold", "normal"
    else:
        FONT = next((f for f in UI_FONTS if f in installed), "Helvetica")  # Tk always maps this
        FONT_BOLD, BOLD_WEIGHT = FONT, "bold"
    FONT_DISPLAY = next((f for f in DISPLAY_FONTS if f in installed), FONT)
    return f"{FONT} / {FONT_DISPLAY}"


# ---------------------------------------------------------------------------- brand image
def find_brand_image() -> Path | None:
    """A user's own splash.png / logo.png (data folder) wins; then the one shipped with the app:
    assets/splash.png, assets/logo.png, or any *splash* / *logo* image in the app folder."""
    candidates = [DATA_DIR / "splash.png", DATA_DIR / "logo.png",
                  APP_DIR / "assets" / "splash.png", APP_DIR / "assets" / "logo.png"]
    for p in candidates:
        if p.is_file():
            return p
    for pattern in ("*splash*.png", "*logo*.png", "*splash*.jpg", "*logo*.jpg"):
        found = sorted(APP_DIR.glob(pattern))
        if found:
            return found[0]
    return None


def has_transparency(img: Image.Image) -> bool:
    return img.mode == "RGBA" and img.getchannel("A").getextrema()[0] < 250


def load_brand() -> Image.Image | None:
    path = find_brand_image()
    if not path:
        return None
    try:
        img = Image.open(path)
        img.load()
        return img.convert("RGBA")
    except Exception:
        return None


def trim(img: Image.Image) -> Image.Image:
    box = img.getchannel("A").getbbox() if img.mode == "RGBA" else None
    return img.crop(box) if box else img


def logo_graphic(logo: Image.Image) -> Image.Image:
    """The picture part of a logo without the wordmark underneath (split at the widest
    horizontal gap in the lower half)."""
    logo = trim(logo)
    alpha = logo.getchannel("A")
    w, h = logo.size
    rows = [alpha.crop((0, y, w, y + 1)).getbbox() is not None for y in range(h)]
    best, start = (0, h), None
    for y in range(h // 2, h + 1):
        empty = y < h and not rows[y]
        if empty and start is None:
            start = y
        elif not empty and start is not None:
            if y - start > best[0]:
                best = (y - start, start)
            start = None
    return trim(logo.crop((0, 0, w, best[1]))) if best[0] >= 4 else logo


def square_icon(img: Image.Image, size: int) -> Image.Image:
    img = trim(img)
    k = size / max(img.size)
    img = img.resize((max(1, int(img.width * k)), max(1, int(img.height * k))), Image.LANCZOS)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.alpha_composite(img, ((size - img.width) // 2, (size - img.height) // 2))
    return out


def fallback_icon(size: int) -> Image.Image:
    """A simple round-bottom flask, used when no brand image is present."""
    s = 4
    big = size * s
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = BRAND + (255,)
    lw = max(2, big // 14)
    neck_w = big * 0.22
    d.rounded_rectangle([big / 2 - neck_w / 2, big * 0.06, big / 2 + neck_w / 2, big * 0.45], radius=lw,
                        outline=c, width=lw)
    r = big * 0.33
    cy = big * 0.62
    d.ellipse([big / 2 - r, cy - r, big / 2 + r, cy + r], outline=c, width=lw)
    d.chord([big / 2 - r + lw, cy - r + lw, big / 2 + r - lw, cy + r - lw], 10, 170, fill=c)
    return img.resize((size, size), Image.LANCZOS)


def app_icon(size: int) -> Image.Image:
    logo = load_brand()
    if logo is not None and has_transparency(logo):
        return square_icon(logo_graphic(logo), size)
    return fallback_icon(size)


# ---------------------------------------------------------------------------- thumbnails
def rounded(img: Image.Image, radius: int) -> Image.Image:
    img = img.convert("RGBA")
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, img.size[0] - 1, img.size[1] - 1], radius, fill=255)
    img.putalpha(mask)
    return img


def placeholder_art(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (36, 40, 36, 255))
    icon = app_icon(int(size * 0.55))
    faded = Image.new("RGBA", icon.size, (0, 0, 0, 0))
    faded = Image.blend(faded, icon, 0.35)
    img.alpha_composite(faded, ((size - icon.width) // 2, (size - icon.height) // 2))
    return rounded(img, max(4, size // 7))
