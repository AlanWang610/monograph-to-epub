"""Notes: parse the notes section, match groups to chapters, link markers.

Endnote path. The notes section is parsed first, so each chapter is known to
have notes 1..N before its body is searched. Markers are then found by
sequence: the body is walked for the next expected number, taking a
superscript where the text layer flags one and falling back to bare digits
glued to a word or closing punctuation where it does not.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from m2e import model as M
from m2e.stage2.ingest import Ingested
from m2e.stage2.paragraphs import (
    _CAPTION_LEAD,
    _OPENS_LOWER,
    _TERMINAL,
    Joiner,
    line_runs,
    lines_to_runs,
    tidy,
)
from m2e.stage2.structure import _WORD_NUM, Structure, family, norm

_NOTE_START = re.compile(r"^\s*(\d{1,3})(?:\.\s*|\s+)(?=\S)")
_LEAD_NUMBER = re.compile(r"^\s*\d{1,3}\.?\s*")
# A number as OCR may misread it: 1 comes back as I, l or |, and 0 as O.
_OCR_NUMBER = re.compile(r"^\s*([0-9IlO|o]{1,3})(?:\.\s*|\s+)(?=\S)")
_OCR_DIGITS = str.maketrans("IlO|o", "11010")
_INLINE = re.compile(r"(?<=[A-Za-zÀ-ɏ.,;:!?”’)\]])(\d{1,3})(?=$|[\s—–)\]”’,.;:])")
_NOTES_TO = re.compile(r"^notes?\s+to\s+(the\s+)?", re.I)
_GROUP_NUM = re.compile(rf"^(?:chapter\s+)?(\d{{1,2}}|{'|'.join(_WORD_NUM)})\b", re.I)

STRONG, WEAK = 3, 1


@dataclass
class GroupReport:
    title: str
    section: str
    notes: int
    linked: int
    missing_markers: list[str] = field(default_factory=list)
    number_gaps: list[str] = field(default_factory=list)
    weak_links: int = 0
    first_page: int = 0
    unnumbered: int = 0  # notes printed without a number, kept without a link
    runs: int = 1  # how many times the numbering starts at 1 in this section


@dataclass
class NotesResult:
    style: str = "none"  # endnote | footnote | none
    groups: list[GroupReport] = field(default_factory=list)
    unmatched_groups: list[str] = field(default_factory=list)
    unlinked_markers: list[str] = field(default_factory=list)  # superscripts that look like markers
    sections_without_notes: list[str] = field(default_factory=list)
    total_notes: int = 0
    total_linked: int = 0


# ---- parsing the notes section ------------------------------------------------


def ocr_number(text: str, expected: int) -> int:
    """``expected`` if the text opens with it as OCR misreads it, else 0.

    "II See the ledger" is note 11 when note 10 came just before. The misread
    form is accepted only for the one number that is due next, so a sentence
    that opens with the word "I" is never taken for note 1 out of turn.
    """
    m = _OCR_NUMBER.match(text)
    if not m or m.group(1).isdigit():
        return 0
    token = m.group(1).translate(_OCR_DIGITS)
    return expected if token.isdigit() and int(token) == expected else 0


def _letter_style(ln: M.Line) -> tuple[str, float] | None:
    """Font and size carrying most of the line's letters.

    Some books set figures in a font of their own, so a line that is mostly
    page numbers would otherwise look like it is set in a different face.
    """
    best: dict[tuple[str, float], int] = {}
    for s in ln.spans:
        letters = sum(ch.isalpha() for ch in s.text)
        if letters:
            k = (s.font, round(s.size, 1))
            best[k] = best.get(k, 0) + letters
    if not best:
        return None
    return max(best.items(), key=lambda kv: kv[1])[0]


def _is_heading_line(ln: M.Line, block: M.Block, body_key: tuple[str, float]) -> bool:
    if ln.ocr:
        return block.kind == M.HEADING  # no font data: Marker's label decides
    style = _letter_style(ln)
    if style is None:
        return False  # digits and punctuation only: never a heading
    font, size = style
    bfont, bsize = body_key
    if abs(size - bsize) >= 0.4:
        return True
    if family(font) != family(bfont):
        return True
    text_spans = [s for s in ln.spans if s.text.strip()]
    if text_spans and all(s.smallcaps for s in text_spans):
        return True
    return False


def parse_notes_section(
    sec: M.Section, ing: Ingested, st: Structure, joiner: Joiner
) -> list[M.NoteGroup]:
    rows: list[tuple[M.Line, M.Block]] = []
    for pno in range(sec.start, sec.end + 1):
        page_rows = [
            (ln, b) for b in ing.pages[pno].blocks if b.id not in st.opener_ids for ln in b.lines
        ]
        if not ing.pages[pno].multi_column:
            # notes are a numbered sequence down the page: line position, not
            # block membership, is the order
            page_rows.sort(key=lambda row: (row[0].y0, row[0].x0))
        rows.extend(page_rows)
    return parse_note_rows(rows, joiner)


def _body_key(rows: list[tuple[M.Line, M.Block]]) -> tuple[str, float]:
    styles: Counter[tuple[str, float]] = Counter()
    for ln, _ in rows:
        styles[ln.dominant()] += len(ln.text)
    return styles.most_common(1)[0][0] if styles else ("", 0.0)


def parse_note_rows(rows: list[tuple[M.Line, M.Block]], joiner: Joiner) -> list[M.NoteGroup]:
    """Split the lines of a notes area into groups of numbered notes."""
    if not rows:
        return []
    body_key = _body_key(rows)
    pages = sorted({ln.page for ln, _ in rows})

    # Where continuation lines begin on each page. A note's first line sits
    # to one side of that margin: indented, or hanging out to the left. Its
    # exact position varies because note numbers are right-aligned, so the
    # test is the side, not the position.
    cont_x: dict[int, float] = {}
    by_parity: dict[int, Counter] = {0: Counter(), 1: Counter()}
    for pno in pages:
        xs = Counter(
            round(ln.x0)
            for ln, b in rows
            if ln.page == pno
            and not _NOTE_START.match(ln.text)
            and not _is_heading_line(ln, b, body_key)
        )
        if xs and xs.most_common(1)[0][1] >= 3:
            cont_x[pno] = float(xs.most_common(1)[0][0])
            by_parity[pno % 2][xs.most_common(1)[0][0]] += 1
    for pno in pages:
        if pno not in cont_x and by_parity[pno % 2]:
            cont_x[pno] = float(by_parity[pno % 2].most_common(1)[0][0])

    def rel(ln: M.Line) -> float:
        return ln.x0 - cont_x[ln.page] if ln.page in cont_x else 0.0

    def walk(side: int):
        groups: list[M.NoteGroup] = []
        heading: list[str] = []
        cur_lines: list[M.Line] | None = None
        cur_num = 0
        starts_rel: list[float] = []

        def close():
            nonlocal cur_lines
            if cur_lines is not None and groups:
                runs = tidy(lines_to_runs(cur_lines, joiner))
                if runs and runs[0].kind == M.R_TEXT:
                    lead = _LEAD_NUMBER if _LEAD_NUMBER.match(runs[0].text) else _OCR_NUMBER
                    runs[0].text = lead.sub("", runs[0].text, count=1)
                for r in runs:
                    r.cand = 0
                runs = tidy(runs)
                para = M.Para(M.P_PARA, runs, page=cur_lines[0].page)
                groups[-1].notes.append(
                    M.Note(number=str(cur_num), paras=[para], page=cur_lines[0].page)
                )
            cur_lines = None

        for ln, block in rows:
            text = ln.text
            if _is_heading_line(ln, block, body_key):
                close()
                heading.append(re.sub(r"\s+", " ", text).strip())
                continue
            m = _NOTE_START.match(text)
            n = int(m.group(1)) if m else 0
            if not m and ln.ocr and cur_num >= 1:
                n = ocr_number(text, cur_num + 1)
                m = _OCR_NUMBER.match(text) if n else None
            # a page with too few lines to show its margin cannot be tested
            at_start = side == 0 or ln.page not in cont_x or side * rel(ln) >= 3
            new_group = False
            is_start = False
            if m and at_start:
                if not groups or heading:
                    # a heading opens a group; numbering restarts, or carries on
                    if n == 1 or (groups and n == cur_num + 1):
                        new_group = is_start = True
                elif n == cur_num + 1:
                    is_start = True
                elif n == 1 and cur_num >= 1 and side != 0:
                    new_group = is_start = True  # numbering restarted without a heading
                elif side != 0 and cur_num + 1 < n <= cur_num + 2:
                    is_start = True  # one number is missing; the report will say so
            if is_start:
                close()
                if new_group:
                    groups.append(M.NoteGroup(title=" ".join(heading), notes=[], page=ln.page))
                    heading = []
                cur_lines = [ln]
                cur_num = n
                starts_rel.append(rel(ln))
            elif cur_lines is not None:
                cur_lines.append(ln)
            elif heading and not groups:
                heading.append(re.sub(r"\s+", " ", text).strip())
        close()
        return groups, starts_rel

    groups, starts_rel = walk(0)
    if starts_rel:
        ordered = sorted(starts_rel)
        median = ordered[len(ordered) // 2]
        side = 1 if median >= 3 else -1 if median <= -3 else 0
        if side:
            # note starts sit to one side of the continuation margin: use
            # that to reject lines that merely begin with the next number
            groups, _ = walk(side)
    for gi, g in enumerate(groups):
        for note in g.notes:
            note.group = gi
    return groups


# ---- notes at the end of a chapter ----------------------------------------------

_NOTES_HEADS = frozenset({"notes", "note", "endnotes", "end notes"})
_AFTER_NOTES = re.compile(
    r"^(references|works cited|bibliograph|select(ed)? bibliograph|further reading|sources|"
    r"works consulted|literature cited|acknowledg|appendi|filmography|discography|credits|"
    r"about the)",
    re.I,
)
_BODY_ROLES = (M.CHAPTER, M.FRONT, M.BACK, M.PART)


def _note_number(text: str) -> int:
    m = _NOTE_START.match(text)
    return int(m.group(1)) if m else 0


def _chapter_region(
    sec: M.Section, ing: Ingested, st: Structure
) -> tuple[tuple[M.Line, M.Block], list[tuple[M.Line, M.Block]]] | None:
    """The "Notes" heading inside a chapter and the lines of the notes under it."""
    rows: list[tuple[M.Line, M.Block]] = []
    for pno in range(sec.start, sec.end + 1):
        for b in ing.pages[pno].blocks:
            if b.id not in st.opener_ids:
                rows.extend((ln, b) for ln in b.lines)

    head = None
    for i, (ln, _) in enumerate(rows):
        text = ln.text.strip()
        if len(text) > 12 or norm(text) not in _NOTES_HEADS:
            continue
        # a heading, not the word in running text: note 1 follows at once,
        # or after one unnumbered note (an acknowledgment marked * or †)
        ahead = [_note_number(x.text) for x, _ in rows[i + 1 : i + 80]]
        if 1 in ahead[:2] or (1 in ahead[:30] and 2 in ahead[ahead.index(1) :]):
            head = i
            break
    if head is None:
        return None

    tail = rows[head + 1 :]
    body_key = _body_key(tail[:12])
    end = len(tail)
    cur = 0
    for j, (ln, b) in enumerate(tail):
        text = ln.text.strip()
        n = _note_number(text)
        if n and cur < n <= cur + 2:
            cur = n
            continue
        if not cur or n:
            continue
        headish = (
            b.kind == M.HEADING
            or _is_heading_line(ln, b, body_key)
            or (len(text) <= 60 and bool(_AFTER_NOTES.match(text)))
        )
        if not headish:
            continue
        # a sub-heading inside the notes is followed by the next number
        if any(_note_number(x.text) == cur + 1 for x, _ in tail[j + 1 : j + 40]):
            continue
        end = j
        break
    return rows[head], tail[:end]


def _carve(pg, block: M.Block, taken: set[int], suffix: str) -> M.Block:
    """Move the lines in ``taken`` out of ``block`` into a new block after it."""
    moved = [ln for ln in block.lines if id(ln) in taken]
    block.lines = [ln for ln in block.lines if id(ln) not in taken]
    new = M.Block(
        id=f"{block.id}{suffix}",
        kind=block.kind,
        page=block.page,
        bbox=(
            min(ln.x0 for ln in moved),
            min(ln.y0 for ln in moved),
            max(ln.x1 for ln in moved),
            max(ln.y1 for ln in moved),
        ),
        lines=moved,
        marker_type=block.marker_type,
    )
    if block.lines:
        block.bbox = (
            min(ln.x0 for ln in block.lines),
            min(ln.y0 for ln in block.lines),
            max(ln.x1 for ln in block.lines),
            max(ln.y1 for ln in block.lines),
        )
    pg.blocks.insert(pg.blocks.index(block) + 1, new)
    return new


_SYMBOL_LEAD = re.compile(r"^\s*([*†‡§¶]+)\s*")


def _unnumbered_note(lines: list[M.Line], joiner: Joiner) -> M.Note:
    """A note printed before note 1, marked by a symbol or by nothing."""
    runs = tidy(lines_to_runs(lines, joiner))
    symbol = ""
    if runs and runs[0].kind == M.R_TEXT:
        m = _SYMBOL_LEAD.match(runs[0].text)
        if m:
            symbol = m.group(1)
            runs[0].text = runs[0].text[m.end() :]
    for r in runs:
        r.cand = 0
    para = M.Para(M.P_PARA, tidy(runs), page=lines[0].page)
    return M.Note(number=symbol, paras=[para], page=lines[0].page)


def detach_chapter_notes(
    sections: list[M.Section], ing: Ingested, st: Structure, joiner: Joiner
) -> dict[int, M.NoteGroup]:
    """Lift the notes printed at the end of each chapter out of the body.

    Returns one notes group per chapter that has them, keyed by section
    index. The blocks involved are recorded in ``st`` so that paragraph
    assembly leaves them alone.
    """
    found: dict[int, M.NoteGroup] = {}
    for si, sec in enumerate(sections):
        if sec.role not in _BODY_ROLES:
            continue
        region = _chapter_region(sec, ing, st)
        if region is None:
            continue
        (head_line, head_block), rows = region
        by_page: dict[int, list[tuple[M.Line, M.Block]]] = {}
        for ln, b in rows:
            by_page.setdefault(ln.page, []).append((ln, b))
        ordered: list[tuple[M.Line, M.Block]] = []
        for pno in sorted(by_page):
            page_rows = by_page[pno]
            if not ing.pages[pno].multi_column:
                page_rows.sort(key=lambda row: (row[0].y0, row[0].x0))
            ordered.extend(page_rows)
        first = next((k for k, (ln, _) in enumerate(ordered) if _note_number(ln.text) == 1), 0)
        lead, numbered = ordered[:first], ordered[first:]
        groups = parse_note_rows(numbered, joiner)
        if not groups:
            continue
        group = groups[0]
        for extra in groups[1:]:
            group.notes.extend(extra.notes)
        if lead:
            group.notes.insert(0, _unnumbered_note([ln for ln, _ in lead], joiner))
        group.title = "Notes"
        group.section = si
        found[si] = group

        # take the heading and the note lines out of the body flow
        taken = {id(ln) for ln, _ in rows}
        if len(head_block.lines) == 1:
            st.opener_ids.add(head_block.id)
        else:
            pg = ing.pages[head_block.page]
            st.opener_ids.add(_carve(pg, head_block, {id(head_line)}, "h").id)
        seen: set[str] = set()
        for _, b in rows:
            if b.id in seen:
                continue
            seen.add(b.id)
            if all(id(ln) in taken for ln in b.lines):
                st.note_ids.add(b.id)
            else:
                st.note_ids.add(_carve(ing.pages[b.page], b, taken, "n").id)
    return found


# ---- footnotes at the foot of each page ---------------------------------------------

# How far a footnote's number may run ahead of the one before it. On a
# scanned page a footnote that the vision model labelled as body text leaves
# a hole in the sequence. A text layer loses nothing, so there one missing
# number is the most that is believed.
FOOTNOTE_SKIP = 8
FOOTNOTE_SKIP_DIGITAL = 2
SMALLER = 0.7  # footnotes are set at least this many points below the body type
SAME_SIZE = 0.6  # how far the lines of one footnote area may differ in size

_SYMBOL_START = re.compile(r"^\s*([*†‡]{1,3})\s*(?=\S)")

Row = tuple[M.Line, M.Block]


def _letter_size(ln: M.Line) -> float:
    style = _letter_style(ln)
    return style[1] if style else ln.size


def _raised_number(ln: M.Line) -> int:
    """The number a line opens with, if it is set as a small raised figure."""
    for r in line_runs(ln):
        if r.kind == M.R_TEXT and not r.cand and not r.text.strip():
            continue
        return r.cand if r.sup else 0
    return 0


def _footnote_number(ln: M.Line) -> int:
    """The number a footnote opens with: "12. Text", "12 Text" or a raised 12."""
    return _raised_number(ln) or _note_number(ln.text)


def _text_baseline(ln: M.Line) -> float:
    """Baseline of the line's main type, which a raised figure does not share."""
    dom = ln.size
    bases: Counter[float] = Counter()
    for sp in ln.spans:
        if abs(sp.size - dom) < 0.3:
            bases[round(sp.baseline, 1)] += len(sp.text)
    if bases:
        return bases.most_common(1)[0][0]
    return ln.spans[0].baseline if ln.spans else ln.y1


