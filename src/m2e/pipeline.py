"""The conversion pipeline: one book in, one EPUB and one report out.

A book is a PDF or a folder of PDF parts, born-digital or scanned.
"""

from __future__ import annotations

import json
import shutil
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from importlib import resources
from pathlib import Path

import pymupdf

from m2e import model as M
from m2e.bookmeta import BookConfig, build_config, epub_filename, meta_yaml
from m2e.marker_run import (
    MARKER_VERSION,
    merge_marker_pages,
    page_nodes,
    run_marker,
    run_marker_chunked,
    run_marker_many,
)
from m2e.ocr_server import OcrSession
from m2e.probe import PdfProfile
from m2e.report import HARD, INFO, SOFT, Report
from m2e.source import SMALL_GAP, BookInput, load_book
from m2e.stage2.emit import SKIP_ROLES, emit_book
from m2e.stage2.figures import extract_figures, render_cover
from m2e.stage2.furniture import detect_furniture
from m2e.stage2.ingest import Ingested, ingest
from m2e.stage2.notes import (
    NotesResult,
    detach_chapter_notes,
    detach_footnotes,
    run_endnotes,
)
from m2e.stage2.ocrtext import NOMINAL_SIZE
from m2e.stage2.paragraphs import AssemblyStats, Joiner, assemble_section, find_heading_styles
from m2e.stage2.structure import build_structure
from m2e.stage2.textfix import apply_textfix
from m2e.stage3.epubcheck import run_epubcheck
from m2e.stage3.pagelist import finish_epub
from m2e.stage3.pandoc import build_epub, pandoc_version

COVERAGE_TOLERANCE = 0.01  # starting value from scope.md; tune on the corpus
OCR_NOTICE = (
    "The text of this edition was read from a scanned copy by optical character "
    "recognition and has not been proofread. The small grey numbers in the text mark "
    "the pages of the print edition."
)


@dataclass
class Options:
    work: Path = Path("work")
    books_dir: Path = Path("books")
    out_dir: Path | None = None
    force: bool = False
    show_page_numbers: bool = True
    marker_mode: str | None = None
    notes: str | None = None
    epubcheck: bool = True
    source: str | None = None  # force the source kind: digital | scanned
    ocr: str | None = None  # where scanned pages are read: local | modal | fast
    ocr_session: OcrSession | None = None  # a model server shared by a batch


@dataclass
class Result:
    report: Report
    epub: Path | None
    report_md: Path
    report_json: Path
    seconds: float


def _alnum(text: str) -> int:
    return sum(ch.isalnum() for ch in text)


def _front_text(doc: pymupdf.Document, pages: int = 10) -> str:
    return "\n".join(doc[i].get_text() for i in range(min(pages, doc.page_count)))


def _source_chars(
    ing: Ingested, sections: list[M.Section], opener_ids: set[str], swallowed: set[str]
) -> int:
    total = 0
    for sec in sections:
        if sec.role in (M.COVER, "contents"):
            continue
        for pno in range(sec.start, sec.end + 1):
            for b in ing.pages[pno].blocks:
                if b.id in opener_ids or b.id in swallowed:
                    continue
                total += sum(_alnum(ln.text) for ln in b.lines)
    return total


@dataclass
class Stage1:
    tree: dict  # Marker's page tree for the whole book
    cached: bool  # nothing had to be converted
    ocr_pages: set[int]  # pages whose text is OCR
    engine: str = ""  # how the scanned pages were read, for the report
    mode: str = "no_ocr"
    unread: list[int] = field(default_factory=list)  # scanned pages OCR returned nothing for


