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
    help="Convert born-digital monograph PDFs into EPUB 3 for a Kobo.",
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


@app.command("probe")
def probe_cmd(
    pdf: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="PDF to profile.")],
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the full profile as JSON.")
    ] = False,
) -> None:
    """Profile a PDF: structure, note-marker encoding, text-layer quirks."""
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
    except (MarkerError, PandocError, ValueError) as exc:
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
    pdf: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="PDF to convert.")],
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
) -> None:
    """Convert one PDF into an EPUB and a report."""
    from m2e.pipeline import Options

    opts = Options(
        work=work, books_dir=books, out_dir=out, force=force, show_page_numbers=not hide_page_numbers,
        marker_mode=marker_mode, notes=notes, epubcheck=epubcheck,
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
) -> None:
    """Convert every PDF in a folder. One failure does not stop the rest."""
    from m2e.pipeline import Options

    pdfs = sorted(folder.glob("*.pdf"))
    if not pdfs:
        typer.secho(f"No PDFs in {folder}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2)
    outcome: dict[str, int] = {}
    for pdf in pdfs:
        opts = Options(
            work=work, books_dir=books, force=force, show_page_numbers=not hide_page_numbers, epubcheck=epubcheck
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


if __name__ == "__main__":
    app()