def _side_by_side(ln: M.Line) -> list[M.Line]:
    """Split a line that holds several short notes set next to one another.

    Some publishers run short footnotes together on one line to save space:
    "3 Ibid., 12.    4 Ibid., 15.". Each opens with its raised number after
    a space much wider than a word space, and that is where the line is cut.
    A piece that turns out not to open a note is simply read on as part of
    the note before it.
    """
    if ln.ocr or len(ln.spans) < 3:
        return [ln]
    dom = ln.size or 1.0
    base = _text_baseline(ln)
    cuts: list[int] = []
    right: float | None = None
    for i, sp in enumerate(ln.spans):
        core = sp.text.strip()
        if not core:
            continue
        raised = sp.sup or (sp.size <= 0.82 * dom and sp.baseline < base - 0.8)
        if (
            right is not None
            and raised
            and core.isdigit()
            and len(core) <= 3
            and sp.bbox[0] - right >= 0.75 * dom
        ):
            cuts.append(i)
        right = sp.bbox[2] if right is None else max(right, sp.bbox[2])
    if not cuts:
        return [ln]
    parts: list[M.Line] = []
    for a, b in zip([0, *cuts], [*cuts, len(ln.spans)], strict=True):
        spans = ln.spans[a:b]
        inked = [sp for sp in spans if sp.text.strip()] or spans
        bbox = (
            min(sp.bbox[0] for sp in inked),
            min(sp.bbox[1] for sp in inked),
            max(sp.bbox[2] for sp in inked),
            max(sp.bbox[3] for sp in inked),
        )
        parts.append(M.Line(ln.page, bbox, spans, loose=ln.loose))
    return parts


