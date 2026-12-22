"""Header facts of an uploaded PNG, read from the raw bytes (Phase 7.1)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ImagePngHeader:
    """What :class:`bramble.image_normalizer.ImageNormalizer` checks before decoding."""

    width: int
    height: int
    bit_depth: int
    color_type: int
    animated: bool
    # Raw tRNS grey sample (colour type 0 only), read from the chunk itself:
    # Pillow scales it for 1-bit images but not for 2/4-bit ones.
    gray_trns: int | None
