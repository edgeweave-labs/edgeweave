"""weave device health ＋ Hub 的 nodehealth：重開機次數（以 boot 序號算）、異常原因、異常前的 log。

CLI 的部分用假 trace 檔（格式同 tests/test_timeline.py）；Hub 記錄的部分用假 RPC（不連網），最後一個測試接真的 Hub＋假裝置。
"""
import asyncio
import io
import json
import os
import shutil
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from cli import health
from hub import nodehealth
from hub.hub import Hub
from hub.settle import HubSettle
from hub.storage import Storage
from hub.trace import Trace
from tests.fake_device.node import FakeDevice
from tests.test_timeline import Fixture, at, checkin

def setUpModule():
    # 斷言的是中文輸出：語言不跟著執行者的 LANG 走
    global _lang
    _lang = os.environ.get("EDGEWEAVE_LANG")
    os.environ["EDGEWEAVE_LANG"] = "zh_TW"


def tearDownModule():
    if _lang is None:
        os.environ.pop("EDGEWEAVE_LANG", None)
    else:
        os.environ["EDGEWEAVE_LANG"] = _lang


NODE = "metalio-1"
NID = 0x1234


def wake(t, boot, reset="deep_sleep", reason="timer", node=NODE, **kw):
    return checkin(t, reason, node=node, reset=reset, boot=boot, **kw)


def still_online(events):
    """把這次 check-in 的結尾（link_down、node_down）拿掉：節點現在還連著。"""
    return [e for e in events if e[1] not in ("link_down", "node_down")]


def ev_woke(name, boot, reset, node_id="0x%016x" % NID):
    """Hub 的 trace 事件：節點發布 woke（nodehealth 聽的就是這個）。"""
    value = {"reason": "timer", "missed": 0, "failures": 0, "offline": False}
    if reset is not None:
        value["reset"] = reset
    if boot is not None:
        value["boot"] = boot
    return {"ev": "publish", "node_id": node_id, "name": name, "data": "woke", "value": value, "status": "ACCEPTED"}


