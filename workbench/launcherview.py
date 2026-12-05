"""工作台的「啟動器」頁：裝了啟動器的裝置（玩法／自家 app 共用同一套管理）的客戶端。

和 devicesview 一樣只走 Hub 的對外介面（RPC，cap＝launcher）：
- 動作：list／install／switch／remove 原封不動轉給 Hub（hub/launcher.py），Hub 當用戶端呼叫啟動器的區網 JSON API；
- Hub 回的是代碼，這裡寫成當下語言的白話；不熟悉的啟動器位址由使用者在頁面上填（工作台不記位址）。
"""
import asyncio

import i18n
from hub.client import RpcError
from workbench.httpd import HttpError, json_response


class LauncherView:
    def __init__(self, wb):
        self.wb = wb

    async def call(self, method, timeout=60.0, **args):
        from workbench.core import WorkbenchError
        c = self.wb.client
        try:
            return await c.rpc(c.hub_id, "launcher", method, args, timeout=timeout)
        except (RpcError, asyncio.TimeoutError, ConnectionError) as e:
            raise WorkbenchError("srv.live_silent", 503, method=method, why=e or "timeout") from None


def reason(lang, code):
    """Hub 回的代碼 → 當下語言的白話。"""
    key = "launch.err.%s" % code
    text = i18n.t(key, lang)
    return text if text != key else i18n.t("launch.err.other", lang)


def mount(wb, get, post):
    view = wb.launcher

    def launcher_arg(req, *names):
        a = req.json()
        out = {}
        for name in names:
            v = a.get(name)
            if not isinstance(v, str) or not v:
                raise HttpError(400, "srv.bad_launcher_args")
            out[name] = v
        return out

    def answer(req, r):
        if not r.get("ok"):
            text = reason(req.lang, r.get("code"))
            return json_response({"ok": False, "error": text, "code": r.get("code")}, 409)
        return json_response({k: v for k, v in r.items() if k != "ok"})

    @get("/api/launcher/apps")
    async def apps(req):
        launcher = req.arg("launcher")
        if not launcher:
            raise HttpError(400, "srv.bad_launcher_args")
        try:
            r = await view.call("list", launcher=launcher)
        except Exception as e:  # noqa: BLE001  接不到 Hub 也要回 JSON
            raise HttpError(503, "srv.live_silent") from e
        return answer(req, r)

    @post("/api/launcher/install")
    async def install(req):
        a = req.json()
        for name in ("launcher", "file", "sha256"):
            if not isinstance(a.get(name), str) or not a.get(name):
                raise HttpError(400, "srv.bad_launcher_args")
        if not isinstance(a.get("size"), int) or a["size"] <= 0:
            raise HttpError(400, "srv.bad_launcher_args")
        args = {k: a[k] for k in ("launcher", "file", "size", "sha256") if k in a}
        for k in ("name", "version", "source"):
            if isinstance(a.get(k), str) and a[k]:
                args[k] = a[k]
        try:
            r = await view.call("install", timeout=180.0, **args)
        except Exception as e:  # noqa: BLE001
            raise HttpError(503, "srv.live_silent") from e
        return answer(req, r)

    @post("/api/launcher/switch")
    async def switch(req):
        a = launcher_arg(req, "launcher", "id")
        try:
            r = await view.call("switch", timeout=180.0, **a)
        except Exception as e:  # noqa: BLE001
            raise HttpError(503, "srv.live_silent") from e
        return answer(req, r)

    @post("/api/launcher/remove")
    async def remove(req):
        a = launcher_arg(req, "launcher", "id")
        try:
            r = await view.call("remove", **a)
        except Exception as e:  # noqa: BLE001
            raise HttpError(503, "srv.live_silent") from e
        return answer(req, r)
