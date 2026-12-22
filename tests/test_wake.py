"""會深度睡眠的節點：「醒了」驅動（node.sleep 的 woke）。Python 假裝置版；C 節點版在 tests/test_node_fw.py，兩邊用同一組情境。

時間：app 用虛擬時鐘（tests/support_env.py；app 是 tests/apps/wake-ticker）；節點「睡多久」是回傳值，測試用 tick() 把虛擬時鐘撥過去，不真的等。
只有「沒人理我」的逾時用真實時間（0.3 秒的短窗口）。
"""
import asyncio
import socket
import unittest

import contract
from hub.hub import Hub
from tests.fake_device.node import (BACKOFF_BASE, BACKOFF_MAX, DEFAULT_INTERVAL, MAX_HOLD, OFFLINE_AFTER, FakeDevice)
from tests.support_env import EPAPER, C6, TICKER, TOKEN, Env
from tests.support_async import TOKEN as PLAIN_TOKEN, asynctest


def closed_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ContractTests(unittest.TestCase):
    def test_woke_is_a_data_point_with_a_reason(self):
        c = contract.load()
        self.assertEqual(c["capabilities"]["node.sleep"]["data"]["woke"]["type"], "Wake")
        self.assertEqual(c["enums"]["WakeReason"], ["first_boot", "timer", "button", "other"])
        self.assertEqual(list(c["types"]["Wake"]), ["reason", "missed", "failures", "offline", "reset", "boot", "power", "fail_log"])
        self.assertEqual(sorted(c["capabilities"]["node.sleep"]["methods"]), ["hint", "hold", "settled", "status"])

    def test_woke_value_is_checked_by_the_contract(self):
        ck = contract.checker()
        ck.check("Wake", {"reason": "timer", "missed": 0, "failures": 0, "offline": False})
        for bad in ({"reason": "sneeze", "missed": 0, "failures": 0, "offline": False},
                    {"reason": "timer", "missed": 0, "failures": 0}):
            with self.assertRaises(ValueError):
                ck.check("Wake", bad)

    def test_reset_and_boot_are_optional_and_checked_by_the_contract(self):
        c = contract.load()
        self.assertEqual(c["types"]["Wake"]["reset"], "ResetReason?")
        self.assertEqual(c["types"]["Wake"]["boot"], "int?")
        self.assertIn("power_on", c["enums"]["ResetReason"])
        self.assertIn("brownout", c["enums"]["ResetReason"])
        ck = contract.checker()
        base = {"reason": "timer", "missed": 0, "failures": 0, "offline": False}
        ck.check("Wake", dict(base, reset="deep_sleep", boot=7))
        ck.check("Wake", dict(base, reset="power_on"))
        for bad in (dict(base, reset="sneeze"), dict(base, boot="seven")):
            with self.assertRaises(ValueError):
                ck.check("Wake", bad)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


def woke_values(env, name="screen0"):
    """Hub 看到的、這個節點發布的所有 woke 數據點的值。"""
    return [e["value"] for e in env.hub.trace.events
            if e["ev"] == "publish" and e.get("name") == name and e.get("data") == "woke" and e.get("status") == "ACCEPTED"]


def hints(env, name="screen0"):
    return [e for e in env.hub.trace.events if e["ev"] == "rpc_request" and e.get("method") == "hint"
            and e.get("target") == name and e.get("status") == "forwarded"]


