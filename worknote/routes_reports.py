"""報告の作成・閲覧・承認・検索・PDF・添付・タイマー・予定"""
import datetime as dt
import io
import json
import os
import secrets

import bottle
from bottle import abort, request, response
from peewee import fn

from . import forms
from .layout import layout_for
from . import models as m
from . import services, storage
from .core import audit, get_setting, hooks
from .csvio import reports_to_csv
from .web import (
    app, base_url, client_ip, flash, get_or_404, go, int_or, json_out, login_required,
    parse_date, render,
)

class _LazyPDF:
    """PDF機能（ReportLab・フォント読込）は使うときだけ読み込む。CGIの起動を速くするため。"""
    def __getattr__(self, name):
        from . import pdf
        return getattr(pdf, name)


pdfmod = _LazyPDF()


def _templates_for(user):
    q = (m.ReportTemplate.select().where(m.ReportTemplate.active == True)  # noqa
         .order_by(m.ReportTemplate.sort, m.ReportTemplate.id))
    return [t for t in q if services.can_create(user, t)]


def masters_for_schema(schema):
    """フォームで使うマスタ選択肢 {type_key: [{id,name,code}]}"""
    keys = {f["master"] for f in forms.fields(schema) if f["type"] == "master"}
    out = {}
    for k in keys:
        out[k] = [{"id": i.id, "name": i.name, "code": i.code}
                  for i in m.MasterItem.select().join(m.MasterType)
                  .where(m.MasterType.key == k, m.MasterItem.active == True)  # noqa
                  .order_by(m.MasterItem.sort, m.MasterItem.code, m.MasterItem.name)]
    return out


def phrases_for(template):
    out = {}
    for p in m.Phrase.select().where((m.Phrase.template == template) | (m.Phrase.template.is_null())).order_by(m.Phrase.sort):
        out.setdefault(p.field_key or "*", []).append(p.text)
    return out


def attachments_json(report):
    if not report:
        return {}
    return {a.uuid: {"uuid": a.uuid, "name": a.filename, "mime": a.mime, "kind": a.kind,
                     "caption": a.caption, "customer_visible": a.customer_visible}
            for a in report.attachments}


