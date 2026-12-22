"""Solution of one Phase-7.0 image-probe test card."""

from __future__ import annotations

from dataclasses import dataclass

from bramble.probe_shape import ProbeShape


@dataclass(frozen=True, slots=True)
class ProbeAnswer:
    """The solution of one card. Only ever logged, never sent to a client."""

    probe_id: str
    code: str
    shapes: tuple[ProbeShape, ...]
    size_bytes: int
    width: int
    height: int
