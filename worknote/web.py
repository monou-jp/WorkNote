"""Bottle アプリ本体と共通ヘルパー（認証・CSRF・描画）"""
import datetime as dt
import functools
import json
import os
import secrets
from urllib.parse import urlsplit

import bottle
from bottle import abort, redirect, request, response
from jinja2 import ChoiceLoader, Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape

from . import forms
from . import models as m
from .config import BASE_DIR, Config
from .core import audit, get_setting, sign

__version__ = "1.2.0"

bottle.BaseRequest.MEMFILE_MAX = max(40, Config.MAX_UPLOAD_MB * 2) * 1024 * 1024
app = bottle.Bottle()

TEMPLATE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

env = Environment(
    loader=ChoiceLoader([FileSystemLoader(Config.CUSTOM_TEMPLATE_DIR), FileSystemLoader(TEMPLATE_DIR)]),
    autoescape=select_autoescape(["html"]),
)


def _minutes(v):
    v = int(v or 0)
    return f"{v // 60}:{v % 60:02d}"


def _hm(v):
    v = int(v or 0)
    return f"{v // 60}時間{v % 60:02d}分" if v >= 60 else f"{v}分"


def _jdate(d, fmt="%Y/%m/%d"):
    if not d:
        return ""
    if isinstance(d, str):
        d = dt.date.fromisoformat(d[:10])
    wd = "月火水木金土日"[d.weekday()]
    return d.strftime(fmt) + f"（{wd}）"


def _dtfmt(d, fmt="%Y/%m/%d %H:%M"):
    return d.strftime(fmt) if d else ""


def _tojson(v):
    from jinja2.utils import htmlsafe_json_dumps
    return htmlsafe_json_dumps(v, ensure_ascii=False, default=str)


def _jsattr(v):
    """HTML属性内（Alpineの式など）に埋め込むJSON。引用符をエスケープ。"""
    return escape(json.dumps(v, ensure_ascii=False, default=str))


def _nl2br(s):
    return Markup("<br>".join(escape(s or "").split("\n")))


env.filters.update(minutes=_minutes, hm=_hm, jdate=_jdate, dtfmt=_dtfmt, tojson=_tojson, ja=_jsattr, nl2br=_nl2br)
env.globals.update(
    FIELD_TYPES=forms.FIELD_TYPES, AUDIENCES=forms.AUDIENCES, ROLES=m.ROLES, KINDS=m.KINDS,
    STATUSES=m.STATUSES, CHECK_VALUES=forms.CHECK_VALUES, ISSUE_STATUSES=m.ISSUE_STATUSES,
    version=__version__, get_setting=get_setting, R=Config.BASE_PATH,
)


def go(path):
    """サブディレクトリ設置（BASE_PATH）を考慮したリダイレクト"""
    if (not path.startswith("/") or path.startswith("//") or "\\" in path
            or any(ord(c) < 32 or ord(c) == 127 for c in path)):
        path = "/"
    redirect(Config.BASE_PATH + path)


# ------------------------------------------------------------------ セッション
COOKIE = "wn_session"


def current_user():
    if "wn.user" in request.environ:
        return request.environ["wn.user"]
    user, sess = None, None
    tok = request.get_cookie(COOKIE)
    if tok:
        sess = m.Session.get_or_none(m.Session.token == tok)
        now = dt.datetime.now()
        if sess and sess.expires_at > now and sess.user.active:
            idle = int(get_setting("idle_logout_minutes") or 0)
            if sess.shared:
                idle = min(idle or 15, 15)
            if idle and sess.last_seen and (now - sess.last_seen).total_seconds() > idle * 60:
                sess.delete_instance()
                sess = None
            else:
                user = sess.user
                if not sess.last_seen or (now - sess.last_seen).total_seconds() > 60:
                    m.Session.update(last_seen=now).where(m.Session.id == sess.id).execute()
        else:
            sess = None
    request.environ["wn.user"] = user
    request.environ["wn.session"] = sess
    return user


def current_session():
    current_user()
    return request.environ.get("wn.session")


