"""工作台的「安裝到裝置」：Live Hub（hub.deploy）的客戶端。

和工作台其他部分一樣只走 Hub 的對外介面（RPC，cap＝deploy）：
- 偵測：接上去的 Hub 有沒有 hub.deploy（Live Hub 才有）。沒有就整組停用，介面白話說明原因；
- 狀態：定期（和有 deploy_* 事件時）把「Live Hub 知道的裝置」和「每個安裝著的 App 的狀態」抓下來，
  變了就用 SSE 的 deploy 事件推給瀏覽器，也併進每台裝置的卡片（哪個 App、哪一版、下次醒來）；
- 動作：check／deploy／rollback／stop／retry／set_settings／remove 原封不動轉給 Hub，結果（含為什麼不行）照樣回給瀏覽器；
- 讀回的畫面：用 Hub 的 evidence 方法取 PNG，工作台不碰正式場的狀態目錄；
- 螢幕排程：只讀顯示（schedule_get）——每個螢幕的時段、頁面、現在是哪一頁，併進裝置卡片；編輯用 weave deploy schedule，這裡先不做。
"""
import asyncio
import base64
import json

from hub import apptext, msg, settingsdecl
from hub.client import RpcError
from workbench.httpd import HttpError, Response, json_response

REFRESH_SECONDS = 5.0
ARGS = {"check": ("app", "version", "nodes", "recheck", "sim"),
        "deploy": ("app", "version", "nodes", "replace", "confirm", "recheck", "wait"),
        "rollback": ("app", "to", "replace", "wait"), "stop": ("app", "nodes"), "retry": ("app", "wait"),
        "set_settings": ("app", "values", "reset"), "remove": ("app", "nodes", "delete_data")}


def hide_secrets(reply):
    """No secret-looking setting leaves for a browser: its values become None and its name goes into settings.secret, so the page can offer to replace it."""
    boxes = [reply, reply.get("check"), reply.get("deployment")] + list(reply.get("deployments") or [])
    for s in [b["settings"] for b in boxes if isinstance(b, dict) and isinstance(b.get("settings"), dict)]:
        parts = [p for p in ("defaults", "overrides", "effective") if isinstance(s.get(p), dict)]
        s["secret"] = sorted({k for p in parts for k, v in s[p].items() if settingsdecl.looks_secret(k, v)})
        for p in parts:
            s[p] = settingsdecl.masked(s[p])
        s["decls"] = {k: dict(d, default=None) if k in s["secret"] else d for k, d in (s.get("decls") or {}).items()}
    return reply


