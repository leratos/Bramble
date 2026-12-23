"""Phase-7.1 attachment tools on :class:`JournalMCPServer`.

Covers registration behind the flag, the write gate for
``journal_attachment_upload_link`` (static scope and OAuth grants), the
result shape of ``journal_attachment_get`` and an end-to-end chain:
link -> HTTP upload -> retrieval.
"""

from __future__ import annotations

import base64
import sqlite3
from pathlib import Path
from typing import get_args

import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from mcp.server.auth.provider import AccessToken
from mcp.types import ImageContent, TextContent

from bramble.attachment import ATTACHMENT_ROLES
from bramble.attachment_limits import AttachmentLimits
from bramble.attachment_renderer import VIEWS
from bramble.client_grant import ClientGrant
from bramble.journal_db import JournalDB
from bramble.journal_mcp_server import (
    _WRITE_TOOLS,
    JournalMCPServer,
    _AttachmentRole,
    _AttachmentView,
    _PrincipalRateLimitMiddleware,
    _token_project,
)
from bramble.rate_limiter import RateLimiter
from bramble.static_token_verifier import STATIC_CLIENT_PREFIX
from tests.image_samples import decode, encode, random_image

_BASE = "https://journal.example.com"

_BASE_TOOLS = {
    "journal_read",
    "journal_append",
    "journal_resolve",
    "journal_search",
    "journal_search_all",
    "journal_digest",
    "journal_context",
    "journal_open_items",
    "journal_list_projects",
    "journal_guide",
}


def _server(db: JournalDB, tmp_path: Path, **kwargs) -> JournalMCPServer:
    return JournalMCPServer(
        db,
        enable_attachments=True,
        attachments_dir=tmp_path / "att",
        attachments_public_base_url=_BASE + "/",
        **kwargs,
    )


async def _tool_names(server: JournalMCPServer) -> set[str]:
    async with Client(server.app) as client:
        return {tool.name for tool in await client.list_tools()}


class TestRegistration:
    async def test_flag_off_leaves_tool_list_unchanged(self, db: JournalDB) -> None:
        assert await _tool_names(JournalMCPServer(db)) == _BASE_TOOLS

    async def test_flag_on_adds_two_tools(self, db: JournalDB, tmp_path: Path) -> None:
        names = await _tool_names(_server(db, tmp_path))
        assert names == _BASE_TOOLS | {
            "journal_attachment_upload_link",
            "journal_attachment_get",
        }
        assert (tmp_path / "att").is_dir()

    def test_flag_on_requires_dir_and_base_url(self, db: JournalDB, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="attachments_public_base_url"):
            JournalMCPServer(db, enable_attachments=True, attachments_dir=tmp_path)
        with pytest.raises(ValueError, match="attachments_dir"):
            JournalMCPServer(
                db, enable_attachments=True, attachments_public_base_url=_BASE
            )

    def test_upload_link_is_a_write_tool(self) -> None:
        assert "journal_attachment_upload_link" in _WRITE_TOOLS
        assert "journal_attachment_get" not in _WRITE_TOOLS

    def test_literal_types_match_the_attachment_modules(self) -> None:
        assert get_args(_AttachmentRole) == ATTACHMENT_ROLES
        assert get_args(_AttachmentView) == VIEWS

    async def test_get_has_no_output_schema(self, db: JournalDB, tmp_path: Path) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            tools = {t.name: t for t in await client.list_tools()}
        assert tools["journal_attachment_get"].outputSchema is None


