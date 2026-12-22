"""app 執行器的 Hub 端：讀 app.toml、把 needs 綁到能力、啟動 weave-rt 行程、代 app 對 Hub 說話。

app 在 Hub 眼中是一個端點（AppEndpoint）：訂閱、RPC 都走和真節點一樣的 broker／權限檢查點／trace，
只是不經過網路。app 出錯（Lua 錯誤、場景被拒、行程掛掉）都只進 trace，不影響 Hub。
"""
import asyncio
import json
import os
import tomllib
from collections import deque
from pathlib import Path

import contract
from contract import cbor
from contract.types import is_version
from hub import apptext, binding, deployplan, ids, msg, perms
from hub.hub import Endpoint
from hub import settingsdecl
from link import message as M
from scene.binding import lib as scene_lib
from tools import appicon

ROOT = Path(__file__).resolve().parent.parent
RT_PATH = ROOT / "build" / "weave-rt"
debounce_default = 0.6
NEED_KEYS = {"kind", "count", "optional", "where"}
REPLAY_FREE_KINDS = ("input.",)       # 輸入裝置（觸控、實體鍵）的 event 是一下一下的事件，不是狀態：新訂閱者不補 broker 記著的最後一筆
STORE_MAX_BYTES = 256 * 1024          # 一個 app 的 weave.store 整份 JSON 最大這麼多


LINE_MAX = 64 * 1024 * 1024         # the longest line of weave-rt that is read; it sends none that is longer (MAX_OUT_LINE of runtime/rt_linux.c in the SDK)
STDERR_LINE = 2000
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


class AppEndpoint(Endpoint):
    kind = "app"
    role = perms.APP

    def __init__(self, host, app_id, prefix="app"):
        super().__init__(ids.node_id_for(prefix + ":" + app_id), prefix + ":" + app_id)
        self.host = host

    def send_deliver(self, did, source_id, topic, payload):
        self.host.on_deliver(self, did, source_id, topic, payload)


