"""Stage 1: run Marker once per PDF and cache the result.

Marker runs in its own pinned, isolated environment through ``uvx`` so that
PyTorch and the model stack never enter this project's environment. Its JSON
output is cached under a key of PDF SHA-256, Marker version, mode and flags;
stages 2 and 3 rerun from that cache.

A born-digital PDF runs in ``no_ocr`` mode on the CPU. A scanned PDF runs in
``vllm`` mode, where a vision model reads every page; that work is sent in
chunks of pages, each cached on its own, so an interrupted run loses one
chunk and not the book. Where the vision model runs (this machine or Modal)
is not part of the cache key: the result is the same book either way.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

MARKER_VERSION = "2.2.1"
MARKER_PYTHON = "3.12"
DEFAULT_MODE = "no_ocr"
# Flags that change Marker's output and therefore belong in the cache key.
BASE_FLAGS = ("--output_format", "json", "--keep_headers_footers")
ALLOWED_MODES = ("no_ocr", "fast", "vllm")
OCR_MODES = ("fast", "vllm")  # modes whose text is OCR, not the PDF's text layer
CHUNK_PAGES = 50


class MarkerError(RuntimeError):
    pass


@dataclass
class MarkerResult:
    cache_dir: Path
    json_path: Path
    meta_path: Path
    key: dict
    from_cache: bool

    def load(self) -> dict:
        with open(self.json_path, encoding="utf-8") as f:
            return json.load(f)

    def load_meta(self) -> dict:
        if not self.meta_path.exists():
            return {}
        with open(self.meta_path, encoding="utf-8") as f:
            return json.load(f)


def cache_key(sha256: str, mode: str = DEFAULT_MODE, extra_flags: tuple[str, ...] = ()) -> dict:
    return {
        "pdf_sha256": sha256,
        "marker_version": MARKER_VERSION,
        "mode": mode,
        "flags": list(BASE_FLAGS) + list(extra_flags),
    }


def cache_dir_for(work: Path, key: dict) -> Path:
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:10]
    return work / "cache" / f"{key['pdf_sha256'][:16]}-{digest}"


def _link_or_copy(src: Path, dst: Path) -> None:
    if dst.exists():
        return
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def run_marker(
    pdf: Path,
    sha256: str,
    work: Path,
    mode: str = DEFAULT_MODE,
    page_range: str | None = None,
    force: bool = False,
    log=print,
    env: dict[str, str] | None = None,
    backend: str = "local",
) -> MarkerResult:
    """Return cached Marker output for ``pdf``, running Marker if needed.

    ``env`` adds to Marker's environment: the address of the model server
    for ``vllm`` mode. ``backend`` is recorded with the result.
    """
    if mode not in ALLOWED_MODES:
        raise MarkerError(f"mode {mode!r} is not allowed; use one of {ALLOWED_MODES}")
    extra = ("--page_range", page_range) if page_range else ()
    key = cache_key(sha256, mode, extra)
    cdir = cache_dir_for(work, key)
    out_dir = cdir / "marker"
    json_path = out_dir / "book" / "book.json"
    meta_path = out_dir / "book" / "book_meta.json"
    key_path = cdir / "key.json"

    if json_path.exists() and key_path.exists() and not force:
        return MarkerResult(cdir, json_path, meta_path, key, from_cache=True)

    cdir.mkdir(parents=True, exist_ok=True)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    # A fixed file name keeps Marker's output path predictable whatever the
    # source file is called.
    local_pdf = cdir / "book.pdf"
    _link_or_copy(pdf, local_pdf)

    cmd = [
        "uvx",
        "--python",
        MARKER_PYTHON,
        "--from",
        f"marker-pdf=={MARKER_VERSION}",
        "marker_single",
        str(local_pdf),
        "--mode",
        mode,
        *BASE_FLAGS,
        *extra,
        "--output_dir",
        str(out_dir),
        "--disable_tqdm",
    ]
    run_env = _marker_env()
    run_env.update(env or {})
    pages = f" pages {page_range}" if page_range else ""
    log(f"marker {MARKER_VERSION} --mode {mode}: {pdf.name}{pages}")
    started = time.time()
    proc = subprocess.run(
        cmd, env=run_env, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    elapsed = time.time() - started
    (cdir / "marker.log").write_text(
        (proc.stdout or "") + "\n--- stderr ---\n" + (proc.stderr or ""), encoding="utf-8"
    )
    if proc.returncode != 0 or not json_path.exists():
        tail = "\n".join((proc.stderr or proc.stdout or "").splitlines()[-15:])
        raise MarkerError(
            f"Marker failed (exit {proc.returncode}). See {cdir / 'marker.log'}\n{tail}"
        )

    key_record = dict(key, seconds=round(elapsed, 1), source_name=pdf.name, backend=backend)
    key_path.write_text(json.dumps(key_record, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"marker done in {elapsed:.0f}s -> {json_path}")
    return MarkerResult(cdir, json_path, meta_path, key, from_cache=False)


def chunk_ranges(pages: int, size: int = CHUNK_PAGES) -> list[tuple[int, int]]:
    """Inclusive page ranges that cover a PDF."""
    return [(a, min(a + size, pages) - 1) for a in range(0, pages, size)]


def chunk_result(work: Path, sha256: str, mode: str, first: int, last: int) -> MarkerResult:
    """Where the result for one chunk of pages is cached."""
    key = cache_key(sha256, mode, ("--page_range", f"{first}-{last}"))
    cdir = cache_dir_for(work, key)
    json_path = cdir / "marker" / "book" / "book.json"
    cached = json_path.exists() and (cdir / "key.json").exists()
    return MarkerResult(cdir, json_path, json_path.with_name("book_meta.json"), key, cached)


def store_chunk(result: MarkerResult, tree_json: str, backend: str, seconds: float) -> None:
    """Cache a chunk that was converted somewhere else."""
    result.json_path.parent.mkdir(parents=True, exist_ok=True)
    result.json_path.write_text(tree_json, encoding="utf-8")
    record = dict(result.key, seconds=round(seconds, 1), backend=backend)
    (result.cache_dir / "key.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def merge_chunks(results: list[MarkerResult], pages: int) -> dict:
    """One page tree from the chunks of one PDF. Marker keeps page numbers."""
    by_page: dict[int, dict] = {}
    for r in results:
        by_page.update(page_nodes(r.load()))
    children = [by_page[i] for i in range(pages) if i in by_page]
    return {"block_type": "Document", "children": children, "metadata": {}}


def has_text(node: dict | None) -> bool:
    """Did OCR return any words for this page?"""
    if not node:
        return False
    stack = list(node.get("children") or [])
    while stack:
        child = stack.pop()
        if (child.get("html") or "").strip():
            return True
        stack.extend(child.get("children") or [])
    return False


# A page is not blank when this share of it is clearly darker than its paper.
# Measured on scans: a blank page gives 0, a page with a few lines of text
# 0.007. The bar is set low, for a page that holds one line: reading a blank
# page a second time costs little, and leaving a dedication out does not.
INKED = 0.0003
INK_CONTRAST = 60  # grey levels below the page's median


def ink_share(pix) -> float:
    """Share of a rendered page that is clearly darker than its background."""
    counts = [0] * 256
    for v in pix.samples:
        counts[v] += 1
    total = len(pix.samples) or 1
    seen, median = 0, 255
    for level, n in enumerate(counts):
        seen += n
        if seen * 2 >= total:
            median = level
            break
    return sum(counts[: max(median - INK_CONTRAST, 0)]) / total


def inked_pages(pdf: Path, candidates: list[int]) -> list[int]:
    """Those of ``candidates`` that have something printed on them."""
    if not candidates:
        return []
    import pymupdf

    out = []
    doc = pymupdf.open(pdf)
    try:
        for i in candidates:
            pix = doc[i].get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
            if ink_share(pix) >= INKED:
                out.append(i)
    finally:
        doc.close()
    return out


def pages_to_reread(
    pdf: Path, sha256: str, pages: int, work: Path, mode: str, tree: dict
) -> list[int]:
    """Pages that have ink but no text, and have not been tried on their own yet.

    A vision model under load now and then returns nothing for a page it
    reads without trouble by itself.
    """
    nodes = page_nodes(tree)
    empty = [
        i
        for i in range(pages)
        if not has_text(nodes.get(i)) and not chunk_result(work, sha256, mode, i, i).from_cache
    ]
    return inked_pages(pdf, empty)


def with_rereads(tree: dict, sha256: str, pages: int, work: Path, mode: str) -> dict:
    """The tree with each empty page replaced by its own re-read, where that found text."""
    nodes = page_nodes(tree)
    for i in range(pages):
        if has_text(nodes.get(i)):
            continue
        single = chunk_result(work, sha256, mode, i, i)
        if single.from_cache:
            again = page_nodes(single.load()).get(i)
            if has_text(again):
                nodes[i] = again
    children = [nodes[i] for i in range(pages) if i in nodes]
    return {"block_type": "Document", "children": children, "metadata": {}}


def run_marker_chunked(
    pdf: Path,
    sha256: str,
    pages: int,
    work: Path,
    mode: str = "vllm",
    force: bool = False,
    log=print,
    env=None,
    backend: str = "local",
) -> tuple[dict, bool]:
    """Convert a scanned PDF chunk by chunk. Returns (page tree, all from cache).

    ``env`` is the extra environment for Marker, or a function that returns
    it. A function is called only if something has to be converted, so that
    a model server is not started for a book that is already in the cache.

    In ``fast`` mode Marker 2.2.1 crashes on some pages that hold no text. A
    chunk that fails there is split until the pages at fault are found; they
    are left out, and the rest of the chunk is kept. A page left out has no
    entry in the tree.

    A page that has ink but came back without text is read once more by
    itself.
    """
    resolved: dict = {}

    def run_env() -> dict[str, str] | None:
        if "env" not in resolved:
            resolved["env"] = env() if callable(env) else env
        return resolved["env"]

    def convert(first: int, last: int) -> list[MarkerResult]:
        try:
            return [
                run_marker(
                    pdf, sha256, work, mode=mode, page_range=f"{first}-{last}",
                    force=force, log=log, env=run_env(), backend=backend,
                )
            ]  # fmt: skip
        except MarkerError:
            if mode != "fast":
                raise  # a vision-model failure is the server's; splitting would not help
            if first == last:
                log(f"page {first + 1} could not be read and is left empty")
                return []
            mid = (first + last) // 2
            return convert(first, mid) + convert(mid + 1, last)

    results = []
    cached = True
    for first, last in chunk_ranges(pages):
        whole = chunk_result(work, sha256, mode, first, last)
        if whole.from_cache and not force:
            results.append(whole)
            continue
        cached = False
        pieces = convert(first, last)
        if len(pieces) == 1 and pieces[0].json_path == whole.json_path:
            results.append(pieces[0])
            continue
        # keep the outcome of the splitting, so the next run does not repeat it
        tree = merge_chunks(pieces, pages)
        store_chunk(whole, json.dumps(tree, ensure_ascii=False), backend, 0.0)
        results.append(whole)
    tree = merge_chunks(results, pages)
    if mode == "vllm":
        for i in pages_to_reread(pdf, sha256, pages, work, mode, tree):
            cached = False
            log(f"page {i + 1} came back empty; reading it again by itself")
            try:
                convert(i, i)
            except MarkerError as exc:  # the page stays empty; the report will say so
                log(f"page {i + 1} could not be re-read: {str(exc).splitlines()[0]}")
        tree = with_rereads(tree, sha256, pages, work, mode)
    return tree, cached


def _marker_env() -> dict:
    env = dict(os.environ)
    env.update(
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
        HF_HUB_DISABLE_SYMLINKS_WARNING="1",
        TORCH_DEVICE="cpu",
    )
    return env


def run_marker_many(
    items: list[tuple[Path, str]],
    work: Path,
    mode: str = DEFAULT_MODE,
    force: bool = False,
    log=print,
) -> list[MarkerResult]:
    """Marker output for several PDFs: the parts of one book.

    PDFs not yet in the cache are converted in one Marker run, so the models
    load once rather than once per part. Each result is cached under its own
    PDF's hash, exactly as :func:`run_marker` caches it.
    """
    if mode not in ALLOWED_MODES:
        raise MarkerError(f"mode {mode!r} is not allowed; use one of {ALLOWED_MODES}")
    done: dict[str, MarkerResult] = {}
    todo: list[tuple[Path, str, dict, Path]] = []
    for pdf, sha in items:
        key = cache_key(sha, mode)
        cdir = cache_dir_for(work, key)
        json_path = cdir / "marker" / "book" / "book.json"
        if json_path.exists() and (cdir / "key.json").exists() and not force:
            done[sha] = MarkerResult(
                cdir, json_path, json_path.with_name("book_meta.json"), key, from_cache=True
            )
        elif sha not in {t[1] for t in todo}:
            todo.append((pdf, sha, key, cdir))

    if len(todo) > 1:
        batch = work / "cache" / f"_batch-{os.getpid()}"
        in_dir, out_dir = batch / "in", batch / "out"
        if batch.exists():
            shutil.rmtree(batch)
        in_dir.mkdir(parents=True)
        for pdf, sha, _, _ in todo:
            _link_or_copy(pdf, in_dir / f"{sha[:16]}.pdf")
        cmd = [
            "uvx",
            "--python",
            MARKER_PYTHON,
            "--from",
            f"marker-pdf=={MARKER_VERSION}",
            "marker",
            str(in_dir),
            "--mode",
            mode,
            *BASE_FLAGS,
            "--output_dir",
            str(out_dir),
            "--workers",
            str(min(4, len(todo))),
        ]
        log(f"marker {MARKER_VERSION} --mode {mode}: {len(todo)} parts in one run")
        started = time.time()
        proc = subprocess.run(
            cmd,
            env=_marker_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        elapsed = time.time() - started
        text = "\n".join([proc.stdout or "", "--- stderr ---", proc.stderr or ""])
        for pdf, sha, key, cdir in todo:
            src = out_dir / sha[:16] / f"{sha[:16]}.json"
            if not src.exists():
                continue  # converted singly below, which reports the error
            dest = cdir / "marker" / "book"
            if dest.exists():
                shutil.rmtree(dest)
            dest.mkdir(parents=True)
            shutil.move(str(src), dest / "book.json")
            meta = src.with_name(f"{sha[:16]}_meta.json")
            if meta.exists():
                shutil.move(str(meta), dest / "book_meta.json")
            (cdir / "marker.log").write_text(text, encoding="utf-8")
            record = dict(key, seconds=round(elapsed / len(todo), 1), source_name=pdf.name)
            (cdir / "key.json").write_text(
                json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            done[sha] = MarkerResult(
                cdir, dest / "book.json", dest / "book_meta.json", key, from_cache=False
            )
        shutil.rmtree(batch, ignore_errors=True)
        log(f"marker done in {elapsed:.0f}s, {len(done)} of {len(items)} parts ready")

    for pdf, sha, _, _ in todo:
        if sha not in done:
            done[sha] = run_marker(pdf, sha, work, mode=mode, force=force, log=log)
    return [done[sha] for _, sha in items]


def page_nodes(marker_json: dict) -> dict[int, dict]:
    """Marker's page trees keyed by page index."""
    out: dict[int, dict] = {}
    for node in marker_json.get("children", []):
        try:
            out[int(node["id"].split("/")[2])] = node
        except (KeyError, IndexError, ValueError):
            continue
    return out


def merge_marker_pages(trees: list[dict], page_map: list[tuple[int, int]]) -> dict:
    """One page tree for a book made of several Marker runs.

    ``page_map`` gives, for each page of the book, which run it came from
    and its page index there. Used for a book in parts and for a long scan
    converted in chunks.
    """
    nodes = [page_nodes(t) for t in trees]
    children = []
    for j, (run, local) in enumerate(page_map):
        node = nodes[run].get(local)
        if node is None:
            continue
        node = dict(node)
        node["id"] = f"/page/{j}/Page/{j}"
        children.append(node)
    return {"block_type": "Document", "children": children, "metadata": {}}
