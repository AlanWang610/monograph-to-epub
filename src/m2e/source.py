"""Book input: one PDF, or a folder of PDF parts joined into one book.

A platform that sells or lends a book chapter by chapter hands over a folder
of PDFs. This module puts them in order, drops what the platform added (a
cover sheet at the head of each part, a page that two parts both carry),
notes where printed page numbers jump, and writes the kept pages to one PDF.
Everything after this point reads that single PDF, exactly as it reads a
book that arrived as one file.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from m2e.pdftext import merge_visual_lines, page_lines
from m2e.probe import Bookmark, PdfProfile, probe
from m2e.stage2.furniture import folio_of, int_to_roman, roman_to_int

_DIGIT_RUN = re.compile(r"([0-9]+)")
_CONTENTS_LINE = re.compile(r"^(.*[A-Za-z].*?)[\s.]+([0-9]{1,3})$")
COVER_SIMILARITY = 0.5  # share of lines a cover sheet has in common with the others
OVERLAP_SIMILARITY = 0.9
SMALL_GAP = 2  # a blank verso and a part-title page are often not supplied


def natural_key(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in _DIGIT_RUN.split(name)]


@dataclass
class Gap:
    kind: str  # "arabic" | "roman"
    first: int
    last: int
    before: str  # file name of the part that follows the gap
    titles: list[str] = field(default_factory=list)  # Contents entries that fall inside

    @property
    def size(self) -> int:
        return self.last - self.first + 1

    def label(self) -> str:
        show = str if self.kind == "arabic" else int_to_roman
        a, b = show(self.first), show(self.last)
        return a if a == b else f"{a}–{b}"


@dataclass
class Part:
    path: Path
    profile: PdfProfile
    pages: int
    keep: list[int] = field(default_factory=list)  # page indices kept, in order
    dropped: dict[int, str] = field(default_factory=dict)  # page index -> reason
    offsets: dict[str, int] = field(default_factory=dict)  # kind -> printed number of index 0
    roman_until: int = -1  # last page index that carries a roman number
    joined_start: int = 0

    @property
    def sha256(self) -> str:
        return self.profile.sha256

    @property
    def scanned(self) -> bool:
        return self.profile.is_scanned

    def printed(self, idx: int) -> tuple[str, int] | None:
        """Printed number of a page, extended from the folios that were read."""
        a, r = self.offsets.get("arabic"), self.offsets.get("roman")
        if a is not None and a + idx >= 1 and idx > self.roman_until:
            return ("arabic", a + idx)
        if r is not None and r + idx >= 1:
            return ("roman", r + idx)
        return None

    def printed_range(self) -> str:
        if not self.keep:
            return ""
        first, last = self.printed(self.keep[0]), self.printed(self.keep[-1])

        def show(x):
            return "?" if x is None else (str(x[1]) if x[0] == "arabic" else int_to_roman(x[1]))

        if first is None and last is None:
            return "unnumbered"
        return f"{show(first)}–{show(last)}"


@dataclass
class BookInput:
    path: Path  # what was named on the command line
    name: str  # file or folder name, the last resort for a title
    parts: list[Part]
    key: str  # identifies the book: the PDF's hash, or a hash over its parts
    pdf: Path  # the single PDF that stage 2 reads
    profile: PdfProfile
    page_map: list[tuple[int, int]] = field(default_factory=list)  # joined page -> (part, page)
    gaps: list[Gap] = field(default_factory=list)
    overlaps: list[str] = field(default_factory=list)  # printed numbers that run backward
    duplicates: list[str] = field(default_factory=list)  # repeated pages that were dropped
    warnings: list[str] = field(default_factory=list)
    override: dict = field(default_factory=dict)
    override_file: str = ""

    @property
    def is_parts(self) -> bool:
        return len(self.parts) > 1

    @property
    def part_starts(self) -> list[int]:
        return [p.joined_start for p in self.parts if p.keep]

    @property
    def segments(self) -> list[tuple[int, int]]:
        return [(p.joined_start, p.joined_start + len(p.keep) - 1) for p in self.parts if p.keep]

    def where(self, page: int) -> str:
        """Name a page of the joined book by its part file and page there."""
        if not self.is_parts or not 0 <= page < len(self.page_map):
            return f"PDF page {page + 1}"
        pi, local = self.page_map[page]
        return f"{self.parts[pi].path.name} page {local + 1}"


class InputError(ValueError):
    pass


def list_parts(folder: Path) -> list[Path]:
    return sorted(
        (p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".pdf"),
        key=lambda p: natural_key(p.name),
    )


def is_book(path: Path) -> bool:
    """A PDF, or a folder that holds PDFs."""
    if path.is_file():
        return path.suffix.lower() == ".pdf"
    return path.is_dir() and bool(list_parts(path))


# ---- reading a part --------------------------------------------------------


def _line_set(page: pymupdf.Page) -> set[str]:
    """The page's lines, lower-cased with digits masked, for comparing pages."""
    out = set()
    for raw in page.get_text().splitlines():
        text = _DIGIT_RUN.sub("#", " ".join(raw.split()).lower())
        if len(text) >= 8:
            out.add(text)
    return out


