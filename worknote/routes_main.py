"""ログイン・初期設定ウィザード・ダッシュボード・通知・個人設定"""
import datetime as dt

from bottle import abort, request, response

from . import models as m
from . import forms, packs, services
from .config import Config
from .core import audit, check_password, get_setting, hash_password, hooks, set_setting
from . import security
from .web import (
    COOKIE, app, client_ip, current_user, flash, go, int_or, json_out, login_required, login_user,
    logout_user, offline_key, render, secure_cookie,
)


def needs_setup():
    return not m.User.select().exists()


def get_demo_users_list():
    if not Config.DEMO_MODE:
        return []
    # 登録されているユーザー一覧を取得
    users_by_uname = {u.username: u for u in m.User.select().where(m.User.active == True)}

    # demo.pyのDEMO_USERSの補足テキスト情報（もしあれば）またはDB情報
    desc_map = {
        "sato": "総務部（日報・週報など）",
        "nurse": "3階東病棟 看護師(一般職員)",
        "nurse2": "3階東病棟 看護師",
        "chief": "3階東病棟 師長(承認者)",
        "yamada": "営業部 課長(承認者)",
        "tanaka": "営業部（日報・月報）",
        "ito": "営業部（営業日報）",
        "pt": "リハビリテーション科 理学療法士",
        "leader": "サービス部 課長(承認者)",
        "kato": "サービス部 作業員(清掃・点検報告)",
        "admin": "システム管理者(管理画面)",
        "viewer": "経営企画室 事務長(全体の確認・閲覧)",
    }

    # 優先順（可能なら代表的なロールを網羅）
    priority_order = ["nurse", "chief", "sato", "yamada", "tanaka", "kato", "pt", "admin", "viewer", "nurse2", "ito", "leader"]

    result = []
    # 優先順にあるユーザーを先に
    added = set()
    for un in priority_order:
        if un in users_by_uname:
            u = users_by_uname[un]
            dept_name = u.department.name if u.department else ""
            desc = desc_map.get(un)
            if not desc:
                parts = [p for p in [dept_name, u.title or u.role_label] if p]
                desc = " ".join(parts)
            result.append({
                "username": u.username,
                "name": u.name,
                "desc": desc,
                "initial": u.name[0] if u.name else u.username[0].upper(),
            })
            added.add(un)

    # その他DB内のユーザー
    for un, u in users_by_uname.items():
        if un not in added:
            dept_name = u.department.name if u.department else ""
            parts = [p for p in [dept_name, u.title or u.role_label] if p]
            desc = " ".join(parts)
            result.append({
                "username": u.username,
                "name": u.name,
                "desc": desc,
                "initial": u.name[0] if u.name else u.username[0].upper(),
            })
    return result


# ------------------------------------------------------------------ ログイン
@app.get("/login")
def login_form():
    if needs_setup():
        go("/setup")
    demo_users = get_demo_users_list() if Config.DEMO_MODE else []
    return render("login.html", next=request.query.get("next", ""), demo_users=demo_users)


def _safe_next(nxt):
    return nxt if nxt and nxt.startswith("/") and not nxt.startswith("//") else "/"


@app.post("/login/demo")
def login_demo():
    if not Config.DEMO_MODE:
        go("/login")
    username = request.forms.getunicode("username", "").strip()
    nxt = _safe_next(request.forms.getunicode("next", ""))
    shared = bool(request.forms.get("shared"))
    u = m.User.get_or_none(m.User.username == username, m.User.active == True)
    if not u:
        return render("login.html", error="デモユーザーが見つかりません。", next=nxt, demo_users=get_demo_users_list())
    login_user(u, shared=shared)
    audit(u, "login.demo", u.username, {"shared": shared}, client_ip())
    go(nxt)