class WokeDrivenAppTests(unittest.TestCase):
    def test_wake_then_picture_then_sleep_900(self):
        """醒來 → app 收到 woke → 送新畫面（帶 next_wake_seconds）→ 節點睡 900 秒。"""
        async def go():
            async with Env(deep={"screen0"}, app_dir=TICKER) as env:
                n = env.nodes["screen0"]
                spec = next(c["spec"] for c in n.caps if c["kind"] == "node.sleep")
                self.assertEqual(spec, {"deep": True})
                self.assertEqual(env.shows(), [])                     # 深睡的螢幕沒有計時驅動：沒醒來就什麼都不畫
                r = await env.cycle("screen0", "first_boot")
                self.assertTrue(r["answered"] and r["connected"], r)
                self.assertEqual(r["sleep_seconds"], 900)
                self.assertEqual(len(env.shows()), 1)
                self.assertEqual(env.shows()[0]["args"]["next_wake_seconds"], 900)
                self.assertEqual(woke_values(env), [{"reason": "first_boot", "missed": 0, "failures": 0, "offline": False}])
                self.assertEqual(env.app_errors(), [])
        run(go())

    def test_wake_with_unchanged_content_only_gets_a_hint(self):
        async def go():
            async with Env(deep={"screen0"}, app_dir=TICKER) as env:
                self.assertEqual((await env.cycle("screen0", "first_boot"))["sleep_seconds"], 900)
                await env.tick(900)
                r = await env.cycle("screen0", "timer")
                self.assertTrue(r["answered"], r)
                self.assertEqual(len(env.shows()), 1)                 # 沒有新畫面
                self.assertEqual(len(hints(env)), 1)                  # 只收到 hint
                self.assertEqual(r["sleep_seconds"], 900)
                await env.tick(900)
                r = await env.cycle("screen0", "timer")               # 連續兩次沒變：間隔拉長到 30 分鐘
                self.assertEqual((len(env.shows()), len(hints(env)), r["sleep_seconds"]), (1, 2, 1800))
                self.assertEqual([w["reason"] for w in woke_values(env)], ["first_boot", "timer", "timer"])
                self.assertEqual(env.app_errors(), [])
        run(go())

    def test_the_app_keeps_working_after_the_node_went_away_and_came_back(self):
        """睡覺＝斷線：app 看到 lost，節點回來看到 found；同一個 handle 繼續用，沒有任何 app 錯誤。"""
        async def go():
            async with Env(deep={"screen0"}, app_dir=TICKER) as env:
                for _ in range(3):
                    r = await env.cycle("screen0", "timer")
                    self.assertTrue(r["answered"], r)
                    await env.tick(900)
                self.assertGreaterEqual(len(env.trace_events("app_cap_lost")), 2)
                self.assertGreaterEqual(len(env.trace_events("app_cap_found")), 2)
                self.assertEqual(env.app_errors(), [])
                # 每次醒來都是新的開機（boot_id 不同）
                boots = [e["boot_id"] for e in env.trace_events("manifest", name="screen0")]
                self.assertEqual(len(set(boots)), len(boots))
        run(go())

    def test_sim_node_reports_reset_and_boot_only_when_it_has_them(self):
        async def go():
            hub = Hub(PLAIN_TOKEN)
            await hub.start()
            n = FakeDevice(EPAPER, "diag", PLAIN_TOKEN, deep=True)
            try:
                await n.cycle("127.0.0.1", hub.port, "first_boot", wait=0.2)
                n.boot_info = {"reset": "brownout", "boot": 3}
                await n.cycle("127.0.0.1", hub.port, "timer", wait=0.2)
                got = [e["value"] for e in hub.trace.find("publish", data="woke") if e.get("status") == "ACCEPTED"]
                self.assertNotIn("reset", got[0])
                self.assertNotIn("boot", got[0])
                self.assertEqual((got[1]["reset"], got[1]["boot"]), ("brownout", 3))
            finally:
                await n.close()
                await hub.stop()
        run(go())

    def test_nobody_answers_node_goes_back_to_sleep_and_reports_it_next_time(self):
        async def go():
            hub = Hub(PLAIN_TOKEN)
            await hub.start()
            n = FakeDevice(EPAPER, "lonely", PLAIN_TOKEN, deep=True)
            try:
                r1 = await n.cycle("127.0.0.1", hub.port, "first_boot", wait=0.3)
                self.assertEqual((r1["answered"], r1["missed"], r1["sleep_seconds"]), (False, 1, DEFAULT_INTERVAL))
                r2 = await n.cycle("127.0.0.1", hub.port, "timer", wait=0.3)
                self.assertEqual((r2["answered"], r2["missed"], r2["sleep_seconds"]), (False, 2, DEFAULT_INTERVAL))
                got = [e["value"] for e in hub.trace.find("publish", data="woke")]
                self.assertEqual([g["missed"] for g in got], [0, 1])      # 第二次醒來時回報「上次沒人理我」
            finally:
                await n.close()
                await hub.stop()
        run(go())

    def test_unreachable_hub_backs_off_exponentially_and_marks_offline_only_after_a_threshold(self):
        async def go():
            n = FakeDevice(EPAPER, "lonely", PLAIN_TOKEN, deep=True)
            port = closed_port()
            seen = []
            for _ in range(5):
                r = await n.cycle("127.0.0.1", port, "timer", wait=0.2)
                seen.append((r["connected"], r["sleep_seconds"], r["offline"]))
            self.assertEqual(seen, [(False, 60, False), (False, 120, False), (False, 240, True),
                                    (False, 480, True), (False, 960, True)])
            self.assertEqual(BACKOFF_BASE * 2 ** 10, 61440)
            for _ in range(8):
                r = await n.cycle("127.0.0.1", port, "timer", wait=0.2)
            self.assertEqual(r["sleep_seconds"], BACKOFF_MAX)              # 有上限
            # Hub 回來了：第一次連上的 woke 會帶「剛才失敗了幾次、畫面上有離線標記」
            hub = Hub(PLAIN_TOKEN)
            await hub.start()
            try:
                r = await n.cycle("127.0.0.1", hub.port, "timer", wait=0.2)
                self.assertTrue(r["connected"])
                w = [e["value"] for e in hub.trace.find("publish", data="woke")][0]
                self.assertEqual((w["failures"], w["offline"]), (13, True))
                self.assertEqual(n.persist["failures"], 0)
                self.assertEqual([e["code"] for e in w["fail_log"]], ["hub_refused"] * 8, "the last 8 of the 13 failed rounds, and why: nothing listens on that port")
                contract.checker().check("Wake", w)
                self.assertEqual(n.fail_log, [], "reported once: the Hub has them")
            finally:
                await n.close()
                await hub.stop()
        run(go())


