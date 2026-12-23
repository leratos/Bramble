"""Guards for :mod:`bramble`'s top-level import surface.

These tests protect a subtle but important invariant: importing the
``bramble`` package must not eagerly pull in ``fastmcp``. The
``scripts/init_db.py`` bootstrap is explicitly designed to run on a
fresh checkout with only ``sqlite3`` available, and adds ``src/`` to
``sys.path`` before importing :class:`bramble.journal_db.JournalDB`.
That import path executes ``bramble/__init__.py`` first; any
unconditional import of :mod:`bramble.journal_mcp_server` (or
anything that drags in ``fastmcp``) would break the bootstrap.

Each check runs in a **child Python process** because the live pytest
session has already imported ``fastmcp`` via other tests, so
``sys.modules`` inside this test process is contaminated and useless
for the assertion.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap


def _run(code: str) -> subprocess.CompletedProcess[str]:
    """Run ``code`` in a fresh Python interpreter and return the result."""

    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        check=False,
    )


class TestPackageImportSurface:
    def test_import_bramble_does_not_load_fastmcp(self) -> None:
        result = _run(
            """
            import sys
            import bramble  # noqa: F401
            assert "fastmcp" not in sys.modules, (
                "fastmcp was imported eagerly via bramble/__init__.py; "
                "init_db.py bootstrap is broken. "
                f"Loaded fastmcp-ish modules: "
                f"{[m for m in sys.modules if 'fastmcp' in m]}"
            )
            """
        )
        assert result.returncode == 0, result.stderr

    def test_import_journal_db_does_not_load_fastmcp(self) -> None:
        # This is the exact path scripts/init_db.py exercises.
        result = _run(
            """
            import sys
            from bramble.journal_db import JournalDB  # noqa: F401
            assert "fastmcp" not in sys.modules, (
                "fastmcp leaked into the JournalDB import path"
            )
            """
        )
        assert result.returncode == 0, result.stderr

    def test_journalmcpserver_is_still_accessible_via_package(self) -> None:
        # Lazy export must remain reachable via the documented API.
        result = _run(
            """
            from bramble import JournalMCPServer
            assert JournalMCPServer.__name__ == "JournalMCPServer"
            print("ok")
            """
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_journalmcpserver_access_triggers_fastmcp_load(self) -> None:
        # Sanity: lazy means lazy, not "never". Once accessed, fastmcp
        # must be in sys.modules.
        result = _run(
            """
            import sys
            import bramble
            assert "fastmcp" not in sys.modules
            _ = bramble.JournalMCPServer
            assert "fastmcp" in sys.modules
            print("ok")
            """
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_unknown_attribute_still_raises_attribute_error(self) -> None:
        # __getattr__ must not silently swallow typos.
        result = _run(
            """
            import bramble
            try:
                bramble.JornalMCPServer  # typo on purpose
            except AttributeError:
                print("ok")
            else:
                raise AssertionError("typo did not raise AttributeError")
            """
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_journal_mcp_server_does_not_load_pillow(self) -> None:
        # Pillow and the attachment modules are only imported when the
        # attachments feature flag is on. Building a server with the flag off
        # (the default) must not load them either. Two stdlib-only modules are
        # exempt: JournalEntry carries Attachment values and JournalDB needs
        # the per-entry limit (Phase 7.2).
        result = _run(
            """
            import sys, tempfile, pathlib
            from bramble.journal_db import JournalDB
            from bramble.journal_mcp_server import JournalMCPServer
            db = JournalDB(pathlib.Path(tempfile.mkdtemp()) / "x.db")
            db.initialize()
            JournalMCPServer(db)
            allowed = {"bramble.attachment", "bramble.attachment_limits"}
            leaked = [
                m for m in sys.modules
                if m == "PIL" or m.startswith("PIL.")
                or (m.startswith("bramble.attachment") and m not in allowed)
                or m.startswith("bramble.image_")
                or m == "bramble.normalized_image"
            ]
            assert not leaked, leaked
            print("ok")
            """
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_journal_db_and_init_path_do_not_load_pillow(self) -> None:
        # Phase 7.1: the attachment table lives in journal_db's schema, but
        # scripts/init_db.py (JournalDB only) must stay free of Pillow.
        result = _run(
            """
            import sys, tempfile, pathlib
            from bramble.journal_db import JournalDB
            db = JournalDB(pathlib.Path(tempfile.mkdtemp()) / "x.db")
            db.initialize()
            leaked = [m for m in sys.modules if m == "PIL" or m.startswith("PIL.")]
            assert not leaked, leaked
            print("ok")
            """
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_admin_ui_does_not_load_pillow(self) -> None:
        # Phase 7.3: the admin process passes stored PNGs through. Exercise
        # the image, overview and delete paths, not just the import.
        result = _run(
            """
            import sys, tempfile, pathlib, sqlite3
            import bramble.admin_main
            from starlette.testclient import TestClient
            from bramble.admin_app import create_admin_app
            from bramble.admin_auth import SessionStore
            from bramble.admin_config import AdminConfig
            from bramble.attachment_store import AttachmentStore
            from bramble.journal_db import JournalDB
            from bramble.normalized_image import NormalizedImage
            tmp = pathlib.Path(tempfile.mkdtemp())
            db = JournalDB(tmp / "x.db")
            db.initialize()
            store = AttachmentStore(db.db_path, tmp / "att")
            store.initialize()
            store.save(
                attachment_id="att_0000000000000001", project="bramble",
                description="d", role="actual",
                image=NormalizedImage(b"png", "ab" * 32, 1, 1, "L", "image/png", False),
            )
            class Auth:
                username = "admin"
                def verify(self, username, password):
                    return True
            client = TestClient(create_admin_app(
                db, Auth(),
                config=AdminConfig(
                    db_path=db.db_path, attachments_dir=tmp / "att",
                    tokens_file=tmp / "t.json", allowed_hosts=("testserver",),
                ),
                sessions=SessionStore(
                    idle_seconds=60, absolute_seconds=60,
                    csrf_token_factory=lambda: "c",
                ),
            ))
            client.post("/login", data={"username": "admin", "password": "x"})
            url = "/attachments/att_0000000000000001"
            assert client.get(url).content == b"png"
            assert client.get("/projects/bramble/attachments").status_code == 200
            assert client.get(url + "/delete").status_code == 200
            data = {"csrf_token": "c", "state": "unbound", "reason": "r"}
            assert client.post(url + "/delete", data=data).status_code == 200
            assert store.get("att_0000000000000001") is None
            leaked = [
                m for m in sys.modules
                if m.split(".")[0] in ("PIL", "fastmcp")
            ]
            assert not leaked, leaked
            print("ok")
            """
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_attachments_on_loads_pillow_only_then(self) -> None:
        # Sanity check of the probe above: with the flag on, the lazy imports
        # do happen (otherwise the leak test would prove nothing).
        result = _run(
            """
            import sys, tempfile, pathlib
            from bramble.journal_db import JournalDB
            from bramble.journal_mcp_server import JournalMCPServer
            tmp = pathlib.Path(tempfile.mkdtemp())
            db = JournalDB(tmp / "x.db")
            db.initialize()
            JournalMCPServer(
                db,
                enable_attachments=True,
                attachments_dir=tmp / "att",
                attachments_public_base_url="https://journal.example.com",
            )
            assert "PIL" in sys.modules
            assert "bramble.image_normalizer" in sys.modules
            print("ok")
            """
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_journalmcpserver_listed_in_dir(self) -> None:
        # IDE discovery: dir(bramble) must include the lazy export.
        result = _run(
            """
            import bramble
            assert "JournalMCPServer" in dir(bramble), dir(bramble)
            print("ok")
            """
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout
