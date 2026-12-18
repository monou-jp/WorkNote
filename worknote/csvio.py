"""CSV入出力（Excel で開けるよう UTF-8 BOM 付き）"""
import csv
import datetime as dt
import io

from . import forms
from . import models as m
from .core import hash_password, hooks

BOM = "﻿"


def _write(rows, header):
    buf = io.StringIO()
    buf.write(BOM)
    w = csv.writer(buf, lineterminator="\r\n")
    def safe(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")):
            return "'" + value
        return value

    w.writerow(map(safe, header))
    for r in rows:
        w.writerow(map(safe, r))
    return buf.getvalue()


def read_csv(raw):
    """bytes → list[dict]。UTF-8(BOM有無)/Shift_JIS(cp932) を自動判別"""
    for enc in ("utf-8-sig", "cp932"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("文字コードを判別できません（UTF-8 か Shift_JIS で保存してください）")
    rd = csv.DictReader(io.StringIO(text))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in rd]


# ------------------------------------------------------------------ 報告
BASE_COLS = ["ID", "報告日", "期間終了", "テンプレート", "版", "報告者ID", "報告者", "部署", "主集計軸",
             "件名", "作業時間(分)", "状態", "提出日時", "承認日時"]


def reports_to_csv(reports, template_id=None, viewer=None):
    """テンプレートを指定すると項目ごとの列に展開。未指定なら全項目を1列(JSON)にまとめる。"""
    names = {i.id: i.name for i in m.MasterItem.select()}
    field_cols = []
    if template_id:
        tpl = m.ReportTemplate.get_or_none(m.ReportTemplate.id == template_id)
        if tpl:
            seen = set()
            for tv in tpl.versions.order_by(m.TemplateVersion.version.desc()):
                for f in forms.fields(tv.schema):
                    if f["type"] != "heading" and f["key"] not in seen:
                        seen.add(f["key"])
                        field_cols.append(f)
    header = BASE_COLS + ([f["label"] for f in field_cols] if field_cols else ["内容"])
    rows = []
    for r in reports:
        row = [r.id, r.report_date.isoformat(), r.period_end.isoformat() if r.period_end else "",
               r.template.name, r.tversion.version, r.author.username, r.author.name,
               r.department.name if r.department else "", r.master_item.name if r.master_item else "",
               r.title, r.work_minutes, r.status_label,
               r.submitted_at.isoformat(sep=" ") if r.submitted_at else "",
               r.approved_at.isoformat(sep=" ") if r.approved_at else ""]
        data = r.data or {}
        from .services import can_see_restricted
        see = viewer is None or can_see_restricted(viewer, r)
        if field_cols:
            version_fields = {f["key"]: f for f in forms.fields(r.tversion.schema)}
            for column in field_cols:
                f = version_fields.get(column["key"])
                if not f or (not see and (f.get("restricted") or column.get("restricted"))):
                    row.append("")
                else:
                    row.append(forms.display_value(f, data.get(f["key"]), names))
        else:
            parts = []
            for f in forms.fields(r.tversion.schema):
                if f.get("restricted") and not see:
                    continue
                s = forms.display_value(f, data.get(f["key"]), names)
                if s:
                    parts.append(f"{f['label']}: {s}")
            row.append("\n".join(parts))
        for out in hooks.fire("csv_export_row", report=r, row=row):
            if out:
                row = out
        rows.append(row)
    return _write(rows, header)


def import_reports(raw, template, user):
    """既存Excel日報の移行。列: 報告日, 報告者ID, (項目の表示名またはキー)… 状態(任意)
    取込データは「提出済」または「承認済」で登録（承認フローは通さない）。"""
    from . import services
    rows = read_csv(raw)
    tv = template.latest()
    flds = [f for f in forms.fields(tv.schema) if f["type"] not in ("heading", "photo", "file", "signature")]
    users = {u.username: u for u in m.User.select()}
    masters = {}
    for it in m.MasterItem.select().join(m.MasterType):
        masters[(it.type.key, it.name)] = it.id
        if it.code:
            masters[(it.type.key, it.code)] = it.id
    ok, errors = 0, []
    for i, row in enumerate(rows, start=2):
        u = users.get(row.get("報告者ID") or row.get("username", ""))
        d = row.get("報告日") or row.get("date", "")
        try:
            day = dt.date.fromisoformat(d.replace("/", "-"))
        except ValueError:
            errors.append(f"{i}行目: 報告日が不正です（{d}）")
            continue
        if not u:
            errors.append(f"{i}行目: 報告者IDが見つかりません")
            continue
        raw_data = {}
        for f in flds:
            v = row.get(f["label"], row.get(f["key"]))
            if v in (None, ""):
                continue
            if f["type"] == "master":
                v = masters.get((f["master"], v))
            elif f["type"] == "duration":
                parts = v.replace("〜", "-").replace("~", "-").split("-")
                v = {"start": parts[0].strip(), "end": parts[1].strip() if len(parts) > 1 else "", "break": 0}
            elif f["type"] == "multiselect":
                v = [x.strip() for x in v.replace("、", ",").split(",") if x.strip()]
            elif f["type"] in ("checklist", "table", "location"):
                continue
            raw_data[f["key"]] = v
        if "work_date" in {f["key"] for f in flds}:
            raw_data["work_date"] = day.isoformat()
        try:
            r = services.save_report(u, template, raw_data, action="draft", report_date=day)
        except services.ValidationFailed as e:
            errors.append(f"{i}行目: {e.errors}")
            continue
        r.status = "approved" if row.get("状態") in ("承認済", "approved") else "submitted"
        r.submitted_at = r.approved_at = dt.datetime.combine(day, dt.time(18))
        if r.status != "approved":
            r.approved_at = None
        r.save()
        ok += 1
    return ok, errors


# ------------------------------------------------------------------ 職員
USER_COLS = ["ユーザーID", "氏名", "ふりがな", "メール", "部署", "権限", "日報対象", "時間単価", "有効", "初期パスワード"]


def users_to_csv():
    rows = [[u.username, u.name, u.kana, u.email, u.department.name if u.department else "", u.role_label,
             "1" if u.daily_required else "0", u.hourly_cost, "1" if u.active else "0", ""]
            for u in m.User.select().order_by(m.User.id)]
    return _write(rows, USER_COLS)


def import_users(raw):
    rows = read_csv(raw)
    role_map = {v: k for k, v in m.ROLES.items()}
    depts = {d.name: d for d in m.Department.select()}
    created = updated = 0
    errors = []
    for i, row in enumerate(rows, start=2):
        un = row.get("ユーザーID", "")
        if not un:
            errors.append(f"{i}行目: ユーザーIDがありません")
            continue
        from .security import check_password_policy
        password = row.get("初期パスワード")
        error = password and check_password_policy(password, un)
        if error:
            errors.append(f"{i}行目: {error}")
            continue
        dname = row.get("部署", "")
        dept = None
        if dname:
            dept = depts.get(dname) or m.Department.create(name=dname)
            depts[dname] = dept
        role = role_map.get(row.get("権限", ""), row.get("権限") if row.get("権限") in m.ROLES else "reporter")
        u = m.User.get_or_none(m.User.username == un)
        vals = dict(name=row.get("氏名") or un, kana=row.get("ふりがな", ""), email=row.get("メール", ""),
                    department=dept, role=role, daily_required=row.get("日報対象", "1") != "0",
                    hourly_cost=int(row.get("時間単価") or 0) if (row.get("時間単価") or "0").isdigit() else 0,
                    active=row.get("有効", "1") != "0")
        if u:
            for k, v in vals.items():
                setattr(u, k, v)
            if password:
                u.password_hash = hash_password(password)
                u.must_change_password = True
                u.password_changed_at = m.now()
            u.save()
            if password or not u.active:
                m.Session.delete().where(m.Session.user == u).execute()
            updated += 1
        else:
            m.User.create(username=un, must_change_password=bool(password), password_hash=hash_password(row["初期パスワード"]) if row.get("初期パスワード") else "",
                          **vals)
            created += 1
    return created, updated, errors


# ------------------------------------------------------------------ マスタ
MASTER_COLS = ["種別キー", "種別名", "コード", "名称", "親コード", "部署", "メール", "住所", "予定工数(時間)", "予算", "有効"]


def masters_to_csv():
    rows = []
    for it in m.MasterItem.select().join(m.MasterType).order_by(m.MasterType.sort, m.MasterItem.sort, m.MasterItem.code):
        rows.append([it.type.key, it.type.name, it.code, it.name, it.parent.code if it.parent else "",
                     it.department.name if it.department else "", it.email, it.address, it.planned_hours,
                     it.budget, "1" if it.active else "0"])
    return _write(rows, MASTER_COLS)


def import_masters(raw):
    rows = read_csv(raw)
    types = {t.key: t for t in m.MasterType.select()}
    depts = {d.name: d for d in m.Department.select()}
    created = updated = 0
    errors = []
    for i, row in enumerate(rows, start=2):
        tk = row.get("種別キー", "")
        name = row.get("名称", "")
        if not tk or not name:
            errors.append(f"{i}行目: 種別キーと名称は必須です")
            continue
        t = types.get(tk) or m.MasterType.create(key=tk, name=row.get("種別名") or tk)
        types[tk] = t
        code = row.get("コード", "")
        q = m.MasterItem.select().where(m.MasterItem.type == t)
        it = (q.where(m.MasterItem.code == code).first() if code else q.where(m.MasterItem.name == name).first())
        try:
            ph = float(row.get("予定工数(時間)") or 0)
            bd = int(float(row.get("予算") or 0))
        except ValueError:
            errors.append(f"{i}行目: 数値が不正です")
            continue
        vals = dict(name=name, code=code, department=depts.get(row.get("部署", "")),
                    email=row.get("メール", ""), address=row.get("住所", ""), planned_hours=ph,
                    budget=bd, active=row.get("有効", "1") != "0")
        if it:
            for k, v in vals.items():
                setattr(it, k, v)
            it.save()
            updated += 1
        else:
            it = m.MasterItem.create(type=t, **vals)
            created += 1
        if row.get("親コード"):
            parent = m.MasterItem.get_or_none(m.MasterItem.code == row["親コード"])
            if parent:
                it.parent = parent
                it.save()
    return created, updated, errors


# ------------------------------------------------------------------ 予定・勤怠
def import_schedules(raw):
    """列: 日付, ユーザーID, 内容, 開始, 終了, マスタ種別キー, マスタ名またはコード, テンプレート名"""
    rows = read_csv(raw)
    users = {u.username: u for u in m.User.select()}
    tpls = {t.name: t for t in m.ReportTemplate.select()}
    n, errors = 0, []
    for i, row in enumerate(rows, start=2):
        u = users.get(row.get("ユーザーID", ""))
        try:
            d = dt.date.fromisoformat(row.get("日付", "").replace("/", "-"))
        except ValueError:
            errors.append(f"{i}行目: 日付が不正です")
            continue
        if not u:
            errors.append(f"{i}行目: ユーザーIDが見つかりません")
            continue
        mi = None
        if row.get("マスタ種別キー") and row.get("マスタ名またはコード"):
            v = row["マスタ名またはコード"]
            mi = (m.MasterItem.select().join(m.MasterType)
                  .where(m.MasterType.key == row["マスタ種別キー"], (m.MasterItem.name == v) | (m.MasterItem.code == v))
                  .first())
        m.Schedule.create(user=u, date=d, title=row.get("内容") or (mi.name if mi else "予定"),
                          start_time=row.get("開始", ""), end_time=row.get("終了", ""), master_item=mi,
                          template=tpls.get(row.get("テンプレート名", "")))
        n += 1
    return n, errors


def import_attendance(raw):
    """勤怠打刻CSV。列: ユーザーID, 日付, 出勤, 退勤, 休憩(分)  または ユーザーID, 日付, 労働時間(分)"""
    from .forms import calc_minutes
    rows = read_csv(raw)
    users = {u.username: u for u in m.User.select()}
    n, errors = 0, []
    for i, row in enumerate(rows, start=2):
        u = users.get(row.get("ユーザーID", ""))
        try:
            d = dt.date.fromisoformat(row.get("日付", "").replace("/", "-"))
        except ValueError:
            errors.append(f"{i}行目: 日付が不正です")
            continue
        if not u:
            errors.append(f"{i}行目: ユーザーIDが見つかりません")
            continue
        if row.get("労働時間(分)"):
            mins = int(float(row["労働時間(分)"]))
        else:
            mins = calc_minutes(row.get("出勤", ""), row.get("退勤", ""), int(row.get("休憩(分)") or 0))
        m.Attendance.delete().where(m.Attendance.user == u, m.Attendance.date == d).execute()
        m.Attendance.create(user=u, date=d, start_time=row.get("出勤", ""), end_time=row.get("退勤", ""), minutes=mins)
        n += 1
    return n, errors


def aggregate_to_csv(rows, axis_label):
    return _write([[r["label"], r["count"], r["minutes"], r["hours"], r.get("planned_hours", ""),
                    r["cost"], r["authors"]] for r in rows],
                  [axis_label, "件数", "作業時間(分)", "作業時間(時間)", "予定工数(時間)", "原価目安", "人数"])


def audit_to_csv(logs):
    return _write([[a.created_at.isoformat(sep=" "), a.username, a.action, a.target, a.detail, a.ip] for a in logs],
                  ["日時", "ユーザー", "操作", "対象", "内容", "IP"])