def is_footnote_style(ing: Ingested) -> bool:
    """Do the scanned pages of this book carry their notes at the foot of the page?

    The vision model labels footnotes. A few stray labels turn up in any
    book; a footnote-style book has them on a good share of its pages.
    """
    ocr = [pg for pg in ing.pages if pg.ocr]
    with_notes = sum(1 for pg in ocr if any(b.kind == M.FOOTNOTE and b.lines for b in pg.blocks))
    return with_notes >= max(5, 0.1 * len(ocr))


def _foot_rows(
    pg, st: Structure, body_size: float, note_size: float = 0.0
) -> tuple[list[Row], int]:
    """The small type that closes a page with a text layer: its footnotes.

    Walks up from the last line while the type stays at the footnote size and
    the lines stay set tight. A line in another size, or a space wider than
    the leading, is where the body ends. Returns the lines found and how many
    lines of the page stand above them.

    ``note_size`` is the book's footnote size once it is known. Without it
    the size is taken from the last line of the page.
    """
    rows: list[Row] = [
        (ln, b)
        for b in pg.blocks
        if b.id not in st.opener_ids and b.id not in st.note_ids
        if b.kind not in (M.FIGURE, M.TABLE)
        for ln in b.lines
    ]
    # by baseline, so that the pieces of a line cut in two stay in order
    rows.sort(key=lambda row: (_text_baseline(row[0]), row[0].x0))
    run: list[Row] = []
    size = note_size
    below: M.Line | None = None
    for ln, b in reversed(rows):
        s = _letter_size(ln)
        if not size:
            if s > body_size - SMALLER:
                break
            size = s
        if abs(s - size) > SAME_SIZE or s > body_size - SMALLER:
            break
        if below is not None and below.y0 - ln.y1 > 0.6 * max(below.y1 - below.y0, 1.0):
            break
        run.append((ln, b))
        below = ln
    run.reverse()
    # a caption under a figure may be set in the same small type
    cut = 0
    for i, (_, b) in enumerate(run):
        if b.kind == M.CAPTION or _CAPTION_LEAD.match(b.lines[0].text.strip()):
            cut = i + 1
    run = run[cut:]
    above = len(rows) - len(run)
    if not note_size:
        return run, above  # still looking for the size: leave the lines whole
    out: list[Row] = []
    for ln, b in run:
        parts = _side_by_side(ln)
        if len(parts) > 1:
            at = next(k for k, own in enumerate(b.lines) if own is ln)
            b.lines[at : at + 1] = parts
        out.extend((part, b) for part in parts)
    return out, above


