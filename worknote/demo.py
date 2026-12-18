"""公開デモ用データの作成（manage.py demo-reset）。cron で定期実行すると元の状態に戻る。"""
import datetime as dt
import io
import os
import random
import shutil

from . import models as m
from . import forms, packs, services, storage
from .config import Config
from .core import hash_password, set_setting

DEMO_PASSWORD = "demo1234"

DEPTS = ["営業部", "総務部", "3階東病棟", "リハビリテーション科", "サービス部", "経営企画室"]
DEMO_USERS = [
    # username, name, kana, dept, role, title
    ("admin", "門王 太郎", "もんおう たろう", "経営企画室", "admin", "システム管理者"),
    ("viewer", "経営 企画", "けいえい きかく", "経営企画室", "viewer", "事務長"),
    ("yamada", "山田 誠", "やまだ まこと", "営業部", "approver", "営業課長"),
    ("tanaka", "田中 由紀", "たなか ゆき", "営業部", "reporter", "営業"),
    ("ito", "伊藤 翔太", "いとう しょうた", "営業部", "reporter", "営業"),
    ("sato", "佐藤 美咲", "さとう みさき", "総務部", "reporter", "総務"),
    ("chief", "篠山 洋子", "ささやま ようこ", "3階東病棟", "approver", "看護師長"),
    ("nurse", "丹波 花子", "たんば はなこ", "3階東病棟", "reporter", "看護師"),
    ("nurse2", "西紀 恵", "にしき めぐみ", "3階東病棟", "reporter", "看護師"),
    ("pt", "今田 健太", "こんだ けんた", "リハビリテーション科", "reporter", "理学療法士"),
    ("leader", "福住 大輔", "ふくすみ だいすけ", "サービス部", "approver", "サービス課長"),
    ("kato", "加藤 健", "かとう けん", "サービス部", "reporter", "作業員"),
]
TEMPLATE_DEPTS = {
    "日報": ["営業部", "総務部", "経営企画室"], "営業日報": ["営業部"], "テレワーク日報": ["営業部", "総務部"],
    "週報": ["営業部", "総務部"], "月報": ["営業部", "総務部"], "出張・外出報告": ["営業部", "サービス部"],
    "1on1面談記録": None,
    "病棟日報": ["3階東病棟"], "当直日誌": ["3階東病棟", "経営企画室"], "部門業務日報": ["経営企画室"],
    "リハビリ部門日報": ["リハビリテーション科"], "部署月報": ["3階東病棟", "リハビリテーション科"],
    "会議・委員会報告": None,
    "清掃作業報告書": ["サービス部"], "施設別チェックリスト": ["サービス部"], "点検・修理報告書": ["サービス部"],
}
RANGES = {
    "inpatients": (36, 48), "admissions": (0, 5), "discharges": (0, 5), "transfers": (0, 2), "severe": (2, 7),
    "surgeries": (0, 4), "incidents": (0, 2), "falls": (0, 1), "units": (14, 24), "patients": (5, 9),
    "new_patients": (0, 2), "discharge_plans": (0, 1), "handled": (12, 55), "visits": (1, 5),
    "amount": (0, 900000), "er_walkin": (0, 8), "er_ambulance": (0, 4), "er_refused": (0, 1), "admitted": (0, 3),
    "calls": (2, 15), "bed_rate": (78, 95), "los": (12, 19), "staff_count": (1, 3), "expense": (0, 12000),
}
TEXTS = {
    "events": ["特記事項なし。", "午後に緊急入院1名。ベッドコントロールで対応。", "夜間せん妄の患者あり、見守り強化。",
               "家族面談2件実施。", "新人看護師の技術チェックを実施。"],
    "achievement": ["A社の見積が通過し、来月から契約開始予定。", "請求書発行の手順をマニュアル化した。",
                    "既存顧客3社を訪問、追加の要望をヒアリング。", "月次締めの作業を前倒しで完了。"],
    "tomorrow": ["B社への提案資料作成、午後は定例会議。", "月次報告の取りまとめ。", "C社訪問（10時）、見積作成。",
                 "請求データの確認と経理への引き渡し。"],
    "feeling": ["", "資料作成に時間がかかったので、テンプレートを作りたい。", "顧客の反応が良く手応えあり。"],
    "result": ["好感触。来週に再提案。", "予算の都合で来期に検討とのこと。", "見積依頼をいただいた。", "担当者が交代、再度ご挨拶予定。"],
    "notes": ["", "ADL改善傾向。", "退院に向けて家屋調査の日程を調整中。"],
    "content": ["新製品の説明と導入事例の紹介。", "施設見学と打合せ。"],
}
ISSUE_TEXTS = {
    "office": ["", "", "", "", "特になし", "コピー機の紙詰まりが頻発。業者に連絡済み。", "次回訪問時に資料を持参すること。",
               "B社から納期前倒しの相談あり。来週までに回答が必要。"],
    "ward": ["", "", "", "特になし", "至急：ナースコールの不具合（302号室）。施設課に連絡済み。",
             "物品（点滴スタンド）の不足。補充を依頼。", "夜勤帯の人員が不足気味。応援の調整をお願いします。"],
    "field": ["", "", "", "特になし", "脚立が1台破損。交換が必要。", "至急：排水の流れが悪い箇所あり。お客様へ連絡済み。"],
}


