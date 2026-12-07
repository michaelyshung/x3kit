# x3kit

Tools for the **Xteink X3** e-reader running **CrossPoint** firmware:

- **PDF → EPUB**: turns text PDFs (books, articles, reports) into reflowable EPUBs that read
  well on the 3.7" screen.
- **Sleep screens**: turns any picture (JPG, PNG, HEIC, WebP, GIF, TIFF, …) into a sleep-screen BMP
  that CrossPoint will actually show.

There's a command line tool (`x3kit`) and a desktop app (`x3kit-app`).

> A personal hobby project, not affiliated with or endorsed by Xteink or the CrossPoint project.
> It writes files to your SD card, so keep a backup of anything you care about on it.

## What the X3 needs

| | |
|---|---|
| Screen | 528 × 792 portrait, ~259 PPI (the X4 is 480 × 800: use `--device x4`) |
| Books | EPUB 2/3, XTC/XTCH, TXT. No native PDF, hence the converter. |
| Sleep screens | **Uncompressed 24-bit BMP**, 528 × 792. Anything else (paletted, compressed, a PNG renamed to .bmp) makes CrossPoint silently fall back to its *Dark* screen. |
| Where they go | `/.sleep/*.bmp` on the SD card (one picked at random; `/sleep/` also works), or a single `/sleep.bmp` at the card root, which takes priority. Then on the reader: **Settings → Sleep Screen → Custom**. |

## Install

```bash
git clone https://github.com/michaelyshung/x3kit.git
cd x3kit
python3 -m venv .venv
.venv/bin/pip install -e '.[gui,test]'
```

## Command line

```bash
# one PDF -> book.epub next to it (title/author from the PDF, cover = page 1)
x3kit epub book.pdf

# a folder of PDFs into another folder, listing the chapters found
x3kit epub ~/Downloads/papers -o ~/Books -v

# override details
x3kit epub book.pdf -o book.epub --title "The Title" --author "Someone" --cover cover.jpg

# pictures -> straight onto a mounted SD card (writes CARD/.sleep/*.bmp)
x3kit sleep ~/Pictures/wallpapers --sd /media/$USER/SDCARD

# one picture as the card's sleep.bmp, keeping the top of the photo
x3kit sleep photo.heic --sd /media/$USER/SDCARD --single --anchor top

# into a folder; turn landscape shots sideways; cut off white borders
x3kit sleep *.jpg -o x3-sleep --rotate auto --trim

# a gray-level test card, to see how your panel renders grays
x3kit sleep --test-pattern -o /media/$USER/SDCARD/.sleep
```

Sleep-screen options:

- **Fitting:** `--fit` shows the whole picture with `--border white|black` bars instead of cropping. `--anchor` or `--focus X,Y` (0–1) picks which part a crop keeps.
- **Gray levels:** `--levels 2|4|16|256` sets how many grays the output has (default 4, dithered). Add `--no-dither` to posterize instead.
- **Tone:** `--gamma 1.2` darkens midtones, which helps if pictures look washed out on e-ink. `--no-autocontrast` and `--invert` are also available.

## Desktop app

```bash
x3kit-app            # or: x3kit-app some.pdf photo.jpg
```

- **PDF → EPUB tab:** drop PDFs on the list and edit the title and author for each one. Choose where to save, then convert.
- **Sleep screens tab:** drop pictures on the list and you see exactly what the panel will show. **Drag the preview** to move the crop. Then use **Write to SD card** for mounted cards (CrossPoint cards are listed first) or **Save to folder**.

## How the PDF conversion works

Built on PyMuPDF. All of these steps are heuristics:

- **Running headers, footers and page numbers** are removed: text in the top or bottom margin that repeats across pages.
- **Paragraphs** are rebuilt from line spacing, indents and line lengths. Hyphenated words are re-joined, and paragraphs that cross a page break are stitched back together.
- **Headings** are detected from font size, or from bold standalone lines.
- **Chapters** come from the PDF's bookmarks when there are any, then from headings, and otherwise from size. Very long chapters are split into several files, because the reader has little memory.
- **Images** are rendered to grayscale and downsized to fit the screen. Pages with no text layer (scans) are kept as full-page images, with a warning.

Known limits:

- Scanned PDFs get no OCR.
- Tables come out as plain text.
- Footnotes stay inline.
- Vector-drawn charts are dropped.
- Unusual multi-column layouts can come out in the wrong order.

For layout-heavy PDFs (comics, sheet music, textbooks), an XTC page-image conversion would be the better route.

## Tests

```bash
.venv/bin/python -m pytest
```

## Licence

AGPL-3.0-or-later (see [LICENSE](LICENSE)), because x3kit is built on PyMuPDF, which is AGPL.
It comes with no warranty.