# ------------------------------------------------------------------ 新規作成
@app.get("/reports/new")
@login_required()
def report_new(user):
    q = request.query
    tpls = _templates_for(user)
    tid = int_or(q.get("template"))
    copy_id = int_or(q.get("copy"))
    pattern_id = int_or(q.get("pattern"))
    schedule_id = int_or(q.get("schedule"))
    timer_id = int_or(q.get("timer"))
    src = None
    if copy_id:
        src = get_or_404(m.Report, copy_id)
        if not services.can_view(user, src):
            abort(403)
        tid = src.template_id
    pattern = m.Pattern.get_or_none(m.Pattern.id == pattern_id,
                                      (m.Pattern.user == user) | m.Pattern.user.is_null()) if pattern_id else None
    if pattern:
        tid = pattern.template_id
    sched = m.Schedule.get_or_none(m.Schedule.id == schedule_id, m.Schedule.user == user) if schedule_id else None
    if sched and sched.template_id:
        tid = sched.template_id
    if not tid:
        if len(tpls) == 1:
            tid = tpls[0].id
        else:
            return render("report_choose.html", templates=tpls, date=q.get("date", ""))
    tpl = get_or_404(m.ReportTemplate, tid)
    if not services.can_create(user, tpl):
        abort(403)
    if tpl.scope == "department" and not user.department_id:
        abort(400, "部署に所属していないため、部署の報告は作成できません。管理者に所属部署の設定を依頼してください。")
    tv = tpl.latest()
    schema = tv.schema
    report_date = parse_date(q.get("date"), dt.date.today())
    if tpl.scope == "department" and not copy_id:
        exist = services.existing_dept_report(tpl, user.department_id, report_date)
        if exist:   # 部署の報告は1日1件。既にあれば書き継ぐ
            flash("この日の部署の報告は既にあります。続きを書き継げます。", "info")
            go(f"/reports/{exist.id}/edit" if services.can_edit(user, exist) else f"/reports/{exist.id}")

    # 前回値（同じテンプレートの直近報告。部署の報告なら部署の直近）
    pq = m.Report.select().where(m.Report.template == tpl)
    pq = pq.where(m.Report.department == user.department_id) if tpl.scope == "department" else pq.where(m.Report.author == user)
    prev = pq.order_by(m.Report.report_date.desc(), m.Report.id.desc()).first()
    extra = {}
    if sched:
        pk = forms.primary_master_key(schema)
        if pk and sched.master_item_id:
            extra[pk] = sched.master_item_id
        for f in forms.fields(schema):
            if f["type"] == "duration" and sched.start_time:
                extra[f["key"]] = {"start": sched.start_time, "end": sched.end_time, "break": 0}
                break
        report_date = sched.date
    if timer_id:
        t = m.WorkTimer.get_or_none(m.WorkTimer.id == timer_id, m.WorkTimer.user == user)
        if t and t.ended_at:
            for f in forms.fields(schema):
                if f["type"] == "duration":
                    extra[f["key"]] = {"start": t.started_at.strftime("%H:%M"),
                                       "end": t.ended_at.strftime("%H:%M"), "break": 0}
                    break
            pk = forms.primary_master_key(schema)
            if pk and t.master_item_id:
                extra[pk] = t.master_item_id
            report_date = t.started_at.date()
    if src:
        data = dict(src.data or {})
        if not services.can_see_restricted(user, src):
            for field in forms.fields(src.tversion.schema):
                if field.get("restricted"):
                    data.pop(field["key"], None)
        for f in forms.fields(schema):   # 写真・署名・日付はコピーしない
            if f["type"] in ("photo", "file", "signature"):
                data.pop(f["key"], None)
            if f["type"] == "date" and f["key"] in ("work_date", "date"):
                data[f["key"]] = report_date.isoformat()
        if src.tversion_id != tv.id:
            data = {k: v for k, v in data.items() if k in {f["key"] for f in forms.fields(schema)}}
    else:
        data = forms.initial_data(schema, user, prev.data if prev else None,
                                  pattern.data if pattern else None, extra)
    for f in forms.fields(schema):
        if f["type"] == "date" and f["key"] in ("work_date", "date"):
            data[f["key"]] = report_date.isoformat()
    # 週報・月報：期間
    period = None
    if tpl.kind in ("weekly", "monthly"):
        period = _period_for(tpl.kind, parse_date(q.get("start"), report_date))
        report_date = period[0]
        if q.get("compose"):
            d = services.compose_period_draft(user, *period,
                                              department=user.department_id if tpl.scope == "department" else None)
            for k in ("summary", "breakdown", "issues", "numbers", "kpi"):
                if any(f["key"] == k for f in forms.fields(schema)) and d.get(k):
                    data[k] = d[k]
    return _form(user, tpl, tv, data, None, report_date, period, prev=prev)


def _period_for(kind, d):
    if kind == "weekly":
        ws = int(get_setting("week_start") or 0)
        start = d - dt.timedelta(days=(d.weekday() - ws) % 7)
        return start, start + dt.timedelta(days=6)
    start = d.replace(day=1)
    nxt = (start + dt.timedelta(days=32)).replace(day=1)
    return start, nxt - dt.timedelta(days=1)


def _form(user, tpl, tv, data, report, report_date, period=None, prev=None):
    schema = tv.schema
    pk = forms.primary_master_key(schema)
    handover = []
    if pk and data.get(pk):
        handover = [{"id": i.id, "title": i.title, "status": i.status_label, "priority": i.priority,
                     "date": i.created_at.strftime("%m/%d"), "by": i.created_by.name if i.created_by else ""}
                    for i in services.issues_for_master(user, data.get(pk))]
    last_reject = None
    if report and report.status == "rejected":
        last_reject = (m.Approval.select().where(m.Approval.report == report, m.Approval.action == "reject")
                       .order_by(m.Approval.id.desc()).first())
    patterns = list(m.Pattern.select().where(
        m.Pattern.template == tpl, (m.Pattern.user == user) | (m.Pattern.user.is_null())))
    timer = m.WorkTimer.get_or_none(m.WorkTimer.user == user, m.WorkTimer.ended_at.is_null())
    return render("report_form.html", tpl=tpl, tv=tv, schema=schema, data=data, report=report,
                  report_date=report_date, period=period, masters=masters_for_schema(schema),
                  phrases=phrases_for(tpl), attachments=attachments_json(report), handover=handover,
                  patterns=patterns, prev=prev, timer=timer, last_reject=last_reject, ai_enabled=get_setting("ai").get("enabled"),
                  photo_max=int(get_setting("photo_max_px") or 1600))


