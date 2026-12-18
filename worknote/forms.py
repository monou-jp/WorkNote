"""帳票テンプレート（項目定義）のエンジン。

項目定義（schema["fields"] の1要素）:
  key        : 半角英数の項目キー（版をまたいで同じ意味なら同じキーにする）
  label      : 表示名
  type       : FIELD_TYPES のいずれか
  required   : 必須
  help / placeholder / unit
  options    : select / multiselect の選択肢（文字列リスト）
  items      : checklist の点検項目（文字列リスト）
  columns    : table の列 [{key,label,type(text/number/select),options}]
  master     : master 型の参照先 MasterType.key
  default    : 初期値。"today" "now" "me" 等のトークン可
  carry      : true なら前回報告の値を初期値に引き継ぐ
  show_if    : {"field": key, "op": "eq|ne|in|filled|empty", "value": ...}
  audience   : "both"（既定）| "internal"（社内のみ）| "customer"（顧客向けのみ）
  min / max / pattern : 入力値検証
  count_work : duration で作業時間合計に含めるか（既定 true）
  width      : "full" | "half"
  primary    : master 型で、報告の主集計軸にする
  restricted : 閲覧制限（本人・承認者・管理者だけが見られる。部署の報告は同じ部署の人も）
  carry_from : 前回の報告の別項目の値を初期値にする（例: 今日の予定 ← 前日の「明日の予定」）
  agg        : number 型の集計方法 "sum"（既定）/ "avg" / "max" / "last"
  title      : text 型で、件名に含める
  issue      : textarea 型で、記入があれば申し送りに自動登録
  show_if の op: eq / ne / in / filled / empty / gt / lt
"""
import datetime as dt
import re

FIELD_TYPES = {
    "heading": "見出し（区切り）",
    "text": "短文",
    "textarea": "長文",
    "number": "数値",
    "date": "日付",
    "time": "時刻",
    "duration": "作業時間（開始/終了から自動計算）",
    "select": "選択（単一）",
    "multiselect": "選択（複数）",
    "checklist": "チェックリスト",
    "photo": "写真（複数・注釈可）",
    "file": "添付ファイル",
    "signature": "署名",
    "table": "表（明細行）",
    "master": "マスタ参照",
    "location": "位置情報",
}

AUDIENCES = {"both": "社内・顧客", "internal": "社内のみ", "customer": "顧客向けのみ"}
CHECK_VALUES = {"ok": "良", "ng": "否", "na": "－", "": ""}

KEY_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,40}$")


class SchemaError(ValueError):
    pass


def validate_schema(schema):
    """管理画面で保存される前の構造チェック。問題があれば SchemaError。"""
    if not isinstance(schema, dict) or not isinstance(schema.get("fields"), list):
        raise SchemaError("fields がありません")
    keys = set()
    for i, f in enumerate(schema["fields"]):
        n = i + 1
        if f.get("type") not in FIELD_TYPES:
            raise SchemaError(f"{n}行目: 種類が不正です（{f.get('type')}）")
        if not f.get("label"):
            raise SchemaError(f"{n}行目: 表示名がありません")
        k = f.get("key", "")
        if not KEY_RE.match(k or ""):
            raise SchemaError(f"{n}行目: キーは半角英字で始まる英数字・_ にしてください（{k}）")
        if k in keys:
            raise SchemaError(f"{n}行目: キー {k} が重複しています")
        keys.add(k)
        if f["type"] in ("select", "multiselect") and not f.get("options"):
            raise SchemaError(f"{n}行目: 選択肢を入力してください")
        if f["type"] == "checklist" and not f.get("items"):
            raise SchemaError(f"{n}行目: チェック項目を入力してください")
        if f["type"] == "table" and not f.get("columns"):
            raise SchemaError(f"{n}行目: 表の列を入力してください")
        if f["type"] == "master" and not f.get("master"):
            raise SchemaError(f"{n}行目: 参照するマスタを選んでください")
    for f in schema["fields"]:
        cond = f.get("show_if")
        if cond and cond.get("field") and cond["field"] not in keys:
            raise SchemaError(f"{f['label']}: 表示条件の項目 {cond['field']} がありません")
    return True


def clean_schema(schema):
    """保存前の正規化（空の設定値を落とす）。版の比較にも使う。"""
    out = []
    for f in (schema or {}).get("fields", []):
        g = {}
        for k, v in f.items():
            if k.startswith("_") or v is False or v in (None, "", [], {}):
                continue
            if k == "audience" and v == "both":
                continue
            g[k] = v
        if f.get("count_work") is False:
            g["count_work"] = False
        if g.get("show_if") and not g["show_if"].get("field"):
            g.pop("show_if")
        out.append(g)
    return {"fields": out}


def fields(schema):
    return (schema or {}).get("fields", [])


