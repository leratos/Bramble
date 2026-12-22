"""Pixel-exact re-encoding of uploaded images (Phase 7, decision E1).

:class:`ImageNormalizer` turns an uploaded PNG or JPEG into the PNG Bramble
stores. The guarantee is that the stored pixels are identical to the decoded
pixels of the upload; whatever cannot meet it is rejected, never approximated.

Pipeline:

1. Cheap checks on the raw bytes: size, magic bytes and, for PNG, the IHDR
   (bit depth, image area) and the chunk list (APNG). The area is checked
   before any pixel is decoded.
2. Decode with Pillow and convert losslessly to ``L``, ``LA``, ``RGB`` or
   ``RGBA``. Palette, 1-bit and ``tRNS`` transparency become real channels.
   JPEG is rotated per EXIF first.
3. Build a *fresh* image from the pixel bytes (so no metadata travels along),
   encode it as PNG, decode the result again and compare mode, size and
   pixel bytes. Any difference stores nothing.

Pillow is imported at module level on purpose: this module is itself only
imported when the attachment feature flag is on (see
:mod:`bramble.journal_mcp_server`).
"""

from __future__ import annotations

import hashlib
import io
import logging
import struct
import threading
import zlib
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, ImageOps

from bramble.attachment_limits import AttachmentLimits
from bramble.image_rejected import ImageRejected
from bramble.normalized_image import NormalizedImage

logger = logging.getLogger(__name__)

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"

# Info keys Pillow fills from colour-management chunks (iCCP, gAMA, sRGB,
# cHRM) or a JPEG ICC profile. None of them is carried into the stored PNG.
_COLOR_INFO_KEYS: tuple[str, ...] = ("icc_profile", "gamma", "srgb", "chromaticity")

# Exceptions Pillow raises for broken, truncated or hostile files.
_DECODE_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    SyntaxError,
    ValueError,
    EOFError,
    struct.error,
    zlib.error,
    Image.DecompressionBombError,
)

Encoder = Callable[["Image.Image"], bytes]


@dataclass(frozen=True, slots=True)
class _PngHeader:
    width: int
    height: int
    bit_depth: int
    color_type: int
    animated: bool
    # Raw tRNS grey sample (colour type 0 only), read from the chunk itself:
    # Pillow scales it for 1-bit images but not for 2/4-bit ones.
    gray_trns: int | None


