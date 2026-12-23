"""ha.entity（唯讀：get／subscribe／forecast）與 ha.control（call）的提供者核心：Home Assistant（HA）橋接。純標準函式庫（REST 用 urllib、WebSocket 用 hostnode/wsclient.py）。

規矩（SPEC-E1002.md C 塊）：
- 憑證（HA_URL、HA_TOKEN）只讀 ~/.config/edgeweave/ha.env（EDGEWEAVE_HA_ENV 或 edgeweave.toml 的 ha_secrets 可覆寫）。token 只放在 Authorization 標頭與 WebSocket 的 auth 訊息裡：
  不進 log、不進例外與錯誤訊息、不進 repr、不回給呼叫端；HA 回的錯誤內容也不原樣傳出（只傳固定的白話與代碼）。
- 設定（~/.config/edgeweave/ha.toml，EDGEWEAVE_HA_CONFIG 可覆寫；範例 config/ha.example.toml）整份驗證，不過就整份拒絕（ConfigError）：
    [call] allow  ＝ 允許 call 的 entity_id（精確比對）。不在名單裡一律拒絕，沒有設定就是一個都不能 call。
    [read] allow  ＝ 選用：get／subscribe 只准這些 entity_id（可用 * ? 萬用字元）。沒寫＝都可以讀。
    [export]      ＝ nodes（要把感測值與按鍵送進 HA 的節點名稱）、buttons（按鍵事件要不要送，預設 true）。
- call 的安全邊界（提供者端，不信任呼叫端）：entity_id 要在白名單；domain 只能是該實體自己的 domain 或 homeassistant
  （不然 shell_command.xxx 這種不看 entity_id 的服務能被白名單內的實體夾帶執行）；data 不准帶 entity_id／area_id／device_id／floor_id／label_id
  （HA 會把它們展開成別的目標）；data 最多 4 KB。HA 回的內容不傳回。
- forecast（唯讀）：天氣預報。HA 的預報不在實體狀態裡，要呼叫 weather.get_forecasts（回傳資料的服務，不改變任何東西）。這個呼叫寫死在提供者裡：
  只對 weather.* 實體、type 只有 daily、服務名稱不從呼叫端來；讀取範圍照 [read] allow（跟 get 一樣），不看 [call] allow，也不放寬 [call] allow——
  用 ha.control 呼叫 weather.get_forecasts 照樣被白名單擋下。回傳只留每天的 datetime、condition、temperature、templow、precipitation。
- 模擬場（sandbox_source）不連 HA，用一組憑空編的實體。要照自己家的實體試跑時，把它們的編號寫在這台電腦的 ~/.config/edgeweave/ha-sandbox.toml
  （EDGEWEAVE_HA_SANDBOX 可覆寫；範例 config/ha-sandbox.example.toml）：編號不進程式碼，也跟真正在用的 ha.toml 分開。
- 寫進 HA 的只有兩種（C2）：sensor.edgeweave_* 的狀態、事件 edgeweave_button；其他路徑提供者自己就拒絕。
- 沒人訂閱就不連 WebSocket（沒人問就不空轉）；第一次 subscribe 才在背景連，斷線用退避重連，重連後補讀一次被訂閱的實體、有差異才發。
"""
import asyncio
import fnmatch
import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from hostnode import wsclient
from plugins import offers

MAX_ENTITIES = 64                  # 一次 get／subscribe 最多幾個
MAX_WATCH = 256                    # 同時訂閱的實體上限
REQUEST_TIMEOUT = 5.0              # 單一 HTTP 請求；Hub 的 RPC 逾時是 10 秒，get 整體預算 8 秒
MAX_REQUEST_TIMEOUT = 8.0
GET_BUDGET = 8.0
MAX_BODY = 2 * 1024 * 1024
MAX_DATA_BYTES = 4096
MAX_ATTRS = 24
ATTR_STR_MAX = 80
STATE_MAX = 255
FORECAST_TYPES = ("daily",)        # forecast 只支援每日預報（hourly 沒有 templow，twice_daily 一天兩筆；要的時候再加）
MAX_FORECAST_DAYS = 16
FORECAST_STR_MAX = 40              # datetime（ISO 字串）與 condition 的長度上限
FORECAST_NUMS = ("temperature", "templow", "precipitation")

ENTITY_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+\Z")
PATTERN_RE = re.compile(r"^[a-z0-9_*?]+\.[a-z0-9_*?]+\Z")
NAME_RE = re.compile(r"^[a-z0-9_]{1,64}\Z")
TARGET_KEYS = {"entity_id", "area_id", "device_id", "floor_id", "label_id"}
SECRETISH = re.compile(r"token|password|secret|key|auth", re.I)
DROP_ATTRS = {"entity_picture", "entity_picture_local", "icon", "friendly_name", "unit_of_measurement", "supported_features",
              "attribution", "restored"}
