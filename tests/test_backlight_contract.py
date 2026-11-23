"""display.backlight（3.49 調光）：契約、Python 模擬節點、C 節點（node_core）、韌體原始碼守衛。

Touch Bar v2 的亮度鍵要真的調光。2026-11-21 重讀 V2 官方 repo 後確認：GPIO42（EXAMPLE_PIN_NUM_BK_LIGHT）上有 LEDC PWM
（50 kHz、8 bit、低電位有效），出貨韌體 11_FactoryProgram 的 user_app 就在用；舊說法「背光只有開和關」是只看了
11_FactoryProgram/main.cpp 的結論，已撤回（見 SOURCE.md）。
這裡的契約：level 5–100 的整數（0 不接受，關屏走既有的睡眠）；超出範圍是錯誤，不夾限。
"""
import asyncio
import re
import time
import unittest
from pathlib import Path

from contract import load
from hub import ids
from hub.client import Client
from hub.hub import Hub
from sim.node import SimNode
from tests.support_env import FakeClock
from tests.support import build
from tests.support_env import TOKEN as FW_TOKEN
from tests.support_async import TOKEN, asynctest
from tests.support_fw import FwNode

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
BOARD = LCD / "components" / "lcd_board"
HOST349 = "build/fw/edgeweave-node-host-349"
TOUCH349 = "waveshare-esp32-s3-touch-lcd-3.49"


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class Contract(unittest.TestCase):
    def test_display_backlight_is_defined_once_in_the_contract(self):
        cap = load()["capabilities"]["display.backlight"]
        self.assertEqual(cap["permission"], "control")
        self.assertEqual(cap["spec"], {"min_level": "int"})
        self.assertEqual(cap["methods"]["set"]["args"], {"level": "int"})
        self.assertEqual(cap["methods"]["set"]["result"], {"ok": "bool", "error": "text?"})
        self.assertEqual(cap["methods"]["get"]["args"], {})
        self.assertEqual(cap["methods"]["get"]["result"], {"level": "int"})

    def test_screen_off_idle_and_state_are_defined_once_in_the_contract(self):
        c = load()
        cap = c["capabilities"]["display.backlight"]
        self.assertEqual(sorted(cap["methods"]), ["get", "idle", "off", "set", "wake"])
        self.assertEqual((cap["methods"]["wake"]["args"], cap["methods"]["wake"]["result"]), ({}, {"ok": "bool", "error": "text?"}))
        self.assertEqual((cap["methods"]["off"]["args"], cap["methods"]["off"]["result"]), ({}, {"ok": "bool", "error": "text?"}))
        self.assertEqual((cap["methods"]["idle"]["args"], cap["methods"]["idle"]["result"]),
                         ({"seconds": "int"}, {"ok": "bool", "error": "text?"}))
        self.assertEqual(cap["data"], {"state": {"type": "ScreenState", "unit": ""}})
        self.assertEqual(c["types"]["ScreenState"], {"on": "bool", "why": "ScreenWhy"})
        self.assertEqual(c["enums"]["ScreenWhy"], ["touch", "button", "idle", "off", "boot", "app"])

    def test_state_values_are_validated_by_the_contract(self):
        """why 不是 ScreenWhy 的值、on 不是布林：契約檢查器拒絕（模擬節點發布前就會被擋）。"""
        ck = __import__("contract").checker()
        self.assertEqual(ck.check("ScreenState", {"on": True, "why": "touch"}, "state"), {"on": True, "why": "touch"})
        for bad in ({"on": True, "why": "sleep"}, {"on": 1, "why": "idle"}, {"on": True}, {"on": True, "why": "idle", "x": 1}):
            with self.assertRaises(ValueError, msg=bad):
                ck.check("ScreenState", bad, "state")

    def test_the_349_board_declares_it_with_min_level_5(self):
        import tomllib
        b = tomllib.loads((ROOT / "boards" / (TOUCH349 + ".toml")).read_text(encoding="utf-8"))
        caps = [c for c in b["capability"] if c["kind"] == "display.backlight"]
        self.assertEqual(len(caps), 1)
        self.assertEqual(caps[0]["spec"], {"min_level": 5})


