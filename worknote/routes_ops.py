"""申し送り・集計分析・未提出・勤怠乖離・AI"""
import datetime as dt

from bottle import abort, request, response

from . import ai
from . import models as m
from . import services
from .core import audit, notify
from .csvio import aggregate_to_csv, import_attendance
from .web import (
    app, client_ip, flash, get_or_404, go, int_or, json_out, login_required, parse_date, render,
)


# ------------------------------------------------------------------ 申し送り・問題点
@app.get("/issues")
@login_required()
def issues(user):
    q = request.query
    status = q.get("status", "open")
    qs = services.visible_issues(user)
    if status == "open":
        qs = qs.where(m.Issue.status != "resolved")
    elif status:
        qs = qs.where(m.Issue.status == status)
    if q.get("master"):
        qs = qs.where(m.Issue.master_item == int_or(q["master"], 0))
    if q.get("category"):
        qs = qs.where(m.Issue.category == q.getunicode("category"))
    if q.get("mine"):
        qs = qs.where(m.Issue.assignee == user)
    items = list(qs.order_by(m.Issue.status, m.Issue.priority, m.Issue.created_at.desc()).limit(300))
    cats = sorted({c.category for c in services.visible_issues(user).select(m.Issue.category).distinct() if c.category})
    users = list(m.User.select().where(m.User.active == True).order_by(m.User.kana))  # noqa
    masters = list(m.MasterItem.select().join(m.MasterType).order_by(m.MasterType.sort, m.MasterItem.name))
    return render("issues.html", items=items, status=status, cats=cats, users=users, masters=masters, q=q)


@app.post("/issues")
@login_required()
def issue_create(user):
    f = request.forms
    title = f.getunicode("title", "").strip()
    if not title:
        flash("件名を入力してください", "danger")
        go("/issues")
    report = m.Report.get_or_none(m.Report.id == int_or(f.get("report"), 0))
    if report and not services.can_view(user, report):
        abort(403)
    master = int_or(f.get("master")) or (report.master_item_id if report else None)
    body = f.getunicode("body", "")
    i = m.Issue.create(title=title[:120], body=body, report=report,
                       category=f.getunicode("category", "") or ai.classify_issue(title + body),
                       priority=f.get("priority", "normal"), master_item=master,
                       department=user.department, assignee=int_or(f.get("assignee")), created_by=user)
    audit(user, "issue.create", f"issue:{i.id}", title, client_ip())
    if i.assignee_id and i.assignee_id != user.id:
        notify(i.assignee, f"申し送りが割り当てられました：{title[:50]}", f"/issues/{i.id}")
    flash("申し送りを登録しました")
    go(f"/reports/{report.id}" if report else f"/issues/{i.id}")


def _check_issue(user, i):
    if not services.visible_issues(user).where(m.Issue.id == i.id).exists():
        abort(403, "この申し送りを見る権限がありません")


@app.get("/issues/<iid:int>")
@login_required()
def issue_view(iid, user):
    i = get_or_404(m.Issue, iid)
    _check_issue(user, i)
    users = list(m.User.select().where(m.User.active == True).order_by(m.User.kana))  # noqa
    return render("issue_view.html", i=i, notes=list(i.notes.order_by(m.IssueNote.created_at)), users=users,
                  related=list(services.visible_issues(user).where(m.Issue.master_item == i.master_item, m.Issue.id != i.id)
                               .order_by(m.Issue.created_at.desc()).limit(10)) if i.master_item_id else [])


@app.post("/issues/<iid:int>")
@login_required()
def issue_update(iid, user):
    i = get_or_404(m.Issue, iid)
    _check_issue(user, i)
    f = request.forms
    old = (i.status, i.assignee_id)
    note = f.getunicode("note", "").strip()
    if f.get("status") in m.ISSUE_STATUSES:
        i.status = f["status"]
    if "assignee" in f:
        i.assignee = int_or(f.get("assignee"))
    if f.get("priority") in ("high", "normal", "low"):
        i.priority = f["priority"]
    if i.status == "resolved" and old[0] != "resolved":
        i.resolved_by = user
        i.resolved_at = m.now()
        i.resolution = note
    elif i.status != "resolved":
        i.resolved_at = None
    i.save()
    if note:
        m.IssueNote.create(issue=i, user=user, body=note)
    audit(user, "issue.update", f"issue:{i.id}", {"status": i.status, "note": note[:200]}, client_ip())
    targets = {i.created_by_id, i.assignee_id} - {user.id, None}
    for uid in targets:
        notify(m.User.get_by_id(uid), f"申し送り「{i.title[:40]}」が更新されました（{i.status_label}）", f"/issues/{i.id}")
    flash("更新しました")
    go(f"/issues/{iid}")


# ------------------------------------------------------------------ 集計・分析
AXES = {"master": "集計軸（現場・案件など）", "department": "部署", "author": "担当者", "template": "帳票", "date": "日別"}


