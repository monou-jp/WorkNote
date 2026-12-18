#!/usr/bin/env python3
"""WorkNote 管理コマンド

  python manage.py run [--host 0.0.0.0] [--port 8080]   開発・小規模運用サーバ起動
  python manage.py init                                   DB作成
  python manage.py create-admin USERNAME 氏名             管理者作成（パスワードは対話入力）
  python manage.py install-pack ID|path.json [--sample]   業種パックの取込
  python manage.py list-packs                             同梱パック一覧
  python manage.py demo-reset                             デモデータで全初期化（公開デモ用・cronで定期実行）
  python manage.py daily                                  毎日の定期処理（未提出通知・まとめメール・写真整理）
  python manage.py remind [YYYY-MM-DD]                    未提出者へ通知（既定: 前営業日）
  python manage.py digest [YYYY-MM-DD]                    上長向けまとめメール
  python manage.py migrate                                アップデート後のDB列追加（通常は自動）
  python manage.py backup [--no-files] [--keep 14]        バックアップ作成・世代管理
  python manage.py restore FILE.zip                       リストア
  python manage.py purge-photos                           保存期間を過ぎた写真を削除
  python manage.py reset-password USERNAME                パスワード再設定
"""
import argparse
import datetime as dt
import getpass
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main():
    p = argparse.ArgumentParser(description="WorkNote 管理コマンド")
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("run")
    r.add_argument("--host", default="127.0.0.1")
    r.add_argument("--port", type=int, default=8080)
    r.add_argument("--server", default="auto", help="auto / wsgiref / waitress など")
    sub.add_parser("init")
    a = sub.add_parser("create-admin")
    a.add_argument("username")
    a.add_argument("name")
    a.add_argument("--password")
    ip = sub.add_parser("install-pack")
    ip.add_argument("pack")
    ip.add_argument("--sample", action="store_true")
    ip.add_argument("--replace", action="store_true")
    sub.add_parser("list-packs")
    d = sub.add_parser("demo-reset")
    d.add_argument("--days", type=int, default=21)
    sub.add_parser("daily", help="毎日の定期処理（未提出通知・まとめメール・写真整理）")
    dg = sub.add_parser("digest")
    dg.add_argument("date", nargs="?")
    sub.add_parser("migrate")
    rm = sub.add_parser("remind")
    rm.add_argument("date", nargs="?")
    b = sub.add_parser("backup")
    b.add_argument("--no-files", action="store_true")
    b.add_argument("--keep", type=int, default=14)
    rs = sub.add_parser("restore")
    rs.add_argument("file")
    rs.add_argument("--yes", action="store_true")
    sub.add_parser("purge-photos")
    rp = sub.add_parser("reset-password")
    rp.add_argument("username")
    args = p.parse_args()

    if args.cmd == "demo-reset" and os.environ.get("WORKNOTE_DEMO") != "1":
        sys.exit("デモの初期化には WORKNOTE_DEMO=1 が必要です")
    if args.cmd == "restore":
        from worknote import backup, config
        config.load()
        if not args.yes and input("現在のデータを置き換えます。よろしいですか？ (yes/no): ") != "yes":
            return
        backup.restore(args.file)
        print("リストアしました。サーバを再起動してください。")
        return

    from worknote import create_app
    from worknote import models as m
    app = create_app()

    if args.cmd == "run":
        import bottle
        server = args.server
        if server == "auto":
            try:
                import waitress  # noqa: F401
                server = "waitress"
            except ImportError:
                server = "wsgiref"
        print(f"WorkNote: http://{args.host}:{args.port}/  ({server})")
        bottle.run(app, host=args.host, port=args.port, server=server, quiet=False)
    elif args.cmd == "init":
        print("DBを初期化しました。ブラウザでアクセスすると初期設定ウィザードが開きます。")
    elif args.cmd == "create-admin":
        from worknote.core import hash_password
        pw = args.password or getpass.getpass("パスワード(8文字以上): ")
        from worknote.security import check_password_policy
        error = check_password_policy(pw, args.username)
        if error:
            sys.exit(error)
        m.User.create(username=args.username, name=args.name, role="admin", password_hash=hash_password(pw),
                      daily_required=False)
        print("作成しました")
    elif args.cmd == "list-packs":
        from worknote import packs
        for pk in packs.list_bundled():
            print(f"{pk['id']:15} {pk['name']}  — {'、'.join(pk['templates'])}")
    elif args.cmd == "install-pack":
        from worknote import packs
        if args.pack.endswith(".json"):
            with open(args.pack, encoding="utf-8-sig") as f:
                data = json.load(f)
        else:
            data = packs.load_bundled(args.pack)
        print(packs.install(data, None, with_sample=args.sample, replace=args.replace))
    elif args.cmd == "demo-reset":
        from worknote.demo import reset_demo
        info = reset_demo(days=args.days)
        print("デモデータを作成しました:", info)
    elif args.cmd == "daily":
        from worknote.tasks import run_daily
        print(run_daily(force=True))
    elif args.cmd == "digest":
        from worknote.tasks import send_digests
        day = dt.date.fromisoformat(args.date) if args.date else None
        print(f"{send_digests(day)}通送信しました")
    elif args.cmd == "migrate":
        from worknote import core
        print(f"{core.migrate(m.db)}件の列を追加しました")
    elif args.cmd == "remind":
        from worknote import services
        day = dt.date.fromisoformat(args.date) if args.date else _prev_workday()
        from worknote.tasks import mail_unsubmitted
        items = services.remind_unsubmitted(day)
        print(f"{day}: 未提出 {len(items)}件を通知しました（メール {mail_unsubmitted(items)}通）")
    elif args.cmd == "backup":
        from worknote import backup
        if args.keep < 1:
            sys.exit("--keep には1以上を指定してください")
        path = backup.create_backup(include_files=not args.no_files)
        backup.rotate(args.keep)
        print("作成:", path)
    elif args.cmd == "purge-photos":
        from worknote import storage
        print(f"{storage.purge_old_photos()}件の写真を削除しました")
    elif args.cmd == "reset-password":
        from worknote.core import hash_password
        u = m.User.get_or_none(m.User.username == args.username)
        if not u:
            sys.exit("ユーザーが見つかりません")
        pw = getpass.getpass("新しいパスワード(8文字以上): ")
        from worknote.security import check_password_policy
        error = check_password_policy(pw, u.username)
        if error:
            sys.exit(error)
        with m.db.atomic():
            u.password_hash = hash_password(pw)
            u.password_changed_at = m.now()
            u.failed_logins = 0
            u.locked_until = None
            u.save()
            m.Session.delete().where(m.Session.user == u).execute()
        print("変更しました")
    else:
        p.print_help()


def _prev_workday():
    from worknote.core import get_setting
    days = get_setting("unsubmitted_workdays") or [0, 1, 2, 3, 4]
    d = dt.date.today() - dt.timedelta(days=1)
    for _ in range(7):
        if d.weekday() in days:
            return d
        d -= dt.timedelta(days=1)
    return d


if __name__ == "__main__":
    main()