class MixedScreensTests(unittest.TestCase):
    def test_one_app_serves_a_sleeping_screen_and_a_timer_screen(self):
        """同一份 app：深睡的螢幕等醒來、另一塊（沒有 node.sleep 的 C6）照計時，互不影響。"""
        async def go():
            async with Env(boards=(EPAPER, C6), deep={"screen0"}, app_dir=TICKER) as env:
                self.assertEqual(len(env.shows("screen0")), 0)
                self.assertEqual(len(env.shows("screen1")), 1)         # 計時的螢幕一開始就畫了
                await env.tick(900)
                self.assertEqual(len(env.shows("screen0")), 0)         # 睡著的螢幕沒有被打擾
                r = await env.cycle("screen0", "timer")
                self.assertTrue(r["answered"], r)
                self.assertEqual(len(env.shows("screen0")), 1)
                self.assertEqual(env.app_errors(), [])
        run(go())

    def test_timer_screens_are_unchanged_when_node_sleep_says_not_deep(self):
        """node.sleep 但 deep＝false（原本的模擬板）：維持計時，沒有人發 woke 也照畫。"""
        async def go():
            async with Env(app_dir=TICKER) as env:
                self.assertEqual(len(env.shows()), 1)
                self.assertEqual(woke_values(env), [])
        run(go())


class HoldTests(unittest.TestCase):
    @asynctest
    async def test_hold_validates_and_records(self, env):
        from tests.support_env import FakeClock
        clock = FakeClock()
        n = FakeDevice(EPAPER, "d", PLAIN_TOKEN, clock=clock)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        tool = await env.client("tool")
        nid = n.client.node_id
        self.assertEqual(await tool.rpc(nid, "sleep", "hold", {"seconds": 120}), {"ok": True})
        self.assertEqual(n.hold_until, clock() + 120)
        r = await tool.rpc(nid, "sleep", "hold", {"seconds": MAX_HOLD + 1})
        self.assertFalse(r["ok"])
        self.assertEqual(n.hold_until, clock() + 120)


if __name__ == "__main__":
    unittest.main()
