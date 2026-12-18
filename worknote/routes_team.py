"""チームの日報（タイムライン）・提出状況・数値目標・数値の集計"""
import datetime as dt

from bottle import abort, request, response

from . import forms
from . import models as m
from . import services
from .core import audit
from .csvio import _write
from .web import (
    app, client_ip, flash, get_or_404, go, int_or, json_out, login_required, parse_date, render,
)


# ------------------------------------------------------------------ チームの日報（タイムライン）
def feed_query(user, q):
    qs = services.visible_reports(user, m.Report.select()).where(m.Report.status != "draft")
    if q.get("mine") != "1":
        qs = qs.where(m.Report.author != user)
    if q.get("department"):
        qs = qs.where(m.Report.department == int_or(q["department"], 0))
    if q.get("template"):
        qs = qs.where(m.Report.template == int_or(q["template"], 0))
    if q.get("unread"):
        read = m.ReadMark.select(m.ReadMark.report).where(m.ReadMark.user == user)
        qs = qs.where(m.Report.id.not_in(read))
    return qs


def unread_count(user):
    since = dt.date.today() - dt.timedelta(days=14)
    read = m.ReadMark.select(m.ReadMark.report).where(m.ReadMark.user == user)
    return (services.visible_reports(user, m.Report.select(m.Report.id))
            .where(m.Report.status != "draft", m.Report.author != user, m.Report.report_date >= since,
                   m.Report.id.not_in(read)).count())


@app.get("/feed")
@login_required()
def feed(user):
    q = request.query
    page = max(1, int_or(q.get("page"), 1))
    qs = feed_query(user, q).order_by(m.Report.submitted_at.desc(), m.Report.id.desc())
    items = list(qs.paginate(page, 20))
    ids = [r.id for r in items]
    read = {x.report_id for x in m.ReadMark.select().where(m.ReadMark.user == user, m.ReadMark.report.in_(ids or [0]))}
    comments, reactions = {}, {}
    for c in m.Comment.select().where(m.Comment.report.in_(ids or [0])):
        if c.body:
            comments[c.report_id] = comments.get(c.report_id, 0) + 1
        if c.reaction:
            reactions.setdefault(c.report_id, {}).setdefault(c.reaction, []).append(c.user.name if c.user else "")
    cards = []
    for r in items:
        see = services.can_see_restricted(user, r)
        cards.append({"r": r, "digest": _card_fields(r, see), "read": r.id in read,
                      "comments": comments.get(r.id, 0), "reactions": reactions.get(r.id, {}),
                      "can_approve": services.can_approve(user, r)})
    return render("feed.html", cards=cards, q=q, page=page, has_next=len(items) == 20,
                  departments=list(m.Department.select().where(m.Department.active == True).order_by(m.Department.sort)),  # noqa
                  templates=list(m.ReportTemplate.select().where(m.ReportTemplate.active == True).order_by(m.ReportTemplate.sort)),  # noqa
                  unread=unread_count(user))


def _card_fields(r, see_restricted):
    """タイムラインのカードに出す主な項目（長文・表・数値を最大4つ）"""
    out = []
    names = None
    for f in forms.fields(r.tversion.schema):
        if f["type"] in ("heading", "photo", "file", "signature", "location", "date", "duration", "master"):
            continue
        if f.get("restricted") and not see_restricted:
            continue
        v = (r.data or {}).get(f["key"])
        if v in (None, "", [], {}):
            continue
        if f.get("carry_from"):
            continue
        if f["type"] == "master" and names is None:
            names = services.master_names()
        text = forms.display_value(f, v, names)
        if not text:
            continue
        item = {"label": f["label"], "text": text[:400], "type": f["type"], "issue": f.get("issue"),
                "restricted": f.get("restricted")}
        if f["type"] == "table":
            item["cols"] = f.get("columns", [])
            item["rows"] = v[:6]
        out.append(item)
        if len(out) >= 4:
            break
    photos = []
    for f in forms.fields(r.tversion.schema):
        if f["type"] == "photo" and (see_restricted or not f.get("restricted")):
            photos += list((r.data or {}).get(f["key"]) or [])
    return {"fields": out, "photos": photos[:4]}