class SimNodeBacklight(unittest.TestCase):
    @asynctest
    async def test_set_then_get_returns_the_same_level_and_out_of_range_is_an_error(self, env):
        n = SimNode(TOUCH349, "bar", TOKEN)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        tool = await env.client("tool")
        nid = n.client.node_id
        decl = [c for c in env.hub.directory.nodes[nid]["caps"] if c["kind"] == "display.backlight"]
        self.assertEqual(len(decl), 1)
        self.assertEqual(decl[0]["spec"], {"min_level": 5})
        self.assertEqual(sorted(decl[0]["methods"]), ["get", "idle", "off", "set", "wake"])
        cap = decl[0]["id"]
        self.assertEqual(await tool.rpc(nid, cap, "get", {}), {"level": 100})            # 開機是最亮
        for level in (5, 37, 100):
            r = await tool.rpc(nid, cap, "set", {"level": level})
            self.assertEqual(r, {"ok": True})
            self.assertEqual(await tool.rpc(nid, cap, "get", {}), {"level": level})
        for bad in (4, 0, -1, 101, 255):
            r = await tool.rpc(nid, cap, "set", {"level": bad})
            self.assertFalse(r["ok"], bad)
            self.assertIn("bad_level", r["error"])
            self.assertEqual(await tool.rpc(nid, cap, "get", {}), {"level": 100})


class CNodeBacklight(unittest.TestCase):
    def test_c_node_349_accepts_5_and_100_rejects_4_and_remembers_the_level(self):
        """node_core（和真機韌體同一份）：min_level 從能力的 spec 讀，不另抄數字。"""
        async def go():
            hub = Hub(FW_TOKEN)
            await hub.start()
            n = FwNode("bar", hub.port, binary=str(build(HOST349)))
            tool = Client("tool", "cli", [], FW_TOKEN)
            try:
                await n.start()
                await n.wait_in_pool(hub)
                nid = ids.node_id_for("bar")
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                decl = [c for c in hub.directory.nodes[nid]["caps"] if c["kind"] == "display.backlight"]
                self.assertEqual(len(decl), 1)
                self.assertEqual(decl[0]["spec"], {"min_level": 5})
                cap = decl[0]["id"]
                self.assertEqual(await tool.rpc(nid, cap, "get", {}), {"level": 100})
                for level in (5, 60, 100):
                    self.assertEqual(await tool.rpc(nid, cap, "set", {"level": level}), {"ok": True})
                    self.assertEqual(await tool.rpc(nid, cap, "get", {}), {"level": level})
                await tool.rpc(nid, cap, "set", {"level": 42})
                for bad in (4, 0, 101, -3):
                    r = await tool.rpc(nid, cap, "set", {"level": bad})
                    self.assertFalse(r["ok"], bad)
                    self.assertIn("bad_level", r["error"])
                self.assertEqual(await tool.rpc(nid, cap, "get", {}), {"level": 42})    # 被拒絕的不改現值
            finally:
                await tool.close()
                await n.close()
                await hub.stop()
        run(go())


def states(trace):
    """Hub 的 trace 裡這個節點發布過的 display.backlight state（依序）。"""
    return [e["value"] for e in trace.events if e["ev"] == "publish" and e.get("data") == "state"]


def touches(trace):
    return [e["value"] for e in trace.events if e["ev"] == "publish" and e.get("data") == "event"]


