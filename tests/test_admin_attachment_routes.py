"""HTTP tests for the admin attachment routes (Phase 7.3)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from bramble.admin_app import create_admin_app
from bramble.admin_audit import AdminAuditLog
from bramble.admin_auth import SessionStore
from bramble.admin_config import AdminConfig
from bramble.attachment_store import AttachmentStore
from bramble.image_normalizer import ImageNormalizer
from bramble.journal_db import JournalDB
from bramble.journal_entry import JournalEntry, JournalStatus
from tests.image_samples import encode, random_image

_UNKNOWN = "att_ffffffffffffffff"


class _FakeAuthenticator:
    username = "admin"

    def verify(self, username: str, password: str) -> bool:
        return password == "secret"


class _Admin:
    def __init__(self, db: JournalDB, tmp_path: Path, language: str = "en") -> None:
        self.db = db
        self.store = AttachmentStore(db.db_path, tmp_path / "att")
        self.store.initialize()
        config = AdminConfig(
            db_path=db.db_path,
            tokens_file=tmp_path / "tokens.json",
            attachments_dir=tmp_path / "att",
            allowed_hosts=("testserver",),
            language=language,
        )
        self.client = TestClient(
            create_admin_app(
                db,
                _FakeAuthenticator(),  # type: ignore[arg-type]
                config=config,
                sessions=SessionStore(
                    idle_seconds=1800,
                    absolute_seconds=28800,
                    csrf_token_factory=lambda: "test-csrf",
                ),
            ),
            follow_redirects=False,
        )
        self.audit = AdminAuditLog(db)
        self._count = 0

    def login(self) -> None:
        response = self.client.post("/login", data={"username": "admin", "password": "secret"})
        assert response.status_code == 303

    def upload(self, *, image=None, project="bramble", description="Testbild") -> str:
        self._count += 1
        attachment_id = f"att_{self._count:016x}"
        self.store.save(
            attachment_id=attachment_id,
            project=project,
            description=description,
            role="actual",
            image=image or ImageNormalizer().normalize(encode(random_image("RGB", (6, 4)))),
        )
        return attachment_id

    def bind(self, *attachment_ids: str, project="bramble", content="Beleg") -> int:
        entry = self.db.append(
            JournalEntry(project=project, status=JournalStatus.NOTIZ, content=content),
            attachment_ids=attachment_ids,
        )
        assert entry.id is not None
        return entry.id

    def path(self, attachment_id: str) -> Path:
        attachment = self.store.get(attachment_id)
        assert attachment is not None
        return self.store.file_path(attachment.sha256)

    def delete(self, attachment_id: str, **overrides: str):
        data = {"csrf_token": "test-csrf", "state": "bound", "reason": "weg"} | overrides
        return self.client.post(f"/attachments/{attachment_id}/delete", data=data)


@pytest.fixture()
def admin(db: JournalDB, tmp_path: Path) -> _Admin:
    instance = _Admin(db, tmp_path)
    instance.login()
    return instance


class TestAccess:
    def test_everything_needs_a_session(self, db: JournalDB, tmp_path: Path) -> None:
        admin = _Admin(db, tmp_path)
        attachment_id = admin.upload()
        admin.bind(attachment_id)
        for path in (
            "/projects/bramble/attachments",
            f"/attachments/{attachment_id}",
            f"/attachments/{attachment_id}/delete",
        ):
            response = admin.client.get(path)
            assert response.status_code == 303
            assert response.headers["location"] == f"/login?next={path}"
        response = admin.delete(attachment_id)
        assert response.status_code == 303
        assert response.headers["location"].startswith("/login")
        assert admin.path(attachment_id).exists()
        assert not admin.store.get(attachment_id).is_deleted

    @pytest.mark.parametrize(
        "bad",
        [
            _UNKNOWN,
            "att_XYZ",
            "att_0000000000000001%0A",
            "..%2F..%2Fbramble_test.db",
            "%2e%2e",
            "att_0000000000000001.png",
            "att_0000000000000001%00",
        ],
    )
    def test_bad_ids_are_404(self, admin: _Admin, bad: str) -> None:
        admin.upload()
        assert admin.client.get(f"/attachments/{bad}").status_code == 404
        assert admin.client.get(f"/attachments/{bad}/delete").status_code == 404
        assert admin.delete(bad, state="unbound").status_code == 404
        assert admin.path("att_0000000000000001").exists()


class TestImage:
    def test_returns_the_stored_png(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        response = admin.client.get(f"/attachments/{attachment_id}")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.content == admin.path(attachment_id).read_bytes()

    def test_missing_file_is_a_clean_404(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        admin.path(attachment_id).unlink()
        response = admin.client.get(f"/attachments/{attachment_id}")
        assert response.status_code == 404
        assert "missing on the server" in response.text

    def test_unreadable_file_is_reported(self, admin: _Admin, monkeypatch) -> None:
        attachment_id = admin.upload()

        def fail(*_args) -> bytes:
            raise PermissionError("denied")

        monkeypatch.setattr(AttachmentStore, "read_png", fail)
        response = admin.client.get(f"/attachments/{attachment_id}")
        assert response.status_code == 500
        assert "could not be read" in response.text and "denied" not in response.text

    def test_deleted_is_404_with_entry(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        origin = admin.bind(attachment_id)
        admin.delete(attachment_id)
        response = admin.client.get(f"/attachments/{attachment_id}")
        assert response.status_code == 404
        assert f"#{origin + 1}" in response.text


class TestLists:
    @pytest.mark.parametrize(
        "url",
        ["/projects/bramble", "/projects/bramble?q=Beleg", "/search?q=Beleg&since=all"],
    )
    def test_entries_show_lazy_images(self, admin: _Admin, url: str) -> None:
        attachment_id = admin.upload(description="<b>Szene</b>")
        admin.bind(attachment_id)
        html = admin.client.get(url).text
        assert re.search(
            rf'<details class="attachment">.*?<img\s[^>]*/attachments/{attachment_id}"'
            r'[^>]*loading="lazy"',
            html,
            re.S,
        )
        assert "actual · 6×4 px · " in html
        assert "<b>Szene" not in html and "&lt;b&gt;Szene" in html
        assert "<script" not in html

        admin.delete(attachment_id)
        html = admin.client.get(url).text
        assert "Image deleted. See entry #2" in " ".join(html.split())
        assert f"/attachments/{attachment_id}" not in html

    def test_overview_shows_all_states(self, admin: _Admin) -> None:
        bound, deleted, unbound = admin.upload(), admin.upload(), admin.upload()
        admin.bind(bound, deleted)
        admin.delete(deleted)
        html = admin.client.get("/projects/bramble/attachments").text
        for attachment_id in (bound, deleted, unbound):
            assert f'id="{attachment_id}"' in html
        assert "all (3)" in html and "bound (1)" in html and "deleted (1)" in html
        assert "of 500.0 MB" in html

        html = admin.client.get("/projects/bramble/attachments?state=unbound&page=zz").text
        assert f'id="{unbound}"' in html and f'id="{bound}"' not in html

    def test_overview_pagination(self, admin: _Admin) -> None:
        image = ImageNormalizer().normalize(encode(random_image("L", (2, 2))))
        for _ in range(51):
            admin.upload(image=image)
        first = admin.client.get("/projects/bramble/attachments").text
        assert "Page 1 / 2" in first and 'rel="next"' in first and 'rel="prev"' not in first
        last = admin.client.get(f"/projects/bramble/attachments?page={'9' * 9}").text
        assert "Page 2 / 2" in last and last.count('<article class="entry"') == 1

    @pytest.mark.parametrize("project", ["unknown", "Not_Valid"])
    def test_unknown_project_is_404(self, admin: _Admin, project: str) -> None:
        assert admin.client.get(f"/projects/{project}/attachments").status_code == 404

    def test_project_with_only_an_upload(self, admin: _Admin) -> None:
        # Uploading does not register the project.
        admin.upload(project="brand-new")
        assert admin.client.get("/projects/brand-new/attachments").status_code == 200

    def test_deleting_the_last_upload_still_shows_the_result(self, admin: _Admin) -> None:
        attachment_id = admin.upload(project="brand-new")
        response = admin.delete(attachment_id, state="unbound")
        page = admin.client.get(response.headers["location"])
        assert page.status_code == 200 and attachment_id in page.text


class TestConfirmPage:
    def test_bound_image(self, admin: _Admin) -> None:
        attachment_id = admin.upload(description='"><script>x</script>')
        origin = admin.bind(attachment_id)
        response = admin.client.get(f"/attachments/{attachment_id}/delete")
        assert response.status_code == 200
        html = response.text
        assert "<script" not in html
        assert f'src="http://testserver/attachments/{attachment_id}"' in html
        assert f"#{origin}" in html
        for hint in ("cannot be undone", "Borg", "text of the entry remain", "Claude Code"):
            assert hint in html
        assert "readable by every connected client" in html
        assert 'name="state" value="bound"' in html
        assert "same image is also stored" not in html

    def test_shared_file_is_listed(self, admin: _Admin) -> None:
        image = ImageNormalizer().normalize(encode(random_image("L", (4, 4))))
        first = admin.upload(image=image)
        second = admin.upload(image=image, project="elder-berry")
        origin = admin.bind(second, project="elder-berry")
        html = admin.client.get(f"/attachments/{first}/delete").text
        assert "remains retrievable there" in " ".join(html.split())
        assert second in html and "elder-berry" in html and f"#{origin}" in html

    def test_missing_file_warns(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        admin.path(attachment_id).unlink()
        html = admin.client.get(f"/attachments/{attachment_id}/delete").text
        assert "BRAMBLE_ATTACHMENTS_DIR" in html and 'name="reason"' in html

    def test_missing_directory_offers_no_form(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        admin.store.attachments_dir.rename(admin.store.attachments_dir.with_name("moved"))
        html = admin.client.get(f"/attachments/{attachment_id}/delete").text
        assert "directory does not exist" in html and 'name="reason"' not in html
        response = admin.delete(attachment_id, state="unbound")
        assert response.status_code == 500
        assert admin.store.get(attachment_id) is not None


class TestDelete:
    def test_bound(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        origin = admin.bind(attachment_id)
        path = admin.path(attachment_id)
        response = admin.delete(attachment_id, reason="<i>falsch</i> & alt")
        assert response.status_code == 303
        location = response.headers["location"]
        assert location.startswith("/projects/bramble/attachments?")
        assert not path.exists()

        notice = " ".join(admin.client.get(location).text.split())
        assert f"Image deleted: {attachment_id}" in notice
        assert f"Deletion entry: #{origin + 1}" in notice

        html = admin.client.get("/projects/bramble").text
        assert "<i>falsch" not in html
        assert "&lt;i&gt;falsch&lt;/i&gt; &amp; alt" in html
        event = admin.audit.read_recent()[0]
        assert (event.actor, event.result, event.client_ip) == (
            "admin",
            "success",
            "testclient",
        )

        response = admin.delete(attachment_id)
        assert response.status_code == 409
        assert "already been deleted" in response.text
        assert admin.audit.read_recent()[0].details["code"] == "already_deleted"
        assert admin.client.get(f"/attachments/{attachment_id}/delete").status_code == 409

    def test_unbound(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        admin.bind(content="other")
        response = admin.delete(attachment_id, state="unbound")
        assert response.status_code == 303 and "entry=" not in response.headers["location"]
        assert admin.store.get(attachment_id) is None
        assert len(admin.db.read("bramble")) == 1
        assert admin.delete(attachment_id, state="unbound").status_code == 404

    @pytest.mark.parametrize("token", ["", "wrong", "ungültig"])
    def test_csrf(self, admin: _Admin, token: str) -> None:
        attachment_id = admin.upload()
        assert admin.delete(attachment_id, state="unbound", csrf_token=token).status_code == 403
        assert admin.path(attachment_id).exists()
        event = admin.audit.read_recent()[0]
        assert (event.action, event.target, event.result) == (
            "csrf.denied",
            attachment_id,
            "denied",
        )

    def test_reason_missing(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        response = admin.delete(attachment_id, state="unbound", reason="  ")
        assert response.status_code == 400 and "Please give a reason" in response.text
        assert admin.path(attachment_id).exists()
        event = admin.audit.read_recent()[0]
        assert (event.result, event.details["code"]) == ("denied", "reason_missing")

    def test_bound_in_the_meantime(self, admin: _Admin) -> None:
        attachment_id = admin.upload()
        origin = admin.bind(attachment_id)
        response = admin.delete(attachment_id, state="unbound", reason="</textarea><b>x")
        assert response.status_code == 409
        assert 'name="state" value="bound"' in response.text
        assert f"#{origin}" in response.text
        # The typed reason is kept, escaped.
        assert "&lt;/textarea&gt;&lt;b&gt;x</textarea>" in response.text
        assert not admin.store.get(attachment_id).is_deleted

    def test_file_error_is_shown(self, admin: _Admin, monkeypatch) -> None:
        attachment_id = admin.upload()
        admin.bind(attachment_id)

        def fail(*_args) -> None:
            raise PermissionError("denied")

        with monkeypatch.context() as patch:
            patch.setattr("bramble.attachment_deleter.os.replace", fail)
            response = admin.delete(attachment_id)
        assert response.status_code == 500
        assert "Nothing was deleted" in response.text
        assert not admin.store.get(attachment_id).is_deleted
        assert len(admin.db.read("bramble")) == 1

    def test_notice_ignores_forged_parameters(self, admin: _Admin) -> None:
        admin.upload()
        html = admin.client.get(
            "/projects/bramble/attachments?deleted=<b>x&file=removed&entry=1"
        ).text
        assert 'role="status"' not in html

    def test_german(self, db: JournalDB, tmp_path: Path) -> None:
        admin = _Admin(db, tmp_path, language="de")
        admin.login()
        attachment_id = admin.upload()
        admin.bind(attachment_id)
        html = admin.client.get(f"/attachments/{attachment_id}/delete").text
        assert "nicht umkehrbar" in html and "att_" not in html.replace(attachment_id, "")
        admin.delete(attachment_id)
        assert admin.db.read("bramble")[0].title == f"Bild-Anhang gelöscht: {attachment_id}"


def test_recovery_runs_at_start(db: JournalDB, tmp_path: Path) -> None:
    admin = _Admin(db, tmp_path)
    path = admin.path(admin.upload())
    path.rename(path.with_name(f".{path.name}.00aa.deleted"))
    _Admin(db, tmp_path)
    assert path.exists()
