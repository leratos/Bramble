"""Pixel-exactness tests for :class:`bramble.image_normalizer.ImageNormalizer`.

Concept section "Tests / Pixelgenauigkeit": every accepted upload decodes to
exactly the stored pixels; everything else is rejected before anything is
stored.
"""

from __future__ import annotations

import hashlib
import struct

import pytest
from PIL import Image, ImageOps

from bramble.attachment_limits import AttachmentLimits
from bramble.image_normalizer import ImageNormalizer
from bramble.image_rejected import ImageRejected
from tests.image_samples import (
    chunk,
    decode,
    encode,
    png_chunk_types,
    random_image,
    raw_png,
)


@pytest.fixture()
def normalizer() -> ImageNormalizer:
    return ImageNormalizer()


def _pixels(data: bytes) -> tuple[str, tuple[int, int], bytes]:
    image = decode(data)
    return image.mode, image.size, image.tobytes()


# ---------------------------------------------------------------------------
# 8-bit PNG modes: stored pixels identical to the upload
# ---------------------------------------------------------------------------
class TestPngIdentity:
    @pytest.mark.parametrize("mode", ["L", "LA", "RGB", "RGBA"])
    def test_random_pixels_are_identical(self, normalizer, mode) -> None:
        source = random_image(mode, (37, 23))
        result = normalizer.normalize(encode(source))
        assert result.mode == mode
        assert (result.width, result.height) == (37, 23)
        assert _pixels(result.png) == (mode, (37, 23), source.tobytes())

    def test_rgba_keeps_colour_under_alpha_zero(self, normalizer) -> None:
        # Colour values under fully transparent pixels must survive (sprite
        # work relies on them); a premultiplying encoder would zero them.
        source = Image.new("RGBA", (4, 1))
        source.putdata([(200, 100, 50, 0), (1, 2, 3, 0), (9, 9, 9, 255), (0, 0, 0, 0)])
        result = normalizer.normalize(encode(source))
        assert decode(result.png).tobytes() == source.tobytes()

    def test_la_keeps_grey_under_alpha_zero(self, normalizer) -> None:
        source = Image.new("LA", (2, 1))
        source.putdata([(123, 0), (7, 0)])
        result = normalizer.normalize(encode(source))
        assert decode(result.png).tobytes() == source.tobytes()

    def test_sha256_is_over_the_stored_png(self, normalizer) -> None:
        result = normalizer.normalize(encode(random_image("RGB", (8, 8))))
        assert result.sha256 == hashlib.sha256(result.png).hexdigest()
        assert result.stored_bytes == len(result.png)
        assert result.upload_mime == "image/png"


