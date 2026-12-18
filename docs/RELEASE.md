# 公開担当者のチェックリスト

## 初回公開前

- [ ] 門王（monou.jp）が WorkNote 本体を AGPL-3.0-or-later と有償の独自ライセンスの双方で提供できることを確認します。過去の共同開発者・外注先・勤務先との契約も対象です。過去に MIT 等で配布済みのコピーがあれば、その時点の条件と著作権表示を確認します。
- [ ] [CLA](../CLA.md) と有償契約書について、許諾先の正式名、許諾範囲、既存の第三者素材の扱いを専門家と確認します。README の案内は有償契約書を兼ねません。
- [ ] [第三者表示](../THIRD_PARTY_NOTICES.md) の出典とライセンスを確認します。新しい素材やライブラリを加えるたびに見直します。
- [ ] `main` に [PR テンプレート](../.github/PULL_REQUEST_TEMPLATE.md) とワークフローを含めます。GitHub で Actions を有効にし、テストと `consent` を[必須のステータスチェック](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)に指定します。PR 本文のチェックは代理編集も可能です。マージ担当者は [貢献ガイド](../CONTRIBUTING.md) に従い、同意の記録も確認します。
- [ ] GitHub の非公開脆弱性報告を有効にし、[連絡先](../SECURITY.md) と問い合わせフォームを確認します。依存関係のアラートと秘密情報の検出・プッシュ保護も有効にしてください。

## リリースごと

1. 変更履歴と `worknote/web.py` のバージョンを照合します。リリースするコードのコミットを特定し、運用中のソースリンクがその版を指すことを確認します。
2. `git status --short --ignored`、`git diff --cached --stat`、`git ls-files` で内容を確認します。`.gitignore` は追跡済みファイルや過去のコミットには効きません。秘密情報、組織固有の帳票、サンプル内の実データ、設定、DB、添付、バックアップを含めないでください。
3. クリーンなチェックアウトで [テスト](../CONTRIBUTING.md) を実行します。`python -m pip install pip-audit`、`python -m pip_audit -r requirements.txt` で Python 依存を点検し、フロントエンドの同梱物は配布元のセキュリティ情報を別途確認します。
4. 空のデータディレクトリで初期設定、報告の保存・提出・承認、顧客用の表示、権限別の操作、バックアップと復元を試します。更新時は旧版データのコピーでも移行を確認します。
5. Git 管理対象だけで配布物を作ります。例として `git archive --format=zip --prefix=WorkNote/ -o WorkNote-source.zip HEAD` を使えます。展開先で README の手順を再現してください。
