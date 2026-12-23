"""Tests for :class:`bramble.attachment_deleter.AttachmentDeleter` (Phase 7.3)."""

from __future__ import annotations

import os
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bramble import attachment_deleter as deleter_module
from bramble.admin_audit import AdminAuditLog
from bramble.admin_i18n import make_translator
from bramble.attachment_deleter import MAX_REASON_CHARS, AttachmentDeleter
from bramble.attachment_deletion_refused import AttachmentDeletionRefused
from bramble.attachment_renderer import AttachmentRenderer
from bramble.attachment_store import AttachmentStore
from bramble.attachment_ticket_store import AttachmentTicketStore
from bramble.image_normalizer import ImageNormalizer
from bramble.journal_db import JournalDB
from bramble.journal_entry import JournalEntry, JournalLinkRelation, JournalStatus
from bramble.normalized_image import NormalizedImage
from tests.image_samples import encode, random_image

ROUNDS = 10


def _image() -> NormalizedImage:
    return ImageNormalizer().normalize(encode(random_image("RGB", (8, 8))))


class _Setup:
    def __init__(self, db: JournalDB, tmp_path: Path) -> None:
        self.db = db
        self.store = AttachmentStore(db.db_path, tmp_path / "attachments")
        self.store.initialize()
        self.audit = AdminAuditLog(db)
        self.audit.initialize()
        self.deleter = AttachmentDeleter(self.store, self.audit, make_translator("de"))
        self._count = 0

    def upload(self, image: NormalizedImage | None = None, project: str = "bramble") -> str:
        self._count += 1
        attachment_id = f"att_{self._count:016x}"
        self.save(attachment_id, image or _image(), project)
        return attachment_id

    def save(self, attachment_id: str, image: NormalizedImage, project="bramble") -> None:
        self.store.save(
            attachment_id=attachment_id,
            project=project,
            description="synthetic",
            role="evidence",
            image=image,
        )

    def bind(self, attachment_id: str, project: str = "bramble") -> int:
        entry = self.db.append(
            JournalEntry(project=project, status=JournalStatus.NOTIZ, content="Beleg"),
            attachment_ids=[attachment_id],
        )
        assert entry.id is not None
        return entry.id

    def path(self, attachment_id: str) -> Path:
        attachment = self.store.get(attachment_id)
        assert attachment is not None
        return self.store.file_path(attachment.sha256)

    def delete(self, attachment_id: str, state: str = "bound", reason: str = "Test"):
        return self.deleter.delete(
            attachment_id, expected_state=state, reason=reason, actor="admin"
        )

    def files(self) -> list[Path]:
        return [p for p in self.store.attachments_dir.rglob("*") if p.is_file()]

    def snapshot(self) -> tuple:
        with sqlite3.connect(self.db.db_path) as conn:
            return tuple(
                tuple(conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall())
                for table in ("journal_attachments", "journal_entries", "admin_audit_events")
            )


@pytest.fixture()
def setup(db: JournalDB, tmp_path: Path) -> _Setup:
    return _Setup(db, tmp_path)


def _refused(setup: _Setup, code: str, *args, **kwargs) -> None:
    with pytest.raises(AttachmentDeletionRefused) as info:
        setup.delete(*args, **kwargs)
    assert info.value.code == code


