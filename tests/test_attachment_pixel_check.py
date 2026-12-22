"""Tests for ``scripts/attachment_pixel_check.py`` (Phase-7.1 live test helper)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from PIL import Image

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