class HealthCli(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    def run_health(self, since="23:00:00", now="23:59:59", **kw):
        return health.build(self.fx.dir, NODE, at(since), now=at(now), **kw)

    def test_reconnect_with_same_boot_is_not_a_reboot(self):
        # light sleep 醒來、Hub 重連：boot 序號沒變，不算重開機
        ev = wake(at("10:00:00"), 5) + wake(at("10:05:00"), 5) + wake(at("10:10:00"), 5, reason="button")
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00")
        self.assertEqual(r["reboots"]["total"], 0)
        self.assertEqual(r["checkins"], 3)
        self.assertIsNone(r["last_abnormal"])

    def test_boot_gap_counts_missed_reboots(self):
        # 5 → 6 → 9：看到 2 次新的開機，中間漏看 2 次
        ev = wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic") + wake(at("10:10:00"), 9, "power_on")
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00")
        self.assertEqual(r["reboots"], {"total": 4, "seen": 2, "missed": 2, "by_reason": {"panic": 1, "power_on": 1}})
        self.assertEqual(r["last_abnormal"]["reset"], "panic")

    def test_counter_going_backwards_is_one_reboot_after_power_loss(self):
        ev = wake(at("10:00:00"), 40) + wake(at("10:05:00"), 1, "power_on")
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00")
        self.assertEqual((r["reboots"]["total"], r["reboots"]["missed"]), (1, 0))

    def test_firmware_without_boot_numbers_says_it_cannot_count(self):
        ev = checkin(at("10:00:00"), "timer", node=NODE) + checkin(at("10:05:00"), "timer", node=NODE)
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00")
        self.assertFalse(r["boot_reported"])
        self.assertIsNone(r["reboots"])
        self.assertIn("沒有回報開機序號", "\n".join(health.render(r)))

    def test_since_window_spans_rotated_trace_files(self):
        # 兩個 Hub 檔：第一個檔裡 boot 4、5，第二個檔裡 boot 6（panic）。視窗跨兩個檔；視窗前最後一次是比較的基準
        self.fx.trace("09:00:00", wake(at("09:10:00"), 4) + wake(at("09:20:00"), 5))
        self.fx.trace("10:00:00", wake(at("10:10:00"), 6, "panic") + wake(at("10:20:00"), 6))
        r = self.run_health(since="09:25:00", now="10:30:00")
        self.assertEqual(r["checkins"], 2)                       # 10:10、10:20
        self.assertEqual(r["reboots"]["total"], 1)               # 基準是視窗前最後一次（09:20、boot 5）：5 → 6；更早的 4 → 5 不算
        self.assertEqual(r["reboots"]["by_reason"], {"panic": 1})
        wide = self.run_health(since="08:00:00", now="10:30:00")
        self.assertEqual(wide["reboots"]["total"], 2)

    def test_uptime_while_still_connected_runs_to_now(self):
        ev = wake(at("08:00:00"), 5) + wake(at("10:00:00"), 6, "power_on") + wake(at("11:00:00"), 6) \
            + still_online(wake(at("12:00:00"), 6))
        self.fx.trace("07:59:00", ev, hub_stop=False)
        r = self.run_health(since="07:00:00", now="12:30:00")
        self.assertTrue(r["uptime_online"])
        self.assertAlmostEqual(r["uptime_s"], 2.5 * 3600 - 0.07, places=1)       # 10:00:00.07 第一次看到 boot 6，到現在
        self.assertIn("目前已連續開機至少 2 小時 30 分", "\n".join(health.render(r)))

    def test_uptime_of_a_node_that_went_quiet_ends_at_the_last_time_it_was_seen(self):
        ev = wake(at("10:00:00"), 6, "power_on") + wake(at("11:00:00"), 6)
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00", now="23:00:00")
        self.assertFalse(r["uptime_online"])
        self.assertAlmostEqual(r["uptime_s"], 3600 + 10, places=0)               # 到 11:00:10 它離線為止
        self.assertIn("最後一次看到", "\n".join(health.render(r)))

    def test_uptime_is_not_online_when_the_hub_was_killed_without_writing_hub_stop(self):
        import subprocess
        dead = subprocess.Popen(["true"])
        dead.wait()
        (self.fx.dir / "hub.json").write_text(json.dumps({"pid": dead.pid}))
        ev = wake(at("10:00:00"), 6, "power_on") + still_online(wake(at("11:00:00"), 6))
        self.fx.trace("09:59:00", ev, hub_stop=False)
        r = self.run_health(since="09:00:00", now="23:00:00")
        self.assertFalse(r["uptime_online"])
        self.assertLess(r["uptime_s"], 3700)                                     # 到 Hub 最後有記錄的時間為止，不是到現在

    def test_no_checkins_at_all_is_an_error_naming_known_nodes(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5, node="other-1"))
        with self.assertRaises(health.HealthError) as c:
            self.run_health(since="09:00:00")
        self.assertIn("other-1", str(c.exception))

    def test_json_output_shape(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "task_wdt"))
        d = health.as_json(self.run_health(since="09:00:00"))
        self.assertEqual(set(d), {"node", "since", "until", "boot_reported", "checkins", "reboots", "abnormal", "last_abnormal",
                                  "uptime_s", "uptime_online", "uptime_since", "power", "lat", "lat_why", "sync_failures", "ble",
                                  "wake_health"})
        self.assertEqual(set(d["reboots"]), {"total", "seen", "missed", "by_reason"})
        self.assertEqual(set(d["last_abnormal"]), {"at", "reset", "boot", "version", "slot", "log_before_reboot", "log_note", "panic_record", "panic_same_image", "key", "decoded", "conclusion", "trial"})
        self.assertEqual(d["abnormal"], 1)
        json.dumps(d)

    def test_wake_health_warning_names_the_current_page_app(self):
        """深睡螢幕排程的醒來健康（狀態檔 schedules.health）：answered／missed／最後成功畫面，連續 missed 達門檻要警示並點名當頁 app。"""
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 5, missed=0))
        h = {"answered": 2, "missed": 3, "consecutive_missed": 3, "streak_app": "photo-frame",
             "last_show_at": at("08:00:00"), "last_show_app": "photo-frame", "last_show_text": "NO PHOTO NO DATA",
             "last_answered_at": at("08:00:00"), "last_substitute_at": at("10:05:00"),
             "last_held_reason": {"at": at("10:05:00"), "by": "platform", "method": "hint", "current_app": "photo-frame",
                                  "reason": "sleep_hint_substituted", "next_wake_seconds": 7200, "error": None}}
        (self.fx.dir / "state.json").write_text(json.dumps(
            {"schedules": {"%s/screen" % NODE: {"node": NODE, "cap": "screen", "health": h}}}), encoding="utf-8")
        r = self.run_health(since="09:00:00")
        one = r["wake_health"]["schedules"][0]
        self.assertEqual(one["warning"]["app"], "photo-frame")
        self.assertEqual(one["warning"]["consecutive_missed"], 3)
        text = "\n".join(health.render(r))
        self.assertIn("警告：photo-frame 已連續 missed 3 次", text)
        self.assertIn("平台代送 sleep.hint", text)
        self.assertIn("已回答 2 次", text)
        self.assertIn("「NO PHOTO NO DATA」", text)          # 最後成功畫面的內容（空狀態場景也算）
        d = health.as_json(r)
        self.assertEqual(d["wake_health"]["schedules"][0]["warning"]["app"], "photo-frame")
        json.dumps(d)

    def test_no_wake_warning_below_the_threshold(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5))
        h = {"answered": 5, "missed": 2, "consecutive_missed": 2, "streak_app": "photo-frame",
             "last_show_at": at("09:00:00"), "last_answered_at": None, "last_substitute_at": None, "last_held_reason": None}
        (self.fx.dir / "state.json").write_text(json.dumps(
            {"schedules": {"%s/screen" % NODE: {"node": NODE, "cap": "screen", "health": h}}}), encoding="utf-8")
        r = self.run_health(since="09:00:00")
        self.assertIsNone(r["wake_health"]["schedules"][0]["warning"])
        self.assertNotIn("警告：photo-frame", "\n".join(health.render(r)))

    def test_render_is_plain_chinese_without_ids_or_utc(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        text = "\n".join(health.render(self.run_health(since="09:00:00")))
        self.assertIn("程式當機", text)
        self.assertNotIn("UTC", text)
        self.assertNotIn("0x", text)

    def test_last_abnormal_shows_the_ten_lines_before_the_reboot_from_the_state_dir(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        lines = ["old %d" % i for i in range(25)] + ["=== boot #6 reset=panic kept=25 ===", "boot line 1", "boot line 2"]
        d = self.fx.dir / "nodes" / NODE
        d.mkdir(parents=True)
        (d / "resets.jsonl").write_text(json.dumps({"at": at("10:05:00"), "node": NODE, "reset": "panic", "boot": 6,
                                                   "version": "v0.2.0", "slot": "ota_0", "log": lines, "log_error": None}) + "\n")
        r = self.run_health(since="09:00:00")
        la = r["last_abnormal"]
        self.assertEqual((la["version"], la["slot"]), ("v0.2.0", "ota_0"))
        self.assertEqual(la["log_before_reboot"], ["old %d" % i for i in range(15, 25)])
        text = "\n".join(health.render(r))
        self.assertIn("old 24", text)
        self.assertNotIn("boot line 1", text)

    def test_last_abnormal_shows_the_panic_record_the_node_reported_after_the_reboot(self):
        """當機的輸出進不了遠端 log；節點開機第一件事把 core dump 的摘要寫進 log（tag lastpanic），Hub 讀走，health 顯示回溯位址。"""
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        d = self.fx.dir / "nodes" / NODE
        d.mkdir(parents=True)
        panic = ["W (812) lastpanic: task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d",
                 "W (815) lastpanic: bt 0x4200ab12 0x42001234 0x420099aa"]
        (d / "resets.jsonl").write_text(json.dumps({"at": at("10:05:00"), "node": NODE, "reset": "panic", "boot": 6, "version": "v0.2.12", "slot": "ota_0",
                                                   "log": ["old", "=== boot #6 reset=panic kept=1 ==="], "panic": panic, "log_error": None}) + "\n")
        r = self.run_health(since="09:00:00")
        self.assertEqual(r["last_abnormal"]["panic_record"], [
            "task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d", "bt 0x4200ab12 0x42001234 0x420099aa"])
        text = "\n".join(health.render(r))
        self.assertIn("當機紀錄", text)
        self.assertIn("bt 0x4200ab12 0x42001234 0x420099aa", text)
        self.assertIn("addr2line", text)
        self.assertNotIn("沒有當機紀錄", text)
        json.dumps(health.as_json(r))

    def test_the_record_the_device_handed_over_is_shown_and_a_rolled_back_crash_says_so(self):
        """裝置經 sys.firmware.last_crash 交出來的行沒有 log 前綴；新版當機、退回舊版時，health 要說上面的版本不是當機的那一版。"""
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        d = self.fx.dir / "nodes" / NODE
        d.mkdir(parents=True)
        lines = ["task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d", "bt 0x4200ab12 0x42001234"]
        (d / "resets.jsonl").write_text(json.dumps({"at": at("10:05:00"), "node": NODE, "reset": "panic", "boot": 6, "version": "v0.2.26", "slot": "ota_0", "log": ["x"],
                                                   "panic": lines, "panic_source": "device", "crash_id": 4242, "crash_same_image": False, "panic_acked": True}) + "\n")
        r = self.run_health(since="09:00:00")
        self.assertEqual(r["last_abnormal"]["panic_record"], lines)
        self.assertIs(r["last_abnormal"]["panic_same_image"], False)
        self.assertIn("退回前那一版", "\n".join(health.render(r)))
        json.dumps(health.as_json(r))

    def test_a_crash_of_the_running_image_does_not_get_the_rolled_back_note(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        d = self.fx.dir / "nodes" / NODE
        d.mkdir(parents=True)
        (d / "resets.jsonl").write_text(json.dumps({"at": at("10:05:00"), "node": NODE, "reset": "panic", "boot": 6, "log": ["x"], "panic": ["task=ui cause=28 x"], "crash_same_image": True}) + "\n")
        self.assertNotIn("退回前那一版", "\n".join(health.render(self.run_health(since="09:00:00"))))

    def test_a_panic_without_a_record_says_so(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        text = "\n".join(health.render(self.run_health(since="09:00:00")))
        self.assertIn("沒有當機紀錄", text)

    def test_abnormal_without_a_saved_log_says_so(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "brownout"))
        r = self.run_health(since="09:00:00")
        self.assertIn("沒有留下", r["last_abnormal"]["log_note"])
        self.assertEqual(r["last_abnormal"]["log_before_reboot"], [])

    def test_cli_entry_prints_and_returns_error_code(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5))
        a = types.SimpleNamespace(node=NODE, since="2d", json=True, state_dir=str(self.fx.dir))
        out = io.StringIO()
        with redirect_stdout(out):
            rc = health.run(a, self.fx.dir, now=at("12:00:00"))          # the trace has a fixed date: `2d` is counted from the same day
        self.assertEqual(rc, 0)
        r = json.loads(out.getvalue())
        self.assertEqual((r["node"], r["checkins"]), (NODE, 1))
        a.node = "nobody"
        self.assertEqual(health.run(a, self.fx.dir, now=at("12:00:00")), 1)


def entry(kind, phase, *samples, bounds=None):
    """一筆 PowerRecord.lat 條目：這些毫秒樣本的直方圖（桶界讀契約，獨立於 Hub 的實作）。"""
    bounds = nodehealth.lat_bounds() if bounds is None else bounds
    hist = [0] * (len(bounds) + 1)
    for ms in samples:
        hist[sum(1 for b in bounds if ms >= b)] += 1
    return {"kind": kind, "phase": phase, "hist": hist, "max": max(samples)}


def lat_of(kind, draw, queue, epd):
    """一個種類三個階段的 lat 條目；draw、queue、epd 各是一串毫秒樣本。"""
    return [entry(kind, "draw", *draw), entry(kind, "queue", *queue), entry(kind, "epd", *epd)]


def power(lat=None, lat_why=None):
    p = {"mv": 4000, "awake_ms": [0, 0, 0, 0], "asleep_ms": 0, "ticks": 0, "syncs": 0}
    if lat is not None:
        p["lat"] = lat
    if lat_why is not None:
        p["lat_why"] = lat_why
    return p


def why_of(kind, **counts):
    """LatWhyEntry list: {kind, why, count} for every class given (partial=3 ...)."""
    return [{"kind": kind, "why": why, "count": n} for why, n in counts.items()]


class LatWhyAggregation(unittest.TestCase):
    def test_counts_are_added_per_kind_and_class_in_the_contracts_order(self):
        got = nodehealth.summarize_lat_why([why_of("tap", partial=3, debt=1), None, why_of("tap", partial=2, piggyback=1) + why_of("swipe", page=4)])
        self.assertEqual(got, [{"kind": "tap", "total": 7, "partial": 5, "debt": 1, "piggyback": 1, "page": 0},
                               {"kind": "swipe", "total": 4, "partial": 0, "debt": 0, "piggyback": 0, "page": 4}])

    def test_nothing_reported_is_none(self):
        self.assertIsNone(nodehealth.summarize_lat_why([None, []]))
        self.assertIsNone(nodehealth.summarize_lat_why([]))

    def test_entries_the_contract_does_not_know_or_that_are_broken_are_skipped(self):
        junk = [{"kind": "wave", "why": "partial", "count": 1}, {"kind": "tap", "why": "mystery", "count": 1}, {"kind": "tap", "why": "partial", "count": -1},
                {"kind": "tap", "why": "partial", "count": "x"}, {"kind": "tap"}, 5]
        good = why_of("key", debt=2)
        self.assertEqual(nodehealth.summarize_lat_why([junk + good, "nope"]), [{"kind": "key", "total": 2, "partial": 0, "debt": 2, "piggyback": 0, "page": 0}])


class LatencyAggregation(unittest.TestCase):
    """合併與百分位（hub/nodehealth.py 的純函式）。"""

    def test_bounds_are_the_contracts(self):
        import contract
        self.assertEqual(nodehealth.lat_bounds(), contract.base()["latency"]["bounds_ms"])

    def test_percentile_is_the_upper_edge_of_the_bucket_of_the_nearest_rank_sample(self):
        b = nodehealth.lat_bounds()
        hist = [0] * (len(b) + 1)
        hist[0], hist[1], hist[2] = 5, 4, 1                    # 10 個樣本：5 個 <b0，4 個在 [b0,b1)，1 個在 [b1,b2)
        top = b[2] - 1                                         # 最長的那一個
        self.assertEqual(nodehealth.lat_percentile(hist, top, 50, b), b[0])       # 第 5 個還在第 0 桶
        self.assertEqual(nodehealth.lat_percentile(hist, top, 51, b), b[1])       # 第 6 個起進第 1 桶
        self.assertEqual(nodehealth.lat_percentile(hist, top, 90, b), b[1])       # 第 9 個
        self.assertEqual(nodehealth.lat_percentile(hist, top, 91, b), top)        # 第 10 個在第 2 桶，上緣超過最長：取最長
        self.assertEqual(nodehealth.lat_percentile(hist, top, 100, b), top)

    def test_the_last_bucket_has_no_upper_edge_so_the_percentile_there_is_the_max(self):
        b = nodehealth.lat_bounds()
        hist = [0] * (len(b) + 1)
        hist[-1] = 3
        self.assertEqual(nodehealth.lat_percentile(hist, 3600, 50, b), 3600)
        self.assertEqual(nodehealth.lat_percentile(hist, 3600, 90, b), 3600)

    def test_a_single_sample_and_an_empty_histogram(self):
        b = nodehealth.lat_bounds()
        self.assertEqual(nodehealth.lat_percentile(entry("tap", "draw", 7)["hist"], 7, 50, b), 7)    # 上緣比最長大：不報比實際更長的
        self.assertIsNone(nodehealth.lat_percentile([0] * (len(b) + 1), 0, 50, b))

    def test_records_are_added_and_the_max_is_the_largest(self):
        a = lat_of("tap", [10, 20], [30], [650])
        b = lat_of("tap", [5000], [40], [700, 710])
        got = nodehealth.merge_lat([a, None, b])
        self.assertEqual(got[("tap", "draw")]["max"], 5000)
        self.assertEqual(sum(got[("tap", "draw")]["hist"]), 3)
        self.assertEqual(sum(got[("tap", "epd")]["hist"]), 3)
        self.assertNotIn(("key", "draw"), got)

    def test_malformed_entries_are_skipped_not_fatal(self):
        good = entry("tap", "draw", 10)
        junk = [{"kind": "scroll", "phase": "draw", "hist": good["hist"], "max": 1}, {"kind": "tap", "phase": "paint", "hist": good["hist"], "max": 1},
                {"kind": "tap", "phase": "draw", "hist": [1, 2], "max": 1}, {"kind": "tap", "phase": "draw", "hist": [-1] + good["hist"][1:], "max": 1},
                {"kind": "tap", "phase": "draw"}, "x", None]
        got = nodehealth.merge_lat([junk + [good], "nope", 5])
        self.assertEqual(list(got), [("tap", "draw")])
        self.assertEqual(sum(got[("tap", "draw")]["hist"]), 1)

    def test_summary_is_one_row_per_kind_in_contract_order(self):
        rows = nodehealth.summarize_lat([lat_of("swipe", [10], [20], [650]), lat_of("tap", [10] * 4, [20] * 4, [650] * 4) + lat_of("key", [3600], [30], [650])])
        self.assertEqual([r["kind"] for r in rows], ["tap", "key", "swipe"])
        self.assertEqual([r["count"] for r in rows], [4, 1, 1])
        self.assertEqual(list(rows[0]["phases"]), ["draw", "queue", "epd"])
        self.assertEqual(rows[1]["phases"]["draw"], {"p50": 3600, "p90": 3600, "max": 3600})
        self.assertIsNone(nodehealth.summarize_lat([None, []]))
        self.assertIsNone(nodehealth.summarize_lat([]))


def fails(*pairs):
    """A woke.fail_log: (code, ms) per round that did not connect, oldest first."""
    return [{"code": c, "ms": ms} for c, ms in pairs]


class SyncFailures(unittest.TestCase):
    """Why the syncs did not connect (woke.fail_log), in words: `weave device health` says "最近 5 次同步沒連上：4 次找不到 Wi-Fi、1 次主機沒回應"."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    def run_health(self, since="10:00:00", now="12:59:59"):
        return health.build(self.fx.dir, NODE, at(since), now=at(now))

    def trace(self, *records):
        """(time, failures, fail_log or None) per check-in of the same boot."""
        ev = []
        for hms, failures, log in records:
            kw = {"fail_log": log} if log is not None else {}
            ev += wake(at(hms), 5, failures=failures, **kw)
        self.fx.trace("08:59:00", ev)

    def test_the_last_stretch_of_failed_syncs_is_said_in_words_with_how_long_each_waited(self):
        self.trace(("10:05:00", 0, None),
                   ("11:05:00", 5, fails(("wifi_no_ap", 6000), ("wifi_no_ap", 6100), ("wifi_no_ap", 5900), ("wifi_no_ap", 6000), ("hub_timeout", 5000))))
        text = health.render(self.run_health())
        line = next(l for l in text if l.startswith("最近 5 次同步沒連上"))
        self.assertIn("4 次找不到 Wi-Fi（平均等 6.0 秒）", line)
        self.assertIn("1 次主機沒回應（平均等 5.0 秒）", line)
        self.assertLess(line.index("找不到 Wi-Fi"), line.index("主機沒回應"), "the most frequent first")

    def test_when_the_device_remembers_fewer_than_it_counted_the_sentence_says_so(self):
        self.trace(("11:05:00", 15, fails(*[("wifi_no_ap", 6000)] * 8)))
        text = health.render(self.run_health())
        line = next(l for l in text if "同步沒連上" in l)
        self.assertTrue(line.startswith("連上之前連續 15 次同步沒連上，裝置只記得最近 8 次"), line)

    def test_the_window_as_a_whole_is_added_over_the_check_ins_that_carried_a_reason(self):
        self.trace(("10:05:00", 2, fails(("wifi_auth", 800), ("wifi_auth", 900))),
                   ("11:05:00", 1, fails(("hub_refused", 10))),
                   ("12:05:00", 0, None))
        r = self.run_health()
        sf = r["sync_failures"]
        self.assertEqual([(x["code"], x["count"]) for x in sf["last"]["causes"]], [("hub_refused", 1)])
        self.assertEqual([(x["code"], x["count"]) for x in sf["window"]["causes"]], [("wifi_auth", 2), ("hub_refused", 1)])
        text = "\n".join(health.render(r))
        self.assertIn("這段時間共記到 3 次沒連上", text)
        self.assertEqual(health.as_json(r)["sync_failures"], sf)

    def test_nothing_is_said_when_every_sync_connected_or_the_firmware_does_not_report(self):
        self.trace(("10:05:00", 0, None), ("11:05:00", 0, None))
        r = self.run_health()
        self.assertIsNone(r["sync_failures"])
        self.assertNotIn("同步沒連上", "\n".join(health.render(r)))

    def test_a_check_in_before_the_window_does_not_count(self):
        self.trace(("09:00:00", 3, fails(("no_ip", 1000))), ("10:05:00", 0, None))
        self.assertIsNone(self.run_health()["sync_failures"])

    def test_a_name_this_hub_does_not_know_is_other_and_junk_is_skipped(self):
        got = nodehealth.summarize_fail_log([[{"code": "from_the_future", "ms": 7}, "junk", {"code": "no_ip", "ms": -5}, {"code": "no_ip", "ms": True}], "nope", None])
        self.assertEqual(got, [{"code": "no_ip", "count": 2, "avg_ms": 0}, {"code": "other", "count": 1, "avg_ms": 7}])
        self.assertIsNone(nodehealth.summarize_fail_log([None, []]))

    def test_every_code_of_the_contract_has_words(self):
        import contract
        for code in contract.base()["enums"]["FailCode"]:
            self.assertNotEqual(health.word("fail", code), code)


class HealthLatency(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    def run_health(self, since="10:00:00", now="12:59:59"):
        return health.build(self.fx.dir, NODE, at(since), now=at(now))

    def trace(self, *records):
        """每筆 (時間, lat 或 None)：同一次開機（boot 5）的 check-in，電源紀錄帶不帶 lat。"""
        ev = []
        for hms, lat in records:
            ev += wake(at(hms), 5, power=power(lat))
        self.fx.trace("08:59:00", ev)

    def trace_why(self, *records):
        """(time, lat_why or None) per check-in of the same boot."""
        ev = []
        for hms, why in records:
            ev += wake(at(hms), 5, power=power(None, why))
        self.fx.trace("08:59:00", ev)

    def test_what_kind_of_refresh_each_interaction_caused_is_added_over_the_window(self):
        self.trace_why(("09:00:00", why_of("tap", partial=50)),                                  # before the window
                       ("10:05:00", why_of("tap", partial=4, debt=1)),
                       ("11:05:00", why_of("tap", partial=2) + why_of("key", piggyback=1)),
                       ("12:05:00", None))
        r = self.run_health()
        by = {row["kind"]: row for row in r["lat_why"]}
        self.assertEqual((by["tap"]["partial"], by["tap"]["debt"], by["tap"]["total"]), (6, 1, 7))
        self.assertEqual(by["key"]["piggyback"], 1)
        self.assertEqual(health.as_json(r)["lat_why"], r["lat_why"])

    def test_the_table_names_the_flash_in_the_middle_of_use(self):
        self.trace_why(("10:05:00", why_of("tap", partial=9, debt=1)))
        text = health.render(self.run_health())
        i = next(n for n, line in enumerate(text) if line.startswith("互動造成的刷新"))
        self.assertIn("使用中多出來的整頁", text[i + 1])
        self.assertTrue(text[i + 2].strip().startswith("輕點"), text[i + 2])
        self.assertIn("10", text[i + 2])

    def test_firmware_without_lat_why_has_no_such_section(self):
        self.trace_why(("10:05:00", None))
        r = self.run_health()
        self.assertIsNone(r["lat_why"])
        self.assertNotIn("互動造成的刷新", "\n".join(health.render(r)))

    def test_the_records_in_the_window_are_added_and_the_one_before_it_is_not(self):
        self.trace(("09:00:00", lat_of("tap", [10] * 100, [10], [650])),                         # 視窗之前
                   ("10:05:00", lat_of("tap", [10, 20, 30], [20], [650, 650, 700])),
                   ("11:05:00", lat_of("tap", [3000], [40], [900]) + lat_of("key", [3600], [30], [650])),
                   ("12:05:00", None))                                                           # 這段時間沒有互動：不帶 lat
        r = self.run_health()
        by = {row["kind"]: row for row in r["lat"]}
        self.assertEqual(by["tap"]["count"], 4)
        self.assertEqual(by["tap"]["phases"]["draw"]["max"], 3000)
        self.assertEqual(by["key"]["count"], 1)
        self.assertNotIn("swipe", by)

    def test_firmware_without_lat_has_no_section(self):
        self.trace(("10:05:00", None), ("11:05:00", None))
        r = self.run_health()
        self.assertIsNone(r["lat"])
        self.assertNotIn("互動延遲", "\n".join(health.render(r)))
        self.assertIsNone(health.as_json(r)["lat"])

    def test_the_table_has_one_row_per_kind_and_a_cell_per_phase(self):
        self.trace(("10:05:00", lat_of("tap", [10, 20, 30, 40], [20], [650] * 4) + lat_of("key", [3600], [300], [700])))
        text = health.render(self.run_health())
        i = next(n for n, line in enumerate(text) if line.startswith("互動延遲"))
        head, tap, key = text[i + 1:i + 4]
        for word in ("種類", "次數", "輸入→畫完", "畫完→刷新開始", "刷新開始→結束"):
            self.assertIn(word, head)
        self.assertTrue(tap.strip().startswith("輕點"), tap)
        self.assertTrue(key.strip().startswith("按鍵"), key)
        self.assertIn("40/40/40", tap)                           # draw：4 個樣本都在第一桶，桶上緣（50）比最長（40）大，所以取最長
        self.assertIn("3600/3600/3600", key)
        self.assertEqual(len(text[i + 1:i + 4]), 3)
        self.assertNotIn("UTC", "\n".join(text))

    def test_the_columns_line_up_with_chinese_labels(self):
        import unicodedata
        self.trace(("10:05:00", lat_of("tap", [10], [10], [650]) + lat_of("swipe", [10], [10], [650]) + lat_of("unlock", [10], [10], [650])))
        text = health.render(self.run_health())
        i = next(n for n, line in enumerate(text) if line.startswith("互動延遲"))
        rows = text[i + 1:i + 5]
        width = lambda s: sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)
        starts = [width(r[:r.index("/")]) if "/" in r else None for r in rows[1:]]
        self.assertEqual(len({s for s in starts}), 1, rows)       # 第一格的 p50 都在同一欄開始（用顯示寬度算）

    def test_json_carries_the_summary(self):
        self.trace(("10:05:00", lat_of("tap", [10], [20], [650])))
        d = health.as_json(self.run_health())
        self.assertEqual(d["lat"][0]["kind"], "tap")
        self.assertEqual(d["lat"][0]["phases"]["epd"]["max"], 650)
        json.dumps(d)


class FakeNodeRpc:
    """代替 Hub 的 RPC：記下每次呼叫，回預先排好的答覆。"""

    def __init__(self, log_pages, fw=None, fail=None, epochs=None, crash=None):
        self.calls = []
        self.log_pages = list(log_pages)
        self.epochs = list(epochs or [77])           # 每次「只問一行」（Hub 問這次開機的身分）回的 epoch，用完停在最後一個
        self.fw = fw or {"version": "v0.2.0", "slot": "ota_1", "pending": False, "image": "x", "rejected": False}
        self.fail = fail
        # 裝置上的當機證據（sys.firmware.last_crash／ack_crash）：{"id", "lines", "same_image"?} 或 None；規則和 C 節點一樣：讀不清除、ack 只清 id 對得上的那一份
        self.crash = crash
        self.crash_error = None                      # last_crash 回這個錯誤（字串）
        self.ack_error = None                        # ack_crash 回這個錯誤
        self.on_read = None                          # last_crash 回覆之後呼叫（測試用：「中間又當機一次」）
        self.on_ack = None                           # ack_crash 實際清除之前呼叫（測試用：這時證據是不是已經存進 Hub 的檔案）

    async def call(self, node_id, cap, method, args=None, timeout=None):
        """代替 hub.firmware._Caller.call：能力 id log／fw 對到 sys.log／sys.firmware。"""
        kind = {"log": "sys.log", "fw": "sys.firmware"}[cap]
        args = args or {}
        self.calls.append((kind, method, dict(args)))
        if self.fail:
            raise RuntimeError(self.fail)
        if kind == "sys.firmware" and method == "last_crash":
            if self.crash_error:
                raise RuntimeError(self.crash_error)
            c = self.crash
            out = {"present": False} if c is None else dict(c, present=True)
            if self.on_read:
                self.on_read()
            return out
        if kind == "sys.firmware" and method == "ack_crash":
            if self.ack_error:
                raise RuntimeError(self.ack_error)
            if self.on_ack:
                self.on_ack(args)
            cleared = self.crash is not None and self.crash["id"] == args["id"]
            if cleared:
                self.crash = None
            return {"ok": True, "cleared": cleared}
        if kind == "sys.firmware":
            return self.fw
        if args.get("lines") == 1:                     # 問身分的探測：只看 epoch，不吃排好的 log 頁
            return {"lines": [], "epoch": self.epochs.pop(0) if len(self.epochs) > 1 else self.epochs[0], "next": 0, "dropped": 0, "more": False, "reset": False}
        return self.log_pages.pop(0)

    def log_calls(self):
        """讀 log 的呼叫（不含問身分的探測）。"""
        return [c for c in self.calls if c[0] == "sys.log" and c[2].get("lines") != 1]

    def probes(self):
        return [c for c in self.calls if c[0] == "sys.log" and c[2].get("lines") == 1]

    def crash_calls(self, method=None):
        return [c for c in self.calls if c[0] == "sys.firmware" and c[1] in (("last_crash", "ack_crash") if method is None else (method,))]


def page(lines, first_seq=1, more=False, epoch=77):
    rows = [{"seq": first_seq + i, "text": t} for i, t in enumerate(lines)]
    return {"lines": rows, "epoch": epoch, "next": first_seq + len(rows) - 1, "dropped": 0, "more": more, "reset": False}


class RecorderBase(unittest.TestCase):
    """Hub 的 nodehealth 配假的節點 RPC（不連網）：給 Recorder 與 CrashEvidenceOnDevice 共用的設備，自己沒有測試。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-nh-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        caps = [{"id": "log", "kind": "sys.log"}, {"id": "fw", "kind": "sys.firmware"}]
        self.hub = types.SimpleNamespace(trace=Trace(), storage=Storage(), registry={NID: types.SimpleNamespace(caps=caps, name=NODE, boot_id="b1")},
                                         register_app=lambda ep: None)

    def make(self, rpc, **kw):
        h = nodehealth.NodeHealth(self.hub, self.dir, **kw)
        h._caller = rpc
        return h

    def feed(self, h, boot, reset, name=NODE):
        h.on_event(ev_woke(name, boot, reset))

    def resets(self, name=NODE):
        return nodehealth.read_resets(self.dir, name)

    def run_loop(self, h, steps):
        async def go():
            steps()
            await h.idle()
        asyncio.run(go())


class Recorder(RecorderBase):

    def test_abnormal_reset_fetches_log_once_per_boot(self):
        rpc = FakeNodeRpc([page(["a", "b", "=== boot #7 reset=panic kept=2 ===", "c"])])
        h = self.make(rpc)

        def steps():
            self.feed(h, 7, "panic")
            self.feed(h, 7, "panic")           # 同一次開機的下一輪 check-in
        self.run_loop(h, steps)
        self.assertEqual(len(rpc.log_calls()), 1)
        rows = self.resets()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["reset"], rows[0]["boot"], rows[0]["version"], rows[0]["slot"]), ("panic", 7, "v0.2.0", "ota_1"))
        self.assertEqual(rows[0]["log"], ["a", "b", "=== boot #7 reset=panic kept=2 ==="])   # 到分隔行為止：之後是新一次開機的行
        # Hub 重啟（新物件、同一個狀態目錄）也不重讀
        rpc2 = FakeNodeRpc([page(["x"])])
        h2 = self.make(rpc2)
        self.run_loop(h2, lambda: self.feed(h2, 7, "panic"))
        self.assertEqual(rpc2.log_calls(), [])
        self.assertEqual(len(self.resets()), 1)

    def test_the_same_boot_number_on_a_different_boot_is_recorded_again(self):
        # 裝置斷電後 boot 序號歸 1 重新數：不同次開機會再出現同一個序號（metalio-1 就有相隔數週的兩個 boot-5）。節點 log 緩衝的 epoch 每次開機不同，key 帶它。
        rpc = FakeNodeRpc([page(["old", "=== boot #5 reset=panic kept=1 ==="]), page(["new", "=== boot #5 reset=panic kept=1 ==="])], epochs=[0xaaaa, 0xbbbb])
        h = self.make(rpc)

        def steps():
            self.feed(h, 5, "panic")
        self.run_loop(h, steps)
        self.run_loop(h, steps)
        rows = self.resets()
        self.assertEqual([r["key"] for r in rows], ["boot-5/e0000aaaa", "boot-5/e0000bbbb"])
        self.assertEqual([r["log"][0] for r in rows], ["old", "new"])

    def test_a_reconnect_in_the_same_boot_is_not_recorded_again_even_after_a_hub_restart(self):
        rpc = FakeNodeRpc([page(["x", "=== boot #5 reset=panic kept=1 ==="])], epochs=[0xaaaa])
        h = self.make(rpc)
        for _ in range(3):
            self.run_loop(h, lambda: self.feed(h, 5, "panic"))       # 同一次開機的每一輪 check-in（registry 的 boot_id 每輪都換）
            self.hub.registry[NID].boot_id += "x"
        h2 = self.make(FakeNodeRpc([], epochs=[0xaaaa]))              # Hub 重啟
        self.run_loop(h2, lambda: self.feed(h2, 5, "panic"))
        self.assertEqual(len(self.resets()), 1)
        self.assertEqual(len(rpc.log_calls()), 1)                    # 只有第一次讀了 log；之後每輪只問一行身分

    def test_an_old_format_record_is_still_read_and_does_not_hide_a_new_boot(self):
        d = nodehealth.node_dir(self.dir, NODE)
        d.mkdir(parents=True)
        (d / "resets.jsonl").write_text(json.dumps({"at": 1.0, "node": NODE, "key": "boot-5", "reset": "panic", "boot": 5, "log": ["old"]}) + "\n")
        rpc = FakeNodeRpc([page(["new", "=== boot #5 reset=panic kept=1 ==="])], epochs=[0xcccc])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 5, "panic"))
        self.assertEqual([r["key"] for r in self.resets()], ["boot-5", "boot-5/e0000cccc"])

    def test_without_an_epoch_it_records_rather_than_misses(self):
        # 問不到身分（探測失敗）：退到這次連線的 boot_id；沒見過的連線就記一筆
        rpc = FakeNodeRpc([], fail="offline: 節點睡了")
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 5, "panic"))
        self.hub.registry[NID].boot_id = "b2"
        self.run_loop(h, lambda: self.feed(h, 5, "panic"))
        self.assertEqual([r["key"] for r in self.resets()], ["boot-5/conn-b1", "boot-5/conn-b2"])

    def test_boot_key_is_pure(self):
        self.assertEqual(nodehealth.boot_key(5, 0xab, "c"), "boot-5/e000000ab")
        self.assertEqual(nodehealth.boot_key(5, None, "c"), "boot-5/conn-c")
        self.assertEqual(nodehealth.boot_key(None, 0xab, "c"), "boot-?/e000000ab")
        self.assertEqual(nodehealth.boot_key(5, None, None), "boot-5")        # 沒有 sys.log 能力的節點

    def test_the_panic_summary_after_the_boot_line_is_kept_apart_from_the_pre_crash_tail(self):
        after = ["W (812) lastpanic: task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d",
                 "W (815) lastpanic: bt 0x4200ab12 0x42001234", "I (900) wifi:something else"]
        rpc = FakeNodeRpc([page(["a", "b", "=== boot #7 reset=panic kept=2 ==="] + after)])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertEqual(row["log"], ["a", "b", "=== boot #7 reset=panic kept=2 ==="])           # 重開機前的尾巴不變
        self.assertEqual(row["panic"], after[:2])                                               # 只收 lastpanic 的行

    def test_the_panic_summary_is_found_when_the_boot_line_was_pushed_out_of_the_window(self):
        lines = ["old %d" % i for i in range(5)] + ["=== boot #7 reset=panic kept=5 ===", "W (1) lastpanic: task=ui cause=0 IllegalInstruction pc=0x42000000 vaddr=0x00000000 reset=panic app=ab",
                                                    "W (2) lastpanic: bt 0x42000000"] + ["boot %d" % i for i in range(60)]
        rpc = FakeNodeRpc([page(lines[-40:], first_seq=26, more=False), page(lines[:40], first_seq=1, more=True), page(lines[40:], first_seq=41)])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertTrue(row["boot_line_found"])
        self.assertEqual([t.split(" lastpanic: ")[1][:7] for t in row["panic"]], ["task=ui", "bt 0x42"])

    def test_no_panic_lines_means_an_empty_record(self):
        rpc = FakeNodeRpc([page(["a", "=== boot #7 reset=panic kept=1 ===", "boot line"])])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        self.assertEqual(self.resets()[0]["panic"], [])

    def test_a_new_boot_with_abnormal_reset_fetches_again(self):
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="]), page(["=== boot #8 reset=int_wdt kept=1 ==="])])
        h = self.make(rpc)

        def steps():
            self.feed(h, 7, "panic")
            self.feed(h, 8, "int_wdt")
        self.run_loop(h, steps)
        self.assertEqual([r["boot"] for r in self.resets()], [7, 8])

    def test_normal_resets_do_not_fetch_logs(self):
        rpc = FakeNodeRpc([])
        h = self.make(rpc)

        def steps():
            for i, r in enumerate(["power_on", "software", "deep_sleep", "external", "usb", None]):
                self.feed(h, i + 1, r)
        self.run_loop(h, steps)
        self.assertEqual(rpc.calls, [])
        self.assertEqual(self.resets(), [])

    def test_every_abnormal_reset_name_is_a_contract_reset_reason(self):
        import contract
        self.assertTrue(set(nodehealth.ABNORMAL) <= set(contract.load()["enums"]["ResetReason"]))

    def test_other_events_are_ignored(self):
        rpc = FakeNodeRpc([])
        h = self.make(rpc)
        e = ev_woke(NODE, 3, "panic")
        self.run_loop(h, lambda: (h.on_event(dict(e, status="REJECTED")), h.on_event(dict(e, data="voltage")),
                                  h.on_event({"ev": "manifest", "name": NODE})))
        self.assertEqual(rpc.calls, [])

    def test_boot_line_beyond_the_first_40_lines_is_found_by_reading_from_the_oldest(self):
        # 新開機已經寫了 40 行以上：最後 40 行裡找不到本次的分隔行，就從最舊的往後讀，直到找到
        tail = page(["boot line %d" % i for i in range(40)], first_seq=61)
        old = [page(["old %d" % i for i in range(40)], first_seq=1, more=True),
               page(["old 40", "old 41", "=== boot #9 reset=task_wdt kept=42 ===", "boot line 0"], first_seq=41)]
        rpc = FakeNodeRpc([tail] + old)
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 9, "task_wdt"))
        row = self.resets()[0]
        log = row["log"]
        self.assertTrue(row["boot_line_found"])
        self.assertEqual(log[-1], "=== boot #9 reset=task_wdt kept=42 ===")
        self.assertEqual(len(log), 40)
        self.assertEqual(log[-2], "old 41")
        calls = rpc.log_calls()
        self.assertEqual(calls[0][2]["after"], -1)
        self.assertEqual(calls[1][2]["after"], 0)

    def test_giving_up_when_the_separator_never_shows_up_keeps_the_last_lines_with_a_note(self):
        pages = [page(["new %d" % i for i in range(40)], first_seq=1000)]
        pages += [page(["w %d" % i for i in range(40)], first_seq=1 + 40 * k, more=True) for k in range(nodehealth.MAX_PAGES)]
        rpc = FakeNodeRpc(pages)
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 9, "panic"))
        row = self.resets()[0]
        self.assertFalse(row["boot_line_found"])
        self.assertEqual(len(row["log"]), 40)
        self.assertLessEqual(len(rpc.log_calls()), 1 + nodehealth.MAX_PAGES)

    def test_rpc_failure_is_recorded_and_not_retried_for_the_same_boot(self):
        rpc = FakeNodeRpc([], fail="offline: 節點睡了")
        h = self.make(rpc)

        def steps():
            self.feed(h, 3, "brownout")
            self.feed(h, 3, "brownout")
        self.run_loop(h, steps)
        row = self.resets()[0]
        self.assertEqual((row["reset"], row["boot"], row["log"]), ("brownout", 3, []))
        self.assertIn("offline", row["log_error"])
        self.assertEqual(len(rpc.log_calls()), 1)

    def test_node_without_sys_log_still_records_the_reset(self):
        self.hub.registry[NID].caps = []
        rpc = FakeNodeRpc([])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 3, "panic"))
        self.assertEqual(rpc.calls, [])
        self.assertIn("sys.log", self.resets()[0]["log_error"])
        self.assertEqual(self.resets()[0]["key"], "boot-3")                     # 沒有 sys.log：問不到 epoch，也不用連線 id（每輪都換，會洗版）

    def test_resets_file_is_capped(self):
        rpc = FakeNodeRpc([page(["=== boot #%d reset=panic kept=0 ===" % b]) for b in range(1, 8)])
        h = self.make(rpc, max_entries=5)

        def steps():
            for b in range(1, 8):
                self.feed(h, b, "panic")
        self.run_loop(h, steps)
        self.assertEqual([r["boot"] for r in self.resets()], [3, 4, 5, 6, 7])

    def test_default_cap_is_200(self):
        self.assertEqual(nodehealth.MAX_ENTRIES, 200)

    def test_node_name_cannot_escape_the_state_dir(self):
        rpc = FakeNodeRpc([page(["=== boot #1 reset=panic kept=0 ==="])])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 1, "panic", name="../../evil"))
        self.assertFalse((self.dir.parent / "evil").exists())
        self.assertEqual(len(list((self.dir / "nodes").iterdir())), 1)

    def test_a_broken_listener_never_breaks_the_hub_trace(self):
        h = self.make(FakeNodeRpc([]))
        self.hub.trace.listeners.append(lambda rec: None)
        h.on_event({"ev": "publish", "data": "woke", "status": "ACCEPTED", "value": "not-a-dict", "name": None, "node_id": "zz"})


