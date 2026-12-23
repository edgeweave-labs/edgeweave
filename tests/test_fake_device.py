import asyncio
import hashlib
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hub.client import Client, RpcError
from link import message as M
from tests.fake_device.node import FakeDevice, load_board
from tests.fake_device.touchstream import NAMES, TouchStream
from hostnode import raster
from hostnode.raster import RasterText
from tests.support_async import TOKEN, asynctest

EPAPER = "waveshare-esp32-s3-epaper-1.54g"
C6 = "waveshare-esp32-c6-touch-lcd-1.83"
EMPTY = {"background": "white", "elements": []}


async def node(env, board, name):
    n = FakeDevice(board, name, TOKEN)
    await n.connect("127.0.0.1", env.hub.port)
    env.clients.append(n.client)
    return n


async def tool(env):
    c = Client("tool", "tool", [], TOKEN)
    await c.connect("127.0.0.1", env.hub.port)
    env.clients.append(c)
    await c.watch_directory()
    return c


class SimTests(unittest.TestCase):
    @asynctest
    async def test_manifest_comes_from_board_file(self, env):
        for board, name in ((EPAPER, "e"), (C6, "c")):
            n = await node(env, board, name)
            b = load_board(board)
            pool = env.hub.directory.nodes[n.client.node_id]
            want = [(c["id"], c["kind"]) for c in b["capability"]] + [("sim", "sim.control")]
            self.assertEqual([(c["id"], c["kind"]) for c in pool["caps"]], want)
            screen = next(c for c in pool["caps"] if c["id"] == "screen")
            self.assertEqual(screen["spec"]["width"], b["capability"][0]["spec"]["width"])
            self.assertEqual(pool["board"], board)
        # 數據點的 topic 從 0x0100 起、同一個節點內不重複
        topics = [t for c in pool["caps"] for t in c["data"].values()]
        self.assertEqual(topics, sorted(set(topics)))
        self.assertEqual(topics[0], 0x100)

    @asynctest
    async def test_display_show_snapshot_and_identity(self, env):
        n = await node(env, EPAPER, "e")
        t = await tool(env)
        scene = {"background": "yellow", "elements": [
            {"kind": "rect", "x": 0, "y": 0, "w": 10, "h": 10, "color": "red", "filled": True}]}
        self.assertEqual(await t.rpc(n.client.node_id, "screen", "show", {"scene": scene}), {"ok": True})
        snap = await t.rpc(n.client.node_id, "screen", "snapshot", {})
        self.assertEqual((snap["width"], snap["height"], snap["format"]), (200, 200, "idx8"))
        self.assertEqual(snap["palette"], ["white", "black", "red", "yellow"])
        self.assertEqual(len(snap["pixels"]), 200 * 200)
        self.assertEqual(snap["pixels"][0], 2)           # red
        self.assertEqual(snap["pixels"][199 * 200 + 199], 3)   # yellow 背景
        self.assertEqual(snap["sha256"], hashlib.sha256(snap["pixels"]).hexdigest())
        self.assertEqual((snap["node_id"], snap["boot_id"]), (n.client.node_id, n.client.boot_id))

    @asynctest
    async def test_boot_id_changes_on_restart_but_node_id_does_not(self, env):
        a = await node(env, EPAPER, "e")
        await a.close()
        await asyncio.sleep(0.1)
        b = await node(env, EPAPER, "e")
        self.assertEqual(a.client.node_id, b.client.node_id)
        self.assertNotEqual(a.client.boot_id, b.client.boot_id)
        self.assertEqual(env.hub.registry[b.client.node_id].boot_id, b.client.boot_id)

    @asynctest
    async def test_invalid_scene_refused_with_reason_and_screen_unchanged(self, env):
        n = await node(env, EPAPER, "e")
        t = await tool(env)
        ok = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 5, "h": 5, "color": "black", "filled": True}]}
        await t.rpc(n.client.node_id, "screen", "show", {"scene": ok})
        before = (await t.rpc(n.client.node_id, "screen", "snapshot", {}))["sha256"]
        bad = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 5, "h": 5, "color": "blue"}]}
        r = await t.rpc(n.client.node_id, "screen", "show", {"scene": bad})
        self.assertFalse(r["ok"])
        self.assertIn("元素 #0", r["error"])
        self.assertIn("unknown_color", r["error"])
        after = (await t.rpc(n.client.node_id, "screen", "snapshot", {}))["sha256"]
        self.assertEqual(before, after)

    @asynctest
    async def test_same_scene_different_boards_different_validation(self, env):
        e = await node(env, EPAPER, "e")
        c = await node(env, C6, "c")
        t = await tool(env)
        scene = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 220, "h": 5, "color": "blue", "filled": True}]}
        re_ = await t.rpc(e.client.node_id, "screen", "show", {"scene": scene})
        rc = await t.rpc(c.client.node_id, "screen", "show", {"scene": scene})
        self.assertFalse(re_["ok"])
        self.assertTrue(rc["ok"])

    @asynctest
    async def test_inject_button_and_sensor_via_sim_control(self, env):
        n = await node(env, EPAPER, "e")
        t = await tool(env)
        pool = env.hub.directory.nodes[n.client.node_id]
        btn = next(c for c in pool["caps"] if c["id"] == "boot")
        tmp = next(c for c in pool["caps"] if c["id"] == "temp")
        ev, vals = [], []
        await t.subscribe(n.client.node_id, btn["data"]["event"], ev.append, 0, M.QUEUE_ONLINE_ONLY)
        await t.subscribe(n.client.node_id, tmp["data"]["value"], vals.append, 0, M.QUEUE_ONLINE_ONLY)
        self.assertEqual(await t.rpc(n.client.node_id, "sim", "inject", {"cap": "boot", "value": "click"}), {"ok": True})
        self.assertEqual(await t.rpc(n.client.node_id, "sim", "inject", {"cap": "temp", "value": 23.5}), {"ok": True})
        await asyncio.sleep(0.1)
        self.assertEqual(ev, ["down", "up", "click"])
        self.assertEqual(vals, [23.5])
        r = await t.rpc(n.client.node_id, "sim", "inject", {"cap": "screen", "value": 1})
        self.assertFalse(r["ok"])
        r = await t.rpc(n.client.node_id, "sim", "inject", {"cap": "nope", "value": 1})
        self.assertFalse(r["ok"])
        r = await t.rpc(n.client.node_id, "sim", "inject", {"cap": "temp", "value": "hot"})
        self.assertFalse(r["ok"])

    @asynctest
    async def test_touch_event_inject(self, env):
        c = await node(env, C6, "c")
        t = await tool(env)
        touch = next(x for x in env.hub.directory.nodes[c.client.node_id]["caps"] if x["id"] == "touch")
        got = []
        await t.subscribe(c.client.node_id, touch["data"]["event"], got.append, 0, M.QUEUE_ONLINE_ONLY)
        await t.rpc(c.client.node_id, "sim", "inject", {"cap": "touch", "value": {"kind": "tap", "x": 10, "y": 20}})
        await asyncio.sleep(0.1)
        self.assertEqual(got, [{"kind": "tap", "x": 10, "y": 20}])
        r = await t.rpc(c.client.node_id, "sim", "inject", {"cap": "touch", "value": {"kind": "tap"}})
        self.assertFalse(r["ok"])

    @asynctest
    async def test_touch_drag_publishes_down_move_up_tap_in_order(self, env):
        c = await node(env, C6, "c")
        t = await tool(env)
        touch = next(x for x in env.hub.directory.nodes[c.client.node_id]["caps"] if x["id"] == "touch")
        got = []
        await t.subscribe(c.client.node_id, touch["data"]["event"], got.append, 0, M.QUEUE_ONLINE_ONLY)
        # 原地點一下：down、up、tap；直線拖 100 px：down、move…、up，沒有 tap（規則見 tests/test_touch_stream.py）
        self.assertEqual(await c.drag("touch", [(30, 40)] * 5, 20), [{"kind": "down", "x": 30, "y": 40}, {"kind": "up", "x": 30, "y": 40},
                                                                     {"kind": "tap", "x": 30, "y": 40}])
        r = await t.rpc(c.client.node_id, "sim", "inject",
                        {"cap": "touch", "value": {"drag": [[100 + 5 * i, 80] for i in range(21)], "interval_ms": 20}})
        self.assertEqual(r, {"ok": True})
        await asyncio.sleep(0.2)
        kinds = [e["kind"] for e in got]
        self.assertEqual(kinds[:3], ["down", "up", "tap"])
        self.assertEqual(kinds[3], "down")
        self.assertEqual(kinds[-1], "up")
        self.assertIn("move", kinds[4:-1])
        self.assertNotIn("tap", kinds[4:])

    @asynctest
    async def test_inject_battery_value_and_voltage_together(self, env):
        n = await node(env, EPAPER, "e")
        t = await tool(env)
        batt = next(c for c in env.hub.directory.nodes[n.client.node_id]["caps"] if c["id"] == "battery")
        self.assertIn("voltage", batt["data"])          # 契約加了毫伏數據點，假裝置跟著宣告
        vals, mvs = [], []
        await t.subscribe(n.client.node_id, batt["data"]["value"], vals.append, 0, M.QUEUE_ONLINE_ONLY)
        await t.subscribe(n.client.node_id, batt["data"]["voltage"], mvs.append, 0, M.QUEUE_ONLINE_ONLY)
        self.assertEqual(await t.rpc(n.client.node_id, "sim", "inject",
                                    {"cap": "battery", "value": {"value": 86.0, "voltage": 4074.0}}),
                         {"ok": True})
        await asyncio.sleep(0.1)
        self.assertEqual(vals, [86.0])
        self.assertEqual(mvs, [4074.0])
        r = await t.rpc(n.client.node_id, "sim", "inject", {"cap": "battery", "value": {"value": 86.0, "nope": 1}})
        self.assertFalse(r["ok"])


