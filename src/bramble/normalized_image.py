"""Value type for an upload after pixel-exact re-encoding."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class NormalizedImage:
    """The PNG Bramble stores for one upload (concept decision E1).

    ``png`` is the freshly encoded file; ``sha256`` is computed over exactly
    these bytes. ``mode`` is the Pillow mode of the stored pixels (``L``,
    ``LA``, ``RGB`` or ``RGBA``). ``upload_mime`` records what was uploaded
    (``image/png`` or ``image/jpeg``). ``color_profile_dropped`` is ``True``
    when an ICC profile or gamma/colour chunks were removed: the pixel values
    are unchanged, but a colour-managed viewer may render them differently.
    """

    png: bytes
    sha256: str
    width: int
    height: int
    mode: str
    upload_mime: str
    color_profile_dropped: bool

    @property
    def stored_bytes(self) -> int:
        """Size of the stored PNG in bytes."""

        return len(self.png)