def _photo(text, color):
    """デモ用の写真（室内のイラスト風）。実写真の代わり。"""
    from PIL import Image, ImageDraw
    W, H = 960, 720
    r, g, b = color
    img = Image.new("RGB", (W, H), (min(255, r + 70), min(255, g + 70), min(255, b + 70)))
    d = ImageDraw.Draw(img)
    hz = 400                                   # 床と壁の境目
    for y in range(hz):                        # 壁のグラデーション
        k = y / hz
        d.line([(0, y), (W, y)], fill=(int(235 - 25 * k), int(232 - 25 * k), int(225 - 25 * k)))
    d.rectangle([0, hz, W, H], fill=(r, g, b))  # 床
    vx = W // 2
    for i in range(-8, 9):                     # 床タイル（透視）
        d.line([(vx + i * 40, hz), (vx + i * 160, H)], fill=(max(0, r - 25), max(0, g - 25), max(0, b - 25)), width=2)
    y, step = hz, 14
    while y < H:
        d.line([(0, y), (W, y)], fill=(max(0, r - 25), max(0, g - 25), max(0, b - 25)), width=2)
        y += step
        step = int(step * 1.35) + 2
    d.rectangle([600, 90, 860, 300], fill=(180, 210, 230), outline=(120, 120, 120), width=6)   # 窓
    d.line([(730, 90), (730, 300)], fill=(120, 120, 120), width=5)
    d.rectangle([90, 200, 230, hz], fill=(150, 120, 90))                                         # 扉
    d.ellipse([200, 300, 214, 314], fill=(220, 190, 80))
    d.rectangle([W - 300, H - 52, W - 12, H - 12], fill=(255, 255, 255))
    d.text((W - 288, H - 40), text, fill=(60, 60, 60))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82)
    return buf.getvalue()


