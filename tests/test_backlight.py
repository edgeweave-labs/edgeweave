"""背光的原始碼守衛已併進 tests/test_v2_bringup.py（BacklightIsOnOff、PinsMatchTheV2Table）。

2026-11-19 前這個檔案釘的是「GPIO8 低電位有效、LEDC PWM 50 kHz」。那是 V1 的接法、也是 aiken fork 與 V2 官方包裡沒被呼叫的
lcd_bl_pwm_bsp 的 0xff-x 極性，在 V2 上 GPIO8 是 TCA9554 的中斷腳（EXIO_INT），不是背光——已撤回（見 SOURCE.md）。
這裡留下的是會讓舊行為再回來就失敗的最小幾條。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
BOARD = LCD / "components" / "lcd_board"


def strip_comments(text):
    return "\n".join(l.split("//")[0] for l in text.splitlines())


class BacklightGuards(unittest.TestCase):
    def test_the_old_ledc_gpio8_backlight_is_gone(self):
        cpp = strip_comments((BOARD / "board_backlight.cpp").read_text())
        hpp = strip_comments((BOARD / "include" / "board_backlight.hpp").read_text())
        for code in (cpp, hpp):
            self.assertNotRegex(code, r"(?i)ledc|kBacklightDuty|set_duty|GPIO_NUM_8\b")
        self.assertNotIn("esp_driver_ledc", (BOARD / "CMakeLists.txt").read_text())

    def test_backlight_goes_through_the_expander_not_a_gpio(self):
        cpp = strip_comments((BOARD / "board_backlight.cpp").read_text())
        self.assertIn("expander_set(kExioBlEn, true)", cpp)
        self.assertIn("expander_set(kExioBlEn, false)", cpp)

    def test_display_on_off_drive_the_backlight(self):
        disp = strip_comments((BOARD / "board_display.cpp").read_text())
        off = disp[disp.index("void display_off()"):]
        self.assertLess(off.index("backlight_off()"), off.index("esp_lcd_panel_disp_on_off(g_panel, false)"))
        on = disp[disp.index("void display_on()"):]
        self.assertLess(on.index("esp_lcd_panel_disp_on_off(g_panel, true)"), on.index("backlight_on()"))


if __name__ == "__main__":
    unittest.main()