def _body_pages(sections: list[M.Section], ing: Ingested):
    for sec in sections:
        if sec.role in _BODY_ROLES:
            for pno in range(sec.start, sec.end + 1):
                yield ing.pages[pno]


def footnote_size(
    sections: list[M.Section], ing: Ingested, st: Structure, min_pages: int | None = None
) -> tuple[float, float]:
    """The body size and the footnote size of the pages that have a text layer.

    The footnote size is 0.0 when too few pages close with small type that
    opens with a number. One page in fifty is asked for, and three at least:
    the search only runs in a book with no notes section, where a few such
    pages are already telling.
    """
    pages = [pg for pg in _body_pages(sections, ing) if not pg.ocr and not pg.multi_column]
    sizes: Counter[float] = Counter()
    for pg in pages:
        for b in pg.blocks:
            if b.id in st.opener_ids or b.id in st.note_ids:
                continue
            for ln in b.lines:
                sizes[round(_letter_size(ln), 1)] += len(ln.text)
    if not sizes:
        return 0.0, 0.0
    body = sizes.most_common(1)[0][0]
    found: Counter[float] = Counter()
    for pg in pages:
        rows, above = _foot_rows(pg, st, body)
        if rows and above and any(_footnote_number(ln) for ln, _ in rows):
            found[round(_letter_size(rows[-1][0]), 1)] += 1
    if not found:
        return body, 0.0
    size, n = found.most_common(1)[0]
    need = min_pages if min_pages is not None else max(3, 0.02 * len(pages))
    return body, (size if n >= need else 0.0)


