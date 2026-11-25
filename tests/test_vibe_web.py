"""vibe 的 HTTP 介面：開始一個小專案、對話、版本、模擬場轉送（/f/<名稱>/…）、即時事件。用假 agent。"""
import asyncio
import json
import unittest

from tests.support import ROOT
from tests.support_async import TOKEN, HubEnv
from tests.support_vibe import C6, C6_ID, EPAPER, EPAPER_ID, VibeEnv, app_toml, lua_ok
from tests.test_workbench import Http
from vibe import web as vibe_web
from workbench import server
from workbench.core import Workbench
from tests.paths import TEST_BOARDS  # noqa: E402


def run(fn):
    def wrapper(self):
        async def go():
            async with VibeEnv(self) as venv:
                async with HubEnv(self) as henv:
                    wb = Workbench({"host": "127.0.0.1", "port": henv.hub.port, "token": TOKEN}, TEST_BOARDS)
                    await wb.start()
                    henv.clients.append(wb.client)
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
    async def test_new_project_chat_versions_thumbnails_and_field_proxy(self, venv, http, srv):
        venv.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": lua_ok(21)},
                     {"weave": ["vibe", "check"]}, {"result": "做好了"}])
        venv.engine._unique_name = lambda t: asyncio.sleep(0, "countdown")
        st, r = await http.post("/api/vibe/new", {"text": "做一個倒數計時器"})
        self.assertEqual((st, r["name"]), (200, "countdown"))
        await venv.wait_idle("countdown")
        st, s = await http.gj("/api/vibe/state")
        p = next(x for x in s["projects"] if x["name"] == "countdown")
        self.assertEqual((p["status"], p["versions"], p["sentence"]), ("idle", 1, "做一個倒數計時器"))
        self.assertEqual(sorted(t["node"] for t in p["thumbs"]), sorted([C6, EPAPER]))
        st, png = await http.get(p["thumbs"][0]["url"])
        self.assertEqual((st, png[:4]), (200, b"\x89PNG"))
        st, d = await http.gj("/api/vibe/p/countdown")
        kinds = [e["kind"] for e in d["chat"]]
        self.assertEqual(kinds[0], "user")
        self.assertIn("version", kinds)
        self.assertEqual(kinds[-1], "result")
        self.assertIn("200×200", d["sims_text"])
        self.assertEqual(d["versions"][0]["ok"], True)
        # 模擬場轉送：開了才有；和主工作台同一套路由
        st, _ = await http.gj("/f/countdown/api/state")
        self.assertEqual(st, 200 if venv.engine.field_of("countdown") else 404)
        st, r = await http.post("/api/vibe/p/countdown/open", {})
        self.assertEqual((st, r["field"]), (200, "/f/countdown"))
        st, f = await http.gj("/f/countdown/api/state")
        self.assertEqual(sorted(n["name"] for n in f["nodes"]), sorted([C6, EPAPER, "host"]))

        async def drawn():
            _, f = await http.gj("/f/countdown/api/state")
            return all(n["screens"][0]["ver"] > 0 for n in f["nodes"] if n["screens"])
        for _ in range(60):
            if await drawn():
                break
            await asyncio.sleep(0.1)
        self.assertTrue(await drawn())
        st, png = await http.get("/f/countdown/api/screen/%s/screen.png" % EPAPER)
        self.assertEqual((st, png[:4]), (200, b"\x89PNG"))
        st, _ = await http.post("/f/countdown/api/inject", {"node": C6, "cap": "boot", "value": "click"})
        self.assertEqual(st, 200)
        # 主工作台自己的畫面不受影響：沒有它的模擬節點
        st, ms = await http.gj("/api/state")
        self.assertEqual([n["name"] for n in ms["nodes"]], [])

    @run
    async def test_the_simulator_choice_is_listed_and_changed_over_http(self, venv, http, srv):
        st, d = await http.gj("/api/vibe/p/neighbour/sims")
        self.assertEqual(st, 200)
        by_id = {o["id"]: o for o in d["sims"]}
        self.assertEqual({k for k, o in by_id.items() if o["on"]}, {EPAPER_ID, C6_ID})
        self.assertTrue(all(o["fits"] and o["why"] == "" for o in by_id.values()))
        self.assertNotIn("host-services", by_id)
        st, r = await http.post("/api/vibe/p/neighbour/sims", {"sims": [C6_ID]})
        self.assertEqual((st, r["sims"]), (200, [C6_ID]))
        st, d = await http.gj("/api/vibe/p/neighbour/sims")
        self.assertEqual([o["id"] for o in d["sims"] if o["on"]], [C6_ID])
        self.assertEqual((await http.post("/api/vibe/p/neighbour/sims", {"sims": "x"}))[0], 400)
        self.assertEqual((await http.post("/api/vibe/p/neighbour/sims", {"sims": ["nope"]}))[0], 404)
        self.assertEqual((await http.gj("/api/vibe/p/nope/sims"))[0], 404)

    @run
    async def test_guards_on_the_http_layer(self, venv, http, srv):
        c_status, _ = await asyncio.to_thread(http._do, "POST", "/api/vibe/new", None, {"Content-Type": "application/json"})
        self.assertEqual(c_status, 403, "改東西的請求要有 X-Weave-Wb 標頭")
        st, d = await http.post("/api/vibe/new", {"text": "   "})
        self.assertEqual(st, 400)
        self.assertIn("說想做什麼", d["error"])
        for path in ("/api/vibe/p/nope", "/f/nope/api/state", "/api/vibe/p/nope/file/shots/a.png"):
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
