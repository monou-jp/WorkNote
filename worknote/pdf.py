"""PDF出力（社内用・顧客用）。外部フォント不要の ReportLab 内蔵CIDフォントを使用。

帳票レイアウト（TemplateVersion.pdf_layout）:
{
  "internal": {"title": "作業日報", "style": "standard", "photo_cols": 2,
               "show_approvals": true, "show_comments": true},
  "customer": {"title": "作業完了報告書", "style": "standard", "photo_cols": 2,
               "greeting": "下記のとおり作業を完了いたしましたのでご報告いたします。",
               "show_signature": true}
}
style: "standard"（通常）/ "photo_ledger"（写真台帳: 1ページ3枚・写真ごとに説明欄）
"""
import hashlib
import sys

if sys.version_info < (3, 9):
    # ReportLab 4.x は md5(usedforsecurity=False) を使うが、Python 3.8 の標準 hashlib は未対応のため吸収する
    _orig_md5 = hashlib.md5

    def _md5(*args, **kwargs):
        kwargs.pop("usedforsecurity", None)
        return _orig_md5(*args, **kwargs)

    hashlib.md5 = _md5

import io
import os

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import (
    Image as RLImage, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
    TableStyle,
)

from . import forms
from . import models as m
from .core import get_setting, hooks
from .storage import path_of

def _register_font():
    """日本語フォントを埋め込む（閲覧環境に依存しない）。見つからなければ内蔵CIDフォント（埋め込みなし）。"""
    from reportlab.pdfbase.ttfonts import TTFont
    from .config import BASE_DIR, Config
    cands = [getattr(Config, "PDF_FONT", "")]
    fdir = os.path.join(BASE_DIR, "fonts")
    if os.path.isdir(fdir):
        cands += [os.path.join(fdir, f) for f in sorted(os.listdir(fdir)) if f.lower().endswith((".ttf", ".ttc"))]
    cands += ["/usr/share/fonts/opentype/ipaexfont-gothic/ipaexg.ttf", "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
              "C:/Windows/Fonts/msgothic.ttc", "C:/Windows/Fonts/meiryo.ttc"]
    for p in cands:
        if p and os.path.exists(p):
            try:
                pdfmetrics.registerFont(TTFont("WNJapanese", p, subfontIndex=0))
                return "WNJapanese"
            except Exception:
                continue
    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiKakuGo-W5"))
    return "HeiseiKakuGo-W5"


FONT = _register_font()

S_TITLE = ParagraphStyle("t", fontName=FONT, fontSize=16, leading=22, alignment=TA_CENTER, spaceAfter=4 * mm)
S_BODY = ParagraphStyle("b", fontName=FONT, fontSize=9.5, leading=14)
S_SMALL = ParagraphStyle("s", fontName=FONT, fontSize=8, leading=11, textColor=colors.HexColor("#555555"))
S_LABEL = ParagraphStyle("l", fontName=FONT, fontSize=9, leading=13, textColor=colors.HexColor("#333333"))
S_RIGHT = ParagraphStyle("r", fontName=FONT, fontSize=9, leading=13, alignment=TA_RIGHT)
S_H = ParagraphStyle("h", fontName=FONT, fontSize=11, leading=15, spaceBefore=3 * mm, spaceAfter=1.5 * mm,
                     textColor=colors.HexColor("#1d3557"))

from .layout import DEFAULT_LAYOUT, layout_for  # noqa: E402,F401


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>"))


def _img(att, max_w, max_h):
    p = path_of(att)
    if not os.path.exists(p):
        return Paragraph("（画像なし）", S_SMALL)
    try:
        from reportlab.lib.utils import ImageReader
        ir = ImageReader(p)
        w, h = ir.getSize()
        r = min(max_w / w, max_h / h)
        return RLImage(p, w * r, h * r)
    except Exception:
        return Paragraph("（画像を読み込めません）", S_SMALL)


def _grid(rows, widths):
    t = Table(rows, colWidths=widths)
    t.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#999999")),
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return t


