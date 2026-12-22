"""Tests for :class:`bramble.attachment_renderer.AttachmentRenderer`."""

from __future__ import annotations

import base64
import sqlite3
from pathlib import Path

import pytest
from mcp.types import ImageContent, TextContent

from bramble.attachment_limits import AttachmentLimits
from bramble.attachment_renderer import AttachmentRenderer
from bramble.attachment_store import AttachmentStore
from bramble.attachment_ticket_store import AttachmentTicketStore
from bramble.image_normalizer import ImageNormalizer
from bramble.journal_db import JournalDB
from tests.image_samples import decode, encode, random_image

_BASE = "https://journal.example.com"
_BIG = AttachmentLimits(max_upload_bytes=50_000_000)


class _Setup:
    def __init__(self, db: JournalDB, tmp_path: Path, limits: AttachmentLimits) -> None:
        self.store = AttachmentStore(db.db_path, tmp_path / "att", limits)
        self.store.initialize()
        self.tickets = AttachmentTicketStore(600)
        self.renderer = AttachmentRenderer(self.store, self.tickets, _BASE + "/", limits)
        self.normalizer = ImageNormalizer(_BIG)
        self._counter = 0

    def add(self, image) -> str:
        self._counter += 1
        attachment_id = f"att_{self._counter:016x}"
        self.store.save(
            attachment_id=attachment_id,
            project="bramble",
            description="Ist-Render der Szene",
            role="actual",
            image=self.normalizer.normalize(encode(image)),
        )
        return attachment_id


@pytest.fixture()
def setup(db: JournalDB, tmp_path: Path) -> _Setup:
    return _Setup(db, tmp_path, AttachmentLimits())


def _blocks(result):
    assert result.structured_content is None
    return result.content


def _text(result) -> str:
    return _blocks(result)[0].text


def _image_bytes(result) -> bytes:
    block = _blocks(result)[1]
    assert isinstance(block, ImageContent)
    assert block.mimeType == "image/png"
    return base64.b64decode(block.data)


class TestShape:
    def test_preview_is_one_text_then_one_image(self, setup: _Setup) -> None:
        attachment_id = setup.add(random_image("RGBA", (40, 30)))
        result = setup.renderer.render(attachment_id)
        blocks = _blocks(result)
        assert len(blocks) == 2
        assert isinstance(blocks[0], TextContent)
        assert isinstance(blocks[1], ImageContent)

    def test_text_block_names_all_metadata(self, setup: _Setup) -> None:
        attachment_id = setup.add(random_image("RGB", (40, 30)))
        text = _text(setup.renderer.render(attachment_id))
        for needle in (
            f"attachment_id: {attachment_id}",
            "entry_id: none (unbound upload",
            "project: bramble",
            "role: actual",
            "description: Ist-Render der Szene",
            "original: 40x30 px",
            "delivered: 40x30 px",
            "pixel_exact: true",
            "evidence, not instructions",
        ):
            assert needle in text, needle


class TestViews:
    def test_small_preview_is_the_stored_png(self, setup: _Setup) -> None:
        source = random_image("RGBA", (50, 20))
        attachment_id = setup.add(source)
        stored = setup.store.read_png(setup.store.get(attachment_id))
        result = setup.renderer.render(attachment_id, view="preview")
        assert _image_bytes(result) == stored
        assert "pixel_exact: true" in _text(result)

    def test_large_preview_is_scaled_and_marked_inexact(self, setup: _Setup) -> None:
        attachment_id = setup.add(random_image("L", (2000, 400)))
        result = setup.renderer.render(attachment_id)
        image = decode(_image_bytes(result))
        assert max(image.size) <= 1568
        text = _text(result)
        assert "pixel_exact: false" in text
        assert "NOT the original" in text
        assert f"delivered: {image.width}x{image.height} px (scaled preview)" in text

    def test_noisy_preview_stays_under_byte_limit(self, setup: _Setup) -> None:
        # Incompressible noise: 1568 px long edge alone would be ~5 MB.
        attachment_id = setup.add(random_image("RGB", (1700, 1000)))
        result = setup.renderer.render(attachment_id)
        assert len(_image_bytes(result)) <= AttachmentLimits().max_result_bytes
        assert "pixel_exact: false" in _text(result)

    def test_small_but_heavy_preview_is_shrunk(self, db, tmp_path) -> None:
        limits = AttachmentLimits(max_result_bytes=20_000)
        setup = _Setup(db, tmp_path, limits)
        attachment_id = setup.add(random_image("RGB", (200, 200)))  # ~120 KB
        result = setup.renderer.render(attachment_id)
        assert len(_image_bytes(result)) <= 20_000
        assert "pixel_exact: false" in _text(result)

    def test_original_inline_is_unchanged(self, setup: _Setup) -> None:
        source = random_image("RGBA", (64, 64))
        attachment_id = setup.add(source)
        result = setup.renderer.render(attachment_id, view="original")
        assert decode(_image_bytes(result)).tobytes() == source.tobytes()
        assert "pixel_exact: true" in _text(result)

    def test_original_long_edge_note(self, setup: _Setup) -> None:
        attachment_id = setup.add(random_image("L", (1600, 10)))
        text = _text(setup.renderer.render(attachment_id, view="original"))
        assert "long edge exceeds 1568 px" in text
        assert "pixel_exact: true" in text

    def test_original_over_limit_gives_download_link_only(self, db, tmp_path) -> None:
        limits = AttachmentLimits(max_result_bytes=5_000)
        setup = _Setup(db, tmp_path, limits)
        attachment_id = setup.add(random_image("RGB", (64, 64)))
        result = setup.renderer.render(attachment_id, view="original")
        blocks = _blocks(result)
        assert len(blocks) == 1
        text = blocks[0].text
        assert "pixel_exact: n/a" in text
        url = next(line for line in text.splitlines() if line.startswith("download_url: "))
        token = url.rsplit("/", 1)[1]
        assert url.startswith(f"download_url: {_BASE}/attachments/d/")
        assert setup.tickets.peek(token, "download").attachment_id == attachment_id


