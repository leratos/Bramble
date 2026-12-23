"""Binding attachments to entries in :meth:`JournalDB.append` (Phase 7.2)."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from bramble import journal_db
from bramble.attachment_store import AttachmentStore
from bramble.image_normalizer import ImageNormalizer
from bramble.journal_db import JournalDB
from bramble.journal_entry import JournalEntry, JournalStatus
from tests.image_samples import encode, random_image


def _att(number: int) -> str:
    return f"att_{number:016x}"


def _entry(project: str = "bramble", content: str = "x") -> JournalEntry:
    return JournalEntry(project=project, status=JournalStatus.NOTIZ, content=content)


@pytest.fixture()
def store(db: JournalDB, tmp_path: Path) -> AttachmentStore:
    instance = AttachmentStore(db.db_path, tmp_path / "attachments")
    instance.initialize()
    return instance


def _save(store: AttachmentStore, number: int, project: str = "bramble") -> str:
    store.save(
        attachment_id=_att(number),
        project=project,
        description=f"image {number}",
        role="actual",
        image=ImageNormalizer().normalize(encode(random_image("RGB", (8, 6)))),
    )
    return _att(number)


def _count(db: JournalDB, table: str = "journal_entries") -> int:
    with sqlite3.connect(db.db_path) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


class TestBinding:
    def test_binds_and_returns_attachments(self, db: JournalDB, store: AttachmentStore) -> None:
        entry = db.append(_entry(), attachment_ids=[_save(store, 1), _save(store, 2)])
        assert [a.id for a in entry.attachments] == [_att(1), _att(2)]
        stored = store.get(_att(1))
        assert stored == entry.attachments[0]
        assert stored.entry_id == entry.id
        assert datetime.fromisoformat(stored.bound_at).tzinfo is not None
        assert db.read("bramble") == [entry]

    def test_output_is_in_upload_order(self, db: JournalDB, store: AttachmentStore) -> None:
        later, earlier = 1, 2
        _save(store, earlier)
        _save(store, later)
        entry = db.append(_entry(), attachment_ids=[_att(later), _att(earlier)])
        assert [a.id for a in entry.attachments] == [_att(earlier), _att(later)]

    def test_five_are_allowed(self, db: JournalDB, store: AttachmentStore) -> None:
        ids = [_save(store, n) for n in range(1, 6)]
        assert len(db.append(_entry(), attachment_ids=ids).attachments) == 5

    @pytest.mark.parametrize("empty", [(), [], None])
    def test_without_attachments(self, db: JournalDB, empty: object) -> None:
        assert db.append(_entry(), attachment_ids=empty).attachments == ()

    def test_old_unbound_upload_can_still_be_bound(self, db: JournalDB, tmp_path: Path) -> None:
        old = AttachmentStore(
            db.db_path,
            tmp_path / "attachments",
            clock=lambda: datetime.now(UTC) - timedelta(days=3),
        )
        old.initialize()
        assert db.append(_entry(), attachment_ids=[_save(old, 1)]).attachments

    def test_deleted_attachment_stays_visible_on_its_entry(
        self, db: JournalDB, store: AttachmentStore
    ) -> None:
        db.append(_entry(), attachment_ids=[_save(store, 1)])
        with sqlite3.connect(db.db_path) as conn:
            conn.execute("UPDATE journal_attachments SET deleted_at = '2026-12-23'")
        assert db.read("bramble")[0].attachments[0].is_deleted


class TestRejection:
    """Every refusal: no entry, no project row, every attachment unchanged."""

    def _assert_refused(
        self, db: JournalDB, store: AttachmentStore, ids: object, match: str, error=ValueError
    ) -> None:
        entries, projects = _count(db), _count(db, "projects")
        known = [i for i in (ids if isinstance(ids, list) else []) if isinstance(i, str)]
        before = {i: store.get(i) for i in known}
        with pytest.raises(error, match=match):
            db.append(_entry(), attachment_ids=ids)
        assert (_count(db), _count(db, "projects")) == (entries, projects)
        assert {i: store.get(i) for i in known} == before

    def test_unknown(self, db: JournalDB, store: AttachmentStore) -> None:
        # The valid first id must be released again by the rollback.
        self._assert_refused(
            db, store, [_save(store, 1), _att(9)], f"{_att(9)} does not exist"
        )
        assert not store.get(_att(1)).is_bound

    def test_other_project(self, db: JournalDB, store: AttachmentStore) -> None:
        foreign = _save(store, 1, project="elder-berry")
        self._assert_refused(db, store, [foreign], f"{foreign} belongs to project 'elder-berry'")

    def test_already_bound(self, db: JournalDB, store: AttachmentStore) -> None:
        first = db.append(_entry(), attachment_ids=[_save(store, 1)])
        self._assert_refused(db, store, [_att(1)], f"already bound to entry #{first.id}")

    def test_deleted(self, db: JournalDB, store: AttachmentStore) -> None:
        _save(store, 1)
        with sqlite3.connect(db.db_path) as conn:
            conn.execute("UPDATE journal_attachments SET deleted_at = '2026-12-23'")
        self._assert_refused(db, store, [_att(1)], f"{_att(1)} was deleted")

    def test_duplicate(self, db: JournalDB, store: AttachmentStore) -> None:
        self._assert_refused(
            db, store, [_save(store, 1), _att(1)], f"{_att(1)} is listed more than once"
        )

    def test_more_than_five(self, db: JournalDB, store: AttachmentStore) -> None:
        ids = [_save(store, n) for n in range(1, 7)]
        self._assert_refused(db, store, ids, "at most 5 attachments, got 6")

    def test_malformed_id(self, db: JournalDB, store: AttachmentStore) -> None:
        self._assert_refused(db, store, ["att_XYZ"], "'att_XYZ' is not a valid id")

    @pytest.mark.parametrize("ids", ["att_0000000000000001", [1], 5])
    def test_wrong_type(self, db: JournalDB, store: AttachmentStore, ids: object) -> None:
        self._assert_refused(db, store, ids, "attachment", error=TypeError)

    def test_entry_field_cannot_be_used_for_binding(
        self, db: JournalDB, store: AttachmentStore
    ) -> None:
        _save(store, 1)
        entry = JournalEntry(
            project="bramble",
            status=JournalStatus.NOTIZ,
            content="x",
            attachments=(store.get(_att(1)),),
        )
        with pytest.raises(ValueError, match="attachment_ids"):
            db.append(entry)
        assert _count(db) == 0


def _run_together(*calls: Callable[[], object]) -> list[object]:
    """Start all calls at the same moment; return results or exceptions."""

    barrier = threading.Barrier(len(calls))
    results: list[object] = [None] * len(calls)

    def run(index: int, call: Callable[[], object]) -> None:
        barrier.wait()
        try:
            results[index] = call()
        except Exception as exc:  # noqa: BLE001 - handed to the assertions
            results[index] = exc

    threads = [threading.Thread(target=run, args=item) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


class TestConcurrency:
    def test_parallel_appends_one_wins(self, db: JournalDB, store: AttachmentStore) -> None:
        for number in range(1, 11):
            _save(store, number)
            results = _run_together(
                *[lambda n=number: db.append(_entry(), attachment_ids=[_att(n)])] * 2
            )
            winners = [r for r in results if isinstance(r, JournalEntry)]
            losers = [r for r in results if isinstance(r, ValueError)]
            assert (len(winners), len(losers)) == (1, 1), results
            assert "already bound" in str(losers[0])
            assert store.get(_att(number)).entry_id == winners[0].id
            assert _count(db) == number

    def test_binding_against_cleanup(self, db: JournalDB, store: AttachmentStore) -> None:
        # Either the entry has its image including the file, or neither exists.
        past = AttachmentStore(
            db.db_path,
            store.attachments_dir,
            clock=lambda: datetime.now(UTC) - timedelta(days=2),
        )
        for number in range(1, 11):
            _save(past, number)
            path = store.file_path(store.get(_att(number)).sha256)
            before = _count(db)
            appended, removed = _run_together(
                lambda n=number: db.append(_entry(), attachment_ids=[_att(n)]),
                store.cleanup_unbound,
            )
            if isinstance(appended, JournalEntry):
                assert removed == 0
                assert store.get(_att(number)).entry_id == appended.id
                assert path.exists()
            else:
                assert isinstance(appended, ValueError), appended
                assert "does not exist" in str(appended)
                assert removed == 1
                assert _count(db) == before
                assert not path.exists()

    def test_cleanup_first_then_binding(self, db: JournalDB, tmp_path: Path) -> None:
        now = [datetime.now(UTC) - timedelta(days=2)]
        store = AttachmentStore(db.db_path, tmp_path / "attachments", clock=lambda: now[0])
        store.initialize()
        _save(store, 1)
        now[0] = datetime.now(UTC)
        assert store.cleanup_unbound() == 1
        with pytest.raises(ValueError, match="does not exist"):
            db.append(_entry(), attachment_ids=[_att(1)])
        assert _count(db) == 0


def test_attachments_are_loaded_in_one_query(
    db: JournalDB, store: AttachmentStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(1, 6):
        db.append(_entry(), attachment_ids=[_save(store, number)])
    statements: list[str] = []
    real_connect = sqlite3.connect

    def traced(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(journal_db.sqlite3, "connect", traced)
    entries = db.read("bramble")
    assert [len(e.attachments) for e in entries] == [1] * 5
    assert sum("FROM journal_attachments" in s for s in statements) == 1