@app.post("/api/reports/<rid:int>/read")
@login_required()
def api_mark_read(rid, user):
    r = get_or_404(m.Report, rid)
    if not services.can_view(user, r):
        abort(403)
    m.ReadMark.get_or_create(report=r, user=user)
    return json_out({"ok": True})


@app.post("/feed/read-all")
@login_required()
def feed_read_all(user):
    qs = feed_query(user, {"unread": "1"})
    n = 0
    with m.db.atomic():
        for r in qs.limit(500):
            m.ReadMark.get_or_create(report=r, user=user)
            n += 1
    flash(f"{n}件を既読にしました")
    go("/feed")


@app.post("/api/reports/<rid:int>/react")
@login_required()
def api_react(rid, user):
    r = get_or_404(m.Report, rid)
    if not services.can_view(user, r):
        abort(403)
    emoji = str((request.json or {}).get("reaction", "👍"))[:8]
    ex = m.Comment.get_or_none(m.Comment.report == r, m.Comment.user == user, m.Comment.reaction == emoji,
                               m.Comment.body == "")
    if ex:
        ex.delete_instance()
        on = False
    else:
        m.Comment.create(report=r, user=user, body="", reaction=emoji)
        on = True
        if r.author_id != user.id:
            from .core import notify
            notify(r.author, f"{user.name}さんが「{r.title}」に{emoji}しました", f"/reports/{r.id}")
    m.ReadMark.get_or_create(report=r, user=user)
    n = m.Comment.select().where(m.Comment.report == r, m.Comment.reaction == emoji).count()
    return json_out({"ok": True, "on": on, "count": n})


# ------------------------------------------------------------------ 提出状況
@app.get("/submissions")
@login_required(["approver", "viewer", "admin"])
def submissions(user):
    q = request.query
    d = parse_date(q.get("date"), dt.date.today())
    dept = int_or(q.get("department"))
    items = services.missing(d, dept, viewer=user)
    groups = {}
    for x in items:
        groups.setdefault(x["template"].id, {"template": x["template"], "items": []})["items"].append(x)
    tpls = services.rule_templates()
    days = []
    for i in range(6, -1, -1):
        day = d - dt.timedelta(days=i)
        days.append((day, len(services.missing(day, dept, [t for t in tpls if t.rule["freq"] == "daily"], viewer=user))))
    return render("submissions.html", d=d, groups=list(groups.values()), total=len(items), days=days,
                  departments=list(m.Department.select().where(m.Department.active == True).order_by(m.Department.sort)),  # noqa
                  dept=dept, tpls=tpls, FREQ=services.FREQ_LABELS)


@app.post("/submissions/remind")
@login_required(["approver", "admin"])
def submissions_remind(user):
    d = parse_date(request.forms.get("date"), dt.date.today())
    items = services.remind_unsubmitted(d, user)
    flash(f"未提出 {len(items)}件について通知を送りました")
    go(f"/submissions?date={d}")


@app.get("/submissions/matrix")
@login_required(["approver", "viewer", "admin"])
def submissions_matrix(user):
    q = request.query
    tpls = services.rule_templates() or list(m.ReportTemplate.select().where(m.ReportTemplate.active == True))  # noqa
    tid = int_or(q.get("template")) or (tpls[0].id if tpls else None)
    if not tid:
        return render("matrix.html", tpls=[], tpl=None, mx=None)
    tpl = get_or_404(m.ReportTemplate, tid)
    ym = q.get("ym") or dt.date.today().strftime("%Y-%m")
    try:
        y, mo = map(int, ym.split("-"))
        dt.date(y, mo, 1)
    except ValueError:
        y, mo = dt.date.today().year, dt.date.today().month
    dept = int_or(q.get("department"))
    mx = services.submission_matrix(tpl, y, mo, dept, viewer=user)
    first = dt.date(y, mo, 1)
    prev_m = (first - dt.timedelta(days=1)).strftime("%Y-%m")
    next_m = (first + dt.timedelta(days=32)).strftime("%Y-%m")
    if q.get("format") == "csv":
        sym = {"submitted": "○", "approved": "◎", "rejected": "差", "draft": "下", "missing": "×"}
        head = ["対象"] + [(s.strftime("%m/%d") if s == e else f"{s:%m/%d}〜") for s, e in mx["periods"]] + ["提出率"]
        rows = [[row["target"].name] + [("" if c is None else (sym[c[0]] + ("!" if c[2] else ""))) for c in row["cells"]]
                + [f"{row['rate']}%" if row["rate"] is not None else ""] for row in mx["rows"]]
        response.content_type = "text/csv; charset=utf-8"
        response.set_header("Content-Disposition", f"attachment; filename=submissions_{tid}_{y}{mo:02d}.csv")
        return _write(rows, head)
    return render("matrix.html", tpls=tpls, tpl=tpl, mx=mx, y=y, mo=mo, prev_m=prev_m, next_m=next_m, dept=dept,
                  departments=list(m.Department.select().where(m.Department.active == True).order_by(m.Department.sort)),  # noqa
                  FREQ=services.FREQ_LABELS)


