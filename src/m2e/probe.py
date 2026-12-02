"""Read-only profiling of a PDF with PyMuPDF.

The profile answers the questions the pipeline has to settle before any
conversion: is this file in scope (unencrypted, one book page per sheet), is
it born-digital or scanned, what structure does it carry (bookmarks, page
labels, metadata), and which text-layer quirks will the later stages have to
repair (marker encoding, hyphen encoding, garbled characters).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pymupdf

SOFT_HYPHEN = "\u00ad"

# Superior figures in some older publisher fonts sit on MacRoman symbol slots
# and decode as these math symbols. Observed sequence, in note order.
SYMBOL_DIGITS = {
    "∞": "1",
    "≤": "2",
    "≥": "3",
    "∂": "4",
    "∑": "5",
    "∏": "6",
    "π": "7",
    "∫": "8",
    "Ω": "9",
    "≠": "0",
}
_SYMBOL_RUN = re.compile(f"^[{''.join(SYMBOL_DIGITS)}]+$")
_DIGIT_RUN = re.compile(r"^\d{1,3}$")
# A bare note number glued to the end of a word or closing punctuation.
_INLINE_MARKER = re.compile(r"[A-Za-z][.,;:!?”’)\]]{1,3}\d{1,3}(?=\s|$)")

SUPERSCRIPT_FLAG = 1


class OutOfScopeError(Exception):
    """The PDF is a kind the pipeline does not accept."""


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while data := f.read(chunk):
            h.update(data)
    return h.hexdigest()


def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (
        0x4E00 <= o <= 0x9FFF  # CJK Unified
        or 0x3400 <= o <= 0x4DBF  # Extension A
        or 0x3040 <= o <= 0x30FF  # Hiragana, Katakana
        or 0xAC00 <= o <= 0xD7AF  # Hangul syllables
        or 0x1100 <= o <= 0x11FF  # Hangul jamo
        or 0xF900 <= o <= 0xFAFF  # Compatibility ideographs
        or 0x20000 <= o <= 0x2FA1F  # Extensions B and later
    )


def is_garbled(ch: str) -> bool:
    """Private-use, replacement and unassigned code points."""
    o = ord(ch)
    if o == 0xFFFD or 0xE000 <= o <= 0xF8FF or 0xF0000 <= o <= 0x10FFFF:
        return True
    return unicodedata.category(ch) == "Cn"


@dataclass
class Bookmark:
    level: int
    title: str
    page: int  # 0-based PDF page index


@dataclass
class PdfProfile:
    path: str
    sha256: str
    page_count: int
    encrypted: bool
    metadata: dict[str, str]
    bookmarks: list[Bookmark]
    page_labels: list[str]  # one per page; "" where the PDF defines none
    page_width: float
    page_height: float

    # source: a page that is one image of the printed page is a scanned page,
    # whether or not an OCR text layer comes with it
    image_pages: list[int] = field(default_factory=list)
    textless_pages: int = 0
    wide_pages: int = 0  # pages much wider than tall: two book pages per sheet

    # typography
    body_font: str = ""
    body_size: float = 0.0
    fonts: list[tuple[str, float, int]] = field(default_factory=list)

    # note-marker encoding
    superscript_digit_spans: int = 0
    superscript_symbol_spans: int = 0
    inline_digit_markers: int = 0

    # hyphen encoding
    lines: int = 0
    eol_soft_hyphen: int = 0  # line ends in U+00AD
    eol_hard_hyphen: int = 0  # line ends in "-"
    hyphen_plus_soft: int = 0  # "-" or dash followed by U+00AD anywhere

    # characters
    cjk_chars: int = 0
    cjk_pages: list[int] = field(default_factory=list)
    garbled_chars: int = 0
    garbled_pages: list[int] = field(default_factory=list)
    spacing_breves: int = 0
    doubled_single_quotes: int = 0
    ligatures: int = 0

    images: int = 0

    # ---- derived -----------------------------------------------------

    @property
    def has_bookmarks(self) -> bool:
        return len(self.bookmarks) >= 3

    @property
    def has_page_labels(self) -> bool:
        return sum(1 for x in self.page_labels if x) > self.page_count // 2

    @property
    def scanned_pages(self) -> int:
        return len(self.image_pages)

    @property
    def is_scanned(self) -> bool:
        """Most pages are images of the printed page."""
        return self.page_count > 0 and self.scanned_pages > 0.5 * self.page_count

    @property
    def marker_encoding(self) -> str:
        """How in-text note markers appear in the text layer."""
        sup, sym, inline = (
            self.superscript_digit_spans,
            self.superscript_symbol_spans,
            self.inline_digit_markers,
        )
        if sym >= 20 and sym > sup:
            return "superscript-symbols"
        if sup >= 20:
            return "superscript-digits"
        if inline >= 20:
            return "inline-digits"
        return "none"

    @property
    def hyphen_encoding(self) -> str:
        """What a soft hyphen (U+00AD) means in this text layer.

        ``soft-is-break``   U+00AD at a line end is a line-break hyphen; a
                            plain "-" at a line end is a real hyphen.
        ``soft-marks-real`` every real hyphen or dash is followed by U+00AD;
                            a plain "-" at a line end is a line-break hyphen.
        ``plain``           no soft hyphens; line-end "-" is ambiguous.
        """
        if self.hyphen_plus_soft >= 50 and self.hyphen_plus_soft >= self.eol_soft_hyphen:
            return "soft-marks-real"
        if self.eol_soft_hyphen >= 50:
            return "soft-is-break"
        return "plain"

    def check_in_scope(self) -> None:
        if self.encrypted:
            raise OutOfScopeError("PDF is encrypted (DRM or password). Out of scope.")
        if self.is_scanned and self.wide_pages > 0.5 * self.page_count:
            raise OutOfScopeError(
                f"{self.wide_pages} of {self.page_count} pages are wider than tall: a scan "
                "with two book pages per sheet. Out of scope."
            )

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(
            has_bookmarks=self.has_bookmarks,
            has_page_labels=self.has_page_labels,
            scanned_pages=self.scanned_pages,
            is_scanned=self.is_scanned,
            marker_encoding=self.marker_encoding,
            hyphen_encoding=self.hyphen_encoding,
        )
        return d


IMAGE_PAGE_COVERAGE = 0.85


def is_image_page(page: pymupdf.Page) -> bool:
    """One image covers nearly the whole page: a scan of the printed page.

    Whether text can be selected says nothing: a scan usually carries an OCR
    layer, invisible or drawn over the image.
    """
    area = page.rect.width * page.rect.height
    if area <= 0:
        return False
    for im in page.get_image_info():
        r = pymupdf.Rect(im["bbox"]) & page.rect
        if r.get_area() / area >= IMAGE_PAGE_COVERAGE:
            return True
    return False


def probe(path: str | Path) -> PdfProfile:
    path = Path(path)
    doc = pymupdf.open(path)
    try:
        n = doc.page_count
        encrypted = bool(doc.is_encrypted or doc.needs_pass)
        meta = {k: v for k, v in (doc.metadata or {}).items() if v}
        bookmarks = [
            Bookmark(level=lvl, title=str(title).strip(), page=max(0, pg - 1))
            for lvl, title, pg, *_ in doc.get_toc()
        ]
        has_label_rules = bool(doc.get_page_labels())
        labels = [doc[i].get_label() if has_label_rules else "" for i in range(n)]
        mid = doc[min(n - 1, n // 2)].rect

        prof = PdfProfile(
            path=str(path),
            sha256=sha256_file(path),
            page_count=n,
            encrypted=encrypted,
            metadata=meta,
            bookmarks=bookmarks,
            page_labels=labels,
            page_width=round(mid.width, 1),
            page_height=round(mid.height, 1),
        )
        if encrypted:
            return prof

        fonts: Counter[tuple[str, float]] = Counter()
        seen_images: set[int] = set()
        flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
        for pno in range(n):
            page = doc[pno]
            if is_image_page(page):
                prof.image_pages.append(pno)
            if page.rect.width > 1.15 * page.rect.height:
                prof.wide_pages += 1
            page_chars = 0
            page_cjk = 0
            page_garbled = 0
            for block in page.get_text("dict", flags=flags)["blocks"]:
                for line in block.get("lines", []):
                    text = "".join(s["text"] for s in line["spans"])
                    stripped = text.rstrip()
                    if not stripped:
                        continue
                    prof.lines += 1
                    if stripped.endswith(SOFT_HYPHEN):
                        prof.eol_soft_hyphen += 1
                    elif stripped.endswith("-"):
                        prof.eol_hard_hyphen += 1
                    prof.hyphen_plus_soft += len(re.findall(f"[-\u2010–—]{SOFT_HYPHEN}", text))
                    prof.inline_digit_markers += len(_INLINE_MARKER.findall(text))
                    prof.spacing_breves += text.count("˘")
                    prof.doubled_single_quotes += text.count("‘‘") + text.count("’’")
                    for span in line["spans"]:
                        t = span["text"]
                        fonts[(span["font"], round(span["size"], 1))] += len(t)
                        ts = t.strip()
                        if span["flags"] & SUPERSCRIPT_FLAG and ts:
                            if _DIGIT_RUN.match(ts):
                                prof.superscript_digit_spans += 1
                            elif _SYMBOL_RUN.match(ts):
                                prof.superscript_symbol_spans += 1
                        for ch in t:
                            page_chars += 1
                            if is_cjk(ch):
                                page_cjk += 1
                            elif 0xFB00 <= ord(ch) <= 0xFB06:
                                prof.ligatures += 1
                            elif not ch.isspace() and is_garbled(ch):
                                page_garbled += 1
            if page_chars < 20 and not page.get_images():
                pass  # blank page
            if page_chars < 20 and page.get_images():
                prof.textless_pages += 1
            if page_cjk:
                prof.cjk_chars += page_cjk
                prof.cjk_pages.append(pno)
            if page_garbled:
                prof.garbled_chars += page_garbled
                prof.garbled_pages.append(pno)
            for im in page.get_images(full=True):
                if im[0] not in seen_images:
                    seen_images.add(im[0])
        prof.images = len(seen_images)
        prof.fonts = [(f, s, c) for (f, s), c in fonts.most_common(12)]
        if prof.fonts:
            prof.body_font, prof.body_size = prof.fonts[0][0], prof.fonts[0][1]
        return prof
    finally:
        doc.close()


def format_profile(p: PdfProfile) -> str:
    """Human-readable summary for ``m2e probe``."""
    labelled = sum(1 for x in p.page_labels if x)
    sample = [x for x in p.page_labels if x][:1] + [x for x in p.page_labels if x][-1:]
    lines = [
        f"file            {Path(p.path).name}",
        f"sha256          {p.sha256[:16]}…",
        f"pages           {p.page_count}  ({p.page_width:g} × {p.page_height:g} pt)",
        f"title           {p.metadata.get('title', '—')}",
        f"author          {p.metadata.get('author', '—')}",
        f"producer        {p.metadata.get('producer', '—')}",
        f"encrypted       {'yes' if p.encrypted else 'no'}",
        f"source          {'scanned' if p.is_scanned else 'born-digital'}"
        f"  ({p.scanned_pages} of {p.page_count} pages are page images)",
        f"bookmarks       {len(p.bookmarks)}"
        + (f"  (levels {sorted({b.level for b in p.bookmarks})})" if p.bookmarks else ""),
        f"page labels     {labelled}/{p.page_count}"
        + (f"  ({' … '.join(sample)})" if sample else ""),
        f"body font       {p.body_font} {p.body_size:g} pt",
        f"note markers    {p.marker_encoding}  "
        f"(sup digits {p.superscript_digit_spans}, sup symbols {p.superscript_symbol_spans}, "
        f"inline digits {p.inline_digit_markers})",
        f"hyphen encoding {p.hyphen_encoding}  "
        f"(EOL soft {p.eol_soft_hyphen}, EOL hard {p.eol_hard_hyphen}, "
        f"hyphen+soft {p.hyphen_plus_soft})",
        f"CJK chars       {p.cjk_chars}"
        + (f"  (PDF pages {[x + 1 for x in p.cjk_pages[:10]]})" if p.cjk_pages else ""),
        f"garbled chars   {p.garbled_chars}"
        + (f"  (PDF pages {[x + 1 for x in p.garbled_pages[:10]]})" if p.garbled_pages else ""),
        f"text quirks     spacing breves {p.spacing_breves}, doubled quotes "
        f"{p.doubled_single_quotes}, ligatures {p.ligatures}",
        f"images          {p.images}",
    ]
    return "\n".join(lines)
