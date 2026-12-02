"""The pieces around the Modal backend that can be checked without Modal."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pymupdf
from synth import endnote_book

from m2e import marker_run, ocr_server
from m2e.marker_run import chunk_result, merge_chunks, store_chunk


def _constants(path: Path) -> dict[str, str]:
    """Top-level string constants of a module, read without importing it."""
    out = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            out[node.targets[0].id] = node.value.value
    return out


def test_modal_app_pins_the_same_versions():
    """The app runs in a container without this package, so it repeats two constants."""
    app = _constants(Path(marker_run.__file__).with_name("modal_app.py"))
    assert app["MARKER_VERSION"] == marker_run.MARKER_VERSION
    assert app["MODEL"] == ocr_server.MODEL_NAME


def test_chunk_pdf_holds_only_its_pages(tmp_path):
    from m2e.modal_client import chunk_pdf

    pdf = endnote_book().save(tmp_path / "book.pdf")
    data = chunk_pdf(pdf, 2, 4)
    doc = pymupdf.open(stream=data, filetype="pdf")
    assert doc.page_count == 3
    assert "Introduction" in doc[0].get_text()  # the running head of the book's third page


def test_page_numbers_are_shifted_back_to_the_book():
    from m2e.modal_client import renumber

    tree = {
        "children": [
            {"id": "/page/0/Page/0", "children": [{"id": "/page/0/Text/3", "children": None}]},
            {"id": "/page/1/Page/1", "children": []},
        ]
    }
    out = renumber(tree, 50)
    assert [p["id"] for p in out["children"]] == ["/page/50/Page/0", "/page/51/Page/1"]
    assert out["children"][0]["children"][0]["id"] == "/page/50/Text/3"


def test_a_chunk_converted_elsewhere_is_cached_like_a_local_one(tmp_path):
    work = tmp_path / "work"
    sha = "ab" * 32
    first = chunk_result(work, sha, "vllm", 0, 49)
    assert not first.from_cache
    tree = {"children": [{"id": "/page/3/Page/0"}]}
    store_chunk(first, json.dumps(tree), backend="modal", seconds=12.5)

    again = chunk_result(work, sha, "vllm", 0, 49)
    assert again.from_cache
    assert merge_chunks([again], 50)["children"] == tree["children"]
    record = json.loads((again.cache_dir / "key.json").read_text(encoding="utf-8"))
    assert record["backend"] == "modal" and record["mode"] == "vllm"
    # another range of the same PDF is a different cache entry
    assert not chunk_result(work, sha, "vllm", 50, 99).from_cache


def test_server_settings_for_marker():
    server = ocr_server.Server("http://127.0.0.1:8089/v1", "llamacpp", 8)
    assert server.env() == {
        "SURYA_INFERENCE_URL": "http://127.0.0.1:8089/v1",
        "SURYA_INFERENCE_BACKEND": "llamacpp",
        "SURYA_INFERENCE_PARALLEL": "8",
    }


def test_no_server_answers_on_an_unused_port():
    assert not ocr_server.is_ready("http://127.0.0.1:9/v1")


def test_fast_mode_splits_a_failing_chunk_and_skips_only_the_bad_page(tmp_path, monkeypatch):
    """Marker's CPU OCR crashes on some empty pages; the rest of the chunk is kept."""
    bad = {3}
    calls = []

    def fake_run(pdf, sha256, work, mode="no_ocr", page_range=None, **_):
        first, last = (int(x) for x in page_range.split("-"))
        calls.append((first, last))
        if any(first <= p <= last for p in bad):
            raise marker_run.MarkerError("crash on an empty page")
        res = chunk_result(work, sha256, mode, first, last)
        tree = {"children": [{"id": f"/page/{i}/Page/0"} for i in range(first, last + 1)]}
        store_chunk(res, json.dumps(tree), "local-cpu", 1.0)
        return chunk_result(work, sha256, mode, first, last)

    monkeypatch.setattr(marker_run, "run_marker", fake_run)
    work = tmp_path / "work"
    tree, cached = marker_run.run_marker_chunked(
        Path("scan.pdf"), "cd" * 32, 8, work, mode="fast", log=lambda *_: None
    )
    pages = [int(n["id"].split("/")[2]) for n in tree["children"]]
    assert pages == [0, 1, 2, 4, 5, 6, 7] and not cached
    assert (3, 3) in calls

    # the outcome is cached under the whole chunk: nothing runs the second time
    calls.clear()
    again, cached = marker_run.run_marker_chunked(
        Path("scan.pdf"), "cd" * 32, 8, work, mode="fast", log=lambda *_: None
    )
    assert cached and not calls and again == tree


def test_vision_mode_does_not_split_on_failure(tmp_path, monkeypatch):
    import pytest

    def fake_run(*args, **kwargs):
        raise marker_run.MarkerError("the model server is down")

    monkeypatch.setattr(marker_run, "run_marker", fake_run)
    with pytest.raises(marker_run.MarkerError):
        marker_run.run_marker_chunked(
            Path("scan.pdf"), "ef" * 32, 8, tmp_path, mode="vllm", log=lambda *_: None
        )


def test_ink_tells_a_blank_scan_page_from_a_sparse_one(tmp_path):
    """Grey paper with nothing on it is blank; three short lines are not."""
    from synth import SynthBook

    b = SynthBook()
    b.new_page()  # 0: blank
    b.new_page()  # 1: three short lines
    b.lines(["a few words", "on a page", "and no more"], indent=0)
    b.new_page()  # 2: blank
    doc = pymupdf.open()
    for page in b.doc:  # as a scan: every page an image on off-white paper
        pix = page.get_pixmap(dpi=100, colorspace=pymupdf.csGRAY)
        pix.gamma_with(1.0)
        new = doc.new_page(width=432, height=648)
        new.draw_rect(new.rect, color=None, fill=(0.87, 0.87, 0.87))
        new.insert_image(new.rect, pixmap=pix, keep_proportion=False, overlay=True)
    path = tmp_path / "scan.pdf"
    doc.save(path)
    assert marker_run.inked_pages(path, [0, 1, 2]) == [1]


def test_only_inked_pages_without_text_are_read_again(tmp_path):
    work = tmp_path / "work"
    sha = "12" * 32
    pdf = endnote_book().save_scan(tmp_path / "scan.pdf")
    # pages 0 to 2 came back: page 1 with no blocks at all
    tree = {
        "children": [
            {
                "id": "/page/0/Page/0",
                "children": [{"id": "/page/0/Text/0", "html": "<p>words</p>"}],
            },
            {"id": "/page/1/Page/0", "children": []},
            {"id": "/page/2/Page/0", "children": [{"id": "/page/2/Picture/0", "html": ""}]},
        ]
    }
    assert marker_run.pages_to_reread(pdf, sha, 3, work, "vllm", tree) == [1, 2]
    # page 1 read by itself has text; page 2 is a picture and stays as it was
    again = {
        "children": [{"id": "/page/1/Page/0", "children": [{"id": "x", "html": "<p>found</p>"}]}]
    }
    store_chunk(chunk_result(work, sha, "vllm", 1, 1), json.dumps(again), "local", 1.0)
    store_chunk(chunk_result(work, sha, "vllm", 2, 2), json.dumps({"children": []}), "local", 1.0)
    fixed = marker_run.with_rereads(tree, sha, 3, work, "vllm")
    assert fixed["children"][1]["children"][0]["html"] == "<p>found</p>"
    assert fixed["children"][2] == tree["children"][2]
    # nothing is asked for twice
    assert marker_run.pages_to_reread(pdf, sha, 3, work, "vllm", fixed) == []
