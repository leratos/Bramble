"""End-to-end smoke tests for the ``bramble-server`` entry point.

Asserts that ``python -m bramble`` resolves the config, opens and
initialises the DB, and dispatches to the right transport. The actual
``FastMCP.run`` call is patched out – the test does not start a real
stdio/HTTP server, which would block forever.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

from bramble import __main__ as cli
from bramble.access_log_redactor import AccessLogRedactor
from bramble.admin_auth import hash_admin_password
from bramble.journal_db import JournalDB
from bramble.journal_mcp_server import JournalMCPServer
from bramble.server_config import (
    ENV_ATTACHMENTS_DIR,
    ENV_ATTACHMENTS_PUBLIC_BASE_URL,
    ENV_DB_PATH,
    ENV_ENABLE_ATTACHMENTS,
    ENV_ENABLE_IMAGE_PROBE,
    ENV_HOST,
    ENV_LOG_LEVEL,
    ENV_PORT,
    ENV_RATE_LIMIT_PER_IP,
    ENV_RATE_LIMIT_PER_TOKEN,
    ENV_TOKENS_FILE,
    ENV_TRANSPORT,
)


def _clear_bramble_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove any BRAMBLE_* vars that might leak from the test runner."""

    for var in (
        ENV_DB_PATH,
        ENV_TRANSPORT,
        ENV_HOST,
        ENV_PORT,
        ENV_LOG_LEVEL,
        ENV_TOKENS_FILE,
        ENV_RATE_LIMIT_PER_TOKEN,
        ENV_RATE_LIMIT_PER_IP,
        ENV_ENABLE_IMAGE_PROBE,
        ENV_ENABLE_ATTACHMENTS,
        ENV_ATTACHMENTS_DIR,
        ENV_ATTACHMENTS_PUBLIC_BASE_URL,
    ):
        monkeypatch.delenv(var, raising=False)


def _write_tokens_file(tmp_path: Path) -> Path:
    """Write a minimal token file so the http path can build AuthValidator."""

    path = tmp_path / "tokens.json"
    path.write_text('{"bramble": "tok-bramble"}', encoding="utf-8")
    return path


