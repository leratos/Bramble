"""Tests for :mod:`bramble.image_probe_card` (Phase-7.0 image-probe spike)."""

from __future__ import annotations

import io
import random

import pytest
from PIL import Image

from bramble.image_probe_card import (
    CODE_ALPHABET,
    CODE_LENGTH,
    COLORS,
    POSITIONS,
    SHAPE_KINDS,
    SHAPES_PER_CARD,
    ImageProbeCard,
)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
# Byte windows from #1850 (F1), decimal megabytes of raw PNG bytes.
MEDIUM_WINDOW = (600_000, 750_000)
LARGE_WINDOW = (1_400_000, 1_600_000)
# Claude clients downscale above this long edge (#1850 F4).
MAX_LONG_EDGE = 1568


def _decode(png: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


class TestPlainCard:
    def test_is_valid_png_with_expected_dimensions(self) -> None:
        card = ImageProbeCard().render("plain")
        assert card.png.startswith(PNG_MAGIC)
        image = _decode(card.png)
        assert image.format == "PNG"
        assert image.size == (800, 450)
        assert (card.answer.width, card.answer.height) == (800, 450)
        assert card.answer.size_bytes == len(card.png)

    def test_two_calls_yield_different_codes_and_probe_ids(self) -> None:
        renderer = ImageProbeCard()
        first = renderer.render("plain").answer
        second = renderer.render("plain").answer
        assert first.code != second.code
        assert first.probe_id != second.probe_id

    def test_code_uses_unambiguous_alphabet(self) -> None:
        renderer = ImageProbeCard()
        for _ in range(20):
            code = renderer.render("plain").answer.code
            assert len(code) == CODE_LENGTH
            assert set(code) <= set(CODE_ALPHABET)
        assert not set("01OIL") & set(CODE_ALPHABET)

    def test_shapes_are_pairwise_distinct_in_kind_color_and_position(self) -> None:
        renderer = ImageProbeCard(rng=random.Random(7))
        for _ in range(25):
            shapes = renderer.render("plain").answer.shapes
            assert len(shapes) == SHAPES_PER_CARD
            assert len({s.kind for s in shapes}) == SHAPES_PER_CARD
            assert len({s.color for s in shapes}) == SHAPES_PER_CARD
            assert len({s.position for s in shapes}) == SHAPES_PER_CARD
            for s in shapes:
                assert s.kind in SHAPE_KINDS
                assert s.color in COLORS
                assert s.position in POSITIONS

    def test_shape_color_is_visible_at_its_position(self) -> None:
        # The answer must match the pixels: the shape's fill colour sits at
        # the centre of its position slot.
        from bramble.image_probe_card import _position_centers

        card = ImageProbeCard(rng=random.Random(3)).render("plain")
        image = _decode(card.png).convert("RGB")
        band_h = round(image.height * 0.27)
        centers = _position_centers(image.width, image.height, band_h)
        for shape in card.answer.shapes:
            cx, cy = centers[shape.position]
            # Offset slightly downward: a star's exact centre is filled too,
            # but a triangle's centroid sits a bit below its circumcentre.
            assert image.getpixel((cx, cy + 5)) == COLORS[shape.color]

    def test_probe_id_is_independent_of_rng(self) -> None:
        # Same seeded content, different probe ids (ids come from secrets).
        a = ImageProbeCard(rng=random.Random(1)).render("plain").answer
        b = ImageProbeCard(rng=random.Random(1)).render("plain").answer
        assert a.code == b.code
        assert a.probe_id != b.probe_id

    def test_unknown_size_raises(self) -> None:
        with pytest.raises(ValueError, match="size"):
            ImageProbeCard().render("huge")  # type: ignore[arg-type]


class TestNoisyCards:
    @pytest.mark.parametrize(
        ("size", "window"), [("medium", MEDIUM_WINDOW), ("large", LARGE_WINDOW)]
    )
    def test_size_lies_in_window(self, size: str, window: tuple[int, int]) -> None:
        renderer = ImageProbeCard()
        for _ in range(3):
            card = renderer.render(size)  # type: ignore[arg-type]
            low, high = window
            assert low <= len(card.png) <= high, len(card.png)
            assert card.answer.size_bytes == len(card.png)

    @pytest.mark.parametrize("size", ["medium", "large"])
    def test_long_edge_below_client_downscale_limit(self, size: str) -> None:
        card = ImageProbeCard().render(size)  # type: ignore[arg-type]
        image = _decode(card.png)
        assert max(image.size) < MAX_LONG_EDGE
        assert image.size == (card.answer.width, card.answer.height)

    def test_code_band_stays_clean(self) -> None:
        # Readability over noise: the code band has only pure black/white/grey
        # anti-aliasing pixels, no coloured noise.
        card = ImageProbeCard().render("large")
        image = _decode(card.png).convert("RGB")
        band = image.crop((0, 0, image.width, round(image.height * 0.27) - 2))
        raw = band.tobytes()
        for i in range(0, len(raw), 3):
            assert raw[i] == raw[i + 1] == raw[i + 2]
