"""Files plus table rows for image attachments (Phase 7).

:class:`AttachmentStore` owns ``journal_attachments`` and the PNG files under
``attachments_dir/<sha[0:2]>/<sha256>.png``. Two attachments with the same
hash share one file; a file is removed only when no non-deleted attachment
points at it any more.

The MCP server and the admin UI are two processes. Every operation that
touches both a file and a row therefore runs *inside* one
``BEGIN IMMEDIATE`` transaction (SQLite's write lock serialises them):
writing a file plus the INSERT, and checking references plus removing a file.
Files are written to a temporary name and moved into place with
:func:`os.replace`, so a reader never sees a partial PNG.

The table itself is created by :meth:`bramble.journal_db.JournalDB.initialize`.
Binding an upload to an entry happens in ``JournalDB.append``, in the same
transaction as the entry; deleting a stored image is the job of
``AttachmentDeleter`` (admin UI only).
"""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bramble.attachment import ATTACHMENT_ROLES, Attachment
from bramble.attachment_limits import AttachmentLimits
from bramble.image_rejected import ImageRejected
from bramble.normalized_image import NormalizedImage

logger = logging.getLogger(__name__)

_FILE_MODE = 0o640
_DIR_MODE = 0o750
_BUSY_TIMEOUT_SECONDS = 10.0


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    # Fixed width (microseconds always present) so ISO strings compare
    # correctly as text in SQL.
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