def offline_key(user):
    if not user or current_session().shared:
        return ""
    return sign(f"offline:{Config.BASE_PATH}:{user.id}:{user.created_at}:{user.username}")


def secure_cookie():
    return request.environ.get("wsgi.url_scheme") == "https" or Config.BASE_URL.startswith("https://")


def login_user(user, shared=False):
    tok = secrets.token_urlsafe(32)
    hours = 12 if shared else Config.SESSION_HOURS
    m.Session.create(token=tok, user=user, csrf=secrets.token_urlsafe(24), shared=shared,
                     expires_at=dt.datetime.now() + dt.timedelta(hours=hours), last_seen=dt.datetime.now(),
                     ip=client_ip()[:60], user_agent=(request.environ.get("HTTP_USER_AGENT") or "")[:250])
    secure = secure_cookie()
    kw = {} if shared else {"max_age": hours * 3600}   # 共有端末はブラウザを閉じたら消えるクッキー
    response.set_cookie(COOKIE, tok, path=(Config.BASE_PATH or "") + "/", httponly=True, samesite="lax",
                        secure=secure, **kw)
    user.last_login = m.now()
    user.save(only=[m.User.last_login])
    m.Session.delete().where(m.Session.expires_at < dt.datetime.now()).execute()


def logout_user():
    s = current_session()
    if s:
        s.delete_instance()
    response.delete_cookie(COOKIE, path=(Config.BASE_PATH or "") + "/")


def csrf_token():
    s = current_session()
    return s.csrf if s else ""


def check_csrf():
    s = current_session()
    tok = request.forms.get("_csrf") or request.headers.get("X-CSRF-Token")
    if not s or not tok or not tok.isascii() or not secrets.compare_digest(s.csrf, tok):
        abort(403, "セッションの有効期限が切れたか、不正な送信です。画面を再読み込みしてください。")


def client_ip():
    return request.environ.get("REMOTE_ADDR", "")


def login_required(roles=None, csrf=True):
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            user = current_user()
            if not user:
                if request.path.startswith("/api/"):
                    abort(401, "ログインしてください")
                go("/login?next=" + bottle.urlquote(request.path + ("?" + request.query_string if request.query_string else "")))
            free = request.path.startswith(("/me/security", "/logout", "/api/csrf", "/static"))
            if not free:
                from .security import requires_2fa
                if user.must_change_password:
                    if request.path.startswith("/api/"):
                        abort(403, "パスワードの変更が必要です")
                    go("/me/security?force=password")
                if requires_2fa(user) and not user.totp_enabled:
                    if request.path.startswith("/api/"):
                        abort(403, "2段階認証の設定が必要です")
                    go("/me/security?force=2fa")
            if roles and user.role not in roles:
                abort(403, "この操作の権限がありません")
            if csrf and request.method == "POST":
                check_csrf()
            return fn(*a, user=user, **kw)
        return wrapper
    return deco


admin_required = login_required(["admin"])


# ------------------------------------------------------------------ 描画
def flash(msg, kind="success"):
    response.set_cookie("wn_flash", json.dumps([kind, msg], ensure_ascii=False).encode().hex(), path="/")


def _pop_flash():
    raw = request.get_cookie("wn_flash")
    if not raw:
        return None
    response.delete_cookie("wn_flash", path="/")
    try:
        return json.loads(bytes.fromhex(raw).decode())
    except ValueError:
        return None


def _icon(name, cls=""):
    return Markup('<svg class="ic {}" aria-hidden="true"><use href="#i-{}"/></svg>').format(cls, name)


def _hex_rgb(h):
    h = (h or "").lstrip("#")
    try:
        return f"{int(h[0:2], 16)}, {int(h[2:4], 16)}, {int(h[4:6], 16)}"
    except (ValueError, IndexError):
        return "29, 53, 87"


env.globals["icon"] = _icon


