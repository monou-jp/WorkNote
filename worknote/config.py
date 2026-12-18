"""設定（環境変数 → instance/config.py の順で上書き）"""
import os
import secrets

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTANCE_DIR = os.environ.get("WORKNOTE_INSTANCE", os.path.join(BASE_DIR, "instance"))


DEMO_MODE = os.environ.get("WORKNOTE_DEMO") == "1"
if DEMO_MODE:
    INSTANCE_DIR = os.path.join(INSTANCE_DIR, "demo")


class Config:
    # DB: 未指定なら instance/worknote.db（SQLite）。
    # PostgreSQL 例: postgresql://user:pass@localhost:5432/worknote （psycopg2 が必要）
    DATABASE_URL = os.environ.get("WORKNOTE_DATABASE_URL", "")
    UPLOAD_DIR = os.environ.get("WORKNOTE_UPLOAD_DIR", os.path.join(INSTANCE_DIR, "uploads"))
    BACKUP_DIR = os.environ.get("WORKNOTE_BACKUP_DIR", os.path.join(INSTANCE_DIR, "backups"))
    PLUGIN_DIR = os.path.join(BASE_DIR, "plugins")
    CUSTOM_TEMPLATE_DIR = os.path.join(BASE_DIR, "custom_templates")
    PACK_DIR = os.path.join(BASE_DIR, "packs")
    SECRET_KEY = os.environ.get("WORKNOTE_SECRET", "")
    DEMO_MODE = DEMO_MODE
    SOURCE_URL = os.environ.get("WORKNOTE_SOURCE_URL", "https://github.com/monou-jp/WorkNote")
    # 外部（顧客）向けリンクに使う公開URL（例: https://worknote.example.jp）
    BASE_URL = os.environ.get("WORKNOTE_BASE_URL", "")
    # サブディレクトリに設置する場合のパス（例: /worknote）。ルート直下なら空。
    BASE_PATH = os.environ.get("WORKNOTE_BASE_PATH", "").rstrip("/")
    MAX_UPLOAD_MB = int(os.environ.get("WORKNOTE_MAX_UPLOAD_MB", "20"))
    SESSION_HOURS = int(os.environ.get("WORKNOTE_SESSION_HOURS", "720"))
    # SQLite のジャーナル方式。共有ディスク（NFS等）のレンタルサーバで不具合が出る場合は "delete"
    SQLITE_JOURNAL_MODE = os.environ.get("WORKNOTE_SQLITE_JOURNAL", "wal")
    # 動作モード（自動判定）: "cgi" / "wsgi"
    RUN_MODE = "cgi" if os.environ.get("GATEWAY_INTERFACE", "").startswith("CGI") else "wsgi"


def load():
    os.makedirs(INSTANCE_DIR, exist_ok=True)
    local = os.path.join(INSTANCE_DIR, "config.py")
    if os.path.exists(local):
        ns = {}
        with open(local, encoding="utf-8") as f:
            exec(f.read(), ns)
        for k, v in ns.items():
            if k.isupper():
                setattr(Config, k, v)
    if Config.DEMO_MODE != DEMO_MODE:
        raise ValueError("デモモードは環境変数 WORKNOTE_DEMO=1 で指定してください")
    if DEMO_MODE:
        # 通常環境のDBや添付・バックアップ・署名鍵はデモで使わない
        Config.DATABASE_URL = ""
        Config.UPLOAD_DIR = os.path.join(INSTANCE_DIR, "uploads")
        Config.BACKUP_DIR = os.path.join(INSTANCE_DIR, "backups")
        Config.SECRET_KEY = ""
    if not Config.SECRET_KEY:
        keyfile = os.path.join(INSTANCE_DIR, "secret.key")
        try:
            fd = os.open(keyfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_hex(32))
        with open(keyfile) as f:
            Config.SECRET_KEY = f.read().strip()
    if not Config.SECRET_KEY:
        raise ValueError("secret.key が空です")
    if not Config.DATABASE_URL:
        Config.DATABASE_URL = "sqlite:///" + os.path.join(INSTANCE_DIR, "worknote.db")
    os.makedirs(Config.UPLOAD_DIR, exist_ok=True)
    os.makedirs(Config.BACKUP_DIR, exist_ok=True)
    return Config