@app.get("/reports/<rid:int>/edit")
@login_required()
def report_edit(rid, user):
    r = get_or_404(m.Report, rid)
    if not services.can_edit(user, r):
        abort(403, "この報告は編集できません")
    period = (r.report_date, r.period_end) if r.period_end else None
    return _form(user, r.template, r.tversion, dict(r.data or {}), r, r.report_date, period)


# ------------------------------------------------------------------ 保存API（画面・オフライン共通）
@app.post("/api/reports")
@login_required()
def api_report_save(user):
    body = request.json or {}
    if not isinstance(body, dict) or not isinstance(body.get("data", {}), dict) or body.get("action", "draft") not in ("draft", "submit"):
        abort(400, "報告の形式が不正です")
    tpl = get_or_404(m.ReportTemplate, int_or(body.get("template_id"), 0))
    report = None
    if body.get("report_id"):
        report = get_or_404(m.Report, int_or(body["report_id"], 0))
    action = body.get("action", "draft")
    try:
        r = services.save_report(
            user, tpl, body.get("data") or {}, report=report, action=action,
            report_date=body.get("report_date") or None, period_end=body.get("period_end") or None,
            client_uuid=body.get("uuid") or None, reason=body.get("reason", ""), ip=client_ip())
    except services.ValidationFailed as e:
        msg = e.errors.get("_") if isinstance(e.errors, dict) and e.errors.get("_") else str(e)
        return json_out({"ok": False, "errors": e.errors, "error": msg}, 422)
    except services.Duplicate as e:
        return json_out({"ok": False, "error": f"この日の部署の報告は既に作成されています（No.{e.report.id}）。開いて書き継いでください。",
                         "url": f"/reports/{e.report.id}"}, 409)
    except services.Forbidden as e:
        return json_out({"ok": False, "error": str(e)}, 403)
    if body.get("save_pattern"):
        m.Pattern.create(user=user, template=tpl, name=str(body["save_pattern"])[:60],
                         data={k: v for k, v in (r.data or {}).items()
                               if k not in _file_keys(r.tversion.schema)},
                         master_item=r.master_item)
    return json_out({"ok": True, "id": r.id, "status": r.status, "url": f"/reports/{r.id}"})


def _file_keys(schema):
    return {f["key"] for f in forms.fields(schema) if f["type"] in ("photo", "file", "signature")}


@app.get("/api/handover")
@login_required()
def api_handover(user):
    """フォームで現場等を選んだときの申し送り表示"""
    items = services.issues_for_master(user, int_or(request.query.get("master"), 0))
    return json_out([{"id": i.id, "title": i.title, "status": i.status_label, "priority": i.priority,
                      "date": i.created_at.strftime("%m/%d"), "by": i.created_by.name if i.created_by else ""}
                     for i in items])


# ------------------------------------------------------------------ 閲覧
@app.get("/reports/<rid:int>")
@login_required()
def report_view(rid, user):
    r = get_or_404(m.Report, rid)
    if not services.can_view(user, r):
        abort(403, "閲覧権限がありません")
    if r.author_id != user.id and r.status != "draft":
        m.ReadMark.get_or_create(report=r, user=user)
    steps = services.approval_steps(r.template)
    atts = {a.uuid: a for a in r.attachments}
    names = services.master_names()
    reads = list(m.ReadMark.select().where(m.ReadMark.report == r))
    links = list(m.ShareLink.select().where(m.ShareLink.report == r).order_by(m.ShareLink.created_at.desc()))
    same_day = list(services.visible_reports(user, m.Report.select()).where(
        m.Report.author == r.author, m.Report.report_date == r.report_date, m.Report.id != r.id))
    return render("report_view.html", r=r, schema=r.tversion.schema, data=r.data or {}, steps=steps,
                  see_restricted=services.can_see_restricted(user, r),
                  atts=atts, names=names, can_edit=services.can_edit(user, r),
                  can_approve=services.can_approve(user, r), reads=reads, links=links,
                  comments=list(r.comments.order_by(m.Comment.created_at)),
                  approvals=list(r.approvals.order_by(m.Approval.created_at)),
                  issues=list(services.visible_issues(user).where(m.Issue.report == r)), same_day=same_day, share_days=get_setting("share_link_days"),
                  smtp_ok=bool(get_setting("smtp").get("host")), base_url=base_url())


