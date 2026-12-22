"""Tests for the Phase-7.0 ``journal_image_probe`` tool.

Covers the result builder (:class:`bramble.image_probe_tool.ImageProbeTool`),
the leak guarantee (the solution never leaves the log), the logging contract,
and the MCP round trip with the feature flag off and on.
"""

from __future__ import annotations

import base64
import logging
import re
from typing import Any, get_args

import pytest
from fastmcp import Client
from mcp.server.auth.provider import AccessToken
from mcp.types import ImageContent

from bramble.image_probe_card import COLORS, POSITIONS, SHAPE_KINDS
from bramble.image_probe_tool import PROBE_VARIANTS, ImageProbeTool
from bramble.journal_db import JournalDB
from bramble.journal_mcp_server import (
    JournalMCPServer,
    _PrincipalRateLimitMiddleware,
    _ProbeVariant,
)
from bramble.rate_limiter import RateLimiter

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _solution_terms(record: logging.LogRecord) -> list[str]:
    """Code plus every shape kind/colour/position name that is on the card."""

    terms = [record.code]
    for part in record.shapes.split(","):
        color_kind, position = part.split("@")
        color, kind = color_kind.split("-")
        terms += [color, kind, position]
    return terms


def _string_values(obj: Any) -> list[str]:
    """All string *values* (not keys) in a JSON-like structure, recursively."""

    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _string_values(v)]
    if isinstance(obj, list | tuple):
        return [s for v in obj for s in _string_values(v)]
    return [str(obj)] if obj is not None else []


def _assert_terms_absent(terms: list[str], obj: Any) -> None:
    values = _string_values(obj)
    for term in terms:
        pattern = re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE)
        hits = [v for v in values if pattern.search(v)]
        assert not hits, f"{term!r} leaked into {hits!r}"


def _probe_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "bramble.image_probe"]


class TestResultShape:
    def test_plain_is_exactly_one_png_image_block(self) -> None:
        result = ImageProbeTool().run("plain")
        assert len(result.content) == 1
        block = result.content[0]
        assert isinstance(block, ImageContent)
        assert block.type == "image"
        assert block.mimeType == "image/png"
        assert base64.b64decode(block.data).startswith(PNG_MAGIC)
        assert result.structured_content is None
        assert result.meta is None

    @pytest.mark.parametrize("variant", ["medium", "large"])
    def test_noisy_variants_are_image_only(self, variant: str) -> None:
        result = ImageProbeTool().run(variant)
        assert len(result.content) == 1
        assert isinstance(result.content[0], ImageContent)
        assert result.structured_content is None

    def test_structured_adds_structured_content_without_solution(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO, logger="bramble.image_probe")
        result = ImageProbeTool().run("structured")
        assert len(result.content) == 1
        assert isinstance(result.content[0], ImageContent)
        assert set(result.structured_content) == {"probe_id", "bytes"}
        (record,) = _probe_records(caplog)
        assert result.structured_content["probe_id"] == record.probe_id
        assert result.structured_content["bytes"] == record.bytes
        _assert_terms_absent(_solution_terms(record), result.structured_content)

    def test_unknown_variant_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="variant"):
            ImageProbeTool().run("huge")

    def test_server_literal_matches_tool_variants(self) -> None:
        # journal_mcp_server duplicates the Literal to avoid importing Pillow.
        assert get_args(_ProbeVariant) == PROBE_VARIANTS


class TestNoLeak:
    @pytest.mark.parametrize("variant", list(PROBE_VARIANTS))
    async def test_solution_absent_from_every_non_image_field(
        self, variant: str, db: JournalDB, caplog: pytest.LogCaptureFixture
    ) -> None:
        # Check the real wire result (MCP round trip), not just the builder.
        caplog.set_level(logging.INFO, logger="bramble.image_probe")
        server = JournalMCPServer(db, enable_image_probe=True)
        async with Client(server.app) as client:
            result = await client.call_tool_mcp(
                "journal_image_probe", {"variant": variant}
            )
        (record,) = _probe_records(caplog)

        # Everything a client sees except the opaque base64 pixel payload.
        visible = result.model_dump(mode="json", exclude={"content"})
        blocks = [b.model_dump(mode="json", exclude={"data"}) for b in result.content]
        assert all(b["type"] == "image" for b in blocks)
        _assert_terms_absent(_solution_terms(record), [visible, blocks])

    def test_vocabulary_never_appears_in_result_metadata(self) -> None:
        # Broader than the per-card check: no shape/colour/position word at all.
        result = ImageProbeTool().run("structured")
        visible = [
            [b.model_dump(exclude={"data"}, mode="json") for b in result.content],
            result.structured_content,
            result.meta,
        ]
        _assert_terms_absent([*SHAPE_KINDS, *COLORS, *POSITIONS], visible)