CRASH_LINES = ["task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d", "bt 0x4200ab12 0x42001234 0x420099aa"]


def wifi_noise(n, first_seq=1):
    """開機之後的 Wi-Fi 一長串 log：把開機前段（分隔行、節點開機時寫的摘要）擠出 40 行的視窗。"""
    return page(["I (%d) wifi: scan result %d" % (1000 + i, i) for i in range(n)][-40:], first_seq=first_seq + max(0, n - 40))


class CrashEvidenceOnDevice(RecorderBase):
    """證據的主人是裝置：Hub 經 sys.firmware.last_crash 讀、存進 resets.jsonl 之後才 ack_crash；不靠遠端 log 裡的 lastpanic 行。
    （2026-11-26 metalio-1 v0.2.28：開機寫進 log 的摘要被 Wi-Fi 的行擠掉、dump 又被開機時擦了，Hub 約 20 秒後來讀，什麼都沒有。）"""

    def setUp(self):
        super().setUp()
        self.hub.registry[NID].caps = [{"id": "log", "kind": "sys.log", "methods": ["tail"]},
                                       {"id": "fw", "kind": "sys.firmware", "methods": ["status", "begin", "chunk", "finish", "abort", "restart", "rescue", "last_crash", "ack_crash"]}]

    def crash(self, **kw):
        return dict({"id": 4242, "lines": CRASH_LINES}, **kw)

    def test_the_summary_is_kept_even_when_the_start_of_the_boot_log_is_long_gone(self):
        # 開機前段已被擠掉：最後 40 行全是 Wi-Fi，往最舊的讀 MAX_PAGES 頁也找不到分隔行，log 裡一個 lastpanic 行都沒有（舊辦法在這裡留下空的 panic）
        pages = [wifi_noise(60)] + [page(["w %d" % i for i in range(40)], first_seq=1 + 40 * k, more=True) for k in range(nodehealth.MAX_PAGES)]
        rpc = FakeNodeRpc(pages, crash=self.crash())
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertFalse(row["boot_line_found"])
        self.assertEqual(row["panic"], CRASH_LINES)
        self.assertEqual((row["panic_source"], row["crash_id"], row["panic_acked"]), ("device", 4242, True))
        self.assertIsNone(rpc.crash)                              # ack 之後裝置才清

    def test_the_device_is_told_to_clear_only_after_the_evidence_is_in_the_file(self):
        seen = {}
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="])], crash=self.crash())

        def on_ack(args):
            seen["rows"] = self.resets()
            seen["args"] = dict(args)
        rpc.on_ack = on_ack
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        self.assertEqual(seen["args"], {"id": 4242})
        self.assertEqual(len(seen["rows"]), 1)
        self.assertEqual(seen["rows"][0]["panic"], CRASH_LINES)    # ack 的當下，證據已經在檔案裡
        self.assertEqual([c[1] for c in rpc.crash_calls()], ["last_crash", "ack_crash"])

    def test_no_evidence_on_the_device_means_an_empty_record_and_no_ack(self):
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="])], crash=None)
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertEqual((row["panic"], row["panic_source"]), ([], "device"))
        self.assertEqual([c[1] for c in rpc.crash_calls()], ["last_crash"])

    def test_the_log_is_still_saved_as_a_reference_and_its_lastpanic_lines_are_not_the_record(self):
        lines = ["a", "b", "=== boot #7 reset=panic kept=2 ===", "W (812) lastpanic: task=ui cause=0 IllegalInstruction pc=0x42000000 vaddr=0x00000000 reset=panic app=ab"]
        rpc = FakeNodeRpc([page(lines)], crash=self.crash())
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertEqual(row["log"], ["a", "b", "=== boot #7 reset=panic kept=2 ==="])
        self.assertEqual(row["panic"], CRASH_LINES)                 # 證據只有一個主人：裝置的紀錄，不是 log 裡的副本

    def test_a_failed_ack_keeps_the_record_and_leaves_the_evidence_on_the_device(self):
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="])], crash=self.crash())
        rpc.ack_error = "internal: reply buffer"
        h = self.make(rpc)

        def steps():
            self.feed(h, 7, "panic")
            self.feed(h, 7, "panic")                                # 同一次開機的下一輪 check-in：不重讀、不重 ack
        self.run_loop(h, steps)
        row = self.resets()[0]
        self.assertEqual((row["panic"], row["panic_acked"]), (CRASH_LINES, False))
        self.assertEqual(len(self.resets()), 1)
        self.assertIsNotNone(rpc.crash)                             # 證據還在裝置上
        self.assertEqual(len(rpc.crash_calls("last_crash")), 1)
        self.assertIn("ack_crash", self.hub.trace.find("nodehealth_error")[0]["error"])

    def test_a_newer_crash_replaces_the_older_one_and_an_ack_of_the_older_id_does_not_clear_it(self):
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="]), page(["=== boot #8 reset=panic kept=0 ==="])], crash=self.crash())
        newer = self.crash(id=9, lines=["task=net cause=29 StoreProhibited pc=0x42000001 vaddr=0x00000000 reset=panic app=1a2b3c4d", "bt 0x42000001"])
        rpc.on_read = lambda: setattr(rpc, "crash", newer) if rpc.crash["id"] == 4242 else None      # 讀完之後、ack 之前又當機一次
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        self.assertEqual(self.resets()[0]["panic"], CRASH_LINES)
        self.assertEqual(rpc.crash, newer)                          # ack 帶的是 4242：新的那一份沒被清
        rpc.on_read = None
        self.run_loop(h, lambda: self.feed(h, 8, "panic"))
        self.assertEqual([r["panic"][0][:8] for r in self.resets()], ["task=ui ", "task=net"])
        self.assertEqual([r["crash_id"] for r in self.resets()], [4242, 9])
        self.assertIsNone(rpc.crash)

    def test_a_crash_of_another_image_is_marked_so_the_version_is_not_taken_for_the_crashed_one(self):
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="])], crash=self.crash(same_image=False))
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertIs(row["crash_same_image"], False)
        self.assertEqual(row["version"], "v0.2.0")                  # 現在跑的那一版（退回之後），不是當機的那一版

    def test_a_node_that_does_not_declare_the_method_keeps_the_old_way(self):
        self.hub.registry[NID].caps = [{"id": "log", "kind": "sys.log", "methods": ["tail"]}, {"id": "fw", "kind": "sys.firmware", "methods": ["status"]}]
        after = ["W (812) lastpanic: task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d"]
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="] + after)], crash=self.crash())
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertEqual((row["panic"], row["panic_source"]), (after, "log"))
        self.assertEqual(rpc.crash_calls(), [])
        self.assertIsNotNone(rpc.crash)

    def test_not_supported_falls_back_to_the_log_without_an_error_note(self):
        after = ["W (812) lastpanic: bt 0x4200ab12"]
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="] + after)])
        rpc.crash_error = "not_supported: this node keeps no crash record"
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertEqual((row["panic"], row["panic_source"]), (after, "log"))
        self.assertNotIn("panic_error", row)

    def test_a_failed_read_is_noted_falls_back_to_the_log_and_leaves_the_evidence_alone(self):
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="])], crash=self.crash())
        rpc.crash_error = "crash_record_unreadable: the crash record could not be read"
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertIn("unreadable", row["panic_error"])
        self.assertEqual(row["panic"], [])
        self.assertEqual(rpc.crash_calls("ack_crash"), [])
        self.assertIsNotNone(rpc.crash)

    def test_resets_that_leave_no_dump_do_not_read_the_record(self):
        rpc = FakeNodeRpc([page(["=== boot #7 reset=brownout kept=0 ==="])], crash=self.crash())
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "brownout"))
        self.assertEqual(rpc.crash_calls(), [])                      # 沒經過 panic 處理：裝置上若有 dump 也是更早的一次，不算在這次頭上
        self.assertEqual(self.resets()[0]["panic"], [])
        self.assertIsNotNone(rpc.crash)

    def test_every_dump_reset_is_an_abnormal_one(self):
        self.assertTrue(set(nodehealth.DUMP_RESETS) <= set(nodehealth.ABNORMAL))