def _stage1(book_in: BookInput, cfg: BookConfig, opts: Options, log) -> Stage1:
    """Run Marker over the book: each part in the mode its source calls for."""
    parts = book_in.parts
    scanned = [cfg.source == "scanned" or (cfg.source != "digital" and p.scanned) for p in parts]
    trees: list[dict] = [{} for _ in parts]
    cached = True
    engine = ""

    digital = [i for i, is_scan in enumerate(scanned) if not is_scan]
    mode = cfg.marker_mode if cfg.marker_mode not in ("", "vllm") else "no_ocr"
    if len(digital) == 1:
        part = parts[digital[0]]
        res = run_marker(part.path, part.sha256, opts.work, mode=mode, log=log)
        trees[digital[0]], cached = res.load(), res.from_cache
    elif digital:
        results = run_marker_many(
            [(parts[i].path, parts[i].sha256) for i in digital], opts.work, mode=mode, log=log
        )
        for i, res in zip(digital, results, strict=True):
            trees[i] = res.load()
            cached = cached and res.from_cache

    todo = [i for i, is_scan in enumerate(scanned) if is_scan]
    if todo:
        where = cfg.ocr or "local"
        if where == "fast" or cfg.marker_mode == "fast":
            engine, mode = "Marker's CPU OCR (fast mode), which marks no superscripts", "fast"
            for i in todo:
                trees[i], hit = run_marker_chunked(
                    parts[i].path, parts[i].sha256, parts[i].pages, opts.work, mode="fast",
                    log=log, backend="local-cpu",
                )  # fmt: skip
                cached = cached and hit
        elif where == "modal":
            from m2e.modal_client import run_modal

            engine, mode = "the Surya 2.5 vision model on Modal", "vllm"
            for i, (tree, hit) in zip(
                todo, run_modal([parts[i] for i in todo], opts.work, log=log), strict=True
            ):
                trees[i] = tree
                cached = cached and hit
        elif where == "local":
            engine, mode = "the Surya 2.5 vision model on this machine (llama.cpp)", "vllm"
            session = opts.ocr_session or OcrSession(opts.work, log)
            try:
                for i in todo:
                    part = parts[i]
                    # the server starts only if a page is not yet in the cache
                    trees[i], hit = run_marker_chunked(
                        part.path, part.sha256, part.pages, opts.work, mode="vllm",
                        log=log, env=lambda: session.get().env(), backend="local",
                    )  # fmt: skip
                    cached = cached and hit
            finally:
                if opts.ocr_session is None:
                    session.close()
        else:
            raise ValueError(f"--ocr {where!r} is not one of local, modal, fast")

    tree = merge_marker_pages(trees, book_in.page_map) if book_in.is_parts else trees[0]
    image_pages = [set(p.profile.image_pages) for p in parts]
    ocr_pages = {
        j
        for j, (pi, local) in enumerate(book_in.page_map)
        if scanned[pi] and (cfg.source == "scanned" or local in image_pages[pi])
    }
    have = set(page_nodes(tree))
    unread = sorted(j for j in ocr_pages if j not in have)
    return Stage1(tree, cached, ocr_pages, engine, mode, unread)


