"""CLI entry point for the Bramble MCP server.

Wires the building blocks together:

* :class:`bramble.server_config.ServerConfig` resolves CLI / env /
  default values.
* :func:`bramble.logging_setup.configure_logging` installs the JSON
  log handler on stderr.
* :class:`bramble.journal_db.JournalDB` is opened and initialised.
* For the ``http`` transport, :class:`bramble.auth_validator.AuthValidator`
  and :class:`bramble.rate_limiter.RateLimiter` are built and handed
  to the server so every request is gated by a bearer token and a
  rate limit. ``stdio`` is local and runs without that gate.
* :class:`bramble.journal_mcp_server.JournalMCPServer` is constructed
  with that DB and started on the configured transport.

Invoked via ``python -m bramble`` or the ``bramble-server`` console
script defined in :file:`pyproject.toml`.
"""

from __future__ import annotations

import logging
from typing import Any

from bramble.access_log_redactor import install_access_log_redactor
from bramble.auth_validator import AuthValidator
from bramble.journal_db import JournalDB
from bramble.journal_mcp_server import JournalMCPServer
from bramble.logging_setup import configure_logging
from bramble.rate_limiter import RateLimiter
from bramble.server_config import ServerConfig
from bramble.token_store import load_token_map

logger = logging.getLogger(__name__)


def main() -> None:
    """Resolve configuration, prepare the DB, and start serving."""

    config = ServerConfig.from_sources()
    configure_logging(config.log_level)

    db = JournalDB(config.db_path)
    db.initialize()
    logger.info(
        "bramble-server starting",
        extra={
            "db_path": str(config.db_path),
            "transport": config.transport,
        },
    )

    if config.transport == "stdio":
        if config.enable_attachments:
            # Upload links need the http routes; stdio has none (decision
            # #1876): keep the feature off instead of refusing to start.
            logger.warning(
                "BRAMBLE_ENABLE_ATTACHMENTS is ignored on the stdio transport; "
                "image attachments need the http transport"
            )
        server = JournalMCPServer(db, enable_image_probe=config.enable_image_probe)
        server.run(transport="stdio")
    else:
        # One-time attachment links carry their secret in the URL path; keep
        # it out of uvicorn's access log (both http paths, flag on or off).
        install_access_log_redactor()
        attachment_kwargs = _attachment_kwargs(config)
        db.register_projects(load_token_map(config.tokens_file).keys())
        rate_limiter = RateLimiter(
            per_token_rpm=config.rate_limit_per_token,
            per_ip_rpm=config.rate_limit_per_ip,
        )
        if config.enable_oauth:
            # OAuth mode: the self-hosted Authorization Server protects /mcp
            # and a static-token verifier inside the same MultiAuth keeps the
            # legacy bearer path working (Phase-6 decision D3/D4). The owner
            # gate (Phase 6.6) authenticates the resource owner on /authorize.
            auth_provider, http_middleware, grant_store, allow_write = (
                _build_oauth_stack(config)
            )
            server = JournalMCPServer(
                db,
                auth_provider=auth_provider,
                rate_limiter=rate_limiter,
                http_middleware=http_middleware,
                oauth_grant_store=grant_store,
                oauth_allow_write=allow_write,
                enable_image_probe=config.enable_image_probe,
                **attachment_kwargs,
            )
            logger.info("OAuth authorization server enabled for http transport")
        else:
            auth_validator = AuthValidator(config.tokens_file)
            server = JournalMCPServer(
                db,
                auth_validator=auth_validator,
                rate_limiter=rate_limiter,
                enable_image_probe=config.enable_image_probe,
                **attachment_kwargs,
            )
        if config.enable_image_probe:
            logger.warning(
                "image probe enabled: journal_image_probe is registered "
                "(Phase-7.0 spike; switch BRAMBLE_ENABLE_IMAGE_PROBE off after testing)"
            )
        if config.enable_attachments:
            logger.warning(
                "image attachments enabled: upload links and /attachments/ routes "
                "are active (Phase 7.1; synthetic test images only until 7.4)"
            )
        server.run(transport="http", host=config.host, port=config.port)