class TestUploadLink:
    async def test_returns_link_and_reserves_id(self, db: JournalDB, tmp_path: Path) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            result = await client.call_tool(
                "journal_attachment_upload_link",
                {"project": "bramble", "description": "  Ist-Render  ", "role": "actual"},
            )
        data = result.data
        assert data["attachment_id"].startswith("att_") and len(data["attachment_id"]) == 20
        assert data["upload_url"].startswith(f"{_BASE}/attachments/u/")
        assert data["expires_in_seconds"] == 600
        assert data["max_upload_bytes"] == 5_000_000
        assert data["upload_url"] in data["curl"]

    @pytest.mark.parametrize("description", ["", "   ", "x" * 501])
    async def test_description_bounds(self, db, tmp_path, description) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            with pytest.raises(ToolError, match="description"):
                await client.call_tool(
                    "journal_attachment_upload_link",
                    {"project": "bramble", "description": description},
                )

    async def test_description_of_500_chars_is_fine(self, db, tmp_path) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            result = await client.call_tool(
                "journal_attachment_upload_link",
                {"project": "bramble", "description": "x" * 500},
            )
        assert result.data["attachment_id"]

    async def test_invalid_role(self, db, tmp_path) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            with pytest.raises(ToolError):
                await client.call_tool(
                    "journal_attachment_upload_link",
                    {"project": "bramble", "description": "d", "role": "selfie"},
                )

    async def test_invalid_project_name(self, db, tmp_path) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            with pytest.raises(ToolError):
                await client.call_tool(
                    "journal_attachment_upload_link",
                    {"project": "Not Kebab", "description": "d"},
                )

    async def test_static_token_is_bound_to_its_project(self, db, tmp_path) -> None:
        server = _server(db, tmp_path)
        reset = _token_project.set("elder-berry")
        try:
            async with Client(server.app) as client:
                with pytest.raises(ToolError, match="scoped to project"):
                    await client.call_tool(
                        "journal_attachment_upload_link",
                        {"project": "bramble", "description": "d"},
                    )
                ok = await client.call_tool(
                    "journal_attachment_upload_link",
                    {"project": "elder-berry", "description": "d"},
                )
            assert ok.data["attachment_id"]
        finally:
            _token_project.reset(reset)

    async def test_quota_exhausted(self, db, tmp_path) -> None:
        server = _server(
            db, tmp_path, attachment_limits=AttachmentLimits(project_quota_bytes=1)
        )
        async with Client(server.app) as client:
            # Nothing stored yet: 1 byte left, a link is still issued ...
            await client.call_tool(
                "journal_attachment_upload_link", {"project": "bramble", "description": "d"}
            )
        # Simulate a full project directly in the table (the store-side
        # refusal of an upload is covered in test_attachment_store).
        with sqlite3.connect(db.db_path) as conn:
            conn.execute(
                "INSERT INTO journal_attachments (id, project, sha256, stored_bytes, width, "
                "height, mode, upload_mime, description, role, created_at) VALUES "
                "('att_0000000000000009', 'bramble', 's', 5, 1, 1, 'L', 'image/png', 'd', "
                "'actual', '2999-01-01T00:00:00.000000+00:00')"
            )
        async with Client(server.app) as client:
            with pytest.raises(ToolError, match="quota"):
                await client.call_tool(
                    "journal_attachment_upload_link",
                    {"project": "bramble", "description": "d"},
                )


class TestOAuthWriteGate:
    """The OAuth middleware decides; the tool's scope check follows."""

    def _mw(self, grant_store=None) -> _PrincipalRateLimitMiddleware:
        return _PrincipalRateLimitMiddleware(
            RateLimiter(per_token_rpm=60, per_ip_rpm=120),
            grant_store=grant_store,
            allow_write=True,
        )

    def _oauth(self) -> AccessToken:
        return AccessToken(token="t", client_id="claude-dcr", scopes=["journal:read"])

    def test_oauth_without_grant_gets_no_upload_link(self) -> None:
        with pytest.raises(ToolError, match="read-only"):
            self._mw()._authorize(
                principal=self._oauth(),
                client_ip="1.2.3.4",
                tool_name="journal_attachment_upload_link",
                grant=None,
            )

    def test_oauth_read_tool_needs_no_grant(self) -> None:
        project = self._mw()._authorize(
            principal=self._oauth(),
            client_ip="1.2.3.4",
            tool_name="journal_attachment_get",
            grant=None,
        )
        assert project is None

    def test_oauth_with_grant_is_bound_to_granted_project(self, db, tmp_path) -> None:
        grant = ClientGrant(client_id="claude-dcr", project="bramble", can_write=True)
        project = self._mw()._authorize(
            principal=self._oauth(),
            client_ip="1.2.3.4",
            tool_name="journal_attachment_upload_link",
            grant=grant,
        )
        assert project == "bramble"

    async def test_granted_project_is_enforced_by_the_tool(self, db, tmp_path) -> None:
        server = _server(db, tmp_path)
        reset = _token_project.set("bramble")  # what the middleware sets
        try:
            async with Client(server.app) as client:
                with pytest.raises(ToolError, match="scoped to project"):
                    await client.call_tool(
                        "journal_attachment_upload_link",
                        {"project": "elder-berry", "description": "d"},
                    )
        finally:
            _token_project.reset(reset)

    def test_static_principal_may_issue_links(self) -> None:
        principal = AccessToken(
            token="t",
            client_id=f"{STATIC_CLIENT_PREFIX}bramble",
            scopes=["journal:read", "journal:write"],
        )
        project = self._mw()._authorize(
            principal=principal,
            client_ip="1.2.3.4",
            tool_name="journal_attachment_upload_link",
        )
        assert project == "bramble"