EXPORT_PREFIX = "sensor.edgeweave_"
EXPORT_EVENT = "edgeweave_button"

TOP_KEYS = {"call", "read", "export", "timeout_seconds"}
CALL_KEYS, READ_KEYS, EXPORT_KEYS = {"allow"}, {"allow"}, {"nodes", "buttons"}


class ConfigError(ValueError):
    pass


class HaRpc(Exception):
    """提供者要回給呼叫端的 RPC 錯誤（node.py 轉成 RpcError）。訊息只有白話與代碼。"""


class HaError(Exception):
    """和 HA 講話失敗。code：unreachable、timeout、auth（HA 拒絕憑證）、redirect、http_<狀態碼>。message 是固定的白話，不含任何回應內容。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


# ---------------------------------------------------------------- 設定與憑證

def default_config_path():
    return offers.own_path("EDGEWEAVE_HA_CONFIG", "~/.config/edgeweave/ha.toml", "ha.toml")


def default_sandbox_path():
    return offers.own_path("EDGEWEAVE_HA_SANDBOX", "~/.config/edgeweave/ha-sandbox.toml", "ha-sandbox.toml")


def default_env_path():
    import plugins
    return plugins.secrets_file("ha_secrets", "ha.env")        # EDGEWEAVE_HA_ENV, edgeweave.toml `ha_secrets`, <secrets_dir>/ha.env


def load_config_file(path=None):
    """讀 ha.toml；不存在回 None（用預設：不能 call、不匯出）。不是合法 TOML 丟 ConfigError。"""
    return _load_toml(Path(path) if path else default_config_path(), "ha.toml")


def _load_toml(path, name):
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return None
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError("%s 讀不了或不是合法的 TOML（%s）" % (name, type(e).__name__)) from None


def slug(name):
    """節點名稱 → HA entity_id 用的字串（小寫英數與底線）。"""
    return re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")


def _table(raw, key, allowed):
    t = raw.get(key, {})
    if not isinstance(t, dict):
        raise ConfigError("[%s] 要是一個表" % key)
    extra = set(t) - allowed
    if extra:
        raise ConfigError("[%s] 有不認得的欄位：%s" % (key, "、".join(sorted(extra))))
    return t


def _str_list(t, key, where, check=None):
    v = t.get(key, [])
    if not isinstance(v, list) or any(not isinstance(x, str) or not x for x in v):
        raise ConfigError("%s 的 %s 要是字串陣列" % (where, key))
    if check:
        for x in v:
            if not check.match(x):
                raise ConfigError("%s 的 %s 裡有不合格的項目：%s" % (where, key, x))
    if len(set(v)) != len(v):
        raise ConfigError("%s 的 %s 有重複的項目" % (where, key))
    return list(v)


def normalize_config(raw):
    """原始 TOML 表 → 正規化的設定；不合格整份拒絕。None（沒有設定檔）→ 預設。"""
    raw = raw or {}
    extra = set(raw) - TOP_KEYS
    if extra:
        raise ConfigError("ha.toml 有不認得的欄位：%s" % "、".join(sorted(extra)))
    call = _table(raw, "call", CALL_KEYS)
    read = _table(raw, "read", READ_KEYS)
    exp = _table(raw, "export", EXPORT_KEYS)
    timeout = raw.get("timeout_seconds", REQUEST_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= MAX_REQUEST_TIMEOUT:
        raise ConfigError("timeout_seconds 要在 0 到 %g 秒之間" % MAX_REQUEST_TIMEOUT)
    nodes = _str_list(exp, "nodes", "[export]")
    slugs = [slug(n) for n in nodes]
    if any(not s for s in slugs):
        raise ConfigError("[export] 的 nodes 裡有名稱轉不出英數字")
    if len(set(slugs)) != len(slugs):
        raise ConfigError("[export] 的 nodes 有兩個名稱會變成同一個 HA 實體前綴")
    buttons = exp.get("buttons", True)
    if not isinstance(buttons, bool):
        raise ConfigError("[export] 的 buttons 要是 true 或 false")
    return {"call_allow": _str_list(call, "allow", "[call]", ENTITY_RE),
            "read_allow": _str_list(read, "allow", "[read]", PATTERN_RE) if "allow" in read else None,
            "export_nodes": nodes, "export_buttons": buttons, "timeout_seconds": float(timeout)}


def load_env_file(path):
    """KEY=VALUE（可有 export 前綴與引號、# 註解）。檔案權限太開只警告（回傳 warn 旗標），不拒絕；內容絕不進任何訊息。"""
    try:
        text = Path(path).read_text(encoding="utf-8")
        loose = bool(os.stat(path).st_mode & 0o077)
    except FileNotFoundError:
        return None, False
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError("憑證檔讀不了（%s）" % type(e).__name__) from None
    out = {}
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, _, v = ln.partition("=")
        k = k.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k] = v
    return out, loose


