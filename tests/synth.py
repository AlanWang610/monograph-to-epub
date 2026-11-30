"""Synthetic books for tests.

Builds a small PDF with PyMuPDF and, alongside it, the block tree Marker
would report for it, so the pipeline can be exercised without Marker and
without any real book. All text here is written for the tests.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

WIDTH, HEIGHT = 432.0, 648.0
LEFT, RIGHT = 54.0, 378.0
TOP = 72.0
HEAD_Y = 40.0
BODY, SMALL = 10.0, 9.0
LEADING = 1.3

_MARK = re.compile(r"\^(\d+)\^")

WORDS = (
    "river harbor market ledger season letter village archive record winter "
    "carried written counted gathered quiet narrow early later between along "
    "the a of and in to with from by"
).split()


def filler(n_lines: int, seed: int = 0, width: int = 9) -> list[str]:
    """Deterministic lines of plain prose, each ending mid-sentence."""
    out = []
    k = seed
    for _ in range(n_lines):
        words = []
        for _ in range(width):
            k = (k * 31 + 7) % 997
            words.append(WORDS[k % len(WORDS)])
        out.append(" ".join(words))
    return out


class SynthBook:
    def __init__(self) -> None:
        self.doc = pymupdf.open()
        self.page: pymupdf.Page | None = None
        self.y = TOP
        self.blocks: dict[int, list[dict]] = {}
        self.toc: list[list] = []

    # ---- pages ---------------------------------------------------------------

    def new_page(self, head: str | None = None, folio: int | None = None) -> int:
        self.page = self.doc.new_page(width=WIDTH, height=HEIGHT)
        self.y = TOP
        idx = self.page.number
        self.blocks[idx] = []
        if head is not None or folio is not None:
            verso = idx % 2 == 0
            text = f"{folio}   {head}" if verso else f"{head}   {folio}"
            length = pymupdf.get_text_length(text, "helv", 8)
            x = LEFT if verso else RIGHT - length
            self.page.insert_text((x, HEAD_Y), text, fontname="helv", fontsize=8)
            self._record("PageHeader", (x, HEAD_Y - 8, x + length, HEAD_Y + 2), f"<p>{text}</p>")
        return idx

    def bookmark(self, title: str, level: int = 1) -> None:
        self.toc.append([level, title, self.page.number + 1])

    def _record(self, btype: str, bbox, html: str) -> None:
        idx = self.page.number
        x0, y0, x1, y1 = bbox
        self.blocks[idx].append(
            {
                "id": f"/page/{idx}/{btype}/{len(self.blocks[idx])}",
                "block_type": btype,
                "html": html,
                "polygon": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                "children": None,
            }
        )

    # ---- text ----------------------------------------------------------------

    def _draw_line(self, x: float, text: str, font: str, size: float) -> float:
        """Draw one line; ``^12^`` becomes a raised superior figure. Returns x1."""
        pos = 0
        for m in _MARK.finditer(text):
            piece = text[pos : m.start()]
            if piece:
                self.page.insert_text((x, self.y), piece, fontname=font, fontsize=size)
                x += pymupdf.get_text_length(piece, font, size)
            digits = m.group(1)
            sup = size * 0.6
            self.page.insert_text((x, self.y - size * 0.35), digits, fontname=font, fontsize=sup)
            x += pymupdf.get_text_length(digits, font, sup)
            pos = m.end()
        tail = text[pos:]
        if tail:
            self.page.insert_text((x, self.y), tail, fontname=font, fontsize=size)
            x += pymupdf.get_text_length(tail, font, size)
        return x

    def heading(self, text: str, size: float = 16.0, font: str = "hebo", gap: float = 30.0) -> None:
        y0 = self.y - size
        x1 = self._draw_line(LEFT, text, font, size)
        self._record("SectionHeader", (LEFT, y0, x1, self.y + 3), f"<h1>{text}</h1>")
        self.y += gap

    def lines(
        self,
        lines: list[str],
        indent: float = 12.0,
        left: float = LEFT,
        size: float = BODY,
        font: str = "tiro",
        hanging: bool = False,
        continues: bool = False,
        btype: str = "Text",
    ) -> None:
        """One paragraph block from pre-broken lines."""
        y0 = self.y - size
        x1 = left
        for i, line in enumerate(lines):
            if hanging:
                x = left if i == 0 else left + indent
            else:
                x = left + indent if i == 0 else left
            x1 = max(x1, self._draw_line(x, line, font, size))
            self.y += size * LEADING
        cls = ' class="has-continuation"' if continues else ""
        self._record(
            btype,
            (left, y0, max(x1, RIGHT), self.y - size * LEADING + 3),
            f'<p block-type="Text"{cls}>…</p>',
        )
        self.y += 2

    def space(self, pts: float = 10.0) -> None:
        self.y += pts

    # ---- output ---------------------------------------------------------------

    def marker_json(self) -> dict:
        children = []
        for idx in range(self.doc.page_count):
            children.append(
                {
                    "id": f"/page/{idx}/Page/0",
                    "block_type": "Page",
                    "html": "",
                    "polygon": [[0, 0], [WIDTH, 0], [WIDTH, HEIGHT], [0, HEIGHT]],
                    "children": self.blocks.get(idx, []),
                }
            )
        return {"block_type": "Document", "children": children}

    def save(self, path: Path) -> Path:
        if self.toc:
            self.doc.set_toc(self.toc)
        self.doc.save(path)
        return path


def endnote_book() -> SynthBook:
    """A seven-page book: title page, two chapters, a notes section.

    It exercises running heads with folios, a chapter opener, superscript
    markers, a word hyphenated at a line end, a paragraph and a hyphenated
    word that both cross a page break, and notes with a first-line indent.
    """
    b = SynthBook()

    b.new_page()  # 0: title page
    b.heading("A Synthetic Monograph", size=20)
    b.lines(["Test Author"], indent=0)

    b.new_page()  # 1: introduction opener, no running head
    b.bookmark("Introduction")
    b.heading("Introduction")
    b.lines(filler(9, 1) + ["and the first claim rests on the ledger.^1^"], indent=0)
    b.lines(
        [
            "A second paragraph breaks a long word, as in the transfor-",
            "mation of the harbor, and goes on to a second claim.^2^",
        ]
        + filler(8, 2)
        + ["and the page ends here in the middle of a sen-"],
        continues=True,
    )

    b.new_page(head="Introduction", folio=2)  # 2
    b.lines(
        ["tence that the next page completes without a new indent."]
        + filler(8, 3)
        + ["so the paragraph closes."],
        indent=0,
    )
    b.lines(filler(9, 4) + ["and a third claim closes the section.^3^"])

    b.new_page()  # 3: chapter opener
    b.bookmark("1. The Harbor Ledgers")
    b.heading("1")
    b.heading("The Harbor Ledgers")
    b.lines(filler(10, 5) + ["which the first note of this chapter records.^1^"], indent=0)
    b.lines(filler(9, 6) + ["and the chapter turns to its second source.^2^"])

    b.new_page(head="The Harbor Ledgers", folio=4)  # 4
    b.lines(filler(11, 7) + ["and here the chapter ends."])
    b.lines(filler(10, 8) + ["with nothing further to add."])

    b.new_page()  # 5: notes opener
    b.bookmark("Notes")
    b.heading("Notes")
    b.lines(["Introduction"], indent=0, font="hebo", size=SMALL, btype="SectionHeader")
    b.lines(
        ["1. Harbor ledger for the winter season, folio three,", "kept in the village archive."],
        size=SMALL,
    )
    b.lines(["2. The same ledger, folio nine."], size=SMALL)
    b.lines(
        ["3. A letter carried along the river, counted among", "the later records, and written in"]
        + filler(6, 9),
        size=SMALL,
    )

    b.new_page(head="Notes", folio=6)  # 6
    b.lines(["Chapter 1"], indent=0, font="hebo", size=SMALL, btype="SectionHeader")
    b.lines(["1. Market record, early season."] + filler(8, 10), size=SMALL)
    b.lines(["2. Archive letter, gathered with the others."] + filler(8, 11), size=SMALL)
    return b
