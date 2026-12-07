"""Build small synthetic PDFs that exercise the converter's heuristics."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw

LOREM = (
    "It was a quiet morning in the harbour town, and the fishing boats rocked gently against "
    "the old stone pier while the gulls argued over scraps. Nobody expected the letter that "
    "arrived on the noon coach, least of all the keeper of the lighthouse, who had not "
    "received post in eleven years. He turned the envelope over twice before opening it."
)

CHAPTERS = ["The Letter", "The Voyage", "The Island"]


def _png(w: int, h: int) -> bytes:
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    d.ellipse([10, 10, w - 10, h - 10], outline="black", width=6)
    d.line([0, 0, w, h], fill="black", width=4)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def make_book_pdf(path: Path, paragraphs_per_chapter: int = 6) -> Path:
    """A5 book: chapter headings, indented paragraphs, running header, page numbers,
    an outline (bookmarks), and a final image-only ("scanned") page."""
    html = ["<h1 style='font-size:22px'>The Test Book</h1><p>A story for testing.</p>"]
    for i, name in enumerate(CHAPTERS, 1):
        html.append(f"<h2 style='font-size:18px'>Chapter {i}: {name}</h2>")
        for j in range(paragraphs_per_chapter):
            html.append(f"<p>{LOREM} (Chapter {i}, paragraph {j + 1}.)</p>")
    css = "p { font-size: 10px; text-indent: 18px; margin: 0; text-align: justify; } h2 { margin-top: 20px; }"
    story = pymupdf.Story(html="".join(html), user_css=css)
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    mediabox = pymupdf.paper_rect("a5")
    where = mediabox + (50, 60, -50, -60)
    more = True
    while more:
        dev = writer.begin_page(mediabox)
        more, _ = story.place(where)
        story.draw(dev)
        writer.end_page()
    writer.close()

    doc = pymupdf.open("pdf", buf.getvalue())
    toc = []
    for pno, page in enumerate(doc):
        if pno > 0:
            page.insert_text((50, 35), "THE TEST BOOK", fontsize=8)
        page.insert_text((page.rect.width / 2 - 5, page.rect.height - 30), str(pno + 1), fontsize=8)
        for i, name in enumerate(CHAPTERS, 1):
            if page.search_for(f"Chapter {i}: {name}"):
                toc.append([1, f"Chapter {i}: {name}", pno + 1])
    # scanned page: just a picture of text, no text layer
    page = doc.new_page(width=mediabox.width, height=mediabox.height)
    page.insert_image(page.rect + (20, 20, -20, -20), stream=_png(400, 560))
    doc.set_toc(toc)
    doc.set_metadata({"title": "The Test Book", "author": "A. Tester"})
    doc.save(path)
    doc.close()
    return path


def make_layout_pdf(path: Path) -> Path:
    """Hand-placed lines: hyphenation, a paragraph across a page break, a figure,
    a bold sub-heading, and a repeated logo image."""
    doc = pymupdf.open()
    logo = _png(120, 120)
    size, lead, left = 11, 14, 72

    def page_with(lines: list[tuple[str, float]], start_y: float = 100, fontname: str = "helv"):
        page = doc.new_page(width=595, height=842)
        page.insert_image(pymupdf.Rect(530, 20, 570, 60), stream=logo)  # logo on every page
        y = start_y
        for text, x in lines:
            if text == "":
                y += lead  # blank line = paragraph gap
                continue
            page.insert_text((x, y), text, fontsize=size, fontname=fontname)
            y += lead
        return page, y

    p1, y = page_with([
        ("Opening paragraph begins here and continues across a line that ends in an exam-", left),
        ("ple of hyphenation so we can see it rejoined into a single word in the output.", left),
        ("", left),
        ("A second paragraph starts after a gap. It is long enough to run all the way to", left),
        ("the bottom of the page and keeps going without any punctuation at the end of", left),
    ])
    p1.insert_text((left, 60), "Section Heading", fontsize=20, fontname="hebo")
    p2, y = page_with([
        ("the page so the converter must join it with this continuation line.", left),
        ("", left),
    ])
    p2.insert_text((left, y + 6), "Bold Subheading", fontsize=size, fontname="hebo")
    y += lead + 10
    p2.insert_image(pymupdf.Rect(left, y, left + 200, y + 150), stream=_png(400, 300))
    y += 170
    p2.insert_text((left, y), "Text after the figure closes the document.", fontsize=size)
    doc.set_metadata({"title": "Microsoft Word - layout.docx"})
    doc.save(path)
    doc.close()
    return path


if __name__ == "__main__":  # python tests/pdfs.py OUTDIR
    import sys

    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out.mkdir(parents=True, exist_ok=True)
    print(make_book_pdf(out / "book.pdf"))
    print(make_layout_pdf(out / "layout.pdf"))
