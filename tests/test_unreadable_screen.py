"""One device whose picture cannot be drawn, or one event that cannot be put into words, costs the workbench that picture or that line and nothing of the other devices."""
import asyncio
import hashlib
import unittest

from cli import imaging
from hub.control import HubControl
from tests.paths import TEST_BOARDS
from tests.support_async import TOKEN, asynctest, screen_decl, temp_decl
from workbench.core import Workbench

BAD = {"no pixels at all": (0, 0, ["white"], b""), "no colours": (1, 1, [], b"\x00"), "fewer pixels than it says": (20, 20, ["white", "black"], b"\x00"),
       "a colour that is not in the palette": (1, 1, ["white"], b"\x05"), "negative": (-1, -1, ["white"], b"\x00")}


class PictureTests(unittest.TestCase):
    def test_what_is_no_picture_is_a_value_error(self):
        for name, (w, h, palette, pixels) in BAD.items():
            with self.subTest(name), self.assertRaises(ValueError):
                imaging.to_image(w, h, palette, pixels)

    def test_a_colour_the_contract_does_not_have_is_a_value_error(self):
        with self.assertRaises(ValueError):
            imaging.to_image(1, 1, ["ultraviolet"], b"\x00")


class WorkbenchTests(unittest.TestCase):
    async def _screen(self, env, name, shape):
        node = await env.client(name, [screen_decl()])
        node.shape, node.asked = shape, 0

        async def serve(source, req):
            node.asked += 1
            w, h, palette, pixels = node.shape
            return {"width": w, "height": h, "format": "idx8", "palette": palette, "pixels": pixels, "node_id": node.node_id, "boot_id": node.boot_id,
                    "sha256": hashlib.sha256(pixels).hexdigest()}
        node.rpc_handler = serve
        return node

    async def _until(self, fn):
        while not fn():
            await asyncio.sleep(0.01)

    @asynctest
    async def test_the_other_devices_go_on(self, env):
        control = HubControl(env.hub, [])
        bad = [await self._screen(env, "bad%d" % i, shape) for i, shape in enumerate(BAD.values())]
        good = await self._screen(env, "good", (1, 1, ["white", "black"], b"\x00"))
        wb = Workbench({"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}, TEST_BOARDS)
        await wb.start()
        try:
            await self._until(lambda: all(b.asked for b in bad) and wb.screens[("good", "screen")].last)
            self.assertEqual({n["name"]: n["screens"][0]["readback_ok"] for n in wb.nodes_view()}, dict({"bad%d" % i: False for i in range(len(bad))}, good=True))
            env.trace.emit("rpc_request", caller="tool", target="good", cap="x", method="show", args={"scene": "no scene"}, status="forwarded", hub_rpc=1)
            await env.client("new", [temp_decl()])                                       # the events are still read …
            await self._until(lambda: any(i["raw"]["ev"] == "manifest" and i["raw"]["name"] == "new" for i in wb.timeline))
            self.assertEqual(len([i for i in wb.timeline if i["raw"].get("cap") == "x"]), 1)
            good.shape = (1, 1, ["white", "black"], b"\x01")                             # … and so are the pictures, in one round with the ones that cannot be drawn
            await wb.resync()
            self.assertEqual(len(wb.screens[("good", "screen")].frames), 2)
        finally:
            await wb.stop()
            control.close()


if __name__ == "__main__":
    unittest.main()
