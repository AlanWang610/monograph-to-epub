"""Page furniture: running heads and feet, folios, printed page numbers.

Finds the vertical bands where running heads and feet sit, reads the printed
page number from them, then removes those lines from the block stream.

Printed numbers come from the PDF's page labels when it has them, otherwise
from the folios, extended across pages that carry none (chapter openers).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from m2e import model as M
from m2e.probe import PdfProfile
from m2e.stage2.ingest import Ingested

_ARABIC_EDGE = re.compile(r"^\s*(\d{1,4})(?!\d)|(?<!\d)(\d{1,4})\s*$")
_ROMAN = re.compile(r"^[ivxlcdm]{1,8}$", re.I)
_SEP = re.compile(r"[\s•·|—–-]+")


def roman_to_int(s: str) -> int | None:
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    s = s.lower()
    if not s or any(ch not in vals for ch in s):
        return None
    total = 0
    for i, ch in enumerate(s):
        v = vals[ch]
        if i + 1 < len(s) and vals[s[i + 1]] > v:
            total -= v
        else:
            total += v
    return total if int_to_roman(total) == s else None


def int_to_roman(n: int) -> str:
    if n <= 0:
        return ""
    out = []
    for v, sym in (
        (1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"),
        (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i"),
    ):  # fmt: skip
        while n >= v:
            out.append(sym)
            n -= v
    return "".join(out)


def folio_of(text: str) -> tuple[str, int] | None:
    """A page number at either edge of a furniture line: ('arabic'|'roman', n)."""
    t = text.strip()
    if not t:
        return None
    m = _ARABIC_EDGE.search(t)
    if m:
        return ("arabic", int(m.group(1) or m.group(2)))
    tokens = [x for x in _SEP.split(t) if x]
    for tok in (tokens[0], tokens[-1]) if tokens else ():
        if _ROMAN.match(tok) and (len(tokens) == 1 or tok.islower()):
            v = roman_to_int(tok)
            if v:
                return ("roman", v)
    return None


@dataclass
class Furniture:
    labels: list[str]  # printed page label per PDF page
    label_source: str  # "pdf-labels" | "folios" | "none"
    header_y: float | None = None
    footer_y: float | None = None
    body_top: float = 0.0
    body_bottom: float = 0.0
    removed_lines: int = 0
    stamps: int = 0  # lines repeated at one spot on most pages: download stamps
    filled_labels: int = 0  # pages numbered from their neighbours, not from their own folio
    running_heads: dict[int, str] = field(default_factory=dict)  # page -> head text
    folios: dict[int, tuple[str, int]] = field(default_factory=dict)
    label_conflicts: int = 0


def _band(values: list[float], pages: int, min_share: float = 0.3) -> float | None:
    if not values:
        return None
    c = Counter(round(v) for v in values)
    y, n = c.most_common(1)[0]
    n += c.get(y - 1, 0) + c.get(y + 1, 0)
    return float(y) if n >= min_share * pages else None


def _stamp_lines(ing: Ingested) -> set[int]:
    """Lines printed at the same spot, with the same words, on most pages.

    A platform stamps every page it serves ("Downloaded from ... on ...").
    Digits are masked so that a date or a counter in the stamp does not hide
    the repetition.
    """
    seen: dict[tuple, list[M.Line]] = {}
    pages_with_text = 0
    for pg in ing.pages:
        keys = set()
        for b in pg.blocks:
            for ln in b.lines:
                text = re.sub(r"[0-9]+", "#", " ".join(ln.text.split()).lower())
                if len(text) < 12:
                    continue
                key = (text, round(ln.yc / 4), round(ln.x0 / 6))
                if key not in keys:
                    keys.add(key)
                    seen.setdefault(key, []).append(ln)
        pages_with_text += bool(keys)
    need = max(5, 0.5 * pages_with_text)
    out: set[int] = set()
    for lines in seen.values():
        if len(lines) < need:
            continue
        # A running head with the page number in it also repeats, but its
        # number changes from page to page. A stamp's date does not.
        numbers = [f[1] for f in (folio_of(ln.text) for ln in lines) if f]
        if len(set(numbers)) > 0.5 * len(lines):
            continue
        out.update(id(ln) for ln in lines)
    return out


def detect_furniture(
    ing: Ingested, profile: PdfProfile, segments: list[tuple[int, int]] | None = None
) -> Furniture:
    """Find and remove page furniture, and settle each page's printed number.

    ``segments`` are the page ranges of the parts of a book that arrived in
    parts. Printed numbers are then worked out part by part, because pages
    missing between parts shift the count.
    """
    pages = [pg for pg in ing.pages if pg.lines]
    n_pages = max(len(pages), 1)
    stamps = _stamp_lines(ing)

    # A line is "marked" if Marker called its block a page header or footer.
    marked: set[int] = set()
    for b in ing.blocks():
        if b.kind in (M.HEADER, M.FOOTER):
            for ln in b.lines:
                marked.add(id(ln))
    line_block: dict[int, M.Block] = {}
    for b in ing.blocks():
        for ln in b.lines:
            line_block[id(ln)] = b

    def all_lines(pg):
        return [ln for b in pg.blocks for ln in b.lines]

    tops, bottoms = [], []
    clear: dict[int, float] = {}  # white space between an edge line and the text next to it
    for pg in pages:
        lines = sorted((ln for ln in all_lines(pg) if id(ln) not in stamps), key=lambda ln: ln.yc)
        if not lines:
            continue
        top, bot = lines[0], lines[-1]
        tops.append(top)
        bottoms.append(bot)
        inner_top = [ln for ln in lines if ln.y0 > top.yc]
        inner_bot = [ln for ln in lines if ln.y1 < bot.yc]
        clear[id(top)] = (min(ln.y0 for ln in inner_top) - top.y1) if inner_top else 1e9
        clear.setdefault(id(bot), (bot.y0 - max(ln.y1 for ln in inner_bot)) if inner_bot else 1e9)

    def furniture_band(cands: list[M.Line]) -> float | None:
        y = _band([ln.yc for ln in cands], n_pages)
        if y is None:
            return None
        at = [ln for ln in cands if abs(ln.yc - y) <= 2.5]
        if not at:
            return None
        marker_share = sum(1 for ln in at if id(ln) in marked) / len(at)
        folio_share = sum(1 for ln in at if folio_of(ln.text)) / len(at)
        # A footnote also opens with a number, and where each page closes on
        # a one-line footnote those lines share a height and stand clear of
        # the text, as a running foot does. Marker's label tells them apart,
        # and so does a number set as a raised figure.
        notes = sum(
            1 for ln in at if line_block[id(ln)].kind == M.FOOTNOTE or _opens_raised(ln)
        ) / len(at)
        if notes >= 0.5:
            return None
        if marker_share < 0.5 and folio_share >= 0.6:
            # A running head or foot stands clear of the text block. The last
            # line of a full page sits at the same height on every page too,
            # and may end in a note number, but it is set tight to the text.
            gaps = sorted(clear[id(ln)] / max(ln.y1 - ln.y0, 1.0) for ln in at)
            if gaps[len(gaps) // 2] < 0.6:
                return None
        return y if (marker_share >= 0.5 or folio_share >= 0.6) else None

    header_y = furniture_band(tops)
    footer_y = furniture_band(bottoms)

    def in_band(ln: M.Line) -> bool:
        return (header_y is not None and abs(ln.yc - header_y) <= 3) or (
            footer_y is not None and abs(ln.yc - footer_y) <= 3
        )

    # Vertical extent of the text block proper, from pages once bands are
    # excluded.
    first_y, last_y = [], []
    for pg in pages:
        body = [ln for ln in all_lines(pg) if not in_band(ln) and id(ln) not in stamps]
        if len(body) >= 8:
            first_y.append(min(ln.y0 for ln in body))
            last_y.append(max(ln.y1 for ln in body))
    body_top = Counter(round(v) for v in first_y).most_common(1)[0][0] if first_y else 0.0
    body_bottom = Counter(round(v) for v in last_y).most_common(1)[0][0] if last_y else 1e9

    fur = Furniture(
        labels=[""] * len(ing.pages),
        label_source="none",
        header_y=header_y,
        footer_y=footer_y,
        body_top=float(body_top),
        body_bottom=float(body_bottom),
    )

    for pg in ing.pages:
        doomed: set[int] = set()
        for ln in all_lines(pg):
            if id(ln) in stamps:
                doomed.add(id(ln))  # a stamp carries no page number or running head
                fur.stamps += 1
                continue
            outside = ln.y1 < body_top - 2 or ln.y0 > body_bottom + 2
            is_fur = False
            if in_band(ln):
                is_fur = True
            elif outside and (id(ln) in marked or _is_bare_folio(ln.text)):
                is_fur = True
            elif pg.ocr and id(ln) in marked:
                # A scanned page has too few lines to measure its text block,
                # and the vision model reads the whole page when it labels a
                # running head, so its label is taken as it stands.
                is_fur = True
            if not is_fur:
                continue
            doomed.add(id(ln))
            f = folio_of(ln.text)
            # A number standing alone is the page number. One read off the
            # edge of a running head may be a year in a title.
            if f and (pg.index not in fur.folios or _is_bare_folio(ln.text)):
                fur.folios[pg.index] = f
            # a page number alone, arabic or roman, is not a running head
            head = "" if _is_bare_folio(ln.text) else _strip_folio(ln.text)
            if head and pg.index not in fur.running_heads:
                fur.running_heads[pg.index] = head
        if not doomed:
            continue
        fur.removed_lines += len(doomed)
        kept: list[M.Block] = []
        for b in pg.blocks:
            b.lines = [ln for ln in b.lines if id(ln) not in doomed]
            if b.lines or b.kind in (M.FIGURE, M.TABLE):
                if b.kind in (M.HEADER, M.FOOTER):
                    b.kind = M.TEXT  # Marker mislabelled body text
                kept.append(b)
        pg.blocks = kept

    # Anything Marker still calls a header or footer survived the geometry
    # test, so it is body content (a caption under a full-page figure).
    for b in ing.blocks():
        if b.kind in (M.HEADER, M.FOOTER):
            b.kind = M.TEXT

    _assign_labels(fur, profile, len(ing.pages), segments)
    return fur


def _opens_raised(ln: M.Line) -> bool:
    """The line opens with a small raised figure, as a footnote does."""
    spans = [s for s in ln.spans if s.text.strip()]
    if len(spans) < 2 or not spans[0].text.strip().isdigit():
        return False
    first, nxt = spans[0], spans[1]
    return first.sup or (first.size <= 0.82 * nxt.size and first.baseline < nxt.baseline - 0.8)


def _is_bare_folio(text: str) -> bool:
    t = text.strip()
    if re.fullmatch(r"\d{1,4}", t):
        return True
    # all in one case: "xiv", or "I" where OCR misread a 1
    return bool(_ROMAN.match(t)) and (t.islower() or t.isupper()) and roman_to_int(t) is not None


def _strip_folio(text: str) -> str:
    """The running head without its page number (one edge only)."""
    t = text.strip()
    lead = re.sub(r"^\s*\d{1,4}(?!\d)", "", t)
    if lead != t:
        t = lead
    else:
        t = re.sub(r"(?<!\d)\d{1,4}\s*$", "", t)
    return re.sub(r"\s+", " ", t).strip(" •·|")


def _label_segment(fur: Furniture, first: int, last: int) -> bool:
    """Number the pages of one part from its own folios."""
    done = False
    span = last - first + 1
    arabic = {p: v for p, (k, v) in fur.folios.items() if k == "arabic" and first <= p <= last}
    if arabic:
        offsets = Counter(p - v for p, v in arabic.items())
        offset, count = offsets.most_common(1)[0]
        if count >= 2 or len(offsets) == 1 or span <= 3:
            fur.label_conflicts += len(arabic) - count
            for p in range(first, last + 1):
                if p - offset >= 1:
                    fur.labels[p] = str(p - offset)
                    fur.filled_labels += p not in arabic
                    done = True
    roman = {p: v for p, (k, v) in fur.folios.items() if k == "roman" and first <= p <= last}
    if roman:
        offset = Counter(p - v for p, v in roman.items()).most_common(1)[0][0]
        for p in range(first, last + 1):
            if not fur.labels[p] and p - offset >= 1:
                fur.labels[p] = int_to_roman(p - offset)
                done = True
    return done


def _assign_labels(
    fur: Furniture, profile: PdfProfile, n: int, segments: list[tuple[int, int]] | None = None
) -> None:
    if profile.has_page_labels:
        fur.labels = list(profile.page_labels)
        fur.label_source = "pdf-labels"
        for pno, (kind, val) in fur.folios.items():
            if kind == "arabic" and fur.labels[pno].isdigit() and int(fur.labels[pno]) != val:
                fur.label_conflicts += 1
        # An opener prints no number, and a labelling service leaves it
        # blank. It is the page before the next numbered one, so count back,
        # stopping short of a number the pages before it already use.
        before = 0
        i = 0
        while i < n:
            if fur.labels[i].isdigit():
                before = int(fur.labels[i])
                i += 1
                continue
            j = i
            while j < n and not fur.labels[j]:
                j += 1
            if j < n and fur.labels[j].isdigit():
                value = int(fur.labels[j])
                # numbering that starts over begins a new book: back to page 1
                floor = before if value > before else 0
                for k in range(j - 1, i - 1, -1):
                    value -= 1
                    if value < 1 or value <= floor:
                        break
                    fur.labels[k] = str(value)
                    fur.filled_labels += 1
            i = max(j, i + 1)
        # Labels made by a scanning service often start at page 1 and leave
        # the roman-numbered front matter blank. Its folios fill the gap.
        first_arabic = next((i for i, x in enumerate(fur.labels) if x.isdigit()), n)
        roman = {
            p: v
            for p, (k, v) in fur.folios.items()
            if k == "roman" and p < first_arabic and not fur.labels[p]
        }
        if len(roman) >= 2:
            offset, count = Counter(p - v for p, v in roman.items()).most_common(1)[0]
            if count >= 2:
                for p in range(first_arabic):
                    if not fur.labels[p] and p - offset >= 1:
                        fur.labels[p] = int_to_roman(p - offset)
                        fur.filled_labels += p not in roman
        return

    if segments and len(segments) > 1:
        labelled = [_label_segment(fur, a, b) for a, b in segments]
        if any(labelled):
            fur.label_source = "folios"
        return

    arabic = {p: v for p, (k, v) in fur.folios.items() if k == "arabic"}
    roman = {p: v for p, (k, v) in fur.folios.items() if k == "roman"}
    if not arabic:
        return
    fur.label_source = "folios"

    # Folios read from running heads can be wrong (a year in a head line).
    # Keep those agreeing with the commonest offset, then extend each page
    # from its nearest trusted neighbour so inserted plates shift later pages.
    offsets = Counter(p - v for p, v in arabic.items())
    common = {off for off, c in offsets.items() if c >= max(3, 0.05 * len(arabic))}
    trusted = {p: v for p, v in arabic.items() if (p - v) in common}
    if not trusted:
        best = offsets.most_common(1)[0][0]
        trusted = {p: v for p, v in arabic.items() if p - v == best}
    fur.label_conflicts = len(arabic) - len(trusted)
    anchors = sorted(trusted)
    first_arabic_page = anchors[0] - (trusted[anchors[0]] - 1)

    # Unnumbered pages are chapter openers and part titles. Where blank pages
    # were dropped from the PDF the count between two folios does not add up;
    # an opener sits just before the next numbered page, so count back from
    # the next folio, and forward only after the last one.
    for pno in range(n):
        if pno < first_arabic_page:
            continue
        nxt = [a for a in anchors if a >= pno]
        if nxt:
            ref = nxt[0]
            value = trusted[ref] - (ref - pno)
        else:
            ref = anchors[-1]
            value = trusted[ref] + (pno - ref)
        if value >= 1:
            fur.labels[pno] = str(value)
            fur.filled_labels += pno not in trusted

    if roman:
        roffsets = Counter(p - v for p, v in roman.items())
        roff = roffsets.most_common(1)[0][0]
        for pno in range(0, max(first_arabic_page, 0)):
            v = pno - roff
            if v >= 1:
                fur.labels[pno] = int_to_roman(v)
