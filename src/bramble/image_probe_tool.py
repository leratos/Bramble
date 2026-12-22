"""MCP result builder for the Phase-7.0 ``journal_image_probe`` spike.

:class:`ImageProbeTool` renders an :class:`~bramble.image_probe_card.ImageProbeCard`
and wraps it into a FastMCP :class:`~fastmcp.tools.tool.ToolResult`. The
goal of the spike is to learn, per client, whether the model really *sees*
an image returned from an MCP tool (#1847/#1848). Therefore:

* the result never carries the solution (code, shapes) in any text,
  structured or meta field – only the pixels contain it;
* the solution is logged once per call at ``INFO`` (logger
  ``bramble.image_probe``), so the operator can check the model's answer
  against ``journalctl -u bramble``. The log is the *only* place the
  solution is recorded.

Variants
--------
``plain``       exactly one ``ImageContent`` (image/png), nothing else.
``structured``  the same image plus ``structuredContent`` ``{probe_id, bytes}``
                – reproduces the known Claude Code bug where images are
                dropped when structured content is present.
``medium``      like ``plain`` with a noisy 0.60-0.75 MB card.
``large``       like ``plain`` with a noisy 1.4-1.6 MB card (Claude-app limit).

Imports Pillow (via the card module) and FastMCP types, so it is loaded
lazily by :class:`bramble.journal_mcp_server.JournalMCPServer` only when
the feature flag is on.
"""

from __future__ import annotations

import base64
import logging
from typing import Literal, get_args

from fastmcp.tools.tool import ToolResult
from mcp.types import ImageContent

from bramble.image_probe_card import CardSize, ImageProbeCard
from bramble.probe_answer import ProbeAnswer

logger = logging.getLogger("bramble.image_probe")

ProbeVariant = Literal["plain", "structured", "medium", "large"]
PROBE_VARIANTS: tuple[str, ...] = get_args(ProbeVariant)

_CARD_SIZE: dict[str, CardSize] = {
    "plain": "plain",
    "structured": "plain",
    "medium": "medium",
    "large": "large",
}


class ImageProbeTool:
    """Build the MCP result for one probe call and log its solution."""

    def __init__(self, card: ImageProbeCard | None = None) -> None:
        self._card = card if card is not None else ImageProbeCard()

    def run(self, variant: str = "plain", *, principal: str | None = None) -> ToolResult:
        """Render a card for ``variant`` and return the MCP tool result.

        ``principal`` is the caller's client id (``None`` on stdio / without
        auth); it is only used for the log line.
        """

        size = _CARD_SIZE.get(variant)
        if size is None:
            allowed = ", ".join(PROBE_VARIANTS)
            raise ValueError(f"variant {variant!r} is not allowed; must be one of: {allowed}")

        card = self._card.render(size)
        encoded = base64.b64encode(card.png).decode("ascii")
        self._log(variant, card.answer, len(encoded), principal)

        image = ImageContent(type="image", data=encoded, mimeType="image/png")
        if variant == "structured":
            return ToolResult(
                content=[image],
                structured_content={
                    "probe_id": card.answer.probe_id,
                    "bytes": card.answer.size_bytes,
                },
            )
        return ToolResult(content=[image])

    @staticmethod
    def _log(
        variant: str, answer: ProbeAnswer, base64_bytes: int, principal: str | None
    ) -> None:
        shapes = ",".join(f"{s.color}-{s.kind}@{s.position}" for s in answer.shapes)
        logger.info(
            "image_probe probe_id=%s variant=%s code=%s shapes=%s bytes=%d "
            "base64_bytes=%d width=%d height=%d principal=%s",
            answer.probe_id,
            variant,
            answer.code,
            shapes,
            answer.size_bytes,
            base64_bytes,
            answer.width,
            answer.height,
            principal or "none",
            extra={
                "probe_id": answer.probe_id,
                "variant": variant,
                "code": answer.code,
                "shapes": shapes,
                "bytes": answer.size_bytes,
                "base64_bytes": base64_bytes,
                "width": answer.width,
                "height": answer.height,
                "principal": principal or "none",
            },
        )
