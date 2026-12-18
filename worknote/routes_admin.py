"""管理画面：設定・職員・部署・マスタ・帳票テンプレート・定型文・業種パック・ログ・バックアップ"""
import datetime as dt
import json

from bottle import abort, request, response

from . import ai, backup, csvio, forms
from . import models as m
from . import packs as packmod
from .core import audit, get_setting, hash_password, loaded_plugins, set_setting
from .web import (
    admin_required, app, client_ip, flash, get_or_404, go, int_or, json_out, render,
)


@app.get("/admin")
@admin_required
def admin_index(user):
    stats = dict(
        users=m.User.select().where(m.User.active == True).count(),  # noqa
        reports=m.Report.select().count(),
        templates=m.ReportTemplate.select().where(m.ReportTemplate.active == True).count(),  # noqa
        masters=m.MasterItem.select().count(),
        attachments=m.Attachment.select().count(),
    )
    return render("admin/index.html", stats=stats, plugins=loaded_plugins)


# ------------------------------------------------------------------ 設定
@app.route("/admin/settings", method=["GET", "POST"])
@admin_required
def admin_settings(user):
    if request.method == "POST":
        f = request.forms
        set_setting("org_name", f.getunicode("org_name", "").strip())
        set_setting("pdf_company_info", f.getunicode("pdf_company_info", ""))
        set_setting("customer_footer", f.getunicode("customer_footer", ""))
        steps = [s.strip() for s in f.getunicode("approval_steps", "").replace("、", ",").split(",") if s.strip()]
        set_setting("approval_steps", steps)
        for k in ("default_hourly_cost", "photo_max_px", "photo_retention_days", "share_link_days",
                  "attendance_gap_minutes", "week_start"):
            set_setting(k, int_or(f.get(k), 0))
        set_setting("share_allow_photos", bool(f.get("share_allow_photos")))
        set_setting("strip_exif", bool(f.get("strip_exif")))
        set_setting("allow_edit_after_approve", bool(f.get("allow_edit_after_approve")))
        set_setting("reporter_visibility", f.get("reporter_visibility", "department"))
        set_setting("unsubmitted_workdays", [int(x) for x in request.forms.getall("workdays")])
        import re as _re
        bc = f.get("brand_color", "")
        if _re.fullmatch(r"#[0-9a-fA-F]{6}", bc or ""):
            set_setting("brand_color", bc)
        for k in ("auto_tasks_on_request", "auto_remind", "auto_digest", "auto_backup", "password_require_mixed"):
            set_setting(k, bool(f.get(k)))
        for k, lo, hi in (("backup_keep", 1, 365), ("idle_logout_minutes", 0, 600), ("password_min_length", 8, 64),
                          ("lockout_threshold", 3, 50), ("lockout_minutes", 1, 1440)):
            set_setting(k, max(lo, min(hi, int_or(f.get(k), lo))))
        set_setting("require_2fa_roles", [r for r in request.forms.getall("require_2fa_roles") if r in m.ROLES])
        smtp = get_setting("smtp")
        smtp.update(host=f.getunicode("smtp_host", "").strip(), port=int_or(f.get("smtp_port"), 587),
                    user=f.getunicode("smtp_user", "").strip(), tls=bool(f.get("smtp_tls")),
                    **{"from": f.getunicode("smtp_from", "").strip()})
        if f.getunicode("smtp_password"):
            smtp["password"] = f.getunicode("smtp_password")
        set_setting("smtp", smtp)
        audit(user, "settings.update", "", {k: v for k, v in f.items() if "password" not in k and k != "_csrf"}, client_ip())
        flash("設定を保存しました")
        go("/admin/settings")
    from .security import policy
    sec = {k: policy(k) for k in ("password_min_length", "password_require_mixed", "lockout_threshold",
                                  "lockout_minutes", "require_2fa_roles", "idle_logout_minutes")}
    return render("admin/settings.html", s={k: get_setting(k) for k in (
        "org_name", "pdf_company_info", "customer_footer", "approval_steps", "default_hourly_cost",
        "photo_max_px", "photo_retention_days", "share_link_days", "attendance_gap_minutes", "week_start",
        "strip_exif", "share_allow_photos", "allow_edit_after_approve", "unsubmitted_workdays", "smtp", "brand_color",
        "auto_tasks_on_request", "auto_backup", "backup_keep", "tasks_last_run")},
        sec=sec, auto_remind=get_setting("auto_remind", True), auto_digest=get_setting("auto_digest", True),
        reporter_visibility=get_setting("reporter_visibility", "department"))


