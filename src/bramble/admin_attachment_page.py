"""Value type for one page of the admin attachment overview (Phase 7.3)."""

from __future__ import annotations

from dataclasses import dataclass

from bramble.attachment import Attachment


@dataclass(frozen=True, slots=True)
class AdminAttachmentPage:
    """Attachments of one project, newest first, plus counts per state."""

    items: tuple[Attachment, ...]
    state: str
    page: int
    pages: int
    counts: dict[str, int]
    quota_used: int
    quota_limit: int
