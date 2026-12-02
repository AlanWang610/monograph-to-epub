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

## Scanned books: second spike, 1 December 2026

Scope.md brought scanned books into scope and left one question open: can
Marker's vision model run where the pipeline needs it. Five scans were added
to the corpus. Four are from a scanning service, with a page image on every
page under an OCR text layer. The fifth has a text layer drawn over the page
images.

### What the source code says

Read from `marker-pdf` 2.2.1 and `surya-ocr` 0.24.0 before running anything.

| Question | Finding | Consequence |
| --- | --- | --- |
| Does `fast` mode keep superscripts and italics? | No. Its OCR output is escaped plain text; the only markup it adds is for mathematics. | It cannot link notes. Kept as an offline fallback only. |
| What does the vision model return? | HTML per block, with `<sup>`, `<i>`, `<b>` and `<br>`, and a label per block that includes Footnote, Page-Header, Page-Footer, Section-Header and Table-Of-Contents. | The text source for scanned pages. |
| Is there line geometry? | No. An OCR block has a box and HTML. Marker's continuation flag is never set on it, because the flag is computed from lines. | Stage 2 works from block boxes and the words on scanned pages. |
| How is the model server started? | Surya starts it: vLLM inside Docker on an NVIDIA GPU, llama.cpp otherwise. | Docker is not available in a Modal GPU container. |
| Can Marker use a server that is already running? | Yes. `SURYA_INFERENCE_URL` attaches to it, provided it serves a model named `datalab-to/surya-ocr-2.5`. | The answer to scope.md's blocking unknown: start the server in the same container and attach. |

### What running it showed

Machine: the same laptop, which has an NVIDIA GPU with 8 GB of memory that
scope.md did not count. Twenty pages of one scan, pages 40 to 59.

| Server | Start-up | 20 pages | GPU memory | Notes |
| --- | ---: | ---: | ---: | --- |
| llama.cpp, 3 parallel slots | 6 s | 68 s | 2.1 GB | A 650 MB download, no daemon |
| llama.cpp, 8 parallel slots | 6 s | 51 s | 3.0 GB | Output identical to the 3-slot run |
| vLLM 0.25.1 in Docker | 250 s | 50 s | 6.7 GB | A 28 GB image, and Docker must be running |

The two servers gave the same text: 100 of 103 blocks identical, the same 53
superscript note markers. The GPU is the limit in both. llama.cpp is the
local backend. A whole book of 236 pages took 694 seconds, 0.34 pages a
second.

| Finding | Handling |
| --- | --- |
| Surya's own launcher for llama.cpp calls `os.waitpid` with `os.WNOHANG`, which does not exist on Windows, and fails | The pipeline starts `llama-server` itself and attaches Marker by URL |
| Page numbers in Marker's ids stay those of the PDF when a page range is converted | A long scan is sent 50 pages at a time; each chunk is cached and they are merged by page number |
| Each Text block is one paragraph. Prose has no `<br>` and no line-end hyphens | One line per paragraph in stage 2. `<br>` is kept as a line break: it marks verse |
| A running head and its page number are two separate Page-Header blocks | Each is read on its own; a number alone is a page number, not a running head |
| A lone 1 in display type or in a column of page numbers comes back as I, i or l | A chapter's number is taken from its Contents entry when the words agree. A page number i after the front matter has passed page i is read as 1 |
| Page labels from the scanning service cover the arabic pages only | Roman numbers for the front matter are filled in from its OCRed folios |
| A few OCRed folios disagree with the labels, each a misread figure | Not counted as a wrong page number on a scan while they stay under 5% |
| A title set on two lines has `<br>` inside its heading | Folded to a space in headings |

### On Modal

The app in `src/m2e/modal_app.py` starts `vllm serve` in the container and
runs Marker beside it. One scanned book, 236 pages, was sent from an empty
cache.

