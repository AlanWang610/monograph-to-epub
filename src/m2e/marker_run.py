"""Stage 1: run Marker once per PDF and cache the result.

Marker runs in its own pinned, isolated environment through ``uvx`` so that
PyTorch and the model stack never enter this project's environment. Its JSON
output is cached under a key of PDF SHA-256, Marker version, mode and flags;
stages 2 and 3 rerun from that cache.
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
ALLOWED_MODES = ("no_ocr", "fast")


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
) -> MarkerResult:
    """Return cached Marker output for ``pdf``, running Marker if needed."""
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
    env = dict(os.environ)
    env.update(
        PYTHONUTF8="1",
        PYTHONIOENCODING="utf-8",
        HF_HUB_DISABLE_SYMLINKS_WARNING="1",
        TORCH_DEVICE="cpu",
    )
    log(f"marker {MARKER_VERSION} --mode {mode}: {pdf.name}")
    started = time.time()
    proc = subprocess.run(
        cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace"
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

    key_record = dict(key, seconds=round(elapsed, 1), source_name=pdf.name)
    key_path.write_text(json.dumps(key_record, indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"marker done in {elapsed:.0f}s -> {json_path}")
    return MarkerResult(cdir, json_path, meta_path, key, from_cache=False)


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