def reset_demo(days=21, seed=7):
    from .config import DEMO_MODE, INSTANCE_DIR
    if (not DEMO_MODE or not Config.DEMO_MODE
            or m.db.database != os.path.join(INSTANCE_DIR, "worknote.db")
            or Config.UPLOAD_DIR != os.path.join(INSTANCE_DIR, "uploads")):
        raise RuntimeError("デモ専用の保存先でのみ初期化できます")
    m.db.drop_tables(m.ALL_MODELS, safe=True)
    m.db.create_tables(m.ALL_MODELS, safe=True)
    if os.path.isdir(Config.UPLOAD_DIR):
        shutil.rmtree(Config.UPLOAD_DIR)
    os.makedirs(Config.UPLOAD_DIR, exist_ok=True)
    rnd = random.Random(seed)
    set_setting("org_name", "医療法人デモ会・デモ丹波サービス")
    set_setting("pdf_company_info", "株式会社デモ丹波サービス\n兵庫県丹波篠山市○○町1-2-3\nTEL 079-000-0000")
    set_setting("customer_footer", "本報告書に関するお問い合わせは担当者までご連絡ください。")
    set_setting("setup_done", True)
    set_setting("approval_steps", ["上長承認"])
    set_setting("brand_color", "#1d3557")
    depts = {}
    for i, name in enumerate(DEPTS):
        depts[name] = m.Department.create(name=name, sort=i)
    users = {}
    pw = hash_password(DEMO_PASSWORD)
    for un, name, kana, dept, role, title in DEMO_USERS:
        users[un] = m.User.create(username=un, name=name, kana=kana, department=depts[dept], role=role, title=title,
                                  password_hash=pw, daily_required=role == "reporter",
                                  hourly_cost=rnd.choice([2500, 3000, 3500]), password_changed_at=m.now())
    for pid in ("general", "medical", "cleaning", "maintenance"):
        packs.install(packs.load_bundled(pid), users["admin"], with_sample=True)
    tmap = {t.name: t for t in m.ReportTemplate.select()}
    for name, dnames in TEMPLATE_DEPTS.items():
        if name in tmap:
            tmap[name].departments = [depts[d].id for d in dnames] if dnames else None
            tmap[name].save()
    # 承認者の範囲
    m.UserScope.create(user=users["yamada"], department=depts["営業部"])
    m.UserScope.create(user=users["yamada"], department=depts["総務部"])
    m.UserScope.create(user=users["chief"], department=depts["3階東病棟"])
    m.UserScope.create(user=users["chief"], department=depts["リハビリテーション科"])
    m.UserScope.create(user=users["leader"], department=depts["サービス部"])

    _generate(rnd, days, users, depts, tmap)
    _targets(tmap, users, depts)

    today = dt.date.today()
    facs = list(m.MasterItem.select().join(m.MasterType).where(m.MasterType.key == "facility"))
    custs = list(m.MasterItem.select().join(m.MasterType).where(m.MasterType.key == "customer"))
    for i in range(3):
        d = today + dt.timedelta(days=i)
        if facs:
            m.Schedule.create(user=users["kato"], date=d, start_time="09:00", end_time="11:30",
                              master_item=facs[i % len(facs)], title=f"定期清掃 {facs[i % len(facs)].name}",
                              template=tmap.get("清掃作業報告書"))
        if custs:
            m.Schedule.create(user=users["tanaka"], date=d, start_time="10:00", end_time="11:00",
                              master_item=custs[i % len(custs)], title=f"訪問 {custs[i % len(custs)].name}",
                              template=tmap.get("営業日報"))
    for r in m.Report.select().where(m.Report.status != "draft", m.Report.report_date >= today - dt.timedelta(days=10),
                                     m.Report.work_minutes > 0):
        m.Attendance.get_or_create(user=r.author, date=r.report_date,
                                   defaults={"minutes": r.work_minutes + rnd.choice([0, 15, 30, 30, 45, 120]),
                                             "start_time": "08:30", "end_time": "18:00"})
    for a in m.Approval.select():
        base = a.report.submitted_at or a.created_at
        a.created_at = base + dt.timedelta(hours=0 if a.action == "submit" else rnd.randint(14, 40))
        a.save()
    for r in m.Report.select().where(m.Report.status == "approved"):
        last = m.Approval.select().where(m.Approval.report == r).order_by(m.Approval.created_at.desc()).first()
        if last:
            r.approved_at = last.created_at
            r.save()
    for c in m.Comment.select():
        c.created_at = (c.report.submitted_at or c.created_at) + dt.timedelta(hours=16)
        c.save()
    for i in m.Issue.select().where(m.Issue.report.is_null(False)):
        i.created_at = i.report.submitted_at or i.created_at
        if i.report.report_date < today - dt.timedelta(days=7) and rnd.random() < 0.6:
            i.status = "resolved"
            i.resolved_at = i.created_at + dt.timedelta(days=2)
            i.resolved_by = users["yamada"]
            i.resolution = "対応済み"
        i.save()
    # 既読：上長は5日より前の報告を読んだことにする
    for ap in ("yamada", "chief", "leader", "viewer"):
        u = users[ap]
        for r in services.visible_reports(u, m.Report.select()).where(
                m.Report.status != "draft", m.Report.report_date < today - dt.timedelta(days=4), m.Report.author != u):
            m.ReadMark.get_or_create(report=r, user=u)
    m.Notification.delete().execute()
    for u in users.values():
        if u.role == "reporter":
            m.Notification.create(user=u, message="デモ環境へようこそ。ホームの「今日の提出」から報告を書いてみてください。", link="/")
    return {"users": len(users), "reports": m.Report.select().count(), "password": DEMO_PASSWORD}


