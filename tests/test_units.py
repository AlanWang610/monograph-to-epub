"""Unit tests for the pieces whose rules are easy to get subtly wrong."""

from __future__ import annotations

import pymupdf
import pytest

from m2e import model as M
from m2e.bookmeta import _from_filename, slugify
from m2e.probe import OutOfScopeError, probe
from m2e.stage2.furniture import folio_of, int_to_roman, roman_to_int
from m2e.stage2.ingest import Ingested, PageData
from m2e.stage2.notes import _best_chain, _Cand
from m2e.stage2.paragraphs import Joiner
from m2e.stage2.structure import chapter_number, classify, clean_title, family
from m2e.stage2.textfix import apply_textfix


def _ingested(lines: list[tuple[str, str, float, int]]) -> Ingested:
    """One page whose lines are (text, font, size, flags)."""
    page = PageData(index=0, width=400, height=600)
    block = M.Block(id="p0-0", kind=M.TEXT, page=0, bbox=(0, 0, 400, 600))
    for i, (text, font, size, flags) in enumerate(lines):
        y = 20.0 + 12 * i
        span = M.Span(text, font, size, flags, (50, y, 350, y + 10), y + 8)
        line = M.Line(page=0, bbox=(50, y, 350, y + 10), spans=[span])
        page.lines.append(line)
        block.lines.append(line)
    page.blocks.append(block)
    return Ingested(pages=[page])


# ---- textfix -------------------------------------------------------------------


def test_symbol_figures_become_digits_only_in_affected_fonts():
    ing = _ingested(
        [("∞", "Old", 6.2, 1), ("≤", "Old", 6.2, 1), ("∞≠", "Old", 6.2, 1)] * 3
        + [("a set of size ∞ in 1999", "Body", 10.0, 0)]
    )
    counts = apply_textfix(ing)
    texts = [ln.text for ln in ing.pages[0].lines]
    assert texts[:3] == ["1", "2", "10"]
    # a font that prints real digits keeps its infinity sign
    assert texts[-1] == "a set of size ∞ in 1999"
    assert counts["symbol-digits"] == 12


def test_ligatures_and_doubled_quotes():
    ing = _ingested([("‘‘ofﬁce’’ and ﬂow", "Body", 10.0, 0)] * 12)
    apply_textfix(ing)
    assert ing.pages[0].lines[0].text == "“office” and flow"


def test_spacing_accent_joins_its_letter_whichever_side_it_sits():
    after = _ingested([("Hamgyo˘ng and Cho˘ng", "Body", 10.0, 0)])
    apply_textfix(after)
    assert after.pages[0].lines[0].text == "Hamgyŏng and Chŏng"
    before = _ingested([("Chos˘on and ˘omma", "Body", 10.0, 0)])
    apply_textfix(before)
    assert before.pages[0].lines[0].text == "Chosŏn and ŏmma"


def test_cjk_and_vietnamese_pass_through_untouched():
    text = "the term 女性 (婦女), かな, 한글, Nguyễn Thị"
    ing = _ingested([(text, "Body", 10.0, 0)])
    apply_textfix(ing)
    assert ing.pages[0].lines[0].text == text


# ---- hyphen joining ---------------------------------------------------------------


def _joiner(encoding: str, vocabulary: str) -> Joiner:
    return Joiner(encoding, _ingested([(vocabulary, "Body", 10.0, 0)]))


def test_soft_hyphen_marks_the_break():
    j = _joiner("soft-is-break", "communist")
    assert j.join("commu\u00ad", "nist women") == "commu"
    # a plain hyphen at a line end is a real one in this encoding
    assert j.join("working-", "class women") == "working-"


def test_soft_hyphen_marks_the_real_hyphen():
    j = _joiner("soft-marks-real", "Japanese")
    assert j.join("Japa-", "nese students") == "Japa"
    assert j.join("four-\u00ad", "day event") == "four-"


