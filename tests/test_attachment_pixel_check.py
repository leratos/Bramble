"""Tests for ``scripts/attachment_pixel_check.py`` (attachment live test helper)."""

from __future__ import annotations

import importlib.util
import random
import re
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from bramble.attachment_limits import AttachmentLimits
from bramble.image_normalizer import ImageNormalizer

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "attachment_pixel_check.py"


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("attachment_pixel_check", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_alpha_card_fits_upload_but_not_result(tool, tmp_path: Path) -> None:
    path = tmp_path / "alpha.png"
    assert tool.main(["make", "alpha", str(path)]) == 0
    size = path.stat().st_size
    limits = AttachmentLimits()
    assert limits.max_result_bytes < size < limits.max_upload_bytes
    with Image.open(path) as image:
        assert image.mode == "RGBA"
        raw = image.tobytes()[:64]
        pixels = [raw[i : i + 4] for i in range(0, 64, 4)]
        alpha_zero = [p for p in pixels if p[3] == 0]
        assert alpha_zero and all(p[0] > 0 for p in alpha_zero)


def test_long_card_has_long_edge_but_small_bytes(tool, tmp_path: Path) -> None:
    path = tmp_path / "long.png"
    assert tool.main(["make", "long", str(path)]) == 0
    with Image.open(path) as image:
        assert max(image.size) > AttachmentLimits().preview_long_edge
    assert path.stat().st_size < AttachmentLimits().max_result_bytes


def test_compare_identical_after_normalizing(tool, tmp_path: Path) -> None:
    source = tmp_path / "alpha.png"
    tool.main(["make", "alpha", str(source)])
    stored = tmp_path / "stored.png"
    stored.write_bytes(ImageNormalizer().normalize(source.read_bytes()).png)
    assert tool.main(["compare", str(source), str(stored)]) == 0


def test_compare_detects_one_pixel(tool, tmp_path: Path) -> None:
    image = Image.new("RGBA", (5, 5), (1, 2, 3, 0))
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    image.save(a)
    image.putpixel((3, 2), (1, 2, 4, 0))
    image.save(b)
    identical, message = tool.compare(a, b)
    assert not identical
    assert "x=3 y=2" in message
    assert tool.main(["compare", str(a), str(b)]) == 1


def test_compare_detects_size_and_mode(tool, tmp_path: Path) -> None:
    a, b, c = tmp_path / "a.png", tmp_path / "b.png", tmp_path / "c.png"
    Image.new("RGB", (2, 2)).save(a)
    Image.new("RGB", (3, 2)).save(b)
    Image.new("RGBA", (2, 2)).save(c)
    assert "size differs" in tool.compare(a, b)[1]
    assert "mode differs" in tool.compare(a, c)[1]


def test_card_does_not_reveal_its_solution(tool, tmp_path: Path, capsys) -> None:
    path = tmp_path / "card.png"
    assert tool.main(["make", "card", str(path)]) == 0
    out = capsys.readouterr().out
    assert re.fullmatch(re.escape(f"wrote {path}") + r" \(800x450, \d+ bytes\)\n", out)
    with Image.open(path) as image:
        assert image.info == {}
    assert path.stat().st_size < AttachmentLimits().max_result_bytes


def test_cards_are_random_and_show_three_colours(tool) -> None:
    first = tool.make_code_card(random.Random(1))
    assert first.tobytes() != tool.make_code_card(random.Random(2)).tobytes()
    seen = {color for _, color in first.getcolors(maxcolors=100_000)}
    assert len(seen & set(tool.COLORS.values())) == tool.SHAPES_PER_CARD


def test_card_characters_do_not_touch(tool) -> None:
    band = tool.make_code_card().crop((0, 5, 800, 110)).convert("L")
    dark = [min(band.crop((x, 0, x + 1, band.height)).tobytes()) < 128 for x in range(800)]
    starts = sum(now and not before for before, now in zip(dark, dark[1:], strict=False))
    assert starts == tool.CODE_LENGTH


def test_jpeg_is_sideways_and_matches_the_stored_png(tool, tmp_path: Path) -> None:
    source, stored = tmp_path / "photo.jpg", tmp_path / "stored.png"
    assert tool.main(["make", "jpeg", str(source)]) == 0
    limits = AttachmentLimits()
    assert source.stat().st_size < limits.max_upload_bytes
    with Image.open(source) as image:
        assert image.format == "JPEG"
        assert image.size == (800, 1200)
        assert image.getexif()[0x0112] == 6
    normalized = ImageNormalizer().normalize(source.read_bytes())
    assert (normalized.width, normalized.height) == (1200, 800)
    assert normalized.stored_bytes > limits.max_result_bytes
    stored.write_bytes(normalized.png)
    assert tool.main(["compare", str(source), str(stored)]) == 0


def test_compare_does_not_rotate_png(tool, tmp_path: Path) -> None:
    # The server stores PNG pixels as they are, whatever eXIf says.
    exif = Image.Exif()
    exif[0x0112] = 6
    plain, tagged = tmp_path / "plain.png", tmp_path / "tagged.png"
    image = Image.new("RGB", (4, 2), (1, 2, 3))
    image.save(plain)
    image.save(tagged, exif=exif)
    assert tool.compare(plain, tagged)[0]


def test_longcode_hides_a_small_code_at_the_right_edge(tool, tmp_path: Path, capsys) -> None:
    path = tmp_path / "longcode.png"
    assert tool.main(["make", "longcode", str(path)]) == 0
    out = capsys.readouterr().out
    assert re.fullmatch(re.escape(f"wrote {path}") + r" \(2400x600, \d+ bytes\)\n", out)
    assert path.stat().st_size < AttachmentLimits().max_result_bytes
    with Image.open(path) as image:
        assert image.info == {}
    # Two cards differ only inside the label at the right edge.
    one = tool.make_long_code_card(random.Random(1))
    two = tool.make_long_code_card(random.Random(2))
    left, top, right, bottom = ImageChops.difference(one, two).getbbox()
    assert left > 2300 and right <= 2400 and top > 300 and bottom < 400
