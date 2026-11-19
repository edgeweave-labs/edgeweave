"""2026-11-19 真機：序列埠 log 說 5 小時前就 display off，面板卻一直亮著。
原因：display_off 只送 DISPOFF，背光（GPIO8、低電位有效的 LED 升壓）不歸它管，而 board_backlight 全是 no-op。
韌體在主機上跑不了，這幾條用原始碼守住（舊程式碼每一條都會失敗）。
"""
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
BOARD = LCD / "components" / "lcd_board"
TOML = ROOT / "boards" / "waveshare-esp32-s3-touch-lcd-3.49.toml"


def strip_comments(text):
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def func_body(code, signature):
    """取出 `signature {` 到對應大括號的內容。"""
    i = code.index(signature)
    j = code.index("{", i)
    depth = 0
    for k in range(j, len(code)):
        depth += code[k] == "{"
        depth -= code[k] == "}"
        if depth == 0:
            return code[j + 1:k]
    raise AssertionError("unbalanced braces after " + signature)


class BacklightGuards(unittest.TestCase):
    def setUp(self):
        self.hpp = strip_comments((BOARD / "include" / "board_backlight.hpp").read_text())
        cpp = BOARD / "board_backlight.cpp"
        self.assertTrue(cpp.exists(), "board_backlight.cpp 不存在：背光還是 no-op")
        self.cpp = strip_comments(cpp.read_text())
        self.display = strip_comments((BOARD / "board_display.cpp").read_text())
        self.app = strip_comments((LCD / "main" / "app_main.cpp").read_text())

    def test_display_off_turns_the_backlight_off_before_dispoff(self):
        body = func_body(self.display, "void display_off()")
        self.assertIn("backlight_off()", body)
        self.assertLess(body.index("backlight_off()"), body.index("esp_lcd_panel_disp_on_off(g_panel, false)"))

    def test_display_on_turns_the_backlight_on_after_dispon(self):
        body = func_body(self.display, "void display_on()")
        self.assertIn("backlight_on()", body)
        self.assertLess(body.index("esp_lcd_panel_disp_on_off(g_panel, true)"), body.index("backlight_on()"))

    def test_polarity_is_active_low(self):
        self.assertRegex(self.hpp, r"kBacklightDutyOn\s*=\s*0;")
        self.assertRegex(self.hpp, r"kBacklightDutyOff\s*=\s*255;")
        self.assertIn("set_duty(kBacklightDutyOff)", func_body(self.cpp, "void backlight_off()"))
        self.assertIn("set_duty(kBacklightDutyOn)", func_body(self.cpp, "void backlight_on()"))
        self.assertIn("ledc_set_duty", func_body(self.cpp, "void set_duty("))

    def test_init_starts_fully_on_so_boot_does_not_flash_black(self):
        body = func_body(self.cpp, "bool backlight_init()")
        self.assertRegex(body, r"ch\.duty\s*=\s*kBacklightDutyOn;")

    def test_ledc_matches_the_vendor_backlight_setup(self):
        for needle in ("LEDC_LOW_SPEED_MODE", "LEDC_TIMER_8_BIT", "LEDC_TIMER_3", "LEDC_CHANNEL_1", "50 * 1000", "LEDC_USE_RC_FAST_CLK"):
            self.assertIn(needle, self.cpp)

    def test_pin_is_the_toml_single_source_and_never_the_expander(self):
        pin = tomllib.loads(TOML.read_text(encoding="utf-8"))["pins"]["lcd"]["backlight_pwm"]
        self.assertEqual(int(re.search(r"kBacklightGpio = GPIO_NUM_(\d+);", self.hpp).group(1)), pin)
        self.assertNotRegex(self.cpp, r"GPIO_NUM_\d")        # 腳位只在標頭一份
        self.assertNotRegex(self.cpp, r"(?i)tca9554|i2c")    # EXIO1 一律不碰

    def test_deep_sleep_holds_gpio8_high(self):
        hold = func_body(self.cpp, "void backlight_hold_for_sleep()")
        self.assertIn("backlight_off()", hold)
        self.assertIn("ledc_stop(kMode, kChannel, 1)", hold)
        self.assertIn("gpio_hold_en(kBacklightGpio)", hold)
        self.assertIn("gpio_deep_sleep_hold_en()", hold)
        sleep = func_body(self.app, "void p_sleep(")
        self.assertIn("board::backlight_hold_for_sleep()", sleep)
        self.assertLess(sleep.index("board::backlight_hold_for_sleep()"), sleep.index("esp_deep_sleep_start()"))

    def test_wake_releases_the_hold_before_ledc_takes_over(self):
        body = func_body(self.cpp, "bool backlight_init()")
        self.assertIn("gpio_hold_dis(kBacklightGpio)", body)
        self.assertIn("gpio_deep_sleep_hold_dis()", body)
        self.assertLess(body.index("gpio_hold_dis(kBacklightGpio)"), body.index("ledc_channel_config("))

    def test_component_builds_the_file_and_requires_ledc(self):
        cm = (BOARD / "CMakeLists.txt").read_text()
        self.assertIn('"board_backlight.cpp"', cm)
        self.assertIn("esp_driver_ledc", cm)


if __name__ == "__main__":
    unittest.main()
