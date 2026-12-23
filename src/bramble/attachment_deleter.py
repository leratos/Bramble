"""Delete one image attachment on behalf of the admin UI (Phase 7.3).

There is deliberately no MCP tool for this. Database and file cannot share a
real transaction, so the file is handled in two steps:

1. Inside ``BEGIN IMMEDIATE`` the file is *renamed* ("parked"). From then on it
   is no longer retrievable, but every later failure (journal entry, audit,
   COMMIT) can still rename it back before the write lock is released.
2. After the COMMIT the parked file is deleted for good.

A crash between the steps, or a failing final delete, leaves a parked file.
:meth:`AttachmentDeleter.recover_parked_files` settles those at the next start.
"""

from __future__ import annotations

import logging
import os
import secrets
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from bramble.admin_audit import AdminAuditLog
from bramble.attachment import Attachment
from bramble.attachment_deletion import AttachmentDeletion
from bramble.attachment_deletion_refused import AttachmentDeletionRefused
from bramble.attachment_store import AttachmentStore, live_attachments
from bramble.journal_db import insert_entry
from bramble.journal_entry import JournalEntry, JournalStatus

logger = logging.getLogger(__name__)

MAX_REASON_CHARS = 1000
AUDIT_ACTION = "attachment.delete"
_PARKED_SUFFIX = ".deleted"


