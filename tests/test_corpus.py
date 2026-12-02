"""Regression run over real books, when they are present locally.

The books are not in this repository. With a ``pdfs/`` folder beside the
tests, every book in it must convert and pass every hard invariant: each PDF
is a book, and each subfolder of PDFs is one book in parts. Marker output is
cached under ``work/``, so only the first run of a book is slow. A scanned
book whose pages are not in the cache yet starts the local OCR server.

    uv run pytest -m corpus
"""

from __future__ import annotations

from pathlib import Path

import pytest

from m2e.pipeline import Options, convert
from m2e.source import is_book

ROOT = Path(__file__).resolve().parent.parent
BOOKS = (
    sorted(p for p in (ROOT / "pdfs").iterdir() if is_book(p)) if (ROOT / "pdfs").is_dir() else []
)

pytestmark = pytest.mark.corpus


@pytest.mark.skipif(not BOOKS, reason="no local pdfs/ folder")
@pytest.mark.parametrize("book", BOOKS, ids=[f"book{i + 1}" for i in range(len(BOOKS))])
def test_book_passes_every_hard_invariant(book: Path, have_java: bool):
    opts = Options(work=ROOT / "work", books_dir=ROOT / "books", epubcheck=have_java)
    result = convert(book, opts, log=lambda *_: None)
    report = result.report
    assert report.passed, [f"{c.name}: {c.detail}" for c in report.hard_failures]
    assert result.epub is not None and result.epub.exists()
    if report.stats["source_kind"] == "born-digital":
        # every numbered note has its marker; a scan is allowed to lose some
        groups = report.stats["note_groups"]
        assert all(not g["missing_markers"] for g in groups)
