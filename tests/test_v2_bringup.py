"""2026-11-19 觸控條黑屏：面板 bring-up 改成照 V2 官方出貨韌體（waveshareteam/ESP32-S3-Touch-LCD-3.49-V2 的 ESP-IDF/11_FactoryProgram）
與 owner 在這塊板子上實測過的 edgeweave-labs/esp32-s3-touch-lcd-3.49。之前的版本拿 V1 的接法（重置 GPIO21、背光 GPIO8 PWM），
再加一個從沒被證實過的 QSPI 讀回診斷。韌體在主機上跑不了，這些用原始碼守衛釘住；舊程式碼每一條重點都會失敗：

  - 面板重置走 TCA9554 EXIO5，面板物件建好之後、esp_lcd_panel_init 之前，高 30 → 低 250 → 高 30 ms，不呼叫 esp_lcd_panel_reset
  - GPIO42 在 display_init 最開頭先拉低（最亮），再交給 LEDC PWM 調光（2026-11-21 起；原本寫「沒有 LEDC／PWM」，已撤回，守衛在 test_backlight_contract.py）；GPIO8、GPIO21 不當背光或重置
  - TCA9554 開機輸出遮罩只有 BL_EN＋LCD_RST，TOUCH_INT 輸入，不驅動 NS_MODE；SYS_EN 在擴充器就緒後立刻拉高
  - 只送 0x11／0x29、use_qspi_interface、RGB 順序、位元組交換、全寬 64 行一條由上而下送
  - 面板讀回診斷與 after-gpio21-reset 階段已移除
  - 腳位數值和 boards/*.toml 一致，toml 不再有 V1 的 rst=21／backlight_pwm=8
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
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def code_of(path):
    return strip_comments(Path(path).read_text(encoding="utf-8"))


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


def all_board_code():
    out = {}
    for p in sorted(list(BOARD.glob("*.cpp")) + list((BOARD / "include").glob("*"))) + [LCD / "main" / "app_main.cpp"]:
        out[p.name] = code_of(p)
    return out


def toml_board():
    return tomllib.loads(TOML.read_text(encoding="utf-8"))


class Base(unittest.TestCase):
    def setUp(self):
        self.disp = code_of(BOARD / "board_display.cpp")
        self.app = code_of(LCD / "main" / "app_main.cpp")
        self.exp = code_of(BOARD / "board_expander.cpp")
        self.exp_h = code_of(BOARD / "include" / "board_expander.hpp")
        self.bl = code_of(BOARD / "board_backlight.cpp")
        self.bl_h = code_of(BOARD / "include" / "board_backlight.hpp")
        self.i2c = code_of(BOARD / "board_i2c.cpp")
        self.i2c_h = code_of(BOARD / "include" / "board_i2c.hpp")
        self.touch = code_of(BOARD / "board_touch.cpp")


class PinsMatchTheV2Table(Base):
    def test_display_pins_match_toml(self):
        lcd = toml_board()["pins"]["lcd"]
        got = {k: int(v) for k, v in re.findall(r"constexpr gpio_num_t k(Cs|Sck|D0|D1|D2|D3) = GPIO_NUM_(\d+);", self.disp)
               for k, v in [(k.lower(), v)]}
        self.assertEqual(got, {"cs": lcd["cs"], "sck": lcd["sck"], "d0": lcd["d0"], "d1": lcd["d1"], "d2": lcd["d2"], "d3": lcd["d3"]})
        self.assertEqual((lcd["cs"], lcd["sck"], lcd["d0"], lcd["d1"], lcd["d2"], lcd["d3"]), (9, 10, 11, 12, 13, 14))   # V2 user_config.h

    def test_expander_bits_match_toml(self):
        exp = toml_board()["pins"]["expander"]
        for name, key in (("TouchInt", "touch_int"), ("BlEn", "bl_en"), ("LcdRst", "lcd_rst"), ("SysEn", "sys_en")):
            self.assertEqual(int(re.search(r"kExio%s = (\d+);" % name, self.exp_h).group(1)), exp[key], name)
        self.assertEqual((exp["touch_int"], exp["bl_en"], exp["lcd_rst"], exp["sys_en"], exp["ns_mode"]), (0, 1, 5, 6, 7))
        lcd = toml_board()["pins"]["lcd"]
        self.assertEqual((lcd["rst_exio"], lcd["bl_en_exio"]), (exp["lcd_rst"], exp["bl_en"]))

    def test_backlight_idle_gpio_and_system_bus_match_toml(self):
        b = toml_board()["pins"]
        self.assertEqual(int(re.search(r"kBacklightPinGpio = GPIO_NUM_(\d+);", self.bl_h).group(1)), b["lcd"]["backlight_idle_gpio"])
        self.assertEqual(b["lcd"]["backlight_idle_gpio"], 42)
        self.assertEqual(int(re.search(r"kSysSda = (\d+);", self.i2c_h).group(1)), b["i2c_shared"]["sda"])
        self.assertEqual(int(re.search(r"kSysScl = (\d+);", self.i2c_h).group(1)), b["i2c_shared"]["scl"])
        self.assertEqual((b["i2c_shared"]["sda"], b["i2c_shared"]["scl"]), (47, 48))

    def test_toml_has_no_v1_wiring(self):
        b = toml_board()["pins"]
        self.assertNotIn("rst", b["lcd"])                      # V1 的 RST＝GPIO21
        self.assertNotIn("backlight_pwm", b["lcd"])            # V1 的 LCD_BL＝GPIO8
        self.assertNotEqual(b["lcd"].get("te"), 8)
        self.assertEqual(b["lcd"]["te"], 21)                   # V2：GPIO21 是 TE
        self.assertEqual(b["expander"]["int_gpio"], 8)         # V2：GPIO8 是 TCA9554 的中斷腳

    def test_toml_names_the_v2_sources_and_version(self):
        text = TOML.read_text(encoding="utf-8")
        for needle in ("[V2]", "[B]", "waveshareteam/ESP32-S3-Touch-LCD-3.49-V2", "11_FactoryProgram", "user_config.h",
                       "edgeweave-labs/esp32-s3-touch-lcd-3.49", "V2"):
            self.assertIn(needle, text)
        for tag in ("[pins.lcd]", "[pins.touch]", "[pins.i2c_shared]", "[pins.expander]"):
            seg = text[text.index(tag):]
            seg = seg[:seg.index("\n\n")] if "\n\n" in seg else seg
            self.assertIn("[V2]", seg, tag + " 沒寫 V2 出處")

    def test_no_gpio8_or_gpio21_anywhere_in_the_firmware(self):
        for name, code in all_board_code().items():
            self.assertNotRegex(code, r"GPIO_NUM_(8|21)\b", name)
            self.assertNotRegex(code, r"\bk(Rst|Backlight)Gpio\b", name)


class PanelReset(Base):
    def test_reset_goes_through_exio5_with_the_vendor_timing(self):
        body = func_body(self.disp, "bool reset_panel()")
        consts = {k: int(v) for k, v in re.findall(r"constexpr uint32_t (k\w+) = (\d+);", self.disp)}
        ops = []
        for level, delay in re.findall(r"expander_set\(kExioLcdRst, (true|false)\)|vTaskDelay\(pdMS_TO_TICKS\((\w+)\)\)", body):
            ops.append(("level", level == "true") if level else ("delay", consts[delay]))
        self.assertEqual(ops, [("level", True), ("delay", 30), ("level", False), ("delay", 250), ("level", True), ("delay", 30)])
        self.assertNotRegex(body, r"gpio_set_level|gpio_config")                 # 不再用 GPIO 重置
        self.assertEqual(int(re.search(r"kExioLcdRst = (\d+);", self.exp_h).group(1)), 5)

    def test_reset_is_after_panel_object_and_before_panel_init(self):
        init = func_body(self.disp, "bool display_init()")
        order = [init.index(s) for s in ("make_panel(on_strip_done, &g_panel)", "reset_panel()", "esp_lcd_panel_init(g_panel)",
                                         "clear_to_black()", "display_on(ScreenWhy::Boot)")]
        self.assertEqual(order, sorted(order))

    def test_no_software_reset_and_reset_gpio_is_nc(self):
        self.assertNotIn("esp_lcd_panel_reset(", self.disp)
        self.assertNotIn("after-swreset", self.disp)
        self.assertIn("panel_cfg.reset_gpio_num = GPIO_NUM_NC;", self.disp)

    def test_display_init_does_nothing_without_the_expander(self):
        init = func_body(self.disp, "bool display_init()")
        self.assertIn("expander_ready()", init)
        self.assertLess(init.index("expander_ready()"), init.index("spi_bus_initialize"))


class PanelConfig(Base):
    def test_only_sleep_out_and_display_on(self):
        cmds = re.findall(r"\{(0x[0-9A-Fa-f]+), kNoParam, 0, (\d+)\}", self.disp)
        self.assertEqual(cmds, [("0x11", "100"), ("0x29", "100")])
        self.assertIn("vendor.init_cmds = kInitCmds;", self.disp)

    def test_qspi_rgb_order_and_byte_swap(self):
        self.assertIn("vendor.flags.use_qspi_interface = 1;", self.disp)
        self.assertIn("LCD_RGB_ELEMENT_ORDER_RGB", self.disp)
        self.assertNotIn("LCD_RGB_ELEMENT_ORDER_BGR", self.disp)
        self.assertIn("AXS15231B_PANEL_IO_QSPI_CONFIG(kCs, on_done, nullptr)", self.disp)
        self.assertIn("(v << 8) | (v >> 8)", func_body(self.disp, "uint16_t rgb565("))          # RGB565 位元組交換
        self.assertIn("pclk_hz = kPclkHz", self.disp)
        self.assertEqual(re.search(r"kPclkHz = (\d+) \* 1000 \* 1000;", self.disp).group(1), "40")

    def test_full_width_64_row_bands_top_to_bottom_through_internal_dma(self):
        rows = int(re.search(r"kStripRows = (\d+);", self.disp).group(1))
        self.assertEqual(rows, 64)                                                    # 官方 LVGL_DMA_BUFF_LEN＝172*64*2
        self.assertEqual(640 % rows, 0)
        self.assertIn("MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL", self.disp)
        draws = re.findall(r"esp_lcd_panel_draw_bitmap\(g_panel, (\w+), (\w+), (\w+), ([\w +]+), ", self.disp)
        self.assertEqual(len(draws), 2)                                               # 清黑與 present，同一種送法
        for x0, y0, x1, y1 in draws:
            self.assertEqual((x0, y0, x1, y1), ("0", "r0", "kPanelW", "r0 + kStripRows"))   # 全寬、由上而下
        present = func_body(self.disp, "bool display_present_indexed(")
        self.assertIn("for (int r0 = 0; r0 < kPanelH && ok; r0 += kStripRows)", present)

    def test_no_panel_readback_and_no_obsolete_probe_stage(self):
        self.assertFalse((BOARD / "board_panel_read.cpp").exists())
        self.assertFalse((BOARD / "include" / "panel_read_fmt.h").exists())
        self.assertFalse((BOARD / "include" / "board_panel_read.hpp").exists())
        self.assertNotIn("board_panel_read", (BOARD / "CMakeLists.txt").read_text())
        for name, code in all_board_code().items():
            for needle in ("panel_readback", "esp_lcd_panel_io_rx_param", "kReadPclkHz", "after-gpio21-reset"):
                self.assertNotIn(needle, code, name)


class Expander(Base):
    def test_output_mask_is_only_bl_en_and_lcd_rst(self):
        self.assertRegex(self.exp, r"output_mask = static_cast<uint32_t>\(BIT64\(kExioBlEn\) \| BIT64\(kExioLcdRst\)\);")
        dirs = re.findall(r"esp_io_expander_set_dir\(expander, (.*?), (IO_EXPANDER_\w+)\)", self.exp, re.S)
        self.assertEqual(dirs, [("static_cast<uint32_t>(BIT64(kExioTouchInt))", "IO_EXPANDER_INPUT"), ("output_mask", "IO_EXPANDER_OUTPUT")])
        init = func_body(self.exp, "bool expander_init()")
        for forbidden in ("kExioSysEn", "kExioNs", "BIT64(7)", "BIT64(6)"):
            self.assertNotIn(forbidden, init)

    def test_initial_levels_backlight_off_panel_out_of_reset(self):
        init = func_body(self.exp, "bool expander_init()")
        self.assertRegex(init, r"set_level\(expander, static_cast<uint32_t>\(BIT64\(kExioBlEn\)\), 0\)")
        self.assertRegex(init, r"set_level\(expander, static_cast<uint32_t>\(BIT64\(kExioLcdRst\)\), 1\)")

    def test_ns_mode_is_never_driven(self):
        for name, code in all_board_code().items():
            self.assertNotRegex(code, r"kExioNs|NS_MODE|BIT64\(7\)", name)

    def test_uses_the_component_manager_driver_on_address_0x20(self):
        self.assertIn("esp_io_expander_new_i2c_tca9554(bus, ESP_IO_EXPANDER_I2C_TCA9554_ADDRESS_000, &expander)", self.exp)
        self.assertIn("espressif/esp_io_expander_tca9554", (LCD / "main" / "idf_component.yml").read_text())
        self.assertIn("espressif__esp_io_expander_tca9554", (BOARD / "CMakeLists.txt").read_text())

    def test_system_bus_is_i2c0_on_47_48_with_pullups_and_glitch_7(self):
        body = func_body(self.i2c, "bool i2c_init()")
        for needle in ("sys.i2c_port = I2C_NUM_0;", "sys.sda_io_num = static_cast<gpio_num_t>(kSysSda);",
                       "sys.scl_io_num = static_cast<gpio_num_t>(kSysScl);", "sys.glitch_ignore_cnt = 7;",
                       "sys.flags.enable_internal_pullup = true;"):
            self.assertIn(needle, body)

    def test_touch_bus_is_the_second_controller_so_it_does_not_collide(self):
        self.assertIn("bus_cfg.i2c_port = I2C_NUM_1;", self.touch)
        self.assertNotIn("I2C_NUM_0", self.touch)
        self.assertIn("bus_cfg.glitch_ignore_cnt = 7;", self.touch)
        self.assertIn("bus_cfg.flags.enable_internal_pullup = true;", self.touch)
        self.assertRegex(self.touch, r"kI2cHz = 300 \* 1000;")

    def test_system_bus_scan_does_not_open_a_second_bus_on_47_48(self):
        scan_list = toml_board()["i2c_scan"]
        self.assertEqual({(e["sda"], e["scl"]) for e in scan_list}, {(17, 18), (18, 17)})
        body = func_body(self.i2c, "void i2c_scan_system()")
        self.assertNotIn("open_bus", body)
        self.assertNotIn("i2c_del_master_bus", body)


class BatteryLatch(Base):
    def test_sys_en_is_held_right_after_the_expander_before_anything_slow(self):
        app = func_body(self.app, 'extern "C" void app_main(void)')
        order = [app.index(s) for s in ("board::i2c_init()", "board::expander_init()", "board::expander_set_output(board::kExioSysEn)",
                                        "board::expander_set(board::kExioSysEn, true)", "nvs_flash_init()", "board::display_init()")]
        self.assertEqual(order, sorted(order))
        self.assertIn('"SYS_EN held"', app)
        self.assertEqual(self.app.count("kExioSysEn"), 2)                      # 只有這一處接手；沒有第二個地方碰它
        self.assertNotIn("kExioSysEn, false", self.app)                        # 沒有關機路徑


class BacklightSwitching(Base):
    """亮滅走 BL_EN；亮度走 GPIO42 的 LEDC（守衛在 test_backlight_contract.py）。這裡釘開機與亮滅的順序。"""

    def test_pwm_stays_inside_the_backlight_source_only(self):
        for name, code in all_board_code().items():
            if name in ("board_backlight.cpp", "board_backlight.hpp"):
                continue
            self.assertNotRegex(code, r"(?i)ledc", name)                       # LEDC 只在 board_backlight 一處
        self.assertIn("esp_driver_ledc", (BOARD / "CMakeLists.txt").read_text())

    def test_gpio42_is_pulled_low_once_at_the_very_start_of_display_init(self):
        body = func_body(self.bl, "bool backlight_init()")
        self.assertRegex(body, r"cfg\.mode = GPIO_MODE_OUTPUT;")
        self.assertRegex(body, r"cfg\.pull_down_en = GPIO_PULLDOWN_ENABLE;")
        self.assertRegex(body, r"cfg\.pull_up_en = GPIO_PULLUP_DISABLE;")
        self.assertIn("gpio_set_level(kBacklightPinGpio, 0);", body)
        self.assertNotIn("gpio_set_level(kBacklightPinGpio, 1)", self.bl)
        init = func_body(self.disp, "bool display_init()")
        self.assertTrue(init.lstrip().startswith("backlight_init();"))
        self.assertEqual(self.app.count("backlight_init("), 0)
        self.assertEqual(self.disp.count("backlight_init("), 1)

    def test_on_off_is_bl_en(self):
        self.assertIn("expander_set(kExioBlEn, true)", func_body(self.bl, "bool backlight_on()"))
        self.assertIn("expander_set(kExioBlEn, false)", func_body(self.bl, "bool backlight_off()"))

    def test_display_off_switches_bl_en_off_before_dispoff(self):
        body = func_body(self.disp, "void display_off(ScreenWhy why)")
        self.assertLess(body.index("backlight_off()"), body.index("esp_lcd_panel_disp_on_off(g_panel, false)"))

    def test_display_on_switches_bl_en_on_after_dispon(self):
        body = func_body(self.disp, "void display_on(ScreenWhy why)")
        self.assertLess(body.index("esp_lcd_panel_disp_on_off(g_panel, true)"), body.index("backlight_on()"))

    def test_backlight_only_comes_on_after_the_panel_is_fully_up(self):
        init = func_body(self.disp, "bool display_init()")
        self.assertNotIn("backlight_on()", init)                               # 只經過 display_on
        self.assertEqual(self.disp.count("backlight_on()"), 1)
        self.assertEqual(self.app.count("backlight_on("), 0)
        self.assertLess(init.index("esp_lcd_panel_init(g_panel)"), init.index("display_on(ScreenWhy::Boot)"))
        self.assertLess(init.index("clear_to_black()"), init.index("display_on(ScreenWhy::Boot)"))      # 面板內容清掉了才亮
        self.assertIn("memset(out, 0, kStripBytes)", func_body(self.disp, "static void fill_black("))
        self.assertIn('draw_strips("clear", fill_black)', func_body(self.disp, "static void clear_to_black()"))

    def test_deep_sleep_turns_bl_en_off_and_has_no_gpio_hold(self):
        sleep = func_body(self.app, "void p_sleep(")
        self.assertLess(sleep.index("board::display_off(board::ScreenWhy::Off)"), sleep.index("esp_deep_sleep_start()"))
        self.assertLess(sleep.index("board::backlight_off()"), sleep.index("esp_deep_sleep_start()"))
        for name, code in all_board_code().items():
            self.assertNotRegex(code, r"gpio_hold_en|gpio_hold_dis|gpio_deep_sleep_hold|backlight_hold_for_sleep", name)


class DriverPinAndDiagnostics(Base):
    """2026-11-19 面板驅動對齊 owner 的實測韌體（1.0.1）、開機測試圖、present 計數 log。"""

    def test_panel_driver_is_pinned_to_the_version_that_works_on_the_owners_firmware(self):
        yml = (LCD / "main" / "idf_component.yml").read_text()
        self.assertRegex(yml, r'espressif/esp_lcd_axs15231b:\s*"(==|~)1\.0\.1"')
        self.assertNotIn(">=2", yml)

    def test_touch_io_config_avoids_the_1_0_1_macro_that_does_not_compile(self):
        touch = code_of(BOARD / "board_touch.cpp")
        self.assertNotIn("_CONFIG_EX", touch)        # 1.0.1 的 _EX 巨集參數名＝欄位名，展開成 .kI2cHz 編不過
        self.assertIn("io_cfg.scl_speed_hz = kI2cHz;", touch)

    def test_boot_test_pattern_is_drawn_after_backlight_through_the_present_path(self):
        init = func_body(self.disp, "bool display_init()")
        self.assertLess(init.index("display_on(ScreenWhy::Boot)"), init.index('draw_strips("test pattern", fill_test_pattern)'))
        self.assertIn('"boot test pattern shown (R/G/B/W bands)"', Path(BOARD / "board_display.cpp").read_text())
        self.assertIn("vTaskDelay(pdMS_TO_TICKS(kTestPatternHoldMs))", init)
        self.assertEqual(int(re.search(r"kTestPatternHoldMs = (\d+);", self.disp).group(1)), 3000)
        # 同一個送法：全寬、y 從 0、64 行一條、整幀；清黑與測試圖共用 draw_strips
        body = func_body(self.disp, "static bool draw_strips(")
        self.assertIn("for (int r0 = 0; r0 < kPanelH; r0 += kStripRows)", body)
        self.assertIn("esp_lcd_panel_draw_bitmap(g_panel, 0, r0, kPanelW, r0 + kStripRows, g_strip[0])", body)
        pattern = func_body(self.disp, "static void fill_test_pattern(")
        for c in ("0xFF, 0x00, 0x00", "0x00, 0xFF, 0x00", "0x00, 0x00, 0xFF", "0xFF, 0xFF, 0xFF"):   # R／G／B／W，經 rgb565 位元組交換
            self.assertIn("rgb565(" + c + ")", pattern)
        self.assertEqual(int(re.search(r"kBandRows = kPanelH / (\d+);", self.disp).group(1)), 4)

    def test_present_logs_first_five_frames_then_at_most_once_a_minute(self):
        self.assertEqual(int(re.search(r"kPresentLogFirst = (\d+);", self.disp).group(1)), 5)
        self.assertIn("kPresentLogEveryUs = 60LL * 1000 * 1000", self.disp)
        body = func_body(self.disp, "bool display_present_indexed(")
        self.assertIn("present #%u ok (%u ms)", Path(BOARD / "board_display.cpp").read_text())
        self.assertIn("g_present_ok <= kPresentLogFirst || now_us - g_present_logged_us >= kPresentLogEveryUs", body)
        self.assertLess(body.index("if (!wait_idle())"), body.index("++g_present_ok"))   # 只在送完且成功才計數
        self.assertIn("if (ok) {", body)


SYSTEM_COLORS = ["key", "nav", "sub", "run_bg", "run_fg", "ok_bg", "ok_fg", "warn_bg", "warn_fg",
                 "err_bg", "err_fg", "danger_bg", "danger_fg"]


class SystemColors(Base):
    """touch bar v2 的系統色要三處一致：契約的色碼、板子 palette、面板驅動的 RGB565 色表（韌體不讀契約，要手動對齊）。"""

    def board_palette(self):
        return next(c["spec"]["palette"] for c in toml_board()["capability"] if c["kind"] == "display.scene")

    def test_lcd349_palette_has_system_colors(self):
        pal = self.board_palette()
        for name in SYSTEM_COLORS:
            self.assertIn(name, pal)
        self.assertEqual(pal[:7], ["white", "black", "red", "yellow", "green", "blue", "gray"])   # 舊七色與索引不變
        self.assertEqual(len(pal), len(set(pal)))
        self.assertLessEqual(len(pal), 32)                       # 韌體色表 kMaxPalette 的上限

    def test_other_boards_palettes_are_unchanged(self):
        seven = ["white", "black", "red", "yellow", "green", "blue", "gray"]
        c6 = tomllib.loads((ROOT / "boards" / "waveshare-esp32-c6-touch-lcd-1.83.toml").read_text(encoding="utf-8"))
        self.assertEqual(next(c["spec"]["palette"] for c in c6["capability"] if c["kind"] == "display.scene"), seven)

    def test_panel_color_table_matches_the_contract_for_every_palette_color(self):
        import contract
        colors = contract.load()["colors"]
        body = func_body(self.disp, "uint16_t color_of(")
        got = {n: (int(r, 16), int(g, 16), int(b, 16))
               for n, r, g, b in re.findall(r'"(\w+)"\)\) return rgb565\(0x([0-9A-Fa-f]{2}), 0x([0-9A-Fa-f]{2}), 0x([0-9A-Fa-f]{2})\)', body)}
        for name in self.board_palette():
            if name == "white":
                continue                                          # 預設值
            h = colors[name]
            self.assertEqual(got.get(name), (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)), name)

    def test_present_converts_every_palette_index_not_only_the_first_sixteen(self):
        body = func_body(self.disp, "bool display_present_indexed(")
        size = int(re.search(r"kMaxPalette = (\d+);", self.disp).group(1))
        self.assertGreaterEqual(size, len(self.board_palette()))
        self.assertEqual(size & (size - 1), 0)                    # 2 的次方：索引用遮罩防越界
        self.assertIn("uint16_t cmap[kMaxPalette]", body)
        self.assertIn("i < kMaxPalette", body)
        self.assertIn("& (kMaxPalette - 1)", body)
        self.assertNotIn("& 15", body)


if __name__ == "__main__":
    unittest.main()
