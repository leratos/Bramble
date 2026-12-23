"""Shared dependencies of the admin UI request handlers."""

from __future__ import annotations

from dataclasses import dataclass

from starlette.templating import Jinja2Templates

from bramble.admin_audit import AdminAuditLog
from bramble.admin_auth import AdminAuthenticator, LoginRateLimiter, SessionStore
from bramble.admin_config import AdminConfig
from bramble.admin_read_model import AdminReadModel
from bramble.journal_db import JournalDB
from bramble.token_store import TokenStore


@dataclass(frozen=True, slots=True)
class AdminContext:
    """Stored as ``app.state.admin`` by ``create_admin_app``."""

    db: JournalDB
    config: AdminConfig
    authenticator: AdminAuthenticator
    sessions: SessionStore
    login_limiter: LoginRateLimiter
    read_model: AdminReadModel
    token_store: TokenStore
    audit_log: AdminAuditLog
    templates: Jinja2Templates
