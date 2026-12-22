"""工作台的「裝到裝置」（SPEC-DEPLOY 第 2 步）：工作台接上正式場 Hub，經 /api/deploy/… 做檢查、上線、回到上一版、停止、重試，
讀回的畫面從 Hub 的 evidence 方法來；會睡覺的節點、假裝置與 Linux 版 C 節點的標示；接的不是正式場時整組停用。

裝置都是假裝置（Python）或 Linux 版 C 節點（build/fw/edgeweave-node-host），不是真機；測試只起自己的 Hub 與行程，
只聽 127.0.0.1、port 自動分配。
"""
import asyncio
import base64
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import contract
from hub import deploysrc as SRC, msg
from tests.support import ROOT, build
from tests.support_async import HubEnv
from tests.support_deploy import HOST, C6, EPAPER, SHOW_LUA, SHOW_TOML, TOKEN, FakeWall, ProdEnv, Repo
from tests.support_fw import FwNode
from tests.test_serial_monitor_js import STATIC, NodeRun
from tests.test_workbench import Http
from workbench import server
from workbench.core import Workbench
from tests.paths import TEST_BOARDS  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n"
WOKE_TOML = SHOW_TOML % "napper" + '[needs.z]\nkind = "node.sleep"\ncount = "all"\n'
WOKE_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local sleeps = weave.need("z")
for _, c in ipairs(sleeps) do
  c:on("woke", function(ev)
    for _, s in ipairs(screens) do
      s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "%s", tier = "small", color = "black" } } }, 600)
    end
  end)