def _value(f, masters_by_type, rnd):
    from .packs import fake_value
    k = f["key"]
    if f["type"] == "number" and k in RANGES:
        lo, hi = RANGES[k]
        return rnd.randint(lo, hi) if hi < 1000 else rnd.randrange(lo, hi, 10000)
    if f["type"] in ("textarea", "text") and k in TEXTS:
        return rnd.choice(TEXTS[k])
    if f.get("issue"):
        return rnd.choice(ISSUE_TEXTS[_KIND[0]])
    if k == "condition":
        return rnd.choice(["良好", "良好", "普通", "普通", "少し不調"])
    if k == "infection":
        return rnd.choice(["なし"] * 9 + ["あり"])
    if k == "infection_detail":
        return "インフルエンザ陽性1名。個室隔離、接触者を確認中。"
    if k == "tasks" and f["type"] == "table":
        opts = [("9:00-10:00", "メール・電話対応", "完了"), ("10:00-12:00", "提案資料の作成", "8割"),
                ("13:00-15:00", "顧客訪問", "完了"), ("15:00-17:00", "見積作成・社内調整", "完了"),
                ("9:00-12:00", "請求書の発行", "完了"), ("13:00-17:00", "備品発注・来客対応", "完了")]
        rows = rnd.sample(opts, 3)
        cols = [c["key"] for c in f["columns"]]
        out = []
        for a, b, c in rows:
            row = dict(zip(cols, [a, b, c]))
            if "category" in cols:
                row = {"category": rnd.choice(["定型業務", "窓口・対応", "会議・委員会"]), "content": b, "minutes": "60"}
            out.append(row)
        return out
    if k == "staffing":
        return [{"shift": "日勤", "nurses": "8", "aides": "2"}, {"shift": "夜勤", "nurses": "3", "aides": "1"}]
    return fake_value(f, masters_by_type, rnd)


_KIND = ["office"]


def _make(u, tpl, day, rnd, masters_by_type, action="submit", extra=None):
    dname = u.department.name if u.department else ""
    _KIND[0] = "ward" if ("病棟" in dname or "リハ" in dname) else ("field" if "サービス" in dname else "office")
    tv = tpl.latest()
    raw = {}
    for f in forms.fields(tv.schema):
        if f["type"] in ("file", "signature", "heading", "photo"):
            continue
        if f.get("carry_from"):
            continue
        v = _value(f, masters_by_type, rnd)
        if v is not None:
            raw[f["key"]] = v
    raw["work_date"] = day.isoformat()
    raw.update(extra or {})
    try:
        r = services.save_report(u, tpl, raw, action=action, report_date=day)
    except Exception:
        return None
    stamp = dt.datetime.combine(day, dt.time(17, rnd.randint(0, 59)))
    m.Report.update(created_at=stamp, updated_at=stamp, submitted_at=stamp if action == "submit" else None) \
        .where(m.Report.id == r.id).execute()
    return m.Report.get_by_id(r.id)


def _approve(r, ap, rnd, back):
    if not r or r.status != "submitted" or back <= 1:
        return
    try:
        if rnd.random() < 0.06:
            services.reject(ap, r, "数値の記入漏れがないか確認してください。")
        elif rnd.random() < 0.97:
            while r.status == "submitted":
                services.approve(ap, r, rnd.choice(["", "", "お疲れさまでした。", "確認しました。"]))
            if rnd.random() < 0.35:
                m.Comment.create(report=r, user=ap, body="", reaction=rnd.choice(["👍", "👍", "🙏"]))
    except services.Forbidden:
        pass


