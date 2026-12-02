"""Emit: Pandoc Markdown, one file per section.

Headings are Markdown so that pandoc sees the structure, splits the book
into files and builds the navigation. Everything else is raw HTML, written
here exactly as it should appear in the EPUB. Pandoc therefore cannot alter
a word: no smart punctuation, no list detection on a line that starts
"1. ", no renumbered notes.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from pathlib import Path

from m2e import model as M

_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!<>|~^$\"'&=:@])")
SKIP_ROLES = (M.COVER, "contents", M.NOTES)


@dataclass
class EmitResult:
    files: list[Path] = field(default_factory=list)
    sections: int = 0
    page_ids: dict[str, str] = field(default_factory=dict)  # anchor id -> printed label
    notes: int = 0
    noterefs: int = 0
    chars: int = 0  # letters and digits written, for the coverage check
    garbled: int = 0


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def md_escape(text: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", text)


class Emitter:
    def __init__(self, show_page_numbers: bool = True):
        self.show_page_numbers = show_page_numbers
        self.result = EmitResult()
        self._page_ids: set[str] = set()

    # ---- inline ---------------------------------------------------------

    def _page_anchor(self, label: str) -> str:
        base = "pg-" + (re.sub(r"[^A-Za-z0-9]+", "-", label).strip("-") or "x")
        pid, n = base, 2
        while pid in self._page_ids:
            pid, n = f"{base}-{n}", n + 1
        self._page_ids.add(pid)
        self.result.page_ids[pid] = label
        shown = esc(label) if self.show_page_numbers else ""
        return (
            f'<span class="pagebreak" epub:type="pagebreak" role="doc-pagebreak" '
            f'id="{pid}" title="{html.escape(label)}">{shown}</span>'
        )

    def runs_html(self, runs: list[M.Run], count: bool = True) -> str:
        out: list[str] = []
        for r in runs:
            if r.kind == M.R_PAGEBREAK:
                out.append(self._page_anchor(r.ref))
                continue
            if r.kind == M.R_NOTEREF:
                rid = "r" + r.ref[1:]
                out.append(
                    f'<a class="noteref" epub:type="noteref" role="doc-noteref" '
                    f'id="{rid}" href="#{r.ref}"><sup>{esc(r.text)}</sup></a>'
                )
                self.result.noterefs += 1
                self.result.chars += sum(ch.isalnum() for ch in r.text)
                continue
            if r.kind == M.R_BREAK:
                out.append("<br/>")
                continue
            text = esc(r.text)
            if count:
                self.result.chars += sum(ch.isalnum() for ch in r.text)
                self.result.garbled += sum(
                    1 for ch in r.text if ord(ch) == 0xFFFD or 0xE000 <= ord(ch) <= 0xF8FF
                )
            if r.smallcaps:
                text = f'<span class="sc">{text}</span>'
            if r.sup:
                text = f"<sup>{text}</sup>"
            if r.bold:
                text = f"<strong>{text}</strong>"
            if r.italic:
                text = f"<em>{text}</em>"
            out.append(text)
        return "".join(out)

    def runs_md(self, runs: list[M.Run]) -> str:
        """Inline Markdown for a heading."""
        out: list[str] = []
        text, italic = "", False

        def flush() -> None:
            # Neighbouring italic runs are written as one emphasis: two side
            # by side would put "**" between them, which Markdown reads as
            # the start of bold.
            nonlocal text
            if text:
                t = md_escape(text)
                lead = t[: len(t) - len(t.lstrip())]
                trail = t[len(t.rstrip()) :]
                core = t.strip()
                if core and italic:
                    core = f"*{core}*"
                out.append(lead + core + trail)
            text = ""

        for r in runs:
            if r.kind == M.R_TEXT:
                self.result.chars += sum(ch.isalnum() for ch in r.text)
                if text and r.italic != italic:
                    flush()
                if not text:
                    italic = r.italic
                text += r.text
                continue
            flush()
            if r.kind == M.R_PAGEBREAK:
                out.append(self._page_anchor(r.ref))
            elif r.kind == M.R_NOTEREF:
                out.append(self.runs_html([r]))
        flush()
        return "".join(out).strip()

    def _figure_notes(self, fig: M.Para) -> list[str]:
        """Links to the notes cited inside a table that is kept as an image."""
        refs = [r for r in fig.runs if r.kind == M.R_NOTEREF]
        if not refs:
            return []
        return [f'<p class="table-notes">{" ".join(self.runs_html([r]) for r in refs)}</p>', ""]

    # ---- blocks ---------------------------------------------------------

    def section_markdown(self, sec: M.Section, index: int) -> str:
        sid = f"s{index:02d}"
        attrs = [f"#{sid}"]
        if sec.role:
            attrs.append(f".{sec.role}")
        if sec.epub_type:
            attrs.append(f'epub:type="{sec.epub_type}"')
        # the title replaces the opener's display lines, which the coverage
        # check leaves out of the source count as well
        parts: list[str] = [f"# {md_escape(sec.title)} {{{' '.join(attrs)}}}", ""]
        if sec.byline:
            parts += [f'<p class="byline">{esc(sec.byline)}</p>', ""]

        paras = sec.paras
        i = 0
        hcount = 0
        cls_default = {M.BIBLIO: "hang", M.INDEX: ""}.get(sec.role, "")
        after_break = True  # the paragraph after a heading or figure is set flush
        while i < len(paras):
            p = paras[i]
            if p.kind == M.P_HEADING:
                hcount += 1
                level = min(max(p.level, 2), 4)
                # A page marker cannot sit inside a heading: pandoc copies
                # heading content into the navigation. It goes just before.
                breaks = [r for r in p.runs if r.kind == M.R_PAGEBREAK]
                rest = [r for r in p.runs if r.kind != M.R_PAGEBREAK]
                if breaks:
                    parts += [f'<p class="pagebreak-only">{self.runs_html(breaks)}</p>', ""]
                if any(r.kind == M.R_NOTEREF for r in rest):
                    # A heading that carries a note marker is written as raw
                    # HTML for the same reason; it is then absent from the
                    # table of contents, which lists it without its note.
                    parts += [
                        f'<h{level} id="{sid}-h{hcount}">{self.runs_html(rest)}</h{level}>',
                        "",
                    ]
                else:
                    text = self.runs_md(rest)
                    if text:
                        parts += [f"{'#' * level} {text} {{#{sid}-h{hcount}}}", ""]
                after_break = True
                i += 1
            elif p.kind == M.P_QUOTE:
                inner = []
                while i < len(paras) and paras[i].kind == M.P_QUOTE:
                    inner.append(f"<p>{self.runs_html(paras[i].runs)}</p>")
                    i += 1
                parts += ["<blockquote>\n" + "\n".join(inner) + "\n</blockquote>", ""]
                after_break = True
            elif p.kind == M.P_VERSE:
                # each stanza is a paragraph whose line breaks are kept
                parts += [f'<p class="verse">{self.runs_html(p.runs)}</p>', ""]
                after_break = True
                i += 1
            elif p.kind == M.P_FIGURE:
                caption = ""
                if (
                    i + 1 < len(paras)
                    and paras[i + 1].kind == M.P_CAPTION
                    and paras[i + 1].page == p.page
                ):
                    caption = self.runs_html(paras[i + 1].runs)
                    alt = paras[i + 1].text
                    i += 1
                else:
                    alt = p.alt
                alt = html.escape(re.sub(r"\s+", " ", alt)[:300])
                fig = f'<figure class="figure"><img src="images/{p.image}" alt="{alt}"/>'
                if caption:
                    fig += f"<figcaption>{caption}</figcaption>"
                parts += [fig + "</figure>", ""]
                parts += self._figure_notes(p)
                after_break = True
                i += 1
            elif p.kind == M.P_CAPTION:
                # a caption above its figure
                if (
                    i + 1 < len(paras)
                    and paras[i + 1].kind == M.P_FIGURE
                    and paras[i + 1].page == p.page
                ):
                    f = paras[i + 1]
                    alt = html.escape(re.sub(r"\s+", " ", p.text)[:300])
                    parts += [
                        f'<figure class="figure"><figcaption>{self.runs_html(p.runs)}</figcaption>'
                        f'<img src="images/{f.image}" alt="{alt}"/></figure>',
                        "",
                    ]
                    parts += self._figure_notes(f)
                    i += 2
                else:
                    parts += [f'<p class="caption">{self.runs_html(p.runs)}</p>', ""]
                    i += 1
                after_break = True
            else:
                classes = [c for c in (cls_default, p.cls) if c]
                if p.cls != "pagebreak-only" and not cls_default and sec.role != M.INDEX:
                    if after_break or not p.indent:
                        classes.append("ni")
                attr = f' class="{" ".join(classes)}"' if classes else ""
                # the notice that the text is OCR is ours, not the book's: it
                # stays out of the count that is checked against the source
                body = self.runs_html(p.runs, count=p.cls != "ocr-note")
                parts += [f"<p{attr}>{body}</p>", ""]
                after_break = False
                i += 1

        if sec.notes:
            notes_html = [
                '<section class="notes" epub:type="footnotes" role="doc-endnotes">',
                '<p class="notes-title">Notes</p>',
            ]
            for note in sec.notes:
                rid = "r" + note.id[1:]
                label = esc(note.number)
                if note.linked:
                    lead = f'<a class="backlink" href="#{rid}" role="doc-backlink">{label}.</a> '
                elif note.number.isdigit():
                    lead = f'<span class="backlink">{label}.</span> '
                else:  # printed with a symbol, or with no marker at all
                    lead = f'<span class="backlink">{label}</span> ' if label else ""
                body = "</p>\n<p>".join(self.runs_html(p.runs) for p in note.paras)
                notes_html.append(
                    f'<aside class="note" id="{note.id}" epub:type="footnote" role="doc-footnote"><p>{lead}{body}</p></aside>'
                )
                self.result.notes += 1
                self.result.chars += sum(ch.isalnum() for ch in note.number)
            notes_html.append("</section>")
            parts += ["\n".join(notes_html), ""]
        self.result.sections += 1
        return "\n".join(parts)


def emit_book(book: M.Book, out_dir: Path, show_page_numbers: bool = True) -> EmitResult:
    md_dir = out_dir / "md"
    md_dir.mkdir(parents=True, exist_ok=True)
    for old in md_dir.glob("*.md"):
        old.unlink()
    em = Emitter(show_page_numbers)
    n = 0
    for i, sec in enumerate(book.sections):
        if sec.role in SKIP_ROLES:
            continue
        if not sec.paras and not sec.notes:
            continue
        n += 1
        text = em.section_markdown(sec, i)
        path = md_dir / f"{n:03d}-{sec.role or 'section'}.md"
        path.write_text(text + "\n", encoding="utf-8", newline="\n")
        em.result.files.append(path)
    return em.result
