"""觸控校準（input.touch 的 calibration_get／set／reset，lcd349 韌體 v0.1.10）：契約、轉換規則（Python 與 C 同一條）、
Python 模擬節點、C 節點（node_core，持久在 NVS／state-dir）、韌體原始碼守衛。app 的校準畫面測試在 tests/test_touch_bar.py。

轉換規則（sim/touchcal.py、firmware/node_core/touch_cal.h）：晶片原始座標 → （swap 交換 x、y）→ 夾進螢幕範圍 → （flip 鏡射）。
預設 {swap＝false、flip_x＝true、flip_y＝false} 就是 v0.1.9 的映射（sx＝639－原始 x、sy＝原始 y；2026-11-21 Hub trace 證實 x 沿 640 長邊）。
"""
import asyncio
import functools
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from contract import load
from hub import ids
from hub.client import Client, RpcError
from hub.hub import Hub
from sim import touchcal
from sim.node import SimNode
from tests.support import build
from tests.support_env import TOKEN
from tests.support_fw import FwNode
from tests.test_ble_followup import CompiledCase, strip_comments

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
HOST349 = "build/fw/edgeweave-node-host-349"
TOUCH349 = "waveshare-esp32-s3-touch-lcd-3.49"
W, H = 640, 172
NODE_CORE = ROOT / "firmware" / "node_core"


def run(coro, timeout=60):
    return asyncio.run(asyncio.wait_for(coro, timeout))


def asyncrun(fn):
    @functools.wraps(fn)
    def wrapper(self):
        run(fn(self))
    return wrapper


def flags_args(f):
    return {"swap": f["swap"], "flip_x": f["flip_x"], "flip_y": f["flip_y"]}


class Contract(unittest.TestCase):
    def test_the_three_methods_are_defined_once_on_the_touch_capability(self):
        cap = load()["capabilities"]["input.touch"]
        self.assertEqual(cap["permission"], "read")
        self.assertEqual(sorted(cap["methods"]), ["calibration_get", "calibration_reset", "calibration_set"])
        m = cap["methods"]
        self.assertEqual((m["calibration_get"]["args"], m["calibration_get"]["result"]),
                         ({}, {"swap": "bool", "flip_x": "bool", "flip_y": "bool", "stored": "bool"}))
        self.assertEqual((m["calibration_set"]["args"], m["calibration_set"]["result"]),
                         ({"swap": "bool", "flip_x": "bool", "flip_y": "bool"}, {"ok": "bool", "error": "text?"}))
        self.assertEqual((m["calibration_reset"]["args"], m["calibration_reset"]["result"]), ({}, {"ok": "bool", "error": "text?"}))
        self.assertEqual(cap["data"]["event"], {"type": "TouchEvent", "unit": ""})          # 觸控事件本身沒變：座標只是轉換過
        self.assertEqual(set(cap["data"]), {"event", "swipe"})                              # 多了 swipe（首頁面板的滑動，系統層判斷）

    def test_the_old_contract_version_still_holds_and_other_capabilities_are_untouched(self):
        import tomllib
        self.assertEqual(tomllib.loads((ROOT / "contract" / "capabilities.toml").read_text(encoding="utf-8"))["contract_version"], 0)
        c = load()
        for kind in ("display.backlight", "input.button", "sense.battery"):
            self.assertFalse([m for m in c["capabilities"][kind].get("methods", {}) if m.startswith("calibration")], kind)

    def test_method_names_are_plain_identifiers_so_apps_can_call_them(self):
        for m in load()["capabilities"]["input.touch"]["methods"]:
            self.assertRegex(m, r"^[a-z_]+$")


class Rule(unittest.TestCase):
    def test_the_default_is_the_v0_1_9_mapping(self):
        """v0.1.9：sx＝639－原始 x、sy＝原始 y（夾進範圍）。釘住的點和舊版 scene_from_touch_raw<0> 的測試表一樣。"""
        raw = [(0, 0), (639, 171), (0, 171), (639, 0), (310, 86), (587, 29), (610, 52), (700, 300), (-5, -5)]
        want = [(639, 0), (0, 171), (639, 171), (0, 0), (329, 86), (52, 29), (29, 52), (0, 171), (639, 0)]
        self.assertEqual([touchcal.apply(touchcal.DEFAULT, x, y, W, H) for x, y in raw], want)

    def test_eight_distinct_transforms_and_each_is_its_own_inverse_on_the_screen(self):
        fl = touchcal.all_flags()
        self.assertEqual(len({tuple(sorted(f.items())) for f in fl}), 8)
        for f in fl:
            for x in range(0, W, 13):
                for y in range(0, H, 7):
                    self.assertEqual(touchcal.apply(f, *touchcal.invert(f, x, y, W, H), W, H), (x, y), f)

    def test_apply_always_lands_inside_the_screen(self):
        for f in touchcal.all_flags():
            for raw in ((-9, -9), (9999, 9999), (0, 9999), (9999, 0)):
                x, y = touchcal.apply(f, *raw, W, H)
                self.assertTrue(0 <= x < W and 0 <= y < H, (f, raw, x, y))

    def test_a_bad_flag_set_is_not_valid(self):
        self.assertTrue(touchcal.valid(touchcal.DEFAULT))
        for bad in ({"swap": 1, "flip_x": True, "flip_y": False}, {"swap": True}, None, {"swap": True, "flip_x": True, "flip_y": False, "x": 1}):
            self.assertFalse(touchcal.valid(bad), bad)


