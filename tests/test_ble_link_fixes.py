"""2026-11-19 觸控條 BLE 打通時在真機上踩到的坑，各自釘一個測試（舊行為都會讓這裡失敗）：

1. bridge 拿 BlueZ 快取裡的裝置物件就 Connect（已綁定的裝置永遠在快取裡），板子沒在廣播 → le-connection-abort-by-local。
2. Hub 每輪結束關 TCP，舊 bridge 整個退出、GATT 也斷 → 節點下一輪沒路可走。
3. bond↔node_id 檢查連 Hub 送出的 ACCEPT 都檢查，那裡是 Hub 自己的 node_id → 誤判「裝置被換掉」。
4. bridge 接到 127.0.0.1 的 token 監聽，實體節點的 HMAC 認證不收 → auth: hello not accepted。
5. 韌體 bond 只在 RAM（NVS_PERSIST 沒開），每次醒來就掉；而且 defaults 改了，build 目錄裡舊的 sdkconfig 照樣蓋過去。
6. NOTIFY_TX 回呼拿 g_lock：indicate 在呼叫者 task 裡同步發 NOTIFY_TX，FreeRTOS mutex 不可重入 → 自己鎖死。
7. 斷線後不重開廣播，待命中的板子再也連不上。
8. Hub 重啟的那幾秒，Relay 懶連線拿到 ConnectionRefusedError，整個 bridge 行程掛掉（GATT 也跟著斷）。
9. NimBLE 的 INFO（每次 indicate 一行 GATT procedure initiated）塞滿遠端 log 的環形緩衝。
"""
import re
import shutil
import socket
import tempfile
import unittest
from pathlib import Path

from link import ble_bridge as bb
from cli import device

ROOT = Path(__file__).resolve().parent.parent
LCD = ROOT / "firmware" / "idf" / "lcd349"


def hello(node_id):
    """seq(2) opcode(1) + HELLO payload：version profile delivery xid(2) node_id(8) max_rx(2)。"""
    return b"\x00\x01" + bytes([bb.OP_HELLO]) + b"\x01\x01\x01\x00\x01" + node_id.to_bytes(8, "big") + b"\x01\xfa"


def accept(node_id):
    return b"\x00\x01" + bytes([bb.OP_ACCEPT]) + b"\x01\x01\x00\x01" + node_id.to_bytes(8, "big") + b"\x01\xfa"


class AdvertisingNow(unittest.TestCase):
    def test_cached_object_without_rssi_is_not_advertising(self):
        self.assertFalse(bb.advertising_now({"Paired": True, "Bonded": True, "Name": "EDGEWEAVE-349"}))

    def test_rssi_means_seen_in_this_scan(self):
        self.assertTrue(bb.advertising_now({"Paired": True, "RSSI": -60}))

    def test_already_connected_counts(self):
        self.assertTrue(bb.advertising_now({"Connected": True}))


class RelayHubLifecycle(unittest.TestCase):
    def setUp(self):
        self.pairs = []
        self.gatt_out = []
        self.logs = []

    def tearDown(self):
        for a, b in self.pairs:
            a.close()
            b.close()

    def factory(self):
        a, b = socket.socketpair()
        self.pairs.append((a, b))
        return a

    def relay(self):
        return bb.Relay(self.factory, lambda ch, fr: self.gatt_out.append((ch, fr)), log=self.logs.append)

    def test_hub_connects_lazily_on_first_gatt_frame(self):
        r = self.relay()
        self.assertIsNone(r.sock)
        r.from_gatt(bb.CONTROL_UUID.lower(), hello(0xAFDB039E54D353F6))
        self.assertIsNotNone(r.sock)
        _, hub_side = self.pairs[0]
        got = hub_side.recv(4096)
        self.assertEqual(got[0], 0)  # channel 0＝Control

    def test_hub_close_keeps_relay_and_reconnects_next_frame(self):
        r = self.relay()
        r.from_gatt(bb.CONTROL_UUID.lower(), hello(1))
        self.pairs[0][1].close()                     # Hub 這輪結束，關 TCP
        self.assertFalse(r.from_hub())
        self.assertIsNone(r.sock)
        r.from_gatt(bb.CONTROL_UUID.lower(), hello(1))  # 節點下一輪：同一條 GATT 又說 HELLO
        self.assertEqual(len(self.pairs), 2)
        self.assertTrue(self.pairs[1][1].recv(4096))

    def test_hub_accept_with_hub_node_id_is_not_a_bond_mismatch(self):
        r = self.relay()
        r.from_gatt(bb.CONTROL_UUID.lower(), hello(0xAFDB039E54D353F6))
        hub_side = self.pairs[0][1]
        # Hub 送來的是 stream：channel(1)+len(2)+frame；ACCEPT 裡是 Hub 自己的 node_id
        fr = accept(0xF0ABE3E75464240C)
        hub_side.sendall(bytes([0]) + len(fr).to_bytes(2, "big") + fr)
        self.assertTrue(r.from_hub())
        self.assertIn((0, fr), self.gatt_out)

    def test_different_node_on_gatt_side_is_fatal(self):
        r = self.relay()
        r.from_gatt(bb.CONTROL_UUID.lower(), hello(1))
        with self.assertRaises(bb.FatalBridgeError):
            r.from_gatt(bb.CONTROL_UUID.lower(), hello(2))


