"""Text-layer extraction with PyMuPDF.

Text and typography come from here rather than from Marker's block HTML. The
Phase 0 audit found that Marker's text path rewrites characters (curly quotes
become straight, a dash at a line end can vanish) and drops superscript
information; the PDF text layer read directly is exact.

Each page is read twice. Tagged PDFs attach replacement text ("ActualText")
to parts of the page. Publishers use it two ways that matter here:

* to mark hyphens: a line-break hyphen becomes U+00AD, which tells the
  paragraph joiner exactly which hyphens to remove;
* to give a figure its alt text. A badly scoped alt-text tag can cover a
  page's whole text block, and an extractor that honours it returns the alt
  text *instead of* the printed words.

So the printed glyphs are the ground truth for what is on the page, and the
tagged reading is used line by line only where it says the same thing.
"""

from __future__ import annotations

import pymupdf

from m2e.model import BBox, Line, Span

_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
_IGNORE_ACTUALTEXT = getattr(pymupdf, "TEXT_IGNORE_ACTUALTEXT", 0)
_HYPHENISH = str.maketrans("", "", "-\u00ad\u2010\u2011 \t\u00a0")


def _ink_bbox(spans: list[Span], fallback: BBox) -> BBox:
    """Bounding box of the spans that carry ink, ignoring edge whitespace."""
    inked = [s for s in spans if s.text.strip()]
    if not inked:
        return fallback
    return (
        min(s.bbox[0] for s in inked),
        min(s.bbox[1] for s in inked),
        max(s.bbox[2] for s in inked),
        max(s.bbox[3] for s in inked),
    )


def _extract(page: pymupdf.Page, flags: int) -> list[Line]:
    out: list[Line] = []
    pno = page.number
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            dx, dy = line.get("dir", (1.0, 0.0))
            if abs(dy) > 0.1 or dx < 0.9:
                continue  # rotated text: figure labels, spine text
            spans = [
                Span(
                    text=s["text"],
                    font=s["font"],
                    size=float(s["size"]),
                    flags=int(s["flags"]),
                    bbox=tuple(s["bbox"]),
                    baseline=float(s["origin"][1]),
                )
                for s in line["spans"]
                if s["text"]
            ]
            if not spans or not "".join(s.text for s in spans).strip():
                continue
            out.append(Line(page=pno, bbox=_ink_bbox(spans, tuple(line["bbox"])), spans=spans))
    return out


def _iou(a: BBox, b: BBox) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def page_lines(page: pymupdf.Page) -> tuple[list[Line], int]:
    """Horizontal text lines on a page, and how many the tagging had hidden."""
    tagged = _extract(page, _FLAGS)
    if not _IGNORE_ACTUALTEXT:
        return tagged, 0
    printed = _extract(page, _FLAGS | _IGNORE_ACTUALTEXT)
    if [ln.text for ln in printed] == [ln.text for ln in tagged]:
        return tagged, 0

    out: list[Line] = []
    hidden = 0
    for ln in printed:
        best, best_iou = None, 0.0
        for cand in tagged:
            if cand.y1 < ln.y0 - 2 or cand.y0 > ln.y1 + 2:
                continue
            v = _iou(ln.bbox, cand.bbox)
            if v > best_iou:
                best, best_iou = cand, v
        if best is not None and best_iou >= 0.6:
            a = best.text.translate(_HYPHENISH)
            b = ln.text.translate(_HYPHENISH)
            if a == b or (b and 0.7 <= len(a) / len(b) <= 1.4):
                out.append(best)  # same words; the tagged reading knows the hyphens
                continue
        ln.loose = True
        hidden += 1
        out.append(ln)
    return out, hidden


def merge_visual_lines(lines: list[Line]) -> list[Line]:
    """Merge fragments that sit on the same visual line.

    PyMuPDF starts a new line at a wide gap (a tab, a note number set off
    from its text). Fragments whose vertical extents mostly overlap are one
    printed line.
    """
    if not lines:
        return []
    ordered = sorted(lines, key=lambda ln: (ln.yc, ln.x0))
    rows: list[list[Line]] = []
    for ln in ordered:
        placed = False
        for row in reversed(rows[-3:]):
            ref = row[0]
            top, bottom = max(ref.y0, ln.y0), min(ref.y1, ln.y1)
            overlap = bottom - top
            smaller = min(ref.y1 - ref.y0, ln.y1 - ln.y0)
            if smaller > 0 and overlap / smaller >= 0.6:
                # do not merge fragments that overlap horizontally: those are
                # stacked text, not one line
                if all(ln.x0 >= other.x1 - 1 or ln.x1 <= other.x0 + 1 for other in row):
                    row.append(ln)
                    placed = True
                    break
        if not placed:
            rows.append([ln])
    merged: list[Line] = []
    for row in rows:
        row.sort(key=lambda ln: ln.x0)
        if len(row) == 1:
            merged.append(row[0])
            continue
        spans: list[Span] = []
        for i, part in enumerate(row):
            if i and spans and not spans[-1].text.endswith((" ", "\t")):
                last = spans[-1]
                # keep a separator where the PDF had a gap
                spans.append(
                    Span(" ", last.font, last.size, last.flags & ~1, last.bbox, last.baseline)
                )
            spans.extend(part.spans)
        bbox = (
            min(p.x0 for p in row),
            min(p.y0 for p in row),
            max(p.x1 for p in row),
            max(p.y1 for p in row),
        )
        merged.append(
            Line(page=row[0].page, bbox=bbox, spans=spans, loose=any(p.loose for p in row))
        )
    merged.sort(key=lambda ln: (ln.y0, ln.x0))
    return merged
