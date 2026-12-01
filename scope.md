# Monograph PDF → EPUB Pipeline: Scoping

Nov 30, 2026 · @Alan Wang

## Summary

Build a three-stage command-line pipeline on a Windows machine. Marker 2 parses each PDF once, on the local CPU for born-digital books and on a Modal GPU for scanned ones. A local Python script repairs structure and links notes, and pandoc packages an EPUB 3 for the Kobo.

- **Inputs and output.** English monographs, each a single PDF or a folder of PDF parts, about one third of them scanned, with small runs of CJKV text. Output is one plain EPUB 3 per book for the Kobo stock reader.
- **Where the work is.** The post-processing script. Marker labels footnote, header and footer blocks, but it does not link notes, merge notes across pages, parse a notes section or keep print page numbers.
- **Both note styles, both sources, every phase.** Endnote-style books ship in Phase 1 and footnote-style books in Phase 2. Scanned books are built alongside born-digital ones in each phase, not afterwards.
- **Books in parts.** A folder of PDFs is ordered, stripped of platform cover sheets and download stamps, and joined into one book before notes are linked.
- **Where Marker runs.** Born-digital books use `no_ocr` on the Windows CPU. Scanned books use Marker's vision model on a Modal GPU, unless Marker's CPU OCR passes the Phase 0 test on footnote text and note markers.
- **One blocking unknown.** Marker normally launches its vision model through Docker, which a Modal GPU container cannot be assumed to allow. Phase 0 gives this one day and has three options to try.
- **Scanned books, lower bar.** Page geometry stands in for font data. OCR errors are not proofread, and note markers that cannot be linked are reported instead of blocking the build.
- **Known trade-off.** A plain `.epub` runs in the stock reader's Adobe engine, where note links are reported to jump to the note instead of opening a pop-up. Every note carries a back-link.
- **Effort.** 14 to 23 working days across four phases, as an estimate for one developer.
- **Decisions.** Fifteen are settled and listed near the end. Two items are open: whether born-digital books should also run on Modal, and the sample PDFs that start Phase 0.

## Goals and non-goals

The pipeline produces reading copies of academic monographs for a Kobo, not citable editions.

**Goals**

- One command per book turns a PDF, or a folder of PDF parts, into a reflowable EPUB 3, with no hand editing for a typical book.
- Notes work in both styles: every marker links to its note and back.
- Print page numbers appear as small markers in the text, so any passage can be located in the PDF for citation.
- Block quotations and verse stay visibly distinct from the author's prose.
- Figures are extracted and placed next to their captions. Occasional tables are kept as images.
- Scanned books convert through the same command, at a lower quality bar that the report states plainly.
- Failures are loud: each book gets a report listing every invariant violation.
- The pipeline suits a steady stream: batchable, re-runnable from cached intermediates, zero idle cost.

**Non-goals**

- A general PDF converter. Scope is single-column prose monographs. Multi-column journals, math-heavy textbooks and table-heavy reports are out.
- Layout fidelity. Fonts, page design and exact figure placement are not reproduced.
- Replacing the PDF as the source of record. Quotations and citations are still checked against the PDF.
- Proofreading OCR text. A scanned book carries whatever errors the OCR makes.
- Model training or fine-tuning. Marker 2 is used as shipped.
- A GUI or hosted service. This is a command-line tool for one user.

## Inputs and outputs

Inputs are DRM-free PDFs of monographs written in English, either born-digital or scanned. A book arrives as one PDF or as a folder of PDF parts. Small runs of non-Latin text such as CJKV are expected. One pipeline handles every class below; the classes differ only in Stage 1, in assembly and inside the notes module.

**By packaging.** Inside the input folder, each PDF is a book and each subfolder is one book in parts.

| Packaging | How it is recognized | Treatment |
| --- | --- | --- |
| One PDF | A `.pdf` file in the input folder | Converted as is |
| Parts | A subfolder of PDFs in the input folder | Parts are ordered, cleaned and joined into one block stream, then converted as one book |

**By source.** Detection is automatic, because a scan with an embedded OCR layer looks born-digital when its text is selected.

| Source | Share | How it is recognized | Stage 1 treatment |
| --- | --- | --- | --- |
| Born-digital | About two thirds | Text drawn as real glyphs on most pages | `no_ocr` on the local CPU: read the text layer |
| Scanned | About one third | A full-page image on most pages, with invisible OCR text or none | OCR by Marker: the vision model on a Modal GPU, or `fast` locally if it passes the Phase 0 test |

