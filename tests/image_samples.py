"""Synthetic test images for the Phase-7 attachment tests.

Only synthetic images are used until Phase 7.4 (concept "Umsetzung"). Pillow
cannot write some PNG variants we must handle (16-bit RGB, low-bit grey with
tRNS), so :func:`raw_png` builds PNG files chunk by chunk.
"""

from __future__ import annotations

import io
import os
import struct
import zlib

from PIL import Image

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def chunk(kind: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def raw_png(
    width: int,
    height: int,
    bit_depth: int,
    color_type: int,
    rows: list[bytes],
    *,
    before_idat: bytes = b"",
    after_idat: bytes = b"",
) -> bytes:
    """Build a PNG from already packed scanlines (filter type 0)."""

    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, 0)
    raw = b"".join(b"\x00" + row for row in rows)
    return (
        PNG_MAGIC
        + chunk(b"IHDR", ihdr)
        + before_idat
        + chunk(b"IDAT", zlib.compress(raw))
        + after_idat
        + chunk(b"IEND", b"")
    )


def png_chunk_types(data: bytes) -> list[bytes]:
    """List the chunk types of a PNG file in order."""

    types: list[bytes] = []
    position = len(PNG_MAGIC)
    while position + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[position : position + 8])
        types.append(kind)
        position += 12 + length
    return types


def random_image(mode: str, size: tuple[int, int]) -> Image.Image:
    """An image with random pixels in every channel (incompressible)."""

    width, height = size
    return Image.frombytes(mode, size, os.urandom(width * height * len(mode)))


def encode(image: Image.Image, fmt: str = "PNG", **params) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **params)
    return buffer.getvalue()


def decode(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image
