# カスタマイズガイド

WorkNote は「設定で直せるところは設定で、それでも足りないところは本体を書き換えずに拡張」できるように作っています。

## 1. コード改修なしで変えられるもの

- **帳票**：項目・種類・必須・検証（最小/最大/正規表現）・表示条件・初期値・前回値引き継ぎ・定型文・公開範囲（社内/顧客）・申し送り連動・PDFレイアウト
- **集計軸（マスタ）**：種類（現場・製品・工程・施設・顧客…）も中身も自由。顧客扱い・予定工数の有無も設定
- **承認フロー**：全体・帳票ごとに段階数と名前、承認なし
- **報告の単位**：個人ごと／部署で1件（病棟日報など）
- **提出ルール**：毎日（曜日）・毎週・毎月、期限（期間終了から何日後）、対象の権限
- **数値目標**：帳票の数値項目ごとに、月・人／部署単位で目標値
- **権限の範囲**：承認者・閲覧者を部署・現場単位で制限
- **業種パック**：JSONで書き出し・読み込み（`packs/*.json` に置くと「同梱パック」として一覧に出ます）

### 帳票JSONの項目定義

帳票の編集画面の「JSONで編集」で直接書けます。主なキー：

```json
{"key": "symptom", "label": "故障内容", "type": "textarea", "required": true,
 "audience": "both|internal|customer",
 "show_if": {"field": "work_type", "op": "in", "value": ["修理", "緊急対応"]},
 "phrases": ["異音あり", "動作不良"], "carry": true, "issue": true,
 "help": "入力欄の下に出る説明", "width": "half"}
```

| オプション | 意味 |
|---|---|
| `restricted` | 閲覧制限（本人・承認者・管理者のみ） |
| `carry` / `carry_from` | 前回の同じ項目／別の項目の値を初期値に（例：`"carry_from": "tomorrow"`） |
| `agg` | 数値の集計方法 `sum`（既定）/ `avg` / `max` / `last` |
| `show_if.op` | `eq` / `ne` / `in` / `filled` / `empty` / `gt` / `lt` |
| `issue` | 記入があれば申し送りに自動登録 |
| `title` | 件名に含める |

業種パックの帳票には `scope`（`personal` / `department`）、`submit_rule`（`{"freq": "daily", "weekdays": [0,1,2,3,4], "due_days": 0}`）、`icon` も書けます。

種類（type）：`heading text textarea number date time duration select multiselect checklist photo file signature table master location`
詳細は `worknote/forms.py` 冒頭のコメントを参照。

## 2. 画面の差し替え

`custom_templates/` に `worknote/templates/` と同じ名前のファイルを置くと優先されます。
例：ログイン画面に社名ロゴを入れる、ダッシュボードの並びを変える。

## 3. プラグイン（フック・独自画面）

`plugins/` に `register(app, hooks)` を持つ `.py` ファイルを置くと起動時に読み込まれます。見本：`plugins/example_slack_notify.py.sample`

| イベント | 引数 | 用途例 |
|---|---|---|
| `report_saved` | report, user, created | 外部システムへの連携 |
| `report_submitted` | report, user | チャット通知、販売管理への実績連携 |
| `report_approved` | report, user | 会計への原価連携、請求データ作成 |
| `report_rejected` | report, user, comment | 通知 |
| `issue_created` | issue | 至急案件の電話・SMS通知 |
| `notification` | user, message, link | 通知の外部配信（メール・チャット） |
| `pdf_extra` | report, audience, story | PDF末尾に社印・独自欄を追加（ReportLab Flowable のリストを返す） |
| `csv_export_row` | report, row | CSV出力の列を加工（新しい row を返す） |
| `dashboard_cards` | user | ホームにカードを追加（`{"title", "html"}` を返す） |

`app.route()` で独自の画面・APIも追加できます（例：勤怠システムからの打刻取込API、基幹システム向けエクスポート）。

## 4. よくあるカスタマイズ案件の例

- 紙・Excel の帳票レイアウトをそのまま PDF に再現（`pdf_extra` フック／PDFレンダラの差し替え）
- 勤怠システムとの打刻連携（CSV取込の自動化・API連携）
- 会計・販売管理への作業実績・原価の連携
- 顧客向け報告書の自社デザイン化、ロゴ・社印
- 業種パック（様式一式）の作成代行（病棟・部署ごとの様式、施設基準の記録様式など）
- 院内の他システム（勤怠・給与・人事・グループウェア）との職員データ連携
- 承認ルートの高度化（金額・区分による分岐）
- シングルサインオン（社内の認証基盤との連携）

導入・カスタマイズのご相談：**門王** https://monou.jp/contact