def encode_png(image: Image.Image) -> bytes:
    """Encode ``image`` as a plain PNG without any ancillary metadata."""

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class ImageNormalizer:
    """Validate, decode and pixel-exactly re-encode one upload.

    Parameters
    ----------
    limits:
        Size and area bounds; defaults to the production values.
    decode_lock:
        Serialises decoding (concept E5: one decode at a time, a 16 MP RGBA
        buffer alone is 64 MB). Share one lock with the renderer.
    encoder:
        PNG encoder; injectable so a test can prove that a faulty encoder is
        caught by the pixel comparison.
    """

    def __init__(
        self,
        limits: AttachmentLimits | None = None,
        *,
        decode_lock: threading.Lock | None = None,
        encoder: Encoder | None = None,
    ) -> None:
        self._limits = limits if limits is not None else AttachmentLimits()
        self._lock = decode_lock if decode_lock is not None else threading.Lock()
        self._encoder: Encoder = encoder if encoder is not None else encode_png

    def normalize(self, data: bytes) -> NormalizedImage:
        """Return the PNG to store for ``data`` or raise :class:`ImageRejected`."""

        if not isinstance(data, bytes | bytearray):
            raise TypeError("data must be bytes")
        data = bytes(data)
        if not data:
            raise ImageRejected("the file is empty")
        if len(data) > self._limits.max_upload_bytes:
            raise ImageRejected(
                f"the file is larger than {self._limits.max_upload_bytes} bytes"
            )

        if data.startswith(PNG_MAGIC):
            header = self._check_png_header(data)
            with self._lock:
                return self._normalize_png(data, header)
        if data.startswith(JPEG_MAGIC):
            with self._lock:
                return self._normalize_jpeg(data)
        raise ImageRejected("only PNG and JPEG files are accepted")

    # ------------------------------------------------------------------
    # Raw-byte checks (before decoding)
    # ------------------------------------------------------------------
    def _check_png_header(self, data: bytes) -> _PngHeader:
        header = _scan_png(data)
        if header.bit_depth == 16:
            # Pillow silently reads 16-bit RGB as 8 bit, so the stored pixels
            # would not be the uploaded ones. Decided via the IHDR, not via
            # Pillow's mode, because Pillow reports RGB16 as plain "RGB".
            raise ImageRejected(
                "PNG with 16 bits per channel is not supported; save it with 8 bits"
            )
        if header.animated:
            raise ImageRejected("animated PNG (APNG) is not supported")
        self._check_area(header.width, header.height)
        return header

    def _check_area(self, width: int, height: int) -> None:
        if width <= 0 or height <= 0:
            raise ImageRejected("the image has no pixels")
        if width * height > self._limits.max_pixels:
            raise ImageRejected(
                f"the image has {width}x{height} pixels; at most "
                f"{self._limits.max_pixels} pixels are accepted"
            )

    # ------------------------------------------------------------------
    # Decoding and lossless conversion
    # ------------------------------------------------------------------
    def _normalize_png(self, data: bytes, header: _PngHeader) -> NormalizedImage:
        image = _open(data, "PNG")
        if image.format != "PNG" or getattr(image, "n_frames", 1) != 1:
            raise ImageRejected("animated PNG (APNG) is not supported")
        if image.size != (header.width, header.height):
            # Defence in depth: the size Pillow will decode must be the one
            # whose area was checked before any pixel buffer is allocated.
            raise ImageRejected("the PNG file is malformed (inconsistent header)")
        color_dropped = _has_color_info(image)
        _load(image)
        reference = _png_to_canonical(image, header)
        return self._encode_and_verify(reference, "image/png", color_dropped)

    def _normalize_jpeg(self, data: bytes) -> NormalizedImage:
        image = _open(data, "JPEG")
        if image.format == "MPO" or getattr(image, "n_frames", 1) != 1:
            raise ImageRejected("multi-picture JPEG (MPO) is not supported")
        if image.format != "JPEG":
            raise ImageRejected("only PNG and JPEG files are accepted")
        if image.mode == "CMYK":
            raise ImageRejected("CMYK JPEG is not supported; convert it to RGB first")
        if image.mode not in ("L", "RGB"):
            raise ImageRejected(f"JPEG colour mode {image.mode} is not supported")
        # Area check before load(): Image.open only parsed the header.
        self._check_area(*image.size)
        color_dropped = _has_color_info(image)
        _load(image)
        try:
            # The reference is the image as it is meant to be seen: rotated
            # per EXIF. The rotated pixels are what is stored and compared.
            reference = ImageOps.exif_transpose(image)
        except _DECODE_ERRORS as exc:
            raise ImageRejected("the JPEG orientation data is broken") from exc
        return self._encode_and_verify(reference, "image/jpeg", color_dropped)

    # ------------------------------------------------------------------
    # Re-encoding plus verification
    # ------------------------------------------------------------------
    def _encode_and_verify(
        self, reference: Image.Image, upload_mime: str, color_dropped: bool
    ) -> NormalizedImage:
        mode = reference.mode
        size = reference.size
        pixels = reference.tobytes()
        # A fresh image built from the pixel bytes carries no info dict, so no
        # EXIF, text chunk, ICC profile or tRNS can leak into the stored file.
        fresh = Image.frombytes(mode, size, pixels)
        png = self._encoder(fresh)

        if len(png) > self._limits.max_stored_bytes:
            raise ImageRejected(
                f"the stored PNG would be {len(png)} bytes; at most "
                f"{self._limits.max_stored_bytes} bytes are accepted"
            )
        if not _decodes_to(png, mode, size, pixels):
            logger.error(
                "pixel verification failed after re-encoding (mode=%s size=%sx%s)",
                mode,
                size[0],
                size[1],
            )
            raise ImageRejected(
                "internal check failed: the re-encoded pixels differ from the "
                "upload; nothing was stored"
            )
        return NormalizedImage(
            png=png,
            sha256=hashlib.sha256(png).hexdigest(),
            width=size[0],
            height=size[1],
            mode=mode,
            upload_mime=upload_mime,
            color_profile_dropped=color_dropped,
        )


