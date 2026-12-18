# WorkNote

日報・週報・月報や現場の作業報告書をブラウザで作成し、提出、承認、集計まで行うセルフホスト型の業務報告システムです。開発・提供は [門王](https://monou.jp/) です。

- **報告者** は前回の報告や定型文を使って入力し、写真や署名を添付できます。部署で1件の報告を書き継ぐこともできます。
- **承認者** はチームの報告、未提出、申し送りを確認し、承認や差し戻し、作業時間や数値の集計ができます。
- **管理者** は帳票・部署・閲覧範囲・承認段階・2段階認証を設定できます。オフィス、医療、清掃、建設、製造、設備保守、訪問サービスの7パックを同梱しています。

## 自分のPCで試す

Git と Python 3.12〜3.14（推奨 3.14）を用意します。データベースは標準の SQLite を使います。Git を使わない場合は GitHub の Code → Download ZIP で展開したフォルダを開き、下の仮想環境作成から始めてください。

```sh
git clone https://github.com/monou-jp/WorkNote.git
cd WorkNote
```

**Windows（PowerShell）**

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py run
```

**macOS / Linux**

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python manage.py run
```

1. 同じPCで [http://127.0.0.1:8080/](http://127.0.0.1:8080/) を開きます。初回は事業所名、管理者ID・氏名・パスワードを入力します。パスワードは英字と数字を含む8文字以上で、IDを含めないでください。
2. 部署を1行入力します。職員は空欄でも進めます。「オフィス・組織パック」を選び、設定を完了します。
3. ホームで「日報」を選び、「成果・進捗」に例文を入れて「一時保存」します。「自分の報告」から開き直し、必須項目を埋めて提出できます。
4. 終了は端末で Ctrl+C、再起動は最後の起動コマンドです。入力したデータは `instance/` に残ります。

複数人のデータを使う場合は [分離されたデモ](docs/INSTALL.md#demo) を利用できます。**初期設定前のサーバやデモは外部に公開しないでください。**

## ドキュメント

| 目的 | ガイド |
|---|---|
| デモ、設置、設定、定期処理、復元、更新 | [導入と保守](docs/INSTALL.md) |
| 権限、帳票、日報、承認、顧客向けPDFの使い方 | [運用マニュアル](docs/MANUAL.md) |
| 業種パック、テンプレート、プラグイン | [カスタマイズ](docs/CUSTOMIZE.md) |
| 安全な運用と脆弱性の連絡 | [セキュリティ](SECURITY.md) |
| テスト、Issue、PR、貢献条件 | [貢献ガイド](CONTRIBUTING.md)・[CLA](CLA.md) |
| バージョンごとの変更 | [変更履歴](CHANGELOG.md) |

## ライセンス

Copyright © 2026 門王 (monou.jp) and WorkNote contributors

WorkNote 本体は **GNU Affero General Public License v3.0 or later**（SPDX: `AGPL-3.0-or-later`）で提供します。GNU AGPL 第3版または任意の後継版の条件で利用・改変・再配布できます。無保証です。[ライセンス全文](LICENSE) を確認してください。

AGPL でも商用利用が可能です。改変版をネットワーク経由で利用させる場合は、第13条に従い、利用者にその版に対応するソースを無償で取得する機会を明示してください。画面下部のリンク先は `WORKNOTE_SOURCE_URL` で変更できます。再配布時にもライセンスの条件を確認してください。

**ソースコードの公開を条件としない有償の独自ライセンス**も別途提供します。契約条件・見積もり、導入支援は [門王のお問い合わせ窓口](https://monou.jp/contact) へご相談ください。[第三者のライブラリ・素材](THIRD_PARTY_NOTICES.md) にはそれぞれの条件が適用されます。
