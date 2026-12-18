"""公開時の権限境界、取込、復元の回帰テスト。"""
import datetime as dt
import io
import zipfile

import pytest
from PIL import Image

from conftest import api, login
from worknote import backup, csvio, demo, security, services, storage
from worknote import models as m
from worknote.core import set_setting


def account(name):
    return m.User.get(m.User.username == name)


def template():
    tpl = m.ReportTemplate.create(name="共有テスト", customer_report=True)
    m.TemplateVersion.create(template=tpl, version=1, schema={"fields": [
        {"key": "public", "label": "メモ", "type": "text"},
        {"key": "private", "label": "個人欄", "type": "text", "restricted": True, "title": True, "issue": True},
        {"key": "hidden", "label": "条件付き", "type": "text", "show_if": {"field": "public", "value": "yes"}},
        {"key": "photos", "label": "写真", "type": "photo"},
        {"key": "files", "label": "資料", "type": "file", "restricted": True},
    ]})
    return tpl


def test_setup_and_demo_isolation(app):
    app.post("/setup", {}, extra_environ={"REMOTE_ADDR": "192.0.2.1"}, status=403)
    app.post("/setup", {}, headers={"Origin": "https://example.invalid"}, status=403)
    with pytest.raises(RuntimeError):
        demo.reset_demo()
    assert not m.User.select().exists()


def test_account_isolation_and_redirect(setup):
    login(setup, "kato")
    key = setup.get("/api/csrf").json["offlineKey"]
    assert key and "no-store" in setup.get("/").headers["Cache-Control"]
    login(setup, "sato")
    assert key != setup.get("/api/csrf").json["offlineKey"]
    setup.reset()
    result = setup.post("/login", {"username": "kato", "password": "Test-pass-2026",
                                   "shared": "1", "next": "/\\example.invalid"})
    assert result.location in ("http://localhost/", "http://localhost:80/")
    assert not setup.get("/api/csrf").json["offlineKey"]
    assert not setup.get("/api/offline-manifest").json["urls"]
    setup.reset()
    assert "/login" in setup.get("/outbox").location


def test_password_import_and_mfa_invalidation(setup):
    login(setup, "kato")
    user = account("kato")
    user.totp_secret = security.new_secret()
    user.totp_enabled = True
    user.save()
    token = security.pending_token(user, False)
    assert security.read_pending(token)[0].id == user.id
    assert not security.verify_totp("bad", "123456")
    raw = "ユーザーID,初期パスワード\nkato,Change-54321\ntest,weak\n".encode()
    created, updated, errors = csvio.import_users(raw)
    assert (created, updated, len(errors)) == (0, 1, 1)
    assert security.read_pending(token)[0] is None
    assert account("kato").must_change_password
    assert "/login" in setup.get("/").location


def test_private_reports_and_links(setup):
    tpl = template()
    csrf = login(setup, "kato")
    body = {"template_id": tpl.id, "action": "submit",
            "data": {"private": "hidden-old", "public": "ok", "hidden": "conditional-secret"}}
    rid = api(setup, "/api/reports", body, csrf).json["id"]
    body.update(report_id=rid, reason="訂正")
    body["data"]["private"] = "hidden-new"
    api(setup, "/api/reports", body, csrf)
    assert "hidden-old" in setup.get(f"/reports/{rid}/history").text
    assert not m.Issue.select().exists()
    setup.post(f"/reports/{rid}/share", {"_csrf": csrf})
    link = m.ShareLink.get()
    path = f"/s/{link.token}"
    login(setup, "sato")
    for url in (f"/reports/new?copy={rid}", f"/reports/{rid}/history", f"/reports/{rid}", path):
        text = setup.get(url).text
        assert "hidden-old" not in text and "hidden-new" not in text
    assert "conditional-secret" not in setup.get(path).text
    setup.reset()
    setup.post(path + "/confirm", {"name": "一郎"})
    setup.post(path + "/confirm", {"name": "二郎"}, status=409)
    assert m.ShareLink.get().confirmed_name == "一郎"
    tpl.customer_report = False
    tpl.save()
    setup.get(path, status=404)


def test_attachment_ownership_fields_and_serving(setup):
    tpl = template()
    kato = account("kato")
    foreign = storage.save_bytes(b"data", "memo.txt", "text/html", account("sato"), field_key="files")
    csrf = login(setup, "kato")
    body = {"template_id": tpl.id, "action": "submit", "data": {"files": [foreign.uuid]}}
    api(setup, "/api/reports", body, csrf, 422)
    assert not m.Report.select().exists()
    assert m.Attachment.get().report_id is None
    doc = storage.save_bytes(b"data", "memo.txt", "text/html", kato, field_key="files")
    img = io.BytesIO()
    Image.new("RGB", (5, 5)).save(img, "PNG")
    photo = storage.save_bytes(img.getvalue(), "test.png", "image/png", kato, kind="photo", field_key="photos")
    with pytest.raises(ValueError):
        storage.save_bytes(b"invalid", "test.png", "image/png", kato, kind="signature")
    body["data"] = {"files": [doc.uuid], "photos": [photo.uuid]}
    rid = api(setup, "/api/reports", body, csrf).json["id"]
    response = setup.get(f"/files/{doc.uuid}")
    assert response.content_type == "application/octet-stream"
    assert response.headers["Content-Disposition"].startswith("attachment")
    setup.post(f"/reports/{rid}/share", {"_csrf": csrf})
    url = f"/s/{m.ShareLink.get().token}/files/"
    login(setup, "sato")
    setup.get(f"/files/{doc.uuid}", status=403)
    setup.get(url + doc.uuid, status=404)
    assert setup.get(url + photo.uuid).content_type.startswith("image/")
    set_setting("share_allow_photos", False)
    setup.get(url + photo.uuid, status=404)
    assert not services.visible_attachments(m.Report.get())


