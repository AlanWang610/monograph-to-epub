# Phase 0 audit: what Marker does, and what the script must do

30 November 2026. Four born-digital, endnote-style monographs were run through
Marker and compared with the PDF text layer read directly. This file records
the findings that shaped the pipeline. It quotes no book text; books are named
by slug.

## Setup

| Item | Value |
| --- | --- |
| Machine | Windows 11, Intel Core Ultra 9 285H, 64 GB RAM, CPU only |
| Marker | `marker-pdf` 2.2.1, run through `uvx --python 3.12` |
| Flags | `--mode no_ocr --output_format json --keep_headers_footers` |
| Text layer | PyMuPDF 2.2 (MuPDF 1.28) |
| Packaging | pandoc 3.9 (`pypandoc-binary`), EPUBCheck 5.4.0 (PyPI `epubcheck`, Java 21) |

Marker installs and runs on Windows with no GPU. The first run downloads about
30 model files (roughly a minute and a half).

## Throughput

| Book | Pages | Marker, seconds | Pages per second |
| --- | ---: | ---: | ---: |
| `kim-adopted-territory` | 335 | 23 | 14.3 |
| `kim-among-women` | 349 | 27 | 12.7 |
| `hsu-good-immigrants` | 353 | 22 | 15.7 |
| `song-children-of-1965` | 290 | 19 | 14.9 |

Times include process start and model load. Stages 2 and 3 together take 7 to
40 seconds per book; the long end is a book with 41 large images.

## What Marker does in `no_ocr` mode

| Question from scope.md | Finding | Consequence |
| --- | --- | --- |
| Block types and polygons | Yes. Polygons are in PDF points with the same origin as PyMuPDF. | Used as the layout layer. |
| Lines and spans in the JSON | No. Blocks carry HTML only. | No line positions, so no indent, verse or hyphen logic from Marker alone. |
| Paragraphs joined across pages | No. The first half is flagged `class="has-continuation"`. | The script joins; the flag is one of its signals. |
| Line-end hyphenation removed | Yes, by its own rules. One sampled paragraph lost an em dash at a line end. | Not trusted. The script joins lines from the text layer. |
| Quotation marks | Curly quotes become straight. Twelve sampled pages held no curly quote. | Text is not taken from Marker. |
| Superscript note markers | No `<sup>` in the sampled output. Markers appear as inline digits, or inside `<a href>` where the PDF has link annotations, once absorbing the full stop before them. | Markers come from the text layer. |
| Italics | `<i>` kept, sometimes split inside a word. | Styles come from the text layer. |
| Running heads and feet | Labelled, about 300 per book. Some mislabels: a chapter number on an opener, a caption under a full-page figure. Text is garbled where the PDF double-strikes. | Geometry decides; Marker's label is a vote. |
| Headings | Labelled, with inconsistent levels. `table_of_contents` metadata lists running heads as entries. | Not used for book structure. |
| Notes section | Text or ListItem blocks, never Footnote. Neighbouring notes are sometimes merged; nested blocks interleave their lines. | The script parses notes line by line. |
| Footnote blocks | Four or five per book, all false positives in these endnote-style books. | Cannot classify note style from Footnote blocks alone. |
| Pictures | One Figure block across four books that hold about 85 images. | Figures come from the PDF's image placements. |
| Tables | Four to nine Table blocks per book. | Used to find table regions, which are rendered as images. |
| Reading order | Right for most pages, with local swaps on dense pages. | Single-column pages are ordered top to bottom. |
| CJK text | The eight CJK characters in the corpus are correct in both readings. | Passed. The corpus is too thin to say more. |

**Decision.** Marker supplies block boundaries, block types, reading order and
the continuation flag. Text, inline styles, links and images come from the PDF
through PyMuPDF. This is still the scope's Stage 1; the division of labour
inside Stage 2 moved.

## Text-layer findings

None of these were anticipated in scope.md.

| Finding | Book | Handling |
| --- | --- | --- |
| Superior figures decode as math symbols (the digits 1 to 9 and 0 as ten fixed symbols) | `kim-adopted-territory` | `textfix` maps them back, only in font instances where plain digits never occur |
| Note markers are plain inline digits: no superscript flag, no size change | `song-children-of-1965` | Markers are found by sequence against the parsed note list |
| Figure alt text tagged over a whole text block hides the printed text from normal extraction; one page yields 2 characters instead of 3,074 | `kim-among-women` (15 pages) | Each page is read twice; the printed glyphs are the ground truth |
| Soft hyphen marks a line-break hyphen | `kim-among-women` | Hyphen encoding detected per book |
| Soft hyphen follows every real hyphen; line-break hyphens are plain | `hsu-good-immigrants`, `song-children-of-1965` | Same |
| No soft hyphens at all | `kim-adopted-territory` | Line-end hyphens judged from the book's own vocabulary |
| Opening and closing double quotes stored as two single quotes | `kim-adopted-territory` | `textfix` |
| A spacing accent beside its letter, before it in one book and after it in another | two books | `textfix` composes the letter |
| No bookmarks, no page labels, no metadata | two books | Structure from the printed Contents page; page numbers from folios |
| Blank pages dropped from the PDF, so folios skip | two books | Unnumbered pages count back from the next folio |
| Note numbers are right-aligned, so a note's first line starts at varying positions | all | A note start is recognised by which side of the continuation margin it sits on |

## Pandoc checks

| Check | Result |
| --- | --- |
| Raw HTML notes and page markers survive unchanged | Yes: note link and note counts in the built EPUB equal the counts written |
| `<img>` inside raw HTML is embedded | Yes |
| A page-list navigation option exists | No. It is injected into the navigation document after pandoc |
| A note marker inside a Markdown heading | Breaks the navigation: pandoc copies heading content into it. Such a heading is written as raw HTML |
| EPUBCheck | 0 errors and 0 warnings on all four books |

## Still open

- Device checks on the Kobo stock reader: note jumps and back-links, block
  display of `aside` and `section`, CJK and Vietnamese glyphs, highlights and
  search.
- The accuracy of `fast` mode on CJK text is untested; no book needed it.
- No footnote-style, verse or symbol-marked sample has been seen.
