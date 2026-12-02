"""Data model shared by the post-processing modules.

Two layers:

* ``Span`` / ``Line`` / ``Block`` describe what is on the PDF page. Text and
  typography come from the PDF text layer (PyMuPDF); block boundaries, block
  types and reading order come from Marker.
* ``Run`` / ``Para`` / ``Section`` / ``Book`` describe the reflowable book that
  is emitted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

BBox = tuple[float, float, float, float]

# PyMuPDF span flag bits
F_SUPER = 1
F_ITALIC = 2
F_BOLD = 16

# Some typesetting systems give fonts coded names and mark the style only by
# a suffix: "AdvOT1a2b3c4d.I" is an italic, ".B" a bold, and "+20" after
# either is a part of the same font holding extra glyphs.
_DOT_STYLE = re.compile(r"[.](BI|IB|I|B)(?:[+][0-9A-Fa-f]{2})?$")


def _dot_style(font: str) -> str:
    m = _DOT_STYLE.search(font)
    return m.group(1) if m else ""


@dataclass(slots=True)
class Span:
    text: str
    font: str
    size: float
    flags: int
    bbox: BBox
    baseline: float  # y of the text origin

    @property
    def sup(self) -> bool:
        return bool(self.flags & F_SUPER)

    @property
    def italic(self) -> bool:
        return (
            bool(self.flags & F_ITALIC)
            or "Italic" in self.font
            or self.font.endswith(("-It", "Ital", "Obl"))
            or "I" in _dot_style(self.font)
        )

    @property
    def bold(self) -> bool:
        return bool(self.flags & F_BOLD) or "B" in _dot_style(self.font)

    @property
    def smallcaps(self) -> bool:
        f = self.font.lower()
        return "smallcap" in f or f.endswith(("-sc", "sc"))


@dataclass(slots=True)
class Line:
    page: int
    bbox: BBox
    spans: list[Span]
    # True when the line was read from the raw glyphs because the PDF's
    # tagging hid it; such a line carries no soft-hyphen hints.
    loose: bool = False
    # True for a line built from OCR output. It stands for a whole paragraph,
    # or one line of verse, and its box is made up from the block's box.
    ocr: bool = False
    starts_para: bool = False  # OCR only: first line of a paragraph in its block

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)

    @property
    def x0(self) -> float:
        return self.bbox[0]

    @property
    def y0(self) -> float:
        return self.bbox[1]

    @property
    def x1(self) -> float:
        return self.bbox[2]

    @property
    def y1(self) -> float:
        return self.bbox[3]

    @property
    def yc(self) -> float:
        return (self.bbox[1] + self.bbox[3]) / 2

    def dominant(self) -> tuple[str, float]:
        """Font and size carrying the most characters on the line."""
        best: dict[tuple[str, float], int] = {}
        for s in self.spans:
            k = (s.font, round(s.size, 1))
            best[k] = best.get(k, 0) + len(s.text.strip())
        if not best:
            return ("", 0.0)
        return max(best.items(), key=lambda kv: kv[1])[0]

    @property
    def size(self) -> float:
        return self.dominant()[1]


# Block kinds
TEXT = "text"
HEADING = "heading"
HEADER = "header"
FOOTER = "footer"
FOOTNOTE = "footnote"
CAPTION = "caption"
FIGURE = "figure"
TABLE = "table"
LIST = "list"
TOC = "toc"
OTHER = "other"


@dataclass(slots=True)
class Block:
    id: str
    kind: str
    page: int
    bbox: BBox
    lines: list[Line] = field(default_factory=list)
    marker_type: str = ""
    level: int = 0  # heading level from Marker, 0 if not a heading
    continues: bool = False  # Marker says the paragraph continues on the next page
    html: str = ""

    @property
    def text(self) -> str:
        return "\n".join(ln.text for ln in self.lines)

    @property
    def size(self) -> float:
        best: dict[float, int] = {}
        for ln in self.lines:
            for s in ln.spans:
                k = round(s.size, 1)
                best[k] = best.get(k, 0) + len(s.text.strip())
        return max(best.items(), key=lambda kv: kv[1])[0] if best else 0.0


# ---- output layer ---------------------------------------------------------

R_TEXT = "text"
R_NOTEREF = "noteref"
R_PAGEBREAK = "pagebreak"
R_BREAK = "br"


@dataclass(slots=True)
class Run:
    text: str = ""
    italic: bool = False
    bold: bool = False
    sup: bool = False
    smallcaps: bool = False
    kind: str = R_TEXT
    ref: str = ""  # noteref: note id; pagebreak: printed label
    cand: int = 0  # candidate note number carried by this run, 0 if none
    strength: int = 0  # 3 superscript, 2 symbol-substituted superscript, 1 inline digits

    def same_style(self, other: Run) -> bool:
        return (
            self.kind == R_TEXT
            and other.kind == R_TEXT
            and not self.cand
            and not other.cand
            and (self.italic, self.bold, self.sup, self.smallcaps)
            == (other.italic, other.bold, other.sup, other.smallcaps)
        )


P_PARA = "p"
P_HEADING = "heading"
P_QUOTE = "blockquote"
P_VERSE = "verse"
P_CAPTION = "caption"
P_FIGURE = "figure"
P_LIST = "list"


@dataclass(slots=True)
class Para:
    kind: str
    runs: list[Run] = field(default_factory=list)
    level: int = 0
    page: int = 0  # PDF page index where the paragraph starts
    block_ids: list[str] = field(default_factory=list)
    indent: bool = False  # first-line indent in print
    image: str = ""  # figure: file name under images/
    alt: str = ""
    size: float = 0.0
    x0: float = 0.0
    y0: float = 0.0
    inset: float = 0.0  # left offset from the page's text margin, in points
    # inset of the lines after the first; None while only one line is known
    cont_inset: float | None = None
    cls: str = ""  # extra CSS class

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs if r.kind in (R_TEXT, R_NOTEREF))

    @property
    def plain(self) -> str:
        return "".join(r.text for r in self.runs if r.kind == R_TEXT)


@dataclass(slots=True)
class Note:
    number: str  # printed marker, number or symbol
    paras: list[Para]
    page: int
    group: int = -1
    id: str = ""
    linked: bool = False


@dataclass(slots=True)
class NoteGroup:
    title: str
    notes: list[Note]
    page: int
    section: int = -1  # index of the body section this group belongs to
    on_page: bool = False  # footnotes: each note is printed on the page that cites it


# Section roles
FRONT = "front"
PART = "part"
CHAPTER = "chapter"
BACK = "back"
NOTES = "notes"
BIBLIO = "bibliography"
INDEX = "index"
COVER = "cover"


@dataclass(slots=True)
class Section:
    title: str
    role: str
    start: int  # first PDF page index
    end: int  # last PDF page index, inclusive
    number: str = ""  # chapter number if any
    level: int = 1
    epub_type: str = ""
    paras: list[Para] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    slug: str = ""
    start_y: float = 0.0  # where on the start page this section begins
    title_from: str = ""  # bookmarks | contents | parts | override
    byline: str = ""  # chapter author, in an edited volume


@dataclass
class Book:
    slug: str
    title: str
    authors: list[str]
    publisher: str = ""
    date: str = ""
    isbn: str = ""
    language: str = "en"
    sections: list[Section] = field(default_factory=list)
    page_labels: list[str] = field(default_factory=list)
    cover: str = ""
