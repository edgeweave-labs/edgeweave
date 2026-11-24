"""電池模式（owner 裁示 R10，2026-11-21）：螢幕亮著就不收尾、不深睡，連線一直開著。

真機現象（Hub trace）：沒插 USB 時每一輪 2～3 秒就結束、深睡 300 秒，螢幕幾乎都是暗的、碰了沒反應；插著 USB 時 SOF 會因主機
自動 suspend 時有時無，「有沒有 USB」決定要不要睡，整個行為跟著晃。規則（firmware/node_core 的 screen_hold_active、
firmware/idf/lcd349/main/boot_wake.h）：

1. 螢幕亮著＝這一輪不收尾、不深睡，不論供電來源；觸控、畫面、RPC 照常流動，畫面立刻上屏；螢幕滅了（閒置或 off）才收尾。
2. 閒置永不（0）只有靠電池時封頂 300 秒（USB 不封頂）。
3. 定時喚醒不亮螢幕；BOOT／觸控喚醒亮螢幕、馬上開一輪，叫醒的那次接觸整段吃掉。
4. 沒有存檔的板子（lcd349）每一輪不能把 framebuffer 歸成空白；LCD 的空白是 black（開機清成黑）。
5. 深睡醒來的 reset／boot 回報。

這裡跑的是 Linux 上的 C 節點（build/fw/edgeweave-node-host-349，--battery-mode）、Python 模擬節點，和用 gcc 編的純函式標頭；
真機的喚醒腳與 RTC 行為只能在板子上驗，見檔尾的原始碼守衛與 docs/reference/sleep-cycle.md。
"""
import asyncio
import json
import re
import time
import unittest
from pathlib import Path

from cli import imaging
from contract import load
from hub import ids
from hub.client import Client
from hub.hub import Hub
from sim.node import BATTERY_IDLE_CAP, SimNode
from tests.support import build
from tests.support_env import TOKEN, FakeClock
from tests.support_async import TOKEN as PLAIN_TOKEN, asynctest
from tests.support_fw import FwNode
from tests.test_ble_followup import CompiledCase

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
HOST349 = "build/fw/edgeweave-node-host-349"
TOUCH349 = "waveshare-esp32-s3-touch-lcd-3.49"
SCENE = {"background": "key", "elements": [
    {"kind": "rect", "x": 20, "y": 20, "w": 200, "h": 80, "color": "run_bg", "filled": True},
    {"kind": "rect", "x": 300, "y": 20, "w": 100, "h": 80, "color": "err_fg", "filled": True}]}


def run(coro, timeout=90):
    return asyncio.run(asyncio.wait_for(coro, timeout))


def states(hub):
    return [e["value"] for e in hub.trace.events if e["ev"] == "publish" and e.get("name") == "bar" and e.get("data") == "state"]


def touches(hub):
    return [e["value"] for e in hub.trace.events
            if e["ev"] == "publish" and e.get("name") == "bar" and e.get("cap") == "touch" and e.get("data") == "event"]


def woke(hub):
    return [e["value"] for e in hub.trace.events
            if e["ev"] == "publish" and e.get("name") == "bar" and e.get("data") == "woke" and e.get("status") == "ACCEPTED"]


