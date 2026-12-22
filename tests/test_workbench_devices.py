"""The workbench's Devices page API: /api/devices and /api/device/rename|remove|restore against a Live Hub (hub.devices), and what it says
against a Hub that is not Live. Devices are simulated; Hub and workbench listen on 127.0.0.1 with automatic ports."""
import asyncio
import unittest

from tests.support import ROOT, build
from tests.support_async import HubEnv
from tests.support_deploy import C6, EPAPER, TOKEN, FakeWall
from tests.test_device_refused import attempt
from tests.test_hub_devices import DevEnv
from tests.test_workbench import Http
from tests.test_workbench_deploy import WbProd
from workbench import server
from workbench.core import Workbench
from tests.paths import TEST_BOARDS  # noqa: E402


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 150))


class WbDev(WbProd):
    def __init__(self, **kw):
        self.env = DevEnv(**kw)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/weave-rt")
        build("build/libweave_scene.so")


class LiveHubTests(Base):
    def test_a_name_too_long_for_one_message_fails_alone(self):
        async def go():
            async with WbDev() as t:
                await t.env.add_node("e1", EPAPER)
                st, r = await t.http.post("/api/device/rename", {"node": "e1", "name": "x" * 1_200_000})
                self.assertEqual((st, r["ok"], "too much" in r["error"]), (413, False, True), str(r)[:200])
                self.assertTrue(t.wb.connected and not t.wb.client.closed.is_set())
                self.assertEqual((await t.http.post("/api/device/rename", {"node": "e1", "name": "Kitchen"}))[0], 200)
        run(go())

    def test_the_list_is_in_the_state_and_follows_rename(self):
        async def go():
            async with WbDev() as t:
                env = t.env
                await env.add_node("e1", EPAPER)
                await env.add_node("c1", C6)
                s = await t.http.gj("/api/devices")
                self.assertTrue(s[1]["enabled"])
                self.assertEqual(sorted(d["name"] for d in s[1]["devices"]), ["c1", "e1"])
                state = await t.state()
                self.assertTrue(state["devices"]["enabled"])
                st, r = await t.http.post("/api/device/rename", {"node": "e1", "name": "Kitchen frame"})
                self.assertEqual((st, r["ok"]), (200, True))
                await t.until(lambda: next(d for d in t.wb.devices.devices if d["name"] == "e1")["label"] == "Kitchen frame")
                self.assertEqual(next(d for d in (await t.http.gj("/api/devices"))[1]["devices"] if d["name"] == "e1")["label"], "Kitchen frame")
                # the timeline says it in both languages
                st, tl = await t.http.gj("/api/timeline?limit=500")
                self.assertTrue(any(i["text"] == "e1 is now called Kitchen frame" for i in tl["items"]))
                st, tl = await t.http.gj("/api/timeline?limit=500&lang=zh-TW")
                self.assertTrue(any(i["text"] == "e1 改名為 Kitchen frame" for i in tl["items"]))
                # bad names get a plain answer
                st, r = await t.http.post("/api/device/rename", {"node": "c1", "name": "kitchen frame"})
                self.assertEqual((st, r["ok"], r["code"]), (409, False, "name_taken"))
                self.assertEqual(r["error"], "Another device already has that name.")
                st, r = await t.http.post("/api/device/rename?lang=zh-TW", {"node": "c1", "name": "kitchen frame"})
                self.assertEqual(r["error"], "已經有另一台裝置用這個名字了。")
                st, r = await t.http.post("/api/device/rename", {"node": "nobody", "name": "x"})
                self.assertEqual((st, r["code"]), (409, "no_such_device"))
                st, r = await t.http.post("/api/device/rename", {"name": "x"})
                self.assertEqual(st, 400)
        run(go())

    def test_remove_refuses_online_devices_and_restore_brings_them_back(self):
        async def go():
            async with WbDev(wall=FakeWall()) as t:
                env = t.env
                await env.add_node("old", EPAPER)
                st, r = await t.http.post("/api/device/remove", {"node": "old"})
                self.assertEqual((st, r["code"]), (409, "online"))
                self.assertEqual(r["error"], "It is connected right now.")
                self.assertEqual(r["reasons"], ["It is connected right now."])
                await env.nodes["old"].close()
                await env.settle()
                await t.until(lambda: not next(d for d in t.wb.devices.devices if d["name"] == "old")["online"] or t.wb.devices.refresh())
                st, r = await t.http.post("/api/device/remove", {"node": "old"})
                self.assertEqual((st, r["ok"]), (200, True), r)
                self.assertGreater(r["restorable_until"], env.wall())
                await t.until(lambda: t.wb.devices.removed and not t.wb.devices.devices)
                payload = (await t.http.gj("/api/devices"))[1]
                self.assertEqual([x["name"] for x in payload["removed"]], ["old"])
                self.assertEqual(payload["retention_days"], 30)
                st, r = await t.http.post("/api/device/restore", {"node": "old"})
                self.assertEqual((st, r["ok"]), (200, True), r)
                await t.until(lambda: t.wb.devices.devices and not t.wb.devices.removed)
                st, r = await t.http.post("/api/device/restore?lang=zh-TW", {"node": "old"})
                self.assertEqual((st, r["code"]), (409, "not_removed"))
                self.assertEqual(r["error"], "這台裝置沒有被移除，或是 30 天已經過了。")
        run(go())

    def test_a_refused_device_is_on_the_page_but_not_offered_to_be_added(self):
        async def go():
            async with WbDev() as t:
                self.assertIsNone(await attempt(t.env.hub.port, "never", {"contract_version": 1, "made_up": 1}, token=TOKEN))
                await t.env.add_node("e1", EPAPER)
                rows = {d["name"]: d for d in (await t.http.gj("/api/devices"))[1]["devices"]}
                self.assertEqual((rows["never"]["refused"]["update"], rows["e1"]["refused"]), ("device", None))
                self.assertEqual([p["name"] for p in (await t.http.gj("/api/add/options"))[1]["pending"]], [])
        run(go())

    def test_state_has_no_words_in_the_device_data(self):
        async def go():
            async with WbDev() as t:
                await t.env.add_node("e1", EPAPER)
                node = t.node(await t.state(), "e1")
                for c in node["caps"]:
                    self.assertNotIn("kind_zh", c)
                    self.assertNotIn("spec_text", c)
                self.assertNotIn("kind_label", node)
        run(go())


class NotLiveTests(Base):
    def test_a_simulated_hub_has_no_device_list_and_says_so(self):
        async def go():
            async with HubEnv(self) as henv:
                wb = Workbench({"host": "127.0.0.1", "port": henv.hub.port, "token": "test-token"}, TEST_BOARDS)
                await wb.start()
                henv.clients.append(wb.client)
                srv = server.build(wb)
                await srv.start()
                try:
                    http = Http(srv.port)
                    st, s = await http.gj("/api/state")
                    self.assertEqual(s["devices"], {"enabled": False})
                    st, r = await http.post("/api/device/rename", {"node": "x", "name": "y"})
                    self.assertEqual(st, 409)
                    self.assertIn("not the Live Hub", r["error"])
                    st, r = await http.post("/api/device/remove?lang=zh-TW", {"node": "x"})
                    self.assertIn("不是線上 Hub", r["error"])
                finally:
                    await srv.stop()
                    await wb.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
