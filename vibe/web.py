"""vibe 的 HTTP 介面，掛在工作台同一個伺服器上（/api/vibe/…），以及每個小專案模擬場的轉送（/f/<名稱>/…）。

模擬場（vibe/field.py）有自己的工作台核心，路由和主工作台一模一樣；這裡只是把 /f/<名稱>/ 底下的請求
交給它，所以前端用同一套畫面元件顯示它的裝置。
"""
import asyncio
import mimetypes

from vibe.engine import Engine, EngineError
from workbench.httpd import HttpError, Request, Response, Stream, json_response


def mount(srv, engine: Engine):
    streams = set()

    def broadcast(ev):
        for s in list(streams):
            if s.closed:
                streams.discard(s)
            else:
                s.send(ev, "vibe")
    engine.broadcast = broadcast

    def wrap(fn):
        async def inner(req, *a):
            try:
                return await fn(req, *a)
            except EngineError as e:
                raise HttpError(e.status, str(e)) from None
        return inner

    def get(pattern):
        return lambda fn: srv.route("GET", pattern)(wrap(fn))

    def post(pattern):
        return lambda fn: srv.route("POST", pattern)(wrap(fn))

    @get("/api/vibe/state")
    async def state(req):
        return json_response({"projects": engine.list_summaries(), "needs": engine.needs_all(), "limits": engine.cfg["limits"]})

    @get(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})")
    async def detail(req, name):
        return json_response(engine.detail(name))

    @get(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/file/(.+)")
    async def file(req, name, rel):
        p = engine.proj(name).store.safe_file(rel)
        if p is None:
            raise HttpError(404, "沒有這個檔案")
        return Response(p.read_bytes(), 200, mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                        {"Cache-Control": "max-age=3600"})

    @get("/api/vibe/events")
    async def events(req):
        s = Stream()
        streams.add(s)
        s.send({"type": "hello"}, "vibe")
        return s

    @post("/api/vibe/new")
    async def new(req):
        a = req.json()
        name = await engine.create(str(a.get("text", "")))
        return json_response({"ok": True, "name": name})

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/say")
    async def say(req, name):
        a = req.json()
        choice = a.get("choice") if isinstance(a.get("choice"), dict) else None
        r = await engine.say(name, str(a.get("text", "")), choice)
        return json_response({"ok": True, **r})

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/stop")
    async def stop(req, name):
        return json_response(await engine.stop(name))

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/revert")
    async def revert(req, name):
        try:
            n = int(req.json().get("version"))
        except (TypeError, ValueError):
            raise HttpError(400, "要有整數的 version") from None
        await engine.revert(name, n)
        return json_response({"ok": True})

    @get(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/sims")
    async def sims(req, name):
        return json_response({"sims": engine.sim_options(name, req.lang)})

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/sims")
    async def set_sims(req, name):
        ids = await engine.set_sims(name, req.json().get("sims"))
        return json_response({"ok": True, "sims": ids})

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/open")
    async def open_(req, name):
        await engine.open_field(name)
        return json_response({"ok": True, "field": "/f/%s" % name})

    async def field_proxy(req, name, rest):
        f = engine.field_of(name)
        if f is None:
            raise HttpError(404, "這個小專案的模擬場還沒開（先開啟小專案頁）")
        sub = Request(req.method, "/" + rest, req.query, req.headers, req.body)
        return await f.dispatch(sub)

    srv.route("GET", r"/f/([a-z][a-z0-9_-]{0,31})/(.*)")(wrap(field_proxy))
    srv.route("POST", r"/f/([a-z][a-z0-9_-]{0,31})/(.*)")(wrap(field_proxy))
    return streams
