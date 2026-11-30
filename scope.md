# Monograph PDF → EPUB Pipeline: Scoping

Nov 30, 2026 · @Alan Wang

## Summary

Build a three-stage command-line pipeline. Marker 2 on the local CPU parses each PDF once, a local Python script repairs structure and links notes, and pandoc packages an EPUB 3 for the Kobo.

- **Inputs and output.** Born-digital English monographs, one PDF per book, with small runs of CJKV text. Output is a plain EPUB 3 for the Kobo stock reader.
- **Where the work is.** The post-processing script. Marker labels footnote, header and footer blocks, but it does not link notes, merge notes across pages, parse a notes section or keep print page numbers.
- **Both note styles, one pipeline.** Endnote-style books ship first, in Phase 1, because their body text is already clean. Footnote-style books follow in Phase 2.
- **No GPU, no cloud.** Marker runs in `no_ocr` mode on the local CPU and reads the PDF text layer. Every book in scope is born-digital, so neither OCR nor the vision model is needed.
- **Known trade-off.** A plain `.epub` runs in the stock reader's Adobe engine, where note links are reported to jump to the note instead of opening a pop-up. Every note carries a back-link.
- **Effort.** 9 to 14 working days across four phases, as an estimate for one developer.
- **Decisions.** Thirteen are settled and listed near the end. Nothing is open except the supply of sample PDFs, which starts Phase 0.

## Goals and non-goals

The pipeline produces reading copies of academic monographs for a Kobo, not citable editions.

**Goals**

- One command per book turns a PDF into a reflowable EPUB 3, with no hand editing for a typical book.
- Notes work in both styles: every marker links to its note and back.
- Print page numbers appear as small markers in the text, so any passage can be located in the PDF for citation.
- Block quotations and verse stay visibly distinct from the author's prose.
- Figures are extracted and placed next to their captions. Occasional tables are kept as images.
- Failures are loud: each book gets a report listing every invariant violation.
- The pipeline suits a steady stream: batchable, re-runnable from cached intermediates, zero idle cost.

**Non-goals**

- A general PDF converter. Scope is single-column prose monographs. Multi-column journals, math-heavy textbooks and table-heavy reports are out.
- Layout fidelity. Fonts, page design and exact figure placement are not reproduced.
- Replacing the PDF as the source of record. Quotations and citations are still checked against the PDF.
- Model training or fine-tuning. Marker 2 is used as shipped.
- A GUI or hosted service. This is a command-line tool for one user.

## Inputs and outputs

Inputs are DRM-free PDFs of monographs, one file per book, born-digital and written in English. Small runs of non-Latin text such as CJKV are expected. One pipeline handles every class below; the classes differ only inside the notes module.

| Input class | How it is recognized | Treatment | Phase |
| --- | --- | --- | --- |
| Endnote-style | Few or no footnote blocks; a notes section at the back or at chapter ends | Body text is already clean. Link marker *n* in chapter *c* to note *n* in the notes section. | 1 |
| Footnote-style | Footnote blocks on most body pages | Lift notes out of the page flow, merge continuations, link, emit as notes. | 2 |
| Mixed or symbol-marked | Both signals present, or markers such as \* and † | Keep two note series separate, for example author endnotes and translator footnotes. | 3 |

**Outputs per book**

- `book.epub`: EPUB 3 that passes EPUBCheck, with linked notes, a navigation table of contents and a print page list. This is the file loaded on the Kobo.
- `book.report.md` and `book.report.json`: invariant results, note counts per chapter, pages flagged for review.
- Cached intermediates: raw Marker JSON plus images, and the normalized block stream. Post-processing reruns skip Marker.

**Out-of-scope inputs:** multi-column layouts, math-heavy books, right-to-left scripts, books split into one PDF per chapter, scanned image-only PDFs, books not in English, and PDFs with DRM.

## Architecture

&#91;embedded content: pipeline architecture · 3 stages, 2 cached hand-offs\]

Stages 2 and 3 rerun from the cached Marker output, so changes to the script never rerun Marker. Only a change of Marker version, mode or flags invalidates the cache.

## Stage 1: Marker 2 on the local CPU

