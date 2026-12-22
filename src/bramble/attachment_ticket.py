"""Value type for a one-time upload or download link (Phase 7, decision E2)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

TicketKind = Literal["upload", "download"]


@dataclass(frozen=True, slots=True)
class AttachmentTicket:
    """What a one-time link allows.

    An *upload* ticket allows exactly one successful upload of one image
    into ``project`` under the reserved ``attachment_id``, with the
    description and role fixed when the link was issued. A *download*
    ticket allows one download of the original PNG of ``attachment_id``
    (``project``, ``description`` and ``role`` are informational there).

    ``expires_at`` is on the ticket store's monotonic clock. The secret
    token itself is never part of the ticket: the store keys tickets by the
    token's hash only.
    """

    kind: TicketKind
    attachment_id: str
    project: str
    description: str
    role: str
    expires_at: float
