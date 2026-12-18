import base64
import datetime as dt
import io
import json

import pytest
from conftest import api, login

from worknote import ai, backup, csvio, forms, packs, services
from worknote import models as m
from worknote import pdf as pdfmod


def tpl(name):
    return m.ReportTemplate.get(m.ReportTemplate.name == name)


def user(name):
    return m.User.get(m.User.username == name)


def daily_payload(action="submit", **extra):
    t = tpl("日報")
    data = {"work_date": dt.date.today().isoformat(),
            "worktime": {"start": "08:30", "end": "17:30", "break": 60},
            "tasks": [{"time": "午前", "content": "見積作成", "result": "完了"}],
            "issues": "至急：コピー機が故障"}
    data.update(extra)
    return {"template_id": t.id, "action": action, "data": data}


# ------------------------------------------------------------------ 初期設定・ログイン
def test_setup_wizard_creates_everything(setup):
    assert m.User.select().count() == 5
    assert m.Department.select().count() == 2
    assert m.ReportTemplate.select().where(m.ReportTemplate.pack == "cleaning").exists()
    assert m.MasterItem.select().count() > 0
    assert setup.get("/setup").status_int == 302   # 2回目は不可


def test_login_required_and_wrong_password(setup):
    assert setup.get("/").status_int == 302
    r = setup.post("/login", {"username": "kato", "password": "nope"})
    assert "違います" in r.text


def test_demo_login(setup):
    from worknote.config import Config
    old_demo = Config.DEMO_MODE
    try:
        Config.DEMO_MODE = True
        r = setup.get("/login")
        assert "デモアカウント" in r.text
        # POST demo login
        res = setup.post("/login/demo", {"username": "kato"})
        assert res.status_int == 302
        # Kato should be logged in now
        home = setup.get("/")
        assert home.status_int == 200
        assert "加藤" in home.text or "ログアウト" in home.text
    finally:
        Config.DEMO_MODE = old_demo


def test_csrf_required(setup):
    login(setup, "kato")
    r = setup.post_json("/api/reports", daily_payload(), status=403)
    assert r.status_int == 403


# ------------------------------------------------------------------ 入力・提出・承認
def test_submit_approve_flow(setup):
    c = login(setup, "kato")
    r = api(setup, "/api/reports", daily_payload(), c).json
    assert r["ok"] and r["status"] == "submitted"
    rep = m.Report.get_by_id(r["id"])
    assert rep.work_minutes == 480
    # 申し送りが自動登録される（「至急」で優先度高）
    issue = m.Issue.get(m.Issue.report == rep)
    assert issue.priority == "high"
    # 承認者へ通知
    assert m.Notification.select().where(m.Notification.user == user("boss")).exists()
    c = login(setup, "boss")
    setup.post(f"/reports/{rep.id}/approve", {"_csrf": c, "comment": "OK"})
    rep = m.Report.get_by_id(rep.id)
    assert rep.status == "approved"
    assert m.Approval.select().where(m.Approval.report == rep, m.Approval.action == "approve").exists()


def test_reject_requires_reason_and_resubmit(setup):
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", daily_payload(), c).json["id"]
    c = login(setup, "boss")
    setup.post(f"/reports/{rid}/reject", {"_csrf": c, "comment": ""})
    assert m.Report.get_by_id(rid).status == "submitted"
    setup.post(f"/reports/{rid}/reject", {"_csrf": c, "comment": "時間を確認"})
    assert m.Report.get_by_id(rid).status == "rejected"
    c = login(setup, "kato")
    p = daily_payload()
    p["report_id"] = rid
    assert api(setup, "/api/reports", p, c).json["status"] == "submitted"


def test_author_cannot_approve_own(setup):
    m.User.update(role="approver").where(m.User.username == "kato").execute()
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", daily_payload(), c).json["id"]
    setup.post(f"/reports/{rid}/approve", {"_csrf": c})
    assert m.Report.get_by_id(rid).status == "submitted"


def test_validation_required_and_draft(setup):
    c = login(setup, "kato")
    p = daily_payload(tasks=[])
    r = api(setup, "/api/reports", p, c, status=422).json
    assert "tasks" in r["errors"]
    p["action"] = "draft"   # 下書きは必須チェックしない
    assert api(setup, "/api/reports", p, c).json["status"] == "draft"


def test_revision_history_after_submit(setup):
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", daily_payload(), c).json["id"]
    p = daily_payload(tomorrow="現場確認")
    p.update(report_id=rid, reason="追記")
    api(setup, "/api/reports", p, c)
    rv = m.ReportRevision.get(m.ReportRevision.report == rid)
    assert rv.reason == "追記" and rv.after["tomorrow"] == "現場確認"
    assert "明日の予定" in setup.get(f"/reports/{rid}/history").text


