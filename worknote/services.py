"""業務ロジック（権限・保存・承認・申し送り・集計）。画面・APIから共通で使う。"""
import datetime as dt
import uuid as uuidlib

from peewee import fn

from . import forms
from . import models as m
from .core import audit, get_setting, hooks, notify


class Forbidden(Exception):
    pass


class ValidationFailed(Exception):
    def __init__(self, errors):
        super().__init__("入力内容を確認してください")
        self.errors = errors


# ------------------------------------------------------------------ 権限・範囲
def scope_of(user):
    """(部署IDの集合, マスタIDの集合)。両方空なら制限なし。"""
    depts, items = set(), set()
    for s in m.UserScope.select().where(m.UserScope.user == user):
        if s.department_id:
            depts.add(s.department_id)
        if s.master_item_id:
            items.add(s.master_item_id)
    return depts, items


def staff_departments(user):
    """職員単位のデータの参照範囲。現場のみの指定では部署全体の権限を与えない。"""
    if user is None or user.role == "admin":
        return None
    depts, items = scope_of(user)
    return depts if depts or items else None


def staff_query(user):
    q = m.User.select()
    depts = staff_departments(user)
    if depts is not None:
        q = q.where((m.User.id == user.id) | m.User.department.in_(list(depts)))
    return q


def dept_template_ids():
    return [t.id for t in m.ReportTemplate.select(m.ReportTemplate.id).where(m.ReportTemplate.scope == "department")]


def visible_reports(user, query=None):
    q = query if query is not None else m.Report.select()
    if user.role == "admin":
        return q
    if user.role == "reporter":
        cond = (m.Report.author == user)
        if user.department_id:
            # 部署の報告（病棟日報など）は同じ部署なら下書きも含めて見られる
            dids = dept_template_ids()
            if dids:
                cond = cond | ((m.Report.department == user.department_id) & m.Report.template.in_(dids))
            if get_setting("reporter_visibility", "department") == "department":
                cond = cond | ((m.Report.department == user.department_id) & (m.Report.status != "draft"))
        return q.where(cond)
    depts, items = scope_of(user)
    cond = (m.Report.author == user)
    others = (m.Report.status != "draft")
    if depts or items:
        sc = None
        if depts:
            sc = m.Report.department.in_(list(depts))
        if items:
            c2 = m.Report.master_item.in_(list(items))
            sc = c2 if sc is None else (sc | c2)
        others = others & sc
    return q.where(cond | others)


def can_view(user, report):
    return visible_reports(user, m.Report.select(m.Report.id).where(m.Report.id == report.id)).exists() \
        or user_has_share(user, report)


def user_has_share(user, report):
    return False


def is_dept_report(report):
    return report.template.scope == "department"


def can_edit(user, report):
    if user.role == "admin":
        return True
    if is_dept_report(report) and user.department_id and report.department_id == user.department_id \
            and report.status in ("draft", "rejected"):
        return True   # 部署の報告は部署内の誰でも書き継げる
    if report.author_id == user.id:
        if report.status in ("draft", "rejected", "submitted"):
            return True
        return report.status == "approved" and get_setting("allow_edit_after_approve", False)
    if user.role == "approver" and report.status == "submitted" and can_view(user, report):
        return True   # 承認者による修正（履歴に残る）
    return False


def can_see_restricted(user, report):
    """「閲覧制限」項目を見られるか：本人・承認者・管理者（部署の報告は同じ部署の人も）"""
    if user.role in ("admin", "approver") or report.author_id == user.id:
        return True
    return is_dept_report(report) and user.department_id and user.department_id == report.department_id


class Duplicate(Exception):
    def __init__(self, report):
        super().__init__("この日の部署の報告は既にあります")
        self.report = report


def existing_dept_report(template, department_id, report_date):
    if template.scope != "department" or not department_id:
        return None
    return (m.Report.select().where(m.Report.template == template, m.Report.department == department_id,
                                    m.Report.report_date == report_date).first())


def approval_steps(template):
    steps = template.approval_steps
    if steps is None:
        steps = get_setting("approval_steps") or []
    return list(steps)


def can_approve(user, report):
    if report.status != "submitted":
        return False
    if user.role not in ("approver", "admin"):
        return False
    if report.author_id == user.id and user.role != "admin":
        return False
    return can_view(user, report)


def approvers_for(report):
    """この報告を承認できるユーザー（通知用）"""
    out = []
    for u in m.User.select().where(m.User.active == True, m.User.role.in_(["approver", "admin"])):  # noqa: E712
        if u.id == report.author_id:
            continue
        depts, items = scope_of(u)
        if (not depts and not items) or report.department_id in depts or report.master_item_id in items:
            out.append(u)
    # 管理者しかいない場合以外は承認者を優先
    appr = [u for u in out if u.role == "approver"]
    return appr or out


