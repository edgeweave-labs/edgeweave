"""A device that sleeps is read back on every wake-up: the picture that an app just sent is saved as evidence before the device sleeps again.

A simulated deep-sleep device (FakeDevice.cycle with linger = the seconds the connection stays open after the answer, like the firmware's linger_ms),
a real Hub and a real weave-rt. Checks: wake, picture, evidence saved (PNG, node_id, boot_id, sha256, time), asleep again; a read that cannot be
done is skipped without an error and without holding the device; a screen schedule credits only the page that is on the screen.
"""
import asyncio
import hashlib
import unittest

from tests import test_deploy_schedule as S
from tests.support import build
from tests.support_deploy import EPAPER, SHOW_TOML, FakeWall, ProdEnv

LINGER = 0.6
COUNT_TOML = SHOW_TOML % "counter" + '[needs.z]\nkind = "node.sleep"\ncount = "all"\n'
COUNT_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local sleeps = weave.need("z")
local n = 0
for _, c in ipairs(sleeps) do
  c:on("woke", function(ev)
    n = n + 1
    for _, s in ipairs(screens) do
      s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "wake " .. n, tier = "small", color = "black" } } }, 900)
    end
  end)
end
'''


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 150))


class WakeEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")

    def test_every_wake_with_a_picture_is_read_back_before_the_device_sleeps(self):
        async def go():
            wall = FakeWall()
            async with ProdEnv(wall=wall) as env:
                env.repo.commit("counter", "counter", toml=COUNT_TOML, lua=COUNT_LUA)
                node = await env.add_node("e1", EPAPER, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)
                self.assertTrue((await env.deploy("counter", ["e1"], wait=0))["ok"])
                w1 = await env.cycle("e1", "timer", wait=6.0, linger=LINGER)           # the first wake after the install (read back with a hold)
                self.assertTrue(w1["answered"], w1)
                await env.wait_for(lambda: env.deployer.data["deployments"]["counter"]["evidence"].get("e1"))
                ev1 = env.deployer.data["deployments"]["counter"]["evidence"]["e1"]
                self.assertNotEqual(ev1.get("readback"), "unavailable", ev1)

                wall.advance(900)
                before = len(env.events("rpc_request", method="hold"))
                w2 = await env.cycle("e1", "timer", wait=6.0, linger=LINGER)           # an ordinary wake-up: read back, no hold, no retry
                self.assertTrue(w2["answered"], w2)
                self.assertEqual(w2["sleep_seconds"], 900)
                self.assertEqual(len(env.events("rpc_request", method="hold")), before)          # the device was not kept awake for the read
                ev2 = env.deployer.data["deployments"]["counter"]["evidence"]["e1"]
                self.assertEqual(ev2["at"], wall())                                              # taken in this wake, not an old one
                self.assertNotEqual(ev2["sha256"], ev1["sha256"])                                # a new picture ("wake 2")
                fb = node.providers["screen"].fb
                self.assertEqual(ev2["sha256"], hashlib.sha256(fb).hexdigest())                  # it is what is on the screen now
                self.assertTrue(ev2["sha256_verified"] and ev2["identity_matches_pool"])
                self.assertEqual(ev2["node_id"], "0x%016x" % node.client.node_id)
                self.assertEqual(ev2["boot_id"], w2["boot_id"])
                png = env.state_path / ev2["png"]
                self.assertTrue(png.exists())
                self.assertEqual(png.parent, env.state_path / "evidence" / "counter")             # the same place and name as the read-back after an install
                # `weave deploy status` shows it, with its age
                st = (await env.status("counter"))["targets"][0]
                self.assertEqual((st["asleep"], st["evidence"]["sha256"], st["evidence"]["at"]), (True, ev2["sha256"], wall()))
                self.assertFalse(env.events("deploy_error"))

                # a wake where the connection closes right after the answer: nothing to read, skipped without an error, the old evidence stays
                wall.advance(900)
                w3 = await env.cycle("e1", "timer", wait=6.0, linger=0.0)
                self.assertTrue(w3["answered"], w3)
                self.assertEqual(w3["sleep_seconds"], 900)
                await asyncio.sleep(0.3)
                self.assertEqual(env.deployer.data["deployments"]["counter"]["evidence"]["e1"], ev2)
                self.assertFalse(env.events("deploy_error"))
                self.assertEqual(env.deployer._waking, {})
        run(go())

    def test_a_hint_without_a_picture_is_not_read_back(self):
        async def go():
            wall = FakeWall()
            async with ProdEnv(wall=wall) as env:
                S.Base.pages(env, wake=900, pa="hint:PA")
                await env.add_node("e1", EPAPER, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)
                self.assertTrue((await env.deploy("pa", ["e1"], wait=0))["ok"])
                await env.cycle("e1", "timer", wait=6.0, linger=LINGER)               # draws
                await env.wait_for(lambda: env.deployer.data["deployments"]["pa"]["evidence"].get("e1"))
                at = env.deployer.data["deployments"]["pa"]["evidence"]["e1"]["at"]
                wall.advance(900)
                w = await env.cycle("e1", "timer", wait=6.0, linger=LINGER)           # nothing changed: only a hint
                self.assertTrue(w["answered"], w)
                self.assertEqual(env.deployer.data["deployments"]["pa"]["evidence"]["e1"]["at"], at)
        run(go())


class ScheduledScreenEvidenceTests(S.Base):
    def test_only_the_page_on_the_screen_gets_the_new_picture(self):
        async def go():
            async with S.env_of() as env:
                self.pages(env, wake=7200, pa="woke:PA", pn="woke:PN")
                await env.add_node("e1", S.BOARD, deep=True)
                await env.cycle("e1", "first_boot", wait=0.3)
                self.assertTrue((await self.set_schedule(env, self.slots(["pa"])))["ok"])
                ev = lambda app: env.deployer.data["deployments"][app]["evidence"].get("e1")   # noqa: E731
                await env.cycle("e1", "timer", wait=6.0, linger=LINGER)               # 08:00: the day page pa draws, pn is held back
                await env.wait_for(lambda: ev("pa"))
                self.assertNotEqual(ev("pa").get("readback"), "unavailable", ev("pa"))
                self.assertIsNone(ev("pn"))
                self.assertFalse((env.state_path / "evidence" / "pn").exists())
                t_day = ev("pa")["at"]
                env.wall.advance(900)
                await env.cycle("e1", "timer", wait=6.0, linger=LINGER)               # still the day: pa is read back again, pn still has nothing
                self.assertEqual(ev("pa")["at"], env.wall())
                self.assertGreater(ev("pa")["at"], t_day)
                self.assertIsNone(ev("pn"))
                env.wall.advance(14 * 3600)                                           # 22:15: the night page pn is on the screen now
                t_pa = ev("pa")["at"]
                await env.cycle("e1", "timer", wait=6.0, linger=LINGER)
                await env.wait_for(lambda: ev("pn"))
                self.assertEqual(ev("pn")["at"], env.wall())
                self.assertEqual(ev("pa")["at"], t_pa)                                # pa is held back at night: no new picture for it
                await env.hub.storage.settled()                                       # the picture is on its way to the disk
                self.assertTrue((env.state_path / ev("pn")["png"]).exists())
                self.assertFalse(env.events("deploy_error"))
        run(go())


if __name__ == "__main__":
    unittest.main()
