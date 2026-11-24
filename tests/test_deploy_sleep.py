"""會睡覺的節點上線：它在睡 → 等它醒來 → 醒來後換上並更新狀態。用既有的「醒了」機制與虛擬時鐘，不真的等。

Python 模擬節點（cycle）和 Linux 版 C 節點（build/fw/edgeweave-node-host）各跑一次；兩者都不是真機。
"""
import asyncio
import unittest

from hub import ids
from sim.hoststatus import FixedHostStatus
from tests.support import ROOT, build
from tests.support_env import FakeClock
from tests.support_deploy import HOST, EPAPER, SHOW_TOML, TOKEN, FakeWall, ProdEnv, commit_ticker, photos_for
from tests.support_fw import FwNode


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 150))


def usage_for(clock):
    return photos_for()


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


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")
        build("build/fw/edgeweave-node-host")


class SleepyPythonNodeTests(Base):
    def test_asleep_at_deploy_then_woken_picture_status_and_link_health(self):
        async def go():
            wall, clock = FakeWall(), FakeClock()
            async with ProdEnv(wall=wall) as env:
                commit_ticker(env)
                await env.add_node("host", HOST, clock=clock, host_status=FixedHostStatus())
                await env.add_node("e1", EPAPER, deep=True, clock=clock)
                r0 = await env.cycle("e1", "first_boot", wait=0.3)         # 先醒來一次、沒人理，睡著：正式場記住它的能力
                self.assertFalse(r0["answered"])
                self.assertNotIn("e1", {n["name"] for n in env.hub.directory.nodes.values()})
                nodes = {n["name"]: n for n in (await env.call("nodes"))["nodes"]}
                self.assertEqual((nodes["e1"]["online"], nodes["e1"]["sleepy"], nodes["e1"]["asleep"]), (False, True, True))
                self.assertEqual(nodes["e1"]["link"], "sleeping")

                r = await env.deploy("wake-ticker", ["e1"], wait=0)
                self.assertTrue(r["ok"], r)
                d = r["deployment"]
                self.assertEqual(d["state"], "waiting_wake")
                t = d["targets"][0]
                self.assertEqual((t["state"], t["asleep"], t["next_wake_at"]), ("waiting_wake", True, None))
                self.assertIn("wake", d["headline"])
                self.assertIn("wake time not known yet", d["headline"])
                self.assertIsNone(env.deployer.runs["wake-ticker"].host)             # 它在睡：app 還沒啟動
                self.assertEqual(env.events("app_start"), [])

                w = await env.cycle("e1", "timer", wait=6.0)                      # 醒來
                self.assertTrue(w["answered"], w)
                self.assertEqual(w["sleep_seconds"], 900)
                await env.wait_for(lambda: env.deployer.data["deployments"]["wake-ticker"]["last_update"].get("e1"))
                st = await env.status("wake-ticker")
                t = st["targets"][0]
                self.assertEqual((st["state"], t["state"]), ("running", "running"))      # 醒來換好之後狀態更新
                self.assertTrue(t["asleep"])                                            # 它又睡了
                self.assertEqual(t["next_wake_at"], wall() + 900)
                self.assertEqual(t["wake_in_seconds"], 900)
                self.assertEqual(t["link"], "sleeping")
                self.assertEqual(t["evidence"]["readback"], "unavailable")              # 睡覺的節點讀不到畫面：誠實說讀不到
                self.assertIn("asleep", t["evidence"]["reason"])
                self.assertTrue(env.events("deploy_up"))
                # 沒醒來的健康度：過了預期時間 → overdue；超過兩倍 → lost
                wall.advance(901)
                self.assertEqual((await env.status("wake-ticker"))["targets"][0]["link"], "overdue")
                self.assertEqual((await env.status("wake-ticker"))["targets"][0]["wake_in_seconds"], 0)
                wall.advance(1000)
                self.assertEqual((await env.status("wake-ticker"))["targets"][0]["link"], "lost")
                # 下一次醒來：內容沒變，只回 hint，仍是 running，預計醒來時間更新
                wall.advance(100)
                await env.tick(900)
                clock.advance(900)
                w2 = await env.cycle("e1", "timer", wait=6.0)
                self.assertTrue(w2["answered"], w2)
                t = (await env.status("wake-ticker"))["targets"][0]
                self.assertEqual((t["state"], t["link"], t["next_wake_at"]), ("running", "sleeping", wall() + 900))
        run(go())

    def test_a_new_version_waits_for_the_next_wake_and_the_old_picture_stays_until_then(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.commit("napper", "v1", toml=WOKE_TOML, lua=WOKE_LUA % "v1")
                await env.add_node("e1", EPAPER, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)
                self.assertTrue((await env.deploy("napper", ["e1"], wait=0))["ok"])
                await env.cycle("e1", "timer", wait=6.0)
                await env.wait_for(lambda: env.deployer.data["deployments"]["napper"]["last_update"].get("e1"))
                pic1 = env.nodes["e1"].providers["screen"].fb
                self.assertEqual((await env.status("napper"))["state"], "running")
                v2 = env.repo.commit("napper", "v2", toml=WOKE_TOML, lua=WOKE_LUA % "v2")
                r = await env.deploy("napper", ["e1"], wait=0)
                self.assertEqual(r["deployment"]["version"], v2)
                self.assertEqual(r["deployment"]["state"], "waiting_wake")               # 換版本：等下次醒來
                self.assertEqual(r["deployment"]["targets"][0]["last_update"], None)
                self.assertEqual(env.nodes["e1"].providers["screen"].fb, pic1)           # 醒來之前，畫面還是舊的
                await env.cycle("e1", "timer", wait=6.0)
                await env.wait_for(lambda: env.deployer.data["deployments"]["napper"]["last_update"].get("e1"))
                pic2 = env.nodes["e1"].providers["screen"].fb
                self.assertNotEqual(pic2, pic1)
                self.assertEqual((await env.status("napper"))["state"], "running")
                rb = await env.call("rollback", app="napper", wait=0)                    # 回到上一版：同樣等醒來
                self.assertTrue(rb["ok"], rb)
                self.assertEqual(rb["deployment"]["state"], "waiting_wake")
                await env.cycle("e1", "timer", wait=6.0)
                await env.wait_for(lambda: env.deployer.data["deployments"]["napper"]["last_update"].get("e1"))
                self.assertEqual(env.nodes["e1"].providers["screen"].fb, pic1)           # 醒來之後換回舊的
        run(go())

    def test_an_awake_target_runs_now_and_the_sleeper_joins_when_it_wakes(self):
        async def go():
            wall, clock = FakeWall(), FakeClock()
            async with ProdEnv(wall=wall) as env:
                commit_ticker(env)
                await env.add_node("host", HOST, clock=clock, host_status=FixedHostStatus())
                await env.add_node("e1", EPAPER, deep=True, clock=clock)
                await env.add_node("e2", EPAPER, clock=clock)
                await env.cycle("e1", "first_boot", wait=0.3)
                r = await env.deploy("wake-ticker", ["e1", "e2"], wait=8.0)
                self.assertTrue(r["ok"], r)
                d = r["deployment"]
                self.assertEqual({t["node"]: t["state"] for t in d["targets"]}, {"e1": "waiting_wake", "e2": "running"})
                self.assertEqual(d["state"], "waiting_wake")                              # 還有一台在等
                e2 = next(t for t in d["targets"] if t["node"] == "e2")
                self.assertEqual(e2["evidence"]["sha256"], (await env.shot("e2"))["sha256"])
                await env.cycle("e1", "timer", wait=6.0)
                await env.wait_for(lambda: env.deployer.data["deployments"]["wake-ticker"]["last_update"].get("e1"))
                self.assertEqual(len(env.events("deploy_rebind")), 1)                     # 新出現的目標：重綁一次
                st = await env.status("wake-ticker")
                self.assertEqual({t["node"]: t["state"] for t in st["targets"]}, {"e1": "running", "e2": "running"})
                self.assertEqual(st["state"], "running")
        run(go())


class SleepyFirmwareHostNodeTests(Base):
    def test_c_node_wakes_gets_the_picture_and_the_screen_is_read_back_as_evidence(self):
        async def go():
            wall, clock = FakeWall(), FakeClock()
            async with ProdEnv(wall=wall) as env:
                commit_ticker(env)
                await env.add_node("host", HOST, clock=clock, host_status=FixedHostStatus())
                n = FwNode("c1", env.hub.port, deep=True, wait_ms=3000, linger_ms=0, token=TOKEN)
                try:
                    await n.start()
                    r1 = await n.read_cycle()                                   # 第一次醒來沒人理，睡著
                    self.assertFalse(r1["answered"], r1)
                    await env.settle()
                    reg = await env.call("register_node", node="c1", kind="fw-host")
                    self.assertTrue(reg["ok"], reg)
                    nodes = {x["name"]: x for x in (await env.call("nodes"))["nodes"]}
                    self.assertEqual((nodes["c1"]["kind"], nodes["c1"]["real_device"], nodes["c1"]["asleep"]), ("fw-host", False, True))
                    r = await env.deploy("wake-ticker", ["c1"], wait=0)
                    self.assertTrue(r["ok"], r)
                    self.assertEqual(r["deployment"]["state"], "waiting_wake")
                    w = await n.cycle("timer", timeout=40)                      # 醒來；請它多醒著幾秒好讀回畫面
                    self.assertTrue(w["answered"], w)
                    await env.wait_for(lambda: env.deployer.data["deployments"]["wake-ticker"]["evidence"].get("c1"))
                    st = await env.status("wake-ticker")
                    t = st["targets"][0]
                    self.assertEqual((st["state"], t["state"], t["kind"]), ("running", "running", "fw-host"))
                    ev = t["evidence"]
                    self.assertNotIn("readback", ev, ev)                         # 真的讀回來了
                    self.assertEqual(ev["node_id"], "0x%016x" % ids.node_id_for("c1"))
                    self.assertTrue(ev["sha256_verified"] and ev["identity_matches_pool"])
                    self.assertFalse(ev["real_device"])
                    self.assertIn("not a result from a physical device", ev["note"])
                    self.assertEqual(ev["boot_id"], env.hub.registry[ids.node_id_for("c1")].boot_id)
                    self.assertEqual(t["next_wake_at"], wall() + 900)
                    self.assertTrue((env.state_path / ev["png"]).exists())
                finally:
                    await n.close()
        run(go())


if __name__ == "__main__":
    unittest.main()
