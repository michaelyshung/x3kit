"""Convert text PDFs into reflowable EPUBs sized for the Xteink X3."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pymupdf
from PIL import Image, ImageOps

from ..device import X3, DeviceProfile
from .extract import extract, render_cover, to_jpeg
from .structure import Heading, Paragraph, build_elements, make_chapters
from .writer import write_epub

__all__ = ["ConvertResult", "convert_pdf", "guess_metadata"]

_JUNK_TITLE = re.compile(r"^(microsoft (word|powerpoint)|untitled|document\d*$)|\.(docx?|pdf|odt|rtf|tex)$",
                         re.I)


@dataclass
class ConvertResult:
    path: Path
    title: str
    author: str | None
    chapters: list[str]
    chapter_method: str
    pages: int
    paragraphs: int
    images: int
    warnings: list[str] = field(default_factory=list)


def _title_from_filename(path: Path) -> str:
    return re.sub(r"[_]+", " ", path.stem).strip() or "Untitled"


def guess_metadata(doc: pymupdf.Document, path: Path) -> tuple[str, str | None]:
    meta = doc.metadata or {}
    title = (meta.get("title") or "").strip()
    if not title or _JUNK_TITLE.search(title):
        title = _title_from_filename(path)
    author = (meta.get("author") or "").strip() or None
    return title, author


def _cover_from_image(path: str | Path, device: DeviceProfile) -> bytes:
    img = ImageOps.exif_transpose(Image.open(path))
    return to_jpeg(img, device.width, device.height, quality=88)[0]


def convert_pdf(
    pdf_path: str | Path,
    out_path: str | Path | None = None,
    *,
    title: str | None = None,
    author: str | None = None,
    lang: str = "en",
    cover: str | Path | None | bool = None,
    device: DeviceProfile = X3,
    progress: Callable[[int, int], None] | None = None,
) -> ConvertResult:
    """Convert `pdf_path` to an EPUB.

    cover: None/True = render the first page, a path = use that image, False = no cover.
    progress(done, total) is called once per page during extraction.
    """
    pdf_path = Path(pdf_path)
    out = Path(out_path) if out_path else pdf_path.with_suffix(".epub")
    if out.is_dir():
        out = out / f"{pdf_path.stem}.epub"

    doc = pymupdf.open(pdf_path)
    try:
        if doc.needs_pass:
            raise ValueError(f"{pdf_path.name} is password-protected")
        guessed_title, guessed_author = guess_metadata(doc, pdf_path)
        title = title or guessed_title
        author = author or guessed_author

        pages = extract(doc, device.width, device.height, progress=progress)

        elements, warnings = build_elements(pages)
        if not elements:
            raise ValueError(f"{pdf_path.name}: no text or images found")
        if not any(isinstance(e, Paragraph) for e in elements):
            warnings.append("no text layer found at all - this PDF looks fully scanned")

        chapters, method = make_chapters(elements, doc.get_toc(), title)

        if cover is False:
            cover_jpeg = None
        elif cover in (None, True):
            cover_jpeg = render_cover(doc, device.width, device.height)
        else:
            cover_jpeg = _cover_from_image(cover, device)

        write_epub(chapters, out, title=title, author=author, lang=lang, cover_jpeg=cover_jpeg)
        return ConvertResult(
            path=out,
            title=title,
            author=author,
            chapters=[c.title for c in chapters],
            chapter_method=method,
            pages=doc.page_count,
            paragraphs=sum(isinstance(e, Paragraph) for e in elements),
            images=sum(1 for e in elements if not isinstance(e, (Paragraph, Heading))),
            warnings=warnings,
        )
    finally:
        doc.close()
