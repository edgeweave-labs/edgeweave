"""工作台的「裝置」頁：Live Hub 的 hub.devices（hub/devices.py）的客戶端。

和 deployview 一樣只走 Hub 的對外介面（RPC，cap＝devices）：
- 偵測：接上去的 Hub 有沒有 hub.devices（有狀態目錄的 Live Hub 才有）。沒有就整頁用工作台自己看到的裝置（模擬 Hub）代替，不能改名也不能移除；
- 狀態：定期（和目錄／裝置事件時）抓一次 list，變了就用 SSE 的 devices 事件推給瀏覽器；
- 動作：rename／remove／restore 原封不動轉給 Hub；Hub 回的是代碼，這裡寫成當下語言的白話。
"""
import asyncio
import json

import i18n
from hub.client import RpcError
from workbench.httpd import HttpError, json_response

REFRESH_SECONDS = 5.0
EVENTS = {"directory", "device_renamed", "device_removed", "device_restored"}


class DevicesView:
    def __init__(self, wb):
        self.wb = wb
        self.enabled = False
        self.absent = False          # this Hub said that it has no hub.devices: nobody asks again
        self.devices, self.removed, self.retention_days = [], [], 30
        self.now = None
        self._sig = None
        self._poke = asyncio.Event()

    def poke(self):
        self._poke.set()

    async def call(self, method, timeout=30.0, **args):
        from workbench.core import WorkbenchError, hub_failed
        if not self.enabled:
            raise WorkbenchError("srv.no_devices_api", 409)
        c = self.wb.client
        try:
            return await c.rpc(c.hub_id, "devices", method, args, timeout=timeout)
        except (RpcError, asyncio.TimeoutError, ConnectionError) as e:
            raise hub_failed(method, e) from None

    async def refresh(self):
        """抓一次狀態。第一次也當作偵測：Hub 說它沒有 hub.devices 就記在 absent，之後不再試；這一次剛好失敗不算。"""
        from workbench.core import not_there
        c = self.wb.client
        try:
            r = await c.rpc(c.hub_id, "devices", "list", {}, timeout=20.0)
        except (RpcError, asyncio.TimeoutError, ConnectionError) as e:
            self.absent = not_there(e)
            return self.enabled
        self.absent = False
        first = not self.enabled
        self.enabled = True
        sig = json.dumps([r["devices"], r["removed"]], sort_keys=True, default=str)
        self.now = r["now"]
        if sig != self._sig or first:
            self._sig = sig
            self.devices, self.removed, self.retention_days = r["devices"], r["removed"], r["retention_days"]
            self.wb._broadcast("devices", lambda lang: self.payload())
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
            except Exception:  # noqa: BLE001  抓不到不能讓工作台掛掉
                pass

    def payload(self):
        if not self.enabled:
            return {"enabled": False}
        return {"enabled": True, "devices": self.devices, "removed": self.removed, "retention_days": self.retention_days, "now": self.now}


def reason(lang, code, name="", apps=""):
    """Hub 回的代碼 → 當下語言的白話。"""
    key = "dev.err.%s" % code
    text = i18n.t(key, lang, name=name, apps=apps, max=40)
    return text if text != key else i18n.t("dev.err.other", lang)


