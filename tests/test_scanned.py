"""Scanned books: page images, with the text read by OCR.

No OCR runs here. The block tree handed to the pipeline is what Marker's
vision model returns: HTML per block, with ``<sup>`` on note markers and
``<br>`` where a line break belongs to the text.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from synth import SMALL, SynthBook, endnote_book, filler

from m2e import model as M
from m2e.marker_run import chunk_ranges, merge_chunks, merge_marker_pages
from m2e.pipeline import OCR_NOTICE, Options, convert
from m2e.probe import probe
from m2e.stage2.ocrtext import block_lines, parse_html


def _convert(book: SynthBook, tmp_path: Path, fake_marker, have_java, **kw):
    pdf = book.save_scan(tmp_path / "scan.pdf")
    fake_marker(book.marker_json(ocr=True))
    opts = Options(work=tmp_path / "work", books_dir=tmp_path / "books", epubcheck=have_java, **kw)
    return convert(pdf, opts, log=lambda *_: None)


def _epub_text(epub: Path) -> str:
    with zipfile.ZipFile(epub) as z:
        return "\n".join(
            z.read(n).decode("utf-8")
            for n in z.namelist()
            if n.startswith("EPUB/text/") and n.endswith(".xhtml")
        )


# ---- the OCR text adapter --------------------------------------------------------


def test_html_markup_becomes_span_flags():
    paras = parse_html("<p>A claim.<sup>12</sup> Then <i>a title</i> and <b>bold</b>.</p>")
    assert len(paras) == 1 and len(paras[0].lines) == 1
    line = paras[0].lines[0]
    assert ("12", M.F_SUPER) in line
    assert ("a title", M.F_ITALIC) in line
    assert ("bold", M.F_BOLD) in line
    assert paras[0].text == "A claim.12 Then a title and bold."


def test_line_breaks_are_kept_in_text_and_folded_in_headings():
    verse = parse_html("<p>first line<br/>second line<br>third line</p>")
    assert [len(p.lines) for p in verse] == [3]
    heading = parse_html("<h1>A Title Set<br/>on Two Lines</h1>")
    assert len(heading[0].lines) == 1
    assert heading[0].text == "A Title Set on Two Lines"


def test_ordered_list_items_get_their_numbers_back():
    paras = parse_html('<ol start="7"><li>Seventh note.</li><li>8. Already numbered.</li></ol>')
    assert [p.text for p in paras] == ["7. Seventh note.", "8. Already numbered."]


def test_table_rows_become_lines_with_a_gap_before_the_page_number():
    paras = parse_html("<table><tr><td>Introduction</td><td>1</td></tr></table>")
    assert paras[0].text == "Introduction   1"


def test_empty_wrappers_are_dropped():
    assert [p.text for p in parse_html('<p></p><p block-type="PageHeader">12</p>')] == ["12"]


def test_block_lines_carry_order_and_paragraph_starts():
    block = M.Block(
        id="p0-0", kind=M.TEXT, page=0, bbox=(50.0, 100.0, 350.0, 160.0),
        html="<p>one<br/>two</p><p>three</p>",
    )  # fmt: skip
    lines = block_lines(block)
    assert [ln.text for ln in lines] == ["one", "two", "three"]
    assert [ln.starts_para for ln in lines] == [True, False, True]
    assert all(ln.ocr and ln.x0 == 50.0 and ln.x1 == 350.0 for ln in lines)
    assert lines[0].y0 < lines[1].y0 < lines[2].y0


# ---- chunks ------------------------------------------------------------------------


def test_chunk_ranges_cover_every_page_once():
    assert chunk_ranges(120, 50) == [(0, 49), (50, 99), (100, 119)]
    assert chunk_ranges(50, 50) == [(0, 49)]
    assert chunk_ranges(0, 50) == []


def test_chunks_and_parts_merge_by_page_number():
    def tree(pages):
        return {"children": [{"id": f"/page/{i}/Page/0", "tag": i} for i in pages]}

    class Result:
        def __init__(self, t):
            self.t = t

        def load(self):
            return self.t

    merged = merge_chunks([Result(tree([2, 3])), Result(tree([0, 1]))], 4)
    assert [n["tag"] for n in merged["children"]] == [0, 1, 2, 3]
    # a book in parts: the second part's page 0 is dropped as a cover sheet
    joined = merge_marker_pages([tree([0, 1]), tree([0, 1, 2])], [(0, 0), (0, 1), (1, 1), (1, 2)])
    assert [n["tag"] for n in joined["children"]] == [0, 1, 1, 2]
    assert [n["id"].split("/")[2] for n in joined["children"]] == ["0", "1", "2", "3"]


# ---- end to end -------------------------------------------------------------------


def test_scan_is_detected(tmp_path):
    profile = probe(endnote_book(contents=True).save_scan(tmp_path / "scan.pdf"))
    assert profile.is_scanned
    assert profile.scanned_pages == profile.page_count
    assert not profile.has_bookmarks


def test_scanned_book_converts(tmp_path, fake_marker, have_java):
    result = _convert(endnote_book(contents=True), tmp_path, fake_marker, have_java)
    report = result.report
    assert report.passed, [f"{c.name}: {c.detail} {c.items}" for c in report.hard_failures]
    assert report.stats["source_kind"] == "scanned"
    assert report.stats["pages_read_by_ocr"] == report.stats["pages"]
    assert report.stats["structure_source"] == "contents"
    groups = {g["section"]: (g["notes"], g["linked"]) for g in report.stats["note_groups"]}
    assert groups == {"Introduction": (3, 3), "1. The Harbor Ledgers": (2, 2)}
    assert "Pages read by OCR" in [c.name for c in report.checks]

    text = _epub_text(result.epub)
    assert "transformation of the harbor" in text
    # a paragraph split by a page break is rejoined on the evidence of its words
    assert report.stats["paragraphs_joined_across_pages"] >= 1
    assert re.search(
        r"sentence<span class=\"pagebreak\"[^>]*>2</span> that the next page completes", text
    )
    # running heads are gone, and the reader is told the text is OCR
    assert "Introduction   2" not in text and "2   Introduction" not in text
    assert OCR_NOTICE in text


def test_scan_page_numbers_come_from_the_running_heads(tmp_path, fake_marker, have_java):
    result = _convert(endnote_book(contents=True), tmp_path, fake_marker, have_java)
    with zipfile.ZipFile(result.epub) as z:
        nav = z.read("EPUB/nav.xhtml").decode("utf-8")
    labels = re.findall(r'#pg-[^"]+">([^<]+)</a>', nav)
    assert labels[:4] == ["1", "2", "3", "4"]


def test_lost_marker_does_not_block_a_scanned_book(tmp_path, fake_marker, have_java):
    """OCR missed a note marker: the book is still built and the report says so."""
    book = endnote_book(contents=True)
    tree = book.marker_json(ocr=True)
    lost = 0
    for page in tree["children"]:
        for block in page["children"]:
            if "<sup>2</sup>" in block["html"] and not lost:
                block["html"] = block["html"].replace("<sup>2</sup>", "")
                lost += 1
    assert lost == 1
    pdf = book.save_scan(tmp_path / "scan.pdf")
    fake_marker(tree)
    opts = Options(work=tmp_path / "work", books_dir=tmp_path / "books", epubcheck=have_java)
    result = convert(pdf, opts, log=lambda *_: None)

    assert result.report.passed and result.epub is not None
    flagged = {c.name for c in result.report.soft_failures}
    assert "Marker set equals note set in each chapter" in flagged
    info = {c.name: c.detail for c in result.report.checks if c.kind == "info"}
    assert info["Notes with no marker found in the text"].startswith("1 of 5")
    # the note is still there, without a link back
    text = _epub_text(result.epub)
    assert text.count('<aside class="note"') == 5
    assert text.count('class="noteref"') == 4


def test_verse_keeps_its_lines(tmp_path, fake_marker, have_java):
    b = SynthBook()
    b.new_page()
    b.heading("A Book of Verse", size=20)
    b.new_page()
    b.heading("Contents")
    b.lines(["Harbor Song     1", "Market Song     2", "Winter Song     3"], indent=0, verse=True)
    for n, title in enumerate(["Harbor Song", "Market Song", "Winter Song"]):
        b.new_page()
        b.heading(title)
        b.lines(
            ["the river carried the letter", "early along the narrow harbor", "and the ledger"],
            indent=0,
            verse=True,
        )
        b.lines(
            [f"a quiet season, counted {n}", "between winter and the market"], indent=0, verse=True
        )
    result = _convert(b, tmp_path, fake_marker, have_java)
    assert result.report.passed
    assert result.report.stats["verse_passages"] == 6
    text = _epub_text(result.epub).replace("<br />", "<br/>")
    assert (
        '<p class="verse">the river carried the letter<br/>early along the narrow harbor'
        "<br/>and the ledger</p>" in text
    )


def test_inset_block_on_a_scan_is_a_quotation(tmp_path, fake_marker, have_java):
    b = endnote_book(contents=True)
    b.new_page(head="Notes", folio=7)
    b.lines(filler(6, 20, width=9), indent=0, size=SMALL)
    # an inset passage in the introduction: page 3 of the PDF
    page = b.doc[3]
    b.page = page
    b.y = 460.0
    b.lines(filler(4, 30, width=6), indent=0, left=90.0)
    block = b.blocks[3][-1]
    x0, y0 = block["polygon"][0]
    block["polygon"] = [[x0, y0], [330.0, y0], [330.0, 520.0], [x0, 520.0]]
    result = _convert(b, tmp_path, fake_marker, have_java)
    assert result.report.stats["block_quotes"] == 1
    assert "<blockquote>" in _epub_text(result.epub)


# ---- footnotes --------------------------------------------------------------------


def test_footnotes_on_a_scan_are_lifted_and_linked(tmp_path, fake_marker, have_java):
    from synth import footnote_book

    result = _convert(footnote_book(), tmp_path, fake_marker, have_java)
    report = result.report
    assert report.passed
    assert report.stats["note_style"] == "footnote"
    groups = {g["section"]: (g["notes"], g["linked"]) for g in report.stats["note_groups"]}
    assert groups == {"1. The Harbor Ledgers": (3, 3), "2. The Market Letters": (5, 5)}
    assert not report.soft_failures, [c.name for c in report.soft_failures]

    with zipfile.ZipFile(result.epub) as z:
        first = next(
            t
            for n in z.namelist()
            if n.endswith(".xhtml")
            for t in [z.read(n).decode("utf-8")]
            if "The Harbor Ledgers</h1>" in t
        )
    body, _, notes = first.partition('<section class="notes"')
    # the notes left the page flow
    assert "Harbor ledger for the winter season" in notes
    assert "Harbor ledger for the winter season" not in body
    # the note that ran over to the next page is one note again
    assert re.search(
        r"records a letter that was carried along the river and counted among the later records",
        notes,
    )
    assert notes.count('<aside class="note"') == 3


def test_numbering_that_starts_over_inside_a_section_is_linked_run_by_run():
    """An epilogue the structure did not split off: its notes start at 1 again."""
    from m2e.stage2.notes import link_section

    def para(*markers: int) -> M.Para:
        runs = []
        for n in markers:
            runs += [M.Run("some words."), M.Run(str(n), sup=True, cand=n, strength=3), M.Run(" ")]
        return M.Para(M.P_PARA, runs)

    sec = M.Section("6. A Chapter", M.CHAPTER, 0, 5, paras=[para(1, 2), para(3), para(1, 2)])
    notes = [
        M.Note(str(n), [M.Para(M.P_PARA, [M.Run(f"note {n} of run {k}")])], page=0)
        for k, numbers in enumerate([(1, 2, 3), (1, 2)])
        for n in numbers
    ]
    rep = link_section(sec, 9, M.NoteGroup("Notes", notes, 0, section=0))
    assert (rep.notes, rep.linked, rep.runs) == (5, 5, 2)
    assert not rep.missing_markers and not rep.number_gaps
    # every note has an id of its own, and each marker points at its own run's note
    assert len({n.id for n in notes}) == 5
    refs = [r.ref for p in sec.paras for r in p.runs if r.kind == M.R_NOTEREF]
    assert refs == ["n9-1", "n9-2", "n9-3", "n9-r1-1", "n9-r1-2"]
