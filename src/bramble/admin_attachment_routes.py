"""Admin UI routes for image attachments: overview, image, deletion (Phase 7.3).

Independent of the MCP server's feature flag, and free of Pillow: stored
files are already normalised PNGs and are only passed through.
"""

from __future__ import annotations

import logging
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from bramble.admin_attachment_read_model import STATES, AdminAttachmentReadModel
from bramble.admin_auth import AdminSession
from bramble.admin_i18n import make_translator
from bramble.admin_web import (
    PROJECT_RE,
    admin_context,
    audit,
    client_ip,
    csrf_is_valid,
    current_session,
    login_redirect,
    project_rows,
    read_urlencoded_form,
    render,
)
from bramble.attachment import ATTACHMENT_ID_RE, Attachment
from bramble.attachment_deleter import AUDIT_ACTION, MAX_REASON_CHARS, AttachmentDeleter
from bramble.attachment_deletion import FILE_OUTCOMES
from bramble.attachment_deletion_refused import AttachmentDeletionRefused
from bramble.attachment_store import AttachmentStore

logger = logging.getLogger(__name__)

_REFUSAL_STATUS = {
    "reason_missing": 400,
    "reason_too_long": 400,
    "already_deleted": 409,
    "state_changed": 409,
    "directory_missing": 500,
    "file_error": 500,
    "database_error": 500,
}