end
'''


SETTINGS_TOML = SHOW_TOML % "tuned" + """[settings]
greeting = "hi"
api_token = "from-the-toml"
[settings.sort]
kind = "choice"
label = "Order"
options = ["due", "added"]
default = "due"
[settings.sound]
kind = "toggle"
default = true
[settings.every]
kind = "number"
min = 5
max = 60
step = 5
unit = "min"
default = 30
"""


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 150))


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")


class WbProd:
    """正式場（ProdEnv）＋接在它上面的工作台（Workbench＋HTTP 伺服器）。"""

    def __init__(self, **kw):
        self.env = ProdEnv(**kw)

    async def __aenter__(self):
        env = await self.env.__aenter__()
        info = {"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}
        self.wb = Workbench(info, TEST_BOARDS, "attached")
        await self.wb.start()
        env.extra_clients.append(self.wb.client)
        self.srv = server.build(self.wb)
        await self.srv.start()
        self.http = Http(self.srv.port)
        return self

    async def __aexit__(self, *a):
        await self.srv.stop()
        await self.wb.stop()
        await self.env.__aexit__(*a)

    async def until(self, fn, timeout=10.0):
        end = asyncio.get_running_loop().time() + timeout
        while True:
            v = fn()
            if asyncio.iscoroutine(v):
                v = await v
            if v:
                return v
            if asyncio.get_running_loop().time() > end:
                raise AssertionError("等不到條件成立")
            await asyncio.sleep(0.05)

    async def state(self):
        return (await self.http.gj("/api/state"))[1]

    async def payload(self, pred, timeout=10.0):
        """等到工作台目前的狀態（state_payload）符合條件，回傳它。"""
        box = []

        def ok():
            p = self.wb.state_payload()
            if pred(p):
                box.append(p)
                return True
        await self.until(ok, timeout)
        return box[0]

    def node(self, state, name):
        return next(n for n in state["nodes"] if n["name"] == name)


# ================================================================ Hub 這邊新增的兩件事

class HubSideTests(Base):
    def test_content_ids_ignore_shots_design_and_vibe_dirs(self):
        tmp = tempfile.mkdtemp(prefix="edgeweave-ids-", dir="/var/tmp")
        self.addCleanup(shutil.rmtree, tmp, True)
        repo = Repo(Path(tmp))
        a = repo.show_app("x", "one")
        b = repo.commit("x", "only a shot and a design note", extra={"shots/sim.png": "png-a", "design/note.md": "hi"}, toml=SHOW_TOML % "x", lua=SHOW_LUA % ("one", "one"))
        c = repo.show_app("x", "two")
        d = repo.show_app("x", "one")                                   # 內容回到第一版（像 vibe 的「回到這一版」：新 commit、同內容）
        ids = SRC.content_ids(repo.loc("x"), [a, b, c, d, a])
        self.assertEqual(ids[a], ids[b])
        self.assertEqual(ids[a], ids[d])
        self.assertNotEqual(ids[a], ids[c])
        self.assertEqual(SRC.content_ids(repo.loc("x"), ["0" * 40]), {})          # 不存在的 commit：不報錯，只是沒有

    def test_versions_say_which_ones_have_the_same_content_as_online(self):
        async def go():
            async with ProdEnv() as env:
                v1 = env.repo.show_app("a", "one")
                await env.add_node("e1")
                self.assertTrue((await env.deploy("a", ["e1"]))["ok"])
                v2 = env.repo.show_app("a", "two")
                v3 = env.repo.show_app("a", "one")                      # 回到第一版的內容，但是新 commit
                r = await env.call("versions", app="a")
                rows = {x["version"]: x for x in r["versions"]}
                self.assertEqual((rows[v1]["online"], rows[v1]["same_content"]), (True, True))
                self.assertEqual((rows[v2]["online"], rows[v2]["same_content"]), (False, False))
                self.assertEqual((rows[v3]["online"], rows[v3]["same_content"]), (False, True))
                r0 = await env.call("versions", app="a")                # 沒上線過的小專案：same_content 都是 False
                env.repo.show_app("b", "x")
                self.assertTrue(all(not x["same_content"] for x in (await env.call("versions", app="b"))["versions"]))
        run(go())

    def test_evidence_returns_the_read_back_picture_and_refuses_everything_else(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("a", "one")
                await env.add_node("e1")
                await env.add_node("e2")
                self.assertTrue((await env.deploy("a", ["e1"]))["ok"])
                r = await env.call("evidence", app="a", node="e1")
                spec = contract.load()["capabilities"]["hub.deploy"]["methods"]["evidence"]["result"]
                self.assertEqual(set(r) - set(spec), set())
                self.assertTrue(r["ok"], r)
                png = base64.b64decode(r["png_base64"])
                self.assertEqual(png[:8], PNG)
                st = await env.status("a")
                self.assertEqual(r["sha256"], st["targets"][0]["evidence"]["sha256"])
                self.assertEqual(png, (env.state_path / st["targets"][0]["evidence"]["png"]).read_bytes())
                self.assertFalse(r["real_device"])
                self.assertIn("not a result from a physical device", r["note"])
                for kw, code in ((dict(app="a", node="e2"), "no_evidence"), (dict(app="a", node="nope"), "no_evidence"),
                                 (dict(app="ghost", node="e1"), "not_deployed")):
                    r = await env.call("evidence", **kw)
                    self.assertEqual((r["ok"], r["code"]), (False, code), kw)
                # 狀態檔被改成指到狀態目錄別的檔案：不能讀
                env.deployer.data["deployments"]["a"]["evidence"]["e1"]["png"] = "state.json"
                r = await env.call("evidence", app="a", node="e1")
                self.assertEqual((r["ok"], r["code"]), (False, "no_evidence"))
                self.assertNotIn("png_base64", r)
        run(go())


# ================================================================ 工作台

class WorkbenchDeployTests(Base):
    def test_check_deploy_readback_rollback_stop_retry_through_the_workbench(self):
        async def go():
            async with WbProd() as t:
                env = t.env
                v1 = env.repo.show_app("hello", "one", msg="第一句話")
                await env.add_node("e1")
                await env.add_node("c6", C6)
                await env.add_node("mono", "sim-mono-128x64")
                s = await t.state()
                self.assertTrue(s["hub"]["deploy"])
                self.assertTrue(s["deploy"]["enabled"])
                self.assertEqual(sorted(n["name"] for n in s["deploy"]["nodes"]), ["c6", "e1", "mono"])
                self.assertEqual(t.node(s, "e1")["deploy"]["kind"], "sim")
                self.assertEqual(t.node(s, "e1")["deploy"]["runs"], [])
                # 版本清單＋線上狀態（還沒上線）
                st, info = await t.http.gj("/api/deploy/app/hello")
                self.assertEqual(st, 200)
                self.assertEqual([x["version"] for x in info["versions"]], [v1])
                self.assertIsNone(info["deployment"])
                # 檢查：每台符不符合、原因
                st, c = await t.http.post("/api/deploy/check", {"app": "hello", "nodes": ["e1"], "sim": False})
                self.assertEqual(st, 200)
                self.assertTrue(c["ok"], c)
                self.assertEqual({n["name"]: n["fits"] for n in c["nodes"]}, {"e1": True, "c6": True, "mono": True})
                st, c = await t.http.post("/api/deploy/check", {"app": "hello", "nodes": [], "sim": False})
                self.assertFalse(c["ok"])
                self.assertTrue(c["reasons"])
                # 上線
                st, r = await t.http.post("/api/deploy/deploy", {"app": "hello", "nodes": ["e1"], "wait": 8})
                self.assertEqual(st, 200)
                self.assertTrue(r["ok"], r)
                self.assertEqual((r["deployment"]["state"], r["deployment"]["version"]), ("running", v1))
                ev = r["deployment"]["targets"][0]["evidence"]
                # 讀回的畫面：從 Hub 的 evidence 來，就是節點現在的畫面
                st, png = await t.http.get("/api/deploy/evidence/hello/e1.png?v=" + ev["sha256"])
                self.assertEqual((st, png[:8]), (200, PNG))
                self.assertEqual((await env.shot("e1"))["sha256"], ev["sha256"])
                self.assertEqual((await t.http.get("/api/deploy/evidence/hello/c6.png"))[0], 404)
                # 裝置卡片：正在跑哪個小專案、哪一版
                s = await t.payload(lambda x: any(n["name"] == "e1" and n["deploy"] and n["deploy"]["runs"] for n in x["nodes"]))
                run1 = t.node(s, "e1")["deploy"]["runs"][0]
                self.assertEqual((run1["app"], run1["version"], run1["subject"], run1["state"]), ("hello", v1, "第一句話", "running"))
                self.assertEqual(t.node(s, "c6")["deploy"]["runs"], [])
                # 再改一版、換上去；回到上一版；停止；重試
                v2 = env.repo.show_app("hello", "two")
                st, r = await t.http.post("/api/deploy/deploy", {"app": "hello", "nodes": ["e1"], "version": v2, "wait": 8})
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["deployment"]["version"], v2)
                self.assertEqual(r["deployment"]["previous"], v1[:8])
                st, rb = await t.http.post("/api/deploy/rollback", {"app": "hello", "wait": 8})
                self.assertTrue(rb["ok"], rb)
                self.assertEqual(rb["deployment"]["version"], v1)
                st, sp = await t.http.post("/api/deploy/stop", {"app": "hello"})
                self.assertEqual((sp["ok"], sp["deployment"]["state"]), (True, "stopped"))
                st, rt = await t.http.post("/api/deploy/retry", {"app": "hello", "wait": 8})
                self.assertTrue(rt["ok"], rt)
                self.assertEqual(rt["deployment"]["state"], "running")
                # 不合法的請求
                self.assertEqual((await t.http.post("/api/deploy/deploy", {"nodes": ["e1"]}))[0], 400)
                self.assertEqual((await t.http.post("/api/deploy/deploy", {"app": "hello", "nodes": "e1"}))[0], 400)
                # 狀態變了會用 SSE 的 deploy 事件推出去
                from workbench.httpd import Stream
                sse = Stream()
                t.wb.streams.add(sse)
                await t.http.post("/api/deploy/stop", {"app": "hello"})
                # 等「狀態是 stopped 的那個 deploy 事件」：DeployView 是變了才推、而且是輪詢，上一步 retry 還在路上的
                # 舊快照（applying）可能比 stop 的事件先到（偶發 'applying' != 'stopped'）；所以讀到條件成立為止，不是只看第一個。
                got, seen = None, []
                deadline = asyncio.get_running_loop().time() + 20
                while got is None and asyncio.get_running_loop().time() < deadline:
                    try:
                        ev_, obj = await asyncio.wait_for(sse.q.get(), 0.25)
                    except asyncio.TimeoutError:
                        continue
                    if ev_ == "deploy":
                        seen.append(obj["deployments"][0]["state"])
                        if seen[-1] == "stopped":
                            got = obj
                self.assertIsNotNone(got, "沒有收到 stopped 的 deploy 事件，只收到 %s" % seen)
        run(go())

    def test_refusals_come_back_as_plain_results_conflict_confirm_and_unfit_devices(self):
        async def go():
            async with WbProd() as t:
                env = t.env
                env.repo.show_app("a", "AAA")
                env.repo.show_app("b", "BBB")
                await env.add_node("e1")
                await env.add_node("host", HOST)
                st, r = await t.http.post("/api/deploy/deploy", {"app": "a", "nodes": ["e1"], "wait": 8})
                self.assertTrue(r["ok"], r)
                # 被佔用：要換掉才行；check 也看得到是誰在用
                st, c = await t.http.post("/api/deploy/check", {"app": "b", "nodes": ["e1"], "sim": False})
                self.assertFalse(c["ok"])
                self.assertEqual([(x["node"], x["used_by"]) for x in c["conflicts"]], [("e1", "a")])
                self.assertEqual(next(n for n in c["nodes"] if n["name"] == "e1")["used_by"], ["a"])
                st, r = await t.http.post("/api/deploy/deploy", {"app": "b", "nodes": ["e1"], "wait": 8})
                self.assertEqual((st, r["ok"], r["code"]), (200, False, "conflict"))
                st, r = await t.http.post("/api/deploy/deploy", {"app": "b", "nodes": ["e1"], "replace": True, "wait": 8})
                self.assertTrue(r["ok"], r)
                s = await t.payload(lambda x: [r["app"] for r in t.node(x, "e1")["deploy"]["runs"]] == ["b"])      # the hub's view follows the replace; wait for it, do not sample once
                self.assertEqual(next(d for d in s["deploy"]["deployments"] if d["app"] == "a")["state"], "stopped")
                # 不符合：沒有螢幕的 host 節點，原因是白話
                st, c = await t.http.post("/api/deploy/check", {"app": "b", "nodes": ["host"], "sim": False})
                n = next(n for n in c["nodes"] if n["name"] == "host")
                self.assertFalse(n["fits"])
                self.assertTrue(n["reasons"])
                self.assertFalse(c["ok"])
                # 權限多了一類
                env.repo.commit("b", "reads the temperature", toml=SHOW_TOML % "b" + '[needs.t]\nkind = "sense.temperature"\ncount = "one"\n',
                                lua=SHOW_LUA % ("BBB2", "BBB2"))
                st, c = await t.http.post("/api/deploy/check", {"app": "b", "nodes": ["e1"], "sim": False})
                self.assertEqual(c["needs_confirm"], ["read"])
                st, r = await t.http.post("/api/deploy/deploy", {"app": "b", "nodes": ["e1"], "wait": 8})
                self.assertEqual((r["ok"], r["code"]), (False, "needs_confirm"))
                st, r = await t.http.post("/api/deploy/deploy", {"app": "b", "nodes": ["e1"], "confirm": ["read"], "wait": 8})
                self.assertTrue(r["ok"], r)
        run(go())

    def test_a_faulted_app_is_visible_with_a_reason_and_retry_is_offered_by_the_hub(self):
        async def go():
            async with WbProd(fault_threshold=1) as t:
                env = t.env
                from tests.support_deploy import BAD_LUA
                env.repo.commit("flaky", "breaks later", toml=SHOW_TOML % "flaky", lua=BAD_LUA)
                await env.add_node("e1")
                r = (await t.http.post("/api/deploy/deploy", {"app": "flaky", "nodes": ["e1"], "wait": 8}))[1]
                self.assertTrue(r["ok"], r)
                await env.tick(61)
                await t.until(lambda: env.deployer.data["deployments"]["flaky"]["state"] == "faulted")
                s = await t.payload(lambda x: any(d["state"] == "faulted" for d in (x["deploy"].get("deployments") or [])))
                d = s["deploy"]["deployments"][0]
                self.assertEqual(d["state"], "faulted")
                self.assertIn("boom", json.dumps(d["fault"], ensure_ascii=False))
                self.assertEqual(t.node(s, "e1")["deploy"]["runs"][0]["state"], "faulted")
                # 故障時畫面保留最後一張正確的：讀回的圖還拿得到
                self.assertEqual((await t.http.get("/api/deploy/evidence/flaky/e1.png"))[0], 200)
        run(go())

    def test_sleeping_device_gets_a_card_with_the_next_wake_and_joins_when_it_wakes(self):
        async def go():
            wall = FakeWall()
            async with WbProd(wall=wall) as t:
                env = t.env
                env.repo.commit("napper", "v1", toml=WOKE_TOML, lua=WOKE_LUA % "v1")
                await env.add_node("e1", EPAPER, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)                       # 醒來一次沒人理，睡著
                s = await t.payload(lambda x: any(n["name"] == "e1" for n in x["nodes"]))
                card = t.node(s, "e1")
                self.assertFalse(card["online"])
                self.assertTrue(card["deploy"]["sleepy"] and card["deploy"]["asleep"])
                self.assertEqual(card["deploy"]["link"], "sleeping")
                r = (await t.http.post("/api/deploy/deploy", {"app": "napper", "nodes": ["e1"], "wait": 0}))[1]
                self.assertTrue(r["ok"], r)
                t1 = r["deployment"]["targets"][0]
                self.assertEqual((t1["state"], t1["asleep"], t1["next_wake_at"]), ("waiting_wake", True, None))
                self.assertEqual((await t.http.get("/api/deploy/evidence/napper/e1.png"))[0], 404)      # 睡著：讀不到畫面，如實說
                await env.cycle("e1", "timer", wait=6.0)                            # 醒來、換上、又睡
                await env.wait_for(lambda: env.deployer.data["deployments"]["napper"]["last_update"].get("e1"))
                s = await t.payload(lambda x: t.node(x, "e1")["deploy"]["next_wake_at"] == wall() + 600)
                run1 = t.node(s, "e1")["deploy"]["runs"][0]
                self.assertEqual(run1["state"], "running")
                self.assertTrue(t.node(s, "e1")["deploy"]["asleep"])
                d = next(d for d in s["deploy"]["deployments"] if d["app"] == "napper")
                self.assertEqual(d["targets"][0]["next_wake_at"], wall() + 600)
        run(go())

    def test_a_screen_schedule_is_shown_read_only_on_the_device_card(self):
        """螢幕排程（SPEC-SCREEN-SCHEDULE）：工作台只讀顯示（時段、頁面、現在是哪一頁）；沒有編輯的端點。"""
        async def go():
            async with WbProd(wall=FakeWall(), tz_offset_minutes=0) as t:
                env = t.env
                for app in ("pa", "pb", "pn"):
                    env.repo.show_app(app, app.upper())
                await env.add_node("e1", "seeed-reterminal-e1002", deep=False)
                r = await env.call("schedule_set", node="e1", cap="screen", slots=[
                    {"start": "07:00", "end": "22:00", "pages": ["pa", "pb"]}, {"start": "22:00", "end": "07:00", "pages": ["pn"]}])
                self.assertTrue(r["ok"], r)
                s = await t.payload(lambda x: t.node(x, "e1")["deploy"] and t.node(x, "e1")["deploy"]["schedules"])
                sc = t.node(s, "e1")["deploy"]["schedules"][0]
                self.assertEqual(sc["key"], "e1/screen")
                self.assertEqual([(x["start"], x["end"], x["pages"], x["current"]) for x in sc["slots"]],
                                 [("07:00", "22:00", ["pa", "pb"], True), ("22:00", "07:00", ["pn"], False)])
                self.assertEqual((sc["now"]["page"], sc["now"]["keys_lent"]), ("pa", True))
                self.assertNotIn("to_boundary_seconds", sc)                              # 每分鐘都變的欄位不進推送（不然一直重畫）
                self.assertEqual(s["deploy"]["schedules"][0]["key"], "e1/screen")
                code, j = await t.http.gj("/api/deploy/schedules")
                self.assertEqual((code, len(j["schedules"])), (200, 1))
                self.assertEqual((await t.http.post("/api/deploy/schedule_set", {"node": "e1"}))[0], 404)   # 編輯 UI 先不做
        run(go())

    def test_a_device_the_workbench_never_saw_awake_still_gets_a_card(self):
        async def go():
            async with WbProd() as t:
                env = t.env
                env.repo.commit("napper", "v1", toml=WOKE_TOML, lua=WOKE_LUA % "v1")
                await env.add_node("e1", EPAPER, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)                       # 醒來一次、睡著：正式場記住它
                self.assertTrue((await env.deploy("napper", ["e1"], wait=0))["ok"])
                await t.wb.stop()                                                   # 同名的工作台會互相擠掉，先關第一個
                info = {"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}
                wb2 = Workbench(info, TEST_BOARDS, "attached")                  # 之後才開的工作台：目錄裡沒有它
                await wb2.start()
                env.extra_clients.append(wb2.client)
                try:
                    self.assertNotIn("e1", wb2.nodes)
                    card = next(n for n in wb2.nodes_view() if n["name"] == "e1")
                    self.assertEqual((card["online"], card["screens"], card["mode"]), (False, [], "sim"))
                    self.assertEqual((card["deploy"]["kind"], card["deploy"]["asleep"]), ("sim", True))
                    self.assertEqual([c["kind"] for c in card["caps"] if c["kind"] == "display.scene"], ["display.scene"])
                    self.assertEqual([(x["app"], x["state"]) for x in card["deploy"]["runs"]], [("napper", "waiting_wake")])
                finally:
                    await wb2.stop()
        run(go())

    def test_firmware_host_node_is_marked_as_not_a_physical_device(self):
        async def go():
            wall = FakeWall()
            async with WbProd(wall=wall) as t:
                env = t.env
                env.repo.commit("napper", "v1", toml=WOKE_TOML, lua=WOKE_LUA % "v1")
                n = FwNode("c1", env.hub.port, deep=True, wait_ms=3000, linger_ms=0, token=TOKEN)
                try:
                    await n.start()
                    r1 = await n.read_cycle()
                    self.assertFalse(r1["answered"], r1)
                    await env.settle()
                    self.assertTrue((await env.call("register_node", node="c1", kind="fw-host"))["ok"])
                    r = (await t.http.post("/api/deploy/deploy", {"app": "napper", "nodes": ["c1"], "wait": 0}))[1]
                    self.assertTrue(r["ok"], r)
                    w = await n.cycle("timer", timeout=40)
                    self.assertTrue(w["answered"], w)
                    await env.wait_for(lambda: env.deployer.data["deployments"]["napper"]["evidence"].get("c1"))
                    s = await t.payload(lambda x: any(a["app"] == "napper" and a["targets"][0].get("evidence") for a in x["deploy"]["deployments"]))
                    card = t.node(s, "c1")
                    self.assertEqual((card["kind"], card["real_device"]), ("fw-host", False))
                    self.assertNotIn("kind_label", card)                       # the page words the kind itself (pill.fw_host), the Hub's Chinese label is not passed on
                    ev = next(a for a in s["deploy"]["deployments"] if a["app"] == "napper")["targets"][0]["evidence"]
                    self.assertFalse(ev["real_device"])
                    st, png = await t.http.get("/api/deploy/evidence/napper/c1.png?v=" + ev["sha256"])
                    self.assertEqual((st, png[:8]), (200, PNG))
                finally:
                    await n.close()
        run(go())


class SettingsTests(Base):
    def test_settings_are_shown_with_their_declarations_and_changed_and_reset_through_the_hub(self):
        async def go():
            async with WbProd() as t:
                env = t.env
                env.repo.commit("tuned", "v1", toml=SETTINGS_TOML, lua=SHOW_LUA % ("one", "one"))
                await env.add_node("e1")
                self.assertTrue((await t.http.post("/api/deploy/deploy", {"app": "tuned", "nodes": ["e1"], "wait": 8}))[1]["ok"])

                async def settings():
                    return (await t.http.gj("/api/deploy/app/tuned"))[1]["deployment"]["settings"]
                s = await settings()
                self.assertEqual({k: d["kind"] for k, d in s["decls"].items()}, {"sort": "choice", "sound": "toggle", "every": "number"})
                self.assertEqual((s["decls"]["every"]["min"], s["decls"]["every"]["max"], s["decls"]["sort"]["label"]), (5, 60, "Order"))
                self.assertEqual((s["overrides"], s["effective"]["every"]), ({}, 30))
                st, r = await t.http.post("/api/deploy/set_settings", {"app": "tuned", "values": {"every": 10, "greeting": "yo"}})
                self.assertEqual((st, r["ok"]), (200, True), r)
                s = await settings()
                self.assertEqual((s["overrides"], s["effective"]["every"], s["defaults"]["every"]), ({"every": 10, "greeting": "yo"}, 10, 30))
                st, r = await t.http.post("/api/deploy/set_settings", {"app": "tuned", "reset": ["every"]})
                self.assertTrue(r["ok"], r)
                self.assertEqual((await settings())["overrides"], {"greeting": "yo"})
                # the Hub's validation, in the language of the page; nothing is changed
                st, r = await t.http.post("/api/deploy/set_settings?lang=zh-TW", {"app": "tuned", "values": {"every": 99}})
                self.assertEqual((st, r["ok"], r["code"]), (200, False, "bad_settings"))
                self.assertIn("要在 5 到 60 之間", r["reasons"][0])
                self.assertEqual((await settings())["overrides"], {"greeting": "yo"})
                # a request of the wrong shape
                for body in ({"values": {"every": 10}}, {"app": "tuned", "values": [1]}, {"app": "tuned", "reset": "every"}, {"app": "tuned", "reset": [1]}):
                    self.assertEqual((await t.http.post("/api/deploy/set_settings", body))[0], 400, body)
        run(go())

    def test_a_secret_looking_setting_can_be_set_but_never_comes_back(self):
        async def go():
            async with WbProd() as t:
                env = t.env
                env.repo.commit("tuned", "v1", toml=SETTINGS_TOML, lua=SHOW_LUA % ("one", "one"))
                await env.add_node("e1")
                seen = [await t.http.post("/api/deploy/check", {"app": "tuned", "nodes": ["e1"], "sim": False})]
                seen.append(await t.http.post("/api/deploy/deploy", {"app": "tuned", "nodes": ["e1"], "wait": 8}))
                seen.append(await t.http.post("/api/deploy/set_settings", {"app": "tuned", "values": {"api_token": "typed-by-hand"}}))
                self.assertTrue(seen[-1][1]["ok"], seen[-1])
                self.assertEqual(env.deployer.data["deployments"]["tuned"]["settings"], {"api_token": "typed-by-hand"})      # the app does get it
                await t.payload(lambda x: any(d["settings"]["overrides"] for d in x["deploy"]["deployments"]))
                await env.settle()
                info = (await t.http.gj("/api/deploy/app/tuned"))[1]
                seen += [info, await t.http.gj("/api/deploy/state"), await t.state(), [e for e in env.hub.trace.events if e["ev"].startswith("deploy")]]
                for text in (json.dumps(x, ensure_ascii=False, default=str) for x in seen):
                    self.assertNotIn("typed-by-hand", text)
                    self.assertNotIn("from-the-toml", text)
                s = info["deployment"]["settings"]
                self.assertEqual((s["secret"], s["effective"]["api_token"], list(s["overrides"])), (["api_token"], None, ["api_token"]))
                self.assertEqual(s["effective"]["greeting"], "hi")
        run(go())


class RemoveTests(Base):
    """The Hub side of hub.deploy.remove has its own tests; here it is a stub that records what the workbench sends."""

    def test_remove_passes_devices_and_data_to_the_hub_and_brings_its_answer_back(self):
        async def go():
            async with WbProd() as t:
                env, calls = t.env, []
                env.repo.show_app("hello", "one")
                await env.add_node("e1")
                self.assertTrue((await env.deploy("hello", ["e1"]))["ok"])

                async def m_remove(a):
                    calls.append({k: v for k, v in a.items() if k != "lang"})
                    if a.get("nodes") == ["busy"]:
                        return env.deployer._fail("scheduled", "%s: change the schedule first" % a["lang"])
                    env.deployer.data["deployments"].pop(a["app"], None)
                    return {"ok": True, "message": "gone", "reasons": [], "conflicts": [], "needs_confirm": [], "deployment": None}
                env.deployer.m_remove = m_remove
                await t.payload(lambda x: x["deploy"]["deployments"])
                st, r = await t.http.post("/api/deploy/remove?lang=en", {"app": "hello", "nodes": ["busy"]})
                self.assertEqual((st, r["ok"], r["code"], r["message"]), (200, False, "scheduled", "en: change the schedule first"))
                st, r = await t.http.post("/api/deploy/remove", {"app": "hello", "delete_data": True})
                self.assertEqual((st, r["ok"], r["deployment"]), (200, True, None))
                self.assertEqual(calls, [{"app": "hello", "nodes": ["busy"]}, {"app": "hello", "delete_data": True}])
                await t.payload(lambda x: not x["deploy"]["deployments"])                       # the pages see it at once
                for body in ({"nodes": ["e1"]}, {"app": "hello", "nodes": "e1"}, {"app": "hello", "delete_data": "yes"}):
                    self.assertEqual((await t.http.post("/api/deploy/remove", body))[0], 400, body)
                self.assertEqual(len(calls), 2)
        run(go())


    def test_remove_through_the_page_really_takes_the_app_off(self):
        async def go():
            async with WbProd() as t:
                env = t.env
                env.repo.show_app("hello", "one")
                await env.add_node("e1")
                self.assertTrue((await env.deploy("hello", ["e1"]))["ok"])
                await t.payload(lambda x: x["deploy"]["deployments"])
                st, r = await t.http.post("/api/deploy/remove?lang=en", {"app": "hello", "delete_data": True})
                self.assertEqual((st, r["ok"]), (200, True), r)
                await t.payload(lambda x: not x["deploy"]["deployments"])
                self.assertEqual((await env.call("status"))["deployments"], [])
        run(go())


class LateStatusTests(Base):
    def test_a_first_status_that_fails_does_not_switch_the_installs_off_for_good(self):
        """The Hub has the installs and could not say what is installed at the moment the workbench connected."""
        async def go():
            async with ProdEnv() as env:
                real, failed = env.deployer.m_status, []

                async def busy(a):
                    if not failed:
                        failed.append(1)
                        raise msg.Failure("not now")
                    return await real(a)
                env.deployer.m_status = busy
                wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}, TEST_BOARDS)
                with mock.patch("workbench.deployview.REFRESH_SECONDS", 0.1):
                    await wb.start()
                    try:
                        self.assertEqual((failed, wb.deploy.enabled), ([1], False))
                        for _ in range(100):
                            if wb.deploy.enabled:
                                break
                            await asyncio.sleep(0.05)
                        self.assertTrue(wb.deploy.enabled)
                        self.assertTrue(wb.connected)
                    finally:
                        await wb.stop()
        run(go())


class NotAProductionHubTests(Base):
    def test_everything_is_switched_off_with_a_plain_reason_when_the_hub_is_not_production(self):
        async def go():
            async with HubEnv(self) as henv:
                wb = Workbench({"host": "127.0.0.1", "port": henv.hub.port, "token": "test-token"}, TEST_BOARDS)
                await wb.start()
                self.assertEqual(wb._loops_started, set(), "nobody asks this Hub again and again for what it does not have")
                henv.clients.append(wb.client)
                srv = server.build(wb)
                await srv.start()
                try:
                    http = Http(srv.port)
                    st, s = await http.gj("/api/state")
                    self.assertFalse(s["hub"]["deploy"])
                    self.assertEqual(s["deploy"]["enabled"], False)
                    self.assertNotIn("why", s["deploy"])                      # the page words it (deploy.not_live); the server only says it is off
                    st, r = await http.post("/api/deploy/check", {"app": "x", "nodes": ["e1"]})
                    self.assertEqual(st, 409)
                    self.assertIn("not the Live one", r["error"])
                    st, r_zh = await http.post("/api/deploy/check?lang=zh-TW", {"app": "x", "nodes": ["e1"]})
                    self.assertIn("試用的 Hub", r_zh["error"])
                    self.assertNotIn("正式場", r["error"] + r_zh["error"])
                    self.assertEqual((await http.post("/api/deploy/deploy", {"app": "x"}))[0], 409)
                    self.assertEqual((await http.get("/api/deploy/evidence/x/e1.png"))[0], 409)
                    st, s2 = await http.gj("/api/deploy/state")
                    self.assertEqual(s2["enabled"], False)
                finally:
                    await srv.stop()
                    await wb.stop()
        run(go())


class FrontEndSourceTests(unittest.TestCase):
    """瀏覽器那邊的程式至少要語法正確（沒有 node 就略過）。"""

    def test_scripts_parse_and_are_wired_into_the_page(self):
        static = ROOT / "workbench" / "static"
        html = (static / "index.html").read_text(encoding="utf-8")
        self.assertIn('/deploy.js', html)
        self.assertIn('/deploy.css', html)
        for part in ('/i18n.js', '/runtargets.js', '/devices.js', '/devices.css', '/boards.js', '/boards.css'):
            self.assertIn(part, html)
        node = shutil.which("node")
        if node is None:
            self.skipTest("這台沒有 node")
        for js in ("deploy.js", "runtargets.js", "app.js", "vibe.js", "devices.js", "i18n.js", "ia.js", "boards.js"):
            r = subprocess.run([node, "--check", str(static / js)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, "%s：%s" % (js, r.stderr))


class InstallDialogTests(NodeRun):
    def test_an_app_that_was_removed_while_its_picture_was_waited_for(self):
        """The Hub answers an install with no deployment then: the dialog says it, instead of standing at its last step."""
        got = self.run_js(r"""
            openPage(null, false);
            window.addEventListener = () => {};
            window.I18N = { has: () => false, kind: k => k };
            const chk = { ok: true, nodes: [{ name: 'e1', fits: true, online: true, kind: 'device' }], conflicts: [], needs_confirm: [], reasons: [], permissions: {} };
            const box = el('div'); box.isConnected = true; box.firstChild = el('div'); box.classList = { add() {} };
            const answers = { '/api/deploy/app/x': { versions: [{ version: 'v1', short: 'v1', subject: 's' }], deployment: null, message: '' }, '/api/deploy/check': chk, '/api/deploy/deploy': { ok: true, deployment: null } };
            Object.assign(EW, { store: { hub: { deploy: true } }, toast() {}, nameOf: x => x, appName: x => x, modal: (t, ...k) => { box.append(...k); return box; },
              api: async p => { if (p in answers) return answers[p]; throw new Error('no ' + p); } });
            globalThis.document.querySelectorAll = () => [];
            require(DEPLOY_PATH);
            await window.Deploy.open('x', { nodes: ['e1'] });
            button(box, 'install.go').on.click();
            await new Promise(r => setTimeout(r, 50));
            return box.textContent;
        """.replace("DEPLOY_PATH", json.dumps(str(STATIC / "deploy.js"))))
        self.assertIn("install.gone", got)
        self.assertNotIn("install.step.reading", got)


if __name__ == "__main__":
    unittest.main()
