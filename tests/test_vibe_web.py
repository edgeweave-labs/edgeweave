"""vibe 的 HTTP 介面：開始一個小專案、對話、版本、草稿和模擬裝置（都在 Hub 裡）、「在哪裡跑」的列。用假 agent。"""
import asyncio
import json
import unittest

from tests.support import ROOT
from tests.support_vibe import VibeEnv, app_toml, lua_ok
from tests.test_workbench import Http
from vibe import web as vibe_web
from workbench import server
from workbench.core import Workbench
from tests.paths import TEST_BOARDS  # noqa: E402


def run(fn):
    def wrapper(self):
        async def go():
            async with VibeEnv(self) as venv:
                wb = Workbench({"host": "127.0.0.1", "port": venv.stack.hub.port, "token": venv.stack.token}, TEST_BOARDS)
                await wb.start()
                srv = server.build(wb)
                vibe_web.mount(srv, venv.engine)
                await srv.start()
                try:
                    await asyncio.wait_for(fn(self, venv, Http(srv.port), srv), 120)
                finally:
                    await srv.stop()
                    await wb.stop()
        asyncio.run(go())
    wrapper.__name__ = fn.__name__
    return wrapper


class VibeWebTests(unittest.TestCase):
    @run
    async def test_guards_on_the_http_layer(self, venv, http, srv):
        c_status, _ = await asyncio.to_thread(http._do, "POST", "/api/vibe/new", None, {"Content-Type": "application/json"})
        self.assertEqual(c_status, 403, "改東西的請求要有 X-Weave-Wb 標頭")
        st, d = await http.post("/api/vibe/new", {"text": "   "})
        self.assertEqual(st, 400)
        self.assertIn("說想做什麼", d["error"])
        for path in ("/api/vibe/p/nope", "/api/vibe/p/nope/file/shots/a.png"):
            st, _ = await http.get(path)
            self.assertEqual(st, 404, path)
        st, _ = await http.post("/api/vibe/p/nope/say", {"text": "hi"})
        self.assertEqual(st, 404)
        st, _ = await http.get("/api/vibe/p/Bad..Name")
        self.assertEqual(st, 404)

    @run
    async def test_files_are_confined_to_the_vibe_image_folders(self, venv, http, srv):
        venv.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": lua_ok(1)}, {"result": "好"}])
        venv.engine._unique_name = lambda t: asyncio.sleep(0, "countdown")
        await http.post("/api/vibe/new", {"text": "x"})
        await venv.wait_idle("countdown")
        for rel in ("chat.json", "meta.json", "..%2fapp.toml", "shots/../chat.json", "%2e%2e/main.lua", "shots", "raw/../../main.lua"):
            st, _ = await http.get("/api/vibe/p/countdown/file/" + rel)
            self.assertEqual(st, 404, rel)
        st, body = await http.get("/api/vibe/p/countdown/file/raw/round-1-1.jsonl")
        self.assertEqual(st, 200, "原始輸出展開才看，放在 raw/")

    @run
    async def test_events_stream_carries_live_progress(self, venv, http, srv):
        venv.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": lua_ok(2)},
                     {"weave": ["vibe", "check"]}, {"result": "好了"}])
        venv.engine._unique_name = lambda t: asyncio.sleep(0, "countdown")
        reader, writer = await asyncio.open_connection("127.0.0.1", srv.port)
        writer.write(b"GET /api/vibe/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        await writer.drain()
        got = []

        async def pump():
            while True:
                line = (await reader.readline()).decode()
                if not line:
                    return
                if line.startswith("data: "):
                    got.append(json.loads(line[6:]))
        task = asyncio.ensure_future(pump())
        try:
            await http.post("/api/vibe/new", {"text": "做一個"})
            await venv.wait_idle("countdown")
            await asyncio.sleep(0.3)
        finally:
            task.cancel()
            writer.close()
        types = [(g.get("type"), (g.get("entry") or {}).get("kind")) for g in got]
        self.assertEqual(types[0], ("hello", None))
        self.assertIn(("entry", "step"), types)
        self.assertIn(("entry", "version"), types)
        self.assertIn(("status", None), types)
        self.assertIn(("versions", None), types)
        statuses = [g["status"] for g in got if g.get("type") == "status"]
        self.assertIn("running", statuses)
        self.assertEqual(statuses[-1], "idle")
        steps = [g["entry"]["text"] for g in got if g.get("type") == "entry" and g["entry"]["kind"] == "step" and g["entry"]["main"]]
        self.assertIn("正在寫畫面的程式（main.lua）", steps)

    @run
    async def test_revert_endpoint_and_stop(self, venv, http, srv):
        venv.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": lua_ok(1)}, {"result": "一"}],
                    [{"write": "main.lua", "content": lua_ok(2)}, {"result": "二"}])
        venv.engine._unique_name = lambda t: asyncio.sleep(0, "countdown")
        await http.post("/api/vibe/new", {"text": "一"})
        await venv.wait_idle("countdown")
        st, _ = await http.post("/api/vibe/p/countdown/say", {"text": "改成二"})
        await venv.wait_idle("countdown")
        st, r = await http.post("/api/vibe/p/countdown/revert", {"version": 1})
        self.assertEqual(st, 200, r)
        st, d = await http.gj("/api/vibe/p/countdown")
        self.assertEqual([v["n"] for v in d["versions"]], [1, 2, 3])
        self.assertEqual(d["versions"][-1]["reverted_from"], 1)
        st, r = await http.post("/api/vibe/p/countdown/revert", {"version": 99})
        self.assertEqual(st, 404)
        st, r = await http.post("/api/vibe/p/countdown/revert", {"version": "x"})
        self.assertEqual(st, 400)
        st, r = await http.post("/api/vibe/p/countdown/stop", {})
        self.assertEqual((st, r["ok"]), (200, True))


if __name__ == "__main__":
    unittest.main()
