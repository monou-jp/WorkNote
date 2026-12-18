"""メール送信（任意）。SMTP未設定なら送らない。"""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .core import get_setting


class MailError(Exception):
    pass


def send_mail(to, subject, body, attachments=None):
    cfg = get_setting("smtp") or {}
    if not cfg.get("host"):
        raise MailError("メール送信（SMTP）が設定されていません。管理 → 設定 で設定してください。")
    msg = EmailMessage()
    msg["From"] = cfg.get("from") or cfg.get("user")
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.set_content(body or "")
    for name, data, mime in attachments or []:
        maintype, subtype = mime.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    port = int(cfg.get("port") or 587)
    try:
        if port == 465:
            s = smtplib.SMTP_SSL(cfg["host"], port, context=ssl.create_default_context(), timeout=30)
        else:
            s = smtplib.SMTP(cfg["host"], port, timeout=30)
            if cfg.get("tls", True):
                s.starttls(context=ssl.create_default_context())
        if cfg.get("user"):
            s.login(cfg["user"], cfg.get("password", ""))
        s.send_message(msg)
        s.quit()
    except (OSError, smtplib.SMTPException) as e:
        raise MailError(str(e))
