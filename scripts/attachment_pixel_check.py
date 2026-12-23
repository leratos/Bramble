"""Synthetic test images and pixel comparison for the attachment live tests.

Usage
-----

    python scripts/attachment_pixel_check.py make alpha  alpha.png
    python scripts/attachment_pixel_check.py make long   long.png
    python scripts/attachment_pixel_check.py make longcode longcode.png
    python scripts/attachment_pixel_check.py make card   card.png
    python scripts/attachment_pixel_check.py make jpeg   photo.jpg
    python scripts/attachment_pixel_check.py compare alpha.png downloaded.png

``make alpha``
    900x900 RGBA noise. A quarter of the pixels is fully transparent but keeps
    random colour values (the hard case for pixel exactness). About 3.2 MB:
    under the 5 MB upload limit, above the 1,450,000 B result limit, so
    ``journal_attachment_get(view="original")`` answers with a one-time
    download link that ``curl -o`` can fetch for the comparison.

``make long``
    2400x600 RGB with smooth gradients and a grid: long edge above 1568 px,
    but only a few hundred KB, so the original fits into a tool result.

``make longcode``
    The ``long`` card plus a small random 6-character code on a white label at
    the right edge (test D). Ask for the code with ``view="original"``. As a
    control, use a new card and a new chat with ``view="preview"`` (1568 px),
    where the code is blurred. Only "original read, preview not" shows that
    the client passed the full resolution on. The solution is NOT printed;
    zoom into the right edge to check the answer.

``make card``
    800x450 card to check that a model really sees an image: a random
    6-character code and three shapes that differ in kind, colour and
    position. The solution is NOT printed or stored in the file; whoever
    judges the answer has to look at the card.

``make jpeg``
    Photo-like JPEG whose pixels are stored sideways plus EXIF orientation 6,
    like a phone photo. Shown correctly it is 1200x800 with the sun at the top
    right and an arrow pointing up. Re-encoded as PNG it exceeds the result
    limit, so the original comes back as a download link.

``compare A B``
    Decodes both files and compares mode, size and pixel bytes. A JPEG is
    rotated per its EXIF orientation first, exactly as the server does before
    storing it; PNG files are compared as they are. Exit code 0 when
    identical, 1 otherwise (with the first differing pixel). Decode a JPEG
    with the server's Pillow major version: other decoders may round
    differently.

The live tests use synthetic images only. Real images need the release in
docs/deployment.md (8d) and must not show secrets or private data.
"""

from __future__ import annotations

import argparse
import math
import os
import random
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

ALPHA_SIZE = (900, 900)
LONG_SIZE = (2400, 600)
CARD_SIZE = (800, 450)
PHOTO_SIZE = (1200, 800)

# Unambiguous alphabet: no 0/O, 1/I/L.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 6
SHAPES_PER_CARD = 3
SHAPE_KINDS = ("circle", "triangle", "square", "star")
COLORS = {
    "red": (220, 30, 30),
    "green": (20, 160, 40),
    "blue": (30, 70, 220),
    "yellow": (250, 210, 0),
    "violet": (140, 40, 190),
}
# Shape centres as fractions of the card.
POSITIONS = {
    "top_left": (0.15, 0.445),
    "top_right": (0.85, 0.445),
    "bottom_left": (0.15, 0.825),
    "bottom_right": (0.85, 0.825),
    "center": (0.5, 0.635),
}
_CODE_BAND = 0.27
_GLYPH_HEIGHT = 74
# Distance between character centres. Wider than the 7.0 probe card (70 px),
# so neighbouring characters cannot be read as one.
_GLYPH_STEP = 105

# Small code of the long card: legible at 2400 px, blurred at 1568 px. The
# label keeps clear of the grid lines at x=2300, y=300 and y=400.
_SMALL_LABEL = (2306, 338, 2394, 360)
_SMALL_GLYPH_HEIGHT = 9
_SMALL_GLYPH_STEP = 13

_EXIF_ORIENTATION = 0x0112
_ROTATE_90_CW_TO_VIEW = 6


