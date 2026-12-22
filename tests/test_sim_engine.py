"""What a simulated device says about itself (`sim.control`: which engine draws it, when its picture changed) and what the Hub and the workbench do with it:
a screen that can only be read is no place for an app, a picture that the device changed by itself is on the page at once, a long press is a gesture of its own."""
import asyncio
import hashlib
import unittest

import contract
from contract import cbor
from hub import deployplan as P
from hub.client import Client, RpcError
from hub.directory import Directory
from sim.node import SimNode
from tests.support_async import TOKEN, asynctest
from tests.support_deploy import C6
from tests.test_workbench import WbCase

SPEC = {"width": 16, "height": 8, "palette": ["white", "black"], "font_tiers": ["small"], "max_elements": 4, "max_mask_bytes": 16, "refresh": "fast", "sleepy": False}
NEEDS_SCREEN = {"needs": {"screen": {"kind": "display.scene", "count": "all", "optional": False, "where": {}}}}


def screen(methods):
    return {"id": "screen", "kind": "display.scene", "spec": SPEC, "data": {}, "methods": methods}


class ViewOnlyScreenTests(unittest.TestCase):
    """A screen whose declaration lists `snapshot` and not `show`: the device draws its own pages on it."""

    def test_an_app_does_not_fit_and_the_reason_says_why(self):
        v = P.verdict(NEEDS_SCREEN, "sim", [P.Known(1, "sim", "b", screen(["snapshot"]), True)])
        self.assertFalse(v["fits"])
        self.assertIn("its own pages", str(v["reasons"][0]))

    def test_a_screen_that_shows_scenes_and_a_board_description_still_fit(self):
        for methods in (["show", "snapshot"], ["show"], []):                        # a description in the library lists no methods at all
            self.assertTrue(P.verdict(NEEDS_SCREEN, "sim", [P.Known(1, "sim", "b", screen(methods), True)])["fits"], methods)

    def test_an_app_is_never_bound_to_it(self):
        d = Directory()
        for i, methods in ((1, ["snapshot"]), (2, ["show", "snapshot"])):
            d.nodes[i] = {"name": "n%d" % i, "board": "b", "boot_id": "x", "caps": [screen(methods)]}
        self.assertEqual([c.node_name for c in d.query("display.scene")], ["n2"])


class FirmwareLike:
    """A device that draws by itself, like the ones the firmware engine runs."""

    def __init__(self, name="fw"):
        first = contract.load()["topics"]["data_first"]
        self.frame_topic = first
        caps = [screen(["snapshot"]), {"id": "sim", "kind": "sim.control", "spec": {"engine": "firmware", "controls": {"home": "Home"}}, "data": {"frame": first}, "methods": ["inject"]}]
        self.client, self.pixels, self.reads = Client(name, "b", caps, TOKEN), bytes(128), 0
        self.client.rpc_handler = self.answer

    def answer(self, _source, req):
        if req["method"] != "snapshot":
            raise RpcError("no_such_method: %s" % req["method"])
        self.reads += 1
        return {"width": 16, "height": 8, "format": "idx8", "palette": SPEC["palette"], "pixels": self.pixels, "node_id": self.client.node_id,
                "boot_id": self.client.boot_id, "sha256": hashlib.sha256(self.pixels).hexdigest()}


class WorkbenchTests(WbCase):
    @asynctest
    async def test_a_picture_the_device_changed_by_itself_is_read_at_once(self, env):
        dev = FirmwareLike()
        await dev.client.connect("127.0.0.1", env.hub.port)
        env.clients.append(dev.client)
        await self.boot(env)
        try:
            async def shown(ver):
                st, s = await self.http.gj("/api/state")
                n = next((n for n in s["nodes"] if n["name"] == "fw"), None)
                return n if n and n["screens"][0]["ver"] >= ver else None
            page = type("Page", (), {"closed": False, "send": lambda *a: None, "lang": "en", "close": lambda s: None})()
            self.wb.add_stream(page)

            async def first():
                return await shown(1)

            async def second():
                return await shown(2)
            n = await self.until(first)
            self.assertEqual((n["mode"], n["engine"], n["screens"][0]["draws"]), ("sim", "firmware", False))
            self.assertEqual(n["buttons"], [{"cap": "home", "label": "Home"}], "the system's own buttons can be pressed and are no capability")
            dev.pixels = bytes([1]) * 128
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            await dev.client.publish(dev.frame_topic, cbor.dumps("screen"))
            await self.until(second)
            self.assertLess(loop.time() - t0, 3, "the page did not wait for the periodic read (12 s)")
        finally:
            await self.shutdown()

    @asynctest
    async def test_a_quiet_device_is_not_read_while_nobody_looks(self, env):
        """The periodic read keeps an emulator busy for nobody: with no page open, a device that says when its picture changes is left alone."""
        dev = FirmwareLike()
        await dev.client.connect("127.0.0.1", env.hub.port)
        env.clients.append(dev.client)
        await self.boot(env)
        try:
            await self.until(lambda: dev.reads >= 1)
            await asyncio.sleep(0.3)
            before = dev.reads
            await self.wb.resync()
            self.assertEqual(dev.reads, before)
            self.wb.add_stream(type("Page", (), {"closed": False, "send": lambda *a: None, "lang": "en", "close": lambda s: None})())
            await self.until(lambda: dev.reads == before + 1)                       # and the page that opens gets the picture of now
        finally:
            await self.shutdown()

    @asynctest
    async def test_a_long_press_is_a_hold_not_a_click(self, env):
        node = SimNode(C6, "c6", TOKEN)
        await node.connect("127.0.0.1", env.hub.port)
        env.clients.append(node.client)
        got = []
        node.publish_data = lambda cap, data, value: asyncio.sleep(0, got.append((cap, value)))
        await self.boot(env)
        try:
            st, r = await self.http.post("/api/inject", {"node": "c6", "cap": "boot", "value": "long"})
            self.assertEqual((st, r["ok"]), (200, True))
            self.assertEqual(got, [("boot", "down"), ("boot", "long"), ("boot", "up")])
            got.clear()
            st, r = await self.http.post("/api/touch", {"node": "c6", "cap": "touch", "points": [[10, 200], [60, 200], [120, 200]]})
            self.assertEqual(st, 200, r)
            self.assertEqual([(v["kind"], v["x"]) for _, v in got], [("down", 10), ("move", 60), ("move", 120), ("up", 120)])
            st, s = await self.http.gj("/api/state")
            self.assertEqual(next(n for n in s["nodes"] if n["name"] == "c6")["engine"], "scene")
        finally:
            await self.shutdown()


if __name__ == "__main__":
    unittest.main()
