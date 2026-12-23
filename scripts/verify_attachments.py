"""Check a Bramble database against its image directory (Phase 7.4).

Usage
-----

    python scripts/verify_attachments.py \
        --db /path/to/bramble.db --attachments-dir /path/to/attachments

Made for restore tests, so both paths are required and may lie anywhere. The
script changes nothing: no row, no file, no SQLite sidecar next to the database.

Errors
    file missing or unreadable, SHA-256 or size differs, not a decodable PNG,
    dimensions or mode differ from the row, journal entry of ``entry_id`` or
    ``deletion_entry_id`` missing.

Warnings
    file without a row, file of a deleted attachment that nothing else uses,
    leftovers ending in ``.deleted`` or ``.tmp``.

Exit code: 0 = ok (warnings allowed), 1 = errors, or warnings with
``--strict``, 2 = the check could not run (bad path, not a Bramble database,
image table missing).

Run it against a backup or while nobody uploads or deletes images: the
database is read first, the files afterwards.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import re
import sqlite3
import sys
from collections import defaultdict
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_LEFTOVER_SUFFIXES = (".deleted", ".tmp")
_REQUIRED_TABLES = {"journal_entries", "journal_attachments"}


class AttachmentVerifier:
    """Compare ``journal_attachments`` with the files; collect the findings."""

    def __init__(self, db_path: Path, attachments_dir: Path) -> None:
        # Resolved: SQLite keeps the WAL next to the target of a symlink.
        self._db_path = db_path.resolve()
        self._dir = attachments_dir
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.rows_checked = 0
        self.files_checked = 0

    def run(self) -> None:
        """Run every check.

        :raises OSError: If a path is missing or the directory is unreadable.
        :raises ValueError: If the database cannot be checked.
        :raises sqlite3.Error: If the file is not a readable database.
        """

        if not self._db_path.is_file():
            raise FileNotFoundError(f"database not found: {self._db_path}")
        if not self._dir.is_dir():
            raise NotADirectoryError(f"image directory not found: {self._dir}")

        rows, entry_ids = self._read_database()
        self.rows_checked = len(rows)
        live: dict[str, list[sqlite3.Row]] = defaultdict(list)
        deleted: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for row in rows:
            self._check_entries(row, entry_ids)
            if not _SHA256_RE.fullmatch(str(row["sha256"])):
                self.errors.append(f"{row['id']}: invalid sha256 in the database")
            elif row["deleted_at"] is None:
                live[row["sha256"]].append(row)
            else:
                deleted[row["sha256"]].append(row)

        for sha256, sharing in live.items():
            self._check_file(sha256, sharing)
        self._check_directory(live, deleted)

    # ------------------------------------------------------------------
    # Database
    # ------------------------------------------------------------------
    def _read_database(self) -> tuple[list[sqlite3.Row], set[int]]:
        with closing(sqlite3.connect(self._read_only_uri(), uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")  # one consistent view for all queries
            tables = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            missing = sorted(_REQUIRED_TABLES - tables)
            if missing:
                raise ValueError(f"table missing in {self._db_path}: {', '.join(missing)}")
            rows = conn.execute(
                "SELECT * FROM journal_attachments ORDER BY created_at, id"
            ).fetchall()
            entry_ids = {row["id"] for row in conn.execute("SELECT id FROM journal_entries")}
        return rows, entry_ids

    def _read_only_uri(self) -> str:
        """Pick the SQLite open mode that leaves no trace.

        A snapshot keeps the WAL flag in its header. Opening it with plain
        ``mode=ro`` would create ``-wal`` and ``-shm`` next to it, so it is
        opened as immutable. That would ignore the WAL of a live database;
        there the sidecars exist already and ``mode=ro`` creates nothing.
        """

        wal = Path(f"{self._db_path}-wal")
        shm = Path(f"{self._db_path}-shm")
        uri = self._db_path.as_uri() + "?mode=ro"
        if wal.exists() and shm.exists():
            return uri
        if wal.exists() and wal.stat().st_size > 0:
            raise ValueError(
                f"{wal} holds data but {shm.name} is missing; "
                "check a snapshot from bramble-backup-snapshot.sh instead"
            )
        return uri + "&immutable=1"

    def _check_entries(self, row: sqlite3.Row, entry_ids: set[int]) -> None:
        for column in ("entry_id", "deletion_entry_id"):
            entry_id = row[column]
            if entry_id is not None and entry_id not in entry_ids:
                self.errors.append(f"{row['id']}: {column} #{entry_id} does not exist")

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------
    def _file_path(self, sha256: str) -> Path:
        # Same layout as AttachmentStore.file_path.
        return self._dir / sha256[:2] / f"{sha256}.png"

    def _check_file(self, sha256: str, rows: Sequence[sqlite3.Row]) -> None:
        path = self._file_path(sha256)
        ids = _ids(rows)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            self.errors.append(f"{ids}: file missing: {path}")
            return
        except OSError as exc:
            self.errors.append(f"{ids}: file not readable: {path} ({exc.strerror})")
            return
        self.files_checked += 1

        for row in rows:
            if row["stored_bytes"] != len(data):
                self.errors.append(
                    f"{row['id']}: size differs: {len(data)} B, expected {row['stored_bytes']} B"
                )
        if hashlib.sha256(data).hexdigest() != sha256:
            # Not the stored image any more, so decoding it proves nothing.
            self.errors.append(f"{ids}: SHA-256 differs: {path}")
            return
        self._check_png(path, data, rows)

    def _check_png(self, path: Path, data: bytes, rows: Sequence[sqlite3.Row]) -> None:
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
                image.load()
                actual = (image.width, image.height, image.mode)
        except (OSError, SyntaxError, ValueError, EOFError, Image.DecompressionBombError) as exc:
            self.errors.append(f"{_ids(rows)}: not a decodable PNG: {path} ({exc})")
            return
        for row in rows:
            expected = (row["width"], row["height"], row["mode"])
            if actual != expected:
                self.errors.append(
                    f"{row['id']}: image is {_describe(actual)}, expected {_describe(expected)}"
                )

    def _check_directory(
        self,
        live: dict[str, list[sqlite3.Row]],
        deleted: dict[str, list[sqlite3.Row]],
    ) -> None:
        live_paths = {self._file_path(sha256) for sha256 in live}
        deleted_paths = {self._file_path(sha256): rows for sha256, rows in deleted.items()}
        for folder, _subfolders, names in os.walk(self._dir, onerror=_raise):
            for name in sorted(names):
                path = Path(folder) / name
                if path in live_paths:
                    continue
                if name.endswith(_LEFTOVER_SUFFIXES):
                    self.warnings.append(f"leftover file: {path}")
                elif path in deleted_paths:
                    self.warnings.append(
                        f"{_ids(deleted_paths[path])}: deleted, but the file still exists: {path}"
                    )
                else:
                    self.warnings.append(f"file without a row: {path}")


def _raise(error: OSError) -> None:
    # os.walk skips unreadable folders silently by default.
    raise error


def _ids(rows: Sequence[sqlite3.Row]) -> str:
    return ", ".join(row["id"] for row in rows)


def _describe(image: tuple[int, int, str]) -> str:
    width, height, mode = image
    return f"{width}x{height} {mode}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check a Bramble database against its image directory (read-only)."
    )
    parser.add_argument("--db", type=Path, required=True, help="database or snapshot to check")
    parser.add_argument(
        "--attachments-dir", type=Path, required=True, help="directory with the stored PNG files"
    )
    parser.add_argument("--strict", action="store_true", help="exit with 1 on warnings as well")
    args = parser.parse_args(argv)

    verifier = AttachmentVerifier(args.db, args.attachments_dir)
    try:
        verifier.run()
    except (OSError, ValueError, sqlite3.Error, ImportError) as exc:
        print(f"check not possible: {exc}", file=sys.stderr)
        return 2

    for message in verifier.errors:
        print(f"ERROR   {message}")
    for message in verifier.warnings:
        print(f"WARNING {message}")
    print(
        f"{verifier.rows_checked} attachment(s), {verifier.files_checked} file(s) checked: "
        f"{len(verifier.errors)} error(s), {len(verifier.warnings)} warning(s)"
    )
    return 1 if verifier.errors or (args.strict and verifier.warnings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
