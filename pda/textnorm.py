"""Text normalisation used by quote verification, mapping and the bilingual check.

Quote verification must be strict about *words* but tolerant of typography a model
may change when it copies text: curly vs straight quotes, dash styles, whitespace,
superscripts (m³ vs m3), and — for Arabic — diacritics (tashkeel), tatweel and the
common letter-form variants (أ إ آ ٱ → ا, ى → ي, ة → ه, ؤ → و, ئ → ي).

Nothing here paraphrases. A quote passes only if, after this normalisation, it is a
contiguous substring of the normalised section text.
"""
from __future__ import annotations

import re
import unicodedata

# Arabic diacritics: harakat, tanween, shadda, sukun, superscript alef, Quranic marks.
_AR_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")
_TATWEEL = "ـ"
_AR_LETTER_MAP = str.maketrans({
    "أ": "ا",  # أ -> ا
    "إ": "ا",  # إ -> ا
    "آ": "ا",  # آ -> ا
    "ٱ": "ا",  # ٱ -> ا
    "ى": "ي",  # ى -> ي
    "ة": "ه",  # ة -> ه
    "ؤ": "و",  # ؤ -> و
    "ئ": "ي",  # ئ -> ي
    "ی": "ي",  # Persian yeh -> ي
    "ک": "ك",  # Persian kaf -> ك
})
# Arabic-Indic and Eastern Arabic-Indic digits -> ASCII.
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PUNCT_MAP = str.maketrans({
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
    " ": " ", " ": " ", " ": " ",
    "،": ",",  # Arabic comma
    "؛": ";",  # Arabic semicolon
    "٫": ".",  # Arabic decimal separator
    "٬": ",",  # Arabic thousands separator
    "³": "3", "²": "2",
    "‏": "", "‎": "", "​": "", "‌": "", "‍": "", "﻿": "",
})
_WS = re.compile(r"\s+")


def normalise(text: str | None) -> str:
    """Normalise for quote matching (both languages)."""
    if not text:
        return ""
    t = unicodedata.normalize("NFKC", text)
    t = t.translate(_PUNCT_MAP).translate(_DIGITS)
    t = _AR_DIACRITICS.sub("", t).replace(_TATWEEL, "")
    t = t.translate(_AR_LETTER_MAP)
    t = t.lower()
    t = _WS.sub(" ", t).strip()
    # Drop trailing sentence punctuation so a quote ending "." still matches mid-sentence.
    return t


def strip_edges(q: str) -> str:
    return q.strip().strip(" .,;:\"'()[]").strip()


def quote_in_text(quote: str | None, text: str | None) -> bool:
    """True only if the normalised quote is a contiguous substring of the normalised text."""
    if not quote or not text:
        return False
    q = strip_edges(normalise(quote))
    if len(q) < 4:  # too short to be evidence
        return False
    return q in normalise(text)


_NUM = re.compile(r"(?<![0-9A-Za-z.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?![0-9A-Za-z])")


def numbers(text: str | None) -> list[str]:
    """Every number in the text, as canonical strings (thousands separators removed)."""
    # Superscripts are units (km², m³), not numbers: drop them before extracting numbers.
    t = normalise((text or "").replace("\u00B2", "").replace("\u00B3", ""))
    out = []
    for m in _NUM.finditer(t):
        whole = m.group(1).replace(",", "")
        frac = m.group(2)
        out.append(f"{int(whole)}.{frac}" if frac else str(int(whole)))
    return out


_TOKEN = re.compile(r"[a-z0-9ء-ي]+")


def tokens(text: str | None) -> list[str]:
    return _TOKEN.findall(normalise(text))


_WORD = re.compile(r"\S+")


def find_span(quote: str | None, text: str | None) -> list[int] | None:
    """Character span [start, end) of `quote` in the ORIGINAL `text`, matching word by word
    after normalisation (so a verified quote with diacritics, m3 vs m³ or curly quotes is
    still located for highlighting). None when not found."""
    if not quote or not text:
        return None
    qw = [w for w in (strip_edges(normalise(x)) for x in strip_edges(quote).split()) if w]
    if not qw:
        return None
    words = [(m.start(), m.end(), strip_edges(normalise(m.group(0)))) for m in _WORD.finditer(text)]
    n = len(qw)
    for i in range(len(words) - n + 1):
        ok = True
        for j in range(n):
            w = words[i + j][2]
            q = qw[j]
            if j == 0 and j == n - 1:
                ok = q in w
            elif j == 0:
                ok = w.endswith(q)
            elif j == n - 1:
                ok = w.startswith(q)
            else:
                ok = w == q
            if not ok:
                break
        if ok:
            start, end = words[i][0], words[i + n - 1][1]
            # trim surrounding punctuation of the matched words
            while start < end and text[start] in " \"'(“‘«":
                start += 1
            while end > start and text[end - 1] in " .,;:\"')”’»":
                end -= 1
            return [start, end]
    return None
