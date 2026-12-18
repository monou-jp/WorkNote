"""PDF・顧客向けページの帳票レイアウト設定（PDFライブラリを読み込まずに使える軽量モジュール）"""

DEFAULT_LAYOUT = {
    "internal": {"title": "", "style": "standard", "photo_cols": 2, "show_approvals": True,
                 "show_comments": True},
    "customer": {"title": "作業完了報告書", "style": "standard", "photo_cols": 2,
                 "greeting": "下記のとおり作業を完了いたしましたのでご報告いたします。",
                 "show_signature": True},
}


def layout_for(tv, audience):
    base = dict(DEFAULT_LAYOUT[audience])
    base.update(((tv.pdf_layout or {}).get(audience)) or {})
    return base
