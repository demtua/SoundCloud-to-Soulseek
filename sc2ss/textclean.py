"""Turn messy SoundCloud titles into clean (artist, title) pairs and comparable tokens.

SoundCloud titles are free text, so this is heuristic. Typical inputs:
    "PREMIERE | Artist - Song (Someone Remix) [FREE DL]"
    "Artist ft. Other - Song [LABEL042]"
    "Song (feat. Other)"            (artist then comes from metadata / uploader)
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# Words that never need to appear in a filename for it to count as a match.
STOPWORDS = {"the", "a", "an", "and", "of", "feat", "ft", "featuring", "vs", "x", "with", "by"}

# Words that mark a *different recording* than the original (someone's remix, a bootleg...).
ALT_VERSION_WORDS = {
    "remix", "rmx", "remixed", "bootleg", "rework", "reworked", "flip", "refix",
    "mashup", "cover", "vip", "instrumental", "acapella", "acappella", "karaoke", "edit",
}
# Words in a version tag that say nothing about *whose* version it is.
GENERIC_VERSION_WORDS = {
    "original", "extended", "radio", "club", "mix", "version", "remaster", "remastered",
    "short", "long", "album", "single", "explicit", "clean", "digital", "full", "mixed",
    "master", "dub", "vocal", "main", "mono", "stereo", "cut",
}
# Of the alt-version words, these must also show up in the file name (a VIP is not the original).
DISTINCT_VERSION_WORDS = {"vip", "instrumental", "acapella", "acappella", "karaoke"}

_VERSION_HINT = re.compile(
    r"\b(remix|rmx|mix|edit|bootleg|vip|rework|version|dub|flip|refix|remaster(?:ed)?|"
    r"instrumental|acapella|a\s*cappella|live|cover|extended|radio|reprise|mashup)\b",
    re.I,
)
_NOISE = re.compile(
    r"\b(free\s*(?:download|dl)|download|out\s*now|premiere|exclusive|official|music\s*video|"
    r"lyrics?|video|audio|preview|snippet|clip|teaser|buy|click|forthcoming|available|"
    r"support(?:ed)?\s+by|played\s+by|repost|hq|hd|4k|bandcamp|beatport|spotify|"
    r"records?|recordings|label|ep|lp)\b",
    re.I,
)
_FEAT = re.compile(r"^\s*(?:feat\.?|ft\.?|featuring|with)\s+(.+)$", re.I)
_FEAT_INLINE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.I)
_CATALOG = re.compile(r"^[A-Z0-9]{2,}[\s\-]?\d{2,}[A-Z]?$")
_BRACKETS = re.compile(r"\(([^()]*)\)|\[([^\[\]]*)\]|\{([^{}]*)\}|【([^【】]*)】")
_HASHTAG = re.compile(r"(?<!\w)#\w+")
_DASH = re.compile(r"\s+[-–—―]+\s+")
_LOOSE_DASH = re.compile(r"\s*[–—―]\s*|\s+-(?=\S)|(?<=\S)-\s+")
_ARTIST_SPLIT = re.compile(r"\s*(?:,|&|\+|/|\bx\b|\bvs\.?|\band\b|\bwith\b|\bfeat\.?|\bft\.?|\bfeaturing\b)\s*", re.I)
_UPLOADER_SUFFIX = re.compile(r"[\s\-_]*\(?\b(official|music|records)\b\)?\s*$", re.I)


def strip_invisible(text: str) -> str:
    """Drop zero-width and text-direction marks (e.g. U+200E) and turn odd spaces into plain ones."""
    out = []
    for ch in text or "":
        cat = unicodedata.category(ch)
        if cat == "Cf":  # LRM/RLM, zero-width space/joiner, BOM, soft hyphen
            continue
        out.append(" " if cat in ("Zs", "Zl", "Zp") or ch in "\t\r\n" else ch)
    return " ".join("".join(out).split())


def fold(text: str) -> str:
    """Lowercase, strip accents and punctuation so 'Beyoncé – Don't' == 'beyonce dont'."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("$", "s")
    text = re.sub(r"['’`´]", "", text)
    text = re.sub(r"[^\w]+|_", " ", text)
    return " ".join(text.split())


def tokens(text: str, drop_stopwords: bool = True) -> list[str]:
    toks = fold(text).split()
    if drop_stopwords:
        kept = [t for t in toks if t not in STOPWORDS]
        return kept or toks  # a title made only of stopwords ("The The") keeps them
    return toks


def split_artists(artist: str) -> list[str]:
    """'A feat. B & C' -> ['A', 'B', 'C']"""
    parts = [p.strip(" .-") for p in _ARTIST_SPLIT.split(artist)]
    return [p for p in parts if p]


