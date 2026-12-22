"""Tests for :class:`bramble.attachment_limits.AttachmentLimits` (concept E5)."""

from __future__ import annotations

import pytest

from bramble.attachment_limits import AttachmentLimits


def test_defaults_match_decision_e5() -> None:
    limits = AttachmentLimits()
    assert limits.max_upload_bytes == 5_000_000
    assert limits.max_pixels == 16_000_000
    assert limits.max_stored_bytes == 25_000_000
    assert limits.max_per_entry == 5
    assert limits.project_quota_bytes == 500_000_000
    assert limits.max_result_bytes == 1_450_000
    assert limits.preview_long_edge == 1568
    assert limits.unbound_ttl_seconds == 24 * 3600
    assert limits.ticket_ttl_seconds == 600
    assert limits.max_description_chars == 500


def test_result_limit_is_below_the_proven_maximum() -> None:
    # 7.0 proved 1,479,423 B PNG on every client path (#1868).
    assert AttachmentLimits().max_result_bytes < 1_479_423


def test_request_limit_allows_multipart_overhead() -> None:
    limits = AttachmentLimits(max_upload_bytes=1000)
    assert limits.max_request_bytes == 1000 + 64 * 1024


@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_rejected(value: int) -> None:
    with pytest.raises(ValueError, match="max_pixels"):
        AttachmentLimits(max_pixels=value)


@pytest.mark.parametrize("value", [1.5, "10", True])
def test_non_int_rejected(value) -> None:
    with pytest.raises(TypeError):
        AttachmentLimits(max_upload_bytes=value)
