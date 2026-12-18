"""添付ファイル・写真の保存（Exif除去・縮小）"""
import base64
import datetime as dt
import io
import os
import re
import uuid as uuidlib

from . import models as m
from .config import Config
from .core import get_setting

try:
    from PIL import Image, ImageOps
except ImportError:  # Pillow がない環境でも動く（縮小・Exif除去はしない）
    Image = None

ALLOWED_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".pdf", ".xlsx", ".xls", ".docx",
               ".doc", ".csv", ".txt", ".zip", ".pptx", ".dxf", ".jww"}
IMAGE_MIME = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def _safe_name(name):
    name = os.path.basename(name or "file")
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", name)
    return name[:120] or "file"


def process_image(raw, mime):
    """縮小＋Exif（位置情報など）除去。向きは Exif に従って補正してから除去。"""
    if Image is None:
        raise ValueError("画像の処理にはPillowが必要です")
    try:
        img = Image.open(io.BytesIO(raw))
        if img.format not in ("JPEG", "PNG", "GIF", "WEBP") or img.width * img.height > 40_000_000:
            raise ValueError("未対応の画像形式またはサイズです")
        mime = Image.MIME[img.format]
        img = ImageOps.exif_transpose(img)
        maxpx = int(get_setting("photo_max_px") or 1600)
        resized = max(img.size) > maxpx
        if resized:
            img.thumbnail((maxpx, maxpx))
        strip = get_setting("strip_exif")
        if not strip and mime == "image/jpeg" and not resized:
            return raw, mime
        img.info.clear()
        out = io.BytesIO()
        if img.mode in ("RGBA", "P", "LA"):
            if mime == "image/png":
                img.save(out, "PNG", optimize=True)
                return out.getvalue(), "image/png"
            img = img.convert("RGB")
        img.convert("RGB").save(out, "JPEG", quality=85, optimize=True)   # Exifは引き継がない
        return out.getvalue(), "image/jpeg"
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("画像を読み込めません。JPEG・PNG・GIF・WebPを使用してください") from exc


def save_bytes(raw, filename, mime, user, kind="file", field_key="", caption="", report=None):
    ext = os.path.splitext(filename)[1].lower()
    if kind not in ("signature", "photo", "file"):
        raise ValueError("添付の種類が不正です")
    if ext and ext not in ALLOWED_EXT:
        raise ValueError(f"この形式のファイルは添付できません（{ext}）")
    if len(raw) > Config.MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError(f"ファイルが大きすぎます（上限 {Config.MAX_UPLOAD_MB}MB）")
    if kind in ("photo", "signature") or mime in IMAGE_MIME or ext in (".jpg", ".jpeg", ".gif", ".png", ".webp", ".heic"):
        raw, mime = process_image(raw, mime)
        if mime == "image/jpeg" and not filename.lower().endswith((".jpg", ".jpeg")):
            filename = os.path.splitext(filename)[0] + ".jpg"
    else:
        mime = "application/octet-stream"
    uid = uuidlib.uuid4().hex
    sub = dt.date.today().strftime("%Y%m")
    os.makedirs(os.path.join(Config.UPLOAD_DIR, sub), exist_ok=True)
    stored = f"{sub}/{uid}{os.path.splitext(filename)[1].lower() or '.bin'}"
    with open(os.path.join(Config.UPLOAD_DIR, stored), "wb") as f:
        f.write(raw)
    return m.Attachment.create(
        uuid=uid, report=report, field_key=field_key, kind=kind, filename=_safe_name(filename),
        stored=stored, mime=mime, size=len(raw), caption=caption[:200], uploaded_by=user)


DATAURL_RE = re.compile(r"^data:([\w/+.-]+);base64,(.*)$", re.S)


def save_dataurl(dataurl, filename, user, kind="photo", field_key="", caption=""):
    mt = DATAURL_RE.match(dataurl or "")
    if not mt:
        raise ValueError("画像データが不正です")
    raw = base64.b64decode(mt.group(2), validate=True)
    return save_bytes(raw, filename, mt.group(1), user, kind=kind, field_key=field_key, caption=caption)


def path_of(att):
    return os.path.join(Config.UPLOAD_DIR, att.stored)


def delete_file(att):
    try:
        os.remove(path_of(att))
    except OSError:
        pass


def purge_old_photos(days=None):
    """保存期間を過ぎた写真を削除（報告本文は残す）"""
    days = days if days is not None else int(get_setting("photo_retention_days") or 0)
    if days <= 0:
        return 0
    limit = dt.datetime.now() - dt.timedelta(days=days)
    q = m.Attachment.select().where(m.Attachment.kind == "photo", m.Attachment.created_at < limit)
    n = 0
    for a in q:
        delete_file(a)
        a.delete_instance()
        n += 1
    return n
