"""Ingest: one ordered block stream per book.

Marker supplies block boundaries, block types and reading order. On a
born-digital page each block is then filled with the PDF's own text lines
that fall inside its polygon. Lines that no Marker block claims become
blocks of their own, so no text is silently dropped.

On a scanned page there is no text layer to trust. The text of each block
is what Marker's OCR read, taken from the block's HTML.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import pymupdf

from m2e import model as M
from m2e.pdftext import merge_visual_lines, page_lines
from m2e.stage2.ocrtext import block_lines

_KIND = {
    "Text": M.TEXT,
    "TextInlineMath": M.TEXT,
    "SectionHeader": M.HEADING,
    "PageHeader": M.HEADER,
    "PageFooter": M.FOOTER,
    "Footnote": M.FOOTNOTE,
    "Caption": M.CAPTION,
    "Picture": M.FIGURE,
    "Figure": M.FIGURE,
    "Table": M.TABLE,
    "ListItem": M.LIST,
    "TableOfContents": M.TOC,
}
_GROUPS = {"FigureGroup", "PictureGroup", "TableGroup", "ListGroup"}
_RUNNING = {M.TEXT, M.LIST, M.FOOTNOTE}  # kinds Marker confuses for one another in running text
_HTAG = re.compile(r"<h([1-6])\b")


@dataclass
class PageData:
    index: int
    width: float
    height: float
    lines: list[M.Line] = field(default_factory=list)  # every text line on the page
    blocks: list[M.Block] = field(default_factory=list)
    orphan_lines: int = 0
    multi_column: bool = False
    ocr: bool = False  # the text came from OCR, not from the PDF's text layer


@dataclass
class Ingested:
    pages: list[PageData]
    orphan_lines: int = 0
    marker_blocks: int = 0
    hidden_lines: int = 0  # lines the PDF's tagging hid from normal extraction
    hidden_pages: list[int] = field(default_factory=list)
    shifted_pages: int = 0  # pages where Marker's coordinates had to be realigned
    ocr_pages: int = 0

    def blocks(self):
        for pg in self.pages:
            yield from pg.blocks


def _bbox_of(poly, shift: tuple[float, float] = (0.0, 0.0)) -> M.BBox:
    xs = [p[0] - shift[0] for p in poly]
    ys = [p[1] - shift[1] for p in poly]
    return (min(xs), min(ys), max(xs), max(ys))


def marker_shift(page: pymupdf.Page, node: dict) -> tuple[float, float]:
    """Offset of Marker's page coordinates from PyMuPDF's.

    The two agree unless the PDF's crop box reaches outside its media box.
    Marker then measures from the corner of the crop box, PyMuPDF from the
    corner of the part of it that lies on the media.
    """
    poly = node.get("polygon")
    if not poly:
        return 0.0, 0.0
    wm = max(p[0] for p in poly) - min(p[0] for p in poly)
    hm = max(p[1] for p in poly) - min(p[1] for p in poly)
    if abs(wm - page.rect.width) < 1 and abs(hm - page.rect.height) < 1:
        return 0.0, 0.0
    mb, cb = page.mediabox, page.cropbox
    # PyMuPDF reports the crop box with y measured down from the media box
    crop = (cb.x0, mb.y1 - cb.y1, cb.x1, mb.y1 - cb.y0)
    if abs((crop[2] - crop[0]) - wm) >= 1 or abs((crop[3] - crop[1]) - hm) >= 1:
        return 0.0, 0.0
    return max(crop[0], mb.x0) - crop[0], crop[3] - min(crop[3], mb.y1)


def _leaf_blocks(
    node: dict, page: int, out: list[M.Block], shift: tuple[float, float] = (0.0, 0.0)
) -> None:
    btype = node.get("block_type", "")
    children = node.get("children") or []
    if btype in _GROUPS and children:
        for child in children:
            _leaf_blocks(child, page, out, shift)
        return
    html = node.get("html") or ""
    level = 0
    if btype == "SectionHeader":
        m = _HTAG.search(html)
        level = int(m.group(1)) if m else 1
    out.append(
        M.Block(
            id=f"p{page}-{len(out)}",
            kind=_KIND.get(btype, M.OTHER),
            page=page,
            bbox=_bbox_of(node["polygon"], shift),
            marker_type=btype,
            level=level,
            continues="has-continuation" in html[:120],
            html=html,
        )
    )


def _overlap(a: M.BBox, b: M.BBox) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _assign(lines: list[M.Line], blocks: list[M.Block]) -> list[M.Line]:
    """Put each line in the block that covers most of it. Return the orphans."""
    orphans: list[M.Line] = []
    for ln in lines:
        area = max((ln.x1 - ln.x0) * (ln.y1 - ln.y0), 1e-6)
        best, best_cov = None, 0.0
        for b in blocks:
            grown = (b.bbox[0] - 2, b.bbox[1] - 2, b.bbox[2] + 2, b.bbox[3] + 2)
            cov = _overlap(ln.bbox, grown) / area
            if cov > best_cov:
                best, best_cov = b, cov
        if best is not None and best_cov >= 0.5:
            best.lines.append(ln)
        else:
            orphans.append(ln)
    return orphans


def _orphan_blocks(orphans: list[M.Line], page: int, start: int) -> list[M.Block]:
    """Group unclaimed lines that sit together into blocks."""
    out: list[M.Block] = []
    for ln in sorted(orphans, key=lambda x: (x.y0, x.x0)):
        if out:
            prev = out[-1]
            last = prev.lines[-1]
            gap = ln.y0 - last.y1
            if gap < 0.8 * max(last.y1 - last.y0, 1) and abs(ln.size - last.size) < 0.6:
                prev.lines.append(ln)
                prev.bbox = (
                    min(prev.bbox[0], ln.x0),
                    min(prev.bbox[1], ln.y0),
                    max(prev.bbox[2], ln.x1),
                    max(prev.bbox[3], ln.y1),
                )
                continue
        out.append(
            M.Block(
                id=f"p{page}-o{start + len(out)}",
                kind=M.TEXT,
                page=page,
                bbox=ln.bbox,
                lines=[ln],
                marker_type="Orphan",
            )
        )
    return out


def ingest(marker_json: dict, doc: pymupdf.Document, ocr_pages: set[int] | None = None) -> Ingested:
    """Build the block stream. ``ocr_pages`` are the pages whose text is OCR."""
    ocr_pages = ocr_pages or set()
    by_page: dict[int, dict] = {}
    for node in marker_json.get("children", []):
        try:
            idx = int(node["id"].split("/")[2])
        except (KeyError, IndexError, ValueError):
            continue
        by_page[idx] = node

    result = Ingested(pages=[])
    for pno in range(doc.page_count):
        page = doc[pno]
        pd = PageData(index=pno, width=page.rect.width, height=page.rect.height)
        blocks: list[M.Block] = []
        node = by_page.get(pno) or {}
        shift = marker_shift(page, node)
        if shift != (0.0, 0.0):
            result.shifted_pages += 1
        for child in node.get("children") or []:
            _leaf_blocks(child, pno, blocks, shift)
        result.marker_blocks += len(blocks)

        if pno in ocr_pages:
            # Marker's blocks, in Marker's order, with the text its OCR read.
            # A table keeps no text: it is cropped from the page as an image.
            pd.ocr = True
            result.ocr_pages += 1
            for b in blocks:
                if b.kind not in (M.FIGURE, M.TABLE):
                    b.lines = block_lines(b)
            pd.blocks = [b for b in blocks if b.lines or b.kind in (M.FIGURE, M.TABLE)]
            pd.lines = [ln for b in pd.blocks for ln in b.lines]
            result.pages.append(pd)
            continue

        pd.lines, hidden = page_lines(page)
        if hidden:
            result.hidden_lines += hidden
            result.hidden_pages.append(pno)
        orphans = _assign(pd.lines, blocks)
        pd.orphan_lines = len(orphans)
        result.orphan_lines += len(orphans)
        extra = _orphan_blocks(orphans, pno, len(blocks))

        # Reading order: Marker's order, with orphan blocks slotted in by
        # vertical position.
        ordered = list(blocks)
        for ob in extra:
            pos = len(ordered)
            for i, b in enumerate(ordered):
                if ob.bbox[1] < b.bbox[1] - 1:
                    pos = i
                    break
            ordered.insert(pos, ob)

        for b in ordered:
            b.lines = merge_visual_lines(b.lines)
            if b.lines and b.kind not in (M.FIGURE, M.TABLE):
                # the block is where its text is; Marker's polygon can be loose
                b.bbox = (
                    min(ln.x0 for ln in b.lines),
                    min(ln.y0 for ln in b.lines),
                    max(ln.x1 for ln in b.lines),
                    max(ln.y1 for ln in b.lines),
                )
        # Text-bearing kinds with no text are layout noise.
        ordered = [b for b in ordered if b.lines or b.kind in (M.FIGURE, M.TABLE)]
        pd.multi_column = _has_columns(ordered)
        pd.blocks = ordered if pd.multi_column else _reading_order(ordered)
        result.pages.append(pd)
    return result


def _has_columns(blocks: list[M.Block]) -> bool:
    """Two tall text blocks side by side: a multi-column page."""
    texty = [b for b in blocks if b.lines]
    for i, a in enumerate(texty):
        for b in texty[i + 1 :]:
            v_overlap = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
            h_overlap = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
            shorter = min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])
            if h_overlap <= 0 and shorter > 30 and v_overlap > 0.5 * shorter:
                return True
    return False


def _reading_order(blocks: list[M.Block]) -> list[M.Block]:
    """Top-to-bottom order for a single-column page.

    Marker's order is right most of the time but swaps neighbours now and
    then, which scrambles a numbered list of notes. On a page set in one
    column the vertical position is the reading order. A page with blocks
    side by side (a two-column index) keeps Marker's order.
    """
    if len([b for b in blocks if b.lines]) < 2:
        return blocks
    ordered = sorted(blocks, key=lambda b: (b.bbox[1], b.bbox[0]))

    # Marker sometimes emits a block nested inside another, so that their
    # lines interleave. Fold such a block into the one that contains it.
    out: list[M.Block] = []
    for b in ordered:
        host = out[-1] if out else None
        if (
            host is not None
            and b.lines
            and host.lines
            and (b.kind == host.kind or {b.kind, host.kind} <= _RUNNING)
            and b.bbox[1] < host.bbox[3] - 0.6 * max(b.lines[0].y1 - b.lines[0].y0, 4.0)
            and min(b.bbox[2], host.bbox[2]) - max(b.bbox[0], host.bbox[0]) > 0
        ):
            host.lines = sorted(host.lines + b.lines, key=lambda ln: (ln.y0, ln.x0))
            host.bbox = (
                min(host.bbox[0], b.bbox[0]),
                min(host.bbox[1], b.bbox[1]),
                max(host.bbox[2], b.bbox[2]),
                max(host.bbox[3], b.bbox[3]),
            )
            host.continues = host.continues or b.continues
            continue
        out.append(b)
    return out
