"""In-memory store for one-time attachment links (Phase 7, decision E2).

Tokens are 32 random bytes from :mod:`secrets`; the store keeps only their
SHA-256, so neither a memory dump of the dict nor a log line of a key reveals
a usable link. A restart drops every open link; that is accepted by the
concept.

Concurrency: route handlers run on the event loop but may hand work to
threads, so every state change goes through one lock. ``claim`` marks a
ticket busy: of two parallel POSTs on the same link exactly one proceeds; the
loser sees the same "not found" as for an invalid link. A failed upload
``release``\\ s the ticket (it stays valid), a successful one ``consume``\\ s it.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from bramble.attachment_ticket import AttachmentTicket, TicketKind

_TOKEN_BYTES = 32


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class _Slot:
    ticket: AttachmentTicket
    busy: bool = False


class AttachmentTicketStore:
    """Issue, look up, claim and consume one-time links.

    Parameters
    ----------
    ttl_seconds:
        Lifetime of a link (concept: 10 minutes).
    clock:
        Monotonic clock; injectable for expiry tests.
    """

    def __init__(
        self,
        ttl_seconds: int = 600,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int):
            raise TypeError("ttl_seconds must be an int")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._ttl = ttl_seconds
        self._clock = clock
        self._slots: dict[str, _Slot] = {}
        self._lock = threading.Lock()

    @property
    def ttl_seconds(self) -> int:
        return self._ttl

    def issue_upload(
        self, *, attachment_id: str, project: str, description: str, role: str
    ) -> str:
        """Create an upload link secret for one reserved attachment id."""

        return self._issue(
            AttachmentTicket(
                kind="upload",
                attachment_id=attachment_id,
                project=project,
                description=description,
                role=role,
                expires_at=self._clock() + self._ttl,
            )
        )

    def issue_download(self, *, attachment_id: str, project: str) -> str:
        """Create a download link secret for one stored attachment."""

        return self._issue(
            AttachmentTicket(
                kind="download",
                attachment_id=attachment_id,
                project=project,
                description="",
                role="",
                expires_at=self._clock() + self._ttl,
            )
        )

    def peek(self, token: str, kind: TicketKind) -> AttachmentTicket | None:
        """Return the ticket if ``token`` is a live link of ``kind``.

        Does not consume or claim it (``GET`` on the upload page).
        """

        with self._lock:
            slot = self._live_slot(token, kind)
            return slot.ticket if slot is not None else None

    def claim(self, token: str, kind: TicketKind) -> AttachmentTicket | None:
        """Mark a live, idle ticket busy and return it; else ``None``."""

        with self._lock:
            slot = self._live_slot(token, kind)
            if slot is None or slot.busy:
                return None
            slot.busy = True
            return slot.ticket

    def release(self, token: str) -> None:
        """Undo a claim after a failed attempt; the link stays usable."""

        with self._lock:
            slot = self._slots.get(_hash(token))
            if slot is not None:
                slot.busy = False

    def consume(self, token: str) -> None:
        """Invalidate the link after a successful use."""

        with self._lock:
            self._slots.pop(_hash(token), None)

    def __len__(self) -> int:
        with self._lock:
            self._prune()
            return len(self._slots)

    # ------------------------------------------------------------------
    def _issue(self, ticket: AttachmentTicket) -> str:
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        with self._lock:
            self._prune()
            self._slots[_hash(token)] = _Slot(ticket)
        return token

    def _live_slot(self, token: str, kind: TicketKind) -> _Slot | None:
        if not isinstance(token, str) or not token:
            return None
        self._prune()
        slot = self._slots.get(_hash(token))
        if slot is None or slot.ticket.kind != kind:
            return None
        if slot.ticket.expires_at <= self._clock():
            return None
        return slot

    def _prune(self) -> None:
        now = self._clock()
        expired = [
            key
            for key, slot in self._slots.items()
            if slot.ticket.expires_at <= now and not slot.busy
        ]
        for key in expired:
            del self._slots[key]