| Measure | Value |
| --- | --- |
| GPU | One L40S, at most one container |
| Cold start to first result | About four and a half minutes: image, weights, model compile |
| A chunk of 50 pages, four chunks at once | 43 to 69 seconds each |
| Ten pages on a warm container | 13 seconds |
| The whole book, wall clock, from cold | 415 to 447 seconds |

| Finding | Handling |
| --- | --- |
| vLLM installed from PyPI brings a later `transformers`, whose image processor rejects the size arguments Surya's launcher passes. The server exits at start-up | Dependencies are resolved as of the day after that vLLM release, which is what its Docker image was built with |
| With four chunks running at once, the same three pages came back with no blocks, twice. Each reads without trouble by itself | Any page that has ink but no text is read again by itself. This runs on both backends |
| A blank page has no entry in the result here, and an empty entry from llama.cpp | Both are treated as an empty page |
| The two engines differ slightly: 177 of 233 pages are identical block for block | Expected of two builds of one model. Both link 394 of 394 notes in this book |

### `fast` mode, tried anyway

Marker's CPU OCR reads ordinary pages at about a page a second on this
machine, but raises an exception on some pages that hold no text, which fails
the whole run. The pipeline splits a failing chunk until it finds those pages
and leaves them empty. The same book then took 25 minutes and linked 105 of
the 193 notes it found, against 394 of 394. It stays a last resort.

### The five scanned books

All converted on the laptop GPU, at 0.2 to 0.35 pages a second: 10 to 24
minutes a book, once. Every book passes EPUBCheck with no errors.

| Book | Pages | Notes | Linked | What the report flags |
| --- | ---: | --- | ---: | --- |
| `vang-hmong-america` | 236 | 394, at the back | 394 | Nothing |
| `lowe-immigrant-acts` | 270 | 243, at the back | 242 | One marker the OCR did not read |
| `matsumoto-farming-the-home-place` | 288 | 437, at the foot of the page | 437 | Three footnotes the model did not label as footnotes; their markers stay plain superscripts |
| `wong-the-chinese-in-silicon` | 284 | None | | A few superscripts that are not note markers |
| `yamada-camp-notes-and-other` | 180 | None | | Page numbers start over: two books in one volume, each with its own Contents |

`matsumoto-farming-the-home-place` is the corpus's first footnote-style book.
Its footnotes are numbered by chapter, so each chapter's footnotes are
gathered into one group and linked by the same code that links notes printed
at the end of a chapter. A footnote paragraph with no number continues the
note before it, which is how a note that runs on to the next page arrives.

`yamada-camp-notes-and-other` is poetry. The vision model puts `<br>` between
the lines of a stanza and none inside prose, so 314 passages keep their lines.

## Books in parts

One sample: 27 born-digital PDFs from a publisher's platform, one per
chapter. It first arrived without its Introduction, which was flagged as a
missing part and named from the Contents page. With that part added, the
book converts with nothing flagged.

| Finding | Handling |
| --- | --- |
| No cover sheets and no download stamps on this platform | Both are handled, and tested on synthetic parts only |
| The printed page numbers jump by two between some chapters: part-title pages are not supplied | A gap of one or two pages is noted. A larger one is flagged as a possibly missing part, named from the Contents page |
| The crop box of every page reaches outside its media box. Marker measures from the crop box, PyMuPDF from the part of it on the media, so every block sat 24 points off its text | Marker's coordinates are realigned in ingest when the two page sizes differ |
| Loading the models once per part would cost five minutes for 27 parts | All parts not yet cached go through one Marker run; each result is still cached under its own PDF's hash |
| Chapter openers carry the chapter's authors under its title | The byline is split from the title when it is a line of names that stands alone in the Contents |
| Notes are printed at the end of each chapter, and marked by bare digits | Lifted out of the body and linked like back-of-book notes |
| A note is cited inside a passage that Marker labels a table, which is kept as an image | Such notes are linked from a line under the image |

Two edited volumes that arrived as single PDFs have the same chapter-end
notes. Their publisher sets figures in a font of their own, so a note line
holding mostly page numbers looked like a heading set in another face. A
line's style is now judged by its letters.

