"""Notes printed at the end of each chapter, as in an edited volume."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from synth import chapter_notes_book

from m2e.pipeline import Options, convert


def _convert(tmp_path: Path, fake_marker, have_java):
    book = chapter_notes_book()
    pdf = book.save(tmp_path / "essays.pdf")
    fake_marker(book.marker_json())
    opts = Options(work=tmp_path / "work", books_dir=tmp_path / "books", epubcheck=have_java)
    return convert(pdf, opts, log=lambda *_: None)


def _files(epub: Path) -> dict[str, str]:
    with zipfile.ZipFile(epub) as z:
        return {
            n: z.read(n).decode("utf-8")
            for n in z.namelist()
            if n.startswith("EPUB/text/") and n.endswith(".xhtml")
        }


def test_chapter_end_notes_are_linked(tmp_path, fake_marker, have_java):
    result = _convert(tmp_path, fake_marker, have_java)
    report = result.report
    assert report.passed, [f"{c.name}: {c.detail} {c.items}" for c in report.hard_failures]
    assert report.stats["note_style"] == "chapter-endnote"
    groups = {g["section"]: (g["notes"], g["linked"]) for g in report.stats["note_groups"]}
    # the first essay has three numbered notes and one printed without a number
    assert groups == {"1. The Harbor Ledgers": (4, 3), "2. The Market Letters": (2, 2)}
    assert report.stats["note_links"] == 5


def test_notes_leave_the_body_and_references_stay(tmp_path, fake_marker, have_java):
    result = _convert(tmp_path, fake_marker, have_java)
    first = next(t for t in _files(result.epub).values() if "The Harbor Ledgers" in t)
    body, _, notes = first.partition('<section class="notes"')
    assert notes, "the essay's notes are a section of their own"
    # each note is in the notes section and nowhere else
    assert "Harbor ledger for the winter season" in notes
    assert "Harbor ledger for the winter season" not in body
    # the printed heading is replaced by the section's own title
    assert not re.search(r"<h[2-4][^>]*>Notes</h[2-4]>", body)
    # what follows the notes in print is still part of the essay
    assert re.search(r"<h[2-4][^>]*>References</h[2-4]>", body)
    assert "Winter Records" in body


def test_unnumbered_note_is_kept_without_a_link(tmp_path, fake_marker, have_java):
    result = _convert(tmp_path, fake_marker, have_java)
    first = next(t for t in _files(result.epub).values() if "The Harbor Ledgers" in t)
    notes = first.partition('<section class="notes"')[2]
    asides = re.findall(r'<aside class="note" id="([^"]+)"[^>]*>(.*?)</aside>', notes, re.S)
    assert len(asides) == 4
    note_id, body = asides[0]
    assert "With thanks to the village archive" in body
    assert 'class="backlink"' in body and "<a " not in body
    assert re.fullmatch(r"n[0-9]+-u0", note_id)
    info = [c.name for c in result.report.checks if c.kind == "info"]
    assert "Notes printed without a number" in info
