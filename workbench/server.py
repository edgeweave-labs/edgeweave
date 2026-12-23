"""工作台的 HTTP 介面：把 core.Workbench 變成網址。畫面和事件都是從它來，這裡不碰 Hub。"""
from pathlib import Path

import i18n
from workbench import addview, boardapi, boardlist, deployview, devicesview, launcherview, part, serialview
from workbench.core import Workbench, WorkbenchError
from workbench.httpd import HttpError, Response, Server, Stream, json_response

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"


def build(wb: Workbench, host="127.0.0.1", port=0, allow_hosts=(), front=None, vibe=True):
    """vibe=False: the home page is served without the "say one sentence" box (/vibe.json names no scripts, so
    vibe.js is not loaded, window.Vibe stays missing and home.js renders no vibe entry; /api/vibe/* is not mounted either)."""
    srv = Server(host, port, allow_hosts, STATIC, front, vibe=vibe)

    def wrap(fn):
        async def inner(req, *a):
            try:
                return await fn(req, *a)
            except WorkbenchError as e:
                raise HttpError(e.status, str(e), **e.params) from None
        return inner

    def get(pattern):
        def deco(fn):
            return srv.route("GET", pattern)(wrap(fn))
        return deco

    def post(pattern):
        def deco(fn):
            return srv.route("POST", pattern)(wrap(fn))
        return deco

    def png(data):
        return Response(data, 200, "image/png")

    # ---------------------------------------------------------------- 讀

    @get(r"/i18n/([A-Za-z-]+)\.json")
    async def catalog(req, lang):
        """The words for the browser (every key except the command line's)."""
        if lang not in i18n.LANGS:
            raise HttpError(404, "srv.not_found", path=lang)
        return json_response({k: v for k, v in i18n.catalog(lang).items() if not k.startswith("cli.")})

    @get("/api/state")
    async def state(req):
        return json_response(wb.state_payload(req.lang))

    @get("/api/boards")
    async def boards(req):
        return json_response({"boards": boardlist.board_list(wb.boards_dir)})

    @get("/api/timeline")
    async def timeline(req):
        return json_response({"items": wb.timeline_view(req.number("limit", 500, least=1), req.lang)})

    @get(r"/api/event/(\d+)")
    async def event(req, n):
        raw = wb.raw_event(int(n))
        if raw is None:
            raise HttpError(404, "srv.event_gone")
        return json_response(raw)

    @get(r"/api/node/([^/]+)")
    async def node(req, name):
        d = wb.node_detail(name)
        if d is None:
            raise HttpError(404, "srv.no_device", name=name)
        return json_response(d)

    @get(r"/api/app/([^/]+)")
    async def app(req, app_id):
        d = wb.app_detail(app_id, req.lang)
        if d is None:
            raise HttpError(404, "srv.no_app", name=app_id)
        return json_response(d)

    @get(r"/api/icon/([0-9a-f]+)\.png")
    async def app_icon(req, key):
        """The icon that a row of an app list names (`icon.id`, hub/appicons.py). The id is the content, so a browser may keep it."""
        data = await wb.app_icon(key)
        if data is None:
            raise HttpError(404, "srv.not_found", path=req.path)
        return Response(data, 200, "image/png", {"Cache-Control": "max-age=86400, immutable"})

    @get(r"/api/screen/([^/]+)/([^/]+)\.png")
    async def screen_latest(req, node, cap):
        sc = wb.screens.get((node, cap))
        if sc is None or sc.last is None:
            raise HttpError(404, "srv.no_screen_yet")
        return png(sc.last.png)

    @get(r"/api/screen/([^/]+)/([^/]+)/(\d+)\.png")
    async def screen_frame(req, node, cap, i):
        sc = wb.screens.get((node, cap))
        f = sc.find(int(i)) if sc else None
        if f is None:
            raise HttpError(404, "srv.frame_gone")
        return Response(f.png, 200, "image/png", {"Cache-Control": "max-age=86400, immutable"})

    @get(r"/api/rejected/(\d+)")
    async def rejected(req, rid):
        r = wb.rejection(int(rid), req.lang)
        if r is None:
            raise HttpError(404, "srv.rejected_gone")
        return json_response({"id": r["id"], "node": r["node"], "app": r["app"], "wall": r["wall"], "error": r["error"],
                              "info": r["info"], "png": "/api/rejected/%d.png" % r["id"],
                              "screen": {"width": r["spec"]["width"], "height": r["spec"]["height"]}})

    @get(r"/api/rejected/(\d+)\.png")
    async def rejected_png(req, rid):
        r = wb.rejection(int(rid))
        if r is None:
            raise HttpError(404, "srv.rejected_gone")
        return Response(r["png"], 200, "image/png", {"Cache-Control": "max-age=86400, immutable"})

    @get("/api/events")
    async def events(req):
        s = Stream(req.lang)
        wb.add_stream(s)
        s.send(wb.state_payload(req.lang), "hello")
        return s

    # ---------------------------------------------------------------- 寫

    @post("/api/app")
    async def app_action(req):
        a = req.json()
        await wb.app_action(str(a.get("id")), str(a.get("action")))
        return json_response({"ok": True})

    @post("/api/watch")
    async def watch(req):
        r = await wb.set_watch(bool(req.json().get("on")))
        return json_response({"ok": True, "on": r["on"]})

    @get("/parts.json")
    async def part_list(req):
        return json_response(part.listing())

    @get(r"/part/([a-z0-9_]+)/([\w.-]+)")
    async def part_file(req, plugin_id, name):
        f = part.file(plugin_id, name)
        if f is None:
            raise HttpError(404, "srv.not_found", path=name)
        return Response(f[0], 200, f[1])

    for one in part.parts():
        one.mount(wb, get, post)
    deployview.mount(wb, get, post)       # 安裝到裝置（接的是 Live Hub 才有用）
    devicesview.mount(wb, get, post)      # 我的裝置：改名、移除、復原（接的是 Live Hub 才有用）
    launcherview.mount(wb, get, post)     # 啟動器裝置的 app：列出、安裝、切換、刪除（接的是 Live Hub 才有用）
    boardapi.mount(wb, get, post)         # 型號庫：列表、單一型號、驗證、匯入、用 AI 產生
    addview.mount(wb, get, post)          # 加入裝置的三個步驟（cli/adddevice.py）
    async def hub_decode(text):
        """當機文字交給 Hub 的 hub.serial.decode；工作台不找 ELF。"""
        c = wb.client
        return await c.rpc(c.hub_id, "serial", "decode", {"text": text}, timeout=60.0)

    serialview.mount(srv, hub_decode)     # 序列埠當機文字解碼（接的是 Live Hub 才有用）
    return srv