# ------------------------------------------------------------------ 保存
def master_names(ids=None):
    q = m.MasterItem.select(m.MasterItem.id, m.MasterItem.name)
    if ids is not None:
        q = q.where(m.MasterItem.id.in_(list(ids) or [0]))
    return {i.id: i.name for i in q}


def _collect_master_ids(schema, data):
    ids = set()
    for f in forms.fields(schema):
        if f["type"] == "master" and data.get(f["key"]):
            ids.add(data[f["key"]])
    return ids


def can_create(user, template):
    return template.active and (not template.departments or user.role == "admin"
                                or user.department_id in template.departments)


def attachment_fields(schema, data):
    for field in forms.fields(schema):
        value = data.get(field["key"])
        if field["type"] == "signature" and value:
            yield value, field
        elif field["type"] in ("photo", "file"):
            for uid in value or []:
                yield uid, field


def _bind_attachments(report, user, before):
    previous = {uid: f["key"] for uid, f in attachment_fields(report.tversion.schema, before or {})}
    for uid, field in attachment_fields(report.tversion.schema, report.data):
        if not isinstance(uid, str):
            raise ValidationFailed({field["key"]: "添付IDが不正です"})
        if previous.get(uid) == field["key"]:
            continue  # 保存期限切れの写真があっても編集を許可
        bound = (m.Attachment.update(report=report, field_key=field["key"])
                 .where(m.Attachment.uuid == uid, m.Attachment.uploaded_by == user,
                        m.Attachment.report.is_null(), m.Attachment.kind == field["type"],
                        m.Attachment.field_key.in_(["", field["key"]])).execute())
        if not bound:
            raise ValidationFailed({field["key"]: "この添付は使用できません"})


def customer_fields(report):
    return [f for f in forms.fields(report.tversion.schema)
            if not f.get("restricted") and forms.audience_ok(f, "customer")
            and forms.is_visible(f, report.data or {})]


def visible_attachments(report, viewer=None):
    # viewer がない場合は顧客用。削除済みや非表示の項目も除く。
    if viewer is None:
        if not get_setting("share_allow_photos", True):
            return {}
        fields = customer_fields(report)
    else:
        restricted = can_see_restricted(viewer, report)
        fields = [f for f in forms.fields(report.tversion.schema)
                  if (restricted or not f.get("restricted")) and forms.is_visible(f, report.data or {})]
    keys = {uid: f["key"] for uid, f in attachment_fields({"fields": fields}, report.data or {})}
    return {a.uuid: a for a in report.attachments if keys.get(a.uuid) == a.field_key
            and (viewer is not None or a.customer_visible)}


def make_title(template, data, schema, user, date):
    pk = forms.primary_master_key(schema)
    parts = [template.name]
    if template.scope == "department" and user and user.department:
        parts.append(user.department.name)
    if pk and data.get(pk):
        parts.append(master_names([data[pk]]).get(data[pk], ""))
    for f in forms.fields(schema):
        if f.get("title") and not f.get("restricted"):
            v = data.get(f["key"])
            if v:
                parts.append(str(v)[:40])
    return " ".join(p for p in parts if p)[:200]


