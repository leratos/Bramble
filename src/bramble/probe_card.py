"""A rendered Phase-7.0 image-probe test card."""

from __future__ import annotations

from dataclasses import dataclass

from bramble.probe_answer import ProbeAnswer


@dataclass(frozen=True, slots=True)
class ProbeCard:
    """A rendered card: PNG bytes plus its solution."""

    png: bytes
    answer: ProbeAnswer