def test_plain_hyphen_is_judged_from_the_books_own_words():
    j = _joiner("plain", "parents arrived; a well-known case; the fact and the finding were known")
    assert j.join("par-", "ents spoke") == "par"  # the joined word occurs in the book
    assert j.join("well-", "known case") == "well-"  # the compound occurs in the book
    assert j.join("Korean-", "American families") == "Korean-"  # a proper compound
    assert j.join("pages 12-", "14") == "pages 12-"  # a range, not a word


def test_dashes_and_ordinary_lines():
    j = _joiner("plain", "")
    assert j.join("the end—", "and then") == "the end—"
    assert j.join("1945–", "1960") == "1945–"
    assert j.join("a line", "continues") == "a line "


# ---- notes ------------------------------------------------------------------------


def test_marker_chain_ignores_stray_numbers():
    # an exponent "2" before note 1, and a year fragment "3" out of order
    values = [2, 1, 2, 3, 3, 4, 2, 5]
    cands = [_Cand(para=i, run=0, value=v, strength=3) for i, v in enumerate(values)]
    chain = _best_chain(cands, max_n=5)
    assert [c.value for c in chain] == [1, 2, 3, 4, 5]
    assert chain[0].para == 1


def test_marker_chain_prefers_superscripts_over_bare_digits():
    cands = [_Cand(0, 0, 1, 1), _Cand(1, 0, 1, 3), _Cand(2, 0, 2, 3)]
    chain = _best_chain(cands, max_n=2)
    assert [(c.para, c.value) for c in chain] == [(1, 1), (2, 2)]


# ---- structure and furniture ------------------------------------------------------


def test_roman_numerals_round_trip():
    for n in (1, 4, 9, 14, 19, 40, 90, 399):
        assert roman_to_int(int_to_roman(n)) == n
    assert roman_to_int("iiii") is None
    assert roman_to_int("mix") == 1009


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("50   Chapter 1", ("arabic", 50)),
        ("Notes to Chapter 1   261", ("arabic", 261)),
        ("xiv", ("roman", 14)),
        ("Introduction", None),
    ],
)
def test_folio_of(line, expected):
    assert folio_of(line) == expected


def test_titles_and_roles():
    assert clean_title("C h a p t e r 1") == "Chapter 1"
    assert chapter_number("Chapter Two: Kinship") == "2"
    assert chapter_number("3. Not Ethnic Literature") == "3"
    assert chapter_number("Introduction") == ""
    assert classify("Notes") == M.NOTES
    assert classify("Notes on Transliteration") == ""
    assert classify("Works Cited") == M.BIBLIO
    assert classify("Part II") == M.PART
    assert classify("Conclusion: World-Making") == M.CHAPTER


def test_font_family_ignores_style_and_foundry_suffix():
    assert family("MinionPro-It") == family("Minion-Regular")
    assert family("ABCDEF+SabonNextLTPro-Italic") == family("SabonLTStd-Roman")
    assert family("FranklinGothicLTPro-Dm") != family("Minion-Regular")


def test_metadata_from_file_names():
    a = _from_filename(
        "Jane Q. Doe - Some Title_ A Subtitle (2010, Example University Press) - source.pdf"
    )
    assert a["author"] == "Jane Q. Doe"
    assert a["title"] == "Some Title: A Subtitle"
    assert (a["date"], a["publisher"]) == ("2010", "Example University Press")
    b = _from_filename(
        "Some Title _ A Subtitle -- Doe, Jane -- 2013 apr 15 -- Example Press -- isbn13 9780000000002 -- abc -- src.pdf"
    )
    assert b["author"] == "Jane Doe"
    assert b["isbn"] == "9780000000002"
    assert slugify("Doe Some Title") == "doe-some-title"


# ---- scope guards -----------------------------------------------------------------