@dataclass
class _FootPage:
    page: int
    rows: list[Row]
    ocr: bool


def _foot_pages(
    sec: M.Section, ing: Ingested, st: Structure, body: float, note: float, use_ocr: bool
) -> list[_FootPage]:
    """The footnote lines of each page of a section, page by page."""
    out: list[_FootPage] = []
    for pno in range(sec.start, sec.end + 1):
        pg = ing.pages[pno]
        if pg.ocr:
            # no type sizes on a scanned page: the vision model's label decides
            rows = [
                (ln, b)
                for b in pg.blocks
                if b.kind == M.FOOTNOTE and b.id not in st.opener_ids
                for ln in b.lines
            ]
            if use_ocr and rows:
                out.append(_FootPage(pno, rows, True))
        elif note and not pg.multi_column:
            rows, _ = _foot_rows(pg, st, body, note)
            if rows:
                out.append(_FootPage(pno, rows, False))
    return out


def _in_sequence(n: int, seq: int, skip: int, new_page: bool) -> bool:
    if seq < n <= seq + skip:
        return True  # the next note, or a little further on
    # numbering starts over: in a chapter the structure did not split off, or
    # on every page
    return n == 1 and (seq >= 2 or (seq == 1 and new_page))


def _mid_sentence(prev: M.Line | None, ln: M.Line, right: float) -> bool:
    """Does a number that opens a line belong to the sentence, not to a note?

    "kept in / 5 volumes": the line before runs to the margin and does not
    end a sentence, and the number is set like the words around it.
    """
    if prev is None or _raised_number(ln):
        return False
    full = prev.x1 >= right - 2 * max(prev.size, 6.0)
    return full and not _TERMINAL.search(prev.text.rstrip())


def _carries_over(cur: list[M.Line], ln: M.Line, block: M.Block, zone_has_notes: bool) -> bool:
    """Does a line without a number belong to the note that is open?"""
    last = cur[-1]
    if ln.page == last.page:
        return True
    if ln.page != last.page + 1:
        return False
    # The head of the next page's footnotes: the rest of a note that ran
    # over. Small type that stands alone at the foot of the next page needs
    # more than its position to be believed.
    if zone_has_notes or block.kind == M.FOOTNOTE:
        return True
    return not _TERMINAL.search(last.text.rstrip()) or bool(_OPENS_LOWER.match(ln.text))


def _split_footnotes(pages: list[_FootPage], accept=None) -> list[tuple[int, list[M.Line]]]:
    """Cut a section's footnote lines into notes: (number, lines) in order.

    A note starts at a line that opens with the next number. A line without
    one continues the note before it, which is how a note that runs over to
    the foot of the next page arrives. A note that opens with * or a dagger,
    or with nothing, has number 0.

    ``accept`` is a further test of a line that opens with the right number,
    for pages with a text layer.
    """
    out: list[tuple[int, list[M.Line]]] = []
    cur: list[M.Line] = []
    cur_num = 0
    seq, seq_page = 0, -1

    def close() -> None:
        nonlocal cur
        if cur:
            out.append((cur_num, cur))
        cur = []

    for fp in pages:
        skip = FOOTNOTE_SKIP if fp.ocr else FOOTNOTE_SKIP_DIGITAL
        # first settle which lines open a note, so that the lines above the
        # first of them are known to sit at the head of real footnotes
        marks: list[int] = []
        s, s_page = seq, seq_page
        right = max((ln.x1 for ln, _ in fp.rows), default=0.0)
        prev: M.Line | None = None
        for ln, _ in fp.rows:
            n = _footnote_number(ln) or (ocr_number(ln.text, s + 1) if fp.ocr else 0)
            if fp.ocr:
                # a paragraph as the vision model read it: the number decides
                starts = bool(n) and _in_sequence(n, s, skip, False)
            else:
                starts = (
                    bool(n)
                    and _in_sequence(n, s, skip, fp.page != s_page)
                    and (accept is None or accept(ln, n))
                    and not _mid_sentence(prev, ln, right)
                )
            if starts:
                marks.append(n)
                s, s_page = n, fp.page
            elif not fp.ocr and _SYMBOL_START.match(ln.text):
                marks.append(-1)
            else:
                marks.append(0)
            prev = ln
        has_notes = any(marks)
        for (ln, b), mark in zip(fp.rows, marks, strict=True):
            if mark > 0:
                close()
                cur, cur_num = [ln], mark
                seq, seq_page = mark, fp.page
            elif mark < 0:
                close()
                cur, cur_num = [ln], 0
            elif cur and (fp.ocr or _carries_over(cur, ln, b, has_notes)):
                cur.append(ln)
            elif fp.ocr or b.kind == M.FOOTNOTE:
                close()
                cur, cur_num = [ln], 0  # a note printed without a marker
            # anything else is small type that is not a note: it stays in the body
    close()
    return out


