"""weave device timeline：用小的假 trace 檔驗時間線（檔名時間＋t、跨 Hub 重啟的檔、空窗、開機原因、電池、在線時間）。
假檔的格式和 hub/trace.py 寫的一樣：一行一個 JSON，t 是從這個檔開始起算的秒數，檔名 trace-YYYYMMDD-HHMMSS.jsonl 是本地開始時間。"""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

from cli import timeline as tl

ROOT = Path(__file__).resolve().parent.parent
NODE = "touchbar-1"


def at(day_time):
    return time.mktime(time.strptime("2026-11-20 " + day_time, "%Y-%m-%d %H:%M:%S"))


def checkin(t, reason="timer", mv=4125.0, stay=10.0, node=NODE, **woke):
    """一次 check-in 的事件（和真 trace 同樣的順序）：auth_ok、manifest、woke、voltage、link_down、node_down。"""
    value = {"reason": reason, "missed": 0, "failures": 0, "offline": False}
    value.update(woke)
    return [
        (t, "auth_ok", {"name": node}),
        (t + 0.07, "manifest", {"name": node, "board": "b", "boot_id": "%016x" % int(t * 1000)}),
        (t + 0.15, "publish", {"name": node, "cap": "sleep", "data": "woke", "value": value, "status": "ACCEPTED"}),
        (t + 0.15, "publish", {"name": node, "cap": "battery", "data": "voltage", "value": mv, "status": "ACCEPTED"}),
        (t + stay, "link_down", {"name": node, "how": "closed"}),
        (t + stay, "node_down", {"name": node}),
    ]


class Fixture:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-tl-", dir="/var/tmp"))
        (self.dir / "logs").mkdir()

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def trace(self, start_hms, events, hub_stop=True):
        """寫一個 trace 檔。events：[(牆上時間 epoch, ev, 欄位)]；t 由「牆上時間 − 檔案開始時間」算出來（和真的 Hub 一樣）。"""
        start = at(start_hms)
        name = "trace-%s.jsonl" % time.strftime("%Y%m%d-%H%M%S", time.localtime(start))
        rows = [(0.015, "hub_listen", {"node_id": "0xf0abe3e75464240c"})] + [(w - start, ev, f) for w, ev, f in sorted(events, key=lambda x: x[0])]
        if hub_stop:
            rows.append((max(r[0] for r in rows) + 1, "hub_stop", {"node_id": "0xf0abe3e75464240c"}))
        with open(self.dir / "logs" / name, "w") as f:
            for n, (t, ev, extra) in enumerate(rows, 1):
                f.write(json.dumps(dict({"n": n, "t": round(t, 3), "ev": ev, "node_id": extra.pop("node_id", "0x00")}, **extra)) + "\n")
        return start


class LangPinned(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "zh-TW"})
        p.start()
        self.addCleanup(p.stop)