**By note style.** Every book, scanned or not, also falls into one of these classes.

| Input class | How it is recognized | Treatment | Phase |
| --- | --- | --- | --- |
| Endnote-style | Few or no footnote blocks; a notes section at the back or at chapter ends | Body text is already clean. Link marker *n* in chapter *c* to note *n* in the notes section. | 1 |
| Footnote-style | Footnote blocks on most body pages | Lift notes out of the page flow, merge continuations, link, emit as notes. | 2 |
| Mixed or symbol-marked | Both signals present, or markers such as \* and † | Keep two note series separate, for example author endnotes and translator footnotes. | 3 |

**Outputs per book**

- `book.epub`: EPUB 3 that passes EPUBCheck, with linked notes, a navigation table of contents and a print page list. This is the file loaded on the Kobo.
- `book.report.md` and `book.report.json`: invariant results, note counts per chapter, pages flagged for review.
- Cached intermediates: raw Marker JSON plus images, and the normalized block stream. Post-processing reruns skip Marker.

**Out-of-scope inputs:** multi-column layouts, math-heavy books, right-to-left scripts, skewed scans, scans with two book pages per PDF page, books not in English, and PDFs with DRM.

## Architecture

&#91;embedded content: pipeline architecture · 3 stages, 2 cached hand-offs\]

Stages 2 and 3 rerun from the cached Marker output, so changes to the script never rerun Marker. Only a change of Marker version, mode or flags invalidates the cache.

## Stage 1: Marker 2 on the local CPU and a Modal GPU

Stage 1 turns one PDF into Marker's JSON block tree plus extracted images, once per book, and caches the result. Born-digital books run on the local Windows CPU. Scanned books, about a third of the stream, are OCRed, by default on a Modal GPU.

**Routing.** The script classifies each book before Marker runs. A page counts as scanned when one image covers nearly the whole page and its text is invisible or absent. A book is scanned when most body pages are. A `--source` flag overrides the result. For a book in parts, each part is classified, converted and cached on its own.

