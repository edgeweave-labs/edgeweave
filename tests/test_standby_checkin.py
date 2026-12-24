"""有線待命的定時 check-in（node_core，主機版 C 節點）。

問題（2026-11-20 真機）：lcd349 插著 USB 進入有線待命後，只有 tap、BOOT、新的 BLE link 或 USB wake 才會跑新的一輪，
Hub 公告的 OTA 與 app 要推的新畫面要等有人碰它。規則（docs/reference/sleep-cycle.md）：待命時和深睡共用同一個「下次醒來」的時間
（`result.sleep_seconds`：app 的 hint、沒人理就是上次的間隔、連線失敗就是退避），但最多等 `standby_checkin_s`（預設 300 秒），
到了就自己再跑一輪（wake 原因 timer），做完回待命。失敗照 backoff 退避，不低於 `min_sleep_s`。

這裡跑的是 Linux 上的 C 節點，不是真機；時間用 --min-sleep／--backoff-*／--standby-checkin 縮到秒級。
"""
import asyncio
import json
import socket
import time
import unittest

from hub.hub import Hub
from tests.support_env import TOKEN
from tests.support_fw import FwNode

FAST = ("--usb", "--min-sleep", "1")


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


async def read_event(node, timeout=30.0):
    line = await asyncio.wait_for(node.proc.stdout.readline(), timeout)
    if not line:
        raise RuntimeError("C 節點結束了：%s" % (await node.proc.stderr.read()).decode()[-300:])
    return json.loads(line)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class StandbyCheckin(unittest.TestCase):
    def test_standby_runs_a_round_by_itself_and_goes_back(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("chk1", hub.port, deep=True, wait_ms=200, extra=FAST + ("--standby-checkin", "2"))
            await node.start()
            try:
                first = await read_event(node)
                self.assertEqual(first["event"], "standby", first)
                self.assertEqual(first["connects"], 1, first)
                t0 = time.monotonic()
                second = await read_event(node, 15)                      # 沒有人碰它：自己再跑一輪
                dt = time.monotonic() - t0
                self.assertEqual(second["event"], "standby", second)     # 做完又回待命
                self.assertEqual(second["connects"], 2, second)          # 真的連了 Hub、不是假的
                self.assertEqual(second["wake"], "timer", second)        # 原因是 timer，app 看得出是定時的
                self.assertGreaterEqual(dt, 1.5, "check-in 不該馬上就跑（要等 standby_checkin_s）")
                self.assertLess(dt, 8.0)
                third = await read_event(node, 15)                       # 持續定時，不是只有一次
                self.assertEqual(third["connects"], 3, third)
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_zero_turns_it_off(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("chk0", hub.port, deep=True, wait_ms=200, extra=FAST + ("--standby-checkin", "0"))
            await node.start()
            try:
                first = await read_event(node)
                self.assertEqual(first["event"], "standby", first)
                with self.assertRaises(asyncio.TimeoutError):
                    await read_event(node, 4)
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_default_is_five_minutes(self):
        # 沒設定就是 300 秒：4 秒內不會再跑；設定值由 --standby-checkin 覆蓋，板子不寫死
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("chkd", hub.port, deep=True, wait_ms=200, extra=("--usb",))
            await node.start()
            try:
                first = await read_event(node)
                self.assertEqual(first["standby_checkin_s"], 300, first)
                with self.assertRaises(asyncio.TimeoutError):
                    await read_event(node, 3)
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_failures_back_off_and_never_spin(self):
        # Hub 不在：連續失敗。間隔照 backoff（1、2 秒…）加倍，到 standby_checkin_s（4 秒）封頂；不會緊密迴圈
        async def go():
            node = FwNode("chkf", free_port(), deep=True, wait_ms=200,
                          extra=FAST + ("--standby-checkin", "4", "--backoff-base", "1", "--backoff-max", "60",
                                        "--verbose"))
            await node.start()
            err_lines = []

            async def drain():
                while True:
                    line = await node.proc.stderr.readline()
                    if not line:
                        return
                    err_lines.append(line.decode(errors="replace"))
            drainer = asyncio.ensure_future(drain())
            # 每一行 stdout 一到就蓋印（專門的 drain 工作，不等主工作讀完再量）：印的時間和節點的
            # h_now 是同一個系統單調時鐘（CLOCK_MONOTONIC），所以第一格量到的是節點實際等了多久，
            # 不是讀取端什麼時候被排班叫醒。第一格的下限因此照量，門檻不放寬。
            stamps = []

            async def drain_out():
                while True:
                    line = await node.proc.stdout.readline()
                    if not line:
                        return
                    at = time.monotonic()
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        continue
                    if ev.get("event") == "standby":
                        stamps.append(at)
            drainer_out = asyncio.ensure_future(drain_out())
            try:
                end = time.monotonic() + 30
                while len(stamps) < 5:
                    self.assertLess(time.monotonic(), end, "standby 事件只有 %d 筆" % len(stamps))
                    await asyncio.sleep(0.05)
                gaps = [round(b - a, 1) for a, b in zip(stamps, stamps[1:])]
                # 失敗 1 次後等 1 秒、2 次後等 2 秒、之後 4 秒（被 standby_checkin_s 封頂）
                self.assertGreaterEqual(gaps[0], 0.8, gaps)   # 第一次實際醒來不早於預期（節點端同一單調時鐘）
                self.assertLess(gaps[0], 2.0, gaps)
                self.assertGreaterEqual(gaps[1], 1.8, gaps)
                self.assertLess(gaps[1], 3.5, gaps)
                self.assertGreaterEqual(gaps[2], 3.8, gaps)
                self.assertGreaterEqual(gaps[3], 3.8, gaps)
                self.assertTrue(all(g >= 0.8 for g in gaps), gaps)
            finally:
                await node.close()
                await drainer
                await drainer_out
            # 排程值看節點自己報的（每輪報預定等幾秒）：實際第一格由上面的蓋印量，兩邊都要對
            import re
            dues = [int(m.group(1)) for line in err_lines for m in [re.search(r"check-in due after (\d+) s", line)] if m]
            self.assertEqual(dues[:4], [1, 2, 4, 4], err_lines[-8:])
        run(go())

    def test_floor_is_min_sleep(self):
        # standby_checkin_s 設得比 min_sleep_s 小也不會比 min_sleep_s 更頻繁（不緊密迴圈）
        async def go():
            node = FwNode("chkm", free_port(), deep=True, wait_ms=200,
                          extra=("--usb", "--min-sleep", "2", "--standby-checkin", "1", "--backoff-base", "1"))
            await node.start()
            try:
                await read_event(node, 10)
                t0 = time.monotonic()
                await read_event(node, 10)
                self.assertGreaterEqual(time.monotonic() - t0, 1.8)
            finally:
                await node.close()
        run(go())

    def test_an_app_hint_shorter_than_the_cap_is_honoured(self):
        # 和深睡共用同一個時間：app 說 3 秒後再來，待命就 3 秒後再跑（比 standby_checkin_s 短的 hint 不被拉長）
        async def go():
            from hub import ids
            from hub.firmware import _Caller
            hub = Hub(TOKEN)
            await hub.start()
            caller = _Caller(hub)
            hub.register_app(caller)
            node = FwNode("chkh", hub.port, deep=True, wait_ms=15000, extra=FAST + ("--standby-checkin", "60"))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                nid = ids.node_id_for("chkh")
                r = await caller.call(nid, "sleep", "hint", {"next_wake_seconds": 3})
                self.assertTrue(r.get("ok"), r)
                first = await read_event(node, 20)
                self.assertEqual(first["event"], "standby", first)
                t0 = time.monotonic()
                second = await read_event(node, 20)
                dt = time.monotonic() - t0
                self.assertEqual(second["connects"], 2, second)
                # 3 秒（hint）＋這一輪等 app 的 wait_ms（15 秒）；若被拉長到 standby_checkin_s（60 秒）就會超過 30
                self.assertGreaterEqual(dt, 2.0)
                self.assertLess(dt, 30.0)
            finally:
                await node.close()
                await hub.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
