"""`front` of the workbench: one object of an embedding program that every request goes through. Without one nothing is different."""
import asyncio
import json
import re
import shutil
import subprocess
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


def body(answer):
    return answer.split(b"\r\n\r\n", 1)[1]


class FrontTests(unittest.IsolatedAsyncioTestCase):
    async def serve(self, front=None, vibe=True):
        srv = Server("127.0.0.1", 0, static_dir=ROOT / "workbench" / "static",
                     **{"vibe": vibe, **({} if front is None else {"front": front})})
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
                t = asyncio.create_task(session.run(hub_file=str(Path(d) / "hub.json"), vibe=False, say=lambda m: None,
                                                    ready=lambda url, info: ready.set_result(url), stop_event=stop, **({"front": front} if front else {})))
                await asyncio.wait({t, ready}, timeout=60, return_when=asyncio.FIRST_COMPLETED)
                if t.done():
                    t.result()
                got = await raw(int(ready.result().rstrip("/").rsplit(":", 1)[1]), path="/api/state")
                stop.set()
                await t
                self.assertEqual(want, status(got))


class VibeSwitchTests(unittest.IsolatedAsyncioTestCase):
    """The home page is the same file with vibe on or off: it asks /vibe.json which
    optional files to load. The backend never edits the page's text, so a renamed
    vibe file cannot silently stop being stripped."""

    async def serve(self, vibe):
        srv = Server("127.0.0.1", 0, static_dir=ROOT / "workbench" / "static", vibe=vibe)
        await srv.start()
        self.addAsyncCleanup(srv.stop)
        return srv.port

    async def test_the_switch_names_everything_the_page_would_load(self):
        for vibe in (True, False):
            port = await self.serve(vibe)
            home = body(await raw(port)).decode("utf-8")
            self.assertIsNone(re.search(r"vibe\.js(?!on)", home))   # not hardcoded: only /vibe.json may name it
            self.assertNotIn("vibe.css", home)
            self.assertIn("/vibe.json", home)                       # the page asks the backend first
            named = json.loads(body(await raw(port, path="/vibe.json")))
            for kind in ("scripts", "styles"):
                for name in named[kind]:
                    got = await raw(port, path=name)
                    self.assertEqual(status(got), 200 if vibe else 404, (vibe, name))
            self.assertEqual(bool(named["scripts"]), vibe)
            self.assertEqual(bool(named["styles"]), vibe)


BOOT_HARNESS = """\
const fs = require("fs");
const html = fs.readFileSync(process.argv[2], "utf-8");
const mode = process.argv[3];
const m = html.match(/<script>\\n([\\s\\S]*?)<\\/script>/);
if (!m) { console.error("no inline boot script"); process.exit(2); }
const boot = m[1];
if (!boot.includes("5000")) { console.error("the switch has no hang limit"); process.exit(2); }
let booted = null;
globalThis.I18N = { boot: (list, app) => { booted = { list, app }; } };
globalThis.document = { head: { append() {} }, createElement: () => ({}) };
if (mode === "null") {
  globalThis.fetch = async () => ({ ok: true, json: async () => null });
} else if (mode === "hang") {
  globalThis.fetch = (url, opts = {}) => new Promise((resolve, reject) => {
    if (opts.signal) opts.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
  });
} else { console.error("unknown mode"); process.exit(2); }
eval(boot);
const t0 = Date.now();
const timer = setInterval(() => {
  if (booted) {
    clearInterval(timer);
    if (booted.list.some((s) => /vibe/.test(s))) { console.error("vibe files loaded without a switch"); process.exit(1); }
    console.log("booted with " + booted.list.length + " files");
  } else if (Date.now() - t0 > 15000) {
    clearInterval(timer);
    console.error("the page never booted");
    process.exit(1);
  }
}, 100);
"""


@unittest.skipUnless(shutil.which("node"), "node runs the page's own boot code")
class VibeBootTests(unittest.TestCase):
    """The home page boots even when its /vibe.json switch hangs or answers null:
    the test runs the page's own boot code under node, not a copy of it."""

    def run_boot(self, mode):
        d = Path(tempfile.mkdtemp(prefix="edgeweave-vibe-boot-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, d, True)
        harness = d / "harness.js"
        harness.write_text(BOOT_HARNESS, encoding="utf-8")
        r = subprocess.run(["node", str(harness), str(ROOT / "workbench" / "static" / "index.html"), mode],
                           capture_output=True, text=True, timeout=30)
        return r

    def test_boot_with_a_null_switch(self):
        r = self.run_boot("null")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("booted with", r.stdout)

    def test_boot_with_a_hanging_switch(self):
        r = self.run_boot("hang")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("booted with", r.stdout)


if __name__ == "__main__":
    unittest.main()
