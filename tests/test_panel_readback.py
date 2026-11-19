"""2026-11-19 觸控條：面板從來沒被證實真的在顯示（QSPI 寫入沒有回應，draw 不報錯不代表面板活著），觸控 0x3B 在所有階段都 NACK。
這一輪做兩件事，各自釘測試（沒做之前這裡的原始碼守衛全部會失敗）：

1. 面板讀回診斷：display_init 完成後用 QSPI 讀 RDDID／RDDST／RDDPM／RDDMADCTL／RDDCOLMOD，印成 "panel-read stage=…" 的固定格式，
   全 0x00／全 0xFF 要明確判成 no-response。解讀與格式在純函式 panel_read_fmt.h（用 gcc 編來驗）。
2. 對齊 Waveshare 官方範例：硬體重置時序（1→30 ms→0→250 ms→1→30 ms）、不呼叫 esp_lcd_panel_reset（SWRESET）、
   觸控 I2C 300 kHz＋內部上拉＋glitch 7。
"""
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
BOARD = LCD / "components" / "lcd_board"


def code_of(path):
    """去掉 // 註解（守衛只看真正會編進去的程式）。"""
    return "\n".join(l.split("//")[0] for l in Path(path).read_text().splitlines())


def display_code():
    return code_of(BOARD / "board_display.cpp")