def save_report(user, template, raw, *, report=None, action="draft", report_date=None,
                period_end=None, client_uuid=None, reason="", ip=""):
    """報告の新規作成・更新。action: draft / submit"""
    if report is None and client_uuid:
        exist = m.Report.get_or_none(m.Report.uuid == client_uuid)
        if exist:
            if exist.author_id != user.id or exist.template_id != template.id:
                raise Forbidden("この送信IDは使用できません")
            # 応答を受け取れなかった新規投稿の再送。既存の承認・修正を巻き戻さない。
            return exist
    created = report is None
    if created and template.scope == "department" and not user.department_id:
        raise ValidationFailed({"_": "部署に所属していないため、部署の報告は作成できません"})
    if created and not can_create(user, template):
        raise Forbidden("この帳票は使用できません")
    if not created and (report.template_id != template.id or not can_edit(user, report)):
        raise Forbidden("この報告は編集できません")

    if report and report.status in ("submitted", "approved") and not str(reason or "").strip():
        raise ValidationFailed({"_": "修正理由を入力してください"})
    tv = report.tversion if report else template.latest()
    schema = tv.schema
    data = forms.normalize(schema, raw)
    final = action == "submit" or (report is not None and report.status in ("submitted", "approved"))
    errors = forms.validate(schema, data, final=final)
    if errors:
        raise ValidationFailed(errors)

    try:
        if report_date and not isinstance(report_date, dt.date):
            report_date = dt.date.fromisoformat(report_date)
        if period_end and not isinstance(period_end, dt.date):
            period_end = dt.date.fromisoformat(period_end)
    except (ValueError, TypeError):
        raise ValidationFailed({"_": "報告日・終了日を確認してください"})
    for f in forms.fields(schema):
        if f["key"] in ("work_date", "date") and f["type"] == "date" and data.get(f["key"]):
            report_date = report_date or dt.date.fromisoformat(data[f["key"]])
    report_date = report_date or (report.report_date if report else dt.date.today())

    if period_end and period_end < report_date:
        raise ValidationFailed({"_": "終了日が開始日より前です"})
    if template.scope == "department":
        dup = existing_dept_report(template, user.department_id if created else report.department_id, report_date)
        if dup and (created or dup.id != report.id):
            raise Duplicate(dup)

    pk = forms.primary_master_key(schema)
    master_id = data.get(pk) if pk else None
    names = master_names(_collect_master_ids(schema, data))
    before = dict(report.data or {}) if report else None

    with m.db.atomic():
        if created:
            report = m.Report(
                uuid=client_uuid or uuidlib.uuid4().hex, template=template, tversion=tv,
                author=user, department=user.department)
        report.data = data
        report.report_date = report_date
        report.period_end = period_end or report.period_end
        report.master_item = master_id
        report.work_minutes = forms.work_minutes(schema, data)
        report.title = make_title(template, data, schema, report.author, report_date)
        report.search_text = report.title + "\n" + forms.search_text(schema, data, names)
        report.updated_at = m.now()
        was = report.status
        if action == "submit" and was in ("draft", "rejected"):
            report.status = "submitted"
            report.step = 0
            report.submitted_at = m.now()
        elif was == "approved" and not created:
            report.approved_at = None
            report.status = "submitted"   # 承認後の修正は再承認
            report.step = 0
        report.save()

        _bind_attachments(report, user, before)

        # 提出後の修正は履歴を残す
        if not created and was in ("submitted", "approved"):
            d = forms.diff(schema, before, data)
            if d:
                m.ReportRevision.create(report=report, user=user, before=before, after=data,
                                        reason=reason or "")
                audit(user, "report.revise", f"report:{report.id}", d, ip)
                if user.id != report.author_id:
                    notify(report.author, f"{user.name}さんが「{report.title}」を修正しました",
                           f"/reports/{report.id}")
        else:
            audit(user, "report.create" if created else "report.update", f"report:{report.id}",
                  {"status": report.status}, ip)

        if report.status == "submitted" and was in ("draft", "rejected"):
            _after_submit(report, user, ip)

    _extract_issues(report, schema, data, user)
    hooks.fire("report_saved", report=report, user=user, created=created)
    return report


def _after_submit(report, user, ip=""):
    steps = approval_steps(report.template)
    m.Approval.create(report=report, step=0, step_name="提出", user=user, action="submit")
    audit(user, "report.submit", f"report:{report.id}", "", ip)
    if not steps:
        report.status = "approved"
        report.approved_at = m.now()
        report.save()
    else:
        for u in approvers_for(report):
            notify(u, f"{report.author.name}さんの「{report.title}」が提出されました（{steps[0]}）",
                   f"/reports/{report.id}")
    # 予定と紐付いていれば完了扱い
    m.Schedule.update(report=report).where(
        m.Schedule.user == report.author, m.Schedule.date == report.report_date,
        m.Schedule.master_item == report.master_item, m.Schedule.report.is_null()).execute()
    hooks.fire("report_submitted", report=report, user=user)


def approve(user, report, comment="", ip=""):
    if not can_approve(user, report):
        raise Forbidden("承認できません")
    steps = approval_steps(report.template)
    name = steps[report.step] if report.step < len(steps) else "承認"
    m.Approval.create(report=report, step=report.step + 1, step_name=name, user=user,
                      action="approve", comment=comment)
    report.step += 1
    if report.step >= len(steps):
        report.status = "approved"
        report.approved_at = m.now()
        notify(report.author, f"「{report.title}」が承認されました", f"/reports/{report.id}")
        hooks.fire("report_approved", report=report, user=user)
    else:
        for u in approvers_for(report):
            if u.id != user.id:
                notify(u, f"「{report.title}」の{steps[report.step]}をお願いします", f"/reports/{report.id}")
    report.save()
    if comment:
        m.Comment.create(report=report, user=user, body=comment)
    audit(user, "report.approve", f"report:{report.id}", {"step": name, "comment": comment}, ip)
    return report


def reject(user, report, comment, ip=""):
    if not can_approve(user, report):
        raise Forbidden("差し戻しできません")
    if not comment.strip():
        raise ValidationFailed({"comment": "差し戻し理由を入力してください"})
    steps = approval_steps(report.template)
    name = steps[report.step] if report.step < len(steps) else "承認"
    m.Approval.create(report=report, step=report.step + 1, step_name=name, user=user,
                      action="reject", comment=comment)
    report.status = "rejected"
    report.step = 0
    report.save()
    m.Comment.create(report=report, user=user, body="【差し戻し】" + comment)
    notify(report.author, f"「{report.title}」が差し戻されました：{comment[:60]}", f"/reports/{report.id}")
    audit(user, "report.reject", f"report:{report.id}", comment, ip)
    hooks.fire("report_rejected", report=report, user=user, comment=comment)
    return report