@app.post("/admin/settings/test-mail")
@admin_required
def admin_test_mail(user):
    from .mailer import MailError, send_mail
    try:
        send_mail(request.forms.getunicode("to") or user.email, "WorkNote テストメール", "メール送信の設定は正常です。")
        flash("テストメールを送信しました")
    except MailError as e:
        flash(f"送信できませんでした：{e}", "danger")
    go("/admin/settings")


@app.route("/admin/ai", method=["GET", "POST"])
@admin_required
def admin_ai(user):
    c = get_setting("ai")
    result = None
    if request.method == "POST":
        f = request.forms
        c.update(enabled=bool(f.get("enabled")), endpoint=f.getunicode("endpoint", "").strip(),
                 model=f.getunicode("model", "").strip(), mask_names=bool(f.get("mask_names")),
                 timeout=int_or(f.get("timeout"), 60),
                 send_audiences=request.forms.getall("send_audiences") or ["both"],
                 send_field_types=request.forms.getall("send_field_types"))
        if f.getunicode("api_key") == "-":
            c["api_key"] = ""
        elif f.getunicode("api_key"):
            c["api_key"] = f.getunicode("api_key").strip()
        set_setting("ai", c)
        audit(user, "settings.ai", "", {k: v for k, v in c.items() if k != "api_key"}, client_ip())
        if f.get("test"):
            try:
                result = "接続成功：" + ai.chat("短く答えてください。", "「接続テストOK」とだけ返してください。", 20)
            except ai.AIError as e:
                result = f"接続失敗：{e}"
        else:
            flash("AI設定を保存しました")
            go("/admin/ai")
    return render("admin/ai.html", c=c, result=result)


# ------------------------------------------------------------------ 職員
@app.get("/admin/users")
@admin_required
def admin_users(user):
    if request.query.get("format") == "csv":
        response.content_type = "text/csv; charset=utf-8"
        response.set_header("Content-Disposition", "attachment; filename=users.csv")
        return csvio.users_to_csv()
    users = list(m.User.select().order_by(m.User.active.desc(), m.User.department, m.User.kana, m.User.name))
    return render("admin/users.html", users=users)


@app.route("/admin/users/new", method=["GET", "POST"])
@app.route("/admin/users/<uid:int>", method=["GET", "POST"])
@admin_required
def admin_user_edit(user, uid=None):
    u = get_or_404(m.User, uid) if uid else m.User(role="reporter", active=True, daily_required=True)
    error = None
    if request.method == "POST":
        f = request.forms
        u.username = f.getunicode("username", "").strip()
        u.name = f.getunicode("name", "").strip()
        u.kana = f.getunicode("kana", "").strip()
        u.email = f.getunicode("email", "").strip()
        u.role = f.get("role") if f.get("role") in m.ROLES else "reporter"
        u.department = int_or(f.get("department"))
        u.active = bool(f.get("active"))
        u.daily_required = bool(f.get("daily_required"))
        u.hourly_cost = int_or(f.get("hourly_cost"), 0)
        u.title = f.getunicode("title", "").strip()
        u.staff_no = f.getunicode("staff_no", "").strip()
        dup = m.User.select().where(m.User.username == u.username, m.User.id != (u.id or 0)).exists()
        if not u.username or not u.name:
            error = "ユーザーIDと氏名は必須です"
        elif dup:
            error = "そのユーザーIDは使われています"
        elif uid == user.id and (not u.active or u.role != "admin"):
            error = "自分自身の管理者権限は外せません"
        else:
            if f.getunicode("password"):
                from .security import check_password_policy
                error = check_password_policy(f.getunicode("password"), u.username)
                if not error:
                    u.password_hash = hash_password(f.getunicode("password"))
                    # 管理者が設定した仮パスワードは、本人が次回ログイン時に変更する
                    u.must_change_password = bool(f.get("must_change")) and u.id != user.id
                    u.password_changed_at = m.now()
        if not error:
            u.save()
            m.UserScope.delete().where(m.UserScope.user == u).execute()
            for d in request.forms.getall("scope_depts"):
                m.UserScope.create(user=u, department=int_or(d))
            for mi in request.forms.getall("scope_masters"):
                m.UserScope.create(user=u, master_item=int_or(mi))
            if not u.active or f.getunicode("password"):
                m.Session.delete().where(m.Session.user == u).execute()
            audit(user, "user.save", u.username, {"role": u.role, "active": u.active}, client_ip())
            flash("保存しました")
            go("/admin/users")
    scopes = list(m.UserScope.select().where(m.UserScope.user == u)) if u.id else []
    return render("admin/user_form.html", u=u, error=error,
                  departments=list(m.Department.select().order_by(m.Department.sort)),
                  masters=list(m.MasterItem.select().join(m.MasterType).order_by(m.MasterType.sort, m.MasterItem.name)),
                  scope_depts={s.department_id for s in scopes if s.department_id},
                  scope_masters={s.master_item_id for s in scopes if s.master_item_id})


