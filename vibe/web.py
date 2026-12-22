"""vibe 的 HTTP 介面，掛在工作台同一個伺服器上（/api/vibe/…）。

小專案在哪裡試跑見 vibe/trials.py。
"""
import mimetypes

from vibe.engine import Engine, EngineError
from workbench.httpd import HttpError, Response, Stream, json_response


# The files of a project are written by an agent and come from the address of the workbench. A page among them, opened on its own, would act as whoever opens it: a picture is shown (an SVG
# without scripts and without anything from elsewhere), everything else is a download.
PICTURES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/svg+xml")
FILE_POLICY = "sandbox; default-src 'none'; style-src 'unsafe-inline'"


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
        ctype = mimetypes.guess_type(p.name)[0]
        headers = {"Cache-Control": "max-age=3600", "Content-Security-Policy": FILE_POLICY}
        if ctype not in PICTURES:
            ctype, headers["Content-Disposition"] = "application/octet-stream", "attachment"
        return Response(p.read_bytes(), 200, ctype, headers)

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

    @post(r"/api/vibe/p/([a-z][a-z0-9_-]{0,31})/open")
    async def open_(req, name):
        """The page opened: what runs of the app now (nothing is made until a round or a click asks for it)."""
        engine.proj(name)
        return json_response({"ok": True, "draft": await engine.trials.draft(name)})

    from workbench import part
    for one in part.parts():
        one.mount_vibe(engine, get, post)
    return streams
