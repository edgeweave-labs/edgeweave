"""App 設定的宣告式寫法：app.toml 的 [settings.<key>]。解析、預設值、驗證——Hub 與裝置共用同一份規則。

宣告（種類只有四種，畫面由系統統一畫，App 不自己做設定頁；SPEC-METALIO §11-9）：

    [settings.sort]                       # choice：幾個大選項選一個（2 到 6 個，每個最多 16 個字）
    kind    = "choice"
    label   = "排序"                      # 設定頁上的名字（省略＝鍵名）
    options = ["到期日", "加入順序"]
    default = "到期日"

    [settings.sound]                      # toggle：開／關
    kind = "toggle"
    default = true

    [settings.every]                      # number：整數，一定要有 min、max（粗粒度：設定頁用 － ＋ 調）
    kind = "number"
    min = 5
    max = 60
    step = 5                              # 設定頁每按一下的量（省略＝1）；用 weave deploy set 設的值只檢查範圍，不要求落在步進上
    unit = "分鐘"                         # 顯示用（選用）
    default = 30

    [settings.title]                      # text：文字（裝置沒有鍵盤，設定頁只顯示；改它用 weave deploy set 或手機）
    kind = "text"
    max_len = 32                          # 省略＝64；以「字」計
    default = ""

值照舊經 weave.settings.<鍵> 讀；舊的 `key = value` 寫法完全不變（保留原意，不出現在設定頁）。
沒有 kind 的子表是舊寫法的值（原樣保留）；kind 是這四種之一的子表才是宣告。
"""
import math
import re
from hub import msg

KINDS = ("choice", "toggle", "number", "text")
MAX_DECLS = 8                  # 一個 app 最多宣告幾項（設定頁一頁放得下；超過只是排不下，不是不能用）
MAX_OPTIONS = 6
OPTION_MAX_CHARS = 16
LABEL_MAX_CHARS = 20
UNIT_MAX_CHARS = 6
TEXT_MAX_DEFAULT = 64
TEXT_MAX_LIMIT = 96
KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,23}$")      # 底線開頭的名字是系統保留（例如放在首頁的 _home）
SECRET_RE = re.compile(r"(password|passwd|passphrase|secret|token|api_?key|credentials?)$", re.IGNORECASE)
_COMMON = {"kind", "label", "default"}
_ALLOWED = {
    "choice": _COMMON | {"options"},
    "toggle": _COMMON,
    "number": _COMMON | {"min", "max", "step", "unit"},
    "text": _COMMON | {"max_len"},
}


class DeclError(Exception):
    pass


def is_decl(raw):
    """設定表裡的一個值是不是宣告（是 map、而且有 kind 且是四種之一）；其他一律是舊寫法的值。"""
    return isinstance(raw, dict) and raw.get("kind") in KINDS


def looks_secret(key, value):
    """A text setting whose name says it is a secret (api_token, wifi_password). No declaration kind says so: such a value is
    used by the app but is never written into a trace or shown on a page."""
    return isinstance(value, str) and SECRET_RE.search(key) is not None