def _similarity(a: set[str], b: set[str]) -> float:
    """Share of the lines of the fuller page that the other page also has."""
    if not a or not b:
        return 0.0
    return len(a & b) / max(len(a), len(b))


def _edge_lines(page: pymupdf.Page) -> list[str]:
    """Text of the lines in the top and bottom margins, top first."""
    height = page.rect.height
    lines = merge_visual_lines(page_lines(page)[0])
    edge = [ln for ln in lines if ln.yc < 0.13 * height or ln.yc > 0.9 * height]
    return [ln.text for ln in sorted(edge, key=lambda ln: ln.yc)]


def _read_numbering(part: Part, doc: pymupdf.Document) -> None:
    """Work out the printed page numbers of a part from labels or folios."""
    seen: dict[int, tuple[str, int]] = {}
    if part.profile.has_page_labels:
        for i, lab in enumerate(part.profile.page_labels):
            lab = lab.strip()
            if lab.isdigit():
                seen[i] = ("arabic", int(lab))
            elif lab and lab.islower() and roman_to_int(lab):
                seen[i] = ("roman", roman_to_int(lab))
    else:
        for i in range(doc.page_count):
            for text in _edge_lines(doc[i]):
                f = folio_of(text)
                if f:
                    seen[i] = f
                    break
    for kind in ("roman", "arabic"):
        votes = Counter(v - i for i, (k, v) in seen.items() if k == kind)
        if not votes:
            continue
        offset, count = votes.most_common(1)[0]
        # one folio is enough only when nothing contradicts it
        if count >= 2 or len(votes) == 1:
            part.offsets[kind] = offset
            if kind == "roman":
                part.roman_until = max(
                    i for i, (k, v) in seen.items() if k == "roman" and v - i == offset
                )
    if "arabic" not in part.offsets:
        part.roman_until = doc.page_count  # roman throughout
    elif "roman" not in part.offsets:
        part.roman_until = -1


def _contents_entries(docs: list[pymupdf.Document]) -> list[tuple[str, int]]:
    """(title, page) pairs from a printed Contents page, where one exists."""
    out: list[tuple[str, int]] = []
    for doc in docs:
        for i in range(min(doc.page_count, 12)):
            lines = [ln.text.strip() for ln in merge_visual_lines(page_lines(doc[i])[0])]
            if not any(re.fullmatch(r"(table of )?contents", t, re.I) for t in lines):
                continue
            for j in range(i, min(doc.page_count, i + 4)):
                for ln in merge_visual_lines(page_lines(doc[j])[0]):
                    m = _CONTENTS_LINE.match(ln.text.strip())
                    if m:
                        out.append((re.sub(r"\s+", " ", m.group(1)).strip(" ."), int(m.group(2))))
            return out
    return out


# ---- ordering and cleaning ---------------------------------------------------