class SimNodeScreen(unittest.TestCase):
    """模擬節點的螢幕亮滅：和真機韌體同一套規則（off、idle、state、關著時第一下只喚醒）。時間是假時鐘，測試自己撥。"""

    async def node(self, env, clock=None):
        n = SimNode(TOUCH349, "bar", TOKEN, clock=clock or FakeClock())
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        tool = await env.client("tool")
        decl = [c for c in env.hub.directory.nodes[n.client.node_id]["caps"] if c["kind"] == "display.backlight"][0]
        return n, tool, decl["id"]

    @asynctest
    async def test_boot_publishes_on_boot_and_the_node_starts_lit_with_a_60_second_idle(self, env):
        n, tool, cap = await self.node(env)
        self.assertEqual(states(env.trace), [{"on": True, "why": "boot"}])
        self.assertEqual((n.backlight_provider().on, n.backlight_provider().idle_s), (True, 60))

    @asynctest
    async def test_off_publishes_state_and_a_second_off_does_nothing(self, env):
        n, tool, cap = await self.node(env)
        self.assertEqual(await tool.rpc(n.client.node_id, cap, "off", {}), {"ok": True})
        self.assertEqual(await tool.rpc(n.client.node_id, cap, "off", {}), {"ok": True})
        self.assertEqual(states(env.trace), [{"on": True, "why": "boot"}, {"on": False, "why": "off"}])
        self.assertEqual(await tool.rpc(n.client.node_id, cap, "get", {}), {"level": 100})        # 亮度不變

    @asynctest
    async def test_the_first_contact_after_off_only_wakes_the_screen_and_is_swallowed_whole(self, env):
        n, tool, cap = await self.node(env)
        touch = n.providers["touch"]
        await tool.rpc(n.client.node_id, cap, "off", {})
        await touch.drag([(100, 80), (101, 80)], 20)                       # down、up、tap（一次完整的接觸）
        self.assertEqual(touches(env.trace), [])                          # 整段都不報給 app
        self.assertEqual(states(env.trace)[-1], {"on": True, "why": "touch"})
        self.assertTrue(n.backlight_provider().on)
        await touch.drag([(100, 80), (101, 80)], 20)                       # 第二次接觸照常
        self.assertEqual([e["kind"] for e in touches(env.trace)], ["down", "up", "tap"])

    @asynctest
    async def test_a_swallowed_contact_that_arrives_event_by_event_is_swallowed_through_its_up_and_tap(self, env):
        n, tool, cap = await self.node(env)
        touch = n.providers["touch"]
        await tool.rpc(n.client.node_id, cap, "off", {})
        for kind in ("down", "move", "up", "tap"):                         # 真機的順序：down、move、up，最後是 tap
            await touch.inject({"kind": kind, "x": 50, "y": 50})
        self.assertEqual(touches(env.trace), [])
        await touch.inject({"kind": "down", "x": 50, "y": 50})
        self.assertEqual([e["kind"] for e in touches(env.trace)], ["down"])
        await tool.rpc(n.client.node_id, cap, "off", {})
        await touch.inject({"kind": "tap", "x": 9, "y": 9})                # 單獨的 tap 也算「第一下」
        self.assertEqual(len(touches(env.trace)), 1)
        self.assertEqual(states(env.trace)[-1], {"on": True, "why": "touch"})

    @asynctest
    async def test_wake_lights_a_dark_screen_for_the_app_and_does_nothing_when_it_is_already_lit(self, env):
        n, tool, cap = await self.node(env)
        self.assertEqual(await tool.rpc(n.client.node_id, cap, "wake", {}), {"ok": True})        # 亮著：什麼都不做、不發布
        self.assertEqual(states(env.trace), [{"on": True, "why": "boot"}])
        await tool.rpc(n.client.node_id, cap, "off", {})
        self.assertEqual(await tool.rpc(n.client.node_id, cap, "wake", {}), {"ok": True})
        self.assertEqual(states(env.trace)[-2:], [{"on": False, "why": "off"}, {"on": True, "why": "app"}])
        self.assertTrue(n.backlight_provider().on)
        self.assertEqual(await tool.rpc(n.client.node_id, cap, "get", {}), {"level": 100})        # 亮度不變
        await n.providers["touch"].drag([(100, 80), (101, 80)], 20)                                # 已經亮了：下一次接觸照常報給 app
        self.assertEqual([e["kind"] for e in touches(env.trace)], ["down", "up", "tap"])

    @asynctest
    async def test_the_boot_button_also_lights_a_dark_screen(self, env):
        n, tool, cap = await self.node(env)
        await tool.rpc(n.client.node_id, cap, "off", {})
        await n.providers["boot"].inject("click")
        self.assertEqual(states(env.trace)[-1], {"on": True, "why": "button"})

    @asynctest
    async def test_show_does_not_light_a_dark_screen(self, env):
        n, tool, cap = await self.node(env)
        await tool.rpc(n.client.node_id, cap, "off", {})
        scene = {"background": "black", "elements": []}
        r = await tool.rpc(n.client.node_id, "screen", "show", {"scene": scene})
        self.assertTrue(r["ok"], r)
        self.assertFalse(n.backlight_provider().on)
        self.assertEqual(states(env.trace)[-1], {"on": False, "why": "off"})

    @asynctest
    async def test_idle_turns_the_screen_off_after_n_seconds_without_a_contact(self, env):
        clock = FakeClock()
        n, tool, cap = await self.node(env, clock)
        nid = n.client.node_id
        self.assertEqual(await tool.rpc(nid, cap, "idle", {"seconds": 30}), {"ok": True})
        clock.advance(29)
        await n.check_idle()
        self.assertTrue(n.backlight_provider().on)
        await n.providers["touch"].drag([(10, 10)], 20)                     # 接觸重新計時
        clock.advance(29)
        await n.check_idle()
        self.assertTrue(n.backlight_provider().on)
        clock.advance(2)
        await n.check_idle()
        self.assertFalse(n.backlight_provider().on)
        self.assertEqual(states(env.trace)[-1], {"on": False, "why": "idle"})
        n_states = len(states(env.trace))
        clock.advance(500)
        await n.check_idle()
        self.assertEqual(len(states(env.trace)), n_states)                  # 已經關著：不會再發

    @asynctest
    async def test_the_default_idle_is_60_and_zero_means_never(self, env):
        clock = FakeClock()
        n, tool, cap = await self.node(env, clock)
        clock.advance(59)
        await n.check_idle()
        self.assertTrue(n.backlight_provider().on)
        clock.advance(2)
        await n.check_idle()
        self.assertFalse(n.backlight_provider().on)
        await n.providers["touch"].drag([(10, 10)], 20)                     # 叫醒
        self.assertTrue(n.backlight_provider().on)
        await tool.rpc(n.client.node_id, cap, "idle", {"seconds": 0})
        clock.advance(100000)
        await n.check_idle()
        self.assertTrue(n.backlight_provider().on)

    @asynctest
    async def test_idle_off_then_touch_wakes_and_swallows_like_off(self, env):
        clock = FakeClock()
        n, tool, cap = await self.node(env, clock)
        clock.advance(61)
        await n.providers["touch"].drag([(10, 10)], 20)                     # 接觸進來時先檢查閒置：已經到時，這一下是「第一下」
        self.assertEqual(touches(env.trace), [])
        self.assertEqual([s["why"] for s in states(env.trace)], ["boot", "idle", "touch"])

    @asynctest
    async def test_idle_rejects_bad_seconds_and_keeps_the_old_value(self, env):
        n, tool, cap = await self.node(env)
        nid = n.client.node_id
        await tool.rpc(nid, cap, "idle", {"seconds": 45})
        for bad in (-1, 86401):
            r = await tool.rpc(nid, cap, "idle", {"seconds": bad})
            self.assertFalse(r["ok"], bad)
            self.assertIn("bad_seconds", r["error"])
        from hub.client import RpcError
        with self.assertRaises(RpcError):                                   # 型別不對連 RPC 都過不了（契約檢查 args）
            await tool.rpc(nid, cap, "idle", {"seconds": 1.5})
        self.assertEqual(n.backlight_provider().idle_s, 45)
        self.assertEqual(await tool.rpc(nid, cap, "idle", {"seconds": 86400}), {"ok": True})

    @asynctest
    async def test_a_change_while_disconnected_is_published_when_it_reconnects(self, env):
        n, tool, cap = await self.node(env)
        await n.client.close()
        n.client = None
        await n.backlight_provider().set_screen(False, "idle")             # 沒連線時發生
        self.assertEqual(states(env.trace)[-1], {"on": True, "why": "boot"})
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        self.assertEqual(states(env.trace)[-1], {"on": False, "why": "idle"})