class WithRealHub(unittest.TestCase):
    def test_a_node_that_wakes_after_a_panic_gets_its_pre_crash_log_saved(self):
        tmp = Path(tempfile.mkdtemp(prefix="edgeweave-nh-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)

        async def go():
            hub = Hub("tok")
            await hub.start()
            nodehealth.NodeHealth(hub, tmp)
            n = FakeDevice("waveshare-esp32-s3-epaper-1.54g", "crashy", "tok")
            try:
                for i in range(3):
                    n.log("before crash %d" % i)
                n.log("=== boot #4 reset=panic kept=3 ===")
                n.log("after boot")
                n.boot_info = {"reset": "panic", "boot": 4}
                await n.connect("127.0.0.1", hub.port, wake="timer")
                for _ in range(100):
                    if nodehealth.read_resets(tmp, "crashy"):
                        break
                    await asyncio.sleep(0.05)
            finally:
                await n.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 20))
        rows = nodehealth.read_resets(tmp, "crashy")
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["log"][-1], "=== boot #4 reset=panic kept=3 ===")
        self.assertIn("before crash 2", rows[0]["log"])
        self.assertEqual(rows[0]["version"], "sim-0")


class IdleTests(unittest.TestCase):
    def test_waiting_for_the_work_leaves_the_loop_its_turns(self):
        """Work that ended a moment ago is still in the set until the loop has run what follows its end. gather() of only such work returns without giving the loop a turn (Python 3.14), so
        asking again and again held the whole program, and no time limit around it could end that."""
        async def go(cls):
            one, asked, real = object.__new__(cls), [], asyncio.gather
            one._tasks = set()

            async def work():
                return None

            def gather(*a, **k):
                asked.append(1)
                if len(asked) > 5:
                    raise AssertionError("asks again and again without leaving the loop a turn")
                return real(*a, **k)
            t = asyncio.get_running_loop().create_task(work())
            t.add_done_callback(one._tasks.discard)
            one._tasks.add(t)
            while not t.done():
                await asyncio.sleep(0)
            one._tasks.add(t)                            # as in the turn in which it ended
            with mock.patch.object(asyncio, "gather", gather):
                await one.idle()
        for cls in (nodehealth.NodeHealth, HubSettle):
            with self.subTest(cls.__name__):
                asyncio.run(go(cls))


if __name__ == "__main__":
    unittest.main()