def masked(values):
    """`values` with None in place of every secret-looking value."""
    return {k: None if looks_secret(k, v) else v for k, v in values.items()}


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_decl(key, raw):
    """把 app.toml 裡的一個宣告檢查並整理成 {kind, label, default, …}；有問題丟 DeclError（訊息直接給作者看）。"""
    if not KEY_RE.match(key):
        raise DeclError("設定「%s」的名字要是英文字母開頭、只有英數與底線、最多 24 字（底線開頭是系統保留）" % key)
    kind = raw.get("kind")
    extra = set(raw) - _ALLOWED[kind]
    if extra:
        raise DeclError("settings.%s 有不認得的欄位：%s（%s 只有：%s）" % (key, "、".join(sorted(extra)), kind, "、".join(sorted(_ALLOWED[kind]))))
    label = raw.get("label", key)
    if not isinstance(label, str) or not 1 <= len(label) <= LABEL_MAX_CHARS:
        raise DeclError("settings.%s 的 label 要是 1 到 %d 個字的文字" % (key, LABEL_MAX_CHARS))
    out = {"kind": kind, "label": label}
    if kind == "choice":
        opts = raw.get("options")
        if not isinstance(opts, list) or not all(isinstance(o, str) and 1 <= len(o) <= OPTION_MAX_CHARS for o in opts):
            raise DeclError("settings.%s 的 options 要是文字清單（每個 1 到 %d 個字）" % (key, OPTION_MAX_CHARS))
        if not 2 <= len(opts) <= MAX_OPTIONS:
            raise DeclError("settings.%s 的 options 要至少 2 個、最多 %d 個（粗粒度：只放幾個大選項）" % (key, MAX_OPTIONS))
        if len(set(opts)) != len(opts):
            raise DeclError("settings.%s 的 options 有重複" % key)
        if raw.get("default") not in opts:
            raise DeclError("settings.%s 的預設值 %r 不在 options 裡（要寫 default，而且是選項之一）" % (key, raw.get("default")))
        out["options"] = list(opts)
        out["default"] = raw["default"]
    elif kind == "toggle":
        if not isinstance(raw.get("default"), bool):
            raise DeclError("settings.%s 的 default 要是 bool（true 或 false）" % key)
        out["default"] = raw["default"]
    elif kind == "number":
        lo, hi, step = raw.get("min"), raw.get("max"), raw.get("step", 1)
        if not (_is_int(lo) and _is_int(hi) and _is_int(step)):
            raise DeclError("settings.%s 的 min、max、step 要是整數（number 只收整數；min 與 max 一定要寫）" % key)
        if lo >= hi:
            raise DeclError("settings.%s 的 min 要小於 max" % key)
        if step < 1 or step > hi - lo:
            raise DeclError("settings.%s 的 step 要在 1 到 max－min 之間" % key)
        if not _is_int(raw.get("default")):
            raise DeclError("settings.%s 的 default 要是整數" % key)
        if not lo <= raw["default"] <= hi:
            raise DeclError("settings.%s 的預設值不在範圍 %d 到 %d 之內" % (key, lo, hi))
        unit = raw.get("unit", "")
        if not isinstance(unit, str) or len(unit) > UNIT_MAX_CHARS:
            raise DeclError("settings.%s 的 unit 要是最多 %d 個字的文字" % (key, UNIT_MAX_CHARS))
        out.update({"min": lo, "max": hi, "step": step, "default": raw["default"]})
        if unit:
            out["unit"] = unit
    else:   # text
        mx = raw.get("max_len", TEXT_MAX_DEFAULT)
        if not _is_int(mx) or not 1 <= mx <= TEXT_MAX_LIMIT:
            raise DeclError("settings.%s 的 max_len 要是 1 到 %d 的整數" % (key, TEXT_MAX_LIMIT))
        default = raw.get("default", "")
        if not isinstance(default, str):
            raise DeclError("settings.%s 的 default 要是文字" % key)
        if len(default) > mx:
            raise DeclError("settings.%s 的預設值比 max_len 還長" % key)
        out.update({"max_len": mx, "default": default})
    return out


def split_settings(raw_settings):
    """app.toml 的 [settings] 整張表 → (值, 宣告)。值裡宣告項放預設值（和舊寫法的值同一個字典，weave.settings 照讀）；宣告依寫的順序。"""
    values, decls = {}, {}
    for k, v in raw_settings.items():
        if is_decl(v):
            try:
                decls[k] = parse_decl(k, v)
            except DeclError as e:
                raise ValueError(str(e)) from None
            values[k] = decls[k]["default"]
        else:
            values[k] = v
    if len(decls) > MAX_DECLS:
        raise ValueError("宣告式設定最多 %d 項（現在 %d 項）；設定要粗粒度，只留幾個大選項" % (MAX_DECLS, len(decls)))
    return values, decls


def validate(decl, value):
    """一個值合不合宣告。回傳 (是否通過, 原因)。bool 不算數字；number 只擋範圍（不要求落在步進上）；text 以字計。"""
    kind = decl["kind"]
    if kind == "choice":
        if not isinstance(value, str) or value not in decl["options"]:
            return False, msg.M("settings.why.choice", options=list(decl["options"]))
    elif kind == "toggle":
        if not isinstance(value, bool):
            return False, msg.M("settings.why.toggle")
    elif kind == "number":
        if not _is_int(value):
            return False, msg.M("settings.why.int")
        if not decl["min"] <= value <= decl["max"]:
            return False, msg.M("settings.why.range", min=decl["min"], max=decl["max"])
    else:
        if not isinstance(value, str):
            return False, msg.M("settings.why.text")
        if len(value) > decl["max_len"]:
            return False, msg.M("settings.why.max_len", n=decl["max_len"])
    return True, ""


def check_values(spec, values):
    """weave deploy set 用：values 裡每個鍵合不合這個 app 的設定。有宣告的照宣告驗；舊寫法的值只比型別（同型別才能覆寫）。回傳問題清單。"""
    base, decls, bad = spec["settings"], spec.get("decls", {}), []
    for k, v in (values or {}).items():
        if k not in base:
            bad.append(msg.M("settings.unknown", key=k, have=sorted(base) or msg.M("settings.none")))
        elif k in decls:
            ok, why = validate(decls[k], v)
            if not ok:
                bad.append(msg.M("settings.bad_value", key=k, why=why))
        else:
            d = base[k]
            ok = (isinstance(d, bool) and isinstance(v, bool)) or \
                 (isinstance(d, (int, float)) and not isinstance(d, bool) and isinstance(v, (int, float)) and not isinstance(v, bool)) or \
                 (isinstance(d, str) and isinstance(v, str))
            if not ok:
                bad.append(msg.M("settings.bad_type", key=k, default="***" if looks_secret(k, d) else repr(d)))
            elif k == "interval_minutes" and not (math.isfinite(v) and v > 0):          # the rule app.toml follows (hub/apphost.py load_app)
                bad.append(msg.M("settings.bad_value", key=k, why=msg.M("settings.positive")))
    return bad
