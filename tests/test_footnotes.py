"""Footnotes in a born-digital book: small type at the foot of each page."""

from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path

from synth import (
    FOOT,
    SynthBook,
    digital_footnote_book,
    filler,
    footnote_book,
    per_page_footnote_book,
)

from m2e.pipeline import Options, convert


def _convert(book: SynthBook, tmp_path: Path, fake_marker, have_java, **kw):
    tmp_path.mkdir(parents=True, exist_ok=True)
    pdf = book.save(tmp_path / "footnotes.pdf")
    fake_marker(book.marker_json())
    opts = Options(work=tmp_path / "work", books_dir=tmp_path / "books", epubcheck=have_java, **kw)
    return convert(pdf, opts, log=lambda *_: None)


def _plain(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", fragment))).strip()


def _chapter(epub: Path, title: str) -> tuple[str, dict[str, str], list[str]]:
    """Body HTML, notes by printed number, and note ids of one chapter file."""
    with zipfile.ZipFile(epub) as z:
        texts = [
            z.read(n).decode("utf-8")
            for n in z.namelist()
            if n.startswith("EPUB/text/") and n.endswith(".xhtml")
        ]
    text = next(t for t in texts if title in t)
    body, _, notes = text.partition('<section class="notes"')
    asides = re.findall(r'<aside class="note" id="([^"]+)"[^>]*>(.*?)</aside>', notes, re.S)
    by_number: dict[str, str] = {}
    for _, inner in asides:
        plain = _plain(inner)
        m = re.match(r"(\d+)\.\s*(.*)", plain)
        if m:
            by_number.setdefault(m.group(1), m.group(2))
    return body, by_number, [note_id for note_id, _ in asides]


def test_footnotes_are_lifted_and_linked(tmp_path, fake_marker, have_java):
    result = _convert(digital_footnote_book(), tmp_path, fake_marker, have_java)
    report = result.report
    assert report.passed, [f"{c.name}: {c.detail} {c.items}" for c in report.hard_failures]
    assert report.stats["note_style"] == "footnote"
    groups = {g["section"]: (g["notes"], g["linked"]) for g in report.stats["note_groups"]}
    # chapter 1 has six numbered notes and one marked with an asterisk
    assert groups == {"1. The Harbor Ledgers": (7, 6), "2. The Market Letters": (3, 3)}
    assert report.stats["note_links"] == 9
    assert all(not g["missing_markers"] for g in report.stats["note_groups"])


def test_notes_set_side_by_side_are_separate_notes(tmp_path, fake_marker, have_java):
    result = _convert(digital_footnote_book(), tmp_path, fake_marker, have_java)
    _, notes, _ = _chapter(result.epub, "The Harbor Ledgers")
    assert notes["1"] == "Harbor ledger, folio three."
    assert notes["2"] == "Ibid., folio nine."
    assert notes["3"] == "Ibid., folio ten."


def test_a_note_that_runs_over_the_page_is_one_note(tmp_path, fake_marker, have_java):
    result = _convert(digital_footnote_book(), tmp_path, fake_marker, have_java)
    _, first, _ = _chapter(result.epub, "The Harbor Ledgers")
    # the line that begins "5 volumes" is part of note 4, not the start of note 5
    assert first["4"] == (
        "A letter carried along the river, which the archive keeps in 5 volumes of later "
        "records, and which was counted among the winter papers of the village, a claim "
        "that the next page completes."
    )
    assert first["5"] == "Market record, early season."
    _, second, _ = _chapter(result.epub, "The Market Letters")
    # the rest of this note is all there is at the foot of the next page
    assert second["2"] == (
        "A note that begins at the foot of this page, runs on past it, and ends on a page "
        "that has no note of its own."
    )
    assert second["3"].startswith("The last record of the season, in a note")


def test_a_note_of_two_paragraphs_keeps_them(tmp_path, fake_marker, have_java):
    result = _convert(digital_footnote_book(), tmp_path, fake_marker, have_java)
    with zipfile.ZipFile(result.epub) as z:
        text = next(
            t
            for t in (z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml"))
            if "The last record of the season" in t
        )
    asides = re.findall(r'<aside class="note"[^>]*>(.*?)</aside>', text, re.S)
    note = next(a for a in asides if "The last record of the season" in a)
    paras = [_plain(p) for p in re.findall(r"<p>(.*?)</p>", note, re.S)]
    assert paras == [
        "3. The last record of the season, in a note that has two paragraphs, the first "
        "of which ends here.",
        "The second paragraph of the note opens with an indent and closes the book.",
    ]


def test_footnotes_leave_the_body_and_small_type_stays(tmp_path, fake_marker, have_java):
    result = _convert(digital_footnote_book(), tmp_path, fake_marker, have_java)
    body, _, _ = _chapter(result.epub, "The Harbor Ledgers")
    for words in ("Harbor ledger, folio three", "the next page completes", "Market record"):
        assert words not in body
    # set in footnote type just above the footnotes, but part of the chapter
    assert "A quotation set in small type" in body
    # the paragraph that the footnotes interrupted reads on across the page
    assert not re.search(r"Ibid|Archive letter", body)


def test_a_note_marked_with_an_asterisk_is_kept_without_a_link(tmp_path, fake_marker, have_java):
    result = _convert(digital_footnote_book(), tmp_path, fake_marker, have_java)
    with zipfile.ZipFile(result.epub) as z:
        text = next(
            t
            for t in (z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml"))
            if "With thanks to the village archive" in t
        )
    asides = re.findall(r'<aside class="note" id="([^"]+)"[^>]*>(.*?)</aside>', text, re.S)
    note_id, inner = asides[0]
    assert "With thanks to the village archive" in inner
    assert re.fullmatch(r"n[0-9]+-u0", note_id)
    assert "<a " not in inner
    info = [c.name for c in result.report.checks if c.kind == "info"]
    assert "Notes printed without a number" in info


def test_footnotes_with_plain_numbers(tmp_path, fake_marker, have_java):
    """Numbers set as "1." in the line, not raised: the sequence finds the notes."""
    result = _convert(footnote_book(), tmp_path, fake_marker, have_java)
    report = result.report
    assert report.passed, [f"{c.name}: {c.detail} {c.items}" for c in report.hard_failures]
    assert report.stats["note_style"] == "footnote"
    assert report.stats["source_kind"] == "born-digital"
    assert report.stats["note_links"] == 8
    _, notes, _ = _chapter(result.epub, "The Harbor Ledgers")
    assert notes["2"] == (
        "The same ledger, folio nine, which records a letter that was carried along the "
        "river and counted among the later records."
    )


def test_numbers_that_start_over_on_every_page(tmp_path, fake_marker, have_java):
    result = _convert(per_page_footnote_book(), tmp_path, fake_marker, have_java)
    report = result.report
    assert report.passed, [f"{c.name}: {c.detail} {c.items}" for c in report.hard_failures]
    assert report.stats["note_links"] == 6
    with zipfile.ZipFile(result.epub) as z:
        text = next(
            t
            for t in (z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml"))
            if "Market record, early season" in t
        )
    notes = dict(re.findall(r'<aside class="note" id="([^"]+)"[^>]*>(.*?)</aside>', text, re.S))
    assert len(notes) == 6

    def cited_after(words: str) -> str:
        """Text of the note whose marker follows these words in the body."""
        m = re.search(re.escape(words) + r'<a class="noteref"[^>]*href="#([^"]+)"', text)
        assert m, words
        return _plain(notes[m.group(1)])

    assert cited_after("rests on the ledger.").endswith("Harbor ledger, folio three.")
    assert cited_after("this page makes one claim.").endswith("Market record, early season.")
    assert cited_after("a second").endswith("Winter record.")
    assert cited_after("and then a third.").endswith("counted among the later records.")


def _one_footnote_page() -> SynthBook:
    b = SynthBook()
    b.new_page()
    b.heading("A Book with One Footnote", size=20)
    b.lines(["Test Author"], indent=0)
    b.new_page()
    b.bookmark("1. The Harbor Ledgers")
    b.heading("1")
    b.heading("The Harbor Ledgers")
    b.lines(filler(8, 1) + ["and the only claim rests on the ledger.^1^"], indent=0)
    b.foot_area(["^1^ Harbor ledger, folio three."], size=FOOT)
    b.new_page(head="The Harbor Ledgers", folio=2)
    b.lines(filler(9, 2) + ["and here the chapter ends."], indent=0)
    return b


def test_one_page_of_footnotes_is_not_enough_unless_forced(tmp_path, fake_marker, have_java):
    """Small type on a single page is not taken for footnotes on its own evidence."""
    auto = _convert(_one_footnote_page(), tmp_path / "auto", fake_marker, have_java)
    assert not auto.report.passed
    assert auto.report.stats["note_style"] == "none"

    forced = _convert(
        _one_footnote_page(), tmp_path / "forced", fake_marker, have_java, notes="footnote"
    )
    assert forced.report.passed, [c.detail for c in forced.report.hard_failures]
    assert forced.report.stats["note_style"] == "footnote"
    assert forced.report.stats["note_links"] == 1


def _doubled_marker_book() -> SynthBook:
    """The figure 2 is printed twice in the text; only the second has a note."""
    b = SynthBook()
    b.new_page()
    b.heading("A Book with a Stray Marker", size=20)
    b.lines(["Test Author"], indent=0)
    b.new_page()
    b.bookmark("1. The Harbor Ledgers")
    b.heading("1")
    b.heading("The Harbor Ledgers")
    b.lines(filler(8, 1) + ["and the first claim rests on the ledger.^1^"], indent=0)
    b.foot_area(["^1^ Harbor ledger, folio three."])
    b.new_page(head="The Harbor Ledgers", folio=2)  # no footnote on this page
    b.lines(filler(9, 2) + ["and here is a claim with a stray figure.^2^"], indent=0)
    b.new_page(head="The Harbor Ledgers", folio=3)
    b.lines(filler(6, 3) + ["and this is the claim the note belongs to.^2^"], indent=0)
    b.lines(filler(5, 4) + ["and a third claim follows it.^3^"])
    b.foot_area(["^2^ The note for the second claim.", "^3^ Market record, early season."])
    b.new_page(head="The Harbor Ledgers", folio=4)
    b.lines(filler(9, 5) + ["and a last claim ends the chapter.^4^"], indent=0)
    b.foot_area(["^4^ Archive letter, gathered with the others."])
    return b


def test_a_marker_printed_twice_links_from_the_notes_own_page(tmp_path, fake_marker, have_java):
    result = _convert(_doubled_marker_book(), tmp_path, fake_marker, have_java, force=True)
    report = result.report
    # the stray figure is reported, and the book does not pass on its own
    assert not report.passed
    failed = [item for c in report.hard_failures for item in c.items]
    assert any("superscript with no note" in item and item.endswith(": 2") for item in failed)
    assert report.stats["note_links"] == 4

    with zipfile.ZipFile(result.epub) as z:
        text = next(
            t
            for t in (z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml"))
            if "stray figure" in t
        )
    notes = dict(re.findall(r'<aside class="note" id="([^"]+)"[^>]*>(.*?)</aside>', text, re.S))
    m = re.search(r'the note belongs to\.<a class="noteref"[^>]*href="#([^"]+)"', text)
    assert m, "the marker on the note's own page is the one that links"
    assert "The note for the second claim." in notes[m.group(1)]
    assert "a stray figure.<sup>2</sup>" in text


def _number_inside_a_note_book() -> SynthBook:
    """Plain numbers, and a line inside note 2 that begins with a 3."""
    b = SynthBook()

    def foot(lines: list[str]) -> None:
        b.lines(lines, indent=0, size=FOOT, btype="Footnote")

    b.new_page()
    b.heading("A Book with a Number in a Note", size=20)
    b.lines(["Test Author"], indent=0)
    b.new_page()
    b.bookmark("1. The Market Letters")
    b.heading("1")
    b.heading("The Market Letters")
    b.lines(filler(6, 1) + ["which the first note of this chapter records.^1^"], indent=0)
    b.lines(filler(5, 2) + ["and the chapter turns to its second source.^2^"])
    b.y = 540.0
    foot(["1. Market record, early season."])
    foot(
        [
            "2. Archive letter, between winter and the market, which the village kept in",
            "3 volumes with the later records of the season.",
        ]
    )
    b.new_page(head="The Market Letters", folio=2)
    b.lines(filler(9, 3) + ["and a third claim is made here.^3^"], indent=0)
    b.y = 560.0
    foot(["3. Harbor ledger, folio three."])
    b.new_page(head="The Market Letters", folio=3)
    b.lines(filler(9, 4) + ["and a last claim ends the chapter.^4^"], indent=0)
    b.y = 560.0
    foot(["4. The same ledger, folio nine."])
    return b


def test_a_number_that_opens_a_line_inside_a_note(tmp_path, fake_marker, have_java):
    result = _convert(_number_inside_a_note_book(), tmp_path, fake_marker, have_java)
    report = result.report
    assert report.passed, [f"{c.name}: {c.detail} {c.items}" for c in report.hard_failures]
    _, notes, _ = _chapter(result.epub, "The Market Letters")
    assert notes["2"] == (
        "Archive letter, between winter and the market, which the village kept in "
        "3 volumes with the later records of the season."
    )
    assert notes["3"] == "Harbor ledger, folio three."
    assert notes["4"] == "The same ledger, folio nine."
