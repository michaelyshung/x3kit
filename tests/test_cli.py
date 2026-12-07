from PIL import Image

from pdfs import make_book_pdf
from x3kit.cli import main
from x3kit.sleep import check_bmp
from x3kit.device import X3


def test_sleep_to_sd_card(tmp_path, capsys):
    card = tmp_path / "card"
    card.mkdir()
    imgs = tmp_path / "pics"
    imgs.mkdir()
    for name in ("a.png", "b.jpg"):
        Image.new("RGB", (800, 600), "gray").save(imgs / name)
    assert main(["sleep", str(imgs), "--sd", str(card)]) == 0
    out = sorted((card / ".sleep").iterdir())
    assert [p.name for p in out] == ["a.bmp", "b.bmp"]
    for p in out:
        check_bmp(p, X3)
    assert "Sleep Screen" in capsys.readouterr().out


def test_sleep_single(tmp_path):
    card = tmp_path / "card"
    card.mkdir()
    src = tmp_path / "x.png"
    Image.new("RGB", (100, 100), "white").save(src)
    assert main(["sleep", str(src), "--sd", str(card), "--single"]) == 0
    check_bmp(card / "sleep.bmp", X3)


def test_sleep_test_pattern(tmp_path):
    assert main(["sleep", "--test-pattern", "-o", str(tmp_path)]) == 0
    assert (tmp_path / "x3kit-test-4levels.bmp").exists()


def test_epub_batch_and_skip_existing(tmp_path, capsys):
    pdfs = tmp_path / "in"
    pdfs.mkdir()
    make_book_pdf(pdfs / "one.pdf", paragraphs_per_chapter=2)
    make_book_pdf(pdfs / "two.pdf", paragraphs_per_chapter=2)
    out = tmp_path / "out"
    assert main(["epub", str(pdfs), "-o", str(out)]) == 0
    assert sorted(p.name for p in out.iterdir()) == ["one.epub", "two.epub"]
    assert main(["epub", str(pdfs / "one.pdf"), "-o", str(out)]) == 0
    assert "skip" in capsys.readouterr().out


def test_epub_missing_file(tmp_path):
    assert main(["epub", str(tmp_path / "nope.pdf")]) == 2
