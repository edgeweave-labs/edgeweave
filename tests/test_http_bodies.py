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