def convert(path: Path, opts: Options, log=print) -> Result:
    """Convert a PDF, or a folder of PDF parts, into one EPUB."""
    started = time.time()
    book_in = load_book(Path(path), opts.work, opts.books_dir, log=log)
    for part in book_in.parts:
        part.profile.check_in_scope()
    profile: PdfProfile = book_in.profile
    pdf = book_in.pdf

    doc = pymupdf.open(pdf)
    cfg: BookConfig = build_config(
        book_in.name,
        profile,
        book_in.override,
        book_in.override_file,
        _front_text(doc),
        is_folder=book_in.is_parts,
    )
    if opts.marker_mode:
        cfg.marker_mode = opts.marker_mode
    if opts.notes:
        cfg.notes = opts.notes
    if opts.source:
        cfg.source = opts.source
    if opts.ocr:
        cfg.ocr = opts.ocr
    slug = cfg.slug
    packaging = f"{len(book_in.parts)} parts, " if book_in.is_parts else ""
    scanned_parts = sum(1 for p in book_in.parts if p.scanned)
    if cfg.source == "scanned" or (cfg.source != "digital" and scanned_parts):
        log(f"[{slug}] {packaging}{profile.page_count} pages, scanned: the text will be OCR")
    else:
        log(
            f"[{slug}] {packaging}{profile.page_count} pages, markers: {profile.marker_encoding}, hyphens: {profile.hyphen_encoding}"
        )

    source_name = book_in.name + (f" ({len(book_in.parts)} parts)" if book_in.is_parts else "")
    report = Report(slug=slug, source=source_name, title=cfg.full_title, authors=cfg.authors)
    report.warnings += book_in.warnings
    build = opts.work / "build" / slug
    out_dir = opts.out_dir or (opts.work / "out" / slug)
    for d in (build, out_dir):
        d.mkdir(parents=True, exist_ok=True)
    images_dir = build / "images"
    if images_dir.exists():
        shutil.rmtree(images_dir)

    # ---- stage 1 ---------------------------------------------------------
    s1 = _stage1(book_in, cfg, opts, log)
    marker_cached = s1.cached
    scanned_book = len(s1.ocr_pages) > 0.5 * max(profile.page_count, 1)
    if scanned_book:
        # the PDF's own text layer, if it has one, says nothing about the type
        profile.body_font, profile.body_size = "ocr-p", NOMINAL_SIZE

    # ---- stage 2 ---------------------------------------------------------
    ing = ingest(s1.tree, doc, s1.ocr_pages)
    for b in ing.blocks():
        if b.id in cfg.block_types:
            b.kind = cfg.block_types[b.id]
    fixes = apply_textfix(ing)
    fur = detect_furniture(ing, profile, book_in.segments if book_in.is_parts else None)
    if cfg.page_label_offset is not None:
        fur.labels = [
            str(i + 1 - cfg.page_label_offset) if i + 1 - cfg.page_label_offset >= 1 else ""
            for i in range(len(ing.pages))
        ]
        fur.label_source = "override"
    st = build_structure(
        ing,
        fur,
        profile,
        doc,
        {"sections": cfg.sections},
        part_starts=book_in.part_starts if book_in.is_parts else None,
    )
    report.warnings += st.warnings

    emitted = [s for s in st.sections if s.role not in (M.COVER, "contents")]
    emitted_pages = {p for s in emitted for p in range(s.start, s.end + 1)}
    skip = set(range(doc.page_count)) - emitted_pages
    skip.add(0)  # the first page is the cover image
    figs = extract_figures(doc, ing, profile, images_dir, skip_pages=skip)

    hyphens = "plain" if scanned_book else profile.hyphen_encoding
    joiner = Joiner(hyphens, ing)
    chapter_groups = {}
    footnotes = False
    if cfg.notes not in ("none", "footnote"):
        chapter_groups = detach_chapter_notes(st.sections, ing, st, joiner)
    has_notes_section = any(x.role == M.NOTES for x in st.sections)
    if cfg.notes == "footnote" or (
        cfg.notes == "auto" and not chapter_groups and not has_notes_section
    ):
        # small type at the foot of the page where there is a text layer,
        # the vision model's labels where there is not
        found = detach_footnotes(st.sections, ing, st, joiner, forced=cfg.notes == "footnote")
        if found:
            chapter_groups, footnotes = found, True
    heading_levels = find_heading_styles(ing, st, profile)
    stats = AssemblyStats()
    swallowed: set[str] = set()
    for pno, page_figs in figs.by_page.items():
        boxes = [f.bbox for f in page_figs if f.swallow_text]
        for b in ing.pages[pno].blocks:
            cx, cy = (b.bbox[0] + b.bbox[2]) / 2, (b.bbox[1] + b.bbox[3]) / 2
            if any(x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2 for x0, y0, x1, y1 in boxes):
                swallowed.add(b.id)
    for sec in st.sections:
        if sec.role in SKIP_ROLES:
            continue
        sec.paras = assemble_section(
            sec, ing, fur, profile, st, joiner, heading_levels, stats, figs.by_page
        )

    if s1.ocr_pages:
        first = next((x for x in st.sections if x.role not in SKIP_ROLES and x.paras), None)
        if first is not None:
            first.paras.append(
                M.Para(M.P_PARA, [M.Run(OCR_NOTICE)], page=first.end, cls="ocr-note")
            )

    notes = NotesResult()
    if cfg.notes != "none":
        notes = run_endnotes(st.sections, ing, st, joiner, chapter_groups)
        if footnotes:
            notes.style = "footnote"
    ignore = set(cfg.ignore_superscripts)
    notes.unlinked_markers = [m for m in notes.unlinked_markers if m not in ignore]

    book = M.Book(
        slug=slug,
        title=cfg.full_title,
        authors=cfg.authors,
        publisher=cfg.publisher,
        date=cfg.date,
        isbn=cfg.isbn,
        language=cfg.language,
        sections=st.sections,
        page_labels=fur.labels,
    )
    em = emit_book(book, build, show_page_numbers=opts.show_page_numbers)

    # ---- stage 3 ---------------------------------------------------------
    css = build / "epub.css"
    css.write_text(
        resources.files("m2e.assets").joinpath("epub.css").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    meta = build / "meta.yaml"
    meta.write_text(meta_yaml(cfg), encoding="utf-8")
    cover = build / "cover.jpg"
    render_cover(doc, cover)
    built = build / "book.epub"
    if built.exists():
        built.unlink()
    build_epub(em.files, build, built, css, meta, cover)
    checkup = finish_epub(built, em.noterefs, em.notes)
    check = run_epubcheck(built) if opts.epubcheck else None

    # ---- validate --------------------------------------------------------
    _validate(
        report,
        profile,
        ing,
        fur,
        st,
        notes,
        em,
        checkup,
        check,
        figs,
        stats,
        joiner,
        fixes,
        swallowed,
        cfg,
        book_in,
        s1,
    )
    report.stats.update(
        pages=profile.page_count,
        sections=em.sections,
        paragraphs=stats.paragraphs,
        headings=stats.headings,
        block_quotes=stats.quotes,
        verse_passages=stats.verse,
        page_markers=len(em.page_ids),
        paragraphs_joined_across_pages=stats.page_joins,
        notes=em.notes,
        note_links=em.noterefs,
        figures=figs.images,
        tables_as_images=figs.tables,
        charts_as_images=figs.drawings,
        image_megabytes=round(figs.bytes / 1e6, 1),
        epub_megabytes=round(checkup.size_bytes / 1e6, 1),
        hyphens_removed=joiner.stats["hyphen-removed"],
        hyphens_kept=joiner.stats["hyphen-kept"],
        hyphens_uncertain=joiner.stats["hyphen-uncertain"],
        marker_version=MARKER_VERSION,
        marker_mode=s1.mode,
        marker_from_cache=str(marker_cached),
        source_kind="scanned"
        if scanned_book
        else ("born-digital with scanned pages" if s1.ocr_pages else "born-digital"),
        pages_read_by_ocr=len(s1.ocr_pages),
        pandoc_version=pandoc_version(),
        structure_source=st.source,
        page_label_source=fur.label_source,
        note_style=notes.style,
        marker_encoding=profile.marker_encoding,
        hyphen_encoding=hyphens,
    )
    report.stats["note_groups"] = [asdict(g) for g in notes.groups]
    report.stats["text_repairs"] = fixes
    report.stats["metadata_sources"] = cfg.source
    report.stats["hyphen_uncertain_sample"] = joiner.uncertain[:60]
    report.stats["sections_list"] = [
        {
            "title": s.title,
            "role": s.role,
            "first_pdf_page": s.start + 1,
            "last_pdf_page": s.end + 1,
            "notes": len(s.notes),
        }
        for s in st.sections
    ]

    report_md = out_dir / "book.report.md"
    report_json = out_dir / "book.report.json"
    # An EPUB left by an earlier run goes first: it may carry another name,
    # and a book that the current run rejects must not keep one at all.
    for stale in _earlier_epubs(out_dir, report_json):
        stale.unlink()
    final: Path | None = None
    if report.passed or opts.force:
        final = out_dir / epub_filename(cfg)
        shutil.copyfile(built, final)
        report.epub = str(final)
        report.forced = opts.force and not report.passed
    report_md.write_text(report.to_markdown(), encoding="utf-8")
    report_json.write_text(report.to_json(), encoding="utf-8")
    doc.close()
    return Result(report, final, report_md, report_json, time.time() - started)


def _earlier_epubs(out_dir: Path, report_json: Path) -> list[Path]:
    """EPUBs this book's earlier runs wrote into its output folder.

    Only files known to be this book's are named: the one its last report
    records, and ``book.epub``, the name every book once had. The folder may
    be one the user chose and shares with other books.
    """
    found = {out_dir / "book.epub"}
    try:
        earlier = json.loads(report_json.read_text(encoding="utf-8")).get("epub") or ""
    except (OSError, ValueError):
        earlier = ""
    if earlier:
        found.add(out_dir / Path(earlier).name)
    return sorted(p for p in found if p.suffix == ".epub" and p.is_file())


def _validate(
    report,
    profile,
    ing,
    fur,
    st,
    notes,
    em,
    checkup,
    check,
    figs,
    stats,
    joiner,
    fixes,
    swallowed,
    cfg,
    book_in,
    s1,
) -> None:
    # A scanned book is held to a lower bar: OCR loses some note markers, so
    # the note checks are reported and do not block the build.
    scanned = len(s1.ocr_pages) > 0.5 * max(len(ing.pages), 1)
    note_kind = SOFT if scanned else HARD

    # ---- hard ------------------------------------------------------------
    marker_items: list[str] = []
    for g in notes.groups:
        if g.missing_markers:
            marker_items.append(
                f"{g.section}: no marker found for note(s) {', '.join(g.missing_markers[:15])}"
            )
    marker_items += [f"superscript with no note: {m}" for m in notes.unlinked_markers]
    marker_items += [f"notes group matched to no chapter: {u[:80]}" for u in notes.unmatched_groups]
    marker_items += [f"superscript numbers but no notes: {s}" for s in notes.sections_without_notes]
    if notes.style == "none" and cfg.notes != "none":
        # No notes were found. If Marker saw footnote blocks on many pages
        # this is a footnote-style book whose footnotes were not recognised;
        # passing it would leave them scattered through the text.
        foot_pages = sum(
            1 for pg in ing.pages if any(b.marker_type == "Footnote" for b in pg.blocks)
        )
        if foot_pages >= max(5, 0.1 * len(ing.pages)):
            marker_items.append(
                f"footnote blocks on {foot_pages} pages, but no numbered footnotes "
                "could be made out at the foot of the pages"
            )
    report.add(
        "Marker set equals note set in each chapter",
        note_kind,
        not marker_items,
        f"{notes.total_linked} of {notes.total_notes} notes linked"
        if notes.total_notes
        else "no notes found",
        marker_items,
    )
    gaps = [f"{g.section}: {', '.join(g.number_gaps[:10])}" for g in notes.groups if g.number_gaps]
    report.add(
        "Note numbers run 1 to N without gaps or repeats",
        note_kind,
        not gaps,
        f"{len(notes.groups)} note groups",
        gaps,
    )
    link_items = [f"broken link {x}" for x in checkup.broken_links]
    if not scanned:  # on a scan a note without a marker is counted above, not here
        link_items += [f"note without back-link {x}" for x in checkup.notes_without_backlink]
    if not checkup.raw_html_survived:
        link_items.append(
            f"EPUB has {checkup.noterefs} note links and {checkup.notes} notes; {em.noterefs} and {em.notes} were written"
        )
    report.add(
        "Every link target exists and every note links back",
        HARD,
        not link_items,
        f"{checkup.noterefs} note links, {checkup.notes} notes, {checkup.pages} page anchors in {checkup.files} files",
        link_items,
    )
    if check is None:
        report.add("EPUBCheck reports 0 errors", HARD, True, "skipped (--no-epubcheck)")
    elif not check.ran:
        report.add("EPUBCheck reports 0 errors", HARD, False, check.problem)
    else:
        report.add(
            "EPUBCheck reports 0 errors",
            HARD,
            check.errors == 0 and check.fatals == 0,
            f"EPUBCheck {check.version}: {check.fatals} fatal, {check.errors} errors, {check.warnings} warnings",
            check.messages,
        )

    # ---- soft ------------------------------------------------------------
    source = _source_chars(ing, st.sections, st.opener_ids, swallowed)
    written = em.chars
    drift = abs(written - source) / source if source else 0.0
    origin = "read from the scan" if scanned else "in the PDF text layer"
    report.add(
        "Text written is within 1% of the text read from the PDF",
        SOFT,
        drift <= COVERAGE_TOLERANCE,
        f"{written:,} letters and digits written, {source:,} {origin} ({drift:.2%} apart)",
    )
    report.add(
        "No private-use or replacement characters",
        SOFT,
        em.garbled == 0,
        f"{em.garbled} suspect characters"
        + (f"; PDF pages {[p + 1 for p in profile.garbled_pages[:15]]}" if em.garbled else ""),
    )
    numbers = [int(x) for x in fur.labels if x.isdigit()]
    backward = sum(1 for a, b in zip(numbers, numbers[1:], strict=False) if b < a)
    report.add(
        "Printed page numbers increase monotonically",
        SOFT,
        # on a scan a running head is OCR, and a misread figure is not a
        # wrong page number: a few disagreements are expected
        backward == 0
        and (
            fur.label_conflicts == 0
            or (scanned and fur.label_conflicts <= 0.05 * max(len(fur.folios), 1))
        ),
        f"{len(numbers)} numbered pages from {fur.label_source}; {backward} steps backward, {fur.label_conflicts} folios disagreeing",
    )
    repeats: Counter[str] = Counter()
    pages_of: dict[str, set[int]] = {}
    for sec in st.sections:
        if sec.role in (M.INDEX, M.BIBLIO, M.NOTES) or sec.role in SKIP_ROLES:
            continue
        for p in sec.paras:
            if p.kind == M.P_PARA and 4 <= len(p.text) <= 70:
                key = " ".join(p.text.lower().split())
                repeats[key] += 1
                pages_of.setdefault(key, set()).add(p.page)
    survivors = [
        f"{k!r} on {len(pages_of[k])} pages" for k, n in repeats.items() if len(pages_of[k]) >= 5
    ]
    report.add(
        "No short text block repeats across many pages",
        SOFT,
        not survivors,
        f"{len(survivors)} repeating blocks",
        survivors,
    )

    if book_in.is_parts:
        big = [g for g in book_in.gaps if g.size > SMALL_GAP]
        items = [
            f"printed pages {g.label()} are not supplied (before {g.before})"
            + (f": {'; '.join(g.titles[:4])}" if g.titles else "")
            for g in big
        ] + book_in.overlaps
        report.add(
            "Printed page numbers run across parts without a gap or an overlap",
            SOFT,
            not items,
            f"{len(big)} gaps that look like a missing part, {len(book_in.overlaps)} overlaps",
            items,
        )

    # ---- info ------------------------------------------------------------
    if s1.ocr_pages:
        report.add(
            "Pages read by OCR",
            INFO,
            True,
            f"{len(s1.ocr_pages)} of {len(ing.pages)} pages, by {s1.engine}. "
            "The text is not proofread.",
        )
        if s1.unread:
            report.add(
                "Scanned pages that could not be read",
                INFO,
                True,
                f"{len(s1.unread)} pages are empty in the EPUB; check them against the PDF",
                [book_in.where(j) for j in s1.unread],
            )
        lost = notes.total_notes - notes.total_linked
        if notes.total_notes:
            report.add(
                "Notes with no marker found in the text",
                INFO,
                True,
                f"{lost} of {notes.total_notes} ({lost / notes.total_notes:.1%})",
            )
    if fur.label_source == "folios" and fur.filled_labels:
        report.add(
            "Printed page numbers filled in from neighbouring pages",
            INFO,
            True,
            f"{fur.filled_labels} pages carry no number of their own",
        )
    if book_in.is_parts:
        dropped = sum(len(p.dropped) for p in book_in.parts)
        small = [g for g in book_in.gaps if g.size <= SMALL_GAP]
        report.add(
            "Parts",
            INFO,
            True,
            f"{len(book_in.parts)} parts joined, {dropped} pages dropped, "
            f"{len(small)} gaps of one or two pages (blank or part-title pages not supplied)",
            [
                f"{p.path.name} page {i + 1}: {why}"
                for p in book_in.parts
                for i, why in p.dropped.items()
            ]
            + book_in.duplicates,
        )
        report.stats["parts"] = [
            {
                "file": p.path.name,
                "first_page": p.joined_start + 1,
                "pages": len(p.keep),
                "dropped": len(p.dropped),
                "printed": p.printed_range(),
                "source": "scanned" if p.scanned else "born-digital",
            }
            for p in book_in.parts
        ]
    if fur.stamps:
        report.add(
            "Download stamps removed",
            INFO,
            True,
            f"{fur.stamps} lines that repeat at the same place on most pages",
        )
    if ing.hidden_lines:
        report.add(
            "Text hidden by PDF tagging, recovered",
            INFO,
            True,
            f"{ing.hidden_lines} lines on {len(ing.hidden_pages)} pages were covered by alt-text tags and read from the printed glyphs",
            [f"PDF page {p + 1}" for p in ing.hidden_pages[:12]],
        )
    if ing.orphan_lines:
        report.add(
            "Lines outside every Marker block",
            INFO,
            True,
            f"{ing.orphan_lines} lines were kept as blocks of their own",
        )
    if any(v for k, v in fixes.items() if k != "symbol-digit-fonts"):
        report.add(
            "Encoding repairs", INFO, True, ", ".join(f"{k}: {v}" for k, v in fixes.items() if v)
        )
    weak = sum(g.weak_links for g in notes.groups)
    if weak:
        report.add(
            "Note markers found as bare digits",
            INFO,
            True,
            f"{weak} markers have no superscript in the text layer and were located by sequence",
        )
    unnumbered = sum(g.unnumbered for g in notes.groups)
    if unnumbered:
        report.add(
            "Notes printed without a number",
            INFO,
            True,
            f"{unnumbered} notes marked by a symbol or by nothing are kept at the head of "
            "their chapter's notes, without a link from the text",
        )
    if joiner.stats["hyphen-uncertain"]:
        report.add(
            "Line-end hyphens decided without evidence",
            INFO,
            True,
            f"{joiner.stats['hyphen-uncertain']} of {joiner.stats['hyphen-removed'] + joiner.stats['hyphen-kept']}; sample in the JSON report",
        )
    guessed = [k for k, v in cfg.source.items() if v == "file-name"]
    if guessed:
        report.add(
            "Metadata taken from the file name",
            INFO,
            True,
            ", ".join(guessed) + "; add a books/<slug>.yaml to set them",
        )
    if stats.promoted_headings or stats.demoted_headings:
        report.add(
            "Headings reclassified",
            INFO,
            True,
            f"{stats.promoted_headings} text blocks promoted to headings, {stats.demoted_headings} Marker headings demoted to text",
        )
