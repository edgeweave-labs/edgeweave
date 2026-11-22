"""工作台的「裝到裝置」：正式場 Hub（hub.deploy）的客戶端。

和工作台其他部分一樣只走 Hub 的對外介面（RPC，cap＝deploy）：
- 偵測：接上去的 Hub 有沒有 hub.deploy（正式場才有）。沒有就整組停用，介面白話說明原因；
- 狀態：定期（和有 deploy_* 事件時）把「正式場知道的裝置」和「每個上線的小專案的線上狀態」抓下來，
  變了就用 SSE 的 deploy 事件推給瀏覽器，也併進每台裝置的卡片（哪個小專案、哪一版、下次醒來）；
- 動作：check／deploy／rollback／stop／retry 原封不動轉給 Hub，結果（含為什麼不行）照樣回給瀏覽器；
- 讀回的畫面：用 Hub 的 evidence 方法取 PNG，工作台不碰正式場的狀態目錄；
- 螢幕排程（SPEC-SCREEN-SCHEDULE）：只讀顯示（schedule_get）——每個螢幕的時段、頁面、現在是哪一頁，併進裝置卡片；編輯用 weave deploy schedule，這裡先不做。
"""
import asyncio
import base64
import json

from hub.client import RpcError
from workbench import labels
from workbench.httpd import HttpError, Response, json_response

REFRESH_SECONDS = 5.0
ARGS = {"check": ("app", "version", "nodes", "recheck", "sim"),
        "deploy": ("app", "version", "nodes", "replace", "confirm", "recheck", "wait"),
        "rollback": ("app", "to", "replace", "wait"), "stop": ("app",), "retry": ("app", "wait")}
NO_DEPLOY = "這個工作台接的是模擬場，不是正式場，所以不能裝到真的裝置。要裝的話：先啟動正式場（bin/weave hub --production），再把工作台接上去（bin/weave --hub-file <狀態目錄>/hub.json ui）。"