@app.post("/login")
def login_post():
    username = request.forms.getunicode("username", "").strip()
    password = request.forms.getunicode("password", "")
    nxt = _safe_next(request.forms.getunicode("next", ""))
    shared = bool(request.forms.get("shared"))
    u = m.User.get_or_none(m.User.username == username)
    if u and security.is_locked(u):
        audit(None, "login.locked", username, "", client_ip())
        return render("login.html", error=f"ログインの失敗が続いたため一時的にロックしています。"
                      f"{u.locked_until:%H:%M} 以降に再度お試しいただくか、管理者に解除を依頼してください。",
                      next=nxt, username=username)
    if not u or not u.active or not check_password(password, u.password_hash):
        if u and u.active:
            security.record_failure(u)
        audit(None, "login.fail", username, "", client_ip())
        return render("login.html", error="ユーザーIDまたはパスワードが違います。", next=nxt, username=username)
    if u.totp_enabled:
        response.set_cookie("wn_mfa", security.pending_token(u, shared), path=Config.BASE_PATH + "/", httponly=True,
                            secure=secure_cookie(),
                            samesite="lax", max_age=300)
        return render("login_2fa.html", next=nxt)
    security.record_success(u)
    login_user(u, shared=shared)
    audit(u, "login", u.username, {"shared": shared}, client_ip())
    go(nxt)


@app.post("/login/2fa")
def login_2fa():
    u, shared = security.read_pending(request.get_cookie("wn_mfa") or "")
    nxt = _safe_next(request.forms.getunicode("next", ""))
    if not u or not u.active:
        return render("login.html", error="時間が経過しました。もう一度ログインしてください。", next=nxt)
    if security.is_locked(u):
        return render("login.html", error="ロック中です。しばらくしてからお試しください。", next=nxt)
    if not security.verify_totp(u.totp_secret, request.forms.get("code", "")):
        security.record_failure(u)
        audit(None, "login.2fa_fail", u.username, "", client_ip())
        return render("login_2fa.html", error="確認コードが違います。認証アプリの最新の6桁を入力してください。", next=nxt)
    response.delete_cookie("wn_mfa", path=Config.BASE_PATH + "/")
    security.record_success(u)
    login_user(u, shared=shared)
    audit(u, "login", u.username, {"2fa": True, "shared": shared}, client_ip())
    go(nxt)


@app.route("/logout", method=["GET", "POST"])
def logout():
    u = current_user()
    if u:
        audit(u, "logout", u.username, "", client_ip())
    logout_user()
    if request.query.get("idle"):
        flash("一定時間操作がなかったため、ログアウトしました。", "info")
    go("/login")


# ------------------------------------------------------------------ 初期設定ウィザード
@app.get("/setup")
def setup_form():
    if not needs_setup():
        go("/")
    return render("setup.html", bundled=packs.list_bundled(), step=1)


