"""医療機関・オフィス向け機能（部署の報告・提出ルール・閲覧制限・目標・セキュリティ）のテスト"""
import datetime as dt

from conftest import api, csrf_of, login

from worknote import forms, packs, security, services
from worknote import models as m


def tpl(name):
    return m.ReportTemplate.get(m.ReportTemplate.name == name)


def user(name):
    return m.User.get(m.User.username == name)


def install_medical():
    packs.install(packs.load_bundled("medical"), with_sample=True)
    t = tpl("病棟日報")
    t.departments = [m.Department.get(m.Department.name == "工事部").id]   # テスト用に工事部を病棟扱い
    t.save()
    return t


def ward_data(**kw):
    d = {"work_date": dt.date.today().isoformat(), "inpatients": 40, "admissions": 2, "infection": "なし"}
    d.update(kw)
    return d


# ------------------------------------------------------------------ 部署の報告
def test_department_report_shared_and_unique(setup):
    t = install_medical()
    c = login(setup, "kato")
    r = api(setup, "/api/reports", {"template_id": t.id, "action": "draft", "data": ward_data()}, c).json
    rid = r["id"]
    # 同じ部署の別の人が書き継げる（下書き）
    c = login(setup, "sato")
    assert setup.get(f"/reports/{rid}/edit").status_int == 200
    p = {"template_id": t.id, "report_id": rid, "action": "submit", "data": ward_data(events="夜間に緊急入院1名")}
    assert api(setup, "/api/reports", p, c).json["status"] == "submitted"
    # 同じ日にもう1件は作れない
    r2 = api(setup, "/api/reports", {"template_id": t.id, "action": "draft", "data": ward_data()}, c, status=409).json
    assert r2["url"] == f"/reports/{rid}"
    # 新規作成画面は既存へ誘導
    assert setup.get(f"/reports/new?template={t.id}").status_int == 302


def test_department_report_requires_department(setup):
    t = install_medical()
    m.User.update(department=None).where(m.User.username == "kato").execute()
    c = login(setup, "kato")
    r = api(setup, "/api/reports", {"template_id": t.id, "action": "draft", "data": ward_data()}, c, status=422).json
    assert "部署" in r["error"]


# ------------------------------------------------------------------ 提出ルール・未提出・提出状況表
def test_rules_missing_and_matrix(setup):
    t = install_medical()
    today = dt.date.today()
    miss = services.missing(today, templates=[t])
    assert [x["name"] for x in miss] == ["工事部"]
    c = login(setup, "kato")
    api(setup, "/api/reports", {"template_id": t.id, "action": "submit", "data": ward_data()}, c)
    assert services.missing(today, templates=[t]) == []
    mx = services.submission_matrix(t, today.year, today.month)
    row = mx["rows"][0]
    assert row["target"].name == "工事部"
    assert any(c and c[0] == "submitted" for c in row["cells"])
    login(setup, "boss")
    assert "工事部" in setup.get(f"/submissions/matrix?template={t.id}").text
    assert setup.get(f"/submissions/matrix?template={t.id}&format=csv").text.startswith("﻿")


def test_department_scope_without_departments_has_no_targets(setup):
    packs.install(packs.load_bundled("medical"))
    assert services.rule_targets(tpl("病棟日報")) == []


def test_weekly_rule_not_due_midweek(setup):
    t = tpl("週報")
    assert t.rule["freq"] == "weekly"
    today = dt.date.today()
    s, e = services.period_of("weekly", today)
    assert s <= today <= e and (e - s).days == 6
    # 期間中（今週）は未提出にならない
    items = services.missing(s, templates=[t])
    for x in items:
        assert x["end"] < s


# ------------------------------------------------------------------ 閲覧制限・引継ぎ
def test_restricted_fields_hidden_from_peers(setup):
    t = tpl("日報")
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", {"template_id": t.id, "action": "submit", "data": {
        "work_date": dt.date.today().isoformat(), "worktime": {"start": "09:00", "end": "18:00", "break": 60},
        "tasks": [{"time": "午前", "content": "資料作成", "result": "完了"}], "condition": "不調",
        "tomorrow": "現場確認"}}, c).json["id"]
    r = m.Report.get_by_id(rid)
    assert "不調" not in r.search_text           # 検索対象にも入らない
    login(setup, "sato")                         # 同じ部署の同僚
    page = setup.get(f"/reports/{rid}").text
    assert "資料作成" in page and "不調" not in page
    login(setup, "boss")                         # 上長は見える
    assert "不調" in setup.get(f"/reports/{rid}").text
    # 翌日の「今日の予定」に前日の「明日の予定」が入る
    login(setup, "kato")
    assert "現場確認" in setup.get(f"/reports/new?template={t.id}").text


def test_gt_condition():
    f = {"key": "x", "label": "x", "type": "textarea", "show_if": {"field": "n", "op": "gt", "value": 0}}
    assert forms.is_visible(f, {"n": 2}) and not forms.is_visible(f, {"n": 0}) and not forms.is_visible(f, {"n": ""})


