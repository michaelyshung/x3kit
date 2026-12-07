import re
import zipfile

import pymupdf
import pytest
from ebooklib import epub
import ebooklib

from pdfs import CHAPTERS, make_book_pdf, make_layout_pdf
from x3kit.pdf2epub import convert_pdf
from x3kit.pdf2epub.structure import (
    Heading, Paragraph, Run, chapters_from_headings, find_furniture, split_large,
)
from x3kit.pdf2epub.writer import paragraph_html


def _docs(path):
    book = epub.read_epub(str(path), {"ignore_ncx": True})
    return book, [i for i in book.get_items_of_type(ebooklib.ITEM_DOCUMENT)
                  if i.get_name().startswith("text/")]


def _text(book_docs):
    return "\n".join(d.get_content().decode() for d in book_docs)


@pytest.fixture(scope="module")
def book(tmp_path_factory):
    d = tmp_path_factory.mktemp("book")
    pdf = make_book_pdf(d / "book.pdf")
    result = convert_pdf(pdf, d / "book.epub")
    return result


@pytest.fixture(scope="module")
def layout(tmp_path_factory):
    d = tmp_path_factory.mktemp("layout")
    pdf = make_layout_pdf(d / "layout.pdf")
    return convert_pdf(pdf, d / "layout.epub")


def test_book_metadata_and_chapters_from_outline(book):
    assert book.title == "The Test Book"
    assert book.author == "A. Tester"
    assert book.chapter_method == "pdf outline"
    assert book.chapters[1:] == [f"Chapter {i}: {n}" for i, n in enumerate(CHAPTERS, 1)]


def test_book_paragraphs_survive_page_breaks(book):
    _, docs = _docs(book.path)
    html = _text(docs)
    for i in range(1, len(CHAPTERS) + 1):
        for j in range(1, 7):
            # each source paragraph ends up as exactly one <p> ending with its marker
            assert len(re.findall(rf"<p>It was a quiet morning[^<]*\(Chapter {i}, paragraph {j}\.\)</p>", html)) == 1


def test_book_running_header_and_page_numbers_removed(book):
    _, docs = _docs(book.path)
    html = _text(docs)
    assert "THE TEST BOOK" not in html
    assert not re.search(r"<p>\d+</p>", html)


def test_book_scanned_page_kept_as_image_with_warning(book):
    assert any("no text layer" in w for w in book.warnings)
    _, docs = _docs(book.path)
    assert 'class="page"' in _text(docs)


def test_epub_structure(book):
    with zipfile.ZipFile(book.path) as z:
        names = z.namelist()
        assert names[0] == "mimetype"
        assert z.read("mimetype") == b"application/epub+zip"
        assert z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
        assert any(n.endswith("toc.ncx") for n in names)
        assert any(n.endswith("nav.xhtml") for n in names)
        assert any(n.endswith("cover.jpg") for n in names)
        # images are small enough for the reader
        from io import BytesIO

        from PIL import Image

        for n in names:
            if n.endswith(".jpg"):
                im = Image.open(BytesIO(z.read(n)))
                assert im.width <= 528 and im.height <= 792
                assert im.mode == "L"


def test_layout_dehyphenation_and_continuation(layout):
    _, docs = _docs(layout.path)
    html = _text(docs)
    assert "an example of hyphenation" in html
    assert "end of the page so the converter must join it" in html
    assert html.count("<p>") == 3


def test_layout_heading_order_logo_and_figure(layout):
    assert layout.title == "layout"  # junk "Microsoft Word - ..." title replaced by file name
    _, docs = _docs(layout.path)
    html = _text(docs)
    assert html.index("<h1>Section Heading</h1>") < html.index("Opening paragraph")
    assert re.search(r"<h2>Bold Subheading</h2>", html)
    assert html.count("<img") == 1  # the logo repeated on every page is dropped


def test_password_protected_pdf_fails_cleanly(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret")
    p = tmp_path / "locked.pdf"
    doc.save(p, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="pw")
    with pytest.raises(ValueError, match="password"):
        convert_pdf(p, tmp_path / "locked.epub")


def test_no_toc_uses_headings(tmp_path):
    doc = pymupdf.open()
    for i in range(3):
        page = doc.new_page()
        page.insert_text((72, 90), f"Part {i + 1}", fontsize=20)
        page.insert_text((72, 130), f"Body text for part {i + 1} goes here.", fontsize=11)
    p = tmp_path / "parts.pdf"
    doc.save(p)
    r = convert_pdf(p, tmp_path / "parts.epub", cover=False)
    assert r.chapter_method == "headings"
    assert r.chapters == ["Part 1", "Part 2", "Part 3"]


def test_paragraph_html_escapes_and_styles():
    par = Paragraph([Run("a < b & "), Run("bold", bold=True), Run(" and "), Run("it", italic=True)], 0)
    assert paragraph_html(par) == "<p>a &lt; b &amp; <strong>bold</strong> and <em>it</em></p>"


def test_chapters_from_headings_skips_repeated_titles():
    els = [Heading("LOGO", 1, 0), Paragraph([Run("x")], 0), Heading("LOGO", 1, 1),
           Heading("One", 2, 1), Paragraph([Run("y")], 1), Heading("Two", 2, 2), Paragraph([Run("z")], 2)]
    chapters = chapters_from_headings(els)
    assert [c.title for c in chapters] == ["Start", "One", "Two"]


def test_split_large():
    els = [Paragraph([Run("x" * 1000)], 0) for _ in range(10)]
    parts = split_large(els, limit=3500)
    assert [len(p) for p in parts] == [3, 3, 3, 1]