class CHeader(CompiledCase):
    def test_c_and_python_agree_on_every_point_for_all_eight_transforms(self):
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "touch_cal.h"
            int main(void) {
              for (int m = 0; m < 8; ++m) {
                ew_tcal c; c.swap = (m >> 2) & 1; c.flip_x = (m >> 1) & 1; c.flip_y = m & 1;
                for (int rx = -4; rx <= 645; rx += 11)
                  for (int ry = -4; ry <= 180; ry += 9) {
                    int x, y, ix, iy;
                    ew_tcal_apply(&c, rx, ry, 640, 172, &x, &y);
                    ew_tcal_invert(&c, rx, ry, 640, 172, &ix, &iy);
                    printf("%d %d %d %d %d %d %d %d\\n", m, rx, ry, x, y, ix, iy, 0);
                  }
              }
              return 0;
            }
        """, ["-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(NODE_CORE)])
        rows = [tuple(int(v) for v in l.split()) for l in out.splitlines()]
        self.assertGreater(len(rows), 8 * 50 * 20)
        for m, rx, ry, x, y, ix, iy, _ in rows:
            f = {"swap": bool(m >> 2 & 1), "flip_x": bool(m >> 1 & 1), "flip_y": bool(m & 1)}
            self.assertEqual((x, y), touchcal.apply(f, rx, ry, W, H), (f, rx, ry))
            self.assertEqual((ix, iy), touchcal.invert(f, rx, ry, W, H), (f, rx, ry))

    def test_the_stored_format_round_trips_and_refuses_garbage(self):
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "touch_cal.h"
            int main(void) {
              for (int m = 0; m < 8; ++m) {
                ew_tcal c = { (m >> 2) & 1, (m >> 1) & 1, m & 1 }, d; uint8_t b[2];
                ew_tcal_pack(&c, b);
                int rc = ew_tcal_unpack(b, &d);
                printf("%d %d %d %d\\n", rc, d.swap, d.flip_x, d.flip_y);
              }
              uint8_t cleared[2] = {0, 0}, bad_ver[2] = {2, 1}, bad_bits[2] = {1, 8}; ew_tcal d;
              int r1 = ew_tcal_unpack(cleared, &d), r2 = ew_tcal_unpack(bad_ver, &d), r3 = ew_tcal_unpack(bad_bits, &d);
              printf("%d %d %d\\n", r1, r2, r3);
              return 0;
            }
        """, ["-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(NODE_CORE)])
        lines = out.splitlines()
        for m in range(8):
            self.assertEqual(lines[m].split(), ["0", str(m >> 2 & 1), str(m >> 1 & 1), str(m & 1)])
        self.assertEqual(lines[8].split(), ["-1", "-1", "-1"])


class SimNodeCalibration(unittest.TestCase):
    async def rig(self):
        hub = Hub(TOKEN)
        await hub.start()
        n = SimNode(TOUCH349, "bar", TOKEN)
        await n.connect("127.0.0.1", hub.port)
        tool = Client("tool", "cli", [], TOKEN)
        await tool.connect("127.0.0.1", hub.port)
        await tool.watch_directory()
        return hub, n, tool

    @staticmethod
    def touch_events(hub):
        return [e["value"] for e in hub.trace.events if e["ev"] == "publish" and e.get("cap") == "touch" and e.get("data") == "event"]

    @asyncrun
    async def test_the_board_declares_the_methods_and_the_default_is_unstored(self):
        hub, n, tool = await self.rig()
        try:
            nid = ids.node_id_for("bar")
            cap = [c for c in hub.directory.nodes[nid]["caps"] if c["kind"] == "input.touch"][0]
            self.assertTrue({"calibration_get", "calibration_set", "calibration_reset"} <= set(cap["methods"]))
            self.assertEqual(await tool.rpc(nid, "touch", "calibration_get", {}),
                             {"swap": False, "flip_x": True, "flip_y": False, "stored": False})
        finally:
            await tool.close()
            await n.close()
            await hub.stop()

    @asyncrun
    async def test_set_get_reset_and_the_hub_refuses_non_booleans(self):
        hub, n, tool = await self.rig()
        try:
            nid = ids.node_id_for("bar")
            self.assertEqual(await tool.rpc(nid, "touch", "calibration_set", {"swap": True, "flip_x": False, "flip_y": True}), {"ok": True})
            self.assertEqual(await tool.rpc(nid, "touch", "calibration_get", {}),
                             {"swap": True, "flip_x": False, "flip_y": True, "stored": True})
            for bad in ({"swap": 1, "flip_x": False, "flip_y": True}, {"swap": True, "flip_x": False}):
                with self.assertRaises(RpcError):
                    await tool.rpc(nid, "touch", "calibration_set", bad)
            self.assertEqual((await tool.rpc(nid, "touch", "calibration_get", {}))["swap"], True)        # 被拒絕的不改現值
            self.assertEqual(await tool.rpc(nid, "touch", "calibration_reset", {}), {"ok": True})
            self.assertEqual(await tool.rpc(nid, "touch", "calibration_get", {}),
                             {"swap": False, "flip_x": True, "flip_y": False, "stored": False})
        finally:
            await tool.close()
            await n.close()
            await hub.stop()

    @asyncrun
    async def test_events_are_the_hardware_through_the_stored_transform(self):
        """注入的是手指真的所在的位置；硬體的真正轉換（hw）和節點存的轉換（cal）一樣時 app 看到的就是那個位置，不一樣時就偏掉。"""
        hub, n, tool = await self.rig()
        try:
            nid = ids.node_id_for("bar")
            hw = {"swap": False, "flip_x": False, "flip_y": True}
            await tool.rpc(nid, "sim", "inject", {"cap": "touch", "value": {"hardware": hw}})
            await tool.rpc(nid, "sim", "inject", {"cap": "touch", "value": {"kind": "tap", "x": 100, "y": 30}})
            await asyncio.sleep(0.15)
            expect = touchcal.apply(touchcal.DEFAULT, *touchcal.invert(hw, 100, 30, W, H), W, H)
            self.assertEqual(self.touch_events(hub)[-1], {"kind": "tap", "x": expect[0], "y": expect[1]})
            self.assertNotEqual(expect, (100, 30))                                            # 沒校準：偏了
            await tool.rpc(nid, "touch", "calibration_set", flags_args(hw))
            await tool.rpc(nid, "sim", "inject", {"cap": "touch", "value": {"kind": "tap", "x": 100, "y": 30}})
            await asyncio.sleep(0.15)
            self.assertEqual(self.touch_events(hub)[-1], {"kind": "tap", "x": 100, "y": 30})   # 校準之後：對了
        finally:
            await tool.close()
            await n.close()
            await hub.stop()


class CNodeCalibration(unittest.TestCase):
    """C 節點（node_core，3.49 標頭）：預設、設定、持久（state-dir 重開還在）、八種轉換的座標和 Python 版逐點一樣、壞的請求被拒絕。"""

    async def start(self, hub, state_dir):
        n = FwNode("bar", hub.port, binary=str(build(HOST349)), state_dir=state_dir)
        await n.start()
        await n.wait_in_pool(hub)
        return n

    @staticmethod
    def touch_events(hub):
        return [e["value"] for e in hub.trace.events if e["ev"] == "publish" and e.get("cap") == "touch" and e.get("data") == "event"]

    async def tap_and_read(self, hub, n, x, y):
        before = len(self.touch_events(hub))
        await n.touch("tap", x, y)
        for _ in range(100):
            if len(self.touch_events(hub)) > before:
                break
            await asyncio.sleep(0.02)
        return self.touch_events(hub)[-1]

    def test_default_set_persist_reset_and_bad_requests(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            tool = Client("tool", "cli", [], TOKEN)
            state = tempfile.mkdtemp(prefix="edgeweave-cal-", dir="/var/tmp")
            self.addCleanup(shutil.rmtree, state, True)
            nid = ids.node_id_for("bar")
            n = None
            try:
                n = await self.start(hub, state)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                cap = [c for c in hub.directory.nodes[nid]["caps"] if c["kind"] == "input.touch"][0]
                self.assertEqual(sorted(cap["methods"]), ["calibration_get", "calibration_reset", "calibration_set"])
                self.assertEqual(await tool.rpc(nid, "touch", "calibration_get", {}),
                                 {"swap": False, "flip_x": True, "flip_y": False, "stored": False})
                self.assertEqual(await self.tap_and_read(hub, n, 44, 87), {"kind": "tap", "x": 44, "y": 87})     # 預設校準下，座標原樣
                self.assertEqual(await tool.rpc(nid, "touch", "calibration_set", {"swap": True, "flip_x": True, "flip_y": False}), {"ok": True})
                for bad in ({"swap": True}, {"swap": 1, "flip_x": True, "flip_y": False}):      # Hub 先擋掉不合契約的；節點自己也驗
                    with self.assertRaises(RpcError):
                        await tool.rpc(nid, "touch", "calibration_set", bad)
                self.assertEqual(await tool.rpc(nid, "touch", "calibration_get", {}),
                                 {"swap": True, "flip_x": True, "flip_y": False, "stored": True})
                await n.close()                                           # 重開機：state-dir 裡還在
                n = await self.start(hub, state)
                await asyncio.sleep(0.2)
                self.assertEqual(await tool.rpc(nid, "touch", "calibration_get", {}),
                                 {"swap": True, "flip_x": True, "flip_y": False, "stored": True})
                self.assertEqual(await tool.rpc(nid, "touch", "calibration_reset", {}), {"ok": True})
                self.assertEqual(await tool.rpc(nid, "touch", "calibration_get", {}),
                                 {"swap": False, "flip_x": True, "flip_y": False, "stored": False})
                await n.close()                                           # 清掉也是持久的
                n = await self.start(hub, state)
                await asyncio.sleep(0.2)
                self.assertFalse((await tool.rpc(nid, "touch", "calibration_get", {}))["stored"])
            finally:
                await tool.close()
                if n is not None:
                    await n.close()
                await hub.stop()
        run(go())

    def test_all_eight_transforms_give_the_same_coordinates_as_the_python_rule(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            tool = Client("tool", "cli", [], TOKEN)
            state = tempfile.mkdtemp(prefix="edgeweave-cal-", dir="/var/tmp")
            self.addCleanup(shutil.rmtree, state, True)
            nid = ids.node_id_for("bar")
            n = None
            try:
                n = await self.start(hub, state)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                for f in touchcal.all_flags():
                    self.assertEqual(await tool.rpc(nid, "touch", "calibration_set", flags_args(f)), {"ok": True})
                    for x, y in ((20, 20), (619, 20), (20, 151), (619, 151), (320, 86), (0, 0), (639, 171)):
                        got = await self.tap_and_read(hub, n, x, y)
                        raw = touchcal.invert(touchcal.DEFAULT, x, y, W, H)        # 主機版節點的「硬體」是板子的預設
                        want = touchcal.apply(f, *raw, W, H)
                        self.assertEqual((got["x"], got["y"]), want, (f, (x, y)))
            finally:
                await tool.close()
                if n is not None:
                    await n.close()
                await hub.stop()
        run(go(), 90)


class FirmwareSource(unittest.TestCase):
    """真機韌體在主機上跑不了：板子層只回報晶片原始座標、node_core 套用校準，用原始碼守衛釘住。"""

    def test_the_board_layer_reports_raw_coordinates_and_the_firmware_turns_calibration_on(self):
        touch = strip_comments((LCD / "components" / "lcd_board" / "board_touch.cpp").read_text(encoding="utf-8"))
        self.assertNotIn("scene_from_touch_raw", touch)
        self.assertNotIn("scene_from_panel", touch)
        self.assertIn("sx = g_last_x;", touch)
        raw = (LCD / "components" / "lcd_board" / "board_touch.cpp").read_text(encoding="utf-8")
        self.assertIn("contact raw x=%u y=%u", raw)                                      # 校準看不出問題時對照用
        rot = (LCD / "components" / "lcd_board" / "include" / "board_rotate.hpp").read_text(encoding="utf-8")
        self.assertNotIn("scene_from_touch_raw(", strip_comments(rot))                    # 映射只有 node_core 一份
        app = strip_comments((LCD / "main" / "app_main.cpp").read_text(encoding="utf-8"))
        self.assertIn("cfg.touch_calibration = 1;", app)

    def test_node_core_applies_the_calibration_before_publishing_and_stores_it_under_tcal(self):
        core = strip_comments((NODE_CORE / "node_core.c").read_text(encoding="utf-8"))
        self.assertIn("ew_tcal_apply(&n->tcal, (int)x, (int)y,", core)
        self.assertEqual(len(re.findall(r'store_put\(n->plat\.ctx, "tcal"', core)), 2)     # set 與 reset
        self.assertIn('store_get(n->plat.ctx, "tcal"', core)
        gen = (ROOT / "firmware" / "tools" / "gen_board.py").read_text(encoding="utf-8")
        self.assertIn('"input.touch": ["calibration_get", "calibration_set", "calibration_reset"]', gen)

    def test_the_default_in_the_header_is_the_old_board_mapping(self):
        h = (NODE_CORE / "touch_cal.h").read_text(encoding="utf-8")
        self.assertRegex(h, r"c\.swap = 0; c\.flip_x = 1; c\.flip_y = 0;")


if __name__ == "__main__":
    unittest.main()
