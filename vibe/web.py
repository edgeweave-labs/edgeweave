"""vibe 的 HTTP 介面，掛在工作台同一個伺服器上（/api/vibe/…）。

小專案的草稿和模擬裝置都在 Hub 裡（hub/drafts.py、hub/simfleet.py）；這裡只是跟 Hub 要，前端用主工作台同一套畫面元件顯示裝置。
"""
import mimetypes

from vibe.engine import Engine, EngineError
from workbench.httpd import HttpError, Response, Stream, json_response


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
        return json_response({"projects": engine.list_summaries(req.lang), "needs": engine.needs_all(), "limits": engine.cfg["limits"]})

    @get(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})")
    async def detail(req, name):
        return json_response(await engine.detail(name, req.lang))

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

    @get(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/trial")
    async def trial(req, name):
        """The "try on" rows: this app's trial devices, and what it can make a copy of (devices of the fleet, models), with the fit of each."""
        return json_response({"rows": await engine.trial_rows(name, req.lang)})

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/trial")
    async def add_trial(req, name):
        a = req.json()
        clone_of, board = a.get("clone_of"), a.get("board")
        if not all(x is None or isinstance(x, str) for x in (clone_of, board)):
            raise HttpError(400, "clone_of 和 board 要是文字")
        node = await engine.add_trial(name, clone_of, board)
        return json_response({"ok": True, "name": node})

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/trial/remove")
    async def remove_trial(req, name):
        node = req.json().get("node")
        if not isinstance(node, str):
            raise HttpError(400, "要有 node")
        await engine.remove_trial(name, node)
        return json_response({"ok": True})

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/open")
    async def open_(req, name):
        """The page opened: the draft of the app, if it has trial devices (nothing is made until a round or a click asks for it)."""
        engine.proj(name)
        return json_response({"ok": True, "draft": await engine.draft_of(name)})

    return streams