**Born-digital books: `no_ocr` on the local CPU.** This mode reads the embedded text layer and runs layout and reading-order models in-process, with no OCR and no model server ([Marker README](https://github.com/datalab-to/marker)). The text layer is the most exact source for English prose and for CJKV runs.

**Scanned books: two engines.** Phase 0 runs the scanned samples through both. `fast` wins only if it keeps footnote text, superscript note markers, italics and CJKV runs intact. Otherwise scanned books go to the vision model.

| Engine | Runs on | What is known |
| --- | --- | --- |
| Marker `fast` mode: in-process OCR, no server | Local CPU | Nothing extra to deploy. Scores 43.2 on olmOCR-bench old scans and 68.3 on long tiny text |
| Surya 2.5 vision model, `vllm` mode | Modal GPU | Scores 44.3 on old scans and 94.8 on long tiny text. Reported at 6 pages per second on one H100 |
| The scan's embedded OCR layer, read with `no_ocr` | Local CPU | Baseline for comparison only. Quality depends on whoever scanned the book |

Scores are Datalab's own runs, from the Marker README. Speeds are from the [Surya README](https://github.com/datalab-to/surya). The two OCR engines score alike on old scans and differ most on small text, which is where footnotes live. Running the vision model locally is ruled out: Surya's own figure is 0.19 pages per second on an M4 Max with GPU acceleration, and a Windows CPU would be slower.

**Modal deployment.** Start from Marker's own [Modal example](https://github.com/datalab-to/marker/blob/master/examples/marker_modal_deployment.py). It installs `marker-pdf[full]>=2.1.0`, requests an L40S, caches weights in a Modal Volume and sets `scaledown_window=300`. Four changes:

1. Replace its public FastAPI endpoint with a plain Modal function that the local CLI calls. Input is PDF bytes; output is JSON plus images.
2. Pin the same Marker version and model weights as the local install, so both copies produce the same layout.
3. Add retries and make the function idempotent per book. Modal GPU capacity is preemptible unless you pay 3x ([Modal pricing](https://modal.com/pricing)).
4. Send scanned books in batches, so one cold start serves several.

**Blocking unknown: the inference server.** Phase 0 gives it one day.

- Marker runs its vision model in a separate Surya inference server. On NVIDIA GPUs it spawns that server as vLLM inside Docker.
- Modal documents Docker only for VM-runtime Sandboxes, and GPU Sandboxes require the gVisor runtime ([Modal docs](https://modal.com/docs/guide/docker-in-sandboxes)). Docker plus GPU cannot be assumed.
- The official Modal example configures no server at all. What it does with pages routed to the vision model is unverified.

Options, in order of preference:

1. Run `vllm serve` as a subprocess in the same container, following Modal's [vLLM example](https://modal.com/docs/examples/vllm_inference), and set `SURYA_INFERENCE_URL=http://localhost:8000/v1`. Surya's README advises separate environments for `surya-ocr` and `vllm` because of an OpenCV conflict, so the image needs two virtualenvs.
2. Serve Surya 2.5 from a second Modal app and run Marker in a CPU-only function that calls it.
3. Set `SURYA_INFERENCE_BACKEND=llamacpp` and ship a CUDA build of `llama-server` in the image.

If none works within the day, scanned books use `fast` on the local CPU, at lower quality on footnotes. Neither README gives the Surya 2.5 Hugging Face repo ID or the exact `vllm serve` arguments. Both must be read from Surya's server-manager source.

**Settings**

| Setting | Value | Reason |
| --- | --- | --- |
| `--mode` | `no_ocr` for born-digital; `vllm` or `fast` for scanned | Named explicitly on every run |
| `--strip_existing_ocr` | On for scanned books | Stops Marker from trusting the scan's embedded OCR layer. Its interaction with each mode is undocumented, so Phase 0 confirms it |
| `--output_format` | `json` | Keeps block types, page membership and polygons, which Markdown output drops |
| `--keep_headers_footers` | On | Marker strips running heads and feet by default. The script needs them to read printed page numbers, then drops them itself |
| Image extraction | On (default) | Figures |
| `--use_llm` | Off | Sends content to an outside LLM service and can alter text |

**Local setup**

1. Install `marker-pdf` with PyTorch in its own virtualenv on Python 3.12. An [install failure](https://github.com/datalab-to/marker/issues/942) is reported on Windows with Python 3.14. WSL2 is the fallback if the native install misbehaves.
2. Wrap the conversion in a small CLI that classifies the book, runs Marker locally or calls Modal, and writes JSON plus images.
3. Cache results under a key of PDF SHA-256, Marker version, mode and flags.

**Speed and cost.** Cost is cents per scanned book and is not a design constraint.

| GPU on Modal | $ per second | $ per hour |
| --- | --- | --- |
| L4 | 0.000222 | 0.80 |
| A10 | 0.000306 | 1.10 |
| L40S | 0.000542 | 1.95 |
| H100 | 0.001097 | 3.95 |

- Start on the L40S that the example uses. Try the L4 afterwards; the model has 689M parameters.
- Upper bound: a pessimistic 10 GPU-minutes per scanned book on an L40S costs 600 s × $0.000542 = $0.33. Modal's Starter plan includes $30 of compute a month, about 90 such books.
- Locally, Marker's README reports 57 pages per second for `no_ocr` and 23.6 for `fast` on its own benchmark hardware, which it does not specify. Phase 0 measures both on the Windows machine.

**Limits**

- `no_ocr` cannot repair a bad text layer in a born-digital PDF. The QA stage flags suspect characters, and the book is rerun as scanned.
- OCR text contains errors, and nothing downstream proofreads it.
- Marker's README describes no deskewing and no splitting of page spreads. Skewed scans and scans with two book pages per PDF page are out of scope for v1.

**License.** Marker's code is Apache 2.0. The weights are free for personal and research use and for startups under $5M in funding or revenue; other commercial use needs a paid license.

## Stage 2: Post-processing script

The script owns everything between Marker's block tree and Pandoc Markdown, and notes are most of the work. It moves, joins, links and drops blocks. It never rewrites words.

**Division of labour**

| Task | Marker 2 | Script |
| --- | --- | --- |
| Text from the text layer, or from OCR on scanned books | Yes | Record which pages were OCRed. Flag runs that look garbled, such as private-use code points |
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
2. **Assemble parts.** For a book in parts, order the parts, drop what the platform added, and join the block streams into one. Details are under Books in parts, below.
3. **Page furniture.** Read each page's printed number from PDF page labels, falling back to PageHeader and PageFooter text. Then drop those blocks. Catch missed running heads by repetition: the same text at the same position on many pages.
4. **Book structure.** Split front matter, chapters and back matter from PDF bookmarks first, Marker's table of contents second. In a book in parts, every part boundary is also a chapter boundary. Tag the notes, bibliography and index sections. The index stays plain text in v1.
5. **Note profile.** Classify the book: share of body pages with Footnote blocks, presence of a notes section, marker type (number or symbol), numbering scope (per chapter, continuous, per page). A `--notes` flag overrides the result.
6. **Notes.** Run the footnote path or the endnote path below.
7. **Quotations and verse.** Mark a block as a quotation when it is indented on the left and set smaller than the body text, using PDF span data. Keep its line breaks when the lines are short and ragged, as in verse.
8. **Paragraph repair.** Join a paragraph across a page break when the first half lacks terminal punctuation and the second half starts mid-sentence. Rejoin a word hyphenated at the break only if the joined form occurs elsewhere in the book or in an English word list. Never join across a quotation boundary or a part boundary.
9. **Page anchors.** Insert a page-break marker at every page boundary, including inside a joined paragraph. Each marker shows the printed number as small grey text.
10. **Figures and tables.** Pair each image with its caption and downscale to at most 3.8 megapixels, the cap in Kobo's spec. No device model is assumed. Crop each table from the page render and treat it as a figure.
11. **Emit.** Write one Pandoc Markdown file per chapter, a metadata file and an image folder.
12. **Validate.** Check the invariants in the QA section and write the report.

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

**Scanned books.** The same modules run, with these differences:

- Font data does not exist. Footnote, quotation and superscript detection use page geometry from Marker's polygons, such as line height, indent and vertical position, plus the superscript tags in Marker's own output.
- Printed page numbers come from OCRed running heads and feet, because scans rarely carry page labels. Missing numbers are filled in from neighbouring pages and flagged.
- Chapter structure comes from Marker's section headers and the printed table of contents when the PDF has no bookmarks.
- Note invariants do not block the build. A marker that cannot be linked stays as a plain superscript and is listed in the report.
- The EPUB's title page states that the text is OCR.

**Books in parts.** A subfolder of PDFs is treated as one book:

- **Order.** Parts are ordered by their printed page numbers, with roman-numbered front matter first. File names break ties. An `order` list in `overrides.yaml` wins over both.
- **Platform additions.** A cover sheet at the start of a part and a download stamp on every page are dropped. Cover sheets are found by their near-identical text across parts. Stamps are caught by the repetition rule.
- **Overlap.** A page that appears in two parts, matched by printed number and text, is kept once.
- **Gaps.** A jump in printed page numbers between parts is reported as a possibly missing part.
- **Mixed sources.** Each part is classified as born-digital or scanned on its own.
- **Notes.** A notes section that arrives as its own part is linked like any other, because linking runs on the joined stream.
- **Metadata.** Title, author and ISBN come from `meta.yaml` or the front-matter part, not from each part's PDF metadata.

**Implementation notes**

- Python 3.11+, deterministic, no network. PyMuPDF or pypdf supplies bookmarks, page labels and span-level font data.
- A per-book `overrides.yaml` forces note style, chapter boundaries, a page-label offset, or the type of a specific block.
- No LLM in the default path. A later option may use one as a classifier for ambiguous blocks, never to rewrite text.

## Stage 3: Pandoc to EPUB

Pandoc packages the chapter files into EPUB 3. The script, not pandoc, decides note markup and page anchors.

```
pandoc ch01.md ch02.md ... -f markdown -t epub3 -o book.epub
  --metadata-file=meta.yaml --split-level=1
  --toc --toc-depth=2 --css=epub.css
  --epub-cover-image=cover.jpg --resource-path=.;images
java -jar epubcheck.jar book.epub
```

The CLI calls pandoc from Python with an explicit chapter list, because Windows shells do not expand `ch*.md`. On Windows the resource-path separator is `;`, not `:`.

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

Every book ships with a report, and a book that fails a hard invariant produces no EPUB unless forced. Scanned books are the exception: their note invariants are reported but not enforced.

| Invariant | Kind | Catches |
| --- | --- | --- |
| Marker set equals note set within each numbering scope | Hard | Missed or spurious markers and notes |
| Note numbers run 1 to N with no gaps or repeats | Hard | Notes wrongly split or merged |
| Every link target exists and every note has a back-link | Hard | Broken navigation |
| EPUBCheck reports 0 errors | Hard | Invalid packaging |
| Character count of body plus notes is within 1% of the PDF text layer minus page furniture | Soft, born-digital only | Dropped or duplicated blocks |
| No private-use code points or replacement characters in the output | Soft | A garbled text layer or failed OCR |
| Printed page numbers increase monotonically | Soft | Misread page labels or OCRed page numbers |
| Printed page numbers run across parts without a gap or an overlap | Soft, books in parts | A missing, repeated or misordered part |
| No text block repeats on more than a few pages | Soft | Running heads, cover sheets or download stamps that survived |
| Share of note markers left unlinked | Info, scanned only | How far OCR degraded the notes |
| Pages OCRed | Info | Text that needs proofreading |

The 1% tolerance is a starting value to tune on the corpus.

**Regression corpus**

- Starts with the first PDFs supplied, at least one per note style and one with CJKV text. Target: six books by the end of Phase 2 and ten by the end of Phase 3, with about a third of them scanned.
- Golden outputs are the normalized block stream and the note link table, not EPUB bytes.
- Tests run from cached Marker JSON, without rerunning Marker.

**Measured per book**

- Note linking: precision and recall on a hand-checked sample of 50 notes.
- Paragraph joins: errors per 100 page breaks on a sampled set of pages.
- Quotations: precision and recall on a hand-checked sample of 30 block quotations.
- Scanned books: character error rate on three sampled pages, checked by hand.

**Manual review.** The report lists failing pages by printed and PDF page number. Fixes go into the book's `overrides.yaml`, never into generated files, so a rerun reproduces them.

## Phasing and effort

Four phases, 14 to 23 working days in total. Scanned books and books in parts are built in every phase, alongside single born-digital PDFs. Endnote-style books work end to end at the close of Phase 1.

| Phase | Scope | Exit criterion | Effort |
| --- | --- | --- | --- |
| 0. Spike | Install Marker 2 on Windows. Deploy Marker on Modal and give the inference-server question one day. Run every sample book, and run the scanned ones through both OCR engines. Check CJKV runs by eye. Audit what Marker already does for page joins, hyphenation, footnote blocks and superscripts. | JSON and images cached for every sample book. OCR engine chosen for scanned books. CJKV runs confirmed correct. Audit table filled in. | 2–3 days |
| 1. Endnote-style, end to end | Both sources and both packagings. Source detection, ingest, assembly of parts, page furniture, book structure, note profile, endnote path, page markers, figures and tables as images, geometry-based signals for scans, emit, pandoc, EPUBCheck, device checks on the stock reader. | Three endnote-style books build, at least one scanned and one in parts. Born-digital ones pass every hard invariant. At least 90% of sampled notes link on the scanned one. Note links work in the stock reader. | 5–8 days |
| 2. Footnote-style | Both sources. Footnote path, quotations and verse, paragraph repair, superscript cross-check, footnote detection by geometry on scans. | Three footnote-style books build, at least one scanned. Born-digital ones pass every hard invariant with at least 98% of sampled notes linked. At least 90% link on the scanned one. | 5–8 days |
| 3. Hardening | Mixed and symbol-marked notes, index page links, overrides file, batch CLI. | Ten-book corpus green, about a third of it scanned. A multi-book batch runs unattended. | 2–4 days |

Effort figures are estimates for one developer, not commitments. Phase 2 carries the most uncertainty, because footnote layouts differ by publisher and footnotes are the hardest text for OCR. The 90% target for scanned books is a starting value. Exit criteria that count books assume enough sample PDFs have arrived by then.

## Decisions

Fifteen scope questions were settled on 30 November 2026.

| Question | Decision |
| --- | --- |
| Input packaging | One PDF, or a folder of PDF parts that the pipeline joins into one book. This reverses the earlier one-PDF-per-book decision. |
| Input type | Born-digital and scanned. About one third of the stream is scanned. |
| Scanned-book timing | Handled in every phase alongside born-digital books, not in a late phase. |
| Language | Books are in English. Small runs of non-Latin text, such as CJKV, must survive intact. |
| Machine | A Windows machine with no GPU. Stages 2 and 3 run there. |
| Compute | Born-digital books use `no_ocr` on the local CPU. Scanned books use Marker's vision model on a Modal GPU, unless `fast` on the local CPU passes the Phase 0 test. |
| Reading app | Kobo stock reader. |
| Output file | Plain `.epub`. No KEPUB conversion. |
| Kobo model | None assumed. Images use a device-independent cap. |
| Block quotations and verse | In scope, in Phase 2. |
| Tables | Kept as images cropped from the page. No HTML tables in v1. |
| Index | Plain text in v1. Page links in Phase 3. |
| Print page numbers | Visible small grey markers by default, with a flag to hide them. |
| Entry point | A local CLI over an input folder. Each PDF in it is a book, and each subfolder is one book in parts. |
| Monthly volume | Not needed. It does not change scope. |

## Risks and open questions

Two risks can change where Stage 1 runs: Marker's vision-model server on Modal, and Marker itself on Windows. The rest are quality risks with known mitigations.

| Risk | Mitigation |
| --- | --- |
| Marker's vision-model server does not start on a Modal GPU as shipped | One-day timebox in Phase 0 with three options to try. Fallback: `fast` on the local CPU, at lower quality on footnotes. |
| Marker 2 does not install or run cleanly on Windows | Phase 0 checks it on Python 3.12. Fallbacks: WSL2, or running born-digital books on Modal as well. |
| The local and Modal copies of Marker drift apart | Pin the same package and weight versions in both. The first open question below would remove the second copy. |
| CPU OCR loses footnote text or superscript markers on scans | Phase 0 compares it with the vision model on real scans. The better engine becomes the default for scanned books. |
| A Modal GPU container is preempted mid-book | Retries on an idempotent per-book function. |
| A scan with an OCR layer is mistaken for born-digital | Detection uses image coverage and invisible text, not whether text can be selected. |
| OCR errors in scanned text | Not proofread. The title page says the text is OCR. Character error rate is sampled on corpus books. |
| A scan is skewed or has two book pages per PDF page | Out of scope for v1. Source detection flags two-page sheets by aspect ratio. |
| Parts are joined in the wrong order, or one is missing | Order by printed page numbers. The gap-and-overlap invariant reports the problem. An `order` list in the overrides fixes it. |
| A platform's cover sheets or download stamps survive into the text | Near-duplicate detection across parts plus the repetition rule. One sample book in parts per platform joins the corpus. |
| A born-digital text layer is garbled, and `no_ocr` cannot repair it | A soft invariant flags private-use and replacement characters. The book is rerun as scanned. |
| Footnote blocks classified as body text, or the reverse | Second signal from position and font size, or geometry on scans. The marker-equals-note invariant catches the rest. Per-book overrides. |
| Superscript markers lost or attached to the wrong word | Cross-check against PDF span data on born-digital books. |
| Block quotations missed, or body text marked as quotation | Conservative thresholds on indent and font size. Sampled precision and recall in the report. |
| Notes sections keyed by page ranges instead of chapter titles | Endnote path supports both from the start. |
| Note links jump instead of opening pop-ups in a plain `.epub` | Accepted. Every note has a back-link and sits at the end of its chapter file. Converting to KEPUB later restores pop-ups. |
| The Adobe engine renders HTML5 elements or CSS differently from pandoc's defaults | Explicit block display in the stylesheet. Device check in Phase 1. |
| CJKV glyphs missing or regionally wrong in the stock reader | Device check in Phase 1. Embed a subset font if glyphs are missing. Language tagging of Han text is out of scope for v1. |
| Few sample PDFs at the start | Phase 0 runs on what arrives. The estimates stay soft until enough books are in hand. |
| Marker 2 is new and changing; 2.0 shipped in July 2026 | Pin versions. Cache raw output. Rerun the corpus before any upgrade. |

**Open questions**

- [ ] Should born-digital books also run on Modal, in a CPU container? That leaves one pinned copy of Marker instead of two and removes the Windows install. Recommended: yes, unless born-digital books must convert offline.
- [ ] Sample PDFs: a few are to be supplied. Phase 0 needs at least one per note style, one scanned book and one book in parts, ideally one with CJKV text.

## Sources

Pages read on 30 November 2026.

- [Marker README](https://github.com/datalab-to/marker): modes, flags, JSON schema, benchmark scores, throughput, license
- [Marker Modal deployment example](https://github.com/datalab-to/marker/blob/master/examples/marker_modal_deployment.py): image, GPU, Volume, defaults
- [Surya README](https://github.com/datalab-to/surya): inference server, environment variables, vision-model throughput
- [Modal pricing](https://modal.com/pricing): GPU rates, Starter plan, preemption multiplier
- [Modal: Docker in Sandboxes](https://modal.com/docs/guide/docker-in-sandboxes): runtime limits
- [pandoc manual](https://www.pandoc.org/MANUAL.html): EPUB options; only the first third of the page was read
- [Kobo EPUB spec](https://github.com/kobolabs/epub-spec/blob/master/README.md): rendering engines, page-list support, size limits
- [Kobo EPUB spec, issue 69](https://github.com/kobolabs/epub-spec/issues/69): note pop-ups in EPUB versus KEPUB

The Windows install report (Marker issue 942) and Modal's vLLM example are linked from search results and were not opened.
