"""One entry of :class:`bramble.attachment_ticket_store.AttachmentTicketStore`."""

from __future__ import annotations

from dataclasses import dataclass

from bramble.attachment_ticket import AttachmentTicket


@dataclass(slots=True)
class AttachmentTicketSlot:
    """A ticket plus whether a request currently holds it (``claim``)."""

    ticket: AttachmentTicket
    busy: bool = False