class TestEndToEnd:
    async def test_link_upload_get_preview_original_crop(self, db, tmp_path) -> None:
        server = _server(db, tmp_path)
        source = random_image("RGBA", (64, 48))

        async with Client(server.app) as client:
            link = (
                await client.call_tool(
                    "journal_attachment_upload_link",
                    {"project": "bramble", "description": "Ist-Render", "role": "actual"},
                )
            ).data

        app = server.app.http_app()
        path = link["upload_url"].removeprefix(_BASE)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=_BASE
            ) as http,
        ):
            resp = await http.post(path, files={"file": ("a.png", encode(source), "image/png")})
        assert resp.status_code == 200, resp.text

        async with Client(server.app) as client:
            preview = await client.call_tool(
                "journal_attachment_get", {"attachment_id": link["attachment_id"]}
            )
            original = await client.call_tool(
                "journal_attachment_get",
                {"attachment_id": link["attachment_id"], "view": "original"},
            )
            crop = await client.call_tool(
                "journal_attachment_get",
                {"attachment_id": link["attachment_id"], "crop": [5, 6, 10, 12]},
            )

        for result in (preview, original, crop):
            assert len(result.content) == 2
            assert isinstance(result.content[0], TextContent)
            assert isinstance(result.content[1], ImageContent)
            assert result.structured_content is None
            assert "pixel_exact: true" in result.content[0].text
            assert "entry_id: none (unbound upload" in result.content[0].text

        def pixels(result):
            return decode(base64.b64decode(result.content[1].data)).tobytes()

        assert pixels(original) == source.tobytes()
        assert pixels(preview) == source.tobytes()
        assert pixels(crop) == source.crop((5, 6, 15, 18)).tobytes()

    async def test_get_unknown_and_reserved_but_not_uploaded(self, db, tmp_path) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            link = (
                await client.call_tool(
                    "journal_attachment_upload_link",
                    {"project": "bramble", "description": "d"},
                )
            ).data
            with pytest.raises(ToolError, match="not been uploaded yet"):
                await client.call_tool(
                    "journal_attachment_get", {"attachment_id": link["attachment_id"]}
                )
            with pytest.raises(ToolError, match="att_<16 hex digits>"):
                await client.call_tool("journal_attachment_get", {"attachment_id": "x"})

    async def test_invalid_view_is_rejected_by_schema(self, db, tmp_path) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            with pytest.raises(ToolError):
                await client.call_tool(
                    "journal_attachment_get",
                    {"attachment_id": "att_0000000000000001", "view": "thumbnail"},
                )


_REFERENCE_KEYS = {
    "id",
    "role",
    "description",
    "width",
    "height",
    "stored_bytes",
    "deleted",
}


async def _upload(server: JournalMCPServer, client: Client, project: str = "bramble") -> str:
    link = await client.call_tool(
        "journal_attachment_upload_link",
        {"project": project, "description": "Ist-Render", "role": "actual"},
    )
    transport = httpx.ASGITransport(app=server.app.http_app())
    async with httpx.AsyncClient(transport=transport, base_url=_BASE) as http:
        response = await http.post(
            link.data["upload_url"],
            files={"file": ("a.png", encode(random_image("RGB", (12, 9))), "image/png")},
        )
    assert response.status_code == 200, response.text
    return link.data["attachment_id"]


def _entry_lists(tool: str, data) -> list[list[dict]]:
    if tool == "journal_digest":
        return [data[key] for key in ("entries", "open_items", "decisions")]
    if tool == "journal_context":
        return [data[key] for key in ("recent", "open_items", "recent_decisions")]
    return [data]


