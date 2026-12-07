"""x3kit command line.

    x3kit epub BOOK.pdf [MORE.pdf | FOLDER ...] [-o OUT] [--title T] [--author A]
    x3kit sleep PHOTO.jpg [...] [-o DIR | --sd /media/me/SDCARD [--single]] [options]
    x3kit sleep --test-pattern -o DIR
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .device import DEVICES, SLEEP_DIR, get_device


def _collect(paths: list[str], exts: set[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(f for f in p.iterdir() if f.is_file() and f.suffix.lower() in exts)
        elif p.exists():
            out.append(p)
        else:
            print(f"x3kit: {p}: no such file", file=sys.stderr)
    return out


def _focus(text: str) -> tuple[float, float]:
    try:
        x, y = (float(v) for v in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("use X,Y with values from 0 to 1, e.g. 0.5,0.3") from None
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise argparse.ArgumentTypeError("X and Y must be between 0 and 1")
    return (x, y)


# ------------------------------------------------------------------ epub

def cmd_epub(args: argparse.Namespace) -> int:
    from .pdf2epub import convert_pdf

    device = get_device(args.device)
    pdfs = _collect(args.inputs, {".pdf"})
    if not pdfs:
        print("x3kit: no PDF files given", file=sys.stderr)
        return 2
    many = len(pdfs) > 1
    out_dir = Path(args.output) if args.output and (many or Path(args.output).is_dir()) else None
    if many and args.output and not out_dir.exists():
        out_dir.mkdir(parents=True)
    if many and (args.title or args.cover):
        print("x3kit: --title/--cover apply to a single PDF only", file=sys.stderr)
        return 2

    failed = 0
    for pdf in pdfs:
        if out_dir:
            out = out_dir / f"{pdf.stem}.epub"
        elif args.output:
            out = Path(args.output)
        else:
            out = pdf.with_suffix(".epub")
        if out.exists() and not args.force:
            print(f"skip  {pdf.name}: {out} exists (use --force to overwrite)")
            continue
        cover: object = False if args.no_cover else (args.cover or None)
        try:
            r = convert_pdf(pdf, out, title=args.title, author=args.author, lang=args.lang,
                            cover=cover, device=device)
        except Exception as exc:  # keep going with the other files
            failed += 1
            print(f"FAIL  {pdf.name}: {exc}", file=sys.stderr)
            continue
        print(f"ok    {pdf.name} -> {r.path}")
        print(f"      {r.title!r} by {r.author or 'unknown'}; {r.pages} pages, {r.paragraphs} paragraphs, "
              f"{r.images} images; {len(r.chapters)} chapters (from {r.chapter_method})")
        if args.verbose:
            for t in r.chapters:
                print(f"        - {t}")
        for w in r.warnings:
            print(f"      warning: {w}")
    return 1 if failed else 0


# ------------------------------------------------------------------ sleep

def cmd_sleep(args: argparse.Namespace) -> int:
    from . import sleep

    device = get_device(args.device)
    opts = sleep.SleepOptions(
        mode="fit" if args.fit else "crop",
        anchor=args.anchor,
        focus=args.focus,
        border=args.border,
        rotate=args.rotate,
        autocontrast=not args.no_autocontrast,
        gamma=args.gamma,
        levels=args.levels,
        dither=not args.no_dither,
        invert=args.invert,
        trim=args.trim,
    )

    if args.sd:
        sd = Path(args.sd)
        if not sd.is_dir():
            print(f"x3kit: SD card folder {sd} not found", file=sys.stderr)
            return 2
        out_dir = sd if args.single else sd / SLEEP_DIR
    else:
        out_dir = Path(args.output or "x3-sleep")

    if args.test_pattern:
        dest = sleep.unique_path(out_dir, f"x3kit-test-{args.levels}levels")
        out_dir.mkdir(parents=True, exist_ok=True)
        sleep.save_bmp(sleep.test_pattern(device, opts), dest, device)
        print(f"ok    test pattern -> {dest}")
        return 0

    images = _collect(args.inputs, sleep.IMAGE_EXTS)
    if not images:
        print("x3kit: no images given", file=sys.stderr)
        return 2
    if args.single and len(images) > 1:
        print("x3kit: --single takes exactly one image", file=sys.stderr)
        return 2

    failed = 0
    for img in images:
        if args.single:
            dest = out_dir / "sleep.bmp"
        else:
            dest = sleep.unique_path(out_dir, img.stem)
        try:
            sleep.convert(img, dest, device, opts)
        except Exception as exc:
            failed += 1
            print(f"FAIL  {img.name}: {exc}", file=sys.stderr)
            continue
        print(f"ok    {img.name} -> {dest}")
    if args.sd and not failed:
        print("      On the X3: Settings -> Sleep Screen -> Custom. Eject the card before removing it.")
    return 1 if failed else 0


# ------------------------------------------------------------------ main

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="x3kit", description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", action="version", version=f"x3kit {__version__}")
    ap.add_argument("--device", default="x3", choices=sorted(DEVICES),
                    help="screen size to target (default: x3, 528x792)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("epub", help="convert text PDFs to reflowable EPUB")
    e.add_argument("inputs", nargs="+", help="PDF files or folders of PDFs")
    e.add_argument("-o", "--output", help="output .epub (one input) or folder (several)")
    e.add_argument("--title", help="book title (default: from the PDF or its file name)")
    e.add_argument("--author", help="author (default: from the PDF)")
    e.add_argument("--lang", default="en", help="language code (default: en)")
    e.add_argument("--cover", help="image to use as the cover (default: render page 1)")
    e.add_argument("--no-cover", action="store_true", help="no cover image")
    e.add_argument("-f", "--force", action="store_true", help="overwrite existing EPUBs")
    e.add_argument("-v", "--verbose", action="store_true", help="list chapter titles")
    e.set_defaults(func=cmd_epub)

    s = sub.add_parser("sleep", help="convert pictures to CrossPoint sleep-screen BMPs")
    s.add_argument("inputs", nargs="*", help="image files or folders of images")
    dest = s.add_mutually_exclusive_group()
    dest.add_argument("-o", "--output", help="output folder (default: ./x3-sleep)")
    dest.add_argument("--sd", metavar="CARD", help="SD card root; writes into CARD/.sleep/")
    s.add_argument("--single", action="store_true",
                   help="write a single sleep.bmp (with --sd: at the card root) instead of a folder")
    s.add_argument("--fit", action="store_true", help="show the whole picture with borders instead of cropping")
    s.add_argument("--border", choices=["white", "black"], default="white", help="border colour for --fit")
    s.add_argument("--anchor", default="center", choices=["center", "top", "bottom", "left", "right"],
                   help="which part to keep when cropping (default: center)")
    s.add_argument("--focus", type=_focus, metavar="X,Y",
                   help="crop around this point, as fractions of width/height (overrides --anchor)")
    s.add_argument("--rotate", default="none", choices=["none", "auto", "cw", "ccw"],
                   help="auto = turn landscape pictures sideways to fill the portrait screen")
    s.add_argument("--levels", type=int, default=4, choices=[2, 4, 16, 256],
                   help="gray levels in the output (default: 4, what the panel shows)")
    s.add_argument("--no-dither", action="store_true", help="posterize instead of dithering")
    s.add_argument("--gamma", type=float, default=1.0, help=">1 darkens midtones (try 1.2), <1 lightens")
    s.add_argument("--no-autocontrast", action="store_true", help="keep the original contrast")
    s.add_argument("--trim", action="store_true", help="cut away solid-colour borders before fitting")
    s.add_argument("--invert", action="store_true", help="invert (white on black)")
    s.add_argument("--test-pattern", action="store_true", help="write a gray-level test card instead")
    s.set_defaults(func=cmd_sleep)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
