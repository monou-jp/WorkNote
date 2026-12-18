"""ログインの安全対策：パスワード方針・アカウントロック・2段階認証（TOTP／認証アプリ）

- アカウントロックはDBに記録するので、CGI（リクエストごとにプロセスが変わる）でも効く
- TOTP は RFC 6238（30秒・6桁・SHA1）。Google Authenticator / Microsoft Authenticator 等で使える
"""
import base64
import datetime as dt
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

from . import models as m
from .core import get_setting

DEFAULTS = {
    "password_min_length": 8,
    "password_require_mixed": True,     # 英字と数字の両方を含む
    "lockout_threshold": 5,             # 連続失敗回数
    "lockout_minutes": 15,
    "require_2fa_roles": [],            # 2段階認証を必須にする権限（例: ["admin"]）
    "idle_logout_minutes": 0,           # 操作がないときの自動ログアウト（0=しない）
}


def policy(key):
    v = get_setting(key)
    return DEFAULTS[key] if v is None else v


def check_password_policy(pw, username=""):
    """問題があればメッセージを返す。なければ None。"""
    n = int(policy("password_min_length") or 8)
    if len(pw) < n:
        return f"パスワードは{n}文字以上にしてください"
    if policy("password_require_mixed"):
        if not any(c.isalpha() for c in pw) or not any(c.isdigit() for c in pw):
            return "パスワードには英字と数字の両方を含めてください"
    if username and username.lower() in pw.lower():
        return "パスワードにユーザーIDを含めないでください"
    if pw.lower() in ("password1", "password123", "12345678a", "qwerty123", "abc12345"):
        return "推測されやすいパスワードは使えません"
    return None


def is_locked(user):
    return bool(user.locked_until and user.locked_until > dt.datetime.now())


def record_failure(user):
    user.failed_logins = (user.failed_logins or 0) + 1
    if user.failed_logins >= int(policy("lockout_threshold") or 5):
        user.locked_until = dt.datetime.now() + dt.timedelta(minutes=int(policy("lockout_minutes") or 15))
        user.failed_logins = 0
    user.save()


def record_success(user):
    if user.failed_logins or user.locked_until:
        user.failed_logins = 0
        user.locked_until = None
        user.save()


def requires_2fa(user):
    return user.role in (policy("require_2fa_roles") or [])


# ------------------------------------------------------------------ TOTP
def new_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret, counter):
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[o:o + 4])[0] & 0x7FFFFFFF) % 1000000
    return f"{code:06d}"


def totp_now(secret, t=None):
    return _hotp(secret, int((t or time.time()) // 30))


def verify_totp(secret, code, window=1):
    code = (code or "").strip().replace(" ", "")
    if not secret or len(secret) != 32 or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for c in secret):
        return False
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return False
    now = int(time.time() // 30)
    return any(hmac.compare_digest(_hotp(secret, now + i), code) for i in range(-window, window + 1))


def otpauth_uri(secret, username, issuer):
    label = urllib.parse.quote(f"{issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={urllib.parse.quote(issuer)}&algorithm=SHA1&digits=6&period=30"


# ------------------------------------------------------------------ 2段階認証の途中状態（署名付きクッキー）
def pending_token(user, remember):
    from .core import sign
    exp = int(time.time()) + 300
    raw = f"{user.id}|{exp}|{1 if remember else 0}"
    return raw + "|" + sign(raw + "|" + user.password_hash + "|" + user.totp_secret)


def read_pending(tok):
    from .core import sign
    try:
        uid, exp, remember, sig = tok.split("|")
        raw = f"{uid}|{exp}|{remember}"
        if not uid.isdecimal() or len(uid) > 10 or int(exp) < time.time():
            return None, False
        user = m.User.get_or_none(m.User.id == int(uid))
        if not user or not user.totp_enabled or not hmac.compare_digest(
                sign(raw + "|" + user.password_hash + "|" + user.totp_secret), sig):
            return None, False
        return user, remember == "1"
    except (ValueError, AttributeError, TypeError):
        return None, False