class Credentials:
    """HA 的網址與 token。repr／str 不顯示 token。"""

    def __init__(self, url, token):
        u = urllib.parse.urlsplit(url or "")
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ConfigError("HA_URL 要是 http:// 或 https:// 開頭的網址")
        if not token or any(c.isspace() for c in token):
            raise ConfigError("HA_TOKEN 是空的或含空白")
        self.url, self._token = url.rstrip("/"), token

    @property
    def token(self):
        return self._token

    def __repr__(self):
        return "Credentials(url=%s, token=***)" % self.url


def load_credentials(path=None, warn=None):
    env, loose = load_env_file(path or default_env_path())
    if env is None:
        raise ConfigError("找不到 HA 憑證檔（需要 HA_URL、HA_TOKEN）")
    if loose and warn:
        warn("HA 憑證檔的權限太開（應該是 0600）")
    missing = [k for k in ("HA_URL", "HA_TOKEN") if not env.get(k)]
    if missing:
        raise ConfigError("憑證檔缺少：%s" % "、".join(missing))
    return Credentials(env["HA_URL"], env["HA_TOKEN"])


# ---------------------------------------------------------------- 狀態整理

def _iso_epoch(s):
    try:
        return int(datetime.fromisoformat(s).timestamp())
    except (TypeError, ValueError):
        return None


def clean_attributes(attrs):
    """只留短的純量屬性（字串 ≤ 80 字、數字、布林），最多 24 個；丟掉圖片網址、token 之類。巢狀的、很長的都不傳。"""
    out = {}
    for k, v in (attrs or {}).items():
        if len(out) >= MAX_ATTRS:
            break
        if not isinstance(k, str) or k in DROP_ATTRS or SECRETISH.search(k):
            continue
        if isinstance(v, bool) or isinstance(v, (int, float)):
            out[k] = v
        elif isinstance(v, str) and len(v) <= ATTR_STR_MAX:
            out[k] = v
    return out


def entity_from_state(st):
    """HA 的 state 物件 → 契約的 HaEntity。"""
    attrs = st.get("attributes") or {}
    out = {"entity_id": str(st.get("entity_id", "")), "ok": True, "state": str(st.get("state", ""))[:STATE_MAX],
           "attributes": clean_attributes(attrs)}
    unit, name = attrs.get("unit_of_measurement"), attrs.get("friendly_name")
    if isinstance(unit, str) and unit:
        out["unit"] = unit[:16]
    if isinstance(name, str) and name:
        out["name"] = name[:64]
    at = _iso_epoch(st.get("last_changed"))
    if at is not None:
        out["changed_at"] = at
    return out


def missing_entity(entity_id, error):
    return {"entity_id": entity_id, "ok": False, "error": error}


def _fingerprint(e):
    return json.dumps([e.get("state"), e.get("attributes")], sort_keys=True)


def forecast_days(raw):
    """HA 的 weather.get_forecasts 回應裡某個實體的 forecast 清單 → 契約的 HaForecastDay 清單（最多 MAX_FORECAST_DAYS 天）。
    每天只留 datetime、condition（短字串）與 temperature、templow、precipitation（數字）；沒有 datetime 的、不是物件的丟掉，其他欄位一律不傳。"""
    out = []
    for d in raw if isinstance(raw, list) else []:
        if len(out) >= MAX_FORECAST_DAYS:
            break
        if not isinstance(d, dict) or not isinstance(d.get("datetime"), str) or not d["datetime"]:
            continue
        day = {"datetime": d["datetime"][:FORECAST_STR_MAX]}
        if isinstance(d.get("condition"), str) and d["condition"]:
            day["condition"] = d["condition"][:FORECAST_STR_MAX]
        for k in FORECAST_NUMS:
            v = d.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                day[k] = float(v)
        out.append(day)
    return out


def utc_offset_minutes(epoch):
    """這台機器（提供者）在 epoch 那一刻的時區（分鐘）。app 用它從 now 算本地日期。"""
    return int(datetime.fromtimestamp(epoch).astimezone().utcoffset().total_seconds() // 60)


# ---------------------------------------------------------------- 提供者

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):          # 不跟轉址：Authorization 不能被帶去別的主機
        return None


