"""Encoding repair for the PDF text layer.

Every rule here undoes a way the text layer misreports a glyph that prints
correctly. Nothing here changes what the book says. Each rule counts its
hits for the report.

Rules:

* ``symbol-digits``   superior or small figures that decode as math symbols
                      (``∞≤≥…`` for 1, 2, 3 …) in fonts where plain digits
                      never occur.
* ``ligatures``       ``ﬁ`` → ``fi`` and the other Latin ligature code points.
* ``doubled-quotes``  ``‘‘`` / ``’’`` → ``“`` / ``”``.
* ``spacing-accents`` a spacing diacritic next to its base letter → the
                      precomposed letter (``o˘`` or ``˘o`` → ``ŏ``).
* ``nfc``             Unicode NFC.
* ``controls``        zero-width and control characters removed.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

from m2e.probe import SYMBOL_DIGITS
from m2e.stage2.ingest import Ingested

_LIGATURES = {
    "ﬀ": "ff",
    "ﬁ": "fi",
    "ﬂ": "fl",
    "ﬃ": "ffi",
    "ﬄ": "ffl",
    "ﬅ": "st",
    "ﬆ": "st",
}
_LIG_RE = re.compile("[ﬀ-ﬆ]")
_SYMBOL_RE = re.compile(f"[{''.join(SYMBOL_DIGITS)}]")
_ORNAMENT_FONT = re.compile(r"wingdings|webdings|dingbats|ornament|fleuron", re.I)
_CONTROL_RE = re.compile("[\u0000-\u0008\u000b\u000c\u000e-\u001f\u200b\u200c\u200d\u2060\ufeff]")

# spacing diacritic -> combining mark
_SPACING = {
    "˘": "̆",  # breve
    "¯": "̄",  # macron
    "ˇ": "̌",  # caron
    "´": "́",  # acute
    "ˆ": "̂",  # circumflex
    "˜": "̃",  # tilde
    "¨": "̈",  # diaeresis
    "˙": "̇",  # dot above
    "˚": "̊",  # ring
    "¸": "̧",  # cedilla
}
_SPACING_CLASS = "".join(_SPACING)
_AFTER_RE = re.compile(f"([A-Za-z])([{_SPACING_CLASS}])")
_BEFORE_RE = re.compile(f"([{_SPACING_CLASS}])([A-Za-z])")


def _compose(letter: str, mark: str) -> str | None:
    out = unicodedata.normalize("NFC", letter + _SPACING[mark])
    return out if len(out) == 1 else None


def _accent_order(texts) -> str:
    """Does the spacing accent follow or precede its letter in this book?"""
    after = before = 0
    for t in texts:
        if not any(ch in t for ch in _SPACING):
            continue
        after += sum(1 for m in _AFTER_RE.finditer(t) if _compose(m.group(1), m.group(2)))
        before += sum(1 for m in _BEFORE_RE.finditer(t) if _compose(m.group(2), m.group(1)))
    if after == before == 0:
        return ""
    return "after" if after >= before else "before"


def _fix_accents(text: str, order: str) -> tuple[str, int]:
    hits = 0

    def after(m: re.Match) -> str:
        nonlocal hits
        c = _compose(m.group(1), m.group(2))
        if c:
            hits += 1
            return c
        return m.group(0)

    def before(m: re.Match) -> str:
        nonlocal hits
        c = _compose(m.group(2), m.group(1))
        if c:
            hits += 1
            return c
        return m.group(0)

    if order == "after":
        text = _AFTER_RE.sub(after, text)
    elif order == "before":
        text = _BEFORE_RE.sub(before, text)
    return text, hits


def _fix_quotes(text: str) -> tuple[str, int]:
    if "‘‘" not in text and "’’" not in text:
        return text, 0
    n = text.count("‘‘") + text.count("’’")
    # three in a row: a single quote nested against a double quote
    text = text.replace("‘‘‘", "“‘").replace("’’’", "’”")
    text = text.replace("‘‘", "“").replace("’’", "”")
    return text, n


def apply_textfix(ing: Ingested) -> dict[str, int]:
    """Repair span text in place. Returns hit counts per rule."""
    counts: Counter[str] = Counter()
    spans = [s for pg in ing.pages for ln in pg.lines for s in ln.spans]

    # Font instances where figures are symbol-mapped: symbols occur and plain
    # digits never do.
    sym: Counter[tuple[str, float]] = Counter()
    dig: Counter[tuple[str, float]] = Counter()
    for s in spans:
        key = (s.font, round(s.size, 1))
        if _SYMBOL_RE.search(s.text):
            sym[key] += len(_SYMBOL_RE.findall(s.text))
        dig[key] += sum(ch.isdigit() for ch in s.text)
    affected = {k for k, n in sym.items() if n >= 5 and dig[k] == 0}

    doubled = sum(s.text.count("‘‘") + s.text.count("’’") for s in spans)
    fix_doubled = doubled >= 20
    order = _accent_order(s.text for s in spans)

    for s in spans:
        t = s.text
        if _ORNAMENT_FONT.search(s.font) and t.strip():
            # printer's ornaments decode as arbitrary letters
            counts["ornaments"] += 1
            s.text = " " if t != t.strip() else ""
            continue
        if (s.font, round(s.size, 1)) in affected and _SYMBOL_RE.search(t):
            counts["symbol-digits"] += len(_SYMBOL_RE.findall(t))
            t = _SYMBOL_RE.sub(lambda m: SYMBOL_DIGITS[m.group(0)], t)
        if _LIG_RE.search(t):
            counts["ligatures"] += len(_LIG_RE.findall(t))
            t = _LIG_RE.sub(lambda m: _LIGATURES[m.group(0)], t)
        if fix_doubled:
            t, n = _fix_quotes(t)
            counts["doubled-quotes"] += n
        if order and any(ch in t for ch in _SPACING):
            t, n = _fix_accents(t, order)
            counts["spacing-accents"] += n
        if _CONTROL_RE.search(t):
            counts["controls"] += len(_CONTROL_RE.findall(t))
            t = _CONTROL_RE.sub("", t)
        nfc = unicodedata.normalize("NFC", t)
        if nfc != t:
            counts["nfc"] += 1
            t = nfc
        s.text = t
    result = dict(counts)
    result["symbol-digit-fonts"] = len(affected)
    return result
