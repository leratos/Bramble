"""Request helpers shared by the admin UI route modules.

Session lookup, CSRF check, audit logging, form parsing and rendering. Split
out of ``admin_app.py`` so further route modules can use them without
importing the app factory (circular import).
"""

from __future__ import annotations

import re
import secrets
from urllib.parse import parse_qs, quote

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from bramble.admin_auth import SESSION_COOKIE_NAME, AdminSession
from bramble.admin_context import AdminContext
from bramble.project_summary import ProjectSummary

PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_MAX_FORM_BYTES = 64 * 1024


def admin_context(request: Request) -> AdminContext:
    return request.app.state.admin


def current_session(request: Request) -> AdminSession | None:
    ctx = admin_context(request)
    return ctx.sessions.get(request.cookies.get(SESSION_COOKIE_NAME))


def login_redirect(request: Request) -> RedirectResponse:
    next_url = safe_next(str(request.url.path))
    if request.url.query:
        next_url = safe_next(f"{next_url}?{request.url.query}")
    return RedirectResponse(
        url=f"/login?next={quote(next_url, safe='/')}",
        status_code=303,
    )


def render(
    request: Request,
    template_name: str,
    context: dict[str, object],
    *,
    status_code: int = 200,
) -> Response:
    return admin_context(request).templates.TemplateResponse(
        request,
        template_name,
        context,
        status_code=status_code,
    )


def csrf_is_valid(session: AdminSession, form: dict[str, str]) -> bool:
    # Compare bytes: compare_digest raises TypeError for non-ASCII strings.
    token = form.get("csrf_token", "").encode("utf-8", "replace")
    return secrets.compare_digest(token, session.csrf_token.encode("utf-8"))


def audit(
    request: Request,
    session: AdminSession,
    *,
    action: str,
    target_type: str,
    target: str | None,
    result: str,
    details: dict[str, object] | None = None,
) -> None:
    admin_context(request).audit_log.append(
        actor=session.actor,
        action=action,
        target_type=target_type,
        target=target,
        result=result,
        client_ip=client_ip(request),
        details=details,
    )


async def read_urlencoded_form(request: Request) -> dict[str, str]:
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) > _MAX_FORM_BYTES:
                return {}
        except ValueError:
            return {}
    body = await request.body()
    if len(body) > _MAX_FORM_BYTES:
        return {}
    try:
        decoded = body.decode("utf-8")
    except UnicodeDecodeError:
        return {}
    parsed = parse_qs(decoded, keep_blank_values=True)
    return {key: values[0] if values else "" for key, values in parsed.items()}


def client_ip(request: Request) -> str:
    if request.client is None or not request.client.host:
        return "unknown"
    return request.client.host


def safe_next(value: str | None) -> str:
    if not value or not value.startswith("/") or value.startswith("//"):
        return "/"
    if "\r" in value or "\n" in value:
        return "/"
    return value


def project_rows(projects: list[ProjectSummary]) -> list[dict[str, object]]:
    return [
        {
            "name": project.name,
            "entry_count": project.entry_count,
            "last_timestamp": project.last_timestamp,
        }
        for project in projects
    ]