class HaSource:
    def __init__(self, cfg=None, creds=None, error=None, log=None, clock=time.time):
        """cfg：正規化後的設定（normalize_config）；creds：Credentials；error：這個來源壞掉的白話原因（get／subscribe 回 not_configured）。
        log(text)：寫進節點的 sys.log（只收固定的白話）。"""
        self.cfg = cfg or normalize_config(None)
        self._creds, self.error = creds, error
        self.log = log or (lambda s: None)
        self.clock = clock
        self.watch = set()
        self.on_change = None                # async fn(entity)：訂閱的實體變了
        self._last = {}                      # entity_id -> fingerprint（補讀時比對用）
        self._task = None
        self.ws_state = "idle"               # idle／connecting／watching／error（診斷用）
        self.reconnects = 0
        self.exporter = None

    def __repr__(self):
        return "HaSource(configured=%s)" % (self.error is None)

    @classmethod
    def broken(cls, message, **kw):
        return cls(error=message, **kw)

    # ---- 規格與檢查

    def spec_defaults(self, kind="ha.entity"):
        if kind == "ha.control":
            return {"callable": list(self.cfg["call_allow"])}
        return {"max_entities": MAX_ENTITIES}

    def start(self):
        pass                                  # 沒人訂閱就不連線；匯出由節點上線時 start_export

    def _need_ready(self):
        if self.error:
            raise HaRpc("not_configured: %s" % self.error)

    def _ids(self, args_ids):
        if not isinstance(args_ids, list) or not args_ids or any(not isinstance(i, str) for i in args_ids):
            raise HaRpc("bad_args: entity_ids 要是一份非空的字串清單")
        if len(args_ids) > MAX_ENTITIES:
            raise HaRpc("bad_args: 一次最多 %d 個實體" % MAX_ENTITIES)
        for i in args_ids:
            if not ENTITY_RE.match(i):
                raise HaRpc("bad_args: 不是合法的 entity_id：%s" % i[:40])
        return list(dict.fromkeys(args_ids))

    def can_read(self, eid):
        pats = self.cfg["read_allow"]
        return pats is None or any(fnmatch.fnmatchcase(eid, p) for p in pats)

    # ---- 與 HA 講話（測試的假來源覆寫這幾個）

    def _http(self, method, path, body):
        """同步的 HTTP（在執行緒裡跑）：回 (狀態碼, 回應位元組)。"""
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self._creds.url + path, data=data, method=method,
                                     headers={"Authorization": "Bearer " + self._creds.token, "Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)       # HA 在區網：不走環境的 proxy、不跟轉址
        try:
            with opener.open(req, timeout=self.cfg["timeout_seconds"]) as r:
                return r.status, r.read(MAX_BODY)
        except urllib.error.HTTPError as e:
            return e.code, b""                                      # 回應內容不看、不傳
        except TimeoutError:
            raise HaError("timeout", "HA 逾時沒有回應") from None
        except (urllib.error.URLError, OSError) as e:
            if isinstance(getattr(e, "reason", None), TimeoutError):
                raise HaError("timeout", "HA 逾時沒有回應") from None
            raise HaError("unreachable", "連不上 HA") from None

    async def _request(self, method, path, body=None):
        status, raw = await asyncio.to_thread(self._http, method, path, body)
        if status in (401, 403):
            raise HaError("auth", "HA 拒絕了憑證（HA_TOKEN 失效或權限不足）")
        if 300 <= status < 400:
            raise HaError("redirect", "HA 回了轉址，不跟")
        return status, raw

    async def _fetch_state(self, eid):
        """HA 的 state 物件；不存在回 None。"""
        status, raw = await self._request("GET", "/api/states/" + eid)
        if status == 404:
            return None
        if status != 200:
            raise HaError("http_%d" % status, "HA 回了 %d" % status)
        try:
            st = json.loads(raw)
        except ValueError:
            raise HaError("http_200", "HA 回的不是 JSON") from None
        if not isinstance(st, dict):
            raise HaError("http_200", "HA 回的不是狀態物件")
        return st

    async def _call_service(self, domain, service, body):
        status, _ = await self._request("POST", "/api/services/%s/%s" % (domain, service), body)
        return status

    async def _fetch_forecast(self, eid, ftype):
        """weather.get_forecasts 的回應裡這個實體的 forecast 清單（原樣，沒整理）；實體不存在或沒有預報回 None。
        路徑與服務名稱是固定的（只讀、回傳資料的服務），不經過 call 的白名單與檢查。"""
        status, raw = await self._request("POST", "/api/services/weather/get_forecasts?return_response", {"entity_id": eid, "type": ftype})
        if status in (400, 404):
            return None                                             # HA 不認得這個實體或它沒有預報
        if status not in (200, 201):
            raise HaError("http_%d" % status, "HA 回了 %d" % status)
        try:
            body = json.loads(raw)
            fc = body["service_response"][eid]["forecast"]
        except (ValueError, KeyError, TypeError):
            return None
        return fc if isinstance(fc, list) else None

    # ---- get

    async def get(self, args_ids):
        self._need_ready()
        ids = self._ids(args_ids)
        results = {}

        async def one(eid):
            if not self.can_read(eid):
                results[eid] = missing_entity(eid, "not_allowed")
                return
            try:
                st = await self._fetch_state(eid)
            except HaError as e:
                results[eid] = e
                return
            results[eid] = missing_entity(eid, "not_found") if st is None else entity_from_state({**st, "entity_id": eid})
        try:
            await asyncio.wait_for(asyncio.gather(*(one(i) for i in ids)), GET_BUDGET)
        except asyncio.TimeoutError:
            raise HaRpc("timeout: HA 在 %d 秒內沒有回完" % GET_BUDGET) from None
        errs = [r for r in results.values() if isinstance(r, HaError)]
        auth = next((e for e in errs if e.code == "auth"), None)
        if auth:
            raise HaRpc("ha_auth: %s" % auth.message)
        if errs and len(errs) == len(ids):
            raise HaRpc("%s: %s" % (errs[0].code, errs[0].message))
        out = [missing_entity(i, results[i].code if results[i].code in ("unreachable", "timeout") else "ha_error")
               if isinstance(results[i], HaError) else results[i] for i in ids]
        return {"entities": out, "now": int(self.clock())}

    # ---- forecast（唯讀）

    async def forecast(self, entity_id, ftype=None):
        self._need_ready()
        ftype = ftype or "daily"
        if not isinstance(entity_id, str) or not ENTITY_RE.match(entity_id) or not entity_id.startswith("weather."):
            raise HaRpc("bad_args: entity_id 要是 weather.* 的實體")
        if ftype not in FORECAST_TYPES:
            raise HaRpc("bad_args: type 只支援 %s" % "、".join(FORECAST_TYPES))
        now = int(self.clock())
        base = {"entity_id": entity_id, "type": ftype, "now": now, "utc_offset_minutes": utc_offset_minutes(now)}
        if not self.can_read(entity_id):
            return {**base, "ok": False, "error": "not_allowed"}
        try:
            raw = await asyncio.wait_for(self._fetch_forecast(entity_id, ftype), GET_BUDGET)
        except asyncio.TimeoutError:
            raise HaRpc("timeout: HA 在 %d 秒內沒有回完" % GET_BUDGET) from None
        except HaError as e:
            if e.code == "auth":
                raise HaRpc("ha_auth: %s" % e.message) from None
            if e.code in ("unreachable", "timeout"):
                raise HaRpc("%s: %s" % (e.code, e.message)) from None
            return {**base, "ok": False, "error": "ha_error"}
        if raw is None:
            return {**base, "ok": False, "error": "not_found"}
        return {**base, "ok": True, "days": forecast_days(raw)}

    # ---- call

    async def call(self, domain, service, entity_id, data):
        self._need_ready()

        def no(code, message):
            return {"ok": False, "error": code, "message": message}
        if not NAME_RE.match(domain or "") or not NAME_RE.match(service or ""):
            raise HaRpc("bad_args: domain 與 service 只能是小寫英數與底線")
        if not isinstance(entity_id, str) or not ENTITY_RE.match(entity_id):
            raise HaRpc("bad_args: 不是合法的 entity_id")
        if entity_id not in self.cfg["call_allow"]:
            return no("not_allowed", "這個實體不在 ha.toml 的 [call] allow 白名單裡")
        if domain not in (entity_id.split(".", 1)[0], "homeassistant"):
            return no("not_allowed", "domain 只能是這個實體自己的 domain 或 homeassistant")
        if data is None or data == []:           # Lua 的空 table 可能送成空 list
            data = {}
        if not isinstance(data, dict):
            raise HaRpc("bad_args: data 要是一個表")
        bad = TARGET_KEYS & set(data)
        if bad:
            raise HaRpc("bad_args: data 不能帶 %s（目標只能是 entity_id 參數那一個）" % "、".join(sorted(bad)))
        try:
            body = {**data, "entity_id": entity_id}
            if len(json.dumps(body).encode("utf-8")) > MAX_DATA_BYTES:
                raise HaRpc("bad_args: data 超過 %d bytes" % MAX_DATA_BYTES)
        except (TypeError, ValueError):
            raise HaRpc("bad_args: data 不是 JSON 能表示的內容") from None
        try:
            status = await asyncio.wait_for(self._call_service(domain, service, body), GET_BUDGET)
        except asyncio.TimeoutError:
            return no("timeout", "HA 逾時沒有回應")
        except HaError as e:
            return no("ha_auth" if e.code == "auth" else e.code, e.message)
        if status in (200, 201):
            return {"ok": True, "message": "已呼叫 %s.%s" % (domain, service)}
        if status == 404:
            return no("unknown_service", "HA 沒有這個服務")
        if status == 400:
            return no("bad_request", "HA 不接受這個呼叫（參數不對？）")
        return no("http_%d" % status, "HA 回了 %d" % status)

    # ---- subscribe（WebSocket，lazy）

    async def subscribe(self, args_ids):
        self._need_ready()
        ids = self._ids(args_ids)
        ok = [i for i in ids if self.can_read(i)]
        if len(self.watch | set(ok)) > MAX_WATCH:
            raise HaRpc("bad_args: 同時最多訂閱 %d 個實體" % MAX_WATCH)
        self.watch |= set(ok)
        self._ensure_watching()
        res = {"ok": len(ok) == len(ids), "watching": len(self.watch)}
        if len(ok) != len(ids):
            res["error"] = "not_allowed: 有 %d 個實體不在 [read] allow 名單裡，沒有訂閱" % (len(ids) - len(ok))
        return res

    def _ensure_watching(self):
        if self._task is None and self.watch:
            self._task = asyncio.ensure_future(self._watch_loop())

    async def _watch_loop(self):
        delay = 2.0
        while True:
            try:
                await self._watch_once()
            except asyncio.CancelledError:
                raise
            except wsclient.WsError as e:
                self.ws_state = "error"
                self.log("ha: websocket 中斷（%s）" % e)
            except HaError as e:
                self.ws_state = "error"
                self.log("ha: 補讀失敗（%s）" % e.code)
            except Exception as e:  # noqa: BLE001
                self.ws_state = "error"
                self.log("ha: watch 發生未預期的錯誤（%s）" % type(e).__name__)
            self.reconnects += 1
            if self.ws_state == "watching":
                delay = 2.0
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60.0)

    async def _watch_once(self):
        self.ws_state = "connecting"
        ws = await wsclient.WsClient.connect(self._creds.url + "/api/websocket", timeout=self.cfg["timeout_seconds"])
        try:
            msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
            if msg.get("type") != "auth_required":
                raise wsclient.WsError("HA 沒有要求認證")
            await ws.send_text(json.dumps({"type": "auth", "access_token": self._creds.token}))
            msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
            if msg.get("type") != "auth_ok":
                self.error = "HA 的 WebSocket 拒絕了憑證（HA_TOKEN 失效？）"
                raise wsclient.WsError("認證被拒絕")
            await ws.send_text(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "state_changed"}))
            msg = json.loads(await asyncio.wait_for(ws.recv(), 10))
            if msg.get("type") != "result" or not msg.get("success"):
                raise wsclient.WsError("HA 不接受訂閱")
            await self._resync()
            # watching means subscribed and resynced: the resync re-reads every
            # subscribed entity, so nothing that changed in between is lost (it
            # may arrive twice: once from the resync, once from the event stream).
            self.ws_state = "watching"
            ping_id = 1
            while True:
                try:
                    raw = await asyncio.wait_for(ws.recv(), 60)
                except asyncio.TimeoutError:
                    ping_id += 1
                    await ws.send_text(json.dumps({"id": ping_id, "type": "ping"}))
                    raw = await asyncio.wait_for(ws.recv(), 30)
                await self._on_message(raw)
        finally:
            await ws.close()

    async def _on_message(self, raw):
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if msg.get("type") != "event":
            return
        ev = msg.get("event") or {}
        if ev.get("event_type") != "state_changed":
            return
        d = ev.get("data") or {}
        eid, new = d.get("entity_id"), d.get("new_state")
        if eid not in self.watch:
            return
        ent = missing_entity(eid, "removed") if not new else entity_from_state({**new, "entity_id": eid})
        await self._emit(ent)

    async def _resync(self):
        """（重）連上之後補讀被訂閱的實體：和上次發過的比，有差異才發。"""
        for eid in sorted(self.watch):
            st = await self._fetch_state(eid)
            ent = missing_entity(eid, "not_found") if st is None else entity_from_state({**st, "entity_id": eid})
            if self._last.get(eid) is not None and self._last[eid] != _fingerprint(ent):
                await self._emit(ent)
            self._last.setdefault(eid, _fingerprint(ent))

    async def _emit(self, ent):
        self._last[ent["entity_id"]] = _fingerprint(ent)
        if self.on_change is not None:
            try:
                r = self.on_change(ent)
                if asyncio.iscoroutine(r):
                    await r
            except Exception as e:  # noqa: BLE001
                self.log("ha: 發布變化失敗（%s）" % type(e).__name__)

    # ---- 寫進 HA（C2；只准固定的兩種）

    async def post_state(self, entity_id, state, attributes):
        if not entity_id.startswith(EXPORT_PREFIX) or not ENTITY_RE.match(entity_id):
            raise ValueError("只能寫 %s*" % EXPORT_PREFIX)
        self._need_ready_plain()
        status, _ = await self._request("POST", "/api/states/" + entity_id, {"state": state, "attributes": attributes})
        if status not in (200, 201):
            raise HaError("http_%d" % status, "HA 回了 %d" % status)

    async def post_event(self, event_type, data):
        if event_type != EXPORT_EVENT:
            raise ValueError("只能發 %s" % EXPORT_EVENT)
        self._need_ready_plain()
        status, _ = await self._request("POST", "/api/events/" + event_type, data)
        if status not in (200, 201):
            raise HaError("http_%d" % status, "HA 回了 %d" % status)

    def _need_ready_plain(self):
        if self.error:
            raise HaError("not_configured", self.error)

    def start_export(self, client):
        """節點連上 Hub 後呼叫：依設定把指定節點的感測值與按鍵送進 HA。設定裡沒有節點就什麼都不做。回傳 Exporter 或 None。"""
        if not self.cfg["export_nodes"] or self.error:
            return None
        from hostnode import haexport
        if self.exporter is not None:
            self.exporter.stop()
        self.exporter = haexport.Exporter(self, client, self.cfg["export_nodes"], self.cfg["export_buttons"], clock=self.clock, log=self.log)
        self.exporter.start()
        return self.exporter

    async def close(self):
        if self.exporter is not None:
            await self.exporter.aclose()
            self.exporter = None
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None