def _order(parts: list[Part], wanted: list[str]) -> tuple[list[Part], list[str]]:
    warnings: list[str] = []
    by_name = sorted(parts, key=lambda p: natural_key(p.path.name))
    if wanted:
        lookup = {p.path.name: p for p in by_name} | {p.path.stem: p for p in by_name}
        ordered = []
        for name in wanted:
            p = lookup.get(str(name))
            if p is None:
                warnings.append(f"order: no part named {name!r}")
            elif p not in ordered:
                ordered.append(p)
        rest = [p for p in by_name if p not in ordered]
        if rest:
            warnings.append(
                f"order: {len(rest)} parts not listed were placed at the end: "
                + ", ".join(p.path.name for p in rest[:5])
            )
        return ordered + rest, warnings

    # Printed page numbers decide, roman front matter first. A part with no
    # readable number stays next to the part before it in file-name order.
    keys: dict[int, tuple] = {}
    prev: tuple[int, int] = (-1, 0)
    for idx, p in enumerate(by_name):
        # the last page, because a part's first pages may carry no number
        at = p.printed(p.pages - 1) or p.printed(0)
        if at is not None:
            prev = (0 if at[0] == "roman" else 1, at[1])
        keys[id(p)] = (prev, idx)
    ordered = sorted(by_name, key=lambda p: keys[id(p)])
    if ordered != by_name:
        warnings.append("parts were reordered by printed page number, not by file name")
    return ordered, warnings


def _drop_cover_sheets(parts: list[Part], docs: dict[int, pymupdf.Document]) -> None:
    if len(parts) < 3:
        return
    firsts = {id(p): _line_set(docs[id(p)][0]) for p in parts}
    for p in parts:
        mine = firsts[id(p)]
        if p.pages < 2 or len(mine) < 3:
            continue
        others = [firsts[id(q)] for q in parts if q is not p and firsts[id(q)]]
        alike = sum(1 for o in others if _similarity(mine, o) >= COVER_SIMILARITY)
        if others and alike >= 0.5 * len(others):
            p.dropped[0] = "cover sheet added by the platform"


def _drop_overlaps(parts: list[Part], docs: dict[int, pymupdf.Document]) -> list[str]:
    notes: list[str] = []
    prev: Part | None = None
    for p in parts:
        keep = [i for i in range(p.pages) if i not in p.dropped]
        if prev is not None and keep:
            prev_keep = [i for i in range(prev.pages) if i not in prev.dropped]
            if prev_keep:
                a = _line_set(docs[id(prev)][prev_keep[-1]])
                b = _line_set(docs[id(p)][keep[0]])
                if len(a) >= 5 and _similarity(a, b) >= OVERLAP_SIMILARITY:
                    p.dropped[keep[0]] = f"repeats the last page of {prev.path.name}"
                    notes.append(f"{p.path.name} page {keep[0] + 1} repeats {prev.path.name}")
        prev = p
    return notes


def _find_gaps(parts: list[Part], entries: list[tuple[str, int]]) -> tuple[list[Gap], list[str]]:
    gaps: list[Gap] = []
    overlaps: list[str] = []
    last: dict[str, int | None] = {"roman": None, "arabic": 0}
    for p in parts:
        if not p.keep:
            continue
        first = p.printed(p.keep[0])
        if first is not None:
            kind, value = first
            before = last[kind]
            if before is not None:
                jump = value - before - 1
                if jump > 0:
                    gap = Gap(kind, before + 1, value - 1, p.path.name)
                    if kind == "arabic":
                        gap.titles = [t for t, n in entries if gap.first <= n <= gap.last]
                    gaps.append(gap)
                elif jump < 0 and before:
                    overlaps.append(
                        f"{p.path.name} starts at printed page {value}, "
                        f"but the part before it ends at {before}"
                    )
        end = p.printed(p.keep[-1])
        if end is not None:
            last[end[0]] = end[1]
    return gaps, overlaps