def make_alpha_card(size: tuple[int, int] = ALPHA_SIZE) -> Image.Image:
    """RGBA noise; every fourth pixel has alpha 0 with non-zero colour."""

    width, height = size
    raw = bytearray(os.urandom(width * height * 4))
    for index in range(0, len(raw), 16):
        raw[index + 3] = 0  # alpha of every fourth pixel
        raw[index] |= 1  # keep a non-zero red value under alpha 0
    return Image.frombytes("RGBA", size, bytes(raw))


def make_long_card(size: tuple[int, int] = LONG_SIZE) -> Image.Image:
    """Compressible RGB card with a long edge above 1568 px."""

    width, height = size
    image = Image.new("RGB", size)
    pixels = image.load()
    for x in range(width):
        for y in range(height):
            on_grid = x % 100 == 0 or y % 100 == 0
            pixels[x, y] = (0, 0, 0) if on_grid else (x * 255 // width, y * 255 // height, 128)
    return image


def make_long_code_card(rng: random.Random | None = None) -> Image.Image:
    """Long card with a small random code at the right edge (only in the pixels)."""

    rng = rng if rng is not None else random.SystemRandom()
    image = make_long_card()
    draw = ImageDraw.Draw(image)
    draw.rectangle(_SMALL_LABEL, fill=(255, 255, 255))
    left, top, right, bottom = _SMALL_LABEL
    center = ((left + right) / 2, (top + bottom) / 2)
    _draw_code(draw, rng, center, _SMALL_GLYPH_HEIGHT, _SMALL_GLYPH_STEP)
    return image


def make_code_card(rng: random.Random | None = None) -> Image.Image:
    """Card with a random code and three shapes; the solution is only in the pixels."""

    rng = rng if rng is not None else random.SystemRandom()
    width, height = CARD_SIZE
    band = round(height * _CODE_BAND)
    image = Image.new("RGB", CARD_SIZE, (200, 200, 200))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width, band], fill=(255, 255, 255))
    draw.line([(0, band), (width, band)], fill=(0, 0, 0), width=3)

    _draw_code(draw, rng, (width / 2, band / 2), _GLYPH_HEIGHT, _GLYPH_STEP)

    kinds = rng.sample(SHAPE_KINDS, SHAPES_PER_CARD)
    colors = rng.sample(sorted(COLORS), SHAPES_PER_CARD)
    positions = rng.sample(sorted(POSITIONS), SHAPES_PER_CARD)
    for kind, color, position in zip(kinds, colors, positions, strict=True):
        x, y = POSITIONS[position]
        _draw_shape(draw, kind, COLORS[color], round(x * width), round(y * height))
    return image


def _draw_code(
    draw: ImageDraw.ImageDraw,
    rng: random.Random,
    center: tuple[float, float],
    height: int,
    step: int,
) -> None:
    font = ImageFont.load_default(size=height)
    first = center[0] - step * (CODE_LENGTH - 1) / 2
    for index in range(CODE_LENGTH):
        position = (first + index * step, center[1])
        char = rng.choice(CODE_ALPHABET)
        draw.text(position, char, fill=(0, 0, 0), font=font, anchor="mm")


def _draw_shape(
    draw: ImageDraw.ImageDraw, kind: str, fill: tuple[int, int, int], cx: int, cy: int
) -> None:
    r = 56
    style = {"fill": fill, "outline": (0, 0, 0), "width": 4}
    if kind == "circle":
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], **style)
    elif kind == "square":
        draw.rectangle([cx - 49, cy - 49, cx + 49, cy + 49], **style)
    else:
        # Triangle: 3 outer corners. Star: 5 outer corners, 5 inner ones.
        radii = [r] * 3 if kind == "triangle" else [r, r * 0.45] * 5
        points = []
        for index, radius in enumerate(radii):
            angle = math.radians(90 + index * 360 / len(radii))
            points.append((cx + radius * math.cos(angle), cy - radius * math.sin(angle)))
        draw.polygon(points, **style)


