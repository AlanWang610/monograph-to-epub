"""Paragraph assembly: lines to paragraphs, hyphen repair, page anchors.

Three jobs, all of them moving and joining text without changing words:

* join the lines of a paragraph, undoing line-end hyphenation according to
  how this PDF encodes hyphens;
* join a paragraph that a page break split in two;
* insert a page-break marker at every page boundary, including inside a
  joined paragraph.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from m2e import model as M
from m2e.probe import PdfProfile
from m2e.stage2.furniture import Furniture
from m2e.stage2.ingest import Ingested
from m2e.stage2.structure import Structure, family

SOFT = "\u00ad"
_HYPHENS = "-\u2010"
_DASHES = "–—"
_TERMINAL = re.compile(r"[.!?…][”’\"')\]]*$")
_WORD = re.compile(r"[A-Za-zÀ-ɏ]+")
_COMPOUND = re.compile(r"[A-Za-zÀ-ɏ]+(?:-[A-Za-zÀ-ɏ]+)+")
_SPACES = re.compile(r"[ \t\u2000-\u200a\u202f\u205f\u3000]+")
_LEAD_WORD = re.compile(r"^[^A-Za-zÀ-ɏ]*([A-Za-zÀ-ɏ]+)")
_TAIL_WORD = re.compile(r"([A-Za-zÀ-ɏ]+)$")
_DIGITS = re.compile(r"\d{1,3}")
# a bare note number glued to the end of a word or to closing punctuation
_GLUED_NUMBER = re.compile(r"(?<=[A-Za-zÀ-ɏ.,;:!?”’)\]])(\d{1,3})(?=$|[\s—–)\]”’,.;:])")
# prefixes that form hyphenated compounds rather than closed words
_HYPHEN_PREFIXES = frozenset({"well", "self", "half", "cross", "quasi", "pseudo"})
_CAPTION_LEAD = re.compile(
    r"^(figure|fig\.|table|map|plate|chart|graph|illustration|photo|photograph)\s*[\dA-Za-z]{1,6}(\.\d+)?[.:\s]",
    re.I,
)


class Joiner:
    """Decides how the end of one line meets the start of the next."""

    def __init__(self, encoding: str, ing: Ingested):
        self.encoding = encoding
        self.vocab: Counter[str] = Counter()
        self.compounds: Counter[str] = Counter()
        self.stats: Counter[str] = Counter()
        self.uncertain: list[str] = []
        for b in ing.blocks():
            prev_broken = False
            for ln in b.lines:
                text = ln.text.replace(SOFT, "")
                stripped = text.rstrip()
                broken = stripped.endswith(tuple(_HYPHENS))
                words = _WORD.findall(text)
                if prev_broken and words:
                    words = words[1:]
                if broken and words:
                    words = words[:-1]
                for w in words:
                    self.vocab[w.lower()] += 1
                for m in _COMPOUND.finditer(stripped[:-1] if broken else stripped):
                    parts = m.group(0).lower().split("-")
                    for a, c in zip(parts, parts[1:], strict=False):
                        self.compounds[f"{a}-{c}"] += 1
                prev_broken = broken

    def join(self, left: str, right: str, loose: bool = False) -> str:
        """Return ``left`` rewritten so that ``right`` can follow it directly.

        ``loose`` marks a line read from raw glyphs: it has no soft-hyphen
        hints, so its line-end hyphen is judged from the book's vocabulary.
        """
        encoding = "plain" if loose else self.encoding
        body = left.rstrip()
        if not body:
            return ""
        last = body[-1]
        if last == SOFT:
            core = body[:-1]
            if core.endswith(tuple(_HYPHENS + _DASHES)):
                self.stats["hyphen-kept"] += 1
            else:
                self.stats["hyphen-removed"] += 1
            return core
        if last in _HYPHENS:
            core = body[:-1]
            if not core or core[-1] in " -\u2010":
                return body + " "  # a spaced hyphen stands in for a dash
            if encoding == "soft-is-break":
                self.stats["hyphen-kept"] += 1
                return body
            keep = self._keep_hyphen(core, right, encoding)
            if encoding == "soft-marks-real":
                # the encoding says this is a line-break hyphen; keep it only
                # on direct evidence that the compound is written with one
                keep = keep == "compound"
            if keep:
                self.stats["hyphen-kept"] += 1
                return body
            self.stats["hyphen-removed"] += 1
            return core
        if last in _DASHES:
            spaced = len(body) >= 2 and body[-2] == " "
            return body + (" " if spaced else "")
        if last == "/" and re.search(r"(https?:|www\.)\S*$", body):
            return body  # a URL broken at a slash
        return body + " "

    def _keep_hyphen(self, core: str, right: str, encoding: str) -> str | bool:
        ma = _TAIL_WORD.search(core)
        mb = _LEAD_WORD.match(right)
        if not ma or not mb or mb.start(1) != 0:
            return "nonword"  # digits or punctuation on either side: a range, not a word
        a, b = ma.group(1), mb.group(1)
        if b[0].isupper() and not a.isupper():
            return "proper"
        joined, hyph = (a + b).lower(), f"{a.lower()}-{b.lower()}"
        nj, nh = self.vocab[joined], self.compounds[hyph]
        if nh and not nj:
            return "compound"
        if nj and not nh:
            return False
        if nj and nh:
            return "compound" if nh > nj else False
        if a.lower() in _HYPHEN_PREFIXES and self.vocab[b.lower()]:
            return "prefix"
        if (
            encoding == "plain"
            and len(a) >= 3
            and len(b) >= 3
            and self.vocab[a.lower()]
            and self.vocab[b.lower()]
        ):
            self._note(f"{a}-{b} (kept: both halves are words)")
            return "halves"
        if encoding == "plain":
            self._note(f"{a}{b} (joined: no evidence)")
        return False

    def _note(self, text: str) -> None:
        self.stats["hyphen-uncertain"] += 1
        if len(self.uncertain) < 200:
            self.uncertain.append(text)


# ---- runs -------------------------------------------------------------------


def line_runs(ln: M.Line) -> list[M.Run]:
    dom = ln.size or 1.0
    bases = Counter()
    for sp in ln.spans:
        if abs(sp.size - dom) < 0.3:
            bases[round(sp.baseline, 1)] += len(sp.text)
    base = bases.most_common(1)[0][0] if bases else (ln.spans[0].baseline if ln.spans else 0.0)
    runs: list[M.Run] = []
    styles = _span_styles(ln.spans)
    for sp, (italic, bold) in zip(ln.spans, styles, strict=True):
        text = sp.text.replace("\t", " ")
        if not text:
            continue
        raised = sp.size <= 0.82 * dom and sp.baseline < base - 0.8
        core = text.strip()
        sup = (sp.sup or raised) and bool(core)  # a space is never raised
        if sup and core and _DIGITS.fullmatch(core):
            lead = text[: len(text) - len(text.lstrip())]
            trail = text[len(text.rstrip()) :]
            if lead:
                runs.append(M.Run(lead))
            runs.append(M.Run(core, sup=True, cand=int(core), strength=3))
            if trail:
                runs.append(M.Run(trail))
        else:
            runs.append(M.Run(text, italic=italic, bold=bold, sup=sup, smallcaps=sp.smallcaps))
    return runs


def _span_styles(spans: list[M.Span]) -> list[tuple[bool, bool]]:
    """Italic and bold for each span of a line.

    A letter the text font lacks is set from another font, which has no
    italic of its own: the o with a macron in a romanised title. Such a
    letter, standing inside a word, takes the style of the letters it is
    joined to.
    """
    styles = [(sp.italic, sp.bold) for sp in spans]
    for i, sp in enumerate(spans):
        core = sp.text
        if not (1 <= len(core) <= 2) or not core.isalpha() or core.isascii():
            continue
        fam = family(sp.font)
        donors = []
        if i and spans[i - 1].text[-1:].isalpha() and family(spans[i - 1].font) != fam:
            donors.append(styles[i - 1])
        if i + 1 < len(spans) and spans[i + 1].text[:1].isalpha():
            if family(spans[i + 1].font) != fam:
                donors.append((spans[i + 1].italic, spans[i + 1].bold))
        if donors and all(d == donors[0] for d in donors):
            styles[i] = (styles[i][0] or donors[0][0], styles[i][1] or donors[0][1])
    return styles


def swallowed_markers(block: M.Block) -> list[M.Run]:
    """Possible note markers in text that is kept as an image.

    A table stays an image, so a note cited inside it would lose its marker.
    The candidates are carried by the figure and linked like any others;
    those that turn out not to be markers are dropped.
    """
    out: list[M.Run] = []
    for ln in block.lines:
        for r in line_runs(ln):
            if r.cand:
                out.append(M.Run(r.text, sup=True, cand=r.cand, strength=3))
            elif r.kind == M.R_TEXT:
                for m in _GLUED_NUMBER.finditer(r.text):
                    out.append(M.Run(m.group(1), sup=True, cand=int(m.group(1)), strength=1))
    return out


def tidy(runs: list[M.Run]) -> list[M.Run]:
    """Drop soft hyphens, normalise spaces, merge runs of one style."""
    out: list[M.Run] = []
    for r in runs:
        if r.kind == M.R_TEXT:
            t = r.text.replace(SOFT, "")
            t = _SPACES.sub(" ", t).replace(" \u00a0", "\u00a0").replace("\u00a0 ", "\u00a0")
            if not t:
                continue
            r.text = t
            if out and out[-1].same_style(r):
                merged = out[-1].text + t
                out[-1].text = re.sub(r" {2,}", " ", merged)
                continue
            if (
                out
                and out[-1].kind == M.R_TEXT
                and not out[-1].cand
                and not r.cand
                and not t.strip()
            ):
                out[-1].text = re.sub(r" {2,}", " ", out[-1].text + t)  # whitespace takes any style
                continue
        out.append(r)
    # trim the paragraph's edges
    while out and out[0].kind == M.R_TEXT and not out[0].cand:
        out[0].text = out[0].text.lstrip()
        if out[0].text:
            break
        out.pop(0)
    while out and out[-1].kind == M.R_TEXT and not out[-1].cand:
        out[-1].text = out[-1].text.rstrip()
        if out[-1].text:
            break
        out.pop()
    return out


# the same, with a bare note number after the closing punctuation
_TERMINAL_MARKED = re.compile(_TERMINAL.pattern[:-1] + "[0-9]{0,3}$")


def ends_sentence(para: M.Para) -> bool:
    """Does the paragraph end at the end of a sentence?

    A note marker after the full stop does not make it unfinished.
    """
    text = "".join(r.text for r in para.runs if r.kind == M.R_TEXT and not r.cand).rstrip()
    return bool(_TERMINAL_MARKED.search(text))


def _first_text(runs: list[M.Run]) -> str:
    for r in runs:
        if r.kind == M.R_TEXT and r.text.strip():
            return r.text.lstrip()
    return ""


def append_line(out: list[M.Run], nxt: list[M.Run], joiner: Joiner, loose: bool = False) -> None:
    """Append the runs of the next line, repairing the join."""
    while out and out[-1].kind == M.R_TEXT and not out[-1].cand and not out[-1].text.strip():
        out.pop()
    if out:
        last = out[-1]
        if last.kind != M.R_TEXT or last.cand:
            out.append(M.Run(" "))
        else:
            last.text = joiner.join(last.text, _first_text(nxt), loose)
    if nxt and nxt[0].kind == M.R_TEXT and not nxt[0].cand:
        nxt[0].text = nxt[0].text.lstrip()
    out.extend(nxt)


def lines_to_runs(lines: list[M.Line], joiner: Joiner) -> list[M.Run]:
    out: list[M.Run] = []
    prev_loose = False
    for ln in lines:
        append_line(out, line_runs(ln), joiner, prev_loose)
        prev_loose = ln.loose
    return out


# ---- paragraphs within a block ----------------------------------------------


def split_block(block: M.Block) -> list[list[M.Line]]:
    """Split a block that holds more than one paragraph.

    Marker sometimes merges neighbours. In justified prose an indented line
    starts a paragraph; in a hanging-indent list an outdented line does.
    """
    lines = block.lines
    if len(lines) < 3:
        return [lines]
    em = max(block.size, 6.0)
    left = min(ln.x0 for ln in lines)
    indented = [ln.x0 - left > 0.6 * em for ln in lines]
    n_ind = sum(indented)
    if n_ind == 0 or n_ind == len(lines):
        return [lines]
    # centred or ragged-left text has many distinct starts: leave it alone
    starts = {round(ln.x0) for ln in lines}
    if len(starts) > 3 and len(starts) > 0.4 * len(lines):
        return [lines]
    hanging = n_ind > len(lines) - n_ind
    groups: list[list[M.Line]] = [[lines[0]]]
    for i in range(1, len(lines)):
        starts_para = (not indented[i]) if hanging else indented[i]
        if starts_para:
            groups.append([lines[i]])
        else:
            groups[-1].append(lines[i])
    return groups


# ---- section assembly --------------------------------------------------------


@dataclass
class AssemblyStats:
    paragraphs: int = 0
    headings: int = 0
    page_joins: int = 0
    page_breaks: int = 0
    quotes: int = 0
    verse: int = 0
    promoted_headings: int = 0
    demoted_headings: int = 0
    heading_styles: list[tuple[str, float]] = field(default_factory=list)


def _style_of(block: M.Block) -> tuple[str, float]:
    return block.lines[0].dominant() if block.lines else ("", 0.0)


def find_heading_styles(
    ing: Ingested, st: Structure, profile: PdfProfile
) -> dict[tuple[str, float], int]:
    """Type styles used only for headings, mapped to a heading level."""
    body_family = family(profile.body_font)
    stats: dict[tuple[str, float], list[int]] = {}
    chapter_pages = set()
    for sec in st.sections:
        if sec.role in (M.CHAPTER, M.FRONT, M.BACK):
            chapter_pages.update(range(sec.start, sec.end + 1))
    for b in ing.blocks():
        if b.page not in chapter_pages or b.id in st.opener_ids or not b.lines:
            continue
        if b.id in st.note_ids:
            continue
        if b.kind not in (M.TEXT, M.HEADING):
            continue
        key = _style_of(b)
        text = b.text.strip()
        short = len(b.lines) <= 2 and len(text) <= 150 and not _TERMINAL.search(text)
        rec = stats.setdefault(key, [0, 0, 0])
        rec[0] += 1
        rec[1] += int(short)
        rec[2] += int(b.kind == M.HEADING)
    body_key = (profile.body_font, profile.body_size)
    styles: list[tuple[str, float]] = []
    for key, (n, n_short, n_marked) in stats.items():
        font, size = key
        if key == body_key or n < 2 or n_short < 0.8 * n:
            continue
        if size < profile.body_size - 1.5:
            continue  # small type is captions and table text, not headings
        distinct = family(font) != body_family or "Bold" in font or size >= profile.body_size + 0.8
        if distinct or n_marked >= 0.6 * n:
            styles.append(key)
    styles.sort(key=lambda k: (-k[1], "Bold" not in k[0]))
    return {key: min(2 + i, 4) for i, key in enumerate(styles)}


def _page_left(blocks: list[M.Block], size: float) -> float:
    xs = Counter()
    for b in blocks:
        if b.kind in (M.TEXT, M.LIST) and abs(b.size - size) < 0.35:
            for ln in b.lines:
                xs[round(ln.x0)] += 1
    if not xs:
        for b in blocks:
            for ln in b.lines:
                xs[round(ln.x0)] += 1
    if not xs:
        return 0.0
    # the margin is the leftmost start that is common, not a stray outdent
    total = sum(xs.values())
    for x in sorted(xs):
        if xs[x] >= max(2, 0.15 * total):
            return float(x)
    return float(min(xs))


def _page_right(blocks: list[M.Block], size: float) -> float:
    xs = Counter()
    for b in blocks:
        if b.kind in (M.TEXT, M.LIST) and abs(b.size - size) < 0.35:
            for ln in b.lines:
                xs[round(ln.x1)] += 1
    if not xs:
        return 1e9
    total = sum(xs.values())
    for x in sorted(xs, reverse=True):
        if xs[x] + xs.get(x - 1, 0) >= max(2, 0.15 * total):
            return float(x)
    return float(max(xs))


def assemble_section(
    sec: M.Section,
    ing: Ingested,
    fur: Furniture,
    profile: PdfProfile,
    st: Structure,
    joiner: Joiner,
    heading_levels: dict[tuple[str, float], int],
    stats: AssemblyStats,
    figures: dict[int, list] | None = None,
) -> list[M.Para]:
    out: list[M.Para] = []
    figures = figures or {}
    skip = st.opener_ids | st.note_ids  # titles, and notes lifted out of the chapter

    # dominant text size of this section
    sizes: Counter[float] = Counter()
    for pno in range(sec.start, sec.end + 1):
        for b in ing.pages[pno].blocks:
            if b.kind in (M.TEXT, M.LIST) and b.id not in skip:
                sizes[b.size] += sum(len(ln.text) for ln in b.lines)
    sec_size = sizes.most_common(1)[0][0] if sizes else profile.body_size
    styles: Counter[tuple[str, float]] = Counter()
    for pno in range(sec.start, sec.end + 1):
        for b in ing.pages[pno].blocks:
            if b.id not in skip:
                for ln in b.lines:
                    styles[ln.dominant()] += len(ln.text)
    sec_style = styles.most_common(1)[0][0] if styles else (profile.body_font, profile.body_size)
    line_per_para = sec.role == M.INDEX

    pending_breaks: list[str] = []  # labels of pages that produced no text yet
    last_text: M.Para | None = None  # last paragraph, if it closed the previous page
    last_block: M.Block | None = None

    for pno in range(sec.start, sec.end + 1):
        pg = ing.pages[pno]
        blocks = [b for b in pg.blocks if b.id not in skip]
        label = fur.labels[pno] if pno < len(fur.labels) else ""
        if label:
            pending_breaks.append(label)
        left = _page_left(blocks, sec_size)
        right = _page_right(blocks, sec_size)
        page_items: list[tuple[float, M.Para]] = []
        figs = sorted(figures.get(pno, []), key=lambda f: f.bbox[1])
        covered = [f.bbox for f in figs if getattr(f, "swallow_text", False)]

        first_text_done = False
        if pg.ocr:
            column = _ocr_column(blocks)
            for b in blocks:
                for para in ocr_block_paras(b, sec, column, pg.width, joiner, stats):
                    if (
                        not first_text_done
                        and para.kind == M.P_PARA
                        and last_text is not None
                        and continues_sentence(last_text, para.text)
                    ):
                        join_across_page(last_text, para.runs, joiner, pending_breaks, stats)
                        pending_breaks = []
                        last_text.block_ids.append(b.id)
                    else:
                        page_items.append((para.y0, para))
                    if para.kind != M.P_CAPTION:
                        first_text_done = True
            blocks_iter: list[M.Block] = []
        else:
            blocks_iter = blocks
        for b in blocks_iter:
            if not b.lines:
                continue
            if covered:
                host = next((f for f in figs if f.swallow_text and _inside(b.bbox, f.bbox)), None)
                if host is not None:
                    # text drawn inside a figure or table that is kept as an image
                    host.para.runs.extend(swallowed_markers(b))
                    continue
            style = _style_of(b)
            text = b.text.strip()
            short = len(b.lines) <= 3 and len(text) <= 200
            is_heading = b.kind == M.HEADING
            is_caption = b.kind == M.CAPTION or (short and bool(_CAPTION_LEAD.match(text)))
            if is_caption:
                is_heading = False
            elif is_heading and style == sec_style and not text.isupper():
                # set exactly like the running text: Marker mistook a short
                # paragraph for a heading
                is_heading = False
                stats.demoted_headings += 1
            elif is_heading and b.size < profile.body_size - 1.5 and style not in heading_levels:
                is_heading = False
                stats.demoted_headings += 1
            if is_heading and not short:
                is_heading = False
                stats.demoted_headings += 1
            elif (
                not is_heading
                and not is_caption
                and b.kind == M.TEXT
                and style in heading_levels
                and len(b.lines) <= 2
                and len(text) <= 150
                and not _TERMINAL.search(text)
            ):
                is_heading = True
                stats.promoted_headings += 1

            if is_heading and sec.title == "Title Page":
                is_heading = False  # display type on a title page is not a heading

            if is_heading:
                runs = tidy(lines_to_runs(b.lines, joiner))
                for r in runs:
                    r.bold = False
                    if r.smallcaps and r.kind == M.R_TEXT:
                        # Small capitals are capital letterforms that the text
                        # layer reports as lower case. A heading also appears
                        # in the table of contents, where no stylesheet can
                        # restore them, so it is written in capitals.
                        r.text = r.text.upper()
                        r.smallcaps = False
                para = M.Para(
                    M.P_HEADING,
                    runs,
                    level=heading_levels.get(style, 2),
                    page=pno,
                    block_ids=[b.id],
                    size=b.size,
                    x0=b.bbox[0],
                    y0=b.bbox[1],
                )
                page_items.append((b.bbox[1], para))
                stats.headings += 1
                first_text_done = True
                last_text = None
                continue

            groups = [[ln] for ln in b.lines] if line_per_para else split_block(b)
            for gi, lines in enumerate(groups):
                x0 = min(ln.x0 for ln in lines)
                size = _lines_size(lines)
                kind = M.P_CAPTION if is_caption else M.P_PARA
                para = M.Para(
                    kind,
                    [],
                    page=pno,
                    block_ids=[b.id],
                    size=size,
                    x0=x0,
                    y0=lines[0].y0,
                    inset=x0 - left,
                )
                first_x = lines[0].x0
                half_em = 0.5 * max(size, 6)
                rest_left = min((ln.x0 for ln in lines[1:]), default=left)
                para.indent = first_x - min(rest_left, left + 0.01) > half_em
                if len(lines) > 1:
                    para.cont_inset = rest_left - left
                # Does the first line start flush, as a continuation would?
                # Judged against the paragraph's own later lines, or for a
                # single line against where the previous page's text ran.
                if len(lines) > 1:
                    flush = first_x - rest_left <= half_em
                    here_inset = rest_left - left
                else:
                    prev_inset = (last_text.cont_inset or 0.0) if last_text is not None else 0.0
                    flush = abs((first_x - left) - prev_inset) <= half_em
                    here_inset = first_x - left

                # does this paragraph continue the one that closed the last page?
                joined = False
                if (
                    not first_text_done
                    and gi == 0
                    and kind == M.P_PARA
                    and last_text is not None
                    and last_block is not None
                    and not line_per_para
                    and abs(size - last_text.size) < 0.35
                    and flush
                    # a quotation continues only into text set at the same
                    # inset, and running text never continues into one
                    and (
                        last_text.cont_inset is None
                        or abs(here_inset - last_text.cont_inset) <= half_em
                    )
                    and (last_block.continues or not ends_sentence(last_text))
                ):
                    join_across_page(
                        last_text, lines_to_runs(lines, joiner), joiner, pending_breaks, stats
                    )
                    pending_breaks = []
                    if last_text.cont_inset is None:
                        last_text.cont_inset = here_inset
                    joined = True
                if kind != M.P_CAPTION:
                    first_text_done = (
                        True  # a caption at the head of a page does not end the paragraph before it
                    )
                if joined:
                    continue
                para.runs = lines_to_runs(lines, joiner)
                if kind == M.P_PARA and not line_per_para and sec.role not in (M.BIBLIO,):
                    em = max(sec_size, 6)
                    all_inset = para.inset >= 0.75 * em
                    smaller = size <= sec_size - 0.4
                    right_inset = right - max(ln.x1 for ln in lines) >= 0.6 * em
                    deep = para.inset >= 1.8 * em  # well past a first-line indent
                    if all_inset and (smaller or deep or (right_inset and len(lines) >= 2)):
                        para.kind = M.P_QUOTE
                        stats.quotes += 1
                if line_per_para:
                    para.cls = "ix1" if para.inset > 0.6 * max(size, 6) else "ix0"
                page_items.append((lines[0].y0, para))
                stats.paragraphs += 1

        for f in figs:
            page_items.append((f.bbox[1], f.para))

        # Figures float to their vertical position among the page's blocks.
        ordered: list[M.Para] = []
        text_items = [(y, p) for y, p in page_items if p.kind != M.P_FIGURE]
        fig_items = sorted(
            ((y, p) for y, p in page_items if p.kind == M.P_FIGURE), key=lambda t: t[0]
        )
        for y, p in text_items:
            while fig_items and fig_items[0][0] < y:
                ordered.append(fig_items.pop(0)[1])
            ordered.append(p)
        ordered.extend(p for _, p in fig_items)

        if ordered and pending_breaks:
            target = ordered[0]
            marks = [M.Run(kind=M.R_PAGEBREAK, ref=lab) for lab in pending_breaks]
            stats.page_breaks += len(marks)
            if target.kind == M.P_FIGURE:
                holder = M.Para(M.P_PARA, marks, page=pno, cls="pagebreak-only")
                ordered.insert(0, holder)
            else:
                target.runs[:0] = marks
            pending_breaks = []
        out.extend(ordered)

        # remember the paragraph that closed this page
        last_text, last_block = None, None
        tail_blocks = [b for b in blocks if b.lines and b.kind not in (M.CAPTION,)]
        if tail_blocks and not line_per_para:
            tb = tail_blocks[-1]
            for p in reversed(out):
                if p.kind in (M.P_PARA, M.P_QUOTE) and tb.id in p.block_ids:
                    last_text, last_block = p, tb
                    break
                if p.kind in (M.P_FIGURE, M.P_CAPTION):
                    continue
                break

    if pending_breaks and out:
        # trailing pages without text: anchor them at the end
        tail = M.Para(
            M.P_PARA,
            [M.Run(kind=M.R_PAGEBREAK, ref=lab) for lab in pending_breaks],
            page=sec.end,
            cls="pagebreak-only",
        )
        stats.page_breaks += len(pending_breaks)
        out.append(tail)

    for p in out:
        p.runs = tidy(p.runs)
        if p.runs and all(r.bold for r in p.runs if r.kind == M.R_TEXT and r.text.strip()):
            for r in p.runs:
                r.bold = False
    return [p for p in out if p.runs or p.kind == M.P_FIGURE]


def join_across_page(
    last_text: M.Para, nxt: list[M.Run], joiner: Joiner, labels: list[str], stats: AssemblyStats
) -> None:
    """Continue ``last_text`` with the runs that open the next page.

    The page markers in ``labels`` go where the page turned.
    """
    runs = last_text.runs
    while runs and runs[-1].kind == M.R_TEXT and not runs[-1].cand and not runs[-1].text.strip():
        runs.pop()
    glue = ""
    if runs and runs[-1].kind == M.R_TEXT and not runs[-1].cand:
        before = runs[-1].text
        after = joiner.join(before, _first_text(nxt))
        if after.endswith(" ") and not before.endswith(" "):
            runs[-1].text, glue = after.rstrip(" "), " "
        else:
            runs[-1].text = after
    else:
        glue = " "
    if nxt and nxt[0].kind == M.R_TEXT and not nxt[0].cand:
        nxt[0].text = nxt[0].text.lstrip()
    # The page break sits where the page turned. If it turned inside a
    # hyphenated word, the marker goes after that word rather than in the
    # middle of it.
    mid_word = (
        not glue
        and runs
        and runs[-1].kind == M.R_TEXT
        and runs[-1].text[-1:].isalpha()
        and nxt
        and nxt[0].kind == M.R_TEXT
        and not nxt[0].cand
        and nxt[0].text[:1].isalpha()
    )
    if mid_word:
        head = re.match(r"[^\s—–]+", nxt[0].text).group(0)
        first = nxt[0]
        runs.append(M.Run(head, italic=first.italic, bold=first.bold, smallcaps=first.smallcaps))
        first.text = first.text[len(head) :]
    for lab in labels:
        runs.append(M.Run(kind=M.R_PAGEBREAK, ref=lab))
        stats.page_breaks += 1
    if glue:
        runs.append(M.Run(glue))
    runs.extend(nxt)
    stats.page_joins += 1


# ---- scanned pages -----------------------------------------------------------------

_OPENS_LOWER = re.compile(r"^[^A-Za-zÀ-ɏ0-9]*[a-zà-ɏ]")


def _ocr_column(blocks: list[M.Block]) -> tuple[float, float]:
    """Left and right edge of the text column on a scanned page.

    Taken from the fullest paragraphs: a short block may be a quotation, a
    heading or the last line of a chapter.
    """
    texts = [b for b in blocks if b.lines and b.kind in (M.TEXT, M.LIST, M.OTHER)]
    if not texts:
        return 0.0, 1e9
    long = [b for b in texts if sum(len(ln.text) for ln in b.lines) >= 300] or texts
    return min(b.bbox[0] for b in long), max(b.bbox[2] for b in long)


def continues_sentence(prev: M.Para, nxt_text: str) -> bool:
    """Is the text that opens a page the rest of the paragraph before it?

    Without line geometry the words decide: the first half lacks a full
    stop, or was cut at a hyphen, and the second half does not start a new
    sentence.
    """
    text = prev.plain.rstrip()
    if len(text) < 40 or ends_sentence(prev) or text.endswith(":"):
        return False
    return bool(_OPENS_LOWER.match(nxt_text)) or text.endswith(("-", ",", ";"))


def ocr_block_paras(
    b: M.Block,
    sec: M.Section,
    column: tuple[float, float],
    page_width: float,
    joiner: Joiner,
    stats: AssemblyStats,
) -> list[M.Para]:
    """Paragraphs of one block of a scanned page.

    Font data does not exist here. Marker's label says what is a heading or
    a caption, and how far the block is inset from the column says what is a
    quotation. A paragraph that arrived in several lines is verse.
    """
    groups: list[list[M.Line]] = []
    for ln in b.lines:
        if ln.starts_para or not groups:
            groups.append([ln])
        else:
            groups[-1].append(ln)

    em = page_width / 36.0  # about one em of body type on a book page
    inset_left = b.bbox[0] - column[0]
    inset_right = column[1] - b.bbox[2]
    out: list[M.Para] = []
    for lines in groups:
        base = dict(page=b.page, block_ids=[b.id], size=lines[0].size, x0=b.bbox[0], y0=lines[0].y0)
        if b.kind == M.HEADING and sec.title != "Title Page":
            runs = lines_to_runs(lines, joiner)
            for r in runs:
                r.bold = False
            out.append(M.Para(M.P_HEADING, runs, level=min(max(b.level, 2), 4), **base))
            stats.headings += 1
            continue
        if b.kind == M.CAPTION:
            out.append(M.Para(M.P_CAPTION, lines_to_runs(lines, joiner), **base))
            continue
        if sec.role == M.INDEX:
            for ln in lines:
                out.append(M.Para(M.P_PARA, line_runs(ln), cls="ix0", **base))
                stats.paragraphs += 1
            continue
        if len(lines) > 1:
            # the line breaks are part of the text
            runs: list[M.Run] = []
            for i, ln in enumerate(lines):
                if i:
                    runs.append(M.Run(kind=M.R_BREAK))
                runs.extend(line_runs(ln))
            out.append(M.Para(M.P_VERSE, runs, inset=inset_left, **base))
            stats.verse += 1
            stats.paragraphs += 1
            continue
        para = M.Para(M.P_PARA, line_runs(lines[0]), inset=inset_left, indent=True, **base)
        deep = inset_left >= 2.2 * em
        both = inset_left >= 1.2 * em and inset_right >= 0.6 * em
        if sec.role != M.BIBLIO and len(para.text) >= 60 and (deep or both):
            para.kind = M.P_QUOTE
            stats.quotes += 1
        out.append(para)
        stats.paragraphs += 1
    return out


def _lines_size(lines: list[M.Line]) -> float:
    c: Counter[float] = Counter()
    for ln in lines:
        for s in ln.spans:
            c[round(s.size, 1)] += len(s.text.strip())
    return c.most_common(1)[0][0] if c else 0.0


def _inside(inner: M.BBox, outer: M.BBox) -> bool:
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] - 2 <= cx <= outer[2] + 2 and outer[1] - 2 <= cy <= outer[3] + 2
