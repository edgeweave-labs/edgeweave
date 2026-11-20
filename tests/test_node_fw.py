"""節點核心（firmware/node_core）＋ Linux 平台層（build/fw/edgeweave-node-host）當 Hub 的節點，對照 Python 模擬節點。

驗收（SPEC-P3 A 段 1、2）：
- 用 C 節點取代 Python 的電子紙模擬節點跑 ai-quota（五種 fixture）與 comfort，**節點讀回的畫面像素雜湊完全相同**。
- 「醒了」機制：醒來→收到畫面→睡 900 秒；醒來→內容沒變→只收到 hint；沒人理→自己睡回去；連不上→退避。
  app 與 usage.ai 用虛擬時鐘；節點「睡多久」是它回報的數字，不真的睡。
這裡的結果是「Linux 上的 C 節點」，不是真機。
"""
import asyncio
import hashlib
import socket
import unittest

from hub import ids
from hub.apphost import AppHost
from hub.client import Client
from hub.hub import Hub
from cli import demo
from sim.node import SimNode
from tests.support import ROOT, build
from tests.support_aiq import EPAPER, TOKEN, AiqEnv
from tests.support_fw import FwEnv, FwNode

HOST349 = "build/fw/edgeweave-node-host-349"
TOUCH349 = "waveshare-esp32-s3-touch-lcd-3.49"

FIXTURES = ["all-ok", "one-95", "six-items", "all-unreadable", "one-unreadable"]


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def woke_values(hub, name):
    return [e["value"] for e in hub.trace.events
            if e["ev"] == "publish" and e.get("name") == name and e.get("data") == "woke" and e.get("status") == "ACCEPTED"]


class PixelParity(unittest.TestCase):
    def test_ai_quota_pixels_are_identical_to_the_python_sim_node(self):
        async def one(fixture):
            async with AiqEnv(fixture) as py:
                sp = await py.shot("screen0")
            async with FwEnv(fixture) as c:
                sc = await c.shot("screen0")
                self.assertEqual(c.app_errors(), [], fixture)
            self.assertEqual(sc["sha256"], sp["sha256"], fixture)
            self.assertEqual(sc["pixels"], sp["pixels"], fixture)
            self.assertEqual(hashlib.sha256(sc["pixels"]).hexdigest(), sc["sha256"])
            self.assertTrue(any(sc["pixels"]), fixture)           # 真的畫了東西
            return sc["sha256"]

        async def go():
            hashes = {f: await one(f) for f in FIXTURES}
            self.assertGreaterEqual(len(set(hashes.values())), 4)       # 五種情境畫面各不相同，不是全白比出來的相等
        run(go())

    def test_c_node_349_renders_system_colors_and_rounded_rects_like_the_library(self):
        """韌體路徑（CBOR 解 radius → 同一份渲染器）：3.49 節點讀回的畫面和函式庫直接畫的逐像素相同，系統色索引在 palette 裡。"""
        from scene.binding import lib as scene_lib
        scene = {"background": "key", "elements": [
            {"kind": "rect", "x": 10, "y": 10, "w": 120, "h": 60, "color": "run_bg", "filled": True, "radius": 8},
            {"kind": "rect", "x": 150, "y": 10, "w": 120, "h": 60, "color": "err_fg", "radius": 6},
            {"kind": "rect", "x": 290, "y": 10, "w": 40, "h": 40, "color": "ok_fg", "filled": True},
            {"kind": "rect", "x": 350, "y": 10, "w": 40, "h": 17, "color": "warn_bg", "filled": True, "radius": 8},
            {"kind": "text", "x": 10, "y": 90, "text": "OK", "tier": "medium", "color": "sub"}]}

        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("bar", hub.port, binary=str(build(HOST349)))
            tool = Client("tool", "cli", [], TOKEN)
            try:
                await n.start()
                await n.wait_in_pool(hub)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                nid = ids.node_id_for("bar")
                spec = next(c["spec"] for c in hub.directory.nodes[nid]["caps"] if c["kind"] == "display.scene")
                for name in ("key", "run_bg", "err_fg", "ok_fg", "warn_bg", "sub"):
                    self.assertIn(name, spec["palette"])
                shown = await tool.rpc(nid, "screen", "show", {"scene": scene})
                self.assertTrue(shown["ok"], shown)
                snap = await tool.rpc(nid, "screen", "snapshot", {})
                r, want = scene_lib().render(spec, scene)
                self.assertTrue(r.ok, r.message)
                self.assertEqual(snap["pixels"], want)
                self.assertEqual(snap["pixels"][10 * 640 + 10], snap["palette"].index("key"))        # 圓角：左上角是背景
                self.assertEqual(snap["pixels"][40 * 640 + 70], snap["palette"].index("run_bg"))     # 中心是填色
                bad = dict(scene, elements=[{"kind": "rect", "x": 0, "y": 0, "w": 20, "h": 30, "color": "key", "radius": 11}])
                r = await tool.rpc(nid, "screen", "show", {"scene": bad})
                self.assertFalse(r["ok"])
                self.assertIn("element #0", r["error"])
            finally:
                await tool.close()
                await n.close()
                await hub.stop()
        run(go())

    def test_snapshot_carries_the_live_identity(self):
        async def go():
            async with FwEnv("all-ok") as c:
                s = await c.shot("screen0")
                nid = ids.node_id_for("screen0")
                self.assertEqual(s["node_id"], nid)
                d = c.hub.directory.nodes[nid]
                self.assertEqual(s["boot_id"], d["boot_id"])
                self.assertEqual(len(s["boot_id"]), 16)
        run(go())

    def test_comfort_pixels_are_identical_including_after_a_button_press(self):
        async def scenario(make_node, press):
            hub = Hub(TOKEN)
            await hub.start()
            node = await make_node(hub)
            tool = Client("tool", "cli", [], TOKEN)
            await tool.connect("127.0.0.1", hub.port)
            await tool.watch_directory()
            app = AppHost(hub, ROOT / "apps" / "comfort")
            try:
                await app.start()
                await demo.settle(hub, quiet=0.4)
                nid = ids.node_id_for("scr")
                first = await tool.rpc(nid, "screen", "snapshot", {})
                await press(node)
                await demo.settle(hub, quiet=0.4)
                second = await tool.rpc(nid, "screen", "snapshot", {})
                return first["sha256"], second["sha256"], hub.trace.find("app_error")
            finally:
                await app.stop()
                await tool.close()
                await node.close()
                await hub.stop()

        async def py_node(hub):
            n = SimNode(EPAPER, "scr", TOKEN)
            await n.connect("127.0.0.1", hub.port)
            await n.inject("temp", 23.5)
            await n.inject("humidity", 51.0)
            return n

        async def c_node(hub):
            n = FwNode("scr", hub.port, temp=23.5, humidity=51.0)
            await n.start()
            await n.wait_in_pool(hub)
            return n

        async def go():
            py = await scenario(py_node, lambda n: n.inject("boot", "click"))
            c = await scenario(c_node, lambda n: n.press("click"))
            self.assertEqual(py[2], [])
            self.assertEqual(c[2], [])
            self.assertEqual(c[0], py[0])                          # 溫度頁
            self.assertEqual(c[1], py[1])                          # 按一下換成濕度頁
            self.assertNotEqual(c[0], c[1])
        run(go())


