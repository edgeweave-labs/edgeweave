"""2026-11-19 觸控條真機第三輪：觸控 I2C 位址 0x3B 沒有任何裝置回 ACK，輪詢每 20 ms 失敗一次（15 秒 763 對錯誤 log）。
這一輪只做兩件事，各自釘測試（沒做之前這裡全部會失敗）：

1. 開機診斷：touch_init 之前把觸控匯流排（17/18）的兩個方向掃一遍（腳位只在 boards/*.toml 有一份，gen_board.py 產生清單），
   一行一組；面板重置前後逐階段探測 0x3B。系統匯流排（47/48）用常駐匯流排掃。診斷只讀、不寫任何裝置。
   （2026-11-19 後段：面板重置改走 TCA9554 EXIO5，見 tests/test_v2_bringup.py；after-gpio21-reset 階段與 47/48 的獨立掃描已拿掉。）
2. 錯誤降頻：讀失敗時間隔加倍到最多 5 秒、我們自己的 log 每分鐘最多一行並帶累計次數；成功就恢復。
"""
import re
import shutil
import subprocess
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path

from firmware.tools import gen_board

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
BOARD = LCD / "components" / "lcd_board"
TOML = ROOT / "boards" / "waveshare-esp32-s3-touch-lcd-3.49.toml"


def strip_comments(text):
    return "\n".join(l.split("//")[0] for l in text.splitlines())