@app.post("/admin/users/<uid:int>/unlock")
@admin_required
def admin_user_unlock(uid, user):
    u = get_or_404(m.User, uid)
    u.locked_until = None
    u.failed_logins = 0
    if request.forms.get("reset_2fa"):
        u.totp_enabled = False
        u.totp_secret = ""
    if request.forms.get("logout") or request.forms.get("reset_2fa"):
        m.Session.delete().where(m.Session.user == u).execute()
    u.save()
    audit(user, "user.unlock", u.username, {k: v for k, v in request.forms.items() if k != "_csrf"}, client_ip())
    flash("処理しました")
    go(f"/admin/users/{uid}")


@app.post("/admin/users/import")
@admin_required
def admin_users_import(user):
    up = request.files.get("file")
    if not up:
        go("/admin/users")
    try:
        c, u, errors = csvio.import_users(up.file.read())
        audit(user, "user.import", "", {"created": c, "updated": u}, client_ip())
        flash(f"追加 {c}名 / 更新 {u}名" + (f"（エラー: {' / '.join(errors[:5])}）" if errors else ""),
              "warning" if errors else "success")
    except ValueError as e:
        flash(str(e), "danger")
    go("/admin/users")


# ------------------------------------------------------------------ 部署
@app.route("/admin/departments", method=["GET", "POST"])
@admin_required
def admin_departments(user):
    if request.method == "POST":
        f = request.forms
        if f.get("action") == "add" and f.getunicode("name", "").strip():
            m.Department.create(name=f.getunicode("name").strip(), code=f.getunicode("code", ""),
                                sort=m.Department.select().count())
        elif f.get("action") == "save":
            d = get_or_404(m.Department, int_or(f.get("id"), 0))
            d.name = f.getunicode("name", d.name).strip()
            d.code = f.getunicode("code", "")
            d.sort = int_or(f.get("sort"), d.sort)
            d.active = bool(f.get("active"))
            d.save()
        audit(user, "department." + f.get("action", ""), f.getunicode("name", ""), "", client_ip())
        flash("保存しました")
        go("/admin/departments")
    depts = list(m.Department.select().order_by(m.Department.sort, m.Department.id))
    counts = {d.id: m.User.select().where(m.User.department == d).count() for d in depts}
    return render("admin/departments.html", depts=depts, counts=counts)


# ------------------------------------------------------------------ マスタ（集計軸）
@app.get("/admin/masters")
@admin_required
def admin_masters(user):
    if request.query.get("format") == "csv":
        response.content_type = "text/csv; charset=utf-8"
        response.set_header("Content-Disposition", "attachment; filename=masters.csv")
        return csvio.masters_to_csv()
    types = list(m.MasterType.select().order_by(m.MasterType.sort, m.MasterType.id))
    tid = int_or(request.query.get("type")) or (types[0].id if types else None)
    cur = m.MasterType.get_or_none(m.MasterType.id == tid) if tid else None
    items = list(m.MasterItem.select().where(m.MasterItem.type == cur)
                 .order_by(m.MasterItem.active.desc(), m.MasterItem.sort, m.MasterItem.code, m.MasterItem.name)) if cur else []
    return render("admin/masters.html", types=types, cur=cur, items=items,
                  departments=list(m.Department.select().order_by(m.Department.sort)))


