"""DB接続・設定値・パスワード・監査ログ・フック"""
from copy import deepcopy
import datetime as dt
import hashlib
import hmac
import importlib.util
import json
import logging
import os
import secrets

from peewee import SqliteDatabase
from playhouse.db_url import connect

from . import models as m
from .config import Config

log = logging.getLogger("worknote")

# ------------------------------------------------------------------ DB
DEFAULT_SETTINGS = {
    "org_name": "",
    "setup_done": False,
    "approval_steps": ["承認"],          # 全体既定の承認段階。[] で承認なし
    "default_hourly_cost": 3000,          # 原価目安（円/時）
    "currency": "円",
    "week_start": 0,                      # 0=月曜
    "photo_max_px": 1600,
    "strip_exif": True,
    "photo_retention_days": 0,            # 0=無期限。経過後に写真を削除（CLI: purge-photos）
    "share_link_days": 14,
    "share_allow_photos": True,
    "allow_edit_after_approve": False,
    "attendance_gap_minutes": 60,
    "unsubmitted_workdays": [0, 1, 2, 3, 4],   # 未提出チェック対象の曜日
    "smtp": {"host": "", "port": 587, "user": "", "password": "", "from": "", "tls": True},
    "ai": {
        "enabled": False,
        "endpoint": "http://localhost:11434/v1",   # OpenAI互換（Ollama / LM Studio / vLLM など）
        "model": "",
        "api_key": "",
        "send_audiences": ["both", "internal"],    # 送る項目の公開範囲
        "send_field_types": ["text", "textarea", "select", "multiselect", "checklist", "table", "master"],
        "mask_names": True,
        "timeout": 60,
    },
    "customer_footer": "",
    "pdf_company_info": "",
}


def _schema_signature():
    """モデル定義から署名を作る。変わったときだけテーブル作成・列追加を行う（CGIの起動を軽くする）。"""
    parts = []
    for model in m.ALL_MODELS:
        parts.append(model._meta.table_name + ":" + ",".join(sorted(model._meta.fields)))
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]


def migrate(database):
    """足りないテーブル・列を自動で追加（列の削除・型変更はしない）"""
    from playhouse.migrate import SchemaMigrator, migrate as run_migrate
    database.create_tables(m.ALL_MODELS, safe=True)
    migrator = SchemaMigrator.from_database(database)
    ops = []
    for model in m.ALL_MODELS:
        table = model._meta.table_name
        existing = {c.name for c in database.get_columns(table)}
        for field in model._meta.sorted_fields:
            if field.column_name not in existing:
                if not field.null and field.default is None:
                    field.null = True   # 既存行があるので NULL 可で追加
                ops.append(migrator.add_column(table, field.column_name, field))
    if ops:
        with database.atomic():
            run_migrate(*ops)
    return len(ops)


def init_db(url=None, force_migrate=False):
    url = url or Config.DATABASE_URL
    if url.startswith("sqlite:///"):
        path = url[len("sqlite:///"):]
        database = SqliteDatabase(path, pragmas={
            "journal_mode": Config.SQLITE_JOURNAL_MODE, "foreign_keys": 1, "busy_timeout": 8000,
            "cache_size": -16000, "synchronous": "normal"})
    else:
        database = connect(url)
    m.db.initialize(database)
    database.connect(reuse_if_open=True)
    sig = _schema_signature()
    mark = os.path.join(os.path.dirname(Config.UPLOAD_DIR), f".schema-{sig}")
    if force_migrate or not os.path.exists(mark) or not database.table_exists("user"):
        migrate(database)
        try:
            with open(mark, "w") as f:
                f.write(sig)
        except OSError:
            pass
    return database


def get_setting(key, default=None):
    row = m.Setting.get_or_none(m.Setting.key == key)
    if row is None:
        return deepcopy(DEFAULT_SETTINGS.get(key)) if default is None else default
    val = row.value
    base = DEFAULT_SETTINGS.get(key)
    if isinstance(base, dict) and isinstance(val, dict):
        merged = dict(base)
        merged.update(val)
        return merged
    return val


def set_setting(key, value):
    row = m.Setting.get_or_none(m.Setting.key == key)
    if row:
        row.value = value
        row.save()
    else:
        m.Setting.create(key=key, value=value)


# ------------------------------------------------------------------ パスワード
def hash_password(pw):
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 240000).hex()
    return f"pbkdf2_sha256$240000${salt}${h}"


def check_password(pw, stored):
    try:
        algo, it, salt, h = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it)).hex()
        return hmac.compare_digest(calc, h)
    except Exception:
        return False


def sign(value):
    return hmac.new(Config.SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()[:32]


# ------------------------------------------------------------------ 監査ログ
def audit(user, action, target="", detail="", ip=""):
    if isinstance(detail, (dict, list)):
        detail = json.dumps(detail, ensure_ascii=False, default=str)
    m.AuditLog.create(
        user=user if user and getattr(user, "id", None) else None,
        username=getattr(user, "username", "") if user else "",
        action=action, target=str(target)[:250], detail=detail or "", ip=ip or "")


def notify(user, message, link=""):
    if user is None:
        return
    m.Notification.create(user=user, message=message[:250], link=link)
    hooks.fire("notification", user=user, message=message, link=link)


# ------------------------------------------------------------------ フック・プラグイン
class Hooks:
    """拡張ポイント。plugins/*.py の register(app, hooks) から登録する。

    主なイベント:
      report_saved(report, user, created)  report_submitted(report, user)
      report_approved(report, user)        report_rejected(report, user, comment)
      issue_created(issue)                 notification(user, message, link)
      pdf_extra(report, audience, story)   … PDF末尾に要素を追加
      csv_export_row(report, row)          … CSV出力行を加工
      dashboard_cards(user)                … ダッシュボードにカード(dict)を返す
    """

    def __init__(self):
        self._h = {}

    def on(self, name, fn=None):
        def deco(f):
            self._h.setdefault(name, []).append(f)
            return f
        return deco(fn) if fn else deco

    def fire(self, name, **kw):
        out = []
        for f in self._h.get(name, []):
            try:
                out.append(f(**kw))
            except Exception:  # プラグインの例外で本体を止めない
                log.exception("hook %s failed", name)
        return out


hooks = Hooks()
loaded_plugins = []


def load_plugins(app):
    d = Config.PLUGIN_DIR
    if not os.path.isdir(d):
        return
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".py") or fn.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location("wn_plugin_" + fn[:-3], os.path.join(d, fn))
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
            if hasattr(mod, "register"):
                mod.register(app, hooks)
            loaded_plugins.append({"name": getattr(mod, "PLUGIN_NAME", fn[:-3]), "file": fn,
                                   "description": getattr(mod, "PLUGIN_DESCRIPTION", "")})
        except Exception:
            log.exception("plugin %s failed to load", fn)


def today():
    return dt.date.today()
