"""同梱業種パック（packs/*.json）の生成スクリプト。
パックはJSONなので、管理画面からの書き出し・読み込みや手編集でも作れます。
このスクリプトは同梱パックの元データです。編集したら `python tools/build_packs.py` で再生成。
"""
import json
import os

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "packs")


def F(key, label, type="text", **kw):
    d = {"key": key, "label": label, "type": type}
    d.update(kw)
    return d


def H(key, label):
    return F(key, label, "heading")


DATE = F("work_date", "作業日", "date", required=True, default="today", width="half")
WORKTIME = F("worktime", "作業時間", "duration", required=True, count_work=True,
             help="開始・終了ボタンでも記録できます")
INTERNAL_MEMO = F("internal_memo", "社内メモ", "textarea", audience="internal",
                  help="顧客向け報告書には出ません")
PHOTOS = F("photos", "写真", "photo")


def issue_field(label="問題点・申し送り"):
    return F("issues", label, "textarea", issue=True, audience="internal",
             help="社内向け。記入すると申し送りとして登録され、解決まで追跡されます",
             phrases=["特になし"])


def pack(id, name, desc, master_types, templates, sample_masters, phrases=None):
    return {
        "format": "worknote-pack/1",
        "pack": {"id": id, "name": name, "version": "1.0", "description": desc,
                 "author": "門王 (monou.jp)", "license": "MIT"},
        "master_types": master_types,
        "templates": templates,
        "phrases": phrases or [],
        "sample": {"masters": sample_masters},
    }


CUSTOMER = {"key": "customer", "name": "顧客", "is_customer": True}

packs = []

# ------------------------------------------------------------------ 建設
packs.append(pack(
    "construction", "建設業パック",
    "現場別日報・工事写真台帳・KY活動記録。集計軸は「現場」（予定工数つき）。",
    [{"key": "site", "name": "現場", "has_plan": True}, CUSTOMER],
    [
        {"name": "現場日報", "kind": "daily", "primary_master": "site", "icon": "hardhat",
         "submit_rule": {"freq": "daily", "weekdays": [0, 1, 2, 3, 4, 5]},
         "schema": {"fields": [
             DATE,
             F("site", "現場", "master", master="site", required=True, primary=True, carry=True),
             F("weather", "天候", "select", options=["晴", "曇", "雨", "雪"], width="half"),
             WORKTIME,
             F("workers", "作業員", "table", columns=[
                 {"key": "company", "label": "会社", "type": "text"},
                 {"key": "trade", "label": "職種", "type": "text"},
                 {"key": "count", "label": "人数", "type": "number"}], carry=True),
             F("work_content", "作業内容", "textarea", required=True,
               phrases=["基礎配筋", "型枠組立", "コンクリート打設", "内装下地", "外構工事", "片付け・清掃"]),
             F("progress", "進捗", "number", unit="%", min=0, max=100, width="half", carry=True),
             F("materials", "搬入資材", "table", columns=[
                 {"key": "name", "label": "資材", "type": "text"},
                 {"key": "qty", "label": "数量", "type": "text"}]),
             PHOTOS,
             H("h_safety", "安全"),
             F("ky_done", "KY活動", "select", options=["実施", "未実施"], default="実施", width="half"),
             F("near_miss", "ヒヤリハット", "textarea",
               phrases=["なし"]),
             issue_field(),
             F("next_plan", "明日の予定", "textarea"),
             INTERNAL_MEMO,
         ]},
         "pdf_layout": {"internal": {"title": "工事日報"}}},
        {"name": "工事写真台帳", "kind": "work", "primary_master": "site", "customer_report": True,
         "schema": {"fields": [
             DATE,
             F("site", "現場", "master", master="site", required=True, primary=True, carry=True),
             F("koushu", "工種", "text", carry=True, phrases=["基礎工", "躯体工", "仕上工", "設備工"]),
             F("photos", "工事写真", "photo", required=True,
               help="写真ごとに説明（撮影箇所・内容）を入力できます"),
             F("note", "備考", "textarea"),
         ]},
         "pdf_layout": {"internal": {"title": "工事写真台帳", "style": "photo_ledger"},
                        "customer": {"title": "工事写真台帳", "style": "photo_ledger", "greeting": ""}}},
        {"name": "KY活動記録", "kind": "work", "primary_master": "site", "approval_steps": [],
         "schema": {"fields": [
             DATE,
             F("site", "現場", "master", master="site", required=True, primary=True, carry=True),
             F("leader", "リーダー", "text", default="me", width="half"),
             F("work_today", "本日の作業", "textarea", required=True),
             F("hazards", "危険のポイントと対策", "table", required=True, columns=[
                 {"key": "danger", "label": "危険のポイント", "type": "text"},
                 {"key": "measure", "label": "対策", "type": "text"}]),
             F("one_point", "ワンポイント（指差し呼称）", "text", required=True),
             F("check", "確認事項", "checklist",
               items=["保護具の着用", "作業員の体調確認", "作業手順の確認", "立入禁止措置", "重機・工具の点検"]),
             F("participants", "参加者", "textarea", carry=True),
             F("leader_sign", "リーダー署名", "signature"),
         ]}},
    ],
    [{"type": "site", "code": "S-001", "name": "篠山町 A邸 新築工事", "planned_hours": 1200, "budget": 4800000},
     {"type": "site", "code": "S-002", "name": "市立公民館 改修工事", "planned_hours": 600, "budget": 2400000},
     {"type": "site", "code": "S-003", "name": "工場倉庫 外構工事", "planned_hours": 300, "budget": 1200000},
     {"type": "customer", "code": "C-001", "name": "株式会社サンプル建設"}],
))

