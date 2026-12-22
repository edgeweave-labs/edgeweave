"""`front` of the workbench: one object of an embedding program that every request goes through. Without one nothing is different."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT
from workbench import session
from workbench.httpd import Response, Server, Stream, json_response


async def raw(port, method="GET", path="/", headers=None, until=None):
    """The whole answer as bytes (up to `until` for one that does not end)."""
    h = {"Host": "127.0.0.1", **({"X-Weave-Wb": "1"} if method == "POST" else {}), **(headers or {})}
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(("%s %s HTTP/1.1\r\n" % (method, path) + "".join("%s: %s\r\n" % kv for kv in h.items()) + "\r\n").encode())
    await w.drain()
    try:
        return await asyncio.wait_for(r.readuntil(until) if until else r.read(), 10)
    finally:
        w.close()


def status(answer):
    return int(answer.split(b" ", 2)[1])


class FrontTests(unittest.IsolatedAsyncioTestCase):
    async def serve(self, front=None):
        srv = Server("127.0.0.1", 0, static_dir=ROOT / "workbench" / "static", **({} if front is None else {"front": front}))
        self.reached = []

        @srv.route("GET", "/api/x")
        async def x(req):
            self.reached.append("x")
            return json_response({"x": 1})

        @srv.route("POST", "/api/do")
        async def do(req):
            self.reached.append("do")
            return json_response({"ok": True})

        @srv.route("GET", "/api/events")
        async def events(req):
            self.reached.append("events")
            s = Stream()
            s.send({"n": 1}, "hello")
            return s
        await srv.start()
        self.addAsyncCleanup(srv.stop)
        return srv.port

    async def test_every_request_goes_through_it_and_it_may_answer_itself(self):
        seen = []

        async def closed(req, answer):
            seen.append((req.method, req.path))
            return Response(b"closed", 401, "text/plain")
        port = await self.serve(closed)
        asked = [("GET", "/"), ("GET", "/app.js"), ("GET", "/nothing"), ("GET", "/api/x"), ("HEAD", "/api/x"), ("GET", "/api/events"), ("POST", "/api/do"), ("DELETE", "/api/x")]
        for method, path in asked:
            self.assertTrue((await raw(port, method, path)).startswith(b"HTTP/1.1 401 Unauthorized\r\n"), path)
        self.assertEqual(asked, seen)
        self.assertEqual([], self.reached)

    async def test_one_that_passes_everything_on_changes_nothing(self):
        async def through(req, answer):
            return await answer(req)
        plain, fronted = await self.serve(), await self.serve(through)
        for method, path in (("GET", "/"), ("GET", "/app.js"), ("GET", "/nothing"), ("GET", "/api/x"), ("POST", "/api/do"), ("GET", "/api/do")):
            self.assertEqual(await raw(plain, method, path), await raw(fronted, method, path), path)
        end = b'data: {"n": 1}\n\n'
        self.assertEqual(await raw(plain, path="/api/events", until=end), await raw(fronted, path="/api/events", until=end))

    async def test_the_checks_of_the_server_itself_come_first(self):
        async def fails(req, answer):
            raise AssertionError("asked")
        port = await self.serve(fails)
        self.assertEqual(403, status(await raw(port, headers={"Host": "elsewhere.example"})))
        self.assertEqual(403, status(await raw(port, "POST", "/api/do", {"Origin": "https://elsewhere.example"})))

    async def test_when_it_fails_the_request_is_not_answered_by_the_workbench(self):
        async def fails(req, answer):
            raise RuntimeError("broken")
        port = await self.serve(fails)
        self.assertEqual(500, status(await raw(port, path="/api/x")))
        self.assertEqual([], self.reached)

    async def test_the_running_workbench_takes_it(self):
        async def closed(req, answer):
            return Response(b"closed", 401, "text/plain")
        for front, want in ((closed, 401), (None, 200)):
            with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                ready, stop = asyncio.get_running_loop().create_future(), asyncio.Event()
                t = asyncio.create_task(session.run(hub_file=str(Path(d) / "hub.json"), apps=(), defaults=False, seed=False, vibe=False, say=lambda m: None,
                                                    ready=lambda url, info: ready.set_result(url), stop_event=stop, **({"front": front} if front else {})))
                await asyncio.wait({t, ready}, timeout=60, return_when=asyncio.FIRST_COMPLETED)
                if t.done():
                    t.result()
                got = await raw(int(ready.result().rstrip("/").rsplit(":", 1)[1]), path="/api/state")
                stop.set()
                await t
                self.assertEqual(want, status(got))


if __name__ == "__main__":
    unittest.main()