def test_template_scope_and_private_pattern(setup):
    tpl = template()
    pattern = m.Pattern.create(user=account("sato"), name="private", template=tpl, data={"public": "not-for-kato"})
    csrf = login(setup, "kato")
    assert "not-for-kato" not in setup.get(f"/reports/new?pattern={pattern.id}").text
    tpl.departments = [account("view").department_id]
    tpl.save()
    setup.get(f"/reports/new?template={tpl.id}", status=403)
    api(setup, "/api/reports", {"template_id": tpl.id, "data": {}}, csrf, 403)
    login(setup, "view")
    assert setup.get(f"/reports/new?template={tpl.id}").status_int == 200


def test_scoped_staff_and_handover(setup):
    boss, other = account("boss"), account("view")
    m.UserScope.create(user=boss, department=boss.department)
    item = m.MasterItem.select().first()
    issue = m.Issue.create(title="別部署の案件", department=other.department, master_item=item, created_by=other)
    csrf = login(setup, "boss")
    setup.get(f"/issues/{issue.id}", status=403)
    assert not setup.get(f"/api/handover?master={item.id}").json
    setup.get(f"/schedules?user={other.id}", status=404)
    setup.post("/attendance", {"_csrf": csrf}, status=403)
    other.role = "reporter"
    other.save()
    tpl = m.ReportTemplate.get(m.ReportTemplate.name == "日報")
    date = dt.date(2026, 11, 2)
    assert other.id in {x.id for x in services.rule_targets(tpl)}
    matrix = services.submission_matrix(tpl, date.year, date.month, viewer=boss)
    assert other.id not in {row["target"].id for row in matrix["rows"]}
    assert all(x["target"].id != other.id for x in services.missing(date, templates=[tpl], viewer=boss))


def test_invalid_restore_rejected_before_changes(setup, tmp_path):
    path = tmp_path / "invalid.zip"
    for name in ["uploads/../outside", "uploads/C:/outside", "uploads//outside", "uploads/..\\outside"]:
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("worknote.db", b"")
            z.writestr(name, b"")
        with pytest.raises(ValueError):
            backup.restore(path)
    assert account("kato").active
    with pytest.raises(ValueError):
        backup.rotate(0)


def test_csv_text_safety():
    csv = csvio._write([["@value", " =formula", -42]], ["=header", "text", "number"])
    assert "'=header" in csv and "'@value,' =formula,-42" in csv


def test_cli_restore_and_separate_demo(tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, WORKNOTE_INSTANCE=str(tmp_path), PYTHONUTF8="1")

    def run(*args, check=True):
        return subprocess.run([sys.executable, "manage.py", *args], env=env, cwd=root,
                              check=check, capture_output=True, encoding="utf-8")

    assert run("demo-reset", check=False).returncode != 0
    run("init")
    proof = tmp_path / "uploads" / "sample.txt"
    proof.write_text("before")
    run("backup")
    archive = next((tmp_path / "backups").glob("*.zip"))
    proof.write_text("after")
    run("restore", str(archive), "--yes")
    assert proof.read_text() == "before"
    original = (tmp_path / "worknote.db").read_bytes()
    env.update(WORKNOTE_DEMO="1", WORKNOTE_UPLOAD_DIR=str(tmp_path / "uploads"),
               WORKNOTE_DATABASE_URL="sqlite:///" + str(tmp_path / "worknote.db"))
    run("demo-reset", "--days", "2")
    assert (tmp_path / "demo" / "worknote.db").exists()
    assert original == (tmp_path / "worknote.db").read_bytes()
    assert proof.read_text() == "before"


def test_revision_requirement_and_time_validation(setup):
    tpl = template()
    csrf = login(setup, "kato")
    body = {"template_id": tpl.id, "data": {"public": "first"}, "action": "submit"}
    rid = api(setup, "/api/reports", body, csrf).json["id"]
    body.update(report_id=rid, data={"public": "second"})
    api(setup, "/api/reports", body, csrf, 422)
    assert m.Report.get_by_id(rid).data["public"] == "first"
    daily = m.ReportTemplate.get(m.ReportTemplate.name == "日報")
    invalid = {"worktime": {"start": "09:00", "end": "26:89", "break": -1}}
    api(setup, "/api/reports", {"template_id": daily.id, "data": invalid}, csrf, 422)
