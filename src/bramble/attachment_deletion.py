"""Value type for one completed attachment deletion (Phase 7.3)."""

from __future__ import annotations

from dataclasses import dataclass

from bramble.attachment import Attachment

# What happened to the PNG file:
# removed  - deleted
# kept     - another non-deleted attachment still uses it
# missing  - it was already gone
# leftover - no longer retrievable, but the renamed file could not be deleted
FILE_OUTCOMES: tuple[str, ...] = ("removed", "kept", "missing", "leftover")


@dataclass(frozen=True, slots=True)
class AttachmentDeletion:
    """Result of :meth:`bramble.attachment_deleter.AttachmentDeleter.delete`.

    ``attachment`` is the row as it was before the deletion.
    ``deletion_entry_id`` is ``None`` for an unbound upload, which leaves no
    journal entry.
    """

    attachment: Attachment
    deletion_entry_id: int | None
    file: str
