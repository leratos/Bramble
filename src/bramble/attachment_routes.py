"""HTTP routes for one-time attachment links (Phase 7, decision E2).

========================  ==============================================
``GET  /attachments/u/x``  upload page; does **not** consume the link
``POST /attachments/u/x``  multipart upload; consumes the link on success
``GET  /attachments/d/x``  one-time download of the original PNG
========================  ==============================================

FastMCP ``custom_route`` handlers run **without** the MCP auth layer
(verified for FastMCP 3.2.4), so the link secret is the only credential.
These handlers therefore apply the per-IP rate limit themselves and treat an
invalid, expired, busy or used link identically (same 404). They never emit
an ``auth_failed`` event: Fail2Ban would lock the owner out after a few old
links. The link secret is never logged; the uvicorn access log is redacted
separately (:class:`bramble.access_log_redactor.AccessLogRedactor`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, Response

from bramble.attachment_limits import AttachmentLimits
from bramble.attachment_store import AttachmentStore
from bramble.attachment_ticket import AttachmentTicket
from bramble.attachment_ticket_store import AttachmentTicketStore
from bramble.image_normalizer import ImageNormalizer
from bramble.image_rejected import ImageRejected

logger = logging.getLogger("bramble.attachments")

UPLOAD_ROUTE = "/attachments/u/{ticket}"
DOWNLOAD_ROUTE = "/attachments/d/{ticket}"
UPLOAD_PATH = "/attachments/u/"

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates" / "attachments"

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    # No scripts at all; inline <style> only; the form posts back to itself.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
}

_NOT_FOUND = "This link is invalid, expired or already used."


def build_attachment_templates() -> Environment:
    """Jinja2 environment for the upload pages, autoescaping on.

    The description shown on the page was chosen by a model, so it is
    untrusted text.
    """

    return Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape(["html"]),
    )


class AttachmentRoutes:
    """Request handlers for upload page, upload and download.

    Parameters
    ----------
    store, tickets, normalizer:
        The attachment building blocks.
    limits:
        Request and file size bounds.
    rate_limiter:
        Object with ``allow_ip(ip) -> bool`` (the server's
        :class:`~bramble.rate_limiter.RateLimiter`); ``None`` disables it
        (in-process tests).
    client_ip:
        Resolves the real client IP of a request (proxy-aware).
    """

    def __init__(
        self,
        *,
        store: AttachmentStore,
        tickets: AttachmentTicketStore,
        normalizer: ImageNormalizer,
        limits: AttachmentLimits | None = None,
        rate_limiter: Any = None,
        client_ip: Callable[[Request], str] | None = None,
        templates: Environment | None = None,
    ) -> None:
        self._store = store
        self._tickets = tickets
        self._normalizer = normalizer
        self._limits = limits if limits is not None else AttachmentLimits()
        self._rate_limiter = rate_limiter
        self._client_ip = client_ip if client_ip is not None else _peer_ip
        self._templates = templates if templates is not None else build_attachment_templates()

    def register(self, app: Any) -> None:
        """Mount the routes on a FastMCP app (``custom_route``)."""

        app.custom_route(UPLOAD_ROUTE, methods=["GET", "POST"], include_in_schema=False)(
            self.upload
        )
        app.custom_route(DOWNLOAD_ROUTE, methods=["GET"], include_in_schema=False)(
            self.download
        )

    # ------------------------------------------------------------------
    # Handlers
    # ------------------------------------------------------------------
    async def upload(self, request: Request) -> Response:
        if not self._allowed(request):
            return self._message(request, 429, "Too many requests; slow down.")
        token = request.path_params.get("ticket", "")
        if request.method in ("GET", "HEAD"):
            ticket = self._tickets.peek(token, "upload")
            if ticket is None:
                return self._message(request, 404, _NOT_FOUND)
            return self._upload_page(ticket)
        return await self._handle_post(request, token)

    async def download(self, request: Request) -> Response:
        if not self._allowed(request):
            return self._message(request, 429, "Too many requests; slow down.")
        if request.method != "GET":
            # Starlette answers HEAD on GET routes implicitly. A link checker
            # or chat preview sending HEAD must not use up the one-time link.
            return _secure(
                PlainTextResponse(
                    "error: use GET to download.\n",
                    status_code=405,
                    headers={"Allow": "GET"},
                )
            )
        token = request.path_params.get("ticket", "")
        ticket = self._tickets.claim(token, "download")
        if ticket is None:
            return self._message(request, 404, _NOT_FOUND)
        consumed = False
        try:
            attachment = await asyncio.to_thread(self._store.get, ticket.attachment_id)
            if attachment is None or attachment.is_deleted:
                self._tickets.consume(token)
                consumed = True
                return self._message(request, 404, _NOT_FOUND)
            try:
                png = await asyncio.to_thread(self._store.read_png, attachment)
            except FileNotFoundError:
                return self._message(request, 404, "The image file is missing on the server.")
            self._tickets.consume(token)
            consumed = True
            logger.info(
                "attachment downloaded id=%s project=%s",
                attachment.id,
                attachment.project,
                extra={"attachment_id": attachment.id, "project": attachment.project},
            )
            response = Response(
                content=png,
                media_type="image/png",
                headers={
                    "Content-Disposition": f'attachment; filename="{attachment.id}.png"'
                },
            )
            return _secure(response)
        finally:
            if not consumed:
                self._tickets.release(token)

    # ------------------------------------------------------------------
    # Upload POST
    # ------------------------------------------------------------------
    async def _handle_post(self, request: Request, token: str) -> Response:
        content_type = request.headers.get("content-type", "")
        if not content_type.lower().startswith("multipart/form-data"):
            return self._message(
                request, 400, "Send the image as multipart/form-data in the field 'file'."
            )
        declared = request.headers.get("content-length")
        if declared is not None:
            try:
                declared_bytes = int(declared)
            except ValueError:
                return self._message(request, 400, "Invalid Content-Length header.")
            if declared_bytes > self._limits.max_request_bytes:
                return self._too_large(request)

        ticket = self._tickets.claim(token, "upload")
        if ticket is None:
            return self._message(request, 404, _NOT_FOUND)

        consumed = False
        try:
            response, consumed = await self._process_upload(request, ticket)
            if consumed:
                self._tickets.consume(token)
            return response
        except Exception:
            logger.exception("attachment upload failed unexpectedly")
            return self._message(request, 500, "The upload failed on the server.")
        finally:
            if not consumed:
                self._tickets.release(token)

    async def _process_upload(
        self, request: Request, ticket: AttachmentTicket
    ) -> tuple[Response, bool]:
        """Return ``(response, consume_ticket)`` for one claimed upload."""

        body = await _read_limited(request, self._limits.max_request_bytes)
        if body is None:
            return self._too_large(request), False
        data = await self._extract_file(request, body)
        if isinstance(data, Response):
            return data, False

        try:
            image = await asyncio.to_thread(self._normalizer.normalize, data)
        except ImageRejected as exc:
            logger.info(
                "attachment upload rejected id=%s reason=%s", ticket.attachment_id, exc
            )
            return self._message(request, 400, f"Image rejected: {exc}"), False

        try:
            attachment = await asyncio.to_thread(
                self._store.save,
                attachment_id=ticket.attachment_id,
                project=ticket.project,
                description=ticket.description,
                role=ticket.role,
                image=image,
            )
        except ImageRejected as exc:
            return self._message(request, 400, f"Image rejected: {exc}"), False
        except ValueError:
            # The reserved id is already stored: the link has done its job.
            return self._message(request, 404, _NOT_FOUND), True

        logger.info(
            "attachment uploaded id=%s project=%s bytes=%d size=%dx%d mode=%s",
            attachment.id,
            attachment.project,
            attachment.stored_bytes,
            attachment.width,
            attachment.height,
            attachment.mode,
            extra={"attachment_id": attachment.id, "project": attachment.project},
        )
        details = [
            f"attachment_id: {attachment.id}",
            f"project: {attachment.project}",
            f"size: {attachment.width}x{attachment.height} px ({attachment.mode})",
            f"stored_bytes: {attachment.stored_bytes}",
            f"sha256: {attachment.sha256}",
            f"color_profile_dropped: {str(attachment.color_profile_dropped).lower()}",
        ]
        return self._message(request, 200, "Upload stored.", details), True

    async def _extract_file(self, request: Request, body: bytes) -> bytes | Response:
        parser = MultiPartParser(
            request.headers, _replay(body), max_files=1, max_fields=10
        )
        try:
            form = await parser.parse()
        except MultiPartException:
            return self._message(request, 400, "The multipart body could not be read.")
        try:
            upload = form.get("file")
            if not isinstance(upload, UploadFile):
                return self._message(
                    request, 400, "No file found; send it in the form field 'file'."
                )
            return await upload.read()
        finally:
            await form.close()

    # ------------------------------------------------------------------
    # Responses
    # ------------------------------------------------------------------
    def _allowed(self, request: Request) -> bool:
        if self._rate_limiter is None:
            return True
        return bool(self._rate_limiter.allow_ip(self._client_ip(request)))

    def _upload_page(self, ticket: AttachmentTicket) -> Response:
        html = self._templates.get_template("upload.html").render(
            project=ticket.project,
            role=ticket.role,
            description=ticket.description,
            max_mb=self._limits.max_upload_bytes / 1_000_000,
            ttl_minutes=self._tickets.ttl_seconds // 60,
        )
        return _secure(HTMLResponse(html))

    def _too_large(self, request: Request) -> Response:
        return self._message(
            request,
            413,
            f"The upload is too large; at most {self._limits.max_upload_bytes} bytes.",
        )

    def _message(
        self,
        request: Request,
        status: int,
        message: str,
        details: list[str] | None = None,
    ) -> Response:
        details = details or []
        if "text/html" in request.headers.get("accept", ""):
            html = self._templates.get_template("result.html").render(
                ok=status == 200, message=message, details=details
            )
            return _secure(HTMLResponse(html, status_code=status))
        prefix = "ok" if status == 200 else "error"
        text = "\n".join([f"{prefix}: {message}", *details]) + "\n"
        return _secure(PlainTextResponse(text, status_code=status))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _secure(response: Response) -> Response:
    for name, value in SECURITY_HEADERS.items():
        response.headers[name] = value
    return response


def _peer_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def _read_limited(request: Request, limit: int) -> bytes | None:
    """Read the body, counting bytes; ``None`` once ``limit`` is exceeded.

    Counting while reading covers bodies without (or with a lying)
    ``Content-Length``, e.g. chunked transfer encoding.
    """

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


async def _replay(body: bytes) -> AsyncIterator[bytes]:
    yield body
