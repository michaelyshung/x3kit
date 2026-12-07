import struct

import pytest
from PIL import Image, ImageDraw

from x3kit import sleep
from x3kit.device import X3, X4


def _gray_values(img):
    return set(img.tobytes())


def gradient(w=1200, h=800, mode="RGB"):
    return Image.linear_gradient("L").resize((w, h)).convert(mode)


@pytest.mark.parametrize("device", [X3, X4])
def test_bmp_is_uncompressed_24bit_at_device_size(tmp_path, device):
    out = sleep.save_bmp(sleep.render(gradient(), device), tmp_path / "a.bmp", device)
    raw = out.read_bytes()
    assert raw[:2] == b"BM"
    w, h = struct.unpack_from("<ii", raw, 18)
    bpp, comp = struct.unpack_from("<HI", raw, 28)
    assert (w, abs(h), bpp, comp) == (device.width, device.height, 24, 0)
    sleep.check_bmp(out, device)


def test_check_bmp_rejects_paletted_and_wrong_size(tmp_path):
    p = tmp_path / "p.bmp"
    Image.new("P", (528, 792)).save(p)
    with pytest.raises(ValueError, match="needs 24-bit"):
        sleep.check_bmp(p, X3)
    q = tmp_path / "q.bmp"
    Image.new("RGB", (100, 100)).save(q)
    with pytest.raises(ValueError, match="needs 528x792"):
        sleep.check_bmp(q, X3)


@pytest.mark.parametrize("levels,expected", [(2, {0, 255}), (4, {0, 85, 170, 255}), (16, None)])
def test_levels(levels, expected):
    out = sleep.render(gradient(), X3, sleep.SleepOptions(levels=levels))
    vals = _gray_values(out)
    allowed = {round(i * 255 / (levels - 1)) for i in range(levels)}
    assert vals <= allowed
    if expected:
        assert vals == expected


def test_no_dither_posterizes():
    out = sleep.render(gradient(), X3, sleep.SleepOptions(levels=4, dither=False))
    assert _gray_values(out) <= {0, 85, 170, 255}


def test_256_levels_keeps_smooth_gray():
    out = sleep.render(gradient(), X3, sleep.SleepOptions(levels=256))
    assert len(_gray_values(out)) > 100


def _marker_image():
    """Wide picture: black left third, white middle, gray right third."""
    img = Image.new("L", (3000, 1000), 255)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 999, 999], fill=0)
    d.rectangle([2000, 0, 2999, 999], fill=128)
    return img


def test_crop_anchor_left_and_right():
    opts = dict(autocontrast=False, levels=256)
    left = sleep.render(_marker_image(), X3, sleep.SleepOptions(anchor="left", **opts))
    right = sleep.render(_marker_image(), X3, sleep.SleepOptions(anchor="right", **opts))
    assert left.getpixel((10, 400)) == 0
    assert right.getpixel((517, 400)) == 128


def test_focus_overrides_anchor():
    opts = sleep.SleepOptions(anchor="left", focus=(1.0, 0.5), autocontrast=False, levels=256)
    out = sleep.render(_marker_image(), X3, opts)
    assert out.getpixel((517, 400)) == 128


def test_fit_mode_letterboxes_with_border_colour():
    opts = sleep.SleepOptions(mode="fit", border="black", autocontrast=False, levels=256)
    out = sleep.render(Image.new("L", (1000, 1000), 200), X3, opts)
    assert out.size == X3.size
    assert out.getpixel((264, 5)) == 0          # top bar
    assert out.getpixel((264, 396)) == 200      # picture


def test_rotate_auto_turns_landscape_sideways():
    img = _marker_image()  # black on the left
    out = sleep.render(img, X3, sleep.SleepOptions(rotate="auto", autocontrast=False, levels=256))
    # rotated clockwise, the left (black) third ends up at the top
    assert out.getpixel((264, 10)) == 0
    portrait = Image.new("L", (600, 900), 50)
    same = sleep.render(portrait, X3, sleep.SleepOptions(rotate="auto", autocontrast=False, levels=256))
    assert same.getpixel((264, 396)) == 50


def test_transparency_becomes_white():
    img = Image.new("RGBA", (528, 792), (0, 0, 0, 0))
    ImageDraw.Draw(img).rectangle([200, 300, 300, 400], fill=(0, 0, 0, 255))
    out = sleep.render(img, X3, sleep.SleepOptions(autocontrast=False))
    assert out.getpixel((10, 10)) == 255
    assert out.getpixel((250, 350)) == 0


def test_trim_borders_ignores_stray_edge_pixels():
    img = Image.new("L", (1000, 1000), 255)
    ImageDraw.Draw(img).rectangle([200, 100, 799, 899], fill=60)
    img.putpixel((0, 0), 0)  # a stray dark corner pixel
    assert sleep.trim_borders(img).size == (600, 800)


def test_load_image_applies_exif_orientation(tmp_path):
    img = Image.new("RGB", (400, 200), "white")
    exif = img.getexif()
    exif[0x0112] = 6  # rotate 90 CW on display
    p = tmp_path / "rot.jpg"
    img.save(p, exif=exif)
    assert sleep.load_image(p).size == (200, 400)


def test_heic_roundtrip(tmp_path):
    pytest.importorskip("pillow_heif")
    p = tmp_path / "photo.heic"
    try:
        gradient(600, 900).save(p)
    except (KeyError, OSError):
        pytest.skip("HEIF encoder not available")
    out = sleep.convert(p, tmp_path / "photo.bmp", X3)
    sleep.check_bmp(out, X3)


def test_unique_path_and_sd_target(tmp_path):
    (tmp_path / "a.bmp").touch()
    assert sleep.unique_path(tmp_path, "a").name == "a-2.bmp"
    assert sleep.sd_target(tmp_path).name == ".sleep"
    assert sleep.sd_target(tmp_path, single=True).name == "sleep.bmp"


def test_crop_size_matches_device_aspect():
    cw, ch = sleep.crop_size((3000, 1000), X3)
    assert ch == 1000 and abs(cw / ch - 528 / 792) < 1e-6
    cw, ch = sleep.crop_size((500, 3000), X3)
    assert cw == 500 and abs(cw / ch - 528 / 792) < 1e-6


def test_test_pattern_size():
    assert sleep.test_pattern(X3).size == X3.size