def is_visible(field, data):
    cond = field.get("show_if")
    if not cond or not cond.get("field"):
        return True
    v = data.get(cond["field"])
    op = cond.get("op", "eq")
    target = cond.get("value")
    if op == "filled":
        return v not in (None, "", [], {})
    if op == "empty":
        return v in (None, "", [], {})
    if op in ("gt", "lt"):
        try:
            a, b = float(v), float(target)
        except (TypeError, ValueError):
            return False
        return a > b if op == "gt" else a < b
    if isinstance(v, list):
        hit = (target in v) if not isinstance(target, list) else bool(set(v) & set(target))
    elif op == "in" and isinstance(target, list):
        hit = str(v) in [str(t) for t in target]
    else:
        hit = str(v if v is not None else "") == str(target if target is not None else "")
    return not hit if op == "ne" else hit


def audience_ok(field, audience):
    a = field.get("audience", "both")
    if audience == "all":
        return True
    if audience == "customer":
        return a in ("both", "customer")
    return a in ("both", "internal")


def calc_minutes(start, end, brk=0):
    try:
        sh, sm = map(int, start.split(":"))
        eh, em = map(int, end.split(":"))
    except (ValueError, AttributeError):
        return 0
    mins = (eh * 60 + em) - (sh * 60 + sm)
    if mins < 0:          # 日付またぎ（夜勤）
        mins += 24 * 60
    return max(0, mins - int(brk or 0))


def normalize(schema, raw):
    """送信値を項目定義に沿って整える（型変換・時間計算）。"""
    data = {}
    for f in fields(schema):
        t, k = f["type"], f["key"]
        if t == "heading":
            continue
        v = raw.get(k)
        if t == "number":
            if v in (None, ""):
                v = None
            else:
                try:
                    v = float(v)
                    if v.is_integer():
                        v = int(v)
                except (TypeError, ValueError):
                    v = str(v)
        elif t == "duration":
            v = v if isinstance(v, dict) else {}
            s, e = str(v.get("start") or "").strip(), str(v.get("end") or "").strip()
            try:
                brk = int(v.get("break") or 0)
            except (ValueError, TypeError, OverflowError):
                brk = 0
            v = {"start": s, "end": e, "break": brk,
                 "minutes": calc_minutes(s, e, brk) if s and e else 0}
        elif t in ("multiselect", "photo", "file"):
            if v in (None, ""):
                v = []
            elif not isinstance(v, list):
                v = [v]
        elif t == "checklist":
            v = v if isinstance(v, dict) else {}
            v = {item: {"v": (v.get(item) or {}).get("v", "") if isinstance(v.get(item), dict) else (v.get(item) or ""),
                        "note": (v.get(item) or {}).get("note", "") if isinstance(v.get(item), dict) else ""}
                 for item in f.get("items", [])}
        elif t == "table":
            rows = v if isinstance(v, list) else []
            cols = [c["key"] for c in f.get("columns", [])]
            v = [{c: (r.get(c, "") if isinstance(r, dict) else "") for c in cols} for r in rows]
            v = [r for r in v if any(str(x).strip() for x in r.values())]
        elif t == "master":
            try:
                v = int(v) if v not in (None, "") else None
            except (TypeError, ValueError):
                v = None
        elif t == "location":
            v = v if isinstance(v, dict) and v.get("lat") else None
        else:
            v = "" if v is None else str(v).strip()
        data[k] = v
    return data


def validate(schema, data, final=True):
    """提出時の入力値検証。下書き保存（final=False）では必須チェックを省く。"""
    errors = {}
    for f in fields(schema):
        t, k = f["type"], f["key"]
        if t == "heading" or not is_visible(f, data):
            continue
        v = data.get(k)
        empty = v in (None, "", [], {}) or (t == "duration" and not (v or {}).get("start")) \
            or (t == "checklist" and not any(x.get("v") for x in (v or {}).values()))
        if final and f.get("required") and empty:
            errors[k] = "必須項目です"
            continue
        if empty:
            continue
        if t == "number":
            if not isinstance(v, (int, float)):
                errors[k] = "数値を入力してください"
                continue
            if f.get("min") not in (None, "") and v < float(f["min"]):
                errors[k] = f"{f['min']}以上で入力してください"
            if f.get("max") not in (None, "") and v > float(f["max"]):
                errors[k] = f"{f['max']}以下で入力してください"
        if t in ("text", "textarea") and f.get("pattern"):
            try:
                if not re.fullmatch(f["pattern"], v):
                    errors[k] = f.get("pattern_message") or "形式が正しくありません"
            except re.error:
                pass
        if t == "select" and f.get("options") and v not in f["options"] and not f.get("allow_other"):
            errors[k] = "選択肢から選んでください"
        if t == "date":
            try:
                dt.date.fromisoformat(v)
            except ValueError:
                errors[k] = "日付の形式が正しくありません"
        if t == "duration" and (v.get("break", 0) < 0 or any(
                value and not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", value)
                for value in (v.get("start"), v.get("end")))):
            errors[k] = "時刻または休憩時間を確認してください"
        if t == "time" and not re.fullmatch(r"(?:[01]?\d|2[0-3]):[0-5]\d", v):
            errors[k] = "時刻の形式が正しくありません"
        if t == "duration" and final and v.get("start") and not v.get("end"):
            errors[k] = "終了時刻を入力してください"
    return errors