@app.get("/analytics")
@login_required(["approver", "viewer", "admin"])
def analytics(user):
    q = request.query
    today = dt.date.today()
    start = parse_date(q.get("from"), today.replace(day=1))
    end = parse_date(q.get("to"), today)
    axis = q.get("axis", "master") if q.get("axis") in AXES else "master"
    mtype = q.get("mtype") or None
    rows = services.aggregate(user, start, end, axis, int_or(q.get("template")), mtype)
    if q.get("format") == "csv":
        response.content_type = "text/csv; charset=utf-8"
        response.set_header("Content-Disposition", f"attachment; filename=aggregate_{axis}_{start}_{end}.csv")
        return aggregate_to_csv(rows, AXES[axis])
    total_min = sum(r["minutes"] for r in rows)
    total_cost = sum(r["cost"] for r in rows)
    maxmin = max([r["minutes"] for r in rows] or [1]) or 1
    plans = []
    for it in m.MasterItem.select().join(m.MasterType).where(m.MasterType.has_plan == True,  # noqa
                                                             m.MasterItem.active == True):  # noqa
        if mtype and it.type.key != mtype:
            continue
        p = services.master_progress(it, user)
        if p["hours"] or p["planned"]:
            plans.append((it, p))
    plans.sort(key=lambda x: -(x[1]["rate"] or 0))
    return render("analytics.html", rows=rows, axis=axis, axes=AXES, start=start, end=end, q=q,
                  total_min=total_min, total_cost=total_cost, maxmin=maxmin, plans=plans,
                  mtypes=list(m.MasterType.select().order_by(m.MasterType.sort)),
                  templates=list(m.ReportTemplate.select().order_by(m.ReportTemplate.sort)))


@app.get("/analytics/master/<mid:int>")
@login_required(["approver", "viewer", "admin"])
def analytics_master(mid, user):
    it = get_or_404(m.MasterItem, mid)
    reps = list(services.visible_reports(user, m.Report.select()).where(
        m.Report.master_item == it, m.Report.status != "draft").order_by(m.Report.report_date.desc()).limit(300))
    by_author = {}
    for r in reps:
        by_author[r.author.name] = by_author.get(r.author.name, 0) + (r.work_minutes or 0)
    return render("analytics_master.html", it=it, reps=reps, prog=services.master_progress(it, user),
                  by_author=sorted(by_author.items(), key=lambda x: -x[1]),
                  issues=list(services.visible_issues(user).where(m.Issue.master_item == it).order_by(m.Issue.created_at.desc())))


# ------------------------------------------------------------------ 未提出（旧URL）
@app.get("/unsubmitted")
@login_required(["approver", "viewer", "admin"])
def unsubmitted_view(user):
    go("/submissions" + ("?" + request.query_string if request.query_string else ""))


# ------------------------------------------------------------------ 勤怠との乖離
@app.route("/attendance", method=["GET", "POST"])
@login_required(["approver", "admin"])
def attendance(user):
    msg = None
    can_import = services.staff_departments(user) is None
    if request.method == "POST":
        if not can_import:
            abort(403)
        up = request.files.get("file")
        if up:
            try:
                n, errors = import_attendance(up.file.read())
                audit(user, "attendance.import", "", {"rows": n}, client_ip())
                msg = f"{n}件取り込みました" + (f"（エラー {len(errors)}件: {' / '.join(errors[:5])}）" if errors else "")
            except ValueError as e:
                msg = str(e)
    today = dt.date.today()
    start = parse_date(request.query.get("from"), today - dt.timedelta(days=30))
    end = parse_date(request.query.get("to"), today)
    gaps = services.attendance_gaps(start, end, viewer=user)
    return render("attendance.html", gaps=gaps, start=start, end=end, msg=msg,
                  can_import=can_import, count=services.attendance_records(user, start, end).count())


# ------------------------------------------------------------------ AI
@app.post("/api/ai/period-summary")
@login_required()
def ai_period_summary(user):
    from .routes_reports import _period_for
    b = request.json or {}
    s, e = _period_for(b.get("kind", "weekly"), parse_date(b.get("start"), dt.date.today()))
    reps = services.period_reports(user, s, e)
    if not ai.enabled():
        d = services.compose_period_draft(user, s, e)
        return json_out({"ok": True, "text": d["summary"], "ai": False})
    try:
        text = ai.summarize_period(reps)
        audit(user, "ai.summary", "", {"reports": len(reps)}, client_ip())
        return json_out({"ok": True, "text": text, "ai": True})
    except ai.AIError as ex:
        d = services.compose_period_draft(user, s, e)
        return json_out({"ok": True, "text": d["summary"], "ai": False, "warning": str(ex)})


@app.post("/api/ai/extract-issues/<rid:int>")
@login_required()
def ai_extract(rid, user):
    r = get_or_404(m.Report, rid)
    if not services.can_view(user, r):
        abort(403)
    if not ai.enabled():
        return json_out({"ok": False, "error": "AI機能は無効です"}, 400)
    try:
        items = ai.extract_issues(r)
        audit(user, "ai.extract", f"report:{r.id}", {"count": len(items)}, client_ip())
        return json_out({"ok": True, "items": items})
    except ai.AIError as ex:
        return json_out({"ok": False, "error": str(ex)}, 502)