@app.get("/reports/<rid:int>/history")
@login_required()
def report_history(rid, user):
    r = get_or_404(m.Report, rid)
    if not services.can_view(user, r):
        abort(403)
    revs = list(r.revisions.order_by(m.ReportRevision.created_at.desc()))
    schema = r.tversion.schema
    if not services.can_see_restricted(user, r):
        schema = {"fields": [f for f in forms.fields(schema) if not f.get("restricted")]}
    rows = [(rv, forms.diff(schema, rv.before, rv.after)) for rv in revs]
    names = services.master_names()
    return render("report_history.html", r=r, rows=rows, schema=r.tversion.schema, names=names,
                  approvals=list(r.approvals.order_by(m.Approval.created_at)))


# ------------------------------------------------------------------ 承認・コメント
@app.post("/reports/<rid:int>/approve")
@login_required()
def report_approve(rid, user):
    r = get_or_404(m.Report, rid)
    try:
        services.approve(user, r, request.forms.getunicode("comment", "").strip(), client_ip())
        flash("承認しました")
    except services.Forbidden as e:
        flash(str(e), "danger")
    nxt = request.forms.get("next")
    go(nxt if nxt and nxt.startswith("/") else f"/reports/{rid}")


@app.post("/reports/bulk-approve")
@login_required(["approver", "admin"])
def report_bulk_approve(user):
    n = 0
    for rid in request.forms.getall("ids"):
        r = m.Report.get_or_none(m.Report.id == int_or(rid, 0))
        if r and services.can_approve(user, r):
            services.approve(user, r, "", client_ip())
            n += 1
    flash(f"{n}件を承認しました")
    go("/approvals")


@app.post("/reports/<rid:int>/reject")
@login_required()
def report_reject(rid, user):
    r = get_or_404(m.Report, rid)
    try:
        services.reject(user, r, request.forms.getunicode("comment", ""), client_ip())
        flash("差し戻しました")
    except services.ValidationFailed:
        flash("差し戻し理由を入力してください", "danger")
    except services.Forbidden as e:
        flash(str(e), "danger")
    go(f"/reports/{rid}")


@app.post("/reports/<rid:int>/withdraw")
@login_required()
def report_withdraw(rid, user):
    r = get_or_404(m.Report, rid)
    try:
        services.withdraw(user, r, client_ip())
        flash("取り下げて下書きに戻しました")
    except services.Forbidden as e:
        flash(str(e), "danger")
    go(f"/reports/{rid}")


@app.post("/reports/<rid:int>/delete")
@login_required()
def report_delete(rid, user):
    r = get_or_404(m.Report, rid)
    try:
        for a in r.attachments:
            storage.delete_file(a)
        services.delete_report(user, r, client_ip())
        flash("削除しました")
    except services.Forbidden as e:
        flash(str(e), "danger")
        go(f"/reports/{rid}")
    go("/reports?mine=1")


@app.post("/reports/<rid:int>/comment")
@login_required()
def report_comment(rid, user):
    r = get_or_404(m.Report, rid)
    if not services.can_view(user, r):
        abort(403)
    body = request.forms.getunicode("body", "").strip()
    reaction = request.forms.getunicode("reaction", "")
    if body or reaction:
        m.Comment.create(report=r, user=user, body=body, reaction=reaction[:8])
        audit(user, "report.comment", f"report:{r.id}", body[:200], client_ip())
        targets = {r.author_id} | {c.user_id for c in r.comments if c.user_id}
        targets.discard(user.id)
        for uid in targets:
            u = m.User.get_or_none(m.User.id == uid)
            from .core import notify
            notify(u, f"{user.name}さんが「{r.title}」にコメント：{(body or reaction)[:50]}", f"/reports/{r.id}#comments")
    go(f"/reports/{rid}#comments")


