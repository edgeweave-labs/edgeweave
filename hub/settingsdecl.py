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
import json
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
TOTAL_MAX = 16 * 1024          # bytes of all the settings of one app: they are in every answer about the installed apps, and one answer is one message (link/session.py)
SHOWN = 200                    # characters of a value that is too long to be shown whole
KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,23}\Z")      # 底線開頭的名字是系統保留（例如放在首頁的 _home）
SECRET_RE = re.compile(r"(password|passwd|passphrase|secret|token|api_?key|credentials?)$", re.IGNORECASE)
_COMMON = {"kind", "label", "default"}
_ALLOWED = {
    "choice": _COMMON | {"options"},
    "toggle": _COMMON,
    "number": _COMMON | {"min", "max", "step", "unit"},
    "text": _COMMON | {"max_len"},
}


class DeclError(msg.Said, ValueError):
    """Raised with a T() message (hub/msg.py)."""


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
        raise DeclError(msg.T("decl.name", key=key))
    kind = raw.get("kind")
    extra = set(raw) - _ALLOWED[kind]
    if extra:
        raise DeclError(msg.T("decl.fields", key=key, extra=sorted(extra), kind=kind, allowed=sorted(_ALLOWED[kind])))
    label = raw.get("label", key)
    if not isinstance(label, str) or not 1 <= len(label) <= LABEL_MAX_CHARS:
        raise DeclError(msg.T("decl.label", key=key, max=LABEL_MAX_CHARS))
    out = {"kind": kind, "label": label}
    if kind == "choice":
        opts = raw.get("options")
        if not isinstance(opts, list) or not all(isinstance(o, str) and 1 <= len(o) <= OPTION_MAX_CHARS for o in opts):
            raise DeclError(msg.T("decl.options", key=key, max=OPTION_MAX_CHARS))
        if not 2 <= len(opts) <= MAX_OPTIONS:
            raise DeclError(msg.T("decl.options_count", key=key, max=MAX_OPTIONS))
        if len(set(opts)) != len(opts):
            raise DeclError(msg.T("decl.options_twice", key=key))
        if raw.get("default") not in opts:
            raise DeclError(msg.T("decl.default_option", key=key, value=repr(raw.get("default"))))
        out["options"] = list(opts)
        out["default"] = raw["default"]
    elif kind == "toggle":
        if not isinstance(raw.get("default"), bool):
            raise DeclError(msg.T("decl.default_bool", key=key))
        out["default"] = raw["default"]
    elif kind == "number":
        lo, hi, step = raw.get("min"), raw.get("max"), raw.get("step", 1)
        if not (_is_int(lo) and _is_int(hi) and _is_int(step)):
            raise DeclError(msg.T("decl.number_int", key=key))
        if lo >= hi:
            raise DeclError(msg.T("decl.min_max", key=key))
        if step < 1 or step > hi - lo:
            raise DeclError(msg.T("decl.step", key=key))
        if not _is_int(raw.get("default")):
            raise DeclError(msg.T("decl.default_int", key=key))
        if not lo <= raw["default"] <= hi:
            raise DeclError(msg.T("decl.default_range", key=key, min=lo, max=hi))
        unit = raw.get("unit", "")
        if not isinstance(unit, str) or len(unit) > UNIT_MAX_CHARS:
            raise DeclError(msg.T("decl.unit", key=key, max=UNIT_MAX_CHARS))
        out.update({"min": lo, "max": hi, "step": step, "default": raw["default"]})
        if unit:
            out["unit"] = unit
    else:   # text
        mx = raw.get("max_len", TEXT_MAX_DEFAULT)
        if not _is_int(mx) or not 1 <= mx <= TEXT_MAX_LIMIT:
            raise DeclError(msg.T("decl.max_len", key=key, max=TEXT_MAX_LIMIT))
        default = raw.get("default", "")
        if not isinstance(default, str):
            raise DeclError(msg.T("decl.default_text", key=key))
        if len(default) > mx:
            raise DeclError(msg.T("decl.default_long", key=key))
        out.update({"max_len": mx, "default": default})
    return out


def split_settings(raw_settings):
    """app.toml 的 [settings] 整張表 → (值, 宣告)。值裡宣告項放預設值（和舊寫法的值同一個字典，weave.settings 照讀）；宣告依寫的順序。"""
    values, decls = {}, {}
    for k, v in raw_settings.items():
        if is_decl(v):
            decls[k] = parse_decl(k, v)
            values[k] = decls[k]["default"]
        else:
            values[k] = v
    if len(decls) > MAX_DECLS:
        raise DeclError(msg.T("decl.too_many", max=MAX_DECLS, n=len(decls)))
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


def too_long(settings):
    return len(json.dumps(settings, ensure_ascii=False, default=str).encode("utf-8", "replace")) > TOTAL_MAX


def shown(settings):
    """The settings of an app (defaults, overrides, effective) for an answer. Values that a Hub stored before there was a limit do not fit into one: they are cut, and `too_long` names them. The app
    keeps the whole value until it is reset."""
    cut = {k for part in ("overrides", "effective") for k, v in (settings.get(part) or {}).items() if too_long({k: v})}
    if not cut and too_long(settings.get("effective") or {}):              # each fits and all of them do not
        cut = {k for k, v in settings["overrides"].items() if isinstance(v, str) and len(v) > SHOWN}
    return {**settings, **{part: {k: str(v)[:SHOWN] + "…" if k in cut else v for k, v in settings[part].items()} for part in ("overrides", "effective") if settings.get(part)}, "too_long": sorted(cut)}


def check_values(spec, values, stored=None):
    """weave deploy set 用：values 裡每個鍵合不合這個 app 的設定。有宣告的照宣告驗；舊寫法的值只比型別（同型別才能覆寫）。回傳問題清單。
    A value of the old form has no length of its own; all settings together (`stored`: what is overridden already) have TOTAL_MAX."""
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
            elif isinstance(v, float) and not math.isfinite(v):
                bad.append(msg.M("settings.bad_value", key=k, why=msg.M("settings.why.finite")))
    if values and not bad and too_long({**base, **(stored or {}), **values}):
        bad.append(msg.M("settings.too_long", kb=TOTAL_MAX // 1024))
    return bad
