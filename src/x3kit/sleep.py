"""Turn any picture into a CrossPoint sleep screen.

CrossPoint wants an *uncompressed 24-bit BMP* at the panel's native size
(528x792 on the X3). Anything else (paletted, RLE-compressed, a PNG renamed
to .bmp, wrong size) makes the firmware silently fall back to its "Dark"
screen, so we write the file ourselves and check the header afterwards.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageOps

from .device import SLEEP_DIR, SLEEP_SINGLE, X3, DeviceProfile

try:  # HEIC/HEIF photos from phones
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # pragma: no cover - optional
    pass

IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff",
    ".heic", ".heif", ".avif",
}

ANCHORS = {
    "center": (0.5, 0.5),
    "top": (0.5, 0.0),
    "bottom": (0.5, 1.0),
    "left": (0.0, 0.5),
    "right": (1.0, 0.5),
}

LEVEL_CHOICES = (2, 4, 16, 256)


@dataclass
class SleepOptions:
    mode: str = "crop"                 # "crop" (fill the screen) or "fit" (letterbox)
    anchor: str = "center"             # crop anchor, see ANCHORS
    focus: tuple[float, float] | None = None  # (x, y) 0..1, overrides anchor
    border: str = "white"              # letterbox colour in fit mode
    rotate: str = "none"               # none | auto | cw | ccw
    autocontrast: bool = True
    gamma: float = 1.0                 # >1 darkens midtones, <1 lightens
    levels: int = 4                    # gray levels in the output (2, 4, 16, 256)
    dither: bool = True                # Floyd-Steinberg when reducing levels
    invert: bool = False
    trim: bool = False                 # cut away solid-colour borders first

    def centering(self) -> tuple[float, float]:
        if self.focus is not None:
            x, y = self.focus
            return (min(max(x, 0.0), 1.0), min(max(y, 0.0), 1.0))
        try:
            return ANCHORS[self.anchor]
        except KeyError:
            raise ValueError(f"unknown anchor {self.anchor!r}; choose from {', '.join(ANCHORS)}") from None


def load_image(path: str | Path) -> Image.Image:
    """Open an image upright (EXIF orientation applied), first frame only."""
    img = Image.open(path)
    img.seek(0)
    img = ImageOps.exif_transpose(img)
    img.load()
    return img


def _flatten(img: Image.Image, background: str) -> Image.Image:
    """Grayscale, with any transparency composited onto `background`."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, background)
        img = Image.alpha_composite(bg, rgba)
    return img.convert("L")


def _rotate(img: Image.Image, how: str) -> Image.Image:
    if how == "none":
        return img
    if how == "auto":
        if img.width <= img.height:
            return img
        how = "cw"
    if how == "cw":
        return img.transpose(Image.Transpose.ROTATE_270)
    if how == "ccw":
        return img.transpose(Image.Transpose.ROTATE_90)
    raise ValueError(f"unknown rotate option {how!r}")


def trim_borders(img: Image.Image, tolerance: int = 16, min_cover: float = 0.03) -> Image.Image:
    """Crop away a uniform border (the most common colour around the edges).

    A row/column counts as content when more than `min_cover` of its pixels differ
    from the border colour, so a few stray edge pixels don't stop the trim.
    """
    gray = img.convert("L")
    w, h = gray.size
    hist = [0] * 256
    for box in ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h)):
        for i, n in enumerate(gray.crop(box).histogram()):
            hist[i] += n
    bg = Image.new("L", gray.size, max(range(256), key=hist.__getitem__))
    diff = ImageChops.difference(gray, bg).point(lambda v: 255 if v > tolerance else 0)
    cols = diff.resize((diff.width, 1), Image.Resampling.BOX).tobytes()
    rows = diff.resize((1, diff.height), Image.Resampling.BOX).tobytes()
    limit = 255 * min_cover
    xs = [i for i, v in enumerate(cols) if v > limit]
    ys = [i for i, v in enumerate(rows) if v > limit]
    if not xs or not ys:
        return img
    box = (xs[0], ys[0], xs[-1] + 1, ys[-1] + 1)
    if (box[2] - box[0]) < img.width * 0.1 or (box[3] - box[1]) < img.height * 0.1:
        return img
    return img.crop(box)


def _gray_palette(levels: int) -> Image.Image:
    grays = [round(i * 255 / (levels - 1)) for i in range(levels)]
    flat: list[int] = []
    for g in grays:
        flat += [g, g, g]
    flat += flat[-3:] * (256 - levels)  # pad with the last colour
    pal = Image.new("P", (1, 1))
    pal.putpalette(flat)
    return pal


def reduce_levels(img: Image.Image, levels: int, dither: bool = True) -> Image.Image:
    """Reduce an "L" image to `levels` evenly spaced grays."""
    if levels >= 256:
        return img
    if levels < 2:
        raise ValueError("levels must be at least 2")
    if not dither:
        step = 255 / (levels - 1)
        return img.point(lambda v: round(round(v / step) * step))
    mode = Image.Dither.FLOYDSTEINBERG
    out = img.convert("RGB").quantize(palette=_gray_palette(levels), dither=mode)
    return out.convert("L")


