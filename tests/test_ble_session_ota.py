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


if __name__ == "__main__":
    unittest.main()