def run_c(source):
    d = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="ew-panelread-"))
    try:
        src = d / "t.c"
        src.write_text(textwrap.dedent(source))
        exe = d / "t"
        r = subprocess.run(["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-I%s" % (BOARD / "include"), str(src), "-o", str(exe)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        return r.stdout
    finally:
        shutil.rmtree(d, True)


C_PRELUDE = """
    #include <stdio.h>
    #include <string.h>
    #include "panel_read_fmt.h"
    __attribute__((unused)) static ew_panel_regs mk(unsigned pm, unsigned colmod, unsigned fill) {
      ew_panel_regs r; memset(&r, fill, sizeof r); r.pm = (uint8_t)pm; r.colmod = (uint8_t)colmod; return r;
    }
"""


class PanelReadFormat(unittest.TestCase):
    def test_all_ff_and_all_zero_are_no_response(self):
        out = run_c(C_PRELUDE + """
            int main(void) {
              char line[256];
              ew_panel_regs ff = mk(0xFF, 0xFF, 0xFF), zero = mk(0x00, 0x00, 0x00);
              printf("%d %d\\n", ew_panel_silent(&ff), ew_panel_silent(&zero));
              ew_panel_verdict_line(line, sizeof line, "after-init", &ff); puts(line);
              ew_panel_verdict_line(line, sizeof line, "after-init", &zero); puts(line);
              return 0;
            }
        """).splitlines()
        self.assertEqual(out[0], "1 1")
        for l in out[1:]:
            self.assertTrue(l.startswith("panel-read stage=after-init verdict=no-response ("), l)

    def test_a_live_chip_is_never_no_response(self):
        # RDDPM 全 0（睡眠中、顯示關）但 RDDCOLMOD 是預設 0x55：有回應，只是沒開
        out = run_c(C_PRELUDE + """
            int main(void) {
              ew_panel_regs r = mk(0x00, 0x55, 0x00);
              printf("%d %s\\n", ew_panel_silent(&r), ew_panel_verdict(&r));
              return 0;
            }
        """).split()
        self.assertEqual(out, ["0", "asleep"])

    def test_awake_needs_sleep_out_and_display_on(self):
        out = run_c(C_PRELUDE + """
            int main(void) {
              /* RDDPM bit4 sleep out、bit3 normal、bit2 display on */
              printf("%s %s %s %s\\n", ew_panel_verdict(&(ew_panel_regs){.pm = 0x1C, .colmod = 0x55}),
                     ew_panel_verdict(&(ew_panel_regs){.pm = 0x10, .colmod = 0x55}),    /* sleep out、display off */
                     ew_panel_verdict(&(ew_panel_regs){.pm = 0x04, .colmod = 0x55}),    /* sleep in、display on */
                     ew_panel_verdict(&(ew_panel_regs){.pm = 0x08, .colmod = 0x55}));   /* 重置後預設：sleep in、display off */
              return 0;
            }
        """).split()
        self.assertEqual(out, ["awake", "asleep", "asleep", "asleep"])

    def test_log_lines_have_the_fixed_prefix_and_fields(self):
        out = run_c(C_PRELUDE + """
            int main(void) {
              char line[256];
              ew_panel_regs r = {.id = {0x00, 0x01, 0x02, 0x03}, .st = {0x80, 0x52, 0x04, 0x40}, .pm = 0x9C, .madctl = 0x00, .colmod = 0x55};
              ew_panel_raw_line(line, sizeof line, "after-init", "03", &r); puts(line);
              ew_panel_decode_line(line, sizeof line, "after-init", &r); puts(line);
              ew_panel_verdict_line(line, sizeof line, "after-init", &r); puts(line);
              return 0;
            }
        """).splitlines()
        self.assertEqual(out[0], "panel-read stage=after-init mode=03 RDDID=00 01 02 03 RDDST=80 52 04 40 RDDPM=9c RDDMADCTL=00 RDDCOLMOD=55")
        self.assertEqual(out[1], "panel-read stage=after-init decode: RDDPM sleep=out display=on normal=on partial=off idle=off booster=on | "
                                 "RDDST sleep=out display=on itf=16bpp-RGB565 | MADCTL=0x00 | COLMOD=0x55 itf=16bpp-RGB565")
        self.assertEqual(out[2], "panel-read stage=after-init verdict=awake (chip answers, sleep out and display on)")

    def test_small_buffer_is_truncated_not_overrun(self):
        out = run_c(C_PRELUDE + """
            int main(void) {
              char line[20]; ew_panel_regs r = mk(0x1C, 0x55, 0);
              int n = ew_panel_raw_line(line, sizeof line, "after-init", "03", &r);
              printf("%d %d\\n", n, (int)strlen(line));
              return 0;
            }
        """).split()
        self.assertEqual(out, ["19", "19"])


class FirmwareGuards(unittest.TestCase):
    """韌體在主機上跑不了，這幾條用原始碼守住。舊程式碼（SWRESET、舊重置時序、400 kHz、沒有讀回）要讓它們失敗。"""

    def test_no_swreset(self):
        disp = display_code()
        self.assertNotIn("esp_lcd_panel_reset(", disp)
        self.assertNotIn("after-swreset", disp)
        self.assertIn("esp_lcd_panel_init(g_panel)", disp)       # 重置後直接 init，和官方一樣

    def test_hardware_reset_matches_the_official_sequence(self):
        disp = display_code()
        consts = {k: int(v) for k, v in re.findall(r"constexpr uint32_t (k\w+) = (\d+);", disp)}
        m = re.search(r"void pulse_reset\(\) \{(.*?)\n\}", disp, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        body = body[body.index("gpio_config(&io);") + len("gpio_config(&io);"):]    # 設定腳位之後才是時序
        ops = []
        for level, delay in re.findall(r"gpio_set_level\(kRst, (\d)\)|vTaskDelay\(pdMS_TO_TICKS\((.*?)\)\)", body):
            if level:
                ops.append(("level", int(level)))
            else:
                ops.append(("delay", eval(delay, {"__builtins__": {}}, consts)))   # 運算式只含 kXxx 常數與減號
        # 官方 lvgl_port.c：1 → 30 ms → 0 → 250 ms → 1 → 30 ms；之後補到資料手冊 §4.1.2 的 200 ms（釋放後共 200 ms）
        self.assertEqual(ops[:6], [("level", 1), ("delay", 30), ("level", 0), ("delay", 250), ("level", 1), ("delay", 30)])
        self.assertEqual(sum(d for k, d in ops[5:] if k == "delay"), 200)
        self.assertEqual([k for k, _ in ops[6:]], ["delay"])

    def test_touch_i2c_matches_the_official_bus(self):
        touch = code_of(BOARD / "board_touch.cpp")
        self.assertRegex(touch, r"kI2cHz = 300 \* 1000;")
        self.assertIn("bus_cfg.glitch_ignore_cnt = 7;", touch)
        self.assertIn("bus_cfg.flags.enable_internal_pullup = true;", touch)
        scan = code_of(BOARD / "board_i2c.cpp")                  # 掃描／探測也用同一套匯流排設定
        self.assertIn("cfg.glitch_ignore_cnt = 7;", scan)
        self.assertIn("cfg.flags.enable_internal_pullup = true;", scan)

    def test_display_init_reads_the_panel_back(self):
        disp = display_code()
        init = disp[disp.index("bool display_init()"):disp.index("void display_on()")]
        self.assertIn('panel_readback(io, "after-reset")', init)
        self.assertIn('panel_readback(io, "after-init")', init)
        order = [init.index(s) for s in ('panel_readback(io, "after-reset")', "esp_lcd_panel_init(g_panel)",
                                         'panel_readback(io, "after-init")', "esp_lcd_panel_io_del(io)", "display_on();")]
        self.assertEqual(order, sorted(order))
        # 讀取要用低速 IO（資料手冊 §5.4.4：讀取時脈週期 ≥150 ns → ≤6.6 MHz），讀完重建成 40 MHz 的寫入 IO
        m = re.search(r"kReadPclkHz = (\d+) \* 1000 \* 1000;", disp)
        self.assertIsNotNone(m)
        self.assertLessEqual(int(m.group(1)), 6)
        self.assertIn("make_panel(kReadPclkHz, nullptr, &io, &g_panel)", init)
        self.assertIn("make_panel(kPclkHz, on_strip_done, &io, &g_panel)", init)
        self.assertEqual(re.search(r"kPclkHz = (\d+) \* 1000 \* 1000;", disp).group(1), "40")

    def test_readback_uses_the_datasheet_read_frame(self):
        src = code_of(BOARD / "board_panel_read.cpp")
        self.assertIn("esp_lcd_panel_io_rx_param(io, cmd, g_rx, total)", src)
        self.assertIn("(m.opcode << 24) | (static_cast<uint32_t>(reg) << 8)", src)             # 和寫入 (0x02<<24)|(reg<<8) 同框架
        self.assertRegex(src, r'\{"03", 0x03, 0\}, \{"0b", 0x0B, 1\}')                         # 資料手冊 0x03；備援 0x0B＋1 byte dummy
        for reg in ("0x04", "0x09", "0x0A", "0x0B", "0x0C"):
            self.assertRegex(src, r"read_reg\(io, m, %s," % reg)
        self.assertIn("ew_panel_silent(&r)", src)
        self.assertIn("ew_panel_verdict_line", src)
        self.assertIn("board_panel_read.cpp", (BOARD / "CMakeLists.txt").read_text())

    def test_readback_never_writes_a_register(self):
        src = code_of(BOARD / "board_panel_read.cpp")
        self.assertNotIn("tx_param", src)
        self.assertNotIn("tx_color", src)


if __name__ == "__main__":
    unittest.main()
