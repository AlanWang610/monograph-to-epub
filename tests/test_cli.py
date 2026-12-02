"""The command line: one book, a folder of parts, a batch of both."""

from __future__ import annotations

from pathlib import Path

from synth import endnote_book, parts_book
from typer.testing import CliRunner

from m2e.cli import app

runner = CliRunner()


def _args(tmp_path: Path) -> list[str]:
    return ["--work", str(tmp_path / "work"), "--books", str(tmp_path / "books"), "--no-epubcheck"]


def test_probe_lists_the_parts_of_a_folder(tmp_path):
    folder = tmp_path / "volume"
    parts_book(folder, skip=(2,))
    result = runner.invoke(app, ["probe", str(folder), "--work", str(tmp_path / "work")])
    assert result.exit_code == 0, result.output
    assert "parts           3" in result.output
    # the essays arrive in page order, not file-name order
    assert result.output.index("ch-c.pdf") < result.output.index("ch-b.pdf")
    assert "MISSING?" in result.output and "4–6" in result.output
    assert "cover sheet" in result.output


def test_probe_names_the_source_kind(tmp_path):
    scan = endnote_book().save_scan(tmp_path / "scan.pdf")
    result = runner.invoke(app, ["probe", str(scan)])
    assert result.exit_code == 0, result.output
    assert "scanned" in result.output and "page images" in result.output


def test_batch_converts_pdfs_and_folders_of_parts(tmp_path, fake_marker):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    single = endnote_book()
    single.save(inbox / "monograph.pdf")
    trees = parts_book(inbox / "volume")
    trees["monograph.pdf"] = single.marker_json()
    (inbox / "notes.txt").write_text("not a book", encoding="utf-8")
    (inbox / "empty").mkdir()
    fake_marker(trees)

    result = runner.invoke(app, ["batch", str(inbox), *_args(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "2 of 2 books passed" in result.output
    out = tmp_path / "work" / "out"
    # one EPUB per book, each named after its book
    assert len(list(out.glob("*/*.epub"))) == 2
    assert not list(out.glob("*/book.epub"))


def test_convert_reports_a_scan_that_is_out_of_scope(tmp_path):
    spread = endnote_book().save_scan(tmp_path / "spread.pdf", two_up=True)
    result = runner.invoke(app, ["convert", str(spread), *_args(tmp_path)])
    assert result.exit_code == 2
    assert "OUT OF SCOPE" in result.output