class AttachmentDeleter:
    """Mark or remove an attachment, its file, and leave a trace.

    Parameters
    ----------
    store:
        Locates the files and opens database connections.
    audit_log:
        Receives the success event in the same transaction.
    translate:
        ``t(key)`` for the text of the deletion entry (admin language).
    """

    def __init__(
        self,
        store: AttachmentStore,
        audit_log: AdminAuditLog,
        translate: Callable[[str], str],
    ) -> None:
        self._store = store
        self._audit_log = audit_log
        self._t = translate

    def delete(
        self,
        attachment_id: str,
        *,
        expected_state: str,
        reason: str,
        actor: str,
        client_ip: str | None = None,
    ) -> AttachmentDeletion:
        """Delete one attachment or change nothing at all.

        A bound image keeps its row: it is marked as deleted and a ``notiz``
        with the reason is linked to the original entry. An unbound upload
        never became part of the journal, so its row is removed and only the
        audit log records it. ``expected_state`` (``bound``/``unbound``) is
        what the operator confirmed.

        :raises AttachmentDeletionRefused: If nothing was deleted.
        """

        reason = normalise_reason(reason)
        parked: tuple[Path, Path] | None = None
        try:
            with self._store.connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    attachment = _load_deletable(conn, attachment_id, expected_state)
                    if not self._store.attachments_dir.is_dir():
                        # Most likely a wrong path. Without this check every
                        # image would count as "file already gone".
                        raise AttachmentDeletionRefused("directory_missing")
                    path = self._store.file_path(attachment.sha256)
                    shared = len(live_attachments(conn, attachment.sha256)) > 1
                    if shared:
                        outcome = "kept"
                    else:
                        parked = _park(path)
                        outcome = "removed" if parked else "missing"
                    entry_id = self._write_rows(conn, attachment, reason, actor, outcome)
                    self._audit_log.append_on(
                        conn,
                        actor=actor,
                        action=AUDIT_ACTION,
                        target_type="attachment",
                        target=attachment.id,
                        result="success",
                        client_ip=client_ip,
                        details={
                            "project": attachment.project,
                            "sha256": attachment.sha256,
                            "state": expected_state,
                            "entry_id": attachment.entry_id,
                            "deletion_entry_id": entry_id,
                            "file": outcome,
                            "reason": reason,
                        },
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    try:
                        if parked is not None:
                            # Before the ROLLBACK: it releases the write lock.
                            _unpark(*parked)
                    finally:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                    raise
        except OSError as exc:
            logger.exception("attachment %s not deleted: file error", attachment_id)
            raise AttachmentDeletionRefused("file_error") from exc
        except sqlite3.Error as exc:
            logger.exception("attachment %s not deleted: database error", attachment_id)
            raise AttachmentDeletionRefused("database_error") from exc

        if parked is not None and not self._remove_parked(parked[1]):
            outcome = "leftover"
            self._audit_leftover(attachment, actor, client_ip)
        logger.info(
            "attachment deleted id=%s project=%s file=%s",
            attachment.id,
            attachment.project,
            outcome,
        )
        return AttachmentDeletion(attachment, entry_id, outcome)

    def recover_parked_files(self) -> None:
        """Settle parked files left behind by a crash or a failed delete.

        If a non-deleted attachment still needs the file (the deletion was
        never committed), it is renamed back; otherwise it is removed. Problems
        are logged and never stop the admin UI from starting.
        """

        root = self._store.attachments_dir
        if not root.is_dir():
            return
        try:
            with self._store.connect() as conn:
                # Under the write lock no other deletion is half done.
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for parked in root.glob(f"??/.*{_PARKED_SUFFIX}"):
                        sha256 = parked.name[1:].split(".", 1)[0]
                        path = self._store.file_path(sha256)
                        if live_attachments(conn, sha256) and not path.exists():
                            os.replace(parked, path)
                            logger.warning("restored attachment file %s", path.name)
                        else:
                            parked.unlink(missing_ok=True)
                            logger.info("removed leftover attachment file %s", parked.name)
                finally:
                    conn.execute("ROLLBACK")  # read-only on the database side
        except (OSError, sqlite3.Error):
            logger.exception("recovery of parked attachment files failed")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _write_rows(
        self,
        conn: sqlite3.Connection,
        attachment: Attachment,
        reason: str,
        actor: str,
        outcome: str,
    ) -> int | None:
        if attachment.entry_id is None:
            conn.execute(
                "DELETE FROM journal_attachments WHERE id = ?", (attachment.id,)
            )
            return None
        entry_id = insert_entry(
            conn, self._deletion_entry(attachment, reason, actor, outcome)
        )
        conn.execute(
            "UPDATE journal_attachments SET deleted_at = ?, deletion_entry_id = ? "
            "WHERE id = ?",
            (
                datetime.now(UTC).isoformat(timespec="microseconds"),
                entry_id,
                attachment.id,
            ),
        )
        return entry_id

    def _deletion_entry(
        self, attachment: Attachment, reason: str, actor: str, outcome: str
    ) -> JournalEntry:
        t = self._t
        return JournalEntry(
            project=attachment.project,
            status=JournalStatus.NOTIZ,
            title=f"{t('att_entry_title')}: {attachment.id}",
            content="\n".join(
                [
                    f"{t('att_entry_attachment')}: {attachment.id}",
                    f"{t('att_entry_origin')}: #{attachment.entry_id}",
                    f"{t('att_entry_file')}: {t('att_entry_file_' + outcome)}",
                    f"{t('att_entry_reason')}: {reason}",
                ]
            ),
            actor=actor,
            client="admin-ui",
            source="admin-ui",
            tags=("admin-ui",),
            links=(
                {"to_entry_id": attachment.entry_id, "relation": "adds_context_to"},
            ),
        )

    @staticmethod
    def _remove_parked(parked: Path) -> bool:
        try:
            parked.unlink(missing_ok=True)
        except OSError:
            logger.exception("parked attachment file %s could not be deleted", parked)
            return False
        return True

    def _audit_leftover(
        self, attachment: Attachment, actor: str, client_ip: str | None
    ) -> None:
        # The deletion itself is committed and audited; a failure here must
        # not turn it into an error page.
        try:
            self._audit_log.append(
                actor=actor,
                action="attachment.file_leftover",
                target_type="attachment",
                target=attachment.id,
                result="error",
                client_ip=client_ip,
                details={"project": attachment.project, "sha256": attachment.sha256},
            )
        except sqlite3.Error:
            logger.exception("could not audit the leftover file of %s", attachment.id)


def normalise_reason(reason: str) -> str:
    """Trim the reason (browsers send CRLF) or refuse the deletion."""

    text = reason.replace("\r\n", "\n").strip()
    if not text:
        raise AttachmentDeletionRefused("reason_missing")
    if len(text) > MAX_REASON_CHARS:
        raise AttachmentDeletionRefused("reason_too_long")
    return text


def _load_deletable(
    conn: sqlite3.Connection, attachment_id: str, expected_state: str
) -> Attachment:
    row = conn.execute(
        "SELECT * FROM journal_attachments WHERE id = ?", (attachment_id,)
    ).fetchone()
    if row is None:
        raise AttachmentDeletionRefused("not_found")
    attachment = Attachment.from_row(row)
    if attachment.is_deleted:
        raise AttachmentDeletionRefused("already_deleted")
    if attachment.state != expected_state:
        raise AttachmentDeletionRefused("state_changed")
    return attachment


def _park(path: Path) -> tuple[Path, Path] | None:
    """Rename the file out of reach; ``None`` if it is already gone."""

    parked = path.with_name(f".{path.name}.{secrets.token_hex(4)}{_PARKED_SUFFIX}")
    try:
        os.replace(path, parked)
    except FileNotFoundError:
        return None
    return path, parked


def _unpark(path: Path, parked: Path) -> None:
    try:
        os.replace(parked, path)
    except OSError:
        logger.critical("could not restore %s from %s", path, parked)
        raise
