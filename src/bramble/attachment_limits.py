"""Phase-7 attachment limits (concept decision E5).

:class:`AttachmentLimits` bundles every numeric bound of the attachment
feature in one immutable object. The production values are the defaults;
tests inject smaller ones (a 500 MB quota cannot be exercised otherwise).

MB means 10**6 bytes throughout, as fixed in the concept.
"""

from __future__ import annotations

from dataclasses import dataclass

# Multipart framing around the file (boundaries, part headers). The request
# body may exceed the file limit by this much before it is refused outright.
_MULTIPART_OVERHEAD_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class AttachmentLimits:
    """Upper bounds for uploads, stored images and tool results.

    Parameters
    ----------
    max_upload_bytes:
        Largest accepted upload file (5 MB).
    max_pixels:
        Largest image area, checked from the header before decoding
        (16 megapixels).
    max_stored_bytes:
        Largest re-encoded PNG that may be stored (25 MB).
    max_per_entry:
        Images per journal entry (5). Enforced by ``JournalDB.append``.
    project_quota_bytes:
        Stored bytes per project, unbound uploads included (500 MB).
    max_result_bytes:
        Largest PNG placed inline in a tool result (1,450,000 B).
    preview_long_edge:
        Long edge of a preview in pixels (1568).
    unbound_ttl_seconds:
        Age after which an upload that was never bound is removed (24 h).
    ticket_ttl_seconds:
        Lifetime of an upload or download link (10 minutes).
    max_description_chars:
        Length bound of an attachment description (1-500 characters).
    """

    max_upload_bytes: int = 5_000_000
    max_pixels: int = 16_000_000
    max_stored_bytes: int = 25_000_000
    max_per_entry: int = 5
    project_quota_bytes: int = 500_000_000
    max_result_bytes: int = 1_450_000
    preview_long_edge: int = 1568
    unbound_ttl_seconds: int = 24 * 60 * 60
    ticket_ttl_seconds: int = 10 * 60
    max_description_chars: int = 500

    def __post_init__(self) -> None:
        for name in (
            "max_upload_bytes",
            "max_pixels",
            "max_stored_bytes",
            "max_per_entry",
            "project_quota_bytes",
            "max_result_bytes",
            "preview_long_edge",
            "unbound_ttl_seconds",
            "ticket_ttl_seconds",
            "max_description_chars",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an int")
            if value <= 0:
                raise ValueError(f"{name} must be positive")

    @property
    def max_request_bytes(self) -> int:
        """Largest accepted multipart request body (file plus framing)."""

        return self.max_upload_bytes + _MULTIPART_OVERHEAD_BYTES