def _attachment_kwargs(config: ServerConfig) -> dict[str, Any]:
    """Phase-7 attachment arguments for :class:`JournalMCPServer` (http only)."""

    if not config.enable_attachments:
        return {}
    return {
        "enable_attachments": True,
        "attachments_dir": config.attachments_dir,
        "attachments_public_base_url": config.attachments_public_base_url,
    }


def _build_oauth_stack(config: ServerConfig):
    """Build the Phase-6 OAuth auth provider, http gate middleware and store.

    Returns ``(auth_provider, http_middleware, grant_store)`` where
    ``auth_provider`` is a ``MultiAuth`` (self-hosted AS + static-token
    verifier), ``http_middleware`` is the resource-owner login/consent gate on
    ``/authorize`` (Phase 6.6/6.7), and ``grant_store`` is the ``OAuthStore``
    the MCP-layer middleware consults for owner write grants. OAuth-specific
    modules are imported lazily so the common stdio / static-http paths never
    pull them in.
    ``OAuthConfig.from_env`` raises if the required public base URL is missing,
    and the owner gate raises if the owner secret file is absent — both the
    right fail-fast behaviour once OAuth has been switched on.
    """

    from fastmcp.server.auth.auth import MultiAuth
    from mcp.shared.auth import OAuthClientInformationFull

    from bramble.oauth_config import OAuthConfig
    from bramble.oauth_owner_gate import build_owner_gate
    from bramble.oauth_provider import BrambleOAuthProvider
    from bramble.oauth_store import OAuthStore
    from bramble.static_token_verifier import StaticTokenVerifier

    oauth_config = OAuthConfig.from_env()
    store = OAuthStore(oauth_config.oauth_db_path)
    store.initialize()

    # Seed the optional confidential static fallback client (declared in the
    # secrets env file) so it survives a recreated oauth.db. Idempotent upsert;
    # only runs when a static client is configured (DCR-only otherwise).
    if oauth_config.has_static_client:
        store.save_client(
            OAuthClientInformationFull(
                client_id=oauth_config.static_client_id,
                client_secret=oauth_config.static_client_secret,
                redirect_uris=list(oauth_config.static_client_redirect_uris),
                scope=" ".join(oauth_config.scopes),
                grant_types=["authorization_code", "refresh_token"],
                token_endpoint_auth_method="client_secret_post",
            )
        )
        logger.info(
            "seeded static oauth client", extra={"client_id": oauth_config.static_client_id}
        )

    provider = BrambleOAuthProvider(store=store, config=oauth_config)
    # The static-token verifier is only the backwards-compatibility path. On a
    # DCR-only deployment there may be no tokens file, and AuthValidator would
    # raise FileNotFoundError; skip the verifier in that case so OAuth-only
    # deployments start (load_token_map already tolerates the absence).
    verifiers = []
    if config.tokens_file.exists():
        verifiers.append(StaticTokenVerifier(AuthValidator(config.tokens_file)))
    else:
        logger.info(
            "no tokens file at %s; running OAuth-only (no static verifier)",
            config.tokens_file,
        )
    logger.info(
        "oauth config",
        extra={
            "public_base_url": oauth_config.public_base_url,
            "oauth_db_path": str(oauth_config.oauth_db_path),
            "enable_dcr": oauth_config.enable_dcr,
            "has_static_client": oauth_config.has_static_client,
        },
    )
    auth_provider = MultiAuth(
        server=provider,
        verifiers=verifiers,
        base_url=oauth_config.public_base_url,
    )
    owner_gate = build_owner_gate(oauth_config, store)
    return auth_provider, [owner_gate], store, oauth_config.allow_oauth_write


if __name__ == "__main__":
    main()
