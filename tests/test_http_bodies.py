"""What the workbench's web server takes in and lets out: bodies that are no object or hold no real numbers are a mistake of the caller, answers are JSON that every reader takes, an error of
this program is told without its insides, and a program in front of the workbench sees every answer."""
import asyncio
import http.client
import json
import unittest

from tests.support import ROOT
from workbench.httpd import HttpError, Server, Stream, json_response


def call(port, method, path, raw=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, raw, {"X-Weave-Wb": "1", "X-Weave-Lang": "en"})
    r = c.getresponse()
    out = r.status, r.read(), dict(r.getheaders())
    c.close()
    return out


def strict(raw):
    def bad(x):
        raise AssertionError("not JSON: " + x)
    return json.loads(raw, parse_constant=bad)


class HttpCase(unittest.TestCase):
    def serve(self, setup, calls, front=None):
        async def go():
            srv = Server("127.0.0.1", 0, front=front)
            setup(srv)
            port = await srv.start()
            try:
                return [await asyncio.to_thread(call, port, *c) for c in calls]
            finally:
                await srv.stop()
        return asyncio.run(asyncio.wait_for(go(), 60))


class BodyTests(HttpCase):
    def test_a_body_is_an_object_with_real_numbers_and_whole_characters(self):
        got = []

        def setup(srv):
            @srv.route("POST", "/x")
            async def x(req):
                got.append(req.json())
                return json_response({"ok": True})
        good = [b"", b"{}", b'{"a": 1.5, "b": [18446744073709551615, -9223372036854775808], "c": "\\ud83d\\ude00"}']
        bad = [b"[]", b"3", b"null", b'"x"', b'{"a": Infinity}', b'{"a": NaN}', b'{"a": [-Infinity]}', b'{"a": 1e999}', b'{"a": 18446744073709551616}', b'{"a": -9223372036854775809}',
               b'{"a": "\\ud800"}', b'{"\\udfff": 1}', b"[" * 200_000, b'{"a":' * 100_000, b"\xff", b"{"]
        res = self.serve(setup, [("POST", "/x", b) for b in good + bad])
        for body, (status, raw, _) in zip(good + bad, res):
            with self.subTest(body[:40]):
                self.assertEqual(status, 200 if body in good else 400)
                self.assertEqual(strict(raw)["ok"], body in good)
        self.assertEqual(got, [{}, {}, {"a": 1.5, "b": [18446744073709551615, -9223372036854775808], "c": "\U0001f600"}])

    def test_a_number_in_the_address_is_a_number(self):
        def setup(srv):
            @srv.route("GET", "/n")
            async def n(req):
                return json_response({"n": req.number("n", 7, least=1)})
        res = self.serve(setup, [("GET", "/n" + q) for q in ("", "?n=12", "?n=x", "?n=-3", "?n=1.5", "?n=" + "9" * 5000)])
        self.assertEqual([r[0] for r in res], [200, 200, 400, 400, 400, 400])
        self.assertEqual([strict(r[1]).get("n") for r in res[:2]], [7, 12])


