"""Synthetic PNG test card for the Phase-7.0 image-probe spike.

:class:`ImageProbeCard` draws a card whose content is only knowable by
*looking* at the pixels: a random 6-character code in a band at the top
and three random shapes (pairwise distinct in kind, colour and position)
in a field below. The solution (:class:`ProbeAnswer`) is returned next to
the PNG bytes so the tool can log it; it must never be put into the MCP
tool result.

Variants differ only in pixel dimensions and background noise: noise
compresses badly in PNG, so it is used to push the file into a fixed
byte window (``medium`` 0.60-0.75 MB, ``large`` 1.4-1.6 MB, decimal
megabytes) while the code band stays clean and readable.

This module imports Pillow and is therefore never imported eagerly: the
MCP server loads it only when ``enable_image_probe`` is on (see
:mod:`bramble.image_probe_tool`).
"""

from __future__ import annotations

import io
import math
import random
import secrets
from dataclasses import dataclass
from typing import Literal

from PIL import Image, ImageDraw, ImageFont

CardSize = Literal["plain", "medium", "large"]

# Unambiguous alphabet: no 0/O, 1/I/L.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 6

SHAPE_KINDS: tuple[str, ...] = ("circle", "triangle", "square", "star")
COLORS: dict[str, tuple[int, int, int]] = {
    "red": (220, 30, 30),
    "green": (20, 160, 40),
    "blue": (30, 70, 220),
    "yellow": (250, 210, 0),
    "violet": (140, 40, 190),
}
POSITIONS: tuple[str, ...] = (
    "top_left",
    "top_right",
    "bottom_left",
    "bottom_right",
    "center",
)
SHAPES_PER_CARD = 3

_BAND_COLOR = (255, 255, 255)
_TEXT_COLOR = (0, 0, 0)
_FIELD_COLOR = (200, 200, 200)
_OUTLINE_COLOR = (0, 0, 0)


@dataclass(frozen=True, slots=True)
class _CardSpec:
    width: int
    height: int
    # Number of distinct values per RGB channel in the field noise; 1 = no
    # noise. Entropy per channel is log2(levels), so this (together with the
    # field area) fixes the PNG size. Calibrated empirically, see tests.
    noise_levels: int


# Long edge stays below 1568 px so Claude clients do not downscale the card
# on their own (Phase-7.0 decision F4, #1850).
_SPECS: dict[str, _CardSpec] = {
    "plain": _CardSpec(width=800, height=450, noise_levels=1),
    "medium": _CardSpec(width=1000, height=640, noise_levels=8),
    "large": _CardSpec(width=1400, height=900, noise_levels=14),
}


@dataclass(frozen=True, slots=True)
class ProbeShape:
    """One shape on the card: kind, colour name and position name."""

    kind: str
    color: str
    position: str


@dataclass(frozen=True, slots=True)
class ProbeAnswer:
    """The solution of one card. Only ever logged, never sent to a client."""

    probe_id: str
    code: str
    shapes: tuple[ProbeShape, ...]
    size_bytes: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class ProbeCard:
    """A rendered card: PNG bytes plus its solution."""

    png: bytes
    answer: ProbeAnswer