# ---------------------------------------------------------------------------
# Palette, 1-bit, tRNS: identical to the lossless conversion
# ---------------------------------------------------------------------------
class TestLosslessConversion:
    def test_palette_without_transparency_becomes_rgb(self, normalizer) -> None:
        plte = chunk(b"PLTE", bytes([10, 20, 30, 40, 50, 60, 70, 80, 90]))
        data = raw_png(3, 1, 8, 3, [bytes([0, 1, 2])], before_idat=plte)
        result = normalizer.normalize(data)
        assert result.mode == "RGB"
        assert decode(result.png).tobytes() == bytes([10, 20, 30, 40, 50, 60, 70, 80, 90])

    def test_palette_with_trns_becomes_rgba(self, normalizer) -> None:
        plte = chunk(b"PLTE", bytes([10, 20, 30, 40, 50, 60]))
        trns = chunk(b"tRNS", bytes([0, 128]))
        data = raw_png(2, 1, 8, 3, [bytes([0, 1])], before_idat=plte + trns)
        result = normalizer.normalize(data)
        assert result.mode == "RGBA"
        assert decode(result.png).tobytes() == bytes([10, 20, 30, 0, 40, 50, 60, 128])

    def test_low_bit_palette(self, normalizer) -> None:
        plte = chunk(b"PLTE", bytes([1, 2, 3, 4, 5, 6]))
        data = raw_png(4, 1, 2, 3, [bytes([0b00010001])], before_idat=plte)
        result = normalizer.normalize(data)
        assert decode(result.png).tobytes() == bytes([1, 2, 3, 4, 5, 6] * 2)

    def test_one_bit_grey_becomes_l(self, normalizer) -> None:
        data = raw_png(8, 1, 1, 0, [bytes([0b10101010])])
        result = normalizer.normalize(data)
        assert result.mode == "L"
        assert decode(result.png).tobytes() == bytes([255, 0] * 4)

    def test_one_bit_grey_with_trns(self, normalizer) -> None:
        trns = chunk(b"tRNS", struct.pack(">H", 1))
        data = raw_png(4, 1, 1, 0, [bytes([0b10100000])], before_idat=trns)
        result = normalizer.normalize(data)
        assert result.mode == "LA"
        assert decode(result.png).tobytes() == bytes([255, 0, 0, 255, 255, 0, 0, 255])

    def test_two_bit_grey_with_trns_keeps_transparency(self, normalizer) -> None:
        # Regression for a Pillow quirk: it keeps the raw tRNS sample (1) but
        # scales 2-bit pixels to 8 bit (1 -> 85), so its own conversion loses
        # the transparency silently.
        trns = chunk(b"tRNS", struct.pack(">H", 1))
        data = raw_png(4, 1, 2, 0, [bytes([0b00011011])], before_idat=trns)
        result = normalizer.normalize(data)
        assert result.mode == "LA"
        assert decode(result.png).tobytes() == bytes([0, 255, 85, 0, 170, 255, 255, 255])

    def test_four_bit_grey_with_trns(self, normalizer) -> None:
        trns = chunk(b"tRNS", struct.pack(">H", 15))
        data = raw_png(2, 1, 4, 0, [bytes([0x0F])], before_idat=trns)
        result = normalizer.normalize(data)
        assert decode(result.png).tobytes() == bytes([0, 255, 255, 0])

    def test_eight_bit_grey_with_trns(self, normalizer) -> None:
        trns = chunk(b"tRNS", struct.pack(">H", 7))
        data = raw_png(3, 1, 8, 0, [bytes([5, 7, 9])], before_idat=trns)
        result = normalizer.normalize(data)
        assert decode(result.png).tobytes() == bytes([5, 255, 7, 0, 9, 255])

    def test_rgb_with_trns_becomes_rgba(self, normalizer) -> None:
        trns = chunk(b"tRNS", struct.pack(">HHH", 4, 5, 6))
        data = raw_png(2, 1, 8, 2, [bytes([1, 2, 3, 4, 5, 6])], before_idat=trns)
        result = normalizer.normalize(data)
        assert result.mode == "RGBA"
        assert decode(result.png).tobytes() == bytes([1, 2, 3, 255, 4, 5, 6, 0])

    def test_no_trns_chunk_in_result(self, normalizer) -> None:
        trns = chunk(b"tRNS", struct.pack(">HHH", 4, 5, 6))
        data = raw_png(2, 1, 8, 2, [bytes([1, 2, 3, 4, 5, 6])], before_idat=trns)
        assert b"tRNS" not in png_chunk_types(normalizer.normalize(data).png)


# ---------------------------------------------------------------------------
# JPEG: stored as PNG, identical to the (rotated) decoded JPEG
# ---------------------------------------------------------------------------
class TestJpeg:
    @pytest.mark.parametrize("orientation", range(1, 9))
    def test_all_eight_exif_orientations(self, normalizer, orientation) -> None:
        source = random_image("RGB", (6, 3))
        exif = Image.Exif()
        exif[0x0112] = orientation
        data = encode(source, "JPEG", exif=exif, quality=90)
        expected = ImageOps.exif_transpose(decode(data))

        result = normalizer.normalize(data)
        assert result.upload_mime == "image/jpeg"
        assert (result.width, result.height) == expected.size
        assert _pixels(result.png) == ("RGB", expected.size, expected.tobytes())

    def test_greyscale_jpeg(self, normalizer) -> None:
        data = encode(random_image("L", (5, 5)), "JPEG")
        result = normalizer.normalize(data)
        assert _pixels(result.png) == ("L", (5, 5), decode(data).tobytes())

    def test_icc_profile_is_dropped_and_flagged(self, normalizer) -> None:
        data = encode(random_image("RGB", (4, 4)), "JPEG", icc_profile=b"fake-icc")
        result = normalizer.normalize(data)
        assert result.color_profile_dropped is True
        assert "icc_profile" not in decode(result.png).info


