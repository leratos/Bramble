"""Read-only attachment queries for the admin UI (Phase 7.3)."""

from __future__ import annotations

from bramble.admin_attachment_page import AdminAttachmentPage
from bramble.attachment import Attachment
from bramble.attachment_limits import AttachmentLimits
from bramble.attachment_store import AttachmentStore, live_attachments

PAGE_SIZE = 50

# Filter value -> SQL condition (constants only, never user input).
_STATE_CONDITIONS: dict[str, str] = {
    "all": "1 = 1",
    "bound": "deleted_at IS NULL AND entry_id IS NOT NULL",
    "unbound": "deleted_at IS NULL AND entry_id IS NULL",
    "deleted": "deleted_at IS NOT NULL",
}
STATES: tuple[str, ...] = tuple(_STATE_CONDITIONS)


class AdminAttachmentReadModel:
    """Overview pages and file sharing; never writes."""

    def __init__(
        self,
        store: AttachmentStore,
        limits: AttachmentLimits | None = None,
        *,
        page_size: int = PAGE_SIZE,
    ) -> None:
        self._store = store
        self._limits = limits if limits is not None else AttachmentLimits()
        self._page_size = page_size

    def page(self, project: str, *, state: str = "all", page: int = 1) -> AdminAttachmentPage:
        """Return one page; unknown states mean ``all``, pages are clamped."""

        if state not in _STATE_CONDITIONS:
            state = "all"
        sums = ", ".join(
            f"COALESCE(SUM({condition}), 0) AS n_{name}"
            for name, condition in _STATE_CONDITIONS.items()
        )
        with self._store.connect() as conn:
            row = conn.execute(
                f"SELECT {sums} FROM journal_attachments WHERE project = ?", (project,)
            ).fetchone()
            counts = {name: int(row[f"n_{name}"]) for name in _STATE_CONDITIONS}
            pages = max(1, -(-counts[state] // self._page_size))
            page = min(max(1, page), pages)
            rows = conn.execute(
                "SELECT * FROM journal_attachments "
                f"WHERE project = ? AND {_STATE_CONDITIONS[state]} "
                "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
                (project, self._page_size, (page - 1) * self._page_size),
            ).fetchall()
        return AdminAttachmentPage(
            items=tuple(Attachment.from_row(item) for item in rows),
            state=state,
            page=page,
            pages=pages,
            counts=counts,
            quota_used=self._store.quota_used(project),
            quota_limit=self._limits.project_quota_bytes,
        )

    def sharing_file(self, attachment: Attachment) -> tuple[Attachment, ...]:
        """Other non-deleted attachments (any project) with the same file."""

        with self._store.connect() as conn:
            users = live_attachments(conn, attachment.sha256)
        return tuple(other for other in users if other.id != attachment.id)