class AttachmentStore:
    """Persist and look up attachments.

    Parameters
    ----------
    db_path:
        The Bramble SQLite database (already initialised by ``JournalDB``).
    attachments_dir:
        Root directory of the PNG files.
    limits:
        Quota and lifetime bounds.
    clock:
        Returns the current UTC time; injectable for the 24-hour cleanup.
    """

    def __init__(
        self,
        db_path: Path,
        attachments_dir: Path,
        limits: AttachmentLimits | None = None,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._db_path = Path(db_path)
        self._dir = Path(attachments_dir)
        self._limits = limits if limits is not None else AttachmentLimits()
        self._clock = clock

    @property
    def attachments_dir(self) -> Path:
        return self._dir

    def initialize(self) -> None:
        """Create the attachment directory if it does not exist."""

        self._dir.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)

    def file_path(self, sha256: str) -> Path:
        """Where the PNG with ``sha256`` lives."""

        return self._dir / sha256[:2] / f"{sha256}.png"

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    def get(self, attachment_id: str) -> Attachment | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM journal_attachments WHERE id = ?", (attachment_id,)
            ).fetchone()
        return Attachment.from_row(row) if row is not None else None

    def quota_used(self, project: str) -> int:
        """Stored bytes counted against ``project`` (unbound included)."""

        with self.connect() as conn:
            return _quota_used(conn, project)

    def quota_left(self, project: str) -> int:
        return max(0, self._limits.project_quota_bytes - self.quota_used(project))

    def read_png(self, attachment: Attachment) -> bytes:
        """Return the stored PNG bytes.

        :raises FileNotFoundError: If the file is missing (e.g. restored DB
            without its image files); callers report that cleanly.
        """

        return self.file_path(attachment.sha256).read_bytes()

    def file_status(self, attachment: Attachment) -> str:
        """``present``, ``missing``, or ``no_directory`` (likely a wrong path)."""

        if not self._dir.is_dir():
            return "no_directory"
        return "present" if self.file_path(attachment.sha256).is_file() else "missing"

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------
    def save(
        self,
        *,
        attachment_id: str,
        project: str,
        description: str,
        role: str,
        image: NormalizedImage,
    ) -> Attachment:
        """Write the file (if new) and insert an unbound row, atomically.

        :raises ImageRejected: If the project quota would be exceeded.
        :raises ValueError: If ``attachment_id`` already exists or ``role``
            is not allowed.
        """

        if role not in ATTACHMENT_ROLES:
            raise ValueError(f"role {role!r} is not allowed")
        created_at = _iso(self._clock())
        path = self.file_path(image.sha256)
        created_file = False

        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                exists = conn.execute(
                    "SELECT 1 FROM journal_attachments WHERE id = ?", (attachment_id,)
                ).fetchone()
                if exists:
                    raise ValueError(f"attachment {attachment_id} already exists")
                used = _quota_used(conn, project)
                if used + image.stored_bytes > self._limits.project_quota_bytes:
                    raise ImageRejected(
                        f"project {project!r} has no storage left for this image "
                        f"({used} of {self._limits.project_quota_bytes} bytes used)"
                    )
                if not path.exists():
                    _write_atomically(path, image.png)
                    created_file = True
                conn.execute(
                    "INSERT INTO journal_attachments ("
                    "id, project, entry_id, sha256, stored_bytes, width, height, "
                    "mode, upload_mime, color_profile_dropped, description, role, "
                    "created_at) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        attachment_id,
                        project,
                        image.sha256,
                        image.stored_bytes,
                        image.width,
                        image.height,
                        image.mode,
                        image.upload_mime,
                        int(image.color_profile_dropped),
                        description,
                        role,
                        created_at,
                    ),
                )
                conn.execute("COMMIT")
            except BaseException:
                try:
                    if created_file:
                        # Remove the file BEFORE the rollback: ROLLBACK
                        # releases the write lock at once, and a concurrent
                        # save of the same image could then reference this
                        # file and commit before we unlink it.
                        path.unlink(missing_ok=True)
                finally:
                    # A failed COMMIT may already have ended the transaction.
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                raise

        return Attachment(
            id=attachment_id,
            project=project,
            entry_id=None,
            sha256=image.sha256,
            stored_bytes=image.stored_bytes,
            width=image.width,
            height=image.height,
            mode=image.mode,
            upload_mime=image.upload_mime,
            color_profile_dropped=image.color_profile_dropped,
            description=description,
            role=role,
            created_at=created_at,
        )

    def cleanup_unbound(self) -> int:
        """Remove uploads that were never bound and are older than the TTL.

        The rows are deleted outright (they never became part of the
        journal; the *deleted* state is reserved for the admin deletion
        path with its deletion entry). A file is removed only when no
        remaining non-deleted attachment shares it. Returns the number of
        rows removed; a failure rolls everything back and is logged, so the
        next run retries.
        """

        cutoff = _iso(self._clock() - timedelta(seconds=self._limits.unbound_ttl_seconds))
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT id, sha256 FROM journal_attachments "
                    "WHERE entry_id IS NULL AND deleted_at IS NULL AND created_at < ?",
                    (cutoff,),
                ).fetchall()
                if not rows:
                    conn.execute("COMMIT")
                    return 0
                conn.executemany(
                    "DELETE FROM journal_attachments WHERE id = ?",
                    [(row["id"],) for row in rows],
                )
                for sha256 in {row["sha256"] for row in rows}:
                    if not live_attachments(conn, sha256):
                        # A file that is already gone counts as removed.
                        self.file_path(sha256).unlink(missing_ok=True)
                conn.execute("COMMIT")
            except (OSError, sqlite3.Error):
                conn.execute("ROLLBACK")
                logger.exception("cleanup of unbound attachments failed; will retry")
                return 0
        logger.info("removed %d unbound attachment(s) older than the TTL", len(rows))
        return len(rows)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Open a connection without implicit transactions.

        Public for ``AttachmentDeleter``, which changes file and row in one
        ``BEGIN IMMEDIATE`` transaction of its own.
        """

        # isolation_level=None: no implicit transactions, so BEGIN IMMEDIATE
        # is issued explicitly where file and row must change together.
        conn = sqlite3.connect(
            self._db_path, timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            yield conn
        finally:
            conn.close()


def live_attachments(conn: sqlite3.Connection, sha256: str) -> tuple[Attachment, ...]:
    """Every non-deleted attachment (any project) that uses the file ``sha256``."""

    rows = conn.execute(
        "SELECT * FROM journal_attachments "
        "WHERE sha256 = ? AND deleted_at IS NULL ORDER BY created_at, id",
        (sha256,),
    ).fetchall()
    return tuple(Attachment.from_row(row) for row in rows)


def _quota_used(conn: sqlite3.Connection, project: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(stored_bytes), 0) FROM journal_attachments "
        "WHERE project = ? AND deleted_at IS NULL",
        (project,),
    ).fetchone()
    return int(row[0])


def _write_atomically(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=_DIR_MODE, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, _FILE_MODE)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