def _templates_in_scope(user, tpls):
    """承認者・閲覧者は担当範囲の部署で使う帳票を先に（範囲外は後ろへ）"""
    if user.role == "admin":
        return tpls
    depts, _ = services.scope_of(user)
    depts = depts or ({user.department_id} if user.department_id else set())
    if not depts:
        return tpls
    mine = [t for t in tpls if not t.departments or set(t.departments) & depts] or tpls
    # よく使われている帳票（担当範囲の直近90日の報告数が多い順）を先頭に
    since = dt.date.today() - dt.timedelta(days=90)
    cnt = {}
    for r in m.Report.select(m.Report.template).where(m.Report.department.in_(list(depts)), m.Report.report_date >= since):
        cnt[r.template_id] = cnt.get(r.template_id, 0) + 1
    return sorted(mine, key=lambda t: -cnt.get(t.id, 0))


# ------------------------------------------------------------------ 数値目標（KPI）
@app.route("/targets", method=["GET", "POST"])
@login_required(["approver", "admin"])
def targets(user):
    q = request.query
    tpls = [t for t in m.ReportTemplate.select().where(m.ReportTemplate.active == True).order_by(m.ReportTemplate.sort)  # noqa
            if forms.numeric_fields(t.latest().schema)]
    tpls = _templates_in_scope(user, tpls)
    tid = int_or(q.get("template") or request.forms.get("template")) or (tpls[0].id if tpls else None)
    period = q.get("ym") or request.forms.get("ym") or dt.date.today().strftime("%Y-%m")
    if not tid:
        return render("targets.html", tpls=[], tpl=None)
    tpl = get_or_404(m.ReportTemplate, tid)
    flds = [f for f in forms.numeric_fields(tpl.latest().schema) if not f.get("restricted")]
    if tpl.scope == "department":
        targets_list = list(m.Department.select().where(m.Department.active == True).order_by(m.Department.sort))  # noqa
        if tpl.departments:
            targets_list = [d for d in targets_list if d.id in tpl.departments]
    else:
        targets_list = services.rule_targets(tpl) if tpl.rule["freq"] != "none" else \
            list(m.User.select().where(m.User.active == True).order_by(m.User.department, m.User.kana))  # noqa
        if tpl.departments:
            targets_list = [u for u in targets_list if u.department_id in tpl.departments]
    if user.role == "approver":
        depts = services.staff_departments(user)
        if depts is not None:
            targets_list = [t for t in targets_list if (t.id if tpl.scope == "department" else t.department_id) in depts]
    key_of = (lambda tg: ("department", tg.id)) if tpl.scope == "department" else (lambda tg: ("user", tg.id))
    if request.method == "POST":
        if request.forms.get("copy_prev"):
            y, mo = map(int, period.split("-"))
            prev = (dt.date(y, mo, 1) - dt.timedelta(days=1)).strftime("%Y-%m")
            n = 0
            allowed = {key_of(tg) for tg in targets_list}
            for t in m.Target.select().where(m.Target.template == tpl, m.Target.period == prev):
                if (("user", t.user_id) if t.user_id else ("department", t.department_id)) not in allowed:
                    continue
                if not m.Target.select().where(m.Target.template == tpl, m.Target.period == period,
                                               m.Target.field_key == t.field_key, m.Target.user == t.user_id,
                                               m.Target.department == t.department_id).exists():
                    m.Target.create(template=tpl, field_key=t.field_key, user=t.user_id, department=t.department_id,
                                    period=period, value=t.value)
                    n += 1
            flash(f"前月の目標を{n}件コピーしました")
        else:
            for tg in targets_list:
                kind, tgid = key_of(tg)
                for f in flds:
                    raw = request.forms.get(f"v_{tgid}_{f['key']}", "").strip().replace(",", "")
                    cond = (m.Target.template == tpl) & (m.Target.period == period) & (m.Target.field_key == f["key"])
                    cond = cond & ((m.Target.user == tgid) if kind == "user" else (m.Target.department == tgid))
                    ex = m.Target.get_or_none(cond)
                    if raw == "":
                        if ex:
                            ex.delete_instance()
                        continue
                    try:
                        val = float(raw)
                    except ValueError:
                        continue
                    if ex:
                        ex.value = val
                        ex.save()
                    else:
                        m.Target.create(template=tpl, field_key=f["key"], period=period, value=val,
                                        user=tgid if kind == "user" else None,
                                        department=tgid if kind == "department" else None)
            flash("目標を保存しました")
        audit(user, "target.save", f"{tpl.name} {period}", "", client_ip())
        go(f"/targets?template={tpl.id}&ym={period}")
    existing = {}
    for t in m.Target.select().where(m.Target.template == tpl, m.Target.period == period):
        existing[(t.department_id if tpl.scope == "department" else t.user_id, t.field_key)] = t.value
    progress = {}
    for row in services.kpi_progress(period, template=tpl):
        tgid = row["target_obj"].department_id if tpl.scope == "department" else row["target_obj"].user_id
        progress[(tgid, row["key"])] = row
    return render("targets.html", tpls=tpls, tpl=tpl, flds=flds, targets_list=targets_list, period=period,
                  existing=existing, progress=progress, fmt=forms.fmt_num)


