# 導入と保守

まず [README](../README.md) の手順で同じPCから起動します。以下の `python` は仮想環境の実行ファイルを指します。Windows は `.\.venv\Scripts\python.exe`、macOS / Linux は `.venv/bin/python` に置き換えられます。コマンドは `manage.py` のあるディレクトリで実行します。

<a id="demo"></a>
## サンプルデータで試す

通常のサーバを Ctrl+C で止め、別のターミナルで実行します。デモは `instance/demo/` に専用の SQLite、添付、鍵、バックアップを作ります。`demo-reset` はこのデモのDBと添付を初期化します。デモではプラグインを読み込みません。管理者を含むユーザーをパスワードなしで選択できます。実データ、認証情報、外部連携先を設定しないでください。

**PowerShell**

```powershell
$env:WORKNOTE_DEMO = '1'
.\.venv\Scripts\python.exe manage.py demo-reset
.\.venv\Scripts\python.exe manage.py run --port 8081
# Ctrl+C で停止した後
Remove-Item Env:WORKNOTE_DEMO
```

**macOS / Linux**

```sh
WORKNOTE_DEMO=1 .venv/bin/python manage.py demo-reset
WORKNOTE_DEMO=1 .venv/bin/python manage.py run --port 8081
```

[デモを開き](http://127.0.0.1:8081/)、`tanaka` で日報、`yamada` で承認、`nurse` で病棟日報、`kato` で作業報告、`admin` で設定を確認できます。画面右上からログアウトして切り替えます。毎朝6時以降の最初のページアクセス時にデモを再作成します。

## サーバへ設置

1. 専用のOSユーザーを用意します。アプリ本体と仮想環境は管理者だけが変更可能にし、データ用ディレクトリだけに実行ユーザーの読み書きを許可します。例では本体を `/opt/worknote`、データを `/var/lib/worknote` に置きます。
2. 初回はプロキシを公開する前に同じPCでウィザードを完了します。画面を使えない場合は以下を実行します。`create-admin` 後はウィザードを省略するので、ログイン後に管理画面で事業所名、部署、職員を設定してください。
3. サービスと管理コマンドは常に同一の環境変数・データディレクトリを使います。起動後、HTTPS のリバースプロキシ経由でのみアクセスを許可します。

```sh
cd /opt/worknote
export WORKNOTE_INSTANCE=/var/lib/worknote
.venv/bin/python manage.py create-admin admin "管理担当"
.venv/bin/python manage.py list-packs
.venv/bin/python manage.py install-pack general
```

### 設定

`WORKNOTE_INSTANCE` は絶対パスを推奨します。未指定時はプロジェクト直下の `instance/` です。通常時は環境変数で既定値を変更し、その後データディレクトリの `config.py` が上書きします。これは実行可能な Python ファイルです。書き込み権限を制限してください。

| 環境変数 | 既定値・用途 |
|---|---|
| `WORKNOTE_BASE_URL` | 空。運用時は `https://worknote.example.jp` など外部から見えるURLを指定。サブパスも含め、末尾の / は省きます |
| `WORKNOTE_BASE_PATH` | 空。サブパスなら `/worknote`。WSGI ではプロキシでこの部分を取り除いて転送 |
| `WORKNOTE_SOURCE_URL` | GitHub の本体リポジトリ。改変版では提供中の版に対応するソースの取得先を指定 |
| `WORKNOTE_DATABASE_URL` | 未指定なら `worknote.db`。PostgreSQL は別途 `python -m pip install psycopg2-binary` を行い、専用DBの `postgresql://user:password@localhost:5432/worknote` を設定 |
| `WORKNOTE_UPLOAD_DIR` / `WORKNOTE_BACKUP_DIR` | データディレクトリの `uploads/` と `backups/` |
| `WORKNOTE_SECRET` | 未指定なら `secret.key` を自動作成。秘密鍵は環境ごとに固有のものを使用 |
| `WORKNOTE_MAX_UPLOAD_MB` / `WORKNOTE_SESSION_HOURS` | 添付1件あたり20 MB、通常セッション720時間。運用に合わせて短縮・制限 |
| `WORKNOTE_SQLITE_JOURNAL` | `wal`。SQLite はローカルディスクを推奨 |
| `WORKNOTE_DEMO` | 環境変数でのみ `1` を指定するとデモ専用領域を使用 |

`config.py` の例です。通常の設定名は環境変数名から `WORKNOTE_` を除きます。

```python
BASE_URL = "https://worknote.example.jp"
SESSION_HOURS = 12
MAX_UPLOAD_MB = 10
# PDF_FONT = "/srv/fonts/custom.ttf"
```

### WSGI（推奨）

Linux の systemd ユニット例です。Windows でも同じ構成で `.\.venv\Scripts\waitress-serve.exe --listen=127.0.0.1:8080 wsgi:application` を起動できます。

```ini
[Unit]
Description=WorkNote
After=network.target

[Service]
User=worknote
WorkingDirectory=/opt/worknote
Environment=WORKNOTE_INSTANCE=/var/lib/worknote
ExecStart=/opt/worknote/.venv/bin/waitress-serve --listen=127.0.0.1:8080 wsgi:application
Restart=on-failure
UMask=0077

[Install]
WantedBy=multi-user.target
```

プロキシでは公開ホスト名を固定し、HTTPS の情報を正しく渡し、リクエストサイズ・頻度を制限します。20 MB の添付を JSON で送る場合は Base64 変換分を見込んでください。データやソースを直接配信せず、静的ファイルを含めてアプリに転送します。管理者でログインし、2段階認証、閲覧範囲、バックアップを確認してください。

### Apache CGI

Apache 2.4 の CGI と mod_rewrite、同梱の `.htaccess` が有効な場合に限ります。`index.cgi` の先頭行を仮想環境の Python の絶対パスに変更し、実行権限を付けます。データ、仮想環境、Git 管理情報は必ず公開ディレクトリの外に置きます。`WORKNOTE_INSTANCE` 等は Apache と CLI の両方で指定します。公開前に `/manage.py` や `/.git/config` などの実ファイルが配信されないことを確認します。CGI では毎回起動するため、PDF生成やAI処理でタイムアウトすることがあります。

## 保守

- `python manage.py daily` で前営業日の未提出通知・まとめメール、写真整理、設定に応じたバックアップを実行します。CLI では通知とまとめ処理は強制実行です。平日の朝などに一度だけ実行し、管理画面の「アクセス時に自動実行」と重複させないでください。
- `python manage.py backup --keep 14` で SQLite、添付、存在する `config.py` と `secret.key` を ZIP にまとめます。`--no-files` は添付を省きます。暗号化されないため、安全な別媒体にも保管します。PostgreSQL のDB本体は別途 `pg_dump` 等で保存します。
- 復元時はサービスと定期処理を止め、現在のデータを別途保全します。信頼できる ZIP だけを使い `python manage.py restore ファイル.zip` を実行します。SQLite と収録された添付を置換し、元のファイルは `.before-restore-日時` 付きで退避します。設定・鍵は自動復元しません。内容を確認して手動で戻し、PostgreSQL はDBを別途復元します。再起動後にログイン、報告と添付の表示を確認します。
- 更新前に各端末の未送信分を送信し、バックアップを取ります。旧版の端末データは利用者を特定できないため、自動移行しません。本体更新後に `python -m pip install -r requirements.txt`、`python manage.py migrate` を実行し、再起動します。データ領域、独自テンプレート、プラグインを保全してください。

## 起動できない場合

- Python のバージョンと仮想環境を確認し、`python -m pip check` で依存関係を確認します。Windows で `py` がない場合はインストールした Python の実行ファイルを指定します。
- ポート使用中は `python manage.py run --port 8081` で起動し、ブラウザも同じポートで開きます。
- 初期設定で 403 になる場合はサーバ自身の `127.0.0.1` から開くか、上の CLI で管理者を作成します。プロキシ経由の送信で 403 になる場合は `BASE_URL` と実際の公開URLを照合します。
- 以前のデータが見えない場合は、再初期化せずに `WORKNOTE_INSTANCE`、DB の接続先、デモ設定、実行ユーザーの権限を確認します。