@app.post("/admin/masters/type")
@admin_required
def admin_master_type(user):
    f = request.forms
    key = f.getunicode("key", "").strip()
    if f.get("id"):
        t = get_or_404(m.MasterType, int_or(f.get("id"), 0))
    else:
        if not forms.KEY_RE.match(key):
            flash("種別キーは半角英字で始まる英数字にしてください", "danger")
            go("/admin/masters")
        if m.MasterType.get_or_none(m.MasterType.key == key):
            flash("その種別キーは既にあります", "danger")
            go("/admin/masters")
        t = m.MasterType(key=key, sort=m.MasterType.select().count())
    t.name = f.getunicode("name", "").strip() or key
    t.is_customer = bool(f.get("is_customer"))
    t.has_plan = bool(f.get("has_plan"))
    t.save()
    audit(user, "master_type.save", t.key, "", client_ip())
    flash("保存しました")
    go(f"/admin/masters?type={t.id}")


@app.post("/admin/masters/item")
@admin_required
def admin_master_item(user):
    f = request.forms
    t = get_or_404(m.MasterType, int_or(f.get("type"), 0))
    it = get_or_404(m.MasterItem, int_or(f.get("id"), 0)) if f.get("id") else m.MasterItem(type=t)
    it.name = f.getunicode("name", "").strip()
    if not it.name:
        flash("名称を入力してください", "danger")
        go(f"/admin/masters?type={t.id}")
    it.code = f.getunicode("code", "").strip()
    it.email = f.getunicode("email", "").strip()
    it.address = f.getunicode("address", "").strip()
    it.department = int_or(f.get("department"))
    try:
        it.planned_hours = float(f.get("planned_hours") or 0)
    except ValueError:
        it.planned_hours = 0
    it.budget = int_or(f.get("budget"), 0)
    it.active = bool(f.get("active")) if f.get("id") else True
    it.save()
    audit(user, "master.save", f"{t.key}:{it.name}", "", client_ip())
    flash("保存しました")
    go(f"/admin/masters?type={t.id}")


@app.post("/admin/masters/import")
@admin_required
def admin_masters_import(user):
    up = request.files.get("file")
    if up:
        try:
            c, u, errors = csvio.import_masters(up.file.read())
            audit(user, "master.import", "", {"created": c, "updated": u}, client_ip())
            flash(f"追加 {c}件 / 更新 {u}件" + (f"（エラー: {' / '.join(errors[:5])}）" if errors else ""),
                  "warning" if errors else "success")
        except ValueError as e:
            flash(str(e), "danger")
    go("/admin/masters")


# ------------------------------------------------------------------ 帳票テンプレート
@app.get("/admin/templates")
@admin_required
def admin_templates(user):
    tpls = list(m.ReportTemplate.select().order_by(m.ReportTemplate.active.desc(), m.ReportTemplate.sort,
                                                   m.ReportTemplate.id))
    counts = {t.id: m.Report.select().where(m.Report.template == t).count() for t in tpls}
    return render("admin/templates.html", tpls=tpls, counts=counts, depts=list(m.Department.select()))