class DeployView:
    def __init__(self, wb):
        self.wb = wb
        self.enabled = False
        self.nodes = []              # Hub 的 nodes 方法（去掉每次都會變的 wake_in_seconds）
        self.deployments = []        # Hub 的 status 方法
        self.schedules = []          # Hub 的 schedule_get 方法（去掉每分鐘都會變的欄位）；舊的正式場沒有這個方法就是空的
        self.now = None
        self._sig = None
        self._poke = asyncio.Event()

    # ------------------------------------------------------------------ 對 Hub 的呼叫

    async def call(self, method, timeout=180.0, **args):
        from workbench.core import WorkbenchError
        if not self.enabled:
            raise WorkbenchError(NO_DEPLOY, 409)
        try:
            return await self.wb.client.rpc(self.wb.client.hub_id, "deploy", method, args, timeout=timeout)
        except (RpcError, asyncio.TimeoutError, ConnectionError) as e:
            raise WorkbenchError("正式場沒有回應（%s）：%s" % (method, e or "逾時"), 503) from None

    def poke(self):
        self._poke.set()

    # ------------------------------------------------------------------ 狀態

        self.available = []          # Hub 的 status 方法：還沒上線的小專案
    async def refresh(self):
        """抓一次狀態。第一次也當作偵測：Hub 沒有 hub.deploy 就回 False，之後不再試。"""
        c = self.wb.client
        try:
            n = await c.rpc(c.hub_id, "deploy", "nodes", {}, timeout=15.0)
            st = await c.rpc(c.hub_id, "deploy", "status", {}, timeout=15.0)
        except (RpcError, asyncio.TimeoutError, ConnectionError):
            return self.enabled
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
        sig = json.dumps([nodes, deps, avail, schedules], sort_keys=True, ensure_ascii=False, default=str)
        self.now = st["now"]
        if sig != self._sig or first:
            self._sig = sig
            self.nodes, self.deployments, self.available, self.schedules = nodes, deps, avail, schedules
            self.wb._notify_nodes()
            self.wb._broadcast("deploy", self.payload())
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

    def payload(self):
        if not self.enabled:
            return {"enabled": False, "why": NO_DEPLOY}
        return {"enabled": True, "nodes": self.nodes, "deployments": self.deployments,
                "available": self.available, "schedules": self.schedules, "now": self.now}

    # ------------------------------------------------------------------ 併進裝置卡片

    def node_info(self, name):
        """正式場對這台裝置的描述＋現在在它上面跑的小專案。工作台不是接正式場，或正式場沒看過這台就是 None。"""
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
                runs.append({"app": d["app"], "version": d["version"], "short": d["short"], "subject": d["subject"],
                             "state": t["state"], "app_state": d["state"], "last_update": t["last_update"],
                             "evidence": ev.get("sha256"), "evidence_note": ev.get("note") or "",
                             "evidence_real": bool(ev.get("real_device")), "evidence_reason": ev.get("reason")})
        return {"kind": nv["kind"], "kind_label": nv["kind_label"], "real_device": nv["real_device"], "sleepy": nv["sleepy"],
                "asleep": nv["asleep"], "link": nv["link"], "next_wake_at": nv["next_wake_at"], "last_seen_at": nv["last_seen_at"],
                "runs": runs, "schedules": [x for x in self.schedules if x["node"] == name]}

    def offline_nodes(self, known):
        """正式場知道、但工作台的目錄裡現在沒有的裝置（睡覺中、離線）：照樣給首頁一張卡。"""
        if not self.enabled:
            return []
        out = []
        for n in self.nodes:
            if n["name"] in known:
                continue
            caps = [{"id": c["id"], "kind": c["kind"], "kind_zh": labels.kind_zh(c["kind"]), "spec_text": "", "spec": {},
                     "data": [], "methods": []} for c in n["caps"] if c["kind"] != "sim.control"]
            out.append({"name": n["name"], "board": n["board"], "board_name": self.wb.board_names.get(n["board"], n["board"]),
                        "mode": "sim" if n["kind"] == "sim" else "real", "online": False, "since": None, "removable": False,
                        "screens": [], "buttons": [], "touches": [], "sensors": [], "caps": caps, "wake": None,
                        "deploy": self.node_info(n["name"]), "kind": n["kind"], "kind_label": n["kind_label"],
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
            raise HttpError(400, "要有小專案名稱（app）")
        if "nodes" in out and not (isinstance(out["nodes"], list) and all(isinstance(x, str) for x in out["nodes"])):
            raise HttpError(400, "nodes 要是裝置名稱的清單")
        if "confirm" in out and not (isinstance(out["confirm"], list) and all(isinstance(x, str) for x in out["confirm"])):
            raise HttpError(400, "confirm 要是權限類別的清單")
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
        v = await dv.call("versions", app=app, limit=30)
        st = await dv.call("status", app=app)
        return json_response({"ok": v.get("ok", False), "message": v.get("message"), "versions": v.get("versions", []),
                              "dirty": v.get("dirty", False), "current": v.get("current"), "history": v.get("history", []),
                              "deployment": (st["deployments"] or [None])[0], "now": st["now"]})

    def action(method, path):
        @post(path)
        async def handler(req):
            r = await dv.call(method, **pick(req.json(), method))
            if method != "check":
                dv.poke()
            return json_response(r)
        return handler
    for m in ARGS:
        action(m, "/api/deploy/" + m)

    @get(r"/api/deploy/evidence/([^/]+)/([^/]+)\.png")
    async def evidence(req, app, node):
        r = await dv.call("evidence", app=app, node=node)
        if not r.get("ok"):
            raise HttpError(404, r.get("message") or "沒有讀回過的畫面")
        return Response(base64.b64decode(r["png_base64"]), 200, "image/png", {"Cache-Control": "max-age=86400, immutable"})

