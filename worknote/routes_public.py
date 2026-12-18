"""顧客向け共有ページ（ログイン不要・期限付き）と PWA（オフライン対応）"""
import datetime as dt
import os

from bottle import abort, request, response

from .layout import layout_for
from . import models as m
from . import services
from .config import Config
from .core import audit, get_setting, notify
from .routes_reports import _send_attachment, _templates_for
from .web import STATIC_DIR, app, client_ip, go, json_out, login_required, render

class _LazyPDF:
    """PDF機能（ReportLab・フォント読込）は使うときだけ読み込む。CGIの起動を速くするため。"""
    def __getattr__(self, name):
        from . import pdf
        return getattr(pdf, name)


pdfmod = _LazyPDF()


def _link(token):
    link = m.ShareLink.get_or_none(m.ShareLink.token == token)
    if not link or link.revoked or link.expires_at < dt.datetime.now() or not link.report.template.customer_report:
        abort(404, "このリンクは無効か、有効期限が切れています。発行元にお問い合わせください。")
    return link


@app.get("/s/<token>")
def share_view(token):
    link = _link(token)
    r = link.report
    m.ShareLink.update(view_count=m.ShareLink.view_count + 1).where(m.ShareLink.id == link.id).execute()
    lay = layout_for(r.tversion, "customer")
    names = services.master_names()
    atts = services.visible_attachments(r)
    fields = services.customer_fields(r)
    master_visible = any(f["type"] == "master" and r.data.get(f["key"]) == r.master_item_id for f in fields)
    response.set_header("X-Robots-Tag", "noindex, nofollow")
    return render("share_view.html", link=link, r=r, schema={"fields": fields}, master_visible=master_visible, data=r.data or {},
                  lay=lay, names=names, atts=atts, user=None,
                  photos_ok=get_setting("share_allow_photos", True))


@app.post("/s/<token>/confirm")
def share_confirm(token):
    link = _link(token)
    name = request.forms.getunicode("name", "").strip()[:60]
    if not name:
        go(f"/s/{token}?err=name")
    with m.db.atomic():
        changed = (m.ShareLink.update(confirmed_at=m.now(), confirmed_name=name)
                   .where(m.ShareLink.id == link.id, m.ShareLink.confirmed_at.is_null(),
                          m.ShareLink.revoked == False, m.ShareLink.expires_at > m.now()).execute())
        if not changed:
            abort(409, "確認済みまたは無効なリンクです")
        r = link.report
        m.Report.update(customer_signed=True).where(m.Report.id == r.id).execute()
        audit(None, "share.confirm", f"report:{r.id}", {"name": name}, client_ip())
        notify(r.author, f"お客様（{name} 様）が「{r.title}」を確認しました", f"/reports/{r.id}")
    go(f"/s/{token}?ok=1")


@app.get("/s/<token>/pdf")
def share_pdf(token):
    link = _link(token)
    response.content_type = "application/pdf"
    response.set_header("Content-Disposition", f"inline; filename=report_{link.report.report_date:%Y%m%d}.pdf")
    return pdfmod.render(link.report, "customer")


@app.get("/s/<token>/files/<uid>")
def share_file(token, uid):
    link = _link(token)
    a = services.visible_attachments(link.report).get(uid)
    if not a:
        abort(404)
    return _send_attachment(a)


# ------------------------------------------------------------------ PWA
@app.get("/manifest.webmanifest")
def manifest():
    base = Config.BASE_PATH
    body = json_out({
        "name": f"WorkNote {get_setting('org_name') or ''}".strip(),
        "short_name": "WorkNote", "start_url": base + "/", "scope": base + "/", "display": "standalone",
        "background_color": "#ffffff", "theme_color": "#1d3557", "lang": "ja",
        "icons": [{"src": base + "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": base + "/static/icon-512.png", "sizes": "512x512", "type": "image/png"}],
    })
    response.content_type = "application/manifest+json"
    return body


@app.get("/sw.js")
def service_worker():
    """スコープをルートにするため / から配信"""
    with open(os.path.join(STATIC_DIR, "sw.js"), encoding="utf-8") as f:
        js = f.read().replace("__BASE__", Config.BASE_PATH).replace("__VERSION__", _asset_version())
    response.content_type = "application/javascript; charset=utf-8"
    response.set_header("Cache-Control", "no-cache")
    response.set_header("Service-Worker-Allowed", (Config.BASE_PATH or "") + "/")
    return js


def _asset_version():
    mt = 0
    for root, _, files in os.walk(STATIC_DIR):
        for fn in files:
            mt = max(mt, int(os.path.getmtime(os.path.join(root, fn))))
    from .web import __version__
    return f"{__version__}-{mt}"


@app.get("/offline")
def offline_page():
    return render("offline.html", user=None)


@app.get("/api/offline-manifest")
@login_required()
def offline_manifest(user):
    """オフラインで使えるようにキャッシュしておくページ一覧"""
    base = Config.BASE_PATH
    from .web import offline_key
    if not offline_key(user):
        return json_out({"urls": [], "offlineKey": ""})
    urls = [base + "/reports/new", base + "/outbox"]
    for t in _templates_for(user):
        urls.append(f"{base}/reports/new?template={t.id}")
    return json_out({"urls": urls, "offlineKey": offline_key(user)})


@app.get("/outbox")
@login_required()
def outbox(user):
    """端末内に保存された未送信の報告一覧（中身はブラウザのIndexedDB）"""
    return render("outbox.html")
