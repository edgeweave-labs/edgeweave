"""Metalio E-Ink 4 的板子層守衛（SPEC-METALIO §2、計畫 2026-11-23-metalio-wave1.md）。

韌體在主機上跑不了，所以：
- 板子資料（boards/metalio-e-ink4.toml）的腳位、位址、虛擬鍵座標、能力清單用「再打一次」的原文核對（SPEC_PINS 等），
  有人把腳位改錯、拿掉出處、換掉能力，這裡會失敗；
- 純函式（旋轉、觸控分類、電量）編成 build/libmetalio_logic.so 用 ctypes 驗（Task 2）；
- 初始化序列、開機順序、分區表、周邊缺席時不當機等用原始碼釘住（Task 2）。
"""
import re
import tomllib
import unittest
from pathlib import Path

from tests.support import ROOT

TOML = ROOT / "boards" / "metalio-e-ink4.toml"

# SPEC-METALIO §2（[CZ] config.h、README §7）的腳位表，在這裡獨立再打一次。
SPEC_PINS = {
    "EPD_MOSI": 8, "EPD_SCLK": 14, "EPD_CS": 45, "EPD_DC": 13, "EPD_RST": 18, "EPD_BUSY": 9,
    "I2C_SDA": 41, "I2C_SCL": 42, "TOUCH_INT": 1, "EXP_INT": 2,
    "SD_CLK": 38, "SD_CMD": 40, "SD_D0": 39, "SD_DAT3": 46,
    "BOOT": 0, "POWER": 3, "VIBE": 44,
    "MODEM_TX": 12, "MODEM_RX": 11, "MODEM_MRDY": 21, "MODEM_SRDY": 5,
}
EXPANDER = {"USB_MUX_SEL": "p0_0", "PA_SWITCH": "p0_1", "PA": "p0_4", "SCREEN_SOCKET_PWR": "p0_5",
            "MAIN_PWR": "p0_6", "VOL_DOWN": "p0_7", "VOL_UP": "p1_0", "TOUCH_RST": "p1_1",
            "PWR_KEY_PULSE": "p1_3", "ACCEL_INT": "p1_4"}
I2C_ADDR = {"tca9555": 0x20, "cst816s": 0x15, "pcf8563": 0x51, "bq27220": 0x55, "cx25601n": 0x6B, "sc7a20h": 0x19}
# 腳名 → toml 裡的位置（段、鍵）
PIN_PATH = {
    "EPD_MOSI": ("epd", "mosi"), "EPD_SCLK": ("epd", "sclk"), "EPD_CS": ("epd", "cs"), "EPD_DC": ("epd", "dc"),
    "EPD_RST": ("epd", "rst"), "EPD_BUSY": ("epd", "busy"),
    "I2C_SDA": ("i2c", "sda"), "I2C_SCL": ("i2c", "scl"), "TOUCH_INT": ("touch", "int"), "EXP_INT": ("expander", "int_gpio"),
    "SD_CLK": ("sd", "clk"), "SD_CMD": ("sd", "cmd"), "SD_D0": ("sd", "d0"), "SD_DAT3": ("sd", "dat3"),
    "BOOT": ("misc", "boot"), "POWER": ("misc", "power"), "VIBE": ("misc", "vibe"),
    "MODEM_TX": ("modem", "tx"), "MODEM_RX": ("modem", "rx"), "MODEM_MRDY": ("modem", "mrdy"), "MODEM_SRDY": ("modem", "srdy"),
}
EXPANDER_KEY = {"USB_MUX_SEL": "usb_mux_sel", "PA_SWITCH": "pa_switch", "PA": "pa", "SCREEN_SOCKET_PWR": "screen_socket_pwr",
                "MAIN_PWR": "main_pwr", "VOL_DOWN": "vol_down", "VOL_UP": "vol_up", "TOUCH_RST": "touch_rst",
                "PWR_KEY_PULSE": "pwr_key_pulse", "ACCEL_INT": "accel_int"}


def toml_board():
    return tomllib.loads(TOML.read_text(encoding="utf-8"))


class BoardData(unittest.TestCase):
    def test_every_pin_equals_the_spec_table(self):
        b = toml_board()
        for name, gpio in SPEC_PINS.items():
            sec, key = PIN_PATH[name]
            with self.subTest(pin=name):
                self.assertEqual(b["pins"][sec][key], gpio)

    def test_the_expander_pins_use_the_p_port_bit_names(self):
        b = toml_board()
        for name, want in EXPANDER.items():
            with self.subTest(pin=name):
                self.assertEqual(b["pins"]["expander"][EXPANDER_KEY[name]], want)
        self.assertEqual(len(EXPANDER), len(EXPANDER_KEY))

    def test_i2c_addresses(self):
        self.assertEqual(toml_board()["pins"]["i2c"]["addr"], I2C_ADDR)

    def test_virtual_keys_are_outside_the_panel_at_y_900(self):
        v = toml_board()["pins"]["vkeys"]
        self.assertEqual((v["y"], v["home_x"], v["next_x"], v["prev_x"]), (900, 80, 240, 400))

    def test_every_pin_key_names_its_source_in_an_inline_comment(self):
        """每個 [pins.*] 的鍵都要在同一行的註解寫出處（[CZ …] 或 [DEV …]）：沒有出處的腳位等於沒有。"""
        section = None
        seen = 0
        for n, line in enumerate(TOML.read_text(encoding="utf-8").splitlines(), 1):
            m = re.match(r"\s*\[([^\]]+)\]\s*(#.*)?$", line)
            if m and not line.lstrip().startswith("[["):
                section = m.group(1)
                continue
            if line.lstrip().startswith("[["):
                section = None
                continue
            k = re.match(r"\s*([A-Za-z0-9_]+)\s*=\s*(.*)$", line)
            if section is None or not section.startswith("pins.") or not k:
                continue
            seen += 1
            comment = k.group(2).split("#", 1)[1] if "#" in k.group(2) else ""
            self.assertTrue("[CZ" in comment or "[DEV" in comment, "第 %d 行 %s.%s 沒有出處註解（[CZ …]／[DEV …]）" % (n, section, k.group(1)))
        self.assertGreater(seen, 40)

    def test_capabilities_match_the_interfaces_of_the_plan(self):
        caps = {c["id"]: c for c in toml_board()["capability"]}
        self.assertEqual(
            [(c["id"], c["kind"]) for c in toml_board()["capability"]],
            [("screen", "display.scene"), ("touch", "input.touch"),
             ("home", "input.button"), ("prev", "input.button"), ("next", "input.button"),
             ("vol_up", "input.button"), ("vol_down", "input.button"), ("side", "input.button"),
             ("battery", "sense.battery"), ("sleep", "node.sleep"), ("fw", "sys.firmware"), ("log", "sys.log")])
        s = caps["screen"]["spec"]
        self.assertEqual((s["width"], s["height"]), (480, 800))
        self.assertEqual(s["palette"], ["white", "black"])
        self.assertIs(s["sleepy"], False)
        self.assertGreater(s["partial_max"], 0)
        self.assertEqual((caps["touch"]["spec"]["width"], caps["touch"]["spec"]["height"]), (480, 800))
        self.assertNotIn("power", caps)                                  # POWER 是系統保留，不宣告成按鍵

    def test_the_board_is_a_complete_board_for_the_simulator_and_the_firmware_generator(self):
        from sim.node import SimNode
        n = SimNode(str(TOML), "x", "t")
        self.assertTrue(n.caps)


if __name__ == "__main__":
    unittest.main()
