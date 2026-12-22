"""host.status 提供者（hostnode/hoststatus.py）：用假的 /proc 與 hwmon 目錄（寫在 /var/tmp 的暫存目錄），不碰主機真正的檔案、不跑真的命令。"""
import asyncio
import shutil
import tempfile
import unittest
from pathlib import Path

import contract
from hub.client import Client, RpcError
from hostnode import hostactions as H
from hostnode import hoststatus as S
from tests.fake_device.node import FakeDevice
from tests.support_async import TOKEN, asynctest

STAT_A = "cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 50 0 50 350 50 0 0 0 0 0\n"
STAT_B = "cpu  200 0 200 750 150 0 0 0 0 0\ncpu0 100 0 100 375 75 0 0 0 0 0\n"      # total +300、idle +100 → 67%
MEMINFO = "MemTotal:       127386140 kB\nMemFree:        10630724 kB\nMemAvailable:   40748608 kB\nBuffers: 1 kB\n"
UNIT_ON = "ActiveEnterTimestampMonotonic=170761100589\nActiveState=active\n"
UNIT_OFF = "ActiveEnterTimestampMonotonic=0\nActiveState=inactive\n"


class Clock:
    def __init__(self, t=171000.0):
        self.t = t

    def __call__(self):
        return self.t


class Fake(unittest.TestCase):
    """假的主機：proc、hwmon 目錄；時鐘；sleep 會記錄並把 /proc/stat 換成下一份（模擬「隔了一小段時間」）。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="hoststatus-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.proc, self.hwmon = self.tmp / "proc", self.tmp / "hwmon"
        self.proc.mkdir()
        self.hwmon.mkdir()
        self.clock = Clock()
        self.sleeps = []
        self.write("stat", STAT_A)
        self.write("meminfo", MEMINFO)
        self.after_sleep = STAT_B

    def write(self, name, text):
        (self.proc / name).write_text(text)

    def hw(self, num, name, **files):
        d = self.hwmon / ("hwmon%d" % num)
        d.mkdir(exist_ok=True)
        (d / "name").write_text(name + "\n")
        for k, v in files.items():
            (d / k).write_text("%s\n" % v)

    def full_hw(self):
        self.hw(3, "BAT0", power1_input=0)
        self.hw(8, "amdgpu", power1_average=14331000, power1_input=15000000, temp1_input=50000)
        self.hw(9, "k10temp", temp1_input=54125)

    async def sleep(self, s):
        self.sleeps.append(s)
        if self.after_sleep is not None:
            self.write("stat", self.after_sleep)

    def source(self, runner=None):
        return S.HostStatusSource(self.proc, self.hwmon, runner=runner or H.FixtureRunner({}), monotonic=self.clock, sleep=self.sleep)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 10))


class ReadTests(Fake):
    def test_full_read_from_fixture_files(self):
        self.full_hw()
        runner = H.FixtureRunner(lambda argv: (0, UNIT_ON))

        async def go():
            r = await self.source(runner).read()
            self.assertIsInstance(r.pop("now"), int)                                          # 主機的現在與時區（app 算日期用）：照真的時鐘，只驗型別
            self.assertIsInstance(r.pop("utc_offset_minutes"), int)
            self.assertEqual(r, {"cpu_pct": 67, "mem_used_gb": 83, "mem_total_gb": 121,      # 127386140 kB＝121.5 GiB；已用＝總量−可用＝82.6 GiB
                                 "power_w": 14, "temp_c": 54,                                # amdgpu power1_average 14.33 W；k10temp 54.1 與 amdgpu 50 取高
                                 "hub_up_s": 238})                                           # 171000.0 − 170761.100589
        run(go())

    def test_missing_sensors_are_omitted_not_zero(self):
        async def go():
            r = await self.source().read()            # 沒有 hwmon 目錄內容、systemctl 回空
            self.assertEqual(set(r) - {"now", "utc_offset_minutes"}, {"cpu_pct", "mem_used_gb", "mem_total_gb"})
            self.write("meminfo", "")
            self.write("stat", "")
            r = await self.source().read()
            self.assertEqual(set(r) - {"now", "utc_offset_minutes"}, set())                   # 讀不到的全省略；provider 另外把缺必要欄位當成錯誤
        run(go())

    def test_power_source_choice(self):
        async def go():
            self.hw(3, "BAT0", power1_input=0)                    # AC 供電：電池讀 0 不算
            self.assertNotIn("power_w", await self.source().read())
            self.hw(3, "BAT0", power1_input=23400000)             # 用電池：整機的放電功率
            self.assertEqual((await self.source().read())["power_w"], 23)
            self.hw(8, "amdgpu", power1_input=16600000)           # 有 amdgpu 就優先（沒有 average 用 input）
            self.assertEqual((await self.source().read())["power_w"], 17)
            self.hw(8, "amdgpu", power1_average=14331000, power1_input=16600000)
            self.assertEqual((await self.source().read())["power_w"], 14)
        run(go())

    def test_hwmon_found_by_name_not_number(self):
        async def go():
            self.hw(21, "k10temp", temp1_input=61900)
            self.hw(2, "acpitz", temp1_input=99000)               # 不相干的感測器不能被讀進來
            self.assertEqual((await self.source().read())["temp_c"], 62)
            self.hw(8, "amdgpu", temp1_input=71400)                # 內顯比較熱：取較高的
            self.assertEqual((await self.source().read())["temp_c"], 71)
            self.hw(21, "k10temp")                                 # k10temp 沒讀數：只剩內顯
            (self.hwmon / "hwmon21" / "temp1_input").unlink()
            self.assertEqual((await self.source().read())["temp_c"], 71)
        run(go())

    def test_cpu_sampling_rules(self):
        async def go():
            s = self.source()
            self.assertEqual((await s.read())["cpu_pct"], 67)
            self.assertEqual(len(self.sleeps), 1)                  # 第一次：現場取兩次樣
            self.write("stat", "cpu  200 0 200 750 150 0 0 0 0 0\n")   # 一模一樣、時間幾乎沒走：沿用上次
            self.clock.t += 0.2
            self.assertEqual((await s.read())["cpu_pct"], 67)
            self.assertEqual(len(self.sleeps), 1)
            self.write("stat", "cpu  200 0 200 950 150 0 0 0 0 0\n")   # 5 秒後：只多了 200 個閒置 → 0%（不再 sleep，用兩次讀之間的差）
            self.clock.t += 5
            self.assertEqual((await s.read())["cpu_pct"], 0)
            self.assertEqual(len(self.sleeps), 1)
            self.write("stat", "cpu  500 0 200 950 150 0 0 0 0 0\n")   # 一小時後：區間太長不代表現在，重新現場取樣
            self.after_sleep = "cpu  600 0 200 950 150 0 0 0 0 0\n"
            self.clock.t += 3600
            self.assertEqual((await s.read())["cpu_pct"], 100)
            self.assertEqual(len(self.sleeps), 2)
        run(go())


class HubUptimeTests(Fake):
    def test_argv_is_absolute_and_cached(self):
        runner = H.FixtureRunner(lambda argv: (0, UNIT_ON))

        async def go():
            s = self.source(runner)
            self.assertEqual((await s.read())["hub_up_s"], 238)
            self.clock.t += 10
            self.assertEqual((await s.read())["hub_up_s"], 248)     # 快取的是「啟動時間點」：秒數照時鐘走
            self.assertEqual(len(runner.calls), 1)
            self.clock.t += 30
            self.assertEqual((await s.read())["hub_up_s"], 278)
            self.assertEqual(len(runner.calls), 2)                  # 超過 30 秒才重問
            self.assertEqual(runner.calls[0], (["/usr/bin/systemctl", "--user", "show", "edgeweave-hub", "-p", "ActiveState",
                                                "-p", "ActiveEnterTimestampMonotonic"], True))
        run(go())

    def test_not_running_or_unreadable_is_omitted(self):
        async def go():
            for reply in ((0, UNIT_OFF), (1, ""), "timeout", "spawn_failed", (0, "garbage")):
                r = await self.source(H.FixtureRunner(lambda argv, rp=reply: rp)).read()
                self.assertNotIn("hub_up_s", r, reply)
        run(go())

    def test_restart_is_noticed_after_cache_expires(self):
        replies = [(0, UNIT_ON), (0, "ActiveEnterTimestampMonotonic=170999000000\nActiveState=active\n")]

        async def go():
            s = self.source(H.FixtureRunner(lambda argv: replies.pop(0)))
            self.assertEqual((await s.read())["hub_up_s"], 238)
            self.clock.t += 31
            self.assertEqual((await s.read())["hub_up_s"], 32)      # Hub 重啟過：從新的啟動時間點算
        run(go())


class OnTheFakeDeviceTests(unittest.TestCase):
    @asynctest
    async def test_read_over_rpc_and_contract_shape(self, env):
        n = FakeDevice("host-services", "host", TOKEN, host_status=S.FixedHostStatus(), host_actions=H.Catalog(None))
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        t = Client("tool", "tool", [], TOKEN)
        await t.connect("127.0.0.1", env.hub.port)
        env.clients.append(t)
        await t.watch_directory()
        cap = next(c for c in env.hub.directory.nodes[n.client.node_id]["caps"] if c["kind"] == "host.status")
        self.assertEqual((cap["id"], cap["spec"], cap["methods"]), ("hoststatus", {}, ["read"]))
        self.assertEqual(contract.load()["capabilities"]["host.status"]["permission"], "read")
        r = await t.rpc(n.client.node_id, "hoststatus", "read", {})
        self.assertEqual(r["cpu_pct"], 12)
        self.assertEqual(sorted(r), ["cpu_pct", "hub_up_s", "mem_total_gb", "mem_used_gb", "power_w", "temp_c"])

    @asynctest
    async def test_optional_fields_may_be_missing_but_required_may_not(self, env):
        fixed = S.FixedHostStatus({"cpu_pct": 5, "mem_used_gb": 1, "mem_total_gb": 2})
        n = FakeDevice("host-services", "host", TOKEN, host_status=fixed, host_actions=H.Catalog(None))
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        t = Client("tool", "tool", [], TOKEN)
        await t.connect("127.0.0.1", env.hub.port)
        env.clients.append(t)
        self.assertEqual(await t.rpc(n.client.node_id, "hoststatus", "read", {}), {"cpu_pct": 5, "mem_used_gb": 1, "mem_total_gb": 2})
        fixed.values = {"mem_used_gb": 1, "mem_total_gb": 2}
        with self.assertRaises(RpcError) as cm:
            await t.rpc(n.client.node_id, "hoststatus", "read", {})
        self.assertIn("unavailable", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
