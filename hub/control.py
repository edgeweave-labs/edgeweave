"""hub.control：Hub 自己提供的管理介面（契約的 hub.control）。

對 Hub 呼叫 RPC（to＝Hub 的 node_id、cap＝"hub"）就能：看 trace 事件（長輪詢）、列出 apps 目錄、
啟動／停止／重啟 app、開關「存檔就重跑」。工作台（workbench/）和 CLI 都是它的客戶端，沒有別的後門。

只讀的方法（info、trace_since、apps_list、app_icon）不寫 trace：客戶端一直在輪詢，寫了就會自己叫醒自己。
會改變狀態的方法都寫 trace，而且過權限檢查點。
"""
import asyncio
import base64
import os
import time
import tomllib
from pathlib import Path

import contract
from contract import cbor
from hub import appicons, apptext
from hub.apphost import AppError, AppHost, load_app
from hub.appwatch import POLL as WATCH_POLL
from hub.appwatch import QUIET as WATCH_QUIET
from hub.appwatch import changed as _changed
from hub.appwatch import signature as _signature
from hub.blob import Blobs
from hub.devbind import DeviceBinder
from plugins import sources as plugin_sources
from link import message as M

TRACE_LIMIT_MAX = 2000
TRACE_PAGE_BYTES = 512 * 1024       # events in one answer of trace_since: it is one message (hub/hub.py MAX_PAYLOAD), and an event has a limit of its own (hub/trace.py)
WAIT_MAX = 25.0


class _Entry:
    def __init__(self, name, path, source=None):
        self.name, self.path, self.source = name, Path(path), source
        self.host = None
        self.wanted = False             # 使用者（或一開始的設定）要它跑；明確停止後是 False，檔案變動就不會再叫醒它
        self.last_error = None          # {"t", "where", "msg"}
        self.binds = {}                 # need 名 -> 最近一次 bind 事件
        self.started_t = None
        self.sig = None                 # 檔案簽章：{檔名: (mtime_ns, size)}
        self.pending = None             # (簽章, 第一次看到的時間)：檔案變了但還沒安靜下來
        self.lock = asyncio.Lock()


