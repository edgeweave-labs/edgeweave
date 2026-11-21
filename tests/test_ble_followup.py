"""2026-11-19 觸控條真機第二輪（BLE 打通之後）找到的問題，各自釘一個測試（舊行為都會讓這裡失敗）：

1. 觸控：i2c 裝置沒給 scl_speed_hz（IDF 5.5 拒絕）；座標換算手寫反解，方向 0 時用成方向 1 的公式。
2. 開機第一輪 BLE session 開不起來：link 在線但這條 link 沒成功過就要每 10 秒補一輪；bridge 斷線後 BlueZ 已連上就不要退避。
3. bridge 被 SIGTERM／SIGINT 殺掉時 finally 沒跑，BlueZ 那條 link 沒斷。
4. 畫面整幀 215 KB 從 PSRAM 一次排進 SPI 佇列（偶發 queue color failed）。
5. 有線待命：ESP 的 wired_wait 在 USB 消失時立刻回 -1 不等滿 timeout，node_core 的 5 分鐘寬限靠「數呼叫次數」，
   幾毫秒就耗盡，板子馬上深睡（USB 跟著消失）；寬限要用實際時間，wired_wait 要等滿。
6. node_core 等 app 的迴圈在 handle_deliver 之前讀時間：OTA begin 把 ota_last 設成比 t 新，無號減法繞成超大值，
   被當成 OTA 閒置逾時丟掉（真機 begin 後 2ms 就逾時；主機測試 test_ota_downloads_verifies_and_reboots 偶發失敗的根因）。
"""
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from link import ble_bridge as bb

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
BOARD = LCD / "components" / "lcd_board"


def strip_comments(text):
    return "\n".join(l.split("//")[0] for l in text.splitlines())