## Born-digital footnotes: 2 December 2026

One sample, `lu-the-making-of-japanese`: an open-access monograph of 332
pages with 809 footnotes on 230 of them, numbered by chapter.

| Finding | Handling |
| --- | --- |
| Marker labels footnote blocks on born-digital pages too, but missed them on 4 of the 230 pages | Type size and position decide. Footnotes are the run of small type that closes a page, found by walking up from the last line until the size changes or a space wider than the leading appears. Marker's label only settles a page whose small type carries no number |
| About 150 notes share a printed line with another: short notes are set side by side | A line is cut before each raised number that follows a wide space |
| Note numbers are raised figures that the text layer does not flag as superscript | A figure counts as raised when it is smaller than the line's type and sits above its baseline. Once four in five note starts are seen to be raised, only a raised number opens a note |
| A note's first line hangs, by a depth that changes from page to page with the widest number | The depth is not relied on. Where numbers are not raised, the side of the margin a first line sits on is the test |
| 9 notes run over to the foot of the next page | A line without a number at the head of the next page's footnotes continues the open note |
| 3 notes hold a second paragraph | A note is split where a line is indented after a line that ends a sentence |
| Tables and their source lines are set in the same small type | They sit above a wide space or inside a table image, so they stay in the chapter |
| Fonts have coded names; an italic is marked only by a `.I` suffix, a bold by `.B` | The suffix is read as the style. Before this, the book had no italics at all |
| Letters with a macron come from a second font that has no italic | Such a letter inside a word takes the style of the letters it is joined to |
| A running head ends in a year range, and the page number is a line of its own beside it | A number standing alone outranks one read off the edge of a running head. 107 false page-number conflicts went away |
| Every page carries a line with the DOI and a publisher's notice | Removed by the rule written for download stamps, its first test on a real file |

Checked by hand against page images: three notes set side by side, and two
notes that run over a page. The 809 footnotes found equal the 809 superscript
figures that `m2e probe` counts in the text layer, a count made by other code.

The two edited volumes already among the samples come from the same
publisher and had lost their italics in the same way. They now carry about
2,600 and 3,200 italic passages each, and no word of their text changed. One
heading there, an italic title followed by an asterisk, showed that two
italic runs side by side in a heading were written as `*a**b*`, which
Markdown reads as bold; they are now written as one emphasis.

A second open-access book from another publisher was converted as a check
and is not kept with the samples: `hayes-the-chinese-in-papua`, an edited
volume of 258 pages. Its footnotes are set differently: the number is in the
same type as the note and followed by a tab, nothing hangs, and several
chapters share one section, so the numbers start over inside it.

| Finding | Handling |
| --- | --- |
| All 93 footnotes were found with no change to the rules | The sequence of numbers is enough where no number is raised and no line is indented |
| One chapter prints the marker 10 twice and has one note 10 | The book fails the first hard invariant, which names the stray marker. A footnote is linked from the marker on its own page, where before it took the first of the two |
| A line inside a note can begin with the next number: "kept in / 3 volumes" | A plain number does not open a note when the line before it runs to the margin without ending a sentence. Found by a synthetic test, not in this book |
| Where each page closes on a one-line footnote, those lines share a height and stand clear of the text, as a running foot does | A line that Marker labels a footnote, or that opens with a raised figure, is never page furniture. Found by a synthetic test |
| Its bookmarks put chapters one level below two "Section" entries | Not handled: each section becomes one file, with the notes of all its chapters at the end |

## Still open

- Device checks on the Kobo stock reader: note jumps and back-links, block
  display of `aside` and `section`, CJK and Vietnamese glyphs, highlights and
  search.
- The accuracy of OCR on CJK text is untested; no scanned book held any.
- Born-digital footnotes have been seen in one publisher's layout only. No
  book with symbol-marked notes, with footnotes numbered by the page, or with
  both footnotes and endnotes has been seen.
- Character error rate on scanned pages has not been sampled by hand, and no
  note links have been checked by hand against the PDFs.
