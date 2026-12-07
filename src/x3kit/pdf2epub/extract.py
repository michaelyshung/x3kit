"""Pull text lines (with font info) and images out of a PDF with PyMuPDF."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass, field

import pymupdf
from PIL import Image

# span["flags"] bits (PyMuPDF)
SUPERSCRIPT = 1
ITALIC = 2
BOLD = 16

MIN_IMAGE_PX = 80          # smaller images are treated as decoration
SCANNED_PAGE_MAX_CHARS = 10


@dataclass
class Span:
    text: str
    size: float
    bold: bool = False
    italic: bool = False
    sup: bool = False


@dataclass
class Line:
    spans: list[Span]
    bbox: tuple[float, float, float, float]
    page: int
    block: int  # block index on the page, used to tell paragraphs apart

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)

    @property
    def size(self) -> float:
        """Character-weighted dominant font size of the line."""
        weights: dict[float, int] = {}
        for s in self.spans:
            n = len(s.text.strip())
            if n:
                key = round(s.size * 2) / 2
                weights[key] = weights.get(key, 0) + n
        if not weights:
            return round(self.spans[0].size * 2) / 2 if self.spans else 0.0
        return max(weights, key=weights.get)

    @property
    def all_bold(self) -> bool:
        spans = [s for s in self.spans if s.text.strip()]
        return bool(spans) and all(s.bold for s in spans)

    @property
    def x0(self) -> float:
        return self.bbox[0]

    @property
    def y0(self) -> float:
        return self.bbox[1]

    @property
    def x1(self) -> float:
        return self.bbox[2]

    @property
    def y1(self) -> float:
        return self.bbox[3]


@dataclass
class PageImage:
    data: bytes             # JPEG bytes, grayscale, already sized for the device
    width: int
    height: int
    bbox: tuple[float, float, float, float]
    page: int
    key: str                # identity of the source image, used to spot repeated logos
    full_page: bool = False


@dataclass
class PageContent:
    number: int
    width: float
    height: float
    items: list[Line | PageImage] = field(default_factory=list)
    scanned: bool = False

    @property
    def lines(self) -> list[Line]:
        return [i for i in self.items if isinstance(i, Line)]


def _is_bold(span: dict) -> bool:
    font = span.get("font", "").lower()
    return bool(span["flags"] & BOLD) or "bold" in font or "black" in font or "heavy" in font


def _is_italic(span: dict) -> bool:
    font = span.get("font", "").lower()
    return bool(span["flags"] & ITALIC) or "italic" in font or "oblique" in font


def to_jpeg(img: Image.Image, max_w: int, max_h: int, quality: int = 85) -> tuple[bytes, int, int]:
    img = img.convert("L")
    img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), img.width, img.height


def render_region(page: pymupdf.Page, rect: pymupdf.Rect, max_w: int, max_h: int,
                  native_w: int | None = None) -> tuple[bytes, int, int]:
    """Render part of a page to a grayscale JPEG no larger than max_w x max_h."""
    target_w = min(max_w, native_w or max_w)
    fit = min(target_w / max(rect.width, 1), max_h / max(rect.height, 1))
    zoom = min(fit * 2, 8.0)  # render at 2x, then downsample for clean edges
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=rect, colorspace=pymupdf.csGRAY,
                          alpha=False)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    return to_jpeg(img, target_w, max_h)


LEADER_RE = re.compile(r"(?:\s*[.\u2026·_]){5,}\s*(?:\d{1,4}\b|[ivxlc]{1,6}\b)?")


def _strip_leaders(line: Line) -> None:
    """Drop table-of-contents dot leaders and the page number after them."""
    for s in line.spans:
        if "...." in s.text or "\u2026\u2026" in s.text or "_____" in s.text:
            s.text = LEADER_RE.sub(" ", s.text)


def _merge_same_baseline(items: list, page_width: float) -> list:
    """Join line fragments that sit side by side on the same baseline.

    Tab-separated text (list labels like "(a)", justified runs, form-like layouts)
    often comes out as separate blocks; reading them as one line keeps paragraphs whole.
    """
    out: list = []
    max_gap = page_width * 0.25
    for it in items:
        if isinstance(it, Line):
            h = it.y1 - it.y0
            cy = (it.y0 + it.y1) / 2
            for prev in reversed(out[-8:]):
                if not isinstance(prev, Line):
                    continue
                ph = prev.y1 - prev.y0
                if (abs((prev.y0 + prev.y1) / 2 - cy) < 0.4 * min(h, ph)
                        and prev.x1 <= it.x0 + 1 and it.x0 - prev.x1 < max_gap):
                    if not prev.spans[-1].text.endswith(" "):
                        prev.spans[-1].text += " "
                    prev.spans.extend(it.spans)
                    prev.bbox = (prev.x0, min(prev.y0, it.y0), it.x1, max(prev.y1, it.y1))
                    break
            else:
                out.append(it)
        else:
            out.append(it)
    return out


def _is_multicolumn(blocks: list[dict], width: float) -> bool:
    """True when there are side-by-side columns of text blocks."""
    mid, slack, min_w = width / 2, width * 0.02, width * 0.2
    text = [b["bbox"] for b in blocks if b["type"] == 0 and b["bbox"][2] - b["bbox"][0] > min_w]
    left = [b for b in text if b[2] < mid + slack]
    right = [b for b in text if b[0] > mid - slack]
    if len(left) < 2 or len(right) < 2:
        return False
    overlap = min(max(b[3] for b in left), max(b[3] for b in right)) - max(
        min(b[1] for b in left), min(b[1] for b in right))
    return overlap > 0


def extract_page(page: pymupdf.Page, index: int, max_w: int, max_h: int) -> PageContent:
    content = PageContent(number=index, width=page.rect.width, height=page.rect.height)
    data = page.get_text("dict", sort=False, flags=pymupdf.TEXT_PRESERVE_IMAGES
                         | pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP)
    chars = 0
    image_blocks = []
    for b_idx, block in enumerate(data["blocks"]):
        if block["type"] == 1:
            image_blocks.append((b_idx, block))
            content.items.append(("img", b_idx, block))  # placeholder, resolved below
            continue
        for line in block.get("lines", []):
            spans = []
            for s in line["spans"]:
                text = s["text"].replace(" ", " ")
                if not text:
                    continue
                spans.append(Span(text=text, size=s["size"], bold=_is_bold(s), italic=_is_italic(s),
                                  sup=bool(s["flags"] & SUPERSCRIPT)))
            if not spans or not "".join(sp.text for sp in spans).strip():
                continue
            # writing direction: skip rotated text (margin labels, watermarks)
            dx, dy = line.get("dir", (1, 0))
            if abs(dy) > 0.1:
                continue
            chars += sum(len(sp.text.strip()) for sp in spans)
            content.items.append(Line(spans=spans, bbox=tuple(line["bbox"]), page=index, block=b_idx))

    # Single-column pages: read blocks top to bottom (content-stream order can be arbitrary,
    # e.g. a heading drawn last). Multi-column pages: keep stream order, which normally
    # follows the columns.
    blocks = data["blocks"]
    if not _is_multicolumn(blocks, page.rect.width):
        order = sorted(range(len(blocks)), key=lambda i: (round(blocks[i]["bbox"][1]), blocks[i]["bbox"][0], i))
        rank = {b: r for r, b in enumerate(order)}
        content.items.sort(key=lambda it: rank[it.block if isinstance(it, Line) else it[1]])
        content.items = _merge_same_baseline(content.items, page.rect.width)
    for it in content.items:
        if isinstance(it, Line):
            _strip_leaders(it)

    content.scanned = chars <= SCANNED_PAGE_MAX_CHARS and bool(image_blocks)
    resolved: list[Line | PageImage] = []
    if content.scanned:
        jpg, w, h = render_region(page, page.rect, max_w, max_h)
        resolved.append(PageImage(jpg, w, h, tuple(page.rect), index, key=f"page{index}", full_page=True))
        content.items = resolved
        return content

    for item in content.items:
        if isinstance(item, Line):
            resolved.append(item)
            continue
        _, b_idx, block = item
        rect = pymupdf.Rect(block["bbox"]) & page.rect
        native_w, native_h = block.get("width", 0), block.get("height", 0)
        if rect.is_empty or native_w < MIN_IMAGE_PX or native_h < MIN_IMAGE_PX:
            continue
        if rect.width < 20 or rect.height < 20:  # tiny on the page: bullets, rules, icons
            continue
        jpg, w, h = render_region(page, rect, max_w, max_h, native_w=native_w)
        key = hashlib.sha1(block.get("image", b"") or jpg).hexdigest()
        resolved.append(PageImage(jpg, w, h, tuple(rect), index, key=key))
    content.items = resolved
    return content


def extract(doc: pymupdf.Document, max_w: int, max_h: int, progress=None) -> list[PageContent]:
    pages = []
    total = doc.page_count
    for i, page in enumerate(doc):
        pages.append(extract_page(page, i, max_w, max_h))
        if progress:
            progress(i + 1, total)
    return pages


def render_cover(doc: pymupdf.Document, max_w: int, max_h: int) -> bytes:
    page = doc[0]
    return render_region(page, page.rect, max_w, max_h)[0]
