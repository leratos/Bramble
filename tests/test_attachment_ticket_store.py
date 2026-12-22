"""Tests for :class:`bramble.attachment_ticket_store.AttachmentTicketStore`."""

from __future__ import annotations

import hashlib
import threading

import pytest

from bramble.attachment_ticket_store import AttachmentTicketStore


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def clock() -> _Clock:
    return _Clock()


@pytest.fixture()
def tickets(clock: _Clock) -> AttachmentTicketStore:
    return AttachmentTicketStore(600, clock=clock)


def _upload(tickets: AttachmentTicketStore) -> str:
    return tickets.issue_upload(
        attachment_id="att_0000000000000001",
        project="bramble",
        description="desc",
        role="actual",
    )


class TestIssue:
    def test_token_is_long_and_random(self, tickets) -> None:
        tokens = {_upload(tickets) for _ in range(20)}
        assert len(tokens) == 20
        assert all(len(t) >= 43 for t in tokens)  # 32 bytes, urlsafe base64

    def test_only_the_hash_is_kept(self, tickets) -> None:
        token = _upload(tickets)
        keys = list(tickets._slots)
        assert token not in keys
        assert keys == [hashlib.sha256(token.encode()).hexdigest()]

    def test_peek_returns_ticket_fields(self, tickets) -> None:
        ticket = tickets.peek(_upload(tickets), "upload")
        assert ticket.attachment_id == "att_0000000000000001"
        assert (ticket.project, ticket.description, ticket.role) == ("bramble", "desc", "actual")

    def test_invalid_ttl(self) -> None:
        with pytest.raises(ValueError):
            AttachmentTicketStore(0)
        with pytest.raises(TypeError):
            AttachmentTicketStore(True)


class TestLifecycle:
    def test_peek_does_not_consume(self, tickets) -> None:
        token = _upload(tickets)
        assert tickets.peek(token, "upload") is not None
        assert tickets.peek(token, "upload") is not None
        assert tickets.claim(token, "upload") is not None

    def test_consume_invalidates(self, tickets) -> None:
        token = _upload(tickets)
        assert tickets.claim(token, "upload") is not None
        tickets.consume(token)
        assert tickets.peek(token, "upload") is None
        assert tickets.claim(token, "upload") is None

    def test_release_keeps_it_valid(self, tickets) -> None:
        token = _upload(tickets)
        assert tickets.claim(token, "upload") is not None
        tickets.release(token)
        assert tickets.claim(token, "upload") is not None

    def test_busy_ticket_cannot_be_claimed_twice(self, tickets) -> None:
        token = _upload(tickets)
        assert tickets.claim(token, "upload") is not None
        assert tickets.claim(token, "upload") is None

    def test_expiry(self, tickets, clock) -> None:
        token = _upload(tickets)
        clock.now += 599
        assert tickets.peek(token, "upload") is not None
        clock.now += 1
        assert tickets.peek(token, "upload") is None
        assert tickets.claim(token, "upload") is None
        assert len(tickets) == 0

    def test_busy_expired_ticket_is_invalid(self, tickets, clock) -> None:
        token = _upload(tickets)
        assert tickets.claim(token, "upload") is not None
        tickets.release(token)
        clock.now += 601
        assert tickets.claim(token, "upload") is None

    def test_kind_must_match(self, tickets) -> None:
        upload = _upload(tickets)
        download = tickets.issue_download(attachment_id="att_0000000000000001", project="p")
        assert tickets.peek(upload, "download") is None
        assert tickets.claim(upload, "download") is None
        assert tickets.peek(download, "upload") is None
        assert tickets.claim(download, "download") is not None

    @pytest.mark.parametrize("token", ["", "unknown", None, 5])
    def test_unknown_tokens(self, tickets, token) -> None:
        assert tickets.peek(token, "upload") is None
        assert tickets.claim(token, "upload") is None

    def test_parallel_claims_exactly_one_wins(self, tickets) -> None:
        token = _upload(tickets)
        results: list[bool] = []
        barrier = threading.Barrier(8)

        def run() -> None:
            barrier.wait()
            results.append(tickets.claim(token, "upload") is not None)

        threads = [threading.Thread(target=run) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert results.count(True) == 1
