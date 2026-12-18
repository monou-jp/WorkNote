#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""レンタルサーバ（CGI）用エントリ。パーミッション 755 で設置し、.htaccess で全リクエストをここへ。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# サブディレクトリ設置時は WORKNOTE_BASE_PATH を設定（例: /worknote）
# os.environ.setdefault("WORKNOTE_BASE_PATH", "/worknote")

from worknote import create_app  # noqa: E402
from worknote.config import Config  # noqa: E402

app = create_app()

# パスの決定：
#  - /index.cgi/reports のように直接呼ばれた場合は PATH_INFO をそのまま使う
#  - mod_rewrite で全リクエストを index.cgi に回している場合は REQUEST_URI から復元する
base = Config.BASE_PATH
path = os.environ.get("PATH_INFO", "")
if not path:
    uri = os.environ.get("REQUEST_URI", "/").split("?", 1)[0]
    try:
        from urllib.parse import unquote
        uri = unquote(uri)
    except Exception:
        pass
    path = uri[len(base):] if base and uri.startswith(base) else uri
    if path.endswith("index.cgi"):
        path = "/"
os.environ["PATH_INFO"] = path or "/"
os.environ["SCRIPT_NAME"] = base

import bottle  # noqa: E402

bottle.run(app, server="cgi", quiet=True)