@app.get("/approvals")
@login_required(["approver", "admin"])
def approvals(user):
    pend = [r for r in services.visible_reports(user, m.Report.select())
            .where(m.Report.status == "submitted").order_by(m.Report.report_date, m.Report.submitted_at)
            if services.can_approve(user, r)]
    return render("approvals.html", reports=pend)


# ------------------------------------------------------------------ 一覧・検索
def _search_query(user, q):
    qs = services.visible_reports(user, m.Report.select())
    if q.get("mine"):
        qs = qs.where(m.Report.author == user)
    if q.get("from"):
        qs = qs.where(m.Report.report_date >= parse_date(q["from"], dt.date(1970, 1, 1)))
    if q.get("to"):
        qs = qs.where(m.Report.report_date <= parse_date(q["to"], dt.date(2999, 1, 1)))
    if q.get("template"):
        qs = qs.where(m.Report.template == int_or(q["template"], 0))
    if q.get("author"):
        qs = qs.where(m.Report.author == int_or(q["author"], 0))
    if q.get("department"):
        qs = qs.where(m.Report.department == int_or(q["department"], 0))
    if q.get("master"):
        qs = qs.where(m.Report.master_item == int_or(q["master"], 0))
    if q.get("status"):
        qs = qs.where(m.Report.status == q["status"])
    kw = (q.getunicode("q") or "").strip()
    for word in kw.split():
        qs = qs.where(m.Report.search_text.contains(word))
    return qs.order_by(m.Report.report_date.desc(), m.Report.id.desc())


@app.get("/reports")
@login_required()
def report_list(user):
    q = request.query
    qs = _search_query(user, q)
    fmt = q.get("format")
    if fmt == "csv":
        tid = int_or(q.get("template"))
        data = reports_to_csv(list(qs.limit(20000)), template_id=tid, viewer=user)
        audit(user, "report.export_csv", "", dict(q), client_ip())
        response.content_type = "text/csv; charset=utf-8"
        response.set_header("Content-Disposition", f"attachment; filename*=UTF-8''reports_{dt.date.today():%Y%m%d}.csv")
        return data
    if fmt == "pdf":
        reps = list(qs.limit(200))
        audit(user, "report.export_pdf", "", {"count": len(reps)}, client_ip())
        response.content_type = "application/pdf"
        response.set_header("Content-Disposition", f"inline; filename=reports_{dt.date.today():%Y%m%d}.pdf")
        return pdfmod.render_many(reps, viewer=user)
    page = max(1, int_or(q.get("page"), 1))
    total = qs.count()
    per = 30
    items = list(qs.paginate(page, per))
    users = list(m.User.select().order_by(m.User.kana, m.User.name)) if user.role != "reporter" else []
    return render("report_list.html", items=items, total=total, page=page, pages=(total + per - 1) // per,
                  q=q, templates=list(m.ReportTemplate.select().order_by(m.ReportTemplate.sort)),
                  users=users, departments=list(m.Department.select().order_by(m.Department.sort)),
                  masters=list(m.MasterItem.select().join(m.MasterType).order_by(m.MasterType.sort, m.MasterItem.name)),
                  qs_no_page="&".join(f"{k}={bottle.urlquote(v)}" for k, v in q.allitems() if k not in ("page", "format")))


@app.get("/calendar")
@login_required()
def calendar(user):
    """自分（承認者は部下も）の提出状況カレンダー"""
    ym = request.query.get("ym") or dt.date.today().strftime("%Y-%m")
    try:
        first = dt.date.fromisoformat(ym + "-01")
    except ValueError:
        first = dt.date.today().replace(day=1)
    last = ((first + dt.timedelta(days=32)).replace(day=1)) - dt.timedelta(days=1)
    target = user
    if user.role != "reporter" and request.query.get("user"):
        target = _staff_member(user, request.query.get("user"))
    reps = list(services.visible_reports(user, m.Report.select()).where(
        m.Report.author == target, m.Report.report_date >= first, m.Report.report_date <= last))
    by_day = {}
    for r in reps:
        by_day.setdefault(r.report_date.day, []).append(r)
    weeks, cur = [], [None] * first.weekday()
    d = first
    while d <= last:
        cur.append(d)
        if len(cur) == 7:
            weeks.append(cur)
            cur = []
        d += dt.timedelta(days=1)
    if cur:
        weeks.append(cur + [None] * (7 - len(cur)))
    prev_m = (first - dt.timedelta(days=1)).strftime("%Y-%m")
    next_m = (last + dt.timedelta(days=1)).strftime("%Y-%m")
    users = list(services.staff_query(user).where(m.User.active == True).order_by(m.User.kana)) if user.role != "reporter" else []  # noqa
    return render("calendar.html", weeks=weeks, by_day=by_day, first=first, prev_m=prev_m, next_m=next_m,
                  target=target, users=users,
                  total=sum(r.work_minutes or 0 for r in reps if r.status != "draft"))