class CNodeScreen(unittest.TestCase):
    """C 節點（host，和真機韌體同一份 node_core）：off／idle／state，關著時第一下只叫醒。時間是真的（host 用單調時鐘），所以 idle 只用 1 秒。"""

    async def with_node(self, body):
        hub = Hub(FW_TOKEN)
        await hub.start()
        n = FwNode("bar", hub.port, binary=str(build(HOST349)))
        tool = Client("tool", "cli", [], FW_TOKEN)
        try:
            await n.start()
            await n.wait_in_pool(hub)
            nid = ids.node_id_for("bar")
            await tool.connect("127.0.0.1", hub.port)
            await tool.watch_directory()
            cap = [c for c in hub.directory.nodes[nid]["caps"] if c["kind"] == "display.backlight"][0]
            self.assertEqual(sorted(cap["methods"]), ["get", "idle", "off", "set", "wake"])
            self.assertEqual(list(cap["data"]), ["state"])
            await body(hub, n, tool, nid, cap["id"])
        finally:
            await tool.close()
            await n.close()
            await hub.stop()

    async def settle(self, hub):
        from cli import demo
        await demo.settle(hub, quiet=0.3)

    def test_boot_state_off_and_the_swallowed_first_contact(self):
        async def body(hub, n, tool, nid, cap):
            await self.settle(hub)
            self.assertEqual(states(hub.trace)[:1], [{"on": True, "why": "boot"}])
            self.assertEqual(await tool.rpc(nid, cap, "off", {}), {"ok": True})
            await self.settle(hub)
            self.assertEqual(states(hub.trace)[-1], {"on": False, "why": "off"})
            await n.touch("down", 50, 50)                                   # 關著：只叫醒
            await n.touch("up", 50, 50)
            await n.touch("tap", 50, 50)
            await self.settle(hub)
            self.assertEqual(touches(hub.trace), [])
            self.assertEqual(states(hub.trace)[-1], {"on": True, "why": "touch"})
            await n.touch("tap", 51, 51)
            await self.settle(hub)
            self.assertEqual(touches(hub.trace), [{"kind": "tap", "x": 51, "y": 51}])
        run(self.with_node(body))

    def test_wake_lights_the_dark_screen_with_why_app_and_does_not_swallow_the_next_contact(self):
        async def body(hub, n, tool, nid, cap):
            await self.settle(hub)
            self.assertEqual(await tool.rpc(nid, cap, "wake", {}), {"ok": True})                  # 亮著：什麼都不做
            await tool.rpc(nid, cap, "off", {})
            self.assertEqual(await tool.rpc(nid, cap, "wake", {}), {"ok": True})
            await self.settle(hub)
            self.assertEqual([s["why"] for s in states(hub.trace)], ["boot", "off", "app"])
            await n.touch("tap", 50, 50)
            await self.settle(hub)
            self.assertEqual(touches(hub.trace), [{"kind": "tap", "x": 50, "y": 50}])             # 已經亮著：接觸照常
        run(self.with_node(body))

    def test_idle_turns_the_screen_off_by_itself_and_bad_seconds_are_refused(self):
        async def body(hub, n, tool, nid, cap):
            for bad in (-1, 86401):
                r = await tool.rpc(nid, cap, "idle", {"seconds": bad})
                self.assertFalse(r["ok"], bad)
                self.assertIn("bad_seconds", r["error"])
            self.assertEqual(await tool.rpc(nid, cap, "idle", {"seconds": 1}), {"ok": True})
            await n.touch("tap", 5, 5)                                      # 亮著的接觸照常報
            await self.settle(hub)
            self.assertEqual(len(touches(hub.trace)), 1)
            time.sleep(1.3)
            await n.touch("tap", 6, 6)                                      # 閒置到時：這一下先被檢查到「已經關了」，所以是第一下，吃掉
            await self.settle(hub)
            self.assertEqual([s["why"] for s in states(hub.trace)], ["boot", "idle", "touch"])
            self.assertEqual(len(touches(hub.trace)), 1)
        run(self.with_node(body))

    def test_idle_zero_never_turns_it_off(self):
        async def body(hub, n, tool, nid, cap):
            self.assertEqual(await tool.rpc(nid, cap, "idle", {"seconds": 0}), {"ok": True})
            time.sleep(1.2)
            await n.touch("tap", 5, 5)
            await self.settle(hub)
            self.assertEqual(len(touches(hub.trace)), 1)
            self.assertEqual([s["why"] for s in states(hub.trace)], ["boot"])
        run(self.with_node(body))