# ------------------------------------------------------------------ 製造
packs.append(pack(
    "manufacturing", "製造業パック",
    "工程別の作業実績日報、不良・設備トラブル報告。集計軸は「工程」「製品」。",
    [{"key": "process", "name": "工程"}, {"key": "product", "name": "製品"}],
    [
        {"name": "作業実績日報", "kind": "daily", "primary_master": "process", "icon": "factory",
         "submit_rule": {"freq": "daily", "weekdays": [0, 1, 2, 3, 4]},
         "schema": {"fields": [
             DATE,
             F("process", "工程・ライン", "master", master="process", required=True, primary=True, carry=True),
             F("shift", "勤務帯", "select", options=["日勤", "夜勤", "早番", "遅番"], carry=True, width="half"),
             WORKTIME,
             F("results", "生産実績", "table", required=True, carry=True, columns=[
                 {"key": "product", "label": "製品", "type": "text"},
                 {"key": "lot", "label": "ロット", "type": "text"},
                 {"key": "plan", "label": "計画数", "type": "number"},
                 {"key": "done", "label": "実績数", "type": "number"},
                 {"key": "ng", "label": "不良数", "type": "number"}]),
             F("downtime", "停止時間", "number", unit="分", min=0, width="half"),
             F("downtime_reason", "停止理由", "select",
               options=["段取替え", "設備故障", "材料待ち", "品質確認", "その他"],
               show_if={"field": "downtime", "op": "filled"}),
             F("notes", "作業メモ", "textarea"),
             issue_field("問題点・引継ぎ"),
         ]}},
        {"name": "不良・設備トラブル報告", "kind": "work", "primary_master": "process",
         "approval_steps": ["係長確認", "品質保証"],
         "schema": {"fields": [
             DATE,
             F("occurred_at", "発生時刻", "time", default="now", width="half"),
             F("trouble_type", "区分", "select", required=True,
               options=["品質不良", "設備故障", "チョコ停", "安全", "その他"]),
             F("process", "工程・ライン", "master", master="process", required=True, primary=True),
             F("product", "製品", "master", master="product"),
             F("equipment", "設備名", "text", show_if={"field": "trouble_type", "op": "in",
                                                        "value": ["設備故障", "チョコ停"]}),
             F("ng_qty", "不良数", "number", unit="個", show_if={"field": "trouble_type", "op": "eq",
                                                               "value": "品質不良"}),
             F("description", "現象", "textarea", required=True),
             F("cause", "推定原因", "textarea"),
             F("countermeasure", "処置・対策", "textarea"),
             F("status", "対策状況", "select", options=["暫定対策済", "恒久対策待ち", "完了"], default="暫定対策済"),
             F("downtime", "停止時間", "number", unit="分", min=0),
             PHOTOS,
             issue_field("未解決事項"),
         ]}},
    ],
    [{"type": "process", "code": "L1", "name": "第1ライン（プレス）"},
     {"type": "process", "code": "L2", "name": "第2ライン（溶接）"},
     {"type": "process", "code": "L3", "name": "検査・梱包"},
     {"type": "product", "code": "P-100", "name": "ブラケットA"},
     {"type": "product", "code": "P-200", "name": "フレームB"}],
))