@app.get("/my/targets")
@login_required()
def my_targets(user):
    period = request.query.get("ym") or dt.date.today().strftime("%Y-%m")
    rows = services.kpi_progress(period, user=user)
    if user.department_id:
        rows += services.kpi_progress(period, department=user.department_id)
    return render("my_targets.html", rows=rows, period=period, fmt=forms.fmt_num)


# ------------------------------------------------------------------ 数値の集計
@app.get("/analytics/numbers")
@login_required(["approver", "viewer", "admin"])
def analytics_numbers(user):
    q = request.query
    tpls = [t for t in m.ReportTemplate.select().order_by(m.ReportTemplate.sort)
            if forms.numeric_fields(t.latest().schema)]
    tpls = _templates_in_scope(user, tpls)
    tid = int_or(q.get("template")) or (tpls[0].id if tpls else None)
    today = dt.date.today()
    start = parse_date(q.get("from"), today.replace(day=1))
    end = parse_date(q.get("to"), today)
    axis = q.get("axis") if q.get("axis") in ("author", "department", "master", "month", "date") else "author"
    res = None
    tpl = None
    if tid:
        tpl = get_or_404(m.ReportTemplate, tid)
        if tpl.scope == "department" and axis == "author":
            axis = "department"
        res = services.numeric_summary(user, tpl, start, end, axis)
        if q.get("format") == "csv":
            head = ["区分", "件数"] + [f"{f['label']}({forms.AGG_LABELS.get(f.get('agg', 'sum'))})" for f in res["fields"]]
            rows = [[r["label"], r["count"]] + [r["values"].get(f["key"], "") for f in res["fields"]] for r in res["rows"]]
            response.content_type = "text/csv; charset=utf-8"
            response.set_header("Content-Disposition", f"attachment; filename=numbers_{tid}_{start}_{end}.csv")
            return _write(rows, head)
    return render("analytics_numbers.html", tpls=tpls, tpl=tpl, res=res, start=start, end=end, axis=axis, q=q,
                  fmt=forms.fmt_num, AGG=forms.AGG_LABELS)
