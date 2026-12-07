"""Write chapters out as an EPUB 3 (with an EPUB 2 NCX for older readers)."""

from __future__ import annotations

import html
import re
import uuid
from pathlib import Path

from ebooklib import epub

from .structure import Chapter, Element, Figure, Heading, Paragraph, Run, split_large

CSS = """\
body { margin: 0; padding: 0; }
p { margin: 0; text-indent: 1.2em; text-align: justify; }
h1 + p, h2 + p, h3 + p, h4 + p, div.fig + p { text-indent: 0; }
h1, h2, h3, h4 { text-align: left; font-weight: bold; margin: 1em 0 0.5em 0; text-indent: 0; }
h1 { font-size: 1.5em; }
h2 { font-size: 1.3em; }
h3 { font-size: 1.15em; }
h4 { font-size: 1em; }
div.fig { text-align: center; margin: 0.6em 0; text-indent: 0; }
div.fig img { max-width: 100%; }
div.page { text-align: center; margin: 0; page-break-before: always; page-break-after: always; }
div.page img { max-width: 100%; max-height: 100%; }
"""

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")


def _clean(text: str) -> str:
    return _CONTROL.sub("", text)


def _esc(text: str) -> str:
    return html.escape(_clean(text), quote=True)


def _merge_runs(runs: list[Run]) -> list[Run]:
    out: list[Run] = []
    for r in runs:
        if not r.text:
            continue
        if out and (out[-1].bold, out[-1].italic, out[-1].sup) == (r.bold, r.italic, r.sup):
            out[-1] = Run(out[-1].text + r.text, r.bold, r.italic, r.sup)
        else:
            out.append(Run(r.text, r.bold, r.italic, r.sup))
    return out


def paragraph_html(par: Paragraph) -> str:
    runs = _merge_runs(par.runs)
    # collapse whitespace across run boundaries
    parts = []
    prev_space = True
    for r in runs:
        t = re.sub(r"\s+", " ", _clean(r.text))
        if prev_space:
            t = t.lstrip(" ")
        if not t:
            continue
        prev_space = t.endswith(" ")
        parts.append((t, r))
    if parts:
        t, r = parts[-1]
        parts[-1] = (t.rstrip(" "), r)
    all_bold = bool(parts) and all(r.bold for t, r in parts if t.strip())
    out = []
    for t, r in parts:
        s = html.escape(t, quote=False)
        if r.sup:
            s = f"<sup>{s}</sup>"
        if r.italic:
            s = f"<em>{s}</em>"
        if r.bold and not all_bold:
            s = f"<strong>{s}</strong>"
        out.append(s)
    body = "".join(out).strip()
    if all_bold and body:
        body = f"<strong>{body}</strong>"
    return f"<p>{body}</p>" if body else ""


def element_html(e: Element, image_names: dict[int, str]) -> str:
    if isinstance(e, Paragraph):
        return paragraph_html(e)
    if isinstance(e, Heading):
        attr = f' id="{e.id}"' if e.id else ""
        return f"<h{e.level}{attr}>{_esc(e.text)}</h{e.level}>"
    if isinstance(e, Figure):
        cls = "page" if e.image.full_page else "fig"
        name = image_names[id(e.image)]
        return f'<div class="{cls}"><img src="../images/{name}" alt=""/></div>'
    return ""


def write_epub(
    chapters: list[Chapter],
    out_path: str | Path,
    *,
    title: str,
    author: str | None,
    lang: str = "en",
    cover_jpeg: bytes | None = None,
    identifier: str | None = None,
) -> Path:
    out_path = Path(out_path)
    book = epub.EpubBook()
    book.set_identifier(identifier or f"urn:uuid:{uuid.uuid4()}")
    book.set_title(_clean(title))
    book.set_language(lang)
    if author:
        book.add_author(_clean(author))

    if cover_jpeg:
        book.set_cover("images/cover.jpg", cover_jpeg, create_page=True)

    css = epub.EpubItem(uid="style", file_name="style/main.css", media_type="text/css",
                        content=CSS.encode())
    book.add_item(css)

    # images
    image_names: dict[int, str] = {}
    for ch in chapters:
        for e in ch.elements:
            if isinstance(e, Figure) and id(e.image) not in image_names:
                name = f"img{len(image_names) + 1:04d}.jpg"
                image_names[id(e.image)] = name
                book.add_item(epub.EpubImage(uid=f"img{len(image_names)}", file_name=f"images/{name}",
                                             media_type="image/jpeg", content=e.image.data))

    spine: list = ["cover"] if cover_jpeg else []
    toc: list = []
    n = 0
    for ci, ch in enumerate(chapters, 1):
        first_file = None
        section_files: dict[int, str] = {}
        for pi, part in enumerate(split_large(ch.elements)):
            n += 1
            fname = f"text/ch{ci:03d}{'' if pi == 0 else f'_{pi + 1}'}.xhtml"
            body = "\n".join(h for h in (element_html(e, image_names) for e in part) if h)
            if not body:
                body = "<p></p>"
            doc = epub.EpubHtml(title=_clean(ch.title), file_name=fname, lang=lang, uid=f"ch{n}")
            doc.content = f"<html><head><title>{_esc(ch.title)}</title></head><body>{body}</body></html>"
            doc.add_link(href="../style/main.css", rel="stylesheet", type="text/css")
            book.add_item(doc)
            if not doc.get_content():  # ebooklib returns b"" instead of raising on bad markup
                raise RuntimeError(f"could not build {fname} for chapter {ch.title!r}")
            spine.append(doc)
            first_file = first_file or fname
            for e in part:
                if isinstance(e, Heading) and e.id:
                    section_files[id(e)] = fname
        link = epub.Link(first_file, _clean(ch.title), f"toc{ci}")
        subs = [
            epub.Link(f"{section_files[id(h)]}#{h.id}", _clean(t), f"toc{ci}_{si}")
            for si, (t, h) in enumerate(ch.sections, 1) if id(h) in section_files
        ]
        toc.append((epub.Section(_clean(ch.title), first_file), subs) if subs else link)

    book.toc = toc
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = spine
    out_path.parent.mkdir(parents=True, exist_ok=True)
    epub.write_epub(str(out_path), book, {"epub3_pages": False})
    return out_path