# ------------------------------------------------------------------ 清掃
CLEAN_ITEMS = ["エントランス床清掃", "トイレ清掃・消耗品補充", "ゴミ回収・分別", "窓ガラス清掃",
               "給湯室清掃", "階段・廊下清掃", "共用部ドアノブ消毒"]
packs.append(pack(
    "cleaning", "清掃業パック",
    "施設別の作業チェックリストと、顧客向け清掃作業報告書（前後写真・確認サイン）。集計軸は「施設」。",
    [{"key": "facility", "name": "施設", "is_customer": True, "has_plan": True}],
    [
        {"name": "清掃作業報告書", "kind": "work", "primary_master": "facility", "customer_report": True,
         "schema": {"fields": [
             DATE,
             F("facility", "施設", "master", master="facility", required=True, primary=True, carry=True),
             WORKTIME,
             F("staff_count", "作業人数", "number", unit="名", audience="internal", width="half", carry=True),
             F("checks", "作業内容", "checklist", items=CLEAN_ITEMS, required=True, carry=True),
             F("before_photos", "作業前写真", "photo"),
             F("after_photos", "作業後写真", "photo"),
             F("to_customer", "お客様へのご連絡", "textarea", audience="customer",
               phrases=["本日の作業は予定どおり完了いたしました。",
                        "トイレの水漏れが見られましたので、ご確認をお願いいたします。",
                        "消耗品の在庫が少なくなっております。"]),
             F("consumables", "使用資材", "table", audience="internal", columns=[
                 {"key": "name", "label": "資材", "type": "text"},
                 {"key": "qty", "label": "数量", "type": "text"}]),
             issue_field(),
             INTERNAL_MEMO,
             F("customer_sign", "ご担当者様確認サイン", "signature", audience="both"),
         ]},
         "pdf_layout": {"internal": {"title": "清掃作業報告（社内控）"},
                        "customer": {"title": "清掃作業報告書",
                                     "greeting": "いつもお世話になっております。本日の清掃作業を下記のとおり完了いたしました。"}}},
        {"name": "施設別チェックリスト", "kind": "daily", "primary_master": "facility", "approval_steps": [],
         "schema": {"fields": [
             DATE,
             F("facility", "施設", "master", master="facility", required=True, primary=True, carry=True),
             WORKTIME,
             F("checks", "チェック", "checklist", items=CLEAN_ITEMS, required=True),
             PHOTOS,
             issue_field(),
         ]}},
    ],
    [{"type": "facility", "code": "F-01", "name": "篠山駅前ビル", "planned_hours": 160,
      "email": "facility@example.jp"},
     {"type": "facility", "code": "F-02", "name": "丹波メディカルクリニック", "planned_hours": 80},
     {"type": "facility", "code": "F-03", "name": "城下町商店会館", "planned_hours": 40}],
))

