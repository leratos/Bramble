"""Keep one-time attachment link secrets out of the uvicorn access log.

The link secret is part of the URL path (``/attachments/u/<secret>``).
uvicorn's access logger writes the full path to stderr -> journald on every
request, which would put live upload links into the system log. nginx is
told not to log the location (``access_log off``), but the backend log is a
second copy. :class:`AccessLogRedactor` replaces the secret with
``<redacted>`` before any handler sees the record.

Installed by :mod:`bramble.__main__` on the ``uvicorn.access`` logger for the
http transport. uvicorn's own ``dictConfig`` keeps existing logger filters,
so the filter survives the server start (covered by a test).
"""

from __future__ import annotations

import logging
import re

ACCESS_LOGGER_NAME = "uvicorn.access"
_SECRET_IN_PATH = re.compile(r"(/attachments/[ud]/)[^\s?\"#/]+")
_REPLACEMENT = r"\1<redacted>"


def redact(text: str) -> str:
    """Return ``text`` with attachment link secrets replaced."""

    return _SECRET_IN_PATH.sub(_REPLACEMENT, text)


class AccessLogRedactor(logging.Filter):
    """Logging filter that redacts attachment link secrets in a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact(arg) if isinstance(arg, str) else arg for arg in record.args
            )
        elif isinstance(record.args, dict):
            record.args = {
                key: redact(value) if isinstance(value, str) else value
                for key, value in record.args.items()
            }
        return True


def install_access_log_redactor(logger_name: str = ACCESS_LOGGER_NAME) -> AccessLogRedactor:
    """Attach one :class:`AccessLogRedactor` to ``logger_name`` (idempotent)."""

    target = logging.getLogger(logger_name)
    for existing in target.filters:
        if isinstance(existing, AccessLogRedactor):
            return existing
    redactor = AccessLogRedactor()
    target.addFilter(redactor)
    return redactor