# ------------------------------------------------------------------ 数値の集計・目標・月報の下書き
def test_numeric_summary_and_kpi(setup):
    t = tpl("営業日報")
    c = login(setup, "kato")
    for i, (visits, amount) in enumerate([(3, 100000), (2, 50000)]):
        api(setup, "/api/reports", {"template_id": t.id, "action": "submit", "data": {
            "work_date": (dt.date.today().replace(day=1) + dt.timedelta(days=i)).isoformat(),
            "worktime": {"start": "09:00", "end": "17:00"}, "visits": visits, "amount": amount, "result": "好感触"}}, c)
    res = services.numeric_summary(user("admin"), t, dt.date.today().replace(day=1), dt.date.today() + dt.timedelta(days=2))
    assert res["total"]["visits"] == 5 and res["total"]["amount"] == 150000
    ym = dt.date.today().strftime("%Y-%m")
    c = login(setup, "boss")
    setup.post("/targets", {"_csrf": c, "template": t.id, "ym": ym, f"v_{user('kato').id}_visits": "10"})
    rows = services.kpi_progress(ym, user=user("kato"))
    assert rows[0]["actual"] == 5 and rows[0]["rate"] == 50
    login(setup, "kato")
    assert "50%" in setup.get("/my/targets").text
    d = services.compose_period_draft(user("kato"), dt.date.today().replace(day=1),
                                      (dt.date.today().replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1))
    assert "訪問件数" in d["numbers"] and "達成率 50%" in d["kpi"]


# ------------------------------------------------------------------ タイムライン
def test_feed_read_and_react(setup):
    c = login(setup, "kato")
    rid = api(setup, "/api/reports", {"template_id": tpl("日報").id, "action": "submit", "data": {
        "work_date": dt.date.today().isoformat(), "worktime": {"start": "09:00", "end": "17:00"},
        "tasks": [{"time": "午前", "content": "ユニーク作業ABC", "result": "完了"}]}}, c).json["id"]
    c = login(setup, "boss")
    assert "ユニーク作業ABC" in setup.get("/feed?unread=1").text
    assert api(setup, f"/api/reports/{rid}/react", {"reaction": "👍"}, c).json["count"] == 1
    assert "ユニーク作業ABC" not in setup.get("/feed?unread=1").text   # リアクションで既読に
    assert api(setup, f"/api/reports/{rid}/react", {"reaction": "👍"}, c).json["on"] is False


# ------------------------------------------------------------------ セキュリティ
def test_password_policy():
    assert security.check_password_policy("short1") is not None
    assert security.check_password_policy("onlyletters") is not None
    assert security.check_password_policy("kato2026abc", "kato") is not None
    assert security.check_password_policy("Good-pass-2026") is None


def test_lockout_persists_in_db(setup):
    for _ in range(5):
        setup.post("/login", {"username": "kato", "password": "wrong"})
    u = user("kato")
    assert security.is_locked(u)
    r = setup.post("/login", {"username": "kato", "password": "Test-pass-2026"})
    assert "ロック" in r.text


def test_totp_login(setup):
    secret = security.new_secret()
    m.User.update(totp_secret=secret, totp_enabled=True).where(m.User.username == "kato").execute()
    r = setup.post("/login", {"username": "kato", "password": "Test-pass-2026"})
    assert r.status_int == 200 and "確認コード" in r.text
    r = setup.post("/login/2fa", {"code": "000000"})
    assert "違います" in r.text
    r = setup.post("/login/2fa", {"code": security.totp_now(secret)})
    assert r.status_int == 302 and setup.get("/").status_int == 200


def test_required_2fa_and_forced_password_change(setup):
    from worknote.core import set_setting
    m.User.update(must_change_password=True).where(m.User.username == "kato").execute()
    login(setup, "kato")
    assert "/me/security" in setup.get("/").location
    c = csrf_of(setup)
    setup.post("/me/security", {"_csrf": c, "action": "password", "current": "Test-pass-2026",
                                "new": "New-pass-2027", "confirm": "New-pass-2027"})
    assert setup.get("/").status_int == 200
    set_setting("require_2fa_roles", ["reporter"])
    assert "force=2fa" in setup.get("/").location


def test_idle_timeout(setup):
    from worknote.core import set_setting
    login(setup, "kato")
    set_setting("idle_logout_minutes", 5)
    s = m.Session.select().order_by(m.Session.id.desc()).first()
    s.last_seen = dt.datetime.now() - dt.timedelta(minutes=10)
    s.save()
    assert setup.get("/").status_int == 302


# ------------------------------------------------------------------ 運用
def test_daily_tasks_and_about(setup):
    from worknote.tasks import run_daily
    done = run_daily(force=True)
    assert "remind" in done
    login(setup, "admin")
    assert "動作方式" in setup.get("/about").text


def test_auto_migration_adds_columns(setup):
    from worknote import core
    m.db.execute_sql('ALTER TABLE "user" DROP COLUMN "staff_no"')
    assert core.migrate(m.db) >= 1
    assert "staff_no" in [c.name for c in m.db.get_columns("user")]


def test_all_packs_install_together(setup):
    for p in packs.list_bundled():
        packs.install(packs.load_bundled(p["id"]), with_sample=True)
    login(setup, "admin")
    for t in m.ReportTemplate.select():
        assert setup.get(f"/admin/templates/{t.id}/preview").status_int == 200, t.name