class RasterTests(unittest.TestCase):
    def test_the_font_is_found_whatever_the_distribution_calls_its_folder(self):
        class Face:
            def __init__(self, index):
                self.name = "Noto Sans CJK " + ("JP", "KR", "SC", "TC", "HK")[index]

            def getname(self):
                return self.name, "Bold"

        for folder in ("google-noto-sans-cjk-fonts", "noto-cjk", "opentype/noto"):            # Fedora, Arch, Debian and Ubuntu
            with self.subTest(folder), tempfile.TemporaryDirectory() as d:
                font = Path(d) / folder / "NotoSansCJK-Bold.ttc"
                font.parent.mkdir(parents=True)
                font.touch()
                with mock.patch.object(raster, "FONT_DIRS", [d + "/not-there", d]), mock.patch.object(raster.ImageFont, "truetype", lambda path, size, index: Face(index)):
                    self.assertEqual(raster.find_font(), (str(font), 3))

    def test_chinese_mask(self):
        r = RasterText()
        if not r.available():
            self.skipTest("沒有 Noto Sans CJK TC")
        out = r.render("室內", 24, 150)
        stride = (out["w"] + 7) // 8
        self.assertEqual(len(out["bits"]), stride * out["h"])
        self.assertTrue(any(out["bits"]))
        self.assertLessEqual(out["w"], 150)
        self.assertGreaterEqual(out["w"], 40)        # 兩個 24 px 的字
        # 同樣輸入結果相同
        self.assertEqual(out, r.render("室內", 24, 150))

    def test_wraps_and_limits(self):
        r = RasterText()
        if not r.available():
            self.skipTest("沒有 Noto Sans CJK TC")
        one = r.render("室內溫度舒適", 24, 1000)
        wrapped = r.render("室內溫度舒適", 24, 60)
        self.assertGreater(wrapped["h"], one["h"])
        self.assertLessEqual(wrapped["w"], 60)
        from hostnode.raster import RasterError
        for args in (("", 24, 100), ("x" * 300, 24, 100), ("a", 4, 100), ("a", 24, 0), ("室", 24, 10)):
            with self.assertRaises(RasterError):
                r.render(*args)

    @asynctest
    async def test_no_font_means_capability_not_declared(self, env):
        orig = RasterText.available
        RasterText.available = lambda self: False
        try:
            n = await node(env, "host-services", "host")
        finally:
            RasterText.available = orig
        kinds = [c["kind"] for c in env.hub.directory.nodes[n.client.node_id]["caps"]]
        self.assertNotIn("raster.text", kinds)

    @asynctest
    async def test_raster_over_rpc_and_errors(self, env):
        n = await node(env, "host-services", "host")
        t = await tool(env)
        r = await t.rpc(n.client.node_id, "text", "render", {"text": "室內", "px": 24, "max_width": 150})
        self.assertEqual(len(r["bits"]), ((r["w"] + 7) // 8) * r["h"])
        with self.assertRaises(RpcError) as cm:
            await t.rpc(n.client.node_id, "text", "render", {"text": "室內", "px": 2, "max_width": 150})
        self.assertIn("bad_size", str(cm.exception))


class BoardTests(unittest.TestCase):
    def test_unknown_kind_is_an_error(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            p = Path(d) / "x.toml"
            p.write_text('id = "x"\n[[capability]]\nid = "c"\nkind = "net.http"\n')
            with self.assertRaises(ValueError):
                FakeDevice(str(p), "x", "t")

    def test_a_kind_of_the_system_layer_is_declared_but_not_announced(self):
        """A board declares what only its own system layer provides (SDK capability gating: sys.overlay and friends); the fake device has nothing to run for it and does not announce it."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            p = Path(d) / "x.toml"
            p.write_text('id = "x"\n[[capability]]\nid = "s"\nkind = "display.scene"\n[capability.spec]\nwidth = 64\nheight = 32\npalette = ["black", "white"]\nfont_tiers = ["small"]\n'
                         'refresh = "slow"\nsleepy = false\nmax_elements = 8\nmax_mask_bytes = 64\n[[capability]]\nid = "o"\nkind = "sys.overlay"\n')
            n = FakeDevice(str(p), "x", "t")
            self.assertNotIn("sys.overlay", [c["kind"] for c in n.caps])

    def test_bad_spec_in_board_is_an_error(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            p = Path(d) / "x.toml"
            p.write_text('id = "x"\n[[capability]]\nid = "s"\nkind = "display.scene"\n[capability.spec]\nwidth = 10\n')
            with self.assertRaises(ValueError):
                FakeDevice(str(p), "x", "t")


class TouchStreamTests(unittest.TestCase):
    """The rules of a touch panel's firmware (touch_stream.h). The board's repository compares the two on random input; what it calls is held here, so that it does not look unused."""

    def kinds(self, swallow_at=None):
        s, out = TouchStream(), []
        for i in range(20):
            t = 1000 + 20 * i
            if i == swallow_at:
                s.swallow_contact()
            while (e := s.poll(i < 10, 300 + 9 * min(i, 9), 90, t)) is not None:
                out.append((NAMES[e[0]], e[3]))
                if s.tap is None:
                    break
        return out

    def test_a_swallowed_contact_sends_no_move_and_its_up_says_so(self):
        self.assertEqual({k for k, _ in self.kinds()}, {"down", "move", "up"})
        self.assertEqual(self.kinds(swallow_at=1), [("down", False), ("up", True)])

    def test_swallowing_with_no_contact_in_progress_changes_nothing(self):
        self.assertEqual(self.kinds(swallow_at=0), self.kinds())


class WhyARoundDidNotConnect(unittest.TestCase):
    """A round that finds no Hub is a failed round with a reason (contract FailCode), whatever the error was."""

    def codes(self, *errors):
        async def go():
            n = FakeDevice(EPAPER, "e", "t")
            for error in errors:
                async def connect(host, port, error=error):
                    raise error
                n.connect = connect
                r = await n.cycle("hub.invalid", 1, "timer", 0.1)
                self.assertFalse(r["connected"])
            self.assertEqual(n.persist["failures"], len(errors))
            return [e["code"] for e in n.fail_log]
        return asyncio.run(go())

    def test_an_address_that_does_not_resolve(self):
        self.assertEqual(self.codes(socket.gaierror(socket.EAI_NONAME, "Name or service not known")), ["hub_dns"])

    def test_any_other_error(self):
        self.assertEqual(self.codes(OSError(113, "No route to host"), ConnectionError("The Hub did not answer the announcement")), ["other", "other"])

    def test_refused_and_timeout_stay_what_they_were(self):
        self.assertEqual(self.codes(ConnectionRefusedError(), TimeoutError()), ["hub_refused", "hub_timeout"])


if __name__ == "__main__":
    unittest.main()