Stage 1 turns one PDF into Marker's JSON block tree plus extracted images, once per book, and caches the result. It runs on the local machine, with no GPU and no cloud service.

**Mode.** Marker runs in `no_ocr` mode. That mode reads the embedded text layer and runs its layout and reading-order models in-process on the CPU, with no OCR and no model server ([Marker README](https://github.com/datalab-to/marker)).

- Every book in scope is born-digital, so the text layer is the most exact source for English prose and for CJKV runs.
- `fast` is the per-book override for a PDF whose text layer is garbled. It adds OCR on the CPU and still needs no GPU or server.
- `balanced` and `vllm` are not used. Both need Marker's vision-model server.

**Settings**

| Setting | Value | Reason |
| --- | --- | --- |
| `--mode` | `no_ocr`, set explicitly; `fast` as a per-book override | `fast` is Marker's default on a CPU, so the mode must be named |
| `--output_format` | `json` | Keeps block types, page membership and polygons, which Markdown output drops |
| `--keep_headers_footers` | On | Marker strips running heads and feet by default. The script needs them to read printed page numbers, then drops them itself |
| Image extraction | On (default) | Figures |
| `--use_llm` | Off | Sends content to an outside LLM service and can alter text |

**Setup**

1. Install `marker-pdf` with PyTorch in its own virtualenv, on Python 3.10 or later. Pin the versions of the package and its model weights.
2. Wrap the conversion in a small CLI that takes a PDF and writes JSON plus images.
3. Cache results under a key of PDF SHA-256, Marker version, mode and flags.

**Speed and cost.** There is no cloud cost. Marker's README reports 57 pages per second for `no_ocr` on its own benchmark hardware, which it does not specify. Phase 0 measures throughput on the local machine.

**What CPU-only gives up.** `no_ocr` cannot repair a bad text layer. A PDF whose fonts lack Unicode mappings yields wrong characters, and non-Latin runs are the usual casualty. The QA stage flags suspect characters, and `fast` is the fallback for that book. The accuracy of `fast` on CJKV text is untested.

**License.** Marker's code is Apache 2.0. The weights are free for personal and research use and for startups under $5M in funding or revenue; other commercial use needs a paid license.

## Stage 2: Post-processing script

The script owns everything between Marker's block tree and Pandoc Markdown, and notes are most of the work. It moves, joins, links and drops blocks. It never rewrites words.

**Division of labour**

| Task | Marker 2 | Script |
| --- | --- | --- |
| Text from the text layer | Yes | Flag runs that look garbled, such as private-use code points |
| Block types: Text, SectionHeader, Footnote, PageHeader, PageFooter, Caption, Picture, ListItem, TableOfContents | Yes | Sanity-check with position and repetition heuristics |
| Inline formatting, including superscript note markers | Yes, in each block's HTML | Convert to Pandoc inlines; cross-check superscripts against PDF span data |
| Image extraction | Yes | Pair with captions, downscale |
| Block quotations and verse | No block type for either | Detect from left indent and font size; emit as block quotes; keep verse line breaks |
| Tables | Table blocks with polygons | Crop each table from the page render and keep it as an image |
| Heading hierarchy | `section_hierarchy` per block, `table_of_contents` in metadata | Reconcile with PDF bookmarks, split chapters |
| Linking note markers to note bodies | No | Yes |
| Merging notes continued across pages | No | Yes |
| Parsing a back-of-book notes section | No | Yes |
| Print page numbers as anchors | No | Yes |
| Joining paragraphs split by a page break | Unverified | Audit in Phase 0; implement if missing |
| Removing line-end hyphenation | Unverified | Audit in Phase 0; implement across page breaks |

The Marker column is from the [Marker README](https://github.com/datalab-to/marker). "Unverified" means the README is silent.

**Modules, in run order**

1. **Ingest.** Flatten Marker's page tree into one ordered block stream. Each block keeps its type, PDF page index, polygon and inline HTML. Text is normalized to Unicode NFC.
2. **Page furniture.** Read each page's printed number from PDF page labels, falling back to PageHeader and PageFooter text. Then drop those blocks. Catch missed running heads by repetition: the same text at the same position on many pages.
3. **Book structure.** Split front matter, chapters and back matter from PDF bookmarks first, Marker's table of contents second. Tag the notes, bibliography and index sections. The index stays plain text in v1.
4. **Note profile.** Classify the book: share of body pages with Footnote blocks, presence of a notes section, marker type (number or symbol), numbering scope (per chapter, continuous, per page). A `--notes` flag overrides the result.
5. **Notes.** Run the footnote path or the endnote path below.
6. **Quotations and verse.** Mark a block as a quotation when it is indented on the left and set smaller than the body text, using PDF span data. Keep its line breaks when the lines are short and ragged, as in verse.
7. **Paragraph repair.** Join a paragraph across a page break when the first half lacks terminal punctuation and the second half starts mid-sentence. Rejoin a word hyphenated at the break only if the joined form occurs elsewhere in the book or in an English word list. Never join across a quotation boundary.
8. **Page anchors.** Insert a page-break marker at every page boundary, including inside a joined paragraph. Each marker shows the printed number as small grey text.
9. **Figures and tables.** Pair each image with its caption and downscale to at most 3.8 megapixels, the cap in Kobo's spec. No device model is assumed. Crop each table from the page render and treat it as a figure.
10. **Emit.** Write one Pandoc Markdown file per chapter, a metadata file and an image folder.
11. **Validate.** Check the invariants in the QA section and write the report.

**Footnote path**

- Split each page's Footnote blocks into individual notes at their leading markers.
- Treat a Footnote block with no leading marker, at the head of a page's note area, as the continuation of the previous page's last note.
- Match body markers to notes in reading order within the page. Allow one page of lookahead for a note that starts on the next page.
- Key symbol markers (\*, †, ‡) by page, because they restart on every page.

**Endnote path**

- Split the notes section into groups at its sub-headings, which are chapter titles or "Notes to pages x–y" running heads.
- Split each group into notes at leading numbers.
- Match groups to body chapters by title, then by order.
- Link marker *n* in chapter *c* to note *n* in group *c*.

Both paths end in the same structure: a marker link in the body and the note at the end of its chapter file, with the printed number preserved.

**Implementation notes**

- Python 3.11+, deterministic, no network. PyMuPDF or pypdf supplies bookmarks, page labels and span-level font data.
- A per-book `overrides.yaml` forces note style, chapter boundaries, a page-label offset, or the type of a specific block.
- No LLM in the default path. A later option may use one as a classifier for ambiguous blocks, never to rewrite text.

## Stage 3: Pandoc to EPUB

Pandoc packages the chapter files into EPUB 3. The script, not pandoc, decides note markup and page anchors.

```
pandoc ch*.md -f markdown -t epub3 -o book.epub \
  --metadata-file=meta.yaml --split-level=1 \
  --toc --toc-depth=2 --css=epub.css \
  --epub-cover-image=cover.jpg --resource-path=.:images
epubcheck book.epub
```

| Topic | Plan | Basis |
| --- | --- | --- |
| Chapter files | `--split-level=1`, the default. It replaced `--epub-chapter-level` in pandoc 3.0 | [pandoc manual](https://www.pandoc.org/MANUAL.html) |
| Note markers | Script-emitted links carrying `epub:type="noteref"` and the printed number or symbol | Design choice, below |
| Note bodies | One element per note with its own id, `epub:type="footnote"` and a back-link, at the end of the chapter file | Short jumps in the Adobe engine; pop-ups if the file is ever converted to KEPUB |
| Page breaks | A span with `epub:type="pagebreak"` that shows the printed number as small grey text. A flag hides it | Decision: visible by default |
| Page list | Inject a `page-list` nav after pandoc runs | The manual sections read show no page-list option; confirm in Phase 1 |
| Front and back matter | `{epub:type=...}` on headings | [pandoc manual](https://pandoc.org/demo/example33/11.2-the-epubtype-attribute.html) |
| Metadata | Title, creator, publisher, date, ISBN and language from PDF metadata, with a per-book override | `--metadata-file` |
| Cover | Render PDF page 1; pandoc recommends under 1000 px per side | [pandoc manual](https://www.pandoc.org/MANUAL.html) |
| Images | At most 3.8 megapixels each, sized in percentages | [Kobo EPUB spec](https://github.com/kobolabs/epub-spec/blob/master/README.md) |
| Stylesheet | Sets `display: block` on `aside` and `section`, and styles the grey page markers | Precaution for the Adobe engine; confirm in Phase 1 |
| Kobo file | Plain `.epub`, sideloaded. No KEPUB conversion | Kobo spec: a sideloaded `.epub` runs in the Adobe engine |

**Why the script emits note markup.** Pandoc's native `[^id]` footnotes are the least code, but pandoc then assigns the displayed numbers and the HTML. Printed note numbers and symbol markers are no longer guaranteed. Emitting the links and note elements as raw HTML inside the Markdown preserves both for roughly 50 extra lines. Native footnotes stay behind a debug flag.

**Notes in the stock reader.** A sideloaded `.epub` runs in the Adobe engine. A [report on Kobo's tracker](https://github.com/kobolabs/epub-spec/issues/69) found that note links there jump to the note and open no pop-up, while the same file as KEPUB did get pop-ups. Every note therefore carries a back-link, and notes sit at the end of the chapter file to keep the jump short. The `epub:type` markup stays, so pop-ups return if the file is ever converted to KEPUB.

**Non-Latin text.** CJKV runs pass through as Unicode and render in the stock reader's fallback fonts. Han characters are not language-tagged in v1, so regional glyph variants follow the device default. If glyphs are missing on the device, embed a subset font with `--epub-embed-font`.

**Device checks in Phase 1**

- Note links jump to the note, and the back-link returns to the marker.
- Raw HTML notes and page markers survive pandoc unchanged.
- `aside` and `section` elements display as blocks.
- CJKV characters and Vietnamese diacritics render in the stock reader's default font.
- Highlights, bookmarks and search work on the sideloaded file.

## Validation and QA

Every book ships with a report, and a book that fails a hard invariant produces no EPUB unless forced.

| Invariant | Kind | Catches |
| --- | --- | --- |
| Marker set equals note set within each numbering scope | Hard | Missed or spurious markers and notes |
| Note numbers run 1 to N with no gaps or repeats | Hard | Notes wrongly split or merged |
| Every link target exists and every note has a back-link | Hard | Broken navigation |
| EPUBCheck reports 0 errors | Hard | Invalid packaging |
| Character count of body plus notes is within 1% of the PDF text layer minus page furniture | Soft | Dropped or duplicated blocks |
| No private-use code points or replacement characters in the output | Soft | A garbled text layer, which `no_ocr` cannot repair |
| Printed page numbers increase monotonically | Soft | Misread page labels |
| No text block repeats on more than a few pages | Soft | Running heads that survived |
| Pages OCRed under the `fast` override | Info | Text that needs proofreading |

The 1% tolerance is a starting value to tune on the corpus.

**Regression corpus**

- Starts with the first PDFs supplied, at least one per note style and one with CJKV text. Target: six books by the end of Phase 2 and ten by the end of Phase 3.
- Golden outputs are the normalized block stream and the note link table, not EPUB bytes.
- Tests run from cached Marker JSON, without rerunning Marker.

**Measured per book**

- Note linking: precision and recall on a hand-checked sample of 50 notes.
- Paragraph joins: errors per 100 page breaks on a sampled set of pages.
- Quotations: precision and recall on a hand-checked sample of 30 block quotations.

**Manual review.** The report lists failing pages by printed and PDF page number. Fixes go into the book's `overrides.yaml`, never into generated files, so a rerun reproduces them.

## Phasing and effort

Four phases, 9 to 14 working days in total. Endnote-style books work end to end at the close of Phase 1.

| Phase | Scope | Exit criterion | Effort |
| --- | --- | --- | --- |
| 0. Spike | Install Marker 2 locally. Run the sample books supplied so far in `no_ocr` mode and record throughput. Check CJKV runs against the PDF pages by eye. Audit what Marker already does for page joins, hyphenation, footnote blocks and superscripts. | JSON and images cached for every sample book. CJKV runs confirmed correct. Audit table filled in. | 1 day |
| 1. Endnote-style, end to end | Ingest, page furniture, book structure, note profile, endnote path, page markers, figures and tables as images, emit, pandoc, EPUBCheck, device checks on the stock reader. | Three endnote-style books pass every hard invariant. Note links and back-links work in the stock reader. | 2–3 days |
| 2. Footnote-style | Footnote path, quotations and verse, paragraph repair, superscript cross-check. | Three footnote-style books pass every hard invariant. At least 98% of sampled notes link correctly. | 4–6 days |
| 3. Hardening | Mixed and symbol-marked notes, index page links, overrides file, batch CLI. | Ten-book corpus green. A multi-book batch runs unattended. | 2–4 days |

Effort figures are estimates for one developer, not commitments. Phase 2 carries the most uncertainty, because footnote layouts differ by publisher. Exit criteria that count books assume enough sample PDFs have arrived by then.

## Decisions

Thirteen scope questions were settled on 30 November 2026.

| Question | Decision |
| --- | --- |
| Input packaging | One PDF per book. No chapter-assembly step. |
| Input type | Born-digital only. Scanned, image-only PDFs are out of scope. |
| Language | Books are in English. Small runs of non-Latin text, such as CJKV, must survive intact. |
| Compute | CPU only, on the local machine. Marker runs in `no_ocr` mode. No GPU, no Modal, no vision model. |
| Reading app | Kobo stock reader. |
| Output file | Plain `.epub`. No KEPUB conversion. |
| Kobo model | None assumed. Images use a device-independent cap. |
| Block quotations and verse | In scope, in Phase 2. |
| Tables | Kept as images cropped from the page. No HTML tables in v1. |
| Index | Plain text in v1. Page links in Phase 3. |
| Print page numbers | Visible small grey markers by default, with a flag to hide them. |
| Entry point | A local CLI over a folder of PDFs. |
| Monthly volume | Not needed. It does not change scope. |

## Risks and open questions

No remaining risk can change the architecture. All are quality risks with known mitigations.

| Risk | Mitigation |
| --- | --- |
| A text layer is garbled, and `no_ocr` cannot repair it | A soft invariant flags private-use and replacement characters. Per-book override to `fast`, which adds OCR on the CPU. |
| Footnote blocks classified as body text, or the reverse | Second signal from position and font size. The marker-equals-note invariant catches the rest. Per-book overrides. |
| Superscript markers lost or attached to the wrong word | Cross-check against PDF span data. |
| Block quotations missed, or body text marked as quotation | Conservative thresholds on indent and font size. Sampled precision and recall in the report. |
| Notes sections keyed by page ranges instead of chapter titles | Endnote path supports both from the start. |
| Note links jump instead of opening pop-ups in a plain `.epub` | Accepted. Every note has a back-link and sits at the end of its chapter file. Converting to KEPUB later restores pop-ups. |
| The Adobe engine renders HTML5 elements or CSS differently from pandoc's defaults | Explicit block display in the stylesheet. Device check in Phase 1. |
| CJKV glyphs missing or regionally wrong in the stock reader | Device check in Phase 1. Embed a subset font if glyphs are missing. Language tagging of Han text is out of scope for v1. |
| Local CPU throughput is lower than expected | Phase 0 measures it. Marker runs once per book and its output is cached. |
| Few sample PDFs at the start | Phase 0 runs on what arrives. The Phase 2 estimate stays soft until six books are in hand. |
| Marker 2 is new and changing; 2.0 shipped in July 2026 | Pin versions. Cache raw output. Rerun the corpus before any upgrade. |

**Open questions**

- [ ] Sample PDFs: a few are to be supplied. Phase 0 starts when at least one per note style arrives, ideally one of them with CJKV text.

## Sources

Pages read on 30 November 2026.

- [Marker README](https://github.com/datalab-to/marker): modes, flags, JSON schema, throughput, license
- [pandoc manual](https://www.pandoc.org/MANUAL.html): EPUB options; only the first third of the page was read
- [Kobo EPUB spec](https://github.com/kobolabs/epub-spec/blob/master/README.md): rendering engines, page-list support, size limits
- [Kobo EPUB spec, issue 69](https://github.com/kobolabs/epub-spec/issues/69): note pop-ups in EPUB versus KEPUB
