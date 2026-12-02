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
FOOT = 8.0  # footnote type
FOOT_BOTTOM = 590.0  # baseline of the last line of a full page
LEADING = 1.3

_MARK = re.compile(r"\^(\d+)\^")

WORDS = (
    "river harbor market ledger season letter village archive record winter "
    "carried written counted gathered quiet narrow early later between along "
    "the a of and in to with from by"
).split()


def ocr_text(lines: list[str], verse: bool = False) -> str:
    """The lines of a block as an OCR model would write them.

    Prose is rejoined and a word hyphenated at a line end is made whole.
    A raised figure ``^12^`` becomes ``<sup>12</sup>``. Verse keeps its
    lines, separated by ``<br/>``.
    """
    if verse:
        text = "<br/>".join(lines)
    else:
        text = ""
        for line in lines:
            if text.endswith("-") and line[:1].islower():
                text = text[:-1] + line
            else:
                text = f"{text} {line}" if text else line
    return _MARK.sub(lambda m: f"<sup>{m.group(1)}</sup>", text)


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
            self._record(
                "PageHeader",
                (x, HEAD_Y - 8, x + length, HEAD_Y + 2),
                f"<p>{text}</p>",
                f'<p></p><p block-type="PageHeader">{text}</p>',
            )
        return idx

    def bookmark(self, title: str, level: int = 1) -> None:
        self.toc.append([level, title, self.page.number + 1])

    def _record(self, btype: str, bbox, html: str, ocr_html: str | None = None) -> None:
        idx = self.page.number
        x0, y0, x1, y1 = bbox
        self.blocks[idx].append(
            {
                "id": f"/page/{idx}/{btype}/{len(self.blocks[idx])}",
                "block_type": btype,
                "html": html,
                # what an OCR model would return for this block: the words,
                # with markup, where ``html`` above only stands in for them
                "ocr_html": html if ocr_html is None else ocr_html,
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
        verse: bool = False,
    ) -> None:
        """One paragraph block from pre-broken lines.

        ``verse`` says the line breaks belong to the text, which an OCR model
        reports with ``<br>``.
        """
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
        tag = "h2" if btype == "SectionHeader" else "p"
        self._record(
            btype,
            (left, y0, max(x1, RIGHT), self.y - size * LEADING + 3),
            f'<p block-type="Text"{cls}>…</p>',
            f"<{tag}>{ocr_text(lines, verse)}</{tag}>",
        )
        self.y += 2

    def space(self, pts: float = 10.0) -> None:
        self.y += pts

    def foot_area(
        self,
        rows: list[str | list[str]],
        size: float = FOOT,
        hang: float = 9.0,
        btype: str = "Footnote",
    ) -> None:
        """The footnotes of a page: one block that ends at the foot of the text.

        Each row is one printed line. A line that opens a note starts with
        its raised number, ``^3^``, at the margin; the lines after it hang.
        A row given as a list holds several short notes set side by side.
        A row that starts with "> " opens a new paragraph inside a note.
        """
        self.y = FOOT_BOTTOM - size * LEADING * (len(rows) - 1)
        y0 = self.y - size
        x1 = LEFT
        flat: list[str] = []
        for row in rows:
            pieces = row if isinstance(row, list) else [row]
            x = LEFT if pieces[0].startswith(("^", "*")) else LEFT + hang
            if pieces[0].startswith("> "):
                pieces = [pieces[0][2:]]
                x += 10.0
            for piece in pieces:
                x = self._draw_line(x, piece, "tiro", size) + 3 * size
                flat.append(piece)
            x1 = max(x1, x - 3 * size)
            self.y += size * LEADING
        self._record(
            btype,
            (LEFT, y0, max(x1, RIGHT), self.y - size * LEADING + 3),
            f'<p block-type="{btype}">…</p>',
            f"<p>{ocr_text(flat)}</p>",
        )

    def stamp(self, text: str) -> None:
        """A line in the bottom margin, as a platform stamps each page it serves."""
        y = HEIGHT - 28
        self.page.insert_text((LEFT, y), text, fontname="helv", fontsize=7)
        length = pymupdf.get_text_length(text, "helv", 7)
        self._record("Text", (LEFT, y - 7, LEFT + length, y + 2), f"<p>{text}</p>")

    # ---- output ---------------------------------------------------------------

    def marker_json(self, ocr: bool = False) -> dict:
        """Marker's block tree: for the text layer, or as OCR would return it."""
        children = []
        for idx in range(self.doc.page_count):
            blocks = self.blocks.get(idx, [])
            if ocr:
                blocks = [dict(b, html=b["ocr_html"]) for b in blocks]
            children.append(
                {
                    "id": f"/page/{idx}/Page/0",
                    "block_type": "Page",
                    "html": "",
                    "polygon": [[0, 0], [WIDTH, 0], [WIDTH, HEIGHT], [0, HEIGHT]],
                    "children": blocks,
                }
            )
        return {"block_type": "Document", "children": children}

    def save(self, path: Path) -> Path:
        if self.toc:
            self.doc.set_toc(self.toc)
        self.doc.save(path)
        return path

    def save_scan(self, path: Path, two_up: bool = False) -> Path:
        """Save the book as a scan: each page one image, no text, no bookmarks."""
        out = pymupdf.open()
        for page in self.doc:
            pix = page.get_pixmap(dpi=100, colorspace=pymupdf.csGRAY)
            width = WIDTH * (2.4 if two_up else 1)
            new = out.new_page(width=width, height=HEIGHT)
            new.insert_image(new.rect, pixmap=pix, keep_proportion=False)
        out.save(path)
        return path


def endnote_book(contents: bool = False) -> SynthBook:
    """A seven-page book: title page, two chapters, a notes section.

    It exercises running heads with folios, a chapter opener, superscript
    markers, a word hyphenated at a line end, a paragraph and a hyphenated
    word that both cross a page break, and notes with a first-line indent.

    ``contents`` adds a printed Contents page, which is all a scan has to
    find its chapters by.
    """
    b = SynthBook()

    b.new_page()  # 0: title page
    b.heading("A Synthetic Monograph", size=20)
    b.lines(["Test Author"], indent=0)
    if contents:
        b.new_page()
        b.heading("Contents")
        b.lines(
            ["Introduction     1", "1. The Harbor Ledgers     3", "Notes     5"],
            indent=0,
            verse=True,
        )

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


def chapter_notes_book() -> SynthBook:
    """Three essays whose notes are printed at the end of each.

    The first essay's notes open with an unnumbered acknowledgment and are
    followed by a list of references, which belongs to the body.
    """
    b = SynthBook()
    b.new_page()  # 0: title page
    b.heading("A Volume of Essays", size=20)
    b.lines(["Edited by Test Editor"], indent=0)

    b.new_page()  # 1
    b.bookmark("1. The Harbor Ledgers")
    b.heading("1")
    b.heading("The Harbor Ledgers")
    b.lines(filler(9, 1) + ["and the first claim rests on the ledger.^1^"], indent=0)
    b.lines(filler(9, 2) + ["and a second claim follows it.^2^"])

    b.new_page(head="The Harbor Ledgers", folio=2)  # 2
    b.lines(filler(8, 3) + ["and a third claim closes the essay.^3^"], indent=0)
    b.space(14)
    b.lines(["Notes"], indent=0, font="hebo", size=11, btype="SectionHeader")
    b.lines(["* With thanks to the village archive for its patience."], size=SMALL, indent=0)
    b.lines(
        ["1. Harbor ledger for the winter season, folio three,", "kept in the village archive."],
        size=SMALL,
    )
    b.lines(["2. The same ledger, folio nine."], size=SMALL)
    b.lines(["3. A letter carried along the river."], size=SMALL)
    b.space(14)
    b.lines(["References"], indent=0, font="hebo", size=11, btype="SectionHeader")
    b.lines(["Ledger, Harbor. Winter Records. Village Press."], size=SMALL, indent=0)
    b.lines(["Letter, River. Later Records. Village Press."], size=SMALL, indent=0)

    b.new_page()  # 3
    b.bookmark("2. The Market Letters")
    b.heading("2")
    b.heading("The Market Letters")
    b.lines(filler(9, 4) + ["which the first note of this essay records.^1^"], indent=0)
    b.lines(filler(9, 5) + ["and the essay turns to its second source.^2^"])

    b.new_page(head="The Market Letters", folio=4)  # 4
    b.lines(filler(8, 6) + ["and here the essay ends."], indent=0)
    b.space(14)
    b.lines(["Notes"], indent=0, font="hebo", size=11, btype="SectionHeader")
    b.lines(["1. Market record, early season."], size=SMALL)
    b.lines(["2. Archive letter, gathered with the others."], size=SMALL)

    b.new_page()  # 5
    b.bookmark("Afterword")
    b.heading("Afterword")
    b.lines(filler(9, 7) + ["and the volume closes without a note."], indent=0)
    return b


# ---- a book delivered in parts ---------------------------------------------------

STAMP = "Downloaded from books.example.org by a reader on 3 May 2021"
COVER_LINES = [
    "This content was downloaded from books.example.org",
    "All use is subject to the terms and conditions of use",
    "Your use of this archive indicates that you accept the terms",
    "For more information about this book write to the publisher",
]
ESSAYS = ["The Harbor Ledgers", "The Market Letters", "The Winter Archive"]


def _last_page(b: SynthBook, title: str, folio: int, seed: int, stamp: bool) -> None:
    b.new_page(head=title, folio=folio)
    if stamp:
        b.stamp(STAMP)
    b.lines(filler(8, seed + 4) + ["and here the essay ends."], indent=0)
    b.space(14)
    b.lines(["Notes"], indent=0, font="hebo", size=11, btype="SectionHeader")
    b.lines([f"1. Record {seed}, early season."], size=SMALL)
    b.lines([f"2. Letter {seed}, gathered with the others."], size=SMALL)


def essay_part(number: int, cover: bool = True, stamp: bool = True, repeat_prev: bool = False):
    """One essay as its own PDF: three pages, printed 3n-2 to 3n."""
    title = ESSAYS[number - 1]
    first = 3 * number - 2
    seed = 10 * number
    b = SynthBook()
    if cover:
        b.new_page()
        b.lines(["Books Example Archive"], indent=0, font="hebo", size=14, btype="SectionHeader")
        b.space(10)
        b.lines([f"Chapter title: {title}"], indent=0)
        b.lines(COVER_LINES, indent=0)
    if repeat_prev:  # the platform cut this part one page early
        _last_page(b, ESSAYS[number - 2], first - 1, seed - 10, stamp)
    b.new_page()
    if stamp:
        b.stamp(STAMP)
    b.heading(str(number))
    b.heading(title)
    b.lines(filler(9, seed) + [f"and the first claim of essay {number} is made.^1^"], indent=0)
    b.lines(filler(9, seed + 1) + ["and a second claim follows it.^2^"])
    b.new_page(head=title, folio=first + 1)
    if stamp:
        b.stamp(STAMP)
    b.lines(filler(11, seed + 2) + ["and the essay goes on."], indent=0)
    b.lines(filler(10, seed + 3) + ["with more of the same."])
    _last_page(b, title, first + 2, seed, stamp)
    return b


def front_part() -> SynthBook:
    b = SynthBook()
    b.new_page()
    b.heading("A Volume in Parts", size=20)
    b.lines(["Edited by Test Editor"], indent=0)
    b.new_page()
    b.heading("Contents")
    b.lines([f"{i + 1}. {t}     {3 * i + 1}" for i, t in enumerate(ESSAYS)], indent=0)
    return b


def parts_book(folder: Path, skip: tuple[int, ...] = (), **kw) -> dict[str, dict]:
    """Write a book as a folder of PDFs and return Marker's tree for each file.

    File names sort in the wrong order on purpose: essay 1 is ``ch-c.pdf``.
    Essay 2 repeats the last page of essay 1.
    """
    folder.mkdir(parents=True, exist_ok=True)
    names = {1: "ch-c.pdf", 2: "ch-a.pdf", 3: "ch-b.pdf"}
    trees: dict[str, dict] = {}
    front = front_part()
    front.save(folder / "00-front.pdf")
    trees["00-front.pdf"] = front.marker_json()
    for n, name in names.items():
        if n in skip:
            continue
        part = essay_part(n, repeat_prev=(n == 2 and 1 not in skip), **kw)
        part.save(folder / name)
        trees[name] = part.marker_json()
    return trees


def footnote_book() -> SynthBook:
    """Two chapters whose notes sit at the foot of each page.

    Numbers start over with each chapter. The second note of chapter 1 runs
    over to the foot of the next page, where it continues without a number.
    """
    b = SynthBook()

    def foot(lines: list[str]) -> None:
        b.lines(lines, indent=0, size=SMALL, btype="Footnote")

    b.new_page()
    b.heading("A Book with Footnotes", size=20)
    b.lines(["Test Author"], indent=0)
    b.new_page()
    b.heading("Contents")
    b.lines(["1. The Harbor Ledgers     1", "2. The Market Letters     3"], indent=0, verse=True)

    b.new_page()  # printed page 1
    b.heading("1")
    b.heading("The Harbor Ledgers")
    b.lines(filler(8, 1) + ["and the first claim rests on the ledger.^1^"], indent=0)
    b.lines(filler(8, 2) + ["and a second claim follows it.^2^"])
    b.y = 520.0
    foot(["1. Harbor ledger for the winter season, folio three."])
    foot(["2. The same ledger, folio nine, which records a letter that was"])

    b.new_page(head="The Harbor Ledgers", folio=2)
    b.lines(filler(8, 3) + ["and a third claim closes the chapter.^3^"], indent=0)
    b.y = 520.0
    foot(["carried along the river and counted among the later records."])
    foot(["3. A letter gathered with the others."])

    b.new_page()  # printed page 3
    b.heading("2")
    b.heading("The Market Letters")
    b.lines(filler(8, 4) + ["which the first note of this chapter records.^1^"], indent=0)
    b.lines(filler(8, 5) + ["and the chapter turns to its second source.^2^"])
    b.y = 520.0
    foot(["1. Market record, early season."])
    foot(["2. Archive letter, between winter and the market."])

    for k in range(3):  # printed pages 4 to 6, a footnote on each
        b.new_page(head="The Market Letters", folio=4 + k)
        b.lines(filler(8, 6 + k) + [f"and a further claim is made here.^{3 + k}^"], indent=0)
        b.y = 520.0
        foot([f"{3 + k}. Market record number {k}, later season."])

    b.new_page(head="The Market Letters", folio=7)
    b.lines(filler(9, 12) + ["and here the chapter ends."], indent=0)
    return b


def digital_footnote_book() -> SynthBook:
    """A born-digital book with footnotes, set as one publisher sets them.

    Footnotes are small type at the foot of the page, each opening with a
    raised number. The book has what makes them hard to lift out:

    * three short notes set side by side on one line;
    * a note that runs over to the foot of the next page, twice, once onto a
      page that has no note of its own;
    * a line inside a note that happens to begin with the next number;
    * a quotation set in the same small type just above the footnotes;
    * a note marked with an asterisk, not a number;
    * a page whose footnotes Marker labelled as plain text;
    * a note of two paragraphs.

    Numbers start over with each chapter.
    """
    b = SynthBook()
    b.new_page()
    b.heading("A Born-Digital Book with Footnotes", size=20)
    b.lines(["Test Author"], indent=0)

    b.new_page()  # 1: chapter opener
    b.bookmark("1. The Harbor Ledgers")
    b.heading("1")
    b.heading("The Harbor Ledgers")
    b.lines(filler(6, 1) + ["and the first claim rests on the ledger.^1^"], indent=0)
    b.lines(filler(4, 2) + ["a second^2^ and a third claim follow it.^3^"])
    b.lines(filler(4, 3) + ["and a fourth claim needs a longer note.^4^"])
    b.foot_area(
        [
            "* With thanks to the village archive for its patience.",
            [
                "^1^ Harbor ledger, folio three.",
                "^2^ Ibid., folio nine.",
                "^3^ Ibid., folio ten.",
            ],
            "^4^ A letter carried along the river, which the archive keeps in",
            "5 volumes of later records, and which was counted among the",
            "winter papers of the village, a claim that",
        ]
    )

    b.new_page(head="The Harbor Ledgers", folio=2)  # 2
    b.lines(filler(6, 4) + ["and the chapter makes a fifth claim.^5^"], indent=0)
    b.lines(filler(5, 5) + ["and a sixth claim closes the chapter.^6^"])
    b.space(8)
    b.lines(
        ["A quotation set in small type, which belongs to the", "chapter and is not a note."],
        indent=0,
        left=LEFT + 18,
        size=FOOT,
    )
    b.foot_area(
        [
            "the next page completes.",
            "^5^ Market record, early season.",
            "^6^ Archive letter, gathered with the others.",
        ],
        btype="Text",  # Marker missed these
    )

    b.new_page()  # 3: chapter opener
    b.bookmark("2. The Market Letters")
    b.heading("2")
    b.heading("The Market Letters")
    b.lines(filler(6, 6) + ["which the first note of this chapter records.^1^"], indent=0)
    b.lines(filler(5, 7) + ["and the chapter turns to its second source.^2^"])
    b.foot_area(
        [
            "^1^ Market record, later season.",
            "^2^ A note that begins at the foot of this page, runs on past it,",
        ]
    )

    b.new_page(head="The Market Letters", folio=4)  # 4: no note starts here
    b.lines(filler(9, 8) + ["and the page makes no claim of its own."], indent=0)
    b.foot_area(["and ends on a page that has no note of its own."])

    b.new_page(head="The Market Letters", folio=5)  # 5
    b.lines(filler(9, 9) + ["and a last claim ends the chapter.^3^"], indent=0)
    b.foot_area(
        [
            "^3^ The last record of the season, in a note that has",
            "two paragraphs, the first of which ends here.",
            "> The second paragraph of the note opens with an indent",
            "and closes the book.",
        ]
    )
    return b


def per_page_footnote_book() -> SynthBook:
    """One chapter whose footnote numbers start over on every page."""
    b = SynthBook()
    b.new_page()
    b.heading("Footnotes Numbered by the Page", size=20)
    b.lines(["Test Author"], indent=0)

    b.new_page()
    b.bookmark("1. The Harbor Ledgers")
    b.heading("1")
    b.heading("The Harbor Ledgers")
    b.lines(filler(6, 1) + ["and the first claim rests on the ledger.^1^"], indent=0)
    b.lines(filler(5, 2) + ["and a second claim follows it.^2^"])
    b.foot_area(["^1^ Harbor ledger, folio three.", "^2^ The same ledger, folio nine."])

    b.new_page(head="The Harbor Ledgers", folio=2)
    b.lines(filler(8, 3) + ["and this page makes one claim.^1^"], indent=0)
    b.foot_area(["^1^ Market record, early season."])

    b.new_page(head="The Harbor Ledgers", folio=3)
    b.lines(filler(6, 4) + ["and the last page makes a claim.^1^"], indent=0)
    b.lines(filler(5, 5) + ["a second^2^ and then a third.^3^"])
    b.foot_area(
        [
            "^1^ Archive letter, gathered with the others.",
            "^2^ Winter record.",
            "^3^ A letter counted among the later records.",
        ]
    )
    return b
