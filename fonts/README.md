# PDF用フォント

- `NotoSansJP-Regular.ttf` — Noto Sans JP（SIL Open Font License 1.1 / © 2014–2021 Adobe）。PDFに埋め込み（使用文字のみのサブセット）。
  [OFL 全文・著作権表示](../licenses/NotoSansJP.txt)

別のフォントを使う場合は TrueType（.ttf / TrueType アウトラインの .ttc）をこのフォルダに置き、
`instance/config.py` に `PDF_FONT = "/path/to/font.ttf"` を書いてください。
フォントが見つからない場合は、閲覧側のPDFソフトに日本語フォントを任せる方式（埋め込みなし）になります。