class WakeCycle(unittest.TestCase):
    def test_wake_then_picture_then_sleep_900_then_hint_only(self):
        """醒來→收到畫面→睡 900 秒；醒來→內容沒變→只收到 hint（間隔拉長）；睡覺期間畫面還在（持久的 framebuffer）。"""
        async def go():
            async with FwEnv("all-ok", deep={"screen0"}, fw_opts={"linger_ms": 800}) as env:
                n = env.nodes["screen0"]
                r1 = await n.read_cycle()
                self.assertTrue(r1["connected"] and r1["answered"], r1)
                self.assertTrue(880 <= r1["sleep_seconds"] <= 900, r1)
                self.assertEqual(r1["wake"], "first_boot")
                self.assertEqual(r1["presented"], 1)                  # 畫面有交給面板
                self.assertEqual(len(env.shows()), 1)
                self.assertEqual(env.shows()[0]["args"]["next_wake_seconds"], 900)
                self.assertEqual(woke_values(env.hub, "screen0"), [{"reason": "first_boot", "missed": 0, "failures": 0, "offline": False}])
                spec = next(c["spec"] for c in env.hub.registry[ids.node_id_for("screen0")].caps if c["kind"] == "node.sleep")
                self.assertEqual(spec, {"deep": True})
                await env.tick(900)

                # 第二次醒來：tool 在節點出現時叫它多醒一下，把「睡覺期間留下的畫面」讀回來
                grab = asyncio.ensure_future(self.grab(env, "screen0"))
                r2 = await n.cycle("timer")
                self.assertTrue(r2["answered"], r2)
                self.assertEqual(len(env.shows()), 1)                 # 沒有新畫面
                hints = [e for e in env.hub.trace.events if e["ev"] == "rpc_request" and e.get("method") == "hint"
                         and e.get("status") == "forwarded"]
                self.assertEqual(len(hints), 1)                       # 只收到 hint
                self.assertEqual(r2["presented"], 0)                  # 沒有刷新面板
                self.assertTrue(880 <= r2["sleep_seconds"] <= 900, r2)
                snap = await grab
                async with AiqEnv("all-ok") as py:
                    expect = await py.shot("screen0")
                self.assertEqual(snap["sha256"], expect["sha256"])    # 睡過一覺、framebuffer 從持久資料還原，仍和模擬節點相同
                self.assertNotEqual(snap["boot_id"], "")
                await env.tick(900)
                r3 = await n.cycle("timer")                           # 連續兩次沒變：拉長到 30 分鐘
                self.assertTrue(1780 <= r3["sleep_seconds"] <= 1800, r3)
                self.assertEqual(env.app_errors(), [])
        run(go())

    def test_woke_carries_the_boot_info_the_platform_gives_and_nothing_when_it_gives_none(self):
        async def go():
            async with FwEnv("all-ok", deep={"screen0"}, fw_opts={"linger_ms": 100, "reset": "task_wdt", "boot": 12}) as env:
                r = await env.nodes["screen0"].read_cycle()
                self.assertTrue(r["connected"], r)
                self.assertEqual(woke_values(env.hub, "screen0"),
                                 [{"reason": "first_boot", "missed": 0, "failures": 0, "offline": False, "reset": "task_wdt", "boot": 12}])
            async with FwEnv("all-ok", deep={"screen0"}, fw_opts={"linger_ms": 100}) as env:
                await env.nodes["screen0"].read_cycle()
                self.assertEqual(woke_values(env.hub, "screen0"),
                                 [{"reason": "first_boot", "missed": 0, "failures": 0, "offline": False}])   # 沒有 hook：舊形狀不變
        run(go())

    async def grab(self, env, name):
        nid = ids.node_id_for(name)
        before = env.hub.directory.nodes.get(nid, {}).get("boot_id")
        for _ in range(400):
            cur = env.hub.directory.nodes.get(nid)
            if cur is not None and cur["boot_id"] != before:
                await env.tool.rpc(nid, "sleep", "hold", {"seconds": 3})
                return await env.tool.rpc(nid, "screen", "snapshot", {})
            await asyncio.sleep(0.01)
        raise AssertionError("節點沒有醒來")

    def test_nobody_answers_goes_back_to_sleep_and_reports_it_next_time(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("lonely", hub.port, deep=True, wait_ms=300)
            try:
                await n.start()
                r1 = await n.read_cycle()
                self.assertEqual((r1["connected"], r1["answered"], r1["missed"], r1["sleep_seconds"]), (True, False, 1, 900), r1)
                r2 = await n.cycle("timer")
                self.assertEqual((r2["answered"], r2["missed"], r2["sleep_seconds"]), (False, 2, 900), r2)
                self.assertEqual([w["missed"] for w in woke_values(hub, "lonely")], [0, 1])
            finally:
                await n.close()
                await hub.stop()
        run(go())

    def test_unreachable_hub_backs_off_and_draws_the_offline_mark_only_after_a_threshold(self):
        async def go():
            port = closed_port()
            n = FwNode("lonely", port, deep=True, wait_ms=300)
            hub = None
            try:
                await n.start()
                seen = [await n.read_cycle()]
                for _ in range(4):
                    seen.append(await n.cycle("timer"))
                self.assertEqual([(r["connected"], r["sleep_seconds"], r["offline"], r["presented"]) for r in seen],
                                 [(False, 60, 0, 0), (False, 120, 0, 0), (False, 240, 1, 1),      # 第 3 次才畫離線標記（刷新一次）
                                  (False, 480, 1, 0), (False, 960, 1, 0)])                        # 之後不再重畫
                for _ in range(6):
                    r = await n.cycle("timer")
                self.assertEqual(r["sleep_seconds"], 3600)                                         # 上限
                hub = Hub(TOKEN, port=port)
                await hub.start()
                r = await n.cycle("timer")
                self.assertTrue(r["connected"], r)
                w = woke_values(hub, "lonely")[0]
                self.assertEqual((w["failures"], w["offline"]), (11, True))                      # 連上時回報：失敗了幾次、畫面上有標記
                self.assertEqual(r["failures"], 0)
            finally:
                await n.close()
                if hub:
                    await hub.stop()
        run(go())

    def test_c_node_publishes_battery_percent_and_millivolts(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("batt", hub.port, battery=86.0, battery_mv=4074.0)
            try:
                await n.start()
                await n.wait_in_pool(hub)
                await demo.settle(hub, quiet=0.4)
                vals = [(e.get("data"), e["value"]) for e in hub.trace.events
                        if e["ev"] == "publish" and e.get("name") == "batt" and e.get("status") == "ACCEPTED"]
                self.assertIn(("value", 86.0), vals)       # 百分比照舊
                self.assertIn(("voltage", 4074.0), vals)   # 毫伏數給校準用
            finally:
                await n.close()
                await hub.stop()
        run(go())

    def test_button_wake_publishes_the_click_so_apps_can_react(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("btn", hub.port, deep=True, wait_ms=300, wake="button")
            try:
                await n.start()
                r = await n.read_cycle()
                self.assertEqual(r["wake"], "button")
                ev = [e["value"] for e in hub.trace.events if e["ev"] == "publish" and e.get("data") == "event"]
                self.assertEqual(ev, ["down", "up", "click"])
                self.assertEqual(woke_values(hub, "btn")[0]["reason"], "button")
            finally:
                await n.close()
                await hub.stop()
        run(go())


class Behaviour(unittest.TestCase):
    def test_bad_scene_is_rejected_whole_and_leaves_the_picture_alone(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("scr", hub.port)
            tool = Client("tool", "cli", [], TOKEN)
            try:
                await n.start()
                await n.wait_in_pool(hub)
                await tool.connect("127.0.0.1", hub.port)
                nid = ids.node_id_for("scr")
                good = {"background": "white", "elements": [{"kind": "text", "x": 4, "y": 4, "text": "HI", "tier": "small", "color": "black"}]}
                bad = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 999, "h": 5, "color": "black"}]}
                self.assertTrue((await tool.rpc(nid, "screen", "show", {"scene": good}))["ok"])
                before = (await tool.rpc(nid, "screen", "snapshot", {}))["sha256"]
                r = await tool.rpc(nid, "screen", "show", {"scene": bad})
                self.assertFalse(r["ok"])
                self.assertIn("element #0", r["error"])
                self.assertEqual((await tool.rpc(nid, "screen", "snapshot", {}))["sha256"], before)
                from hub.client import RpcError
                with self.assertRaises(RpcError) as cm:
                    await tool.rpc(nid, "screen", "show", {"scene": good, "next_wake_seconds": 0})
                self.assertIn("bad_next_wake", str(cm.exception))
                self.assertEqual(await tool.rpc(nid, "sleep", "status", {}), {})
                await tool.rpc(nid, "screen", "show", {"scene": good, "next_wake_seconds": 600})
                st = await tool.rpc(nid, "sleep", "status", {})
                self.assertEqual(st["next_wake_seconds"], 600)
                self.assertEqual((await tool.rpc(nid, "sleep", "hold", {"seconds": 601}))["ok"], False)
            finally:
                await tool.close()
                await n.close()
                await hub.stop()
        run(go())


class TouchTests(unittest.TestCase):
    def test_c_node_publishes_touch_and_the_touch_bar_app_reacts(self):
        """C 節點（3.49 標頭建出來的 host）：tap 上報 kind＋座標，touch-bar app 選取那個鍵（畫面變）。"""
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("bar", hub.port, binary=str(build(HOST349)))
            tool = Client("tool", "cli", [], TOKEN)
            try:
                await n.start()
                await n.wait_in_pool(hub)
                self.assertEqual(hub.directory.nodes[ids.node_id_for("bar")]["board"], TOUCH349)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                app = AppHost(hub, ROOT / "apps" / "touch-bar")
                try:
                    await app.start()
                    await demo.settle(hub, quiet=0.4)
                    nid = ids.node_id_for("bar")
                    before = await tool.rpc(nid, "screen", "snapshot", {})
                    self.assertEqual((before["width"], before["height"]), (640, 172))
                    await n.touch("tap", 217, 87)          # 情境區第二格中央（格寬 82、情境區從 x=88 起）
                    await demo.settle(hub, quiet=0.4)
                    evs = [e["value"] for e in hub.trace.events
                           if e["ev"] == "publish" and e.get("data") == "event"]
                    self.assertIn({"kind": "tap", "x": 217, "y": 87}, evs)
                    logs = [e.get("msg", "") for e in hub.trace.events if e["ev"] == "app_log"]
                    self.assertTrue(any("touch action: usage" in m for m in logs), logs)
                    after = await tool.rpc(nid, "screen", "snapshot", {})
                    self.assertNotEqual(before["sha256"], after["sha256"])     # 選取（亮一階＋白框），畫面變了
                    self.assertEqual(hub.trace.find("app_error"), [])
                finally:
                    await app.stop()
                self.assertEqual(hub.trace.find("app_error"), [])
            finally:
                await tool.close()
                await n.close()
                await hub.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
