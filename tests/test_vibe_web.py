"""vibe 的 HTTP 介面：開始一個小專案、對話、版本、草稿和模擬裝置（都在 Hub 裡）、「在哪裡跑」的列。用假 agent。"""
import asyncio
import json
import unittest

from tests.support import ROOT
from tests.support_vibe import C6_ID, EPAPER_ID, VibeEnv, app_toml, copy_name, lua_ok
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
    async def test_new_project_chat_versions_thumbnails_and_the_draft_on_its_trial_devices(self, venv, http, srv):
        CE, CC = copy_name("countdown", "phys-epaper"), copy_name("countdown", "phys-c6")
        venv.script([{"write": "app.toml", "content": app_toml("countdown")}, {"write": "main.lua", "content": lua_ok(21)},
                     {"weave": ["vibe", "check"]}, {"result": "做好了"}])
        venv.engine._unique_name = lambda t: asyncio.sleep(0, "countdown")
        st, r = await http.post("/api/vibe/new", {"text": "做一個倒數計時器"})
        self.assertEqual((st, r["name"]), (200, "countdown"))
        await venv.wait_idle("countdown")
        st, s = await http.gj("/api/vibe/state")
        p = next(x for x in s["projects"] if x["name"] == "countdown")
        self.assertEqual((p["status"], p["versions"], p["sentence"]), ("idle", 1, "做一個倒數計時器"))
        self.assertEqual(sorted(t["node"] for t in p["thumbs"]), sorted([CC, CE]))
        st, png = await http.get(p["thumbs"][0]["url"])
        self.assertEqual((st, png[:4]), (200, b"\x89PNG"))
        st, d = await http.gj("/api/vibe/p/countdown")
        kinds = [e["kind"] for e in d["chat"]]
        self.assertEqual(kinds[0], "user")
        self.assertIn("version", kinds)
        self.assertEqual(kinds[-1], "result")
        self.assertIn("200×200", d["sims_text"])
        self.assertEqual(d["versions"][0]["ok"], True)
        # the copies are the Hub's devices: the workbench's own list has them (with owner), with their pictures
        st, r = await http.post("/api/vibe/p/countdown/open", {})
        self.assertEqual((st, sorted(r["draft"]["targets"])), (200, sorted([CC, CE])))
        for _ in range(60):
            st, ms = await http.gj("/api/state")
            nodes = {n["name"]: n for n in ms["nodes"]}
            if {CC, CE} <= set(nodes) and all(nodes[n]["screens"] and nodes[n]["screens"][0]["ver"] > 0 for n in (CC, CE)) \
                    and all([d["state"] for d in (nodes[n].get("deploy") or {}).get("drafts") or []] == ["running"] for n in (CC, CE)):
                break
            await asyncio.sleep(0.2)
        self.assertTrue({CC, CE, "host"} <= set(nodes))
        for n in (CC, CE):
            self.assertTrue(nodes[n]["removable"] and nodes[n]["mode"] == "sim")
            self.assertEqual(nodes[n]["deploy"]["owner"], "countdown")
            self.assertEqual(nodes[n]["deploy"]["drafts"], [{"app": "countdown", "state": "running"}])
        st, png = await http.get("/api/screen/%s/screen.png" % CE)
        self.assertEqual((st, png[:4]), (200, b"\x89PNG"))
        st, _ = await http.post("/api/inject", {"node": CC, "cap": "boot", "value": "click"})
        self.assertEqual(st, 200)

    @run
    async def test_the_rows_of_try_on_and_making_and_removing_a_copy(self, venv, http, srv):
        st, d = await http.gj("/api/vibe/p/neighbour/trial")
        self.assertEqual(st, 200)
        rows = d["rows"]
        self.assertEqual({r["kind"] for r in rows}, {"device", "model"}, "no copy yet: the registered devices and the models are what it can copy")
        self.assertEqual(sorted((r["name"], r["dev_kind"]) for r in rows if r["kind"] == "device"), [("phys-c6", "device"), ("phys-epaper", "device")])
        self.assertNotIn("host-services", [r["board"] for r in rows])
        self.assertTrue(all(r["fits"] and r["why"] == "" and r["copyable"] for r in rows))
        # a simulated fleet device is a source too, with its kind
        r = await venv.stack.deployer.fleet.add(EPAPER_ID, "fleet-1")
        await asyncio.sleep(0.3)
        st, d = await http.gj("/api/vibe/p/neighbour/trial")
        dev = next(x for x in d["rows"] if x["kind"] == "device" and x["name"] == "fleet-1")
        self.assertEqual((dev["name"], dev["dev_kind"], dev["board"], dev["copyable"]), ("fleet-1", "sim", EPAPER_ID, True))
        # copy it, then copy a model
        st, r = await http.post("/api/vibe/p/neighbour/trial", {"clone_of": "fleet-1"})
        self.assertEqual((st, r["name"]), (200, copy_name("neighbour", "fleet-1")))
        st, r = await http.post("/api/vibe/p/neighbour/trial", {"board": C6_ID})
        self.assertEqual(st, 200)
        st, d = await http.gj("/api/vibe/p/neighbour/trial")
        copies = [x for x in d["rows"] if x["kind"] == "copy"]
        self.assertEqual(sorted(x["board"] for x in copies), sorted([EPAPER_ID, C6_ID]))
        self.assertEqual(next(x for x in copies if x["board"] == EPAPER_ID)["source"], "fleet-1")
        st, dr = await http.gj("/api/vibe/p/neighbour")
        self.assertEqual(sorted(venv.stack.deployer.drafts.targets_of("neighbour")), sorted(x["name"] for x in copies))
        # remove one: the draft goes on with the other; remove the last: the draft stops
        first, second = copies[0]["name"], copies[1]["name"]
        st, _ = await http.post("/api/vibe/p/neighbour/trial/remove", {"node": first})
        self.assertEqual(st, 200)
        self.assertEqual(venv.stack.deployer.drafts.targets_of("neighbour"), [second])
        st, _ = await http.post("/api/vibe/p/neighbour/trial/remove", {"node": "fleet-1"})
        self.assertEqual(st, 404, "a fleet device is not the app's to remove")
        st, _ = await http.post("/api/vibe/p/neighbour/trial/remove", {"node": second})
        self.assertEqual(st, 200)
        self.assertNotIn("neighbour", venv.stack.deployer.drafts.runs)
        self.assertEqual(sorted(venv.stack.deployer.data["sims"]), ["fleet-1"], "the fleet device is untouched")
        # bad requests
        self.assertEqual((await http.post("/api/vibe/p/neighbour/trial", {}))[0], 400)
        self.assertEqual((await http.post("/api/vibe/p/neighbour/trial", {"clone_of": "a", "board": "b"}))[0], 400)
        self.assertEqual((await http.post("/api/vibe/p/neighbour/trial", {"clone_of": "ghost"}))[0], 409)
        self.assertEqual((await http.gj("/api/vibe/p/nope/trial"))[0], 404)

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
