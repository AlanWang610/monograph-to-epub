"""Regression run over real books, when they are present locally.

The books are not in this repository. With a ``pdfs/`` folder beside the
tests, every PDF in it must convert and pass every hard invariant. Marker
output is cached under ``work/``, so only the first run of a book is slow.

    uv run pytest -m corpus
"""

from __future__ import annotations

from pathlib import Path

import pytest

from m2e.pipeline import Options, convert

ROOT = Path(__file__).resolve().parent.parent
PDFS = sorted((ROOT / "pdfs").glob("*.pdf")) if (ROOT / "pdfs").is_dir() else []

pytestmark = pytest.mark.corpus


@pytest.mark.skipif(not PDFS, reason="no local pdfs/ folder")
@pytest.mark.parametrize("pdf", PDFS, ids=[f"book{i + 1}" for i in range(len(PDFS))])
def test_book_passes_every_hard_invariant(pdf: Path, have_java: bool):
    opts = Options(work=ROOT / "work", books_dir=ROOT / "books", epubcheck=have_java)
    result = convert(pdf, opts, log=lambda *_: None)
    report = result.report
    assert report.passed, [f"{c.name}: {c.detail}" for c in report.hard_failures]
    assert result.epub is not None and result.epub.exists()
    assert report.stats["notes"] == report.stats["note_links"] > 0
