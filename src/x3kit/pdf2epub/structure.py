"""Turn extracted PDF lines into book structure: paragraphs, headings, figures, chapters.

Everything here is heuristic. The goal is a readable reflowable book from a
typical text PDF (novel, report, article), not a faithful copy of the layout.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from dataclasses import dataclass, field

from .extract import Line, PageContent, PageImage, Span

MARGIN_FRACTION = 0.10     # top/bottom band where running headers and footers live
HEADING_RATIO = 1.15       # font size vs body size to count as a heading
MAX_HEADING_WORDS = 25
TERMINAL = tuple('.!?:;"”’)»…')
BULLET_RE = re.compile(r"^\s*([•◦▪●○■□\-–*]|\(?\d{1,3}[.)]|\(?[a-z][.)])\s+")
PAGE_NUM_RE = re.compile(r"^[\W_]*(page\s*)?(#|[ivxlcdm]{1,7})(\s*(of|/)\s*#)?[\W_]*$")


# ---------------------------------------------------------------- elements

@dataclass
class Run:
    text: str
    bold: bool = False
    italic: bool = False
    sup: bool = False


@dataclass
class Paragraph:
    runs: list[Run]
    page: int

    @property
    def text(self) -> str:
        return "".join(r.text for r in self.runs)


@dataclass
class Heading:
    text: str
    level: int
    page: int
    id: str | None = None


@dataclass
class Figure:
    image: PageImage

    @property
    def page(self) -> int:
        return self.image.page


Element = Paragraph | Heading | Figure


@dataclass
class Chapter:
    title: str
    elements: list[Element]
    # (title, heading element) pairs shown as nested entries in the table of contents
    sections: list[tuple[str, Heading]] = field(default_factory=list)


# ---------------------------------------------------------------- helpers

def _norm(text: str) -> str:
    text = re.sub(r"\d+", "#", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def _norm_title(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.lower()).strip()


def _words(text: str) -> int:
    return len(text.split())


def _ends_terminal(text: str) -> bool:
    return text.rstrip().endswith(TERMINAL)


def _starts_lower(text: str) -> bool:
    t = text.lstrip()
    return bool(t) and t[0].islower()


# ---------------------------------------------------------------- page furniture

def _repeat_threshold(n_pages: int) -> int:
    """How many pages something must appear on to count as page furniture (3, fewer for tiny docs)."""
    return max(2, min(3, -(-3 * n_pages // 10)))


def find_furniture(pages: list[PageContent]) -> set[int]:
    """ids of Line objects that are running headers/footers or page numbers."""
    threshold = _repeat_threshold(len(pages))
    seen: Counter[str] = Counter()
    candidates: list[tuple[Line, str]] = []
    for p in pages:
        top, bottom = p.height * MARGIN_FRACTION, p.height * (1 - MARGIN_FRACTION)
        on_page = set()
        for line in p.lines:
            if line.y1 <= top or line.y0 >= bottom:
                key = _norm(line.text)
                candidates.append((line, key))
                on_page.add(key)
        seen.update(on_page)
    out = set()
    for line, key in candidates:
        if PAGE_NUM_RE.match(key) or seen[key] >= threshold:
            out.add(id(line))
    return out


def find_repeated_images(pages: list[PageContent]) -> set[str]:
    counts: Counter[str] = Counter()
    for p in pages:
        counts.update({i.key for i in p.items if isinstance(i, PageImage) and not i.full_page})
    threshold = _repeat_threshold(len(pages))
    return {k for k, c in counts.items() if c >= threshold}


def body_size(lines: list[Line]) -> float:
    weights: Counter[float] = Counter()
    for line in lines:
        for s in line.spans:
            weights[round(s.size * 2) / 2] += len(s.text.strip())
    return weights.most_common(1)[0][0] if weights else 10.0


# ---------------------------------------------------------------- layout stats

@dataclass
class PageGeom:
    left: float
    right: float
    gap: float  # typical gap between consecutive lines of a paragraph


def page_geometry(page: PageContent, lines: list[Line], body: float) -> PageGeom:
    body_lines = [l for l in lines if abs(l.size - body) <= 1]
    if not body_lines:
        body_lines = lines
    if not body_lines:
        return PageGeom(0, page.width, body * 0.3)
    left = Counter(round(l.x0) for l in body_lines).most_common(1)[0][0]
    rights = sorted(l.x1 for l in body_lines)
    right = rights[int(len(rights) * 0.9)] if len(rights) > 3 else rights[-1]
    gaps = []
    for a, b in zip(body_lines, body_lines[1:]):
        g = b.y0 - a.y1
        if -2 < g < body * 2:
            gaps.append(g)
    gap = sorted(gaps)[len(gaps) // 2] if gaps else body * 0.3
    return PageGeom(float(left), right, gap)


# ---------------------------------------------------------------- main pass

def _line_runs(line: Line) -> list[Run]:
    return [Run(s.text, s.bold, s.italic, s.sup) for s in line.spans]


def _append_line(par: Paragraph, line: Line) -> None:
    runs = _line_runs(line)
    last = par.runs[-1]
    tail = last.text.rstrip()
    nxt = line.text.lstrip()
    if tail.endswith("­"):
        last.text = tail[:-1]
    elif (tail.endswith("-") and len(tail) >= 2 and tail[-2].isalpha()
          and nxt[:1].islower()):
        last.text = tail[:-1]  # de-hyphenate "exam-\nple"
    elif tail.endswith(("—", "–", "/")):
        last.text = tail
    else:
        last.text = tail + " "
    runs[0].text = runs[0].text.lstrip()
    par.runs.extend(runs)


def build_elements(pages: list[PageContent]) -> tuple[list[Element], list[str]]:
    """Paragraphs, headings and figures in reading order, plus warnings."""
    warnings: list[str] = []
    furniture = find_furniture(pages)
    repeated = find_repeated_images(pages)
    all_lines = [l for p in pages for l in p.lines if id(l) not in furniture]
    body = body_size(all_lines)

    # heading sizes -> levels (largest = 1)
    heading_sizes = sorted({l.size for l in all_lines if l.size >= body * HEADING_RATIO}, reverse=True)
    level_of = {s: min(i + 1, 3) for i, s in enumerate(heading_sizes)}
    bold_level = min(len(heading_sizes) + 1, 4)

    # how many lines each block has (standalone bold lines may be sub-headings)
    block_lines: Counter[tuple[int, int]] = Counter((l.page, l.block) for l in all_lines)

    elements: list[Element] = []
    par: Paragraph | None = None
    prev: Line | None = None
    prev_geom: PageGeom | None = None
    pending_figs: list[Figure] = []
    drop_cap = ""
    heading_line: Line | None = None  # last line merged into the current heading
    scanned = 0

    def flush() -> None:
        nonlocal par
        if par is not None and par.text.strip():
            elements.append(par)
        par = None
        elements.extend(pending_figs)
        pending_figs.clear()

    for page in pages:
        lines = [l for l in page.lines if id(l) not in furniture]
        geom = page_geometry(page, lines, body)
        for item in page.items:
            if isinstance(item, PageImage):
                if item.key in repeated:
                    continue
                if item.full_page:
                    scanned += 1
                    flush()
                    elements.append(Figure(item))
                elif par is not None:
                    pending_figs.append(Figure(item))  # keep paragraphs whole across figures
                else:
                    flush()
                    elements.append(Figure(item))
                continue
            line = item
            if id(line) in furniture:
                continue
            text = line.text.strip()
            if PAGE_NUM_RE.match(_norm(text)) and _words(text) <= 3 and text.isdigit():
                continue  # stray page number inside the text area

            # ---- headings
            is_big = line.size >= body * HEADING_RATIO
            is_bold_head = (
                not is_big and line.all_bold and block_lines[(line.page, line.block)] <= 2
                and _words(text) <= 12 and not text.endswith((".", ",", ";"))
                and abs(line.size - body) <= 1
            )
            if is_big and len(text) == 1 and text.isalpha():
                drop_cap = text  # decorative initial letter
                prev, prev_geom = None, geom
                continue
            if (is_big and _words(text) <= MAX_HEADING_WORDS) or is_bold_head:
                level = level_of.get(line.size, bold_level) if is_big else bold_level
                last = elements[-1] if elements and par is None and not pending_figs else None
                if (isinstance(last, Heading) and heading_line is not None
                        and heading_line.page == line.page and last.level == level
                        and line.y0 - heading_line.y1 < line.size * 1.5):
                    last.text = f"{last.text} {text}"
                else:
                    flush()
                    elements.append(Heading(re.sub(r"\s+", " ", text), level, line.page))
                heading_line = line
                prev = None
                continue
            heading_line = None

            # ---- body text
            if par is None or _breaks(prev, line, prev_geom, geom, body):
                flush()
                par = Paragraph(_line_runs(line), line.page)
                if drop_cap:
                    par.runs[0].text = drop_cap + par.runs[0].text.lstrip()
                    drop_cap = ""
            else:
                _append_line(par, line)
            prev, prev_geom = line, geom
        # page ends: paragraph stays open so it can continue on the next page
    flush()

    if scanned:
        warnings.append(
            f"{scanned} page(s) have no text layer (scanned?) and were kept as page images; "
            "OCR is not supported"
        )
    return elements, warnings


def _breaks(p: Line | None, l: Line, pg: PageGeom | None, lg: PageGeom, body: float) -> bool:
    """Should line `l` start a new paragraph after line `p`?"""
    if p is None or pg is None:
        return True
    ptext, ltext = p.text.rstrip(), l.text.strip()
    if BULLET_RE.match(ltext):
        return True
    if abs(l.size - p.size) > 1:
        return True
    l_indented = l.x0 > lg.left + 0.8 * body
    p_full = p.x1 >= pg.right - 2 * body

    new_column = l.page != p.page or l.y0 < p.y0 - (p.y1 - p.y0)
    if new_column:
        if not _ends_terminal(ptext) or _starts_lower(ltext):
            return False
        return not (p_full and not l_indented)

    if l.y0 - p.y1 > lg.gap + 0.4 * body:          # extra vertical space
        return True
    if l_indented and l.x0 > p.x0 + 0.8 * body and not BULLET_RE.match(ptext.lstrip()):
        return True                                  # first-line indent (not a hanging list indent)
    width = max(pg.right - pg.left, 1)
    if _ends_terminal(ptext) and p.x1 < pg.right - 3 * body:   # short last line
        return True
    if p.x1 < pg.right - 0.4 * width:                # very short line, e.g. a list or verse
        return True
    return False


# ---------------------------------------------------------------- chapters

CHUNK_CHARS = 40_000


def _element_chars(e: Element) -> int:
    if isinstance(e, Paragraph):
        return len(e.text)
    if isinstance(e, Heading):
        return len(e.text)
    return 200


def _match_heading(elements: list[Element], start: int, page: int, title: str) -> int | None:
    """Index of the heading on `page` (searching from `start`) that best matches `title`."""
    want = _norm_title(title)
    best, best_score = None, 0.0
    for i in range(start, len(elements)):
        e = elements[i]
        if e.page > page:
            break
        if e.page < page or not isinstance(e, Heading):
            continue
        have = _norm_title(e.text)
        if not have:
            continue
        if want == have or (want and (want in have or have in want)):
            score = 1.0
        else:
            score = difflib.SequenceMatcher(None, want, have).ratio()
        if score > best_score:
            best, best_score = i, score
    return best if best_score >= 0.6 else None


def _first_on_page(elements: list[Element], start: int, page: int) -> int | None:
    for i in range(start, len(elements)):
        if elements[i].page >= page:
            return i
    return None


def _assign_ids(chapters: list[Chapter]) -> None:
    n = 0
    for ch in chapters:
        for _, h in ch.sections:
            if h.id is None:
                n += 1
                h.id = f"s{n}"


def chapters_from_toc(elements: list[Element], toc: list[list]) -> list[Chapter] | None:
    entries = [(lvl, title.strip(), page - 1) for lvl, title, page, *_ in toc if page >= 1 and title.strip()]
    if not entries:
        return None
    levels = sorted({e[0] for e in entries})
    top = next((lv for lv in levels if sum(1 for e in entries if e[0] == lv) >= 2), None)
    if top is None:
        return None

    starts: list[tuple[int, str]] = []
    subs: list[tuple[int, str]] = []
    cursor = 0
    for lvl, title, page in entries:
        if lvl == top:
            idx = _match_heading(elements, cursor, page, title)
            if idx is None:
                idx = _first_on_page(elements, cursor, page)
            if idx is None or (starts and idx <= starts[-1][0]):
                continue
            starts.append((idx, title))
            cursor = idx
        elif lvl == top + 1:
            idx = _match_heading(elements, cursor, page, title)
            if idx is not None:
                subs.append((idx, title))
    if len(starts) < 2 and not (starts and starts[0][0] > 0):
        return None

    chapters = []
    if starts[0][0] > 0:
        chapters.append(Chapter("Start", elements[: starts[0][0]]))
    bounds = [s[0] for s in starts] + [len(elements)]
    for (idx, title), end in zip(starts, bounds[1:]):
        ch = Chapter(title, elements[idx:end])
        ch.sections = [(t, elements[i]) for i, t in subs if idx < i < end]
        chapters.append(ch)
    _assign_ids(chapters)
    return chapters


def chapters_from_headings(elements: list[Element]) -> list[Chapter] | None:
    # distinct heading texts per level; a repeated heading (e.g. a logo-like title) is not a chapter
    # and a level where one "chapter" would hold most of the book (headings bunched on a
    # title page, or stray text at the end) is a poor choice.
    texts: dict[int, set[str]] = {}
    positions: dict[int, list[int]] = {}
    for i, e in enumerate(elements):
        if isinstance(e, Heading):
            texts.setdefault(e.level, set()).add(_norm_title(e.text))
            positions.setdefault(e.level, []).append(i)
    n = max(len(elements), 1)

    def largest_share(lv: int) -> float:
        bounds = positions[lv] + [n]
        return max(b - a for a, b in zip(bounds, bounds[1:])) / n

    split = next((lv for lv in sorted(texts)
                  if len(texts[lv]) >= 2 and largest_share(lv) <= 0.7), None)
    if split is None:
        split = next((lv for lv in sorted(texts) if len(texts[lv]) >= 2), None)
    if split is None:
        return None
    chapters: list[Chapter] = []
    current: Chapter | None = None
    front: list[Element] = []
    for e in elements:
        if isinstance(e, Heading) and e.level == split:
            current = Chapter(e.text, [e])
            chapters.append(current)
        elif current is None:
            front.append(e)
        else:
            current.elements.append(e)
            if isinstance(e, Heading) and e.level == split + 1:
                current.sections.append((e.text, e))
    if front and any(_element_chars(e) > 0 for e in front):
        chapters.insert(0, Chapter("Start", front))
    _assign_ids(chapters)
    return chapters


def chapters_by_size(elements: list[Element], title: str) -> list[Chapter]:
    total = sum(_element_chars(e) for e in elements)
    if total <= CHUNK_CHARS:
        return [Chapter(title, elements)]
    chapters, current, size = [], [], 0
    for e in elements:
        current.append(e)
        size += _element_chars(e)
        if size >= CHUNK_CHARS and isinstance(e, Paragraph):
            chapters.append(Chapter(f"Part {len(chapters) + 1}", current))
            current, size = [], 0
    if current:
        chapters.append(Chapter(f"Part {len(chapters) + 1}", current))
    return chapters


def make_chapters(elements: list[Element], toc: list[list], title: str) -> tuple[list[Chapter], str]:
    """Split into chapters; also returns which method was used."""
    chapters = chapters_from_toc(elements, toc) if toc else None
    if chapters:
        return chapters, "pdf outline"
    chapters = chapters_from_headings(elements)
    if chapters:
        return chapters, "headings"
    return chapters_by_size(elements, title), "size"


def split_large(elements: list[Element], limit: int = 60_000) -> list[list[Element]]:
    """Split a chapter into files of at most ~`limit` characters (the reader is memory-bound)."""
    parts, current, size = [], [], 0
    for e in elements:
        c = _element_chars(e)
        if current and size + c > limit:
            parts.append(current)
            current, size = [], 0
        current.append(e)
        size += c
    if current or not parts:
        parts.append(current)
    return parts