@app.post("/setup")
def setup_post():
    from urllib.parse import urlsplit
    if (client_ip() not in ("127.0.0.1", "::1", "") or
            urlsplit(request.url).hostname not in ("127.0.0.1", "::1", "localhost")):
        abort(403, "初期設定はローカル環境か、管理コマンド create-admin から行ってください")
    if not needs_setup():
        go("/")
    f = request.forms
    org = f.getunicode("org_name", "").strip()
    username = f.getunicode("admin_username", "").strip()
    name = f.getunicode("admin_name", "").strip()
    pw = f.getunicode("admin_password", "")
    errors = []
    if not org:
        errors.append("事業所名を入力してください")
    if not username or not name:
        errors.append("管理者のユーザー名と氏名を入力してください")
    pw_err = security.check_password_policy(pw, username)
    if pw_err:
        errors.append(pw_err)
    staff_pw = f.getunicode("staff_password", "")
    staff_error = staff_pw and security.check_password_policy(staff_pw)
    if staff_error:
        errors.append("職員の初期パスワード：" + staff_error)
    chosen = request.forms.getall("packs") or ["general"]
    try:
        selected = [packs.load_bundled(pid) for pid in chosen]
        for pack in selected:
            packs.validate_pack(pack)
    except (OSError, ValueError):
        errors.append("選択した業種パックを読み込めません")
    if errors:
        return render("setup.html", bundled=packs.list_bundled(), errors=errors, form=f)
    with m.db.atomic():
        set_setting("org_name", org)
        depts = {}
        for i, line in enumerate(f.getunicode("departments", "").splitlines()):
            line = line.strip()
            if line:
                depts[line] = m.Department.create(name=line, sort=i)
        first_dept = next(iter(depts.values()), None)
        admin = m.User.create(username=username, name=name, password_hash=hash_password(pw), role="admin",
                              department=first_dept, daily_required=False)
        # 職員: 1行1名「ユーザー名,氏名,部署,権限」
        created_staff = []
        for line in f.getunicode("staff", "").splitlines():
            cols = [c.strip() for c in line.replace("，", ",").replace("\t", ",").split(",")]
            if len(cols) < 2 or not cols[0]:
                continue
            role = {"報告者": "reporter", "承認者": "approver", "閲覧者": "viewer", "管理者": "admin"}.get(
                cols[3] if len(cols) > 3 else "", cols[3] if len(cols) > 3 and cols[3] in m.ROLES else "reporter")
            dept = None
            if len(cols) > 2 and cols[2]:
                dept = depts.get(cols[2]) or m.Department.create(name=cols[2])
                depts[cols[2]] = dept
            if m.User.get_or_none(m.User.username == cols[0]):
                continue
            created_staff.append(m.User.create(
                username=cols[0], name=cols[1], department=dept, role=role,
                password_hash=hash_password(staff_pw) if staff_pw else "", must_change_password=bool(staff_pw)))
        for pack in selected:
            packs.install(pack, admin, with_sample=bool(f.get("sample_masters")))
        set_setting("setup_done", True)
        audit(admin, "setup", org, {"packs": chosen, "staff": len(created_staff)}, client_ip())
    login_user(admin)
    flash("初期設定が完了しました。まずは「新しい報告」から日報を書いてみましょう。")
    go("/")


# ------------------------------------------------------------------ ダッシュボード
@app.get("/")
@login_required()
def dashboard(user):
    today = dt.date.today()
    my_drafts = list(m.Report.select().where(m.Report.author == user, m.Report.status.in_(["draft", "rejected"]))
                     .order_by(m.Report.updated_at.desc()).limit(10))
    my_recent = list(m.Report.select().where(m.Report.author == user, m.Report.status.in_(["submitted", "approved"]))
                     .order_by(m.Report.report_date.desc(), m.Report.id.desc()).limit(5))
    templates = list(m.ReportTemplate.select().where(m.ReportTemplate.active == True)  # noqa
                     .order_by(m.ReportTemplate.sort, m.ReportTemplate.id))
    templates = [t for t in templates if not t.departments or user.department_id in t.departments
                 or user.role == "admin"]
    schedules = list(m.Schedule.select().where(m.Schedule.user == user, m.Schedule.date == today)
                     .order_by(m.Schedule.start_time))
    timer = m.WorkTimer.get_or_none(m.WorkTimer.user == user, m.WorkTimer.ended_at.is_null())
    patterns = list(m.Pattern.select().where((m.Pattern.user == user) | (m.Pattern.user.is_null()))
                    .order_by(m.Pattern.name).limit(8))
    issues = services.open_issues_for(user, 8)
    submitted_today = m.Report.select().where(m.Report.author == user, m.Report.report_date == today,
                                              m.Report.status != "draft").exists()
    duties = services.my_obligations(user, today)
    ym = today.strftime("%Y-%m")
    kpis = services.kpi_progress(ym, user=user)
    if user.department_id:
        kpis += services.kpi_progress(ym, department=user.department_id)
    ctx = dict(my_drafts=my_drafts, my_recent=my_recent, templates=templates, schedules=schedules,
               timer=timer, patterns=patterns, issues=issues, submitted_today=submitted_today,
               duties=duties, kpis=kpis[:4], fmt=forms.fmt_num)
    if user.role in ("approver", "admin"):
        pend = [r for r in services.visible_reports(user, m.Report.select())
                .where(m.Report.status == "submitted").order_by(m.Report.submitted_at) if services.can_approve(user, r)]
        ctx["pending"] = pend[:10]
        ctx["pending_count"] = len(pend)
    if user.role in ("approver", "viewer", "admin"):
        y = today - dt.timedelta(days=1)
        while y.weekday() not in (get_setting("unsubmitted_workdays") or [0, 1, 2, 3, 4]) and (today - y).days < 7:
            y -= dt.timedelta(days=1)
        ctx["unsub_date"] = y
        miss = services.missing(y, viewer=user)
        ctx["missing"] = miss
        from .routes_team import unread_count
        ctx["team_unread"] = unread_count(user)
        recent = list(services.visible_reports(user, m.Report.select()).where(
            m.Report.status != "draft", m.Report.author != user).order_by(m.Report.submitted_at.desc()).limit(5))
        read = {x.report_id for x in m.ReadMark.select().where(m.ReadMark.user == user,
                                                               m.ReadMark.report.in_([r.id for r in recent] or [0]))}
        ctx["team_recent"] = [(r, services.report_digest(r, 80), r.id in read) for r in recent]
        ctx["urgent"] = [i for i in services.open_issues_for(user, 30) if i.priority == "high"]
        ctx["week_stats"] = services.aggregate(user, today - dt.timedelta(days=6), today, axis="date")
        ctx["top_masters"] = services.aggregate(user, today.replace(day=1), today, axis="master")[:6]
    ctx["plugin_cards"] = [c for c in hooks.fire("dashboard_cards", user=user) if c]
    return render("dashboard.html", **ctx)