class TestBound:
    def test_marks_row_writes_entry_and_removes_file(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        origin = setup.bind(attachment_id)

        result = setup.delete(attachment_id, reason="  falsches Bild\r\nZeile 2 ")

        assert result.file == "removed"
        assert setup.files() == []
        row = setup.store.get(attachment_id)
        assert row is not None and row.is_deleted
        assert row.deletion_entry_id == result.deletion_entry_id
        assert row.entry_id == origin and row.description == "synthetic"

        entry, original = setup.db.read("bramble")
        assert entry.id == result.deletion_entry_id
        assert entry.status is JournalStatus.NOTIZ
        assert (entry.actor, entry.client, entry.source) == ("admin", "admin-ui", "admin-ui")
        assert entry.tags == ("admin-ui",)
        assert "falsches Bild\nZeile 2" in entry.content
        assert attachment_id in entry.content and attachment_id in entry.title
        assert [(link.entry_id, link.relation) for link in entry.links] == [
            (origin, JournalLinkRelation.ADDS_CONTEXT_TO)
        ]
        assert original.id == origin and original.content == "Beleg"
        assert original.attachments[0].is_deleted

    def test_success_is_audited(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        origin = setup.bind(attachment_id)
        result = setup.delete(attachment_id, reason="weg")
        (event,) = setup.audit.read_recent()
        assert (event.action, event.target, event.result) == (
            "attachment.delete",
            attachment_id,
            "success",
        )
        assert event.details["reason"] == "weg"
        assert event.details["project"] == "bramble"
        assert event.details["sha256"] == result.attachment.sha256
        assert event.details["entry_id"] == origin
        assert event.details["deletion_entry_id"] == result.deletion_entry_id

    def test_second_delete_is_refused(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        setup.bind(attachment_id)
        setup.delete(attachment_id)
        before = setup.snapshot()
        _refused(setup, "already_deleted", attachment_id)
        assert setup.snapshot() == before

    def test_frees_quota(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        setup.bind(attachment_id)
        assert setup.store.quota_used("bramble") > 0
        setup.delete(attachment_id)
        assert setup.store.quota_used("bramble") == 0

    def test_attachment_get_reports_deleted(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        setup.bind(attachment_id)
        result = setup.delete(attachment_id)
        renderer = AttachmentRenderer(
            setup.store, AttachmentTicketStore(600), "https://journal.example.com"
        )
        blocks = renderer.render(attachment_id).content
        assert len(blocks) == 1
        assert "status: deleted" in blocks[0].text
        assert f"deletion_entry_id: {result.deletion_entry_id}" in blocks[0].text


class TestUnbound:
    def test_removes_row_and_file_without_entry(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        result = setup.delete(attachment_id, "unbound", reason="Testbild")
        assert result.deletion_entry_id is None and result.file == "removed"
        assert setup.store.get(attachment_id) is None
        assert setup.files() == []
        assert setup.db.read("bramble") == []
        (event,) = setup.audit.read_recent()
        assert event.target == attachment_id
        assert event.details["reason"] == "Testbild"
        assert event.details["state"] == "unbound"

    def test_second_delete_is_not_found(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        setup.delete(attachment_id, "unbound")
        _refused(setup, "not_found", attachment_id, "unbound")


class TestRefusals:
    @pytest.mark.parametrize("reason", ["", "  \r\n\t "])
    def test_reason_is_required(self, setup: _Setup, reason: str) -> None:
        attachment_id = setup.upload()
        before = setup.snapshot()
        _refused(setup, "reason_missing", attachment_id, "unbound", reason=reason)
        assert setup.snapshot() == before

    def test_reason_length(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        too_long = "x" * (MAX_REASON_CHARS + 1)
        _refused(setup, "reason_too_long", attachment_id, "unbound", reason=too_long)
        # Browsers count a line break once but send CRLF.
        setup.delete(attachment_id, "unbound", reason="x\r\n" * 499 + "xx")

    def test_state_must_match_the_confirmation(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        _refused(setup, "state_changed", attachment_id, "bound")
        setup.bind(attachment_id)
        before = setup.snapshot()
        _refused(setup, "state_changed", attachment_id, "unbound")
        assert setup.snapshot() == before
        assert setup.path(attachment_id).exists()

    def test_missing_directory_refuses(self, setup: _Setup, tmp_path: Path) -> None:
        attachment_id = setup.upload()
        setup.bind(attachment_id)
        before = setup.snapshot()
        wrong = AttachmentStore(setup.db.db_path, tmp_path / "typo")
        setup.deleter = AttachmentDeleter(wrong, setup.audit, make_translator("en"))
        _refused(setup, "directory_missing", attachment_id)
        assert setup.snapshot() == before

    def test_missing_file_counts_as_removed_and_is_noted(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        setup.bind(attachment_id)
        setup.path(attachment_id).unlink()
        assert setup.delete(attachment_id).file == "missing"
        assert "fehlte bereits" in setup.db.read("bramble")[0].content
        assert setup.audit.read_recent()[0].details["file"] == "missing"


class TestSharedFile:
    def test_file_stays_until_the_last_reference_is_deleted(self, setup: _Setup) -> None:
        image = _image()
        first = setup.upload(image)
        second = setup.upload(image, project="elder-berry")
        setup.bind(first)
        setup.bind(second, project="elder-berry")
        path = setup.path(first)

        assert setup.delete(first).file == "kept"
        other = setup.store.get(second)
        assert other is not None and setup.store.read_png(other) == image.png

        assert setup.delete(second).file == "removed"
        assert not path.exists() and setup.files() == []


class TestRollback:
    @pytest.mark.parametrize("state", ["bound", "unbound"])
    def test_file_error_changes_nothing(self, setup: _Setup, monkeypatch, state) -> None:
        attachment_id = setup.upload()
        if state == "bound":
            setup.bind(attachment_id)
        before = setup.snapshot()

        def fail(*_args) -> None:
            raise PermissionError("denied")

        with monkeypatch.context() as patch:
            patch.setattr(deleter_module.os, "replace", fail)
            _refused(setup, "file_error", attachment_id, state)
        assert setup.snapshot() == before
        assert setup.files() == [setup.path(attachment_id)]
        assert setup.delete(attachment_id, state).file == "removed"

    @pytest.mark.parametrize("state", ["bound", "unbound"])
    def test_late_database_error_restores_the_file(
        self, setup: _Setup, monkeypatch, state
    ) -> None:
        attachment_id = setup.upload()
        if state == "bound":
            setup.bind(attachment_id)
        before = setup.snapshot()
        parked_seen: list[bool] = []

        def fail(*_args, **_kwargs):
            parked_seen.append(not setup.path(attachment_id).exists())
            raise sqlite3.OperationalError("disk full")

        monkeypatch.setattr(setup.audit, "append_on", fail)
        _refused(setup, "database_error", attachment_id, state)
        assert parked_seen == [True]
        assert setup.snapshot() == before
        assert setup.files() == [setup.path(attachment_id)]

    def test_failing_final_delete_is_reported_and_recovered(
        self, setup: _Setup, monkeypatch
    ) -> None:
        attachment_id = setup.upload()
        setup.bind(attachment_id)
        path = setup.path(attachment_id)

        def fail(*_args, **_kwargs) -> None:
            raise PermissionError("denied")

        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", fail)
            result = setup.delete(attachment_id)
        assert result.file == "leftover"
        assert not path.exists() and len(setup.files()) == 1
        assert setup.audit.read_recent()[0].action == "attachment.file_leftover"

        setup.deleter.recover_parked_files()
        assert setup.files() == []


class TestRecovery:
    def test_crash_before_commit_restores_the_file(self, setup: _Setup) -> None:
        attachment_id = setup.upload()
        path = setup.path(attachment_id)
        os.replace(path, path.with_name(f".{path.name}.0011aabb.deleted"))
        setup.deleter.recover_parked_files()
        assert setup.files() == [path]

    def test_other_files_are_untouched(self, setup: _Setup) -> None:
        path = setup.path(setup.upload())
        setup.deleter.recover_parked_files()
        assert setup.files() == [path]

    def test_missing_directory_is_no_error(self, setup: _Setup, tmp_path: Path) -> None:
        store = AttachmentStore(setup.db.db_path, tmp_path / "none")
        AttachmentDeleter(store, setup.audit, make_translator("en")).recover_parked_files()
        assert not (tmp_path / "none").exists()


def _race(*actions) -> list[object]:
    """Run the actions at the same time; return results or exceptions."""

    barrier = threading.Barrier(len(actions))
    results: list[object] = [None] * len(actions)

    def run(index: int, action) -> None:
        barrier.wait()
        try:
            results[index] = action()
        except Exception as exc:
            results[index] = exc

    threads = [threading.Thread(target=run, args=item) for item in enumerate(actions)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive()
    return results


class TestConcurrency:
    def test_delete_against_bind(self, setup: _Setup) -> None:
        for _ in range(ROUNDS):
            attachment_id = setup.upload()
            path = setup.path(attachment_id)
            deleted, bound = _race(
                lambda a=attachment_id: setup.delete(a, "unbound"),
                lambda a=attachment_id: setup.bind(a),
            )
            if isinstance(bound, int):
                assert isinstance(deleted, AttachmentDeletionRefused)
                assert deleted.code == "state_changed"
                assert path.exists()
            else:
                assert isinstance(bound, ValueError)
                assert setup.store.get(attachment_id) is None and not path.exists()

    def test_delete_against_upload_of_the_same_image(self, setup: _Setup) -> None:
        for index in range(ROUNDS):
            image = _image()
            attachment_id = setup.upload(image)
            new_id = f"att_{index:08x}ffffffff"
            deleted, saved = _race(
                lambda a=attachment_id: setup.delete(a, "unbound"),
                lambda n=new_id, i=image: setup.save(n, i),
            )
            assert not isinstance(deleted, Exception) and saved is None
            assert setup.path(new_id).read_bytes() == image.png

    def test_delete_against_cleanup(self, setup: _Setup) -> None:
        later = datetime.now(UTC) + timedelta(days=2)
        cleaner = AttachmentStore(
            setup.db.db_path, setup.store.attachments_dir, clock=lambda: later
        )
        for _ in range(ROUNDS):
            attachment_id = setup.upload()
            deleted, cleaned = _race(
                lambda a=attachment_id: setup.delete(a, "unbound"), cleaner.cleanup_unbound
            )
            if cleaned == 1:
                assert isinstance(deleted, AttachmentDeletionRefused)
                assert deleted.code == "not_found"
            else:
                assert cleaned == 0 and not isinstance(deleted, Exception)
            assert setup.store.get(attachment_id) is None and setup.files() == []

    def test_two_deletes_write_one_entry(self, setup: _Setup) -> None:
        for _ in range(ROUNDS):
            attachment_id = setup.upload()
            setup.bind(attachment_id)
            before = len(setup.db.read("bramble"))
            results = _race(*[lambda a=attachment_id: setup.delete(a)] * 2)
            refused = [r for r in results if isinstance(r, AttachmentDeletionRefused)]
            assert [r.code for r in refused] == ["already_deleted"]
            assert len(setup.db.read("bramble")) == before + 1