def build_story(report, audience="internal", show_restricted=True):
    tv = report.tversion
    schema = tv.schema
    data = report.data or {}
    lay = layout_for(tv, audience)
    W = A4[0] - 30 * mm
    org = get_setting("org_name") or ""
    from .services import customer_fields, visible_attachments
    atts = visible_attachments(report) if audience == "customer" else {a.uuid: a for a in report.attachments}
    masters = {i.id: i.name for i in m.MasterItem.select()}
    story = []

    title = lay.get("title") or report.template.name
    story.append(Paragraph(esc(title), S_TITLE))

    if audience == "customer":
        cust = None
        for f in customer_fields(report):
            if f["type"] == "master" and data.get(f["key"]):
                it = m.MasterItem.get_or_none(m.MasterItem.id == data[f["key"]])
                if it and it.type.is_customer:
                    cust = it
                    break
        head = []
        if cust:
            head.append([Paragraph(esc(cust.name) + "　御中", ParagraphStyle(
                "c", fontName=FONT, fontSize=12, leading=16)),
                Paragraph(f"報告日：{report.report_date:%Y年%m月%d日}", S_RIGHT)])
        else:
            head.append(["", Paragraph(f"報告日：{report.report_date:%Y年%m月%d日}", S_RIGHT)])
        info = get_setting("pdf_company_info") or org
        head.append(["", Paragraph(esc(info), S_RIGHT)])
        t = Table(head, colWidths=[W * 0.55, W * 0.45])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story += [t, Spacer(1, 3 * mm)]
        if lay.get("greeting"):
            story += [Paragraph(esc(lay["greeting"]), S_BODY), Spacer(1, 3 * mm)]
    else:
        meta = [
            [Paragraph("報告日", S_LABEL), Paragraph(f"{report.report_date:%Y年%m月%d日}", S_BODY),
             Paragraph("状態", S_LABEL), Paragraph(report.status_label, S_BODY)],
            [Paragraph("報告者", S_LABEL), Paragraph(esc(report.author.name), S_BODY),
             Paragraph("部署", S_LABEL), Paragraph(esc(report.department.name if report.department else ""), S_BODY)],
        ]
        if report.work_minutes:
            meta.append([Paragraph("作業時間", S_LABEL),
                         Paragraph(f"{report.work_minutes // 60}時間{report.work_minutes % 60:02d}分", S_BODY),
                         Paragraph("No.", S_LABEL), Paragraph(str(report.id), S_BODY)])
        t = Table(meta, colWidths=[W * 0.14, W * 0.36, W * 0.14, W * 0.36])
        t.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#999999")),
            ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef2f7")),
            ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef2f7")),
        ]))
        story += [t, Spacer(1, 3 * mm)]

    rows = []
    photos, sigs = [], []
    for f in forms.fields(schema):
        if not forms.audience_ok(f, audience) or not forms.is_visible(f, data):
            continue
        if f.get("restricted") and (audience == "customer" or not show_restricted):
            continue
        t, v = f["type"], data.get(f["key"])
        if t == "heading":
            if rows:
                story.append(_grid(rows, [W * 0.25, W * 0.75]))
                rows = []
            story.append(Paragraph(esc(f["label"]), S_H))
            continue
        if t == "photo":
            for uid in v or []:
                a = atts.get(uid)
                if a and (audience != "customer" or a.customer_visible):
                    photos.append((f["label"], a))
            continue
        if t == "signature":
            if v and atts.get(v):
                sigs.append((f["label"], atts[v]))
            continue
        if t == "checklist" and v:
            if rows:
                story.append(_grid(rows, [W * 0.25, W * 0.75]))
                rows = []
            story.append(Paragraph(esc(f["label"]), S_H))
            crow = [[Paragraph("項目", S_LABEL), Paragraph("結果", S_LABEL), Paragraph("備考", S_LABEL)]]
            for item, x in v.items():
                crow.append([Paragraph(esc(item), S_BODY),
                             Paragraph(esc(forms.CHECK_VALUES.get(x.get("v", ""), x.get("v", ""))), S_BODY),
                             Paragraph(esc(x.get("note", "")), S_BODY)])
            ct = Table(crow, colWidths=[W * 0.5, W * 0.12, W * 0.38], repeatRows=1)
            ct.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#999999")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7")),
                ("ALIGN", (1, 1), (1, -1), "CENTER")]))
            story.append(ct)
            continue
        if t == "table" and v:
            if rows:
                story.append(_grid(rows, [W * 0.25, W * 0.75]))
                rows = []
            story.append(Paragraph(esc(f["label"]), S_H))
            cols = f.get("columns", [])
            trow = [[Paragraph(esc(c["label"]), S_LABEL) for c in cols]]
            for r in v:
                trow.append([Paragraph(esc(r.get(c["key"], "")), S_BODY) for c in cols])
            tt = Table(trow, colWidths=[W / len(cols)] * len(cols), repeatRows=1)
            tt.setStyle(TableStyle([
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#999999")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef2f7"))]))
            story.append(tt)
            continue
        if t == "file":
            names = [atts[u].filename for u in (v or []) if u in atts]
            s = "、".join(names)
        else:
            s = forms.display_value(f, v, masters)
        if s == "" and audience == "customer":
            continue
        rows.append([Paragraph(esc(f["label"]), S_LABEL), Paragraph(esc(s), S_BODY)])
    if rows:
        story.append(_grid(rows, [W * 0.25, W * 0.75]))

    # 写真
    if photos:
        style = lay.get("style", "standard")
        if style == "photo_ledger":
            story.append(PageBreak())
            story.append(Paragraph("写真台帳", S_H))
            for i, (label, a) in enumerate(photos):
                cap = a.caption or label
                cell = [[_img(a, W * 0.58, 70 * mm),
                         Paragraph(f"No.{i + 1}<br/>{esc(cap)}<br/><br/>{esc(report.title)}<br/>"
                                   f"{report.report_date:%Y/%m/%d}", S_BODY)]]
                pt = Table(cell, colWidths=[W * 0.62, W * 0.38], rowHeights=[75 * mm])
                pt.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                        ("ALIGN", (0, 0), (0, 0), "CENTER")]))
                story.append(pt)
                if i % 3 == 2 and i != len(photos) - 1:
                    story.append(PageBreak())
        else:
            story.append(Paragraph("写真", S_H))
            cols = max(1, min(3, int(lay.get("photo_cols") or 2)))
            cw = W / cols
            cells, row = [], []
            for label, a in photos:
                row.append([_img(a, cw - 6 * mm, 60 * mm), Paragraph(esc(a.caption or label), S_SMALL)])
                if len(row) == cols:
                    cells.append(row)
                    row = []
            if row:
                cells.append(row + [""] * (cols - len(row)))
            pt = Table(cells, colWidths=[cw] * cols)
            pt.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
            story.append(pt)

    # 署名
    if sigs and (audience == "internal" or lay.get("show_signature", True)):
        story.append(Spacer(1, 4 * mm))
        srows = [[Paragraph(esc(lbl), S_LABEL), _img(a, 60 * mm, 22 * mm)] for lbl, a in sigs]
        st = Table(srows, colWidths=[W * 0.3, 70 * mm], hAlign="RIGHT")
        st.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                                ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
        story.append(KeepTogether(st))

    # 顧客確認（リンクで確認された場合）
    if audience == "customer":
        link = (m.ShareLink.select().where(m.ShareLink.report == report, m.ShareLink.confirmed_at.is_null(False))
                .order_by(m.ShareLink.confirmed_at.desc()).first())
        if link:
            story.append(Spacer(1, 3 * mm))
            story.append(Paragraph(f"お客様確認：{esc(link.confirmed_name)} 様（{link.confirmed_at:%Y/%m/%d %H:%M} オンライン確認）",
                                   S_SMALL))
        footer = get_setting("customer_footer") or ""
        if footer:
            story += [Spacer(1, 4 * mm), Paragraph(esc(footer), S_SMALL)]

    # 社内：承認欄・コメント
    if audience == "internal":
        if lay.get("show_approvals", True):
            appr = [a for a in report.approvals.order_by(m.Approval.created_at) if a.action in ("approve", "reject", "submit")]
            if appr:
                story.append(Paragraph("承認履歴", S_H))
                arows = [[Paragraph(esc(a.step_name), S_LABEL),
                          Paragraph(esc(a.user.name if a.user else ""), S_BODY),
                          Paragraph({"approve": "承認", "reject": "差し戻し", "submit": "提出"}[a.action], S_BODY),
                          Paragraph(f"{a.created_at:%Y/%m/%d %H:%M}", S_BODY),
                          Paragraph(esc(a.comment), S_BODY)] for a in appr]
                at = Table(arows, colWidths=[W * 0.14, W * 0.16, W * 0.12, W * 0.2, W * 0.38])
                at.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.4, colors.grey)]))
                story.append(at)
        if lay.get("show_comments", True):
            cms = list(report.comments.order_by(m.Comment.created_at))
            if cms:
                story.append(Paragraph("コメント", S_H))
                for c in cms:
                    story.append(Paragraph(f"{esc(c.user.name if c.user else '')}（{c.created_at:%m/%d %H:%M}）：{esc(c.body)}", S_BODY))

    for extra in hooks.fire("pdf_extra", report=report, audience=audience, story=story):
        if extra:
            story += list(extra)
    return story


def render(report, audience="internal", show_restricted=True):
    buf = io.BytesIO()
    org = get_setting("org_name") or ""

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 7.5)
        canvas.setFillColor(colors.HexColor("#777777"))
        canvas.drawString(15 * mm, 10 * mm, f"{org}" + (f"　No.{report.id}" if audience == "internal" else ""))
        canvas.drawRightString(A4[0] - 15 * mm, 10 * mm, f"{doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=16 * mm,
                            title=report.title, author=org)
    doc.build(build_story(report, audience, show_restricted), onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()


def render_many(reports, audience="internal", viewer=None):
    """複数報告をまとめて1つのPDFに（検索結果の一括出力）"""
    buf = io.BytesIO()
    story = []
    for i, r in enumerate(reports):
        if i:
            story.append(PageBreak())
        from .services import can_see_restricted
        story += build_story(r, audience, viewer is None or can_see_restricted(viewer, r))
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=16 * mm)
    doc.build(story or [Paragraph("対象がありません", S_BODY)])
    return buf.getvalue()
