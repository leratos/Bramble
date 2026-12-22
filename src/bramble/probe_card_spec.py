"""Pixel dimensions and noise level of one image-probe card size."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProbeCardSpec:
    """Dimensions and field noise of one card size.

    ``noise_levels`` is the number of distinct values per RGB channel in the
    shape-field noise; 1 means no noise. Entropy per channel is
    ``log2(noise_levels)``, so together with the field area it fixes the PNG
    size. Calibrated empirically (see ``tests/test_image_probe_card.py``).
    """

    width: int
    height: int
    noise_levels: int
