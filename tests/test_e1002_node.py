"""reTerminal E1002 的節點核心行為（Linux 版 C 節點 build/fw/edgeweave-node-host-e1002，編的是 boards/seeed-reterminal-e1002.toml）。

這裡驗的是「800×480、六色、三顆鍵、LED、蜂鳴器」這塊板子才會碰到、而核心原本做不到的事：
- framebuffer 800×480（384,000 bytes）：快照回覆超過舊的 256 KB 訊息上限；
- 睡前存檔打包後 192,000 bytes，超過核心的收訊緩衝（NODE_RPC_MAX 16384）：核心要用 framebuffer 後面多給的暫存區，否則醒來的畫面是空白；
- 三個 input.button 能力：事件要發在被按的那一顆自己的 topic 上，按鍵喚醒要補發叫醒的那一顆；
- actuator.led／audio.tone 的 RPC：參數檢查與轉給平台。
這裡的結果是「Linux 上的 C 節點」，不是真機（面板、SPI、BUSY、深睡電流都沒有驗）。
"""
import asyncio
import json
import unittest

from hub import ids
from hub.client import Client, RpcError
from hub.hub import Hub
from cli import imageconv
from link import session as link_session
from scene.binding import lib as scene_lib
from tests.support import ROOT, build
from tests.support_env import TOKEN
from tests.support_fw import FwNode
from tests.support_photos import landscape

HOST = "build/fw/edgeweave-node-host-e1002"                                   # 帶 firmware/idf/e1002/node_limits.h（和韌體同一組容量）
HOST_DEFAULT_LIMITS = "build/fw/edgeweave-node-host-e1002-default-limits"      # 同一塊板子、預設的 16 KB 接收緩衝
W, H = 800, 480

SCENE = {"background": "white", "elements": [
    {"kind": "rect", "x": 0, "y": 0, "w": 133, "h": 480, "color": "black", "filled": True},
    {"kind": "rect", "x": 133, "y": 0, "w": 133, "h": 480, "color": "red", "filled": True},
    {"kind": "rect", "x": 266, "y": 0, "w": 134, "h": 480, "color": "yellow", "filled": True},
    {"kind": "rect", "x": 400, "y": 0, "w": 133, "h": 480, "color": "green", "filled": True},
    {"kind": "rect", "x": 533, "y": 0, "w": 134, "h": 480, "color": "blue", "filled": True},
    {"kind": "text", "x": 40, "y": 200, "text": "E1002 800x480", "tier": "large", "color": "white"}]}


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


def button_events(hub):
    return [(e["cap"], e["value"]) for e in hub.trace.events
            if e["ev"] == "publish" and e.get("data") == "event" and e.get("status") == "ACCEPTED"]


async def read_json_line(node, timeout=5.0):
    line = await asyncio.wait_for(node.proc.stdout.readline(), timeout)
    return json.loads(line)


class Env:
    """一個 Hub、一個 e1002 的 C 節點（awake 或 deep）、一個工具用戶端。"""

    def __init__(self, binary=HOST, **node_kw):
        self.binary = binary
        self.node_kw = node_kw

    async def __aenter__(self):
        self.hub = Hub(TOKEN)
        await self.hub.start()
        self.node = FwNode("e1002", self.hub.port, binary=str(build(self.binary)), **self.node_kw)
        self.tool = Client("tool", "cli", [], TOKEN)
        await self.node.start()
        await self.node.wait_in_pool(self.hub)
        await self.tool.connect("127.0.0.1", self.hub.port)
        await self.tool.watch_directory()
        self.nid = ids.node_id_for("e1002")
        self.spec = next(c["spec"] for c in self.hub.directory.nodes[self.nid]["caps"] if c["kind"] == "display.scene")   # 深睡後節點會離開能力池，先記下來
        return self

    async def __aexit__(self, *exc):
        await self.tool.close()
        await self.node.close()
        await self.hub.stop()

    def want_pixels(self):
        r, px = scene_lib().render(self.spec, SCENE)
        assert r.ok, r.message
        return px