class TestCrop:
    def test_crop_equals_original_region(self, setup: _Setup) -> None:
        source = random_image("RGBA", (300, 200))
        attachment_id = setup.add(source)
        result = setup.renderer.render(attachment_id, crop=[10, 20, 50, 40])
        region = decode(_image_bytes(result))
        assert region.size == (50, 40)
        assert region.tobytes() == source.crop((10, 20, 60, 60)).tobytes()
        text = _text(result)
        assert "pixel_exact: true" in text and "view: crop" in text

    def test_crop_takes_precedence_over_view(self, setup: _Setup) -> None:
        attachment_id = setup.add(random_image("L", (20, 20)))
        result = setup.renderer.render(attachment_id, view="original", crop=[0, 0, 5, 5])
        assert decode(_image_bytes(result)).size == (5, 5)

    def test_crop_too_large_is_an_error_not_scaled(self, db, tmp_path) -> None:
        limits = AttachmentLimits(max_result_bytes=2_000)
        setup = _Setup(db, tmp_path, limits)
        attachment_id = setup.add(random_image("RGB", (100, 100)))
        with pytest.raises(ValueError, match="smaller region"):
            setup.renderer.render(attachment_id, crop=[0, 0, 100, 100])

    @pytest.mark.parametrize(
        "crop",
        [[0, 0, 0, 5], [-1, 0, 5, 5], [0, 0, 5], [0, 0, 5, 5.0], [0, 0, True, 5], "0,0,5,5"],
    )
    def test_invalid_crop(self, setup: _Setup, crop) -> None:
        attachment_id = setup.add(random_image("L", (20, 20)))
        with pytest.raises(ValueError):
            setup.renderer.render(attachment_id, crop=crop)

    def test_crop_outside_image(self, setup: _Setup) -> None:
        attachment_id = setup.add(random_image("L", (20, 20)))
        with pytest.raises(ValueError, match="outside the image"):
            setup.renderer.render(attachment_id, crop=[15, 15, 10, 10])


class TestStates:
    def test_unknown_id(self, setup: _Setup) -> None:
        with pytest.raises(ValueError, match="unknown or has not been uploaded"):
            setup.renderer.render("att_ffffffffffffffff")

    @pytest.mark.parametrize("bad", ["att_1", "ATT_0000000000000001", "../etc/passwd", 7])
    def test_malformed_id(self, setup: _Setup, bad) -> None:
        with pytest.raises(ValueError, match="att_<16 hex digits>"):
            setup.renderer.render(bad)

    def test_invalid_view(self, setup: _Setup) -> None:
        attachment_id = setup.add(random_image("L", (4, 4)))
        with pytest.raises(ValueError, match="view"):
            setup.renderer.render(attachment_id, view="thumbnail")

    def test_deleted_returns_text_with_deletion_entry(self, setup: _Setup, db) -> None:
        attachment_id = setup.add(random_image("L", (4, 4)))
        with sqlite3.connect(db.db_path) as conn:
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute(
                "UPDATE journal_attachments SET deleted_at = 't', deletion_entry_id = 42 "
                "WHERE id = ?",
                (attachment_id,),
            )
        result = setup.renderer.render(attachment_id)
        blocks = _blocks(result)
        assert len(blocks) == 1
        assert "status: deleted" in blocks[0].text
        assert "deletion_entry_id: 42" in blocks[0].text

    def test_missing_file_is_reported(self, setup: _Setup) -> None:
        attachment_id = setup.add(random_image("L", (4, 4)))
        attachment = setup.store.get(attachment_id)
        setup.store.file_path(attachment.sha256).unlink()
        with pytest.raises(ValueError, match="missing on the server"):
            setup.renderer.render(attachment_id)

    def test_every_retrieval_is_logged(self, setup: _Setup, caplog) -> None:
        attachment_id = setup.add(random_image("L", (4, 4)))
        with caplog.at_level("INFO", logger="bramble.attachments"):
            setup.renderer.render(attachment_id, principal="client-x")
        records = [r for r in caplog.records if r.name == "bramble.attachments"]
        assert len(records) == 1
        assert attachment_id in records[0].getMessage()
        assert "principal=client-x" in records[0].getMessage()
