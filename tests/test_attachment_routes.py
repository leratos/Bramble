"""HTTP tests for the one-time attachment link routes (Phase 7.1).

Runs the real FastMCP http app over ``httpx.ASGITransport`` in both http
modes: the static-bearer path and the OAuth path with the owner gate. The
routes have no MCP auth (``custom_route``), so the link secret plus the
per-IP rate limit are the only protection; these tests pin exactly that.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from pathlib import Path

import httpx
import pytest
from fastmcp.server.auth.auth import MultiAuth

from bramble.admin_audit import AdminAuditLog
from bramble.admin_auth import hash_admin_password
from bramble.attachment_deleter import AttachmentDeleter
from bramble.attachment_limits import AttachmentLimits
from bramble.attachment_routes import SECURITY_HEADERS
from bramble.attachment_store import AttachmentStore
from bramble.attachment_ticket_store import _hash as _ticket_hash
from bramble.auth_validator import AUTH_FAILED_EVENT, AuthValidator
from bramble.journal_db import JournalDB
from bramble.journal_entry import JournalEntry
from bramble.journal_mcp_server import JournalMCPServer
from bramble.oauth_config import OAuthConfig
from bramble.oauth_owner_gate import build_owner_gate
from bramble.oauth_provider import BrambleOAuthProvider
from bramble.oauth_store import OAuthStore
from bramble.rate_limiter import RateLimiter
from bramble.static_token_verifier import StaticTokenVerifier
from tests.image_samples import decode, encode, random_image

_BASE = "https://journal.example.com"


def _tokens(tmp_path: Path) -> Path:
    path = tmp_path / "tokens.json"
    path.write_text(json.dumps({"bramble": "tok-bramble"}), encoding="utf-8")
    return path


def _static_server(db, tmp_path, *, limits=None, rpm=1000) -> JournalMCPServer:
    return JournalMCPServer(
        db,
        auth_validator=AuthValidator(_tokens(tmp_path)),
        rate_limiter=RateLimiter(per_token_rpm=rpm, per_ip_rpm=rpm),
        enable_attachments=True,
        attachments_dir=tmp_path / "att",
        attachments_public_base_url=_BASE,
        attachment_limits=limits,
    )


def _oauth_server_and_gate(db, tmp_path):
    store = OAuthStore(tmp_path / "oauth.db")
    store.initialize()
    secret = tmp_path / "owner.json"
    secret.write_text(
        json.dumps({"username": "owner", "password_hash": hash_admin_password("pw")}),
        encoding="utf-8",
    )
    config = OAuthConfig(
        public_base_url=_BASE, owner_secret_file=secret, owner_cookie_secure=False
    )
    multi = MultiAuth(
        server=BrambleOAuthProvider(store=store, config=config),
        verifiers=[StaticTokenVerifier(AuthValidator(_tokens(tmp_path)))],
        base_url=_BASE,
    )
    server = JournalMCPServer(
        db,
        auth_provider=multi,
        rate_limiter=RateLimiter(per_token_rpm=1000, per_ip_rpm=1000),
        enable_attachments=True,
        attachments_dir=tmp_path / "att",
        attachments_public_base_url=_BASE,
    )
    return server, build_owner_gate(config, store)


class _Harness:
    """A server plus an ASGI client and direct access to its ticket store."""

    def __init__(self, server: JournalMCPServer, middleware=None) -> None:
        self.server = server
        self.app = server.app.http_app(middleware=middleware or [])
        self._count = 0

    def issue(self, description: str = "Testbild", project: str = "bramble") -> str:
        attachment_id = f"att_{self._count:016x}"
        self._count += 1
        return self.tickets().issue_upload(
            attachment_id=attachment_id,
            project=project,
            description=description,
            role="actual",
        )

    def tickets(self):
        # The routes object holds the ticket store; reach it via the route.
        for route in self.app.routes:
            if getattr(route, "path", "") == "/attachments/u/{ticket}":
                return route.endpoint.__self__._tickets
        raise AssertionError("upload route not mounted")

    def expire(self, token: str) -> None:
        slot = self.tickets()._slots[_ticket_hash(token)]
        slot.ticket = dataclasses.replace(slot.ticket, expires_at=0.0)

    async def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app, client=("127.0.0.1", 5000))
        async with (
            self.app.router.lifespan_context(self.app),
            httpx.AsyncClient(transport=transport, base_url=_BASE) as client,
        ):
            return await client.request(method, path, **kwargs)


def _harness(server, middleware=None) -> _Harness:
    return _Harness(server, middleware)


@pytest.fixture()
def static(db: JournalDB, tmp_path: Path) -> _Harness:
    return _harness(_static_server(db, tmp_path))


def _png(mode="RGBA", size=(32, 24)):
    image = random_image(mode, size)
    return image, encode(image)


def _files(data: bytes, name="bild.png"):
    return {"file": (name, data, "image/png")}


# ---------------------------------------------------------------------------
# Upload happy path and link semantics (static http path)
# ---------------------------------------------------------------------------
class TestUpload:
    async def test_get_shows_page_and_does_not_consume(self, static: _Harness) -> None:
        token = static.issue("Soll-Pose <b>Held</b>")
        for _ in range(2):
            resp = await static.request("GET", f"/attachments/u/{token}")
            assert resp.status_code == 200
            assert "text/html" in resp.headers["content-type"]
            # The description is model-chosen text: it must be escaped.
            assert "&lt;b&gt;Held&lt;/b&gt;" in resp.text
            assert "<b>Held</b>" not in resp.text
            assert "<script" not in resp.text
        image, data = _png()
        resp = await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        assert resp.status_code == 200, resp.text

    async def test_post_stores_pixel_exact_and_consumes(self, static: _Harness) -> None:
        token = static.issue()
        image, data = _png()
        resp = await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/plain")
        assert resp.text.startswith("ok: Upload stored.")
        assert "attachment_id: att_0000000000000000" in resp.text

        again = await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        assert again.status_code == 404
        page = await static.request("GET", f"/attachments/u/{token}")
        assert page.status_code == 404

    async def test_browser_gets_html_result(self, static: _Harness) -> None:
        token = static.issue()
        _, data = _png()
        resp = await static.request(
            "POST",
            f"/attachments/u/{token}",
            files=_files(data),
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]
        assert "Upload stored." in resp.text

    async def test_rejected_upload_keeps_link_valid(self, static: _Harness) -> None:
        token = static.issue()
        bad = await static.request(
            "POST", f"/attachments/u/{token}", files=_files(b"<svg></svg>", "x.svg")
        )
        assert bad.status_code == 400
        assert "only PNG and JPEG" in bad.text
        _, data = _png()
        good = await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        assert good.status_code == 200

    async def test_parallel_posts_exactly_one_wins(self, static: _Harness) -> None:
        token = static.issue()
        _, data = _png("RGB", (300, 300))
        results = await asyncio.gather(
            *[
                static.request("POST", f"/attachments/u/{token}", files=_files(data))
                for _ in range(3)
            ]
        )
        assert sorted(r.status_code for r in results) == [200, 404, 404]

    async def test_invalid_expired_and_used_look_identical(
        self, static: _Harness, monkeypatch
    ) -> None:
        used = static.issue()
        _, data = _png()
        await static.request("POST", f"/attachments/u/{used}", files=_files(data))
        expired = static.issue()
        static.expire(expired)
        bodies = set()
        for token in (used, expired, "garbage-token"):
            resp = await static.request("POST", f"/attachments/u/{token}", files=_files(data))
            assert resp.status_code == 404
            bodies.add(resp.text)
            resp = await static.request("GET", f"/attachments/u/{token}")
            assert resp.status_code == 404
            bodies.add(resp.text)
        assert len(bodies) == 1

    async def test_upload_ticket_is_not_a_download_ticket(self, static: _Harness) -> None:
        token = static.issue()
        resp = await static.request("GET", f"/attachments/d/{token}")
        assert resp.status_code == 404
        # ... and still usable for its real purpose.
        _, data = _png()
        ok = await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        assert ok.status_code == 200

    async def test_security_headers_everywhere(self, static: _Harness) -> None:
        token = static.issue()
        responses = [
            await static.request("GET", f"/attachments/u/{token}"),
            await static.request("GET", "/attachments/u/nope"),
            await static.request("POST", "/attachments/u/nope", files=_files(b"x")),
        ]
        for resp in responses:
            for name, value in SECURITY_HEADERS.items():
                assert resp.headers[name] == value
        assert "script-src" not in SECURITY_HEADERS["Content-Security-Policy"]

# ---------------------------------------------------------------------------
# Size limits
# ---------------------------------------------------------------------------
class TestSizeLimits:
    @pytest.fixture()
    def small(self, db, tmp_path) -> _Harness:
        return _harness(
            _static_server(db, tmp_path, limits=AttachmentLimits(max_upload_bytes=2_000))
        )

    async def test_declared_content_length_too_large(self, small: _Harness) -> None:
        token = small.issue()
        _, data = _png("RGB", (200, 200))
        resp = await small.request("POST", f"/attachments/u/{token}", files=_files(data))
        assert resp.status_code == 413
        # A refused body does not burn the link.
        _, tiny = _png("L", (4, 4))
        ok = await small.request("POST", f"/attachments/u/{token}", files=_files(tiny))
        assert ok.status_code == 200

    async def test_body_without_content_length_is_counted(self, small: _Harness) -> None:
        token = small.issue()
        boundary = "bramble-test-boundary"
        _, data = _png("RGB", (200, 200))
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"a.png\"\r\nContent-Type: image/png\r\n\r\n"
        ).encode() + data + f"\r\n--{boundary}--\r\n".encode()

        async def chunks():
            for start in range(0, len(body), 4096):
                yield body[start : start + 4096]

        resp = await small.request(
            "POST",
            f"/attachments/u/{token}",
            content=chunks(),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        assert "content-length" not in {k.lower() for k in resp.request.headers}
        assert resp.status_code == 413

    async def test_not_multipart(self, static: _Harness) -> None:
        token = static.issue()
        resp = await static.request(
            "POST", f"/attachments/u/{token}", content=b"raw", headers={"Content-Type": "image/png"}
        )
        assert resp.status_code == 400

    async def test_missing_file_field(self, static: _Harness) -> None:
        token = static.issue()
        resp = await static.request(
            "POST", f"/attachments/u/{token}", files={"other": ("a.png", b"x", "image/png")}
        )
        assert resp.status_code == 400
        assert "field 'file'" in resp.text


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------
class TestDownload:
    async def test_one_time_download_of_original(self, static: _Harness) -> None:
        token = static.issue()
        image, data = _png("RGBA", (40, 40))
        await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        download = static.tickets().issue_download(
            attachment_id="att_0000000000000000", project="bramble"
        )
        resp = await static.request("GET", f"/attachments/d/{download}")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        assert (
            resp.headers["content-disposition"]
            == 'attachment; filename="att_0000000000000000.png"'
        )
        assert decode(resp.content).tobytes() == image.tobytes()
        again = await static.request("GET", f"/attachments/d/{download}")
        assert again.status_code == 404

    @pytest.mark.parametrize("bound", [True, False])
    @pytest.mark.parametrize("shared", [True, False])
    async def test_download_link_is_dead_after_admin_deletion(
        self, static: _Harness, db: JournalDB, tmp_path: Path, bound: bool, shared: bool
    ) -> None:
        _image, data = _png("RGB", (8, 8))
        for _ in range(2 if shared else 1):
            await static.request("POST", f"/attachments/u/{static.issue()}", files=_files(data))
        attachment_id = "att_0000000000000000"
        if bound:
            db.append(
                JournalEntry(project="bramble", status="notiz", content="x"),
                attachment_ids=[attachment_id],
            )
        download = static.tickets().issue_download(
            attachment_id=attachment_id, project="bramble"
        )
        audit = AdminAuditLog(db)
        audit.initialize()
        store = AttachmentStore(db.db_path, tmp_path / "att")
        AttachmentDeleter(store, audit, lambda key: key).delete(
            attachment_id,
            expected_state="bound" if bound else "unbound",
            reason="r",
            actor="admin",
        )
        resp = await static.request("GET", f"/attachments/d/{download}")
        assert resp.status_code == 404
        # The file itself survives while the second attachment uses it.
        assert len(list((tmp_path / "att").rglob("*.png"))) == (1 if shared else 0)

    async def test_head_does_not_consume_download_link(self, static: _Harness) -> None:
        token = static.issue()
        image, data = _png("RGBA", (40, 40))
        await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        download = static.tickets().issue_download(
            attachment_id="att_0000000000000000", project="bramble"
        )
        head = await static.request("HEAD", f"/attachments/d/{download}")
        assert head.status_code == 405
        assert head.headers["allow"] == "GET"
        resp = await static.request("GET", f"/attachments/d/{download}")
        assert resp.status_code == 200
        assert decode(resp.content).tobytes() == image.tobytes()

    async def test_head_does_not_consume_upload_link(self, static: _Harness) -> None:
        token = static.issue()
        head = await static.request("HEAD", f"/attachments/u/{token}")
        assert head.status_code == 200
        image, data = _png()
        resp = await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        assert resp.status_code == 200, resp.text

    async def test_download_ticket_is_not_an_upload_ticket(self, static: _Harness) -> None:
        download = static.tickets().issue_download(
            attachment_id="att_0000000000000000", project="bramble"
        )
        assert (await static.request("GET", f"/attachments/u/{download}")).status_code == 404


# ---------------------------------------------------------------------------
# Rate limit, logging, Fail2Ban safety
# ---------------------------------------------------------------------------
class TestAbuseHandling:
    async def test_rate_limit_applies_to_routes(self, db, tmp_path) -> None:
        harness = _harness(_static_server(db, tmp_path, rpm=2))
        statuses = [
            (await harness.request("GET", "/attachments/u/nope")).status_code for _ in range(4)
        ]
        assert statuses[:2] == [404, 404]
        assert 429 in statuses[2:]

    async def test_no_auth_failed_and_no_ticket_in_logs(self, static: _Harness, caplog) -> None:
        token = static.issue()
        _, data = _png()
        with caplog.at_level(logging.DEBUG):
            for path in ("/attachments/u/bad-1", "/attachments/u/bad-2", "/attachments/d/bad-3"):
                await static.request("GET", path)
            await static.request("POST", f"/attachments/u/{token}", files=_files(b"junk"))
            await static.request("GET", f"/attachments/u/{token}")
            await static.request("POST", f"/attachments/u/{token}", files=_files(data))
        # The test's own HTTP client (logger "httpx") logs request URLs on
        # the client side; it is not part of the server.
        server_records = [r for r in caplog.records if not r.name.startswith("httpx")]
        assert server_records
        for record in server_records:
            message = record.getMessage()
            assert AUTH_FAILED_EVENT not in message
            assert getattr(record, "event", None) != AUTH_FAILED_EVENT
            assert token not in message
            assert all(token not in str(v) for v in record.__dict__.values())


# ---------------------------------------------------------------------------
# OAuth http path with the owner gate
# ---------------------------------------------------------------------------
class TestOAuthPath:
    async def test_upload_and_download_work_behind_the_owner_gate(
        self, db: JournalDB, tmp_path: Path
    ) -> None:
        server, gate = _oauth_server_and_gate(db, tmp_path)
        harness = _harness(server, [gate])
        token = harness.issue()
        page = await harness.request("GET", f"/attachments/u/{token}")
        assert page.status_code == 200
        image, data = _png()
        resp = await harness.request("POST", f"/attachments/u/{token}", files=_files(data))
        assert resp.status_code == 200, resp.text
        assert (await harness.request("GET", "/attachments/u/garbage")).status_code == 404

    async def test_mcp_still_requires_bearer_under_oauth(
        self, db: JournalDB, tmp_path: Path
    ) -> None:
        server, gate = _oauth_server_and_gate(db, tmp_path)
        harness = _harness(server, [gate])
        resp = await harness.request("GET", "/mcp", headers={"Accept": "text/event-stream"})
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Flag off
# ---------------------------------------------------------------------------
class TestFlagOff:
    async def test_routes_are_404_without_the_flag(self, db, tmp_path) -> None:
        server = JournalMCPServer(
            db,
            auth_validator=AuthValidator(_tokens(tmp_path)),
            rate_limiter=RateLimiter(per_token_rpm=60, per_ip_rpm=120),
        )
        app = server.app.http_app()
        transport = httpx.ASGITransport(app=app)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=transport, base_url=_BASE) as client,
        ):
            for path in ("/attachments/u/x", "/attachments/d/x"):
                assert (await client.get(path)).status_code == 404
            assert (await client.post("/attachments/u/x")).status_code == 404
        assert not (tmp_path / "att").exists()


class TestPackaging:
    def test_templates_ship_with_the_package(self) -> None:
        # pip install . (the deploy path) only ships listed package data.
        import tomllib

        root = Path(__file__).resolve().parent.parent
        pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        assert "templates/attachments/*.html" in (
            pyproject["tool"]["setuptools"]["package-data"]["bramble"]
        )
        assert any("python-multipart" in d for d in pyproject["project"]["dependencies"])
        for name in ("upload.html", "result.html"):
            assert (root / "src" / "bramble" / "templates" / "attachments" / name).is_file()