def work_minutes(schema, data):
    total = 0
    for f in fields(schema):
        if f["type"] == "duration" and f.get("count_work", True) and is_visible(f, data):
            total += (data.get(f["key"]) or {}).get("minutes", 0) or 0
    return total


def primary_master_key(schema):
    for f in fields(schema):
        if f["type"] == "master" and f.get("primary"):
            return f["key"]
    for f in fields(schema):
        if f["type"] == "master":
            return f["key"]
    return None


def resolve_default(field, user, today=None):
    d = field.get("default")
    if d in (None, ""):
        if field["type"] == "date" and field.get("key") in ("work_date", "date"):
            return (today or dt.date.today()).isoformat()
        return None
    if d == "today":
        return (today or dt.date.today()).isoformat()
    if d == "now":
        return dt.datetime.now().strftime("%H:%M")
    if d == "me":
        return user.name if user else ""
    if d == "me.department":
        return user.department.name if user and user.department else ""
    if field["type"] == "multiselect" and isinstance(d, str):
        return [x.strip() for x in d.split(",") if x.strip()]
    return d


def initial_data(schema, user, previous=None, pattern=None, extra=None):
    """新規作成時の初期値: 既定値 → 前回値引き継ぎ → 定型パターン → 予定などの追加値"""
    data = {}
    for f in fields(schema):
        if f["type"] == "heading":
            continue
        v = resolve_default(f, user)
        if v is not None:
            data[f["key"]] = v
        if f.get("carry") and previous and f["key"] in previous:
            data[f["key"]] = previous[f["key"]]
        if f.get("carry_from") and previous and previous.get(f["carry_from"]):
            data[f["key"]] = previous[f["carry_from"]]
    if pattern:
        data.update({k: v for k, v in pattern.items() if v not in (None, "", [])})
    if extra:
        data.update({k: v for k, v in extra.items() if v not in (None, "")})
    return data


def display_value(field, value, masters=None, attachments=None):
    """一覧・PDF・CSV用の文字列表現"""
    t = field["type"]
    if value in (None, "", [], {}):
        return ""
    if t == "duration":
        if not value.get("start"):
            return ""
        mins = value.get("minutes", 0)
        s = f"{value['start']}〜{value.get('end', '')}"
        if value.get("break"):
            s += f"（休憩{value['break']}分）"
        return s + f" 計{mins // 60}時間{mins % 60:02d}分"
    if t == "multiselect":
        return "、".join(map(str, value))
    if t == "checklist":
        parts = []
        for item, x in value.items():
            if x.get("v"):
                p = f"{item}:{CHECK_VALUES.get(x['v'], x['v'])}"
                if x.get("note"):
                    p += f"（{x['note']}）"
                parts.append(p)
        return " / ".join(parts)
    if t == "table":
        cols = field.get("columns", [])
        lines = [" ".join(f"{c['label']}:{r.get(c['key'], '')}" for c in cols if r.get(c["key"]) not in ("", None))
                 for r in value]
        return "\n".join(lines)
    if t == "master":
        if masters is not None:
            return masters.get(value, f"#{value}")
        return str(value)
    if t == "location":
        return f"{value.get('lat'):.5f}, {value.get('lng'):.5f}" if value.get("lat") else ""
    if t in ("photo", "file"):
        return f"{len(value)}件"
    if t == "signature":
        return "署名あり"
    if t == "number":
        return f"{value}{field.get('unit', '')}"
    return str(value)


def search_text(schema, data, masters=None):
    parts = []
    for f in fields(schema):
        if f["type"] in ("heading", "photo", "file", "signature", "location") or f.get("restricted"):
            continue
        s = display_value(f, data.get(f["key"]), masters)
        if s:
            parts.append(s)
    return "\n".join(parts)[:20000]


def diff(schema, before, after):
    """修正履歴用：変わった項目だけを {label: [前, 後]} で返す"""
    out = {}
    for f in fields(schema):
        k = f["key"]
        if f["type"] == "heading":
            continue
        b, a = (before or {}).get(k), (after or {}).get(k)
        if b != a and not (b in (None, "", [], {}) and a in (None, "", [], {})):
            out[f["label"]] = [b, a]
    return out


def numeric_fields(schema):
    return [f for f in fields(schema) if f["type"] == "number"]


def aggregate_values(field, values):
    vals = [v for v in values if isinstance(v, (int, float))]
    if not vals:
        return None
    agg = field.get("agg", "sum")
    if agg == "avg":
        r = sum(vals) / len(vals)
    elif agg == "max":
        r = max(vals)
    elif agg == "last":
        r = vals[-1]
    else:
        r = sum(vals)
    return round(r, 1) if isinstance(r, float) and not r.is_integer() else int(r)


AGG_LABELS = {"sum": "合計", "avg": "平均", "max": "最大", "last": "最新"}


def fmt_num(v, unit=""):
    if v is None:
        return "—"
    if isinstance(v, float):
        v = round(v, 1)
        if v.is_integer():
            v = int(v)
    return f"{v:,}{unit}" if isinstance(v, int) else f"{v}{unit}"
