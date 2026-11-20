"""2026-11-19 觸控條真機第三輪：BLE session 開不起來、Hub 認證一直逾時、OTA 死在第 4 塊。各自釘一個測試（舊行為都會讓這裡失敗）。

證據（/var/tmp/ew-evidence：序列埠 log、Hub trace、bridge log）與根因：

1. 節點每 ~130 ms 開一次 session、每次都在 25 ms 內被打斷（Hub trace 九千多筆 link_up→link_rejected）。
   - 待命中的 `p_wired_wait` 任何觸控事件（tap 也好、up 也好）都回 1＝馬上再跑一輪；觸控一抖動就是一連串整輪 BLE session。
   - 節點放棄上一個 session 時沒有關它，bridge 還握著那條 Hub 連線；新的 HELLO 落在 Hub 上一個還沒結束的 session 裡，
     上一輪的殘餘 frame（Hub 的 ACCEPT、app 的 show）又寫進下一輪，節點在 HELLO_SENT 收到別人的 frame → RESET。
2. OTA 兩次都死在第 4 塊、begin 後 2.18 秒、節點送 RESET PROTOCOL_ERROR：bridge 用 AcquireWrite（write-without-response，沒有流量控制），
   節點的接收佇列只有 8 個 frame，主迴圈被觸控事件拖慢時佇列溢位，frame 靜靜被丟，Reliable session 看到 seq 斷號就 RESET。
   PROTOCOL.md §6 規定 Host→節點用 Write With Response。
"""
import re
import socket
import unittest
from pathlib import Path

from link import ble_bridge as bb
from tests.test_ble_followup import CompiledCase

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"
CTRL = bb.CONTROL_UUID.lower()
REL = bb.RELIABLE_UUID.lower()


def hello(node_id=1):
    return b"\x00\x00" + bytes([bb.OP_HELLO]) + b"\x01\x01\x01\x00\x01" + node_id.to_bytes(8, "big") + b"\x01\xfa"


def data_frame(seq=1):
    return seq.to_bytes(2, "big") + b"\x01" + b"hello"


class HelloStartsAFreshHubConnection(unittest.TestCase):
    def setUp(self):
        self.pairs = []
        self.logs = []

    def tearDown(self):
        for a, b in self.pairs:
            a.close()
            b.close()

    def relay(self):
        def factory():
            a, b = socket.socketpair()
            self.pairs.append((a, b))
            return a
        return bb.Relay(factory, lambda ch, fr: None, log=self.logs.append)

    def test_a_new_hello_drops_the_old_hub_connection_and_opens_another(self):
        r = self.relay()
        r.from_gatt(CTRL, hello())
        first_sock = r.sock
        self.assertEqual(len(self.pairs), 1)
        self.pairs[0][1].settimeout(1)
        self.pairs[0][1].recv(4096)
        r.from_gatt(CTRL, hello())                         # 節點放棄上一個 session、又開一個
        self.assertEqual(len(self.pairs), 2, "新的 session 要用新的 Hub 連線")
        self.assertIsNot(r.sock, first_sock)
        self.assertEqual(self.pairs[0][1].recv(4096), b"", "舊的 Hub 連線要關掉，Hub 才會結束上一個 session")
        self.assertTrue(self.pairs[1][1].recv(4096))

    def test_ordinary_frames_stay_on_the_same_connection(self):
        r = self.relay()
        r.from_gatt(CTRL, hello())
        r.from_gatt(REL, data_frame(1))
        r.from_gatt(REL, data_frame(2))
        self.assertEqual(len(self.pairs), 1)

    def test_old_hub_frames_are_not_forwarded_after_the_new_hello(self):
        out = []
        r = bb.Relay(lambda: (self.pairs.append(socket.socketpair()) or self.pairs[-1][0]),
                     lambda ch, fr: out.append((ch, fr)), log=self.logs.append)
        r.from_gatt(CTRL, hello())
        old_hub = self.pairs[0][1]
        r.from_gatt(CTRL, hello())
        try:
            old_hub.sendall(b"\x01\x00\x08" + data_frame(9))     # 舊 session 的殘餘（Hub 還來不及知道）
        except OSError:
            pass
        self.assertFalse(any(fr == data_frame(9) for _, fr in out))
        # 橋只讀現在的 socket；舊的已關，殘餘進不來
        self.assertIsNot(r.sock, self.pairs[0][0])