@app.route("/admin/templates/new", method=["GET", "POST"])
@app.route("/admin/templates/<tid:int>", method=["GET", "POST"])
@admin_required
def admin_template_edit(user, tid=None):
    tpl = get_or_404(m.ReportTemplate, tid) if tid else None
    if request.method == "POST":
        b = request.json or {}
        try:
            schema = forms.clean_schema(b.get("schema") or {})
            forms.validate_schema(schema)
        except forms.SchemaError as e:
            return json_out({"ok": False, "error": str(e)}, 422)
        meta = b.get("meta") or {}
        if not meta.get("name"):
            return json_out({"ok": False, "error": "帳票名を入力してください"}, 422)
        with m.db.atomic():
            if tpl is None:
                tpl = m.ReportTemplate(sort=m.ReportTemplate.select().count())
            tpl.name = meta["name"][:100]
            tpl.kind = meta.get("kind") if meta.get("kind") in m.KINDS else "daily"
            tpl.description = meta.get("description", "")
            tpl.active = bool(meta.get("active", True))
            tpl.customer_report = bool(meta.get("customer_report"))
            steps = meta.get("approval_steps")
            if steps == "default" or steps is None:
                tpl.approval_steps = None
            else:
                tpl.approval_steps = [s.strip() for s in str(steps).replace("、", ",").split(",") if s.strip()]
            tpl.departments = [int(x) for x in meta.get("departments") or []] or None
            tpl.scope = "department" if meta.get("scope") == "department" else "personal"
            rule = meta.get("rule") or {}
            if rule.get("freq") in ("daily", "weekly", "monthly"):
                tpl.submit_rule = {"freq": rule["freq"],
                                   "weekdays": sorted({int(x) for x in rule.get("weekdays") or [] if str(x).isdigit()}),
                                   "due_days": max(0, min(31, int(rule.get("due_days") or 0))),
                                   "roles": [r for r in rule.get("roles") or [] if r in m.ROLES],
                                   "departments": [int(x) for x in rule.get("departments") or []]}
            else:
                tpl.submit_rule = {"freq": "none"}
            tpl.save()
            latest = tpl.latest()
            layout = b.get("pdf_layout")
            # 版管理：既に報告で使われている版を変える場合は新しい版を作る
            used = latest and m.Report.select().where(m.Report.tversion == latest).exists()
            if latest and not used:
                latest.schema = schema
                latest.pdf_layout = layout
                latest.created_by = user
                latest.save()
                ver = latest.version
            elif latest and forms.clean_schema(latest.schema) == schema and (latest.pdf_layout or {}) == (layout or {}):
                ver = latest.version
            else:
                ver = (latest.version + 1) if latest else 1
                m.TemplateVersion.create(template=tpl, version=ver, schema=schema, pdf_layout=layout,
                                         created_by=user, note=b.get("note", ""))
            tpl.current_version = ver
            pk = forms.primary_master_key(schema)
            tpl.primary_master = next((f["master"] for f in schema["fields"] if f["key"] == pk), "") if pk else ""
            tpl.save()
        audit(user, "template.save", tpl.name, {"version": ver}, client_ip())
        return json_out({"ok": True, "id": tpl.id, "version": ver})
    tv = tpl.latest() if tpl else None
    versions = list(tpl.versions.order_by(m.TemplateVersion.version.desc())) if tpl else []
    return render("admin/template_edit.html", tpl=tpl, tv=tv, versions=versions,
                  mtypes=list(m.MasterType.select().order_by(m.MasterType.sort)),
                  mtype_names={t.key: t.name for t in m.MasterType.select()},
                  departments=list(m.Department.select().order_by(m.Department.sort)),
                  default_steps=get_setting("approval_steps"))


@app.post("/admin/templates/<tid:int>/copy")
@admin_required
def admin_template_copy(tid, user):
    src = get_or_404(m.ReportTemplate, tid)
    tv = src.latest()
    new = m.ReportTemplate.create(name=src.name + "（コピー）", kind=src.kind, description=src.description,
                                  approval_steps=src.approval_steps, customer_report=src.customer_report,
                                  primary_master=src.primary_master, sort=m.ReportTemplate.select().count())
    m.TemplateVersion.create(template=new, version=1, schema=tv.schema, pdf_layout=tv.pdf_layout, created_by=user)
    audit(user, "template.copy", new.name, "", client_ip())
    go(f"/admin/templates/{new.id}")


@app.get("/admin/templates/<tid:int>/preview")
@admin_required
def admin_template_preview(tid, user):
    from .routes_reports import masters_for_schema, phrases_for
    tpl = get_or_404(m.ReportTemplate, tid)
    tv = tpl.latest()
    data = forms.initial_data(tv.schema, user)
    return render("report_form.html", tpl=tpl, tv=tv, schema=tv.schema, data=data, report=None,
                  report_date=dt.date.today(), period=None, masters=masters_for_schema(tv.schema),
                  phrases=phrases_for(tpl), attachments={}, handover=[], patterns=[], prev=None,
                  timer=None, preview=True, last_reject=None, ai_enabled=False, photo_max=1600)