def nav_counts(user):
    """サイドバーのバッジ（未読通知・承認待ち・チームの未読）"""
    from . import services
    out = {"notifications": m.Notification.select().where(m.Notification.user == user,
                                                          m.Notification.read == False).count()}  # noqa: E712
    if user.role in ("approver", "admin"):
        out["approvals"] = (services.visible_reports(user, m.Report.select(m.Report.id))
                            .where(m.Report.status == "submitted", m.Report.author != user).count())
    if user.role != "reporter":
        from .routes_team import unread_count
        out["feed"] = unread_count(user)
    return out


def render(name, **ctx):
    user = current_user()
    ctx.setdefault("user", user)
    if ctx["user"] is None:
        user = None
    idle = int(get_setting("idle_logout_minutes") or 0)
    if user and current_session().shared:
        idle = min(idle or 15, 15)
    brand = get_setting("brand_color") or "#1d3557"
    ctx.update(
        csrf=csrf_token() if user else "", request=request, flash=_pop_flash(),
        offline_key=offline_key(user), idle=idle, source_url=Config.SOURCE_URL, upload_max=Config.MAX_UPLOAD_MB,
        counts=nav_counts(user) if user and not ctx.get("bare") else {},
        org_name=get_setting("org_name") or "WorkNote", demo=Config.DEMO_MODE, run_mode=Config.RUN_MODE,
        brand=brand, brand_rgb=_hex_rgb(brand), logo_text=(get_setting("logo_text") or "WN")[:2],
        now=dt.datetime.now(), today=dt.date.today(), path=request.path,
    )
    ctx["unread"] = ctx["counts"].get("notifications", 0)
    return env.get_template(name).render(**ctx)


def json_out(obj, status=200):
    response.status = status
    response.content_type = "application/json; charset=utf-8"
    return json.dumps(obj, ensure_ascii=False, default=str)


def get_or_404(model, id_):
    obj = model.get_or_none(model.id == id_)
    if obj is None:
        abort(404, "見つかりません")
    return obj


def parse_date(s, default=None):
    try:
        return dt.date.fromisoformat(s) if s else default
    except ValueError:
        return default


def int_or(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


@app.hook("before_request")
def _strip():
    request.environ["PATH_INFO"] = request.environ["PATH_INFO"].rstrip("/") or "/"
    p = request.environ["PATH_INFO"]
    if request.method == "POST":
        origin = request.headers.get("Origin")
        try:
            foreign = origin and urlsplit(origin)[:2] != urlsplit(Config.BASE_URL or request.url)[:2]
        except ValueError:
            foreign = True
        if foreign:
            abort(403, "送信元を確認できません")
        if request.content_length > bottle.BaseRequest.MEMFILE_MAX:
            abort(413, "リクエストが大きすぎます")
    if not p.startswith(("/static", "/sw.js", "/manifest", "/files", "/api/")):
        from .tasks import maybe_run_on_request
        maybe_run_on_request()


@app.hook("after_request")
def _security_headers():
    response.set_header("X-Content-Type-Options", "nosniff")
    response.set_header("Referrer-Policy", "same-origin")
    response.set_header("X-Frame-Options", "SAMEORIGIN")
    if not request.path.startswith("/static/"):
        response.set_header("Cache-Control", "private, no-store")


@app.error(400)
@app.error(401)
@app.error(403)
@app.error(404)
@app.error(500)
def _error(err):
    if err.status_code == 500 and getattr(err, "traceback", None):
        import logging
        logging.getLogger("worknote").error("500 %s %s\n%s", request.method, request.path, err.traceback)
    if request.path.startswith("/api/"):
        response.content_type = "application/json; charset=utf-8"
        return json.dumps({"ok": False, "error": str(err.body)}, ensure_ascii=False)
    try:
        return render("error.html", code=err.status_code, message=err.body)
    except Exception:
        return f"<h1>{err.status_code}</h1><p>{escape(err.body)}</p>"


@app.route("/static/<path:path>")
def static(path):
    resp = bottle.static_file(path, root=STATIC_DIR)
    resp.set_header("Cache-Control", "public, max-age=86400")
    return resp


def base_url():
    return Config.BASE_URL.rstrip("/") or f"{request.urlparts.scheme}://{request.urlparts.netloc}{Config.BASE_PATH}"


_ = BASE_DIR, audit
