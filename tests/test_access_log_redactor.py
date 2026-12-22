"""Tests for :mod:`bramble.access_log_redactor`.

The uvicorn access log would otherwise write live one-time upload links
(``/attachments/u/<secret>``) to journald.
"""

from __future__ import annotations

import logging

import pytest
import uvicorn

from bramble.access_log_redactor import (
    ACCESS_LOGGER_NAME,
    AccessLogRedactor,
    install_access_log_redactor,
    redact,
)

_SECRET = "8XpU5Iepvr7USZViE97MAftf52fkzYQA4XPqfS2imj4"


def _uvicorn_record(path: str) -> logging.LogRecord:
    # Same shape as uvicorn's httptools/h11 access log call.
    return logging.LogRecord(
        ACCESS_LOGGER_NAME,
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5000", "GET", path, "1.1", 200),
        None,
    )


@pytest.fixture()
def clean_access_logger():
    target = logging.getLogger(ACCESS_LOGGER_NAME)
    before = list(target.filters)
    for existing in before:
        target.removeFilter(existing)
    yield target
    for existing in list(target.filters):
        target.removeFilter(existing)
    for existing in before:
        target.addFilter(existing)


class TestRedact:
    @pytest.mark.parametrize("kind", ["u", "d"])
    def test_secret_is_replaced(self, kind: str) -> None:
        assert redact(f"/attachments/{kind}/{_SECRET}") == f"/attachments/{kind}/<redacted>"

    def test_query_string_and_rest_survive(self) -> None:
        assert redact(f"/attachments/u/{_SECRET}?x=1 HTTP") == "/attachments/u/<redacted>?x=1 HTTP"

    @pytest.mark.parametrize("path", ["/mcp", "/authorize?x=y", "/attachments/", "/a/u/x"])
    def test_other_paths_unchanged(self, path: str) -> None:
        assert redact(path) == path


class TestFilter:
    def test_uvicorn_record_is_redacted(self) -> None:
        record = _uvicorn_record(f"/attachments/u/{_SECRET}")
        assert AccessLogRedactor().filter(record) is True
        assert _SECRET not in record.getMessage()
        assert "/attachments/u/<redacted>" in record.getMessage()

    def test_dict_args_and_msg(self) -> None:
        record = logging.LogRecord(
            "x", logging.INFO, __file__, 1, f"msg /attachments/d/{_SECRET}", None, None
        )
        record.args = {"path": f"/attachments/u/{_SECRET}"}
        AccessLogRedactor().filter(record)
        assert _SECRET not in record.msg
        assert _SECRET not in record.args["path"]

    def test_install_is_idempotent(self, clean_access_logger) -> None:
        first = install_access_log_redactor()
        second = install_access_log_redactor()
        assert first is second
        assert [f for f in clean_access_logger.filters if isinstance(f, AccessLogRedactor)] == [
            first
        ]

    def test_filter_survives_uvicorn_logging_setup(
        self, clean_access_logger, capsys
    ) -> None:
        # uvicorn runs logging.config.dictConfig on start (its access logger
        # then writes to stdout and no longer propagates); existing logger
        # filters must survive that, or the redaction silently disappears.
        install_access_log_redactor()
        uvicorn.Config(app=lambda *a: None, log_level="info").configure_logging()
        assert any(isinstance(f, AccessLogRedactor) for f in clean_access_logger.filters)

        clean_access_logger.info(
            '%s - "%s %s HTTP/%s" %d',
            "1.2.3.4:5000",
            "POST",
            f"/attachments/u/{_SECRET}",
            "1.1",
            200,
        )
        out = capsys.readouterr()
        written = out.out + out.err
        assert "/attachments/u/<redacted>" in written
        assert _SECRET not in written
