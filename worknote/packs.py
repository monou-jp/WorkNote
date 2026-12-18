"""業種パック（テンプレート一式）の読み込み・書き出し・サンプルデータ生成"""
import datetime as dt
import glob
import json
import os
import random

from . import forms
from . import models as m
from .config import Config

FORMAT = "worknote-pack/1"


class PackError(ValueError):
    pass


def list_bundled():
    out = []
    for p in sorted(glob.glob(os.path.join(Config.PACK_DIR, "*.json"))):
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            out.append({"file": os.path.basename(p), **d["pack"],
                        "templates": [t["name"] for t in d.get("templates", [])]})
        except (ValueError, KeyError):
            continue
    return out


def load_bundled(pack_id):
    p = os.path.join(Config.PACK_DIR, os.path.basename(pack_id) + ".json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def validate_pack(data):
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise PackError("WorkNote のパック形式ではありません")
    if not data.get("pack", {}).get("id"):
        raise PackError("pack.id がありません")
    for t in data.get("templates", []):
        try:
            forms.validate_schema(t.get("schema"))
        except forms.SchemaError as e:
            raise PackError(f"{t.get('name')}: {e}")
    return True


def install(data, user=None, with_sample=False, replace=False):
    """パックを取り込む。同名テンプレートがあれば新しい版として追加（replace=Trueのとき）か、スキップ。"""
    validate_pack(data)
    pid = data["pack"]["id"]
    result = {"templates": [], "skipped": [], "masters": 0}
    with m.db.atomic():
        for i, mt in enumerate(data.get("master_types", [])):
            obj, created = m.MasterType.get_or_create(key=mt["key"], defaults={
                "name": mt["name"], "is_customer": mt.get("is_customer", False),
                "has_plan": mt.get("has_plan", False), "sort": i})
            if not created:
                changed = False
                for k in ("is_customer", "has_plan"):
                    if mt.get(k) and not getattr(obj, k):
                        setattr(obj, k, True)
                        changed = True
                if changed:
                    obj.save()
        for i, t in enumerate(data.get("templates", [])):
            exist = m.ReportTemplate.get_or_none(m.ReportTemplate.name == t["name"])
            if exist and not replace:
                result["skipped"].append(t["name"])
                continue
            if exist:
                tpl = exist
                ver = (tpl.latest().version if tpl.latest() else 0) + 1
            else:
                tpl = m.ReportTemplate.create(
                    name=t["name"], kind=t.get("kind", "daily"), description=t.get("description", ""),
                    pack=pid, sort=i + m.ReportTemplate.select().count(),
                    approval_steps=t.get("approval_steps"), customer_report=t.get("customer_report", False),
                    primary_master=t.get("primary_master", ""), scope=t.get("scope", "personal"),
                    submit_rule=t.get("submit_rule"), icon=t.get("icon", ""), color=t.get("color", ""))
                ver = 1
            m.TemplateVersion.create(template=tpl, version=ver, schema=t["schema"],
                                     pdf_layout=t.get("pdf_layout"), created_by=user,
                                     note=f"パック {data['pack']['name']} v{data['pack'].get('version', '')}")
            tpl.current_version = ver
            tpl.save()
            result["templates"].append(t["name"])
        tmap = {t.name: t for t in m.ReportTemplate.select()}
        for p in data.get("phrases", []):
            tpl = tmap.get(p.get("template"))
            m.Phrase.get_or_create(template=tpl, field_key=p.get("field", ""), text=p["text"])
        if with_sample:
            types = {t.key: t for t in m.MasterType.select()}
            for s in data.get("sample", {}).get("masters", []):
                mt = types.get(s["type"])
                if not mt:
                    continue
                _, created = m.MasterItem.get_or_create(type=mt, name=s["name"], defaults={
                    "code": s.get("code", ""), "planned_hours": s.get("planned_hours", 0),
                    "budget": s.get("budget", 0), "email": s.get("email", "")})
                result["masters"] += int(created)
    return result


def export(template_ids, pack_id="custom", name="独自パック", description="", include_masters=False):
    tpls = list(m.ReportTemplate.select().where(m.ReportTemplate.id.in_(template_ids)))
    keys = set()
    out_t = []
    for t in tpls:
        tv = t.latest()
        for f in forms.fields(tv.schema):
            if f["type"] == "master":
                keys.add(f["master"])
        out_t.append({"name": t.name, "kind": t.kind, "description": t.description,
                      "approval_steps": t.approval_steps, "customer_report": t.customer_report,
                      "primary_master": t.primary_master, "scope": t.scope, "submit_rule": t.submit_rule,
                      "icon": t.icon, "color": t.color, "schema": tv.schema, "pdf_layout": tv.pdf_layout})
    mtypes = [{"key": mt.key, "name": mt.name, "is_customer": mt.is_customer, "has_plan": mt.has_plan}
              for mt in m.MasterType.select().where(m.MasterType.key.in_(list(keys) or [""]))]
    phrases = [{"template": p.template.name if p.template else None, "field": p.field_key, "text": p.text}
               for p in m.Phrase.select().where(m.Phrase.template.in_([t.id for t in tpls]))]
    sample = []
    if include_masters:
        for it in m.MasterItem.select().join(m.MasterType).where(m.MasterType.key.in_(list(keys) or [""])):
            sample.append({"type": it.type.key, "code": it.code, "name": it.name,
                           "planned_hours": it.planned_hours, "budget": it.budget})
    return {"format": FORMAT,
            "pack": {"id": pack_id, "name": name, "version": dt.date.today().strftime("%Y.%m.%d"),
                     "description": description},
            "master_types": mtypes, "templates": out_t, "phrases": phrases,
            "sample": {"masters": sample}}


# ------------------------------------------------------------------ サンプル報告の自動生成
SAMPLE_TEXT = [
    "予定どおり作業を実施した。", "午前中に段取り、午後から本作業。特に問題なし。",
    "前日の続きを実施。明日で完了見込み。", "お客様立会いのもと確認を行った。",
    "資材の到着が遅れたため一部作業を翌日に回した。", "清掃・片付けまで完了。",
]
SAMPLE_ISSUES = [
    "", "", "", "特になし", "脚立が1台破損。交換が必要。", "次回訪問時に部品を持参すること。",
    "至急：排水の流れが悪い箇所あり。お客様へ連絡済み。",
]


def fake_value(f, masters_by_type, rnd):
    t = f["type"]
    if t == "text":
        return rnd.choice(f.get("phrases") or ["確認済み", "通常どおり", "A-12"])
    if t == "textarea":
        if f.get("issue"):
            return rnd.choice(SAMPLE_ISSUES)
        return rnd.choice(f.get("phrases") or SAMPLE_TEXT)
    if t == "number":
        lo, hi = float(f.get("min") or 0), float(f.get("max") or 100)
        return int(rnd.uniform(lo, min(hi, lo + 100)))
    if t == "time":
        return f"{rnd.randint(8, 16):02d}:{rnd.choice(['00', '15', '30', '45'])}"
    if t == "duration":
        s = rnd.choice([8, 8, 9, 13])
        h = rnd.choice([1, 2, 3, 4]) if s >= 13 else rnd.choice([4, 8, 8, 9])
        return {"start": f"{s:02d}:00", "end": f"{min(23, s + h):02d}:{rnd.choice(['00', '30'])}",
                "break": 60 if h >= 6 else 0}
    if t == "select":
        return rnd.choice(f["options"])
    if t == "multiselect":
        return rnd.sample(f["options"], k=min(len(f["options"]), rnd.randint(1, 2)))
    if t == "checklist":
        return {i: {"v": rnd.choice(["ok", "ok", "ok", "ng", "na"]), "note": ""} for i in f["items"]}
    if t == "table":
        rows = []
        for _ in range(rnd.randint(1, 3)):
            r = {}
            for c in f["columns"]:
                if c.get("type") == "number":
                    r[c["key"]] = str(rnd.randint(1, 50))
                elif c.get("type") == "select":
                    r[c["key"]] = rnd.choice(c.get("options") or ["良"])
                else:
                    r[c["key"]] = rnd.choice(["本体", "配線", "部材A", "外周", "東側", "共用部"])
            rows.append(r)
        return rows
    if t == "master":
        items = masters_by_type.get(f["master"]) or []
        return rnd.choice(items).id if items else None
    if t == "location":
        return {"lat": 35.0758 + rnd.uniform(-0.02, 0.02), "lng": 135.2193 + rnd.uniform(-0.02, 0.02), "acc": 20}
    return None


def generate_sample_reports(days=21, seed=1):
    """デモ用：直近 days 日分の報告を全テンプレートについて生成"""
    from . import services
    rnd = random.Random(seed)
    users = list(m.User.select().where(m.User.active == True, m.User.role.in_(["reporter", "approver"])))  # noqa
    approvers = [u for u in m.User.select().where(m.User.role.in_(["approver", "admin"]))]
    masters_by_type = {}
    for it in m.MasterItem.select().join(m.MasterType):
        masters_by_type.setdefault(it.type.key, []).append(it)
    tpls = list(m.ReportTemplate.select().where(m.ReportTemplate.kind.in_(["daily", "work"])))
    today = dt.date.today()
    n = 0
    for d in range(days, 0, -1):
        day = today - dt.timedelta(days=d)
        if day.weekday() >= 5:
            continue
        for u in users:
            if rnd.random() < 0.08:   # 未提出
                continue
            tpl = rnd.choice(tpls)
            tv = tpl.latest()
            raw = {}
            for f in forms.fields(tv.schema):
                if f["type"] in ("photo", "file", "signature", "heading"):
                    continue
                v = fake_value(f, masters_by_type, rnd)
                if v is not None:
                    raw[f["key"]] = v
            raw["work_date"] = day.isoformat()
            try:
                r = services.save_report(u, tpl, raw, action="submit", report_date=day)
            except services.ValidationFailed:
                continue
            r.created_at = r.updated_at = dt.datetime.combine(day, dt.time(17, rnd.randint(0, 59)))
            r.submitted_at = r.created_at
            r.save()
            n += 1
            if d > 2 and r.status == "submitted" and approvers:
                ap = rnd.choice([a for a in approvers if a.id != u.id] or approvers)
                try:
                    if rnd.random() < 0.08:
                        services.reject(ap, r, "作業時間の記入漏れがないか確認してください。")
                    else:
                        while r.status == "submitted":
                            services.approve(ap, r, rnd.choice(["", "", "お疲れさまでした。", "確認しました。"]))
                except services.Forbidden:
                    pass
    m.Notification.delete().where(m.Notification.created_at < dt.datetime.now() - dt.timedelta(days=3)).execute()
    return n