class CompiledCase(unittest.TestCase):
    """用主機的 gcc／g++ 編純函式標頭（沒有 IDF 依賴）。"""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="ew-followup-"))
        self.addCleanup(shutil.rmtree, self.d, True)

    def build_run(self, compiler, source, flags):
        src = self.d / ("t.cpp" if compiler == "g++" else "t.c")
        src.write_text(textwrap.dedent(source))
        exe = self.d / "t"
        r = subprocess.run([compiler] + flags + [str(src), "-o", str(exe)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout


class TouchRotation(CompiledCase):
    def test_touch_inverts_the_display_mapping_for_every_pixel(self):
        out = self.build_run("g++", """
            #include <cstdio>
            #include "board_display.hpp"
            #include "board_rotate.hpp"
            using namespace board;
            template <int R> int check() {
              int bad = 0;
              for (int row = 0; row < kPanelH; ++row)
                for (int col = 0; col < kPanelW; ++col) {
                  int sx, sy, x, y;
                  panel_to_scene<R>(col, row, &sx, &sy);       // 顯示：這個面板像素畫的是場景 (sx, sy)
                  scene_from_panel<R>(col, row, &x, &y);       // 觸控：手指按在這個面板像素，app 收到的座標
                  if (x != sx || y != sy || x < 0 || x >= kSceneW || y < 0 || y >= kSceneH) ++bad;
                }
              return bad;
            }
            int main() {
              std::printf("%d %d\\n", check<0>(), check<1>());
              int x, y;
              scene_from_panel<kRotation>(0, 0, &x, &y);   // 面板原點在場景哪裡（kRotation=0 要是右上角）
              std::printf("%d %d\\n", x, y);
              scene_from_panel<kRotation>(171, 639, &x, &y);
              std::printf("%d %d\\n", x, y);
              scene_from_panel<kRotation>(500, -3, &x, &y);   // 超出範圍：夾進面板，不越界
              std::printf("%d %d\\n", x, y);
              return 0;
            }
        """, ["-std=c++17", "-Wall", "-Werror", "-I%s" % (BOARD / "include")])
        lines = out.split("\n")
        self.assertEqual(lines[0], "0 0")
        self.assertEqual(lines[1], "639 0")      # 方向 0：面板 (0,0) 是場景右上角
        self.assertEqual(lines[2], "0 171")
        self.assertEqual(lines[3], "639 171")

    def test_touch_and_display_share_the_one_rotation(self):
        touch = strip_comments((BOARD / "board_touch.cpp").read_text())
        disp = strip_comments((BOARD / "board_display.cpp").read_text())
        self.assertIn("scene_from_touch_raw<kRotation>", touch)       # 原始座標先交換軸再走同一份旋轉（board_rotate.hpp，tests/test_battery_mode.py 釘住）
        self.assertIn("scene_from_panel<Rotation>(raw_y, raw_x", strip_comments((BOARD / "include" / "board_rotate.hpp").read_text()))
        self.assertIn("panel_to_scene<kRotation>", disp)
        self.assertNotIn("171 - tx", touch)       # 舊的手寫反解

    def test_i2c_device_gets_a_nonzero_scl_speed(self):
        touch = strip_comments((BOARD / "board_touch.cpp").read_text())
        self.assertIn("ESP_LCD_TOUCH_IO_I2C_AXS15231B_CONFIG()", touch)   # 1.0.1 的 _EX 巨集編不過，速度自己填
        self.assertIn("io_cfg.scl_speed_hz = kI2cHz;", touch)
        m = re.search(r"kI2cHz = (\d+) \* 1000;", touch)
        self.assertIsNotNone(m)
        self.assertTrue(0 < int(m.group(1)) * 1000 <= 400000)
        self.assertLess(touch.index("ESP_LCD_TOUCH_IO_I2C_AXS15231B_CONFIG()"), touch.index("io_cfg.scl_speed_hz = kI2cHz;"))  # 巨集不帶速度，緊接著自己填


class BleRetryPolicy(CompiledCase):
    def test_decision_table(self):
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "ble_retry.h"
            #define CHECK(expr, want) do { int got = (expr); if (got != (want)) { printf("FAIL line %d: %d\\n", __LINE__, got); return 1; } } while (0)
            int main(void) {
              /* link 沒準備好：永遠不跑 */
              CHECK(ble_standby_wake_due(0, 0, 1, 0, 0, 99999), 0);
              CHECK(ble_standby_wake_due(0, 1, 1, 0, 0, 99999), 0);
              /* 新的 link（上一輪不是用這條）：馬上跑，不等 10 秒 */
              CHECK(ble_standby_wake_due(1, 0, 2, 1, 5000, 5001), 1);
              /* 同一條 link、還沒成功過（開機第一輪失敗）：10 秒內不重試，滿 10 秒才補 */
              CHECK(ble_standby_wake_due(1, 1, 1, 0, 3000, 3000 + EW_BLE_RETRY_MS - 1), 0);
              CHECK(ble_standby_wake_due(1, 1, 1, 0, 3000, 3000 + EW_BLE_RETRY_MS), 1);
              /* 這條 link 成功過就不再重試，不管過多久 */
              CHECK(ble_standby_wake_due(1, 1, 1, 1, 3000, 3000 + 100 * EW_BLE_RETRY_MS), 0);
              /* 上一條成功過、換了新的 link 還沒成功 → 照新 link 算 */
              CHECK(ble_standby_wake_due(1, 1, 2, 1, 3000, 3000 + EW_BLE_RETRY_MS), 1);
              /* 毫秒計數 32 位元繞回 */
              CHECK(ble_standby_wake_due(1, 1, 1, 0, 0xFFFFFFF0u, 0xFFFFFFF0u + EW_BLE_RETRY_MS), 1);
              CHECK(ble_standby_wake_due(1, 1, 1, 0, 0xFFFFFFF0u, 100), 0);
              return 0;
            }
        """, ["-std=c11", "-Wall", "-Wextra", "-Werror", "-I%s" % (LCD / "main")])
        self.assertEqual(out, "")

    def test_app_uses_it_and_reads_the_cycle_result(self):
        app = strip_comments((LCD / "main" / "app_main.cpp").read_text())
        self.assertIn("ble_standby_wake_due(", app)
        self.assertRegex(app, r"if \(g_ble && g_node\.result\.connected\) \{\s*g_ble_ok_gen = g_ble_gen;")
        self.assertIn("g_ble_try_ms = p_now(nullptr);", app)


class FastReconnect(unittest.TestCase):
    def make(self, connected_flags):
        calls = {"run": 0, "sleep": [], "connected": list(connected_flags)}
        b = bb.Bridge("AA:BB:CC:DD:EE:FF", "127.0.0.1", 1)

        def run():
            calls["run"] += 1
            if calls["run"] >= 4:
                raise bb.FatalBridgeError("stop")
            b.linked_once = calls["run"] == 1   # 第一次接上過，之後都沒有
            raise bb.BridgeError("GATT 斷線了")

        b.run = run
        b.device_connected = lambda: calls["connected"].pop(0) if calls["connected"] else False
        return b, calls

    def test_no_backoff_when_bluez_already_reconnected(self):
        b, calls = self.make([True])
        with mock.patch("builtins.print"):
            with self.assertRaises(bb.FatalBridgeError):
                b.run_forever(sleep=calls["sleep"].append)
        # 第 1 次斷線時裝置已連著 → 不睡直接再跑；之後 BlueZ 沒連著 → 照退避睡
        self.assertEqual(calls["sleep"], [2.0, 4.0])

    def test_never_skips_twice_in_a_row_without_linking(self):
        b, calls = self.make([True, True, True])
        with mock.patch("builtins.print"):
            with self.assertRaises(bb.FatalBridgeError):
                b.run_forever(sleep=calls["sleep"].append)
        # 第 1 次（接上過）放行；第 2 次沒接上、上一次剛跳過 → 這次一定要睡（連得上卻接不起來時不能空轉）；
        # 睡過之後第 3 次才又放行
        self.assertEqual(calls["sleep"], [2.0])

    def test_device_connected_reads_the_connected_property(self):
        b = bb.Bridge("AA:BB:CC:DD:EE:FF", "127.0.0.1", 1)
        b._find_device = lambda: ("/p", {"Connected": True})
        self.assertTrue(b.device_connected())
        b._find_device = lambda: ("/p", {"RSSI": -50})
        self.assertFalse(b.device_connected())
        b._find_device = lambda: (None, None)
        self.assertFalse(b.device_connected())


class FakeDevice:
    def __init__(self, on_connect=None):
        self.calls = []
        self.on_connect = on_connect

    def Connect(self, dbus_interface=None):
        self.calls.append("Connect")
        if self.on_connect:
            self.on_connect()

    def Disconnect(self, dbus_interface=None):
        self.calls.append("Disconnect")


class CleanShutdown(unittest.TestCase):
    def test_handler_raises_terminated_and_hands_signals_back(self):
        saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in saved.items()])
        old = bb.install_stop_handlers()
        self.assertEqual(old, saved)
        with self.assertRaises(bb.Terminated) as cm:
            os.kill(os.getpid(), signal.SIGTERM)
            signal.pthread_sigmask(signal.SIG_BLOCK, [])   # 讓待處理訊號有機會送達
        self.assertEqual(cm.exception.signum, signal.SIGTERM)
        # 只攔第一次：之後恢復預設，清理卡住時第二次訊號能直接結束
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)
        self.assertEqual(signal.getsignal(signal.SIGINT), signal.SIG_DFL)

    def test_terminated_is_not_swallowed_by_except_exception(self):
        self.assertFalse(issubclass(bb.Terminated, Exception))

    def test_kill_during_connect_still_disconnects(self):
        b = bb.Bridge("AA:BB:CC:DD:EE:FF", "127.0.0.1", 1)
        dev = FakeDevice(on_connect=lambda: (_ for _ in ()).throw(bb.Terminated(signal.SIGTERM)))
        bus = mock.MagicMock()
        bus.get_object.side_effect = lambda _svc, path: dev if path.endswith("dev_AA_BB_CC_DD_EE_FF") else mock.MagicMock()
        fake_dbus = mock.MagicMock()
        fake_dbus.SystemBus.return_value = bus
        b._adapter = lambda: "/org/bluez/hci0"
        b._wait_advertising = lambda deadline: "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"
        b._prop = lambda path, iface, name: {"Paired": True, "Connected": False}[name]
        with mock.patch.object(bb, "_need_dbus", return_value=fake_dbus):
            with self.assertRaises(bb.Terminated):
                b.run()
        self.assertEqual(dev.calls, ["Connect", "Disconnect"])
        self.assertIsNone(b._dobj)

    def test_signal_in_forwarding_loop_disconnects_and_closes_hub(self):
        """真的起一個子行程跑 run_bridge，送 SIGTERM：Disconnect 要送出、Hub socket 要關、結束碼 143。"""
        child = textwrap.dedent("""
            import socket, sys, time
            sys.path.insert(0, %r)
            from link import ble_bridge as bb

            class Dev:
                def Disconnect(self, dbus_interface=None):
                    print("Disconnect", flush=True)

            class B(bb.Bridge):
                def run(self):
                    self._dobj = Dev()
                    a, b = socket.socketpair()
                    self._relay = bb.Relay(lambda: a, lambda *x: None, log=lambda m: None)
                    self._relay.sock = a
                    try:
                        print("ready", flush=True)
                        time.sleep(60)
                    finally:
                        self._close()
                        print("hub socket closed" if self._relay is None else "hub socket LEFT OPEN", flush=True)

            sys.exit(bb.run_bridge(B("AA:BB:CC:DD:EE:FF", "127.0.0.1", 1), forever=True))
        """) % str(ROOT)
        p = subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "ready")
            p.send_signal(signal.SIGTERM)
            out, _ = p.communicate(timeout=20)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        self.assertIn("Disconnect", out)
        self.assertIn("hub socket closed", out)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM)

    def test_main_goes_through_run_bridge(self):
        src = (ROOT / "link" / "ble_bridge.py").read_text()
        self.assertIn("rc = run_bridge(b, a.forever)", src)


class DisplayGuards(unittest.TestCase):
    """SPI 偶發 queue color failed：整幀 PSRAM 一次排佇列、DMA 沒完就改同一塊記憶體、沒有完成回呼。用原始碼守。"""

    def setUp(self):
        self.src = strip_comments((BOARD / "board_display.cpp").read_text())

    def test_frame_goes_out_in_strips_from_internal_dma_ram(self):
        self.assertRegex(self.src, r"MALLOC_CAP_DMA \| MALLOC_CAP_INTERNAL")
        self.assertNotIn("MALLOC_CAP_SPIRAM", self.src)                   # 不再從 PSRAM 直接 DMA
        self.assertNotIn("g_rgb", self.src)
        self.assertRegex(self.src, r"bus\.max_transfer_sz = kStripBytes;")  # 不是整幀 220160

    def test_completion_callback_is_wired_and_frame_waits_for_it(self):
        # 回呼經 make_panel 的參數帶進 io 設定；送畫面的 io（40 MHz）一定要掛 on_strip_done（面板讀回診斷與它的低速 io 已移除，只剩這一個 io）
        self.assertRegex(self.src, r"AXS15231B_PANEL_IO_QSPI_CONFIG\(\s*kCs, on_done, nullptr\)")
        self.assertIn("make_panel(on_strip_done, &g_panel)", self.src)
        self.assertIn("xSemaphoreGiveFromISR", self.src)
        body = self.src[self.src.index("bool display_present_indexed"):]
        self.assertGreaterEqual(body.count("wait_idle()"), 2)                  # 開始前＋送完後各等一次
        self.assertIn("esp_err_to_name(e)", body)                              # 失敗時留下真正的錯誤碼

    def test_panel_init_is_sleep_out_and_display_on_only(self):
        # 驅動內建預設序列結尾是 0x22（ALL PIXELS OFF），面板永遠全黑；官方範例與 kids-calendar 都只送 0x11、0x29
        m = re.search(r"kInitCmds\[\] = \{(.*?)\};", self.src, re.S)
        self.assertIsNotNone(m)
        cmds = re.findall(r"\{(0x[0-9A-Fa-f]+),", m.group(1))
        self.assertEqual(cmds, ["0x11", "0x29"])
        self.assertIn("vendor.init_cmds = kInitCmds;", self.src)
        self.assertIn("vendor.init_cmds_size = sizeof(kInitCmds) / sizeof(kInitCmds[0]);", self.src)

    def test_default_vendor_sequence_really_ends_all_pixels_off(self):
        # 證明「不能用預設」不是猜的：managed component 的預設序列最後一條是 0x22
        drv = ROOT / "firmware" / "idf" / "lcd349" / "managed_components" / "espressif__esp_lcd_axs15231b" / "esp_lcd_axs15231b.c"
        if not drv.exists():
            self.skipTest("managed_components 還沒下載（bin/weave device build 會抓）")
        t = drv.read_text()
        m = re.search(r"vendor_specific_init_default\[\] = \{(.*?)\n\};", t, re.S)
        self.assertIsNotNone(m)
        last = re.findall(r"\{(0x[0-9A-Fa-f]+),", m.group(1))[-1]
        self.assertEqual(last.lower(), "0x22")

    def test_colors_are_byte_swapped_for_the_big_endian_panel(self):
        m = re.search(r"uint16_t rgb565\(.*?\n\}", self.src, re.S)
        self.assertIn("(v << 8) | (v >> 8)", m.group(0))

    def test_strips_tile_the_panel(self):
        m = re.search(r"kStripRows = (\d+);", self.src)
        self.assertEqual(640 % int(m.group(1)), 0)


NODE_CORE = ROOT / "firmware" / "node_core" / "node_core.c"


class WiredStandbyGuards(unittest.TestCase):
    def setUp(self):
        self.core = strip_c(NODE_CORE.read_text())
        self.app = strip_comments((LCD / "main" / "app_main.cpp").read_text())

    def wired_wait_body(self):
        m = re.search(r"int p_wired_wait\(void \*, int timeout_ms\) \{(.*?)\n\}\n", self.app, re.S)
        self.assertIsNotNone(m)
        return m.group(1)

    def test_grace_counts_real_time_not_calls(self):
        grace = self.core[self.core.index("wired standby: usb present"):self.core.index("usb gone, deep sleeping")]
        self.assertNotIn("absent_ms += 250", grace)
        self.assertRegex(grace, r"absent_since = now\(n\)")
        self.assertRegex(grace, r"\(uint32_t\)\(now\(n\) - absent_since\) >= 300u \* 1000u")

    def test_wired_wait_never_returns_minus_one_from_inside_the_wait_loop(self):
        body = self.wired_wait_body()
        loop = body[body.index("while (esp_timer_get_time() < deadline)"):]
        loop = loop[:loop.rindex("return usb_serial_jtag_is_connected()")]
        self.assertNotIn("return -1", loop)
        self.assertIn("return usb_serial_jtag_is_connected() ? 0 : -1;", body)

    def test_absence_is_recorded_across_the_blackout(self):
        # USB 消失後 console 輸出被丟，要靠 RTC 記憶體留證據、下次開機印
        self.assertIn("RTC_NOINIT_ATTR UsbNote g_usb_note;", self.app)
        self.assertIn("usb_note_report_previous();", self.app)
        self.assertIn("usb_note_seen(usb_serial_jtag_is_connected(), p_now(nullptr));", self.wired_wait_body())
        disp = strip_comments((BOARD / "board_display.cpp").read_text())
        self.assertIn("display_off_age_ms", disp)

    def test_display_off_touches_nothing_but_the_panel_command(self):
        disp = strip_comments((BOARD / "board_display.cpp").read_text())
        body = disp[disp.index("void display_off(ScreenWhy why)"):disp.index("bool display_is_on()")]
        for forbidden in ("gpio_", "rtc_", "esp_pm", "esp_sleep", "ledc", "usb_"):
            self.assertNotIn(forbidden, body)


class NodeCoreOtaClock(unittest.TestCase):
    def test_time_is_read_after_deliveries_are_handled(self):
        core = strip_c(NODE_CORE.read_text())
        loop = core[core.index("int pr, b;"):]
        loop = loop[:loop.index("pr = pump(n, 50);")]
        self.assertLess(loop.index("handle_deliver(n)"), loop.index("t = now(n);"))
        self.assertNotRegex(core, r"uint32_t t = now\(n\);\s*int pr, b;")
        self.assertIn("(int32_t)(t - n->ota_last) >= (int32_t)n->cfg.ota_idle_ms", loop)


def strip_c(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


if __name__ == "__main__":
    unittest.main()