def test_offline_resend_is_idempotent(setup):
    c = login(setup, "kato")
    p = daily_payload()
    p["uuid"] = "offline-abc-123"
    a = api(setup, "/api/reports", p, c).json["id"]
    b = api(setup, "/api/reports", p, c).json["id"]
    assert a == b
    assert m.Report.select().where(m.Report.uuid == "offline-abc-123").count() == 1


# ------------------------------------------------------------------ 権限
def test_reporter_sees_only_own(setup):
    from worknote.core import set_setting
    set_setting("reporter_visibility", "own")
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", daily_payload(), c).json["id"]
    login(setup, "sato")
    assert setup.get(f"/reports/{rid}", status=403).status_int == 403
    assert setup.get(f"/reports/{rid}/pdf", status=403).status_int == 403


def test_scope_limits_approver(setup):
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", daily_payload(), c).json["id"]
    boss = user("boss")
    m.UserScope.create(user=boss, department=m.Department.get(m.Department.name == "サービス部"))
    login(setup, "boss")
    assert setup.get(f"/reports/{rid}", status=403).status_int == 403


def test_admin_pages_forbidden_for_reporter(setup):
    login(setup, "kato")
    assert setup.get("/admin", status=403).status_int == 403


# ------------------------------------------------------------------ 帳票エンジン
def test_show_if_and_duration():
    schema = {"fields": [
        {"key": "kind", "label": "区分", "type": "select", "options": ["修理", "点検"]},
        {"key": "symptom", "label": "故障内容", "type": "textarea", "required": True,
         "show_if": {"field": "kind", "op": "eq", "value": "修理"}},
        {"key": "t", "label": "時間", "type": "duration"},
    ]}
    forms.validate_schema(schema)
    d = forms.normalize(schema, {"kind": "点検", "t": {"start": "22:00", "end": "06:00", "break": 30}})
    assert forms.validate(schema, d) == {}          # 非表示の必須はチェックしない
    assert d["t"]["minutes"] == 450                  # 日付またぎ
    d = forms.normalize(schema, {"kind": "修理"})
    assert "symptom" in forms.validate(schema, d)


def test_schema_validation_errors():
    with pytest.raises(forms.SchemaError):
        forms.validate_schema({"fields": [{"key": "1bad", "label": "x", "type": "text"}]})
    with pytest.raises(forms.SchemaError):
        forms.validate_schema({"fields": [{"key": "a", "label": "x", "type": "select"}]})


def test_template_versioning_keeps_old_reports(setup):
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", daily_payload(), c).json["id"]
    t = tpl("日報")
    c = login(setup, "admin")
    schema = {"fields": forms.fields(t.latest().schema) + [{"key": "weather", "label": "天気", "type": "text"}]}
    r = api(setup, f"/admin/templates/{t.id}", {"meta": {"name": "日報", "kind": "daily", "approval_steps": "default"},
                                               "schema": schema, "pdf_layout": {}}, c).json
    assert r["ok"] and r["version"] == 2
    rep = m.Report.get_by_id(rid)
    assert rep.tversion.version == 1
    assert not any(f["key"] == "weather" for f in rep.tversion.schema["fields"])
    # 変更なしで保存しても版は増えない
    r2 = api(setup, f"/admin/templates/{t.id}", {"meta": {"name": "日報", "kind": "daily", "approval_steps": "default"},
                                                "schema": schema, "pdf_layout": {}}, c).json
    assert r2["version"] == 2


def test_template_specific_no_approval(setup):
    t = tpl("施設別チェックリスト")   # パックで approval_steps: []
    fac = m.MasterItem.select().join(m.MasterType).where(m.MasterType.key == "facility").first()
    c = login(setup, "kato")
    items = forms.fields(t.latest().schema)[3]["items"]
    r = api(setup, "/api/reports", {"template_id": t.id, "action": "submit", "data": {
        "work_date": dt.date.today().isoformat(), "facility": fac.id,
        "worktime": {"start": "09:00", "end": "10:00"}, "checks": {items[0]: {"v": "ok"}}}}, c).json
    assert r["status"] == "approved"


