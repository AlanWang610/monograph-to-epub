# monograph-to-epub

Turns monograph PDFs into reflowable EPUB 3 reading copies for a Kobo: linked
notes, a navigation table of contents, and print page numbers so that any
passage can be found again in the PDF.

A book can be born-digital or scanned, and can arrive as one PDF or as a
folder of PDF parts.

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

Born-digital books need nothing more. Scanned books are read by Marker's
vision model, which needs a GPU, either this machine's or Modal's.

### Scanned books on this machine

1. Download a CUDA build of [llama.cpp](https://github.com/ggml-org/llama.cpp/releases)
   for your platform, with its matching `cudart` archive on Windows.
2. Unpack both into `tools/llama.cpp/<build>/`, so that `llama-server` sits
   there. `tools/` is gitignored. Or set `M2E_LLAMA_SERVER` to the binary.

The model weights (about 1.3 GB) download on first use. `convert` and `batch`
start the model server when a scanned book needs it and stop it afterwards.
An 8 GB card is enough; the server takes about 3 GB.

### Scanned books on Modal

```
uv sync --extra modal
uv run modal deploy src/m2e/modal_app.py     # once, and again after a Marker upgrade
uv run m2e convert pdfs/scan.pdf --ocr modal
```

This uses the Modal account configured on the machine. Each scanned PDF is
uploaded in chunks of 50 pages. The app holds nothing between calls except
the model weights.

## Usage

```
uv run m2e probe   pdfs/book.pdf      # profile a PDF without converting it
uv run m2e probe   pdfs/book-folder   # how a folder of parts would be joined
uv run m2e convert pdfs/book.pdf      # one book
uv run m2e convert pdfs/book-folder   # one book that arrived in parts
uv run m2e batch   pdfs/              # every PDF, and every subfolder of PDFs
```

Each book gets a folder under `work/out/<slug>/`:

| File | Contents |
| --- | --- |
| `Author - Title.epub` | The EPUB to load on the Kobo |
| `book.report.md` | Invariant results, notes per chapter, statistics |
| `book.report.json` | The same, plus section list and hyphenation samples |

The EPUB is named after its book, as in `Ada Lovelace - The Harbor
Ledgers.epub`: the author, a dash, and the main title without its subtitle.
Two authors are both named; of three or more, the first is followed by
"et al.". The author comes from the override file, then the PDF's metadata,
then the cataloguing data on the copyright page, then the file name. The
title comes from the same places, the copyright page apart. Names in
catalogue order ("Lovelace, Ada, 1815-1852") are put in reading order, and a
title in catalogue style is given its capitals.

A book that fails a hard invariant produces a report and no EPUB. `--force`
writes the EPUB anyway. `--hide-page-numbers` keeps the page anchors but does
not show the numbers.

| Option | Meaning |
| --- | --- |
| `--source digital\|scanned` | Force the source kind. The default is to detect it |
| `--ocr local\|modal\|fast` | Where scanned pages are read. `local` is the default. `fast` is CPU OCR, which marks no superscripts and so cannot link notes |
| `--notes endnote\|footnote\|none` | Force the note style. With `footnote` a book is searched for footnotes even if only a page or two carry them |

`uv run m2e ocr-server start` keeps the local model server running between
commands; `stop` ends it.

## How it works

0. **Book input.** A folder of parts is put in order by printed page number.
   Cover sheets that the platform added and pages repeated between parts are
   dropped, and the rest is joined into one PDF. A jump in the printed page
   numbers is reported as a possibly missing part.
1. **Marker 2** parses each PDF once into a block tree. The result is cached
   by PDF hash, Marker version, mode and flags, so later runs skip it.
   - A born-digital PDF runs in `no_ocr` mode on the CPU.
   - A scanned PDF runs in `vllm` mode, where a vision model reads every
     page. It is sent 50 pages at a time, each chunk cached on its own.
2. **Post-processing** builds the book:
   - *ingest*: Marker gives block boundaries, types and order. On a
     born-digital page the words, styles and images come from the PDF text
     layer. On a scanned page the words come from the HTML Marker returns.
   - *textfix*: logged repairs for glyphs the text layer misreports.
   - *furniture*: running heads and feet and download stamps are removed, and
     the printed page number of every page is recovered.
   - *structure*: sections from bookmarks, from the parts, or from the printed
     Contents page.
   - *paragraphs*: lines are joined with the book's own hyphen encoding,
     paragraphs split by a page break are rejoined, and a page marker is
     placed at every page boundary.
   - *notes*: the notes are parsed first, whether they sit at the back of the
     book, at the end of each chapter, or at the foot of each page. Each
     chapter is then searched in order for markers 1 to N.
   - *figures*: images, tables and charts are rendered from the page.
3. **pandoc** packages the EPUB. Headings are Markdown; all other content is
   raw HTML, so pandoc cannot change a word. A page list is added afterwards
   and **EPUBCheck** validates the file.

Footnotes are lifted out of the page and placed at the end of their chapter,
like every other note. On a born-digital page they are the small type that
closes the page: set smaller than the body, after a space, each opening with
the next number.

- Short notes that the publisher set side by side on one line are cut apart
  at their raised numbers.
- A note that runs over to the foot of the next page is joined to its start,
  and a note of several paragraphs keeps them.
- Small type that is not a note, such as a quotation or a table's source
  line, stays in the chapter.
- Where two figures in the text could be the marker of one note, the one on
  the note's own page is linked and the other is reported.

A scanned page has no font data and no line positions. Headings, captions,
footnotes and running heads come from Marker's labels there, block quotations
from how far a block is inset, and verse from the line breaks the vision model
reports. A page that has ink but came back without text is read once more by
itself.

## Invariants

| Invariant | Born-digital | Scanned |
| --- | --- | --- |
| The markers in each chapter are exactly its notes | Hard | Soft |
| Note numbers run 1 to N with no gaps or repeats | Hard | Soft |
| Every link target exists and every note links back | Hard | Hard, for the links that exist |
| EPUBCheck reports 0 errors | Hard | Hard |
| Text written is within 1% of the text read from the PDF | Soft | Soft |
| No private-use or replacement characters | Soft | Soft |
| Printed page numbers increase monotonically | Soft | Soft |
| No short text block repeats across many pages | Soft | Soft |
| Printed page numbers run across parts without a gap or overlap | Soft, books in parts | Soft, books in parts |

OCR loses some note markers, so on a scanned book the note checks are
reported and do not block the build. A note whose marker was not found stays
in its chapter's notes without a link back. The EPUB's title page says the
text is OCR and has not been proofread.

## Per-book overrides

Fixes for one book go in `books/<slug>.yaml`, never in generated files, so a
rerun reproduces them. The file is matched to its PDF by hash, or to a folder
of parts by the folder's name. [books/example.yaml](books/example.yaml)
documents every key: metadata, source kind, note style, the order of parts,
section boundaries, a page-number offset, and the type of a single block.

## Tests

```
uv run pytest              # synthetic PDFs built at test time; no Marker, no GPU
uv run pytest -m corpus    # real books, if a local pdfs/ folder exists
```

## What is not in this repository

Source PDFs, Marker output, extracted text, built EPUBs and per-book override
files are never committed: `pdfs/`, `work/`, `tools/` and `books/*` are
gitignored. Tests run on synthetic PDFs whose text was written for them.

## Status

| Phase | State |
| --- | --- |
| 0. Spike | Done twice: for born-digital books, and for scans. See the audit. |
| 1. Endnote-style books, end to end | Done for born-digital books, scanned books and books in parts. Checks on the Kobo itself are still to do. |
| 2. Footnote-style books | Done for born-digital books, where footnotes are found by type size and position, and for scanned books, where the vision model labels them. One sample of each has been seen. Block quotations, paragraph repair and verse on scanned pages are in. |
| 3. Hardening | Batch command and override file are in. A note marked by a symbol is kept without a link. Index links are not built. |

The thirteen sample books on 2 December 2026, none of them in this repository:

| Kind | Books | Result |
| --- | ---: | --- |
| Born-digital, one PDF, notes at the back | 4 | Every hard invariant passes; all 2,190 notes linked |
| Born-digital, one PDF, notes at chapter ends | 2 | Every hard invariant passes; all 1,813 numbered notes linked |
| Born-digital, 27 parts, notes at chapter ends | 1 | Every hard invariant passes; all 990 numbered notes linked |
| Born-digital, one PDF, footnotes | 1 | Every hard invariant passes; all 809 footnotes linked |
| Scanned, notes at the back | 2 | 394 of 394 and 242 of 243 notes linked |
| Scanned, footnotes | 1 | 437 of 437 footnotes linked |
| Scanned, no notes | 2 | One is poetry: 314 passages keep their line breaks |

Known limits today:

- Born-digital footnotes have been tried on two publishers' layouts. Another
  layout may defeat the search, and the book then fails a hard invariant
  instead of producing a wrong EPUB.
- A footnote marked by a symbol is lifted out and kept without a link.
  Numbering that starts over on every page is covered by a synthetic test
  only. A book with both footnotes and endnotes is not handled.
- Verse keeps its line breaks on scanned pages only. In a born-digital book it
  is treated as a block quotation.
- A scanned page has no font data, so headings and captions are whatever the
  vision model labelled them, and OCR errors are not corrected.
- Tables are images. The index is plain text without links.
- Small capitals are styled with CSS, which the Kobo stock reader may show as
  lower case.
- `--ocr fast` is a last resort: Marker's CPU OCR crashes on some empty pages,
  which the pipeline works around page by page, slowly, and it links few
  notes.