class Rig:
    """Hub＋一個 deep 模式的 C 節點（3.49 的描述）＋一個工具連線；節點 stdout 的 JSON 行收進 events。"""

    def __init__(self, *flags, wait_ms=300, linger_ms=100):
        self.flags = flags
        self.wait_ms, self.linger_ms = wait_ms, linger_ms
        self.events = []
        self.seen = 0

    async def __aenter__(self):
        self.hub = Hub(TOKEN)
        await self.hub.start()
        self.node = FwNode("bar", self.hub.port, deep=True, wait_ms=self.wait_ms, linger_ms=self.linger_ms,
                           binary=str(build(HOST349)), extra=self.flags)
        self.tool = Client("tool", "cli", [], TOKEN)
        await self.node.start()
        self.reader = asyncio.ensure_future(self.read())
        await self.node.wait_in_pool(self.hub)
        self.nid = ids.node_id_for("bar")
        await self.tool.connect("127.0.0.1", self.hub.port)
        await self.tool.watch_directory()
        caps = self.hub.directory.nodes[self.nid]["caps"]
        self.bl = [c["id"] for c in caps if c["kind"] == "display.backlight"][0]
        return self

    async def __aexit__(self, *a):
        self.reader.cancel()
        await self.tool.close()
        await self.node.close()
        await self.hub.stop()

    async def read(self):
        while True:
            line = await self.node.proc.stdout.readline()
            if not line:
                return
            try:
                self.events.append(json.loads(line))
            except ValueError:
                pass

    async def wait_event(self, name, timeout=10.0, start=0, **match):
        """第 start 個事件之後出現的第一個符合的事件；超時回 None。"""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for ev in self.events[start:]:
                if ev.get("event") == name and all(ev.get(k) == v for k, v in match.items()):
                    return ev
            await asyncio.sleep(0.02)
        return None

    async def quiet(self, name, seconds, start=0):
        """seconds 秒內不該出現這個事件。"""
        return await self.wait_event(name, seconds, start) is None

    async def wait_state(self, why, on, timeout=10.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if any(s == {"on": on, "why": why} for s in states(self.hub)):
                return True
            await asyncio.sleep(0.02)
        return False

    async def idle(self, seconds):
        return await self.tool.rpc(self.nid, self.bl, "idle", {"seconds": seconds})


class HeldRound(unittest.TestCase):
    """(a)(b)：螢幕亮著，這一輪不收尾、不睡；touch、show 照常流動；螢幕滅了才收尾並睡。"""

    def test_battery_screen_on_keeps_the_round_open_and_flowing_until_idle_then_sleeps(self):
        async def go():
            async with Rig("--battery-mode") as rig:
                self.assertEqual(await rig.idle(3), {"ok": True})
                self.assertTrue(await rig.quiet("cycle", 1.8), "螢幕亮著，這一輪不該收尾（wait_ms 才 300 ms）")
                await rig.node.touch("tap", 50, 60)
                await asyncio.sleep(0.4)
                await rig.node.touch("down", 120, 40)
                await rig.node.touch("up", 120, 40)
                r = await rig.tool.rpc(rig.nid, "screen", "show", {"scene": SCENE})
                self.assertTrue(r["ok"], r)
                self.assertIsNotNone(await rig.wait_event("present", 2.0), "畫面要立刻上屏，不是等到收尾")
                for _ in range(100):                                       # 觸控行一圈收一行：等三個都到
                    if len(touches(rig.hub)) >= 3:
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(touches(rig.hub), [{"kind": "tap", "x": 50, "y": 60}, {"kind": "down", "x": 120, "y": 40},
                                                    {"kind": "up", "x": 120, "y": 40}])
                self.assertIsNone(await rig.wait_event("cycle", 0.01))
                # (b) 之後沒人碰：閒置到時才關螢幕，然後這一輪收尾、照常睡（回報 sleep_seconds）
                self.assertTrue(await rig.wait_state("idle", False, 8.0), states(rig.hub))
                cyc = await rig.wait_event("cycle", 6.0)
                self.assertIsNotNone(cyc, "螢幕滅了，這一輪要收尾並睡")
                self.assertTrue(cyc["connected"] and cyc["answered"], cyc)
                self.assertGreaterEqual(cyc["sleep_seconds"], 30)          # 照常的「下次醒來」（扣掉醒著的時間、不低於 min_sleep）
        run(go())

    def test_usb_does_not_matter_while_the_screen_is_on(self):
        """2026-11-21 真機：插著 USB 也每輪重連、畫面不動（SOF 時有時無）。螢幕亮著，有沒有 USB 都一樣不收尾；滅了才進有線待命。"""
        async def go():
            async with Rig("--battery-mode", "--usb") as rig:
                await rig.idle(2)
                self.assertTrue(await rig.quiet("cycle", 1.2))
                self.assertTrue(await rig.quiet("standby", 0.01), "螢幕亮著，不該進待命")
                await rig.node.touch("tap", 10, 10)
                await asyncio.sleep(0.3)
                self.assertEqual(touches(rig.hub), [{"kind": "tap", "x": 10, "y": 10}])
                self.assertTrue(await rig.wait_state("idle", False, 6.0))
                self.assertIsNotNone(await rig.wait_event("standby", 6.0), "螢幕滅了：有線待命（不深睡）")
                self.assertIsNone(await rig.wait_event("cycle", 0.5), "USB 在，不深睡")
        run(go())

    def test_off_ends_the_round_too(self):
        async def go():
            async with Rig("--battery-mode") as rig:
                self.assertTrue(await rig.quiet("cycle", 1.0))
                self.assertEqual(await rig.tool.rpc(rig.nid, rig.bl, "off", {}), {"ok": True})
                self.assertIsNotNone(await rig.wait_event("cycle", 5.0))
                self.assertEqual(states(rig.hub)[-1], {"on": False, "why": "off"})
        run(go())

    def test_without_battery_mode_the_old_short_round_is_unchanged(self):
        async def go():
            async with Rig() as rig:
                cyc = await rig.wait_event("cycle", 5.0)
                self.assertIsNotNone(cyc, "沒開電池模式：wait_ms 到了就收尾（舊行為）")
        run(go())


class IdleCap(unittest.TestCase):
    """(c) 永不（0）：靠電池封頂，USB 不封頂。測試把 300 秒縮成 2 秒（--battery-idle-cap）。"""

    def test_never_is_capped_on_battery(self):
        async def go():
            async with Rig("--battery-mode", "--battery-idle-cap", "2") as rig:
                self.assertEqual(await rig.idle(0), {"ok": True})
                ev = await rig.wait_event("idle", 3.0, requested=0)
                self.assertEqual((ev["requested"], ev["effective"]), (0, 2), ev)
                self.assertTrue(await rig.wait_state("idle", False, 8.0), "永不在電池上要自己關")
                self.assertIsNotNone(await rig.wait_event("cycle", 5.0))
        run(go())

    def test_a_finite_idle_is_not_touched_by_the_cap(self):
        async def go():
            async with Rig("--battery-mode", "--battery-idle-cap", "2") as rig:
                await rig.idle(45)
                ev = await rig.wait_event("idle", 3.0, requested=45)
                self.assertEqual(ev["effective"], 45)
        run(go())

    def test_never_is_not_capped_on_usb(self):
        async def go():
            async with Rig("--battery-mode", "--battery-idle-cap", "2", "--usb") as rig:
                await rig.idle(0)
                ev = await rig.wait_event("idle", 3.0, requested=0)
                self.assertEqual((ev["requested"], ev["effective"]), (0, 0), ev)
                await asyncio.sleep(3.5)
                self.assertNotIn({"on": False, "why": "idle"}, states(rig.hub), "USB 上永不就是永不")
                self.assertIsNone(await rig.wait_event("cycle", 0.01))
        run(go())

    def test_the_cap_is_one_pure_function_shared_by_firmware_host_and_sim(self):
        core = (ROOT / "firmware" / "node_core" / "node_core.h").read_text()
        self.assertIn("node_idle_effective_s(", core)
        self.assertRegex(core, r"#define NODE_BATTERY_IDLE_CAP_S 300u")
        self.assertEqual(BATTERY_IDLE_CAP, 300)
        self.assertIn("node_idle_effective_s(", (ROOT / "firmware" / "host" / "host_node.c").read_text())
        self.assertIn("node_idle_effective_s(", (LCD / "main" / "app_main.cpp").read_text())


class Wakes(unittest.TestCase):
    """醒來：定時不亮螢幕；觸控／BOOT 亮並馬上開一輪；叫醒的那次接觸整段吃掉。"""

    async def asleep(self, rig):
        await rig.idle(1)
        return await rig.wait_event("cycle", 8.0)

    def test_a_timer_wake_stays_dark_and_the_round_ends_without_holding(self):
        async def go():
            async with Rig("--battery-mode") as rig:
                self.assertIsNotNone(await self.asleep(rig))
                n = len(rig.events)
                await rig.node.send("wake timer")
                t0 = time.monotonic()
                cyc = await rig.wait_event("cycle", 6.0, start=n)
                self.assertIsNotNone(cyc)
                self.assertLess(time.monotonic() - t0, 2.0, "沒有人在看：不 hold、不亮螢幕")
                self.assertEqual(cyc["wake"], "timer")
                self.assertEqual(states(rig.hub)[-1], {"on": False, "why": "idle"}, "讓 app 知道螢幕是暗的")
                self.assertEqual(woke(rig.hub)[-1]["reason"], "timer")
        run(go())

    def test_a_touch_wake_lights_the_screen_starts_a_round_and_swallows_the_waking_contact(self):
        async def go():
            async with Rig("--battery-mode") as rig:
                self.assertIsNotNone(await self.asleep(rig))
                n = len(rig.events)
                await rig.node.send("wake touch")
                self.assertTrue(await rig.wait_state("touch", True, 6.0), states(rig.hub))
                self.assertEqual(woke(rig.hub)[-1]["reason"], "other", "觸控不是按鍵：不憑空發 BOOT 事件")
                self.assertTrue(await rig.quiet("cycle", 0.6, start=n), "亮著：這一輪連著")
                await rig.node.touch("down", 20, 20)                  # 叫醒的那次接觸（手指還壓著）：整段吃掉
                await rig.node.touch("up", 20, 20)
                await rig.node.touch("tap", 20, 20)
                await asyncio.sleep(0.3)
                self.assertEqual(touches(rig.hub), [])
                await rig.node.touch("tap", 30, 30)                   # 之後的接觸照常交給 app
                await asyncio.sleep(0.3)
                self.assertEqual(touches(rig.hub), [{"kind": "tap", "x": 30, "y": 30}])
        run(go())

    def test_a_boot_button_wake_lights_the_screen_with_why_button(self):
        async def go():
            async with Rig("--battery-mode") as rig:
                self.assertIsNotNone(await self.asleep(rig))
                await rig.node.send("wake button")
                self.assertTrue(await rig.wait_state("button", True, 6.0), states(rig.hub))
                self.assertEqual(woke(rig.hub)[-1]["reason"], "button")
        run(go())

    def test_a_lost_link_with_the_screen_on_does_not_deep_sleep_until_the_screen_goes_dark(self):
        """連線中途斷了（BLE link 掉、Hub 重啟）但螢幕還亮著：使用者正看著，不能就這樣深睡把螢幕關掉；螢幕閒置滅了才睡。"""
        async def go():
            async with Rig("--battery-mode", "--standby-checkin", "0") as rig:
                await rig.idle(3)
                self.assertTrue(await rig.quiet("cycle", 0.8))
                await rig.hub.stop()                                       # 連線斷了
                try:
                    self.assertIsNotNone(await rig.wait_event("standby", 4.0), "斷了之後進螢幕待命（不是深睡）")
                    self.assertIsNone(await rig.wait_event("cycle", 0.5), "螢幕還亮著：不深睡")
                    self.assertIsNotNone(await rig.wait_event("cycle", 6.0), "螢幕閒置滅了才睡")
                finally:
                    rig.hub = _StoppedHub()
        run(go())


class _StoppedHub:
    async def stop(self):
        return None


class BootInfo(unittest.TestCase):
    """(d) 深睡醒來的 reset／boot 回報（--sim-boot 照真機規則模擬：深睡醒來＝deep_sleep、boot 每次加一、冷開機＝power_on 歸 1）。
    2026-11-21 Hub trace 的「software／boot 1 每一輪都一樣」其實是有線待命（同一次開機、check-in 輪每輪帶同一組值，docs/reference/sleep-cycle.md）。"""

    def test_reset_and_boot_follow_the_wakes(self):
        async def go():
            async with Rig("--sim-boot") as rig:
                await rig.wait_event("cycle", 6.0)
                for reason in ("timer", "timer", "button", "first_boot", "other"):
                    n = len([e for e in rig.events if e.get("event") == "cycle"])
                    await rig.node.send("wake " + reason)
                    while len([e for e in rig.events if e.get("event") == "cycle"]) == n:
                        await asyncio.sleep(0.02)
                got = [(w["reason"], w["reset"], w["boot"]) for w in woke(rig.hub)]
                self.assertEqual(got, [("first_boot", "power_on", 1), ("timer", "deep_sleep", 2), ("timer", "deep_sleep", 3),
                                       ("button", "deep_sleep", 4), ("first_boot", "power_on", 1), ("other", "software", 2)])
        run(go())


class FrameBuffer(unittest.TestCase):
    """2026-11-21 真機：weave shot 讀回全白，而面板上是 HOME；失敗的輪還會把整個面板洗白。
    原因：沒有存檔的板子（lcd349 的 "fb" 一律不存）每一輪開頭 fb_restore 把 framebuffer 歸零（palette[0]＝白），
    而同一次開機裡面板還顯示著上一輪的畫面；離線標記畫完又從（不存在的）存檔還原，也是空白。"""

    def test_the_frame_survives_the_next_round_of_the_same_boot_when_nothing_is_stored(self):
        async def go():
            async with Rig("--usb", "--no-fb-store", "--standby-checkin", "0", wait_ms=3000, linger_ms=3000) as rig:
                r = await rig.tool.rpc(rig.nid, "screen", "show", {"scene": SCENE})
                self.assertTrue(r["ok"], r)
                first = await rig.tool.rpc(rig.nid, "screen", "snapshot", {})
                self.assertTrue(any(p != first["pixels"][0] for p in first["pixels"]), "畫了東西")
                before = first["boot_id"]
                self.assertIsNotNone(await rig.wait_event("standby", 8.0))
                await rig.node.send("usbwake")                         # 同一次開機的下一輪
                for _ in range(300):
                    cur = rig.hub.directory.nodes.get(rig.nid)
                    if cur is not None and cur["boot_id"] != before:
                        break
                    await asyncio.sleep(0.02)
                else:
                    self.fail("節點沒有再醒來")
                second = await rig.tool.rpc(rig.nid, "screen", "snapshot", {})
                self.assertEqual(second["pixels"], first["pixels"], "下一輪開頭的讀回要還是面板上的畫面，不是空白")
        run(go())

    def test_an_emissive_board_starts_black_not_white(self):
        """LCD 開機清成黑：還沒畫過時快照讀回的是 black（palette 索引 1），不是 palette[0] 的白。反射式的電子紙還是白。"""
        async def snap(binary):
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("bar", hub.port, binary=str(build(binary)))
            tool = Client("tool", "cli", [], TOKEN)
            try:
                await n.start()
                await n.wait_in_pool(hub)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                return await tool.rpc(ids.node_id_for("bar"), "screen", "snapshot", {})
            finally:
                await tool.close()
                await n.close()
                await hub.stop()
        lcd = run(snap(HOST349))
        self.assertEqual(lcd["palette"][1], "black")
        self.assertEqual(set(lcd["pixels"]), {1})
        epd = run(snap("build/fw/edgeweave-node-host"))
        self.assertEqual(set(epd["pixels"]), {0})


class ShotPalette(unittest.TestCase):
    """weave shot 的 idx8 → PNG：用 3.49 的 20 色 palette（含系統色）逐像素對契約的色碼，不能全白。"""

    def test_png_uses_the_widened_system_palette(self):
        board = __import__("sim.node", fromlist=["load_board"]).load_board(TOUCH349)
        spec = [c for c in board["capability"] if c["kind"] == "display.scene"][0]["spec"]
        palette = spec["palette"]
        self.assertEqual(len(palette), 20)
        colors = load()["colors"]
        w, h = spec["width"], spec["height"]
        pixels = bytes((x // 8) % len(palette) for y in range(h) for x in range(w))     # 每 8 欄一個色，掃過整張 palette
        im = imaging.to_image(w, h, palette, pixels)
        for idx, name in enumerate(palette):
            want = tuple(int(colors[name][i:i + 2], 16) for i in (1, 3, 5))
            self.assertEqual(im.getpixel((idx * 8 + 3, 5)), want, name)
        self.assertGreater(len(set(im.getdata())), 15)

    def test_a_real_node_snapshot_turns_into_the_right_png(self):
        async def go():
            async with Rig("--battery-mode") as rig:
                r = await rig.tool.rpc(rig.nid, "screen", "show", {"scene": SCENE})
                self.assertTrue(r["ok"], r)
                s = await rig.tool.rpc(rig.nid, "screen", "snapshot", {})
                im = imaging.to_image(s["width"], s["height"], s["palette"], s["pixels"])
                colors = load()["colors"]
                px = lambda x, y: "#%02x%02x%02x" % im.getpixel((x, y))  # noqa: E731
                self.assertEqual(px(100, 50).lower(), colors["run_bg"].lower())
                self.assertEqual(px(350, 50).lower(), colors["err_fg"].lower())
                self.assertEqual(px(600, 150).lower(), colors["key"].lower())        # scene 背景
                self.assertGreater(len(set(im.getdata())), 2)
        run(go())


class SimBattery(unittest.TestCase):
    """Python 模擬節點的電池模式（和 C 節點同一套規則）。"""

    async def node(self, env, battery, clock):
        n = SimNode(TOUCH349, "bar", PLAIN_TOKEN, clock=clock, deep=True, battery=battery)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        return n

    @asynctest
    async def test_never_is_capped_on_battery_but_not_on_usb(self, env):
        for battery, expect_off in ((True, True), (False, False)):
            clock = FakeClock()
            n = await self.node(env, battery, clock)
            n.backlight_provider().m_idle({"seconds": 0})
            clock.advance(BATTERY_IDLE_CAP - 1)
            await n.check_idle()
            self.assertTrue(n.backlight_provider().on, "還沒到封頂")
            clock.advance(2)
            await n.check_idle()
            self.assertEqual(not n.backlight_provider().on, expect_off, "battery=%s" % battery)

    @asynctest
    async def test_the_round_stays_open_while_the_screen_is_on_and_closes_when_it_goes_dark(self, env):
        clock = FakeClock()
        n = await self.node(env, False, clock)                       # USB 上也一樣：和供電來源無關
        r = await n.cycle("127.0.0.1", env.hub.port, "timer", wait=0.2)
        self.assertTrue(r["held"], r)
        self.assertIsNotNone(n.client, "螢幕亮著：連線還開著")
        clock.advance(61)
        await n.check_idle()                                          # 預設閒置 60 秒到了
        self.assertFalse(n.backlight_provider().on)
        self.assertIsNone(n.client, "螢幕滅了才收尾")
        r = await n.cycle("127.0.0.1", env.hub.port, "timer", wait=0.2)
        self.assertFalse(r["held"], "暗的螢幕：這一輪照舊收尾")
        await n.close()

    @asynctest
    async def test_without_the_flag_nothing_changes(self, env):
        n = await self.node(env, None, FakeClock())
        r = await n.cycle("127.0.0.1", env.hub.port, "timer", wait=0.2)
        self.assertFalse(r["held"])
        await n.close()


class PureHeaders(CompiledCase):
    """boot_wake.h：醒來規則的純函式（用主機的 gcc 編）。"""

    FLAGS = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(LCD / "main")]

    def plan(self, cause, deep, power_on, mask=0):
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "boot_wake.h"
            int main(void) {
              ew_boot_plan p = ew_boot_plan_for(%d, %d, %d, %dULL);
              printf("%%d %%d %%d %%d %%d %%d\\n", p.node_wake, p.screen_on, p.why, p.test_pattern, p.swallow_contact, p.touch_wake);
              return 0;
            }
        """ % (cause, deep, power_on, mask), self.FLAGS)
        return tuple(int(x) for x in out.split())

    def test_each_wake_gets_its_screen_and_reason(self):
        # (node_wake, screen_on, why, test_pattern, swallow, touch)
        self.assertEqual(self.plan(0, 0, 1), (0, 1, 4, 1, 0, 0), "冷開機：亮、boot、測試圖")
        self.assertEqual(self.plan(1, 1, 0), (1, 0, 2, 0, 0, 0), "定時：不亮")
        self.assertEqual(self.plan(2, 1, 0, 1 << 0), (2, 1, 1, 0, 0, 0), "BOOT：button")
        self.assertEqual(self.plan(2, 1, 0, 1 << 8), (3, 1, 0, 0, 1, 1), "觸控：亮、touch、吃掉叫醒的接觸；醒來原因 other")
        self.assertEqual(self.plan(2, 1, 0, (1 << 8) | 1), (2, 1, 1, 0, 0, 0), "兩個同時到：當按鍵")
        self.assertEqual(self.plan(2, 1, 0, 1 << 5)[0], 3, "認不得的腳：other，仍亮")

    def test_the_boot_test_pattern_only_runs_when_the_chip_just_powered_on(self):
        self.assertEqual(self.plan(0, 0, 1)[3], 1)
        self.assertEqual(self.plan(0, 0, 0)[3], 0, "OTA 重開、當機重開不閃 R/G/B/W")
        self.assertEqual(self.plan(1, 1, 0)[3], 0)
        self.assertEqual(self.plan(2, 1, 0, 1 << 8)[3], 0, "觸控喚醒不延遲 3 秒")

    def test_a_stale_wake_cause_after_a_software_reset_is_not_trusted(self):
        """esp_sleep_get_wakeup_cause() 在軟重開之後還留著上一次深睡的原因：OTA 重開機不能被誤報成 timer（或當成觸控喚醒）。"""
        self.assertEqual(self.plan(1, 0, 0)[:3], (0, 1, 4))
        self.assertEqual(self.plan(2, 0, 0, 1 << 8)[:3], (0, 1, 4))

    def test_the_touch_wake_source_is_armed_only_when_it_cannot_loop(self):
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "boot_wake.h"
            int main(void) {
              printf("%d %d %d %d\\n", ew_exio_arm(1, 1, 0), ew_exio_arm(0, 1, 0), ew_exio_arm(1, 0, 0), ew_exio_arm(1, 1, EW_TOUCH_SPURIOUS_MAX));
              unsigned s = 0;
              for (int i = 0; i < 7; ++i) s = ew_touch_spurious_next(s, 1, 0);          /* 觸控喚醒但沒真的碰到 */
              printf("%u ", s);
              s = ew_touch_spurious_next(s, 1, 1);                                      /* 這次有真的碰到 */
              printf("%u ", s);
              s = ew_touch_spurious_next(ew_touch_spurious_next(0, 1, 0), 0, 0);         /* 之後一次定時／BOOT 喚醒 */
              printf("%u\\n", s);
              return 0;
            }
        """, self.FLAGS)
        a, b = out.split("\n")[:2]
        self.assertEqual(a.split(), ["1", "0", "0", "0"], "擴充器壞、INT 放不開、雜訊太多：都不設觸控喚醒源")
        self.assertEqual(b.split(), ["7", "0", "0"])

    def test_a_touch_wake_needs_evidence_of_a_touch(self):
        """I1：雜訊喚醒（IMU／RTC 的中斷腳）不亮背光；真的輕點要算數。證據：開機最早讀擴充器時觸控 INT 還在低或和睡前基準不同，
        或開機後 1 秒內晶片回報過接觸。"""
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "boot_wake.h"
            int main(void) {
              /* bits：bit0＝觸控 INT（低＝在報點）；其他位元是 IMU／RTC 等輸入 */
              printf("%d %d %d %d %d\\n",
                     ew_touch_early(0xfe, 0xff, 1),     /* INT 現在低：手指還壓著 */
                     ew_touch_early(0xff, 0xff, 1),     /* 什麼都沒動 */
                     ew_touch_early(0xfb, 0xff, 1),     /* 只有 IMU 腳動了：不是觸控 */
                     ew_touch_early(0xff, 0xfe, 1),     /* 觸控 INT 和睡前基準不同 */
                     ew_touch_early(0xff, 0x00, 0));    /* 沒有基準（冷開機）：只看現在 */
              printf("%d %d %d %d\\n", ew_touch_confirmed(1, 0), ew_touch_confirmed(0, 1), ew_touch_confirmed(0, 0), ew_touch_confirmed(1, 1));
              return 0;
            }
        """, self.FLAGS)
        a, b = out.split("\n")[:2]
        self.assertEqual(a.split(), ["1", "0", "0", "1", "0"])
        self.assertEqual(b.split(), ["1", "1", "0", "1"], "兩個證據都沒有＝雜訊")

    def test_ints_match_the_contract_and_the_board_layer(self):
        h = (LCD / "main" / "boot_wake.h").read_text()
        why = dict((n.lower(), int(i)) for n, i in re.findall(r"EW_WHY_(\w+) = (\d+)", h))
        self.assertEqual([k for k, _ in sorted(why.items(), key=lambda kv: kv[1])], load()["enums"]["ScreenWhy"])
        import tomllib
        b = tomllib.loads((ROOT / "boards" / (TOUCH349 + ".toml")).read_text(encoding="utf-8"))
        self.assertEqual(int(re.search(r"#define EW_EXIO_INT_GPIO (\d+)", h).group(1)), b["pins"]["expander"]["int_gpio"])
        exp = (LCD / "components" / "lcd_board" / "include" / "board_expander.hpp").read_text()
        self.assertEqual(int(re.search(r"kExioIntGpio = (\d+);", exp).group(1)), b["pins"]["expander"]["int_gpio"])


BOARD_INC = LCD / "components" / "lcd_board" / "include"


class TouchMapping(CompiledCase):
    """I2：觸控原始座標 → 螢幕座標。2026-11-21 live Hub trace：31 次觸控全是 y＝171、x 只有 587／610 —— 舊的映射把原始 x（沿 640 長邊）
    當面板欄夾進 0..171，所以 sy 永遠是 171。晶片的 x 沿 640、y 沿 172，要交換（方向 0：sx＝639－原始 x、sy＝原始 y）。
    v0.1.10 起映射在 node_core 的觸控校準（firmware/node_core/touch_cal.h，旗標存 NVS，SET → TOUCH 校準畫面設定；整套測試在 tests/test_touch_calibration.py）；
    預設旗標就是這裡釘住的 v0.1.9 映射，沒校準過的板子行為不變。"""

    def test_raw_x_runs_along_the_long_axis_and_raw_y_along_the_short_one(self):
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "touch_cal.h"
            int main(void) {
              const int raw[][2] = {{0, 0}, {639, 171}, {0, 171}, {639, 0}, {310, 86}, {587, 29}, {610, 52}, {700, 300}, {-5, -5}};
              ew_tcal c = ew_tcal_default();
              for (unsigned i = 0; i < sizeof(raw) / sizeof(raw[0]); ++i) { int x, y; ew_tcal_apply(&c, raw[i][0], raw[i][1], 640, 172, &x, &y); printf("%d,%d ", x, y); }
              return 0;
            }
        """, ["-std=c11", "-Wall", "-Werror", "-I", str(ROOT / "firmware" / "node_core")])
        self.assertEqual(out.split(), ["639,0", "0,171", "639,171", "0,0", "329,86", "52,29", "29,52", "0,171", "639,0"])

    def test_the_old_trace_positions_no_longer_all_land_on_the_bottom_edge(self):
        """舊映射下 (原始 x 587／610、y 29／52) 都變成 sy＝171（x 當面板欄夾進 0..171）；新映射 y 就是原始 y，隨手指在短邊上的位置變。"""
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "touch_cal.h"
            int main(void) {
              const int raw[][2] = {{587, 29}, {610, 52}, {600, 100}, {300, 170}};
              ew_tcal c = ew_tcal_default();
              for (unsigned i = 0; i < sizeof(raw) / sizeof(raw[0]); ++i) {
                int nx, ny;
                ew_tcal_apply(&c, raw[i][0], raw[i][1], 640, 172, &nx, &ny);
                printf("%d ", ny);
              }
              return 0;
            }
        """, ["-std=c11", "-I", str(ROOT / "firmware" / "node_core")])
        self.assertEqual(out.split(), ["29", "52", "100", "170"])

    def test_the_touch_driver_only_reports_raw_values_and_still_logs_them(self):
        src = code(LCD / "components" / "lcd_board" / "board_touch.cpp")
        self.assertNotIn("scene_from_touch_raw", src)
        self.assertNotIn("scene_from_panel", src)
        raw = (LCD / "components" / "lcd_board" / "board_touch.cpp").read_text()
        self.assertIn("contact raw x=%u y=%u", raw)                                        # 校準看不出問題時四角對照用


def code(path):
    t = re.sub(r"/\*.*?\*/", "", Path(path).read_text(encoding="utf-8"), flags=re.S)
    return "\n".join(l.split("//")[0] for l in t.splitlines())


class FirmwareSource(unittest.TestCase):
    """真機韌體在主機上跑不了：喚醒源的事實用原始碼守衛釘住。真機的觸控喚醒有沒有真的醒，只能上板子驗（見報告）。"""

    def setUp(self):
        self.app = code(LCD / "main" / "app_main.cpp")
        self.exp = code(LCD / "components" / "lcd_board" / "board_expander.cpp")
        self.disp = code(LCD / "components" / "lcd_board" / "board_display.cpp")

    def sleep_body(self):
        i = self.app.index("void p_sleep(")
        return self.app[i:self.app.index("void p_log(")]

    def test_deep_sleep_wakes_on_timer_boot_and_the_expander_int_with_rtc_pullups(self):
        s = self.sleep_body()
        self.assertIn("esp_sleep_enable_timer_wakeup(", s)
        self.assertIn("esp_sleep_enable_ext1_wakeup_io(wake_mask, ESP_EXT1_WAKEUP_ANY_LOW)", s)
        self.assertIn("wake_mask |= 1ULL << board::kExioIntGpio", s)
        self.assertIn("rtc_gpio_pullup_en(GPIO_NUM_0)", s)
        self.assertIn("rtc_gpio_pullup_en(static_cast<gpio_num_t>(board::kExioIntGpio))", s)
        self.assertIn("rtc_gpio_pulldown_dis(static_cast<gpio_num_t>(board::kExioIntGpio))", s)

    def test_the_int_is_cleared_before_it_is_armed_and_never_armed_when_stuck(self):
        s = self.sleep_body()
        self.assertIn("board::exio_int_clear(EW_EXIO_CLEAR_TRIES, &exio_bits)", s)
        self.assertLess(s.index("board::exio_int_clear("), s.index("esp_sleep_enable_ext1_wakeup_io("))
        self.assertIn("if (exio_armed)", s)
        body = self.exp[self.exp.index("bool exio_int_clear("):]
        body = body[:body.index("\nbool expander_set_output")]
        self.assertIn("expander_read_inputs(bits)", body)                       # 讀輸入暫存器 INT 才放開
        self.assertIn("for (int i = 0; i < tries; ++i)", body)                  # 有限次，不無窮重試
        self.assertIn("gpio_get_level(pin) != 0", body)
        self.assertIn("return false;", body[body.index("still low"):])           # 放不開 → 不設喚醒源
        self.assertIn("GPIO_PULLUP_ENABLE", body)

    def test_a_touch_wake_lights_the_screen_and_arms_the_wake_swallow(self):
        self.assertIn("board::display_init(lit_now, static_cast<board::ScreenWhy>(lit_now ? S.plan.why : EW_WHY_IDLE), S.plan.test_pattern != 0)", self.app)
        self.assertIn("const bool lit_now = S.plan.screen_on != 0 && !S.plan.touch_wake;", self.app)       # 觸控喚醒先暗著
        self.assertRegex(self.app, r"if \(S\.plan\.swallow_contact\) \{\s*board::touch_arm_wake_swallow\(\);")
        self.assertIn("ew_boot_plan_for(", self.app)
        self.assertIn("esp_sleep_get_ext1_wakeup_status()", self.app)
        self.assertIn("cfg.battery_mode = 1;", self.app)
        self.assertIn("plat.screen_is_on = p_screen_is_on;", self.app)

    def test_a_noise_touch_wake_never_lights_the_screen_or_connects(self):
        app = self.app
        main = app[app.index('extern "C" void app_main(void)'):]
        # 最早的擴充器讀值在顯示初始化之前；確認在 touch_init 之後、BLE／連線之前；沒確認就睡回去
        self.assertLess(main.index("board::expander_read_inputs(&bits)"), main.index("board::display_init("))
        self.assertLess(main.index("board::touch_init()"), main.index("board::touch_contact_now()"))
        self.assertLess(main.index("board::touch_contact_now()"), main.index("board::ble_init()"))
        gate = main[main.index("bool contact = S.early_touch;"):main.index("board::battery_init()")]
        self.assertIn("EW_TOUCH_CONFIRM_MS", gate)
        confirmed, noise = gate.split("} else {")
        self.assertIn("board::display_on(board::ScreenWhy::Touch)", confirmed)
        self.assertIn("S.touch_seen = true;", confirmed)
        self.assertNotIn("display_on", noise)
        self.assertIn("p_sleep(nullptr, kNoiseSleepS)", noise)
        s = self.sleep_body()
        self.assertIn("g_exio_baseline = static_cast<uint8_t>(exio_bits & 0xffu)", s)    # 睡前記基準，醒來比對
        self.assertIn("ew_touch_spurious_next(g_touch_spurious, S.plan.touch_wake, S.touch_seen)", s)   # 沒確認的算雜訊

    def test_the_serial_driver_failure_path_waits_instead_of_spinning(self):
        body = self.app[self.app.index("int p_wired_wait"):self.app.index("int wake_reason")]
        fail = body[body.index("usb_serial_jtag_driver_install"):body.index("driver_ready = true;")]
        self.assertIn("vTaskDelay(pdMS_TO_TICKS(timeout_ms))", fail)
        self.assertLess(fail.index("vTaskDelay"), fail.index("return 0;"))

    def test_a_dark_timer_wake_never_turns_the_backlight_on(self):
        i = self.disp.index("bool display_init(")
        body = self.disp[i:self.disp.index("void display_on(")]
        dark = body[body.index("if (!lit)"):body.index("display_on(why)")]
        self.assertIn("esp_lcd_panel_disp_on_off(g_panel, false)", dark)
        self.assertNotIn("backlight_on", dark)
        self.assertIn("return true;", dark)
        self.assertIn("if (test_pattern && draw_strips(", body)

    def test_idle_uses_the_shared_cap_and_every_idle_check_goes_through_it(self):
        self.assertIn("node_idle_effective_s(", self.app)
        self.assertEqual(self.app.count("board::display_idle_check("), 1)         # 只有 idle_tick 一處；p_touch、p_wired_wait 都經過它
        self.assertGreaterEqual(self.app.count("idle_tick("), 3)

    def test_node_core_holds_the_round_on_screen_not_on_usb(self):
        core = (ROOT / "firmware" / "node_core" / "node_core.c").read_text()
        body = core[core.index("static int screen_hold_active"):core.index("static uint32_t round_ref")]
        self.assertIn("screen_is_on", body)
        self.assertNotIn("wired_present", body)                                  # 供電來源不參與（USB 的 SOF 時有時無）


if __name__ == "__main__":
    unittest.main()