class FirmwareScreen(unittest.TestCase):
    """真機韌體在主機上跑不了：亮滅的事實用原始碼守衛釘住（舊的「present 會把螢幕點亮」「node.sleep.hold(1) 假裝關屏」會讓這幾條失敗）。"""

    def setUp(self):
        self.disp = strip_comments((BOARD / "board_display.cpp").read_text(encoding="utf-8"))
        self.hpp = strip_comments((BOARD / "include" / "board_display.hpp").read_text(encoding="utf-8"))
        self.app = strip_comments((LCD / "main" / "app_main.cpp").read_text(encoding="utf-8"))
        self.core = strip_comments((ROOT / "firmware" / "node_core" / "node_core.c").read_text(encoding="utf-8"))

    def test_screen_why_has_the_same_order_as_the_contract_enum(self):
        m = re.search(r"enum class ScreenWhy : int \{([^}]*)\}", self.hpp)
        names = [re.match(r"\s*(\w+)\s*=\s*(\d+)", x).groups() for x in m.group(1).split(",") if x.strip()]
        self.assertEqual([(n.lower(), int(i)) for n, i in names], [(w, i) for i, w in enumerate(load()["enums"]["ScreenWhy"])])

    def test_a_present_never_turns_a_dark_screen_on_and_does_not_count_as_activity(self):
        body = self.disp[self.disp.index("bool display_present_indexed"):]
        self.assertNotIn("display_on(", body)
        self.assertNotIn("display_mark_activity(", body)

    def test_off_and_on_record_a_state_and_idle_is_a_setting(self):
        self.assertRegex(self.disp, r"void display_on\(ScreenWhy why\)")
        self.assertRegex(self.disp, r"void display_off\(ScreenWhy why\)")
        self.assertGreaterEqual(self.disp.count("note_state("), 3)                               # 定義＋亮＋滅
        self.assertIn("display_off(ScreenWhy::Idle)", self.disp)
        self.assertRegex(self.hpp, r"kIdleTimeoutMs = 60000;")                                   # 沒設過是 60 秒
        self.assertRegex(self.disp, r"g_idle_ms != 0 &&")                                        # 0＝不自動關
        self.assertIn("bool display_state_poll(bool *on, ScreenWhy *why)", self.hpp)
        i = self.disp.index("void display_off(ScreenWhy why)")
        body = self.disp[i:self.disp.index("bool display_is_on()")]
        self.assertLess(body.index("backlight_off()"), body.index("esp_lcd_panel_disp_on_off(g_panel, false)"))   # 先關背光再 DISPOFF

    def test_the_hooks_are_wired_and_node_core_only_knows_the_hooks(self):
        for hook in ("screen_off", "screen_idle", "screen_poll", "screen_wake"):
            self.assertRegex(self.app, r"plat\.%s\s*=\s*p_%s;" % (hook, hook))
        self.assertRegex(self.app, r"int p_screen_off\(void \*\)")
        self.assertRegex(self.app, r"int p_screen_wake\(void \*\)")
        self.assertIn("board::display_on(board::ScreenWhy::App)", self.app)
        self.assertRegex(self.app, r"display_set_idle\(")
        self.assertRegex(self.app, r"display_state_poll\(")
        self.assertNotRegex(self.app, r"(?i)ledc|GPIO_NUM_42|kBacklightPinGpio")  # app_main 不碰背光的腳位與 LEDC
        for fn in ("rpc_backlight_off", "rpc_backlight_wake", "rpc_backlight_idle", "publish_screen_state"):
            self.assertIn(fn, self.core)
        self.assertNotRegex(self.core, r"display_(on|off)\(|board::")

    def test_the_wake_gate_reads_the_same_state_the_off_method_writes(self):
        """「關屏後第一下只喚醒」讀 display_is_on()；off、閒置、碰一下全走 display_on／display_off，沒有第二份狀態。"""
        self.assertEqual(len(re.findall(r"\bg_on\s*=", self.disp)), 3)           # 初值＋亮＋滅
        self.assertIn("board::display_is_on()", self.app)
        self.assertIn("board::display_off(board::ScreenWhy::Off)", self.app)