# ---------------------------------------------------------------- 正式用與模擬場

def from_environment(log=None, warn=True):
    """正式用：讀 ha.toml 與憑證檔。設定或憑證有問題時回「壞掉的」來源（get／subscribe 帶白話原因），並往 stderr 講一次。"""
    def say(text):
        if warn:
            print("ha.entity：%s" % text, file=sys.stderr, flush=True)
    try:
        cfg = normalize_config(load_config_file())
    except ConfigError as e:
        say("設定檔有問題，這個能力暫時不能用：%s" % e)
        return HaSource.broken(str(e), log=log)
    try:
        creds = load_credentials(warn=say)
    except ConfigError as e:
        if "找不到" not in str(e):          # 沒有憑證檔只是還沒設定，不吵
            say("憑證有問題，這個能力暫時不能用：%s" % e)
        return HaSource(cfg, error="還沒設定 HA：%s" % e, log=log)
    return HaSource(cfg, creds, log=log)


# 都是憑空編的；要用自己家的編號試跑，寫在 ha-sandbox.toml（default_sandbox_path）
SANDBOX_STATES = {
    # 節點匯出的實體名稱規則：sensor.edgeweave_<節點名>_<temperature|humidity|battery>（hostnode/haexport.py）；這裡假裝有個叫 e1002-1 的節點
    "sensor.edgeweave_e1002_1_temperature": ("23.5", {"unit_of_measurement": "°C", "friendly_name": "EdgeWeave e1002-1 temperature", "device_class": "temperature"}),
    "sensor.edgeweave_e1002_1_humidity": ("52", {"unit_of_measurement": "%", "friendly_name": "EdgeWeave e1002-1 humidity", "device_class": "humidity"}),
    "light.desk": ("on", {"friendly_name": "Desk Light", "brightness": 180}),
    "light.bed": ("off", {"friendly_name": "Bed Light"}),
    "light.hall": ("on", {"friendly_name": "Hall Light", "brightness": 90}),
    "weather.forecast_home": ("partlycloudy", {"friendly_name": "Forecast Home", "temperature": 27, "humidity": 68, "temperature_unit": "°C"}),
}