# ------------------------------------------------------------------ PDF
@app.get("/reports/<rid:int>/pdf")
@login_required()
def report_pdf(rid, user):
    r = get_or_404(m.Report, rid)
    if not services.can_view(user, r):
        abort(403)
    aud = "customer" if request.query.get("audience") == "customer" else "internal"
    data = pdfmod.render(r, aud, show_restricted=services.can_see_restricted(user, r))
    audit(user, "report.pdf", f"report:{r.id}", aud, client_ip())
    response.content_type = "application/pdf"
    name = f"{r.report_date:%Y%m%d}_{'customer' if aud == 'customer' else 'report'}_{r.id}.pdf"
    response.set_header("Content-Disposition", f"inline; filename={name}")
    return data


# ------------------------------------------------------------------ 顧客向け：共有リンク・メール送付
def _can_share(user, report):
    return (report.template.customer_report and services.can_view(user, report)
            and (report.author_id == user.id or user.role in ("approver", "admin")))


@app.post("/reports/<rid:int>/share")
@login_required()
def report_share(rid, user):
    r = get_or_404(m.Report, rid)
    if not _can_share(user, r):
        abort(403)
    days = max(1, min(90, int_or(request.forms.get("days"), int(get_setting("share_link_days") or 14))))
    m.ShareLink.create(token=secrets.token_urlsafe(24), report=r, created_by=user,
                              expires_at=dt.datetime.now() + dt.timedelta(days=days))
    audit(user, "share.create", f"report:{r.id}", {"days": days}, client_ip())
    flash(f"顧客向けリンクを発行しました（{days}日間有効）")
    go(f"/reports/{rid}#share")


@app.post("/share/<lid:int>/revoke")
@login_required()
def share_revoke(lid, user):
    link = get_or_404(m.ShareLink, lid)
    if not (link.created_by_id == user.id or user.role == "admin" or _can_share(user, link.report)):
        abort(403)
    link.revoked = True
    link.save()
    audit(user, "share.revoke", f"report:{link.report_id}", "", client_ip())
    flash("リンクを無効にしました")
    go(f"/reports/{link.report_id}#share")


@app.post("/reports/<rid:int>/email")
@login_required()
def report_email(rid, user):
    from .mailer import MailError, send_mail
    r = get_or_404(m.Report, rid)
    if not _can_share(user, r):
        abort(403)
    to = request.forms.getunicode("to", "").strip()
    if not to or "@" not in to:
        flash("送付先メールアドレスを入力してください", "danger")
        go(f"/reports/{rid}#share")
    body = request.forms.getunicode("body", "")
    try:
        send_mail(to, f"【{get_setting('org_name')}】{layout_for(r.tversion, 'customer').get('title') or '作業報告書'}"
                      f"（{r.report_date:%Y/%m/%d}）", body,
                  attachments=[(f"report_{r.report_date:%Y%m%d}_{r.id}.pdf", pdfmod.render(r, "customer"),
                                "application/pdf")])
        audit(user, "report.email", f"report:{r.id}", {"to": to}, client_ip())
        flash(f"{to} へ送付しました")
    except MailError as e:
        flash(f"送信できませんでした：{e}", "danger")
    go(f"/reports/{rid}#share")


