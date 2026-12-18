"""定期処理（未提出の通知・上長向けまとめメール・写真の整理・バックアップ）

- サーバで cron が使える場合：`python manage.py daily` を毎朝1回実行（推奨）
- cron が使えないレンタルサーバ（CGI）の場合：管理 → 設定 の「アクセス時に自動実行」をONにすると、
  その日に最初にアクセスがあったとき（6時以降）に1回だけ実行します。そのアクセスは数秒遅くなります。
"""
import datetime as dt
import logging
import os

from . import models as m
from .config import Config, INSTANCE_DIR
from .core import audit, get_setting, set_setting

log = logging.getLogger("worknote")


def prev_workday(d=None):
    d = (d or dt.date.today()) - dt.timedelta(days=1)
    days = get_setting("unsubmitted_workdays") or [0, 1, 2, 3, 4]
    for _ in range(7):
        if d.weekday() in days:
            return d
        d -= dt.timedelta(days=1)
    return d


def digest_for(user, day):
    """承認者・閲覧者向けのまとめ（前日分）"""
    from . import services
    reps = list(services.visible_reports(user, m.Report.select()).where(
        m.Report.report_date == day, m.Report.status != "draft", m.Report.author != user))
    pending = (services.visible_reports(user, m.Report.select(m.Report.id))
               .where(m.Report.status == "submitted", m.Report.author != user).count()) \
        if user.role in ("approver", "admin") else 0
    miss = services.missing(day, viewer=user)
    issues = services.open_issues_for(user, 10)
    return {"reports": reps, "pending": pending, "missing": miss,
            "issues": [i for i in issues if i.priority == "high"]}


def send_digests(day=None):
    from .mailer import MailError, send_mail
    day = day or prev_workday()
    if not (get_setting("smtp") or {}).get("host"):
        return 0
    base = Config.BASE_URL.rstrip("/")
    n = 0
    for u in m.User.select().where(m.User.active == True, m.User.role.in_(["approver", "admin", "viewer"]),  # noqa
                                  m.User.email != ""):
        d = digest_for(u, day)
        if not (d["reports"] or d["pending"] or d["missing"]):
            continue
        lines = [f"{u.name} さん", "", f"{day:%m月%d日} の報告のまとめです。", ""]
        lines.append(f"■ 提出された報告：{len(d['reports'])}件")
        for r in d["reports"][:30]:
            lines.append(f"・{r.author.name}　{r.title}" + (f"　{base}/reports/{r.id}" if base else ""))
        lines.append("")
        lines.append(f"■ 承認待ち：{d['pending']}件" + (f"　{base}/approvals" if base else ""))
        if d["missing"]:
            lines.append("")
            lines.append(f"■ 未提出：{len(d['missing'])}件")
            for x in d["missing"][:30]:
                lines.append(f"・{x['template'].name}　{x['name']}")
        if d["issues"]:
            lines.append("")
            lines.append("■ 至急の申し送り")
            for i in d["issues"]:
                lines.append(f"・{i.title}")
        lines += ["", "※ このメールは WorkNote から自動送信しています。"]
        try:
            send_mail(u.email, f"【{get_setting('org_name') or 'WorkNote'}】{day:%m/%d} の報告まとめ", "\n".join(lines))
            n += 1
        except MailError as e:
            log.warning("digest mail failed: %s %s", u.username, e)
    return n


def mail_unsubmitted(items):
    from .mailer import MailError, send_mail
    if not (get_setting("smtp") or {}).get("host"):
        return 0
    n = 0
    sent = set()
    for x in items:
        users = [x["target"]] if x["kind"] == "user" else \
            list(m.User.select().where(m.User.department == x["target"], m.User.active == True))  # noqa
        for u in users:
            if not u.email or (u.id, x["template"].id) in sent:
                continue
            sent.add((u.id, x["template"].id))
            try:
                send_mail(u.email, f"【WorkNote】「{x['template'].name}」が未提出です",
                          f"{u.name} さん\n\n{x['start']:%m月%d日} の「{x['template'].name}」が未提出です。提出をお願いします。")
                n += 1
            except MailError:
                pass
    return n


def run_daily(force=False):
    """毎日1回の処理。実行した内容を返す。"""
    from . import services, storage
    done = {}
    day = prev_workday()
    if force or get_setting("auto_remind", True):
        items = services.remind_unsubmitted(day)
        done["remind"] = len(items)
        done["remind_mail"] = mail_unsubmitted(items)
    if force or get_setting("auto_digest", True):
        done["digest"] = send_digests(day)
    done["purged_photos"] = storage.purge_old_photos()
    if get_setting("auto_backup", False):
        from . import backup
        backup.create_backup(include_files=True)
        backup.rotate(int(get_setting("backup_keep") or 14))
        done["backup"] = True
    m.Session.delete().where(m.Session.expires_at < dt.datetime.now()).execute()
    set_setting("tasks_last_run", dt.datetime.now().isoformat(timespec="seconds"))
    audit(None, "tasks.daily", day.isoformat(), done)
    return done


def maybe_run_on_request():
    """CGI等で cron が無い場合の「アクセス時の自動実行」。1日1回、6時以降の最初のアクセスで実行。"""
    now = dt.datetime.now()
    if now.hour < 6:
        return
    mark = os.path.join(INSTANCE_DIR, f".daily-{now:%Y%m%d}")
    if os.path.exists(mark):
        return
    if not get_setting("auto_tasks_on_request", False) and not Config.DEMO_MODE:
        return
    try:
        fd = os.open(mark, os.O_CREAT | os.O_EXCL | os.O_WRONLY)   # 同時アクセスでも1回だけ
        os.close(fd)
    except OSError:
        return
    for f in os.listdir(INSTANCE_DIR):   # 古い印を掃除
        if f.startswith(".daily-") and f != os.path.basename(mark):
            try:
                os.remove(os.path.join(INSTANCE_DIR, f))
            except OSError:
                pass
    try:
        if Config.DEMO_MODE and get_setting("demo_auto_reset", True):
            from .demo import reset_demo
            reset_demo()
        else:
            run_daily()
    except Exception:
        log.exception("daily tasks failed")
