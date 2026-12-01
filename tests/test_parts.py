"""A book delivered as a folder of PDF parts."""

from __future__ import annotations

import zipfile
from pathlib import Path

from synth import parts_book

from m2e.pipeline import Options, convert
from m2e.source import SMALL_GAP, load_book, natural_key


def _load(folder: Path, tmp_path: Path):
    return load_book(folder, tmp_path / "work", None, log=lambda *_: None)


def _epub_text(epub: Path) -> str:
    with zipfile.ZipFile(epub) as z:
        return "\n".join(
            z.read(n).decode("utf-8")
            for n in z.namelist()
            if n.startswith("EPUB/text/") and n.endswith(".xhtml")
        )


def test_natural_order_of_file_names():
    names = ["part10.pdf", "part2.pdf", "Part1.pdf"]
    assert sorted(names, key=natural_key) == ["Part1.pdf", "part2.pdf", "part10.pdf"]


def test_parts_are_ordered_by_printed_page_number(tmp_path):
    folder = tmp_path / "volume"
    parts_book(folder)
    book = _load(folder, tmp_path)
    # the file names sort a, b, c; the printed pages say c, a, b
    assert [p.path.name for p in book.parts] == ["00-front.pdf", "ch-c.pdf", "ch-a.pdf", "ch-b.pdf"]
    assert [p.printed_range() for p in book.parts] == ["unnumbered", "1–3", "4–6", "7–9"]
    assert any("reordered" in w for w in book.warnings)


def test_cover_sheets_and_repeated_pages_are_dropped(tmp_path):
    folder = tmp_path / "volume"
    parts_book(folder)
    book = _load(folder, tmp_path)
    by_name = {p.path.name: p for p in book.parts}
    assert by_name["00-front.pdf"].dropped == {}
    assert by_name["ch-c.pdf"].dropped == {0: "cover sheet added by the platform"}
    # essay 2 opens with its cover sheet, then a copy of essay 1's last page
    assert set(by_name["ch-a.pdf"].dropped) == {0, 1}
    assert "repeats the last page" in by_name["ch-a.pdf"].dropped[1]
    assert len(book.page_map) == 2 + 3 + 3 + 3
    assert book.part_starts == [0, 2, 5, 8]
    assert not book.gaps


def test_a_missing_part_is_reported_with_its_title(tmp_path):
    folder = tmp_path / "volume"
    parts_book(folder, skip=(2,))
    book = _load(folder, tmp_path)
    assert len(book.gaps) == 1
    gap = book.gaps[0]
    assert (gap.first, gap.last, gap.before) == (4, 6, "ch-b.pdf")
    assert gap.size > SMALL_GAP
    assert gap.titles == ["2. The Market Letters"]


def test_order_can_be_forced(tmp_path):
    folder = tmp_path / "volume"
    parts_book(folder)
    books = tmp_path / "books"
    books.mkdir()
    (books / "volume.yaml").write_text(
        "folder: volume\norder: [00-front.pdf, ch-b.pdf, ch-c.pdf, ch-a.pdf]\n", encoding="utf-8"
    )
    book = load_book(folder, tmp_path / "work", books, log=lambda *_: None)
    assert [p.path.name for p in book.parts][1] == "ch-b.pdf"
    assert book.override_file.endswith("volume.yaml")
    # the printed numbers now run backward, and the report says so
    assert book.overlaps


def test_book_in_parts_converts(tmp_path, fake_marker, have_java):
    folder = tmp_path / "volume"
    fake_marker(parts_book(folder))
    opts = Options(work=tmp_path / "work", books_dir=tmp_path / "books", epubcheck=have_java)
    result = convert(folder, opts, log=lambda *_: None)
    report = result.report

    assert report.passed, [f"{c.name}: {c.detail} {c.items}" for c in report.hard_failures]
    assert report.stats["structure_source"] == "parts"
    titles = [s["title"] for s in report.stats["sections_list"] if s["role"] == "chapter"]
    assert titles == ["1. The Harbor Ledgers", "2. The Market Letters", "3. The Winter Archive"]
    # each essay keeps its own two notes
    groups = {g["section"]: (g["notes"], g["linked"]) for g in report.stats["note_groups"]}
    assert groups == {t: (2, 2) for t in titles}
    assert report.stats["note_style"] == "chapter-endnote"
    assert [p["pages"] for p in report.stats["parts"]] == [2, 3, 3, 3]
    gaps = next(c for c in report.checks if c.name.startswith("Printed page numbers run across"))
    assert gaps.ok

    text = _epub_text(result.epub)
    assert "Downloaded from" not in text  # the stamp on every page
    assert "Books Example Archive" not in text  # the cover sheets
    assert text.count("and here the essay ends.") == 3  # the repeated page appears once
    assert "## Parts" in result.report_md.read_text(encoding="utf-8")


def test_page_numbers_are_worked_out_part_by_part(tmp_path, fake_marker, have_java):
    """With a part missing, the pages after the gap keep their printed numbers."""
    folder = tmp_path / "volume"
    fake_marker(parts_book(folder, skip=(2,)))
    opts = Options(work=tmp_path / "work", books_dir=tmp_path / "books", epubcheck=have_java)
    result = convert(folder, opts, log=lambda *_: None)
    report = result.report
    assert report.passed
    gaps = next(c for c in report.checks if c.name.startswith("Printed page numbers run across"))
    assert not gaps.ok and "4–6" in gaps.items[0] and "The Market Letters" in gaps.items[0]
    with zipfile.ZipFile(result.epub) as z:
        nav = z.read("EPUB/nav.xhtml").decode("utf-8")
    import re

    labels = re.findall(r'#pg-[^"]+">([^<]+)</a>', nav)
    assert labels == ["1", "2", "3", "7", "8", "9"]