def prepare(img: Image.Image, opts: SleepOptions) -> Image.Image:
    """Grayscale, transparency flattened, borders trimmed and rotated (before sizing)."""
    gray = _flatten(img, opts.border if opts.mode == "fit" else "white")
    if opts.trim:
        gray = trim_borders(gray)
    return _rotate(gray, opts.rotate)


def crop_size(src: tuple[int, int], device: DeviceProfile) -> tuple[float, float]:
    """Size of the region of `src` that crop mode keeps."""
    sw, sh = src
    target = device.width / device.height
    if sw / sh > target:
        return (sh * target, sh)
    return (sw, sw / target)


def render(img: Image.Image, device: DeviceProfile = X3, opts: SleepOptions | None = None) -> Image.Image:
    """Return the processed grayscale ("L") image at the device's exact size."""
    opts = opts or SleepOptions()
    return finish(prepare(img, opts), device, opts)


def finish(gray: Image.Image, device: DeviceProfile, opts: SleepOptions) -> Image.Image:
    """Size, tone and reduce an image that went through prepare()."""
    if opts.mode == "crop":
        out = ImageOps.fit(gray, device.size, Image.Resampling.LANCZOS, centering=opts.centering())
    elif opts.mode == "fit":
        fill = 0 if opts.border == "black" else 255
        out = ImageOps.pad(gray, device.size, Image.Resampling.LANCZOS, color=fill,
                           centering=opts.centering())
    else:
        raise ValueError(f"unknown mode {opts.mode!r}; use 'crop' or 'fit'")

    if opts.autocontrast:
        out = ImageOps.autocontrast(out, cutoff=1)
    if opts.gamma and abs(opts.gamma - 1.0) > 1e-6:
        g = opts.gamma
        out = out.point(lambda v: round(255 * (v / 255) ** g))
    if opts.invert:
        out = ImageOps.invert(out)
    if opts.levels < 256:
        # flat paper-white / ink-black areas stay clean instead of getting stray dither dots
        out = out.point(lambda v: 255 if v >= 248 else 0 if v <= 7 else v)
    return reduce_levels(out, opts.levels, opts.dither)


def save_bmp(img: Image.Image, path: str | Path, device: DeviceProfile | None = None) -> Path:
    """Write an uncompressed 24-bit BMP and verify the header."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, format="BMP")
    check_bmp(path, device)
    return path


def bmp_info(path: str | Path) -> dict:
    with open(path, "rb") as fh:
        head = fh.read(54)
    if len(head) < 54 or head[:2] != b"BM":
        raise ValueError(f"{path}: not a BMP file")
    width, height = struct.unpack_from("<ii", head, 18)
    bpp, compression = struct.unpack_from("<HI", head, 28)
    return {"width": width, "height": abs(height), "bpp": bpp, "compression": compression}


def check_bmp(path: str | Path, device: DeviceProfile | None = None) -> None:
    """Raise ValueError unless `path` is a BMP CrossPoint will show."""
    info = bmp_info(path)
    problems = []
    if info["bpp"] != 24:
        problems.append(f"{info['bpp']}-bit (needs 24-bit)")
    if info["compression"] != 0:
        problems.append("compressed (needs uncompressed)")
    if device and (info["width"], info["height"]) != device.size:
        problems.append(f"{info['width']}x{info['height']} (needs {device.width}x{device.height})")
    if problems:
        raise ValueError(f"{path}: " + ", ".join(problems))


def unique_path(directory: Path, stem: str, suffix: str = ".bmp") -> Path:
    candidate = directory / f"{stem}{suffix}"
    n = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{n}{suffix}"
        n += 1
    return candidate


def sd_target(sd_root: str | Path, single: bool = False) -> Path:
    """Where sleep images go on a CrossPoint SD card."""
    root = Path(sd_root)
    return root / SLEEP_SINGLE if single else root / SLEEP_DIR


def convert(src: str | Path, dest: str | Path, device: DeviceProfile = X3,
            opts: SleepOptions | None = None) -> Path:
    """Convert one picture file to a sleep-screen BMP at `dest`."""
    return save_bmp(render(load_image(src), device, opts), dest, device)


def test_pattern(device: DeviceProfile = X3, opts: SleepOptions | None = None) -> Image.Image:
    """A card with gray steps and a smooth ramp, to see how the panel shows grays."""
    from PIL import ImageDraw

    w, h = device.size
    img = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(img)
    margin = 24
    steps = 8
    band_h = (h // 2 - 2 * margin) // steps
    for i in range(steps):
        g = round(i * 255 / (steps - 1))
        y = margin + i * band_h
        draw.rectangle([margin, y, w - margin, y + band_h - 4], fill=g, outline=0)
        draw.text((margin + 8, y + 6), f"{g}", fill=255 if g < 128 else 0)
    ramp_top = h // 2 + margin
    ramp_bot = h - 3 * margin
    for x in range(margin, w - margin):
        g = round((x - margin) * 255 / (w - 2 * margin - 1))
        draw.line([x, ramp_top, x, ramp_bot], fill=g)
    draw.text((margin, h - 2 * margin), f"x3kit test pattern {w}x{h}", fill=0)
    opts = opts or SleepOptions()
    return reduce_levels(img, opts.levels, opts.dither)