def _generate(rnd, days, users, depts, tmap):
    masters_by_type = {}
    for it in m.MasterItem.select().join(m.MasterType):
        masters_by_type.setdefault(it.type.key, []).append(it)
    today = dt.date.today()
    colors = [(150, 130, 110), (190, 175, 150)]
    for back in range(days, -1, -1):
        day = today - dt.timedelta(days=back)
        wd = day.weekday() < 5
        # 病棟日報（毎日・部署で1件。看護師2名が交代で書く）
        if back > 0 or rnd.random() < 0.5:
            writer = users["nurse"] if day.toordinal() % 2 else users["nurse2"]
            r = _make(writer, tmap["病棟日報"], day, rnd, masters_by_type, "submit" if back > 0 else "draft")
            _approve(r, users["chief"], rnd, back)
        if not wd:
            continue
        # オフィス
        for un in ("tanaka", "ito", "sato"):
            if back == 0 and un == "tanaka":
                continue   # 今日の分はデモで書いてもらう
            if back > 0 and rnd.random() < 0.07:
                continue
            r = _make(users[un], tmap["日報"], day, rnd, masters_by_type)
            _approve(r, users["yamada"], rnd, back)
            if un in ("tanaka", "ito") and back > 0 and rnd.random() < 0.7:
                r2 = _make(users[un], tmap["営業日報"], day, rnd, masters_by_type)
                _approve(r2, users["yamada"], rnd, back)
        # リハビリ
        if back > 0 and rnd.random() > 0.05:
            r = _make(users["pt"], tmap["リハビリ部門日報"], day, rnd, masters_by_type)
            _approve(r, users["chief"], rnd, back)
        # 当直日誌（ときどき）
        if back > 0 and rnd.random() < 0.3:
            _make(users["nurse2"], tmap["当直日誌"], day, rnd, masters_by_type, extra={"duty": "看護管理当直"})
        # 現場（清掃・点検。写真つき）
        if back > 0 and rnd.random() > 0.1:
            tpl = tmap["清掃作業報告書"] if rnd.random() < 0.6 else tmap["点検・修理報告書"]
            extra = {}
            for f in forms.fields(tpl.latest().schema):
                if f["type"] == "photo" and rnd.random() < 0.6:
                    ids = []
                    for k in range(rnd.randint(1, 2)):
                        a = storage.save_bytes(_photo(f"PHOTO {day:%Y-%m-%d} No.{k + 1}", colors[0 if 'before' in f['key'] else 1]),
                                               f"photo{k}.jpg", "image/jpeg", users["kato"], kind="photo",
                                               field_key=f["key"], caption=rnd.choice(["エントランス", "トイレ", "機械室"]))
                        ids.append(a.uuid)
                    extra[f["key"]] = ids
            r = _make(users["kato"], tpl, day, rnd, masters_by_type, extra=extra)
            _approve(r, users["leader"], rnd, back)
    # 週報（先週）・月報（先月）・部署月報（先月）
    last_week = today - dt.timedelta(days=7)
    ws, we = services.period_of("weekly", last_week)
    d = services.compose_period_draft(users["tanaka"], ws, we)
    r = _make(users["tanaka"], tmap["週報"], ws, rnd, masters_by_type,
              extra={"summary": d["summary"], "breakdown": d["breakdown"], "numbers": d["numbers"],
                     "next_week": "B社への提案と、展示会の準備。"})
    if r:
        r.period_end = we
        r.save()
        _approve(r, users["yamada"], rnd, 5)
    pm_end = today.replace(day=1) - dt.timedelta(days=1)
    pm_start = pm_end.replace(day=1)
    dd = services.compose_period_draft(users["nurse"], pm_start, pm_end, department=depts["3階東病棟"].id)
    r = _make(users["chief"], tmap["部署月報"], pm_start, rnd, masters_by_type,
              extra={"summary": "病床稼働率は前月並み。転倒転落防止の取り組みを継続。", "numbers": dd["numbers"],
                     "next_month": "感染対策（手指衛生）の遵守率向上。"})
    if r:
        r.period_end = pm_end
        r.save()
    # 1on1（閲覧制限の見本）
    _make(users["yamada"], tmap["1on1面談記録"], today - dt.timedelta(days=3), rnd, masters_by_type, "submit",
          extra={"member": "田中 由紀", "topics": ["業務の進め方", "キャリア"],
                 "notes": "提案活動は順調。資料作成の時間が長いことが悩み。",
                 "agreements": "提案書のテンプレートを一緒に作る。", "support": "来月の研修参加を検討。"})


def _targets(tmap, users, depts):
    ym = dt.date.today().strftime("%Y-%m")
    t = tmap.get("営業日報")
    if t:
        for un, visits, amount in (("tanaka", 40, 3000000), ("ito", 35, 2500000)):
            m.Target.create(template=t, field_key="visits", user=users[un], period=ym, value=visits)
            m.Target.create(template=t, field_key="amount", user=users[un], period=ym, value=amount)
    t = tmap.get("リハビリ部門日報")
    if t:
        m.Target.create(template=t, field_key="units", user=users["pt"], period=ym, value=380)