@dataclass
class Track:
    artist: str
    title: str                      # cleaned, keeps meaningful version tags, e.g. "Song (X Remix)"
    base_title: str = ""            # title without any bracketed/version info, e.g. "Song"
    version: str = ""               # e.g. "X Remix", "Extended Mix", "" for none
    featured: list[str] = field(default_factory=list)
    duration: float | None = None   # seconds, from SoundCloud
    source_title: str = ""          # raw title as uploaded
    url: str = ""
    artwork_url: str = ""

    def __post_init__(self):
        if not self.base_title:
            self.base_title = self.title

    @property
    def display(self) -> str:
        return f"{self.artist} - {self.title}"

    @property
    def artists(self) -> list[str]:
        return split_artists(self.artist) or [self.artist]

    @property
    def is_alt_version(self) -> bool:
        """True for someone's remix/bootleg/VIP; False for original, extended mix, radio edit."""
        alt = (set(tokens(self.version)) & ALT_VERSION_WORDS) - {"edit"}
        return bool(alt) or bool(self.version_required_tokens)

    @property
    def version_required_tokens(self) -> list[str]:
        """Tokens a filename must contain to be the same version, e.g. the remixer's name."""
        toks = tokens(self.version)
        req = [t for t in toks if t not in GENERIC_VERSION_WORDS and t not in ALT_VERSION_WORDS
               and not t.isdigit()]
        req += [t for t in toks if t in DISTINCT_VERSION_WORDS]
        return req


def _clean_brackets(title: str) -> tuple[str, list[str], list[str], list[str]]:
    """Remove bracket groups. Returns (title_without_brackets, versions, featured, subtitles)."""
    versions: list[str] = []
    featured: list[str] = []
    subtitles: list[str] = []

    def repl(m: re.Match) -> str:
        content = next(g for g in m.groups() if g is not None).strip()
        feat = _FEAT.match(content)
        if feat:
            featured.extend(split_artists(feat.group(1)))
        elif _VERSION_HINT.search(content) and not _NOISE.search(content):
            versions.append(content)
        elif _is_release_noise(content):
            pass  # "(B1)", "(VA)", "(03)"
        elif (m.group(1) is not None and content and len(content) <= 60
              and not _NOISE.search(content) and not re.fullmatch(r"\d{4}", content)
              and not _CATALOG.match(content)):
            subtitles.append(content)  # "Delilah (pull me out of this)" keeps its subtitle
        # everything else (labels, catalog numbers, "free download", years...) is dropped
        return " "

    out = title
    for _ in range(3):  # nested brackets
        new = _BRACKETS.sub(repl, out)
        if new == out:
            break
        out = new
    return " ".join(out.split()), versions, featured, subtitles


def _drop_noise_segments(title: str) -> str:
    """'PREMIERE | Artist - Song | Free Download' -> 'Artist - Song'"""
    parts = [p.strip() for p in re.split(r"\s+[|•·]\s+|\s*\|\s*", title) if p.strip()]
    if len(parts) <= 1:
        return title
    with_dash = [p for p in parts if _DASH.search(p) or _LOOSE_DASH.search(p)]
    if with_dash:
        return with_dash[0]
    clean = [p for p in parts if not _NOISE.search(p)]
    return (clean or parts)[0]


def _strip_prefix_noise(title: str) -> str:
    # "Premiere: Artist - Song", "FREE DL: ...", "OUT NOW - ..."
    return re.sub(r"^\s*(?:premiere|free\s*(?:download|dl)|out\s*now|exclusive|new)\s*[:\-–|]\s*", "",
                  title, flags=re.I)


# Release noise that is never part of a track's name -------------------------------------------
_POSITION = r"[A-Ha-h]{1,2}\.?\d{1,2}\.?"   # vinyl/tape side positions: A1, B2, B.1, AA1, C3.
_POSITION_PREFIX = re.compile(rf"^\s*{_POSITION}(?=[\s\-–—:|)]|$)[\s\-–—:|)]*")
_TRACKNUM_PREFIX = re.compile(r"^\s*\d{1,2}\s*[.)\-–—:]\s+")       # "01. ", "03 - ", "7) "
_VA = re.compile(r"(?<![\w/.])(?:VA|V/A|V\.A\.?|[Vv]arious [Aa]rtists)(?![\w/])")
QUERY_IGNORE = {"va"}   # never searched for or required in a file name


def _is_release_noise(text: str) -> bool:
    """Bracket content like '(B1)', '(VA)', '(03)'."""
    t = text.strip()
    return bool(re.fullmatch(_POSITION, t) or _VA.fullmatch(t) or re.fullmatch(r"\d{1,2}", t))


def _strip_va(text: str) -> str:
    return " ".join(_VA.sub(" ", text).split()).strip(" -–—:|")