class AdminAttachmentRoutes:
    """Handlers for ``/attachments/...`` and ``/projects/{project}/attachments``."""

    def __init__(
        self,
        store: AttachmentStore,
        read_model: AdminAttachmentReadModel,
        deleter: AttachmentDeleter,
        language: str,
    ) -> None:
        self._store = store
        self._read_model = read_model
        self._deleter = deleter
        self._t = make_translator(language)

    def routes(self) -> list[Route]:
        return [
            Route(
                "/projects/{project:str}/attachments",
                self.overview,
                methods=["GET"],
                name="project_attachments",
            ),
            Route(
                "/attachments/{attachment_id:str}",
                self.image,
                methods=["GET"],
                name="attachment_image",
            ),
            Route(
                "/attachments/{attachment_id:str}/delete",
                self.delete_form,
                methods=["GET"],
                name="attachment_delete",
            ),
            Route(
                "/attachments/{attachment_id:str}/delete",
                self.delete_submit,
                methods=["POST"],
                name="attachment_delete_submit",
            ),
        ]

    # ------------------------------------------------------------------
    # Show
    # ------------------------------------------------------------------
    async def overview(self, request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return login_redirect(request)
        project = request.path_params["project"]
        if not PROJECT_RE.fullmatch(project):
            return PlainTextResponse("unknown project", status_code=404)

        page = await run_in_threadpool(
            self._read_model.page,
            project,
            state=request.query_params.get("state", "all"),
            page=_page_number(request.query_params.get("page")),
        )
        projects = admin_context(request).read_model.projects()
        notice = _deletion_notice(request)
        # An upload alone does not register a project, so images count too -
        # and so does having just deleted the last one.
        known = project in {item.name for item in projects}
        if not known and not page.counts["all"] and notice is None:
            return PlainTextResponse("unknown project", status_code=404)
        return render(
            request,
            "attachments.html",
            {
                "actor": session.actor,
                "projects": project_rows(projects),
                "active_project": project,
                "csrf_token": session.csrf_token,
                "project": project,
                "page": page,
                "states": STATES,
                "notice": notice,
            },
        )

    async def image(self, request: Request) -> Response:
        if current_session(request) is None:
            return login_redirect(request)
        attachment = await self._find(request)
        if attachment is None:
            return self._not_found()
        if attachment.is_deleted:
            return PlainTextResponse(
                f"{self._t('att_error_already_deleted')} "
                f"{self._t('att_see_entry')} #{attachment.deletion_entry_id}",
                status_code=404,
            )
        try:
            png = await run_in_threadpool(self._store.read_png, attachment)
        except FileNotFoundError:
            return PlainTextResponse(self._t("att_file_missing"), status_code=404)
        except OSError:
            logger.exception("attachment file of %s could not be read", attachment.id)
            return PlainTextResponse(self._t("att_file_unreadable"), status_code=500)
        return Response(
            png,
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "Content-Disposition": f'inline; filename="{attachment.id}.png"',
            },
        )

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------
    async def delete_form(self, request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return login_redirect(request)
        attachment = await self._find(request)
        if attachment is None:
            return self._not_found()
        if attachment.is_deleted:
            return await self._confirm_page(
                request, session, attachment, error="already_deleted", status_code=409
            )
        return await self._confirm_page(request, session, attachment)

    async def delete_submit(self, request: Request) -> Response:
        session = current_session(request)
        if session is None:
            return login_redirect(request)
        attachment_id = request.path_params["attachment_id"]
        if not ATTACHMENT_ID_RE.fullmatch(attachment_id):
            return self._not_found()
        form = await read_urlencoded_form(request)
        if not csrf_is_valid(session, form):
            audit(
                request,
                session,
                action="csrf.denied",
                target_type="attachment",
                target=attachment_id,
                result="denied",
            )
            return PlainTextResponse("forbidden", status_code=403)

        reason = form.get("reason", "")
        try:
            deletion = await run_in_threadpool(
                self._deleter.delete,
                attachment_id,
                expected_state=form.get("state", ""),
                reason=reason,
                actor=session.actor,
                client_ip=client_ip(request),
            )
        except AttachmentDeletionRefused as exc:
            audit(
                request,
                session,
                action=AUDIT_ACTION,
                target_type="attachment",
                target=attachment_id,
                result="denied",
                details={"code": exc.code, "reason": reason.strip()[:MAX_REASON_CHARS]},
            )
            # Read again: the page must show the current state.
            attachment = await self._find(request)
            if attachment is None:
                return self._not_found()
            return await self._confirm_page(
                request,
                session,
                attachment,
                error=exc.code,
                reason=reason,
                status_code=_REFUSAL_STATUS.get(exc.code, 500),
            )

        query = {"deleted": deletion.attachment.id, "file": deletion.file}
        if deletion.deletion_entry_id is not None:
            query["entry"] = str(deletion.deletion_entry_id)
        url = request.url_for("project_attachments", project=deletion.attachment.project)
        return RedirectResponse(url=f"{url.path}?{urlencode(query)}", status_code=303)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _find(self, request: Request) -> Attachment | None:
        attachment_id = request.path_params["attachment_id"]
        if not ATTACHMENT_ID_RE.fullmatch(attachment_id):
            return None
        return await run_in_threadpool(self._store.get, attachment_id)

    def _not_found(self) -> Response:
        return PlainTextResponse(self._t("att_error_not_found"), status_code=404)

    async def _confirm_page(
        self,
        request: Request,
        session: AdminSession,
        attachment: Attachment,
        *,
        error: str | None = None,
        reason: str = "",
        status_code: int = 200,
    ) -> Response:
        return render(
            request,
            "attachment_delete.html",
            {
                "actor": session.actor,
                "projects": project_rows(admin_context(request).read_model.projects()),
                "active_project": attachment.project,
                "csrf_token": session.csrf_token,
                "attachment": attachment,
                "sharing": await run_in_threadpool(
                    self._read_model.sharing_file, attachment
                ),
                "file_status": await run_in_threadpool(
                    self._store.file_status, attachment
                ),
                "error": error,
                "reason": reason,
                "reason_max": MAX_REASON_CHARS,
            },
            status_code=status_code,
        )


def _page_number(value: str | None) -> int:
    # Bounded: SQLite integers have 64 bits, and int() refuses huge strings.
    if value is None or not value.isascii() or not value.isdigit() or len(value) > 9:
        return 1
    return int(value)


def _deletion_notice(request: Request) -> dict[str, str | None] | None:
    """The result shown after the redirect; anything unexpected is ignored."""

    attachment_id = request.query_params.get("deleted", "")
    outcome = request.query_params.get("file", "")
    if not ATTACHMENT_ID_RE.fullmatch(attachment_id) or outcome not in FILE_OUTCOMES:
        return None
    entry_id = request.query_params.get("entry", "")
    valid_entry = entry_id.isascii() and entry_id.isdigit()
    return {
        "id": attachment_id,
        "file": outcome,
        "entry": entry_id if valid_entry else None,
    }
