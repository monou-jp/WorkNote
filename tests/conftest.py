import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_tmp = tempfile.mkdtemp(prefix="wn-test-")
os.environ["WORKNOTE_INSTANCE"] = _tmp
for key in list(os.environ):
    if key.startswith("WORKNOTE_") and key != "WORKNOTE_INSTANCE":
        os.environ.pop(key)

from webtest import TestApp  # noqa: E402

from worknote import config  # noqa: E402

config.INSTANCE_DIR = _tmp
config.Config.PLUGIN_DIR = os.path.join(_tmp, "plugins")
config.Config.CUSTOM_TEMPLATE_DIR = os.path.join(_tmp, "custom_templates")
config.Config.UPLOAD_DIR = os.path.join(_tmp, "uploads")
config.Config.BACKUP_DIR = os.path.join(_tmp, "backups")

from worknote import create_app  # noqa: E402
from worknote import models as m  # noqa: E402


@pytest.fixture()
def app():
    application = create_app("sqlite:///" + os.path.join(_tmp, "test.db"))
    m.db.drop_tables(m.ALL_MODELS, safe=True)
    m.db.create_tables(m.ALL_MODELS)
    return TestApp(application)


def csrf_of(app):
    sess = m.Session.select().order_by(m.Session.id.desc()).first()
    return sess.csrf


@pytest.fixture()
def setup(app):
    """初期設定ウィザードを通して、一般パック＋清掃パックで開始"""
    r = app.post("/setup", {
        "org_name": "テスト株式会社", "admin_username": "admin", "admin_name": "管理 太郎",
        "admin_password": "Test-pass-2026", "departments": "工事部\nサービス部",
        "staff": "kato,加藤 健,工事部,報告者\nsato,佐藤 花子,工事部,報告者\nboss,篠山 一郎,工事部,承認者\nview,閲覧 次郎,サービス部,閲覧者",
        "staff_password": "Test-pass-2026", "packs": ["general", "cleaning"], "sample_masters": "1",
    })
    assert r.status_int == 302, r.text[-800:]
    m.User.update(must_change_password=False).execute()
    app.reset()
    return app


def login(app, username, password="Test-pass-2026"):
    app.reset()
    r = app.post("/login", {"username": username, "password": password})
    assert r.status_int == 302, r.text[:500]
    return csrf_of(app)


def api(app, path, body, csrf, status=200):
    return app.post_json(path, body, headers={"X-CSRF-Token": csrf}, status=status)
