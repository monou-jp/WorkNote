"""WSGI エントリ（gunicorn / waitress / mod_wsgi 用）
  例) waitress-serve --listen=0.0.0.0:8080 wsgi:application
      gunicorn -w 4 -b 0.0.0.0:8080 wsgi:application
"""
from worknote import create_app

application = create_app()