class TestMainWiring:
    def test_initializes_db_and_starts_stdio(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        _clear_bramble_env(monkeypatch)
        db_path = tmp_path / "bramble.db"
        monkeypatch.setattr(
            sys,
            "argv",
            ["bramble-server", "--db", str(db_path)],
        )

        captured: dict = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            captured.update(kwargs)

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)

        cli.main()

        assert db_path.exists(), "main() must create and initialise the DB"
        assert captured == {"transport": "stdio"}

    @pytest.mark.parametrize("enabled", [False, True])
    def test_stdio_passes_image_probe_flag(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        enabled: bool,
    ) -> None:
        _clear_bramble_env(monkeypatch)
        if enabled:
            monkeypatch.setenv(ENV_ENABLE_IMAGE_PROBE, "true")
        monkeypatch.setattr(
            sys, "argv", ["bramble-server", "--db", str(tmp_path / "bramble.db")]
        )
        listed: dict[str, bool] = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            listed["probe"] = self._enable_image_probe

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)
        cli.main()
        assert listed == {"probe": enabled}

    def test_uses_http_when_configured_via_cli(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        _clear_bramble_env(monkeypatch)
        db_path = tmp_path / "bramble.db"
        tokens_file = _write_tokens_file(tmp_path)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "bramble-server",
                "--db",
                str(db_path),
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                "9100",
                "--tokens-file",
                str(tokens_file),
            ],
        )

        captured: dict = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            captured.update(kwargs)

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)

        cli.main()

        assert captured == {
            "transport": "http",
            "host": "127.0.0.1",
            "port": 9100,
        }
        [summary] = JournalDB(db_path).project_overview()
        assert summary.name == "bramble"
        assert summary.entry_count == 0
        assert summary.last_timestamp is None

    def test_http_wires_auth_and_rate_limiter(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        # The http transport must hand both Phase-3 hooks to the server.
        _clear_bramble_env(monkeypatch)
        db_path = tmp_path / "bramble.db"
        tokens_file = _write_tokens_file(tmp_path)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "bramble-server",
                "--db",
                str(db_path),
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                "9100",
                "--tokens-file",
                str(tokens_file),
            ],
        )

        built: dict = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            built["auth_validator"] = self._auth_validator
            built["rate_limiter"] = self._rate_limiter

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)

        cli.main()

        assert built["auth_validator"] is not None
        assert built["rate_limiter"] is not None

    def test_oauth_only_without_tokens_file_starts(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        # OAuth enabled on a DCR-only deployment (no tokens.json) must start:
        # the static verifier is skipped, not a startup crash.
        _clear_bramble_env(monkeypatch)
        owner_secret = tmp_path / "oauth-owner.json"
        owner_secret.write_text(
            json.dumps(
                {"username": "owner", "password_hash": hash_admin_password("pw")}
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("BRAMBLE_ENABLE_OAUTH", "true")
        monkeypatch.setenv("BRAMBLE_OAUTH_PUBLIC_BASE_URL", "https://journal.test")
        monkeypatch.setenv("BRAMBLE_OAUTH_OWNER_SECRET_FILE", str(owner_secret))
        monkeypatch.setenv("BRAMBLE_OAUTH_DB_PATH", str(tmp_path / "oauth.db"))
        absent_tokens = tmp_path / "absent-tokens.json"  # deliberately missing
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "bramble-server",
                "--db",
                str(tmp_path / "bramble.db"),
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                "9100",
                "--tokens-file",
                str(absent_tokens),
            ],
        )

        built: dict = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            built["auth_provider"] = self._auth_provider

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)

        cli.main()  # must not raise FileNotFoundError on the missing tokens file

        assert built["auth_provider"] is not None

    @pytest.mark.parametrize("oauth", [False, True])
    def test_http_paths_pass_image_probe_flag(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        oauth: bool,
    ) -> None:
        _clear_bramble_env(monkeypatch)
        tokens_file = _write_tokens_file(tmp_path)
        if oauth:
            owner_secret = tmp_path / "oauth-owner.json"
            owner_secret.write_text(
                json.dumps(
                    {"username": "owner", "password_hash": hash_admin_password("pw")}
                ),
                encoding="utf-8",
            )
            monkeypatch.setenv("BRAMBLE_ENABLE_OAUTH", "true")
            monkeypatch.setenv("BRAMBLE_OAUTH_PUBLIC_BASE_URL", "https://journal.test")
            monkeypatch.setenv("BRAMBLE_OAUTH_OWNER_SECRET_FILE", str(owner_secret))
            monkeypatch.setenv("BRAMBLE_OAUTH_DB_PATH", str(tmp_path / "oauth.db"))
        else:
            monkeypatch.delenv("BRAMBLE_ENABLE_OAUTH", raising=False)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "bramble-server",
                "--db",
                str(tmp_path / "bramble.db"),
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                "9100",
                "--tokens-file",
                str(tokens_file),
                "--enable-image-probe",
            ],
        )
        built: dict = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            built["oauth"] = self._auth_provider is not None
            built["probe"] = self._enable_image_probe

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)
        cli.main()
        assert built == {"oauth": oauth, "probe": True}

    @pytest.mark.parametrize("oauth", [False, True])
    def test_http_paths_pass_attachment_settings(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        oauth: bool,
    ) -> None:
        # Phase 7.1: the flag, directory and base URL reach the server in BOTH
        # http paths (static and OAuth), and the access-log redactor is
        # installed before serving.
        _clear_bramble_env(monkeypatch)
        tokens_file = _write_tokens_file(tmp_path)
        if oauth:
            owner_secret = tmp_path / "oauth-owner.json"
            owner_secret.write_text(
                json.dumps(
                    {"username": "owner", "password_hash": hash_admin_password("pw")}
                ),
                encoding="utf-8",
            )
            monkeypatch.setenv("BRAMBLE_ENABLE_OAUTH", "true")
            monkeypatch.setenv("BRAMBLE_OAUTH_PUBLIC_BASE_URL", "https://journal.test")
            monkeypatch.setenv("BRAMBLE_OAUTH_OWNER_SECRET_FILE", str(owner_secret))
            monkeypatch.setenv("BRAMBLE_OAUTH_DB_PATH", str(tmp_path / "oauth.db"))
        else:
            monkeypatch.delenv("BRAMBLE_ENABLE_OAUTH", raising=False)
        monkeypatch.setenv(ENV_ENABLE_ATTACHMENTS, "true")
        monkeypatch.setenv(ENV_ATTACHMENTS_DIR, str(tmp_path / "att"))
        monkeypatch.setenv(ENV_ATTACHMENTS_PUBLIC_BASE_URL, "https://journal.test/")
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "bramble-server",
                "--db",
                str(tmp_path / "bramble.db"),
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                "9100",
                "--tokens-file",
                str(tokens_file),
            ],
        )
        built: dict = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            built["oauth"] = self._auth_provider is not None
            built["attachments"] = self._enable_attachments
            built["dir"] = self._attachments_dir
            built["url"] = self._attachments_public_base_url

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)
        cli.main()
        assert built == {
            "oauth": oauth,
            "attachments": True,
            "dir": tmp_path / "att",
            "url": "https://journal.test",
        }
        assert any(
            isinstance(f, AccessLogRedactor)
            for f in logging.getLogger("uvicorn.access").filters
        )

    def test_http_flag_off_registers_no_attachments(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _clear_bramble_env(monkeypatch)
        tokens_file = _write_tokens_file(tmp_path)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "bramble-server",
                "--db",
                str(tmp_path / "bramble.db"),
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                "9100",
                "--tokens-file",
                str(tokens_file),
            ],
        )
        built: dict = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            built["attachments"] = self._enable_attachments

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)
        cli.main()
        assert built == {"attachments": False}

    def test_stdio_ignores_attachment_flag_with_warning(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Decision #1876: on stdio the feature stays off (no routes there),
        # with a warning instead of a refused start.
        _clear_bramble_env(monkeypatch)
        monkeypatch.setenv(ENV_ENABLE_ATTACHMENTS, "true")
        monkeypatch.setattr(
            sys, "argv", ["bramble-server", "--db", str(tmp_path / "bramble.db")]
        )
        built: dict = {}

        def fake_run(self: JournalMCPServer, **kwargs: object) -> None:
            built["attachments"] = self._enable_attachments
            built["transport"] = kwargs["transport"]

        monkeypatch.setattr(JournalMCPServer, "run", fake_run)
        with caplog.at_level(logging.WARNING):
            cli.main()
        assert built == {"attachments": False, "transport": "stdio"}
        assert any("ignored on the stdio transport" in r.getMessage() for r in caplog.records)

    def test_http_flag_without_base_url_refuses_to_start(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        _clear_bramble_env(monkeypatch)
        monkeypatch.setenv(ENV_ENABLE_ATTACHMENTS, "true")
        monkeypatch.setattr(
            sys,
            "argv",
            ["bramble-server", "--db", str(tmp_path / "bramble.db"), "--transport", "http"],
        )
        with pytest.raises(ValueError, match=ENV_ATTACHMENTS_PUBLIC_BASE_URL):
            cli.main()

    def test_env_var_path_is_honoured(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        _clear_bramble_env(monkeypatch)
        db_path = tmp_path / "from-env.db"
        monkeypatch.setenv(ENV_DB_PATH, str(db_path))
        monkeypatch.setattr(sys, "argv", ["bramble-server"])
        monkeypatch.setattr(JournalMCPServer, "run", lambda self, **kw: None)

        cli.main()

        assert db_path.exists()


class TestCliHelp:
    def test_help_exits_cleanly(self) -> None:
        result = subprocess.run(
            [sys.executable, "-m", "bramble", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0
        assert "bramble-server" in result.stdout
        assert "--transport" in result.stdout
        assert "--db" in result.stdout