# ---------------------------------------------------------------------------
# Module helpers
# ---------------------------------------------------------------------------
def _scan_png(data: bytes) -> _PngHeader:
    """Read IHDR and look for an APNG ``acTL`` chunk without decoding."""

    offset = len(PNG_MAGIC)
    if len(data) < offset + 8 + 13:
        raise ImageRejected("the PNG file is truncated")
    length, chunk_type = struct.unpack(">I4s", data[offset : offset + 8])
    if chunk_type != b"IHDR" or length != 13:
        raise ImageRejected("the PNG file is malformed (missing IHDR)")
    width, height, bit_depth, color_type = struct.unpack(
        ">IIBB", data[offset + 8 : offset + 18]
    )

    animated = False
    gray_trns: int | None = None
    position = offset
    while position + 8 <= len(data):
        length, chunk_type = struct.unpack(">I4s", data[position : position + 8])
        if chunk_type == b"IHDR" and position != offset:
            # Pillow would take its size from the LAST IHDR, bypassing the
            # area and bit-depth checks done on the first one.
            raise ImageRejected("the PNG file is malformed (more than one IHDR)")
        if chunk_type == b"acTL":
            animated = True
        elif chunk_type == b"tRNS" and color_type == 0 and length >= 2:
            body = data[position + 8 : position + 10]
            if len(body) == 2:
                gray_trns = struct.unpack(">H", body)[0]
        elif chunk_type in (b"IDAT", b"IEND"):
            # acTL and tRNS must precede the first IDAT.
            break
        position += 12 + length
    return _PngHeader(width, height, bit_depth, color_type, animated, gray_trns)


def _open(data: bytes, expected: str) -> Image.Image:
    try:
        return Image.open(io.BytesIO(data), formats=[expected])
    except _DECODE_ERRORS as exc:
        raise ImageRejected(f"the file is not a readable {expected} image") from exc


def _load(image: Image.Image) -> None:
    try:
        image.load()
    except _DECODE_ERRORS as exc:
        raise ImageRejected("the image is truncated or corrupt") from exc


def _has_color_info(image: Image.Image) -> bool:
    return any(image.info.get(key) is not None for key in _COLOR_INFO_KEYS)


def _png_to_canonical(image: Image.Image, header: _PngHeader) -> Image.Image:
    """Convert a decoded PNG losslessly to L, LA, RGB or RGBA."""

    mode = image.mode
    transparency = image.info.get("transparency")

    if mode in ("1", "L"):
        gray = image.convert("L") if mode == "1" else image
        if header.gray_trns is None:
            return gray
        # Pillow scales 1/2/4-bit grey pixels to 8 bit but handles the tRNS
        # key inconsistently (scaled for 1 bit, raw for 2/4 bit, so 2/4-bit
        # transparency is silently lost). Use the raw key from the chunk,
        # scale it like the pixels and build the alpha channel ourselves.
        bit_depth = header.bit_depth
        scale = 255 // ((1 << bit_depth) - 1) if bit_depth < 8 else 1
        key = header.gray_trns * scale
        alpha = gray.point(lambda value: 0 if value == key else 255)
        return Image.merge("LA", (gray, alpha))
    if mode == "RGB":
        # 8-bit RGB with a tRNS colour key: Pillow's conversion is correct
        # (covered by tests); without tRNS the image stays RGB.
        return image.convert("RGBA") if transparency is not None else image
    if mode == "P":
        return image.convert("RGBA" if transparency is not None else "RGB")
    if mode in ("LA", "RGBA"):
        return image
    raise ImageRejected(f"PNG colour mode {mode} is not supported")


def _decodes_to(png: bytes, mode: str, size: tuple[int, int], pixels: bytes) -> bool:
    try:
        decoded = Image.open(io.BytesIO(png), formats=["PNG"])
        decoded.load()
    except _DECODE_ERRORS:
        return False
    return (
        decoded.format == "PNG"
        and decoded.mode == mode
        and decoded.size == size
        and decoded.tobytes() == pixels
    )