def withdraw(user, report, ip=""):
    if report.author_id != user.id or report.status != "submitted" or report.step > 0:
        raise Forbidden("取り下げできません")
    report.status = "draft"
    report.save()
    m.Approval.create(report=report, step=0, step_name="取り下げ", user=user, action="withdraw")
    audit(user, "report.withdraw", f"report:{report.id}", "", ip)


def delete_report(user, report, ip=""):
    if not (user.role == "admin" or (report.author_id == user.id and report.status == "draft")):
        raise Forbidden("削除できません")
    audit(user, "report.delete", f"report:{report.id}", {"title": report.title, "data": report.data}, ip)
    report.delete_instance(recursive=True)


# ------------------------------------------------------------------ 申し送り
def _extract_issues(report, schema, data, user):
    """項目に issue:true が付いた長文に記入があれば申し送りとして登録（未登録の場合のみ）。"""
    if report.status == "draft":
        return
    for f in forms.fields(schema):
        if not f.get("issue") or f.get("restricted") or not forms.is_visible(f, data):
            continue
        text = (data.get(f["key"]) or "").strip() if isinstance(data.get(f["key"]), str) else ""
        if not text or text in ("なし", "特になし", "無し", "-", "ー"):
            continue
        exists = m.Issue.select().where(m.Issue.report == report, m.Issue.category == f["label"]).exists()
        if exists:
            continue
        issue = m.Issue.create(
            report=report, title=text.splitlines()[0][:80], body=text, category=f["label"],
            master_item=report.master_item, department=report.department, created_by=user,
            priority="high" if any(w in text for w in ("至急", "緊急", "危険", "事故")) else "normal")
        hooks.fire("issue_created", issue=issue)


def visible_issues(user):
    """自分に関係する未解決の申し送り（担当・同部署・担当範囲の現場）"""
    q = m.Issue.select()
    depts, items = scope_of(user)
    unrestricted = user.role == "admin" or (user.role in ("approver", "viewer") and not depts and not items)
    if not unrestricted:
        cond = (m.Issue.assignee == user) | (m.Issue.created_by == user)
        if user.role == "reporter" and user.department_id:
            cond = cond | (m.Issue.department == user.department_id)
        if depts:
            cond = cond | m.Issue.department.in_(list(depts))
        if items:
            cond = cond | m.Issue.master_item.in_(list(items))
        q = q.where(cond)
    return q


def open_issues_for(user, limit=20):
    q = visible_issues(user).where(m.Issue.status != "resolved")
    return list(q.order_by(m.Issue.priority.asc(), m.Issue.created_at.desc()).limit(limit))


def issues_for_master(user, master_item_id):
    if not master_item_id:
        return []
    return list(visible_issues(user).where(m.Issue.master_item == master_item_id, m.Issue.status != "resolved")
                .order_by(m.Issue.created_at.desc()))


# ------------------------------------------------------------------ 提出ルール・未提出
FREQ_LABELS = {"daily": "毎日", "weekly": "毎週", "monthly": "毎月", "none": "任意"}


def period_of(freq, d):
    """日付 d を含む提出期間 (開始, 終了)"""
    if freq == "weekly":
        ws = int(get_setting("week_start") or 0)
        start = d - dt.timedelta(days=(d.weekday() - ws) % 7)
        return start, start + dt.timedelta(days=6)
    if freq == "monthly":
        start = d.replace(day=1)
        nxt = (start + dt.timedelta(days=32)).replace(day=1)
        return start, nxt - dt.timedelta(days=1)
    return d, d


def rule_templates():
    return [t for t in m.ReportTemplate.select().where(m.ReportTemplate.active == True)  # noqa: E712
            .order_by(m.ReportTemplate.sort, m.ReportTemplate.id) if t.rule["freq"] != "none"]


def rule_targets(template, department=None):
    """提出対象：個人の報告なら職員、部署の報告なら部署"""
    rule = template.rule
    depts = rule.get("departments") or template.departments or []
    if department:
        if depts and department not in depts:
            return []
        depts = [department]
    if template.scope == "department":
        if not depts:   # 部署の報告は、対象部署（利用部署）を選んだときだけ提出チェックする
            return []
        q = m.Department.select().where(m.Department.active == True, m.Department.id.in_(depts))  # noqa: E712
        return list(q.order_by(m.Department.sort, m.Department.id))
    q = m.User.select().where(m.User.active == True, m.User.daily_required == True)  # noqa: E712
    if depts:
        q = q.where(m.User.department.in_(depts))
    if rule.get("roles"):
        q = q.where(m.User.role.in_(rule["roles"]))
    return list(q.order_by(m.User.department, m.User.kana, m.User.name))


