"""BLE 橋的「沒收到廣播」不再每分鐘一行（2026-11-20：觸控條斷電後 21.5 小時，journald 被每分鐘一行洗掉，
01:50–03:40 的關鍵時段查不到）。只講狀態變化：第一次沒聽到、每 30 分鐘一行摘要、聽到了（含不見了多久）。純邏輯，不碰 BlueZ。"""
import time
import unittest
from unittest import mock

from link import ble_bridge as bb

ADDR = "AA:BB:CC:DD:EE:FF"


class Clock:
    def __init__(self, t0=1_000_000.0):
        self.t = t0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def watch(summary_s=1800.0):
    c, out = Clock(), []
    w = bb.AdvertWatch(ADDR, log=out.append, clock=c, wall=c, summary_s=summary_s)
    return w, c, out


class AdvertWatchTests(unittest.TestCase):
    def test_a_long_outage_is_three_kinds_of_lines_not_one_per_retry(self):
        w, c, out = watch()
        for _ in range(180):                       # 三小時，每分鐘試一次
            w.missed(30)
            c.advance(60)
        # 第一次 1 行 + 每 30 分鐘 1 行摘要（3 小時內 5 次：30、60、90、120、150 分鐘；180 分鐘那次在最後一次 advance 之後沒有再呼叫）
        self.assertEqual(len(out), 1 + 5, out)
        self.assertIn("沒收到", out[0])
        self.assertIn("起", out[0])
        self.assertTrue(all("還是沒收到" in l for l in out[1:]))
        self.assertIn("30 分鐘", out[1])

    def test_summary_says_since_when_how_long_and_how_many_tries(self):
        w, c, out = watch()
        w.missed(30)
        c.advance(1800)
        w.missed(30)
        self.assertEqual(len(out), 2)
        self.assertIn("30 分鐘", out[1])
        self.assertIn("2 次", out[1])
        self.assertIn(time.strftime("%H:%M", time.localtime(c.t - 1800)), out[1])

    def test_coming_back_says_how_long_it_was_gone_and_resets(self):
        w, c, out = watch()
        w.missed(30)
        c.advance(7500)                            # 2 小時 5 分
        w.missed(30)
        w.heard()
        self.assertIn("收到", out[-1])
        self.assertIn("2 小時 5 分", out[-1])
        self.assertIn("2 次", out[-1])
        n = len(out)
        w.heard()                                   # 沒有「沒聽到」的記錄：不印
        self.assertEqual(len(out), n)
        w.missed(30)                                # 下一段從頭算：又是一行「第一次」
        self.assertEqual(len(out), n + 1)
        self.assertNotIn("還是", out[-1])

    def test_heard_without_ever_missing_is_silent(self):
        w, c, out = watch()
        w.heard()
        self.assertEqual(out, [])

    def test_span_wording(self):
        self.assertEqual(bb._span(45), "45 秒")
        self.assertEqual(bb._span(600), "10 分鐘")
        self.assertEqual(bb._span(3 * 3600 + 20 * 60), "3 小時 20 分")


class BridgeLoopTests(unittest.TestCase):
    def test_run_forever_prints_nothing_per_retry_while_there_is_no_advert(self):
        b = bb.Bridge(ADDR, "127.0.0.1", 1)
        said = []
        b.advert = bb.AdvertWatch(ADDR, log=said.append)
        calls = {"n": 0}

        def run():
            calls["n"] += 1
            if calls["n"] > 30:
                raise bb.FatalBridgeError("stop")
            b.advert.missed(30)
            raise bb.NoAdvertError("30 秒內沒收到")
        b.run = run
        with mock.patch("builtins.print") as pr:
            with self.assertRaises(bb.FatalBridgeError):
                b.run_forever(sleep=lambda s: None)
        self.assertEqual(len(said), 1)             # 30 次重試只有第一次說話（時鐘沒動，沒到摘要）
        pr.assert_not_called()                     # 「這次斷了…」也不印

    def test_other_bridge_errors_are_still_printed(self):
        b = bb.Bridge(ADDR, "127.0.0.1", 1)
        calls = {"n": 0}

        def run():
            calls["n"] += 1
            if calls["n"] > 2:
                raise bb.FatalBridgeError("stop")
            raise bb.BridgeError("GATT 斷線了")
        b.run = run
        b.device_connected = lambda: False
        with mock.patch("builtins.print") as pr:
            with self.assertRaises(bb.FatalBridgeError):
                b.run_forever(sleep=lambda s: None)
        self.assertEqual(pr.call_count, 2)

    def test_wait_advertising_reports_through_the_watch_and_raises_no_advert(self):
        b = bb.Bridge(ADDR, "127.0.0.1", 1, scan_seconds=0)
        said = []
        b.advert = bb.AdvertWatch(ADDR, log=said.append)
        b._find_device = lambda: (None, None)
        with self.assertRaises(bb.NoAdvertError):
            b._wait_advertising(time.monotonic() - 1)
        self.assertEqual(len(said), 1)
        b._find_device = lambda: ("/org/bluez/hci0/dev_AA", {"RSSI": -60})
        self.assertEqual(b._wait_advertising(time.monotonic() + 5), "/org/bluez/hci0/dev_AA")
        self.assertEqual(len(said), 2)
        self.assertIn("收到", said[1])

    def test_no_advert_is_a_bridge_error_but_not_fatal(self):
        self.assertTrue(issubclass(bb.NoAdvertError, bb.BridgeError))
        self.assertFalse(issubclass(bb.NoAdvertError, bb.FatalBridgeError))


if __name__ == "__main__":
    unittest.main()