@app.post("/admin/templates/import")
@admin_required
def admin_template_import(user):
    """CSV/Excelの列見出しから帳票の雛形を作る（既存Excel様式の移行補助）"""
    up = request.files.get("file")
    if not up:
        go("/admin/templates")
    try:
        rows = csvio.read_csv(up.file.read())
    except ValueError as e:
        flash(str(e), "danger")
        go("/admin/templates")
    heads = list(rows[0].keys()) if rows else []
    if not heads:
        flash("見出し行を読み取れませんでした", "danger")
        go("/admin/templates")
    fields = []
    for i, h in enumerate(heads):
        vals = [r.get(h, "") for r in rows[:200] if r.get(h)]
        ftype = "text"
        if vals and all(_is_date(v) for v in vals):
            ftype = "date"
        elif vals and all(_is_num(v) for v in vals):
            ftype = "number"
        elif vals and len(set(vals)) <= 6 and len(vals) >= 5:
            ftype = "select"
        elif any(len(v) > 40 or "\n" in v for v in vals):
            ftype = "textarea"
        f = {"key": f"f{i + 1}", "label": h, "type": ftype}
        if ftype == "select":
            f["options"] = sorted(set(vals))
        if ftype == "date" and i == 0:
            f["key"] = "work_date"
            f["default"] = "today"
        fields.append(f)
    tpl = m.ReportTemplate.create(name=(up.raw_filename.rsplit(".", 1)[0] or "取込帳票")[:60],
                                  kind="daily", sort=m.ReportTemplate.select().count())
    m.TemplateVersion.create(template=tpl, version=1, schema={"fields": fields}, created_by=user,
                             note="CSV見出しから作成")
    audit(user, "template.from_csv", tpl.name, {"fields": len(fields)}, client_ip())
    flash(f"{len(fields)}項目の帳票を作成しました。種類や必須設定を確認してください。")
    go(f"/admin/templates/{tpl.id}")


@app.post("/admin/templates/<tid:int>/import-reports")
@admin_required
def admin_template_import_reports(tid, user):
    tpl = get_or_404(m.ReportTemplate, tid)
    up = request.files.get("file")
    if up:
        try:
            n, errors = csvio.import_reports(up.file.read(), tpl, user)
            audit(user, "report.import", tpl.name, {"rows": n, "errors": len(errors)}, client_ip())
            flash(f"{n}件の報告を取り込みました" + (f"（エラー {len(errors)}件: {' / '.join(errors[:3])}）" if errors else ""),
                  "warning" if errors else "success")
        except ValueError as e:
            flash(str(e), "danger")
    go(f"/admin/templates/{tid}")


def _is_date(v):
    try:
        dt.date.fromisoformat(v.replace("/", "-"))
        return True
    except ValueError:
        return False


def _is_num(v):
    try:
        float(v.replace(",", ""))
        return True
    except ValueError:
        return False


# ------------------------------------------------------------------ 定型文
@app.route("/admin/phrases", method=["GET", "POST"])
@admin_required
def admin_phrases(user):
    if request.method == "POST":
        f = request.forms
        if f.get("delete"):
            m.Phrase.delete().where(m.Phrase.id == int_or(f.get("delete"), 0)).execute()
        else:
            for line in f.getunicode("texts", "").splitlines():
                if line.strip():
                    m.Phrase.create(template=int_or(f.get("template")), field_key=f.getunicode("field_key", "").strip(),
                                    text=line.strip())
        audit(user, "phrase.update", "", "", client_ip())
        go("/admin/phrases")
    return render("admin/phrases.html",
                  phrases=list(m.Phrase.select().order_by(m.Phrase.template, m.Phrase.field_key, m.Phrase.sort)),
                  templates=list(m.ReportTemplate.select().order_by(m.ReportTemplate.sort)))


# ------------------------------------------------------------------ 業種パック
@app.get("/admin/packs")
@admin_required
def admin_packs(user):
    return render("admin/packs.html", bundled=packmod.list_bundled(),
                  templates=list(m.ReportTemplate.select().order_by(m.ReportTemplate.sort)))