def is_due_date(template, d):
    """d がこの帳票の提出対象日（期間の判定日）か"""
    rule = template.rule
    if rule["freq"] == "daily":
        return d.weekday() in (rule.get("weekdays") or [])
    return True


def submitted_keys(template, start, end):
    """期間内に提出済み（下書き以外）の (対象ID, 報告日) 集合"""
    q = (m.Report.select(m.Report.author, m.Report.department, m.Report.report_date, m.Report.status, m.Report.id)
         .where(m.Report.template == template, m.Report.report_date >= start, m.Report.report_date <= end))
    out = {}
    for r in q:
        key = r.department_id if template.scope == "department" else r.author_id
        if r.status == "draft":
            out.setdefault((key, r.report_date), ("draft", r.id))
        else:
            out[(key, r.report_date)] = (r.status, r.id)
    return out


def missing(date, department=None, templates=None, viewer=None):
    """date を含む期間について、提出されていない (帳票, 対象) の一覧。
    返り値: [{"template", "target", "name", "sub", "kind": "user|department", "start", "end", "due", "overdue"}]"""
    out = []
    today = dt.date.today()
    depts = staff_departments(viewer)
    for t in rule_templates() if templates is None else templates:
        rule = t.rule
        if not is_due_date(t, date):
            continue
        start, end = period_of(rule["freq"], date)
        if rule["freq"] != "daily" and date < end:
            # 週報・月報は、終わった直近の期間を対象にする
            start, end = period_of(rule["freq"], start - dt.timedelta(days=1))
        due = end + dt.timedelta(days=int(rule.get("due_days") or 0))
        if rule["freq"] != "daily" and today <= due and date < due:
            continue   # まだ期限前
        got = submitted_keys(t, start, end)
        done = {k for (k, _d), (st, _id) in got.items() if st != "draft"}
        for target in rule_targets(t, department):
            if target.id in done:
                continue
            is_dept = t.scope == "department"
            if depts is not None and (target.id if is_dept else target.department_id) not in depts:
                continue
            out.append({"template": t, "target": target, "kind": "department" if is_dept else "user",
                        "name": target.name,
                        "sub": "" if is_dept else (target.department.name if target.department else ""),
                        "start": start, "end": end, "due": due, "overdue": today > due})
    return out


def unsubmitted(date, department=None):
    """互換用：date に毎日提出の帳票を出していない職員（重複なし）"""
    seen, users = set(), []
    for x in missing(date, department, [t for t in rule_templates() if t.rule["freq"] == "daily"]):
        if x["kind"] == "user" and x["target"].id not in seen:
            seen.add(x["target"].id)
            users.append(x["target"])
    return users


def my_obligations(user, date=None):
    """自分（と自部署）の、今の期間の提出状況。ホーム画面用。"""
    date = date or dt.date.today()
    out = []
    for t in rule_templates():
        if t.departments and user.department_id not in t.departments:
            continue
        rule = t.rule
        if t.scope == "department":
            targets = [d for d in rule_targets(t, user.department_id)] if user.department_id else []
            key = user.department_id
        else:
            targets = [u for u in rule_targets(t) if u.id == user.id]
            key = user.id
        if not targets:
            continue
        if not is_due_date(t, date):
            continue
        start, end = period_of(rule["freq"], date)
        if rule["freq"] != "daily":
            # 週報・月報：前の期間が未提出ならそれを、提出済みなら今の期間（終わり3日前から）を出す
            ps, pe = period_of(rule["freq"], start - dt.timedelta(days=1))
            prev_done = any(k == key and st_ != "draft" for (k, _d), (st_, _r) in submitted_keys(t, ps, pe).items())
            if not prev_done and t.created_at.date() <= pe:
                start, end = ps, pe
            elif (end - date).days > 3:
                continue
        got = submitted_keys(t, start, end)
        st = None
        rid = None
        for (k, _d), (status, report_id) in got.items():
            if k == key and (st is None or st == "draft"):
                st, rid = status, report_id
        due = end + dt.timedelta(days=int(rule.get("due_days") or 0))
        out.append({"template": t, "status": st, "report_id": rid, "start": start, "end": end, "due": due,
                    "dept": t.scope == "department"})
    return out