SANDBOX_CONDITIONS = (("partlycloudy", 26, 19, 0), ("rainy", 20, 16, 4.1), ("cloudy", 19, 16, 0), ("partlycloudy", 22, 17, 0),
                      ("sunny", 25, 18, 0), ("cloudy", 23, 18, 0))


def sandbox_forecast(now):
    """模擬場的假預報：從 now 那天（本地日期）起六天，HA 的格式（datetime 是當天 00:00 加時區）。"""
    start = datetime.fromtimestamp(now).astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return [{"datetime": (start + timedelta(days=i)).isoformat(), "condition": c, "temperature": hi, "templow": lo, "precipitation": rain,
             "humidity": 70, "wind_speed": 10.0}
            for i, (c, hi, lo, rain) in enumerate(SANDBOX_CONDITIONS)]


class FixedHa(HaSource):
    """模擬場、小專案上線前的模擬檢查、vibe、demo 用：固定的假實體，不連任何網路，call 只改記憶體裡的狀態。
    這些場合跑的是還沒驗證過的 app，絕對不能讓它碰到主機真正的 HA。"""

    def __init__(self, states=None, allow=None, forecasts=None, **kw):
        states = states or SANDBOX_STATES
        if allow is None:                           # 沒指明＝假的燈都可以控制
            allow = [k for k in states if k.startswith("light.")]
        super().__init__(normalize_config({"call": {"allow": list(allow)}}), **kw)
        self.states = {k: {"state": v[0], "attributes": dict(v[1])} for k, v in states.items()}
        self.calls = []
        self.forecast_calls = 0                     # forecast 被問了幾次（測試看「開關關著就不碰 HA」）
        self.forecasts = forecasts                  # entity_id -> HA 格式的每日預報清單；沒給就用 sandbox_forecast（從「現在」起算六天）

    async def _fetch_forecast(self, eid, ftype):
        self.forecast_calls += 1
        if eid not in self.states:
            return None
        if self.forecasts is not None:
            return self.forecasts.get(eid)
        return sandbox_forecast(self.clock())

    async def _fetch_state(self, eid):
        st = self.states.get(eid)
        return None if st is None else {"entity_id": eid, "state": st["state"], "attributes": st["attributes"]}

    async def _call_service(self, domain, service, body):
        self.calls.append((domain, service, body))
        st = self.states.get(body["entity_id"])
        if st is None:
            return 404
        if service in ("turn_on", "turn_off"):
            st["state"] = service[5:]
        elif service == "toggle":
            st["state"] = "off" if st["state"] == "on" else "on"
        if body["entity_id"] in self.watch:
            await self._emit(entity_from_state({"entity_id": body["entity_id"], **st}))
        return 200

    def _ensure_watching(self):
        pass

    async def post_state(self, entity_id, state, attributes):
        raise HaError("not_configured", "模擬場不寫進 HA")

    async def post_event(self, event_type, data):
        raise HaError("not_configured", "模擬場不寫進 HA")


