"""Value type for one stored image attachment (Phase 7)."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

ATTACHMENT_ROLES: tuple[str, ...] = ("reference", "expected", "actual", "evidence")
ATTACHMENT_ID_RE = re.compile(r"^att_[0-9a-f]{16}$")


@dataclass(frozen=True, slots=True)
class Attachment:
    """One row of ``journal_attachments``.

    Lifecycle (concept "Datenmodell"): *unbound* (``entry_id is None``) ->
    *bound* -> *deleted*; there is no way back. Uploads start unbound,
    ``JournalDB.append`` binds them (7.2), and only the admin UI deletes them
    (7.3). An unbound upload has no *deleted* state: its row is removed.
    """

    id: str
    project: str
    entry_id: int | None
    sha256: str
    stored_bytes: int
    width: int
    height: int
    mode: str
    upload_mime: str
    color_profile_dropped: bool
    description: str
    role: str
    created_at: str
    bound_at: str | None = None
    deleted_at: str | None = None
    deletion_entry_id: int | None = None

    @property
    def is_bound(self) -> bool:
        return self.entry_id is not None

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @property
    def state(self) -> str:
        """``deleted``, ``bound`` or ``unbound``."""

        if self.is_deleted:
            return "deleted"
        return "bound" if self.is_bound else "unbound"

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Attachment:
        """Build an :class:`Attachment` from a ``journal_attachments`` row."""

        return cls(
            id=row["id"],
            project=row["project"],
            entry_id=row["entry_id"],
            sha256=row["sha256"],
            stored_bytes=row["stored_bytes"],
            width=row["width"],
            height=row["height"],
            mode=row["mode"],
            upload_mime=row["upload_mime"],
            color_profile_dropped=bool(row["color_profile_dropped"]),
            description=row["description"],
            role=row["role"],
            created_at=row["created_at"],
            bound_at=row["bound_at"],
            deleted_at=row["deleted_at"],
            deletion_entry_id=row["deletion_entry_id"],
        )