# ------------------------------------------------------------------ 設備保守
packs.append(pack(
    "maintenance", "設備保守パック",
    "点検・修理報告書（顧客向け報告書と社内控えを1回の入力で出し分け）。集計軸は「顧客」。",
    [CUSTOMER, {"key": "contract", "name": "保守契約", "has_plan": True}],
    [
        {"name": "点検・修理報告書", "kind": "work", "primary_master": "customer", "customer_report": True,
         "schema": {"fields": [
             DATE,
             F("customer", "顧客", "master", master="customer", required=True, primary=True),
             F("contract", "保守契約", "master", master="contract"),
             F("work_type", "作業区分", "select", required=True,
               options=["定期点検", "修理", "緊急対応", "部品交換", "設置・更新"]),
             F("equipment", "機器名・型式", "text", required=True, carry=True),
             F("serial", "製造番号", "text", width="half"),
             WORKTIME,
             F("travel", "移動時間", "duration", audience="internal", count_work=True),
             F("checks", "点検項目", "checklist",
               items=["外観・異音・異臭", "動作確認", "安全装置", "清掃・注油", "消耗品の状態"],
               show_if={"field": "work_type", "op": "in", "value": ["定期点検", "設置・更新"]}),
             F("measurements", "測定値", "table", columns=[
                 {"key": "item", "label": "測定項目", "type": "text"},
                 {"key": "value", "label": "測定値", "type": "text"},
                 {"key": "std", "label": "基準", "type": "text"},
                 {"key": "judge", "label": "判定", "type": "select", "options": ["良", "否"]}]),
             F("symptom", "故障内容", "textarea",
               show_if={"field": "work_type", "op": "in", "value": ["修理", "緊急対応"]}),
             F("action", "実施内容", "textarea", required=True),
             F("parts", "交換部品", "table", columns=[
                 {"key": "name", "label": "部品名", "type": "text"},
                 {"key": "qty", "label": "数量", "type": "number"}]),
             F("parts_cost", "部品原価", "number", unit="円", audience="internal"),
             F("result", "結果", "select", required=True, options=["正常", "要経過観察", "要修理・要更新"]),
             F("recommendation", "ご提案・注意事項", "textarea", audience="customer",
               show_if={"field": "result", "op": "ne", "value": "正常"}),
             F("before_photos", "作業前写真", "photo"),
             F("after_photos", "作業後写真", "photo"),
             issue_field("社内申し送り"),
             INTERNAL_MEMO,
             F("customer_sign", "お客様確認サイン", "signature"),
         ]},
         "pdf_layout": {"internal": {"title": "点検・修理報告（社内控）"},
                        "customer": {"title": "点検・修理報告書"}}},
    ],
    [{"type": "customer", "code": "C-101", "name": "丹波篠山温泉ホテル", "email": "info@example.jp"},
     {"type": "customer", "code": "C-102", "name": "株式会社ささやま食品"},
     {"type": "contract", "code": "K-2026-01", "name": "空調保守（年4回）", "planned_hours": 32}],
))

# ------------------------------------------------------------------ 訪問サービス
packs.append(pack(
    "visit", "訪問サービスパック",
    "訪問記録（移動時間・滞在時間を分けて記録）。集計軸は「訪問先」。",
    [{"key": "client", "name": "訪問先", "is_customer": True}],
    [
        {"name": "訪問記録", "kind": "work", "primary_master": "client", "customer_report": True,
         "schema": {"fields": [
             DATE,
             F("client", "訪問先", "master", master="client", required=True, primary=True),
             F("travel", "移動時間", "duration", audience="internal", count_work=True),
             F("travel_km", "移動距離", "number", unit="km", audience="internal", width="half"),
             F("stay", "滞在時間", "duration", required=True, count_work=True),
             F("services", "実施内容", "multiselect", required=True,
               options=["定期訪問", "点検", "相談対応", "配送・設置", "説明・研修", "その他"]),
             F("content", "訪問内容", "textarea", required=True),
             F("location", "訪問場所（位置情報）", "location", audience="internal"),
             F("next_visit", "次回訪問予定", "date", width="half"),
             issue_field(),
             INTERNAL_MEMO,
             F("client_sign", "確認サイン", "signature"),
         ]},
         "pdf_layout": {"customer": {"title": "訪問報告書",
                                     "greeting": "本日はありがとうございました。訪問内容を下記のとおりご報告いたします。"}}},
    ],
    [{"type": "client", "code": "V-01", "name": "篠山 太郎 様"},
     {"type": "client", "code": "V-02", "name": "有限会社 黒豆本舗"},
     {"type": "client", "code": "V-03", "name": "西紀 地区センター"}],
))

