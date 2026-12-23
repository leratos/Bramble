"""Tests for :class:`bramble.admin_attachment_read_model.AdminAttachmentReadModel`."""

from __future__ import annotations

from pathlib import Path

import pytest

from bramble.admin_attachment_read_model import AdminAttachmentReadModel
from bramble.admin_audit import AdminAuditLog
from bramble.attachment_deleter import AttachmentDeleter
from bramble.attachment_store import AttachmentStore
from bramble.image_normalizer import ImageNormalizer
from bramble.journal_db import JournalDB
from bramble.journal_entry import JournalEntry, JournalStatus
from tests.image_samples import encode, random_image


@pytest.fixture()
def store(db: JournalDB, tmp_path: Path) -> AttachmentStore:
    store = AttachmentStore(db.db_path, tmp_path / "att")
    store.initialize()
    return store


def _save(store: AttachmentStore, number: int, project: str = "bramble", image=None) -> str:
    attachment_id = f"att_{number:016x}"
    store.save(
        attachment_id=attachment_id,
        project=project,
        description=f"image {number}",
        role="actual",
        image=image or ImageNormalizer().normalize(encode(random_image("L", (4, 4)))),
    )
    return attachment_id


def test_empty_project(store: AttachmentStore) -> None:
    page = AdminAttachmentReadModel(store).page("bramble")
    assert page.items == () and (page.page, page.pages) == (1, 1)
    assert set(page.counts.values()) == {0}
    assert (page.quota_used, page.quota_limit) == (0, 500_000_000)


def test_states_counts_and_quota(db: JournalDB, store: AttachmentStore) -> None:
    unbound, bound, deleted = (_save(store, n) for n in (1, 2, 3))
    _save(store, 4, project="elder-berry")
    db.append(
        JournalEntry(project="bramble", status=JournalStatus.NOTIZ, content="x"),
        attachment_ids=[bound, deleted],
    )
    audit = AdminAuditLog(db)
    audit.initialize()
    AttachmentDeleter(store, audit, lambda key: key).delete(
        deleted, expected_state="bound", reason="r", actor="admin"
    )

    model = AdminAttachmentReadModel(store)
    assert model.page("bramble").counts == {
        "all": 3,
        "bound": 1,
        "unbound": 1,
        "deleted": 1,
    }
    for state, expected in (("bound", bound), ("unbound", unbound), ("deleted", deleted)):
        assert [item.id for item in model.page("bramble", state=state).items] == [expected]
    page = model.page("bramble", state="1=1; DROP TABLE journal_attachments")
    assert page.state == "all"
    # Newest first; deleted images do not count against the quota.
    assert [item.id for item in page.items] == [deleted, bound, unbound]
    assert page.quota_used == sum(i.stored_bytes for i in page.items if not i.is_deleted)


def test_pagination_is_clamped(store: AttachmentStore) -> None:
    ids = [_save(store, n) for n in range(5)]
    model = AdminAttachmentReadModel(store, page_size=2)
    seen = [item.id for n in (1, 2, 3) for item in model.page("bramble", page=n).items]
    assert seen == ids[::-1]
    assert model.page("bramble").pages == 3
    assert model.page("bramble", page=999).page == 3
    assert model.page("bramble", page=0).page == 1


def test_sharing_file_lists_other_projects(store: AttachmentStore) -> None:
    image = ImageNormalizer().normalize(encode(random_image("L", (4, 4))))
    first = _save(store, 1, image=image)
    second = _save(store, 2, project="elder-berry", image=image)
    _save(store, 3)
    attachment = store.get(first)
    assert attachment is not None
    sharing = AdminAttachmentReadModel(store).sharing_file(attachment)
    assert [item.id for item in sharing] == [second]
