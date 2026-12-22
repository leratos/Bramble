"""One shape on a Phase-7.0 image-probe test card."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProbeShape:
    """One shape on the card: kind, colour name and position name."""

    kind: str
    color: str
    position: str