def remind_unsubmitted(date, by=None):
    items = missing(date, viewer=by)
    notified = set()
    for x in items:
        t = x["template"]
        if x["kind"] == "user":
            recipients = [x["target"]]
        else:
            recipients = list(m.User.select().where(m.User.department == x["target"], m.User.active == True))  # noqa: E712
        for u in recipients:
            if (u.id, t.id) in notified:
                continue
            notified.add((u.id, t.id))
            label = f"{x['start'].month}/{x['start'].day}" if x["start"] == x["end"] else \
                f"{x['start'].month}/{x['start'].day}〜{x['end'].month}/{x['end'].day}"
            who = "部署の" if x["kind"] == "department" else ""
            notify(u, f"{label} の{who}「{t.name}」が未提出です", f"/reports/new?template={t.id}&date={x['start'].isoformat()}")
    audit(by, "remind.unsubmitted", date.isoformat(), {"count": len(items)})
    return items


def submission_matrix(template, year, month, department=None, viewer=None):
    """提出状況表：対象 × 期間。cell = None(対象外) / ("missing"|"draft"|"submitted"|"approved"|"rejected", report_id, overdue)"""
    first = dt.date(year, month, 1)
    last = ((first + dt.timedelta(days=32)).replace(day=1)) - dt.timedelta(days=1)
    rule = template.rule
    freq = rule["freq"] if rule["freq"] != "none" else "daily"
    periods = []
    d = first
    while d <= last:
        p = period_of(freq, d)
        if p not in periods and (freq != "daily" or d.weekday() in (rule.get("weekdays") or range(7))):
            periods.append(p)
        d += dt.timedelta(days=1)
    targets = rule_targets(template, department)
    depts = staff_departments(viewer)
    if depts is not None:
        targets = [t for t in targets if (t.id if template.scope == "department" else t.department_id) in depts]
    got = submitted_keys(template, periods[0][0] if periods else first, periods[-1][1] if periods else last)
    today = dt.date.today()
    rows = []
    for tg in targets:
        cells = []
        done = 0
        for (s, e) in periods:
            hit = None
            for (k, rd), (st, rid) in got.items():
                if k == tg.id and s <= rd <= e and (hit is None or hit[0] == "draft"):
                    hit = (st, rid)
            due = e + dt.timedelta(days=int(rule.get("due_days") or 0))
            if hit:
                cells.append((hit[0], hit[1], False))
                if hit[0] != "draft":
                    done += 1
            elif s > today:
                cells.append(None)
            else:
                cells.append(("missing", None, today > due))
        expected = sum(1 for (s, _e) in periods if s <= today)
        rows.append({"target": tg, "cells": cells, "done": done, "expected": expected,
                     "rate": round(done / expected * 100) if expected else None})
    return {"periods": periods, "rows": rows, "freq": freq}


# ------------------------------------------------------------------ 集計
def aggregate(user, start, end, axis="master", template_id=None, master_type=None):
    """axis: master / department / author / template / date"""
    q = visible_reports(user, m.Report.select()).where(
        m.Report.report_date >= start, m.Report.report_date <= end, m.Report.status != "draft")
    if template_id:
        q = q.where(m.Report.template == template_id)
    rows = {}
    default_cost = int(get_setting("default_hourly_cost") or 0)
    users = {u.id: u for u in m.User.select()}
    for r in q:
        if axis == "master":
            key = r.master_item_id
        elif axis == "department":
            key = r.department_id
        elif axis == "author":
            key = r.author_id
        elif axis == "template":
            key = r.template_id
        else:
            key = r.report_date.isoformat()
        row = rows.setdefault(key, {"key": key, "count": 0, "minutes": 0, "cost": 0, "authors": set()})
        row["count"] += 1
        row["minutes"] += r.work_minutes or 0
        u = users.get(r.author_id)
        rate = (u.hourly_cost if u and u.hourly_cost else default_cost)
        row["cost"] += round((r.work_minutes or 0) / 60 * rate)
        row["authors"].add(r.author_id)
    # ラベル付け
    if axis == "master":
        items = {i.id: i for i in m.MasterItem.select().where(m.MasterItem.id.in_([k for k in rows if k] or [0]))}
        if master_type:
            rows = {k: v for k, v in rows.items() if k in items and items[k].type.key == master_type}
        for k, v in rows.items():
            it = items.get(k)
            v["label"] = it.name if it else "（未指定）"
            v["type"] = it.type.name if it else ""
            v["planned_hours"] = it.planned_hours if it else 0
            v["budget"] = it.budget if it else 0
            v["id"] = k
    elif axis == "department":
        names = {d.id: d.name for d in m.Department.select()}
        for k, v in rows.items():
            v["label"] = names.get(k, "（未所属）")
    elif axis == "author":
        for k, v in rows.items():
            v["label"] = users[k].name if k in users else "?"
    elif axis == "template":
        names = {t.id: t.name for t in m.ReportTemplate.select()}
        for k, v in rows.items():
            v["label"] = names.get(k, "?")
    else:
        for k, v in rows.items():
            v["label"] = k
    out = sorted(rows.values(), key=lambda x: (-x["minutes"], str(x["label"])))
    if axis == "date":
        out.sort(key=lambda x: x["label"])
    for v in out:
        v["authors"] = len(v["authors"])
        v["hours"] = round(v["minutes"] / 60, 1)
    return out


