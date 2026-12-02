"""Figures and tables.

Figures are found from the PDF itself: the raster images placed on a page,
plus regions dense with vector drawing (charts). Each is rendered from the
page at the image's native resolution, capped at 3.8 megapixels, which
handles CMYK, bilevel and masked images uniformly.

Tables stay images in v1: a table region is rendered from the page and the
text inside it is dropped from the flow.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
from PIL import Image, ImageChops

from m2e import model as M
from m2e.probe import PdfProfile
from m2e.stage2.ingest import Ingested

MAX_PIXELS = 3_800_000  # Kobo's documented cap per image
MAX_SIDE = 2000  # no e-reader screen is larger; keeps a figure-heavy book small
MAX_SCALE = 5.0
MIN_SCALE = 1.5
COVER_MAX_SIDE = 1000


@dataclass
class Fig:
    page: int
    bbox: M.BBox
    para: M.Para
    swallow_text: bool = False
    kind: str = "image"  # image | table | drawing


@dataclass
class FigureResult:
    by_page: dict[int, list[Fig]] = field(default_factory=dict)
    images: int = 0
    tables: int = 0
    drawings: int = 0
    files: list[str] = field(default_factory=list)
    bytes: int = 0


def _union(a: M.BBox, b: M.BBox) -> M.BBox:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _near(a: M.BBox, b: M.BBox, gap: float) -> bool:
    return not (a[2] + gap < b[0] or b[2] + gap < a[0] or a[3] + gap < b[1] or b[3] + gap < a[1])


def _cluster(boxes: list[M.BBox], gap: float = 6.0) -> list[M.BBox]:
    out: list[M.BBox] = []
    for box in boxes:
        merged = box
        changed = True
        while changed:
            changed = False
            for other in list(out):
                if _near(merged, other, gap):
                    merged = _union(merged, other)
                    out.remove(other)
                    changed = True
        out.append(merged)
    return out


def _save(pix: pymupdf.Pixmap, path_stem: Path) -> tuple[str, int]:
    """Write a rendered region as PNG (line art) or JPEG (continuous tone)."""
    img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    small = img.copy()
    small.thumbnail((160, 160))
    colours = small.convert("L").getcolors(maxcolors=256) or []
    total = sum(n for n, _ in colours) or 1
    # share of pixels that are near-black or near-white
    extreme = sum(n for n, v in colours if v < 40 or v > 215) / total
    grey = _is_grey(small)
    if extreme > 0.93:
        out = path_stem.with_suffix(".png")
        img.convert("L").save(out, optimize=True)
    else:
        out = path_stem.with_suffix(".jpg")
        (img.convert("L") if grey else img).save(out, quality=85, optimize=True)
    return out.name, out.stat().st_size


def _is_grey(img: Image.Image) -> bool:
    r, g, b = img.split()
    spread = max(
        ImageChops.difference(r, g).getextrema()[1],
        ImageChops.difference(g, b).getextrema()[1],
    )
    return spread <= 12


def _render(page: pymupdf.Page, box: M.BBox, native_scale: float) -> pymupdf.Pixmap:
    rect = pymupdf.Rect(box) & page.rect
    scale = max(MIN_SCALE, min(MAX_SCALE, native_scale))
    longest = max(rect.width, rect.height) * scale
    if longest > MAX_SIDE:
        scale *= MAX_SIDE / longest
    pixels = rect.width * rect.height * scale * scale
    if pixels > MAX_PIXELS:
        scale *= (MAX_PIXELS / pixels) ** 0.5
    return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=rect, alpha=False)


def _drawing_regions(page: pymupdf.Page) -> list[M.BBox]:
    """Regions dense with vector drawing: charts and diagrams."""
    pw, ph = page.rect.width, page.rect.height
    boxes: list[M.BBox] = []
    for d in page.get_drawings():
        r = d.get("rect")
        if r is None:
            continue
        w, h = r.width, r.height
        if (h < 2 and w > 0.5 * pw) or (w < 2 and h > 0.5 * ph):
            continue  # a rule across the page
        if w < 0.5 and h < 0.5:
            continue
        boxes.append((r.x0, r.y0, r.x1, r.y1))
    if len(boxes) < 12:
        return []
    regions = []
    for box in _cluster(boxes, gap=12.0):
        members = sum(1 for b in boxes if _near(b, box, 0))
        area = (box[2] - box[0]) * (box[3] - box[1])
        if members >= 12 and 0.02 * pw * ph <= area <= 0.85 * pw * ph:
            regions.append(box)
    return regions


def extract_figures(
    doc: pymupdf.Document,
    ing: Ingested,
    profile: PdfProfile,
    out_dir: Path,
    skip_pages: set[int] | None = None,
) -> FigureResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    res = FigureResult()
    skip_pages = skip_pages or set()
    small_type = profile.body_size - 1.0

    for pd in ing.pages:
        pno = pd.index
        if pno in skip_pages:
            continue
        page = doc[pno]
        area = page.rect.width * page.rect.height
        figs: list[Fig] = []

        if pd.ocr:
            # The whole page is one image, so the PDF cannot say where its
            # pictures are. Marker's boxes can.
            native = max(
                (im.get("width", 0) / max(page.rect.width, 1) for im in page.get_image_info()),
                default=2.5,
            )
            for b in pd.blocks:
                if b.kind not in (M.FIGURE, M.TABLE):
                    continue
                w, h = b.bbox[2] - b.bbox[0], b.bbox[3] - b.bbox[1]
                if w < 30 or h < 30 or w * h < 0.008 * area:
                    continue
                kind = "table" if b.kind == M.TABLE else "image"
                figs.append(Fig(pno, b.bbox, M.Para(M.P_FIGURE, page=pno, y0=b.bbox[1]), kind=kind))
                figs[-1].para.size = native
            _finish_page(page, pno, figs, out_dir, res)
            continue

        # raster images
        infos = []
        for im in page.get_image_info(xrefs=True):
            box = tuple(pymupdf.Rect(im["bbox"]) & page.rect)
            w, h = box[2] - box[0], box[3] - box[1]
            if w < 30 or h < 30 or w * h < 0.008 * area:
                continue
            infos.append((box, im.get("width", 0) / max(w, 1)))
        for cluster in _cluster([b for b, _ in infos]):
            native = max((s for b, s in infos if _near(b, cluster, 0)), default=2.0)
            figs.append(
                Fig(pno, cluster, M.Para(M.P_FIGURE, page=pno, y0=cluster[1]), kind="image")
            )
            figs[-1].para.size = native  # carried to the renderer below

        # tables that Marker labelled
        for b in pd.blocks:
            if b.kind != M.TABLE:
                continue
            box = b.bbox
            grew = True
            while grew:
                grew = False
                for other in pd.blocks:
                    if other is b or not other.lines or other.kind in (M.CAPTION, M.HEADING):
                        continue
                    if other.size > small_type or _starts_caption(other):
                        continue
                    if _near(other.bbox, box, 8.0) and not _contains(box, other.bbox):
                        box = _union(box, other.bbox)
                        grew = True
            if any(_near(f.bbox, box, 0) for f in figs):
                continue  # an image already covers it
            figs.append(
                Fig(
                    pno,
                    box,
                    M.Para(M.P_FIGURE, page=pno, y0=box[1]),
                    swallow_text=True,
                    kind="table",
                )
            )
            figs[-1].para.size = 2.5

        # charts drawn with vectors
        for box in _drawing_regions(page):
            if any(_near(f.bbox, box, 0) for f in figs):
                continue
            # take in the labels set in small type around the drawing
            for other in pd.blocks:
                if (
                    other.lines
                    and other.size <= small_type
                    and _near(other.bbox, box, 6.0)
                    and not _starts_caption(other)
                ):
                    box = _union(box, other.bbox)
            figs.append(
                Fig(
                    pno,
                    box,
                    M.Para(M.P_FIGURE, page=pno, y0=box[1]),
                    swallow_text=True,
                    kind="drawing",
                )
            )
            figs[-1].para.size = 2.5

        _finish_page(page, pno, figs, out_dir, res)
        if figs:
            # small type right beside a figure is its caption
            for b in pd.blocks:
                if not b.lines or b.kind in (M.CAPTION, M.HEADING, M.TABLE):
                    continue
                if b.size <= profile.body_size - 1.5 and len(b.lines) <= 8:
                    if any(
                        _near(b.bbox, f.bbox, 24.0) and not _contains(f.bbox, b.bbox) for f in figs
                    ):
                        b.kind = M.CAPTION
    return res


def _finish_page(
    page: pymupdf.Page, pno: int, figs: list[Fig], out_dir: Path, res: FigureResult
) -> None:
    """Render a page's figures to files and record them."""
    for i, f in enumerate(sorted(figs, key=lambda f: f.bbox[1])):
        pix = _render(page, f.bbox, f.para.size)
        name, size = _save(pix, out_dir / f"p{pno + 1:04d}-{i + 1}")
        f.para.image = name
        f.para.size = 0.0
        f.para.alt = {"table": "Table", "drawing": "Chart", "image": "Figure"}[
            f.kind
        ] + f" on page {pno + 1}"
        res.files.append(name)
        res.bytes += size
        if f.kind == "image":
            res.images += 1
        elif f.kind == "table":
            res.tables += 1
        else:
            res.drawings += 1
    if figs:
        res.by_page[pno] = figs


def _starts_caption(block: M.Block) -> bool:
    from m2e.stage2.paragraphs import _CAPTION_LEAD

    return bool(_CAPTION_LEAD.match(block.text.strip()))


def _contains(outer: M.BBox, inner: M.BBox) -> bool:
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


def render_cover(doc: pymupdf.Document, out_path: Path) -> str:
    """Render the first page as the cover image."""
    page = doc[0]
    scale = COVER_MAX_SIDE / max(page.rect.width, page.rect.height)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
    img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
    img.save(out_path, quality=88, optimize=True)
    return out_path.name
