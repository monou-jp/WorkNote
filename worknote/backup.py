"""バックアップ・リストア（SQLite + 添付ファイルを1つのzipに）
PostgreSQL 利用時は pg_dump を併用してください（添付ファイルはこのzipに含まれます）。"""
import datetime as dt
import os
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import PureWindowsPath

from . import models as m
from .config import INSTANCE_DIR, Config


def _sqlite_path():
    url = Config.DATABASE_URL
    return url[len("sqlite:///"):] if url.startswith("sqlite:///") else None


def create_backup(include_files=True, dest_dir=None):
    dest_dir = dest_dir or Config.BACKUP_DIR
    os.makedirs(dest_dir, exist_ok=True)
    name = f"worknote-backup-{dt.datetime.now():%Y%m%d-%H%M%S-%f}.zip"
    path = os.path.join(dest_dir, name)
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as z:
        db_path = _sqlite_path()
        if db_path:
            # オンラインバックアップAPI（稼働中でも整合性を保ってコピー）
            with tempfile.TemporaryDirectory() as td:
                tmp = os.path.join(td, "worknote.db")
                src = sqlite3.connect(db_path)
                dst = sqlite3.connect(tmp)
                with dst:
                    src.backup(dst)
                dst.close()
                src.close()
                z.write(tmp, "worknote.db")
        for extra in ("config.py", "secret.key"):
            p = os.path.join(INSTANCE_DIR, extra)
            if os.path.exists(p):
                z.write(p, extra)
        if include_files and os.path.isdir(Config.UPLOAD_DIR):
            z.writestr("uploads/", b"")
            for root, _, files in os.walk(Config.UPLOAD_DIR):
                for fn in files:
                    full = os.path.join(root, fn)
                    z.write(full, os.path.join("uploads", os.path.relpath(full, Config.UPLOAD_DIR)))
        z.writestr("BACKUP_INFO.txt", f"WorkNote backup\ncreated: {dt.datetime.now().isoformat()}\n"
                                      f"db: {'sqlite' if db_path else 'external (use pg_dump)'}\n")
    return path


def list_backups():
    d = Config.BACKUP_DIR
    if not os.path.isdir(d):
        return []
    out = []
    for fn in sorted(os.listdir(d), reverse=True):
        if fn.startswith("worknote-backup-") and fn.endswith(".zip"):
            p = os.path.join(d, fn)
            out.append({"name": fn, "size": os.path.getsize(p),
                        "mtime": dt.datetime.fromtimestamp(os.path.getmtime(p))})
    return out


def rotate(keep=14):
    if keep < 1:
        raise ValueError("少なくとも1世代を残してください")
    for b in list_backups()[keep:]:
        os.remove(os.path.join(Config.BACKUP_DIR, b["name"]))


def restore(zip_path):
    """リストア。現在のDB・添付は *.before-restore として退避してから置き換える。"""
    db_path = _sqlite_path()
    stamp = dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        for name in names:
            if name.startswith("uploads/") and name != "uploads/":
                rel = name[len("uploads/"):]
                if ("\\" in rel or ":" in rel or PureWindowsPath(rel).anchor
                        or any(p in (".", "..", "") or p.endswith((" ", ".")) for p in rel.rstrip("/").split("/"))):
                    raise ValueError("バックアップの添付パスが不正です")
        if z.testzip() is not None:
            raise ValueError("バックアップが破損しています")
        if "worknote.db" not in names and db_path:
            raise ValueError("バックアップにデータベースが含まれていません")
        try:
            m.db.close()
        except Exception:
            pass
        if db_path and "worknote.db" in names:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(db_path + suffix):
                    shutil.move(db_path + suffix, f"{db_path}{suffix}.before-restore-{stamp}")
            with z.open("worknote.db") as src, open(db_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
        if any(n.startswith("uploads/") for n in names):
            if os.path.isdir(Config.UPLOAD_DIR):
                shutil.move(Config.UPLOAD_DIR, f"{Config.UPLOAD_DIR}.before-restore-{stamp}")
            os.makedirs(Config.UPLOAD_DIR, exist_ok=True)
            for n in names:
                if n.startswith("uploads/") and not n.endswith("/"):
                    rel = n[len("uploads/"):]
                    out = os.path.join(Config.UPLOAD_DIR, rel)
                    os.makedirs(os.path.dirname(out), exist_ok=True)
                    with z.open(n) as src, open(out, "wb") as dst:
                        shutil.copyfileobj(src, dst)
    return True