# ------------------------------------------------------------------ 添付・写真
def _jpeg_with_exif():
    from PIL import Image
    img = Image.new("RGB", (3000, 2000), (200, 100, 50))
    exif = Image.Exif()
    exif[0x010F] = "TestCam"
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def test_photo_upload_strips_exif_and_resizes(setup):
    from PIL import Image
    c = login(setup, "kato")
    raw = _jpeg_with_exif()
    r = setup.post("/api/attachments", {"kind": "photo", "field_key": "p"}, headers={"X-CSRF-Token": c},
                   upload_files=[("file", "a.jpg", raw)]).json
    a = m.Attachment.get(m.Attachment.uuid == r["uuid"])
    from worknote.storage import path_of
    img = Image.open(path_of(a))
    assert max(img.size) <= 1600
    assert not img.getexif()
    # 未紐付けの添付は本人以外見られない
    login(setup, "sato")
    assert setup.get(f"/files/{a.uuid}", status=403).status_int == 403


def test_dataurl_upload(setup):
    c = login(setup, "kato")
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buf, "PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    r = api(setup, "/api/attachments", {"dataurl": url, "filename": "sig.png", "kind": "signature"}, c).json
    assert r["ok"]


def test_disallowed_extension(setup):
    c = login(setup, "kato")
    r = setup.post("/api/attachments", {}, headers={"X-CSRF-Token": c},
                   upload_files=[("file", "evil.exe", b"MZ")], status=400)
    assert "添付できません" in r.json["error"]


# ------------------------------------------------------------------ PDF・顧客向け
def test_pdf_internal_and_customer_split(setup):
    t = tpl("清掃作業報告書")
    fac = m.MasterItem.select().join(m.MasterType).where(m.MasterType.key == "facility").first()
    c = login(setup, "kato")
    items = next(f for f in forms.fields(t.latest().schema) if f["type"] == "checklist")["items"]
    rid = api(setup, "/api/reports", {"template_id": t.id, "action": "submit", "data": {
        "work_date": dt.date.today().isoformat(), "facility": fac.id,
        "worktime": {"start": "09:00", "end": "11:00"}, "checks": {i: {"v": "ok"} for i in items},
        "internal_memo": "社内だけの秘密メモ", "to_customer": "お客様への連絡事項"}}, c).json["id"]
    rep = m.Report.get_by_id(rid)
    story_c = pdfmod.build_story(rep, "customer")
    text_c = " ".join(getattr(x, "text", "") for x in story_c)
    flat = json.dumps([str(getattr(x, "_cellvalues", "")) for x in story_c], ensure_ascii=False)
    assert "秘密メモ" not in text_c + flat
    assert "お客様への連絡事項" in flat
    flat_i = json.dumps([str(getattr(x, "_cellvalues", "")) for x in pdfmod.build_story(rep, "internal")], ensure_ascii=False)
    assert "秘密メモ" in flat_i
    assert setup.get(f"/reports/{rid}/pdf?audience=customer").content_type == "application/pdf"

    # 共有リンク：ログイン不要で顧客向けだけ表示、確認で記録
    setup.post(f"/reports/{rid}/share", {"_csrf": c, "days": "3"})
    link = m.ShareLink.get(m.ShareLink.report == rid)
    setup.reset()
    page = setup.get(f"/s/{link.token}")
    assert "お客様への連絡事項" in page.text and "秘密メモ" not in page.text
    setup.post(f"/s/{link.token}/confirm", {"name": "山田"})
    assert m.Report.get_by_id(rid).customer_signed
    link.expires_at = dt.datetime.now() - dt.timedelta(minutes=1)
    link.save()
    assert setup.get(f"/s/{link.token}", status=404).status_int == 404


# ------------------------------------------------------------------ 検索・集計・未提出
def test_search_and_csv(setup):
    c = login(setup, "kato")
    api(setup, "/api/reports", daily_payload(achievement="ユニークな成果XYZ"), c)
    login(setup, "admin")
    assert "日報" in setup.get("/reports?q=XYZ").text
    csv_text = setup.get(f"/reports?format=csv&template={tpl('日報').id}").text
    assert csv_text.startswith("﻿") and "成果・進捗" in csv_text and "ユニークな成果XYZ" in csv_text


def test_aggregate_and_unsubmitted(setup):
    c = login(setup, "kato")
    api(setup, "/api/reports", daily_payload(), c)
    admin = user("admin")
    rows = services.aggregate(admin, dt.date.today(), dt.date.today(), "author")
    assert rows[0]["minutes"] == 480 and rows[0]["cost"] == 24000
    today = dt.date.today()
    if today.weekday() < 5:
        names = [u.username for u in services.unsubmitted(today)]
        assert "kato" not in names and "sato" in names


