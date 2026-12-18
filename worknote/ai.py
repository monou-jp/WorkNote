"""AI支援（任意機能）。OpenAI互換 API（ローカルLLM: Ollama / LM Studio / vLLM 等、または外部API）。

- 管理者が有効化・接続先・送信範囲（項目の公開範囲・種類）を設定する
- 送信前に職員名・顧客名などマスタ名称を伏字（○○A 等）にし、応答で元に戻す
- AIが使えなくても全機能が成立する（呼び出し側はルールベースの結果にフォールバック）
"""
import json
import re
import urllib.error
import urllib.request

from . import forms
from . import models as m
from .core import get_setting


class AIError(Exception):
    pass


def enabled():
    c = get_setting("ai") or {}
    return bool(c.get("enabled") and c.get("endpoint") and c.get("model"))


class Masker:
    def __init__(self, active=True):
        self.active = active
        self.map = {}
        self.rev = {}
        if not active:
            return
        people = {u.name for u in m.User.select(m.User.name)}
        customers = {i.name for i in m.MasterItem.select(m.MasterItem.name).join(m.MasterType)
                     .where(m.MasterType.is_customer == True)}  # noqa
        # 長い名前から置換（部分一致の誤置換を防ぐ）
        for i, n in enumerate(sorted({n for n in people | customers if n and len(n) >= 2}, key=len, reverse=True)):
            tag = f"〔人物{i + 1}〕" if n in people else f"〔顧客{i + 1}〕"
            self.map[n] = tag
            self.rev[tag] = n
        # 苗字のみの表記にも対応（「山田さん」など）
        for u in m.User.select(m.User.name):
            parts = re.split(r"[\s　]", u.name)
            if len(parts) > 1 and len(parts[0]) >= 2 and parts[0] not in self.map:
                tag = f"〔姓{len(self.map) + 1}〕"
                self.map[parts[0]] = tag
                self.rev[tag] = parts[0]

    def mask(self, text):
        if not self.active:
            return text
        for k, v in self.map.items():
            text = text.replace(k, v)
        # 電話番号・メールアドレス
        text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "〔メール〕", text)
        text = re.sub(r"0\d{1,4}-\d{1,4}-\d{3,4}", "〔電話〕", text)
        return text

    def unmask(self, text):
        for k, v in self.rev.items():
            text = text.replace(k, v)
        return text


def report_text(report, masker):
    """送信範囲の設定に従って報告をテキスト化"""
    c = get_setting("ai")
    auds = set(c.get("send_audiences") or ["both", "internal"])
    types = set(c.get("send_field_types") or [])
    names = {i.id: i.name for i in m.MasterItem.select()}
    lines = [f"[{report.report_date:%m/%d} {report.template.name}]"]
    for f in forms.fields(report.tversion.schema):
        if f.get("audience", "both") not in auds or f["type"] not in types or f.get("restricted"):
            continue
        s = forms.display_value(f, (report.data or {}).get(f["key"]), names)
        if s:
            lines.append(f"{f['label']}: {s}")
    return masker.mask("\n".join(lines))


def chat(system, user_text, max_tokens=1200):
    c = get_setting("ai")
    if not enabled():
        raise AIError("AI機能が設定されていません")
    url = c["endpoint"].rstrip("/") + "/chat/completions"
    payload = {"model": c["model"], "temperature": 0.2, "max_tokens": max_tokens,
               "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_text}]}
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    if c.get("api_key"):
        req.add_header("Authorization", f"Bearer {c['api_key']}")
    try:
        with urllib.request.urlopen(req, timeout=int(c.get("timeout") or 60)) as res:
            out = json.loads(res.read().decode())
        return out["choices"][0]["message"]["content"].strip()
    except (urllib.error.URLError, KeyError, ValueError, TimeoutError) as e:
        raise AIError(f"AIサーバーに接続できませんでした：{e}")


SYS_SUMMARY = ("あなたは日本の中小企業の業務報告をまとめるアシスタントです。"
               "与えられた日報の内容だけを根拠に、事実を簡潔な箇条書きの日本語でまとめてください。"
               "推測や誇張はしないでください。〔〕で囲まれた伏字はそのまま残してください。")


def summarize_period(reports):
    masker = Masker(get_setting("ai").get("mask_names", True))
    text = "\n\n".join(report_text(r, masker) for r in reports)[:24000]
    if not text.strip():
        raise AIError("要約する日報がありません")
    out = chat(SYS_SUMMARY, "次の日報群から、(1)主な実施内容 (2)成果 (3)課題・申し送り をそれぞれ箇条書きでまとめてください。\n\n" + text)
    return masker.unmask(out)


def extract_issues(report):
    """報告から問題点・申し送り候補を抽出（JSON配列）"""
    masker = Masker(get_setting("ai").get("mask_names", True))
    text = report_text(report, masker)
    out = chat("業務報告から、上長や次の担当者に引き継ぐべき問題点・申し送り事項だけを抽出します。"
               "必ず JSON 配列のみで回答: [{\"title\": \"30字以内\", \"category\": \"安全|品質|設備|顧客|資材|その他\", "
               "\"priority\": \"high|normal|low\"}]。該当がなければ []。",
               text, max_tokens=600)
    mt = re.search(r"\[.*\]", out, re.S)
    try:
        items = json.loads(mt.group(0)) if mt else []
    except ValueError:
        items = []
    return [{"title": masker.unmask(str(i.get("title", "")))[:80], "category": str(i.get("category", ""))[:20],
             "priority": i.get("priority") if i.get("priority") in ("high", "normal", "low") else "normal"}
            for i in items if isinstance(i, dict) and i.get("title")]


def classify_issue(text):
    """問題点の分類（AIなしならキーワードで分類）"""
    if enabled():
        try:
            masker = Masker(get_setting("ai").get("mask_names", True))
            out = chat("問題点を次のいずれか1語で分類してください: 安全, 品質, 設備, 顧客, 資材, 人員, その他。分類名のみ回答。",
                       masker.mask(text), max_tokens=10)
            for c in ("安全", "品質", "設備", "顧客", "資材", "人員", "その他"):
                if c in out:
                    return c
        except AIError:
            pass
    return classify_rule(text)


RULES = [
    ("安全", ["けが", "怪我", "ヒヤリ", "転倒", "墜落", "危険", "事故", "安全"]),
    ("設備", ["故障", "異音", "停止", "修理", "設備", "機械", "漏れ", "破損"]),
    ("品質", ["不良", "品質", "クレーム", "やり直し", "手直し", "寸法"]),
    ("顧客", ["お客様", "顧客", "先方", "要望", "苦情"]),
    ("資材", ["資材", "在庫", "部品", "材料", "欠品", "不足"]),
    ("人員", ["人手", "欠勤", "応援", "人員", "体調"]),
]


def classify_rule(text):
    for cat, words in RULES:
        if any(w in text for w in words):
            return cat
    return "その他"