def test_scanned_pdf_is_recognised(tmp_path):
    """Page images under an invisible OCR layer are a scan, whatever can be selected."""
    doc = pymupdf.open()
    pix = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 60, 90))
    pix.clear_with(200)
    for _ in range(4):
        page = doc.new_page(width=400, height=600)
        page.insert_image(page.rect, pixmap=pix)
        for i in range(12):
            page.insert_text(
                (40, 60 + 14 * i),
                "recognised words of the scanned page",
                fontsize=10,
                render_mode=3,
            )
    path = tmp_path / "scan.pdf"
    doc.save(path)
    profile = probe(path)
    assert profile.is_scanned
    assert profile.image_pages == [0, 1, 2, 3]
    profile.check_in_scope()  # scans are converted, by OCR


def test_two_pages_per_sheet_is_out_of_scope(tmp_path):
    from synth import endnote_book

    path = endnote_book().save_scan(tmp_path / "spread.pdf", two_up=True)
    profile = probe(path)
    assert profile.is_scanned and profile.wide_pages == profile.page_count
    with pytest.raises(OutOfScopeError):
        profile.check_in_scope()


def test_born_digital_pdf_is_in_scope(endnote_pdf):
    pdf, _ = endnote_pdf
    profile = probe(pdf)
    assert not profile.is_scanned
    assert len(profile.bookmarks) == 3
    profile.check_in_scope()


# ---- fonts with coded names ---------------------------------------------------


def test_font_family_of_a_coded_name_with_a_glyph_part():
    # "+20" names a part of the same font; a subset tag is six capitals
    assert family("AdvOT9f8e7d6c+20") == family("AdvOT9f8e7d6c")
    assert family("ABCDEF+AdvOT9f8e7d6c+fb") == family("AdvOT9f8e7d6c")


def test_style_read_from_a_coded_font_name():
    def span(font: str) -> M.Span:
        return M.Span("word", font, 10.0, 0, (0, 0, 10, 10), 8.0)

    assert span("AdvOT1a2b3c4d.I").italic and not span("AdvOT1a2b3c4d.I").bold
    assert span("AdvOT1a2b3c4d.I+01").italic
    assert span("AdvOT0a1b2c3d.B").bold and not span("AdvOT0a1b2c3d.B").italic
    assert span("AdvOT1234abcd.BI").italic and span("AdvOT1234abcd.BI").bold
    assert not span("AdvOT9f8e7d6c").italic and not span("AdvOT9f8e7d6c+20").bold


def test_a_letter_from_a_fallback_font_takes_the_style_of_its_word():
    from m2e.stage2.paragraphs import line_runs

    def span(text: str, font: str, x: float) -> M.Span:
        return M.Span(text, font, 10.0, 0, (x, 0, x + 10, 10), 8.0)

    line = M.Line(
        page=0,
        bbox=(0, 0, 60, 10),
        spans=[
            span("Caf", "AdvOT1a2b3c4d.I", 0),
            span("é", "NotoSans", 10),
            span(", 12. Sh", "AdvOT9f8e7d6c", 20),
            span("ō", "NotoSans", 30),
            span("gun", "AdvOT9f8e7d6c", 40),
        ],
    )
    assert [(r.text, r.italic) for r in line_runs(line)] == [
        ("Caf", True),
        ("é", True),  # joined to an italic word
        (", 12. Sh", False),
        ("ō", False),  # joined to upright letters on both sides
        ("gun", False),
    ]


def test_a_space_after_a_raised_figure_is_not_raised():
    from m2e.stage2.paragraphs import line_runs

    line = M.Line(
        page=0,
        bbox=(0, 0, 60, 10),
        spans=[
            M.Span("claim.", "Body", 10.0, 0, (0, 0, 30, 10), 8.0),
            M.Span("7", "Body", 6.0, 1, (30, 0, 34, 6), 4.0),
            M.Span(" ", "Body", 6.0, 1, (34, 0, 36, 6), 4.0),
            M.Span("Next", "Body", 10.0, 0, (36, 0, 60, 10), 8.0),
        ],
    )
    runs = line_runs(line)
    assert [(r.text, r.sup, r.cand) for r in runs] == [
        ("claim.", False, 0),
        ("7", True, 7),
        (" ", False, 0),
        ("Next", False, 0),
    ]


