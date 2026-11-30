from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from synth import SynthBook, endnote_book  # noqa: E402


@pytest.fixture
def endnote_pdf(tmp_path: Path) -> tuple[Path, dict]:
    book = endnote_book()
    return book.save(tmp_path / "synthetic.pdf"), book.marker_json()


@pytest.fixture
def fake_marker(monkeypatch):
    """Stand in for Stage 1: hand the pipeline a prepared block tree."""

    def install(marker_json: dict):
        from m2e import pipeline
        from m2e.marker_run import MarkerResult

        def fake(pdf, sha256, work, mode="no_ocr", page_range=None, force=False, log=print):
            cdir = Path(work) / "cache" / sha256[:16]
            cdir.mkdir(parents=True, exist_ok=True)
            path = cdir / "book.json"
            path.write_text(json.dumps(marker_json), encoding="utf-8")
            return MarkerResult(
                cdir, path, cdir / "book_meta.json", {"mode": mode}, from_cache=True
            )

        monkeypatch.setattr(pipeline, "run_marker", fake)

    return install


@pytest.fixture
def have_java() -> bool:
    return shutil.which("java") is not None


__all__ = ["SynthBook", "endnote_book"]