@app.post("/admin/packs/install")
@admin_required
def admin_pack_install(user):
    f = request.forms
    try:
        up = request.files.get("file")
        if up:
            data = json.loads(up.file.read().decode("utf-8-sig"))
        else:
            data = packmod.load_bundled(f.get("pack"))
        res = packmod.install(data, user, with_sample=bool(f.get("sample")), replace=bool(f.get("replace")))
        audit(user, "pack.install", data["pack"]["id"], res, client_ip())
        msg = f"「{data['pack']['name']}」を取り込みました：帳票 {len(res['templates'])}件"
        if res["skipped"]:
            msg += f"（同名のため見送り: {'、'.join(res['skipped'])}）"
        flash(msg)
    except (ValueError, OSError, KeyError, packmod.PackError) as e:
        flash(f"取り込めませんでした：{e}", "danger")
    go("/admin/packs")


@app.post("/admin/packs/export")
@admin_required
def admin_pack_export(user):
    f = request.forms
    ids = [int_or(x, 0) for x in request.forms.getall("templates")]
    if not ids:
        flash("書き出す帳票を選んでください", "danger")
        go("/admin/packs")
    pid = (f.getunicode("pack_id") or "custom").strip()
    data = packmod.export(ids, pid, f.getunicode("name") or "独自パック", f.getunicode("description", ""),
                          include_masters=bool(f.get("include_masters")))
    audit(user, "pack.export", pid, {"templates": ids}, client_ip())
    response.content_type = "application/json; charset=utf-8"
    response.set_header("Content-Disposition", f"attachment; filename=worknote-pack-{pid}.json")
    return json.dumps(data, ensure_ascii=False, indent=1)


# ------------------------------------------------------------------ 操作ログ
@app.get("/admin/audit")
@admin_required
def admin_audit(user):
    q = request.query
    qs = m.AuditLog.select()
    if q.get("user"):
        qs = qs.where(m.AuditLog.username == q.getunicode("user"))
    if q.get("action"):
        qs = qs.where(m.AuditLog.action.startswith(q.get("action")))
    if q.get("target"):
        qs = qs.where(m.AuditLog.target.contains(q.getunicode("target")))
    qs = qs.order_by(m.AuditLog.id.desc())
    if q.get("format") == "csv":
        response.content_type = "text/csv; charset=utf-8"
        response.set_header("Content-Disposition", "attachment; filename=audit.csv")
        return csvio.audit_to_csv(qs.limit(100000))
    page = max(1, int_or(q.get("page"), 1))
    return render("admin/audit.html", logs=list(qs.paginate(page, 100)), page=page, q=q)


# ------------------------------------------------------------------ バックアップ・取込
@app.get("/admin/backup")
@admin_required
def admin_backup(user):
    return render("admin/backup.html", backups=backup.list_backups(),
                  templates=list(m.ReportTemplate.select().order_by(m.ReportTemplate.sort)))


@app.post("/admin/backup/create")
@admin_required
def admin_backup_create(user):
    path = backup.create_backup(include_files=bool(request.forms.get("files")))
    audit(user, "backup.create", path, "", client_ip())
    flash("バックアップを作成しました")
    go("/admin/backup")


@app.get("/admin/backup/download/<name>")
@admin_required
def admin_backup_download(name, user):
    import os

    import bottle
    from .config import Config
    name = os.path.basename(name)
    if not name.endswith(".zip"):
        abort(404)
    audit(user, "backup.download", name, "", client_ip())
    return bottle.static_file(name, root=Config.BACKUP_DIR, download=name)


@app.post("/admin/schedules/import")
@admin_required
def admin_schedule_import(user):
    up = request.files.get("file")
    if up:
        try:
            n, errors = csvio.import_schedules(up.file.read())
            audit(user, "schedule.import", "", {"rows": n}, client_ip())
            flash(f"予定を{n}件取り込みました" + (f"（エラー: {' / '.join(errors[:5])}）" if errors else ""),
                  "warning" if errors else "success")
        except ValueError as e:
            flash(str(e), "danger")
    go("/admin/backup")
