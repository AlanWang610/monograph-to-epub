"""Book structure: front matter, parts, chapters, notes, bibliography, index.

Section starts come from PDF bookmarks when the file has them. Otherwise the
printed Contents page supplies the page numbers of the section openers, and
each title is read from the display lines at the top of its opener page.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from m2e import model as M
from m2e.probe import PdfProfile
from m2e.stage2.furniture import Furniture, roman_to_int
from m2e.stage2.ingest import Ingested

_WORD_NUM = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20,
}  # fmt: skip
_NUM_WORDS = "|".join(_WORD_NUM)

_RE_PART = re.compile(rf"^part\s+([ivxlc]+|\d+|{_NUM_WORDS})\b", re.I)
_RE_CHAPNUM = re.compile(rf"^(?:chapter\s+)?(\d{{1,2}}|{_NUM_WORDS})(?=[\s.:—–-]|$)", re.I)
_RE_CHAPTERISH = re.compile(
    r"^(introduction|conclusion|epilogue|prologue|afterword|coda|postscript|interlude|"
    r"prelude|overture|envoi|chapter\b)",
    re.I,
)
_RE_NOTES = re.compile(r"^(end)?notes$", re.I)
_RE_BIBLIO = re.compile(
    r"^(selected? )?(bibliograph|works cited|references|sources|further reading|"
    r"literature cited|works consulted)",
    re.I,
)
_RE_INDEX = re.compile(r"^(general |subject |name )?index\b", re.I)
_RE_CONTENTS = re.compile(r"^(table of )?contents$", re.I)
_RE_COVER = re.compile(r"^(front )?cover$", re.I)
_RE_FRONTISH = re.compile(
    r"^(title|half.?title|copyright|dedication|epigraph|series|frontispiece|list of|"
    r"illustrations|figures|tables|maps|abbreviations|preface|foreword|"
    r"a? ?notes? on|chronology|acknowledg)",
    re.I,
)
_RE_BACKISH = re.compile(
    r"^(appendi|glossary|acknowledg|about the author|contributors|credits|permissions|"
    r"chronology|abbreviations|list of)",
    re.I,
)
_PAGE_TOKEN = re.compile(r"(?<![\w.])(\d{1,3}|[ivxlc]{1,7})(?=\s*(?:$|\u2003|\s{3,}))")


def norm(text: str) -> str:
    """Lowercase letters and digits only, for fuzzy title comparison."""
    t = unicodedata.normalize("NFKD", text).lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def clean_title(text: str) -> str:
    t = text.replace("\u00ad", "")
    t = re.sub(r"\s+", " ", t).strip()
    # letterspaced display type: "C h a p t e r 1"
    toks = t.split(" ")
    if len(toks) >= 4 and sum(len(x) == 1 for x in toks) >= 0.7 * len(toks):
        out, word = [], ""
        for tok in toks:
            if len(tok) == 1 and tok.isalpha():
                word += tok
            else:
                if word:
                    out.append(word)
                    word = ""
                out.append(tok)
        if word:
            out.append(word)
        t = " ".join(out)
    return t


def chapter_number(title: str) -> str:
    m = _RE_CHAPNUM.match(title.strip())
    if not m:
        return ""
    tok = m.group(1).lower()
    if tok.isdigit():
        return str(int(tok))
    return str(_WORD_NUM[tok])


def classify(title: str) -> str:
    """Role suggested by a title alone; '' when the title does not say."""
    t = title.strip()
    if _RE_COVER.match(t):
        return M.COVER
    if _RE_CONTENTS.match(t):
        return "contents"
    if _RE_NOTES.match(t):
        return M.NOTES
    if _RE_BIBLIO.match(t):
        return M.BIBLIO
    if _RE_INDEX.match(t):
        return M.INDEX
    if _RE_PART.match(t):
        return M.PART
    if _RE_CHAPTERISH.match(t) or chapter_number(t):
        return M.CHAPTER
    return ""


@dataclass
class Structure:
    sections: list[M.Section]
    source: str
    warnings: list[str] = field(default_factory=list)
    opener_ids: set[str] = field(default_factory=set)  # title blocks to drop from the body


@dataclass
class _Start:
    page: int
    title: str
    hint: str = ""  # role suggested by where the entry came from


# ---- typography helpers ----------------------------------------------------


def family(font: str) -> str:
    """Font family: the name without subset prefix, style or foundry suffix.

    ``MinionPro-It`` and ``Minion-Regular`` are one family, as are
    ``SabonNextLTPro-Italic`` and ``SabonLTStd-Roman``; five leading letters
    are enough to tell text faces apart.
    """
    f = font.split("+")[-1]
    f = re.split(r"[-,]", f)[0]
    return re.sub(r"[^A-Za-z]", "", f)[:5].lower()


def is_display(block: M.Block, profile: PdfProfile) -> bool:
    """Set as a heading rather than as running text."""
    if not block.lines:
        return False
    if block.kind == M.HEADING:
        return True
    if len(block.lines) > 4:
        return False
    return block.size >= profile.body_size + 1.0


def _block_plain(block: M.Block) -> str:
    return clean_title(" ".join(ln.text for ln in block.lines))


_NUMBERISH = re.compile(rf"^(chapter )?(\d{{1,2}}|{_NUM_WORDS})$")


def _related(text_norm: str, ref_tokens: set[str]) -> bool:
    toks = text_norm.split()
    if not toks or not ref_tokens:
        return False
    return sum(t in ref_tokens for t in toks) / len(toks) >= 0.85


def opener_blocks(
    page_blocks: list[M.Block], profile: PdfProfile, reference: str = ""
) -> list[M.Block]:
    """Leading title blocks on a section's first page.

    ``reference`` is text the title is known to appear in: the bookmark
    title, or the whole printed Contents page. A block belongs to the title
    when its words occur there, which keeps a first subheading or an epigraph
    out of the title. Without a reference, display typography decides.
    """
    ref_tokens = set(norm(reference).split())
    out: list[M.Block] = []
    for b in page_blocks:
        if not b.lines:
            continue
        text = _block_plain(b)
        nt = norm(text)
        if len(b.lines) > 4 or len(text) > 250:
            break
        if _NUMBERISH.match(nt):
            out.append(b)
            continue
        if ref_tokens:
            ok = _related(nt, ref_tokens) or (not out and is_display(b, profile))
        else:
            ok = is_display(b, profile)
        if not ok:
            break
        out.append(b)
        if classify(text) in (M.NOTES, M.BIBLIO, M.INDEX):
            break
    return out


def title_from_opener(blocks: list[M.Block]) -> tuple[str, str]:
    """(number, title) composed from the display lines of an opener."""
    parts: list[tuple[str, tuple]] = []
    for b in blocks:
        for ln in b.lines:
            text = clean_title(ln.text)
            if not text:
                continue
            style = ln.dominant()
            if parts and parts[-1][1] == style:
                parts[-1] = (parts[-1][0] + " " + text, style)
            else:
                parts.append((text, style))
    number = ""
    pieces: list[str] = []
    for text, _ in parts:
        bare = re.sub(r"^chapter\s+", "", text, flags=re.I).strip(" .")
        if not number and (bare.isdigit() or bare.lower() in _WORD_NUM) and len(text) < 20:
            number = bare if bare.isdigit() else str(_WORD_NUM[bare.lower()])
            continue
        pieces.append(text)
    title = ""
    for i, piece in enumerate(pieces):
        if i == 0:
            title = piece
        elif title.endswith((":", "?", "!", "—")):
            title += " " + piece
        else:
            title += ": " + piece
    title = re.sub(r"\s+([”’:;,.!?])", r"\1", title)
    if number:
        title = f"{number}. {title}" if title else f"Chapter {number}"
    return number, title


# ---- section starts --------------------------------------------------------


def _starts_from_bookmarks(profile: PdfProfile) -> list[_Start]:
    marks = list(profile.bookmarks)
    if not marks:
        return []
    # A single root that wraps everything is the book title, not a section.
    top = min(b.level for b in marks)
    roots = [b for b in marks if b.level == top]
    if len(roots) == 1 and len(marks) > 1 and marks[0] is roots[0]:
        marks = marks[1:]
        top = min(b.level for b in marks)
    starts: list[_Start] = []
    parent_is_part = False
    for b in marks:
        title = clean_title(b.title)
        if not title:
            continue
        if b.level == top:
            parent_is_part = bool(_RE_PART.match(title))
            starts.append(_Start(b.page, title))
        elif b.level == top + 1 and parent_is_part:
            starts.append(_Start(b.page, title))
        # deeper entries are headings inside a chapter
    return starts


def _contents_pages(ing: Ingested) -> list[int]:
    for pg in ing.pages[:40]:
        for b in pg.blocks:
            for ln in b.lines:
                if _RE_CONTENTS.match(ln.text.strip()):
                    pages = [pg.index]
                    # a second Contents page continues without a heading
                    nxt = ing.pages[pg.index + 1] if pg.index + 1 < len(ing.pages) else None
                    if nxt and nxt.blocks and _looks_like_contents(nxt):
                        pages.append(nxt.index)
                    return pages
    return []


def _looks_like_contents(pg) -> bool:
    lines = [ln for b in pg.blocks for ln in b.lines]
    if len(lines) < 4:
        return False
    with_num = sum(1 for ln in lines if _PAGE_TOKEN.search(ln.text.strip()))
    return with_num >= 0.5 * len(lines)


def _starts_from_contents(ing: Ingested, fur: Furniture, profile: PdfProfile, warn) -> list[_Start]:
    cpages = _contents_pages(ing)
    if not cpages:
        return []
    labels = fur.labels
    first_arabic = next((i for i, x in enumerate(labels) if x == "1"), 0)
    targets: dict[int, str] = {}
    for cp in cpages:
        for b in ing.pages[cp].blocks:
            for ln in b.lines:
                text = ln.text.replace("\u00ad", "").strip()
                for m in _PAGE_TOKEN.finditer(text):
                    tok = m.group(1)
                    if tok.isdigit():
                        want = str(int(tok))
                        idx = next(
                            (i for i in range(first_arabic, len(labels)) if labels[i] == want), None
                        )
                    else:
                        if roman_to_int(tok) is None or not tok.islower():
                            continue
                        idx = next((i for i in range(0, first_arabic) if labels[i] == tok), None)
                    if idx is None or idx <= cpages[-1]:
                        continue
                    before = text[: m.start()].strip(" .•·\t")
                    targets.setdefault(idx, before)
    contents_text = " ".join(
        ln.text for cp in cpages for b in ing.pages[cp].blocks for ln in b.lines
    )
    starts: list[_Start] = [_Start(cpages[0], "Contents", hint="contents")]
    for idx in sorted(targets):
        # An opener carries no running head. A number that lands on an
        # ordinary page came from inside a title, not from the page column.
        if idx in fur.running_heads:
            near = [
                d
                for d in (-1, 1)
                if (idx + d) not in fur.running_heads and (idx + d) not in targets
            ]
            if not near:
                warn(f"contents entry for PDF page {idx + 1} is not an opener page; ignored")
                continue
            idx = idx + near[0]
        blocks = opener_blocks(ing.pages[idx].blocks, profile, contents_text)
        _, title = title_from_opener(blocks)
        if not title:
            title = clean_title(targets.get(idx, "")) or f"Section at page {labels[idx] or idx + 1}"
            warn(f"no display title on PDF page {idx + 1}; using Contents text {title!r}")
        starts.append(_Start(idx, title))

    # Part-title pages: nearly empty pages with no running head just before
    # an opener and not themselves listed.
    listed = {s.page for s in starts}
    extra: list[_Start] = []
    for s in starts[1:]:
        for back in (1, 2):
            p = s.page - back
            if p <= cpages[-1] or p in listed or p in fur.running_heads:
                continue
            lines = [ln for b in ing.pages[p].blocks for ln in b.lines]
            text = clean_title(" ".join(ln.text for ln in lines))
            if 0 < len(lines) <= 6 and _RE_PART.match(text):
                extra.append(_Start(p, _part_title(lines), hint=M.PART))
                listed.add(p)
    return sorted(starts + extra, key=lambda s: s.page)


def _part_title(lines: list[M.Line]) -> str:
    parts = [clean_title(ln.text) for ln in lines if ln.text.strip()]
    if not parts:
        return "Part"
    head = parts[0]
    m = _RE_PART.match(head)
    if m and len(parts) > 1 and len(head) <= m.end() + 1:
        return f"{head.title() if head.islower() else head}: {' '.join(parts[1:])}"
    return " ".join(parts)


# ---- assembly --------------------------------------------------------------


def _has_cover(ing: Ingested, doc) -> bool:
    if not ing.pages:
        return False
    page = doc[0]
    area = page.rect.width * page.rect.height
    covered = 0.0
    for im in page.get_image_info():
        w = min(im["bbox"][2], page.rect.x1) - max(im["bbox"][0], page.rect.x0)
        h = min(im["bbox"][3], page.rect.y1) - max(im["bbox"][1], page.rect.y0)
        if w > 0 and h > 0:
            covered = max(covered, w * h / area)
    return covered > 0.8


def build_structure(
    ing: Ingested, fur: Furniture, profile: PdfProfile, doc, overrides: dict | None = None
) -> Structure:
    warnings: list[str] = []
    overrides = overrides or {}
    n = len(ing.pages)

    if overrides.get("sections"):
        starts = [
            _Start(int(s["page"]) - 1, str(s["title"]), hint=str(s.get("role", "")))
            for s in overrides["sections"]
        ]
        source = "overrides"
    else:
        starts = _starts_from_bookmarks(profile) if profile.has_bookmarks else []
        source = "bookmarks"
        if not starts:
            starts = _starts_from_contents(ing, fur, profile, warnings.append)
            source = "contents"
    if not starts:
        warnings.append("no bookmarks and no parsable Contents page: the book is one section")
        starts = [_Start(0, profile.metadata.get("title", "Book"))]
        source = "none"

    # one start per page; bookmarks sometimes list a page twice
    dedup: dict[int, _Start] = {}
    for s in sorted(starts, key=lambda s: s.page):
        dedup.setdefault(s.page, s)
    starts = [dedup[k] for k in sorted(dedup)]

    cover = _has_cover(ing, doc)
    first = starts[0].page
    lead_from = 1 if cover else 0
    if first > lead_from and any(ing.pages[i].blocks for i in range(lead_from, first)):
        starts.insert(0, _Start(lead_from, "Title Page", hint=M.FRONT))

    sections: list[M.Section] = []
    for i, s in enumerate(starts):
        end = (starts[i + 1].page - 1) if i + 1 < len(starts) else n - 1
        role = s.hint or classify(s.title)
        sections.append(
            M.Section(
                title=s.title, role=role, start=s.page, end=max(end, s.page), title_from=source
            )
        )

    _resolve_roles(sections)
    opener_ids: set[str] = set()
    contents_text = ""
    if source == "contents":
        contents_text = " ".join(
            ln.text for cp in _contents_pages(ing) for b in ing.pages[cp].blocks for ln in b.lines
        )
    for sec in sections:
        sec.title = re.sub(r"^CHAPTER\b", "Chapter", sec.title)
        if sec.role == M.CHAPTER:
            sec.number = chapter_number(sec.title)
        if sec.role in (M.COVER, "contents") or sec.title == "Title Page":
            continue
        reference = contents_text if source == "contents" else sec.title
        for b in opener_blocks(ing.pages[sec.start].blocks, profile, reference):
            opener_ids.add(b.id)
    return Structure(sections=sections, source=source, warnings=warnings, opener_ids=opener_ids)


def _resolve_roles(sections: list[M.Section]) -> None:
    """Fill in roles the titles did not settle, from position in the book."""
    idx_chapters = [i for i, s in enumerate(sections) if s.role == M.CHAPTER]
    idx_back = [i for i, s in enumerate(sections) if s.role in (M.NOTES, M.BIBLIO, M.INDEX)]
    first_ch = idx_chapters[0] if idx_chapters else None
    last_ch = idx_chapters[-1] if idx_chapters else None
    first_back = idx_back[0] if idx_back else len(sections)
    for i, s in enumerate(sections):
        if s.role:
            continue
        title = s.title
        if first_ch is None:
            s.role = M.FRONT if _RE_FRONTISH.match(title) else M.CHAPTER
        elif i < first_ch:
            s.role = M.FRONT
        elif i > first_back:
            s.role = M.BACK
        elif last_ch is not None and i > last_ch:
            s.role = M.BACK
        elif _RE_FRONTISH.match(title) and not _RE_CHAPTERISH.match(title):
            s.role = M.BACK if _RE_BACKISH.match(title) else M.FRONT
        else:
            s.role = M.CHAPTER
    for s in sections:
        if s.role == "contents":
            continue
        s.epub_type = {
            M.FRONT: "frontmatter",
            M.PART: "part",
            M.CHAPTER: "chapter",
            M.BACK: "backmatter",
            M.BIBLIO: "bibliography",
            M.INDEX: "index",
            M.NOTES: "endnotes",
        }.get(s.role, "")
        t = s.title.lower()
        for key, et in (
            ("introduction", "introduction"), ("conclusion", "conclusion"), ("epilogue", "epilogue"),
            ("prologue", "prologue"), ("preface", "preface"), ("foreword", "foreword"),
            ("afterword", "afterword"), ("acknowledg", "acknowledgments"), ("appendi", "appendix"),
            ("dedication", "dedication"), ("copyright", "copyright-page"), ("title", "titlepage"),
            ("glossary", "glossary"), ("abbreviations", "glossary"),
        ):  # fmt: skip
            if t.startswith(key):
                s.epub_type = et
                break
