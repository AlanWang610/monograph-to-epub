"""Post-process the EPUB pandoc wrote: add the page list, check the links.

Pandoc has no option for an EPUB page-list navigation, so it is injected
into the navigation document afterwards. The same pass verifies, against
the files actually in the EPUB, that every note link resolves and every
note links back.
"""

from __future__ import annotations

import html
import posixpath
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

_PAGEBREAK = re.compile(r'<span class="pagebreak"[^>]*?\bid="([^"]+)"[^>]*?\btitle="([^"]*)"')
_ID = re.compile(r'\bid="([^"]+)"')
_HREF = re.compile(r'<a\b[^>]*?\bhref="([^"]+)"')
_NOTEREF = re.compile(r'<a class="noteref"[^>]*?\bid="([^"]+)"[^>]*?\bhref="#([^"]+)"')
_NOTE = re.compile(r'<aside class="note" id="([^"]+)"(.*?)</aside>', re.S)
_BACKLINK = re.compile(r'<a class="backlink" href="#([^"]+)"')
_UNNUMBERED = re.compile(r"-u[0-9]+$")
_SPINE_ITEM = re.compile(r'<itemref\b[^>]*?\bidref="([^"]+)"')
_MANIFEST_ITEM = re.compile(r"<item\b[^>]*?>")


@dataclass
class EpubCheckup:
    pages: int = 0
    files: int = 0
    noterefs: int = 0
    notes: int = 0
    broken_links: list[str] = field(default_factory=list)
    notes_without_backlink: list[str] = field(default_factory=list)
    raw_html_survived: bool = True
    size_bytes: int = 0


def _attr(tag: str, name: str) -> str:
    m = re.search(rf'\b{name}="([^"]*)"', tag)
    return m.group(1) if m else ""


def finish_epub(epub: Path, expected_noterefs: int, expected_notes: int) -> EpubCheckup:
    """Inject the page list into ``epub`` in place and check its links."""
    res = EpubCheckup()
    tmp = epub.with_suffix(".tmp.epub")
    with zipfile.ZipFile(epub) as zin:
        names = zin.namelist()
        opf_name = next(n for n in names if n.endswith(".opf"))
        opf = zin.read(opf_name).decode("utf-8")
        base = posixpath.dirname(opf_name)

        manifest: dict[str, str] = {}
        nav_href = ""
        for tag in _MANIFEST_ITEM.findall(opf):
            item_id, href = _attr(tag, "id"), _attr(tag, "href")
            manifest[item_id] = href
            if "nav" in _attr(tag, "properties").split():
                nav_href = href
        spine = [manifest[i] for i in _SPINE_ITEM.findall(opf) if i in manifest]

        docs: dict[str, str] = {}
        for href in spine:
            name = posixpath.join(base, href) if base else href
            if name in names:
                docs[href] = zin.read(name).decode("utf-8")
        res.files = len(docs)

        # page list, in spine order
        nav_dir = posixpath.dirname(nav_href)
        entries: list[str] = []
        for href, text in docs.items():
            rel = posixpath.relpath(href, nav_dir) if nav_dir else href
            for pid, label in _PAGEBREAK.findall(text):
                entries.append(
                    f'<li><a href="{rel}#{pid}">{html.escape(html.unescape(label))}</a></li>'
                )
        res.pages = len(entries)

        # links
        for href, text in docs.items():
            ids = set(_ID.findall(text))
            for target in _HREF.findall(text):
                if target.startswith("#") and target[1:] not in ids:
                    res.broken_links.append(f"{href}{target}")
            refs = _NOTEREF.findall(text)
            res.noterefs += len(refs)
            for nid, body in _NOTE.findall(text):
                res.notes += 1
                if _UNNUMBERED.search(nid):
                    continue  # printed without a marker: nothing to link back to
                back = _BACKLINK.search(body)
                if not back or back.group(1) not in ids:
                    res.notes_without_backlink.append(f"{href}#{nid}")
        res.raw_html_survived = res.noterefs == expected_noterefs and res.notes == expected_notes

        nav_name = posixpath.join(base, nav_href) if base else nav_href
        nav = zin.read(nav_name).decode("utf-8")
        if entries and 'epub:type="page-list"' not in nav:
            block = (
                '<nav epub:type="page-list" id="page-list" hidden="hidden">\n'
                "<h2>Pages</h2>\n<ol>\n" + "\n".join(entries) + "\n</ol>\n</nav>\n"
            )
            nav = nav.replace("</body>", block + "</body>", 1)

        with zipfile.ZipFile(tmp, "w") as zout:
            # the mimetype entry must come first and be stored uncompressed
            zout.writestr(
                zipfile.ZipInfo("mimetype"), zin.read("mimetype"), compress_type=zipfile.ZIP_STORED
            )
            for name in names:
                if name == "mimetype":
                    continue
                data = nav.encode("utf-8") if name == nav_name else zin.read(name)
                zout.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
    shutil.move(str(tmp), str(epub))
    res.size_bytes = epub.stat().st_size
    return res