# ------------------------------------------------------------------ オフィス・組織（一般）
TODAY_PLAN = F("today_plan", "今日の予定", "textarea", carry_from="tomorrow",
               help="前日の「明日の予定」が自動で入ります")
CONDITION = F("condition", "コンディション", "select", options=["良好", "普通", "少し不調", "不調"],
              restricted=True, width="half",
              help="本人と上長だけが見られます。困りごとの早期発見に使います")
packs.append(pack(
    "general", "オフィス・組織パック",
    "企業・団体・事務部門向けの日報・週報・月報・テレワーク日報・出張報告・1on1記録・営業日報。どの組織でも最初に使えます。",
    [{"key": "project", "name": "案件・業務", "has_plan": True}, CUSTOMER],
    [
        {"name": "日報", "kind": "daily", "primary_master": "project", "icon": "note",
         "submit_rule": {"freq": "daily", "weekdays": [0, 1, 2, 3, 4]},
         "schema": {"fields": [
             DATE,
             WORKTIME,
             TODAY_PLAN,
             F("project", "主な案件・業務", "master", master="project", primary=True),
             F("tasks", "業務内容", "table", required=True, columns=[
                 {"key": "time", "label": "時間帯", "type": "text"},
                 {"key": "content", "label": "内容", "type": "text"},
                 {"key": "result", "label": "結果", "type": "text"}]),
             F("achievement", "成果・進捗", "textarea"),
             issue_field("課題・相談"),
             F("tomorrow", "明日の予定", "textarea"),
             F("feeling", "所感・気づき", "textarea"),
             CONDITION,
         ]}},
        {"name": "テレワーク日報", "kind": "daily", "icon": "home",
         "schema": {"fields": [
             DATE,
             F("worktime", "始業・終業", "duration", required=True, count_work=True,
               help="中抜けは休憩欄に分で入力"),
             F("place", "勤務場所", "select", options=["自宅", "サテライトオフィス", "その他"], width="half"),
             TODAY_PLAN,
             F("tasks", "実施した業務", "table", required=True, columns=[
                 {"key": "time", "label": "時間帯", "type": "text"},
                 {"key": "content", "label": "内容", "type": "text"},
                 {"key": "result", "label": "結果", "type": "text"}]),
             issue_field("連絡・相談事項"),
             F("tomorrow", "明日の予定", "textarea"),
             CONDITION,
         ]}},
        {"name": "週報", "kind": "weekly", "icon": "calendar",
         "submit_rule": {"freq": "weekly", "due_days": 1},
         "schema": {"fields": [
             F("summary", "今週の実施内容", "textarea", required=True,
               help="「日報から下書き」で期間内の日報を自動集約できます"),
             F("breakdown", "案件別の作業時間", "textarea"),
             F("numbers", "数値の実績", "textarea"),
             F("issues", "課題・申し送り", "textarea"),
             F("next_week", "来週の予定", "textarea"),
             F("comment", "所感", "textarea"),
         ]}},
        {"name": "月報", "kind": "monthly", "icon": "calendar",
         "submit_rule": {"freq": "monthly", "due_days": 5},
         "schema": {"fields": [
             F("summary", "今月の主な実績", "textarea", required=True),
             F("kpi", "目標と実績", "textarea", help="数値目標を設定していると自動で入ります"),
             F("breakdown", "案件別の作業時間", "textarea"),
             H("h_review", "振り返り（KPT）"),
             F("keep", "Keep（続けること）", "textarea"),
             F("problem", "Problem（課題）", "textarea"),
             F("try", "Try（次に試すこと）", "textarea"),
             F("issues", "課題・申し送り", "textarea"),
             F("next_month", "来月の目標", "textarea", required=True),
         ]}},
        {"name": "出張・外出報告", "kind": "work", "primary_master": "customer", "icon": "plane",
         "schema": {"fields": [
             DATE,
             F("destination", "行き先", "text", required=True, title=True),
             F("customer", "訪問先（顧客）", "master", master="customer", primary=True),
             F("purpose", "目的", "select", options=["商談", "打合せ", "研修・セミナー", "視察", "その他"], required=True),
             F("worktime", "日程・時間", "duration", count_work=True),
             F("attendees", "面談者・同行者", "text"),
             F("content", "内容", "textarea", required=True),
             F("result", "成果", "textarea"),
             F("expense", "経費（概算）", "number", unit="円", audience="internal", width="half"),
             F("next_action", "次のアクション", "textarea"),
             F("files", "資料", "file"),
         ]}},
        {"name": "1on1面談記録", "kind": "other", "icon": "users", "approval_steps": [],
         "schema": {"fields": [
             DATE,
             F("member", "面談相手", "text", required=True, title=True),
             F("topics", "話したテーマ", "multiselect",
               options=["業務の進め方", "目標・評価", "キャリア", "人間関係", "健康・働き方", "その他"]),
             F("notes", "話した内容", "textarea", required=True, restricted=True),
             F("agreements", "合意したこと・次のアクション", "textarea"),
             F("support", "上長のフォロー事項", "textarea", restricted=True),
             F("next_date", "次回予定", "date", width="half"),
         ]}},
        {"name": "営業日報", "kind": "daily", "primary_master": "customer", "icon": "briefcase",
         "schema": {"fields": [
             DATE,
             WORKTIME,
             F("customer", "訪問・商談先", "master", master="customer", primary=True),
             F("visit_type", "種別", "select", options=["新規訪問", "既存訪問", "電話・Web商談", "見積提出", "クロージング"]),
             F("visits", "訪問件数", "number", unit="件", min=0, width="half"),
             F("purpose", "目的", "text"),
             F("result", "結果・先方の反応", "textarea", required=True),
             F("probability", "確度", "select", options=["A（高）", "B（中）", "C（低）"], width="half"),
             F("amount", "見込金額", "number", unit="円", width="half"),
             F("next_action", "次回アクション", "text"),
             F("next_date", "次回予定日", "date", width="half"),
             issue_field("課題・相談"),
         ]}},
    ],
    [{"type": "project", "code": "PJ-01", "name": "ホームページ更新", "planned_hours": 40, "budget": 200000},
     {"type": "project", "code": "PJ-02", "name": "社内業務改善", "planned_hours": 80},
     {"type": "project", "code": "PJ-03", "name": "経理・総務", "planned_hours": 0},
     {"type": "customer", "code": "C-201", "name": "株式会社丹波物産"},
     {"type": "customer", "code": "C-202", "name": "篠山観光協会"}],
))

