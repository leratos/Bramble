"""Synthetic test images and pixel comparison for the Phase-7.1 live test.

Usage
-----

    python scripts/attachment_pixel_check.py make alpha  alpha.png
    python scripts/attachment_pixel_check.py make long   long.png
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

``compare A B``
    Decodes both files and compares mode, size and pixel bytes. Exit code 0
    when identical, 1 otherwise (with the first differing pixel).

Only synthetic images: real images are allowed only after Phase 7.4.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from PIL import Image

ALPHA_SIZE = (900, 900)
LONG_SIZE = (2400, 600)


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


def compare(path_a: Path, path_b: Path) -> tuple[bool, str]:
    """Return ``(identical, message)`` for the decoded pixels of two files."""

    with Image.open(path_a) as image_a, Image.open(path_b) as image_b:
        image_a.load()
        image_b.load()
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("make", help="write a synthetic test image")
    make.add_argument("kind", choices=["alpha", "long"])
    make.add_argument("output", type=Path)
    cmp_parser = sub.add_parser("compare", help="compare the pixels of two images")
    cmp_parser.add_argument("a", type=Path)
    cmp_parser.add_argument("b", type=Path)
    args = parser.parse_args(argv)

    if args.command == "make":
        image = make_alpha_card() if args.kind == "alpha" else make_long_card()
        image.save(args.output, format="PNG")
        size = args.output.stat().st_size
        sys.stdout.write(f"wrote {args.output} ({image.width}x{image.height}, {size} bytes)\n")
        return 0

    identical, message = compare(args.a, args.b)
    sys.stdout.write(message + "\n")
    return 0 if identical else 1


if __name__ == "__main__":
    raise SystemExit(main())
