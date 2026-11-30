"""Run pandoc to package the chapter files as EPUB 3."""

from __future__ import annotations

import subprocess
from pathlib import Path

# Raw HTML passes through untouched; smart punctuation and Markdown inside
# HTML blocks are off so that pandoc never rewrites book text.
INPUT_FORMAT = "markdown-smart-markdown_in_html_blocks+raw_html+header_attributes"


class PandocError(RuntimeError):
    pass


def pandoc_path() -> str:
    try:
        import pypandoc

        return pypandoc.get_pandoc_path()
    except Exception:  # pragma: no cover - falls back to PATH
        return "pandoc"


def pandoc_version() -> str:
    try:
        out = subprocess.run(
            [pandoc_path(), "--version"], capture_output=True, text=True, check=True
        )
        return out.stdout.splitlines()[0].replace("pandoc", "").strip()
    except Exception:
        return "unknown"


def build_epub(
    md_files: list[Path],
    build_dir: Path,
    out_path: Path,
    css: Path,
    meta: Path,
    cover: Path | None = None,
    toc_depth: int = 2,
) -> None:
    cmd = [
        pandoc_path(),
        *[str(p) for p in md_files],
        "-f", INPUT_FORMAT,
        "-t", "epub3",
        "-o", str(out_path),
        f"--metadata-file={meta}",
        "--split-level=1",
        "--toc",
        f"--toc-depth={toc_depth}",
        f"--css={css}",
        f"--resource-path={build_dir}",
    ]  # fmt: skip
    if cover is not None and cover.exists():
        cmd.append(f"--epub-cover-image={cover}")
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not out_path.exists():
        raise PandocError(f"pandoc failed (exit {proc.returncode}):\n{proc.stderr[-2000:]}")
    return None