class AnswerTests(HttpCase):
    def test_a_number_that_json_does_not_have_is_null(self):
        tasks = []

        def setup(srv):
            @srv.route("GET", "/x")
            async def x(req):
                return json_response({"v": [float("inf"), float("-inf"), float("nan"), 1.5], "b": b"abc", "k": {"d": float("inf")}, "t": (1, float("nan"))})

            @srv.route("GET", "/events")
            async def events(req):
                s = Stream()
                s.send({"v": float("inf")}, "hello")

                async def sent():
                    while not s.q.empty():
                        await asyncio.sleep(0.01)
                    s.close()
                tasks.append(asyncio.create_task(sent()))
                return s
        (_, raw, _), (_, ev, _) = self.serve(setup, [("GET", "/x"), ("GET", "/events")])
        self.assertEqual(strict(raw), {"v": [None, None, None, 1.5], "b": {"bytes": 3}, "k": {"d": None}, "t": [1, None]})
        self.assertEqual(strict(ev.decode().split("data: ")[1]), {"v": None})

    def test_an_error_of_this_program_does_not_show_its_insides(self):
        def setup(srv):
            @srv.route("GET", "/x")
            async def x(req):
                raise KeyError("/home/someone/secret-place")
        with self.assertLogs("edgeweave.workbench", "ERROR") as log:
            ((status, raw, _),) = self.serve(setup, [("GET", "/x")])
        self.assertEqual(status, 500)
        said = strict(raw)["error"]
        self.assertNotIn("secret-place", said)
        self.assertNotIn("KeyError", said)
        self.assertIn("secret-place", "\n".join(log.output))                      # who runs the program finds the reason in its log, by the number that the page shows
        self.assertIn(said.split("(")[1].split(")")[0], "\n".join(log.output))

    def test_a_path_that_is_no_file_name_is_not_found(self):
        def setup(srv):
            srv.static_dir = ROOT / "workbench" / "static"
        res = self.serve(setup, [("GET", p) for p in ("/%00", "/a%00.js", "/" + "a" * 5000, "/%2e%2e/httpd.py", "/index.html")])
        self.assertEqual([r[0] for r in res], [404, 404, 404, 404, 200])


class ProxyTests(HttpCase):
    """What a proxy in front may send or rely on."""

    def ask(self, heads):
        """Each of `heads` sent as it is; the statuses, and what the front saw of the requests that reached it."""
        seen = []

        async def front(req, answer):
            seen.append(req)
            return await answer(req)

        async def go():
            srv = Server("127.0.0.1", 0, static_dir=ROOT / "workbench" / "static", front=front)
            await srv.start()
            try:
                out = []
                for head in heads:
                    r, w = await asyncio.open_connection("127.0.0.1", srv.port)
                    w.write(head + b"\r\n\r\n")
                    out.append(int((await asyncio.wait_for(r.read(), 10) or b"- 0 ").split(b" ", 2)[1]))
                    w.close()
                return out
            finally:
                await srv.stop()
        return asyncio.run(go()), seen

    def test_the_path_is_the_one_a_proxy_in_front_sees(self):
        """A rule of the proxy for one path counts only when no other way of writing it gets here as that path."""
        others = (b"//x/index.html", b"///index.html", b"//[", b"http://127.0.0.1/index.html", b"index.html", b"*", b"?/index.html", b"")
        kept = (b"/index.html?a=/b//c", b"/index%2Ehtml", b"/ind\tex.html", b"/index.html#x", b"/index.html;x")
        got, seen = self.ask([b"GET " + t + b" HTTP/1.1\r\nHost: 127.0.0.1" for t in others + kept])
        self.assertEqual(dict(zip(others, got)), dict.fromkeys(others, 400))
        self.assertEqual(dict(zip(kept, got[len(others):])), dict(zip(kept, (200, 200, 404, 404, 404))))
        self.assertEqual([r.path for r in seen], ["/index.html", "/index.html", "/ind\tex.html", "/index.html#x", "/index.html;x"])
        self.assertEqual(seen[0].query, {"a": ["/b//c"]})

    def test_only_spaces_and_tabs_around_a_header_are_not_part_of_it(self):
        odd = [bytes([b]) for b in (0x0b, 0x0c, 0x1c, 0x1d, 0x1e, 0x1f, 0x85, 0xa0)]
        got, seen = self.ask([b"GET /index.html HTTP/1.1\r\nHost:\t 127.0.0.1 \t\r\nCookie: " + b + b"a=1" + b + b" \t" for b in odd])
        self.assertEqual(got, [200] * len(odd))
        self.assertEqual([r.headers["cookie"].encode("latin-1") for r in seen], [b + b"a=1" + b for b in odd])
        got, seen = self.ask([b"GET /index.html HTTP/1.1\r\nHost: 127.0.0.1\r\n" + b + b"Cookie: a=1" for b in odd])
        self.assertEqual([r.headers.get("cookie") for r in seen], [None] * len(odd))
        got, seen = self.ask([b"GET /index.html HTTP/1.1\r\nHost: " + b + b"127.0.0.1" for b in odd])
        self.assertEqual((got, seen), ([403] * len(odd), []))

    def test_head_has_the_headers_of_get_and_no_body(self):
        def setup(srv):
            srv.static_dir = ROOT / "workbench" / "static"

            @srv.route("GET", "/events")
            async def events(req):
                return Stream()

        async def go():
            srv = Server("127.0.0.1", 0)
            setup(srv)
            await srv.start()
            try:
                out = []
                for path in ("/index.html", "/nowhere", "/events"):
                    r, w = await asyncio.open_connection("127.0.0.1", srv.port)
                    w.write(("HEAD %s HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n" % path).encode())
                    out.append((await asyncio.wait_for(r.read(), 10)).partition(b"\r\n\r\n"))
                    w.close()
                return out
            finally:
                await srv.stop()
        page, gone, events = asyncio.run(go())
        self.assertEqual([x[2] for x in (page, gone, events)], [b"", b"", b""])
        self.assertIn(b"Content-Length: %d" % (ROOT / "workbench" / "static" / "index.html").stat().st_size, page[0])
        self.assertTrue(gone[0].startswith(b"HTTP/1.1 404"))
        self.assertIn(b"text/event-stream", events[0])

    def test_a_body_in_pieces_is_refused_and_not_taken_for_an_empty_one(self):
        got = []

        async def go():
            srv = Server("127.0.0.1", 0)

            @srv.route("POST", "/x")
            async def x(req):
                got.append(req.json())
                return json_response({})
            await srv.start()
            try:
                r, w = await asyncio.open_connection("127.0.0.1", srv.port)
                w.write(b'POST /x HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Weave-Wb: 1\r\nTransfer-Encoding: chunked\r\n\r\n8\r\n{"a": 1}\r\n0\r\n\r\n')
                return await asyncio.wait_for(r.readline(), 10)
            finally:
                await srv.stop()
        self.assertTrue(asyncio.run(go()).startswith(b"HTTP/1.1 411"))
        self.assertEqual(got, [])