class TimelineTests(LangPinned):
    def setUp(self):
        super().setUp()
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    def build(self, **kw):
        kw.setdefault("now", at("23:59:59"))
        return tl.build(self.fx.dir / "logs", NODE, **kw)

    def test_rows_carry_time_reason_battery_and_how_long_it_stayed(self):
        ev = checkin(at("10:00:00"), "first_boot", 4107.0, stay=20.0) + checkin(at("10:05:00"), "timer", 4098.0, stay=4.0)
        self.fx.trace("09:59:00", ev)
        rows = self.build()["checkins"]
        self.assertEqual([r["reason"] for r in rows], ["first_boot", "timer"])
        self.assertEqual([r["mv"] for r in rows], [4107.0, 4098.0])
        self.assertEqual([round(r["online_s"]) for r in rows], [20, 4])               # 從 manifest 算到 node_down
        self.assertAlmostEqual(rows[0]["at"], at("10:00:00") + 0.07, places=2)         # 牆上時間 ＝ 檔名時間 ＋ t

    def test_files_from_hub_restarts_are_stitched_and_the_hub_down_part_of_a_gap_is_reported(self):
        # 第一個檔 10:00–10:10；Hub 停到 11:00 才重啟（檔 2）；節點在這中間 10:30 沒來，11:05 才來
        a = checkin(at("10:00:00")) + checkin(at("10:05:00")) + checkin(at("10:10:00"))
        b = checkin(at("11:05:00")) + checkin(at("11:10:00")) + checkin(at("11:15:00"))
        self.fx.trace("09:59:00", a)
        self.fx.trace("11:00:00", b)
        r = self.build(interval=300)
        self.assertEqual(len(r["checkins"]), 6)
        self.assertEqual(round(r["checkins"][3]["at"] - r["checkins"][2]["at"]), 3300)  # 10:10:00.07 → 11:05:00.07
        self.assertEqual(len(r["gaps"]), 1)
        g = r["gaps"][0]
        self.assertTrue(g["ended"])
        # 檔 1 涵蓋到 10:10:11（最後一筆 hub_stop）；檔 2 從 11:00:00 開始：Hub 沒記錄的是 10:10:11 → 11:00:00 ≈ 49 分
        self.assertAlmostEqual(g["hub_down_s"], at("11:00:00") - (at("10:10:10") + 1), delta=2)
        text = "\n".join(tl.render(r))
        self.assertIn("空窗 55 分鐘", text)
        self.assertIn("Hub 沒在記錄 49 分鐘", text)

    def test_a_long_silence_is_flagged_and_normal_spacing_is_not(self):
        ev = []
        for m in range(0, 30, 5):
            ev += checkin(at("10:00:00") + m * 60)
        ev += checkin(at("10:00:00") + 20 * 3600)                    # 20 小時後才又出現
        for m in range(5, 30, 5):
            ev += checkin(at("10:00:00") + 20 * 3600 + m * 60)
        self.fx.trace("09:59:00", ev, hub_stop=False)
        r = self.build(now=at("10:00:00") + 20 * 3600 + 1800)
        self.assertEqual(len(r["gaps"]), 1)
        g = r["gaps"][0]
        self.assertAlmostEqual(g["seconds"], 20 * 3600 - 25 * 60, delta=1)
        self.assertAlmostEqual(g["expected_s"], 300, delta=1)           # 前後各 5 次間隔的中位數
        self.assertIn("空窗 19 小時 35 分", "\n".join(tl.render(r)))

    def test_no_check_in_after_the_last_one_is_a_trailing_gap_but_only_up_to_what_the_trace_covers(self):
        ev = []
        for m in range(0, 30, 5):
            ev += checkin(at("10:00:00") + m * 60)
        self.fx.trace("09:59:00", ev + [(at("12:00:00"), "app_up", {"name": "x"})], hub_stop=False)
        r = self.build(now=at("18:00:00"))
        g = r["gaps"][-1]
        self.assertFalse(g["ended"])
        self.assertAlmostEqual(g["to"], at("12:00:00"), delta=1)         # 不是 now：trace 只記到 12:00，之後 Hub 沒資料不能怪節點
        self.assertIn("沒有再出現", "\n".join(tl.render(r)))

    def test_expected_interval_follows_the_local_mode_not_one_global_number(self):
        # 前段每 15 秒一次（除錯連發），後段每 10 分鐘一次：後段 10 分鐘不是空窗，前段隔 5 分鐘沒來才是
        ev = []
        t = at("10:00:00")
        for _ in range(8):
            ev += checkin(t)
            t += 15
        t += 300
        for _ in range(8):
            ev += checkin(t)
            t += 15
        for _ in range(8):
            ev += checkin(t)
            t += 600
        self.fx.trace("09:59:00", ev, hub_stop=False)
        gaps = self.build(now=t)["gaps"]
        self.assertEqual(len(gaps), 1)
        self.assertAlmostEqual(gaps[0]["seconds"], 315, delta=2)

    def test_reset_and_boot_show_up_when_they_change_and_a_jump_is_called_out(self):
        ev = (checkin(at("10:00:00"), "first_boot", reset="power_on", boot=1) + checkin(at("10:05:00"), reset="power_on", boot=1)
              + checkin(at("10:10:00"), "timer", reset="task_wdt", boot=2) + checkin(at("10:15:00"), "timer", reset="deep_sleep", boot=5))
        self.fx.trace("09:59:00", ev, hub_stop=False)
        r = self.build()
        text = "\n".join(tl.render(r))
        lines = [l for l in text.splitlines() if l.startswith("11-20 10:")]
        self.assertIn("power_on（第 1 次）", lines[0])
        self.assertNotIn("power_on", lines[1])                           # 同一次開機的第二輪不重複
        self.assertIn("task_wdt（第 2 次）", lines[2])
        self.assertIn("deep_sleep（第 5 次） 跳號", lines[3])              # 2 → 5：中間重開機過
        self.assertEqual([c["reset"] for c in r["checkins"]], ["power_on", "power_on", "task_wdt", "deep_sleep"])

    def test_old_firmware_without_reset_still_works(self):
        self.fx.trace("09:59:00", checkin(at("10:00:00")) + checkin(at("10:05:00")), hub_stop=False)
        r = self.build()
        self.assertEqual([(c["reset"], c["boot"]) for c in r["checkins"]], [(None, None), (None, None)])
        self.assertNotIn("None", "\n".join(tl.render(r)))

    def test_failures_missed_and_the_offline_marker_are_noted(self):
        self.fx.trace("09:59:00", checkin(at("10:00:00"), failures=3, offline=True) + checkin(at("10:05:00"), missed=2), hub_stop=False)
        text = "\n".join(tl.render(self.build()))
        self.assertIn("之前連不上 3 次", text)
        self.assertIn("畫面有離線標記", text)
        self.assertIn("沒人理 2 次", text)

    def test_other_nodes_are_ignored(self):
        ev = checkin(at("10:00:00")) + checkin(at("10:00:30"), "button", 3999.0, node="epaper-1") + checkin(at("10:05:00"))
        self.fx.trace("09:59:00", ev, hub_stop=False)
        self.assertEqual(len(self.build()["checkins"]), 2)

    def test_a_check_in_cut_off_by_the_hub_stopping_has_unknown_online_time(self):
        ev = checkin(at("10:00:00"))[:4]                                  # 連上、發完 woke 與電池，Hub 就停了：沒有 node_down
        self.fx.trace("09:59:00", ev)
        self.assertIsNone(self.build()["checkins"][0]["online_s"])
        self.assertIn("在線時間不明", "\n".join(tl.render(self.build())))

    def test_since_and_until_cut_the_window(self):
        ev = []
        for m in range(0, 60, 5):
            ev += checkin(at("10:00:00") + m * 60)
        self.fx.trace("09:59:00", ev, hub_stop=False)
        r = self.build(since=at("10:20:00"), until=at("10:40:05"))
        self.assertEqual([time.strftime("%H:%M", time.localtime(c["at"])) for c in r["checkins"]], ["10:20", "10:25", "10:30", "10:35", "10:40"])

    def test_trace_file_with_a_half_written_last_line_is_still_readable(self):
        start = self.fx.trace("09:59:00", checkin(at("10:00:00")) + checkin(at("10:05:00")), hub_stop=False)
        p = next((self.fx.dir / "logs").glob("trace-*.jsonl"))
        with open(p, "a") as f:
            f.write('{"n": 99, "t": 12')                                  # Hub 被殺掉時最後一行寫到一半
        self.assertEqual(len(self.build()["checkins"]), 2)

    def test_unknown_node_and_empty_directory_say_what_is_wrong(self):
        with self.assertRaises(tl.TimelineError) as cm:
            tl.build(self.fx.dir / "logs", NODE)
        self.assertIn("沒有 trace 檔", str(cm.exception))
        self.fx.trace("09:59:00", checkin(at("10:00:00")), hub_stop=False)
        with self.assertRaises(tl.TimelineError) as cm:
            tl.build(self.fx.dir / "logs", "nobody", now=at("23:00:00"))
        self.assertIn("touchbar-1", str(cm.exception))                    # 列出看得到的節點