def _strip_whole_title_prefix(title: str) -> str:
    """'B1. Artist - Song' / '01 - Artist - Song' -> 'Artist - Song'. Only when an
    'Artist - Song' split is still left, so a name like 'D12 - Purple Pills' stays intact."""
    for rx in (_POSITION_PREFIX, _TRACKNUM_PREFIX):
        rest = rx.sub("", title, count=1).strip()
        if rest != title and (_DASH.search(rest) or _LOOSE_DASH.search(rest)):
            title = rest
    return title


def _strip_song_prefix(song: str) -> str:
    """'B.1 Psychosis' / 'A2. Song' / '03. Song' -> 'Psychosis' / 'Song' (never to nothing)."""
    for rx in (_POSITION_PREFIX, _TRACKNUM_PREFIX):
        rest = rx.sub("", song, count=1).strip()
        if rest and rest != song:
            song = rest
    return song


def _clean_uploader(name: str) -> str:
    cleaned = _UPLOADER_SUFFIX.sub("", name).strip()
    return cleaned or name.strip()


def parse_soundcloud_title(raw_title: str, uploader: str = "", metadata_artist: str | None = None,
                           duration: float | None = None, url: str = "") -> Track:
    raw_title, uploader = strip_invisible(raw_title), strip_invisible(uploader)
    metadata_artist = _strip_va(strip_invisible(metadata_artist)) if metadata_artist else None
    title = _HASHTAG.sub(" ", raw_title)
    title = _strip_prefix_noise(_drop_noise_segments(title))
    title, versions, featured, subtitles = _clean_brackets(title)
    title = _strip_whole_title_prefix(_strip_va(title))   # "VA", "B1. Artist - Song"

    artist = ""
    parts = _DASH.split(title)
    if len(parts) < 2:
        parts = _LOOSE_DASH.split(title, maxsplit=1)
    parts = [p.strip() for p in parts if p.strip()]

    if len(parts) >= 2:
        # "Label - Artist - Song" uploaded by the label account
        if len(parts) >= 3 and uploader and fold(parts[0]) == fold(_clean_uploader(uploader)):
            parts = parts[1:]
        artist, title = parts[0], " - ".join(parts[1:])
    else:
        artist = metadata_artist or _clean_uploader(uploader)
    title = _strip_song_prefix(title)                    # "Artist - B.1 Psychosis"

    # A trailing " - Someone Remix" after the title is a version tag, not part of the name.
    m = re.match(r"^(.*?)\s+-\s+(.+)$", title)
    if m and _VERSION_HINT.search(m.group(2)):
        title = m.group(1)
        versions.append(m.group(2))

    # Inline "feat." in artist or title
    fm = _FEAT_INLINE.search(artist)
    if fm:
        featured.extend(split_artists(re.sub(r"^\s*(?:feat\.?|ft\.?|featuring)\s+", "", fm.group(0), flags=re.I)))
        artist = artist[: fm.start()]
    fm = _FEAT_INLINE.search(title)
    if fm:
        featured.extend(split_artists(re.sub(r"^\s*(?:feat\.?|ft\.?|featuring)\s+", "", fm.group(0), flags=re.I)))
        title = title[: fm.start()]

    artist = artist.strip(" -–|:") or _clean_uploader(uploader) or "Unknown Artist"
    base_title = title.strip(" -–|:\"'") or raw_title.strip()
    version = versions[0] if versions else ""
    full_title = base_title + "".join(f" ({s})" for s in subtitles)
    if version:
        full_title += f" ({version})"

    return Track(
        artist=artist,
        title=full_title,
        base_title=base_title,
        version=version,
        featured=featured,
        duration=duration,
        source_title=raw_title,
        url=url,
    )


def parse_plain_line(line: str) -> Track | None:
    """Parse a line from a text file: 'Artist - Title' (duration not known)."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    return parse_soundcloud_title(line)


def build_queries(track: Track) -> list[str]:
    """Search queries from most to least specific. Soulseek ANDs all words."""
    main_artist = tokens(track.artists[0])
    base = tokens(track.base_title)
    version = track.version_required_tokens

    def q(*groups: list[str]) -> str:
        words: list[str] = []
        for g in groups:
            for w in g:
                if len(w) > 1 and w not in words and w not in QUERY_IGNORE:
                    words.append(w)
        return " ".join(words)

    candidates = [
        q(main_artist, base, version),   # artist + title + remixer
        q(main_artist, base),            # without remixer (filter still enforces the version)
        q(base, version),                # title only: catches differently-spelled artist names
    ]
    out: list[str] = []
    for c in candidates:
        if c and c not in out and len(c.replace(" ", "")) >= 3:
            out.append(c)
    return out


_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(name: str, max_len: int = 180) -> str:
    name = _ILLEGAL.sub("_", strip_invisible(name)).strip().rstrip(".")
    name = " ".join(name.split())
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(?i)(COM|LPT)\d", name):
        name = f"_{name}"
    return name[:max_len].rstrip(" .") or "untitled"