class RelayHubDown(unittest.TestCase):
    """Hub 重啟期間：保留 GATT、丟這一輪的 frame、退避後重試（舊行為是 ConnectionRefusedError 往外丟）。"""

    def setUp(self):
        self.now = 100.0
        self.hub_up = False
        self.attempts = 0
        self.pairs = []
        self.logs = []
        self.r = bb.Relay(self.factory, lambda ch, fr: None, log=self.logs.append, clock=lambda: self.now)

    def tearDown(self):
        for a, b in self.pairs:
            a.close()
            b.close()

    def factory(self):
        self.attempts += 1
        if not self.hub_up:
            raise ConnectionRefusedError(111, "Connection refused")
        a, b = socket.socketpair()
        self.pairs.append((a, b))
        return a

    def send(self):
        return self.r.from_gatt(bb.CONTROL_UUID.lower(), hello(1))

    def test_refused_hub_does_not_raise_and_drops_the_frame(self):
        self.assertFalse(self.send())              # 舊行為：ConnectionRefusedError 直接丟出來
        self.assertIsNone(self.r.sock)
        self.assertEqual(self.r.dropped, 1)

    def test_backoff_then_retry_and_recover(self):
        self.assertFalse(self.send())
        self.assertEqual(self.attempts, 1)
        self.assertFalse(self.send())              # 退避期間：不去敲 Hub
        self.assertEqual(self.attempts, 1)
        self.hub_up = True
        self.now += 0.5
        self.assertFalse(self.send())              # 還沒到時間，即使 Hub 已經回來
        self.assertEqual(self.attempts, 1)
        self.now += 1.0
        self.assertTrue(self.send())               # 退避過了：連上、送出
        self.assertEqual(self.attempts, 2)
        self.assertTrue(self.pairs[0][1].recv(4096))
        self.assertTrue(any("丟掉 3 個" in m for m in self.logs))

    def test_backoff_grows_and_is_capped(self):
        waits = []
        for _ in range(6):
            self.send()
            waits.append(self.r.retry_at - self.now)
            self.now = self.r.retry_at
        self.assertEqual(waits, [1.0, 2.0, 4.0, 8.0, 8.0, 8.0])

    def test_gatt_stays_up_bond_still_checked(self):
        self.send()
        with self.assertRaises(bb.FatalBridgeError):   # Hub 掛著也照樣守 bond
            self.r.from_gatt(bb.CONTROL_UUID.lower(), hello(2))

    def test_reconnect_after_send_failure_refused_drops_instead_of_raising(self):
        self.hub_up = True
        self.assertTrue(self.send())
        self.pairs[0][1].close()                   # Hub 掛了：下一次 sendall 先壞
        self.hub_up = False
        self.assertFalse(self.send())
        self.assertIsNone(self.r.sock)