def test_attendance_gap(setup):
    c = login(setup, "kato")
    api(setup, "/api/reports", daily_payload(), c)
    raw = f"ユーザーID,日付,出勤,退勤,休憩(分)\nkato,{dt.date.today()},08:00,20:00,60\n".encode("cp932")
    n, errs = csvio.import_attendance(raw)
    assert n == 1 and not errs
    gaps = services.attendance_gaps(dt.date.today(), dt.date.today(), 60)
    assert gaps and gaps[0]["gap"] == 180


def test_period_draft(setup):
    c = login(setup, "kato")
    api(setup, "/api/reports", daily_payload(achievement="A社の見積"), c)
    d = services.compose_period_draft(user("kato"), dt.date.today() - dt.timedelta(days=7), dt.date.today())
    assert d["count"] == 1 and d["total_minutes"] == 480
    assert "コピー機" in d["issues"]


# ------------------------------------------------------------------ CSV取込・パック・バックアップ
def test_import_users_and_masters(setup):
    raw = "ユーザーID,氏名,部署,権限,初期パスワード\nnew1,新人 一郎,新部署,承認者,Test-pass-2026\n".encode("utf-8-sig")
    c, u, e = csvio.import_users(raw)
    assert c == 1 and user("new1").role == "approver"
    raw = "種別キー,種別名,コード,名称,予定工数(時間)\nsite,現場,S9,テスト現場,100\n".encode("cp932")
    c, u, e = csvio.import_masters(raw)
    assert c == 1 and m.MasterItem.get(m.MasterItem.code == "S9").planned_hours == 100


def test_import_legacy_reports(setup):
    t = tpl("営業日報")
    raw = ("報告日,報告者ID,結果・先方の反応,確度,作業時間\n"
           "2026/04/01,kato,好感触,A（高）,09:00-17:00\n2026/13/01,kato,x,,\n").encode("cp932")
    n, errors = csvio.import_reports(raw, t, user("admin"))
    assert n == 1 and len(errors) == 1
    r = m.Report.get(m.Report.template == t)
    assert r.work_minutes == 480 and r.status == "submitted"


def test_pack_roundtrip(setup):
    ids = [tpl("日報").id, tpl("清掃作業報告書").id]
    data = packs.export(ids, "mypack", "マイパック")
    packs.validate_pack(data)
    data["templates"][0]["name"] = "日報（別会社）"
    res = packs.install(data)
    assert "日報（別会社）" in res["templates"] and "清掃作業報告書" in res["skipped"]


def test_all_bundled_packs_valid():
    for p in packs.list_bundled():
        packs.validate_pack(packs.load_bundled(p["id"]))


def test_backup_and_restore(setup, tmp_path):
    c = login(setup, "kato")
    api(setup, "/api/reports", daily_payload(), c)
    path = backup.create_backup(dest_dir=str(tmp_path))
    import zipfile
    assert "worknote.db" in zipfile.ZipFile(path).namelist()


def test_audit_log_records(setup):
    c = login(setup, "kato")
    api(setup, "/api/reports", daily_payload(), c)
    assert m.AuditLog.select().where(m.AuditLog.action == "report.submit").exists()
    assert m.AuditLog.select().where(m.AuditLog.action == "login").exists()


# ------------------------------------------------------------------ AI（接続なしでも成立）
def test_ai_masking_and_fallback(setup):
    mk = ai.Masker(True)
    s = mk.mask("加藤 健さんが篠山駅前ビルで作業。連絡は a@b.jp / 079-123-4567")
    assert "加藤 健" not in s and "篠山駅前ビル" not in s and "a@b.jp" not in s and "079-123-4567" not in s
    assert "加藤 健" in mk.unmask(s)
    assert ai.classify_rule("設備から異音") == "設備"
    c = login(setup, "kato")
    r = api(setup, "/api/ai/period-summary", {"kind": "weekly"}, c).json
    assert r["ok"] and r["ai"] is False


# ------------------------------------------------------------------ 画面が壊れていないこと
def test_pages_render(setup):
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", daily_payload(), c).json["id"]
    for url in ["/", "/reports", "/reports/new", f"/reports/new?template={tpl('日報').id}", f"/reports/{rid}",
                f"/reports/new?copy={rid}", "/issues", "/schedules", "/calendar", "/me", "/outbox"]:
        assert setup.get(url).status_int == 200, url
    login(setup, "admin")
    for url in ["/admin", "/admin/settings", "/admin/users", "/admin/masters", "/admin/templates",
                f"/admin/templates/{tpl('日報').id}", "/admin/packs", "/admin/audit", "/admin/backup",
                "/analytics", "/submissions", "/submissions/matrix", "/feed", "/targets", "/analytics/numbers", "/attendance", "/approvals", "/me/security", "/my/targets", "/about"]:
        assert setup.get(url).status_int == 200, url