class Declaration(unittest.TestCase):
    def test_the_node_declares_three_keys_a_led_a_buzzer_and_a_six_color_800x480_screen(self):
        async def go():
            async with Env() as e:
                caps = e.hub.directory.nodes[e.nid]["caps"]
                kinds = sorted(c["kind"] for c in caps)
                self.assertEqual(kinds.count("input.button"), 3)
                self.assertEqual([c["id"] for c in caps if c["kind"] == "input.button"], ["key0", "key1", "key2"])
                self.assertIn("actuator.led", kinds)
                self.assertIn("audio.tone", kinds)
                s = e.spec
                self.assertEqual((s["width"], s["height"], s["refresh"], s["sleepy"]), (W, H, "slow", True))
                self.assertEqual(s["palette"], ["white", "black", "red", "yellow", "green", "blue"])
        run(go())


class Picture(unittest.TestCase):
    def test_800x480_snapshot_reaches_the_hub_and_matches_the_library_render(self):
        async def go():
            async with Env() as e:
                shown = await e.tool.rpc(e.nid, "screen", "show", {"scene": SCENE})
                self.assertTrue(shown["ok"], shown)
                snap = await e.tool.rpc(e.nid, "screen", "snapshot", {})
                self.assertEqual((snap["width"], snap["height"], len(snap["pixels"])), (W, H, 384000))
                self.assertEqual(snap["pixels"], e.want_pixels())
                self.assertEqual(snap["palette"], ["white", "black", "red", "yellow", "green", "blue"])
                self.assertEqual(snap["node_id"], e.nid)
                self.assertEqual(snap["pixels"][10 * W + 10], snap["palette"].index("black"))        # 最左的黑條
                self.assertEqual(snap["pixels"][10 * W + 140], snap["palette"].index("red"))
                self.assertEqual(snap["pixels"][10 * W + 780], snap["palette"].index("white"))       # 右邊沒畫到的背景
        run(go())

    def test_the_hubs_message_limit_is_bigger_than_a_full_snapshot(self):
        self.assertGreater(link_session.DEFAULT_MAX_MESSAGE, W * H + 4096)

    def test_the_picture_survives_deep_sleep_with_either_receive_buffer_size(self):
        """睡前把畫面壓成 4 bit 存起來（192,000 bytes），醒來還原。打包區要用 framebuffer 後面多給的那一段，
        不然（核心的收訊緩衝只有 16,384）存檔被略過、醒來讀回的是空白。E1002 的韌體把接收緩衝加大到 256 KiB（用它打包）；
        預設容量的那一版（-default-limits）走的是 framebuffer 後面多給的暫存區。兩條路都要存得住。"""
        for binary in (HOST, HOST_DEFAULT_LIMITS):
            with self.subTest(binary=binary):
                self.one_deep_sleep(binary)

    def one_deep_sleep(self, binary):
        async def go():
            async with Env(binary=binary, deep=True, wait_ms=8000, linger_ms=300) as e:
                shown = await e.tool.rpc(e.nid, "screen", "show", {"scene": SCENE, "next_wake_seconds": 600})
                self.assertTrue(shown["ok"], shown)
                r1 = await e.node.read_cycle()
                want = e.want_pixels()
                before = e.hub.directory.nodes.get(e.nid, {}).get("boot_id")
                nxt = asyncio.ensure_future(e.node.cycle("timer"))
                for _ in range(600):
                    cur = e.hub.directory.nodes.get(e.nid)
                    if cur is not None and cur["boot_id"] != before:
                        break
                    await asyncio.sleep(0.02)
                else:
                    raise AssertionError("節點沒有醒來")
                await e.tool.rpc(e.nid, "sleep", "hold", {"seconds": 5})
                snap = await e.tool.rpc(e.nid, "screen", "snapshot", {})
                await nxt
                self.assertEqual(len(snap["pixels"]), W * H)
                self.assertEqual(snap["pixels"], want)                       # 睡一覺之後還是同一張
                self.assertTrue(any(snap["pixels"]))
        run(go())



    def test_a_full_192000_byte_image_show_fits_and_a_384000_byte_snapshot_comes_back(self):
        """整張 800×480 的圖（4 bpp ＝ 192,000 bytes）一則 show 收得下，而且畫出來的和函式庫直接畫的逐像素相同；snapshot 回讀 384,000 bytes。
        預設容量（16 KB 接收緩衝）的版本會把這則請求擋下來，所以 E1002 的容量一定要覆寫。"""
        pal = ["white", "black", "red", "yellow", "green", "blue"]
        el = imageconv.convert(landscape(1000, 600), pal, None, (W, H))
        self.assertEqual(len(el["bits"]), 192000)
        scene = {"background": "white", "elements": [el, {"kind": "rect", "x": 5, "y": 5, "w": 40, "h": 40, "color": "red", "filled": True}]}

        async def go():
            async with Env() as e:
                self.assertEqual(e.spec["max_image_bytes"], 192000)
                shown = await e.tool.rpc(e.nid, "screen", "show", {"scene": scene})
                self.assertTrue(shown["ok"], shown)
                snap = await e.tool.rpc(e.nid, "screen", "snapshot", {})
                r, want = scene_lib().render(e.spec, scene)
                self.assertTrue(r.ok, r.message)
                self.assertEqual(len(snap["pixels"]), 384000)
                self.assertEqual(snap["pixels"], want)
        run(go())

    def test_with_the_default_limits_the_same_show_is_refused(self):
        """對照：沒覆寫容量的版本（16 KB 接收緩衝）收不下整張圖——所以 node_limits.h 不是多餘的。"""
        from hub.client import RpcError
        scene = {"background": "white", "elements": [imageconv.convert(landscape(1000, 600), ["white", "black", "red", "yellow", "green", "blue"], None, (W, H))]}

        async def go():
            async with Env(binary=HOST_DEFAULT_LIMITS) as e:
                with self.assertRaises(RpcError):
                    await e.tool.rpc(e.nid, "screen", "show", {"scene": scene})
        run(go())


