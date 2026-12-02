"""Send the chunks of scanned PDFs to the Modal app and cache what comes back.

Each chunk goes up as a PDF of its own, holding only its pages, so no call
carries the whole book. Results land in the same cache as chunks converted
on this machine: a book read on Modal is not read again locally.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pymupdf

from m2e.marker_run import (
    BASE_FLAGS,
    MarkerError,
    chunk_ranges,
    chunk_result,
    merge_chunks,
    pages_to_reread,
    store_chunk,
    with_rereads,
)
from m2e.source import Part

_PAGE_ID = re.compile(r"^/page/([0-9]+)/")
WAIT_SECONDS = 2400  # for one chunk: a cold start loads the model before any page is read


def chunk_pdf(path: Path, first: int, last: int) -> bytes:
    """The pages ``first`` to ``last`` of a PDF, as a PDF."""
    src = pymupdf.open(path)
    out = pymupdf.open()
    out.insert_pdf(src, from_page=first, to_page=last, links=False, annots=False)
    data = out.tobytes(deflate=True)
    out.close()
    src.close()
    return data


def renumber(tree: dict, offset: int) -> dict:
    """Shift the page numbers in Marker's ids: the chunk's page 0 is the book's ``offset``."""

    def shift(node: dict) -> None:
        m = _PAGE_ID.match(node.get("id") or "")
        if m:
            node["id"] = f"/page/{int(m.group(1)) + offset}/" + node["id"][m.end() :]
        for child in node.get("children") or []:
            shift(child)

    for page in tree.get("children") or []:
        shift(page)
    return tree


def _merged(part: Part, work: Path) -> dict:
    chunks = [chunk_result(work, part.sha256, "vllm", a, b) for a, b in chunk_ranges(part.pages)]
    return merge_chunks(chunks, part.pages)


def run_modal(parts: list[Part], work: Path, log=print) -> list[tuple[dict, bool]]:
    """Marker's page tree for each scanned part, and whether it was all cached."""
    jobs = []
    for part in parts:
        for first, last in chunk_ranges(part.pages):
            res = chunk_result(work, part.sha256, "vllm", first, last)
            if not res.from_cache:
                jobs.append((part, first, last, res))
    converted = {id(part) for part, *_ in jobs}
    _send(jobs, work, log)

    # A page that has ink but came back without text is read again by itself.
    again = []
    for part in parts:
        tree = _merged(part, work)
        for i in pages_to_reread(part.path, part.sha256, part.pages, work, "vllm", tree):
            again.append((part, i, i, chunk_result(work, part.sha256, "vllm", i, i)))
    if again:
        log(f"modal: {len(again)} pages came back empty; reading them again one by one")
        converted |= {id(part) for part, *_ in again}
        _send(again, work, log)

    return [
        (
            with_rereads(_merged(part, work), part.sha256, part.pages, work, "vllm"),
            id(part) not in converted,
        )
        for part in parts
    ]


def _send(jobs: list, work: Path, log) -> None:
    """Convert (part, first, last, cache entry) jobs on Modal and cache the results."""
    if jobs:
        try:
            import modal
        except ImportError as exc:
            raise MarkerError("--ocr modal needs the modal package: uv sync --extra modal") from exc
        from m2e.modal_app import APP_NAME

        try:
            ocr = modal.Cls.from_name(APP_NAME, "MarkerOCR")()
        except Exception as exc:  # not deployed, or no Modal token on this machine
            raise MarkerError(
                f"the Modal app {APP_NAME!r} is not reachable ({exc}). Deploy it with: "
                "uv run --extra modal modal deploy src/m2e/modal_app.py"
            ) from exc
        pages = sum(last - first + 1 for _, first, last, _ in jobs)
        log(f"modal: sending {len(jobs)} chunks, {pages} pages")
        # All chunks are queued at once; the app works through them on one GPU.
        calls = [
            ocr.convert.spawn(chunk_pdf(part.path, first, last), list(BASE_FLAGS))
            for part, first, last, _ in jobs
        ]
        for (_part, first, last, res), call in zip(jobs, calls, strict=True):
            try:
                out = call.get(timeout=WAIT_SECONDS)
            except TimeoutError as exc:
                raise MarkerError(
                    f"Modal did not return pages {first}-{last} within {WAIT_SECONDS // 60} "
                    f"minutes. See: modal app logs {APP_NAME}"
                ) from exc
            except Exception as exc:  # the container's own error, with Marker's log tail
                raise MarkerError(f"Modal failed on pages {first}-{last}: {exc}") from exc
            tree = renumber(json.loads(out["json"]), first)
            store_chunk(res, json.dumps(tree, ensure_ascii=False), "modal", out["seconds"])
            if last > first:
                log(f"modal: pages {first}-{last} done in {out['seconds']:.0f}s")
            for line in out.get("log") or []:
                log(f"modal: marker said: {line[:200]}")