class TestAppendWithAttachments:
    async def test_upload_append_and_every_read_tool(self, db, tmp_path) -> None:
        server = _server(db, tmp_path)
        async with Client(server.app) as client:
            attachment_id = await _upload(server, client)
            appended = await client.call_tool(
                "journal_append",
                {
                    "project": "bramble",
                    "status": "in_arbeit",
                    "content": "keyword",
                    "tags": ["decision"],
                    "attachments": [attachment_id],
                },
            )
            [reference] = appended.data["attachments"]
            assert set(reference) == _REFERENCE_KEYS
            assert reference["id"] == attachment_id
            assert (reference["width"], reference["height"]) == (12, 9)
            assert (reference["role"], reference["deleted"]) == ("actual", False)

            calls = {
                "journal_read": {"project": "bramble"},
                "journal_search": {"project": "bramble", "query": "keyword"},
                "journal_search_all": {"query": "keyword"},
                "journal_open_items": {"project": "bramble"},
                "journal_digest": {"project": "bramble"},
                "journal_context": {"project": "bramble"},
            }
            for tool, arguments in calls.items():
                result = await client.call_tool(tool, arguments)
                for entries in _entry_lists(tool, result.structured_content.get(
                    "result", result.structured_content
                )):
                    assert [e["attachments"] for e in entries] == [[reference]], tool

            shown = await client.call_tool(
                "journal_attachment_get", {"attachment_id": attachment_id}
            )
            assert f"entry_id: {appended.data['id']}" in shown.content[0].text

            resolved = await client.call_tool(
                "journal_resolve", {"project": "bramble", "resolves": [appended.data["id"]]}
            )
            assert resolved.data["entry"]["attachments"] == []

    async def test_foreign_attachment_writes_no_entry(self, db, tmp_path) -> None:
        server = _server(db, tmp_path)
        async with Client(server.app) as client:
            attachment_id = await _upload(server, client, project="elder-berry")
            with pytest.raises(ToolError, match=f"{attachment_id} belongs to project"):
                await client.call_tool(
                    "journal_append",
                    {
                        "project": "bramble",
                        "status": "notiz",
                        "content": "x",
                        "attachments": [attachment_id],
                    },
                )
        assert db.read("bramble") == []

    async def test_link_not_used_yet(self, db, tmp_path) -> None:
        async with Client(_server(db, tmp_path).app) as client:
            link = await client.call_tool(
                "journal_attachment_upload_link", {"project": "bramble", "description": "d"}
            )
            assert link.data["attachment_id"] in link.data["next_step"]
            assert "journal_append" in link.data["next_step"]
            with pytest.raises(ToolError, match="never uploaded"):
                await client.call_tool(
                    "journal_append",
                    {
                        "project": "bramble",
                        "status": "notiz",
                        "content": "x",
                        "attachments": [link.data["attachment_id"]],
                    },
                )
        assert db.read("bramble") == []


class TestAppendWithFlagOff:
    _ARGS = {"project": "bramble", "status": "notiz", "content": "x"}

    async def test_parameter_stays_but_ids_are_refused(self, db: JournalDB) -> None:
        async with Client(JournalMCPServer(db).app) as client:
            tools = {t.name: t for t in await client.list_tools()}
            assert "attachments" in tools["journal_append"].inputSchema["properties"]
            assert "attachments" not in tools["journal_append"].inputSchema["required"]
            with pytest.raises(ToolError, match="disabled on this server"):
                await client.call_tool(
                    "journal_append", self._ARGS | {"attachments": ["att_0000000000000001"]}
                )
            assert db.read("bramble") == []
            for extra in ({}, {"attachments": []}, {"attachments": None}):
                result = await client.call_tool("journal_append", self._ARGS | extra)
                assert result.data["attachments"] == []

    async def test_existing_references_stay_readable(self, db, tmp_path) -> None:
        server = _server(db, tmp_path)
        async with Client(server.app) as client:
            attachment_id = await _upload(server, client)
            await client.call_tool("journal_append", self._ARGS | {"attachments": [attachment_id]})
        async with Client(JournalMCPServer(db).app) as client:
            result = await client.call_tool("journal_read", {"project": "bramble"})
        entry = result.structured_content["result"][0]
        assert [a["id"] for a in entry["attachments"]] == [attachment_id]


async def test_descriptions_no_longer_claim_to_be_searchable(db, tmp_path) -> None:
    async with Client(_server(db, tmp_path).app) as client:
        tools = {t.name: t for t in await client.list_tools()}
    text = " ".join(tools["journal_attachment_upload_link"].description.split())
    assert "only searchable text" not in text
    assert "It is not searchable" in text