# ------------------------------------------------------------------ 添付
@app.post("/api/attachments")
@login_required()
def api_attachment(user):
    """multipart(file) または JSON {dataurl, filename, kind, field_key, caption}"""
    try:
        if request.content_type.startswith("application/json"):
            b = request.json or {}
            a = storage.save_dataurl(b.get("dataurl"), b.get("filename") or "photo.jpg", user,
                                     kind=b.get("kind", "photo"), field_key=b.get("field_key", ""),
                                     caption=b.get("caption", ""))
            if b.get("customer_visible") is False:
                a.customer_visible = False
                a.save()
        else:
            up = request.files.get("file")
            if not up:
                return json_out({"ok": False, "error": "ファイルがありません"}, 400)
            raw = up.file.read()
            a = storage.save_bytes(raw, up.raw_filename, up.content_type or "application/octet-stream", user,
                                   kind=request.forms.get("kind", "file"),
                                   field_key=request.forms.get("field_key", ""),
                                   caption=request.forms.getunicode("caption", ""))
    except ValueError as e:
        return json_out({"ok": False, "error": str(e)}, 400)
    return json_out({"ok": True, "uuid": a.uuid, "name": a.filename, "mime": a.mime, "kind": a.kind,
                     "caption": a.caption, "customer_visible": a.customer_visible})


@app.post("/api/attachments/<uid>/meta")
@login_required()
def api_attachment_meta(uid, user):
    a = m.Attachment.get_or_none(m.Attachment.uuid == uid)
    if (not a or (a.report_id and not services.can_edit(user, a.report))
            or (not a.report_id and a.uploaded_by_id != user.id)):
        return json_out({"ok": False}, 404)
    b = request.json or {}
    if "caption" in b:
        a.caption = str(b["caption"])[:200]
    if "customer_visible" in b:
        a.customer_visible = bool(b["customer_visible"])
    a.save()
    return json_out({"ok": True})


@app.get("/files/<uid>")
@login_required()
def file_get(uid, user):
    a = m.Attachment.get_or_none(m.Attachment.uuid == uid)
    if not a:
        abort(404)
    if a.report_id:
        if not services.can_view(user, a.report) or uid not in services.visible_attachments(a.report, user):
            abort(403)
    elif a.uploaded_by_id != user.id:
        abort(403)
    return _send_attachment(a, request.query.get("dl"))


def _send_attachment(a, download=False):
    path = storage.path_of(a)
    if not os.path.exists(path):
        abort(404, "ファイルがありません（保存期間を過ぎて削除された可能性があります）")
    inline = a.mime in storage.IMAGE_MIME and not download
    resp = bottle.static_file(os.path.basename(path), root=os.path.dirname(path),
                              mimetype=a.mime if inline else "application/octet-stream",
                              download=False if inline else a.filename)
    resp.set_header("X-Content-Type-Options", "nosniff")
    resp.set_header("Content-Security-Policy", "sandbox")
    resp.set_header("Cache-Control", "private, no-store")
    return resp


# ------------------------------------------------------------------ 作業タイマー（ボタン1つ）
@app.post("/api/timer/start")
@login_required()
def timer_start(user):
    b = request.json or {}
    t = m.WorkTimer.get_or_none(m.WorkTimer.user == user, m.WorkTimer.ended_at.is_null())
    if t:
        return json_out({"ok": True, "id": t.id, "started_at": t.started_at.isoformat(), "running": True})
    t = m.WorkTimer.create(user=user, master_item=int_or(b.get("master")), label=str(b.get("label", ""))[:100])
    return json_out({"ok": True, "id": t.id, "started_at": t.started_at.isoformat(), "running": True})