class OtherBoardsKeepTheirBehaviour(unittest.TestCase):
    def test_a_screen_that_lights_itself_keeps_no_picture_and_says_nothing_about_it(self):
        """The 3.49 is dark after a restart, so the board's description says that its picture is not kept: the node neither tries to store one nor fills its 4 KB remote log with a line for
        every round that it could not."""
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("bar", hub.port, binary=str(build("build/fw/edgeweave-node-host-349")), deep=True, wait_ms=5000, linger_ms=200,
                       extra=["--no-fb-scratch"])
            tool = Client("tool", "cli", [], TOKEN)
            scene = {"background": "key", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 20, "h": 20, "color": "ok_fg", "filled": True}]}
            nid = ids.node_id_for("bar")
            try:
                await n.start()
                await n.wait_in_pool(hub)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                for i in range(4):                                         # four rounds, three shows
                    before = hub.directory.nodes.get(nid, {}).get("boot_id")
                    cyc = None if i == 0 else asyncio.ensure_future(n.cycle("timer"))
                    for _ in range(600):
                        cur = hub.directory.nodes.get(nid)
                        if cur is not None and (i == 0 or cur["boot_id"] != before):
                            break
                        await asyncio.sleep(0.02)
                    if i < 3:
                        self.assertTrue((await tool.rpc(nid, "screen", "show", {"scene": scene}))["ok"])
                        r = await (n.read_cycle() if i == 0 else cyc)
                    else:
                        await tool.rpc(nid, "sleep", "hold", {"seconds": 5})
                        tail = await tool.rpc(nid, "log", "tail", {"after": -1, "epoch": 0, "lines": 40})
                        await cyc
                said = [l["text"] for l in tail["lines"] if "no room for the baseline" in l["text"]]
                self.assertEqual(said, [])
            finally:
                await tool.close()
                await n.close()
                await hub.stop()
        run(go())