def sandbox_states(raw):
    """ha-sandbox.toml 的內容 → FixedHa 的 states；不合格整份拒絕。None（沒有檔案）→ 內建那組。檔案列的就是全部，不和內建的合併。"""
    if raw is None:
        return SANDBOX_STATES
    extra = set(raw) - {"states"}
    if extra:
        raise ConfigError("ha-sandbox.toml 有不認得的欄位：%s" % "、".join(sorted(extra)))
    table = raw.get("states")
    if not isinstance(table, dict) or not table:
        raise ConfigError("ha-sandbox.toml 要有 [states]，而且不能是空的")
    out = {}
    for eid, item in table.items():
        if not ENTITY_RE.match(eid):
            raise ConfigError("[states] 裡有不合格的 entity_id：%s（有句點的名字要加引號）" % eid)
        if not isinstance(item, dict) or set(item) - {"state", "attributes"} or not isinstance(item.get("state"), str) or not isinstance(item.get("attributes", {}), dict):
            raise ConfigError("%s 要寫成 { state = \"字串\", attributes = { … } }" % eid)
        out[eid] = (item["state"], item.get("attributes", {}))
    return out


def sandbox_source():
    """模擬場用的來源：ha-sandbox.toml 列的實體，沒有這個檔就用內建那組。檔案有問題時回「壞掉的」來源（帶白話原因），不拿別的東西頂替。"""
    try:
        return FixedHa(sandbox_states(_load_toml(default_sandbox_path(), "ha-sandbox.toml")))
    except ConfigError as e:
        print("ha.entity：模擬場的設定檔有問題，這個能力暫時不能用：%s" % e, file=sys.stderr, flush=True)
        return HaSource.broken(str(e))
