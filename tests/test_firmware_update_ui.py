"""The Hub's half of the device's update screens (hub.firmware: offer, update) and of the update mode "ask me" (UI-UPDATE).

Who owns what: whether there is a newer version, whether the owner pressed "update now" and whether he cancelled (heard from the device's answer to the next chunk) are kept once, here (hub/firmware.py). The device keeps the progress and the setting
"update mode"; the Hub never reads the setting, it only hears the device's answer to `begin` (`defer = "ask"`). Two kinds of test: a scripted fake node (no network, the Hub's decisions), and the real
node_core on Linux (`--ota-ask`), which proves the C side answers the way the Hub expects.
"""
import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from hub import ids
from hub.firmware import FirmwareManager
from hub.hub import Hub
from tests.support_env import TOKEN
from tests.support_fw import EPD_BOARD, FwNode, fake_app_image, publish_latest

NODE = "n"


HUBS = []          # those of `setup`: they are never stopped, and a Hub that stops is what waits for its files


def run(coro):
    try:
        return asyncio.run(asyncio.wait_for(coro, 60))
    finally:
        for hub in HUBS:
            hub.storage.drain()                        # else a file still comes into the folder that the test is taking away


class Fake:
    """A scripted node. `ask`: the device's update mode is "ask me" (a begin without confirmed is answered `defer = ask`). `battery`: begin is deferred for the battery.
    """

    def __init__(self, total, ask=False, battery=0, cur="v1"):
        self.total, self.received, self.calls, self.begins, self.aborts = total, 0, [], [], []
        self.ask, self.battery, self.cur = ask, battery, cur

    async def call(self, node_id, cap, method, args=None, timeout=None):
        args = args or {}
        self.calls.append(method)
        if method == "status":
            return {"version": self.cur, "slot": "ota_0", "pending": False}
        if method == "begin":
            self.begins.append(args)
            if self.ask and not args.get("confirmed"):
                return {"ok": False, "error": "ota_deferred: waiting for the owner", "defer": "ask"}
            if self.battery > 0:
                self.battery -= 1
                return {"ok": False, "error": "ota_deferred: battery 22%, an update needs more than 30% or USB power"}
            self.received = 0
            return {"ok": True, "received": 0}
        if method == "abort":
            self.aborts.append(args)
            return {"ok": True}
        if method == "finish":
            return {"ok": self.received == self.total}
        self.received += len(args["data"])
        return {"ok": True, "received": self.received}


def setup(td, fake, data, version="v2", published_at=None):
    hub = Hub(TOKEN)
    HUBS.append(hub)
    mgr = FirmwareManager(hub, Path(td) / "fw", chunk=1000, max_retries=1, poll_s=0)
    mgr.caller = fake
    nid = ids.node_id_for(NODE)
    hub.registry[nid] = SimpleNamespace(
        ep=SimpleNamespace(session=SimpleNamespace(peer_max_rx=506), online=True), board=EPD_BOARD, name=NODE, node_id=nid, kind="node",
        caps=[{"kind": "sys.firmware", "id": "fw", "methods": ["status", "begin", "chunk", "finish", "abort"]}])
    meta = publish_latest(Path(td) / "fw", data, version, board=EPD_BOARD)
    if published_at:
        meta["published_at"] = published_at
        (Path(td) / "fw" / ("latest-%s.json" % EPD_BOARD)).write_text(json.dumps(meta))
    return hub, mgr, nid


def status(td, hub=None):
    """The status record; with `hub` also one that is still on its way to the disk."""
    path = Path(td) / "fw" / ("ota-status-%s.json" % NODE)
    return json.loads(hub.storage.read_text(path) if hub else path.read_text())