def _start_test(starts: list[M.Line], pages: list[_FootPage]):
    """How this book sets the line that opens a footnote.

    Learned from the lines that opened a note when only the numbers were
    followed. Most books raise the number, and then only a raised number
    opens a note. Otherwise a note's first line sits to one side of the
    lines that follow it, indented or hanging, and the side is the test.
    """
    starts = [ln for ln in starts if not ln.ocr]
    if len(starts) < 3:
        return None
    raised = sum(1 for ln in starts if _raised_number(ln))
    if raised >= 0.8 * len(starts):
        return lambda ln, n: _raised_number(ln) == n

    cont_x: dict[int, float] = {}
    by_parity: dict[int, Counter] = {0: Counter(), 1: Counter()}
    for fp in pages:
        if fp.ocr:
            continue
        xs = Counter(round(ln.x0) for ln, _ in fp.rows if not _footnote_number(ln))
        if xs and xs.most_common(1)[0][1] >= 2:
            cont_x[fp.page] = float(xs.most_common(1)[0][0])
            by_parity[fp.page % 2][xs.most_common(1)[0][0]] += 1
    for fp in pages:
        if not fp.ocr and fp.page not in cont_x and by_parity[fp.page % 2]:
            cont_x[fp.page] = float(by_parity[fp.page % 2].most_common(1)[0][0])
    rel = sorted(ln.x0 - cont_x[ln.page] for ln in starts if ln.page in cont_x)
    if not rel:
        return None
    median = rel[len(rel) // 2]
    side = 1 if median >= 3 else -1 if median <= -3 else 0
    if not side:
        return None
    return lambda ln, n: ln.page not in cont_x or side * (ln.x0 - cont_x[ln.page]) >= 2


def _note_paragraphs(lines: list[M.Line]) -> list[list[M.Line]]:
    """Split a footnote's lines where a new paragraph begins inside it.

    A long note may hold more than one paragraph. The later ones open as any
    paragraph does: indented from the lines around them, after a line that
    ends a sentence.
    """
    if len(lines) < 4 or lines[0].ocr:
        return [lines]
    by_page: dict[int, list[M.Line]] = {}
    for ln in lines[1:]:
        by_page.setdefault(ln.page, []).append(ln)
    margins: dict[int, float] = {}
    for pno, rest in by_page.items():
        x, count = Counter(round(ln.x0) for ln in rest).most_common(1)[0]
        if count >= 2:
            margins[pno] = float(x)
    groups: list[list[M.Line]] = [[lines[0]]]
    for prev, ln in zip(lines, lines[1:], strict=False):
        margin = margins.get(ln.page)
        em = max(ln.size, 6.0)
        opens = (
            margin is not None
            and 0.5 * em <= ln.x0 - margin <= 3 * em
            and abs(_text_baseline(ln) - _text_baseline(prev)) > 2  # not a piece of one line
            and bool(_TERMINAL.search(prev.text.rstrip()))
        )
        if opens:
            groups.append([ln])
        else:
            groups[-1].append(ln)
    return groups


def _footnote(lines: list[M.Line], number: int, joiner: Joiner) -> M.Note:
    paras: list[M.Para] = []
    for k, group in enumerate(_note_paragraphs(lines)):
        runs = tidy(lines_to_runs(group, joiner))
        if k == 0 and number and runs and runs[0].kind == M.R_TEXT:
            if runs[0].cand == number or runs[0].text.strip() == str(number):
                runs.pop(0)  # the number was set as a raised figure
            else:
                lead = _LEAD_NUMBER if _LEAD_NUMBER.match(runs[0].text) else _OCR_NUMBER
                runs[0].text = lead.sub("", runs[0].text, count=1)
        for r in runs:
            r.cand = 0
        paras.append(M.Para(M.P_PARA, tidy(runs), page=group[0].page))
    return M.Note(number=str(number) if number else "", paras=paras, page=lines[0].page)


def detach_footnotes(
    sections: list[M.Section], ing: Ingested, st: Structure, joiner: Joiner, forced: bool = False
) -> dict[int, M.NoteGroup]:
    """Lift footnotes out of the page flow, chapter by chapter.

    On a page with a text layer the footnotes are the small type that closes
    the page. On a scanned page they are the blocks the vision model labelled
    as footnotes. Numbers restart with each chapter, so each chapter's
    footnotes form one group, linked exactly as notes printed at the end of
    a chapter are.

    ``forced`` is set when the note style was given by hand: the book is
    then searched however few of its pages look the part.
    """
    use_ocr = is_footnote_style(ing) or (forced and any(pg.ocr for pg in ing.pages))
    body, note_size = footnote_size(sections, ing, st, min_pages=1 if forced else None)
    if not use_ocr and not note_size:
        return {}
    per_section = {
        si: _foot_pages(sec, ing, st, body, note_size, use_ocr)
        for si, sec in enumerate(sections)
        if sec.role in _BODY_ROLES
    }
    starts = [
        lines[0] for pages in per_section.values() for n, lines in _split_footnotes(pages) if n
    ]
    accept = _start_test(starts, [fp for pages in per_section.values() for fp in pages])

    found: dict[int, M.NoteGroup] = {}
    for si, pages in per_section.items():
        pieces = _split_footnotes(pages, accept)
        notes = [
            _footnote(lines, n, joiner) if n else _unnumbered_note(lines, joiner)
            for n, lines in pieces
        ]
        if not any(note.number for note in notes):
            continue
        for item in notes:
            item.group = si
        found[si] = M.NoteGroup(
            title="Notes", notes=notes, page=notes[0].page, section=si, on_page=True
        )

        # only now do the lines leave the body
        taken = {id(ln) for _, lines in pieces for ln in lines}
        seen: set[str] = set()
        for fp in pages:
            for _, b in fp.rows:
                if b.id in seen:
                    continue
                seen.add(b.id)
                if fp.ocr or all(id(ln) in taken for ln in b.lines):
                    st.note_ids.add(b.id)
                elif any(id(ln) in taken for ln in b.lines):
                    st.note_ids.add(_carve(ing.pages[b.page], b, taken, "f").id)
    return found


# ---- matching groups to sections ----------------------------------------------


def _group_number(title: str) -> str:
    t = _NOTES_TO.sub("", title.strip())
    m = _GROUP_NUM.match(t)
    if not m:
        return ""
    tok = m.group(1).lower()
    return str(int(tok)) if tok.isdigit() else str(_WORD_NUM[tok])


def _title_score(group_title: str, section_title: str) -> float:
    g = set(norm(_NOTES_TO.sub("", group_title)).split())
    s = set(norm(section_title).split())
    g.discard("chapter")
    s.discard("chapter")
    if not g or not s:
        return 0.0
    return len(g & s) / len(g)


def match_groups(
    groups: list[M.NoteGroup], sections: list[M.Section], taken: set[int] | None = None
) -> None:
    """Pair back-of-book groups with sections. ``taken`` already have notes."""
    body = [i for i, s in enumerate(sections) if s.role in _BODY_ROLES]
    used: set[int] = set(taken or ())
    floor = -1  # groups follow the order of the book
    for g in groups:
        num = _group_number(g.title)
        choice = None
        if num:
            choice = next(
                (i for i in body if i > floor and i not in used and sections[i].number == num), None
            )
        if choice is None and g.title:
            scored = [
                (_title_score(g.title, sections[i].title), -i, i)
                for i in body
                if i > floor and i not in used
            ]
            if scored:
                best = max(scored)
                if best[0] >= 0.6:
                    choice = best[2]
        if choice is not None:
            g.section = choice
            used.add(choice)
            floor = choice
    # whatever is left pairs up in order with sections that carry markers
    floor = -1
    for g in groups:
        if g.section >= 0:
            floor = g.section
            continue
        for i in body:
            if i > floor and i not in used and _has_candidates(sections[i]):
                g.section = i
                used.add(i)
                floor = i
                break


def _has_candidates(sec: M.Section) -> bool:
    return any(r.cand for p in sec.paras for r in p.runs)


# ---- linking --------------------------------------------------------------------


@dataclass
class _Cand:
    para: int
    run: int
    value: int
    strength: int
    start: int = 0  # offset inside the run, for inline candidates
    end: int = 0
    whole: bool = False  # the run is the marker, not text that contains it


def _strong_candidates(sec: M.Section) -> list[_Cand]:
    out = []
    for pi, p in enumerate(sec.paras):
        for ri, r in enumerate(p.runs):
            if r.cand:
                out.append(_Cand(pi, ri, r.cand, r.strength or STRONG, whole=True))
    return out


def _inline_candidates(sec: M.Section, max_n: int) -> list[_Cand]:
    out = []
    for pi, p in enumerate(sec.paras):
        if p.kind in (M.P_FIGURE, M.P_HEADING, M.P_CAPTION):
            continue
        for ri, r in enumerate(p.runs):
            if r.kind != M.R_TEXT or r.cand:
                continue
            prev = p.runs[ri - 1].text[-1:] if ri and p.runs[ri - 1].kind == M.R_TEXT else ""
            probe = (prev or " ") + r.text
            for m in _INLINE.finditer(probe):
                v = int(m.group(1))
                if 1 <= v <= max_n and m.start(1) >= 1:
                    out.append(_Cand(pi, ri, v, WEAK, m.start(1) - 1, m.end(1) - 1))
    return out


def _best_chain(cands: list[_Cand], max_n: int, bonus=None) -> list[_Cand]:
    """Longest run of candidates whose values strictly increase.

    The true markers of a chapter read 1, 2, 3 … in order, so they form the
    longest increasing chain; stray numbers cannot beat it. Superscripts
    outweigh bare digits when both could fill a slot. ``bonus`` adds a
    further preference between candidates for one slot.
    """
    items = [c for c in cands if 1 <= c.value <= max_n]
    items.sort(key=lambda c: (c.para, c.run, c.start))
    n = len(items)
    if not n:
        return []
    best = [0.0] * n
    back = [-1] * n
    # best chain ending at value v so far: keep the top score per value
    top: dict[int, tuple[float, int]] = {}
    for i, c in enumerate(items):
        w = 1.0 + 0.01 * c.strength + (bonus(c) if bonus else 0.0)
        score, prev = w, -1
        for v, (s, j) in top.items():
            if v < c.value and s + w > score:
                score, prev = s + w, j
        best[i], back[i] = score, prev
        if c.value not in top or score > top[c.value][0]:
            top[c.value] = (score, i)
    i = max(range(n), key=lambda k: best[k])
    chain = []
    while i >= 0:
        chain.append(items[i])
        i = back[i]
    return chain[::-1]


def _numbering_runs(notes: list[M.Note]) -> list[list[M.Note]]:
    """The numbered notes, split wherever the numbers start over."""
    runs: list[list[M.Note]] = []
    prev = 0
    for note in notes:
        if not note.number.isdigit():
            continue
        n = int(note.number)
        if not runs or n <= prev:
            runs.append([])
        runs[-1].append(note)
        prev = n
    return runs


def _page_bonus(sec: M.Section, notes: list[M.Note]):
    """A preference for the marker printed on its footnote's page.

    A footnote starts at the foot of the page that cites it, or of the next
    page when there was no room left. Where two figures could be the marker
    of one note, as when a book prints a number twice, the one on the note's
    own page is the marker.
    """
    want = {int(n.number): n.page for n in notes}
    at: dict[tuple[int, int], int] = {}
    for pi, p in enumerate(sec.paras):
        page = p.page
        started = False
        for ri, r in enumerate(p.runs):
            if r.kind != M.R_PAGEBREAK:
                started = True
            elif started:
                page += 1  # the page turned inside the paragraph
            at[(pi, ri)] = page

    def bonus(c: _Cand) -> float:
        page, note_page = at.get((c.para, c.run)), want.get(c.value)
        if page is None or note_page is None:
            return 0.0
        if page == note_page:
            return 0.06
        return 0.03 if page + 1 == note_page else 0.0

    return bonus


def link_section(sec: M.Section, sec_index: int, group: M.NoteGroup) -> GroupReport:
    """Link the notes of one group to the markers in its section.

    Numbers normally run 1 to N once. Where they start over inside a
    section (an epilogue that the structure did not split off), each run of
    numbers is linked in turn, to markers that come after the run before it.
    """
    rep = GroupReport(
        title=group.title,
        section=sec.title,
        notes=len(group.notes),
        linked=0,
        first_page=group.page,
    )
    for k, note in enumerate(group.notes):
        if not note.number.isdigit():
            note.id = f"n{sec_index}-u{k}"  # a symbol is not a valid id
    runs = _numbering_runs(group.notes)
    last_ref: M.Run | None = None
    last_para = -1
    for ri, notes in enumerate(runs):
        numbers = [int(n.number) for n in notes]
        max_n = max(numbers, default=0)
        by_number = {int(n.number): n for n in notes}
        if numbers != list(range(1, len(numbers) + 1)):
            missing = sorted(set(range(1, max_n + 1)) - set(numbers))
            dupes = sorted(n for n, c in Counter(numbers).items() if c > 1)
            rep.number_gaps += [f"missing {m}" for m in missing] + [f"repeated {d}" for d in dupes]
        for note in notes:
            note.id = (
                f"n{sec_index}-{note.number}" if ri == 0 else f"n{sec_index}-r{ri}-{note.number}"
            )

        # markers of this run come after the last marker of the run before
        floor = (-1, -1)
        if last_ref is not None:
            floor = (last_para, sec.paras[last_para].runs.index(last_ref))

        def later(c: _Cand, floor=floor) -> bool:
            return (c.para, c.run) > floor

        near = _page_bonus(sec, notes) if group.on_page else None
        cands = [c for c in _strong_candidates(sec) if later(c)]
        chain = _best_chain(cands, max_n, near)
        if len({c.value for c in chain}) < len(by_number):
            inline = [c for c in _inline_candidates(sec, max_n) if later(c)]
            chain = _best_chain(cands + inline, max_n, near)

        # apply, from the back of each paragraph so offsets stay valid
        run_last: tuple[M.Run, int] | None = None
        for c in sorted(chain, key=lambda c: (c.para, c.run, c.start), reverse=True):
            note = by_number.get(c.value)
            if note is None or note.linked:
                continue
            para = sec.paras[c.para]
            run = para.runs[c.run]
            ref = M.Run(str(c.value), kind=M.R_NOTEREF, ref=note.id, sup=True)
            if c.whole:
                para.runs[c.run] = ref
                rep.weak_links += c.strength < STRONG
            else:
                before, after = run.text[: c.start], run.text[c.end :]
                pieces = []
                if before:
                    pieces.append(
                        M.Run(before, italic=run.italic, bold=run.bold, smallcaps=run.smallcaps)
                    )
                pieces.append(ref)
                if after:
                    pieces.append(
                        M.Run(after, italic=run.italic, bold=run.bold, smallcaps=run.smallcaps)
                    )
                para.runs[c.run : c.run + 1] = pieces
                rep.weak_links += 1
            note.linked = True
            rep.linked += 1
            if run_last is None:
                run_last = (ref, c.para)  # applied back to front: this is the run's last marker
        if run_last is not None:
            last_ref, last_para = run_last
    rep.runs = max(len(runs), 1)
    rep.missing_markers = [n.number for n in group.notes if not n.linked and n.number.isdigit()]
    rep.unnumbered = sum(1 for n in group.notes if not n.number.isdigit())
    sec.notes = list(group.notes)
    return rep


def run_endnotes(
    sections: list[M.Section],
    ing: Ingested,
    st: Structure,
    joiner: Joiner,
    chapter_groups: dict[int, M.NoteGroup] | None = None,
) -> NotesResult:
    """Link markers to notes.

    ``chapter_groups`` are the notes found at the end of chapters by
    :func:`detach_chapter_notes`; notes sections at the back of the book are
    parsed here. A book may have both.
    """
    res = NotesResult()
    chapter_groups = chapter_groups or {}
    note_secs = [s for s in sections if s.role == M.NOTES]
    groups: list[M.NoteGroup] = []
    for ns in note_secs:
        groups.extend(parse_notes_section(ns, ing, st, joiner))
    if not groups and not chapter_groups:
        res.sections_without_notes = [s.title for s in sections if _has_candidates(s)]
        return res
    res.style = (
        "endnote" if not chapter_groups else "chapter-endnote" if not groups else "mixed-endnote"
    )
    match_groups(groups, sections, taken=set(chapter_groups))
    groups = groups + [chapter_groups[i] for i in sorted(chapter_groups)]
    linked_secs: set[int] = set()
    for g in groups:
        res.total_notes += len(g.notes)
        if g.section < 0:
            res.unmatched_groups.append(g.title or f"(untitled group, PDF page {g.page + 1})")
            continue
        rep = link_section(sections[g.section], g.section, g)
        res.groups.append(rep)
        res.total_linked += rep.linked
        linked_secs.add(g.section)

    # superscript numbers left over: markers with no note, or not markers at all
    for i, sec in enumerate(sections):
        left = [
            r
            for p in sec.paras
            if p.kind != M.P_FIGURE  # numbers inside an image are only ever guesses
            for r in p.runs
            if r.cand and r.kind == M.R_TEXT
        ]
        if not left:
            continue
        if i not in linked_secs:
            if sec.role in (M.CHAPTER, M.FRONT, M.BACK, M.PART):
                res.sections_without_notes.append(f"{sec.title} ({len(left)} superscript numbers)")
        else:
            limit = len(sec.notes) + 5
            odd = [r.text for r in left if r.cand <= limit]
            if odd:
                res.unlinked_markers.append(f"{sec.title}: {', '.join(odd[:12])}")
    # leftover candidates are plain superscripts from here on
    for sec in sections:
        for p in sec.paras:
            if p.kind == M.P_FIGURE:
                p.runs = [r for r in p.runs if r.kind == M.R_NOTEREF]
            for r in p.runs:
                if r.kind == M.R_TEXT:
                    r.cand = 0
    return res
