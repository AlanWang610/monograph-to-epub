"""Text-layer extraction with PyMuPDF.

Text and typography come from here rather than from Marker's block HTML. The
Phase 0 audit found that Marker's text path rewrites characters (curly quotes
become straight, a dash at a line end can vanish) and drops superscript
information; the PDF text layer read directly is exact.
"""

from __future__ import annotations

import pymupdf

from m2e.model import Line, Span

_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES


def page_lines(page: pymupdf.Page) -> list[Line]:
    """Horizontal text lines on a page, as PyMuPDF segments them."""
    out: list[Line] = []
    pno = page.number
    for block in page.get_text("dict", flags=_FLAGS)["blocks"]:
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
            out.append(Line(page=pno, bbox=tuple(line["bbox"]), spans=spans))
    return out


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
                spans.append(Span(" ", last.font, last.size, last.flags & ~1, last.bbox, last.baseline))
            spans.extend(part.spans)
        bbox = (
            min(p.x0 for p in row),
            min(p.y0 for p in row),
            max(p.x1 for p in row),
            max(p.y1 for p in row),
        )
        merged.append(Line(page=row[0].page, bbox=bbox, spans=spans))
    merged.sort(key=lambda ln: (ln.y0, ln.x0))
    return merged