@app.post("/api/timer/stop")
@login_required()
def timer_stop(user):
    t = m.WorkTimer.get_or_none(m.WorkTimer.user == user, m.WorkTimer.ended_at.is_null())
    if not t:
        return json_out({"ok": False, "error": "計測中の作業がありません"}, 400)
    t.ended_at = m.now()
    t.save()
    mins = int((t.ended_at - t.started_at).total_seconds() // 60)
    return json_out({"ok": True, "id": t.id, "start": t.started_at.strftime("%H:%M"),
                     "end": t.ended_at.strftime("%H:%M"), "minutes": mins})


@app.post("/timer/start")
@login_required()
def timer_start_form(user):
    if not m.WorkTimer.get_or_none(m.WorkTimer.user == user, m.WorkTimer.ended_at.is_null()):
        m.WorkTimer.create(user=user, master_item=int_or(request.forms.get("master")))
    flash("作業開始を記録しました")
    go("/")


@app.post("/timer/stop")
@login_required()
def timer_stop_form(user):
    t = m.WorkTimer.get_or_none(m.WorkTimer.user == user, m.WorkTimer.ended_at.is_null())
    if not t:
        go("/")
    t.ended_at = m.now()
    t.save()
    tid = int_or(request.forms.get("template"))
    go(f"/reports/new?timer={t.id}" + (f"&template={tid}" if tid else ""))


# ------------------------------------------------------------------ 予定
def _staff_member(user, uid):
    target = services.staff_query(user).where(m.User.id == int_or(uid, 0)).first()
    if not target:
        abort(404)
    return target


@app.get("/schedules")
@login_required()
def schedules(user):
    start = parse_date(request.query.get("start"), dt.date.today())
    start = start - dt.timedelta(days=start.weekday())
    end = start + dt.timedelta(days=6)
    target = user
    if user.role in ("approver", "admin") and request.query.get("user"):
        target = _staff_member(user, request.query.get("user"))
    items = list(m.Schedule.select().where(m.Schedule.user == target, m.Schedule.date >= start,
                                           m.Schedule.date <= end).order_by(m.Schedule.date, m.Schedule.start_time))
    days = [start + dt.timedelta(days=i) for i in range(7)]
    users = list(services.staff_query(user).where(m.User.active == True).order_by(m.User.kana)) if user.role in ("approver", "admin") else []  # noqa
    masters = list(m.MasterItem.select().join(m.MasterType).where(m.MasterItem.active == True)  # noqa
                   .order_by(m.MasterType.sort, m.MasterItem.name))
    return render("schedules.html", items=items, days=days, start=start, target=target, users=users,
                  templates=_templates_for(user), masters=masters)


@app.post("/schedules")
@login_required()
def schedule_create(user):
    f = request.forms
    target = user
    if user.role in ("approver", "admin") and f.get("user"):
        target = _staff_member(user, f.get("user"))
    d = parse_date(f.get("date"))
    title = f.getunicode("title", "").strip()
    master = int_or(f.get("master"))
    if not title and master:
        mi = m.MasterItem.get_or_none(m.MasterItem.id == master)
        title = mi.name if mi else ""
    if not d or not title:
        flash("日付と内容を入力してください", "danger")
    else:
        repeat = max(1, min(60, int_or(f.get("repeat"), 1)))
        every = max(1, int_or(f.get("every"), 7))
        for i in range(repeat):
            m.Schedule.create(user=target, date=d + dt.timedelta(days=every * i),
                              start_time=f.get("start_time", ""), end_time=f.get("end_time", ""),
                              template=int_or(f.get("template")), master_item=master, title=title[:100],
                              note=f.getunicode("note", ""))
        audit(user, "schedule.create", title, {"user": target.username, "date": str(d), "repeat": repeat}, client_ip())
        if target.id != user.id:
            from .core import notify
            notify(target, f"{user.name}さんが予定を登録しました：{d:%m/%d} {title}", f"/schedules?start={d}")
        flash("予定を登録しました")
    go(f"/schedules?start={d or dt.date.today()}" + (f"&user={target.id}" if target.id != user.id else ""))


@app.post("/schedules/<sid:int>/delete")
@login_required()
def schedule_delete(sid, user):
    s = get_or_404(m.Schedule, sid)
    if s.user_id != user.id and user.role not in ("approver", "admin"):
        abort(403)
    _staff_member(user, s.user_id)
    d = s.date
    s.delete_instance()
    go(f"/schedules?start={d}")


# ------------------------------------------------------------------ 週報・月報の下書き（API）
@app.get("/api/period-draft")
@login_required()
def api_period_draft(user):
    kind = request.query.get("kind", "weekly")
    start = parse_date(request.query.get("start"), dt.date.today())
    s, e = _period_for(kind, start)
    tpl = m.ReportTemplate.get_or_none(m.ReportTemplate.id == int_or(request.query.get("template"), 0))
    dept = user.department_id if tpl and tpl.scope == "department" else None
    d = services.compose_period_draft(user, s, e, department=dept)
    d.update(start=s.isoformat(), end=e.isoformat())
    return json_out(d)


_ = (io, json, fn, hooks, base_url)