class DeployView:
    def __init__(self, wb):
        self.wb = wb
        self.enabled = False
        self.absent = False          # this Hub said that it has no hub.deploy: nobody asks again
        self.nodes = []              # Hub 的 nodes 方法（去掉每次都會變的 wake_in_seconds）
        self.available = []          # Hub 的 status 方法：還沒安裝的 App
        self.deployments = []        # Hub 的 status 方法
        self.drafts = []             # Hub 的 drafts 方法：工作資料夾的 App 在哪些模擬裝置上試跑
        self.schedules = []          # Hub 的 schedule_get 方法（去掉每分鐘都會變的欄位）；舊的正式場沒有這個方法就是空的
        self.now = None
        self._sig = None
        self._poke = asyncio.Event()

    # ------------------------------------------------------------------ 對 Hub 的呼叫

    async def call(self, method, timeout=180.0, lang=None, **args):
        from workbench.core import WorkbenchError, hub_failed
        if not self.enabled:
            raise WorkbenchError("srv.no_live", 409)
        if lang:
            args["lang"] = lang                  # the Hub writes its sentences (message, reasons) in the browser's language
        try:
            return hide_secrets(await self.wb.client.rpc(self.wb.client.hub_id, "deploy", method, args, timeout=timeout))
        except (RpcError, asyncio.TimeoutError, ConnectionError) as e:
            raise hub_failed(method, e) from None

    def poke(self):
        self._poke.set()

    # ------------------------------------------------------------------ 狀態

    async def refresh(self):
        """抓一次狀態。第一次也當作偵測：Hub 說它沒有 hub.deploy 就記在 absent，之後不再試；這一次剛好失敗不算。"""
        from workbench.core import not_there
        c = self.wb.client
        try:
            n = await c.rpc(c.hub_id, "deploy", "nodes", {}, timeout=15.0)
            st = hide_secrets(await c.rpc(c.hub_id, "deploy", "status", {}, timeout=15.0))
        except (RpcError, asyncio.TimeoutError, ConnectionError) as e:
            self.absent = not_there(e)
            return self.enabled
        self.absent = False
        first = not self.enabled
        self.enabled = True
        nodes = n["nodes"]
        for x in nodes:
            x.pop("wake_in_seconds", None)
        deps = st["deployments"]
        for d in deps:
            for t in d["targets"]:
                t.pop("wake_in_seconds", None)
        avail = st.get("available") or []
        try:
            schedules = (await c.rpc(c.hub_id, "deploy", "schedule_get", {}, timeout=15.0))["schedules"]
        except (RpcError, asyncio.TimeoutError, ConnectionError):
            schedules = []
        for x in schedules:
            x.pop("to_boundary_seconds", None)
            x["now"].pop("time", None)
        try:
            drafts = [{k: d.get(k) for k in ("app", "targets", "state", "since", "note", "command")} for d in (await c.rpc(c.hub_id, "deploy", "drafts", {}, timeout=15.0))["drafts"]]
        except (RpcError, asyncio.TimeoutError, ConnectionError):
            drafts = []
        sig = json.dumps([nodes, deps, avail, schedules, drafts], sort_keys=True, ensure_ascii=False, default=str)
        self.now = st["now"]
        if sig != self._sig or first:
            self._sig = sig
            self.nodes, self.deployments, self.available, self.schedules, self.drafts = nodes, deps, avail, schedules, drafts
            self.wb._broadcast("deploy", lambda lang: self.payload(lang))        # before the devices: their cards say what this holds
            self.wb._notify_nodes()
        return True

    async def loop(self):
        while True:
            try:
                await asyncio.wait_for(self._poke.wait(), REFRESH_SECONDS)
            except asyncio.TimeoutError:
                pass
            self._poke.clear()
            try:
                await self.refresh()
            except Exception:  # noqa: BLE001  狀態抓不到不能讓工作台掛掉
                pass

    def payload(self, lang=None):
        if not self.enabled:
            return {"enabled": False}
        return {"enabled": True, "nodes": self.nodes, "deployments": self._in_words(lang), "available": [apptext.localised(x, x["id"], lang) for x in self.available],
                "schedules": self.schedules, "drafts": [dict(d, note=d["note"] and msg.say(msg.load(d["note"]), lang)) for d in self.drafts], "now": self.now}

    def _in_words(self, lang):
        """The deployments with the sentences the Hub stores as codes (why an app stopped, notes on evidence) written in `lang`."""
        from hub.deploy import Deployer
        out = []
        for d in self.deployments:
            d = apptext.localised(d, d["app"], lang)
            if not lang:
                out.append(d)
                continue
            if d.get("fault"):
                d["fault"] = dict(d["fault"], reason=Deployer._fault_text(d["fault"], lang))
            d["targets"] = [dict(t, evidence=Deployer._ev_view(t.get("evidence"), lang)) for t in d["targets"]]
            out.append(d)
        return out

    def physical_devices(self):
        """The registered physical devices ([{name, board}]: what the live Hub knows as real hardware)."""
        return [{"name": n["name"], "board": n["board"]} for n in self.nodes if n.get("real_device") and n.get("board")]

    # ------------------------------------------------------------------ 併進裝置卡片

    def node_info(self, name):
        """Live Hub 對這台裝置的描述＋現在裝在它上面的 App。工作台不是接 Live Hub，或 Live Hub 沒看過這台就是 None。"""
        if not self.enabled:
            return None
        nv = next((n for n in self.nodes if n["name"] == name), None)
        if nv is None:
            return None
        runs = []
        for d in self.deployments:
            for t in d["targets"]:
                if t["node"] != name:
                    continue
                ev = t.get("evidence") or {}
                runs.append({"app": d["app"], "app_version": d.get("app_version"), "deployed_at": d.get("deployed_at"),
                             "version": d["version"], "short": d["short"], "subject": d["subject"],
                             "state": t["state"], "app_state": d["state"], "last_update": t["last_update"],
                             "evidence": ev.get("sha256"), "evidence_note": ev.get("note") or "",
                             "evidence_real": bool(ev.get("real_device")), "evidence_reason": ev.get("reason")})
        return {"kind": nv["kind"], "real_device": nv["real_device"], "fleet": bool(nv.get("fleet")), "owner": nv.get("owner"), "source": nv.get("source"), "sleepy": nv["sleepy"],
                "asleep": nv["asleep"], "link": nv["link"], "next_wake_at": nv["next_wake_at"], "last_seen_at": nv["last_seen_at"],
                "runs": runs, "drafts": [{"app": d["app"], "state": d["state"]} for d in self.drafts if name in d["targets"]],
                "schedules": [x for x in self.schedules if x["node"] == name]}

    def offline_nodes(self, known):
        """Live Hub 知道、但工作台的目錄裡現在沒有的裝置（睡覺中、離線）：照樣給首頁一張卡。"""
        if not self.enabled:
            return []
        out = []
        for n in self.nodes:
            if n["name"] in known:
                continue
            caps = [{"id": c["id"], "kind": c["kind"], "spec": {}, "data": [], "methods": []} for c in n["caps"] if c["kind"] != "sim.control"]
            out.append({"name": n["name"], "board": n["board"], "board_name": self.wb.board_names.get(n["board"], n["board"]),
                        "mode": "sim" if n["kind"] == "sim" else "real", "engine": n.get("engine"), "online": False, "since": None, "removable": False,
                        "screens": [], "buttons": [], "touches": [], "sensors": [], "caps": caps, "wake": None,
                        "deploy": self.node_info(n["name"]), "kind": n["kind"],
                        "real_device": n["real_device"]})
        return out