class Keys(unittest.TestCase):
    def test_a_press_is_published_on_that_keys_own_capability(self):
        async def go():
            async with Env(battery=None) as e:
                for n, (key, how) in enumerate(((2, "click"), (0, "down"), (1, "long")), start=1):
                    await e.node.send("press %s %d" % (how, key))
                    for _ in range(200):                              # 一次一個：Linux 版節點的 stdin 暫存只有一格
                        if len(button_events(e.hub)) >= n:
                            break
                        await asyncio.sleep(0.02)
                self.assertEqual(button_events(e.hub), [("key2", "click"), ("key0", "down"), ("key1", "long")])
        run(go())

    def test_a_press_without_a_key_number_is_key0_like_the_other_boards(self):
        async def go():
            async with Env() as e:
                await e.node.send("press click")
                for _ in range(200):
                    if button_events(e.hub):
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(button_events(e.hub), [("key0", "click")])
        run(go())

    def test_a_key_number_the_board_does_not_have_is_ignored(self):
        async def go():
            async with Env() as e:
                await e.node.send("press click 7")
                await e.node.send("press click 1")
                for _ in range(200):
                    if button_events(e.hub):
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(button_events(e.hub), [("key1", "click")])
        run(go())

    def test_the_key_that_woke_the_board_gets_the_down_up_click(self):
        async def go():
            for key, want in ((2, "key2"), (1, "key1"), (None, "key0")):
                hub = Hub(TOKEN)
                await hub.start()
                extra = ["--wake-key", str(key)] if key is not None else []
                n = FwNode("e1002", hub.port, binary=str(build(HOST)), deep=True, wait_ms=300, wake="button", extra=extra)
                try:
                    await n.start()
                    r = await n.read_cycle()
                    self.assertEqual(r["wake"], "button")
                    self.assertEqual(button_events(hub), [(want, "down"), (want, "up"), (want, "click")])
                finally:
                    await n.close()
                    await hub.stop()
        run(go())


class Outputs(unittest.TestCase):
    def test_led_set_reaches_the_platform_with_the_named_color(self):
        async def go():
            async with Env() as e:
                r = await e.tool.rpc(e.nid, "led", "set", {"color": "green", "on": True})
                self.assertEqual(r["ok"], True, r)
                self.assertEqual(await read_json_line(e.node), {"event": "led", "color": "green", "on": 1})
                r = await e.tool.rpc(e.nid, "led", "set", {"color": "green", "on": False})
                self.assertEqual(r["ok"], True, r)
                self.assertEqual(await read_json_line(e.node), {"event": "led", "color": "green", "on": 0})
        run(go())

    def test_a_color_the_led_does_not_have_is_refused_and_the_platform_is_not_called(self):
        async def go():
            async with Env() as e:
                with self.assertRaises(RpcError) as cm:                       # 契約的結果只有 ok，沒有 error 欄位：驗證失敗走錯誤回覆
                    await e.tool.rpc(e.nid, "led", "set", {"color": "red", "on": True})
                self.assertIn("bad_color", str(cm.exception))
                ok = await e.tool.rpc(e.nid, "led", "set", {"color": "green", "on": True})       # 之後第一行輸出就是這一次，前面那次沒有輸出
                self.assertTrue(ok["ok"])
                self.assertEqual((await read_json_line(e.node))["on"], 1)
        run(go())

    def test_tone_play_checks_the_range_and_reaches_the_platform(self):
        async def go():
            async with Env() as e:
                r = await e.tool.rpc(e.nid, "buzzer", "play", {"hz": 2700, "ms": 200})
                self.assertEqual(r["ok"], True, r)
                self.assertEqual(await read_json_line(e.node), {"event": "tone", "hz": 2700, "ms": 200})
                for hz, ms in ((19, 100), (20001, 100), (440, 0), (440, 2001)):
                    with self.assertRaises(RpcError, msg=str((hz, ms))) as cm:
                        await e.tool.rpc(e.nid, "buzzer", "play", {"hz": hz, "ms": ms})
                    self.assertIn("bad_tone", str(cm.exception))
                r = await e.tool.rpc(e.nid, "buzzer", "play", {"hz": 20, "ms": 2000})            # 邊界值收
                self.assertEqual(r["ok"], True, r)
                self.assertEqual(await read_json_line(e.node), {"event": "tone", "hz": 20, "ms": 2000})
        run(go())


if __name__ == "__main__":
    unittest.main()
