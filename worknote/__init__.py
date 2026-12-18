"""WorkNote — 日報・業務報告・作業実績管理システム（門王 OSS）"""


def create_app(db_url=None):
    from . import config
    cfg = config.load()
    if db_url:
        cfg.DATABASE_URL = db_url
    from . import core
    core.init_db(cfg.DATABASE_URL)
    from .web import app, env
    env.globals["R"] = cfg.BASE_PATH
    env.globals["demo"] = cfg.DEMO_MODE
    # ルート登録（import でデコレータが走る）
    from . import routes_admin, routes_main, routes_ops, routes_public, routes_reports, routes_team  # noqa: F401
    if not getattr(app, "_wn_plugins_loaded", False):
        if not cfg.DEMO_MODE:
            core.load_plugins(app)
        app._wn_plugins_loaded = True
    return app