class AskMeMode(unittest.TestCase):
    def test_a_device_that_asks_is_not_pushed_until_the_owner_says_so(self):
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Fake(len(data), ask=True)
            hub, mgr, nid = setup(td, fake, data)
            run(mgr.maybe_update(nid, NODE))
            self.assertEqual(status(td)["state"], "waiting_user", status(td))               # not waiting_battery, not failed
            self.assertEqual(fake.calls, ["status", "begin"])                              # no chunk, no abort
            self.assertNotIn("confirmed", fake.begins[0])                                  # the Hub does not say yes for the owner
            self.assertIn(nid, mgr._retry_at)                                              # it asks again at the next sync (and the device has its notification already)

    def test_update_now_pushes_with_confirmed_and_answers_when_the_device_took_it(self):
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Fake(len(data), ask=True)
            hub, mgr, nid = setup(td, fake, data)

            async def go():
                await mgr.maybe_update(nid, NODE)
                self.assertEqual(status(td, hub)["state"], "waiting_user")
                r = await mgr.m_update({"node": NODE})
                self.assertTrue(r["ok"], r)
                for _ in range(200):
                    await asyncio.sleep(0.02)
                    if status(td, hub)["state"] == "rebooting":
                        break
            run(go())
            self.assertTrue(fake.begins[-1].get("confirmed"), fake.begins)
            self.assertEqual(status(td)["state"], "rebooting")
            self.assertEqual(fake.received, len(data))
            self.assertNotIn(nid, mgr._confirmed)                                          # said once, used once

    def test_update_now_on_a_device_with_a_low_battery_says_deferred_and_remembers_the_yes(self):
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Fake(len(data), ask=True, battery=1)
            hub, mgr, nid = setup(td, fake, data)

            async def go():
                r = await mgr.m_update({"node": NODE})
                self.assertFalse(r["ok"], r)
                self.assertEqual(r["code"], "deferred", r)
                self.assertEqual(status(td, hub)["state"], "waiting_battery")
                await mgr.maybe_update(nid, NODE)                                          # the next sync window: the battery is enough, and he had said yes
            run(go())
            self.assertEqual(status(td)["state"], "rebooting")

    def test_update_now_answers_the_reasons_it_cannot_start(self):
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Fake(len(data), cur="v2")
            hub, mgr, nid = setup(td, fake, data)
            r = run(mgr.m_update({"node": NODE}))
            self.assertEqual((r["ok"], r["code"]), (False, "up_to_date"), r)
            r = run(mgr.m_update({"node": "nobody"}))
            self.assertEqual((r["ok"], r["code"]), (False, "offline"), r)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub = Hub(TOKEN)
            mgr = FirmwareManager(hub, Path(td) / "fw", poll_s=0)
            mgr.caller = Fake(10)
            nid = ids.node_id_for(NODE)
            hub.registry[nid] = SimpleNamespace(ep=SimpleNamespace(online=True, session=None), board=EPD_BOARD, name=NODE, node_id=nid, kind="node",
                                                caps=[{"kind": "sys.firmware", "id": "fw", "methods": ["status", "begin", "chunk", "finish", "abort"]}])
            r = run(mgr.m_update({"node": NODE}))
            self.assertEqual((r["ok"], r["code"]), (False, "no_offer"), r)