class ImageProbeCard:
    """Render random synthetic test cards.

    ``rng`` is injectable for tests; by default a :class:`random.SystemRandom`
    is used so consecutive cards are independent. The ``probe_id`` is always
    drawn from :mod:`secrets` and is unrelated to the card content.
    """

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng if rng is not None else random.SystemRandom()

    def render(self, size: CardSize = "plain") -> ProbeCard:
        spec = _SPECS.get(size)
        if spec is None:
            allowed = ", ".join(sorted(_SPECS))
            raise ValueError(f"size {size!r} is not allowed; must be one of: {allowed}")

        code = "".join(self._rng.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        kinds = self._rng.sample(SHAPE_KINDS, SHAPES_PER_CARD)
        colors = self._rng.sample(sorted(COLORS), SHAPES_PER_CARD)
        positions = self._rng.sample(POSITIONS, SHAPES_PER_CARD)
        shapes = tuple(
            ProbeShape(kind=k, color=c, position=p)
            for k, c, p in zip(kinds, colors, positions, strict=True)
        )

        image = self._draw(spec, code, shapes)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=False, compress_level=6)
        png = buffer.getvalue()

        answer = ProbeAnswer(
            probe_id=secrets.token_hex(6),
            code=code,
            shapes=shapes,
            size_bytes=len(png),
            width=spec.width,
            height=spec.height,
        )
        return ProbeCard(png=png, answer=answer)

    # ------------------------------------------------------------------
    # Drawing
    # ------------------------------------------------------------------
    def _draw(
        self, spec: _CardSpec, code: str, shapes: tuple[ProbeShape, ...]
    ) -> Image.Image:
        width, height = spec.width, spec.height
        band_h = round(height * 0.27)
        image = Image.new("RGB", (width, height), _BAND_COLOR)

        field = self._field_background(width, height - band_h, spec.noise_levels)
        image.paste(field, (0, band_h))

        draw = ImageDraw.Draw(image)
        self._draw_code(image, code, band_h)
        draw.line([(0, band_h), (width, band_h)], fill=_OUTLINE_COLOR, width=3)

        centers = _position_centers(width, height, band_h)
        radius = round(min(width, height - band_h) * 0.17)
        outline = max(3, radius // 12)
        for shape in shapes:
            cx, cy = centers[shape.position]
            _draw_shape(draw, shape.kind, COLORS[shape.color], cx, cy, radius, outline)
        return image

    def _field_background(self, width: int, height: int, levels: int) -> Image.Image:
        if levels <= 1:
            return Image.new("RGB", (width, height), _FIELD_COLOR)
        noise = Image.frombytes(
            "RGB", (width, height), self._rng.randbytes(width * height * 3)
        )
        # Map each channel byte to FIELD +/- levels/2 via a lookup table.
        lut: list[int] = []
        for base in _FIELD_COLOR:
            offset = base - levels // 2
            lut.extend(offset + (v % levels) for v in range(256))
        return noise.point(lut)

    @staticmethod
    def _draw_code(image: Image.Image, code: str, band_h: int) -> None:
        text_h = round(band_h * 0.62)
        glyph_step = round(text_h * 0.95)
        total_w = glyph_step * len(code)
        x0 = (image.width - total_w) // 2
        y0 = (band_h - text_h) // 2
        for i, char in enumerate(code):
            glyph = _render_glyph(char, text_h)
            gx = x0 + i * glyph_step + (glyph_step - glyph.width) // 2
            image.paste(_TEXT_COLOR, (gx, y0), glyph)


def _render_glyph(char: str, height: int) -> Image.Image:
    """Return an ``L``-mode mask of ``char`` that is ``height`` px tall.

    Uses Pillow's bundled scalable default font (Pillow >= 10.1 with
    FreeType). Without FreeType, Pillow falls back to a tiny bitmap font;
    the glyph is then upscaled with nearest-neighbour so it stays crisp.
    Either way no system font is needed on the server.
    """

    font = ImageFont.load_default(size=height)
    left, top, right, bottom = font.getbbox(char)
    mask = Image.new("L", (max(1, right - left), max(1, bottom - top)), 0)
    ImageDraw.Draw(mask).text((-left, -top), char, fill=255, font=font)
    if mask.height < height * 0.8:
        scale = height / mask.height
        mask = mask.resize(
            (max(1, round(mask.width * scale)), height), Image.Resampling.NEAREST
        )
    return mask


def _position_centers(width: int, height: int, band_h: int) -> dict[str, tuple[int, int]]:
    field_h = height - band_h
    x_left, x_mid, x_right = round(width * 0.15), width // 2, round(width * 0.85)
    y_top = band_h + round(field_h * 0.24)
    y_mid = band_h + field_h // 2
    y_bottom = band_h + round(field_h * 0.76)
    return {
        "top_left": (x_left, y_top),
        "top_right": (x_right, y_top),
        "bottom_left": (x_left, y_bottom),
        "bottom_right": (x_right, y_bottom),
        "center": (x_mid, y_mid),
    }


def _draw_shape(
    draw: ImageDraw.ImageDraw,
    kind: str,
    fill: tuple[int, int, int],
    cx: int,
    cy: int,
    r: int,
    outline: int,
) -> None:
    style = {"fill": fill, "outline": _OUTLINE_COLOR, "width": outline}
    if kind == "circle":
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], **style)
    elif kind == "square":
        s = round(r * 0.88)
        draw.rectangle([cx - s, cy - s, cx + s, cy + s], **style)
    elif kind == "triangle":
        points = [
            (cx + r * math.cos(math.radians(a)), cy - r * math.sin(math.radians(a)))
            for a in (90, 210, 330)
        ]
        draw.polygon(points, **style)
    elif kind == "star":
        points = []
        for i in range(10):
            radius = r if i % 2 == 0 else r * 0.45
            angle = math.radians(90 + i * 36)
            points.append((cx + radius * math.cos(angle), cy - radius * math.sin(angle)))
        draw.polygon(points, **style)
    else:  # pragma: no cover - kinds come from SHAPE_KINDS
        raise ValueError(f"unknown shape kind {kind!r}")