# ------------------------------------------------------------------ 通知
@app.get("/notifications")
@login_required()
def notifications(user):
    items = list(m.Notification.select().where(m.Notification.user == user)
                 .order_by(m.Notification.created_at.desc()).limit(100))
    return render("notifications.html", items=items)


@app.post("/notifications/read")
@login_required()
def notifications_read(user):
    m.Notification.update(read=True).where(m.Notification.user == user).execute()
    go("/notifications")


@app.get("/n/<nid:int>")
@login_required()
def notification_open(nid, user):
    n = m.Notification.get_or_none(m.Notification.id == nid, m.Notification.user == user)
    if not n:
        go("/notifications")
    n.read = True
    n.save()
    go(n.link or "/notifications")


@app.get("/api/notifications/count")
@login_required()
def notification_count(user):
    return json_out({"unread": m.Notification.select().where(
        m.Notification.user == user, m.Notification.read == False).count()})  # noqa


@app.get("/api/csrf")
@login_required()
def api_csrf(user):
    from .web import csrf_token
    return json_out({"csrf": csrf_token(), "offlineKey": offline_key(user)})


# ------------------------------------------------------------------ 個人設定
@app.route("/me", method=["GET", "POST"])
@login_required()
def me(user):
    msg = err = None
    if request.method == "POST":
        f = request.forms
        user.email = f.getunicode("email", "").strip()
        user.save()
        msg = "保存しました"
    patterns = list(m.Pattern.select().where(m.Pattern.user == user).order_by(m.Pattern.name))
    return render("me.html", msg=msg, err=err, patterns=patterns)