class Offer(unittest.TestCase):
    def test_offer_says_what_is_new_how_big_since_when_and_where_the_hub_stands(self):
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Fake(len(data), ask=True)
            hub, mgr, nid = setup(td, fake, data, published_at="2026-11-26T09:12:00+0800")
            run(mgr.maybe_update(nid, NODE))
            r = run(mgr.m_offer({"node": NODE}))
            self.assertTrue(r["ok"] and r["available"], r)
            self.assertEqual((r["from"], r["to"], r["size"], r["state"]), ("v1", "v2", len(data), "waiting_user"), r)
            self.assertEqual(r["at"], 1795655520, r)                                       # 2026-11-26 09:12 +08:00
            self.assertGreater(r["checked"], 0)

    def test_no_new_version_means_available_false_and_nothing_else_about_a_version(self):
        data = fake_app_image(size=3000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub, mgr, nid = setup(td, Fake(len(data), cur="v2"), data)
            r = run(mgr.m_offer({"node": NODE}))
            self.assertTrue(r["ok"], r)
            self.assertFalse(r["available"], r)
            self.assertNotIn("to", r)
            self.assertEqual(r["from"], "v2")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub = Hub(TOKEN)
            mgr = FirmwareManager(hub, Path(td) / "fw", poll_s=0)
            r = run(mgr.m_offer({"node": "nobody"}))
            self.assertEqual((r["ok"], r["code"]), (False, "offline"), r)


class Cancel(unittest.TestCase):
    """The owner cancels on the device (sys.update.cancel): the device drops the half image and answers the next chunk with `ota_cancelled:`; that is how the Hub hears it."""

    class Cancelling(Fake):
        """A device whose owner cancels after `at` bytes."""

        def __init__(self, total, at, **kw):
            super().__init__(total, **kw)
            self.at, self.cancelled = at, False

        async def call(self, node_id, cap, method, args=None, timeout=None):
            if method == "chunk" and not self.cancelled and self.received >= self.at:
                self.cancelled = True
            if method == "chunk" and self.cancelled:
                self.calls.append(method)
                return {"ok": False, "error": "ota_cancelled: the owner cancelled the update on the device"}
            return await super().call(node_id, cap, method, args, timeout)

    def test_a_cancel_on_the_device_is_remembered_and_the_version_is_not_pushed_again_by_itself(self):
        data = fake_app_image(size=12000)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = self.Cancelling(len(data), at=4000)
            hub, mgr, nid = setup(td, fake, data)

            async def go():
                r = await mgr.m_update({"node": NODE})
                self.assertTrue(r["ok"], r)
                for _ in range(200):
                    await asyncio.sleep(0.02)
                    if status(td, hub)["state"] == "cancelled":
                        break
                self.assertEqual(status(td, hub)["state"], "cancelled", status(td, hub))
                self.assertNotIn(nid, mgr.busy)
                self.assertLess(fake.received, len(data))
                self.assertNotIn(nid, mgr._confirmed)                                       # the yes was for that push
                self.assertFalse([e for e in hub.trace.events if e.get("ev") == "ota_status" and e.get("state") == "failed"], "a cancel is not a failure")
                before = list(fake.calls)
                await mgr.maybe_update(nid, NODE)                                          # the device connects again (a sync window)
                self.assertEqual(fake.calls, before, "a cancelled version is not pushed again by itself")
                offer = await mgr.m_offer({"node": NODE})
                self.assertEqual((offer["available"], offer["state"]), (True, "cancelled"), offer)   # it is still offered: the owner can press update now
                fake.at = 10 ** 9
                fake.cancelled = False
                r = await mgr.m_update({"node": NODE})                                     # ...and then it goes
                self.assertTrue(r["ok"], r)
                for _ in range(200):
                    await asyncio.sleep(0.02)
                    if status(td, hub)["state"] == "rebooting":
                        break
            run(go())
            self.assertEqual(status(td)["state"], "rebooting")
            self.assertEqual(fake.received, len(data))

    def test_a_failure_is_not_a_cancel_and_clears_the_yes(self):
        data = fake_app_image(size=3000)

        class Breaks(Fake):
            async def call(self, node_id, cap, method, args=None, timeout=None):
                if method == "chunk":
                    self.calls.append(method)
                    raise RuntimeError("node lost")
                return await super().call(node_id, cap, method, args, timeout)
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake = Breaks(len(data), ask=True)
            hub, mgr, nid = setup(td, fake, data)

            async def go():
                await mgr.m_update({"node": NODE})
                await asyncio.sleep(0.2)
            run(go())
            self.assertEqual(status(td)["state"], "failed", status(td))
            self.assertNotIn(nid, mgr._confirmed)                                         # a retry needs the owner's yes again (the device's "try again" button)
            self.assertEqual(fake.aborts, [{}])                                           # an abort: the device records it as a failure


class Rejected(unittest.TestCase):
    """A version the Hub pushed and the device came back from still on the old one (it failed to boot, the bootloader rolled back) is not pushed again by itself:
    one rule (FirmwareManager._blocked) for announced releases and drill versions alike. The record is the `rejected` state of ota-status-<node>.json."""

    class Rolls(Fake):
        """After a finished push the device comes back on `cur` again (the bootloader rolled back); `rejected` is what its sys.firmware.status then says."""

        async def call(self, node_id, cap, method, args=None, timeout=None):
            r = await super().call(node_id, cap, method, args, timeout)
            if method == "status":
                r["rejected"] = True
            return r

    def pushed_and_rolled_back(self, td, version="v2", drill=False):
        data = fake_app_image(size=3000)
        fake = self.Rolls(len(data))
        hub, mgr, nid = setup(td, fake, data, version=version)
        if drill:
            meta = json.loads((Path(td) / "fw" / ("latest-%s.json" % EPD_BOARD)).read_text())
            meta["drill"] = True
            (Path(td) / "fw" / ("latest-%s.json" % EPD_BOARD)).write_text(json.dumps(meta))
        run(mgr.maybe_update(nid, NODE))
        self.assertEqual(status(td)["state"], "rebooting")
        return fake, hub, mgr, nid, data

    def test_a_pushed_version_the_device_came_back_from_is_recorded_and_not_pushed_again(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake, hub, mgr, nid, data = self.pushed_and_rolled_back(td)
            self.assertEqual(len(fake.begins), 1)

            async def go():
                await mgr.maybe_update(nid, NODE)                                          # it connects again: still v1, rejected
                st = status(td)
                self.assertEqual((st["state"], st["from"], st["to"], st["device_rejected"]), ("rejected", "v1", "v2", True), st)
                await mgr.maybe_update(nid, NODE)                                          # and again, and again
                await mgr.maybe_update(nid, NODE)
            run(go())
            self.assertEqual(len(fake.begins), 1, "pushed once, never again by itself")
            self.assertEqual(status(td)["state"], "rejected")

    def test_a_different_announcement_is_evaluated_again_and_update_now_pushes_a_rejected_one(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake, hub, mgr, nid, data = self.pushed_and_rolled_back(td)

            async def go():
                await mgr.maybe_update(nid, NODE)
                self.assertEqual(len(fake.begins), 1)
                offer = await mgr.m_offer({"node": NODE})
                self.assertEqual((offer["available"], offer["to"], offer["state"]), (True, "v2", "rejected"), offer)   # still offered: the owner can press update now
                r = await mgr.m_update({"node": NODE})                                     # the owner presses it: it goes, with the owner's yes
                self.assertTrue(r["ok"], r)
                for _ in range(200):
                    await asyncio.sleep(0.02)
                    if status(td, hub)["state"] == "rebooting":
                        break
                self.assertEqual(len(fake.begins), 2)
                self.assertTrue(fake.begins[1].get("confirmed"))
            run(go())

            with tempfile.TemporaryDirectory(dir="/var/tmp") as td2:
                fake, hub, mgr, nid, data = self.pushed_and_rolled_back(td2)
                run(mgr.maybe_update(nid, NODE))
                publish_latest(Path(td2) / "fw", data, "v3", board=EPD_BOARD)             # the announcement changes: v3 is judged on its own
                run(mgr.maybe_update(nid, NODE))
                self.assertEqual([b["version"] for b in fake.begins], ["v2", "v3"])

    def test_a_device_that_came_back_on_the_new_version_is_not_rejected(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake, hub, mgr, nid, data = self.pushed_and_rolled_back(td)
            fake.cur = "v2"
            run(mgr.maybe_update(nid, NODE))
            self.assertEqual(status(td)["state"], "up_to_date")

    def test_a_failed_push_is_still_retried_but_a_failed_drill_is_not(self):
        class Refuses(Fake):
            async def call(self, node_id, cap, method, args=None, timeout=None):
                if method == "begin":
                    self.begins.append(args or {})
                    return {"ok": False, "error": "ota_begin_failed: image does not fit"}
                return await super().call(node_id, cap, method, args, timeout)
        for drill, want in ((False, 2), (True, 1)):
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                data = fake_app_image(size=3000)
                fake = Refuses(len(data))
                hub, mgr, nid = setup(td, fake, data)
                if drill:
                    meta = json.loads((Path(td) / "fw" / ("latest-%s.json" % EPD_BOARD)).read_text())
                    meta.update(drill=True, version="drill-1")
                    (Path(td) / "fw" / ("latest-%s.json" % EPD_BOARD)).write_text(json.dumps(meta))
                run(mgr.maybe_update(nid, NODE))
                run(mgr.maybe_update(nid, NODE))
                self.assertEqual((drill, len(fake.begins)), (drill, want))

    def test_a_drill_that_booted_badly_is_rejected_by_the_same_rule(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            fake, hub, mgr, nid, data = self.pushed_and_rolled_back(td, version="drill-1", drill=True)
            run(mgr.maybe_update(nid, NODE))
            run(mgr.maybe_update(nid, NODE))
            self.assertEqual(status(td)["state"], "rejected")
            self.assertEqual(len(fake.begins), 1)
            self.assertFalse((Path(td) / "fw" / ("ota-drill-%s.json" % NODE)).exists(), "no second record of what was tried")

    def test_the_cli_says_in_plain_words_that_the_version_was_rejected(self):
        from cli import device
        latest = [{"board": "b", "version": "v0.2.28"}]
        n = {"state": "rejected", "from": "v0.2.26", "to": "v0.2.28", "version": "v0.2.26", "board": "b"}
        v = device.ota_node_view(n, latest)
        self.assertEqual((v["running"], v["verdict"]), ("v0.2.26", "rejected"))
        self.assertEqual(device.ota_verdict_text(dict(n, **v)), "v0.2.28 被裝置退回（開機失敗），不會再自動推（公告換成別的版本才會再推；使用者在裝置上按「現在更新」可以手動再試）")
        # the announcement changed: the old rejection says nothing about the new version
        self.assertEqual(device.ota_node_view(n, [{"board": "b", "version": "v0.2.29"}])["verdict"], "update_pending")


class RealNodeCore(unittest.TestCase):
    def test_the_c_node_in_ask_mode_defers_with_ask_until_a_begin_carries_confirmed(self):
        async def go():
            data = fake_app_image(size=4000)
            hub = Hub(TOKEN)
            await hub.start()
            caller = FirmwareManager(hub, Path("/var/tmp") / "ota-ask-unused", poll_s=0).caller
            node = FwNode("ask1", hub.port, wait_ms=20000, extra=("--fw-version", "v1", "--ota-ask", "1"))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("ask1")
                args = {"version": "v2", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                r = await caller.call(nid, "fw", "begin", args)
                self.assertFalse(r["ok"], r)
                self.assertEqual(r["defer"], "ask", r)
                self.assertTrue(r["error"].startswith("ota_deferred:"), r)
                r = await caller.call(nid, "fw", "chunk", {"offset": 0, "data": data[:1000]})
                self.assertFalse(r["ok"], r)                                              # nothing was started
                r = await caller.call(nid, "fw", "begin", dict(args, confirmed=True))
                self.assertTrue(r["ok"], r)                                               # the owner said yes: it goes
                r = await caller.call(nid, "fw", "abort", {})
                self.assertTrue(r["ok"], r)
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())

    def test_the_c_node_without_ask_mode_never_answers_ask(self):
        async def go():
            data = fake_app_image(size=4000)
            hub = Hub(TOKEN)
            await hub.start()
            caller = FirmwareManager(hub, Path("/var/tmp") / "ota-ask-unused", poll_s=0).caller
            node = FwNode("ask2", hub.port, wait_ms=20000, extra=("--fw-version", "v1"))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("ask2")
                r = await caller.call(nid, "fw", "begin", {"version": "v2", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
                self.assertTrue(r["ok"], r)
                self.assertNotIn("defer", r)
            finally:
                hub.unregister_app(caller)
                await node.close()
                await hub.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
