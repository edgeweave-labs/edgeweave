"""display.backlight（3.49 調光）：契約、Python 模擬節點、C 節點（node_core）、韌體原始碼守衛。

Touch Bar v2 的亮度鍵要真的調光。2026-11-21 重讀 V2 官方 repo 後確認：GPIO42（EXAMPLE_PIN_NUM_BK_LIGHT）上有 LEDC PWM
（50 kHz、8 bit、低電位有效），出貨韌體 11_FactoryProgram 的 user_app 就在用；舊說法「背光只有開和關」是只看了
11_FactoryProgram/main.cpp 的結論，已撤回（見 SOURCE.md）。
這裡的契約：level 5–100 的整數（0 不接受，關屏走既有的睡眠）；超出範圍是錯誤，不夾限。
"""
import asyncio
import re
import unittest
from pathlib import Path

from contract import load
from hub import ids
from hub.client import Client
from hub.hub import Hub
from sim.node import SimNode
from tests.support import build
from tests.support_aiq import TOKEN as FW_TOKEN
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
        self.assertEqual(sorted(decl[0]["methods"]), ["get", "set"])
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
