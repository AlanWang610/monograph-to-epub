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
        """``marker_json`` is one page tree, or a tree per file name for a book in parts."""
        from m2e import pipeline
        from m2e.marker_run import MarkerResult

        def fake(pdf, sha256, work, mode="no_ocr", page_range=None, force=False, log=print, **_):
            tree = marker_json if "children" in marker_json else marker_json[Path(pdf).name]
            cdir = Path(work) / "cache" / sha256[:16]
            cdir.mkdir(parents=True, exist_ok=True)
            path = cdir / "book.json"
            path.write_text(json.dumps(tree), encoding="utf-8")
            return MarkerResult(
                cdir, path, cdir / "book_meta.json", {"mode": mode}, from_cache=True
            )

        def fake_many(items, work, mode="no_ocr", force=False, log=print, **_):
            return [fake(pdf, sha, work, mode) for pdf, sha in items]

        def fake_chunked(pdf, sha256, pages, work, mode="vllm", **_):
            return fake(pdf, sha256, work, mode).load(), True

        class NoServer:
            """Tests never start a model server."""

            def __init__(self, *args, **kwargs):
                pass

            def get(self):
                raise AssertionError("a test tried to start the OCR model server")

            def close(self):
                pass

        monkeypatch.setattr(pipeline, "run_marker", fake)
        monkeypatch.setattr(pipeline, "run_marker_many", fake_many)
        monkeypatch.setattr(pipeline, "run_marker_chunked", fake_chunked)
        monkeypatch.setattr(pipeline, "OcrSession", NoServer)

    return install


@pytest.fixture
def have_java() -> bool:
    return shutil.which("java") is not None


__all__ = ["SynthBook", "endnote_book"]