def master_progress(item, viewer=None):
    """案件・現場の累計実績 vs 予定工数"""
    q = m.Report.select(fn.SUM(m.Report.work_minutes))
    if viewer:
        q = visible_reports(viewer, q)
    total = (q.where(m.Report.master_item == item, m.Report.status != "draft").scalar() or 0)
    hours = round(total / 60, 1)
    rate = round(hours / item.planned_hours * 100) if item.planned_hours else None
    return {"hours": hours, "planned": item.planned_hours, "rate": rate}


def attendance_records(viewer, start, end):
    return m.Attendance.select().where(m.Attendance.date >= start, m.Attendance.date <= end,
                                       m.Attendance.user.in_(staff_query(viewer).select(m.User.id)))


def attendance_gaps(start, end, threshold=None, viewer=None):
    """勤怠打刻（取込データ）と日報作業時間の乖離"""
    threshold = threshold if threshold is not None else int(get_setting("attendance_gap_minutes") or 60)
    out = []
    att = attendance_records(viewer, start, end)
    for a in att:
        rep = (m.Report.select(fn.SUM(m.Report.work_minutes))
               .where(m.Report.author == a.user_id, m.Report.report_date == a.date,
                      m.Report.status != "draft").scalar() or 0)
        gap = a.minutes - rep
        if abs(gap) >= threshold:
            out.append({"user": a.user, "date": a.date, "attendance": a.minutes, "report": rep, "gap": gap})
    out.sort(key=lambda x: (-abs(x["gap"])))
    return out


# ------------------------------------------------------------------ 週報・月報の下書き
def period_reports(user, start, end, department=None):
    """週報・月報の材料：個人なら自分の日報・作業報告、部署なら部署の日報"""
    q = (m.Report.select().join(m.ReportTemplate)
         .where(m.Report.report_date >= start, m.Report.report_date <= end,
                m.ReportTemplate.kind.in_(["daily", "work"]), m.Report.status != "draft"))
    if department:
        q = q.where(m.Report.department == department, m.ReportTemplate.scope == "department")
    else:
        q = q.where(m.Report.author == user)
    return list(q.order_by(m.Report.report_date, m.Report.id))


def report_digest(r, limit=60):
    """報告の要点を1行で（一覧・週報下書き・タイムライン用）。閲覧制限・申し送り・引継ぎ項目は使わない。"""
    data = r.data or {}
    for f in forms.fields(r.tversion.schema):
        if f.get("restricted") or f.get("issue") or f.get("carry_from"):
            continue
        v = data.get(f["key"])
        if f["type"] == "table" and v:
            cols = [c["key"] for c in f.get("columns", []) if c.get("type", "text") == "text"]
            key = cols[1] if len(cols) > 1 and f["columns"][0].get("key") in ("time", "category") else (cols[0] if cols else None)
            items = [str(row.get(key, "")).strip() for row in v if key and row.get(key)]
            if items:
                return "、".join(items)[:limit]
        if f["type"] == "textarea" and isinstance(v, str) and v.strip():
            return v.strip().splitlines()[0][:limit]
    return ""


def numeric_totals(reports):
    """複数の報告の数値項目を集計 → [(label, value, unit, agg)]（項目キー単位、版をまたいで集計）"""
    order, defs, vals = [], {}, {}
    for r in reports:
        for f in forms.numeric_fields(r.tversion.schema):
            if f.get("restricted"):
                continue
            k = f["key"]
            if k not in defs:
                defs[k] = f
                order.append(k)
            vals.setdefault(k, []).append((r.data or {}).get(k))
    out = []
    for k in order:
        v = forms.aggregate_values(defs[k], vals[k])
        if v is not None:
            out.append((defs[k]["label"], v, defs[k].get("unit", ""), defs[k].get("agg", "sum")))
    return out


