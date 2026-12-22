"""hub.deploy.remove: an app is taken off devices, so that the device is free again (hub.devices can remove it) and nothing of the install is left behind."""
import json
import unittest

from tests.support_deploy import ProdEnv
from tests.test_deploy_flow import Base, conforms, run

STORE_LUA = '''local weave = require "weave"
local screens = weave.need("s")
weave.store.set("seen", 1)
for _, s in ipairs(screens) do
  s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "kept", tier = "small", color = "black" } } })
end
'''


class RemoveTests(Base):
    def test_removing_the_last_device_forgets_the_install_and_frees_the_device(self):
        async def go():
            async with ProdEnv() as env:
                sha = env.repo.show_app("a", "one")
                await env.add_node("e1")
                await env.deploy("a", ["e1"])
                pic = (await env.shot("e1"))["sha256"]
                self.assertTrue((env.state_path / "versions" / "a" / sha).is_dir())
                self.assertTrue(any((env.state_path / "evidence" / "a").iterdir()))
                r = await env.call("remove", app="a")
                conforms(self, "remove", r)
                self.assertTrue(r["ok"], r)
                self.assertIsNone(r.get("deployment"))
                self.assertIsNone(env.deployer.runs.get("a"))
                self.assertEqual((await env.shot("e1"))["sha256"], pic)                     # the device keeps its last picture
                self.assertEqual(await env.status(), [])
                self.assertEqual([x["id"] for x in (await env.call("status"))["available"]], ["a"])       # it can be installed again
                self.assertFalse((env.state_path / "versions" / "a").exists())
                self.assertFalse((env.state_path / "evidence" / "a").exists())
                self.assertNotIn("a", json.loads((env.state_path / "state.json").read_text())["deployments"])
                n = {x["name"]: x for x in (await env.call("nodes"))["nodes"]}
                self.assertEqual(n["e1"]["used_by"], [])
                self.assertEqual(len(env.events("deploy_removed")), 1)
                self.assertTrue((await env.deploy("a", ["e1"]))["ok"])
        run(go())

    def test_a_stopped_app_no_longer_keeps_its_device_from_being_removed(self):
        from hub.devices import Devices

        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("a", "one")
                n = await env.add_node("e1")
                devices = Devices(env.deployer)
                await env.deploy("a", ["e1"])
                await env.call("stop", app="a")
                await n.close()
                env.nodes.pop("e1")
                await env.settle()
                self.assertEqual((await devices.m_remove({"node": "e1"}))["code"], "in_use")
                self.assertTrue((await env.call("remove", app="a"))["ok"])
                self.assertTrue((await devices.m_remove({"node": "e1"}))["ok"])
        run(go())

    def test_removing_one_of_two_devices_leaves_the_app_on_the_other(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("a", "one")
                await env.add_node("e1")
                await env.add_node("e2")
                await env.deploy("a", ["e1", "e2"])
                r = await env.call("remove", app="a", nodes=["e1"])
                self.assertTrue(r["ok"], r)
                await env.settle()
                a = await env.status("a")
                self.assertEqual(([t["node"] for t in a["targets"]], a["state"]), (["e2"], "running"))
                self.assertEqual(a["history"][0]["action"], "removed")
                env.repo.show_app("b", "two")
                self.assertTrue((await env.deploy("b", ["e1"]))["ok"])                      # e1 is free, no replace needed
        run(go())

    def test_a_stopped_app_stays_stopped_when_one_device_goes(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("a", "one")
                await env.add_node("e1")
                await env.add_node("e2")
                await env.deploy("a", ["e1", "e2"])
                await env.call("stop", app="a")
                self.assertTrue((await env.call("remove", app="a", nodes=["e1"]))["ok"])
                self.assertEqual((await env.status("a"))["state"], "stopped")
                self.assertIsNone(env.deployer.runs.get("a"))
        run(go())

    def test_the_apps_data_stays_unless_asked(self):
        async def go():
            async with ProdEnv() as env:
                env.repo.show_app("a", "one")
                env.repo.commit("a", "store", lua=STORE_LUA)
                await env.add_node("e1")
                await env.add_node("e2")
                store = env.state_path / "appdata" / "a.json"
                await env.deploy("a", ["e1", "e2"])
                self.assertTrue(store.is_file())
                r = await env.call("remove", app="a", nodes=["e1"], delete_data=True)              # still used on e2: nothing happens
                self.assertEqual((r["ok"], r["code"]), (False, "data_in_use"))
                self.assertEqual(len((await env.status("a"))["targets"]), 2)
                await env.call("remove", app="a")
                self.assertTrue(store.is_file())
                await env.deploy("a", ["e1"])
                self.assertTrue((await env.call("remove", app="a", delete_data=True))["ok"])
                self.assertFalse(store.exists())
        run(go())

    def test_refusals(self):
        async def go():
            async with ProdEnv() as env:
                for app in ("pa", "pb"):
                    env.repo.show_app(app, app)
                await env.add_node("e1")
                self.assertEqual((await env.call("remove", app="ghost"))["code"], "not_deployed")
                r = await env.call("schedule_set", node="e1", cap="screen", slots=[{"start": "00:00", "end": "12:00", "pages": ["pa"]}, {"start": "12:00", "end": "00:00", "pages": ["pb"]}])
                self.assertTrue(r["ok"], r)
                r = await env.call("remove", app="pa")
                conforms(self, "remove", r)
                self.assertEqual((r["ok"], r["code"]), (False, "scheduled"))
                self.assertIn("e1/screen", r["message"])
                self.assertEqual((await env.call("remove", app="pa", nodes=["nope"]))["code"], "bad_node")
                self.assertEqual((await env.call("remove", app="pa", nodes=[]))["code"], "bad_node")
                self.assertEqual(len(await env.status()), 2)
        run(go())


if __name__ == "__main__":
    unittest.main()