# ------------------------------------------------------------------ パスワード・2段階認証
@app.route("/me/security", method=["GET", "POST"])
@login_required()
def me_security(user):
    msg = err = None
    f = request.forms
    secret = None
    if request.method == "POST":
        act = f.get("action")
        if act == "password":
            new = f.getunicode("new", "")
            if user.password_hash and not check_password(f.getunicode("current", ""), user.password_hash):
                err = "現在のパスワードが違います"
            elif new != f.getunicode("confirm"):
                err = "確認用パスワードが一致しません"
            elif user.password_hash and check_password(new, user.password_hash):
                err = "今と同じパスワードは使えません"
            else:
                err = security.check_password_policy(new, user.username)
            if not err:
                user.password_hash = hash_password(new)
                user.must_change_password = False
                user.password_changed_at = m.now()
                user.save()
                # 他の端末のログインを終了
                cur = request.get_cookie(COOKIE)
                m.Session.delete().where(m.Session.user == user, m.Session.token != cur).execute()
                audit(user, "user.password", user.username, "", client_ip())
                msg = "パスワードを変更しました。ほかの端末のログインは終了しました。"
        elif act == "2fa_start" and not user.totp_enabled:
            secret = security.new_secret()
        elif act == "2fa_confirm" and not user.totp_enabled:
            secret = f.get("secret", "")
            if security.verify_totp(secret, f.get("code", "")):
                user.totp_secret = secret
                user.totp_enabled = True
                user.save()
                m.Session.delete().where(m.Session.user == user, m.Session.token != request.get_cookie(COOKIE)).execute()
                audit(user, "user.2fa_on", user.username, "", client_ip())
                msg = "2段階認証を有効にしました。次回のログインから確認コードが必要です。"
                secret = None
            else:
                err = "確認コードが違います。認証アプリに表示されている6桁を入力してください。"
        elif act == "2fa_off":
            if security.requires_2fa(user):
                err = "あなたの権限では2段階認証が必須のため、無効にできません。"
            elif not check_password(f.getunicode("current", ""), user.password_hash):
                err = "パスワードが違います"
            else:
                user.totp_enabled = False
                user.totp_secret = ""
                user.save()
                audit(user, "user.2fa_off", user.username, "", client_ip())
                msg = "2段階認証を無効にしました。"
        elif act == "logout_others":
            cur = request.get_cookie(COOKIE)
            n = m.Session.delete().where(m.Session.user == user, m.Session.token != cur).execute()
            msg = f"ほかの端末のログイン（{n}件）を終了しました。"
    sessions = list(m.Session.select().where(m.Session.user == user, m.Session.expires_at > m.now())
                    .order_by(m.Session.last_seen.desc()))
    issuer = get_setting("org_name") or "WorkNote"
    return render("me_security.html", msg=msg, err=err, secret=secret,
                  uri=security.otpauth_uri(secret, user.username, "WorkNote " + issuer) if secret else "",
                  sessions=sessions, current=request.get_cookie(COOKIE), force=request.query.get("force"),
                  pw_min=security.policy("password_min_length"), required=security.requires_2fa(user))


@app.post("/patterns/<pid:int>/delete")
@login_required()
def pattern_delete(pid, user):
    p = m.Pattern.get_or_none(m.Pattern.id == pid)
    if p and (p.user_id == user.id or user.role == "admin"):
        p.delete_instance()
        flash("定型パターンを削除しました")
    go(request.forms.get("back") or "/me")


_ = int_or


# ------------------------------------------------------------------ システム情報（動作環境の確認）
@app.get("/about")
@login_required()
def about(user):
    import platform
    import sys
    from .config import Config
    from .web import __version__
    info = {
        "version": __version__,
        "python": platform.python_version(),
        "mode": Config.RUN_MODE,
        "db": "SQLite" if Config.DATABASE_URL.startswith("sqlite") else Config.DATABASE_URL.split(":", 1)[0],
        "https": request.urlparts.scheme == "https" or request.environ.get("HTTP_X_FORWARDED_PROTO") == "https",
        "demo": Config.DEMO_MODE,
        "tasks_last_run": get_setting("tasks_last_run"),
        "auto_tasks": get_setting("auto_tasks_on_request", False),
        "smtp": bool((get_setting("smtp") or {}).get("host")),
        "ai": bool((get_setting("ai") or {}).get("enabled")),
        "platform": sys.platform,
    }
    return render("about.html", info=info, user=user)
