"""Tests for :class:`bramble.attachment_store.AttachmentStore`."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bramble.attachment_limits import AttachmentLimits
from bramble.attachment_store import AttachmentStore
from bramble.image_normalizer import ImageNormalizer
from bramble.image_rejected import ImageRejected
from bramble.journal_db import JournalDB
from bramble.journal_entry import JournalEntry, JournalStatus
from bramble.normalized_image import NormalizedImage
from tests.image_samples import encode, random_image


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _image(seed_size: int = 8, mode: str = "RGB") -> NormalizedImage:
    return ImageNormalizer().normalize(encode(random_image(mode, (seed_size, seed_size))))


@pytest.fixture()
def clock() -> _Clock:
    return _Clock()


@pytest.fixture()
def store(db: JournalDB, tmp_path: Path, clock: _Clock) -> AttachmentStore:
    instance = AttachmentStore(db.db_path, tmp_path / "attachments", clock=clock)
    instance.initialize()
    return instance


def _save(store: AttachmentStore, attachment_id: str, image: NormalizedImage, project="bramble"):
    return store.save(
        attachment_id=attachment_id,
        project=project,
        description="synthetic test image",
        role="actual",
        image=image,
    )


class TestSaveAndGet:
    def test_save_writes_file_and_unbound_row(self, store: AttachmentStore) -> None:
        image = _image()
        saved = _save(store, "att_0000000000000001", image)
        assert saved.entry_id is None and not saved.is_bound and not saved.is_deleted
        path = store.file_path(image.sha256)
        assert path == store.attachments_dir / image.sha256[:2] / f"{image.sha256}.png"
        assert path.read_bytes() == image.png
        loaded = store.get("att_0000000000000001")
        assert loaded == saved
        assert store.read_png(loaded) == image.png

    def test_no_temp_files_left_behind(self, store: AttachmentStore) -> None:
        image = _image()
        _save(store, "att_0000000000000001", image)
        leftovers = [p for p in store.attachments_dir.rglob("*") if p.name.endswith(".tmp")]
        assert leftovers == []

    def test_get_unknown_returns_none(self, store: AttachmentStore) -> None:
        assert store.get("att_ffffffffffffffff") is None

    def test_duplicate_id_is_rejected_and_keeps_first(self, store: AttachmentStore) -> None:
        first = _image(8)
        _save(store, "att_0000000000000001", first)
        second = _image(9)
        with pytest.raises(ValueError, match="already exists"):
            _save(store, "att_0000000000000001", second)
        # The second file must not linger as an orphan.
        assert not store.file_path(second.sha256).exists()
        assert store.get("att_0000000000000001").sha256 == first.sha256

    def test_invalid_role(self, store: AttachmentStore) -> None:
        with pytest.raises(ValueError, match="role"):
            store.save(
                attachment_id="att_0000000000000001",
                project="bramble",
                description="x",
                role="selfie",
                image=_image(),
            )

    def test_same_hash_shares_one_file(self, store: AttachmentStore) -> None:
        image = _image()
        _save(store, "att_0000000000000001", image, project="bramble")
        _save(store, "att_0000000000000002", image, project="elder-berry")
        files = [p for p in store.attachments_dir.rglob("*.png")]
        assert len(files) == 1
        assert store.get("att_0000000000000002").project == "elder-berry"

    def test_missing_file_raises_file_not_found(self, store: AttachmentStore) -> None:
        image = _image()
        saved = _save(store, "att_0000000000000001", image)
        store.file_path(image.sha256).unlink()
        with pytest.raises(FileNotFoundError):
            store.read_png(saved)

    def test_failed_save_removes_its_file_while_holding_the_lock(
        self, store: AttachmentStore, db: JournalDB, monkeypatch
    ) -> None:
        # If the INSERT fails after the file was written, the file must be
        # removed before ROLLBACK releases the write lock; otherwise a
        # concurrent save of the same image could reference the file and
        # commit before it is unlinked.
        with sqlite3.connect(db.db_path) as conn:
            conn.execute(
                "CREATE TRIGGER fail_insert BEFORE INSERT ON journal_attachments "
                "WHEN NEW.id = 'att_0000000000000001' "
                "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
            )
        image = _image()
        locked_at_unlink: list[bool] = []
        original_unlink = Path.unlink

        def probing_unlink(self, *args, **kwargs):
            probe = sqlite3.connect(db.db_path, timeout=0, isolation_level=None)
            try:
                probe.execute("BEGIN IMMEDIATE")
                probe.execute("ROLLBACK")
                locked_at_unlink.append(False)
            except sqlite3.OperationalError:
                locked_at_unlink.append(True)
            finally:
                probe.close()
            return original_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", probing_unlink)
        with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
            _save(store, "att_0000000000000001", image)
        monkeypatch.undo()

        assert locked_at_unlink == [True]
        assert not store.file_path(image.sha256).exists()
        # The store is usable again afterwards (no transaction left open).
        _save(store, "att_0000000000000002", image)
        assert store.file_path(image.sha256).read_bytes() == image.png

    def test_parallel_saves_of_same_id_one_wins(
        self, db: JournalDB, tmp_path: Path
    ) -> None:
        # Two connections (as if MCP server and a second worker) race on the
        # same id: exactly one row results, the loser gets an error.
        store_a = AttachmentStore(db.db_path, tmp_path / "att")
        store_b = AttachmentStore(db.db_path, tmp_path / "att")
        store_a.initialize()
        images = [_image(8), _image(9)]
        outcomes: list[str] = []
        barrier = threading.Barrier(2)

        def run(store: AttachmentStore, image: NormalizedImage) -> None:
            barrier.wait()
            try:
                _save(store, "att_0000000000000001", image)
                outcomes.append("ok")
            except ValueError:
                outcomes.append("dup")

        threads = [
            threading.Thread(target=run, args=(store_a, images[0])),
            threading.Thread(target=run, args=(store_b, images[1])),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(outcomes) == ["dup", "ok"]
        assert len(list((tmp_path / "att").rglob("*.png"))) == 1


class TestQuota:
    def test_quota_counts_unbound_uploads(self, db: JournalDB, tmp_path: Path) -> None:
        image = _image()
        limits = AttachmentLimits(project_quota_bytes=image.stored_bytes * 2)
        store = AttachmentStore(db.db_path, tmp_path / "att", limits)
        _save(store, "att_0000000000000001", image)
        _save(store, "att_0000000000000002", image)
        assert store.quota_used("bramble") == image.stored_bytes * 2
        assert store.quota_left("bramble") == 0
        with pytest.raises(ImageRejected, match="no storage left"):
            _save(store, "att_0000000000000003", image)
        assert store.get("att_0000000000000003") is None

    def test_quota_is_per_project(self, db: JournalDB, tmp_path: Path) -> None:
        image = _image()
        limits = AttachmentLimits(project_quota_bytes=image.stored_bytes)
        store = AttachmentStore(db.db_path, tmp_path / "att", limits)
        _save(store, "att_0000000000000001", image, project="bramble")
        _save(store, "att_0000000000000002", image, project="elder-berry")
        assert store.quota_left("bramble") == 0
        assert store.quota_left("other") == image.stored_bytes

    def test_deleted_rows_do_not_count(self, store: AttachmentStore, db: JournalDB) -> None:
        image = _image()
        _save(store, "att_0000000000000001", image)
        with sqlite3.connect(db.db_path) as conn:
            conn.execute(
                "UPDATE journal_attachments SET deleted_at = ? WHERE id = ?",
                ("2026-12-22T00:00:00+00:00", "att_0000000000000001"),
            )
        assert store.quota_used("bramble") == 0


class TestCleanupUnbound:
    def test_removes_old_unbound_rows_and_file(
        self, store: AttachmentStore, clock: _Clock
    ) -> None:
        image = _image()
        _save(store, "att_0000000000000001", image)
        clock.now += timedelta(hours=23, minutes=59)
        assert store.cleanup_unbound() == 0
        clock.now += timedelta(minutes=2)
        assert store.cleanup_unbound() == 1
        assert store.get("att_0000000000000001") is None
        assert not store.file_path(image.sha256).exists()

    def test_keeps_young_uploads(self, store: AttachmentStore, clock: _Clock) -> None:
        old, young = _image(8), _image(9)
        _save(store, "att_0000000000000001", old)
        clock.now += timedelta(hours=12)
        _save(store, "att_0000000000000002", young)
        clock.now += timedelta(hours=13)
        assert store.cleanup_unbound() == 1
        assert store.get("att_0000000000000002") is not None
        assert store.file_path(young.sha256).exists()

    def test_bound_attachments_stay(
        self, store: AttachmentStore, db: JournalDB, clock: _Clock
    ) -> None:
        image = _image()
        _save(store, "att_0000000000000001", image)
        entry = db.append(
            JournalEntry(project="bramble", status=JournalStatus.NOTIZ, content="x")
        )
        with sqlite3.connect(db.db_path) as conn:
            conn.execute(
                "UPDATE journal_attachments SET entry_id = ?, bound_at = ? WHERE id = ?",
                (entry.id, "2026-12-22T12:00:00+00:00", "att_0000000000000001"),
            )
        clock.now += timedelta(days=3)
        assert store.cleanup_unbound() == 0
        assert store.get("att_0000000000000001").is_bound
        assert store.file_path(image.sha256).exists()

    def test_shared_file_survives_while_still_referenced(
        self, store: AttachmentStore, clock: _Clock
    ) -> None:
        image = _image()
        _save(store, "att_0000000000000001", image)
        clock.now += timedelta(hours=20)
        _save(store, "att_0000000000000002", image, project="elder-berry")
        clock.now += timedelta(hours=5)
        assert store.cleanup_unbound() == 1
        assert store.file_path(image.sha256).exists()
        assert store.read_png(store.get("att_0000000000000002")) == image.png

    def test_already_missing_file_counts_as_removed(
        self, store: AttachmentStore, clock: _Clock
    ) -> None:
        image = _image()
        _save(store, "att_0000000000000001", image)
        store.file_path(image.sha256).unlink()
        clock.now += timedelta(days=2)
        assert store.cleanup_unbound() == 1

    def test_failed_file_removal_rolls_back(
        self, store: AttachmentStore, clock: _Clock, monkeypatch
    ) -> None:
        image = _image()
        _save(store, "att_0000000000000001", image)
        clock.now += timedelta(days=2)

        def refuse(self, missing_ok=False):
            raise PermissionError("read-only")

        monkeypatch.setattr(Path, "unlink", refuse)
        assert store.cleanup_unbound() == 0
        monkeypatch.undo()
        assert store.get("att_0000000000000001") is not None
        assert store.cleanup_unbound() == 1


class TestSchema:
    def test_old_db_without_table_initializes(self, tmp_path: Path) -> None:
        # A pre-Phase-7 database: entries exist, journal_attachments does not.
        path = tmp_path / "old.db"
        db = JournalDB(path)
        db.initialize()
        entry = db.append(
            JournalEntry(project="bramble", status=JournalStatus.NOTIZ, content="old")
        )
        with sqlite3.connect(path) as conn:
            conn.execute("DROP TABLE journal_attachments")
        with sqlite3.connect(path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert "journal_attachments" not in tables

        JournalDB(path).initialize()

        with sqlite3.connect(path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert {"journal_attachments", "idx_attachments_entry", "idx_attachments_sha"} <= tables
        entries = JournalDB(path).read("bramble", 10)
        assert [e.id for e in entries] == [entry.id]
        assert entries[0].content == "old"

    def test_role_check_constraint(self, db: JournalDB) -> None:
        with sqlite3.connect(db.db_path) as conn, pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO journal_attachments (id, project, sha256, stored_bytes, "
                "width, height, mode, upload_mime, description, role, created_at) "
                "VALUES ('att_x', 'p', 's', 1, 1, 1, 'L', 'image/png', 'd', 'bogus', 't')"
            )