# ---------------------------------------------------------------------------
# Rejections
# ---------------------------------------------------------------------------
class TestRejections:
    def test_16_bit_rgb_is_rejected(self, normalizer) -> None:
        # Pillow would read this as plain 8-bit RGB without complaint.
        data = raw_png(1, 1, 16, 2, [struct.pack(">HHH", 0x1234, 0x5678, 0x9ABC)])
        with pytest.raises(ImageRejected, match="16 bits"):
            normalizer.normalize(data)

    def test_16_bit_grey_is_rejected(self, normalizer) -> None:
        data = raw_png(1, 1, 16, 0, [struct.pack(">H", 0x1234)])
        with pytest.raises(ImageRejected, match="16 bits"):
            normalizer.normalize(data)

    def test_apng_is_rejected(self, normalizer) -> None:
        frames = [Image.new("RGB", (4, 4), "red"), Image.new("RGB", (4, 4), "blue")]
        data = encode(frames[0], "PNG", save_all=True, append_images=frames[1:])
        with pytest.raises(ImageRejected, match="APNG"):
            normalizer.normalize(data)

    def test_mpo_is_rejected(self, normalizer) -> None:
        frames = [Image.new("RGB", (4, 4), "red"), Image.new("RGB", (4, 4), "blue")]
        data = encode(frames[0], "MPO", save_all=True, append_images=frames[1:])
        with pytest.raises(ImageRejected, match="MPO"):
            normalizer.normalize(data)

    def test_cmyk_jpeg_is_rejected(self, normalizer) -> None:
        data = encode(Image.new("CMYK", (2, 2)), "JPEG")
        with pytest.raises(ImageRejected, match="CMYK"):
            normalizer.normalize(data)

    def test_svg_is_rejected(self, normalizer) -> None:
        with pytest.raises(ImageRejected, match="only PNG and JPEG"):
            normalizer.normalize(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')

    @pytest.mark.parametrize("fmt", ["GIF", "BMP", "WEBP"])
    def test_other_formats_are_rejected(self, normalizer, fmt) -> None:
        with pytest.raises(ImageRejected, match="only PNG and JPEG"):
            normalizer.normalize(encode(Image.new("RGB", (2, 2)), fmt))

    def test_wrong_magic_bytes(self, normalizer) -> None:
        data = b"\x89PNX\r\n\x1a\n" + encode(Image.new("RGB", (2, 2)))[8:]
        with pytest.raises(ImageRejected, match="only PNG and JPEG"):
            normalizer.normalize(data)

    def test_png_disguised_as_jpeg_magic_is_rejected(self, normalizer) -> None:
        with pytest.raises(ImageRejected):
            normalizer.normalize(b"\xff\xd8\xff" + b"\x00" * 64)

    def test_truncated_png(self, normalizer) -> None:
        data = encode(random_image("RGB", (64, 64)))
        with pytest.raises(ImageRejected, match="truncated or corrupt"):
            normalizer.normalize(data[: len(data) // 2])

    def test_truncated_png_header(self, normalizer) -> None:
        with pytest.raises(ImageRejected, match="truncated"):
            normalizer.normalize(encode(Image.new("RGB", (2, 2)))[:20])

    def test_truncated_jpeg(self, normalizer) -> None:
        data = encode(random_image("RGB", (64, 64)), "JPEG")
        with pytest.raises(ImageRejected):
            normalizer.normalize(data[: len(data) // 2])

    def test_empty_file(self, normalizer) -> None:
        with pytest.raises(ImageRejected, match="empty"):
            normalizer.normalize(b"")

    def test_upload_over_size_limit(self) -> None:
        normalizer = ImageNormalizer(AttachmentLimits(max_upload_bytes=100))
        with pytest.raises(ImageRejected, match="larger than 100 bytes"):
            normalizer.normalize(encode(random_image("RGB", (16, 16))))

    def test_stored_png_over_limit(self) -> None:
        normalizer = ImageNormalizer(AttachmentLimits(max_stored_bytes=100))
        with pytest.raises(ImageRejected, match="stored PNG"):
            normalizer.normalize(encode(random_image("RGB", (16, 16))))


# ---------------------------------------------------------------------------
# Area limit is checked before decoding
# ---------------------------------------------------------------------------
class TestAreaLimit:
    def test_png_area_rejected_from_ihdr_without_decoding(self, monkeypatch) -> None:
        # IHDR claims 5000x5000 (25 MP) but there is no pixel data at all: the
        # rejection must come from the header, before Pillow is involved.
        data = raw_png(5000, 5000, 8, 2, [])
        opened = []
        monkeypatch.setattr(Image, "open", lambda *a, **k: opened.append(1))
        with pytest.raises(ImageRejected, match="at most 16000000 pixels"):
            ImageNormalizer().normalize(data)
        assert opened == []

    def test_second_ihdr_is_rejected_before_decoding(self, monkeypatch) -> None:
        # A small first IHDR passes the area check; Pillow would take the
        # size from the second one (8000x8000) and allocate for that.
        big = struct.pack(">IIBBBBB", 8000, 8000, 8, 2, 0, 0, 0)
        data = raw_png(2, 1, 8, 0, [bytes([1, 2])], before_idat=chunk(b"IHDR", big))
        opened = []
        monkeypatch.setattr(Image, "open", lambda *a, **k: opened.append(1))
        with pytest.raises(ImageRejected, match="more than one IHDR"):
            ImageNormalizer().normalize(data)
        assert opened == []

    def test_jpeg_area_rejected_before_load(self, monkeypatch) -> None:
        data = encode(Image.new("RGB", (40, 30)), "JPEG")
        normalizer = ImageNormalizer(AttachmentLimits(max_pixels=1000))
        loaded = []
        original_load = Image.Image.load

        def spy(self, *args, **kwargs):
            loaded.append(1)
            return original_load(self, *args, **kwargs)

        monkeypatch.setattr("PIL.ImageFile.ImageFile.load", spy)
        with pytest.raises(ImageRejected, match="at most 1000 pixels"):
            normalizer.normalize(data)
        assert loaded == []

    def test_exact_limit_is_accepted(self) -> None:
        normalizer = ImageNormalizer(AttachmentLimits(max_pixels=100))
        assert normalizer.normalize(encode(Image.new("L", (10, 10)))).width == 10


# ---------------------------------------------------------------------------
# Metadata is stripped
# ---------------------------------------------------------------------------
class TestMetadataStripped:
    def test_png_text_exif_icc_gamma_are_absent(self, normalizer) -> None:
        extra = (
            chunk(b"gAMA", struct.pack(">I", 45455))
            + chunk(b"tEXt", b"Comment\x00secret")
            + chunk(b"eXIf", b"MM\x00*\x00\x00\x00\x08\x00\x00")
        )
        data = raw_png(2, 1, 8, 0, [bytes([1, 2])], before_idat=extra)
        result = normalizer.normalize(data)
        assert set(png_chunk_types(result.png)) <= {b"IHDR", b"IDAT", b"IEND"}
        assert result.color_profile_dropped is True
        assert decode(result.png).tobytes() == bytes([1, 2])

    def test_jpeg_exif_and_gps_are_absent(self, normalizer) -> None:
        exif = Image.Exif()
        exif[0x010F] = "CameraMaker"  # Make
        exif[0x8825] = {1: "N", 2: (52.0, 31.0, 0.0)}  # GPS IFD
        data = encode(random_image("RGB", (4, 4)), "JPEG", exif=exif)
        result = normalizer.normalize(data)
        assert set(png_chunk_types(result.png)) <= {b"IHDR", b"IDAT", b"IEND"}
        assert b"CameraMaker" not in result.png
        assert not decode(result.png).getexif()

    def test_plain_png_reports_no_profile_dropped(self, normalizer) -> None:
        result = normalizer.normalize(encode(random_image("RGB", (4, 4))))
        assert result.color_profile_dropped is False


# ---------------------------------------------------------------------------
# The guarantee is checked, not assumed
# ---------------------------------------------------------------------------
class TestVerification:
    def test_faulty_encoder_is_caught(self) -> None:
        def flipping_encoder(image: Image.Image) -> bytes:
            return encode(image.transpose(Image.Transpose.FLIP_LEFT_RIGHT))

        normalizer = ImageNormalizer(encoder=flipping_encoder)
        with pytest.raises(ImageRejected, match="nothing was stored"):
            normalizer.normalize(encode(random_image("RGB", (8, 8))))

    def test_encoder_changing_mode_is_caught(self) -> None:
        normalizer = ImageNormalizer(encoder=lambda image: encode(image.convert("RGBA")))
        with pytest.raises(ImageRejected, match="differ"):
            normalizer.normalize(encode(random_image("RGB", (8, 8))))

    def test_encoder_returning_garbage_is_caught(self) -> None:
        normalizer = ImageNormalizer(encoder=lambda image: b"not a png")
        with pytest.raises(ImageRejected, match="differ"):
            normalizer.normalize(encode(random_image("RGB", (8, 8))))

    def test_non_bytes_input(self, normalizer) -> None:
        with pytest.raises(TypeError):
            normalizer.normalize("text")  # type: ignore[arg-type]