def compose_period_draft(user, start, end, department=None):
    """日報から週報・月報の下書きを機械的に集約（AIなしで成立する版）"""
    reps = period_reports(user, start, end, department)
    total = sum(r.work_minutes or 0 for r in reps)
    by_master = {}
    lines = []
    for r in reps:
        main = report_digest(r)
        who = f"（{r.author.name}）" if department else ""
        lines.append(f"・{r.report_date.month}/{r.report_date.day} {r.template.name}{who} {main}".rstrip())
        name = r.master_item.name if r.master_item else "その他"
        by_master[name] = by_master.get(name, 0) + (r.work_minutes or 0)
    iq = visible_issues(user).where(m.Issue.created_at >= dt.datetime.combine(start, dt.time()),
                                m.Issue.created_at <= dt.datetime.combine(end, dt.time(23, 59)))
    iq = iq.where(m.Issue.department == department) if department else iq.where(m.Issue.created_by == user)
    issues = list(iq)
    summary = "\n".join(lines) or "（期間内の日報はありません）"
    breakdown = "\n".join(f"・{k}：{v // 60}時間{v % 60:02d}分" for k, v in
                          sorted(by_master.items(), key=lambda x: -x[1]) if v)
    nums = numeric_totals(reps)
    numbers = "\n".join(f"・{label}（{forms.AGG_LABELS.get(agg, '')}）：{forms.fmt_num(v, unit)}"
                        for label, v, unit, agg in nums) or "（数値項目なし）"
    issue_text = "\n".join(f"・[{i.status_label}] {i.title}" for i in issues) or "なし"
    # 目標（月報のみ意味がある）
    kpi_lines = []
    if start.day == 1:
        period = start.strftime("%Y-%m")
        for row in kpi_progress(period, user=None if department else user, department=department):
            kpi_lines.append(f"・{row['template'].name} {row['label']}：目標 {forms.fmt_num(row['target'], row['unit'])}"
                             f" ／ 実績 {forms.fmt_num(row['actual'], row['unit'])}"
                             + (f"（達成率 {row['rate']}%）" if row["rate"] is not None else ""))
    return {
        "summary": summary,
        "breakdown": breakdown,
        "numbers": numbers,
        "issues": issue_text,
        "kpi": "\n".join(kpi_lines),
        "total_minutes": total,
        "count": len(reps),
    }


# ------------------------------------------------------------------ 数値の集計・目標
def numeric_summary(user, template, start, end, axis="author"):
    """帳票の数値項目を軸ごとに集計。返り値: {"fields": [...], "rows": [{"label", "values": {key: v}, "count"}]}"""
    q = visible_reports(user, m.Report.select()).where(
        m.Report.template == template, m.Report.report_date >= start, m.Report.report_date <= end,
        m.Report.status != "draft")
    flds = [f for f in forms.numeric_fields(template.latest().schema) if not f.get("restricted")]
    groups = {}
    labels = {}
    for r in q.order_by(m.Report.report_date):
        if axis == "author":
            k, lab = r.author_id, r.author.name
        elif axis == "department":
            k, lab = r.department_id, (r.department.name if r.department else "（未所属）")
        elif axis == "master":
            k, lab = r.master_item_id, (r.master_item.name if r.master_item else "（未指定）")
        elif axis == "month":
            k = lab = r.report_date.strftime("%Y-%m")
        else:
            k, lab = r.report_date.isoformat(), r.report_date.strftime("%m/%d")
        labels[k] = lab
        g = groups.setdefault(k, {"count": 0, "vals": {}})
        g["count"] += 1
        for f in flds:
            g["vals"].setdefault(f["key"], []).append((r.data or {}).get(f["key"]))
    rows = []
    for k, g in groups.items():
        rows.append({"key": k, "label": labels[k], "count": g["count"],
                     "values": {f["key"]: forms.aggregate_values(f, g["vals"].get(f["key"], [])) for f in flds}})
    if axis in ("month", "date"):
        rows.sort(key=lambda x: x["key"])
    else:
        rows.sort(key=lambda x: str(x["label"]))
    total = {f["key"]: forms.aggregate_values(f, [v for g in groups.values() for v in g["vals"].get(f["key"], [])])
             for f in flds}
    return {"fields": flds, "rows": rows, "total": total}


def kpi_progress(period, user=None, department=None, template=None):
    """月の目標と実績。user / department を指定（両方Noneなら全目標）"""
    q = m.Target.select().where(m.Target.period == period)
    if user is not None:
        q = q.where(m.Target.user == user)
    if department is not None:
        q = q.where(m.Target.department == department)
    if template is not None:
        q = q.where(m.Target.template == template)
    y, mo = map(int, period.split("-"))
    start = dt.date(y, mo, 1)
    end = ((start + dt.timedelta(days=32)).replace(day=1)) - dt.timedelta(days=1)
    out = []
    for t in q:
        f = next((x for x in forms.fields(t.template.latest().schema) if x["key"] == t.field_key), None)
        if not f or f.get("restricted"):
            continue
        rq = m.Report.select().where(m.Report.template == t.template, m.Report.report_date >= start,
                                     m.Report.report_date <= end, m.Report.status != "draft")
        rq = rq.where(m.Report.author == t.user_id) if t.user_id else rq.where(m.Report.department == t.department_id)
        actual = forms.aggregate_values(f, [(r.data or {}).get(t.field_key) for r in rq])
        rate = round(actual / t.value * 100) if (actual is not None and t.value) else None
        out.append({"target_obj": t, "template": t.template, "key": t.field_key, "label": f["label"],
                    "unit": f.get("unit", ""), "target": t.value, "actual": actual, "rate": rate,
                    "who": t.user.name if t.user_id else (t.department.name if t.department_id else "")})
    return out
