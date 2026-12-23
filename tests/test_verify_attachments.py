"""Tests for ``scripts/verify_attachments.py`` (backup and restore check)."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from bramble.attachment_store import AttachmentStore
from bramble.image_normalizer import ImageNormalizer
from bramble.journal_db import JournalDB
from bramble.journal_entry import JournalEntry, JournalStatus
from bramble.normalized_image import NormalizedImage
from tests.image_samples import encode, random_image

_ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = _ROOT / "scripts" / "verify_attachments.py"
_SNAPSHOT_SCRIPT = _ROOT / "deploy" / "bramble-backup-snapshot.sh"
ID_1 = "att_0000000000000001"
ID_2 = "att_0000000000000002"


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("verify_attachments", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def store(db: JournalDB, tmp_path: Path) -> AttachmentStore:
    instance = AttachmentStore(db.db_path, tmp_path / "attachments")
    instance.initialize()
    return instance


@pytest.fixture()
def check(tool, store: AttachmentStore, db: JournalDB, capsys):
    """Run the script; return exit code and output."""

    def run(*extra: str, db_path: Path = db.db_path, directory: Path | None = None):
        directory = directory or store.attachments_dir
        code = tool.main(["--db", str(db_path), "--attachments-dir", str(directory), *extra])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return run


def _save(
    store: AttachmentStore, attachment_id: str = ID_1, project: str = "bramble", image=None
) -> NormalizedImage:
    image = image or ImageNormalizer().normalize(encode(random_image("RGB", (8, 8))))
    store.save(
        attachment_id=attachment_id,
        project=project,
        description="synthetic test image",
        role="evidence",
        image=image,
    )
    return image


def _bind(db: JournalDB, attachment_id: str) -> int:
    entry = JournalEntry(project="bramble", status=JournalStatus.NOTIZ, content="x")
    return db.append(entry, attachment_ids=[attachment_id]).id


def _sql(db: JournalDB, statement: str, *params: object) -> None:
    with closing(sqlite3.connect(db.db_path)) as conn:
        conn.execute(statement, params)
        conn.commit()


def _state(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(path.relative_to(root)): (
            path.stat().st_mtime_ns,
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in root.rglob("*")
        if path.is_file()
    }


class TestOk:
    def test_bound_and_unbound_images(self, check, store, db) -> None:
        _save(store, ID_1)
        _save(store, ID_2)
        _bind(db, ID_1)
        code, output = check("--strict")
        assert code == 0
        assert "2 attachment(s), 2 file(s) checked: 0 error(s), 0 warning(s)" in output

    def test_empty_database(self, check) -> None:
        code, output = check("--strict")
        assert code == 0 and "0 attachment(s)" in output

    def test_same_file_in_two_attachments(self, check, store) -> None:
        image = _save(store, ID_1)
        _save(store, ID_2, "other", image)
        code, output = check("--strict")
        assert code == 0 and "2 attachment(s), 1 file(s)" in output

    def test_shared_file_of_a_deleted_attachment_is_fine(self, check, store, db) -> None:
        image = _save(store, ID_1)
        _save(store, ID_2, "other", image)
        _sql(db, "UPDATE journal_attachments SET deleted_at = 'x' WHERE id = ?", ID_1)
        assert check("--strict")[0] == 0


class TestErrors:
    def test_missing_file_names_every_attachment(self, check, store) -> None:
        image = _save(store, ID_1)
        _save(store, ID_2, "other", image)
        store.file_path(image.sha256).unlink()
        code, output = check()
        assert code == 1 and "file missing" in output
        assert ID_1 in output and ID_2 in output

    def test_changed_content_with_same_size(self, check, store) -> None:
        path = store.file_path(_save(store).sha256)
        data = bytearray(path.read_bytes())
        data[-20] ^= 0xFF
        path.write_bytes(data)
        code, output = check()
        assert code == 1 and "SHA-256 differs" in output and "size differs" not in output

    def test_wrong_size_in_row(self, check, store, db) -> None:
        _save(store)
        _sql(db, "UPDATE journal_attachments SET stored_bytes = stored_bytes + 1")
        code, output = check()
        assert code == 1 and f"{ID_1}: size differs" in output

    @pytest.mark.parametrize("truncated", [False, True])
    def test_not_a_decodable_png(self, check, store, db, truncated: bool) -> None:
        image = _save(store)
        store.file_path(image.sha256).unlink()
        data = image.png[: len(image.png) // 2] if truncated else b"no image"
        sha256 = hashlib.sha256(data).hexdigest()
        path = store.file_path(sha256)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        _sql(db, "UPDATE journal_attachments SET sha256 = ?, stored_bytes = ?", sha256, len(data))
        code, output = check()
        assert code == 1 and "not a decodable PNG" in output and "SHA-256" not in output

    @pytest.mark.parametrize("change", ["width = 9", "height = 9", "mode = 'RGBA'"])
    def test_dimensions_or_mode_differ(self, check, store, db, change: str) -> None:
        _save(store)
        _sql(db, f"UPDATE journal_attachments SET {change}")
        code, output = check()
        assert code == 1 and "image is 8x8 RGB, expected" in output

    @pytest.mark.parametrize("column", ["entry_id", "deletion_entry_id"])
    def test_missing_journal_entry(self, check, store, db, column: str) -> None:
        _save(store)
        _sql(db, f"UPDATE journal_attachments SET {column} = 999")
        code, output = check()
        assert code == 1 and f"{ID_1}: {column} #999 does not exist" in output

    def test_invalid_hash_is_not_used_as_a_path(self, check, store, db) -> None:
        _save(store)
        _sql(db, "UPDATE journal_attachments SET sha256 = '../../secret'")
        code, output = check()
        assert code == 1 and "invalid sha256" in output


class TestWarnings:
    def _assert_warning(self, check, text: str) -> None:
        code, output = check()
        assert code == 0 and text in output and "0 error(s), 1 warning(s)" in output
        assert check("--strict")[0] == 1

    def test_orphan(self, check, store, db) -> None:
        _save(store)
        _sql(db, "DELETE FROM journal_attachments")
        self._assert_warning(check, "file without a row")

    def test_file_of_deleted_attachment(self, check, store, db) -> None:
        _save(store)
        _sql(db, "UPDATE journal_attachments SET deleted_at = 'x'")
        self._assert_warning(check, f"{ID_1}: deleted, but the file still exists")

    @pytest.mark.parametrize("suffix", [".deleted", ".tmp"])
    def test_leftovers(self, check, store, suffix: str) -> None:
        path = store.file_path(_save(store).sha256)
        path.with_name(f".{path.name}.0a1b2c3d{suffix}").write_bytes(b"x")
        self._assert_warning(check, "leftover file")


class TestNotPossible:
    def test_missing_database_is_not_created(self, check, tmp_path: Path) -> None:
        missing = tmp_path / "missing.db"
        assert check(db_path=missing)[0] == 2
        assert not missing.exists()

    def test_missing_directory_is_not_created(self, check, tmp_path: Path) -> None:
        missing = tmp_path / "missing"
        assert check(directory=missing)[0] == 2
        assert not missing.exists()

    def test_database_without_the_table(self, check, db) -> None:
        _sql(db, "DROP TABLE journal_attachments")
        code, output = check()
        assert code == 2 and "journal_attachments" in output

    def test_not_a_database(self, check, tmp_path: Path) -> None:
        path = tmp_path / "text.db"
        path.write_text("not a database " * 100)
        assert check(db_path=path)[0] == 2

    def test_missing_arguments(self, tool) -> None:
        with pytest.raises(SystemExit) as info:
            tool.main([])
        assert info.value.code == 2


class TestReadOnly:
    def test_snapshot_gets_no_sidecars(self, check, store, db, tmp_path: Path) -> None:
        _save(store)
        restored = tmp_path / "restored"
        restored.mkdir()
        snapshot = restored / "bramble.db"
        with (
            closing(sqlite3.connect(db.db_path)) as source,
            closing(sqlite3.connect(snapshot)) as target,
        ):
            source.backup(target)
        # The case that matters: the copy still carries the WAL flag.
        assert snapshot.read_bytes()[18:20] == b"\x02\x02"
        before = _state(tmp_path)
        assert check(db_path=snapshot)[0] == 0
        assert _state(tmp_path) == before
        assert os.listdir(restored) == ["bramble.db"]

    def test_live_database_is_read_including_its_wal(self, check, store, db) -> None:
        with closing(sqlite3.connect(db.db_path)) as keeper:
            keeper.execute("PRAGMA wal_autocheckpoint = 0")
            keeper.execute("SELECT COUNT(*) FROM journal_attachments").fetchone()
            _save(store)
            wal = Path(f"{db.db_path}-wal")
            assert wal.stat().st_size > 0
            before = db.db_path.read_bytes(), wal.read_bytes()
            code, output = check()
            assert code == 0 and "1 attachment(s)" in output
            assert (db.db_path.read_bytes(), wal.read_bytes()) == before

    def test_symlink_to_a_live_database_includes_its_wal(
        self, check, store, db, tmp_path: Path
    ) -> None:
        link = tmp_path / "link.db"
        try:
            link.symlink_to(db.db_path)
        except OSError:
            pytest.skip("symlinks need extra rights on Windows")
        with closing(sqlite3.connect(db.db_path)) as keeper:
            keeper.execute("PRAGMA wal_autocheckpoint = 0")
            keeper.execute("SELECT COUNT(*) FROM journal_attachments").fetchone()
            _save(store)
            code, output = check(db_path=link)
        assert code == 0 and "1 attachment(s)" in output

    def test_wal_without_shm_is_refused(self, check, db) -> None:
        wal = Path(f"{db.db_path}-wal")
        wal.write_bytes(b"x" * 100)
        code, output = check()
        assert code == 2 and "snapshot" in output
        assert wal.read_bytes() == b"x" * 100


@pytest.mark.skipif(sys.platform == "win32", reason="the backup script needs a POSIX host")
def test_snapshot_from_the_backup_script(check, store, db, tmp_path: Path) -> None:
    _save(store)
    _bind(db, ID_1)
    staging = tmp_path / "staging"
    env = {
        **os.environ,
        "BRAMBLE_DB_PATH": str(db.db_path),
        "BRAMBLE_BACKUP_STAGING": str(staging),
    }
    env.pop("BRAMBLE_BACKUP_SNAPSHOT", None)
    # Executed directly: this also covers the executable bit in the repo.
    result = subprocess.run(
        [str(_SNAPSHOT_SCRIPT)], env=env, capture_output=True, text=True, check=True
    )
    snapshot = Path(result.stdout.strip())
    assert snapshot == staging / "bramble.db"
    code, output = check("--strict", db_path=snapshot)
    assert code == 0 and "1 attachment(s), 1 file(s)" in output
    assert os.listdir(staging) == ["bramble.db"]