def _ranges(indices: list[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for i in indices:
        if out and i == out[-1][1] + 1:
            out[-1] = (out[-1][0], i)
        else:
            out.append((i, i))
    return out


# ---- public ------------------------------------------------------------------


def load_book(path: Path, work: Path, books_dir: Path | None = None, log=print) -> BookInput:
    """Read a PDF or a folder of parts and return one book ready for conversion."""
    from m2e.bookmeta import find_override

    path = Path(path)
    if path.is_file():
        profile = probe(path)
        part = Part(path, profile, profile.page_count, keep=list(range(profile.page_count)))
        data, ofile = (
            find_override(books_dir, [profile.sha256], path.stem) if books_dir else ({}, "")
        )
        return BookInput(
            path=path,
            name=path.name,
            parts=[part],
            key=profile.sha256,
            pdf=path,
            profile=profile,
            page_map=[(0, i) for i in range(profile.page_count)],
            override=data,
            override_file=ofile,
        )

    files = list_parts(path) if path.is_dir() else []
    if not files:
        raise InputError(f"{path} is neither a PDF nor a folder of PDFs")
    parts = []
    docs: dict[int, pymupdf.Document] = {}
    for f in files:
        profile = probe(f)
        part = Part(f, profile, profile.page_count)
        parts.append(part)
        docs[id(part)] = pymupdf.open(f)
        if not profile.encrypted:
            _read_numbering(part, docs[id(part)])
    data, ofile = (
        find_override(books_dir, [p.sha256 for p in parts], path.name) if books_dir else ({}, "")
    )

    parts, warnings = _order(parts, [str(x) for x in (data.get("order") or [])])
    _drop_cover_sheets(parts, docs)
    for name, pages in (data.get("drop_pages") or {}).items():
        for p in parts:
            if p.path.name == name or p.path.stem == name:
                for n in pages:
                    p.dropped[int(n) - 1] = "dropped by the override file"
    overlap_notes = _drop_overlaps(parts, docs)
    for p in parts:
        p.keep = [i for i in range(p.pages) if i not in p.dropped]

    front = [docs[id(p)] for p in parts if p.printed(0) is None or p.printed(0)[0] == "roman"]
    gaps, overlaps = _find_gaps(parts, _contents_entries(front[:4]))

    digest = hashlib.sha256()
    for p in parts:
        digest.update(f"{p.sha256}:{_ranges(p.keep)}|".encode())
    key = digest.hexdigest()

    # one PDF for everything downstream
    cdir = Path(work) / "cache" / f"book-{key[:16]}"
    cdir.mkdir(parents=True, exist_ok=True)
    joined = cdir / "joined.pdf"
    page_map: list[tuple[int, int]] = []
    for pi, p in enumerate(parts):
        p.joined_start = len(page_map)
        page_map.extend((pi, i) for i in p.keep)
    if not joined.exists():
        out = pymupdf.open()
        for p in parts:
            for a, b in _ranges(p.keep):
                out.insert_pdf(docs[id(p)], from_page=a, to_page=b, links=False, annots=False)
        tmp = cdir / "joined.tmp.pdf"
        out.save(tmp, deflate=True)
        out.close()
        tmp.replace(joined)
        (cdir / "parts.json").write_text(
            json.dumps([{"sha256": p.sha256, "pages": _ranges(p.keep)} for p in parts], indent=1),
            encoding="utf-8",
        )
        log(f"joined {len(parts)} parts, {len(page_map)} pages -> {joined}")
    for d in docs.values():
        d.close()

    # The joined file has no bookmarks or labels of its own: carry over what
    # the parts had, and identify the book by its parts, not by this file.
    profile = probe(joined)
    profile.sha256 = key
    profile.metadata = {}
    local_to_joined = {pair: j for j, pair in enumerate(page_map)}
    labels = [""] * len(page_map)
    marks: list[Bookmark] = []
    for pi, p in enumerate(parts):
        if p.profile.has_page_labels:
            for i in p.keep:
                labels[local_to_joined[(pi, i)]] = p.profile.page_labels[i]
        for b in p.profile.bookmarks:
            j = local_to_joined.get((pi, b.page))
            if j is not None:
                marks.append(Bookmark(b.level, b.title, j))
    profile.page_labels = labels
    profile.bookmarks = marks

    return BookInput(
        path=path,
        name=path.name,
        parts=parts,
        key=key,
        pdf=joined,
        profile=profile,
        page_map=page_map,
        gaps=gaps,
        overlaps=overlaps,
        duplicates=overlap_notes,
        warnings=warnings,
        override=data,
        override_file=ofile,
    )
