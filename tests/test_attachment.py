"""Tests for the :class:`bramble.attachment.Attachment` value type."""

from __future__ import annotations

import sqlite3

import pytest

from bramble.attachment import ATTACHMENT_ID_RE, ATTACHMENT_ROLES, Attachment
from bramble.journal_db import JournalDB


def _row(db: JournalDB, **overrides) -> sqlite3.Row:
    values = {
        "id": "att_0123456789abcdef",
        "project": "bramble",
        "sha256": "a" * 64,
        "stored_bytes": 10,
        "width": 3,
        "height": 2,
        "mode": "RGBA",
        "upload_mime": "image/png",
        "color_profile_dropped": 1,
        "description": "d",
        "role": "expected",
        "created_at": "2026-12-22T12:00:00.000000+00:00",
    }
    values.update(overrides)
    with sqlite3.connect(db.db_path) as conn:
        conn.row_factory = sqlite3.Row
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        conn.execute(
            f"INSERT INTO journal_attachments ({columns}) VALUES ({marks})",
            tuple(values.values()),
        )
        return conn.execute("SELECT * FROM journal_attachments").fetchone()


def test_from_row_unbound(db: JournalDB) -> None:
    attachment = Attachment.from_row(_row(db))
    assert attachment.id == "att_0123456789abcdef"
    assert attachment.color_profile_dropped is True
    assert attachment.entry_id is None
    assert not attachment.is_bound
    assert not attachment.is_deleted


def test_deleted_state(db: JournalDB) -> None:
    attachment = Attachment.from_row(_row(db, deleted_at="2026-12-23T00:00:00+00:00"))
    assert attachment.is_deleted


def test_roles_match_schema() -> None:
    assert ATTACHMENT_ROLES == ("reference", "expected", "actual", "evidence")


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("att_0123456789abcdef", True),
        ("att_0123456789ABCDEF", False),
        ("att_0123456789abcde", False),
        ("att_0123456789abcdef0", False),
        ("xatt_0123456789abcdef", False),
    ],
)
def test_id_pattern(value: str, ok: bool) -> None:
    assert bool(ATTACHMENT_ID_RE.match(value)) is ok
