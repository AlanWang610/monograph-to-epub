"""Text of scanned pages, from the HTML that Marker's vision model returns.

A scanned page has no text layer worth trusting, so its words come from
OCR. Marker hands back one piece of HTML per block, with ``<sup>``, ``<i>``
and ``<b>`` marking what the typesetter raised or slanted and ``<br>`` where
a line break is part of the text, as in verse. There is no line geometry.

This module turns that HTML into the same ``Line`` and ``Span`` objects the
text layer yields for a born-digital page, so the rest of stage 2 runs
unchanged. One line stands for one paragraph, or for one line of a passage
broken with ``<br>``. Line boxes are made up by slicing the block's box
evenly; they carry order and the block's left and right edges, nothing more.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from m2e import model as M

NOMINAL_SIZE = 10.0  # every OCR span gets this size: font size is not known
FONT = "ocr"
_WS = re.compile(r"\s+")
_LEADING_NUMBER = re.compile(r"^\s*\(?[0-9]{1,3}[.)]?\s")

_BLOCK_TAGS = frozenset(
    "p h1 h2 h3 h4 h5 h6 li tr div pre blockquote caption dd dt figcaption".split()
)
_STYLE = {"i": M.F_ITALIC, "em": M.F_ITALIC, "b": M.F_BOLD, "strong": M.F_BOLD, "sup": M.F_SUPER}
_INLINE_TAGS = frozenset("i em b strong sup sub u del small big span a code math chem font".split())


@dataclass
class OcrPara:
    tag: str  # the element that opened the paragraph: p, h1, li, tr ...
    lines: list[list[tuple[str, int]]] = field(default_factory=lambda: [[]])  # (text, flags)
    number: int = 0  # position in an ordered list, 0 if not in one

    @property
    def text(self) -> str:
        return " ".join("".join(t for t, _ in line) for line in self.lines)


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paras: list[OcrPara] = []
        self.cur: OcrPara | None = None
        self.styles: list[int] = []
        self.lists: list[list] = []  # [tag, counter]
        self.heading = False

    def _flags(self) -> int:
        flags = 0
        for f in self.styles:
            flags |= f
        return flags

    def _close(self) -> None:
        cur, self.cur = self.cur, None
        if cur is None:
            return
        lines = []
        for line in cur.lines:
            if "".join(t for t, _ in line).strip():
                lines.append(line)
        if not lines:
            return
        cur.lines = lines
        if cur.number and not _LEADING_NUMBER.match(cur.text):
            # an ordered list prints its numbers; the HTML leaves them out
            cur.lines[0].insert(0, (f"{cur.number}. ", 0))
        self.paras.append(cur)

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _BLOCK_TAGS:
            self._close()
            self.cur = OcrPara(tag)
            self.heading = tag[0] == "h" and tag[1:].isdigit()
            if tag == "li" and self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.cur.number = self.lists[-1][1]
        elif tag in ("ol", "ul"):
            self._close()
            start = dict(attrs).get("start") or "1"
            self.lists.append([tag, int(start) - 1 if start.isdigit() else 0])
        elif tag == "br":
            if self.cur is not None:
                if self.heading:
                    self.cur.lines[-1].append((" ", 0))  # a title set on two lines
                else:
                    self.cur.lines.append([])
        elif tag in ("td", "th"):
            if self.cur is not None and self.cur.lines[-1]:
                self.cur.lines[-1].append(("   ", 0))  # a gap, as between a title and its page
        elif tag in _INLINE_TAGS:
            self.styles.append(_STYLE.get(tag, 0))

    def handle_endtag(self, tag: str) -> None:
        if tag in _BLOCK_TAGS:
            self._close()
            self.heading = False
        elif tag in ("ol", "ul"):
            self._close()
            if self.lists:
                self.lists.pop()
        elif tag in _INLINE_TAGS and self.styles:
            self.styles.pop()

    def handle_data(self, data: str) -> None:
        text = _WS.sub(" ", data)
        if not text:
            return
        if self.cur is None:
            if not text.strip():
                return
            self.cur = OcrPara("p")
        self.cur.lines[-1].append((text, self._flags()))


def parse_html(html: str) -> list[OcrPara]:
    """The paragraphs of one block's HTML, each split into lines at ``<br>``."""
    parser = _Parser()
    parser.feed(html or "")
    parser.close()
    parser._close()
    for para in parser.paras:
        for line in para.lines:
            # trim the edges of each line; inner spacing is the text's own
            while line and not line[0][0].strip():
                line.pop(0)
            while line and not line[-1][0].strip():
                line.pop()
            if line:
                line[0] = (line[0][0].lstrip(), line[0][1])
                line[-1] = (line[-1][0].rstrip(), line[-1][1])
    return [p for p in parser.paras if any(p.lines)]


def block_lines(block: M.Block) -> list[M.Line]:
    """Lines for a block of a scanned page, built from its HTML."""
    paras = parse_html(block.html)
    total = sum(len(p.lines) for p in paras)
    if not total:
        return []
    x0, y0, x1, y1 = block.bbox
    step = (y1 - y0) / total
    out: list[M.Line] = []
    k = 0
    for para in paras:
        font = f"{FONT}-{para.tag}"
        for i, segments in enumerate(para.lines):
            if not segments:
                continue
            top = y0 + k * step
            bbox = (x0, top, x1, top + step)
            spans = [
                M.Span(text, font, NOMINAL_SIZE, flags, bbox, top + 0.8 * step)
                for text, flags in segments
            ]
            out.append(M.Line(block.page, bbox, spans, ocr=True, starts_para=i == 0))
            k += 1
    return out
