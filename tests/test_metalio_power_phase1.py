"""Metalio 電源架構第 1 階段（docs/design/metalio-power.md）：Hub 的「沒有更多了」標記（node.sleep.settled）、woke 帶的電源紀錄、
`weave device health` 的耗電摘要，以及韌體的電源管理設定（照原廠）與 SOURCE.md 偏差紀錄。

韌體在主機上跑不了：標記與紀錄用 C 節點（firmware/host，和真機同一份 node_core）與真的 Hub 驗；IDF 接線用原始碼釘住。
"""
import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path

from cli import health
from hub.firmware import FirmwareManager
from hub.hub import Hub
from hub.settle import HubSettle
from tests.support import ROOT
from tests.support_env import TOKEN
from tests.support_fw import FwNode

IDF = ROOT / "firmware" / "idf" / "metalio"
BOARD = IDF / "components" / "metalio_board"
MAIN = IDF / "main"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


async def read_event(node, timeout=30.0):
    line = await asyncio.wait_for(node.proc.stdout.readline(), timeout)
    if not line:
        raise RuntimeError("C 節點結束了：%s" % (await node.proc.stderr.read()).decode()[-300:])
    return json.loads(line)


def events(hub, name):
    return [e for e in hub.trace.events if e["ev"] == name]


class SettledMarker(unittest.TestCase):
    def test_node_gets_the_marker_after_the_hub_has_nothing_queued(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            s = HubSettle(hub, None, quiet_s=0.3, poll_s=0.05)
            node = FwNode("settle1", hub.port, deep=True, wait_ms=4000)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                await asyncio.wait_for(s.idle(), 10)
                self.assertEqual(len(events(hub, "settled")), 1, hub.trace.events[-6:])
                self.assertEqual(events(hub, "settle_failed"), [])
                ev = await read_event(node)
                self.assertEqual(ev["event"], "cycle", ev)
                self.assertEqual(ev["settled"], 1, ev)                       # 核心記下了（電源迴圈用它決定提早睡）
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_nothing_is_sent_while_an_ota_is_in_flight_or_an_rpc_is_pending(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
                fw = FirmwareManager(hub, Path(td) / "fw")
                s = HubSettle(hub, fw, quiet_s=0.2, cap_s=0.6, poll_s=0.05)
                node = FwNode("settle2", hub.port, deep=True, wait_ms=6000)
                await node.start()
                try:
                    await node.wait_in_pool(hub)
                    nid = node.client.node_id
                    fw.busy.add(nid)                                   # OTA 推送中
                    await asyncio.sleep(1.2)                            # 超過 cap_s：OTA 期間不計上限、不送
                    self.assertEqual(events(hub, "settled"), [])
                    self.assertEqual(events(hub, "settle_gave_up"), [])
                    fw.busy.discard(nid)
                    await asyncio.wait_for(s.idle(), 10)
                    self.assertEqual(len(events(hub, "settled")), 1)
                finally:
                    await node.close()
                    await hub.stop()
        run(go())

    def test_gives_up_without_sending_when_the_hub_never_goes_quiet(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            s = HubSettle(hub, None, quiet_s=5.0, cap_s=0.4, poll_s=0.05)     # 安靜期比上限長：永遠不「安靜」
            node = FwNode("settle3", hub.port, deep=True, wait_ms=3000)
            await node.start()
            try:
                await node.wait_in_pool(hub)
                await asyncio.wait_for(s.idle(), 10)
                self.assertEqual(events(hub, "settled"), [])
                self.assertEqual(len(events(hub, "settle_gave_up")), 1)       # 不騙節點去睡：節點用自己的時間上限收尾
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_node_that_does_not_declare_the_method_is_left_alone(self):
        """舊韌體的宣告沒有 settled：Hub 不送（也不會得到 no_such_method）。"""
        async def go():
            from sim.node import SimNode
            hub = Hub(TOKEN)
            await hub.start()
            s = HubSettle(hub, None, quiet_s=0.1, poll_s=0.05)
            n = SimNode("sim-spectra6-800x480", name="settle-old", token=TOKEN)
            decl = [d for d in n.caps if d["kind"] == "node.sleep"][0]
            self.assertIn("settled", decl["methods"])
            decl["methods"] = [m for m in decl["methods"] if m != "settled"]
            try:
                await n.connect("127.0.0.1", hub.port)
                await asyncio.sleep(0.6)
                self.assertEqual(events(hub, "settled"), [])
                self.assertEqual(s._tasks, set())
            finally:
                await n.close()
                await hub.stop()
        run(go())


class PowerRecord(unittest.TestCase):
    def test_woke_carries_the_power_record_and_the_hub_accepts_it(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("pw1", hub.port, deep=True, wait_ms=1500, extra=("--power-record", "1"))
            await node.start()
            try:
                await read_event(node)
                woke = [e for e in hub.trace.events if e["ev"] == "publish" and e.get("data") == "woke"]
                self.assertEqual(len(woke), 1)
                self.assertEqual(woke[0]["status"], "ACCEPTED", woke[0])
                self.assertEqual(woke[0]["value"]["power"], {"mv": 4012, "pct": 87, "vbus": False, "awake_ms": [0, 3000, 61000, 0],
                                                             "asleep_ms": 1200000, "ticks": 0, "syncs": 2, "wakes": 7, "wifi_ms": 64000})
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_woke_carries_the_latency_histogram_and_the_core_reports_it_sent(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("pw3", hub.port, deep=True, wait_ms=1500, extra=("--power-record", "2"))
            await node.start()
            try:
                ev = await read_event(node)
                woke = [e for e in hub.trace.events if e["ev"] == "publish" and e.get("data") == "woke"]
                self.assertEqual(len(woke), 1)
                self.assertEqual(woke[0]["status"], "ACCEPTED", woke[0])
                power = woke[0]["value"]["power"]
                self.assertEqual(power["syncs"], 2)                                  # 其餘欄位照舊
                self.assertEqual(power["lat"], [                                     # 次數為 0 的種類不帶；順序照契約（種類、階段）
                    {"kind": "tap", "phase": "draw", "hist": [4, 1, 0, 0, 0, 0, 0], "max": 60},
                    {"kind": "tap", "phase": "queue", "hist": [0, 0, 0, 0, 5, 0, 0], "max": 790},
                    {"kind": "tap", "phase": "epd", "hist": [0, 0, 0, 0, 0, 5, 0], "max": 1100},
                    {"kind": "key", "phase": "draw", "hist": [0, 0, 0, 0, 0, 0, 1], "max": 3600},
                    {"kind": "key", "phase": "queue", "hist": [0, 0, 0, 0, 0, 0, 1], "max": 3600},
                    {"kind": "key", "phase": "epd", "hist": [0, 0, 0, 0, 0, 0, 1], "max": 3600}])
                self.assertEqual(ev["power_sent"], 1, ev)                            # woke 送出之後核心才通知平台（歸零的時機）
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_a_record_without_lat_has_no_lat_and_is_still_reported_sent(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("pw4", hub.port, deep=True, wait_ms=1500, extra=("--power-record", "1"))
            await node.start()
            try:
                ev = await read_event(node)
                woke = [e for e in hub.trace.events if e["ev"] == "publish" and e.get("data") == "woke"]
                self.assertEqual(woke[0]["status"], "ACCEPTED", woke[0])
                self.assertNotIn("lat", woke[0]["value"]["power"])                   # 沒有互動就不帶（舊韌體也一樣）
                self.assertEqual(ev["power_sent"], 1, ev)
            finally:
                await node.close()
                await hub.stop()
        run(go())

    def test_the_contract_accepts_the_record_with_and_without_lat_and_rejects_a_bad_one(self):
        import contract
        ck = contract.checker()
        base = {"mv": 4012, "awake_ms": [0, 0, 0, 0], "asleep_ms": 0, "ticks": 0, "syncs": 0}
        entry = {"kind": "key", "phase": "epd", "hist": [0, 0, 0, 0, 0, 0, 1], "max": 3600}
        ck.check("PowerRecord", base)                                                # 舊韌體：沒有 lat
        ck.check("PowerRecord", dict(base, lat=[entry]))
        ck.check("PowerRecord", dict(base, lat=[]))
        for bad in (dict(entry, kind="scroll"), dict(entry, phase="paint"), dict(entry, hist="x"), {k: v for k, v in entry.items() if k != "max"}):
            with self.assertRaises(ValueError, msg=bad):
                ck.check("PowerRecord", dict(base, lat=[bad]))

    def test_old_firmware_without_the_record_is_still_accepted(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FwNode("pw2", hub.port, deep=True, wait_ms=1500)
            await node.start()
            try:
                await read_event(node)
                woke = [e for e in hub.trace.events if e["ev"] == "publish" and e.get("data") == "woke"]
                self.assertEqual(woke[0]["status"], "ACCEPTED")
                self.assertNotIn("power", woke[0]["value"])
            finally:
                await node.close()
                await hub.stop()
        run(go())


def row(at, boot, mv, pct, vbus, awake, asleep):
    return {"at": at, "boot": boot, "power": {"mv": mv, "pct": pct, "vbus": vbus, "awake_ms": awake, "asleep_ms": asleep, "ticks": 0, "syncs": 0}}


class HealthPower(unittest.TestCase):
    def test_drain_per_hour_and_tier_shares(self):
        hour = 3600
        rows = [row(0, 5, 4100, 90, False, [0, 0, 0, 0], 0),
                row(hour, 5, 4050, 88, False, [0, 10000, 60000, 0], 3 * 600000),
                row(2 * hour, 5, 4000, 86, False, [0, 20000, 120000, 0], 6 * 600000)]
        p = health.power_summary(rows, 0)
        self.assertAlmostEqual(p["drain_pct_per_h"], 2.0)
        self.assertEqual(p["pairs"], 2)
        total = 20000 + 120000 + 6 * 600000
        self.assertAlmostEqual(p["tier_share"][1], 20000 / total)
        self.assertAlmostEqual(p["tier_share"][2], 120000 / total)
        self.assertAlmostEqual(p["asleep_share"], 6 * 600000 / total)
        text = "\n".join(health.render_power(p))
        self.assertIn("每小時掉 2.0%", text)
        self.assertIn("睡著", text)

    def test_charging_and_reboots_are_not_counted_as_drain(self):
        rows = [row(0, 5, 4100, 90, False, [0, 0, 0, 0], 0),
                row(3600, 5, 4300, 95, True, [0, 1000, 1000, 0], 1000),      # 充電中：百分比上升不算用量
                row(7200, 6, 4000, 80, False, [0, 5, 5, 0], 5)]              # 換了 boot：計數歸零，這一組不算
        p = health.power_summary(rows, 0)
        self.assertIsNone(p["drain_pct_per_h"])

    def test_no_record_means_no_section(self):
        self.assertIsNone(health.power_summary([{"at": 0, "boot": 1, "power": None}, {"at": 5, "boot": 1, "power": None}], 0))
        self.assertEqual(health.render_power(None), [])


class FirmwareWiring(unittest.TestCase):
    def test_pm_matches_the_factory_config(self):
        d = (IDF / "sdkconfig.defaults").read_text()
        for line in ("CONFIG_PM_ENABLE=y", "CONFIG_FREERTOS_USE_TICKLESS_IDLE=y", "CONFIG_FREERTOS_IDLE_TIME_BEFORE_SLEEP=3"):
            self.assertIn(line, d)
        self.assertNotIn("CONFIG_PM_DFS_INIT_AUTO=y", d)               # 原廠也沒開：頻率由電源政策決定

    def test_cpu_freq_set_is_the_factorys_call(self):
        c = (BOARD / "board_power.cpp").read_text()
        body = c[c.index("int cpu_freq_set("):c.index("int light_sleep(")]
        self.assertIn("cfg.max_freq_mhz = mhz;", body)
        self.assertIn("cfg.min_freq_mhz = mhz;", body)
        self.assertIn("cfg.light_sleep_enable = false;", body)         # 原廠：no auto_ls；我們自己呼叫 esp_light_sleep_start
        self.assertIn("mhz < 10", body)

    def test_display_holds_the_pm_lock_for_the_whole_refresh(self):
        c = (BOARD / "board_display.cpp").read_text()
        self.assertIn('esp_pm_lock_create(ESP_PM_APB_FREQ_MAX, 0, "display_update"', c)
        for fn in ("int display_present(", "int display_present_gray("):
            i = c.index(fn)
            body = c[i:i + 1800]
            self.assertLess(body.index("pm_hold()"), body.index("pm_drop()"), fn)
        self.assertIn("esp_pm", (BOARD / "CMakeLists.txt").read_text())

    def test_power_main_has_no_fixed_wake_grace_and_uses_the_policy(self):
        c = (MAIN / "power_main.cpp").read_text()
        self.assertNotIn("WAKE_GRACE", c)
        self.assertIn("node_hub_settled(g_node)", c)
        self.assertIn("ew_power_tier(", c)
        self.assertIn("ew_power_cpu_mhz(", c)
        self.assertIn("board::cpu_freq_set(", c)

    def test_the_core_reconnects_at_wake_instead_of_finishing_a_stale_delay(self):
        a = (MAIN / "app_main.cpp").read_text()
        body = a[a.index("void p_sleep("):a.index("void p_sleep(") + 700]
        self.assertIn("xSemaphoreTake(S.nudge", body)
        p = (MAIN / "power_main.cpp").read_text()
        up = p[p.index("void radio_up()"):]
        self.assertLess(up.index("wifi_resume();"), up.index("node_hub_settled_clear(g_node);"))
        self.assertLess(up.index("node_hub_settled_clear(g_node);"), up.index("g_nudge();"))

    def test_stats_line_records_the_drain_inputs(self):
        c = (MAIN / "power_main.cpp").read_text()
        body = c[c.index("void log_stats("):c.index("const char *wake_name(")]
        for needle in ("mV", "vbus=", "tier=T", "awake T0/T1/T2/T3", "asleep=", "syncs=", "since last line awake"):
            self.assertIn(needle, body)
        self.assertIn("log_stats(\"awake\", now)", c)
        self.assertIn("log_stats(\"sleep\"", c)

    def test_the_latency_record_is_taken_with_the_power_record_and_cleared_only_when_it_was_sent(self):
        p = (MAIN / "power_main.cpp").read_text()
        body = p[p.index("void power_main_record("):]
        self.assertIn("system_latency_take(&out->lat)", body)
        a = (MAIN / "app_main.cpp").read_text()
        self.assertIn("plat.power_record_sent = p_power_record_sent", a)
        sent = a[a.index("void p_power_record_sent("):]
        self.assertIn("system_latency_commit()", sent[:200])
        core = (ROOT / "firmware" / "node_core" / "node_core.c").read_text()
        woke = core[core.index("static int publish_woke("):]
        woke = woke[:woke.index("\n}\n")]
        self.assertLess(woke.index('publish_data(n, "node.sleep", "woke"'), woke.index("power_record_sent"))   # 先送、送成功才通知

    def test_there_is_no_twenty_interaction_log_summary_any_more(self):
        self.assertNotIn("lat summary", (ROOT / "firmware" / "ew_system" / "ew_system.c").read_text())
        self.assertNotIn("lat summary", (ROOT / "docs" / "design" / "metalio-ui.md").read_text())

    def test_source_md_records_the_new_deviations(self):
        s = (BOARD / "SOURCE.md").read_text()
        for n in (46, 47, 48):
            self.assertRegex(s, r"(?m)^\| %d \|" % n)
        unverified = s[s.index("## 還沒在真機驗過"):]
        self.assertRegex(unverified, r"(?m)^3[1-9]\. ")


if __name__ == "__main__":
    unittest.main()
