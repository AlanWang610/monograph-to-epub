"""Command-line entry point: ``m2e probe | convert | batch``."""

from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Annotated

import typer

from m2e.probe import OutOfScopeError, format_profile, probe

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Convert monograph PDFs, or folders of PDF parts, into EPUB 3 for a Kobo.",
)

WorkOpt = Annotated[Path, typer.Option("--work", help="Folder for caches, builds and output.")]
BooksOpt = Annotated[Path, typer.Option("--books", help="Folder of per-book override files.")]
ForceOpt = Annotated[
    bool, typer.Option("--force", help="Write the EPUB even if a hard invariant fails.")
]
HideOpt = Annotated[
    bool, typer.Option("--hide-page-numbers", help="Keep page anchors but do not show the numbers.")
]
ModeOpt = Annotated[
    str | None,
    typer.Option("--marker-mode", help="no_ocr (default) or fast for a garbled text layer."),
]
NotesOpt = Annotated[
    str | None, typer.Option("--notes", help="Force the note style: endnote, footnote or none.")
]
SourceOpt = Annotated[
    str | None,
    typer.Option("--source", help="Force the source kind: digital or scanned (default: detect)."),
]
OcrOpt = Annotated[
    str | None,
    typer.Option(
        "--ocr",
        help="Where scanned pages are read: local (this machine's GPU, default), modal, "
        "or fast (CPU, no note links).",
    ),
]
CheckOpt = Annotated[
    bool, typer.Option("--epubcheck/--no-epubcheck", help="Validate the EPUB with EPUBCheck.")
]


def _utf8_stdout() -> None:
    # Windows consoles default to a legacy code page; book text is not ASCII.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


@app.callback()
def _main() -> None:
    _utf8_stdout()


def _probe_folder(folder: Path, work: Path) -> None:
    """Print how a folder of parts would be joined."""
    from m2e.source import SMALL_GAP, load_book

    book = load_book(folder, work, None, log=lambda *_: None)
    typer.echo(f"folder          {folder.name}")
    typer.echo(f"book key        {book.key[:16]}…")
    typer.echo(f"parts           {len(book.parts)}, {len(book.page_map)} pages after joining")
    typer.echo("")
    typer.echo(f"{'part':<44} {'pages':>5} {'kept':>5}  {'printed':<12} source")
    for p in book.parts:
        kind = "scanned" if p.scanned else "born-digital"
        typer.echo(
            f"{p.path.name[-44:]:<44} {p.pages:>5} {len(p.keep):>5}  {p.printed_range():<12} {kind}"
        )
    for p in book.parts:
        for i, why in p.dropped.items():
            typer.echo(f"dropped         {p.path.name} page {i + 1}: {why}")
    for w in book.warnings + book.overlaps:
        typer.secho(f"warning         {w}", fg=typer.colors.YELLOW)
    for g in book.gaps:
        text = f"printed pages {g.label()} are not supplied (before {g.before})"
        if g.titles:
            text += ": " + "; ".join(g.titles[:4])
        if g.size > SMALL_GAP:
            typer.secho(f"MISSING?        {text}", fg=typer.colors.RED)
        else:
            typer.echo(f"small gap       {text}")