class ProjectFiles(HttpCase):
    def test_a_file_of_a_project_is_a_picture_or_a_download_and_never_a_page_of_the_workbench(self):
        """An agent writes these files, and they come from the address of the workbench: a page among them would act as whoever opens it."""
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from vibe import web
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            for name in ("a.png", "b.svg", "c.html", "d.xhtml", "e.js"):
                (Path(d) / name).write_text("<svg/>")
            engine = SimpleNamespace(proj=lambda name: SimpleNamespace(store=SimpleNamespace(safe_file=lambda rel: Path(d) / rel)))
            res = self.serve(lambda srv: web.mount(srv, engine), [("GET", "/api/vibe/p/x/file/" + n) for n in ("a.png", "b.svg", "c.html", "d.xhtml", "e.js")])
        self.assertEqual([r[2]["Content-Type"] for r in res], ["image/png", "image/svg+xml"] + ["application/octet-stream"] * 3)
        for r in res:
            self.assertIn("sandbox", r[2].get("Content-Security-Policy", ""))
            self.assertIn("default-src 'none'", r[2]["Content-Security-Policy"])
        self.assertEqual([r[2].get("Content-Disposition") for r in res], [None, None] + ["attachment"] * 3)


class FrontTests(HttpCase):
    def test_the_front_sees_every_answer(self):
        """Also a refusal, an error and an event stream: a header that the program in front wants on everything is on everything."""
        async def front(req, answer):
            res = await answer(req)
            res.headers["X-Front"] = "1"
            return res

        def setup(srv):
            @srv.route("GET", "/refused")
            async def refused(req):
                raise HttpError(409, "srv.failed")

            @srv.route("GET", "/broken")
            async def broken(req):
                raise RuntimeError("x")

            @srv.route("GET", "/events")
            async def events(req):
                s = Stream()
                s.close()
                return s
        with self.assertLogs("edgeweave.workbench", "ERROR"):
            res = self.serve(setup, [("GET", p) for p in ("/refused", "/broken", "/events", "/nowhere")], front)
        self.assertEqual([(r[0], r[2].get("X-Front")) for r in res], [(409, "1"), (500, "1"), (200, "1"), (404, "1")])


if __name__ == "__main__":
    unittest.main()