class AppHost:
    def __init__(self, hub, app_dir, rt_path=RT_PATH, budget=None, virtual_clock=False, select=None, store_dir=None, endpoint_prefix="app"):
        """store_dir：weave.store 的存放目錄（每個 app 一個 <app id>.json，原子寫入，Hub 重啟之後還在）；
        沒給＝只存在記憶體裡（沙箱、預先驗證、一般測試：不碰任何真的檔案）。
        endpoint_prefix：Hub 眼中這個 app 的名字是 <prefix>:<app id>（安裝的版本是 app，草稿是 draft：同一個 app 的兩份可以同時跑）。"""
        self.hub = hub
        self.store_dir = Path(store_dir) if store_dir else None
        self.store = {}
        self.select = select       # 正式場用：select(need 名, need, 候選能力) -> 實際可以綁的能力（只綁上線的那幾台）；沒給＝全部候選
        self.virtual_clock = virtual_clock
        self.spec = load_app(app_dir)
        self.rt_path = Path(rt_path)
        self.budget = budget
        self.ep = AppEndpoint(self, self.spec["id"], endpoint_prefix)
        self.ck = contract.checker(lenient=True)
        self.T = hub.T
        self.handles = {}          # handle -> CapRef
        self.sub_map = {}          # (source node_id, topic) -> [(handle, data name)]
        self.replay_skip = {}      # (source node_id, topic) -> 訂閱當下 broker 記著的最後一筆（輸入事件的補送，第一筆相同的送達要丟掉）
        self.lost = set()
        self.proc = None
        self.stderr_tail = deque(maxlen=40)      # lines of at most STDERR_LINE bytes
        self._tasks = []
        self.exited = asyncio.Event()
        self.exit_code = None

    # ------------------------------------------------------------ 綁定

    def bind(self):
        t = self.hub.trace
        result, handle = {}, 0
        for name, n in self.spec["needs"].items():
            try:
                found = self.hub.directory.query(n["kind"], n["where"])
            except ValueError as e:
                raise AppError(msg.T("app.need_where", name=name, err=e)) from None
            found = binding.order(found)
            if self.select is not None:
                found = self.select(name, n, found)
            if not found and not n["optional"]:
                t.emit("bind_failed", node_id=self.ep.node_id, app=self.spec["id"], need=name, kind=n["kind"],
                       reason="能力池裡沒有符合的能力")
                raise AppError(msg.T("app.need_none", name=name, kind=n["kind"]))
            chosen, multiple = binding.pick(found, n)
            caps = []
            for c in chosen:
                handle += 1
                self.handles[handle] = c
                caps.append((handle, c))
            result[name] = caps
            t.emit("bind", node_id=self.ep.node_id, app=self.spec["id"], need=name, kind=n["kind"], count=n["count"],
                   optional=n["optional"], bound=["%s/%s" % (c.node_name, c.id) for _, c in caps],
                   multiple_candidates=multiple,
                   candidates=["%s/%s" % (c.node_name, c.id) for c in found] if multiple else None,
                   rule="多個符合時取 node_id 最小的" if multiple else None)
        return result

    def _init_message(self, bound):
        c = contract.load()
        needs = {}
        for name, caps in bound.items():
            lst = []
            for handle, cap in caps:
                cdef = c["capabilities"][cap.kind]
                lst.append({"handle": handle, "node": cap.node_name, "id": cap.id, "kind": cap.kind, "spec": cap.spec,
                            "data": list(cap.data), "methods": {m: list(cdef["methods"][m]["args"]) for m in cap.methods}})
            needs[name] = {"count": self.spec["needs"][name]["count"], "optional": self.spec["needs"][name]["optional"],
                           "caps": lst}
        return {"op": "init", "app": self.spec["id"], "needs": needs, "metrics": scene_lib().all_metrics(),
                "settings": self.spec["settings"], "store": self.store}

    # ------------------------------------------------------------ 啟動／結束

    def needs_met(self):
        for name, n in self.spec["needs"].items():
            if n["optional"]:
                continue
            found = self.hub.directory.query(n["kind"], n["where"])
            if self.select is not None:
                found = self.select(name, n, binding.order(found))
            if not found:
                return False
        return True

    def start_when_ready(self, debounce=0.6):
        """所有必要的能力都在池子裡之後才啟動（等一小段時間，讓一批同時上線的節點都到齊；
        啟動之後綁定就固定了，之後才上線的選用能力要重啟 app 才會用到）。"""
        self._waiting = True
        self.hub.listeners.append(self._maybe_start)
        self._maybe_start()

    def _maybe_start(self):
        if not getattr(self, "_waiting", False) or not self.needs_met():
            return
        if getattr(self, "_timer", None):
            self._timer.cancel()
        self._timer = asyncio.get_event_loop().call_later(debounce_default, lambda: asyncio.ensure_future(self._do_start()))

    async def _do_start(self):
        if not self._waiting:
            return
        self._waiting = False
        if self._maybe_start in self.hub.listeners:
            self.hub.listeners.remove(self._maybe_start)
        try:
            await self.start()
        except AppError as e:
            self.hub.trace.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="start", msg=str(e))

    async def start(self):
        if not self.rt_path.exists():
            raise AppError(msg.T("app.no_runtime", path=self.rt_path))
        bound = self.bind()
        self._load_store()
        self.hub.register_app(self.ep)
        self.hub.listeners.append(self._on_directory_change)
        args = [str(self.rt_path), str(self.spec["dir"] / "main.lua")]
        if self.budget:
            args += ["--budget", str(self.budget)]
        if self.virtual_clock:
            args += ["--virtual-clock"]
        self.proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=LINE_MAX)
        self._tasks = [asyncio.ensure_future(self._read_loop()), asyncio.ensure_future(self._drain_stderr())]
        self.hub.trace.emit("app_start", node_id=self.ep.node_id, app=self.spec["id"], pid=self.proc.pid)
        self._send(self._init_message(bound))

    def advance(self, seconds):
        """把 app 的虛擬時鐘撥快 seconds 秒（只有 virtual_clock=True 時有用；測試用，不等真的時間）。
        回呼的後續（RPC 回覆之類）是非同步的，呼叫端要自己等 trace 靜下來。"""
        if not self.virtual_clock:
            raise AppError(msg.T("app.advance"))
        self._send({"op": "advance", "seconds": seconds})

    async def stop(self):
        self._waiting = False
        if getattr(self, "_timer", None):
            self._timer.cancel()
        if self._maybe_start in self.hub.listeners:
            self.hub.listeners.remove(self._maybe_start)
        if self.proc and self.proc.returncode is None:
            self._send({"op": "quit"})
            try:
                await asyncio.wait_for(self.proc.wait(), 1.5)
            except asyncio.TimeoutError:
                self.proc.terminate()
                try:
                    await asyncio.wait_for(self.proc.wait(), 1.5)
                except asyncio.TimeoutError:
                    self.proc.kill()
                    await self.proc.wait()
        if self._tasks:                       # 讓讀取迴圈把 app_exit 寫進 trace 再收尾
            try:
                await asyncio.wait_for(asyncio.shield(self._tasks[0]), 1.0)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        for t in self._tasks:
            t.cancel()
        if self._on_directory_change in self.hub.listeners:
            self.hub.listeners.remove(self._on_directory_change)
        self._finish()

    def _finish(self):
        if self.ep.online:
            self.hub.unregister_app(self.ep)
        self.exited.set()

    # ------------------------------------------------------------ 和 weave-rt 的行式訊息

    def _send(self, msg):
        if self.proc is None or self.proc.stdin is None or self.proc.returncode is not None:
            return
        try:
            self.proc.stdin.write(cbor.dumps(msg).hex().encode() + b"\n")
        except (BrokenPipeError, ConnectionResetError):
            pass

    async def _drain_stderr(self):
        try:
            while True:
                try:
                    line = await self.proc.stderr.readline()
                except ValueError:                  # longer than LINE_MAX: that piece is gone, what comes after it is read
                    continue
                if not line:
                    return
                self.stderr_tail.append(line[:STDERR_LINE].decode("utf-8", "replace").rstrip())
        except asyncio.CancelledError:
            pass

    async def _read_loop(self):
        t = self.hub.trace
        try:
            while True:
                try:
                    line = await self.proc.stdout.readline()
                except ValueError:
                    self._line_too_long()
                    break
                if not line:
                    break
                try:
                    msg = _strkeys(cbor.loads(bytes.fromhex(line.decode().strip())))
                    self._handle(msg)
                except Exception as e:  # noqa: BLE001  app 送來的東西再怪，Hub 也不能掛
                    t.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="hub",
                           msg="處理 app 訊息失敗：%s: %s" % (type(e).__name__, e))
        except asyncio.CancelledError:
            return
        code = await self.proc.wait()
        self.exit_code = code
        t.emit("app_exit", node_id=self.ep.node_id, app=self.spec["id"], code=code,
               stderr=list(self.stderr_tail)[-5:])
        self._finish()

    def _line_too_long(self):
        """The process sent a line longer than LINE_MAX. What it said is lost, and what comes next is the rest of it: the process is ended, with the reason in the trace and as the last
        words of its exit (hub/deploy.py shows those), instead of an app that says it runs and that nobody hears."""
        why = msg.M("app.line_long", mb=LINE_MAX // (1024 * 1024))
        self.hub.trace.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="hub", msg=why)
        self.stderr_tail.append(why)
        if self.proc.returncode is None:
            self.proc.kill()

    def _handle(self, msg):
        op = _s(msg.get("op"))
        t = self.hub.trace
        if op == "log":
            t.emit("app_log", node_id=self.ep.node_id, app=self.spec["id"], msg=_s(msg.get("msg")))
        elif op == "error":
            t.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where=_s(msg.get("where")),
                   msg=_s(msg.get("msg")))
        elif op == "store_set":
            self._store_set(msg)
        elif op == "subscribe":
            self._subscribe(msg)
        elif op == "call":
            self._call(msg)
        else:
            t.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="hub", msg="不認得的 op：%r" % (op,))

    # ------------------------------------------------------------ weave.store（app 的持久化小設定）

    @property
    def store_path(self):
        return self.store_dir / (self.spec["id"] + ".json") if self.store_dir else None

    def _load_store(self):
        """啟動時讀一次。檔案不存在＝全新；壞了（不是 JSON、不是物件）＝用空的（預設值），留一筆 app_log，下一次 set 會寫成好的。"""
        self.store = {}
        p = self.store_path
        if p is None or not p.exists():
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("最外層不是物件")
            self.store = data
        except (OSError, ValueError) as e:
            self.hub.trace.emit("app_log", node_id=self.ep.node_id, app=self.spec["id"],
                                msg="設定檔 %s 讀不了（%s），這一輪用預設值" % (p, e))

    def _store_set(self, msg):
        key = _s(msg.get("key"))
        err = lambda text: self.hub.trace.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="store", msg=text)  # noqa: E731
        if not key or len(key) > 64 or not all(c.isascii() and (c.isalnum() or c in "_.:-") for c in key):
            err("weave.store.set 的 key 不合法：%r" % (key,))
            return
        value = _plain(msg.get("value"))
        if value is None:
            self.store.pop(key, None)
        else:
            self.store[key] = value
        p = self.store_path
        if p is None:
            return
        try:
            raw = json.dumps(self.store, ensure_ascii=False, indent=1, sort_keys=True)
            if len(raw.encode("utf-8")) > STORE_MAX_BYTES:
                raise ValueError("整份超過 %d KB" % (STORE_MAX_BYTES // 1024))
            p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = p.with_name(p.name + ".tmp-%d" % os.getpid())
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        except (OSError, ValueError) as e:
            err("設定存不下來（%s）：%s" % (p, e))

    def _subscribe(self, msg):
        cap = self.handles.get(msg.get("handle"))
        name = _s(msg.get("name"))
        if cap is None or name not in cap.data:
            self.hub.trace.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="subscribe",
                                msg="沒有這個數據點：%s" % name)
            return
        key = (cap.node_id, cap.data[name])
        self.sub_map.setdefault(key, []).append((msg["handle"], name))
        if cap.kind.startswith(REPLAY_FREE_KINDS) and key in self.hub.broker.retained and key not in self.replay_skip:
            self.replay_skip[key] = self.hub.broker.retained[key]
        st = self.hub.subscribe(self.ep, cap.node_id, cap.data[name], 0, M.QUEUE_LATEST)
        if st != M.ACK_ACCEPTED:
            self.hub.trace.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="subscribe",
                                msg="訂閱 %s/%s 被拒絕：%s" % (cap.node_name, name, M.ACK_NAMES[st]))

    def _call(self, msg):
        rid = msg.get("id")
        cap = self.handles.get(msg.get("handle"))

        def fail(text):
            self._send({"op": "reply", "id": rid, "ok": False, "error": text})

        method = _s(msg.get("method"))
        if cap is None or method not in cap.methods:
            fail("no_such_method: %s" % method)
            return
        mdef = contract.load()["capabilities"][cap.kind]["methods"][method]
        try:
            args = self.ck.fields(mdef["args"], msg.get("args") or {}, "args")
        except ValueError as e:
            self.hub.trace.emit("rpc_request", node_id=self.ep.node_id, status="failed", caller=self.ep.name,
                                target=cap.node_name, cap=cap.id, method=method, rpc=rid, error="bad_args: %s" % e)
            fail("bad_args: %s" % e)
            return
        req = {"id": rid, "to": cap.node_id, "cap": cap.id, "method": method, "args": args}
        st = self.hub.publish(self.ep, self.T["rpc_request"], cbor.dumps(req))
        if st != M.ACK_ACCEPTED:
            fail("rejected: Hub 拒絕了請求（%s）" % M.ACK_NAMES[st])

    # ------------------------------------------------------------ Hub 送來的

    def on_deliver(self, ep, did, source_id, topic, payload):
        self.hub.ack(ep, did)          # app 端點自己收下，不需要重送
        if topic != self.T["rpc_reply"] and self._filtered(ep, source_id, topic):
            return                     # 被平台擋下的數據（螢幕排程借走的換頁鍵、不是目前這頁的鍵）：這個 app 看不到
        try:
            if topic == self.T["rpc_reply"]:
                rep = cbor.loads(payload)
                out = {"op": "reply", "id": rep["id"], "ok": rep["ok"]}
                if rep["ok"]:
                    out["result"] = rep.get("result") or {}
                else:
                    out["error"] = rep.get("error", "unknown")
                self._send(out)
                return
            key = (source_id, topic)
            if key in self.replay_skip and self.replay_skip.pop(key) == payload:
                return                 # 輸入事件的補送（訂閱時 broker 給的最後一筆舊事件）：app 只處理啟動之後才發生的
            value = cbor.loads(payload)
            for handle, name in self.sub_map.get(key, []):
                self._send({"op": "data", "handle": handle, "name": name, "value": value})
        except Exception as e:  # noqa: BLE001
            self.hub.trace.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="hub",
                                msg="轉交 Hub 訊息失敗：%s" % e)

    def _filtered(self, ep, source_id, topic):
        for f in self.hub.deliver_filters:
            try:
                if f(ep, source_id, topic):
                    return True
            except Exception as e:  # noqa: BLE001  過濾器壞掉不能讓 app 收不到東西
                self.hub.trace.emit("app_error", node_id=self.ep.node_id, app=self.spec["id"], where="hub", msg="過濾器出錯：%s" % e)
        return False

    def _on_directory_change(self):
        for handle, cap in self.handles.items():
            node = self.hub.directory.nodes.get(cap.node_id)
            here = node is not None and any(d["id"] == cap.id for d in node["caps"])
            if handle in self.lost:
                if here:
                    # 會睡覺的節點醒來重新連上：同一個能力回來了，handle 繼續用（規格以新的宣告為準）
                    self.lost.discard(handle)
                    fresh = [c for c in self.hub.directory.query(cap.kind, node=cap.node_id) if c.id == cap.id]
                    if fresh:
                        self.handles[handle] = fresh[0]
                    self.hub.trace.emit("app_cap_found", node_id=self.ep.node_id, app=self.spec["id"],
                                        cap="%s/%s" % (cap.node_name, cap.id))
                    self._send({"op": "found", "handle": handle})
                continue
            if not here:
                self.lost.add(handle)
                self.hub.trace.emit("app_cap_lost", node_id=self.ep.node_id, app=self.spec["id"],
                                    cap="%s/%s" % (cap.node_name, cap.id))
                self._send({"op": "lost", "handle": handle})


def _s(v):
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return v if isinstance(v, str) else repr(v)


def _plain(v):
    """app 送來的值轉成能存成 JSON 的樣子：bytes（Lua 字串）→ str、key 一律字串。"""
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, dict):
        return {(k.decode("utf-8", "replace") if isinstance(k, bytes) else str(k)): _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def _strkeys(v):
    """Lua 的字串都是 bytes；map 的 key 一律轉成 str（值留著，之後依契約型別再轉）。"""
    if isinstance(v, dict):
        return {(k.decode("utf-8", "replace") if isinstance(k, bytes) else k): _strkeys(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_strkeys(x) for x in v]
    return v