class ParseTime(LangPinned):
    def test_formats(self):
        now = at("12:00:00")
        self.assertEqual(tl.parse_time("2026-11-20 01:50", now), at("01:50:00"))
        self.assertEqual(tl.parse_time("2026-11-20T01:50:30", now), at("01:50:30"))
        self.assertEqual(tl.parse_time("2026-11-20", now), at("00:00:00"))
        self.assertEqual(tl.parse_time("01:50", now), at("01:50:00"))
        self.assertEqual(tl.parse_time("3h", now), now - 3 * 3600)
        self.assertEqual(tl.parse_time("-90m", now), now - 5400)
        self.assertEqual(tl.parse_time("2d", now), now - 2 * 86400)
        with self.assertRaises(tl.TimelineError):
            tl.parse_time("yesterday-ish", now)

    def test_span_wording(self):
        self.assertEqual([tl.fmt_span(x) for x in (4, 600, 3 * 3600 + 5 * 60, 3 * 86400 + 7200)], ["4 秒", "10 分鐘", "3 小時 5 分", "3 天 2 小時"])


class CliTests(LangPinned):
    def test_weave_device_timeline_prints_the_table_and_json(self):
        fx = Fixture()
        self.addCleanup(fx.cleanup)
        fx.trace("09:59:00", checkin(at("10:00:00"), "first_boot", reset="power_on", boot=1) + checkin(at("10:05:00")), hub_stop=False)
        base = [str(ROOT / "bin" / "weave"), "device", "timeline", NODE, "--state-dir", str(fx.dir), "--since", "2026-11-20 00:00",
                "--until", "2026-11-20 23:00"]
        env = dict(os.environ, EDGEWEAVE_LANG="zh-TW")
        r = subprocess.run(base, capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2 次 check-in", r.stdout)
        self.assertIn("power_on（第 1 次）", r.stdout)
        j = subprocess.run(base + ["--json"], capture_output=True, text=True, timeout=60, env=env)
        data = json.loads(j.stdout)
        self.assertEqual([c["reset"] for c in data["checkins"]], ["power_on", None])
        bad = subprocess.run(base[:3] + ["nobody"] + base[4:], capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("touchbar-1", bad.stderr)


if __name__ == "__main__":
    unittest.main()
