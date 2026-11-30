"""Command-line entry point: ``m2e probe | convert | batch``."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import typer

from m2e.probe import OutOfScopeError, format_profile, probe

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Convert born-digital monograph PDFs into EPUB 3 for a Kobo.",
)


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
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, help="PDF to profile."),
    as_json: bool = typer.Option(False, "--json", help="Print the full profile as JSON."),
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


if __name__ == "__main__":
    app()
