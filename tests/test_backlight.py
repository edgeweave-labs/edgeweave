"""背光的原始碼守衛。PWM／調光的事實與契約在 tests/test_backlight_contract.py，腳位與開機順序在 tests/test_v2_bringup.py（BacklightSwitching、PinsMatchTheV2Table）。

歷史（兩次撤回，原因寫在 SOURCE.md）：
  - 2026-11-19 前這個檔案釘的是「GPIO8 低電位有效、LEDC PWM 50 kHz」。那是 V1 的接法；V2 的 GPIO8 是 TCA9554 的中斷腳（EXIO_INT），不是背光。
  - 2026-11-19 的修正把「沒有 PWM」也釘死了，理由是官方 11_FactoryProgram/main.cpp 不呼叫 lcd_bl_pwm_bsp。2026-11-21 重讀 V2 官方 repo：
    GPIO42 就是 PWM 的腳（EXAMPLE_PIN_NUM_BK_LIGHT），出貨韌體的 user_app 元件有呼叫（lcd_bl_pwm_bsp_init、亮度滑桿 setUpduty），所以「沒有 PWM」撤回。
這裡留下的是不分這兩次、一直成立的最小幾條：PWM 的腳是 GPIO42 不是 GPIO8，亮滅走擴充器 BL_EN。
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
    def test_the_old_gpio8_backlight_is_gone(self):
        cpp = strip_comments((BOARD / "board_backlight.cpp").read_text())
        hpp = strip_comments((BOARD / "include" / "board_backlight.hpp").read_text())
        for code in (cpp, hpp):
            self.assertNotRegex(code, r"kBacklightDuty|GPIO_NUM_8\b|gpio_hold|rtc_gpio")      # V1 的接法：GPIO8、深睡 hold

    def test_the_pwm_pin_is_gpio42(self):
        hpp = strip_comments((BOARD / "include" / "board_backlight.hpp").read_text())
        self.assertRegex(hpp, r"kBacklightPinGpio = GPIO_NUM_42;")

    def test_on_off_goes_through_the_expander_not_the_pwm_pin(self):
        cpp = strip_comments((BOARD / "board_backlight.cpp").read_text())
        self.assertIn("expander_set(kExioBlEn, true)", cpp)
        self.assertIn("expander_set(kExioBlEn, false)", cpp)

    def test_display_on_off_drive_the_backlight(self):
        disp = strip_comments((BOARD / "board_display.cpp").read_text())
        off = disp[disp.index("void display_off(ScreenWhy why)"):]
        self.assertLess(off.index("backlight_off()"), off.index("esp_lcd_panel_disp_on_off(g_panel, false)"))
        on = disp[disp.index("void display_on(ScreenWhy why)"):]
        self.assertLess(on.index("esp_lcd_panel_disp_on_off(g_panel, true)"), on.index("backlight_on()"))


if __name__ == "__main__":
    unittest.main()