# ------------------------------------------------------------------ 医療機関
NO_PHI = "患者氏名・ID・生年月日など個人を特定できる情報は書かないでください"
packs.append(pack(
    "medical", "医療機関パック",
    "病院・クリニック向け。病棟日報（部署で1件）・当直日誌・部門業務日報・リハビリ日報・部署月報・会議/委員会報告。患者の個人情報を書かない様式です。",
    [{"key": "meeting", "name": "会議・委員会"}],
    [
        {"name": "病棟日報", "kind": "daily", "scope": "department", "icon": "bed",
         "submit_rule": {"freq": "daily", "weekdays": [0, 1, 2, 3, 4, 5, 6]}, "approval_steps": ["看護師長確認"],
         "description": "病棟で1日1件。部署の誰でも書き継げます。",
         "schema": {"fields": [
             F("work_date", "日付", "date", required=True, default="today", width="half"),
             F("leader", "記入責任者", "text", default="me", width="half"),
             H("h_census", "患者数"),
             F("inpatients", "在院患者数", "number", unit="名", min=0, required=True, width="half"),
             F("admissions", "新入院", "number", unit="名", min=0, width="half"),
             F("discharges", "退院", "number", unit="名", min=0, width="half"),
             F("transfers", "転入・転出", "number", unit="名", min=0, width="half"),
             F("severe", "重症者数", "number", unit="名", min=0, width="half"),
             F("surgeries", "手術件数", "number", unit="件", min=0, width="half"),
             H("h_staff", "勤務体制"),
             F("staffing", "勤務人数", "table", columns=[
                 {"key": "shift", "label": "勤務帯", "type": "select", "options": ["日勤", "準夜", "深夜", "夜勤"]},
                 {"key": "nurses", "label": "看護師", "type": "number"},
                 {"key": "aides", "label": "看護補助者", "type": "number"}]),
             H("h_safety", "安全・感染"),
             F("incidents", "インシデント・ヒヤリハット報告件数", "number", unit="件", min=0, width="half",
               help="件数のみ。詳細はインシデント報告システムへ"),
             F("falls", "転倒・転落", "number", unit="件", min=0, width="half"),
             F("infection", "感染症の発生", "select", options=["なし", "あり"], default="なし", width="half"),
             F("infection_detail", "感染症の状況", "textarea", required=True,
               show_if={"field": "infection", "op": "eq", "value": "あり"}, help=NO_PHI),
             F("events", "主な出来事・特記事項", "textarea", help=NO_PHI),
             issue_field("申し送り・相談"),
         ]}},
        {"name": "当直日誌", "kind": "daily", "icon": "moon",
         "description": "医師当直・事務当直・看護管理当直の記録",
         "schema": {"fields": [
             F("work_date", "当直日", "date", required=True, default="today", width="half"),
             F("duty", "当直区分", "select", options=["医師当直", "看護管理当直", "事務当直"], required=True),
             F("worktime", "当直時間", "duration", count_work=True),
             H("h_count", "件数"),
             F("er_walkin", "救急外来（独歩）", "number", unit="件", min=0, width="half"),
             F("er_ambulance", "救急車受入", "number", unit="件", min=0, width="half"),
             F("er_refused", "受入不可", "number", unit="件", min=0, width="half"),
             F("admitted", "時間外入院", "number", unit="件", min=0, width="half"),
             F("calls", "電話対応", "number", unit="件", min=0, width="half"),
             F("log", "対応記録", "table", columns=[
                 {"key": "time", "label": "時刻", "type": "text"},
                 {"key": "kind", "label": "区分", "type": "select", "options": ["救急", "病棟", "電話", "設備", "警備", "その他"]},
                 {"key": "content", "label": "内容・対応", "type": "text"}], help=NO_PHI),
             F("refused_reason", "受入不可の理由", "textarea", show_if={"field": "er_refused", "op": "gt", "value": 0}),
             F("facility", "設備・警備の異常", "select", options=["なし", "あり"], default="なし", width="half"),
             F("facility_detail", "設備・警備の内容", "textarea", show_if={"field": "facility", "op": "eq", "value": "あり"}),
             issue_field("翌日への申し送り"),
         ]}},
        {"name": "部門業務日報", "kind": "daily", "icon": "clipboard",
         "description": "医事・総務・薬剤・検査・放射線などの業務日報",
         "schema": {"fields": [
             DATE,
             WORKTIME,
             TODAY_PLAN,
             F("tasks", "業務内容", "table", required=True, columns=[
                 {"key": "category", "label": "区分", "type": "select", "options": ["定型業務", "窓口・対応", "会議・委員会", "教育・研修", "改善活動", "その他"]},
                 {"key": "content", "label": "内容", "type": "text"},
                 {"key": "minutes", "label": "時間(分)", "type": "number"}]),
             F("handled", "対応件数", "number", unit="件", min=0, width="half", help="窓口・問合せ・検査件数など部門の主な件数"),
             F("achievement", "成果・改善", "textarea"),
             issue_field("課題・相談"),
             F("tomorrow", "明日の予定", "textarea"),
             CONDITION,
         ]}},
        {"name": "リハビリ部門日報", "kind": "daily", "icon": "activity",
         "schema": {"fields": [
             DATE,
             WORKTIME,
             F("units", "実施単位数", "number", unit="単位", min=0, required=True, width="half"),
             F("patients", "担当患者数", "number", unit="名", min=0, width="half"),
             F("new_patients", "新規", "number", unit="名", min=0, width="half"),
             F("discharge_plans", "退院前訪問・指導", "number", unit="件", min=0, width="half"),
             F("conferences", "カンファレンス・会議", "multiselect",
               options=["病棟カンファ", "退院前カンファ", "リハ会議", "委員会", "なし"]),
             F("notes", "特記事項", "textarea", help=NO_PHI),
             issue_field("申し送り"),
             CONDITION,
         ]}},
        {"name": "部署月報", "kind": "monthly", "scope": "department", "icon": "chart",
         "submit_rule": {"freq": "monthly", "due_days": 7}, "approval_steps": ["部門長確認"],
         "description": "部署で月1件。日報の数値を自動で集計して下書きにできます。",
         "schema": {"fields": [
             F("summary", "今月の主な実績", "textarea", required=True),
             F("numbers", "数値の実績", "textarea", help="「日報から下書き」で日報の数値が集計されます"),
             F("kpi", "目標と実績", "textarea"),
             F("bed_rate", "病床稼働率", "number", unit="%", min=0, max=200, width="half"),
             F("los", "平均在院日数", "number", unit="日", min=0, width="half"),
             F("safety", "医療安全・感染対策の取り組み", "textarea"),
             F("improvement", "業務改善・委員会活動", "textarea"),
             F("issues", "課題と対策", "textarea"),
             F("next_month", "来月の目標", "textarea", required=True),
         ]}},
        {"name": "会議・委員会報告", "kind": "other", "primary_master": "meeting", "icon": "users",
         "approval_steps": [],
         "schema": {"fields": [
             F("work_date", "開催日", "date", required=True, default="today", width="half"),
             F("meeting", "会議・委員会", "master", master="meeting", required=True, primary=True),
             F("worktime", "時間", "duration", count_work=False),
             F("attendees", "出席者", "textarea"),
             F("agenda", "議題と内容", "table", columns=[
                 {"key": "topic", "label": "議題", "type": "text"},
                 {"key": "summary", "label": "内容", "type": "text"}]),
             F("decisions", "決定事項", "textarea", required=True),
             F("todo", "宿題事項（担当・期限）", "textarea", issue=True, audience="internal"),
             F("files", "資料", "file"),
             F("next_date", "次回開催", "date", width="half"),
         ]}},
    ],
    [{"type": "meeting", "code": "M-01", "name": "医療安全管理委員会"},
     {"type": "meeting", "code": "M-02", "name": "院内感染対策委員会"},
     {"type": "meeting", "code": "M-03", "name": "褥瘡対策委員会"},
     {"type": "meeting", "code": "M-04", "name": "運営会議"},
     {"type": "meeting", "code": "M-05", "name": "看護部会議"}],
))

if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for p in packs:
        path = os.path.join(OUT, p["pack"]["id"] + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
        print("wrote", path)
