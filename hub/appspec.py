"""What an app says about itself: app.toml is read and checked here (`load_app`), and nothing else is done with it.

Nothing here needs a running Hub or its connections. The tool that builds the system apps into a firmware (tools/embed_sysapps.py) runs with the SDK that a board repository has pinned,
which may be older than the one of the platform: what the Hub needs of a newer SDK must not stop that build (tests/test_embed_sysapps_language.py)."""
import tomllib
from pathlib import Path

import contract
from contract.types import is_version
from hub import apptext, deployplan, msg, settingsdecl
from tools import appicon

NEED_KEYS = {"kind", "count", "optional", "where"}
TOML_MAX = 64 * 1024                # what an app says about itself is in every answer that lists the apps


class AppError(msg.Said):
    """Raised with a T() message: the words come when somebody reads it, also from the state file."""


class ContractTooOld(AppError):
    """The app says it needs a newer contract than this Hub's (`requires_contract`); its text is the whole sentence for the user (hub/deployplan.py `contract_gap`)."""


def load_app(app_dir):
    """讀 app.toml 並檢查。回傳 {id, dir, needs:{name: {kind,count,optional,where}}, unknown_optional:{need 名: kind}}。
    契約裡沒有的 kind：optional 的不進 needs、記在 unknown_optional；非 optional 的是錯。"""
    app_dir = Path(app_dir)
    toml_path = app_dir / "app.toml"
    if not toml_path.exists():
        raise AppError(msg.T("app.no_toml", path=toml_path))
    if not (app_dir / "main.lua").exists():
        raise AppError(msg.T("app.no_main", path=app_dir))
    if toml_path.stat().st_size > TOML_MAX:
        raise AppError(msg.T("app.toml_long", kb=TOML_MAX // 1024))
    with open(toml_path, "rb") as f:
        try:
            raw = tomllib.load(f)
        except ValueError as e:                       # not TOML, or not UTF-8
            raise AppError(msg.T("app.bad_toml", path=toml_path, err=e)) from None
    c = contract.load()
    app_id = raw.get("id")
    if not isinstance(app_id, str) or not app_id.replace("_", "").replace("-", "").isalnum():
        raise AppError(msg.T("app.id"))
    requires = raw.get("requires_contract", 0)      # the lowest contract_version the app works with; judged before the needs: a kind this Hub does not know is then explained by the version
    if not is_version(requires):
        raise AppError(msg.T("app.requires_contract"))
    gap = deployplan.contract_gap(requires, contract.version())
    if gap:
        raise ContractTooOld(gap)
    needs, unknown_optional = {}, {}
    for name, n in raw.get("needs", {}).items():
        extra = set(n) - NEED_KEYS
        if extra:
            raise AppError(msg.T("app.need_fields", name=name, extra=sorted(extra)))
        kind = n.get("kind")
        if kind not in c["capabilities"]:
            if n.get("optional", False) is True:      # 契約向前演進：這台 Hub 還不認識的選用能力不算錯，記下來就好
                unknown_optional[name] = kind
                continue
            raise AppError(msg.T("app.need_kind", name=name, kind=repr(kind)))
        count = n.get("count", "one")
        if count not in ("one", "all"):
            raise AppError(msg.T("app.need_count", name=name))
        needs[name] = {"kind": kind, "count": count, "optional": bool(n.get("optional", False)),
                       "where": n.get("where", {})}
    summary, tags = raw.get("summary", ""), raw.get("tags", [])
    wrong = apptext.problem(raw)
    if wrong and wrong != "summary":
        raise AppError(msg.T("app.words", key=wrong, max=apptext.NAME_MAX))
    if not isinstance(summary, str) or not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise AppError(msg.T("app.summary"))
    version = raw.get("version")                 # optional: the app's own version for people ("1.3"); not the commit
    if version is not None and (not isinstance(version, str) or not version.strip() or len(version) > 24):
        raise AppError(msg.T("app.version"))
    raw_settings = raw.get("settings", {})
    if not isinstance(raw_settings, dict):
        raise AppError(msg.T("app.table", what="settings"))
    try:
        settings, decls = settingsdecl.split_settings(raw_settings)   # 宣告式（[settings.<鍵>] 有 kind）與舊的 key = value 寫法混著寫
    except settingsdecl.DeclError as e:
        raise AppError(e.args[0]) from None
    if settingsdecl.too_long(settings):
        raise AppError(msg.T("settings.too_long", kb=settingsdecl.TOTAL_MAX // 1024))
    if "interval_minutes" in raw:
        iv = raw["interval_minutes"]
        if isinstance(iv, bool) or not isinstance(iv, (int, float)) or iv <= 0:
            raise AppError(msg.T("app.interval"))
        settings["interval_minutes"] = iv
    return {"id": app_id, "dir": app_dir, "requires_contract": requires, "needs": needs, "unknown_optional": unknown_optional, **apptext.declared(raw), "tags": tags, "settings": settings, "decls": decls,
            "example": raw.get("example") is True, "version": version.strip() if version else None,
            "widget": load_widget(raw.get("widget")), "ui": load_ui(raw.get("ui")), "refresh": load_refresh(raw.get("refresh")), "icon": load_icon(app_dir, raw, "icon"),
            "icon_color": load_icon(app_dir, raw, "icon_color")}


def load_icon(app_dir, raw, key):
    """`icon` (48×48、1 bit：裝置畫的) 或 `icon_color`（彩色：工作台畫的）的相對路徑，或 None。檔案的大小與格式由 tools/appicon.py 檢查；轉成裝置的 288 位元組是打包時的事（hub/apppack.py）。"""
    name = raw.get(key)
    if name is None:
        return None
    if not appicon.inside(name):
        raise AppError(msg.T("app.icon", key=key))
    if not (Path(app_dir) / name).is_file():
        raise AppError(msg.T("app.icon_missing", key=key, icon=name))
    try:
        appicon.check(key, Path(app_dir) / name)
    except appicon.IconError as e:
        raise AppError(msg.T("app.icon_bad", key=key, why=str(e))) from None
    return name


CHROME_MODES = ("full", "bare", "fullscreen")


def load_ui(u):
    """app.toml 的 [ui]：chrome＝裝置上的外框預設（full 狀態列＋標題列、bare 只有狀態列、fullscreen 都不畫；沒寫就是 full）。
    Hub 上跑的 app 不看它（Hub 上沒有狀態列）；只是讀進來，裝置端系統層用。"""
    if u is None:
        return {"chrome": "full"}
    if not isinstance(u, dict):
        raise AppError(msg.T("app.table", what="[ui]"))
    extra = set(u) - {"chrome"}
    if extra:
        raise AppError(msg.T("app.fields", table="ui", extra=sorted(extra)))
    chrome = u.get("chrome", "full")
    if chrome not in CHROME_MODES:
        raise AppError(msg.T("app.chrome", modes=list(CHROME_MODES)))
    return {"chrome": chrome}


REFRESH_MAX_SECONDS = 7 * 86400


def load_refresh(r):
    """app.toml 的 [refresh]：min_seconds＝資料最快多久需要更新一次、max_seconds＝最慢多久一定要更新（SPEC-METALIO §11-11；排程由系統決定，app 只宣告）。
    現在只讀進來、記下，排程（自動省電）之後才用它。兩個都選用；都有時 min_seconds 不能比 max_seconds 大。沒寫＝None。"""
    if r is None:
        return None
    if not isinstance(r, dict):
        raise AppError(msg.T("app.table", what="[refresh]"))
    extra = set(r) - {"min_seconds", "max_seconds"}
    if extra:
        raise AppError(msg.T("app.fields", table="refresh", extra=sorted(extra)))
    out = {}
    for k in ("min_seconds", "max_seconds"):
        if k in r:
            v = r[k]
            if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > REFRESH_MAX_SECONDS:
                raise AppError(msg.T("app.refresh_seconds", name=k, max=REFRESH_MAX_SECONDS))
            out[k] = v
    if not out:
        raise AppError(msg.T("app.refresh_empty"))
    if "min_seconds" in out and "max_seconds" in out and out["min_seconds"] > out["max_seconds"]:
        raise AppError(msg.T("app.refresh_order"))
    return out


WIDGET_SIZES = ("small", "wide")


def load_widget(w):
    """app.toml 的 [widget]：sizes＝這個 app 會發哪幾種大小的小工具快照（small 半寬、wide 整排）；pass＝（系統 app 用）允許系統在首頁
    之前讓它安靜地跑一下、只發布快照不畫整頁。沒寫＝沒有小工具（None）。只是讀進來，不影響 app 怎麼跑。"""
    if w is None:
        return None
    if not isinstance(w, dict):
        raise AppError(msg.T("app.table", what="[widget]"))
    extra = set(w) - {"sizes", "pass"}
    if extra:
        raise AppError(msg.T("app.fields", table="widget", extra=sorted(extra)))
    sizes = w.get("sizes", [])
    if not isinstance(sizes, list) or not sizes or not all(isinstance(x, str) and x in WIDGET_SIZES for x in sizes) or len(set(sizes)) != len(sizes):
        raise AppError(msg.T("app.widget_sizes"))
    if not isinstance(w.get("pass", False), bool):
        raise AppError(msg.T("app.widget_pass"))
    return {"sizes": list(sizes), "pass": w.get("pass", False)}
