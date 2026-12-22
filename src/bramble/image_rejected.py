"""Exception raised when an uploaded image cannot be stored pixel-exactly."""

from __future__ import annotations


class ImageRejected(ValueError):
    """An upload was refused; ``str(exc)`` is a user-facing reason.

    The message is shown to the uploader (browser or ``curl``), so it must
    name the reason without leaking server internals.
    """
