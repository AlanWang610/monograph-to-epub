# monograph-to-epub

Turns born-digital monograph PDFs into reflowable EPUB 3 reading copies for a Kobo,
with linked notes, a navigation table of contents and print page numbers.

The design and its settled decisions are in [scope.md](scope.md).

## Pipeline

1. **Marker 2** (`no_ocr`, CPU) parses each PDF once into a JSON block tree plus images. Cached.
2. **Post-processing** (`m2e`) repairs structure, links notes and inserts page anchors.
3. **pandoc** packages an EPUB 3, which **EPUBCheck** validates.

Every book gets a report of invariant results. A book that fails a hard invariant
produces no EPUB unless forced.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Java (for EPUBCheck).

```
uv sync
uv run m2e --help
```

Marker runs in its own isolated, pinned environment through `uvx`, so PyTorch never
enters the project environment.

## Usage

```
uv run m2e probe   pdfs/book.pdf     # profile a PDF: structure, note style, text-layer quirks
uv run m2e convert pdfs/book.pdf     # PDF -> work/out/<slug>/book.epub + report
uv run m2e batch   pdfs/             # every PDF in a folder
```

## What is not in this repository

Source PDFs, Marker output, extracted text and built EPUBs are never committed.
`pdfs/` and `work/` are gitignored. Tests run on synthetic PDFs generated at test time;
tests against real books run only when a local `pdfs/` folder is present.

## Status

Under construction, following the phases in scope.md.
