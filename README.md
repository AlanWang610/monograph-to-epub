# monograph-to-epub

Turns born-digital monograph PDFs into reflowable EPUB 3 reading copies for a
Kobo: linked notes, a navigation table of contents, and print page numbers so
that any passage can be found again in the PDF.

The design and its settled decisions are in [scope.md](scope.md). What Marker
turned out to do, and what that changed, is in
[docs/phase0-audit.md](docs/phase0-audit.md).

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Java (for EPUBCheck).

```
uv sync
uv run m2e --help
```

`uv sync` brings in pandoc and EPUBCheck. Marker runs in its own pinned
environment through `uvx` the first time a book is converted, so PyTorch never
enters the project environment. Its first run downloads the model files.

## Usage

```
uv run m2e probe   pdfs/book.pdf    # profile a PDF without converting it
uv run m2e convert pdfs/book.pdf    # one book
uv run m2e batch   pdfs/            # every PDF in a folder
```

Each book gets a folder under `work/out/<slug>/`:

| File | Contents |
| --- | --- |
| `book.epub` | The EPUB to load on the Kobo |
| `book.report.md` | Invariant results, notes per chapter, statistics |
| `book.report.json` | The same, plus section list and hyphenation samples |

A book that fails a hard invariant produces a report and no EPUB. `--force`
writes the EPUB anyway. `--hide-page-numbers` keeps the page anchors but does
not show the numbers.

## How it works

1. **Marker 2** (`no_ocr`, CPU) parses the PDF once into a block tree. The
   result is cached by PDF hash, Marker version, mode and flags, so later runs
   skip it.
2. **Post-processing** builds the book:
   - *ingest*: Marker gives block boundaries, types and order; the words,
     styles and images come from the PDF text layer.
   - *textfix*: logged repairs for glyphs the text layer misreports.
   - *furniture*: running heads and feet are removed and the printed page
     number of every page is recovered.
   - *structure*: sections from bookmarks, or from the printed Contents page.
   - *paragraphs*: lines are joined with the book's own hyphen encoding,
     paragraphs split by a page break are rejoined, and a page marker is
     placed at every page boundary.
   - *notes*: the notes section is parsed first, then each chapter is searched
     in order for markers 1 to N.
   - *figures*: images, tables and charts are rendered from the page.
3. **pandoc** packages the EPUB. Headings are Markdown; all other content is
   raw HTML, so pandoc cannot change a word. A page list is added afterwards
   and **EPUBCheck** validates the file.

## Invariants

| Invariant | Kind |
| --- | --- |
| The markers in each chapter are exactly its notes | Hard |
| Note numbers run 1 to N with no gaps or repeats | Hard |
| Every link target exists and every note links back | Hard |
| EPUBCheck reports 0 errors | Hard |
| Text written is within 1% of the PDF text layer | Soft |
| No private-use or replacement characters | Soft |
| Printed page numbers increase monotonically | Soft |
| No short text block repeats across many pages | Soft |

## Per-book overrides

Fixes for one book go in `books/<slug>.yaml`, never in generated files, so a
rerun reproduces them. The file is matched to its PDF by hash.
[books/example.yaml](books/example.yaml) documents every key: metadata, note
style, Marker mode, section boundaries, a page-number offset, and the type of
a single block.

## Tests

```
uv run pytest              # synthetic PDFs built at test time; no Marker needed
uv run pytest -m corpus    # real books, if a local pdfs/ folder exists
```

## What is not in this repository

Source PDFs, Marker output, extracted text, built EPUBs and per-book override
files are never committed: `pdfs/`, `work/` and `books/*` are gitignored. Tests
run on synthetic PDFs whose text was written for them.

## Status

| Phase | State |
| --- | --- |
| 0. Spike | Done. See the audit. |
| 1. Endnote-style books, end to end | Done on four sample books. Checks on the Kobo itself are still to do. |
| 2. Footnote-style books | Not started. Block quotations and paragraph repair, planned for this phase, are already in. |
| 3. Hardening | Batch command and override file are in. Mixed and symbol-marked notes and index links are not. |

Known limits today:

- Only endnote-style books convert. A footnote-style book fails the first hard
  invariant instead of producing a wrong EPUB.
- Verse is treated as a block quotation; its line breaks are not kept.
- Tables are images. The index is plain text without links.
- Small capitals are styled with CSS, which the Kobo stock reader may show as
  lower case.