class TestLogging:
    def test_one_info_line_with_solution(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.INFO, logger="bramble.image_probe")
        result = ImageProbeTool().run("plain", principal="client-123")
        records = _probe_records(caplog)
        assert len(records) == 1
        record = records[0]
        assert record.levelno == logging.INFO
        message = record.getMessage()
        assert f"probe_id={record.probe_id}" in message
        assert f"code={record.code}" in message
        assert record.variant == "plain"
        assert record.principal == "client-123"
        data = result.content[0].data
        assert record.base64_bytes == len(data)
        assert record.bytes == len(base64.b64decode(data))
        assert (record.width, record.height) == (800, 450)
        assert len(record.shapes.split(",")) == 3

    def test_missing_principal_logs_none(self, caplog: pytest.LogCaptureFixture) -> None:
        caplog.set_level(logging.INFO, logger="bramble.image_probe")
        ImageProbeTool().run("plain")
        (record,) = _probe_records(caplog)
        assert record.principal == "none"
        assert "principal=none" in record.getMessage()


class TestMcpRoundTrip:
    async def test_flag_off_tool_not_listed(self, db: JournalDB) -> None:
        server = JournalMCPServer(db)
        async with Client(server.app) as client:
            names = {t.name for t in await client.list_tools()}
        assert "journal_image_probe" not in names

    async def test_flag_on_tool_listed_without_output_schema(self, db: JournalDB) -> None:
        server = JournalMCPServer(db, enable_image_probe=True)
        async with Client(server.app) as client:
            tools = {t.name: t for t in await client.list_tools()}
        tool = tools["journal_image_probe"]
        assert tool.outputSchema is None
        variant_schema = tool.inputSchema["properties"]["variant"]
        assert variant_schema["enum"] == list(PROBE_VARIANTS)
        assert variant_schema["default"] == "plain"

    async def test_plain_call_returns_single_image_block(
        self, db: JournalDB, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO, logger="bramble.image_probe")
        server = JournalMCPServer(db, enable_image_probe=True)
        async with Client(server.app) as client:
            result = await client.call_tool_mcp("journal_image_probe", {})
        assert result.isError is False
        assert len(result.content) == 1
        block = result.content[0]
        assert block.type == "image"
        assert block.mimeType == "image/png"
        assert result.structuredContent is None
        (record,) = _probe_records(caplog)
        assert record.principal == "none"  # in-process client = stdio-like

    async def test_structured_call_carries_structured_content(self, db: JournalDB) -> None:
        server = JournalMCPServer(db, enable_image_probe=True)
        async with Client(server.app) as client:
            result = await client.call_tool_mcp(
                "journal_image_probe", {"variant": "structured"}
            )
        assert [b.type for b in result.content] == ["image"]
        assert set(result.structuredContent) == {"probe_id", "bytes"}

    async def test_invalid_variant_is_rejected(self, db: JournalDB) -> None:
        server = JournalMCPServer(db, enable_image_probe=True)
        async with Client(server.app) as client:
            result = await client.call_tool_mcp(
                "journal_image_probe", {"variant": "huge"}
            )
        assert result.isError is True


class TestOAuthReadPrincipal:
    def test_read_only_oauth_principal_may_call_probe(self) -> None:
        mw = _PrincipalRateLimitMiddleware(RateLimiter(per_token_rpm=60, per_ip_rpm=120))
        principal = AccessToken(token="t", client_id="dcr-client", scopes=["journal:read"])
        project = mw._authorize(
            principal=principal, client_ip="1.2.3.4", tool_name="journal_image_probe"
        )
        assert project is None