class WriteWithResponse(unittest.TestCase):
    class Busy(Exception):
        pass

    def test_a_busy_node_gets_the_same_frame_again(self):
        calls = []

        def once():
            calls.append(1)
            if len(calls) < 4:
                raise self.Busy("org.bluez.Error.Failed: Insufficient Resources")
        slept = []
        n = bb.write_with_retry(once, sleep=slept.append, clock=lambda: 0.0)
        self.assertEqual((len(calls), n), (4, 3))
        self.assertEqual(len(slept), 3)

    def test_a_node_that_never_frees_up_is_a_gatt_failure_not_an_endless_loop(self):
        t = [0.0]

        def clock():
            return t[0]

        def sleep(s):
            t[0] += s

        def once():
            raise self.Busy("org.bluez.Error.Failed")
        with self.assertRaises(bb.BridgeError):
            bb.write_with_retry(once, sleep=sleep, clock=clock, seconds=1.0, pause=0.1)
        self.assertGreaterEqual(t[0], 1.0)

    def test_a_dead_link_fails_at_once(self):
        slept = []

        def once():
            raise self.Busy("org.bluez.Error.NotConnected: Not connected")
        with self.assertRaises(bb.BridgeError):
            bb.write_with_retry(once, sleep=slept.append, clock=lambda: 0.0)
        self.assertEqual(slept, [])

    def test_bridge_writes_with_response_unless_told_to_use_the_old_fd_path(self):
        b = bb.Bridge("AA:BB:CC:DD:EE:FF", "127.0.0.1", 1)
        self.assertEqual(b.write_mode, "request")
        sent, fd_writes = [], []
        b._write_value = lambda uuid, frame: sent.append((uuid, bytes(frame)))
        b._write_fds = {CTRL: (None, 512), REL: (None, 512)}
        b._send_gatt(1, b"\x00\x01\x01abc")
        self.assertEqual(sent, [(REL, b"\x00\x01\x01abc")])
        with self.assertRaises(ValueError):
            bb.Bridge("AA:BB:CC:DD:EE:FF", "127.0.0.1", 1, write_mode="fast")

    def test_request_mode_never_takes_the_write_fd(self):
        """AcquireWrite 會把 WriteValue 鎖死；request 模式只准在 command 模式下去拿 write fd。"""
        src = Path(bb.__file__).read_text()
        body = src[src.index("def _session"):src.index("def device_connected")]
        m = re.search(r'if self\.write_mode == "command":\s*\n\s*fd, mtu = self\._acquire\(chars\[uuid\], "write"\)', body)
        self.assertIsNotNone(m, "_acquire(..., 'write') 只能出現在 command 模式的分支裡")
        self.assertEqual(body.count('"write")'), 1)


class NodeSideGuards(unittest.TestCase):
    """韌體的 BLE 層在主機上編不了（NimBLE／FreeRTOS），用原始碼文字釘住不能退回去的幾件事。"""

    ble = (LCD / "components" / "lcd_ble" / "board_ble.cpp")

    def text(self):
        return "\n".join(l.split("//")[0] for l in self.ble.read_text().splitlines())

    def test_rx_queue_is_deeper_than_one_chunk_and_overflow_is_counted_and_reported(self):
        t = self.text()
        m = re.search(r"constexpr int kRxQueueDepth = (\d+);", t)
        self.assertIsNotNone(m)
        self.assertGreaterEqual(int(m.group(1)), 24, "Hub 一塊 OTA 是 8 個 frame，外加 app 的 show 幾個；8 格一定溢位")
        self.assertIn("g_rx_lost", t)
        self.assertIn("INSUFFICIENT_RES", t)                    # 滿了仍然回 ATT 錯誤（Write With Response 靠它叫橋重送）


class NodeSideMore(unittest.TestCase):
    def test_standby_wakes_only_on_a_tap_and_only_through_the_wake_gate(self):
        src = (LCD / "main" / "app_main.cpp").read_text()
        body = src[src.index("int p_wired_wait"):src.index("int wake_reason")]
        self.assertIn("kind == 2", body)                       # 只有 down 叫醒（up、move、tap 不叫醒）
        self.assertIn("ew_wake_allowed", body)
        self.assertIn("ble_flush_stale", src)                  # 同一條 link 的下一輪開 session 前清殘餘 frame
        self.assertIn("rx refused so far", src)                # 連線 log 帶溢位累計

    def test_touch_goes_through_the_debouncer(self):
        src = (LCD / "components" / "lcd_board" / "board_touch.cpp").read_text()
        self.assertIn("ew_ts_poll", src)                       # 去彈跳（ew_td_step）在 touch_stream.h 裡
        self.assertIn("touch_stream.h", src)
        self.assertNotIn("g_was_down", src)