def mount(wb, get, post):
    dv = wb.devices

    def node_arg(req):
        a = req.json()
        node = a.get("node")
        if not isinstance(node, str) or not node:
            raise HttpError(400, "srv.bad_device_args")
        return a, node

    def answer(req, r, name):
        """Hub 的答覆 → 給瀏覽器的 JSON。不行的就用白話說原因（409）。"""
        if not r.get("ok"):
            apps = ", ".join(a["app"] for a in ((r.get("device") or {}).get("apps") or []))
            reasons = [reason(req.lang, w, name, apps) for w in ((r.get("device") or {}).get("why_not") or [])] if r.get("code") in ("online", "in_use", "scheduled") else []
            text = "; ".join(reasons) or reason(req.lang, r.get("code"), name, apps)
            return json_response({"ok": False, "error": text, "code": r.get("code"), "reasons": reasons}, 409)
        return json_response({"ok": True, "message": r.get("message"), "device": r.get("device"), "restorable_until": r.get("restorable_until")})

    @get("/api/devices")
    async def devices(req):
        await dv.refresh()
        return json_response(dv.payload())

    @post("/api/device/rename")
    async def rename(req):
        a, node = node_arg(req)
        r = await dv.call("rename", node=node, name=str(a.get("name") or ""))
        dv.poke()
        return answer(req, r, node)

    @post("/api/device/remove")
    async def remove(req):
        a, node = node_arg(req)
        r = await dv.call("remove", node=node)
        dv.poke()
        return answer(req, r, node)

    @post("/api/device/restore")
    async def restore(req):
        a, node = node_arg(req)
        r = await dv.call("restore", node=node)
        dv.poke()
        return answer(req, r, node)

    async def debug_rpc(req, node, method, args):
        """對節點呼叫 sys.debug（工作台是入口之一；by 先記來源：轉發標頭有就用它，沒有記 workbench）。"""
        c = wb.client
        info = c.find_node(node) if c is not None else None
        if info is None:
            return json_response({"ok": False, "error": i18n.t("dev.debug.no_node", req.lang, node=node)}, 409)
        caps = [x for x in info.get("caps", []) if x.get("kind") == "sys.debug"]
        if not caps:
            return json_response({"ok": False, "error": i18n.t("dev.debug.unsupported", req.lang, node=node)}, 409)
        methods = caps[0].get("methods") or []
        if methods and method not in methods:
            return json_response({"ok": False, "error": i18n.t("dev.debug.unsupported", req.lang, node=node)}, 409)
        try:
            r = await c.rpc(info["node_id"], caps[0]["id"], method, args, timeout=20.0)
        except (RpcError, TimeoutError, ConnectionError) as e:      # 節點睡著／連不上：白話回絕；其他的是這個程式自己的錯 (workbench/httpd.py)
            return json_response({"ok": False, "error": i18n.t("dev.debug.failed", req.lang, node=node, why=str(e)[:120])}, 409)
        return json_response({"ok": True, "result": r})

    @post("/api/device/debug")
    async def debug(req):
        a, node = node_arg(req)
        action = a.get("action")
        who = (req.headers.get("x-forwarded-for") or "workbench").split(",")[0].strip()[:31]
        if action == "status":
            return await debug_rpc(req, node, "status", {})
        if action == "on":
            args = {"by": who, "from": "workbench"}
            if isinstance(a.get("minutes"), (int, float)):
                args["minutes"] = int(a["minutes"])
            return await debug_rpc(req, node, "enable", args)
        if action == "off":
            return await debug_rpc(req, node, "disable", {"by": who, "from": "workbench"})
        return json_response({"ok": False, "error": i18n.t("dev.debug.bad_action", req.lang)}, 400)

    @get("/api/device/debug-log")
    async def debug_log(req):
        from hub import debuglog
        node = (req.query.get("node") or [""])[0]
        key = (req.query.get("key") or [None])[0]
        state_dir = (wb.info or {}).get("state_dir")
        if not state_dir:                       # 前景 Hub 的 hub.json 沒帶 state_dir 時用預設狀態目錄（和 CLI 同一個預設）
            try:
                from hub.deploystate import default_state_dir
                state_dir = str(default_state_dir())
            except Exception:  # noqa: BLE001 找不到就回空清單，面板會說還沒有
                state_dir = None
        if not node or not state_dir:
            return json_response({"ok": False, "sessions": [], "lines": []})
        rows = debuglog.read_sessions(state_dir, node)
        sessions = [{"key": r["key"], "boot": r.get("boot"), "at": r.get("at"), "lines": r.get("lines")} for r in rows]
        row = next((r for r in rows if r["key"] == key), rows[-1] if rows else None)
        lines = debuglog.read_log(state_dir, node, row["key"]) if row else None
        return json_response({"ok": True, "sessions": sessions, "key": row["key"] if row else None, "lines": lines or []})