class CompiledCase(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="ew-touchdiag-"))
        self.addCleanup(shutil.rmtree, self.d, True)

    def build_run(self, source, flags=()):
        src = self.d / "t.c"
        src.write_text(textwrap.dedent(source))
        exe = self.d / "t"
        r = subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I%s" % (BOARD / "include")] + list(flags) +
                           [str(src), "-o", str(exe)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout


class TouchBackoff(CompiledCase):
    def test_interval_doubles_to_the_cap_and_logs_once_a_minute(self):
        out = self.build_run("""
            #include <stdio.h>
            #include "touch_backoff.h"
            #define CHECK(expr, want) do { long got = (long)(expr); if (got != (long)(want)) { printf("FAIL line %d: %ld\\n", __LINE__, got); return 1; } } while (0)
            int main(void) {
              ew_touch_backoff s; ew_tb_init(&s);
              CHECK(ew_tb_due(&s, 0), 1);                       /* 沒失敗過：每次都讀 */
              uint32_t t = 1000; int logs = 0; uint32_t seen_max = 0;
              /* 連續失敗 5 分鐘，每次都在「該讀」的那一刻失敗 */
              uint32_t end = t + 300000u;
              while ((int32_t)(t - end) < 0) {
                CHECK(ew_tb_due(&s, t), 1);
                logs += ew_tb_fail(&s, t);
                if (s.interval_ms > seen_max) seen_max = s.interval_ms;
                CHECK(ew_tb_due(&s, t + s.interval_ms - 1), 0);  /* 間隔沒到：不准讀 */
                t += s.interval_ms;
              }
              CHECK(seen_max, EW_TOUCH_BACKOFF_MAX_MS);          /* 最多 5 秒 */
              CHECK(s.interval_ms, 5000);
              CHECK(logs >= 5 && logs <= 6, 1);                  /* 5 分鐘 → 第一次＋每分鐘一次，不是每次 */
              CHECK(s.fails > 50, 1);
              printf("%d %u\\n", logs, (unsigned)s.fails);
              return 0;
            }
        """)
        logs, fails = out.split()
        self.assertLessEqual(int(logs), 6)

    def test_doubling_sequence(self):
        out = self.build_run("""
            #include <stdio.h>
            #include "touch_backoff.h"
            int main(void) {
              ew_touch_backoff s; ew_tb_init(&s);
              for (int i = 0; i < 10; ++i) { ew_tb_fail(&s, 100000u * i); printf("%u ", (unsigned)s.interval_ms); }
              printf("\\n");
              return 0;
            }
        """)
        self.assertEqual(out.split(), ["40", "80", "160", "320", "640", "1280", "2560", "5000", "5000", "5000"])

    def test_first_failure_logs_then_quiet_then_a_minute_later_again(self):
        out = self.build_run("""
            #include <stdio.h>
            #include "touch_backoff.h"
            #define CHECK(expr, want) do { long got = (long)(expr); if (got != (long)(want)) { printf("FAIL line %d: %ld\\n", __LINE__, got); return 1; } } while (0)
            int main(void) {
              ew_touch_backoff s; ew_tb_init(&s);
              CHECK(ew_tb_fail(&s, 5000), 1);                                    /* 第一次一定印 */
              CHECK(ew_tb_fail(&s, 5040), 0);
              CHECK(ew_tb_fail(&s, 5000 + EW_TOUCH_LOG_EVERY_MS - 1), 0);
              CHECK(ew_tb_fail(&s, 5000 + EW_TOUCH_LOG_EVERY_MS), 1);            /* 滿一分鐘再印一行（帶累計次數 s.fails） */
              CHECK(s.fails, 4);
              return 0;
            }
        """)
        self.assertEqual(out, "")

    def test_success_restores_normal_polling_and_reports_the_streak(self):
        out = self.build_run("""
            #include <stdio.h>
            #include "touch_backoff.h"
            #define CHECK(expr, want) do { long got = (long)(expr); if (got != (long)(want)) { printf("FAIL line %d: %ld\\n", __LINE__, got); return 1; } } while (0)
            int main(void) {
              ew_touch_backoff s; ew_tb_init(&s);
              CHECK(ew_tb_ok(&s), 0);                         /* 本來就沒在失敗：不用印恢復 */
              ew_tb_fail(&s, 0); ew_tb_fail(&s, 40); ew_tb_fail(&s, 120);
              CHECK(s.interval_ms, 160);
              CHECK(ew_tb_ok(&s), 3);                         /* 這串失敗 3 次 */
              CHECK(s.interval_ms, 0);
              CHECK(ew_tb_due(&s, 121), 1);                   /* 立刻恢復每次都讀 */
              CHECK(ew_tb_fail(&s, 200), 1);                  /* 新的一串失敗：第一次又會印 */
              CHECK(s.interval_ms, EW_TOUCH_BACKOFF_FIRST_MS);
              return 0;
            }
        """)
        self.assertEqual(out, "")

    def test_millisecond_counter_wraparound(self):
        out = self.build_run("""
            #include <stdio.h>
            #include "touch_backoff.h"
            #define CHECK(expr, want) do { long got = (long)(expr); if (got != (long)(want)) { printf("FAIL line %d: %ld\\n", __LINE__, got); return 1; } } while (0)
            int main(void) {
              ew_touch_backoff s; ew_tb_init(&s);
              uint32_t t = 0xFFFFFFF0u;
              ew_tb_fail(&s, t);                              /* 下次讀 = 0xFFFFFFF0 + 40，繞過 0 */
              CHECK(ew_tb_due(&s, t + 39), 0);
              CHECK(ew_tb_due(&s, t + 40), 1);
              CHECK(ew_tb_due(&s, 50), 1);                    /* 繞回之後 */
              return 0;
            }
        """)
        self.assertEqual(out, "")

    def test_touch_poll_uses_it_and_mutes_the_driver_logs_while_failing(self):
        touch = strip_comments((BOARD / "board_touch.cpp").read_text())
        self.assertIn("ew_tb_due(&g_backoff, now)", touch)
        self.assertIn("ew_tb_fail(&g_backoff, now)", touch)
        self.assertIn("ew_tb_ok(&g_backoff)", touch)
        # 退避檢查要在 I2C 讀之前：失敗期間不碰匯流排
        self.assertLess(touch.index("ew_tb_due(&g_backoff, now)"), touch.index("esp_lcd_touch_read_data(g_tp)"))
        # IDF 的兩個 tag 每次讀失敗各印一行 E；失敗期間關掉、成功還原
        self.assertIn('"lcd_panel.io.i2c"', touch)
        self.assertIn('"lcd_panel.axs15231b"', touch)
        self.assertIn("set_driver_logs(ESP_LOG_NONE)", touch)
        self.assertIn("set_driver_logs(ESP_LOG_INFO)", touch)
        # 我們自己的 log 只在 ew_tb_fail 回 1 時印
        self.assertRegex(touch, r"if \(ew_tb_fail\(&g_backoff, now\)\) \{\s*ESP_LOGW")


class ScanLine(CompiledCase):
    def test_line_format(self):
        out = self.build_run("""
            #include <stdio.h>
            #include <stdint.h>
            #include "i2c_scan_fmt.h"
            int main(void) {
              char b[160];
              uint8_t two[] = {0x20, 0x3b};
              ew_i2c_scan_line(b, sizeof b, 17, 18, two, 2, 0); puts(b);
              ew_i2c_scan_line(b, sizeof b, 47, 48, two, 0, 0); puts(b);
              ew_i2c_scan_line(b, sizeof b, 18, 17, two, 0, 112); puts(b);
              char tiny[12];
              int n = ew_i2c_scan_line(tiny, sizeof tiny, 17, 18, two, 2, 0);   /* 緩衝太小：不越界、有結尾 */
              printf("%d %d\\n", n, (int)strlen(tiny) == n);
              return 0;
            }
        """, ["-include", "string.h"])
        lines = out.splitlines()
        self.assertEqual(lines[0], "i2c scan sda=17 scl=18: 0x20 0x3b")
        self.assertEqual(lines[1], "i2c scan sda=47 scl=48: (none)")
        self.assertEqual(lines[2], "i2c scan sda=18 scl=17: (none) bus stuck: 112 probes timed out")
        self.assertEqual(lines[3], "11 1")


class BootDiagnostics(unittest.TestCase):
    def test_touch_pair_is_in_the_scan_list_with_the_swapped_one(self):
        b = tomllib.loads(TOML.read_text(encoding="utf-8"))
        pairs = {(e["sda"], e["scl"]) for e in b["i2c_scan"]}
        # 只有觸控匯流排的兩個方向：系統匯流排 47/48 由 i2c_init 的常駐匯流排掃（另開一條會搶走 TCA9554 的腳位路由）
        self.assertEqual(pairs, {(17, 18), (18, 17)})
        self.assertEqual(len({e["name"] for e in b["i2c_scan"]}), len(b["i2c_scan"]))

    def test_generated_header_carries_the_list(self):
        h = gen_board.generate("waveshare-esp32-s3-touch-lcd-3.49")
        self.assertIn("EDGEWEAVE_I2C_SCAN_COUNT 2", h)
        self.assertIn('{"touch", 17, 18}', h)
        self.assertIn('{"touch-swapped", 18, 17}', h)
        self.assertNotIn("47, 48", h)

    def test_toml_is_the_single_source_for_the_touch_pins(self):
        b = tomllib.loads(TOML.read_text(encoding="utf-8"))["pins"]["touch"]
        hpp = strip_comments((BOARD / "include" / "board_i2c.hpp").read_text())
        self.assertEqual(int(re.search(r"kTouchSda = (\d+);", hpp).group(1)), b["sda"])
        self.assertEqual(int(re.search(r"kTouchScl = (\d+);", hpp).group(1)), b["scl"])
        self.assertEqual(int(re.search(r"kTouchAddr = (0x[0-9A-Fa-f]+);", hpp).group(1), 16), b["addr"])
        touch = strip_comments((BOARD / "board_touch.cpp").read_text())
        self.assertNotRegex(touch, r"GPIO_NUM_1[78]")       # board_touch 不再自己寫一份腳位
        self.assertIn("kTouchAddr", touch)

    def test_toml_has_sources_for_every_pin_it_lists(self):
        text = TOML.read_text(encoding="utf-8")
        for tag in ("[V2]", "[B]"):
            self.assertIn(tag, text)
        self.assertIn("waveshareteam/ESP32-S3-Touch-LCD-3.49-V2", text)
        self.assertIn("edgeweave-labs/esp32-s3-touch-lcd-3.49", text)
        self.assertNotIn("[S]", text)                          # 沒有標版次的原理圖不再是出處（V1 的接法）

    def test_app_scans_before_touch_init_exactly_once(self):
        app = strip_comments((LCD / "main" / "app_main.cpp").read_text())
        self.assertEqual(app.count("board::i2c_scan("), 1)
        self.assertIn("EDGEWEAVE_I2C_SCAN_LIST", app)
        self.assertLess(app.index("board::i2c_scan("), app.index("board::touch_init()"))
        self.assertLess(app.index("board::display_init()"), app.index("board::i2c_scan("))

    def test_stage_probes_cover_boot_and_panel_init(self):
        disp = strip_comments((BOARD / "board_display.cpp").read_text())
        order = [disp.index('i2c_probe_touch("%s"' % s) for s in ("boot", "after-panel-init")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("after-gpio21-reset", disp)                     # 重置不再是 GPIO21（V2 是 EXIO5），這個階段沒有意義
        self.assertNotIn("after-swreset", disp)                          # SWRESET 已拿掉

    def test_diagnostics_never_write_a_device(self):
        i2c = strip_comments((BOARD / "board_i2c.cpp").read_text())
        self.assertNotIn("i2c_master_transmit(", i2c)                    # 只有 probe 與（TCA9554 暫存器）transmit_receive
        self.assertIn("i2c_master_transmit_receive(", i2c)
        self.assertIn("i2c_master_bus_rm_device(", i2c)
        self.assertEqual(i2c.count("i2c_del_master_bus(bus)"), 2)        # 觸控匯流排的掃描與階段探測都會釋放匯流排（常駐的系統匯流排不釋放）
        # 掃描範圍 0x08–0x77、探測逾時有上限
        self.assertIn("a = 0x08; a <= 0x77", i2c)
        self.assertNotIn("i2c_master_transmit(", i2c)

    def test_normal_touch_bus_is_still_built_after_the_scan(self):
        touch = strip_comments((BOARD / "board_touch.cpp").read_text())
        self.assertIn("ESP_LCD_TOUCH_IO_I2C_AXS15231B_CONFIG()", touch)   # 1.0.1 的 _EX 巨集編不過，速度自己填
        self.assertIn("io_cfg.scl_speed_hz = kI2cHz;", touch)
        self.assertIn("bus_cfg.i2c_port = I2C_NUM_1;", touch)           # I2C_NUM_0 是系統匯流排（47/48）
        self.assertIn("cfg.i2c_port = -1;", strip_comments((BOARD / "board_i2c.cpp").read_text()))


if __name__ == "__main__":
    unittest.main()