@app.command("probe")
def probe_cmd(
    pdf: Annotated[Path, typer.Argument(exists=True, help="PDF or folder of parts to profile.")],
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the full profile as JSON.")
    ] = False,
    work: WorkOpt = Path("work"),
) -> None:
    """Profile a PDF: structure, note-marker encoding, text-layer quirks."""
    if pdf.is_dir():
        _probe_folder(pdf, work)
        return
    profile = probe(pdf)
    if as_json:
        typer.echo(json.dumps(profile.to_dict(), ensure_ascii=False, indent=2))
    else:
        typer.echo(format_profile(profile))
    try:
        profile.check_in_scope()
    except OutOfScopeError as exc:
        typer.secho(f"\nOUT OF SCOPE: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc


def _convert_one(pdf: Path, opts) -> int:
    """Convert one PDF and print a summary. Returns a process exit code."""
    from m2e.marker_run import MarkerError
    from m2e.pipeline import convert
    from m2e.stage3.pandoc import PandocError

    try:
        result = convert(pdf, opts, log=typer.echo)
    except OutOfScopeError as exc:
        typer.secho(f"OUT OF SCOPE  {pdf.name}: {exc}", fg=typer.colors.RED, err=True)
        return 2
    except (MarkerError, PandocError, ValueError, RuntimeError) as exc:  # incl. OCR server
        typer.secho(f"ERROR  {pdf.name}: {exc}", fg=typer.colors.RED, err=True)
        return 3
    rep = result.report
    notes = rep.stats.get("notes", 0)
    typer.echo(
        f"[{rep.slug}] {rep.stats.get('sections', 0)} sections, {notes} notes, "
        f"{rep.stats.get('figures', 0)} figures, {result.seconds:.0f}s"
    )
    for c in rep.hard_failures:
        typer.secho(f"  HARD FAIL  {c.name}: {c.detail}", fg=typer.colors.RED)
        for item in c.items[:6]:
            typer.secho(f"      {item}", fg=typer.colors.RED)
    for c in rep.soft_failures:
        typer.secho(f"  flagged    {c.name}: {c.detail}", fg=typer.colors.YELLOW)
    if result.epub:
        colour = typer.colors.GREEN if rep.passed else typer.colors.YELLOW
        typer.secho(f"  EPUB    {result.epub}" + ("" if rep.passed else "  (forced)"), fg=colour)
    else:
        typer.secho(
            "  EPUB    not written: a hard invariant failed (use --force to write it anyway)",
            fg=typer.colors.RED,
        )
    typer.echo(f"  report  {result.report_md}")
    return 0 if rep.passed else 1


@app.command("convert")
def convert_cmd(
    pdf: Annotated[
        Path, typer.Argument(exists=True, help="PDF, or folder of PDF parts, to convert.")
    ],
    work: WorkOpt = Path("work"),
    books: BooksOpt = Path("books"),
    out: Annotated[
        Path | None, typer.Option("--out", help="Output folder (default: <work>/out/<slug>).")
    ] = None,
    force: ForceOpt = False,
    hide_page_numbers: HideOpt = False,
    marker_mode: ModeOpt = None,
    notes: NotesOpt = None,
    epubcheck: CheckOpt = True,
    source: SourceOpt = None,
    ocr: OcrOpt = None,
) -> None:
    """Convert one book, a PDF or a folder of PDF parts, into an EPUB and a report."""
    from m2e.pipeline import Options

    opts = Options(
        work=work, books_dir=books, out_dir=out, force=force, show_page_numbers=not hide_page_numbers,
        marker_mode=marker_mode, notes=notes, epubcheck=epubcheck, source=source, ocr=ocr,
    )  # fmt: skip
    raise typer.Exit(code=_convert_one(pdf, opts))


@app.command("batch")
def batch_cmd(
    folder: Annotated[Path, typer.Argument(exists=True, file_okay=False, help="Folder of PDFs.")],
    work: WorkOpt = Path("work"),
    books: BooksOpt = Path("books"),
    force: ForceOpt = False,
    hide_page_numbers: HideOpt = False,
    epubcheck: CheckOpt = True,
    ocr: OcrOpt = None,
) -> None:
    """Convert every book in a folder. One failure does not stop the rest.

    Each PDF in the folder is a book. Each subfolder that holds PDFs is one
    book in parts. The model server for scanned books starts once, when the
    first scanned book needs it, and stops when the batch ends.
    """
    from m2e.ocr_server import OcrSession
    from m2e.pipeline import Options
    from m2e.source import is_book

    pdfs = sorted(p for p in folder.iterdir() if is_book(p))
    if not pdfs:
        typer.secho(f"No PDFs in {folder}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)
    outcome: dict[str, int] = {}
    with OcrSession(work, typer.echo) as session:
        for pdf in pdfs:
            opts = Options(
                work=work, books_dir=books, force=force, show_page_numbers=not hide_page_numbers,
                epubcheck=epubcheck, ocr=ocr, ocr_session=session,
            )  # fmt: skip
            try:
                outcome[pdf.name] = _convert_one(pdf, opts)
            except Exception:  # a batch keeps going; the traceback says what broke
                typer.secho(
                    f"CRASH  {pdf.name}\n{traceback.format_exc()}", fg=typer.colors.RED, err=True
                )
                outcome[pdf.name] = 4
    passed = sum(1 for v in outcome.values() if v == 0)
    typer.echo(f"\n{passed} of {len(outcome)} books passed every hard invariant.")
    label = {
        0: "passed",
        1: "FAILED an invariant",
        2: "out of scope",
        3: "tool error",
        4: "crashed",
    }
    for name, code in outcome.items():
        typer.echo(f"  {label[code]:<20} {name[:70]}")
    raise typer.Exit(code=0 if passed == len(outcome) else 1)


@app.command("ocr-server")
def ocr_server_cmd(
    action: Annotated[str, typer.Argument(help="start, stop or status")],
    work: WorkOpt = Path("work"),
) -> None:
    """Control the local model server that reads scanned pages.

    ``convert`` and ``batch`` start and stop it by themselves. Start it by
    hand to keep the model loaded between runs.
    """
    from m2e import ocr_server

    if action == "start":
        server = ocr_server.ensure_server(work, typer.echo)
        typer.echo(f"ready: {server.describe()}")
    elif action == "stop":
        if not ocr_server.stop_server(work, typer.echo):
            typer.echo("no server was started from here")
    elif action == "status":
        state = ocr_server._read_state(work)
        url = state.get("url", "")
        ready = bool(url) and ocr_server.is_ready(url)
        typer.echo(f"{'ready' if ready else 'not running'}{': ' + url if ready else ''}")
        binary = ocr_server.find_binary()
        typer.echo(f"llama-server: {binary or 'not found'}")
    else:
        typer.secho("action must be start, stop or status", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)


if __name__ == "__main__":
    app()
