"""互動延遲的量測與「互動中不洗殘影」（Metalio，2026-11-24）：系統層每次輸入造成面板刷新就寫一行 lat log（輸入、畫完、刷新開始、刷新結束的毫秒），
並累計次數與摘要；節點核心在使用者最後一次輸入之後 2 秒內不做因為次數、累積面積、定時而洗殘影的整頁，欠著的等閒置之後補洗。
假面板用 --epd-ms 模擬刷新要多久（局部 650 ms、整頁 1100 ms，數字來自真機的 epd 量測）：時鐘往前走，所以 total 看得到面板那段時間。"""
import re
import tempfile
import unittest
from pathlib import Path

from tests.support_sys import SysHost

PARTIAL_MS, FULL_MS = 650, 1100
TITLE = {"notify": (36, 60), "home": (100, 60), "apps": (165, 60)}


def lat_lines(h):
    return [l for l in h.logs if l.startswith("lat ") and not l.startswith("lat summary")]


def parse(line):
    return {k: v for k, v in re.findall(r"(\w+)=(\S+)", line)}


def presents(events):
    return [e for e in events if e["event"] == "present"]


class Latency(unittest.TestCase):
    def host(self, **kw):
        h = SysHost("--epd-ms", str(PARTIAL_MS), str(FULL_MS), shots=True, **kw)
        self.addCleanup(h.close)
        h.cmd("start")
        return h

    def test_every_interaction_that_paints_writes_one_lat_line(self):
        h = self.host()
        h.step(5000)
        n0 = len(lat_lines(h))
        h.touch(*TITLE["apps"])
        lines = lat_lines(h)[n0:]
        self.assertEqual(len(lines), 1, lines)
        f = parse(lines[0])
        self.assertEqual((f["kind"], f["mode"], f["why"]), ("tap", "partial", "partial"))
        t_in, drawn, start, end = (int(f[k]) for k in ("in", "drawn", "epd_start", "epd_end"))
        self.assertLessEqual(t_in, drawn)                                    # 輸入 → 畫完 → 刷新開始 → 刷新結束，依序
        self.assertLessEqual(drawn, start)
        self.assertEqual(end - start, PARTIAL_MS)                            # 刷新那段是面板的時間
        self.assertEqual(int(f["total"]), end - t_in)

    def test_taps_that_paint_nothing_write_nothing(self):
        h = self.host()
        h.step(5000)
        h.key("vol_down")                                                    # 換到最左邊的一片（通知）
        n0, i0 = len(lat_lines(h)), h.info()["lat_inputs"]
        h.touch(240, 500)                                                    # 空白處：沒有畫面變化
        h.key("vol_down")                                                    # 最左邊的一片再往前：不換片、不刷新
        self.assertEqual((len(lat_lines(h)), h.info()["lat_inputs"]), (n0, i0))

    def test_a_swipe_is_logged_as_a_swipe_and_a_key_as_a_key(self):
        h = self.host()
        h.step(5000)
        h.touch(400, 400, "down")
        h.touch(300, 400, "move")
        h.touch(250, 405, "move")
        h.touch(250, 405, "up")
        h.key("vol_down")
        kinds = [parse(l)["kind"] for l in lat_lines(h)[-2:]]
        self.assertEqual(kinds, ["swipe", "key"])

    def test_a_summary_line_every_twenty_interactions_and_the_counters_in_info(self):
        h = self.host()
        names = ["notify", "home", "apps", "home"]
        for i in range(40):
            h.touch(*TITLE[names[i % 4]])
            h.step(2500)
        summaries = [l for l in h.logs if l.startswith("lat summary")]
        self.assertEqual(len(summaries), 2)
        f = parse(summaries[-1])
        self.assertEqual((int(f["inputs"]), int(f["full_in_use"])), (40, 0))
        inf = h.info()
        self.assertEqual((inf["lat_inputs"], inf["lat_full_in_use"]), (40, 0))
        self.assertGreaterEqual(inf["lat_max_ms"], PARTIAL_MS)
        self.assertEqual(inf["lat_partial"] + inf["lat_full"], inf["lat_inputs"])


class NoFullRefreshWhileUsing(unittest.TestCase):
    def test_a_burst_of_panel_switches_is_all_partial_and_the_owed_wash_runs_two_seconds_after_the_last_touch(self):
        with SysHost("--epd-ms", str(PARTIAL_MS), str(FULL_MS), shots=True) as h:
            h.cmd("start")
            h.step(5000)
            f0 = h.info()["full"]
            names = ["notify", "home", "apps", "home", "notify", "home", "apps", "home", "notify", "apps"]
            for n in names:
                got = presents(h.touch(*TITLE[n]))
                h.step(300)                                                  # 使用者 0.3 秒點一下：一直在操作
                self.assertTrue(all(p["partial"] for p in got), got)
            inf = h.info()
            self.assertEqual(inf["full"], f0)                                # 十次切換、沒有任何整頁
            self.assertEqual(inf["lat_full_in_use"], 0)
            self.assertGreaterEqual(inf["idle_clean_wait"], 0)               # 欠一次洗
            wash = presents(h.step(2500))
            self.assertEqual([(p["partial"], p["fast"], p["rect"]) for p in wash], [(0, 1, [0, 0, 480, 800])])
            self.assertEqual(h.info()["idle_clean_wait"], -1)

    def test_the_longest_wait_a_user_sees_is_one_partial_refresh(self):
        """連續互動 30 下（每下隔 1 秒）：每一下輸入到畫完都只等一次局部刷新（650 ms），沒有 1.1 秒的整頁黑閃穿插在中間。"""
        with SysHost("--epd-ms", str(PARTIAL_MS), str(FULL_MS), shots=True) as h:
            h.cmd("start")
            h.step(5000)
            names = ["notify", "home", "apps", "home"]
            for i in range(30):
                h.touch(*TITLE[names[i % 4]])
                h.step(1000 - PARTIAL_MS)
            inf = h.info()
            self.assertEqual((inf["lat_inputs"], inf["lat_full"], inf["lat_max_ms"]), (30, 0, PARTIAL_MS))

    def test_without_the_quiet_rule_the_same_session_would_wash_in_the_middle(self):
        """對照：決策函式沒給 quiet_after_ms（舊行為）的話，同樣的互動每第 5 下就是一次整頁（tests/test_epd_refresh.py 的 DeferredCleaning 逐條驗過）。"""
        from sim import refresh as R
        old = R.decide("auto", True, (10, 10, 20, 20), 480, 800, 4, 4, False)
        self.assertEqual((old["mode"], old["why"]), ("full", "cap"))
        new = R.decide("auto", True, (10, 10, 20, 20), 480, 800, 4, 4, False, quiet_after_ms=2000, since_input_ms=0)
        self.assertEqual((new["mode"], new["deferred"]), ("partial", True))


class SwipeOnlyForAppsThatAskForIt(unittest.TestCase):
    def test_swipe_is_a_data_point_of_the_touch_capability(self):
        import contract
        self.assertIn("swipe", contract.load()["capabilities"]["input.touch"]["data"])

    def test_an_app_that_did_not_subscribe_to_swipe_gets_every_touch_event_untouched(self):
        with SysHost() as h:
            h.cmd("start")
            h.cmd("launch t_hello")
            h.touch(400, 400, "down")
            h.touch(300, 400, "move")
            h.touch(200, 400, "move")
            h.touch(100, 400, "up")
            seen = [l for l in h.logs if "touch " in l]
            self.assertEqual(len(seen), 4, seen)                              # down、move、move、up 全部送到，沒有被判成滑動吃掉


if __name__ == "__main__":
    unittest.main()