def mount(wb, get, post):
    """路由。get／post 是 server.build 的裝飾器（會把 WorkbenchError 轉成 HTTP 錯誤）。"""
    dv = wb.deploy

    def pick(a, method):
        out = {}
        for k in ARGS[method]:
            v = a.get(k)
            if v is not None:
                out[k] = v
        if not isinstance(out.get("app"), str) or not out["app"]:
            raise HttpError(400, "srv.app_needed")
        if "nodes" in out and not (isinstance(out["nodes"], list) and all(isinstance(x, str) for x in out["nodes"])):
            raise HttpError(400, "srv.nodes_list")
        if "confirm" in out and not (isinstance(out["confirm"], list) and all(isinstance(x, str) for x in out["confirm"])):
            raise HttpError(400, "srv.confirm_list")
        if not isinstance(out.get("values", {}), dict):
            raise HttpError(400, "srv.settings_values")
        if not (isinstance(out.get("reset", []), list) and all(isinstance(x, str) for x in out.get("reset", []))):
            raise HttpError(400, "srv.settings_reset")
        if not isinstance(out.get("delete_data", False), bool):
            raise HttpError(400, "srv.data_flag")
        return out

    @get("/api/deploy/state")
    async def state(req):
        await dv.refresh()
        return json_response(dv.payload())

    @get("/api/deploy/schedules")
    async def schedules(req):
        await dv.refresh()
        return json_response({"enabled": dv.enabled, "schedules": dv.schedules})

    @get(r"/api/deploy/app/([^/]+)")
    async def app_info(req, app):
        v = await dv.call("versions", lang=req.lang, app=app, limit=30)
        st = await dv.call("status", lang=req.lang, app=app)
        return json_response({"ok": v.get("ok", False), "message": v.get("message"), "versions": v.get("versions", []),
                              "dirty": v.get("dirty", False), "current": v.get("current"), "history": v.get("history", []),
                              "deployment": (st["deployments"] or [None])[0], "now": st["now"]})

    def action(method, path):
        @post(path)
        async def handler(req):
            r = await dv.call(method, lang=req.lang, **pick(req.json(), method))
            if method != "check":
                dv.poke()
            return json_response(r)
        return handler
    for m in ARGS:
        action(m, "/api/deploy/" + m)

    @get(r"/api/deploy/evidence/([^/]+)/([^/]+)\.png")
    async def evidence(req, app, node):
        r = await dv.call("evidence", lang=req.lang, app=app, node=node)
        if not r.get("ok"):
            raise HttpError(404, "srv.no_readback")
        return Response(base64.b64decode(r["png_base64"]), 200, "image/png", {"Cache-Control": "max-age=86400, immutable"})