def make_photo(size: tuple[int, int] = PHOTO_SIZE) -> Image.Image:
    """Photo-like RGB scene, upright: soft gradients, blur and sensor noise."""

    width, height = size
    horizon = round(height * 0.62)
    sky = ImageOps.colorize(
        Image.linear_gradient("L").resize((width, horizon)), (60, 120, 200), (235, 215, 190)
    )
    ground = ImageOps.colorize(
        Image.linear_gradient("L").resize((width, height - horizon)), (90, 130, 70), (40, 60, 30)
    )
    image = Image.new("RGB", size)
    image.paste(sky, (0, 0))
    image.paste(ground, (0, horizon))
    draw = ImageDraw.Draw(image)
    draw.ellipse([width - 260, 70, width - 120, 210], fill=(255, 235, 150))
    image = image.filter(ImageFilter.GaussianBlur(6))

    # Sharp arrow pointing up: shows at a glance whether the rotation is right.
    draw = ImageDraw.Draw(image)
    cx, top, bottom = width // 3, round(height * 0.2), round(height * 0.8)
    draw.polygon([(cx, top), (cx - 90, top + 140), (cx + 90, top + 140)], fill=(200, 40, 40))
    draw.rectangle([cx - 30, top + 140, cx + 30, bottom], fill=(200, 40, 40))

    noise = Image.merge("RGB", [Image.effect_noise(size, 18) for _ in range(3)])
    return ImageChops.add(image, noise, scale=1, offset=-128)


def save_sideways_jpeg(upright: Image.Image, path: Path) -> None:
    """Store ``upright`` rotated, with the EXIF orientation that undoes it."""

    exif = Image.Exif()
    exif[_EXIF_ORIENTATION] = _ROTATE_90_CW_TO_VIEW
    sideways = upright.transpose(Image.Transpose.ROTATE_90)  # counter-clockwise
    sideways.save(path, format="JPEG", quality=90, exif=exif)


def _load_as_stored(path: Path) -> Image.Image:
    """Decode ``path`` the way the server does before storing it."""

    with Image.open(path) as image:
        image.load()
        # Only JPEG: the server ignores orientation data in PNG files.
        return ImageOps.exif_transpose(image) if image.format == "JPEG" else image.copy()


def compare(path_a: Path, path_b: Path) -> tuple[bool, str]:
    """Return ``(identical, message)`` for the decoded pixels of two files."""

    image_a = _load_as_stored(path_a)
    image_b = _load_as_stored(path_b)
    if image_a.mode != image_b.mode:
        return False, f"mode differs: {image_a.mode} vs {image_b.mode}"
    if image_a.size != image_b.size:
        return False, f"size differs: {image_a.size} vs {image_b.size}"
    bytes_a = image_a.tobytes()
    bytes_b = image_b.tobytes()
    if bytes_a == bytes_b:
        width, height = image_a.size
        return True, f"identical: {width}x{height} px, mode {image_a.mode}"
    channels = len(image_a.getbands())
    first = next(i for i, (a, b) in enumerate(zip(bytes_a, bytes_b, strict=True)) if a != b)
    pixel = first // channels
    x, y = pixel % image_a.width, pixel // image_a.width
    return False, (
        f"pixels differ, first at x={x} y={y}: "
        f"{image_a.getpixel((x, y))} vs {image_b.getpixel((x, y))}"
    )


_PNG_MAKERS = {
    "alpha": make_alpha_card,
    "long": make_long_card,
    "longcode": make_long_code_card,
    "card": make_code_card,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("make", help="write a synthetic test image")
    make.add_argument("kind", choices=[*_PNG_MAKERS, "jpeg"])
    make.add_argument("output", type=Path)
    cmp_parser = sub.add_parser("compare", help="compare the pixels of two images")
    cmp_parser.add_argument("a", type=Path)
    cmp_parser.add_argument("b", type=Path)
    args = parser.parse_args(argv)

    if args.command == "make":
        if args.kind == "jpeg":
            image = make_photo()
            save_sideways_jpeg(image, args.output)
        else:
            image = _PNG_MAKERS[args.kind]()
            image.save(args.output, format="PNG")
        size = args.output.stat().st_size
        sys.stdout.write(f"wrote {args.output} ({image.width}x{image.height}, {size} bytes)\n")
        return 0

    identical, message = compare(args.a, args.b)
    sys.stdout.write(message + "\n")
    return 0 if identical else 1


if __name__ == "__main__":
    raise SystemExit(main())