class FirmwareSource(unittest.TestCase):
    """韌體在主機上跑不了，PWM 的事實用原始碼守衛釘住。舊的「背光只有開關」會讓這幾條失敗。"""

    def setUp(self):
        self.cpp_raw = (BOARD / "board_backlight.cpp").read_text(encoding="utf-8")
        self.cpp = strip_comments(self.cpp_raw)
        self.hpp_raw = (BOARD / "include" / "board_backlight.hpp").read_text(encoding="utf-8")
        self.hpp = strip_comments(self.hpp_raw)

    def test_backlight_uses_ledc_on_gpio42_active_low(self):
        self.assertIn("ledc_timer_config", self.cpp)
        self.assertIn("ledc_channel_config", self.cpp)
        self.assertRegex(self.cpp, r"timer\.freq_hz\s*=\s*kPwmHz")
        self.assertRegex(self.hpp + self.cpp, r"kPwmHz\s*=\s*50\s*\*\s*1000")                  # 50 kHz
        self.assertRegex(self.cpp, r"timer\.duty_resolution\s*=\s*LEDC_TIMER_8_BIT")                # 8 bit
        self.assertRegex(self.cpp, r"ch\.gpio_num\s*=\s*kBacklightPinGpio")                      # GPIO42
        self.assertRegex(self.hpp, r"kBacklightPinGpio = GPIO_NUM_42;")
        self.assertRegex(self.hpp, r"255 - \(l \* 255 \+ 50\) / 100")                           # 低電位有效：duty = 255 - round(level*255/100)
        self.assertIn("backlight_duty(", self.cpp)
        self.assertNotRegex(self.cpp, r"hpoint\s*=\s*[1-9]")
        self.assertIn("esp_driver_ledc", (BOARD / "CMakeLists.txt").read_text())

    def test_source_comments_cite_the_v2_official_repo_file_and_symbol(self):
        for raw in (self.cpp_raw, self.hpp_raw):
            self.assertIn("[V2] waveshareteam/ESP32-S3-Touch-LCD-3.49-V2@1c157e6 ESP-IDF/09_LVGL_V8_Test lcd_bl_pwm_bsp.c", raw)
        self.assertIn("lcd_bl_pwm_bsp_init", self.cpp_raw)
        self.assertIn("setUpduty", self.cpp_raw)
        self.assertIn("EXAMPLE_PIN_NUM_BK_LIGHT", self.hpp_raw)

    def test_board_floor_matches_the_toml_min_level(self):
        import tomllib
        b = tomllib.loads((ROOT / "boards" / (TOUCH349 + ".toml")).read_text(encoding="utf-8"))
        want = [c["spec"]["min_level"] for c in b["capability"] if c["kind"] == "display.backlight"][0]
        self.assertEqual(int(re.search(r"kLevelMin = (\d+);", self.hpp).group(1)), want)
        self.assertEqual(int(re.search(r"kLevelMax = (\d+);", self.hpp).group(1)), 100)

    def test_the_duty_formula_gives_the_values_the_brief_pins(self):
        """duty = 255 - round(level*255/100)：和 backlight_duty 同一個式子，在 Python 重算一遍當範例值。"""
        def duty(level):
            return 255 - (level * 255 + 50) // 100
        self.assertEqual([duty(l) for l in (100, 50, 5)], [0, 127, 242])
        self.assertEqual(len({duty(l) for l in range(5, 101)}), 96)       # 5–100 每一級的 duty 都不同

    def test_gpio42_is_still_held_low_first_then_handed_to_ledc(self):
        i = self.cpp.index("bool backlight_init()")
        body = self.cpp[i:self.cpp.index("\nbool backlight_on()")]
        self.assertLess(body.index("gpio_set_level(kBacklightPinGpio, 0)"), body.index("ledc_timer_config"))
        self.assertLess(body.index("ledc_timer_config"), body.index("ledc_channel_config"))
        self.assertNotIn("gpio_set_level(kBacklightPinGpio, 1)", self.cpp)

    def test_bl_en_still_does_on_off_and_level_is_kept_in_rtc_memory(self):
        self.assertIn("expander_set(kExioBlEn, true)", self.cpp)
        self.assertIn("expander_set(kExioBlEn, false)", self.cpp)
        self.assertRegex(self.cpp, r"RTC_DATA_ATTR\s+(static\s+)?int\s+\w*level")             # 深睡醒來沿用

    def test_hooks_are_wired_in_app_main_without_touching_ledc_or_gpio42(self):
        app = strip_comments((LCD / "main" / "app_main.cpp").read_text(encoding="utf-8"))
        self.assertRegex(app, r"plat\.backlight_set\s*=\s*p_backlight_set;")
        self.assertRegex(app, r"plat\.backlight_get\s*=\s*p_backlight_get;")
        self.assertIn("board::backlight_set_level(", app)
        self.assertNotRegex(app, r"(?i)ledc|GPIO_NUM_42|kBacklightPinGpio")


if __name__ == "__main__":
    unittest.main()