def test_neighbouring_italic_runs_in_a_heading_are_one_emphasis():
    from m2e.stage2.emit import Emitter

    runs = [
        M.Run("A Title in Italics", italic=True),
        M.Run("*", italic=True, sup=True),  # a note marked by an asterisk
        M.Run(" and after", italic=False),
    ]
    md = Emitter(True).runs_md(runs)
    # one emphasis that closes after the escaped asterisk, not two side by side
    assert md == "*A Title in Italics" + chr(92) + "** and after"


# ---- the EPUB's file name -----------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "people"),
    [
        ("Lovelace, Ada", ["Ada Lovelace"]),
        ("Ada Lovelace, River J_ Ledger", ["Ada Lovelace", "River J. Ledger"]),
        ("Ada Lovelace (editor), River Ledger (editor)", ["Ada Lovelace", "River Ledger"]),
        (
            "Ada Lovelace, River Ledger, and Winter Harbor",
            ["Ada Lovelace", "River Ledger", "Winter Harbor"],
        ),
        ("Lovelace, Ada; Ledger, River", ["Ada Lovelace", "River Ledger"]),
        ("de la Harbor, Ada Lee", ["Ada Lee de la Harbor"]),
        ("Harbor, Ada Lee, 1971-", ["Ada Lee Harbor"]),
    ],
)
def test_people_named_in_an_author_field(field, people):
    from m2e.bookmeta import split_people

    assert split_people(field) == people


def test_authors_from_the_cataloguing_data_on_a_copyright_page():
    from m2e.bookmeta import cip_people

    page = (
        "Library of Congress Cataloging-in-Publication Data\n"
        "Names: Lovelace, Ada, editor. | Ledger, River J., 1960–  editor. |\n"
        "Harbor, Winter, translator.\n"
        "Title: A volume of essays / edited by Ada Lovelace.\n"
    )
    assert cip_people(page) == ["Ada Lovelace", "River J. Ledger"]
    assert cip_people("No cataloguing data on this page.") == []


@pytest.mark.parametrize(
    ("raw", "tidy"),
    [
        (
            "Farming the harbor : a village community in winter, 1919-1982",
            "Farming the Harbor: A Village Community in Winter, 1919-1982",
        ),
        ("Harbor notes and other writings", "Harbor Notes and Other Writings"),
        # already in title case, or carrying capitals of its own: left alone
        ("The Harbor Ledgers: A History", "The Harbor Ledgers: A History"),
        ("The Making of a Village", "The Making of a Village"),
    ],
)
def test_catalogue_titles_get_their_capitals(raw, tidy):
    from m2e.bookmeta import tidy_title

    assert tidy_title(raw) == tidy


def test_epub_file_name_is_author_dash_title():
    from m2e.bookmeta import BookConfig, epub_filename

    def name(title: str, *authors: str) -> str:
        return epub_filename(BookConfig(title=title, authors=list(authors)))

    assert name("The Harbor Ledgers: A History", "Ada Lovelace") == (
        "Ada Lovelace - The Harbor Ledgers.epub"
    )
    assert name("Essays", "Ada Lovelace", "River Ledger") == (
        "Ada Lovelace and River Ledger - Essays.epub"
    )
    assert name("Essays", "Ada Lovelace", "River Ledger", "Winter Harbor") == (
        "Ada Lovelace et al. - Essays.epub"
    )
    assert name("Essays") == "Essays.epub"
    # nothing a file system refuses, and no trailing full stop
    assert name('Who Kept the "Ledger"? / Notes.', "Ada Lovelace") == (
        "Ada Lovelace - Who Kept the Ledger Notes.epub"
    )
    long = name("Harbor " * 60, "Ada Lovelace")
    assert len(long) <= 155 and long.endswith("Harbor.epub")