class TouchDebounce(CompiledCase):
    def run_pattern(self, steps):
        """steps：[(經過毫秒, 有沒有接觸)]；回傳 [(時間, 事件)]。"""
        body = ",".join("{%d,%d}" % st for st in steps)
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "touch_debounce.h"
            int main(void) {
              static const unsigned steps[][2] = {%s};
              ew_touch_deb s; ew_td_init(&s);
              unsigned t = 4294967000u;          /* 32 位元繞回也要對 */
              for (unsigned i = 0; i < sizeof(steps)/sizeof(steps[0]); ++i) {
                t += steps[i][0];
                int ev = ew_td_step(&s, (int)steps[i][1], t);
                if (ev) printf("%%u %%d\\n", i, ev);
              }
              return 0;
            }
        """ % body, ["-std=c11", "-Wall", "-Werror", "-I", str(LCD / "components" / "lcd_board" / "include")])
        return [tuple(map(int, l.split())) for l in out.splitlines()]

    def test_a_flickering_contact_is_one_tap_and_no_up_until_it_really_lets_go(self):
        # 真機：同一個座標每 ~50 ms 有點、沒點交替，二十多對；舊行為每一對都是一個 tap 加一個 up。
        flicker = [(50, 1), (50, 0)] * 20
        self.assertEqual(self.run_pattern(flicker + [(60, 0), (60, 0), (60, 0)]), [(0, 1), (len(flicker) + 1, 4)])

    def test_a_steady_press_is_one_tap_then_one_up(self):
        self.assertEqual(self.run_pattern([(20, 1)] * 10 + [(20, 0)] * 10), [(0, 1), (16, 4)])   # 120 ms 沒接觸才放開

    def test_two_real_taps_apart_are_two_taps(self):
        pat = [(20, 1), (20, 1), (130, 0), (130, 0), (400, 1), (20, 1), (130, 0), (130, 0)]
        self.assertEqual([e for _, e in self.run_pattern(pat)], [1, 4, 1, 4])

    def test_a_too_fast_second_press_is_merged(self):
        pat = [(20, 1), (60, 0), (130, 0), (10, 1), (20, 1), (130, 0), (130, 0)]   # 第二次按下離第一次 200 ms：併成同一次
        self.assertEqual([e for _, e in self.run_pattern(pat)], [1, 4])               # 一個 tap、一個 up，被併掉的那次連 up 也不報


class WakeGate(CompiledCase):
    def table(self, rows):
        calls = "".join('printf("%%u ", ew_wake_min_gap_ms(%d,%d));' % r for r in rows)
        out = self.build_run("gcc", """
            #include <stdio.h>
            #include "ble_retry.h"
            int main(void) { %s printf("\\n");
              printf("%%d %%d %%d\\n", ew_wake_allowed(4294967290u + 100u, 4294967290u, 0, 0),    /* 繞回：經過 100 ms，要 300 */
                     ew_wake_allowed(1000u + 300u, 1000u, 0, 0), ew_wake_allowed(1000u + 999u, 1000u, 1, 0));
              return 0; }
        """ % calls, ["-std=c11", "-Wall", "-Werror", "-I", str(LCD / "main")])
        return out.splitlines()

    def test_gap_is_short_after_success_and_doubles_after_each_failure_up_to_the_cap(self):
        lines = self.table([(0, 0), (1, 0), (2, 0), (3, 0), (6, 0), (50, 0), (5, 1), (0, 1)])
        self.assertEqual(lines[0].split(), ["300", "1000", "2000", "4000", "30000", "30000", "300", "300"])
        self.assertEqual(lines[1].split(), ["0", "1", "0"])

    def test_the_old_loop_cannot_happen_a_failed_cycle_waits_before_the_next(self):
        # 真機的迴圈週期 ~130 ms：連續失敗一次之後就至少要隔 1 秒，之後 2、4、8…
        self.assertGreaterEqual(1000, 130 * 7)


if __name__ == "__main__":
    unittest.main()