class HubTarget(unittest.TestCase):
    def test_explicit_addr_wins(self):
        self.assertEqual(bb.hub_target({"host": "127.0.0.1", "port": 1}, "192.0.2.249:7788"), ("192.0.2.249", 7788))

    def test_lan_listener_from_hub_file(self):
        info = {"host": "127.0.0.1", "port": 1, "lan_host": "192.0.2.249", "lan_port": 7788}
        self.assertEqual(bb.hub_target(info), ("192.0.2.249", 7788))

    def test_token_listener_is_never_used_for_real_nodes(self):
        with self.assertRaises(ValueError):
            bb.hub_target({"host": "127.0.0.1", "port": 36235})

    def test_bad_addr(self):
        with self.assertRaises(ValueError):
            bb.hub_target({}, "no-port")


class SdkconfigRefresh(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="ew-sdkcfg-"))
        self.proj = self.d / "proj"
        self.out = self.d / "out"
        self.proj.mkdir()
        self.out.mkdir()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_changed_defaults_drop_stale_sdkconfig(self):
        (self.proj / "sdkconfig.defaults").write_text("CONFIG_A=y\n")
        (self.out / "sdkconfig").write_text("# CONFIG_B is not set\n")
        device.refresh_sdkconfig(self.proj, self.out)          # 第一次：沒有戳記 → 重產
        self.assertFalse((self.out / "sdkconfig").exists())
        (self.out / "sdkconfig").write_text("generated\n")
        self.assertFalse(device.refresh_sdkconfig(self.proj, self.out))   # 沒變 → 留著
        self.assertTrue((self.out / "sdkconfig").exists())
        (self.proj / "sdkconfig.defaults").write_text("CONFIG_A=y\nCONFIG_B=y\n")
        self.assertTrue(device.refresh_sdkconfig(self.proj, self.out))    # 變了 → 丟掉
        self.assertFalse((self.out / "sdkconfig").exists())


class FirmwareGuards(unittest.TestCase):
    """韌體在主機上跑不了，這幾條用原始碼守住（和 test_ble_uuids 同一個做法）。"""

    def setUp(self):
        self.ble = (LCD / "components" / "lcd_ble" / "board_ble.cpp").read_text()

    def case_body(self, label):
        m = re.search(r"case " + label + r":(.*?)(?=\n    case |\n    default:)", self.ble, re.S)
        self.assertIsNotNone(m, label)
        return m.group(1)

    def test_bonds_persist_in_nvs(self):
        defaults = (LCD / "sdkconfig.defaults").read_text()
        self.assertRegex(defaults, r"(?m)^CONFIG_BT_NIMBLE_NVS_PERSIST=y$")

    def test_nimble_log_is_warning_or_above_on_every_board(self):
        # 編譯期等級（BT_NIMBLE_LOG_LEVEL）：INFO 會在每次 indicate 印一行，遠端 log 環形緩衝被塞滿。
        for board in ("lcd349", "epd154g"):
            defaults = (ROOT / "firmware" / "idf" / board / "sdkconfig.defaults").read_text()
            self.assertRegex(defaults, r"(?m)^CONFIG_BT_NIMBLE_LOG_LEVEL_WARNING=y$", board)
            for lvl in ("INFO", "DEBUG"):
                self.assertNotRegex(defaults, r"(?m)^CONFIG_BT_NIMBLE_LOG_LEVEL_%s=y$" % lvl, board)

    def test_notify_tx_callback_never_takes_the_lock(self):
        body = self.case_body("BLE_GAP_EVENT_NOTIFY_TX")
        code = "\n".join(l.split("//")[0] for l in body.splitlines())
        self.assertNotIn("xSemaphoreTake", code)
        self.assertNotIn("pump_tx_locked", code)

    def test_disconnect_readvertises(self):
        self.assertIn("readvertise_if_wanted()", self.case_body("BLE_GAP_EVENT_DISCONNECT"))

    def test_busy_set_before_indicate(self):
        m = re.search(r"void pump_tx_locked\(\) \{(.*?)\n\}", self.ble, re.S)
        body = m.group(1)
        self.assertLess(body.index("g_indicate_busy = true"), body.index("ble_gatts_indicate_custom"))


if __name__ == "__main__":
    unittest.main()
