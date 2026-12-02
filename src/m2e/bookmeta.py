"""Per-book configuration and bibliographic metadata.

A book's override file is ``books/<slug>.yaml``. It is matched to a PDF by
SHA-256 (a prefix is enough), so it keeps working when the file is renamed.
Everything in it is optional::

    sha256: 28df5a95            # which PDF this file is for
    slug: kim-adopted-territory
    title: Adopted Territory
    subtitle: Transnational Korean Adoptees and the Politics of Belonging
    authors: [Eleana J. Kim]
    publisher: Duke University Press
    date: "2010"
    isbn: "9780822346951"
    language: en
    notes: endnote              # force the note style: endnote | footnote | none
    folder: my-book-in-parts    # or: the folder a book in parts sits in
    source: scanned             # force the source kind: digital | scanned
    ocr: local                  # where scanned pages are read: local | modal | fast
    order: [front.pdf, ch1.pdf] # a book in parts: the order of the part files
    drop_pages:                 # a book in parts: pages to leave out, by part file
      ch1.pdf: [1]
    page_label_offset: 0        # printed number = PDF page number - offset
    sections:                   # replaces detected structure entirely
      - {page: 19, title: "Introduction", role: chapter}
    block_types:                # force the type of a specific block
      p41-3: caption
    ignore_superscripts: ["Chapter 2: 2"]   # superscripts that are not note markers

Without an override file the metadata comes from the PDF's own metadata,
then from its copyright page, then from the file name.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from m2e.probe import PdfProfile

_ISBN = re.compile(r"ISBN(?:[- ]?1[03])?:?\s*((?:97[89][- ]?)?(?:\d[- ]?){9}[\dXx])")
_COPYRIGHT_YEAR = re.compile(r"(?:©|\(c\)|copyright)\s*(?:©\s*)?((?:19|20)\d{2})", re.I)
_PRESS = re.compile(
    r"\b([A-Z][A-Za-z&.' ]{2,40}?(?:University Press|Press|Books|Publishers|Publishing))\b"
)


@dataclass
class BookConfig:
    slug: str = ""
    title: str = ""
    subtitle: str = ""
    authors: list[str] = field(default_factory=list)
    publisher: str = ""
    date: str = ""
    isbn: str = ""
    language: str = "en"
    notes: str = "auto"
    marker_mode: str = ""  # set from the source kind unless forced
    source: str = "auto"  # auto | digital | scanned
    ocr: str = ""  # where scanned pages are read: local | modal | fast
    page_label_offset: int | None = None
    sections: list[dict] = field(default_factory=list)
    block_types: dict[str, str] = field(default_factory=dict)
    ignore_superscripts: list[str] = field(default_factory=list)
    source: dict[str, str] = field(default_factory=dict)  # where each field came from
    override_file: str = ""

    @property
    def full_title(self) -> str:
        return f"{self.title}: {self.subtitle}" if self.subtitle else self.title


def slugify(text: str, max_words: int = 6) -> str:
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    words = re.findall(r"[a-z0-9]+", t)
    return "-".join(words[:max_words]) or "book"


_LIFE_DATES = re.compile(r",?\s*(?:b\.\s*)?[0-9]{4}\s*-\s*(?:[0-9]{4})?\s*$")


_BRACED_NAME = re.compile(r"^(.+?)\{([^}]+)\}\(([0-9]{4}),\s*([^)]+)\)")
_PLACEHOLDERS = frozenset(
    {"sometitle", "someauthor", "untitled", "unknown", "title", "author", "none", "null"}
)


def tidy_author(name: str) -> str:
    """A name as a library catalogue writes it, "Last, First, 1950-", in reading order."""
    name = _LIFE_DATES.sub("", name.strip()).strip(" ,")
    if name.count(",") == 1:
        last, first = (x.strip() for x in name.split(","))
        if first and last:
            name = f"{first} {last}"
    return name


def find_override(books_dir: Path, sha256: str | list[str], name: str = "") -> tuple[dict, str]:
    """The override file for a book.

    It is matched by the hash of the PDF, by the hash of any of a book's
    parts, or by ``folder:`` naming the folder the parts are in.
    """
    hashes = [sha256] if isinstance(sha256, str) else list(sha256)
    if not books_dir.is_dir():
        return {}, ""
    for path in sorted(books_dir.glob("*.y*ml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            raise ValueError(f"{path}: invalid YAML: {exc}") from exc
        key = str(data.get("sha256", "")).lower().strip()
        if len(key) >= 8 and any(h.startswith(key) for h in hashes):
            return data, str(path)
        if name and str(data.get("folder", "")).strip() == name:
            return data, str(path)
    return {}, ""


def _from_filename(name: str) -> dict[str, str]:
    """Best-effort title and author from common download file names."""
    stem = Path(name).stem
    out: dict[str, str] = {}
    if " -- " in stem:  # "Title -- Author -- date -- publisher -- isbn -- hash -- source"
        parts = [p.strip() for p in stem.split(" -- ")]
        out["title"] = parts[0].replace(" _ ", ": ").replace("_ ", ": ")
        if len(parts) > 1:
            out["author"] = tidy_author(parts[1])
        for p in parts[2:]:
            m = re.search(r"isbn13\s+(\d{13})", p)
            if m:
                out["isbn"] = m.group(1)
            if re.search(r"Press|Books|Publish", p) and "publisher" not in out:
                out["publisher"] = p
            my = re.match(r"((?:19|20)\d{2})\b", p)
            if my and "date" not in out:
                out["date"] = my.group(1)
    elif " - " in stem:  # "Author - Title (Year, Publisher) - source"
        parts = [p.strip() for p in stem.split(" - ")]
        out["author"] = parts[0]
        title = parts[1] if len(parts) > 1 else ""
        m = re.search(r"\((\d{4}),\s*([^)]+)\)\s*$", title)
        if m:
            out["date"], out["publisher"] = m.group(1), m.group(2).strip()
            title = title[: m.start()].strip()
        out["title"] = title.replace("_ ", ": ")
    elif braced := _BRACED_NAME.match(stem):  # "Title{Author}(Year, Publisher){id} source"
        out["title"] = re.sub(r"\s*_\s*", ": ", braced.group(1).strip())
        out["author"] = braced.group(2).strip()
        out["date"], out["publisher"] = braced.group(3), braced.group(4).strip()
    else:
        out["title"] = re.sub(r"[_]+", " ", stem)
    return {k: v for k, v in out.items() if v}


def build_config(
    name: str,
    profile: PdfProfile,
    data: dict,
    override_file: str = "",
    front_text: str = "",
    is_folder: bool = False,
) -> BookConfig:
    """Settle the book's settings and metadata.

    ``name`` is the PDF's file name, or the name of the folder of parts.
    ``data`` is the content of the override file, empty when there is none.
    """
    cfg = BookConfig(override_file=override_file)

    def take(field_name: str, value, origin: str) -> None:
        if value and not getattr(cfg, field_name):
            setattr(cfg, field_name, value)
            cfg.source[field_name] = origin

    # 1. override file
    for key in (
        "slug",
        "title",
        "subtitle",
        "publisher",
        "isbn",
        "language",
        "notes",
        "marker_mode",
        "source",
        "ocr",
    ):
        if data.get(key):
            setattr(cfg, key, str(data[key]))
            cfg.source[key] = "override"
    if data.get("date"):
        cfg.date, cfg.source["date"] = str(data["date"]), "override"
    if data.get("authors"):
        authors = data["authors"]
        cfg.authors = [str(a) for a in (authors if isinstance(authors, list) else [authors])]
        cfg.source["authors"] = "override"
    if data.get("page_label_offset") is not None:
        cfg.page_label_offset = int(data["page_label_offset"])
    cfg.sections = list(data.get("sections") or [])
    cfg.block_types = dict(data.get("block_types") or {})
    cfg.ignore_superscripts = [str(x) for x in (data.get("ignore_superscripts") or [])]
    if not cfg.language:
        cfg.language = "en"

    # 2. PDF metadata
    # a converter's placeholder is not metadata
    meta = {
        k: v for k, v in profile.metadata.items() if str(v).strip().lower() not in _PLACEHOLDERS
    }
    take("title", (meta.get("title") or "").strip(), "pdf-metadata")
    author = (meta.get("author") or "").strip()
    if author and not cfg.authors:
        cfg.authors = [tidy_author(a) for a in re.split(r";| and |&", author) if tidy_author(a)]
        cfg.source["authors"] = "pdf-metadata"

    # 3. copyright page
    if front_text:
        m = _ISBN.search(front_text)
        if m:
            take("isbn", re.sub(r"[- ]", "", m.group(1)), "copyright-page")
        m = _COPYRIGHT_YEAR.search(front_text)
        if m:
            take("date", m.group(1), "copyright-page")
        m = _PRESS.search(front_text)
        if m:
            take("publisher", m.group(1).strip(), "copyright-page")

    # 4. file name, or the name of the folder the parts are in
    guess = {"title": re.sub(r"[_]+", " ", name).strip()} if is_folder else _from_filename(name)
    take("title", guess.get("title", ""), "file-name")
    if not cfg.authors and guess.get("author"):
        cfg.authors = [guess["author"]]
        cfg.source["authors"] = "file-name"
    take("publisher", guess.get("publisher", ""), "file-name")
    take("date", guess.get("date", ""), "file-name")
    take("isbn", guess.get("isbn", ""), "file-name")

    if not cfg.title:
        cfg.title, cfg.source["title"] = Path(name).stem, "file-name"
    # split "Title: Subtitle" for a tidy slug; the full title is kept for display
    if not cfg.slug:
        surname = cfg.authors[0].split()[-1] if cfg.authors else ""
        head = cfg.title.split(":")[0]
        cfg.slug = slugify(f"{surname} {head}", max_words=5)
    return cfg


def meta_yaml(cfg: BookConfig) -> str:
    data: dict = {"title": cfg.full_title, "lang": cfg.language}
    if cfg.authors:
        data["author"] = cfg.authors
    if cfg.publisher:
        data["publisher"] = cfg.publisher
    if cfg.date:
        data["date"] = cfg.date
    if cfg.isbn:
        data["identifier"] = [
            {"scheme": "ISBN-13" if len(cfg.isbn) == 13 else "ISBN-10", "text": cfg.isbn}
        ]
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