class HubControl:
    def __init__(self, hub, apps_dir, watch=False, poll=WATCH_POLL, quiet=WATCH_QUIET):
        """apps_dir：一個 app 資料夾（工作區的樣子：每個 app 是裡面的一個子資料夾），或 app 來源（plugins/appsource.py 的 AppSource）的清單（工作區、範例；排在前面的同名 app 優先）。"""
        self.hub = hub
        if isinstance(apps_dir, (list, tuple)):
            self.app_sources = list(apps_dir)
        else:
            self.app_sources = [plugin_sources.workspace_source(Path(apps_dir))]
        self.apps_dir = self.app_sources[0].dir if self.app_sources else Path(".")
        self.watch = watch
        self.poll, self.quiet = poll, quiet
        self.entries = {}
        self.extensions = {}            # RPC 的 cap 名 -> 處理者（有 handle_rpc(ep, req)）；正式場的 hub.deploy 掛在這裡。處理者可以有 kind（契約的能力種類）與 bindable＝True：app 就能 need 它（hub.apps）
        self._wake = set()
        self._tasks = set()
        self._watch_task = None
        self.c = contract.load()
        self.ck = contract.checker()
        hub.control = self
        self.extensions["bind"] = DeviceBinder(hub, self)         # 裝置上的 app 綁定能力（hub.bind）
        self.extensions["blob"] = Blobs(hub, self)                # 裝置的系統層送來的大資料（hub.blob）：一張畫面、一段錄音，之後帶著它的呼叫在這裡換回 bytes
        hub.trace.listeners.append(self._on_trace)
        if watch:
            self._ensure_watcher()

    # ------------------------------------------------------------ trace 事件

    def _on_trace(self, rec):
        for ev in list(self._wake):
            ev.set()
        app = rec.get("app")
        if app is None:
            return
        e = self.entries.get(app)
        if e is None:
            return
        kind = rec["ev"]
        if kind in ("app_error", "bind_failed"):
            e.last_error = {"t": rec["t"], "where": rec.get("where") or kind, "msg": rec.get("msg") or rec.get("reason", "")}
        elif kind == "app_exit" and rec.get("code") not in (0, None):
            tail = rec.get("stderr") or []
            e.last_error = {"t": rec["t"], "where": "exit", "msg": "結束碼 %s%s" % (rec["code"], "：" + tail[-1] if tail else "")}
        elif kind == "bind":
            e.binds[rec["need"]] = rec

    # ------------------------------------------------------------ apps 目錄

    def scan(self):
        """掃 apps 目錄，補上新出現的 app（有 app.toml 的子目錄）。"""
        for src in self.app_sources:
            for d in src.app_dirs():
                if d.name not in self.entries:
                    self.entries[d.name] = _Entry(d.name, d, src)
        return self.entries

    def _words(self, e):
        try:
            with open(e.path / "app.toml", "rb") as f:
                raw = tomllib.load(f)
        except (OSError, ValueError):
            raw = {}
        return {**apptext.declared(raw), "icon": appicons.describe(e.path, raw)}

    def _state(self, e):
        """stopped（沒在跑）／waiting（等必要的能力出現）／running／failed（啟動失敗或出錯結束）。"""
        h = e.host
        if h is None:
            return "failed" if (e.wanted and e.last_error) else "stopped"
        if getattr(h, "_waiting", False):
            return "waiting"
        if h.proc is not None and h.proc.returncode is None:
            le = e.last_error
            if le and le["where"] == "load" and e.started_t is not None and le["t"] >= e.started_t:
                return "failed"          # 行程活著，但 main.lua 載入時就出錯了，等於沒有跑起來
            return "running"
        if h.exit_code not in (None, 0):
            return "failed"
        if h.proc is None and e.wanted and e.last_error:       # 啟動就失敗（綁不到能力、找不到 weave-rt…）
            return "failed"
        return "stopped"

    def describe(self, e):
        state = self._state(e)
        item = {"id": e.name, **self._words(e), "state": state, "wanted": e.wanted,
                "since": e.started_t, "last_error": e.last_error, "needs": [], "problem": None, "unused": [],
                "source": e.source.describe() if e.source is not None else None}
        try:
            spec = load_app(e.path)
        except AppError as err:
            item["problem"] = str(err)
            item["state"] = "failed"
            return item
        for name, n in spec["needs"].items():
            try:
                avail = [c.node_name + "/" + c.id for c in self.hub.directory.query(n["kind"], n["where"])]
            except ValueError:
                avail = []
            b = e.binds.get(name)
            bound = list(b["bound"]) if (b and state in ("running",)) else []
            item["needs"].append({"name": name, "kind": n["kind"], "count": n["count"], "optional": n["optional"],
                                  "bound": bound, "available": avail,
                                  "missing": not avail and not n["optional"]})
            if state == "running":     # 啟動時綁定就固定了：之後才上線的能力要重啟才會用到
                new = [a for a in avail if a not in bound]
                if new and (n["count"] == "all" or not bound):
                    item["unused"] += new
        if state == "waiting":
            miss = [n["name"] for n in item["needs"] if n["missing"]]
            item["problem"] = "還缺少必要的能力：" + "、".join(miss) if miss else None
        return item

    # ------------------------------------------------------------ 啟動／停止

    def _emit(self, ev, app, **kw):
        self.hub.trace.emit(ev, app=app, **kw)

    async def _start_locked(self, e, reason):
        try:
            host = AppHost(self.hub, e.path)
        except AppError as err:
            e.host, e.wanted = None, True
            self._emit("app_error", e.name, where="load", msg=str(err))
            return False, str(err)
        e.host, e.wanted = host, True
        e.sig, e.pending = _signature(e.path), None
        e.started_t = self.hub.trace.now()
        self._emit("app_control", e.name, action="start", reason=reason)
        if host.needs_met():
            try:
                await host.start()
            except AppError as err:
                self._emit("app_error", e.name, where="start", msg=str(err))
                return False, str(err)
        else:
            host.start_when_ready()
        return True, None

    async def _stop_locked(self, e, reason, wanted=False):
        host = e.host
        e.wanted = wanted
        if host is not None:
            self._emit("app_control", e.name, action="stop", reason=reason)
            try:
                await host.stop()
            except Exception as err:  # noqa: BLE001  停不掉也不能讓 Hub 掛
                self._emit("app_error", e.name, where="stop", msg="%s: %s" % (type(err).__name__, err))

    async def start_app(self, name, reason="手動啟動"):
        e = self.scan().get(name)
        if e is None:
            return False, "沒有這個 app：%s" % name
        async with e.lock:
            if e.host is not None and (getattr(e.host, "_waiting", False) or (e.host.proc is not None and e.host.proc.returncode is None)):
                return True, None
            return await self._start_locked(e, reason)

    async def stop_app(self, name, reason="手動停止"):
        e = self.scan().get(name)
        if e is None:
            return False, "沒有這個 app：%s" % name
        async with e.lock:
            await self._stop_locked(e, reason)
        return True, None

    async def restart_app(self, name, reason="手動重新啟動"):
        e = self.scan().get(name)
        if e is None:
            return False, "沒有這個 app：%s" % name
        async with e.lock:
            await self._stop_locked(e, reason, wanted=True)
            return await self._start_locked(e, reason)

    def adopt(self, name, host):
        """把一個已經建好、由別處啟動的 AppHost 登記進來（weave hub --app 用），讓它也能被管理。"""
        e = self.scan().get(name) or _Entry(name, host.spec["dir"])
        self.entries[name] = e
        e.host, e.wanted = host, True
        e.sig = _signature(e.path)
        e.started_t = self.hub.trace.now()
        return e

    async def shutdown(self):
        """停掉所有 app 和監看（Hub 結束前呼叫）。"""
        self.close()
        for e in list(self.entries.values()):
            if e.host is not None:
                async with e.lock:
                    await self._stop_locked(e, "Hub 結束", wanted=False)

    def close(self):
        if self._watch_task is not None:
            self._watch_task.cancel()
            self._watch_task = None
        for t in list(self._tasks):
            t.cancel()
        if self._on_trace in self.hub.trace.listeners:
            self.hub.trace.listeners.remove(self._on_trace)
        if self.hub.control is self:
            self.hub.control = None
        binder = self.extensions.get("bind")
        if binder is not None and self.hub.devbind is binder:
            self.hub.devbind = None
            if binder.node_down in self.hub.node_down_hooks:
                self.hub.node_down_hooks.remove(binder.node_down)
        blobs = self.extensions.get("blob")
        if blobs is not None and blobs.node_down in self.hub.node_down_hooks:
            self.hub.node_down_hooks.remove(blobs.node_down)

    # ------------------------------------------------------------ 存檔就重跑

    def set_watch(self, on):
        self.watch = bool(on)
        if self.watch:
            self._ensure_watcher()
        return self.watch

    def _ensure_watcher(self):
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.ensure_future(self._watch_loop())

    async def _watch_loop(self):
        try:
            while True:
                await asyncio.sleep(self.poll)
                now = time.monotonic()
                for e in list(self.scan().values()):
                    try:
                        await self._watch_one(e, now)
                    except Exception as err:  # noqa: BLE001  一個 app 出事，監看不能停
                        self._emit("app_error", e.name, where="hub", msg="監看檔案時出錯：%s: %s" % (type(err).__name__, err))
        except asyncio.CancelledError:
            pass

    async def _watch_one(self, e, now):
        if e.lock.locked():
            return
        sig = _signature(e.path)
        if not (self.watch and e.wanted) or e.sig is None:
            e.sig, e.pending = sig, None
        elif sig == e.sig:
            e.pending = None
        elif e.pending is None or e.pending[0] != sig:
            e.pending = (sig, now)                 # 剛變動：等它安靜下來
        elif now - e.pending[1] >= self.quiet:
            old, e.sig, e.pending = e.sig, sig, None
            await self._reload(e, sig, old)

    async def _reload(self, e, sig, old=None):
        changed = _changed(sig, old)
        self._emit("app_reload", e.name, files=changed or ["?"])
        await self.restart_app(e.name, "檔案有變動")

    # ------------------------------------------------------------ RPC 入口（hub.py 的 _rpc_request 呼叫）

    def handle_rpc(self, ep, req):
        h = self.hub
        ext = self.extensions.get(req["cap"])
        if ext is not None:
            return ext.handle_rpc(ep, req)
        mdef = self.c["capabilities"]["hub.control"]["methods"].get(req["method"])
        err = None
        args = {}
        if req["cap"] != "hub":
            err = "no_such_capability: Hub 的能力 id 是 hub，不是 %s" % req["cap"]
        elif mdef is None:
            err = "no_such_method: hub.control 沒有方法 %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:                              # read-only methods pass the checkpoint too, but leave no trace event (clients poll them)
            err = h.permission_error(ep, "control", "hub.control", req["method"], app=req.get("app"), quiet=req["method"] in READ_ONLY)
        if err is not None:
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        task = asyncio.ensure_future(self._run(ep, req, args))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        method = req["method"]
        try:
            fn = getattr(self, "m_" + method)
            result = await (fn(args, ep) if method == "trace_since" else fn(args))
            h._send_reply(ep.node_id, req["id"], h.hub_id, True, result=result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error="internal: %s: %s" % (type(e).__name__, e))

    # ------------------------------------------------------------ 方法

    def _range(self):
        ev = self.hub.trace.events
        return (ev[0]["n"], ev[-1]["n"]) if ev else (1, 0)

    async def m_info(self, a):
        t = self.hub.trace
        first, last = self._range()
        return {"wall0": t.wall0, "now": t.now(), "first": first, "last": last,
                "rev": self.hub.directory.rev, "watch": self.watch}

    async def m_trace_since(self, a, ep=None):
        t = self.hub.trace
        limit = max(1, min(a["limit"], TRACE_LIMIT_MAX))
        wait = max(0.0, min(a["wait"], WAIT_MAX))
        evs = t.since(a["after"], limit)
        if not evs and wait > 0:
            ev = asyncio.Event()
            self._wake.add(ev)
            try:
                await asyncio.wait_for(ev.wait(), wait)
            except asyncio.TimeoutError:
                pass
            finally:
                self._wake.discard(ev)
            evs = t.since(a["after"], limit)
        first, last = self._range()
        scope = getattr(ep, "scope", None) if ep is not None else None
        if scope is not None:                              # the agent of vibe mode sees the events of its own app only (hub/scope.py)
            evs = [e for e in evs if scope.sees(e)]
        return {"events": self._page(evs), "first": first, "last": last}

    @staticmethod
    def _page(evs):
        """As many of the events, from the first, as one answer holds; the caller asks on from the last one it got."""
        room = TRACE_PAGE_BYTES
        for i, e in enumerate(evs):
            room -= len(cbor.dumps(e))
            if room < 0 and i:
                return evs[:i]
        return evs

    async def m_apps_list(self, a):
        return {"apps": [self.describe(e) for e in self.scan().values()]}

    async def m_app_icon(self, a):
        data = appicons.png(a["id"])
        return {"ok": True, "png_base64": base64.b64encode(data).decode("ascii")} if data is not None else {"ok": False}

    async def m_app_start(self, a):
        ok, err = await self.start_app(a["id"])
        return {"ok": ok, **({"error": err} if err else {})}

    async def m_app_stop(self, a):
        ok, err = await self.stop_app(a["id"])
        return {"ok": ok, **({"error": err} if err else {})}

    async def m_app_restart(self, a):
        ok, err = await self.restart_app(a["id"])
        return {"ok": ok, **({"error": err} if err else {})}

    async def m_watch(self, a):
        on = self.set_watch(a["on"])
        self.hub.trace.emit("watch", on=on)
        return {"ok": True, "on": on}


READ_ONLY = {"info", "trace_since", "apps_list", "app_icon"}
