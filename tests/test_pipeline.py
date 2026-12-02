"""End to end on a synthetic endnote-style book: PDF in, valid EPUB out."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from m2e.pipeline import Options, convert


def _run(pdf: Path, tmp_path: Path, have_java: bool, **kw):
    opts = Options(work=tmp_path / "work", books_dir=tmp_path / "books", epubcheck=have_java, **kw)
    return convert(pdf, opts, log=lambda *_: None)


def _epub_text(epub: Path) -> str:
    with zipfile.ZipFile(epub) as z:
        return "\n".join(
            z.read(n).decode("utf-8")
            for n in z.namelist()
            if n.startswith("EPUB/text/") and n.endswith(".xhtml")
        )


def test_endnote_book_converts(endnote_pdf, fake_marker, tmp_path, have_java):
    pdf, marker_json = endnote_pdf
    fake_marker(marker_json)
    result = _run(pdf, tmp_path, have_java)
    report = result.report

    assert report.passed, [f"{c.name}: {c.detail} {c.items}" for c in report.hard_failures]
    assert result.epub is not None and result.epub.exists()
    assert report.stats["notes"] == 5
    assert report.stats["note_links"] == 5
    groups = {g["section"]: (g["notes"], g["linked"]) for g in report.stats["note_groups"]}
    assert groups == {"Introduction": (3, 3), "1. The Harbor Ledgers": (2, 2)}


def test_text_repairs_and_structure(endnote_pdf, fake_marker, tmp_path, have_java):
    pdf, marker_json = endnote_pdf
    fake_marker(marker_json)
    result = _run(pdf, tmp_path, have_java)
    text = _epub_text(result.epub)

    # a word hyphenated at a line end is whole again
    assert "transformation of the harbor" in text
    assert "transfor-" not in text
    # the paragraph split by the page break is one paragraph, and the page
    # marker follows the word the break interrupted
    assert result.report.stats["paragraphs_joined_across_pages"] >= 1
    assert re.search(
        r"sentence<span class=\"pagebreak\"[^>]*>2</span> that the next page completes", text
    )
    # running heads are gone from the body
    assert "Introduction   2" not in text and "2   Introduction" not in text
    # the notes section was dissolved into the chapters
    assert text.count('<section class="notes"') == 2
    assert not re.search(r"<h1[^>]*>Notes</h1>", text)


def test_notes_link_both_ways(endnote_pdf, fake_marker, tmp_path, have_java):
    pdf, marker_json = endnote_pdf
    fake_marker(marker_json)
    result = _run(pdf, tmp_path, have_java)
    with zipfile.ZipFile(result.epub) as z:
        files = {n: z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml")}
    refs = 0
    for body in files.values():
        ids = set(re.findall(r'\bid="([^"]+)"', body))
        for rid, target in re.findall(
            r'<a class="noteref"[^>]*id="([^"]+)"[^>]*href="#([^"]+)"', body
        ):
            refs += 1
            assert target in ids, f"note {target} is not in the same file as its marker"
            back = re.search(
                rf'<aside class="note" id="{target}".*?<a class="backlink" href="#([^"]+)"',
                body,
                re.S,
            )
            assert back and back.group(1) == rid
    assert refs == 5


def test_page_list_and_markers(endnote_pdf, fake_marker, tmp_path, have_java):
    pdf, marker_json = endnote_pdf
    fake_marker(marker_json)
    result = _run(pdf, tmp_path, have_java)
    with zipfile.ZipFile(result.epub) as z:
        nav = z.read("EPUB/nav.xhtml").decode("utf-8")
        assert z.namelist()[0] == "mimetype"
    assert 'epub:type="page-list"' in nav
    labels = re.findall(r'#pg-[^"]+">([^<]+)</a>', nav)
    # printed numbers come from the folios and extend to pages without one
    assert labels[:4] == ["1", "2", "3", "4"]


def test_hidden_page_numbers(endnote_pdf, fake_marker, tmp_path, have_java):
    pdf, marker_json = endnote_pdf
    fake_marker(marker_json)
    result = _run(pdf, tmp_path, have_java, show_page_numbers=False)
    text = _epub_text(result.epub)
    assert re.search(r'<span class="pagebreak"[^>]*title="2"></span>', text)


def test_missing_note_fails_loudly(fake_marker, tmp_path, have_java):
    """A marker with no note is a hard failure and no EPUB is written."""
    from synth import SMALL, SynthBook, filler

    b = SynthBook()
    b.new_page()
    b.heading("A Short Book", size=20)
    b.new_page()
    b.bookmark("Introduction")
    b.heading("Introduction")
    b.lines(filler(10, 1) + ["and one claim.^1^"], indent=0)
    b.lines(filler(10, 2) + ["and another claim.^2^"])
    b.new_page(head="Introduction", folio=2)
    b.lines(filler(12, 3) + ["and it ends."], indent=0)
    b.lines(filler(12, 4) + ["with a last line."])
    b.new_page()
    b.bookmark("Notes")
    b.heading("Notes")
    b.lines(["Introduction"], indent=0, font="hebo", size=SMALL, btype="SectionHeader")
    b.lines(["1. The only note that was printed."] + filler(8, 5), size=SMALL)
    b.new_page(head="Notes", folio=4)
    b.lines(filler(12, 6), size=SMALL, indent=0)
    pdf = b.save(tmp_path / "short.pdf")
    fake_marker(b.marker_json())

    result = _run(pdf, tmp_path, have_java)
    assert not result.report.passed
    assert result.epub is None
    failed = [c.name for c in result.report.hard_failures]
    assert "Marker set equals note set in each chapter" in failed
    assert result.report_md.exists()


def test_epub_is_named_after_its_author_and_title(endnote_pdf, tmp_path, fake_marker, have_java):
    from m2e.probe import sha256_file

    pdf, tree = endnote_pdf
    fake_marker(tree)
    books = tmp_path / "books"
    books.mkdir()
    override = books / "synthetic.yaml"
    override.write_text(
        f"sha256: {sha256_file(pdf)[:12]}\n"
        "title: A Synthetic Monograph\n"
        "subtitle: Written for the Tests\n"
        "authors: [Ada Lovelace, River Ledger]\n",
        encoding="utf-8",
    )
    opts = Options(work=tmp_path / "work", books_dir=books, epubcheck=have_java)
    first = convert(pdf, opts, log=lambda *_: None)
    assert first.epub.name == "Ada Lovelace and River Ledger - A Synthetic Monograph.epub"
    assert first.epub.exists()

    # the name follows the metadata, and the file under the old name goes
    override.write_text(
        f"sha256: {sha256_file(pdf)[:12]}\nslug: {first.report.slug}\n"
        "title: A Synthetic Monograph\nauthors: [Ada Lovelace]\n",
        encoding="utf-8",
    )
    second = convert(pdf, opts, log=lambda *_: None)
    assert second.epub.name == "Ada Lovelace - A Synthetic Monograph.epub"
    assert second.epub.parent == first.epub.parent
    assert [p.name for p in second.epub.parent.glob("*.epub")] == [second.epub.name]
